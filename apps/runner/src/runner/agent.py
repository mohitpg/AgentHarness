"""
Agent runs: rebuild the session from its log, run the loop, finish.

Everything the loop writes goes through `RunSink`, which appends under the
run's lease, so if this runner stalls and another takes the run over, our next
write raises `LeaseLost` and we stop without touching the session again.

Repo sessions (the project has a GitHub repo) also get a sandbox: resumed by
the id on the session row or created fresh, with the session branch checked out
and the user's latest pushes merged before the loop starts. Code tools work in
it, commits the user pushes mid-run are merged between steps, and leftovers are
committed and pushed when the run ends. Without a sandbox provider, repo
sessions fail with a clear message; other sessions work as before.

The repo can add instructions (AGENTS.md / CLAUDE.md), subagents, skills and
hooks under `.agentharness/` (see harness.definitions); they're read from the
sandbox at the start of each run. Every session can hand work to subagents with
`task`; their events go to the same log under their own agent_id.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import httpx
from github_app import GitHubApp
from harness import (
    AgentLoop,
    LoopLimits,
    ModelCatalog,
    ModelProvider,
    PermissionPolicy,
    SkillTool,
    SubagentRunner,
    TaskTool,
    ToolContext,
    Usage,
    default_tools,
    load_workspace,
    subagent_context,
    system_prompt,
)
from harness.web import SerperClient
from rag import RagScope
from sandbox import Sandbox, SandboxError, SandboxProvider, SandboxSpec
from schemas import EventType, SessionEvent
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store import (
    AgentSession,
    EventWriter,
    Lease,
    LeaseLost,
    Project,
    Run,
    list_events,
    to_wire,
)
from store import Usage as StoreUsage
from store.bus import EventBus
from store.queue import finish_agent_run

from runner.config import RunnerSettings
from runner.git import GitError, SessionGit, session_branch
from runner.services import ProjectKnowledge, SessionAttachments, rag_pipeline

logger = logging.getLogger(__name__)


class RunSink:
    """The loop's `EventSink`: the session log, written under the run's lease."""

    def __init__(
        self,
        writer: EventWriter,
        factory: async_sessionmaker[AsyncSession],
        lease: Lease,
        session_id: uuid.UUID,
        agent_id: str = "main",
    ) -> None:
        self._writer = writer
        self._factory = factory
        self.lease = lease
        self.session_id = session_id
        self.agent_id = agent_id

    async def append(
        self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
    ) -> SessionEvent:
        return await self._writer.append(
            self.session_id,
            type,
            payload,
            run_id=self.lease.run_id,
            agent_id=self.agent_id,
            lease=self.lease,
            usage=StoreUsage(usage.input_tokens, usage.output_tokens, usage.cost_usd)
            if usage
            else None,
        )

    async def delta(self, payload: dict[str, Any]) -> None:
        await self._writer.delta(
            self.session_id, EventType.ASSISTANT_DELTA, payload,
            run_id=self.lease.run_id, agent_id=self.agent_id,
        )

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]:
        async with self._factory() as db:
            return [to_wire(e) for e in await list_events(db, self.session_id, after=after_seq)]

    def for_agent(self, agent_id: str) -> RunSink:
        return RunSink(self._writer, self._factory, self.lease, self.session_id, agent_id)


class RepoUnavailable(Exception):
    """A repo session can't get a working sandbox; the run fails with this message."""


