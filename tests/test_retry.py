"""0.8.10.5: a question run that ends with a transient error ("Request timed out", a lost connection, a 5xx, an
empty reply) is tried again, up to 설정 › 답변 › 자동 재시도 횟수 times (askdb/retry.py). No real program is run:
tests/fakes/fake_claude.py and fake_opencode.py stand in, and the clock and the waits are fakes."""
import asyncio
import os
from pathlib import Path

import pytest

from askdb import apps, backends, ext_registry, ext_runtime, keepsession, retry
from conftest import fake_cli  # noqa: F401  (fixture)
from test_apps import claude, shop  # noqa: F401  (fixtures)
from test_keepsession_run import Chat, flags, homes, ready  # noqa: F401  (homes: autouse there, needed here too)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-ins are POSIX scripts")


class Time:
    """A fake clock and sleep: a wait is recorded and moves the clock, nothing really waits."""

    def __init__(self):
        self.now, self.waits = 0.0, []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def fake(monkeypatch):
    time = Time()
    monkeypatch.setattr(retry, "clock", time.clock)
    monkeypatch.setattr(retry, "sleep", time.sleep)
    monkeypatch.setattr(retry, "jitter", lambda: 0.5)  # no jitter: the middle of the +-10 %
    notes = []
    token = retry.NOTE.set(notes.append)
    yield time, notes
    retry.NOTE.reset(token)


@pytest.fixture
def app(claude, monkeypatch):
    backends.update_settings({"backend": claude.name, claude.name: {"model": None}, "answer_retries": 20})
    claude.consent()
    monkeypatch.setenv("FAKE_MODE", "flaky")
    return claude


def fails(monkeypatch, count, error=None):
    monkeypatch.setenv("FAKE_FAILS", str(count))
    if error:
        monkeypatch.setenv("FAKE_ERROR", error)


# --- the retry ---------------------------------------------------------------------------------------

def test_three_timeouts_then_the_answer(app, shop, fake, monkeypatch):
    time, notes = fake
    fails(monkeypatch, 3)
    answer = app.ask(shop)
    assert answer.text and len(app.runs()) == 4
    assert time.waits == [2, 4, 8]  # exponential, from 2 s
    assert [(n["n"], n["of"]) for n in notes] == [(1, 20), (2, 20), (3, 20)]
    assert all("Request timed out" in n["why"] for n in notes)  # what the screen shows: 재시도 3/20 (Request timed out)


def test_every_try_fails_the_last_words_and_the_count_are_said(app, shop, fake, monkeypatch):
    time, notes = fake
    fails(monkeypatch, 99)
    with pytest.raises(backends.BackendError) as caught:
        app.ask(shop)
    said = str(caught.value)
    assert "Request timed out" in said and "20회" in said and "원문" in said
    assert len(app.runs()) == 21 and len(time.waits) == 20  # the run and twenty tries
    assert time.waits[:6] == [2, 4, 8, 16, 30, 30] and max(time.waits) <= 30
    assert notes[-1]["n"] == 20


def test_the_wait_has_a_small_jitter_and_never_passes_30_seconds(monkeypatch):
    for number, base in ((1, 2), (2, 4), (4, 16), (5, 30), (12, 30)):
        monkeypatch.setattr(retry, "jitter", lambda: 0.0)
        low = retry.wait_for(number)
        monkeypatch.setattr(retry, "jitter", lambda: 1.0)
        high = retry.wait_for(number)
        assert low <= base <= high <= 30 and high - low <= 0.2 * base + 0.01


def test_off_is_off(app, shop, fake, monkeypatch):
    backends.update_settings({"answer_retries": 0})
    fails(monkeypatch, 1)
    with pytest.raises(backends.BackendError, match="Request timed out"):
        app.ask(shop)
    assert len(app.runs()) == 1 and not fake[0].waits


@pytest.mark.parametrize("error", ["ECONNRESET", "getaddrinfo EAI_AGAIN api.anthropic.com", "socket hang up",
                                   "API Error: 500 Internal server error", "overloaded_error", "HTTP 503 Service Unavailable",
                                   "stream ended unexpectedly: Connection error."])
