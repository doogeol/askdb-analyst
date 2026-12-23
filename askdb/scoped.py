"""The warehouse of a narrowed question: a copy that holds only the chosen sources.

Telling the model which sources to use does not stop it reading the others, so the query tools of a
narrowed question are given a different file. What is not chosen is not in it. Anything whose source
cannot be told (a hand-written model that is a table, a metric that no longer binds) is left out.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

import duckdb

from . import osdep
from .config import Project

# The file the tool servers of the question being asked must open; None for the whole warehouse.
FILE: contextvars.ContextVar[Path | None] = contextvars.ContextVar("askdb_scoped", default=None)
# True while a plain question (일반 대화) runs: its tool server offers no tool at all (`askdb mcp --plain`).
PLAIN: contextvars.ContextVar[bool] = contextvars.ContextVar("askdb_plain", default=False)
KEPT_FOR = 24 * 3600  # seconds an unused copy stays
FORMAT = 5  # 2: the reuse caches are taken out; 3: the keys of 의미 검색 are kept per source;
# 4: the spec, relation, trust and picture side tables are stripped too (0.8.2); 5: the tables inside documents
# (docs.tables, docs.table_rows, 0.8.5)
# askdb's own tables whose rows name their source.
BY_SOURCE = ("docs.files", "docs.chunks", "docs.chunk_keys", "docs.media", "agents.skipped", "agents.uploads",
             "agents.wiki_sources", "agents.repo_state", "docs.source_revisions",
             "docs.sections", "docs.chunk_meta", "docs.xrefs", "docs.spec_tables", "docs.spec_rows", "docs.figures",
             "docs.regs", "docs.fields", "docs.field_values", "docs.procs", "docs.proc_steps", "docs.edges",
             "docs.rel_issues", "docs.spec_docs", "docs.conflicts", "docs.spec_terms", "docs.trust_rows",
             "docs.image_uses", "docs.tables", "docs.table_rows")
# Tables without a source column whose rows belong to the rows of another: (table, key, owner). A picture
# (docs.images, docs.image_facts) is anyone's that uses it, so it stays while one kept use does.
BY_OWNER = (("docs.images", "image_sha", "docs.image_uses"), ("docs.image_facts", "image_sha", "docs.image_uses"))


_building: dict[str, threading.Lock] = {}
_building_guard = threading.Lock()


def _build_lock(name: str) -> threading.Lock:
    """One lock per copy: runs narrowing to the same sources at once build it once, the others take it."""
    with _building_guard:
        return _building.setdefault(name, threading.Lock())


def mcp_args() -> list[str]:
    """What a tool server's command gets besides the project."""
    found = FILE.get()
    return [*(["--plain"] if PLAIN.get() else []), *([] if found is None else ["--warehouse", str(found)])]


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def narrowed(project: Project, only: list[str]) -> Project:
    """`project` with its warehouse replaced by the copy for `only`. Blocks. Raises rather than
    ever handing back the whole warehouse."""
    stat = project.warehouse.stat()
    # A sync may atomically replace the warehouse while retaining its size and timestamp.
    changed = osdep.change_time_ns(project.warehouse, stat)  # NTFS change time, not the creation time
    version = (stat.st_dev, stat.st_ino, changed or stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size)
    version = getattr(project, "answer_version", None) or version
    name = hashlib.sha256(json.dumps([FORMAT, version, sorted(set(only))]).encode()).hexdigest()[:20]
    folder = project.root / "scoped"  # outside every folder a backup takes
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name}.duckdb"
    cutoff = time.time() - KEPT_FOR
    for old in folder.iterdir():
        if old == target:
            continue
        with contextlib.suppress(OSError):
            info = old.stat()
            if max(info.st_atime, info.st_mtime) < cutoff:
                old.unlink()
    with _build_lock(str(target)):
        if target.is_file():
            # schema_digest and vectors key on mtime. Refresh only the access time,
            # including on filesystems that do not update it automatically on reads.
            info = target.stat()
            os.utime(target, ns=(time.time_ns(), info.st_mtime_ns))
        else:
            making = folder / f"{name}.{uuid.uuid4().hex[:8]}.building"
            try:
                shutil.copyfile(project.warehouse, making)
                _strip(making, set(only))
                os.replace(making, target)
            finally:
                making.unlink(missing_ok=True)
                making.with_name(making.name + ".wal").unlink(missing_ok=True)
    scoped = copy.copy(project)
    scoped.warehouse = target
    scoped.answer_version = None  # narrowing an already narrowed project uses its own file identity
    return scoped


def no_data(project: Project) -> Path:
    """An empty warehouse in the folder of the narrowed copies: what the tool server of a run that must not
    reach any data (a picture-reading model) is given. Touched on every use so the clean-up keeps it."""
    folder = project.root / "scoped"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "no-data.duckdb"
    with _build_lock(str(target)):
        if target.is_file():
            os.utime(target)
            return target
        making = folder / f"no-data.{uuid.uuid4().hex[:8]}.building"
        try:
            duckdb.connect(str(making)).close()
            os.replace(making, target)
        finally:
            making.unlink(missing_ok=True)
            making.with_name(making.name + ".wal").unlink(missing_ok=True)
    return target


