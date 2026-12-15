"""Moving the workspace to another folder: plan, copy, verify, switch, recover, delete the old copy.
Design: docs/design-storage-location.md §3, §4.

The old folder is never changed until the new one is complete and verified; then it is tombstoned
(so that at no time can two copies be opened), `location.json` is switched, and the new folder's
incoming marker is removed. Nothing here asks which system it runs on: `osdep` does.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import shutil
import stat
import threading
import unicodedata
import uuid
from pathlib import Path

from . import backup, location, model, osdep
from .config import Project

MANIFEST = ".askdb-incoming.jsonl"  # in the target while copying; then <config>/moves/<id>.jsonl
PART = ".askdb-part"
TOMBSTONE_NOTE = "이 폴더는 옮겨졌습니다.txt"
CHUNK = 1 << 20
FLUSH_EVERY = 200
LEFT_LIMIT = 20
LEAVE_ALONE = ("warehouse.duckdb.building", "warehouse.duckdb.building.wal", "warehouse.duckdb.lock", ".askdb.lock")
ROOT_ONLY = (location.INCOMING, location.TOMBSTONE, MANIFEST, TOMBSTONE_NOTE, *location.JUNK)
DERIVED_DIRS = ("repos", "sites", "mailstore")  # mailstore: what was read of Outlook data files (mailbox.py)
WAREHOUSE = "warehouse.duckdb"
CHANGED = "옮기는 동안 바뀐 파일이 있습니다: {}"
UNVERIFIED = "대조하지 못했습니다: {}"
OUTSIDE = "옮길 폴더 밖을 가리키는 항목이 있습니다: {}"


class MoveError(RuntimeError):
    """Something refused or broke the move; `message` is Korean and for the user."""

    def __init__(self, message: str, code: str = "move"):
        super().__init__(message)
        self.message, self.code = message, code


class Cancelled(MoveError):
    pass


@dataclasses.dataclass
class Entry:
    rel: str  # "/"-joined, the names as they are on disk (not normalised)
    size: int
    mtime_ns: int
    mode: int
    derived: bool = False


@dataclasses.dataclass
class Plan:
    workspace: Path
    files: list[Entry]
    dirs: list[str]
    bytes: int
    longest: int
    largest: int
    skipped: list[dict]
    warehouses: list[str]
    skip_derived: bool = False
    projects: list[str] = dataclasses.field(default_factory=list)
    collisions: list[str] = dataclasses.field(default_factory=list)  # names equal after NFC + casefold
    odd: list[str] = dataclasses.field(default_factory=list)  # names a Windows disk cannot hold (recorded only)

    def summary(self) -> dict:
        return {"files": len(self.files), "bytes": self.bytes, "projects": len(self.projects),
                "skipped": len(self.skipped), "links": sum(1 for item in self.skipped if item["why"] == "link")}


def new_state() -> dict:
    return {"phase": "idle", "files": 0, "files_done": 0, "bytes": 0, "bytes_done": 0, "current": None,
            "error": None, "report": {"copied": 0, "skipped": [], "warehouses": []}, "fast": False,
            "id": None, "from": None, "to": None, "cleanup": None}


def _step(name: str) -> None:
    """The crash seam: tests replace it with something that raises."""


# --- names ------------------------------------------------------------------------------------

def _escapes(name: str) -> bool:
    return name in ("", ".", "..") or "/" in name or "\\" in name or "\0" in name


def _parts(rel) -> list[str] | None:
    """The names of a path read from a file, or None when any could lead out of a folder."""
    if not isinstance(rel, str) or not rel:
        return None
    parts = rel.split("/")
    return None if any(map(_escapes, parts)) else parts


def _under(root: Path, parts: list[str], seen: set) -> Path | None:
    """`root/parts`, only when every folder on the way is a real folder (not a link)."""
    here = root
    for part in parts[:-1]:
        here = here / part
        if here in seen:
            continue
        try:
            info = os.lstat(here)
        except OSError:
            return None
        if not stat.S_ISDIR(info.st_mode) or osdep.is_link(here):
            return None
        seen.add(here)
    return root.joinpath(*parts)


def _leftover(name: str, root: bool) -> bool:
    return (name.lower().endswith(".tmp") or name in LEAVE_ALONE or name.startswith((".restore-", location.PROBE_PREFIX))
            or name.endswith(PART) or root and name in ROOT_ONLY)


def _collisions(names: list[str]) -> list[str]:
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(unicodedata.normalize("NFC", name).casefold(), []).append(name)
    return [name for group in groups.values() if len(group) > 1 for name in group]


def _project_dirs(workspace: Path) -> list[str]:
    """On-disk names of the project folders of a workspace (location.projects gives NFC names)."""
    found = set(location.projects(workspace))
    names = []
    with contextlib.suppress(OSError):
        with os.scandir(workspace) as entries:
            names = [entry.name for entry in entries if unicodedata.normalize("NFC", entry.name) in found]
    return sorted(names)


# --- plan -------------------------------------------------------------------------------------

def plan(workspace: Path, skip_derived: bool = False) -> Plan:
    """Walk the workspace: nothing is followed, nothing is written."""
    workspace = Path(workspace)
    projects = _project_dirs(workspace)
    files: list[Entry] = []
    dirs: list[str] = []
    skipped: list[dict] = []
    collisions: list[str] = []
    odd: list[str] = []
    seen_count = 0
    stack: list[tuple[Path, list[str], bool]] = [(workspace, [], False)]
    while stack:
        folder, parts, derived = stack.pop()
        try:
            with os.scandir(folder) as scan:
                names = sorted(entry.name for entry in scan)
        except OSError as exc:
            raise MoveError(f"폴더를 읽지 못했습니다 ({exc.strerror}): {'/'.join(parts) or '.'}") from None
        collisions += ["/".join([*parts, name]) for name in _collisions(names)]
        for name in names:
            seen_count += 1
            if seen_count > location.WALK_LIMIT:
                raise MoveError("항목이 너무 많아 옮길 수 없습니다.")
            rel = "/".join([*parts, name])
            if _escapes(name):
                raise MoveError(f"옮길 수 없는 이름이 있습니다: {rel!r}", "bad_name")
            path = folder / name
            try:
                info = os.lstat(path)
            except OSError:
                skipped.append({"rel": rel, "why": "special"})
                continue
            if stat.S_ISLNK(info.st_mode) or osdep.is_link(path):
                skipped.append({"rel": rel, "why": "link"})
                continue
            if _leftover(name, not parts):
                skipped.append({"rel": rel, "why": "leftover"})
                continue
            inside = bool(parts) and parts[0] in projects
            kind = derived or inside and len(parts) == 1 and name in DERIVED_DIRS
            if backup._bad(name):
                odd.append(rel)
            if stat.S_ISDIR(info.st_mode):
                if kind and skip_derived:
                    skipped.append({"rel": rel, "why": "derived"})
                    continue
                dirs.append(rel)
                stack.append((path, [*parts, name], kind))
            elif stat.S_ISREG(info.st_mode):
                warehouse = inside and len(parts) == 1 and name in (WAREHOUSE, WAREHOUSE + ".wal")
                if warehouse and name != WAREHOUSE and info.st_size == 0:
                    skipped.append({"rel": rel, "why": "leftover"})
                elif (kind or warehouse) and skip_derived:
                    skipped.append({"rel": rel, "why": "derived"})
                else:
                    files.append(Entry(rel, info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode),
                                       bool(kind or warehouse)))
            else:
                skipped.append({"rel": rel, "why": "special"})
    files.sort(key=lambda e: e.rel.split("/"))
    dirs.sort(key=lambda rel: rel.split("/"))
    wal = {e.rel: e for e in files if e.rel.count("/") == 1 and e.rel.endswith(WAREHOUSE + ".wal")
           and e.rel[:-4] in {f.rel for f in files}}
    ordered: list[Entry] = []
    for entry in files:  # a wal travels right after its warehouse
        if entry.rel in wal:
            continue
        ordered.append(entry)
        if entry.rel + ".wal" in wal:
            ordered.append(wal[entry.rel + ".wal"])
    return Plan(workspace, ordered, dirs, sum(e.size for e in ordered),
                max([len(e.rel) for e in ordered] + [len(rel) for rel in dirs] + [0]),
                max([e.size for e in ordered] + [0]), sorted(skipped, key=lambda item: item["rel"]),
                [e.rel for e in ordered if e.rel.count("/") == 1 and e.rel.endswith("/" + WAREHOUSE)],
                skip_derived, sorted(unicodedata.normalize("NFC", name) for name in projects),
                collisions[:LEFT_LIMIT], odd[:LEFT_LIMIT])

_plan = plan  # `verify` takes a parameter named `plan` and still has to walk the source again


# --- markers and the manifest -----------------------------------------------------------------

def _write_json(file: Path, data: dict) -> None:
    """Temp file, fsync, replace, fsync of the folder; a stale temp file (or a link in its place) is
    removed first, never followed."""
    temp = file.with_name(file.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temp)
    with os.fdopen(osdep.create_exclusive(temp, 0o600), "w", encoding="utf-8", newline="\n") as out:
        json.dump(data, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    osdep.replace(temp, file)
    osdep.fsync_dir(file.parent)


def _manifest(file: Path) -> list[dict]:
    """The lines that parse (a crash can cut the last one)."""
    found = []
    try:
        with open(file, encoding="utf-8") as lines:
            for line in lines:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(item, dict) and _parts(item.get("rel")) and isinstance(item.get("size"), int)
                        and isinstance(item.get("mtime_ns"), int) and isinstance(item.get("sha256"), str)):
                    found.append(item)
    except OSError:
        pass
    return found


def _unlink(path: Path) -> None:
    """Remove one file. Windows refuses a read-only one (git pack files are 0444)."""
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, os.lstat(path).st_mode | stat.S_IWRITE)
        os.unlink(path)


def _config_moves() -> Path:
    return location.path().parent / "moves"


def _totals(target: Path, move_id: str) -> dict:
    items = _manifest(target / MANIFEST) or _manifest(_config_moves() / f"{move_id}.jsonl")
    return {"files": len(items), "bytes": sum(item["size"] for item in items)}


# --- begin ------------------------------------------------------------------------------------

def begin(workspace: Path, target: Path, plan: Plan) -> str:
    """The first writes (§4.3): the target folder, its incoming marker, then `location.json.move`."""
    workspace, target = Path(workspace).resolve(), Path(target)
    if location.read()[0]["move"]:
        raise MoveError("끝나지 않은 옮기기가 있습니다. 먼저 정리하세요.", "pending")
    try:
        real = target.resolve()
    except (OSError, RuntimeError):
        raise MoveError(location.NOT_DIR) from None
    if real == workspace or real.is_relative_to(workspace) or workspace.is_relative_to(real):
        raise MoveError(location.WORKSPACE, "in_workspace")
    if plan.collisions and location.probe(real if real.exists() else real.parent, "move").get("case_insensitive"):
        raise MoveError("대소문자만 다른 이름이 있어 이 디스크로 옮길 수 없습니다: " + ", ".join(plan.collisions[:5]),
                        "collision")
    where = real if real.exists() else real.parent
    try:
        free = shutil.disk_usage(where).free
    except OSError as exc:
        raise MoveError(f"여유 공간을 알 수 없습니다 ({exc.strerror}).") from None
    if free < plan.bytes:
        raise MoveError(f"여유 공간이 부족합니다. 필요 {location.size(plan.bytes)}, 남은 공간 {location.size(free)}.",
                        "no_space")
    created = False
    try:
        if real.exists():
            if osdep.is_link(real) or not real.is_dir() or any(n not in location.JUNK for n in os.listdir(real)):
                raise MoveError("비어 있지 않은 폴더입니다.", "not_empty")
        else:
            os.mkdir(real, 0o700)
            created = True
        info = os.lstat(real)
        if not stat.S_ISDIR(info.st_mode) or osdep.is_link(real):
            raise MoveError(location.NOT_DIR)
    except OSError as exc:
        raise MoveError(f"새 폴더를 만들지 못했습니다 ({exc.strerror}).") from None
    except MoveError:
        if created:
            with contextlib.suppress(OSError):
                os.rmdir(real)
        raise
    move_id = uuid.uuid4().hex
    source_marker = location.marker(workspace)
    started = location.now()
    try:
        with os.fdopen(osdep.create_exclusive(real / location.INCOMING, 0o600), "w", encoding="utf-8",
                       newline="\n") as out:
            json.dump({"format": 1, "move": move_id, "from": str(workspace),
                       "from_id": source_marker["id"] if source_marker else None, "state": "copying",
                       "started_at": started, "skip_derived": plan.skip_derived, "created": created},
                      out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        osdep.fsync_dir(real)
        location.update(move={"id": move_id, "from": str(workspace), "to": str(real), "started_at": started})
    except (OSError, location.LocationError) as exc:
        with contextlib.suppress(OSError):
            os.unlink(real / location.INCOMING)
            if created:
                os.rmdir(real)
        raise MoveError(f"옮기기를 시작하지 못했습니다 ({getattr(exc, 'strerror', None) or exc}).") from None
    return move_id


def _marker(target: Path, move_id: str) -> dict:
    """The incoming marker, which must still be this move's (T4)."""
    data = location.incoming(target)
    if not data or data.get("move") != move_id:
        raise MoveError("옮길 폴더의 표시가 없어 중단했습니다.", "marker")
    return data