class AgentRunner:
    """Shared, process-wide pieces for agent runs."""

    def __init__(
        self,
        settings: RunnerSettings,
        factory: async_sessionmaker[AsyncSession],
        bus: EventBus,
        provider: ModelProvider,
        catalog: ModelCatalog,
        http: httpx.AsyncClient,
        *,
        sandboxes: SandboxProvider | None = None,
        github: GitHubApp | None = None,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.bus = bus
        self.writer = EventWriter(factory, bus)
        self.provider = provider
        self.catalog = catalog
        self.http = http
        self.search = SerperClient(settings.serper_api_key, client=http) \
            if settings.serper_api_key else None
        self.sandboxes = sandboxes
        self.github = github

    async def run(self, run: Run, lease: Lease, cancel: asyncio.Event) -> None:
        assert run.session_id is not None
        session_id = run.session_id
        async with self.factory() as db:
            session = await db.get(AgentSession, session_id)
            project = await db.get(Project, session.project_id) if session else None
            history = [to_wire(e) for e in await list_events(db, session_id)]
        if session is None or project is None:
            logger.warning("run %s: session %s is gone", run.id, session_id)
            return

        sink = RunSink(self.writer, self.factory, lease, session_id)
        await sink.append(EventType.RUN_STARTED, {"kind": run.kind, "attempt": lease.attempt})

        async def emit(type: str, payload: dict[str, Any]) -> None:
            await sink.append(type, payload)

        box: Sandbox | None = None
        git: SessionGit | None = None
        if project.repo:
            try:
                box, git = await self._prepare_repo(session, project, emit)
            except LeaseLost:
                raise
            except (RepoUnavailable, SandboxError, GitError) as exc:
                logger.warning("run %s: no sandbox: %s", run.id, exc)
                await emit(EventType.SANDBOX_STATUS, {"status": "error", "detail": str(exc)})
                await self._finish(lease, session_id, 0, "failed", "error", str(exc))
                return

        model = session.model or self.settings.model_main
        info = await self.catalog.info(model)
        workspace = await load_workspace(box)
        if box is None:  # these two only make sense with a repository
            workspace.agents.pop("explore", None)
            workspace.agents.pop("reviewer", None)
        tools = default_tools(code=box is not None)
        tools.add(TaskTool(workspace.agents))
        if workspace.skills:
            tools.add(SkillTool(workspace.skills))
        attachments = SessionAttachments(self.factory, session.user_id, project.id, session_id)

        ctx = ToolContext(
            session_id=session_id,
            user_id=session.user_id,
            project_id=project.id,
            provider=self.provider,
            vision_model=self.settings.model_vision,
            http=self.http,
            search=self.search,
            knowledge=ProjectKnowledge(
                self.factory,
                rag_pipeline(self.settings),
                RagScope(user_id=session.user_id, project_id=project.id),
            ),
            attachments=attachments,
            sandbox=box,
            git=git,
            emit=emit,
            skills=workspace.skills,
        )
        prompt = system_prompt(
            project_name=project.name,
            project_instructions=project.instructions,
            tools=tools.names(),
            repo=project.repo if git else None,
            branch=git.branch if git else None,
            base_branch=git.base if git else None,
            permission_mode=session.permission_mode,
            repo_instructions=workspace.instructions,
            skills=[(s.name, s.description) for s in workspace.skills.values()],
        )
        sub_prompt = subagent_context(
            repo=project.repo if git else None,
            branch=git.branch if git else None,
            project_instructions=project.instructions,
            repo_instructions=workspace.instructions,
            permission_mode=session.permission_mode,
        )
        limits = LoopLimits(
            max_turns=self.settings.run_max_turns,
            max_cost_usd=self.settings.run_max_cost_usd,
            max_seconds=self.settings.run_max_seconds,
        )

        async def before_step(arrived: list[SessionEvent]) -> None:
            # The user pushed commits from their machine: merge them now, so
            # the next step sees them.
            if git is not None and any(e.type == EventType.GIT_UPDATED for e in arrived):
                await git.sync(source="your local commits")

        async def context_window(model_id: str) -> int:
            return (await self.catalog.info(model_id)).context_length

        while True:
            policy = PermissionPolicy.build(
                session.permission_mode, project.permission_rules, history
            )
            ctx.subagents = SubagentRunner(
                provider=self.provider,
                sink=sink,
                tools=tools,
                tool_context=ctx,
                policy=policy,
                agents=workspace.agents,
                model=self.settings.model_subagent,
                cancel=cancel,
                context_prompt=sub_prompt,
                limits=limits,
                max_tokens=self.settings.llm_max_tokens,
                hooks=workspace.hooks,
                input_timeout=self.settings.input_timeout_seconds,
                compact_model=self.settings.model_compact,
                context_window=context_window,
            )
            loop = AgentLoop(
                provider=self.provider,
                sink=sink,
                tools=tools,
                tool_context=ctx,
                model=model,
                system_prompt=prompt,
                history=history,
                limits=limits,
                max_tokens=self.settings.llm_max_tokens,
                offer_tools=info.supports_tools,
                resolve_images=attachments.inline_images if info.supports_vision else None,
                policy=policy,
                before_step=before_step,
                input_timeout=self.settings.input_timeout_seconds,
                context_window=info.context_length,
                compact_model=self.settings.model_compact,
                hooks=workspace.hooks,
            )
            try:
                outcome = await loop.run(cancel)
                status, reason, error = outcome.status, outcome.reason, None
                seen = outcome.seen_seq
            except LeaseLost:
                raise
            except Exception as exc:
                logger.exception("run %s failed", run.id)
                status, reason, error, seen = "failed", "error", _describe(exc), loop.seen_seq

            if git is not None:
                await self._push(git, emit)
            if await self._finish(lease, session_id, seen, status, reason, error):
                return
            # A user message (or an approval) arrived as the run was ending:
            # carry on with a fresh loop (and fresh limits) rebuilt from the log.
            history = loop.events

    async def _finish(
        self,
        lease: Lease,
        session_id: uuid.UUID,
        seen: int,
        status: str,
        reason: str | None,
        error: str | None,
    ) -> bool:
        """End the run. False if the loop must keep going (unseen input)."""
        async with self.factory() as db:
            event = await finish_agent_run(
                db, lease, session_id, seen, status, reason=reason, error=error
            )
            await db.commit()
        if event is None:
            return False
        await self.bus.publish(to_wire(event))
        return True

    async def _prepare_repo(
        self, session: AgentSession, project: Project, emit: Any
    ) -> tuple[Sandbox, SessionGit]:
        if self.sandboxes is None:
            raise RepoUnavailable(
                f"This project is linked to {project.repo}, but this server runs without a "
                "sandbox (SANDBOX_PROVIDER=none). Repository sessions need a runner on a "
                "machine with Docker; chat, web and document sessions still work."
            )
        await emit(EventType.SANDBOX_STATUS, {"status": "preparing"})
        box = await self.sandboxes.resume(session.sandbox_id) if session.sandbox_id else None
        if box is None:
            box = await self.sandboxes.create(
                SandboxSpec(
                    session_id=str(session.id),
                    network_mode=project.network_mode,
                    labels={"agentharness.project": str(project.id)},
                )
            )
        branch = session.work_branch or session_branch(session.id)
        base = session.base_branch or project.default_branch or "main"
        async with self.factory() as db:
            await db.execute(
                update(AgentSession)
                .where(AgentSession.id == session.id)
                .values(sandbox_id=box.id, work_branch=branch, base_branch=base)
            )
            await db.commit()

        git = SessionGit(
            sandbox=box,
            session_id=session.id,
            repo=str(project.repo),
            branch=branch,
            base_branch=base,
            installation_id=project.installation_id,
            github=self.github,
            git_base_url=self.settings.sandbox_git_base_url,
            secret_key=self.settings.secret_key,
            emit=emit,
            commit_title=session.title or "agent changes",
        )
        await git.prepare(project.setup_script)
        await git.sync()
        await emit(EventType.SANDBOX_STATUS, {"status": "ready", "sandbox_id": box.id})
        return box, git

    @staticmethod
    async def _push(git: SessionGit, emit: Any) -> None:
        """Commit and push what the run left; a failure is reported, not fatal."""
        try:
            await git.commit_and_push()
        except LeaseLost:
            raise
        except (GitError, SandboxError) as exc:
            logger.warning("push for %s failed: %s", git.session_id, exc)
            await emit(EventType.GIT_SYNC, {
                "status": "error", "branch": git.branch, "detail": f"Push failed: {exc}",
            })


def _describe(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text if len(text) < 500 else text[:500] + "…"
