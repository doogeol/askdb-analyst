"""The only place that knows OpenCode's arguments, config keys and output.

Taken from OpenCode's published config schema, docs and 2.x source (`dev` branch), not from
a run of a real installation. A wrong detail makes the restriction proof fail, so askdb
refuses to use OpenCode; it never runs it unrestricted. Still unconfirmed on 2.3.2:
how a per-run config file is layered over the user's own (`layer_files`, `layer_env`), and
whether run writes into its working directory (`backends.work_files`).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

NAME = "opencode"
MIN_MAJOR = 2
TOOL = re.compile(r"^askdb[_.:/-]+(run_sql|report)$")  # askdb's tools as OpenCode reports them
PROMPT_VIA = "stdin"  # `run` reads it; it stays out of the process list and cmd.exe
# A private server per command: an already running one would not see the per-run config.
STANDALONE = "--standalone"
shared_server = lambda: False  # set by backends: some installs only see the config without it


def server_args() -> list[str]:
    return [] if shared_server() else [STANDALONE]
MARKS = "●○✓✗✔✘*-• \t"
MODEL_LINE = re.compile(r"[A-Za-z0-9._:@-]+/[A-Za-z0-9._:/@-]+")


def version_args() -> list[str]:
    return ["--version"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def help_args() -> list[list[str]]:
    return [["--help"], ["run", "--help"], ["mcp", "--help"]]


def models_args() -> list[str]:
    return ["models", *server_args()]


def parse_models(text: str) -> list[str]:
    found = (line.strip() for line in text.splitlines())
    return list(dict.fromkeys(line for line in found if MODEL_LINE.fullmatch(line)))[:500]


def mcp_list_args() -> list[str]:
    return ["mcp", "list", *server_args()]


def parse_mcp_list(text: str) -> dict[str, bool]:
    """Server name -> connected."""
    servers = {}
    for line in text.splitlines():
        name = re.search(r"[A-Za-z0-9_-]+", line.strip().lstrip(MARKS))
        if not name:
            continue
        low = line.lower()
        servers[name.group()] = "connected" in low and not any(
            word in low for word in ("disconnected", "not connected", "failed", "disabled"))
    return servers


def layer(mcp_command: list[str], other_servers: list[str]) -> dict:
    """The restriction, laid on top of the user's own config for one run."""
    def rule(action: str, effect: str) -> dict:
        return {"action": action, "resource": "*", "effect": effect}

    # A same-named server is replaced as a whole, so switching one off needs a complete entry.
    off = {"type": "local", "command": ["askdb-disabled"], "disabled": True}
    return {"mcp": {"servers": {"askdb": {"type": "local", "command": mcp_command, "disabled": False},
                                **{n: off for n in other_servers if n != "askdb"}}},
            # The last matching rule wins.
            "permissions": [rule("*", "deny"), rule("askdb_run_sql", "allow"), rule("askdb_report", "allow")],
            "share": "disabled", "update": "disable"}


def layer_files(run_dir: Path) -> list[Path]:
    return [run_dir / "opencode.json", run_dir / "work" / "opencode.json"]


def layer_env(run_dir: Path) -> dict:
    """The same layer handed over by variables too, because versions differ in what they read.
    A variable the user already sets stays theirs (their provider may live there)."""
    env, path = {}, run_dir / "opencode.json"
    if not os.environ.get("OPENCODE_CONFIG"):
        env["OPENCODE_CONFIG"] = str(path)
    if not os.environ.get("OPENCODE_CONFIG_CONTENT") and path.is_file():
        env["OPENCODE_CONFIG_CONTENT"] = path.read_text(encoding="utf-8")
    return env


def mcp_add_args(command: list[str]) -> list[str]:
    """Lets the installed version register the server in its own config format, in the
    working folder (never --global)."""
    return ["mcp", "add", "askdb", "--", *command]


def env_note() -> str:
    """For doctor. The value is not printed."""
    return "OPENCODE_CONFIG: " + ("설정됨(유지)" if os.environ.get("OPENCODE_CONFIG") else "없음")


def run_args(model: str | None, prompt: str | None) -> list[str]:
    """`prompt` None: it is sent on stdin instead (always so for a .cmd on Windows)."""
    return ["run", *server_args(), "--format", "json", *(["--model", model] if model else []),
            *([] if prompt is None else [prompt])]


def parse_event(line: str) -> dict | None:
    """{"tool": name} or {"model": id} from one output line, else None."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    if "tool" in str(event.get("type", "")).lower():
        part = event.get("part")
        names = (event.get("tool"), event.get("name"), part.get("tool") if isinstance(part, dict) else None)
        name = next((n for n in names if isinstance(n, str)), None)
        if name is not None:
            return {"tool": name}
    model = event.get("modelID") or event.get("model")
    return {"model": model} if isinstance(model, str) else None
