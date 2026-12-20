"""
The session branch, managed inside the sandbox.

The sandbox's `origin` is the API's git proxy (`<api>/git/<session>.git`) with a
session-scoped token as the password; the proxy adds the real GitHub token and
only lets this session push its own branch. The token is re-minted every run.

  prepare        clone (first run) or refresh the remote, check out the session
                 branch: from origin if it exists, else from the base branch;
                 run the project's setup script on a fresh clone
  sync           fetch and merge origin/<branch> (commits the user pushed from
                 their machine). Conflicts are left in the tree and reported to
                 the agent as a task (a `git.sync` conflict event)
  commit_and_push  commit leftovers, merge the remote branch again, push.
                 Never force-pushes
  create_pull_request  commit_and_push, then open (or find) the PR via the App
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from github_app import GitHubApp, GitHubError
from sandbox import ExecResult, Sandbox
from schemas import EventType
from store import mint_git_token

logger = logging.getLogger(__name__)

Emit = Callable[[str, dict[str, Any]], Awaitable[Any]]

WORKDIR = "/workspace"
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
SETUP_TIMEOUT = 900


class GitError(Exception):
    pass


def session_branch(session_id: uuid.UUID) -> str:
    return f"agentharness/{session_id}"


class SessionGit:
    def __init__(
        self,
        *,
        sandbox: Sandbox,
        session_id: uuid.UUID,
        repo: str,
        branch: str,
        base_branch: str,
        installation_id: int | None,
        github: GitHubApp | None,
        git_base_url: str,
        secret_key: str,
        emit: Emit,
        commit_title: str = "agent changes",
    ) -> None:
        self.sandbox = sandbox
        self.session_id = session_id
        self.repo = repo
        self.branch = branch
        self.base = base_branch
        self.installation_id = installation_id
        self.github = github
        self.git_base_url = git_base_url.rstrip("/")
        self.secret_key = secret_key
        self.emit = emit
        self.commit_title = commit_title

    # ── helpers ───────────────────────────────────────────────────────────────
    async def _git(self, *args: str, timeout: float = 300, check: bool = True) -> ExecResult:
        result = await self.sandbox.exec(["git", *args], cwd=WORKDIR, timeout=timeout,
                                         env=GIT_ENV)
        if check and not result.ok:
            raise GitError(f"git {' '.join(args[:2])}: {result.output.strip()[-2000:]}")
        return result

    def _remote_url(self) -> str:
        token = mint_git_token(self.secret_key, self.session_id)
        scheme, _, rest = self.git_base_url.partition("://")
        return f"{scheme}://agentharness:{token}@{rest}/git/{self.session_id}.git"

    async def _ref_exists(self, ref: str) -> bool:
        result = await self._git("rev-parse", "--verify", "--quiet", ref, check=False)
        return result.exit_code == 0

    async def _conflicted(self) -> list[str]:
        result = await self._git("diff", "--name-only", "--diff-filter=U", check=False)
        return [line for line in result.stdout.splitlines() if line.strip()]

    async def _dirty(self) -> bool:
        result = await self._git("status", "--porcelain", check=False)
        return bool(result.stdout.strip())

    async def _commit_all(self, message: str) -> bool:
        if not await self._dirty():
            return False
        await self._git("add", "-A")
        await self._git("commit", "--quiet", "--no-verify", "-m", message)
        return True

    # ── lifecycle ─────────────────────────────────────────────────────────────
    async def prepare(self, setup_script: str | None = None) -> None:
        url = self._remote_url()
        fresh = not await self.sandbox.exists(f"{WORKDIR}/.git")
        if fresh:
            await self._git("init", "--quiet")
            await self._git("remote", "add", "origin", url)
        else:
            await self._git("remote", "set-url", "origin", url)
        await self._git("fetch", "--quiet", "--prune", "origin", timeout=900)

        current = (await self._git("rev-parse", "--abbrev-ref", "HEAD", check=False)).stdout
        if fresh or current.strip() != self.branch:
            if await self._ref_exists(f"refs/remotes/origin/{self.branch}"):
                start = f"origin/{self.branch}"
            elif await self._ref_exists(f"refs/remotes/origin/{self.base}"):
                start = f"origin/{self.base}"
            else:
                raise GitError(f"The branch {self.base!r} doesn't exist in {self.repo}.")
            await self._git("checkout", "--quiet", "-B", self.branch, start)

        if fresh and setup_script and setup_script.strip():
            await self.emit(EventType.SANDBOX_STATUS,
                            {"status": "preparing", "detail": "Running the setup script"})
            result = await self.sandbox.exec(setup_script, cwd=WORKDIR, timeout=SETUP_TIMEOUT)
            if not result.ok:
                await self.emit(
                    EventType.SANDBOX_STATUS,
                    {"status": "error",
                     "detail": f"Setup script failed: {result.output.strip()[-1500:]}"},
                )

    async def sync(self, source: str = "") -> None:
        """Merge commits pushed to the session branch by someone else (the user)."""
        try:
            await self._git("fetch", "--quiet", "--prune", "origin", timeout=600)
            remote = f"refs/remotes/origin/{self.branch}"
            if not await self._ref_exists(remote):
                return
            merged = await self._git("merge-base", "--is-ancestor", remote, "HEAD", check=False)
            if merged.exit_code == 0:
                return  # nothing new
            if await self._conflicted():
                return  # the agent is still resolving an earlier merge
            await self._commit_all("AgentHarness: work in progress")
            result = await self._git("merge", "--no-edit", "--no-verify", remote, check=False)
            if result.ok:
                await self.emit(EventType.GIT_SYNC, {
                    "status": "merged", "branch": self.branch, "source": source or remote,
                })
                return
            files = await self._conflicted()
            if files:
                await self.emit(EventType.GIT_SYNC, {
                    "status": "conflict", "branch": self.branch, "files": files,
                    "source": source or f"origin/{self.branch}",
                })
            else:
                await self._git("merge", "--abort", check=False)
                raise GitError(result.output.strip()[-1500:])
        except GitError as exc:
            logger.warning("sync of %s failed: %s", self.session_id, exc)
            await self.emit(EventType.GIT_SYNC, {
                "status": "error", "branch": self.branch, "detail": str(exc),
            })

    async def commit_and_push(self) -> dict[str, Any] | None:
        """Commit leftovers and push the branch. Returns the git.pushed payload."""
        if await self._conflicted():
            await self.emit(EventType.GIT_SYNC, {
                "status": "error", "branch": self.branch,
                "detail": "Not pushed: the branch has unresolved merge conflicts.",
            })
            return None
        await self._commit_all(f"AgentHarness: {self.commit_title}")
        await self.sync()
        if await self._conflicted():
            return None
        remote = f"refs/remotes/origin/{self.branch}"
        base = remote if await self._ref_exists(remote) else f"refs/remotes/origin/{self.base}"
        ahead = (await self._git("rev-list", "--count", f"{base}..HEAD", check=False)).stdout
        commits = int(ahead.strip() or 0)
        if commits == 0:
            return None
        await self._git("push", "--quiet", "origin", f"HEAD:refs/heads/{self.branch}",
                        timeout=900)
        sha = (await self._git("rev-parse", "HEAD")).stdout.strip()
        payload = {"branch": self.branch, "sha": sha, "commits": commits}
        await self.emit(EventType.GIT_PUSHED, payload)
        return payload

    async def create_pull_request(self, title: str, body: str, draft: bool) -> dict[str, Any]:
        if self.github is None or not self.github.configured or self.installation_id is None:
            raise GitError("The GitHub App isn't configured for this project.")
        await self.commit_and_push()
        if await self._conflicted():
            raise GitError("Resolve the merge conflicts and commit before opening a PR.")
        if not await self._ref_exists(f"refs/remotes/origin/{self.branch}"):
            # Nothing was ever pushed: re-fetch in case the push just happened.
            await self._git("fetch", "--quiet", "origin", self.branch, check=False)
        try:
            pr, created = await self.github.create_pull_request(
                self.installation_id, self.repo,
                head=self.branch, base=self.base, title=title, body=body, draft=draft,
            )
        except GitHubError as exc:
            raise GitError(str(exc)) from exc
        result = {
            "url": pr.get("html_url"), "number": pr.get("number"),
            "title": pr.get("title") or title, "created": created,
        }
        await self.emit(EventType.PR_OPENED, result)
        return result
