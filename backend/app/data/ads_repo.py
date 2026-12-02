"""Read-only queries over the ``ads`` table. All metrics are computed in SQL.

Column and sort names come from fixed whitelists, never from user or LLM
input. Values are always passed as bound parameters.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from app.data.db import get_pool

SortMetric = Literal[
    "roas", "ctr_pct", "cvr_pct", "cost_per_purchase", "cpc", "cpm",
    "spend", "revenue", "impressions", "clicks", "purchases", "launched_on",
]
GroupBy = Literal["campaign", "format", "cta", "launch_month", "none"]

_SORTABLE: dict[str, str] = {name: name for name in SortMetric.__args__}  # type: ignore[attr-defined]
_GROUP_EXPR: dict[str, str] = {
    "campaign": "campaign",
    "format": "format",
    "cta": "cta",
    "launch_month": "to_char(launched_on, 'YYYY-MM')",
    "none": "'all ads'",
}
_AGG_SORTABLE = {
    "roas", "ctr_pct", "cvr_pct", "cost_per_purchase", "spend", "revenue",
    "impressions", "clicks", "purchases", "ad_count", "group",
}

_METRICS_SQL = """
    revenue / NULLIF(spend, 0)                  AS roas,
    100.0 * clicks / NULLIF(impressions, 0)     AS ctr_pct,
    100.0 * purchases / NULLIF(clicks, 0)       AS cvr_pct,
    spend / NULLIF(purchases, 0)                AS cost_per_purchase,
    spend / NULLIF(clicks, 0)                   AS cpc,
    1000.0 * spend / NULLIF(impressions, 0)     AS cpm
