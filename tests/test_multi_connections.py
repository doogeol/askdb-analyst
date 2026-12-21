"""Several AI connections at once and up to 20 runs at a time (docs/connections-contract.md, the multi-llm contract).

The real paths are used: web.ask -> web_connections.pick -> run_ask -> runq, the settings file, the connection
registry and its state file. Only the model is scripted: `backends.ask_cli` is replaced by a fake that behaves per
connection (answer naming the connection, wait, fail to start, rate limit, block until released). No real program
runs except the fake programs of tests/fakes."""
import asyncio
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from askdb import agent, apps, backends, cli_claude, cli_codex, connections, osdep, runq, web, web_connections
from conftest import FAKE, gone, vanished
from test_web import CHATS, answered, ask, client, new_chat, post, show, synced, until  # noqa: F401  (fixtures)

FAKES = Path(__file__).parent / "fakes"
YES = {box: True for box, _ in apps.BOXES}
TICK = "tests"


# --- the scripted models -------------------------------------------------------------------------------

class Fleet:
    """Stands in for the CLI backends. `script[connection]` (or `script["*"]`) is an async callable
    `(question, choice) -> None`; it may sleep, wait for `release(question)` or raise. Starts and the highest
    number of runs at once are recorded."""

    def __init__(self):
        self.started, self.finished = [], []  # (connection, question)
        self.script, self.released, self.everything = {}, set(), False
        self.now, self.most, self.now_on, self.most_on = 0, 0, {}, {}
        self.lock = threading.Lock()

    def of(self, connection):
        return [q for c, q in self.started if c == connection]

    def release(self, *questions):
        self.released.update(questions)

    async def wait_for(self, question):
        while not (self.everything or question in self.released):
            await asyncio.sleep(0.01)

    async def ask_cli(self, project, question, history, choice, on_query=None, on_phase=None, **more):
        connection = choice.backend
        step = self.script.get(connection) or self.script.get("*")
        self.started.append((connection, question))
        self.now += 1
        self.now_on[connection] = self.now_on.get(connection, 0) + 1
        self.most = max(self.most, self.now)
        self.most_on[connection] = max(self.most_on.get(connection, 0), self.now_on[connection])
        try:
            if step is not None:
                await step(question, choice)
            if on_phase:
                on_phase("model", 1)
            if on_query:
                on_query("SELECT 1")
            self.finished.append((connection, question))
            answer = agent.Answer(text=f"answer from {connection}: {question}", sql="SELECT 1", queries=["SELECT 1"],
                                  backend=connection, model="m")
            history += [{"role": "user", "content": question}, {"role": "assistant", "content": agent.digest(answer)}]
            return answer
        finally:
            self.now -= 1
            self.now_on[connection] -= 1


def fails(message="모델이 시작하지 못했습니다"):
    async def step(question, choice):
        raise backends.BackendError(message)
    return step


def waits(fleet):
    async def step(question, choice):
        await fleet.wait_for(question)
    return step


def sleeps(seconds):
    async def step(question, choice):
        await asyncio.sleep(seconds)
    return step


def install_app(adapter, script, folder, monkeypatch):
    path = folder / "app 도구" / adapter.COMMAND
    path.parent.mkdir(parents=True)
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKES / script}" "$@"\n', encoding="utf-8")
    os.chmod(path, 0o755)
    monkeypatch.setenv(backends.variable_of(adapter), str(path))


@pytest.fixture
def fleet(monkeypatch):
    fleet = Fleet()
    monkeypatch.setattr(backends, "ask_cli", fleet.ask_cli)
    monkeypatch.setattr(runq, "STAGGER", 0)
    monkeypatch.delenv("ASKDB_MAX_ASKS", raising=False)
    connections.forget_state()
    web_connections.forget()
    yield fleet
    fleet.everything = True
    connections.forget_state()
    web_connections.forget()


