"""Claude Code through the person's own sign-in, wider: Windows discovery and npm shims (no cmd.exe), what a
real 2.1.345 run announces, the model picker, the per-feature switches, caps, back-off and the queue.
No real program is asked anything: `tests/fakes` stand in, and Windows is a folder of files."""
import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import app_usage, apps, backends, cli_claude, web, winshim, wiki_build
from test_apps import FAKES, HEADERS, PORT, TOKEN, YES, claude, install, send, shop, states  # noqa: F401  (fixtures)

VAR = "ASKDB_CLAUDE_CODE_BIN"
PKG = r"node_modules\@anthropic-ai\claude-code\cli.js"

# cmd-shim 6 (npm 7+, nvm-windows, fnm): the current form, a script through node.
NODE_SHIM = "\r\n".join([
    "@ECHO off", "GOTO start", ":find_dp0", "SET dp0=%~dp0", "EXIT /b", ":start", "SETLOCAL", "CALL :find_dp0", "",
    'IF EXIST "%dp0%\\node.exe" (', '  SET "_prog=%dp0%\\node.exe"', ") ELSE (", '  SET "_prog=node"',
    "  SET PATHEXT=%PATHEXT:;.JS;=;%", ")", "",
    f'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\{PKG}" %*', ""])
# The same writer for a target without "#!": the program itself.
EXE_SHIM = "\r\n".join(["@ECHO off", "GOTO start", ":find_dp0", "SET dp0=%~dp0", "EXIT /b", ":start", "SETLOCAL",
                        "CALL :find_dp0", r'"%dp0%\node_modules\@anthropic-ai\claude-code\bin\claude.exe"   %*', ""])
# cmd-shim before npm 7.
OLD_SHIM = "\n".join(['@IF EXIST "%~dp0\\node.exe" (', f'  "%~dp0\\node.exe"  "%~dp0\\{PKG}" %*', ") ELSE (",
                      "  @SETLOCAL", "  @SET PATHEXT=%PATHEXT:;.JS;=;%", f'  node  "%~dp0\\{PKG}" %*', ")"])


def touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --- reading a shim ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [NODE_SHIM, OLD_SHIM, NODE_SHIM.replace("\r\n", "\n"), NODE_SHIM.replace("  ", "    ")])
def test_npm_shims_name_their_script(text):
    assert winshim.read_shim(text) == ("node_modules/@anthropic-ai/claude-code/cli.js", "")


def test_a_shim_of_a_native_program():
    assert winshim.read_shim(EXE_SHIM)[0] == "node_modules/@anthropic-ai/claude-code/bin/claude.exe"


@pytest.mark.parametrize("text", [
    NODE_SHIM.replace("%*", "%* & calc"),  # a command after the program
    NODE_SHIM + "calc.exe\r\n",  # a line of its own
    NODE_SHIM.replace("@ECHO off", "@ECHO off & calc"),
    NODE_SHIM.replace(PKG, r"node_modules\x\cli.js"" & calc & ""x"),  # quoting trick: closes the quote
    NODE_SHIM.replace(PKG, r"..\..\evil\cli.js"),  # out of the folder
    NODE_SHIM.replace(PKG, r"C:\evil\cli.js"),
    NODE_SHIM.replace(PKG, r"node_modules\%PATH%\cli.js"),  # an expansion in the target
    NODE_SHIM.replace("%*", "%1 %*"),
    OLD_SHIM.replace("node  ", "node --require evil.js "),
    NODE_SHIM.replace(PKG, r"a\cli.js") + f'"%dp0%\\b\\other.exe" %*\r\n',  # two programs
    "@echo off\r\nvolta run claude %*\r\n",  # a launcher of another kind
    "", "%*",
])
def test_anything_else_is_refused(text):
    assert winshim.read_shim(text)[0] is None


def test_a_hostile_shim_is_never_started(tmp_path):
    shim = touch(tmp_path / "npm" / "claude.cmd", NODE_SHIM.replace("%*", "%* & calc"))
    touch(tmp_path / "npm" / PKG.replace("\\", "/"))
    found = winshim.resolve_shim(str(shim), {}, VAR)
    assert found.program is None and found.launch == [] and VAR in found.reason and "cmd.exe" in found.reason


