"""Hybrid retrieval over uploaded documents: pgvector cosine + Postgres full-text,
merged with Reciprocal Rank Fusion (RRF).

Keyword search catches exact terms ("discount", "SPF 50"); vectors catch
paraphrases. Vector-only hits below ``retrieval_min_similarity`` are dropped,
so an off-topic question can return *no* passages, which lets the agent say
"the document doesn't cover this" instead of stretching unrelated text.
Every call is traced as a RETRIEVER span listing each passage and its scores.
"""

from __future__ import annotations

import json
import re
from typing import Any

from openinference.semconv.trace import OpenInferenceSpanKindValues

from app.core.config import get_settings
from app.data.db import get_pool, to_pgvector
from app.observability.cost import UsageTracker
from app.observability.tracing import set_output, span
from app.retrieval.citations import cite
from app.retrieval.embeddings import get_embedder

RRF_K = 60

_SQL = """
WITH vec AS (
    SELECT c.id,
           1 - (c.embedding <=> %(embedding)s::vector) AS similarity,
           row_number() OVER (ORDER BY c.embedding <=> %(embedding)s::vector) AS rank
    FROM chunks c JOIN documents d ON d.id = c.document_id
    WHERE c.user_id = %(user_id)s AND d.status = 'ready' {doc_filter}
    ORDER BY c.embedding <=> %(embedding)s::vector
    LIMIT %(candidates)s
),
kw AS (
    SELECT c.id,
           ts_rank_cd(c.tsv, q) AS keyword_score,
           row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q) DESC) AS rank
    FROM chunks c JOIN documents d ON d.id = c.document_id,
         websearch_to_tsquery('english', %(keywords)s) q
    WHERE c.user_id = %(user_id)s AND d.status = 'ready' {doc_filter} AND c.tsv @@ q
    ORDER BY keyword_score DESC
    LIMIT %(candidates)s
)
SELECT c.id AS chunk_id, c.document_id, d.filename, d.kind, d.doc_type, c.section, c.text,
       c.page_start, c.page_end, c.line_start, c.line_end, c.start_s, c.end_s,
       vec.similarity, vec.rank AS vector_rank, kw.keyword_score, kw.rank AS keyword_rank,
       COALESCE(1.0 / (%(rrf_k)s + vec.rank), 0) + COALESCE(1.0 / (%(rrf_k)s + kw.rank), 0) AS rrf_score
FROM vec FULL OUTER JOIN kw ON kw.id = vec.id
JOIN chunks c ON c.id = COALESCE(vec.id, kw.id)
JOIN documents d ON d.id = c.document_id
ORDER BY rrf_score DESC
"""


def keyword_query(query: str) -> str:
    """OR together the query's words for websearch_to_tsquery (stop words are dropped by Postgres)."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", query) if len(w) > 1]
    return " or ".join(words)


def _num(value: Any) -> float | None:
    return None if value is None else float(value)


async def search_chunks(
    user_id: str,
    query: str,
    *,
    document_id: str | None = None,
    top_k: int | None = None,
    tracker: UsageTracker | None = None,
) -> list[dict[str, Any]]:
    settings = get_settings()
    top_k = max(1, min(top_k or settings.retrieval_top_k, 15))
    with span(
        "hybrid_search",
        OpenInferenceSpanKindValues.RETRIEVER,
        input_value=query,
        attributes={"retrieval.document_id_filter": document_id or "all",
                    "retrieval.min_similarity": settings.retrieval_min_similarity},
    ) as current:
        embedding = await get_embedder().embed_query(query, tracker)
        keywords = keyword_query(query) or "zzzznomatch"
        doc_filter = "AND c.document_id = %(document_id)s" if document_id else ""
        params = {
            "embedding": to_pgvector(embedding), "user_id": user_id, "keywords": keywords,
            "candidates": settings.retrieval_candidates, "rrf_k": RRF_K, "document_id": document_id,
        }
        async with get_pool().connection() as conn:
            cur = await conn.execute(_SQL.format(doc_filter=doc_filter), params)
            rows = [dict(r) for r in await cur.fetchall()]

        kept: list[dict[str, Any]] = []
        dropped = 0
        for r in rows:
            similarity = _num(r["similarity"])
            keyword_hit = r["keyword_rank"] is not None
            if not keyword_hit and (similarity is None or similarity < settings.retrieval_min_similarity):
                dropped += 1
                continue
            location = {k: _num(r[k]) if k in ("start_s", "end_s") else r[k]
                        for k in ("page_start", "page_end", "line_start", "line_end", "start_s", "end_s")}
            kept.append({
                "chunk_id": r["chunk_id"],
                "document_id": str(r["document_id"]),
                "filename": r["filename"],
                "doc_type": r["doc_type"],
                "section": r["section"],
                "cite": cite(r["filename"], r["section"], **location),
                "text": r["text"],
                "similarity": round(similarity, 4) if similarity is not None else None,
                "keyword_match": keyword_hit,
                "rrf_score": round(float(r["rrf_score"]), 5),
                **{k: v for k, v in location.items() if v is not None},
            })
            if len(kept) >= top_k:
                break

        for i, item in enumerate(kept):
            prefix = f"retrieval.documents.{i}.document"
            current.set_attribute(f"{prefix}.id", str(item["chunk_id"]))
            current.set_attribute(f"{prefix}.content", item["text"])
            current.set_attribute(f"{prefix}.score", float(item["rrf_score"]))
            current.set_attribute(f"{prefix}.metadata", json.dumps({
                "cite": item["cite"], "similarity": item["similarity"], "keyword_match": item["keyword_match"],
            }))
        current.set_attribute("retrieval.candidates", len(rows))
        current.set_attribute("retrieval.dropped_below_threshold", dropped)
        set_output(current, {"returned": len(kept), "dropped_below_threshold": dropped,
                             "cites": [k["cite"] for k in kept]})
        return kept
