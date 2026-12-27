"""LangChain adapter: HybridRAG's search as a LangChain retriever, and its answer flow as an
LCEL chain. The API does not use it; it lets LangChain code use HybridRAG's retrieval.

Department isolation needs nothing extra: the retriever searches in a database session
opened as the caller, so Postgres row-level security filters every chunk, as in the API.
"""

import uuid
from dataclasses import asdict

from langchain_core.callbacks import (
    AsyncCallbackManagerForRetrieverRun,
    CallbackManagerForRetrieverRun,
)
from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import (
    Runnable,
    RunnableBranch,
    RunnableLambda,
    RunnableParallel,
    RunnablePassthrough,
)

from app import guardrails
from app.answer import (
    DECLINE_MESSAGE,
    SYSTEM_PROMPT,
    build_messages,
    extract_citations,
    guarded_messages,
    should_decline,
)
from app.auth import EVERYONE, Caller
from app.config import get_settings
from app.db import SessionLocal
from app.search import SearchHit, hybrid_search


def to_document(hit: SearchHit) -> Document:
    return Document(
        id=str(hit.chunk_id),
        page_content=hit.content,
        metadata={
            "chunk_id": str(hit.chunk_id),
            "document_id": str(hit.document_id),
            "filename": hit.filename,
            "page_number": hit.page_number,
            "section_path": list(hit.section_path),
            "score": hit.score,
        },
    )


def to_hit(doc: Document) -> SearchHit:
    m = doc.metadata
    return SearchHit(
        uuid.UUID(m["chunk_id"]),
        uuid.UUID(m["document_id"]),
        m["filename"],
        doc.page_content,
        m["page_number"],
        list(m["section_path"]),
        m["score"],
    )


class HybridRAGRetriever(BaseRetriever):
    """Dense + keyword search, RRF fusion and cross-encoder reranking, as one caller."""

    caller: Caller = EVERYONE
    top_k: int | None = None

    async def _aget_relevant_documents(
        self, query: str, *, run_manager: AsyncCallbackManagerForRetrieverRun
    ) -> list[Document]:
        async with SessionLocal(self.caller) as db:
            hits = await hybrid_search(db, query, self.top_k)
        return [to_document(h) for h in hits]

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun
    ) -> list[Document]:
        # The database driver (asyncpg) and its connection pool belong to one event loop,
        # so a second loop per call would break pooled connections.
        raise NotImplementedError("HybridRAGRetriever is async: use ainvoke or abatch")


def chat_model() -> Runnable:
    """The same OpenAI-compatible endpoint as the API (Ollama, Groq, ...)."""
    from langchain_openai import ChatOpenAI

    s = get_settings()
    return ChatOpenAI(
        model=s.llm_model,
        base_url=s.llm_base_url,
        api_key=s.llm_api_key,
        max_tokens=s.max_answer_tokens,
    )


def _screen(state: dict) -> dict:
    hits = [to_hit(d) for d in state["docs"]]
    actions = []
    if get_settings().guardrails:
        screened = guardrails.screen_hits(hits)
        hits = screened.kept
        actions += ["injection_removed"] * screened.dropped
    return {"question": state["question"], "hits": hits, "actions": actions}


def _messages(state: dict) -> list[dict]:
    build = guarded_messages if get_settings().guardrails else build_messages
    return build(state["question"], state["hits"])


def _decline(state: dict) -> dict:
    return {
        "answer": DECLINE_MESSAGE,
        "declined": True,
        "sources": [],
        "guardrails": state["actions"],
    }


def _finish(state: dict) -> dict:
    text, actions = state["text"], list(state["actions"])
    if get_settings().guardrails:
        checked = guardrails.sanitize_answer(
            text, state["hits"], [SYSTEM_PROMPT, guardrails.GUARD_PROMPT], DECLINE_MESSAGE
        )
        text, actions = checked.text, actions + checked.actions
    sources = [asdict(c) for c in extract_citations(text, state["hits"])]
    return {
        "answer": text,
        "declined": text.strip() == DECLINE_MESSAGE,
        "sources": sources,
        "guardrails": actions,
    }


def build_chain(caller: Caller = EVERYONE, model: Runnable | None = None) -> Runnable:
    """question -> {answer, declined, sources, guardrails}, with the API's guard rules:
    injected text is cut from the excerpts, a weak best match is declined without calling
    the model, and the answer is checked before it is returned."""
    answer = RunnablePassthrough.assign(
        text=RunnableLambda(_messages) | (model or chat_model()) | StrOutputParser()
    ) | RunnableLambda(_finish)
    return (
        RunnableParallel(question=RunnablePassthrough(), docs=HybridRAGRetriever(caller=caller))
        | RunnableLambda(_screen)
        | RunnableBranch((lambda s: should_decline(s["hits"]), RunnableLambda(_decline)), answer)
    )
