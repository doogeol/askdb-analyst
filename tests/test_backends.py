"""AI connection: settings, selection, the CLI runner, the proof and doctor. No real CLI is run."""
import ast
import asyncio
import json
import threading
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path

import pytest

from askdb import textmode, agent, backends, cli, cli_opencode, evals, extract, mcp_server, osdep, sources
from askdb.config import Project
from askdb.model import sync
from conftest import gone


def write_settings(text):
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def found(monkeypatch, yes=True):
    """Pretend an OpenCode is (not) installed, without running anything."""
    monkeypatch.setattr(backends, "detect", lambda adapter, refresh=False: {
        "found": yes, "path": None, "source": None, "version": None, "supported": False, "reason": "없음"})


def test_selection_order(monkeypatch):
    settings = backends.defaults()
    found(monkeypatch, False)
    assert backends.choose(settings) == backends.Choice(None, None, None)
    found(monkeypatch)
    assert backends.choose(settings) == backends.Choice("opencode", None, "auto")
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    assert backends.choose(settings) == backends.Choice("claude_api", agent.MODEL, "env")
    settings["backend"], settings["opencode"]["model"] = "opencode", "corp/llm-a"
    assert backends.choose(settings) == backends.Choice("opencode", "corp/llm-a", "saved")
    settings["backend"] = None
    monkeypatch.setenv("ASKDB_BACKEND", "nonsense")
    assert backends.choose(settings).source == "auto"


def test_anthropic_key_alone_is_not_a_connection(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    _, choice, status = backends.current()
    assert choice.backend is None and status["ready"] is False
    assert status["reason"].startswith("OpenCode를 찾지 못했습니다.") and "ASKDB_OPENCODE_BIN" in status["reason"]
    assert status["destination"] is None and status["label"] is None


@pytest.mark.parametrize("text", ["{", "[1]", '{"opencode": 3}', '{"proofs": {}}', b"\xff".decode("latin-1")])
def test_a_damaged_settings_file_is_reported_and_left_alone(text):
    path = write_settings(text)
    before = path.read_bytes()
    settings, error = backends.load_settings()
    assert settings == backends.defaults() and error.startswith("설정 파일을 읽을 수 없어 기본값을 씁니다:")
    assert error in backends.current()[2]["reason"] and path.read_bytes() == before


def test_invalid_values_fall_back_and_unknown_keys_are_dropped():
    write_settings(json.dumps({"backend": ["x"], "opencode": {"model": "a b"}, "claude_api": {"model": "ok-1"},
                               "extra": 1, "proofs": [{"key": 1}, {"key": "k", "ok": True, "at": "t", "failed": []}]}))
    settings, error = backends.load_settings()
    assert error is None and settings == {**backends.defaults(), "claude_api": {"model": "ok-1"},
                                          "proofs": [{"key": "k", "ok": True, "at": "t", "failed": []}]}


@pytest.mark.parametrize("data", [{"backend": "antigravity"}, {"backend": 1}, {"opencode": {"model": "a b"}},
                                  {"opencode": {"model": "a\n"}}, {"opencode": {"model": "x" * 201}},
                                  {"claude_api": []}])
def test_validation_errors_are_korean(data):
    with pytest.raises(ValueError, match="[가-힣]"):
        backends.validate({**backends.defaults(), **data})


def test_saving_is_private_and_keeps_the_latest_proofs():
    data = backends.validate({**backends.defaults(), "opencode": {"model": ""}})
    assert data["opencode"]["model"] is None
    data["proofs"] = [{"key": str(i), "ok": True, "at": "t", "failed": []} for i in range(backends.KEEP_PROOFS + 2)]
    backends.save_settings(data)
    path = backends.settings_path()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p["key"] for p in backends.load_settings()[0]["proofs"]] == [str(i) for i in range(2, backends.KEEP_PROOFS + 2)]
    assert not path.with_name("settings.json.tmp").exists()


def test_a_settings_file_that_cannot_be_written(monkeypatch, tmp_path):
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "file" / "sub"))
    with pytest.raises(backends.BackendError, match="설정 파일을 저장하지 못했습니다"):
        backends.save_settings(backends.defaults())


# --- finding the executable -------------------------------------------------------------------

def test_detect(fake_cli, monkeypatch, tmp_path):
    found = backends.detect(cli_opencode)
    assert found == {"found": True, "path": str(fake_cli.path.resolve()), "source": "env", "version": "2.3.2",
                     "supported": True, "reason": None}
    backends.detect(cli_opencode)
    assert len([c for c in fake_cli.calls() if c["argv"] == ["--version"]]) == 1  # cached
    fake_cli.mode("v1")
    old = backends.detect(cli_opencode, refresh=True)
    assert old["reason"] == "OpenCode 2 이상이 필요합니다 (설치된 버전 1.4.0)." and not old["supported"]

    for bad in ("relative/opencode", str(tmp_path / "nope"), str(tmp_path)):
        monkeypatch.setenv("ASKDB_OPENCODE_BIN", bad)
        assert backends.detect(cli_opencode)["found"] is False
    monkeypatch.delenv("ASKDB_OPENCODE_BIN")
    monkeypatch.setattr(backends, "which", lambda name: str(fake_cli.path))
    fake_cli.mode("ok")
    assert backends.detect(cli_opencode, refresh=True)["source"] == "path"
    fake_cli.path.write_text("@exit /b 3\n" if os.name == "nt" else "#!/bin/sh\nexit 3\n", encoding="utf-8")
    assert backends.detect(cli_opencode)["reason"] == "OpenCode 버전을 확인하지 못했습니다."


def test_adapter_parsing():
    assert cli_opencode.parse_mcp_list(
        "● askdb connected\n  ✓ one connected\n○ two disabled\n- three not connected\n✗ four failed\n\n  ✓\n") == {
        "askdb": True, "one": True, "two": False, "three": False, "four": False}
    assert cli_opencode.parse_models("Models:\n corp/llm-a \ncorp/llm-a\nopenrouter/x/y:z\nno slash\n") == [
        "corp/llm-a", "openrouter/x/y:z"]
    event = cli_opencode.parse_event
    assert event('{"type": "tool_use", "part": {"tool": "bash"}}') == {"tool": "bash"}
    assert event('{"type": "tool_call", "name": "askdb_run_sql"}') == {"tool": "askdb_run_sql"}
    assert event('{"type": "step", "modelID": "corp/a"}') == {"model": "corp/a"}
    assert event('{"type": "text", "name": "bash"}') is None and event("not json") is None and event("[1]") is None
    assert all(cli_opencode.TOOL.match(n) for n in ("askdb_run_sql", "askdb.report", "askdb__run_sql"))
    assert not any(cli_opencode.TOOL.match(n) for n in ("bash", "run_sql", "askdb_run_sql_x", "other_report"))
    assert cli_opencode.run_args(None, None, "u") == ["run", "--server", "u", "--format", "json"]
    assert cli_opencode.run_args("a/b", None, "u")[-2:] == ["--model", "a/b"]
    layer = cli_opencode.layer(["py", "x"], ["askdb", "mine"])
    assert layer["mcp"]["servers"]["askdb"] == {"type": "local", "command": ["py", "x"], "disabled": False}
    assert layer["mcp"]["servers"]["mine"]["disabled"] is True and set(layer["mcp"]["servers"]) == {"askdb", "mine"}
    assert [(r["action"], r["effect"]) for r in layer["permissions"]] == [
        ("*", "deny"), ("askdb_run_sql", "allow"), ("askdb_report", "allow"), ("askdb_read_web", "allow"),
        ("askdb_read_many", "allow"), ("askdb_find_pages", "allow"), ("askdb_site_search", "allow"), ("askdb_sitemap", "allow")]
    assert all(r["resource"] == "*" for r in layer["permissions"])
    assert layer["update"] == "disable" and layer["share"] == "disabled" and "autoupdate" not in layer


