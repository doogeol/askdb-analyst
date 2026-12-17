"""Level 4 편집 (design agent §7.3, §6.8): the write, its history and undo, conflicts, drafts, the rate, the
offline queue, and the publisher's edit gate. Two PCs in one process (peerfix.Two)."""
import asyncio
import threading
import time

import pytest

from askdb import (peer, peer_copy, peer_edit, peer_inbox, peer_port, peer_send, peer_transport, peer_wire, wiki,
                   wiki_fs, wiki_history)
from peerfix import Two


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


def run(coroutine):
    return asyncio.run(coroutine)


REL = "제품/모델 A.md"


def note(two, sid):
    return next((i, r) for i, r in peer_copy.manifest(two.project, sid).items() if r["kind"] == "note")


def body_of(two, sid):
    return wiki.split_front(peer_copy.read_item(two.project, sid, note(two, sid)[0])[1])[2]


def page(two):
    # bytes as they are on disk: read_text would turn a Windows CRLF into LF and change the sha
    return (two.pub.project.wiki / "제품" / "모델 A.md").read_bytes().decode("utf-8")


async def write(two, sid, text, base=None):
    iid, record = note(two, sid)
    return await peer_send.write_item(two.engine, two.project, sid, iid,
                                      {"text": text, "base_sha": base or record["sha"]})


def test_write_history_undo_and_no_undo_after_a_local_edit(two):
    async def go():
        sid, _ = await two.subscribe(4)
        before = page(two)
        found = await write(two, sid, body_of(two, sid).replace("3000mAh", "5000mAh"))
        assert found["state"] == "saved" and len(found["sha"]) == 64
        after = page(two)
        assert "5000mAh" in after and "password=hunter2secret" in after and "../assets/" in after
        assert "[[없는 문서|라벨]]" in after and "## 근거" in after
        meta = wiki.split_front(after)[0]
        assert meta["peer_edit"]["peer"] == two.ident["id"] and meta["peer_edit"]["sha"] == wiki.sha(before.encode())
        assert "5000mAh" in body_of(two, sid)  # the copy follows
        assert wiki_history.listing(two.pub.project, REL)[0]["why"] == "peer"
        with two.theirs():
            [edit] = peer_edit.edits(two.pub.project)
            assert edit["can_undo"] and edit["page"] == REL and edit["name"] == "옆자리 PC"
            assert peer_edit.edits(two.pub.project, "nobody") == []
            peer_edit.undo(two.pub.project, REL, edit["sha"])
            assert page(two) == before
            assert not peer_edit.edits(two.pub.project)[0]["can_undo"]
            with pytest.raises(peer_edit.PeerError):
                peer_edit.undo(two.pub.project, REL, edit["sha"])

        await two.pull(sid)
        assert (await write(two, sid, body_of(two, sid).replace("3000mAh", "6000mAh")))["state"] == "saved"
        path = two.pub.project.wiki / "제품" / "모델 A.md"
        with two.theirs():
            [newest, *_] = peer_edit.edits(two.pub.project)
            path.write_text(page(two) + "\n내가 더한 줄\n", encoding="utf-8")
            assert not peer_edit.edits(two.pub.project)[0]["can_undo"]
            with pytest.raises(peer_edit.PeerError) as late:
                peer_edit.undo(two.pub.project, REL, newest["sha"])
            assert late.value.code == "changed" and "6000mAh" in page(two)

    run(go())


def test_a_stale_base_shows_their_text_and_merges_nothing(two):
    async def go():
        sid, _ = await two.subscribe(4)
        text = body_of(two, sid).replace("3000mAh", "5000mAh")
        path = two.pub.project.wiki / "제품" / "모델 A.md"
        path.write_text(page(two).replace("3000mAh", "3300mAh"), encoding="utf-8")
        found = await write(two, sid, text)
        assert found["state"] == "conflict" and "3300mAh" in found["theirs"]["text"]
        assert "5000mAh" not in page(two) and found["theirs"]["sha"] == note(two, sid)[1]["sha"]
        assert (await write(two, sid, text))["state"] == "saved"  # on top of their new sha, chosen by the person

    run(go())


def test_an_open_draft_says_busy(two):
    async def go():
        sid, _ = await two.subscribe(4)
        wiki_fs.draft_put(two.pub.project, REL, "x", "쓰는 중")
        assert (await write(two, sid, body_of(two, sid) + "\n더\n")) == {"state": "busy"}
        assert "더" not in page(two).split("## 근거")[1]

    run(go())


