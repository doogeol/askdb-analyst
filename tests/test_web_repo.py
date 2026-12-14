"""Repository analytics over HTTP (design repo-analytics section 6.2): settings, states, estimate,
start/stop/check/reset. Offline: the remote is made in tmp_path and served as file://."""
import contextlib
import json
import os

import pytest
import yaml
from starlette.testclient import TestClient

from gitfix import Remote
from askdb import repo_git, repo_store, repo_sync, repo_watch, web
from askdb.config import Project

PORT, TOKEN = 4848, "t" * 24
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/sources"
URL_TEXT = "fatal: Authentication failed for 'https://user@example.internal/x'"


@pytest.fixture(autouse=True)
def own_git_config(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def remote(tmp_path) -> Remote:
    shop = Remote(tmp_path)
    shop.commit({"a.py": "a\n"}, "first")
    shop.commit({"a.py": "a\nb\n"}, "second")
    shop.push_all()
    return shop


def build(tmp_path, url, analytics=None, extra=()):
    workspace = tmp_path / "ws"
    project = Project(workspace / "shop")
    project.init()
    entry = {"name": "app", "type": "github", "url": url, "dir": "app"}
    if analytics is not None:
        entry["analytics"] = analytics
    project.save({"sources": [entry, *extra]})
    return workspace, project


def entry_of(project, name="app"):
    return next(s for s in project.load()["sources"] if s["name"] == name)


@contextlib.contextmanager
def serve(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, path, data=None, method="POST"):
    if data is None and method != "GET":
        data = {}  # the Guard wants a JSON body even where the route reads none
    return c.request(method, path, json=data, headers={"Origin": BASE})


def get(c, path):
    return send(c, path, method="GET")


def put(c, value, **more):
    return send(c, f"{API}/app/repo", {"analytics": value, **more}, "PUT")


def ran(project):
    """A real job run (the snapshot then waits for its publication)."""
    repo_sync.run(project, entry_of(project))


def published(project):
    p = repo_store.paths(project, entry_of(project))
    ident = repo_store.read_status(p)["snapshot_id"]
    p.published.write_text(json.dumps({"snapshot_id": ident, "published_at": "2024-01-02T10:00:00Z"}))


def test_every_route_answers(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url)
    started = []
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: started.append((a[3:], k)) or True)
    with serve(workspace) as c:
        off = get(c, f"{API}/app/repo").json()
        assert off["state"] == "off" and off["enabled"] is False and off["settings"] is None
        assert off["defaults"]["max_gb"] == 20 and off["branches"] == [] and off["branch_total"] == 0
        assert set(off) >= {"source", "status", "watch", "published", "pending", "running", "events", "day_failing"}

        saved = put(c, {})
        assert saved.status_code == 200 and saved.json()["state"] == "never"
        assert saved.json()["settings"]["branches"] == "all"
        assert entry_of(project)["analytics"] == {}

        found = send(c, f"{API}/app/repo/estimate")
        assert found.status_code == 200
        assert set(found.json()) == {"branches", "cache_bytes", "free_bytes", "max_gb", "server_bytes"}
        assert found.json()["branches"] == 1 and found.json()["free_bytes"] > 0

        assert send(c, f"{API}/app/repo/start").json() == {"started": True}
        assert started and started[0][0] == ("app",)
        assert send(c, f"{API}/app/repo/stop").json() == {"stopped": False}

        ran(project)
        body = get(c, f"{API}/app/repo").json()
        assert body["state"] == "pending" and body["pending"] is True
        assert body["status"]["complete"] is True and body["status"]["commits"] == 2
        assert body["branch_total"] == 1 and body["branches"][0]["branch"] == "main"
        assert body["branches"][0]["head_sha"] == remote.sha() and body["branches"][0]["is_default"] is True
        assert "snapshot_id" not in body["status"]
        assert body["branches"][0]["head_at"].endswith("Z")  # UTC, marked so
        published(project)
        assert get(c, f"{API}/app/repo?all=1").json()["state"] == "ready"

        assert send(c, f"{API}/app/repo/check").json() == {"result": "same", "started": False}
        watch = get(c, f"{API}/app/repo").json()["watch"]
        assert watch["result"] == "same" and watch["checked_at"] and watch["fails"] == 0

        done = send(c, f"{API}/app/repo/reset", {"confirm": True})
        assert done.json() == {"reset": True, "started": True}
        assert get(c, f"{API}/app/repo").json()["state"] == "never"
        assert put(c, None).json()["state"] == "off"
        assert entry_of(project)["analytics"] is False  # remembered as declined


