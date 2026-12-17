"""설정 › 중계 서버 모드 and the 중계 서버 menu: the gate on every route."""
import contextlib
import io
import json
import re
import time
import zipfile

import pytest
from starlette.testclient import TestClient

from askdb import account, hub, hub_admin, lanaccess, netaddr, peer, peer_wire, prefsbackup, web, web_hub
from askdb.hub_admin import DEFAULT_PASSWORD
from hubfix import Member
from peerfix import make_workspace
from test_web import PORT, TOKEN, post

NEW = "a-better-one"
LOOP = [{"ip": "127.0.0.1", "usable": True, "recommended": True, "label": "loop", "group": "lan"}]
COOKIE = f"hubadmin-{PORT}"
ROUTES = (("GET", "/api/hub"), ("POST", "/api/hub/lock"), ("POST", "/api/hub/password"), ("POST", "/api/hub/start"),
          ("POST", "/api/hub/stop"), ("GET", "/api/hub/invites"), ("POST", "/api/hub/invites"),
          ("DELETE", "/api/hub/invites/abc"), ("GET", "/api/hub/members"),
          ("POST", "/api/hub/members/0123456789abcdef/approve"), ("GET", "/api/hub/usage"),
          ("POST", "/api/hub/cleanup"), ("GET", "/api/hub/log"), ("PUT", "/api/hub/settings"),
          ("GET", "/api/hub/backup"), ("DELETE", "/api/hub/data"))


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: LOOP)
    make_workspace(tmp_path / "ws")
    return tmp_path / "ws"


