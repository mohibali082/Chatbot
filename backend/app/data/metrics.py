"""Reference metric definitions in plain Python.

Production queries compute these in SQL (see ads_repo.py). This module is the
independent reference used by unit tests and by the evaluation script to
compute expected answers, so a bug in the SQL cannot hide behind itself.

Definitions (from the brief, plus standard ones):
  ROAS               = revenue / spend
  CTR (%)            = 100 * clicks / impressions
  CVR (%)            = 100 * purchases / clicks
  cost per purchase  = spend / purchases      (undefined when purchases = 0)
  CPC                = spend / clicks
  CPM                = 1000 * spend / impressions
Aggregates are ratios of sums (e.g. total revenue / total spend), never
averages of per-ad ratios.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any


def _f(value: Any) -> float:
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def ratio(numerator: float, denominator: float, scale: float = 1.0) -> float | None:
    if denominator == 0:
        return None
    return scale * numerator / denominator


def ad_metrics(ad: Mapping[str, Any]) -> dict[str, float | None]:
    spend, revenue = _f(ad["spend"]), _f(ad["revenue"])
    impressions, clicks, purchases = int(ad["impressions"]), int(ad["clicks"]), int(ad["purchases"])
    return {
        "roas": ratio(revenue, spend),
        "ctr_pct": ratio(clicks, impressions, 100.0),
        "cvr_pct": ratio(purchases, clicks, 100.0),
        "cost_per_purchase": ratio(spend, purchases),
        "cpc": ratio(spend, clicks),
        "cpm": ratio(spend, impressions, 1000.0),
    }


def aggregate_metrics(ads: Iterable[Mapping[str, Any]]) -> dict[str, float | int | None]:
    rows = list(ads)
    spend = sum(_f(a["spend"]) for a in rows)
    revenue = sum(_f(a["revenue"]) for a in rows)
    impressions = sum(int(a["impressions"]) for a in rows)
    clicks = sum(int(a["clicks"]) for a in rows)
    purchases = sum(int(a["purchases"]) for a in rows)
    return {
        "ad_count": len(rows),
        "spend": spend,
        "revenue": revenue,
        "impressions": impressions,
        "clicks": clicks,
        "purchases": purchases,
        "roas": ratio(revenue, spend),
        "ctr_pct": ratio(clicks, impressions, 100.0),
        "cvr_pct": ratio(purchases, clicks, 100.0),
        "cost_per_purchase": ratio(spend, purchases),
    }


def rank_ads(
    ads: Iterable[Mapping[str, Any]], metric: str, *, descending: bool = True, limit: int | None = None
) -> list[dict[str, Any]]:
    """Sort ads by a derived metric. Ads where the metric is undefined go last; ties break on ad_id."""
    enriched = [{**dict(a), **ad_metrics(a)} for a in ads]
    defined = [a for a in enriched if a[metric] is not None]
    undefined = [a for a in enriched if a[metric] is None]
    defined.sort(key=lambda a: a["ad_id"])
    defined.sort(key=lambda a: a[metric], reverse=descending)
    undefined.sort(key=lambda a: a["ad_id"])
    ranked = defined + undefined
    return ranked[:limit] if limit is not None else ranked
