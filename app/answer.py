"""Answer a question from the retrieved passages, with [n] citations, or decline."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache

import openai
import structlog
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from app import followup, guardrails, tracing, uncertainty
from app.agent import merge, research
from app.config import get_settings
from app.search import SearchHit, hybrid_search

DECLINE_MESSAGE = (
    "I don't have enough information in the indexed documents to answer this question."
)

# Unchanged since the generation results in eval/RESULTS.md were measured.
SYSTEM_PROMPT = (
    "You are a knowledgeable assistant that answers questions using ONLY the numbered "
    "context excerpts provided in the most recent system message below. Follow these "
    "rules strictly:\n"
    "1. Answer only using information contained in the context excerpts. Do not use "
    "outside knowledge, even if you know the answer. Do not infer, extrapolate, or "
    "generalize beyond what an excerpt actually states — a topic being discussed is not "
    "the same as the specific fact being confirmed. For example, an excerpt discussing "
    "remote-work days per week does NOT confirm or deny anything about international "
    "remote work unless it says so explicitly; an excerpt about schedules in general "
    "does NOT confirm a specific policy like a 4-day work week unless it says so "
    "explicitly. If the excerpts only discuss a related topic without stating the exact "
    "fact asked, that counts as not having enough information — treat it the same as "
    "rule 3 below, not as a basis for a best-guess answer.\n"
    "2. EVERY sentence that states a fact MUST end with the bracketed number of the "
    "excerpt it came from, e.g. [1] — never write a factual sentence without one. If a "
    "sentence draws on more than one excerpt, or if more than one excerpt supports the "
    "same claim, cite all of them, e.g. [1][2] — do not cite only the first supporting "
    "excerpt when others also support the same statement.\n"
    "3. If the context excerpts do not contain enough information to answer the "
    "question, say so explicitly — for example: \"I don't have enough information in the "
    'indexed documents to answer this question." Do not guess, speculate, or fabricate '
    "an answer.\n"
    "4. Keep the answer concise and directly responsive to the question.\n\n"
    "Example:\n"
    "Context:\n\n"
    '[1] (from "handbook.md")\nParis is the capital of France.\n\n'
    "Question: What is the capital of France?\n"
    "Answer: Paris is the capital of France [1].\n\n"
    "Counter-example (rule 1 — related topic, not the specific fact):\n"
    "Context:\n\n"
    '[1] (from "policy.md")\nEmployees may work remotely up to 3 days per week.\n\n'
    "Question: Can employees work fully remotely from another country?\n"
    "Answer: I don't have enough information in the indexed documents to answer this "
    "question — the context describes a days-per-week remote work allowance, not "
    "international remote work."
)

_MARKER = re.compile(r"\[(\d+)\]")


@dataclass
class Citation:
    marker: int
    filename: str
    page_number: int | None
    excerpt: str


@dataclass
class Answer:
    text: str
    declined: bool
    citations: list[Citation] = field(default_factory=list)
    guardrails: list[str] = field(default_factory=list)  # what the guardrails changed, if anything
    rewritten_query: str | None = None  # set when corrective search searched again
    entropy: float | None = None  # semantic entropy of the samples, when that check is on
    standalone_question: str | None = None  # a follow-up as it was rewritten and searched
    searches: list[str] = field(default_factory=list)  # the agent's queries, in agent mode


@lru_cache
def llm() -> AsyncOpenAI:
    settings = get_settings()
    # The SDK's own retries are off, so attempts are counted, logged and tested in one place.
    return AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key, max_retries=0)


log = structlog.get_logger("hybridrag")
RETRYABLE = (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)


def _wait(state: RetryCallState) -> float:
    """The server's Retry-After if it sends one, else exponential backoff with jitter; capped."""
    settings = get_settings()
    error = state.outcome.exception() if state.outcome else None
    response = getattr(error, "response", None)
    try:
        asked = float(response.headers["retry-after"]) if response is not None else None
    except (KeyError, TypeError, ValueError):
        asked = None
    if asked is not None:
        return min(max(asked, 0.0), settings.llm_retry_max_wait)
    backoff = wait_random_exponential(
        multiplier=settings.llm_retry_wait, max=settings.llm_retry_max_wait
    )
    return backoff(state)


def _log_retry(state: RetryCallState) -> None:
    error = state.outcome.exception() if state.outcome else None
    sleep = state.next_action.sleep if state.next_action else 0.0
    log.warning(
        "llm_retry",
        attempt=state.attempt_number,
        wait_s=round(sleep, 2),
        error=type(error).__name__,
    )


async def create_completion(**request: object):
    """One chat-completions request, retried on errors that may pass."""
    async for attempt in AsyncRetrying(
        retry=retry_if_exception_type(RETRYABLE),
        stop=stop_after_attempt(get_settings().llm_attempts),
        wait=_wait,
        before_sleep=_log_retry,
        reraise=True,
    ):
        with attempt:
            return await llm().chat.completions.create(**request)


def should_decline(hits: list[SearchHit]) -> bool:
    """The guard: if even the best passage scores low, the documents probably don't
    answer the question, so the LLM is never asked."""
    return not hits or hits[0].score < get_settings().min_rerank_score


def best_first(hits: list[SearchHit]) -> list[SearchHit]:
    return sorted(hits, key=lambda hit: hit.score, reverse=True)