def test_each_transient_wording_is_tried_again(app, shop, fake, monkeypatch, error):
    fails(monkeypatch, 1, error)
    assert app.ask(shop).text and len(app.runs()) == 2


def test_an_empty_answer_is_tried_again(app, shop, fake, monkeypatch):
    app.mode("empty")
    with pytest.raises(backends.BackendError):
        app.ask(shop)
    assert len(app.runs()) > 20  # the run and the tries (the compatibility try beside them)
    assert fake[0].waits[0] == 2


# --- what is not retried ----------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["signed-out", "rate-limit", "model-not-found", "uses-bash"])
def test_sign_in_limit_model_and_violation_are_not_retried(app, shop, fake, mode):
    app.mode(mode)
    with pytest.raises(backends.BackendError):
        app.ask(shop)
    assert not fake[0].waits and not fake[1]
    assert len(app.runs()) <= 2  # the compatibility try of an older failure at most


@pytest.mark.parametrize("error", ["Usage limit reached|1900000000", "API Error: 429 rate limit", "Error 401 Unauthorized",
                                   "prompt is too long: 250000 tokens", "400 Bad Request", "invalid x-api-key"])
def test_limits_auth_and_permanent_errors_are_judged_as_such(error):
    assert retry.classify(error) in ("limit", "stop")


def test_the_person_pressing_stop_ends_a_wait_and_nothing_is_run_again(app, shop, monkeypatch):
    fails(monkeypatch, 99)
    started = asyncio.Event()

    async def hold(seconds):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(retry, "sleep", hold)

    async def scenario():
        task = asyncio.ensure_future(backends.ask_cli(shop, "금액은?", [], app.choice()))
        await asyncio.wait_for(started.wait(), 60)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with apps.clicked():
        asyncio.run(scenario())
    assert len(app.runs()) == 1


def test_a_question_that_already_wrote_is_not_tried_again(app, shop, fake, monkeypatch):
    fails(monkeypatch, 1)
    monkeypatch.setattr(ext_registry, "usable_tools", lambda *a, **k: [])
    scope = ext_runtime.Scope(Path("/no/such/folder"), "c", "a")
    scope.calls.append({"server": "wiki", "tool": "save_page", "outcome": "ok"})  # an external tool that is not read-only
    scope.wrote = True  # what `read_events` sets for such a call
    token = ext_runtime.RUN.set(scope)
    try:
        with pytest.raises(backends.BackendError, match="Request timed out"):
            app.ask(shop)
    finally:
        ext_runtime.RUN.reset(token)
    assert len(app.runs()) == 1 and not fake[0].waits


def test_a_read_only_or_refused_external_call_is_no_write(app, shop, fake, monkeypatch):
    fails(monkeypatch, 1)
    monkeypatch.setattr(ext_registry, "usable_tools", lambda *a, **k: [
        {"server_name": "docs", "tool": "search", "read_only": True}])
    scope = ext_runtime.Scope(Path("/no/such/folder"), "c", "a")
    scope.calls += [{"server": "docs", "tool": "search", "outcome": "ok"}, {"server": "wiki", "tool": "save", "outcome": "refused"}]
    token = ext_runtime.RUN.set(scope)
    try:
        assert app.ask(shop).text
    finally:
        ext_runtime.RUN.reset(token)
    assert len(app.runs()) == 2


def test_the_total_time_is_capped_by_the_answer_limit(app, shop, fake, monkeypatch):
    time, _ = fake
    backends.update_settings({"time_limits": {"answer": 60}})
    fails(monkeypatch, 99)
    with pytest.raises(backends.BackendError, match="1분"):
        app.ask(shop)
    assert time.waits == [2, 4, 8, 16] and len(app.runs()) == 5  # 30 more would pass the 60 seconds
    assert retry.Budget.begin(None, None).cap == 30 * 60  # without a limit: half an hour


