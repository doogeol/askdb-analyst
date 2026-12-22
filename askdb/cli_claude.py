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
MIN_VERSION = (2, 1, 259)  # `--permission-prompts`
MIN_MAJOR = MIN_VERSION[0]
EFFORTS = ("low", "medium", "high", "xhigh", "max")
INIT = True  # the run announces its tools
# docs/claude-always-run.md: no probe, version, sign-in report or test keeps a run from starting; arguments the
# installed build refuses are reduced (claude_compat) and the run's own watch keeps the locks.
ALWAYS_RUN = True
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
REQUIRED_FLAGS = ("--output-format", "--verbose", "--strict-mcp-config", "--mcp-config", "--tools",
                  "--disallowedTools", "--allowedTools", "--permission-mode", "--permission-prompts",
                  "--disable-slash-commands", "--no-session-persistence", "--model", "--effort")
REQUIRED_FEATURES: tuple = ()
# Keeping a session (design-keep-session §6.1): a capability looked up in `--help`, not a condition of the
# connection, so not among REQUIRED_FLAGS.
KEEP_FLAGS = ("--session-id", "--resume")
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
BUILT_IN = ("Bash", "Edit", "Write", "Read", "WebFetch", "WebSearch", "Agent", "Skill", "NotebookEdit", "Glob", "Grep",
            "LS", "MultiEdit", "Task", "TodoWrite", "BashOutput", "KillShell", "NotebookRead",
            # 0.8.10.1: the person's allow rules load now; names of newer builds (Windows shell and others) are denied too
            "PowerShell", "LSP", "Monitor", "ListMcpResourcesTool", "ReadMcpResourceTool")
ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
       "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
       "DISABLE_AUTOUPDATER": "1"}
# Where the run's key came from that is the person's own sign-in: their login, or a helper in their own settings.
OWN_SIGN_IN = (None, "none", "apiKeyHelper", "/login managed key")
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
         features: tuple = (), session: tuple[str, str] | None = None) -> tuple[list[str], dict[Path, str], dict[str, str]]:
    """(arguments, files to write first, environment to add) of one run. The command line holds no user
    text and no JSON: the tool server is named in a file of the run folder."""
    config = run_dir / "mcp.json"
    keep = ["--no-session-persistence"]
    if session is not None:  # ("start", id askdb made) or ("resume", id); all else stays as it is
        how, ident = session
        keep = [{"start": "--session-id", "resume": "--resume"}[how], ident]
    # 일반 대화: nothing is allowed at all (no --allowedTools); every built-in tool stays off and disallowed.
    allowed = [] if PLAIN_FLAG in mcp_command else ["--allowedTools", *TOOLS, *ext_tools()]
    # No `--restricted` (0.8.10.1): it makes the program ignore the person's own settings files, and a sign-in kept
    # there (apiKeyHelper, a work login) then fails as "not logged in". The program runs as it is: their user and
    # managed settings load as the program decides (hooks and plugins included, never turned off by askdb; a hook that
    # runs is said in the 근거). The locks below and the watch of the run keep it to askdb's tools.
    argv = ["-p", "--output-format", "stream-json", "--verbose",
            "--strict-mcp-config", "--mcp-config", str(config),
            "--tools", "", "--disallowedTools", *BUILT_IN, *allowed,
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--disable-slash-commands", *keep,
            *(["--model", model] if model else []), *(["--effort", effort] if effort else [])]
    servers = {"mcpServers": {"askdb": {"command": mcp_command[0], "args": mcp_command[1:]}}}
    return argv, {config: json.dumps(servers)}, dict(ENV)


def session_files(home: Path, cwd: Path, session_id: str) -> list[Path]:
    """The transcript of the session `session_id` that exists under `home`, matched by its exact name.
    The folder of a run is its resolved path with every character but letters and digits as "-" (read off
    the folder names on this PC); a very long path may be named otherwise, so the exact name is then
    looked for in every project folder."""
    if not SESSION_ID.fullmatch(session_id or ""):
        return []
    name, projects = f"{session_id}.jsonl", Path(home) / "projects"
    direct = projects / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)) / name
    if direct.is_file():
        return [direct]
    with contextlib.suppress(OSError):
        return sorted(folder / name for folder in projects.iterdir() if (folder / name).is_file())
    return []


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