def node_install(root: Path, shim=NODE_SHIM, node=True, native=False) -> Path:
    shim_path = touch(root / "claude.cmd", shim)
    touch(root / "node_modules/@anthropic-ai/claude-code/cli.js")
    if node:
        touch(root / "node.exe")
    if native:
        touch(root / "node_modules/@anthropic-ai/claude-code/bin/claude.exe")
    return shim_path


def test_node_beside_the_shim_runs_the_script(tmp_path):
    shim = node_install(tmp_path / "nvm" / "v22.1.0")
    found = winshim.resolve_shim(str(shim), {}, VAR)
    assert found.launch == [str(tmp_path / "nvm/v22.1.0/node.exe"),
                            str(tmp_path / "nvm/v22.1.0/node_modules/@anthropic-ai/claude-code/cli.js")]
    assert found.program == found.launch[1]


def test_node_from_path_when_not_beside(tmp_path):
    shim = node_install(tmp_path / "npm", node=False)
    node = touch(tmp_path / "nodejs" / "node.exe")
    found = winshim.resolve_shim(str(shim), {"PATH": f"relative{os.pathsep}{node.parent}"}, VAR)
    assert found.launch[0] == str(node)
    assert "node.exe" in winshim.resolve_shim(str(shim), {"PATH": ""}, VAR).reason


