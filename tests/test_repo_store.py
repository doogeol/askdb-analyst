"""Repository analytics, store and job (design repo-analytics §3.1, §3.2 steps 1-7, 9, 10, §6.5).
Offline: every remote is made in tmp_path and served as file://."""
import json
import os
import random
import sys

import pytest

from gitfix import Remote, run
from askdb import cli, config, osdep, repo_git, repo_store, repo_sync, sources
from askdb.config import Project
from askdb.repo_store import Store

KIM_MAIL = "kim@example.test"


class Crash(Exception):
    """A test's stand-in for a killed process (not a RuntimeError, so nothing classifies it)."""


@pytest.fixture(autouse=True)
def own_git_config(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def shop(tmp_path) -> Remote:
    """main (5 commits), dev (main + 1), `feature/한글#1` (main@3 + 2): 8 commits; all pushed."""
    remote = Remote(tmp_path)
    remote.commit({"app.py": "print(1)\n", "README.md": "# shop\n"}, "first")
    remote.commit({"app.py": "print(1)\nprint(2)\n"}, "second")
    remote.commit({"util.py": "u = 1\n"}, "third")
    remote.branch("dev")
    remote.branch("feature/한글#1")
    remote.commit({"dev.py": "x = 1\n"}, "on dev", branch="dev")
    remote.commit({"f1.py": "y = 1\n"}, "f one", branch="feature/한글#1")
    remote.commit({"f2.py": "y = 2\n"}, "f two", branch="feature/한글#1")
    remote.checkout("main")
    remote.commit({"m4.py": "m = 4\n"}, "fourth")
    remote.commit({"m5.py": "m = 5\n"}, "fifth")
    remote.push_all()
    return remote


def make(tmp_path, remote, analytics=None, name="proj") -> Project:
    """A project with one github source, written straight into project.yaml (no parse_repo)."""
    project = Project(tmp_path / name)
    project.init()
    project.save({"sources": [{"name": "shop", "type": "github", "url": remote.url, "dir": "shop",
                               "analytics": {} if analytics is None else analytics}]})
    repo_store.prepare(project)
    (project.repodata / "salt").write_bytes(b"\x01" * 32)  # one salt, so that projects compare equal
    return project


def source(project) -> dict:
    return project.load()["sources"][0]


def go(project, **kwargs) -> dict:
    return repo_sync.run(project, source(project), **kwargs)


def paths(project) -> repo_store.Paths:
    return repo_store.paths(project, source(project))


def hashes(project) -> dict:
    with Store(paths(project).store) as store:
        return store.table_hashes()


def rows(project, sql: str, *params) -> list:
    with Store(paths(project).store) as store:
        return store.con.execute(sql, list(params)).fetchall()


def meta(project, key: str):
    with Store(paths(project).store) as store:
        return store.meta_get(key)


def status(project) -> dict:
    return repo_store.read_status(paths(project))


def subjects(project) -> set:
    return {r[0] for r in rows(project, "SELECT subject FROM git_commits")}


@pytest.fixture
def fresh_hashes(tmp_path, shop):
    """What one clean run on a fresh project gives (the reference for resume tests)."""
    other = make(tmp_path, shop, name="reference")
    go(other)
    return hashes(other)


# --- 1 idempotence ---------------------------------------------------------------------------

def test_job_twice_same_store(tmp_path, shop):
    project = make(tmp_path, shop)
    first = go(project)
    assert first["changed"] and first["complete"] and first["commits"] == 8 and first["branches"] == 3
    again = hashes(project)
    assert go(project) == {"changed": False}
    assert go(project) == {"changed": False}
    assert hashes(project) == again
    assert status(project)["state"] == "ready" and status(project)["commits"] == 8
    assert paths(project).snapshot.is_file()

    # Extracting the same hashes twice changes nothing.
    clone = paths(project).clone
    ident = repo_store.ident_for(repo_store.salt(project), "masked")
    found = repo_git.new_hashes(clone, [run(["rev-parse", "origin/main"], clone)], [])
    batch = list(repo_git.read_commits(clone, found, set(), ident))
    with Store(paths(project).store) as store:
        store.add_commits(batch)
        once = store.table_hashes()
        store.add_commits(batch)
        assert store.table_hashes() == once == again


def test_the_first_run_fills_every_table(tmp_path, shop):
    project = make(tmp_path, shop)
    go(project)
    names = {r[0] for r in rows(project, "SELECT branch FROM git_branches")}
    assert names == {"main", "dev", "feature/한글#1"}
    main, dev = (rows(project, "SELECT ahead, behind, is_default, merged, head_author, rewritten "
                               "FROM git_branches WHERE branch = ?", b)[0] for b in ("main", "dev"))
    assert main == (0, 0, True, False, "Kim", 0)
    assert dev == (1, 2, False, False, "Kim", 0)  # one commit of its own; main has two more
    assert {r[0] for r in rows(project, "SELECT subject FROM git_commits WHERE on_default")} == {
        "first", "second", "third", "fourth", "fifth"}
    assert {r[0] for r in rows(project, "SELECT subject FROM git_branch_commits JOIN git_commits USING (commit_sha) "
                                        "WHERE branch = 'feature/한글#1'")} == {"f one", "f two"}
    assert rows(project, "SELECT count(*) FROM git_branch_commits WHERE branch = 'main'") == [(0,)]
    assert {r[0] for r in rows(project, "SELECT kind FROM git_branch_events")} == {"created"}
    assert meta(project, "complete") == "1" and meta(project, "dirty") is None
    assert meta(project, "default_branch") == "main" and meta(project, "schema_version") == "2"
    files = rows(project, "SELECT path, change, git_commit_files.additions, folder, ext, language FROM git_commit_files "
                          "JOIN git_commits USING (commit_sha) WHERE subject = 'first' ORDER BY path")
    assert files == [("README.md", "A", 1, "", ".md", "Markdown"), ("app.py", "A", 1, "", ".py", "Python")]


# --- 2 resume, 3 watermarks ----------------------------------------------------------------------

def test_resume_after_a_kill_between_batches(tmp_path, shop, monkeypatch, fresh_hashes):
    monkeypatch.setattr(repo_git, "BATCH", 3)
    project = make(tmp_path, shop)
    real, calls = Store.add_commits, []

    def dying(self, batch):
        calls.append(len(batch))
        if len(calls) == 3:
            raise Crash
        return real(self, batch)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "add_commits", dying)
        with pytest.raises(Crash):
            go(project)
    assert calls == [3, 3, 2] or calls[:2] == [3, 3]
    assert rows(project, "SELECT count(*) FROM git_commits") == [(6,)]
    assert rows(project, "SELECT count(*) FROM git_branches") == [(0,)]  # no watermark yet
    assert meta(project, "dirty") == "1" and meta(project, "complete") is None
    assert status(project)["state"] == "failed"
    result = go(project)
    assert result["complete"] and result["new_commits"] == 2 and result["commits"] == 8
    assert hashes(project) == fresh_hashes


