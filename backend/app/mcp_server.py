"""Expose the agent's tools over MCP (Model Context Protocol), so other agents can use them.

The MCP tools call the *same* LangChain tool objects the LangGraph agent uses,
so behaviour (SQL metrics, citations, user scoping) is identical. The user is
fixed per server process via MCP_USER_ID; tools never take a user argument.

Run:  python -m app.mcp_server          (streamable HTTP on :8765, path /mcp)
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastmcp import FastMCP

from app.agent.tools.ads import aggregate_ads as _aggregate_ads
from app.agent.tools.ads import get_ads as _get_ads
from app.agent.tools.ads import query_ads as _query_ads
from app.agent.tools.docs import get_document_rules as _get_document_rules
from app.agent.tools.docs import get_video_analysis as _get_video_analysis
from app.agent.tools.docs import search_documents as _search_documents
from app.core.config import get_settings
from app.data.ads_repo import GroupBy, SortMetric
from app.data.db import close_pool, open_pool
from app.data.periods import Period
from app.observability.tracing import setup_tracing, shutdown_tracing

USER_ID = os.environ.get("MCP_USER_ID", "demo")


@asynccontextmanager
async def lifespan(_server: FastMCP):
    setup_tracing("mcp")
    await open_pool()
    try:
        yield {}
    finally:
        await close_pool()
        shutdown_tracing()


mcp = FastMCP(
    "creative-copilot",
    instructions="Ad performance data (metrics computed in SQL) and the user's uploaded brand material, with citations.",
    lifespan=lifespan,
)


async def _call(tool: Any, args: dict[str, Any]) -> dict[str, Any]:
    config = {"configurable": {"user_id": USER_ID, "today": get_settings().today().isoformat()}}
    content = await tool.ainvoke({k: v for k, v in args.items() if v is not None}, config=config)
    return json.loads(content) if isinstance(content, str) else content


@mcp.tool
async def query_ads(period: Period | None = None, date_from: str | None = None, date_to: str | None = None,
                    campaign: str | None = None, format: Literal["video", "image"] | None = None,
                    ad_ids: list[str] | None = None, sort_by: SortMetric = "roas",
                    order: Literal["desc", "asc"] = "desc", limit: int = 10) -> dict[str, Any]:
    """List ads with ROAS, CTR, CVR, cost per purchase etc., filtered and ranked."""
    return await _call(_query_ads, locals())


@mcp.tool
async def aggregate_ads(group_by: GroupBy = "campaign", period: Period | None = None, date_from: str | None = None,
                        date_to: str | None = None, campaign: str | None = None,
                        format: Literal["video", "image"] | None = None, ad_ids: list[str] | None = None) -> dict[str, Any]:
    """Totals and blended metrics per campaign, format, CTA or launch month."""
    return await _call(_aggregate_ads, locals())


@mcp.tool
async def get_ads(ad_ids: list[str]) -> dict[str, Any]:
    """Full details (hook, CTA, metrics) for specific ads."""
    return await _call(_get_ads, {"ad_ids": ad_ids})


@mcp.tool
async def search_documents(query: str, document_id: str | None = None, top_k: int = 6) -> dict[str, Any]:
    """Hybrid search over uploaded documents; each passage has a citation label."""
    return await _call(_search_documents, locals())


@mcp.tool
async def get_document_rules(document_id: str | None = None) -> dict[str, Any]:
    """Rules extracted from uploaded guideline documents, with citations."""
    return await _call(_get_document_rules, locals())


@mcp.tool
async def get_video_analysis(document_id: str | None = None) -> dict[str, Any]:
    """Summary, opening hook and timestamped key moments of an uploaded video."""
    return await _call(_get_video_analysis, locals())


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8765")))
