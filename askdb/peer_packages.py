"""Sealed packages of a 묶음 (design agent §13.3): the publisher builds them and puts them on a hub; the
subscriber takes them when the publisher's PC is off and applies them like a direct pull.

A package is the list of every item of the 묶음 for one level group and the bytes of those that changed since
the previous one (all of them every 20th and when the recipients change), sealed to every recipient's pinned box
key and signed by the publisher (`peer_box`). Its sequence number only grows, per 묶음; the list carries the
publisher's clock (`at`), so an older package never overwrites what a newer direct pull brought. Level 1 (보기)
is direct only.

Publisher's book: `local/peer/packages.json` = {"seq": {share: n}, "sent": {"<hub> <share>": {...}}}.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import struct
import time

from . import peer, peer_copy, peer_hubs, peer_shares, peer_sync, peer_transport, wiki

SETTLE = 600  # seconds a change must rest before it is packed
FULL_EVERY = 20
PART_BYTES = 32_000_000  # of item bytes in one package; more are sent as further packages
PAGES_MOST = 20
BAD = "중계 서버의 꾸러미가 손상되었거나 오래된 것이라 받지 않았습니다"


def book_path(project):
    return project.local / "peer" / "packages.json"


def _book(project) -> dict:
    data = wiki.read_json(book_path(project))
    return data if isinstance(data.get("seq"), dict) and isinstance(data.get("sent"), dict) \
        else {"seq": {}, "sent": {}}


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def pack(header: dict, blobs: list[bytes]) -> bytes:
    raw = json.dumps(header, ensure_ascii=False).encode("utf-8", "replace")
    return b"".join((struct.pack(">I", len(raw)), raw, *blobs))


def unpack(data: bytes) -> tuple[dict, dict]:
    """(header, {item id: bytes}); ValueError when it is not one."""
    if len(data) < 4:
        raise ValueError("package")
    end = 4 + struct.unpack(">I", data[:4])[0]
    header = json.loads(data[4:end])
    if not isinstance(header, dict) or header.get("v") != 1:
        raise ValueError("package")
    blobs = {}
    for entry in header["blobs"]:
        size = entry["size"]
        if type(size) is not int or size < 0 or end + size > len(data):
            raise ValueError("package")
        blobs[entry["id"]] = data[end:end + size]
        end += size
    if end != len(data):
        raise ValueError("package")
    return header, blobs


# --- the publisher ------------------------------------------------------------------------------------

async def _members(post, hub: dict, wanted: set) -> set:
    """Which of `wanted` (PC ids) are on this hub."""
    try:
        return wanted & {m["id"] for m in await post.hubs.directory(hub)}
    except peer_hubs.HubFailed as exc:
        if exc.code != "closed":
            raise
    return {who for who in wanted if await post.hubs.member(hub, who)}


def _groups(project, book: dict, sid: str, records: dict, items: list, now: float) -> dict:
    """{group key: {"level", "items", "to": {PC id: box key}}} of the live grants of level 2 or more."""
    from . import peer_wire

    groups: dict = {}
    for grant in book["grants"]:
        record = records.get(grant.get("peer"))
        if grant.get("share") != sid or record is None or not peer_shares.live(grant, now) or grant["level"] < 2:
            continue
        mine = [i for i in items if peer_shares.effective(grant, i.id, now) >= 2]
        key = f"{grant['level']}-{_sha([i.id for i in mine])[:12]}"
        group = groups.setdefault(key, {"level": grant["level"], "items": mine, "to": {}})
        group["to"][record["id"]] = peer_wire.unb64(record["box_key"], 32)
    return groups


def _parts(items: list, data: dict) -> list[list]:
    parts, size = [[]], 0
    for item in items:
        if parts[-1] and size + len(data[item.id]) > PART_BYTES:
            parts.append([])
            size = 0
        parts[-1].append(item)
        size += len(data[item.id])
    return parts


async def _delete(post, hub: dict, sid: str) -> None:
    await post.hubs.call(hub, "DELETE", f"/h1/packages/{sid}")


async def publish(post, hub: dict, project, cache: peer_shares.Cache, enabled: bool = True,
                  force: bool = False) -> int:
    """Bring one project's packages on one hub up to date; the number uploaded."""
    from . import peer_wire

    try:
        book = peer_shares.load(project)
    except peer_shares.SharingError:
        return 0
    state = _book(project)
    now = post.now()
    records = {p["id"]: p for p in peer.active_peers() if p.get("box_key")}
    granted = {g["peer"] for g in book["grants"] if g.get("level", 0) >= 2} & set(records)
    there = await _members(post, hub, granted) if enabled and granted else set()
    records = {who: records[who] for who in there}
    live = peer_shares.now(getattr(post.port(), "clock", None))
    shares = {s["id"]: s for s in book["shares"]} if enabled else {}
    held = {k.split(" ", 1)[1] for k in state["sent"] if k.startswith(hub["id"] + " ")}
    uploaded = 0
    for sid in sorted(set(shares) | held):
        key = f"{hub['id']} {sid}"
        sent = state["sent"].get(key)
        made = shares.get(sid)
        items = await asyncio.to_thread(peer_shares.build_items, project, sid, cache) \
            if made and any(g.get("share") == sid and g.get("peer") in records for g in book["grants"]) else []
        groups = _groups(project, book, sid, records, items, live) if made else {}
        to = sorted({who for g in groups.values() for who in g["to"]})
        if sent and (set(sent["to"]) - set(to)):  # someone lost it: their packages go, the key changes
            await _delete(post, hub, sid)
            del state["sent"][key]
            wiki.write_json(book_path(project), state)
            sent = None
        if not to:
            continue
        digest = _sha([made["name"], made["ai"], [[k, sorted(g["to"]), [(i.id, i.sha) for i in g["items"]]]
                                                   for k, g in sorted(groups.items())]])
        if sent and sent["digest"] == digest:
            continue
        if sent and to == sent["to"] and not force:  # new recipients are packed at once
            if sent.get("pending", [None])[0] != digest:
                sent["pending"] = [digest, now]
                wiki.write_json(book_path(project), state)
                continue
            if now - sent["pending"][1] < SETTLE:
                continue
        uploaded += await _upload(post, hub, project, cache, state, key, sid, made, groups, sent, to, digest, live)
    return uploaded


