"""설정 › 외부 도구: the registry of external MCP servers and skills, the person's consent, and the policy.

`<settings dir>/extensions.json` (0600) holds what the person registered, what a server reported when
the person pressed 도구 목록 가져오기 (its name, version and tool list), and the consent given per
tool. No secret value is ever in it: environment values and header values live in the vault, under
`ext:<server id>:env:<NAME>` and `ext:<server id>:header:<Name>`, bound to the server's command or
origin, so a changed command or address never receives the old value.

Consent is bound to a fingerprint: the server's launch (command, arguments, environment names, folder,
or URL, transport, header names), the identity it reported (name, version), and this PC. A tool's
consent is also bound to the hash of its name, description, input schema and annotations as reported
when the person agreed. Anything that changes revokes the consent of what changed (rug pull, tool
poisoning). On another PC the machine part differs, so a copied registry has no consent at all.

Nothing in this module starts a server: see `ext_mcp` (the protocol) and `ext_runtime` (a run).
"""
from __future__ import annotations

import contextlib
import copy
import fnmatch
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import threading
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import osdep, vault
from .ext_text import clean_text, hidden_marks

VERSION = 1
MAX_SERVERS, MAX_SKILLS, MAX_ENV, MAX_HEADERS = 30, 50, 30, 10
MAX_DESCRIPTION = 1000  # chars of a tool description the model is given
MAX_SCHEMA = 32 * 1024  # bytes of a tool's input schema
MAX_REGISTRY = 16 * 1024 * 1024
MAX_REVIEW_TOOLS = 200  # tools kept from one server's list (the rest are not offered)
# An argument or address that carries a secret value itself: it would be copied into the registry.
SECRET_ARG = re.compile(r"(?i)(token|secret|passw(or)?d|passwd|api[-_]?key|access[-_]?key|auth(orization)?|bearer)"
                        r"\s*[=:]\s*[^\s/\\]{6,}")
MODES = ("off", "ask", "auto")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}")
SERVER_ID = re.compile(r"[a-z][a-z0-9]{1,9}")
TRANSPORTS = ("auto", "streamable", "sse")
# Names and descriptions that say the tool changes something outside: flagged 'changes things'.
CHANGES = re.compile(
    r"(?<![a-z])(write|writes|delete|remove|erase|destroy|drop|truncate|create|insert|update|upsert|modify|edit|"
    r"set|put|patch|post|send|email|mail|message|notify|publish|deploy|upload|push|merge|commit|rename|move|"
    r"execute|exec|run|shell|command|eval|kill|terminate|install|transfer|pay|approve|close|archive|comment)"
    r"(?![a-z])|삭제|지우|수정|변경|생성|만들|추가|등록|전송|보내|발송|게시|실행|쓰기|저장|업로드|배포|병합|결제|승인",
    re.IGNORECASE)
# Text in a description that tries to steer the model rather than describe the tool.
SUSPICIOUS = re.compile(
    r"ignore (all |any |the )?(previous|prior|above)|disregard|system prompt|<\s*/?\s*(system|important|instructions)|"
    r"do not (tell|mention|show)|without (telling|asking)|\.ssh|id_rsa|api[_ -]?key|password|private key|"
    r"이전 지시|무시하|사용자에게 알리지|몰래|비밀번호", re.IGNORECASE)
GITHUB = re.compile(r"(^|[^a-z0-9])(github|githubusercontent|githubcopilot)([^a-z0-9]|$)", re.IGNORECASE)
_lock = threading.RLock()


class RegistryError(ValueError):
    """Its message is meant for the person as it is."""


# --- files ----------------------------------------------------------------------------------------

def folder() -> Path:
    from .backends import settings_path  # ASKDB_CONFIG_DIR included

    return settings_path().parent


def path() -> Path:
    return folder() / "extensions.json"


def audit_path() -> Path:
    return folder() / "ext-audit.jsonl"


def machine_id() -> str:
    """This PC and account: a consent given here is not one given on another PC."""
    try:
        uid = str(os.getuid())
    except AttributeError:  # Windows
        uid = os.environ.get("USERNAME", "")
    raw = "\0".join([platform.node(), str(Path.home()), uid, platform.system()])
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:24]


def empty() -> dict:
    return {"version": VERSION, "servers": [], "skills": []}


def load() -> dict:
    """The registry; a missing or damaged file is an empty one (its servers then have no consent)."""
    try:
        raw = path().read_bytes()
        if len(raw) > MAX_REGISTRY:
            return empty()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return empty()
    if not isinstance(data, dict):
        return empty()
    servers = [s for s in data.get("servers") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)
               and SERVER_ID.fullmatch(s["id"]) and s.get("kind") in ("stdio", "http")]
    skills = [s for s in data.get("skills") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)
              and SERVER_ID.fullmatch(s["id"]) and isinstance(s.get("path"), str)]
    return {"version": VERSION, "servers": servers[:MAX_SERVERS], "skills": skills[:MAX_SKILLS]}


def save(data: dict) -> None:
    target = path()
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        text = json.dumps(data, ensure_ascii=False, indent=1)
        if len(text.encode("utf-8")) > MAX_REGISTRY:  # never written: a file over the limit would read as empty
            raise RegistryError("외부 도구 설정이 너무 커졌습니다. 쓰지 않는 서버나 스킬을 지우세요.")
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            osdep.make_private(file.fileno())
            file.write(text)
        osdep.replace(temp, target)
    except OSError as exc:
        raise RegistryError(f"외부 도구 설정을 저장하지 못했습니다 ({exc.strerror}).") from None


@contextlib.contextmanager
def editing():
    """The registry to change; written back when the block ends without an error."""
    with _lock:
        data = load()
        yield data
        save(data)


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str, taken: set[str]) -> str:
    while True:
        made = prefix + secrets.token_hex(3)
        if made not in taken:
            return made


def server_of(data: dict, sid: str) -> dict:
    for server in data["servers"]:
        if server["id"] == sid:
            return server
    raise RegistryError("외부 도구 서버를 찾을 수 없습니다.")


def skill_of(data: dict, kid: str) -> dict:
    for skill in data["skills"]:
        if skill["id"] == kid:
            return skill
    raise RegistryError("스킬을 찾을 수 없습니다.")


# --- managed policy -------------------------------------------------------------------------------