# --- copy -------------------------------------------------------------------------------------

def _tree(parts: list[str]) -> bool:
    """Whether a file is a received copy (repos/, sites/ of a project): hashed, not fsynced."""
    return len(parts) > 2 and parts[1] in DERIVED_DIRS


def _current(state: dict, rel: str) -> None:
    state["current"] = rel.split("/")[0] if "/" in rel else None


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled("옮기기를 취소했습니다.", "cancelled")


def _real_dir(folder: Path, root: Path, rel: str) -> None:
    """`folder` is a real folder (not a link) that lies inside the target."""
    try:
        info = os.lstat(folder)
        inside = stat.S_ISDIR(info.st_mode) and not osdep.is_link(folder) and folder.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        raise MoveError(OUTSIDE.format(rel), "outside")


def copy(plan: Plan, target: Path, move_id: str, state: dict, cancel: threading.Event) -> None:
    """Design §4.3 Copy: directories first, then one file at a time through a `.askdb-part` file."""
    target = Path(target)
    _step("copying")
    _marker(target, move_id)
    root = target.resolve()
    state.update(phase="copying", files=len(plan.files), bytes=plan.bytes, files_done=0, bytes_done=0)
    state["report"].update(copied=0, skipped=list(plan.skipped), warehouses=list(plan.warehouses))
    for rel in plan.dirs:
        _check_cancel(cancel)
        parts = _parts(rel)
        if parts is None:
            raise MoveError(OUTSIDE.format(rel), "outside")
        try:
            mode = (stat.S_IMODE(os.lstat(plan.workspace.joinpath(*parts)).st_mode)) | 0o700
            folder = root.joinpath(*parts)
            _real_dir(folder.parent, root, rel)
            os.mkdir(folder, mode)
        except FileExistsError:
            raise MoveError(f"새 위치에 이미 있는 항목이 있습니다: {rel}", "exists") from None
        except OSError as exc:
            raise MoveError(f"폴더를 만들지 못했습니다 ({exc.strerror}): {rel}") from None
        _real_dir(folder, root, rel)
    manifest = os.fdopen(osdep.create_exclusive(root / MANIFEST, 0o600), "w", encoding="utf-8", newline="\n")
    try:
        for count, entry in enumerate(plan.files, 1):
            _check_cancel(cancel)
            _current(state, entry.rel)
            _copy_file(plan, root, entry, manifest, state, cancel)
            state["files_done"] = count
            state["report"]["copied"] = count
            if count % FLUSH_EVERY == 0:
                manifest.flush()
    finally:
        manifest.close()
    osdep.fsync_dir(root)