def test_settings_validation(tmp_path, remote):
    workspace, project = build(tmp_path, remote.url, {})
    with serve(workspace) as c:
        for bad in ({"watch": 7}, {"max_gb": 0}, {"branches": []}, {"emails": "all"}, {"history": {"last": 0}},
                    {"tags": "yes"}, {"history": {"since": "2024-13-45"}}):
            r = put(c, bad)
            assert r.status_code == 400 and "analytics" in r.json()["error"], bad
        r = put(c, {"colour": "red"})
        assert r.status_code == 400 and "colour" in r.json()["error"]
        assert put(c, "all").status_code == 400
        assert send(c, f"{API}/app/repo", {"confirm": True}, "PUT").status_code == 400
        assert put(c, {}, confirm="yes").status_code == 400
    assert entry_of(project)["analytics"] == {}


def test_destructive_change_needs_confirmation(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url, {})
    ran(project)
    p = repo_store.paths(project, entry_of(project))
    calls = []
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: calls.append((a[3], k)) or True)
    with serve(workspace) as c:
        r = put(c, {"branches": "default"})
        assert r.status_code == 409
        body = r.json()
        assert body["code"] == "needs_reset" and body["needs"] == "reset" and "캐시" in body["error"]
        assert body["bytes"] >= p.store.stat().st_size + p.snapshot.stat().st_size > 0
        assert entry_of(project)["analytics"] == {} and calls == []
        both = put(c, {"history": {"last": 5}}).json()["bytes"]
        assert both > body["bytes"]  # the clone counts when the history changes
        # watch, max_gb and tags are not destructive
        assert put(c, {"watch": 30, "max_gb": 5, "tags": True}).status_code == 200
        assert calls == [] and entry_of(project)["analytics"] == {"watch": 30, "max_gb": 5, "tags": True}
        again = put(c, {"branches": "default"}, confirm=True)
        assert again.status_code == 200 and again.json()["started"] is True
        assert calls == [("app", {})]  # the cache is already gone: no reset is asked of the job
        assert not p.store.exists() and not p.snapshot.exists() and p.clone.exists()  # branches: the clone stays
        assert entry_of(project)["analytics"] == {"branches": "default"}
    assert yaml.safe_load(project.config_path.read_text("utf-8"))["sources"][0]["url"] == remote.url


def test_plain_email_needs_consent(tmp_path, remote):
    workspace, project = build(tmp_path, remote.url, {})
    with serve(workspace) as c:
        r = put(c, {"emails": "plain"})
        assert r.status_code == 400 and r.json()["error"] == "이메일 주소를 저장하려면 동의가 필요합니다."
        assert entry_of(project)["analytics"] == {}
        assert put(c, {"emails": "plain"}, email_consent=False).status_code == 400
        assert put(c, {"emails": "plain"}, email_consent=True).status_code == 200
        assert entry_of(project)["analytics"] == {"emails": "plain"}
        assert put(c, {"emails": "domain"}).status_code == 200


def test_nothing_private_in_responses(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url, {})
    ran(project)
    texts = []

    def keep(r):
        texts.append(r.text)
        return r

    def raising(message):
        def fail(*args, **kwargs):
            raise RuntimeError(message)
        return fail

    secrets = (remote.url, remote.bare.as_posix(), str(tmp_path), "fatal", "kim@example.test", "example.internal",
               "file://")
    with serve(workspace) as c:
        keep(get(c, f"{API}/app/repo?all=1"))
        keep(send(c, f"{API}/app/repo/estimate"))
        assert "Kim" in texts[0]  # a display name is data; the address is not
        real = repo_git.remote_heads
        monkeypatch.setattr(repo_git, "remote_heads", raising(URL_TEXT))
        r = keep(send(c, f"{API}/app/repo/estimate"))
        assert r.status_code == 400 and r.json()["code"] == "auth" and "인증" in r.json()["error"]
        monkeypatch.setattr(repo_git, "remote_heads", raising("fatal: unable to access 'file:///x'"))
        r = keep(send(c, f"{API}/app/repo/estimate"))
        assert r.status_code == 400 and r.json()["code"] == "unreachable"
        assert keep(send(c, f"{API}/app/repo/check")).json() == {"result": "failed", "started": False}
        monkeypatch.setattr(repo_git, "remote_heads", raising(URL_TEXT))
        assert keep(send(c, f"{API}/app/repo/check")).json()["result"] == "auth"
        body = keep(get(c, f"{API}/app/repo"))
        assert body.json()["state"] == "auth" and body.json()["watch"]["auth"] is True
        monkeypatch.setattr(repo_git, "remote_heads", real)
        assert keep(send(c, f"{API}/app/repo/check")).json()["result"] == "same"
        assert get(c, f"{API}/app/repo").json()["state"] != "auth"
        entry = entry_of(project)  # an address that does not exist
        entry["url"] = "file://" + (tmp_path / "gone.git").as_posix()
        project.save({"sources": [entry]})
        r = keep(send(c, f"{API}/app/repo/estimate"))
        assert r.status_code == 400 and r.json()["code"] == "unreachable"
    for text in texts:
        for secret in secrets:
            assert secret not in text, secret


