"""Repository analytics, the build side (design repo-analytics §1.1, §1.2, §3.3 "Full build").

A full build takes the git tables from each source's `snapshot.duckdb` (made by the repository job,
never by the build), so they never need the network. `resolve` is what ingest calls instead of
`sources.resolve` for a source with `analytics:`; `load` and `describe` are the two calls of
`model.build_warehouse`. All of it is entered only for a source that has `analytics:`."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import duckdb

from . import config, osdep, repo_store, repo_sync, sources, wiki
from .db import LOCKED
from .ingest import DATA_EXT, MEDIA_TABLE, Loader, lit, load_entries, source_entries

TABLES = ("git_branches", "git_commits", "git_commit_files", "git_branch_commits", "git_branch_events",
          "git_files", "git_blobs")
ORIGIN = "저장소 분석"
OLD_ORIGIN = ".git (commit log)"
INLINE_BUDGET = 600
BUSY_NOTE = "저장소 받는 중: 지금까지 받은 데이터로 만들었습니다"
WHERE = "(저장소 분석)"
UNREADABLE = "저장소 분석 자료를 읽지 못했습니다"
CHANGED = "설정이 바뀌어 다시 받는 중입니다"
ALIAS = "repo_snap"
REFRESH = "저장소 분석 (동기화 때 갱신)"

# The store's columns in the store's order (askdb/sql/repo_store.sql); raw tables put `source` first.
COLUMNS: dict[str, list[tuple[str, str]]] = {
    "git_branches": [("branch", "VARCHAR"), ("name", "VARCHAR"), ("head_sha", "VARCHAR"),
                     ("head_at", "TIMESTAMP"), ("head_author", "VARCHAR"), ("is_default", "BOOLEAN"),
                     ("ahead", "INTEGER"), ("behind", "INTEGER"), ("merged", "BOOLEAN"),
                     ("first_seen_at", "TIMESTAMP"), ("changed_at", "TIMESTAMP"), ("rewritten", "INTEGER"),
                     ("files_same", "INTEGER"), ("files_cut", "BOOLEAN")],
    "git_commits": [("commit_sha", "VARCHAR"), ("parents", "VARCHAR[]"), ("is_merge", "BOOLEAN"),
                    ("is_boundary", "BOOLEAN"), ("author", "VARCHAR"), ("author_id", "VARCHAR"),
                    ("author_domain", "VARCHAR"), ("author_email", "VARCHAR"), ("committer", "VARCHAR"),
                    ("committer_id", "VARCHAR"), ("authored_at", "TIMESTAMP"), ("committed_at", "TIMESTAMP"),
                    ("committed_local", "TIMESTAMP"), ("subject", "VARCHAR"), ("body", "VARCHAR"),
                    ("files_changed", "INTEGER"), ("additions", "INTEGER"), ("deletions", "INTEGER"),
                    ("files_truncated", "BOOLEAN"), ("on_default", "BOOLEAN")],
    "git_commit_files": [("commit_sha", "VARCHAR"), ("path", "VARCHAR"), ("old_path", "VARCHAR"),
                         ("change", "VARCHAR"), ("additions", "INTEGER"), ("deletions", "INTEGER"),
                         ("is_binary", "BOOLEAN"), ("folder", "VARCHAR"), ("top_folder", "VARCHAR"),
                         ("ext", "VARCHAR"), ("language", "VARCHAR")],
    "git_branch_commits": [("branch", "VARCHAR"), ("commit_sha", "VARCHAR")],
    "git_branch_events": [("branch", "VARCHAR"), ("at", "TIMESTAMP"), ("kind", "VARCHAR"),
                          ("old_sha", "VARCHAR"), ("new_sha", "VARCHAR"), ("commits_added", "INTEGER")],
    "git_files": [("branch", "VARCHAR"), ("path", "VARCHAR"), ("blob_sha", "VARCHAR"), ("mode", "VARCHAR"),
                  ("folder", "VARCHAR"), ("top_folder", "VARCHAR"), ("ext", "VARCHAR")],
    "git_blobs": [("blob_sha", "VARCHAR"), ("bytes", "BIGINT"), ("lines", "BIGINT"), ("is_binary", "BOOLEAN"),
                  ("language", "VARCHAR"), ("is_lfs_pointer", "BOOLEAN")],
}
# Content addressed: one row per blob in the whole project, so no `source` column.
NO_SOURCE = ("git_blobs",)
# Tables a snapshot made before R2 does not have (a build then leaves them empty).
NEWER = ("git_files", "git_blobs")
RAW_DDL = {table: f"CREATE TABLE raw.{table} (" + ("" if table in NO_SOURCE else "source VARCHAR, ")
                  + ", ".join(f'"{name}" {kind}' for name, kind in columns) + ")"
           for table, columns in COLUMNS.items()}
# What the analyst does not see of the store's own columns.
HIDDEN = {"git_branches": ("name",)}
ORDER = {"git_commit_files": " ORDER BY commit_sha", "git_files": " ORDER BY branch, path"}

FIXED = {
    "git_commits": ("저장소 커밋 (모든 브랜치, 저장소마다 커밋 1행)", "저장소(source)·커밋(commit_sha) 1건"),
    "git_commit_files": ("커밋마다 바뀐 파일 (병합 커밋 제외)", "source·commit_sha·path 1건"),
    "git_branches": ("추적 중인 원격 브랜치와 반영 위치", "source·branch 1건"),
    "git_branch_commits": ("기본 브랜치에 없는 브랜치 커밋", "source·branch·commit_sha 1건"),
    "git_branch_events": ("askdb 가 관찰한 브랜치 변화(생성·전진·다시 씀·삭제)", "source·branch·시각·종류 1건"),
    "git_files": ("브랜치 끝 시점의 파일 목록(모든 브랜치의 전체 목록)", "source·branch·path 1건"),
    "git_blobs": ("파일 내용 1건당 1행(크기·줄 수·바이너리 여부·언어). 내용이 같으면 한 행을 함께 쓴다", "blob_sha 1건"),
}
SOURCE = "저장소 이름(project.yaml 의 자료 이름). 다른 git 표와 조인할 때 키와 함께 쓴다"
SHA = "커밋 해시(40자)"
CHANGE_LINES = "NULL 이면 바이너리이거나 병합 커밋이거나 이력 경계라 줄 수를 알 수 없다"
DESCRIPTIONS = {
    "git_commits": {
        "source": SOURCE, "commit_sha": SHA,
        "parents": "부모 커밋 해시 목록",
        "is_merge": "부모가 둘 이상인 병합 커밋",
        "is_boundary": "받은 이력의 가장 오래된 커밋(이력을 잘라 받은 경우). 변경 줄 수는 NULL",
        "author": "작성자 표시 이름(.mailmap 반영). 사람을 묶을 때는 author_id 를 쓴다",
        "author_id": "작성자 주소의 솔트 해시. 같은 사람의 여러 표시 이름을 하나로 묶는다",
        "author_domain": "작성자 메일 도메인. 설정에 따라 NULL",
        "author_email": "작성자 메일 주소. emails: plain 일 때만 채워지고 아니면 NULL",
        "committer": "커미터 표시 이름", "committer_id": "커미터 주소의 솔트 해시",
        "authored_at": "작성 시각(UTC)", "committed_at": "커밋 시각(UTC). 기간 비교에 쓴다",
        "committed_local": "커밋에 적힌 현지 시각. 월·요일·시간대별 집계에 쓴다",
        "subject": "커밋 메시지 첫 줄(비밀값은 가려짐)",
        "body": "커밋 메시지 본문(비밀값은 가려짐, 4000자까지, 잘리면 …(잘림) 표시)",
        "files_changed": "바뀐 파일 수(행 수 제한과 무관한 전체). 병합 커밋·이력 경계는 NULL",
        "additions": f"추가된 줄 수 합계. {CHANGE_LINES}", "deletions": f"삭제된 줄 수 합계. {CHANGE_LINES}",
        "files_truncated": "바뀐 파일이 5000개를 넘어 git_commit_files 에는 앞 5000개만 있음",
        "on_default": "기본 브랜치에서 닿는 커밋(true). 다른 브랜치에만 있으면 false",
        "url": "커밋을 웹에서 보는 주소. 호스트 형식을 모르면 NULL",
    },
    "git_commit_files": {
        "source": SOURCE, "commit_sha": SHA + ". git_commits 와 조인",
        "path": "바뀐 파일의 (새) 경로", "old_path": "이름이 바뀌거나 복사된 파일의 이전 경로",
        "change": "A 추가 · M 수정 · D 삭제 · R 이름 변경 · C 복사 · T 형식 변경",
        "additions": "추가된 줄 수. NULL 이면 바이너리", "deletions": "삭제된 줄 수. NULL 이면 바이너리",
        "is_binary": "바이너리 파일", "folder": "파일이 있는 폴더", "top_folder": "최상위 폴더(루트 파일은 NULL 또는 빈 값)",
        "ext": "확장자", "language": "확장자로 정한 언어(모르면 기타)",
    },
    "git_branches": {
        "source": SOURCE, "branch": "브랜치 이름(refs/heads/ 제외)",
        "head_sha": "브랜치 끝 커밋. 여기까지의 모든 커밋이 git_commits 에 있다",
        "head_at": "끝 커밋의 커미터 시각(UTC)", "head_author": "끝 커밋 작성자",
        "is_default": "원격 저장소의 기본 브랜치",
        "ahead": "기본 브랜치에 없는 이 브랜치의 커밋 수", "behind": "이 브랜치에 없는 기본 브랜치의 커밋 수",
        "merged": "ahead 가 0 이고 기본 브랜치가 아님(이미 기본 브랜치에 반영됨)",
        "first_seen_at": "askdb 가 처음 본 시각", "changed_at": "askdb 가 끝 커밋이 움직인 것을 마지막으로 본 시각",
        "rewritten": "이력이 바뀐(강제 푸시) 횟수",
        "files_same": "기본 브랜치와 내용이 같아 따로 저장하지 않은 파일 수(기본 브랜치는 NULL). model.git_files 가 전체 목록을 돌려준다",
        "files_cut": "기본 브랜치와 다른 파일이 20만 개를 넘어 파일 목록을 저장하지 않은 브랜치(true). 이 브랜치는 model.git_files 에 행이 없다",
    },
    "git_branch_commits": {
        "source": SOURCE, "branch": "브랜치 이름", "commit_sha": SHA + ". git_commits 와 조인",
    },
    "git_branch_events": {
        "source": SOURCE, "branch": "브랜치 이름", "at": "askdb 가 관찰한 시각(UTC)",
        "kind": "created 생성 · advanced 전진 · rewritten 이력 다시 씀 · deleted 삭제",
        "old_sha": "이전 끝 커밋", "new_sha": "새 끝 커밋", "commits_added": "새로 들어온 커밋 수",
    },
    "git_files": {
        "source": SOURCE, "branch": "브랜치 이름. 한 브랜치의 전체 파일 목록은 source 와 branch 로 고른다",
        "path": "저장소 루트부터의 파일 경로(글자로만 저장, 파일을 열지 않는다)",
        "blob_sha": "파일 내용 해시. git_blobs 와 조인. 서브모듈은 가리키는 커밋 해시라 git_blobs 에 없다",
        "mode": "file 일반 · exec 실행 · link 심볼릭 링크 · submodule 서브모듈",
        "folder": "파일이 있는 폴더", "top_folder": "최상위 폴더(루트 파일은 빈 값)", "ext": "확장자(소문자)",
    },
    "git_blobs": {
        "blob_sha": "파일 내용 해시(40자). git_files.blob_sha 와 조인. 저장소·브랜치와 무관한 내용 기준 키",
        "bytes": "크기(바이트)", "lines": "줄 수. NULL 이면 바이너리이거나 1 MB 를 넘어 읽지 않은 파일",
        "is_binary": "앞 8 KB 안에 NUL 이 있어 바이너리로 본 파일. 1 MB 를 넘어 읽지 않은 파일은 false",
        "language": "처음 본 경로의 확장자로 정한 언어(모르면 기타)",
        "is_lfs_pointer": "Git LFS 포인터 파일(실제 내용은 저장소에 없고 포인터만 있다)",
    },
}
JOINS = (("git_commit_files", "commit_sha", "git_commits", "commit_sha"),
         ("git_branch_commits", "commit_sha", "git_commits", "commit_sha"),
         ("git_branches", "head_sha", "git_commits", "commit_sha"),
         ("git_files", "blob_sha", "git_blobs", "blob_sha"))
# model.git_files: the full tree of every branch. A non-default branch stores only its differences
# from the default's tree (a deleted path is a row with no blob), so the default's rows it does not
# override are added back; a branch whose differences were too many (files_cut) has none.
FILES_VIEW = """CREATE OR REPLACE VIEW model.git_files AS
SELECT source, branch, path, blob_sha, mode, folder, top_folder, ext FROM raw.git_files WHERE blob_sha IS NOT NULL
UNION ALL
SELECT b.source, b.branch, d.path, d.blob_sha, d.mode, d.folder, d.top_folder, d.ext
FROM raw.git_branches b
JOIN raw.git_branches db ON db.source = b.source AND db.is_default
JOIN raw.git_files d ON d.source = b.source AND d.branch = db.branch
WHERE NOT b.is_default AND NOT coalesce(b.files_cut, false)
  AND NOT EXISTS (SELECT 1 FROM raw.git_files o WHERE o.source = b.source AND o.branch = b.branch AND o.path = d.path)"""


# --- which sources -------------------------------------------------------------------------------

def analytics_sources(project) -> list[tuple[dict, dict]]:
    """(source, settings) of the github sources with valid `analytics:`; a bad one is left to ingest."""
    out = []
    for source in project.load()["sources"]:
        if source.get("type") != "github":
            continue
        try:
            settings = config.analytics(source)
        except ValueError:
            continue
        if settings is not None:
            out.append((source, settings))
    return out


def has_snapshot(project, source: dict) -> bool:
    try:
        return repo_store.paths(project, source).snapshot.is_file()
    except RuntimeError:
        return False


# --- the hand-off used by ingest -----------------------------------------------------------------

def resolve(project, source: dict, pull: bool, progress, report) -> Path:
    """The directory to ingest for a source with `analytics:`. Runs the repository job inline (with
    the time budget) when asked to pull or when there is no clone yet; whatever stops it leaves the
    snapshot and the clone as they were."""
    p = repo_store.paths(project, source)
    if pull or not p.clone.exists():
        name = source["name"]

        def forward(event: dict) -> None:
            if progress:
                progress({**event, "stage": "pull", "source": name})

        try:
            result = repo_sync.run(project, source, progress=forward, budget=INLINE_BUDGET)
        except repo_sync.Busy:
            report(WHERE, BUSY_NOTE)
        except repo_sync.NeedsReset as exc:
            report(WHERE, str(exc))
        except repo_sync.JobError as exc:
            raise RuntimeError(exc.message) from None
        except ValueError as exc:
            raise RuntimeError(str(exc)) from None
        else:
            if not result.get("complete", True):
                report(WHERE, BUSY_NOTE)
    if not (p.clone / ".git").exists():
        raise RuntimeError("저장소를 아직 받지 못했습니다.")
    return p.clone


@contextlib.contextmanager
def tree_lock(project, source: dict, wait: float = 30):
    """Hold `tree.lock` while the working tree is read. Yields False when it could not be had in
    `wait` seconds (the caller reads the tree as it is)."""
    p = repo_store.paths(project, source)
    p.data.mkdir(parents=True, exist_ok=True)
    with open(p.tree_lock, "a+", newline="\n") as handle:
        held = False
        deadline = time.monotonic() + wait
        while True:
            try:
                osdep.lock(handle)
                held = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.5)
        try:
            yield held
        finally:
            if held:
                osdep.unlock(handle)


# --- web address of a commit ---------------------------------------------------------------------

def web_base(url: str) -> str | None:
    """`https://host/owner/repo` for a clone address whose host layout is known, else None. Anything
    with a user name other than `git` before the host is dropped."""
    text = str(url or "").strip()
    scp = re.fullmatch(r"git@([A-Za-z0-9.-]+):([\w./-]+)", text)
    if scp:
        return _join(f"https://{scp[1]}", scp[2])
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or parts.scheme not in ("https", "http", "ssh") or parts.query or parts.fragment:
        return None
    userinfo = parts.netloc.rpartition("@")[0] if "@" in parts.netloc else ""
    if parts.scheme == "ssh":
        if userinfo != "git":
            return None
        netloc = host
    else:
        if userinfo:
            return None
        netloc = host + (f":{port}" if port else "")
    return _join(f"https://{netloc}", parts.path)


def _join(base: str, path: str) -> str | None:
    path = path.strip("/").removesuffix(".git").strip("/")
    if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", path) or ".." in path:
        return None
    return f"{base}/{path}"


# --- state: what the warehouse holds of each source ----------------------------------------------

def ensure_state(con) -> None:
    """`agents.repo_state`, for a warehouse built before there was one (the definition is the one in
    agents_schema.sql)."""
    from .model import sql_file  # model imports this module

    con.execute("CREATE SCHEMA IF NOT EXISTS agents")
    if con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'agents' "
                   "AND table_name = 'repo_state'").fetchone()[0]:
        return
    for statement in duckdb.extract_statements(sql_file("agents_schema.sql")):
        if "agents.repo_state" in statement.query:
            con.execute(statement.query)


def clone_head(project, source: dict) -> str | None:
    """The commit the working tree of the clone is at (no network), or None."""
    try:
        out = sources.git(["log", "-1", "--format=%H", "HEAD"], cwd=repo_store.paths(project, source).clone,
                          timeout=60).strip()
    except (RuntimeError, OSError):
        return None
    return out if sources.HEX40.fullmatch(out) else None


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def snapshot_meta(project, source: dict, key: str) -> str | None:
    """One `meta` value of a source's snapshot, read without ATTACH; None when there is none."""
    try:
        con = duckdb.connect(str(repo_store.paths(project, source).snapshot), read_only=True)
    except (duckdb.Error, RuntimeError):
        return None
    try:
        row = con.execute("SELECT value FROM meta WHERE key = ?", [key]).fetchone()
    except duckdb.Error:
        return None
    finally:
        con.close()
    return row[0] if row else None