def test_the_bundled_native_program_is_preferred(tmp_path):
    shim = node_install(tmp_path / "npm", native=True)
    found = winshim.resolve_shim(str(shim), {}, VAR)
    assert found.launch == [str(tmp_path / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe")]


def test_a_target_that_leaves_the_prefix_by_a_link_is_refused(tmp_path):
    shim = touch(tmp_path / "npm" / "claude.cmd", NODE_SHIM)
    outside = touch(tmp_path / "elsewhere" / "cli.js")
    (tmp_path / "npm/node_modules/@anthropic-ai/claude-code").mkdir(parents=True)
    os.symlink(outside, tmp_path / "npm/node_modules/@anthropic-ai/claude-code/cli.js")
    touch(tmp_path / "npm" / "node.exe")
    assert "설치 폴더 밖" in winshim.resolve_shim(str(shim), {}, VAR).reason


def test_a_missing_target_is_refused(tmp_path):
    shim = touch(tmp_path / "npm" / "claude.cmd", NODE_SHIM)
    assert winshim.resolve_shim(str(shim), {}, VAR).program is None


# --- the order of the places -----------------------------------------------------------------------

def windows_home(tmp_path):
    home = tmp_path / "Users" / "me"
    env = {"LOCALAPPDATA": str(home / "AppData/Local"), "APPDATA": str(home / "AppData/Roaming"), "PATH": "",
           "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
    return home, env


def test_path_comes_first_in_pathext_order(tmp_path):
    home, env = windows_home(tmp_path)
    bin_ = tmp_path / "bin"
    touch(bin_ / "claude.exe")
    node_install(bin_)
    env["PATH"] = str(bin_)
    found = winshim.locate("claude", env, str(home), VAR)
    assert (found.program, found.origin) == (str(bin_ / "claude.exe"), "path")
    env["PATHEXT"] = ".CMD;.EXE"
    assert winshim.locate("claude", env, str(home), VAR).program.endswith("cli.js")


def test_the_native_installer_before_npm(tmp_path):
    home, env = windows_home(tmp_path)
    native = touch(home / ".local/bin/claude.exe")
    node_install(home / "AppData/Roaming/npm")
    assert winshim.locate("claude", env, str(home), VAR).program == str(native)
    native.unlink()
    found = winshim.locate("claude", env, str(home), VAR)
    assert found.origin == "npm" and found.launch[0].endswith("node.exe")


@pytest.mark.parametrize("where,origin", [
    ("AppData/Local/Microsoft/WinGet/Links/claude.exe", "winget"),
    ("AppData/Local/Microsoft/WinGet/Packages/Anthropic.ClaudeCode_x/claude.exe", "winget"),
    ("AppData/Local/Programs/claude-code/claude.exe", "programs"),
    ("AppData/Local/Volta/bin/claude.exe", "volta"),
    ("scoop/shims/claude.exe", "scoop"),
])
def test_other_installers(tmp_path, where, origin):
    home, env = windows_home(tmp_path)
    touch(home / where)
    assert winshim.locate("claude", env, str(home), VAR).origin == origin


def test_version_managers_through_their_shims(tmp_path):
    home, env = windows_home(tmp_path)
    node_install(home / "AppData/Roaming/fnm/node-versions/v20.1.0/installation")
    node_install(home / "AppData/Roaming/fnm/node-versions/v22.3.0/installation")
    assert "v22.3.0" in winshim.locate("claude", env, str(home), VAR).program  # the newest
    home2, env2 = windows_home(tmp_path / "b")
    env2["NVM_SYMLINK"] = str(tmp_path / "b/Program Files/nodejs")
    node_install(Path(env2["NVM_SYMLINK"]))
    assert winshim.locate("claude", env2, str(home2), VAR).origin == "nvm"


def test_volta_launcher_is_passed_for_its_package_image(tmp_path):
    home, env = windows_home(tmp_path)
    volta = home / "AppData/Local/Volta"
    touch(volta / "bin/claude.cmd", "@echo off\r\nvolta run claude %*\r\n")
    node_install(volta / "tools/image/packages/@anthropic-ai/claude-code")
    found = winshim.locate("claude", env, str(home), VAR)
    assert found.origin == "volta" and found.program.endswith("cli.js")
    assert found.skipped and found.skipped[0][0].endswith("claude.cmd")


def test_an_unusable_shim_is_reported_with_the_fix(tmp_path):
    home, env = windows_home(tmp_path)
    touch(home / "AppData/Roaming/npm/claude.cmd", "@echo off\r\nsomething %*\r\n")
    found = winshim.locate("claude", env, str(home), VAR)
    assert found.program is None and VAR in found.reason and "where.exe claude" in found.reason


def test_the_variable_names_the_program(tmp_path):
    home, env = windows_home(tmp_path)
    exe = touch(tmp_path / "x" / "claude.exe")
    env[VAR] = str(exe)
    assert winshim.locate("claude", env, str(home), VAR).origin == "env"
    env[VAR] = "claude.exe"
    assert "전체 경로" in winshim.locate("claude", env, str(home), VAR).reason
    env[VAR] = str(node_install(tmp_path / "y"))
    assert winshim.locate("claude", env, str(home), VAR).program.endswith("cli.js")


def test_a_shim_is_started_without_cmd_end_to_end(claude, tmp_path, monkeypatch, shop):
    """Simulated Windows lookup: the found program is `node.exe cli.js`, started as an argument list."""
    root = tmp_path / "Program Files" / "nodejs"
    node_install(root, node=False)
    node = touch(root / "node.exe", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    os.chmod(node, 0o755)
    (root / "node_modules/@anthropic-ai/claude-code/cli.js").write_text(
        (FAKES / "fake_claude.py").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(backends, "windows_lookup", lambda: True)
    monkeypatch.setenv(VAR, str(root / "claude.cmd"))
    backends.forget()
    claude.ready()
    calls = claude.calls()
    assert calls and all(c["argv"] for c in calls)
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", False)
    assert entry["where"]["shim"].endswith("claude.cmd") and entry["where"]["launch"][0].endswith("node.exe")
    assert entry["version"] == "2.1.345"


# --- what the real program announces -------------------------------------------------------------------

REAL_INIT = {"type": "system", "subtype": "init", "tools": ["mcp__askdb__run_sql", "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many", "mcp__askdb__find_pages", "mcp__askdb__site_search", "mcp__askdb__sitemap"],
             "mcp_servers": [{"name": "askdb", "status": "connected", "source": "dynamic"}],
             "model": "claude-opus-5-5", "permissionMode": "dontAsk", "slash_commands": [], "apiKeySource": "none",
             "agents": ["claude", "Explore"], "skills": [],
             "plugins": [{"name": n, "path": "builtin", "source": f"{n}@builtin"} for n in
                         ("cc-plugin-agents-md", "cc-plugin-privacy", "cc-plugin-plugin-authoring", "cc-plugin-verbs")]}


def check(**change):
    return cli_claude.check_init(cli_claude.parse_event(json.dumps({**REAL_INIT, **change}))["init"])


def test_the_built_in_plugins_of_2_1_345_pass():
    assert check() == ([], [])


@pytest.mark.parametrize("change,word", [
    ({"apiKeySource": "ANTHROPIC_API_KEY"}, "API 키로 실행됨"),
    ({"tools": ["mcp__askdb__run_sql", "mcp__askdb__report", "Bash"]}, "Bash"),
])
def test_what_is_still_refused(change, word):
    assert any(word in found for found in check(**change)[0])


def test_the_signed_out_end_of_2_1_345_reads_as_signed_out():
    line = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                       "result": "Not logged in · Please run /login", "api_error": "no_credential"})
    event = cli_claude.parse_event(line)
    assert event["done"]["ok"] is False and "로그인" in cli_claude.explain(event["error"])


def test_aliases_from_the_help_of_2_1_345():
    text = ("  --model <model>                       Model for the current session. Use an\n"
            "                                        alias for the latest model (e.g.\n"
            "                                        'fable', 'opus', or 'sonnet') or a\n"
            "                                        model's full name.\n"
            "  -n, --name <name>                     Set a display name\n")
    assert cli_claude.aliases(text) == ["fable", "opus", "sonnet", "haiku"]  # the four are always there (0.8.10.5)
    assert cli_claude.aliases("nothing") == list(cli_claude.ALIASES)


@pytest.mark.parametrize("text,kind", [
    ("Claude AI usage limit reached|1900000000", "limit"), ("You've hit your limit · resets 7pm", "limit"),
    ("rate_limit_error 429", "limit"), ("Overloaded", "busy"), ("Not logged in", None), ("", None)])
def test_limits_are_told_apart(text, kind):
    assert cli_claude.limit_of(text)[0] == kind
    assert cli_claude.limit_of("Claude AI usage limit reached|1900000000")[1] == 1900000000.0


def test_what_a_parent_session_left_is_not_inherited(monkeypatch):
    for name in ("CLAUDECODE", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/x")
    env = backends.child_env(cli_claude)
    assert "CLAUDE_CODE_SIMPLE" not in env and "CLAUDECODE" not in env and env["CLAUDE_CONFIG_DIR"] == "/x"
    assert backends.child_env(None) is None


@pytest.mark.parametrize("data,refused", [
    ({"permissions": {"deny": ["Bash"]}}, False), ({"apiKeyHelper": "/bin/key"}, True),
    ({"env": {"ANTHROPIC_BASE_URL": "https://gw"}}, True), ({"env": {"HTTPS_PROXY": "http://p"}}, False),
    ({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}}, True), ([], True)])
def test_managed_settings(tmp_path, data, refused):
    path = touch(tmp_path / "managed-settings.json", json.dumps(data))
    said = cli_claude.managed_problem([path])
    assert bool(said) == refused
    assert "https://gw" not in (said or "")  # names only, never a value
    assert cli_claude.managed_problem([touch(tmp_path / "bad.json", "{")])


def test_managed_settings_ask_for_consent_before_anything_runs(claude, monkeypatch):
    """Always-run (docs/claude-always-run.md): a key or address from managed settings is a new destination:
    the company-environment consent, not a refusal; nothing runs before it."""
    monkeypatch.setattr(cli_claude, "managed_problem", lambda: cli_claude.MANAGED_ROUTE.format(path="p", what="apiKeyHelper"))
    assert backends.app_program(cli_claude)[1] is None  # the refusal itself is gone
    monkeypatch.setattr(cli_claude, "managed_route", lambda: (["관리자 설정:apiKeyHelper"], []))
    backends.forget()
    claude.log.unlink(missing_ok=True)
    assert "관리자 설정:apiKeyHelper" in backends.app_program(cli_claude)[1] and claude.calls() == []
    state = apps.env_state(cli_claude)
    assert state["credentials"] == ["관리자 설정:apiKeyHelper"] and state["origins"] == [cli_claude.DEFAULT_ORIGIN]


def test_managed_route_names_and_origins(tmp_path):
    path = touch(tmp_path / "managed-settings.json", json.dumps(
        {"apiKeyHelper": "/bin/key", "env": {"ANTHROPIC_BASE_URL": "https://gw.corp:8443/v1?k=s", "HTTPS_PROXY": "x"}}))
    assert cli_claude.managed_route([path]) == (["관리자 설정:ANTHROPIC_BASE_URL", "관리자 설정:apiKeyHelper"],
                                                ["https://gw.corp:8443"])
    assert cli_claude.managed_route([touch(tmp_path / "bad.json", "{")]) == ([], [])


# --- the picker and the test, with the stand-in ----------------------------------------------------------

def test_the_picker_offers_the_aliases_and_the_default(claude):
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", True)
    assert entry["models"] == ["fable", "opus", "sonnet", "haiku"] and entry["model_proofs"] == {}
    claude.ready("sonnet")
    assert any(c["argv"][-2:] == ["--model", "sonnet"] or "sonnet" in c["argv"] for c in claude.runs())
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", False)
    assert entry["model_proofs"] == {"sonnet": True} and entry["proof"]["ok"]


def test_the_picker_works_before_any_test_or_consent(claude):
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", False)
    assert entry["models"] and entry["reason"] == apps.NO_CONSENT and claude.runs() == []


@pytest.mark.parametrize("mode,step,word", [
    ("signed-out-real", 1, "로그인"), ("rate-limit", 1, "사용 한도")])
def test_each_failure_names_its_step_and_reason(claude, mode, step, word):
    backends.update_settings({"backend": "claude_code"})
    claude.consent()
    claude.mode(mode)
    result = claude.prove()
    assert not result["ok"] and states(result)[step] == "fail"
    said = result["steps"][step]["detail"] + result["steps"][step]["hint"]
    assert word in said, said


def test_refused_connection_says_why_in_the_test(claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw")
    result = claude.prove(model_run=False)
    assert states(result)[0] == "fail" and "ANTHROPIC_BASE_URL" in result["steps"][0]["hint"] and claude.calls() == []


# --- wider use: switches, consent, caps, back-off ----------------------------------------------------

def test_wider_use_is_off_until_agreed():
    assert "더 넓게 쓰기" in app_usage.refusal("claude_code", "wiki_build")
    assert app_usage.refusal("claude_code", None) == apps.UNATTENDED
    assert app_usage.refusal("claude_code", "click") is None and app_usage.refusal("claude_code", "test") is None
    with pytest.raises(ValueError, match="동의"):
        app_usage.set_feature("claude_code", "wiki_build", True)
    app_usage.set_feature("claude_code", "wiki_build", True, agreed=True)
    assert app_usage.refusal("claude_code", "wiki_build") is None
    assert app_usage.refusal("claude_code", "terminal") is not None  # each feature on its own
    data = json.loads((app_usage.folder() / "app-wider.json").read_text(encoding="utf-8"))
    data["claude_code"]["features"]["wiki_build"]["version"] = 0
    (app_usage.folder() / "app-wider.json").write_text(json.dumps(data), encoding="utf-8")
    assert "다시 동의" in app_usage.refusal("claude_code", "wiki_build")


def test_caps_stop_and_say_when():
    app_usage.set_feature("claude_code", "evals", True, agreed=True)
    app_usage.set_caps("claude_code", 2, 3)
    now = time.time()
    for _ in range(2):
        app_usage.record("claude_code", "evals", now)
    app_usage.record("claude_code", "click", now)  # a person's own questions do not use the budget
    assert "시간당 한도(2회)" in app_usage.refusal("claude_code", "evals", now)
    counts = app_usage.counts("claude_code", now + 1)
    assert (counts["hour"], counts["wider_hour"]) == (3, 2)
    assert app_usage.refusal("claude_code", "evals", now + 3601) is None
    app_usage.record("claude_code", "evals", now + 3601)
    assert "하루 한도(3회)" in app_usage.refusal("claude_code", "evals", now + 3602)
    with pytest.raises(ValueError):
        app_usage.set_caps("claude_code", 5, 2)
    with pytest.raises(ValueError):
        app_usage.set_caps("claude_code", 0, 2)


def test_a_limit_backs_off_and_doubles():
    app_usage.set_feature("claude_code", "terminal", True, agreed=True)
    now = time.time()
    app_usage.finished("claude_code", "limit", now=now)
    assert "멈췄습니다" in app_usage.refusal("claude_code", "terminal", now + 60)
    assert app_usage.refusal("claude_code", "click", now + 60) is None  # a person may still try
    assert app_usage.refusal("claude_code", "terminal", now + app_usage.LIMIT_WAIT + 1) is None
    app_usage.finished("claude_code", "limit", now=now)
    assert app_usage.refusal("claude_code", "terminal", now + app_usage.LIMIT_WAIT + 1) is not None  # doubled
    app_usage.finished("claude_code", None)
    assert app_usage.refusal("claude_code", "terminal", now + 1) is None
    app_usage.finished("claude_code", "limit", reset=now + 7200, now=now)  # the time the message names
    assert app_usage.refusal("claude_code", "terminal", now + 7100) and not app_usage.refusal("claude_code", "terminal", now + 7201)


def test_withdrawing_the_consent_switches_everything_off(claude):
    claude.consent()
    app_usage.set_feature("claude_code", "evals", True, agreed=True)
    backends.revoke_app_consent("claude_code")
    assert not app_usage.wider("claude_code")["features"]["evals"]["on"]


def test_features_with_the_stand_in(claude, shop):
    claude.ready()
    before = len(claude.runs())
    with apps.purpose("terminal"), pytest.raises(backends.BackendError, match="더 넓게 쓰기"):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice()))
    with pytest.raises(backends.BackendError, match="더 넓게 쓰기"):
        asyncio.run(wiki_build.build(shop, claude.choice(), {}))
    assert len(claude.runs()) == before
    app_usage.set_feature("claude_code", "terminal", True, agreed=True)
    with apps.purpose("terminal"):
        answer = asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice()))
    assert answer.text and app_usage.counts("claude_code")["by"]["터미널 askdb ask"] == 1
    claude.mode("rate-limit")
    with apps.purpose("terminal"), pytest.raises(backends.BackendError, match="한도"):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice()))
    runs = len(claude.runs())
    with apps.purpose("terminal"), pytest.raises(backends.BackendError, match="멈췄습니다"):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice()))
    assert len(claude.runs()) == runs  # never hammered: nothing was started
    assert app_usage.counts("claude_code")["backoff"]


