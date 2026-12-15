"""Copy every readable file of every source into one DuckDB database.

Structured data  -> raw.<source>__<file>[__<table>]
Text and code    -> docs.files / docs.chunks
Git history      -> raw.<source>__git_commits
Source files are only ever read.
"""
from __future__ import annotations

import codecs
import contextlib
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
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

import duckdb

from . import config, extract, mail, osdep, sources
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
            ".sql", ".sh", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".html", ".css",
            ".vue", ".svelte", ".scala", ".kts", ".gradle", ".groovy", ".xml", ".properties", ".conf",
            ".jsp", ".asp", ".aspx", ".cshtml", ".ps1", ".bat", ".cmd", ".proto", ".graphql", ".dart",
            ".m", ".mm", ".r", ".pl", ".pm", ".lua", ".tf", ".scss", ".less", ".cc", ".hpp", ".cxx",
            ".hh", ".mjs", ".cjs", ".sbt", ".clj", ".ex", ".exs", ".erl", ".vb", ".pas", ".f90",
            ".asm", ".mk", ".cmake", ".json5"}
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

    def show(name: str) -> None:
        nonlocal last
        if progress is None or time.monotonic() - last < ITEM_EVERY:
            return
        last = time.monotonic()
        progress({"stage": "item", "name": shown_name(name)})

    return show


REPORT_EVERY = 1.0  # seconds between two counts, besides every 25th file
SLOW_NAMED, SLOW_LOGGED = 3.0, 10.0  # a file that takes this long is named again; is written down
WATCH_EVERY = 0.5
# A file that yields nothing for this long is given up: a security (DRM) program or a scanner can
# hold a read for ever. After MAX_STALLS of them the sync stops, and the old warehouse stays.
READ_STALL, MAX_STALLS = 60.0, 10
PROBED = 50_000_000  # larger files are data that DuckDB reads once, by itself
STALLED = "읽기 멈춤: {seconds:g}초 동안 읽히지 않아 건너뜀 (보안·DRM 프로그램을 확인하세요)"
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
            self.show(self.name.rsplit("/", 1)[-1])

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
                                                                f"({now - self.started:.0f}초)"})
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


