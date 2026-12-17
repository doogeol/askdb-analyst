"""The account side of the PC-to-PC menu: identity, settings, invites, pairing requests, audit, backups."""
import io
import json
import os
import stat
import zipfile

import pytest

from askdb import account, peer, peer_tls, prefsbackup


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    return tmp_path / "account"


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_identity_is_made_once_and_private(folder):
    assert peer.identity() is None
    first = peer.identity(create=True)
    assert peer.identity(create=True) == first and peer_tls.well_formed(first)
    cert, key = peer.cert_paths()
    assert cert.read_text() == first["tls_cert"] and key.read_text() == first["tls_key"]
    if os.name != "nt":
        assert mode(folder / "peer") == 0o700
        assert mode(folder / "peer" / "identity.json") == mode(key) == mode(cert) == 0o600


def test_a_damaged_identity_is_not_replaced(folder):
    peer.identity(create=True)
    peer.identity_path().write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        peer.identity(create=True)
    assert peer.identity_path().read_text() == "{}"


def test_settings_default_to_off_and_consent_names_a_version():
    conf = peer.settings()
    assert conf["on"] is False and conf["hubs"] == [] and conf["name"] and not peer.consent_current(conf)
    conf = peer.save_settings({"consent": peer.consent_record(), "on": True})
    assert conf["on"] and peer.consent_current(peer.settings())
    peer.save_settings({"consent": {"text": peer.CONSENT_VERSION - 1, "at": "x"}})
    assert not peer.consent_current(peer.settings())
    assert not any(word in " ".join(peer.CONSENT_TEXT) for word in ("회사", "사내"))


def test_an_invite_is_one_use_and_ends_after_five_wrong_proofs_or_its_time():
    record, code = peer.create_invite(1, 8999, "pc", ["10.0.0.1"], now=1000)
    assert code.startswith("PC1-") and record["expires"] == 1000 + 3600
    assert peer.open_invite(record["id"], 1001)
    assert peer.open_invite(record["id"], 1000 + 3600) is None
    for _ in range(5):
        peer.invite_failed(record["id"], 1002)
    assert peer.open_invite(record["id"], 1003) is None
    other, _ = peer.create_invite(24, 8999, "pc", [], now=1000)
    peer.add_pending(other["id"], {"peer": "a" * 16, "name": "n"}, 1001)
    assert peer.open_invite(other["id"], 1002) is None
    with pytest.raises(KeyError):
        peer.add_pending(other["id"], {"peer": "b" * 16, "name": "n"}, 1002)
    with pytest.raises(ValueError):
        peer.create_invite(2, 8999, "pc", [])
    last, _ = peer.create_invite(168, 8999, "pc", [], now=1000)
    assert peer.delete_invite(last["id"], 1001) and not peer.delete_invite(last["id"], 1001)


def test_at_most_ten_requests_wait():
    for n in range(10):
        record, _ = peer.create_invite(1, 8999, "pc", [], now=1000)
        peer.add_pending(record["id"], {"peer": f"{n:016x}", "name": "n"}, 1001)
    record, _ = peer.create_invite(1, 8999, "pc", [], now=1000)
    with pytest.raises(peer.Full):
        peer.add_pending(record["id"], {"peer": "f" * 16, "name": "n"}, 1002)
    assert len(peer.pending(1002)) == 10
    first = peer.pending(1002)[0]
    peer.decide(first["id"], "refused", 1003)
    assert len(peer.pending(1004)) == 9 and peer.pending_for_invite(first["invite"], first["peer"], 1004)


def test_peers_merge_by_id_and_bye_needs_a_return_address():
    peer.save_peer({"id": "a" * 16, "name": "첫", "state": "active"})
    peer.save_peer({"id": "a" * 16, "host": "pc-b"})
    assert peer.get_peer("a" * 16) == {"id": "a" * 16, "name": "첫", "state": "active", "host": "pc-b"}
    assert not peer.queue_bye(peer.get_peer("a" * 16))
    assert peer.update_peer("a" * 16, state="removed") and not peer.active_peers()
    assert peer.queue_bye({"id": "a" * 16, "return": {"host": "", "ips": ["10.0.0.2"], "port": 9000}})
    assert peer.queued()[0]["path"] == "/p1/bye"


def test_the_audit_log_rotates_and_keeps_no_other_field(monkeypatch):
    monkeypatch.setattr(peer, "AUDIT_MAX", 400)
    for n in range(40):
        peer.audit("read.item", peer="p" * 16, count=n, secret="s", project="shop")
    files = sorted(p.name for p in account.folder().glob("peer-audit.jsonl*"))
    assert files == ["peer-audit.jsonl", "peer-audit.jsonl.1", "peer-audit.jsonl.2"]
    lines = peer.audit_lines("shop", most=1000)
    assert lines[0]["count"] == 39 and "secret" not in lines[0]
    assert peer.audit_lines("other") == []


def test_settings_backup_carries_peer_files_never_the_key_and_clears_them_elsewhere(folder, tmp_path, monkeypatch):
    peer.identity(create=True)
    peer.create_invite(1, 8999, "pc", [])
    peer.save_settings({"on": True, "address": "10.0.0.1", "consent": peer.consent_record()})
    peer.save_peer({"id": "a" * 16, "name": "n", "state": "active", "public_key": "k"})
    peer.audit("pair.request")
    data, manifest = prefsbackup.build()
    with zipfile.ZipFile(io.BytesIO(data)) as found:
        names = found.namelist()
    assert "files/peer.json" in names and "files/peers.json" in names
    assert not any("identity" in n or "invites" in n or "tls-" in n or "audit" in n for n in names)
    assert account.FILES["peer"][1] == "secret" and "peer" not in prefsbackup.IN_ARCHIVE
    archive = tmp_path / "s.zip"
    archive.write_bytes(data)
    manifest, files, _ = prefsbackup.read(archive)
    same = prefsbackup.plan(manifest, files, False)[0]
    assert json.loads(same["peers.json"])["peers"] and json.loads(same["peer.json"])["on"]
    monkeypatch.setattr(prefsbackup, "machine", lambda: "another")
    out, notes = prefsbackup.plan(manifest, files, False)
    conf = json.loads(out["peer.json"])
    assert conf["on"] is False and conf["consent"] is None and conf["address"] is None
    assert json.loads(out["peers.json"])["peers"] == [] and len(notes["cleared"]) == 2
