"""What travels between two PCs (design agent §6.2–§6.4, §6.7, §13): codes, signatures, proofs, limits.

Imports the standard library and `cryptography` only (a test reads the import list): `peer_server`, the hub and
the transports build on it, and none of them may reach the rest of askdb through it.

Nothing here trusts an address or a name: a PC is its Ed25519 key (its id is the first 16 hex of the key's
SHA-256) and its TLS certificate's SHA-256, which the caller pins before sending a byte.
"""
import base64
import hashlib
import hmac
import ipaddress
import secrets
import struct
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PROTO = 1
PREFIX = "/p1"
SKEW = 300  # seconds a signed request may be off
NONCE_KEEP, NONCE_MOST = 600, 10_000  # seconds and count of nonces remembered per peer
HOST_MOST, IPS_MOST = 63, 3  # in an invite; an address code carries up to 8 IPs
ADDRESSES_MOST = 8
JSON_MOST = 64 * 1024  # a JSON body after pairing
PAIR_MOST = 4 * 1024  # a body before pairing (hello, pair)
INVITE, ADDRESS, HUB = "PC1-", "PA1-", "PH1-"
CHECK = 4  # bytes of SHA-256 appended to a code as its checksum
ID = 16  # hex characters of a PC id
HEX64 = frozenset("0123456789abcdef")

# The signed lines (§6.4). A request is bound to the listener that receives it (its certificate hash); an
# answer is bound to the request it answers (its nonce) and carries the publisher's addresses.
REQUEST_TAG, ANSWER_TAG = "p1", "p1r"


class CodeError(ValueError):
    """A pasted code that is not one: the message is a sentence for the screen."""


class Refused(Exception):
    """A signed request or answer that does not hold; `code` is `unauthorized` or `clock`. A publisher's
    other refusals carry their word the same way, with `status` when the word's usual one does not fit and
    `extra` for more keys of the answer."""

    def __init__(self, code: str, status: int = 0, extra: dict | None = None):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra or {}


# --- keys ---------------------------------------------------------------------------------------------------

def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str, size: int | None = None) -> bytes:
    """Strict URL-safe base64 without padding; `size` the exact length expected."""
    if not isinstance(text, str) or len(text) > 8192 or not text.isascii():
        raise ValueError("bad base64")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64(raw) != text or (size is not None and len(raw) != size):
        raise ValueError("bad base64")
    return raw


def peer_id(public_key: bytes) -> str:
    """The id of a PC: first 16 hex of SHA-256 of its raw Ed25519 public key."""
    return hashlib.sha256(public_key).hexdigest()[:ID]


def is_id(text) -> bool:
    return isinstance(text, str) and len(text) == ID and set(text) <= HEX64


def is_sha(text) -> bool:
    return isinstance(text, str) and len(text) == 64 and set(text) <= HEX64


def public_raw(key: Ed25519PrivateKey) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def load_public(raw: bytes) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(raw)


def verify_sig(public_key: bytes, signature: bytes, data: bytes) -> bool:
    try:
        load_public(public_key).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


# --- signing requests and answers (§6.4) -------------------------------------------------------------------