def reading(path: Path, rel: str) -> tuple[bool, bool]:
    """(whether the file is read through `read_within` before `Loader.file`, whether that wants the
    bytes as they are). Only a file read this way has a content hash, so only such a file may be
    taken over from the last build (`reuse`): not one that is never opened, nor data over PROBED."""
    ext, size = path.suffix.lower(), path.stat().st_size
    text = (ext in TEXT_EXT or path.name in {"Dockerfile", "Makefile"}
            or not ext and plain_name(rel)) and size <= MAX_TEXT
    other = (ext in DATA_EXT | OFFICE_EXT | extract.FORMATS and size <= PROBED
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
                yield path, rel, "온라인 전용 파일(OneDrive 등): '항상 이 장치에 유지'로 바꾸면 가져옵니다"
            else:
                yield path, rel, None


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
        self.stalls = 0  # files whose reading was given up
        self.cache = None  # reuse.Cache of a full build
        self.mails: list[tuple[str, dict]] = []  # (source, row of its mail list)
        self.batch = False  # documents are written many at a time (`flush`)
        self.waiting: list[tuple] = []  # (docs.files row, docs.chunks rows) not written yet
        self.waiting_chunks = 0
        self.document: tuple | None = None  # the docs.files row of the last document
        self.ledger: list[tuple] = []  # (source, path, bytes, mtime_ns) of every file of a bundle
        self.repo_published: dict[str, dict] = {}  # repository snapshots this build took in (repo_publish.load)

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
                                     "reason": f"읽기 실패: {str(exc).splitlines()[0][:200]}"})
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
        if count:
            self.from_query(table, source, origin,
                            f"SELECT * FROM read_json({lit(str(path))}, format='newline_delimited', "
                            "sample_size=-1, maximum_object_size=33554432)", limited=limited)
        else:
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
        import openpyxl

        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in book.worksheets:
                rows = sheet.iter_rows(values_only=True)
                header = next(rows, None)
                if not header:
                    continue
                columns: list[str] = []
                for i, cell in enumerate(header):
                    name = str(cell).strip() if cell is not None else f"column_{i + 1}"
                    columns.append(name if name not in columns else f"{name}_{i + 1}")
                self.from_rows(self.name(source, stem, sheet.title), source,
                               f"{rel}#{sheet.title}", columns,
                               (r for r in rows if any(v is not None for v in r)))
        finally:  # read-only mode holds the file open: on Windows it could not be renamed or deleted
            book.close()

    def text(self, source: str, path: Path, rel: str, raw: bytes | None = None) -> None:
        raw = path.read_bytes() if raw is None else raw
        if b"\0" in raw[:4096] and not raw.startswith(UTF16_BOMS):  # UTF-16 is full of NULs
            self.skipped.append({"source": source, "path": rel, "reason": "바이너리"})
            return
        body, note = decode_text(raw)
        if note:
            self.skipped.append({"source": source, "path": rel, "reason": note})
        self.store_document(source, rel, path.suffix.lower(), raw, body)

    def office(self, source: str, path: Path, rel: str) -> None:
        body = office_text(path)
        if body is None:
            self.skipped.append({"source": source, "path": rel, "reason": "압축 해제 크기 초과"})
            return
        self.store_document(source, rel, path.suffix.lower(), path.read_bytes(), body)

    def extracted(self, source: str, path: Path, rel: str) -> None:
        """A PDF or Hancom file: stored as a document, or listed with the reason it cannot be."""
        try:
            body, notes = extract.text_of(path)
        except extract.Unreadable as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            return
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in notes]
        self.store_document(source, rel, path.suffix.lower(), path.read_bytes(), body)

    def mail(self, source: str, path: Path, rel: str) -> None:
        """A .msg or .eml: a document and one row of the mail list. The file is never held whole."""
        try:
            row, body, notes = mail.read(path)
        except extract.Unreadable as exc:
            self.skipped.append({"source": source, "path": rel, "reason": str(exc)})
            return
        self.skipped += [{"source": source, "path": rel, "reason": note} for note in notes]
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        self.store_document(source, rel, path.suffix.lower(), None, body,
                            (path.stat().st_size, digest.hexdigest()))
        self.mails.append((source, {"path": rel, **row}))

    def store_document(self, source: str, rel: str, ext: str, raw: bytes | None, body: str,
                       measured: tuple[int, str] | None = None) -> None:
        """Record the original file, then index its redacted text in chunks. One transaction: a
        commit for every row cost several milliseconds each on Windows, and a document that fails
        leaves nothing behind. `measured`: (bytes, sha256) of a file too large to be `raw`."""
        size, sha = measured or (len(raw), hashlib.sha256(raw).hexdigest())
        if self.batch:
            chunk_id = self.chunk_id
            try:
                document, chunks = self._document(source, rel, ext, size, sha, body)
            except BaseException:
                self.chunk_id = chunk_id
                raise
            self.document = document
            self.waiting.append((document, chunks))
            self.waiting_chunks += len(chunks)
            if len(self.waiting) >= FLUSH_FILES or self.waiting_chunks >= FLUSH_CHUNKS:
                self.flush()
            return
        self.con.execute("BEGIN")
        try:
            self._insert_document(source, rel, ext, size, sha, body)
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    def _insert_document(self, source: str, rel: str, ext: str, size: int, sha: str, body: str) -> None:
        document, chunks = self._document(source, rel, ext, size, sha, body)
        self.con.execute("INSERT INTO docs.files VALUES (?,?,?,?,?,?,?)", list(document))
        for chunk in chunks:
            self.con.execute("INSERT INTO docs.chunks VALUES (?,?,?,?,?,?)", list(chunk))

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
                            [document for document, _ in part])
                insert_rows(self.con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"),
                            [chunk for _, chunks in part for chunk in chunks])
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

    def _document(self, source: str, rel: str, ext: str, size: int, sha: str, body: str) -> tuple[tuple, list[tuple]]:
        """The rows of one document; the chunks take the next numbers."""
        lines = body.splitlines()
        document = (source, rel, ext, size, len(lines), sha,
                    "BEGIN " in body and "PRIVATE KEY" in body)
        chunks: list[tuple] = []
        body, redacted = redact(body, keep_lines=True)
        if redacted:
            self.skipped.append({"source": source, "path": f"{rel}:{','.join(map(str, redacted[:20]))}",
                                 "reason": f"비밀값 가림 {len(redacted)}줄"})
        lines = body.splitlines()
        start = 0
        while start < len(lines):
            end, size = start, 0
            while end < len(lines) and end - start < CHUNK_LINES and size < CHUNK_CHARS:
                size += len(lines[end]) + 1
                end += 1
            content = "\n".join(lines[start:end])[:CHUNK_CHARS * 2]
            if content.strip():
                self.chunk_id += 1
                chunks.append((self.chunk_id, source, rel, start + 1, end, content))
            start = end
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
        locked = None if ext in mail.ARCHIVES else extract.locked(path, ext)
        if locked:
            self.skipped.append({"source": source, "path": rel, "reason": locked})
        elif ext in mail.ARCHIVES:
            self.skipped.append({"source": source, "path": rel, "reason": mail.ARCHIVE_REASON})
        elif ext in mail.FORMATS:
            self.mail(source, path, rel)
        elif (ext in DATA_EXT and size > MAX_DATA) or (ext in extract.FORMATS and size > MAX_OFFICE):
            self.skipped.append({"source": source, "path": rel, "reason": "크기 초과"})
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
        elif ext in OFFICE_EXT and size <= MAX_OFFICE:
            self.office(source, path, rel)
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


