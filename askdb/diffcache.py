"""What a comparison already calculated, kept by the content it was calculated from.

A key is made of commit hashes (or hashes of the texts) and never of a branch name, so a side that
changes simply asks for another key: nothing is ever invalidated by hand. Every key also holds the
project's folder, and the disk part lies inside that project, so another project or chat can never
be handed a diff it did not ask for. Only what leaves `diffs` is kept: already redacted.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path

VERSION = 1  # raise it when redaction or the shape of a result changes
MAX_ENTRIES, MAX_BYTES = 400, 32_000_000  # in memory, across projects
MAX_FILES, MAX_DISK = 300, 40_000_000  # on disk, per project
MAX_ONE = 4_000_000  # a result larger than this is not kept


def rules() -> str:
    """A hash of the redaction rules: a change of them asks for new keys, as `mailbox.config_of` does."""
    from .ingest import SECRET_PATTERNS

    return hashlib.sha256(json.dumps(SECRET_PATTERNS, default=str).encode()).hexdigest()[:16]


def key_of(project_root: Path, *parts) -> str:
    raw = json.dumps([VERSION, rules(), str(project_root), *parts], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


class Store:
    def __init__(self, entries: int = MAX_ENTRIES, size: int = MAX_BYTES, files: int = MAX_FILES,
                 disk: int = MAX_DISK):
        self.entries, self.size, self.files, self.disk = entries, size, files, disk
        self.memory: OrderedDict[str, tuple[str, int]] = OrderedDict()
        self.used = 0
        self.lock = threading.Lock()
        self.hits = self.misses = 0

    def folder(self, project) -> Path:
        return project.repos / "_diffcache"  # repos/ is never part of what the project commits

    def get(self, project, key: str):
        with self.lock:
            found = self.memory.get(key)
            if found:
                self.memory.move_to_end(key)
                self.hits += 1
                return json.loads(found[0])
        path = self.folder(project) / f"{key}.json"
        try:
            raw = path.read_text(encoding="utf-8")
            value = json.loads(raw)
            os.utime(path)
        except (OSError, ValueError):
            with self.lock:
                self.misses += 1
            return None
        with self.lock:
            self.hits += 1
        self.remember(key, raw)
        return value

    def remember(self, key: str, raw: str) -> None:
        size = len(raw)
        with self.lock:
            old = self.memory.pop(key, None)
            if old:
                self.used -= old[1]
            self.memory[key] = (raw, size)
            self.used += size
            while self.memory and (len(self.memory) > self.entries or self.used > self.size):
                _, (_, gone) = self.memory.popitem(last=False)
                self.used -= gone

    def put(self, project, key: str, value) -> None:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(raw) > MAX_ONE:
            return
        self.remember(key, raw)
        folder = self.folder(project)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / f"{key}.tmp{threading.get_ident()}"
            temp.write_text(raw, encoding="utf-8", newline="\n")
            os.replace(temp, folder / f"{key}.json")
            self.prune(folder)
        except OSError:
            pass  # a cache that cannot be written is only slower

    def prune(self, folder: Path) -> None:
        found = []
        for entry in os.scandir(folder):
            if entry.name.endswith(".json"):
                stat = entry.stat()
                found.append((stat.st_mtime, stat.st_size, entry.path))
        total = sum(size for _, size, _ in found)
        if len(found) <= self.files and total <= self.disk:
            return
        for _, size, path in sorted(found):
            if len(found) <= self.files and total <= self.disk:
                break
            try:
                os.unlink(path)
            except OSError:
                continue
            found.pop(0)
            total -= size

    def clear(self) -> None:
        with self.lock:
            self.memory.clear()
            self.used = 0
            self.hits = self.misses = 0


STORE = Store()
