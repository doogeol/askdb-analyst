"""Backup, restore and the version move (design v07 section 8).

A backup is a zip file in `<workspace>/_backups/` or in the backup folder of `location.json`
(design docs/design-storage-location.md §6); restoring one always makes a new project.
Not in it: what a sync makes again (the warehouse, repos, sites), links, `.tmp` and `.git`.
Its content is not encrypted. Nothing here is ever sent to or taken from the browser.

A folder named by a request or saved in `location.json` is touched only after `location.check`
has passed it: `place` for the saved one, the scan route for a typed one (which keeps the resolved
folder under a token, and every later request names the token).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
import traceback
import unicodedata
import zipfile
from pathlib import Path
from typing import NamedTuple

from . import __version__, location, osdep, projname, uploads
from .config import Project

MANIFEST = "askdb-backup.json"
FORMAT = 1  # of a backup
PROJECT_FORMAT = 7  # of `local/version.json`
FOLDER = "_backups"
KEEP = {"auto": 5, "upgrade": 5}  # the newest of each project; manual ones stay until deleted
TOP_FILES = ("project.yaml", "categories.yml", "evals.yml", ".gitignore")
# `pictures/` (0.8.7): the pictures taken out of documents, their thumbnails and what was read of them. A
# backup that has it is refused by askdb 0.8.6 and older, as one with `boards/` is by 0.7.0.
# `dashboards/` (0.8.8): the dashboard tree; refused by 0.8.7 and older.
# `research/` (0.8.9): 깊이 조사 reports; refused by 0.8.8 and older.
TOP_DIRS = ("semantic", "chats", "uploads", "wiki", "dashboards", "boards", "local", "pictures", "research", "styles")  # research: 딥리서치
REPORTS = "artifacts"  # only when asked for
# What a project bundle (kind "export", design §7.1) holds. Anything not named here is not in it:
# the list is an allow-list, so `local/`, the warehouse, `repos/`, `sites/` and the config folder
# (vault, settings.json, location.json) are out because nobody walks them.
EXPORT_DIRS = ("semantic", "boards")  # always, with TOP_FILES. `boards/` (saved questions, 정정) is not
# known to the askdb 0.7.0 release: a bundle that has it is refused there, as a backup that has it is.
EXPORT_OPTIONS = ("wiki", "dashboards", "chats", "uploads", "styles")  # in by default, out when the person unticks them
EXPORT_FROM_LOCAL = ("local/version.json",)  # the one file of `local/` that travels
EXPORT_SKIP = {"chats": ("trash",)}  # a folder below a folder that stays out
EXPORT_NEVER = ("local", "warehouse", "repos", "sites")  # named in the manifest's `left_out`
MAX_MEMBERS = 200_000
MAX_MANIFEST = 1_000_000
MIN_FREE = 500_000_000  # free disk that must stay after a restore
FILE_NAME = re.compile(r"(.+)-(\d{8}-\d{6})-(manual|auto|upgrade|export)\.zip")
STAMP = "%Y%m%d-%H%M%S"
EVERY = {"off": None, "daily": dt.timedelta(days=1), "weekly": dt.timedelta(days=7)}
DEFAULT_EVERY = "weekly"
RETRY_SECONDS = 3600  # before a failed automatic backup is tried again
SCAN_MAX = 500  # backups of a scanned folder that are listed
NEED_DEFAULT = 500_000_000  # free bytes asked of the backup folder when there is no earlier backup
CHECKED_MAX = 200  # results of `검사` kept in memory
BROKEN = "백업 파일을 확인하지 못해 지웠습니다. 다시 시도하세요."

_NAMING, _RESTORING, _UPGRADING = threading.Lock(), threading.Lock(), threading.Lock()
_CARRYING = threading.Lock()  # one carry-over at a time; taken by `start_carry`, released when it ends
_peeked: dict[tuple, dict] = {}  # manifests already read, by (path, mtime, size)
_checked_at: dict[tuple, dict] = {}  # results of `검사`, by (path, mtime, size): a changed file has none
CARRY = {"running": False, "moved": 0, "kept": [], "error": None}  # the last carry-over, for the listing


class BackupError(RuntimeError):
    def __init__(self, message: str, status: int = 400, code: str = "bad_backup"):
        super().__init__(message)
        self.status, self.code = status, code


def describe(exc: BaseException) -> str:
    if isinstance(exc, BackupError):
        return str(exc)
    if isinstance(exc, OSError):
        return f"파일을 읽거나 쓰지 못했습니다: {exc.strerror or type(exc).__name__}"
    if isinstance(exc, zipfile.BadZipFile):
        return "백업 파일이 손상되었습니다."
    return f"내부 오류: {type(exc).__name__}"


def start(function, *args) -> threading.Thread:
    thread = threading.Thread(target=function, args=args, name="askdb-backup", daemon=True)
    thread.start()
    return thread


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _bad(segment: str) -> bool:
    """A path segment that is neither written to a backup nor restored from one."""
    return (segment in ("", ".", "..") or segment.casefold() in (".git", ".tmp") or segment[-1] in ". "
            or any(c in '\\:<>"|?*' or ord(c) < 32 or "\ud800" <= c <= "\udfff" for c in segment)
            or segment.split(".")[0].rstrip().casefold() in uploads.DEVICES)


# --- where the backups are (design §6.1) ---------------------------------------------------------

class Places(NamedTuple):
    main: Path  # the backup folder: the saved one, else `spool`
    spool: Path  # `<workspace>/_backups`: where a backup goes when `main` cannot be used
    custom: bool  # `main` is not `spool`
    readable: bool  # `main` passed `location.check(..., "scan")` just now (the default one always does)


def place(workspace: Path) -> Places:
    """Every use of a backup folder starts here. The saved folder is looked at only when
    `location.check` has passed it; one that is gone (a disk that is not there) is not readable."""
    spool = Path(workspace) / FOLDER
    folder = location.read()[0]["backup"]["folder"]
    if not folder:
        return Places(spool, spool, False, True)
    report = location.check(folder, "scan", None)
    main = Path(report["path"]) if os.path.isabs(report["path"]) else Path(folder)
    try:
        here = spool.resolve()
    except (OSError, RuntimeError):
        here = spool
    if os.path.normcase(str(main)) == os.path.normcase(str(here)):
        return Places(spool, spool, False, True)
    return Places(main, spool, True, not report["problems"])


def read_dirs(places: Places) -> list[Path]:
    """The folders whose backups exist for the listing, retention and `due`: the union of both places."""
    return [places.main, places.spool] if places.custom and places.readable else [places.spool]


def keep_of(kind: str) -> int | None:
    """How many of a kind stay: `auto` by the setting, `upgrade` 5, the others until deleted."""
    if kind == "auto":
        return location.read()[0]["backup"]["keep"]
    return KEEP.get(kind)


def _union(places: Places) -> list[tuple[str, str, str, str, str, Path]]:
    """(stamp, project, kind, file, where, folder), newest first, of both places. A name found in
    both is listed once, from `main`."""
    seen, found = set(), []
    for folder in read_dirs(places):
        where = "local" if places.custom and folder == places.spool else "folder"
        for stamp, project, kind, file in _files(folder):
            if file not in seen:
                seen.add(file)
                found.append((stamp, project, kind, file, where, folder))
    return sorted(found, key=lambda item: item[:4], reverse=True)


def _last_bytes(places: Places, name: str) -> int:
    for _, project, _, file, _, folder in _union(places):
        if project == name:
            with contextlib.suppress(OSError):
                return (folder / file).stat().st_size
    return 0


def _open(folder: str, purpose: str, workspace: Path, need: int) -> tuple[Path | None, list[dict]]:
    """`folder` as `location.check(folder, purpose)` allows it now: (the resolved folder, []) or
    (None, the problems). A missing last level is made, and removed again when the second check
    refuses it."""
    report = location.check(folder, purpose, workspace, False, need)
    made = None
    if not report["problems"] and not report["exists"]:
        try:
            os.mkdir(report["path"], 0o700)
        except OSError as exc:
            return None, [{"code": "no_write", "text": f"이 폴더에 쓸 수 없습니다 ({exc.strerror or type(exc).__name__})."}]
        made = Path(report["path"])
        report = location.check(folder, purpose, workspace, False, need)
    if report["problems"]:
        if made is not None:
            with contextlib.suppress(OSError):
                os.rmdir(made)
        return None, report["problems"]
    return Path(report["path"]), []


def _writable(places: Places, workspace: Path, need: int) -> Path | None:
    """The backup folder when a backup can be written there now (the 4 KiB write test and the free
    space are in the check), else None."""
    return _open(str(places.main), "backup", workspace, need)[0]


def _destination(places: Places, workspace: Path, name: str) -> Path:
    if places.custom:
        found = _writable(places, workspace, 2 * _last_bytes(places, name) or NEED_DEFAULT)
        if found is not None:
            return found
    places.spool.mkdir(parents=True, exist_ok=True)
    return places.spool


# --- making -------------------------------------------------------------------------------------

def _template(name: str) -> bool:
    from .writing_styles import IDENT
    return name.endswith(".json") and bool(IDENT.fullmatch(name[:-5]))


def _members(project: Project, with_reports: bool, export: set[str] | None = None, *,
             snapshot=False) -> list[tuple[str, Path | bytes, int]]:
    """(path inside the project, file, bytes) of everything a backup holds. `export` is None for a
    backup, and for a bundle the set of options that are on (a subset of `EXPORT_OPTIONS`)."""
    found: list[tuple[str, Path | bytes, int]] = []

    def add(path: Path) -> None:
        try:
            info = os.lstat(path)
        except OSError:  # gone meanwhile
            return
        if osdep.is_link(path) or not stat.S_ISREG(info.st_mode):
            return
        parts = path.relative_to(project.root).parts
        if any(map(_bad, parts)):  # it could not be restored
            print(f"백업에서 뺐습니다(복원할 수 없는 이름): {'/'.join(parts)!r}")
            return
        if snapshot and parts == ("local", "calendar.json"):
            # Freeze only the bounded JSON. Images remain on disk and stream as ordinary members.
            from . import planner

            if info.st_size <= planner.MAX_BYTES:
                with path.open("rb") as source:
                    raw = source.read(planner.MAX_BYTES + 1)
                found.append(("/".join(parts), raw, len(raw)))
                return
        found.append(("/".join(parts), path, info.st_size))

    reports = (REPORTS,) if with_reports else ()
    if export is None:
        files, tops, skip = TOP_FILES, (*TOP_DIRS, *reports), {}
    else:
        files = (*TOP_FILES, *EXPORT_FROM_LOCAL)
        tops = (*EXPORT_DIRS, *(top for top in EXPORT_OPTIONS if top in export), *reports)
        skip = EXPORT_SKIP
    for name in files:
        add(project.root / name)
    for top in tops:
        folder = project.root / top
        if not folder.is_dir() or osdep.is_link(folder):
            continue
        freeze_calendar = snapshot and top == "local"
        if freeze_calendar:
            # Before os.walk snapshots the subdirectories: the first image creates its folder.
            add(folder / "calendar.json")
        for here, dirs, names in os.walk(folder, followlinks=False):
            if freeze_calendar and Path(here) == folder:
                names = [name for name in names if name != "calendar.json"]
            left = skip.get(top, ()) if Path(here) == folder else ()
            dirs[:] = sorted(d for d in dirs if d.casefold() not in (".git", ".tmp") and d not in left
                             and not osdep.is_link(Path(here) / d))
            if top == "styles":
                dirs.clear()
                names = [name for name in names if _template(name)]
            for name in sorted(names):
                if not name.lower().endswith(".tmp") and name.casefold() != ".git":
                    add(Path(here) / name)
    return found


def _left_out(export: set[str], with_reports: bool) -> list[str]:
    """What a bundle does not hold, for its manifest: the fixed list, then every option that is off."""
    return [*EXPORT_NEVER, *(top for top in EXPORT_OPTIONS if top not in export),
            *(() if with_reports else (REPORTS,)),
            *(f"{top}/{sub}" for top, subs in EXPORT_SKIP.items() if top in export for sub in subs)]


def _next_stamp(folders: list[Path], name: str, kind: str, now: dt.datetime) -> str:
    """Later than every backup of its sort, also within one second: the names give the order that
    retention goes by."""
    newest = max((stamp for folder in folders for stamp, of, k, _ in _files(folder) if of == name and k == kind),
                 default=None)
    if newest is not None and now.strftime(STAMP) <= newest:
        with contextlib.suppress(ValueError):
            now = dt.datetime.strptime(newest, STAMP) + dt.timedelta(seconds=1)
    return now.strftime(STAMP)


def verify(path: Path) -> BackupError | None:
    """None when the zip reads through (`testzip`) and holds as many members as its manifest says,
    else the error to raise. Run on every backup that was just written."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            manifests = [info for info in infos if info.orig_filename == MANIFEST]
            if len(manifests) != 1:
                return BackupError(BROKEN)
            manifest = _manifest(archive, manifests[0])
            if archive.testzip() is not None or manifest.get("files") != len(infos) - 1:
                return BackupError(BROKEN)
    except Exception:  # damaged zips raise several kinds
        return BackupError(BROKEN)
    return None


