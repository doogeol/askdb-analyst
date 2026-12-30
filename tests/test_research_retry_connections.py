"""A tool-enabled research sub-question spends retries only in the research engine."""
import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import pytest

from askdb import agent, apps, backends, live, retry, web
from test_apps import shop  # noqa: F401
from test_claude_always import claude  # noqa: F401


@pytest.mark.parametrize("signal", [
    "HTTP 429", "too many requests", "rate_limit_error", "Rate limit reached for requests per minute",
    "API Error: 429 rate limit", "HTTP 503", "529 overloaded", "connection reset", "Request timed out",
])
def test_research_transient(signal):
    assert retry.research_transient(signal)


@pytest.mark.parametrize("signal", [
    "", "unexpected response", "HTTP 429 insufficient_quota", "429 billing_error", "HTTP 429 credit balance",
    "usage limit reached|1900000000", "HTTP 429 you hit your weekly limit", "rate limit 429 daily quota exhausted",
    "HTTP 429 permission denied", "HTTP 401 connection reset", "503 context_length_exceeded", "HTTP 403",
])
def test_permanent_failure_wins_even_with_a_transient_signal(signal):
    assert not retry.research_transient(signal)


@pytest.fixture
def research(monkeypatch):
    token = live.RESEARCH.set(("r0123456789", 2, 4))
    monkeypatch.setattr(retry, "attempts", lambda *a: pytest.fail("nested retry loop"))
    try:
        yield
    finally:
        live.RESEARCH.reset(token)


@pytest.mark.parametrize("signal,eligible", [
    ("HTTP 429 rate limit", True), ("HTTP 503", True), ("HTTP 429 quota exceeded", False),
    ("HTTP 401 authentication_error", False), ("HTTP 429 contract_spend_limit_reached", False),
])
def test_app_delegates_only_transient_failures(research, claude, shop, monkeypatch, signal, eligible):
    claude.mode("flaky")
    monkeypatch.setenv("FAKE_ERROR", signal)
    monkeypatch.setenv("FAKE_FAILS", "2")
    with pytest.raises(backends.BackendError) as failure:
        claude.ask(shop)
    assert isinstance(failure.value, backends.IncompleteResearchReply) is eligible
    assert len(claude.runs()) == 1


@pytest.mark.parametrize("signal", ["HTTP 429", "HTTP 503"])
def test_opencode_does_not_retry_inside_the_research_slot(research, fake_cli, shop, monkeypatch, signal):
    backends.update_settings({"backend": "opencode", "answer_retries": 20})
    choice = backends.Choice("opencode", None, "saved")
    monkeypatch.setattr(backends, "status_of", lambda *a, **k: {"ready": True})
    fake_cli.mode("flaky")
    monkeypatch.setenv("FAKE_FAILS", "2")
    monkeypatch.setenv("FAKE_ERROR", signal)
    with apps.clicked(), pytest.raises(backends.IncompleteResearchReply):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], choice))
    assert len([c for c in fake_cli.runs() if "질문:" in (c.get("prompt") or "")]) == 1


def _api(monkeypatch, outcome):
    clients, calls = [], []
    item = {"kind": "page", "state": "ok"}

    def client(**options):
        clients.append(options)
        return AsyncMock()

    async def ask(*args, on_web, **kwargs):
        calls.append(1)
        if on_web:
            on_web(item)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(anthropic, "AsyncAnthropic", client)
    monkeypatch.setattr(agent, "mcp_session", lambda project: contextlib.nullcontext(None))
    monkeypatch.setattr(agent, "ask_once", ask)
    choice = backends.Choice("claude_api", None, "saved")
    request = web.answer(None, "q", [], choice, None, lambda *a: None, digest=False)
    return request, clients, calls, item


def _status(kind, code, message):
    response = SimpleNamespace(status_code=code, headers={}, request=SimpleNamespace())
    return kind(message, response=response, body=None)


@pytest.mark.parametrize("failure", [
    _status(anthropic.RateLimitError, 429, "HTTP 429"),
    _status(anthropic.InternalServerError, 503, "overloaded"),
    anthropic.APIConnectionError(request=SimpleNamespace()),
    agent.Answer(),
])
def test_research_api_returns_web_usage_without_api_or_sdk_retries(research, monkeypatch, failure):
    request, clients, calls, item = _api(monkeypatch, failure)
    with pytest.raises(backends.IncompleteResearchReply) as exc:
        asyncio.run(request)
    assert exc.value.web == [item]
    assert clients == [{"max_retries": 0}] and calls == [1]


@pytest.mark.parametrize("failure,wrote", [
    (_status(anthropic.RateLimitError, 429, "insufficient_quota"), False),
    (_status(anthropic.AuthenticationError, 401, "invalid credentials"), False),
    (_status(anthropic.BadRequestError, 400, "invalid request"), False),
    (_status(anthropic.RateLimitError, 429, "contract_spend_limit_reached"), False),
    (_status(anthropic.InternalServerError, 503, "overloaded"), True),
])
def test_api_does_not_resubmit_a_write_or_a_permanent_failure(research, monkeypatch, failure, wrote):
    monkeypatch.setattr(retry, "wrote", lambda: wrote)
    request, clients, calls, _ = _api(monkeypatch, failure)
    answer, error = asyncio.run(request)
    assert answer is None and error and calls == [1]
    if not wrote:
        assert not retry.research_transient(error)


def test_chat_keeps_its_own_api_retry_policy(monkeypatch):
    request, clients, calls, _ = _api(monkeypatch, _status(anthropic.RateLimitError, 429, "HTTP 429"))
    answer, error = asyncio.run(request)
    assert answer is None and "한도" in error and clients == [{}] and calls == [1]
    assert retry.classify("HTTP 429") == "limit"


@pytest.mark.parametrize("mode", ["empty", "stream-broken"])
def test_an_app_with_no_report_submits_only_once(research, claude, shop, mode):
    claude.mode(mode)
    with pytest.raises(backends.IncompleteResearchReply):
        claude.ask(shop)
    assert len(claude.runs()) == 1


def test_no_retry_after_app_wrote(research, claude, shop, monkeypatch):
    claude.mode("flaky")
    monkeypatch.setenv("FAKE_ERROR", "HTTP 429")
    monkeypatch.setattr(retry, "wrote", lambda: True)
    with pytest.raises(backends.BackendError) as exc:
        claude.ask(shop)
    assert type(exc.value) is backends.BackendError and len(claude.runs()) == 1


def test_api_budget_is_not_an_empty_result(research, monkeypatch):
    outcome = agent.Answer(budget={"hit": "turns"})
    request, _, calls, _ = _api(monkeypatch, outcome)
    answer, error = asyncio.run(request)
    assert answer is outcome and error and not retry.research_transient(error) and calls == [1]
