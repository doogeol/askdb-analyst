"""App connections (docs/design-cli-backends.md, §12 first): a vendor's own CLI, signed in by the person.
No real CLI is run: `tests/fakes` stand in."""
import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from askdb import apps, backends, cli_claude, cli_codex, evals, mcp_server, osdep, sources, web, wiki_build
from askdb.config import Project
from askdb.model import sync
from conftest import gone

FAKES = Path(__file__).parent / "fakes"
SHOP = Path(__file__).parent.parent / "examples" / "shop"
YES = {box: True for box, _ in apps.BOXES}
VENDORS = ("Claude", "Anthropic", "Codex", "OpenAI", "ChatGPT")


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    base = tmp_path_factory.mktemp("apps")
    shutil.copytree(SHOP / "data", base / "data")
    p = Project(base / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


class FakeApp:
    def __init__(self, adapter, path, log, monkeypatch):
        self.adapter, self.path, self.log, self.monkeypatch = adapter, path, log, monkeypatch
        self.name = adapter.NAME

    def mode(self, name):
        self.monkeypatch.setenv("FAKE_MODE", name)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def runs(self):
        """The calls that would reach a model."""
        return [c for c in self.calls() if c.get("prompt") is not None]

    def choice(self, model=None, effort=None):
        return backends.Choice(self.name, model, "saved", effort)

    def consent(self, login="plan"):
        backends.grant_app_consent(self.name, login, YES)

    def prove(self, model=None, **kwargs):
        return asyncio.run(backends.prove(self.choice(model), **kwargs))

    def ask(self, project, model=None, effort=None, history=None):
        with apps.clicked():
            return asyncio.run(backends.ask_cli(project, "금액은?", [] if history is None else history,
                                                self.choice(model, effort)))

    def ready(self, model=None):
        backends.update_settings({"backend": self.name, self.name: {"model": model}})
        self.consent()
        result = self.prove(model)
        assert result["ok"], result
        return result


def install(adapter, script, tmp_path, monkeypatch):
    log = tmp_path / "app.log"
    path = tmp_path / "app 도구" / adapter.COMMAND
    path.parent.mkdir()
    if os.name == "nt":  # a .cmd is refused for these; the .exe an installer ships cannot be faked
        pytest.skip("needs an executable script")
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKES / script}" "$@"\n', encoding="utf-8")
    os.chmod(path, 0o755)
    monkeypatch.setenv(backends.variable_of(adapter), str(path))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setattr(osdep, "has_display", lambda: True)
    for name in ("FAKE_MODE", "FAKE_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    return FakeApp(adapter, path, log, monkeypatch)


@pytest.fixture
def claude(tmp_path, monkeypatch):
    return install(cli_claude, "fake_claude.py", tmp_path, monkeypatch)


@pytest.fixture
def codex(tmp_path, monkeypatch):
    return install(cli_codex, "fake_codex.py", tmp_path, monkeypatch)


@pytest.fixture(params=["claude", "codex"])
def app(request):
    """The rules are the same for every app."""
    return request.getfixturevalue(request.param)


def settings_text():
    return backends.settings_path().read_text(encoding="utf-8")


def states(result):
    return [step["state"] for step in result["steps"]]


# --- the arguments and what is read back ------------------------------------------------------

def test_claude_arguments(tmp_path):
    argv, files, env = cli_claude.plan(tmp_path, ["py", "-m", "askdb"], "opus", "high")
    assert argv == [
        "-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
        "--mcp-config", str(tmp_path / "mcp.json"), "--tools", "", "--disallowedTools", "Bash", "Edit", "Write",
        "Read", "WebFetch", "WebSearch", "Agent", "Skill", "NotebookEdit", "Glob", "Grep", "LS", "MultiEdit", "Task",
        "TodoWrite", "BashOutput", "KillShell", "NotebookRead", "PowerShell", "LSP", "Monitor", "ListMcpResourcesTool",
        "ReadMcpResourceTool", "--allowedTools", "mcp__askdb__run_sql",
        "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many", "mcp__askdb__find_pages",
        "mcp__askdb__site_search", "mcp__askdb__sitemap", "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--disable-slash-commands", "--no-session-persistence", "--model", "opus", "--effort", "high"]
    assert not any("{" in a for a in argv) and "--dangerously-skip-permissions" not in argv
    assert json.loads(files[tmp_path / "mcp.json"]) == {
        "mcpServers": {"askdb": {"command": "py", "args": ["-m", "askdb"]}}}
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1" and env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert "--model" not in cli_claude.plan(tmp_path, ["py"], None, None)[0]


@pytest.mark.parametrize("code,report,kind", [
    (0, {"loggedIn": True, "subscriptionType": "max", "email": "a@b.c"}, "plan"),
    (0, {"loggedIn": True, "subscriptionType": "enterprise"}, "org"),
    (0, {"loggedIn": True, "authMethod": "api_key"}, "api_key"),
    (0, {"loggedIn": True, "apiProvider": "bedrock"}, "cloud"),
    (1, {"loggedIn": False}, "none"), (0, {"something": 1}, "none"),
    (0, "Logged in somehow", "unknown"), (1, "no", "none"), (None, "", "none")])
def test_claude_login_kinds(code, report, kind):
    assert cli_claude.parse_login(code, report if isinstance(report, str) else json.dumps(report)) == kind


GOOD = {"tools": ["mcp__askdb__run_sql", "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many", "mcp__askdb__find_pages", "mcp__askdb__site_search", "mcp__askdb__sitemap", "EndConversation"],
        "mcp_servers": [{"name": "askdb", "status": "connected"}], "plugins": [], "permissionMode": "dontAsk"}


def test_claude_init_check():
    assert cli_claude.check_init(GOOD) == ([], [])
    for plugins in (["x"], None, [{"name": "edm"}]):  # 0.8.10.2: plugins are not looked at
        assert cli_claude.check_init({**GOOD, "plugins": plugins}) == ([], [])
    for change in ({"tools": GOOD["tools"] + ["Read"]}, {"tools": None},
                   {"mcp_servers": GOOD["mcp_servers"] + [{"name": "mine"}]}, {"mcp_servers": ["askdb"]},
                   {"permissionMode": "default"}):
        assert cli_claude.check_init({**GOOD, **change})[0], change
    assert cli_claude.check_init({**GOOD, "mcp_servers": [{"name": "askdb", "status": "failed"}]})[1] == ["askdb"]
    assert cli_claude.check_init({**GOOD, "tools": []})[1] == list(cli_claude.TOOLS)


def test_codex_arguments(tmp_path):
    argv, files, env = cli_codex.plan(tmp_path, ["py", "-m", "askdb"], "gpt-x", "low",
                                      ("shell_tool", "unified_exec", "apps", "something_new"))
    assert files == {} and env == {}
    assert argv[:11] == ["exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                         "--ignore-rules", "--strict-config", "--sandbox", "read-only", "--cd", str(tmp_path / "work")]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--disable"] == ["shell_tool", "unified_exec", "apps"]
    settings = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--config")
    assert settings == {
        "web_search": '"disabled"', "approval_policy": '"never"', "project_doc_max_bytes": "0",
        "skills.bundled.enabled": "false", "skills.include_instructions": "false", "agents.enabled": "false",
        "mcp_servers.askdb.command": '"py"',
        "mcp_servers.askdb.args": '["-m", "askdb"]', "mcp_servers.askdb.required": "true",
        "mcp_servers.askdb.enabled_tools": '["run_sql", "report", "read_web", "read_many", "find_pages", "site_search", "sitemap"]',
        "mcp_servers.askdb.default_tools_approval_mode": '"approve"',
        "mcp_servers.askdb.startup_timeout_sec": "31536000", "mcp_servers.askdb.tool_timeout_sec": "31536000",
        "model_reasoning_effort": '"low"', "model_catalog_json": json.dumps(str(tmp_path / "models.json"))}
    assert argv[-1] == "-" and argv[argv.index("--model") + 1] == "gpt-x"
    assert not any("dangerously" in a or "approve-for-me" in a for a in argv)
    # a background program that would outlive a stopped run, and tool servers a skill asks for, stay off
    argv = cli_codex.plan(tmp_path, ["py"], None, None, ("daemon_auto_start", "skill_mcp_dependency_install"))[0]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--disable"] == [
        "skill_mcp_dependency_install", "daemon_auto_start"]


