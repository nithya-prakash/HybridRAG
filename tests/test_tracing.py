import json

import pytest

from app import answer, tracing
from app.ingest import index_document
from tests.test_answer import POLICY, collect

sdk = pytest.importorskip("opentelemetry.sdk.trace", reason="needs `uv sync --extra tracing`")
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402


@pytest.fixture
def spans(monkeypatch):
    """Records spans in memory instead of sending them to Phoenix."""
    exporter = InMemorySpanExporter()
    provider = sdk.TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_tracer", provider.get_tracer("test"))
    yield exporter
    provider.shutdown()


def by_name(exporter) -> dict:
    return {s.name: s for s in exporter.get_finished_spans()}


def documents(span, prefix: str) -> list[dict]:
    out, i = [], 0
    while f"{prefix}.{i}.document.id" in span.attributes:
        base = f"{prefix}.{i}.document."
        out.append(
            {k: span.attributes.get(base + k) for k in ("id", "content", "score", "metadata")}
        )
        i += 1
    return out


def test_attribute_names_match_openinference():
    from openinference.semconv.trace import DocumentAttributes as D
    from openinference.semconv.trace import RerankerAttributes as R
    from openinference.semconv.trace import SpanAttributes as S

    assert tracing.SPAN_KIND == S.OPENINFERENCE_SPAN_KIND
    assert (tracing.INPUT_VALUE, tracing.OUTPUT_VALUE) == (S.INPUT_VALUE, S.OUTPUT_VALUE)
    assert tracing.RETRIEVAL_DOCUMENTS == S.RETRIEVAL_DOCUMENTS
    assert (tracing.RERANKER_INPUT_DOCUMENTS, tracing.RERANKER_OUTPUT_DOCUMENTS) == (
        R.RERANKER_INPUT_DOCUMENTS,
        R.RERANKER_OUTPUT_DOCUMENTS,
    )
    assert (tracing.RERANKER_QUERY, tracing.RERANKER_MODEL_NAME, tracing.RERANKER_TOP_K) == (
        R.RERANKER_QUERY,
        R.RERANKER_MODEL_NAME,
        R.RERANKER_TOP_K,
    )
    assert (
        tracing.DOCUMENT_ID,
        tracing.DOCUMENT_CONTENT,
        tracing.DOCUMENT_SCORE,
        tracing.DOCUMENT_METADATA,
    ) == (
        D.DOCUMENT_ID,
        D.DOCUMENT_CONTENT,
        D.DOCUMENT_SCORE,
        D.DOCUMENT_METADATA,
    )


def test_off_by_default():
    assert tracing._tracer is None  # setup() not run with TRACING=none
    tracing.setup()
    assert tracing._tracer is None
    with tracing.span("x", "CHAIN") as span:
        assert span is None


async def test_answer_is_one_trace_with_the_chunks_it_used(db, monkeypatch, spans):
    async def fake_stream(messages):
        for token in ["Passwords need ", "14 characters [1]."]:
            yield token

    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    await index_document(db, "policy.md", "md", POLICY)
    text, final = await collect(db, "How long must passwords be?")

    s = by_name(spans)
    assert set(s) == {"answer", "hybrid_search", "rerank"}
    chain, retriever, reranker = s["answer"], s["hybrid_search"], s["rerank"]
    assert len({x.context.trace_id for x in s.values()}) == 1
    assert retriever.parent.span_id == chain.context.span_id
    assert reranker.parent.span_id == retriever.context.span_id
    assert [x.attributes["openinference.span.kind"] for x in (chain, retriever, reranker)] == [
        "CHAIN",
        "RETRIEVER",
        "RERANKER",
    ]

    assert chain.attributes["input.value"] == "How long must passwords be?"
    assert chain.attributes["output.value"] == text
    assert chain.attributes["hybridrag.llm_called"] is True
    assert chain.attributes["hybridrag.citations"] == len(final.citations) == 1

    retrieved = documents(retriever, "retrieval.documents")
    assert retrieved, "no documents on the retriever span"
    assert final.citations[0].excerpt == retrieved[0]["content"]
    assert json.loads(retrieved[0]["metadata"])["filename"] == "policy.md"
    scores = [d["score"] for d in retrieved]
    assert scores == sorted(scores, reverse=True)

    reranked = documents(reranker, "reranker.output_documents")
    inputs = documents(reranker, "reranker.input_documents")
    assert len(inputs) == len(reranked) >= len(retrieved)
    assert {d["id"] for d in inputs} == {d["id"] for d in reranked}
    assert [d["id"] for d in reranked[: len(retrieved)]] == [d["id"] for d in retrieved]


async def test_declined_question_is_traced_without_an_llm_call(db, monkeypatch, spans):
    async def must_not_run(messages):
        raise AssertionError("LLM called")
        yield  # pragma: no cover

    monkeypatch.setattr(answer, "stream_tokens", must_not_run)
    await index_document(db, "policy.md", "md", POLICY)
    await collect(db, "Who won the football world cup?")

    chain = by_name(spans)["answer"]
    assert chain.attributes["hybridrag.declined"] is True
    assert chain.attributes["hybridrag.llm_called"] is False
    assert chain.attributes["output.value"] == answer.DECLINE_MESSAGE
