"""The `github` source: settings, token in the vault only, runs, status and the ingest hook (askdb/github_sync.py)."""
import json
import os
import threading
import time

import duckdb
import pytest

from askdb import backup, github_sync, gh_http, ingest, sources, vault
from askdb.config import Project
from tests import fake_github as fg

TOKEN = "ghp_SYNCTOKEN0123456789abcdefghijklmnopq"
OTHER = "ghp_OTHERTOKEN123456789abcdefghijklmnopq"
ON = {"issues": True, "pulls": True, "projects": True, "comments": True, "releases": False}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(gh_http, "nap", lambda seconds: None)


@pytest.fixture
def world(tmp_path):
    made = []

    class World:
        project = Project(tmp_path / "proj")

        def serve(self, *args, github=ON, **kwargs):
            server, api = fg.serve(*args, **kwargs)
            made.append(server)
            self.server, self.api = server, api
            self.entry = {"name": "gh", "type": "github", "url": server.repo_url, "dir": "acme__app", "github": dict(github)}
            self.project.init()
            self.project.save({"sources": [self.entry]})
            return server

        @property
        def cache(self):
            return github_sync.cache_dir(self.project, self.entry)

        def run(self, **kw):
            assert github_sync.start(self.project, self.entry, **kw)
            self.wait()

        def wait(self, seconds=30):
            end = time.time() + seconds
            while github_sync.status(self.project, self.entry)["state"] == "running" and time.time() < end:
                time.sleep(0.02)
            job = github_sync._jobs.get(str(self.cache))
            if job and job.thread:
                job.thread.join(5)

        def status(self):
            return github_sync.status(self.project, self.entry)

    yield World()
    for server in made:
        server.close()


def listed(world, **kw):
    reports = []
    found = github_sync.ingest_entries(world.project, world.entry, kw.get("pull", True), None, lambda p, r: reports.append((p, r)))
    return found, reports


# --- addresses and settings -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,expect", [
    ("https://github.com/acme/app.git", ("github.com", "acme", "app", "https://api.github.com")),
    ("https://www.github.com/acme/app", ("github.com", "acme", "app", "https://api.github.com")),
    ("git@github.com:acme/app.git", ("github.com", "acme", "app", "https://api.github.com")),
    ("ssh://git@ghe.example.com:2222/acme/app.git", ("ghe.example.com", "acme", "app", "https://ghe.example.com")),
    ("https://ghe.example.com:8443/acme/app.git", ("ghe.example.com:8443", "acme", "app", "https://ghe.example.com:8443")),
    ("http://127.0.0.1:9/acme/app", ("127.0.0.1:9", "acme", "app", "http://127.0.0.1:9")),
    ("http://example.com/acme/app", ("example.com", "acme", "app", "https://example.com")),
])
def test_target(url, expect):
    found = github_sync.target({"type": "github", "url": url, "dir": "x"})
    assert (found.host, found.owner, found.repo, found.api.origin) == expect
    assert found.ref == f"github:{found.host}" and found.api.rest.startswith(found.api.origin)


@pytest.mark.parametrize("entry", [
    {"type": "github", "url": "https://ghe.example.com/group/sub/app.git"}, {"type": "github", "url": "https://github.com/acme"},
    {"type": "github", "url": "https://github.com/acme/app/tree/main"}, {"type": "github", "url": "https://github.com/a/..%"},
    {"type": "folder", "url": "https://github.com/acme/app"}, {"type": "github"}, {"type": "github", "url": 5}, None, "x",
    {"type": "github", "url": "file:///etc/passwd"}])
def test_target_none(entry):
    assert github_sync.target(entry) is None


def test_normalise():
    assert github_sync.normalise({"issues": False}) == {"issues": False}
    for bad in ({"issues": 1}, {"nope": True}, "x", None, {"issues": "yes"}):
        with pytest.raises(ValueError) as caught:
            github_sync.normalise(bad)
        assert any(c > "가" for c in str(caught.value))  # Korean