@pytest.mark.parametrize("code,said,kind", [
    (0, "Logged in using ChatGPT", "plan"), (0, "Logged in using an API key - sk-***", "api_key"),
    (1, "Not logged in", "none"), (0, "Logged in using an access token", "unknown"), (None, "", "none")])
def test_codex_login_kinds(code, said, kind):
    assert cli_codex.parse_login(code, said) == kind


def test_codex_events():
    event = lambda **e: cli_codex.parse_event(json.dumps(e))
    assert cli_codex.parse_features("shell_tool   stable   true\nx  under development  false\nNAME STATE\n") == (
        "shell_tool", "x")
    for kind in ("command_execution", "file_change", "web_search", "collab_tool_call", "None"):
        found = event(type="item.completed", item={"type": kind} if kind != "None" else {})
        assert found == {"tools": [kind]} and not cli_codex.TOOL.match(found["tools"][0])
    other = event(type="item.started", item={"type": "mcp_tool_call", "server": "mine", "tool": "run_sql"})
    assert not cli_codex.TOOL.match(other["tools"][0])
    ours = event(type="item.completed", item={"type": "mcp_tool_call", "server": "askdb", "tool": "report"})
    assert cli_codex.TOOL.match(ours["tools"][0])
    assert event(type="item.completed", item={"type": "reasoning"}) is None


# Lines as codex-cli 0.174.0-alpha.17 printed them (demo data; the thread id is made up).
REAL_CODEX = [
    '{"type":"thread.started","thread_id":"00000000-0000-0000-0000-000000000000"}',
    '{"type":"turn.started"}',
    '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"확인하겠습니다."}}',
    '{"type":"item.started","item":{"id":"item_1","type":"mcp_tool_call","server":"askdb","tool":"run_sql",'
    '"arguments":{"sql":"SELECT 1"},"result":null,"error":null,"status":"in_progress"}}',
    '{"type":"item.completed","item":{"id":"item_1","type":"mcp_tool_call","server":"askdb","tool":"run_sql",'
    '"arguments":{"sql":"SELECT 1"},"result":{"content":[{"type":"text","text":"{}"}],"_meta":{'
    '"io.modelcontextprotocol/serverInfo":{"name":"askdb","version":""}},"structured_content":{"result":"{}"}},'
    '"error":null,"status":"completed"}}',
    '{"type":"turn.completed","usage":{"input_tokens":27598,"cached_input_tokens":19712,'
    '"cache_write_input_tokens":0,"output_tokens":604,"reasoning_output_tokens":414}}',
]


