"""Run the evaluation set against a running Creative Copilot API.

    docker compose exec api python -m eval.run_eval [--min-pass-rate 0.8] [--only q02,q03]

Steps:
1. Upload the sample documents for the demo user (once; reuses ready copies).
2. Ask every question through the real HTTP API (follow-ups share a conversation).
3. Grade each answer: deterministic checks against ground truth computed from the
   database, plus an LLM judge for qualitative answers.
4. Print a table (pass/fail, latency, cost, trace link) and write eval/results/latest.json.
Exit code 1 if the pass rate is below --min-pass-rate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.llm import chat_model
from app.data import ads_repo
from app.data.db import close_pool, open_pool
from app.observability.cost import UsageTracker
from eval.ground_truth import GroundTruth, contains_number, numbers_in

HERE = Path(__file__).parent
SAMPLE_FILES = ["lumen_brand_guide.pdf", "winter_glow_campaign_brief.md"]
USER = "demo"


class Verdict(BaseModel):
    passed: bool = Field(description="True if the answer satisfies the rubric.")
    reason: str = Field(description="One or two sentences explaining the grade.")


JUDGE_PROMPT = """You are grading an AI assistant's answer for a marketing analytics product.

Question: {question}

Rubric (what a correct answer must do):
{rubric}

Answer to grade:
<answer>
{answer}
</answer>