def test_one_run_at_a_time_and_the_second_says_it_waits(claude, shop, monkeypatch):
    claude.ready()
    monkeypatch.setenv("FAKE_DELAY", "1")
    phases = []

    async def both():
        with apps.clicked():
            return await asyncio.gather(*(backends.ask_cli(shop, "금액은?", [], claude.choice(),
                                                           on_phase=lambda name, *_: phases.append((i, name)))
                                          for i in (0, 1)))

    answers = asyncio.run(both())
    assert all(a.text for a in answers) and any(name == "queued" for _, name in phases)
    starts = [c for c in claude.runs()][-2:]
    assert len(starts) == 2


def test_another_process_holding_the_account_makes_it_wait(tmp_path):
    path = app_usage.folder() / "app-claude_code.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = open(path, "a+b")
    assert app_usage._try_lock(holder)
    told = []

    async def go():
        async def later():
            await asyncio.sleep(0.6)
            app_usage._unlock(holder)
        asyncio.ensure_future(later())
        began = time.monotonic()
        async with app_usage.turn("claude_code", "click", lambda: told.append(1), poll=0.05):
            return time.monotonic() - began

    waited = asyncio.run(go())
    holder.close()
    assert waited >= 0.5 and told == [1]


# --- the settings screen ----------------------------------------------------------------------------