def _copy_file(plan: Plan, root: Path, entry: Entry, manifest, state: dict, cancel: threading.Event) -> None:
    parts = _parts(entry.rel)
    if parts is None:
        raise MoveError(OUTSIDE.format(entry.rel), "outside")
    source = plan.workspace.joinpath(*parts)
    try:
        fd = osdep.open_nofollow(source)
    except OSError:
        raise MoveError(CHANGED.format(entry.rel), "changed") from None
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != entry.size or info.st_mtime_ns != entry.mtime_ns:
            raise MoveError(CHANGED.format(entry.rel), "changed")
        folder = root.joinpath(*parts[:-1])
        _real_dir(folder, root, entry.rel)
        final, part = folder / parts[-1], folder / (parts[-1] + PART)
        digest, written = hashlib.sha256(), 0
        try:
            out = os.fdopen(osdep.create_exclusive(part, entry.mode & 0o777), "wb")
        except FileExistsError:
            raise MoveError(f"새 위치에 이미 있는 항목이 있습니다: {entry.rel}", "exists") from None
        with out:
            while chunk := src.read(CHUNK):
                _check_cancel(cancel)
                digest.update(chunk)
                out.write(chunk)
                written += len(chunk)
                state["bytes_done"] += len(chunk)
            out.flush()
            if not _tree(parts):
                os.fsync(out.fileno())
        after = os.fstat(src.fileno())
    if written != entry.size or after.st_size != entry.size or after.st_mtime_ns != entry.mtime_ns:
        raise MoveError(CHANGED.format(entry.rel), "changed")
    os.utime(part, ns=(info.st_atime_ns, info.st_mtime_ns))
    if os.path.lexists(final):
        raise MoveError(f"새 위치에 이미 있는 항목이 있습니다: {entry.rel}", "exists")
    # Listed before the rename and flushed at once: a crash must not leave a file that rollback
    # does not know. (The design flushes every 200 files; see the report.)
    manifest.write(json.dumps({"rel": entry.rel, "size": entry.size, "mtime_ns": entry.mtime_ns,
                               "sha256": digest.hexdigest()}, ensure_ascii=False) + "\n")
    manifest.flush()
    os.rename(part, final)


