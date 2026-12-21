"""GitHub issues, pull requests and Projects over HTTP (design-github-api section 3). The routes are tested against a
recording fake of the `github_sync` functions (the signatures of section 2), so that no network is ever touched;
one test also runs the real module's `status` where it exists."""
import contextlib
import copy
import logging
import re
import sys
import types

import pytest
from starlette.testclient import TestClient

try:
    from askdb import github_sync
except ImportError:  # the backend is not there yet: a stand-in with the same names lets the routes load
    github_sync = types.ModuleType("askdb.github_sync")
    for _name in ("target", "settings_of", "normalise", "status", "set_token", "drop_token", "confirm_write", "start", "stop", "forget"):
        setattr(github_sync, _name, None)
    sys.modules["askdb.github_sync"] = github_sync
    import askdb
    askdb.github_sync = github_sync

from askdb import web, web_github
from askdb.config import Project

PORT, TOKEN = 4849, "t" * 24
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/sources"
SECRET = "ghp_" + "Zq7" * 12 + "a1b2"
KEYS = ("issues", "pulls", "projects", "comments", "releases")


class Fake:
    """What the routes call; `calls` records them in order."""

    def __init__(self):
        self.calls = []
        self.token = None
        self.confirmed = False
        self.running = False
        self.write = False
        self.can_start = True
        self.settings = {"issues": True, "pulls": False, "projects": True, "comments": True, "releases": False}

    def target(self, entry):
        return None if "/" in entry["url"].replace("https://github.com/", "", 1).strip("/").replace(".git", "").replace("/", "", 1) else object()

    def settings_of(self, entry):
        return {**self.settings, **(entry.get("github") or {})}

    def normalise(self, value):
        unknown = sorted(set(value) - set(KEYS))
        if unknown or not all(isinstance(v, bool) for v in value.values()):
            raise ValueError("github 설정이 올바르지 않습니다: " + ", ".join(unknown))
        return {**self.settings, **value}

    def status(self, project, entry):
        settings = self.settings_of(entry)
        state = "running" if self.running else "write_scopes" if self.write and not self.confirmed and self.token else "idle"
        return {"available": True, "host": "github.com", "repo": "acme/widgets", "enterprise": False, "settings": settings,
                "effective": {"projects": bool(settings["projects"] and self.token)},
                "token": {"present": bool(self.token), "last4": self.token[-4:] if self.token else None,
                          "kind": "classic" if self.token else None, "write": self.write, "write_confirmed": self.confirmed,
                          "scopes": ["repo"] if self.write else None, "shared_with": 1},
                "state": state, "counts": {"issues": 312, "pulls": 0, "projects": 2}, "last_sync": "2026-12-17T10:02:11",
                "complete": True, "pending_ingest": False, "rate": None, "limited_until": None,
                "progress": {"phase": "issues", "done": 1, "total": 2, "eta_s": 3} if self.running else None, "errors": []}

    def set_token(self, project, entry, token):
        self.calls.append(("set_token", len(token)))
        self.token = token
        return self.status(project, entry)

    def drop_token(self, project, entry):
        self.calls.append(("drop_token",))
        self.token = None
        return self.status(project, entry)

    def confirm_write(self, project, entry):
        self.calls.append(("confirm_write",))
        self.confirmed = True
        return self.status(project, entry)

    def start(self, project, entry, full=False):
        self.calls.append(("start", full))
        return self.can_start

    def stop(self, project, entry):
        self.calls.append(("stop",))
        return True

    def forget(self, project, entry):
        self.calls.append(("forget",))


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    for name in ("target", "settings_of", "normalise", "status", "set_token", "drop_token", "confirm_write", "start", "stop", "forget"):
        monkeypatch.setattr(web_github.github_sync, name, getattr(f, name), raising=False)
    return f


