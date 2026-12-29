"""Copy every readable file of every source into one DuckDB database.

Structured data  -> raw.<source>__<file>[__<table>]
Text and code    -> docs.files / docs.chunks
Git history      -> raw.<source>__git_commits
Source files are only ever read.
"""
from __future__ import annotations

import codecs
import contextlib
import contextvars
import datetime as dt
import decimal
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import textwrap
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from . import statlog
from . import (config, doctables, extract, gitwiki, imgstore, imgtools, isolate, mail, osdep, readers, reuse, sources,
               specstore)
from .config import Project, slug
from .extract import office_lines

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
             "target", ".next", ".cache", ".tmp", ".ssh", ".aws", ".gnupg",
             "$recycle.bin", "system volume information"}  # compared in lower case
SECRET_FILES = [".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*",
                "id_ed25519*", "*credential*", "*secret*", "*token*.json", "*.keychain*",
                ".netrc", ".npmrc", ".pypirc", "_netrc", ".git-credentials", "*.ppk", "*.kdbx",
                "*.ovpn", "*.jks", "*.keystore", "*.p8", ".pgpass", "pgpass.conf"]
SENSITIVE_KOREAN = ("비밀번호", "주민번호", "주민등록번호")
SENSITIVE_SEGMENTS = {"password", "passwd", "pwd", "passphrase", "secret", "ssn", "rrn", "apikey",
                      "accesskey", "privatekey", "jumin"}
SENSITIVE_PAIRS = {("api", "key"), ("access", "key"), ("private", "key"), ("secret", "key"),
                   ("resident", "registration")}
# (pattern, replacement), valid in both Python `re` and DuckDB RE2: no lookarounds.
SECRET_PATTERNS = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)",
     "[REDACTED]"),
    (r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}"
     r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,})", "[REDACTED]"),
    # A URL scheme is only tried right after a delimiter, so long tokens stay linear in Python.
    (r"(?i)((?:^|[^a-z0-9+.-])[0-9+.-]*[a-z][a-z0-9+.-]*://[^\s:/@]*:)[^\s@/]+@",
     r"\1[REDACTED]@"),
    (r"(?i)(\b[a-z0-9_]{0,40}(?:(?:passw(?:or)?d|pwd|secret|api_?key|access_?key|private_?key)"
     r"[a-z0-9_]{0,40}|token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{4,}", r"\1[REDACTED]"),
    # XML (Maven settings.xml, .NET *.config, Spring): <password>…</password>, name="…password" value="…"
    (r"(?i)(<[a-z0-9_.:-]{0,40}(?:passw(?:or)?d|pwd|passphrase|secret|token|api_?key|access_?key|private_?key)"
     r"[a-z0-9_.-]{0,40}>)[^<\r\n]+(</)", r"\1[REDACTED]\2"),
    (r"(?i)((?:name|key)\s*=\s*[\"'][^\"'<>\r\n]{0,60}(?:passw(?:or)?d|pwd|passphrase|secret|token|api_?key"
     r"|access_?key|private_?key)[^\"'<>\r\n]{0,60}[\"']\s+value\s*=\s*[\"'])[^\"'\r\n]+([\"'])",
     r"\1[REDACTED]\2"),
]
# Column types whose values cannot hold a secret string.
PLAIN_TYPES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
               "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL", "BOOLEAN",
               "DATE", "TIME", "INTERVAL", "BLOB")
TEXT_EXT = {".md", ".txt", ".rst", ".adoc", ".log", ".py", ".js", ".ts", ".tsx", ".jsx",
            ".java", ".kt", ".go", ".rs", ".rb", ".php", ".c", ".h", ".cpp", ".cs", ".swift",
            ".sql", ".sh", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".html", ".htm", ".css",
            ".vue", ".svelte", ".scala", ".kts", ".gradle", ".groovy", ".xml", ".properties", ".conf",
            ".jsp", ".asp", ".aspx", ".cshtml", ".ps1", ".bat", ".cmd", ".proto", ".graphql", ".dart",
            ".m", ".mm", ".r", ".pl", ".pm", ".lua", ".tf", ".scss", ".less", ".cc", ".hpp", ".cxx",
            ".hh", ".mjs", ".cjs", ".sbt", ".clj", ".ex", ".exs", ".erl", ".vb", ".pas", ".f90",
            ".asm", ".mk", ".cmake", ".json5",
            # wiki pages (a repository's wiki, gitwiki.py), read as their plain text
            ".markdown", ".mdown", ".mkd", ".asciidoc", ".org", ".textile", ".mediawiki", ".wiki", ".creole",
            ".rdoc", ".pod"}
# A local web page is read like a collected one (website.extract): its text and its tables, not
# its markup. One with template syntax is a template: it stays code, like .jsp, .vue and .cshtml.
HTML_EXT = {".html", ".htm"}
TEMPLATE = re.compile(r"\{\{|\{%|<%|<\?php|\bth:[a-z-]+=|\bv-(?:if|for|bind|model)\b|\*ng(?:If|For)\b|"
                      r"@(?:model|using|Html\.)|\$\{|<jsp:|<c:(?:if|forEach)\b")
PAGE_TAG = re.compile(r"(?i)<(?:!doctype\s+html|html|body|p|table|h[1-6]|article|main)\b")
# Key and password files that are only known by a name without an extension.
BARE_SECRETS = {"id_ecdsa", "id_dsa", "shadow", "htpasswd", "passwords", "kubeconfig"}
CSV_EXT = {".csv", ".tsv"}
JSON_EXT = {".json", ".jsonl", ".ndjson"}
SQLITE_EXT = {".db", ".sqlite", ".sqlite3"}
OFFICE_EXT = {".docx", ".pptx"}
# Photos and videos are listed, not read; the browser may later ask for them (design 0.7b §2.1).
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".mp4", ".m4v", ".webm"}
# Kinds that must be readable as text; anything binary under these names is taken as encrypted.
extract.TEXTUAL.update(TEXT_EXT | CSV_EXT | JSON_EXT | {".eml"})
VIDEO_EXT = {".mp4", ".m4v", ".webm"}
# Pictures that are listed and read (imgstore) but not served to the browser as media.
PICTURE_EXT = {".svg", ".tif", ".tiff", ".emf", ".wmf", ".emz", ".wmz", ".heic", ".heif"}
ODF_EXT = {".odt", ".ods", ".odp"}
MEDIA_TABLE = "docs.media (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT)"
MAX_OFFICE = 50_000_000  # the file itself, and the XML unpacked from it
DATA_EXT = CSV_EXT | JSON_EXT | SQLITE_EXT | {".parquet", ".xlsx"}
MAX_TEXT = 1_000_000
MAX_DATA = 500_000_000
CHUNK_LINES, CHUNK_CHARS = 60, 3000
FLUSH_FILES, FLUSH_CHUNKS = 1000, 4000  # documents and chunks written in one statement
MAX_TABLES = 200  # per source
UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def redact(text: str, keep_lines: bool = False) -> tuple[str, list[int]]:
    """Replace secret values. Also return the 1-based line numbers where they started.
    `keep_lines`: a replaced block leaves as many lines (as `splitlines` counts them) as it had,
    so that what follows it keeps its numbers. `redact_sql` has no such mode."""
    lines: set[int] = set()
    for pattern, _ in SECRET_PATTERNS:  # all on the original: a replaced block shifts lines
        for match in re.finditer(pattern, text, re.ASCII):  # ASCII \b and \s, like RE2
            start = match.start() + match[0].startswith("\n")
            lines.add(text.count("\n", 0, start) + 1)
    for pattern, replacement in SECRET_PATTERNS:
        def replaced(match: re.Match) -> str:
            new = match.expand(replacement)
            if not keep_lines:
                return new
            # The "." makes a break at the very end count too.
            lost = len(f"{match[0]}.".splitlines()) - len(f"{new}.".splitlines())
            if lost <= 0:
                return new
            # A break that ends the text starts no line: a last line with text must stay one.
            last = (match.end() == len(match.string)
                    and match[0].splitlines()[-1] == match[0].splitlines(keepends=True)[-1])
            return new + "\n" * lost + (" " if last else "")

        text = re.sub(pattern, replaced, text, flags=re.ASCII)
    return text, sorted(lines)


ITEM_EVERY, ITEM_CHARS = 0.35, 80  # seconds between two names of what is being read; their length


def shown_name(name: str) -> str:
    """A name fit for the progress line: secrets masked, on one line, cut."""
    name = " ".join(redact(name[:500])[0].split())
    return name if len(name) <= ITEM_CHARS else name[:ITEM_CHARS - 1] + "…"


def item_reporter(progress):
    """`show(name)`: tell a running sync which file or page is being read, at most one name each
    ITEM_EVERY seconds. A name only (no folders), secrets masked, never kept."""
    last = float("-inf")

    def show(name: str, **current) -> None:
        nonlocal last
        if progress is None or time.monotonic() - last < ITEM_EVERY:
            return
        last = time.monotonic()
        progress({"stage": "item", "name": shown_name(name), **current})

    return show


CURRENT_CHARS = 300  # of the path of the file being read, in the progress
REPORT_EVERY = 1.0  # seconds between two counts, besides every 25th file
SLOW_NAMED, SLOW_LOGGED = 3.0, 10.0  # a file that takes this long is named again; is written down
WATCH_EVERY = 0.5
# A file that yields nothing for this long is given up: a security (DRM) program or a scanner can
# hold a read for ever. After MAX_STALLS of them the sync stops, and the old warehouse stays.
READ_STALL, MAX_STALLS = 60.0, 10
# Set by `askdb sync --only/--only-changed`: {"only": set of names | None, "changed": bool}. A source outside
# it keeps the copy it has (`outside`); the warehouse is still rebuilt whole.
SCOPE: dict | None = None
# Counters of one sync (`Loader.reading_counts`, shown on the 동기화 screen):
#   listed: files found; excluded: left out by a rule, never opened; unchanged: the same stat as when
#   they were read, not opened; same_content: opened to hash after their stat moved, the same bytes,
#   not parsed again; read: new or changed, parsed; failed_retried: parsed and failed in a way that is
#   tried again next time (held by another program, ...); unreadable: could not be read and is not
#   tried again until the file or its reader changes (or 다시 시도); unreadable_known: of those, the
#   ones not opened this time; bytes_read: what was read from the files.
READING_KEYS = ("listed", "excluded", "unchanged", "same_content", "read", "failed_retried", "unreadable",
                "unreadable_known", "bytes_read")
PROBED = 50_000_000  # larger files are data that DuckDB reads once, by itself
STALLED = isolate.HUNG_READ
TOO_MANY_STALLS = ("파일 {count}개의 읽기가 멈춰 동기화를 중지했습니다 (마지막: {name}). "
                   "보안·DRM 프로그램이 askdb의 파일 읽기를 막는지 확인하세요. 이전 데이터는 그대로입니다.")


