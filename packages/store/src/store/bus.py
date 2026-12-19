"""
Redis fan-out for live session events and cancel signals.

Redis carries only what is live: token deltas, a copy of each durable event for
subscribers already tailing, and cancel signals. Losing a message here never
loses data, because durable events are replayed from Postgres by `seq`.
"""

from __future__ import annotations

import logging

import redis.asyncio as aioredis
from schemas import SessionEvent, cancel_channel, session_channel

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self, redis: aioredis.Redis) -> None:
        self.redis = redis

    async def publish(self, event: SessionEvent) -> None:
        try:
            await self.redis.publish(
                session_channel(event.session_id), event.model_dump_json()
            )
        except Exception:  # Redis down: tailers catch up from Postgres on reconnect
            logger.warning("publish to %s failed", event.session_id, exc_info=True)

    async def publish_cancel(self, run_id: str) -> None:
        try:
            await self.redis.publish(cancel_channel(run_id), "1")
        except Exception:  # the runner's heartbeat still sees runs.cancel_requested
            logger.warning("cancel publish for %s failed", run_id, exc_info=True)


class NullBus(EventBus):
    """A bus that drops everything (tests, or a process without Redis)."""

    def __init__(self) -> None:
        self.published: list[SessionEvent] = []
        self.cancels: list[str] = []

    async def publish(self, event: SessionEvent) -> None:
        self.published.append(event)

    async def publish_cancel(self, run_id: str) -> None:
        self.cancels.append(run_id)
