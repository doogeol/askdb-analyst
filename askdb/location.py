"""Where askdb keeps the user's projects: the saved choice (`location.json` in the config folder),
how it is resolved at start, the markers that identify a workspace, and the one gate every
folder name passes (`check`). Design: docs/design-storage-location.md §1.

Nothing here asks which system it runs on: whatever differs between systems is asked of `osdep`.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import secrets
import shutil
import stat
import threading
import unicodedata
from datetime import datetime
from pathlib import Path

from . import osdep

MARKER = ".askdb-workspace.json"
TOMBSTONE = ".askdb-moved.json"
INCOMING = ".askdb-incoming.json"
LOCK = ".askdb.lock"
PROBE_PREFIX = ".askdb-probe-"
JUNK = {".DS_Store", "desktop.ini", "Thumbs.db", LOCK}  # a folder holding only these is empty
PROJECT = re.compile(r"[A-Za-z0-9가-힣_-]{1,64}")  # the same rule as web.PROJECT_ID (which imports this module)
ID = re.compile(r"[0-9a-f]{32}")
PURPOSES = ("use", "move", "backup", "export", "scan")
MB, GIB = 1 << 20, 1 << 30
SCAN_LIMIT = 5000  # entries of one folder looked at (a share can be slow)
LONG_FROM, LONG_TO = 60, 120  # Windows: a path longer than the first is a warning, than the second a problem
PROBE_TIMEOUT = 10.0  # seconds `check` waits for a folder that may be a dead share
WALK_LIMIT = 300_000  # entries of the whole workspace looked at by the move survey
CLOUD = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "box", "naver mybox", "synology")
SECRET_FOLDERS = ("~/.ssh", "~/.aws", "~/.gnupg", "~/.azure", "~/.kube", "~/.docker")


class LocationError(OSError):
    """`location.json` could not be written; the message is for the user."""


class Held(Exception):
    """Another askdb holds the workspace's `.askdb.lock`."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def size(count: int) -> str:
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# --- the file ---------------------------------------------------------------------------------

def path() -> Path:
    from . import backends  # heavy: not for `askdb mcp`
    return backends.settings_path().parent / "location.json"


def defaults() -> dict:
    return {"version": 1, "workspace": None, "workspace_id": None, "set_at": None, "recent": [],
            "previous": None, "move": None, "backup": {"folder": None, "keep": 5}}


def _raw() -> tuple[dict | None, bool]:
    """(parsed object, damaged). A missing file is an empty object; a damaged one is None."""
    from . import backends  # heavy: not for `askdb mcp`
    try:
        data = json.loads(backends.read_text(path()))
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError, RecursionError):
        return None, True
    return (data, False) if isinstance(data, dict) else (None, True)


def read() -> tuple[dict, str | None]:
    """(settings, error). A bad field means its default; a damaged file means all defaults. The
    file is never rewritten here. A relative `workspace` is kept as it is: `resolve` calls it
    unusable, which is more honest than quietly using the default."""
    from . import backends  # heavy: not for `askdb mcp`
    out, (raw, damaged) = defaults(), _raw()
    broken = f"저장 위치 설정 파일을 읽을 수 없어 기본 위치를 씁니다: {backends.tilde(str(path()))}"
    if damaged or raw is None:
        return out, broken
    bad = False

    def text(value) -> bool:
        return isinstance(value, str) and bool(value.strip()) and "\0" not in value

    if raw.get("workspace") is not None:
        if text(raw["workspace"]):
            out["workspace"] = raw["workspace"]
        else:
            bad = True
    if raw.get("workspace_id") is not None:
        if isinstance(raw["workspace_id"], str) and ID.fullmatch(raw["workspace_id"]):
            out["workspace_id"] = raw["workspace_id"]
        else:
            bad = True
    if raw.get("set_at") is not None:
        if isinstance(raw["set_at"], str):
            out["set_at"] = raw["set_at"]
        else:
            bad = True
    if "recent" in raw:
        if isinstance(raw["recent"], list):
            out["recent"] = [item for item in raw["recent"] if text(item)][:5]
        else:
            bad = True
    for key in ("previous", "move"):
        if raw.get(key) is not None:
            if isinstance(raw[key], dict):
                out[key] = raw[key]
            else:
                bad = True
    if "backup" in raw:
        section = raw["backup"]
        if isinstance(section, dict):
            folder, keep = section.get("folder"), section.get("keep", 5)
            if folder is None or text(folder):
                out["backup"]["folder"] = folder
            else:
                bad = True
            if isinstance(keep, int) and not isinstance(keep, bool) and 1 <= keep <= 30:
                out["backup"]["keep"] = keep
            else:
                bad = True
        else:
            bad = True
    return out, broken if bad else None