def test_the_switch_endpoint(claude, shop, tmp_path):
    shutil.copytree(shop.root, tmp_path / "ws" / "shop")
    claude.consent()
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        said = send(c, "/api/settings/app/wider", {"backend": "claude_code", "feature": "evals", "on": True})
        assert said.status_code == 400 and "동의" in said.text
        ok = send(c, "/api/settings/app/wider", {"backend": "claude_code", "feature": "evals", "on": True, "agreed": True})
        entry = next(b for b in ok.json()["backends"] if b["id"] == "claude_code")
        assert entry["wider"]["states"]["evals"]["on"] and entry["wider"]["usage"]["day"] == 0
        assert [f["id"] for f in entry["wider"]["features"]] == list(app_usage.FEATURES)
        caps = send(c, "/api/settings/app/wider", {"backend": "claude_code", "caps": {"hour": 5, "day": 50}})
        assert next(b for b in caps.json()["backends"] if b["id"] == "claude_code")["wider"]["caps"] == {"hour": 5, "day": 50}
        assert send(c, "/api/settings/app/wider", {"backend": "x"}).status_code == 400


def test_the_settings_script():
    text = (Path(web.__file__).parent / "static" / "settings.js").read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function"):
        assert banned not in text
    for needed in ("/api/settings/app/wider", "widerBox", "appModelField", "계정의 기본 모델", "whereLines",
                   "data-key\": \"app-usage\"", "wider-agree-", "backend.reason"):
        assert needed in text, needed
    # the test button of an app says the real reason, never "install it first" for a program that is there
    assert "지금은 시험할 수 없습니다." not in text