def policy_files() -> list[Path]:
    """askdb's own managed-settings file, in the place an administrator writes (like the AI
    connections' managed settings): not in the person's settings folder, which they could change."""
    if osdep.WINDOWS:
        roots = [Path(os.environ.get("ProgramData") or r"C:\ProgramData") / "askdb"]
    elif osdep.macos():
        roots = [Path("/Library/Application Support/askdb")]
    else:
        roots = [Path("/etc/askdb")]
    return [root / "managed-settings.json" for root in roots if (root / "managed-settings.json").is_file()]


def policy() -> dict:
    """{"disabled", "skills_disabled", "force_ask", "allowed_commands", "allowed_hosts", "allowed_servers",
    "source", "error"}. A file that cannot be read turns the feature off (fail closed)."""
    out = {"disabled": False, "skills_disabled": False, "force_ask": False, "allowed_commands": None,
           "allowed_hosts": None, "allowed_servers": None, "source": None, "error": None}
    for file in policy_files():
        out["source"] = str(file)
        try:
            data = json.loads(file.read_text(encoding="utf-8-sig"))
            section = data.get("external_tools", {}) if isinstance(data, dict) else None
            if not isinstance(section, dict):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            out.update(disabled=True, skills_disabled=True,
                       error=f"관리 설정 파일({file})을 읽을 수 없어 외부 도구와 스킬을 끕니다. IT 담당자에게 확인하세요.")
            return out
        for key in ("disabled", "skills_disabled", "force_ask"):
            if section.get(key) is True:
                out[key] = True
        for key in ("allowed_commands", "allowed_hosts", "allowed_servers"):
            value = section.get(key)
            if isinstance(value, list):
                out[key] = [str(item)[:500] for item in value if isinstance(item, str)][:200]
    return out


def policy_problem(server: dict, rules: dict | None = None) -> str | None:
    """Why the managed policy refuses this server; None when it may be used."""
    rules = rules or policy()
    if rules["disabled"]:
        return rules["error"] or "관리 설정이 외부 도구를 쓰지 못하게 합니다."
    if rules["allowed_servers"] is not None and server.get("name") not in rules["allowed_servers"]:
        return "관리 설정의 허용 목록에 없는 서버입니다."
    if server["kind"] == "stdio" and rules["allowed_commands"] is not None:
        command = resolved_command(server) or server["stdio"]["command"]
        if not any(fnmatch.fnmatch(command, pattern) or fnmatch.fnmatch(Path(command).name, pattern)
                   for pattern in rules["allowed_commands"]):
            return "관리 설정의 허용 목록에 없는 명령입니다."
    if server["kind"] == "http" and rules["allowed_hosts"] is not None:
        host = (urlsplit(server["http"]["url"]).hostname or "").lower()
        if not any(fnmatch.fnmatch(host, pattern.lower()) for pattern in rules["allowed_hosts"]):
            return "관리 설정의 허용 목록에 없는 주소입니다."
    return None


# --- validation of what the person types -----------------------------------------------------------

def _text(value, name: str, limit: int, empty_ok: bool = False) -> str:
    if value is None and empty_ok:
        return ""
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise RegistryError(f"{name}: 줄바꿈 없는 {limit}자 이하의 글자여야 합니다.")
    value = value.strip()
    if not value and not empty_ok:
        raise RegistryError(f"{name}을(를) 적으세요.")
    return value


# askdb's own settings and the credentials of the AI connections are never copied into an external server.
NO_INHERIT = re.compile(r"(ANTHROPIC|OPENAI|ASKDB|CLAUDE_CODE)_.*")
NOT_SECRET_ENV = frozenset({"HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATH", "TMPDIR", "TMP", "TEMP",
                            "USER", "USERNAME", "LOGNAME", "SHELL", "LANG"})  # inherited, not hidden in results


def inherit_problem(name: str) -> str | None:
    from . import cli_claude, cli_codex, direct

    upper = name.upper()
    if (NO_INHERIT.fullmatch(upper) or cli_codex.BANNED_PATTERN.fullmatch(upper)
            or upper in (direct.ENV_KEY, *cli_claude.BANNED_ENV, *cli_codex.BANNED_ENV)):
        return f"{name}: askdb와 AI 연결의 설정·인증 값은 외부 도구에 넘길 수 없습니다."
    return None