# --- the other connections and paths -----------------------------------------------------------------------

def test_a_plain_conversation_is_tried_again_too(app, shop, fake, monkeypatch):
    fails(monkeypatch, 2)
    with apps.clicked():
        answer = asyncio.run(backends.ask_plain(shop, "안녕?", [], app.choice()))
    assert answer.text and len(app.runs()) == 3 and fake[0].waits == [2, 4]


def test_a_kept_session_turn_is_tried_again_in_its_session(app, shop, fake, monkeypatch, tmp_path):
    app.mode("ok")
    ready(app)
    chat = Chat(shop, app.choice())
    chat.ask("금액은?")
    before = len(app.runs())
    app.mode("flaky")
    fails(monkeypatch, before + 2)
    chat.ask("합계는?")
    again = app.runs()[before:]
    assert len(again) == 3 and [flags(c["argv"]) for c in again] == [["--resume"]] * 3, [c["argv"] for c in again]  # no one-shot fallback, no new session
    assert fake[0].waits == [2, 4] and chat.session["state"] == "resume"


def test_opencode_is_tried_again(fake_cli, shop, fake, monkeypatch):
    backends.update_settings({"backend": "opencode", "answer_retries": 20})
    choice = backends.Choice("opencode", None, "saved")
    assert asyncio.run(backends.prove(choice))["ok"]
    fake_cli.mode("flaky")
    monkeypatch.setenv("FAKE_FAILS", "2")
    with apps.clicked():
        answer = asyncio.run(backends.ask_cli(shop, "금액은?", [], choice))
    assert answer.text and fake[0].waits == [2, 4]
    asked = [c for c in fake_cli.runs() if "질문:" in (c.get("prompt") or "")]
    assert len(asked) == 3


def test_the_api_connection_is_judged_by_its_exception():
    import anthropic
    httpx = pytest.importorskip("httpx")

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    def status(code, kind):
        return kind(f"HTTP {code}", response=httpx.Response(code, request=request), body=None)

    assert retry.api_why(anthropic.APITimeoutError(request=request))
    assert retry.api_why(anthropic.APIConnectionError(request=request))
    assert retry.api_why(status(529, anthropic.APIStatusError)) == "HTTP 529"
    assert retry.api_why(status(500, anthropic.InternalServerError))
    for kind, code in ((anthropic.RateLimitError, 429), (anthropic.AuthenticationError, 401),
                       (anthropic.BadRequestError, 400), (anthropic.NotFoundError, 404)):
        assert retry.api_why(status(code, kind)) is None


def test_the_api_loop_retries_and_gives_up_with_the_count(fake):
    import anthropic
    httpx = pytest.importorskip("httpx")

    time, notes = fake
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    calls = []

    async def once():
        calls.append(1)
        if len(calls) <= 2:
            raise anthropic.APITimeoutError(request=request)
        return "ok"

    budget = retry.Budget(20, 0.0, 1800.0)
    assert asyncio.run(retry.attempts(budget, once, retry.api_why, retry.ended)) == "ok"
    assert time.waits == [2, 4] and len(notes) == 2

    async def never():
        raise anthropic.APITimeoutError(request=request)

    budget = retry.Budget(3, 0.0, 1800.0)
    with pytest.raises(RuntimeError, match="3회"):
        asyncio.run(retry.attempts(budget, never, retry.api_why,
                                   lambda exc, text, used, reason: RuntimeError(f"{reason} 총 {used}회 {text}")))


# --- the setting ---------------------------------------------------------------------------------------------

def test_the_setting_is_checked_stored_and_defaults_to_twenty(monkeypatch):
    monkeypatch.setattr(retry, "DEFAULT", 20)
    assert backends.load_settings()[0]["answer_retries"] == 20 and backends.defaults()["answer_retries"] == 20
    backends.update_settings({"answer_retries": 7})
    assert backends.load_settings()[0]["answer_retries"] == 7
    assert asyncio.run(backends.overview())["settings"]["answer_retries"] == 7
    backends.update_settings({"answer_retries": 0})
    assert backends.load_settings()[0]["answer_retries"] == 0
    backends.update_settings({"answer_retries": 50})
    for bad in (51, -1, True, "5", 2.5, None):
        with pytest.raises(ValueError):
            backends.update_settings({"answer_retries": bad})
    assert backends.load_settings()[0]["answer_retries"] == 50  # a refused change leaves it


