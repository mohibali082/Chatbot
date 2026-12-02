"""Agent tools over the ad performance table. All arithmetic happens in SQL."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.agent.tools.common import to_json, today_from, tool_error, user_id_from
from app.data import ads_repo
from app.data.ads_repo import AdFilters, GroupBy, SortMetric
from app.data.periods import Period, resolve_period

METRIC_NOTES = (
    "roas = revenue/spend; ctr_pct and cvr_pct are percentages; cost_per_purchase = spend/purchases "
    "(null when purchases = 0); money in PKR; metrics are lifetime totals per ad; dates filter launched_on."
)


class AdFilterArgs(BaseModel):
    period: Period | None = Field(
        default=None,
        description="Relative launch-date window, resolved by the tool (e.g. 'last_month' = previous calendar "
        "month). Use this for phrases like 'last month'. Do not combine with date_from/date_to.",
    )
    date_from: str | None = Field(default=None, description="Inclusive launch date lower bound, YYYY-MM-DD.")
    date_to: str | None = Field(default=None, description="Inclusive launch date upper bound, YYYY-MM-DD.")
    campaign: str | None = Field(default=None, description="Filter to campaigns whose name contains this text.")
    format: Literal["video", "image"] | None = Field(default=None, description="Filter by ad format.")
    ad_ids: list[str] | None = Field(
        default=None, description="Restrict to these ad IDs, e.g. the IDs of an earlier result set."
    )


class QueryAdsArgs(AdFilterArgs):
    sort_by: SortMetric = Field(default="roas", description="Metric to rank by.")
    order: Literal["desc", "asc"] = Field(default="desc", description="desc = highest first.")
    limit: int = Field(default=10, ge=1, le=100, description="Number of ads to return (e.g. 5 for 'top five').")


class AggregateAdsArgs(AdFilterArgs):
    group_by: GroupBy = Field(default="campaign", description="How to group ads; 'none' = one total row.")
    sort_by: Literal["roas", "ctr_pct", "cvr_pct", "cost_per_purchase", "spend", "revenue",
                     "impressions", "clicks", "purchases", "ad_count", "group"] = "spend"
    order: Literal["desc", "asc"] = "desc"


class GetAdsArgs(BaseModel):
    ad_ids: list[str] = Field(description="Ad IDs to fetch, e.g. ['AD-0003', 'AD-0017'].")


def _filters(args: AdFilterArgs, today: date) -> tuple[AdFilters, dict[str, Any]]:
    if args.period and (args.date_from or args.date_to):
        raise ValueError("Use either `period` or `date_from`/`date_to`, not both.")
    date_from = date_to = None
    if args.period:
        date_from, date_to = resolve_period(args.period, today)
    else:
        try:
            date_from = date.fromisoformat(args.date_from) if args.date_from else None
            date_to = date.fromisoformat(args.date_to) if args.date_to else None
        except ValueError as exc:
            raise ValueError("Dates must be in YYYY-MM-DD format.") from exc
    if date_from and date_to and date_from > date_to:
        raise ValueError("date_from is after date_to.")
    filters = AdFilters(date_from=date_from, date_to=date_to, campaign=args.campaign,
                        format=args.format, ad_ids=args.ad_ids)
    applied = {
        "launch_date_range": {
            "from": date_from.isoformat() if date_from else "all time",
            "to": date_to.isoformat() if date_to else "all time",
            "period": args.period,
        },
        "campaign_contains": args.campaign,
        "format": args.format,
        "ad_ids": filters.where("_")[1].get("ad_ids"),
    }
    return filters, {k: v for k, v in applied.items() if v is not None}


@tool("query_ads", args_schema=QueryAdsArgs, response_format="content_and_artifact")
async def query_ads(config: RunnableConfig, **kwargs: Any) -> tuple[str, dict[str, Any]]:
    """List individual ads with their metrics, filtered and ranked. Use for 'top/best/worst N ads',
    'which ads ...', and follow-ups about an earlier set of ads (pass their ad_ids)."""
    args = QueryAdsArgs(**kwargs)
    try:
        filters, applied = _filters(args, today_from(config))
    except ValueError as exc:
        return tool_error(str(exc))
    rows, total = await ads_repo.query_ads(user_id_from(config), filters, args.sort_by,
                                           args.order == "desc", args.limit)
    ad_ids = [r["ad_id"] for r in rows]
    payload = {
        "filters_applied": applied,
        "sorted_by": f"{args.sort_by} {args.order}",
        "total_matching_ads": total,
        "returned": len(rows),
        "ad_ids": ad_ids,
        "rows": rows,
        "notes": METRIC_NOTES,
    }
    if not rows:
        payload["message"] = "No ads match these filters."
    return to_json(payload), {"kind": "ads", "ad_ids": ad_ids}


@tool("aggregate_ads", args_schema=AggregateAdsArgs, response_format="content_and_artifact")
async def aggregate_ads(config: RunnableConfig, **kwargs: Any) -> tuple[str, dict[str, Any]]:
    """Totals and blended metrics for groups of ads (by campaign, format, CTA or launch month, or 'none'
    for one overall total). Use for totals, averages and comparisons between groups. Ratios are
    ratios of sums; mean_ad_* fields are plain averages of per-ad values."""
    args = AggregateAdsArgs(**kwargs)
    try:
        filters, applied = _filters(args, today_from(config))
    except ValueError as exc:
        return tool_error(str(exc))
    groups = await ads_repo.aggregate_ads(user_id_from(config), filters, args.group_by,
                                          args.sort_by, args.order == "desc")
    payload = {"filters_applied": applied, "group_by": args.group_by, "groups": groups, "notes": METRIC_NOTES}
    if not groups:
        payload["message"] = "No ads match these filters."
    return to_json(payload), {"kind": "aggregate"}


@tool("get_ads", args_schema=GetAdsArgs, response_format="content_and_artifact")
async def get_ads(config: RunnableConfig, ad_ids: list[str]) -> tuple[str, dict[str, Any]]:
    """Fetch full details (hook, CTA, format, duration, launch date, metrics) for specific ad IDs."""
    if not ad_ids:
        return tool_error("Provide at least one ad ID.")
    rows = await ads_repo.get_ads(user_id_from(config), ad_ids[:100])
    found = {r["ad_id"] for r in rows}
    missing = [a for a in (x.strip().upper() for x in ad_ids) if a not in found]
    payload = {"rows": rows, "not_found": missing, "notes": METRIC_NOTES}
    # Looking up details does not replace the "current result set" used for follow-ups.
    return to_json(payload), {"kind": "ads_detail"}


AD_TOOLS = [query_ads, aggregate_ads, get_ads]
