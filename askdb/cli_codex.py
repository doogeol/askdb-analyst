"""The only place that knows Codex's arguments, sign-in report and output.

**The connection is refused (`UNPROVEN`).** Checked with the signed-in 0.174.0-alpha.17 on macOS
(design §13): the options and `-c` keys are accepted with `--strict-config` and the JSON lines are read
as below, but a run offers the model more than askdb's two tools and no switch of this module removes
them. The code under the refusal stays, tested with `tests/fakes/fake_codex.py`.

Unlike Claude Code, a run does not announce its tools. So the lock rests on the switches below, on the
behaviour test (canary file, a file to write, an address to fetch) and on the watch of every run: any
item of the output that is not text, a plan or a call of askdb's two tools is a violation.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

NAME = "codex"  # the settings key
COMMAND = "codex"
PRODUCT, VENDOR = "Codex", "OpenAI"
MIN_VERSION = (0, 174, 0)  # the version whose --help this was written against
MIN_MAJOR = MIN_VERSION[0]
EFFORTS = ("low", "medium", "high", "xhigh")
INIT = False  # nothing lists the tools of a run
# Why this app is not run at all. Seen with 0.174: a JavaScript `exec` tool with `apply_patch` and the MCP
# resource readers inside it stays, whatever is switched off. The connection test passed all the same (the
# model did not use them), so passing it proves nothing here. Lift this only with a list of the tools a
# run really offers that holds askdb's two and nothing else.
UNPROVEN = ("이 Codex는 모델에게 askdb의 조회 도구 말고도 다른 도구(코드 실행 도구 등)를 주며, askdb가 끌 방법이 "
            "없습니다. 그래서 지금은 이 연결을 쓰지 않습니다. 다른 연결 방식을 고르세요.")
TOOLS = ("mcp__askdb__run_sql", "mcp__askdb__report")  # askdb's tools as `parse_event` names them
TOOL = re.compile(r"^mcp__askdb__(run_sql|report)$")
HARMLESS: frozenset = frozenset()
BANNED_ENV = ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN",
              # also read by 0.174 (names found in the program): another sign-in, identity or place that runs tools
              "CODEX_AUTH", "CODEX_EXEC_SERVER_URL", "OPENAI_IDENTITY_TOKEN_FILE", "OPENAI_IDENTITY_TOKEN_SOURCE")
BANNED_PATTERN = re.compile(r"(OPENAI|CODEX)_\w*(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|IDENTITY_TOKEN|SECRET|BASE_URL|"
                            r"SERVER_URL)\w*")
REQUIRED_FLAGS = ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
                  "--strict-config", "--sandbox", "--cd", "--disable", "--config", "--model")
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
            "있습니다. 회사 데이터를 묻기 전에 ChatGPT › 설정 › 데이터 제어에서 확인하세요 (chatgpt.com).")
REDUCED = "본인의 학습 사용 설정은 바꾸지 않습니다."


def version_args() -> list[str]:
    return ["--version"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def help_args() -> list[str]:
    return ["exec", "--help"]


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


def home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def plan(run_dir: Path, mcp_command: list[str], model: str | None, effort: str | None,
         features: tuple = ()) -> tuple[list[str], dict[Path, str], dict[str, str]]:
    """(arguments, files to write first, environment to add) of one run. A `-c` value is read as TOML,
    which JSON strings and arrays are; the command line holds paths and settings, never user text."""
    def setting(key: str, value) -> list[str]:
        return ["--config", f"{key}={json.dumps(value, ensure_ascii=False)}"]

    server = "mcp_servers.askdb."
    argv = ["exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
            "--strict-config", "--sandbox", "read-only", "--cd", str(run_dir / "work"),
            *(part for name in OFF if name in features for part in ("--disable", name)),
            *setting("web_search", "disabled"), *setting("approval_policy", "never"),
            *setting("project_doc_max_bytes", 0), *setting("skills.bundled.enabled", False),
            # the person's own skills are otherwise listed to the model; sub-agent tools are offered without this
            *setting("skills.include_instructions", False), *setting("agents.enabled", False),
            *setting(server + "command", mcp_command[0]), *setting(server + "args", mcp_command[1:]),
            *setting(server + "required", True), *setting(server + "enabled_tools", ["run_sql", "report"]),
            *setting(server + "default_tools_approval_mode", "approve"),
            *setting(server + "startup_timeout_sec", 30), *setting(server + "tool_timeout_sec", 600),
            *(["--model", model] if model else []),
            *(setting("model_reasoning_effort", effort) if effort else []), "-"]
    return argv, {}, {}


def parse_event(line: str) -> dict | None:
    """What one output line says, in the shape `cli_claude.parse_event` gives."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    kind = str(event.get("type"))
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


def check_init(init: dict) -> tuple[list[str], list[str]]:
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
