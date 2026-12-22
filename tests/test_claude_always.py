"""Claude Code always runs (docs/claude-always-run.md): no version, `--help`, sign-in or connection probe
keeps a question from starting; arguments the installed build refuses are reduced, the locks stay, and the
program's own words are shown. No real program is run: tests/fakes/fake_claude.py stands in."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from askdb import apps, backends, claude_compat, cli_claude, cli_codex, osdep, retry, winshim
from test_apps import install, shop, YES  # noqa: F401  (`shop` is a fixture)

LOCKS = ("--mcp-config", "--allowedTools", "--disallowedTools", "--permission-mode")
OLD_FLAGS = "--disable-slash-commands,--permission-prompts,--effort"


@pytest.fixture(autouse=True)
def fresh_memory():
    claude_compat.forget()
    yield
    claude_compat.forget()


@pytest.fixture
def claude(tmp_path, monkeypatch):
    app = install(cli_claude, "fake_claude.py", tmp_path, monkeypatch)
    backends.update_settings({"backend": app.name, app.name: {"model": None}})
    app.consent()  # no connection test: the first question is the test
    return app


def reached(app):
    """The arguments of every run the program did not refuse at its arguments."""
    return [c["argv"] for c in app.calls() if c.get("reached")]


def given(app):
    """The arguments of every run that was started, refused or not."""
    return [c["argv"] for c in app.runs()]


def has_locks(argv, spellings=None):
    assert "--mcp-config" in argv and "--permission-mode" in argv
    assert "--allowedTools" in argv or "--allowed-tools" in argv
    assert "--disallowedTools" in argv or "--disallowed-tools" in argv


def reject(monkeypatch, flags, version="1.0.3"):
    monkeypatch.setenv("FAKE_REJECT", flags)
    if version:
        monkeypatch.setenv("FAKE_VERSION", version)
    backends.forget()


def plain(app, shop, question="안녕?"):
    with apps.clicked():
        return asyncio.run(backends.ask_plain(shop, question, [], app.choice()))


# --- 1, 2: an old build without some flags ------------------------------------------------------------

def test_an_old_version_without_flags_just_answers(claude, shop, monkeypatch):
    reject(monkeypatch, OLD_FLAGS)
    answer = claude.ask(shop, effort="high")
    assert answer.text and "호환 모드" in answer.compat
    for flag in OLD_FLAGS.split(","):
        assert flag in answer.compat
    attempts = given(claude)
    assert len(attempts) == 4  # one refusal for each flag, then the run
    assert "--disable-slash-commands" in attempts[0]
    final = reached(claude)
    assert len(final) == 1
    assert not any(flag in final[0] for flag in OLD_FLAGS.split(","))
    for lock in LOCKS:
        assert lock in final[0], lock
    assert final[0][final[0].index("--permission-mode") + 1] == "dontAsk"
    assert "--tools" in final[0] and "--strict-mcp-config" in final[0]


def test_the_set_that_worked_is_remembered_per_version(claude, shop, monkeypatch, tmp_path):
    reject(monkeypatch, OLD_FLAGS)
    claude.ask(shop, effort="high")
    before = len(claude.runs())
    answer = claude.ask(shop, effort="high")
    assert len(claude.runs()) - before == 1 and "호환 모드" in answer.compat
    from askdb import account
    file = account.folder() / "claude-compat.json"
    assert file.exists() and file.is_relative_to(tmp_path / "cfg")
    assert "--disable-slash-commands" in json.loads(file.read_text(encoding="utf-8"))[claude_compat.key_of(
        str(claude.path), "1.0.3")]["drop"]
    # a new process reads it from the file
    claude_compat.forget()
    before = len(claude.runs())
    claude.ask(shop, effort="high")
    assert len(claude.runs()) - before == 1
    # another version: the full set is tried again
    reject(monkeypatch, OLD_FLAGS, version="1.0.4")
    before = len(claude.runs())
    claude.ask(shop, effort="high")
    runs = given(claude)[before:]
    assert "--disable-slash-commands" in runs[0] and len(runs) == 4


def test_the_full_set_is_not_written_down(claude, shop, tmp_path):
    claude.ask(shop)
    from askdb import account
    assert not (account.folder() / "claude-compat.json").exists()
    assert claude.ask(shop).compat is None


# --- 3, 4, 5, 6: what a build prints -------------------------------------------------------------------

def test_new_events_and_unknown_fields_are_read(claude, shop):
    claude.mode("new-events")
    answer = claude.ask(shop)
    assert answer.text and answer.compat is None
    assert len(claude.runs()) == 1


def test_noise_on_stderr_and_stdout_is_ignored(claude, shop):
    claude.mode("noisy-stderr")
    answer = claude.ask(shop)
    assert answer.text and len(claude.runs()) == 1


def test_a_non_zero_exit_after_a_valid_result_keeps_the_answer(claude, shop):
    claude.mode("nonzero-valid")
    assert claude.ask(shop).text
    assert plain(claude, shop).text == "일반 답입니다."
    with apps.clicked():
        assert asyncio.run(backends.complete(claude.choice(), "써 주세요.\n보고", shop.root)) == "확인했습니다."


def test_an_unreadable_stream_falls_back_to_json_and_to_text(claude, shop):
    claude.mode("stream-broken")
    with apps.clicked():
        text = asyncio.run(backends.complete(claude.choice(), "써 주세요.\n보고", shop.root))
    assert text == "확인했습니다."
    runs = given(claude)
    formats = [argv[argv.index("--output-format") + 1] for argv in runs]
    assert formats == ["stream-json", "json"]
    assert "--verbose" not in runs[-1] and "--include-partial-messages" not in runs[-1]
    for lock in LOCKS:
        assert lock in runs[-1]


def test_an_unreadable_stream_in_plain_chat_ends_in_text(claude, shop, monkeypatch):
    claude.mode("stream-broken")
    answer = plain(claude, shop)
    assert answer.text == "일반 답입니다." and "출력 형식" in answer.compat and "호환 모드" in answer.compat


def test_the_text_format_is_reached_when_json_cannot_be_read_either(claude, shop, monkeypatch):
    claude.mode("stream-broken")
    monkeypatch.setenv("FAKE_JSON_BROKEN", "1")
    answer = plain(claude, shop)
    formats = [argv[argv.index("--output-format") + 1] for argv in given(claude)]
    assert formats == ["stream-json", "json", "text"]
    assert answer.text == "일반 답입니다." and "text" in answer.compat


# --- 7, 8, 9: the program's own words --------------------------------------------------------------------

@pytest.mark.parametrize("details,kind,word", [
    ({"errors": ["HTTP 503 overloaded PRIVATE_PAYLOAD"]}, "retry", "503"),
    ({"type": "error", "error": {"type": "overloaded_error", "status": 529}}, "retry", "529"),
    ({"api_error": {"message": "HTTP 401 PRIVATE_PAYLOAD"}}, "stop", "401"),
    ({"errors": [{"code": "rate_limit_error", "message": "PRIVATE_PAYLOAD"}]}, "limit", "rate_limit"),
    ({"api_error": {"type": "api_error", "status_code": 429}}, "limit", "429"),
    ({"type": "error", "error": {"type": "invalid_request_error", "message": "PRIVATE_PAYLOAD"}}, "stop", "invalid_request"),
    ({"errors": ["HTTP 503", {"type": "authentication_error"}]}, "stop", "authentication"),
    ({"type": "system", "subtype": "api_retry", "error": {"status": 502}}, "retry", "502"),
    ({"type": "system", "subtype": "api_retry", "error": "api_error", "error_status": 429}, "limit", "429"),
    ({"status_code": 503}, "retry", "503"),
    ({"type": "assistant", "error": {"type": "permission_error"}}, "stop", "permission"),
])
def test_structured_errors_keep_the_reason_without_echoing_data(details, kind, word):
    event = {"type": "result", "subtype": "error_during_execution", "request_id": "PRIVATE_PAYLOAD", **details}
    parsed = cli_claude.parse_event(json.dumps(event))
    key = "retry" if event["type"] in ("system", "assistant") else "error"
    assert word in parsed[key] and retry.classify(parsed[key]) == kind
    assert "PRIVATE_PAYLOAD" not in parsed[key]


def test_structured_errors_ignore_unrelated_fields_and_successful_answers():
    error = {"type": "error", "error": {"type": "PRIVATE_PAYLOAD", "body": "HTTP 503 PRIVATE_PAYLOAD"}}
    reason = cli_claude.parse_event(json.dumps(error))["error"]
    assert "PRIVATE_PAYLOAD" not in reason and retry.classify(reason) is None
    ok = {"type": "result", "subtype": "success", "result": "HTTP 500", "errors": ["HTTP 503"]}
    assert cli_claude.parse_event(json.dumps(ok)) == {"done": {"ok": True, "text": "HTTP 500"}}


def test_structured_result_error_keeps_status_even_after_a_long_private_result():
    failed = {"type": "result", "subtype": "error_during_execution", "result": "PRIVATE_PAYLOAD" * 100,
              "api_error": {"status": 401, "message": "PRIVATE_PAYLOAD"}}
    parsed = cli_claude.parse_event(json.dumps(failed))
    assert "로그인" in cli_claude.explain(parsed["error"])
    assert "PRIVATE_PAYLOAD" not in parsed["error"]


@pytest.mark.parametrize("mode,line", [("signed-out-real", "Not logged in"), ("signed-out", "Please run /login")])
def test_a_login_failure_is_told_with_the_programs_line_and_not_retried(claude, shop, mode, line):
    claude.mode(mode)
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    message = str(caught.value)
    assert "로그인" in message and "원문:" in message and line in message.split("원문:")[1]
    assert len(claude.runs()) <= 1


def test_a_rate_limit_is_told_with_the_programs_line(claude, shop):
    claude.mode("rate-limit")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    message = str(caught.value)
    assert "사용 한도" in message and "원문:" in message and "limit" in message.split("원문:")[1].lower()
    assert len(claude.runs()) == 1


def test_a_network_failure_is_told_with_the_programs_line(claude, shop):
    claude.mode("network")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    message = str(caught.value)
    assert "네트워크" in message and "원문:" in message and "ENOTFOUND" in message.split("원문:")[1]
    assert len(claude.runs()) == 1


# --- 10: the locks -----------------------------------------------------------------------------------------

def test_a_lock_in_its_other_spelling(claude, shop, monkeypatch):
    reject(monkeypatch, "--disallowedTools", version=None)
    answer = claude.ask(shop)
    assert answer.text and "호환 모드" in answer.compat
    final = reached(claude)[-1]
    assert "--disallowed-tools" in final and "--disallowedTools" not in final
    assert final[final.index("--disallowed-tools") + 1:][:3] == ["Bash", "Edit", "Write"]
    for lock in ("--mcp-config", "--allowedTools", "--permission-mode"):
        assert lock in final


def test_a_build_without_either_spelling_runs_nothing(claude, shop, monkeypatch):
    reject(monkeypatch, "--disallowedTools,--disallowed-tools", version=None)
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    assert "claude update" in str(caught.value)
    assert reached(claude) == []
    # every run that was started carried a deny list under one of the two spellings
    assert all("--disallowedTools" in argv or "--disallowed-tools" in argv for argv in given(claude))
    with pytest.raises(backends.BackendError, match="claude update"):
        plain(claude, shop)
    assert reached(claude) == []


def test_a_permission_mode_the_build_does_not_take(claude, shop, monkeypatch):
    monkeypatch.setenv("FAKE_REJECT_VALUE", "dontAsk")
    answer = claude.ask(shop)
    assert answer.text and "호환 모드" in answer.compat and "default" in answer.compat
    argv = given(claude)[-1]
    assert argv[argv.index("--permission-mode") + 1] == "default"
    assert "--allowedTools" in argv and "--disallowedTools" in argv and "--mcp-config" in argv
    assert len(given(claude)) == 2


@pytest.mark.parametrize("flag", ["--mcp-config", "--permission-mode"])
def test_a_refused_lock_without_a_way_round_runs_nothing(claude, shop, monkeypatch, flag):
    reject(monkeypatch, flag, version=None)
    with pytest.raises(backends.BackendError, match="claude update"):
        claude.ask(shop)
    assert reached(claude) == []


# --- 11: the watch holds in compatibility mode ---------------------------------------------------------------

@pytest.mark.parametrize("mode", ["uses-bash", "bad-permissions"])
def test_the_watch_still_stops_a_run_in_compat_mode(claude, shop, monkeypatch, mode):
    reject(monkeypatch, "--tools,--strict-mcp-config", version=None)
    claude.mode(mode)
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    if mode == "uses-bash":  # the call of a tool that is not askdb's stops it, as it is seen
        assert isinstance(caught.value, backends.Violation) or "허용되지 않은 도구" in str(caught.value), caught.value
    final = reached(claude)[-1]
    assert "--tools" not in final and "--strict-mcp-config" not in final


def test_extra_tools_listed_in_compat_mode_are_noted(claude, shop, monkeypatch):
    reject(monkeypatch, "--tools,--strict-mcp-config", version=None)
    claude.mode("extra-tool")
    answer = claude.ask(shop)
    assert "호환 모드" in answer.compat and "추가 도구" in answer.compat


def test_a_bypass_permission_mode_stops_the_run(claude, shop):
    claude.mode("bad-permissions")
    with pytest.raises(backends.BackendError, match="권한"):
        claude.ask(shop)


# --- 12: no probe blocks a run ------------------------------------------------------------------------------

def test_an_unknown_auth_command_does_not_block(claude, shop):
    claude.mode("no-auth-cmd")
    backends.forget()
    assert claude.ask(shop).text


def test_a_sign_in_probe_of_none_does_not_block_a_consented_app(claude, shop, monkeypatch):
    monkeypatch.setenv("FAKE_LOGIN", "none")
    backends.forget()
    assert claude.ask(shop).text
    assert backends.current()[2]["ready"]


def test_an_unreadable_version_does_not_block(claude, shop):
    claude.mode("weird-version")
    backends.forget()
    assert claude.ask(shop).text
    assert plain(claude, shop).text


def test_a_failing_help_does_not_block(claude, shop):
    claude.mode("help-fails")
    backends.forget()
    assert claude.ask(shop).text


def test_a_failed_connection_test_does_not_block(claude, shop):
    det = backends.detect(cli_claude)
    key = backends.app_key(cli_claude, det, None)
    backends.record_proof(key, False, ["P4"], backend=claude.name, model=None)
    assert backends.latest_proof(backends.load_settings()[0], key)["ok"] is False
    assert backends.current()[2]["ready"] is True
    assert claude.ask(shop).text


def test_no_display_or_ssh_does_not_refuse_claude_but_still_refuses_codex(monkeypatch):
    monkeypatch.setattr(osdep, "has_display", lambda: False)
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 10")
    assert apps.refusal(cli_claude) is None
    assert apps.refusal(cli_codex) is not None


def test_the_status_starts_no_background_test(claude, shop):
    state = backends.current()[2]
    assert state["ready"] is True
    import time
    time.sleep(1)
    backends.current()
    assert claude.calls() == [] or all(c.get("prompt") is None for c in claude.calls())
    assert claude.runs() == []


# --- 13: what init shows besides askdb's tools -----------------------------------------------------------------

@pytest.mark.parametrize("mode,seen", [
    ("extra-tool", "추가 도구"), ("extra-server", "다른 도구 서버"),
    ("api-key-source", "인증 방식"), ("no-init", "도구 목록"),
    ("no-tools-field", "읽을 수 없는")])
def test_what_init_shows_is_noted_not_refused(claude, shop, mode, seen):
    claude.mode(mode)
    answer = claude.ask(shop)
    assert answer.text and answer.compat and seen in answer.compat, answer.compat


def test_extra_tools_are_noted_in_plain_chat_and_complete(claude, shop):
    claude.mode("extra-server")
    assert "다른 도구 서버" in plain(claude, shop).compat
    with apps.clicked():
        assert asyncio.run(backends.complete(claude.choice(), "써 주세요.\n보고", shop.root)) == "확인했습니다."


# --- 14: a failure with no reason ---------------------------------------------------------------------------------

def test_a_run_that_fails_without_a_reason_is_tried_again(claude, shop):
    claude.mode("fail-once")
    answer = claude.ask(shop)
    assert answer.text and answer.compat and "호환 모드" in answer.compat
    assert len(claude.runs()) == 2


def test_a_run_that_always_fails_is_tried_a_few_times_only(claude, shop):
    claude.mode("fail-always")
    with pytest.raises(backends.BackendError, match="종료 코드") as caught:
        claude.ask(shop)
    assert len(claude.runs()) == 2, len(claude.runs())  # the run, and once with the compatibility set
    assert "원문" not in str(caught.value)  # the program said nothing


def test_the_programs_line_is_in_the_error_when_it_said_one(claude, shop, monkeypatch):
    claude.mode("garbage")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop)
    assert "원문:" in str(caught.value)
    assert len(claude.runs()) <= 3


# --- 15: a .cmd shim that cannot be read -------------------------------------------------------------------------

ENV = {"ComSpec": r"C:\Windows\System32\cmd.exe"}


@pytest.fixture
def odd_shim(tmp_path):
    shim = tmp_path / "홍 길동" / "npm" / "claude.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\r\nthis is not a shape askdb knows\r\n", encoding="utf-8")
    return shim


def test_an_unreadable_shim_is_started_through_cmd(odd_shim):
    found = winshim._one(str(odd_shim), "path", ENV, "ASKDB_CLAUDE_CODE_BIN", through_cmd=True)
    assert found.program == os.path.abspath(odd_shim)
    assert found.launch == [ENV["ComSpec"], "/d", "/s", "/c", "call", os.path.abspath(odd_shim)]
    assert winshim.via_cmd(found.launch)
    assert not winshim.via_cmd([str(odd_shim)]) and not winshim.via_cmd(["node", "cli.js"])


def test_an_unreadable_shim_is_refused_otherwise(odd_shim):
    found = winshim._one(str(odd_shim), "path", ENV, "ASKDB_CLAUDE_CODE_BIN", through_cmd=False)
    assert found.program is None and found.reason
    assert winshim._one(str(odd_shim), "path", ENV, "ASKDB_CLAUDE_CODE_BIN").program is None


def test_cmd_refuses_what_cmd_reads(tmp_path):
    for bad in ("100%", "a&b", 'say "x"', "a\nb", "a^b", "a|b", "a<b", "a>b", "wow!"):
        assert winshim.cmd_unsafe(["--ok", bad]) == bad, bad
    assert winshim.cmd_unsafe(["--ok", r"C:\Users\홍 길동\AppData\npm\claude.cmd", "-p"]) is None
    assert winshim.cmd_unsafe([]) is None


def test_a_path_with_an_ampersand_is_not_started_through_cmd(tmp_path):
    shim = tmp_path / "A&B" / "claude.cmd"
    shim.parent.mkdir()
    shim.write_text("nothing known\r\n", encoding="utf-8")
    found = winshim._one(str(shim), "path", ENV, "ASKDB_CLAUDE_CODE_BIN", through_cmd=True)
    assert found.program is None


def test_a_cmd_launch_with_a_dangerous_argument_does_not_start(claude, shop, monkeypatch):
    async def main():
        choice = claude.choice()
        with apps.clicked():
            det = await backends.ready_app(choice)
        async with backends.app_session(choice, det, shop.root) as session:
            backends._launch[str(session.exe)] = winshim.cmd_launch(str(session.exe), ENV)
            argv, _, _ = session.command("hej")  # plain arguments: allowed
            assert argv[:6] == winshim.cmd_launch(str(session.exe), ENV)
            monkeypatch.setattr(claude_compat, "apply", lambda argv, state: [*argv, "--x=%PATH%"])
            with pytest.raises(backends.BackendError) as caught:
                session.command("hej")
            assert "cmd.exe" in str(caught.value) and "%PATH%" in str(caught.value)
        backends._launch.pop(str(session.exe), None)

    asyncio.run(main())


# --- 16: claude_compat -------------------------------------------------------------------------------------------

ARGV = ["-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
        "--mcp-config", "/x/mcp.json", "--tools", "", "--disallowedTools", "Bash", "Edit", "--allowedTools",
        "mcp__askdb__run_sql", "mcp__askdb__report", "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--disable-slash-commands", "--no-session-persistence", "--model", "opus", "--effort", "high"]


def test_groups_keep_values_together():
    groups = claude_compat.groups(ARGV)
    assert ["--disallowedTools", "Bash", "Edit"] in groups
    assert ["--allowedTools", "mcp__askdb__run_sql", "mcp__askdb__report"] in groups
    assert ["--tools", ""] in groups and ["--permission-prompts", "none"] in groups
    assert [w for g in groups for w in g] == ARGV


def test_apply_without_a_state_changes_nothing():
    assert claude_compat.apply(ARGV, None) == ARGV
    assert claude_compat.apply(ARGV, claude_compat.fresh()) == ARGV


def test_apply_drops_optional_flags_with_their_values_and_keeps_the_locks():
    state = claude_compat.fresh()
    state["drop"] = ["--disable-slash-commands", "--permission-prompts", "--effort", "--tools"]
    out = claude_compat.apply(ARGV, state)
    for gone in ("--disable-slash-commands", "--permission-prompts", "none", "--effort", "high", "--tools"):
        assert gone not in out
    assert "opus" in out and out.count("") == 0
    for lock in LOCKS:
        assert lock in out
    assert "Bash" in out and "mcp__askdb__run_sql" in out


def test_apply_never_drops_a_lock_even_if_the_state_says_so():
    state = claude_compat.fresh()
    state["drop"] = list(LOCKS)
    out = claude_compat.apply(ARGV, state)
    for lock in LOCKS:
        assert lock in out
    assert not claude_compat.valid(state)


def test_apply_other_spelling_permission_and_output():
    state = claude_compat.fresh()
    state.update(alias=["--disallowedTools", "--allowedTools"], permission="default", output="json")
    out = claude_compat.apply(ARGV, state)
    assert "--disallowed-tools" in out and "--allowed-tools" in out
    assert "--disallowedTools" not in out and "--allowedTools" not in out
    assert out[out.index("--permission-mode") + 1] == "default"
    assert out[out.index("--output-format") + 1] == "json"
    assert "--verbose" not in out
    assert out[out.index("--disallowed-tools") + 1:out.index("--disallowed-tools") + 3] == ["Bash", "Edit"]


@pytest.mark.parametrize("text,flag", [
    ("error: unknown option '--disable-slash-commands'", "--disable-slash-commands"),
    ("error: unknown option '--disable-slash-commands'\n(Did you mean --resume?)", "--disable-slash-commands"),
    ("error: unexpected argument '--effort' found", "--effort"),
    ("error: unrecognized arguments: --permission-prompts none", "--permission-prompts"),
    ("Error: Unknown argument: disable-slash-commands\nUnknown argument: --disable-slash-commands", None),
])
def test_step_drops_the_flag_a_refusal_names(text, flag):
    argv = ARGV
    state, why = claude_compat.step(claude_compat.fresh(), argv, text)
    assert why is None and state is not None
    if flag:
        assert state["drop"] == [flag]
    else:  # a refusal that names nothing askdb knows: the next optional flag goes
        assert len(state["drop"]) == 1 and state["drop"][0] in claude_compat.OPTIONAL


def test_step_goes_through_the_optional_flags_then_stops():
    state, seen = claude_compat.fresh(), []
    for _ in range(40):
        state, why = claude_compat.step(state, claude_compat.apply(ARGV, state), "error: something odd")
        if state is None:
            break
        seen = state["drop"]
    assert why and "claude update" in why and "원문: error: something odd" in why
    assert set(seen) <= set(claude_compat.OPTIONAL) and "--mcp-config" not in seen


def test_step_invalid_choice_of_the_permission_mode():
    text = ("error: option '--permission-mode <mode>' argument 'dontAsk' is invalid. "
            "Allowed choices are acceptEdits, bypassPermissions, default, plan.")
    assert claude_compat.rejected(text) == ("--permission-mode", True)
    state, why = claude_compat.step(claude_compat.fresh(), ARGV, text)
    assert state["permission"] == "default" and why is None
    again, why = claude_compat.step(state, claude_compat.apply(ARGV, state), text)
    assert again is None and "claude update" in why


def test_step_a_refused_lock_spelling_goes_to_its_alias_once():
    state, why = claude_compat.step(claude_compat.fresh(), ARGV, "error: unknown option '--disallowedTools'")
    assert state["alias"] == ["--disallowedTools"]
    again, why = claude_compat.step(state, claude_compat.apply(ARGV, state), "error: unknown option '--disallowed-tools'")
    assert again is None and "금지 도구 목록" in why and "claude update" in why
    state, why = claude_compat.step(claude_compat.fresh(), ARGV, "error: unknown option '--mcp-config'")
    assert state is None and "claude update" in why


def test_usage_error_needs_no_event_and_a_failure():
    assert claude_compat.usage_error(1, "error: unknown option '--x'", "", 0)
    assert not claude_compat.usage_error(1, "error: unknown option '--x'", "", 3)
    assert not claude_compat.usage_error(0, "error: unknown option '--x'", "", 0)
    assert not claude_compat.usage_error(1, "getaddrinfo ENOTFOUND", "", 0)


def test_the_note_says_what_changed_and_none_for_the_full_set():
    assert claude_compat.note(claude_compat.fresh()) is None
    state, _ = claude_compat.step(claude_compat.fresh(), ARGV, "error: unknown option '--disable-slash-commands'")
    note = claude_compat.note(state, "1.0.3")
    assert "호환 모드" in note and "--disable-slash-commands" in note and "1.0.3" in note


def test_real_line_skips_noise_and_prefers_the_error_event():
    stderr = ("[debug] loading plugins\n(node:99) [DEP0040] DeprecationWarning: punycode is deprecated\n"
              "Error: connect ECONNREFUSED 10.0.0.1:443\n    at TCPConnectWrap.afterConnect (node:net:1:2)\n"
              "    at Foo (/x/y.js:3:4)\nnpm notice new version\n")
    assert claude_compat.real_line(None, stderr) == "Error: connect ECONNREFUSED 10.0.0.1:443"
    assert claude_compat.real_line("Not logged in · Please run /login\nmore", stderr) == "Not logged in · Please run /login"
    assert claude_compat.real_line(None, "", '{"type":"x"}\nplain last line\n') == "plain last line"
    assert claude_compat.real_line(None, "", "") == ""
    assert claude_compat.real_line("  ", "[debug] a\n") == ""


def test_research_counts_transient_and_missing_reports_in_one_retry_loop(claude, shop, monkeypatch):
    from askdb import live

    claude.mode("flaky")
    monkeypatch.setenv("FAKE_ERROR", "HTTP 503")
    token = live.RESEARCH.set(("r0123456789", 0, 0))
    try:
        with pytest.raises(backends.IncompleteResearchReply, match="503"):
            claude.ask(shop)
        assert len(claude.runs()) == 1  # The engine alone owns the next attempt and charges its cost.
    finally:
        live.RESEARCH.reset(token)


def test_sdk_warning_does_not_mask_the_real_error_or_change_research_retries():
    from askdb import live

    warning = '[claude-code:unrecognized_model] {"model":"proxy-429","query_source":"sdk"}'
    assert claude_compat.real_line(None, warning) == ""
    assert claude_compat.real_line("unknown_error", "HTTP 503\n" + warning) == "HTTP 503"
    assert claude_compat.real_line(warning, "HTTP 401 authentication_error") == "HTTP 401 authentication_error"
    assert claude_compat.real_line(None, "", "HTTP 503\n" + warning) == "HTTP 503"
    token = live.RESEARCH.set(("r0123456789", 0, 0))
    try:
        run = backends.Run(code=1, stderr=warning)
        assert isinstance(backends.app_failure(cli_claude, run), backends.IncompleteResearchReply)
        for error, retryable in [("HTTP 401 authentication_error", False), ("HTTP 429", False), ("HTTP 503", True)]:
            run = backends.Run(code=1, stderr=error + "\n" + warning)
            failure = backends.app_failure(cli_claude, run)
            assert error in str(failure) and "query_source" not in str(failure)
            assert retry.cli_why(failure, run) == (error if retryable else None)
    finally:
        live.RESEARCH.reset(token)


def test_the_memory_refuses_a_state_with_a_dropped_lock(tmp_path):
    from askdb import account
    good = claude_compat.fresh()
    good["drop"] = ["--disable-slash-commands"]
    bad = claude_compat.fresh()
    bad["drop"] = ["--disallowedTools"]
    folder = account.folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "claude-compat.json").write_text(json.dumps(
        {claude_compat.key_of("/a", "1"): good, claude_compat.key_of("/b", "1"): bad, "x": 5}), encoding="utf-8")
    claude_compat.forget()
    assert claude_compat.remembered("/a", "1")["drop"] == ["--disable-slash-commands"]
    assert claude_compat.remembered("/b", "1") is None
    (folder / "claude-compat.json").write_text("{not json", encoding="utf-8")
    claude_compat.forget()
    assert claude_compat.remembered("/a", "1") is None
    claude_compat.remember("/a", "1", good)  # a broken file is simply written over
    claude_compat.forget()
    assert claude_compat.remembered("/a", "1")["drop"] == ["--disable-slash-commands"]
    claude_compat.remember("/a", "1", None)
    claude_compat.forget()
    assert claude_compat.remembered("/a", "1") is None


def test_without_the_event_stream_the_full_lock_must_hold():
    state = claude_compat.fresh()
    state["output"] = "json"
    assert claude_compat.protection(state) is None
    state["drop"] = ["--tools"]
    assert "claude update" in claude_compat.protection(state)
    assert claude_compat.protection(claude_compat.fresh()) is None
