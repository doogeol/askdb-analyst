"""The member side of the hub (design agent §13): a publisher, a subscriber and a hub in one process. The hub is
`hub_server` over TestClient; "hostile hub" tests change what it has stored, which it serves signed as usual."""
import asyncio
import contextlib
import functools
import secrets
import time

import pytest

from askdb import (peer, peer_box, peer_hubs, peer_join, peer_mailbox, peer_outbox, peer_packages, peer_port,
                   peer_shares, peer_tls, peer_transport, peer_wire)
from hubfix import Client, Member, make_hub
from peerfix import Two, add_note
from test_web import PORT, post
from test_web_peer import app, ws  # noqa: F401  (fixture)


def run(coroutine):
    return asyncio.run(coroutine)


class HubLine:
    """Envelopes into the hub's app; `down` is a hub that cannot be reached."""

    def __init__(self, store):
        self.hub = Client(store)
        self.down = False
        self.paths: list = []

    async def send(self, record, envelope):
        if self.down:
            raise peer_transport.Failed(peer_transport.CONNECT)
        if record["cert_sha256"] != self.hub.cert:
            raise peer_transport.Failed(peer_transport.CERT)
        self.paths.append(f"{envelope.method} {envelope.path}")
        url = envelope.path + (f"?{envelope.query}" if envelope.query else "")
        reply = self.hub.http.request(envelope.method, url, content=envelope.body or None, headers=envelope.headers)
        return peer_transport.Envelope(envelope.method, envelope.path, envelope.query, dict(reply.headers),
                                       reply.content, reply.status_code)


