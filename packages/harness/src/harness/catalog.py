"""
What each model can do, from OpenRouter's model list.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from harness.provider import OPENROUTER_BASE_URL

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelInfo:
    id: str
    context_length: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    prompt_price: float = 0.0  # USD per token
    completion_price: float = 0.0


def _parse(item: dict[str, Any]) -> ModelInfo:
    params = set(item.get("supported_parameters") or [])
    modalities = set((item.get("architecture") or {}).get("input_modalities") or [])
    pricing = item.get("pricing") or {}
    return ModelInfo(
        id=item["id"],
        context_length=int(item.get("context_length") or 128_000),
        supports_tools="tools" in params,
        supports_vision="image" in modalities,
        prompt_price=float(pricing.get("prompt") or 0),
        completion_price=float(pricing.get("completion") or 0),
    )


class ModelCatalog:
    def __init__(
        self,
        *,
        base_url: str = OPENROUTER_BASE_URL,
        ttl_seconds: float = 3600,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/models"
        self._ttl = ttl_seconds
        self._client = client
        self._models: dict[str, ModelInfo] = {}
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()

    async def info(self, model: str) -> ModelInfo:
        await self._refresh()
        return self._models.get(model) or ModelInfo(id=model)

    async def _refresh(self) -> None:
        if self._models and time.monotonic() - self._fetched_at < self._ttl:
            return
        async with self._lock:
            if self._models and time.monotonic() - self._fetched_at < self._ttl:
                return
            try:
                client = self._client or httpx.AsyncClient(timeout=15)
                try:
                    resp = await client.get(self._url)
                    resp.raise_for_status()
                    data = resp.json().get("data") or []
                finally:
                    if self._client is None:
                        await client.aclose()
                self._models = {m.id: m for m in (_parse(i) for i in data if i.get("id"))}
            except Exception:
                logger.warning("could not fetch the OpenRouter model list", exc_info=True)
            # Retry a failed fetch after the TTL too, not on every call.
            self._fetched_at = time.monotonic()


class StaticCatalog(ModelCatalog):
    """A fixed catalog (tests, or offline use)."""

    def __init__(self, models: list[ModelInfo] | None = None) -> None:
        super().__init__()
        self._models = {m.id: m for m in models or []}
        self._fetched_at = float("inf")

    async def _refresh(self) -> None:
        return None
