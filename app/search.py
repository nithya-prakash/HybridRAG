"""Hybrid search: dense (a vector store: Qdrant, FAISS, Chroma or Pinecone) and keyword (Postgres
full-text or Elasticsearch) results are merged with Reciprocal Rank Fusion, then a
cross-encoder reranks the merged list."""

import asyncio
import uuid
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import tracing
from app.config import get_settings
from app.db import Chunk, Document
from app.keyword_index import ElasticsearchIndex
from app.vector_stores import ChromaStore, FaissStore, PineconeStore, QdrantStore, VectorStore


@dataclass
class SearchHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    content: str
    page_number: int | None
    section_path: list[str]
    score: float  # cross-encoder score; higher is more relevant


@lru_cache
def _embedder():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(get_settings().embedding_model)


@lru_cache
def _cross_encoder():
    from sentence_transformers import CrossEncoder

    return CrossEncoder(get_settings().rerank_model)


def embed_texts(texts: list[str]) -> list[list[float]]:
    vectors = _embedder().encode(texts, batch_size=100, normalize_embeddings=True)
    return [v.tolist() for v in vectors]


def rerank_scores(query: str, passages: list[str]) -> list[float]:
    return [float(s) for s in _cross_encoder().predict([(query, p) for p in passages])]


@lru_cache
def vector_store() -> VectorStore:
    settings = get_settings()
    if settings.vector_store == "faiss":
        return FaissStore(settings.vector_store_path, settings.embedding_dim)
    if settings.vector_store == "chroma":
        return ChromaStore(settings.vector_store_path, settings.qdrant_collection)
    if settings.vector_store == "pinecone":
        return PineconeStore(
            settings.pinecone_api_key,
            settings.pinecone_host,
            settings.pinecone_index,
            settings.embedding_dim,
        )
    return QdrantStore(settings.qdrant_url, settings.qdrant_collection, settings.embedding_dim)


@lru_cache
def elasticsearch_index() -> ElasticsearchIndex | None:
    """None with the default Postgres keyword search, which indexes itself."""
    settings = get_settings()
    if settings.keyword_search != "elasticsearch":
        return None
    return ElasticsearchIndex(settings.elasticsearch_url, settings.elasticsearch_index)


async def index_chunks(chunks: list[Chunk]) -> None:
    vectors = await asyncio.to_thread(embed_texts, [c.content for c in chunks])
    ids, document_ids = [c.id for c in chunks], [c.document_id for c in chunks]
    await vector_store().add(ids, document_ids, vectors)
    if (es := elasticsearch_index()) is not None:
        await es.add(ids, document_ids, [c.content for c in chunks])


async def delete_from_index(document_id: uuid.UUID) -> None:
    await vector_store().delete_document(document_id)
    if (es := elasticsearch_index()) is not None:
        await es.delete_document(document_id)


async def dense_search(query_vector: list[float], top_k: int) -> list[uuid.UUID]:
    return await vector_store().search(query_vector, top_k)


async def keyword_search(db: AsyncSession, query: str, top_k: int) -> list[uuid.UUID]:
    """Postgres full-text search ranked with ts_rank_cd, or Elasticsearch BM25 with
    KEYWORD_SEARCH=elasticsearch. plainto_tsquery ANDs every word, so one word missing
    from the corpus would return nothing; joining the same stemmed terms with OR gives
    partial matches a score instead."""
    if (es := elasticsearch_index()) is not None:
        return await es.search(query, top_k)
    and_query = func.plainto_tsquery("english", query)
    or_query = func.to_tsquery("english", func.replace(cast(and_query, Text), " & ", " | "))
    rank = func.ts_rank_cd(Chunk.search_vector, or_query)
    stmt = (
        select(Chunk.id)
        .where(Chunk.search_vector.op("@@")(or_query))
        .order_by(rank.desc(), Chunk.id)  # id breaks ties so repeated runs agree
        .limit(top_k)
    )
    return list((await db.execute(stmt)).scalars())


def reciprocal_rank_fusion(ranked_lists: list[list], k: int) -> list:
    """Each list adds 1 / (k + rank) to an item's score. Ranks, not raw scores, are
    combined because cosine similarity and ts_rank_cd are on different scales."""
    scores: dict = {}
    for ranked in ranked_lists:
        for rank, item in enumerate(ranked, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=scores.get, reverse=True)


async def rerank(db: AsyncSession, query: str, chunk_ids: list[uuid.UUID]) -> list[SearchHit]:
    if not chunk_ids:
        return []
    settings = get_settings()
    with tracing.span(
        "rerank",
        "RERANKER",
        {tracing.RERANKER_QUERY: query, tracing.RERANKER_MODEL_NAME: settings.rerank_model},
    ) as span:
        hits = await _rerank(db, query, chunk_ids)
        tracing.set_attributes(span, {tracing.RERANKER_TOP_K: settings.answer_top_k})
        tracing.set_document_ids(span, tracing.RERANKER_INPUT_DOCUMENTS, chunk_ids)  # fused order
        tracing.set_documents(span, tracing.RERANKER_OUTPUT_DOCUMENTS, hits)
        return hits


async def _rerank(db: AsyncSession, query: str, chunk_ids: list[uuid.UUID]) -> list[SearchHit]:
    rows = await db.execute(
        select(Chunk, Document.filename)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(chunk_ids))
    )
    by_id = {chunk.id: (chunk, filename) for chunk, filename in rows}
    found = [by_id[i] for i in chunk_ids if i in by_id]  # skips ids deleted meanwhile
    if not found:
        return []
    scores = await asyncio.to_thread(rerank_scores, query, [c.content for c, _ in found])
    hits = [
        SearchHit(c.id, c.document_id, name, c.content, c.page_number, c.section_path, score)
        for (c, name), score in zip(found, scores, strict=True)
    ]
    return sorted(hits, key=lambda h: h.score, reverse=True)


async def hybrid_search(
    db: AsyncSession, query: str, top_k: int | None = None, rerank_query: str | None = None
) -> list[SearchHit]:
    """rerank_query scores the passages against another text than the one searched for:
    corrective search (app/uncertainty.py) searches with a rewrite but scores against the
    user's own question."""
    settings = get_settings()
    with tracing.span("hybrid_search", "RETRIEVER", {tracing.INPUT_VALUE: query}) as span:
        query_vector = (await asyncio.to_thread(embed_texts, [query]))[0]
        dense = await dense_search(query_vector, settings.candidates_per_search)
        keyword = await keyword_search(db, query, settings.candidates_per_search)
        fused = reciprocal_rank_fusion([dense, keyword], k=settings.rrf_k)
        hits = (await rerank(db, rerank_query or query, fused))[: top_k or settings.answer_top_k]
        tracing.set_attributes(
            span,
            {
                "hybridrag.dense_candidates": len(dense),
                "hybridrag.keyword_candidates": len(keyword),
                "hybridrag.fused_candidates": len(fused),
            },
        )
        tracing.set_documents(span, tracing.RETRIEVAL_DOCUMENTS, hits)
        return hits
