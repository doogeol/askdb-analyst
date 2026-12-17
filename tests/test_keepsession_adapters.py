"""Keep-session pieces of the three adapters and their fakes (docs/design-keep-session.md §6, §10).
No real CLI is run: the fakes are started directly."""
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from askdb import cli_claude, cli_codex, cli_opencode

FAKES = Path(__file__).parent / "fakes"
MCP = ["python", "-m", "askdb", "mcp"]
FEATURES = ("shell_tool", "unified_exec", "apps")
A, B = str(uuid.UUID(int=1, version=4)), str(uuid.UUID(int=2, version=4))


def pairs(argv, *flags):
    return [(flag, value) for flag, value in zip(argv, argv[1:]) if flag in flags]


# --- argv -----------------------------------------------------------------------------------

def test_claude_argv(tmp_path):
    base = cli_claude.plan(tmp_path, MCP, "opus", "high")
    assert cli_claude.plan(tmp_path, MCP, "opus", "high", session=None) == base
    at = base[0].index("--no-session-persistence")
    for how, flag in (("start", "--session-id"), ("resume", "--resume")):
        argv, files, env = cli_claude.plan(tmp_path, MCP, "opus", "high", session=(how, A))
        assert argv == [*base[0][:at], flag, A, *base[0][at + 1:]]
        assert (files, env) == base[1:]
    assert not set(cli_claude.KEEP_FLAGS) & set(cli_claude.REQUIRED_FLAGS)


@pytest.mark.parametrize("mcp", [MCP, [*MCP, "--plain"]])
def test_codex_argv(tmp_path, mcp):
    plan = lambda **kw: cli_codex.plan(tmp_path, mcp, "m", "high", FEATURES, **kw)[0]
    today = plan()
    assert plan(session=None) == today and "--ephemeral" in today
    assert plan(session=("start", "")) == [a for a in today if a != "--ephemeral"]
    resume = plan(session=("resume", A))
    assert resume[:4] == ["exec", "resume", A, "--json"] and resume[-1] == "-"
    assert not {"--sandbox", "--cd", "--ephemeral"} & set(resume)
    sandbox = ("--config", 'sandbox_mode="read-only"')
    assert sandbox in pairs(resume, "--config") and "-c" not in resume  # the flag the help check looks for
    kept = ("--disable", "--config", "--model")
    assert [p for p in pairs(resume, *kept) if p != sandbox] == pairs(today, *kept) and pairs(today, "--disable")
    assert {a for a in today if a.startswith("--")} - {"--sandbox", "--cd", "--ephemeral"} \
        == {a for a in resume if a.startswith("--")}
    assert set(cli_codex.RESUME_FLAGS) >= {a for a in resume if a.startswith("--")}
    assert cli_codex.resume_help_args() == ["exec", "resume", "--help"]


def test_opencode_argv():
    base = cli_opencode.run_args("a/b", "hi", "u", ("f",))
    assert cli_opencode.run_args("a/b", "hi", "u", ("f",), session=None, cont=False) == base
    named = cli_opencode.run_args("a/b", "hi", "u", session="ses_1", cont=True)
    assert ("--session", "ses_1") in pairs(named, "--session") and "--continue" not in named and named[-1] == "hi"
    assert "--continue" in cli_opencode.run_args(None, None, "u", cont=True)
    assert cli_opencode.keep_capable_from_help("  -s, --session <id>")
    assert cli_opencode.keep_capable_from_help("--continue  the last")
    assert not cli_opencode.keep_capable_from_help("--model  --sessions-dir --continue-on-error")


# --- events ---------------------------------------------------------------------------------

def test_events():
    init = cli_claude.parse_event(json.dumps({"type": "system", "subtype": "init", "session_id": A}))
    assert init["session"] == A and "init" in init
    assert "session" not in cli_claude.parse_event('{"type":"system","subtype":"init"}')
    assert cli_claude.parse_event('{"type":"system","subtype":"compact_boundary"}') == {"compacted": True}
    assert cli_codex.parse_event(json.dumps({"type": "thread.started", "thread_id": A})) == {"session": A}
    text = {"type": "text", "sessionID": "ses_1", "part": {"type": "text", "text": "x"}}
    assert cli_opencode.parse_event(json.dumps(text)) == {"text": "x", "session": "ses_1"}
    assert cli_opencode.parse_event('{"type":"step_start","part":{"sessionID":"s"}}') == {"session": "s"}
    assert cli_opencode.parse_event('{"type":"step_start"}') is None


