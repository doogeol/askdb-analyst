"""Repository analytics, store side (design repo-analytics §0 storage map, §1.2, §3.1, §3.2 steps 6, 10).

`repodata/<dir>/store.duckdb` belongs to the repository job alone (DuckDB allows one read-write
process per file); consumers read `snapshot.duckdb`, a copy that is replaced atomically. Every
write below is one transaction."""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import hmac
import json
import os
import re
import shutil
import uuid
from importlib import resources
from pathlib import Path
from typing import Callable, Iterable

import duckdb

from . import osdep

DIR = re.compile(r"[\w][\w.-]*")
SCHEMA_VERSION = "2"  # 2: git_files, git_blobs (tables are created in place; trees follow at the next run)
TREES_VERSION = "1"  # meta `trees_done`: trees_pending has been registered for this version of the tree rows
CHUNK = 5000
EVENT_CAP = 50_000

STATES = ("idle", "cloning", "fetching", "extracting", "finishing", "ready", "partial", "auth", "failed",
          "limit", "stopped")
STATUS_FIELDS = ("state", "phase", "percent", "done", "total", "started_at", "finished_at", "checked_at",
                 "branches", "branches_cut", "remote_branches", "commits", "files", "cache_bytes", "snapshot_id",
                 "new_commits", "rewritten", "message", "complete")

# Column types, for inserting a batch as one list per column (row by row is ten times slower).
TYPES = {"parents": "VARCHAR[]", "is_merge": "BOOLEAN", "is_boundary": "BOOLEAN", "files_truncated": "BOOLEAN",
         "bytes": "BIGINT", "lines": "BIGINT", "is_lfs_pointer": "BOOLEAN",
         "is_binary": "BOOLEAN", "authored_at": "TIMESTAMP", "committed_at": "TIMESTAMP",
         "committed_local": "TIMESTAMP", "files_changed": "INTEGER", "additions": "INTEGER",
         "deletions": "INTEGER"}

COMMIT_COLUMNS = ("commit_sha", "parents", "is_merge", "is_boundary", "author", "author_id", "author_domain",
                  "author_email", "committer", "committer_id", "authored_at", "committed_at",
                  "committed_local", "subject", "body", "files_changed", "additions", "deletions",
                  "files_truncated")
FILE_COLUMNS = ("commit_sha", "path", "old_path", "change", "additions", "deletions", "is_binary", "folder",
                "top_folder", "ext", "language")
BRANCH_COLUMNS = ("branch", "name", "head_sha", "head_at", "head_author", "is_default", "ahead", "behind",
                  "merged", "first_seen_at", "changed_at", "rewritten")
EVENT_COLUMNS = ("branch", "at", "kind", "old_sha", "new_sha", "commits_added")
TREE_COLUMNS = ("branch", "path", "blob_sha", "mode", "folder", "top_folder", "ext")
BLOB_COLUMNS = ("blob_sha", "bytes", "lines", "is_binary", "language", "is_lfs_pointer")

# What `table_hashes` covers: the columns that are the same however often or whenever a job ran.
HASHED = {
    "git_branches": ("branch", "name", "head_sha", "head_at", "head_author", "is_default", "ahead", "behind",
                     "merged", "rewritten", "files_same", "files_cut"),
    "git_commits": ("commit_sha", "parents", "is_merge", "is_boundary", "author", "author_id", "author_domain",
                    "author_email", "committer", "committer_id", "authored_at", "committed_at",
                    "committed_local", "subject", "body", "files_changed", "additions", "deletions",
                    "files_truncated", "on_default"),
    "git_commit_files": FILE_COLUMNS,
    "git_branch_commits": ("branch", "commit_sha"),
    "git_branch_events": ("branch", "kind", "old_sha", "new_sha", "commits_added"),
    "git_files": TREE_COLUMNS,
    "git_blobs": BLOB_COLUMNS,
}


def sql_file(name: str) -> str:
    return resources.files("askdb").joinpath("sql", name).read_text(encoding="utf-8")


