"""Generate and load synthetic ad performance data.

Deterministic: the same random seed gives the same ads. Launch dates are set
*relative to today* (or APP_TODAY), so "last month" always has data whenever
the project is run. Re-running replaces each user's ads.

Two demo users show data isolation:
  demo       Lumen Skincare (fictional), 40 ads. Matches sample_docs/lumen_brand_guide.pdf.
  northwind  Northwind Coffee (fictional), 30 ads.

The Lumen hooks are written together with the brand guide. Several high-CTR
"clickbait" hooks break specific guide rules (listed in HOOK_RULE_VIOLATIONS),
so "do our top-CTR hooks follow the brand guide?" has a real, checkable answer.

Usage:  python -m scripts.seed_ads            (also run by scripts/bootstrap.py)
"""

from __future__ import annotations

import asyncio
import calendar
import random
from dataclasses import dataclass
from datetime import date, timedelta

from app.core.config import get_settings
from app.data.db import close_pool, get_pool, open_pool

USERS = {"demo": "Lumen Skincare (demo)", "northwind": "Northwind Coffee"}

APPROVED_CTAS = ["Shop now", "Discover the range", "Find your routine", "Learn more"]
UNAPPROVED_CTAS = ["Buy now", "Hurry, order today", "Last chance - shop now", "Grab yours before they're gone"]

# Hook -> brand-guide rules it breaks (rule references from lumen_brand_guide.pdf).
HOOK_RULE_VIOLATIONS: dict[str, list[str]] = {
    "STOP scrolling if your skin feels tight": ["V2", "H4"],
    "The best moisturiser ever made, period.": ["H3"],
    "Dermatologists hate this one simple trick 😱": ["V4", "H6", "C3"],
    "Your skin is ageing faster than you think": ["H4"],
    "Why I ditched CeraVe for good": ["H5"],
    "This serum cures breakouts overnight!!!": ["C1", "C2", "V3"],
    "The #1 hydration secret nobody talks about": ["H3", "H6"],
    "I almost returned it, then my skin changed completely in three days flat and honestly I still can't believe it": ["H1", "C2"],
    "Miracle cream for perfect skin, guaranteed!": ["H3", "V3"],
    "You won't believe what this did to my dark spots 🤯": ["H6", "V4"],
}

CLEAN_HOOKS = [
    "I almost returned it, then…",
    "Three drops, and my morning routine got simpler",
    "What dry winter skin actually needs",
    "My bathroom shelf, before and after Lumen",
    "Hydration that lasts through a long shift",
    "Sunscreen you'll actually want to wear daily",
    "A gentle routine for sensitive skin",
    "Meet the serum our customers keep reordering",
    "Skincare that fits into a five-minute morning",
    "How Ayesha built a calmer skincare routine",
    "Light texture, no white cast, real SPF 50",
    "Your skin barrier, explained in 20 seconds",
    "Packed for travel, gentle enough for every day",
    "From tight and flaky to comfortable again",
    "What's inside our Barrier Cream, and why",
    "Swap one step for a calmer routine",
    "Gift sets for the people who never treat themselves",
    "Real customers, unfiltered skin",
    "Ceramides, niacinamide, nothing you don't need",
    "The moisturiser I keep in my desk drawer",
]

LUMEN_CAMPAIGNS = ["Hydration Hero", "Barrier Repair Launch", "Everyday SPF", "Real Skin Stories", "Winter Glow Gift Sets"]
LUMEN_ANGLES = {
    "video": ["customer testimonial", "product demo", "routine walkthrough", "founder story", "UGC unboxing",
              "ingredient explainer"],
    "image": ["static benefit card", "before/after still", "carousel", "flat lay", "quote card"],
}

NORTHWIND_CAMPAIGNS = ["Cold Brew Summer", "Office Subscriptions", "Single Origin Series"]
NORTHWIND_HOOKS = [
    "Your 3pm slump, solved in one sip", "Cold brew that tastes like a holiday",
    "Freshly roasted, at your desk by Monday", "Meet the farmers behind your morning cup",
    "Coffee your whole team will actually agree on", "Smooth, low-acid, no bitterness",
    "From bean to bag in 72 hours", "The office coffee upgrade nobody regrets",
    "Ethiopian single origin, bright and floral", "Iced latte at home in two minutes",
]
NORTHWIND_CTAS = ["Order now", "Start a subscription", "Learn more", "Shop now"]


@dataclass
class Ad:
    ad_id: str
    ad_name: str
    campaign: str
    format: str
    duration_s: int | None
    hook: str
    cta: str
    launched_on: date
    spend: float
    impressions: int
    clicks: int
    purchases: int
    revenue: float


def month_starts(today: date) -> list[date]:
    """First day of the three previous months and the current month, oldest first."""
    starts = [today.replace(day=1)]
    for _ in range(3):
        starts.insert(0, (starts[0] - timedelta(days=1)).replace(day=1))
    return starts


def launch_dates(rng: random.Random, today: date, per_month: list[int]) -> list[date]:
    dates: list[date] = []
    for start, count in zip(month_starts(today), per_month, strict=True):
        last_day = calendar.monthrange(start.year, start.month)[1]
        if start.year == today.year and start.month == today.month:
            last_day = today.day
        dates.extend(start.replace(day=rng.randint(1, last_day)) for _ in range(count))
    return dates