def _write(folder: Path, places: Places, name: str, kind: str, now: dt.datetime, members: list,
           manifest: dict) -> Path:
    """The zip in `folder`: written as a temp file, read back, and only then given its name."""
    temp = folder / f".{secrets.token_hex(8)}.tmp"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(temp, flags, 0o600), "wb") as handle:
            with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED, allowZip64=True,
                                 strict_timestamps=False) as archive:
                archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
                for rel, path, _ in members:
                    if isinstance(path, bytes):
                        archive.writestr(f"{name}/{rel}", path)
                        continue
                    with contextlib.suppress(FileNotFoundError):  # removed meanwhile
                        archive.write(path, f"{name}/{rel}")
        bad = verify(temp)
        if bad is not None:
            raise bad  # the `finally` deletes the file
        with _NAMING:
            target = folder / f"{name}-{_next_stamp([folder, *read_dirs(places)], name, kind, now)}-{kind}.zip"
            osdep.replace(temp, target)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()
    return target


def create(project: Project, kind: str, with_reports: bool = False, options: set[str] | None = None,
           target: Path | None = None) -> Path:
    """One zip in the backup folder (or, when that cannot be used, in `_backups/`), complete or not
    there at all. A bundle (`kind` "export", design §7.1) takes `options` (the ones of `EXPORT_OPTIONS`
    that are on, default all) and may take a `target` folder: that folder is checked again here
    (`location.check`, purpose "export") and, unlike a backup's, never replaced by `_backups/`."""
    from . import planner

    with planner.keep_images(project) if kind != "export" else contextlib.nullcontext():
        return _create(project, kind, with_reports, options, target)