def test_defaults_by_host():
    on = github_sync.settings_of({"type": "github", "url": "https://github.com/a/b.git"})
    assert on == {"issues": True, "pulls": False, "projects": True, "comments": True, "releases": False}
    off = github_sync.settings_of({"type": "github", "url": "https://ghe.example.com/a/b.git"})
    assert not any(off.values())
    mixed = github_sync.settings_of({"type": "github", "url": "https://github.com/a/b.git", "github": {"pulls": True, "issues": False}})
    assert mixed["pulls"] and not mixed["issues"] and mixed["comments"]
    broken = github_sync.settings_of({"type": "github", "url": "https://github.com/a/b.git", "github": {"zzz": 1}})
    assert broken == on


def test_cache_dir_is_checked(tmp_path):
    project = Project(tmp_path / "p")
    assert github_sync.cache_dir(project, {"dir": "acme__app"}) == project.repos / "_gh" / "acme__app"
    for bad in ("", "..", "a/b", "../x", ".hid", "a..b"):
        with pytest.raises(ValueError):
            github_sync.cache_dir(project, {"dir": bad})


# --- status and the token -------------------------------------------------------------------------------------------------

def test_status_of_a_fresh_source(world):
    world.serve()
    status = world.status()
    assert status["available"] and status["repo"] == "acme/app" and status["enterprise"] is True
    assert status["state"] == "idle" and status["counts"] == {"issues": 0, "pulls": 0, "projects": 0}
    assert status["token"] == {"present": False, "last4": None, "kind": "unknown", "write": False, "write_confirmed": False,
                               "scopes": None, "shared_with": 0}
    assert status["effective"] == {"projects": False} and status["progress"] is None and status["last_sync"] is None
    assert status["errors"] == [] and status["pending_ingest"] is False and status["limited_until"] is None
    assert github_sync.status(world.project, {"type": "folder"}) == {"available": False}
    assert world.server.requests == []  # status never asks the network


def test_the_token_goes_to_the_vault_and_nowhere_else(world):
    server = world.serve(issues=4, comments=1, projects=[fg.make_project()])
    status = github_sync.set_token(world.project, world.entry, f"  {TOKEN}  ")
    assert status["token"]["present"] and status["token"]["last4"] == TOKEN[-4:] and status["token"]["kind"] == "classic"
    item = vault.load()[f"github:{world.api.host}"]
    assert item["value"] == TOKEN and item["origin"] == world.api.origin and item["use"] == "github"
    assert item["label"] == "github" and item["kind"] == "bearer"
    with pytest.raises(vault.VaultError):
        vault.get(f"github:{world.api.host}", "https://elsewhere.example.com")  # bound to its origin
    assert [r["path"] for r in server.requests] == ["/api/v3/repos/acme/app"]  # one probe, a read
    world.run()
    status = world.status()
    assert status["counts"]["issues"] == 4 and status["state"] == "idle" and status["complete"] and status["pending_ingest"]
    forms = [f.encode() for f in vault.forms(TOKEN)]
    seen = 0
    for root in (world.project.root, vault.path().parent / "does-not-matter"):
        for path in root.rglob("*") if root.exists() else []:
            if path.is_file() and path.resolve() != vault.path().resolve():
                seen += 1
                data = path.read_bytes()
                assert not any(f in data for f in forms), path
    assert seen > 10
    assert "repos" in backup.EXPORT_NEVER  # the cache never leaves the PC with an export or a backup
    assert "repos/" in (world.project.root / ".gitignore").read_text(encoding="utf-8")
    assert TOKEN not in json.dumps(status)
    assert oct(vault.path().stat().st_mode & 0o777) == "0o600" or os.name == "nt"


@pytest.mark.parametrize("bad", ["", "   ", "a b", "line\nbreak", "x" * 401, None, 5, "tab\there", "한글토큰"])
def test_bad_tokens(world, bad):
    world.serve()
    with pytest.raises(ValueError):
        github_sync.set_token(world.project, world.entry, bad)
    assert vault.load() == {} and world.server.requests == []


def test_token_kinds_by_prefix_and_scopes(world):
    world.serve(scopes=None)
    assert github_sync.set_token(world.project, world.entry, "github_pat_ABCDEFGHIJKLMNOPQRSTUV")["token"]["kind"] == "fine"
    other = github_sync.set_token(world.project, world.entry, "abcdefghijklmnopqrstuvwxyz")
    assert other["token"]["kind"] == "fine"  # no scopes header: fine-grained
    world.server.scn.scopes = "read:project"
    status = github_sync.set_token(world.project, world.entry, "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzz")
    assert status["token"]["kind"] == "classic" and status["token"]["scopes"] == ["read:project"] and not status["token"]["write"]


