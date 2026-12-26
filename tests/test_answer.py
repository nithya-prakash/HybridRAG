import uuid

from app import answer
from app.answer import DECLINE_MESSAGE, Answer, answer_stream, extract_citations
from app.ingest import index_document
from app.search import SearchHit

POLICY = b"""# Security policy

Passwords must be at least 14 characters long and are rotated every 90 days.

Laptops must use full-disk encryption.
"""


def hit(text: str, score: float = 1.0) -> SearchHit:
    return SearchHit(uuid.uuid4(), uuid.uuid4(), "policy.md", text, 1, [], score)


async def collect(db, question: str) -> tuple[str, Answer]:
    tokens, final = [], None
    async for item in answer_stream(db, question):
        if isinstance(item, Answer):
            final = item
        else:
            tokens.append(item)
    return "".join(tokens), final


def test_citations_resolve_markers_and_drop_made_up_ones():
    hits = [hit("first"), hit("second")]
    citations = extract_citations("A [2]. B [1][2]. C [9].", hits)
    assert [c.marker for c in citations] == [1, 2]
    assert citations[1].excerpt == "second"


async def test_guard_declines_without_calling_the_llm(db, monkeypatch):
    async def must_not_run(messages):
        raise AssertionError("LLM called for an unsupported question")
        yield  # pragma: no cover

    monkeypatch.setattr(answer, "stream_tokens", must_not_run)
    await index_document(db, "policy.md", "md", POLICY)
    text, final = await collect(db, "Who won the football world cup?")
    assert text == DECLINE_MESSAGE
    assert final.declined and final.citations == []


async def test_answer_streams_tokens_and_returns_citations(db, monkeypatch):
    seen = {}

    async def fake_stream(messages):
        seen["context"] = messages[-2]["content"]  # the excerpts sit just before the question
        for token in ["Passwords need ", "14 characters ", "[1]."]:
            yield token

    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    await index_document(db, "policy.md", "md", POLICY)
    text, final = await collect(db, "How long must passwords be?")
    assert text == "Passwords need 14 characters [1]."
    assert '[1] (from "policy.md", page 1)' in seen["context"]
    assert not final.declined
    assert final.citations[0].filename == "policy.md"
