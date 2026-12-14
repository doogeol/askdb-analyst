"""What the browser may read of a file: only what the warehouse holds (already redacted).

Nothing here joins a browser-supplied string into a file-system path; every such string
reaches SQL as one `ingest.lit` literal.
"""
from __future__ import annotations

import datetime as dt
import unicodedata

from .config import Project
from .db import MAX_CELL, run_query
from .ingest import CHUNK_CHARS, lit

MAX_LIST, MAX_FOUND, MAX_COUNT = 2000, 200, 2000
MAX_NAME = 2000  # characters of a source name or path; longer ones name nothing
CUT_NOTE = "긴 줄 일부는 줄였습니다"
# `store_document` cuts a chunk here; `run_query` cuts a cell at MAX_CELL, so it is read in pieces.
STORED = CHUNK_CHARS * 2
# `origin` of a data file's table is its path, plus `#table` or `#sheet` for these kinds.
TABLES = ("(SELECT table_name, source, "
          "regexp_replace(origin, '(\\.(xlsx|db|sqlite|sqlite3))#.*$', '\\1', 'is') AS path, origin "
          "FROM agents.tables WHERE origin IS NOT NULL AND origin <> '.git (commit log)')")


def usable(value: str, limit: int = MAX_NAME) -> bool:
    """Whether a string from the browser can name anything at all (no NUL, no lone surrogate)."""
    return len(value) <= limit and not any(c == "\0" or "\ud800" <= c <= "\udfff" for c in value)


def rows(project: Project, sql: str, most: int) -> list:
    return run_query(project.warehouse, sql, max_rows=most)["rows"]


def configured(project: Project, source: str) -> bool:
    return any(s["name"] == source for s in project.load()["sources"])


def list_dir(project: Project, source: str, dir: str = "") -> dict | None:
    """The folders, readable files and data tables directly in `dir` of one source.
    None when there is no such source or folder."""
    if not (source and usable(source) and usable(dir)):
        return None
    dir = dir.rstrip("/")
    dirs, found, tables = [], [], []
    if project.warehouse.is_file():
        prefix = f"{dir}/" if dir else ""

        def inside(column: str) -> tuple[str, str]:
            """SQL for: the part of `column` below `dir`, and the rows that have one."""
            return (f"substr({column}, length({lit(prefix)}) + 1)",
                    f"source = {lit(source)} AND starts_with({column}, {lit(prefix)})")

        rest, below = inside("path")
        more = MAX_LIST + 1
        dirs = [r[0] for r in rows(project, (
            f"SELECT DISTINCT split_part({rest}, '/', 1) AS name FROM ("
            f"SELECT source, path FROM docs.files UNION ALL SELECT source, path FROM {TABLES}) "
            f"WHERE {below} AND contains({rest}, '/') ORDER BY name"), more)]
        direct = f"{below} AND NOT contains({rest}, '/')"
        found = rows(project, f"SELECT source, path, ext, bytes, lines FROM docs.files "
                              f"WHERE {direct} ORDER BY path", more)
        tables = rows(project, f"SELECT source, table_name, origin FROM {TABLES} "
                               f"WHERE {direct} ORDER BY origin, table_name", more)
    if not (dirs or found or tables):
        if dir:
            return None
        # A source that has nothing loaded (yet) is empty; an unknown name is not there.
        known = configured(project, source)
        if not known and project.warehouse.is_file():
            known = bool(rows(project, f"SELECT 1 FROM agents.skipped WHERE source = {lit(source)} LIMIT 1", 1))
        if not known:
            return None
    return listing(dirs, found, tables, MAX_LIST)


def search(project: Project, q: str) -> dict:
    """Files and data tables of all sources whose file name contains `q`, case ignored."""
    found, tables = [], []
    if usable(q) and project.warehouse.is_file():
        wanted = lit(unicodedata.normalize("NFC", q).lower())

        def named(column: str) -> str:
            return f"contains(lower(nfc_normalize(regexp_extract({column}, '[^/]*$'))), {wanted})"

        found = rows(project, f"SELECT source, path, ext, bytes, lines FROM docs.files "
                              f"WHERE {named('path')} ORDER BY source, path", MAX_FOUND + 1)
        tables = rows(project, f"SELECT source, table_name, origin FROM {TABLES} "
                               f"WHERE {named('path')} ORDER BY source, origin, table_name", MAX_FOUND + 1)
    return listing([], found, tables, MAX_FOUND)


def listing(dirs: list, found: list, tables: list, most: int) -> dict:
    """At most `most` entries in all: folders first, then files, then tables."""
    truncated = len(dirs) + len(found) + len(tables) > most
    dirs = dirs[:most]
    found = found[:most - len(dirs)]
    tables = tables[:most - len(dirs) - len(found)]
    return {"dirs": dirs,
            "files": [{"source": s, "path": p, "ext": e, "bytes": b, "lines": n} for s, p, e, b, n in found],
            "tables": [{"source": s, "name": t, "origin": o} for s, t, o in tables],
            "truncated": truncated}


def read(project: Project, source: str, path: str, start: int = 1, count: int = 500) -> dict | None:
    """Lines `start` … `start + count - 1` of one document, rebuilt from its chunks.
    None when the warehouse does not hold the file."""
    if not (source and path and usable(source) and usable(path) and project.warehouse.is_file()):
        return None
    synced = project.warehouse.stat().st_mtime
    where = f"source = {lit(source)} AND path = {lit(path)}"
    meta = rows(project, f"SELECT ext, bytes, lines FROM docs.files WHERE {where} LIMIT 1", 1)
    if not meta:
        return None
    ext, size, total = meta[0]
    start, count = max(1, start), max(1, min(count, MAX_COUNT))
    end = min(start + count - 1, total)
    lines = [""] * max(0, end - start + 1)
    cut = False
    if lines:
        pieces = ", ".join(f"substr(content, {at + 1}, {MAX_CELL})" for at in range(0, STORED, MAX_CELL))
        for first, last, *parts in rows(project, (
                f"SELECT start_line, end_line, {pieces} FROM docs.chunks WHERE {where} "
                f"AND end_line >= {start} AND start_line <= {end} ORDER BY start_line"), MAX_COUNT):
            content = "".join(parts)
            cut = cut or len(content) >= STORED
            # Only "\n" separates: the chunk was joined from `splitlines()`.
            for number, line in enumerate(content.split("\n"), first):
                if start <= number <= end:
                    lines[number - start] = line
    # Recorded under the path itself, or under "path:12,40" for redacted lines.
    noted = rows(project, (
        f"SELECT reason FROM agents.skipped WHERE source = {lit(source)} AND (path = {lit(path)} OR "
        f"(starts_with(path, {lit(path + ':')}) AND "
        f"regexp_full_match(substr(path, length({lit(path)}) + 2), '[0-9,]+')))"), 50)
    notes = [r[0] for r in noted] + ([CUT_NOTE] if cut else [])
    return {"source": source, "path": path, "ext": ext, "lines": total, "bytes": size,
            "from": start, "to": start + len(lines) - 1, "text": "\n".join(lines), "notes": notes,
            "synced_at": dt.datetime.fromtimestamp(synced).isoformat(timespec="seconds")}