def snapshot_id(project, source: dict) -> str | None:
    """`snapshot_id` of a source's snapshot, read without ATTACH; None when there is none."""
    return snapshot_meta(project, source, "snapshot_id")


def current_snapshot(project, source: dict, settings: dict) -> bool:
    """False when the snapshot was made with other analytics settings than the source has now (it
    is not taken in; the job runs again). A snapshot that names no settings is let through."""
    found = snapshot_meta(project, source, "settings_hash")
    return found is None or found == repo_sync.settings_hash(settings)


def stale_sources(project) -> list[str]:
    """Names of the sources whose snapshot is not the one the warehouse was last given. Reads the
    warehouse and the snapshots read only."""
    # The configuration of `db.run_query`: DuckDB refuses a second one for a file this process has open.
    con = duckdb.connect(str(project.warehouse), read_only=True, config=LOCKED)
    try:
        try:
            published = dict(con.execute("SELECT source, snapshot_id FROM agents.repo_state").fetchall())
        except duckdb.Error:  # built before agents.repo_state
            published = {}
    finally:
        con.close()
    names = []
    for source, settings in analytics_sources(project):
        current = snapshot_id(project, source)
        if current is not None and current != published.get(source["name"]) \
                and current_snapshot(project, source, settings):
            names.append(source["name"])
    return names