def _metrics(rng: random.Random, clickbait: bool) -> tuple[float, int, int, int, float]:
    spend = float(rng.randrange(40_000, 180_001, 500))
    cpm = rng.uniform(170, 320)
    impressions = int(spend / cpm * 1000)
    ctr = rng.uniform(2.6, 4.4) / 100 if clickbait else rng.uniform(0.8, 2.3) / 100
    clicks = max(1, round(impressions * ctr))
    cvr = rng.uniform(0.5, 1.4) / 100 if clickbait else rng.uniform(1.4, 3.6) / 100
    purchases = round(clicks * cvr)
    revenue = float(round(purchases * rng.uniform(2_600, 4_200), -1))
    return spend, impressions, clicks, purchases, revenue


def generate_lumen_ads(today: date) -> list[Ad]:
    rng = random.Random("lumen-skincare-v1")
    hooks = [(h, True) for h in HOOK_RULE_VIOLATIONS] + [(h, False) for h in CLEAN_HOOKS]
    hooks += [(h, False) for h in CLEAN_HOOKS[:10]]  # 40 slots in total
    rng.shuffle(hooks)
    dates = launch_dates(rng, today, per_month=[9, 9, 12, 10])
    unapproved_slots = set(rng.sample(range(40), 7))
    ads: list[Ad] = []
    for i, ((hook, clickbait), launched_on) in enumerate(zip(hooks, dates, strict=True)):
        fmt = "video" if rng.random() < 0.6 else "image"
        campaign = LUMEN_CAMPAIGNS[i % len(LUMEN_CAMPAIGNS)]
        spend, impressions, clicks, purchases, revenue = _metrics(rng, clickbait)
        cta = rng.choice(UNAPPROVED_CTAS) if i in unapproved_slots else rng.choice(APPROVED_CTAS)
        ads.append(Ad(
            ad_id="", ad_name=f"{campaign}, {rng.choice(LUMEN_ANGLES[fmt])}", campaign=campaign, format=fmt,
            duration_s=rng.choice([15, 20, 28, 30, 45, 60]) if fmt == "video" else None, hook=hook, cta=cta,
            launched_on=launched_on, spend=spend, impressions=impressions, clicks=clicks,
            purchases=purchases, revenue=revenue,
        ))
    # Edge case on purpose: a low-spend image ad with no purchases (cost per purchase is undefined).
    zero = next(a for a in ads if not HOOK_RULE_VIOLATIONS.get(a.hook) and a.format == "image")
    zero.spend, zero.purchases, zero.revenue = 12_000.0, 0, 0.0
    zero.impressions = int(zero.spend / 250 * 1000)
    zero.clicks = max(1, round(zero.impressions * 0.009))
    return _number(ads)


def generate_northwind_ads(today: date) -> list[Ad]:
    rng = random.Random("northwind-coffee-v1")
    dates = launch_dates(rng, today, per_month=[7, 7, 9, 7])
    ads: list[Ad] = []
    for i, launched_on in enumerate(dates):
        fmt = "video" if rng.random() < 0.5 else "image"
        campaign = NORTHWIND_CAMPAIGNS[i % len(NORTHWIND_CAMPAIGNS)]
        spend, impressions, clicks, purchases, revenue = _metrics(rng, clickbait=False)
        ads.append(Ad(
            ad_id="", ad_name=f"{campaign}, {'short video' if fmt == 'video' else 'static'} {i + 1}",
            campaign=campaign, format=fmt, duration_s=rng.choice([10, 15, 30]) if fmt == "video" else None,
            hook=rng.choice(NORTHWIND_HOOKS), cta=rng.choice(NORTHWIND_CTAS), launched_on=launched_on,
            spend=spend, impressions=impressions, clicks=clicks, purchases=purchases, revenue=revenue,
        ))
    return _number(ads)


def _number(ads: list[Ad]) -> list[Ad]:
    ads.sort(key=lambda a: (a.launched_on, a.hook))
    for n, ad in enumerate(ads, start=1):
        ad.ad_id = f"AD-{n:04d}"
    return ads


async def seed(today: date | None = None) -> dict[str, int]:
    today = today or get_settings().today()
    data = {"demo": generate_lumen_ads(today), "northwind": generate_northwind_ads(today)}
    async with get_pool().connection() as conn:
        async with conn.transaction():
            for user_id, display_name in USERS.items():
                await conn.execute(
                    "INSERT INTO users (id, display_name) VALUES (%s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name",
                    (user_id, display_name),
                )
            for user_id, ads in data.items():
                await conn.execute("DELETE FROM ads WHERE user_id = %s", (user_id,))
                async with conn.cursor() as cur:
                    await cur.executemany(
                        """INSERT INTO ads (user_id, ad_id, ad_name, campaign, format, duration_s, hook, cta,
                                            launched_on, spend, impressions, clicks, purchases, revenue)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        [(user_id, a.ad_id, a.ad_name, a.campaign, a.format, a.duration_s, a.hook, a.cta,
                          a.launched_on, a.spend, a.impressions, a.clicks, a.purchases, a.revenue) for a in ads],
                    )
    return {user_id: len(ads) for user_id, ads in data.items()}


async def _main() -> None:
    await open_pool()
    try:
        print("Seeded ads:", await seed())
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(_main())
