"""
One OTel span + GenAI metrics per model call, for the harness's providers.

    with llm_span("openrouter", model, max_tokens=4096) as call:
        ...stream...
        call.finish(input_tokens=..., output_tokens=..., response_model=..., finish_reason=...)

An exception escaping the block marks the span as an error and records the
duration with `error.type`. Prompt and completion text are never recorded.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.trace import Span, SpanKind, StatusCode

_tracer = trace.get_tracer(__name__)
_meter = metrics.get_meter(__name__)
_token_usage = _meter.create_histogram(
    "gen_ai.client.token.usage", unit="{token}", description="Input and output tokens per LLM call"
)
_duration = _meter.create_histogram(
    "gen_ai.client.operation.duration", unit="s", description="LLM call duration"
)


class LLMCall:
    """Handle yielded by `llm_span`; call `finish` with what the response reported."""

    def __init__(self, span: Span, common: dict[str, str]) -> None:
        self.span = span
        self._common = common
        self._usage: dict[str, int] = {}

    def finish(
        self,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        response_model: str | None = None,
        finish_reason: str | None = None,
        cost_usd: float | None = None,
    ) -> None:
        attributes: dict[str, Any] = {}
        if input_tokens is not None:
            attributes["gen_ai.usage.input_tokens"] = input_tokens
            self._usage["input"] = input_tokens
        if output_tokens is not None:
            attributes["gen_ai.usage.output_tokens"] = output_tokens
            self._usage["output"] = output_tokens
        if response_model:
            attributes["gen_ai.response.model"] = response_model
        if finish_reason:
            attributes["gen_ai.response.finish_reasons"] = [finish_reason]
        if cost_usd is not None:
            attributes["agentharness.llm.cost_usd"] = cost_usd
        self.span.set_attributes(attributes)


@contextmanager
def llm_span(
    provider: str,
    model: str,
    *,
    operation: str = "chat",
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> Iterator[LLMCall]:
    common = {
        "gen_ai.operation.name": operation,
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": model,
    }
    attributes: dict[str, Any] = dict(common)
    if temperature is not None:
        attributes["gen_ai.request.temperature"] = temperature
    if max_tokens is not None:
        attributes["gen_ai.request.max_tokens"] = max_tokens
    started = time.perf_counter()
    with _tracer.start_as_current_span(
        f"{operation} {model}", kind=SpanKind.CLIENT, attributes=attributes,
        record_exception=False, set_status_on_exception=False,
    ) as span:
        call = LLMCall(span, common)
        try:
            yield call
        except BaseException as exc:
            error_type = type(exc).__qualname__
            span.record_exception(exc)
            span.set_attribute("error.type", error_type)
            span.set_status(StatusCode.ERROR, str(exc))
            _duration.record(time.perf_counter() - started, {**common, "error.type": error_type})
            raise
    _duration.record(time.perf_counter() - started, common)
    for token_type, value in call._usage.items():
        _token_usage.record(value, {**common, "gen_ai.token.type": token_type})
