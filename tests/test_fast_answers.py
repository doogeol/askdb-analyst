"""Answer speed: fewer model turns for the same question, the 시간 내역, the budget, '빠른 답', and no time
limit on waiting unless a person sets one."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, chats, schema_digest, timing, web
from test_backends import chosen, prove, shop  # noqa: F401

QUESTION = "환불 금액은?"


def turns(fake_cli):
    return [c["turn"] for c in fake_cli.calls() if "turn" in c]


def ask_web(project, **kwargs):
    """One chat question as the app asks it (`web.answer`), with a timeline: (answer, 시간 내역)."""
    timeline = timing.Timeline()

    async def go():
        timing.CURRENT.set(timeline)
        return await web.answer(project, QUESTION, [], chosen(), lambda sql: None, lambda *a, **k: None, **kwargs)

    found, error = asyncio.run(go())
    assert error is None, error
    return found, timeline.summary()


@pytest.fixture
def analyst(fake_cli, shop):
    assert prove()["ok"]
    fake_cli.mode("analyst")
    schema_digest.forget()
    return fake_cli


def test_the_same_question_takes_fewer_turns(analyst, shop):
    """Without the data's map the fake model reads agents.root first, as SYSTEM tells it: one more turn and
    tool call. With it, the scouting and final queries go in one batched call, then the report."""
    found, slow = ask_web(shop, digest=False)
    plain = turns(analyst)[:]
    assert plain == ["run_sql", "run_sql", "report", "closing"][:len(plain)] and plain[:3] == ["run_sql", "run_sql", "report"]
    assert found.queries[0].startswith("SELECT * FROM agents.root")
    analyst.log.write_text("", encoding="utf-8")
    found, fast = ask_web(shop)
    assert turns(analyst)[:2] == ["run_sql", "report"]
    assert not any("agents.root" in q for q in found.queries) and len(found.queries) == 3  # one call, three SELECTs
    assert fast["tool_calls"] == 2 < slow["tool_calls"] == 3


def test_timing_is_recorded_and_sane(analyst, shop):
    found, summary = ask_web(shop)
    names = [step["name"] for step in summary["steps"]]
    assert {"cli_start", "mcp_ready", "model_turn_1", "run_sql", "report"} <= set(names)
    assert summary["model_turns"] >= 2 and summary["tool_calls"] == 2
    parts = summary["model_ms"] + summary["tool_ms"] + summary["start_ms"] + summary["post_ms"]
    assert 0 < parts <= summary["total_ms"] + 50
    assert summary["line"].startswith(f"시간 내역: 모델 {summary['model_turns']}회 · 도구 2회 · 총 ")
    assert all(step["ms"] >= 0 for step in summary["steps"])
    text = "\n".join(backends.timing_lines(summary))
    assert "## 시간 내역" in text and "모델 1회차" in text and "도구 run_sql" in text


def test_the_report_words_arrive_before_the_answer_is_done(analyst, shop):
    heard = []
    found, _ = ask_web(shop, on_report=heard.append)
    assert heard and heard[0] == found.text


def test_the_digest_is_agents_root_and_is_kept_per_warehouse_version(shop, monkeypatch):
    schema_digest.forget()
    built = []
    real = schema_digest.build
    monkeypatch.setattr(schema_digest, "build", lambda project: built.append(1) or real(project))
    note = schema_digest.note(shop)
    assert note.startswith("[데이터 구조]") and "agents.root" in note and "[0]" in note
    assert schema_digest.note(shop) == note and len(built) == 1  # the same version: from the cache
    stat = shop.warehouse.stat()
    import os

    os.utime(shop.warehouse, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))  # a sync writes the file
    schema_digest.note(shop)
    assert len(built) == 2


def test_the_digest_masks_secrets_and_is_capped(shop, monkeypatch):
    rows = [[0, "overview", "키 sk-abc123def456ghi789jkl012mno"], *([[i, "table", "x" * 3000] for i in range(1, 10)])]
    monkeypatch.setattr(schema_digest, "run_query", lambda *a, **k: {"rows": rows})
    text = schema_digest.build(shop)
    assert "sk-abc123" not in text and len(text) < schema_digest.TOTAL_CHARS + 1000
    assert "나머지는 agents.root 를 조회" in text


def test_the_golden_cli_prompt_has_no_digest(fake_cli, shop):
    """`ask_cli` itself adds nothing: the note comes only through `web.answer` (the pinned 0.6 prompts hold)."""
    assert prove()["ok"]
    asyncio.run(backends.ask_cli(shop, QUESTION, [], chosen()))
    assert "[데이터 구조]" not in fake_cli.runs()[-1]["prompt"]


# --- the budget -----------------------------------------------------------------------------------

class Block(NS):
    pass


class LoopingClient:
    """A Messages client whose model calls run_sql for ever."""

    def __init__(self):
        self.calls = 0
        self.beta = NS(messages=NS(stream=self.stream))

    def stream(self, **request):
        self.calls += 1
        self.effort = request["output_config"]["effort"]
        message = NS(stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                                      cache_creation_input_tokens=0),
                     content=[Block(type="tool_use", id=f"t{self.calls}", name="run_sql", input={"sql": "SELECT 1"})])

        class Stream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get_final_message(self):
                return message

        return Stream()


class Session:
    def __init__(self):
        self.calls = 0

    async def list_tools(self):
        return NS(tools=[NS(name="run_sql", description="", input_schema={"type": "object"})])

    async def call_tool(self, name, args):
        self.calls += 1
        return NS(content=[NS(type="text", text="{}")], is_error=False)


def test_no_count_limit_by_default_in_any_mode():
    assert all(backends.budget_of(mode) == (None, None) for mode in (None, "fast", "normal", "detailed"))


@pytest.mark.parametrize("mode, turns_most, tools_most, effort", [
    (None, 24, 40, "high"), ("fast", 12, 16, "low")])
def test_the_api_loop_stops_at_a_budget_the_person_set(shop, monkeypatch, mode, turns_most, tools_most, effort):
    monkeypatch.setattr(backends.waits, "OVERRIDE", {"turns": turns_most, "tools": tools_most})
    client, session = LoopingClient(), Session()
    timeline = timing.Timeline()

    async def go():
        timing.CURRENT.set(timeline)
        return await agent.run_loop(shop, QUESTION, client, session, [], mode=mode)

    found = asyncio.run(go())
    assert client.calls == turns_most and client.effort == effort
    assert session.calls == min(turns_most, tools_most)  # past the tool budget the model is told to report
    assert found.budget["hit"] == "turns" and found.text.startswith("질문 하나에 정한 한도")
    assert timeline.summary()["model_turns"] == turns_most


def test_the_cli_budget_goes_to_the_tool_server(monkeypatch):
    monkeypatch.setattr(backends.waits, "OVERRIDE", {"tools": 16})
    token = backends.BUDGET.set(backends.budget_of("fast"))
    try:
        command = backends.mcp_command(shop_root := __import__("pathlib").Path("/p"), shop_root / "t")
    finally:
        backends.BUDGET.reset(token)
    assert command[-2:] == ["--budget", "16"]
    monkeypatch.setattr(backends.waits, "OVERRIDE", {})
    token = backends.BUDGET.set(backends.budget_of("fast"))  # 제한 없음: the tool server is given none
    try:
        assert "--budget" not in backends.mcp_command(__import__("pathlib").Path("/p"), __import__("pathlib").Path("/t"))
    finally:
        backends.BUDGET.reset(token)
    assert "--budget" not in backends.mcp_command(__import__("pathlib").Path("/p"), __import__("pathlib").Path("/t"))


def test_a_cli_run_past_its_turns_is_stopped_with_a_message(analyst, shop, monkeypatch):
    """A program that prints its steps is ended past the budget of turns, with words for the person."""
    monkeypatch.setattr(backends, "budget_of", lambda mode: (1, 20))
    monkeypatch.setenv("FAKE_TURN", "0.6")  # the program would go on: askdb ends it after its second step
    real = backends.cli_opencode.parse_event
    monkeypatch.setattr(backends.cli_opencode, "parse_event",
                        lambda line: {"step": {}} if '"tool_use"' in line else real(line))
    with pytest.raises(backends.BackendError, match="한도"):
        asyncio.run(backends.ask_cli(shop, QUESTION, [], chosen()))


# --- 가벼운 (the old 빠른 답) ------------------------------------------------------------------------------------

def test_fast_mode_skips_the_optional_hooks(shop):
    called = []

    def trust_hook(project, hub, ask, found):
        called.append("trust")
        return {"trust": 1}

    def hook(project, hub, ask, found):
        called.append("cite")
        return {"evidence": []}

    for mode, expected in (("light", ["cite"]), ("normal", ["trust", "cite"])):
        called.clear()
        ask = NS(mode=mode, entry={})
        asyncio.run(web.run_hooks(shop, None, ask, agent.Answer(), [trust_hook, hook], timing.Timeline()))
        assert sorted(called) == sorted(expected)
        assert ("trust" in ask.entry) == (mode != "light")


def test_fast_mode_lowers_the_effort_where_it_can():
    app = next(iter(backends.apps.ADAPTERS))
    assert backends.fast_choice(backends.Choice(app, None, "saved")).variant == "low"
    plain = backends.Choice("opencode", "corp/llm-a", "saved")
    assert backends.fast_choice(plain, None) is plain  # no catalog: as it is


def test_fast_mode_note_goes_with_the_question(analyst, shop):
    ask_web(shop, mode="fast")
    prompt = analyst.runs()[-1]["prompt"]
    assert web.FAST_NOTE in prompt and "[데이터 구조]" in prompt


def test_the_answer_mode_is_kept_per_chat_and_checked(tmp_path):
    from askdb.config import Project

    store = chats.ChatStore(Project(tmp_path / "p"))
    cid = store.create("chat", None)["id"]
    assert store.update(cid, answer_mode="fast")["answer_mode"] == "light"  # an old value is read as the new one
    assert "answer_mode" not in store.update(cid, answer_mode=None)
    with pytest.raises(chats.ChatError):
        store.update(cid, answer_mode="slow")


def test_settings_take_the_answer_mode_cache_and_limit():
    backends.update_settings({"answer_mode": "fast", "answer_cache": True, "answer_limit": 30})
    settings = backends.load_settings()[0]
    assert (settings["answer_mode"], settings["answer_cache"], settings["answer_limit"]) == ("light", True, 30)
    for bad in ({"answer_mode": "x"}, {"answer_cache": 1}, {"answer_limit": 0}, {"answer_limit": True}):
        with pytest.raises(ValueError):
            backends.update_settings(bad)


# --- no time limit ----------------------------------------------------------------------------------

def test_waiting_has_no_time_limit_unless_the_setting_says(monkeypatch):
    assert backends.load_settings()[0]["answer_limit"] is None and backends.time_limit() is None
    backends.update_settings({"answer_limit": 10})
    assert backends.time_limit() == 600
    backends.update_settings({"answer_limit": None})
    assert backends.time_limit() is None


def test_a_silent_model_past_the_old_limits_still_answers(fake_cli, shop, monkeypatch):
    """Silence longer than every limit askdb ever had (scaled down: the old ones are patched to a fraction of a
    second) does not end a question; only the answer does."""
    assert prove()["ok"]
    monkeypatch.setattr(backends, "ERROR_QUIET", 0.2)  # it ends only a run that reported an error
    monkeypatch.setenv("FAKE_DELAY", "1.5")
    found = asyncio.run(backends.ask_cli(shop, "금액은?", [], chosen()))
    assert found.text == "확인했습니다."


def test_a_time_limit_a_person_set_is_honoured(fake_cli, shop, monkeypatch):
    assert prove()["ok"]
    monkeypatch.setenv("FAKE_DELAY", "5")
    monkeypatch.setattr(backends, "time_limit", lambda: 0.5)
    with pytest.raises(backends.BackendError, match="중지했습니다"):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], chosen()))


def test_a_restart_says_which_answers_were_cut_off(tmp_path):
    from askdb.config import Project

    project = Project(tmp_path / "p")
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.mark_running(cid, "abcd1234", QUESTION)
    again = chats.ChatStore(project)  # askdb started again
    assert again.recover_running() == [cid]
    [entry] = again.entries(cid)
    assert entry["error"] == chats.INTERRUPTED and entry["interrupted"] and entry["question"] == QUESTION
    assert again.recover_running() == []  # said once
    store.mark_running(cid, "x", "q")
    store.clear_running(cid)  # an answer that finished leaves nothing behind
    assert chats.ChatStore(project).recover_running() == []


# --- 같은 질문 다시 보기 --------------------------------------------------------------------------------

def test_the_same_question_is_reused_only_when_asked_and_unchanged(shop):
    ask = NS(question="환불  금액은?", pictures=[], attachments=[], extra=None, mode="normal", plain=False, entry={})
    choice = chosen()
    assert web.reuse_of(shop, ask, choice, {"answer_cache": False}) is None  # off by default
    key = web.reuse_of(shop, ask, choice, {"answer_cache": True})
    assert key == web.reuse_of(shop, NS(**{**vars(ask), "question": "환불 금액은?"}), choice, {"answer_cache": True})
    assert key != web.reuse_of(shop, NS(**{**vars(ask), "mode": "fast"}), choice, {"answer_cache": True})
    assert web.reuse_of(shop, NS(**{**vars(ask), "attachments": ["a"]}), choice, {"answer_cache": True}) is None
    import os

    stat = shop.warehouse.stat()
    os.utime(shop.warehouse, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    assert web.reuse_of(shop, ask, choice, {"answer_cache": True}) != key  # new data: asked anew


def test_timeline_from_trace_counts_turns_between_calls():
    timeline = timing.Timeline()
    events = [{"t": "listed", "w": 100.5}, {"t": "took", "tool": "run_sql", "w": 102.0, "ms": 100, "n": 3},
              {"t": "took", "tool": "report", "w": 104.0, "ms": 50}]
    timing.from_trace(timeline, events, 100.0, 104.5, [{"in": 10, "out": 2}])
    summary = timeline.summary()
    assert [s["name"] for s in summary["steps"]] == ["mcp_ready", "model_turn_1", "run_sql", "model_turn_2",
                                                     "report", "closing"]
    assert summary["steps"][1]["ms"] == 1500 and summary["steps"][1]["tokens"] == {"in": 10, "out": 2}
    assert summary["steps"][2]["n"] == 3 and summary["steps"][3]["ms"] == 1900
    assert json.dumps(summary)


def test_chat_clock_counts_parallel_helpers_once_and_keeps_open_intervals():
    now = [0.0]
    wall = timing.ChatClock(clock=lambda: now[0])
    now[0] = 1
    with wall.worker() as first:
        first("model", 1)
        now[0] = 3.5
        with wall.worker() as second:
            second("query")
            now[0] = 4
            assert wall.summary() == {"model": 2.5, "db": 0.5, "other": 1, "total": 4, "current": "db"}
            timing.add("model", "completed", 9000)  # old totals may count overlapping work
            now[0] = 5.5
        assert wall.summary()["current"] == "model"
        now[0] = 6.5
    now[0] = 7
    assert wall.summary(finished=True) == {"model": 3.5, "db": 2, "other": 1.5, "total": 7, "current": None}


def test_chat_clock_cli_trace_uses_event_time_between_polls(monkeypatch):
    now = [0.0]
    wall = timing.ChatClock(clock=lambda: now[0])
    monkeypatch.setattr(timing.time, "time", lambda: 1000 + now[0])
    with wall.worker() as mark:
        mark("model")
        now[0] = 5
        timing.trace({"t": "query", "w": 1004.1})
        mark("query")  # ordinary on_query callback
        timing.trace({"t": "took", "tool": "run_sql", "ms": 127, "w": 1004.1})
        assert wall.summary() == {"model": 4.873, "db": 0.127, "other": 0, "total": 5, "current": "model"}
        now[0] = 8.5
        timing.trace({"t": "took", "tool": "read_web", "ms": 1250, "w": 1007})
        assert wall.summary() == {"model": 7.123, "db": 0.127, "other": 1.25, "total": 8.5, "current": "model"}


def test_chat_clock_queries_during_retrieval_and_report_release_after_error(monkeypatch):
    now = [0.0]
    wall = timing.ChatClock(clock=lambda: now[0])

    def query(*args, **kwargs):
        assert wall.summary()["current"] == "db"
        now[0] += 1.5
        raise agent.QueryError("busy")

    monkeypatch.setattr(agent, "run_query", query)
    monkeypatch.setattr(agent.vectors, "search", lambda *a, **kw: ([], None))
    project = NS(warehouse="test")
    with wall.worker():
        agent.ranked(project, "mail", None)
        assert wall.summary()["current"] == "other"
        with pytest.raises(agent.QueryError):
            asyncio.run(asyncio.to_thread(agent.check_report, project, {"sql": "select 1"}))
        assert wall.summary() == {"model": 0, "db": 3, "other": 0, "total": 3, "current": "other"}


def test_cli_trace_changes_research_phase_after_a_query_and_while_reading(tmp_path):
    from pathlib import Path
    from askdb import mcp_server

    session = backends.Session(None, Path("x"), None, tmp_path)
    session.run_dir = tmp_path
    run, phases = backends.Run(), []
    path = tmp_path / "trace.jsonl"
    tally = mcp_server.Tally(path, None)
    timeline = timing.Timeline()
    timeline.on_phase = phases.append
    token = timing.CURRENT.set(timeline)
    try:
        with tally.call("run_sql"):
            mcp_server.record(path, {"t": "query", "sql": "SELECT 1", "w": timing.time.time()})
            assert session.read_trace(run)
            assert phases[-1] == "query"
        assert session.read_trace(run)
        assert phases[-1] == "model"
        with tally.call("read_web"):
            assert session.read_trace(run)
            assert phases[-1] == "other"
        assert session.read_trace(run)
        assert phases[-1] == "model"
    finally:
        timing.CURRENT.reset(token)


def test_cli_external_tool_time_has_no_input_output_or_tool_name(tmp_path, monkeypatch):
    from askdb import ext_runtime, mcp_server

    path = tmp_path / "trace.jsonl"

    def attach(server, folder):
        server.ext_proxy = NS(tools={"ext__private"})

        async def call(name, arguments, context=None):
            assert json.loads(path.read_text())["t"] == "tool_start"
            return "private output"

        server.call_tool = call

    monkeypatch.setattr(ext_runtime, "attach", attach)
    server = mcp_server.build_server(NS(), path, ext="test")
    assert asyncio.run(server.call_tool("ext__private", {"arg": "private value"})) == "private output"
    trace = path.read_text()
    assert "private" not in trace
    assert [json.loads(line)["t"] for line in trace.splitlines()] == ["tool_start", "took"]