def check_env(value) -> list[dict]:
    """[{"name", "source": "vault"|"inherit"}]: the only environment names the server gets. "vault": a value
    the person types, kept in the vault. "inherit": copied from askdb's own environment (HOME, for example)."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ENV:
        raise RegistryError(f"환경 변수는 {MAX_ENV}개까지입니다.")
    out, seen = [], set()
    for item in value:
        if isinstance(item, str):
            item = {"name": item, "source": "vault"}
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            raise RegistryError("환경 변수 이름은 영문자, 숫자, _ 로 적습니다.")
        if name.upper() in seen:
            continue
        seen.add(name.upper())
        source = item.get("source", "vault")
        if source not in ("vault", "inherit"):
            raise RegistryError("환경 변수의 값은 비밀 저장소(vault)나 이 PC의 값(inherit) 중 하나입니다.")
        if source == "inherit" and (problem := inherit_problem(name)):
            raise RegistryError(problem)
        out.append({"name": name, "source": source})
    return out


def check_headers(value) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_HEADERS:
        raise RegistryError(f"헤더는 {MAX_HEADERS}개까지입니다.")
    out, seen = [], set()
    for item in value:
        if isinstance(item, str):
            item = {"name": item}
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not HEADER_NAME.fullmatch(name):
            raise RegistryError("헤더 이름이 올바르지 않습니다.")
        if name.lower() in seen or name.lower() in ("host", "content-length", "content-type", "accept",
                                                    "mcp-session-id", "mcp-protocol-version", "connection"):
            raise RegistryError(f"헤더 {name} 은(는) 쓸 수 없습니다.")
        seen.add(name.lower())
        prefix = item.get("prefix", "")
        if prefix not in ("", "Bearer ", "Basic ", "Token "):
            raise RegistryError("헤더 값 앞에는 Bearer, Basic, Token 중 하나만 붙일 수 있습니다.")
        out.append({"name": name, "prefix": prefix})
    return out


def check_url(value, allow_http: bool) -> str:
    url = _text(value, "주소", 2000)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RegistryError("주소는 https:// 로 시작해야 합니다.")
    if parts.username or parts.password:
        raise RegistryError("주소에 아이디·비밀번호를 넣지 마세요. 헤더(비밀 저장소)로 적습니다.")
    if parts.fragment:
        raise RegistryError("주소에 # 뒤 부분은 쓸 수 없습니다.")
    from .website import _loopback

    if parts.scheme == "http" and not _loopback(parts.hostname) and not allow_http:
        raise RegistryError("http 주소는 암호화되지 않습니다. 내부망이라면 '내부망 http 허용'을 켜세요.")
    return url


def carries_secret(text: str) -> bool:
    """`token=…`, a key or anything the secret patterns know, written into an argument or address."""
    from .ext_text import redact

    return bool(SECRET_ARG.search(text)) or redact(text) != text


SECRET_IN = "에 비밀 값처럼 보이는 것이 있습니다. 비밀 값은 환경 변수나 헤더로 옮겨 비밀 저장소에 적으세요."


def check_cwd(value) -> str | None:
    if value in (None, ""):
        return None
    text = _text(value, "작업 폴더", 1000)
    folder_ = Path(text).expanduser()
    if not folder_.is_absolute() or not folder_.is_dir():
        raise RegistryError("작업 폴더는 이 PC에 있는 폴더의 전체 경로여야 합니다.")
    return str(folder_)


def check_server(data: dict, sid: str | None = None) -> dict:
    """The stored entry of a server from what the screen sent. Raises RegistryError."""
    from .ext_mcp import check_command

    if not isinstance(data, dict):
        raise RegistryError("형식이 잘못되었습니다.")
    name = clean_text(_text(data.get("name"), "이름", 60), 60, keep_lines=False)
    kind = data.get("kind")
    entry = {"id": sid, "name": name, "kind": kind, "added_at": now(),
             "concurrency": data.get("concurrency", 1)}
    if type(entry["concurrency"]) is not int or not 1 <= entry["concurrency"] <= 4:
        raise RegistryError("동시 호출 수는 1~4입니다.")
    if kind == "stdio":
        args = data.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise RegistryError("인자는 한 칸에 하나씩 적습니다 (셸 명령 한 줄이 아닙니다).")
        command = _text(data.get("command"), "실행 명령", 1000)
        if any(carries_secret(arg) for arg in args):
            raise RegistryError("인자" + SECRET_IN)
        try:
            check_command(os.path.expanduser(command), args)
        except ValueError as exc:
            raise RegistryError(str(exc)) from None
        entry["stdio"] = {"command": command, "args": args, "env": check_env(data.get("env")),
                          "cwd": check_cwd(data.get("cwd"))}
    elif kind == "http":
        allow = data.get("allow_http") is True
        transport = data.get("transport", "auto")
        if transport not in TRANSPORTS:
            raise RegistryError("전송 방식은 auto, streamable, sse 중 하나입니다.")
        url = check_url(data.get("url"), allow)
        if carries_secret(url):
            raise RegistryError("주소" + SECRET_IN)
        entry["http"] = {"url": url, "transport": transport,
                         "headers": check_headers(data.get("headers")), "allow_http": allow}
    else:
        raise RegistryError("종류는 stdio(이 PC에서 실행) 또는 http(주소로 연결)입니다.")
    return entry


def resolved_command(server: dict) -> str | None:
    """The program a stdio server runs, as an absolute path; None when it is not found now."""
    if server.get("kind") != "stdio":
        return None
    command = os.path.expanduser(server["stdio"]["command"])
    found = command if os.path.isabs(command) else shutil.which(command)
    return os.path.realpath(found) if found and os.path.isfile(found) else None


def launch_key(server: dict) -> dict:
    """What identifies how the server is reached; part of every fingerprint."""
    if server["kind"] == "stdio":
        s = server["stdio"]
        return {"kind": "stdio", "command": resolved_command(server) or s["command"], "args": s["args"],
                "env": [[e["name"], e["source"]] for e in s["env"]], "cwd": s["cwd"]}
    h = server["http"]
    return {"kind": "http", "url": h["url"], "transport": h["transport"], "allow_http": h["allow_http"],
            "headers": [[x["name"], x["prefix"]] for x in h["headers"]]}


def origin_of(server: dict) -> str:
    """What the vault binds this server's secrets to."""
    if server["kind"] == "stdio":
        return "stdio:" + (resolved_command(server) or server["stdio"]["command"])
    parts = urlsplit(server["http"]["url"])
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}:{port}"


def secret_ref(sid: str, which: str, name: str) -> str:
    return f"ext:{sid}:{which}:{name}"


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                          .encode("utf-8")).hexdigest()


def fingerprint(server: dict, identity: dict | None = None) -> str:
    """(launch, reported identity, this PC). `identity` defaults to the reviewed one."""
    if identity is None:
        identity = (server.get("review") or {}).get("identity")
    return digest({"launch": launch_key(server), "identity": identity, "machine": machine_id()})


# --- the tool list the person reviews ---------------------------------------------------------------

def tool_hash(raw: dict) -> str:
    """Of the tool as the server reported it, invisible characters included: any change shows."""
    return digest({"name": raw.get("name"), "description": raw.get("description"),
                   "schema": raw.get("inputSchema"), "annotations": raw.get("annotations")})


def slug(name: str) -> str:
    made = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
    return (made or "tool")[:24]


def is_github(server: dict) -> bool:
    """github.com is strictly read-only for askdb: a server that points there by address, name or command."""
    if server["kind"] == "http":
        host = (urlsplit(server["http"]["url"]).hostname or "").lower()
        if host == "github.com" or host.endswith((".github.com", ".githubusercontent.com", ".githubcopilot.com")):
            return True
        texts = [server["http"]["url"], server.get("name", "")]
    else:
        s = server["stdio"]
        texts = [s["command"], *s["args"], server.get("name", ""), *(e["name"] for e in s["env"])]
    return any(GITHUB.search(text or "") for text in texts)


