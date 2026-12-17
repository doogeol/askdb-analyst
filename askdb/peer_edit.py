"""A paired PC's writes into my wiki (design agent §7.2, §7.3): the merge of the text it sends back into the
page as it lies here, the level-4 write, its log (`local/peer/edits.json`) and 되돌리기.

What a peer sends is the body of a note as it was shared to it: secrets masked, links turned into words,
pictures addressed from the 묶음. `merged` lays its changes on the page's own lines, so that what the peer
did not touch stays exactly as it is, and refuses a change that would lose a secret or fill one in.
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import re
from collections import Counter

from . import peer, peer_shares, peer_wire, wiki, wiki_assets, wiki_fs, wiki_history, wiki_limits, wiki_share
from .config import Project

TEXT_BYTES = 2_000_000
RATE_MOST, RATE_SECONDS = 30, 3600
KEEP_SECONDS = 30 * 86400
LOG_MOST = 500
_OWN = re.compile(r"\s*<!--\s*askdb:.*")  # askdb's block markers: a peer may not write one
_ASSET = re.compile(r"\]\(assets/(?=[0-9a-f]{20}\.(?:png|jpg|gif|webp)\))")


class PeerError(wiki.WikiError):
    """A refusal for this PC's screen: a sentence, a status and a code."""

    def __init__(self, text: str, status: int = 400, code: str = "bad_request"):
        super().__init__(text)
        self.status, self.code = status, code


class Secrets(PeerError):
    def __init__(self):
        super().__init__("가려 보낸 비밀값이 있는 줄을 바꾸거나 지울 수 없습니다.", 400, "secrets")


def no(code: str, status: int = 0, **extra) -> peer_wire.Refused:
    return peer_wire.Refused(code, status, extra)


# --- what a peer sends -------------------------------------------------------------------------------

def checked_text(text) -> str:
    """The body as a save writes it; a refusal for front matter, askdb's markers and too much text."""
    if not isinstance(text, str):
        raise no("bad_request")
    if len(text) > TEXT_BYTES or len(text.encode("utf-8", "replace")) > TEXT_BYTES or wiki_limits.too_large(text):
        raise no("too_large")
    cleaned = wiki.CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).removeprefix("﻿")
    if wiki.split_front(cleaned)[0] or wiki_share._FRONT.match(cleaned):
        raise no("front_matter")
    if any(_OWN.fullmatch(line) for line in cleaned.split("\n")):
        raise no("front_matter")
    try:
        return wiki.saved_body(cleaned)
    except wiki.WikiError:
        raise no("bad_request") from None


def shared_now(project: Project, made: dict, rel: str) -> tuple[str, str] | None:
    """(sha of the item as shared now, its body without front matter); None when it cannot be shared."""
    got = peer_shares.note_bytes(project, rel, made["hide_sources"])
    if got is None:
        return None
    return hashlib.sha256(got[0]).hexdigest(), wiki.split_front(got[0].decode("utf-8", "replace"))[2]


def _lines(text: str) -> list[str]:
    return (text.rstrip("\n") + "\n").split("\n")


def _as_shared(project: Project, rel: str, hide: bool, lines: list[str]) -> list[str | None]:
    """Each line of the page as the shared note has it (None: left out)."""
    shown = wiki.masked_lines("\n".join(lines))[1]
    retired, pictures = wiki_share._retired(project), {}
    evidence, found, rest = set(), wiki_share.evidence_range(shown) if hide else None, 0
    while found:
        start, end = found
        evidence.update(range(rest + start + 1, rest + end))
        rest += end
        found = wiki_share.evidence_range(shown[rest:])
    out, number = [], 0
    for index, line in enumerate(shown):
        if wiki_share._AUTO.fullmatch(line):
            out.append(None)
            continue
        if index in evidence:
            line, number = peer_shares.evidence_line(line, number)
            if line is None:
                out.append(None)
                continue
        else:
            number = 0
        line = wiki_share._without_links(line)[0]
        out.append(peer_shares._links(line, rel, retired, pictures))
    return out