def _create(project, kind, with_reports, options, target):
    workspace = project.root.parent
    places = place(workspace)
    name = _nfc(project.root.name)
    export = None
    if kind == "export":
        export = set(EXPORT_OPTIONS) if options is None else set(options)
        if not export <= set(EXPORT_OPTIONS):
            raise ValueError(f"알 수 없는 내보내기 항목입니다: {sorted(export - set(EXPORT_OPTIONS))}")
    members = _members(project, with_reports, export, snapshot=export is None)
    if len(members) >= MAX_MEMBERS:
        raise BackupError(f"파일이 {MAX_MEMBERS:,}개를 넘어 백업할 수 없습니다.")
    try:
        listed = [{"name": s["name"], "type": s.get("type"),  # a folder's path only in a bundle: the import shows it
                   **({"path": s["path"]} if export is not None and s.get("type") == "folder"
                      and isinstance(s.get("path"), str) else {})} for s in project.load()["sources"]]
    except (Exception, SystemExit):  # a damaged project.yaml is backed up as it is
        listed = []
    now = dt.datetime.now().replace(microsecond=0)
    title = projname.title_of(project.root)
    manifest = {"format": FORMAT, "askdb": __version__, "project": name, **({"title": title} if title != name else {}),
                "created_at": now.isoformat(),
                "kind": kind, "files": len(members), "bytes": sum(size for *_, size in members),
                "sources": listed}
    if export is not None:
        manifest.update(os=osdep.family(), left_out=_left_out(export, with_reports))
    if target is not None and export is not None:
        folder, problems = _open(str(target), "export", workspace, manifest["bytes"])
        if folder is None:
            raise BackupError(problems[0]["text"], 400, "bad_target")
    else:
        folder = _destination(places, workspace, name)
    try:
        written = _write(folder, places, name, kind, now, members, manifest)
    except OSError:
        if folder == places.spool or target is not None:
            raise
        places.spool.mkdir(parents=True, exist_ok=True)  # the folder failed mid-write: once, locally
        written = _write(places.spool, places, name, kind, now, members, manifest)
    if places.custom and written.parent == places.spool:
        _mark_spooled(places.spool, written.name, True)
    _prune(places, name, kind)
    return written


