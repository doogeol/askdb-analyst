"""The hub's store: folder, quotas, expiry, one listener per folder, backup (§13.4)."""
import hashlib
import io
import os
import zipfile

import pytest

from askdb import hub, peer_box, peer_tls, peer_wire
from hubfix import SHARE, Member, make_hub


class Clock:
    def __init__(self, at=1_800_000_000.0):
        self.at = at

    def __call__(self):
        return self.at


def upload(store, sender, seq, to, data=None, full=False):
    data = data or f"package {seq}".encode()
    handle, temp = store.temp_file()
    with os.fdopen(handle, "wb") as out:
        out.write(data)
    return store.put_package(sender.id, SHARE, seq, full, [m.id for m in to], temp,
                             hashlib.sha256(data).hexdigest(), len(data))


@pytest.fixture
def setup(tmp_path):
    clock = Clock()
    store = make_hub(tmp_path / "data", clock=clock)
    a, b, c = (Member(n).enrol(store) for n in "abc")
    return store, clock, a, b, c


def code_of(call, *args):
    with pytest.raises(hub.HubError) as found:
        call(*args)
    return found.value.code


def test_files_are_private_and_hex_named(setup):
    store, _, a, b, _ = setup
    upload(store, a, 1, [b])
    if os.name != "nt":
        assert (store.folder / "identity.json").stat().st_mode & 0o777 == 0o600
    blobs = [p for p in (store.folder / "blobs").glob("??/*")]
    assert len(blobs) == 1 and blobs[0].parent.name == blobs[0].name[:2] and len(blobs[0].name) == 64


def test_one_listener_per_folder(setup):
    store = setup[0]
    with store.serve_lock():
        assert store.served()
        other = hub.Hub(store.folder)
        with pytest.raises(hub.HubError) as found:
            with other.serve_lock():
                pass
        assert found.value.code == "busy"
    assert not store.served() and store.listening() is None


def test_invites_are_single_use_and_end_after_wrong_proofs(tmp_path):
    clock = Clock()
    store = make_hub(tmp_path, clock=clock)
    record, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
    member = Member("x")
    invite, body = member.body(code)
    for _ in range(hub.INVITE_FAILS):
        assert code_of(store.enrol, {**body, "proof": "0" * 64}) == "unauthorized"
    right, _ = member.proof(store, invite, body)
    assert code_of(store.enrol, right) == "unauthorized" and store.invites() == []
    _, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
    invite, body = member.body(code)
    body, digits = member.proof(store, invite, body)
    assert store.enrol(body) == {"state": "pending", "digits": digits}
    assert code_of(store.enrol, body) == "unauthorized"  # used
    assert store.member(member.id)["state"] == "pending"
    _, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
    invite, body = Member("y").body(code)
    clock.at += 3601
    assert code_of(store.enrol, body) == "unauthorized"  # expired
    assert code_of(store.create_invite, 2, 1, "", []) == "bad_request"


def test_a_known_pc_cannot_be_reset_or_replaced_by_its_public_keys(setup):
    store, _, a, b, _ = setup

    def enrol(member, change=None):
        _, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
        invite, body = member.body(code)
        body.update(change or {})
        return store.enrol(member.proof(store, invite, body)[0])

    assert enrol(a)["state"] == "active" and store.member(a.id)["state"] == "active"
    other = Member("other")
    swapped = {"box_key": peer_wire.b64(peer_tls.box_public(other.identity))}
    assert code_of(enrol, a, swapped) == "bad_request"  # the signature is not over these keys
    swapped["keys_sig"] = peer_box.sign_keys(peer_tls.sign_key(a.identity), peer_tls.box_public(other.identity),
                                             peer_tls.cert_sha256(a.identity))
    assert code_of(enrol, a, swapped) == "conflict"
    listed = next(m for m in store.directory(b.id) if m["id"] == a.id)
    assert peer_box.keys_ok(peer_wire.unb64(listed["public_key"]), peer_wire.unb64(listed["box_key"]),
                            listed["cert_sha256"], listed["keys_sig"])
    assert not peer_box.keys_ok(peer_wire.unb64(listed["public_key"]), peer_tls.box_public(other.identity),
                                listed["cert_sha256"], listed["keys_sig"])