# --- load (before enable_external_access=false) ---------------------------------------------------

def read_snapshot(con, project, source: dict, replace: bool = False) -> tuple[bool, str | None]:
    """Copy one source's tables from its snapshot into raw.git_*, all or nothing. `replace`: the
    source's rows are deleted first (every DELETE names the source). Returns (copied, the
    snapshot's id as read from the file that was copied)."""
    p = repo_store.paths(project, source)
    name = source["name"]
    try:
        con.execute(f"ATTACH {lit(str(p.snapshot))} AS {ALIAS} (READ_ONLY)")
    except (duckdb.Error, OSError):
        return False, None
    try:
        con.execute("BEGIN")
        try:
            row = con.execute(f"SELECT value FROM {ALIAS}.meta WHERE key = 'snapshot_id'").fetchone()
            have = {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = ?",
                                              [ALIAS]).fetchall()}
            for table, columns in COLUMNS.items():
                if table not in NO_SOURCE and replace:
                    con.execute(f"DELETE FROM raw.{table} WHERE source = ?", [name])
                if table in NEWER and table not in have:
                    continue  # a snapshot from before trees: empty tables until the next job run
                names = ", ".join(f'"{c}"' for c, _ in columns)
                if table in NO_SOURCE:
                    con.execute(f"INSERT INTO raw.{table} SELECT {names} FROM {ALIAS}.{table} "
                                f"WHERE blob_sha NOT IN (SELECT blob_sha FROM raw.{table})")
                    continue
                con.execute(f"INSERT INTO raw.{table} SELECT {lit(name)}, {names} "
                            f"FROM {ALIAS}.{table}{ORDER.get(table, '')}")
            con.execute("COMMIT")
            return True, row[0] if row else None
        except (duckdb.Error, OSError):
            with contextlib.suppress(duckdb.Error):
                con.execute("ROLLBACK")
            return False, None
    finally:
        with contextlib.suppress(duckdb.Error):
            con.execute(f"DETACH {ALIAS}")


