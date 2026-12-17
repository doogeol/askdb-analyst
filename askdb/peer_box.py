"""Sealing for the optional hub (design agent §13.3): a package or one boxed envelope that only its
recipients can open and nobody can change unnoticed. The hub holds these bytes and has no key.

Imports the standard library, `cryptography` and `peer_wire` only (a test reads the list): both sides of the
hub need it.

Layout: `magic · u32 header length · header JSON · pieces · Ed25519 signature`. A random 256-bit content key
encrypts the plaintext with AES-256-GCM in 1 MiB pieces; every piece is bound (associated data) to the
header, to its index and to being the last one, so pieces cannot be reordered, dropped or appended. The
content key is wrapped once per recipient: X25519 with a fresh key, HKDF-SHA256 bound to the recipient and
the package, AES-GCM. The sender's Ed25519 key signs everything, and `open_package` checks that signature
against the PINNED key before it reads anything else.

A hub can still replay an old package: the header carries a sequence number the sender only ever raises, and
`check_sequence` refuses one that does not grow.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import peer_wire

PACKAGE, ENVELOPE = "package", "envelope"
MAGIC = b"ASKBOX1\n"
PIECE = 1024 * 1024
TAG, SIG = 16, 64
HEADER_MOST = 256 * 1024
RECIPIENTS_MOST = 500
PACKAGE_MOST = 200 * 1024 * 1024  # plaintext; the hub's own quota is what it lets in
ENVELOPE_MOST = 64 * 1024  # bytes of a sealed envelope (§13.4)
ENVELOPE_PLAIN = 60_000  # what fits in it with its header
LABEL_MOST = 100  # a package id or message id


class BoxError(ValueError):
    """Bytes that do not hold: malformed, not for me, changed, or not from the pinned sender."""


class Replayed(BoxError):
    """A sequence number that does not grow: an old package or envelope again."""


def check_sequence(last: int, seq: int) -> int:
    """`seq` when it is newer than `last` (0 before the first), else `Replayed`. The caller keeps the
    result, per sender and share (packages) or per sender (envelopes)."""
    if type(seq) is not int or seq <= last:
        raise Replayed("이미 받았거나 더 오래된 것입니다.")
    return seq


def _keys_text(box_public: bytes, cert_sha256: str) -> bytes:
    return b"askdb-hub keys1\n" + box_public + b"\n" + cert_sha256.encode()


def sign_keys(key: Ed25519PrivateKey, box_public: bytes, cert_sha256: str) -> str:
    """A PC's word for its own box key and certificate, sent with the enrolment and handed on in the
    directory: a hub cannot swap either without `keys_ok` failing."""
    return peer_wire.b64(key.sign(_keys_text(box_public, cert_sha256)))


def keys_ok(public_key: bytes, box_public: bytes, cert_sha256: str, signature: str) -> bool:
    try:
        return peer_wire.verify_sig(public_key, peer_wire.unb64(signature, 64), _keys_text(box_public, cert_sha256))
    except (ValueError, TypeError, AttributeError):
        return False


def _label(value) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= LABEL_MOST or not value.isascii() or "\n" in value:
        raise BoxError("보낼 묶음의 번호가 올바르지 않습니다.")
    return value


def _raw_public(key: X25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _kek(shared: bytes, recipient: str, label: str, ephemeral: bytes, public: bytes) -> bytes:
    info = b"\n".join((b"askdb-box1 wrap", recipient.encode(), label.encode(), ephemeral, public))
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(shared)


def _wrap(content: bytes, recipient: str, public: bytes, label: str) -> dict:
    ephemeral = X25519PrivateKey.generate()
    eph = _raw_public(ephemeral)
    kek = _kek(ephemeral.exchange(X25519PublicKey.from_public_bytes(public)), recipient, label, eph, public)
    nonce = secrets.token_bytes(12)
    wrapped = AESGCM(kek).encrypt(nonce, content, f"{recipient}\n{label}".encode())
    return {"id": recipient, "eph": peer_wire.b64(eph), "nonce": peer_wire.b64(nonce), "key": peer_wire.b64(wrapped)}


def _signed(data) -> bytes:
    return b"askdb-box1 sign\n" + hashlib.sha256(data).digest()


def _aad(header_sha: bytes, index: int, last: bool) -> bytes:
    return header_sha + struct.pack(">IB", index, last)


def _nonce(base: bytes, index: int) -> bytes:
    return base + struct.pack(">I", index)


def _seal(kind: str, data, key: Ed25519PrivateKey, label: str, seq: int, recipients: dict, most: int) -> bytes:
    label = _label(label)
    if type(seq) is not int or not 0 < seq < 2 ** 53:
        raise BoxError("순번은 1 이상의 정수입니다.")
    if not recipients or len(recipients) > RECIPIENTS_MOST:
        raise BoxError("받을 PC가 없거나 너무 많습니다.")
    if not all(peer_wire.is_id(who) and len(public) == 32 for who, public in recipients.items()):
        raise BoxError("받을 PC의 키가 올바르지 않습니다.")
    data = memoryview(data)
    if len(data) > most:
        raise BoxError("보내기에 너무 큽니다.")
    content, base = secrets.token_bytes(32), secrets.token_bytes(8)
    pieces = max(1, (len(data) + PIECE - 1) // PIECE)
    header = json.dumps({
        "v": 1, "kind": kind, "sender": peer_wire.peer_id(peer_wire.public_raw(key)), "label": label, "seq": seq,
        "size": len(data), "pieces": pieces, "base": peer_wire.b64(base),
        "to": [_wrap(content, who, public, label) for who, public in recipients.items()],
    }, separators=(",", ":")).encode("ascii")
    if len(header) > HEADER_MOST:
        raise BoxError("받을 PC가 너무 많습니다.")
    out = bytearray(MAGIC + struct.pack(">I", len(header)) + header)
    cipher, header_sha = AESGCM(content), hashlib.sha256(header).digest()
    for index in range(pieces):
        piece = data[index * PIECE:(index + 1) * PIECE]
        out += cipher.encrypt(_nonce(base, index), piece, _aad(header_sha, index, index == pieces - 1))
    out += key.sign(_signed(out))
    return bytes(out)


def _open(kind: str, blob, sender_public: bytes, me: str, box_key: X25519PrivateKey,
          label: str | None, most: int) -> tuple[bytes, dict]:
    view = memoryview(blob)
    if len(view) < len(MAGIC) + 4 + SIG or len(view) > most + HEADER_MOST + (most // PIECE + 2) * TAG + 128:
        raise BoxError("받은 자료가 손상되었습니다.")
    body, signature = view[:-SIG], bytes(view[-SIG:])
    if not peer_wire.verify_sig(sender_public, signature, _signed(body)):
        raise BoxError("보낸 PC의 서명이 맞지 않습니다.")
    try:
        if bytes(body[:len(MAGIC)]) != MAGIC:
            raise BoxError("받은 자료의 형식이 아닙니다.")
        length = struct.unpack(">I", body[len(MAGIC):len(MAGIC) + 4])[0]
        start = len(MAGIC) + 4
        if not 0 < length <= min(HEADER_MOST, len(body) - start):
            raise BoxError("받은 자료가 손상되었습니다.")
        raw = bytes(body[start:start + length])
        header = json.loads(raw)
        size, pieces, seq = header["size"], header["pieces"], header["seq"]
        if (header["v"] != 1 or header["kind"] != kind or header["sender"] != peer_wire.peer_id(sender_public)
                or type(size) is not int or type(pieces) is not int or type(seq) is not int
                or not 0 <= size <= most or pieces != max(1, (size + PIECE - 1) // PIECE)
                or len(body) != start + length + size + pieces * TAG):
            raise BoxError("받은 자료가 손상되었습니다.")
        found = _label(header["label"])
        if label is not None and found != label:
            raise BoxError("받으려던 묶음이 아닙니다.")
        mine = next((entry for entry in header["to"] if entry["id"] == me), None)
        if mine is None:
            raise BoxError("이 PC에게 온 것이 아닙니다.")
        ephemeral = peer_wire.unb64(mine["eph"], 32)
        kek = _kek(box_key.exchange(X25519PublicKey.from_public_bytes(ephemeral)), me, found, ephemeral,
                   _raw_public(box_key))
        content = AESGCM(kek).decrypt(peer_wire.unb64(mine["nonce"], 12), peer_wire.unb64(mine["key"], 48),
                                      f"{me}\n{found}".encode())
        base = peer_wire.unb64(header["base"], 8)
        cipher, header_sha, at = AESGCM(content), hashlib.sha256(raw).digest(), start + length
        out = bytearray()
        for index in range(pieces):
            take = min(PIECE, size - index * PIECE) + TAG
            out += cipher.decrypt(_nonce(base, index), bytes(body[at:at + take]),
                                  _aad(header_sha, index, index == pieces - 1))
            at += take
    except (KeyError, TypeError, ValueError, struct.error, InvalidTag, RecursionError) as exc:
        if isinstance(exc, BoxError):
            raise
        raise BoxError("받은 자료가 손상되었습니다.") from None
    return bytes(out), {"sender": header["sender"], "id": found, "seq": seq}


def seal(data, key: Ed25519PrivateKey, package: str, seq: int, recipients: dict) -> bytes:
    """A sealed package. `recipients`: {PC id: its X25519 public key (32 bytes)}."""
    return _seal(PACKAGE, data, key, package, seq, recipients, PACKAGE_MOST)


def open_package(blob, sender_public: bytes, me: str, box_key: X25519PrivateKey,
                 package: str | None = None) -> tuple[bytes, dict]:
    """(plaintext, {"sender", "id", "seq"}) or `BoxError`. `sender_public` is the key pinned at pairing;
    `package`, when given, must be the id the package names itself."""
    return _open(PACKAGE, blob, sender_public, me, box_key, package, PACKAGE_MOST)


def seal_envelope(data, key: Ed25519PrivateKey, message: str, seq: int, recipient: str, box_public: bytes) -> bytes:
    """One boxed envelope for one PC, at most `ENVELOPE_MOST` bytes."""
    out = _seal(ENVELOPE, data, key, message, seq, {recipient: box_public}, ENVELOPE_PLAIN)
    if len(out) > ENVELOPE_MOST:
        raise BoxError("보내기에 너무 큽니다.")
    return out


def open_envelope(blob, sender_public: bytes, me: str, box_key: X25519PrivateKey) -> tuple[bytes, dict]:
    return _open(ENVELOPE, blob, sender_public, me, box_key, None, ENVELOPE_PLAIN)
