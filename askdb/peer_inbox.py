"""받은 제안 (design agent §7.2): what a PC with 제안 or 편집 sent, one file each in `local/peer/inbox/`, and
what the person does with it. A proposal is data only: nothing here writes a page until the person presses
적용, and then it is written like the person's own save.
"""
from __future__ import annotations

import contextlib
import json
import re
import secrets

from . import peer, peer_edit, peer_shares, peer_wire, wiki, wiki_fs, wiki_history
from .config import Project
from .ingest import redact
from .peer_edit import PeerError, no

PID = re.compile(r"p[0-9a-f]{12}")
MESSAGE_MOST, REASON_MOST = 500, 500
WAITING_MOST, BYTES_MOST = 50, 20_000_000  # per peer
KEEP_SECONDS = 30 * 86400
GONE_REASON = "보낸 문서가 지워졌거나 옮겨져 거절했습니다."


def folder(project: Project):
    return project.local / "peer" / "inbox"


def records(project: Project) -> list[dict]:
    where = folder(project)
    if not where.is_dir():
        return []
    found = []
    for file in where.glob("p*.json"):
        data = wiki.read_json(file) if PID.fullmatch(file.stem) else {}
        if data.get("id") == file.stem and data.get("state") in ("waiting", "applied", "declined"):
            found.append(data)
    return sorted(found, key=lambda r: (r.get("ts", 0), r["id"]))


def _save(project: Project, record: dict) -> None:
    folder(project).mkdir(parents=True, exist_ok=True)
    wiki.write_json(folder(project) / f"{record['id']}.json", record)


def settle(project: Project, now: float) -> None:
    """A waiting proposal for a note that is gone is declined with the reason; a decided one older than 30
    days goes."""
    with wiki.lock(project):
        for record in records(project):
            if record["state"] != "waiting":
                if now - record.get("decided", record.get("ts", 0)) > KEEP_SECONDS:
                    (folder(project) / f"{record['id']}.json").unlink(missing_ok=True)
                continue
            if record.get("rel"):
                try:
                    wiki_fs.locate(project, record["rel"], "page")
                except wiki.WikiError:
                    _save(project, {**record, "state": "declined", "reason": GONE_REASON, "decided": now})


# --- receiving ------------------------------------------------------------------------------------------

def _target(project: Project, made: dict, given) -> str:
    """The folder a new note goes to: inside a `wiki_folder` of the 묶음, named by the path the manifest
    shows (its first part is the folder's own name); without one, the first such folder."""
    folders = [i["ref"] for i in made["items"] if i.get("kind") == "wiki_folder"]
    if not folders:
        raise no("not_found")
    if given in (None, ""):
        return folders[0]
    if not isinstance(given, str) or len(given) > 400:
        raise no("bad_request")
    first, *rest = wiki.nfc(given).split("/")
    ref = next((r for r in folders if r.rsplit("/", 1)[-1] == first), None)
    if ref is None:
        raise no("not_found")
    try:
        names = [wiki_fs.segment_name(part, top=False) for part in rest]
    except wiki.WikiError:
        raise no("bad_request") from None
    target = "/".join([ref, *names])
    if len(target.split("/")) > wiki.MAX_DEPTH:
        raise no("bad_request")
    return target


def _title(text) -> str:
    try:
        title = wiki_fs.title_of(redact(text)[0] if isinstance(text, str) else text)
    except wiki.WikiError:
        raise no("bad_request") from None
    return title


def _size(record: dict) -> int:
    return len(json.dumps(record, ensure_ascii=False).encode("utf-8", "replace"))