def test_a_damaged_value_in_the_file_takes_the_default(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(retry, "DEFAULT", 20)
    backends.update_settings({"answer_retries": 5})
    path = backends.settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["answer_retries"] = 99
    path.write_text(json.dumps(data), encoding="utf-8")
    assert backends.load_settings()[0]["answer_retries"] == 20


# --- review of f5a30be ---------------------------------------------------------------------------------------

def test_a_settings_change_of_the_retries_is_this_pcs_own(tmp_path):
    from askdb import web

    source = Path(web.__file__).read_text(encoding="utf-8")
    assert 'if "answer_retries" in data:' in source and "retry.check(data[\"answer_retries\"]) != now.get(\"answer_retries\")" in source


def test_the_screen_and_the_error_never_carry_a_secret(app, shop, fake, monkeypatch):
    secret = "sk-ant-api03-" + "A" * 40
    fails(monkeypatch, 99, f"Request timed out for key {secret} at /Users/someone/x")
    with pytest.raises(backends.BackendError) as caught:
        app.ask(shop)
    assert secret not in str(caught.value) and not any(secret in n["why"] for n in fake[1])


def test_a_write_is_counted_past_the_fifty_listed_calls_and_a_cut_call_is_one(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(ext_registry, "usable_tools", lambda *a, **k: [
        {"server_name": "docs", "tool": "search", "read_only": True}])
    scope = ext_runtime.Scope(tmp_path, "c", "a")
    lines = [{"t": "call", "server": "docs", "tool": "search", "outcome": "ok"}] * 60
    (tmp_path / "events.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    ext_runtime.read_events(scope)
    assert len(scope.calls) == 50 and not scope.wrote
    with open(tmp_path / "events.jsonl", "a", encoding="utf-8") as file:
        file.write(json.dumps({"t": "call", "server": "wiki", "tool": "save", "outcome": "unknown"}) + "\n")
    ext_runtime.read_events(scope)
    assert scope.wrote  # the 61st call is not listed, and it was cut mid-flight: still a write
    token = ext_runtime.RUN.set(scope)
    try:
        assert retry.wrote()
    finally:
        ext_runtime.RUN.reset(token)


def test_one_budget_per_question_and_a_failed_try_takes_back_only_its_own_queries(fake):
    slot = []
    token = retry.SHARED.set(slot)
    try:
        assert retry.Budget.begin({"answer_retries": 5}, None) is retry.Budget.begin({"answer_retries": 9}, None)
    finally:
        retry.SHARED.reset(token)
    shown = ["earlier part"]
    token = retry.UNDO.set((lambda: len(shown), lambda size: shown.__delitem__(slice(size, None))))
    calls = []

    async def once():
        shown.append(f"try {len(calls)}")
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("Request timed out")
        return "ok"

    try:
        assert asyncio.run(retry.attempts(retry.Budget(5, 0.0, 1800.0), once, lambda exc: "Request timed out")) == "ok"
    finally:
        retry.UNDO.reset(token)
    assert shown == ["earlier part", "try 2"]


def test_a_timeout_is_said_as_a_timeout_and_the_headline_is_not_the_limit_one():
    """0.8.10.5 browser check: the last error named a missing tool server and the card said '요청이 많아' (the word
    한도 of the setting's place)."""
    from pathlib import Path
    from askdb import cli_claude
    assert "시간 초과" in cli_claude.explain("API Error: Request timed out.")
    js = (Path(__file__).resolve().parent.parent / "askdb" / "static" / "ask.js").read_text(encoding="utf-8")
    head = js[js.index("function headline(error)"):]
    assert head.index('"자동 재시도"') < head.index('"한도"')