class Watch:
    """The progress of one source, told from its own thread too: the thread that reads may be
    stuck, and what is stuck must be named. `progress` is never called by two threads at once."""

    def __init__(self, progress, source: str, total: int):
        self.progress, self.source, self.total = progress, source, total
        self.lock, self.ended = threading.Lock(), threading.Event()
        self.done, self.told, self.told_at = 0, None, float("-inf")
        self.name, self.started, self.named_at, self.logged = None, 0.0, float("-inf"), False
        self.since, self.doing = 0.0, ""  # wall-clock start of the current file; what is done to it
        self.show = item_reporter(progress)
        self.thread = threading.Thread(target=self._watch, name="askdb-watch", daemon=True)

    def __enter__(self):
        self.count(0, True)
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.ended.set()
        self.thread.join(5)

    def count(self, done: int, now: bool = False) -> None:
        with self.lock:
            self.done = done
            if now or time.monotonic() - self.told_at >= REPORT_EVERY:
                self._count()

    def _count(self) -> None:
        self.told, self.told_at = self.done, time.monotonic()
        if self.progress:
            self.progress({"stage": "load", "source": self.source, "done": self.done, "total": self.total})

    def begin(self, rel: str) -> None:
        with self.lock:
            self.name = rel.replace("\\", "/")
            self.started, self.named_at, self.logged = time.monotonic(), float("-inf"), False
            self.since, self.doing = time.time(), ""
            self.show(self.name.rsplit("/", 1)[-1], **self._current())

    def step(self, doing: str) -> None:
        """What is being done to the current file: "열기" (opening, first bytes), "읽기"."""
        with self.lock:
            self.doing = doing
            if self.name and self.progress and "/" in doing and time.monotonic() - self.named_at >= REPORT_EVERY:
                self.named_at = time.monotonic()
                self.progress({"stage": "item", "name": shown_name(self.name.rsplit("/", 1)[-1]), **self._current()})

    def _current(self) -> dict:
        """The file being read, from the root of its source, and since when (ISO time): a sync
        that seems stuck shows which file holds it."""
        path = " ".join(redact(self.name[:1000])[0].split())
        return {"path": path if len(path) <= CURRENT_CHARS else "…" + path[-(CURRENT_CHARS - 1):],
                "since": dt.datetime.fromtimestamp(self.since).isoformat(timespec="seconds"),
                "step": self.doing, "source": self.source}

    def end(self) -> None:
        with self.lock:
            if self.logged:
                self._log(f"{time.monotonic() - self.started:.0f}초 걸렸습니다")
            self.name = None

    def _log(self, what: str) -> None:
        message = f"오래 걸리는 파일 {shown_name(self.name)}: {what}"
        print(message, file=sys.stderr, flush=True)
        if self.progress:
            self.progress({"stage": "log", "slow": True, "message": message})

    def _watch(self) -> None:
        while not self.ended.wait(WATCH_EVERY):
            try:
                with self.lock:
                    now = time.monotonic()
                    if self.done != self.told and now - self.told_at >= REPORT_EVERY:
                        self._count()
                    if self.name is None or now - self.started < SLOW_NAMED:
                        continue
                    if self.progress and now - self.named_at >= REPORT_EVERY:
                        self.named_at = now
                        self.progress({"stage": "item", "name": f"{shown_name(self.name.rsplit('/', 1)[-1])} "
                                                                f"({now - self.started:.0f}초)", **self._current()})
                    if not self.logged and now - self.started >= SLOW_LOGGED:
                        self.logged = True
                        self._log(f"{now - self.started:.0f}초째 읽는 중입니다")
            except Exception:  # a listener that fails must not end the watch
                traceback.print_exc()


class Stalled(Exception):
    pass


def read_within(path: Path, stall: float, keep: bool, digest=None) -> bytes | None:
    """Read a file in a thread of its own, so that a read that never returns can be left behind.
    Returns its bytes when `keep`; `digest` (a hashlib object) takes every piece. Stalled when `stall` seconds pass without one more piece; a file
    that is slow but moving is read to its end."""
    pieces, failed, finished = [], [], threading.Event()
    moved = [time.monotonic()]
    left = threading.Event()

    def read() -> None:
        try:
            with open(path, "rb") as handle:
                while not left.is_set() and (piece := handle.read(1 << 16)):
                    moved[0] = time.monotonic()
                    if digest:
                        digest.update(piece)
                    if keep:
                        pieces.append(piece)
        except BaseException as exc:
            failed.append(exc)
        finally:
            finished.set()

    threading.Thread(target=read, name="askdb-read", daemon=True).start()
    while not finished.wait(min(stall / 4, 1.0)):
        if time.monotonic() - moved[0] >= stall:
            left.set()
            raise Stalled
    if failed:
        raise failed[0]
    return b"".join(pieces) if keep else None


def _directly_in(file: Path, folder: Path) -> bool:
    """Whether `file` lies right inside `folder`, however either is spelled: a reader may hand back its
    resolved path (C:\\Users\\LONGNAME\\...) for a folder given by the short name of %TEMP%
    (C:\\Users\\LONGNA~1\\...), or /private/var for /var on a Mac."""
    if file.parent == folder:
        return True
    try:
        return file.resolve().parent == folder.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def reading(path: Path, rel: str) -> tuple[bool, bool]:
    """(whether the file is read through `read_within` before `Loader.file`, whether that wants the
    bytes as they are). Only a file read this way has a content hash, so only such a file may be
    taken over from the last build (`reuse`): not one that is never opened, nor data over PROBED."""
    ext, size = path.suffix.lower(), path.stat().st_size
    text = (ext in TEXT_EXT or path.name in {"Dockerfile", "Makefile"}
            or not ext and plain_name(rel)) and size <= MAX_TEXT
    # SQLite is keyed by the stats of the file and its journal (reuse._stamp), not by its bytes.
    other = (ext in DATA_EXT - SQLITE_EXT | OFFICE_EXT | extract.FORMATS and size <= PROBED
             or ext in mail.FORMATS and size <= mail.MAX_BYTES)
    return text or other, text


