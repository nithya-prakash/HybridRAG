"""Runs the retrieval evaluation once per vector store (Qdrant, FAISS, Chroma, Pinecone)
on both datasets and times the dense search.

    uv sync --extra stores --extra pinecone
    docker compose --profile pinecone up -d postgres pinecone
    python -m eval.compare_stores

Qdrant, FAISS and Chroma run in-process; Pinecone is its local emulator unless
PINECONE_HOST and PINECONE_API_KEY point at the cloud. The documents are re-indexed for
each store, with the same embeddings.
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

STORES = ["qdrant", "faiss", "chroma", "pinecone"]
DATASET_FILES = ["knowledge_base_eval.json", "wiki_eval.json"]


async def run(store: str, dataset_file: str) -> dict:
    os.environ.update(
        {"VECTOR_STORE": store, "VECTOR_STORE_PATH": ":memory:", "QDRANT_URL": ":memory:"}
    )
    os.environ.setdefault("PINECONE_HOST", "http://localhost:5080")
    get_settings.cache_clear()
    search.vector_store.cache_clear()
    if store == "pinecone":
        await search.vector_store().clear()
    dataset = json.loads((DATASETS / dataset_file).read_text())
    await create_database_if_missing()
    await create_tables(drop_first=True)
    async with SessionLocal() as db:
        relevant, n_chunks = await build_index(db, dataset)
        if store == "pinecone":
            await search.vector_store().wait_until_count(n_chunks)
        runs, _ = await evaluate_retrieval(db, dataset["queries"])
    vectors = search.embed_texts([q["query"] for q in dataset["queries"]])
    timings = []
    for vector in vectors:
        start = time.perf_counter()
        await search.dense_search(vector, TOP_K)
        timings.append((time.perf_counter() - start) * 1000)
    metrics = {name: summarize(runs[name], relevant) for name in ("dense", "hybrid_rerank")}
    return {"store": store, "dataset": dataset_file, "chunks": n_chunks, "questions": len(relevant),
            "dense_search_ms_median": round(statistics.median(timings), 3), **metrics}  # fmt: skip


async def main() -> None:
    results = []
    for f in DATASET_FILES:
        for store in STORES:
            results.append(await run(store, f))
            print(f"done: {store} on {f}", flush=True)
    for r in results:
        dense, hybrid = r["dense"], r["hybrid_rerank"]
        print(
            f"{r['dataset']:26} {r['store']:7} dense R@1 {dense['recall@1']:.3f} "
            f"MRR {dense['mrr']:.3f} | hybrid+rerank R@1 {hybrid['recall@1']:.3f} "
            f"| {r['dense_search_ms_median']} ms"
        )
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"stores_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.write_text(json.dumps(results, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    asyncio.run(main())
