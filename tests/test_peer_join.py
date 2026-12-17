"""Joining with an invite code, the subscriber's steps (design agent §6.3)."""
import asyncio

import pytest

from askdb import peer, peer_join, peer_transport, peer_wire
from peerfix import Two


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


def run(coroutine):
    return asyncio.run(coroutine)


def test_join_waits_then_the_publisher_becomes_a_paired_pc(two):
    async def go():
        with two.theirs():
            made = two.pub.make_share()
            _, code = two.pub.invite()
        item = await peer_join.start(two.client, code, "내 책상", None, two.clock)
        assert item["state"] == "waiting" and len(item["digits"]) == 6 and item["peer_name"]
        with two.theirs():
            record = peer.pending()[0]
            assert record["digits"] == item["digits"] and record["name"] == "내 책상"
        assert peer.all_peers() == []
        waiting = await peer_join.check(two.client, peer_join.find(item["join"]), two.clock)
        assert waiting["state"] == "waiting"
        with two.theirs():
            two.pub.approve(type("O", (), {"id": two.ident["id"]}))
        two.grant(made, 2)
        # asked at most every 5 seconds
        assert (await peer_join.check(two.client, peer_join.find(item["join"]), two.clock + 2))["state"] == "waiting"
        done = await peer_join.check(two.client, peer_join.find(item["join"]), two.clock + 10)
        assert done["state"] == "approved"
        assert peer_join.view(done)["shares"] == [{
            "id": made["id"], "share": made["id"], "name": "제품 백과", "level": 2, "word": "구독", "ai": "allow",
            "ai_allowed": True, "expires": None}]
        record = peer.get_peer(done["peer"])
        assert record["state"] == "active" and record["cert_sha256"] == two.pub.cert and record["box_key"]
        assert record["digits"] == item["digits"] and record["host"] == "pc-a"

    run(go())


def test_refused_and_bad_codes(two):
    async def go():
        with two.theirs():
            _, code = two.pub.invite()
            _, old = two.pub.invite(now=two.clock - 7200)
        with pytest.raises(peer_join.JoinError) as found:
            await peer_join.start(two.client, old, None, None, two.clock)
        assert found.value.code == "expired"
        with pytest.raises(peer_join.JoinError):
            await peer_join.start(two.client, "PC1-AAAAA", None, None, two.clock)
        item = await peer_join.start(two.client, code, None, None, two.clock)
        with pytest.raises(peer_join.JoinError) as used:  # one use
            await peer_join.start(two.client, code, None, None, two.clock)
        assert used.value.code == "used"
        with two.theirs():
            peer.decide(peer.pending()[0]["id"], "refused")
        done = await peer_join.check(two.client, peer_join.find(item["join"]), two.clock + 10)
        assert done["state"] == "refused" and peer.all_peers() == []
        assert peer_join.delete(item["join"]) and peer_join.load() == []

    run(go())


@pytest.mark.parametrize("fault,stage", [("refuse", "connect"), ("cert", "cert"), ("forged", "signature"),
                                         ("unsigned", "signature")])
def test_a_join_names_the_stage(two, fault, stage):
    async def go():
        with two.theirs():
            _, code = two.pub.invite()
        two.line.fault = fault
        with pytest.raises(peer_transport.Failed) as found:
            await peer_join.start(two.client, code, None, None, two.clock)
        assert found.value.stage == stage and peer_join.load() == []

    run(go())


def test_the_own_invite_is_not_joined(two):
    async def go():
        with two.theirs():
            _, code = two.pub.invite()
        client = peer_transport.Client(two.client.router, identity=lambda: two.pub.ident)
        with pytest.raises(peer_join.JoinError) as found:
            await peer_join.start(client, code, None, None, two.clock)
        assert found.value.code == "own"
        assert peer_wire.decode_invite(code)

    run(go())