def redact_sql(expr: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        expr = f"regexp_replace({expr}, {lit(pattern)}, {lit(replacement)}, 'g')"
    return expr


def secret_sql(expr: str) -> str:
    return " OR ".join(f"regexp_matches({expr}, {lit(p)})" for p, _ in SECRET_PATTERNS)


def sensitive_column(name: str) -> bool:
    if any(word in name for word in SENSITIVE_KOREAN):
        return True
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    parts = [p for p in re.split(r"[^a-z0-9]+", split) if p]
    return (bool(SENSITIVE_SEGMENTS.intersection(parts)) or parts[-1:] == ["token"]
            or bool(SENSITIVE_PAIRS.intersection(zip(parts, parts[1:]))))


def decode_text(raw: bytes) -> tuple[str, str | None]:
    """Decode a document; the second value is a note when characters were lost."""
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", "replace"), None
    if raw.startswith(UTF16_BOMS):
        return raw.decode("utf-16"), None
    for encoding in ("utf-8", "cp949"):
        try:
            return raw.decode(encoding), None
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace"), "인코딩 불명: 일부 문자 깨짐"


def plain_name(rel: str) -> bool:
    """Whether a file without an extension may be opened to see if it is text. Dotfiles, files
    in dot-folders and names that speak of secrets are left alone."""
    name = rel.rsplit("/", 1)[-1]
    return (not any(part.startswith(".") for part in rel.split("/"))
            and name.lower() not in BARE_SECRETS and not sensitive_column(name))


def is_utf8_text(path: Path, raw: bytes | None = None) -> bool:
    raw = path.read_bytes() if raw is None else raw
    if b"\0" in raw:
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def reason_counts(rows) -> dict[str, int]:
    """(reason, how many) pairs summed per kind of reason, most frequent first. The details
    after a colon and the numbers of cells, lines or files are not part of the kind."""
    found: Counter = Counter()
    for reason, count in rows:
        found[re.sub(r"\s*\d+(?:칸|줄|개)", "", str(reason).split(":")[0]).strip()] += count
    return dict(found.most_common())


def matches(rel: str, name: str, patterns: list[str]) -> bool:
    """Case is ignored on every OS (plain `fnmatch` would do that on Windows only)."""
    rel, name = rel.lower(), name.lower()
    return any(fnmatch.fnmatchcase(rel, p.lower()) or fnmatch.fnmatchcase(name, p.lower()) for p in patterns)


def office_text(path: Path) -> str | None:
    """Plain text of a docx or pptx; None if its XML is too large to unpack."""
    docx = path.suffix.lower() == ".docx"
    with extract.open_zip(path) as archive:
        if docx:
            members = [(0, archive.getinfo("word/document.xml"))]
        else:
            members = sorted(
                (int(found[1]), info) for info in archive.infolist()
                if (found := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", info.filename)))
        if sum(info.file_size for _, info in members) > MAX_OFFICE:
            return None
        parts = []
        for number, info in members:
            xml = extract.zip_member(archive, info, MAX_OFFICE).decode("utf-8", "replace")
            if docx:
                parts.append("\n".join(office_lines(xml)))
            else:
                parts.append("\n".join([f"## 슬라이드 {number}",
                                        *(line for line in office_lines(xml) if line)]))
    return "\n".join(parts)[:MAX_TEXT]


def sheet_table(title: str, columns: list[str], rows: Path, count: int, raw_table: str | None,
                last_row: int) -> dict:
    """A sheet of a workbook as a docs.tables entry: its header and its first rows (the whole sheet is the
    raw table)."""
    from . import tablex

    kept = []
    try:
        with rows.open(encoding="utf-8") as handle:
            for line in handle:
                if len(kept) >= tablex.MAX_ROWS:
                    break
                record = json.loads(line)
                kept.append(["" if record.get(c) is None else str(record.get(c)) for c in columns])
    except (OSError, ValueError):
        pass
    last = _column_name(max(len(columns), 1))
    return {"origin": "sheet", "kind": "table", "locator": f"{title} · A1:{last}{last_row}", "page": None,
            "caption": "", "heading": title, "header": columns, "rows": kept, "n_rows": count, "n_cols": len(columns),
            "truncated": count > len(kept), "raw_table": raw_table}


def _column_name(n: int) -> str:
    name = ""
    while n:
        n, left = divmod(n - 1, 26)
        name = chr(65 + left) + name
    return name


def walk(root: Path, exclude: list[str], unreadable: list | None = None):
    """(path, relative path, why not to load it or None). Links are not followed; folders that
    cannot be listed are added to `unreadable` as (relative path, reason)."""
    def failed(exc: OSError) -> None:
        if unreadable is not None:
            folder = Path(exc.filename) if exc.filename else root
            unreadable.append((f"{folder.relative_to(root).as_posix()}/", f"폴더를 읽을 수 없음: {exc.strerror}"))

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not d.lower().startswith(".git")
                         and not osdep.is_link(Path(folder) / d))
        for name in sorted(files):
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if osdep.is_link(path):
                continue
            try:
                if not path.is_file():
                    continue
            except OSError as exc:  # a folder that can be listed but not entered
                yield path, rel, osdep.describe(exc, path)
                continue
            if any(fnmatch.fnmatchcase(name.lower(), p) for p in SECRET_FILES):
                yield path, rel, "secret"
            elif matches(rel, name, exclude):
                yield path, rel, "excluded"
            elif osdep.online_only(path):
                yield path, rel, isolate.CLOUD_ONLY
            else:
                yield path, rel, None


def split_document(body: str, *, wrap_after: int | None = None) -> tuple[int, bool, list[int], list[tuple[int, int, str]]]:
    """(lines, whether it holds a private key, the redacted line numbers, the chunks as (first line,
    last line, redacted text)) of one document: every document is cut the same way."""
    lines = body.splitlines()
    count, has_key = len(lines), "BEGIN " in body and "PRIVATE KEY" in body
    body, redacted = redact(body, keep_lines=True)
    lines = body.splitlines()
    # Outlook can flatten a long HTML reply into one line. Reflow only the body,
    # after masking, keeping the fixed header positions and whole tokens intact.
    if wrap_after is not None and any(len(line) > CHUNK_CHARS for line in lines[wrap_after:]):
        wrap = textwrap.TextWrapper(width=CHUNK_CHARS, break_long_words=False, break_on_hyphens=False,
                                    expand_tabs=False, replace_whitespace=False)
        marked, redacted = set(redacted), []
        original, lines = lines, []
        for number, line in enumerate(original, 1):
            if number in marked:
                redacted.append(len(lines) + 1)
            if number > wrap_after and len(line) > CHUNK_CHARS:
                lines.extend(wrap.wrap(line) or [""])
            else:
                lines.append(line)
        count = len(lines)
    pieces: list[tuple[int, int, str]] = []
    start = 0
    while start < len(lines):
        end, size = start, 0
        while end < len(lines) and end - start < CHUNK_LINES and size < CHUNK_CHARS:
            size += len(lines[end]) + 1
            end += 1
        content = "\n".join(lines[start:end])[:CHUNK_CHARS * 2]
        if content.strip():
            pieces.append((start + 1, end, content))
        start = end
    return count, has_key, redacted, pieces


def jsonable(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes>"
    return str(value)


def insert_rows(con, table: str, kinds: tuple, rows: list) -> None:
    """All rows in one statement: a statement a row takes seconds with tens of thousands."""
    if rows:
        columns = ", ".join(f"unnest(?::{kind}[])" for kind in kinds)
        con.execute(f"INSERT INTO {table} SELECT {columns}", [list(c) for c in zip(*rows)])


class Loader:
    def __init__(self, con: duckdb.DuckDBPyConnection, tmp: Path):
        self.con, self.tmp = con, tmp
        self.tables: list[dict] = []
        self.skipped: list[dict] = []
        self.names: set[str] = set()
        self.chunk_id = 0
        self.options: dict[str, dict] = {}  # source name -> its project.yaml entry
        self.failed_sources: list[str] = []
        self.retained_sources: set[str] = set()
        self.stalls = 0  # files whose reading was given up
        self.cache = None  # reuse.Cache of a full build
        self.mails: list[tuple[str, dict]] = []  # (source, row of its mail list)
        self.batch = False  # documents are written many at a time (`flush`)
        self.waiting: list[tuple] = []  # (docs.files row, docs.chunks rows) not written yet
        self.waiting_chunks = 0
        self.document: tuple | None = None  # the docs.files row of the last document
        self.ledger: list[tuple] = []  # (source, path, bytes, mtime_ns) of every file of a bundle
        self.repo_published: dict[str, dict] = {}  # repository snapshots this build took in (repo_publish.load)
        # Office, PDF, Hancom and mail files are parsed through this (isolate.Reader); the default
        # reads in this process. `checked`: the file whose header the reader judged already.
        self.reading = isolate.Reader(READ_STALL, isolated=False)
        self.checked: Path | None = None
        self.memory: isolate.Memory | None = None  # files known to be unreadable
        self.produced = 0  # documents, tables and media made: whether a file was read
        self.sync_rows: list[tuple[str, str, str, str]] = []
        self.files_total = self.files_read = 0
        self.unread: Counter = Counter()  # kinds of reasons of the files that were not read
        # What this sync did with each listed file (READING_KEYS), and the bytes it read from them.
        self.reading_counts: Counter = Counter({key: 0 for key in READING_KEYS})
        self.frozen: set[str] = set()  # sources outside the scope of this sync: their mail is read from the store
        self.preread: dict = {}
        self.text_reads: dict = {}  # bounded reads of new text from this source only
        self.outlook_notes: list[str] = []
        self.mailbox_dir: Path | None = None  # where the stores of Outlook data files are (mailbox.py)
        self.mailbox_keys: set[str] = set()  # the stores this build read
        self.mailbox_tokens: dict[tuple[str, str], object] = {}  # what changes whenever a store does
        self.mailbox_failures: dict[str, str] = {}
        self.report = None  # progress events of the file being read, from the thread that reads
        self.specs: Path | None = None  # where the parses of PDFs are kept (specstore)
        self.side: dict | None = None  # side-table rows of the last document (specstore)
        self.images: imgstore.Store | None = None  # the pictures of this build (imgstore)
        self.doc_tables: doctables.Store | None = None  # the tables inside documents (doctables)
        self.extract_key = None  # 설정 › 그림과 표: part of every file's reuse key

    def name(self, *parts: str) -> str:
        base = "__".join(slug(p) for p in parts if p)
        candidate, n = base, 2
        while candidate in self.names:
            candidate, n = f"{base}_{n}", n + 1
        self.names.add(candidate)
        return candidate

    def full(self, source: str, origin: str) -> bool:
        """True (and recorded) once a source has as many tables as it is allowed."""
        limit = self.options.get(source, {}).get("max_tables")
        limit = MAX_TABLES if limit is None else limit  # a bare `max_tables:` means the default
        if sum(t["source"] == source for t in self.tables) < limit:
            return False
        self.skipped.append({"source": source, "path": origin,
                             "reason": f"테이블 수 제한 초과(max_tables={limit})"})
        return True

    def register(self, table: str, source: str, origin: str) -> None:
        options = self.options.get(source, {})
        keep, drop = options.get("keep_columns") or [], options.get("drop_columns") or []
        columns = self.con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema='raw' AND table_name=? AND table_catalog = current_database() "
            "ORDER BY ordinal_position", [table]).fetchall()  # not the old warehouse a build reuses from
        dropped: dict[str, str] = {}
        for column, _ in columns:
            names = (column.lower(), f"{table}.{column}".lower())

            def listed(patterns):
                return any(fnmatch.fnmatch(n, p.lower()) for p in patterns for n in names)

            if sensitive_column(column) and not listed(keep):
                dropped[column] = "민감 컬럼 제외"
            elif listed(drop):
                dropped[column] = "drop_columns 로 제외"
        self.scrub(table, source, origin,
                   [(c, t) for c, t in columns if c not in dropped], dropped)
        for column, reason in dropped.items():
            self.skipped.append({"source": source, "path": f"{origin}:{column}", "reason": reason})
        if len(dropped) == len(columns):  # DuckDB cannot drop a table's last column
            self.con.execute(f"DROP TABLE raw.{q(table)}")
            return
        for column in dropped:
            self.con.execute(f"ALTER TABLE raw.{q(table)} DROP COLUMN {q(column)}")
        self.tables.append({"table": table, "source": source, "origin": origin})
        self.produced += 1

    def scrub(self, table: str, source: str, origin: str, columns: list, dropped: dict) -> None:
        """Redact secret values in text cells; mark nested columns holding one as dropped."""
        checks = []
        for column, data_type in columns:
            if data_type.endswith("]") or not data_type.startswith(PLAIN_TYPES):
                expr = q(column) if data_type == "VARCHAR" else f"{q(column)}::VARCHAR"
                checks.append((column, data_type, secret_sql(expr)))
        if not checks:
            return
        counts = self.con.execute(
            "SELECT " + ", ".join(f"count(*) FILTER (WHERE {match})" for _, _, match in checks)
            + f" FROM raw.{q(table)}").fetchone()
        for (column, data_type, match), hits in zip(checks, counts):
            if not hits:
                continue
            if data_type != "VARCHAR":
                dropped[column] = "비밀값 포함 중첩 컬럼 제외"
                continue
            self.con.execute(f"UPDATE raw.{q(table)} SET {q(column)} = {redact_sql(q(column))} "
                             f"WHERE {match}")
            self.skipped.append({"source": source, "path": f"{origin}:{column}",
                                 "reason": f"비밀값 가림 {hits}칸"})

    def from_query(self, table: str, source: str, origin: str, select: str, retry=None,
                   limited: bool = True) -> None:
        """`retry` may return a second SELECT to try; the first error is the one reported."""
        if limited and self.full(source, origin):
            return
        try:
            self.con.execute(f"CREATE TABLE raw.{q(table)} AS {select}")
        except duckdb.Error as exc:
            again = retry() if retry else None
            try:
                if again is None:
                    raise exc
                self.con.execute(f"CREATE TABLE raw.{q(table)} AS {again}")
            except duckdb.Error:
                self.skipped.append({"source": source, "path": origin,
                                     "reason": f"{isolate.FAILED}: {str(exc).splitlines()[0][:200]}"})
                return
        try:
            self.register(table, source, origin)
        except Exception:
            self.con.execute(f"DROP TABLE IF EXISTS raw.{q(table)}")  # never leave it unscrubbed
            raise

    def transcode(self, path: Path) -> Path | None:
        """A UTF-8 copy of a UTF-16 or CP949 file; None if it is neither."""
        with path.open("rb") as handle:
            if handle.read(2) in UTF16_BOMS:
                encoding = "utf-16"
            else:
                handle.seek(0)
                decoder = codecs.getincrementaldecoder("utf-8")()
                try:
                    while chunk := handle.read(1 << 20):
                        decoder.decode(chunk)
                    decoder.decode(b"", True)
                    return None  # valid UTF-8: the encoding is not the problem
                except UnicodeDecodeError:
                    encoding = "cp949"
        out = self.tmp / "transcoded.csv"
        try:
            with open(path, encoding=encoding, newline="") as src, \
                    out.open("w", encoding="utf-8", newline="") as dst:
                shutil.copyfileobj(src, dst)
        except UnicodeError:
            return None
        return out

    def csv(self, table: str, source: str, path: Path, rel: str) -> None:
        def select(file: Path) -> str:
            return f"SELECT * FROM read_csv({lit(str(file))}, header=true, sample_size=-1)"

        def retry() -> str | None:
            copy = self.transcode(path)
            return None if copy is None else select(copy)

        self.from_query(table, source, rel, select(path), retry)

    def from_rows(self, table: str, source: str, origin: str, columns: list[str], rows,
                  limited: bool = True) -> None:
        if limited and self.full(source, origin):
            return
        path = self.tmp / "rows.ndjson"
        count = 0
        with path.open("w", encoding="utf-8", newline="\n") as out:
            for row in rows:
                out.write(json.dumps(dict(zip(columns, row)), ensure_ascii=False,
                                     default=jsonable) + "\n")
                count += 1
        self.from_ndjson(table, source, origin, columns, path, count, limited)

    def from_ndjson(self, table: str, source: str, origin: str, columns: list[str], path: Path, count: int,
                    limited: bool = True) -> None:
        """A table of the `count` rows in an NDJSON file; columns of text when there is none."""
        if count:
            self.from_query(table, source, origin,
                            f"SELECT * FROM read_json({lit(str(path))}, format='newline_delimited', "
                            "sample_size=-1, maximum_object_size=33554432)", limited=limited)
        elif not (limited and self.full(source, origin)):
            body = ", ".join(f"{q(c)} VARCHAR" for c in columns)
            self.con.execute(f"CREATE TABLE raw.{q(table)} ({body})")
            self.register(table, source, origin)

    def sqlite(self, source: str, path: Path, rel: str, stem: str) -> None:
        lite = sqlite3.connect(osdep.sqlite_uri(path), uri=True)
        lite.text_factory = lambda b: b.decode("utf-8", "replace")
        try:
            names = [r[0] for r in lite.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            for original in names:
                cursor = lite.execute(f"SELECT * FROM {q(original)}")
                columns = [d[0] for d in cursor.description]
                self.from_rows(self.name(source, stem, original), source,
                               f"{rel}#{original}", columns, cursor)
        finally:
            lite.close()

    def xlsx(self, source: str, path: Path, rel: str, stem: str) -> None:
        """Every sheet with a header row is a table. The workbook is read by the worker
        (isolate.xlsx_sheets), which leaves the rows of each sheet in a file of `tmp`."""
        from . import doctables

        size = path.stat().st_size
        sheets = self.reading.parse("xlsx", path, size, self.tmp, self.parse_base(source))
        try:
            found, visible = [], []
            for title, columns, rows, count, last_row, shown, digest in sheets:
                table = self.name(source, stem, title)
                self.from_ndjson(table, source, f"{rel}#{title}", columns, Path(rows), count)
                if self.doc_tables is not None:
                    visible.append(shown)
                    found.append(sheet_table(title, columns, Path(rows), count,
                                             table if any(t["table"] == table for t in self.tables) else None, last_row))
            if self.doc_tables is not None:
                self.doc_tables.add(source, rel, found)
                # The searchable #tables chunks have no source lines. Wiki citations need a
                # document with its own line numbers. Use the same redacted, bounded preview.
                blocks, remaining = [], MAX_TEXT
                for shown, preview in zip(visible, self.doc_tables.found[source, rel]):
                    if not shown:
                        continue
                    for _, content in doctables.render(preview, Path(rel).name):
                        remaining -= len(content) + 2
                        if remaining < 0:
                            blocks.append("(이후 표는 미리보기 한도를 초과했습니다.)")
                            break
                        blocks.append(content)
                    if remaining < 0:
                        break
                if blocks:
                    self.store_document(source, rel, ".xlsx", None, "\n\n".join(blocks), (size, digest))
        finally:
            for _, _, rows, *_ in sheets:
                Path(rows).unlink(missing_ok=True)
        self.embedded_pictures(source, path, rel)  # only after the workbook opened: never out of a locked one

    def text(self, source: str, path: Path, rel: str, raw: bytes | None = None) -> None:
        raw = path.read_bytes() if raw is None else raw
        if b"\0" in raw[:4096] and not raw.startswith(UTF16_BOMS):  # UTF-16 is full of NULs
            self.skipped.append({"source": source, "path": rel, "reason": "바이너리"})
            return
        ext = path.suffix.lower()
        if ext in HTML_EXT:
            from . import website  # it imports this module

            if self.converted_page(source, path, rel, raw):
                return
            body, note = website._decode(raw, None)
            head = body[:200_000]
            if PAGE_TAG.search(head) and not TEMPLATE.search(head):
                self.web_page(source, rel, raw, body.replace("\0", ""), note, path)
                return
        body, note = decode_text(raw)
        if note:
            self.skipped.append({"source": source, "path": rel, "reason": note})
        self.store_document(source, rel, ext, raw, body)

    def converted_page(self, source: str, path: Path, rel: str, raw: bytes) -> bool:
        """A local page a PDF converter wrote (htmlpdf: pdf2htmlEX, poppler, Acrobat, Word ...): read like
        the PDF, by its sections, and its pictures listed (imgstore). The converted copy of a PDF beside it
        of the same name is not indexed a second time: the PDF is. False: an ordinary page."""
        from . import htmlpdf

        if not htmlpdf.sniff(raw[:300_000]):
            return False
        twin = next((p for p in (path.with_suffix(".pdf"), path.with_suffix(".PDF")) if p.is_file()), None)
        sink = htmlpdf.DirSink(self.tmp / "htmlpdf")
        try:
            result = htmlpdf.read(path, path.parent, sink=sink, indexed=twin is None)
        except Exception as exc:  # the page is then read as an ordinary one
            self.skipped.append({"source": source, "path": rel, "reason": f"변환 HTML 읽기 실패: {type(exc).__name__}"})
            return False
        if result is None:
            return False
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in result.notes]
        if twin is not None:
            self.skipped.append({"source": source, "path": rel,
                                 "reason": f"{twin.name} 의 변환본이라 글은 PDF에서 한 번만 색인했습니다"})
        elif result.parsed is not None and result.parsed.lines:
            self.store_document(source, rel, path.suffix.lower(), raw, "\n".join(result.parsed.lines),
                                parsed=result.parsed)
        elif result.verdict is None:
            return False
        else:  # the text is a picture, a glyph-mapped font or garbage: said so, not indexed
            self.skipped.append({"source": source, "path": rel, "reason": result.verdict.message[:250]})
        if self.images is not None:
            for use in result.uses:
                if use.sha and use.sha in sink.ext:
                    self.images.add(sink.folder / f"{use.sha}.{sink.ext[use.sha]}",
                                    {"source": source, "path": rel, "origin": "html", "page": use.page,
                                     "label": use.label, "caption": use.caption})
        return True

    def web_page(self, source: str, rel: str, raw: bytes, html: str, note: str | None, path: Path | None = None) -> None:
        """A local .html page: its main text (scripts, styles and menus left out) as the document,
        each well-formed table also as a table, as the site collector stores them, and its pictures
        listed (imgstore): base64 ones and files beside it inside the registered folder, never remote."""
        from . import website

        doc = website.extract(html, "")
        if note:
            self.skipped.append({"source": source, "path": rel, "reason": note})
        body = f"# {doc.title}\n\n{doc.text}" if doc.title else doc.text
        self.store_document(source, rel, Path(rel).suffix.lower(), raw, body)
        stem = rel.rsplit(".", 1)[0]
        for k, rows in enumerate(doc.tables, 1):
            columns: list[str] = []
            for i, cell in enumerate(rows[0]):
                columns.append(cell if cell not in columns else f"{cell}_{i + 1}")
            self.from_rows(self.name(source, stem, f"t{k}"), source, f"{rel}#t{k}", columns, rows[1:])
        if self.doc_tables is not None:
            from . import tablex

            notes: list[str] = []
            try:
                self.doc_tables.add(source, rel, tablex.html_tables(html, notes))
            except Exception as exc:  # the text of the page is already stored
                notes.append(f"표 목록 실패: {type(exc).__name__}")
            self.skipped += [{"source": source, "path": rel, "reason": n} for n in notes[:1]]
        if path is not None and self.images is not None:
            self.page_pictures(source, path, rel)

    def page_pictures(self, source: str, path: Path, rel: str) -> None:
        from . import htmlpdf

        root = path
        for _ in Path(rel).parts:
            root = root.parent
        sink = htmlpdf.DirSink(self.tmp / "htmlpage")
        try:
            uses = htmlpdf.page_pictures(path, root, sink)
        except Exception as exc:  # the text of the page is already stored
            self.skipped.append({"source": source, "path": rel, "reason": f"그림 목록 실패: {type(exc).__name__}"})
            return
        remote = 0
        for use in uses:
            if use.sha and use.sha in sink.ext:
                self.images.add(sink.folder / f"{use.sha}.{sink.ext[use.sha]}",
                                {"source": source, "path": rel, "origin": "html", "label": use.label,
                                 "caption": use.caption})
            elif use.why == "remote":
                remote += 1
        if remote:
            self.skipped.append({"source": source, "path": rel,
                                 "reason": f"인터넷 주소의 그림 {remote}개는 가져오지 않았습니다"})

    def parse_base(self, source: str) -> float | None:
        """`read_timeout` of the source: seconds a document may take to parse before it is given up."""
        value = self.options.get(source, {}).get("read_timeout")
        return float(value) if isinstance(value, (int, float)) and value > 0 else None

    def office(self, source: str, path: Path, rel: str) -> None:
        try:
            body, size, sha = self.reading.parse("office", path, path.stat().st_size, None, self.parse_base(source))
        except extract.Unreadable as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            return
        if body is None:
            self.skipped.append({"source": source, "path": rel, "reason": "압축 해제 크기 초과"})
            return
        self.store_document(source, rel, path.suffix.lower(), None, body, (size, sha))
        self.embedded_pictures(source, path, rel)

    def extracted(self, source: str, path: Path, rel: str) -> None:
        """A PDF or Hancom file: stored as a document, or listed with the reason it cannot be. A PDF
        whose structure is found is stored by its sections (specstore); any other the old way."""
        if path.suffix.lower() == ".pdf":
            # Chat attachments also isolate the first (structural) PDF pass, which precedes plain text.
            if source == "attachments" and self.options.get(source, {}).get("type") == "files":
                parsed, notes, size, sha = self.reading.parse("pdf_structure", path, path.stat().st_size,
                                                              self.specs, self.parse_base(source))
                raw, measured = None, (size, sha)
            else:
                raw, measured = path.read_bytes(), None
                parsed, notes = specstore.structure(self.specs, raw, path)
            self.skipped += [{"source": source, "path": rel, "reason": note} for note in notes]
            if parsed:
                self.skipped += [{"source": source, "path": rel, "reason": note} for note in parsed.notes]
                self.store_document(source, rel, ".pdf", raw, "\n".join(parsed.lines), measured, parsed=parsed)
                self.embedded_pictures(source, path, rel, len(parsed.pages))
                return
        try:
            body, notes, size, sha = self.reading.parse("document", path, path.stat().st_size, None,
                                                        self.parse_base(source))
        except extract.Unreadable as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            if path.suffix.lower() == ".pdf" and str(exc) != extract.LOCKED_PDF:  # a scan: no text, still pictures
                self.embedded_pictures(source, path, rel, quiet=True)  # the reason above stays the file's
            return
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in notes]
        self.store_document(source, rel, path.suffix.lower(), None, body, (size, sha))
        if path.suffix.lower() in (".pdf", ".hwpx"):
            self.embedded_pictures(source, path, rel)

    def picture(self, source: str, path: Path, rel: str) -> None:
        """List a picture file (imgstore, L0); words are read when the sync ends."""
        if self.images is not None:
            try:
                place = Path(rel)
                caption = " / ".join(p for p in (place.parent.as_posix() if place.parent.name else "",
                                                  re.sub(r"[_\-.]+", " ", place.stem).strip()) if p)
                added = self.images.add_file(path, {"source": source, "path": rel, "origin": "file", "caption": caption})
                if added.status == "skipped" and path.suffix.lower() in (".heic", ".heif"):
                    self.skipped.append({"source": source, "path": rel,
                                         "reason": "HEIC 그림은 이 PC에 읽을 도구가 없어 목록만 남겼습니다"})
            except Exception as exc:  # a picture must never stop a sync
                self.skipped.append({"source": source, "path": rel, "reason": f"그림 목록 실패: {type(exc).__name__}"})

    def embedded_pictures(self, source: str, path: Path, rel: str, pages: int | None = None,
                          quiet: bool = False) -> None:
        """The pictures (imgstore, L0) and tables (doctables) inside a PDF / Office / ODF / HWPX file, taken out by
        the isolate worker. Called only after the document itself was read: a locked or protected file gives
        none. `quiet`: a scan whose own reason is already noted."""
        if self.images is None and self.doc_tables is None:
            return
        if self.images is not None and pages:
            self.images.set_pages(source, rel, pages)
        folder = self.tmp / "embedded"
        shutil.rmtree(folder, ignore_errors=True)
        try:
            found = self.reading.parse("embedded", path, path.stat().st_size, folder, self.parse_base(source))
        except Exception as exc:  # the text of the document is already stored
            if not quiet:
                reason = str(exc) if isinstance(exc, extract.Unreadable) else type(exc).__name__
                self.skipped.append({"source": source, "path": rel, "reason": f"그림·표 목록 실패: {reason}"[:250]})
            shutil.rmtree(folder, ignore_errors=True)
            return
        try:
            if self.images is not None:
                for item in found.get("pictures", []):
                    file = Path(item.get("file") or "")
                    if not _directly_in(file, folder) or not file.is_file():
                        continue
                    self.images.add(file, {"source": source, "path": rel, "origin": item.get("origin") or "office",
                                           "page": item.get("page"), "label": item.get("label"),
                                           "caption": item.get("caption")})
                if path.suffix.lower() == ".pdf":
                    self.images.attach_figures(source, rel, (self.side or {}).get("docs.figures", []))
            if self.doc_tables is not None:
                self.doc_tables.add(source, rel, found.get("tables") or [])
            if not quiet:
                self.skipped += [{"source": source, "path": rel, "reason": note} for note in found.get("notes", [])[:2]]
        except Exception as exc:
            if not quiet:
                self.skipped.append({"source": source, "path": rel, "reason": f"그림·표 목록 실패: {type(exc).__name__}"})
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def mail(self, source: str, path: Path, rel: str) -> None:
        """A .msg or .eml: a document and one row of the mail list. The file is never held whole."""
        folder = None
        if self.images is not None:
            folder = self.tmp / "mailpics"
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True, exist_ok=True)
        pictures: list[dict] = []
        try:
            got = self.reading.parse("mail", path, path.stat().st_size, folder, self.parse_base(source))
        except extract.Unreadable as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            return
        if len(got) == 6:
            row, body, notes, pictures, size, sha = got
        else:
            row, body, notes, size, sha = got
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in notes]
        self.store_document(source, rel, path.suffix.lower(), None, body, (size, sha))
        self.mails.append((source, {"path": rel, **row}))
        for item in pictures[:mail.MAX_PICTURES]:
            file = Path(item.get("file") or "")
            if folder is not None and _directly_in(file, folder) and file.is_file():
                self.images.add(file, {"source": source, "path": rel, "origin": "mail",
                                       "label": str(item.get("name") or "")[:200] or None,
                                       "caption": str(item.get("caption") or "")[:300] or None})
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    def frozen_result(self, source: str, rel: str) -> dict | None:
        """What `mailbox.sync` would answer for a source outside the scope of this sync: its store as it
        is, without opening the data file or Outlook. None when there is no store yet (it is read then)."""
        from . import mailbox

        store, summary = mailbox.store_paths(self.mailbox_dir, source, rel)
        if not store.is_file():
            return None
        saved = mailbox.summary_of(summary) or {}
        return {"load": True, "notes": [], "token": saved.get("generation"), "summary": saved}

    def mailbox(self, source: str, path: Path, rel: str) -> None:
        """An Outlook data file registered by itself: its store is brought up to date (only what
        changed is read) and copied in."""
        from . import mailbox

        if self.mailbox_dir is None:
            self.skipped.append({"source": source, "path": rel, "reason": mail.ARCHIVE_REASON})
            return
        options = self.options.get(source, {})
        kinds = options.get("outlook_items") or mailbox.DEFAULT_KINDS
        frozen = self.frozen_result(source, rel) if source in self.frozen else None
        # mail_scope: folders and period picked for a big file; mail_copy: an explicit snapshot (small files only)
        ready = frozen or self.preread.pop((source, rel), None)
        if isinstance(ready, Exception):
            raise ready
        result = ready or mailbox.sync(
                              self.mailbox_dir, source, rel, path, kinds, self.report,
                              scope=options.get("mail_scope"), copy=options.get("mail_copy") is True)
        self.mailbox_keys.add(mailbox.key_of(source, rel))
        self.mailbox_tokens[source, rel] = result["token"]
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in result["notes"]]
        self.mailbox_status(source, result["summary"])
        if result["load"]:
            mailbox.load(self.con, self, source, rel, mailbox.store_paths(self.mailbox_dir, source, rel)[0])

    def mailbox_status(self, source: str, summary: dict) -> None:
        if summary.get("state") in ("locked", "denied", "refused", "failed"):
            self.mailbox_failures[source] = summary.get("reason") or "메일을 읽지 못했습니다."

    def outlook_live(self, source: str, entry: dict, ready=None) -> None:
        """Mail read through the running classic Outlook (outlook_live.py): the same store as a data
        file, copied in the same way. Without consent or off Windows nothing is run and nothing kept."""
        from . import mailbox, outlook_live

        rel = outlook_live.source_rel(entry)
        if self.mailbox_dir is None:
            self.skipped.append({"source": source, "path": rel, "reason": mail.ARCHIVE_REASON})
            return
        try:
            if isinstance(ready, Exception):
                raise ready
            result = ready or (self.frozen_result(source, rel) if source in self.frozen else None) or outlook_live.sync(
                self.mailbox_dir, source, entry, self.report, read_attachment=outlook_live.reader_of(self.reading, self.tmp))
        except outlook_live.Refused as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            self.mailbox_failures[source] = str(exc)
            return
        self.mailbox_keys.add(mailbox.key_of(source, rel))
        self.mailbox_tokens[source, rel] = result["token"]
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in result["notes"]]
        self.mailbox_status(source, result["summary"])
        if self.cache is not None:  # the store says when it changed, as for a data file
            self.cache.expected += 1
            self.cache.inert.append((source, rel, 0, result["token"] if result["token"] is not None else ""))
        if result["load"]:
            mailbox.load(self.con, self, source, rel, mailbox.store_paths(self.mailbox_dir, source, rel)[0])

    def store_document(self, source: str, rel: str, ext: str, raw: bytes | None, body: str,
                       measured: tuple[int, str] | None = None, parsed=None) -> None:
        """Record the original file, then index its redacted text in chunks. One transaction: a
        commit for every row cost several milliseconds each on Windows, and a document that fails
        leaves nothing behind. `measured`: (bytes, sha256) of a file too large to be `raw`."""
        size, sha = measured or (len(raw), hashlib.sha256(raw).hexdigest())
        self.produced += 1
        if self.batch:
            chunk_id = self.chunk_id
            try:
                document, chunks = self._document(source, rel, ext, size, sha, body, parsed)
            except BaseException:
                self.chunk_id = chunk_id
                raise
            self.document = document
            self.waiting.append((document, chunks, self.side))
            self.waiting_chunks += len(chunks)
            if len(self.waiting) >= FLUSH_FILES or self.waiting_chunks >= FLUSH_CHUNKS:
                self.flush()
            return
        self.con.execute("BEGIN")
        try:
            self._insert_document(source, rel, ext, size, sha, body, parsed)
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    def _insert_document(self, source: str, rel: str, ext: str, size: int, sha: str, body: str,
                         parsed=None) -> None:
        document, chunks = self._document(source, rel, ext, size, sha, body, parsed)
        self.con.execute("INSERT INTO docs.files VALUES (?,?,?,?,?,?,?)", list(document))
        for chunk in chunks:
            self.con.execute("INSERT INTO docs.chunks VALUES (?,?,?,?,?,?)", list(chunk))
        if self.side:
            specstore.insert(self.con, self.side)

    def flush(self) -> None:
        """Write the documents that wait, in one statement a table. When that fails, one document
        at a time, so that only the one that cannot be written is left out."""
        waiting, self.waiting, self.waiting_chunks = self.waiting, [], 0
        if not waiting:
            return

        def write(part: list) -> None:
            self.con.execute("BEGIN")
            try:
                insert_rows(self.con, "docs.files", ("VARCHAR",) * 3 + ("BIGINT", "BIGINT", "VARCHAR", "BOOLEAN"),
                            [document for document, *_ in part])
                insert_rows(self.con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"),
                            [chunk for _, chunks, *_ in part for chunk in chunks])
                for *_, side in part:
                    if side:
                        specstore.insert(self.con, side)
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

        try:
            write(waiting)
        except Exception:
            for one in waiting:
                try:
                    write([one])
                except Exception as exc:
                    self.skipped.append({"source": one[0][0], "path": one[0][1], "reason": str(exc)[:250]})
                    if self.cache:
                        self.cache.expected += 1  # not complete: build again the next time

    def _document(self, source: str, rel: str, ext: str, size: int, sha: str, body: str,
                  parsed=None) -> tuple[tuple, list[tuple]]:
        """The rows of one document; the chunks take the next numbers. With `parsed` (a PDF's
        structure) the chunks follow its sections and `self.side` holds the rows of the side tables."""
        self.side = None
        lines, has_key, redacted, pieces = split_document(body)
        document = (source, rel, ext, size, lines, sha, has_key)
        if redacted:
            self.skipped.append({"source": source, "path": f"{rel}:{','.join(map(str, redacted[:20]))}",
                                 "reason": f"비밀값 가림 {len(redacted)}줄"})
        if parsed is not None and lines == len(parsed.lines):
            # The same redaction split_document made: a replaced block keeps its line count.
            clean = redact(body, keep_lines=True)[0].splitlines()
            if len(clean) == len(parsed.lines):
                chunks, self.side = specstore.build(parsed, clean, source, rel, self.chunk_id, CHUNK_CHARS, CHUNK_LINES)
                self.chunk_id += len(chunks)
                return document, chunks
        chunks: list[tuple] = []
        for start, end, content in pieces:
            self.chunk_id += 1
            chunks.append((self.chunk_id, source, rel, start, end, content))
        return document, chunks

    def file(self, source: str, path: Path, rel: str, ambiguous: set[str], raw: bytes | None = None) -> None:
        """`raw`: the bytes of a text file that are already read."""
        ext, size = path.suffix.lower(), path.stat().st_size
        stem = rel.rsplit(".", 1)[0]
        if slug(stem) in ambiguous:  # several data files share the name: keep the extension
            stem = rel
        if ext in CSV_EXT | JSON_EXT | {".parquet"} and set("*?[") & set(str(path)) and size <= MAX_DATA:
            # DuckDB reads such a path as a glob pattern; load a plainly named copy.
            plain = self.tmp / f"input{ext}"
            shutil.copyfile(path, plain)
            path = plain
        checked = self.checked is not None and self.checked == path
        locked = None if ext in mail.ARCHIVES or checked else extract.locked(path, ext, raw)
        if locked:
            self.skipped.append({"source": source, "path": rel, "reason": locked})
        elif ext in mail.ARCHIVES:
            if self.options.get(source, {}).get("file") == rel:
                self.mailbox(source, path, rel)
            else:
                self.skipped.append({"source": source, "path": rel, "reason": mail.ARCHIVE_REASON})
        elif ext in mail.FORMATS:
            self.mail(source, path, rel)
        elif (ext in DATA_EXT and size > MAX_DATA) or (ext in extract.FORMATS | OFFICE_EXT and size > MAX_OFFICE):
            limit = MAX_DATA if ext in DATA_EXT else MAX_OFFICE
            self.skipped.append({"source": source, "path": rel,
                                 "reason": f"{isolate.TOO_BIG}: {size / 1e6:,.1f}MB (한도 {limit / 1e6:,.1f}MB)"})
        elif ext in CSV_EXT:
            self.csv(self.name(source, stem), source, path, rel)
        elif ext == ".parquet":
            self.from_query(self.name(source, stem), source, rel,
                            f"SELECT * FROM read_parquet({lit(str(path))})")
        elif ext in JSON_EXT and self.looks_tabular(path):
            self.from_query(self.name(source, stem), source, rel,
                            f"SELECT * FROM read_json_auto({lit(str(path))}, sample_size=-1)")
        elif ext in SQLITE_EXT:
            self.sqlite(source, path, rel, stem)
        elif ext == ".xlsx":
            self.xlsx(source, path, rel, stem)
        elif ext in MEDIA_EXT:
            self.con.execute("INSERT INTO docs.media VALUES (?,?,?,?)", [source, rel, ext, size])
            self.produced += 1
            if ext not in VIDEO_EXT:
                self.picture(source, path, rel)
        elif ext in OFFICE_EXT and size <= MAX_OFFICE:
            self.office(source, path, rel)
        elif ext in PICTURE_EXT:
            self.picture(source, path, rel)
        elif ext in ODF_EXT and size <= MAX_OFFICE:
            self.skipped.append({"source": source, "path": rel, "reason": "글은 읽지 않는 형식입니다. 그림만 목록에 넣었습니다"})
            self.embedded_pictures(source, path, rel)
        elif ext in extract.FORMATS:
            self.extracted(source, path, rel)
        elif (ext in TEXT_EXT | JSON_EXT or path.name in {"Dockerfile", "Makefile"}) and size <= MAX_TEXT:
            self.text(source, path, rel, raw)
        elif not ext and size <= MAX_TEXT and plain_name(rel) and is_utf8_text(path, raw):
            self.text(source, path, rel, raw)
        else:
            self.skipped.append({"source": source, "path": rel, "reason": "지원하지 않는 형식 또는 크기"})

    @staticmethod
    def looks_tabular(path: Path) -> bool:
        """An array of objects or JSON lines is data; a settings object is a document."""
        if path.suffix.lower() != ".json":
            return True
        with path.open("rb") as handle:
            return handle.read(4096).lstrip().startswith(b"[")