Grade strictly against the rubric. Do not reward length or style."""


# --- HTTP helpers --------------------------------------------------------------------


async def ensure_documents(client: httpx.AsyncClient, docs_dir: Path, timeout_s: int) -> None:
    existing = {d["filename"]: d for d in (await client.get("/api/documents")).json()}
    pending: list[str] = []
    for name in SAMPLE_FILES:
        doc = existing.get(name)
        if doc and doc["status"] in ("ready", "processing", "queued"):
            if doc["status"] != "ready":
                pending.append(doc["id"])
            continue
        path = docs_dir / name
        with path.open("rb") as fh:
            resp = await client.post("/api/uploads", files={"file": (name, fh.read())})
        resp.raise_for_status()
        pending.append(resp.json()["id"])
        print(f"  uploaded {name}")
    deadline = time.monotonic() + timeout_s
    while pending:
        if time.monotonic() > deadline:
            raise SystemExit("Timed out waiting for sample documents to be processed.")
        await asyncio.sleep(3)
        still = []
        for doc_id in pending:
            doc = (await client.get(f"/api/uploads/{doc_id}")).json()
            if doc["status"] == "failed":
                raise SystemExit(f"Processing {doc['filename']} failed: {doc['error']}")
            if doc["status"] != "ready":
                still.append(doc_id)
        pending = still
    print("  sample documents are ready")


async def has_video(client: httpx.AsyncClient) -> bool:
    docs = (await client.get("/api/documents")).json()
    return any(d["kind"] == "video" and d["status"] == "ready" for d in docs)


# --- grading ---------------------------------------------------------------------------


async def judge(question: str, answer: str, rubric: str, tracker: UsageTracker) -> dict[str, Any]:
    model = chat_model(get_settings().judge_model, temperature=0.0).with_structured_output(Verdict)
    verdict = await model.ainvoke(JUDGE_PROMPT.format(question=question, rubric=rubric, answer=answer),
                                  config={"callbacks": [tracker.handler], "run_name": "eval_judge"})
    if not isinstance(verdict, Verdict):
        verdict = Verdict.model_validate(verdict)
    return {"passed": verdict.passed, "detail": verdict.reason}


async def run_check(check: dict[str, Any], question: str, answer: str, truth: GroundTruth,
                    tracker: UsageTracker) -> dict[str, Any]:
    kind = check["type"]
    found_numbers = numbers_in(answer)
    if kind == "ad_ids":
        expected = truth.resolve(check["expected"])
        mentioned = set(re.findall(r"AD-\d{4}", answer.upper()))
        missing = [a for a in expected if a not in mentioned]
        return {"passed": not missing, "detail": f"expected {expected}; missing {missing}"}
    if kind == "numbers":
        expected = truth.resolve(check["expected"])
        missing = [v for v in expected if not contains_number(found_numbers, v)]
        return {"passed": not missing, "detail": f"expected {expected}; missing {missing}"}
    if kind == "cites":
        ok = check["filename"].lower() in answer.lower()
        return {"passed": ok, "detail": f"citation to {check['filename']}"}
    if kind == "regex_count":
        count = len(re.findall(check["pattern"], answer))
        return {"passed": count >= check["min"], "detail": f"{count} matches (min {check['min']})"}
    if kind == "judge":
        return await judge(question, answer, truth.resolve(check["rubric"]), tracker)
    raise ValueError(f"Unknown check type {kind}")


# --- main ---------------------------------------------------------------------------------


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--docs-dir", default="/sample_docs")
    parser.add_argument("--min-pass-rate", type=float, default=0.0)
    parser.add_argument("--delay", type=float, default=3.0, help="seconds between questions (rate limits)")
    parser.add_argument("--only", default="", help="comma-separated question ids")
    args = parser.parse_args()

    questions = yaml.safe_load((HERE / "questions.yaml").read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only.split(","))
        questions = [q for q in questions if q["id"] in wanted]

    await open_pool()
    settings = get_settings()
    truth = GroundTruth(await ads_repo.all_ads_raw(USER), settings.today())
    judge_tracker = UsageTracker(default_model=settings.judge_model)
    results: list[dict[str, Any]] = []

    async with httpx.AsyncClient(base_url=args.api, headers={"X-User-Id": USER}, timeout=300) as client:
        health = (await client.get("/api/health")).json()
        if not health.get("llm_configured"):
            raise SystemExit("GEMINI_API_KEY is not configured in the API container.")
        print("Preparing sample documents...")
        await ensure_documents(client, Path(args.docs_dir), timeout_s=600)
        video_available = await has_video(client)

        conversations: dict[str, str] = {}
        for q in questions:
            if q.get("requires") == "video" and not video_available:
                results.append({"id": q["id"], "skipped": True, "reason": "no processed video uploaded"})
                print(f"- {q['id']}: skipped (no video)")
                continue
            conv_key = q.get("conversation", q["id"])
            if conv_key not in conversations:
                conversations[conv_key] = (await client.post("/api/conversations", json={})).json()["id"]
            started = time.perf_counter()
            resp = await client.post(f"/api/conversations/{conversations[conv_key]}/messages",
                                     params={"stream": "false"}, json={"message": q["question"]})
            turn = resp.json() if resp.status_code == 200 else {"error": resp.text}
            answer = turn.get("answer") or ""
            checks = []
            if turn.get("error"):
                checks.append({"type": "no_error", "passed": False, "detail": turn["error"]})
            for check in q["checks"]:
                try:
                    outcome = await run_check(check, q["question"], answer, truth, judge_tracker)
                except Exception as exc:
                    outcome = {"passed": False, "detail": f"check error: {exc}"}
                checks.append({"type": check["type"], **outcome})
            passed = all(c["passed"] for c in checks)
            # Concrete expected values for today's data (ad IDs, numbers), next to the written expectation.
            expected_values = {c["type"]: truth.resolve(c["expected"]) for c in q["checks"] if "expected" in c}
            results.append({
                "id": q["id"], "question": q["question"], "expected_answer": " ".join(q["expected_answer"].split()),
                "expected_values": expected_values, "passed": passed, "answer": answer, "checks": checks,
                "latency_s": round(time.perf_counter() - started, 1), "cost_usd": turn.get("cost_usd"),
                "tokens": (turn.get("input_tokens") or 0) + (turn.get("output_tokens") or 0),
                "trace_url": turn.get("trace_url"), "grounding": turn.get("grounding"),
            })
            mark = "PASS" if passed else "FAIL"
            print(f"- {q['id']}: {mark}  ({results[-1]['latency_s']}s, ${float(turn.get('cost_usd') or 0):.5f})")
            if expected_values:
                print(f"    expected: {expected_values}")
            for c in checks:
                if not c["passed"]:
                    print(f"    x {c['type']}: {c['detail']}")
            await asyncio.sleep(args.delay)

    await close_pool()
    graded = [r for r in results if not r.get("skipped")]
    pass_rate = sum(r["passed"] for r in graded) / len(graded) if graded else 0.0
    summary = {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "today": settings.today().isoformat(),
        "chat_model": settings.chat_model,
        "pass_rate": round(pass_rate, 3),
        "passed": sum(r["passed"] for r in graded),
        "graded": len(graded),
        "total_chat_cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in graded), 6),
        "judge_cost_usd": judge_tracker.total_cost_usd,
        "results": results,
    }
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "latest.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")

    print("\n| id | result | latency (s) | cost (USD) | trace |\n|---|---|---|---|---|")
    for r in results:
        if r.get("skipped"):
            print(f"| {r['id']} | skipped | | | |")
        else:
            print(f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['latency_s']} | "
                  f"{float(r.get('cost_usd') or 0):.5f} | {r.get('trace_url') or ''} |")
    print(f"\nPass rate: {summary['passed']}/{summary['graded']} = {pass_rate:.0%}. "
          f"Chat cost ${summary['total_chat_cost_usd']:.4f}, judge cost ${summary['judge_cost_usd']:.4f}.")
    print(f"Details: {out_dir / 'latest.json'}")
    return 0 if pass_rate >= args.min_pass_rate else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
