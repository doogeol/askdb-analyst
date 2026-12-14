"""What a full build may take over from the warehouse it replaces (docs/design-incremental-sync.md).

The build itself is always the full one: every source is listed, every table name is decided again,
and models, profiles, metadata and the search index are made anew. Only two results are reused,
each only with proof:

- what one file became (tables, chunks, notes), when the file's bytes, the entry of its source and
  this program are the same, and what the old warehouse holds is still what was read then;
- how many values of one column are found in another, when both columns hold the same values.
"""
from __future__ import annotations

import hashlib
import json
import sys
from functools import lru_cache
from pathlib import Path

import duckdb

from . import __version__, osdep

CACHE, JOIN_CACHE = "agents.ingest_cache", "agents.join_cache"
DOCUMENT_COLUMNS = "source, path, ext, bytes, lines, sha256, has_private_key"


class Failed(BaseException):
    """A reuse went wrong half way: the build is thrown away and made again without any reuse.
    Not an Exception, so that the per-file guard of the loader does not swallow it."""


@lru_cache(maxsize=1)
def program() -> str:
    """Changes whenever the code or a library that reads files may read them differently."""
    parts = [__version__, duckdb.__version__, sys.version]
    for name in ("openpyxl", "pypdf", "olefile", "cryptography"):  # present or not decides too
        try:
            parts.append(str(getattr(__import__(name), "__version__", "")))
        except ImportError:
            parts.append("-")
    here = Path(__file__).parent
    sources = sorted(here.glob("*.py")) + sorted(here.glob("sql/*.sql"))
    if not sources or getattr(sys, "frozen", False):  # no readable code: the program file stands for it
        info = Path(osdep.executable()).stat()
        parts.append(f"{info.st_size}:{info.st_mtime_ns}")
    digest = hashlib.sha256("\0".join(parts).encode())
    for path in sources:
        if path.name.startswith(("ingest", "extract", "config", "reuse", "model", "xlsx")) or path.suffix == ".sql":
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _limits(*modules) -> list:
    """The size and count limits in force: each decides what a file becomes."""
    return [[name, value] for module in modules for name, value in sorted(vars(module).items())
            if name.startswith(("MAX_", "CHUNK_")) and isinstance(value, int)]


# Notes of a read that may come out otherwise next time: such a file is not taken over.
PASSING = ("읽기 실패", "테이블 수 제한", "시간 초과", "읽기 멈춤")


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_signature(con, schema: str, table: str) -> str:
    """Columns, types and a sum over the rows of one table (`schema` may carry a database name)."""
    database, _, name = schema.rpartition(".")
    columns = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? "
        "AND table_name = ? AND table_catalog = coalesce(?, current_database()) ORDER BY ordinal_position",
        [name, table, database or None]).fetchall()
    rows = con.execute(f"SELECT count(*), bit_xor(hash(t)), sum(hash(t)::HUGEINT) "
                       f"FROM {schema}.{_quote(table)} AS t").fetchone()
    return json.dumps([columns, *map(str, rows)], ensure_ascii=False)


def chunk_signatures(con, table: str) -> dict:
    """(source, path) -> [first chunk id, how many, sum over them]."""
    return {(source, path): [first, count, str(mixed)] for source, path, first, count, mixed in con.execute(
        f"SELECT source, path, min(chunk_id), count(*), "
        f"bit_xor(hash(chunk_id - first, start_line, end_line, content)) "
        f"FROM (SELECT *, min(chunk_id) OVER (PARTITION BY source, path) AS first FROM {table}) "
        "GROUP BY source, path").fetchall()}