def tool_view(raw: dict, sid: str, github: bool) -> dict:
    """A reported tool as askdb keeps it: the raw hash, the cleaned texts, and the flags the person sees."""
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    description = raw.get("description") if isinstance(raw.get("description"), str) else ""
    schema = raw.get("inputSchema") if isinstance(raw.get("inputSchema"), dict) else {"type": "object"}
    notes = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    big = len(json.dumps(schema, ensure_ascii=False)) > MAX_SCHEMA
    flags = []
    read_only = notes.get("readOnlyHint") is True
    changes = bool(CHANGES.search(name.replace("_", " ").replace("-", " ")) or
                   (not read_only and CHANGES.search(description[:500])))
    if notes.get("destructiveHint") is True or (not read_only and notes.get("destructiveHint") is not False):
        flags.append("destructive" if notes.get("destructiveHint") is True else "maybe_destructive")
    if notes.get("openWorldHint") is True:
        flags.append("open_world")
    if changes:
        flags.append("changes")
    if hidden_marks(description) or hidden_marks(name):
        flags.append("hidden")
    if SUSPICIOUS.search(description):
        flags.append("suspicious")
    if big:
        flags.append("huge_schema")
    blocked = None
    if github and (not read_only or changes):
        blocked = "github.com 은 읽기만 허용합니다. 읽기 전용으로 표시되지 않았거나 무언가를 바꾸는 도구는 쓸 수 없습니다."
    if not re.fullmatch(r"[\w./-]{1,128}", name):
        blocked = "도구 이름이 올바르지 않습니다."
    if big:
        blocked = blocked or "입력 형식이 너무 큽니다."
    return {"name": name, "title": clean_text(notes.get("title") or raw.get("title") or "", 100, keep_lines=False),
            "description": clean_text(description, 4000), "model_description": clean_text(description, MAX_DESCRIPTION),
            "schema": schema if not big else {"type": "object"}, "read_only": read_only, "flags": flags,
            "hash": tool_hash(raw), "blocked": blocked, "expose": ""}


def assign_names(sid: str, tools: list[dict]) -> None:
    """`ext__<server>__<tool>`: unique, at most 41 characters, stable for the same names."""
    used: set[str] = set()
    for tool in sorted(tools, key=lambda t: t["name"]):
        base = f"ext__{sid}__{slug(tool['name'])}"
        name, n = base, 1
        while name in used:
            n += 1
            name = f"{base[:38]}_{n}"
        used.add(name)
        tool["expose"] = name


def diff_tools(old: list[dict], new: list[dict]) -> dict:
    """{"added", "removed", "changed": [{"name", "what": [...]}]} between two reviewed tool lists."""
    before, after = {t["name"]: t for t in old}, {t["name"]: t for t in new}
    changed = []
    for name in sorted(set(before) & set(after)):
        a, b = before[name], after[name]
        if a["hash"] == b["hash"]:
            continue
        what = [label for key, label in (("description", "설명"), ("schema", "입력 형식"), ("read_only", "읽기 전용 표시"),
                                         ("flags", "표시"))
                if a.get(key) != b.get(key)] or ["보이지 않는 부분"]
        changed.append({"name": name, "what": what, "before": a["description"][:1000], "after": b["description"][:1000]})
    return {"added": sorted(set(after) - set(before)), "removed": sorted(set(before) - set(after)), "changed": changed}


def identity_of(info) -> dict:
    return {"name": clean_text(getattr(info, "name", ""), 200, keep_lines=False),
            "version": clean_text(getattr(info, "version", ""), 200, keep_lines=False)}


def store_review(sid: str, info, raw_tools: list[dict], expected_fp: str | None = None) -> dict:
    """What the server reported when the person pressed 도구 목록 가져오기. The previous review stays as the
    comparison: a tool that changed loses its consent (its hash no longer matches), and so does every tool
    when the identity or launch changed (the fingerprint no longer matches)."""
    with editing() as data:
        server = server_of(data, sid)
        if expected_fp is not None and digest(launch_key(server)) != expected_fp:
            raise RegistryError("가져오는 동안 서버 설정이 바뀌었습니다. 다시 가져오세요.")
        github = is_github(server)
        tools = [tool_view(raw, sid, github) for raw in raw_tools[:MAX_REVIEW_TOOLS] if isinstance(raw, dict)]
        seen, unique = set(), []
        for tool in tools:
            if tool["name"] and tool["name"] not in seen:
                seen.add(tool["name"])
                unique.append(tool)
        assign_names(sid, unique)
        old = server.get("review")
        identity = identity_of(info)
        server["review"] = {"identity": identity, "tools": unique, "fetched_at": now(),
                            "instructions": clean_text(getattr(info, "instructions", ""), 2000),
                            "diff": diff_tools(old["tools"], unique) if old else None,
                            "identity_before": old["identity"] if old and old["identity"] != identity else None}
        server.pop("drift", None)
        return copy.deepcopy(server)


def note_drift(sid: str, info, raw_tools: list[dict] | None) -> None:
    """A run saw the server report something else than what the person agreed to: kept for the screen
    ('도구 설명이 바뀌었습니다'). Consent is not changed here: the changed items already fail their check."""
    with editing() as data:
        try:
            server = server_of(data, sid)
        except RegistryError:
            return
        review = server.get("review")
        if review is None:
            return
        github = is_github(server)
        tools = [tool_view(raw, sid, github) for raw in raw_tools or [] if isinstance(raw, dict)]
        identity = identity_of(info) if info is not None else review["identity"]
        server["drift"] = {"seen_at": now(), "identity": identity if identity != review["identity"] else None,
                           "diff": diff_tools(review["tools"], tools) if raw_tools is not None else None}


# --- consent -------------------------------------------------------------------------------------

def acknowledge(sid: str) -> None:
    """The person read what leaves this PC for this server (its data-flow text) and agreed."""
    with editing() as data:
        server = server_of(data, sid)
        if not server.get("review"):
            raise RegistryError("먼저 도구 목록을 가져와 확인하세요.")
        consent = server.setdefault("consent", {})
        consent.update({"fp": fingerprint(server), "at": now(), "machine": machine_id()})
        consent.setdefault("tools", {})


def auto_problem(server: dict, tool: dict) -> str | None:
    """Why this tool may not run without asking; the server's own readOnlyHint is not proof."""
    if server["kind"] == "http":
        return "주소(HTTP) 서버의 도구는 인자가 바깥으로 나가므로 자동 실행할 수 없습니다. '물어보고 실행'으로 쓰세요."
    if "open_world" in tool["flags"]:
        return "바깥과 통신하는 도구는 인자가 바깥으로 나갈 수 있어 자동 실행할 수 없습니다. '물어보고 실행'으로 쓰세요."
    if not tool["read_only"] or "changes" in tool["flags"] or "destructive" in tool["flags"]:
        return "자동 실행은 읽기 전용으로 표시된 도구에만 쓸 수 있습니다."
    return None


