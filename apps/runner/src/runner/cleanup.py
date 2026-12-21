"""
Sandbox cleanup: stop idle sandboxes, delete abandoned ones.

A session is idle when it isn't running and its row hasn't changed (no event
appended) for a while. After `sandbox_idle_stop_minutes` its sandbox is stopped
(resumed on the next run); after `sandbox_delete_days` it is destroyed with its
volume and the session forgets it, so the next run re-clones the branch.

Every runner sweeps on a timer. Sweeps are idempotent, so several runners
sweeping at once is harmless.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sandbox import SandboxProvider
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store.models import AgentSession

logger = logging.getLogger(__name__)


async def sweep_sandboxes(
    factory: async_sessionmaker[AsyncSession],
    provider: SandboxProvider,
    *,
    stop_after: timedelta,
    delete_after: timedelta,
) -> tuple[int, int]:
    """One pass. Returns (stopped, deleted)."""
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    AgentSession.id,
                    AgentSession.sandbox_id,
                    (AgentSession.updated_at < func.now() - delete_after).label("expired"),
                ).where(
                    AgentSession.sandbox_id.is_not(None),
                    AgentSession.status != "running",
                    AgentSession.updated_at < func.now() - stop_after,
                )
            )
        ).all()

    stopped = deleted = 0
    for session_id, sandbox_id, expired in rows:
        try:
            if expired:
                await provider.destroy(str(sandbox_id))
                async with factory() as db:
                    # Only if no run picked the session up meanwhile.
                    await db.execute(
                        update(AgentSession)
                        .where(
                            AgentSession.id == session_id,
                            AgentSession.sandbox_id == sandbox_id,
                            AgentSession.status != "running",
                        )
                        .values(sandbox_id=None)
                    )
                    await db.commit()
                deleted += 1
            else:
                await provider.pause(str(sandbox_id))
                stopped += 1
        except Exception:
            logger.warning("cleanup of sandbox %s failed", sandbox_id, exc_info=True)
    return stopped, deleted
