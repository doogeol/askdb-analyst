"""What a full build may take over from the warehouse it replaces (docs/design-incremental-sync.md).

Every source is listed and every table name is decided again. When every input of the build is the
same as the last time, the warehouse is kept as it is (`Cache.fingerprint`); otherwise models,
profiles, metadata and the search index are made anew. Reused, each only with proof:

- what one file became (tables, chunks, notes), when the file's bytes, the entry of its source and
  this program are the same, and what the old warehouse holds is still what was read then;
- how many values of one column are found in another, when both columns hold the same values.

A file whose stat (`_stamp`: size, mtime, change time) is the one it had when it was read is not
opened again, whatever its kind; one whose stat moved is hashed, and parsed only when its bytes
changed. A file that is never hashed (pictures, archives, files over a limit, SQLite with its
journal) is keyed by its stat alone. The key of a result holds the version of the file's own reader
(readers.py), so a new reader re-reads only its own kind.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from functools import lru_cache
from pathlib import Path

import duckdb

from . import __version__, osdep
from .config import Project

CACHE, JOIN_CACHE = "agents.ingest_cache", "agents.join_cache"
DOCUMENT_COLUMNS = "source, path, ext, bytes, lines, sha256, has_private_key"


STATE, STAMPS = "build-state.json", "file-stamps.json"  # in `project.local`
STAMPS_FORMAT = 2
SIDECARS = ("-wal", "-journal")  # SQLite keeps rows not yet in the file itself here
# A file written this shortly before it was read may be written again without its times moving
# (coarse clocks of some file systems and shares): its stat is not remembered.
RACY_NS = 3_000_000_000


def _stamp(path: Path, info, base: list | None = None) -> list:
    """What moves when a file is written or replaced: size, mtime and the change time, which a
    program cannot set back (None where the file system keeps none, FAT and exFAT: there size and
    mtime decide). Not the file ID or the device: a network drive mounted again gives new ones to
    files that did not change. A SQLite file carries the stats of its journal files. `base`: the
    first three, already asked for (`isolate.stamp`; the change time costs a call on Windows)."""
    stamp = list(base) if base else [info.st_size, info.st_mtime_ns, osdep.change_time_ns(path, info)]
    if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        for end in SIDECARS:
            side = path.with_name(path.name + end)
            try:
                found = side.stat()
            except OSError:
                stamp.append(None)
                continue
            stamp.append([found.st_size, found.st_mtime_ns, osdep.change_time_ns(side, found)])
    return stamp


def _settled(stamp: list, began: int) -> bool:
    """Written long enough before `began` that a later write moves its stat (coarse clocks of some
    file systems and shares). A journal counts as the file."""
    times = [stamp[1], stamp[2] or 0] + [t for side in stamp[3:] if side for t in (side[1], side[2] or 0)]
    return max(times) < began - RACY_NS


def warehouse_stamp(path: Path) -> list | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_size, info.st_mtime_ns, info.st_ino]


def retained_after_sync(project: Project, stamp: list | None) -> list[str]:
    """The unchanged source snapshots in the most recent selected build."""
    state = _read_json(project.local / STATE)
    stats = state.get("stats")
    if stamp is None or state.get("warehouse") != stamp or not isinstance(stats, dict):
        return []
    retained = stats.get("retained_sources")
    return [source for source in retained if isinstance(source, str)] if isinstance(retained, list) else []


def remember_retained_patch(project: Project, retained: list[str]) -> None:
    """Bind the retained-source notice to the patched copy, never the previous build's proof.
    A patch changes the warehouse. Only Cache.remember may certify a pristine build."""
    if retained:
        _write_json(project.local / STATE, {"warehouse": warehouse_stamp(project.warehouse),
                                            "stats": {"retained_sources": retained}})


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        osdep.replace(temp, path)
    except OSError:  # without it the next sync reads and builds more, never less
        pass


@lru_cache(maxsize=1)
def whole_program() -> str:
    """`program()` and every other module: any of them may decide what a build holds."""
    here = Path(__file__).parent
    digest = hashlib.sha256(program().encode())
    for path in sorted(here.glob("*.py")) + sorted(here.glob("sql/*.sql")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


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
        if path.name.startswith(("ingest", "extract", "mail", "config", "reuse", "model", "xlsx", "spec", "tablex",
                                 "doctables")) or path.suffix == ".sql":
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _limits(*modules) -> list:
    """The size and count limits in force: each decides what a file becomes."""
    return [[name, value] for module in modules for name, value in sorted(vars(module).items())
            if name.startswith(("MAX_", "CHUNK_")) and isinstance(value, int)]


# Notes of a read that may come out otherwise next time: such a file is not taken over.
PASSING = ("읽기 실패", "테이블 수 제한", "시간 초과", "읽기 멈춤", "읽는 중 응답 없음", "읽다가 오류",
           "다른 프로그램이 사용 중")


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

    def __init__(self, con, previous: Path | None, project: Project):
        self.con, self.project = con, project
        self.state = _read_json(project.local / STATE)
        self.models = sorted(project.models.glob("*.sql"))
        # The old warehouse is byte for byte what a build without user models left: what it holds
        # needs no second look.
        self.pristine = bool(previous and self.state.get("program") == program() and self.state.get("models") is False
                             and self.state.get("warehouse") == warehouse_stamp(previous))
        stamps = _read_json(project.local / STAMPS) if previous else {}
        self.old_stamps = stamps.get("files", {}) if stamps.get("format") == STAMPS_FORMAT else {}
        self.stamps: dict[str, list] = {}
        self.expected = 0  # files of the sources that are to be read or listed
        self.inert: list[tuple] = []  # files that are never opened: (source, path, bytes)
        self.history = hashlib.sha256()
        self.texts: dict[tuple[str, str], str] = {}  # entries as they were stored
        self.tables: list[tuple[str, str]] = []  # (old, new) still to be copied
        self.documents: list[list] = []
        self.media: list[list] = []
        self.entries: dict[tuple[str, str], tuple[str, dict]] = {}  # of the old warehouse
        self.joins: dict[tuple[str, str], tuple[int, int]] = {}
        self.used_joins: dict[tuple[str, str], tuple[int, int]] = {}
        self.made: dict[tuple[str, str], tuple[str, dict]] = {}  # for the new one
        self.moved: list[tuple[str, str, int]] = []  # (source, path, first new chunk id)
        self.chunks: dict = {}
        self.attached = False
        self.reused = 0
        self.replayed: set[tuple[str, str]] = set()  # files taken over without a read (their pictures, tables)
        self.held_repos: dict[str, str | None] = {}
        self.partial = False
        if previous is None or not previous.is_file():
            return
        try:
            text = str(previous).replace("'", "''")
            con.execute(f"ATTACH '{text}' AS previous (READ_ONLY)")
            self.attached = True
            for source, path, key, data in con.execute(f"SELECT * FROM previous.{CACHE}").fetchall():
                self.entries[source, path] = key, json.loads(data)
                self.texts[source, path] = data
            for child, parent, total, hit, made_by in con.execute(f"SELECT * FROM previous.{JOIN_CACHE}").fetchall():
                if made_by == program():
                    self.joins[child, parent] = total, hit
            if not self.pristine:
                self.chunks = chunk_signatures(con, "previous.docs.chunks")
        except (duckdb.Error, ValueError):  # built before this, damaged, or held open: read everything
            self.entries, self.joins, self.pristine = {}, {}, False

    def keep_sources(self, loader, names: set[str]) -> None:
        """Carry the published rows of sources outside a selected sync over without contacting them."""
        from . import repo_publish, specstore

        self.partial = True
        if not names or not self.project.warehouse.is_file():
            return
        if not self.attached:
            raise Failed("선택하지 않은 자료의 기존 데이터를 열 수 없습니다.")
        con = self.con
        args = [sorted(names)]
        previous_tables = {f"{schema}.{table}" for schema, table in con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'previous'").fetchall()}
        source_filter = "source IN (SELECT unnest(?::VARCHAR[]))"
        raw = con.execute(
            f"SELECT substr(table_name, 7), source, origin FROM previous.agents.tables "
            f"WHERE starts_with(table_name, 'model.') AND {source_filter} ORDER BY table_name", args).fetchall()
        for name, source, origin in raw:
            if f"raw.{name}" not in previous_tables:
                continue
            con.execute(f"CREATE TABLE raw.{_quote(name)} AS FROM previous.raw.{_quote(name)}")
            loader.tables.append({"table": name, "source": source, "origin": origin})
            loader.names.add(name)
        if "docs.source_revisions" in previous_tables:
            con.execute(f"INSERT INTO docs.source_revisions SELECT * FROM previous.docs.source_revisions WHERE {source_filter}", args)
        for table in ("docs.files", "docs.media"):
            if table in previous_tables:
                con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM previous.{table} WHERE {source_filter}", args)
                self.replayed.update(con.execute(f"SELECT source, path FROM {table}").fetchall())
        generated = ""
        if "docs.chunk_meta" in previous_tables:
            generated = ("AND chunk_id NOT IN (SELECT chunk_id FROM previous.docs.chunk_meta "
                         "WHERE kind = 'image' OR (kind = 'table' AND ends_with(path, '#tables')))")
        con.execute(f"INSERT INTO docs.chunks SELECT * FROM previous.docs.chunks WHERE {source_filter} {generated}", args)
        loader.chunk_id = con.execute("SELECT coalesce(max(chunk_id), 0) FROM docs.chunks").fetchone()[0]
        for table in specstore.TABLES.keys() & previous_tables:
            present_chunk = "AND chunk_id IN (SELECT chunk_id FROM docs.chunks)" if table in specstore.BY_CHUNK else ""
            con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM previous.{table} "
                        f"WHERE {source_filter} {present_chunk}", args)
        if "agents.uploads" in previous_tables:
            loader.ledger.extend(con.execute(f"SELECT * FROM previous.agents.uploads WHERE {source_filter}", args).fetchall())
        if "agents.skipped" in previous_tables:
            loader.skipped.extend({"source": source, "path": path, "reason": reason} for source, path, reason in con.execute(
                f"SELECT source, path, reason FROM previous.agents.skipped WHERE {source_filter}", args).fetchall())
        for (source, path), entry in self.entries.items():
            if source not in names:
                continue
            self.replayed.add((source, path))
            self.made[source, path] = entry
            stamp = json.dumps([source, path], ensure_ascii=False)
            if stamp in self.old_stamps:
                self.stamps[stamp] = self.old_stamps[stamp]
        self.held_repos = repo_publish.keep_published(con, names, previous_tables, raw)
        loader.names.update(name for name in self.held_repos.values() if name)

    # --- files ----------------------------------------------------------------------------------

    def _key(self, loader, source: str, rel: str, ambiguous: set[str], content: str) -> str:
        """`content`: the SHA-256 of the bytes, or "stat:" and the stat of a file never hashed."""
        from . import extract, ingest, mail, readers
        from .ingest import data_stem

        return hashlib.sha256(json.dumps(
            [readers.version(rel), _limits(ingest, extract, mail), content, loader.options[source],
             data_stem(rel) in ambiguous, getattr(loader, "extract_key", None)],
            sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

    def take(self, loader, source: str, rel: str, ambiguous: set[str], path: Path, before, base=None) -> bool:
        """Without reading the file: its stat is the one it had when it was last read."""
        place = json.dumps([source, rel], ensure_ascii=False)
        known = self.old_stamps.get(place)
        found = self.entries.get((source, rel))
        if not known or not found or known[0] != _stamp(path, before, base):
            return False
        if found[0] != self._key(loader, source, rel, ambiguous, known[1]) or not self._replay(
                loader, source, rel, found[1]):
            return False
        self.stamps[place] = known
        self.made[source, rel] = found
        self.reused += 1
        return True

    def file(self, loader, source: str, path: Path, rel: str, ambiguous: set[str], raw: bytes | None,
             content: str | None, before, began: int, base=None) -> bool:
        """`loader.file`, or what it did the last time (True: taken over, the file was not parsed).
        `raw`, `content` (the SHA-256), `before` (the stat) and `began` (the time the read began)
        come from the guarded read of `ingest.load_entries`; nothing is read here. No `content`: the
        file is keyed by its stat (`_stamp`), unless that was written too recently to prove anything."""
        from . import mail
        from .ingest import MEDIA_EXT, SQLITE_EXT

        ext = path.suffix.lower()
        stamp = _stamp(path, before, base)
        settled = _settled(stamp, began)
        if ext in SQLITE_EXT:  # rows may sit in a journal beside the file: the stats of all decide
            content = None
        if content is None and settled and ext not in mail.ARCHIVES:
            content = "stat:" + json.dumps(stamp)
        if content is None:
            loader.file(source, path, rel, ambiguous, raw)
            # Listed by its name and size alone; an Outlook data file is in its store (mailbox.py),
            # which says when it changed.
            token = loader.mailbox_tokens.get((source, rel), "")
            self.inert.append((source, rel, before.st_size, *([token] if token != "" else [])))
            return False
        if settled:
            self.stamps[json.dumps([source, rel], ensure_ascii=False)] = [stamp, content]
        key = self._key(loader, source, rel, ambiguous, content)
        found = self.entries.get((source, rel))
        if found and found[0] == key and self._replay(loader, source, rel, found[1]):
            self.made[source, rel] = found
            self.reused += 1
            return True
        tables, skipped, chunk = len(loader.tables), len(loader.skipped), loader.chunk_id
        asked: list[tuple] = []
        mails = len(loader.mails)
        images = loader.images
        first_use = len(images.uses) if images else 0
        given: list[str] = []
        original = loader.name

        def name(*parts):
            asked.append(parts)
            given.append(original(*parts))
            return given[-1]

        loader.name, loader.document = name, None
        try:
            loader.file(source, path, rel, ambiguous, raw)
        finally:
            del loader.name
        after = path.stat()
        notes = loader.skipped[skipped:]
        # A failure may pass; a file written meanwhile may not be what was read.
        if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or any(str(n["reason"]).startswith(PASSING) for n in notes)):
            return False
        made = loader.tables[tables:]
        if loader.batch:
            document = loader.document
        else:
            document = self.con.execute(f"SELECT {DOCUMENT_COLUMNS} FROM docs.files WHERE source = ? AND path = ?",
                                        [source, rel]).fetchone()
        media = None
        if ext in MEDIA_EXT:
            media = self.con.execute("SELECT * FROM docs.media WHERE source = ? AND path = ?", [source, rel]).fetchone()
        entry = {"asked": asked, "notes": notes, "document": document, "media": media,
                 "chunks": loader.chunk_id - chunk,
                 "mail": loader.mails[mails:],
                 "tables": [{**t, "signature": table_signature(self.con, "raw", t["table"]),
                             "name": given.index(t["table"]) if t["table"] in given else None} for t in made]}
        if images and images.limits.keep == "thumbs" and images.excluded:
            # The original only lives for this sync. Reopen just this document if a picture is restored.
            deferred = {u["sha"] for u in images.uses[first_use:] if u["sha"] in images.excluded}
            if deferred:
                entry["deferred_images"] = sorted(deferred)
        if any(t["name"] is None for t in entry["tables"]):
            return False
        self.made[source, rel] = key, entry
        return False

    def _replay(self, loader, source: str, rel: str, entry: dict) -> bool:
        if entry.get("deferred_images") and not loader.images.excluded.issuperset(entry["deferred_images"]):
            return False
        held = self.chunks.get((source, rel))
        if entry["chunks"] and not self.pristine:
            if not held or held[1] != entry["chunks"] or held[2] != entry.get("chunk_sum"):
                return False
        if entry["tables"]:
            limit = loader.options[source].get("max_tables")
            from .ingest import MAX_TABLES

            limit = MAX_TABLES if limit is None else limit
            if sum(t["source"] == source for t in loader.tables) + len(entry["asked"]) > limit:
                return False
            try:
                for table in [] if self.pristine else entry["tables"]:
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
        for table in entry["tables"]:
            new = names[table["name"]]
            self.tables.append((table["table"], new))
            loader.tables.append({"table": new, "source": source, "origin": table["origin"]})
        loader.skipped += entry["notes"]
        if entry["document"] or entry["tables"] or entry["media"] or entry.get("mail"):
            loader.produced = getattr(loader, "produced", 0) + 1
        loader.mails += [tuple(found) for found in entry.get("mail", [])]
        if entry["document"]:
            self.documents.append(entry["document"])
        if entry["media"]:
            self.media.append(entry["media"])
        if entry["chunks"]:
            self.moved.append((source, rel, loader.chunk_id + 1))
            loader.chunk_id += entry["chunks"]
        self.replayed.add((source, rel))
        return True

    def fingerprint(self, loader) -> str | None:
        """Everything the build is made from, or None when that cannot be told: a file that has to
        be read again, a source that failed, user models (they may give other rows from the same
        data) or repository analysis (its snapshots are outside the sources' files). The wiki is
        what `wiki.load` just put into the new warehouse."""
        from . import extract, ingest, mail, model, sources, wiki

        if (self.partial or self.models or loader.failed_sources or loader.mailbox_failures or loader.outlook_notes
                or len(self.made) + len(self.inert) != self.expected
                or any(s.get("analytics") is not None for s in loader.options.values())):
            return None
        digest = hashlib.sha256()

        def add(value) -> None:
            digest.update(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode() + b"\n")

        add([whole_program(), _limits(ingest, extract, mail, model, sources, wiki)])
        from . import asset_visibility, imgstore

        add(asset_visibility.load(self.project.root)["revision"])
        pictures = imgstore.folder_of(self.project.root)
        for path in (self.project.config_path, self.project.overrides,
                     self.project.root / "specs" / "relations.json",  # a person's decisions (specrel)
                     pictures / "l2.stamp",  # what a model read of pictures (imgjob)
                     pictures / "settings.json"):  # 설정 › 그림과 표
            if path in (self.project.config_path, self.project.overrides):  # the pinned bytes: what the build used
                data = self.project.raw("config" if path == self.project.config_path else "overrides")
            else:
                data = path.read_bytes() if path.is_file() else None
            add(hashlib.sha256(data).hexdigest() if data is not None else None)
        add(sorted([s, p, key, [t["table"] for t in entry["tables"]]] for (s, p), (key, entry) in self.made.items()))
        add(sorted(self.inert))
        add(sorted(loader.ledger))
        add(loader.skipped)
        add(loader.tables)
        add(self.history.hexdigest())
        for sql in ("SELECT * FROM agents.wiki_pages", "SELECT * FROM agents.wiki_sources",
                    "SELECT path, bytes, lines, sha256, has_private_key FROM docs.files WHERE source = 'wiki'"):
            add(sorted(map(repr, self.con.execute(sql).fetchall())))
        return digest.hexdigest()

    def remember(self, fingerprint: str | None, stats: dict) -> None:
        """After the warehouse at its place is the one these belong to."""
        _write_json(self.project.local / STATE, {
            "program": program(), "warehouse": warehouse_stamp(self.project.warehouse),
            "models": bool(self.models), "fingerprint": fingerprint, "stats": stats})
        _write_json(self.project.local / STAMPS, {"format": STAMPS_FORMAT, "files": self.stamps})

    def loaded(self) -> None:
        """After every source, before anything else writes: copy the reused chunks in one statement,
        note what the new chunks hold, and let the old file go."""
        from .ingest import insert_rows

        try:
            self.con.execute("BEGIN")
            for old, new in self.tables:
                self.con.execute(f"CREATE TABLE raw.{_quote(new)} AS FROM previous.raw.{_quote(old)}")
            insert_rows(self.con, "docs.files", ("VARCHAR",) * 3 + ("BIGINT", "BIGINT", "VARCHAR", "BOOLEAN"),
                    self.documents)
            insert_rows(self.con, "docs.media", ("VARCHAR",) * 3 + ("BIGINT",), self.media)
            if self.moved:
                self.con.execute("CREATE TEMP TABLE moved (source VARCHAR, path VARCHAR, first BIGINT)")
                insert_rows(self.con, "moved", ("VARCHAR", "VARCHAR", "BIGINT"), self.moved)
                self.con.execute(
                    "INSERT INTO docs.chunks SELECT m.first + c.chunk_id - min(c.chunk_id) OVER "
                    "(PARTITION BY c.source, c.path), c.source, c.path, c.start_line, c.end_line, c.content "
                    "FROM previous.docs.chunks c JOIN moved m USING (source, path) ORDER BY 1")
                self._copy_spec()
                self.con.execute("DROP TABLE moved")
            self.con.execute("COMMIT")
            if self.attached:
                self.con.execute("DETACH previous")
                self.attached = False
        except duckdb.Error as exc:
            raise Failed(str(exc)) from None
        new = [(place, entry) for place, (_, entry) in self.made.items() if entry["chunks"] and "chunk_sum" not in entry]
        held = chunk_signatures(self.con, "docs.chunks") if new else {}
        for place, entry in new:
            entry["chunk_sum"] = held.get(place, [0, 0, None])[2]

    def _copy_spec(self) -> None:
        """The side tables of the reused PDFs (specstore), chunk ids moved like the chunks'."""
        from . import specstore

        for table in specstore.TABLES:
            columns = specstore.TABLES[table].split(", ")
            names = [c.split()[0] for c in columns]
            if table in specstore.BY_CHUNK:
                select = ", ".join(
                    "m.first + c.chunk_id - f.low" if n == "chunk_id" else f"c.{n}" for n in names)
                self.con.execute(
                    f"INSERT INTO {table} SELECT {select} FROM previous.{table} c JOIN moved m USING (source, path) "
                    "JOIN (SELECT source, path, min(chunk_id) AS low FROM previous.docs.chunks GROUP BY ALL) f "
                    "USING (source, path)")
            else:
                self.con.execute(f"INSERT INTO {table} SELECT c.* FROM previous.{table} c "
                                 "JOIN moved m USING (source, path)")

    # --- joins ----------------------------------------------------------------------------------

    def containment(self, child: str, parent: str, count) -> tuple[int, int]:
        """(distinct values of the child, how many the parent holds); `child` and `parent` are the
        fingerprints of the two columns, `count()` works it out."""
        key = child, parent
        found = self.joins.get(key) or self.used_joins.get(key) or tuple(count())
        self.used_joins[key] = found
        return found

    def save(self) -> None:
        from .ingest import insert_rows

        self.con.execute("BEGIN")  # one commit for all rows; a failure here discards the whole build
        self.con.execute(f"CREATE TABLE {CACHE} (source VARCHAR, path VARCHAR, key VARCHAR, data VARCHAR)")
        self.con.execute(f"CREATE TABLE {JOIN_CACHE} (child VARCHAR, parent VARCHAR, total BIGINT, "
                         "hit BIGINT, program VARCHAR)")
        rows = []
        for (source, rel), found in self.made.items():
            old = self.entries.get((source, rel))  # taken over as it was: its text is at hand
            text = (self.texts[source, rel] if old is found
                    else json.dumps(found[1], ensure_ascii=False, default=str))
            rows.append((source, rel, found[0], text))
        insert_rows(self.con, CACHE, ("VARCHAR",) * 4, rows)
        rows = [(c, p, t, h, program()) for (c, p), (t, h) in self.used_joins.items()]
        insert_rows(self.con, JOIN_CACHE, ("VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"), rows)
        self.con.execute("COMMIT")