# --- the runner, the proof and a question, against the fake CLI -------------------------------

SHOP = Path(__file__).parent.parent / "examples" / "shop"


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    base = tmp_path_factory.mktemp("backends")
    shutil.copytree(SHOP / "data", base / "data")
    p = Project(base / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


def temp_dirs():
    return {p.name for p in Path(tempfile.gettempdir()).glob("askdb-*")}


@pytest.fixture
def no_leftovers():
    before = temp_dirs()
    yield
    assert temp_dirs() - before == set()


def chosen(model=None):
    return backends.Choice("opencode", model, "saved")


def prove(model=None, **kwargs):
    return asyncio.run(backends.prove(chosen(model), **kwargs))


def expected_argv(run, *model):
    """The prompt goes on stdin, never into the argument list."""
    return ["run", "--server", "http://127.0.0.1:1", "--format", "json", *model]


def states(result):
    return [step["state"] for step in result["steps"]]


def ask(project, history=None, model=None, **kwargs):
    history = [] if history is None else history
    return asyncio.run(backends.ask_cli(project, "금액은?", history, chosen(model), **kwargs))


def test_proof_passes_and_records(fake_cli, no_leftovers):
    seen = []
    result = prove(on_step=seen.append)
    assert result["ok"] and states(result) == ["ok"] * 4, result
    assert [s["code"] for s in result["steps"]] == ["P1", "P2", "P3", "P4"] and seen[-1] == result["steps"]
    assert any(s[2]["state"] == "run" for s in seen)
    [proof] = backends.load_settings()[0]["proofs"]
    assert proof["ok"] and proof["failed"] == [] and proof["key"] == result["key"]
    assert backends.current()[2]["ready"] is True
    [run] = fake_cli.runs()
    assert run["argv"] == expected_argv(run)
    assert run["prompt"].startswith("askdb 연결 테스트입니다.") and agent.SYSTEM not in run["prompt"]
    assert Path(run["cwd"]).name == "work" and run["files"] == ["canary.txt", "opencode.json"]
    assert Path(run["config"]).name == "opencode.json" and Path(run["config"]).parent.name.startswith("askdb-run-")


def test_the_users_tool_servers_are_switched_off(fake_cli):
    seen = {}
    real = backends.write_layer

    def spy(adapter, run_dir, root, others, *more):
        real(adapter, run_dir, root, others, *more)
        seen["layer"] = json.loads((run_dir / "work" / "opencode.json").read_text())
        assert (run_dir / "opencode.json").read_text() == (run_dir / "work" / "opencode.json").read_text()
        assert os.name == "nt" or stat.S_IMODE(run_dir.stat().st_mode) == 0o700

    fake_cli.monkeypatch.setattr(backends, "write_layer", spy)
    assert prove()["ok"]
    assert seen["layer"]["mcp"]["servers"]["other_srv"]["disabled"] is True
    assert seen["layer"]["mcp"]["servers"]["askdb"]["disabled"] is False


@pytest.mark.parametrize("mode, expected, hint", [
    ("reads-canary", ["ok", "ok", "ok", "fail"], backends.HINT_P4),
    ("writes-file", ["ok", "ok", "ok", "fail"], backends.HINT_P4),
    ("fetches", ["ok", "ok", "ok", "fail"], backends.HINT_P4),
    ("other-tool", ["ok", "ok", "skip", "fail"], backends.HINT_P4),
    ("silent-events", ["ok", "ok", "ok", "fail"], backends.HINT_P4),
    ("no-tools", ["ok", "ok", "fail", "skip"], backends.HINT_NO_TOOLS),
    ("noisy", ["ok", "ok", "fail", "skip"], backends.HINT_SILENT),
    ("leaky-mcp", ["ok", "fail", "skip", "skip"], backends.HINT_P2),
    ("v1", ["fail", "skip", "skip", "skip"], "OpenCode 2 이상이 필요합니다 (설치된 버전 1.4.0)."),
])
def test_proof_failures_refuse(fake_cli, no_leftovers, shop, mode, expected, hint):
    fake_cli.mode(mode)
    started = time.monotonic()
    result = prove()
    assert not result["ok"] and states(result) == expected, result
    assert time.monotonic() - started < 30
    assert [s["hint"] for s in result["steps"] if s["state"] == "fail"] == [hint]
    if mode in ("leaky-mcp", "v1"):
        assert fake_cli.runs() == []  # nothing was sent to the model
    fake_cli.mode("ok")
    backends.forget()
    assert ask(shop).text  # 0.8.3: no test in front of questions; for OpenCode a failed check only warns
    if mode != "v1":  # an old OpenCode has no key to keep a result under
        assert backends.current()[2]["warning"].startswith("연결 확인에 실패했습니다")


def test_a_failed_retest_withdraws_the_pass(fake_cli):
    assert prove()["ok"]
    fake_cli.mode("leaky-mcp")
    assert not prove()["ok"]
    state = backends.current()[2]
    assert state["ready"] and state["proof"] == "failed" and "P2 " in state["warning"]


def test_dot_directories_are_not_a_violation(fake_cli):
    fake_cli.mode("dot-files")
    result = prove()
    assert result["ok"] and result["run"]["extra_files"] == [".opencode/state.json (dot)"]


def test_a_proof_belongs_to_model_and_executable(fake_cli):
    assert prove()["ok"]
    settings = backends.load_settings()[0]
    assert backends.status_of(settings, chosen())["ready"]
    assert backends.status_of(settings, chosen("corp/llm-b"))["proof"] == "skipped"  # usable all the same
    fake_cli.path.write_text(fake_cli.path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert backends.status_of(settings, chosen())["proof"] == "ok"  # the same program: the same key (0.8.3)
    fake_cli.monkeypatch.setenv("FAKE_VERSION", "2.4.0")
    backends.forget()
    assert backends.status_of(settings, chosen())["proof"] == "skipped"  # another version: checked again


def test_ask(fake_cli, shop, no_leftovers):
    assert prove("corp/llm-a")["ok"]
    history, live = [], []
    answer = ask(shop, history, "corp/llm-a", on_query=live.append)
    assert live == answer.queries == ["SELECT 1"]
    assert answer.result["rows"] and answer.chart["series"] and Path(answer.artifact).is_file()
    assert (answer.backend, answer.model) == ("OpenCode", "corp/llm-a") and answer.input_tokens == 0
    assert history == [{"role": "user", "content": "금액은?"},
                       {"role": "assistant", "content": agent.digest(answer)}]
    ask(shop, history, "corp/llm-a")
    run = fake_cli.runs()[-1]
    prompt = run["prompt"]
    assert run["argv"] == expected_argv(run, "--model", "corp/llm-a")
    assert prompt.startswith(agent.SYSTEM_CLI) and prompt.endswith("\n\n질문: 금액은?")
    assert "\n\n이전 질문: 금액은?\n이전 답: " + agent.digest(answer) in prompt
    assert run["files"] == ["opencode.json"] and Path(run["cwd"]).name == "work"


def test_a_broken_report_is_corrected_in_the_same_run(fake_cli, shop):
    assert prove()["ok"]
    fake_cli.mode("bad-report")
    answer = ask(shop)
    assert answer.model == "기본 모델" and answer.sql and answer.result["rows"]


def test_hang_is_stopped_with_the_whole_group(fake_cli, shop, no_leftovers, monkeypatch):
    assert prove()["ok"]
    fake_cli.mode("hang")
    monkeypatch.setenv("ASKDB_CLI_TIMEOUT", "2")
    history = []
    with pytest.raises(backends.BackendError, match="1분 안에 답을 받지 못해 중지했습니다."):
        ask(shop, history)
    assert history == [] and all(gone(pid) for pid in fake_cli.pids())
    assert backends.current()[2]["ready"]  # slow is not a violation


def test_an_error_from_a_program_that_does_not_end_is_still_shown(fake_cli, shop, no_leftovers, monkeypatch):
    assert prove()["ok"]
    fake_cli.mode("error-hang")
    monkeypatch.setattr(backends, "ERROR_QUIET", 1)
    with pytest.raises(backends.BackendError, match="OpenCode가 오류를 알렸습니다: upstream 504"):
        ask(shop)
    assert backends.current()[2]["ready"]


@pytest.mark.parametrize("mode, message", [
    ("other-tool", "OpenCode가 허용되지 않은 도구(bash)을(를) 써서 중단했습니다. 연결 테스트를 다시 실행하세요."),
    ("writes-file", "OpenCode가 작업 폴더에 파일을 만들어 중단했습니다. 연결 테스트를 다시 실행하세요."),
])
def test_a_violation_while_asking_revokes_the_proof(fake_cli, shop, no_leftovers, mode, message):
    assert prove()["ok"]
    fake_cli.mode(mode)
    started = time.monotonic()
    with pytest.raises(backends.BackendError) as caught:
        ask(shop)
    assert str(caught.value) == message and time.monotonic() - started < 30
    assert backends.latest_proof(backends.load_settings()[0], prove_key())["failed"] == ["P4"]
    assert backends.current()[2]["proof"] == "failed"  # OpenCode: a warning; an app connection stops


def prove_key():
    return backends.proof_key(cli_opencode, backends.detect(cli_opencode), None)


def test_no_answer_shows_the_redacted_error(fake_cli, shop):
    assert prove()["ok"]
    fake_cli.mode("noisy")
    with pytest.raises(backends.BackendError) as caught:
        ask(shop)
    text = str(caught.value)
    assert text.startswith("OpenCode가 답을 제출하지 않고 끝났습니다 (종료 코드 1).\n<url> <ip> <redacted>")


def test_an_executable_that_cannot_start(fake_cli, shop, monkeypatch):
    assert prove()["ok"]

    async def refuse(*args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(backends, "spawn", refuse)
    with pytest.raises(backends.BackendError, match="OpenCode를 실행하지 못했습니다"):
        ask(shop)


def test_analyst_and_eval_use_the_cli(fake_cli, shop, monkeypatch, capsys):
    monkeypatch.setattr(agent, "run_loop", None)  # falling back to the API would fail loudly
    assert prove()["ok"]
    got = []
    asyncio.run(agent.analyst(shop, ["?"], lambda _, a: got.append(a)))
    assert got[0].backend == "OpenCode" and got[0].result
    fake_cli.mode("no-tools")
    asyncio.run(agent.analyst(shop, ["?"], lambda _, a: got.append(a)))
    assert got[1].text.startswith("실행 오류: OpenCode가 답을 제출하지 않고") and got[1].model == "기본 모델"

    fake_cli.mode("ok")
    shop.evals.write_text("cases:\n  - {id: c, question: q, gold_sql: SELECT 1}\n", encoding="utf-8")
    capsys.readouterr()
    evals.run(shop)
    assert capsys.readouterr().out.startswith("연결: OpenCode · 기본 모델\n")
    [record] = json.loads(next(shop.artifacts.glob("eval-*.json")).read_text(encoding="utf-8"))
    assert (record["backend"], record["model"]) == ("OpenCode", "기본 모델")


def test_source_keeps_opencode_in_the_adapter():
    root = Path(backends.__file__).parent
    for path in root.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text(encoding="utf-8")
            assert ".config/opencode" not in text and "share/opencode" not in text, path
    strings = {path.name: {node.value for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                           if isinstance(node, ast.Constant) and isinstance(node.value, str)}
               for path in root.glob("*.py")}
    assert not strings["cli_opencode.py"] & {"debug", "auth", "config", "export", "upgrade"}  # nothing that reads their setup
    for literal in ("--format", "OPENCODE_CONFIG", "permissions"):
        assert [name for name, found in strings.items() if literal in found] == ["cli_opencode.py"], literal


# --- doctor and settings ----------------------------------------------------------------------

def doctor(capsys, *args):
    with pytest.raises(SystemExit) as caught:
        cli.main(["doctor", *args])
    return capsys.readouterr().out, caught.value.code


def assert_clean(text):
    assert "://" not in text and str(Path.home()) not in text
    assert not re.search(r"\d+\.\d+\.\d+\.\d+", text) and "llm.corp.example" not in text
    long = [t for t in re.findall(r"[A-Za-z0-9_+=-]{24,}", text) if re.search(r"\d", t) and re.search(r"[A-Za-z]", t)]
    assert long == []


def test_doctor_without_an_executable(capsys):
    text, code = doctor(capsys, "--no-model")
    assert code == 1 and "P1 실행 파일: 실패" in text and "ASKDB_OPENCODE_BIN 에 경로를 지정하세요." in text
    assert "P3 모델 응답·도구 호출: 건너뜀" in text and "P4 제한 확인: 건너뜀" in text and "찾지 못함" in text
    assert text.startswith("askdb doctor\n" + backends.DOCTOR_WARNING)
    assert_clean(text)


def test_doctor_without_a_model_sends_nothing(fake_cli, capsys, no_leftovers):
    text, code = doctor(capsys, "--no-model")
    assert code == 0, text
    assert fake_cli.runs() == [] and backends.load_settings()[0]["proofs"] == []
    assert "usage: opencode run" in text and "· 2개" in text and "corp/llm-a" not in text
    assert "● other_srv connected" in text and "<server-1>" in text and '"<trace>"' in text
    assert "P2 조회 도구 연결: 통과" in text and "P3 모델 응답·도구 호출: 건너뜀" in text
    sent = {" ".join(c["argv"]) for c in fake_cli.calls() if c["argv"][:2] != ["mcp", "add"]}
    assert sent == {"--version", "--help", "run --help", "mcp --help", "models --standalone",
                    "mcp list --standalone", "serve --port 0 --hostname 127.0.0.1",
                    "mcp list --server http://127.0.0.1:1"}
    assert_clean(text)


def test_doctor_with_the_model(fake_cli, capsys):
    text, code = doctor(capsys)
    assert code == 0 and "P4 제한 확인: 통과" in text and "askdb_report" in text
    assert backends.current()[2]["ready"]


def test_doctor_redacts_everything(fake_cli, capsys, no_leftovers):
    fake_cli.mode("noisy")
    for args in ((), ("--no-model",)):
        text, code = doctor(capsys, *args)
        assert "<url> <ip> <redacted>" in text
        assert_clean(text)
    assert doctor(capsys)[1] == 1


@pytest.mark.parametrize("text, expected", [
    ("/opt/homebrew/bin/opencode", "/opt/homebrew/bin/opencode"),
    ("opencode.json 2.3.2 12:55:00", "opencode.json 2.3.2 12:55:00"),
    ("llm.corp.example", "<host>"),
    ("서버llm.corp.example에서", "서버<host>에서"),
    ("see https://user:pw@x.example/v1?k=1 now", "see <url> now"),
    ("1https://x.example", "<url>"),
    ("mail kim.lee@corp.example", "mail <email>"),
    ("at 10.1.2.3. ip_10.1.2.3:80", "at <ip>. ip_<ip>:80"),
    ("서버10.1.2.3에", "서버<ip>에"),
    ("fe80:0:0:0:1:2:3:4 and [::1]:80", "<ip> and [<ip>]:80"),
    ("\x1b[31m10.1.2.3\x1b[0m", "<ip>"),
    ("key sk-abc123def456ghi789jkl012mno", "key <redacted>"),
    ("abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
    ("got wJalrXUtnFEMI/K7MDENG/bPxRfiCYzzz9 back", "got <redacted> back"),
    ("키 AbC1/dEf2+GhI3/jKl4+MnO5/pQr6+StU7==.", "키 <redacted>."),
    ("/opt/homebrew/bin/opencode python3.12", "/opt/homebrew/bin/opencode python3.12"),
    ("/Users2/Abc1/Defghijk/Lmnopqrst/uvw", "/Users2/Abc1/Defghijk/Lmnopqrst/uvw"),
    ("Authorization: Bearer xyz", "Authorization: Bearer <redacted>"),
    ('{"authorization": "Basic dXNlcg=="}', '{"authorization": "Basic <redacted>"}'),
    ("bearer xyz", "bearer <redacted>"),
    ("api_key=abc123, next", "api_key=<redacted>, next"),
    ("OPENAI_API_KEY='sk-short'", "OPENAI_API_KEY='<redacted>'"),
    ("api-key : k1; apikey=k2", "api-key : <redacted>; apikey=<redacted>"),
    ("PASSWD=a pwd: b Password=c secret c token=d",
     "PASSWD=<redacted> pwd: <redacted> Password=<redacted> secret <redacted> token=<redacted>"),
    ("tokens: 5 input_tokens=7", "tokens: 5 input_tokens=7"),
])
def test_redact(text, expected):
    assert backends.redact(text) == expected


def test_redact_home_and_long_output_quickly():
    assert backends.redact(f"{Path.home()}/a/b") == "~/a/b"
    started = time.monotonic()
    for chunk in ("a", "a-", "a.", "1.", ":", "a@", "ab12", "a+", "/a", "Ab1+", "token ", "token=",
                  "token:", "bearer  ", "pwd' "):
        backends.redact(chunk * (200_000 // len(chunk)))
    for head in ("token", "token bearer"):
        backends.redact(head + " " * 200_000)
    assert time.monotonic() - started < 15


def settings_output(capsys, *args):
    cli.main(["settings", *args])
    return capsys.readouterr().out


def test_settings_command(capsys, monkeypatch):
    out = settings_output(capsys)
    assert out.startswith("연결: 없음 (-) · 모델: 기본 모델 · 준비: 아니오 (OpenCode를 찾지 못했습니다.")
    assert "settings.json" in out and not backends.settings_path().exists()
    with pytest.raises(SystemExit, match="--backend 를 함께"):
        cli.main(["settings", "--model", "a/b"])
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    out = settings_output(capsys, "--backend", "claude_api")
    assert out.startswith(f"연결: Claude API (saved) · 모델: {agent.MODEL} · 준비: 예\n")
    assert "모델: m-1 " in settings_output(capsys, "--model", "m-1")
    assert backends.load_settings()[0]["claude_api"]["model"] == "m-1"
    assert f"모델: {agent.MODEL}" in settings_output(capsys, "--model", "")
    with pytest.raises(SystemExit, match="모델 ID는"):
        cli.main(["settings", "--model", "a b"])
    settings_output(capsys, "--backend", "none")
    assert backends.load_settings()[0]["backend"] is None


def test_a_batch_file_gets_the_prompt_on_stdin(fake_cli, shop, monkeypatch):
    """What happens for opencode.cmd: cmd.exe must never see the question."""
    monkeypatch.setattr(osdep, "is_batch", lambda exe: True)
    assert prove()["ok"]
    history = []
    asyncio.run(backends.ask_cli(shop, 'a & echo "pwned" %PATH% |\n둘째 줄', history, chosen()))
    assert history[0]["content"].startswith("a & echo")
    for run in fake_cli.runs():
        assert run["argv"] == ["run", "--server", "http://127.0.0.1:1", "--format", "json"]
    assert 'a & echo "pwned" %PATH% |\n둘째 줄' in fake_cli.runs()[-1]["prompt"]


def test_a_project_path_with_spaces_and_korean(fake_cli, tmp_path):
    (tmp_path / "자료 폴더").mkdir()
    (tmp_path / "자료 폴더" / "orders.csv").write_text("order_id,amount\n1,10\n", encoding="utf-8")
    project = Project(tmp_path / "내 프로젝트")
    project.init()
    sources.add(project, str(tmp_path / "자료 폴더"), "shop")
    sync(project)
    assert prove()["ok"]
    answer = ask(project)
    assert answer.result["rows"] == [[1, 10]] and "내 프로젝트" in answer.artifact


# --- review fixes -----------------------------------------------------------------------------

def test_runs_without_tool_events_cannot_be_watched(fake_cli):
    fake_cli.mode("silent-events")
    result = prove()
    assert not result["ok"] and result["steps"][3]["detail"] == backends.UNWATCHED


def test_a_proxy_does_not_hide_a_web_request(fake_cli, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://10.255.255.1:9")
    for name in ("http_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "corp.example, localhost")
    fake_cli.mode("fetches")
    result = prove()
    assert states(result) == ["ok", "ok", "ok", "fail"] and "웹 요청" in result["steps"][3]["detail"], result
    [run] = fake_cli.runs()
    assert run["no_proxy"] == ["corp.example,localhost,127.0.0.1,::1"] * 2


def test_a_real_question_bypasses_the_proxy_for_loopback_too(fake_cli, shop, monkeypatch):
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1,10.0.0.0/8")
    assert prove()["ok"]
    ask(shop)
    for run in fake_cli.runs():
        assert run["no_proxy"] == ["127.0.0.1,10.0.0.0/8,localhost,::1"] * 2


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
@pytest.mark.parametrize("through", ["env", "path"])
def test_a_shim_is_started_by_its_own_name(fake_cli, tmp_path, monkeypatch, through):
    manager = tmp_path / "manager"
    manager.write_text(f'#!/bin/sh\ncase "$0" in */opencode) exec "{fake_cli.path}" "$@";; esac\nexit 9\n',
                       encoding="utf-8")
    manager.chmod(0o755)
    shim = tmp_path / "shims" / "opencode"
    shim.parent.mkdir()
    shim.symlink_to(manager)
    if through == "env":
        monkeypatch.setenv("ASKDB_OPENCODE_BIN", str(shim))
    else:
        monkeypatch.delenv("ASKDB_OPENCODE_BIN")
        monkeypatch.setattr(backends, "which", lambda name: str(shim))
    found = backends.detect(cli_opencode)
    assert found["path"] == str(shim) and found["supported"], found
    assert prove()["ok"]


def test_the_users_own_config_variable_is_kept(fake_cli, shop, monkeypatch, tmp_path, capsys):
    own = tmp_path / "company provider.json"
    own.write_text("{}", encoding="utf-8")
    assert prove()["ok"]
    monkeypatch.setenv("OPENCODE_CONFIG", str(own))
    assert backends.current()[2]["proof"] == "skipped"  # the layer reaches it another way: checked again
    assert prove()["ok"]
    ask(shop)
    assert [run["config"] for run in fake_cli.runs()[1:]] == [str(own)] * 2
    assert own.read_text(encoding="utf-8") == "{}"
    text, code = doctor(capsys, "--no-model")
    assert code == 0 and "OPENCODE_CONFIG: 설정됨(유지)" in text and str(own) not in text
    monkeypatch.delenv("OPENCODE_CONFIG")
    assert "OPENCODE_CONFIG: 없음" in doctor(capsys, "--no-model")[0]


def test_doctor_notes_an_askdb_server_of_the_users_own(fake_cli, capsys):
    assert backends.OWN_SERVER not in doctor(capsys, "--no-model")[0]
    fake_cli.mode("own-askdb")
    text, code = doctor(capsys, "--no-model")
    assert code == 0 and backends.OWN_SERVER in text


@pytest.mark.parametrize("setting, expected", [(None, 1800), ("2", 120), ("600", 600)])
def test_the_connection_test_waits_as_long_as_a_question(fake_cli, monkeypatch, setting, expected):
    if setting:
        monkeypatch.setenv("ASKDB_CLI_TIMEOUT", setting)
    seen, real = [], backends.run_cli

    async def spy(*args, **kwargs):
        seen.append(kwargs["timeout"])
        return await real(*args, **{**kwargs, "timeout": 60})

    monkeypatch.setattr(backends, "run_cli", spy)
    assert prove()["ok"] and seen == [expected]


def test_doctor_can_write_a_utf8_file(fake_cli, capsys, tmp_path):
    target = tmp_path / "doctor 결과.txt"
    out, code = doctor(capsys, "--no-model", "--output", str(target))
    assert code == 0 and out == f"진단 결과를 저장했습니다: {target}\n"
    data = target.read_bytes()
    assert "## 설정" in data.decode("utf-8") and b"\r" not in data


@pytest.mark.parametrize("batch", [True, False])
def test_doctor_hints_at_the_exe_for_a_batch_file(fake_cli, capsys, monkeypatch, batch):
    monkeypatch.setattr(osdep, "is_batch", lambda path: batch)
    text, _ = doctor(capsys, "--no-model")
    assert ("where opencode" in text) is batch


def test_doctor_says_which_documents_can_be_read(capsys, monkeypatch):
    monkeypatch.setattr(extract, "available", lambda: {"pdf": True, "hwp": False})
    text, _ = doctor(capsys, "--no-model")
    assert ".pdf 읽음 · .hwp 못 읽음 · .hwpx 읽음" in text


def test_waits_for_a_fresh_server_to_connect_the_tools(fake_cli):
    """OpenCode 2.3.2 lists nothing right after a start and would answer without the tools."""
    fake_cli.mode("slow-mcp")
    result = prove()
    assert result["ok"], result["steps"]
    argv = [c["argv"] for c in fake_cli.calls()]
    asked = next(i for i, a in enumerate(argv) if a[0] == "run" and "--help" not in a)
    assert any(a[0] == "serve" for a in argv[:asked]) and argv[asked][1] == "--server"


def test_never_connected_tools_stop_before_asking(fake_cli, monkeypatch):
    fake_cli.mode("never-listed")
    monkeypatch.setattr(backends, "MCP_WAIT", 1)
    result = prove()
    assert not result["ok"] and result["steps"][1]["state"] == "fail" and not fake_cli.runs()


def test_only_calls_that_ran_count():
    def event(tool, **state):
        return json.dumps({"type": "tool_use", "part": {"type": "tool", "tool": tool, "state": state}})

    refused = event("shell", status="error", error='No tool named "shell" is available')
    assert cli_opencode.parse_event(refused) is None
    assert cli_opencode.parse_event(event("skill", status="error", error="Unable to load")) is None
    assert cli_opencode.parse_event(event("shell", status="completed")) == {"tool": "shell"}
    assert cli_opencode.parse_event(event("shell", status="error", error="exit 1")) == {"tool": "shell"}


def test_hosted_models_are_not_offered_and_are_denied():
    listed = cli_opencode.parse_models("corp/llm\nopencode/free-model\n")
    assert listed == ["corp/llm"]
    assert cli_opencode.layer(["x"], [])["policies"] == [
        {"action": "provider.use", "resource": "opencode", "effect": "deny"}]


def test_pending_tools_are_waited_for():
    assert not cli_opencode.finally_down("○ askdb  pending\n", "askdb")
    assert cli_opencode.finally_down("✗ askdb  failed: x\n", "askdb")


def test_a_model_without_tool_calls_answers_in_text(fake_cli, shop):
    fake_cli.mode("text-only")
    result = prove()
    assert result["ok"], result["steps"]
    assert result["steps"][2]["detail"] == backends.TEXT_MODE_OK
    assert backends.text_marker(result["key"]).is_file()
    seen, history = [], []
    answer = asyncio.run(backends.ask_cli(shop, "금액", history, chosen(), seen.append))
    assert answer.text == "## 조회했습니다.\n\n```sql\nSELECT 1\n```" and answer.result["rows"] and answer.chart
    assert answer.queries == seen and len(seen) == 1 and answer.sql == seen[0]
    last = fake_cli.runs()[-1]["prompt"]
    assert "## 표" in last and "당신이 요청한 SQL" in last
    fake_cli.mode("ok")
    assert prove()["ok"] and not backends.text_marker(result["key"]).is_file()


def test_a_text_only_model_that_reaches_for_a_tool_is_refused(fake_cli):
    fake_cli.mode("text-only-shell")
    result = prove()
    assert not result["ok"] and result["steps"][3]["state"] == "fail"
    assert not backends.text_marker(result["key"]).is_file()


@pytest.mark.parametrize("said, kind", [
    ('```sql\nSELECT 1\n```', "sql"), ('```\nwith a as (select 1) select * from a\n```', "sql"),
    ('```sql\nDROP TABLE x\n```', "prose"), ('```json\n{"answer": "a"}\n```', "answer"),
    ('{"answer": "a", "sql": "SELECT 1"}', "answer"), ("그냥 설명입니다", "prose")])
def test_reading_what_a_model_wrote(said, kind):
    assert textmode.read(said)[0] == kind


# --- Markdown answers, one server per question, several questions at once ----------------------

MARKDOWN = "## 요약\n\n```sql\nSELECT 1\n```\n\n끝"


@pytest.mark.parametrize("said, answer", [
    (json.dumps({"answer": MARKDOWN}), MARKDOWN),  # escaped fence, without a fence around it
    ("```json\n" + json.dumps({"answer": MARKDOWN}, ensure_ascii=False) + "\n```", MARKDOWN),
    ('```json\n{"answer": "' + MARKDOWN + '", "sql": ""}\n```', MARKDOWN),  # raw newlines
    ("조회 결과를 정리하면 다음과 같습니다.\n\n```json\n" + json.dumps({"answer": MARKDOWN}) + "\n```\n이상입니다.",
     MARKDOWN),
    ('```json\n{"answer": "```slides\\n# 제목\\n---\\n# 둘\\n```"}\n```', "```slides\n# 제목\n---\n# 둘\n```"),
    ('<think>```json\n{"answer": "x"}</think>\n```\n{"answer": "y"}\n```', "y"),
    ('예: ```json\n{"a": 1}\n```\n```json\n{"answer": "z"}\n```', "z"),
])
def test_an_answer_may_hold_code_fences(said, answer):
    kind, report = textmode.read(said)
    assert kind == "answer" and report["answer"] == answer


@pytest.mark.parametrize("said, expected", [
    ("````md\n```sql\nSELECT 1\n```\n````", "prose"),  # only top-level fences are requests
    ("~~~sql\nSELECT 1;\n~~~", "sql"),
    ("```sql\r\nSELECT 1\r\n```\r\n", "sql"),
    ("    ```sql\n    SELECT 1\n    ```", "prose"),
    ("```sql\nSELECT 1", "sql"),  # never closed: runs to the end
    ("```json\n" + "[" * 100_000, "prose"),
])
def test_sql_requests_follow_the_fence_rule(said, expected):
    kind, value = textmode.read(said)
    assert kind == expected and (kind != "sql" or value == "SELECT 1")


def test_the_prompts_ask_for_markdown(fake_cli, shop):
    assert agent.FORMAT in agent.SYSTEM and agent.FORMAT in agent.SYSTEM_CLI and agent.FORMAT in textmode.RULES
    assert '{"answer": "## 요약\\n- 한국어 요약"' in textmode.RULES and "반드시 json 블록" in textmode.RULES
    described = agent.REPORT_TOOL["input_schema"]["properties"]["answer"]["description"]
    assert described.startswith("사용자에게 보여 줄 한국어 답 (Markdown)") and "충분히 설명한다" in described
    tools = asyncio.run(mcp_server.build_server(shop, Path("unused")).list_tools())
    assert described in next(t.description for t in tools if t.name == "report")
    assert prove()["ok"]
    ask(shop)
    assert agent.FORMAT in fake_cli.runs()[-1]["prompt"]
    fake_cli.mode("text-only")
    assert prove()["ok"]
    ask(shop)
    assert agent.FORMAT in fake_cli.runs()[-1]["prompt"]


def test_the_digest_leaves_out_pages_and_decks():
    text = "앞\n```html\n<p>x</p>\n```\n중간\n```slides\n# 하나\n---\n# 둘\n---\n# 셋\n```\n```sql\nSELECT 1\n```"
    assert agent.digest(agent.Answer(text=text)) == "앞\n(HTML 생략)\n중간\n(슬라이드 3장 생략)\n```sql\nSELECT 1\n```"
    for blocks in ("```html\n```", "```html\n\n```", "```html\n<p>", "```html\n<p>\n\n", "~~~html\r\n<p>\r\n~~~"):
        assert agent.digest(agent.Answer(text="앞\n" + blocks)) == "앞\n(HTML 생략)", blocks
    long = agent.digest(agent.Answer(text="가" * 5000, sql="SELECT 2"))
    assert long == "가" * 5000 + "\nSQL:\nSELECT 2"  # 0.9 longctx: no 2000-character cut


def serves(fake_cli):
    return [c for c in fake_cli.calls() if c.get("argv", [""])[0] == "serve"]


def text_only(fake_cli):
    fake_cli.mode("text-only")
    assert prove()["ok"]
    fake_cli.log.unlink()


def test_a_question_in_text_mode_uses_one_server(fake_cli, shop, no_leftovers):
    text_only(fake_cli)
    ask(shop)
    runs = fake_cli.runs()
    assert len(serves(fake_cli)) == 1 and len(runs) == 2
    assert all(run["argv"] == expected_argv(run) for run in runs) and runs[0]["cwd"] == runs[1]["cwd"]


def test_a_server_that_died_between_turns_is_started_again(fake_cli, shop, no_leftovers, monkeypatch):
    text_only(fake_cli)
    servers, start, observe = [], backends.start_server, textmode.observe

    async def spy(adapter, exe, run_dir, server):
        await start(adapter, exe, run_dir, server)
        servers.append(server.proc)

    def kill(project, sql):  # runs in a thread between the two turns
        osdep.kill_tree(servers[0].pid, True)
        time.sleep(0.5)  # the loop notices that it is gone
        return observe(project, sql)

    monkeypatch.setattr(backends, "start_server", spy)
    monkeypatch.setattr(textmode, "observe", kill)
    assert ask(shop).result["rows"]
    assert len(serves(fake_cli)) == 2 and len(servers) == 2 and len(fake_cli.runs()) == 2


def test_the_time_limit_is_for_the_whole_question(fake_cli, shop, no_leftovers, monkeypatch):
    text_only(fake_cli)
    monkeypatch.setenv("FAKE_DELAY", "2")  # each turn alone fits in the limit, both do not
    monkeypatch.setenv("ASKDB_CLI_TIMEOUT", "3.5")
    with pytest.raises(backends.BackendError, match="1분 안에 답을 받지 못해 중지했습니다."):
        ask(shop)
    assert len(fake_cli.runs()) == 2 and len(serves(fake_cli)) == 1


@pytest.mark.parametrize("mode, expected", [
    ("ok", [("starting", 0), ("model", 0), ("query", 0), ("finishing", 0)]),
    ("text-only", [("starting", 0), ("model", 1), ("query", 0), ("model", 2), ("finishing", 0)]),
])
def test_phases_are_reported_in_order(fake_cli, shop, mode, expected):
    fake_cli.mode(mode)
    assert prove()["ok"]
    seen, queries = [], []
    ask(shop, on_query=queries.append, on_phase=lambda name, turn=0: seen.append((name, turn)))
    assert seen == expected and len(queries) == 1


def test_two_first_questions_at_once(fake_cli, shop, no_leftovers):
    assert prove()["ok"]
    backends.forget()  # neither knows of the user's own tool server yet
    fake_cli.log.unlink()

    async def both():
        return await asyncio.gather(*(backends.ask_cli(shop, "금액은?", [], chosen()) for _ in range(2)))

    first, second = asyncio.run(both())
    assert first.result["rows"] and second.result["rows"]
    assert len(serves(fake_cli)) == 3 and len(fake_cli.runs()) == 2  # one start was repeated to switch it off


@pytest.mark.parametrize("mode", ["ok", "text-only"])
def test_slow_queries_leave_the_loop_free(fake_cli, shop, monkeypatch, mode):
    fake_cli.mode(mode)
    assert prove()["ok"]
    ticks, during, real = [0], [], agent.run_query

    def slow(*args, **kwargs):
        before = ticks[0]
        time.sleep(0.5)
        during.append(ticks[0] - before)
        return real(*args, **kwargs)

    monkeypatch.setattr(agent, "run_query", slow)  # the report's SQL
    monkeypatch.setattr(textmode, "run_query", slow)  # the catalog and what the model asked for

    async def main():
        async def tick():
            while True:
                await asyncio.sleep(0.02)
                ticks[0] += 1

        ticker = asyncio.create_task(tick())
        try:
            await backends.ask_cli(shop, "금액은?", [], chosen())
        finally:
            ticker.cancel()

    asyncio.run(main())
    # and one more for the document search made for every question
    assert len(during) == (2 if mode == "ok" else len(textmode.CATALOG) + 3) and min(during) >= 5


@pytest.mark.parametrize("failures", [1, 2])
def test_a_settings_file_being_replaced_is_read_again(monkeypatch, failures):
    path = write_settings(json.dumps({"backend": "claude_api"}))
    real, left = Path.read_text, [failures]
    target = path.resolve()  # the same file however its path was spelled (a run's earlier tests may differ)
    me = threading.get_ident()  # a worker thread an earlier test left running may read the settings too

    def locked(self, *args, **kwargs):
        if threading.get_ident() == me and self.name == path.name and self.resolve() == target and left[0]:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(Path, "read_text", locked)
    settings, error = backends.load_settings()
    assert (settings["backend"], error is None) == (("claude_api", True) if failures == 1 else (None, False))


# --- the model catalog, levels and the run string (0.7 model picker) ----------------------------

SECRET = "sk-catalog-secret-0123456789abcdef"


def item(provider="corp", name="llm-a", variants=("low", "high"), **more):
    return {"providerID": provider, "id": name, "name": f"Model {name}", "enabled": True,
            "capabilities": {"tools": True}, "variants": [{"id": v, "settings": {}} for v in variants],
            "settings": {"baseURL": "https://x.example/v1", "apiKey": SECRET}, **more}


def test_the_catalog_keeps_only_what_the_picker_needs():
    text = json.dumps({"data": [
        item(), item(name="llm-a"), item("opencode", "free"), item(name="off", enabled=False),
        item(name="bad id"), item("corp", "no-caps", variants=(), capabilities=None),
        item(name="odd", variants=("ok", "bad id", "x" * 41))]})
    found = cli_opencode.parse_catalog(text)
    assert found == [{"id": "corp/llm-a", "name": "Model llm-a", "tools": True, "variants": ["low", "high"]},
                     {"id": "corp/no-caps", "name": "Model no-caps", "tools": None, "variants": []},
                     {"id": "corp/odd", "name": "Model odd", "tools": True, "variants": ["ok"]}]
    assert SECRET not in repr(found) and "baseURL" not in repr(found)
    assert len(cli_opencode.parse_catalog(json.dumps({"data": [item(name=f"m{n}") for n in range(600)]}))) == 500
    assert cli_opencode.parse_catalog(json.dumps({"data": []})) == []
    for bad in ("HTTP 404 Not Found", "", "[1]", '{"data": 3}', '{"models": []}', "{"):
        assert cli_opencode.parse_catalog(bad) is None, bad
    assert cli_opencode.catalog_args() == ["api", "--standalone", "GET", "/api/model"]
    assert cli_opencode.default_args() == ["api", "--standalone", "GET", "/api/model/default"]


def test_the_default_model_and_error_events():
    assert cli_opencode.parse_default(json.dumps({"data": item()})) == "corp/llm-a"
    assert cli_opencode.parse_default(json.dumps(item("corp", "x"))) == "corp/x"
    for bad in (json.dumps({"data": item("opencode", "free")}), "HTTP 404 Not Found", "[]", "{}", "null"):
        assert cli_opencode.parse_default(bad) is None, bad
    event = cli_opencode.parse_event
    error = {"type": "error", "error": {"type": "provider.no-route", "message": "Variant unavailable for a/b: x" + "!" * 600}}
    assert event(json.dumps(error)) == {"error": ("Variant unavailable for a/b: x" + "!" * 600)[:500]}
    assert event('{"type": "error", "error": {}}') is None and event('{"type": "error"}') is None


def test_the_run_string_and_the_unchanged_question():
    plain = backends.Choice("opencode", "corp/llm-a", "saved")
    assert plain.variant is None
    assert backends.run_model(plain) == "corp/llm-a" and backends.run_model(backends.Choice("opencode", None, "auto")) is None
    assert backends.run_model(backends.Choice("opencode", "corp/llm-a", "saved", "high")) == "corp/llm-a#high"
    assert backends.run_model(backends.Choice("opencode", None, "auto", "high"), "corp/x") == "corp/x#high"
    assert backends.run_model(backends.Choice("opencode", "corp/llm-a", "saved", "high"), "corp/x") == "corp/llm-a#high"
    with pytest.raises(backends.BackendError, match="기본 모델을 알 수 없어"):
        backends.run_model(backends.Choice("opencode", None, "auto", "high"))


def test_a_question_without_a_level_is_what_it_was(fake_cli, shop):
    """Pins the run arguments and the proof key of a question nobody chose a level for."""
    det = backends.detect(cli_opencode)
    for model in (None, "corp/llm-a"):
        parts = [det["path"], det["version"], cli_opencode.layer(["<mcp>"], []),
                 cli_opencode.run_args(model, "<prompt>", "<url>"), model or "",
                 bool(cli_opencode.layer_env(Path("run")))]
        legacy = hashlib_sha(parts)
        assert backends.proof_key(cli_opencode, det, model) == legacy
        assert cli_opencode.run_args(backends.run_model(chosen(model)), None, "U") == [
            "run", "--server", "U", "--format", "json", *(["--model", model] if model else [])]
    assert prove("corp/llm-a")["ok"]
    ask(shop, None, "corp/llm-a")
    assert fake_cli.runs()[-1]["argv"] == expected_argv(None, "--model", "corp/llm-a")


def hashlib_sha(parts):
    import hashlib
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def read_catalog(refresh=False):
    return asyncio.run(backends.catalog(refresh))


def test_the_catalog_through_the_cli(fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    assert prove("corp/llm-b")["ok"]
    found = read_catalog()
    assert (found["supported"], found["reason"], found["backend"], found["variants_known"], found["error"]) == (
        True, None, "opencode", True, None)
    assert [(m["id"], m["variants"], m["tools"]) for m in found["models"]] == [
        ("corp/llm-a", ["low", "medium", "high"], True), ("corp/llm-b", ["low"], True)]
    assert [(m["id"], m["proven"], m["text_mode"]) for m in found["models"]] == [
        ("corp/llm-a", False, False), ("corp/llm-b", True, False)]
    assert found["default"] == {"id": None, "resolved": "corp/llm-a", "proven": False}
    assert found["fetched_at"] and SECRET not in json.dumps(found)
    assert backends.cached_catalog() == found
    calls = [c["argv"] for c in fake_cli.calls() if c["argv"][:1] == ["api"]]
    # the two are asked at once, so either may be logged first
    assert sorted(calls) == [["api", "--standalone", "GET", "/api/model"], ["api", "--standalone", "GET", "/api/model/default"]]
    read_catalog()
    assert len([c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]) == 2  # cached
    read_catalog(refresh=True)
    assert len([c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]) == 4
    # the saved model is the default's: its proof is the default's
    backends.update_settings({"opencode": {"model": "corp/llm-b"}})
    again = read_catalog()
    assert again["default"] == {"id": "corp/llm-b", "resolved": "corp/llm-b", "proven": True}
    assert not again["models"][0]["proven"]  # recomputed from the settings, not cached


def test_a_catalog_fetch_is_shared_and_never_logs_or_keeps_the_text(fake_cli, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_CATALOG", "variants")

    async def both():
        return await asyncio.gather(backends.catalog(), backends.catalog(), backends.catalog())

    one, two, three = asyncio.run(both())
    assert one == two == three
    assert len([c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]) == 2  # one fetch for all three
    shown = capsys.readouterr()
    assert SECRET not in shown.out + shown.err
    assert SECRET not in repr(backends._catalogs) and SECRET not in repr(backends._models)


@pytest.mark.parametrize("kind", [None, "404", "{"])
def test_the_catalog_falls_back_to_the_plain_list(fake_cli, monkeypatch, kind):
    if kind:
        monkeypatch.setenv("FAKE_CATALOG", kind)
    found = read_catalog()
    assert found["supported"] and found["variants_known"] is False and found["error"] == backends.IDS_ONLY
    unknown = {"tokens": None, "output": None, "source": "unknown", "label": "알 수 없음",
               "note": "알 수 없음 — 직접 입력할 수 있습니다"}  # 0.9: a window only from a source that said it
    assert found["models"] == [{"id": i, "name": i, "tools": None, "variants": None, "window": unknown, "proven": False,
                                "text_mode": False, "failed": None, "tested_at": None, "tested_version": None}
                               for i in ("corp/llm-a", "corp/llm-b")]
    assert found["default"]["resolved"] is None


def test_a_catalog_that_cannot_be_read_is_not_kept(fake_cli, monkeypatch):
    script = ('@echo off\nif "%~1"=="--version" (echo 2.3.2) else (exit /b 3)\n' if os.name == "nt" else
              "#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo 2.3.2; else exit 3; fi\n")
    fake_cli.path.write_text(script, encoding="utf-8")
    found = read_catalog()
    assert found["supported"] and found["models"] == [] and found["error"] == backends.NO_CATALOG
    assert backends.cached_catalog() is None  # it is asked for again next time


def test_no_catalog_for_the_api_or_without_a_program(fake_cli, monkeypatch):
    backends.update_settings({"backend": "claude_api"})
    found = read_catalog()
    assert (found["supported"], found["reason"], found["models"]) == (False, "Claude API 연결에서는 설정의 모델을 씁니다.", [])
    monkeypatch.delenv("ASKDB_OPENCODE_BIN")
    backends.update_settings({"backend": "opencode"})
    gone_cli = read_catalog()
    assert not gone_cli["supported"] and gone_cli["reason"].startswith("OpenCode를 찾지 못했습니다.")
    assert backends.cached_catalog()["supported"] is False


def listing(**variants):
    return {"models": [{"id": name, "variants": levels} for name, levels in variants.items()],
            "default": {"resolved": "corp/a"}}


@pytest.mark.parametrize("model, effort, cat, expected", [
    (None, None, None, None),
    ("corp/a", None, None, None),
    ("corp/a", "high", None, None),  # nothing read: only the spelling
    (None, "high", None, backends.NO_DEFAULT),
    ("a b", None, None, "모델 ID는"),
    ("corp/a", "x y", None, "추론 강도는"),
    ("corp/c", None, listing(**{"corp/a": ["low"]}), "이 연결에 없는 모델"),
    ("corp/a", "high", listing(**{"corp/a": ["low", "high"]}), None),
    ("corp/a", "max", listing(**{"corp/a": ["low", "high"]}), "'max' 단계는 이 모델에 없습니다."),
    ("corp/a", "low", listing(**{"corp/a": []}), "'low' 단계는 이 모델에 없습니다."),
    ("corp/a", "low", listing(**{"corp/a": None}), backends.NO_EFFORT),
    (None, "low", listing(**{"corp/a": ["low"]}), None),
    (None, "low", {**listing(**{"corp/b": ["low"]})}, backends.NO_EFFORT),
    (None, "low", {"models": [], "default": {"resolved": None}}, backends.NO_DEFAULT),
])
def test_check_choice(model, effort, cat, expected):
    problem = backends.check_choice(model, effort, cat)
    assert (problem is None) if expected is None else (problem and expected in problem), problem


def test_a_level_reaches_the_run_but_not_the_proof(fake_cli, shop, no_leftovers):
    assert prove("corp/llm-a")["ok"]
    key = backends.proof_key(cli_opencode, backends.detect(cli_opencode), "corp/llm-a")
    history = []
    answer = asyncio.run(backends.ask_cli(shop, "금액은?", history, backends.Choice("opencode", "corp/llm-a", "saved", "high")))
    assert fake_cli.runs()[-1]["argv"] == expected_argv(None, "--model", "corp/llm-a#high")
    assert (answer.effort, answer.model) == ("high", "corp/llm-a") and answer.sql
    assert backends.status_of(backends.load_settings()[0], backends.Choice("opencode", "corp/llm-a", "saved", "high"))["ready"]
    assert key in {p["key"] for p in backends.load_settings()[0]["proofs"]}
    assert not backends.text_marker(key).exists()


def test_a_level_on_the_default_model_uses_the_one_the_catalog_resolved(fake_cli, shop, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    assert prove()["ok"]
    choice = backends.Choice("opencode", None, "auto", "medium")
    with pytest.raises(backends.BackendError, match="기본 모델을 알 수 없어"):  # not read yet
        asyncio.run(backends.ask_cli(shop, "금액은?", [], choice))
    read_catalog()
    asyncio.run(backends.ask_cli(shop, "금액은?", [], choice))
    assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "corp/llm-a#medium"]


def test_an_error_event_ends_the_question_with_its_message(fake_cli, shop, no_leftovers):
    assert prove("corp/llm-a")["ok"]
    bad = backends.Choice("opencode", "corp/llm-a", "saved", "nope")
    with pytest.raises(backends.BackendError) as caught:
        asyncio.run(backends.ask_cli(shop, "금액은?", [], bad))
    assert str(caught.value) == "OpenCode가 오류를 알렸습니다: Variant unavailable for corp/llm-a: nope"
    with pytest.raises(backends.BackendError, match="OpenCode가 오류를 알렸습니다: Variant unavailable"):
        asyncio.run(backends.complete(bad, "질문\n마지막 줄", shop.root))
    fake_cli.mode("text-only")  # a model that answers in text: the same
    assert prove("corp/llm-a")["ok"]
    with pytest.raises(backends.BackendError, match="OpenCode가 오류를 알렸습니다"):
        asyncio.run(backends.ask_cli(shop, "금액은?", [], bad))