def cached(project: Project, source: dict) -> bool:
    """Whether an earlier copy of a remote source is there to read when it cannot be updated."""
    folder = str(source.get("dir", ""))
    if source["type"] == "github":
        return (project.repos / folder / ".git").exists()
    return source["type"] == "site" and (project.sites / folder / "pages.csv").is_file()


def signature(path: Path) -> tuple[int | None, int | None]:
    """What tells a file of a bundle apart from what it was when it was read."""
    try:
        info = path.stat()
    except OSError:
        return None, None
    return info.st_size, info.st_mtime_ns


def source_entries(project: Project, source: dict, root: Path, report, detail=None) -> list[tuple]:
    """What `walk` finds of one source, after its `exclude` and `include`. `report(path, reason)`
    gets the folders that cannot be listed and how many files `include` left out."""
    site = source["type"] == "site"
    # A site's exclude is about URL paths and was applied by the crawler.
    exclude = [] if site else list(source.get("exclude", []))
    if project.root.is_relative_to(root.resolve()):  # never ingest our own outputs
        exclude.append(project.root.relative_to(root.resolve()).as_posix() + "/*")
    unreadable: list[tuple[str, str]] = []
    # A page called secrets-guide is a title, not a key file; its text is still redacted.
    if source.get("file"):  # one Outlook data file registered by itself: its folder is not walked
        path = root / str(source["file"])
        return [(path, path.name, None)]
    entries = [(path, rel, None if site and reason == "secret" else reason)
               for path, rel, reason in walk(root, exclude, unreadable)]
    top = root.resolve()
    if top.is_relative_to(project.wiki) or project.wiki.is_relative_to(top):  # the wiki is not its own input
        entries = [e for e in entries if not (top / e[1]).is_relative_to(project.wiki)]
    for rel, reason in unreadable:
        if rel == "./":
            raise OSError(reason)
        report(rel, reason)
    include = source.get("include")
    if include:
        wanted = [e for e in entries if matches(e[1], e[0].name, include)]
        if len(wanted) < len(entries):
            if detail is not None:
                from . import sync_detail

                included = {entry[1] for entry in wanted}
                detail.extend((source["name"], rel, "excluded", sync_detail.REASONS["include"])
                              for _, rel, _ in entries if rel not in included)
            report("(include)", f"include 에 맞지 않아 제외: {len(entries) - len(wanted)}개")
        entries = wanted
    return entries


