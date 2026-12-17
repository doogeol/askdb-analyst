"""The 에이전트 menu end to end (design agent §6-§8, §11, §13): a publisher, a subscriber and a hub in one process,
on the merged code."""
import asyncio
import time

import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from askdb import (peer, peer_box, peer_copy, peer_edit, peer_inbox, peer_send, peer_shares, peer_tls, peer_wire,
                   sched, sched_model, sched_run, web, wiki, wiki_history)
from hubfix import Member
from peerfix import Two, add_note
from schedfix import CHOICE, Ctx
from test_security_085 import LAN, PORT, TOKEN, enter, gate
from test_peer_mailbox import World

REL = "제품/모델 A.md"


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def note_of(two, sid):
    return next((i, r) for i, r in peer_copy.manifest(two.project, sid).items() if r["kind"] == "note")


def body_of(two, sid):
    return wiki.split_front(peer_copy.read_item(two.project, sid, note_of(two, sid)[0])[1])[2]


def page(two):
    return (two.pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")


def propose(two, sid, text, message=""):
    return run(peer_send.propose(two.engine, two.project, sid, {"item": note_of(two, sid)[0], "text": text,
                                                                 "message": message}))


def write(two, sid, text):
    iid, record = note_of(two, sid)
    return run(peer_send.write_item(two.engine, two.project, sid, iid, {"text": text, "base_sha": record["sha"]}))


def assert_copy_is_masked_items(two, sid, share_id):
    with two.theirs():
        project, _, grant = two.pub.port._granted(two.ident["id"], share_id)
        served = {i.id: two.pub.port.item(two.ident["id"], share_id, i.id, "")[0]
                  for i in two.pub.port._items(project, share_id, grant) if i.kind == "note"}
    held = {iid: peer_copy.item_file(two.project, sid, iid, r).read_bytes()
            for iid, r in peer_copy.manifest(two.project, sid).items() if r["kind"] == "note"}
    assert held == served and served
    return b"".join(held.values()).decode()


# --- (a) invite, join, approve, pull -------------------------------------------------------------------

def test_two_shares_at_two_levels_are_pulled_masked(two):
    with two.theirs():
        add_note(two.pub.project, "보고/월간.md", "---\ntitle: 월간\n---\n# 월간\n\npassword=topsecret123 매출\n")
    first, made = run(two.subscribe(4))
    with two.theirs():
        other = two.pub.make_share(items=(("wiki_folder", "보고"),))
        two.grant(other, 2)
        theirs = two.pub.ident["id"]

    async def take():
        sub = await two.engine.create("mine", two.project, {"peer": theirs, "share": other["id"],
                                                            "when": {"every": "off"}})
        await two.settle()
        return sub["id"]

    second = run(take())
    assert two.sub(first)["level_seen"] == 4 and two.sub(second)["level_seen"] == 2
    text = assert_copy_is_masked_items(two, first, made["id"])
    assert "hunter2secret" not in text and "[REDACTED]" in text
    text = assert_copy_is_masked_items(two, second, other["id"])
    assert "topsecret123" not in text and "[REDACTED]" in text


# --- (b) a proposal, applied with an edit --------------------------------------------------------------

def test_a_direct_proposal_is_applied_with_an_edit_and_the_sender_sees_it(two):
    sid, _ = run(two.subscribe(3))
    made = propose(two, sid, body_of(two, sid).replace("3000mAh", "5000mAh"), "용량 정정")
    assert made["sent"] is True
    with two.theirs():
        [row] = peer_inbox.listing(two.pub.project, time.time())
        shown = peer_inbox.show(two.pub.project, row["id"], time.time())
        assert shown["name"] == "옆자리 PC" and shown["message"] == "용량 정정" and shown["at"]
        peer_inbox.apply(two.pub.project, row["id"], time.time(), shown["proposed"].replace("5000mAh", "5500mAh"))
    assert "5500mAh" in page(two) and "password=hunter2secret" in page(two)
    run(peer_send.poll(two.engine, two.project, sid))
    [sent] = peer_send.views(two.engine, two.project, sid)
    assert sent["state"] == "applied" and sent["state_word"] == "반영됨"


# --- (c) a level-4 write, history, undo ----------------------------------------------------------------

def test_a_level_four_write_keeps_history_and_the_publisher_undoes_it(two):
    sid, _ = run(two.subscribe(4))
    before = page(two)
    assert write(two, sid, body_of(two, sid).replace("3000mAh", "5000mAh"))["state"] == "saved"
    assert "5000mAh" in page(two)
    assert wiki_history.listing(two.pub.project, REL)[0]["why"] == "peer"
    with two.theirs():
        [edit] = peer_edit.edits(two.pub.project)
        assert edit["can_undo"]
        peer_edit.undo(two.pub.project, REL, edit["sha"])
    assert page(two) == before


# --- (d) the publisher's listener is down: the hub box -------------------------------------------------

def boxed(world):
    return sum(1 for p in world.line.paths if p.startswith("POST /h1/box/"))


def poll_publisher(world):
    with world.two.theirs():
        return run(world.pub_post.poll(world.pub_hub()))


def poll_mine(world):
    from askdb import peer_hubs

    return run(world.sub_post.poll(peer_hubs.active()[0]))


def test_a_proposal_through_the_hub_settles_from_the_late_answer(world):
    two = world.two
    sid, _ = world.subscribe(level=3)
    world.off()
    made = propose(two, sid, body_of(two, sid).replace("3000mAh", "5000mAh"))
    assert made["sent"] is False
    box = two.engine.outbox(two.project)
    assert len(box.entries()) == 1
    assert poll_publisher(world) >= 1
    with two.theirs():
        [row] = peer_inbox.listing(two.pub.project, time.time())
        peer_inbox.show(two.pub.project, row["id"], time.time())
        peer_inbox.apply(two.pub.project, row["id"], time.time())
    assert "5000mAh" in page(two)
    poll_mine(world)
    assert box.entries() == []
    [record] = peer_send.records(two.project)
    assert record["id"] == row["id"] and record["state"] == "waiting"
    puts = boxed(world)
    run(box.flush(two.client, True))
    assert boxed(world) == puts, "nothing is sent again"
    world.publisher_on = True  # it answers the state question through its box; the listener stays down
    run(peer_send.poll(two.engine, two.project, sid))
    assert peer_send.views(two.engine, two.project, sid)[0]["state"] == "applied"


def test_a_late_conflict_and_a_late_refusal_end_the_send_like_direct_ones(world):
    two = world.two
    sid, _ = world.subscribe(level=4)
    text = body_of(two, sid)
    world.off()
    assert write(two, sid, text.replace("3000mAh", "5000mAh"))["state"] == "queued"
    with two.theirs():
        path = two.pub.project.wiki / "제품" / "모델 A.md"
        path.write_text(page(two).replace("3000mAh", "3300mAh"), encoding="utf-8")
    poll_publisher(world)
    poll_mine(world)
    [view] = peer_send.views(two.engine, two.project, sid)
    assert view["state"] == "failed" and view["reason"] == peer_send.CONFLICT and "5000mAh" not in page(two)
    assert two.engine.outbox(two.project).entries()[0]["state"] == "failed"
    peer_send.discard(two.engine, two.project, sid, view["oid"])

    world.on()
    world.pull(sid)  # the copy takes their text, so only the secrets rule is in the way now
    world.off()
    text = body_of(two, sid)
    assert write(two, sid, text.replace("[REDACTED]", "guessme"))["state"] == "queued"  # still refused over there
    poll_publisher(world)
    poll_mine(world)
    [view] = peer_send.views(two.engine, two.project, sid)
    assert view["state"] == "failed" and view["reason"] == peer_send.REFUSED["secrets"]


def test_a_late_answer_while_the_retry_waits_does_not_bring_the_send_back(world):
    two = world.two
    sid, _ = world.subscribe(level=3)
    world.off()
    propose(two, sid, body_of(two, sid) + "\n더\n")
    box = two.engine.outbox(two.project)
    poll_publisher(world)  # the answer lies in my box; the retry's own wait picks it up
    run(box.flush(two.client, True))
    assert box.entries() == []
    with two.theirs():
        assert len(peer_inbox.listing(two.pub.project, time.time())) == 1


# --- (e) a digest job over the subscription ------------------------------------------------------------

class Mine(Ctx):
    def project_names(self):
        return ["mine"]


def test_a_digest_over_the_subscription_writes_one_marked_note(two, monkeypatch):
    sid, _ = run(two.subscribe(2, to_ai=True, consent=peer_copy.AI_TEXT))

    async def model(ctx, job, purpose, prompt, *, project, choice):
        return "요약입니다."

    monkeypatch.setattr(sched_model, "run_model", model)
    monkeypatch.setattr(sched_model, "resolve", lambda project, job: CHOICE)
    monkeypatch.setattr(sched_run, "WAIT_POLL", 0.01)
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)
    job = sched.add(two.project, {"name": "요약", "kind": "digest", "instruction": "바뀐 것을 요약해 줘.",
                                  "inputs": {"subs": [sid]}, "target": {"wiki_folder": "요약"}, "mode": "auto"})
    engine = sched_run.Engine(Mine(two.project))

    async def go():
        rid = engine.start("mine", job["id"], "manual")
        await engine.entries["mine", job["id"]].task
        return rid

    record = sched.run_of(two.project, job["id"], run(go()))
    assert record["result"] == "ok", record
    [made] = list((two.project.wiki / "요약").glob("*.md"))
    with two.theirs():
        theirs = two.pub.ident["id"]
    assert wiki.split_front(made.read_text(encoding="utf-8"))[0]["from_peer"] == [theirs]


