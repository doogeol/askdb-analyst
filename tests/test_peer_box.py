"""Sealing: only the named PCs can open, and nothing changed passes (§13.3)."""
import ast
import struct
import sys
from pathlib import Path

import pytest

from askdb import peer_box, peer_tls, peer_wire

SENDER, A, B = (peer_tls.new_identity() for _ in range(3))


def key(identity):
    return peer_tls.sign_key(identity)


def to(*identities):
    return {i["id"]: peer_tls.box_public(i) for i in identities}


def open_as(identity, blob, package="h0123456789/1"):
    return peer_box.open_package(blob, peer_tls.public_key(SENDER), identity["id"], peer_tls.box_key(identity), package)


def sealed(data=b"hello", who=(A,), package="h0123456789/1", seq=1):
    return peer_box.seal(data, key(SENDER), package, seq, to(*who))


def test_imports_only_the_library():
    tree = ast.parse(Path(peer_box.__file__).read_text("utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {"." + a.name for a in node.names} if node.level else {node.module.split(".")[0]}
    assert names - sys.stdlib_module_names - {"cryptography", ".peer_wire"} == set()


def test_roundtrip_for_several_recipients_and_pieces():
    data = bytes(range(256)) * ((peer_box.PIECE * 2 + 500) // 256)
    blob = sealed(data, (A, B))
    for who in (A, B):
        plain, meta = open_as(who, blob)
        assert plain == data and meta == {"sender": SENDER["id"], "id": "h0123456789/1", "seq": 1}
    assert data[:100] not in blob
    for size in (0, 1, peer_box.PIECE):
        assert open_as(A, sealed(b"x" * size))[0] == b"x" * size


def test_wrong_recipient_sender_or_package():
    blob = sealed()
    with pytest.raises(peer_box.BoxError):
        open_as(B, blob)
    with pytest.raises(peer_box.BoxError):
        peer_box.open_package(blob, peer_tls.public_key(B), A["id"], peer_tls.box_key(A))
    with pytest.raises(peer_box.BoxError):
        open_as(A, blob, "h0123456789/2")
    with pytest.raises(peer_box.BoxError):  # right id, another box key
        peer_box.open_package(blob, peer_tls.public_key(SENDER), A["id"], peer_tls.box_key(B))


def test_tamper_truncate_append():
    blob = sealed(b"x" * 100)
    for at in (0, 10, 60, len(blob) // 2, len(blob) - 70, len(blob) - 1):
        bad = bytearray(blob)
        bad[at] ^= 1
        with pytest.raises(peer_box.BoxError):
            open_as(A, bytes(bad))
    for bad in (blob[:-1], blob[:-64], blob + b"x", b"", blob[:20]):
        with pytest.raises(peer_box.BoxError):
            open_as(A, bad)


def test_reordered_and_dropped_pieces_fail_even_when_resigned():
    """A sender's own mistake or a stolen signing key still cannot reorder: the pieces are bound."""
    data = b"a" * peer_box.PIECE + b"b" * peer_box.PIECE + b"c" * 10
    blob = sealed(data)
    length = struct.unpack(">I", blob[8:12])[0]
    start, size = 12 + length, peer_box.PIECE + 16
    first, second, rest = blob[start:start + size], blob[start + size:start + 2 * size], blob[start + 2 * size:-64]

    def resign(body):
        return body + key(SENDER).sign(peer_box._signed(body))

    for body in (blob[:start] + second + first + rest, blob[:start] + first + rest):
        with pytest.raises(peer_box.BoxError):
            open_as(A, resign(body))


def test_envelope_and_limits():
    blob = peer_box.seal_envelope(b"m" * peer_box.ENVELOPE_PLAIN, key(SENDER), "w1", 3, A["id"], peer_tls.box_public(A))
    assert len(blob) <= peer_box.ENVELOPE_MOST
    plain, meta = peer_box.open_envelope(blob, peer_tls.public_key(SENDER), A["id"], peer_tls.box_key(A))
    assert len(plain) == peer_box.ENVELOPE_PLAIN and meta["id"] == "w1" and meta["seq"] == 3
    with pytest.raises(peer_box.BoxError):
        peer_box.seal_envelope(b"m" * (peer_box.ENVELOPE_PLAIN + 1), key(SENDER), "w1", 1, A["id"],
                               peer_tls.box_public(A))
    with pytest.raises(peer_box.BoxError):  # an envelope is not a package
        open_as(A, blob, None)
    for bad in (dict(seq=0), dict(who=()), dict(package="a\nb")):
        with pytest.raises(peer_box.BoxError):
            sealed(**bad)


def test_sequence_must_grow():
    assert peer_box.check_sequence(0, 1) == 1
    for seq in (1, 0, -3, True, "2"):
        with pytest.raises(peer_box.Replayed):
            peer_box.check_sequence(1, seq)
    assert peer_wire.is_id(SENDER["id"])
