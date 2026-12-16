"""How large one wiki note may be.

There is no artificial cap by default (설정 › 위키 › 노트 크기 제한 = 제한 없음). One safety ceiling stays:
a note's file is at most `CEILING` bytes (100 MB of UTF-8), so that one runaway paste or a model that never
stops cannot fill the disk or the memory of the app. Going over it, or over a limit the person typed, is
refused with a message that says so: a note is never cut short in silence.

The setting is this PC's, in `wiki-settings.json` beside `settings.json`. A missing or damaged file is
"제한 없음". This module imports nothing of the wiki: `wiki.py` and the rest build on it.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path

CEILING = 100_000_000  # bytes of one note's file: the one limit that is always there
MIN_LIMIT = 1_000  # characters: the smallest limit a person may type
# Bytes of a page the wiki's listing reads to show it in the tree (title, kind, status). A longer page is
# read whole only by what needs its text (open, save, search, links, the warehouse).
LIST_HEAD = 1_000_000
HASH_BLOCK = 1 << 20
FILE_NAME = "wiki-settings.json"


def _settings_path() -> Path:
    from . import backends   # settings live beside the app's own
    return backends.settings_path().with_name(FILE_NAME)


def settings() -> dict:
    """{"limit": None (제한 없음) or characters, "ceiling": bytes}."""
    out = {"limit": None, "ceiling": CEILING}
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return out
    given = data.get("limit") if isinstance(data, dict) else None
    if type(given) is int and MIN_LIMIT <= given <= CEILING:
        out["limit"] = given
    return out


def save_settings(data) -> dict:
    """`data`: {"limit": None or an int of MIN_LIMIT..CEILING characters}. Returns the new settings."""
    if not isinstance(data, dict) or "limit" not in data:
        raise ValueError("limit: 제한 없음(null) 또는 글자 수를 주세요.")
    limit = data["limit"]
    if limit is not None and (type(limit) is not int or not MIN_LIMIT <= limit <= CEILING):
        raise ValueError(f"노트 크기 제한은 {MIN_LIMIT:,}자에서 {CEILING:,}자 사이로 적으세요.")
    path = _settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "limit": limit}, handle)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return settings()


def limit() -> int | None:
    """The characters a note may have by the person's setting; None for 제한 없음."""
    return settings()["limit"]


def megabytes(size: int) -> str:
    return f"{size / 1_000_000:,.0f} MB" if size >= 10_000_000 else f"{size / 1_000_000:,.1f} MB"


def too_large(text: str, what: str = "노트") -> str | None:
    """Why `text` may not be kept as a note, or None. Characters against the setting, bytes against
    the ceiling. Never cuts anything: the caller refuses."""
    chosen = limit()
    if chosen is not None and len(text) > chosen:
        return (f"{what}의 길이({len(text):,}자)가 설정한 노트 크기 제한({chosen:,}자)을 넘어 저장하지 않았습니다. "
                "설정 › 위키에서 제한을 바꾸거나 노트를 나누세요.")
    # A character is at most 4 bytes: most texts are told by their length alone.
    if len(text) * 4 > CEILING and len(text.encode("utf-8", "replace")) > CEILING:
        return (f"{what}의 크기({megabytes(len(text.encode('utf-8', 'replace')))})가 안전 한도 {megabytes(CEILING)}를 넘어 "
                "저장하지 않았습니다. 노트 하나는 100 MB까지입니다. 노트를 나누세요.")
    return None


def most_chars() -> int:
    """The longest text in characters any check could let through: for checks of the type and length of a
    request before the text is looked at (a UTF-8 character is at least one byte)."""
    chosen = limit()
    return min(chosen, CEILING) if chosen is not None else CEILING


def file_sha(path: Path) -> str:
    """SHA-256 of a file, read in blocks: a large note is never held twice for its hash."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(HASH_BLOCK):
            digest.update(block)
    return digest.hexdigest()
