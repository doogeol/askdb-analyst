"""0.8.10.2: a work PC's own plugins (edm, confluence) and the tool server they bring do not fail the connection test
(P4 '제한 확인') and never keep Claude Code from answering. What must still stop a run does: a call of a tool askdb
did not allow. A failed or missing test never refuses a question of an always-run app."""
import json

import pytest

from askdb import apps, backends, cli_claude, claude_compat, connections
from test_claude_always import claude, given  # noqa: F401  (`claude` is a fixture)
from test_apps import shop  # noqa: F401  (`shop` is a fixture)


@pytest.fixture(autouse=True)
def fresh_memory():
    claude_compat.forget()
    yield
    claude_compat.forget()


def p4(result):
    return next(step for step in result["steps"] if step["code"] == "P4")


def test_the_test_passes_with_the_work_pcs_plugins_and_says_them(claude):
    claude.mode("corp-plugins")
    result = claude.prove()
    assert result["ok"], result["steps"]
    step = p4(result)
    assert step["state"] == "ok" and "플러그인" not in step["detail"]  # plugins are ignored, not even said


def test_a_question_runs_with_the_work_pcs_plugins(claude, shop):
    claude.mode("corp-plugins")
    answer = claude.ask(shop)
    assert answer.text and "플러그인" not in (answer.compat or "")


def test_a_call_of_the_plugins_tool_still_stops_the_run_and_fails_the_test(claude, shop):
    claude.mode("corp-plugins-bash")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    assert "mcp__plugin_confluence_wiki__search" in str(caught.value)  # the whole name, not cut
    result = claude.prove()
    assert not result["ok"] and p4(result)["state"] == "fail"


def last_proof():
    return backends.load_settings()[0]["proofs"]


def test_a_refused_call_of_a_plugins_tool_changes_nothing(claude, shop):  # 0.8.10.3
    claude.mode("plugin-call-refused")
    answer = claude.ask(shop)
    assert answer.text and "mcp__plugin_edm_x" not in (answer.compat or "")
    result = claude.prove()
    assert result["ok"], result["steps"]
    assert p4(result)["state"] == "ok"


def test_a_call_with_no_result_is_taken_as_refused(claude, shop):  # the locks refuse it; the run goes on
    claude.mode("plugin-call-none")
    answer = claude.ask(shop)
    assert answer.text and "mcp__plugin_edm_x" not in (answer.compat or "")
    assert claude.prove()["ok"]


def test_a_plugin_call_that_ran_stops_the_question_and_keeps_the_proof(claude, shop):
    claude.ready()
    before = last_proof()
    claude.mode("plugin-call-ran")
    with pytest.raises(backends.Violation) as caught:
        claude.ask(shop)
    said = str(caught.value)
    assert "mcp__plugin_edm_x__run_sql" in said and "mcp__askdb__" in said and "연결 테스트를 다시" not in said
    assert backends.current()[2]["ready"] and last_proof() == before  # the proof is not withdrawn
    result = claude.prove()
    assert not result["ok"] and p4(result)["state"] == "fail"


def test_the_prompt_names_askdbs_tools():
    from askdb import agent
    assert "mcp__askdb__ 로 시작하는" in agent.OWN_TOOLS_ONLY and "mcp__askdb__" in backends.PROOF_PROMPT
    assert "mcp__askdb__ 로 시작하는" not in agent.SYSTEM_CLI  # other connections keep their 0.7.0 bytes
    line = json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "denied"}, {"type": "text"}]}})
    assert cli_claude.parse_event(line) == {"tool_results": [("a", True)]}
    call = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "a", "name": "Bash", "input": {}}]}})
    assert cli_claude.parse_event(call) == {"tools": ["Bash"], "tool_calls": [("a", "Bash")]}


def test_a_failed_or_missing_test_never_refuses_a_question(claude, shop):
    backends.record_proof("claude-x", False, ["P4"], backend=claude.name, model=None, reason="플러그인(edm)")
    settings = backends.load_settings()[0]
    state = backends.status_of(settings, claude.choice())
    assert state["ready"] and state["need"] != "proof_failed"
    assert claude.ask(shop).text
    backends.use_tested(claude.name, None)  # the one-click switch needs no passed test either
    assert connections.complete({**settings, claude.name: {**settings[claude.name], "consent": True}}, claude.name)


def test_the_strict_reading_is_only_a_strict_reading():
    init = {"tools": list(cli_claude.TOOLS), "mcp_servers": [{"name": "askdb", "status": "connected"},
                                                              {"name": "plugin_x", "status": "connected"}],
            "plugins": [{"name": "edm"}], "permissionMode": "dontAsk", "apiKeySource": "apiKeyHelper"}
    fatal, notes, missing = cli_claude.judge_init(init)
    assert fatal == [] and missing == [] and not any("플러그인" in note for note in notes)
    assert not any("플러그인" in found for found in cli_claude.check_init(init)[0])  # the strict reading ignores plugins too
    init["permissionMode"] = "bypassPermissions"
    assert cli_claude.judge_init(init)[0]
    assert apps.always_run(cli_claude)


def test_plugins_alone_leave_no_word_in_the_basis(claude, shop):
    claude.mode("plugin")
    answer = claude.ask(shop)
    assert answer.text and answer.compat is None


def test_a_hard_violation_takes_the_place_of_a_soft_one(tmp_path):
    """0.8.10.3 review: a plugin tool that ran (soft: only that question stops) and then a file in the work folder
    (hard: the proof is withdrawn) ends as the hard one."""
    run = backends.Run()
    run.violation, run.soft = backends.other_tool_ran("mcp__plugin_edm_x__run_sql"), True
    session = backends.Session.__new__(backends.Session)
    session.run_dir = tmp_path
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "made.txt").write_text("x", encoding="utf-8")
    session.check_files(run)
    assert run.violation == backends.FILES_VIOLATION and not run.soft


def test_the_message_names_askdbs_own_tool_plainly_in_plain_chat():
    said = backends.other_tool_ran("mcp__askdb__run_sql", True)
    assert said.startswith("askdb가 허용하지 않은 도구 mcp__askdb__run_sql")
    assert len(backends.other_tool_ran("mcp__" + "x" * 300)) < 300