@pytest.fixture
def world(fleet, fake_cli, tmp_path, monkeypatch):
    """OpenCode (the default), Claude Code and Codex found, agreed to and turned on; Claude API has credentials but
    no consent. Nothing was ever tested ('확인하기' is never pressed)."""
    if os.name == "nt":
        pytest.skip("needs executable scripts")
    install_app(cli_claude, "fake_claude.py", tmp_path / "claude", monkeypatch)
    install_app(cli_codex, "fake_codex.py", tmp_path / "codex", monkeypatch)
    monkeypatch.setattr(osdep, "has_display", lambda: True)
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    for name in ("FAKE_MODE", "FAKE_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    backends.update_settings({"backend": "opencode"})
    for name in ("claude_code", "codex"):
        backends.grant_app_consent(name, "plan", YES)
    backends.update_settings({"connections": {i: {"enabled": True} for i in ("claude_code", "codex")}})
    connections.forget_state()
    web_connections.forget()
    return fleet


def settings():
    return backends.load_settings()[0]


def chat_on(c, connection=None, **data):
    cid = new_chat(c, **data)
    if connection:
        reply = post(c, f"{CHATS}/{cid}", {"connection": connection}, method="PATCH")
        assert reply.status_code == 200, reply.text
    return cid


def asked(c, cid, text="질문"):
    reply = ask(c, cid, text)
    assert reply.status_code == 202, reply.text
    return reply.json()["id"]


def run_item(c, cid):
    return next((r for r in c.get(CHATS).json()["running"] if r["chat"] == cid), None)


def last_entry(c, cid):
    return answered(c, cid)["entries"][-1]


# --- 1. three kinds answer at once, each says which one --------------------------------------------------

def test_three_kinds_answer_at_once_and_each_entry_names_its_connection(synced, world):
    world.script["*"] = waits(world)
    kinds = ["opencode", "claude_code", "codex"]
    cids = {k: chat_on(synced, k) for k in kinds}
    for k, cid in cids.items():
        asked(synced, cid, f"질문 {k}")
    until(lambda: len(world.started) == 3, "three starts")
    assert sorted(c for c, _ in world.started) == sorted(kinds) and world.most == 3
    for k, cid in cids.items():  # running items show connection and label
        item = run_item(synced, cid)
        assert item["connection"] == k and item["connection_label"] == backends.LABELS[k]
        assert item["position"] == 0 and item["started_at"]
    world.everything = True
    for k, cid in cids.items():
        entry = last_entry(synced, cid)
        assert entry["error"] is None and entry["text"] == f"answer from {k}: 질문 {k}"
        assert entry["connection"] == {"id": k, "kind": k, "label": backends.LABELS[k],
                                       "external": k != "opencode"}
        assert "switched_from" not in entry["connection"]
    assert synced.get(CHATS).json()["running"] == []


def test_a_chat_without_a_connection_uses_the_default(synced, world):
    cid = new_chat(synced)
    asked(synced, cid)
    assert last_entry(synced, cid)["connection"]["id"] == "opencode" and world.of("opencode")


def test_one_question_can_name_its_connection(synced, world):
    cid = new_chat(synced)
    reply = post(synced, f"{CHATS}/{cid}/ask", {"question": "이번만", "connection": "codex"})
    assert reply.status_code == 202, reply.text
    assert last_entry(synced, cid)["connection"]["id"] == "codex"
    asked(synced, cid, "다음")  # the chat itself still follows the default
    assert last_entry(synced, cid)["connection"]["id"] == "opencode"


# --- 2. twenty at once, the 21st queues ------------------------------------------------------------------

def many_chats(c, n):
    return [new_chat(c) for _ in range(n)]


def test_twenty_run_at_once_and_the_21st_queues_then_runs(synced, world):
    assert connections.max_runs(settings()) == 20 and "ASKDB_MAX_ASKS" not in os.environ
    world.script["*"] = waits(world)
    cids = many_chats(synced, 22)
    for n, cid in enumerate(cids[:20]):
        asked(synced, cid, f"q{n}")
    until(lambda: len(world.started) == 20, "twenty starts")
    assert world.most == 20
    asked(synced, cids[20], "q20")
    asked(synced, cids[21], "q21")
    first, second = run_item(synced, cids[20]), run_item(synced, cids[21])
    assert first["phase"] == "queued" and second["phase"] == "queued"
    assert (first["position"], second["position"]) == (1, 2) and first["started_at"] is None
    assert len(world.started) == 20
    listing = synced.get(CHATS).json()
    assert listing["max_asks"] == 20
    assert synced.get("/api/connections").json()["runs"] == {"running": 20, "waiting": 2, "max": 20}

    world.release("q0")  # one finishes: the oldest waiting goes, the other moves up
    until(lambda: "q20" in world.of("opencode"), "the 21st starts")
    assert "q21" not in world.of("opencode")
    assert run_item(synced, cids[21])["position"] == 1 and run_item(synced, cids[21])["phase"] == "queued"
    assert world.most == 20
    world.everything = True
    for n, cid in enumerate(cids):
        assert last_entry(synced, cid)["error"] is None
    assert world.most == 20 and len(world.finished) == 22
    assert synced.get("/api/connections").json()["runs"]["running"] == 0


def test_the_global_number_is_changed_live(synced, world):
    world.script["*"] = waits(world)
    assert synced.get("/api/connections").json()["max_runs"] == 20
    reply = post(synced, "/api/connections", {"max_runs": 2}, method="PUT")
    assert reply.status_code == 200 and reply.json()["max_runs"] == 2
    cids = many_chats(synced, 4)
    for n, cid in enumerate(cids):
        asked(synced, cid, f"g{n}")
    until(lambda: len(world.started) == 2, "two starts")
    assert synced.get(CHATS).json()["max_asks"] == 2
    assert [run_item(synced, c)["phase"] for c in cids[2:]] == ["queued", "queued"]
    post(synced, "/api/connections", {"max_runs": 4}, method="PUT")  # more places: the queue looks again
    until(lambda: len(world.started) == 4, "four starts")
    assert world.most == 4


def test_the_environment_number_wins_over_the_setting(synced, world, monkeypatch):
    monkeypatch.setenv("ASKDB_MAX_ASKS", "1")
    got = synced.get("/api/connections").json()
    assert got["max_runs"] == 1 and got["max_runs_env"] is True


# --- 3. cancel -----------------------------------------------------------------------------------------

def test_a_queued_run_is_stopped_without_reaching_the_model_and_a_running_one_too(synced, world):
    post(synced, "/api/connections", {"max_runs": 1}, method="PUT")
    world.script["*"] = waits(world)
    running, queued = new_chat(synced), new_chat(synced)
    asked(synced, running, "läuft")
    until(lambda: world.started, "the first start")
    asked(synced, queued, "wartet")
    assert run_item(synced, queued)["phase"] == "queued"
    assert post(synced, f"{CHATS}/{queued}/cancel").json() == {"cancelled": True}
    entry = last_entry(synced, queued)
    assert (entry["error"], entry["seconds"]) == ("중지했습니다.", 0.0)
    assert [q for _, q in world.started] == ["läuft"]
    assert post(synced, f"{CHATS}/{running}/cancel").json() == {"cancelled": True}
    assert last_entry(synced, running)["error"] == "중지했습니다."
    assert synced.get("/api/connections").json()["runs"] == {"running": 0, "waiting": 0, "max": 1}
    cid = new_chat(synced)  # the place is free again
    world.everything = True
    asked(synced, cid, "danach")
    assert last_entry(synced, cid)["error"] is None
    assert [q for _, q in world.started] == ["läuft", "danach"]


def test_stopping_a_run_does_not_count_against_its_connection(synced, world):
    world.script["*"] = waits(world)
    cid = new_chat(synced)
    asked(synced, cid)
    until(lambda: world.started, "start")
    post(synced, f"{CHATS}/{cid}/cancel")
    last_entry(synced, cid)
    assert connections.state_of("opencode")["usage"]["runs"] == 0
    assert connections.state_of("opencode")["error"] is None


# --- 4. one failing connection leaves the others alone ---------------------------------------------------

def test_one_failing_connection_does_not_touch_the_others(synced, world):
    world.script["codex"] = fails("Codex는 시작하지 못했습니다")
    world.script["*"] = sleeps(0.05)
    world.script["codex"] = fails("Codex는 시작하지 못했습니다")
    cids = {k: chat_on(synced, k) for k in ("opencode", "claude_code", "codex")}
    for k, cid in cids.items():
        asked(synced, cid, f"f {k}")
    entries = {k: last_entry(synced, cid) for k, cid in cids.items()}
    assert entries["codex"]["error"] == "Codex는 시작하지 못했습니다" and entries["codex"]["connection"]["id"] == "codex"
    for k in ("opencode", "claude_code"):
        assert entries[k]["error"] is None and entries[k]["connection"]["id"] == k
    assert world.of("codex") == ["f codex"] and world.of("opencode") == ["f opencode"]
    assert connections.state_of("codex")["error"]["reason"] == "Codex는 시작하지 못했습니다"
    assert connections.state_of("opencode")["error"] is None
    assert connections.state_of("opencode")["usage"]["ok"] == 1


# --- 5. fallback ('자동 전환') ---------------------------------------------------------------------------

def test_without_auto_switch_a_failing_start_stays_an_error_and_nothing_runs_elsewhere(synced, world):
    assert synced.get("/api/connections").json()["auto_switch"] is False
    world.script["claude_code"] = fails("로그인이 풀렸습니다")
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] == "로그인이 풀렸습니다" and entry["connection"]["id"] == "claude_code"
    assert "switched_from" not in entry["connection"]
    assert world.started == [("claude_code", "질문")]  # not one run on any other connection