def test_unknown_and_folder_sources(tmp_path, remote):
    folder = tmp_path / "plain"
    folder.mkdir()
    workspace, project = build(tmp_path, remote.url, extra=[
        {"name": "docs", "type": "folder", "path": str(folder), "dir": "docs"}])
    with serve(workspace) as c:
        r = get(c, f"{API}/nothing/repo")
        assert r.status_code == 404 and r.json()["error"] == "없는 자료입니다."
        for path, data, method in (("repo", None, "GET"), ("repo", {"analytics": {}}, "PUT"),
                                   ("repo/estimate", None, "POST"), ("repo/start", None, "POST"),
                                   ("repo/stop", None, "POST"), ("repo/check", None, "POST"),
                                   ("repo/reset", {"confirm": True}, "POST")):
            r = send(c, f"{API}/docs/{path}", data, method)
            assert r.status_code == 404 and r.json()["error"] == "저장소 분석은 GitHub 저장소 자료에만 있습니다.", path
            assert send(c, f"{API}/nothing/{path}", data, method).status_code == 404
        assert get(c, "/api/projects/none/sources/app/repo").status_code == 404
        assert send(c, f"{API}/app/repo/start").status_code == 409  # enabled is required
        assert send(c, f"{API}/app/repo/check").json()["error"] == "저장소 분석이 꺼져 있습니다."


def test_reset_removes_only_the_cache(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url, {})
    ran(project)
    p = repo_store.paths(project, entry_of(project))
    repo_watch.write_watch(project, entry_of(project), repo_watch._blank())
    published(project)
    keep_file = p.data / "other.txt"
    keep_file.write_text("mine")
    sibling = project.repos / "elsewhere"
    sibling.mkdir(parents=True, exist_ok=True)
    (sibling / "f").write_text("x")
    assert p.clone.is_dir()
    calls = []
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: calls.append(a[3]) or True)
    with serve(workspace) as c:
        assert send(c, f"{API}/app/repo/reset", {}).status_code == 400
        assert send(c, f"{API}/app/repo/reset", {"confirm": "yes"}).status_code == 400
        assert p.store.exists() and not calls
        r = send(c, f"{API}/app/repo/reset", {"confirm": True})
        assert r.json() == {"reset": True, "started": True} and calls == ["app"]
    for path in (p.store, p.snapshot, p.status, p.published, p.data / "watch.json", p.clone):
        assert not path.exists(), path
    assert keep_file.read_text() == "mine" and (sibling / "f").read_text() == "x"
    assert entry_of(project)["analytics"] == {} and project.config_path.is_file()


def test_odd_folder_name_is_refused(tmp_path, remote):
    workspace, project = build(tmp_path, remote.url, {})
    entry = entry_of(project)
    entry["dir"] = "../escape"
    project.save({"sources": [entry]})
    victim = project.root / "escape"
    victim.mkdir()
    (victim / "f").write_text("x")
    with serve(workspace) as c:
        assert get(c, f"{API}/app/repo").status_code == 400
        assert send(c, f"{API}/app/repo/reset", {"confirm": True}).status_code == 400
    assert (victim / "f").exists()


