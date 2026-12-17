"""The wire of the 에이전트 menu: codes, signatures, pairing proof, pinned TLS (design agent §6.2-§6.4, §6.7)."""
import ast
import http.server
import ssl
import threading
from pathlib import Path

import pytest

from askdb import peer_tls, peer_wire

CERT = "ab" * 32


@pytest.fixture(scope="module")
def ident():
    return peer_tls.new_identity(), peer_tls.new_identity()


def test_imports_are_stdlib_and_cryptography_only():
    tree = ast.parse(Path(peer_wire.__file__).read_text(encoding="utf-8"))
    names = {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    names |= {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert names <= {"base64", "hashlib", "hmac", "ipaddress", "secrets", "struct", "time", "collections",
                     "dataclasses", "cryptography"}


def test_identity_is_well_formed_and_ids_follow_keys(ident):
    a, b = ident
    assert peer_tls.well_formed(a) and a["id"] != b["id"]
    assert a["id"] == peer_wire.peer_id(peer_tls.public_key(a)) and peer_wire.is_id(a["id"])
    assert peer_wire.is_sha(peer_tls.cert_sha256(a))
    assert not peer_tls.well_formed({**a, "id": b["id"]})


def test_invite_round_trip_and_damage():
    found, code = peer_wire.make_invite(CERT, 8790, "pc-kim", ["192.168.0.7", "fd00::5", "10.0.0.2", "10.0.0.3"], 1_900_000_000)
    assert code.startswith("PC1-") and len(code) <= 200  # three IPs, one of them IPv6: the longest kind
    back = peer_wire.decode_invite(code.lower().replace("-", " - "))
    assert back == peer_wire.Invite(found.invite, found.secret, CERT, 8790, "pc-kim", ("192.168.0.7", "fd00::5", "10.0.0.2"), 1_900_000_000)
    body = code[4:]
    flipped = "PC1-" + ("A" if body[0] != "A" else "B") + body[1:]
    with pytest.raises(peer_wire.CodeError):
        peer_wire.decode_invite(flipped)
    with pytest.raises(peer_wire.CodeError):
        peer_wire.decode_invite("PA1-" + body)
    with pytest.raises(peer_wire.CodeError):
        peer_wire.decode_invite("PC1-!!!!")
    with pytest.raises(peer_wire.CodeError):
        peer_wire.make_invite(CERT, 8790, "x" * 64, [], 1)
    hub = peer_wire.make_invite(CERT, 8791, "hub", [], 5, prefix=peer_wire.HUB)[1]
    assert peer_wire.decode_invite(hub, peer_wire.HUB).port == 8791


def test_address_code_signed_by_the_paired_key_only(ident):
    a, b = ident
    code = peer_wire.make_address_code(peer_tls.sign_key(a), "pc-a", ["192.168.1.9"], 8795, now=1000)
    got = peer_wire.read_address_code(code, peer_tls.public_key(a), newer_than=999)
    assert (got.peer, got.ips, got.port, got.at) == (a["id"], ("192.168.1.9",), 8795, 1000)
    with pytest.raises(peer_wire.CodeError):
        peer_wire.read_address_code(code, peer_tls.public_key(b), 0)
    with pytest.raises(peer_wire.CodeError):
        peer_wire.read_address_code(code, peer_tls.public_key(a), newer_than=1000)


def test_request_signature_binds_everything(ident):
    a, b = ident
    key, pub, nonces = peer_tls.sign_key(a), peer_tls.public_key(a), peer_wire.NonceBook()
    head = peer_wire.sign_request(key, a["id"], "GET", "/p1/shares", "", b"", CERT, now=5000)
    peer_wire.check_request(pub, a["id"], head, "GET", "/p1/shares", "", b"", CERT, nonces, now=5010)
    with pytest.raises(peer_wire.Refused) as replay:
        peer_wire.check_request(pub, a["id"], head, "GET", "/p1/shares", "", b"", CERT, nonces, now=5011)
    assert replay.value.code == "unauthorized"
    for change in ({"path": "/p1/bye"}, {"body": b"x"}, {"cert": "cd" * 32}, {"query": "after=1"}, {"method": "POST"}):
        fresh = peer_wire.sign_request(key, a["id"], "GET", "/p1/shares", "", b"", CERT, now=5000)
        args = {"method": "GET", "path": "/p1/shares", "query": "", "body": b"", "cert": CERT, **change}
        with pytest.raises(peer_wire.Refused):
            peer_wire.check_request(pub, a["id"], fresh, args["method"], args["path"], args["query"], args["body"],
                                    args["cert"], peer_wire.NonceBook(), now=5000)
    other = peer_wire.sign_request(peer_tls.sign_key(b), a["id"], "GET", "/p1/shares", "", b"", CERT, now=5000)
    with pytest.raises(peer_wire.Refused):
        peer_wire.check_request(pub, a["id"], other, "GET", "/p1/shares", "", b"", CERT, peer_wire.NonceBook(), now=5000)
    late = peer_wire.sign_request(key, a["id"], "GET", "/p1/shares", "", b"", CERT, now=5000)
    with pytest.raises(peer_wire.Refused) as clock:
        peer_wire.check_request(pub, a["id"], late, "GET", "/p1/shares", "", b"", CERT, peer_wire.NonceBook(), now=5301)
    assert clock.value.code == "clock"
    with pytest.raises(peer_wire.Refused):
        peer_wire.check_request(pub, a["id"], {**late, "X-Peer-Sign": "x"}, "GET", "/p1/shares", "", b"", CERT,
                                peer_wire.NonceBook(), now=5000)


def test_answer_signature_binds_request_and_addresses(ident):
    a, _ = ident
    head = peer_wire.sign_answer(peer_tls.sign_key(a), 200, "n" * 32, b"{}", "pc-a 192.168.0.2", CERT, now=10)
    assert peer_wire.check_answer(peer_tls.public_key(a), head, 200, "n" * 32, b"{}", CERT, now=10) == "pc-a 192.168.0.2"
    for status, nonce, body, addr in ((403, "n" * 32, b"{}", None), (200, "m" * 32, b"{}", None),
                                      (200, "n" * 32, b"[]", None), (200, "n" * 32, b"{}", "evil 1.2.3.4")):
        changed = {**head, "X-Peer-Addresses": addr} if addr else head
        with pytest.raises(peer_wire.Refused):
            peer_wire.check_answer(peer_tls.public_key(a), changed, status, nonce, body, CERT, now=10)


def test_nonce_book_forgets_old_and_caps():
    book = peer_wire.NonceBook()
    book.note("p", "a" * 32, 0)
    assert not book.fresh("p", "a" * 32, 100) and book.fresh("p", "a" * 32, 601)
    for i in range(peer_wire.NONCE_MOST + 5):
        book.note("q", f"{i:032x}", 1000)
    assert len(book.seen["q"]) == peer_wire.NONCE_MOST


def test_pairing_proof_and_digits(ident):
    a, b = ident
    text = peer_wire.transcript("0" * 16, "n1", peer_tls.public_key(a), CERT, peer_tls.public_key(b), "cd" * 32)
    secret = b"s" * 16
    given = peer_wire.proof(secret, text)
    assert peer_wire.proof_ok(secret, text, given) and not peer_wire.proof_ok(b"t" * 16, text, given)
    assert not peer_wire.proof_ok(secret, text + b"x", given) and not peer_wire.proof_ok(secret, text, None)
    digits = peer_wire.confirm_digits(secret, text)
    assert len(digits) == 6 and digits.isdigit() and digits != peer_wire.confirm_digits(secret, text + b"x")
    ka, kb = peer_tls.public_key(a), peer_tls.public_key(b)
    assert peer_wire.key_digits(ka, kb) == peer_wire.key_digits(kb, ka)


def _serve(identity, folder: Path):
    cert, key = folder / "c.pem", folder / "k.pem"
    cert.write_text(identity["tls_cert"])
    key.write_text(identity["tls_key"])

    class Handler(http.server.BaseHTTPRequestHandler):
        hits = []

        def do_GET(self):
            Handler.hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.socket = peer_tls.server_context(cert, key).wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Handler


def test_loopback_tls_pins_before_sending(ident, tmp_path):
    a, b = ident
    server, handler = _serve(a, tmp_path)
    port = server.server_address[1]
    try:
        good = peer_tls.PinnedConnection("127.0.0.1", port, peer_tls.cert_sha256(a))
        good.request("GET", "/p1/hello")
        assert good.getresponse().read() == b"ok"
        good.close()
        bad = peer_tls.PinnedConnection("127.0.0.1", port, peer_tls.cert_sha256(b))
        with pytest.raises(peer_tls.CertChanged):
            bad.request("GET", "/p1/secret-path")
        assert "/p1/secret-path" not in handler.hits  # nothing was sent to the wrong PC
        peer_tls.probe("127.0.0.1", port, peer_tls.cert_sha256(a))
        with pytest.raises(peer_tls.CertChanged):
            peer_tls.probe("127.0.0.1", port, peer_tls.cert_sha256(b))
        import http.client
        plain = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        with pytest.raises((ConnectionError, http.client.HTTPException, OSError, ssl.SSLError)):
            plain.request("GET", "/p1/hello")
            plain.getresponse().read()
    finally:
        server.shutdown()
        server.server_close()


def test_addresses_header_round_trips_and_drops_what_cannot_stand_in_it():
    text = peer_wire.pack_addresses("pc-kim", ["10.0.0.1", "192.168.0.2"])
    assert text == "pc-kim,10.0.0.1,192.168.0.2"
    assert peer_wire.unpack_addresses(text) == ("pc-kim", ["10.0.0.1", "192.168.0.2"])
    assert peer_wire.pack_addresses("김씨 PC", ["10.0.0.1"]) == "10.0.0.1"
    assert peer_wire.unpack_addresses("") == ("", [])