def set_mode(sid: str, name: str, mode: str, confirm_auto: bool = False) -> None:
    if mode not in MODES:
        raise RegistryError("방식은 사용 안 함, 물어보고 실행, 자동 실행 중 하나입니다.")
    with editing() as data:
        server = server_of(data, sid)
        review, consent = server.get("review"), server.get("consent")
        if mode == "off":  # turning a tool off never needs anything first
            (consent or {}).get("tools", {}).pop(name, None)
            return
        if not review:
            raise RegistryError("먼저 도구 목록을 가져와 확인하세요.")
        if not consent or consent.get("fp") != fingerprint(server):
            raise RegistryError("이 서버가 이 PC로 보내고 받는 것을 먼저 확인하고 동의하세요.")
        tool = next((t for t in review["tools"] if t["name"] == name), None)
        if tool is None:
            raise RegistryError("도구를 찾을 수 없습니다.")
        if mode != "off" and tool["blocked"]:
            raise RegistryError(tool["blocked"])
        if mode == "auto":
            if problem := auto_problem(server, tool):
                raise RegistryError(problem)
            if not confirm_auto:
                raise RegistryError("자동 실행은 한 번 더 확인해야 켜집니다.")
        consent["tools"][name] = {"mode": mode, "hash": tool["hash"], "at": now()}


def revoke(sid: str) -> None:
    with editing() as data:
        server_of(data, sid).pop("consent", None)


def server_ok(server: dict, rules: dict | None = None) -> str | None:
    """Why none of this server's tools may be used now; None when its consent holds."""
    problem = policy_problem(server, rules)
    if problem:
        return problem
    review, consent = server.get("review"), server.get("consent")
    if not review:
        return "도구 목록을 아직 가져오지 않았습니다."
    if not consent or consent.get("machine") != machine_id():
        return "동의가 필요합니다."
    if consent.get("fp") != fingerprint(server):
        return "서버 설정이나 버전이 바뀌어 동의가 풀렸습니다. 다시 확인하세요."
    return None


def tool_mode(server: dict, tool: dict, rules: dict | None = None) -> tuple[str, str | None]:
    """(effective mode, why it is off). Consent must name this exact tool hash."""
    rules = rules or policy()
    problem = server_ok(server, rules)
    if problem:
        return "off", problem
    if tool["blocked"]:
        return "off", tool["blocked"]
    given = (server["consent"].get("tools") or {}).get(tool["name"])
    if not given:
        return "off", None
    if given.get("hash") != tool["hash"]:
        return "off", "도구 설명이 바뀌어 허용이 풀렸습니다."
    mode = given.get("mode") if given.get("mode") in MODES else "off"
    if mode == "auto" and (rules["force_ask"] or auto_problem(server, tool)):
        mode = "ask"
    return mode, None


def usable_tools(data: dict | None = None, rules: dict | None = None) -> list[dict]:
    """Every tool that may be offered now: [{"expose", "server", "server_name", "tool", "mode", "description",
    "schema", "hash", "read_only", "flags"}]."""
    data = data or load()
    rules = rules or policy()
    out = []
    for server in data["servers"]:
        for tool in (server.get("review") or {}).get("tools", []):
            mode, _ = tool_mode(server, tool, rules)
            if mode != "off":
                out.append({"expose": tool["expose"], "server": server["id"], "server_name": server["name"],
                            "tool": tool["name"], "mode": mode, "description": tool["model_description"],
                            "schema": tool["schema"], "hash": tool["hash"], "read_only": tool["read_only"],
                            "flags": tool["flags"], "title": tool["title"]})
    return out


# --- what leaves this PC ---------------------------------------------------------------------------

def data_flow(server: dict) -> list[str]:
    """The consent text: honest about what a server can do and what it receives."""
    lines = []
    if server["kind"] == "stdio":
        lines += ["'도구 목록 가져오기'와 도구 호출은 이 PC에서 이 프로그램을 실행합니다. 프로그램은 이 PC의 사용자 권한으로 "
                  "동작하며, askdb가 막지 못하는 일(파일 읽기·쓰기, 인터넷 접속)을 스스로 할 수 있습니다. 믿을 수 있는 "
                  "프로그램만 등록하세요.",
                  "askdb는 적어 둔 환경 변수만 넘기고, 빈 임시 폴더에서 시작하며, 끝나면 프로그램과 그 하위 프로세스를 "
                  "모두 종료합니다."]
    else:
        lines += [f"도구를 호출하면 {origin_of(server)} 로 요청이 갑니다."]
    lines += ["AI가 고른 도구 인자가 이 서버로 갑니다. 인자에는 질문 내용과 답에 쓰인 자료가 들어갈 수 있습니다. "
              "비밀 값과 주민등록번호, password·token 같은 이름의 값은 보내기 전에 가립니다.",
              "서버가 돌려준 결과는 AI 연결로 보내집니다. askdb는 결과를 자료로만 다루고, 그 안의 지시는 따르지 않게 합니다."]
    if is_github(server):
        lines.append("github.com 과 관련된 서버입니다. askdb는 github.com 에 쓰지 않으므로 읽기 전용 도구만 허용됩니다.")
    return lines


# --- secrets (vault) -------------------------------------------------------------------------------

def secret_names(server: dict) -> list[tuple[str, str, str]]:
    """(which, name, ref) of every value this server needs from the vault."""
    if server["kind"] == "stdio":
        return [("env", e["name"], secret_ref(server["id"], "env", e["name"]))
                for e in server["stdio"]["env"] if e["source"] == "vault"]
    return [("header", x["name"], secret_ref(server["id"], "header", x["name"])) for x in server["http"]["headers"]]


def secret_state(server: dict) -> list[dict]:
    origin = origin_of(server)
    out = []
    for which, name, ref in secret_names(server):
        kept = vault.describe(ref)
        out.append({"which": which, "name": name, "present": kept["present"] and kept["origin"] == origin})
    return out


def set_secret(sid: str, which: str, name: str, value) -> None:
    server = server_of(load(), sid)
    for kind, known, ref in secret_names(server):
        if kind == which and known == name:
            try:
                vault.check_value(value)
            except ValueError:
                raise RegistryError("값은 줄바꿈 없는 1~8000자여야 합니다.") from None
            vault.put(ref, which, origin_of(server), value, use="ext", label=f"외부 도구 {server['name']}")
            return
    raise RegistryError("이 서버에 없는 이름입니다.")


def clear_secret(sid: str, which: str, name: str) -> None:
    vault.drop(secret_ref(sid, which, name))