def test_write_scopes_are_refused_until_confirmed_and_a_new_token_resets_it(world):
    server = world.serve(issues=5, scopes="repo, read:org")
    status = github_sync.set_token(world.project, world.entry, TOKEN)
    assert status["state"] == "write_scopes" and status["token"]["write"] and status["token"]["scopes"] == ["repo", "read:org"]
    assert not status["token"]["write_confirmed"]
    server.clear()
    world.run()
    assert len(server.requests) == 1 and world.status()["counts"]["issues"] == 0  # the repository only, then nothing
    assert world.status()["errors"][0]["kind"] == "write_scopes" and world.status()["state"] == "write_scopes"
    status = github_sync.confirm_write(world.project, world.entry)
    assert status["token"]["write_confirmed"] and status["state"] != "write_scopes"
    assert vault.load()[f"github:{world.api.host}"]["label"] == "github:write-ok"
    assert vault.get(f"github:{world.api.host}", world.api.origin) == TOKEN
    world.run()
    assert world.status()["counts"]["issues"] == 5
    again = github_sync.set_token(world.project, world.entry, OTHER)  # a new token: the confirmation is gone
    assert not again["token"]["write_confirmed"] and again["state"] == "write_scopes"
    assert vault.load()[f"github:{world.api.host}"]["label"] == "github"


def test_unknown_scopes_are_allowed(world):
    world.serve(issues=3, scopes=None)
    github_sync.set_token(world.project, world.entry, "github_pat_ABCDEFGHIJKLMNOPQRSTUV")
    world.run()
    status = world.status()
    assert status["counts"]["issues"] == 3 and status["state"] == "idle" and status["token"]["scopes"] is None


def test_a_lost_token_stops_the_origin_until_a_new_one(world):
    server = world.serve(issues=3, token="good-token-0123456789abcdef")
    status = github_sync.set_token(world.project, world.entry, TOKEN)
    assert status["state"] == "auth" and status["errors"][0]["kind"] == "auth"
    server.clear()
    world.run()
    assert server.requests == [] and world.status()["state"] == "auth"  # no request with that token
    github_sync.set_token(world.project, world.entry, "good-token-0123456789abcdef")
    assert world.status()["state"] == "idle"
    world.run()
    assert world.status()["counts"]["issues"] == 3
    server.scn.token = "rotated-0123456789abcdefghij"
    world.run(full=True)
    assert world.status()["state"] == "auth"
    server.clear()
    world.run()
    assert server.requests == []


def test_sso_is_remembered_the_same_way(world):
    server = world.serve(issues=3, sso=True)
    assert github_sync.set_token(world.project, world.entry, TOKEN)["state"] == "sso"
    server.clear()
    world.run()
    assert server.requests == []


def test_drop_token(world):
    world.serve(issues=2)
    github_sync.set_token(world.project, world.entry, TOKEN)
    status = github_sync.drop_token(world.project, world.entry)
    assert not status["token"]["present"] and vault.load() == {}
    world.run()  # still readable without a token
    assert world.status()["counts"]["issues"] == 2
    assert all("authorization" not in r["headers"] for r in world.server.requests[1:])


def test_one_token_serves_every_repository_of_the_host(world):
    world.serve()
    other = {**world.entry, "url": world.server.url + "/acme/second", "dir": "acme__second"}
    world.project.save({"sources": [world.entry, other]})
    status = github_sync.set_token(world.project, world.entry, TOKEN)
    assert status["token"]["shared_with"] == 2
    assert github_sync.status(world.project, other)["token"]["present"]


# --- running ------------------------------------------------------------------------------------------------------------------

def test_a_job_runs_once_reports_progress_and_can_be_stopped(world):
    server = world.serve(issues=300)
    gate = threading.Event()
    server.scn.faults.append(lambda req: (gate.wait(10), None)[1] if req["path"].endswith("/issues") else None)
    assert github_sync.start(world.project, world.entry)
    time.sleep(0.2)
    assert world.status()["state"] == "running"
    assert github_sync.start(world.project, world.entry) is False  # one job per server
    assert (world.cache / "lock").exists()
    assert github_sync.stop(world.project, world.entry) is True
    gate.set()
    world.wait()
    status = world.status()
    assert status["state"] == "idle" and status["progress"] is None and not (world.cache / "lock").exists()
    assert github_sync.stop(world.project, world.entry) is False
    world.run()
    assert world.status()["counts"]["issues"] == 300 and world.status()["complete"]


