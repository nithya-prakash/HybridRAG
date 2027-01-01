"""Agent mode: the LLM plans the searches. It gets one tool, search_documents, and calls it
once for each thing the question asks about, several calls in one reply if it likes, and again
if something is still missing after it has read the results. Every search runs in the user's
database session, so row-level security decides what it can return, whatever the model asks
for. The model does not write the answer here: the passages it found go to the normal answer
step, with its citation rules, guard and guardrails (app/answer.py).
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app import tracing
from app.config import get_settings
from app.search import SearchHit, hybrid_search

AGENT_PROMPT = (
    "You find the passages needed to answer a question about a company's documents. Call "
    "search_documents once for each separate thing the question asks about, with a short query "
    "in the words such a document would use; you may make several calls in one reply. Search "
    "again only if something the question asks about is still missing from the results. When "
    "you have searched for everything, reply DONE. Do not answer the question yourself."
)
SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_documents",
        "description": "Search the company documents this user may see; returns the best passages.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A short search query"}},
            "required": ["query"],
        },
    },
}

AskTools = Callable[[list[dict], list[dict]], Awaitable[Any]]  # returns the assistant message
Screen = Callable[[list[SearchHit]], list[SearchHit]]  # the guardrails' filter, or no-op


@dataclass
class Search:
    query: str
    hits: list[SearchHit]


def tool_result(hits: list[SearchHit]) -> str:
    if not hits:
        return "No passages found."
    return "\n\n".join(f'(from "{hit.filename}") {hit.content}' for hit in hits)


def parse_query(arguments: str | None, fallback: str) -> str:
    try:
        query = json.loads(arguments or "{}").get("query", "")
    except (json.JSONDecodeError, AttributeError):
        query = ""
    return str(query).strip()[:300] or fallback


def _assistant_turn(message: Any) -> dict:
    return {
        "role": "assistant",
        "content": message.content or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments},
            }
            for call in message.tool_calls
        ],
    }


async def research(
    db: AsyncSession, question: str, ask_tools: AskTools, screen: Screen
) -> list[Search]:
    """Runs the searches the model asks for, at most agent_max_searches in
    agent_max_rounds replies. If the model asks for none, searches the question itself."""
    settings = get_settings()
    messages = [
        {"role": "system", "content": AGENT_PROMPT},
        {"role": "user", "content": question},
    ]
    searches: list[Search] = []
    with tracing.span("agent", "AGENT", {tracing.INPUT_VALUE: question}) as span:
        for _ in range(settings.agent_max_rounds):
            message = await ask_tools(messages, [SEARCH_TOOL])
            if not message.tool_calls:
                break
            messages.append(_assistant_turn(message))
            for call in message.tool_calls:
                if call.function.name != SEARCH_TOOL["function"]["name"]:
                    content = "Unknown tool."
                elif len(searches) >= settings.agent_max_searches:
                    content = "Search limit reached. Reply DONE."
                else:
                    query = parse_query(call.function.arguments, question)
                    found = screen(await hybrid_search(db, query))
                    searches.append(Search(query, found[: settings.agent_hits_per_search]))
                    content = tool_result(searches[-1].hits)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
            if len(searches) >= settings.agent_max_searches:
                break
        if not searches:
            searches.append(Search(question, screen(await hybrid_search(db, question))))
        tracing.set_attributes(span, {"hybridrag.searches": " | ".join(s.query for s in searches)})
    return searches


def merge(searches: list[Search], limit: int) -> list[SearchHit]:
    """Every search's best passage first, then every second-best, and so on; each passage
    once. Each passage keeps its score against the query that found it."""
    merged, seen = [], set()
    for rank in range(max((len(s.hits) for s in searches), default=0)):
        for search in searches:
            if rank < len(search.hits) and search.hits[rank].chunk_id not in seen:
                seen.add(search.hits[rank].chunk_id)
                merged.append(search.hits[rank])
    return merged[:limit]
