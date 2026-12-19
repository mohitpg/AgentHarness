"""agentharness-telemetry: OpenTelemetry → OpenObserve bootstrap shared by every service."""

from telemetry.config import TelemetrySettings, get_telemetry_settings
from telemetry.llm import LLMCall, llm_span
from telemetry.setup import setup_telemetry

__all__ = [
    "LLMCall",
    "TelemetrySettings",
    "get_telemetry_settings",
    "llm_span",
    "setup_telemetry",
]
