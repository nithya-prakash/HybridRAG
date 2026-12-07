from app import search
from app.ingest import index_document

HANDBOOK = b"""# Handbook

## Time off

Full-time employees accrue 15 days of paid time off per year.

## Equipment

Every engineer receives a laptop on the first day and may request a second monitor.
"""


def test_rrf_prefers_an_item_found_by_both_searches():
    fused = search.reciprocal_rank_fusion([["a", "b", "c"], ["c", "d"]], k=60)
    assert fused[0] == "c"
    assert set(fused) == {"a", "b", "c", "d"}


async def test_keyword_search_matches_when_only_some_words_occur(db):
    _, chunks = await index_document(db, "handbook.md", "md", HANDBOOK)
    # "vacation" is not in the corpus; an AND query would return nothing
    hits = await search.keyword_search(db, "how many vacation days of paid time off", 5)
    time_off = next(c for c in chunks if "paid time off" in c.content)
    assert hits[0] == time_off.id


async def test_hybrid_search_finds_the_right_section(db):
    await index_document(db, "handbook.md", "md", HANDBOOK)
    hits = await search.hybrid_search(db, "Does an engineer get a second monitor?")
    assert "monitor" in hits[0].content
    assert hits[0].section_path == ["Handbook", "Equipment"]
    assert hits[0].filename == "handbook.md"


async def test_deleting_a_document_removes_its_vectors(db):
    document, _ = await index_document(db, "handbook.md", "md", HANDBOOK)
    await search.delete_from_index(document.id)
    assert await search.dense_search(search.embed_texts(["monitor"])[0], 5) == []
