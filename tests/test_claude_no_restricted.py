"""0.8.10.1: Claude Code runs without `--restricted`.

On a work PC `claude auth status` said signed in while askdb's run said "not logged in": `--restricted` makes the
program ignore the person's own settings files, where a sign-in may live (apiKeyHelper). The run now loads them;
the program runs as it is (no settings of askdb's own, hooks and plugins not turned off: they are said in the 근거),
and the locks and the watch keep it to askdb's tools."""
import json
from pathlib import Path

import pytest

from askdb import backends, claude_compat, cli_claude
from test_claude_always import claude, given, reached  # noqa: F401  (`claude` is a fixture)
from test_apps import shop  # noqa: F401  (`shop` is a fixture)


@pytest.fixture(autouse=True)
def fresh_memory():
    claude_compat.forget()
    yield
    claude_compat.forget()


def test_the_arguments_never_hold_restricted_and_keep_every_lock(tmp_path):
    argv, files, env = cli_claude.plan(tmp_path, ["py", "-m", "askdb"], "opus", "high")
    assert "--restricted" not in argv and "--restricted" not in cli_claude.REQUIRED_FLAGS
    for lock in ("--strict-mcp-config", "--mcp-config", "--allowedTools", "--disallowedTools", "--disable-slash-commands"):
        assert lock in argv, lock
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert set(cli_claude.BUILT_IN) <= set(argv)
    # claude as it is: no settings layer or settings-source choice of askdb's, only the tool server's file
    assert "--settings" not in argv and "--setting-sources" not in argv and list(files) == [tmp_path / "mcp.json"]
    assert "PowerShell" in argv
    assert all(env[name] == "1" for name in cli_claude.ENV)


def test_compatibility_mode_no_longer_knows_restricted():
    assert "--restricted" not in claude_compat.OPTIONAL and "--restricted" not in claude_compat.LOCKS
    state, _ = claude_compat.step(claude_compat.fresh(), cli_claude.plan(Path("/x"), ["py"], None, None)[0], "error: odd")
    assert state["drop"] and "--restricted" not in state["drop"]
    assert "--restricted" not in (claude_compat.note(state, "1.0.3") or "")


def test_a_sign_in_kept_in_the_persons_settings_now_answers(claude, shop):
    claude.mode("helper-login")  # the stand-in fails as 'not logged in' whenever --restricted is given
    answer = claude.ask(shop)
    assert answer.text
    assert all("--restricted" not in argv for argv in given(claude))
    assert answer.compat is None or "인증 방식" in answer.compat  # said in the 근거, not refused


def test_the_helper_is_the_persons_own_sign_in_for_the_strict_check():
    init = {"tools": list(cli_claude.TOOLS), "mcp_servers": [{"name": "askdb", "status": "connected"}],
            "plugins": [], "permissionMode": "dontAsk", "apiKeySource": "apiKeyHelper"}
    assert cli_claude.check_init(init) == ([], [])
    init["apiKeySource"] = "ANTHROPIC_API_KEY"
    assert cli_claude.check_init(init)[0] == ["API 키로 실행됨(ANTHROPIC_API_KEY)"]


@pytest.mark.parametrize("mode", ["user-hook", "managed-hook"])
def test_a_hook_is_never_turned_off_and_is_said_in_the_basis(claude, shop, mode):
    claude.mode(mode)  # the stand-in runs its SessionStart hook (the person's or a managed one)
    answer = claude.ask(shop)
    assert answer.text and "훅이 돌았습니다(SessionStart:startup)" in answer.compat
    assert "--settings" not in given(claude)[-1]


def test_a_users_plugin_is_ignored_and_a_call_of_its_tool_stops_the_run(claude, shop):
    claude.mode("plugin")
    answer = claude.ask(shop)
    assert answer.text and "플러그인" not in (answer.compat or "")
    claude.mode("uses-bash")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    assert "Bash" in str(caught.value) and "연결 테스트를 다시" not in str(caught.value)
    claude.mode("uses-bash-refused")  # the program refused the call: the run goes on, nothing is said
    answer = claude.ask(shop)
    assert answer.text and "Bash" not in (answer.compat or "")


def test_hook_events_are_read():
    line = json.dumps({"type": "system", "subtype": "hook_response", "hook_name": "PreToolUse:Bash"})
    assert cli_claude.parse_event(line) == {"hook": "PreToolUse:Bash"}


def test_a_sign_in_failure_carries_the_programs_own_words(claude, shop):
    claude.mode("signed-out-real")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    said = str(caught.value)
    assert "로그인" in said and "(원문: Not logged in · Please run /login" in said
