"""Agent mode on questions that need two documents, and follow-up questions with and without
the rewrite, on the 8 sample documents (datasets/documents), as a user who may see them all.

    docker compose up -d postgres
    QDRANT_URL=:memory: python -m eval.agent_eval multi     # one search vs agent mode
    QDRANT_URL=:memory: python -m eval.agent_eval followup  # follow-up alone vs rewritten

Uses the configured LLM (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY). Results are written after
every question to results/agent_eval_<part>_<model>.json, and a rerun skips the questions
already there, so a run stopped by the free tier's daily limit resumes the next day.

An answer counts as right when it contains an accepted spelling of every fact the question
asks for (datasets/multi_part_eval.json, datasets/follow_up_eval.json); there is no LLM judge.
"Cited all" means its citations point at every document the question needs. LLM calls are
counted per request; a request the client retried counts once.
"""

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import openai
from sqlalchemy import func, select

from app import answer, demo, search
from app.answer import Answer, answer_stream
from app.auth import EVERYONE
from app.config import get_settings
from app.db import Document, SessionLocal, create_database_if_missing, create_tables
from app.followup import Turn
from eval.stats import mcnemar_exact, wilson

DATASETS = Path(__file__).parent / "datasets"
RESULTS = Path(__file__).parent / "results"
calls = 0


def count_calls() -> None:
    original = answer.create_completion

    async def counted(**request):
        global calls
        calls += 1
        return await original(**request)

    answer.create_completion = counted