# --- transcript files -------------------------------------------------------------------------

def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return path


def test_claude_session_files(tmp_path):
    cwd = tmp_path / "a b" / ".run_x" / "work"
    cwd.mkdir(parents=True)
    escaped = "".join(c if c.isascii() and c.isalnum() else "-" for c in os.path.realpath(cwd))
    home = tmp_path / "home"
    mine = touch(home / "projects" / escaped / f"{A}.jsonl")
    for other in (f"{B}.jsonl", f"x{A}.jsonl", f"{A}.jsonl.bak"):
        touch(mine.parent / other)
    assert cli_claude.session_files(home, cwd, A) == [mine]
    assert cli_claude.session_files(home, tmp_path, A) == [mine]  # another naming: found by the exact name
    for bad in ("", "*", "../x", A[:8], str(uuid.UUID(int=3))):
        assert cli_claude.session_files(home, cwd, bad) == []
    assert cli_claude.session_files(tmp_path / "none", cwd, A) == []


def test_codex_session_files(tmp_path):
    day = tmp_path / "sessions" / "2026" / "12" / "17"
    mine = touch(day / f"rollout-2026-12-17T01-02-03-{A}.jsonl")
    old = touch(day.parent / "01" / f"rollout-2026-12-01T01-02-03-{A}.jsonl.zst")
    for other in (f"rollout-2026-12-17T01-02-03-{B}.jsonl", f"notes-{A}.jsonl", f"rollout-t-{A}.jsonl.bak"):
        touch(day / other)
    assert cli_codex.session_files(tmp_path, tmp_path, A) == sorted([mine, old])
    for bad in ("", "*", "t", A[-12:]):
        assert cli_codex.session_files(tmp_path, tmp_path, bad) == []
    assert cli_codex.session_files(tmp_path / "none", tmp_path, A) == []


# --- the fakes --------------------------------------------------------------------------------

def run(fake, argv, cwd, prompt="hi", **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "CLAUDE", "CODEX"))}
    return subprocess.run([sys.executable, str(FAKES / fake), *argv], cwd=cwd, input=prompt, text=True,
                          capture_output=True, encoding="utf-8", timeout=30, env={**base, **env})


def events(done):
    return [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]


@pytest.fixture
def dirs(tmp_path):
    for name in ("run/work", "other", "home"):
        (tmp_path / name).mkdir(parents=True)
    return tmp_path


def claude_run(dirs, session, mode="ok", cwd="run/work"):
    argv = cli_claude.plan(dirs / "run", MCP, None, None, session=session)[0]
    (dirs / "run" / "mcp.json").write_text(json.dumps({"mcpServers": {"askdb": {"command": "x", "args": []}}}))
    # mode "not-connected" answers without starting a tool server
    return run("fake_claude.py", argv, dirs / cwd, FAKE_MODE=mode, CLAUDE_CONFIG_DIR=str(dirs / "home"))


def test_fake_claude_resume(dirs):
    unknown = claude_run(dirs, ("resume", A))
    assert unknown.returncode == 1 and "No conversation found with session ID" in unknown.stderr
    started = claude_run(dirs, ("start", A), "not-connected")
    assert events(started)[0]["session_id"] == A
    (path,) = cli_claude.session_files(dirs / "home", dirs / "run" / "work", A)
    failed = claude_run(dirs, ("resume", A), "resume-fails")
    assert failed.returncode == 1 and not failed.stdout
    assert claude_run(dirs, ("resume", A), "not-connected", cwd="other").returncode == 1  # found by cwd
    assert len(path.read_text().splitlines()) == 1
    assert claude_run(dirs, ("start", B), "resume-fails").returncode != 0  # (no tool server here)
    assert cli_claude.session_files(dirs / "home", dirs / "run" / "work", B)


NO_TOOLS_SERVER = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
         "serverInfo": {"name": "x", "version": "1"}} if m["method"] == "initialize" else {"tools": []}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


