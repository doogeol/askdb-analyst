"""Keys, the self-signed certificate and pinned TLS (design agent §6.2). Standard library + `cryptography`.

The listener presents a self-signed ECDSA P-256 certificate (CN = the PC id). A caller never trusts a name,
an address or a CA: it connects with verification off, then compares the SHA-256 of the certificate it got
with the pinned one (`hmac.compare_digest`) BEFORE writing a single byte of the request, and closes the socket
on a mismatch (`CertChanged`).
"""
import datetime as dt
import hashlib
import hmac
import http.client
import socket
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.x509.oid import NameOID

from . import peer_wire

YEARS = 10
TIMEOUT = 3.0  # seconds to connect to one address (§6.3 step 1)
READ_TIMEOUT = 30.0  # a slow or silent answer is given up (§6.5)


class CertChanged(Exception):
    """The PC that answered is not the pinned one (상대 PC의 인증서가 바뀌었습니다)."""


def _raw_private(key) -> bytes:
    return key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())


def new_identity(name: str = "") -> dict:
    """A fresh identity: Ed25519 signing key, X25519 box key, ECDSA P-256 TLS key and a 10-year certificate.
    The dict is what `peer/identity.json` holds (secret: 0600, never in a backup)."""
    sign = Ed25519PrivateKey.generate()
    box = X25519PrivateKey.generate()
    me = peer_wire.peer_id(peer_wire.public_raw(sign))
    tls_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, me)])
    now = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(tls_key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=365 * YEARS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(tls_key, hashes.SHA256()))
    return {"version": 1, "id": me,
            "sign_key": peer_wire.b64(_raw_private(sign)),
            "box_key": peer_wire.b64(_raw_private(box)),
            "tls_key": tls_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()).decode("ascii"),
            "tls_cert": cert.public_bytes(serialization.Encoding.PEM).decode("ascii")}


def sign_key(identity: dict) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(peer_wire.unb64(identity["sign_key"], 32))


def box_key(identity: dict) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(peer_wire.unb64(identity["box_key"], 32))


def public_key(identity: dict) -> bytes:
    return peer_wire.public_raw(sign_key(identity))


def box_public(identity: dict) -> bytes:
    return box_key(identity).public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def cert_sha256(identity_or_pem) -> str:
    """SHA-256 (hex) of the DER certificate: what an invite carries and a caller pins."""
    pem = identity_or_pem["tls_cert"] if isinstance(identity_or_pem, dict) else identity_or_pem
    der = x509.load_pem_x509_certificate(pem.encode("ascii")).public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest()


def well_formed(identity) -> bool:
    try:
        return (isinstance(identity, dict) and identity.get("version") == 1
                and identity["id"] == peer_wire.peer_id(public_key(identity))
                and bool(box_public(identity)) and len(cert_sha256(identity)) == 64
                and serialization.load_pem_private_key(identity["tls_key"].encode("ascii"), None) is not None)
    except (KeyError, TypeError, ValueError):
        return False


def server_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    """TLS 1.2+ with this PC's certificate. The files are written 0600 next to `identity.json` by `peer`."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert_file), str(key_file))
    return context


def client_context() -> ssl.SSLContext:
    """No CA, no name check: the pin is checked by hand right after the handshake."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def pin_ok(sock: ssl.SSLSocket, pinned: str) -> bool:
    der = sock.getpeercert(binary_form=True)
    return bool(der) and peer_wire.is_sha(pinned) and hmac.compare_digest(hashlib.sha256(der).hexdigest(), pinned)


class PinnedConnection(http.client.HTTPSConnection):
    """An HTTPS connection that refuses, before sending anything, a listener whose certificate is not `pinned`."""

    def __init__(self, host: str, port: int, pinned: str, timeout: float = TIMEOUT):
        super().__init__(host, port, timeout=timeout, context=client_context())
        self.pinned = pinned

    def connect(self) -> None:
        super().connect()
        if not pin_ok(self.sock, self.pinned):
            self.sock.close()
            self.sock = None
            raise CertChanged("상대 PC의 인증서가 바뀌었습니다.")
        self.sock.settimeout(READ_TIMEOUT)


def probe(host: str, port: int, pinned: str, timeout: float = TIMEOUT) -> None:
    """Connect, handshake and check the pin, then close; raises `OSError`/`CertChanged` naming the stage."""
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with client_context().wrap_socket(raw) as sock:
            if not pin_ok(sock, pinned):
                raise CertChanged("상대 PC의 인증서가 바뀌었습니다.")
