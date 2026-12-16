"""Settings and projects that an earlier askdb left somewhere else, and the one-time offer to copy them.

Up to 0.8.4 a run from source kept its projects in `./projects` of whatever folder it was started in,
and before 0.7.0 so did `askdb web` of the packaged app: started inside the unzipped
`askdb-<version>-...` folder, its projects stayed there, next to the program of that version. Since
0.8.5 the default does not depend on any of that (`location.default_workspace`), so those places are
looked at here, together with an older settings folder (`osdep.legacy_config_homes`).

Nothing is ever moved or deleted. Importing copies: projects whose name is not used here yet (one
that is, is listed and left alone), settings files that are missing here or, only when the person
asks to replace them, older here than there (never a newer one; a copy of what is replaced is kept
first). Files are written 0600 in a 0700 folder, the vault included. "그대로 쓰기" remembers the
place in `migration.json` so that it is not offered again.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path

from . import account, location, osdep

STATE = "migration.json"
VERSIONED = re.compile(r"askdb[-_ ]?v?\d+(\.\d+)*.*", re.IGNORECASE)  # a folder named after a version
SIBLINGS_MAX = 50
COPY_SETTINGS = tuple(name for name, (_, kind) in account.FILES.items() if kind in ("settings", "secret"))
SKIP_IN_PROJECT = {location.LOCK, ".DS_Store", "Thumbs.db", "desktop.ini"}
_lock = threading.Lock()


class LegacyError(RuntimeError):
    """Its message is for the person."""


def _key(path: Path) -> str:
    with contextlib.suppress(OSError, RuntimeError):
        path = path.resolve()
    return os.path.normcase(str(path))


def _iso(epoch: float | None) -> str | None:
    return datetime.fromtimestamp(epoch).isoformat(timespec="seconds") if epoch else None


# --- remembered choices ---------------------------------------------------------------------------

def _state_path() -> Path:
    return account.folder() / STATE


def load_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = {}
    data = data if isinstance(data, dict) else {}
    dismissed = [item for item in data.get("dismissed", []) if isinstance(item, str)] if isinstance(
        data.get("dismissed"), list) else []
    done = [item for item in data.get("imported", []) if isinstance(item, dict)] if isinstance(
        data.get("imported"), list) else []
    return {"dismissed": dismissed[-100:], "imported": done[-100:]}


def _save_state(data: dict) -> None:
    try:
        account.write_private(_state_path(), json.dumps({"version": 1, **data}, ensure_ascii=False, indent=1).encode("utf-8"))
    except OSError as exc:
        raise account.unwritable(account.folder(), exc) from None


def dismiss(path: str) -> None:
    with _lock:
        data = load_state()
        key = _key(Path(path))
        if key not in data["dismissed"]:
            data["dismissed"].append(key)
        _save_state(data)


def _note_import(kind: str, path: Path, result: dict) -> None:
    with _lock:
        data = load_state()
        data["imported"].append({"kind": kind, "path": str(path), "at": account.now(),
                                 "copied": list(result.get("copied", []))[:200]})
        _save_state(data)


# --- where to look --------------------------------------------------------------------------------

def _siblings(base: Path) -> list[Path]:
    found = []
    with contextlib.suppress(OSError):
        with os.scandir(base) as entries:
            for entry in entries:
                if len(found) >= SIBLINGS_MAX:
                    break
                with contextlib.suppress(OSError):
                    if VERSIONED.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False):
                        found.append(Path(entry.path))
    return sorted(found)


def project_places() -> list[Path]:
    """Every folder an earlier askdb may have kept projects in by default, nearest first."""
    places = [Path.cwd() / "projects"]
    program = osdep.program_dir()
    if program is not None:
        places += [program / "projects", program.parent / "projects"]
        for base in (program.parent, program.parent.parent):
            for sibling in _siblings(base):
                places += [sibling / "projects", sibling / "askdb" / "projects"]
    seen, out = set(), []
    for place in places:
        key = _key(place)
        if key not in seen:
            seen.add(key)
            out.append(place)
    return out


def settings_places() -> list[Path]:
    """Older settings folders; none when ASKDB_CONFIG_DIR names the folder (the person chose it)."""
    if account.origin() == "env":
        return []
    here = _key(account.folder())
    return [place for place in osdep.legacy_config_homes() if _key(place) != here]


def in_program(path: Path) -> bool:
    """Inside a folder named after a version of askdb, or the program's own: it goes when that version
    is deleted, so it is copied from, never used in place."""
    program = osdep.program_dir()
    with contextlib.suppress(OSError, RuntimeError):
        real = path.resolve()
        if program is not None and real.is_relative_to(program.parent):
            return True
        return any(VERSIONED.fullmatch(part) for part in real.parts)
    return False


def _newest(folder: Path, names: list[str]) -> float | None:
    """When anything of these projects was last changed, looked at cheaply (a few levels)."""
    newest = 0.0
    for name in names:
        project = folder / name
        for candidate in (project, project / "project.yaml", project / "chats", project / "wiki", project / "uploads",
                          project / "semantic", project / "semantic" / "overrides.yml"):
            with contextlib.suppress(OSError):
                newest = max(newest, candidate.stat().st_mtime)
        with contextlib.suppress(OSError):
            with os.scandir(project / "chats") as entries:
                for count, entry in enumerate(entries):
                    if count > 2000:
                        break
                    with contextlib.suppress(OSError):
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
    return newest or None


def describe_workspace(folder: Path) -> dict:
    names = location.projects(folder) if folder.is_dir() else []
    return {"path": str(folder), "projects": names, "count": len(names), "modified": _iso(_newest(folder, names))}


def _settings_info(folder: Path) -> dict:
    files, newest = [], 0.0
    for name in COPY_SETTINGS:
        with contextlib.suppress(OSError):
            info = (folder / name).stat()
            newest = max(newest, info.st_mtime)
            files.append({"name": name, "modified": _iso(info.st_mtime), "holds": account.FILES[name][0]})
    return {"path": str(folder), "files": files, "modified": _iso(newest or None),
            "has_data": any(item["name"] in ("settings.json", "vault.json") for item in files)}


def scan(current: Path | None, pinned: bool = False) -> dict:
    """What to offer. `current` is the workspace in use (None in setup mode); `pinned` (command line or
    ASKDB_DATA_DIR) means the person chose the place: no projects are offered then."""
    dismissed = set(load_state()["dismissed"])
    projects = []
    if current is not None and not pinned:
        here = _key(current)
        for place in project_places():
            key = _key(place)
            if key == here or key in dismissed:
                continue
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                real = place.resolve()
                if real == current or real.is_relative_to(current) or current.is_relative_to(real):
                    continue
                if not real.is_dir() or location.tombstone(real) is not None or location.incoming(real) is not None:
                    continue
                found = describe_workspace(real)
                if found["count"]:
                    found["in_program"] = in_program(real)
                    names_here = {name.casefold() for name in location.projects(current)} if current.is_dir() else set()
                    found["clashes"] = [name for name in found["projects"] if name.casefold() in names_here]
                    if len(found["clashes"]) < found["count"]:  # something left to copy (all copied: no offer)
                        projects.append(found)
    settings = []
    for place in settings_places():
        if _key(place) in dismissed or not place.is_dir():
            continue
        found = _settings_info(place)
        if found["has_data"]:
            settings.append(found)
    here_settings = _settings_info(account.folder())
    return {
        "projects": projects, "settings": settings,
        "here": {"workspace": describe_workspace(current) if current is not None and current.is_dir() else None,
                 "settings": here_settings},
        "offer": bool(projects or settings),
    }


def find(kind: str, path: str, current: Path | None, pinned: bool = False) -> dict:
    """The candidate `path` names, as `scan` sees it now; LegacyError when it is not one (a request may
    only name a place askdb itself found)."""
    for item in scan(current, pinned)["projects" if kind == "projects" else "settings"]:
        if _key(Path(item["path"])) == _key(Path(path)):
            return item
    raise LegacyError("가져올 수 있는 이전 위치가 아닙니다. 화면을 새로 고치세요.")


# --- copying projects -----------------------------------------------------------------------------

def _held(folder: Path) -> bool:
    """Another askdb holds the old place's lock (only an existing lock file is looked at: nothing is
    written there)."""
    file = folder / location.LOCK
    if not file.exists():
        return False
    try:
        handle = open(file, "r+b")
    except OSError:
        return False
    try:
        try:
            osdep.lock(handle)
        except BlockingIOError:
            return True
        except OSError:
            return False
        osdep.unlock(handle)
        return False
    finally:
        handle.close()


def _ignore(_folder, names):
    return [name for name in names if name in SKIP_IN_PROJECT or name.startswith(location.PROBE_PREFIX)]


def import_projects(source: Path, current: Path, progress=None) -> dict:
    """Copy each project of `source` whose name is free in `current`. Never overwrites, never deletes
    anything in `source`. {"copied", "skipped": [{"name", "why"}]}."""
    source, current = Path(source).resolve(), Path(current).resolve()
    if _held(source):
        raise LegacyError("다른 askdb가 이 이전 위치를 쓰고 있습니다. 그 askdb를 끈 뒤 다시 하세요.")
    names = location.projects(source)
    need = 0
    for name in names:
        used = location.usage(source / name, limit=30.0)
        need += used[0] if used else 0
    free = account._free(current)
    if free is not None and free < need + 200 * location.MB:
        raise LegacyError(f"여유 공간이 부족합니다. 필요 {location.size(need)}, 남은 공간 {location.size(free)}.")
    copied, skipped = [], []
    for number, name in enumerate(names, 1):
        if progress:
            progress({"name": name, "done": number - 1, "total": len(names)})
        here = {entry.casefold() for entry in os.listdir(current)} if current.is_dir() else set()
        if name.casefold() in here:
            skipped.append({"name": name, "why": "같은 이름의 프로젝트가 이미 있어 그대로 두었습니다 (덮어쓰지 않음)."})
            continue
        temp = current / f".askdb-import-{secrets.token_hex(6)}"
        try:
            current.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copytree(source / name, temp, symlinks=True, ignore=_ignore)
            if os.path.lexists(current / name):  # made meanwhile: left alone
                raise FileExistsError(17, "exists")
            os.rename(temp, current / name)
            copied.append(name)
        except FileExistsError:
            skipped.append({"name": name, "why": "같은 이름의 프로젝트가 이미 있어 그대로 두었습니다 (덮어쓰지 않음)."})
        except (OSError, shutil.Error) as exc:
            skipped.append({"name": name, "why": f"복사하지 못했습니다 ({osdep.describe(exc, source / name) if isinstance(exc, OSError) else exc})"[:300]})
        finally:
            if temp.exists():
                osdep.rmtree(temp, ignore_errors=True)
    if progress:
        progress({"name": None, "done": len(names), "total": len(names)})
    result = {"copied": copied, "skipped": skipped, "from": str(source)}
    with contextlib.suppress(OSError):
        _note_import("projects", source, result)
    return result


# --- copying settings -----------------------------------------------------------------------------

def import_settings(source: Path, replace: bool = False) -> dict:
    """Copy the settings files of an older settings folder here. A file missing here is copied; one
    that is here is replaced only with `replace` and only when it is older than the old one (a copy of
    it is kept first in `before-import-<time>/`). {"copied", "kept": [{"name", "why"}], "safety",
    "restart"}: `restart` when `location.json` changed (it is read at start)."""
    source, target = Path(source), account.folder()
    account.ensure_writable()
    copied, kept, safety = [], [], None
    for name in COPY_SETTINGS:
        src = source / name
        if not src.is_file():
            continue
        dest = target / name
        try:
            data = src.read_bytes()
            json.loads(data.decode("utf-8"))  # a damaged file is not carried over
        except (OSError, ValueError, UnicodeDecodeError):
            kept.append({"name": name, "why": "이전 파일을 읽을 수 없어 가져오지 않았습니다."})
            continue
        if dest.exists():
            if not replace:
                kept.append({"name": name, "why": "여기에도 있어 그대로 두었습니다."})
                continue
            if dest.stat().st_mtime >= src.stat().st_mtime:
                kept.append({"name": name, "why": "여기 것이 더 최근이라 그대로 두었습니다."})
                continue
            if safety is None:
                safety = target / f"before-import-{account.stamp()}"
                safety.mkdir(mode=0o700, parents=True, exist_ok=True)
            account.write_private(safety / name, dest.read_bytes())
        account.write_private(dest, data)
        copied.append(name)
    result = {"copied": copied, "kept": kept, "safety": str(safety) if safety else None,
              "restart": "location.json" in copied, "from": str(source)}
    with contextlib.suppress(OSError):
        _note_import("settings", source, result)
    return result
