"""0.8.10: one time limit per wait (설정 › 답변 › 시간 제한, none by default for a response) and the expected time
of each run in the status bar, re-estimated from what the run does."""
import asyncio
import json

import pytest

from askdb import agent, backends, cli_codex, db, direct, ext_runtime, imgjob, mcp_server, progress, research, waits, webrender
from test_backends import ask, prove, shop  # noqa: F401


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch, tmp_path):
    fake = Clock()
    monkeypatch.setattr(progress, "clock", fake)
    monkeypatch.setattr(progress, "_path_override", tmp_path / "history.json")
    progress.clear()
    yield fake
    progress.clear()


def limits(monkeypatch, **given):
    """Values in force without the settings' range check (tiny ones for a test)."""
    monkeypatch.setattr(waits, "OVERRIDE", given)


# --- the settings -------------------------------------------------------------------------------

def test_defaults_none_for_responses_and_the_two_kept_guards():
    assert waits.DEFAULTS["tool_call"] == 30 and waits.DEFAULTS["web_page"] == 40
    assert all(v is None for k, v in waits.DEFAULTS.items() if k not in ("tool_call", "web_page"))
    assert backends.defaults()["time_limits"] == waits.DEFAULTS and backends.time_limit() is None
    shown = waits.view()
    assert [i["id"] for i in shown["items"]] == [i["id"] for i in waits.ITEMS]
    assert {f["id"] for f in shown["fixed"]} == {"opencode_own", "connection_test"}
    assert {row["id"] for row in shown["linked"]} == {"sub_worker", "encyclopedia"}  # the sub-workers' own settings
    assert all(f["why"] for f in shown["fixed"])


def test_validation_is_strict_and_names_the_item():
    for bad in ({"answer": 0}, {"answer": 59}, {"answer": "60"}, {"answer": True}, {"answer": 1.5},
                {"silence": waits.MOST + 1}, {"nope": 10}):
        with pytest.raises(ValueError):
            backends.update_settings({"time_limits": bad})
    with pytest.raises(ValueError, match="응답 사이 침묵"):
        waits.check_one("silence", 1)
    with pytest.raises(ValueError):
        backends.update_settings({"time_limits": "everything"})
    backends.update_settings({"time_limits": {"answer": 600, "picture": 120}})
    saved = backends.load_settings()[0]
    assert saved["time_limits"]["answer"] == 600 and saved["time_limits"]["picture"] == 120
    assert saved["answer_limit"] == 10 and backends.time_limit() == 600
    backends.update_settings({"time_limits": "none"})
    assert set(backends.load_settings()[0]["time_limits"].values()) == {None}
    backends.update_settings({"time_limits": "defaults"})
    assert backends.load_settings()[0]["time_limits"] == waits.DEFAULTS


def test_the_old_single_value_becomes_the_whole_answer_item():
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**backends.defaults(), "time_limits": None, "answer_limit": 30}), encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("time_limits")
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = backends.load_settings()[0]
    assert loaded["time_limits"]["answer"] == 1800 and loaded["answer_limit"] == 30
    assert waits.load(None, 30)["answer"] == 1800 and waits.load({"answer": None}, 30)["answer"] is None
    backends.update_settings({"answer_limit": 5})  # the old key still works and lands on the item
    assert backends.load_settings()[0]["time_limits"]["answer"] == 300


def test_a_reached_limit_names_the_item_and_where_to_change_it():
    words = waits.message("picture", 90)
    assert "'그림 한 장 읽기'" in words and "1분 30초" in words and waits.WHERE in words and "제한 없음" in words


# --- every item is wired where its wait happens ---------------------------------------------------

def test_tool_server_items_travel_in_its_command(monkeypatch):
    limits(monkeypatch, tool_call=7, ext_call=None, ext_start=12, web_page=None)
    assert waits.mcp_args()[0] == "--limits"
    assert waits.mcp_args() == ["--limits", "tool_call=7,ext_start=12,ext_call=0,web_page=0"]
    limits(monkeypatch)
    assert waits.mcp_args() == []  # the defaults travel without a word
    monkeypatch.setattr(waits, "OVERRIDE", None)
    waits.use_args("tool_call=9,ext_call=0,ext_start=x,silence=5")
    assert waits.OVERRIDE == {"tool_call": 9, "ext_call": None}
    assert mcp_server.sql_seconds() == 9


