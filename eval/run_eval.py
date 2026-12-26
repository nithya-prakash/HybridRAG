"""Retrieval ablation, decline-guard accuracy and (optionally) answer quality.

    python -m eval.run_eval                            # 116 questions over 8 documents
    python -m eval.run_eval --dataset wiki_eval.json   # 30 harder Wikipedia questions
    python -m eval.run_eval --generate                 # also answer and judge 20 questions
    python -m eval.run_eval --generate --guardrails    # the same, through the guardrails

Needs Postgres (`docker compose up -d postgres`); Qdrant runs in-process. --generate
uses the configured LLM (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY) to answer and to judge.
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import openai

from app import guardrails, search
from app.answer import (
    DECLINE_MESSAGE,
    SYSTEM_PROMPT,
    build_messages,
    complete,
    format_context,
    guarded_messages,
    should_decline,
)
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from app.ingest import index_document
from eval import judge
from eval.metrics import mean, recall_at_k, summarize

DATASETS = Path(__file__).parent / "datasets"
RESULTS = Path(__file__).parent / "results"
TOP_K = 10
# The 20 questions (14 answerable, 6 not) the generation results were measured on.
GENERATION_SAMPLE = [
    "q02", "q08", "q13", "q14", "q18", "q20", "q032", "q033", "q034", "q039",
    "q041", "q061", "q071", "q072", "q088", "q093", "q096", "q102", "q107", "q110",
]  # fmt: skip


def answerable(query: dict) -> bool:
    return query.get("answerable", query["category"] != "out_of_corpus")


def normalize(text: str) -> str:
    return " ".join(text.split())


async def build_index(
    db, dataset: dict, departments: dict[str, str] | None = None
) -> tuple[list[set], int]:
    """Index every document (optionally into a department), then turn each question's
    content markers (verbatim phrases) into the ids of the chunks that contain them."""
    chunks = {}
    for doc in dataset["documents"]:
        path = DATASETS / doc["path"]
        _, chunks[doc["id"]] = await index_document(
            db, path.name, doc["file_type"], path.read_bytes(), (departments or {}).get(doc["id"])
        )
    relevant, missing = [], []
    for query in dataset["queries"]:
        ids = set()
        for ref in query["relevant_chunks"]:
            marker = normalize(ref["content_marker"])
            found = {c.id for c in chunks[ref["document_id"]] if marker in normalize(c.content)}
            if not found:
                missing.append(f"{query['id']}: {marker!r}")
            ids |= found
        relevant.append(ids)
    if missing:
        sys.exit("Content markers not found in any chunk:\n" + "\n".join(missing))
    return relevant, sum(len(c) for c in chunks.values())


async def evaluate_retrieval(db, queries: list[dict]) -> tuple[dict, list]:
    rrf_k = get_settings().rrf_k
    runs = {"dense": [], "keyword": [], "hybrid_rrf": [], "hybrid_rerank": []}
    hits_per_query = []
    for query in queries:
        vector = (await asyncio.to_thread(search.embed_texts, [query["query"]]))[0]
        dense = await search.dense_search(vector, TOP_K)
        keyword = await search.keyword_search(db, query["query"], TOP_K)
        hits = await search.hybrid_search(db, query["query"], top_k=TOP_K)
        runs["dense"].append(dense)
        runs["keyword"].append(keyword)
        runs["hybrid_rrf"].append(search.reciprocal_rank_fusion([dense, keyword], rrf_k)[:TOP_K])
        runs["hybrid_rerank"].append([hit.chunk_id for hit in hits])
        hits_per_query.append(hits)
    return runs, hits_per_query


def evaluate_guard(queries: list[dict], hits_per_query: list) -> dict:
    """Declining is the positive class: a true positive is an unanswerable question
    that was declined, a false negative one that reached the LLM."""
    tp = tn = fp = fn = 0
    for query, hits in zip(queries, hits_per_query, strict=True):
        declined = should_decline(hits)
        if answerable(query):
            fp, tn = fp + declined, tn + (not declined)
        else:
            tp, fn = tp + declined, fn + (not declined)
    return {
        "accuracy": round((tp + tn) / len(queries), 3),
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "tp": tp, "tn": tn, "fp": fp, "fn": fn,
    }  # fmt: skip


async def complete_with_retry(messages: list[dict]) -> str:
    """Free tiers limit tokens per minute and requests per day; wait as long as the
    server's retry-after says (at most 20 min a time) instead of failing the run."""
    for attempt in range(8):
        try:
            return await complete(messages)
        except openai.RateLimitError as err:
            header = err.response.headers.get("retry-after") if err.response is not None else None
            try:
                wait = float(header)
            except (TypeError, ValueError):
                wait = 15 * (attempt + 1)
            await asyncio.sleep(min(wait + 1, 1200))
        except openai.APIConnectionError:  # a dropped connection; nothing was used up
            await asyncio.sleep(10 * (attempt + 1))
    return await complete(messages)