def test_member_actions_and_directory(setup):
    store, _, a, b, c = setup
    assert code_of(store.act, a.id, "approve") == "conflict"
    store.act(b.id, "block")
    assert [m["id"] for m in store.directory(a.id)] == [c.id]
    store.act(b.id, "unblock")
    store.put_settings({"directory": "closed"})
    assert code_of(store.directory, a.id) == "closed"
    assert [m["id"] for m in store.directory(a.id, b.id)] == [b.id]
    assert code_of(store.act, "0" * 16, "remove") == "not_found"


def test_packages_recipients_quota_and_immutable_sequence(setup):
    store, _, a, b, c = setup
    assert upload(store, a, 1, [b], b"one") == {"seq": 1, "bytes": 3}
    assert upload(store, a, 1, [b], b"one")["seq"] == 1  # the same again is fine
    assert code_of(upload, store, a, 1, [b], b"two") == "conflict"
    assert code_of(upload, store, a, 2, [Member("z")]) == "unknown_recipient"
    assert code_of(upload, store, a, 2, [a]) == "bad_request"
    assert store.list_packages(c.id)["packages"] == []
    assert code_of(store.open_package, c.id, a.id, SHARE, 1) == "not_found"
    assert store.open_package(b.id, a.id, SHARE, 1).read_bytes() == b"one"
    store.put_settings({"member_mb": 1})
    assert code_of(upload, store, a, 3, [b], b"x" * (1024 * 1024)) == "quota"
    store.put_settings({"member_mb": 1024, "package_mb": 1})
    assert code_of(upload, store, a, 3, [b], b"x" * (1024 * 1024 + 1)) == "too_large"
    store.put_settings({"free_floor_mb": 10_000_000})
    assert code_of(upload, store, a, 3, [b]) == "full"
    assert code_of(store.put_box, a.id, b.id, b"hi") == "full"
    assert store.delete_packages(a.id, SHARE) == 1
    assert list((store.folder / "blobs").glob("??/*")) == []


def test_box_limits_and_order(setup):
    store, _, a, b, c = setup
    first = store.put_box(a.id, b.id, b"one")["id"]
    assert store.put_box(a.id, b.id, b"one")["id"] == first
    store.put_box(c.id, b.id, b"two")
    store.put_settings({"box_waiting": 2, "box_kb": 1})
    assert code_of(store.put_box, a.id, b.id, b"three") == "quota"
    assert code_of(store.put_box, a.id, c.id, b"x" * 1025) == "too_large"
    found = store.list_box(b.id)
    assert [i["from"] for i in found["items"]] == [a.id, c.id] and not found["more"]
    assert code_of(store.delete_box, c.id, first) == "not_found"
    store.delete_box(b.id, first)
    assert len(store.list_box(b.id)["items"]) == 1
    assert store.list_box(b.id, found["cursor"])["items"] == []


def test_expiry_with_a_fake_clock(setup):
    store, clock, a, b, c = setup
    upload(store, a, 1, [b, c], full=True)
    upload(store, a, 2, [b], full=False)
    upload(store, a, 3, [b, c], full=True)
    store.put_box(a.id, b.id, b"old")
    assert store.cleanup()["packages"] == 0  # not fetched yet, not old
    store.open_package(b.id, a.id, SHARE, 2)
    assert store.cleanup()["packages"] == 1  # 2 was fetched by its only recipient
    clock.at += 31 * 86400
    removed = store.cleanup()
    assert removed["packages"] == 1 and removed["boxed"] == 1  # 1: superseded and old; 3 is the newest full
    assert [p["seq"] for p in store.list_packages(b.id)["packages"]] == [3]
    assert store.usage()["unseen"] == [] and store.usage()["last_cleanup"] == clock.at
    clock.at += 180 * 86400
    assert sorted(store.usage()["unseen"]) == sorted([a.id, b.id, c.id])
    store.cleanup()
    assert len(store.members()) == 3  # listed, never removed by themselves


def test_removing_a_member_removes_what_is_only_theirs(setup):
    store, _, a, b, c = setup
    upload(store, a, 1, [b, c])
    upload(store, b, 1, [a], b"from b")
    store.put_box(a.id, b.id, b"m")
    store.act(b.id, "remove")
    assert [p["seq"] for p in store.list_packages(c.id)["packages"]] == [1]
    assert store.list_packages(a.id)["packages"] == [] and store.usage()["boxed"] == 0
    store.leave(c.id)
    assert store.usage()["packages"] == 0


