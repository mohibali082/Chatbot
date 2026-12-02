"""Expected answers for the eval set, computed from the raw ad rows in plain Python.

Uses app/data/metrics.py (reference definitions) rather than the SQL the agent
uses, so a bug in the agent's queries shows up as a failed check.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.data.metrics import aggregate_metrics, rank_ads
from app.data.periods import resolve_period
from scripts.seed_ads import APPROVED_CTAS, HOOK_RULE_VIOLATIONS


class GroundTruth:
    def __init__(self, ads: list[dict[str, Any]], today: date) -> None:
        self.ads = ads
        self.today = today

    # --- helpers -------------------------------------------------------------
    def _in_period(self, period: str) -> list[dict[str, Any]]:
        start, end = resolve_period(period, self.today)  # type: ignore[arg-type]
        if start is None:
            return list(self.ads)
        return [a for a in self.ads if start <= a["launched_on"] <= end]

    def _top(self, metric: str, period: str, n: int) -> list[dict[str, Any]]:
        return rank_ads(self._in_period(period), metric, descending=True, limit=n)

    # --- functions referenced from questions.yaml ----------------------------
    def top_ad_ids(self, metric: str, period: str, n: int) -> list[str]:
        return [a["ad_id"] for a in self._top(metric, period, n)]

    def top_values(self, metric: str, period: str, n: int, digits: int = 2) -> list[float]:
        return [round(a[metric], digits) for a in self._top(metric, period, n)]

    def lowest_cpp_among_top(self, metric: str, period: str, n: int) -> list[str]:
        top = self._top(metric, period, n)
        best = rank_ads(top, "cost_per_purchase", descending=False, limit=1)
        return [best[0]["ad_id"]]

    def lowest_cpp_value_among_top(self, metric: str, period: str, n: int) -> list[float]:
        top = self._top(metric, period, n)
        best = rank_ads(top, "cost_per_purchase", descending=False, limit=1)
        return [round(best[0]["cost_per_purchase"], 0)]

    def group_values(self, group_by: str, fields: list[str]) -> list[float]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for a in self.ads:
            groups.setdefault(a[group_by], []).append(a)
        values: list[float] = []
        for rows in groups.values():
            agg = aggregate_metrics(rows)
            values.extend(round(agg[f], 2) for f in fields)
        return values

    def unapproved_cta_ad_ids(self) -> list[str]:
        approved = {c.lower() for c in APPROVED_CTAS}
        return sorted(a["ad_id"] for a in self.ads if a["cta"].strip().lower() not in approved)

    def last_month_total(self, fields: list[str]) -> list[float]:
        agg = aggregate_metrics(self._in_period("last_month"))
        return [round(agg[f], 2) for f in fields]

    def hook_violation_rubric(self, n: int) -> str:
        lines = []
        for a in self._top("ctr_pct", "all_time", n):
            rules = HOOK_RULE_VIOLATIONS.get(a["hook"], [])
            verdict = f"breaks {', '.join(rules)}" if rules else "follows the guide (no clear violation)"
            lines.append(f'- {a["ad_id"]} hook "{a["hook"]}": {verdict}')
        return (
            "The answer checks the hooks of the five highest-CTR ads against the brand guide. Reference "
            "verdicts (rule IDs from the guide):\n" + "\n".join(lines) + "\n"
            "Pass if the answer covers all five ads, flags each violating hook with at least one of its listed "
            "rules (by ID or by clearly describing the rule), and does not claim a clean hook is a serious "
            "violation. Minor extra observations are fine."
        )

    def brief_target_rubric(self) -> str:
        roas = aggregate_metrics(self._in_period("last_month"))["roas"]
        met = "met" if roas >= 3.0 else "did NOT meet"
        return (
            f"The campaign brief sets a target ROAS of 3.0 or higher. Ads launched last month had an overall "
            f"ROAS of {roas:.2f} (total revenue / total spend), so they {met} the target. Pass if the answer "
            f"states the 3.0 target and correctly says the target was {met}."
        )

    def resolve(self, spec: Any) -> Any:
        """Turn a YAML spec ({fn: name, ...kwargs}) into a value; plain values pass through."""
        if isinstance(spec, dict) and "fn" in spec:
            kwargs = {k: v for k, v in spec.items() if k != "fn"}
            return getattr(self, spec["fn"])(**kwargs)
        return spec


_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> list[float]:
    values = []
    for raw in _NUMBER.findall(text):
        try:
            values.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return values


def contains_number(text_numbers: list[float], expected: float) -> bool:
    tolerance = max(0.011, abs(expected) * 0.005)
    return any(abs(v - expected) <= tolerance for v in text_numbers)