def test_with_auto_switch_the_next_ready_connection_in_order_answers(synced, world):
    got = post(synced, "/api/connections", {"auto_switch": True, "order": ["claude_code", "codex", "opencode"]},
               method="PUT").json()
    assert got["auto_switch"] is True and got["order"][:3] == ["claude_code", "codex", "opencode"]
    world.script["claude_code"] = fails("로그인이 풀렸습니다")
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] is None and entry["connection"]["id"] == "codex"
    assert entry["connection"]["switched_from"]["id"] == "claude_code"
    assert entry["connection"]["switched_from"]["label"] == "Claude Code"
    assert "로그인이 풀렸습니다" in entry["connection"]["switched_from"]["reason"]
    assert world.started == [("claude_code", "질문"), ("codex", "질문")]
    assert connections.state_of("claude_code")["usage"]["failed"] == 1
    assert connections.state_of("codex")["usage"]["ok"] == 1


def test_auto_switch_skips_a_connection_that_is_off_or_not_ready(synced, world):
    post(synced, "/api/connections", {"auto_switch": True, "order": ["claude_code", "codex", "opencode"]}, method="PUT")
    post(synced, "/api/connections/codex", {"enabled": False}, method="PATCH")
    world.script["claude_code"] = fails()
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["connection"]["id"] == "opencode" and entry["connection"]["switched_from"]["id"] == "claude_code"
    assert "codex" not in {c for c, _ in world.started}


def test_auto_switch_with_every_other_connection_failing_ends_in_one_error(synced, world):
    post(synced, "/api/connections", {"auto_switch": True, "order": ["opencode", "claude_code", "codex"]}, method="PUT")
    world.script["*"] = fails("아무도 시작하지 못합니다")
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] == "아무도 시작하지 못합니다"
    tried = [c for c, _ in world.started]
    assert len(tried) == len(set(tried)) == 3  # each once, never a loop


