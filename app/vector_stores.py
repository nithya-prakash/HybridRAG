"""Four interchangeable stores for the dense half of hybrid search, chosen with the
VECTOR_STORE setting: Qdrant (default), FAISS, Chroma or Pinecone. All four store the
same normalised bge-small vectors and rank by cosine similarity, so the only differences
are how they search and how they keep the vectors.

- Qdrant: a vector database server, or in-process with QDRANT_URL=":memory:".
- FAISS: an exact inner-product index inside the API process, saved to a file.
- Chroma: an embedded vector database with an approximate (HNSW) index, saved to a folder.
- Pinecone: a managed cloud service, or its local emulator with no account.

FAISS and Chroma need `uv sync --extra stores`, Pinecone `uv sync --extra pinecone`.
"""

import asyncio
import json
import threading
import uuid
from pathlib import Path
from typing import Protocol

from qdrant_client import AsyncQdrantClient, models


class VectorStore(Protocol):
    async def add(
        self, ids: list[uuid.UUID], document_ids: list[uuid.UUID], vectors: list[list[float]]
    ) -> None: ...

    async def delete_document(self, document_id: uuid.UUID) -> None: ...

    async def search(self, vector: list[float], top_k: int) -> list[uuid.UUID]: ...


class QdrantStore:
    def __init__(self, url: str, collection: str, dim: int):
        self.client, self.collection, self.dim = AsyncQdrantClient(location=url), collection, dim

    async def add(self, ids, document_ids, vectors):
        if not await self.client.collection_exists(self.collection):
            await self.client.create_collection(
                self.collection,
                vectors_config=models.VectorParams(size=self.dim, distance=models.Distance.COSINE),
            )
        points = [
            models.PointStruct(id=str(i), vector=v, payload={"document_id": str(d)})
            for i, d, v in zip(ids, document_ids, vectors, strict=True)
        ]
        await self.client.upsert(self.collection, points=points)

    async def delete_document(self, document_id):
        if await self.client.collection_exists(self.collection):
            match = models.FieldCondition(
                key="document_id", match=models.MatchValue(value=str(document_id))
            )
            await self.client.delete(self.collection, points_selector=models.Filter(must=[match]))

    async def search(self, vector, top_k):
        if not await self.client.collection_exists(self.collection):
            return []
        response = await self.client.query_points(self.collection, query=vector, limit=top_k)
        return [uuid.UUID(str(point.id)) for point in response.points]


class FaissStore:
    """IndexFlatIP compares the query with every vector, so results are exact. On
    normalised vectors the inner product is the cosine similarity. FAISS only keeps
    64-bit integer ids, so the chunk and document UUIDs are mapped here."""

    def __init__(self, path: str, dim: int):
        import faiss

        self.faiss, self.lock = faiss, threading.Lock()
        self.dir = None if path == ":memory:" else Path(path)
        self.index = faiss.IndexIDMap2(faiss.IndexFlatIP(dim))
        self.ids: dict[int, tuple[str, str]] = {}  # faiss id -> (chunk id, document id)
        if self.dir and (self.dir / "faiss.index").exists():
            self.index = faiss.read_index(str(self.dir / "faiss.index"))
            self.ids = {
                int(k): tuple(v)
                for k, v in json.loads((self.dir / "faiss_ids.json").read_text()).items()
            }

    @staticmethod
    def _key(chunk_id: uuid.UUID) -> int:
        return chunk_id.int >> 65  # top 63 bits: a positive int64, unique for random UUIDs

    def _save(self) -> None:
        if self.dir:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.faiss.write_index(self.index, str(self.dir / "faiss.index"))
            (self.dir / "faiss_ids.json").write_text(json.dumps(self.ids))

    def _add(self, ids, document_ids, vectors):
        import numpy as np

        keys = np.array([self._key(i) for i in ids], dtype=np.int64)
        with self.lock:
            self.index.remove_ids(keys)  # re-adding a chunk replaces it, as an upsert would
            self.index.add_with_ids(np.asarray(vectors, dtype=np.float32), keys)
            self.ids.update(
                {int(k): (str(i), str(d)) for k, i, d in zip(keys, ids, document_ids, strict=True)}
            )
            self._save()

    def _delete(self, document_id):
        import numpy as np

        with self.lock:
            keys = [k for k, (_, d) in self.ids.items() if d == str(document_id)]
            self.index.remove_ids(np.array(keys, dtype=np.int64))
            for k in keys:
                del self.ids[k]
            self._save()

    def _search(self, vector, top_k):
        import numpy as np

        with self.lock:
            if self.index.ntotal == 0:
                return []
            _, keys = self.index.search(
                np.asarray([vector], dtype=np.float32), min(top_k, self.index.ntotal)
            )
            return [uuid.UUID(self.ids[int(k)][0]) for k in keys[0] if k != -1]

    def _single_threaded(self, fn, *args):
        # On macOS, FAISS's OpenMP runtime crashes the process when it starts its own
        # threads next to PyTorch's (the embedding model). One thread avoids that, and
        # exact search over a few thousand chunks is fast enough on one core.
        self.faiss.omp_set_num_threads(1)
        return fn(*args)

    async def add(self, ids, document_ids, vectors):
        await asyncio.to_thread(self._single_threaded, self._add, ids, document_ids, vectors)

    async def delete_document(self, document_id):
        await asyncio.to_thread(self._single_threaded, self._delete, document_id)

    async def search(self, vector, top_k):
        return await asyncio.to_thread(self._single_threaded, self._search, vector, top_k)