# --- verify -----------------------------------------------------------------------------------

def _hash(path: Path, size: int, cancel: threading.Event) -> str | None:
    """SHA-256 of a regular file of exactly `size` bytes, else None."""
    try:
        fd = osdep.open_nofollow(path)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return None
        digest = hashlib.sha256()
        while chunk := handle.read(CHUNK):
            _check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def _opens(path: Path) -> bool:
    try:
        import duckdb

        con = duckdb.connect(str(path), read_only=True)
        try:
            con.execute("SELECT 1").fetchall()
        finally:
            con.close()
        return True
    except Exception:
        return False


def _nfc(rel: str) -> str:
    return unicodedata.normalize("NFC", rel)


def verify(plan: Plan, target: Path, move_id: str, state: dict, cancel: threading.Event) -> list[str]:
    """Design §4.3 Verify and §4.4: hash again from disk, look at the source again, compare the
    sets, open each warehouse. Returns the warnings (a warehouse that did not open is dropped)."""
    target = Path(target)
    _step("verifying")
    marker = _marker(target, move_id)
    root = target.resolve()
    state.update(phase="verifying", files_done=0, bytes_done=0)
    items = _manifest(root / MANIFEST)
    planned = {entry.rel: entry for entry in plan.files}
    if {item["rel"] for item in items} != set(planned) or len(items) != len(planned):
        raise MoveError(UNVERIFIED.format("목록"))
    seen: set = set()
    for count, item in enumerate(items, 1):
        _check_cancel(cancel)
        rel, parts = item["rel"], _parts(item["rel"])
        _current(state, rel)
        path = _under(root, parts, seen)
        if path is None or _hash(path, item["size"], cancel) != item["sha256"]:
            raise MoveError(UNVERIFIED.format(rel))
        try:
            now = os.lstat(plan.workspace.joinpath(*parts))
        except OSError:
            raise MoveError(CHANGED.format(rel), "changed") from None
        if (not stat.S_ISREG(now.st_mode) or now.st_size != planned[rel].size
                or now.st_mtime_ns != planned[rel].mtime_ns):
            raise MoveError(CHANGED.format(rel), "changed")
        state["files_done"] = count
        state["bytes_done"] += item["size"]
    warnings: list[str] = []
    dropped: set[str] = set()
    for rel in plan.warehouses:
        _check_cancel(cancel)
        path = root.joinpath(*rel.split("/"))
        if _opens(path):
            continue
        for name in (path, path.with_name(path.name + ".wal")):
            with contextlib.suppress(FileNotFoundError):
                _unlink(name)
        dropped |= {rel, rel + ".wal"}
        warnings.append(f"{_nfc(rel.split('/')[0])}: 분석 DB를 옮기지 못했습니다. 동기화하면 다시 만듭니다.")
    if dropped:
        _write_manifest(root, [item for item in items if item["rel"] not in dropped])
        items = [item for item in items if item["rel"] not in dropped]
        state["report"]["warehouses"] = [rel for rel in plan.warehouses if rel not in dropped]
        state["report"]["copied"] = len(items)
    expected = {_nfc(item["rel"]) for item in items}
    found: set[str] = set()
    for here, dirs, files in os.walk(root, followlinks=False):
        base = Path(here)
        for name in [*dirs, *files]:
            if osdep.is_link(base / name):
                raise MoveError(UNVERIFIED.format(_nfc((base / name).relative_to(root).as_posix())))
        for name in files:
            rel = (base / name).relative_to(root).as_posix()
            if base == root and name in (location.INCOMING, location.INCOMING + ".tmp", MANIFEST, *location.JUNK):
                continue
            found.add(_nfc(rel))
    if found != expected:
        extra = sorted(found ^ expected)
        raise MoveError(UNVERIFIED.format(extra[0]))
    again = _plan(plan.workspace, plan.skip_derived)  # a file written in the source since the plan would stay behind
    added = sorted({entry.rel for entry in again.files} - set(planned))
    if added:
        raise MoveError(CHANGED.format(_nfc(added[0])), "changed")
    _write_json(root / location.INCOMING, {**marker, "state": "verified"})
    return warnings