def data_stem(rel: str) -> str:
    return slug(rel.rsplit(".", 1)[0])


def ambiguous_stems(entries: list[tuple]) -> set[str]:
    """Decided up front, so a table name never depends on which file was walked first."""
    stems = Counter(data_stem(rel) for path, rel, reason in entries
                    if not reason and path.suffix.lower() in DATA_EXT)
    return {stem for stem, count in stems.items() if count > 1}


def load_entries(loader: Loader, name: str, entries: list[tuple], ambiguous: set[str], progress=None) -> None:
    """Read the files of one source; one that cannot be read is listed, not raised. Office, PDF,
    Hancom and mail files are checked and parsed by `loader.reading` (a worker process that is
    replaced when a file makes it hang); one known to be unreadable and unchanged is not opened."""
    from . import sync_detail

    excluded = set(loader.options[name].get("sync_excluded", ()))
    ledgered = loader.options[name]["type"] == "files"
    with Watch(progress, name, len(entries)) as watch:
        loader.reading.step = watch.step
        def report(event: dict) -> None:
            with watch.lock:  # never with the watch's own thread at once
                progress(event)

        loader.report = report if progress else None
        for done, (path, rel, reason) in enumerate(entries):
            if done:
                watch.count(done, done % 25 == 0)
            if ledgered:  # taken before reading, so a change made meanwhile shows next time
                loader.ledger.append((name, rel, *signature(path)))
            loader.files_total += 1
            loader.reading_counts["listed"] += 1
            made, noted = loader.produced, len(loader.skipped)
            if rel in excluded:
                reason = sync_detail.EXCLUDED
            if reason:
                loader.reading_counts["excluded"] += 1
                loader.skipped.append({"source": name, "path": rel, "reason": reason})
            else:
                if path.suffix.lower() in mail.ARCHIVES:  # it tells its own progress, a folder at a time
                    watch.show(path.name)
                else:
                    watch.begin(rel)
                try:
                    load_entry(loader, name, path, rel, ambiguous)
                finally:
                    loader.checked = None
                    watch.end()
            notes = [item["reason"] for item in loader.skipped[noted:]]
            reused = loader.cache is not None and (name, rel) in loader.cache.replayed
            state = sync_detail.outcome(loader.produced > made, reused, notes)
            loader.sync_rows.append((name, rel, state, sync_detail.reason_text(notes)))
            whole = [item["reason"] for item in loader.skipped[noted:] if item["path"] == rel]
            if loader.produced > made or not whole:  # a file with nothing in it was read too
                loader.files_read += 1
            else:
                loader.unread[isolate.kind_of(whole[0])] += 1
        watch.count(len(entries), True)
    if loader.memory:
        loader.memory.keep_seen(name)