# --- (f) the publisher revokes -------------------------------------------------------------------------

def test_revocation_ends_the_subscription_and_the_hub_package_stops_opening(world):
    two = world.two
    sid, made = world.subscribe()
    third = Member("셋째")
    third.enrol(world.store)
    with two.theirs():
        peer.save_peer({"id": third.id, "name": "셋째", "state": "active",
                        "public_key": peer_wire.b64(peer_tls.public_key(third.identity)),
                        "box_key": peer_wire.b64(peer_tls.box_public(third.identity)),
                        "cert_sha256": peer_tls.cert_sha256(third.identity)})
        peer_shares.set_grant(two.pub.project, third.id, made["id"], 2, None)
    world.publish()
    assert world.held()
    two.grant(made, 0)
    sub = world.pull(sid)
    assert sub["state"] == "ended" and two.engine.word(sub, False) == "공유가 끝났습니다"
    world.publish(force=False)
    assert world.store.list_packages(two.ident["id"])["packages"] == []
    [left] = world.store.list_packages(third.id)["packages"]
    with two.theirs():
        key = peer_tls.public_key(two.pub.ident)
    with pytest.raises(peer_box.BoxError):
        peer_box.open_package(world.store.blob_path(left["sha"]).read_bytes(), key, two.ident["id"],
                              peer_tls.box_key(two.ident))


# --- (g) another PC on the LAN with the app's access key ------------------------------------------------

def test_a_remote_session_reaches_no_peer_or_hub_route(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    local = [(method, r.path) for r in app.routes if isinstance(r, Route)
             and web.PEER_PATHS.fullmatch(r.path.replace("{id}", "x"))
             for method in r.methods - {"HEAD"}]
    areas = {p.split("/")[2] for _, p in local}
    assert areas >= {"peer", "hub", "projects"} and len(local) > 40
    with TestClient(app, base_url=LAN) as c:
        enter(c)
        for method, path in local:
            url = path.replace("{id}", "x")
            for name in ("sid", "pid", "rid", "qid", "iid", "oid", "action"):
                url = url.replace("{%s}" % name, "x")
            reply = c.request(method, url, headers={"Origin": LAN}, **({} if method == "GET" else {"json": {}}))
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