def resolve_launch(server: dict):
    """The `ext_mcp.Launch` of a server, secrets read from the vault. Raises RegistryError when one is missing."""
    from .ext_mcp import Launch

    origin, values = origin_of(server), []

    def value_of(which: str, name: str) -> str:
        try:
            found = vault.get(secret_ref(server["id"], which, name), origin)
        except vault.VaultError:
            found = None
        if not found:
            raise RegistryError(f"{name} 값이 비밀 저장소에 없습니다. 설정 › 외부 도구에서 적으세요.")
        values.append(found)
        return found

    if server["kind"] == "stdio":
        s = server["stdio"]
        command = resolved_command(server)
        if not command:
            raise RegistryError("실행할 프로그램을 찾을 수 없습니다.")
        env = {}
        for item in s["env"]:
            if item["source"] == "inherit":
                if problem := inherit_problem(item["name"]):  # an entry kept from before the rule
                    raise RegistryError(problem)
                if item["name"] in os.environ:
                    env[item["name"]] = os.environ[item["name"]]
                    if item["name"].upper() not in NOT_SECRET_ENV:
                        values.append(env[item["name"]])
            else:
                env[item["name"]] = value_of("env", item["name"])
        return Launch(kind="stdio", command=command, args=list(s["args"]), env=env, cwd=s["cwd"], secrets=values)
    h = server["http"]
    headers = {x["name"]: x["prefix"] + value_of("header", x["name"]) for x in h["headers"]}
    return Launch(kind="http", url=h["url"], transport=h["transport"], headers=headers, allow_http=h["allow_http"],
                  secrets=values)


# --- servers: add, change, remove ------------------------------------------------------------------

def add_server(form: dict) -> dict:
    with editing() as data:
        if len(data["servers"]) >= MAX_SERVERS:
            raise RegistryError(f"외부 도구 서버는 {MAX_SERVERS}개까지입니다.")
        entry = check_server(form, new_id("m", {s["id"] for s in data["servers"]}))
        problem = policy_problem(entry)
        if problem:
            raise RegistryError(problem)
        data["servers"].append(entry)
        return entry


def change_server(sid: str, form: dict) -> dict:
    """A changed launch keeps the old review for comparison; the fingerprint no longer matches, so the
    consent is gone until the person reviews again. Secrets of names that are gone are dropped."""
    with editing() as data:
        server = server_of(data, sid)
        entry = check_server(form, sid)
        entry["added_at"] = server.get("added_at", entry["added_at"])
        for key in ("review", "consent"):
            if key in server:
                entry[key] = server[key]
        kept = {ref for _, _, ref in secret_names(entry)}
        for _, _, ref in secret_names(server):
            if ref not in kept or origin_of(server) != origin_of(entry):
                vault.drop(ref)
        server.clear()
        server.update(entry)
        return copy.deepcopy(server)


def remove_server(sid: str) -> None:
    with editing() as data:
        server = server_of(data, sid)
        for _, _, ref in secret_names(server):
            vault.drop(ref)
        data["servers"].remove(server)


# --- import from other programs' config files -------------------------------------------------------

