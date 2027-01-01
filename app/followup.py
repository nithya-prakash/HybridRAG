"""Follow-up questions. The API keeps no state: the client sends the last turns with each
question. A follow-up such as "and for part-timers?" is rewritten into a standalone question
first, because the search only sees the words of the question it gets. Only the rewrite sees
the earlier turns; the answer step gets the standalone question and the passages, as always.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.config import get_settings
from app.uncertainty import clean_query

Ask = Callable[..., Awaitable[str]]  # app.answer.complete

CONDENSE_PROMPT = (
    "Rewrite the user's last message as one standalone question about the company's "
    "documents, using the conversation so far to fill in what it refers to. Keep every name, "
    "number and condition. If it already stands on its own, return it unchanged. Reply with "
    "the question only; do not answer it."
)
ANSWER_CHARS = 600  # of each earlier answer, enough to resolve "it" and "that"
_MARKERS = re.compile(r"\s*\[\d+\]")


@dataclass
class Turn:
    question: str
    answer: str


def condense_messages(question: str, history: list[Turn]) -> list[dict]:
    lines = []
    for turn in history[-get_settings().history_turns :]:
        answer = _MARKERS.sub("", turn.answer)[:ANSWER_CHARS]
        lines += [f"User: {turn.question}", f"Assistant: {answer}"]
    conversation = "\n".join(lines)
    return [
        {"role": "system", "content": CONDENSE_PROMPT},
        {
            "role": "user",
            "content": f"Conversation so far:\n{conversation}\n\nLast message: {question}",
        },
    ]


async def standalone_question(question: str, history: list[Turn], ask: Ask) -> str:
    """The question unchanged when there is no history; otherwise the LLM's rewrite."""
    if not history or get_settings().history_turns <= 0:
        return question
    return clean_query(await ask(condense_messages(question, history)), question)