def test_log_rotates_and_holds_no_content(setup, monkeypatch):
    store, _, a, b, _ = setup
    monkeypatch.setattr(hub, "LOG_MAX", 300)
    store.put_box(a.id, b.id, b"SECRET-CONTENT")
    for _ in range(20):
        store.log(a.id, "box.put", 3)
    lines, last = store.read_log()
    assert [x["n"] for x in lines] == sorted(x["n"] for x in lines) and last == lines[-1]["n"]
    assert (store.folder / "hub.log.1").exists() and not (store.folder / "hub.log.4").exists()
    assert store.read_log(last) == ([], last)
    for path in store.folder.glob("hub.log*"):
        assert "SECRET-CONTENT" not in path.read_text()


def test_backup_and_restore(setup, tmp_path):
    store, _, a, b, _ = setup
    (store.folder / "admin.json").write_text('{"x": 1}')
    upload(store, a, 1, [b])
    store.put_box(a.id, b.id, b"envelope")
    data = store.backup_bytes()
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert sorted(names) == ["admin.json", "hub.sqlite3", "identity.json"]
    other = hub.Hub(tmp_path / "other")
    other.create()
    assert other.restore(io.BytesIO(data)) == {"x": 1}
    assert other.identity() == store.identity() and len(other.members()) == 3
    assert other.usage()["packages"] == 0 and other.usage()["boxed"] == 1
    for bad in (b"not a zip", _zip({"../evil": "x"}), _zip({"hub.sqlite3": "x", "identity.json": "{}",
                                                               "admin.json": "{}"})):
        with pytest.raises(hub.HubError) as found:
            other.restore(io.BytesIO(bad))
        assert found.value.code == "bad_archive"
    assert len(other.members()) == 3 and not (tmp_path / "evil").exists()


def _zip(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


def test_delete_data_keeps_foreign_files(setup):
    store = setup[0]
    (store.folder / "keep.txt").write_text("mine")
    store.delete_data()
    assert os.listdir(store.folder) == ["keep.txt"] and not hub.has_data(store.folder)


def test_settings_are_checked(tmp_path):
    store = make_hub(tmp_path)
    for bad in ({"approve": "auto"}, {"member_mb": 0}, {"mailbox": 1}, {"nope": 1}, {"directory": "x"}):
        assert code_of(store.put_settings, bad) == "bad_request"
    assert store.settings()["approve"] == "manual"


def test_addresses():
    assert hub.check_address("127.0.0.1") == "127.0.0.1" and hub.check_address("all") == "all"
    assert hub.check_address("10.1.2.3") == "10.1.2.3" and hub.check_address("100.64.0.1")
    for bad in ("8.8.8.8", "169.254.169.254", "not-an-ip"):
        assert code_of(hub.check_address, bad) == "bad_request"
    for port in (8791,):
        for found in (hub.firewall(port),):
            assert set(found) == {"os", "command", "note"} and str(port) in found["command"] + found["note"]


def test_hub_holds_a_package_it_cannot_open_and_replays_are_caught(setup):
    """A hub that replays, withholds or alters what it holds is caught by the receiving side."""
    store, _, a, b, _ = setup
    keys = {b.id: peer_tls.box_public(b.identity)}
    sender = peer_tls.sign_key(a.identity)
    for seq in (1, 2):
        upload(store, a, seq, [b], peer_box.seal(f"v{seq}".encode(), sender, f"{SHARE}/{seq}", seq, keys), full=True)

    def fetch(seq, package=None):
        data = store.open_package(b.id, a.id, SHARE, seq).read_bytes()
        return peer_box.open_package(data, peer_tls.public_key(a.identity), b.id, peer_tls.box_key(b.identity),
                                     package or f"{SHARE}/{seq}")

    last = 0
    text, meta = fetch(2)
    last = peer_box.check_sequence(last, meta["seq"])
    assert text == b"v2"
    with pytest.raises(peer_box.Replayed):  # an old package again
        peer_box.check_sequence(last, fetch(1)[1]["seq"])
    with pytest.raises(peer_box.BoxError):  # the old one handed out under the new number
        fetch(1, f"{SHARE}/2")
    path = store.open_package(b.id, a.id, SHARE, 2)
    altered = bytearray(path.read_bytes())
    altered[len(altered) // 2] ^= 1
    path.write_bytes(altered)
    with pytest.raises(peer_box.BoxError):
        fetch(2)
    path.unlink()  # withheld
    with pytest.raises(hub.HubError):
        fetch(2)
