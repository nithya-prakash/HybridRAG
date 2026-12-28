"""Two checks for answers that may be wrong. Both are off by default (app/config.py).

Corrective search: a low best score usually means the documents do not answer the question, but
sometimes the question only uses other words than the documents ("get in trouble for flagging"
against "retaliation for good-faith reports"). Before declining, the LLM rewrites the question in
the documents' words and the search runs again. The reranker scores the new passages against the
rewrite: scored against the original question they never cleared the threshold (eval/RESULTS.md).

Semantic entropy (Farquhar et al., Nature 2024): ask the same question several times; when the
answers mean different things, the model is guessing. Two answers mean the same when neither
contradicts the other and they are not neutral both ways, judged by a small NLI model (the
authors' non-strict rule). The entropy is over the share of answers with each meaning.
"""

import asyncio
import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.search import SearchHit, hybrid_search

Ask = Callable[..., Awaitable[str]]  # app.answer.complete: (messages, temperature=None) -> text
Relations = Callable[[list[tuple[str, str]]], list[str]]  # NLI label per (premise, hypothesis)

REWRITE_PROMPT = (
    "Rewrite the user's question as one search query for a company knowledge base (policies, "
    "handbooks, technical documents). Use the words such a document would use, and keep every "
    "name, number and condition from the question. Reply with the query only."
)
_THINKING = re.compile(r"<think>.*?</think>", re.S)
_LABEL = re.compile(r"^(search )?query\s*:\s*", re.I)
_MARKERS = re.compile(r"\s*\[\d+\]")


def rewrite_messages(question: str) -> list[dict]:
    return [{"role": "system", "content": REWRITE_PROMPT}, {"role": "user", "content": question}]


def clean_query(text: str, question: str) -> str:
    """The first non-empty line, without quotes or a "Query:" label; the question if none."""
    for line in _THINKING.sub("", text).splitlines():
        line = _LABEL.sub("", line.strip().strip("\"'`*")).strip("\"'`* ")
        if line:
            return line[:300]
    return question


async def corrective_search(
    db: AsyncSession, question: str, hits: list[SearchHit], ask: Ask
) -> tuple[list[SearchHit], str]:
    """Search once more with the LLM's rewrite and keep the best passages of both searches,
    each scored against the text it was searched with."""
    rewritten = clean_query(await ask(rewrite_messages(question)), question)
    again = await hybrid_search(db, rewritten)
    best = {hit.chunk_id: hit for hit in [*hits, *again]}
    ranked = sorted(best.values(), key=lambda hit: hit.score, reverse=True)
    return ranked[: get_settings().answer_top_k], rewritten


@lru_cache
def _nli():
    from sentence_transformers import CrossEncoder

    model = CrossEncoder(get_settings().nli_model)
    id2label = model.model.config.id2label
    return model, [id2label[i].lower() for i in range(len(id2label))]


def nli_relations(pairs: list[tuple[str, str]]) -> list[str]:
    model, labels = _nli()
    return [labels[int(row.argmax())] for row in model.predict(pairs, batch_size=8)]


def same_meaning(forward: str, backward: str) -> bool:
    return "contradiction" not in (forward, backward) and (forward, backward) != ("neutral",) * 2


def cluster_answers(
    question: str, answers: list[str], decline_message: str, relations: Relations = nli_relations
) -> list[int]:
    """A meaning id per answer. Greedy, as in the paper: an answer joins the first meaning whose
    first answer means the same. Declines are one meaning of their own, without the NLI model."""

    def declined(text: str) -> bool:
        return text.strip() == decline_message.strip()

    def claim(text: str) -> str:
        return f"{question} {_MARKERS.sub('', text).strip()}"

    firsts: list[int] = []  # the index of each meaning's first answer
    meanings = []
    for i, answer in enumerate(answers):
        found = None
        for meaning, j in enumerate(firsts):
            if declined(answer) or declined(answers[j]):
                same = declined(answer) and declined(answers[j])
            else:
                a, b = claim(answers[j]), claim(answer)
                same = same_meaning(*relations([(a, b), (b, a)]))
            if same:
                found = meaning
                break
        if found is None:
            found = len(firsts)
            firsts.append(i)
        meanings.append(found)
    return meanings


@dataclass
class EntropyCheck:
    meanings: list[int]
    entropy: float
    answer_share: float  # the share of answers that mean the same as the first one

    @property
    def uncertain(self) -> bool:
        """Decline when the first answer's meaning has no majority. Fixed before the
        evaluation, not tuned on it."""
        return self.answer_share <= 0.5


def entropy_check(meanings: list[int]) -> EntropyCheck:
    n = len(meanings)
    counts = Counter(meanings)
    entropy = -sum(c / n * math.log(c / n) for c in counts.values())
    return EntropyCheck(meanings, round(entropy, 4) + 0.0, counts[meanings[0]] / n)


async def sampled_answer(
    question: str,
    messages: list[dict],
    ask: Ask,
    samples: int,
    decline_message: str,
    relations: Relations | None = None,
) -> tuple[str, EntropyCheck]:
    """The first answer as the app gives it, plus samples - 1 more at a higher temperature."""
    temperature = get_settings().entropy_temperature
    answers = await asyncio.gather(
        ask(messages), *(ask(messages, temperature=temperature) for _ in range(samples - 1))
    )
    meanings = await asyncio.to_thread(
        cluster_answers, question, list(answers), decline_message, relations or nli_relations
    )
    return answers[0], entropy_check(meanings)