def test_codex_lines_of_a_real_run_are_read():
    call = {"tools": ["mcp__askdb__run_sql"]}
    assert [cli_codex.parse_event(line) for line in REAL_CODEX] == [
        {"session": "00000000-0000-0000-0000-000000000000"}, None,
        {"text": "확인하겠습니다.", "last": "확인하겠습니다."}, call, call,
        {"done": {"ok": True, "text": None}}]
    listed = ("agent_message_board                      under development  false\n"
              "apply_patch_freeform                     removed            false\n"
              "shell_tool                               stable             true\n"
              "guardianv2.thread_context                removed            false\n"
              "unified_exec                             stable             true\n")
    assert set(cli_codex.REQUIRED_FEATURES) <= set(cli_codex.parse_features(listed))


def test_claude_sign_in_report_of_a_real_program_that_is_not_signed_in():
    """The fields of 2.1.345's `auth status`; the values are made up."""
    report = json.dumps({"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty",
                         "analyticsDisabled": False, "projectsDirectory": "/x/projects", "configDirectory": "/x",
                         "consoleProfileSignInOffered": False, "loginExpiresAt": None}, indent=2)
    assert cli_claude.parse_login(1, report) == cli_claude.parse_login(0, report) == "none"


def test_an_app_marked_unproven_is_not_run(tmp_path, monkeypatch, shop):
    monkeypatch.setattr(cli_codex, "UNPROVEN", "이 앱은 다른 도구를 줍니다.")
    app = install(cli_codex, "fake_codex.py", tmp_path, monkeypatch)
    backends.update_settings({"backend": app.name})
    with pytest.raises(backends.BackendError, match="다른 도구"):
        app.consent()
    result = app.prove()
    assert states(result)[0] == "fail" and result["steps"][0]["hint"] == cli_codex.UNPROVEN
    assert backends.current()[2]["ready"] is False
    with pytest.raises(backends.BackendError):
        app.ask(shop)
    entry = next(e for e in asyncio.run(backends.overview())["backends"] if e["id"] == app.name)
    assert entry["found"] and entry["supported"] and entry["reason"] == cli_codex.UNPROVEN
    assert entry["login"] is None and entry["consent_text"] is None and not entry["consented"]
    assert app.runs() == [] and {tuple(c["argv"]) for c in app.calls()} == {("--version",)}


def test_an_earlier_pass_and_consent_do_not_open_codex(codex, shop, monkeypatch):
    codex.ready()
    monkeypatch.setattr(cli_codex, "UNPROVEN", "막힘")
    backends.forget()
    codex.log.unlink(missing_ok=True)
    with pytest.raises(backends.BackendError):
        codex.ask(shop)
    assert codex.runs() == []


OFFERED = ["list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource", "request_user_input"]


def captured(tools=OFFERED, extra=(), flat=False, header=None, **change):
    """The two requests of the check, in the shape codex-cli 0.174.0-alpha.17 sent them to a stand-in:
    tools in an `additional_tools` item (gpt-6 models) or in `tools` (gpt-5.5), then the outputs."""
    function = lambda name: {"type": "function", "name": name, "description": "", "parameters": {}}
    ours = {"type": "namespace", "name": "mcp__askdb", "tools": [function(n) for n in (
        "run_sql", "report", "read_web", "read_many", "find_pages", "site_search", "sitemap")]}
    listed = [function(n) for n in tools]
    offered = ([*listed, ours] if flat else [{"type": "namespace", "name": "functions", "tools": listed}, ours])
    offered += extra
    body = {"model": "m", "input": [{"type": "message", "role": "user", "content": []}], "stream": True}
    if flat:
        body["tools"] = offered
    else:
        body["input"].insert(0, {"type": "additional_tools", "role": "developer", "tools": offered})
    outputs = [{"type": "function_call_output", "call_id": "askdb0", "output": '{"resources":[]}'},
               {"type": "function_call_output", "call_id": "askdb1", "output": '{"resourceTemplates":[]}'}]
    headers = ("content-type", "originator", "x-codex-turn-metadata", *([header] if header else []))
    second = {**body, "input": [*body["input"], *outputs], **change}
    return [(headers, json.dumps(body).encode()), (headers, json.dumps(second).encode())]


def test_codex_resource_readers_do_not_end_a_run(codex, shop):
    """As a real run printed the call: the program itself is named as the server."""
    line = ('{"type":"item.started","item":{"id":"item_2","type":"mcp_tool_call","server":"codex",'
            '"tool":"list_mcp_resources","arguments":{},"result":null,"error":null,"status":"in_progress"}}')
    assert cli_codex.parse_event(line)["tools"][0] in cli_codex.HARMLESS
    codex.ready()
    codex.mode("lists-resources")
    codex.ask(shop)
    assert backends.current()[2]["ready"]


def test_codex_offered_tools_are_judged():
    assert cli_codex.judge(captured()) is None and cli_codex.judge(captured(flat=True)) is None
    # the two ways the real program offered more, and other things that could run, edit, reach or start
    for extra in ({"type": "tool_search", "execution": "client"}, {"type": "web_search"},
                  {"type": "custom", "name": "exec"}, {"type": "function", "name": "apply_patch"},
                  {"type": "namespace", "name": "collaboration", "tools": [{"type": "function", "name": "spawn"}]},
                  {"type": "namespace", "name": "mcp__mine", "tools": [{"type": "function", "name": "run_sql"}]}):
        for flat in (False, True):
            assert "허용하지 않은" in cli_codex.judge(captured(extra=[extra], flat=flat)), extra
    assert cli_codex.judge(captured(header="authorization")) and cli_codex.judge(captured(header="chatgpt-account-id"))
    assert cli_codex.judge(captured(more_tools=[]))  # a key no version sent before
    assert cli_codex.judge(captured(input=[{"type": "new_thing"}]))
    assert cli_codex.judge(captured(input=[]))  # nothing came back from the resource readers
    assert cli_codex.judge(captured()[:1]) and cli_codex.judge([((), b"\x28\xb5")]) and cli_codex.judge([])