def test_a_run_that_already_ran_a_query_is_not_moved(synced, world, monkeypatch):
    post(synced, "/api/connections", {"auto_switch": True}, method="PUT")

    async def with_query(project, question, history, choice, on_query=None, on_phase=None, **more):
        world.started.append((choice.backend, question))
        on_query("SELECT 1")
        raise backends.BackendError("모델이 중간에 멈췄습니다")

    cid = chat_on(synced, "claude_code")
    monkeypatch.setattr(backends, "ask_cli", with_query)
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] == "모델이 중간에 멈췄습니다" and entry["connection"]["id"] == "claude_code"
    assert world.started == [("claude_code", "질문")]


def test_a_rate_limit_backs_off_only_that_connection_and_the_others_keep_running(synced, world):
    post(synced, "/api/connections", {"auto_switch": True, "order": ["claude_code", "codex", "opencode"]}, method="PUT")
    world.script["claude_code"] = fails("429 Too Many Requests")
    cid = chat_on(synced, "claude_code")
    asked(synced, cid, "한도")
    entry = last_entry(synced, cid)
    assert entry["connection"]["id"] == "codex" and entry["error"] is None
    until_ = connections.backoff_until("claude_code")
    assert until_ and until_ > time.time() + 20
    assert connections.backoff_until("codex") is None and connections.backoff_until("opencode") is None
    card = next(c for c in synced.get("/api/connections").json()["connections"] if c["connection"] == "claude_code")
    assert card["backoff_until"]
    # the others keep going while claude_code waits; auto-switch no longer picks the backed-off one
    other = chat_on(synced, "opencode")
    asked(synced, other, "weiter")
    assert last_entry(synced, other)["connection"]["id"] == "opencode"
    world.script["codex"] = fails("codex kaputt")
    third = chat_on(synced, "codex")
    asked(synced, third, "drei")
    entry = last_entry(synced, third)
    assert entry["connection"]["id"] == "opencode"  # claude_code is backed off, so the next is opencode
    assert "claude_code" not in [c for c, q in world.started if q == "drei"]


def test_a_run_queued_on_a_backed_off_connection_waits_while_others_run(synced, world):
    world.script["*"] = sleeps(0.01)
    connections.back_off("claude_code", time.time())  # 30 s
    waiting, free = chat_on(synced, "claude_code"), chat_on(synced, "opencode")
    asked(synced, waiting, "wartet auf limit")
    asked(synced, free, "frei")
    assert last_entry(synced, free)["error"] is None
    item = run_item(synced, waiting)
    assert item and item["phase"] == "queued" and item["backoff_until"] and item["position"] >= 1
    assert world.of("claude_code") == []
    connections.forget_state()  # the back-off ends ...
    web_connections.forget()
    post(synced, "/api/connections", {"max_runs": 20}, method="PUT")  # ... and a poke makes the queue look again
    assert last_entry(synced, waiting)["connection"]["id"] == "claude_code"


# --- 6. consent --------------------------------------------------------------------------------------------

def test_a_chat_pinned_to_claude_api_without_consent_is_refused_and_nothing_is_sent(synced, world):
    assert not settings()["claude_api"].get("consent")
    cid = chat_on(synced, "claude_api")
    off = ask(synced, cid)  # turned off: refused as well, and not replaced
    assert (off.status_code, off.json()["code"], off.json()["refusal"]["state"]) == (409, "connection_unavailable", "off")
    post(synced, "/api/connections/claude_api", {"enabled": True}, method="PATCH")
    reply = ask(synced, cid)
    assert reply.status_code == 409 and reply.json()["code"] == "connection_unavailable", reply.text
    refusal = reply.json()["refusal"]
    assert refusal["connection"] == "claude_api" and refusal["state"] == "consent"
    assert reply.json()["error"] == connections.NO_CLAUDE_CONSENT and refusal["reason"] == connections.NO_CLAUDE_CONSENT
    assert {o["connection"] for o in refusal["others"]} >= {"opencode"} and "claude_api" not in {
        o["connection"] for o in refusal["others"]}
    assert world.started == [] and show(synced, cid)["running"] is None and show(synced, cid)["entries"] == []


def test_a_question_naming_claude_api_without_consent_is_refused_too(synced, world):
    cid = new_chat(synced)
    reply = post(synced, f"{CHATS}/{cid}/ask", {"question": "?", "connection": "claude_api"})
    assert (reply.status_code, reply.json()["code"]) == (409, "connection_unavailable")
    assert world.started == []


def test_auto_switch_never_picks_a_connection_without_consent(synced, world):
    post(synced, "/api/connections", {"auto_switch": True, "order": ["claude_api", "claude_code", "opencode"]},
         method="PUT")
    post(synced, "/api/connections/claude_api", {"enabled": True}, method="PATCH")
    assert connections.status(settings(), "claude_api")["state"] == "consent"
    world.script["claude_code"] = fails()
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["connection"]["id"] == "opencode" and "claude_api" not in {c for c, _ in world.started}


def test_an_app_without_consent_is_refused_and_not_replaced_by_auto_switch(synced, world):
    backends.update_settings({"codex": {"model": None}})
    s = settings()
    s["codex"]["consent"] = None
    backends.save_settings(backends.validate(s))
    web_connections.forget()
    assert connections.status(settings(), "codex")["state"] == "consent"
    cid = chat_on(synced)
    reply = post(synced, f"{CHATS}/{cid}/ask", {"question": "?", "connection": "codex"})
    assert (reply.status_code, reply.json()["code"]) == (409, "connection_unavailable")
    post(synced, "/api/connections", {"auto_switch": True}, method="PUT")
    assert connections.fallbacks(settings(), None, "chat", ["opencode"]) == ["claude_code"]  # codex is not in it
    assert world.started == []