async def answer_for(question: str, hits: list, use_guardrails: bool) -> tuple[str, list, list]:
    """The answer step as app/answer.py runs it, without streaming: returns the answer,
    the excerpts the model saw and the guardrail actions."""
    actions = []
    if use_guardrails:
        screened = guardrails.screen_hits(hits)
        hits, actions = screened.kept, ["injection_removed"] * screened.dropped
    if should_decline(hits):
        return DECLINE_MESSAGE, hits, actions
    if not use_guardrails:
        return await complete_with_retry(build_messages(question, hits)), hits, actions
    raw = await complete_with_retry(guarded_messages(question, hits))
    prompts = [SYSTEM_PROMPT, guardrails.GUARD_PROMPT]
    checked = guardrails.sanitize_answer(raw, hits, prompts, DECLINE_MESSAGE)
    return checked.text, hits, actions + checked.actions


async def evaluate_answers(queries: list[dict], hits_per_query: list, use_guardrails: bool) -> dict:
    records = []
    for query, hits in zip(queries, hits_per_query, strict=True):
        if query["id"] not in GENERATION_SAMPLE:
            continue
        record = {"id": query["id"], "answerable": answerable(query)}
        try:
            answer, hits, record["guardrails"] = await answer_for(
                query["query"], hits, use_guardrails
            )
            record["answer"] = answer
            record["declined"] = answer.strip() == DECLINE_MESSAGE
            if not record["declined"]:
                context = format_context(hits)
                reference = query.get("reference_answer")
                faith = await complete_with_retry(
                    judge.faithfulness_messages(query["query"], context, answer)
                )
                correct = await complete_with_retry(
                    judge.correctness_messages(query["query"], reference, answer)
                )
                record["faithfulness"] = judge.parse_score(faith)
                record["correctness"] = judge.parse_score(correct)
        except Exception as exc:  # a rate limit on one question should not end the run
            record["error"] = f"{type(exc).__name__}: {exc}"
        records.append(record)
        print(f"  answered {len(records)}/{len(GENERATION_SAMPLE)}", file=sys.stderr)

    ok = [r for r in records if "error" not in r]
    answered = [r for r in ok if not r["declined"]]
    return {
        "model": get_settings().llm_model,
        "guardrails": use_guardrails,
        "errors": len(records) - len(ok),
        "answered": len(answered),
        "faithfulness": round(mean([r["faithfulness"] for r in answered]), 3),
        "correctness": round(mean([r["correctness"] for r in answered]), 3),
        # errored questions count as misses
        "abstained_correctly": sum(r["declined"] != r["answerable"] for r in ok),
        "questions": len(records),
        "records": records,
    }


def print_report(report: dict) -> None:
    print(f"\n{report['questions']} questions, {report['documents']} documents, "
          f"{report['chunks']} chunks")  # fmt: skip
    print(f"{'':16}{'R@1':>7}{'R@3':>7}{'R@5':>7}{'R@10':>7}{'MRR':>7}{'nDCG@5':>8}")
    for name, m in report["retrieval"].items():
        print(
            f"{name:16}{m['recall@1']:>7.3f}{m['recall@3']:>7.3f}{m['recall@5']:>7.3f}"
            f"{m['recall@10']:>7.3f}{m['mrr']:>7.3f}{m['ndcg@5']:>8.3f}"
        )
    g = report["guard"]
    if g["precision"] is not None:
        print(f"\nguard: accuracy {g['accuracy']}, precision {g['precision']}, "
              f"recall {g['recall']} (tp {g['tp']}, fn {g['fn']}, fp {g['fp']})")  # fmt: skip
    if gen := report.get("generation"):
        print(
            f"\n{gen['model']}: {gen['answered']} answered, faithfulness {gen['faithfulness']}, "
            f"correctness {gen['correctness']}, abstained correctly "
            f"{gen['abstained_correctly']}/{gen['questions']}, errors {gen['errors']}"
        )


async def main(args: argparse.Namespace) -> None:
    dataset = json.loads((DATASETS / args.dataset).read_text())
    queries = dataset["queries"]
    await create_database_if_missing()
    await create_tables(drop_first=True)
    async with SessionLocal() as db:
        relevant, n_chunks = await build_index(db, dataset)
        runs, hits_per_query = await evaluate_retrieval(db, queries)
    report = {
        "dataset": args.dataset,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "questions": len(queries),
        "documents": len(dataset["documents"]),
        "chunks": n_chunks,
        "retrieval": {name: summarize(ranked, relevant) for name, ranked in runs.items()},
        "guard": evaluate_guard(queries, hits_per_query),
        # per question, for confidence intervals (eval/stats.py)
        "per_query": {
            "ids": [q["id"] for q in queries],
            "answerable": [answerable(q) for q in queries],
            "declined": [should_decline(hits) for hits in hits_per_query],
            "recall@1": {
                name: [recall_at_k(r, rel, 1) for r, rel in zip(ranked, relevant, strict=True)]
                for name, ranked in runs.items()
            },
        },
    }
    if args.generate:
        report["generation"] = await evaluate_answers(queries, hits_per_query, args.guardrails)
    print_report(report)
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{Path(args.dataset).stem}_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default="knowledge_base_eval.json")
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--guardrails", action="store_true", help="answer through the guardrails")
    asyncio.run(main(parser.parse_args()))
