"""Structured JSON logging, intent/outcome tracking, PII redaction, and OpenTelemetry tracing."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

# Optional OpenTelemetry imports with graceful local fallback
try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

    OTEL_AVAILABLE = True
except ImportError:
    otel_trace = None  # type: ignore[assignment]
    OTEL_AVAILABLE = False

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_FF_RE = re.compile(r"\b(?:FF|FQTV)[-_]?[A-Z0-9]{6,12}\b", re.IGNORECASE)
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,16}\b")


def redact_pii(value: Any) -> Any:
    """Recursively scrub synthetic emails, frequent-flyer IDs, and card-like numbers."""
    if isinstance(value, str):
        scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
        scrubbed = _FF_RE.sub("[REDACTED_FF_NUM]", scrubbed)
        scrubbed = _CARD_RE.sub("[REDACTED_CARD]", scrubbed)
        return scrubbed
    if isinstance(value, dict):
        return {k: redact_pii(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_pii(item) for item in value]
    return value


class JsonLogFormatter(logging.Formatter):
    """Formats Python log records as single-line structured JSON with PII scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": redact_pii(record.getMessage()),
        }
        extra_fields = getattr(record, "structured_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(redact_pii(extra_fields))
        return json.dumps(payload, default=str)


def get_structured_logger(name: str = "awardscout") -> logging.Logger:
    """Return a logger configured for single-line JSON output."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
        logger.setLevel(os.getenv("AWARDSCOUT_LOG_LEVEL", "INFO").upper())
        logger.propagate = False
    return logger


def configure_tracing(service_name: str = "awardscout") -> Any:
    """Initialize OpenTelemetry tracing (or return None if SDK is not installed)."""
    if not OTEL_AVAILABLE or otel_trace is None:
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if os.getenv("AWARDSCOUT_OTEL_CONSOLE", "false").lower() == "true":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    otel_trace.set_tracer_provider(provider)
    return otel_trace.get_tracer(service_name)


_TRACER = configure_tracing()


class LocalSpan:
    """Lightweight fallback span recorded when OpenTelemetry is unavailable."""

    def __init__(self, name: str, trace_id: str, attributes: dict[str, Any] | None = None) -> None:
        self.name = name
        self.trace_id = trace_id
        self.span_id = uuid.uuid4().hex[:16]
        self.attributes: dict[str, Any] = redact_pii(attributes or {})
        self.start_time = time.perf_counter()
        self.duration_ms: float = 0.0

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = redact_pii(value)

    def end(self) -> None:
        self.duration_ms = round((time.perf_counter() - self.start_time) * 1000, 2)


@contextmanager
def traced_span(
    name: str,
    trace_id: str,
    attributes: dict[str, Any] | None = None,
    logger: logging.Logger | None = None,
) -> Iterator[Any]:
    """Emit an OpenTelemetry span (or structured fallback span) around an agent/tool step."""
    log = logger or get_structured_logger()
    safe_attrs = redact_pii(attributes or {})
    if _TRACER is not None:
        with _TRACER.start_as_current_span(name) as span:
            span.set_attribute("awardscout.trace_id", trace_id)
            for key, val in safe_attrs.items():
                span.set_attribute(key, str(val))
            yield span
        return

    local = LocalSpan(name=name, trace_id=trace_id, attributes=safe_attrs)
    try:
        yield local
    finally:
        local.end()
        log.info(
            "trace_span",
            extra={
                "structured_fields": {
                    "event": "trace_span",
                    "trace_id": trace_id,
                    "span_id": local.span_id,
                    "span_name": name,
                    "duration_ms": local.duration_ms,
                    "attributes": local.attributes,
                }
            },
        )


def log_tool_intent(
    logger: logging.Logger,
    tool_name: str,
    trace_id: str,
    intended_args: dict[str, Any],
) -> float:
    """Record the agent's intended tool call before execution."""
    logger.info(
        "tool_intent",
        extra={
            "structured_fields": {
                "event": "tool_intent",
                "trace_id": trace_id,
                "tool_name": tool_name,
                "intended_args": redact_pii(intended_args),
            }
        },
    )
    return time.perf_counter()


def log_tool_outcome(
    logger: logging.Logger,
    tool_name: str,
    trace_id: str,
    started_at: float,
    status: str,
    outcome_summary: dict[str, Any],
) -> None:
    """Record the actual tool execution outcome after completion."""
    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    logger.info(
        "tool_outcome",
        extra={
            "structured_fields": {
                "event": "tool_outcome",
                "trace_id": trace_id,
                "tool_name": tool_name,
                "status": status,
                "latency_ms": latency_ms,
                "outcome_summary": redact_pii(outcome_summary),
            }
        },
    )
