"""The only place that knows OpenCode's arguments, config keys and output.

Checked against a real OpenCode 2.3.2 (with a stand-in model on 127.0.0.1): the config is
read from the working folder, askdb's tools are offered to the model as `askdb_run_sql` and
`askdb_report`, and `permissions` removes the built-in tools.

One thing shapes how a run works: a server that has just started has not connected the tool
servers yet, and a question asked at that moment is answered without them. So askdb starts a
private server (`serve`), waits until `mcp list` shows askdb, and only then asks.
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
MARKS = "●○✓✗✔✘⚠*-• \t"
MODEL_LINE = re.compile(r"[A-Za-z0-9._:@-]+/[A-Za-z0-9._:/@-]+")
SERVER_PASSWORD = "OPENCODE_PASSWORD"  # the private server accepts only who knows it
LISTENING = re.compile(r"listening on (http://127\.0\.0\.1:\d+)")


def serve_args() -> list[str]:
    return ["serve", "--port", "0", "--hostname", "127.0.0.1"]


def version_args() -> list[str]:
    return ["--version"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def help_args() -> list[list[str]]:
    return [["--help"], ["run", "--help"], ["mcp", "--help"]]


def models_args() -> list[str]:
    return ["models", "--standalone"]


def parse_models(text: str) -> list[str]:
    found = (line.strip() for line in text.splitlines())
    # `opencode/...` are OpenCode's own hosted models; the layer refuses them.
    return list(dict.fromkeys(line for line in found
                              if MODEL_LINE.fullmatch(line) and not line.startswith("opencode/")))[:500]


def mcp_list_args(url: str | None = None) -> list[str]:
    return ["mcp", "list", *(["--server", url] if url else ["--standalone"])]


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


def finally_down(text: str, name: str) -> bool:
    """The listing says this server will not connect; `pending` and the like still may."""
    return any(re.search(rf"\b{re.escape(name)}\b", line) and re.search(r"(?i)failed|disabled|needs", line)
               for line in text.splitlines())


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
            # Never fall back to OpenCode's own hosted models: data stays with the user's.
            "policies": [{"action": "provider.use", "resource": "opencode", "effect": "deny"}],
            "share": "disabled", "update": "disable"}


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


def run_args(model: str | None, prompt: str | None, url: str) -> list[str]:
    """`prompt` None: it is sent on stdin instead (always so for a .cmd on Windows)."""
    return ["run", "--server", url, "--format", "json", *(["--model", model] if model else []),
            *([] if prompt is None else [prompt])]


def parse_event(line: str) -> dict | None:
    """{"tool": name} or {"model": id} from one output line, else None."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    if event.get("type") == "text" and isinstance(event.get("part"), dict):
        text = event["part"].get("text")
        return {"text": text} if isinstance(text, str) else None
    if "tool" in str(event.get("type", "")).lower():
        part = event.get("part")
        names = (event.get("tool"), event.get("name"), part.get("tool") if isinstance(part, dict) else None)
        name = next((n for n in names if isinstance(n, str)), None)
        state = part.get("state") if isinstance(part, dict) else None
        if name is not None and isinstance(state, dict) and state.get("status") == "error":
            # Nothing ran: the tool does not exist for this run, or it is `skill`, which
            # stays listed whatever the permissions say and was refused.
            if name == "skill" or str(state.get("error", "")).startswith("No tool named"):
                return None
        if name is not None:
            return {"tool": name}
    model = event.get("modelID") or event.get("model")
    return {"model": model} if isinstance(model, str) else None