# Structured errors may carry private request bodies. Keep only known status codes and error names
# for explain(), limit_of() and retry.classify(), including a refusal alongside a transient error.
_ERROR_SIGNAL = re.compile(
    r"\b(?:400|401|403|404|413|422|429|500|502|503|504|529|authentication(?:_error|_failed)?|no_credential|"
    r"not logged in|invalid api key|permission_error|invalid_request_error|model_not_found|billing_error|"
    r"quota|rate[ _-]?limit(?:_error)?|usage limit|limit reached|too many requests|overloaded(?:_error)?|"
    r"api_error|server_error|timeout|timed out|connection error|"
    r"ECONNRESET|ETIMEDOUT|EAI_AGAIN|fetch failed|prompt is too long)\b", re.IGNORECASE)
_STATUS_FIELDS = ("status", "status_code", "error_status", "code")


def _error_signals(event: dict) -> str:
    errors = event.get("errors")
    items = [event.get("error"), event.get("api_error"), *(errors[:16] if isinstance(errors, list) else [])]
    fields = (*_STATUS_FIELDS, "message")
    values = [event.get(k) for k in (*fields, "result")]
    for item in items:
        if isinstance(item, dict):
            values.extend(item.get(k) for k in ("type", *fields))
        else:
            values.append(item)
    signals = dict.fromkeys(word.lower() for value in values if isinstance(value, (str, int))
                            for word in _ERROR_SIGNAL.findall(str(value)[:1000]))
    return " ".join("authentication_error" if s == "no_credential" else s for s in signals)


