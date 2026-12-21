"""Project names (docs/project-names.md): what a person types and sees, and the folder it lives in.

A project has two names. The *display name* may hold spaces and most ordinary characters; it is kept
as `title:` in `project.yaml` and shown everywhere on screen. The *id* is the folder name, and with it
every URL, API path, key and backup file name, under the rule of before (`ID`): it is made once from
the display name when the project is made, and never changes afterwards. An old project has no
`title:`: its display name is its id, so nothing about it changes.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

import yaml

# The id rule of before (web.PROJECT_ID and location.PROJECT are the same pattern).
ID = re.compile(r"[A-Za-z0-9가-힣_-]{1,64}")
ID_CHARS = re.compile(r"[^A-Za-z0-9가-힣_-]+")
# Names Windows reserves for devices: a project folder must be able to move between machines.
RESERVED = {"con", "prn", "aux", "nul", *(f"{port}{n}" for port in ("com", "lpt") for n in range(1, 10))}
BACKUPS = "_backups"  # backup.FOLDER: the backups' folder sits beside the projects
MAX = 64
FALLBACK = "프로젝트"  # the id of a name that has no character of the id rule
MESSAGE = '프로젝트 이름은 1~64자이며 / \\ : * ? " < > | 와 제어 문자는 쓸 수 없습니다.'
FORBIDDEN = set('/\\:*?"<>|')
SPACES = re.compile(r" {2,}")


class BadName(ValueError):
    """A display name that cannot be used; `str()` is the Korean message, `code` the API code."""

    def __init__(self, message: str = MESSAGE, code: str = "bad_name", status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def normalize(text) -> str:
    """The display name as it is kept: NFC, white space runs as one space, no space at either end.
    `BadName` for anything that cannot be a name."""
    if not isinstance(text, str):
        raise BadName()
    text = nfc(text)
    for char in text:
        # control (Cc: tab and new line too), format (Cf: zero-width and direction marks), line and
        # paragraph separators, surrogates, unassigned, private use
        if char in FORBIDDEN or unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp", "Cs", "Cn", "Co"):
            raise BadName()
    # every other space (no-break, ideographic, thin) is a plain one; a run of them is one
    text = SPACES.sub(" ", "".join(" " if unicodedata.category(c) == "Zs" else c for c in text)).strip(" ")
    if not 1 <= len(text) <= MAX:
        raise BadName()
    if ".." in text:
        raise BadName()
    return text


def _taken_key(name: str) -> str:
    return nfc(name).casefold()


def id_stem(display: str) -> str:
    """The id a display name gives before collisions: spaces become `_`, everything outside the id
    rule goes, runs of `_` are one, and it is cut to fit."""
    display = nfc(display)
    stem = re.sub(r"_+", "_", ID_CHARS.sub("", display.replace(" ", "_")))
    # an `_` left at an end by a removed character goes; one the person typed stays
    if not display.startswith("_"):
        stem = stem.lstrip("_")
    if not display.endswith("_"):
        stem = stem.rstrip("_")
    return stem[:MAX] or FALLBACK


def usable_id(name: str, taken: Iterable[str]) -> bool:
    """`name` may be a new project folder in a workspace holding `taken` (case-insensitive: Windows and
    macOS disks are)."""
    folded = {_taken_key(item) for item in taken}
    return (ID.fullmatch(name) is not None and name.lower() not in RESERVED
            and name.casefold() != BACKUPS.casefold() and name.casefold() not in folded)


def make_id(display: str, taken: Iterable[str]) -> str:
    """A new folder name for `display`, one `taken` does not have in any case: `이름`, `이름-2`, …"""
    taken = list(taken)
    stem = id_stem(display)
    if usable_id(stem, taken):
        return stem
    for n in range(2, 10_000):
        tail = f"-{n}"
        candidate = f"{stem[:MAX - len(tail)]}{tail}"
        if usable_id(candidate, taken):
            return candidate
    raise BadName("같은 이름의 프로젝트가 너무 많습니다.", "exists", 409)


def title_of(root: Path, config: dict | None = None) -> str:
    """The display name of the project at `root` (its id when `project.yaml` has none or is damaged)."""
    if config is None:
        try:
            config = yaml.safe_load((Path(root) / "project.yaml").read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError):
            config = {}
    title = config.get("title") if isinstance(config, dict) else None
    if isinstance(title, str):
        try:
            return normalize(title)
        except BadName:
            pass
    return nfc(Path(root).name)


def write_title(config: dict, title: str, folder: str) -> dict:
    """`config` (a loaded `project.yaml`) with `title:` set; none when it equals the folder name."""
    out = dict(config) if isinstance(config, dict) else {"sources": []}
    out.pop("title", None)
    if title != nfc(folder):
        # right after `sources` would reorder a person's file: put it first, where it is read first
        out = {"title": title, **out}
    return out


def set_title(project, title: str) -> None:
    """Rename what is shown; the folder, URLs and keys stay."""
    project.save(write_title(project.load(), title, project.root.name))


def resolve_new(display, workspace: Path, titles: Iterable[str] = ()) -> tuple[str, str]:
    """(id, display name) of a new project named `display` in `workspace`. `titles` are the display
    names of its projects: a second project of the same name (any case) is refused, as before."""
    title = normalize(display)
    if _taken_key(title) in {_taken_key(t) for t in titles}:
        raise BadName("같은 이름이 이미 있습니다.", "exists", 409)
    try:
        taken = os.listdir(workspace)
    except OSError:
        taken = []
    return make_id(title, taken), title