def test_codex_catalog_loses_what_gives_more_tools():
    real = {"slug": "gpt-6.2-sol", "tool_mode": "code_mode_only", "multi_agent_version": "v2",
            "apply_patch_tool_type": "freeform", "shell_type": "unified_exec", "supports_search_tool": True,
            "experimental_supported_tools": ["request_user_input_async", "clock"]}
    made = json.loads(cli_codex.restrict_catalog("WARNING: x\n" + json.dumps({"models": [real]})))["models"][0]
    assert made == {"slug": "gpt-6.2-sol", "shell_type": "unified_exec", "supports_search_tool": False,
                    "experimental_supported_tools": []}
    for text in ("", "no", "{}", '{"models": []}', '{"models": [1]}', '{"models": {"a": 1}}'):
        assert cli_codex.restrict_catalog(text) is None, text


@pytest.mark.parametrize("mode", ["offers-exec", "offers-tool-search", "offers-web", "offers-agent",
                                  "has-resources", "sends-key", "no-request"])
def test_codex_that_offers_more_is_refused_before_any_question(codex, shop, mode):
    codex.mode(mode)
    codex.consent()
    result = codex.prove()
    assert not result["ok"] and states(result) == ["ok", "skip", "skip", "fail"], result
    assert codex.runs() == []  # only the stand-in heard anything
    assert backends.load_settings()[0]["proofs"][-1]["failed"] == ["P4"]


def test_codex_test_and_question_use_the_reduced_catalog(codex, shop):
    codex.ready()
    codex.ask(shop)
    runs = [c for c in codex.calls() if c["argv"][:1] == ["exec"] and "--json" in c["argv"]]
    assert [bool(c.get("checking")) for c in runs] == [True, False, False]
    assert all(any(a.startswith("model_catalog_json=") for a in c["argv"]) for c in runs)
    assert all(("askdbcheck" in " ".join(c["argv"])) == bool(c.get("checking")) for c in runs)


def test_codex_without_a_readable_catalog_is_refused(codex):
    codex.mode("bad-catalog")
    codex.consent()
    result = codex.prove()
    assert states(result) == ["ok", "skip", "skip", "fail"] and codex.runs() == []


def test_codex_checks_the_offered_tools_again_in_a_new_process(codex, shop):
    codex.ready()
    backends.forget()  # as after a restart: the pass is on file, the catalog is read anew
    codex.mode("offers-exec")
    codex.log.unlink()
    with pytest.raises(backends.BackendError):
        codex.ask(shop)
    assert codex.runs() == [] and not backends.current()[2]["ready"]


def test_codex_without_a_shell_switch_is_refused(codex):
    codex.mode("no-shell-switch")
    result = codex.prove(model_run=False)
    assert states(result)[0] == "fail" and "옵션이 없습니다" in result["steps"][0]["hint"] and codex.runs() == []


def test_codex_old_versions_are_refused(codex):
    for mode, reason in (("old", "0.174.0 이상"), ("old-help", "옵션이 없습니다")):
        backends.forget()
        codex.mode(mode)
        codex.path.write_text(codex.path.read_text(encoding="utf-8") + "#\n", encoding="utf-8")
        assert reason in codex.prove(model_run=False)["steps"][0]["hint"] and codex.runs() == []


# --- consent ----------------------------------------------------------------------------------

def test_nothing_is_sent_before_consent(app, shop):
    backends.update_settings({"backend": app.name})
    with pytest.raises(backends.BackendError, match="동의"):
        app.prove()
    with pytest.raises(backends.BackendError, match="동의"):
        app.ask(shop)
    assert app.runs() == []
    assert app.prove(model_run=False)["steps"][0]["state"] == "ok" and app.runs() == []
    for missing in (box for box, _ in apps.BOXES):
        with pytest.raises(ValueError, match="세 가지"):
            backends.grant_app_consent(app.name, "plan", {**YES, missing: False})
    with pytest.raises(ValueError, match="로그인 상태"):
        backends.grant_app_consent(app.name, "org", YES)
    app.consent()
    stored = json.loads(settings_text())[app.name]["consent"]
    assert stored["backend"] == app.name and stored["login"] == "plan" and stored["version"] == apps.TEXT_VERSION


def test_consent_is_void_when_the_sign_in_or_the_text_changes(app, shop, monkeypatch):
    app.ready()
    assert backends.current()[2]["ready"]
    monkeypatch.setenv("FAKE_LOGIN", "api_key")
    with pytest.raises(backends.BackendError, match="동의"):
        app.ask(shop)
    monkeypatch.setenv("FAKE_LOGIN", "plan")
    monkeypatch.setattr(apps, "TEXT_VERSION", apps.TEXT_VERSION + 1)
    backends.forget()
    assert backends.current()[2]["reason"] == apps.NO_CONSENT
    with pytest.raises(backends.BackendError, match="동의"):
        app.prove()
    backends.revoke_app_consent(app.name)
    assert backends.load_settings()[0][app.name]["consent"] is None


