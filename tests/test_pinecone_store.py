"""The Pinecone store, against a fake index (no account or emulator needed)."""

import uuid
from types import SimpleNamespace

from app.vector_stores import PineconeStore


class FakeIndex:
    """Keeps vectors in a dict and ranks by dot product, like cosine on unit vectors."""

    def __init__(self):
        self.vectors: dict[str, list[float]] = {}

    def upsert(self, vectors, batch_size):
        for vector_id, values, _metadata in vectors:
            self.vectors[vector_id] = values

    def list(self, prefix):
        yield [i for i in self.vectors if i.startswith(prefix)]

    def delete(self, ids):
        for i in ids:
            del self.vectors[i]

    def query(self, vector, top_k):
        def score(values):
            return sum(a * b for a, b in zip(values, vector, strict=True))

        scored = sorted(self.vectors.items(), key=lambda kv: -score(kv[1]))
        return SimpleNamespace(matches=[SimpleNamespace(id=i) for i, _ in scored[:top_k]])


def store() -> PineconeStore:
    return PineconeStore("unused", "", "chunks", 3, index=FakeIndex())


async def test_search_returns_chunk_ids_not_the_prefixed_vector_ids():
    s, document = store(), uuid.uuid4()
    near, far = uuid.uuid4(), uuid.uuid4()
    await s.add([near, far], [document, document], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    assert set(s.index.vectors) == {f"{document}#{near}", f"{document}#{far}"}
    assert await s.search([0.9, 0.1, 0.0], 2) == [near, far]


async def test_deleting_a_document_removes_only_its_chunks():
    s = store()
    keep_doc, drop_doc = uuid.uuid4(), uuid.uuid4()
    keep, drop = uuid.uuid4(), uuid.uuid4()
    await s.add([keep, drop], [keep_doc, drop_doc], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    await s.delete_document(drop_doc)
    assert await s.search([0.0, 1.0, 0.0], 5) == [keep]