def _write_manifest(root: Path, items: list[dict]) -> None:
    file = root / MANIFEST
    temp = file.with_name(file.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temp)
    with os.fdopen(osdep.create_exclusive(temp, 0o600), "w", encoding="utf-8", newline="\n") as out:
        for item in items:
            out.write(json.dumps(item, ensure_ascii=False) + "\n")
        out.flush()
        os.fsync(out.fileno())
    osdep.replace(temp, file)


# --- switch -----------------------------------------------------------------------------------

def switch(workspace: Path, target: Path, move_id: str, totals: dict) -> None:
    """Design §4.3 Switch steps 1 to 3, each idempotent. 4 (locks) and 5 (restart) are the caller's."""
    workspace, target = Path(workspace), Path(target)
    _step("before_tombstone")
    if location.tombstone(workspace) is None and _marker(target, move_id).get("state") != "verified":
        raise MoveError("옮길 폴더의 표시가 바뀌어 중단했습니다.", "marker")
    _tombstone(workspace, target, move_id)
    _step("after_tombstone")
    _setting(workspace, target, move_id, totals)
    _step("after_setting")
    _finish(target, move_id)
    _step("after_marker")


def _tombstone(workspace: Path, target: Path, move_id: str) -> None:
    have = location.tombstone(workspace)
    if have is not None and have.get("move") == move_id and have.get("to"):
        return
    if have is not None and have.get("move") not in (None, move_id):
        raise MoveError("이 폴더는 다른 옮기기로 이미 옮겨졌습니다.", "tombstone")
    _write_json(workspace / location.TOMBSTONE,
                {"format": 1, "to": str(target), "move": move_id, "at": location.now()})
    note = workspace / TOMBSTONE_NOTE
    with contextlib.suppress(FileExistsError):
        with os.fdopen(osdep.create_exclusive(note, 0o600), "w", encoding="utf-8", newline="\n") as out:
            out.write(f"이 폴더의 askdb 데이터는 {target} 로 옮겨졌습니다. 이 폴더는 더 이상 쓰이지 않습니다.\n")
    osdep.fsync_dir(workspace)


def _points_at(data: dict, folder: Path) -> bool:
    try:
        return bool(data["workspace"]) and osdep.same(data["workspace"], folder)
    except OSError:
        return False


def _setting(workspace: Path, target: Path, move_id: str, totals: dict) -> None:
    data = location.read()[0]
    previous = data["previous"]
    if _points_at(data, target) and previous and previous.get("move") == move_id and not data["move"]:
        return
    incoming = location.incoming(target) or {}
    source_marker = location.marker(workspace)
    ident = location.marker(target)
    old = [str(target), str(workspace), *(item for item in data["recent"]
                                          if not location._same_text(item, str(target))
                                          and not location._same_text(item, str(workspace)))][:5]
    location.update(workspace=str(target), workspace_id=ident["id"] if ident else None, set_at=location.now(),
                    previous={"path": str(workspace), "id": incoming.get("from_id") or (source_marker or {}).get("id"),
                              "move": move_id, "at": location.now(), "files": totals.get("files", 0),
                              "bytes": totals.get("bytes", 0)},
                    move=None, recent=old)


