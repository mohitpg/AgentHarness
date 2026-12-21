"""
The runner process: claim runs, keep their leases alive, execute them.

Each claimed run gets three tasks:

  work       the handler (agent loop, indexing)
  heartbeat  every 15 s extends the lease; if the lease is gone (another runner
             took over after we stalled) it cancels `work`; if the user asked
             to stop it sets the run's cancel event
  listener   the Redis cancel channel, so Stop takes effect mid-stream instead
             of at the next heartbeat

Any number of runners can run side by side; `FOR UPDATE SKIP LOCKED` hands each
run to one of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from datetime import timedelta

import httpx
import redis.asyncio as aioredis
from github_app import GitHubApp, GitHubConfig, load_private_key
from harness import ModelCatalog, OpenRouterProvider
from opentelemetry import trace
from sandbox import SandboxProvider, make_provider
from schemas import cancel_channel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store import EventBus, Lease, LeaseLost, Run, make_engine, make_session_factory, to_wire
from store.queue import HEARTBEAT_SECONDS, claim, finish, finish_agent_run, heartbeat

from runner.agent import AgentRunner
from runner.cleanup import sweep_sandboxes
from runner.config import RunnerSettings
from runner.indexing import index_document

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)

KINDS = ["agent", "index_document", "sandbox_gc"]


def _sandbox_provider(settings: RunnerSettings) -> SandboxProvider | None:
    options: dict[str, object] = {
        "image": settings.sandbox_image,
        "cpus": settings.sandbox_cpus,
        "memory": settings.sandbox_memory,
        "proxy_url": settings.sandbox_proxy_url,
    }
    if settings.sandbox_provider.strip().lower() == "k8s":
        options |= {
            "namespace": settings.sandbox_namespace,
            "runtime_class": settings.sandbox_runtime_class,
            "workspace_size": settings.sandbox_workspace_size,
            "ephemeral_storage": settings.sandbox_ephemeral_storage,
            "ready_timeout": settings.sandbox_ready_timeout_seconds,
        }
    else:
        options |= {
            "pids": settings.sandbox_pids,
            "network": settings.sandbox_network,
            "allowlist_network": settings.sandbox_allowlist_network,
        }
    provider = make_provider(settings.sandbox_provider, **options)
    if provider is None:
        logger.info("SANDBOX_PROVIDER=none: repository sessions will be refused")
    return provider


class Runner:
    def __init__(self, settings: RunnerSettings) -> None:
        self.settings = settings
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.engine = make_engine(settings.database_url, pool_size=settings.runner_concurrency + 4)
        self.factory: async_sessionmaker[AsyncSession] = make_session_factory(self.engine)
        self.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
        self.bus = EventBus(self.redis)
        self.http = httpx.AsyncClient(timeout=30)
        self.agents = AgentRunner(
            settings,
            self.factory,
            self.bus,
            OpenRouterProvider(settings.openrouter_api_key, base_url=settings.openrouter_base_url),
            ModelCatalog(base_url=settings.openrouter_base_url, client=self.http),
            self.http,
            sandboxes=_sandbox_provider(settings),
            github=GitHubApp(
                GitHubConfig(
                    app_id=settings.github_app_id,
                    slug=settings.github_app_slug,
                    private_key=load_private_key(
                        settings.github_app_private_key, settings.github_app_private_key_path
                    ),
                ),
                client=self.http,
            ),
        )
        self._slots = asyncio.Semaphore(settings.runner_concurrency)
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopping = asyncio.Event()

    async def serve(self) -> None:
        logger.info("runner %s started (%d slots)", self.owner, self.settings.runner_concurrency)
        cleanup = (
            asyncio.create_task(self._cleanup_loop())
            if self.agents.sandboxes is not None
            else None
        )
        try:
            while not self._stopping.is_set():
                await self._slots.acquire()
                run = await self._claim()
                if run is None:
                    self._slots.release()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            self._stopping.wait(), self.settings.runner_poll_seconds
                        )
                    continue
                task = asyncio.create_task(self._execute(run))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        finally:
            if cleanup is not None:
                cleanup.cancel()
            await self.close()

    async def _cleanup_loop(self) -> None:
        """Stop idle sandboxes and delete abandoned ones, every few minutes."""
        provider = self.agents.sandboxes
        assert provider is not None
        s = self.settings
        while not self._stopping.is_set():
            try:
                stopped, deleted = await sweep_sandboxes(
                    self.factory,
                    provider,
                    stop_after=timedelta(minutes=s.sandbox_idle_stop_minutes),
                    delete_after=timedelta(days=s.sandbox_delete_days),
                )
                if deleted:
                    logger.info("sandbox cleanup: deleted %d (%d idle)", deleted, stopped)
            except Exception:
                logger.warning("sandbox cleanup failed", exc_info=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), s.sandbox_cleanup_interval_seconds)

    def stop(self) -> None:
        self._stopping.set()

    async def close(self) -> None:
        # Running work is abandoned, not failed: the lease expires and another
        # runner resumes each run from its log.
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.http.aclose()
        await self.redis.aclose()
        await self.engine.dispose()

    async def _claim(self) -> Run | None:
        try:
            async with self.factory() as db:
                run = await claim(db, self.owner, KINDS)
                await db.commit()
                return run
        except Exception:
            logger.exception("claim failed")
            return None

    async def _execute(self, run: Run) -> None:
        lease = Lease(run.id, self.owner, run.attempt)
        cancel = asyncio.Event()
        work = asyncio.create_task(self._dispatch(run, lease, cancel))
        beat = asyncio.create_task(self._heartbeat(lease, cancel, work))
        listen = asyncio.create_task(self._listen_cancel(run, cancel))
        try:
            await work
        except asyncio.CancelledError:
            logger.warning("run %s stopped (lease lost or shutdown)", run.id)
        except LeaseLost:
            logger.warning("run %s was taken over by another runner", run.id)
        except Exception as exc:
            logger.exception("run %s crashed", run.id)
            await self._fail(
                run, lease, f"Internal error ({type(exc).__name__}). See the runner's log."
            )
        finally:
            beat.cancel()
            listen.cancel()
            self._slots.release()

    async def _dispatch(self, run: Run, lease: Lease, cancel: asyncio.Event) -> None:
        logger.info("run %s (%s) attempt %d", run.id, run.kind, lease.attempt)
        # The root span every model call, tool fetch and query of the run nests under.
        attributes = {
            "agentharness.run.id": str(run.id),
            "agentharness.run.kind": run.kind,
            "agentharness.run.attempt": lease.attempt,
            "session.id": str(run.session_id or ""),
        }
        with _tracer.start_as_current_span(f"run {run.kind}", attributes=attributes):
            await self._run_kind(run, lease, cancel)

    async def _run_kind(self, run: Run, lease: Lease, cancel: asyncio.Event) -> None:
        if run.kind == "agent":
            await self.agents.run(run, lease, cancel)
        elif run.kind == "index_document":
            await index_document(run, lease, self.factory, self.settings)
        elif run.kind == "sandbox_gc":
            await self._sandbox_gc(run, lease)
        else:
            async with self.factory() as db:
                await finish(db, lease, "failed", error=f"unknown run kind {run.kind!r}")
                await db.commit()

    async def _sandbox_gc(self, run: Run, lease: Lease) -> None:
        """Remove a deleted session's sandbox (container and volume)."""
        sandbox_id = str(run.payload.get("sandbox_id") or "")
        provider = self.agents.sandboxes
        if provider is not None and sandbox_id:
            await provider.destroy(sandbox_id)
        async with self.factory() as db:
            await finish(db, lease, "succeeded", result={"sandbox_id": sandbox_id})
            await db.commit()

    async def _heartbeat(
        self, lease: Lease, cancel: asyncio.Event, work: asyncio.Task[None]
    ) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                async with self.factory() as db:
                    beat = await heartbeat(db, lease)
                    await db.commit()
            except Exception:
                logger.warning("heartbeat for %s failed", lease.run_id, exc_info=True)
                continue
            if not beat.alive:
                work.cancel()
                return
            if beat.cancel:
                cancel.set()

    async def _listen_cancel(self, run: Run, cancel: asyncio.Event) -> None:
        if run.cancel_requested:
            cancel.set()
            return
        try:
            pubsub = self.redis.pubsub()
            await pubsub.subscribe(cancel_channel(str(run.id)))
            try:
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        cancel.set()
                        return
            finally:
                await pubsub.aclose()
        except asyncio.CancelledError:
            raise
        except Exception:  # Redis down: the heartbeat still delivers the cancel
            logger.warning("cancel listener for %s failed", run.id, exc_info=True)

    async def _fail(self, run: Run, lease: Lease, error: str) -> None:
        """End a crashed run. For an agent run that includes the session: its
        status and a `run.finished` event, so the app doesn't wait forever."""
        try:
            async with self.factory() as db:
                event = None
                if run.kind == "agent" and run.session_id is not None:
                    event = await finish_agent_run(
                        db, lease, run.session_id, 0, "failed", reason="error", error=error
                    )
                else:
                    await finish(db, lease, "failed", error=error)
                wire = to_wire(event) if event is not None else None
                await db.commit()
            if wire is not None:
                await self.bus.publish(wire)
        except LeaseLost:
            logger.warning("run %s was taken over by another runner", run.id)
        except Exception:  # e.g. the database is down: the lease expires instead
            logger.exception("could not mark run %s as failed", run.id)