def _strip(path: Path, only: set[str]) -> None:
    from .model import IDF_SQL
    from .repo_publish import COLUMNS

    inside = ", ".join(map(lit, sorted(only))) or "''"
    con = duckdb.connect(str(path), config={"enable_external_access": "false"})
    try:
        have = {f"{s}.{n}": kind for s, n, kind in con.execute(
            "SELECT table_schema, table_name, table_type FROM information_schema.tables").fetchall()}
        with_source = {f"{s}.{n}" for s, n in con.execute(
            "SELECT table_schema, table_name FROM information_schema.columns "
            "WHERE column_name = 'source'").fetchall()}
        listed = dict(con.execute("SELECT table_name, source FROM agents.tables").fetchall())
        repo = set()
        if "agents.repo_state" in have and con.execute("SELECT count(*) FROM agents.repo_state").fetchone()[0]:
            repo = {f"{s}.{n}" for s in ("raw", "model") for n in COLUMNS} & set(have)

        kept = set()
        for table, source in listed.items():
            if source in only:
                kept |= {table, "raw." + table.partition(".")[2]}
        kept |= repo

        def drop(table: str) -> None:
            schema, _, short = table.partition(".")
            kind = "VIEW" if have.pop(table) == "VIEW" else "TABLE"
            con.execute(f"DROP {kind} {q(schema)}.{q(short)}")

        def binds(sql: str) -> bool:
            try:
                con.execute("EXPLAIN " + sql)
                return True
            except duckdb.Error:
                return False

        data = [t for t in have if not t.startswith(("agents.", "docs."))]
        for table in [t for t in data if t not in kept and have[t] != "VIEW"]:
            drop(table)
        # A view over what is gone no longer binds. One with no source of its own that still does reads
        # only what is left.
        for table in [t for t in data if t in have and have[t] == "VIEW" and t not in repo]:
            schema, _, short = table.partition(".")
            if (table not in kept and listed.get(table) is not None) or not binds(
                    f"SELECT * FROM {q(schema)}.{q(short)}"):
                drop(table)

        # The reuse caches hold every source's paths, notes and mail lists; a copy is never built from.
        for table in ("agents.ingest_cache", "agents.join_cache"):
            if table in have:
                drop(table)
        for table in BY_SOURCE:
            if table in have and table in with_source:
                con.execute(f"DELETE FROM {table} WHERE source IS NULL OR source NOT IN ({inside})")
        for table, key, owner in BY_OWNER:
            if table in have:
                kept_keys = f"SELECT {key} FROM {owner} WHERE {key} IS NOT NULL" if owner in have else "SELECT NULL"
                con.execute(f"DELETE FROM {table} WHERE {key} IS NULL OR {key} NOT IN ({kept_keys})")
        if "docs.conflicts" in have:  # a conflict names the other document too: both must be kept
            con.execute(f"DELETE FROM docs.conflicts WHERE b_source IS NOT NULL AND b_source NOT IN ({inside})")
        for table in repo:
            if table.startswith("raw.") and table in with_source:
                con.execute(f"DELETE FROM {table} WHERE source NOT IN ({inside})")
        if "raw.git_blobs" in repo:
            con.execute("DELETE FROM raw.git_blobs WHERE blob_sha NOT IN "
                        "(SELECT blob_sha FROM raw.git_files WHERE blob_sha IS NOT NULL)")
        if "wiki" not in only and "agents.wiki_pages" in have:
            con.execute("DELETE FROM agents.wiki_pages")
        if "docs.terms" in have:
            con.execute("DELETE FROM docs.terms WHERE chunk_id NOT IN (SELECT chunk_id FROM docs.chunks)")
            con.execute(IDF_SQL)

        gone = [t for t in listed if t not in have]
        for table in gone:
            con.execute("DELETE FROM agents.tables WHERE table_name = ?", [table])
            con.execute("DELETE FROM agents.columns WHERE table_name = ?", [table])
            con.execute("DELETE FROM agents.joins WHERE left_table = ? OR right_table = ?", [table, table])
            con.execute("DELETE FROM agents.root WHERE contains(content, ?)", [table])
        for name, sql in con.execute("SELECT name, sql FROM agents.metrics").fetchall():
            if not binds(sql):
                con.execute("DELETE FROM agents.metrics WHERE name = ?", [name])
                con.execute("DELETE FROM agents.root WHERE contains(content, ?)", [name])
        # The overview names every source and counts them all.
        con.execute("UPDATE agents.root SET content = ? WHERE section = 'overview' AND content LIKE '소스: %'",
                    [f"소스: {', '.join(sorted(only))}. 이 질문에 고른 자료만 있다."])
        con.execute("CHECKPOINT")
    finally:
        con.close()
