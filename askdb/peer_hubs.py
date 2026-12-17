"""This PC as a member of hubs (design agent §13.2, contract Phase 4): enrolment with a `PH1-` code, the state of
each membership, the directory and every signed `/h1/` request. The records are `hubs` of `peer.json`.

A hub is pinned twice: its certificate (from the code) before a byte is sent, and its signing key (learned with
the invite's proof) on every answer. What the directory says of another PC is believed only after that PC's own
signature over its box key and certificate holds (`checked`).
"""
from __future__ import annotations

import json
import time

from . import netaddr, peer, peer_transport

NAME, HOST_MOST = "name", 63
ANSWER_MOST = 201_000_000  # one package of the hub's own size limit and a little
DIRECTORY_MOST = 500
PENDING, ACTIVE, REFUSED = "pending", "active", "refused"
CLOSED = "이 중계 서버는 명단을 보여 주지 않습니다."
WORDS = {"unauthorized": "중계 서버가 이 PC를 받지 않습니다(거절되었거나 삭제되었습니다).",
         "blocked": "중계 서버에서 이 PC를 차단했습니다.", "pending": "아직 관리자의 승인을 기다리고 있습니다.",
         "conflict": "이미 등록된 PC입니다. 중계 서버 관리자에게 삭제를 부탁한 뒤 다시 넣으세요.",
         "busy": "승인을 기다리는 PC가 너무 많습니다.", "rate": "중계 서버가 잠시 요청을 제한합니다.",
         "quota": "중계 서버에 둘 수 있는 양을 넘었습니다.", "full": "중계 서버의 디스크에 남은 공간이 부족합니다.",
         "too_large": "중계 서버가 받기에 너무 큽니다.", "closed": CLOSED,
         "unknown_recipient": "받을 PC가 이 중계 서버에 없습니다.", "no_mailbox": "이 중계 서버는 보관함을 쓰지 않습니다.",
         "clock": peer_transport.TEXTS[peer_transport.CLOCK]}


class HubFailed(Exception):
    """The hub said no, or a code did not hold: a sentence for the screen, a status and a code."""

    def __init__(self, text: str, status: int = 400, code: str = "bad_request"):
        super().__init__(text)
        self.status, self.code = status, code


# --- the records ------------------------------------------------------------------------------------

def records() -> list[dict]:
    from . import peer_wire

    return [h for h in peer.settings()["hubs"] if isinstance(h, dict) and peer_wire.is_id(h.get("id"))
            and isinstance(h.get("public_key"), str) and isinstance(h.get("cert"), str)]


def find(hid: str) -> dict:
    found = next((h for h in records() if h["id"] == hid), None)
    if found is None:
        raise HubFailed("중계 서버를 찾을 수 없습니다.", 404, "not_found")
    return found


def active() -> list[dict]:
    return [h for h in records() if h.get("state") == ACTIVE]


def save(record: dict) -> None:
    with peer._lock:
        peer.save_settings({"hubs": [*[h for h in records() if h["id"] != record["id"]], record]})


def update(hid: str, **fields) -> dict | None:
    with peer._lock:
        found = next((h for h in records() if h["id"] == hid), None)
        if found is None:
            return None
        found.update(fields)
        save(found)
        return found


def remove(hid: str) -> None:
    with peer._lock:
        peer.save_settings({"hubs": [h for h in records() if h["id"] != hid]})


def view(hub: dict) -> dict:
    state = hub.get("state", PENDING)
    return {"id": hub["id"], "host": hub.get("host") or next(iter(hub.get("addresses") or []), ""),
            "port": hub.get("port"), "state": "error" if hub.get("error") and state != REFUSED else state,
            "last_ok": hub.get("last_ok"), "error": hub.get("error") or None, "digits": hub.get("digits", "")}


def checked(entry, me: str) -> dict | None:
    """A directory line that holds (design §13.2), else None. Addresses outside the private and Tailscale
    ranges are dropped."""
    from . import peer_box, peer_wire

    try:
        public = peer_wire.unb64(entry["public_key"], 32)
        box = peer_wire.unb64(entry["box_key"], 32)
        cert, who = entry["cert_sha256"], entry["id"]
        if who != peer_wire.peer_id(public) or who == me or not peer_wire.is_sha(cert) \
                or not peer_box.keys_ok(public, box, cert, entry["keys_sig"]):
            return None
        ips = [ip for ip in entry.get("addresses", [])[:peer_wire.ADDRESSES_MOST]
               if isinstance(ip, str) and netaddr.kind_of(ip) in ("lan", "tailscale")]
        host = entry.get("host") or ""
        host = netaddr.clean_host(host) if isinstance(host, str) and host else ""
        port = entry.get("port")
        seen = entry.get("last_seen")
        return {"id": who, "name": peer.clean_name(entry.get("name"), "이름 없는 PC"), "public_key": entry["public_key"],
                "box_key": entry["box_key"], "cert_sha256": cert, "host": host, "addresses": ips,
                "port": port if type(port) is int and 0 < port < 65536 else 0,
                "last_seen": seen if type(seen) in (int, float) else 0}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


