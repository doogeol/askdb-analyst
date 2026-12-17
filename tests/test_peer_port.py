"""PeerPort: everything goes through a grant and the item table."""
import pytest

from askdb import peer, peer_port, peer_shares, peer_wire
from peerfix import Other, Publisher, add_note


@pytest.fixture
def pub(tmp_path, monkeypatch):
    return Publisher(tmp_path, monkeypatch)


def code_of(call, *args):
    with pytest.raises(peer_wire.Refused) as refused:
        call(*args)
    return refused.value.code


def test_shares_and_items_come_from_grants_only(pub):
    other = Other(pub).joined()
    made = pub.make_share()
    assert pub.port.shares(other.id) == {"shares": []}
    assert code_of(pub.port.manifest, other.id, made["id"]) == "not_found"
    pub.grant(other, made)
    assert pub.port.shares(other.id)["shares"][0] == {"id": made["id"], "name": "제품 백과", "level": 2,
                                                     "ai": "allow", "expires": None}
    found = pub.port.manifest(other.id, made["id"])
    assert found["more"] is False and found["cursor"] is None and len(found["items"]) == 2
    note = next(i for i in found["items"] if i["kind"] == "note")
    data, kind, sha = pub.port.item(other.id, made["id"], note["id"])
    assert kind.startswith("text/markdown") and sha == note["sha"] and len(data) == note["size"]
    assert pub.port.item(other.id, made["id"], note["id"], sha)[0] is None
    assert code_of(pub.port.item, other.id, made["id"], "i" + "0" * 16) == "not_found"
    assert code_of(pub.port.item, other.id, "h" + "0" * 10, note["id"]) == "not_found"
    for bad in ("..", "../../x", note["path"]):
        assert code_of(pub.port.item, other.id, made["id"], bad) == "not_found"
    assert code_of(pub.port.manifest, other.id, made["id"], "../x") == "not_found"


def test_an_item_of_another_share_is_not_reachable_and_an_ended_grant_is_revoked(pub):
    other = Other(pub).joined()
    add_note(pub.project, "비밀/안.md", "# 안\n비밀 글\n")
    made, secret = pub.make_share(), pub.make_share((("wiki_folder", "비밀"),))
    pub.grant(other, made)
    pub.grant(Other(pub), secret)
    hidden = peer_shares.build_items(pub.project, secret["id"], peer_shares.Cache())[0]
    assert code_of(pub.port.item, other.id, made["id"], hidden.id) == "not_found"
    assert code_of(pub.port.manifest, other.id, secret["id"]) == "not_found"
    pub.grant(other, made, level=0)
    assert code_of(pub.port.manifest, other.id, made["id"]) == "revoked"
    pub.grant(other, made, expires=1.0)
    assert code_of(pub.port.manifest, other.id, made["id"]) == "revoked"
    assert pub.port.shares(other.id) == {"shares": []}


def test_the_manifest_pages_by_200_and_reports_what_left(pub):
    other = Other(pub).joined()
    for n in range(230):
        add_note(pub.project, f"많음/{n:03}.md", f"# {n}\n본문\n")
    made = pub.make_share((("wiki_folder", "많음"),))
    pub.grant(other, made)
    first = pub.port.manifest(other.id, made["id"])
    second = pub.port.manifest(other.id, made["id"], first["cursor"])
    assert len(first["items"]) == 200 and first["more"] and len(second["items"]) == 30 and not second["more"]
    assert not {i["id"] for i in first["items"]} & {i["id"] for i in second["items"]}
    gone = first["items"][0]
    (pub.project.wiki / "많음" / gone["path"].split("/")[1]).unlink()
    assert pub.port.manifest(other.id, made["id"])["removed"] == [gone["id"]]


def test_item_reads_are_counted_in_one_line(pub):
    other = Other(pub).joined()
    made = pub.make_share()
    pub.grant(other, made)
    for item in pub.port.manifest(other.id, made["id"])["items"]:
        pub.port.item(other.id, made["id"], item["id"])
    pub.port.flush()
    lines = [x for x in peer.audit_lines() if x["action"] == "read.item"]
    assert len(lines) == 1 and lines[0]["count"] == 2 and lines[0]["project"] == "shop"


def test_addresses_and_bye(pub):
    other = Other(pub).joined()
    made = pub.make_share()
    pub.grant(other, made)
    assert pub.port.addresses_changed(other.id, {"host": "pc-b", "ips": ["192.168.0.4", "8.8.8.8"], "port": 9001}) == {
        "ok": True}
    record = peer.get_peer(other.id)
    assert record["addresses"] == ["192.168.0.4"] and record["port"] == 9001 and record["return"] is None
    for bad in ({"ips": [], "port": 0}, {"host": "a b", "ips": [], "port": 1}, {"port": 1, "ips": "x"}):
        assert code_of(pub.port.addresses_changed, other.id, bad) == "bad_request"
    assert pub.port.bye(other.id, {"share": made["id"]}) == {"ok": True}
    assert peer.get_peer(other.id)["state"] == "active" and pub.port.shares(other.id) == {"shares": []}
    assert pub.port.bye(other.id, {}) == {"ok": True}
    assert peer.get_peer(other.id)["state"] == "removed" and pub.port.peer_key(other.id) is None


def test_phase_three_is_not_there(pub):
    for call, args in ((pub.port.proposal, ("a", "h", {})), (pub.port.proposal_state, ("a", "p")),
                       (pub.port.put_item, ("a", "h", "i", {}))):
        assert code_of(call, *args) == "not_found"
    assert peer_port.FEATURES
