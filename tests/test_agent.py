"""Follow-up questions (app/followup.py) and agent mode (app/agent.py), with a stand-in LLM."""

import json
import uuid
from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient

from app import answer, api
from app.agent import Search, merge, parse_query
from app.answer import Answer, answer_stream
from app.auth import Caller
from app.config import get_settings
from app.db import SessionLocal
from app.demo import DailyCap
from app.followup import Turn, condense_messages
from app.ingest import index_document
from app.search import SearchHit

VACATION = b"# Handbook\n\nFull-time employees accrue 15 vacation days every year."
PASSWORDS = b"# Security\n\nPasswords must be at least 14 characters long."
PAY = b"# Pay\n\nSalary bands for engineers are reviewed every March."
QUESTION = "How many vacation days do employees accrue, and how long must passwords be?"


def tool_call(query: str) -> SimpleNamespace:
    function = SimpleNamespace(name="search_documents", arguments=json.dumps({"query": query}))
    return SimpleNamespace(id=f"call-{uuid.uuid4().hex[:6]}", function=function)


def reply(*queries: str) -> SimpleNamespace:
    """An assistant message: tool calls for the queries, or "DONE" if there are none."""
    return SimpleNamespace(
        content="" if queries else "DONE", tool_calls=[tool_call(q) for q in queries]
    )


class Planner:
    """Stand-in for complete_with_tools: returns the given replies in turn, then DONE."""

    def __init__(self, *replies: SimpleNamespace) -> None:
        self.replies, self.calls = list(replies), []

    async def __call__(self, messages, tools):
        self.calls.append([dict(m) for m in messages])
        return self.replies.pop(0) if self.replies else reply()


async def collect(db, question, history=None, agent=False) -> Answer:
    async for item in answer_stream(db, question, history, agent):
        if isinstance(item, Answer):
            return item


def capture_context(monkeypatch) -> dict:
    seen = {}

    async def fake_stream(messages):
        seen["context"], seen["question"] = messages[-2]["content"], messages[-1]["content"]
        yield "Answer [1]."

    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    return seen


async def test_agent_answers_from_every_search_it_planned(db, monkeypatch):
    await index_document(db, "handbook.md", "md", VACATION)
    await index_document(db, "security.md", "md", PASSWORDS)
    planner = Planner(reply("vacation days employees accrue", "passwords characters long"))
    monkeypatch.setattr(answer, "complete_with_tools", planner)
    seen = capture_context(monkeypatch)

    final = await collect(db, QUESTION, agent=True)

    assert final.searches == ["vacation days employees accrue", "passwords characters long"]
    assert "handbook.md" in seen["context"] and "security.md" in seen["context"]
    assert seen["question"] == QUESTION  # the answer step gets the user's question
    assert len(planner.calls) == 2  # the searches, then DONE after reading the results
    results = [m["content"] for m in planner.calls[1] if m["role"] == "tool"]
    assert any("15 vacation days" in r for r in results) and any(
        "14 characters" in r for r in results
    )


async def test_one_search_of_the_question_misses_the_second_document(db, monkeypatch):
    """Why the agent exists: with the fake reranker, one search finds only one document."""
    await index_document(db, "handbook.md", "md", VACATION)
    await index_document(db, "security.md", "md", PASSWORDS)
    monkeypatch.setattr(get_settings(), "answer_top_k", 1)
    seen = capture_context(monkeypatch)
    await collect(db, QUESTION)
    assert ("handbook.md" in seen["context"]) != ("security.md" in seen["context"])


async def test_agent_stops_at_the_search_limit(db, monkeypatch):
    await index_document(db, "handbook.md", "md", VACATION)
    queries = ("vacation days", "vacation accrue", "employees vacation")
    planner = Planner(*[reply(*queries)] * 5)
    monkeypatch.setattr(answer, "complete_with_tools", planner)
    capture_context(monkeypatch)

    final = await collect(db, "How many vacation days?", agent=True)

    assert len(final.searches) == get_settings().agent_max_searches == 4
    assert len(planner.calls) == 2  # stopped once the limit was reached
    sent_back = [m for m in planner.calls[-1] if m["role"] == "tool"]
    assert len(sent_back) == 3  # only the first round's results went back to the model


async def test_agent_searches_the_question_when_the_model_plans_nothing(db, monkeypatch):
    await index_document(db, "handbook.md", "md", VACATION)
    monkeypatch.setattr(answer, "complete_with_tools", Planner(reply()))
    seen = capture_context(monkeypatch)
    final = await collect(db, "How many vacation days do employees accrue?", agent=True)
    assert final.searches == ["How many vacation days do employees accrue?"]
    assert "handbook.md" in seen["context"]


