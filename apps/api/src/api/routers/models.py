"""
/models — the model picker's list: OpenRouter models that can call tools.

Fetched from OpenRouter's public model list and cached for an hour. `default`
is MODEL_MAIN, which runs when a session doesn't pick a model.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api.config import get_settings
from api.deps import get_current_user
from api.models import User

logger = logging.getLogger(__name__)
router = APIRouter()

_TTL = 3600.0
_cache: dict[str, Any] = {"at": 0.0, "models": []}
_lock = asyncio.Lock()


class ModelRead(BaseModel):
    id: str
    name: str
    context_length: int
    prompt_price: float  # USD per million tokens
    completion_price: float
    supports_vision: bool


class ModelList(BaseModel):
    default: str
    models: list[ModelRead]


def _parse(item: dict[str, Any]) -> ModelRead | None:
    if "tools" not in set(item.get("supported_parameters") or []):
        return None
    pricing = item.get("pricing") or {}
    modalities = set((item.get("architecture") or {}).get("input_modalities") or [])
    return ModelRead(
        id=str(item["id"]),
        name=str(item.get("name") or item["id"]),
        context_length=int(item.get("context_length") or 0),
        prompt_price=round(float(pricing.get("prompt") or 0) * 1_000_000, 4),
        completion_price=round(float(pricing.get("completion") or 0) * 1_000_000, 4),
        supports_vision="image" in modalities,
    )


async def _models() -> list[ModelRead]:
    async with _lock:
        if _cache["models"] and time.monotonic() - _cache["at"] < _TTL:
            return list(_cache["models"])
        url = f"{get_settings().openrouter_base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                items = resp.json().get("data") or []
            models = [m for m in (_parse(i) for i in items if i.get("id")) if m is not None]
            _cache.update(at=time.monotonic(), models=sorted(models, key=lambda m: m.id))
        except (httpx.HTTPError, ValueError):
            logger.warning("could not fetch the OpenRouter model list", exc_info=True)
            _cache["at"] = time.monotonic() - _TTL + 60  # retry in a minute
        return list(_cache["models"])


@router.get("", response_model=ModelList)
async def list_models(_: User = Depends(get_current_user)) -> ModelList:
    return ModelList(default=get_settings().model_main, models=await _models())
