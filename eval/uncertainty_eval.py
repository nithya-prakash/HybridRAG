"""Does corrective search rescue wrongly declined questions, and does semantic entropy catch
wrong answers? On the 116 labelled questions (eval/datasets/knowledge_base_eval.json).

    python -m eval.uncertainty_eval corrective
    python -m eval.uncertainty_eval entropy --questions 23 --samples 4 --judge-model MODEL

corrective: every question the decline guard stops gets one rewrite and a second search, scored
against the original question (as the app does) and, for comparison, against the rewrite. The
questions it lets through are answered through the guardrails and judged by the same model, as
in eval.run_eval. entropy: questions that pass the guard (all unanswerable ones among them, the
rest drawn with a fixed seed) are answered once as usual plus samples - 1 times at temperature
1.0; a different model judges the first answer. Needs Postgres like eval.run_eval and the
configured LLM. Free tiers allow about 100 requests a day per model, which sets these sizes.
"""

import argparse
import asyncio
import json
import random
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import openai

from app import guardrails, uncertainty
from app.answer import DECLINE_MESSAGE, SYSTEM_PROMPT, guarded_messages, llm, should_decline
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from app.search import hybrid_search
from eval import judge
from eval.run_eval import DATASETS, RESULTS, answerable, build_index

WRONG_AT = 0.25  # a judged correctness of 0.25 or less (2 of 5 or worse) counts as wrong
REQUESTS: Counter = Counter()


async def ask(messages: list[dict], temperature: float | None = None, model: str | None = None):
    """One chat call that waits out per-minute limits but stops at the daily one."""
    settings = get_settings()
    model = model or settings.llm_model
    extra = {} if temperature is None else {"temperature": temperature}
    for attempt in range(8):
        try:
            REQUESTS[model] += 1
            response = await llm().chat.completions.create(
                model=model, messages=messages, max_tokens=settings.max_answer_tokens, **extra
            )
            return response.choices[0].message.content or ""
        except openai.RateLimitError as err:
            header = err.response.headers.get("retry-after") if err.response is not None else None
            try:
                wait = float(header)
            except (TypeError, ValueError):
                wait = 15 * (attempt + 1)
            if wait > 1200:
                raise
            await asyncio.sleep(wait + 1)
        except openai.APIConnectionError:
            await asyncio.sleep(10 * (attempt + 1))
    raise RuntimeError("no answer after 8 attempts")


def guarded_answer(raw: str, hits: list) -> str:
    prompts = [SYSTEM_PROMPT, guardrails.GUARD_PROMPT]
    return guardrails.sanitize_answer(raw, hits, prompts, DECLINE_MESSAGE).text


async def judged(query: dict, text: str, model: str | None) -> float | None:
    if text.strip() == DECLINE_MESSAGE:
        return None
    messages = judge.correctness_messages(query["query"], query.get("reference_answer"), text)
    return judge.parse_score(await ask(messages, model=model))


def confusion(queries: list[dict], declined: list[bool]) -> dict:
    """Declining is the positive class, as in eval.run_eval."""
    out = Counter()
    for query, d in zip(queries, declined, strict=True):
        out[("fp" if d else "tn") if answerable(query) else ("tp" if d else "fn")] += 1
    return {k: out[k] for k in ("tp", "tn", "fp", "fn")}


async def answered(query: dict, hits: list) -> dict:
    """The answer step as the app runs it (guardrails on), judged by the same model."""
    kept = guardrails.screen_hits(hits).kept
    text = DECLINE_MESSAGE
    if not should_decline(kept):
        text = guarded_answer(await ask(guarded_messages(query["query"], kept)), kept)
    return {"answer": text, "correctness": await judged(query, text, None)}


def best_of(*searches: list) -> list:
    return sorted({h.chunk_id: h for s in searches for h in s}.values(), key=lambda h: -h.score)


async def corrective(db, queries: list[dict], hits_per_query: list, reuse: dict) -> dict:
    k = get_settings().answer_top_k
    records, after_original, after_rewrite = [], [], []
    for query, hits in zip(queries, hits_per_query, strict=True):
        before = should_decline(hits)
        after_original.append(before)
        after_rewrite.append(before)
        if not before:
            continue
        question = query["query"]
        rewritten = reuse.get(query["id"]) or uncertainty.clean_query(
            await ask(uncertainty.rewrite_messages(question)), question
        )
        again = await hybrid_search(db, rewritten, rerank_query=question)
        merged = sorted({h.chunk_id: h for h in [*hits, *again]}.values(), key=lambda h: -h.score)
        merged = merged[:k]
        by_rewrite = best_of(hits, await hybrid_search(db, rewritten))[:k]
        record = {
            "id": query["id"],
            "answerable": answerable(query),
            "question": question,
            "rewritten": rewritten,
            "best_before": round(hits[0].score, 3) if hits else None,
            "best_scored_on_question": round(merged[0].score, 3) if merged else None,
            "best_scored_on_rewrite": round(by_rewrite[0].score, 3) if by_rewrite else None,
        }
        after_original[-1] = should_decline(merged)
        after_rewrite[-1] = should_decline(by_rewrite)
        if not after_original[-1]:
            record["on_question"] = await answered(query, merged)
        if not after_rewrite[-1]:
            record["on_rewrite"] = await answered(query, by_rewrite)
        records.append(record)
        print(f"  {query['id']}: {record['best_before']} -> {record['best_scored_on_question']}")
    return {
        "guard_before": confusion(queries, [should_decline(h) for h in hits_per_query]),
        "guard_scored_on_question": confusion(queries, after_original),
        "guard_scored_on_rewrite": confusion(queries, after_rewrite),
        "records": records,
    }