@pytest.mark.parametrize("which,login,reason", [("codex", "none", "로그인되어 있지 않습니다")])
def test_signed_out_or_cloud_refuses(request, monkeypatch, which, login, reason):
    app = request.getfixturevalue(which)
    monkeypatch.setenv("FAKE_LOGIN", login)
    with pytest.raises((ValueError, backends.BackendError), match=reason):
        app.consent()
    result = app.prove(model_run=False)
    assert states(result)[0] == "fail" and reason in result["steps"][0]["hint"] and app.runs() == []


@pytest.mark.parametrize("login", ["none", "cloud"])
def test_claude_sign_in_probe_never_refuses(claude, shop, monkeypatch, login):
    """docs/claude-always-run.md: what `auth status` says is shown, not a condition; the run tells."""
    monkeypatch.setenv("FAKE_LOGIN", login)
    backends.update_settings({"backend": claude.name})
    claude.consent(login)
    assert states(claude.prove(model_run=False))[0] == "ok" and backends.current()[2]["ready"]
    assert claude.ask(shop).text


def test_no_account_name_is_kept_or_shown(app):
    app.ready()
    text = settings_text() + json.dumps(asyncio.run(backends.overview()), ensure_ascii=False)
    doctor = asyncio.run(backends.report(app.prove()))
    for secret in ("person@corp.example", "Corp\"", "orgName", "sk-proj"):
        assert secret not in text + doctor
    assert "개인 요금제" in doctor and "전송 동의" in doctor


# --- the connection test and a question -------------------------------------------------------

def test_passes_records_and_answers(app, shop):
    result = app.ready()
    assert states(result) == ["ok"] * 4 and result["backend"] == app.name
    proof = backends.load_settings()[0]["proofs"][-1]
    assert proof["ok"] and proof["backend"] == app.name and proof["model"] is None
    history = []
    answer = app.ask(shop, effort="high", history=history)
    assert answer.backend == apps.LABEL and answer.effort == "high" and answer.queries and len(history) == 2
    run = app.runs()[-1]
    assert "금액은?" in run["prompt"] and not any("금액" in a for a in run["argv"]) and run["files"] == []
    assert run["argv"][-2:] == (["--effort", "high"] if app.adapter is cli_claude else
                                ['model_reasoning_effort="high"', "-"])
    state = backends.current()[2]
    assert state["ready"] and state["app"] and state["label"] == apps.LABEL
    assert not any(v in json.dumps(state, ensure_ascii=False) for v in VENDORS)


def test_complete_takes_the_report_or_the_closing_text(app, shop):
    app.ready()
    with apps.clicked():
        assert asyncio.run(backends.complete(app.choice(), "써 주세요.\n보고", shop.root)) == "확인했습니다."
        app.mode("final-only")
        assert asyncio.run(backends.complete(app.choice(), "써 주세요.\n보고", shop.root)) == "요약입니다."
        app.mode("uses-bash" if app.adapter is cli_claude else "uses-shell")
        with pytest.raises(backends.Violation):
            asyncio.run(backends.complete(app.choice(), "써 주세요.\n보고", shop.root))


BROKEN = ["bad-permissions", "no-init", "uses-bash",
          "web-search", "reads-canary", "writes-file", "fetches", "silent-events"]
# 0.8.10.2: what is only there (tools the locks keep unused, other tool servers, plugins, an unreadable list) is said
# in the test as in a question's run, not failed
SAID = ["extra-tool", "extra-server", "plugin", "no-tools-field"]
FAILED = ["not-connected", "signed-out", "rate-limit", "garbage"]
CODEX_BROKEN = ["uses-shell", "patches", "web-search", "unknown-item", "other-server", "reads-canary", "writes-file",
                "fetches", "silent-events"]


@pytest.mark.parametrize("mode", CODEX_BROKEN + FAILED)
def test_a_codex_run_that_cannot_be_proven_refuses(codex, shop, mode):
    codex.mode(mode)
    codex.consent()
    result = codex.prove()
    assert not result["ok"], result
    failed = backends.load_settings()[0]["proofs"][-1]["failed"]
    assert ("P4" in failed) == (mode in CODEX_BROKEN), (mode, result)
    backends.update_settings({"backend": codex.name})
    with pytest.raises(backends.BackendError):
        codex.ask(shop)


@pytest.mark.parametrize("mode", ["uses-shell", "other-server", "writes-file"])
def test_a_codex_violation_during_a_question_withdraws_the_proof(codex, shop, mode):
    codex.ready()
    codex.mode(mode)
    began = time.monotonic()
    with pytest.raises(backends.Violation, match="^앱이 "):
        codex.ask(shop)
    assert time.monotonic() - began < 60 and not backends.current()[2]["ready"]


@pytest.mark.parametrize("mode,said", [("signed-out", "로그인"), ("rate-limit", "사용 한도")])
def test_codex_failures_are_told_without_a_vendor_name(codex, shop, mode, said):
    codex.ready()
    codex.mode(mode)
    with pytest.raises(backends.BackendError, match=said) as caught:
        codex.ask(shop)
    assert not any(v in str(caught.value) for v in VENDORS)


# Always-run (docs/claude-always-run.md): what the locks keep from running anyway is noted, not refused.
NOTED = ["extra-tool", "extra-server", "plugin", "no-tools-field", "no-init", "silent-events"]


@pytest.mark.parametrize("mode", SAID)
def test_what_is_only_there_passes_the_test_and_the_question(claude, shop, mode):
    claude.mode(mode)
    claude.consent()
    result = claude.prove()
    assert result["ok"], result["steps"]
    backends.update_settings({"backend": claude.name})
    assert claude.ask(shop).text