def format_context(hits: list[SearchHit]) -> str:
    excerpts = []
    for i, hit in enumerate(hits, start=1):
        page = f", page {hit.page_number}" if hit.page_number is not None else ""
        excerpts.append(f'[{i}] (from "{hit.filename}"{page})\n{hit.content}')
    return "\n\n".join(excerpts)


def build_messages(question: str, hits: list[SearchHit]) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": f"Context:\n\n{format_context(hits)}"},
        {"role": "user", "content": question},
    ]


def guarded_messages(question: str, hits: list[SearchHit]) -> list[dict]:
    messages = build_messages(question, hits)
    messages.insert(1, {"role": "system", "content": guardrails.GUARD_PROMPT})
    return messages


def extract_citations(text: str, hits: list[SearchHit]) -> list[Citation]:
    """Only markers that point at a real excerpt are kept; a made-up [9] is dropped."""
    markers = sorted({int(m) for m in _MARKER.findall(text)})
    return [
        Citation(m, hits[m - 1].filename, hits[m - 1].page_number, hits[m - 1].content[:280])
        for m in markers
        if 1 <= m <= len(hits)
    ]


async def complete(messages: list[dict], temperature: float | None = None) -> str:
    settings = get_settings()
    extra = {} if temperature is None else {"temperature": temperature}
    response = await create_completion(
        model=settings.llm_model, messages=messages, max_tokens=settings.max_answer_tokens, **extra
    )
    return response.choices[0].message.content or ""


async def complete_with_tools(messages: list[dict], tools: list[dict]):
    """One planning step of agent mode: the assistant message, with its tool calls."""
    settings = get_settings()
    response = await create_completion(
        model=settings.llm_model,
        messages=messages,
        tools=tools,
        max_tokens=settings.agent_max_tokens,
    )
    return response.choices[0].message


async def stream_tokens(messages: list[dict]) -> AsyncIterator[str]:
    settings = get_settings()
    stream = await create_completion(  # retried only until the stream opens
        model=settings.llm_model,
        messages=messages,
        max_tokens=settings.max_answer_tokens,
        stream=True,
    )
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


async def answer_stream(
    db: AsyncSession,
    question: str,
    history: list[followup.Turn] | None = None,
    agent: bool = False,
) -> AsyncIterator[str | Answer]:
    """Yields text pieces as the model writes them, then the finished Answer. With a
    history, a follow-up is first rewritten into a standalone question; in agent mode the
    LLM plans the searches (app/agent.py) instead of one search of the question."""
    with tracing.span("answer", "CHAIN", {tracing.INPUT_VALUE: question}) as span:
        settings = get_settings()
        guarded = settings.guardrails
        actions, rewritten = [], None

        def screen(found: list[SearchHit]) -> list[SearchHit]:
            if not guarded:
                return found
            screened = guardrails.screen_hits(found)
            actions.extend(["injection_removed"] * screened.dropped)
            return screened.kept

        asked = await followup.standalone_question(question, history or [], complete)
        standalone = asked if asked != question else None
        if standalone:
            tracing.set_attributes(span, {"hybridrag.standalone_question": standalone})
        searches: list[str] = []
        if agent:
            found = await research(db, asked, complete_with_tools, screen)
            searches = [search.query for search in found]
            hits = merge(found, settings.agent_max_passages)
        else:
            hits = screen(await hybrid_search(db, asked))
            if should_decline(hits) and settings.corrective_search:
                hits, rewritten = await uncertainty.corrective_search(db, asked, hits, complete)
                hits = screen(hits)
                tracing.set_attributes(span, {"hybridrag.rewritten_query": rewritten})
        if should_decline(best_first(hits)):
            tracing.set_attributes(
                span,
                {
                    tracing.OUTPUT_VALUE: DECLINE_MESSAGE,
                    "hybridrag.declined": True,
                    "hybridrag.llm_called": False,
                    "hybridrag.guardrails": ",".join(actions),
                },
            )
            yield DECLINE_MESSAGE
            yield Answer(
                DECLINE_MESSAGE,
                True,
                guardrails=actions,
                rewritten_query=rewritten,
                standalone_question=standalone,
                searches=searches,
            )
            return
        messages = guarded_messages(asked, hits) if guarded else build_messages(asked, hits)
        entropy = None
        if settings.entropy_samples > 1:
            # The answer can only be shown once the samples are in, so it is not streamed.
            text, check = await uncertainty.sampled_answer(
                asked, messages, complete, settings.entropy_samples, DECLINE_MESSAGE
            )
            entropy = check.entropy
            tracing.set_attributes(span, {"hybridrag.semantic_entropy": entropy})
            if check.uncertain:
                text = DECLINE_MESSAGE
                actions.append("answers_disagreed")
        else:
            parts = []
            async for token in stream_tokens(messages):
                parts.append(token)
                yield token
            text = "".join(parts)
        if guarded:
            checked = guardrails.sanitize_answer(
                text, hits, [SYSTEM_PROMPT, guardrails.GUARD_PROMPT], DECLINE_MESSAGE
            )
            text, actions = checked.text, actions + checked.actions
        if entropy is not None:
            yield text
        declined = text.strip() == DECLINE_MESSAGE
        citations = extract_citations(text, hits)
        tracing.set_attributes(
            span,
            {
                tracing.OUTPUT_VALUE: text,
                "hybridrag.declined": declined,
                "hybridrag.llm_called": True,
                "hybridrag.citations": len(citations),
                "hybridrag.guardrails": ",".join(actions),
            },
        )
        yield Answer(text, declined, citations, actions, rewritten, entropy, standalone, searches)
