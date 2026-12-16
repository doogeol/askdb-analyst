"""Fixes from the 0.8.5 security review of the combined branches: other PCs' sessions, changes only this PC
may make, the arrival address with every adapter open, the restore's safety copy, the fair queue on
'자동 전환', the data map's masking."""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.testclient import TestClient

from askdb import account, lanaccess, prefsbackup, runq, schema_digest, vault, web

TOKEN = "t" * 43
LAN_IP, PORT = "10.1.2.3", 8765
LAN = f"http://{LAN_IP}:{PORT}"
KEY = "k" * 32
CANARY = "sk-canary-security-085-never-in-plain-copies"


def gate():
    return lanaccess.Gate(KEY, {f"{LAN_IP}:{PORT}"}, [f"{LAN}/"], LAN_IP, PORT)


def enter(c):
    reply = c.post("/remote/enter", json={"key": KEY}, headers={"Origin": LAN})
    assert reply.status_code == 200
    return reply


def test_other_pcs_get_a_session_of_their_own_and_a_new_key_signs_them_out_at_once(tmp_path):
    lan = gate()
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan)
    with TestClient(app, base_url=LAN) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.get("/api/status").status_code == 401, "the local window's session is not another PC's"
        c.cookies.clear()
        enter(c)
        given = c.cookies.get(f"askdb_{PORT}")
        assert given and given != TOKEN and given == lan.session
        assert c.get("/api/status").status_code == 200
        assert c.get("/").status_code == 200
        lan.renew("n" * 32)  # what POST /api/access/key does on this PC
        assert c.get("/api/status").status_code == 401, "signed out at once, not at the next restart"
    here = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan)
    with TestClient(here, base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.get("/api/status").status_code == 200, "this PC stays signed in"
        c.cookies.set(f"askdb_{PORT}", lan.session)
        assert c.get("/api/status").status_code == 401, "another PC's session is not this PC's"


def test_the_new_key_route_renews_the_session(tmp_path):
    lan = gate()
    old = lan.session
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.post("/api/access/key", json={}, headers={"Origin": f"http://127.0.0.1:{PORT}"}).status_code == 200
    assert lan.key != KEY and lan.session != old


def test_a_signed_in_pc_cannot_make_the_changes_only_this_pc_may_make(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:
        enter(c)
        for path in ("/api/settings/app/bin", "/api/settings/app/env", "/api/settings/app/consent",
                     "/api/settings/direct/consent", "/api/settings-backups/restore", "/api/data/legacy/import",
                     "/api/data/account/open", "/api/backups/restore", "/api/share/start"):
            reply = c.post(path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", path
        for path in ("/api/settings/direct/secret", "/api/settings/proxy", "/api/share"):
            reply = c.put(path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", path
        assert c.get("/api/settings").status_code == 200, "reading stays open to a signed-in PC"


def test_only_this_pc_agrees_that_an_app_runs(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=(lan := gate()))
    card = "/api/projects/shop/dash/b/x/cards/y/app/consent"
    note = "/api/projects/shop/wiki/apps/consent"
    with TestClient(app, base_url=LAN) as c:
        enter(c)
        for method, path in (("POST", card), ("DELETE", card), ("POST", note)):
            reply = c.request(method, path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
    local = f"http://127.0.0.1:{PORT}"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=local) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, path in (("POST", card), ("DELETE", card), ("POST", note)):
            reply = c.request(method, path, json={}, headers={"Origin": local})
            assert reply.json().get("code") != "from_here_only", (method, path)  # it reaches the route


def test_with_every_adapter_open_a_request_arriving_on_another_address_is_refused(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    # The client writes an allowed Host, but the connection reached a public address of this PC.
    with TestClient(app, base_url=f"http://203.0.113.5:{PORT}") as c:
        reply = c.post("/remote/enter", json={"key": KEY}, headers={"Host": f"{LAN_IP}:{PORT}", "Origin": LAN})
        assert reply.status_code == 403 and reply.json()["code"] == "not_local"


def test_wrong_key_bookkeeping_stays_small(tmp_path):
    lan = gate()
    assert not lan.throttled("10.0.0.9") and lan.fails == {}, "no entry for an address that never failed"
    for i in range(1005):
        lan.check(f"10.0.{i // 250}.{i % 250}", "bad")
    assert len(lan.fails) == 1000 and "10.0.0.0" not in lan.fails and "10.0.4.4" in lan.fails


def test_a_restore_keeps_no_plain_copy_of_the_api_keys(tmp_path):
    vault.put("direct", "bearer", "https://h.example", CANARY)
    made = prefsbackup.create(tmp_path / "out", include_vault=True, passphrase="correct horse")
    vault.put("direct", "bearer", "https://h.example", CANARY + "-newer")
    shown = prefsbackup.restore(made, passphrase="correct horse")
    safety = json.loads(open(shown["safety"], encoding="utf-8").read())
    assert "vault.json" not in safety["files"] and CANARY not in json.dumps(safety)
    assert vault.get("direct", "https://h.example") == CANARY


def test_a_failed_restore_puts_back_the_very_bytes(monkeypatch, tmp_path):
    from askdb import backends

    backends.save_settings(backends.defaults())
    account.save_ui({"askdb.theme": "dark"})
    account.write_private(account.folder() / "share.json", json.dumps({"enabled": False}).encode())
    data, _ = prefsbackup.build()
    archive = tmp_path / "askdb-settings-20261216-120000.zip"
    archive.write_bytes(data)
    folder = account.folder()
    files = prefsbackup.read(archive)[1]
    assert len(files) >= 2
    for name in files:  # what is here now is not JSON: the rollback must not drop it
        (folder / name).write_bytes(b"\x00 not json " + name.encode())
    before = {name: (folder / name).read_bytes() for name in files}
    real, calls = prefsbackup.osdep.replace, []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) == len(files):
            raise OSError(28, "No space left")
        return real(src, dst)
    monkeypatch.setattr(prefsbackup.osdep, "replace", flaky)
    monkeypatch.setattr(prefsbackup, "_validate", lambda writes: None)
    monkeypatch.setattr(prefsbackup, "preview", lambda *a, **k: {})
    try:
        prefsbackup.restore(archive)
        raise AssertionError("the restore should have failed")
    except prefsbackup.ArchiveError:
        pass
    for name, raw in before.items():
        assert (folder / name).read_bytes() == raw, name


def test_a_crafted_vault_part_is_a_plain_error():
    box = {"kdf": "scrypt", "aead": "AES-256-GCM", "n": 2 ** 20, "r": 16, "p": 4,
           "salt": "AAAA", "nonce": "AAAAAAAAAAAAAAAA", "data": "AAAA"}
    with pytest.raises(prefsbackup.ArchiveError):
        prefsbackup.decrypt_vault(json.dumps(box).encode(), "correct horse")


def test_auto_switch_waits_for_room_on_the_new_connection():
    async def main():
        q = runq.RunQueue(lambda: 5, limit=lambda c: 1)
        first_b = q.ticket("b")
        await q.wait(first_b)
        moving = q.ticket("a")
        await q.wait(moving)
        switched = asyncio.ensure_future(q.switch(moving, "b"))
        await asyncio.sleep(0.01)
        assert not switched.done() and q.running.get("b") == 1, "never over b's limit"
        assert q.running.get("a") is None, "a's place is given back while it waits"
        q.give_back(first_b)
        await asyncio.wait_for(switched, 1)
        assert moving.granted and q.running.get("b") == 1
        q.give_back(moving)
        assert q.held() == 0
    asyncio.run(main())


def test_a_cancelled_switch_leaves_nothing_behind():
    async def main():
        q = runq.RunQueue(lambda: 5, limit=lambda c: 1)
        holder = q.ticket("b")
        await q.wait(holder)
        moving = q.ticket("a")
        await q.wait(moving)
        switched = asyncio.ensure_future(q.switch(moving, "b"))
        await asyncio.sleep(0.01)
        switched.cancel()
        await asyncio.gather(switched, return_exceptions=True)
        q.give_back(moving)  # what `take` does on the way out: a no-op now
        assert q.waiting == [] and q.running == {"b": 1}
    asyncio.run(main())


def test_the_data_map_masks_userinfo_and_assigned_secrets():
    text = ("dsn postgres://alice:hunter2pw@db.local:5432/x\nPGPASSWORD=abc123secret\n"
            "aws_secret_access_key = wJalrXUtnFEMI\nagents.tables token_count INTEGER, password_hash VARCHAR")
    out = schema_digest.masked(text)
    for secret in ("hunter2pw", "abc123secret", "wJalrXUtnFEMI"):
        assert secret not in out
    assert "agents.tables token_count INTEGER" in out and "password_hash VARCHAR" in out and "db.local" in out


def test_another_pc_cannot_move_browse_or_pick_this_pcs_folders(tmp_path):
    """0.8.6: the data folder, its move and backups, the folder browser and the system pickers are this PC's."""
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:
        enter(c)
        for method, path in (("put", "/api/data"), ("post", "/api/data/browse"), ("post", "/api/data/check"),
                             ("post", "/api/data/move"), ("put", "/api/data/backup"), ("post", "/api/pick"),
                             ("post", "/api/pick/list"), ("post", "/api/pick/reveal")):
            reply = getattr(c, method)(path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", path
        assert c.get("/api/data").status_code == 200, "reading where the data is stays open"