async def _upload(post, hub, project, cache, state, key, sid, made, groups, sent, to, digest, at) -> int:
    from . import peer_box, peer_tls, peer_wire

    sign = peer_tls.sign_key(post.hubs.identity())
    entry = {"to": to, "digest": "", "groups": dict(sent["groups"]) if sent else {}}
    state["sent"][key] = entry
    uploaded = 0
    for name, group in sorted(groups.items()):
        previous = entry["groups"].get(name)
        full = previous is None or previous["to"] != sorted(group["to"]) or previous["count"] >= FULL_EVERY - 1
        held = {} if full else previous["items"]
        current = {i.id: i.sha for i in group["items"]}
        mine = _sha([made["name"], made["ai"], current])
        if previous and not full and previous["digest"] == mine:
            continue
        data = {}
        for item in group["items"]:
            if held.get(item.id) != item.sha:
                found = await asyncio.to_thread(peer_shares.item_data, project, sid, item, cache)
                if found is not None and len(found) <= peer_shares.MAX_ITEM:
                    data[item.id] = found
        lines = [{"id": i.id, "kind": i.kind, "title": i.title, "path": i.path, "sha": i.sha, "size": i.size,
                  "changed": i.changed} for i in group["items"]]
        last = previous["seq"] if previous else 0
        for number, part in enumerate(_parts([i for i in group["items"] if i.id in data], data)):
            seq = max(state["seq"].get(sid, 0) + 1, int(post.now()))
            state["seq"][sid] = seq
            wiki.write_json(book_path(project), state)  # a number is never used twice
            first = full and number == 0
            header = {"v": 1, "share": sid, "name": made["name"], "level": group["level"], "ai": made["ai"],
                      "at": int(at), "prev": last, "full": first, "items": lines,
                      "blobs": [{"id": i.id, "size": len(data[i.id])} for i in part]}
            sealed = await asyncio.to_thread(peer_box.seal, pack(header, [data[i.id] for i in part]), sign, sid,
                                             seq, group["to"])
            await post.hubs.call(hub, "PUT", f"/h1/packages/{sid}/{seq}",
                                 f"to={','.join(sorted(group['to']))}&full={int(first)}", raw=sealed)
            uploaded += 1
            last = seq
        entry["groups"][name] = {"to": sorted(group["to"]), "items": current, "digest": mine, "seq": last,
                                 "count": 0 if full else previous["count"] + 1}
        wiki.write_json(book_path(project), state)
    entry["groups"] = {k: v for k, v in entry["groups"].items() if k in groups}
    entry["digest"] = digest  # only now: a failed upload is tried again
    wiki.write_json(book_path(project), state)
    return uploaded


# --- the subscriber -------------------------------------------------------------------------------------

async def _listing(post, hub: dict) -> list:
    found, after = [], 0
    for _ in range(PAGES_MOST):
        page = await post.hubs.call(hub, "GET", "/h1/packages", f"after={after}")
        found += [p for p in page.get("packages", []) if isinstance(p, dict)]
        cursor = page.get("cursor")
        if not page.get("more") or type(cursor) is not int or cursor <= after:
            break
        after = cursor
    return found


