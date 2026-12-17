"""The hub as a second transport for what may wait in a box (design agent §13.3, contract Phase 4): address
notices, `bye`, proposals, level-4 writes and their answers, and a pairing asked through the directory.

An envelope is the §6.5 request or answer, signed above the transport exactly as for `DirectTls`, then sealed
(`peer_box.seal_envelope`) to the receiver's box key and put in its box. The receiver opens it with the PINNED
sender key, takes it only when the sender's sequence number grew, and handles it with the same `PeerPort`
method the direct listener calls. The hub sees sizes and times, never what is in it.

A boxed request may wait for days, so its signature is checked at its own time, at most `AGE` old; the sequence
number is what stops a repeat.
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import threading
import time
import traceback

from . import account, peer, peer_hubs, peer_join, peer_transport

FILE = "mailbox.json"
BOXED = ("addresses_changed", "bye", "proposal", "proposal_state", "put_item")
SHARING_ONLY = ("proposal", "proposal_state", "put_item")  # served only while 공유 is on
AGE = 30 * 86400
ONLINE = 150  # seconds since a PC was last seen for its answer to be worth waiting for
WAIT, STEP = 40, 2
SENT_MOST, PAGES_MOST = 500, 20
QUEUED = "중계 서버에 맡겼습니다. 상대 PC가 켜지면 전달됩니다."
TOO_BIG = "중계 서버로 보내기에는 너무 큽니다. 상대 PC가 켜져 있을 때 직접 보냅니다."
NOT_THERE = "중계 서버에 상대 PC가 없습니다."
SETTLING = (400, 403, 404, 409, 413)  # a late refusal with a code that no resend would change

_lock = threading.RLock()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _unb64(text) -> bytes:
    """URL-safe base64, padded or not (the hub's own form has none); no length limit as `peer_wire.unb64`."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def state() -> dict:
    try:
        data = json.loads((peer.folder() / FILE).read_text("utf-8"))
        assert isinstance(data["in"], dict) and isinstance(data["sent"], dict) and type(data["out"]) is int
        return data
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        return {"out": 0, "in": {}, "sent": {}}


def _save(data: dict) -> None:
    peer._secure_folder()
    account.write_private(peer.folder() / FILE, json.dumps(data).encode("utf-8"))


class Mailbox:
    """One hub as a `peer_transport.Transport`."""

    def __init__(self, post: "Post", hub: dict):
        self.post, self.hub = post, hub

    def carries(self, envelope) -> bool:
        from . import peer_server

        route = peer_server._route(envelope.method, envelope.path)
        return route is not None and route[0] in BOXED

    async def send(self, record: dict, envelope):
        return await self.post.request(self.hub, record, envelope)

    async def reachable(self, record: dict):
        return peer_transport.Reason(False, peer_transport.CONNECT, peer_transport.TEXTS[peer_transport.CONNECT])


class Post:
    """This PC's boxes on its hubs: sending, waiting for answers, handling what others put in."""

    def __init__(self, hubs: peer_hubs.HubClient, port, boxes=lambda: [], enabled=lambda: True, now=time.time,
                 sleep=asyncio.sleep, wait: float = WAIT):
        self.hubs = hubs
        self.port = port  # () -> PeerPort
        self.boxes = boxes  # () -> [Outbox]: what a late answer settles
        self.enabled, self.now, self.sleep, self.wait = enabled, now, sleep, wait
        self.waiting: set = set()
        self.answers: dict = {}
        self.late = [self.delivered]  # fn(sent record, status, body) for an answer nobody waits for
        self._poll: asyncio.Lock | None = None
        self.nonces = None

    # --- sealing -------------------------------------------------------------------------------

    def _next(self) -> int:
        with _lock:
            data = state()
            data["out"] = max(data["out"] + 1, int(self.now() * 1000))
            _save(data)
            return data["out"]

    async def put(self, hub: dict, to: str, box_key: str, payload: dict) -> None:
        from . import peer_box, peer_tls, peer_wire

        plain = json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
        if len(plain) > peer_box.ENVELOPE_PLAIN:
            raise peer_transport.Failed(peer_transport.CONNECT, text=TOO_BIG)
        mine = self.hubs.identity()
        sealed = peer_box.seal_envelope(plain, peer_tls.sign_key(mine), "m" + secrets.token_hex(8), self._next(), to,
                                        peer_wire.unb64(box_key, 32))
        await self.hubs.call(hub, "POST", f"/h1/box/{to}", raw=sealed)

    # --- sending a request ---------------------------------------------------------------------------

    async def request(self, hub: dict, record: dict, envelope):
        """Box one signed request; the signed answer when the other PC is on, else `Failed` (the outbox keeps
        the send and tries again, the idempotency key makes a double delivery harmless)."""
        from . import peer_wire

        who = record.get("id") or ""
        known = peer.get_peer(who) if peer_wire.is_id(who) else None
        if known is None or not known.get("box_key"):
            raise peer_transport.Failed(peer_transport.CONNECT, text=NOT_THERE)
        try:
            member = await self.hubs.member(hub, who)
            if member is None:
                raise peer_transport.Failed(peer_transport.CONNECT, text=NOT_THERE)
            nonce = envelope.headers.get("X-Peer-Nonce", "")
            self._remember(nonce, who, envelope)
            await self.put(hub, who, known["box_key"], {
                "t": "req", "m": envelope.method, "p": envelope.path, "q": envelope.query,
                "h": envelope.headers, "b": _b64(envelope.body)})
        except peer_hubs.HubFailed as exc:
            raise peer_transport.Failed(peer_transport.CONNECT, text=str(exc)) from None
        if self.now() - member["last_seen"] > ONLINE:
            raise peer_transport.Failed(peer_transport.CONNECT, text=QUEUED)
        self.waiting.add(nonce)
        try:
            for _ in range(int(self.wait / STEP) + 1):
                try:
                    await self.poll(hub)
                except (peer_hubs.HubFailed, peer_transport.Failed):
                    break
                if nonce in self.answers:
                    status, headers, body = self.answers.pop(nonce)
                    return peer_transport.Envelope(envelope.method, envelope.path, envelope.query, headers, body,
                                                   status)
                await self.sleep(STEP)
        finally:
            self.waiting.discard(nonce)
        raise peer_transport.Failed(peer_transport.CONNECT, text=QUEUED)

    def _remember(self, nonce: str, who: str, envelope) -> None:
        try:
            key = json.loads(envelope.body or b"{}").get("key")
        except (ValueError, AttributeError, RecursionError):
            key = None
        with _lock:
            data = state()
            sent = {n: s for n, s in data["sent"].items() if self.now() - s.get("at", 0) < AGE}
            sent[nonce] = {"peer": who, "path": envelope.path, "key": key, "at": self.now()}
            data["sent"] = dict(list(sent.items())[-SENT_MOST:])
            _save(data)

    def delivered(self, sent: dict, status: int, body: bytes) -> None:
        """A send answered late is settled by the same function as a direct answer (`Outbox.settle`); 401,
        429 and 5xx leave it to be sent again."""
        answer = peer_transport.Answer(status, body, {}, "", "", [])
        failure = None
        if status != 200:
            try:
                failure = peer_transport.Client.refusal(answer)
            except peer_transport.Failed:
                return
            if status not in SETTLING or not failure.code:
                return
        if not sent.get("key"):
            return
        for box in self.boxes():
            for entry in box.entries():
                if entry.get("body", {}).get("key") == sent["key"] and entry["to"].get("id") == sent["peer"]:
                    box.settle(entry, answer, failure)

    # --- the box -----------------------------------------------------------------------------------

    async def poll(self, hub: dict) -> int:
        """Handle and remove what waits in this PC's box; the number handled."""
        if self._poll is None:
            self._poll = asyncio.Lock()
        done = 0
        async with self._poll:
            after = 0
            for _ in range(PAGES_MOST):
                found = await self.hubs.call(hub, "GET", "/h1/box", f"after={after}")
                items = found.get("items") if isinstance(found.get("items"), list) else []
                for item in items:
                    number = item.get("id") if isinstance(item, dict) else None
                    if type(number) is not int:
                        continue
                    try:
                        await self._handle(hub, item)
                    except (peer_transport.Failed, peer_hubs.HubFailed):
                        continue  # the hub failed in the middle: the item stays for the next poll
                    except Exception:  # a bad item is refused and removed, never retried
                        traceback.print_exc()
                    done += 1
                    await self.hubs.call(hub, "DELETE", f"/h1/box/{number}")
                if not found.get("more") or type(found.get("cursor")) is not int or found["cursor"] <= after:
                    break
                after = found["cursor"]
        return done

    async def _handle(self, hub: dict, item: dict) -> None:
        from . import peer_box, peer_tls, peer_wire

        sender = item.get("from")
        if not peer_wire.is_id(sender):
            return
        record = peer.get_peer(sender)
        join = next((j for j in peer_join.load() if j.get("via_hub") and j.get("peer") == sender
                     and j.get("state") == "waiting"), None)
        entry = None
        key_text = (record or join or {}).get("public_key")
        if key_text is None:
            entry = await self.hubs.member(hub, sender)
            if entry is None:
                return
            key_text = entry["public_key"]
        key = peer_wire.unb64(key_text, 32)
        mine = self.hubs.identity()
        try:
            plain, meta = peer_box.open_envelope(_unb64(item["data"]), key, mine["id"], peer_tls.box_key(mine))
            with _lock:
                data = state()
                data["in"][sender] = peer_box.check_sequence(data["in"].get(sender, 0), meta["seq"])
                _save(data)
            message = json.loads(plain)
            kind = message["t"]
        except (peer_box.BoxError, ValueError, KeyError, TypeError) as exc:
            peer.audit("refused", peer=sender, code="replay" if isinstance(exc, peer_box.Replayed) else "box")
            return
        if kind == "req" and record is not None and record.get("box_key"):
            await self._serve(hub, record, message)
        elif kind == "res":
            self._answered(sender, message)
        elif kind == "pair":
            await self._pair_asked(hub, sender, entry or await self.hubs.member(hub, sender), record, message)
        elif kind == "paired" and join is not None:
            self._pair_answered(join, message)

    def _answered(self, sender: str, message: dict) -> None:
        nonce = message.get("n")
        sent = state()["sent"].get(nonce) if isinstance(nonce, str) else None
        if sent is None or sent.get("peer") != sender:
            return
        status, headers, body = message.get("s"), message.get("h"), _unb64(message.get("b", ""))
        if type(status) is not int or not isinstance(headers, dict):
            return
        if nonce in self.waiting:
            self.answers[nonce] = (status, headers, body)
            return
        from . import peer_wire

        record = peer.get_peer(sender) or {}
        try:  # checked at its own time: it may have waited for days
            at = int(peer_wire.header(headers, "X-Peer-Time") or 0)
            peer_wire.check_answer(peer_wire.unb64(record["public_key"], 32), headers, status, nonce, body,
                                   record["cert_sha256"], at)
        except (peer_wire.Refused, KeyError, ValueError, TypeError):
            return
        for hook in self.late:
            hook(sent, status, body)

    async def _serve(self, hub: dict, record: dict, message: dict) -> None:
        """One boxed request through the same `PeerPort` method as the direct listener's."""
        from . import peer_server, peer_tls, peer_wire

        sender = record["id"]
        method, path, query = str(message.get("m")), str(message.get("p")), str(message.get("q") or "")
        headers = message.get("h") if isinstance(message.get("h"), dict) else {}
        nonce = peer_wire.header(headers, "X-Peer-Nonce")
        status_of = peer_server.STATUS  # the direct listener's: a boxed conflict is a conflict, not an inner error
        if len(nonce) != 32 or not set(nonce) <= peer_wire.HEX64:
            return
        route = peer_server._route(method, path)
        mine = self.hubs.identity()
        cert = peer_tls.cert_sha256(mine)
        port = self.port()
        if self.nonces is None:
            self.nonces = peer_wire.NonceBook()
        try:
            body = _unb64(message.get("b", ""))
            if route is None or route[0] not in BOXED or route[0] in SHARING_ONLY and not self.enabled():
                raise peer_wire.Refused("not_found")
            name, params = route
            key = await asyncio.to_thread(port.peer_key, sender)
            if key is None:
                raise peer_wire.Refused("unauthorized")
            at = peer_wire.header(headers, "X-Peer-Time")
            at = int(at) if at.isdigit() else 0
            if not self.now() - AGE <= at <= self.now() + peer_wire.SKEW:
                raise peer_wire.Refused("clock")
            peer_wire.check_request(key, sender, headers, method, path, query, body, cert, self.nonces, at)
            await asyncio.to_thread(port.touch, sender)
            status, data = 200, await self._call(port, name, sender, params, body)
        except peer_wire.Refused as exc:
            code = exc.code if exc.code in status_of else "internal"
            port.refused(code, sender)
            status, data = exc.status or status_of[code], {"code": code, **exc.extra}
        except Exception:  # nothing of an inner error leaves this PC
            traceback.print_exc()
            status, data = 500, {"code": "internal"}
        out = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        host, ips, _ = port.addresses()
        signed = peer_wire.sign_answer(peer_tls.sign_key(mine), status, nonce, out,
                                       peer_wire.pack_addresses(host, ips), cert, self.now())
        await self.put(hub, sender, record["box_key"],
                       {"t": "res", "n": nonce, "s": status, "h": signed, "b": _b64(out)})

    @staticmethod
    async def _call(port, name: str, sender: str, params: tuple, body: bytes) -> dict:
        from . import peer_server

        if name == "proposal_state":
            return await asyncio.to_thread(port.proposal_state, sender, *params)
        return await asyncio.to_thread(getattr(port, name), sender, *params, peer_server._json(body))

    # --- pairing through the directory (§13.2) ---------------------------------------------------------

    async def ask_pair(self, hub: dict, who: str, back: dict | None) -> dict:
        """Ask a member of the directory to pair; both screens show the digits of the two keys."""
        from . import peer_box, peer_tls, peer_wire

        member = await self.hubs.member(hub, who)
        if member is None:
            raise peer_hubs.HubFailed("명단에서 그 PC를 찾을 수 없습니다.", 404, "not_found")
        record = peer.get_peer(who)
        if record and record.get("state") == "active":
            raise peer_hubs.HubFailed("이미 짝지은 PC입니다. 내 구독 관리에서 추가하세요.", 409, "exists")
        mine = self.hubs.identity()
        public, box, cert = peer_tls.public_key(mine), peer_tls.box_public(mine), peer_tls.cert_sha256(mine)
        await self.put(hub, who, member["box_key"], {
            "t": "pair", "name": peer.settings()["name"], "public_key": peer_wire.b64(public),
            "box_key": peer_wire.b64(box), "cert_sha256": cert,
            "keys_sig": peer_box.sign_keys(peer_tls.sign_key(mine), box, cert), "return": back})
        digits = peer_wire.key_digits(public, peer_wire.unb64(member["public_key"], 32))
        item = {"join": "q" + secrets.token_hex(5), "peer": who, "peer_name": member["name"],
                "public_key": member["public_key"], "box_key": member["box_key"],
                "cert_sha256": member["cert_sha256"], "host": member["host"], "addresses": member["addresses"],
                "port": member["port"], "invite": "", "digits": digits, "state": "waiting", "shares": [],
                "at": self.now(), "checked": 0, "back": bool(back), "via_hub": hub["id"]}
        peer_join.save([*[j for j in peer_join.load() if not (j["peer"] == who and j["state"] == "waiting")], item])
        peer.audit("pair.join", peer=who, name=member["name"])
        return peer_join.view(item)

    async def _pair_asked(self, hub: dict, sender: str, entry: dict | None, record: dict | None,
                          message: dict) -> None:
        from . import peer_port, peer_tls, peer_wire

        if entry is None or message.get("public_key") != entry["public_key"] \
                or message.get("box_key") != entry["box_key"] or message.get("cert_sha256") != entry["cert_sha256"]:
            return  # the directory and the request disagree: nothing is stored
        if record and record.get("state") == "active":
            return await self._tell(hub, sender, entry["box_key"], "approved")
        if not self.enabled():
            return await self._tell(hub, sender, entry["box_key"], "refused")
        back = None
        if message.get("return") is not None:
            try:
                back = peer_port._addresses(message["return"])
            except (KeyError, TypeError, ValueError):
                back = None
        public = peer_tls.public_key(self.hubs.identity())
        name = peer.clean_name(message.get("name"), "이름 없는 PC")
        try:
            peer.add_request({"peer": sender, "name": name, "public_key": entry["public_key"],
                              "box_key": entry["box_key"], "cert_sha256": entry["cert_sha256"], "return": back,
                              "address": "", "via_hub": hub["id"],
                              "digits": peer_wire.key_digits(public, peer_wire.unb64(entry["public_key"], 32))},
                             self.now())
        except peer.Full:
            return
        peer.audit("pair.request", peer=sender, name=name)

    async def _tell(self, hub: dict, who: str, box_key: str, decision: str) -> None:
        shares = []
        if decision == "approved":
            shares = (await asyncio.to_thread(self.port().shares, who))["shares"]
        await self.put(hub, who, box_key, {"t": "paired", "state": decision, "shares": shares})

    async def tell(self, hub: dict) -> None:
        """Send the decisions on pairing requests that came through this hub."""
        for request in peer.untold(hub["id"], self.now()):
            await self._tell(hub, request["peer"], request["box_key"], request["state"])
            peer.told(request["id"], self.now())

    def _pair_answered(self, join: dict, message: dict) -> None:
        if message.get("state") in ("approved", "refused"):
            peer_join.settle(join, message, self.now(),
                             {"host": join.get("host", ""), "addresses": join.get("addresses", [])})