# --- listing, retention, deleting ---------------------------------------------------------------

def _files(folder: Path) -> list[tuple[str, str, str, str]]:
    """(stamp, project, kind, file name) of every backup, newest first."""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = []
    for file in names:
        match = FILE_NAME.fullmatch(_nfc(file))
        if match and not osdep.is_link(folder / file) and (folder / file).is_file():
            found.append((match[2], match[1], match[3], file))
    return sorted(found, reverse=True)


def _prune(places: Places, project: str, kind: str) -> None:
    """Retention counts the backups of both places once."""
    keep = keep_of(kind)
    if keep is None:
        return
    old = [item for item in _union(places) if item[1] == project and item[2] == kind]
    for *_, file, _, folder in old[keep:]:
        with contextlib.suppress(OSError):  # held open: it goes with the next one
            (folder / file).unlink()


def _manifest(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> dict:
    with archive.open(info) as member:
        data = member.read(MAX_MANIFEST + 1)
    if len(data) > MAX_MANIFEST:
        raise BackupError("백업 정보가 너무 큽니다.")
    try:
        data = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise BackupError("백업 정보를 읽을 수 없습니다.") from None
    if not isinstance(data, dict):
        raise BackupError("백업 정보를 읽을 수 없습니다.")
    return data


def _peek(path: Path) -> dict:
    """The manifest for the list; {} when it cannot be read."""
    try:
        info = path.stat()
        key = (str(path), info.st_mtime_ns, info.st_size)
        if key not in _peeked:
            with zipfile.ZipFile(path) as archive:
                _peeked[key] = _manifest(archive, archive.getinfo(MANIFEST))
        return _peeked[key]
    except Exception:  # damaged zips raise several kinds
        return {}


def _entry(stamp: str, project: str, kind: str, file: str, where: str, folder: Path) -> dict | None:
    path = folder / file
    manifest = _peek(path)
    created, version = manifest.get("created_at"), manifest.get("askdb")
    try:
        size = path.stat().st_size
        if not isinstance(created, str):
            created = dt.datetime.strptime(stamp, STAMP).isoformat()
    except (OSError, ValueError):
        return None
    title = manifest.get("title")
    try:
        title = projname.normalize(title) if isinstance(title, str) else project
    except projname.BadName:
        title = project
    return {"file": file, "project": project, "name": title, "kind": kind, "created_at": created, "bytes": size,
            "askdb": version if isinstance(version, str) else None, "where": where, "checked": result_of(path)}


def entries(workspace: Path) -> list[tuple[dict, Path]]:
    """Every backup of both places with its file, newest first."""
    found = []
    for stamp, project, kind, file, where, folder in _union(place(workspace)):
        item = _entry(stamp, project, kind, file, where, folder)
        if item is not None:
            found.append((item, folder / file))
    return found


def list_backups(workspace: Path) -> list[dict]:
    return [item for item, _ in entries(workspace)]


def scan(folder: Path) -> list[tuple[dict, Path]]:
    """The backups of a folder that `location.check(..., "scan")` passed: not recursive, only names
    that `FILE_NAME` matches, at most `SCAN_MAX`, manifests read with the caps of `_manifest`."""
    found = []
    for stamp, project, kind, file in _files(Path(folder))[:SCAN_MAX]:
        item = _entry(stamp, project, kind, file, "folder", Path(folder))
        if item is not None:
            found.append((item, Path(folder) / file))
    return found


def find(workspace: Path, file: str, folder: Path | None = None) -> Path:
    """`file` is only ever looked up in the listing, never joined as it came: in the listing of
    `folder` (a scanned place) or of the places of the workspace."""
    for directory in [folder] if folder is not None else read_dirs(place(workspace)):
        for *_, listed in _files(directory):
            if listed == file:
                return directory / listed
    raise BackupError("없는 백업 파일입니다.", 404, "not_found")


def delete(workspace: Path, file: str, folder: Path | None = None) -> None:
    path = find(workspace, file, folder)
    if FILE_NAME.fullmatch(_nfc(path.name))[3] not in ("manual", "export"):
        raise BackupError("직접 만든 백업만 삭제할 수 있습니다.", 409, "not_manual")
    path.unlink()


# --- the integrity check (design §6.3) ------------------------------------------------------------

def _key(path: Path) -> tuple | None:
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (str(path), info.st_mtime_ns, info.st_size)


def result_of(path: Path) -> dict | None:
    return _checked_at.get(_key(path))


def inspect(path: Path, workspace: Path) -> dict:
    """The structural rules of a restore (links, passwords, paths, manifest) and `testzip`: nothing
    is written. It cannot know who changed the content."""
    error = None
    try:
        with zipfile.ZipFile(path) as archive:
            _checked(archive, workspace, space=False)
            if archive.testzip() is not None:
                error = "백업 파일이 손상되었습니다."
    except Exception as exc:  # damaged zips raise several kinds
        error = describe(exc)
    return {"ok": error is None, "at": dt.datetime.now().replace(microsecond=0).isoformat(), "error": error}


def check_file(workspace: Path, file: str, folder: Path | None = None) -> None:
    """`검사` of one listed file; the result is kept in memory under the file's (path, mtime, size)."""
    path = find(workspace, file, folder)
    key = _key(path)
    result = inspect(path, workspace)
    if key is not None:
        if len(_checked_at) >= CHECKED_MAX:
            _checked_at.pop(next(iter(_checked_at)), None)
        _checked_at[key] = result


# --- restoring ----------------------------------------------------------------------------------

def check_name(workspace: Path, name: str) -> None:
    """`name` may become a project of the workspace."""
    from .web import PROJECT_ID, RESERVED  # web imports this module

    if not (isinstance(name, str) and PROJECT_ID.fullmatch(name)):  # the folder: projname.make_id makes one
        raise BackupError("프로젝트 폴더 이름이 올바르지 않습니다.", 400, "bad_name")
    if name.lower() in RESERVED or name.lower() == FOLDER:
        raise BackupError("쓸 수 없는 이름입니다.", 400, "bad_name")
    if os.path.lexists(Path(workspace) / name):
        raise BackupError("같은 이름이 이미 있습니다.", 409, "exists")


def _checked(archive: zipfile.ZipFile, workspace: Path, space: bool = True) -> list[tuple[zipfile.ZipInfo, list[str]]]:
    """(member, path inside the new project) of a backup that may be restored. Nothing is written
    before every member has passed. `space` False leaves out the free-disk rule (the integrity check)."""
    from .web import PROJECT_ID

    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise BackupError(f"백업의 항목이 {MAX_MEMBERS:,}개를 넘습니다.")
    for info in infos:
        if info.flag_bits & 1:
            raise BackupError("암호가 걸린 항목이 있습니다.")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise BackupError("링크가 들어 있습니다.")
        # zipfile cannot bound the memory used while expanding bzip2 or lzma.
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise BackupError("지원하지 않는 압축 방식입니다.")
    manifests = [info for info in infos if info.orig_filename == MANIFEST]
    if len(manifests) != 1:
        raise BackupError("askdb 백업 파일이 아닙니다.")
    manifest = _manifest(archive, manifests[0])
    if type(manifest.get("format")) is not int or manifest["format"] != FORMAT:
        raise BackupError("이 버전이 읽을 수 없는 백업 형식입니다.")
    project = manifest.get("project")
    if not (isinstance(project, str) and PROJECT_ID.fullmatch(project)):
        raise BackupError("백업의 프로젝트 이름이 올바르지 않습니다.")
    if space and sum(info.file_size for info in infos) > shutil.disk_usage(workspace).free - MIN_FREE:
        raise BackupError("디스크 여유 공간이 부족합니다.")
    members, seen = [], set()
    for info in infos:
        if info is manifests[0]:
            continue
        # `orig_filename` is the name as stored: `filename` is cut at NUL and has `/` for `\` on Windows.
        raw = info.orig_filename
        parts = raw.split("/")
        if raw != info.filename or any(map(_bad, parts)) or len(parts) < 2 or parts[0] != project or raw in seen:
            raise BackupError(f"허용되지 않는 경로가 있습니다: {raw[:200]!r}")
        seen.add(raw)
        rel = parts[1:]
        allowed = rel[0] in TOP_FILES if len(rel) == 1 else rel[0] in (*TOP_DIRS, REPORTS)
        if not allowed or (rel[0] == "styles" and (len(rel) != 2 or not _template(rel[1]))):
            raise BackupError(f"허용되지 않는 항목이 있습니다: {raw[:200]!r}")
        members.append((info, rel))
    if not any(rel == ["project.yaml"] for _, rel in members):
        raise BackupError("project.yaml 이 없는 백업입니다.")
    return members


def _extract(archive: zipfile.ZipFile, members: list, folder: Path) -> None:
    inside = folder.resolve()
    for info, rel in members:
        target = folder.joinpath(*rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.resolve().is_relative_to(inside):
            raise BackupError("복원 폴더 밖을 가리키는 항목이 있습니다.")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        mode = 0o600 if rel[0] in ("chats", "uploads", "boards", "local", "styles") else 0o666
        written = 0
        with archive.open(info) as member, os.fdopen(os.open(target, flags, mode), "wb") as out:
            while chunk := member.read(1 << 20):
                written += len(chunk)
                if written > info.file_size:
                    break
                out.write(chunk)
        if written != info.file_size:
            raise BackupError("백업 파일이 손상되었습니다(크기가 다릅니다).")


def folder_sources(manifest: dict) -> int:
    """How many folder sources a manifest lists: after a restore they point at the folders of the PC
    the backup came from."""
    listed = manifest.get("sources")
    return sum(isinstance(s, dict) and s.get("type") == "folder" for s in listed) if isinstance(listed, list) else 0


def restore(workspace: Path, file: str, name: str, folder: Path | None = None, title: str | None = None) -> int:
    """A new project `name` (its folder) from the backup `file` (of `folder`, a scanned place, or of the
    places of the workspace), or nothing at all; `title` is its display name (default: `name`). Returns
    the number of folder sources the backup lists."""
    workspace = Path(workspace)
    path = find(workspace, file, folder)
    check_name(workspace, name)
    try:
        archive = zipfile.ZipFile(path)
    except Exception:  # a damaged central directory raises several kinds
        raise BackupError("백업 파일을 읽을 수 없습니다.") from None
    with archive:
        members = _checked(archive, workspace)
        temp = workspace / f".restore-{secrets.token_hex(8)}"
        temp.mkdir()
        try:
            _extract(archive, members, temp)
            _retitle(temp / "project.yaml", title or name, name)
            with _RESTORING:  # a rename would replace an empty folder of that name
                check_name(workspace, name)
                osdep.replace(temp, workspace / name)
        except BaseException:
            osdep.rmtree(temp, ignore_errors=True)
            raise
        return folder_sources(_manifest(archive, archive.getinfo(MANIFEST)))


def _retitle(path: Path, title: str, name: str) -> None:
    """The restored `project.yaml` names the project as the person asked (the backup's own title goes)."""
    import yaml

    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return  # a damaged file is restored as it is, and the project shows its folder name
    if not isinstance(config, dict):
        return
    changed = projname.write_title(config, title, name)
    if changed != config:
        path.write_text(yaml.safe_dump(changed, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")


# --- the version move ---------------------------------------------------------------------------

def _read_json(path: Path) -> dict | None:
    """None when there is no file; {} when it cannot be used."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_local(project: Project, name: str, data: dict) -> None:
    project.local.mkdir(exist_ok=True)
    ignore = project.local / ".gitignore"
    if not os.path.lexists(ignore):
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    temp = project.local / f".{secrets.token_hex(8)}.tmp"
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        osdep.replace(temp, project.local / name)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def _upgrade(project: Project, record: dict) -> None:
    with _UPGRADING:  # one at a time: the first pass of the scheduler opens every project
        try:
            create(project, "upgrade")
            _write_local(project, "version.json", record)  # only now: else it is tried again
        except (Exception, SystemExit):
            traceback.print_exc()


def on_open(project: Project) -> dict:
    """Called once per server run, when a project is first opened, and on the event loop: the
    backup is made in a thread. `{"newer_format": {"folder": ...}}` raises the banner."""
    recorded = _read_json(project.local / "version.json")
    found = (recorded or {}).get("format")
    newer = type(found) is int and found > PROJECT_FORMAT
    # A newer format stays recorded, so that the banner is there at every start.
    record = {"askdb": __version__, "format": found if newer else PROJECT_FORMAT}
    if recorded is None:
        if project.chats.is_dir():
            start(_upgrade, project, record)
        else:
            _write_local(project, "version.json", record)
    elif recorded.get("askdb") != __version__:
        start(_upgrade, project, record)
    return {"newer_format": {"folder": str(project.backups)}} if newer else {}


# --- carrying the local backups over (design §6.2) ----------------------------------------------

def _sha256(path: Path) -> str:
    """The SHA-256 of a regular file, opened without following a link."""
    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(22, "일반 파일이 아닙니다")
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _copy(source: Path, temp: Path) -> str:
    """`source` to the new file `temp` (never an existing one); the SHA-256 of the bytes that were written."""
    digest = hashlib.sha256()
    read = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    write = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(source, read), "rb") as src, os.fdopen(os.open(temp, write, 0o600), "wb") as out:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise OSError(22, "일반 파일이 아닙니다")
        while chunk := src.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def _carry_one(source: Path, main: Path) -> str:
    """One local backup into `main`: "moved", "same" (main already held these bytes) or "conflict"
    (another file of that name is there: the local one stays). The local file is deleted only after
    the copy in `main` has been read back and found equal by SHA-256, and for "same" only after
    both files were hashed and found equal. Anything that fails leaves the local file where it is."""
    target = main / source.name
    if os.path.lexists(target):
        if osdep.is_link(target) or not target.is_file():
            return "conflict"
        if _sha256(target) != _sha256(source):
            return "conflict"
        source.unlink()
        return "same"
    temp = main / f".{secrets.token_hex(8)}.tmp"
    try:
        digest = _copy(source, temp)
        if _sha256(temp) != digest:  # 1. the temp copy against the bytes that were read
            raise OSError(5, "복사한 파일이 원본과 다릅니다")
        with _NAMING:
            if os.path.lexists(target):  # someone was faster: nothing is replaced
                return "conflict"
            osdep.replace(temp, target)
        if _sha256(target) != digest:  # 2. the file in its place, once more
            with contextlib.suppress(OSError):
                target.unlink()  # made by this call a moment ago
            raise OSError(5, "옮긴 파일이 원본과 다릅니다")
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()  # a temp file this call made; gone already after the replace
    source.unlink()  # 3. only now
    return "moved"


SPOOLED = ".askdb-spooled.json"  # beside `_backups/`: the backups made there because the folder was away


def _spooled(spool: Path) -> set[str]:
    try:
        names = json.loads((spool.parent / SPOOLED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()


def _mark_spooled(spool: Path, file: str, waiting: bool) -> None:
    """Only a backup made locally *because* the folder could not be used is carried over later;
    backups that were already in `_backups/` when the folder was changed stay there (design §6.1)."""
    with _NAMING:
        names = _spooled(spool)
        (names.add if waiting else names.discard)(file)
        temp = spool.parent / f".{secrets.token_hex(8)}.tmp"
        try:
            with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8",
                           newline="\n") as out:
                json.dump(sorted(names), out, ensure_ascii=False)
            osdep.replace(temp, spool.parent / SPOOLED)
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()


def _waiting(places: Places) -> list:
    if not places.custom:
        return []
    names = _spooled(places.spool)
    return [entry for entry in _files(places.spool) if entry[-1] in names]


def spool_count(workspace: Path) -> int:
    """Backups waiting in `_backups/` to be carried to the backup folder."""
    return len(_waiting(place(workspace)))


def _carry(workspace: Path) -> None:
    places = place(workspace)
    files = _waiting(places)
    if not files:
        return
    total = 0
    for *_, file in files:
        with contextlib.suppress(OSError):
            total += (places.spool / file).stat().st_size
    main = _writable(places, workspace, total)
    if main is None:
        CARRY["error"] = "백업 폴더에 연결할 수 없습니다."
        return
    for *_, file in reversed(files):  # oldest first
        try:
            result = _carry_one(places.spool / file, main)
        except OSError as exc:
            CARRY["error"] = CARRY["error"] or describe(exc)
            continue
        if result == "conflict":
            CARRY["kept"].append(file)
        else:
            CARRY["moved"] += 1
            with contextlib.suppress(OSError):
                _mark_spooled(places.spool, file, False)


def _carry_thread(workspace: Path) -> None:
    try:
        _carry(workspace)
    except BaseException as exc:
        traceback.print_exc()
        CARRY["error"] = describe(exc)
    finally:
        CARRY["running"] = False
        _CARRYING.release()


def start_carry(workspace: Path) -> bool:
    """The carry-over in a thread; False when one runs."""
    if not _CARRYING.acquire(blocking=False):
        return False
    CARRY.update(running=True, moved=0, kept=[], error=None)
    try:
        start(_carry_thread, Path(workspace))
    except BaseException:
        CARRY["running"] = False
        _CARRYING.release()
        raise
    return True


# --- on request and automatically ---------------------------------------------------------------

def every(project: Project) -> str:
    value = (_read_json(project.local / "backup.json") or {}).get("every")
    return value if isinstance(value, str) and value in EVERY else DEFAULT_EVERY


def set_every(project: Project, value: str) -> None:
    _write_local(project, "backup.json", {"every": value})


def due(project: Project) -> bool:
    period = EVERY[every(project)]
    if period is None:
        return False
    name = _nfc(project.root.name)
    for stamp, of, kind, *_ in _union(place(project.root.parent)):  # both places: a missing disk is no reason
        if of == name and kind == "auto":
            with contextlib.suppress(ValueError):
                return dt.datetime.now() - dt.datetime.strptime(stamp, STAMP) >= period
    return True


def _run(hub, project: Project, kind: str, with_reports: bool, options=None, target=None) -> None:
    try:
        if kind == "export":
            path = create(project, kind, with_reports, options, target)
        else:
            path = create(project, kind, with_reports)
        places = place(project.root.parent)
        spooled = places.custom and path.parent == places.spool
        size = None
        with contextlib.suppress(OSError):
            size = path.stat().st_size
    except BaseException as exc:
        traceback.print_exc()
        retry = time.monotonic() + RETRY_SECONDS if kind == "auto" else hub.backup.get("retry_at", 0)
        hub.backup.update(running=False, error=describe(exc), retry_at=retry)
    else:
        hub.backup.update(running=False, file=path.name, spooled=spooled,
                          export={"file": path.name, "folder": str(path.parent), "bytes": size} if kind == "export" else None)
    finally:  # the project is quiet again: a sync that waited for the backup may start at once
        with contextlib.suppress(Exception):
            from . import sync_queue

            sync_queue.wake_all()


def begin(hub, project: Project, kind: str, with_reports: bool = False, options=None, target=None) -> None:
    """A backup in a thread; the caller has checked that none runs and no sync does."""
    hub.backup.update(running=True, file=None, error=None, kind=kind, export=None)
    start(_run, hub, project, kind, with_reports, options, target)


async def auto_pass(ctx, project, hub) -> None:
    """Called by the automatic-sync scheduler for a project that is idle (no sync, no edit, no
    question for 5 min): makes the `auto` backup when one is due. Does not wait for it."""
    def free() -> bool:
        return not (hub.sync["running"] or hub.backup.get("running"))

    if not free() or time.monotonic() < hub.backup.get("retry_at", 0):
        return
    workspace = project.root.parent
    if not CARRY["running"] and await ctx.blocking(spool_count, workspace):
        start_carry(workspace)  # local backups go to the folder once it is there again
    # Checked again: no await between here and the start.
    if await ctx.blocking(due, project) and free():
        begin(hub, project, "auto")