# --- 7. per-purpose selection --------------------------------------------------------------------------------

@pytest.mark.parametrize("purpose", ["wiki", "image", "summary"])
def test_current_for_follows_the_purpose_and_otherwise_is_exactly_current(world, purpose):
    before = connections.current_for(purpose)
    assert before[1] == backends.current()[1] and before[0] == backends.current()[0]
    assert before[2]["ready"] and before[1].backend == "opencode"
    pick = {"connection": "codex", "model": None, "effort": None}
    backends.update_settings({"features": connections.set_purposes({purpose: pick})})
    settings_, choice, state = connections.current_for(purpose)
    assert choice.backend == "codex" and state["ready"]
    for other in ("wiki", "image", "summary"):
        if other != purpose:
            assert connections.current_for(other)[1].backend == "opencode"
    backends.update_settings({"features": connections.set_purposes({purpose: None})})
    assert connections.current_for(purpose)[1] == backends.current()[1]


def test_purposes_over_the_api_and_a_purpose_naming_the_default_means_current(synced, world):
    got = post(synced, "/api/connections", {"purposes": {"wiki": {"connection": "claude_code", "model": None,
                                                                   "effort": None}}}, method="PUT")
    assert got.status_code == 200, got.text
    assert got.json()["purposes"]["wiki"]["connection"] == "claude_code" and got.json()["purposes"]["image"] is None
    assert connections.current_for("wiki")[1].backend == "claude_code"
    assert connections.current_for("summary")[1] == backends.current()[1]
    post(synced, "/api/connections", {"purposes": {"wiki": {"connection": "opencode", "model": None, "effort": None}}},
         method="PUT")
    assert connections.current_for("wiki")[1] == backends.current()[1]
    bad = post(synced, "/api/connections", {"purposes": {"nonsense": None}}, method="PUT")
    assert bad.status_code == 400


def test_the_chat_purpose_picks_the_connection_of_a_chat_that_names_none(synced, world):
    post(synced, "/api/connections", {"purposes": {"chat": {"connection": "codex", "model": None, "effort": None}}},
         method="PUT")
    cid = new_chat(synced)
    asked(synced, cid)
    assert last_entry(synced, cid)["connection"]["id"] == "codex"


def test_a_purpose_on_a_connection_that_cannot_be_used_is_not_replaced(world):
    backends.update_settings({"connections": {"claude_api": {"enabled": True}}})
    backends.update_settings({"features": connections.set_purposes({"image": {"connection": "claude_api", "model": None,
                                                                                "effort": None}})})
    _, choice, state = connections.current_for("image")
    assert choice.backend == "claude_api" and state["ready"] is False and state["reason"] == connections.NO_CLAUDE_CONSENT


# --- 8. usable without a test; what a real use leaves --------------------------------------------------------

def test_a_found_and_agreed_connection_is_ready_with_no_proof_at_all(world):
    s = settings()
    assert s["proofs"] == [] and s["proof_skip"] is True
    for id in ("opencode", "claude_code", "codex"):
        st = connections.status(s, id)
        assert st["state"] == "ready" and st["ready"] and st["chip"] == "사용 가능", (id, st)
    card = connections.card(s, "claude_code")
    assert card["level"] == "ok" and card["level_chip"] == "사용 가능" and card["checked"] is False
    assert settings()["proofs"] == []  # reading the cards never ran a test


def test_a_passing_real_use_marks_the_connection_checked_and_it_survives_a_restart(synced, world):
    cid = chat_on(synced, "claude_code")
    asked(synced, cid)
    last_entry(synced, cid)
    card = connections.card(settings(), "claude_code")
    assert card["checked"] is True and card["checked_at"] and card["usage"]["runs"] == 1 and card["usage"]["ok"] == 1
    path = connections.state_path()
    assert path.name == "connections-state.json" and path.is_file()
    connections.forget_state()  # a restart: only the file remains
    again = connections.card(settings(), "claude_code")
    assert again["checked"] is True and again["checked_at"] == card["checked_at"] and again["usage"]["ok"] == 1
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert set(on_disk["claude_code"]) == {"checked_at", "last_ok_at", "error", "usage"}
    assert "질문" not in path.read_text(encoding="utf-8")  # nothing of the question or the answer is kept
    assert connections.card(settings(), "codex")["checked"] is False


def test_a_failing_real_use_sets_error_with_reason_and_fix_and_the_next_pass_clears_it(synced, world):
    world.script["codex"] = fails("로그인이 풀렸습니다")
    cid = chat_on(synced, "codex")
    asked(synced, cid, "하나")
    last_entry(synced, cid)
    card = connections.card(settings(), "codex")
    assert card["level"] == "error" and card["level_chip"] == "오류" and card["state"] == "ready"
    assert card["reason"] == "로그인이 풀렸습니다" and card["fix"] and "로그인" in card["fix"]
    connections.forget_state()
    assert connections.card(settings(), "codex")["level"] == "error"  # kept across a restart
    got = next(c for c in synced.get("/api/connections").json()["connections"] if c["connection"] == "codex")
    assert got["level"] == "error" and got["reason"] == "로그인이 풀렸습니다" and got["fix"]
    world.script.pop("codex")
    asked(synced, cid, "zwei")
    assert last_entry(synced, cid)["error"] is None
    card = connections.card(settings(), "codex")
    assert card["level"] == "ok" and card["checked"] and card["reason"] is None and card["fix"] is None
    assert card["usage"]["ok"] == 1 and card["usage"]["failed"] == 1