def body_sha(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def request_text(method: str, path: str, query: str, at: int, nonce: str, body: bytes, server_cert: str) -> bytes:
    return "\n".join((REQUEST_TAG, method.upper(), path, query, str(at), nonce, body_sha(body), server_cert)).encode()


def answer_text(status: int, request_nonce: str, at: int, nonce: str, body: bytes, addresses: str,
                server_cert: str) -> bytes:
    return "\n".join((ANSWER_TAG, str(status), request_nonce, str(at), nonce, body_sha(body),
                      hashlib.sha256(addresses.encode()).hexdigest(), server_cert)).encode()


def new_nonce() -> str:
    return secrets.token_hex(16)


def sign_request(key: Ed25519PrivateKey, me: str, method: str, path: str, query: str, body: bytes,
                 server_cert: str, now: float | None = None) -> dict:
    """The four headers of a signed request."""
    at, nonce = int(time.time() if now is None else now), new_nonce()
    signature = key.sign(request_text(method, path, query, at, nonce, body, server_cert))
    return {"X-Peer-Id": me, "X-Peer-Time": str(at), "X-Peer-Nonce": nonce, "X-Peer-Sign": b64(signature)}


def sign_answer(key: Ed25519PrivateKey, status: int, request_nonce: str, body: bytes, addresses: str,
                server_cert: str, now: float | None = None) -> dict:
    at, nonce = int(time.time() if now is None else now), new_nonce()
    signature = key.sign(answer_text(status, request_nonce, at, nonce, body, addresses, server_cert))
    return {"X-Peer-Time": str(at), "X-Peer-Nonce": nonce, "X-Peer-Sign": b64(signature),
            "X-Peer-Addresses": addresses}


def header(headers, name: str) -> str:
    """A header from a dict or a Starlette `Headers`, case-insensitively; '' when absent."""
    value = headers.get(name) if hasattr(headers, "get") else None
    if value is None and isinstance(headers, dict):
        value = next((v for k, v in headers.items() if k.lower() == name.lower()), None)
    return value if isinstance(value, str) else ""


def _fields(headers) -> tuple[int, str, bytes]:
    at, nonce, signature = header(headers, "X-Peer-Time"), header(headers, "X-Peer-Nonce"), header(headers, "X-Peer-Sign")
    if not (at.isdigit() and len(at) <= 12 and len(nonce) == 32 and set(nonce) <= HEX64):
        raise Refused("unauthorized")
    try:
        return int(at), nonce, unb64(signature, 64)
    except ValueError:
        raise Refused("unauthorized") from None


@dataclass
class NonceBook:
    """Nonces seen per peer for `NONCE_KEEP` seconds, at most `NONCE_MOST` each (oldest forgotten first; a
    forgotten nonce is older than the time window allows anyway once the book is full of newer ones)."""
    seen: dict = field(default_factory=dict)

    def fresh(self, peer: str, nonce: str, now: float) -> bool:
        book = self.seen.get(peer)
        if book is None:
            return True
        while book and next(iter(book.values())) < now - NONCE_KEEP:
            book.popitem(last=False)
        return nonce not in book

    def note(self, peer: str, nonce: str, now: float) -> None:
        book = self.seen.setdefault(peer, OrderedDict())
        book[nonce] = now
        while len(book) > NONCE_MOST:
            book.popitem(last=False)


def check_request(public_key: bytes, peer: str, headers, method: str, path: str, query: str, body: bytes,
                  server_cert: str, nonces: NonceBook, now: float | None = None) -> None:
    """Raises `Refused` unless the request is signed by `public_key`, fresh and not replayed (§6.4 order:
    time window, nonce, signature; the nonce is remembered only once the signature holds)."""
    now = time.time() if now is None else now
    at, nonce, signature = _fields(headers)
    if abs(now - at) > SKEW:
        raise Refused("clock")
    if not nonces.fresh(peer, nonce, now):
        raise Refused("unauthorized")
    if not verify_sig(public_key, signature, request_text(method, path, query, at, nonce, body, server_cert)):
        raise Refused("unauthorized")
    nonces.note(peer, nonce, now)


def check_answer(public_key: bytes, headers, status: int, request_nonce: str, body: bytes, server_cert: str,
                 now: float | None = None) -> str:
    """Raises `Refused` unless the answer is the publisher's to this very request; returns its addresses."""
    now = time.time() if now is None else now
    at, nonce, signature = _fields(headers)
    if abs(now - at) > SKEW:
        raise Refused("clock")
    addresses = header(headers, "X-Peer-Addresses")
    if len(addresses) > 2048 or not verify_sig(public_key, signature, answer_text(
            status, request_nonce, at, nonce, body, addresses, server_cert)):
        raise Refused("unauthorized")
    return addresses


def pack_addresses(host: str, ips) -> str:
    """The text of `X-Peer-Addresses`: the host name (if it can stand in a header) and then the IPs, comma
    separated, in the order to try them."""
    name = (host or "").strip()
    names = [name] if name.isascii() and name.isprintable() and name and "," not in name and " " not in name else []
    return ",".join(names + list(ips)[:ADDRESSES_MOST])[:2048]


def unpack_addresses(text: str) -> tuple[str, list[str]]:
    """(host, ips) of `pack_addresses`; what is neither is left out."""
    host, ips = "", []
    for part in str(text or "")[:2048].split(","):
        try:
            ips.append(str(ipaddress.ip_address(part)))
        except ValueError:
            if part and not host and len(part) <= HOST_MOST:
                host = part
    return host, ips[:ADDRESSES_MOST]


# --- codes: invite, new address, hub (§6.3, §6.7, §13.2) ----------------------------------------------------

def _host(text: str) -> bytes:
    raw = (text or "").strip().encode("utf-8")
    if len(raw) > HOST_MOST or any(c < 0x21 for c in raw):
        raise CodeError("PC 이름이 너무 길거나 쓸 수 없는 글자가 있습니다.")
    return raw


def _pack_ips(ips: list[str], most: int) -> bytes:
    out = []
    for text in list(ips)[:most]:
        ip = ipaddress.ip_address(text)
        out.append(bytes([ip.version]) + ip.packed)
    return bytes([len(out)]) + b"".join(out)


def _unpack_ips(data: bytes, at: int, most: int) -> tuple[list[str], int]:
    count, at = data[at], at + 1
    if count > most:
        raise CodeError("주소가 너무 많습니다.")
    found = []
    for _ in range(count):
        version, at = data[at], at + 1
        size = {4: 4, 6: 16}.get(version)
        if size is None or at + size > len(data):
            raise CodeError("코드가 손상되었습니다.")
        found.append(str(ipaddress.ip_address(data[at:at + size])))
        at += size
    return found, at


def _armour(prefix: str, payload: bytes) -> str:
    body = payload + hashlib.sha256(payload).digest()[:CHECK]
    text = base64.b32encode(body).decode("ascii").rstrip("=")
    return prefix + "-".join(text[i:i + 5] for i in range(0, len(text), 5))


def _unarmour(prefix: str, code: str) -> bytes:
    if not isinstance(code, str) or len(code) > 1200:
        raise CodeError("코드가 아닙니다.")
    text = "".join(code.split()).upper()
    if not text.startswith(prefix):
        raise CodeError({INVITE: "초대 코드는 PC1- 로 시작합니다.", ADDRESS: "새 주소 코드는 PA1- 로 시작합니다.",
                         HUB: "허브 코드는 PH1- 로 시작합니다."}[prefix])
    text = text[len(prefix):].replace("-", "")
    try:
        body = base64.b32decode(text + "=" * (-len(text) % 8))
    except (ValueError, base64.binascii.Error):
        raise CodeError("코드에 쓸 수 없는 글자가 있습니다. 받은 그대로 붙여 넣으세요.") from None
    payload, check = body[:-CHECK], body[-CHECK:]
    if len(body) <= CHECK or not hmac.compare_digest(hashlib.sha256(payload).digest()[:CHECK], check):
        raise CodeError("코드가 손상되었습니다. 받은 그대로 다시 붙여 넣으세요.")
    return payload


@dataclass(frozen=True)
class Invite:
    """A one-use pairing code (§6.3), or a hub code (§13.2, same layout under `PH1-`)."""
    invite: str  # 16 hex
    secret: bytes  # 16 bytes
    cert: str  # SHA-256 hex of the listener's certificate
    port: int
    host: str
    ips: tuple
    expires: int  # unix seconds


def make_invite(cert: str, port: int, host: str, ips: list[str], expires: int, prefix: str = INVITE,
                invite: str | None = None, secret: bytes | None = None) -> tuple[Invite, str]:
    """A new invite and its text. The caller stores only a hash of the secret."""
    found = Invite(invite or secrets.token_hex(8), secret or secrets.token_bytes(16), cert, int(port),
                   (host or "").strip(), tuple(ips[:IPS_MOST]), int(expires))
    return found, encode_invite(found, prefix)


def encode_invite(found: Invite, prefix: str = INVITE) -> str:
    if not (is_sha(found.cert) and len(found.invite) == 16 and len(found.secret) == 16 and 0 < found.port < 65536):
        raise CodeError("초대 코드를 만들 수 없습니다.")
    host = _host(found.host)
    payload = (bytes([PROTO]) + bytes.fromhex(found.invite) + found.secret + bytes.fromhex(found.cert)
               + struct.pack(">HI", found.port, found.expires) + bytes([len(host)]) + host
               + _pack_ips(list(found.ips), IPS_MOST))
    return _armour(prefix, payload)


def decode_invite(code: str, prefix: str = INVITE) -> Invite:
    data = _unarmour(prefix, code)
    try:
        if data[0] != PROTO:
            raise CodeError("두 PC의 askdb 버전이 맞지 않습니다.")
        at = 1 + 8 + 16 + 32
        port, expires = struct.unpack(">HI", data[at:at + 6])
        at += 6
        size = data[at]
        host = data[at + 1:at + 1 + size].decode("utf-8")
        at += 1 + size
        ips, at = _unpack_ips(data, at, IPS_MOST)
    except (IndexError, struct.error, UnicodeDecodeError, ValueError) as exc:
        if isinstance(exc, CodeError):
            raise
        raise CodeError("코드가 손상되었습니다.") from None
    if at != len(data) or not port or len(host.encode()) > HOST_MOST:
        raise CodeError("코드가 손상되었습니다.")
    return Invite(data[1:9].hex(), data[9:25], data[25:57].hex(), port, host, tuple(ips), expires)


@dataclass(frozen=True)
class Addresses:
    """A new-address code (§6.7): who (PC id), where, when; signed by that PC's identity key."""
    peer: str
    host: str
    ips: tuple
    port: int
    at: int


def _address_payload(found: Addresses) -> bytes:
    host = _host(found.host)
    return (bytes([PROTO]) + bytes.fromhex(found.peer) + struct.pack(">HQ", found.port, found.at)
            + bytes([len(host)]) + host + _pack_ips(list(found.ips), ADDRESSES_MOST))


def make_address_code(key: Ed25519PrivateKey, host: str, ips: list[str], port: int, now: float | None = None) -> str:
    found = Addresses(peer_id(public_raw(key)), (host or "").strip(), tuple(ips[:ADDRESSES_MOST]), int(port),
                      int(time.time() if now is None else now))
    payload = _address_payload(found)
    return _armour(ADDRESS, payload + key.sign(payload))


def read_address_code(code: str, public_key: bytes, newer_than: int) -> Addresses:
    """The addresses, if signed by `public_key` and newer than `newer_than`; else `CodeError`."""
    data = _unarmour(ADDRESS, code)
    payload, signature = data[:-64], data[-64:]
    if len(data) < 64 + 20 or not verify_sig(public_key, signature, payload):
        raise CodeError("이 구독의 PC가 만든 코드가 아닙니다.")
    try:
        peer = payload[1:9].hex()
        port, at = struct.unpack(">HQ", payload[9:19])
        size = payload[19]
        host = payload[20:20 + size].decode("utf-8")
        ips, end = _unpack_ips(payload, 20 + size, ADDRESSES_MOST)
    except (IndexError, struct.error, UnicodeDecodeError, ValueError):
        raise CodeError("코드가 손상되었습니다.") from None
    if payload[0] != PROTO or end != len(payload) or peer != peer_id(public_key) or not port:
        raise CodeError("코드가 손상되었습니다.")
    if at <= newer_than:
        raise CodeError("이미 받은 주소보다 오래된 코드입니다.")
    return Addresses(peer, host, tuple(ips), port, at)


# --- pairing proof and the 확인 숫자 (§6.3) -----------------------------------------------------------------

def transcript(invite: str, nonce: str, publisher_key: bytes, publisher_cert: str, subscriber_key: bytes,
               subscriber_cert: str, subscriber_box: bytes = b"") -> bytes:
    """Both keys, both certificate hashes, the invite id and the nonce, in a fixed order."""
    return b"\n".join((b"pair1", invite.encode(), nonce.encode(), publisher_key, publisher_cert.encode(),
                       subscriber_key, subscriber_cert.encode(), subscriber_box))


def proof(secret: bytes, text: bytes) -> str:
    return hmac.new(secret, text, hashlib.sha256).hexdigest()


def proof_ok(secret: bytes, text: bytes, given: str) -> bool:
    return isinstance(given, str) and hmac.compare_digest(proof(secret, text), given)


def confirm_digits(secret: bytes, text: bytes) -> str:
    """Six digits both screens show; a person compares them (§6.3 step 3)."""
    number = int.from_bytes(hashlib.sha256(b"digits\n" + secret + b"\n" + text).digest()[:8], "big")
    return f"{number % 1_000_000:06d}"


def key_digits(key_a: bytes, key_b: bytes) -> str:
    """Six digits from two public keys alone (hub directory pairing, §13.2): the same on both screens."""
    low, high = sorted((key_a, key_b))
    number = int.from_bytes(hashlib.sha256(b"keys\n" + low + b"\n" + high).digest()[:8], "big")
    return f"{number % 1_000_000:06d}"


def secret_hash(secret: bytes) -> str:
    """What an invite store keeps of the secret."""
    return hashlib.sha256(b"invite\n" + secret).hexdigest()
