"""The account folder: every preference of this person that belongs to no project, in one fixed
place per account (`ASKDB_CONFIG_DIR`, else `osdep.config_home()`: Windows `%APPDATA%\\askdb`).
It never follows the current folder, the program's folder or the program's version.

What lives here (`FILES`): the AI connections with their consents and tests (`settings.json`), the
API keys (`vault.json`), where the projects are (`location.json`), the screen's preferences
(`ui.json`, which the page used to keep only in the browser, per address and port), sharing, the
desktop app and the wider use of an app connection. Projects keep their own settings
(`project.yaml` and the rest) in the project folder.

`ui.json` is what the page keeps for itself: the three items it once had only in `localStorage`
(`askdb.mode`, `askdb.theme`, `askdb.ui`). The server's copy wins; the browser's is a cache, and
the first page that finds the server without one sends its own once (`GET`/`PUT /api/ui`).
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
from datetime import datetime
from pathlib import Path

from . import osdep

UI_FILE = "ui.json"
UI_VERSION = 1
UI_KEYS = ("askdb.mode", "askdb.theme", "askdb.ui")
UI_MAX = 64 * 1024  # bytes of the whole file; the page keeps `askdb.ui` under 8 KB
MODES, THEMES = ("app", "desktop"), ("light", "dark")

# name -> (what it holds, kind). kind: "settings" (a preference, in a settings backup), "secret" (only
# encrypted, on request), "state" (made by askdb as it runs: not backed up), "log".
FILES = {
    "settings.json": ("AI 연결과 기본 모델, 동의, 연결 테스트 기록, Claude Code 같은 프로그램의 경로, 환경 변수 동의, "
                      "네트워크(프록시), 근거·후속 질문·의미 검색, 위키에 쓰는 이름", "settings"),
    "vault.json": ("API 키 (비밀 저장소, 이 계정만 읽을 수 있는 파일)", "secret"),
    "location.json": ("프로젝트 저장 위치, 최근에 쓴 위치, 백업 폴더와 자동 백업 보관 개수", "settings"),
    UI_FILE: ("화면: 테마, 화면 모드, 줄 간격, 고급 기능 표시, 코드 문법 색, 비교 방식, 사이드바 너비·접기, "
              "탐색기 정렬과 펼침, 열린 탭, 위키 보기", "settings"),
    "share.json": ("공유: 켜짐 여부, 이 PC의 주소와 포트", "settings"),
    "lan.json": ("다른 PC에서 열기: 켜짐 여부, 받을 주소, 접속 키 (이 PC에서만 쓰고 백업하지 않습니다)", "state"),
    "app-wider.json": ("앱 연결을 더 넓게 쓰기: 기능별 동의와 한도", "settings"),
    "desktop.json": ("데스크톱 앱: 연결 목록, 시작할 때 열 것, 창 위치", "settings"),
    "sched.json": ("예약 작업: 이 PC의 하루 모델 호출 한도", "settings"),
    "sched-usage.json": ("예약 작업이 오늘 쓴 모델 호출 수 (askdb가 씁니다)", "state"),
    "peer.json": ("다른 PC와 연결: 켜짐 여부, 주소와 포트, 이 PC의 이름, 동의", "settings"),
    "peers.json": ("다른 PC와 연결: 짝지은 PC와 그 공개 키", "settings"),
    "peer": ("이 PC의 연결용 키와 초대·승인 대기 (백업하지 않습니다)", "secret"),
    "peer-audit.jsonl": ("다른 PC가 가져간 것과 거절한 요청의 기록", "log"),
    "app-usage.json": ("앱 연결 사용 횟수와 잠시 멈춤 기록 (askdb가 씁니다)", "state"),
    "migration.json": ("이전 위치 안내에서 고른 것", "state"),
    "connections-state.json": ("AI 연결마다 실제로 쓴 기록: 마지막 성공·실패, 걸린 시간 (askdb가 씁니다)", "state"),
    "settings.v1.json": ("여러 AI 연결 이전 형식의 settings.json 사본 (처음 저장할 때 한 번 만듭니다)", "state"),
    "run": ("실행 중인 askdb의 포트와 이번 실행의 비밀값, 저장 위치마다 마지막 포트 (askdb가 씁니다)", "state"),
    "share-log.jsonl": ("공유 링크가 열린 기록", "log"),
    "app.log": ("데스크톱 앱의 실행 기록", "log"),
}


class AccountError(OSError):
    """The account folder cannot be used; the message says what to do."""


def folder() -> Path:
    given = os.environ.get("ASKDB_CONFIG_DIR", "").strip()
    return Path(given).expanduser() if given else osdep.config_home()


def origin() -> str:
    return "env" if os.environ.get("ASKDB_CONFIG_DIR", "").strip() else "default"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_private(path: Path, data: bytes) -> None:
    """Folder 0700, file 0600, a temp file then replace (the way `settings.json` is written)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as out:
            osdep.make_private(out.fileno())
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        osdep.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


