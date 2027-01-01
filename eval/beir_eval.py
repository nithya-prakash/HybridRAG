"""Retrieval on a public benchmark, BEIR SciFact: 5,183 paper abstracts and 300 test claims
whose relevant abstracts were judged by experts. Unlike the own sets, neither the questions nor
the labels are mine, and the numbers can be set next to published ones.

    docker compose up -d postgres
    uv run python -m eval.beir_eval                                  # Postgres full-text
    KEYWORD_SEARCH=elasticsearch uv run python -m eval.beir_eval     # Elasticsearch BM25

The first run downloads SciFact (about 2.7 MB, CC BY-NC 2.0) into eval/datasets/beir/, which git
ignores. Every abstract goes through the app's own chunking and indexing as one document, and a
document ranks where its best chunk ranks. No LLM is called.
"""

import argparse
import asyncio
import io
import json
import random
import statistics
import sys
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from app import search
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from app.ingest import index_document
from app.parsing import ParsingError
from eval.metrics import ndcg_at_k, recall_at_k
from eval.stats import bootstrap_ci, paired

URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/{name}.zip"
DATA = Path(__file__).parent / "datasets" / "beir"
RESULTS = Path(__file__).parent / "results"
FILES = ("corpus.jsonl", "queries.jsonl", "qrels/test.tsv")
# nDCG@10 on SciFact: BEIR paper (Thakur et al., 2021), table 2, and the model card of
# BAAI/bge-small-en-v1.5 (MTEB, which adds a search instruction to each query; the app does not).
PUBLISHED = {
    "BM25 (Elasticsearch)": 0.665,
    "BM25 top 100 + MiniLM-L6 cross-encoder": 0.688,
    "bge-small-en-v1.5 alone": 0.713,
}


def download(name: str) -> Path:
    """Fetch the dataset once and keep only the three files the evaluation reads."""
    folder = DATA / name
    if all((folder / f).exists() for f in FILES):
        return folder
    print(f"downloading {name}", file=sys.stderr)
    with urllib.request.urlopen(URL.format(name=name), timeout=120) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    for f in FILES:  # read by exact name: nothing else in the archive is written
        (folder / f).parent.mkdir(parents=True, exist_ok=True)
        (folder / f).write_bytes(archive.read(f"{name}/{f}"))
    return folder


def load(folder: Path) -> tuple[dict[str, str], dict[str, str], dict[str, set[str]]]:
    """Documents (title and abstract), queries, and the relevant documents per test query."""
    corpus, queries, qrels = {}, {}, {}
    for line in (folder / "corpus.jsonl").read_text().splitlines():
        doc = json.loads(line)
        corpus[doc["_id"]] = f"{doc.get('title', '')}\n\n{doc['text']}".strip()
    for line in (folder / "queries.jsonl").read_text().splitlines():
        query = json.loads(line)
        queries[query["_id"]] = query["text"]
    for line in (folder / "qrels" / "test.tsv").read_text().splitlines()[1:]:  # skip header
        query_id, doc_id, score = line.split("\t")
        if int(score) > 0:
            qrels.setdefault(query_id, set()).add(doc_id)
    return corpus, queries, qrels


def to_documents(chunk_ids: list, chunk_doc: dict) -> list[str]:
    """Chunk ranking to document ranking: a document takes the rank of its best chunk."""
    seen: dict[str, None] = {}
    for chunk_id in chunk_ids:
        seen.setdefault(chunk_doc[chunk_id], None)
    return list(seen)


