"""Optional tracing to Arize Phoenix (TRACING=phoenix, `uv sync --extra tracing`).

Each question becomes one trace: an `answer` span (CHAIN) containing `hybrid_search`
(RETRIEVER), its `rerank` (RERANKER) and the LLM call, which OpenInference's OpenAI
instrumentor records with the prompt, answer and token counts. Attribute names follow the
OpenInference conventions, so Phoenix shows the retrieved chunks and their scores.

With TRACING=none (the default) nothing is imported and every helper is a no-op.
"""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from app.config import get_settings

# OpenInference attribute names (openinference-semantic-conventions), written out here so
# the app does not import tracing packages when tracing is off. tests/test_tracing.py
# checks them against the package.
SPAN_KIND = "openinference.span.kind"
INPUT_VALUE = "input.value"
OUTPUT_VALUE = "output.value"
RETRIEVAL_DOCUMENTS = "retrieval.documents"
RERANKER_INPUT_DOCUMENTS = "reranker.input_documents"
RERANKER_OUTPUT_DOCUMENTS = "reranker.output_documents"
RERANKER_QUERY = "reranker.query"
RERANKER_MODEL_NAME = "reranker.model_name"
RERANKER_TOP_K = "reranker.top_k"
DOCUMENT_ID = "document.id"
DOCUMENT_CONTENT = "document.content"
DOCUMENT_SCORE = "document.score"
DOCUMENT_METADATA = "document.metadata"

_tracer = None
_provider = None


def setup() -> None:
    """Called once at API start-up."""
    global _tracer, _provider
    settings = get_settings()
    if settings.tracing != "phoenix" or _tracer is not None:
        return
    from openinference.instrumentation.openai import OpenAIInstrumentor
    from phoenix.otel import register

    _provider = register(
        project_name=settings.phoenix_project,
        endpoint=settings.phoenix_endpoint,
        api_key=settings.phoenix_api_key or None,
        batch=True,
        set_global_tracer_provider=False,
        verbose=False,
    )
    OpenAIInstrumentor().instrument(tracer_provider=_provider)
    _tracer = _provider.get_tracer("hybridrag")


def shutdown() -> None:
    """Sends spans still waiting in the batch before the process exits."""
    if _provider is not None:
        _provider.shutdown()


@contextmanager
def span(name: str, kind: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """A span when tracing is on, otherwise None."""
    if _tracer is None:
        yield None
        return
    with _tracer.start_as_current_span(
        name, attributes={SPAN_KIND: kind, **(attributes or {})}
    ) as current:
        yield current


def set_attributes(current: Any, attributes: dict[str, Any]) -> None:
    if current is not None:
        current.set_attributes(attributes)


def set_document_ids(current: Any, prefix: str, ids: Sequence[Any]) -> None:
    if current is not None:
        for i, document_id in enumerate(ids):
            current.set_attribute(f"{prefix}.{i}.{DOCUMENT_ID}", str(document_id))


def set_documents(current: Any, prefix: str, hits: Sequence[Any]) -> None:
    """Flattens search hits into `prefix.{i}.document.*` attributes."""
    if current is None:
        return
    for i, hit in enumerate(hits):
        base = f"{prefix}.{i}."
        metadata = {
            "document_id": str(hit.document_id),
            "filename": hit.filename,
            "page": hit.page_number,
        }
        current.set_attribute(base + DOCUMENT_ID, str(hit.chunk_id))
        current.set_attribute(base + DOCUMENT_CONTENT, hit.content)
        current.set_attribute(base + DOCUMENT_METADATA, json.dumps(metadata))
        current.set_attribute(base + DOCUMENT_SCORE, float(hit.score))