# --- the requests ------------------------------------------------------------------------------------

class HubClient:
    def __init__(self, transport=None, identity=None, now=time.time):
        self.transport = transport or peer_transport.DirectTls(most=ANSWER_MOST)
        self._identity, self.now = identity, now

    def identity(self) -> dict:
        return self._identity() if self._identity else peer.identity(create=True)

    async def send(self, hub: dict, method: str, path: str, query: str = "", body: bytes = b"",
                   headers: dict | None = None, sign: bool = True, key: bytes | None = None):
        """(status, bytes) of an answer whose signature holds. Raises `peer_transport.Failed` (no answer, or one
        that cannot be believed)."""
        from . import peer_tls, peer_wire

        record = {"cert_sha256": hub["cert"], "host": hub.get("host"), "addresses": hub.get("addresses"),
                  "port": hub.get("port")}
        sent = dict(headers or {})
        if sign:
            mine = self.identity()
            sent.update(peer_wire.sign_request(peer_tls.sign_key(mine), mine["id"], method, path, query, body,
                                               hub["cert"], self.now()))
        else:
            sent.setdefault("X-Peer-Nonce", peer_wire.new_nonce())
        reply = await self.transport.send(record, peer_transport.Envelope(method, path, query, sent, body))
        try:
            public = key or peer_wire.unb64(hub["public_key"], 32)
            peer_wire.check_answer(public, reply.headers, reply.status, sent["X-Peer-Nonce"], reply.body, hub["cert"],
                                   self.now())
        except peer_wire.Refused as exc:
            stage = peer_transport.CLOCK if exc.code == "clock" else peer_transport.SIGNATURE
            raise peer_transport.Failed(stage) from None
        except (KeyError, ValueError, TypeError):
            raise peer_transport.Failed(peer_transport.SIGNATURE) from None
        return reply.status, reply.body

    async def call(self, hub: dict, method: str, path: str, query: str = "", body=None, raw: bytes | None = None,
                   **more) -> dict:
        """A JSON answer; a refusal is `HubFailed` with the hub's own code."""
        data = raw if raw is not None else b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
        status, found = await self.send(hub, method, path, query, data, **more)
        try:
            out = json.loads(found or b"{}")
            assert isinstance(out, dict)
        except (ValueError, AssertionError, RecursionError):
            raise peer_transport.Failed(peer_transport.SIGNATURE, text="중계 서버의 답을 읽을 수 없습니다.") from None
        if status != 200:
            raise self.refusal(status, out)
        return out

    @staticmethod
    def refusal(status: int, out: dict) -> HubFailed:
        code = str(out.get("code") or "")[:40]
        return HubFailed(WORDS.get(code, "중계 서버가 요청을 받지 않았습니다."), 409 if status >= 400 else status, code)

    async def download(self, hub: dict, path: str, query: str) -> bytes:
        status, data = await self.send(hub, "GET", path, query)
        if status != 200:
            try:
                out = json.loads(data)
                assert isinstance(out, dict)
            except (ValueError, AssertionError, RecursionError):
                out = {}
            raise self.refusal(status, out)
        return data

    # --- membership --------------------------------------------------------------------------------

    async def enrol(self, code: str, back: dict | None) -> dict:
        """§13.2: the proof of a hub code; the membership waits for the administrator."""
        from . import peer_box, peer_tls, peer_wire

        try:
            invite = peer_wire.decode_invite(code, peer_wire.HUB)
        except peer_wire.CodeError as exc:
            raise HubFailed(str(exc), 400, "code") from None
        if invite.expires <= self.now():
            raise HubFailed("허브 코드의 기한이 지났습니다. 새 코드를 받으세요.", 400, "expired")
        hub = {"cert": invite.cert, "host": invite.host, "addresses": list(invite.ips), "port": invite.port}
        hello = await self._hello(hub, invite.invite)
        try:
            public = peer_wire.unb64(hello["public_key"], 32)
            assert hello["id"] == peer_wire.peer_id(public)
        except (KeyError, ValueError, TypeError, AssertionError):
            raise HubFailed("허브 코드를 더 쓸 수 없습니다. 새 코드를 받으세요.", 409, "used") from None
        mine = self.identity()
        my_key, my_box, my_cert = (peer_tls.public_key(mine), peer_tls.box_public(mine), peer_tls.cert_sha256(mine))
        nonce = peer_wire.new_nonce()
        text = peer_wire.transcript(invite.invite, nonce, public, invite.cert, my_key, my_cert, my_box)
        back = back or {}
        body = {"invite": invite.invite, "nonce": nonce, "name": peer.settings()["name"],
                "public_key": peer_wire.b64(my_key), "box_key": peer_wire.b64(my_box), "cert_sha256": my_cert,
                "keys_sig": peer_box.sign_keys(peer_tls.sign_key(mine), my_box, my_cert),
                "proof": peer_wire.proof(invite.secret, text), "host": back.get("host", ""),
                "ips": back.get("ips", []), "port": back.get("port", 0)}
        found = await self.call({**hub, "public_key": hello["public_key"]}, "POST", "/h1/enrol", body=body,
                                headers={"X-Peer-Nonce": nonce}, sign=False, key=public)
        if found.get("cert_sha256") != invite.cert or found.get("id") != hello["id"]:
            raise HubFailed("중계 서버의 답이 코드와 맞지 않습니다.", 409, "signature")
        record = {**hub, "id": hello["id"], "public_key": hello["public_key"],
                  "state": ACTIVE if found.get("state") == ACTIVE else PENDING,
                  "digits": peer_wire.confirm_digits(invite.secret, text), "last_ok": self._stamp(), "error": "",
                  "told": back}
        save(record)
        peer.audit("hub.enrol", name=record["host"])
        return record

    async def _hello(self, hub: dict, invite: str) -> dict:
        """The one answer whose key is inside it: the certificate is pinned, the answer signed by the key it names."""
        from . import peer_wire

        nonce = peer_wire.new_nonce()
        record = {"cert_sha256": hub["cert"], **{k: hub[k] for k in ("host", "addresses", "port")}}
        reply = await self.transport.send(record, peer_transport.Envelope(
            "GET", "/h1/hello", f"invite={invite}", {"X-Peer-Nonce": nonce}))
        try:
            data = json.loads(reply.body)
            key = peer_wire.unb64(data["public_key"], 32) if "public_key" in data else None
            if reply.status == 200 and key is not None:
                peer_wire.check_answer(key, reply.headers, reply.status, nonce, reply.body, hub["cert"], self.now())
        except peer_wire.Refused as exc:
            stage = peer_transport.CLOCK if exc.code == "clock" else peer_transport.SIGNATURE
            raise peer_transport.Failed(stage) from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise peer_transport.Failed(peer_transport.SIGNATURE) from None
        if reply.status != 200:
            raise HubFailed("중계 서버가 지금은 받지 않습니다. 잠시 뒤에 다시 하세요.", 409, "rate")
        return data

    def _stamp(self) -> str:
        import datetime as dt

        return dt.datetime.fromtimestamp(self.now()).astimezone().isoformat(timespec="seconds")

    async def refresh(self, hub: dict, back: dict | None = None) -> dict:
        """`GET /h1/me` and, when this PC's addresses changed, `PUT /h1/me`; the record as it now is."""
        try:
            found = await self.call(hub, "GET", "/h1/me")
            state = found.get("state") if found.get("state") in (PENDING, ACTIVE) else REFUSED
            fields = {"state": state, "error": "", "last_ok": self._stamp()}
            if state == ACTIVE and back is not None and back != hub.get("told"):
                await self.call(hub, "PUT", "/h1/me", body={"name": peer.settings()["name"], **back})
                fields["told"] = back
        except HubFailed as exc:
            refused = exc.code in ("unauthorized", "blocked")
            fields = {"state": REFUSED if refused else hub.get("state", PENDING), "error": str(exc)}
        except peer_transport.Failed as exc:
            fields = {"error": exc.text}
        return update(hub["id"], **fields) or {**hub, **fields}

    async def leave(self, hid: str) -> None:
        hub = find(hid)
        if hub.get("state") != REFUSED:
            try:
                await self.call(hub, "POST", "/h1/leave")
            except (HubFailed, peer_transport.Failed):
                pass  # gone here either way; the hub's administrator can remove the rest
        remove(hid)
        peer.audit("hub.leave", name=hub.get("host") or "")

    async def directory(self, hub: dict) -> list[dict]:
        """The other members whose signed keys hold."""
        found = await self.call(hub, "GET", "/h1/members")
        me = self.identity()["id"]
        lines = found.get("members") if isinstance(found.get("members"), list) else []
        return [e for e in (checked(m, me) for m in lines[:DIRECTORY_MOST]) if e]

    async def member(self, hub: dict, who: str) -> dict | None:
        """One member by id (also with a closed directory), checked; None when it is not there."""
        found = await self.call(hub, "GET", "/h1/members", f"id={who}")
        lines = found.get("members") if isinstance(found.get("members"), list) else []
        entry = checked(lines[0], self.identity()["id"]) if lines else None
        return entry if entry and entry["id"] == who else None