def test_a_feature_says_the_sign_in_ended(claude, shop):
    claude.ready()
    app_usage.set_feature("claude_code", "terminal", True, agreed=True)
    claude.monkeypatch.setenv("FAKE_LOGIN", "none")
    # Always-run: the sign-in probe stops nothing; a run that is really signed out says so itself.
    with apps.purpose("terminal"):
        assert asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice())).text
    claude.mode("signed-out-real")
    with apps.purpose("terminal"), pytest.raises(backends.BackendError) as caught:
        asyncio.run(backends.ask_cli(shop, "금액은?", [], claude.choice()))
    assert "로그인" in str(caught.value) and "원문: Not logged in" in str(caught.value)


# --- the desktop app, the registry, a path named by hand -----------------------------------------------

def gui_app(folder: Path) -> Path:
    """The Claude desktop app as Squirrel installs it: a window program beside its resources."""
    touch(folder / "resources" / "app.asar")
    return touch(folder / "claude.exe")


def test_only_the_desktop_app_says_so(tmp_path):
    home, env = windows_home(tmp_path)
    gui_app(home / "AppData/Local/AnthropicClaude/app-1.2.0")
    found = winshim.locate("claude", env, str(home), VAR)
    assert found.program is None and found.reason == winshim.DESKTOP_ONLY
    assert "데스크톱 앱만" in found.reason and "claude-code" in found.reason


