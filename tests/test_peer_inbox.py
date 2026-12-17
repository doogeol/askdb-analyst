"""받은 제안 (design agent §7.2, §6.5, §6.8): the round trip of a proposal between two PCs, stale bases, caps,
idempotency, hostile bodies and the outbox. Two PCs in one process (peerfix.Two)."""
import asyncio
import time

import pytest

from askdb import peer, peer_copy, peer_edit, peer_inbox, peer_send, peer_shares, peer_transport, peer_wire, wiki
from peerfix import Two, refused_lines


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


def run(coroutine):
    return asyncio.run(coroutine)


def note(two, sid):
    """(iid, record) of the shared note in the copy."""
    return next((i, r) for i, r in peer_copy.manifest(two.project, sid).items() if r["kind"] == "note")


def body_of(two, sid):
    return wiki.split_front(peer_copy.read_item(two.project, sid, note(two, sid)[0])[1])[2]


def page(two):
    return (two.pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")


def inbox(two):
    with two.theirs():
        return peer_inbox.listing(two.pub.project, time.time())


async def send(two, sid, text, message="", iid=None, **more):
    data = {"text": text, "message": message, **({"item": iid} if iid else {}), **more}
    return await peer_send.propose(two.engine, two.project, sid, data)


def test_send_inbox_apply_with_an_edit_and_the_sender_sees_it(two):
    async def go():
        sid, _ = await two.subscribe(3)
        iid, _ = note(two, sid)
        sent = await send(two, sid, body_of(two, sid).replace("3000mAh", "4000mAh"), "용량 정정", iid)
        assert sent["sent"] is True
        [found] = inbox(two)
        assert found["state"] == "waiting" and not found["stale"] and found["message"] == "용량 정정"
        assert found["page"] == "제품/모델 A.md" and found["name"] == "옆자리 PC" and found["item"] == iid
        with two.theirs():
            shown = peer_inbox.show(two.pub.project, found["id"], time.time())
        assert "3000mAh" in shown["current"] and "4000mAh" in shown["proposed"]
        assert "hunter2secret" not in shown["current"] + shown["proposed"]
        assert "../assets/" in shown["proposed"] and "[[없는 문서|라벨]]" in shown["proposed"]
        with two.theirs():
            edited = shown["proposed"].replace("4000mAh", "4100mAh")
            assert peer_inbox.apply(two.pub.project, found["id"], time.time(), edited) == "제품/모델 A.md"
        text = page(two)
        assert "4100mAh" in text and "password=hunter2secret" in text and "[다른 문서](다른문서.md)" in text
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "waiting"
        await peer_send.poll(two.engine, two.project, sid)
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "applied" and got["state_word"] == "반영됨"
        with two.theirs():
            actions = [line["action"] for line in peer.audit_lines(most=1000)]
        assert "proposal.new" in actions and "proposal.apply" in actions

    run(go())


def test_decline_keeps_the_reason_for_the_sender(two):
    async def go():
        sid, _ = await two.subscribe(3)
        await send(two, sid, body_of(two, sid) + "\n추가 줄.\n", iid=note(two, sid)[0])
        [found] = inbox(two)
        with two.theirs():
            peer_inbox.decline(two.pub.project, found["id"], "근거가 없습니다", time.time())
            with pytest.raises(peer_edit.PeerError):
                peer_inbox.apply(two.pub.project, found["id"], time.time())
        await peer_send.poll(two.engine, two.project, sid)
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "declined" and got["reason"] == "근거가 없습니다"
        assert "추가 줄" not in page(two)

    run(go())


def test_a_stale_base_is_said_and_a_page_that_moved_since_shown_is_not_applied(two):
    async def go():
        sid, _ = await two.subscribe(3)
        text = body_of(two, sid) + "\n제안한 줄.\n"
        path = two.pub.project.wiki / "제품" / "모델 A.md"
        path.write_text(page(two).replace("3000mAh", "3300mAh"), encoding="utf-8")
        await send(two, sid, text, iid=note(two, sid)[0])
        [found] = inbox(two)
        assert found["stale"]
        with two.theirs():
            with pytest.raises(peer_edit.PeerError) as never:  # not shown yet
                peer_inbox.apply(two.pub.project, found["id"], time.time())
            assert never.value.code == "changed"
            peer_inbox.show(two.pub.project, found["id"], time.time())
        path.write_text(page(two).replace("3300mAh", "3400mAh"), encoding="utf-8")
        with two.theirs():
            with pytest.raises(peer_edit.PeerError) as moved:
                peer_inbox.apply(two.pub.project, found["id"], time.time())
            assert moved.value.code == "changed" and "제안한 줄" not in page(two)

    run(go())


def test_a_new_note_goes_only_inside_a_granted_folder(two):
    async def go():
        sid, _ = await two.subscribe(3)
        await send(two, sid, "# 새 모델\n\n내용.\n", title="새 모델", folder="제품/부속")
        [found] = inbox(two)
        with two.theirs():
            rel = peer_inbox.apply(two.pub.project, found["id"], time.time())
        assert rel == "제품/부속/새_모델.md" or rel.startswith("제품/부속/")
        made = (two.pub.project.wiki / rel).read_text(encoding="utf-8")
        assert made.count("# 새 모델") == 1 and "from_peer" not in made
        for folder in ("다른폴더", "제품/..", "제품/../..", "../제품", "/etc", "제품/a/b/c/d/e/f/g"):
            with pytest.raises(peer_copy.SubError):
                await send(two, sid, "x", title="나쁜 것", folder=folder)
        for title in ("", "   ", "a" * 201 + "\x00"):
            with pytest.raises(peer_copy.SubError):
                await send(two, sid, "x", title=title)
        assert len(inbox(two)) == 1
        for title in ("..", "../../x", "CON", "a/b\\c"):  # a title is words: the file name is askdb's own
            await send(two, sid, "x", title=title)
            with two.theirs():
                rel = peer_inbox.apply(two.pub.project, inbox(two)[0]["id"], time.time())
            assert rel.startswith("제품/") and rel.count("/") == 1 and ".." not in rel, title

    run(go())


def test_hostile_text_is_refused(two):
    async def go():
        sid, _ = await two.subscribe(3)
        iid = note(two, sid)[0]
        for text in ("---\ntitle: x\nsources: []\n---\n본문", "---\nbad: [\n---\n본문",
                     "본문\n<!-- askdb:auto x -->\n", "가" * 1_100_000):
            with pytest.raises(peer_copy.SubError):
                await send(two, sid, text, iid=iid)
        assert inbox(two) == []

    run(go())


def test_the_same_key_answers_the_first_result_and_the_caps_hold(two, monkeypatch):
    async def go():
        sid, made = await two.subscribe(3)
        iid, record = note(two, sid)
        key = "ab" * 16
        sub = two.sub(sid)
        other = dict(peer.get_peer(sub["peer"]))
        body = {"item": iid, "base_sha": record["sha"], "text": "본문", "message": "", "key": key}
        path = f"/p1/shares/{made['id']}/proposals"
        first = (await two.client.call(other, "POST", path, body=body)).json()
        again = (await two.client.call(other, "POST", path, body=body)).json()
        assert first == again and first["state"] == "waiting" and len(inbox(two)) == 1
        monkeypatch.setattr(peer_inbox, "WAITING_MOST", 2)
        await two.client.call(other, "POST", path, body={**body, "key": "cd" * 16})
        with pytest.raises(peer_transport.Failed) as full:
            await two.client.call(other, "POST", path, body={**body, "key": "ef" * 16})
        assert full.value.code == "full"
        monkeypatch.setattr(peer_inbox, "WAITING_MOST", 50)
        monkeypatch.setattr(peer_inbox, "BYTES_MOST", 100)
        with pytest.raises(peer_transport.Failed) as heavy:
            await two.client.call(other, "POST", path, body={**body, "key": "0f" * 16})
        assert heavy.value.code == "full"
        with pytest.raises(peer_transport.Failed) as unknown:
            await two.client.call(other, "GET", "/p1/proposals/p" + "0" * 12)
        assert unknown.value.code == "not_found"

    run(go())


def test_level_2_cannot_propose_and_it_is_logged(two):
    async def go():
        sid, made = await two.subscribe(2)
        other = dict(peer.get_peer(two.sub(sid)["peer"]))
        with pytest.raises(peer_copy.SubError) as local:
            await send(two, sid, "x", iid=note(two, sid)[0])
        assert local.value.code == "level"
        with pytest.raises(peer_transport.Failed) as far:
            await two.client.call(other, "POST", f"/p1/shares/{made['id']}/proposals",
                                  body={"title": "x", "text": "y", "message": "", "key": "a" * 32, "base_sha": ""})
        assert far.value.code == "not_found"
        with two.theirs():
            assert any(line["code"] == "not_found" for line in refused_lines())
        assert inbox(two) == []

    run(go())


def test_a_deleted_note_declines_its_waiting_proposal(two):
    async def go():
        sid, _ = await two.subscribe(3)
        await send(two, sid, "본문", iid=note(two, sid)[0])
        (two.pub.project.wiki / "제품" / "모델 A.md").unlink()
        [found] = inbox(two)
        assert found["state"] == "declined" and found["reason"] == peer_inbox.GONE_REASON
        await peer_send.poll(two.engine, two.project, sid)
        assert peer_send.views(two.engine, two.project, sid)[0]["reason"] == peer_inbox.GONE_REASON

    run(go())


def test_a_send_waits_while_the_publisher_is_off_and_goes_later(two):
    async def go():
        sid, _ = await two.subscribe(3)
        two.line.fault = "refuse"
        sent = await send(two, sid, "본문", iid=note(two, sid)[0])
        assert sent["sent"] is False
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "queued" and got["state_word"] == "상대 PC에 아직 보내지 못함" and got["oid"] == sent["outbox"]
        assert inbox(two) == []
        two.line.fault = None
        two.clock += 3600
        await two.engine.flush()
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "waiting" and got["id"] and len(inbox(two)) == 1

    run(go())


def test_after_30_days_it_is_shown_as_failed_and_can_be_retried_or_dropped(two):
    async def go():
        sid, _ = await two.subscribe(3)
        two.line.fault = "refuse"
        sent = await send(two, sid, "본문", iid=note(two, sid)[0])
        two.clock += 31 * 86400
        await two.engine.flush()
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "failed" and got["state_word"] == "보내지 못했습니다"
        assert peer_send.failed(two.engine, two.project)
        two.line.fault = None
        peer_send.retry(two.engine, two.project, sid, sent["outbox"])
        await two.engine.flush(True)
        assert peer_send.views(two.engine, two.project, sid)[0]["state"] == "waiting"
        two.line.fault = "refuse"
        sent = await send(two, sid, "또", iid=note(two, sid)[0])
        peer_send.discard(two.engine, two.project, sid, sent["outbox"])
        assert len(peer_send.views(two.engine, two.project, sid)) == 1 and not two.engine.outbox(two.project).entries()

    run(go())


def test_ending_the_subscription_drops_what_waits(two):
    async def go():
        sid, _ = await two.subscribe(3)
        two.line.fault = "refuse"
        await send(two, sid, "본문", iid=note(two, sid)[0])
        await two.engine.remove("mine", two.project, sid, False)
        await two.settle()
        assert not [e for e in two.engine.outbox(two.project).entries() if e["kind"] == "proposal"]
        assert peer_send.records(two.project) == []

    run(go())


def test_merged_keeps_what_the_peer_did_not_touch(two):
    with two.theirs():
        made = two.pub.make_share()
        current = peer_edit.shared_now(two.pub.project, made, "제품/모델 A.md")[1]
        found = wiki.find(two.pub.project, "제품/모델 A.md")
        same = peer_edit.merged(two.pub.project, made, found, current, current)
        assert wiki.same_body(found, same)
        hidden = two.pub.make_share(hide_sources=True)
        current = peer_edit.shared_now(two.pub.project, hidden, "제품/모델 A.md")[1]
        assert "manuals/a.txt" not in current
        assert wiki.same_body(found, peer_edit.merged(two.pub.project, hidden, found, current, current))
        with pytest.raises(peer_edit.Secrets):  # a mask of the peer's own would be filled with a secret
            peer_edit.merged(two.pub.project, made, found, current, current + "x [REDACTED] y\n")
