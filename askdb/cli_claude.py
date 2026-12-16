"""The only place that knows Claude Code's arguments, sign-in report and output.

**Nothing here was run against a real model.** The flags exist in `claude --help` of 2.1.345 and `auth
status` of a program that is not signed in reads as below (design §13); the shapes of a run's output
follow the vendor's documentation and are stood in for by `tests/fakes/fake_claude.py`.
So every reading fails closed: what cannot be read is not taken as safe.

One question is one process (`claude -p`), the prompt on stdin. Its first event, `system/init`, names the
tools, tool servers and plugins of the run; anything there besides askdb's two tools stops it.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
from pathlib import Path

from . import ext_runtime, osdep

NAME = "claude_code"  # the settings key
COMMAND = "claude"
PRODUCT, VENDOR = "Claude Code", "Anthropic"
DEFAULT_ORIGIN = "https://api.anthropic.com"
VERSION_MARK = "Claude Code"  # `--version` says "2.1.345 (Claude Code)"; the desktop app does not
MIN_VERSION = (2, 1, 259)  # `--permission-prompts`; `--restricted` needs 2.1.248
MIN_MAJOR = MIN_VERSION[0]
EFFORTS = ("low", "medium", "high", "xhigh", "max")
INIT = True  # the run announces its tools
UNPROVEN = None  # a run says which tools it has, and anything else than askdb's stops it
TOOLS = ("mcp__askdb__run_sql", "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many",
         "mcp__askdb__find_pages", "mcp__askdb__site_search", "mcp__askdb__sitemap")
PLAIN_FLAG = "--plain"  # in the tool server's command: a question of 일반 대화, whose server offers no tool
TOOL = ext_runtime.ToolPattern(r"^mcp__askdb__(run_sql|report|read_web|read_many|find_pages|site_search|sitemap)$",
                              r"^mcp__askdb__")  # + the question's external tools
HARMLESS = frozenset({"EndConversation"})  # ends the conversation; stays listed beside tool servers
# A credential or destination put in by the environment is not "the person's own sign-in" (design §12.2).
BANNED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
              # also read by 2.1.345 (names found in the program): tokens handed over, other providers or routes
              "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
              "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR", "CLAUDE_CODE_SESSION_ACCESS_TOKEN", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
              "CLAUDE_CODE_USE_GATEWAY", "CLAUDE_CODE_USE_MANTLE", "ANTHROPIC_UNIX_SOCKET", "ANTHROPIC_CUSTOM_HEADERS",
              "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_IDENTITY_TOKEN_FILE", "AWS_BEARER_TOKEN_BEDROCK")
# The names a later version may add for the same: a key, a token or a secret, another address or route.
BANNED_PATTERN = re.compile(r"(ANTHROPIC|CLAUDE_CODE)_\w*(API_KEY|AUTH_TOKEN|ACCESS_TOKEN|IDENTITY_TOKEN|OAUTH_TOKEN|"
                            r"REFRESH_TOKEN|SECRET|BASE_URL|UNIX_SOCKET|CUSTOM_HEADERS|FILE_DESCRIPTOR|OAUTH_URL)\w*"
                            r"|CLAUDE_CODE_USE_(BEDROCK|VERTEX|FOUNDRY|ANTHROPIC_AWS|GATEWAY|MANTLE)\w*")
REQUIRED_FLAGS = ("--output-format", "--verbose", "--restricted", "--strict-mcp-config", "--mcp-config", "--tools",
                  "--disallowedTools", "--allowedTools", "--permission-mode", "--permission-prompts",
                  "--disable-slash-commands", "--no-session-persistence", "--model", "--effort")
REQUIRED_FEATURES: tuple = ()
BUILT_IN = ("Bash", "Edit", "Write", "Read", "WebFetch", "WebSearch", "Agent", "Skill", "NotebookEdit")
ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
       "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
       "DISABLE_AUTOUPDATER": "1"}
LOGIN_HINT = "터미널에서 claude 를 실행해 로그인하세요."
INSTALL = {"windows": "irm https://claude.ai/install.ps1 | iex",
           "unix": "curl -fsSL https://claude.ai/install.sh | bash"}
PRIVACY_URL = "claude.ai/settings/data-privacy-controls"
TRAINING = ("개인 요금제에서는 본인 계정의 설정이 정합니다. 켜져 있으면 전송된 내용이 모델 학습에 쓰일 수 있고 "
            f"더 오래 보관됩니다. 내부 데이터를 묻기 전에 확인하세요. 설정 위치: claude.ai › 설정 › 개인정보 ({PRIVACY_URL})")
REDUCED = "askdb의 실행에서는 사용 통계·오류 보고 전송을 끕니다. 본인의 학습 사용 설정은 바꾸지 않습니다."


def version_args() -> list[str]:
    return ["--version"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def help_args() -> list[str]:
    return ["--help"]


def features_args() -> list[str] | None:
    return None


def parse_features(text: str) -> tuple[str, ...]:
    return ()


def login_args() -> list[str]:
    return ["auth", "status"]


def parse_login(code: int | None, text: str) -> str:
    """"plan", "org", "api_key", "cloud", "none" or "unknown". Only the kind is taken: the report also
    names the account and the organisation, which go no further than this function."""
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        return "unknown" if code == 0 else "none"
    if data.get("loggedIn") is not True:
        return "none"
    if str(data.get("apiProvider") or "firstParty") != "firstParty":
        return "cloud"
    plan = str(data.get("subscriptionType") or "").lower()
    if plan in ("pro", "max", "free"):
        return "plan"
    if plan in ("team", "enterprise"):
        return "org"
    method = str(data.get("authMethod") or "").lower()
    return "api_key" if "api" in method or "console" in method else "unknown"


def home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def plan(run_dir: Path, mcp_command: list[str], model: str | None, effort: str | None,
         features: tuple = ()) -> tuple[list[str], dict[Path, str], dict[str, str]]:
    """(arguments, files to write first, environment to add) of one run. The command line holds no user
    text and no JSON: the tool server is named in a file of the run folder."""
    config = run_dir / "mcp.json"
    # 일반 대화: nothing is allowed at all (no --allowedTools); every built-in tool stays off and disallowed.
    allowed = [] if PLAIN_FLAG in mcp_command else ["--allowedTools", *TOOLS, *ext_tools()]
    argv = ["-p", "--output-format", "stream-json", "--verbose",
            "--restricted", "--strict-mcp-config", "--mcp-config", str(config),
            "--tools", "", "--disallowedTools", *BUILT_IN, *allowed,
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--disable-slash-commands", "--no-session-persistence",
            *(["--model", model] if model else []), *(["--effort", effort] if effort else [])]
    servers = {"mcpServers": {"askdb": {"command": mcp_command[0], "args": mcp_command[1:]}}}
    return argv, {config: json.dumps(servers)}, dict(ENV)


def ext_tools() -> list[str]:
    """The external tools of the running question (ext_runtime), as this program names them."""
    return [f"mcp__askdb__{name}" for name in ext_runtime.tool_names()]


def picture_input(prompt: str, pictures: list) -> tuple[list[str], str]:
    """(more arguments, stdin) of a run whose question has pictures: one user message of blocks, as
    `--input-format stream-json` reads it. Seen with 2.1.345 against a stand-in server."""
    content = [{"type": "image", "source": {"type": "base64", "media_type": picture.type,
                                            "data": base64.b64encode(picture.data).decode("ascii")}}
               for picture in pictures]
    content.append({"type": "text", "text": prompt})
    line = json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False)
    return ["--input-format", "stream-json"], line + "\n"


def _init(event: dict) -> dict:
    return {key: event.get(key) for key in ("tools", "mcp_servers", "plugins", "permissionMode", "apiKeySource")}


def built_in(plugin) -> bool:
    """A plugin that ships inside the program (2.1.345 lists four in every run, `--safe-mode` too):
    `{"name": n, "path": "builtin", "source": "n@builtin"}`. What it could add is still checked: the
    run's tools, tool servers and permission mode."""
    return (isinstance(plugin, dict) and plugin.get("path") == "builtin" and isinstance(plugin.get("name"), str)
            and plugin.get("source") == f"{plugin['name']}@builtin")