# --- folders --------------------------------------------------------------------------------------

@dataclasses.dataclass
class Paths:
    data: Path
    store: Path
    snapshot: Path
    status: Path
    published: Path
    job_lock: Path
    tree_lock: Path
    clone: Path


def paths(project, source: dict) -> Paths:
    """Every path of one source. `dir` comes from project.yaml, which may be someone else's: the
    same rule as `sources.resolve`, because these folders are removed and replaced."""
    folder = str(source.get("dir", ""))
    if not DIR.fullmatch(folder) or ".." in folder:
        raise RuntimeError("캐시 폴더 이름이 올바르지 않습니다")
    data = project.repodata / folder
    return Paths(data=data, store=data / "store.duckdb", snapshot=data / "snapshot.duckdb",
                 status=data / "status.json", published=data / "published.json",
                 job_lock=data / "job.lock", tree_lock=data / "tree.lock", clone=project.repos / folder)


def prepare(project) -> None:
    """`repodata/` with its `.gitignore` and the salt of `author_id` (created once, never rewritten)."""
    project.repodata.mkdir(parents=True, exist_ok=True)
    ignore = project.repodata / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    path = project.repodata / "salt"
    if not path.exists():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return
        with os.fdopen(fd, "wb") as handle:
            handle.write(os.urandom(32))


def salt(project) -> bytes:
    return (project.repodata / "salt").read_bytes()


def ident_for(key: bytes, mode: str) -> Callable[[str, str], dict]:
    """`(name, email) -> {id, domain, email}` for the commit parser. The address itself is kept
    only for `plain`; the domain for `domain` and `plain`."""
    def ident(name: str, email: str) -> dict:
        address = email.strip().lower()
        text = address if address else "name:" + name.strip().lower()
        domain = address.rpartition("@")[2] if "@" in address else None
        return {"id": hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:16],
                "domain": domain if mode in ("domain", "plain") else None,
                "email": email if mode == "plain" and address else None}
    return ident


# --- status.json ----------------------------------------------------------------------------------

