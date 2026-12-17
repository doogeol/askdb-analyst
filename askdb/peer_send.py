"""내가 보낸 제안 and 편집 (design agent §6.8, §7.2, §7.3): the subscriber's side of 제안 and 편집. A send is
tried at once; when the other PC cannot be reached it waits in the project's outbox (the same key, so a lost
answer is not sent twice). What was sent is remembered in `local/peer/sent.json`. Run on the event loop, like
`peer_sync`, whose engine these functions take.
"""
from __future__ import annotations

import hashlib
import secrets

from . import account, peer, peer_copy, peer_outbox, peer_transport, peer_wire, wiki
from .config import Project

SENT_MOST = 200
TEXT_BYTES = 2_000_000
MESSAGE_MOST = 500
STATE_WORDS = {"queued": "상대 PC에 아직 보내지 못함", "waiting": "상대의 확인을 기다림", "applied": "반영됨",
               "declined": "거절됨", "failed": peer_outbox.FAILED_WORD}
REFUSED = {"front_matter": "본문에 문서 정보(---) 블록이나 askdb 표시를 넣을 수 없습니다.",
           "secrets": "가려진 비밀값이 있는 줄은 바꾸거나 지울 수 없습니다.",
           "too_large": "보낼 글이 너무 큽니다.", "full": "상대 PC에 확인을 기다리는 제안이 가득합니다.",
           "not_found": "상대 PC에 없거나 권한이 없습니다.", "revoked": "공유가 끝났습니다.",
           "unauthorized": "상대 PC가 이 PC를 모릅니다.", "bad_request": "상대 PC가 받을 수 없는 내용입니다."}
CONFLICT = "상대가 그 사이 고쳤습니다. 내 글은 남아 있습니다."


def sent_path(project: Project):
    return project.local / "peer" / "sent.json"


def records(project: Project) -> list[dict]:
    found = wiki.read_json(sent_path(project)).get("sent")
    return [r for r in found if isinstance(r, dict) and isinstance(r.get("oid"), str)] if isinstance(found, list) else []


def _save(project: Project, items: list[dict]) -> None:
    wiki.write_json(sent_path(project), {"sent": items[-SENT_MOST:]})


def _set(project: Project, oid: str, **fields) -> None:
    items = records(project)
    for record in items:
        if record["oid"] == oid:
            record.update(fields)
    _save(project, items)


def _drop(project: Project, *oids: str) -> None:
    _save(project, [r for r in records(project) if r["oid"] not in oids])


def forget(engine, project: Project, sid: str) -> None:
    """구독 끊기: what waits to be sent for it goes too."""
    box = engine.outbox(project)
    mine = [r for r in records(project) if r.get("sid") == sid]
    for record in mine:
        box.drop(record["oid"])
    _drop(project, *[r["oid"] for r in mine])


def target(to: dict) -> dict:
    """Where the PC of an outbox entry is now (its addresses may have moved since it was queued)."""
    record = peer.get_peer(to.get("id"))
    return peer_outbox.target(record) if record and record.get("state") == "active" else to


def _later(exc: peer_transport.Failed) -> bool:
    """The other PC did not take it now: the send waits."""
    return exc.code in ("", "internal", "rate") and exc.stage != peer_transport.SIGNATURE


def _error(exc: peer_transport.Failed) -> peer_copy.SubError:
    return peer_copy.SubError(REFUSED.get(exc.code, exc.text), 409, exc.code or "unreachable")


def hook(engine, project: Project, entry: dict, answer, exc) -> str | None:
    """What a send from the outbox came to (`Outbox.hook`)."""
    oid = entry["id"]
    if exc is None:
        if entry["kind"] == "proposal":
            found = answer.json()
            _set(project, oid, id=str(found.get("id") or "")[:13], state="waiting", reason="")
        else:
            _set(project, oid, state="applied", reason="", text="")
            engine.after_edit(project, entry.get("sid", ""))
        return None
    if entry["kind"] == "edit" and exc.code == "rate":  # above 30 writes an hour it goes as a proposal
        made = engine.outbox(project).add(
            "proposal", entry["to"], f"/p1/shares/{entry['share']}/proposals",
            {"item": entry["item"], "base_sha": entry["body"]["base_sha"], "text": entry["body"]["text"], "message": ""},
            more={"sid": entry.get("sid")})
        if made:
            _set(project, oid, oid=made["id"], kind="proposal", state="queued")
            return "done"
        return None
    if _later(exc) or exc.code == "busy":
        return None
    reason = CONFLICT if exc.code == "changed" else REFUSED.get(exc.code, exc.text)
    _set(project, oid, state="failed", reason=reason)
    return "failed"