def receive(project: Project, made: dict, grant: dict, peer_id: str, body: dict, items: list,
            projects: list[Project], now: float) -> dict:
    """§6.5 `POST …/proposals`. `items`: what the grant shows now (level ≥ 1)."""
    if grant["level"] < 3:  # before the body is looked at: the same refusal as a row that is not there
        raise no("not_found")
    key, message = body.get("key"), body.get("message", "")
    if not (isinstance(key, str) and len(key) == 32 and set(key) <= peer_wire.HEX64 and isinstance(message, str)):
        raise no("bad_request")
    with wiki.lock(project):
        held = [r for p in projects for r in records(p) if r.get("peer") == peer_id]
        if repeat := next((r for r in held if r.get("key") == key and now - r.get("ts", 0) < KEEP_SECONDS), None):
            return {"id": repeat["id"], "state": repeat["state"]}
        iid = body.get("item")
        record = {"id": "p" + secrets.token_hex(6), "peer": peer_id, "share": made["id"], "key": key,
                  "message": wiki.CONTROL.sub("", message.replace("\r\n", "\n"))[:MESSAGE_MOST].strip(),
                  "at": peer_shares.iso(now), "ts": now, "state": "waiting", "reason": "", "shown": None,
                  "page": None}
        if iid is not None:
            item = next((i for i in items if i.id == iid and i.kind == "note"), None)
            if item is None or peer_shares.effective(grant, iid, now) < 3:
                raise no("not_found")
            base = body.get("base_sha")
            if not (isinstance(base, str) and peer_wire.is_sha(base)):
                raise no("bad_request")
            record.update(item=iid, rel=item.ref, title=item.title, base_sha=base)
        else:
            record.update(folder=_target(project, made, body.get("folder")), title=_title(body.get("title")),
                          base_sha="")
        record["text"] = peer_edit.checked_text(body.get("text"))
        waiting = [r for r in held if r["state"] == "waiting"]
        if len(waiting) >= WAITING_MOST or sum(map(_size, waiting)) + _size(record) > BYTES_MOST:
            raise no("full")
        _save(project, record)
    peer.audit("proposal.new", peer=peer_id, name=_name(peer_id), project=project.root.name, share=made["id"],
               title=record["title"], bytes=len(record["text"].encode("utf-8", "replace")))
    return {"id": record["id"], "state": "waiting"}


def state_of(projects: list[Project], peer_id: str, pid: str, now: float) -> dict:
    for project in projects:
        settle(project, now)
        for record in records(project):
            if record["id"] == pid and record.get("peer") == peer_id:
                return {"state": record["state"], "reason": record.get("reason", "")}
    raise no("not_found")


# --- the person's side ----------------------------------------------------------------------------------

def _name(peer_id: str) -> str:
    record = peer.get_peer(peer_id)
    return record.get("name", "") if record else ""


def _missing() -> PeerError:
    return PeerError("제안을 찾을 수 없습니다.", 404, "not_found")


def get(project: Project, pid) -> dict:
    found = next((r for r in records(project) if r["id"] == pid), None)
    if found is None:
        raise _missing()
    return found


def _share(project: Project, sid: str) -> dict | None:
    return next((s for s in peer_shares.load(project)["shares"] if s["id"] == sid), None)


def _page(project: Project, record: dict) -> wiki.Page | None:
    try:
        return wiki.find(project, record["rel"]) if record.get("rel") else None
    except wiki.WikiError:
        return None


def view(project: Project, record: dict) -> dict:
    made = _share(project, record["share"])
    stale = False
    if record.get("rel") and record["state"] == "waiting":
        now = made and peer_edit.shared_now(project, made, record["rel"])
        stale = not now or now[0] != record["base_sha"]
    out = {"id": record["id"], "peer": record["peer"], "name": _name(record["peer"]), "share": record["share"],
           "share_name": made["name"] if made else "", "title": record["title"], "message": record["message"],
           "at": record["at"], "state": record["state"], "stale": stale, "reason": record.get("reason", "")}
    if record.get("item"):
        out.update(item=record["item"], page=record["rel"])
    else:
        out["page"] = record.get("page")
        out["folder"] = record.get("folder")
    return out


def listing(project: Project, now: float) -> list[dict]:
    """Newest first."""
    settle(project, now)
    return [view(project, r) for r in reversed(records(project))]