def _write(data: dict) -> None:
    """Like `backends.save_settings`: folder 0700, file 0600, temp file then replace."""
    from . import backends  # heavy: not for `askdb mcp`
    file = path()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = file.with_name(file.name + ".tmp")
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            osdep.make_private(out.fileno())  # a leftover temp file keeps its old mode otherwise
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())  # the switch of a move relies on this file surviving a power cut
        osdep.replace(temp, file)
        osdep.fsync_dir(file.parent)
    except OSError as exc:
        raise LocationError(f"저장 위치 설정 파일을 저장하지 못했습니다: {backends.tilde(str(file))} ({exc.strerror})") from None


def update(**fields) -> dict:
    """Change some fields of the file and keep every other key it holds (a later version's too).
    Returns the settings as `read` sees them."""
    raw, _ = _raw()
    raw = dict(raw or {})
    raw.update(fields)
    raw.setdefault("version", 1)
    _write(raw)
    return read()[0]


def _same_text(a: str, b: str) -> bool:
    try:
        return osdep.same(a, b)
    except OSError:
        return os.path.normcase(a) == os.path.normcase(b)


def remember(path: Path, id: str) -> None:
    """The chosen workspace becomes the saved one, and the newest entry of `recent` (at most 5)."""
    text = str(path)
    old = read()[0]["recent"]
    recent = [text, *(item for item in old if not _same_text(item, text))][:5]
    update(workspace=text, workspace_id=id, set_at=now(), recent=recent)


def use_default(old: Path | None) -> None:
    """Back to the default place. The one left stays in `recent`, first."""
    recent = read()[0]["recent"]
    if old is not None:
        recent = [str(old), *(item for item in recent if not _same_text(item, str(old)))][:5]
    update(workspace=None, workspace_id=None, set_at=now(), recent=recent)


def recent_existing() -> list[str]:
    found = []
    for item in read()[0]["recent"]:
        with contextlib.suppress(OSError):
            if os.path.isdir(item):
                found.append(item)
    return found


# --- resolution -------------------------------------------------------------------------------

@dataclasses.dataclass
class Place:
    path: Path
    origin: str  # cli | env | saved | default
    state: str  # ok | new | missing | mismatch | moved | incoming | unusable
    id: str | None = None
    detail: dict = dataclasses.field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.state in ("ok", "new")

    @property
    def pinned(self) -> bool:
        return self.origin in ("cli", "env")

    @property
    def how(self) -> str:
        return {"cli": "명령줄에서 지정", "env": "환경 변수 ASKDB_DATA_DIR", "saved": "설정에서 지정",
                "default": "기본 위치"}[self.origin]


def default_workspace(frozen: bool = True) -> Path:
    """The one default place, the same for the packaged app and a run from source (`frozen` is kept
    for the callers): never the current folder or the program's folder. Before 0.8.5 a run from source
    (and `askdb web` of the packaged app before 0.7.0) used `./projects`: `legacy` offers to copy it."""
    return (osdep.data_home() / "projects").resolve()


def _read_json(file: Path) -> dict | None:
    """None when the file is not there; {} when it is there but cannot be read (still counts)."""
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def marker(folder: Path) -> dict | None:
    data = _read_json(Path(folder) / MARKER)
    return data if data and isinstance(data.get("id"), str) and ID.fullmatch(data["id"]) else None


def write_marker(folder: Path) -> str:
    """The workspace's id. Created once (`O_EXCL`), never rewritten; FileExistsError if there is one."""
    import uuid

    ident = uuid.uuid4().hex
    handle = os.open(Path(folder) / MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
        osdep.make_private(out.fileno())
        json.dump({"format": 1, "id": ident, "created_at": now()}, out, ensure_ascii=False)
    return ident


def tombstone(folder: Path) -> dict | None:
    return _read_json(Path(folder) / TOMBSTONE)


def incoming(folder: Path) -> dict | None:
    return _read_json(Path(folder) / INCOMING)


def _names(folder: Path) -> list[str]:
    names: list[str] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) >= SCAN_LIMIT:
                    break
    except OSError:
        pass
    return names