# --- the person's sends ---------------------------------------------------------------------------------

def _sub(project: Project, sid: str, level: int) -> tuple[dict, dict]:
    sub = peer_copy.get(project, sid)
    record = peer.get_peer(sub["peer"])
    if record is None or record.get("state") != "active":
        raise peer_copy.SubError("짝지은 PC를 찾을 수 없습니다.", 404, "not_found")
    if sub.get("state") in ("ended", "unpaired"):
        raise peer_copy.SubError("공유가 끝났습니다.", 409, "ended")
    if sub.get("level_seen", 1) < level:
        raise peer_copy.SubError("이 묶음에서는 권한이 없습니다.", 409, "level")
    return sub, dict(record)


def _item(project: Project, sid: str, iid) -> dict:
    record = peer_copy.manifest(project, sid).get(iid) if isinstance(iid, str) else None
    if not record or record.get("kind") != "note":
        raise peer_copy.SubError("항목을 찾을 수 없습니다.", 404, "not_found")
    return record


def _text(project: Project, sid: str, iid: str | None, text) -> str:
    """The body to send; the copy's own front matter is taken off when the editor held the whole file."""
    if not isinstance(text, str) or not text.strip():
        raise peer_copy.SubError("보낼 글을 적어 주세요.")
    text = text.replace("\r\n", "\n")
    got = peer_copy.read_item(project, sid, iid) if iid else None
    if got:
        head = wiki.split_front(got[1])[1]
        if head and text.startswith(head):
            text = text[len(head):]
    if len(text.encode("utf-8", "replace")) > TEXT_BYTES:
        raise peer_copy.SubError(REFUSED["too_large"], 413, "too_large")
    return text


def _queue(engine, project: Project, kind: str, record: dict, path: str, body: dict, key: str, sid: str,
           method: str = "POST", more: dict | None = None) -> str:
    entry = engine.outbox(project).add(kind, peer_outbox.target(record), path, body, key, method,
                                       {"sid": sid, **(more or {})})
    if entry is None:
        raise peer_copy.SubError("보내기를 기다리는 것이 가득합니다. 오래된 것을 버린 뒤 다시 하세요.", 409, "full")
    return entry["id"]


def _remember(project: Project, record: dict) -> None:
    _save(project, [*records(project), record])


async def _proposal(engine, project: Project, sub: dict, record: dict, body: dict, title: str) -> dict:
    """Send one proposal now, or queue it. {"sent", "outbox"}."""
    path, key = f"/p1/shares/{sub['share']}/proposals", secrets.token_hex(16)
    note = {"oid": "", "id": None, "sid": sub["id"], "item": body.get("item"), "title": title,
            "message": body["message"], "at": engine.stamp(), "state": "queued", "reason": "", "kind": "proposal",
            "text": body["text"]}
    try:
        answer = await engine.client.call(record, "POST", path, body={**body, "key": key})
    except peer_transport.Failed as exc:
        if not _later(exc):
            raise _error(exc) from None
        note["oid"] = _queue(engine, project, "proposal", record, path, body, key, sub["id"])
        _remember(project, note)
        return {"sent": False, "outbox": note["oid"]}
    found = answer.json()
    note.update(oid="o" + secrets.token_hex(6), id=str(found.get("id") or "")[:13], state="waiting")
    _remember(project, note)
    peer.audit("proposal.send", peer=record.get("id"), name=record.get("name"), share=sub["share"],
               project=project.root.name, title=title)
    return {"sent": True, "outbox": note["oid"]}


