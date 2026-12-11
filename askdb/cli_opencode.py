"""The only place that knows OpenCode's arguments, config keys and output.

Everything here is PROVISIONAL: it was written without an OpenCode installation. A
wrong guess makes the restriction proof fail, so askdb refuses to use OpenCode; it
never runs it unrestricted. To be confirmed on the company machine (work order,
section 7; the numbers match):

1. `run_args`: the model flag, the prompt as a positional argument (`PROMPT_VIA`) or,
   for a .cmd on Windows, on stdin; `--format json`; `parse_event`: the fields that
   name tool calls and the model.
2. `layer_files`, `layer_env`: how a per-run config is layered over the user's own.
3. `layer`: the keys that deny every built-in tool, allow askdb's two, disable
   other MCP servers, and turn off sharing and auto-update.
4. `TOOL`: how askdb's tools are named to the model; `parse_mcp_list`,
   `parse_models`: the output formats.
5. Whether OpenCode writes into the working directory (see `backends.work_files`).
6. to 9. (tool calling, company policy, platform, browser) need no code here.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

NAME = "opencode"
MIN_MAJOR = 2
TOOL = re.compile(r"^askdb[_.:/-]+(run_sql|report)$")  # askdb's tools as OpenCode reports them
PROMPT_VIA = "argv"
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
    return ["models"]


def parse_models(text: str) -> list[str]:
    found = (line.strip() for line in text.splitlines())
    return list(dict.fromkeys(line for line in found if MODEL_LINE.fullmatch(line)))[:500]


def mcp_list_args() -> list[str]:
    return ["mcp", "list"]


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
    return {"mcp": {"servers": {"askdb": {"type": "local", "command": mcp_command, "enabled": True},
                                **{n: {"enabled": False} for n in other_servers if n != "askdb"}}},
            "permissions": [{"tool": "*", "action": "deny"},
                            {"tool": "askdb_run_sql", "action": "allow"},
                            {"tool": "askdb_report", "action": "allow"}],
            "share": "disabled", "autoupdate": False}


def layer_files(run_dir: Path) -> list[Path]:
    return [run_dir / "opencode.json", run_dir / "work" / "opencode.json"]


def layer_env(run_dir: Path) -> dict:
    """Empty when the user already sets OPENCODE_CONFIG (their provider may live there):
    their value stays and the layer comes from work/opencode.json alone."""
    if os.environ.get("OPENCODE_CONFIG"):
        return {}
    return {"OPENCODE_CONFIG": str(run_dir / "opencode.json")}


def env_note() -> str:
    """For doctor. The value is not printed."""
    return "OPENCODE_CONFIG: " + ("설정됨(유지)" if os.environ.get("OPENCODE_CONFIG") else "없음")


def run_args(model: str | None, prompt: str | None) -> list[str]:
    """`prompt` None: it is sent on stdin instead (always so for a .cmd on Windows)."""
    return ["run", "--format", "json", *(["--model", model] if model else []),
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