def source_entries(project: Project, source: dict, root: Path, report) -> list[tuple]:
    """What `walk` finds of one source, after its `exclude` and `include`. `report(path, reason)`
    gets the folders that cannot be listed and how many files `include` left out."""
    site = source["type"] == "site"
    # A site's exclude is about URL paths and was applied by the crawler.
    exclude = [] if site else list(source.get("exclude", []))
    if project.root.is_relative_to(root.resolve()):  # never ingest our own outputs
        exclude.append(project.root.relative_to(root.resolve()).as_posix() + "/*")
    unreadable: list[tuple[str, str]] = []
    # A page called secrets-guide is a title, not a key file; its text is still redacted.
    entries = [(path, rel, None if site and reason == "secret" else reason)
               for path, rel, reason in walk(root, exclude, unreadable)]
    top = root.resolve()
    if top.is_relative_to(project.wiki) or project.wiki.is_relative_to(top):  # the wiki is not its own input
        entries = [e for e in entries if not (top / e[1]).is_relative_to(project.wiki)]
    for rel, reason in unreadable:
        report(rel, reason)
    include = source.get("include")
    if include:
        wanted = [e for e in entries if matches(e[1], e[0].name, include)]
        if len(wanted) < len(entries):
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
    """Read the files of one source; one that cannot be read is listed, not raised."""
    ledgered = loader.options[name]["type"] == "files"
    with Watch(progress, name, len(entries)) as watch:
        for done, (path, rel, reason) in enumerate(entries):
            if done:
                watch.count(done, done % 25 == 0)
            if ledgered:  # taken before reading, so a change made meanwhile shows next time
                loader.ledger.append((name, rel, *signature(path)))
            if reason:
                loader.skipped.append({"source": name, "path": rel, "reason": reason})
                continue
            watch.begin(rel)
            if loader.cache:
                loader.cache.expected += 1
            try:
                opened, keep = reading(path, rel)
                before = path.stat()  # before the read, so a write made from here on is noticed
                if opened and loader.cache and loader.cache.take(loader, name, rel, ambiguous, path, before):
                    continue
                began = time.time_ns()
                digest = hashlib.sha256() if opened and loader.cache else None
                raw = read_within(path, READ_STALL, keep, digest) if opened else None
                if loader.cache:
                    loader.cache.file(loader, name, path, rel, ambiguous, raw,
                                      digest.hexdigest() if digest else None, before, began)
                else:
                    loader.file(name, path, rel, ambiguous, raw)
            except Stalled:
                loader.skipped.append({"source": name, "path": rel, "reason": STALLED.format(seconds=READ_STALL)})
                loader.stalls += 1
                if loader.stalls >= MAX_STALLS:
                    raise SystemExit(TOO_MANY_STALLS.format(count=loader.stalls, name=shown_name(rel))) from None
            except Exception as exc:  # one bad file must not stop the sync
                loader.skipped.append({"source": name, "path": rel,
                                       "reason": osdep.describe(exc, path)[:250]})
            finally:
                watch.end()
        watch.count(len(entries), True)