def _finish(target: Path, move_id: str) -> None:
    """Step 3: the manifest goes to the config folder, then the incoming marker is removed."""
    data = location.incoming(target)
    if data is None:
        return
    if data.get("move") != move_id:
        raise MoveError("옮길 폴더의 표시가 다른 옮기기의 것입니다.", "marker")
    source = target / MANIFEST
    if os.path.lexists(source):
        folder = _config_moves()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = folder / f"{move_id}.jsonl"
        temp = dest.with_name(dest.name + ".tmp")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
        fd = osdep.open_nofollow(source)
        with os.fdopen(fd, "rb") as src, os.fdopen(osdep.create_exclusive(temp, 0o600), "wb") as out:
            while chunk := src.read(CHUNK):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        osdep.replace(temp, dest)
        osdep.fsync_dir(folder)
        os.unlink(source)
    os.unlink(target / location.INCOMING)
    osdep.fsync_dir(target)


# --- rollback ---------------------------------------------------------------------------------

def rollback(target: Path, move_id: str) -> dict:
    """Design §4.5: remove what this move created in the target, nothing else, then clear `move`."""
    target = Path(target)
    left: list[str] = []
    marker = location.incoming(target)
    if marker is not None and marker.get("move") == move_id:
        seen: set = set()
        for item in _manifest(target / MANIFEST):
            path = _under(target, _parts(item["rel"]), seen)
            try:
                info = os.lstat(path) if path else None
                if info and stat.S_ISREG(info.st_mode) and not osdep.is_link(path) and info.st_size == item["size"]:
                    _unlink(path)
            except OSError:
                pass
        for here, dirs, files in os.walk(target, followlinks=False):
            for name in files:
                path = Path(here) / name
                if name.endswith(PART) and not osdep.is_link(path):
                    with contextlib.suppress(OSError):
                        _unlink(path)
        for here, dirs, files in os.walk(target, topdown=False, followlinks=False):
            for name in dirs:
                path = Path(here) / name
                if not osdep.is_link(path):
                    with contextlib.suppress(OSError):
                        os.rmdir(path)
        for here, dirs, files in os.walk(target, followlinks=False):
            for name in [*dirs, *files]:
                rel = (Path(here) / name).relative_to(target).as_posix()
                if rel not in (location.INCOMING, MANIFEST):
                    left.append(rel)
        if not left:
            with contextlib.suppress(OSError):
                os.unlink(target / MANIFEST)
            with contextlib.suppress(OSError):
                os.unlink(target / location.INCOMING)
            if marker.get("created"):
                with contextlib.suppress(OSError):
                    os.rmdir(target)
    else:
        left.append("(표시가 이 옮기기의 것이 아니어서 손대지 않았습니다)")
    current = location.read()[0]["move"]
    if current and current.get("id") == move_id:
        location.update(move=None)
    return {"ok": not left, "left": sorted(left)[:LEFT_LIMIT]}


# --- recover ----------------------------------------------------------------------------------

def recover(holding: bool = False) -> dict | None:
    """Design §4.5, run at every start before `location.resolve`. The markers are the truth;
    `location.json.move` says where to look. No resume: an unfinished copy is offered a rollback."""
    data = location.read()[0]
    saved = Path(data["workspace"]) if data["workspace"] else None
    if saved is not None and (found := location.incoming(saved)) is not None and found.get("state") == "verified":
        if found.get("move"):  # died between steps 2 and 3
            _finish(saved, found["move"])
        return None
    mv = data["move"]
    if not mv:
        return None
    if not all(isinstance(mv.get(key), str) and mv.get(key) for key in ("id", "from", "to")):
        location.update(move=None)
        return None
    source, target, move_id = Path(mv["from"]), Path(mv["to"]), mv["id"]
    ours = (location.incoming(target) or {})
    tomb = location.tombstone(source)
    if ours.get("move") == move_id:
        if tomb is None:
            if not holding:  # the CLI holds the source's lock itself: that is the same check
                _not_running_elsewhere(source)
            return {"state": "incoming", "path": str(source), "move": mv}
        if ours.get("state") == "verified":
            switch(source, target, move_id, _totals(target, move_id))
            return None
        return {"state": "lost", "path": str(source), "to": str(target), "move": move_id}
    if tomb is not None:
        if tomb.get("move") == move_id and _live(target) and \
                (location.marker(target) or {}).get("id") == (location.marker(source) or {}).get("id"):
            _setting(source, target, move_id, _totals(target, move_id))  # step 3 done, step 2 lost: forward
            return None
        return {"state": "lost", "path": str(source), "to": str(target), "move": move_id}
    location.update(move=None)
    return None


def _not_running_elsewhere(source: Path) -> None:
    """A move in flight looks like a crashed one from outside; the askdb running it holds the
    source's `.askdb.lock`. `location.Held` when it does, so that nobody offers to roll it back."""
    if not source.is_dir():
        return
    try:
        handle = location.hold(source)
    except OSError:
        return  # cannot even open the lock file: nothing runs there that could hold it
    location.release(handle)


def _live(folder: Path) -> bool:
    """A workspace that would be served: a real folder with a marker, no tombstone, no incoming marker."""
    try:
        return (folder.is_dir() and not osdep.is_link(folder) and location.marker(folder) is not None
                and location.tombstone(folder) is None and location.incoming(folder) is None)
    except OSError:
        return False


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return osdep.same(a, b)
    except OSError:
        return False