def test_a_rate_limit_error_gets_the_rate_limit_fix(synced, world):
    world.script["opencode"] = fails("HTTP 429 rate limit exceeded")
    cid = new_chat(synced)
    asked(synced, cid)
    last_entry(synced, cid)
    card = connections.card(settings(), "opencode")
    assert card["level"] == "error" and "사용 한도" in card["fix"] and card["backoff_until"]


# --- 9. settings over the API --------------------------------------------------------------------------------

def cards(c):
    return {x["connection"]: x for x in c.get("/api/connections").json()["connections"]}


def test_the_shape_of_get_connections(synced, world):
    got = synced.get("/api/connections").json()
    assert set(got) == {"connections", "default", "max_runs", "max_runs_most", "max_runs_env", "auto_switch", "order",
                        "purposes", "purpose_labels", "runs", "model_order", "switch_reasons"}
    assert got["model_order"] is None and "timeout" in got["switch_reasons"]
    assert got["default"] == "opencode" and got["max_runs"] == 20 == got["max_runs_most"]
    assert got["max_runs_env"] is False and got["auto_switch"] is False
    assert set(got["purposes"]) == {"chat", "wiki", "image", "summary", "judge"} and all(
        v is None for v in got["purposes"].values())
    assert got["purpose_labels"] == {"chat": "대화", "wiki": "위키", "image": "그림 읽기", "summary": "요약", "judge": "판정"}
    assert got["runs"] == {"running": 0, "waiting": 0, "max": 20}
    assert [c["connection"] for c in got["connections"]][0] == "opencode"  # the default first
    assert {c["connection"] for c in got["connections"]} == {"opencode", "claude_code", "codex", "direct", "claude_api"}
    keys = {"connection", "kind", "label", "name", "model", "model_label", "effort", "destination", "external", "enabled",
            "default", "app", "state", "chip", "level", "level_chip", "reason", "fix", "checked", "checked_at",
            "checking", "limit", "limit_effective", "running", "waiting", "backoff_until", "usage", "order"}
    for card in got["connections"]:
        assert keys <= set(card), keys - set(card)
        assert set(card["usage"]) == {"runs", "ok", "failed", "tokens_in", "tokens_out", "seconds"}
    c = cards(synced)
    assert (c["opencode"]["level"], c["claude_code"]["level"], c["claude_api"]["level"]) == ("ok", "ok", "off")
    assert c["claude_code"]["limit"] == 1 and c["claude_code"]["limit_effective"] == 1 and c["claude_code"]["app"]
    assert c["opencode"]["limit_effective"] == 20 and c["opencode"]["limit"] is None
    assert c["direct"]["level"] == "off" and c["direct"]["level_chip"] == "꺼짐"


def test_patch_one_connection_persists_and_validates(synced, world):
    reply = post(synced, "/api/connections/codex", {"name": "회사 코덱스", "limit": 3, "enabled": True}, method="PATCH")
    assert reply.status_code == 200, reply.text
    card = reply.json()["connection"]
    assert (card["name"], card["limit"], card["limit_effective"], card["enabled"]) == ("회사 코덱스", 3, 3, True)
    again = settings()["connections"]["codex"]
    assert again == {"enabled": True, "name": "회사 코덱스", "limit": 3}
    web_connections.forget()
    assert connections.display_name(settings(), "codex") == "회사 코덱스"
    post(synced, "/api/connections/codex", {"limit": None}, method="PATCH")
    assert settings()["connections"]["codex"]["limit"] is None and cards(synced)["codex"]["limit_effective"] == 20
    for bad in ({"limit": 0}, {"limit": 21}, {"limit": "x"}, {"enabled": "yes"}, {"name": 5}, {"colour": 1}):
        r = post(synced, "/api/connections/codex", bad, method="PATCH")
        assert r.status_code == 400 and r.json()["error"], (bad, r.text)
    assert post(synced, "/api/connections/nobody", {"enabled": True}, method="PATCH").status_code == 404


def test_the_default_can_be_changed_but_never_turned_off(synced, world):
    off = post(synced, "/api/connections/opencode", {"enabled": False}, method="PATCH")
    assert off.status_code == 400
    assert settings()["backend"] == "opencode" and cards(synced)["opencode"]["enabled"]
    made = post(synced, "/api/connections/claude_code", {"default": True}, method="PATCH")
    assert made.status_code == 200 and made.json()["connection"]["default"] is True
    assert settings()["backend"] == "claude_code" and synced.get("/api/connections").json()["default"] == "claude_code"
    assert cards(synced)["opencode"]["default"] is False
    assert post(synced, "/api/connections/opencode", {"enabled": False}, method="PATCH").status_code == 200
    assert post(synced, "/api/connections/claude_code", {"enabled": False}, method="PATCH").status_code == 400
    assert post(synced, "/api/connections/claude_code", {"default": False}, method="PATCH").status_code in (200, 400)
    assert settings()["backend"] == "claude_code"