def test_a_window_program_on_path_is_never_a_candidate(tmp_path):
    home, env = windows_home(tmp_path)
    gui = gui_app(tmp_path / "Programs" / "Claude")
    env["PATH"] = str(gui.parent)
    found = winshim.search("claude", env, str(home), VAR, registered=[str(gui)])
    assert found.items == [] and str(gui) in found.desktop


def test_the_desktop_apps_own_claude_code_newest_first(tmp_path):
    home, env = windows_home(tmp_path)
    root = home / "AppData/Roaming/Claude/claude-code"
    touch(root / "2.1.335/b86f/claude.exe")
    newest = touch(root / "2.1.345/e2e7/claude.exe")
    found = winshim.locate("claude", env, str(home), VAR)
    assert (found.program, found.origin) == (str(newest), "desktop")


def test_the_registry_path_and_app_paths(tmp_path):
    home, env = windows_home(tmp_path)
    exe = touch(tmp_path / "Tools" / "claude.exe")
    assert winshim.locate("claude", env, str(home), VAR).program is None  # not on this process's PATH
    assert winshim.locate("claude", env, str(home), VAR, extra_path=str(exe.parent)).program == str(exe)
    assert winshim.locate("claude", env, str(home), VAR, registered=[str(exe)]).origin == "apppaths"


def test_not_found_lists_where_it_looked(tmp_path):
    home, env = windows_home(tmp_path)
    env["PATH"] = str(tmp_path / "bin")
    found = winshim.search("claude", env, str(home), VAR)
    assert found.items == [] and any(".local" in p for p in found.searched) and any("npm" in p for p in found.searched)
    assert "where.exe claude" in winshim.locate("claude", env, str(home), VAR).reason


def script(path: Path, body: str) -> Path:
    touch(path, f'#!/bin/sh\n{body}\n')
    os.chmod(path, 0o755)
    return path


