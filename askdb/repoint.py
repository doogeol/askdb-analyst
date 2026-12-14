"""Pointing the folder sources of a project at other folders (design docs/design-storage-location.md §7.3).

A project that came from another PC (a bundle) or from a disk whose letter changed still names the
old folders. The functions here are pure, apart from the existence test of `view` and the one write
of `apply`; the routes (`web_data.py`) run every new path through `web.folder_target` first.
"""
from __future__ import annotations

import os
import re

from . import osdep
from .config import Project

WINDOWS_PATH = re.compile(r"[A-Za-z]:([\\/]|$)|\\\\")  # `X:\` or `\\server\share`
MAX_ROWS = 200


def looks_windows(path: str) -> bool:
    return WINDOWS_PATH.match(path) is not None


def _split(text: str) -> tuple[str, list[str]]:
    """(root, names): the two separators alike. The root is "/" (POSIX), "//" (a UNC name) or "" (a
    drive letter is then the first name)."""
    text = text.replace("\\", "/")
    root = "//" if text.startswith("//") else "/" if text.startswith("/") else ""
    return root, [name for name in text.split("/") if name]


def apply_prefix(old: str, new: str, path: str) -> str | None:
    """`path` with its leading `old` replaced by `new`, or None when `path` does not start with `old`.
    Both separators count as one; a recorded path that looks like Windows is compared without regard to
    case. The rest of the path gets the separator of `new` (a typed, local folder)."""
    old, new = old.strip(), new.strip()
    if not old or not new:
        return None
    (root_old, head), (root_path, names) = _split(old), _split(path)
    fold = str.casefold if looks_windows(path) else str
    if (root_old != root_path or len(head) > len(names)
            or [fold(name) for name in head] != [fold(name) for name in names[:len(head)]]):
        return None
    rest = names[len(head):]
    base = new.rstrip("\\/")
    if not rest:
        return base or new
    separator = "\\" if looks_windows(new) or ("\\" in new and "/" not in new) else "/"
    return base + separator + separator.join(rest)


def folder_sources(project: Project) -> list[dict]:
    return [source for source in project.load()["sources"]
            if source.get("type") == "folder" and isinstance(source.get("path"), str)]


def view(project: Project) -> dict:
    """What the dialog lists: each folder source with its recorded path and whether that folder is here."""
    listed = []
    for source in folder_sources(project):
        try:
            exists = os.path.isdir(source["path"])
        except OSError:  # an unreachable share
            exists = False
        listed.append({"name": source["name"], "path": source["path"], "exists": exists})
    return {"sources": listed, "os": osdep.family()}


def fill(project: Project, old: str, new: str) -> list[dict]:
    """What the prefix box puts into the fields: {"name", "path"} for each folder source whose folder
    is not here and whose recorded path starts with `old`. Nothing is written or checked."""
    found = []
    for row in view(project)["sources"]:
        moved = None if row["exists"] else apply_prefix(old, new, row["path"])
        if moved is not None:
            found.append({"name": row["name"], "path": moved})
    return found


def apply(project: Project, paths: dict[str, str]) -> int:
    """Write the new `path` of each named folder source (already checked by the caller) with one
    write of project.yaml; every other field of every source stays. Raises ValueError, writing
    nothing, for a name that is not a folder source of the project."""
    config = project.load()
    folders = {source["name"]: source for source in config["sources"]
               if source.get("type") == "folder" and isinstance(source.get("path"), str)}
    unknown = [name for name in paths if name not in folders]
    if unknown:
        raise ValueError(f"폴더 자료가 아닙니다: {', '.join(unknown)}")
    for name, path in paths.items():
        folders[name]["path"] = path
    project.save(config)
    return len(paths)
