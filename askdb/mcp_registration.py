"""Inspect just askdb's optional external stdio registration. Repair only after a preview.

Never open the apps' settings, enumerate/start unrelated servers or trust a command supplied
by a browser. Unrecognized CLI output, extra env/arguments and non-user scopes are read-only.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from starlette.routing import Route

from . import apps, backends, connections, lanaccess, osdep

NAMES = ("claude_code", "opencode")
MESSAGES = {
    "missing": "askdb 등록이 없습니다.",
    "moved": "등록한 실행 파일이 현재 위치와 다릅니다.",
    "gone": "등록한 프로젝트 폴더가 없습니다.",
    "other": "다른 프로젝트에 연결되어 있습니다. 그 프로젝트에서 확인하세요.",
    "failed": "등록은 되어 있지만 연결되지 않았습니다.",
    "current": "현재 경로로 등록되어 있습니다.",
    "protected": "다른 명령, 추가 설정 또는 관리되는 항목이라 변경할 수 없습니다.",
    "unavailable": "연결이 꺼져 있거나 실행 파일을 사용할 수 없습니다.",
    "unknown": "이 버전에서는 등록 정보를 안전하게 확인할 수 없습니다.",
}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MISSING = re.compile(r"(?:no (?:such )?(?:mcp )?server (?:found )?(?:with (?:the )?name:? )?['\"]?askdb|"
                     r"(?:mcp )?server ['\"]?askdb['\"]? (?:was )?not found)\b", re.I)


def _owned(command) -> bool:
    if not (isinstance(command, list) and len(command) in (3, 5)
            and all(isinstance(s, str) and s and len(s) <= 4096 and not re.search(r"[\x00-\x1f]", s)
                    for s in command) and command[-2] == "mcp"):
        return False
    if not all(Path(s).is_absolute() and not s.startswith(("//", "\\\\")) for s in (command[0], command[-1])):
        return False
    exe = Path(command[0]).name.lower()
    if len(command) == 3:
        return exe in ("askdb", "askdb.exe", "askdb-app", "askdb-app.exe")
    return bool(re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?", exe)) and command[1:3] == ["-m", "askdb"]


def parse(text: str):
    """Return only an exact plain user-scope stdio invocation. Never return credentials or raw output."""
    text = ANSI.sub("", text).strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            return None
        if not isinstance(obj, dict) or set(obj) - {"name", "scope", "type", "command", "args", "status"}:
            return None
        if obj.get("name") != "askdb" or obj.get("scope") != "user" or obj.get("type", "stdio") not in ("stdio", "local"):
            return None
        args = obj.get("args", [])
        if not isinstance(args, list):
            return None
        command = obj.get("command")
        argv = [command, *args] if isinstance(command, str) else command if not args else None
        status = str(obj.get("status", ""))
    else:
        fields = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line == "askdb:" or line.startswith("To remove this server, run:"):
                continue
            label, _, part = line.partition(":")
            if label not in ("Scope", "Status", "Type", "Command", "Args") or label in fields:
                return None
            fields[label] = part.strip()
        if not re.fullmatch(r"User(?: config)?(?: \(.*\))?", fields.get("Scope", ""), re.I):
            return None
        if fields.get("Type", "").lower() not in ("stdio", "local"):
            return None
        match = re.fullmatch(r"(-m askdb )?mcp (.+)", fields.get("Args", ""))
        if not match or " --" in match[2]:
            return None
        argv = [fields.get("Command", "").strip('"'), *(["-m", "askdb"] if match[1] else []),
                "mcp", match[2].strip('"')]
        status = fields.get("Status", "")
    if not _owned(argv):
        return None
    return argv, bool(re.search(r"fail|error|disconnected|not connected|disabled|unreachable", status, re.I))


def _executable(project, name):
    settings, error = backends.load_settings()
    if error or name not in connections.enabled_ids(settings) or not connections.allowed(settings, project, name)[0]:
        return None
    adapter = backends.BACKENDS[name]
    if name in apps.ADAPTERS and apps.refusal(adapter, backends.env_consent_of(adapter)):
        return None
    return backends.executable(adapter, verify=False)


def _backup(name):
    return backends.settings_path().with_name(f"mcp-{name}-previous.json")


def _previous(name, expected):
    path = _backup(name)
    try:
        if path.is_symlink() or path.stat().st_size > 50000:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(data, dict) and data.get("installed") == expected and "before" in data
            and (data["before"] is None or _owned(data["before"]))):
        return data
    return None


def _remember(name, before, installed):
    path = _backup(name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as out:
            json.dump({"installed": installed, "before": before}, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


async def _run(exe, name, *words):
    argv = [str(exe), "mcp", *words]
    return await backends.capture(argv, 10, env=backends.child_env(backends.BACKENDS[name]), keep=16384)


async def _inspect(exe, name, expected):
    if not exe:
        return "unavailable", None
    code, out, err = await _run(exe, name, "get", "askdb")
    if code != 0:
        return ("missing" if code is not None and MISSING.search(out + "\n" + err) else "unknown"), None
    parsed = parse(out)
    if parsed is None:
        return "protected", None
    old, failed = parsed
    if Path(old[-1]) != Path(expected[-1]):
        return ("other" if (Path(old[-1]) / "project.yaml").is_file() else "gone"), old
    if old[:-1] != expected[:-1]:
        return "moved", old
    return ("failed" if failed else "current"), old


async def check(project, name, exe=None):
    if name not in NAMES:
        raise ValueError("지원하지 않는 연결입니다.")
    if exe is None:
        exe = await asyncio.to_thread(_executable, project, name)
    expected = [*osdep.self_command(), "mcp", str(project.root)]
    state, old = await _inspect(exe, name, expected)
    saved = _previous(name, expected)
    undo = bool(saved and old == expected and saved["before"] != old)
    before = saved["before"] if undo else None
    revision = hashlib.sha256(json.dumps([str(exe), name, state, old, expected, before, undo]).encode()).hexdigest()
    return {"state": state, "message": MESSAGES[state], "scope": "user", "old": old, "expected": expected,
            "revision": revision, "can_repair": state in ("missing", "moved", "gone", "failed") and _owned(expected),
            "can_undo": undo, "before": before}


async def apply(project, name, data):
    if name not in NAMES or data.get("agree") is not True or data.get("action") not in ("repair", "undo"):
        raise ValueError("등록 범위와 변경할 경로를 확인하고 동의하세요.")
    exe = await asyncio.to_thread(_executable, project, name)
    if exe is None:
        raise ValueError(MESSAGES["unavailable"])
    shown = await check(project, name, exe)
    undo = data["action"] == "undo"
    if shown["revision"] != data.get("revision") or not shown["can_undo" if undo else "can_repair"]:
        raise ValueError("등록 상태가 바뀌었거나 수정할 수 없습니다. 다시 확인하세요.")
    old, target = shown["old"], shown["before" if undo else "expected"]
    if not undo:
        _remember(name, old, target)
    scope = ["--scope", "user"] if name == "claude_code" else []

    async def add(command):
        return (await _run(exe, name, "add", *scope, "askdb", "--", *command))[0] == 0

    if old and (await _run(exe, name, "remove", *scope, "askdb"))[0] != 0:
        raise ValueError("이전 등록을 해제하지 못했습니다. 등록 경로를 확인하세요.")
    if target and not await add(target):
        state, current = await _inspect(exe, name, shown["expected"])
        if current != target:
            if old and state == "missing" and await add(old):
                raise ValueError("새 등록이 실패해 이전 등록을 복원했습니다.")
            raise ValueError("등록하지 못했습니다. 이전 경로 기록을 보관했습니다. 다시 확인하세요.")
    after = await check(project, name, exe)
    if (target is None and after["state"] != "missing") or after["old"] != target:
        raise ValueError("변경 결과를 확인하지 못했습니다. 등록 상태를 다시 확인하세요.")
    if undo:
        _backup(name).unlink(missing_ok=True)
    return after


def routes(ctx):
    lock = asyncio.Lock()

    @ctx.api
    async def registration(request):
        if not lanaccess.arrived_locally(request.scope) or getattr(ctx.control, "remote", False):
            raise ctx.ApiError(403, "이 PC에서만 등록을 확인하거나 바꿀 수 있습니다.")
        _, project, _ = ctx.open_project(request)
        name = request.path_params["backend"]
        try:
            if request.method in ("GET", "HEAD"):
                return await check(project, name)
            data = await ctx.body(request)
            async with lock:
                return await apply(project, name, data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        except OSError:
            raise ctx.ApiError(409, "등록 변경 기록을 저장할 수 없습니다.") from None

    return [Route(ctx.base + "/mcp-registration/{backend}", registration, methods=["GET", "POST"])]