def projects(folder: Path, names: list[str] | None = None) -> list[str]:
    """Names of the project folders directly inside `folder` (links are not followed)."""
    found = []
    for name in _names(folder) if names is None else names:
        nfc = unicodedata.normalize("NFC", name)
        child = Path(folder) / name
        # os.path, not Path: a neighbour this account may not look into (/root seen from `/`) is no project
        if PROJECT.fullmatch(nfc) and not osdep.is_link(child) and os.path.isfile(child / "project.yaml"):
            found.append(nfc)
    return sorted(found)


def _kind(folder: Path) -> tuple[str, list[str]]:
    """("empty" | "workspace" | "other", its projects) for an existing folder."""
    names = _names(folder)
    found = projects(folder, names)
    if MARKER in names or found:
        return "workspace", found
    return ("empty" if all(name in JUNK for name in names) else "other"), found


def _within(a: Path, b: Path) -> bool:
    """`a` is `b` or inside it."""
    return a == b or a.is_relative_to(b)


def system_roots() -> list[Path]:
    roots = [*osdep.system_roots_os(), *(Path(name).expanduser() for name in SECRET_FOLDERS)]
    found = []
    for root in roots:
        with contextlib.suppress(OSError, RuntimeError):
            found.append(root.resolve())
    return found


def _config_roots() -> tuple[Path, Path | None]:
    from . import backends  # heavy: not for `askdb mcp`
    config = backends.settings_path().parent.resolve()
    program = osdep.program_dir()
    return config, program


RELATIVE = "전체 경로를 입력하세요. 예: D:\\askdb-data"
SYSTEM = "시스템 폴더에는 둘 수 없습니다."
OWN = "askdb의 설정 폴더나 프로그램 폴더에는 둘 수 없습니다."
ROOT = "드라이브나 홈 폴더 자체는 쓸 수 없습니다. 그 안에 폴더를 만들어 지정하세요."
NOT_DIR = "폴더가 아닙니다."
SAME = "지금 쓰는 위치입니다."
WORKSPACE = "지금 저장 위치의 안이나 바깥 폴더는 고를 수 없습니다."


def _cheap(real: Path, above: bool = True) -> list[tuple[str, str]]:
    """The rules that look at the name only: root, system, own. `resolve` runs them on a saved
    or environment path too (design T8). `above=False` (a folder only read: scan, the folder
    browser) refuses a folder inside a protected one but not one that merely contains it."""
    found = []
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    if real.parent == real or home is not None and (real == home or home.is_relative_to(real)):
        found.append(("root", ROOT))
    if any(_within(real, root) or above and root.is_relative_to(real) for root in system_roots()):
        found.append(("system", SYSTEM))
    config, program = _config_roots()
    if _within(real, config) or above and config.is_relative_to(real) or program is not None and _within(real, program):
        found.append(("own", OWN))
    return found


def resolve(argument: Path | None, frozen: bool) -> Place:
    """Design §1.2, steps 1 to 3. Creates nothing."""
    data, error = read()
    env = os.environ.get("ASKDB_DATA_DIR", "").strip()
    if argument is not None:
        origin, raw = "cli", str(argument)
    elif env:
        origin, raw = "env", env
    elif data["workspace"]:
        origin, raw = "saved", data["workspace"]
    else:
        origin, raw = "default", None
    if origin in ("env", "saved"):
        given = Path(raw).expanduser()
        if not given.is_absolute():
            return Place(given, origin, "unusable", None, {"problem": RELATIVE})
        base = given
    elif origin == "cli":
        base = Path(raw).expanduser()
    else:
        base = default_workspace(frozen)
    try:
        where = base.resolve()
    except (OSError, RuntimeError):
        return Place(base, origin, "unusable", None, {"problem": NOT_DIR})
    if origin == "default" and error and not projects(where):  # do not start quietly empty
        return Place(where, origin, "unusable", None, {"problem": error})
    if origin in ("env", "saved"):
        rule = _cheap(where)
        if rule:
            return Place(where, origin, "unusable", None, {"problem": rule[0][1], "code": rule[0][0]})
    try:
        if tombstone(where) is not None:
            return Place(where, origin, "moved", None, {"to": (tombstone(where) or {}).get("to")})
        if incoming(where) is not None:
            return Place(where, origin, "incoming", None, dict(incoming(where) or {}))
        if not where.exists():
            return Place(where, origin, "new" if origin in ("default", "cli") else "missing")
        if not where.is_dir():
            return Place(where, origin, "unusable", None, {"problem": NOT_DIR})
        if (where / "project.yaml").exists():
            return Place(where, origin, "unusable", None,
                         {"problem": "프로젝트 폴더가 아니라 그 상위 폴더(작업 공간)를 지정하세요."})
    except OSError as exc:
        return Place(where, origin, "unusable", None, {"problem": f"폴더를 읽을 수 없습니다 ({exc.strerror})"})
    found = marker(where)
    ident = found["id"] if found else None
    if origin == "saved":
        if found and data["workspace_id"] and ident != data["workspace_id"]:
            return Place(where, origin, "mismatch", ident, {"expected": data["workspace_id"]})
        if not found and _kind(where)[0] == "other":
            return Place(where, origin, "mismatch", None, {"expected": data["workspace_id"]})
    return Place(where, origin, "ok", ident)