def load_entry(loader: Loader, name: str, path: Path, rel: str, ambiguous: set[str]) -> None:
    """Read one file, unless it is known to be unreadable and is still the same file for the same
    reader (isolate.Memory). A read that fails in a way that would fail again is remembered so."""
    noted, made, stamp, lasting = len(loader.skipped), loader.produced, None, True
    counts = loader.reading_counts
    reader = readers.version(rel)
    try:
        before = path.stat()  # before the read, so a write made from here on is noticed
        if before.st_size <= 1024 and loader.options.get(name, {}).get("type") == "github":
            reader += ":lfs"
        if loader.memory and path.suffix.lower() not in mail.ARCHIVES:
            stamp = isolate.stamp(path, before)
            known = loader.memory.known(name, rel, stamp, reader)
            if known:  # the same file that could not be read last time: not opened again, told the same
                loader.skipped += [{"source": name, "path": rel, "reason": reason} for reason in known]
                counts["unreadable"] += 1
                counts["unreadable_known"] += 1
                return
        read_entry(loader, name, path, rel, ambiguous, path.suffix.lower() in isolate.RISKY, before, stamp)
    except Exception as exc:
        stalled = isinstance(exc, Stalled)
        reason = STALLED.format(seconds=READ_STALL) if stalled else osdep.describe(exc, path)[:250]
        # A separately registered archive is the entire source. A failed load may have
        # written only part of its index. Abort before pruning stores or publishing it.
        if loader.options.get(name, {}).get("file") and path.suffix.lower() in mail.ARCHIVES:
            loader.mailbox_failures[name] = reason
            if loader.report:
                loader.report({"stage": "source_error", "source": name, "message": reason})
            raise SystemExit(f"메일 자료를 적재하지 못했습니다. {name} · {reason}") from None
        loader.skipped.append({"source": name, "path": rel, "reason": reason})
        if stalled:
            loader.stalls += 1
            if loader.stalls >= MAX_STALLS:
                raise SystemExit(TOO_MANY_STALLS.format(count=loader.stalls, name=shown_name(rel))) from None
        else:
            # A file that could not be opened may open next time as it is.
            lasting = not isinstance(exc, OSError)
    if loader.produced != made or (loader.cache and (name, rel) in loader.cache.made):
        return  # read (its verdict, notes included, is kept by the reuse cache)
    notes = [item["reason"] for item in loader.skipped[noted:] if item["path"] == rel]
    if not notes:
        return  # read and empty
    sticky = next((reason for reason in notes if isolate.sticky(reason)), None)
    if loader.memory and stamp is not None and sticky and lasting:
        loader.memory.remember(name, rel, stamp, sticky, notes, reader)
        counts["unreadable"] += 1
        if loader.cache:
            loader.cache.expected -= 1  # the same next time, without a read: the build may be kept
    elif any(str(reason).startswith(reuse.PASSING) for reason in notes):
        counts["failed_retried"] += 1


