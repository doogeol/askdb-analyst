"""The transports and the signed client (design agent §6.4, §6.9), and one real TLS loopback from join to pull."""
import asyncio
import ast
import socket
from pathlib import Path

import pytest

from askdb import peer, peer_join, peer_server, peer_sync, peer_tls, peer_transport, peer_wire, ports, web_peer
from peerfix import Ctx, Publisher, account_at, make_mine

PEER = {"cert_sha256": "ab" * 32, "host": "pc-a", "addresses": ["10.0.0.9", "10.0.0.8", "pc-a"], "port": 8790}


def test_addresses_are_tried_host_name_first_without_repeats():
    assert peer_transport.attempts(PEER) == ["pc-a", "10.0.0.9", "10.0.0.8"]


class Connection:
    def __init__(self, host, port, pinned, fails):
        self.host, self.fails = host, fails

    def connect(self):
        if self.host in self.fails:
            raise self.fails[self.host]

    def close(self):
        pass


@pytest.mark.parametrize("fails,stage", [
    ({"pc-a": socket.gaierror(), "10.0.0.9": TimeoutError(), "10.0.0.8": OSError()}, "connect"),
    ({"pc-a": socket.gaierror(), "10.0.0.9": socket.gaierror(), "10.0.0.8": socket.gaierror()}, "name"),
    ({"pc-a": peer_tls.CertChanged("x"), "10.0.0.9": OSError(), "10.0.0.8": OSError()}, "cert")])
def test_the_stage_of_a_failure_is_the_most_telling_one(fails, stage):
    direct = peer_transport.DirectTls(lambda h, p, c: Connection(h, p, c, fails))
    reason = asyncio.run(direct.reachable(PEER))
    assert not reason.ok and reason.stage == stage
    with pytest.raises(peer_transport.Failed) as found:
        asyncio.run(direct.send(PEER, peer_transport.Envelope("GET", "/p1/shares")))
    assert found.value.stage == stage


def test_the_engine_reads_only_copies_for_jobs_and_search():
    """§9.4: what a digest or a chat search uses cannot reach the outbox, grants or settings."""
    from askdb import peer_copy, sched_digest

    for module in (peer_copy, sched_digest):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        assert not names & {"peer_outbox", "peer_sync", "peer_shares", "peer_transport", "peer_join", "peer_port"}


def test_loopback_join_and_pull_over_real_tls(tmp_path, monkeypatch):
    """One account folder: the subscriber's identity is injected, everything else is the real path."""
    pub = Publisher(tmp_path, monkeypatch)
    mine = make_mine(tmp_path / "b")
    ident = peer_tls.new_identity()
    client = peer_transport.Client(identity=lambda: ident)
    engine = peer_sync.Engine(Ctx(tmp_path / "b"), None, client)

    async def go():
        made = pub.make_share()
        me = peer_server.Me(pub.cert, peer_tls.sign_key(pub.ident), lambda: "127.0.0.1", {"127.0.0.1"})
        app = peer_server.make_app(pub.port, me)
        listener = web_peer.Listener()
        peer.identity(create=True)
        await listener.start("127.0.0.1", ports.PEER, app, peer_tls.server_context(*peer.cert_paths()))
        try:
            _, code = peer.create_invite(1, listener.port, "", ["127.0.0.1"])
            item = await peer_join.start(client, code, "옆자리", None, engine.now())
            record = next(r for r in peer.pending() if r["peer"] == ident["id"])
            assert record["digits"] == item["digits"]
            pub.approve(type("O", (), {"id": ident["id"]}))
            pub.grant(type("O", (), {"id": ident["id"]}), made)
            found = await peer_join.check(client, peer_join.find(item["join"]), engine.now() + 10)
            assert found["state"] == "approved"
            sub = await engine.create("mine", mine, {"join": item["join"], "share": made["id"],
                                                     "when": {"every": "off"}})
            await asyncio.wait_for(engine.entries["mine", sub["id"]].task, 20)
            assert peer_sync.peer_copy.get(mine, sub["id"])["state"] == "ok"
            assert list((mine.root / "subscribed" / sub["id"] / "wiki").glob("*.md"))
            # a swapped certificate is refused before anything is sent
            wrong = dict(peer.get_peer(pub.ident["id"]), cert_sha256="cd" * 32)
            with pytest.raises(peer_transport.Failed) as failed:
                await client.call(wrong, "GET", "/p1/shares")
            assert failed.value.stage == "cert"
        finally:
            await listener.stop()

    asyncio.run(go())
