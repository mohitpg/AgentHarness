"""
Model providers.

`ModelProvider.stream` sends one chat request, reports text and reasoning
deltas through a callback as they arrive, and returns the complete response.
`OpenRouterProvider` implements it with the OpenAI SDK pointed at OpenRouter,
which reaches any model by id.

Reasoning: OpenRouter returns `reasoning_details` (text, summaries, or encrypted
blocks, depending on the model). They are passed back unchanged on the next
request so models that think across tool calls keep their chain of thought.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from openai import APIStatusError
from telemetry import llm_span

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text, as the model produced it

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class ModelResponse:
    content: str = ""
    reasoning: str = ""
    reasoning_details: list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    model: str = ""
    usage: Usage = field(default_factory=Usage)


@dataclass
class Delta:
    text: str = ""
    reasoning: str = ""


@dataclass
class ModelRequest:
    model: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_tokens: int | None = None
    temperature: float | None = None


DeltaCallback = Callable[[Delta], Awaitable[None]]


class ModelProvider(Protocol):
    async def stream(
        self, request: ModelRequest, on_delta: DeltaCallback | None = None
    ) -> ModelResponse: ...


async def complete(provider: ModelProvider, request: ModelRequest) -> ModelResponse:
    """One non-interactive call (no deltas): summaries, image descriptions."""
    return await provider.stream(request, None)


# ── OpenRouter ────────────────────────────────────────────────────────────────
def _cacheable(model: str) -> bool:
    # Anthropic models need explicit cache_control breakpoints; OpenAI, DeepSeek,
    # Gemini 2.5 and others cache prefixes automatically.
    return model.startswith("anthropic/")


def _with_breakpoint(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            return message
        parts: list[dict[str, Any]] = [{"type": "text", "text": content}]
    elif isinstance(content, list) and content:
        parts = [dict(p) for p in content]
    else:
        return message
    parts[-1] = {**parts[-1], "cache_control": {"type": "ephemeral"}}
    return {**message, "content": parts}


def apply_cache_breakpoints(model: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark the stable prefix (system prompt) and the latest message as cacheable."""
    if not _cacheable(model) or not messages:
        return messages
    out = list(messages)
    if out[0].get("role") == "system":
        out[0] = _with_breakpoint(out[0])
    if len(out) > 1:
        out[-1] = _with_breakpoint(out[-1])
    return out


def merge_reasoning_details(
    acc: list[dict[str, Any]], fragments: list[Any]
) -> list[dict[str, Any]]:
    """Fold streamed `reasoning_details` fragments into complete blocks.

    Fragments for the same block share an `index`; their text-bearing field
    (`text`, `summary` or `data`) is concatenated, other keys take the latest
    non-null value.
    """
    for raw in fragments:
        frag = raw if isinstance(raw, dict) else getattr(raw, "model_dump", lambda: {})()
        if not frag:
            continue
        index = frag.get("index", len(acc))
        target = next((b for b in acc if b.get("index", -1) == index), None)
        if target is None:
            acc.append(dict(frag))
            continue
        for key, value in frag.items():
            if value is None:
                continue
            if key in ("text", "summary", "data") and isinstance(value, str):
                target[key] = (target.get(key) or "") + value
            else:
                target[key] = value
    return acc


class OpenRouterProvider:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = OPENROUTER_BASE_URL,
        app_name: str = "AgentHarness",
        timeout: float = 600.0,
    ) -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(
            api_key=api_key or "missing",
            base_url=base_url,
            timeout=timeout,
            default_headers={"X-Title": app_name},
        )

    async def stream(
        self, request: ModelRequest, on_delta: DeltaCallback | None = None
    ) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": apply_cache_breakpoints(request.model, request.messages),
            "stream": True,
            "stream_options": {"include_usage": True},
            # Ask OpenRouter to report the request's cost in `usage`.
            "extra_body": {"usage": {"include": True}},
        }
        if request.tools:
            kwargs["tools"] = request.tools
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature

        out = ModelResponse(model=request.model)
        details: list[dict[str, Any]] = []
        calls: dict[int, dict[str, str]] = {}
        with llm_span("openrouter", request.model, max_tokens=request.max_tokens) as span:
            try:
                stream = await self._client.chat.completions.create(**kwargs)
            except APIStatusError as exc:
                raise ProviderError(_status_error_text(exc), exc.status_code) from exc
            try:
                async for chunk in stream:
                    if chunk.model:
                        out.model = chunk.model
                    if chunk.usage is not None:
                        out.usage = _usage(chunk.usage)
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    delta = choice.delta
                    text = delta.content or ""
                    reasoning = getattr(delta, "reasoning", None) or ""
                    if text:
                        out.content += text
                    if reasoning:
                        out.reasoning += reasoning
                    if (text or reasoning) and on_delta is not None:
                        await on_delta(Delta(text=text, reasoning=reasoning))
                    fragments = getattr(delta, "reasoning_details", None)
                    if fragments:
                        merge_reasoning_details(details, fragments)
                    for tc in delta.tool_calls or []:
                        slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function is not None:
                            slot["name"] += tc.function.name or ""
                            slot["arguments"] += tc.function.arguments or ""
                    if choice.finish_reason:
                        out.finish_reason = choice.finish_reason
            finally:
                await stream.close()
            span.finish(
                input_tokens=out.usage.input_tokens,
                output_tokens=out.usage.output_tokens,
                response_model=out.model,
                finish_reason=out.finish_reason,
                cost_usd=out.usage.cost_usd,
            )

        out.reasoning_details = details or None
        out.tool_calls = [
            ToolCall(id=c["id"] or f"call_{i}", name=c["name"], arguments=c["arguments"] or "{}")
            for i, c in sorted(calls.items())
        ]
        return out


class ProviderError(RuntimeError):
    """A model request the provider rejected, with the upstream reason."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _status_error_text(exc: APIStatusError) -> str:
    """OpenRouter's error text plus the upstream provider's own reason.

    OpenRouter wraps upstream failures as "Provider returned error" and puts the
    real cause in `error.metadata.raw`; without it the message is useless.
    """
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    error = error if isinstance(error, dict) else {}
    message = str(error.get("message") or exc.message)
    metadata = error.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    raw = metadata.get("raw")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            inner = parsed.get("error", parsed)
            if isinstance(inner, dict):
                raw = inner.get("detail") or inner.get("message") or raw
    elif raw is not None:
        raw = json.dumps(raw)
    provider = metadata.get("provider_name")
    text = f"{exc.status_code}: {message}"
    if provider:
        text += f" ({provider})"
    if raw:
        text += f": {raw}"
    return text


def _usage(raw: Any) -> Usage:
    cost = getattr(raw, "cost", None)
    if cost is None and getattr(raw, "model_extra", None):
        cost = raw.model_extra.get("cost")
    return Usage(
        input_tokens=int(getattr(raw, "prompt_tokens", 0) or 0),
        output_tokens=int(getattr(raw, "completion_tokens", 0) or 0),
        cost_usd=float(cost or 0.0),
    )


def parse_arguments(raw: str) -> dict[str, Any]:
    """A tool call's JSON arguments as a dict. Raises ValueError if they aren't one."""
    value = json.loads(raw or "{}")
    if not isinstance(value, dict):
        raise ValueError("tool arguments must be a JSON object")
    return value
