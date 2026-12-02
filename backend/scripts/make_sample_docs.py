"""Create the sample upload material in ../sample_docs (committed; re-run to regenerate).

* lumen_brand_guide.pdf            a short (2-page) brand guide for the fictional brand Lumen Skincare.
                                   It has numbered rules (V*, H*, C*, A*, I*) and, on purpose,
                                   says nothing about discounts or pricing.
* winter_glow_campaign_brief.md    a campaign brief with KPI targets and a newsletter offer.

All content is original and fictional.

Usage:  python -m scripts.make_sample_docs [output_dir]
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

BRAND_GUIDE_HTML = """
<h1>Lumen Skincare Brand Guide</h1>
<p><i>Version 3.0. Owner: Brand team. Applies to every paid and organic ad, in every channel.</i></p>

<h2>1 About Lumen</h2>
<p>Lumen makes gentle, fragrance-free skincare for dry and sensitive skin. Our customers are busy
people aged 22 to 40 in Pakistan's cities who want a short routine that works with heat, dust and
air-conditioned offices. We earn trust by being honest, specific and kind.</p>
<p>Our promise in one line: comfortable skin, every day, without the fuss.</p>

<h2>2 Voice and tone</h2>
<p>We sound like a knowledgeable friend: warm, plain-spoken and confident, never pushy.</p>
<ul>
<li><b>V1</b> Talk to the customer as "you" and explain any technical term in plain words.</li>
<li><b>V2</b> Write in sentence case. Never write whole words in capital letters, except SPF and
ingredient abbreviations.</li>
<li><b>V3</b> Use at most one exclamation mark in an ad, and never in the hook.</li>
<li><b>V4</b> Do not use emoji in hooks or headlines.</li>
<li><b>V5</b> Prefer concrete details (texture, routine step, time of day) over vague praise.</li>
</ul>

<h2>3 Hooks</h2>
<p>The hook is the first line spoken or shown in an ad. It decides whether someone keeps watching,
so it carries the brand more than any other line.</p>
<ul>
<li><b>H1</b> Keep hooks to 12 words or fewer.</li>
<li><b>H2</b> Lead with a real customer moment or a concrete benefit.</li>
<li><b>H3</b> No superlatives or rankings: avoid "best", "#1", "ever", "miracle" and "perfect".</li>
<li><b>H4</b> No fear, shame or insecurity. Do not tell people their skin is failing, ageing or
ruined, and do not open with commands such as "Stop".</li>
<li><b>H5</b> Never name or allude to competitor brands.</li>
<li><b>H6</b> No clickbait formulas such as "doctors hate", "nobody talks about" or "you won't
believe".</li>
</ul>
<p>Good examples: "Three drops, and my morning routine got simpler". "What dry winter skin
actually needs".</p>

<h2>4 Product claims</h2>
<ul>
<li><b>C1</b> No medical claims. Never say a product cures, heals, treats or prevents a condition
such as acne, eczema or rosacea.</li>
<li><b>C2</b> Do not promise results within a time frame, for example "overnight" or "in three
days".</li>
<li><b>C3</b> "Dermatologist-tested" is approved. Do not say or imply that dermatologists or
doctors recommend or endorse Lumen.</li>
<li><b>C4</b> SPF claims must state the exact SPF of the product shown.</li>
<li><b>C5</b> Testimonials must come from real customers who agreed to be featured. Paid creators
must be labelled "Paid partnership".</li>
</ul>

<h2>5 Calls to action</h2>
<ul>
<li><b>A1</b> Use only approved CTAs: "Shop now", "Discover the range", "Find your routine" or
"Learn more".</li>
<li><b>A2</b> No artificial urgency or scarcity, such as "Last chance", "Hurry", "Only today" or
"Selling out fast".</li>
<li><b>A3</b> One CTA per ad.</li>
</ul>

<h2>6 Visual identity</h2>
<ul>
<li><b>I1</b> Show the Lumen logo within the first 3 seconds of every video and on every image ad.</li>
<li><b>I2</b> Burn captions into every video; most people watch with the sound off.</li>
<li><b>I3</b> Use the palette Lumen Sand (#F3E9DC), Deep Teal (#0F4C5C) and white. Do not use filters
or retouching that change skin texture.</li>
<li><b>I4</b> Show a range of skin tones, ages and genders across each campaign.</li>
</ul>

<h2>7 Formats and length</h2>
<p>Feed videos run 15 to 30 seconds and stories run 15 seconds or less. The product or a face must be
on screen within the first 2 seconds. Static ads carry at most 20 words of text.</p>

<h2>8 Review and approval</h2>
<p>Every ad is reviewed by the brand team at least 48 hours before launch. Send the final hook, CTA and
a frame from the first 3 seconds with each request. Questions go to brand@lumen.example.</p>
"""

BRAND_GUIDE_CSS = """
body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.4; }
h1 { font-size: 22pt; color: #0F4C5C; margin-bottom: 4pt; }
h2 { font-size: 15pt; color: #0F4C5C; margin-top: 16pt; margin-bottom: 4pt; }
p { margin-top: 4pt; margin-bottom: 4pt; }
li { margin-bottom: 3pt; }
"""

BRIEF_MD = """# Winter Glow 2026: campaign brief

Owner: Performance marketing. Status: approved for production.

## Objective

Grow first-time purchases of the Barrier Repair range during the winter months, when dry skin is the
most common customer complaint.

## Audience

Women and men aged 22 to 40 in Karachi, Lahore and Islamabad who follow skincare creators and have
bought skincare online in the last 6 months.

## Key message

Lumen Barrier Cream keeps skin comfortable through dry, heated indoor air, with a short routine that
fits a busy morning.

## Deliverables

- 6 feed videos (15 to 30 seconds), each with a different hook
- 4 static image ads
- 2 story cut-downs per video

## Budget and KPIs

- Total media budget: PKR 1,200,000
- Target ROAS: 3.0 or higher, measured across the campaign
- Target CTR: 1.5% or higher
- Target cost per purchase: PKR 1,500 or lower

## Offer

Newsletter subscribers get 15% off their first order with the code WARM15. The offer runs only in
email and on the landing page; it is not mentioned in paid social ads.

## Timeline

- Creative concepts due in week 1
- Brand review in week 2 (see the brand guide: 48 hours before launch)
- Launch in week 3, then weekly performance reviews
"""


def build_brand_guide(path: Path) -> None:
    story = pymupdf.Story(html=BRAND_GUIDE_HTML, user_css=BRAND_GUIDE_CSS)
    writer = pymupdf.DocumentWriter(str(path))
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (56, 56, -56, -64)
    more = True
    while more:
        device = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
    writer.close()

    # Running footer on every page (the parser should ignore it).
    doc = pymupdf.open(str(path))
    for number, page in enumerate(doc, start=1):
        page.insert_text((56, page.rect.height - 30), f"Lumen Skincare Brand Guide v3.0 | Page {number}",
                         fontsize=8, color=(0.4, 0.4, 0.4))
    doc.saveIncr()
    doc.close()


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    build_brand_guide(out_dir / "lumen_brand_guide.pdf")
    (out_dir / "winter_glow_campaign_brief.md").write_text(BRIEF_MD, encoding="utf-8")
    print(f"Wrote sample documents to {out_dir}")


if __name__ == "__main__":
    default = Path(__file__).resolve().parents[2] / "sample_docs"
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else default)
