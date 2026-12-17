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

from . import ext_runtime

NAME = "opencode"
MIN_MAJOR = 2
# askdb's tools as OpenCode reports them, and the external tools picked for the running question
TOOL = ext_runtime.ToolPattern(r"^askdb[_.:/-]+(run_sql|report|read_web|read_many|find_pages|site_search|sitemap)$",
                              r"^askdb[_.:/-]+")
PROMPT_VIA = "stdin"  # `run` reads it; it stays out of the process list and cmd.exe
WEB = ("read_web", "read_many", "find_pages", "site_search", "sitemap")  # live reading (design-live-web §14)
MARKS = "●○✓✗✔✘⚠*-• \t"
MODEL_LINE = re.compile(r"[A-Za-z0-9._:@-]+/[A-Za-z0-9._:/@-]+")
VARIANT_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")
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


def catalog_args() -> list[str]:
    """The models with their variants. The JSON holds provider settings, apiKey among them."""
    return ["api", "--standalone", "GET", "/api/model"]


def default_args() -> list[str]:
    return ["api", "--standalone", "GET", "/api/model/default"]


def _load(text: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError, TypeError):
        return None


def _model_of(item) -> dict | None:
    """One catalog item as {"id", "name", "tools", "variants"}; None for what askdb never offers.
    Only these four things are copied: `settings` (with the key) stays behind."""
    if not isinstance(item, dict):
        return None
    provider, name = item.get("providerID"), item.get("id")
    if not (isinstance(provider, str) and isinstance(name, str)) or provider == "opencode":
        return None  # hosted: the layer forbids it
    full = f"{provider}/{name}"
    if item.get("enabled") is False or not MODEL_LINE.fullmatch(full):
        return None
    caps, variants = item.get("capabilities"), item.get("variants")
    tools = caps.get("tools") if isinstance(caps, dict) else None
    shown = item.get("name")
    takes = caps.get("input") if isinstance(caps, dict) else None
    # False is certain (OpenCode would put a note in a picture's place); True may be its own assumption
    # for a model nobody described.
    seen = {"image_input": "image" in takes} if isinstance(takes, list) else {}
    # The window and output limit OpenCode's catalog states (`limit.context`, `limit.output`), when it does:
    # remembered as 연결이 알려준 값 (ctxwindow). Read defensively: anything else is left out.
    limit = item.get("limit") if isinstance(item.get("limit"), dict) else {}
    sizes = {name: limit[field] for name, field in (("context", "context"), ("output", "output"))
             if isinstance(limit.get(field), int) and not isinstance(limit.get(field), bool) and limit[field] > 0}
    return {**seen, **sizes, "id": full, "name": shown[:200] if isinstance(shown, str) and shown else name,
            "tools": tools if isinstance(tools, bool) else None,
            "variants": [v["id"] for v in variants if isinstance(v, dict) and isinstance(v.get("id"), str)
                         and VARIANT_ID.fullmatch(v["id"])] if isinstance(variants, list) else []}


def parse_catalog(text: str) -> list[dict] | None:
    """None when the text is not the catalog; otherwise the usable models, without duplicates."""
    data = _load(text)
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    found: dict[str, dict] = {}
    for item in items:
        model = _model_of(item)
        if model and model["id"] not in found:
            found[model["id"]] = model
    return list(found.values())[:500]


def parse_default(text: str) -> str | None:
    """The default model's id; None when it is hosted, unknown or the text is something else."""
    data = _load(text)
    item = data.get("data") if isinstance(data, dict) and "data" in data else data
    model = _model_of(item)
    return model["id"] if model else None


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
            # 일반 대화 (`--plain` in the server's command): every tool is denied, askdb's too
            "permissions": [rule("*", "deny")] if "--plain" in mcp_command else [
                rule("*", "deny"), rule("askdb_run_sql", "allow"), rule("askdb_report", "allow"),
                *(rule(f"askdb_{name}", "allow") for name in (*WEB, *ext_runtime.tool_names()))],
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


def keep_capable_from_help(text: str) -> bool:
    """Whether `run --help` offers a way to continue a session. 미검증: no OpenCode that has it was run."""
    return bool(re.search(r"(?<![\w-])--(session|continue)(?![\w-])", text))


def run_args(model: str | None, prompt: str | None, url: str, files: tuple = (), session: str | None = None,
             cont: bool = False) -> list[str]:
    """`prompt` None: it is sent on stdin instead (always so for a .cmd on Windows). `files` are the
    pictures of the question: `--file` attaches each to the message (checked with 2.3.2).
    `session` continues that session (`--session`), else `cont` the last one (`--continue`); both 미검증."""
    keep = ["--session", session] if session else ["--continue"] if cont else []
    return ["run", "--server", url, "--format", "json", *keep, *(["--model", model] if model else []),
            *(part for path in files for part in ("--file", str(path))), *([] if prompt is None else [prompt])]


def parse_event(line: str) -> dict | None:
    """What `_event` says of one output line, and {"session": id} when the line names its session
    (`sessionID`, at the top or in `part`; 미검증 with a real program)."""
    found = _event(line)
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return found
    if not isinstance(event, dict):
        return found
    part = event.get("part")
    session = event.get("sessionID") or (part.get("sessionID") if isinstance(part, dict) else None)
    return {**(found or {}), "session": session} if isinstance(session, str) and session else found


def _event(line: str) -> dict | None:
    """{"tool": name}, {"model": id}, {"text": ...}, {"cut": True} (a step ended at the model's length
    limit) or {"error": message} from one output line, else None."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    if event.get("type") == "error":  # e.g. an unknown variant: printed with exit code 0
        error = event.get("error")
        message = error.get("message") if isinstance(error, dict) else error
        return {"error": message[:500]} if isinstance(message, str) and message else None
    part = event.get("part")
    if "finish" in str(event.get("type", "")).lower() and isinstance(part, dict) \
            and str(part.get("reason") or part.get("finish") or "").lower() in ("length", "max_tokens", "max-tokens"):
        return {"cut": True}
    if str(event.get("type", "")).lower() in ("step_finish", "step-finish") and isinstance(part, dict):
        tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
        count = {key: tokens.get(name) for key, name in (("in", "input"), ("out", "output"))
                 if isinstance(tokens.get(name), int)}
        return {"step": count}  # one model step ended (its tokens, when given): for the 시간 내역 and the budget
    if event.get("type") == "text" and isinstance(event.get("part"), dict):
        text = event["part"].get("text")
        return {"text": text} if isinstance(text, str) else None
    if "tool" in str(event.get("type", "")).lower():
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
