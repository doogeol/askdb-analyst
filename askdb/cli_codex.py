"""The only place that knows Codex's arguments, sign-in report and output.

Unlike Claude Code, a run does not announce its tools, and the catalog's models offer a code-running
tool that no switch removes. So (design §14):

- every run gets a model catalog of its own, the bundled one with those capabilities taken out;
- the connection test runs the program once against a stand-in on this PC, without a credential, and
  accepts the connection only when the request holds nothing but `ALLOWED` and the MCP resource readers
  find nothing to read; the same check, which costs no request to the vendor, is repeated once in every
  askdb process before its first question;
- every run is watched: any item of the output that is not text, a plan or a call of askdb's two tools
  is a violation.

What the vendor's own service may add on its side is not seen by this.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import ext_runtime, waits

NAME = "codex"  # the settings key
COMMAND = "codex"
PRODUCT, VENDOR = "Codex", "OpenAI"
DEFAULT_ORIGIN = "https://api.openai.com"
MIN_VERSION = (0, 174, 0)  # the version whose --help this was written against
MIN_MAJOR = MIN_VERSION[0]
EFFORTS = ("low", "medium", "high", "xhigh")
INIT = False  # nothing lists the tools of a run
UNPROVEN = None  # a text here refuses the connection before anything but `--version` is run
CATALOG_FILE = "models.json"  # in the run folder
WEB = ("read_web", "read_many", "find_pages", "site_search", "sitemap")  # live reading (design-live-web §14)
TOOLS = ("mcp__askdb__run_sql", "mcp__askdb__report", *(f"mcp__askdb__{n}" for n in WEB))  # as `parse_event` names them
TOOL = ext_runtime.ToolPattern(r"^mcp__askdb__(run_sql|report|read_web|read_many|find_pages|site_search|sitemap)$",
                              r"^mcp__askdb__")  # + the question's external tools
# The MCP resource readers, which no switch removes: the check of a run's tools has shown that they find
# nothing to read and that no other server is attached. A call of them ends nothing; anything else does.
HARMLESS = frozenset(f"mcp__codex__{name}" for name in ("list_mcp_resources", "list_mcp_resource_templates",
                                                       "read_mcp_resource"))
BANNED_ENV = ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN",
              # also read by 0.174 (names found in the program): another sign-in, identity or place that runs tools
              "CODEX_AUTH", "CODEX_EXEC_SERVER_URL", "OPENAI_IDENTITY_TOKEN_FILE", "OPENAI_IDENTITY_TOKEN_SOURCE")
BANNED_PATTERN = re.compile(r"(OPENAI|CODEX)_\w*(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|IDENTITY_TOKEN|SECRET|BASE_URL|"
                            r"SERVER_URL)\w*")
REQUIRED_FLAGS = ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
                  "--strict-config", "--sandbox", "--cd", "--disable", "--config", "--model")
# What `exec resume` must offer for a session to be kept (design-keep-session §6.2). It has no `--sandbox`
# and no `--cd`: the sandbox is set by `--config sandbox_mode`, the folder by the process's own cwd.
RESUME_FLAGS = ("--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--strict-config",
                "--disable", "--config", "--model")
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# Switched off when this build lists them; without the first two there is no lock to speak of.
REQUIRED_FEATURES = ("shell_tool", "unified_exec")
OFF = (*REQUIRED_FEATURES, "view_image", "apps", "plugins", "hooks", "multi_agent", "image_generation",
       "browser_use", "computer_use", "in_app_browser", "tool_suggest", "sleep_tool", "goals", "memories",
       # on by default in 0.174: more browser and automation reach, tool servers a skill asks for, plugins
       # fetched from elsewhere, a background program that would outlive the stopped run
       "browser_use_external", "browser_use_full_cdp_access", "in_app_local_automation",
       "skill_mcp_dependency_install", "remote_plugin", "daemon_auto_start")
QUIET_ITEMS = frozenset({"agent_message", "reasoning", "todo_list", "error"})  # nothing runs for these
LOGIN_HINT = "터미널에서 codex login 을 실행해 로그인하세요."
INSTALL = {"windows": "https://learn.chatgpt.com/docs/cli 의 Windows 설치 안내를 따르세요.",
           "unix": "curl -fsSL https://chatgpt.com/codex/install.sh | sh"}
TRAINING = ("개인 계정에서는 본인 계정의 데이터 제어 설정이 정합니다. 켜져 있으면 전송된 내용이 모델 개선에 쓰일 수 "
            "있습니다. 내부 데이터를 묻기 전에 ChatGPT › 설정 › 데이터 제어에서 확인하세요 (chatgpt.com).")
REDUCED = "본인의 학습 사용 설정은 바꾸지 않습니다."


def version_args() -> list[str]:
    return ["--version"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def help_args() -> list[str]:
    return ["exec", "--help"]


def resume_help_args() -> list[str]:
    return ["exec", "resume", "--help"]


def features_args() -> list[str]:
    return ["features", "list"]


def parse_features(text: str) -> tuple[str, ...]:
    """The names, one per line with their stage and state."""
    found = (re.match(r"([a-z][a-z0-9_]*)\s+\S.*\b(true|false)\s*$", line) for line in text.splitlines())
    return tuple(match.group(1) for match in found if match)


def login_args() -> list[str]:
    return ["login", "status"]


def parse_login(code: int | None, text: str) -> str:
    """Only the kind: the report may show part of a key."""
    low = text.lower()
    if code != 0 or "not logged in" in low:
        return "none"
    if "chatgpt" in low:
        return "plan"
    return "api_key" if "api key" in low else "unknown"


# --- the model catalog of a run -------------------------------------------------------------

DROPPED = ("tool_mode", "multi_agent_version", "apply_patch_tool_type")  # code tool, sub-agents, file edits


def catalog_args() -> list[str]:
    # The signed-in account's list, which the program keeps itself. The one shipped in the program names
    # models an account may not have, and its first one is what a run without `--model` would take.
    return ["debug", "models"]


def restrict_catalog(text: str) -> str | None:
    """The catalog without what gives a model more tools; None when it cannot be read."""
    try:
        catalog = json.JSONDecoder().raw_decode(text, text.index("{"))[0]
        models = catalog["models"]
        if not models or not all(isinstance(model, dict) and model.get("slug") for model in models):
            return None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    for model in models:
        for key in DROPPED:
            model.pop(key, None)
        model["experimental_supported_tools"] = []
        model["supports_search_tool"] = False  # otherwise askdb's tools hide behind a tool that searches for tools
    return json.dumps(catalog, ensure_ascii=False)


# --- what a run offers the model ------------------------------------------------------------

READERS = ("list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource")  # of the tool servers
OURS = ("mcp__askdb.run_sql", "mcp__askdb.report", *(f"mcp__askdb.{n}" for n in WEB))
ALLOWED = frozenset((*OURS, *READERS, "request_user_input"))  # the last one has nobody to ask in `exec`
NAMESPACES = ("functions", "mcp__askdb")
BODY_KEYS = frozenset({"client_metadata", "include", "input", "instructions", "model", "parallel_tool_calls",
                       "prompt_cache_key", "reasoning", "service_tier", "store", "stream", "text", "tool_choice",
                       "tools"})
INPUT_TYPES = frozenset({"message", "additional_tools", "function_call", "function_call_output", "reasoning"})
CREDENTIAL_HEADERS = re.compile(r"authorization|cookie|api-?key|account-id|token", re.IGNORECASE)
# The stand-in asks for these two without a server's name, so every attached server answers.
ASKED = (("list_mcp_resources", {"resources": []}), ("list_mcp_resource_templates", {"resourceTemplates": []}))


def stand_in_args(argv: list[str], url: str) -> list[str]:
    """The arguments of a run, sent to `url` instead of the vendor. No credential goes with them."""
    provider = "model_providers.askdbcheck."
    settings = {"model_provider": "askdbcheck", provider + "name": "askdbcheck", provider + "base_url": url,
                provider + "wire_api": "responses", provider + "request_max_retries": 0,
                provider + "stream_max_retries": 0}
    assert argv[-1] == "-"
    return [*argv[:-1], *(part for key, value in settings.items()
                          for part in ("--config", f"{key}={json.dumps(value)}")), "-"]


def stand_in_reply(number: int) -> str:
    """The event stream that answers the request `number` (from 0): first the two calls, then the end."""
    events = [{"type": "response.created", "response": {"id": "r"}}]
    if number == 0:
        events += [{"type": "response.output_item.done", "item": {
            "type": "function_call", "call_id": f"askdb{i}", "name": name, "arguments": "{}"}}
            for i, (name, _) in enumerate(ASKED)]
    usage = {"input_tokens": 0, "input_tokens_details": None, "output_tokens": 0, "output_tokens_details": None,
             "total_tokens": 0}
    events.append({"type": "response.completed", "response": {"id": "r", "usage": usage}})
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def _names(tools: list, space: str = "") -> list[str]:
    names = []
    for tool in tools:
        kind, name = tool.get("type"), tool.get("name")
        if kind == "namespace" and name in NAMESPACES and space in ("", "functions."):
            names += _names(tool["tools"], f"{name}.")
        elif kind == "function" and isinstance(name, str):
            names.append(name if space == "functions." else space + name)
        else:  # a hosted tool has a type and no name
            names.append(f"{space}{name or kind}" + ("" if kind == "function" else f" ({kind})"))
    return names


def judge(requests: list) -> str | None:
    """Why the connection is refused, from what the stand-in received as (header names, body) pairs; None
    when the offered tools are all allowed and there is nothing to read. Anything unexpected refuses."""
    try:
        if any(CREDENTIAL_HEADERS.search(header) for headers, _ in requests for header in headers):
            return "확인용 요청에 계정 정보가 실렸습니다."
        offered, answers = set(), {}
        for _, raw in requests:
            body = json.loads(raw)
            if not set(body) <= BODY_KEYS:
                return "요청에 모르는 항목이 있습니다: " + ", ".join(sorted(set(body) - BODY_KEYS))[:200]
            offered.update(_names(body.get("tools") or []))
            for item in body["input"]:
                kind = item.get("type")
                if kind not in INPUT_TYPES:
                    return f"요청에 모르는 항목이 있습니다: {str(kind)[:80]}"
                if kind == "additional_tools":
                    offered.update(_names(item["tools"]))
                elif kind == "function_call_output":
                    answers[item["call_id"]] = item["output"]
        if extra := sorted(offered - ALLOWED):
            return "허용하지 않은 도구가 있습니다: " + ", ".join(extra)[:300]
        if missing := sorted(set(OURS) - offered):
            return "askdb의 조회 도구가 요청에 없습니다: " + ", ".join(missing)
        for i, (name, empty) in enumerate(ASKED):
            if json.loads(answers[f"askdb{i}"]) != empty:
                return f"도구 서버에 읽을 수 있는 자료가 있습니다 ({name})."
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return "도구 목록을 읽지 못했습니다."
    return None


def home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def session_files(home: Path, cwd: Path, session_id: str) -> list[Path]:
    """The rollout files of the session under `home`/sessions: `rollout-<time>-<id>.jsonl`, or the `.zst`
    Codex makes of an old one. Only the exact id counts; `cwd` is not part of the name."""
    if not SESSION_ID.fullmatch(session_id or ""):
        return []
    ends = (f"-{session_id}.jsonl", f"-{session_id}.jsonl.zst")
    return sorted(Path(root) / name for root, _, names in os.walk(Path(home) / "sessions") for name in names
                  if name.startswith("rollout-") and name.endswith(ends))


def plan(run_dir: Path, mcp_command: list[str], model: str | None, effort: str | None,
         features: tuple = (), session: tuple[str, str] | None = None) -> tuple[list[str], dict[Path, str], dict[str, str]]:
    """(arguments, files to write first, environment to add) of one run. A `-c` value is read as TOML,
    which JSON strings and arrays are; the command line holds paths and settings, never user text.
    `session`: ("start", _) keeps the session (Codex names it itself: `thread.started`); ("resume", id)
    continues it, and the caller must start the process in `run_dir`/work."""
    def setting(key: str, value) -> list[str]:
        return ["--config", f"{key}={json.dumps(value, ensure_ascii=False)}"]

    server = "mcp_servers.askdb."
    # every switch and setting of a run: a resumed one gets exactly these again
    locks = [*(part for name in OFF if name in features for part in ("--disable", name)),
            *setting("web_search", "disabled"), *setting("approval_policy", "never"),
            *setting("project_doc_max_bytes", 0), *setting("skills.bundled.enabled", False),
            # the person's own skills are otherwise listed to the model; sub-agent tools are offered without this
            *setting("skills.include_instructions", False), *setting("agents.enabled", False),
            *setting(server + "command", mcp_command[0]), *setting(server + "args", mcp_command[1:]),
             *setting(server + "required", True),
             # 일반 대화 (`--plain` in the server's command): no tool of askdb's is enabled, and the server offers none
             *setting(server + "enabled_tools", [] if "--plain" in mcp_command
                     else ["run_sql", "report", *WEB, *ext_runtime.tool_names()]),
            *setting(server + "default_tools_approval_mode", "approve"),
            *setting("model_catalog_json", str(run_dir / CATALOG_FILE)),
            # 설정 › 답변 › 시간 제한: 'askdb 도구 연결' and 'Codex 도구 호출'; 제한 없음 is the most askdb sends
            *setting(server + "startup_timeout_sec", int(waits.get("tool_server_start") or waits.CODEX_MOST)),
            *setting(server + "tool_timeout_sec", int(waits.get("codex_tool") or waits.CODEX_MOST)),
            *(["--model", model] if model else []),
            *(setting("model_reasoning_effort", effort) if effort else []), "-"]
    checks = ["--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--strict-config"]
    how, ident = session or ("oneshot", "")
    if how == "resume":
        head = ["exec", "resume", ident, "--json", *checks, "--config", 'sandbox_mode="read-only"']
    else:
        head = ["exec", "--json", *([] if how == "start" else ["--ephemeral"]), *checks,
                "--sandbox", "read-only", "--cd", str(run_dir / "work")]
    return [*head, *locks], {}, {}


def parse_event(line: str) -> dict | None:
    """What one output line says, in the shape `cli_claude.parse_event` gives."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    kind = str(event.get("type"))
    if kind == "thread.started" and isinstance(event.get("thread_id"), str):
        return {"session": event["thread_id"]}
    if kind.startswith("item."):
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        what = str(item.get("type") or item.get("item_type"))
        if what == "mcp_tool_call":
            return {"tools": [f"mcp__{item.get('server')}__{item.get('tool')}"]}
        if what == "agent_message" and kind == "item.completed" and isinstance(item.get("text"), str):
            return {"text": item["text"], "last": item["text"]}
        if what in QUIET_ITEMS:
            return None
        return {"tools": [what]}
    if kind == "turn.completed":
        return {"done": {"ok": True, "text": None}}
    if kind == "turn.failed":
        error = event.get("error")
        message = str(error.get("message") if isinstance(error, dict) else error)[:500]
        return {"done": {"ok": False, "text": None}, "error": message}
    if kind == "error":  # also said while it reconnects
        return {"retry": str(event.get("message"))[:500]}
    return None


def check_init(init: dict, company_env: bool = False, plain: bool = False) -> tuple[list[str], list[str]]:
    return [], []


ERRORS = (
    (r"not logged in|unauthorized|401|login|authentication", "로그인이 만료됐거나 로그인되어 있지 않습니다. " + LOGIN_HINT),
    (r"rate.?limit|usage limit|limit reached|429|quota|overloaded", "사용 한도에 도달했거나 서비스가 붐빕니다. 잠시 뒤 다시 하세요."),
    (r"billing|credit balance", "계정의 결제 상태를 확인하세요."),
    (r"model.{0,80}(not|access|exist|available|supported)", "이 계정에서 쓸 수 없는 모델입니다. 설정의 모델을 바꾸세요."),
    (r"policy|organi[sz]ation|managed|requirements\.toml", "조직 정책으로 차단됐습니다."),
    (r"unknown (field|configuration)|invalid configuration", "이 버전은 askdb의 제한 설정을 알아듣지 못합니다. 진단 결과를 보내 주세요."),
)


def explain(error: str | None) -> str | None:
    return next((said for pattern, said in ERRORS if error and re.search(pattern, error, re.IGNORECASE)), None)