def test_tool_call_limit_is_the_query_guard(monkeypatch, shop):
    seen = {}
    real = db.run_query

    def spy(*args, **kwargs):
        seen.update(timeout=kwargs.get("timeout"), late=kwargs.get("late"))
        return real(*args, **kwargs)

    monkeypatch.setattr(mcp_server, "run_query", spy)
    for value, expected in ((5, 5.0), (None, None)):
        limits(monkeypatch, tool_call=value)
        server = mcp_server.build_server(shop, None)
        asyncio.run(server.call_tool("run_sql", {"sql": "SELECT 1"}))
        assert seen["timeout"] == expected
        assert (seen["late"] is None) == (value is None)
    assert db.run_query(shop.warehouse, "SELECT 1", timeout=None)["rows"] == [[1]]


def test_answer_first_reply_model_reply_and_silence_in_a_cli_run(fake_cli, shop, monkeypatch):
    assert prove()["ok"]
    monkeypatch.setenv("FAKE_DELAY", "3")  # the program says nothing for three seconds, then answers
    for item in ("silence", "first_reply", "model_reply"):
        limits(monkeypatch, **{item: 0.5})
        with pytest.raises(backends.BackendError, match=waits.BY_ID[item]["label"]):
            ask(shop)
    limits(monkeypatch)
    assert ask(shop).text  # no limit: a silent program that answers late is waited for


def test_whole_answer_item_in_a_cli_run(fake_cli, shop, monkeypatch):
    assert prove()["ok"]
    monkeypatch.setenv("FAKE_DELAY", "3")
    limits(monkeypatch, answer=1)
    with pytest.raises(backends.BackendError, match="전체 답변"):
        ask(shop)


def test_a_dead_program_fails_at_once_without_a_limit(fake_cli, shop, monkeypatch):
    assert prove()["ok"]
    fake_cli.mode("noisy")  # the run ends at once with an error
    limits(monkeypatch)

    async def go():
        began = asyncio.get_running_loop().time()
        with pytest.raises(backends.BackendError):
            await backends.ask_cli(shop, "금액은?", [], backends.Choice("opencode", None, "saved"))
        return asyncio.get_running_loop().time() - began

    assert asyncio.run(go()) < 20


class Stream:
    """A Messages stream whose events come `gaps` seconds apart."""

    def __init__(self, gaps):
        self.gaps = list(gaps)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.gaps:
            raise StopAsyncIteration
        await asyncio.sleep(self.gaps.pop(0))
        return object()

    async def get_final_message(self):
        return "final"


@pytest.mark.parametrize("item, gaps", [("first_reply", [0.5]), ("silence", [0, 0.5]), ("model_reply", [0.2, 0.2, 0.2])])
def test_api_reply_limits(monkeypatch, item, gaps):
    limits(monkeypatch, **{item: 0.3})
    with pytest.raises(waits.Reached, match=waits.BY_ID[item]["label"]):
        asyncio.run(agent.watched(Stream(gaps)))
    limits(monkeypatch)
    assert asyncio.run(agent.watched(Stream(gaps))) == "final"