async def propose(engine, project: Project, sid: str, data: dict) -> dict:
    sub, record = _sub(project, sid, 3)
    iid, message = data.get("item"), data.get("message", "")
    if not isinstance(message, str):
        raise peer_copy.SubError("message: 문자열이어야 합니다.")
    body: dict = {"message": message[:MESSAGE_MOST]}
    if iid is not None:
        item = _item(project, sid, iid)
        title = item.get("title", "")
        body.update(item=iid, base_sha=item["sha"])
    else:
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            raise peer_copy.SubError("새 문서의 제목을 적어 주세요.")
        body.update(title=title.strip()[:200], base_sha="")
        if data.get("folder"):
            body["folder"] = data["folder"]
        title = body["title"]
    body["text"] = _text(project, sid, iid, data.get("text"))
    return await _proposal(engine, project, sub, record, body, title)


async def _fetch_current(engine, project: Project, sub: dict, record: dict, iid: str) -> tuple[str, str]:
    """(body, sha) of the publisher's text now, kept in the copy."""
    try:
        answer = await engine.client.call(record, "GET", f"/p1/shares/{sub['share']}/items/{iid}")
    except peer_transport.Failed as exc:
        raise _error(exc) from None
    data = answer.body
    digest = hashlib.sha256(data).hexdigest()
    if answer.status != 200 or answer.header("x-peer-sha") != digest:
        raise peer_copy.SubError("상대 PC의 답에 문제가 있습니다.", 409, "bad_answer")
    items = peer_copy.manifest(project, sub["id"])
    if iid in items:
        account.write_private(peer_copy.item_file(project, sub["id"], iid, items[iid]), data)
        items[iid].update(sha=digest, size=len(data), have=True)
        engine._write_manifest(project, sub["id"], items)
    return wiki.split_front(data.decode("utf-8", "replace"))[2], digest


def _queued_edit(project: Project, sid: str, iid: str) -> list[dict]:
    return [r for r in records(project)
            if r.get("sid") == sid and r.get("item") == iid and r.get("kind") == "edit" and r.get("state") != "applied"]


def pending(engine, project: Project, sid: str, iid: str) -> dict | None:
    """My edit of an item that has not arrived yet."""
    found = _queued_edit(project, sid, iid)
    if not found:
        return None
    record = found[-1]
    state = view_state(engine.outbox(project), record)
    entry = engine.outbox(project).get(record["oid"])
    base = (entry or {}).get("body", {}).get("base_sha")  # what my text was written on
    return {"oid": record["oid"], "text": record.get("text", ""), "at": record.get("at"), "state": state,
            "state_word": STATE_WORDS[state], **({"base_sha": base} if base else {})}


async def write_item(engine, project: Project, sid: str, iid: str, data: dict) -> dict:
    """Level 4 save: now, or kept to send later. The other PC's newer text comes back with a conflict;
    nothing is merged."""
    sub, record = _sub(project, sid, 4)
    item = _item(project, sid, iid)
    base = data.get("base_sha")
    if not (isinstance(base, str) and peer_wire.is_sha(base)):
        raise peer_copy.SubError("base_sha: 고친 문서의 sha 가 필요합니다.")
    text = _text(project, sid, iid, data.get("text"))
    path = f"/p1/shares/{sub['share']}/items/{iid}"
    key = secrets.token_hex(16)
    body = {"base_sha": base, "text": text}
    box = engine.outbox(project)
    for old in _queued_edit(project, sid, iid):  # this text replaces what still waited
        box.drop(old["oid"])
        _drop(project, old["oid"])
    try:
        answer = await engine.client.call(record, "PUT", path, body={**body, "key": key})
    except peer_transport.Failed as exc:
        if exc.code == "changed":
            theirs, sha = await _fetch_current(engine, project, sub, record, iid)
            return {"state": "conflict", "theirs": {"text": theirs, "sha": sha}}
        if exc.code == "busy":
            return {"state": "busy"}
        if exc.code == "rate":
            made = await _proposal(engine, project, sub, record,
                                   {"item": iid, "base_sha": base, "text": text, "message": ""},
                                   item.get("title", ""))
            return {"state": "rate", **made}
        if not _later(exc):
            raise _error(exc) from None
        oid = _queue(engine, project, "edit", record, path, body, key, sid, "PUT",
                     {"item": iid, "share": sub["share"]})
        _remember(project, {"oid": oid, "id": None, "sid": sid, "item": iid, "title": item.get("title", ""),
                            "message": "", "at": engine.stamp(), "state": "queued", "reason": "", "kind": "edit",
                            "text": text})
        return {"state": "queued", "outbox": oid}
    sha = str(answer.json().get("sha") or "")
    peer.audit("write.send", peer=record.get("id"), name=record.get("name"), share=sub["share"],
               project=project.root.name, title=item.get("title", ""), sha=sha)
    try:
        await _fetch_current(engine, project, sub, record, iid)
    except peer_copy.SubError:
        pass  # the next pull brings it
    return {"state": "saved", "sha": sha}