@contextlib.contextmanager
def app(ws, lan=None):
    with TestClient(web.create_app(ws, PORT, TOKEN, lan=lan), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def turn_on(c, password=DEFAULT_PASSWORD):
    return post(c, "/api/hub/mode", {"on": True, "password": password})


def data_dir():
    return account.folder() / "hub"


def test_off_by_default_and_every_route_needs_the_session(ws):
    with app(ws) as c:
        assert c.get("/api/hub/mode").json() == {"on": False, "unlocked": False, "default_password": True,
                                                 "problem": None, "wait": 0}
        for method, path in ROUTES:
            reply = post(c, path, method=method)
            assert (reply.status_code, reply.json()["code"]) == (401, "hub_locked"), (method, path)
        assert post(c, "/api/hub/mode", {"on": False}).json()["code"] == "hub_locked"
        # multipart restore, too
        reply = c.post("/api/hub/restore", headers={"Origin": f"http://127.0.0.1:{PORT}"},
                       files={"file": ("x.zip", b"x")}, data={"password": DEFAULT_PASSWORD})
        assert reply.status_code == 401 and reply.json()["code"] == "hub_locked"
        c.cookies.set(COOKIE, "forged", path="/api/hub")
        assert c.get("/api/hub").status_code == 401
        assert not data_dir().exists()
        c.cookies.clear()
        assert c.get("/api/hub/mode").status_code == 401  # and askdb's own session first


def test_turn_on_wrong_password_and_delay(ws):
    with app(ws) as c:
        reply = turn_on(c, "wrong")
        assert reply.status_code == 401 and reply.json()["code"] == "bad_password" and reply.json()["wait"] == 0
        for _ in range(hub_admin.FREE_TRIES):
            reply = post(c, "/api/hub/unlock", {"password": "wrong"})
        assert reply.json()["wait"] > 0
        assert turn_on(c).status_code == 401  # the right one waits too
        record = json.loads((data_dir() / "admin.json").read_text())
        record["next_try"] = time.time() + 600  # a slow machine must not outwait the delay
        (data_dir() / "admin.json").write_text(json.dumps(record))
    with app(ws) as c:  # a new app instance keeps the delay
        found = c.get("/api/hub/mode").json()
        assert found["wait"] > 0 and not found["on"]
        assert post(c, "/api/hub/unlock", {"password": DEFAULT_PASSWORD}).status_code == 401
        assert post(c, "/api/hub/unlock", {"password": 7}).status_code == 400


def test_the_whole_menu(ws):
    with app(ws) as c:
        reply = turn_on(c)
        assert reply.json()["on"] and reply.json()["unlocked"] and reply.json()["default_password"]
        header = reply.headers["set-cookie"]
        assert COOKIE in header and "HttpOnly" in header and "SameSite=strict" in header and "Path=/api/hub" in header
        found = c.get("/api/hub").json()
        assert not found["running"] and found["address"] == "127.0.0.1" and found["note"] == web_hub.NOTE
        assert found["firewall"]["note"] and found["settings"]["approve"] == "manual"
        assert post(c, "/api/hub/invites", {"hours": 24}).json()["code"] == "off"
        assert post(c, "/api/hub/start", {"address": "all"}).json()["code"] == "default_password"
        assert post(c, "/api/hub/start", {"address": "10.0.0.5"}).status_code == 409
        assert post(c, "/api/hub/start", {"address": "8.8.8.8"}).status_code == 400
        assert post(c, "/api/hub/start", {"port": 80}).status_code == 400
        started = post(c, "/api/hub/start", {"address": "127.0.0.1"}).json()
        assert started["running"] and started["port"] >= 1024
        made = post(c, "/api/hub/invites", {"hours": 24}).json()
        invite = peer_wire.decode_invite(made["code"], peer_wire.HUB)
        assert invite.port == started["port"] and invite.ips == ("127.0.0.1",)
        assert c.get("/api/hub/invites").json()["invites"][0]["id"] == made["id"]
        store = hub.Hub(data_dir())
        member = Member("옆 PC")
        invite, body = member.body(made["code"])
        body, digits = member.proof(store, invite, body)
        store.enrol(body)
        listed = c.get("/api/hub/members").json()["members"][0]
        assert listed["state"] == "pending" and listed["digits"] == digits and listed["host"] == "pc"
        assert c.get("/api/hub").json()["pending"] == 1
        assert post(c, f"/api/hub/members/{member.id}/approve").json() == {"ok": True}
        assert post(c, f"/api/hub/members/{member.id}/approve").status_code == 409
        assert post(c, f"/api/hub/members/{member.id}/x").status_code == 400
        assert post(c, "/api/hub/members/0123456789abcdef/block").status_code == 404
        usage = c.get("/api/hub/usage").json()
        assert usage["packages"] == 0 and usage["per_member"][0]["id"] == member.id and usage["free_bytes"] > 0
        assert set(post(c, "/api/hub/cleanup").json()["removed"]) == {"packages", "boxed", "bytes"}
        log = c.get("/api/hub/log").json()
        assert {"enrol", "member.approve", "start"} <= {x["action"] for x in log["lines"]}
        assert c.get(f"/api/hub/log?after={log['next']}").json()["lines"] == []
        assert c.get("/api/hub/log?after=x").status_code == 400
        assert post(c, "/api/hub/settings", {"keep_days": 7}, "PUT").json()["settings"]["keep_days"] == 7
        assert post(c, "/api/hub/settings", {"approve": "auto"}, "PUT").status_code == 400
        assert post(c, f"/api/hub/invites/{made['id']}", method="DELETE").json() == {"ok": True}
        assert post(c, f"/api/hub/invites/{made['id']}", method="DELETE").status_code == 404
        assert post(c, "/api/hub/stop").json()["running"] is False
        assert post(c, "/api/hub/lock").json() == {"ok": True}
        assert c.get("/api/hub").status_code == 401


def test_password_change_and_listening_beyond_loopback(ws, monkeypatch):
    with app(ws) as c:
        turn_on(c)
        assert post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": "abc"}).json()["code"] == "too_short"
        assert post(c, "/api/hub/password", {"current": "no", "new": NEW}).json()["code"] == "bad_password"
        assert post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": NEW}).json() == {"ok": True}
        assert c.get("/api/hub/mode").json() == {"on": True, "unlocked": True, "default_password": False,
                                                 "problem": None, "wait": 0}
        assert post(c, "/api/hub/start", {"address": "10.99.99.99"}).status_code == 400  # not this PC's


def test_running_again_only_when_the_person_started_it(ws):
    with app(ws) as c:
        turn_on(c)
        post(c, "/api/hub/start", {"address": "127.0.0.1"})
    with app(ws) as c:
        post(c, "/api/hub/unlock", {"password": DEFAULT_PASSWORD})
        assert c.get("/api/hub").json()["running"]
        assert post(c, "/api/hub/mode", {"on": False}).json()["on"] is False
        assert c.get("/api/hub").status_code == 401
    with app(ws) as c:
        assert not c.get("/api/hub/mode").json()["on"]
        turn_on(c)
        assert not c.get("/api/hub").json()["running"]  # turning off forgot the wish to listen


def test_a_session_idles_out(ws, monkeypatch):
    now = [0.0]
    real = hub_admin.HubAdmin
    monkeypatch.setattr(hub_admin, "HubAdmin", lambda folder: real(folder, monotonic=lambda: now[0]))
    with app(ws) as c:
        turn_on(c)
        now[0] += hub_admin.IDLE - 5
        assert c.get("/api/hub").status_code == 200
        now[0] += hub_admin.IDLE + 1
        assert c.get("/api/hub").json()["code"] == "hub_locked"
        assert c.get("/api/hub/mode").json()["unlocked"] is False


def test_another_pc_gets_nothing_of_the_hub(ws):
    key = "k" * 24
    host = f"192.168.77.5:{PORT}"
    gate = lanaccess.Gate(key, {host}, [f"http://{host}/"], "192.168.77.5", PORT)
    application = web.create_app(ws, PORT, TOKEN, lan=gate)
    with TestClient(application, base_url=f"http://{host}") as far:
        far.cookies.set(f"askdb_{PORT}", gate.session)
        assert far.get("/api/status").status_code == 200
        for method, path in ROUTES + (("GET", "/api/hub/mode"), ("POST", "/api/hub/mode"), ("POST", "/api/hub/unlock"),
                                      ("POST", "/api/hub/restore"), ("GET", "/api/hub/x/y")):
            reply = far.request(method, path, json={"password": DEFAULT_PASSWORD, "on": True},
                                headers={"Origin": f"http://{host}"})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
    assert not data_dir().exists()


def test_the_web_app_serves_no_hub_listener_route(ws):
    application = web.create_app(ws, PORT, TOKEN)
    assert not [r.path for r in application.routes if getattr(r, "path", "").startswith("/h1")]


def test_nothing_else_turns_it_on(ws, tmp_path):
    """Settings files and a settings backup cannot set the mode: only admin.json, after a password."""
    with app(ws) as c:
        account.folder().mkdir(parents=True, exist_ok=True)
        (account.folder() / "settings.json").write_text(json.dumps({"hub": {"on": True}, "on": True}))
        (account.folder() / "lan.json").write_text(json.dumps({"on": True, "hub": True}))
        assert not c.get("/api/hub/mode").json()["on"]
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(forged, "w") as archive:
        archive.writestr("hub/admin.json", json.dumps({"on": True}))
        archive.writestr("../hub/admin.json", "{}")
    with pytest.raises(Exception):
        prefsbackup.restore(forged)
    assert not (data_dir() / "admin.json").exists()
    assert not [n for n in prefsbackup.IN_ARCHIVE if n.startswith("hub")]


def test_admin_json_lost_with_data_present(ws):
    with app(ws) as c:
        turn_on(c)
        (data_dir() / "admin.json").unlink()
        found = c.get("/api/hub/mode").json()
        assert not found["on"] and "admin.json" in found["problem"]
        assert c.get("/api/hub").status_code == 401  # the old session is nothing now
        for reply in (turn_on(c), post(c, "/api/hub/unlock", {"password": DEFAULT_PASSWORD})):
            assert reply.status_code == 409 and reply.json()["code"] == "broken"
        assert post(c, "/api/hub/mode", {"on": False}).status_code == 401
    with app(ws) as c:
        assert not c.get("/api/hub/mode").json()["on"]


def test_backup_restore_and_delete(ws):
    origin = {"Origin": f"http://127.0.0.1:{PORT}"}
    with app(ws) as c:
        turn_on(c)
        post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": NEW})
        reply = c.get("/api/hub/backup")
        assert reply.status_code == 200 and "hub-backup-" in reply.headers["content-disposition"]
        data = reply.content
        assert sorted(zipfile.ZipFile(io.BytesIO(data)).namelist()) == ["admin.json", "hub.sqlite3", "identity.json"]
        bad = c.post("/api/hub/restore", headers=origin, files={"file": ("b.zip", data)}, data={"password": "no"})
        assert bad.json()["code"] == "bad_password"
        junk = c.post("/api/hub/restore", headers=origin, files={"file": ("b.zip", b"junk")}, data={"password": NEW})
        assert junk.json()["code"] == "bad_archive"
        assert c.post("/api/hub/restore", headers=origin, data={"password": NEW}, files={"other": ("x", b"")}
                      ).status_code == 400
        done = c.post("/api/hub/restore", headers=origin, files={"file": ("b.zip", data)}, data={"password": NEW})
        assert done.json() == {"ok": True} and c.get("/api/hub").status_code == 401
        post(c, "/api/hub/unlock", {"password": NEW})
        assert post(c, "/api/hub/data", {"password": NEW}, "DELETE").status_code == 400
        assert post(c, "/api/hub/data", {"password": "no", "confirm": "삭제"}, "DELETE").status_code == 401
        post(c, "/api/hub/start", {"address": "127.0.0.1"})
        assert post(c, "/api/hub/data", {"password": NEW, "confirm": "삭제"}, "DELETE").json() == {"ok": True}
        assert not data_dir().exists() and c.get("/api/hub/mode").json()["on"] is False


def test_without_cryptography(ws, monkeypatch):
    monkeypatch.setattr(peer, "available", lambda: (False, peer.NO_CRYPTO))
    with app(ws) as c:
        found = c.get("/api/hub/mode").json()
        assert found["on"] is False and "cryptography" in found["problem"]
        assert turn_on(c).status_code == 403 and not data_dir().exists()


def test_the_initial_password_is_in_no_answer_and_no_file(ws, capsys):
    bodies = []
    with app(ws) as c:
        for reply in (c.get("/api/hub/mode"), turn_on(c, "wrong"), turn_on(c), c.get("/api/hub"),
                      post(c, "/api/hub/start", {"address": "all"}), post(c, "/api/hub/start"),
                      post(c, "/api/hub/invites", {"hours": 1}), c.get("/api/hub/log"), c.get("/api/hub/usage"),
                      c.get("/api/hub/members")):
            bodies.append(reply.text)
    text = "\n".join(bodies) + capsys.readouterr().out
    for path in data_dir().rglob("*"):
        if path.is_file() and (path.name.startswith("hub.log") or path.name == "admin.json"):
            text += path.read_text("utf-8", "replace")
    # ids, ports, times and hashes are letters and numbers: look for the password standing alone
    assert not re.search(rf"(?<![0-9A-Za-z.]){DEFAULT_PASSWORD}(?![0-9A-Za-z])", text)
