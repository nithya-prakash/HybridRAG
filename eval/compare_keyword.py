"""Runs the retrieval evaluation once per keyword search (Postgres full-text and
Elasticsearch BM25) on both datasets and times the keyword search.

    uv sync --extra elasticsearch
    docker compose --profile elasticsearch up -d postgres elasticsearch
    python -m eval.compare_keyword

The dense half is the same in-process Qdrant for both, so only the keyword list and
what fusion and reranking make of it change. Both indexes are rebuilt for every run.
"""

import asyncio
import json
import os
import statistics
import time
from datetime import UTC, datetime

from app import search
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from eval.metrics import summarize
from eval.run_eval import DATASETS, RESULTS, TOP_K, build_index, evaluate_retrieval

BACKENDS = ["postgres", "elasticsearch"]
DATASET_FILES = ["knowledge_base_eval.json", "wiki_eval.json"]


async def run(backend: str, dataset_file: str) -> dict:
    os.environ.update(
        {"KEYWORD_SEARCH": backend, "VECTOR_STORE": "qdrant", "QDRANT_URL": ":memory:"}
    )
    get_settings.cache_clear()
    search.vector_store.cache_clear()
    search.elasticsearch_index.cache_clear()
    es = search.elasticsearch_index()
    if es is not None:
        await es.drop()
    dataset = json.loads((DATASETS / dataset_file).read_text())
    await create_database_if_missing()
    await create_tables(drop_first=True)
    async with SessionLocal() as db:
        relevant, n_chunks = await build_index(db, dataset)
        runs, _ = await evaluate_retrieval(db, dataset["queries"])
        timings = []
        for query in dataset["queries"]:
            start = time.perf_counter()
            await search.keyword_search(db, query["query"], TOP_K)
            timings.append((time.perf_counter() - start) * 1000)
    if es is not None:
        await es.client.close()
    metrics = {
        name: summarize(runs[name], relevant) for name in ("keyword", "hybrid_rrf", "hybrid_rerank")
    }
    return {
        "keyword_search": backend,
        "dataset": dataset_file,
        "chunks": n_chunks,
        "questions": len(relevant),
        "keyword_search_ms_median": round(statistics.median(timings), 2),
        **metrics,
    }


async def main() -> None:
    results = []
    for f in DATASET_FILES:
        for backend in BACKENDS:
            results.append(await run(backend, f))
            print(f"done: {backend} on {f}", flush=True)
    for r in results:
        kw, rrf, rerank = r["keyword"], r["hybrid_rrf"], r["hybrid_rerank"]
        print(
            f"{r['dataset']:26} {r['keyword_search']:13} keyword R@1 {kw['recall@1']:.3f} "
            f"MRR {kw['mrr']:.3f} | RRF R@1 {rrf['recall@1']:.3f} | rerank R@1 "
            f"{rerank['recall@1']:.3f} | {r['keyword_search_ms_median']} ms"
        )
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"keyword_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(results, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    asyncio.run(main())