def read_status(p: Paths) -> dict:
    try:
        data = json.loads(p.status.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_status(p: Paths, **fields) -> dict:
    """Merge into status.json and replace it atomically. Only the job process writes it. A string
    that looks like an address (URL) is never written."""
    unknown = [name for name in fields if name not in STATUS_FIELDS]
    if unknown or fields.get("state", "idle") not in STATES:
        raise ValueError("status.json 항목이 올바르지 않습니다")
    for name, value in fields.items():
        if isinstance(value, str) and "://" in value:
            fields[name] = None
    data = {**read_status(p), **fields}
    p.data.mkdir(parents=True, exist_ok=True)
    tmp = p.status.with_name(p.status.name + ".new")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    osdep.replace(tmp, p.status)
    return data


# --- the store ------------------------------------------------------------------------------------

def _columns(names: tuple, rows: list[list]) -> tuple[str, list]:
    """(`SELECT unnest(?::T), ...`, parameters): `rows` turned into one list per column."""
    select = ", ".join(f"unnest(?::{TYPES.get(name, 'VARCHAR')}[])" for name in names)
    return f"SELECT {select}", [[row[i] for row in rows] for i in range(len(names))]


def _ids(con, table: str, values: Iterable[str]) -> None:
    """A temporary one-column table of hashes (lists go in as one parameter, not row by row)."""
    con.execute(f"CREATE OR REPLACE TEMP TABLE {table} (sha VARCHAR)")
    chunk: list[str] = []
    for value in values:
        chunk.append(value)
        if len(chunk) >= 50_000:
            con.execute(f"INSERT INTO {table} SELECT unnest(?)", [chunk])
            chunk = []
    if chunk:
        con.execute(f"INSERT INTO {table} SELECT unnest(?)", [chunk])


class Store:
    """`with Store(path) as store:`; read-write, the schema created on first use."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.con = None

    def __enter__(self) -> "Store":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(self.path))
        try:
            self.con.execute(sql_file("repo_store.sql"))
            self.meta_set(schema_version=SCHEMA_VERSION)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self.con is not None:
            with contextlib.suppress(duckdb.Error):
                self.con.close()
            self.con = None

    @contextlib.contextmanager
    def tx(self):
        """One transaction; rolled back when the block raises."""
        self.con.execute("BEGIN")
        try:
            yield self.con
        except BaseException:
            with contextlib.suppress(duckdb.Error):
                self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    # meta

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.con.execute("SELECT value FROM meta WHERE key = ?", [key]).fetchone()
        return default if row is None else row[0]

    def meta_set(self, con=None, **values) -> None:
        """Set (or, for None, remove) meta keys: inside the caller's transaction when given `con`."""
        def write(c) -> None:
            for key, value in values.items():
                if value is None:
                    c.execute("DELETE FROM meta WHERE key = ?", [key])
                else:
                    c.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                              [key, str(value)])
        if con is not None:
            write(con)
        else:
            with self.tx() as c:
                write(c)

    # reads

    def branches(self) -> dict[str, dict]:
        cursor = self.con.execute("SELECT * FROM git_branches")
        names = [d[0] for d in cursor.description]
        return {row[0]: dict(zip(names, row)) for row in cursor.fetchall()}

    def known(self, hashes: list[str]) -> set[str]:
        found: set[str] = set()
        for start in range(0, len(hashes), CHUNK):
            rows = self.con.execute("SELECT commit_sha FROM git_commits WHERE commit_sha IN (SELECT unnest(?))",
                                    [hashes[start:start + CHUNK]]).fetchall()
            found.update(r[0] for r in rows)
        return found

    def boundaries(self) -> set[str]:
        return {r[0] for r in self.con.execute("SELECT commit_sha FROM git_commits WHERE is_boundary").fetchall()}

    def authors(self, hashes: list[str]) -> dict[str, str | None]:
        found: dict[str, str | None] = {}
        for start in range(0, len(hashes), CHUNK):
            rows = self.con.execute("SELECT commit_sha, author FROM git_commits WHERE commit_sha IN (SELECT unnest(?))",
                                    [hashes[start:start + CHUNK]]).fetchall()
            found.update(rows)
        return found

    def known_blobs(self, shas: Iterable[str]) -> set[str]:
        shas = list(shas)
        found: set[str] = set()
        for start in range(0, len(shas), CHUNK):
            rows = self.con.execute("SELECT blob_sha FROM git_blobs WHERE blob_sha IN (SELECT unnest(?))",
                                    [shas[start:start + CHUNK]]).fetchall()
            found.update(r[0] for r in rows)
        return found

    def trees_pending(self) -> list[str]:
        """Branches whose tree rows are owed (set by `finish`, cleared one by one)."""
        try:
            value = json.loads(self.meta_get("trees_pending") or "[]")
        except ValueError:
            return []
        return [b for b in value if isinstance(b, str)] if isinstance(value, list) else []

    def counts(self) -> dict[str, int]:
        one = lambda table: self.con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        return {"branches": one("git_branches"), "commits": one("git_commits"), "files": one("git_commit_files")}

    def table_hashes(self) -> dict[str, str]:
        """md5 of the ordered rows of every table, without the columns that hold when the job ran."""
        order = {"git_branches": "branch", "git_commits": "commit_sha", "git_commit_files": "commit_sha, path",
                 "git_branch_commits": "branch, commit_sha", "git_branch_events": "branch, kind, old_sha, new_sha",
                 "git_files": "branch, path", "git_blobs": "blob_sha"}
        result = {}
        for table, columns in HASHED.items():
            row = self.con.execute(f"SELECT md5(coalesce(string_agg(CAST(t AS VARCHAR), '|' ORDER BY {order[table]}), '')) "
                                   f"FROM (SELECT {', '.join(columns)} FROM {table}) t").fetchone()
            result[table] = row[0]
        return result

    # writes

    def add_commits(self, rows: list[dict]) -> None:
        """Upsert commits and replace their file rows, in one transaction. Running it twice with the
        same rows changes nothing; `on_default` keeps its value."""
        if not rows:
            return
        columns = ", ".join(COMMIT_COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in COMMIT_COLUMNS[1:])
        commits = [[row.get(c) for c in COMMIT_COLUMNS] for row in rows]
        files = []
        for row in rows:
            seen = set()
            for f in row.get("files", []):
                if f["path"] in seen:  # one row per (commit, path), whatever git printed
                    continue
                seen.add(f["path"])
                files.append([row["commit_sha"], *(f.get(c) for c in FILE_COLUMNS[1:])])
        with self.tx() as con:
            select, params = _columns(COMMIT_COLUMNS, commits)
            con.execute(f"INSERT INTO git_commits ({columns}, on_default) {select}, FALSE "
                        f"ON CONFLICT (commit_sha) DO UPDATE SET {updates}", params)
            con.execute("DELETE FROM git_commit_files WHERE commit_sha IN (SELECT unnest(?))",
                        [[row["commit_sha"] for row in rows]])
            if files:
                select, params = _columns(FILE_COLUMNS, files)
                con.execute(f"INSERT INTO git_commit_files ({', '.join(FILE_COLUMNS)}) {select}", params)

    def replace_files(self, branch: str, rows: list[dict]) -> None:
        """One transaction: the branch's `git_files` rows are replaced by `rows` (one per path)."""
        seen: set[str] = set()
        values = []
        for row in rows:
            if row["path"] in seen:
                continue
            seen.add(row["path"])
            values.append([branch if c == "branch" else row.get(c) for c in TREE_COLUMNS])
        with self.tx() as con:
            con.execute("DELETE FROM git_files WHERE branch = ?", [branch])
            for start in range(0, len(values), CHUNK * 10):
                select, params = _columns(TREE_COLUMNS, values[start:start + CHUNK * 10])
                con.execute(f"INSERT INTO git_files ({', '.join(TREE_COLUMNS)}) {select}", params)

    def add_blobs(self, rows: list[dict]) -> None:
        """Upsert blob rows (content addressed, so the same blob twice is the same row)."""
        unique = {row["blob_sha"]: row for row in rows}
        if not unique:
            return
        updates = ", ".join(f"{c} = excluded.{c}" for c in BLOB_COLUMNS[1:])
        with self.tx() as con:
            select, params = _columns(BLOB_COLUMNS, [[row.get(c) for c in BLOB_COLUMNS] for row in unique.values()])
            con.execute(f"INSERT INTO git_blobs ({', '.join(BLOB_COLUMNS)}) {select} "
                        f"ON CONFLICT (blob_sha) DO UPDATE SET {updates}", params)

    def set_tree_stats(self, branch: str, files_same: int | None, files_cut: bool) -> None:
        """Record how a branch's tree was stored and take it off `trees_pending` (one transaction)."""
        with self.tx() as con:
            con.execute("UPDATE git_branches SET files_same = ?, files_cut = ? WHERE branch = ?",
                        [files_same, files_cut, branch])
            left = [b for b in self.trees_pending() if b != branch]
            self.meta_set(con, trees_pending=json.dumps(left) if left else None)

    def prune_blobs(self) -> int:
        """Delete blobs no `git_files` row refers to; returns how many went."""
        with self.tx() as con:
            gone = con.execute("SELECT count(*) FROM git_blobs WHERE blob_sha NOT IN "
                               "(SELECT blob_sha FROM git_files WHERE blob_sha IS NOT NULL)").fetchone()[0]
            con.execute("DELETE FROM git_blobs WHERE blob_sha NOT IN "
                        "(SELECT blob_sha FROM git_files WHERE blob_sha IS NOT NULL)")
        return gone

    def finish(self, *, branches: list[dict], deleted: list[str], events: list[dict],
               membership: dict[str, list[str]], meta: dict, on_default_all: list[str] | None = None,
               on_default_add: list[str] = (), event_cap: int = EVENT_CAP,
               trees_pending: list[str] | None = None) -> None:
        """The one transaction in which watermarks move (§3.2 step 6). `trees_pending` (when given)
        is the list of branches whose tree rows are owed from now on (§3.2 step 8); `trees_done`
        records that this was registered."""
        columns = ", ".join(BRANCH_COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in BRANCH_COLUMNS[1:] if c != "first_seen_at")
        with self.tx() as con:
            if branches:
                con.executemany(f"INSERT INTO git_branches ({columns}) VALUES ({', '.join('?' * len(BRANCH_COLUMNS))}) "
                                f"ON CONFLICT (branch) DO UPDATE SET {updates}",
                                [[b.get(c) for c in BRANCH_COLUMNS] for b in branches])
            if deleted:
                con.execute("DELETE FROM git_branches WHERE branch IN (SELECT unnest(?))", [list(deleted)])
                con.execute("DELETE FROM git_branch_commits WHERE branch IN (SELECT unnest(?))", [list(deleted)])
                con.execute("DELETE FROM git_files WHERE branch IN (SELECT unnest(?))", [list(deleted)])
            if events:
                con.executemany(f"INSERT INTO git_branch_events ({', '.join(chr(34) + c + chr(34) for c in EVENT_COLUMNS)}) VALUES "
                                f"({', '.join('?' * len(EVENT_COLUMNS))}) ON CONFLICT DO NOTHING",
                                [[e.get(c) for c in EVENT_COLUMNS] for e in events])
                con.execute("DELETE FROM git_branch_events WHERE (branch, \"at\", kind) IN "
                            "(SELECT branch, \"at\", kind FROM git_branch_events ORDER BY \"at\" DESC, branch, kind OFFSET ?)",
                            [event_cap])
            if membership:
                con.execute("DELETE FROM git_branch_commits WHERE branch IN (SELECT unnest(?))", [list(membership)])
                pairs = [[b, sha] for b, shas in membership.items() for sha in dict.fromkeys(shas)]
                if pairs:
                    select, params = _columns(("branch", "commit_sha"), pairs)
                    con.execute(f"INSERT INTO git_branch_commits {select}", params)
            if on_default_all is not None:
                _ids(con, "_default", on_default_all)
                con.execute("UPDATE git_commits SET on_default = (commit_sha IN (SELECT sha FROM _default)) "
                            "WHERE on_default IS DISTINCT FROM (commit_sha IN (SELECT sha FROM _default))")
                con.execute("DROP TABLE _default")
            elif on_default_add:
                _ids(con, "_default", on_default_add)
                con.execute("UPDATE git_commits SET on_default = TRUE WHERE commit_sha IN (SELECT sha FROM _default)")
                con.execute("DROP TABLE _default")
            self.meta_set(con, **meta)
            if trees_pending is not None:
                owed = sorted(set(trees_pending))
                self.meta_set(con, trees_pending=json.dumps(owed) if owed else None, trees_done=TREES_VERSION)

    def delete_unreachable(self, reachable: set[str]) -> int:
        """Remove commits no current head reaches, with their file and branch rows. Never with an
        empty set."""
        if not reachable:
            return 0
        with self.tx() as con:
            _ids(con, "_reach", reachable)
            gone = con.execute("SELECT count(*) FROM git_commits WHERE commit_sha NOT IN (SELECT sha FROM _reach)").fetchone()[0]
            for table in ("git_commit_files", "git_branch_commits", "git_commits"):
                con.execute(f"DELETE FROM {table} WHERE commit_sha NOT IN (SELECT sha FROM _reach)")
            con.execute("DROP TABLE _reach")
        return gone


def snapshot(p: Paths, store: Store) -> str:
    """§3.2 step 10: a consistent copy of the store, put in place atomically. Closes `store`."""
    ident = uuid.uuid4().hex
    store.meta_set(snapshot_id=ident, snapshot_pending="1")
    store.con.execute("CHECKPOINT")
    store.close()
    new = p.snapshot.with_name(p.snapshot.name + ".new")
    shutil.copyfile(p.store, new)
    osdep.replace(new, p.snapshot)
    return ident