def test_put_all_persists_and_validates(synced, world):
    reply = post(synced, "/api/connections", {"max_runs": 7, "auto_switch": True, "order": ["codex", "opencode"],
                                              "purposes": {"summary": {"connection": "codex", "model": None,
                                                                       "effort": None}}}, method="PUT")
    assert reply.status_code == 200, reply.text
    got = reply.json()
    assert (got["max_runs"], got["auto_switch"], got["order"][:2]) == (7, True, ["codex", "opencode"])
    assert got["purposes"]["summary"]["connection"] == "codex" and got["runs"]["max"] == 7
    saved = settings()
    assert saved["runs"]["max"] == 7 and saved["runs"]["auto_switch"] is True and saved["runs"]["order"][:2] == [
        "codex", "opencode"]
    web_connections.forget()
    backends.forget()
    again = synced.get("/api/connections").json()  # reloaded from the file
    assert (again["max_runs"], again["auto_switch"], again["order"][:2]) == (7, True, ["codex", "opencode"])
    assert again["purposes"]["summary"]["connection"] == "codex"
    for bad in ({"max_runs": 0}, {"max_runs": 21}, {"max_runs": "many"}, {"max_runs": True}, {"auto_switch": "yes"},
                {"order": "codex"}, {"order": ["nobody"]}, {"purposes": {"wiki": {"connection": "nobody"}}},
                {"purposes": 5}, {"unknown": 1}):
        r = post(synced, "/api/connections", bad, method="PUT")
        assert r.status_code == 400 and r.json()["error"], (bad, r.text)
    assert settings()["runs"]["max"] == 7  # a refused change leaves everything as it was


def test_apps_follow_one_at_a_time_unless_the_person_raises_it(synced, world):
    world.script["*"] = waits(world)
    a, b = chat_on(synced, "claude_code"), chat_on(synced, "claude_code")
    asked(synced, a, "eins")
    asked(synced, b, "zwei")
    until(lambda: world.started, "first")
    assert world.of("claude_code") == ["eins"] and run_item(synced, b)["phase"] == "queued"
    assert synced.get("/api/connections").json()["connections"] and cards(synced)["claude_code"]["waiting"] == 1
    post(synced, "/api/connections/claude_code", {"limit": 2}, method="PATCH")  # raised: the queue looks again
    until(lambda: len(world.of("claude_code")) == 2, "second")
    assert world.most_on["claude_code"] == 2


# --- 10. stress through the web layer ---------------------------------------------------------------------------

def test_sixty_questions_over_three_connections_with_failures_and_stops(synced, world):
    rng = random.Random(7)
    post(synced, "/api/connections", {"max_runs": 8}, method="PUT")
    post(synced, "/api/connections/claude_code", {"limit": 3}, method="PATCH")
    post(synced, "/api/connections/codex", {"limit": 2}, method="PATCH")
    ids = ["opencode", "claude_code", "codex"]

    async def mixed(question, choice):
        await asyncio.sleep(rng.random() * 0.06)
        if "boom" in question:
            raise backends.BackendError("zufällig kaputt")

    world.script["*"] = mixed
    cids = [chat_on(synced, ids[n % 3]) for n in range(60)]
    plan = {}
    for n, cid in enumerate(cids):
        text = f"s{n}" + (" boom" if rng.random() < 0.2 else "")
        plan[cid] = (n, text, rng.random() < 0.2)
        asked(synced, cid, text)
    for cid, (n, text, stop) in plan.items():
        if stop:
            post(synced, f"{CHATS}/{cid}/cancel")
    entries = {cid: last_entry(synced, cid) for cid in cids}
    assert synced.get(CHATS).json()["running"] == []
    runs = synced.get("/api/connections").json()["runs"]
    assert runs["running"] == 0 and runs["waiting"] == 0
    for cid, (n, text, stop) in plan.items():
        entry = entries[cid]
        assert entry["question"] == text
        assert entry["connection"]["id"] == ids[n % 3]
        if entry["error"] is None:
            assert entry["text"] == f"answer from {ids[n % 3]}: {text}"
        else:
            assert entry["error"] in ("zufällig kaputt", "중지했습니다."), entry["error"]
    started = [q for _, q in world.started]
    assert len(started) == len(set(started))  # nothing ran twice
    done_ok = {q for _, q in world.finished}
    answers = {e["question"] for e in entries.values() if e["error"] is None}
    assert answers == done_ok  # every answer came from exactly one finished run, none lost
    assert world.most <= 8 and world.most_on.get("claude_code", 0) <= 3 and world.most_on.get("codex", 0) <= 2
    assert all(len(show(synced, cid)["entries"]) == 1 for cid in cids)  # one entry per question