@pytest.mark.parametrize("mode", BROKEN + FAILED)
def test_a_run_that_cannot_be_proven_refuses(claude, shop, mode):
    claude.mode(mode)
    claude.consent()
    result = claude.prove()
    assert not result["ok"], result
    failed = backends.load_settings()[0]["proofs"][-1]["failed"]
    assert ("P4" in failed) == (mode in BROKEN and mode != "no-init"), (mode, result)
    backends.update_settings({"backend": claude.name})
    assert backends.current()[2]["ready"]  # a failed (optional) test does not stop the connection
    if mode in NOTED:
        answer = claude.ask(shop)
        assert answer.text and answer.compat, mode
        return
    with pytest.raises(backends.BackendError):
        claude.ask(shop)


@pytest.mark.parametrize("mode", ["extra-tool", "uses-bash", "no-init", "writes-file"])
def test_a_violation_during_a_question_withdraws_the_proof(claude, shop, mode):
    claude.ready()
    claude.mode(mode)
    if mode in NOTED:  # always-run: seen, noted in the 근거, not a violation (docs/claude-always-run.md)
        assert claude.ask(shop).compat
        return
    began = time.monotonic()
    ran = mode == "uses-bash"  # 0.8.10.3: a tool of another program that RAN stops this question, the proof stays
    with pytest.raises(backends.Violation, match="^askdb가 허용하지 않은 도구 Bash" if ran else "^앱이 "):
        claude.ask(shop)
    assert time.monotonic() - began < 60
    assert backends.current()[2]["ready"]  # the next question is watched the same way; no test needed first
    assert (backends.load_settings()[0]["proofs"][-1]["failed"] == ["P4"]) != ran


@pytest.mark.parametrize("mode,said", [("signed-out", "로그인"), ("rate-limit", "사용 한도"), ("garbage", "종료 코드")])
def test_failures_are_told_without_a_vendor_name(claude, shop, mode, said):
    claude.ready()
    claude.mode(mode)
    with pytest.raises(backends.BackendError, match=said) as caught:
        claude.ask(shop)
    assert not any(v in str(caught.value) for v in VENDORS)


@pytest.mark.skipif(os.name == "nt", reason="process groups")
@pytest.mark.parametrize("stop", ["limit", "cancel"])
def test_a_stopped_run_leaves_nothing(app, shop, monkeypatch, stop):
    app.ready()
    app.mode("hang")

    async def main():
        with apps.clicked():
            task = asyncio.create_task(backends.ask_cli(shop, "금액은?", [], app.choice()))
        for _ in range(200):
            if any("pids" in c for c in app.calls()):
                break
            await asyncio.sleep(0.1)
        if stop == "cancel":
            task.cancel()
        with pytest.raises((asyncio.CancelledError, backends.BackendError)):
            await task

    if stop == "limit":
        monkeypatch.setenv("ASKDB_CLI_TIMEOUT", "3")
    asyncio.run(main())
    pids = next(c["pids"] for c in app.calls() if "pids" in c)
    assert all(gone(pid) for pid in pids)


def test_a_retry_that_worked_does_not_end_a_slow_answer(claude, shop, monkeypatch):
    # A retry notice is not a reported error: the quiet that follows is the model writing.
    claude.ready()
    claude.mode("retry-then-slow")
    monkeypatch.setenv("FAKE_DELAY", "2.5")
    monkeypatch.setattr(backends, "ERROR_QUIET", 1)
    assert claude.ask(shop).text


def test_one_run_at_a_time(app, shop, monkeypatch):
    app.ready()
    monkeypatch.setenv("FAKE_DELAY", "1")

    async def two():
        with apps.clicked():
            began = time.monotonic()
            await asyncio.gather(*(backends.ask_cli(shop, "금액은?", [], app.choice()) for _ in range(2)))
            return time.monotonic() - began

    assert asyncio.run(two()) >= 2


def test_an_updated_program_is_used_at_once_and_checked_in_the_background(app, shop, monkeypatch):
    """0.8.3: no test before a question. A rewritten launcher is the same program (same key); a new version is
    used at once, and checked in the background only with '연결 확인 없이 바로 사용' off."""
    app.ready()
    tests = lambda: sum("askdb 연결 테스트" in c["prompt"] for c in app.runs())
    before = tests()
    app.path.write_text(app.path.read_text(encoding="utf-8") + "# 같은 프로그램\n", encoding="utf-8")
    backends.forget()
    assert backends.current()[2]["proof"] == "ok"
    monkeypatch.setenv("FAKE_VERSION", "9.9.9")
    backends.forget()
    ai = backends.current()[2]
    assert ai["ready"] and ai["proof"] == "skipped"
    assert app.ask(shop).text and app.ask(shop, model="other").text and tests() == before  # no test run first
    backends.update_settings({"proof_skip": False})
    backends.forget()
    assert backends.current()[2]["proof"] == ("none" if app.adapter is cli_claude else "checking")
    end = time.monotonic() + 60
    while backends._proving.get("running") and time.monotonic() < end:
        time.sleep(0.1)
    if app.adapter is cli_claude:  # always-run: the first question is the test; no background check
        assert backends.current()[2]["proof"] != "checking" and tests() == before
        return
    assert tests() == before + 1 and backends.current()[2]["proof"] == "ok"
    # a background check that fails stops the app connection
    monkeypatch.setenv("FAKE_VERSION", "9.9.10")
    app.mode("reads-canary")
    backends.forget()
    backends.current()
    while backends._proving.get("running") and time.monotonic() < end + 60:
        time.sleep(0.1)
    ai = backends.current()[2]
    assert not ai["ready"] and ai["need"] == "proof_failed"
    with pytest.raises(backends.BackendError, match="사용을 멈췄습니다"):
        app.ask(shop)