def test_guard_applies(tmp_path, remote):
    workspace, project = build(tmp_path, remote.url, {})
    with serve(workspace) as c:
        assert c.request("PUT", f"{API}/app/repo", json={"analytics": None}).status_code == 403
        assert c.request("POST", f"{API}/app/repo/reset", json={"confirm": True}).status_code == 403
        r = c.request("PUT", f"{API}/app/repo", content="analytics=null",
                      headers={"Origin": BASE, "Content-Type": "text/plain"})
        assert r.status_code == 415
        r = c.request("PUT", f"{API}/app/repo", content=b"x" * 70_000,
                      headers={"Origin": BASE, "Content-Type": "application/json"})
        assert r.status_code == 413
        r = c.request("PUT", f"{API}/app/repo", json={"analytics": None},
                      headers={"Origin": "http://evil.example"})
        assert r.status_code == 403
        assert send(c, f"{API}/app/repo", [1, 2], "PUT").status_code == 400
    assert entry_of(project)["analytics"] == {}


def test_status_summary_carries_repo_and_toast(tmp_path, remote):
    workspace, project = build(tmp_path, remote.url, {})
    other = Project(workspace / "plain")
    other.init()
    other.save({"sources": [{"name": "app", "type": "github", "url": remote.url, "dir": "app"}]})
    with serve(workspace) as c:
        projects = {p["id"]: p for p in c.get("/api/status").json()["projects"]}
        assert projects["shop"]["repo"]["state"] in repo_watch.WORST
        assert projects["shop"]["repo"]["watching"] == 1 and "toast" not in projects["shop"]["repo"]
        assert "repo" not in projects["plain"]
        assert get(c, "/api/projects/shop").status_code == 200  # opens the project's Hub
        hub = c.app.state.hubs["shop"]
        hub.repo["toast"] = {"id": "x1", "text": "새 커밋 3개 반영", "at": "2024-01-02T10:00:00Z"}
        again = {p["id"]: p for p in c.get("/api/status").json()["projects"]}
        assert again["shop"]["repo"]["toast"]["text"] == "새 커밋 3개 반영"
        assert "repo" not in again["plain"]


def test_confirmed_change_resets_at_once_even_when_no_job_can_start(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url, {})
    ran(project)
    p = repo_store.paths(project, entry_of(project))
    published(project)
    repo_watch.write_watch(project, entry_of(project), repo_watch._blank())
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: False)  # another source's job holds the slot
    with serve(workspace) as c:
        r = put(c, {"history": {"last": 5}}, confirm=True)
        assert r.status_code == 200 and r.json()["started"] is False and r.json()["state"] == "never"
    for path in (p.store, p.snapshot, p.status, p.published, p.data / "watch.json", p.clone):
        assert not path.exists(), path  # history changed: the clone goes too
    assert entry_of(project)["analytics"] == {"history": {"last": 5}}


def test_needs_reset_compares_with_the_snapshot(tmp_path, remote, monkeypatch):
    workspace, project = build(tmp_path, remote.url, {})
    ran(project)
    p = repo_store.paths(project, entry_of(project))
    entry = entry_of(project)
    entry["analytics"] = {"branches": "default"}  # project.yaml edited by hand, the cache is still of "all"
    project.save({"sources": [entry]})
    calls = []
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: calls.append(a[3]) or True)
    with serve(workspace) as c:
        r = put(c, {"branches": "default"})
        assert r.status_code == 409 and r.json()["code"] == "needs_reset"
        assert p.store.exists() and calls == []
        assert put(c, {"branches": "default"}, confirm=True).json()["started"] is True
    assert not p.store.exists() and p.clone.exists()


def test_check_is_refused_while_a_check_runs(tmp_path, remote, monkeypatch):
    import asyncio
    import threading

    workspace, project = build(tmp_path, remote.url, {})
    release, entered, seen = threading.Event(), threading.Event(), []

    async def slow(ctx, project_, hub, source):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.02)
        return "same"

    monkeypatch.setattr(repo_watch, "poll_now", slow)
    with serve(workspace) as c:
        first = threading.Thread(target=lambda: seen.append(send(c, f"{API}/app/repo/check")))
        first.start()
        assert entered.wait(10)
        r = send(c, f"{API}/app/repo/check")
        assert r.status_code == 409 and r.json()["code"] == "busy" and r.json()["error"] == "이미 확인하는 중입니다."
        release.set()
        first.join(10)
        assert seen[0].json() == {"result": "same", "started": False}
        assert send(c, f"{API}/app/repo/check").status_code == 200  # the slot is free again