def prepare(place: Place) -> Place:
    """Make an `ok` or `new` place real: create the folder (0700 where modes exist) and write the
    marker when there is none (a workspace that existed before gets its id here)."""
    if not place.usable:
        raise ValueError("이 위치는 사용할 수 없는 상태입니다.")
    place.path.mkdir(mode=0o700, parents=True, exist_ok=True)
    found = marker(place.path)
    ident = place.id or (found["id"] if found else None)
    if ident is None:
        with contextlib.suppress(FileExistsError):  # a damaged marker is left as it is
            ident = write_marker(place.path)
    return dataclasses.replace(place, state="ok", id=ident)


def first_run(place: Place) -> bool:
    """The picker is shown: nothing was ever chosen and there is no project in the default place."""
    return place.origin == "default" and not path().exists() and not projects(place.path)


# --- one askdb per workspace ------------------------------------------------------------------

def hold(folder: Path, port: int | None = None):
    """Take `<folder>/.askdb.lock` for the life of the process; `Held` when another askdb has it.
    Byte 0 is the locked one (Windows refuses reads of it), so the note starts at byte 1."""
    file = Path(folder) / LOCK
    handle = os.fdopen(os.open(file, os.O_RDWR | os.O_CREAT, 0o600), "r+b")
    try:
        osdep.lock(handle)
    except BlockingIOError:
        handle.close()
        other = None
        with contextlib.suppress(OSError, ValueError):
            with open(file, "rb") as seen:
                seen.seek(1)
                other = json.loads(seen.read(400).decode("utf-8")).get("port")
        raise Held(f"이 저장 위치는 이미 실행 중인 askdb가 쓰고 있습니다 (포트 {other if other else '알 수 없음'}). "
                   "그 창을 쓰거나 끈 뒤 다시 실행하세요.") from None
    except BaseException:
        handle.close()
        raise
    handle.seek(0)
    handle.write(b"\n" + json.dumps({"pid": os.getpid(), "port": port}).encode("utf-8"))
    handle.truncate()
    handle.flush()
    return handle


def release(handle) -> None:
    with contextlib.suppress(OSError, ValueError):
        osdep.unlock(handle)
    with contextlib.suppress(OSError):
        handle.close()


# --- the probe --------------------------------------------------------------------------------

def _reason(exc: OSError) -> str:
    return {13: "권한이 없습니다", 1: "권한이 없습니다", 30: "읽기 전용입니다", 28: "공간이 없습니다",
            20: "폴더가 아닙니다", 2: "폴더가 없습니다"}.get(exc.errno or 0) or exc.strerror or type(exc).__name__


def _blank() -> dict:
    return {"case_insensitive": False, "no_write": None, "no_lock": None, "no_modes": False, "big_file": False,
            "free": None, "unicode_ok": True, "notes": []}