def create_views(con, chosen: list[dict]) -> None:
    """The model.git_* views. `chosen`: the sources whose rows are in raw.git_* (their commit
    address is built from the clone address)."""
    for table, columns in COLUMNS.items():
        hidden = HIDDEN.get(table)
        if table in ("git_commits", "git_files"):
            continue
        exclude = f" EXCLUDE ({', '.join(hidden)})" if hidden else ""
        con.execute(f"CREATE OR REPLACE VIEW model.{table} AS SELECT *{exclude} FROM raw.{table}")
    con.execute(FILES_VIEW)
    bases = ", ".join(f"({lit(s['name'])}, " + (lit(b) if (b := web_base(s.get('url'))) else "CAST(NULL AS VARCHAR)") + ")"
                      for s in chosen)
    con.execute("CREATE OR REPLACE VIEW model.git_commits AS SELECT c.*, w.base || '/commit/' || c.commit_sha AS url "
                f"FROM raw.git_commits c LEFT JOIN (VALUES {bases}) w(source, base) ON c.source = w.source")


def keep_published(con, names: set[str], previous_tables: set[str], described: list[tuple]) -> dict[str, str | None]:
    """Copy the already published repository rows of unopened sources."""
    if "agents.repo_state" not in previous_tables:
        return {}
    sources = con.execute("SELECT source FROM previous.agents.repo_state WHERE source IN (SELECT unnest(?::VARCHAR[]))",
                          [sorted(names)]).fetchall()
    if not sources:
        return {}
    kept = [name for name, in sources]
    for table, ddl in RAW_DDL.items():
        con.execute(ddl)
        if f"raw.{table}" not in previous_tables:
            continue
        if table in NO_SOURCE:
            con.execute(f"INSERT INTO raw.{table} BY NAME SELECT * FROM previous.raw.{table} "
                        "WHERE blob_sha IN (SELECT blob_sha FROM raw.git_files)")
        else:
            con.execute(f"INSERT INTO raw.{table} BY NAME SELECT * FROM previous.raw.{table} "
                        "WHERE source IN (SELECT unnest(?::VARCHAR[]))", [kept])
    con.execute("INSERT INTO agents.repo_state BY NAME SELECT * FROM previous.agents.repo_state "
                "WHERE source IN (SELECT unnest(?::VARCHAR[]))", [kept])
    views = {source: name for name, source, origin in described
             if origin == OLD_ORIGIN and f"raw.{name}" not in previous_tables}
    return {name: views.get(name) for name in kept}