def parse_event(line: str) -> dict | None:
    """What one output line says, as any of: {"init": …}, {"tools": [names called]}, {"text": …},
    {"tool_calls": [(id, name)]}, {"tool_results": [(id, is_error)]},
    {"model": id}, {"cut": True}, {"error": message}, {"done": {"ok", "text"}}, {"session": id} (with "init"),
    {"compacted": True} (the program shortened the conversation itself)."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    kind, sub = event.get("type"), event.get("subtype")
    if kind == "error":
        return {"error": _error_signals(event) or "unknown_error"}
    if kind == "system":
        if sub == "init":
            model, session = event.get("model"), event.get("session_id")
            return {"init": _init(event), **({"model": model} if isinstance(model, str) else {}),
                    **({"session": session} if isinstance(session, str) else {})}
        if sub == "compact_boundary":
            return {"compacted": True}
        if isinstance(sub, str) and sub.startswith("hook"):  # a hook of the person's or the managed settings ran
            name = event.get("hook_name") or event.get("hook_event") or event.get("name") or sub
            return {"hook": str(name)[:80]}
        if sub == "api_retry":
            if reason := _error_signals(event):
                return {"retry": reason}
            if isinstance(event.get("error"), str):
                return {"retry": event["error"][:200]}
        return None
    if kind == "assistant":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        found: dict = {}
        uses = [block for block in content if isinstance(block, dict) and "tool_use" in str(block.get("type"))]
        tools = [str(block.get("name") or block.get("type")) for block in uses]
        if tools:
            found["tools"] = tools
            # only the program's own calls get a result to judge by; a server-side one (web search) has none
            found["tool_calls"] = [(block.get("id") if isinstance(block.get("id"), str) else None, name)
                                   for block, name in zip(uses, tools) if block.get("type") == "tool_use"]
        text = "".join(block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"
                       and isinstance(block.get("text"), str))
        if text:
            found["text"] = text
        if message.get("stop_reason") == "max_tokens":
            found["cut"] = True
        if isinstance(event.get("error"), str):
            found["retry"] = event["error"][:200]
        elif isinstance(event.get("error"), dict) and (reason := _error_signals(event)):
            found["retry"] = reason
        return found or None
    if kind == "user":  # what a tool answered: (tool_use id, is_error). A refused call comes back as an error
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        results = [(block.get("tool_use_id"), block.get("is_error") is True) for block in content
                   if isinstance(block, dict) and block.get("type") == "tool_result"]
        return {"tool_results": results} if results else None
    if kind == "result":
        text = event.get("result") if isinstance(event.get("result"), str) else ""
        ok = sub == "success" and event.get("is_error") is not True
        found = {"done": {"ok": ok, "text": text}}
        if not ok:
            if (event.get("errors") or event.get("error") or isinstance(event.get("api_error"), (dict, int))
                    or any(event.get(k) for k in _STATUS_FIELDS)):
                found["error"] = _error_signals(event) or "unknown_error"
            else:  # older versions report a single diagnostic line, e.g. "Not logged in · Please run /login"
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
    if not (isinstance(tools, list) and all(isinstance(t, str) for t in tools)
            and isinstance(servers, list) and all(isinstance(s, dict) for s in servers)):
        return ["도구 목록을 읽을 수 없는 실행"], []
    found = [f"허용되지 않은 도구({t[:60]})" for t in tools if t not in expected and t not in picked and t not in HARMLESS]
    found += [f"다른 도구 서버({str(s.get('name'))[:60]})" for s in servers if s.get("name") != "askdb"]
    if init.get("permissionMode") not in (None, "dontAsk"):
        found.append(f"다른 권한 방식({str(init['permissionMode'])[:40]})")
    if init.get("apiKeySource") not in OWN_SIGN_IN and not company_env:  # a key, not the person's sign-in, would pay for the run
        found.append(f"API 키로 실행됨({str(init['apiKeySource'])[:40]})")
    connected = any(s.get("name") == "askdb" and s.get("status") == "connected" for s in servers)
    missing = [] if connected else ["askdb"]
    missing += [t for t in expected if t not in tools]
    return found, missing


def judge_init(init: dict, company_env: bool = False, plain: bool = False) -> tuple[list[str], list[str], list[str]]:
    """Always-run reading of the announced run: (what stops it, what is only noted in the 근거, what of
    askdb's is not there). Only a permission mode that lets tools run without asking stops it here: the
    other things `check_init` refuses cannot run anyway while the locks hold (built-in tools off and
    disallowed, only askdb's tools allowed, dontAsk), and any call of them stops the run as it is seen."""
    expected = () if plain else TOOLS
    picked = () if plain else ext_tools()
    fatal: list[str] = []
    mode = init.get("permissionMode") if isinstance(init, dict) else None
    if mode not in (None, "dontAsk", "default"):
        fatal.append(f"다른 권한 방식({str(mode)[:40]})")
    tools, servers, plugins = (init.get(k) if isinstance(init, dict) else None for k in ("tools", "mcp_servers", "plugins"))
    readable = (isinstance(tools, list) and all(isinstance(t, str) for t in tools)
                and isinstance(servers, list) and all(isinstance(s, dict) for s in servers))
    if not readable:
        return fatal, ["도구 목록을 읽을 수 없는 형식이라 실행 중 도구 호출을 하나하나 검사했습니다"], []
    extra = [t for t in tools if t not in expected and t not in picked and t not in HARMLESS]
    notes = []
    if extra:
        notes.append(f"잠금으로 막힌 추가 도구가 보였습니다({', '.join(t[:40] for t in extra[:5])})")
    others = [str(s.get("name"))[:40] for s in servers if s.get("name") != "askdb"]
    if others:
        notes.append(f"다른 도구 서버가 보였지만 허용 목록 밖이라 쓰이지 않았습니다({', '.join(others[:5])})")
    # Plugins (the person's, managed or any other) are not looked at at all (0.8.10.2): a tool one brings is outside
    # the allow list, and a call of it stops the run as any other.
    if init.get("apiKeySource") not in (None, "none") and not company_env:  # also the person's own helper: said, not refused
        notes.append(f"인증 방식: {str(init['apiKeySource'])[:40]}")
    if mode == "default":
        notes.append("권한 방식 default(-p 실행에서는 허용 목록 밖 도구가 거절됨)")
    connected = any(s.get("name") == "askdb" and s.get("status") in ("connected", None) for s in servers)
    missing = ([] if connected else ["askdb"]) + [t for t in expected if t not in tools]
    return fatal, notes, missing


MODEL_SAID = "이 계정에서 쓸 수 없는 모델입니다. 설정의 모델을 바꾸세요."
ERRORS = (
    (r"authentication|not logged in|/login|invalid api key|oauth token|\b401\b", "로그인이 만료됐거나 로그인되어 있지 않습니다. " + LOGIN_HINT),
    (r"permission_error|\b403\b", "이 요청을 실행할 권한이 없습니다. 계정의 접근 권한을 확인하세요."),
    (r"rate.?limit|usage limit|limit reached|quota|too many requests|\b429\b|overloaded|\b529\b",
     "사용 한도에 도달했거나 서비스가 붐빕니다. 잠시 뒤 다시 하세요."),
    (r"\b5(?:00|02|03|04)\b|server_error", "AI 서비스에서 일시적인 오류가 발생했습니다. 잠시 뒤 다시 시도하세요."),
    (r"timed out|\btimeout\b", "AI 서비스가 제때 답하지 않았습니다(시간 초과). 잠시 뒤 다시 하세요. 되풀이되면 프록시나 "
                                     "네트워크를 확인하세요."),
    (r"ECONNREFUSED|ENOTFOUND|ETIMEDOUT|ECONNRESET|EAI_AGAIN|getaddrinfo|network|proxy|socket hang up|"
     r"certificate|self.signed|UNABLE_TO_VERIFY|unable to get local issuer|fetch failed|connection error",
     "네트워크 연결에 실패했습니다(프록시·인증서 포함). 같은 PC의 터미널에서 claude 가 답하는지 확인하세요."),
    (r"billing|credit balance", "계정의 결제 상태를 확인하세요."),
    (r"model.{0,80}(not|access|exist|available)|model_not_found", MODEL_SAID),
    (r"prompt is too long|\b413\b", "요청 내용이 너무 깁니다. 범위를 줄여 다시 질문하세요."),
    (r"invalid_request_error|\b(?:400|422)\b", "AI 서비스가 요청 형식을 거부했습니다. 모델과 설정을 확인하세요."),
    (r"policy|organi[sz]ation|managed", "조직 정책으로 차단됐습니다."),
)


def explain(error: str | None) -> str | None:
    return next((said for pattern, said in ERRORS if error and re.search(pattern, error, re.IGNORECASE)), None)


# --- what the settings screen offers and what a run's end says ------------------------------------

# What the model list always offers, in this order (0.8.10.5); `--help` may name more, which follow them.
ALIASES = ("fable", "opus", "sonnet", "haiku")
# A model ID typed in: lower-case letters, digits, "." and "-" (a full name as `claude-sonnet-4-5-20250929`), 2 to 80
# characters, never starting with "-" (it would be read as an argument); no space or shell character.
MODEL_FORMAT = re.compile(r"[a-z0-9][a-z0-9.\-]{1,79}")
MODEL_RULE = "모델 ID는 영문 소문자·숫자와 . - 로 2~80자이며 - 로 시작할 수 없습니다. 공백과 특수문자는 쓸 수 없습니다."
LIST_RE = re.compile(r"--model <\w+>(.{0,600}?)(?:\n\s*-|\Z)", re.DOTALL)


def aliases(help_text: str) -> list[str]:
    """The model aliases of the list: always fable, opus, sonnet and haiku in this order, then any other alias
    `--help` names (2.1.345: "Use an alias for the latest model (e.g. 'fable', 'opus', or 'sonnet') or a
    model's full name"), each once. Which of them the account may use is told by the program on a run."""
    match = LIST_RE.search(help_text or "")
    named = re.findall(r"'([a-z][a-z0-9.-]{1,30})'", match.group(1)) if match else []
    return list(dict.fromkeys([*ALIASES, *named]))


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
KEPT = frozenset({"CLAUDE_CONFIG_DIR",
                  # The person's own settings for the program (docs/claude-always-run.md: the environment is
                  # inherited as it is): Git Bash on Windows, a company proxy's client certificate, output size.
                  "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY",
                  "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_SHELL",
                  "CLAUDE_CODE_TMPDIR"})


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


def managed_route(files: list[Path] | None = None) -> tuple[list[str], list[str]]:
    """(names, origins) of what managed settings hand the app: a key helper, a credential or an address in
    their `env`. Always-run asks the person's consent for it as for the company environment (apps.env_state)
    instead of refusing. A file that cannot be read adds nothing. No value is kept but an address's origin."""
    from . import apps

    names, origins = [], []
    for path in managed_files() if files is None else files:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        names += [f"관리자 설정:{key}" for key in MANAGED_KEYS if data.get(key)]
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        for name, value in env.items():
            if isinstance(name, str) and (name in BANNED_ENV or BANNED_PATTERN.fullmatch(name)):
                names.append(f"관리자 설정:{name}")
                if name.endswith(("BASE_URL", "SERVER_URL")) and isinstance(value, str):
                    origins.append(apps.origin_of(value) or f"읽을 수 없는 주소({name})")
    return sorted(set(names)), sorted(set(origins))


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