def read_entry(loader: Loader, name: str, path: Path, rel: str, ambiguous: set[str], risky: bool, before,
               stamp: list | None = None) -> None:
    """`stamp`: `isolate.stamp` of `before`, when load_entry asked for it already."""
    counts = loader.reading_counts
    if loader.cache:
        loader.cache.expected += 1
        # Without opening the file: its stat is the one it had when it was read (any kind of file).
        if loader.cache.take(loader, name, rel, ambiguous, path, before, stamp):
            counts["unchanged"] += 1
            return
    opened, keep = reading(path, rel)
    began = time.time_ns()
    if risky:
        counts["bytes_read"] += before.st_size
        checked = loader.reading.check(path, path.suffix.lower(), bool(opened and loader.cache))
        if checked.reason:
            loader.skipped.append({"source": name, "path": rel, "reason": checked.reason})
            return
        raw, content, loader.checked = None, checked.sha, path
    else:
        digest = hashlib.sha256() if opened and loader.cache else None
        if opened:
            counts["bytes_read"] += before.st_size
        lfs_check = before.st_size <= 1024 and loader.options.get(name, {}).get("type") == "github"
        ready = loader.text_reads.pop(rel, None)
        if ready and keep and stamp is not None and ready[0] == stamp:
            began, raw = ready[1:]
            if isinstance(raw, Exception):
                raise raw
            if digest:
                digest.update(raw)
        else:
            raw = read_within(path, READ_STALL, keep or lfs_check, digest) if opened or lfs_check else None
        if lfs_check and raw and raw.startswith(isolate.LFS_POINTER):
            loader.skipped.append({"source": name, "path": rel, "reason": isolate.LFS_REASON})
            return
        if not keep:
            raw = None
        content = digest.hexdigest() if digest else None
    counts["read"] += 1  # also when the reader raises
    if not opened and not risky and readers.kind(rel) != "other":  # the reader opens it itself
        counts["bytes_read"] += before.st_size
    if not loader.cache:
        loader.file(name, path, rel, ambiguous, raw)
    elif loader.cache.file(loader, name, path, rel, ambiguous, raw, content, before, began, stamp):
        counts["read"] -= 1  # the same bytes as last time: what they became is taken over
        counts["same_content"] += 1


def load_sources(project: Project, con: duckdb.DuckDBPyConnection, pull: bool = True,
                 progress=None, cache=None, only: set[str] | None = None) -> Loader:
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute(f"CREATE TABLE {MEDIA_TABLE}")
    con.execute("CREATE TABLE docs.source_revisions (source VARCHAR, repo VARCHAR, branch VARCHAR, commit_sha VARCHAR)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    specstore.create(con)
    configured = project.load()["sources"]
    if not configured:
        raise SystemExit("대상이 없습니다. `askdb add <프로젝트> <폴더 | owner/repo>` 로 추가하세요.")
    # A scanner holding a temporary file on Windows must not fail a finished sync.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        loader = Loader(con, Path(tmp))
        loader.specs = project.root / "specs" / "parsed"
        loader.cache = cache
        if only is not None:
            loader.retained_sources = {source["name"] for source in configured} - only
            for source in configured:
                if source["name"] in loader.retained_sources:
                    loader.options[source["name"]] = source
            cache.keep_sources(loader, loader.retained_sources)
        from . import imgjob

        # A picture-reading job of the app (another process) says so in its agreement file: then nothing in the
        # store is moved or removed by this sync.
        running = imgjob.running(project) or imgjob.consent(project)["running"]
        folder = imgstore.folder_of(project.root, move=not running)
        chosen = imgstore.settings(folder)
        if not (project.root / "specs" / doctables.LEDGER).is_file() and project.warehouse.is_file():
            chosen = imgstore.save_settings(folder, {"generation": chosen["generation"] + 1})  # ledger lost: read again
        loader.extract_key = imgstore.extract_key(chosen)
        loader.images = imgstore.Store.for_sync(project.root, folder, Path(tmp), chosen)
        loader.doc_tables = doctables.Store(project.root / "specs" / doctables.LEDGER)
        loader.batch = True
        loader.mailbox_dir = project.root / "mailstore"
        from . import mailbox  # here: it imports this module

        mailbox.clear_copies(loader.mailbox_dir)
        with guarded(loader, project):
            selected = configured if only is None else [source for source in configured if source["name"] in only]
            load_configured(project, loader, selected, pull, progress)
            reused = set()
            if cache is not None:  # files this build did not read again keep the pictures and tables they had
                reused = set(cache.replayed)
            try:
                loader.chunk_id += imgstore.finish(loader.images, con, loader.chunk_id, reused,
                                                   reader=loader.reading, prune=not running)
            except Exception as exc:  # the pictures are an addition: the sync stands without them
                loader.skipped.append({"source": "-", "path": "(그림)", "reason": f"그림 색인 실패: {type(exc).__name__}: {exc}"[:250]})
            try:
                uses = loader.images.rows()["docs.image_uses"]
                loader.chunk_id += doctables.finish(loader.doc_tables, con, loader.chunk_id, reused, uses)
            except Exception as exc:  # the tables are an addition too
                loader.skipped.append({"source": "-", "path": "(표)", "reason": f"표 색인 실패: {type(exc).__name__}: {exc}"[:250]})
    from . import mailbox  # stores of data files no source reads any more: their mail goes

    mailbox.prune(loader.mailbox_dir, loader.mailbox_keys, {s["name"] for s in configured},
                  set(loader.failed_sources) | loader.retained_sources)
    return loader


@contextlib.contextmanager
def guarded(loader: Loader, project: Project):
    """Office, PDF, Hancom and mail files are read by a worker process for the time of `with`,
    and the files known to be unreadable are remembered in the project."""
    loader.reading = isolate.Reader(READ_STALL)
    loader.memory = isolate.Memory(project.local / isolate.MEMORY_FILE)
    try:
        yield loader
    finally:
        loader.reading.close()


def record_revision(loader: Loader, source: dict, root: Path) -> None:
    """The local checkout whose documents are read, never a remote URL or credentials."""
    if not (root / ".git").is_dir():
        return
    try:
        raw = sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--decorate=short",
                           "--format=%H%x00%D", "HEAD", "--"], cwd=root, timeout=5)
    except RuntimeError:
        return
    commit, _, decorations = raw.strip().partition("\0")
    if not sources.HEX40.fullmatch(commit):
        return
    branch = next((r[8:] for r in decorations.split(", ") if r.startswith("HEAD -> ")), "")
    row = [source["name"], source["dir"], redact(branch)[0][:200], commit]
    loader.con.execute("INSERT INTO docs.source_revisions VALUES (?, ?, ?, ?)", row)
    if loader.cache:
        loader.cache.history.update(json.dumps(row).encode())


def moved(project: Project, source: dict) -> bool:
    """Whether the remote heads of a repository differ from the clone askdb keeps (one `ls-remote`, no
    fetch). Anything unclear says yes: the source is then read as usual."""
    try:
        root = sources.git_root(project, source)
        if root is None:
            return True
        remote = {}
        for line in sources.git(["ls-remote", "--heads", "--", source["url"]], timeout=60).splitlines():
            sha, _, ref = line.partition("\t")
            remote[ref.removeprefix("refs/heads/")] = sha
        local = {}
        for line in sources.git(["for-each-ref", "--format=%(objectname) %(refname)", "refs/remotes/origin"],
                                cwd=root, timeout=60).splitlines():
            sha, _, ref = line.partition(" ")
            local[ref.removeprefix("refs/remotes/origin/")] = sha
        shared = [branch for branch in remote if branch in local]
        return not shared or any(remote[branch] != local[branch] for branch in shared)
    except Exception:
        return True


def unmoved(project: Project, source: dict) -> bool:
    """A plain repository source whose copy is there and whose remote has nothing new."""
    try:
        return (source["type"] == "github" and cached(project, source) and config.analytics(source) is None
                and not moved(project, source))
    except ValueError:  # a bad analytics setting: read as usual, it reports its own error
        return False


def outside(project: Project, configured: list[dict], scope: dict | None) -> set[str]:
    """Names of the sources this sync leaves as they are (not pulled, mail from its store). `only`:
    every source not named. `changed`: a repository with a copy whose heads did not move; websites,
    mail and folders look after themselves. Both: the named ones are always read, the rest as `changed`."""
    if not scope or not (scope.get("only") or scope.get("changed")):
        return set()
    named = scope.get("only")
    left = {s["name"] for s in configured if named is not None and s["name"] not in named}
    if scope.get("changed"):
        candidates = [s for s in configured if (not named or s["name"] not in named)]
        left = {s["name"] for s in candidates if unmoved(project, s)}
    return left


