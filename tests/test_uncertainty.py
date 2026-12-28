"""Corrective search and semantic entropy (app/uncertainty.py), with fakes for search and NLI."""

import math
import uuid

from app import answer, uncertainty
from app.answer import DECLINE_MESSAGE, Answer, answer_stream
from app.config import get_settings
from app.search import SearchHit
from app.uncertainty import clean_query, cluster_answers, entropy_check, same_meaning


def hit(text: str, score: float) -> SearchHit:
    return SearchHit(uuid.uuid4(), uuid.uuid4(), "policy.md", text, 1, [], score)


async def run(question: str = "How long must passwords be?") -> tuple[str, Answer]:
    tokens, final = [], None
    async for item in answer_stream(None, question):
        if isinstance(item, Answer):
            final = item
        else:
            tokens.append(item)
    return "".join(tokens), final


def test_clean_query_keeps_only_the_query():
    question = "How long must passwords be?"
    assert clean_query('Query: "minimum password length"\nBecause...', question) == (
        "minimum password length"
    )
    assert clean_query("<think>hmm</think>\n\n**password length policy**", question) == (
        "password length policy"
    )
    assert clean_query("  \n<think>only thinking</think>", question) == question


async def test_corrective_search_scores_the_new_passages_against_the_rewrite(monkeypatch):
    calls = []
    found = hit("Passwords must be at least 14 characters long.", 2.0)

    async def fake_search(db, query, top_k=None, rerank_query=None):
        calls.append((query, rerank_query))
        return [found, hit("Laptops are encrypted.", -3.0)]

    async def ask(messages, temperature=None):
        assert "search query" in messages[0]["content"]
        return "minimum password length"

    monkeypatch.setattr(uncertainty, "hybrid_search", fake_search)
    low = hit("Badges are blue.", -5.0)
    hits, rewritten = await uncertainty.corrective_search(None, "How long?", [low], ask)
    assert rewritten == "minimum password length"
    assert calls == [("minimum password length", None)]
    assert [h.score for h in hits] == [2.0, -3.0, -5.0]  # both searches, best first


async def test_answer_stream_searches_again_only_when_it_would_decline(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "corrective_search", True)
    monkeypatch.setattr(settings, "guardrails", False)
    searches = []

    async def fake_search(db, query, top_k=None, rerank_query=None):
        searches.append(query)
        if query == "How long must passwords be?":  # the user's own words find nothing good
            return [hit("Badges are blue.", -5.0)]
        return [hit("Passwords must be at least 14 characters long.", 3.0)]

    async def ask(messages, temperature=None):
        return "minimum password length"

    async def fake_stream(messages):
        assert "14 characters" in messages[-2]["content"]
        yield "At least 14 characters [1]."

    monkeypatch.setattr(answer, "hybrid_search", fake_search)
    monkeypatch.setattr(uncertainty, "hybrid_search", fake_search)
    monkeypatch.setattr(answer, "complete", ask)
    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    text, final = await run()
    assert text == "At least 14 characters [1]."
    assert final.rewritten_query == "minimum password length" and not final.declined
    assert searches == ["How long must passwords be?", "minimum password length"]


def test_same_meaning_is_the_non_strict_rule():
    assert same_meaning("entailment", "neutral")
    assert same_meaning("entailment", "entailment")
    assert not same_meaning("neutral", "neutral")
    assert not same_meaning("entailment", "contradiction")


def fake_relations(pairs):
    """Answers mean the same when they name the same number."""

    def number(text):
        return next((w for w in text.split() if w.strip(".").isdigit()), None)

    return ["entailment" if number(a) == number(b) else "contradiction" for a, b in pairs]


def test_clusters_by_meaning_and_keeps_declines_apart():
    answers = ["It is 14 [1].", "Fourteen: 14.", "It is 12.", DECLINE_MESSAGE, DECLINE_MESSAGE]
    meanings = cluster_answers("How long?", answers, DECLINE_MESSAGE, fake_relations)
    assert meanings == [0, 0, 1, 2, 2]
    check = entropy_check(meanings)
    assert check.answer_share == 0.4 and check.uncertain
    assert math.isclose(
        check.entropy, -(0.4 * math.log(0.4) * 2 + 0.2 * math.log(0.2)), abs_tol=1e-4
    )
    assert (
        entropy_check([0, 0, 0, 1]).answer_share == 0.75
        and not entropy_check([0, 0, 0, 1]).uncertain
    )
    assert entropy_check([0, 0, 0]).entropy == 0.0


async def test_answer_stream_declines_when_the_samples_disagree(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "entropy_samples", 4)
    monkeypatch.setattr(settings, "guardrails", False)
    replies = iter(["It is 14 [1].", "It is 12 [1].", "It is 16 [1].", "It is 14 [1]."])
    temperatures = []

    async def fake_search(db, query, top_k=None, rerank_query=None):
        return [hit("Passwords must be at least 14 characters long.", 3.0)]

    async def ask(messages, temperature=None):
        temperatures.append(temperature)
        return next(replies)

    async def must_not_stream(messages):
        raise AssertionError("the sampled answer is not streamed")
        yield  # pragma: no cover

    monkeypatch.setattr(answer, "hybrid_search", fake_search)
    monkeypatch.setattr(answer, "complete", ask)
    monkeypatch.setattr(answer, "stream_tokens", must_not_stream)
    monkeypatch.setattr(uncertainty, "nli_relations", fake_relations)
    text, final = await run()
    assert temperatures == [None, 1.0, 1.0, 1.0]  # the first answer as usual, then samples
    assert text == DECLINE_MESSAGE and final.declined
    assert final.guardrails == ["answers_disagreed"] and final.entropy > 1.0

    replies = iter(["It is 14 [1].", "Fourteen: 14 [1].", "It is 14.", "It is 12."])
    text, final = await run()
    assert text == "It is 14 [1]." and not final.declined and final.citations
