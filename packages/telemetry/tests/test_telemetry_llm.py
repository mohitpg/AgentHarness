"""`llm_span`: span shape, metrics, errors, no content."""

from __future__ import annotations

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from telemetry import llm
from telemetry.llm import llm_span


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(llm, "_tracer", provider.get_tracer("test"))
    return exporter


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> InMemoryMetricReader:
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader]).get_meter("test")
    monkeypatch.setattr(llm, "_token_usage", meter.create_histogram("gen_ai.client.token.usage"))
    duration = meter.create_histogram("gen_ai.client.operation.duration")
    monkeypatch.setattr(llm, "_duration", duration)
    return reader


def _points(reader: InMemoryMetricReader, name: str) -> list:
    data = reader.get_metrics_data()
    if data is None:
        return []
    return [
        point
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for metric in sm.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


def test_span_carries_request_and_usage(exporter, reader) -> None:
    with llm_span("openrouter", "vendor/model-x", max_tokens=256) as call:
        call.finish(input_tokens=12, output_tokens=5, response_model="vendor/model-x-1",
                    finish_reason="stop", cost_usd=0.001)

    [span] = exporter.get_finished_spans()
    assert span.name == "chat vendor/model-x"
    assert span.kind == SpanKind.CLIENT
    attrs = dict(span.attributes or {})
    assert attrs["gen_ai.provider.name"] == "openrouter"
    assert attrs["gen_ai.request.max_tokens"] == 256
    assert attrs["gen_ai.usage.input_tokens"] == 12
    assert attrs["gen_ai.usage.output_tokens"] == 5
    assert attrs["gen_ai.response.finish_reasons"] == ("stop",)
    assert len(_points(reader, "gen_ai.client.token.usage")) == 2
    assert len(_points(reader, "gen_ai.client.operation.duration")) == 1


def test_errors_mark_the_span_and_reraise(exporter, reader) -> None:
    with pytest.raises(RuntimeError), llm_span("openrouter", "m"):
        raise RuntimeError("boom")

    [span] = exporter.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes["error.type"] == "RuntimeError"
    [point] = _points(reader, "gen_ai.client.operation.duration")
    assert point.attributes["error.type"] == "RuntimeError"