def test_above_the_rate_it_becomes_a_proposal(two, monkeypatch):
    async def go():
        sid, _ = await two.subscribe(4)
        monkeypatch.setattr(peer_edit, "RATE_MOST", 1)
        assert (await write(two, sid, body_of(two, sid).replace("3000mAh", "4000mAh")))["state"] == "saved"
        found = await write(two, sid, body_of(two, sid).replace("4000mAh", "4500mAh"))
        assert found["state"] == "rate" and found["sent"] is True
        with two.theirs():
            [proposal] = peer_inbox.listing(two.pub.project, time.time())
        assert proposal["state"] == "waiting" and "4500mAh" not in page(two)

    run(go())


def test_front_matter_and_secrets_are_refused(two):
    async def go():
        sid, _ = await two.subscribe(4)
        base = body_of(two, sid)
        before = page(two)
        for text in ("---\ntitle: 바꿈\nfrom_peer: []\n---\n" + base, base.replace("[REDACTED]", "guessme"),
                     "\n".join(line for line in base.split("\n") if "REDACTED" not in line),
                     base + "\nkey [REDACTED]\n", base + "\n<!-- askdb:auto -->\n"):
            with pytest.raises(peer_copy.SubError) as refused:
                await write(two, sid, text)
            assert refused.value.code in ("front_matter", "secrets"), text[:30]
        assert page(two) == before and not peer_edit.log(two.pub.project)

    run(go())


def test_a_key_repeats_the_first_answer_and_levels_below_4_are_refused(two):
    async def go():
        sid, made = await two.subscribe(4)
        iid, record = note(two, sid)
        other = dict(peer.get_peer(two.sub(sid)["peer"]))
        path = f"/p1/shares/{made['id']}/items/{iid}"
        body = {"base_sha": record["sha"], "text": body_of(two, sid).replace("3000mAh", "3100mAh"), "key": "ab" * 16}
        first = (await two.client.call(other, "PUT", path, body=body)).json()
        again = (await two.client.call(other, "PUT", path, body=body)).json()
        assert first == again and len(peer_edit.log(two.pub.project)) == 1
        two.grant(made, 3)
        with pytest.raises(peer_transport.Failed) as low:
            await two.client.call(other, "PUT", path, body={**body, "key": "cd" * 16})
        assert low.value.code == "not_found"
        for bad in ("i" + "0" * 16,):
            with pytest.raises(peer_transport.Failed) as unknown:
                await two.client.call(other, "PUT", f"/p1/shares/{made['id']}/items/{bad}", body=body)
            assert unknown.value.code == "not_found"

    run(go())


def test_off_is_queued_then_sent_when_it_comes_back(two):
    async def go():
        sid, _ = await two.subscribe(4)
        iid, record = note(two, sid)
        two.line.fault = "timeout"
        found = await write(two, sid, body_of(two, sid).replace("3000mAh", "3500mAh"))
        assert found["state"] == "queued"
        waiting = peer_send.pending(two.engine, two.project, sid, iid)
        assert waiting["state"] == "queued" and "3500mAh" in waiting["text"] and "3500mAh" not in page(two)
        found = await write(two, sid, body_of(two, sid).replace("3000mAh", "3600mAh"))  # replaces it
        assert len(two.engine.outbox(two.project).entries()) == 1
        two.line.fault = None
        two.clock += 3600
        await two.engine.flush()
        await two.settle()
        assert "3600mAh" in page(two) and "3500mAh" not in page(two)
        assert peer_send.pending(two.engine, two.project, sid, iid) is None
        assert peer_send.views(two.engine, two.project, sid)[0]["state"] == "applied"

    run(go())


def test_a_queued_write_that_meets_a_newer_page_fails_and_keeps_the_text(two):
    async def go():
        sid, _ = await two.subscribe(4)
        two.line.fault = "refuse"
        await write(two, sid, body_of(two, sid).replace("3000mAh", "3500mAh"))
        path = two.pub.project.wiki / "제품" / "모델 A.md"
        path.write_text(page(two).replace("3000mAh", "3300mAh"), encoding="utf-8")
        two.line.fault = None
        two.clock += 3600
        await two.engine.flush()
        [got] = peer_send.views(two.engine, two.project, sid)
        assert got["state"] == "failed" and got["reason"] == peer_send.CONFLICT and "3300mAh" in page(two)
        assert "3500mAh" in peer_send.records(two.project)[0]["text"]

    run(go())


def test_the_write_runs_through_the_gate_the_web_layer_gives(two):
    calls = []

    def gate(project, function):
        calls.append(project.root.name)
        return function()

    two.pub.port.edit = gate

    async def go():
        sid, _ = await two.subscribe(4)
        assert (await write(two, sid, body_of(two, sid) + "\n더\n"))["state"] == "saved"

    run(go())
    assert calls == ["shop"]
