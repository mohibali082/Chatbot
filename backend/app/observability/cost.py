"""Token usage and cost accounting.

Every model call is captured as a ``CallUsage``, either by the LangChain
callback (chat and structured-output calls) or recorded by hand (direct
google-genai calls for embeddings and video). The totals go to the trace root
span, the ``turns``/``documents`` rows and the ``llm_usage`` table.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from app.core.config import get_settings

log = logging.getLogger(__name__)


_warned_unpriced: set[str] = set()


def price_per_mtok(model: str) -> tuple[float, float]:
    """(input, output) USD per 1M tokens for a model, by first matching substring."""
    name = (model or "").lower()
    for key, price_in, price_out in get_settings().model_prices:
        if key in name:
            return price_in, price_out
    if name not in _warned_unpriced:  # make a wrong $0 visible instead of silent
        _warned_unpriced.add(name)
        log.warning("No price configured for model %r; its cost is reported as $0. Set MODEL_PRICES_JSON.", model)
    return 0.0, 0.0


# Gemini bills cached (implicit or explicit cache) input tokens at 10% of the input price.
CACHE_READ_PRICE_RATIO = 0.10


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> float:
    """Cost of one call. ``input_tokens`` includes ``cache_read_tokens``, which are billed at the cache rate."""
    price_in, price_out = price_per_mtok(model)
    cached = min(max(cache_read_tokens, 0), input_tokens)
    uncached = input_tokens - cached
    total = uncached * price_in + cached * price_in * CACHE_READ_PRICE_RATIO + output_tokens * price_out
    return round(total / 1_000_000, 8)


@dataclass
class CallUsage:
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int | None = None
    purpose: str | None = None
    cache_read_tokens: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UsageTracker:
    """Collects usage for one unit of work (a chat turn or an upload)."""

    default_model: str = ""
    calls: list[CallUsage] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.handler = _UsageCallback(self)

    def record(self, model: str, input_tokens: int, output_tokens: int,
               latency_ms: int | None = None, purpose: str | None = None,
               cache_read_tokens: int = 0) -> CallUsage:
        input_tokens, output_tokens = int(input_tokens or 0), int(output_tokens or 0)
        cache_read_tokens = int(cache_read_tokens or 0)
        usage = CallUsage(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd(model, input_tokens, output_tokens, cache_read_tokens),
            latency_ms=latency_ms,
            purpose=purpose,
            cache_read_tokens=cache_read_tokens,
        )
        self.calls.append(usage)
        return usage

    @property
    def input_tokens(self) -> int:
        return sum(c.input_tokens for c in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(c.output_tokens for c in self.calls)

    @property
    def total_cost_usd(self) -> float:
        return round(sum(c.cost_usd for c in self.calls), 8)

    def summary(self) -> dict[str, Any]:
        return {
            "llm_calls": len(self.calls),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.total_cost_usd,
            "calls": [c.as_dict() for c in self.calls],
        }


class _UsageCallback(BaseCallbackHandler):
    """LangChain callback that records tokens, latency and cost of every chat-model call."""

    run_inline = True

    def __init__(self, tracker: UsageTracker) -> None:
        self._tracker = tracker
        self._started: dict[UUID, float] = {}

    def on_chat_model_start(self, serialized: dict[str, Any], messages: list, *, run_id: UUID, **kwargs: Any) -> None:
        self._started[run_id] = time.perf_counter()

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], *, run_id: UUID, **kwargs: Any) -> None:
        self._started[run_id] = time.perf_counter()

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        started = self._started.pop(run_id, None)
        latency_ms = int((time.perf_counter() - started) * 1000) if started else None
        input_tokens = output_tokens = cache_read = 0
        model = self._tracker.default_model
        for generations in response.generations:
            for gen in generations:
                message = getattr(gen, "message", None)
                if message is None:
                    continue
                usage = getattr(message, "usage_metadata", None) or {}
                input_tokens += int(usage.get("input_tokens", 0) or 0)
                output_tokens += int(usage.get("output_tokens", 0) or 0)  # includes reasoning tokens
                details = usage.get("input_token_details") or {}
                cache_read += int(details.get("cache_read", 0) or 0)
                meta = getattr(message, "response_metadata", None) or {}
                model = meta.get("model_name") or meta.get("model") or model
        self._tracker.record(model, input_tokens, output_tokens, latency_ms, cache_read_tokens=cache_read)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        self._started.pop(run_id, None)