def _probe(folder: Path, purpose: str, big: bool) -> dict:
    out = _blank()
    work = Path(folder) / f"{PROBE_PREFIX}{secrets.token_hex(8)}"
    made = False
    try:
        try:
            os.mkdir(work, 0o700)
            made = True
            first, second = work / "a.probe", work / "b.probe"
            handle = os.open(first, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(handle, "wb") as out_file:
                osdep.make_private(out_file.fileno())
                out_file.write(b"a" * 4096)
                out_file.flush()
                os.fsync(out_file.fileno())
            if first.read_bytes() != b"a" * 4096:
                raise OSError(5, "읽은 내용이 다릅니다")
            second.write_bytes(b"")
            osdep.replace(first, second)
            if second.stat().st_size != 4096:
                raise OSError(5, "바꾼 파일의 크기가 다릅니다")
        except OSError as exc:
            out["no_write"] = _reason(exc)
            return out
        try:
            with open(second, "r+b") as one:
                osdep.lock(one)
                try:
                    with open(second, "r+b") as other:
                        try:
                            osdep.lock(other)
                        except BlockingIOError:
                            pass  # the lock holds, as it must
                        else:
                            osdep.unlock(other)
                            out["no_lock"] = "잠금이 적용되지 않습니다"
                finally:
                    osdep.unlock(one)
        except OSError as exc:
            out["no_lock"] = _reason(exc)
        try:
            (work / "Aa.probe").write_bytes(b"")
            out["case_insensitive"] = os.path.lexists(work / "aA.probe")
            word = "한글 이름.probe"
            (work / word).write_bytes(b"")
            listed = {unicodedata.normalize("NFC", name) for name in os.listdir(work)}
            out["unicode_ok"] = unicodedata.normalize("NFC", word) in listed
            if not out["unicode_ok"]:
                out["notes"].append("한글 파일 이름이 다른 형태로 저장됩니다.")
        except OSError as exc:
            out["no_write"] = _reason(exc)
            return out
        if osdep.has_modes():
            out["no_modes"] = stat.S_IMODE(second.stat().st_mode) != 0o600
        if purpose in ("use", "move"):
            try:
                import duckdb
            except ImportError:
                out["notes"].append("duckdb 를 불러올 수 없어 분석 DB 확인을 건너뜁니다.")
            else:
                database = str(work / "probe.duckdb")
                try:
                    connection = duckdb.connect(database)
                    try:
                        connection.execute("CREATE TABLE t (i INTEGER)")
                        connection.execute("INSERT INTO t VALUES (1)")
                    finally:
                        connection.close()
                    connection = duckdb.connect(database, read_only=True)
                    try:
                        connection.execute("SELECT i FROM t").fetchall()
                    finally:
                        connection.close()
                except Exception as exc:  # the engine's own message is the finding
                    out["no_lock"] = out["no_lock"] or str(exc)[:200]
        if big:
            try:
                with open(work / "big.probe", "wb") as huge:
                    huge.truncate(2**32 + 1)
            except OSError:
                out["big_file"] = True
            finally:
                with contextlib.suppress(OSError):
                    (work / "big.probe").unlink()
        return out
    finally:
        with contextlib.suppress(OSError):
            out["free"] = shutil.disk_usage(folder).free
        if made:
            osdep.rmtree(work, ignore_errors=True)


def probe(folder: Path, purpose: str, big: bool = False, timeout: float = 10.0) -> dict:
    """Try the folder the way askdb will use it (design §1.5). Runs in a thread: a share that
    does not answer is `no_write` with the reason `응답 없음`, not a hang."""
    box: list[dict] = []

    def run() -> None:
        try:
            box.append(_probe(Path(folder), purpose, big))
        except Exception as exc:  # never lets the thread end without an answer
            found = _blank()
            found["no_write"] = str(exc)[:200] or type(exc).__name__
            box.append(found)

    thread = threading.Thread(target=run, name="askdb-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive() or not box:
        found = _blank()
        found["no_write"] = "응답 없음"
        return found
    return box[0]


# --- the check --------------------------------------------------------------------------------

APPLIES = {
    "relative": PURPOSES, "not_dir": PURPOSES, "no_parent": ("use", "move", "backup", "export"),
    "missing": ("scan",), "root": ("use", "move", "backup"), "system": PURPOSES, "own": PURPOSES,
    "in_project": ("use", "move", "backup", "export"), "in_workspace": ("move", "backup", "export"),
    "same": ("use", "move"), "moved": ("use", "move"), "incoming": ("use", "move"),
    "not_empty": ("use", "move"), "exists": ("move",), "no_write": ("use", "move", "backup", "export"),
    "no_lock": ("use", "move"), "too_long": ("use", "move"),
    "no_space": ("use", "move", "backup", "export"), "collision": ("move",), "big_file": ("move",),
}
ORDER = list(APPLIES)  # the order of the design's table
QUIET = ("backup", "export", "scan")  # purposes for which a warning is information only
CLOUD_TEXT = ("동기화 폴더(OneDrive 등)로 보입니다. 분석 DB가 동기화 도중 깨지거나 잠길 수 있습니다. "
              "백업 폴더로는 좋지만 저장 위치로는 권하지 않습니다.")


def _survey(current: Path) -> dict:
    """What a move would have to carry, looked at without following links: the longest relative
    path, whether a file is 4 GiB or more, and names that differ only in case or normalisation."""
    longest, big, groups, seen = 0, False, [], 0
    stack = [(current, "")]
    while stack and seen < WALK_LIMIT:
        folder, rel = stack.pop()
        names: dict[str, list[str]] = {}
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    seen += 1
                    mine = f"{rel}{os.sep}{entry.name}" if rel else entry.name
                    longest = max(longest, len(mine))
                    names.setdefault(unicodedata.normalize("NFC", entry.name).casefold(), []).append(entry.name)
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not osdep.is_link(entry.path):
                                stack.append((Path(entry.path), mine))
                        elif entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_size >= 4 * GIB:
                            big = True
                    except OSError:
                        pass
        except OSError:
            continue
        groups.extend(found for found in names.values() if len(found) > 1)
    return {"longest": longest, "big": big, "groups": groups}


def _free(folder: Path) -> int | None:
    """Free bytes on the disk of `folder` or its nearest existing parent."""
    for candidate in (folder, *folder.parents):
        with contextlib.suppress(OSError):
            return shutil.disk_usage(candidate).free
    return None


def _links(typed: Path) -> bool:
    return any(osdep.is_link(part) for part in (typed, *typed.parents) if part.parent != part and os.path.lexists(part))


def _cloud(real: Path, typed: Path) -> bool:
    parts = {part.casefold() for part in (*real.parts, *typed.parts)}
    if any(part.startswith(CLOUD) for part in parts):
        return True
    roots = [Path(os.environ[name]) for name in ("OneDrive", "OneDriveCommercial") if os.path.isabs(os.environ.get(name, ""))]
    roots += [Path.home() / "Library" / "CloudStorage", Path.home() / "Library" / "Mobile Documents"]
    for root in roots:
        with contextlib.suppress(OSError, RuntimeError):
            if _within(real, root.resolve()):
                return True
    return osdep.online_only(real)


def warnings_of(folder: Path) -> list[dict]:
    """The warnings that describe where the current workspace lives (the 설정 card), without
    the probe: nothing is written to show them."""
    real, found = Path(folder), []
    if _cloud(real, real):
        found.append({"code": "cloud", "text": CLOUD_TEXT, "info": True})
    kind_of = osdep.volume_kind(real)
    if kind_of == "remote":
        found.append({"code": "network", "text": "네트워크 폴더입니다. 연결이 끊기면 askdb가 멈추거나 자료가 깨질 수 있습니다.", "info": True})
    elif kind_of == "removable":
        found.append({"code": "removable", "text": "뺄 수 있는 디스크입니다. 연결되어 있지 않으면 askdb가 시작할 때 위치를 다시 묻습니다.", "info": True})
    if real.is_dir() and osdep.others_can_read(real):
        found.append({"code": "shared", "text": "이 PC의 다른 사용자가 읽을 수 있는 위치일 수 있습니다. 대화와 올린 파일은 암호화되지 않습니다.", "info": True})
    return found


def usage(folder: Path, limit: float = 20.0) -> tuple[int, int] | None:
    """(bytes, regular files) under `folder` (links not followed), or None when the walk takes longer than `limit`."""
    import time

    end, total, count, stack = time.monotonic() + limit, 0, 0, [Path(folder)]
    while stack:
        if time.monotonic() > end:
            return None
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    with contextlib.suppress(OSError):
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            count += 1
        except OSError:
            continue
    return total, count


def check(path: str, purpose: str, current: Path | None, create: bool = False, need: int | None = None) -> dict:
    """Design §1.4: every rule about a folder someone names, as a Report. Nothing is created unless
    `create` (and only for `use`/`move`: the one missing level). `need` is what the caller knows the
    folder must hold: the bytes to copy for `move`, the whole amount for `backup` and `export`."""
    if purpose not in PURPOSES:
        raise ValueError(f"알 수 없는 용도입니다: {purpose}")
    report: dict = {"path": path if isinstance(path, str) else "", "exists": False, "kind": "missing",
                    "suggestion": None, "problems": [], "warnings": [], "free": None, "need": 0,
                    "probe": None, "projects": []}

    def problem(code: str, text: str) -> None:
        if purpose in APPLIES[code]:
            report["problems"].append({"code": code, "text": text})

    def warn(code: str, text: str, quiet: bool = False) -> None:
        report["warnings"].append({"code": code, "text": text, "info": quiet or purpose in QUIET})

    def finish() -> dict:
        report["problems"].sort(key=lambda item: ORDER.index(item["code"]))
        return report

    text = unicodedata.normalize("NFC", path.strip()) if isinstance(path, str) else ""
    expanded = os.path.expanduser(text) if text else ""
    if (not text or len(text) > 1000 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)
            or not os.path.isabs(expanded)):
        problem("relative", RELATIVE)
        return finish()
    typed = Path(expanded)
    try:
        real = typed.resolve()
    except (OSError, RuntimeError):
        problem("not_dir", NOT_DIR)
        return finish()
    report["path"] = str(real)
    where = Path(current).resolve() if current is not None else None
    try:
        exists = real.exists()
        if exists and not real.is_dir():
            report["exists"] = True
            problem("not_dir", NOT_DIR)
            return finish()
    except OSError:
        exists = False
    report["exists"] = exists
    if not exists:
        problem("missing", "폴더가 없습니다.")
        if not os.path.isdir(real.parent):
            problem("no_parent", f"상위 폴더가 없습니다: {osdep.display_path(real.parent)}")
    for code, words in _cheap(real, purpose != "scan"):
        problem(code, words)
    for folder in (real, *real.parents):
        with contextlib.suppress(OSError):
            if (folder / "project.yaml").is_file():
                problem("in_project", "프로젝트 폴더 안에는 둘 수 없습니다.")
                break
    if where is not None:
        if _same_path(real, where):
            problem("same" if purpose in ("use", "move") else "in_workspace", SAME if purpose in ("use", "move") else WORKSPACE)
        elif (_within(real, where) or where.is_relative_to(real)) and not (
                purpose in ("backup", "export") and _same_path(real, where / "_backups")):
            problem("in_workspace", WORKSPACE)
    kind, found = "missing", []
    if exists:
        if tombstone(real) is not None:
            problem("moved", "다른 곳으로 옮긴 폴더입니다.")
        if incoming(real) is not None:
            problem("incoming", "옮기다 만 폴더입니다.")
        kind, found = _kind(real)
        report["projects"] = found if kind == "workspace" else []
        if kind == "other":
            report["suggestion"] = str(real / "askdb-data")
            problem("not_empty", "비어 있지 않은 폴더입니다. 이 안에 askdb-data 폴더를 만들어 쓸까요?")
        if kind == "workspace":
            problem("exists", "이미 askdb 데이터가 있는 폴더입니다. 옮기려면 빈 폴더를 고르세요.")
    report["kind"] = kind

    long_paths = osdep.windows_paths()
    survey = None
    if purpose == "move" and where is not None and where.is_dir() and not report["problems"]:
        survey = _survey(where)
    if long_paths and purpose in ("use", "move"):
        if len(str(real)) > LONG_TO and kind in ("missing", "empty") and purpose == "use" or (
                survey is not None and len(str(real)) + survey["longest"] + 1 >= osdep.MAX_PATH):
            problem("too_long", f"경로가 너무 깁니다 (Windows {osdep.MAX_PATH}자 제한). 더 짧은 위치를 고르세요.")
        elif LONG_FROM < len(str(real)) <= LONG_TO:
            warn("long", "경로가 깁니다. 저장소나 올린 파일의 긴 이름이 260자 제한에 걸릴 수 있습니다.")

    if exists and kind == "workspace" and purpose == "use":
        listed = ", ".join(found) if found else "없음"
        warn("workspace_here", f"이 폴더의 askdb 데이터를 엽니다. 프로젝트 {len(found)}개: {listed}", quiet=True)

    created = False
    if (not exists and create and purpose in ("use", "move") and not report["problems"]
            and real.parent.is_dir()):
        try:
            os.mkdir(real, 0o700)
            created, exists = True, True
            report["exists"], report["kind"] = True, "empty"
        except OSError as exc:
            problem("no_write", f"이 폴더에 쓸 수 없습니다 ({_reason(exc)}).")
    result = None
    if exists and purpose != "scan" and not report["problems"]:
        result = probe(real, purpose, big=bool(survey and survey["big"]), timeout=PROBE_TIMEOUT)
        report["probe"] = result
        if result["no_write"]:
            problem("no_write", f"이 폴더에 쓸 수 없습니다 ({result['no_write']}).")
        if result["no_lock"] and not result["no_write"]:
            problem("no_lock", "이 위치에서는 파일 잠금이 되지 않아 분석 DB를 안전하게 쓸 수 없습니다.")
        if result["case_insensitive"] and survey and survey["groups"]:
            names = [name for group in survey["groups"] for name in group][:20]
            problem("collision", f"대소문자만 다른 이름이 있어 이 디스크로 옮길 수 없습니다: {', '.join(names)}")
        if result["big_file"]:
            problem("big_file", "4GB가 넘는 파일이 있어 이 디스크로 옮길 수 없습니다.")
    if created and report["problems"]:
        with contextlib.suppress(OSError):
            os.rmdir(real)  # only what this call made, and only while it is empty
        report["exists"], report["kind"] = False, "missing"

    free = result["free"] if result and result["free"] is not None else _free(real)
    report["free"] = free
    if purpose == "use":
        needed = 500 * MB
    elif purpose == "move":
        copy = need or 0
        needed = copy + max(500 * MB, copy // 20)
    else:
        needed = need or 0
    report["need"] = needed
    if free is not None and needed and free < needed:
        problem("no_space", f"여유 공간이 부족합니다. 필요 {size(needed)}, 남은 공간 {size(free)}.")

    if purpose != "scan":
        if purpose != "backup" and _cloud(real, typed):
            warn("cloud", CLOUD_TEXT)
        kind_of = osdep.volume_kind(real)
        if kind_of == "remote":
            warn("network", "네트워크 폴더입니다. 연결이 끊기면 askdb가 멈추거나 자료가 깨질 수 있습니다.")
        elif kind_of == "removable":
            warn("removable", "뺄 수 있는 디스크입니다. 연결되어 있지 않으면 askdb가 시작할 때 위치를 다시 묻습니다.")
        if exists and osdep.others_can_read(real):
            warn("shared", "이 PC의 다른 사용자가 읽을 수 있는 위치일 수 있습니다. 대화와 올린 파일은 암호화되지 않습니다.")
        if result and result["no_modes"]:
            warn("no_modes", "이 디스크는 파일 권한을 지원하지 않습니다. 디스크를 가진 사람은 누구나 읽을 수 있습니다.")
    if _links(typed):
        warn("link", f"바로 가기(링크)를 거친 경로입니다. 실제 위치로 저장합니다: {osdep.display_path(real)}")
    return finish()


def _same_path(a: Path, b: Path) -> bool:
    if a.exists() and b.exists():
        with contextlib.suppress(OSError):
            return osdep.same(a, b)
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


# --- the backup folder (design §6.1) ----------------------------------------------------------

UNCHANGED = object()  # `set_backup(UNCHANGED, ...)`: the saved folder stays (and is checked again)


def set_backup(path: str | None | object, keep: int | None, current: Path | None,
               accept: set[str] = frozenset()) -> tuple[dict | None, dict | None]:
    """Save the backup object of `location.json`: `path` None is the default folder, `keep` None
    leaves the count. Returns (report, saved object); the object is None, and nothing is saved, when
    the report has a problem or a warning that `accept` does not cover. A folder that is not there
    gets its one missing level, made here and removed again when the second check refuses it."""
    old = read()[0]["backup"]
    keep = old["keep"] if keep is None else keep
    if type(keep) is not int or not 1 <= keep <= 30:
        raise ValueError("keep: 1~30 사이의 정수여야 합니다.")
    report, folder = None, None
    if path is UNCHANGED:  # only the count: the folder is not looked at (it may be a disk that is away)
        return None, update(backup={"folder": old["folder"], "keep": keep})["backup"]
    if path is not None:
        report = check(path, "backup", current)
        if not report["problems"] and not report["exists"]:
            made = Path(report["path"])
            try:
                os.mkdir(made, 0o700)
            except OSError as exc:
                report["problems"].append({"code": "no_write", "text": f"이 폴더에 쓸 수 없습니다 ({_reason(exc)})."})
            else:
                report = check(path, "backup", current)  # now with the probe
                if report["problems"]:
                    with contextlib.suppress(OSError):
                        os.rmdir(made)  # only what this call made, and only while it is empty
        if report["problems"] or any(not item["info"] and item["code"] not in accept for item in report["warnings"]):
            return report, None
        folder = report["path"]
    return report, update(backup={"folder": folder, "keep": keep})["backup"]