@dataclass
class SourceRead:
    """A worker owns its source's mail store or checkout, never the shared warehouse."""
    source: dict
    position: int
    seconds: float = 0.0
    text_reads: dict = field(default_factory=dict)
    root: Path | None = None
    entries: list | None = None
    sync_rows: list = field(default_factory=list)
    analytic: bool = False
    pulling: bool = False
    mail: dict | Exception | None = None
    errors: list = field(default_factory=list)
    failure: Exception | None = None

    def report(self, path, reason):
        self.errors.append({"source": self.source["name"], "path": path, "reason": reason})

    def read_text(self, cache, memory):
        """Overlap new text reads. Respect exclusions and the cache, and bound buffered data.
        The writer rechecks the stamp before using these bytes. Other formats use the usual
        isolated reader and the shared image and table ledgers on the warehouse thread.
        """
        if self.source["type"] not in ("folder", "files") or self.source.get("file") or not memory:
            return
        name = self.source["name"]
        budget = 8 << 20
        excluded = set(self.source.get("sync_excluded", ()))
        for path, rel, reason in self.entries:
            if reason or rel in excluded or path.suffix.lower() not in TEXT_EXT or path.suffix.lower() in isolate.RISKY:
                continue
            if (cache and (name, rel) in cache.entries) or memory.key(name, rel) in memory.files:
                continue
            try:
                info = path.stat()
                if info.st_size > MAX_TEXT:
                    continue
                if info.st_size > budget or len(self.text_reads) >= 512:
                    break
                stamp = isolate.stamp(path, info)
            except OSError:
                continue  # normal per-file handling
            began = time.time_ns()
            try:
                raw = read_within(path, READ_STALL, True)
            except Exception as exc:  # the writer handles errors per file, as in load_entry
                self.text_reads[rel] = (stamp, began, exc)
                break  # let the usual error counter and stall limit decide whether to continue
            self.text_reads[rel] = (stamp, began, raw)
            budget -= len(raw)

    def prepare(self, project, pull, frozen, mailbox_dir, existing, tmp, progress):
        from . import mailbox, outlook_live, repo_publish

        source = self.source
        name = source["name"]
        if source["type"] == "outlook-live":
            if name not in frozen and mailbox_dir is not None:
                # No attachment parser or IPC pipe is shared with another source.
                with contextlib.closing(isolate.Reader(READ_STALL)) as reader:
                    try:
                        self.mail = outlook_live.sync(mailbox_dir, name, source, progress,
                                                      read_attachment=outlook_live.reader_of(reader, tmp))
                    except outlook_live.Refused as exc:
                        self.mail = exc
            return
        if source["type"] == "github":
            try:
                self.analytic = config.analytics(source) is not None
            except ValueError as exc:
                self.report("(저장소 분석)", f"분석 설정 오류: {exc}"[:250])
                self.failure = exc
                return
        resolve = repo_publish.resolve if self.analytic else sources.resolve
        self.pulling = pull and not (name in frozen and cached(project, source))
        try:
            self.root = resolve(project, source, self.pulling, progress, self.report)
        except Exception as exc:
            if getattr(exc.__context__, "refused", False) or not (self.pulling and cached(project, source)):
                raise
            try:
                self.root = resolve(project, source, False, progress, self.report)
            except Exception:
                raise exc from None
            self.report("(소스 전체)", f"갱신 실패, 이전 사본 사용: {exc}"[:250])
        if source["type"] == "github":
            return  # list the tree while holding its lock on the warehouse thread
        self.entries = source_entries(project, source, self.root, self.report, self.sync_rows)
        rel = source.get("file")
        if (rel and rel not in source.get("sync_excluded", ()) and mailbox_dir is not None and name not in frozen and (name, rel) not in existing
                and Path(rel).name == rel and Path(rel).suffix.lower() in mail.ARCHIVES):
            try:
                self.mail = mailbox.sync(mailbox_dir, name, rel, self.root / rel,
                                         source.get("outlook_items") or mailbox.DEFAULT_KINDS, progress,
                                         scope=source.get("mail_scope"), copy=source.get("mail_copy") is True)
            except Exception as exc:
                self.mail = exc  # let the usual per-file handler record this once


def source_groups(configured):
    """A cache may only be modified by one reader. Flush before reusing its key."""
    from . import keepsession_run

    serial = len(configured) < 2 or os.environ.get("ASKDB_SYNC_WORKERS") == "1"
    start = 0
    while start < len(configured):
        end = start + 1
        if not serial and not keepsession_run.low_memory():
            names, caches = set(), set()
            for i in range(start, len(configured)):
                source = configured[i]
                name = source["name"]
                key = (source["type"], str(source.get("dir", "")).casefold())
                if name in names or key in caches:
                    break
                names.add(name)
                if key[0] in ("site", "github"):
                    caches.add(key)
                end = i + 1
        yield start, configured[start:end]
        start = end


def read_group(project, loader, group, start, total, pull, progress, pool):
    """Two readers, at most four outstanding results. Yield in registration order.
    A quick read can start the next independent source while a large PST is still busy.
    No worker writes the warehouse or waits on a later result.
    """
    from collections import deque

    existing = frozenset(loader.preread)
    lock = threading.Lock()
    active = []

    def emit(event):
        with lock:
            progress({**event, "parallel": active.copy()} if len(active) > 1 else event)

    def prepare(work):
        name = work.source["name"]
        with lock:
            active.append(name)
        began = time.monotonic()
        try:
            if progress:
                emit({"stage": "pull", "source": name, "i": work.position, "n": total})
            work.prepare(project, pull, loader.frozen, loader.mailbox_dir, existing, loader.tmp,
                         emit if progress else None)
            if len(group) > 1 and work.entries:
                work.read_text(loader.cache, loader.memory)
        except Exception as exc:
            work.failure = exc
            work.report("(소스 전체)", f"소스 실패: {exc}"[:250])
        finally:
            work.seconds = time.monotonic() - began
            with lock:
                active.remove(name)
        return work

    if len(group) == 1:
        yield prepare(SourceRead(group[0], start + 1))
        return
    pending = deque()
    try:
        for position, source in enumerate(group, start + 1):
            work = SourceRead(source, position)
            pending.append(pool.submit(contextvars.copy_context().run, prepare, work))
            if len(pending) == 4:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()
    finally:
        for future in pending:
            future.cancel()


def load_configured(project: Project, loader: Loader, configured: list[dict], pull: bool, progress,
                    scope: dict | None = None) -> None:
    errors = []
    from . import outlook_close

    loader.frozen = outside(project, configured, SCOPE if scope is None else scope)
    outlook_close.batch(loader, project, configured, outlook_close.MODE, progress)
    if progress:
        report, gate = progress, threading.Lock()

        def progress(event):
            with gate:
                report(event)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="askdb-source") as pool:
        for start, group in source_groups(configured):
            reads = read_group(project, loader, group, start, len(configured), pull, progress, pool)
            for work in reads:  # one writer assigns chunk IDs, table names and cache entries in order
                name = work.source["name"]
                before = (time.monotonic() - work.seconds, loader.files_read,
                          loader.reading_counts["bytes_read"], len(loader.skipped))
                loader.options[name] = work.source
                loader.skipped.extend(work.errors)
                loader.sync_rows.extend(work.sync_rows)
                if work.failure is not None:
                    loader.failed_sources.append(name)
                    errors.append(f"{name}: {work.failure}")
                elif work.source["type"] == "outlook-live":
                    loader.report = progress
                    try:
                        loader.outlook_live(name, work.source, work.mail)
                    except Exception as exc:
                        loader.failed_sources.append(name)
                        errors.append(f"{name}: {exc}")
                        loader.skipped.append({"source": name, "path": "(소스 전체)", "reason": f"소스 실패: {exc}"[:250]})
                else:
                    if work.mail is not None:
                        loader.preread[name, work.source["file"]] = work.mail
                    loader.text_reads = work.text_reads
                    load_prepared(project, loader, work, configured, progress)
                    loader.text_reads.clear()
                if progress and (name in loader.failed_sources or name in loader.mailbox_failures):
                    reason = loader.mailbox_failures.get(name) or errors[-1]
                    progress({"stage": "source_error", "source": name, "message": reason[:500]})
                statlog.source(project, loader, name, before)
    if len(loader.failed_sources) == len(configured):
        raise SystemExit("모든 소스 적재에 실패했습니다: " + "; ".join(errors))


def load_prepared(project, loader, work, configured, progress):
    from . import github_sync, repo_publish

    source, position = work.source, work.position
    name, root, pull_here, analytic = source["name"], work.root, work.pulling, work.analytic

    def report(path: str, reason: str) -> None:
        loader.skipped.append({"source": name, "path": path, "reason": reason})

    wiki_root = None
    if source["type"] == "github":  # its wiki, an addition that never fails the repository
        wiki_root = gitwiki.sync(project, source, pull_here, progress and (
            lambda event: progress({**event, "i": position, "n": len(configured)})))
    guard = repo_publish.tree_lock(project, source) if analytic else contextlib.nullcontext(True)
    with guard as held:
        if not held:
            report("(저장소 분석)", "작업 폴더를 쓰는 중이라 지금 상태 그대로 읽었습니다")
        if analytic:  # the head of the tree that is read next, for repo_publish.load
            if getattr(loader, "repo_heads", None) is None:
                loader.repo_heads = {}
            loader.repo_heads[name] = repo_publish.clone_head(project, source)
        if source["type"] == "github":
            record_revision(loader, source, root)
        entries = work.entries if work.entries is not None else source_entries(project, source, root, report, loader.sync_rows)
        if wiki_root is not None:
            entries += gitwiki.entries(project, source, wiki_root, report)
        entries += github_sync.ingest_entries(project, source, pull_here, progress, report)
        load_entries(loader, name, entries, ambiguous_stems(entries), progress)
        loader.flush()
    mails = [row for owner, row in loader.mails if owner == name]
    if mails:
        loader.from_rows(loader.name(name, "mails"), name, "(메일 목록)",
                         list(mails[0]), (list(r.values()) for r in mails), limited=False)
    history = []
    if not (analytic and repo_publish.has_snapshot(project, source)):
        try:
            history = sources.commits(root)
        except sources.GitMissing as exc:
            report(".git (commit log)", str(exc))
    if history:
        if loader.cache:
            loader.cache.history.update(json.dumps([name, history], default=str).encode())
        loader.from_rows(loader.name(name, "git_commits"), name, ".git (commit log)",
                         list(history[0]), (list(r.values()) for r in history),
                         limited=False)