def test_progress_has_a_phase_and_an_estimate(world):
    server = world.serve(issues=1000)
    seen = []
    real = github_sync._execute

    def spy(project, entry, budget, stop=None, on_progress=None, full=False):
        return real(project, entry, budget, stop, lambda info: (seen.append(info), on_progress(info)), full)
    github_sync._execute = spy
    try:
        world.run()
    finally:
        github_sync._execute = real
    assert seen and seen[-1]["phase"] in ("issues", "comments") and seen[0]["total"] == 1000


def test_a_held_lock_means_no_request(world):
    server = world.serve(issues=3)
    world.cache.mkdir(parents=True)
    (world.cache / "lock").write_text("999 1")
    assert github_sync.start(world.project, world.entry) is False
    found, reports = listed(world)
    assert server.requests == [] and found == [] and "다른 작업" in reports[0][1]
    old = time.time() - 16 * 60  # stale after 15 minutes
    os.utime(world.cache / "lock", (old, old))
    world.run()
    assert world.status()["counts"]["issues"] == 3 and not (world.cache / "lock").exists()


def test_a_run_that_breaks_is_told_not_raised(world, monkeypatch):
    world.serve()
    github_sync.set_token(world.project, world.entry, TOKEN)

    def boom(*a, **k):
        raise RuntimeError(f"boom {TOKEN}")
    monkeypatch.setattr(github_sync.gh_fetch, "run", boom)
    world.run()
    status = world.status()
    assert status["state"] == "failed" and TOKEN not in json.dumps(status) and "RuntimeError" in status["errors"][0]["text"]


def test_a_git_folder_is_refused(world):
    server = world.serve(issues=3)
    (world.cache / ".git").mkdir(parents=True)
    world.run()
    assert server.requests == []


def test_forget_removes_the_cache(world):
    world.serve(issues=3)
    world.run()
    assert world.cache.is_dir()
    github_sync.forget(world.project, world.entry)
    assert not world.cache.exists() and world.project.repos.exists()


# --- the ingest hook ---------------------------------------------------------------------------------------------------------------

def test_entries_carry_the_github_prefix(world):
    server = world.serve(issues=4, pulls=(2,), comments=1, projects=[fg.make_project()])
    github_sync.set_token(world.project, world.entry, TOKEN)
    found, reports = listed(world)
    assert reports == [] and all(rel.startswith("github/") and reason is None for _, rel, reason in found)
    rels = sorted(rel for _, rel, _ in found)
    assert "github/README-issues.md" in rels and "github/milestones.md" in rels and "github/projects/Roadmap-1.md" in rels
    assert "github/issues/0001-Issue-1.md" in rels and "github/pulls/0002-Issue-2.md" in rels
    assert "github/releases.md" not in rels
    assert all(path.is_file() and path.is_relative_to(world.cache / "out") for path, _, _ in found)


def test_a_clone_with_its_own_github_folder_uses_github_api(world):
    world.serve(issues=2)
    (world.project.repos / "acme__app" / "github").mkdir(parents=True)
    found, _ = listed(world)
    assert found and all(rel.startswith("github-api/") for _, rel, _ in found)


def test_pull_false_makes_no_request_and_lists_what_is_there(world):
    server = world.serve(issues=3)
    world.run()
    server.clear()
    found, reports = listed(world, pull=False)
    assert server.requests == [] and reports == [] and len(found) >= 3


def test_a_source_never_turned_on_makes_no_request_at_sync(world):
    server = world.serve(issues=3)
    untouched = {key: value for key, value in world.entry.items() if key != "github"}
    found, reports = [], []
    found = github_sync.ingest_entries(world.project, untouched, True, None, lambda p, r: reports.append((p, r)))
    assert server.requests == [] and found == [] and reports == []
    assert not github_sync.cache_dir(world.project, untouched).exists()
    assert github_sync.used(world.project, world.entry)


