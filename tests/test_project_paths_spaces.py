"""A project under a workspace folder with spaces and Korean in its name ('My Projects/내 자료/Sales_Data_2026'):
every command askdb builds or starts names the path as ONE argument, unchanged. No real CLI is run; a program
that is started is a stand-in script that writes the arguments it got."""
import asyncio
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from askdb import backends, cli_claude, cli_codex, cli_opencode, osdep, repo_watch, sources, web


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "My Projects" / "내 자료" / "Sales_Data_2026"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def mcp(root, tmp_path):
    return backends.mcp_command(root, tmp_path / "My Projects" / "trace file.jsonl")


def fake_program(folder: Path) -> tuple[list[str], Path]:
    """(an executable that writes its argv and cwd as JSON, the file it writes)."""
    out = folder / "argv out.json"
    script = folder / "fake tool"
    script.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                      f"open({str(out)!r}, 'w', encoding='utf-8').write(json.dumps([sys.argv[1:], os.getcwd()]))\n",
                      encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return ([sys.executable, str(script)] if os.name == "nt" else [str(script)]), out


def test_mcp_command_names_the_root_as_one_argument(root, mcp):
    assert mcp[mcp.index("mcp") + 1] == str(root)
    assert web.sync_command(root, True)[len(osdep.self_command()) + 1] == str(root)
    assert repo_watch.command(type("P", (), {"root": root})(), "src", False)[len(osdep.self_command()) + 1] == str(root)


def test_claude_names_the_server_in_a_file(root, mcp, tmp_path):
    run = tmp_path / "My Projects" / "run dir"
    argv, files, _ = cli_claude.plan(run, mcp, None, None)
    assert argv[argv.index("--mcp-config") + 1] == str(run / "mcp.json")  # one argument, however many spaces
    servers = json.loads(files[run / "mcp.json"])["mcpServers"]["askdb"]
    assert servers["command"] == mcp[0] and servers["args"] == mcp[1:]
    assert str(root) in servers["args"]


@pytest.mark.parametrize("session", [None, ("start", "x"), ("resume", "abc")])
def test_codex_settings_keep_the_root_whole(root, mcp, tmp_path, session):
    run = tmp_path / "My Projects" / "run dir"
    argv, _, _ = cli_codex.plan(run, mcp, None, None, session=session)
    settings = {part.split("=", 1)[0]: part.split("=", 1)[1] for part in argv if "=" in part and part[0].isalpha()}
    assert json.loads(settings["mcp_servers.askdb.args"]) == mcp[1:]  # a TOML array of strings, spaces and all
    assert str(root) in json.loads(settings["mcp_servers.askdb.args"])
    assert json.loads(settings["model_catalog_json"]) == str(run / cli_codex.CATALOG_FILE)
    if session is None or session[0] == "start":
        assert argv[argv.index("--cd") + 1] == str(run / "work")


def test_opencode_layer_is_json_with_the_command_list(root, mcp):
    layer = cli_opencode.layer(mcp, [])
    again = json.loads(json.dumps(layer))
    assert again["mcp"]["servers"]["askdb"]["command"] == mcp and str(root) in mcp
    files = [Path("/x y/z"), Path("/p q/내 자료/a b.png")]
    args = cli_opencode.run_args(None, "hi", "http://127.0.0.1:1", tuple(files))
    assert [args[i + 1] for i, a in enumerate(args) if a == "--file"] == [str(f) for f in files]


def test_a_started_cli_gets_its_arguments_and_folder_unchanged(root, tmp_path):
    exe, out = fake_program(tmp_path)
    work = root / "run dir" / "work"
    work.mkdir(parents=True)
    argv = ["--mcp-config", str(root / "mcp.json"), "--cd", str(work), "a b", "내 자료"]

    async def go():
        proc = await backends.spawn([*exe, *argv], work)
        await proc.communicate()

    asyncio.run(go())
    got, cwd = json.loads(out.read_text(encoding="utf-8"))
    assert got == argv and os.path.realpath(cwd) == os.path.realpath(work)
    # the short probe (`--version`, `--help`) as well
    code, _ = backends.short_run(Path(exe[0]), [*exe[1:], "--x", str(root)], 20)
    assert code == 0 and json.loads(out.read_text(encoding="utf-8"))[0] == ["--x", str(root)]


def test_the_server_command_started_as_a_process_keeps_the_root(root, tmp_path):
    exe, out = fake_program(tmp_path)
    command = [*exe, "mcp", str(root), "--trace", str(root / "t r.jsonl")]
    subprocess.run(command, check=True)
    assert json.loads(out.read_text(encoding="utf-8"))[0] == command[len(exe):]


def test_pasted_mcp_command_survives_a_shell(root):
    command = [*osdep.self_command(), "mcp", str(root)]
    line = " ".join(map(osdep.quote, command))
    if os.name != "nt":
        assert shlex.split(line) == command


def test_windows_quote_wraps_a_path_with_spaces(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    path = r"C:\Users\me\My Projects\내 자료\Sales_Data_2026"
    assert osdep.quote(path) == f'"{path}"'
    assert osdep.quote(r"C:\plain\path") == r"C:\plain\path"


def test_the_file_manager_is_started_with_the_folder_whole(root):
    text = str(root)
    assert osdep.reveal_argv(text, "mac", select=False) == ["/usr/bin/open", text]
    assert osdep.reveal_argv(text, "mac") == ["/usr/bin/open", "-R", text]
    assert osdep.reveal_argv(text, "linux", select=False) == ["xdg-open", text]
    shown = r"C:\Users\me\My Projects\내 자료\Sales_Data_2026"
    argv = osdep.reveal_argv(shown, "windows", select=False)
    assert argv[1:] == [shown]
    assert subprocess.list2cmdline(argv).endswith(f'"{shown}"')  # what CreateProcess is given


def test_a_terminal_command_survives_quoting_on_mac(monkeypatch, root):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep, "macos", lambda: True)
    calls = []
    command = ["/usr/bin/ssh", "--", "host"]
    assert osdep.open_terminal(command, root, popen=lambda argv, **kw: calls.append(argv))
    script = (root / "connect.command").read_text(encoding="utf-8").splitlines()[1]
    assert shlex.split(script)[1:] == command  # `exec ` then the arguments
    assert calls == [["/usr/bin/open", str(root / "connect.command")]]


def test_git_runs_in_a_folder_with_spaces(root):
    if not osdep.which("git"):
        pytest.skip("no git")
    subprocess.run([osdep.which("git"), "init", "-q", str(root)], check=True)
    # a read-only command, run with the folder as its cwd
    assert sources.git(["for-each-ref"], cwd=root, timeout=30) == ""


def test_a_file_url_of_such_a_folder_is_percent_encoded(root):
    uri = (root / "a b.html").as_uri()
    assert " " not in uri and uri.startswith("file://")
    from urllib.parse import urlparse
    from urllib.request import url2pathname
    assert Path(url2pathname(urlparse(uri).path)) == root / "a b.html"