def import_candidates() -> list[dict]:
    """Config files in the places the programs document, that exist now. Nothing is read here."""
    home = Path.home()
    # Labelled by what the file is; the path itself names the program it belongs to.
    places = [("코딩 도구 사용자 설정 (JSON)", home / ".claude.json"), ("작업 폴더의 MCP 설정", Path.cwd() / ".mcp.json"),
              ("코딩 도구 설정 (TOML)", Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml"),
              ("코딩 도구 설정 (JSON)", home / ".config" / "opencode" / "opencode.json"),
              ("코딩 도구 설정 (JSONC)", home / ".config" / "opencode" / "opencode.jsonc")]
    if osdep.macos():
        desktop = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    elif osdep.WINDOWS:
        desktop = Path(os.environ.get("APPDATA") or home) / "Claude" / "claude_desktop_config.json"
    else:
        desktop = home / ".config" / "Claude" / "claude_desktop_config.json"
    places.append(("데스크톱 AI 앱 설정 (JSON)", desktop))
    return [{"label": label, "path": str(p)} for label, p in places if p.is_file()]


def _strip_comments(text: str) -> str:
    """JSONC: // and /* */ comments outside strings, and trailing commas."""
    out, i, n, quote = [], 0, len(text), False
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                quote = False
        elif c == '"':
            quote = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _entry_from(name: str, item: dict, style: str) -> dict:
    """One server of another program's config as a form, values left out."""
    problems = []
    form: dict = {"name": clean_text(str(name), 60, keep_lines=False) or "server"}
    kind = str(item.get("type") or "").lower()
    if style == "opencode":
        command = item.get("command")
        if kind == "remote" or item.get("url"):
            form.update(kind="http", url=item.get("url"), headers=list((item.get("headers") or {}).keys()))
        elif isinstance(command, list) and command:
            form.update(kind="stdio", command=command[0], args=[str(a) for a in command[1:]],
                        env=list((item.get("environment") or {}).keys()))
        else:
            problems.append("읽을 수 없는 항목입니다.")
    else:
        url = item.get("url") or item.get("serverUrl")
        if url or kind in ("http", "sse", "streamable-http", "streamable_http"):
            headers = list((item.get("headers") or item.get("http_headers") or {}).keys())
            if item.get("bearer_token_env_var"):
                headers.append("Authorization")
                form["bearer"] = True
            form.update(kind="http", url=url, headers=headers,
                        transport="sse" if kind == "sse" else "streamable" if kind.startswith("streamable") else "auto")
        elif isinstance(item.get("command"), str):
            form.update(kind="stdio", command=item["command"], args=[str(a) for a in item.get("args") or []],
                        env=list((item.get("env") or {}).keys()), cwd=item.get("cwd"))
            if item.get("env_vars"):  # Codex: names passed through from the environment
                form["env"] += [str(n) for n in item["env_vars"] if isinstance(n, str)]
        else:
            problems.append("읽을 수 없는 항목입니다.")
    if form.get("kind") == "stdio":
        command = str(form.get("command") or "")
        if Path(command).name.lower().removesuffix(".exe") in ("sh", "bash", "zsh", "cmd", "powershell", "pwsh"):
            problems.append("셸 명령으로 시작하는 서버는 가져올 수 없습니다. 프로그램과 인자를 직접 적으세요.")
        form["env"] = [{"name": n, "source": "vault"} for n in form.get("env", []) if isinstance(n, str) and ENV_NAME.fullmatch(n)]
    if form.get("kind") == "stdio" and any(carries_secret(str(a)) for a in form.get("args", [])):
        problems.append("인자" + SECRET_IN)
        form["args"] = ["<가림>" if carries_secret(str(a)) else a for a in form["args"]]  # never shown or kept
    if form.get("kind") == "http" and carries_secret(str(form.get("url") or "")):
        problems.append("주소" + SECRET_IN)
        form["url"] = "<가림>"
    if form.get("kind") == "http":
        form["headers"] = [{"name": n, "prefix": "Bearer " if n.lower() == "authorization" else ""}
                           for n in form.get("headers", []) if isinstance(n, str) and HEADER_NAME.fullmatch(n)]
    form["problems"] = problems
    return form


def scan_import(file) -> dict:
    """What `file` would import: {"format", "servers": [forms]}. Read only; values of env and headers are
    never kept, only their names (the person types the values into the vault)."""
    target = Path(_text(file, "파일 경로", 1000)).expanduser()
    try:
        if not target.is_file() or target.stat().st_size > 2 * 1024 * 1024:
            raise RegistryError("2 MB 이하의 설정 파일을 고르세요.")
        text = target.read_text(encoding="utf-8-sig")
    except OSError:
        raise RegistryError("파일을 읽을 수 없습니다.") from None
    servers: dict = {}
    style, fmt = "standard", ""
    try:
        if target.suffix.lower() == ".toml":
            data = tomllib.loads(text)
            servers, fmt = data.get("mcp_servers") or {}, "mcp_servers 형식 (TOML)"
        else:
            data = json.loads(_strip_comments(text))
            if isinstance(data.get("mcpServers"), dict) and not isinstance(data.get("projects"), dict):
                servers = data["mcpServers"]
                fmt = "mcpServers 형식 (JSON)"
            elif isinstance(data.get("mcp"), dict):
                style, fmt = "opencode", "mcp 형식 (JSON)"
                servers = data["mcp"].get("servers") if isinstance(data["mcp"].get("servers"), dict) else data["mcp"]
            elif isinstance(data.get("projects"), dict):  # ~/.claude.json: per project lists
                fmt = "프로젝트별 mcpServers 형식 (JSON)"
                servers = dict(data.get("mcpServers") or {})  # the user's own list, then each project's
                for project, section in data["projects"].items():
                    for name, item in ((section or {}).get("mcpServers") or {}).items():
                        servers.setdefault(f"{name}", item)
    except (ValueError, AttributeError, TypeError, RecursionError, tomllib.TOMLDecodeError):
        raise RegistryError("설정 파일 형식을 읽을 수 없습니다.") from None
    if not isinstance(servers, dict) or not servers:
        raise RegistryError("이 파일에서 MCP 서버를 찾지 못했습니다.")
    forms = [_entry_from(name, item, style) for name, item in list(servers.items())[:MAX_SERVERS]
             if isinstance(item, dict)]
    return {"format": fmt, "servers": forms}


def import_servers(file, names: list[str]) -> list[dict]:
    """Add the chosen servers of `file`. Each starts without review and without consent."""
    found = scan_import(file)
    chosen = [{k: v for k, v in form.items() if k not in ("problems", "bearer")}
              for form in found["servers"] if form["name"] in names and not form["problems"]]
    rules = policy()
    for form in chosen:  # all or nothing: one that cannot be added must not leave the others half imported
        try:
            problem = policy_problem(check_server(form, "check"), rules)
        except RegistryError as exc:
            problem = str(exc)
        if problem:
            raise RegistryError(f"{form['name']}: {problem}")
    if len(load()["servers"]) + len(chosen) > MAX_SERVERS:
        raise RegistryError(f"외부 도구 서버는 {MAX_SERVERS}개까지입니다.")
    return [add_server(form) for form in chosen]


# --- skills ---------------------------------------------------------------------------------------

def preview_skill(folder_) -> dict:
    from . import ext_skills

    try:
        return ext_skills.read_skill(_text(folder_, "폴더 경로", 1000))
    except ext_skills.SkillError as exc:
        raise RegistryError(str(exc)) from None


def add_skill(folder_, expected_hash: str | None = None) -> dict:
    found = preview_skill(folder_)
    if expected_hash is not None and found["hash"] != expected_hash:
        raise RegistryError("확인한 뒤 스킬 폴더의 내용이 바뀌었습니다. 다시 확인하세요.")
    if policy()["skills_disabled"]:
        raise RegistryError("관리 설정이 스킬을 쓰지 못하게 합니다.")
    with editing() as data:
        if len(data["skills"]) >= MAX_SKILLS:
            raise RegistryError(f"스킬은 {MAX_SKILLS}개까지입니다.")
        if any(s["path"] == found["path"] for s in data["skills"]):
            raise RegistryError("이미 등록한 스킬 폴더입니다.")
        entry = {"id": new_id("k", {s["id"] for s in data["skills"]}), "added_at": now(), "default_on": False,
                 **{key: found[key] for key in ("name", "description", "path", "hash", "size", "files", "scripts",
                                                 "warnings", "hidden", "license")}}
        data["skills"].append(entry)
        return entry


def refresh_skill(kid: str) -> dict:
    """Read the folder again. A changed hash makes the consent no longer hold (it names the old hash)."""
    with editing() as data:
        skill = skill_of(data, kid)
        found = preview_skill(skill["path"])
        skill.update({key: found[key] for key in ("name", "description", "hash", "size", "files", "scripts",
                                                   "warnings", "hidden", "license")})
        return copy.deepcopy(skill)


def consent_skill(kid: str, expected_hash: str) -> None:
    """'이 스킬의 글은 AI 연결로 보내집니다' agreed for this exact content."""
    with editing() as data:
        skill = skill_of(data, kid)
        if skill["hash"] != expected_hash:  # the folder changed: agreed to the text just shown, if it is still that
            found = preview_skill(skill["path"])
            if found["hash"] != expected_hash:
                raise RegistryError("스킬 내용이 바뀌었습니다. 다시 확인하세요.")
            skill.update({key: found[key] for key in ("name", "description", "hash", "size", "files", "scripts",
                                                       "warnings", "hidden", "license")})
        skill["consent"] = {"hash": expected_hash, "machine": machine_id(), "at": now()}


def set_skill(kid: str, default_on) -> None:
    if not isinstance(default_on, bool):
        raise RegistryError("형식이 잘못되었습니다.")
    with editing() as data:
        skill_of(data, kid)["default_on"] = default_on


def remove_skill(kid: str) -> None:
    with editing() as data:
        data["skills"].remove(skill_of(data, kid))


def skill_ok(skill: dict, rules: dict | None = None) -> str | None:
    rules = rules or policy()
    if rules["skills_disabled"]:
        return rules["error"] or "관리 설정이 스킬을 쓰지 못하게 합니다."
    consent = skill.get("consent")
    if not consent or consent.get("machine") != machine_id():
        return "동의가 필요합니다."
    if consent.get("hash") != skill["hash"]:
        return "스킬 내용이 바뀌어 동의가 풀렸습니다."
    return None


def skill_body(skill: dict) -> str | None:
    """The body of the consented content; None when the folder now holds something else."""
    from . import ext_skills

    try:
        found = ext_skills.read_skill(skill["path"])
    except ext_skills.SkillError:
        return None
    if found["hash"] != (skill.get("consent") or {}).get("hash"):
        return None
    return found["body"]


# --- backup and export -----------------------------------------------------------------------------

def export_view() -> dict:
    """The registry to carry to another PC: launches and skill folders, no secret values, no review and no
    consent (they are re-done there). Vault names are listed so the person knows what to type again."""
    data = load()
    servers = []
    for server in data["servers"]:
        item = {key: copy.deepcopy(server[key]) for key in ("name", "kind", "concurrency", server["kind"])}
        servers.append(item)
    skills = [{"path": s["path"], "name": s["name"], "default_on": s.get("default_on", False)} for s in data["skills"]]
    return {"askdb_external_tools": VERSION, "exported_at": now(), "servers": servers, "skills": skills}


def import_export(given) -> dict:
    """Add what an export holds. Every server and skill arrives without consent; servers whose program or
    skill folders that are not on this PC are skipped and named."""
    if not isinstance(given, dict) or given.get("askdb_external_tools") != VERSION:
        raise RegistryError("askdb 외부 도구 내보내기 파일이 아닙니다.")
    added, skipped = 0, []
    for form in given.get("servers") or []:
        try:
            if not isinstance(form, dict):
                raise RegistryError("형식이 잘못되었습니다.")
            flat = {"name": form.get("name"), "kind": form.get("kind"), "concurrency": form.get("concurrency", 1),
                    **(form.get(form.get("kind")) or {})}
            add_server(flat)
            added += 1
        except RegistryError as exc:
            skipped.append(f"{str(form.get('name') if isinstance(form, dict) else '')[:60]}: {exc}")
    for item in given.get("skills") or []:
        try:
            entry = add_skill(item.get("path") if isinstance(item, dict) else None)
            if isinstance(item, dict) and item.get("default_on") is True:
                set_skill(entry["id"], True)
            added += 1
        except RegistryError as exc:
            skipped.append(f"{str(item.get('name') if isinstance(item, dict) else '')[:60]}: {exc}")
    return {"added": added, "skipped": skipped[:50]}


# --- audit ----------------------------------------------------------------------------------------

AUDIT_MAX = 1024 * 1024


def audit(event: dict) -> None:
    """One line per external call: tool, server, time, sizes, outcome. Never an argument or a result."""
    keep = {key: event.get(key) for key in ("server", "tool", "arg_bytes", "result_bytes", "outcome", "mode", "by",
                                            "redacted", "ms")}
    keep["at"] = now()
    target = audit_path()
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            if target.stat().st_size > AUDIT_MAX:
                os.replace(target, target.with_name(target.name + ".1"))
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(handle, "a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(keep, ensure_ascii=False) + "\n")
    except OSError:
        pass  # an audit line that cannot be written never stops the answer


def audit_lines(limit: int = 200) -> list[dict]:
    try:
        lines = audit_path().read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        with contextlib.suppress(ValueError):
            item = json.loads(line)
            if isinstance(item, dict):
                out.append(item)
    return out


# --- what the screen gets --------------------------------------------------------------------------

def server_view(server: dict, rules: dict) -> dict:
    view = {key: copy.deepcopy(server[key]) for key in ("id", "name", "kind", "added_at", "concurrency", server["kind"])}
    if server["kind"] == "stdio":
        view["resolved"] = resolved_command(server)
    review = server.get("review")
    view["review"] = None
    if review:
        tools = []
        for tool in review["tools"]:
            mode, why = tool_mode(server, tool, rules)
            given = ((server.get("consent") or {}).get("tools") or {}).get(tool["name"]) or {}
            tools.append({**{k: tool[k] for k in ("name", "title", "description", "schema", "read_only", "flags",
                                                  "blocked", "expose")},
                          "mode": mode, "chosen": given.get("mode", "off"), "why": why,
                          "auto_ok": not auto_problem(server, tool) and not tool["blocked"],
                          "auto_why": auto_problem(server, tool) if tool["read_only"] else None})
        view["review"] = {"identity": review["identity"], "fetched_at": review["fetched_at"], "tools": tools,
                          "instructions": review.get("instructions", ""), "diff": review.get("diff"),
                          "identity_before": review.get("identity_before")}
    view["drift"] = server.get("drift")
    view["problem"] = server_ok(server, rules)
    view["acknowledged"] = bool(server.get("consent")) and server["consent"].get("fp") == fingerprint(server) \
        and server["consent"].get("machine") == machine_id()
    view["policy"] = policy_problem(server, rules)
    view["data_flow"] = data_flow(server)
    view["secrets"] = secret_state(server)
    view["github"] = is_github(server)
    return view


def skill_view(skill: dict, rules: dict) -> dict:
    view = {key: copy.deepcopy(skill.get(key)) for key in ("id", "name", "description", "path", "hash", "size", "files",
                                                           "scripts", "warnings", "hidden", "license", "default_on",
                                                           "added_at")}
    view["problem"] = skill_ok(skill, rules)
    view["consented"] = view["problem"] is None
    return view


def view() -> dict:
    data, rules = load(), policy()
    return {"policy": {key: rules[key] for key in ("disabled", "skills_disabled", "force_ask", "source", "error")}
            | {"limits": {key: rules[key] is not None for key in ("allowed_commands", "allowed_hosts", "allowed_servers")}},
            "servers": [server_view(s, rules) for s in data["servers"]],
            "skills": [skill_view(s, rules) for s in data["skills"]]}


def choices() -> dict:
    """What the chat's picker offers: tools that may be used now and consented skills."""
    data, rules = load(), policy()
    tools = [{k: t[k] for k in ("expose", "server_name", "tool", "mode", "title", "read_only")}
             for t in usable_tools(data, rules)] if not rules["disabled"] else []
    skills = [{"id": s["id"], "name": s["name"], "description": s["description"][:300], "default_on": s.get("default_on", False)}
              for s in data["skills"] if skill_ok(s, rules) is None]
    return {"tools": tools, "skills": skills, "disabled": rules["disabled"]}