def build(tmp_path):
    workspace = tmp_path / "ws"
    project = Project(workspace / "shop")
    project.init()
    (workspace / "shop" / "plain").mkdir(parents=True, exist_ok=True)
    project.save({"sources": [
        {"name": "w", "type": "github", "url": "https://github.com/acme/widgets.git", "dir": "acme__widgets"},
        {"name": "deep", "type": "github", "url": "https://github.com/acme/widgets/tree/main/a/b", "dir": "deep"},
        {"name": "files", "type": "folder", "path": str(workspace / "shop" / "plain")}]})
    return workspace, project


@contextlib.contextmanager
def serve(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, path, data=None, method="POST"):
    if data is None and method != "GET":
        data = {}
    return c.request(method, path, json=data, headers={"Origin": BASE})


def entry_of(project, name="w"):
    return next(s for s in project.load()["sources"] if s["name"] == name)


def test_status_shape_and_not_github(tmp_path, fake):
    workspace, _ = build(tmp_path)
    with serve(workspace) as c:
        body = send(c, f"{API}/w/github", method="GET").json()
        assert body["available"] is True and body["repo"] == "acme/widgets"
        assert set(body["settings"]) == set(KEYS) and body["token"]["present"] is False
        assert send(c, f"{API}/files/github", method="GET").json()["code"] == "not_github"  # a folder
        assert send(c, f"{API}/deep/github", method="GET").json()["code"] == "not_github"  # not owner/repo
        assert send(c, f"{API}/none/github", method="GET").status_code == 404
        for path, method in (("", "PUT"), ("/token", "PUT"), ("/token", "DELETE"), ("/confirm-write-token", "POST"),
                             ("/fetch", "POST"), ("/stop", "POST")):
            r = send(c, f"{API}/files/github{path}", {"github": {}, "token": "x", "confirm": True}, method)
            assert r.status_code == 404 and r.json()["code"] == "not_github", (path, method)
    assert fake.calls == []


def test_settings_are_validated_and_saved(tmp_path, fake):
    workspace, project = build(tmp_path)
    with serve(workspace) as c:
        for bad in (None, [], "x", {"nope": True}, {"issues": "yes"}):
            r = send(c, f"{API}/w/github", {"github": bad}, "PUT")
            assert r.status_code == 400 and r.json()["code"] == "bad_settings", bad
        assert send(c, f"{API}/w/github", {}, "PUT").status_code == 400
        assert "github" not in entry_of(project)
        r = send(c, f"{API}/w/github", {"github": {"pulls": True, "releases": True}}, "PUT")
        assert r.status_code == 200 and r.json()["settings"]["pulls"] is True
        assert entry_of(project)["github"] == {"issues": True, "pulls": True, "projects": True, "comments": True, "releases": True}
        assert fake.calls == []
        off = {k: False for k in KEYS}
        assert send(c, f"{API}/w/github", {"github": off}, "PUT").status_code == 200
        assert fake.calls == [("stop",), ("forget",)]  # everything off: a running fetch stops, the cache goes
        assert entry_of(project)["github"] == off


def test_token_is_checked_and_never_echoed(tmp_path, fake, caplog):
    caplog.set_level(logging.DEBUG)
    workspace, project = build(tmp_path)
    with serve(workspace) as c:
        for bad in (None, 5, "", "   ", "a\nb", "a b", "x" * 401, "토큰", "a\x00b"):
            r = send(c, f"{API}/w/github/token", {"token": bad}, "PUT")
            assert r.status_code == 400 and r.json()["code"] == "token", repr(bad)
        assert send(c, f"{API}/w/github/token", {}, "PUT").status_code == 400
        assert fake.calls == []
        r = send(c, f"{API}/w/github/token", {"token": f"  {SECRET}\n"}, "PUT")
        assert r.status_code == 200 and fake.calls == [("set_token", len(SECRET))]  # trimmed, one line
        assert r.json()["token"]["present"] is True and r.json()["token"]["last4"] == "a1b2"
        everything = [r.text, send(c, f"{API}/w/github", method="GET").text, str(r.headers)]
        wrong = send(c, f"{API}/w/github/token", {"token": SECRET + " x"}, "PUT")
        everything += [wrong.text]
        assert wrong.status_code == 400
        for text in everything + [caplog.text, (project.root / "project.yaml").read_text(encoding="utf-8")]:
            assert SECRET not in text and SECRET[:-4] not in text
        gone = send(c, f"{API}/w/github/token", method="DELETE")
        assert gone.status_code == 200 and gone.json()["token"]["present"] is False