async def pull(engine: peer_sync.Engine, post, project, sub: dict, record: dict, entry) -> bool:
    """The fallback of one pull: apply what the hubs hold of this subscription; True when something was."""
    if sub.get("level_seen", 1) < 2:
        return False
    applied = False
    for hub in peer_hubs.active():
        try:
            applied = await _from_hub(engine, post, hub, project, sub["id"], record, entry) or applied
        except (peer_hubs.HubFailed, peer_transport.Failed):
            continue
        except peer_sync.DiskFull:
            engine._retry(project, sub, "disk")
            return True
    return applied


async def _from_hub(engine, post, hub: dict, project, sid: str, record: dict, entry) -> bool:
    sub = peer_copy.get(project, sid)
    wanted = [p for p in await _listing(post, hub)
              if p.get("from") == record["id"] and p.get("share") == sub["share"]
              and type(p.get("seq")) is int and p["seq"] > sub.get("hub_seq", 0)]
    wanted.sort(key=lambda p: p["seq"])
    for start in range(len(wanted) - 1, -1, -1):  # from the newest full one
        if wanted[start].get("full") is True:
            wanted = wanted[start:]
            break
    applied = False
    for package in wanted:
        sub = peer_copy.get(project, sid)
        blob = await post.hubs.download(hub, f"/h1/packages/{sub['share']}/{package['seq']}", f"from={record['id']}")
        try:
            header, blobs = await asyncio.to_thread(_open, post, blob, record, sub, package["seq"])
        except (ValueError, KeyError, TypeError, struct.error, RecursionError):
            engine.update(project, sid, hub_error=BAD)
            peer.audit("refused", peer=record["id"], code="package", share=sub["share"])
            continue
        if header["at"] < sub.get("pub_at", 0):
            engine.update(project, sid, hub_seq=package["seq"])  # older than what is here already
            continue
        await _apply(engine, project, sub, record, header, blobs, package["seq"], entry)
        applied = True
    return applied


def _open(post, blob: bytes, record: dict, sub: dict, seq: int) -> tuple[dict, dict]:
    """The package checked against the PINNED publisher key, this 묶음 and a sequence number that grows."""
    from . import peer_box, peer_tls, peer_wire

    mine = post.hubs.identity()
    plain, meta = peer_box.open_package(blob, peer_wire.unb64(record["public_key"], 32), mine["id"],
                                        peer_tls.box_key(mine), sub["share"])
    if meta["seq"] != seq:
        raise ValueError("sequence")
    peer_box.check_sequence(sub.get("hub_seq", 0), meta["seq"])
    header, blobs = unpack(plain)
    if header["share"] != sub["share"] or type(header["at"]) is not int or not isinstance(header["items"], list):
        raise ValueError("package")
    return header, blobs


async def _apply(engine, project, sub: dict, record: dict, header: dict, blobs: dict, seq: int, entry) -> None:
    level = header["level"] if header["level"] in (2, 3, 4) else sub.get("level_seen", 2)
    allow = "allow" if header.get("ai") == "allow" else "deny"
    fields = {"level_seen": level, "ai": allow, "share_name": peer.clean_name(header.get("name"), sub["share_name"])}
    if allow != "allow":
        fields.update(to_ai=False, in_search=False, ai_text=0)
    before = sub.get("hub_seq", 0)
    sub = engine.update(project, sub["id"], **fields)
    if sub is None:
        return
    listed, newer, bad = {}, 0, 0
    for raw in header["items"][:peer_sync.ITEMS_MOST]:
        found, why = peer_sync.item_of(raw)
        if found:
            listed[found["id"]] = found
        else:
            newer += why == "newer"
            bad += why == "bad"

    async def fetch(project, sub, record, iid, item) -> bool:
        return iid in blobs and engine.keep(project, sub, iid, item, blobs[iid])

    skipped = await engine._apply(project, sub, record, listed, True, level, entry, fetch)
    gap = skipped["failed"] > 0 or bool(before and not header["full"] and header.get("prev", 0) > before)
    skipped.update(newer=newer, failed=skipped["failed"] + bad)
    engine.update(project, sub["id"], last_ok=engine.stamp(min(header["at"], time.time())), fails=0, next_try=None,
                  state="ok", cursor=None, stopped=False, skipped=skipped, next_at=engine._scheduled(sub["when"]),
                  hub_seq=seq, pub_at=header["at"], via_hub=True, hub_gap=gap, hub_error=None)
    peer.audit("sub.pull", peer=record["id"], name=record.get("name"), share=sub["share"],
               project=project.root.name, count=len(listed))
