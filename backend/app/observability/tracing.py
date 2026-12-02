"""OpenTelemetry tracing exported to Arize Phoenix.

* ``LangChainInstrumentor`` (OpenInference) records every LangGraph node, LLM
  call and tool call with inputs, outputs, token counts and latency.
* We open a root span per chat turn (``chat_turn``) and per upload
  (``ingest_document``), tagged with ``session.id`` = conversation id so Phoenix
  groups traces by conversation. Root spans carry the computed cost.
* Direct google-genai calls (embeddings, video) get hand-made spans.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from app.core.config import get_settings

log = logging.getLogger(__name__)

_provider = None
TRACER_NAME = "creative-copilot"


def setup_tracing(service: str) -> None:
    """Register the Phoenix exporter and instrument LangChain/LangGraph. Safe to call once per process."""
    global _provider
    settings = get_settings()
    if _provider is not None or not settings.tracing_enabled:
        return
    try:
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from phoenix.otel import register

        _provider = register(
            endpoint=settings.phoenix_collector_endpoint,
            project_name=settings.phoenix_project,
            batch=True,
            set_global_tracer_provider=True,
            verbose=False,
        )
        LangChainInstrumentor().instrument(tracer_provider=_provider)
        log.info("Tracing enabled for %s -> %s", service, settings.phoenix_collector_endpoint)
    except Exception:  # tracing must never take the app down
        log.exception("Could not set up tracing; continuing without it")


def flush_tracing(timeout_ms: int = 5000) -> None:
    """Export buffered spans now. Called at the end of each chat turn and job, because a serverless
    instance can be frozen right after the response, before the batch exporter's next tick."""
    if _provider is not None:
        try:
            _provider.force_flush(timeout_ms)
        except Exception:
            log.exception("Error while flushing traces")


def shutdown_tracing() -> None:
    if _provider is not None:
        try:
            _provider.force_flush()
            _provider.shutdown()
        except Exception:
            log.exception("Error while flushing traces")


def get_tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


def trace_id_hex(span: Span) -> str | None:
    ctx = span.get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def trace_url(trace_id: str | None) -> str | None:
    if not trace_id or not get_settings().tracing_enabled:
        return None
    return f"{get_settings().phoenix_public_url.rstrip('/')}/redirects/traces/{trace_id}"


def session_url(session_id: str | None) -> str | None:
    if not session_id or not get_settings().tracing_enabled:
        return None
    return f"{get_settings().phoenix_public_url.rstrip('/')}/redirects/sessions/{session_id}"


def _json(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


@contextmanager
def span(name: str, kind: OpenInferenceSpanKindValues, *, input_value: Any = None,
         attributes: dict[str, Any] | None = None) -> Iterator[Span]:
    """Start an OpenInference-typed span as the current span."""
    attrs: dict[str, Any] = {SpanAttributes.OPENINFERENCE_SPAN_KIND: kind.value}
    if input_value is not None:
        attrs[SpanAttributes.INPUT_VALUE] = input_value if isinstance(input_value, str) else _json(input_value)
        if not isinstance(input_value, str):
            attrs[SpanAttributes.INPUT_MIME_TYPE] = "application/json"
    for key, value in (attributes or {}).items():
        if value is not None:
            attrs[key] = value
    # start_as_current_span records exceptions and sets ERROR status on its own.
    with get_tracer().start_as_current_span(name, attributes=attrs) as current:
        yield current


def mark_error(target: Span, message: str) -> None:
    target.set_status(Status(StatusCode.ERROR, message[:500]))


def mark_ok(target: Span) -> None:
    target.set_status(Status(StatusCode.OK))


def set_output(target: Span, value: Any) -> None:
    if isinstance(value, str):
        target.set_attribute(SpanAttributes.OUTPUT_VALUE, value)
    else:
        target.set_attribute(SpanAttributes.OUTPUT_VALUE, _json(value))
        target.set_attribute(SpanAttributes.OUTPUT_MIME_TYPE, "application/json")


def set_usage_attributes(target: Span, summary: dict[str, Any]) -> None:
    """Attach the cost summary of a whole turn/upload to its root span.

    Token counts are stored under ``copilot.*`` rather than ``llm.token_count.*``
    so Phoenix does not count them twice (it already sums the child LLM spans).
    """
    target.set_attribute("copilot.cost_usd", float(summary["cost_usd"]))
    target.set_attribute("copilot.input_tokens", int(summary["input_tokens"]))
    target.set_attribute("copilot.output_tokens", int(summary["output_tokens"]))
    target.set_attribute("copilot.llm_calls", int(summary["llm_calls"]))
    target.set_attribute(SpanAttributes.METADATA, _json({"cost": summary}))


def set_llm_span_usage(target: Span, *, model: str, provider: str, input_tokens: int, output_tokens: int,
                       cost: float) -> None:
    """Token/cost attributes for spans around direct (non-LangChain) model calls."""
    target.set_attribute(SpanAttributes.LLM_MODEL_NAME, model)
    target.set_attribute(SpanAttributes.LLM_PROVIDER, provider)
    target.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_PROMPT, int(input_tokens))
    target.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_COMPLETION, int(output_tokens))
    target.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_TOTAL, int(input_tokens) + int(output_tokens))
    target.set_attribute(SpanAttributes.LLM_COST_TOTAL, float(cost))
