"""Agent tools over uploaded documents and videos."""

from __future__ import annotations

import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.agent.tools.common import to_json, tool_error, user_id_from
from app.data import docs_repo
from app.ingestion.enrich import RuleCategory
from app.retrieval.citations import cite
from app.retrieval.hybrid_search import search_chunks


def _valid_doc_id(document_id: str | None) -> str | None:
    if document_id is None:
        return None
    try:
        return str(uuid.UUID(document_id.strip()))
    except ValueError as exc:
        raise ValueError(f"'{document_id}' is not a document_id. Use an id from the uploaded-material list.") from exc


class SearchArgs(BaseModel):
    query: str = Field(description="What to look for, phrased as a topic or question, e.g. 'rules about discounts'.")
    document_id: str | None = Field(default=None, description="Limit the search to one document (its document_id).")
    top_k: int = Field(default=6, ge=1, le=15, description="Maximum passages to return.")


class RulesArgs(BaseModel):
    document_id: str | None = Field(default=None, description="Rules of one document; omit for all guideline documents.")
    category: RuleCategory | None = Field(default=None, description="Only rules in this category.")


class VideoArgs(BaseModel):
    document_id: str | None = Field(default=None, description="A video's document_id; omit for the latest video.")


@tool("search_documents", args_schema=SearchArgs, response_format="content_and_artifact")
async def search_documents(config: RunnableConfig, query: str, document_id: str | None = None,
                           top_k: int = 6) -> tuple[str, dict[str, Any]]:
    """Search the user's uploaded documents and videos (hybrid keyword + semantic search). Returns
    passages with a `cite` label to quote. An empty result means the material does not cover the topic."""
    try:
        doc_id = _valid_doc_id(document_id)
    except ValueError as exc:
        return tool_error(str(exc))
    results = await search_chunks(user_id_from(config), query, document_id=doc_id, top_k=top_k)
    payload: dict[str, Any] = {
        "query": query,
        "results": [
            {"cite": r["cite"], "document_id": r["document_id"], "doc_type": r["doc_type"], "text": r["text"],
             "similarity": r["similarity"], "keyword_match": r["keyword_match"]}
            for r in results
        ],
    }
    if not results:
        payload["message"] = (
            "No passage in the uploaded material is relevant to this query. Tell the user the material does "
            "not cover it; do not answer from general knowledge."
        )
    else:
        payload["guidance"] = "Use only passages that actually address the question; ignore loosely related ones."
    citations = [
        {"cite": r["cite"], "document_id": r["document_id"], "filename": r["filename"], "section": r["section"],
         "snippet": r["text"][:400], **{k: r[k] for k in ("page_start", "page_end", "line_start", "line_end",
                                                          "start_s", "end_s") if k in r}}
        for r in results
    ]
    return to_json(payload), {"kind": "passages", "citations": citations}


@tool("get_document_rules", args_schema=RulesArgs, response_format="content_and_artifact")
async def get_document_rules(config: RunnableConfig, document_id: str | None = None,
                             category: str | None = None) -> tuple[str, dict[str, Any]]:
    """List the rules extracted from the user's guideline documents (e.g. a brand guide), each with a
    `cite` label. Use for 'what are the rules', overviews, and for checking ads against the guide.
    For compliance checks omit `category`: hooks can break voice, claim and CTA rules too."""
    try:
        doc_id = _valid_doc_id(document_id)
    except ValueError as exc:
        return tool_error(str(exc))
    rules = await docs_repo.list_rules(user_id_from(config), doc_id, category)
    items = []
    citations = []
    for r in rules:
        label = cite(r["filename"], r["section"], page_start=r["page"], line_start=r["line_start"])
        items.append({"rule_ref": r["rule_ref"], "rule": r["rule"], "category": r["category"],
                      "cite": label, "document_id": r["document_id"]})
        citations.append({"cite": label, "document_id": r["document_id"], "filename": r["filename"],
                          "section": r["section"], "page_start": r["page"], "line_start": r["line_start"],
                          "snippet": r["rule"]})
    payload: dict[str, Any] = {"rules": items, "count": len(items)}
    if not items:
        payload["message"] = (
            "No rules were extracted from ready documents. If no guideline document was uploaded (or it is "
            "still processing), say so; you can also try search_documents."
        )
    return to_json(payload), {"kind": "rules", "citations": citations}


@tool("get_video_analysis", args_schema=VideoArgs, response_format="content_and_artifact")
async def get_video_analysis(config: RunnableConfig, document_id: str | None = None) -> tuple[str, dict[str, Any]]:
    """Get the analysis of an uploaded video: summary, opening hook, timestamped segments and key moments."""
    try:
        doc_id = _valid_doc_id(document_id)
    except ValueError as exc:
        return tool_error(str(exc))
    video = await docs_repo.get_video_analysis(user_id_from(config), doc_id)
    if not video or not video.get("analysis"):
        return to_json({"message": "No processed video was found for this user."}), {"kind": "video", "citations": []}
    a = video["analysis"]
    name = video["filename"]
    opening = a.get("opening", {})
    payload = {
        "document_id": video["id"],
        "filename": name,
        "duration_s": a.get("duration_s"),
        "summary": a.get("summary"),
        "summary_cite": cite(name, None, start_s=0, end_s=a.get("duration_s")),
        "opening": {**opening, "cite": cite(name, None, start_s=opening.get("start_s"), end_s=opening.get("end_s"))},
        "key_moments": [{**m, "cite": cite(name, None, start_s=m["t_s"])} for m in a.get("key_moments", [])],
        "segments": [{**s, "cite": cite(name, None, start_s=s["start_s"], end_s=s["end_s"])}
                     for s in a.get("segments", [])],
        "cta": a.get("cta"),
    }
    citations = [{"cite": m["cite"], "document_id": video["id"], "filename": name, "section": m["label"],
                  "start_s": m["t_s"], "snippet": m["description"]} for m in payload["key_moments"]]
    citations.append({"cite": payload["opening"]["cite"], "document_id": video["id"], "filename": name,
                      "section": "Opening hook", "start_s": opening.get("start_s"), "end_s": opening.get("end_s"),
                      "snippet": opening.get("spoken_text") or opening.get("on_screen_text") or opening.get("visual")})
    return to_json(payload), {"kind": "video", "citations": citations}


DOC_TOOLS = [search_documents, get_document_rules, get_video_analysis]