async def test_agent_declines_without_an_answer_call_when_nothing_clears_the_guard(db, monkeypatch):
    async def must_not_run(messages):
        raise AssertionError("answer written without a passage above the guard")
        yield  # pragma: no cover

    await index_document(db, "handbook.md", "md", VACATION)
    monkeypatch.setattr(answer, "complete_with_tools", Planner(reply("football", "weather")))
    monkeypatch.setattr(answer, "stream_tokens", must_not_run)
    final = await collect(db, "Who won the cup, and will it rain?", agent=True)
    assert final.declined and final.searches == ["football", "weather"]


async def test_agent_searches_cannot_reach_another_departments_documents(db, monkeypatch):
    await index_document(db, "pay.md", "md", PAY, "hr")
    await index_document(db, "handbook.md", "md", VACATION)
    planner = Planner(reply("salary bands for engineers reviewed every March"))
    monkeypatch.setattr(answer, "complete_with_tools", planner)
    seen = capture_context(monkeypatch)

    async with SessionLocal(Caller()) as session:  # a user without a department
        final = await collect(session, "When are salary bands reviewed?", agent=True)

    results = [m["content"] for call in planner.calls for m in call if m["role"] == "tool"]
    shown = " ".join(results) + seen.get("context", "")
    assert results and "reviewed every March" not in shown and "pay.md" not in shown
    assert final.declined  # nothing it may see answers the question


async def test_a_follow_up_is_rewritten_before_it_is_searched(db, monkeypatch):
    await index_document(db, "handbook.md", "md", VACATION)
    asked = []

    async def fake_complete(messages, temperature=None):
        asked.append(messages[-1]["content"])
        return "How many vacation days do full-time employees accrue every year?"

    monkeypatch.setattr(answer, "complete", fake_complete)
    seen = capture_context(monkeypatch)
    history = [Turn("What is the vacation policy?", "Employees get paid vacation [1].")]

    final = await collect(db, "How many days is that?", history)

    assert final.standalone_question.startswith("How many vacation days")
    assert "handbook.md" in seen["context"]
    assert seen["question"] == final.standalone_question
    assert "User: What is the vacation policy?" in asked[0]
    assert asked[0].endswith("Last message: How many days is that?")


async def test_no_rewrite_without_history(db, monkeypatch):
    async def must_not_run(messages, temperature=None):
        raise AssertionError("rewrote a question that has no history")

    await index_document(db, "handbook.md", "md", VACATION)
    monkeypatch.setattr(answer, "complete", must_not_run)
    capture_context(monkeypatch)
    final = await collect(db, "How many vacation days do employees accrue?", [])
    assert final.standalone_question is None


def test_condense_keeps_the_last_turns_without_markers():
    history = [Turn(f"question {i}", "Paid [1] leave [2].") for i in range(4)]
    history.append(Turn("question 4", "y" * 900))
    text = condense_messages("and then?", history)[1]["content"]
    assert "question 1" not in text and "question 2" in text and "question 4" in text
    assert "Assistant: Paid leave." in text and "[1]" not in text
    assert "y" * 600 in text and "y" * 601 not in text


def test_parse_query_falls_back_to_the_question():
    assert parse_query('{"query": " passwords "}', "q") == "passwords"
    assert parse_query("not json", "q") == "q"
    assert parse_query('{"other": 1}', "q") == "q"


def test_merge_takes_each_searchs_best_first_and_every_passage_once():
    a, b, c = (SearchHit(uuid.uuid4(), uuid.uuid4(), f"{n}.md", n, None, [], 1.0) for n in "abc")
    merged = merge([Search("one", [a, b]), Search("two", [c, a])], limit=5)
    assert [h.content for h in merged] == ["a", "c", "b"]
    assert len(merge([Search("one", [a, b]), Search("two", [c])], limit=2)) == 2


def test_daily_cap_counts_model_calls():
    cap = DailyCap(5)
    assert cap.take(4) and not cap.take(2) and cap.take(1) and cap.left() == 0


async def test_ask_passes_history_and_agent_mode_on(db, monkeypatch):
    seen = {}

    async def fake_answer_stream(db, question, history=None, agent=False):
        seen.update(question=question, history=history, agent=agent)
        yield Answer("ok", declined=False)

    monkeypatch.setattr(api, "answer_stream", fake_answer_stream)
    body = {"question": "and then?", "history": [{"question": "q1", "answer": "a1"}], "agent": True}
    async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test") as client:
        response = await client.post("/ask", json=body)
    assert response.status_code == 200
    assert seen == {"question": "and then?", "history": [Turn("q1", "a1")], "agent": True}