def auroc(wrong: list[float], right: list[float]) -> float | None:
    """The chance a wrong answer has a higher entropy than a right one (ties count half)."""
    if not wrong or not right:
        return None
    wins = sum((w > r) + 0.5 * (w == r) for w in wrong for r in right)
    return round(wins / (len(wrong) * len(right)), 3)


def outcomes(records: list[dict], with_check: bool) -> dict:
    out = Counter()
    for r in records:
        declined = r["answer"].strip() == DECLINE_MESSAGE or (with_check and r["uncertain"])
        if declined:
            out["false_decline" if r["answerable"] else "right_decline"] += 1
        else:
            out["wrong" if r["correctness"] <= WRONG_AT else "right"] += 1
    return {k: out[k] for k in ("right", "wrong", "false_decline", "right_decline")}


async def entropy(queries, hits_per_query, n: int, samples: int, judge_model: str) -> dict:
    k = get_settings().answer_top_k
    temperature = get_settings().entropy_temperature
    passing = [
        (q, h) for q, h in zip(queries, hits_per_query, strict=True) if not should_decline(h)
    ]
    unanswerable = [p for p in passing if not answerable(p[0])]
    rest = [p for p in passing if answerable(p[0])]
    chosen = unanswerable + random.Random(7).sample(rest, min(len(rest), n - len(unanswerable)))
    records = []
    for query, hits in chosen:
        question = query["query"]
        kept = guardrails.screen_hits(hits[:k]).kept
        messages = guarded_messages(question, kept)
        first = await ask(messages)
        extra = [await ask(messages, temperature=temperature) for _ in range(samples - 1)]
        meanings = await asyncio.to_thread(
            uncertainty.cluster_answers, question, [first, *extra], DECLINE_MESSAGE
        )
        check = uncertainty.entropy_check(meanings)
        text = guarded_answer(first, kept)
        records.append(
            {
                "id": query["id"],
                "answerable": answerable(query),
                "answer": text,
                "samples": extra,
                "meanings": meanings,
                "entropy": check.entropy,
                "answer_share": check.answer_share,
                "uncertain": check.uncertain,
                "correctness": await judged(query, text, judge_model),
            }
        )
        print(f"  {query['id']}: entropy {check.entropy}, correctness {records[-1]['correctness']}")
    answered = [r for r in records if r["answer"].strip() != DECLINE_MESSAGE]
    return {
        "model": get_settings().llm_model,
        "judge_model": judge_model,
        "samples": samples,
        "temperature": temperature,
        "rule": "decline when at most half of the answers mean the same as the first",
        "without_check": outcomes(records, False),
        "with_check": outcomes(records, True),
        "entropy_auroc_wrong_vs_right": auroc(
            [r["entropy"] for r in answered if r["correctness"] <= WRONG_AT],
            [r["entropy"] for r in answered if r["correctness"] > WRONG_AT],
        ),
        "records": records,
    }


async def main(args: argparse.Namespace) -> None:
    dataset = json.loads((DATASETS / args.dataset).read_text())
    queries = dataset["queries"]
    await create_database_if_missing()
    await create_tables(drop_first=True)
    async with SessionLocal() as db:
        await build_index(db, dataset)
        hits_per_query = [await hybrid_search(db, q["query"]) for q in queries]
        if args.part == "corrective":
            reuse = {}
            if args.reuse_rewrites:
                earlier = json.loads(Path(args.reuse_rewrites).read_text())["records"]
                reuse = {r["id"]: r["rewritten"] for r in earlier}
            report = await corrective(db, queries, hits_per_query, reuse)
        else:
            report = await entropy(
                queries, hits_per_query, args.questions, args.samples, args.judge_model
            )
    report = {
        "part": args.part,
        "dataset": args.dataset,
        "model": get_settings().llm_model,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "requests": dict(REQUESTS),
        **report,
    }
    summary = {k: v for k, v in report.items() if k != "records"}
    print(json.dumps(summary, indent=2))
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"uncertainty_{args.part}_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"wrote {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=["corrective", "entropy"])
    parser.add_argument("--dataset", default="knowledge_base_eval.json")
    parser.add_argument("--questions", type=int, default=23)
    parser.add_argument("--samples", type=int, default=4)
    parser.add_argument("--judge-model", default="openai/gpt-oss-120b")
    parser.add_argument("--reuse-rewrites", help="an earlier corrective result: skip the rewrites")
    asyncio.run(main(parser.parse_args()))