def revive(source: Path) -> None:
    """`이전 위치로 되돌리기`: the old folder is the workspace again. Only for a tombstoned folder
    whose new place is not in use."""
    source = Path(source)
    if location.tombstone(source) is None:
        raise MoveError("옮겨진 폴더가 아닙니다.", "not_moved")
    data = location.read()[0]
    if data["workspace"] and not _points_at(data, source):
        there = Path(data["workspace"])
        if there.is_dir() and location.tombstone(there) is None and location.incoming(there) is None:
            raise MoveError("옮긴 위치가 이미 쓰이고 있어 되돌릴 수 없습니다.", "in_use")
    moved_to = (location.tombstone(source) or {}).get("to")
    if isinstance(moved_to, str) and _live(Path(moved_to)):  # the new copy is there after all: no second live one
        raise MoveError("옮긴 위치가 있어 되돌릴 수 없습니다. 옮긴 위치를 여세요.", "in_use")
    for name in (location.TOMBSTONE, TOMBSTONE_NOTE):
        path = source / name
        if os.path.lexists(path) and not osdep.is_link(path) and stat.S_ISREG(os.lstat(path).st_mode):
            _unlink(path)
    osdep.fsync_dir(source)
    found = location.marker(source)
    recent = [str(source), *(item for item in data["recent"] if not location._same_text(item, str(source)))][:5]
    location.update(workspace=str(source), workspace_id=found["id"] if found else None, set_at=location.now(),
                    move=None, previous=None, recent=recent)


# --- delete the old copy ----------------------------------------------------------------------

def _project_like(folder: Path) -> list[str]:
    """Real folders of an old copy that are named like a project (it may no longer hold `project.yaml`)."""
    with contextlib.suppress(OSError):
        with os.scandir(folder) as entries:
            return sorted(e.name for e in entries if location.PROJECT.fullmatch(unicodedata.normalize("NFC", e.name))
                          and not osdep.is_link(e.path) and e.is_dir(follow_symlinks=False))
    return []


def _derived_files(folder: Path, projects: list[str]) -> tuple[int, int]:
    """Delete the derived copies of every project of an old folder: repos/, sites/ and the
    warehouse files. Links are removed, never followed. Returns (deleted, left)."""
    deleted = left = 0
    for name in projects:
        project = folder / name
        for name_ in (WAREHOUSE, WAREHOUSE + ".wal"):
            path = project / name_
            if os.path.lexists(path) and (osdep.is_link(path) or stat.S_ISREG(os.lstat(path).st_mode)):
                try:
                    _unlink(path)
                    deleted += 1
                except OSError:
                    left += 1
        for top in DERIVED_DIRS:
            base = project / top
            if not os.path.lexists(base):
                continue
            if osdep.is_link(base):
                try:
                    os.unlink(base)
                    deleted += 1
                except OSError:
                    left += 1
                continue
            for here, dirs, files in os.walk(base, topdown=False, followlinks=False):
                for entry in [*files, *dirs]:
                    path = Path(here) / entry
                    if entry in dirs and not osdep.is_link(path):
                        with contextlib.suppress(OSError):
                            os.rmdir(path)
                        continue
                    try:
                        _unlink(path)
                        deleted += 1
                    except OSError:
                        left += 1
            with contextlib.suppress(OSError):
                os.rmdir(base)
    return deleted, left