def _proposed(project: Project, record: dict, page: wiki.Page) -> str:
    """The page as 적용 would leave it; raises what keeps it from being laid on the page."""
    made = _share(project, record["share"])
    current = made and peer_edit.shared_now(project, made, record["rel"])
    if not current:
        raise PeerError("이 문서는 더 이상 공유하지 않습니다. 직접 고쳐서 적용하세요.", 409, "unshared")
    return peer_edit.merged(project, made, page, current[1], record["text"])


def show(project: Project, pid, now: float) -> dict:
    """The proposal with both texts, secrets masked as the editor shows them. What was shown is remembered:
    적용 refuses a page that has moved since."""
    settle(project, now)
    with wiki.lock(project):
        record = get(project, pid)
        current, current_sha, note = "", "", None
        proposed = record["text"]
        page = _page(project, record)
        if page is not None:
            current, current_sha = "\n".join(wiki.masked_lines(wiki.held_body(page))[1]), wiki.sha(page.raw)
            try:
                proposed = "\n".join(wiki.masked_lines(_proposed(project, record, page))[1])
            except PeerError as exc:
                note = str(exc)
            if record["state"] == "waiting" and record["shown"] != current_sha:
                record["shown"] = current_sha
                _save(project, record)
        return {**view(project, record), "current": current, "proposed": proposed, "base_sha": record["base_sha"],
                "current_sha": current_sha, **({"note": note} if note else {})}


def _waiting(project: Project, pid) -> dict:
    record = get(project, pid)
    if record["state"] != "waiting":
        raise PeerError("이미 처리한 제안입니다.", 409, "decided")
    return record


def _done(project: Project, record: dict, now: float, **fields) -> None:
    record.update(decided=now, **fields)
    _save(project, record)


def apply(project: Project, pid, now: float, text: str | None = None, title: str | None = None) -> str:
    """§7.2 적용, under the project's edit lock: written like a person's save from the screen (`text` is what
    they edited, None: the proposal as it is). Returns the page's path."""
    if text is not None and not isinstance(text, str):
        raise PeerError("text: 문자열이어야 합니다.")
    with wiki.lock(project):
        record = _waiting(project, pid)
        if record.get("rel"):
            rel = _apply_edit(project, record, text)
        else:
            body = record["text"] if text is None else wiki.saved_body(text)
            heading = wiki_fs.title_of(record["title"] if title is None else title)
            first, _, rest = body.partition("\n")
            if first.strip() == f"# {record['title']}":
                body = rest.lstrip("\n")
            rel = wiki_fs.new_page(project, record["folder"], heading, body)
        _done(project, record, now, state="applied", page=rel)
    peer.audit("proposal.apply", peer=record["peer"], name=_name(record["peer"]), project=project.root.name,
               share=record["share"], title=record["title"])
    return rel


def _apply_edit(project: Project, record: dict, text: str | None) -> str:
    page = _page(project, record)
    if page is None:
        raise PeerError(GONE_REASON, 409, "gone")
    if record["shown"] != wiki.sha(page.raw):
        raise PeerError("그 사이 문서가 바뀌었습니다. 다시 열어 확인하세요.", 409, "changed")
    if wiki_fs.draft_info(project, record["rel"]):
        raise PeerError("이 문서에 저장하지 않은 글이 있습니다. 저장하거나 버린 뒤 적용하세요.", 409, "busy")
    if text is None:
        text = _proposed(project, record, page)
    with contextlib.suppress(OSError):
        wiki_history.keep(project, page, "peer")
    wiki.save_page(project, record["rel"], wiki.sha(page.raw), text)
    return record["rel"]


def decline(project: Project, pid, reason, now: float) -> None:
    if not isinstance(reason, str):
        raise PeerError("reason: 문자열이어야 합니다.")
    with wiki.lock(project):
        record = _waiting(project, pid)
        _done(project, record, now, state="declined",
              reason=wiki.CONTROL.sub("", reason.replace("\r\n", "\n"))[:REASON_MOST].strip())
    peer.audit("proposal.decline", peer=record["peer"], name=_name(record["peer"]), project=project.root.name,
               share=record["share"], title=record["title"])
