"""Joining with an invite code, the subscriber's steps of design agent §6.3. The joins of this PC are kept in
`peer/joins.json` (account, 0600, never backed up): a join is waiting until the person on the other PC presses
승인, then the publisher becomes a paired PC (`peers.json`).
"""
from __future__ import annotations

import json
import re
import secrets
import time

from . import account, peer, peer_outbox, peer_transport

FILE = "joins.json"
JOIN_ID = re.compile(r"q[0-9a-f]{10}")
SHARE_ID = re.compile(r"h[0-9a-f]{10}")
MOST = 50
CHECK_EVERY = 5  # seconds between two questions about one join
KEEP = {"refused": 7 * 86400, "failed": 7 * 86400}
LEVELS = {1: "보기", 2: "구독", 3: "제안", 4: "편집"}


class JoinError(Exception):
    def __init__(self, text: str, status: int = 400, code: str = "bad_request"):
        super().__init__(text)
        self.status, self.code = status, code


def _path():
    return peer.folder() / FILE


def load() -> list[dict]:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))["joins"]
        assert isinstance(found, list)
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        return []
    now = time.time()
    return [j for j in found if isinstance(j, dict) and isinstance(j.get("join"), str)
            and JOIN_ID.fullmatch(j["join"]) and not (j.get("state") in KEEP and now - j.get("at", 0) > KEEP[j["state"]])]


def save(joins: list[dict]) -> None:
    peer._secure_folder()
    account.write_private(_path(), json.dumps({"version": 1, "joins": joins[-MOST:]},
                                              ensure_ascii=False).encode("utf-8", "replace"))


def find(qid) -> dict | None:
    return next((j for j in load() if j["join"] == qid), None)


def update(qid: str, **fields) -> dict | None:
    joins = load()
    for item in joins:
        if item["join"] == qid:
            item.update(fields)
            save(joins)
            return item
    return None


def delete(qid: str) -> bool:
    joins = load()
    kept = [j for j in joins if j["join"] != qid]
    save(kept)
    return len(kept) != len(joins)


def shares_of(given) -> list[dict]:
    """The publisher's list of 묶음, checked (contract `GrantView`)."""
    out = []
    for item in given[:50] if isinstance(given, list) else []:
        if not (isinstance(item, dict) and isinstance(item.get("id"), str) and SHARE_ID.fullmatch(item["id"])):
            continue
        level = item.get("level")
        if level not in LEVELS:
            continue
        ai = "allow" if item.get("ai") == "allow" else "deny"
        expires = item.get("expires")
        out.append({"id": item["id"], "share": item["id"], "name": peer.clean_name(item.get("name"), "묶음"),
                    "level": level, "word": LEVELS[level], "ai": ai, "ai_allowed": ai == "allow",
                    "expires": expires if isinstance(expires, str) and len(expires) <= 40 else None})
    return out


def view(item: dict) -> dict:
    return {"join": item["join"], "peer": item["peer"], "peer_name": item["peer_name"], "state": item["state"],
            "digits": item["digits"], "addresses": peer_transport.attempts(item), "shares": item.get("shares", [])}