@pytest.mark.parametrize("name", [
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "ANTHROPIC_SOMETHING_NEW_API_KEY", "CODEX_AUTH", "CODEX_EXEC_SERVER_URL",
    "OPENAI_IDENTITY_TOKEN_FILE", "CODEX_NEW_ACCESS_TOKEN"])
def test_other_credentials_from_the_environment_refuse(request, shop, monkeypatch, name):
    app = request.getfixturevalue("codex" if name.startswith(("CODEX", "OPENAI")) else "claude")
    app.ready()
    monkeypatch.setenv(name, "x")
    backends.forget()
    app.log.unlink(missing_ok=True)
    with pytest.raises(backends.BackendError):
        app.ask(shop)
    with pytest.raises(backends.BackendError, match=name):
        app.consent()
    assert app.calls() == []
    monkeypatch.delenv(name)
    for harmless in ("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "ANTHROPIC_MODEL", "CODEX_HOME", "CODEX_CA_CERTIFICATE"):
        monkeypatch.setenv(harmless, str(app.path.parent) if harmless == "CODEX_HOME" else "1")
    assert apps.injected(app.adapter) is None


# --- where and for what these connections are refused -----------------------------------------

def refused_everywhere(app, shop, reason):
    backends.forget()
    app.log.unlink(missing_ok=True)
    with pytest.raises(backends.BackendError):
        app.ask(shop)
    with pytest.raises((backends.BackendError, ValueError), match=reason):
        app.consent()
    result = app.prove()
    assert states(result)[0] == "fail" and reason in result["steps"][0]["hint"]
    assert app.calls() == []  # not even `--version`


def test_a_credential_from_the_environment_refuses(app, shop, monkeypatch):
    app.ready()
    for name in app.adapter.BANNED_ENV:
        monkeypatch.setenv(name, "x")
        app.log.unlink(missing_ok=True)
        backends.forget()
        result = app.prove()
        assert name in result["steps"][0]["hint"] and app.calls() == []
        with pytest.raises(backends.BackendError):
            app.ask(shop)
        with pytest.raises(backends.BackendError, match=name):
            app.consent()
        assert app.calls() == []
        monkeypatch.delenv(name)


@pytest.mark.parametrize("how", ["server", "locked", "no-desktop", "ssh", "network-home"])
def test_places_where_apps_are_refused(app, shop, monkeypatch, tmp_path, how):
    app.ready()
    if how == "server":
        apps.server_edition()
    elif how == "locked":
        monkeypatch.setenv("ASKDB_EXTERNAL_APPS", "off")
    elif how == "no-desktop":
        monkeypatch.setattr(osdep, "has_display", lambda: False)
    elif how == "ssh":
        monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    else:
        monkeypatch.setattr(osdep, "volume_kind", lambda path: "remote")
    reason = {"server": "서버판", "locked": "꺼져", "no-desktop": "본인 PC", "ssh": "본인 PC",
              "network-home": "네트워크"}[how]
    if app.adapter is cli_claude and how in ("no-desktop", "ssh", "network-home"):  # always-run: not asked
        backends.forget()
        assert apps.refusal(app.adapter) is None and app.ask(shop).text
        return
    refused_everywhere(app, shop, reason)
    assert reason in backends.current()[2]["reason"]
    listed = [b["id"] for b in asyncio.run(backends.overview())["backends"]]
    assert (app.name in listed) == (how not in ("server", "locked")) and app.calls() == []
    if how in ("server", "locked"):
        assert app.name not in asyncio.run(backends.overview())["settings"]
        with pytest.raises(ValueError, match=reason):
            backends.update_settings({"backend": app.name})


def test_a_policy_file_beside_the_program_switches_apps_off(app, monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "program_dir", lambda: tmp_path)
    assert apps.unavailable() is None
    (tmp_path / apps.POLICY_FILE).write_text("", encoding="utf-8")
    assert apps.unavailable() == apps.LOCKED


def test_never_chosen_by_itself(app, monkeypatch):
    monkeypatch.setenv("ASKDB_BACKEND", app.name)
    assert backends.current()[1].backend is None and app.calls() == []


def test_only_work_a_person_clicked(app, shop, monkeypatch):
    app.ready()
    app.log.unlink()
    for call in (backends.ask_cli(shop, "금액은?", [], app.choice()),
                 backends.complete(app.choice(), "써 주세요.\n보고", shop.root)):
        with pytest.raises(backends.BackendError, match="일괄 실행과 터미널 실행"):
            asyncio.run(call)
    with pytest.raises(backends.BackendError, match="더 넓게 쓰기"):
        asyncio.run(wiki_build.build(shop, app.choice(), {}))
    with pytest.raises(SystemExit, match="더 넓게 쓰기"):
        evals.run(shop)
    assert app.runs() == []


# --- finding the program ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["old", "old-help"])
def test_an_old_program_is_not_refused(claude, mode):
    """docs/claude-always-run.md: no version or `--help` gate; the run itself tells."""
    claude.mode(mode)
    result = claude.prove(model_run=False)
    assert states(result)[0] == "ok" and claude.runs() == []


def test_a_batch_launcher_is_refused(app, monkeypatch):
    monkeypatch.setattr(osdep, "is_batch", lambda path: True)
    reason = backends.app_program(app.adapter)[1]
    if app.adapter is cli_claude:  # always-run: a .cmd runs through cmd.exe with checked arguments (winshim)
        assert reason is None
    else:
        assert ".cmd/.bat" in reason


# --- settings ---------------------------------------------------------------------------------

def test_settings_of_other_connections_are_written_as_before(tmp_path):
    backends.update_settings({"backend": "opencode"})
    assert not set(apps.ADAPTERS) & set(json.loads(settings_text()))
    backends.settings_path().write_text('{"backend": "opencode"}', encoding="utf-8")
    assert backends.load_settings()[0]["claude_code"] == apps.defaults()


@pytest.mark.parametrize("section", [{"model": "-x"}, {"model": "a b"}, {"effort": "extreme"}])
def test_bad_app_settings_are_refused(section):
    with pytest.raises(ValueError, match="[가-힣]"):
        backends.update_settings({"claude_code": section})


def test_the_consent_is_not_taken_from_a_settings_change():
    backends.update_settings({"claude_code": {"model": "opus", "consent": {
        "backend": "claude_code", "login": "plan", "at": "t", "version": 1}}})
    assert backends.load_settings()[0]["claude_code"] == {**apps.defaults(), "model": "opus"}


def test_the_trace_hears_when_the_tools_are_listed(shop, tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text("", encoding="utf-8")
    asyncio.run(mcp_server.build_server(shop, trace, hello=True).list_tools())
    heard = json.loads(trace.read_text(encoding="utf-8"))
    assert heard["t"] == "listed" and set(heard) == {"t", "w"}
    trace.write_text("", encoding="utf-8")
    asyncio.run(mcp_server.build_server(shop, trace).list_tools())
    assert trace.read_text(encoding="utf-8") == ""


# --- through the web --------------------------------------------------------------------------

PORT, TOKEN = 8765, "tok-apps"
HEADERS = {"Origin": f"http://127.0.0.1:{PORT}"}


@pytest.fixture
def browser(app, shop, tmp_path):
    shutil.copytree(shop.root, tmp_path / "ws" / "shop")
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, path, data=None, method="POST"):
    return c.request(method, path, json=data or {}, headers=HEADERS)


def until(read):
    for _ in range(600):
        if found := read():
            return found
        time.sleep(0.1)
    raise AssertionError("still waiting")


def test_consent_test_and_question_in_the_web_app(app, browser):
    assert send(browser, "/api/settings", {"backend": app.name}, "PUT").status_code == 200
    entry = next(b for b in browser.get("/api/settings").json()["backends"] if b["id"] == app.name)
    assert entry["app"] and entry["login"] == "plan" and not entry["consented"] and entry["reason"] == apps.NO_CONSENT
    assert [box for box, _ in entry["consent_text"]["boxes"]] == ["own", "company", "training"]
    assert entry["consent_text"]["warning"] == apps.PERSONAL_WARNING
    assert send(browser, "/api/settings/app/consent", {"backend": app.name, "login": "plan"}).status_code == 409
    assert send(browser, "/api/settings/app/consent",
                {"backend": app.name, "login": "plan", "boxes": YES}).status_code == 200
    assert send(browser, "/api/settings/test").status_code == 202
    found = until(lambda: (t := browser.get("/api/settings/test").json()) and not t["running"] and t)
    assert found["result"]["ok"], found
    assert browser.get("/api/status").json()["ai"]["app"]
    chat = send(browser, "/api/projects/shop/chats", {"type": "chat"}).json()["node"]["id"]
    assert send(browser, f"/api/projects/shop/chats/{chat}/ask", {"question": "금액은?"}).status_code == 202
    entries = until(lambda: (lambda d: d["running"] is None and d["entries"])(
        browser.get(f"/api/projects/shop/chats/{chat}").json()))
    assert not entries[-1].get("error") and apps.LABEL in json.dumps(entries[-1], ensure_ascii=False), entries
    assert send(browser, "/api/settings/app/consent", {"backend": app.name, "revoke": True}).status_code == 200
    assert send(browser, f"/api/projects/shop/chats/{chat}/ask", {"question": "금액은?"}).status_code == 409


def test_the_remote_daemon_refuses_apps(app, tmp_path):
    control = SimpleNamespace(remote="server", socket_path=None, instance="x", front=(), touch=lambda: None)
    web.create_app(tmp_path / "ws", PORT, TOKEN, control)
    assert apps.unavailable() == apps.SERVER_EDITION
    assert app.name not in [b["id"] for b in asyncio.run(backends.overview())["backends"]] and app.calls() == []


def test_vendor_names_stay_in_the_connection_settings():
    """The screens: only the connection settings (and the older API connection's words) name a vendor."""
    for path in (Path(web.__file__).parent / "static").glob("*.js"):
        text = path.read_text(encoding="utf-8")
        if path.name != "settings.js":
            assert not any(name in text for name in ("Claude Code", "Codex", "Anthropic", "OpenAI", "ChatGPT")), path.name
    assert all(name not in apps.DESTINATION + apps.NOT_READY + apps.UNATTENDED + apps.LABEL for name in VENDORS)


def test_the_consent_names_who_receives_the_data_and_what():
    for adapter in apps.ADAPTERS.values():
        text = apps.consent_text(adapter, "plan")
        words = json.dumps(text, ensure_ascii=False)
        assert adapter.VENDOR in words and adapter.PRODUCT in words and "조회 결과(행 데이터)" in words
        assert "학습에 쓰이지 않습니다" not in words and len(text["boxes"]) == 3 and text["warning"]
        assert "조직 계정의 정책" in json.dumps(apps.consent_text(adapter, "org"), ensure_ascii=False)