def merged(project: Project, made: dict, page: wiki.Page, shared: str, proposed: str) -> str:
    """The page's new body: the peer's changes from `shared` to `proposed`, laid on the page's own lines."""
    hide = made["hide_sources"]
    mine, theirs, was = _lines(wiki.held_body(page)), _lines(proposed), _lines(shared)
    as_shared = _as_shared(project, page.rel, hide, mine)
    keyed = [line if line is not None else f"\x00{i}" for i, line in enumerate(as_shared)]
    owner: dict[int, int] = {}  # line of the shared text -> line of the page
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, keyed, was, autojunk=False).get_opcodes():
        if tag == "equal" or tag == "replace" and i2 - i1 == j2 - j1:
            owner.update({j1 + k: i1 + k for k in range(i2 - i1)})
    mapped, out, done = set(owner.values()), [], 0

    def keep_unsent(upto: int) -> None:
        nonlocal done
        out.extend(mine[k] for k in range(done, upto) if k not in mapped)
        done = max(done, upto)

    depth = "../" * (len(page.rel.split("/")) - 1)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, was, theirs, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                if (at := owner.get(i1 + k)) is None:
                    out.append(theirs[j1 + k])
                    continue
                keep_unsent(at)
                out.append(mine[at])
                done = at + 1
            continue
        replaced = [owner[s] for s in range(i1, i2) if s in owner]
        if replaced:
            keep_unsent(replaced[0])
            keep_unsent(replaced[-1] + 1)
        new = theirs[j1:j2]
        if any(wiki.MASK in line for line in new):
            raise Secrets()  # a mask of the peer's own would be filled with a secret of this PC
        out.extend(_ASSET.sub(f"]({depth}assets/", line) for line in new)
    keep_unsent(len(mine))
    masked = wiki.masked_lines("\n".join(mine))[1]
    protected = [line for line, shown in zip(mine, masked) if line != shown]
    if hide:
        found = wiki_share.evidence_range(mine)
        protected += [mine[i] for i in range(*found) if mine[i].strip()] if found else []
    if Counter(protected) - Counter(out):
        raise Secrets()
    return "\n".join(out).rstrip("\n") + "\n"


# --- the log ------------------------------------------------------------------------------------------

def log_path(project: Project):
    return project.local / "peer" / "edits.json"


def log(project: Project) -> list[dict]:
    found = wiki.read_json(log_path(project)).get("edits")
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def _save_log(project: Project, entries: list[dict]) -> None:
    wiki.write_json(log_path(project), {"edits": entries[-LOG_MOST:]})


def _repeat(projects: list[Project], peer_id: str, key, now: float) -> dict | None:
    for project in projects:
        for entry in log(project):
            if entry.get("peer") == peer_id and entry.get("key") == key and now - entry.get("ts", 0) < KEEP_SECONDS:
                return entry
    return None


def _recent(projects: list[Project], peer_id: str, now: float) -> int:
    return sum(1 for p in projects for e in log(p) if e.get("peer") == peer_id and now - e.get("ts", 0) < RATE_SECONDS)


def _name(peer_id: str) -> str:
    record = peer.get_peer(peer_id)
    return record.get("name", "") if record else ""


# --- the level-4 write ---------------------------------------------------------------------------------