def test_a_program_that_is_not_the_cli_is_passed_over(claude, tmp_path, monkeypatch):
    """Simulated Windows: the first claude.exe on PATH answers --version like some other program; the
    desktop app's own Claude Code is used, and the screen says why the first was passed over."""
    home = tmp_path / "home"
    other = script(tmp_path / "bin" / "claude.exe", 'echo "1.0.0"')
    bundle = script(home / "AppData/Roaming/Claude/claude-code/2.1.345/e2e7/claude.exe",
                    f'exec "{sys.executable}" "{FAKES / "fake_claude.py"}" "$@"')
    monkeypatch.delenv(VAR)
    monkeypatch.setenv("PATH", f"{other.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.setenv("APPDATA", str(home / "AppData/Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData/Local"))
    monkeypatch.setattr(backends, "windows_lookup", lambda: True)
    monkeypatch.setattr(winshim, "registry_path", lambda: "")
    monkeypatch.setattr(winshim, "app_paths", lambda name: [])
    backends.forget()
    det = backends.detect(cli_claude, refresh=True)
    assert det["path"] == str(bundle) and det["source"] == "desktop" and det["version"] == "2.1.345"
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", False)
    assert entry["where"]["origin"] == winshim.ORIGINS["desktop"]
    assert entry["where"]["skipped"][0]["why"].startswith("버전 확인 실패")


def test_a_path_named_in_the_settings(claude, tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="전체 경로"):
        backends.set_app_bin("claude_code", "claude.exe")
    with pytest.raises(ValueError, match="파일이 없습니다"):
        backends.set_app_bin("claude_code", str(tmp_path / "none.exe"))
    not_cli = script(tmp_path / "other" / "claude", 'echo "1.0.0"')
    backends.set_app_bin("claude_code", str(not_cli))  # always-run: the person named it; the run tells
    assert backends.load_settings()[0]["claude_code"]["bin"] == str(not_cli)
    with pytest.raises(ValueError, match="데스크톱 앱"):
        backends.set_app_bin("claude_code", str(gui_app(tmp_path / "AnthropicClaude" / "app-1")))
    monkeypatch.delenv(VAR)
    backends.set_app_bin("claude_code", str(claude.path))
    assert backends.load_settings()[0]["claude_code"]["bin"] == str(claude.path)
    det = backends.detect(cli_claude, refresh=True)
    assert det["source"] == "saved" and det["supported"]
    backends.set_app_bin("claude_code", None)
    assert backends.load_settings()[0]["claude_code"]["bin"] is None


def test_the_picker_shows_while_signed_out_and_without_consent(claude):
    """Regression: the program is found, not signed in, nothing agreed, never tested: the list is there."""
    claude.monkeypatch.setenv("FAKE_LOGIN", "none")
    entry = backends.app_entry(backends.load_settings()[0], "claude_code", True)
    assert entry["found"] and entry["models"] == ["fable", "opus", "sonnet", "haiku"]
    assert entry["login"] == "none" and entry["reason"] == apps.NO_CONSENT and not entry["consented"]
    assert entry["consent_text"]  # always-run: consent can be given whatever the probe says
    assert claude.runs() == []


def test_a_helper_in_the_persons_own_settings_is_their_sign_in():
    """0.8.10.1: the person's user settings load (no --restricted); a key their apiKeyHelper gives is their own."""
    assert not any("API 키" in found for found in check(apiKeySource="apiKeyHelper")[0])


@pytest.mark.parametrize("change", [{"plugins": [{"name": "mine", "path": "/x", "source": "mine@market"}]},
                                    {"plugins": [{"name": "mine", "path": "builtin", "source": "other@builtin"}]},
                                    {"plugins": ["x"]}])
def test_plugins_are_not_looked_at(change):
    """0.8.10.2: any plugin (the person's, managed, any other) is ignored; a call of its tool stops the run."""
    assert check(**change) == ([], [])


@pytest.mark.parametrize("mode,said", [("plugin", None), ("fake-builtin", None), ("api-key-source", "인증 방식")])
def test_the_restriction_step_passes_and_says_only_what_matters(claude, mode, said):
    backends.update_settings({"backend": "claude_code"})
    claude.consent()
    claude.mode(mode)
    result = claude.prove()
    assert result["ok"] and states(result)[3] == "ok", result["steps"]
    detail = result["steps"][3]["detail"]
    assert "플러그인" not in detail and (said is None or said in detail)