class World:
    def __init__(self, tmp_path, monkeypatch, enrol=True):
        self.two = Two(tmp_path, monkeypatch)
        self.store = make_hub(tmp_path / "hub", per_minute=100_000)
        self.line = HubLine(self.store)
        self.sub_hubs = peer_hubs.HubClient(self.line)
        self.pub_hubs = peer_hubs.HubClient(self.line)
        self.mine = peer_port.PeerPort(lambda: [self.two.project], lambda: ("pc-b", ["10.0.0.8"], 8998))
        self.sub_post = peer_mailbox.Post(self.sub_hubs, lambda: self.mine, self.sub_boxes, sleep=self._publisher_turn)
        self.pub_post = peer_mailbox.Post(self.pub_hubs, lambda: self.two.pub.port, lambda: [])
        self.publisher_on = True  # whether it polls its box while the subscriber waits
        self.two.client.router.more = lambda record: [peer_mailbox.Mailbox(self.sub_post, h)
                                                       for h in peer_hubs.active()]
        self.two.engine.fallback = functools.partial(peer_packages.pull, self.two.engine, self.sub_post)
        if enrol:
            run(self.enrol(self.sub_hubs))
            with self.two.theirs():
                run(self.enrol(self.pub_hubs))

    async def enrol(self, client, approve=True):
        _, code = self.store.create_invite(1, 8791, "hub-pc", ["10.0.0.2"])
        record = await client.enrol(code, {"host": "pc", "ips": ["10.0.0.3"], "port": 8790})
        if approve:
            self.store.act(client.identity()["id"], "approve")
            record = await client.refresh(record)
        return record

    def sub_boxes(self):
        return [self.two.engine.account_outbox(), self.two.engine.outbox(self.two.project)]

    def pub_hub(self):
        with self.two.theirs():
            return peer_hubs.active()[0]

    async def _publisher_turn(self, seconds):
        if self.publisher_on:
            with self.two.theirs():
                await self.pub_post.poll(peer_hubs.active()[0])

    def publish(self, force=True) -> int:
        with self.two.theirs():
            return run(peer_packages.publish(self.pub_post, peer_hubs.active()[0], self.two.pub.project,
                                             peer_shares.Cache(), True, force))

    def off(self):
        self.two.line.fault = "refuse"
        self.publisher_on = False

    def on(self):
        self.two.line.fault = None
        self.publisher_on = True

    def subscribe(self, level=2):
        sid, made = run(self.two.subscribe(level))
        return sid, made

    def pull(self, sid):
        return run(self.two.pull(sid))

    def change(self, text):
        add_note(self.two.pub.project, "제품/모델 B.md", f"---\ntitle: 모델 B\n---\n# 모델 B\n\n{text}\n")

    def held(self) -> list:
        return self.store.list_packages(self.two.ident["id"])["packages"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# --- enrolment and directory ----------------------------------------------------------------------

def test_enrolment_waits_for_the_administrator(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, enrol=False)
    record = run(w.enrol(w.sub_hubs, approve=False))
    assert record["state"] == "pending" and len(record["digits"]) == 6
    assert record["digits"] == w.store.member(w.two.ident["id"])["digits"]
    assert not peer_hubs.active()
    assert run(w.sub_hubs.refresh(record))["state"] == "pending"
    w.store.act(w.two.ident["id"], "approve")
    assert run(w.sub_hubs.refresh(record))["state"] == "active"
    assert peer_hubs.view(peer_hubs.active()[0])["state"] == "active"
    run(w.sub_hubs.leave(record["id"]))
    assert not peer_hubs.records() and w.store.member(w.two.ident["id"]) is None


def test_a_bad_or_used_hub_code_is_refused(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, enrol=False)
    with pytest.raises(peer_hubs.HubFailed) as told:
        run(w.sub_hubs.enrol("PH1-AAAAA", None))
    assert told.value.code == "code"
    _, code = w.store.create_invite(1, 8791, "hub-pc", ["10.0.0.2"])
    run(w.sub_hubs.enrol(code, None))
    with w.two.theirs(), pytest.raises(peer_hubs.HubFailed) as told:
        run(w.pub_hubs.enrol(code, None))
    assert told.value.code == "used"


def test_a_directory_entry_with_a_swapped_box_key_is_refused(world):
    with world.two.theirs():
        theirs = world.two.pub.ident["id"]
    hub = peer_hubs.active()[0]
    assert [m["id"] for m in run(world.sub_hubs.directory(hub))] == [theirs]
    other = peer_tls.box_public(peer_tls.new_identity())
    with world.store._write() as db:
        db.execute("UPDATE members SET box_key=? WHERE id=?", (other, theirs))
    assert run(world.sub_hubs.directory(hub)) == []
    assert run(world.sub_hubs.member(hub, theirs)) is None


# --- packages ------------------------------------------------------------------------------------

def test_the_publisher_off_the_hub_serves_the_last_package_like_a_direct_pull(world):
    sid, made = world.subscribe()
    world.change("배터리는 4000mAh")
    assert world.publish() == 1
    direct_ids = peer_sync_ids(world.two, sid)
    world.off()
    sub = world.pull(sid)
    assert sub["state"] == "ok" and sub["via_hub"] and sub["hub_seq"] > 0 and not sub["hub_gap"]
    assert "4000mAh" in world.two.note_text(sid)
    assert "중계 서버" in world.two.engine.word(sub, False)
    from_hub = {p: (world.two.project.root / "subscribed" / sid / p).read_bytes() for p in world.two.files(sid)}
    world.on()
    again = world.pull(sid)
    assert not again["via_hub"] and world.two.line.paths("/items/") == world.two.line.paths("/items/")[:2]
    assert {p: (world.two.project.root / "subscribed" / sid / p).read_bytes() for p in world.two.files(sid)} == from_hub
    assert direct_ids <= peer_sync_ids(world.two, sid)


def peer_sync_ids(two, sid):
    from askdb import peer_copy

    return set(peer_copy.manifest(two.project, sid))


def test_a_later_package_carries_only_what_changed(world):
    sid, _ = world.subscribe()
    world.change("첫 번째")
    assert world.publish() == 1
    world.off()
    world.pull(sid)
    first = peer.audit_lines(most=1)
    world.on()
    world.change("두 번째")
    assert world.publish() == 1
    world.off()
    sub = world.pull(sid)
    assert "두 번째" in world.two.note_text(sid) and not sub["hub_gap"] and first
    assert [p["full"] for p in world.held()] == [True, False]
    assert world.publish() == 0  # nothing changed: nothing uploaded


def test_a_change_settles_before_it_is_packed(world):
    sid, _ = world.subscribe()
    assert world.publish(force=False) == 1  # the first recipient is packed at once
    world.change("새 내용")
    assert world.publish(force=False) == 0
    later = time.time() + peer_packages.SETTLE + 1
    world.pub_post.now = lambda: later
    assert world.publish(force=False) == 1


def test_hub_down_direct_goes_on_and_both_down_waits(world):
    sid, _ = world.subscribe()
    world.line.down = True
    world.change("직접")
    assert world.pull(sid)["state"] == "ok" and "직접" in world.two.note_text(sid)
    world.two.line.fault = "refuse"
    assert world.pull(sid)["state"] == "waiting"


def test_a_hub_that_replays_or_alters_a_package_is_refused(world):
    sid, _ = world.subscribe()
    world.change("하나")
    world.publish()
    world.off()
    world.pull(sid)
    old = world.held()[-1]
    old_bytes = world.store.blob_path(old["sha"]).read_bytes()
    world.on()
    world.change("둘")
    world.publish()
    new = world.held()[-1]
    path = world.store.blob_path(new["sha"])
    world.off()
    good = path.read_bytes()
    path.write_bytes(old_bytes)  # the old package again, under the new number
    sub = world.pull(sid)
    assert sub["hub_error"] == peer_packages.BAD and sub["hub_seq"] == old["seq"]
    assert "둘" not in world.two.note_text(sid)
    path.write_bytes(good[:-10] + bytes(10))  # altered
    assert world.pull(sid)["hub_seq"] == old["seq"] and "둘" not in world.two.note_text(sid)
    path.write_bytes(good)
    sub = world.pull(sid)
    assert sub["hub_seq"] == new["seq"] and not sub["hub_error"] and "둘" in world.two.note_text(sid)


def test_a_withheld_package_is_told_as_a_gap(world):
    sid, _ = world.subscribe()
    world.change("하나")
    world.publish()
    world.off()
    world.pull(sid)
    world.on()
    world.change("둘")
    world.publish()
    world.change("셋")
    world.publish()
    middle = world.held()[-2]
    with world.store._write() as db:
        db.execute("DELETE FROM packages WHERE id=?", (middle["id"],))
    world.off()
    sub = world.pull(sid)
    assert sub["hub_gap"] and "빠져" not in world.two.engine.word(sub, False)
    assert "일부 꾸러미가 없어" in world.two.engine.word(sub, False)


def test_an_older_package_never_overwrites_a_newer_direct_pull(world):
    sid, _ = world.subscribe()
    world.change("예전")
    world.publish()
    sub = world.pull(sid)  # direct
    world.two.engine.update(world.two.project, sid, pub_at=sub["pub_at"] + 100)
    world.off()
    after = world.pull(sid)
    assert after["state"] == "waiting" and not after.get("via_hub") and after["hub_seq"] > 0


def test_revocation_leaves_the_peer_out_and_its_key_no_longer_opens(world):
    sid, made = world.subscribe()
    third = Member("셋째")
    third.enrol(world.store)
    with world.two.theirs():
        peer.save_peer({"id": third.id, "name": "셋째", "state": "active",
                        "public_key": peer_wire.b64(peer_tls.public_key(third.identity)),
                        "box_key": peer_wire.b64(peer_tls.box_public(third.identity)),
                        "cert_sha256": peer_tls.cert_sha256(third.identity)})
        peer_shares.set_grant(world.two.pub.project, third.id, made["id"], 2, None)
    assert world.publish() == 1
    both = world.store.list_packages(third.id)["packages"]
    assert both and world.held()

    def opens(seq_blob):
        with world.two.theirs():
            key = peer_tls.public_key(world.two.pub.ident)
        return peer_box.open_package(seq_blob, key, third.id, peer_tls.box_key(third.identity))

    assert opens(world.store.blob_path(both[0]["sha"]).read_bytes())
    with world.two.theirs():
        peer_shares.set_grant(world.two.pub.project, third.id, made["id"], 0, None)
    assert world.publish(force=False) == 1  # at once, and full
    assert world.store.list_packages(third.id)["packages"] == []
    left = world.held()
    assert len(left) == 1 and left[0]["full"]
    with pytest.raises(peer_box.BoxError, match="이 PC에게 온 것이 아닙니다"):
        opens(world.store.blob_path(left[0]["sha"]).read_bytes())
    world.grant_none = None
    world.two.grant(made, 0)
    assert world.publish() == 0 and world.held() == []


def test_sharing_turned_off_removes_the_packages(world):
    world.subscribe()
    world.publish()
    assert world.held()
    with world.two.theirs():
        run(peer_packages.publish(world.pub_post, peer_hubs.active()[0], world.two.pub.project,
                                  peer_shares.Cache(), False))
    assert world.held() == []


def test_level_one_is_never_packed(world):
    world.subscribe(level=1)
    assert world.publish() == 0 and world.held() == []


# --- boxed envelopes -------------------------------------------------------------------------------

def record_of_publisher(world):
    with world.two.theirs():
        theirs = world.two.pub.ident["id"]
    return peer.get_peer(theirs)


def test_a_boxed_request_is_answered_through_the_hub(world):
    world.subscribe()
    record = record_of_publisher(world)
    world.two.line.fault = "refuse"
    answer = run(world.two.client.call(record, "POST", "/p1/addresses",
                                       body={"host": "pc-b", "ips": ["10.0.0.8"], "port": 8998,
                                             "key": secrets.token_hex(16)}))
    assert answer.status == 200 and answer.json() == {"ok": True}
    with world.two.theirs():
        saved = peer.get_peer(world.two.ident["id"])
    assert saved["port"] == 8998 and saved["addresses"] == ["10.0.0.8"]
    assert world.store.usage()["boxed"] == 0  # both boxes emptied


def test_a_reading_request_never_goes_into_a_box(world):
    world.subscribe()
    world.two.line.fault = "refuse"
    with pytest.raises(peer_transport.Failed):
        run(world.two.client.call(record_of_publisher(world), "GET", "/p1/shares"))
    assert not any(p.startswith("POST /h1/box") for p in world.line.paths)


def test_a_send_to_a_publisher_that_is_off_is_settled_by_the_late_answer(world):
    sid, made = world.subscribe()
    record = record_of_publisher(world)
    world.off()
    box = world.two.engine.account_outbox()
    box.add("bye", peer_outbox.target(record), "/p1/bye", {"share": made["id"]})
    run(box.flush(world.two.client, True))
    assert len(box.entries()) == 1
    with world.two.theirs():
        assert run(world.pub_post.poll(peer_hubs.active()[0])) == 1
        assert peer_shares.load(world.two.pub.project)["grants"][0]["level"] == 0
    assert run(world.sub_post.poll(peer_hubs.active()[0])) == 1
    assert box.entries() == []


@pytest.mark.parametrize("status, body", [(401, b'{"code": "unauthorized"}'), (429, b'{"code": "rate"}'),
                                          (500, b'{"code": "internal"}'), (409, b"{}"), (409, b"<html>")])
def test_a_late_answer_that_is_not_definitive_leaves_the_send_waiting(world, status, body):
    box = world.two.engine.account_outbox()
    entry = box.add("bye", {"id": "0123456789abcdef"}, "/p1/bye", {"share": "h0123456789"})
    sent = {"peer": "0123456789abcdef", "key": entry["body"]["key"]}
    world.sub_post.delivered(sent, status, body)
    assert [e["id"] for e in box.entries()] == [entry["id"]]
    world.sub_post.delivered(sent, 404, b'{"code": "not_found"}')  # a bye they no longer know is delivered
    assert box.entries() == []


def test_the_same_envelope_twice_is_refused(world):
    world.subscribe()
    record = record_of_publisher(world)
    world.publisher_on = False
    put = []
    real = world.sub_hubs.call

    async def keep(hub, method, path, *args, **more):
        if method == "POST" and path.startswith("/h1/box/"):
            put.append((path, more["raw"]))
        return await real(hub, method, path, *args, **more)

    world.sub_hubs.call = keep
    world.two.line.fault = "refuse"
    with pytest.raises(peer_transport.Failed):
        run(world.two.client.call(record, "POST", "/p1/addresses", body={"host": "pc-b", "ips": [], "port": 8998}))
    with world.two.theirs():
        run(world.pub_post.poll(peer_hubs.active()[0]))
        peer.update_peer(world.two.ident["id"], port=1)
    run(real(peer_hubs.active()[0], "POST", put[0][0], raw=put[0][1]))
    with world.two.theirs():
        run(world.pub_post.poll(peer_hubs.active()[0]))
        assert peer.get_peer(world.two.ident["id"])["port"] == 1  # the repeat changed nothing
        assert any(line.get("code") == "replay" for line in peer.audit_lines())


# --- pairing through the directory ------------------------------------------------------------------

def test_pick_a_member_by_name_approve_and_subscribe_through_the_hub(world):
    two = world.two
    with two.theirs():
        conf = peer.settings()
        peer.save_settings({"on": True, "consent": peer.consent_record(), "name": conf["name"]})
        made = two.pub.make_share()
        theirs = two.pub.ident["id"]
    hub = peer_hubs.active()[0]
    view = run(world.sub_post.ask_pair(hub, theirs, None))
    assert view["state"] == "waiting" and len(view["digits"]) == 6
    with two.theirs():
        run(world.pub_post.poll(peer_hubs.active()[0]))
        waiting = peer.pending()
        assert [w["digits"] for w in waiting] == [view["digits"]] and waiting[0]["peer"] == two.ident["id"]
        two.pub.approve(type("O", (), {"id": two.ident["id"]}))
        peer_shares.set_grant(two.pub.project, two.ident["id"], made["id"], 2, None)
        run(world.pub_post.tell(peer_hubs.active()[0]))
        run(world.pub_post.tell(peer_hubs.active()[0]))  # told once
    assert run(world.sub_post.poll(hub)) == 1
    join = peer_join.find(view["join"])
    assert join["state"] == "approved" and join["shares"][0]["id"] == made["id"]
    assert peer.get_peer(theirs)["state"] == "active"
    world.publish()
    world.off()

    async def take():
        sub = await two.engine.create("mine", two.project,
                                      {"join": view["join"], "share": made["id"], "when": {"every": "off"}})
        await two.settle()
        return sub

    sub = run(take())
    assert two.sub(sub["id"])["state"] == "ok" and "3000mAh" in two.note_text(sub["id"])


# --- routes -----------------------------------------------------------------------------------------

def test_the_hub_routes(ws):  # noqa: F811
    with app(ws) as c:
        assert c.get("/api/peer/hubs").json() == {"hubs": []}
        refused = post(c, "/api/peer/hubs", {"code": "PH1-AAAAA"})
        assert refused.status_code == 400 and refused.json()["code"] == "code"
        assert post(c, "/api/peer/hubs", {}).status_code == 400
        assert c.get("/api/peer/hubs/0123456789abcdef/members").status_code == 404
        assert post(c, "/api/peer/hubs/0123456789abcdef", method="DELETE").status_code == 404


def test_one_round_of_the_member_clock_packs_and_clears_an_error(world):
    from askdb import web_peerhub

    world.subscribe()
    with world.two.theirs():
        peer.save_settings({"on": True, "consent": peer.consent_record()})
        node = type("N", (), {"port_object": lambda self: world.two.pub.port,
                              "listener": type("L", (), {"running": False})()})()
        engine = type("E", (), {"client": peer_transport.Client(peer_transport.Router([])),
                                "projects": lambda self: [("shop", world.two.pub.project)]})()
        member = web_peerhub.Member(None, node, engine, world.pub_hubs)
        peer_hubs.update(peer_hubs.active()[0]["id"], error="예전 오류")
        run(member.pass_once(publish=True))
        assert not peer_hubs.records()[0]["error"]
    assert world.held()
