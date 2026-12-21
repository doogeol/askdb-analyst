"""Repository analytics, the build side (design repo-analytics §1.2, §1.5 queries 1 2 3 5, §3.3 "Full build").
Offline: every remote is made in tmp_path and served as file://; dates are relative to today so
that the 90-day and one-year windows of the queries mean the same on any day."""
import collections
import datetime as dt
import hashlib
import json
import os
import shutil
import threading
import time

import duckdb
import pytest

from gitfix import Remote, run
from askdb import cli, db, ingest, model, repo_git, repo_publish, repo_store, repo_sync, sources
from askdb.config import Project

KIM = ("Kim", "kim@example.test")
LEE = ("Lee", "lee@example.test")
TODAY = dt.datetime.now(dt.timezone.utc).date()
SEVEN = ["sha", "author", "committed_at", "subject", "files_changed", "insertions", "deletions"]


def ago(days: int) -> str:
    return (TODAY - dt.timedelta(days=days)).strftime("%Y-%m-%dT12:00:00+00:00")


@pytest.fixture(autouse=True)
def own_git_config(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def shop(tmp_path) -> Remote:
    """main: first(400 days ago) second(100) third(60) fourth(5); dev: third + 1 (30); feature: third + 2
    (20, 10) merged into main by a merge commit. 8 commits, 12 file rows, 3 branches."""
    r = Remote(tmp_path)
    r.commit({"src/app.py": "a\nb\nc\n", "README.md": "# shop\n"}, "first", ago(400), KIM)
    r.commit({"src/app.py": "a\nb\nc\nd\n", "docs/guide.md": "g1\ng2\n"}, "second", ago(100), LEE)
    r.commit({"src/app.py": "A\nb\nc\nd\n", "src/util.py": "u\n"}, "third", ago(60), KIM)
    r.branch("dev")
    r.branch("feature")
    r.commit({"src/app.py": "A\nb\nc\nd\ne\n", "dev/notes.txt": "n\n"}, "on dev", ago(30), LEE, branch="dev")
    r.commit({"src/f.py": "f\n"}, "f one", ago(20), KIM, branch="feature")
    r.commit({"src/f.py": "f\nf2\nf3\nf4\n"}, "f two", ago(10), LEE, branch="feature")
    r.checkout("main")
    r.commit({"src/util.py": "u\nv\n", "docs/guide.md": None}, "fourth", ago(5), KIM)
    r.merge("feature", "merge feature")
    r.push_all()
    return r


def make(tmp_path, remote, analytics=True, name="proj") -> Project:
    project = Project(tmp_path / name)
    project.init()
    entry = {"name": "shop", "type": "github", "url": remote.url, "dir": "shop"}
    if analytics:
        entry["analytics"] = {}
    project.save({"sources": [entry]})
    return project


@pytest.fixture
def built(tmp_path, shop):
    project = make(tmp_path, shop)
    model.sync(project)
    return project


def q(project, sql: str) -> list:
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def git_tables(project) -> dict:
    return {t: q(project, f"SELECT * FROM model.{t} ORDER BY ALL") for t in repo_publish.TABLES}


# --- 1 acceptance --------------------------------------------------------------------------------

def test_the_build_fills_the_git_tables_from_the_snapshot(built, shop):
    count = int(run(["rev-list", "--count", "--all"], shop.bare))
    assert count == 8
    assert q(built, "SELECT count(*) FROM model.git_commits") == [(count,)]
    assert q(built, "SELECT count(DISTINCT source), min(source) FROM model.git_commits") == [(1, "shop")]
    branches = q(built, "SELECT branch, is_default FROM model.git_branches ORDER BY branch")
    assert branches == [("dev", False), ("feature", False), ("main", True)]
    assert [c for c in (r[0] for r in q(built, "SELECT column_name FROM information_schema.columns "
                                               "WHERE table_name = 'git_branches' AND table_schema = 'model'"))
            if c in ("name", "files_same", "files_cut")] == ["files_same", "files_cut"]  # R2: shown; `name` hidden
    assert q(built, "SELECT count(*) FROM model.git_commit_files") == [(12,)]
    merge = q(built, "SELECT commit_sha, is_merge, additions, deletions, files_changed FROM model.git_commits "
                     "WHERE subject = 'merge feature'")
    assert len(merge) == 1 and merge[0][1] is True and merge[0][2:] == (None, None, None)
    assert q(built, f"SELECT count(*) FROM model.git_commit_files WHERE commit_sha = '{merge[0][0]}'") == [(0,)]
    assert q(built, "SELECT count(*) FROM model.git_commits WHERE on_default") == [(7,)]
    assert q(built, "SELECT count(*) FROM model.git_branch_commits") == [(1,)]
    assert {r[0] for r in q(built, "SELECT kind FROM model.git_branch_events")} == {"created"}
    # The documents of the default branch are read as ever.
    assert q(built, "SELECT count(*) FROM docs.files WHERE source = 'shop' AND path = 'src/f.py'") == [(1,)]


def test_the_commit_url_follows_the_host_layout():
    base = repo_publish.web_base
    assert base("https://git.corp.example/owner/repo.git") == "https://git.corp.example/owner/repo"
    assert base("git@git.corp.example:owner/repo.git") == "https://git.corp.example/owner/repo"
    assert base("ssh://git@git.corp.example:2222/owner/repo.git") == "https://git.corp.example/owner/repo"
    assert base("https://user:pw@git.corp.example/owner/repo.git") is None
    assert base("ssh://deploy@git.corp.example/owner/repo.git") is None
    assert base("file:///tmp/shop.git") is None
    assert base("/tmp/shop.git") is None


def test_commits_have_a_url_only_for_a_known_host(tmp_path):
    class Loader:
        tables, skipped, names = [], [], set()

        def name(self, *parts):
            return "__".join(parts)

    entries = [{"name": "web", "type": "github", "url": "https://h.example/o/r.git", "dir": "web", "analytics": {}},
               {"name": "local", "type": "github", "url": "file:///tmp/x.git", "dir": "local", "analytics": {}}]
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": entries})
    for entry in entries:
        with repo_store.Store(repo_store.paths(project, entry).snapshot) as store:
            store.add_commits([{"commit_sha": "a" * 40, "subject": "s", "committed_at": dt.datetime(2026, 1, 2)}])
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA model")
    loader = Loader()
    compat = repo_publish.load(con, project, loader)
    assert [c[1] for c in compat] == ["web", "local"] and loader.skipped == []
    assert con.execute("SELECT source, url FROM model.git_commits ORDER BY source DESC").fetchall() == [
        ("web", "https://h.example/o/r/commit/" + "a" * 40), ("local", None)]
    assert con.execute("SELECT count(*) FROM model.web__git_commits").fetchone() == (0,)  # not on the default branch


# --- 2 compatibility view ------------------------------------------------------------------------

def test_without_a_snapshot_the_old_table_is_built(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    sources.resolve(project, project.load()["sources"][0], pull=False)  # a plain clone, as before analytics

    def busy(*args, **kwargs):
        raise repo_sync.Busy("held")

    monkeypatch.setattr(repo_sync, "run", busy)
    model.sync(project)
    cols = [r[0] for r in q(project, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'model' "
                                     "AND table_name = 'shop__git_commits' ORDER BY ordinal_position")]
    assert cols == SEVEN
    assert q(project, "SELECT table_type FROM information_schema.tables WHERE table_schema = 'raw' "
                      "AND table_name = 'shop__git_commits'") == [("BASE TABLE",)]
    assert q(project, "SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'git\\_%' ESCAPE '\\'") == [(0,)]
    assert (repo_publish.WHERE, repo_publish.BUSY_NOTE) in {tuple(r) for r in q(
        project, "SELECT path, reason FROM agents.skipped WHERE source = 'shop'")}


def test_with_a_snapshot_the_old_name_is_a_view_over_the_default_branch(built):
    cols = [r[0] for r in q(built, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'model' "
                                   "AND table_name = 'shop__git_commits' ORDER BY ordinal_position")]
    assert cols == SEVEN
    assert q(built, "SELECT table_type FROM information_schema.tables WHERE table_schema = 'model' "
                    "AND table_name = 'shop__git_commits'") == [("VIEW",)]
    assert q(built, "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'raw' "
                    "AND table_name = 'shop__git_commits'") == [(0,)]
    assert q(built, "SELECT count(*) FROM model.shop__git_commits") == q(
        built, "SELECT count(*) FROM model.git_commits WHERE on_default")
    sha, when, plus = q(built, "SELECT sha, committed_at, insertions FROM model.shop__git_commits "
                               "WHERE subject = 'third'")[0]
    assert len(sha) == 40 and when == ago(60).replace("12:00:00+00:00", "12:00:00") + "+00:00" and plus == 2
    # The old table is not built next to it.
    assert q(built, "SELECT count(*) FROM information_schema.tables WHERE table_name = 'shop__git_commits_2'") == [(0,)]


# --- 3 keep-if-source-fails ----------------------------------------------------------------------

def test_a_failed_fetch_keeps_the_cached_clone_and_the_snapshot(built, tmp_path, shop):
    before = git_tables(built)
    data = built.load()
    data["sources"][0]["url"] = "file:///nonexistent-askdb-test"
    built.save(data)
    model.sync(built, keep_if_source_fails=True)
    assert git_tables(built) == before
    notes = [r[0] for r in q(built, "SELECT reason FROM agents.skipped WHERE source = 'shop' "
                                    "AND reason LIKE '갱신 실패, 이전 사본 사용%'")]
    assert len(notes) == 1
    assert shop.bare.as_posix() not in notes[0] and "nonexistent" not in notes[0] and "fatal" not in notes[0]
    assert "://" not in notes[0]


# --- 4 sample queries (design §1.5) --------------------------------------------------------------

def months(days: int) -> dt.date:
    return (TODAY - dt.timedelta(days=days)).replace(day=1)


def test_query_1_commits_per_month_per_author(built):
    rows = q(built, """
        SELECT date_trunc('month', committed_local)::DATE AS month, author_id,
               any_value(author) AS author, count(*) AS commits
        FROM model.git_commits
        WHERE source = 'shop' AND on_default AND NOT is_merge
        GROUP BY 1, 2 ORDER BY 1, commits DESC""")
    expected = collections.Counter(
        (months(days), author) for days, author in [(400, "Kim"), (100, "Lee"), (60, "Kim"), (20, "Kim"),
                                                    (10, "Lee"), (5, "Kim")])
    assert {(m, a, c) for m, _, a, c in rows} == {(m, a, c) for (m, a), c in expected.items()}
    assert len({r[1] for r in rows}) == 2 and all(len(r[1]) == 16 for r in rows)


def test_query_2_hottest_files_of_the_last_90_days(built):
    rows = q(built, """
        SELECT f.path, count(*) AS commits, count(DISTINCT c.author_id) AS authors,
               sum(coalesce(f.additions, 0) + coalesce(f.deletions, 0)) AS churn
        FROM model.git_commit_files f JOIN model.git_commits c USING (source, commit_sha)
        WHERE f.source = 'shop' AND c.committed_at >= current_date - INTERVAL 90 DAY
        GROUP BY 1 ORDER BY commits DESC, churn DESC LIMIT 20""")
    assert [tuple(r) for r in rows] == [
        ("src/f.py", 2, 2, 4), ("src/app.py", 2, 2, 3), ("src/util.py", 2, 1, 2),
        ("docs/guide.md", 1, 1, 2), ("dev/notes.txt", 1, 1, 1)]


def test_query_3_bus_factor_per_top_folder(built):
    rows = q(built, """
        WITH work AS (
          SELECT f.top_folder, c.author_id,
                 sum(coalesce(f.additions, 0) + coalesce(f.deletions, 0)) AS churn
          FROM model.git_commit_files f JOIN model.git_commits c USING (source, commit_sha)
          WHERE f.source = 'shop' AND c.committed_at >= current_date - INTERVAL 1 YEAR
          GROUP BY 1, 2),
        ranked AS (
          SELECT *, sum(churn) OVER (PARTITION BY top_folder ORDER BY churn DESC, author_id) AS running,
                    sum(churn) OVER (PARTITION BY top_folder) AS total
          FROM work)
        SELECT top_folder, count(*) FILTER (WHERE running - churn < total * 0.5) AS bus_factor,
               count(*) AS authors, round(max(churn) * 100.0 / nullif(max(total), 0), 1) AS top_author_pct
        FROM ranked GROUP BY 1 ORDER BY bus_factor, top_author_pct DESC""")
    # src: Kim 5, Lee 5 · docs: Lee 2, Kim 2 · dev: Lee 1 (the first commit is older than a year)
    assert {r[0]: tuple(r[1:]) for r in rows} == {"src": (1, 2, 50.0), "docs": (1, 2, 50.0), "dev": (1, 1, 100.0)}
    assert rows[0][0] == "dev"


QUERY_4 = """
    SELECT b.language, count(*) AS files, sum(b.lines) AS lines, sum(b.bytes) AS bytes
    FROM model.git_files f JOIN model.git_blobs b USING (blob_sha)
    WHERE f.source = 'shop' AND NOT b.is_binary
      AND f.branch = {branch}
    GROUP BY 1 ORDER BY lines DESC NULLS LAST"""


def test_query_4_lines_by_language(built):
    default = "(SELECT branch FROM model.git_branches WHERE source = 'shop' AND is_default)"
    # main at the end: src/app.py (4 lines, 8 bytes), src/util.py (2, 4), src/f.py (4, 11), README.md (1, 7);
    # docs/guide.md went in "fourth".
    assert q(built, QUERY_4.format(branch=default)) == [("Python", 3, 10, 23), ("Markdown", 1, 1, 7)]
    # dev is stored as differences from main: app.py (5 lines, 10 bytes), util.py (1, 2), notes.txt (1, 2),
    # and main's README.md, guide.md (2, 6) filled in by the view; main's f.py is not on dev.
    assert q(built, QUERY_4.format(branch="'dev'")) == [("Python", 2, 6, 12), ("Markdown", 2, 3, 13), ("텍스트", 1, 1, 2)]


def test_the_view_gives_the_full_tree_of_every_branch(built, shop):
    for branch in ("main", "dev", "feature"):
        want = {(p, s) for p, s in (
            (line.partition("\t")[2], line.partition("\t")[0].split()[2])
            for line in run(["ls-tree", "-r", branch], shop.bare).splitlines())}
        got = set(q(built, f"SELECT path, blob_sha FROM model.git_files WHERE source = 'shop' AND branch = '{branch}'"))
        assert got == want and want, branch
    # Stored as differences (the raw table is smaller than the three listings), and every blob is read once.
    assert q(built, "SELECT count(*) FROM raw.git_files") [0][0] < q(built, "SELECT count(*) FROM model.git_files")[0][0]
    assert q(built, "SELECT count(*) - count(DISTINCT blob_sha) FROM model.git_blobs") == [(0,)]
    assert q(built, "SELECT count(*) FROM model.git_files f LEFT JOIN model.git_blobs b USING (blob_sha) "
                    "WHERE b.blob_sha IS NULL") == [(0,)]
    # equal to main: dev only README.md; feature README.md, src/app.py, src/f.py
    assert q(built, "SELECT branch, files_same, files_cut FROM model.git_branches ORDER BY branch") == [
        ("dev", 1, False), ("feature", 3, False), ("main", None, False)]
    assert not [c for c in (r[0] for r in q(built, "SELECT column_name FROM information_schema.columns WHERE "
                                                   "table_schema = 'model' AND table_name = 'git_blobs'"))
                if c == "source"]  # content addressed: no source column


def test_query_5_branch_staleness(built):
    # head_at is UTC, so the day it is compared with is the UTC day (the local one is ahead after midnight here)
    rows = q(built, f"""
        SELECT branch, head_author, head_at,
               date_diff('day', head_at, DATE '{TODAY}'::TIMESTAMP) AS days_idle, ahead, behind, merged
        FROM model.git_branches
        WHERE source = 'shop' AND NOT is_default
        ORDER BY head_at LIMIT 50""")
    assert [(r[0], r[1], r[3], r[4], r[5], r[6]) for r in rows] == [
        ("dev", "Lee", 30, 1, 4, False),       # main has fourth, f one, f two and the merge that dev lacks
        ("feature", "Lee", 10, 0, 2, True)]    # merged: its two commits are on main


# --- 5 agents rows -------------------------------------------------------------------------------

def test_agents_rows_of_the_git_views(built):
    rows = {r[0]: r[1:] for r in q(built, "SELECT table_name, status, origin, source, grain FROM agents.tables "
                                          "WHERE table_name LIKE 'model.git\\_%' ESCAPE '\\'")}
    assert set(rows) == {f"model.{t}" for t in repo_publish.TABLES}
    assert all(r[0] == "reviewed" and r[1] == "저장소 분석" and r[2] is None and r[3] for r in rows.values())
    assert q(built, "SELECT count(*) FROM agents.columns WHERE table_name = 'model.git_commits' "
                    "AND description IS NOT NULL AND status = 'reviewed'")[0][0] >= 20
    joins = q(built, "SELECT left_table, left_column, right_table, right_column, relationship, match_ratio, status "
                     "FROM agents.joins WHERE left_table LIKE 'model.git\\_%' ESCAPE '\\' "
                     "OR right_table LIKE 'model.git\\_%' ESCAPE '\\'")
    assert sorted(joins) == sorted([
        ("model.git_commit_files", "commit_sha", "model.git_commits", "commit_sha", "many_to_one", None, "reviewed"),
        ("model.git_branch_commits", "commit_sha", "model.git_commits", "commit_sha", "many_to_one", None, "reviewed"),
        ("model.git_branches", "head_sha", "model.git_commits", "commit_sha", "many_to_one", None, "reviewed"),
        ("model.git_files", "blob_sha", "model.git_blobs", "blob_sha", "many_to_one", None, "reviewed")])
    compat = q(built, "SELECT status, origin, source FROM agents.tables WHERE table_name = 'model.shop__git_commits'")
    assert compat == [("draft", ".git (commit log)", "shop")]


def test_a_human_row_in_overrides_is_left_alone(tmp_path, shop):
    project = make(tmp_path, shop)
    project.overrides.write_text("tables:\n  model.git_commits:\n    description: 사람이 쓴 설명\n"
                                 "columns:\n  model.git_commits.subject:\n    description: 사람이 쓴 열\n",
                                 encoding="utf-8")
    model.sync(project)
    assert q(project, "SELECT description, status FROM agents.tables WHERE table_name = 'model.git_commits'") == [
        ("사람이 쓴 설명", "draft")]
    assert q(project, "SELECT description FROM agents.columns WHERE table_name = 'model.git_commits' "
                      "AND column_name = 'subject'") == [("사람이 쓴 열",)]
    assert q(project, "SELECT status FROM agents.tables WHERE table_name = 'model.git_branches'") == [("reviewed",)]


# --- 6 no sensitive column, redacted text --------------------------------------------------------

def test_no_sensitive_column_and_secrets_in_commit_text_are_redacted(tmp_path):
    r = Remote(tmp_path)
    r.commit({"a.txt": "x\n"}, "first", ago(3), KIM)
    r.commit({"a.txt": "y\n"}, 'config\n\npassword = "hunter22"\nsecret_key: abcd1234efgh', ago(2), KIM)
    r.push_all()
    project = make(tmp_path, r)
    model.sync(project)
    cols = q(project, "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'model' "
                      "AND table_name LIKE 'git\\_%' ESCAPE '\\'")
    assert len(cols) > 40
    assert [c for c in cols if ingest.sensitive_column(c[1])] == []
    assert q(project, "SELECT count(*) FROM model.git_commits WHERE body LIKE '%hunter22%' OR subject LIKE '%hunter22%' "
                      "OR body LIKE '%abcd1234efgh%'") == [(0,)]
    assert q(project, "SELECT count(*) FROM model.git_commits WHERE body LIKE '%REDACTED%'") == [(1,)]
    assert q(project, "SELECT count(*) FROM model.git_commits WHERE author_email IS NOT NULL") == [(0,)]


# --- 7 no analytics: byte for byte as before -----------------------------------------------------

def test_a_source_without_analytics_never_touches_the_new_code(tmp_path, shop, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("repo_sync.run must not be called")

    monkeypatch.setattr(repo_sync, "run", forbidden)
    project = make(tmp_path, shop, analytics=False)
    model.sync(project)
    assert not project.repodata.exists()
    assert q(project, "SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'git\\_%' ESCAPE '\\'") == [(0,)]
    assert q(project, "SELECT table_type FROM information_schema.tables WHERE table_schema = 'raw' "
                      "AND table_name = 'shop__git_commits'") == [("BASE TABLE",)]
    assert q(project, "SELECT count(*) FROM agents.tables WHERE origin = '저장소 분석'") == [(0,)]
    assert q(project, "SELECT count(*) FROM agents.joins WHERE left_table LIKE '%git%'") == [(0,)]
    assert q(project, "SELECT count(*) FROM agents.skipped WHERE path = '(저장소 분석)'") == [(0,)]


def test_a_bad_analytics_setting_fails_that_source_in_korean(tmp_path, shop):
    project = make(tmp_path, shop)
    data = project.load()
    data["sources"][0]["analytics"] = {"emails": "everything"}
    data["sources"].append({"name": "notes", "type": "folder", "path": str(tmp_path / "notes")})
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.md").write_text("# a\n", encoding="utf-8")
    project.save(data)
    model.sync(project)
    rows = q(project, "SELECT path, reason FROM agents.skipped WHERE source = 'shop'")
    assert rows and rows[0][0] == repo_publish.WHERE and "emails" in rows[0][1]
    assert q(project, "SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'git\\_%' ESCAPE '\\'") == [(0,)]


# --- 8 the inline budget -------------------------------------------------------------------------

def test_a_budget_that_runs_out_still_builds(tmp_path, shop, monkeypatch):
    monkeypatch.setattr(repo_publish, "INLINE_BUDGET", 0.0001)
    monkeypatch.setattr(repo_git, "BATCH", 3)
    project = make(tmp_path, shop)
    model.sync(project)
    assert (repo_publish.WHERE, repo_publish.BUSY_NOTE) in {tuple(r) for r in q(
        project, "SELECT path, reason FROM agents.skipped WHERE source = 'shop'")}
    # No complete snapshot yet: the old table, as before.
    assert q(project, "SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'git\\_%' ESCAPE '\\'") == [(0,)]
    assert q(project, "SELECT count(*) FROM model.shop__git_commits")[0][0] >= 1
    # The next build (no budget limit) finishes it.
    monkeypatch.setattr(repo_publish, "INLINE_BUDGET", 600)
    model.sync(project)
    assert q(project, "SELECT count(*) FROM model.git_commits") == [(8,)]


# --- hand-off pieces -----------------------------------------------------------------------------

def test_tree_lock_waits_then_reports_it_could_not_hold(tmp_path, shop):
    project = make(tmp_path, shop)
    source = project.load()["sources"][0]
    with repo_publish.tree_lock(project, source) as first:
        assert first is True
        with repo_publish.tree_lock(project, source, wait=0.2) as second:
            assert second is False
    with repo_publish.tree_lock(project, source, wait=0.2) as again:
        assert again is True


def test_the_job_errors_become_one_classified_sentence(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    source = project.load()["sources"][0]
    notes = []
    report = lambda path, reason: notes.append((path, reason))

    def raising(exc):
        def run(*args, **kwargs):
            raise exc
        return run

    monkeypatch.setattr(repo_sync, "run", raising(repo_sync.JobError("원격 저장소에서 받지 못했습니다.")))
    with pytest.raises(RuntimeError, match="원격 저장소에서 받지 못했습니다"):
        repo_publish.resolve(project, source, True, None, report)
    monkeypatch.setattr(repo_sync, "run", raising(ValueError("저장소 주소가 없습니다.")))
    with pytest.raises(RuntimeError, match="주소가 없습니다"):
        repo_publish.resolve(project, source, True, None, report)
    monkeypatch.setattr(repo_sync, "run", raising(repo_sync.NeedsReset(repo_sync.NEEDS_RESET)))
    with pytest.raises(RuntimeError, match="아직 받지 못"):  # nothing cloned yet
        repo_publish.resolve(project, source, True, None, report)
    assert notes == [(repo_publish.WHERE, repo_sync.NEEDS_RESET)]


def test_resolve_forwards_progress_as_pull_events(tmp_path, shop):
    project = make(tmp_path, shop)
    source = project.load()["sources"][0]
    events = []
    root = repo_publish.resolve(project, source, True, events.append, lambda *a: None)
    assert root == project.repos / "shop" and (root / ".git").exists()
    assert events and all(e["stage"] == "pull" and e["source"] == "shop" for e in events)
    assert repo_publish.has_snapshot(project, source)


# --- R2b publish: git tables and default-branch documents, without a full build ------------------

def job(project, remote=None, files=None, message="more", name="shop") -> None:
    """Push one commit to main of the fixture remote (when `files`), then run the repository job."""
    if files:
        remote.commit(files, message, ago(1), KIM, branch="main")
        remote.push("main")
    repo_sync.run(project, next(s for s in project.load()["sources"] if s["name"] == name))


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def doc_dump(project, source="shop") -> dict:
    """The documents of one source as a full build leaves them (ids aside)."""
    return {
        "files": q(project, f"SELECT * FROM docs.files WHERE source = '{source}' ORDER BY ALL"),
        "media": q(project, f"SELECT * FROM docs.media WHERE source = '{source}' ORDER BY ALL"),
        "chunks": q(project, "SELECT source, path, start_line, end_line, content FROM docs.chunks "
                             f"WHERE source = '{source}' ORDER BY ALL"),
        "terms": q(project, "SELECT t.term, c.path, c.start_line, t.tf FROM docs.terms t JOIN docs.chunks c "
                            f"USING (chunk_id) WHERE c.source = '{source}' ORDER BY ALL"),
        "skipped": q(project, f"SELECT * FROM agents.skipped WHERE source = '{source}' ORDER BY ALL"),
    }


def test_publish_gives_what_a_full_build_gives(built, shop, tmp_path):
    shop.commit({"notes/legacy.md": "heron sanctuary\n"}, "legacy", ago(4), KIM, branch="main")
    shop.push("main")
    model.sync(built)  # a build that has the file to be deleted
    assert q(built, "SELECT count(*) FROM docs.search('heron')") == [(1,)]
    job(built, shop, {"README.md": "# shop\nzebra crossing\n", "docs/new.md": "quokka habitat\n"}, "more docs")
    job(built, shop, {"notes/legacy.md": None, "src/util.py": "u\nv\nw\n"}, "drop legacy")
    result = model.sync(built, publish=True)
    assert result["published"] == ["shop"] and result["needs_full"] == [] and result["documents"] == 4
    assert q(built, "SELECT count(*) FROM docs.search('heron')") == [(0,)]
    assert q(built, "SELECT path FROM docs.search('quokka')") == [("docs/new.md",)]
    assert q(built, "SELECT path FROM docs.search('zebra')") == [("README.md",)]
    assert q(built, "SELECT count(*) FROM docs.files WHERE path = 'notes/legacy.md'") == [(0,)]
    fresh = Project(shutil.copytree(built.root, tmp_path / "fresh"))
    model.sync(fresh, pull=False)
    assert q(fresh, "SELECT count(*) FROM model.git_commits") == [(11,)]
    assert git_tables(built) == git_tables(fresh)
    assert doc_dump(built) == doc_dump(fresh)
    state = q(built, "SELECT snapshot_id, head_sha, needs_full FROM agents.repo_state WHERE source = 'shop'")[0]
    assert state[1] == run(["rev-parse", "main"], shop.bare) and state[2] is False
    assert q(built, "SELECT snapshot_id, head_sha FROM agents.repo_state") == q(fresh, "SELECT snapshot_id, head_sha "
                                                                                       "FROM agents.repo_state")
    # the descriptions and joins of the git views are as a full build writes them, each join once
    for table in ("tables", "columns"):
        assert q(built, f"SELECT * FROM agents.{table} WHERE table_name LIKE 'model.git%' ORDER BY ALL") == q(
            fresh, f"SELECT * FROM agents.{table} WHERE table_name LIKE 'model.git%' ORDER BY ALL")
    assert q(built, "SELECT * FROM agents.joins ORDER BY ALL") == q(fresh, "SELECT * FROM agents.joins ORDER BY ALL")
    assert q(built, "SELECT row_count FROM agents.tables WHERE table_name = 'model.git_commits'") == [(11,)]
    assert q(built, "SELECT content FROM agents.root WHERE ord = 0") == q(fresh, "SELECT content FROM agents.root WHERE ord = 0")
    published = json.loads(repo_store.paths(built, built.load()["sources"][0]).published.read_text("utf-8"))
    assert published["snapshot_id"] == state[0] and published["needs_full"] is False
    assert published["published_at"].endswith("Z")


def test_a_full_build_records_the_head_of_the_tree_it_read(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    real, calls = repo_publish.clone_head, []
    first, later = "a" * 40, "b" * 40

    def head(project, source):
        calls.append(1)
        return first if len(calls) == 1 else later  # the clone moves on after the tree was read

    monkeypatch.setattr(repo_publish, "clone_head", head)
    model.sync(project)
    assert q(project, "SELECT head_sha FROM agents.repo_state") == [(first,)]
    assert real(project, project.load()["sources"][0]) != first


def test_a_cancelled_publish_leaves_the_warehouse_byte_identical(built, shop, monkeypatch):
    job(built, shop, {"README.md": "# shop\nzebra\n"})
    for step in ("refresh_paths", "describe"):
        before = sha256(built.warehouse)

        def boom(*args, **kwargs):
            raise KeyboardInterrupt("cancelled")

        monkeypatch.setattr(repo_publish, step, boom)
        with pytest.raises(KeyboardInterrupt):
            model.sync(built, publish=True)
        monkeypatch.undo()
        assert sha256(built.warehouse) == before
        assert not built.warehouse.with_name("warehouse.duckdb.building").exists()
    assert model.sync(built, publish=True)["published"] == ["shop"]  # the push is still waiting: now it goes through
    assert model.sync(built, publish=True)["published"] == []


def test_a_failure_before_the_swap_leaves_the_warehouse_byte_identical(built, shop, monkeypatch):
    job(built, shop, {"README.md": "# shop\nzebra\n"}, "readme")
    before = sha256(built.warehouse)

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(repo_publish, "refresh_paths", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        model.sync(built, publish=True)
    assert sha256(built.warehouse) == before
    assert not built.warehouse.with_name("warehouse.duckdb.building").exists()
    monkeypatch.undo()
    assert model.sync(built, publish=True)["published"] == ["shop"]  # and the next run goes through


def test_a_changed_table_file_is_left_for_a_full_build(tmp_path, shop):
    shop.commit({"data/prices.csv": "item,price\na,1\nb,2\n"}, "prices", ago(3), KIM, branch="main")
    shop.push("main")
    project = make(tmp_path, shop)
    model.sync(project)
    table = q(project, "SELECT table_name FROM agents.tables WHERE origin = 'data/prices.csv'")[0][0]
    before = q(project, f"SELECT * FROM {table} ORDER BY ALL")
    job(project, shop, {"data/prices.csv": "item,price\na,1\nb,2\nc,3\n", "docs/new.md": "quokka habitat\n"}, "prices+doc")
    result = model.sync(project, publish=True)
    assert result["published"] == ["shop"] and result["needs_full"] == ["shop"]
    assert q(project, f"SELECT * FROM {table} ORDER BY ALL") == before  # the table is as the build made it
    assert q(project, "SELECT count(*) FROM docs.files WHERE path = 'data/prices.csv'") == [(0,)]
    assert q(project, "SELECT path FROM docs.search('quokka')") == [("docs/new.md",)]  # documents are updated
    assert q(project, "SELECT needs_full FROM agents.repo_state WHERE source = 'shop'") == [(True,)]
    assert q(project, "SELECT count(*) FROM model.git_commits") == [(10,)]
    published = json.loads(repo_store.paths(project, project.load()["sources"][0]).published.read_text("utf-8"))
    assert published["needs_full"] is True
    # the flag stays until a full build, even when a later publish is clean
    job(project, shop, {"docs/more.md": "wombat\n"}, "more")
    assert model.sync(project, publish=True)["needs_full"] == ["shop"]
    model.sync(project, pull=False)
    assert q(project, "SELECT needs_full FROM agents.repo_state WHERE source = 'shop'") == [(False,)]
    assert q(project, f"SELECT count(*) FROM {table}") == [(3,)]


def test_publish_with_nothing_new_does_not_swap(built):
    mtime = built.warehouse.stat().st_mtime_ns
    digest = sha256(built.warehouse)
    published = repo_store.paths(built, built.load()["sources"][0]).published
    written = published.read_bytes()  # by the full build
    result = model.sync(built, publish=True)
    assert result["published"] == [] and result["needs_full"] == [] and result["documents"] == 0
    assert built.warehouse.stat().st_mtime_ns == mtime and sha256(built.warehouse) == digest
    assert published.read_bytes() == written


def test_publish_without_a_warehouse_builds_nothing(tmp_path, shop):
    project = make(tmp_path, shop)
    result = model.sync(project, publish=True)
    assert result["published"] == [] and result["needs_full"] == ["*"] and "웨어하우스" in result["reason"]
    assert not project.warehouse.exists()


def test_publish_leaves_the_documents_of_another_source_alone(tmp_path, shop):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "README.md").write_text("# notes\nheron\n", encoding="utf-8")
    (notes / "new.md").write_text("# notes\negret\n", encoding="utf-8")
    project = make(tmp_path, shop)
    data = project.load()
    data["sources"].append({"name": "notes", "type": "folder", "path": str(notes)})
    project.save(data)
    model.sync(project)
    before = doc_dump(project, "notes")
    assert len(before["files"]) == 2
    job(project, shop, {"README.md": "# shop\nzebra\n", "docs/new.md": "quokka habitat\n", "src/f.py": None}, "docs")
    assert model.sync(project, publish=True)["published"] == ["shop"]
    assert doc_dump(project, "notes") == before
    assert q(project, "SELECT path FROM docs.search('zebra')") == [("README.md",)]
    assert q(project, "SELECT count(*) FROM docs.files WHERE source = 'shop' AND path = 'src/f.py'") == [(0,)]


def test_selected_sync_preserves_unselected_repository_and_folder_snapshots(tmp_path, shop, monkeypatch):
    local = tmp_path / "notes"
    local.mkdir()
    (local / "note.md").write_text("previousfoldertext", encoding="utf-8")
    project = make(tmp_path, shop)
    notes = sources.add(project, str(local))["name"]
    model.sync(project)
    old_repository = doc_dump(project, "shop")
    old_refs = q(project, "SELECT * FROM agents.repo_state")
    old_paths = q(project, "SELECT branch, path, blob_sha FROM model.git_files ORDER BY ALL")
    job(project, shop, {"README.md": "updatedrepophrase\n"}, "not yet published")
    (local / "note.md").write_text("nextfoldertext", encoding="utf-8")

    resolve = repo_publish.resolve
    opened = []

    def tracking(project, source, *args):
        opened.append(source["name"])
        return resolve(project, source, *args)

    monkeypatch.setattr(repo_publish, "resolve", tracking)
    result = model.sync(project, only=[notes])
    assert result["selected_sources"] == [notes] and result["retained_sources"] == ["shop"]
    assert opened == []
    current = doc_dump(project, "shop")
    assert current["files"] == old_repository["files"]
    assert q(project, "SELECT * FROM agents.repo_state") == old_refs
    assert q(project, "SELECT branch, path, blob_sha FROM model.git_files ORDER BY ALL") == old_paths
    (local / "note.md").unlink()
    model.sync(project, only=["shop"])
    assert opened == ["shop"]
    assert q(project, "SELECT count(*) FROM docs.search('nextfoldertext')") == [(1,)]
    assert q(project, "SELECT count(*) FROM docs.search('updatedrepophrase')") == [(1,)]


class Recorder:
    """A connection that remembers the SQL it was given."""

    def __init__(self, con):
        self.con, self.sql = con, []

    def execute(self, sql, *args):
        self.sql.append(sql)
        return self.con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.con, name)


def test_every_delete_of_documents_and_git_rows_names_the_source(built, shop):
    job(built, shop, {"README.md": "# shop\nzebra\n", "docs/new.md": "quokka\n", "src/util.py": None}, "docs")
    seen = []

    def change(con):
        recorder = Recorder(con)
        try:
            return repo_publish.publish(built, recorder)
        finally:
            seen.extend(recorder.sql)

    model.patch(built, change)
    deletes = [s for s in seen if s.lstrip().upper().startswith("DELETE FROM")
               and any(t in s for t in ("docs.", "raw.git_", "agents.skipped"))]
    assert len(deletes) > 10
    for sql in deletes:
        if "raw.git_blobs" in sql:  # content addressed: no source column, only what no file refers to
            assert "NOT IN (SELECT blob_sha FROM raw.git_files" in sql
        else:
            assert "source = ?" in sql, sql
            if "docs." in sql:
                assert "publish_paths" in sql, sql


def test_a_warehouse_built_before_repo_state_gets_it_and_a_full_build_flag(built, shop):
    con = duckdb.connect(str(built.warehouse))
    con.execute("DROP TABLE agents.repo_state")
    con.close()
    job(built, shop, {"README.md": "# shop\nzebra\n"}, "readme")
    result = model.sync(built, publish=True)
    assert result["published"] == ["shop"] and result["needs_full"] == ["shop"]
    assert q(built, "SELECT count(*) FROM model.git_commits") == [(9,)]
    row = q(built, "SELECT snapshot_id IS NOT NULL, head_sha, needs_full FROM agents.repo_state")
    assert row == [(True, None, True)]  # no published head: the documents wait for a full build
    assert q(built, "SELECT count(*) FROM docs.search('zebra')") == [(0,)]


def test_the_old_commit_table_is_left_and_flagged(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    sources.resolve(project, project.load()["sources"][0], pull=False)

    def busy(*args, **kwargs):
        raise repo_sync.Busy("held")

    monkeypatch.setattr(repo_sync, "run", busy)
    model.sync(project)  # no snapshot yet: the seven-column table
    monkeypatch.undo()
    job(project)
    result = model.sync(project, publish=True)
    assert result["published"] == ["shop"] and result["needs_full"] == ["shop"]
    assert q(project, "SELECT table_type FROM information_schema.tables WHERE table_schema = 'raw' "
                      "AND table_name = 'shop__git_commits'") == [("BASE TABLE",)]
    assert q(project, "SELECT count(*) FROM model.git_commits") == [(8,)]
    model.sync(project, pull=False)  # the next full build switches to the compatibility view
    assert q(project, "SELECT table_type FROM information_schema.tables WHERE table_schema = 'model' "
                      "AND table_name = 'shop__git_commits'") == [("VIEW",)]


def test_a_snapshot_made_with_other_settings_is_not_taken_in(built, shop):
    shop.commit({"src/new.py": "n\n"}, "newer", ago(1), KIM)
    shop.push_all()
    entry = built.load()["sources"][0]
    repo_sync.run(built, entry)  # a new snapshot, made with the settings of the file
    assert repo_publish.stale_sources(built) == ["shop"]
    built.save({"sources": [{**entry, "analytics": {"branches": "default"}}]})  # the settings moved on
    assert repo_publish.stale_sources(built) == []
    con = duckdb.connect(str(built.warehouse))
    try:
        with pytest.raises(repo_publish.Unchanged):
            repo_publish.publish(built, con)
    finally:
        con.close()
    model.sync(built, pull=False)  # a full build leaves the git tables out and says why
    assert q(built, "SELECT path, reason FROM agents.skipped WHERE source = 'shop'") == [
        (repo_publish.WHERE, "설정이 바뀌어 다시 받는 중입니다")]
    assert q(built, "SELECT count(*) FROM information_schema.tables WHERE table_name = 'git_commits'") == [(0,)]


def test_a_reader_never_fails_while_a_pushed_commit_is_published(built, shop):
    errors, counts, stop = [], [], threading.Event()

    def read():
        while not stop.is_set():
            try:
                counts.append(db.run_query(built.warehouse, "SELECT count(*) FROM model.git_commits")["rows"][0][0])
            except Exception as exc:  # a missing or partial file would show here
                errors.append(repr(exc))

    reader = threading.Thread(target=read)
    reader.start()
    try:
        time.sleep(0.3)
        job(built, shop, {"README.md": "# shop\nzebra\n"}, "one more")
        assert model.sync(built, publish=True)["published"] == ["shop"]
        time.sleep(0.3)
    finally:
        stop.set()
        reader.join()
    assert errors == [] and counts
    assert counts[0] == 8 and counts[-1] == 9 and set(counts) == {8, 9}
    assert q(built, "SELECT count(*) FROM docs.search('zebra')") == [(1,)]


def test_the_cli_publishes_and_refuses_quick(built, shop, capsys):
    job(built, shop, {"README.md": "# shop\nzebra\n"}, "readme")
    cli.main(["sync", str(built.root), "--publish", "--progress"])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert lines[-1]["stage"] == "done" and lines[-1]["stats"]["published"] == ["shop"]
    cli.main(["sync", str(built.root), "--publish"])
    assert json.loads(capsys.readouterr().out)["published"] == []
    with pytest.raises(SystemExit) as exc:
        cli.main(["sync", str(built.root), "--publish", "--quick"])
    assert "--quick" in str(exc.value)


def test_a_full_build_publishes_what_it_took_in(built):
    """The status of a source does not say "반영 대기" for a snapshot the last full build loaded."""
    import json

    from askdb import repo_store, repo_watch

    source = built.load()["sources"][0]
    p = repo_store.paths(built, source)
    published = json.loads(p.published.read_text(encoding="utf-8"))
    status = repo_store.read_status(p)
    assert published["snapshot_id"] == status["snapshot_id"]
    assert published["snapshot_id"] == q(built, "SELECT snapshot_id FROM agents.repo_state")[0][0]
    assert repo_watch.view(built, source, None)["pending"] is False