def write(project: Project, projects: list[Project], made: dict, peer_id: str, rel: str, body: dict,
          now: float) -> dict:
    """§7.3, under the project's edit lock (the caller's). {"sha": the item's new sha as it is shared}."""
    key = body.get("key")
    if not (isinstance(key, str) and len(key) == 32 and set(key) <= peer_wire.HEX64):
        raise no("bad_request")
    with wiki.lock(project):
        if done := _repeat(projects, peer_id, key, now):
            return {"sha": done["shared"]}
        if _recent(projects, peer_id, now) >= RATE_MOST:
            raise no("rate")
        current = shared_now(project, made, rel)
        if current is None:
            raise no("not_found")
        if body.get("base_sha") != current[0]:
            raise no("changed", sha=current[0])
        if wiki_fs.draft_info(project, rel):
            raise no("busy", 409)
        try:
            page = wiki.find(project, rel)
        except wiki.WikiError:
            raise no("not_found") from None
        if page.big:
            raise no("too_large")
        try:
            new = merged(project, made, page, current[1], checked_text(body.get("text")))
        except Secrets:
            raise no("secrets") from None
        if wiki.same_body(page, new):
            return {"sha": current[0]}
        old = wiki.sha(page.raw)
        meta = dict(page.meta) or {"title": page.title, "kind": page.kind}
        if not page.meta and page.kind == "note":
            meta.pop("kind")
        moment = peer_shares.iso(now)
        meta.update(updated=dt.date.today().isoformat(), peer_edit={"peer": peer_id, "at": moment, "sha": old})
        written = wiki.rewrite(page, meta, None, new)
        wiki_history.keep(project, page, "peer")  # an OSError here stops the write: undo needs the version
        wiki.write_file(page.path, written)
        wiki_assets.page_saved(project, page.rel, page.raw, written.encode("utf-8", "replace"))
        wiki.write_index(project)
        shared = shared_now(project, made, rel)
        sha = shared[0] if shared else ""
        entry = {"page": page.rel, "peer": peer_id, "at": moment, "ts": now, "key": key, "sha": wiki.sha(written),
                 "old": old, "shared": sha}
        _save_log(project, [*log(project), entry])
    peer.audit("write", peer=peer_id, name=_name(peer_id), project=project.root.name, share=made["id"],
               title=page.title, sha=sha, bytes=len(written.encode("utf-8", "replace")))
    return {"sha": sha}


# --- the person's screen -------------------------------------------------------------------------------

def _current_sha(project: Project, rel: str) -> str | None:
    try:
        return wiki.sha(wiki.find(project, rel).raw)
    except wiki.WikiError:
        return None


def edits(project: Project, who: str | None = None) -> list[dict]:
    """Level-4 writes, newest first. `can_undo`: the page is still what the peer left and the text before it
    is still kept."""
    out = []
    for entry in reversed(log(project)):
        if who and entry.get("peer") != who:
            continue
        rel = entry.get("page", "")
        can = not entry.get("undone") and _current_sha(project, rel) == entry.get("sha") \
            and wiki_history.find_sha(project, rel, entry.get("old", "")) is not None
        out.append({"page": rel, "peer": entry.get("peer", ""), "name": _name(entry.get("peer", "")),
                    "at": entry.get("at"), "sha": entry.get("sha"), "can_undo": can})
    return out


def undo(project: Project, rel: str, sha: str) -> None:
    """The kept text back, if the page is still the peer's; otherwise 409 changed (the screen opens the
    history)."""
    changed = PeerError("그 뒤에 문서가 바뀌어 되돌릴 수 없습니다. 이전 기록에서 확인하세요.", 409, "changed")
    with wiki.lock(project):
        entries = log(project)
        entry = next((e for e in reversed(entries)
                      if e.get("page") == rel and e.get("sha") == sha and not e.get("undone")), None)
        if entry is None or _current_sha(project, rel) != sha or wiki_fs.draft_info(project, rel):
            raise changed
        text = wiki_history.find_sha(project, rel, entry.get("old", ""))
        if text is None:
            raise changed
        page = wiki.find(project, rel)
        wiki_history.keep(project, page, "restore")
        wiki.write_file(page.path, text)
        wiki_assets.page_saved(project, page.rel, page.raw, text.encode("utf-8", "replace"))
        entry["undone"] = True
        _save_log(project, entries)
        wiki.write_index(project)
    peer.audit("undo", peer=entry.get("peer"), name=_name(entry.get("peer", "")), project=project.root.name,
               title=page.title)