def test_confirm_write_token_needs_a_yes(tmp_path, fake):
    workspace, _ = build(tmp_path)
    fake.token, fake.write = SECRET, True
    with serve(workspace) as c:
        assert send(c, f"{API}/w/github", method="GET").json()["state"] == "write_scopes"
        for body in ({}, {"confirm": "true"}, {"confirm": False}, {"confirm": 1}):
            assert send(c, f"{API}/w/github/confirm-write-token", body).status_code == 400
        assert fake.calls == []
        r = send(c, f"{API}/w/github/confirm-write-token", {"confirm": True})
        assert r.status_code == 200 and r.json()["token"]["write_confirmed"] is True and r.json()["state"] == "idle"


def test_fetch_and_stop(tmp_path, fake):
    workspace, _ = build(tmp_path)
    with serve(workspace) as c:
        url = f"{API}/w/github/fetch"
        assert send(c, url, {"full": "yes"}).status_code == 400
        assert send(c, url).json() == {"started": True} and fake.calls[-1] == ("start", False)
        assert send(c, url, {"full": True}).json() == {"started": True} and fake.calls[-1] == ("start", True)
        fake.can_start = False
        r = send(c, url)
        assert r.status_code == 409 and r.json()["code"] == "busy"
        fake.can_start, fake.running = True, True
        assert send(c, url).json()["code"] == "busy"
        assert send(c, f"{API}/w/github/stop").json() == {"stopped": True}
        fake.running, fake.token, fake.write = False, SECRET, True
        r = send(c, url)
        assert r.status_code == 409 and r.json()["code"] == "write_scopes"
        fake.confirmed = True
        assert send(c, url).json() == {"started": True}
        calls = len(fake.calls)
        off = {k: False for k in KEYS}
        send(c, f"{API}/w/github", {"github": off}, "PUT")
        r = send(c, url)
        assert r.status_code == 409 and r.json()["code"] == "off"
        assert ("start", False) not in fake.calls[calls + 2:]
        # projects alone count only while a token exists
        send(c, f"{API}/w/github", {"github": {**off, "projects": True}}, "PUT")
        fake.token = None
        assert send(c, url).json()["code"] == "off"


def test_no_network_in_the_routes():
    text = open(web_github.__file__, encoding="utf-8").read()
    imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", text, re.M)
    assert not {"socket", "http", "urllib", "subprocess", "requests", "httpx", "ssl"} & {i.split(".")[0] for i in imports}, imports
    assert "mutation" not in text.lower()


@pytest.mark.skipif(not hasattr(github_sync, "settings_of") or github_sync.status is None, reason="the backend is not there yet")
def test_the_real_module_answers_without_network(tmp_path, monkeypatch):
    import socket

    def refuse(*a, **k):
        raise AssertionError("a network connection was opened")

    workspace, project = build(tmp_path)
    with serve(workspace) as c:
        # Windows asyncio creates its loop with a local TCP socketpair. Once the loop
        # exists, forbid all connects, including loopback, for both status requests.
        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", refuse)
        body = send(c, f"{API}/w/github", method="GET").json()
        assert body["available"] is True and body["repo"] == "acme/widgets" and body["host"] == "github.com"
        assert body["token"]["present"] is False and body["state"] in ("idle", "never")
        assert set(body["settings"]) == set(KEYS) and "errors" in body and "counts" in body
        assert send(c, f"{API}/files/github", method="GET").json()["code"] == "not_github"
