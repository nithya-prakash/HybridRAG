"""Elasticsearch as the keyword half of hybrid search (KEYWORD_SEARCH=elasticsearch).

The default keyword search is Postgres full-text, which needs nothing extra because
Postgres fills the search column itself. Elasticsearch ranks with BM25 and keeps its own
index, so chunks are added to it and deleted from it next to the vector store. Both use
English stemming, so the comparison in eval/compare_keyword.py is about ranking, not
about language handling.

Needs: uv sync --extra elasticsearch, and docker compose --profile elasticsearch up -d
"""

import uuid
from typing import Any

MAPPINGS = {
    "properties": {
        "content": {"type": "text", "analyzer": "english"},
        "document_id": {"type": "keyword"},
        "chunk_id": {"type": "keyword"},  # for a stable order when BM25 scores tie
    }
}


class ElasticsearchIndex:
    def __init__(self, url: str, index: str, client: Any = None):
        if client is None:
            from elasticsearch import AsyncElasticsearch

            client = AsyncElasticsearch(url)
        self.client, self.index = client, index

    async def add(self, ids: list[uuid.UUID], document_ids: list[uuid.UUID], texts: list[str]):
        if not await self.client.indices.exists(index=self.index):
            await self.client.indices.create(index=self.index, mappings=MAPPINGS)
        operations: list[dict] = []
        for chunk_id, document_id, text in zip(ids, document_ids, texts, strict=True):
            operations.append({"index": {"_index": self.index, "_id": str(chunk_id)}})
            operations.append(
                {"content": text, "document_id": str(document_id), "chunk_id": str(chunk_id)}
            )
        # wait_for: the chunks are searchable when the upload returns, as in Postgres.
        await self.client.bulk(operations=operations, refresh="wait_for")

    async def delete_document(self, document_id: uuid.UUID) -> None:
        if await self.client.indices.exists(index=self.index):
            await self.client.delete_by_query(
                index=self.index,
                query={"term": {"document_id": str(document_id)}},
                refresh=True,
            )

    async def search(self, query: str, top_k: int) -> list[uuid.UUID]:
        """BM25 over the chunk text. A plain match query ORs the words, like the
        Postgres search, so partial matches still get a score."""
        if not await self.client.indices.exists(index=self.index):
            return []
        response = await self.client.search(
            index=self.index,
            query={"match": {"content": query}},
            sort=[{"_score": "desc"}, {"chunk_id": "asc"}],
            size=top_k,
            source=False,
        )
        return [uuid.UUID(hit["_id"]) for hit in response["hits"]["hits"]]

    async def drop(self) -> None:
        """Evaluation only: start from an empty index."""
        await self.client.indices.delete(index=self.index, ignore_unavailable=True)
