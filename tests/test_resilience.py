"""Retries around the LLM, the per-user rate limit on /ask, and JSON logs with a request id."""

import io
import json
import logging
from types import SimpleNamespace

import httpx
import openai
import pytest
import structlog
from httpx import ASGITransport, AsyncClient
from structlog.testing import capture_logs

from app import answer, api, logs
from app.answer import Answer
from app.config import get_settings
from app.ratelimit import RateLimiter

REQUEST = httpx.Request("POST", "http://llm.test/v1/chat/completions")


def rate_limited(retry_after: str | None = "0") -> openai.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return openai.RateLimitError(
        "rate limited", response=httpx.Response(429, headers=headers, request=REQUEST), body=None
    )


def reply(text: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class FakeLLM:
    """Answers `create` with the next outcome: an exception is raised, anything else returned."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes, self.calls = list(outcomes), 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **request: object) -> object:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def fake_llm(monkeypatch):
    def install(*outcomes: object) -> FakeLLM:
        fake = FakeLLM(*outcomes)
        monkeypatch.setattr(answer, "llm", lambda: fake)
        return fake

    monkeypatch.setattr(get_settings(), "llm_retry_wait", 0.0)
    return install


async def test_rate_limits_and_connection_errors_are_retried_and_logged(fake_llm):
    fake = fake_llm(rate_limited(), openai.APIConnectionError(request=REQUEST), reply("Fine [1]."))
    with capture_logs() as captured:
        assert await answer.complete([{"role": "user", "content": "q"}]) == "Fine [1]."
    assert fake.calls == 3
    retries = [e for e in captured if e["event"] == "llm_retry"]
    assert [(e["attempt"], e["error"]) for e in retries] == [
        (1, "RateLimitError"),
        (2, "APIConnectionError"),
    ]


async def test_retries_stop_after_the_configured_attempts(fake_llm):
    fake = fake_llm(rate_limited(), rate_limited(), rate_limited(), reply("never"))
    with pytest.raises(openai.RateLimitError):
        await answer.complete([])
    assert fake.calls == get_settings().llm_attempts == 3


async def test_errors_that_will_not_pass_are_not_retried(fake_llm):
    denied = openai.AuthenticationError(
        "bad key", response=httpx.Response(401, request=REQUEST), body=None
    )
    fake = fake_llm(denied, reply("never"))
    with pytest.raises(openai.AuthenticationError):
        await answer.complete([])
    assert fake.calls == 1


def test_the_wait_follows_retry_after_but_is_capped():
    def state(error: BaseException) -> SimpleNamespace:
        return SimpleNamespace(outcome=SimpleNamespace(exception=lambda: error), attempt_number=1)

    assert answer._wait(state(rate_limited("2"))) == 2.0
    assert answer._wait(state(rate_limited("120"))) == get_settings().llm_retry_max_wait
    assert 0 <= answer._wait(state(rate_limited(None))) <= get_settings().llm_retry_max_wait


async def chunks(*parts: str, fail_after: bool = False):
    for part in parts:
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))])
    if fail_after:
        raise openai.APIConnectionError(request=REQUEST)


async def test_a_stream_is_retried_before_its_first_token_but_not_after(fake_llm):
    fake = fake_llm(
        openai.APIConnectionError(request=REQUEST), chunks("Laptops ", "are encrypted.")
    )
    assert [t async for t in answer.stream_tokens([])] == ["Laptops ", "are encrypted."]
    assert fake.calls == 2

    fake = fake_llm(chunks("Laptops ", fail_after=True), chunks("sent twice"))
    received = []
    with pytest.raises(openai.APIConnectionError):
        async for token in answer.stream_tokens([]):
            received.append(token)
    assert received == ["Laptops "] and fake.calls == 1  # the user never sees an answer twice


def test_the_bucket_allows_a_burst_then_one_request_per_refill():
    now = [0.0]
    limiter = RateLimiter(2, clock=lambda: now[0])
    assert [limiter.wait("ana"), limiter.wait("ana"), limiter.wait("ben")] == [0, 0, 0]
    assert limiter.wait("ana") == pytest.approx(30.0)
    now[0] = 30.0
    assert limiter.wait("ana") == 0 and limiter.wait("ana") == pytest.approx(30.0)


@pytest.fixture
def json_logs():
    root, saved = logging.getLogger(), (logging.getLogger().handlers[:], logging.getLogger().level)
    stream = io.StringIO()
    logs.setup("INFO", stream)
    yield stream
    root.handlers, root.level = saved
    logging.getLogger("uvicorn.access").disabled = False
    structlog.reset_defaults()


async def fake_answer_stream(db, question, history=None, agent=False):
    yield Answer("Laptops are encrypted.", declined=False)


async def test_ask_is_rate_limited_per_user_and_requests_are_logged_as_json(
    db, monkeypatch, json_logs
):
    monkeypatch.setattr(get_settings(), "rate_limit_per_minute", 2)
    monkeypatch.setattr(api, "answer_stream", fake_answer_stream)
    api.limiter.cache_clear()
    async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test") as client:
        statuses = [
            (await client.post("/ask", json={"question": "Encrypted?"})).status_code
            for _ in range(2)
        ]
        limited = await client.post(
            "/ask", json={"question": "Encrypted?"}, headers={"X-Request-ID": "abc-123"}
        )
    api.limiter.cache_clear()
    assert statuses == [200, 200]
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "30"
    assert limited.headers["X-Request-ID"] == "abc-123"

    lines = [json.loads(line) for line in json_logs.getvalue().splitlines()]  # every line is JSON
    requests = [line for line in lines if line["event"] == "request"]
    assert [r["status"] for r in requests] == [200, 200, 429]
    assert requests[-1]["request_id"] == "abc-123" and requests[-1]["path"] == "/ask"
    assert {"timestamp", "level", "ms", "method"} <= requests[-1].keys()
    assert any(
        line["event"] == "rate_limited" and line["request_id"] == "abc-123" for line in lines
    )
    assert "Encrypted?" not in json_logs.getvalue()  # questions are not logged
