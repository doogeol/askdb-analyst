"""The initial password is never usable beyond this PC: no non-loopback bind until it is changed, whatever the
way in (screen start, address change while running, restart, command line, restore), and nobody on another
address logs in with it."""
import asyncio
import json
import re

import pytest
from starlette.testclient import TestClient

from askdb import hub, hub_admin, hub_listen, lanaccess, web, web_hub
from askdb.hub_admin import DEFAULT_PASSWORD
from test_hub_admin import NEW, fails, gate
from test_web import PORT, TOKEN, post
from test_web_hub import app, data_dir, turn_on, ws  # noqa: F401

BEYOND = ("all", "0.0.0.0", "192.168.1.20", "10.0.0.5", "100.64.0.1")


@pytest.fixture
def recorded(monkeypatch):
    """A listener that binds nothing but remembers where it was asked to listen."""
    seen = []

    async def start(self, store, address, port=None):
        seen.append(address)
        self.address, self.port, self.task = address, port or 20999, asyncio.create_task(asyncio.sleep(60))
        store.set_listening({"address": address, "port": self.port, "host": "", "ips": ["127.0.0.1"]})

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
        self.task = None

    monkeypatch.setattr(hub_listen.Runner, "start", start)
    monkeypatch.setattr(hub_listen.Runner, "stop", stop)
    return seen


def test_the_screen_never_starts_beyond_loopback_with_the_initial_password(ws, recorded):
    with app(ws) as c:
        turn_on(c)
        for address in BEYOND:
            reply = post(c, "/api/hub/start", {"address": address})
            assert (reply.status_code, reply.json()["code"]) == (409, "default_password"), address
            assert DEFAULT_PASSWORD not in reply.text
        assert recorded == [] and not c.get("/api/hub").json()["running"]
        # no address at all means this PC only
        assert post(c, "/api/hub/start", {}).status_code == 200 and recorded == ["127.0.0.1"]
        assert c.get("/api/hub").json()["address"] == "127.0.0.1"


def test_an_address_change_while_running_is_refused_and_the_listener_stays_on_this_pc(ws, recorded):
    with app(ws) as c:
        turn_on(c)
        post(c, "/api/hub/start", {"address": "127.0.0.1"})
        reply = post(c, "/api/hub/start", {"address": "all"})
        assert (reply.status_code, reply.json()["code"]) == (409, "default_password")
        shown = c.get("/api/hub").json()
        assert shown["running"] and shown["address"] == "127.0.0.1" and recorded == ["127.0.0.1"]
        # once the password is changed the same request goes through
        assert post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": NEW}).json() == {"ok": True}
        assert post(c, "/api/hub/start", {"address": "all"}).status_code == 200
        assert recorded == ["127.0.0.1", "all"]


def test_a_restart_never_listens_beyond_loopback_with_the_initial_password(ws, recorded):
    with app(ws) as c:
        turn_on(c)  # the wish to listen on all addresses is on file, as if written by hand or by an older build
        hub.Hub(data_dir()).set_intent(listen=True, address="all", port=20998)
    with app(ws) as c:
        post(c, "/api/hub/unlock", {"password": DEFAULT_PASSWORD})
        shown = c.get("/api/hub").json()
        assert not shown["running"] and recorded == []
        assert shown["error"] and DEFAULT_PASSWORD not in json.dumps(shown)


def test_a_restart_after_the_change_listens_where_it_did(ws, recorded):
    with app(ws) as c:
        turn_on(c)
        post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": NEW})
        post(c, "/api/hub/start", {"address": "all"})
    with app(ws) as c:
        post(c, "/api/hub/unlock", {"password": NEW})
        assert c.get("/api/hub").json()["running"] and recorded[-1] == "all"