def load(con, project, loader) -> list[tuple[str, str]]:
    """Fill raw.git_* from the snapshots and create the model views. Returns [(view name, source)]
    of the compatibility views. Records what was loaded in agents.repo_state. Nothing at all runs
    for a project without analytics."""
    chosen = analytics_sources(project)
    held = getattr(getattr(loader, "cache", None), "held_repos", {})
    if not chosen and not held:
        return []
    # A source whose old commit table was already built took the old path in ingest (it had no
    # snapshot then): it gets the git tables at the next build, never both.
    old = {t["source"] for t in loader.tables if t.get("origin") == OLD_ORIGIN}
    todo = []
    for source, settings in chosen:
        if source["name"] in getattr(loader, "retained_sources", ()):
            continue
        if source["name"] in old or not has_snapshot(project, source):
            continue
        if current_snapshot(project, source, settings):
            todo.append(source)
        else:
            loader.skipped.append({"source": source["name"], "path": WHERE, "reason": CHANGED})
    if not todo and not held:
        return []
    ensure_state(con)
    if not held:
        for ddl in RAW_DDL.values():
            con.execute(ddl)
    loaded = []
    for source in todo:
        copied, ident = read_snapshot(con, project, source)
        if copied:
            loaded.append(source)
            moment = utc_now()
            con.execute("INSERT INTO agents.repo_state VALUES (?, ?, ?, ?, false)",
                        [source["name"], ident, (getattr(loader, "repo_heads", None) or {}).get(source["name"])
                         or clone_head(project, source), moment])
            # published.json is written after the swap (model.build_warehouse), never before.
            if not hasattr(loader, "repo_published"):
                loader.repo_published = {}
            loader.repo_published[source["name"]] = {
                "snapshot_id": ident, "published_at": moment.isoformat(timespec="seconds") + "Z", "needs_full": False}
        else:
            loader.skipped.append({"source": source["name"], "path": WHERE, "reason": UNREADABLE})
    retained = [source for source in project.load()["sources"] if source["name"] in held]
    create_views(con, [*retained, *todo])
    compat = []
    for source in [*retained, *loaded]:
        view = held.get(source["name"]) or loader.name(source["name"], "git_commits")
        con.execute(f'CREATE VIEW model."{view}" AS SELECT commit_sha AS sha, author, '
                    "strftime(committed_at, '%Y-%m-%dT%H:%M:%S') || '+00:00' AS committed_at, subject, "
                    "files_changed, additions AS insertions, deletions "
                    f"FROM model.git_commits WHERE source = {lit(source['name'])} AND on_default")
        compat.append((view, source["name"]))
    return compat


