import datetime as dt
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app import answer, demo
from app.api import app, daily_cap
from app.config import get_settings
from eval.access_eval import DEPARTMENTS

DOCUMENTS = Path(__file__).resolve().parents[1] / "eval/datasets/documents"


async def fake_stream(messages):
    yield "Laptops use full-disk encryption [1]."


@pytest.fixture
def demo_mode(monkeypatch):
    monkeypatch.setenv("DEMO", "true")
    monkeypatch.setenv("DEMO_DAILY_QUESTIONS", "2")
    get_settings.cache_clear()
    daily_cap.cache_clear()
    yield
    monkeypatch.delenv("DEMO")
    monkeypatch.delenv("DEMO_DAILY_QUESTIONS")
    get_settings.cache_clear()
    daily_cap.cache_clear()


def test_demo_departments_match_the_access_evaluation():
    assert demo.DEPARTMENTS == DEPARTMENTS


def test_unknown_or_missing_demo_user_gets_the_default_user():
    assert demo.caller_for(None) == demo.caller_for("admin") == demo.caller_for("staff")
    assert demo.caller_for("hr").department == "hr"
    assert not any(caller.admin for _, caller in demo.USERS.values())


def test_daily_cap_counts_per_day():
    day = [dt.date(2027, 1, 1)]
    cap = demo.DailyCap(2, today=lambda: day[0])
    assert [cap.take(), cap.take(), cap.take()] == [True, True, False]
    assert cap.left() == 0
    day[0] = dt.date(2027, 1, 2)
    assert cap.left() == 2 and cap.take()


async def test_demo_is_off_by_default():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/demo")).json() == {"enabled": False}


async def test_public_demo(db, demo_mode, monkeypatch):
    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    assert await demo.seed(DOCUMENTS) == 8
    assert await demo.seed(DOCUMENTS) == 0  # already loaded: nothing is added twice

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        info = (await client.get("/demo")).json()
        assert info["enabled"] and info["questions_left_today"] == 2
        assert set(info["users"]) == {"hr", "security", "staff"}

        async def visible(user: str) -> set[str]:
            rows = (await client.get("/documents", headers={"X-Demo-User": user})).json()
            return {row["filename"] for row in rows}

        hr, security, staff = await visible("hr"), await visible("security"), await visible("staff")
        assert "compensation_and_benefits.md" in hr - security - staff
        assert {"security_policy.md", "incident_response_runbook.md"} <= security - hr - staff
        assert len(staff) == 5 and staff < hr and staff < security

        upload = await client.post("/documents", files={"file": ("a.md", b"# A\n\nText.")})
        assert upload.status_code == 403
        listed = (await client.get("/documents", headers={"X-Demo-User": "hr"})).json()
        deleted = await client.delete(f"/documents/{listed[0]['id']}")
        assert deleted.status_code == 403

        question = {"question": "Do laptops use full-disk encryption?"}
        for _ in range(2):
            response = await client.post("/ask", json=question, headers={"X-Demo-User": "security"})
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
            assert events[-1]["type"] == "done"
        capped = await client.post("/ask", json=question)
        assert capped.status_code == 429 and "used up" in capped.json()["detail"]