def test_tool_server_start_codex_and_direct_items(monkeypatch):
    limits(monkeypatch)
    argv = cli_codex.plan(__import__("pathlib").Path("."), ["py"], None, None, ())[0]
    config = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--config")
    assert config["mcp_servers.askdb.tool_timeout_sec"] == str(waits.CODEX_MOST)
    assert config["mcp_servers.askdb.startup_timeout_sec"] == str(waits.CODEX_MOST)
    assert backends.mcp_wait() is None
    limits(monkeypatch, codex_tool=900, tool_server_start=45, direct_first=20, direct_chunk=90)
    argv = cli_codex.plan(__import__("pathlib").Path("."), ["py"], None, None, ())[0]
    config = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--config")
    assert config["mcp_servers.askdb.tool_timeout_sec"] == "900" and config["mcp_servers.askdb.startup_timeout_sec"] == "45"
    assert backends.mcp_wait() == 45
    section = {**direct.defaults(), "base_url": "https://llm.example/v1", "models": ["m"]}
    monkeypatch.setattr(direct, "stored_key", lambda s: None)
    settings = direct.run_config(section).provider["settings"]
    assert settings["headerTimeout"] == 20000 and settings["chunkTimeout"] == 90000
    limits(monkeypatch)
    settings = direct.run_config(section).provider["settings"]
    assert settings["headerTimeout"] is False and settings["chunkTimeout"] is False


def test_ext_picture_web_page_items(monkeypatch):
    from askdb import ext_mcp

    limits(monkeypatch, ext_start=8, picture=70, web_page=12)
    assert ext_mcp.setup_timeout() == 8 and imgjob.picture_seconds() == 70 and webrender.page_time() == 12
    assert "그림 한 장 읽기" in imgjob.classify(asyncio.TimeoutError())[1]
    limits(monkeypatch, web_page=None)
    assert ext_mcp.setup_timeout() is None and imgjob.picture_seconds() is None
    assert webrender.page_time() == waits.MOST  # 제한 없음: a week
    limits(monkeypatch, web_page=40)
    assert webrender.page_time() == webrender.PAGE_TIME
    assert ext_runtime.CALL_TIMEOUT is None  # the call's own limit comes from 'ext_call'


def test_guard_used_by_research_and_wiki(monkeypatch):
    limits(monkeypatch, research_sub=0.1)
    with pytest.raises(waits.Reached, match="딥리서치 하위 질문"):
        asyncio.run(waits.guard("research_sub", asyncio.sleep(5)))
    limits(monkeypatch)
    assert asyncio.run(waits.guard("wiki_gen", asyncio.sleep(0, "ok"))) == "ok"
    import inspect

    from askdb import web_wiki_ai

    assert 'waits.guard("research_sub"' in inspect.getsource(research.Engine._sub)
    assert 'waits.guard("wiki_gen"' in inspect.getsource(web_wiki_ai)


def test_every_item_has_a_place_that_reads_it():
    import pathlib

    code = "\n".join(p.read_text(encoding="utf-8") for p in pathlib.Path(waits.__file__).parent.glob("*.py")
                     if p.name != "waits.py")
    for item in waits.ITEMS:
        assert f'"{item["id"]}"' in code, f"{item['id']} is read nowhere"


# --- the expected time --------------------------------------------------------------------------

def test_cold_start_is_a_range_marked_as_such(clock):
    est = progress.estimate("chat", progress.key_of("chat", "opencode", "m", "normal"), mode="normal")
    assert est["cold"] and est["basis"] == progress.COLD_LABEL and est["low"] < est["mid"] < est["high"]
    rid = progress.start("chat", progress.key_of("chat", "opencode", "m", "normal"), "q", mode="normal")
    shown = progress.snapshot()["runs"][0]
    assert "–" in shown["text"] and progress.COLD_LABEL in shown["text"] and "경과 0:00" in shown["text"]
    progress.finish(rid, ok=False)


def test_estimate_from_history(clock):
    key = progress.key_of("chat", "opencode", "m", "normal")
    for s in (40, 50, 60, 70, 80):
        progress.record(key, {"s": s, "units": 3, "tools": 4})
    est = progress.estimate("chat", key)
    assert not est["cold"] and est["mid"] == 60 and est["low"] == 50 and est["high"] == 70 and est["n"] == 5
    rid = progress.start("chat", key, "q")
    assert progress.snapshot()["runs"][0]["text"] == "예상 약 1분 · 경과 0:00"
    progress.finish(rid, ok=False)
    units = progress.key_of("pictures", None, "m")
    for per in (10, 12, 14):
        progress.record(units, {"s": per * 10, "per": per, "units": 10})
    assert progress.estimate("pictures", units, units=50)["mid"] == 600