def retry(engine, project: Project, sid: str, oid: str) -> None:
    if not any(r["oid"] == oid and r.get("sid") == sid for r in records(project)) \
            or not engine.outbox(project).retry(oid):
        raise peer_copy.SubError("보내지 못한 것을 찾을 수 없습니다.", 404, "not_found")
    _set(project, oid, state="queued", reason="")


def discard(engine, project: Project, sid: str, oid: str) -> None:
    if not any(r["oid"] == oid and r.get("sid") == sid for r in records(project)):
        raise peer_copy.SubError("보내지 못한 것을 찾을 수 없습니다.", 404, "not_found")
    engine.outbox(project).drop(oid)
    _drop(project, oid)


# --- what the screen is told, and asking how it went ----------------------------------------------------

def view_state(box: peer_outbox.Outbox, record: dict) -> str:
    entry = box.get(record["oid"])
    if entry is not None:
        return "failed" if entry["state"] == "failed" else "queued"
    return record["state"] if record["state"] in STATE_WORDS else "failed"


def views(engine, project: Project, sid: str) -> list[dict]:
    """Newest first."""
    box, out = engine.outbox(project), []
    for record in reversed([r for r in records(project) if r.get("sid") == sid]):
        state = view_state(box, record)
        entry = box.get(record["oid"])
        reason = record.get("reason") or (entry or {}).get("error", "") if state in ("failed", "queued") \
            else record.get("reason", "")
        out.append({"id": record.get("id"), "oid": record["oid"], "item": record.get("item"),
                    "title": record.get("title", ""), "message": record.get("message", ""), "at": record.get("at"),
                    "state": state, "state_word": STATE_WORDS[state], "reason": reason, "kind": record.get("kind")})
    return out


async def poll(engine, project: Project, sid: str) -> None:
    """Ask the publisher what became of the proposals that wait (§6.5 `GET /p1/proposals/<pid>`)."""
    waiting = [r for r in records(project) if r.get("sid") == sid and r.get("state") == "waiting" and r.get("id")]
    if not waiting:
        return
    sub = peer_copy.find(project, sid)
    record = sub and peer.get_peer(sub["peer"])
    if not record or record.get("state") != "active":
        return
    for item in waiting:
        try:
            answer = await engine.client.call(dict(record), "GET", f"/p1/proposals/{item['id']}")
        except peer_transport.Failed as exc:
            if exc.code in ("not_found", "revoked", "unauthorized"):
                continue
            return  # off: asked again later
        found = answer.json()
        if found.get("state") in ("applied", "declined"):
            _set(project, item["oid"], state=found["state"], text="",
                 reason=wiki.CONTROL.sub("", str(found.get("reason") or ""))[:MESSAGE_MOST])


def failed(engine, project: Project) -> list[dict]:
    """For 확인할 것: sends that did not work."""
    box = engine.outbox(project)
    return [{"kind": "outbox", "text": f"'{r.get('title', '')}' {STATE_WORDS['failed']}", "tab": "subs",
             "ref": r.get("sid")} for r in records(project) if view_state(box, r) == "failed"]