def test_watermarks_move_only_at_the_end(tmp_path, shop, monkeypatch, fresh_hashes):
    project = make(tmp_path, shop)
    with monkeypatch.context() as patch:
        patch.setattr(Store, "finish", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            go(project)
    assert rows(project, "SELECT count(*) FROM git_branches") == [(0,)]
    assert rows(project, "SELECT count(*) FROM git_commits") == [(8,)]
    assert meta(project, "dirty") == "1" and meta(project, "complete") is None
    go(project)
    assert hashes(project) == fresh_hashes
    assert meta(project, "dirty") is None

    # The same with an existing store: the old watermark stays until finish succeeds.
    old = {r[0]: r[1] for r in rows(project, "SELECT branch, head_sha FROM git_branches")}
    shop.commit({"late.py": "z = 1\n"}, "late", branch="main")
    shop.push("main")
    with monkeypatch.context() as patch:
        patch.setattr(Store, "finish", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            go(project)
    assert {r[0]: r[1] for r in rows(project, "SELECT branch, head_sha FROM git_branches")} == old
    assert "late" in subjects(project) and meta(project, "dirty") == "1"
    assert go(project)["new_commits"] == 0  # the commit was already read
    assert {r[0]: r[1] for r in rows(project, "SELECT branch, head_sha FROM git_branches")}["main"] == shop.sha("main")
    assert meta(project, "dirty") is None


# --- 4 force push, 5 deleted branch, 6 default renamed -----------------------------------------

def test_force_push_is_an_event_and_old_only_commits_go(tmp_path, shop):
    shop.checkout("dev")
    shop.commit({"d2.py": "d = 2\n"}, "dev two")  # dev: main@3, on dev, dev two
    shop.branch("other", "dev~1")  # `other` holds "on dev" but not "dev two"
    shop.commit({"o.py": "o = 1\n"}, "on other", branch="other")
    shop.push("dev")
    shop.push("other")
    project = make(tmp_path, shop)
    go(project)
    assert {"on dev", "dev two", "on other"} <= subjects(project)

    shop.checkout("dev")
    shop.git("reset", "--hard", "main")
    shop.commit({"n.py": "n = 1\n"}, "dev rewritten", branch="dev")
    shop.push("dev", force=True)
    result = go(project)
    assert result["changed"]
    events = rows(project, "SELECT branch, kind, commits_added FROM git_branch_events WHERE kind <> 'created'")
    assert events == [("dev", "rewritten", None)]
    assert rows(project, "SELECT rewritten FROM git_branches WHERE branch = 'dev'") == [(1,)]
    assert rows(project, "SELECT rewritten FROM git_branches WHERE branch = 'main'") == [(0,)]
    kept = subjects(project)
    assert "dev two" not in kept  # only on the replaced history
    assert {"on dev", "on other", "dev rewritten"} <= kept  # "on dev" is reachable from `other`
    assert rows(project, "SELECT count(*) FROM git_commit_files JOIN git_commits USING (commit_sha) "
                         "WHERE subject = 'dev two'") == [(0,)]
    assert meta(project, "orphans_due") is None
    assert go(project) == {"changed": False}


def test_deleted_branch_row_goes_event_stays_unique_commits_go(tmp_path, shop):
    project = make(tmp_path, shop)
    go(project)
    shop.delete_remote_branch("feature/한글#1")
    go(project)
    assert "feature/한글#1" not in {r[0] for r in rows(project, "SELECT branch FROM git_branches")}
    assert rows(project, "SELECT kind, old_sha, new_sha FROM git_branch_events WHERE branch = 'feature/한글#1' "
                         "AND kind = 'deleted'") != []
    assert {"f one", "f two"}.isdisjoint(subjects(project))
    assert rows(project, "SELECT count(*) FROM git_branch_commits WHERE branch = 'feature/한글#1'") == [(0,)]
    assert {"first", "on dev"} <= subjects(project)


def test_default_branch_moves(tmp_path, shop):
    shop.branch("trunk", "main~2")
    shop.commit({"t.py": "t = 1\n"}, "on trunk", branch="trunk")
    shop.push("trunk")
    shop.checkout("main")
    project = make(tmp_path, shop)
    go(project)
    assert rows(project, "SELECT branch FROM git_branches WHERE is_default") == [("main",)]
    on_default = {r[0] for r in rows(project, "SELECT subject FROM git_commits WHERE on_default")}
    assert on_default == {"first", "second", "third", "fourth", "fifth"}
    assert go(project) == {"changed": False}

    run(["symbolic-ref", "HEAD", "refs/heads/trunk"], shop.bare)  # only the remote's HEAD moves
    assert go(project)["changed"]
    assert rows(project, "SELECT branch FROM git_branches WHERE is_default") == [("trunk",)]
    assert meta(project, "default_branch") == "trunk"
    assert {r[0] for r in rows(project, "SELECT subject FROM git_commits WHERE on_default")} == {
        "first", "second", "third", "on trunk"}
    assert rows(project, "SELECT ahead, behind, merged FROM git_branches WHERE branch = 'main'") == [(2, 1, False)]
    assert rows(project, "SELECT count(*) FROM git_branch_commits WHERE branch = 'trunk'") == [(0,)]
    assert {r[0] for r in rows(project, "SELECT subject FROM git_branch_commits JOIN git_commits USING (commit_sha) "
                                        "WHERE branch = 'main'")} == {"fourth", "fifth"}


def test_default_branch_advancing_marks_only_the_new_commits(tmp_path, shop):
    project = make(tmp_path, shop)
    go(project)
    shop.commit({"six.py": "s = 6\n"}, "sixth", branch="main")
    shop.push("main")
    assert go(project)["new_commits"] == 1
    assert rows(project, "SELECT on_default FROM git_commits WHERE subject = 'sixth'") == [(True,)]
    assert rows(project, "SELECT count(*) FROM git_commits WHERE on_default") == [(6,)]
    assert rows(project, "SELECT kind, commits_added FROM git_branch_events WHERE kind = 'advanced'") == [("advanced", 1)]
    assert rows(project, "SELECT ahead, behind FROM git_branches WHERE branch = 'dev'") == [(1, 3)]


# --- 7 truncation, 8 branch cap ----------------------------------------------------------------

def test_file_rows_are_capped_totals_stay_exact(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_git, "MAX_FILES", 3)
    remote = Remote(tmp_path)
    remote.commit({f"f{i}.txt": "a\nb\n" for i in range(5)}, "big")
    remote.push("main")
    project = make(tmp_path, remote)
    go(project)
    assert rows(project, "SELECT files_changed, additions, deletions, files_truncated FROM git_commits") == [
        (5, 10, 0, True)]
    assert rows(project, "SELECT count(*) FROM git_commit_files") == [(3,)]


def test_branch_cap_keeps_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_git, "MAX_BRANCHES", 2)
    remote = Remote(tmp_path)
    remote.commit({"a.txt": "1\n"}, "main one", date="2024-03-01T10:00:00+09:00")
    remote.branch("newer")
    remote.branch("older")
    remote.commit({"b.txt": "1\n"}, "newer one", date="2024-02-01T10:00:00+09:00", branch="newer")
    remote.commit({"c.txt": "1\n"}, "older one", date="2024-01-01T10:00:00+09:00", branch="older")
    remote.push_all()
    project = make(tmp_path, remote)
    go(project)
    assert {r[0] for r in rows(project, "SELECT branch FROM git_branches")} == {"main", "newer"}
    assert status(project)["branches_cut"] == 1 and status(project)["branches"] == 2
    assert "older one" not in subjects(project)
    assert go(project) == {"changed": False}  # the cut is not a difference


def test_many_cut_branches_still_compare_unchanged(tmp_path, monkeypatch):
    from askdb import repo_watch
    monkeypatch.setattr(repo_git, "MAX_BRANCHES", 2)
    remote = Remote(tmp_path)
    remote.commit({"a.txt": "1\n"}, "main one", date="2024-06-01T10:00:00+09:00")
    for i, name in enumerate(("b1", "b2", "b3", "b4")):
        remote.branch(name)
        remote.commit({f"{name}.txt": "1\n"}, f"{name} one", date=f"2024-0{i + 2}-01T10:00:00+09:00", branch=name)
    remote.push_all()
    project = make(tmp_path, remote)
    assert go(project)["changed"] is True
    assert status(project)["branches_cut"] == 3 and status(project)["remote_branches"] == 5
    assert go(project) == {"changed": False}
    source = next(s for s in project.load()["sources"])
    assert repo_watch.poll(project, source) == "same"


# --- 9 e-mail modes ----------------------------------------------------------------------------

def every_byte_outside_the_clone(project) -> bytes:
    """Everything askdb wrote under the project, except repos/: git itself owns that folder (its
    objects hold the author lines as they are on the server, and askdb never reads them out)."""
    data = []
    for folder, dirs, names in os.walk(project.root):
        if os.path.relpath(folder, project.root).split(os.sep)[0] == "repos":
            dirs[:] = []
            continue
        for name in names:
            with open(os.path.join(folder, name), "rb") as handle:
                data.append(handle.read())
    return b"\n".join(data)


def test_email_modes(tmp_path, shop):
    masked = make(tmp_path, shop, {"emails": "masked"}, name="masked")
    go(masked)
    blob = every_byte_outside_the_clone(masked)
    assert KIM_MAIL.encode() not in blob and b"example.test" not in blob and b"@" not in (
        paths(masked).status.read_bytes())
    assert (masked.repodata / "salt").stat().st_size == 32 and len(blob) > 1000
    row = rows(masked, "SELECT author, author_id, author_domain, author_email, committer_id FROM git_commits LIMIT 1")[0]
    assert row[0] == "Kim" and len(row[1]) == 16 and row[2] is None and row[3] is None and row[4] == row[1]
    assert (masked.repodata / ".gitignore").read_text() == "*\n"

    domain = make(tmp_path, shop, {"emails": "domain"}, name="domain")
    go(domain)
    assert KIM_MAIL.encode() not in every_byte_outside_the_clone(domain)
    assert rows(domain, "SELECT DISTINCT author_domain, author_email FROM git_commits") == [("example.test", None)]

    plain = make(tmp_path, shop, {"emails": "plain"}, name="plain")
    go(plain)
    assert rows(plain, "SELECT DISTINCT author_domain, author_email FROM git_commits") == [
        ("example.test", KIM_MAIL)]
    assert KIM_MAIL.encode() not in paths(plain).status.read_bytes()
    # The committer's address and domain are never stored, whatever the mode.
    assert "committer_email" not in {r[0] for r in rows(plain, "SELECT column_name FROM information_schema.columns")}


def test_ident_for():
    ident = repo_store.ident_for(b"k" * 32, "masked")
    one, two = ident("Kim", "Kim@Example.test"), ident("Kim K", " kim@example.test ")
    assert one["id"] == two["id"] and len(one["id"]) == 16 and one["domain"] is None and one["email"] is None
    assert repo_store.ident_for(b"x" * 32, "masked")("Kim", "kim@example.test")["id"] != one["id"]
    assert ident("Lee", "")["id"] != ident("Park", "")["id"] == ident("park", "")["id"]
    assert ident("Lee", "")["domain"] is None
    assert repo_store.ident_for(b"k" * 32, "domain")("Kim", KIM_MAIL) == {"id": one["id"], "domain": "example.test",
                                                                           "email": None}
    assert repo_store.ident_for(b"k" * 32, "plain")("Kim", KIM_MAIL)["email"] == KIM_MAIL


# --- 10 settings, 11 killed clone, 12 unshallow ------------------------------------------------

def test_settings_change_forces_a_rebuild(tmp_path, shop):
    project = make(tmp_path, shop, {"emails": "masked"})
    go(project)
    project.save({"sources": [{**source(project), "analytics": {"emails": "plain"}}]})
    with pytest.raises(repo_sync.NeedsReset) as caught:
        go(project)
    assert str(caught.value) == "설정이 바뀌어 캐시를 지우고 다시 받아야 합니다."
    assert rows(project, "SELECT count(*) FROM git_commits WHERE author_email IS NOT NULL") == [(0,)]
    assert go(project, reset=True)["commits"] == 8
    assert rows(project, "SELECT DISTINCT author_email FROM git_commits") == [(KIM_MAIL,)]
    # A change of `history` also removes the clone, so that it is fetched again at the new depth.
    clone = paths(project).clone
    marker = clone / "marker.txt"
    marker.write_text("x")
    project.save({"sources": [{**source(project), "analytics": {"emails": "plain", "history": {"last": 3}}}]})
    with pytest.raises(repo_sync.NeedsReset):
        go(project)
    assert marker.exists()
    go(project, reset=True)
    assert not marker.exists() and (clone / ".git" / "shallow").is_file()
    assert rows(project, "SELECT count(*) FROM git_commits WHERE is_boundary") != [(0,)]
    boundary = rows(project, "SELECT files_changed, additions, deletions FROM git_commits WHERE is_boundary")
    assert set(boundary) == {(None, None, None)}
    assert rows(project, "SELECT count(*) FROM git_commit_files JOIN git_commits USING (commit_sha) "
                         "WHERE is_boundary") == [(0,)]


def test_needs_reset_is_written_to_the_status(tmp_path, shop):
    project = make(tmp_path, shop, {"emails": "masked"})
    go(project)
    assert repo_sync.settings_hash(config.analytics(source(project))) == meta(project, "settings_hash")
    project.save({"sources": [{**source(project), "analytics": {"emails": "domain"}}]})
    with pytest.raises(repo_sync.NeedsReset):
        go(project)
    assert (status(project)["state"], status(project)["message"]) == ("failed", repo_sync.NEEDS_RESET)


def test_no_address_stays_in_the_text_unless_plain(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "mail lee@example.test\n\nSigned-off-by: Kim <kim@example.test>\n",
                  author=("lee@example.test", "lee@example.test"))
    remote.push_all()
    for mode in ("masked", "domain"):
        project = make(tmp_path, remote, {"emails": mode}, name=mode)
        go(project)
        assert b"@example.test" not in every_byte_outside_the_clone(project)
        assert rows(project, "SELECT count(*) FROM git_commits WHERE body LIKE '%(이메일 가림)%'") == [(1,)]
    project = make(tmp_path, remote, {"emails": "plain"}, name="plain")
    go(project)
    assert rows(project, "SELECT body FROM git_commits")[0][0].endswith("Signed-off-by: Kim <kim@example.test>")


def test_a_shallow_clone_with_all_history_deletes_nothing(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop, {"history": "all"})
    go(project)
    with Store(paths(project).store) as store:
        store.meta_set(orphans_due="1")
    gone = []
    monkeypatch.setattr(Store, "delete_unreachable", lambda self, reachable: gone.append(1) or 0)
    shallow = paths(project).clone / ".git" / "shallow"
    shallow.write_text("")  # as when the clone could not be completed
    real = repo_git.fetch_all
    monkeypatch.setattr(repo_git, "fetch_all", lambda *a, **k: None)  # the fetch would complete it
    go(project)
    assert gone == [] and meta(project, "orphans_due") == "1"
    monkeypatch.setattr(repo_git, "fetch_all", real)
    shallow.unlink()
    go(project)
    assert gone == [1] and meta(project, "orphans_due") is None


def test_killed_clone_is_removed_and_cloned_again(tmp_path, shop):
    project = make(tmp_path, shop)
    half = project.repos / "shop"
    (half / "objects").mkdir(parents=True)
    (half / "objects" / "junk").write_text("x")
    assert go(project)["commits"] == 8
    assert (half / ".git" / "HEAD").is_file() and not (half / "objects").exists()


def test_unshallow_leaves_no_boundary(tmp_path, shop, monkeypatch):
    monkeypatch.setattr(repo_sync, "CLONE_DEPTH", 2)
    project = make(tmp_path, shop)
    go(project)
    assert not (paths(project).clone / ".git" / "shallow").exists()
    assert rows(project, "SELECT count(*) FROM git_commits WHERE is_boundary") == [(0,)]
    assert rows(project, "SELECT count(*) FROM git_commits WHERE NOT is_merge AND files_changed IS NULL") == [(0,)]
    assert rows(project, "SELECT count(*) FROM git_commits") == [(8,)]


def test_a_stored_boundary_is_read_again_once_the_clone_is_complete(tmp_path, shop):
    project = make(tmp_path, shop)
    go(project)
    before = hashes(project)
    first = rows(project, "SELECT commit_sha FROM git_commits WHERE subject = 'second'")[0][0]
    with Store(paths(project).store) as store:  # as an earlier run on a shallow clone left it
        store.con.execute("UPDATE git_commits SET is_boundary = TRUE, files_changed = NULL, additions = NULL, "
                          "deletions = NULL WHERE commit_sha = ?", [first])
        store.con.execute("DELETE FROM git_commit_files WHERE commit_sha = ?", [first])
    assert go(project)["changed"]  # no remote change: the boundary alone triggers it
    assert hashes(project) == before
    assert go(project) == {"changed": False}


# --- 13 kills at random points -----------------------------------------------------------------

def hooked(patch, crash_at: int) -> list:
    """Make the `crash_at`-th call of any of the five job steps raise Crash; returns the call log."""
    calls = []
    for owner, name in ((Store, "add_commits"), (Store, "finish"), (repo_store, "snapshot"),
                        (repo_git, "fetch_all"), (repo_git, "new_hashes")):
        real = getattr(owner, name)

        def inner(*args, _real=real, _name=name, **kwargs):
            calls.append(_name)
            if len(calls) == crash_at:
                raise Crash(_name)
            return _real(*args, **kwargs)
        patch.setattr(owner, name, inner)
    return calls


def test_kill_at_ten_random_points_then_run_again(tmp_path, shop, monkeypatch, fresh_hashes):
    monkeypatch.setattr(repo_git, "BATCH", 3)
    with monkeypatch.context() as patch:
        project = make(tmp_path, shop, name="count")
        calls = hooked(patch, 0)
        go(project)
        total = len(calls)
    assert total >= 6  # fetch, new_hashes, three batches, finish, snapshot
    chosen = random.Random(20261212).choices(range(1, total + 2), k=10)
    crashed = 0
    for n, point in enumerate(chosen):
        project = make(tmp_path, shop, name=f"kill{n}")
        with monkeypatch.context() as patch:
            hooked(patch, point)
            try:
                go(project)
            except Crash:
                crashed += 1
        go(project)
        assert hashes(project) == fresh_hashes, f"kill at call {point}"
        assert go(project) == {"changed": False}
        assert meta(project, "snapshot_pending") is None and meta(project, "dirty") is None
    assert crashed >= 8


def test_a_kill_after_finish_still_makes_the_snapshot(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    with monkeypatch.context() as patch:
        patch.setattr(repo_store, "snapshot", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            go(project)
    assert not paths(project).snapshot.exists()
    assert meta(project, "complete") == "1" and meta(project, "snapshot_pending") == "1"
    assert go(project)["changed"]  # not "unchanged": the snapshot is still owed
    assert paths(project).snapshot.is_file()


def test_the_snapshot_is_a_readable_copy(tmp_path, shop):
    import duckdb

    project = make(tmp_path, shop)
    ident = go(project)["snapshot_id"]
    con = duckdb.connect(str(paths(project).snapshot), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM git_commits").fetchone() == (8,)
        assert con.execute("SELECT value FROM meta WHERE key = 'snapshot_id'").fetchone() == (ident,)
    finally:
        con.close()
    assert status(project)["snapshot_id"] == ident
    assert not paths(project).snapshot.with_name("snapshot.duckdb.new").exists()


# --- 14 error classification -------------------------------------------------------------------

def test_generic_failure_is_one_sentence_without_the_address(tmp_path):
    project = make(tmp_path, Remote(tmp_path))
    project.save({"sources": [{**source(project), "url": "file:///nonexistent"}]})
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.state == "failed"
    assert caught.value.message == "원격 저장소에서 받지 못했습니다. 연결을 확인하고 다시 시도하세요."
    text = paths(project).status.read_text("utf-8")
    assert json.loads(text)["state"] == "failed" and json.loads(text)["message"] == caught.value.message
    assert "nonexistent" not in text and "file:" not in text and "fatal" not in text


def test_authentication_failure_is_classified(tmp_path, shop, monkeypatch, capsys):
    project = make(tmp_path, shop)

    def refuse(*args, **kwargs):
        raise RuntimeError("git fetch 실패: fatal: Authentication failed for 'https://x'")
    monkeypatch.setattr(sources, "git", refuse)
    monkeypatch.setattr(sources, "git_stream", refuse)
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.state == "auth"
    assert caught.value.message == "인증이 필요합니다. 이 컴퓨터의 git 로그인 정보를 확인한 뒤 다시 확인을 누르세요."
    text = paths(project).status.read_text("utf-8")
    assert json.loads(text)["state"] == "auth" and "https://x" not in text and "Authentication" not in text
    with pytest.raises(SystemExit) as out:
        cli.main(["repo", str(project.root), "--source", "shop"])
    assert out.value.code == caught.value.message
    assert "https://x" not in capsys.readouterr().out


def test_a_since_date_after_every_commit_is_worded(tmp_path, shop):
    project = make(tmp_path, shop, {"history": {"since": "2030-01-01"}})
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.message == "지정한 날짜 이후 커밋이 없습니다."


# --- 15 locks ----------------------------------------------------------------------------------

def test_job_lock_held_means_busy(tmp_path, shop):
    project = make(tmp_path, shop)
    repo_store.prepare(project)
    paths(project).data.mkdir(parents=True)
    with open(paths(project).job_lock, "a+") as lock:
        osdep.lock(lock)
        try:
            with pytest.raises(repo_sync.Busy) as caught:
                go(project)
            assert str(caught.value) == "저장소를 이미 받는 중입니다."
        finally:
            osdep.unlock(lock)
    assert go(project)["complete"]


def test_a_user_folder_and_an_entry_without_analytics_are_refused(tmp_path, shop):
    project = make(tmp_path, shop)
    with pytest.raises(ValueError, match="분석 설정이 없습니다"):
        repo_sync.run(project, {"name": "x", "type": "github", "url": shop.url, "dir": "shop"})
    with pytest.raises(ValueError):
        repo_sync.run(project, {"name": "x", "type": "folder", "path": str(shop.work), "analytics": {}})
    assert not project.repos.exists() and not (project.repodata / "shop").exists()


def test_folder_names_are_rechecked(tmp_path, shop):
    project = make(tmp_path, shop)
    for bad in ("../x", "a/b", "", ".."):
        with pytest.raises((RuntimeError, ValueError)):
            repo_sync.run(project, {**source(project), "dir": bad})
        with pytest.raises(RuntimeError):
            repo_store.paths(project, {"dir": bad})
    with pytest.raises(RuntimeError):
        repo_sync.remove_clone(project, "..")


# --- the rest: budget, check, fallback, progress, cli, config ---------------------------------

def test_time_budget_ends_between_batches_without_moving_watermarks(tmp_path, shop, monkeypatch, fresh_hashes):
    monkeypatch.setattr(repo_git, "BATCH", 3)
    project = make(tmp_path, shop)
    result = go(project, budget=0.0001)
    assert result == {"changed": True, "complete": False, "new_commits": 3}
    assert status(project)["state"] == "partial" and status(project)["complete"] is False
    assert rows(project, "SELECT count(*) FROM git_commits") == [(3,)]
    assert rows(project, "SELECT count(*) FROM git_branches") == [(0,)]
    assert meta(project, "complete") is None
    assert go(project)["complete"]
    assert hashes(project) == fresh_hashes


def test_the_callers_check_stops_the_run_and_propagates(tmp_path, shop, monkeypatch):
    monkeypatch.setattr(repo_git, "BATCH", 3)
    project = make(tmp_path, shop)

    def stop():
        raise KeyError("stop")
    with pytest.raises(KeyError):
        go(project, check=stop)
    assert status(project)["state"] == "stopped" and status(project)["message"] == "중지했습니다."
    assert go(project)["complete"]


def test_over_the_size_limit_stops_with_the_limit_sentence(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop, {"max_gb": 1})
    monkeypatch.setattr(repo_sync, "GB", 1)  # one byte
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.state == "limit"
    assert caught.value.message == "한도 1 GB를 넘어 중지했습니다. 한도를 올리거나 기간을 줄이세요."
    assert status(project)["state"] == "limit"


def test_too_little_disk_stops_before_fetching(tmp_path, shop, monkeypatch):
    project = make(tmp_path, shop)
    go(project)
    shop.commit({"x.py": "1\n"}, "more", branch="main")
    shop.push("main")
    monkeypatch.setattr(repo_sync.shutil, "disk_usage", lambda p: type("U", (), {"free": 1024})())
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.state == "limit" and caught.value.message == "디스크 공간이 부족합니다. 남은 공간을 늘린 뒤 다시 받으세요."
    assert "more" not in subjects(project)


def test_commit_cap(tmp_path, shop, monkeypatch):
    monkeypatch.setattr(repo_sync, "COMMIT_CAP", 5)
    project = make(tmp_path, shop)
    with pytest.raises(repo_sync.JobError) as caught:
        go(project)
    assert caught.value.message == "커밋이 너무 많습니다(50만 개 초과). 기간이나 최근 N개로 줄이세요."
    assert rows(project, "SELECT count(*) FROM git_commits") == [(0,)]


def test_ahead_behind_without_the_fast_path(tmp_path, shop, monkeypatch):
    fast = make(tmp_path, shop, name="fast")
    go(fast)
    slow = make(tmp_path, shop, name="slow")
    real = repo_git._git

    def old_git(args, *rest, **kwargs):
        if args[0] == "for-each-ref" and any("ahead-behind" in a for a in args):
            raise RuntimeError("git for-each-ref 실패: unknown field name: ahead-behind")
        return real(args, *rest, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(repo_git, "_git", old_git)
        go(slow)
        shop.commit({"six.py": "6\n"}, "sixth", branch="main")
        shop.push("main")
        go(slow)  # the default moved: every branch is counted again
    go(fast)
    assert hashes(slow) == hashes(fast)
    assert rows(slow, "SELECT branch, ahead, behind FROM git_branches ORDER BY branch") == [
        ("dev", 1, 3), ("feature/한글#1", 2, 3), ("main", 0, 0)]


def test_progress_lines_and_status_never_carry_a_url(tmp_path, shop):
    project = make(tmp_path, shop)
    events = []
    go(project, progress=events.append)
    phases = [e["phase"] for e in events]
    assert phases[0] == "check" and "clone" in phases and "fetch" in phases and "extract" in phases
    assert phases[-1] == "snapshot"
    last = [e for e in events if e["phase"] == "extract"][-1]
    assert last == {"phase": "extract", "done": 8, "total": 8}
    assert shop.url not in json.dumps(events) and shop.url not in paths(project).status.read_text("utf-8")
    state = status(project)
    assert state["state"] == "ready" and state["complete"] is True and state["message"] is None
    assert state["branches"] == 3 and state["commits"] == 8 and state["files"] > 0 and state["cache_bytes"] > 0
    assert state["new_commits"] == 8 and state["rewritten"] == 0 and state["branches_cut"] == 0
    assert set(state) <= set(repo_store.STATUS_FIELDS)


def test_cli_repo(tmp_path, shop, capsys):
    project = make(tmp_path, shop)
    cli.main(["repo", str(project.root), "--source", "shop", "--progress"])
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert all(x["stage"] in ("repo", "done") for x in lines)
    assert lines[-1]["stage"] == "done" and lines[-1]["stats"]["commits"] == 8
    assert {"stage": "repo", "phase": "extract", "done": 8, "total": 8} in lines
    cli.main(["repo", str(project.root), "--source", "shop"])
    assert json.loads(capsys.readouterr().out) == {"changed": False}
    with pytest.raises(SystemExit, match="자료를 찾지 못했습니다"):
        cli.main(["repo", str(project.root), "--source", "none"])
    project.save({"sources": [{**source(project), "analytics": {"emails": "plain"}}]})
    with pytest.raises(SystemExit) as caught:
        cli.main(["repo", str(project.root), "--source", "shop"])
    assert "캐시를 지우고" in caught.value.code
    cli.main(["repo", str(project.root), "--source", "shop", "--reset"])
    assert json.loads(capsys.readouterr().out)["commits"] == 8


def test_branches_by_setting(tmp_path, shop):
    only = make(tmp_path, shop, {"branches": ["dev"]}, name="named")
    go(only)
    assert {r[0] for r in rows(only, "SELECT branch FROM git_branches")} == {"dev"}
    assert rows(only, "SELECT branch FROM git_branches WHERE is_default") == [("dev",)]  # main is not tracked
    default = make(tmp_path, shop, {"branches": "default"}, name="default")
    go(default)
    assert {r[0] for r in rows(default, "SELECT branch FROM git_branches")} == {"main"}
    assert rows(default, "SELECT count(*) FROM git_commits") == [(5,)]


def test_a_branch_name_with_odd_characters_is_kept_as_data(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.txt": "1\n"}, "one")
    remote.branch("+weird#1/한글")
    remote.commit({"b.txt": "1\n"}, "two", branch="+weird#1/한글")
    remote.push_all()
    project = make(tmp_path, remote)
    go(project)
    assert rows(project, "SELECT branch, name, ahead FROM git_branches WHERE branch LIKE '+weird%'") == [
        ("+weird#1/한글", "+weird#1/한글", 1)]


def test_no_status_value_is_ever_an_address(tmp_path):
    project = make(tmp_path, Remote(tmp_path))
    repo_store.prepare(project)
    p = paths(project)
    repo_store.write_status(p, state="failed", message="git: https://user:pw@host/x.git")
    assert repo_store.read_status(p)["message"] is None
    with pytest.raises(ValueError):
        repo_store.write_status(p, url="x")
    with pytest.raises(ValueError):
        repo_store.write_status(p, state="weird")


def test_events_are_capped_oldest_first(tmp_path):
    with Store(tmp_path / "s.duckdb") as store:
        import datetime as dt
        events = [{"branch": f"b{i}", "at": dt.datetime(2024, 1, 1) + dt.timedelta(days=i), "kind": "created",
                   "old_sha": None, "new_sha": "a" * 40, "commits_added": None} for i in range(7)]
        store.finish(branches=[], deleted=[], events=events, membership={}, meta={}, event_cap=3)
        assert [r[0] for r in store.con.execute('SELECT branch FROM git_branch_events ORDER BY "at"').fetchall()] == [
            "b4", "b5", "b6"]
        store.add_commits([])  # an empty batch is nothing
        assert store.delete_unreachable(set()) == 0


# --- config ------------------------------------------------------------------------------------

def test_analytics_settings_validation():
    entry = {"type": "github", "url": "u"}
    assert config.analytics(entry) is None
    defaults = {"branches": "all", "history": "all", "emails": "masked", "tags": False, "watch": 10, "max_gb": 20}
    for given in ({}, True, None):
        assert config.analytics({**entry, "analytics": given}) == defaults
    assert config.analytics({**entry, "analytics": False}) is None
    full = config.analytics({**entry, "analytics": {"branches": ["main", "release/1.2"], "history": {"last": 5000},
                                                    "emails": "plain", "tags": True, "watch": None, "max_gb": 2.5}})
    assert full == {"branches": ["main", "release/1.2"], "history": {"last": 5000}, "emails": "plain",
                    "tags": True, "watch": None, "max_gb": 2.5}
    assert config.analytics({**entry, "analytics": {"history": {"since": "2024-02-29"}}})["history"] == {"since": "2024-02-29"}
    for key in ("default",):
        assert config.analytics({**entry, "analytics": {"branches": key}})["branches"] == key
    bad = [{"colour": 1}, {"branches": "some"}, {"branches": []}, {"branches": ["a..b"]}, {"branches": ["-x"]},
           {"branches": [f"b{i}" for i in range(51)]}, {"branches": [1]},
           {"history": "some"}, {"history": {"last": 0}}, {"history": {"last": 500001}}, {"history": {"last": True}},
           {"history": {"last": "5"}}, {"history": {"since": "2024-13-01"}}, {"history": {"since": "24-1-1"}},
           {"history": {"since": 20240101}}, {"history": {"last": 5, "since": "2024-01-01"}}, {"history": {}},
           {"emails": "hashed"}, {"tags": "yes"}, {"tags": 1}, {"watch": 7}, {"watch": True}, {"watch": "10"},
           {"max_gb": 0}, {"max_gb": 501}, {"max_gb": "20"}, {"max_gb": True}]
    for given in bad:
        with pytest.raises(ValueError) as caught:
            config.analytics({**entry, "analytics": given})
        assert "analytics" in str(caught.value)
    with pytest.raises(ValueError):
        config.analytics({**entry, "analytics": "all"})
    with pytest.raises(ValueError):
        config.analytics({"type": "site", "url": "u", "analytics": {}})
    # A folder may carry branches and emails only.
    assert config.analytics({"type": "folder", "path": "p", "analytics": {"branches": "default", "emails": "domain"}})[
        "emails"] == "domain"
    for key, value in (("history", "all"), ("tags", True), ("watch", 5), ("max_gb", 3)):
        with pytest.raises(ValueError, match=key):
            config.analytics({"type": "folder", "path": "p", "analytics": {key: value}})


def test_project_repodata_and_prepare(tmp_path):
    project = Project(tmp_path / "p")
    assert project.repodata == project.root / "repodata"
    project.init()
    repo_store.prepare(project)
    salt = repo_store.salt(project)
    repo_store.prepare(project)
    assert repo_store.salt(project) == salt and len(salt) == 32
    if sys.platform != "win32":
        assert (project.repodata / "salt").stat().st_mode & 0o777 == 0o600


# --- R2 trees and blobs (§1.2 git_files / git_blobs, §3.2 step 8) -----------------------------------

@pytest.fixture
def trees(tmp_path) -> Remote:
    """main (base + 1 more), `work` (changes app.py, adds new.py, deletes README.md; lacks main's
    extra.py), `same` (= main)."""
    remote = Remote(tmp_path)
    remote.commit({"app.py": "1\n", "README.md": "# r\n", "lib/a.py": "a\n", "lib/b.py": "b\n"}, "base")
    remote.branch("work")
    remote.commit({"app.py": "1\n2\n", "new.py": "n\n", "README.md": None}, "work", branch="work")
    remote.commit({"extra.py": "e\n"}, "main more", branch="main")
    remote.branch("same")
    remote.push_all()
    return remote


def listing(remote: Remote, ref: str) -> set:
    """{(path, blob_sha)} of `git ls-tree -r <ref>` in the remote."""
    out = run(["ls-tree", "-r", ref], remote.bare)
    return {(line.partition("\t")[2], line.partition("\t")[0].split()[2]) for line in out.splitlines()}


FULL_TREE = (  # the logic of model.git_files, over the store
    "SELECT path, blob_sha FROM git_files WHERE branch = $1 AND blob_sha IS NOT NULL UNION ALL "
    "SELECT path, blob_sha FROM git_files WHERE branch = (SELECT branch FROM git_branches WHERE is_default) "
    "AND $1 NOT IN (SELECT branch FROM git_branches WHERE is_default) "
    "AND NOT coalesce((SELECT files_cut FROM git_branches WHERE branch = $1), FALSE) "
    "AND path NOT IN (SELECT path FROM git_files WHERE branch = $1)")


def assert_trees(project, remote: Remote) -> None:
    branches = [r[0] for r in rows(project, "SELECT branch FROM git_branches")]
    assert branches
    for branch in branches:
        assert set(rows(project, FULL_TREE, branch)) == listing(remote, branch), branch


def test_difference_encoding_equals_a_full_listing_and_blobs_are_shared(tmp_path, trees):
    project = make(tmp_path, trees)
    go(project)
    assert_trees(project, trees)
    stored = lambda branch: {r[0]: r[1] for r in rows(project, "SELECT path, blob_sha FROM git_files WHERE branch = ?", branch)}
    main_blob = dict(listing(trees, "main"))
    assert stored("main") == main_blob and len(main_blob) == 5  # the default branch in full
    work = stored("work")
    assert set(work) == {"app.py", "new.py", "README.md", "extra.py"}  # only the differences
    assert work["README.md"] is None and work["extra.py"] is None  # deleted relative to the default
    assert work["app.py"] == dict(listing(trees, "work"))["app.py"] and work["app.py"] != main_blob["app.py"]
    assert stored("same") == {}
    assert rows(project, "SELECT branch, files_same, files_cut FROM git_branches ORDER BY branch") == [
        ("main", None, False), ("same", 5, False), ("work", 2, False)]
    assert rows(project, "SELECT mode, folder, top_folder, ext FROM git_files WHERE branch = 'main' AND path = 'lib/a.py'") == [
        ("file", "lib", "lib", ".py")]
    # One git_blobs row per distinct content, however many branches hold it.
    distinct = {sha for branch in ("main", "work", "same") for _, sha in listing(trees, branch)}
    assert rows(project, "SELECT count(*) FROM git_blobs") == [(len(distinct),)]
    assert rows(project, "SELECT count(*) FROM git_blobs WHERE blob_sha = ?", main_blob["lib/a.py"]) == [(1,)]
    assert rows(project, "SELECT bytes, lines, is_binary, language, is_lfs_pointer FROM git_blobs WHERE blob_sha = ?",
                dict(listing(trees, "work"))["app.py"]) == [(4, 2, False, "Python", False)]
    assert meta(project, "trees_pending") is None and meta(project, "trees_done") == repo_store.TREES_VERSION
    assert go(project) == {"changed": False}


def test_trees_follow_the_branches_when_they_move(tmp_path, trees):
    project = make(tmp_path, trees)
    go(project)
    before = hashes(project)
    trees.commit({"work2.py": "w\n", "lib/a.py": "A\n"}, "work again", branch="work")
    trees.push("work")
    assert go(project)["changed"]
    assert_trees(project, trees)
    assert hashes(project)["git_files"] != before["git_files"]
    assert {r[0] for r in rows(project, "SELECT path FROM git_files WHERE branch = 'work'")} >= {"work2.py", "lib/a.py"}
    # The default moves: every branch is a difference from the new default.
    trees.commit({"app.py": "1\n2\n", "extra.py": None}, "main moves", branch="main")
    trees.push("main")
    assert go(project)["changed"]
    assert_trees(project, trees)
    assert rows(project, "SELECT path, blob_sha IS NULL FROM git_files WHERE branch = 'same' ORDER BY path") == [
        ("app.py", False), ("extra.py", False)]  # `same` was main's old head: now two differences
    # A branch gone: its rows go, and so do blobs only it used.
    only_work = dict(listing(trees, "work"))["new.py"]
    assert rows(project, "SELECT count(*) FROM git_blobs WHERE blob_sha = ?", only_work) == [(1,)]
    trees.delete_remote_branch("work")
    go(project)
    assert rows(project, "SELECT count(*) FROM git_files WHERE branch = 'work'") == [(0,)]
    assert rows(project, "SELECT count(*) FROM git_blobs WHERE blob_sha = ?", only_work) == [(0,)]
    assert_trees(project, trees)
    assert rows(project, "SELECT count(*) FROM git_blobs WHERE blob_sha NOT IN (SELECT blob_sha FROM git_files "
                         "WHERE blob_sha IS NOT NULL)") == [(0,)]


def test_a_branch_with_too_many_differences_stores_none_and_is_marked_cut(tmp_path, trees, monkeypatch):
    monkeypatch.setattr(repo_sync, "FILES_DIFF_CAP", 0)
    project = make(tmp_path, trees)
    go(project)
    assert rows(project, "SELECT branch, files_same, files_cut FROM git_branches ORDER BY branch") == [
        ("main", None, False), ("same", 5, False), ("work", 2, True)]
    assert rows(project, "SELECT count(*) FROM git_files WHERE branch = 'work'") == [(0,)]
    assert set(rows(project, FULL_TREE, "work")) == set()  # no listing for a cut branch, never a wrong one
    assert set(rows(project, FULL_TREE, "main")) == listing(trees, "main")
    assert set(rows(project, FULL_TREE, "same")) == listing(trees, "same")
    only_work = dict(listing(trees, "work"))["new.py"]
    assert rows(project, "SELECT count(*) FROM git_blobs WHERE blob_sha = ?", only_work) == [(0,)]  # never read


def test_trees_are_redone_after_a_kill_and_for_a_store_that_has_none(tmp_path, trees, monkeypatch):
    other = make(tmp_path, trees, name="reference")
    go(other)
    fresh = hashes(other)
    project = make(tmp_path, trees)
    real, calls = Store.replace_files, []

    def dying(self, branch, found):
        calls.append(branch)
        if len(calls) == 2:
            raise Crash
        return real(self, branch, found)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "replace_files", dying)
        with pytest.raises(Crash):
            go(project)
    assert calls[0] == "main"  # the default first
    assert meta(project, "complete") == "1" and len(json.loads(meta(project, "trees_pending"))) == 2
    assert go(project)["changed"]  # not "unchanged": trees are owed
    assert hashes(project) == fresh and meta(project, "trees_pending") is None
    assert go(project) == {"changed": False}
    # A store made before trees existed: no rows, no trees_done.
    with Store(paths(project).store) as store:
        store.con.execute("DELETE FROM git_files")
        store.con.execute("DELETE FROM git_blobs")
        store.con.execute("UPDATE git_branches SET files_same = NULL, files_cut = NULL")
        store.meta_set(trees_done=None)
    assert go(project)["changed"]
    assert hashes(project) == fresh
    assert go(project) == {"changed": False}
    assert_trees(project, trees)