def test_the_initial_password_does_not_open_a_hub_that_listens_beyond_this_pc(ws, recorded):
    with app(ws) as c:
        turn_on(c)
        post(c, "/api/hub/password", {"current": DEFAULT_PASSWORD, "new": NEW})
        post(c, "/api/hub/start", {"address": "all"})
        post(c, "/api/hub/lock")
        for route, body in (("unlock", {"password": DEFAULT_PASSWORD}), ("mode", {"on": True, "password": DEFAULT_PASSWORD})):
            reply = post(c, f"/api/hub/{route}", body)
            assert (reply.status_code, reply.json()["code"]) == (401, "bad_password"), route
        assert c.get("/api/hub").status_code == 401
        assert post(c, "/api/hub/unlock", {"password": NEW}).status_code == 200


def test_another_address_never_logs_in_with_the_initial_password(ws):
    host = f"192.168.77.5:{PORT}"
    lan = lanaccess.Gate("k" * 24, {host}, [f"http://{host}/"], "192.168.77.5", PORT)
    with TestClient(web.create_app(ws, PORT, TOKEN, lan=lan), base_url=f"http://{host}") as far:
        far.cookies.set(f"askdb_{PORT}", lan.session)
        for route, body in (("unlock", {"password": DEFAULT_PASSWORD}), ("mode", {"on": True, "password": DEFAULT_PASSWORD}),
                            ("password", {"current": DEFAULT_PASSWORD, "new": NEW})):
            reply = far.post(f"/api/hub/{route}", json=body, headers={"Origin": f"http://{host}"})
            assert (reply.status_code, reply.json()["code"]) == (403, "from_here_only"), route
    # and a client that reaches the loopback socket from another address is not this PC either
    with TestClient(web.create_app(ws, PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}", client=("10.1.2.3", 5555)) as far:
        far.cookies.set(f"askdb_{PORT}", TOKEN)
        reply = far.post("/api/hub/unlock", json={"password": DEFAULT_PASSWORD}, headers={"Origin": f"http://127.0.0.1:{PORT}"})
        assert reply.status_code == 403
    assert not data_dir().exists()


def test_the_command_line_refuses_the_same_addresses(tmp_path):
    g, _ = gate(tmp_path)
    g.unlock(DEFAULT_PASSWORD)
    for address in BEYOND:
        assert fails(g.check_listen, hub.check_address(address)).code == "default_password", address
    g.check_listen("127.0.0.1")
    g.check_listen(hub.check_address("127.0.0.2"))
    assert DEFAULT_PASSWORD not in hub_admin.NOT_LOOPBACK and DEFAULT_PASSWORD not in hub_admin.DEFAULT_WARNING


def test_a_lost_or_unusable_record_is_never_the_initial_password(tmp_path):
    g, _ = gate(tmp_path)
    g.unlock(DEFAULT_PASSWORD)
    hub.Hub(tmp_path).create()
    (tmp_path / "admin.json").unlink()
    assert g.state() == "broken" and g.default_password  # counts as the initial one for listening: loopback only
    assert fails(g.check_listen, "all").code == "default_password"
    assert fails(g.unlock, DEFAULT_PASSWORD).code == "broken"
    assert fails(g.apply_restored, {"on": True}).code == "broken"  # nothing to keep, nothing invented
    assert not (tmp_path / "admin.json").exists()


def test_the_initial_password_stands_in_no_text_of_the_project():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    found = []
    for path in list(root.glob("*.md")) + list((root / "docs").rglob("*")) + list((root / "askdb").rglob("*")):
        if not path.is_file() or path.suffix not in (".md", ".py", ".js", ".html", ".css", ".txt", ".json"):
            continue
        text = path.read_text("utf-8", "replace")
        if path.name == "hub_admin.py":
            text = text.replace(f'DEFAULT_PASSWORD = "{DEFAULT_PASSWORD}"', "")
        if re.search(rf"(?<![0-9A-Za-z.]){DEFAULT_PASSWORD}(?![0-9A-Za-z])", text):
            found.append(str(path.relative_to(root)))
    assert found == []