def unwritable(where: Path, exc: OSError) -> AccountError:
    return AccountError(
        f"설정 폴더에 쓸 수 없습니다: {where} ({exc.strerror or type(exc).__name__}). "
        "폴더의 권한과 남은 공간을 확인하거나, 쓸 수 있는 폴더를 환경 변수 ASKDB_CONFIG_DIR 로 지정한 뒤 다시 실행하세요. "
        "askdb는 임시 폴더로 대신 쓰지 않습니다.")


def probe(where: Path | None = None) -> str | None:
    """Make the folder if needed and write, read and remove a small file there. None when that worked,
    else the reason (Korean)."""
    where = folder() if where is None else where
    test = where / f".askdb-probe-{secrets.token_hex(6)}"
    try:
        where.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = os.open(test, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as out:
            out.write(b"askdb")
        if test.read_bytes() != b"askdb":
            return "읽은 내용이 다릅니다"
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    finally:
        with contextlib.suppress(OSError):
            test.unlink()
    return None


def ensure_writable() -> Path:
    """The account folder, made and tried; AccountError (loud, with the fix) when it cannot be written."""
    where = folder()
    reason = probe(where)
    if reason is not None:
        raise unwritable(where, OSError(0, reason))
    return where


# --- ui.json --------------------------------------------------------------------------------------

def check_ui(prefs) -> dict:
    """The preferences as they will be kept; ValueError (Korean) for anything else. A key may be None
    (the page removed it)."""
    if not isinstance(prefs, dict):
        raise ValueError("화면 설정은 JSON 객체여야 합니다.")
    unknown = [key for key in prefs if key not in UI_KEYS]
    if unknown:
        raise ValueError(f"알 수 없는 화면 설정입니다: {', '.join(map(str, unknown))[:200]}")
    out: dict = {}
    mode, theme, rest = prefs.get("askdb.mode"), prefs.get("askdb.theme"), prefs.get("askdb.ui")
    if mode is not None:
        if mode not in MODES:
            raise ValueError("화면 모드는 app 또는 desktop 입니다.")
        out["askdb.mode"] = mode
    if theme is not None:
        if theme not in THEMES:
            raise ValueError("테마는 light 또는 dark 입니다.")
        out["askdb.theme"] = theme
    if rest is not None:
        if not isinstance(rest, dict):
            raise ValueError("askdb.ui 는 JSON 객체여야 합니다.")
        out["askdb.ui"] = rest
    if len(json.dumps(out, ensure_ascii=False).encode("utf-8")) > UI_MAX:
        raise ValueError("화면 설정이 너무 큽니다.")
    return out


def ui_path() -> Path:
    return folder() / UI_FILE


def load_ui() -> dict | None:
    """{"prefs", "updated_at"}, or None when the server keeps none yet (the page then sends its own once).
    A damaged file counts as none: the page's copy is better than nothing."""
    try:
        data = json.loads(ui_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        prefs = check_ui(data.get("prefs", {}))
    except ValueError:
        return None
    return {"prefs": prefs, "updated_at": data.get("updated_at") if isinstance(data.get("updated_at"), str) else None}


def save_ui(prefs) -> dict:
    kept = check_ui(prefs)
    record = {"version": UI_VERSION, "prefs": kept, "updated_at": now()}
    try:
        write_private(ui_path(), json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"))
    except OSError as exc:
        raise unwritable(folder(), exc) from None
    return {"prefs": kept, "updated_at": record["updated_at"]}


# --- what the 저장 위치 card shows ------------------------------------------------------------------

def _entry(path: Path, holds: str, kind: str) -> dict:
    found = {"name": path.name, "path": str(path), "holds": holds, "kind": kind, "exists": False,
             "bytes": None, "modified": None}
    with contextlib.suppress(OSError):
        info = path.stat()
        found.update(exists=True, bytes=info.st_size,
                     modified=datetime.fromtimestamp(info.st_mtime).isoformat(timespec="seconds"))
    return found


def _free(where: Path) -> int | None:
    for candidate in (where, *where.parents):
        with contextlib.suppress(OSError):
            return shutil.disk_usage(candidate).free
    return None


def roaming(where: Path) -> bool:
    """Windows: the folder is in the roaming part of the profile (`%APPDATA%`)."""
    base = os.environ.get("APPDATA", "") if osdep.WINDOWS else ""
    if not base:
        return False
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        return Path(where).resolve().is_relative_to(Path(base).resolve())
    return False


def warnings_of(where: Path, projects: bool) -> list[dict]:
    """Where a folder lives, said plainly: network, sync folder, removable disk, roaming profile."""
    from . import location

    found = [item for item in location.warnings_of(where) if item["code"] != "shared"] if where.exists() else []
    if roaming(where):
        found.append({"code": "roaming", "info": True, "text": (
            "Windows 로밍 프로필 폴더(%APPDATA%)입니다. 조직이 로밍 프로필을 쓰면 로그인·로그아웃할 때 다른 PC와 "
            "동기화됩니다." + (" 프로젝트처럼 큰 데이터는 여기에 두지 마세요." if projects else " 설정 파일은 작아서 괜찮습니다."))})
    return found


def report(workspace: Path | None, test_write: bool = True) -> dict:
    """The 설정 › 저장 위치 card: the exact folders and files, what each file holds, the room left,
    whether the account folder can be written now, and warnings. No value of any file is read."""
    where = folder()
    files = [_entry(where / name, holds, kind) for name, (holds, kind) in FILES.items()]
    logs = [item for item in files if item["kind"] == "log"]
    out = {
        "folder": str(where), "origin": origin(), "exists": where.is_dir(), "free": _free(where),
        "writable": None, "write_error": None, "files": [item for item in files if item["kind"] != "log"],
        "logs": logs, "logs_folder": str(where), "warnings": warnings_of(where, False),
        "workspace": str(workspace) if workspace is not None else None,
        "workspace_warnings": warnings_of(workspace, True) if workspace is not None else [],
        "project_files": "project.yaml, categories.yml, evals.yml, semantic/ (기준), 위키·대화·올린 파일: 각 프로젝트 폴더",
    }
    if test_write:
        reason = probe(where)
        out["writable"], out["write_error"] = reason is None, reason
    return out


def startup_lines(workspace: Path | None, how: str | None = None) -> list[str]:
    """What `serve` prints once at start: the folders it resolved. Paths only, never a value."""
    where = folder()
    lines = [f"설정 폴더: {where}" + (" (환경 변수 ASKDB_CONFIG_DIR)" if origin() == "env" else ""),
             f"  설정 {where / 'settings.json'} · 비밀 저장소 {where / 'vault.json'} · 화면 {where / UI_FILE}"]
    if workspace is not None:
        lines.append(f"프로젝트 저장 위치: {workspace}" + (f" ({how})" if how else ""))
    return lines