async def start(client: peer_transport.Client, code: str, name: str | None, back: dict | None, now: float) -> dict:
    """Decode the invite, ask hello, prove possession of the secret, keep the join. Raises `JoinError` or
    `peer_transport.Failed` (with its stage)."""
    from . import peer_tls, peer_wire

    try:
        invite = peer_wire.decode_invite(code)
    except peer_wire.CodeError as exc:
        raise JoinError(str(exc), 400, "code") from None
    if invite.expires <= now:
        raise JoinError("초대 코드의 기한이 지났습니다. 새 코드를 받으세요.", 400, "expired")
    mine = client.identity()
    record = {"cert_sha256": invite.cert, "host": invite.host, "addresses": list(invite.ips), "port": invite.port}
    hello = await _hello(client, record, invite.invite)
    try:
        their_key = peer_wire.unb64(hello["public_key"], 32)
        box = peer_wire.unb64(hello["box_key"], 32)
        their_id = peer_wire.peer_id(their_key)
        assert hello["id"] == their_id
    except (KeyError, ValueError, TypeError, AssertionError):
        raise JoinError("초대 코드를 더 쓸 수 없습니다. 상대에게 새 코드를 받으세요.", 409, "used") from None
    if their_id == mine["id"]:
        raise JoinError("이 PC에서 만든 초대 코드입니다.", 409, "own")
    nonce = secrets.token_hex(16)
    my_box = peer_tls.box_public(mine)
    text = peer_wire.transcript(invite.invite, nonce, their_key, invite.cert, peer_tls.public_key(mine),
                                peer_tls.cert_sha256(mine), my_box)
    body = {"invite": invite.invite, "name": name or peer.settings()["name"],
            "public_key": peer_wire.b64(peer_tls.public_key(mine)), "box_key": peer_wire.b64(my_box),
            "cert_sha256": peer_tls.cert_sha256(mine), "nonce": nonce, "proof": peer_wire.proof(invite.secret, text)}
    if back:
        body["return"] = back
    answer = await client.call(record, "POST", "/p1/pair", body=body, headers={"X-Peer-Nonce": nonce}, sign=False,
                               key=their_key)
    found = answer.json()
    learned = peer_transport.learned(record, answer)
    item = {"join": "q" + secrets.token_hex(5), "peer": their_id,
            "peer_name": peer.clean_name(found.get("name"), "이름 없는 PC"),
            "public_key": peer_wire.b64(their_key), "box_key": peer_wire.b64(box), "cert_sha256": invite.cert,
            **learned, "port": invite.port, "invite": invite.invite,
            "digits": peer_wire.confirm_digits(invite.secret, text), "state": "waiting", "shares": [], "at": now,
            "checked": 0, "back": bool(back)}
    save([*[j for j in load() if not (j["peer"] == their_id and j["state"] == "waiting")], item])
    peer.audit("pair.join", peer=their_id, name=item["peer_name"])
    return view(item)


async def _hello(client, record, invite_id: str) -> dict:
    """The one answer whose key is inside it: the certificate from the invite is pinned, the answer must be
    signed by the key it names."""
    from . import peer_wire

    nonce = peer_wire.new_nonce()
    reply = await client.router.send(record, peer_transport.Envelope(
        "GET", "/p1/hello", f"invite={invite_id}", {"X-Peer-Nonce": nonce}))
    if reply.status != 200:
        raise peer_transport.Failed(peer_transport.CONNECT)
    try:
        data = json.loads(reply.body)
        key = peer_wire.unb64(data["public_key"], 32) if "public_key" in data else None
    except (ValueError, TypeError, KeyError, RecursionError):
        raise peer_transport.Failed(peer_transport.SIGNATURE) from None
    if key is None:
        return data  # an invite that is over names no key: nothing to check
    try:
        peer_wire.check_answer(key, reply.headers, reply.status, nonce, reply.body, record["cert_sha256"],
                               client.now())
    except peer_wire.Refused as exc:
        stage = peer_transport.CLOCK if exc.code == "clock" else peer_transport.SIGNATURE
        raise peer_transport.Failed(stage) from None
    return data


async def check(client: peer_transport.Client, item: dict, now: float) -> dict:
    """Ask the publisher about one waiting join; on 승인 the publisher becomes a paired PC."""
    if item.get("via_hub"):
        return item  # its answer comes through the hub's box (peer_mailbox)
    if item["state"] != "waiting" or now - item.get("checked", 0) < CHECK_EVERY:
        return item
    update(item["join"], checked=now)
    try:
        answer = await client.call(item, "GET", f"/p1/pair/{item['invite']}")
    except peer_transport.Failed as exc:
        if exc.code in ("unauthorized", "not_found"):
            return update(item["join"], state="failed") or item
        return item  # off or unreachable: asked again later
    return settle(item, answer.json(), now, peer_transport.learned(item, answer))


def settle(item: dict, found: dict, now: float, learned: dict) -> dict:
    """The publisher's decision on a waiting join."""
    state = found.get("state")
    if state == "refused":
        return update(item["join"], state="refused") or item
    if state != "approved":
        return item
    shares = shares_of(found.get("shares"))
    paired = {"id": item["peer"], "name": item["peer_name"], "public_key": item["public_key"],
              "box_key": item["box_key"], "cert_sha256": item["cert_sha256"], "port": item["port"],
              **learned, "paired_at": peer_outbox.iso(now), "state": "active",
              "digits": item["digits"]}
    old = peer.get_peer(item["peer"])
    if old and old.get("state") == "active":
        paired.pop("name")  # the name the person gave stays
    peer.save_peer(paired)
    peer.audit("pair.approve", peer=item["peer"], name=item["peer_name"])
    return update(item["join"], state="approved", shares=shares) or item


async def refresh(client: peer_transport.Client, now: float) -> list[dict]:
    for item in load():
        await check(client, item, now)
    return [view(item) for item in load()]
