"""Per-turn context for the system prompt: today's date, what ad data exists, and the user's uploads."""

from __future__ import annotations

from datetime import date

from app.data import ads_repo, docs_repo
from app.data.periods import resolve_period


async def build_turn_context(user_id: str, today: date) -> str:
    last_from, last_to = resolve_period("last_month", today)
    overview = await ads_repo.data_overview(user_id)
    documents = await docs_repo.list_documents(user_id)

    lines = [
        "## Context",
        f"Today is {today.isoformat()}. 'Last month' means {last_from.isoformat()} to {last_to.isoformat()}.",
        "",
        "### Ad data",
    ]
    if overview.get("ads"):
        campaigns = ", ".join(sorted(overview.get("campaigns") or []))
        lines.append(
            f"{overview['ads']} ads launched between {overview['first_launch']} and {overview['last_launch']}. "
            f"Campaigns: {campaigns}. Currency: PKR."
        )
    else:
        lines.append("No ad data for this user.")

    lines += ["", "### Uploaded material (newest first)"]
    if not documents:
        lines.append("None. If the user asks about an upload, tell them nothing has been uploaded yet.")
    for d in documents[:25]:
        status = d["status"]
        if status == "processing" or status == "queued":
            status = f"{status} ({d['progress']}%, {d.get('stage') or 'waiting'}) - not searchable yet"
        elif status == "failed":
            status = f"failed: {d.get('error') or 'unknown error'}"
        kind = d.get("doc_type") or d["kind"]
        summary = f" Summary: {d['summary']}" if d.get("summary") else ""
        lines.append(f"- {d['filename']} | document_id={d['id']} | type={kind} | status={status}.{summary}")
    return "\n".join(lines)