def load_sources(project: Project, con: duckdb.DuckDBPyConnection, pull: bool = True,
                 progress=None, cache=None) -> Loader:
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute(f"CREATE TABLE {MEDIA_TABLE}")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    configured = project.load()["sources"]
    if not configured:
        raise SystemExit("대상이 없습니다. `askdb add <프로젝트> <폴더 | owner/repo>` 로 추가하세요.")
    # A scanner holding a temporary file on Windows must not fail a finished sync.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        loader = Loader(con, Path(tmp))
        loader.cache = cache
        loader.batch = True
        errors = []
        for position, source in enumerate(configured, 1):
            name = source["name"]
            loader.options[name] = source
            if progress:
                progress({"stage": "pull", "source": name, "i": position, "n": len(configured)})

            def report(path: str, reason: str) -> None:
                loader.skipped.append({"source": name, "path": path, "reason": reason})

            analytic = False
            if source["type"] == "github":
                try:
                    analytic = config.analytics(source) is not None
                except ValueError as exc:
                    loader.failed_sources.append(name)
                    errors.append(f"{name}: {exc}")
                    loader.skipped.append({"source": name, "path": "(저장소 분석)",
                                           "reason": f"분석 설정 오류: {exc}"[:250]})
                    continue
            if analytic:  # the repository job and the snapshot of repo_publish (imported here: it needs this module)
                from . import repo_publish

                def resolve(pulling: bool) -> Path:
                    return repo_publish.resolve(project, source, pulling, progress, report)
            else:
                def resolve(pulling: bool) -> Path:
                    return sources.resolve(project, source, pulling, progress, report)

            try:
                try:
                    root = resolve(pull)
                except Exception as exc:
                    # An address the crawler may not contact is not an outage: that source fails.
                    if getattr(exc.__context__, "refused", False) or not (pull and cached(project, source)):
                        raise
                    try:
                        root = resolve(False)
                    except Exception:
                        raise exc from None
                    report("(소스 전체)", f"갱신 실패, 이전 사본 사용: {exc}"[:250])
            except Exception as exc:  # one unreachable source must not stop the sync
                loader.failed_sources.append(name)
                errors.append(f"{name}: {exc}")
                loader.skipped.append({"source": name, "path": "(소스 전체)",
                                       "reason": f"소스 실패: {exc}"[:250]})
                continue
            guard = repo_publish.tree_lock(project, source) if analytic else contextlib.nullcontext(True)
            with guard as held:
                if not held:
                    report("(저장소 분석)", "작업 폴더를 쓰는 중이라 지금 상태 그대로 읽었습니다")
                if analytic:  # the head of the tree that is read next, for repo_publish.load
                    if getattr(loader, "repo_heads", None) is None:
                        loader.repo_heads = {}
                    loader.repo_heads[name] = repo_publish.clone_head(project, source)
                entries = source_entries(project, source, root, report)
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
        if len(loader.failed_sources) == len(configured):
            raise SystemExit("모든 소스 적재에 실패했습니다: " + "; ".join(errors))
    return loader
