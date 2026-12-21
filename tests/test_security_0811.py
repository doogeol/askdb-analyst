"""Security review 0.8.11: the GitHub source's token routes, its cache folder and its connections."""
import socket

import pytest
import yaml
from starlette.testclient import TestClient

from askdb import gh_http, github_sync, sources, web, website
from askdb.config import Project
from test_security_085 import LAN, PORT, TOKEN, enter, gate

BASE = "/api/projects/shop/sources/r/github"


def make_project(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ASKDB_HOME", str(tmp_path / "home"))
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    cfg = yaml.safe_load((p.root / "project.yaml").read_text())
    cfg["sources"] = [{"name": "r", "type": "github", "url": "https://github.com/o/r.git", "dir": "o__r"}]
    (p.root / "project.yaml").write_text(yaml.safe_dump(cfg))
    return p


MUTATING = [("PUT", "", {"issues": True}), ("PUT", "/token", {"token": "ghp_" + "a" * 36}),
            ("DELETE", "/token", None), ("POST", "/confirm-write-token", {"confirm": True}),
            ("POST", "/fetch", {})]


def test_another_pc_may_not_change_a_github_source_token_or_fetch(tmp_path, monkeypatch):
    make_project(tmp_path, monkeypatch)
    calls = []
    for name in ("set_token", "confirm_write", "drop_token", "start", "stop"):
        monkeypatch.setattr(github_sync, name, lambda *a, _n=name: calls.append(_n) or {"ok": 1})
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate()), base_url=LAN,
                    raise_server_exceptions=False) as other:
        enter(other)
        for method, tail, body in MUTATING:
            reply = other.request(method, BASE + tail, json=body, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, tail)
        assert calls == []
        # viewing and stopping stay open
        assert other.get(BASE).json().get("code") != "from_here_only"
        stop = other.post(BASE + "/stop", json={}, headers={"Origin": LAN})
        assert stop.json().get("code") != "from_here_only"


def test_this_pc_still_changes_a_github_source(tmp_path, monkeypatch):
    make_project(tmp_path, monkeypatch)
    local = f"http://127.0.0.1:{PORT}"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate()), base_url=local,
                    raise_server_exceptions=False) as here:
        here.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, tail, body in MUTATING:
            reply = here.request(method, BASE + tail, json=body, headers={"Origin": local})
            assert reply.json().get("code") != "from_here_only", (method, tail)


def test_cache_folder_never_equals_the_clone_of_a_dotted_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    url_a, dir_a = sources.parse_repo("https://github.com/foo/bar")
    url_b, dir_b = sources.parse_repo("https://github.com/foo/bar.gh")
    a = {"name": "a", "type": "github", "url": url_a, "dir": dir_a}
    clone_b = p.repos / dir_b
    (clone_b / ".git").mkdir(parents=True)
    (clone_b / "out" / "issues").mkdir(parents=True)
    (clone_b / "out" / "issues" / "0001-x.md").write_text("spoof")
    assert github_sync.cache_dir(p, a) != clone_b
    a["github"] = {"issues": True}
    assert github_sync._listed(p, a, github_sync.cache_dir(p, a), github_sync.settings_of(a)) == []
    assert github_sync._listed(p, a, clone_b, github_sync.settings_of(a)) == []  # a folder with .git is never read
    github_sync.forget(p, a)
    assert (clone_b / ".git").is_dir() and (clone_b / "out" / "issues" / "0001-x.md").exists()


def test_forget_refuses_a_cache_folder_that_holds_git(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    a = {"name": "a", "type": "github", "url": "https://github.com/foo/bar", "dir": "foo__bar"}
    cache = github_sync.cache_dir(p, a)
    (cache / ".git").mkdir(parents=True)
    github_sync.forget(p, a)
    assert (cache / ".git").is_dir()


def test_an_old_dot_gh_cache_moves_once_but_a_clone_stays(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    a = {"name": "a", "type": "github", "url": "https://github.com/foo/bar", "dir": "foo__bar"}
    old = p.repos / "foo__bar.gh"
    (old / "out").mkdir(parents=True)
    (old / "state.json").write_text("{}")
    cache = github_sync.cache_dir(p, a)
    assert cache == p.repos / "_gh" / "foo__bar" and (cache / "state.json").exists() and not old.exists()
    # a clone of foo/bar.gh has .git: never moved
    b = {"name": "b", "type": "github", "url": "https://github.com/foo/x", "dir": "foo__x"}
    clone = p.repos / "foo__x.gh"
    (clone / ".git").mkdir(parents=True)
    (clone / "state.json").write_text("{}")
    github_sync.cache_dir(p, b)
    assert (clone / ".git").is_dir() and (clone / "state.json").exists()
    # a folder with none of the cache's own files is left alone
    c = {"name": "c", "type": "github", "url": "https://github.com/foo/y", "dir": "foo__y"}
    other = p.repos / "foo__y.gh"
    other.mkdir()
    (other / "readme.txt").write_text("x")
    github_sync.cache_dir(p, c)
    assert (other / "readme.txt").exists()


# --- connections ------------------------------------------------------------------------------------------------

def test_plain_http_is_refused_unless_the_test_flag_is_on(monkeypatch):
    monkeypatch.setattr(gh_http, "ALLOW_HTTP_LOOPBACK", False, raising=False)
    api = gh_http.api_for("127.0.0.1:9", "http")
    with pytest.raises(gh_http.GhError) as caught:
        gh_http.get(api, "/repos/o/r")
    assert caught.value.kind == "refused" and "https" in caught.value.message


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254"])
def test_a_host_that_resolves_to_loopback_or_metadata_is_not_contacted(monkeypatch, ip):
    monkeypatch.setattr(gh_http, "ALLOW_HTTP_LOOPBACK", False, raising=False)
    monkeypatch.setattr(website, "lookup", lambda host, port: [ip])
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    made = []
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: made.append(a) or (_ for _ in ()).throw(OSError("no")))
    api = gh_http.api_for("ghe.example.com")
    with pytest.raises(gh_http.GhError) as caught:
        gh_http.get(api, "/repos/o/r")
    assert caught.value.kind == "refused" and made == []


def test_an_internal_enterprise_host_is_connected_by_the_checked_address(monkeypatch):
    monkeypatch.setattr(gh_http, "ALLOW_HTTP_LOOPBACK", False, raising=False)
    monkeypatch.setattr(website, "lookup", lambda host, port: ["10.1.2.3"])
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    seen = []

    def refuse(address, *a, **k):
        seen.append(address)
        raise OSError("down")
    monkeypatch.setattr(socket, "create_connection", refuse)
    with pytest.raises(gh_http.GhError) as caught:
        gh_http.get(gh_http.api_for("ghe.example.com"), "/repos/o/r")
    assert caught.value.kind == "network" and seen and seen[0][0] == "10.1.2.3"
