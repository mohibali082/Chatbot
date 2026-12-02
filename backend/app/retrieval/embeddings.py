"""Embedding clients. Gemini in production; tests install a deterministic fake."""

from __future__ import annotations

import math
import time
from typing import Protocol

from google.genai import errors as genai_errors
from google.genai import types as genai_types
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.core.config import get_settings
from app.core.llm import genai_client
from app.observability.cost import UsageTracker
from app.observability.tracing import set_llm_span_usage, span

_RETRYABLE_CODES = {429, 500, 502, 503, 504}
_BATCH_SIZE = 50


class Embedder(Protocol):
    model: str
    dim: int

    async def embed_documents(self, texts: list[str], tracker: UsageTracker | None = None) -> list[list[float]]: ...

    async def embed_query(self, text: str, tracker: UsageTracker | None = None) -> list[float]: ...


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def estimate_tokens(texts: list[str]) -> int:
    # The Gemini API does not return token counts for embeddings; ~4 chars per token.
    return sum(max(1, len(t) // 4) for t in texts)


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) in _RETRYABLE_CODES


class GeminiEmbedder:
    def __init__(self, model: str, dim: int) -> None:
        self.model = model
        self.dim = dim

    @retry(retry=retry_if_exception(_is_retryable), wait=wait_exponential(multiplier=2, min=2, max=40),
           stop=stop_after_attempt(5), reraise=True)
    async def _call(self, texts: list[str], task_type: str) -> list[list[float]]:
        response = await genai_client().aio.models.embed_content(
            model=self.model,
            contents=texts,
            config=genai_types.EmbedContentConfig(task_type=task_type, output_dimensionality=self.dim),
        )
        vectors = [normalize(list(e.values or [])) for e in (response.embeddings or [])]
        if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
            raise RuntimeError("Embedding response did not match the request (count or dimension).")
        return vectors

    async def _embed(self, texts: list[str], task_type: str, tracker: UsageTracker | None) -> list[list[float]]:
        vectors: list[list[float]] = []
        with span(
            "embed",
            OpenInferenceSpanKindValues.EMBEDDING,
            input_value={"task_type": task_type, "texts": len(texts), "first": texts[0][:200] if texts else ""},
            attributes={SpanAttributes.EMBEDDING_MODEL_NAME: self.model},
        ) as current:
            started = time.perf_counter()
            for i in range(0, len(texts), _BATCH_SIZE):
                vectors.extend(await self._call(texts[i : i + _BATCH_SIZE], task_type))
            tokens = estimate_tokens(texts)
            latency_ms = int((time.perf_counter() - started) * 1000)
            if tracker is not None:
                usage = tracker.record(self.model, tokens, 0, latency_ms, purpose="embedding")
                set_llm_span_usage(current, model=self.model, provider="google", input_tokens=tokens,
                                   output_tokens=0, cost=usage.cost_usd)
        return vectors

    async def embed_documents(self, texts: list[str], tracker: UsageTracker | None = None) -> list[list[float]]:
        if not texts:
            return []
        return await self._embed(texts, "RETRIEVAL_DOCUMENT", tracker)

    async def embed_query(self, text: str, tracker: UsageTracker | None = None) -> list[float]:
        return (await self._embed([text], "RETRIEVAL_QUERY", tracker))[0]


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        settings = get_settings()
        _embedder = GeminiEmbedder(settings.embedding_model, settings.embedding_dim)
    return _embedder


def set_embedder(embedder: Embedder | None) -> None:
    """Override the embedder (used by tests)."""
    global _embedder
    _embedder = embedder