def test_history_keeps_numbers_only(clock):
    key = progress.key_of("chat", "opencode", "m", "normal")
    progress.record(key, {"s": 12.34, "question": "비밀 질문", "answer": "비밀 답", "tools": 2, "path": "/x"})
    text = progress.history_path().read_text(encoding="utf-8")
    assert "비밀" not in text and "/x" not in text
    sample = json.loads(text)["keys"][key][0]
    assert set(sample) <= {"s", "wait", "units", "tools", "per", "at"} and sample["s"] == 12.3


def history(key, n=5, s=60, tools=3):
    for _ in range(n):
        progress.record(key, {"s": s, "units": 3, "tools": tools})


def test_change_threshold_and_reasons(clock):
    key = progress.key_of("chat", "opencode", "m", "normal")
    history(key)
    rid = progress.start("chat", key, "q")
    progress.event(rid, "starting")
    clock.t += 20
    progress.event(rid, "model", turn=1)  # on pace (60 s, 3 turns): no change shown
    assert progress.snapshot()["runs"][0]["changes"] == []
    clock.t += 50
    progress.event(rid, "model", turn=2, tools=7)  # slow turns and many tools
    shown = progress.snapshot()["runs"][0]
    assert shown["changes"] and shown["reason"] == "도구 호출이 예상보다 많음 (7회)"
    assert shown["changes"][-1]["to"] > shown["changes"][-1]["from"]
    progress.finish(rid, ok=False)


def test_queued_backoff_extra_and_slow_reasons(clock):
    key = progress.key_of("chat", "opencode", "m", "normal")
    history(key)
    rid = progress.start("chat", key, "q")
    clock.t += 40
    progress.event(rid, "queued")
    assert progress.snapshot()["runs"][0]["reason"] == "대기열에서 기다림"
    progress.event(rid, "starting")
    progress.note(rid, "backoff", 60)
    assert progress.snapshot()["runs"][0]["reason"] == "한도 초과로 잠시 대기 (약 60초)"
    clock.t += 60
    progress.note(rid, "extra", 3)  # the seam other code calls
    assert "보조 작업 3개 추가" in [c["reason"] for c in progress.snapshot()["runs"][0]["changes"]] + \
        [progress._runs[rid].pending or ""] + progress._runs[rid].notes
    progress.finish(rid, ok=False)
    rid = progress.start("chat", key, "q")
    progress.event(rid, "model", turn=0)
    clock.t += 90
    progress.event(rid, "model", turn=1)
    assert progress.snapshot()["runs"][0]["reason"] == "모델 응답이 느림"
    progress.finish(rid, ok=False)


def test_silence_is_shown_never_ended_and_the_actions_work(clock):
    stopped, skipped = [], []
    rid = progress.start("pictures", "k", "그림", units=4, stop=lambda: stopped.append(1), skip=lambda: skipped.append(1))
    progress.event(rid, "running")
    clock.t += 200
    shown = progress.snapshot()["runs"][0]
    assert shown["silent_text"] == "응답 없음 3분째" and shown["actions"] == ["stop", "skip", "wait"]
    assert progress.act(rid, "wait") and progress.snapshot()["runs"][0]["silent"] is None
    clock.t += 300
    assert progress.snapshot()["runs"][0]["silent"] is not None  # asked again after twice the silence
    assert progress.act(rid, "skip") and skipped == [1]
    assert progress.act(rid, "stop") and stopped == [1]
    assert progress.snapshot()["runs"]  # nothing here ended it: the run ends itself when stopped
    assert progress.finish(rid, ok=False)["actual"] == 500
    assert not progress.act(rid, "stop")