def test_fake_claude_resume_modes(dirs):
    """With a tool server that offers nothing: only the first event is read."""
    server = {"command": sys.executable, "args": ["-c", NO_TOOLS_SERVER]}
    (dirs / "run" / "mcp.json").write_text(json.dumps({"mcpServers": {"askdb": server}}))

    def first(session, mode):
        argv = cli_claude.plan(dirs / "run", MCP, None, None, session=session)[0]
        done = run("fake_claude.py", argv, dirs / "run" / "work", FAKE_MODE=mode, FAKE_HOME=str(dirs / "home"))
        return [e for e in events(done) if e.get("subtype") == "init"]

    assert "Bash" not in first(("start", A), "resume-extra-tool")[0]["tools"]  # only resumed runs
    assert "Bash" in first(("resume", A), "resume-extra-tool")[0]["tools"]
    assert first(("start", B), "resume-no-init") and not first(("resume", B), "resume-no-init")
    assert first(("resume", A), "ok")[0]["session_id"] == A


def codex_run(dirs, session, mode="not-connected"):
    argv = cli_codex.plan(dirs / "run", MCP, None, None, session=session)[0]
    return run("fake_codex.py", argv, dirs / "run" / "work", FAKE_MODE=mode, CODEX_HOME=str(dirs / "home"))


def test_fake_codex_resume(dirs):
    helped = run("fake_codex.py", cli_codex.resume_help_args(), dirs).stdout
    assert all(flag in helped for flag in cli_codex.RESUME_FLAGS) and "--sandbox" not in helped
    assert codex_run(dirs, ("resume", A)).returncode == 1
    argv = cli_codex.plan(dirs / "run", MCP, None, None, session=("resume", A))[0]
    refused = run("fake_codex.py", [*argv[:-1], "--sandbox", "read-only", "-"], dirs / "run" / "work")
    assert refused.returncode == 2
    started = codex_run(dirs, ("start", ""), "ok")
    ident = events(started)[0]["thread_id"]
    (path,) = cli_codex.session_files(dirs / "home", dirs, ident)
    resumed = codex_run(dirs, ("resume", ident), "ok")
    assert events(resumed)[0] == {"type": "thread.started", "thread_id": ident}
    assert len(path.read_text().splitlines()) == 2
    assert codex_run(dirs, ("resume", ident), "resume-fails").returncode == 1
    silent = codex_run(dirs, ("resume", ident), "resume-no-init")
    assert "thread.started" not in silent.stdout
    before = list((dirs / "home").rglob("*.jsonl"))
    assert events(codex_run(dirs, None, "ok"))[0]["thread_id"] == "t"  # ephemeral: as before, nothing kept
    assert list((dirs / "home").rglob("*.jsonl")) == before


def opencode_run(dirs, mode="noisy", env=(), **kw):
    argv = cli_opencode.run_args(None, "hi", "http://127.0.0.1:1", **kw)
    # "noisy" ends the run right after the session is taken
    return run("fake_opencode.py", argv, dirs / "run" / "work", FAKE_MODE=mode, FAKE_HOME=str(dirs / "home"),
               FAKE_PIDS=str(dirs / "pids"), FAKE_LOG=str(dirs / "log"), **dict(env))


def test_fake_opencode_sessions(dirs):
    opencode_run(dirs, env={"FAKE_SESSIONS": "1"})
    (ident,) = os.listdir(dirs / "home" / "opencode")
    opencode_run(dirs, session=ident)
    opencode_run(dirs, cont=True)
    assert (dirs / "home" / "opencode" / ident).read_text().count("turn") == 3
    unknown = opencode_run(dirs, session="ses_none")
    assert events(unknown)[0]["error"]["message"].startswith("Session not found")
    assert opencode_run(dirs, "resume-fails", session=ident).returncode == 1
    prompts = [json.loads(line).get("prompt") for line in (dirs / "log").read_text().splitlines()]
    assert set(prompts) == {"hi"}  # the session flags are not taken for the prompt
    assert (dirs / "pids").read_text().startswith("run ")
    helped = run("fake_opencode.py", ["run", "--help"], dirs).stdout
    assert cli_opencode.keep_capable_from_help(helped)
    old = run("fake_opencode.py", ["run", "--help"], dirs, FAKE_MODE="no-resume-help").stdout
    assert not cli_opencode.keep_capable_from_help(old)