def test_real_fake_programs_run_together_and_leave_nothing_behind(synced, world, fake_cli, monkeypatch, tmp_path):
    """The real OpenCode path (a fake program) for several chats at once: no temp folder and no process is left."""
    monkeypatch.setattr(backends, "ask_cli", _real_ask_cli)
    monkeypatch.setenv("FAKE_GRAND", "1")
    monkeypatch.setenv("FAKE_DELAY", "0.3")
    monkeypatch.setattr(runq, "STAGGER", 0.1)
    # 대화 세션 유지 off: a kept server (on by default, and a grandchild of it) stays up between questions by design;
    # this test is about a run that ends with its question (test_keepsession_run.py has the kept ones)
    use = post(synced, "/api/settings", {"backend": "opencode", "opencode": {"model": None}, "keep_session": {"on": False}},
               method="PUT")
    assert use.status_code == 200, use.text
    temp = tmp_path / "own-temp"  # a folder of this test only: other runs on this machine make askdb-run-* too
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    before = set()
    cids = [new_chat(synced) for _ in range(4)]
    began = time.monotonic()
    for n, cid in enumerate(cids):
        asked(synced, cid, f"echt {n}")
    for cid in cids:
        entry = last_entry(synced, cid)
        assert entry["error"] is None, entry
        assert entry["connection"]["id"] == "opencode"
    assert time.monotonic() - began < 30  # four at once: one after another on a slow runner would take minutes
    assert len(fake_cli.runs()) == 4
    assert {p.name for p in temp.glob("askdb-run-*")} - before == set()
    grand = fake_cli.grandchildren()
    assert grand, "the fake did not start any grandchild: the check below would prove nothing"
    pids = [p for g in grand for p in (g if isinstance(g, list) else [g])]
    for pid in pids:
        assert gone(pid) or vanished(pid)


_real_ask_cli = backends.ask_cli


@pytest.mark.parametrize("reason", ["model_not_found", "Request timed out", "권한이 없습니다", "빈 응답"])
def test_model_order_switches_within_a_connection_and_remembers_a_cooldown(synced, world, reason):
    steps = [{"connection": "opencode"}, {"connection": "opencode", "model": "corp/model-b"}]
    reply = post(synced, "/api/connections", {"auto_switch": True, "model_order": steps}, method="PUT")
    assert reply.status_code == 200, reply.text
    called = []

    async def failure(question, choice):
        called.append(choice.model)
        if choice.model != "corp/model-b":
            raise backends.BackendError(reason)
    world.script["opencode"] = failure
    cid = chat_on(synced)
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] is None and called == [None, "corp/model-b"]
    assert entry["connection"]["switched_from"]["steps"][0]["reason"] == reason
    assert entry["connection"]["requested_model"] == "corp/model-b"
    assert synced.get("/api/connections").json()["model_order"][0]["remaining"] > 0
    asked(synced, cid, "다음 질문")
    assert last_entry(synced, cid)["error"] is None
    assert called == [None, "corp/model-b", "corp/model-b"]


@pytest.mark.parametrize("reason", ["로그인이 풀렸습니다", "429 rate limit"])
def test_account_failure_skips_other_models_of_same_connection(synced, world, reason):
    steps = [{"connection": "opencode"}, {"connection": "opencode", "model": "corp/model-b"},
             {"connection": "codex", "enabled": False}, {"connection": "claude_code", "model": "sonnet"}]
    reply = post(synced, "/api/connections", {"auto_switch": True, "model_order": steps}, method="PUT")
    assert reply.status_code == 200, reply.text
    world.script["opencode"] = fails(reason)
    cid = chat_on(synced)
    asked(synced, cid)
    entry = last_entry(synced, cid)
    assert entry["error"] is None and [i[0] for i in world.started] == ["opencode", "claude_code"]
    assert entry["connection"]["requested_model"] == "sonnet"


def test_model_order_honors_reasons_and_does_not_broaden_a_broken_list(synced, world):
    steps = [{"connection": "opencode", "when": ["missing"]}, {"connection": "opencode", "model": "corp/model-b"}]
    reply = post(synced, "/api/connections", {"auto_switch": True, "model_order": steps}, method="PUT")
    assert reply.status_code == 200
    world.script["opencode"] = fails("권한이 없습니다")
    cid = chat_on(synced)
    asked(synced, cid)
    assert last_entry(synced, cid)["error"]
    assert len(world.started) == 1
    for invalid in (steps + steps, [{"connection": "unknown"}], [{"connection": "opencode", "model": "--bad command"}],
                    [{"connection": "opencode", "enabled": 1}]):
        assert post(synced, "/api/connections", {"model_order": invalid}, method="PUT").status_code == 400


def test_model_fallback_is_opt_in_for_unattended_runs_and_cooldown_expires(world, monkeypatch):
    from askdb import model_switch

    settings_ = settings()
    settings_["runs"] = connections.check_runs({"auto_switch": True, "model_order": [
        {"connection": "opencode", "model": "corp/a"},
        {"connection": "opencode", "model": "corp/b"},
        {"connection": "opencode", "model": "corp/c", "unattended": True}]})
    first = connections.choice_for(settings_, "opencode", "corp/a")
    chosen = model_switch.choose(settings_, None, [first], "model_not_found", unattended=True)
    assert chosen.model == "corp/c" and model_switch.remaining(first) > 0
    monkeypatch.setattr(model_switch, "time", type("Clock", (), {"monotonic": lambda: time.monotonic() + 700}))
    assert model_switch.remaining(first) == 0


def test_model_fallback_respects_connection_allow_list(synced, world, monkeypatch):
    monkeypatch.setenv("ASKDB_CONNECTIONS", "opencode")
    reply = post(synced, "/api/connections", {"model_order": [{"connection": "claude_code", "model": "sonnet"}]},
                 method="PUT")
    assert reply.status_code == 400
