"""
Agent runs: rebuild the session from its log, run the loop, finish.

Everything the loop writes goes through `RunSink`, which appends under the
run's lease, so if this runner stalls and another takes the run over, our next
write raises `LeaseLost` and we stop without touching the session again.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import httpx
from harness import (
    AgentLoop,
    LoopLimits,
    ModelCatalog,
    ModelProvider,
    ToolContext,
    Usage,
    default_tools,
    system_prompt,
)
from harness.web import SerperClient
from rag import RagScope
from schemas import EventType, SessionEvent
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

        model = session.model or self.settings.model_main
        info = await self.catalog.info(model)
        tools = default_tools()
        attachments = SessionAttachments(self.factory, session.user_id, project.id, session_id)

        async def emit(type: str, payload: dict[str, Any]) -> None:
            await sink.append(type, payload)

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
            emit=emit,
        )
        prompt = system_prompt(
            project_name=project.name,
            project_instructions=project.instructions,
            tools=tools.names(),
        )
        limits = LoopLimits(
            max_turns=self.settings.run_max_turns,
            max_cost_usd=self.settings.run_max_cost_usd,
            max_seconds=self.settings.run_max_seconds,
        )

        while True:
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

            async with self.factory() as db:
                event = await finish_agent_run(
                    db, lease, session_id, seen, status, reason=reason, error=error
                )
                await db.commit()
            if event is not None:
                await self.bus.publish(to_wire(event))
                return
            # A user message arrived as the run was ending: answer it with a
            # fresh loop (and fresh limits) rebuilt from the log.
            history = loop.events


def _describe(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text if len(text) < 500 else text[:500] + "…"