def test_several_runs_and_expected_versus_actual(clock):
    a = progress.start("chat", "a", "첫째")
    b = progress.start("research", "b", "딥리서치", units=6)
    assert len(progress.snapshot()["runs"]) == 2
    clock.t += 30
    progress.event(a, "model", turn=1)
    clock.t += 5
    got = progress.finish(a)
    assert got["actual"] == 35 and got["line"].startswith("예상 ") and "실제 0:35" in got["line"]
    assert progress.estimate("chat", "a")["n"] == 1  # a whole answer joins the history
    progress.finish(b, ok=False)
    assert progress.estimate("research", "b", units=6)["cold"]  # a stopped one does not


def test_a_settings_backup_carries_the_limits_and_refuses_a_bad_one():
    good = {**backends.defaults(), "time_limits": {**waits.DEFAULTS, "picture": 300}}
    assert backends.validate(good)["time_limits"]["picture"] == 300
    with pytest.raises(ValueError):
        backends.validate({**backends.defaults(), "time_limits": {"picture": 3}})


# --- no count limit, and the loop guard instead -------------------------------------------------

def test_count_limits_are_optional_rows_of_the_same_table():
    assert waits.DEFAULTS["turns"] is None and waits.DEFAULTS["tools"] is None
    assert backends.budget_of("detailed") == (None, None)
    backends.update_settings({"time_limits": {"turns": 30, "tools": 50}})
    assert backends.budget_of("fast") == (30, 50) and "도구 50회" in agent.limits_text(30, 50)
    with pytest.raises(ValueError, match="질문 하나의 도구 호출 수"):
        backends.update_settings({"time_limits": {"tools": 0}})
    backends.update_settings({"time_limits": "defaults"})
    assert backends.budget_of(None) == (None, None)
    from askdb import live, research_live

    assert live.MAX_SEARCHES is None and live.MAX_MANY is None and research_live.PAGES is None
    assert research.DEFAULTS["max_calls"] is None


def test_the_guard_nudges_once_then_marks_each_repeat():
    from askdb import loopguard

    seen = []
    guard = loopguard.Guard(on_loop=seen.append)
    texts = [guard.after("run_sql", {"sql": "SELECT 1"}, "[[1]]") for _ in range(5)]
    assert texts[0] == texts[1] == "[[1]]"
    assert "[askdb 알림]" in texts[2] and loopguard.MARK not in texts[2]
    assert loopguard.MARK in texts[3] and loopguard.MARK in texts[4]
    assert [s["n"] for s in seen] == [4, 5]
    assert guard.after("run_sql", {"sql": "SELECT 2"}, "[[2]]") == "[[2]]"  # other work: nothing said
    assert guard.after("run_sql", {"sql": "SELECT 1"}, "[[9]]") == "[[9]]"  # a new result is progress
    for n in range(1, 7):
        said = guard.failed("run_sql", {"sql": f"x{n}"}, "오류")
    assert loopguard.MARK in said and seen[-1]["why"] == "fails"


def test_the_tool_server_says_a_repeat_to_the_model_and_the_trace(shop, tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text("", encoding="utf-8")
    server = mcp_server.build_server(shop, trace)
    replies = []
    for _ in range(4):
        got = asyncio.run(server.call_tool("run_sql", {"sql": "SELECT 1 AS v"}))
        replies.append(json.dumps(got, ensure_ascii=False, default=str))
    assert "[askdb 알림]" in replies[2]
    loops = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines() if '"loop"' in line]
    assert loops and loops[0]["tool"] == "run_sql" and loops[0]["n"] == 4


def test_a_repeat_is_shown_with_continue_and_stop(clock):
    stopped = []
    rid = progress.start("chat", "k", "q", stop=lambda: stopped.append(1))
    progress.event(rid, "model", turn=3, tools=7)
    assert "모델 3회 · 도구 7회" in progress.snapshot()["runs"][0]["text"]  # the live count
    progress.loop(rid, "run_sql", 5)
    shown = progress.snapshot()["runs"][0]
    assert shown["loop_text"] == "같은 조회가 반복됩니다 (run_sql, 5번)" and "continue" in shown["actions"]
    assert progress.act(rid, "continue") and progress.snapshot()["runs"][0]["loop_text"] is None
    assert stopped == []  # nothing was ended
    progress.finish(rid, ok=False)