def summary(values: list[float], rng: random.Random) -> dict:
    return {
        "mean": round(statistics.mean(values), 3),
        "ci95": [round(v, 3) for v in bootstrap_ci(values, rng)],
    }


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    corpus, queries, qrels = load(download(args.dataset))
    test_ids = sorted(qrels)[: args.limit] if args.limit else sorted(qrels)
    es_index = search.elasticsearch_index
    es = es_index()
    if es is not None:
        await es.drop()
    await create_database_if_missing()
    await create_tables(drop_first=True)

    chunk_doc, skipped, start = {}, 0, time.perf_counter()
    async with SessionLocal() as db:
        # The app's Elasticsearch upload waits until the chunks are searchable (about 1 s per
        # document), so here Elasticsearch is filled in large batches after the rest.
        search.elasticsearch_index = lambda: None
        try:
            for i, (doc_id, text) in enumerate(corpus.items(), start=1):
                try:
                    _, chunks = await index_document(db, f"{doc_id}.txt", "txt", text.encode())
                except ParsingError:
                    skipped += 1
                    continue
                chunk_doc.update({c.id: (doc_id, c.document_id, c.content) for c in chunks})
                if i % 1000 == 0:
                    print(f"indexed {i} of {len(corpus)}", file=sys.stderr)
        finally:
            search.elasticsearch_index = es_index
        if es is not None:
            items = list(chunk_doc.items())
            for i in range(0, len(items), 1000):
                batch = items[i : i + 1000]
                await es.add(
                    [c for c, _ in batch], [v[1] for _, v in batch], [v[2] for _, v in batch]
                )
        chunk_doc = {chunk_id: v[0] for chunk_id, v in chunk_doc.items()}
        index_seconds = time.perf_counter() - start

        n, wide = settings.candidates_per_search, args.candidates
        runs = {"dense": [], "keyword": [], "hybrid_rrf": [], "app": [], "rerank_wide": []}
        candidate_recall, app_ms, wide_ms = [], [], []
        for query_id in test_ids:
            query = queries[query_id]
            vector = (await asyncio.to_thread(search.embed_texts, [query]))[0]
            dense = await search.dense_search(vector, wide)
            keyword = await search.keyword_search(db, query, wide)
            fused = search.reciprocal_rank_fusion([dense, keyword], settings.rrf_k)
            app_candidates = search.reciprocal_rank_fusion([dense[:n], keyword[:n]], settings.rrf_k)

            started = time.perf_counter()
            hits = await search.hybrid_search(db, query, top_k=len(app_candidates))
            app_ms.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            wide_hits = await search.rerank(db, query, fused)
            wide_ms.append((time.perf_counter() - started) * 1000)

            runs["dense"].append(to_documents(dense, chunk_doc))
            runs["keyword"].append(to_documents(keyword, chunk_doc))
            runs["hybrid_rrf"].append(to_documents(fused, chunk_doc))
            runs["app"].append(to_documents([h.chunk_id for h in hits], chunk_doc))
            runs["rerank_wide"].append(to_documents([h.chunk_id for h in wide_hits], chunk_doc))
            found = set(to_documents(app_candidates, chunk_doc))
            candidate_recall.append(len(found & qrels[query_id]) / len(qrels[query_id]))
    if es is not None:
        await es.client.close()

    rng = random.Random(0)
    relevant = [qrels[q] for q in test_ids]
    ndcg = {
        name: [ndcg_at_k(r, rel, 10) for r, rel in zip(ranked, relevant, strict=True)]
        for name, ranked in runs.items()
    }
    recall = {
        name: [recall_at_k(r, rel, 10) for r, rel in zip(ranked, relevant, strict=True)]
        for name, ranked in runs.items()
    }
    report = {
        "dataset": args.dataset,
        "keyword_search": settings.keyword_search,
        "embedding_model": settings.embedding_model,
        "rerank_model": settings.rerank_model,
        "documents": len(corpus) - skipped,
        "chunks": len(chunk_doc),
        "queries": len(test_ids),
        "app_candidates_per_search": n,
        "wide_candidates_per_search": wide,
        "index_seconds": round(index_seconds),
        "ndcg@10": {name: summary(v, rng) for name, v in ndcg.items()},
        "recall@10": {name: summary(v, rng) for name, v in recall.items()},
        "app_candidate_recall": summary(candidate_recall, rng),
        "paired_ndcg@10": {
            "app vs dense": paired(ndcg["app"], ndcg["dense"], rng),
            "app vs keyword": paired(ndcg["app"], ndcg["keyword"], rng),
            "app vs hybrid_rrf": paired(ndcg["app"], ndcg["hybrid_rrf"], rng),
            "rerank_wide vs app": paired(ndcg["rerank_wide"], ndcg["app"], rng),
        },
        "median_ms": {
            "app_hybrid_search": round(statistics.median(app_ms), 1),
            "rerank_wide": round(statistics.median(wide_ms), 1),
        },
        "per_query_ndcg@10": {"query_ids": test_ids, **ndcg},
        "published_ndcg@10": PUBLISHED if args.dataset == "scifact" else {},
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"beir_{args.dataset}_{settings.keyword_search}.json"
    out.write_text(json.dumps(report, indent=1))
    print(json.dumps({k: report[k] for k in ("ndcg@10", "paired_ndcg@10", "median_ms")}, indent=1))
    print(f"wrote {out}", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dataset", default="scifact")
    parser.add_argument("--limit", type=int, default=0, help="only the first N test queries")
    parser.add_argument(
        "--candidates", type=int, default=100, help="per search for the wide rerank row"
    )
    asyncio.run(main(parser.parse_args()))