def normalize(text: str) -> str:
    text = (
        text.lower()
        .replace("\u2011", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00a0", " ")
    )
    text = re.sub(r"(\d)\s+%", r"\1%", text)
    return re.sub(r"\s+", " ", text)


def facts_found(text: str, facts: list[list[str]]) -> list[bool]:
    plain = normalize(text)
    return [any(normalize(spelling) in plain for spelling in spellings) for spellings in facts]


def retry_after(error: openai.RateLimitError) -> float:
    try:
        return float(error.response.headers.get("retry-after", 60))
    except (AttributeError, TypeError, ValueError):
        return 60.0


async def ask(db, question: str, history: list[Turn] | None = None, agent: bool = False) -> dict:
    for _ in range(4):
        before, start = calls, time.perf_counter()
        try:
            final = None
            async for item in answer_stream(db, question, history, agent):
                if isinstance(item, Answer):
                    final = item
            return {
                "answer": final.text,
                "declined": final.declined,
                "cited": sorted({c.filename for c in final.citations}),
                "searches": final.searches,
                "standalone_question": final.standalone_question,
                "guardrails": final.guardrails,
                "llm_calls": calls - before,
                "seconds": round(time.perf_counter() - start, 1),
            }
        except openai.RateLimitError as error:
            wait = retry_after(error)
            if wait > 300:
                sys.exit(f"Daily limit reached (retry after {wait:.0f} s). Rerun later to resume.")
            print(f"rate limited, waiting {max(wait, 30):.0f} s", file=sys.stderr)
            await asyncio.sleep(max(wait, 30))
    raise RuntimeError("rate limited four times in a row")


def share(rows: list[dict], key: str) -> dict:
    k = sum(bool(row[key]) for row in rows)
    return {"k": k, "n": len(rows), "rate": round(k / len(rows), 3), "ci95": wilson(k, len(rows))}


def summary(records: list[dict], modes: tuple[str, str], keys: list[str]) -> dict:
    out = {}
    for mode in modes:
        rows = [r[mode] for r in records]
        out[mode] = {key: share(rows, key) for key in keys}
        out[mode]["mean_llm_calls"] = round(sum(r["llm_calls"] for r in rows) / len(rows), 2)
        out[mode]["mean_seconds"] = round(sum(r["seconds"] for r in rows) / len(rows), 1)
    first, second = modes
    only_first = sum(r[first]["right"] and not r[second]["right"] for r in records)
    only_second = sum(r[second]["right"] and not r[first]["right"] for r in records)
    out["paired_right"] = {
        f"only_{first}": only_first,
        f"only_{second}": only_second,
        "mcnemar_exact_p": round(mcnemar_exact(only_first, only_second), 4),
    }
    return out


async def run_multi(db, data: dict, records: list[dict], save, pause: float) -> None:
    done = {r["id"] for r in records}
    for q in data["questions"]:
        if q["id"] in done:
            continue
        row = {"id": q["id"], "question": q["question"], "documents": q["documents"]}
        for mode, agent in (("standard", False), ("agent", True)):
            result = await ask(db, q["question"], agent=agent)
            found = facts_found(result["answer"], q["facts"])
            result.update(
                facts_found=sum(found),
                facts=len(found),
                right=all(found),
                cited_all=set(q["documents"]) <= set(result["cited"]),
            )
            row[mode] = result
            await asyncio.sleep(pause)
        records.append(row)
        save(summary(records, ("standard", "agent"), ["right", "cited_all", "declined"]))
        s, a = row["standard"], row["agent"]
        print(f"{q['id']}: standard right={s['right']} agent right={a['right']} {a['searches']}")


async def run_followup(db, data: dict, records: list[dict], save, pause: float) -> None:
    done = {r["id"] for r in records}
    for conv in data["conversations"]:
        if conv["id"] in done:
            continue
        row = {"id": conv["id"], "follow_up": conv["follow_up"], "document": conv["document"]}
        history = [Turn(conv["first"]["question"], conv["first"]["answer"])]
        for mode, turns in (("alone", None), ("rewritten", history)):
            result = await ask(db, conv["follow_up"], turns)
            searched = result["standalone_question"] or conv["follow_up"]
            hits = await search.hybrid_search(db, searched)
            found = facts_found(result["answer"], conv["facts"])
            result.update(
                retrieved=conv["document"] in {hit.filename for hit in hits},
                facts_found=sum(found),
                facts=len(found),
                right=all(found),
            )
            row[mode] = result
            await asyncio.sleep(pause)
        records.append(row)
        save(summary(records, ("alone", "rewritten"), ["right", "retrieved", "declined"]))
        a, r = row["alone"], row["rewritten"]
        print(f"{conv['id']}: alone right={a['right']} rewritten right={r['right']}")


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    name = "follow_up_eval.json" if args.part == "followup" else "multi_part_eval.json"
    data = json.loads((DATASETS / name).read_text())
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"agent_eval_{args.part}_{settings.llm_model.split('/')[-1]}.json"
    records = json.loads(out.read_text())["records"] if out.exists() else []

    def save(stats: dict) -> None:
        report = {
            "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "model": settings.llm_model,
            "settings": {
                "answer_top_k": settings.answer_top_k,
                "min_rerank_score": settings.min_rerank_score,
                "agent_max_rounds": settings.agent_max_rounds,
                "agent_max_searches": settings.agent_max_searches,
                "agent_hits_per_search": settings.agent_hits_per_search,
                "agent_max_passages": settings.agent_max_passages,
                "guardrails": settings.guardrails,
            },
            "summary": stats,
            "records": records,
        }
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False))

    count_calls()
    await create_database_if_missing()
    await create_tables(drop_first=True)
    search.vector_store.cache_clear()
    expected = await demo.seed(DATASETS / "documents")
    async with SessionLocal(EVERYONE) as db:
        found = await db.scalar(select(func.count(Document.id)))
        if found != expected:  # another run seeded the same database: passages would repeat
            sys.exit(f"{found} documents, expected {expected}: set another EVAL_DATABASE_URL")
        print(f"indexed {found} documents", file=sys.stderr)
        run = run_multi if args.part == "multi" else run_followup
        await run(db, data, records, save, args.pause)
    print(json.dumps(json.loads(out.read_text())["summary"], indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=["multi", "followup"])
    parser.add_argument("--pause", type=float, default=15.0, help="seconds between LLM runs")
    asyncio.run(main(parser.parse_args()))