class Cache:
    """One per build. `previous` None: nothing is reused, but the next build may reuse this one."""

    def __init__(self, con, previous: Path | None):
        self.con = con
        self.entries: dict[tuple[str, str], tuple[str, dict]] = {}  # of the old warehouse
        self.joins: dict[tuple[str, str], tuple[int, int]] = {}
        self.used_joins: dict[tuple[str, str], tuple[int, int]] = {}
        self.made: dict[tuple[str, str], tuple[str, dict]] = {}  # for the new one
        self.moved: list[tuple[str, str, int]] = []  # (source, path, first new chunk id)
        self.chunks: dict = {}
        self.attached = False
        self.reused = 0
        if previous is None or not previous.is_file():
            return
        try:
            text = str(previous).replace("'", "''")
            con.execute(f"ATTACH '{text}' AS previous (READ_ONLY)")
            self.attached = True
            for source, path, key, data in con.execute(f"SELECT * FROM previous.{CACHE}").fetchall():
                self.entries[source, path] = key, json.loads(data)
            for child, parent, total, hit, made_by in con.execute(f"SELECT * FROM previous.{JOIN_CACHE}").fetchall():
                if made_by == program():
                    self.joins[child, parent] = total, hit
            self.chunks = chunk_signatures(con, "previous.docs.chunks")
        except (duckdb.Error, ValueError):  # built before this, damaged, or held open: read everything
            self.entries, self.joins = {}, {}

    # --- files ----------------------------------------------------------------------------------

    def file(self, loader, source: str, path: Path, rel: str, ambiguous: set[str], raw: bytes | None,
             content: str | None, before) -> None:
        """`loader.file`, or what it did the last time. `raw`, `content` (the SHA-256) and `before`
        (the stat) come from the guarded read of `ingest.load_entries`; nothing is read here. No
        `content`: the file was not read that way and is never taken over."""
        from . import extract, ingest
        from .ingest import SQLITE_EXT, data_stem

        # SQLite: rows may sit in a journal beside the file.
        if content is None or path.suffix.lower() in SQLITE_EXT:
            loader.file(source, path, rel, ambiguous, raw)
            return
        key = hashlib.sha256(json.dumps(
            [program(), _limits(ingest, extract), content, loader.options[source],
             data_stem(rel) in ambiguous],
            sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        found = self.entries.get((source, rel))
        if found and found[0] == key and self._replay(loader, source, rel, found[1]):
            self.made[source, rel] = found
            self.reused += 1
            return
        tables, skipped, chunk = len(loader.tables), len(loader.skipped), loader.chunk_id
        asked: list[tuple] = []
        given: list[str] = []
        original = loader.name

        def name(*parts):
            asked.append(parts)
            given.append(original(*parts))
            return given[-1]

        loader.name = name
        try:
            loader.file(source, path, rel, ambiguous, raw)
        finally:
            del loader.name
        after = path.stat()
        notes = loader.skipped[skipped:]
        # A failure may pass; a file written meanwhile may not be what was read.
        if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or any(str(n["reason"]).startswith(PASSING) for n in notes)):
            return
        made = loader.tables[tables:]
        document = self.con.execute(f"SELECT {DOCUMENT_COLUMNS} FROM docs.files WHERE source = ? AND path = ?",
                                    [source, rel]).fetchone()
        media = self.con.execute("SELECT * FROM docs.media WHERE source = ? AND path = ?", [source, rel]).fetchone()
        entry = {"asked": asked, "notes": notes, "document": document, "media": media,
                 "chunks": loader.chunk_id - chunk,
                 "tables": [{**t, "signature": table_signature(self.con, "raw", t["table"]),
                             "name": given.index(t["table"]) if t["table"] in given else None} for t in made]}
        if any(t["name"] is None for t in entry["tables"]):
            return
        self.made[source, rel] = key, entry

    def _replay(self, loader, source: str, rel: str, entry: dict) -> bool:
        held = self.chunks.get((source, rel))
        if entry["chunks"]:
            if not held or held[1] != entry["chunks"] or held[2] != entry.get("chunk_sum"):
                return False
        if entry["tables"]:
            limit = loader.options[source].get("max_tables")
            from .ingest import MAX_TABLES

            limit = MAX_TABLES if limit is None else limit
            if sum(t["source"] == source for t in loader.tables) + len(entry["asked"]) > limit:
                return False
            try:
                for table in entry["tables"]:
                    if table_signature(self.con, "previous.raw", table["table"]) != table["signature"]:
                        return False
            except duckdb.Error:
                return False
        names = [loader.name(*parts) for parts in entry["asked"]]
        if any(names[t["name"]] != t["table"] for t in entry["tables"]):
            # Another file now holds the name: drop_columns/keep_columns may name the table, so
            # what the file becomes under its new name is read, not assumed.
            loader.names.difference_update(names)
            return False
        try:
            self.con.execute("BEGIN")  # one commit a file, as `store_document`: each cost ms on Windows
            for table in entry["tables"]:
                new = names[table["name"]]
                self.con.execute(f"CREATE TABLE raw.{_quote(new)} AS FROM previous.raw.{_quote(table['table'])}")
                loader.tables.append({"table": new, "source": source, "origin": table["origin"]})
                table["table"] = new
            loader.skipped += entry["notes"]
            if entry["document"]:
                self.con.execute("INSERT INTO docs.files VALUES (?,?,?,?,?,?,?)", list(entry["document"]))
            if entry["media"]:
                self.con.execute("INSERT INTO docs.media VALUES (?,?,?,?)", list(entry["media"]))
            if entry["chunks"]:
                self.moved.append((source, rel, loader.chunk_id + 1))
                loader.chunk_id += entry["chunks"]
            self.con.execute("COMMIT")
        except duckdb.Error as exc:
            raise Failed(str(exc)) from None
        return True

    def loaded(self) -> None:
        """After every source, before anything else writes: copy the reused chunks in one statement,
        note what the new chunks hold, and let the old file go."""
        try:
            if self.moved:
                self.con.execute("CREATE TEMP TABLE moved (source VARCHAR, path VARCHAR, first BIGINT)")
                self.con.execute("BEGIN")
                self.con.executemany("INSERT INTO moved VALUES (?,?,?)", self.moved)
                self.con.execute("COMMIT")
                self.con.execute(
                    "INSERT INTO docs.chunks SELECT m.first + c.chunk_id - min(c.chunk_id) OVER "
                    "(PARTITION BY c.source, c.path), c.source, c.path, c.start_line, c.end_line, c.content "
                    "FROM previous.docs.chunks c JOIN moved m USING (source, path) ORDER BY 1")
                self.con.execute("DROP TABLE moved")
            if self.attached:
                self.con.execute("DETACH previous")
                self.attached = False
        except duckdb.Error as exc:
            raise Failed(str(exc)) from None
        held = chunk_signatures(self.con, "docs.chunks")
        for (source, rel), (_, entry) in self.made.items():
            if entry["chunks"]:
                entry["chunk_sum"] = held.get((source, rel), [0, 0, None])[2]

    # --- joins ----------------------------------------------------------------------------------

    def containment(self, child: str, parent: str, count) -> tuple[int, int]:
        """(distinct values of the child, how many the parent holds); `child` and `parent` are the
        fingerprints of the two columns, `count()` works it out."""
        key = child, parent
        found = self.joins.get(key) or self.used_joins.get(key) or tuple(count())
        self.used_joins[key] = found
        return found

    def save(self) -> None:
        self.con.execute("BEGIN")  # one commit for all rows; a failure here discards the whole build
        self.con.execute(f"CREATE TABLE {CACHE} (source VARCHAR, path VARCHAR, key VARCHAR, data VARCHAR)")
        self.con.execute(f"CREATE TABLE {JOIN_CACHE} (child VARCHAR, parent VARCHAR, total BIGINT, "
                         "hit BIGINT, program VARCHAR)")
        rows = [(source, rel, key, json.dumps(entry, ensure_ascii=False, default=str))
                for (source, rel), (key, entry) in self.made.items()]
        if rows:
            self.con.executemany(f"INSERT INTO {CACHE} VALUES (?,?,?,?)", rows)
        rows = [(c, p, t, h, program()) for (c, p), (t, h) in self.used_joins.items()]
        if rows:
            self.con.executemany(f"INSERT INTO {JOIN_CACHE} VALUES (?,?,?,?,?)", rows)
        self.con.execute("COMMIT")
