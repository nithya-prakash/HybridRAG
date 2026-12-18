"""Scores generated answers with RAGAS: faithfulness (are the answer's claims supported
by the retrieved passages?) and answer relevancy (does it address the question?).

    uv sync --group ragas
    python -m eval.ragas_eval --judge-model qwen/qwen3.8-27b

Uses the same 20-question sample as `run_eval --generate` (17 answerable, 3 not).
Answers come from the configured LLM (LLM_MODEL); the judge is a separate model on
the same OpenAI-compatible API, so the answering model does not grade itself.
Declined questions are not scored: there is no answer to check. Needs Postgres.
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime

from openai import AsyncOpenAI
from ragas.embeddings import HuggingFaceEmbeddings
from ragas.llms import llm_factory
from ragas.metrics.collections import AnswerRelevancy, Faithfulness

from app import search
from app.answer import build_messages, complete, should_decline
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from eval.metrics import mean
from eval.run_eval import DATASETS, GENERATION_SAMPLE, RESULTS, answerable, build_index


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    client = AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key)
    judge = llm_factory(args.judge_model, provider="openai", client=client)
    embeddings = HuggingFaceEmbeddings(model=settings.embedding_model)
    faithfulness = Faithfulness(llm=judge)
    relevancy = AnswerRelevancy(llm=judge, embeddings=embeddings, strictness=args.strictness)

    dataset = json.loads((DATASETS / "knowledge_base_eval.json").read_text())
    await create_database_if_missing()
    await create_tables(drop_first=True)
    records = []
    async with SessionLocal() as db:
        await build_index(db, dataset)
        for query in [q for q in dataset["queries"] if q["id"] in GENERATION_SAMPLE]:
            hits = await search.hybrid_search(db, query["query"])
            record = {
                "id": query["id"],
                "answerable": answerable(query),
                "declined": should_decline(hits),
            }
            try:
                if not record["declined"]:
                    answer = await complete(build_messages(query["query"], hits))
                    contexts = [hit.content for hit in hits]
                    record["answer"] = answer
                    f = await faithfulness.ascore(
                        user_input=query["query"], response=answer, retrieved_contexts=contexts
                    )
                    r = await relevancy.ascore(user_input=query["query"], response=answer)
                    record["faithfulness"], record["answer_relevancy"] = (
                        float(f.value),
                        float(r.value),
                    )
            except Exception as exc:  # a rate limit on one question should not end the run
                record["error"] = f"{type(exc).__name__}: {exc}"[:300]
            records.append(record)
            scores = f"{record.get('faithfulness')} {record.get('answer_relevancy')}"
            progress = f"{len(records)}/{len(GENERATION_SAMPLE)} {record['id']}"
            print(f"  {progress} {scores} {record.get('error', '')[:80]}", file=sys.stderr)

    scored = [r for r in records if "faithfulness" in r]
    report = {
        "answer_model": settings.llm_model,
        "judge_model": args.judge_model,
        "questions": len(records),
        "declined": sum(r["declined"] for r in records),
        "scored": len(scored),
        "errors": sum("error" in r for r in records),
        "faithfulness": round(mean([r["faithfulness"] for r in scored]), 3),
        "answer_relevancy": round(mean([r["answer_relevancy"] for r in scored]), 3),
        "records": records,
    }
    print(json.dumps({k: v for k, v in report.items() if k != "records"}, indent=2))
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"ragas_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--strictness", type=int, default=3, help="questions generated per answer")
    asyncio.run(main(parser.parse_args()))
