"""The Elasticsearch keyword index, against a fake client (no server needed)."""

import uuid

from app import search
from app.keyword_index import MAPPINGS, ElasticsearchIndex


class FakeIndices:
    def __init__(self):
        self.created: list[dict] = []

    async def exists(self, index):
        return bool(self.created)

    async def create(self, index, mappings):
        self.created.append(mappings)


class FakeClient:
    def __init__(self, hits: list[str] | None = None):
        self.indices = FakeIndices()
        self.calls: list[tuple[str, dict]] = []
        self.hits = hits or []

    async def bulk(self, **kwargs):
        self.calls.append(("bulk", kwargs))

    async def delete_by_query(self, **kwargs):
        self.calls.append(("delete_by_query", kwargs))

    async def search(self, **kwargs):
        self.calls.append(("search", kwargs))
        return {"hits": {"hits": [{"_id": i} for i in self.hits]}}


async def test_add_creates_the_english_index_once_and_waits_until_searchable():
    client = FakeClient()
    index = ElasticsearchIndex("unused", "chunks", client=client)
    chunk, document = uuid.uuid4(), uuid.uuid4()
    await index.add([chunk], [document], ["Refunds are processed within 14 days."])
    await index.add([uuid.uuid4()], [document], ["A second upload."])
    assert client.indices.created == [MAPPINGS]
    assert MAPPINGS["properties"]["content"]["analyzer"] == "english"
    name, kwargs = client.calls[0]
    assert name == "bulk" and kwargs["refresh"] == "wait_for"
    assert kwargs["operations"][0] == {"index": {"_index": "chunks", "_id": str(chunk)}}
    assert kwargs["operations"][1]["document_id"] == str(document)


async def test_search_returns_chunk_ids_in_bm25_order_with_a_stable_tie_break():
    ids = [uuid.uuid4(), uuid.uuid4()]
    client = FakeClient(hits=[str(i) for i in ids])
    client.indices.created.append(MAPPINGS)
    index = ElasticsearchIndex("unused", "chunks", client=client)
    assert await index.search("refund policy", 10) == ids
    _, kwargs = client.calls[0]
    assert kwargs["query"] == {"match": {"content": "refund policy"}}
    assert kwargs["sort"] == [{"_score": "desc"}, {"chunk_id": "asc"}]
    assert kwargs["size"] == 10


async def test_search_before_any_upload_returns_nothing():
    index = ElasticsearchIndex("unused", "chunks", client=FakeClient(hits=["ignored"]))
    assert await index.search("anything", 5) == []


async def test_deleting_a_document_removes_its_chunks():
    client = FakeClient()
    client.indices.created.append(MAPPINGS)
    document = uuid.uuid4()
    await ElasticsearchIndex("unused", "chunks", client=client).delete_document(document)
    name, kwargs = client.calls[0]
    assert name == "delete_by_query"
    assert kwargs["query"] == {"term": {"document_id": str(document)}}


async def test_keyword_search_uses_elasticsearch_when_it_is_configured(monkeypatch):
    chunk = uuid.uuid4()
    client = FakeClient(hits=[str(chunk)])
    client.indices.created.append(MAPPINGS)
    es = ElasticsearchIndex("unused", "chunks", client=client)
    monkeypatch.setattr(search, "elasticsearch_index", lambda: es)
    # db=None: the Postgres path would fail, so this only passes if Elasticsearch answers
    assert await search.keyword_search(None, "refund", 5) == [chunk]