# --- describe (right after write_agents) ----------------------------------------------------------

def describe(con, project, compat: list[tuple[str, str]]) -> None:
    """The fixed agents.tables / agents.columns / agents.joins rows of the git views."""
    if not analytics_sources(project):
        return
    present = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'model' "
        "AND table_name LIKE 'git\\_%' ESCAPE '\\'").fetchall()}
    if not present:
        return
    overrides = project.load_overrides()
    for table in TABLES:
        if table not in present:
            continue
        full = f"model.{table}"
        if full not in overrides["tables"]:
            description, grain = FIXED[table]
            con.execute("UPDATE agents.tables SET description = ?, grain = ?, refresh = ?, source = NULL, "
                        "origin = ?, status = 'reviewed' WHERE table_name = ?",
                        [description, grain, REFRESH, ORIGIN, full])
        for column, text in DESCRIPTIONS.get(table, {}).items():
            if f"{full}.{column}" not in overrides["columns"]:
                con.execute("UPDATE agents.columns SET description = ?, status = 'reviewed' "
                            "WHERE table_name = ? AND column_name = ?", [text, full, column])
    con.execute("DELETE FROM agents.joins WHERE status = 'inferred' AND "
                "(left_table LIKE 'model.git\\_%' ESCAPE '\\' OR right_table LIKE 'model.git\\_%' ESCAPE '\\')")
    for left, left_column, right, right_column in JOINS:
        if left not in present or right not in present:
            continue
        exists = con.execute("SELECT count(*) FROM agents.joins WHERE left_table = ? AND left_column = ? "
                             "AND right_table = ? AND right_column = ?",
                             [f"model.{left}", left_column, f"model.{right}", right_column]).fetchone()[0]
        if not exists:
            con.execute("INSERT INTO agents.joins VALUES (?,?,?,?,'many_to_one',NULL,'reviewed')",
                        [f"model.{left}", left_column, f"model.{right}", right_column])
    for view, name in compat:
        full = f"model.{view}"
        if full in overrides["tables"]:
            continue
        con.execute("UPDATE agents.tables SET description = ?, source = ?, origin = ?, status = 'draft' "
                    "WHERE table_name = ?",
                    [f"{name} 의 기본 브랜치 커밋 (이전 형식 호환용, 집계는 model.git_commits 사용)", name,
                     OLD_ORIGIN, full])


# --- publish (on a copy of the warehouse, inside model.patch_locked) --------------------------------

TREE_WAIT = 30  # seconds to wait for tree.lock before the documents are left to a full build
PATHS = "publish_paths"
# Every statement names the source and the path: `WHERE source = ? AND path IN (SELECT path FROM publish_paths)`.
PATH_DELETES = (
    "DELETE FROM docs.terms WHERE chunk_id IN (SELECT chunk_id FROM docs.chunks WHERE source = ? "
    f"AND path IN (SELECT path FROM {PATHS}))",
    f"DELETE FROM docs.chunks WHERE source = ? AND path IN (SELECT path FROM {PATHS})",
    f"DELETE FROM docs.files WHERE source = ? AND path IN (SELECT path FROM {PATHS})",
    f"DELETE FROM docs.media WHERE source = ? AND path IN (SELECT path FROM {PATHS})",
    # a note of a file is its path, or `path:lines` for the lines that were redacted
    f"DELETE FROM agents.skipped AS s WHERE s.source = ? AND EXISTS (SELECT 1 FROM {PATHS} t "
    "WHERE s.path = t.path OR starts_with(s.path, t.path || ':'))",
)


class Unchanged(Exception):
    """Raised inside the change when there was nothing to publish: the copy is dropped, no swap."""

    def __init__(self, result: dict):
        super().__init__("nothing to publish")
        self.result = result


