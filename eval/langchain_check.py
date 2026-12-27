"""Live check of the LangChain chain (app/langchain_rag.py): the first three answerable and
the first two unanswerable questions of the generation sample go through build_chain(),
and its decisions are compared with the API pipeline's saved run on the same model.

    QDRANT_URL=:memory: LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=... \
        uv run python -m eval.langchain_check eval/results/<saved run>.json
"""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from app.langchain_rag import build_chain
from eval.run_eval import DATASETS, GENERATION_SAMPLE, RESULTS, answerable, build_index


async def main(args: argparse.Namespace) -> None:
    saved_run = json.loads(Path(args.saved).read_text())
    saved = {r["id"]: r for r in saved_run["generation"]["records"]}
    dataset = json.loads((DATASETS / saved_run["dataset"]).read_text())
    queries = {q["id"]: q for q in dataset["queries"]}
    sample = [queries[i] for i in GENERATION_SAMPLE]
    chosen = [q for q in sample if answerable(q)][:3] + [q for q in sample if not answerable(q)][:2]

    await create_database_if_missing()
    await create_tables(drop_first=True)
    async with SessionLocal() as db:
        await build_index(db, dataset)

    chain = build_chain()
    records = []
    for q in chosen:
        result = await chain.ainvoke(q["query"])
        before = saved[q["id"]]
        records.append(
            {
                "id": q["id"],
                "answerable": answerable(q),
                "same_decision": result["declined"] == before["declined"],
                "declined": result["declined"],
                "sources": sorted({s["filename"] for s in result["sources"]}),
                "chain_answer": result["answer"],
                "pipeline_answer": before["answer"],
            }
        )
        print(f"{q['id']}: declined={result['declined']} same={records[-1]['same_decision']}")

    report = {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": get_settings().llm_model,
        "compared_with": Path(args.saved).name,
        "same_decision": sum(r["same_decision"] for r in records),
        "questions": len(records),
        "records": records,
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"langchain_check_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"{report['same_decision']}/{len(records)} same decisions; wrote {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("saved", help="a run_eval.py --generate --guardrails result file")
    asyncio.run(main(parser.parse_args()))
