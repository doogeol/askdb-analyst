"""0.8.10.2: a work PC's own plugins (edm, confluence) and the tool server they bring do not fail the connection test
(P4 '제한 확인') and never keep Claude Code from answering. What must still stop a run does: a call of a tool askdb
did not allow. A failed or missing test never refuses a question of an always-run app."""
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
    assert "plugin_confluence_wiki" in str(caught.value)
    result = claude.prove()
    assert not result["ok"] and p4(result)["state"] == "fail"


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