def name_status(text: str) -> tuple[list[str], list[str]]:
    """(added or changed paths, deleted paths) of `diff --name-status -z --no-renames`."""
    parts = text.split("\0")
    changed, deleted = [], []
    for status, path in zip(parts[0::2], parts[1::2]):
        (deleted if status == "D" else changed).append(path)
    return changed, deleted


def refresh_paths(project, con, source: dict, changed: list[str], deleted: list[str], progress=None) -> dict:
    """Make the documents of `source` right for the paths that changed between two heads: delete
    what the warehouse holds of them, read the added and changed ones again from the working tree
    (the exclude and include rules, secret files and redaction of a full build apply) and index the
    new chunks. The path of a table-producing file is not touched at all: `needs_full`. Returns
    {"paths": n, "skipped": [rows], "needs_full": bool}."""
    from . import model  # model imports this module

    name = source["name"]
    tables = {p for p in (*changed, *deleted) if PurePosixPath(p).suffix.lower() in DATA_EXT or "�" in p}
    todo = [p for p in dict.fromkeys((*changed, *deleted)) if p not in tables]
    wanted = {p for p in changed if p not in tables}
    con.execute(f"CREATE TABLE IF NOT EXISTS {MEDIA_TABLE}")  # a warehouse built before 0.7b
    con.execute(f"CREATE OR REPLACE TEMP TABLE {PATHS} (path VARCHAR)")
    con.execute(f"INSERT INTO {PATHS} SELECT unnest(?::VARCHAR[])", [todo])
    for sql in PATH_DELETES:
        con.execute(sql, [name])
    con.execute(f"DROP TABLE {PATHS}")
    after = con.execute("SELECT coalesce(max(chunk_id), 0) FROM docs.chunks").fetchone()[0]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        loader = Loader(con, Path(tmp))  # set up as model.append does
        loader.names = {n for n, in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw'").fetchall()}
        loader.chunk_id = after
        loader.tables = [{"table": table.split(".", 1)[1], "source": owner, "origin": origin}
                         for table, owner, origin in con.execute(
                             "SELECT table_name, source, origin FROM agents.tables WHERE source IS NOT NULL").fetchall()]
        loader.options[name] = source
        entries = source_entries(project, source, repo_store.paths(project, source).clone,
                                 lambda path, reason: loader.skipped.append(
                                     {"source": name, "path": path, "reason": reason}))
        load_entries(loader, name, [e for e in entries if e[1] in wanted], set(), progress)
    model.index_chunks(con, after)
    for item in loader.skipped:
        if item["path"] == "(include)":  # a count: the newest one replaces the older
            con.execute("DELETE FROM agents.skipped WHERE source = ? AND path = '(include)'", [name])
        row = [item["source"], item["path"], item["reason"]]
        con.execute("INSERT INTO agents.skipped SELECT ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM "
                    "agents.skipped WHERE source = ? AND path = ? AND reason = ?)", row + row)
    return {"paths": len(todo), "skipped": loader.skipped, "needs_full": bool(tables)}


def default_head(con, name: str) -> str | None:
    """The default branch's head in the snapshot just copied."""
    row = con.execute("SELECT head_sha FROM raw.git_branches WHERE source = ? AND is_default", [name]).fetchone()
    return row[0] if row and sources.HEX40.fullmatch(row[0] or "") else None


def refresh_documents(project, con, source: dict, a: str | None, b: str | None, progress) -> tuple[bool, int, list]:
    """Step 2 for one source: the documents of the default branch from the published head `a` to
    the snapshot's head `b`. Returns (they are now right for `b`, paths refreshed, skipped rows);
    the first is False when only a full build can make them right."""
    if a is None or b is None:
        return False, 0, []
    if a == b:
        return True, 0, []
    clone = repo_store.paths(project, source).clone
    with tree_lock(project, source, TREE_WAIT) as held:
        if not held:
            return False, 0, []
        try:
            listing = sources.git([*sources.DIFF, "--name-status", "-z", a, b, "--"], cwd=clone, timeout=120)
        except RuntimeError:  # a head that the clone no longer has (a force push)
            return False, 0, []
        changed, deleted = name_status(listing)
        done = refresh_paths(project, con, source, changed, deleted, progress)
    return not done["needs_full"], done["paths"], done["skipped"]


def publish(project, con, progress=None) -> dict:
    """Bring a copy of the warehouse (`con`: a fresh connection) to what a full build would give
    for the git tables and the default branch's documents, for the sources whose snapshot is not
    the one last published. Raises Unchanged when there is none."""
    from . import model  # model imports this module

    ensure_state(con)
    state = {row[0]: row[1:] for row in con.execute(
        "SELECT source, snapshot_id, head_sha, needs_full FROM agents.repo_state").fetchall()}
    chosen = [source for source, settings in analytics_sources(project)
              if has_snapshot(project, source) and current_snapshot(project, source, settings)]
    built = project.warehouse.stat().st_mtime  # the copy is of this file
    hand_edited = (any(p.exists() and p.stat().st_mtime > built for p in (project.config_path, project.overrides))
                   or wiki.newer(project.wiki, built))
    result = {"published": [], "needs_full": [], "documents": 0, "skipped": [], "state": {}}

    # 1 the git tables. Every ATTACH and DETACH is here, before external access is shut.
    con.execute("CREATE SCHEMA IF NOT EXISTS raw")
    have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables "
                                      "WHERE table_schema = 'raw'").fetchall()}
    # Built while no snapshot existed: the seven-column table `raw.<source>__git_commits` is left as
    # it is (a full build makes it the compatibility view); a view of the same name is that view.
    legacy = con.execute("SELECT table_name, source FROM agents.tables WHERE origin = ?", [OLD_ORIGIN]).fetchall()
    old_tables = {source for table, source in legacy if table.removeprefix("model.") in have}
    compat = [(table.removeprefix("model."), source) for table, source in legacy
              if table.removeprefix("model.") not in have]
    refreshed = {}  # source name -> the id of the snapshot copied
    for source in chosen:
        name = source["name"]
        ident = snapshot_id(project, source)
        if ident is None or ident == state.get(name, (None,))[0]:
            continue
        for table, ddl in RAW_DDL.items():
            if table not in have:
                con.execute(ddl)
                have.add(table)
        copied, ident = read_snapshot(con, project, source, replace=True)
        if copied:
            refreshed[name] = ident
        else:
            result["skipped"].append({"source": name, "path": WHERE, "reason": UNREADABLE})
    if not refreshed:
        raise Unchanged(result)
    con.execute("DELETE FROM raw.git_blobs WHERE blob_sha NOT IN "
                "(SELECT blob_sha FROM raw.git_files WHERE blob_sha IS NOT NULL)")
    create_views(con, chosen)

    # 2 the documents of the default branch
    full, heads = set(), {}
    for source in chosen:
        name = source["name"]
        if name not in refreshed:
            continue
        a, b = state.get(name, (None, None, False))[1], default_head(con, name)
        right, paths, skipped = refresh_documents(project, con, source, a if sources.HEX40.fullmatch(a or "") else None,
                                                  b, progress)
        heads[name] = b if right else a
        if not right or name in old_tables or hand_edited:
            full.add(name)
        result["documents"] += paths
        result["skipped"] += skipped

    # 4 from here on only SQL over loaded data runs
    con.execute("SET enable_external_access=false")
    present = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables "
                                         "WHERE table_schema = 'model'").fetchall()}
    touched = [*(t for t in TABLES if t in present), *(view for view, _ in compat)]
    names = [f"model.{t}" for t in touched]
    con.execute("DELETE FROM agents.columns WHERE table_name IN (SELECT unnest(?::VARCHAR[]))", [names])
    con.execute("DELETE FROM agents.tables WHERE table_name IN (SELECT unnest(?::VARCHAR[]))", [names])
    profiles, failures = model.profile(con, only=touched)
    if failures:  # profile drops a view it cannot read: the old warehouse stays
        raise RuntimeError("; ".join(failures))
    overrides = project.load_overrides()
    model.check_overrides(overrides, profiles)
    model.describe(con, profiles, [], overrides)
    describe(con, project, compat)
    con.execute("UPDATE agents.root SET content = ? WHERE ord = 0", [model.overview(con, project)])
    skipped = con.execute("SELECT count(*) FROM agents.skipped").fetchone()[0]
    if skipped:  # the count of the note changes with the documents
        note = model.SKIPPED_NOTE.format(skipped)
        con.execute("UPDATE agents.root SET content = ? WHERE section = 'warning' AND starts_with(content, ?) "
                    "AND ends_with(content, ?)", [note, *model.SKIPPED_NOTE.split("{}")])
        con.execute("INSERT INTO agents.root SELECT max(ord) + 1, 'warning', ? FROM agents.root "
                    "HAVING count(*) FILTER (WHERE content = ?) = 0", [note, note])
    now = utc_now()
    for name, ident in refreshed.items():
        needs_full = name in full or bool(state.get(name, (None, None, False))[2])
        con.execute("INSERT INTO agents.repo_state VALUES (?, ?, ?, ?, ?) ON CONFLICT (source) DO UPDATE SET "
                    "snapshot_id = excluded.snapshot_id, head_sha = excluded.head_sha, "
                    "published_at = excluded.published_at, needs_full = excluded.needs_full",
                    [name, ident, heads[name], now, needs_full])
        result["published"].append(name)
        if needs_full:
            result["needs_full"].append(name)
        result["state"][name] = {"snapshot_id": ident, "published_at": now.isoformat(timespec="seconds") + "Z",
                                 "needs_full": needs_full}
    return result


def write_published(project, result: dict) -> None:
    """published.json of each source that was published; after the swap, atomically."""
    by_name = {source["name"]: source for source, _ in analytics_sources(project)}
    for name, fields in result["state"].items():
        p = repo_store.paths(project, by_name[name])
        p.data.mkdir(parents=True, exist_ok=True)
        tmp = p.published.with_name(p.published.name + ".new")
        tmp.write_text(json.dumps(fields, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        osdep.replace(tmp, p.published)
