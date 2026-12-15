"""The one file where askdb keeps a secret the user typed (the API key of the direct connection).

`<settings dir>/vault.json`: folder 0700, file 0600, written like `settings.json`. Every item is
bound to the origin it was given for: asking for it under another origin raises, so a changed
address never receives the old key. Nothing here is logged, and `scrub` hides every value this
process has read or written (and its URL-encoded and base64 forms) from any text.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import osdep

VERSION = 1
MAX_VALUE = 8000
MIN_SCRUBBED = 4  # a shorter value is no secret, and replacing it would garble every text
_known: set[str] = set()  # values read or written by this process
_lock = threading.Lock()


class VaultError(RuntimeError):
    """Its message is meant for the user as it is."""


def path() -> Path:
    from .backends import settings_path  # the settings folder, ASKDB_CONFIG_DIR included

    return settings_path().parent / "vault.json"


def check_value(value) -> str:
    if (isinstance(value, str) and 1 <= len(value) <= MAX_VALUE
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return value
    raise ValueError("API 키는 줄바꿈 없는 1~8000자여야 합니다.")


def load() -> dict:
    """The items; a missing or damaged file has none."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    return {ref: item for ref, item in items.items() if isinstance(item, dict)} if isinstance(items, dict) else {}


def save(items: dict) -> None:
    target = path()
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            osdep.make_private(file.fileno())
            json.dump({"version": VERSION, "items": items}, file, ensure_ascii=False, indent=2)
        osdep.replace(temp, target)
    except OSError as exc:
        raise VaultError(f"API 키를 저장하지 못했습니다 ({exc.strerror}).") from None


def put(ref: str, kind: str, origin: str, value: str, use: str = "llm", label: str = "직접 연결") -> None:
    """Keep `value` for `ref`, bound to `origin`; `kind` is "bearer" or "header"."""
    check_value(value)
    with _lock:
        items = load()
        items[ref] = {"kind": kind, "origin": origin, "use": use, "value": value, "label": label,
                      "created_at": datetime.now().isoformat(timespec="seconds")}
        save(items)
        _known.add(value)


def get(ref: str, origin: str) -> str | None:
    """The value, or None when there is none. Raises when it belongs to another origin."""
    item = load().get(ref)
    value = item.get("value") if item else None
    if not isinstance(value, str) or not value:
        return None
    _known.add(value)
    if item.get("origin") != origin:
        raise VaultError("주소가 바뀌어 API 키를 다시 입력해야 합니다.")
    return value


def remember(value: str) -> None:
    """Have `scrub` hide this too."""
    if value:
        _known.add(value)


def drop(ref: str) -> None:
    with _lock:
        items = load()
        if ref in items:
            del items[ref]
            save(items)


def describe(ref: str) -> dict:
    """What a screen may show: {"present", "last4", "origin"}; never the value."""
    item = load().get(ref)
    value = item.get("value") if item else None
    if not isinstance(value, str) or not value:
        return {"present": False, "last4": None, "origin": None}
    return {"present": True, "last4": value[-4:] if len(value) >= 12 else None, "origin": item.get("origin")}


def forms(value: str) -> set[str]:
    """The value as it may appear in a text: plain, URL-encoded, base64 (padded or not, either alphabet)."""
    raw = value.encode("utf-8")
    found = {value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value)}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        coded = encode(raw).decode("ascii")
        found |= {coded, coded.rstrip("=")}
    return found


def scrub(text: str) -> str:
    """`text` with every remembered value (and its forms) replaced by <redacted>."""
    if not text:
        return text
    for value in sorted(list(_known), key=len, reverse=True):  # a copy: another thread may add
        if len(value) >= MIN_SCRUBBED:
            for form in sorted(forms(value), key=len, reverse=True):
                text = text.replace(form, "<redacted>")
    return text