"""

AD_COLUMNS = (
    "ad_id, ad_name, campaign, format, duration_s, hook, cta, launched_on, "
    "spend, impressions, clicks, purchases, revenue"
)


@dataclass
class AdFilters:
    date_from: date | None = None
    date_to: date | None = None
    campaign: str | None = None
    format: Literal["video", "image"] | None = None
    ad_ids: list[str] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def where(self, user_id: str) -> tuple[str, dict[str, Any]]:
        clauses = ["user_id = %(user_id)s"]
        params: dict[str, Any] = {"user_id": user_id}
        if self.date_from:
            clauses.append("launched_on >= %(date_from)s")
            params["date_from"] = self.date_from
        if self.date_to:
            clauses.append("launched_on <= %(date_to)s")
            params["date_to"] = self.date_to
        if self.campaign:
            clauses.append("campaign ILIKE %(campaign)s")
            escaped = self.campaign.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params["campaign"] = f"%{escaped}%"
        if self.format:
            clauses.append("format = %(format)s")
            params["format"] = self.format
        if self.ad_ids:
            clauses.append("ad_id = ANY(%(ad_ids)s)")
            params["ad_ids"] = [a.strip().upper() for a in self.ad_ids]
        return " AND ".join(clauses), params


def _clean(value: Any, digits: int | None = None) -> Any:
    """Convert DB types to JSON-friendly values, rounding derived metrics."""
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float) and digits is not None:
        return round(value, digits)
    if isinstance(value, date):
        return value.isoformat()
    return value


_ROUNDING = {
    "roas": 2, "ctr_pct": 2, "cvr_pct": 2, "cost_per_purchase": 0, "cpc": 2, "cpm": 0,
    "spend": 0, "revenue": 0, "mean_ad_roas": 2, "mean_ad_ctr_pct": 2,
}


def _row(record: dict[str, Any]) -> dict[str, Any]:
    return {k: _clean(v, _ROUNDING.get(k)) for k, v in record.items()}


async def query_ads(
    user_id: str,
    filters: AdFilters,
    sort_by: SortMetric = "roas",
    descending: bool = True,
    limit: int = 10,
) -> tuple[list[dict[str, Any]], int]:
    """Return (rows, total_matching). Undefined metrics sort last; ties break on ad_id."""
    if sort_by not in _SORTABLE:
        raise ValueError(f"Unsupported sort_by: {sort_by}")
    where, params = filters.where(user_id)
    params["limit"] = max(1, min(int(limit), 100))
    direction = "DESC" if descending else "ASC"
    sql = f"""
        WITH m AS (
            SELECT {AD_COLUMNS}, {_METRICS_SQL}
            FROM ads WHERE {where}
        )
        SELECT *, count(*) OVER () AS total_matching
        FROM m
        ORDER BY {_SORTABLE[sort_by]} {direction} NULLS LAST, ad_id
        LIMIT %(limit)s
    """
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        records = await cur.fetchall()
    total = int(records[0]["total_matching"]) if records else 0
    rows = []
    for r in records:
        r = dict(r)
        r.pop("total_matching", None)
        rows.append(_row(r))
    return rows, total


async def aggregate_ads(
    user_id: str,
    filters: AdFilters,
    group_by: GroupBy = "campaign",
    sort_by: str = "spend",
    descending: bool = True,
) -> list[dict[str, Any]]:
    if group_by not in _GROUP_EXPR:
        raise ValueError(f"Unsupported group_by: {group_by}")
    if sort_by not in _AGG_SORTABLE:
        raise ValueError(f"Unsupported sort_by: {sort_by}")
    where, params = filters.where(user_id)
    direction = "DESC" if descending else "ASC"
    order_col = '"group"' if sort_by == "group" else sort_by
    sql = f"""
        SELECT {_GROUP_EXPR[group_by]}                              AS "group",
               count(*)                                            AS ad_count,
               sum(spend)                                          AS spend,
               sum(revenue)                                        AS revenue,
               sum(impressions)::bigint                            AS impressions,
               sum(clicks)::bigint                                 AS clicks,
               sum(purchases)::bigint                              AS purchases,
               sum(revenue) / NULLIF(sum(spend), 0)                AS roas,
               100.0 * sum(clicks) / NULLIF(sum(impressions), 0)   AS ctr_pct,
               100.0 * sum(purchases) / NULLIF(sum(clicks), 0)     AS cvr_pct,
               sum(spend) / NULLIF(sum(purchases), 0)              AS cost_per_purchase,
               avg(revenue / NULLIF(spend, 0))                     AS mean_ad_roas,
               avg(100.0 * clicks / NULLIF(impressions, 0))        AS mean_ad_ctr_pct,
               array_agg(ad_id ORDER BY ad_id)                     AS ad_ids
        FROM ads WHERE {where}
        GROUP BY 1
        ORDER BY {order_col} {direction} NULLS LAST, 1
    """
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        return [_row(dict(r)) for r in await cur.fetchall()]


async def get_ads(user_id: str, ad_ids: list[str]) -> list[dict[str, Any]]:
    where, params = AdFilters(ad_ids=ad_ids).where(user_id)
    sql = f"SELECT {AD_COLUMNS}, {_METRICS_SQL} FROM ads WHERE {where} ORDER BY ad_id"
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        return [_row(dict(r)) for r in await cur.fetchall()]


async def all_ads_raw(user_id: str) -> list[dict[str, Any]]:
    """Unrounded rows, for the eval script's independent ground truth."""
    async with get_pool().connection() as conn:
        cur = await conn.execute(f"SELECT {AD_COLUMNS} FROM ads WHERE user_id = %s ORDER BY ad_id", (user_id,))
        return [dict(r) for r in await cur.fetchall()]


async def data_overview(user_id: str) -> dict[str, Any]:
    """Small summary injected into the agent prompt so it knows what data exists."""
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            """SELECT count(*) AS ads, min(launched_on) AS first_launch, max(launched_on) AS last_launch,
                      array_agg(DISTINCT campaign) AS campaigns
               FROM ads WHERE user_id = %s""",
            (user_id,),
        )
        row = await cur.fetchone()
    return _row(dict(row)) if row else {"ads": 0}
