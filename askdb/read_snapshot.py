"""Keep an answer on its original warehouse while a sync publishes the next file.

The writer always builds a different file and replaces the project path. POSIX readers
can use a second name for the original file. Windows readers need an independent file
because sharing restrictions on open files can prevent replacement even with another name.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import re
import secrets
import shutil
import threading
from pathlib import Path

from . import osdep
from .config import Project

COPY_FILE = os.name == "nt"
_guard = threading.Lock()
_users: dict[Path, int] = {}
_locks = [threading.Lock() for _ in range(32)]
_instance = secrets.token_hex(10)
_leases = {}
_MARKER = re.compile(r"[a-f0-9]{20}(?:-[a-f0-9]+){4}\.lock")


def _drop(marker, handle):
    # Leave the marker in place if a slow external tool still has the file open on Windows.
    try:
        marker.with_suffix(".duckdb").unlink(missing_ok=True)
        marker.with_suffix(".building").unlink(missing_ok=True)
    except OSError:
        return
    finally:
        osdep.unlock(handle)
        handle.close()
    with contextlib.suppress(OSError):
        marker.unlink(missing_ok=True)


def _recover(folder):
    """Only reclaim copies marked by another process that no longer holds its lock."""
    for marker in folder.glob("*.lock"):
        if (marker.name.startswith(_instance) or not _MARKER.fullmatch(marker.name)
                or marker.is_symlink() or not marker.is_file()):
            continue
        with contextlib.suppress(OSError), marker.open("r+b") as handle:
            if osdep.try_lock(handle):
                _drop(marker, handle)


def _name(project: Project) -> Path:
    stat = project.warehouse.stat()
    key = f"{stat.st_dev:x}-{stat.st_ino:x}-{stat.st_mtime_ns:x}-{stat.st_size:x}"
    return project.root / "scoped" / "answers" / f"{_instance}-{key}.duckdb"


def _retain(project: Project) -> Project:
    src, dest = project.warehouse, _name(project)
    with _locks[hash(dest) % len(_locks)]:
        with _guard:
            if dest in _users:
                _users[dest] += 1
                return _pinned(project, dest)
        dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if dest.parent.resolve() != dest.parent:
            raise OSError("invalid snapshot directory")
        _recover(dest.parent)
        marker = dest.with_suffix(".lock")
        if os.path.lexists(dest) or os.path.lexists(dest.with_suffix(".building")):
            raise OSError("snapshot already exists")
        handle = marker.open("x+b")
        if not osdep.try_lock(handle) or not marker.exists():
            handle.close()
            raise OSError("snapshot unavailable")
        try:
            if COPY_FILE:
                if shutil.disk_usage(dest.parent).free < src.stat().st_size + 512_000_000:
                    raise OSError("not enough space for a separate read copy")
                # No partially copied file is ever published, even if the copy fails.
                making = dest.with_suffix(".building")
                try:
                    shutil.copy2(src, making)
                    os.replace(making, dest)
                finally:
                    making.unlink(missing_ok=True)
            else:
                os.link(src, dest)
        except BaseException:
            _drop(marker, handle)
            raise
        with _guard:
            _leases[dest] = handle
            _users[dest] = 1
        return _pinned(project, dest)


def _pinned(project: Project, path: Path) -> Project:
    pinned = copy.copy(project)
    pinned.warehouse = path
    pinned.answer_snapshot = True
    if path != project.warehouse:
        # The private filename includes this process and the *source* file identity. Linking
        # changes ctime and Windows copies have different inodes on every acquisition.
        pinned.answer_version = path.stem
    return pinned


def _release(path: Path) -> None:
    with _locks[hash(path) % len(_locks)], _guard:
        _users[path] -= 1
        if not _users[path]:
            del _users[path]
            _drop(path.with_suffix(".lock"), _leases.pop(path))


@contextlib.asynccontextmanager
async def use(project: Project, hub):
    """Readers never enter while a replacement is in progress. Pin before releasing that gate.

    When a volume forbids links/copies, continue answering on the old, protected file.
    The sync can still build; only publication waits for the reader in this fallback.
    """
    if getattr(project, "answer_snapshot", False):
        yield project
        return
    while hub.sync.get("swapping"):
        await asyncio.sleep(0.05)
    hub.readers += 1
    held = True
    pinned = None
    try:
        task = asyncio.create_task(asyncio.to_thread(_retain, project))
        try:
            pinned = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Cancellation must not orphan an in-flight copy or open the swap gate too early.
            with contextlib.suppress(OSError):
                pinned = await task
            raise
        except OSError:
            pass
        if pinned is not None:
            hub.readers -= 1
            held = False
        yield pinned if pinned is not None else _pinned(project, project.warehouse)
    finally:
        if held:
            hub.readers -= 1
        if pinned is not None:
            await asyncio.to_thread(_release, pinned.warehouse)