def delete_previous(derived: bool, state: dict | None = None) -> dict:
    """Design §4.8: delete the old copy's files that the move listed (and still have their size),
    the derived copies too when asked, empty folders, then the tombstone. What else is there
    stays and is counted. Never `rmtree`, never through a link."""
    data = location.read()[0]
    previous = data["previous"]
    if not previous or not isinstance(previous.get("path"), str) or not previous.get("move"):
        raise MoveError("지울 이전 사본이 없습니다.", "no_previous")
    folder, move_id = Path(previous["path"]), previous["move"]
    tomb = location.tombstone(folder)
    if tomb is None or tomb.get("move") != move_id:
        raise MoveError("이전 폴더가 이 옮기기의 것이 아니어서 지우지 않습니다.", "not_previous")
    if osdep.is_link(folder) or not folder.is_dir():
        raise MoveError("이전 폴더를 찾을 수 없습니다.", "not_previous")
    live = [data["workspace"]] if data["workspace"] else [str(location.default_workspace(osdep.frozen()))]
    for there in live:
        with contextlib.suppress(OSError):
            if osdep.same(there, folder):
                raise MoveError("지금 쓰는 저장 위치는 지울 수 없습니다.", "current")
    # The old copy goes only while the new one is there and is this move's: the saved workspace is the
    # tombstone's target, it is a live workspace, and it carries the id that travelled with the move.
    target = Path(data["workspace"]) if data["workspace"] else None
    if not (target is not None and isinstance(tomb.get("to"), str) and _live(target)
            and _same_folder(target, Path(tomb["to"])) and (location.marker(target) or {}).get("id") == previous.get("id")):
        raise MoveError("새 위치를 확인할 수 없어 이전 사본을 지우지 않습니다. 새 위치의 디스크가 연결되어 있는지 확인하세요.",
                        "no_target")
    items = _manifest(_config_moves() / f"{move_id}.jsonl")
    if not items:
        raise MoveError("옮긴 파일 목록이 없어 지울 수 없습니다.", "no_manifest")
    projects = _project_like(folder)  # project.yaml may be gone already (a second call)
    deleted, seen = 0, set()
    for item in items:
        path = _under(folder, _parts(item["rel"]), seen)
        try:
            if path and stat.S_ISREG(os.lstat(path).st_mode) and not osdep.is_link(path) \
                    and os.lstat(path).st_size == item["size"]:
                _unlink(path)
                deleted += 1
        except OSError:
            pass
    if derived:
        done, _ = _derived_files(folder, projects)
        deleted += done
    for here, dirs, files in os.walk(folder, topdown=False, followlinks=False):
        for name in dirs:
            path = Path(here) / name
            if not osdep.is_link(path):
                with contextlib.suppress(OSError):
                    os.rmdir(path)
    for here, dirs, files in os.walk(folder, followlinks=False):  # askdb's own lock and build files go too
        for name in files:
            path = Path(here) / name
            if name in LEAVE_ALONE and not osdep.is_link(path) and stat.S_ISREG(os.lstat(path).st_mode):
                with contextlib.suppress(OSError):
                    _unlink(path)
    for here, dirs, files in os.walk(folder, topdown=False, followlinks=False):
        for name in dirs:
            path = Path(here) / name
            if not osdep.is_link(path):
                with contextlib.suppress(OSError):
                    os.rmdir(path)
    left: list[str] = []  # files and links that stay; `rest` also counts the folders around them
    rest = 0
    for here, dirs, files in os.walk(folder, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(here) / name
            rel = path.relative_to(folder).as_posix()
            if rel in (location.TOMBSTONE, TOMBSTONE_NOTE):
                continue
            rest += 1
            if name in files or osdep.is_link(path):
                left.append(rel)
    if not rest:
        for name in (TOMBSTONE_NOTE, location.TOMBSTONE):
            with contextlib.suppress(OSError):
                _unlink(folder / name)
        with contextlib.suppress(OSError):
            os.rmdir(folder)
    gone = not os.path.lexists(folder)
    if gone:
        location.update(previous=None)
    else:
        location.update(previous={**previous, "left": len(left)})
    if state is not None:
        state["cleanup"] = {"ok": not rest, "left": sorted(left)[:LEFT_LIMIT]}
    return {"deleted": deleted, "left": len(left)}


# --- the whole move ---------------------------------------------------------------------------

def hold_projects(workspace: Path) -> contextlib.ExitStack:
    """Take `model.locked` of every project folder; the caller closes the stack. Another process
    holding one (a CLI sync) is `MoveError(code="busy")`."""
    stack = contextlib.ExitStack()
    try:
        for name in _project_dirs(Path(workspace)):
            try:
                stack.enter_context(model.locked(Project(Path(workspace) / name)))
            except model.Busy:
                raise MoveError(f"다른 창에서 동기화 중: {unicodedata.normalize('NFC', name)}", "busy") from None
    except BaseException:
        stack.close()
        raise
    return stack


def run(workspace: Path, target: Path, skip_derived: bool, state: dict, cancel: threading.Event,
        on_locked=None) -> None:
    """plan, begin, copy, verify, switch for the CLI and the server (after their preflight and
    stopping). Fills `state`; never raises. Before the switch any failure or cancel rolls back and
    leaves the old folder as it was; after it, `recover` finishes the job at the next start.
    `on_locked()` is called once, just before the switch, when cancelling stops being possible."""
    workspace, target = Path(workspace), Path(target)
    move_id = None
    try:
        state["phase"] = "preflight"
        found = plan(workspace, skip_derived)
        state.update(files=len(found.files), bytes=found.bytes, **{"from": str(workspace), "to": str(target)})
        move_id = begin(workspace, target, found)
        state["id"] = move_id
        copy(found, target, move_id, state, cancel)
        warnings = verify(found, target, move_id, state, cancel)
        state["report"]["warnings"] = warnings
        if not state["report"]["copied"]:  # verify sets it itself when it dropped a broken warehouse
            state["report"]["copied"] = len(found.files)
        _check_cancel(cancel)
    except Cancelled as exc:
        _failed(state, "cancelled", exc.message, target, move_id)
        return
    except MoveError as exc:
        _failed(state, "failed", exc.message, target, move_id)
        return
    except Exception as exc:
        _failed(state, "failed", f"옮기지 못했습니다 ({getattr(exc, 'strerror', None) or type(exc).__name__}).",
                target, move_id)
        return
    state["phase"] = "switching"
    try:
        if on_locked:
            on_locked()
        switch(workspace, target, move_id, {"files": len(found.files), "bytes": found.bytes})
        state["phase"] = "done"
    except Exception as exc:
        why = getattr(exc, "message", None) or getattr(exc, "strerror", None) or type(exc).__name__
        if location.tombstone(workspace) is None:  # the old folder is still the live one: undo the copy
            _failed(state, "failed", f"옮기지 못했습니다 ({why}).", target, move_id)
        else:
            state.update(phase="failed", error=f"옮긴 뒤 마무리하지 못했습니다. 다시 시작하면 마무리합니다. ({why})")


def _failed(state: dict, phase: str, message: str, target: Path, move_id: str | None) -> None:
    state.update(phase=phase, error=message)
    if move_id is not None:
        try:
            state["cleanup"] = rollback(target, move_id)
        except Exception:
            state["cleanup"] = {"ok": False, "left": []}