class ChromaStore:
    """Chroma searches an HNSW graph, which is approximate: on large collections it
    can miss a neighbour that exact search would find."""

    def __init__(self, path: str, collection: str):
        import chromadb

        client = (
            chromadb.EphemeralClient()
            if path == ":memory:"
            else chromadb.PersistentClient(path=path)
        )
        self.collection = client.get_or_create_collection(
            collection, configuration={"hnsw": {"space": "cosine"}}, embedding_function=None
        )

    async def add(self, ids, document_ids, vectors):
        await asyncio.to_thread(
            self.collection.upsert,
            ids=[str(i) for i in ids],
            embeddings=vectors,
            metadatas=[{"document_id": str(d)} for d in document_ids],
        )

    async def delete_document(self, document_id):
        await asyncio.to_thread(self.collection.delete, where={"document_id": str(document_id)})

    async def search(self, vector, top_k):
        count = await asyncio.to_thread(self.collection.count)
        if count == 0:
            return []
        result = await asyncio.to_thread(
            self.collection.query, query_embeddings=[vector], n_results=min(top_k, count)
        )
        return [uuid.UUID(i) for i in result["ids"][0]]


class PineconeStore:
    """Pinecone runs as a cloud service (an API key) or as its local emulator
    (PINECONE_HOST=http://localhost:5080, any key). Vector ids are
    "<document id>#<chunk id>", so a document's chunks can be listed by prefix and
    deleted. The cloud service is eventually consistent: a new chunk can take a few
    seconds to show up in searches."""

    def __init__(self, api_key: str, host: str, index_name: str, dim: int, index=None):
        if index is None:
            from pinecone import Pinecone, ServerlessSpec

            client = Pinecone(api_key=api_key, host=host) if host else Pinecone(api_key=api_key)
            if not client.has_index(index_name):
                client.create_index(
                    name=index_name,
                    dimension=dim,
                    metric="cosine",
                    spec=ServerlessSpec(cloud="aws", region="us-east-1"),
                )
            index_host = client.describe_index(index_name).host
            if host.startswith("http://"):  # the emulator speaks plain HTTP
                index_host = "http://" + index_host
            index = client.Index(host=index_host)
        self.index = index

    async def add(self, ids, document_ids, vectors):
        records = [
            (f"{d}#{i}", v, {"document_id": str(d)})
            for i, d, v in zip(ids, document_ids, vectors, strict=True)
        ]
        await asyncio.to_thread(self.index.upsert, vectors=records, batch_size=100)

    async def delete_document(self, document_id):
        def delete():
            for page in self.index.list(prefix=f"{document_id}#"):
                self.index.delete(ids=page)

        await asyncio.to_thread(delete)

    async def search(self, vector, top_k):
        result = await asyncio.to_thread(self.index.query, vector=vector, top_k=top_k)
        return [uuid.UUID(match.id.split("#", 1)[1]) for match in result.matches]

    async def wait_until_count(self, count: int, timeout_s: float = 60) -> None:
        """Evaluation only: wait until every chunk is searchable."""
        for _ in range(int(timeout_s * 2)):
            stats = await asyncio.to_thread(self.index.describe_index_stats)
            if stats.total_vector_count >= count:
                return
            await asyncio.sleep(0.5)
        raise TimeoutError(f"Pinecone shows fewer than {count} vectors after {timeout_s} s")

    async def clear(self) -> None:
        """Evaluation only: start from an empty index."""
        stats = await asyncio.to_thread(self.index.describe_index_stats)
        if stats.total_vector_count:
            await asyncio.to_thread(self.index.delete, delete_all=True)