def test_pull_true_fetches_a_little_and_a_failure_keeps_the_old_files(world):
    server = world.serve(issues=3)
    found, reports = listed(world)
    assert reports == [] and len(found) >= 3
    server.scn.add_comment(1, "news")
    found, _ = listed(world)
    assert "news" in (world.cache / "out/issues/0001-Issue-1.md").read_text(encoding="utf-8")
    server.scn.unauthorized = True
    github_sync.set_token(world.project, world.entry, TOKEN)  # the probe fails too
    world.entry["github"] = dict(ON)
    again, reports = listed(world)
    assert len(again) == len(found) and reports and reports[0][0] == "(GitHub)" and "실패" in reports[0][1]
    assert TOKEN not in json.dumps(reports)


def test_the_small_run_is_bounded(world, monkeypatch):
    small = github_sync._small()
    assert (small.requests, small.seconds) == (100, 60)
    server = world.serve(issues=3000)
    monkeypatch.setattr(github_sync, "_small", lambda: github_sync.Budget(requests=12))
    found, reports = listed(world)
    assert len(server.requests) == 12 and reports and "이어" in reports[-1][1]
    assert not world.status()["complete"]
    found, reports = listed(world)  # the next sync goes on from the cursor
    assert len(server.requests) == 24 and len(found) > 100


def test_all_off_or_not_github_gives_nothing(world):
    server = world.serve(issues=3, github={k: False for k in ON})
    assert listed(world) == ([], []) and server.requests == []
    assert github_sync.ingest_entries(world.project, {"type": "folder", "path": "."}, True, None, lambda *a: None) == []
    assert github_sync.ingest_entries(world.project, {"type": "github", "url": "https://github.com/a/b/c.git", "dir": "x"},
                                      True, None, lambda *a: None) == []


def test_switched_off_kinds_are_not_listed(world):
    world.serve(issues=4, pulls=(2,), comments=1, projects=[fg.make_project()])
    github_sync.set_token(world.project, world.entry, TOKEN)
    listed(world)
    world.entry["github"] = {**ON, "pulls": False, "projects": False}
    found, _ = listed(world, pull=False)
    rels = [rel for _, rel, _ in found]
    assert not any(r.startswith(("github/pulls/", "github/projects/")) for r in rels) and "github/issues/0001-Issue-1.md" in rels
    github_sync.drop_token(world.project, world.entry)
    world.entry["github"] = dict(ON)
    found, _ = listed(world, pull=False)
    assert not any("projects/" in rel for _, rel, _ in found)  # no token: no project documents


def test_the_hook_is_one_line_in_ingest():
    source = (os.path.dirname(ingest.__file__))
    text = open(os.path.join(source, "ingest.py"), encoding="utf-8").read()
    assert text.count("github_sync.ingest_entries(") == 1
    assert "entries += github_sync.ingest_entries(project, source, pull_here, progress, report)" in text


def test_a_secret_in_an_issue_is_redacted_by_the_normal_ingest(world, monkeypatch, inline):
    key = "AKIAIOSFODNN7EXAMPLE"
    private = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAyjM3secretsecretsecret\n-----END RSA PRIVATE KEY-----"
    server = world.serve(issues=3, comments=1)
    server.scn.data[1]["body"] = f"Our key is {key}\n{private}\nand the password: hunter2hunter2"
    root = world.project.repos / "acme__app"
    root.mkdir(parents=True)
    monkeypatch.setattr(sources, "resolve", lambda *a, **k: root)
    con = duckdb.connect()
    ingest.load_sources(world.project, con, pull=True)
    rows = con.execute("SELECT path, content FROM docs.chunks WHERE path LIKE 'github/issues/%'").fetchall()
    assert rows, "the documents were read by the normal ingest"
    paths = {p for p, _ in rows}
    assert "github/issues/0001-Issue-1.md" in paths
    everything = "\n".join(c for _, c in rows)
    assert key not in everything and "MIIEowIBAAKCAQEA" not in everything and "BEGIN RSA PRIVATE KEY" not in everything
    assert "Our key is" in everything
    files = con.execute("SELECT path, has_private_key FROM docs.files WHERE path = 'github/issues/0001-Issue-1.md'").fetchall()
    assert files == [("github/issues/0001-Issue-1.md", True)]
    assert world.status()["pending_ingest"] is False  # the documents were read
