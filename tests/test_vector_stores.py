"""The three dense stores must behave the same: nearest first, re-adding replaces,
deleting a document removes only its vectors, and FAISS/Chroma survive a restart."""

import uuid

import pytest

from app.vector_stores import ChromaStore, FaissStore, QdrantStore

DIM = 4


def unit(*xs: float) -> list[float]:
    norm = sum(x * x for x in xs) ** 0.5
    return [x / norm for x in xs]


def make(kind: str, path: str = ":memory:"):
    if kind == "faiss":
        pytest.importorskip("faiss")
        return FaissStore(path, DIM)
    if kind == "chroma":
        pytest.importorskip("chromadb")
        return ChromaStore(path, f"test_{uuid.uuid4().hex}")
    return QdrantStore(":memory:", "test", DIM)


@pytest.fixture(params=["qdrant", "faiss", "chroma"])
def store(request):
    return make(request.param)


async def test_empty_store_returns_nothing(store):
    assert await store.search(unit(1, 0, 0, 0), 5) == []


async def test_nearest_vector_comes_first(store):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    doc = uuid.uuid4()
    await store.add([a, b, c], [doc] * 3, [unit(1, 0, 0, 0), unit(1, 1, 0, 0), unit(0, 0, 1, 0)])
    assert await store.search(unit(1, 0.1, 0, 0), 2) == [a, b]
    assert len(await store.search(unit(1, 0, 0, 0), 10)) == 3  # top_k larger than the store


async def test_re_adding_a_chunk_replaces_it(store):
    a, doc = uuid.uuid4(), uuid.uuid4()
    await store.add([a], [doc], [unit(1, 0, 0, 0)])
    await store.add([a], [doc], [unit(0, 1, 0, 0)])
    assert await store.search(unit(0, 1, 0, 0), 5) == [a]


async def test_deleting_a_document_keeps_the_others(store):
    a, b = uuid.uuid4(), uuid.uuid4()
    doc_a, doc_b = uuid.uuid4(), uuid.uuid4()
    await store.add([a, b], [doc_a, doc_b], [unit(1, 0, 0, 0), unit(1, 1, 0, 0)])
    await store.delete_document(doc_a)
    assert await store.search(unit(1, 0, 0, 0), 5) == [b]


@pytest.mark.parametrize("kind", ["faiss", "chroma"])
async def test_vectors_survive_a_restart(kind, tmp_path):
    a, doc = uuid.uuid4(), uuid.uuid4()
    first = make(kind, str(tmp_path))
    await first.add([a], [doc], [unit(1, 0, 0, 0)])
    if kind == "chroma":  # same collection name as before
        import chromadb

        name = first.collection.name
        reopened = chromadb.PersistentClient(path=str(tmp_path)).get_collection(name)
        assert reopened.get(ids=[str(a)])["ids"] == [str(a)]
    else:
        assert await make(kind, str(tmp_path)).search(unit(1, 0, 0, 0), 5) == [a]