def parse_event(line: str) -> dict | None:
    """What one output line says, as any of: {"init": …}, {"tools": [names called]}, {"text": …},
    {"model": id}, {"cut": True}, {"error": message}, {"done": {"ok", "text"}}."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    kind, sub = event.get("type"), event.get("subtype")
    if kind == "system":
        if sub == "init":
            model = event.get("model")
            return {"init": _init(event), **({"model": model} if isinstance(model, str) else {})}
        if sub == "api_retry" and isinstance(event.get("error"), str):
            return {"retry": event["error"][:200]}
        return None
    if kind == "assistant":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        found: dict = {}
        tools = [str(block.get("name") or block.get("type")) for block in content
                 if isinstance(block, dict) and "tool_use" in str(block.get("type"))]
        if tools:
            found["tools"] = tools
        text = "".join(block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"
                       and isinstance(block.get("text"), str))
        if text:
            found["text"] = text
        if message.get("stop_reason") == "max_tokens":
            found["cut"] = True
        if isinstance(event.get("error"), str):
            found["retry"] = event["error"][:200]
        return found or None
    if kind == "result":
        text = event.get("result") if isinstance(event.get("result"), str) else ""
        ok = sub == "success" and event.get("is_error") is not True
        found = {"done": {"ok": ok, "text": text}}
        if not ok:
            said = event.get("api_error") if isinstance(event.get("api_error"), str) else ""
            found["error"] = " ".join(part for part in (text or str(sub), said) if part)[:500]
        return found
    return None


def check_init(init: dict, company_env: bool = False, plain: bool = False) -> tuple[list[str], list[str]]:
    """(what is there that may not be, what of askdb's is not there) of the announced run. With the company
    environment the person agreed to, a key from it is expected: what the run reports is recorded instead.
    `plain` (일반 대화): no tool may be there, askdb's own included; only askdb's server must be connected."""
    expected = () if plain else TOOLS
    picked = () if plain else ext_tools()  # the external tools picked for this question: may be there
    tools, servers, plugins = init.get("tools"), init.get("mcp_servers"), init.get("plugins")
    if not (isinstance(tools, list) and all(isinstance(t, str) for t in tools) and isinstance(plugins, list)
            and isinstance(servers, list) and all(isinstance(s, dict) for s in servers)):
        return ["도구 목록을 읽을 수 없는 실행"], []
    found = [f"허용되지 않은 도구({t[:60]})" for t in tools if t not in expected and t not in picked and t not in HARMLESS]
    found += [f"다른 도구 서버({str(s.get('name'))[:60]})" for s in servers if s.get("name") != "askdb"]
    found += [f"플러그인({str(p.get('name') if isinstance(p, dict) else p)[:60]})" for p in plugins if not built_in(p)]
    if init.get("permissionMode") not in (None, "dontAsk"):
        found.append(f"다른 권한 방식({str(init['permissionMode'])[:40]})")
    if init.get("apiKeySource") not in (None, "none") and not company_env:  # a key, not the person's sign-in, would pay for the run
        found.append(f"API 키로 실행됨({str(init['apiKeySource'])[:40]})")
    connected = any(s.get("name") == "askdb" and s.get("status") == "connected" for s in servers)
    missing = [] if connected else ["askdb"]
    missing += [t for t in expected if t not in tools]
    return found, missing


ERRORS = (
    (r"authentication|not logged in|/login|invalid api key|oauth|401", "로그인이 만료됐거나 로그인되어 있지 않습니다. " + LOGIN_HINT),
    (r"rate.?limit|usage limit|limit reached|429|overloaded", "사용 한도에 도달했거나 서비스가 붐빕니다. 잠시 뒤 다시 하세요."),
    (r"billing|credit balance", "계정의 결제 상태를 확인하세요."),
    (r"model.{0,80}(not|access|exist|available)|model_not_found", "이 계정에서 쓸 수 없는 모델입니다. 설정의 모델을 바꾸세요."),
    (r"policy|organi[sz]ation|managed", "조직 정책으로 차단됐습니다."),
)


def explain(error: str | None) -> str | None:
    return next((said for pattern, said in ERRORS if error and re.search(pattern, error, re.IGNORECASE)), None)


# --- what the settings screen offers and what a run's end says ------------------------------------

ALIASES = ("opus", "sonnet", "haiku")  # when `--help` names none


def aliases(help_text: str) -> list[str]:
    """The model aliases `--help` names (2.1.345: "Use an alias for the latest model (e.g. 'fable',
    'opus', or 'sonnet') or a model's full name"), else the long-standing three."""
    match = re.search(r"--model <\w+>(.{0,600}?)(?:\n\s*-|\Z)", help_text, re.DOTALL)
    named = re.findall(r"'([a-z][a-z0-9.-]{1,30})'", match.group(1)) if match else []
    return list(dict.fromkeys(named or ALIASES))


LIMIT = re.compile(r"usage limit|limit reached|hit your (?:usage )?limit|rate.?limit|\b429\b|out of (?:extra )?usage|"
                   r"(?:weekly|session|5-hour|daily) limit|quota", re.IGNORECASE)
BUSY = re.compile(r"overloaded|\b529\b", re.IGNORECASE)
RESET = re.compile(r"limit reached\|(\d{10})")  # an older form ends with the time the limit lifts


def limit_of(text: str | None) -> tuple[str | None, float | None]:
    """("limit" or "busy" or None, the epoch second it lifts when the message says)."""
    if not text:
        return None, None
    if LIMIT.search(text):
        reset = RESET.search(text)
        return "limit", float(reset.group(1)) if reset else None
    return ("busy", None) if BUSY.search(text) else (None, None)


# Left behind by a Claude Code session that started askdb (a terminal inside it, the desktop app): they
# would change how the started program signs in (CLAUDE_CODE_SIMPLE skips the sign-in) or who it reports
# to. Not the person's settings folder. A credential among them has already refused the connection.
KEPT = frozenset({"CLAUDE_CONFIG_DIR"})


def inherited(name: str) -> bool:
    return name not in KEPT and (name == "CLAUDECODE" or name.startswith(("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_"))
                                 or name in ("CLAUDE_PID", "CLAUDE_EFFORT"))


# --- settings an administrator put on this PC ---------------------------------------------------

MANAGED_KEYS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh")
MANAGED_ROUTE = ("관리자 설정({path})이 이 앱에 API 키나 다른 연결 경로({what})를 지정합니다. 이 연결은 본인이 로그인한 "
                 "계정으로만 쓰므로 사용할 수 없습니다. IT 담당자에게 확인하세요.")
MANAGED_UNREAD = ("관리자 설정 파일({path})을 읽을 수 없어 안전한지 확인하지 못했습니다. 이 연결은 쓸 수 없습니다. "
                  "IT 담당자에게 확인하세요.")


def managed_files() -> list[Path]:
    """The managed-settings files of this PC as the vendor documents their places (not verified on
    Windows); the registry and macOS profiles are not read."""
    if osdep.WINDOWS:
        roots = [Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "ClaudeCode",
                 Path(os.environ.get("ProgramData") or r"C:\ProgramData") / "ClaudeCode"]
    elif osdep.macos():
        roots = [Path("/Library/Application Support/ClaudeCode")]
    else:
        roots = [Path("/etc/claude-code")]
    found = []
    for root in roots:
        found += [root / "managed-settings.json"] if (root / "managed-settings.json").is_file() else []
        with contextlib.suppress(OSError):
            found += sorted(p for p in (root / "managed-settings.d").glob("*.json") if p.is_file())
    return found


def managed_problem(files: list[Path] | None = None) -> str | None:
    """Why managed settings refuse the connection: they give the app a key, a helper that makes one,
    or a credential or address through `env`. Only names are looked at; no value is kept or shown."""
    for path in managed_files() if files is None else files:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return MANAGED_UNREAD.format(path=path)
        if not isinstance(data, dict):
            return MANAGED_UNREAD.format(path=path)
        what = [key for key in MANAGED_KEYS if data.get(key)]
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        what += [name for name in env if isinstance(name, str) and (name in BANNED_ENV or BANNED_PATTERN.fullmatch(name))]
        if what:
            return MANAGED_ROUTE.format(path=path, what=", ".join(what[:3]))
    return None
