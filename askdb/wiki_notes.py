"""Comments and change requests (design wiki more §5): records beside the notes, in `local/`.

They are never part of a note, the warehouse, the search or the share file. The author is free text
with `id` null today; an edition with accounts fills it.
"""
from __future__ import annotations

import bisect
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

from . import wiki, wiki_fs
from .config import Project
from .ingest import redact

MAX_COMMENTS, MAX_REPLIES, MAX_BODY, MAX_QUOTE, MAX_CONTEXT, MAX_AUTHOR = 500, 50, 4000, 300, 60, 40
ID = re.compile(r"[0-9a-f]{12}")
MAX_PLACES = 2000
STATUS = ("open", "done")


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def text_of(value, most: int, what: str, empty: bool = False) -> str:
    """Plain text from a person: control characters out, trimmed, limited."""
    if not isinstance(value, str) or len(value) > 2 * most:
        raise wiki.WikiError(f"{what}: {most}자까지의 문자열이어야 합니다.")
    value = wiki.CONTROL.sub("", wiki.nfc(value.replace("\r\n", "\n"))).strip()
    if len(value) > most or not (value or empty):
        raise wiki.WikiError(f"{what}: {'' if empty else '1~'}{most}자여야 합니다.")
    return value


def author(name) -> dict:
    return {"name": " ".join(text_of(name or "", MAX_AUTHOR, "이름", empty=True).split()), "id": None}


# --- comments: one file a note -----------------------------------------------------------------

def folder(project: Project) -> Path:
    return project.local / "wiki-comments"


def path_of(project: Project, rel: str) -> Path:
    return folder(project) / f"{hashlib.sha256(wiki.nfc(rel).encode()).hexdigest()[:20]}.json"


def load(project: Project, rel: str) -> list[dict]:
    given = wiki.read_json(path_of(project, rel)).get("items")
    return [c for c in given if isinstance(c, dict) and isinstance(c.get("id"), str)
            and isinstance(c.get("body"), str)] if isinstance(given, list) else []


def store(project: Project, rel: str, items: list) -> None:
    path = path_of(project, rel)
    if not items:
        path.unlink(missing_ok=True)
        return
    wiki_fs.write_private(path, json.dumps({"v": 1, "path": wiki.nfc(rel), "items": items}, ensure_ascii=False))


MARKS = re.compile(r"!?\[([^\[\]\n]{0,300})\]\([^()\n]{0,500}\)|\[\[(?:[^\[\]|\n]{0,200}\|)?([^\[\]\n]{0,200})\]\]")
NOISE = re.compile(r"[*_~`|]+|^\s{0,3}(?:#{1,6}|>|[-+*]|\d{1,9}[.)])\s+(?:\[[ xX]\]\s+)?")


def plain(line: str) -> str:
    """A line of markdown about as it reads, so that words marked on the screen are found in it."""
    line = MARKS.sub(lambda m: m[1] if m[1] is not None else m[2], line)
    return " ".join(NOISE.sub(" ", line).split())


class Text:
    """A page's body as one run of words, with the line every character came from."""

    def __init__(self, body: str):
        words, self.starts, size = [], [], 0
        for number, line in enumerate(body.split("\n"), 1):
            shown = plain(line)
            if shown:
                self.starts.append((size, number))
                words.append(shown)
                size += len(shown) + 1
        self.all = " ".join(words)

        self.offsets = [start for start, _ in self.starts]

    def line(self, at: int) -> int:
        where = bisect.bisect_right(self.offsets, at)
        return self.starts[where - 1][1] if where else 1


def locate(text: Text, anchor: dict) -> int | None:
    """The line the quoted words are on now: with their context first, then the nearest to where
    they were. None: they are gone."""
    quote, before, after = (" ".join(str(anchor.get(k) or "").split()) for k in ("quote", "before", "after"))
    if not quote:
        return None
    was = anchor.get("line") if type(anchor.get("line")) is int else 1
    best, at, seen = None, text.all.find(quote), 0
    while at >= 0 and seen < MAX_PLACES:   # a quote of one common word: not every place of a long page
        seen += 1
        head, tail = text.all[max(0, at - len(before) - 2):at], text.all[at + len(quote):at + len(quote) + len(after) + 2]
        score = (bool(before) and before in head) + (bool(after) and after in tail)
        line = text.line(at)
        key = (-score, abs(line - was))
        if best is None or key < best[0]:
            best = (key, line)
        at = text.all.find(quote, at + 1)
    return best[1] if best else None


def anchor_of(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise wiki.WikiError("anchor: 객체여야 합니다.")
    out = {"quote": " ".join(text_of(value.get("quote"), MAX_QUOTE, "고른 글").split())}
    for key in ("before", "after"):
        out[key] = " ".join(text_of(value.get(key) or "", MAX_CONTEXT, key, empty=True).split())
    line = value.get("line")
    out["line"] = line if type(line) is int and 0 < line < 1_000_000 else 1
    return out


def masked(item: dict) -> dict:
    out = {**item, "body": redact(item["body"], keep_lines=True)[0]}
    if isinstance(item.get("anchor"), dict):
        out["anchor"] = {**item["anchor"], **{k: redact(str(item["anchor"].get(k) or ""))[0]
                                              for k in ("quote", "before", "after")}}
    if "replies" in item:
        out["replies"] = [masked(r) for r in item["replies"] if isinstance(r, dict) and isinstance(r.get("body"), str)]
    return out


def comments(project: Project, rel: str) -> list[dict]:
    """Every comment with `at` (the line now, or None) and `lost`, in the order of the text."""
    with wiki.lock(project):
        page = wiki.read_page(wiki.nfc(rel), wiki_fs.locate(project, rel, "page"))
        text = Text(wiki.redact(wiki.held_body(page), keep_lines=True)[0])
        out = []
        for item in load(project, rel):
            anchor = item.get("anchor") if isinstance(item.get("anchor"), dict) else None
            shown = masked(item)
            at = locate(text, shown["anchor"]) if anchor else None
            out.append({**shown, "at": at, "lost": bool(anchor) and at is None})
    out.sort(key=lambda c: (not c["lost"], c["at"] or 0, str(c.get("created"))))
    return out


def add(project: Project, rel: str, body, anchor=None, name="", reply_to: str | None = None) -> str:
    body, who = text_of(body, MAX_BODY, "댓글"), author(name)
    with wiki.lock(project):
        wiki_fs.locate(project, rel, "page")
        items = load(project, rel)
        made = {"id": secrets.token_hex(6), "author": who, "created": now(), "body": body}
        if reply_to is not None:
            parent = find(items, reply_to)
            replies = parent.setdefault("replies", [])
            if len(replies) >= MAX_REPLIES:
                raise wiki_fs.error(409, "full", f"답글은 {MAX_REPLIES}개까지입니다.")
            replies.append(made)
        else:
            if len(items) >= MAX_COMMENTS:
                raise wiki_fs.error(409, "full", f"댓글은 노트 하나에 {MAX_COMMENTS}개까지입니다.")
            items.append({**made, "edited": None, "status": "open", "anchor": anchor_of(anchor), "replies": []})
        store(project, rel, items)
    return made["id"]


def find(items: list, ident) -> dict:
    for item in items:
        if item["id"] == ident:
            return item
    raise wiki_fs.error(404, "not_found", "댓글을 찾을 수 없습니다.")


def change(project: Project, rel: str, ident: str, body=None, status=None) -> None:
    with wiki.lock(project):
        wiki_fs.locate(project, rel, "page")
        items = load(project, rel)
        item = find(items, ident)
        if body is not None:
            item["body"], item["edited"] = text_of(body, MAX_BODY, "댓글"), now()
        if status is not None:
            if status not in STATUS:
                raise wiki.WikiError("status 는 open, done 중 하나입니다.")
            item["status"] = status
        store(project, rel, items)


def delete(project: Project, rel: str, ident: str) -> None:
    with wiki.lock(project):
        wiki_fs.locate(project, rel, "page")
        items = load(project, rel)
        items.remove(find(items, ident))
        store(project, rel, items)


# --- what follows a note -----------------------------------------------------------------------

def held(project: Project) -> list[tuple[str, Path]]:
    """(rel, file) of every note that has comments."""
    try:
        files = [p for p in folder(project).iterdir() if p.name.endswith(".json")]
    except OSError:
        return []
    out = [(wiki.read_json(p).get("path"), p) for p in files]
    return [(rel, p) for rel, p in out if isinstance(rel, str)]


def follow(project: Project, mapped) -> None:
    """A rename or a move (`mapped(rel)` is the new rel, or None for a delete, which `to_trash` saw)."""
    follow_requests(project, mapped)
    for rel, file in held(project):
        target = mapped(rel)
        if target is None or target == rel:
            continue
        items = load(project, rel)
        store(project, target, items)
        if path_of(project, target) != file:
            file.unlink(missing_ok=True)


def under(rel: str, wanted: str) -> bool:
    return rel == wanted or rel.startswith(wanted + "/")


def to_trash(project: Project, item: Path, rel: str) -> None:
    """A deleted note's (or folder's) comments go into its trash item."""
    for held_rel, file in held(project):
        if under(held_rel, rel):
            (item / "comments").mkdir(exist_ok=True)
            os.replace(file, item / "comments" / file.name)


def from_trash(project: Project, item: Path, old: str, new: str) -> None:
    """Back with the note, under the name it has now."""
    source = item / "comments"
    if not wiki.real_folder(source, item):
        return
    for file in source.iterdir():
        if not (wiki.real_file(file) and file.name.endswith(".json")):
            continue
        data = wiki.read_json(file)
        rel, items = data.get("path"), data.get("items")
        if isinstance(rel, str) and isinstance(items, list) and under(rel, old):
            store(project, new + rel[len(old):], items)


# --- change requests: a proposed body for one note ---------------------------------------------

MAX_OPEN, MAX_NOTE, KEEP_DAYS = 50, 1000, 90
REQUEST = re.compile(r"r[0-9a-f]{10}")
FROM = ("file", "self")


def requests_folder(project: Project) -> Path:
    return project.local / "wiki-requests"


def request_files(project: Project) -> list[tuple[str, Path]]:
    try:
        return sorted((p.name[:-5], p) for p in requests_folder(project).iterdir()
                      if p.name.endswith(".json") and REQUEST.fullmatch(p.name[:-5]))
    except OSError:
        return []


def read_request(path: Path) -> dict | None:
    data = wiki.read_json(path)
    ok = all(isinstance(data.get(k), str) for k in ("id", "path", "base_sha", "base_body", "body", "status"))
    return data if ok else None


def write_request(project: Project, data: dict) -> None:
    wiki_fs.write_private(requests_folder(project) / f"{data['id']}.json", json.dumps(data, ensure_ascii=False))


def request_of(project: Project, ident: str) -> dict:
    for found, path in request_files(project):
        if found == ident and (data := read_request(path)):
            return data
    raise wiki_fs.error(404, "not_found", "변경 요청을 찾을 수 없습니다.")


def marker(line: str) -> bool:
    return line.startswith(wiki.MARK) or line.rstrip() == wiki.END


def lines_of(body: str) -> list[str]:
    return [line for line in body.rstrip("\n").split("\n") if not marker(line)]


def proposed(text) -> str:
    """A returned file's words as a note body: no front matter and no block markers, so that a
    request never changes a note's status, owner or sources."""
    if not isinstance(text, str) or len(text) > wiki.MAX_PAGE:
        raise wiki.WikiError(f"본문은 {wiki.MAX_PAGE:,}자까지입니다.")
    text = wiki.CONTROL.sub("", wiki.nfc(text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")))
    while (body := wiki.split_front(text)[2]) != text:
        text = body
    body = "\n".join(lines_of(text)).strip("\n")
    if not body.strip():
        raise wiki.WikiError("내용이 없습니다.")
    return body + "\n"


def request_add(project: Project, rel: str, text, source: str = "file", note="", name="") -> str:
    body = proposed(text)
    note, who = text_of(note or "", MAX_NOTE, "메모", empty=True), author(name)
    if source not in FROM:
        raise wiki.WikiError("from 은 file, self 중 하나입니다.")
    with wiki.lock(project):
        rel = wiki.nfc(rel)
        page = wiki.read_page(rel, wiki_fs.locate(project, rel, "page"))
        if page.kind == "index" or page.big:
            raise wiki.WikiError("이 문서에는 변경 요청을 만들 수 없습니다.")
        base = wiki.held_body(page)
        if lines_of(base.strip("\n") + "\n") == lines_of(body):
            raise wiki.WikiError("지금 문서와 다른 곳이 없습니다.")
        held = [read_request(p) for _, p in request_files(project)]
        if sum(d is not None and d["status"] == "open" for d in held) >= MAX_OPEN:
            raise wiki_fs.error(409, "full", f"열린 변경 요청은 {MAX_OPEN}개까지입니다.")
        ident = f"r{secrets.token_hex(5)}"
        write_request(project, {"v": 1, "id": ident, "path": rel, "title": page.title, "author": who, "from": source,
                                "note": note, "created": now(), "base_sha": wiki.sha(page.raw), "base_body": base,
                                "body": body, "status": "open", "closed": None})
    return ident


def requests(project: Project, today: dt.date | None = None) -> list[dict]:
    """Every request whose note is there, the open ones first; long closed ones are swept."""
    horizon = ((today or dt.date.today()) - dt.timedelta(days=KEEP_DAYS)).isoformat()
    out = []
    with wiki.lock(project):
        there = {rel for rel, _ in wiki._listing(project.wiki)}
        for _, path in request_files(project):
            data = read_request(path)
            if data is None:
                continue
            if data["status"] != "open" and str(data.get("closed") or "") < horizon:
                path.unlink(missing_ok=True)
                continue
            if data["path"] in there:
                out.append({**{k: data.get(k) for k in ("id", "path", "title", "author", "from", "created", "status")},
                            "note": redact(str(data.get("note") or ""), keep_lines=True)[0]})
    out.sort(key=lambda r: str(r["created"]), reverse=True)
    out.sort(key=lambda r: r["status"] != "open")
    return out


def hunks(base: str, body: str, current: str) -> list[dict]:
    """What the proposal changes against the text it was made from, placed in the current text.
    `at`: the range there, or None when those lines have changed since."""
    b, p, c = lines_of(base), lines_of(body), lines_of(current)
    same = difflib.SequenceMatcher(None, b, c).get_matching_blocks()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, b, p).get_opcodes():
        if tag == "equal":
            continue
        at = next(((i1 - x.a + x.b, i2 - x.a + x.b) for x in same
                   if x.size and x.a <= i1 and i2 <= x.a + x.size), None)
        out.append({"n": len(out), "old": b[i1:i2], "new": p[j1:j2], "at": at})
    return out


def current_of(project: Project, data: dict) -> tuple[wiki.Page, str]:
    rel = data["path"]
    page = wiki.read_page(rel, wiki_fs.locate(project, rel, "page"))
    return page, wiki.held_body(page)


def request_view(project: Project, ident: str) -> dict:
    with wiki.lock(project):
        data = request_of(project, ident)
        page, current = current_of(project, data)

        def shown(lines):
            return redact("\n".join(lines), keep_lines=True)[0].split("\n") if lines else []

        return {**{k: data.get(k) for k in ("id", "path", "title", "author", "from", "created", "status")},
                "note": redact(str(data.get("note") or ""), keep_lines=True)[0],
                "sha": wiki.sha(page.raw), "changed": wiki.sha(page.raw) != data["base_sha"],
                "hunks": [{"n": h["n"], "old": shown(h["old"]), "new": shown(h["new"]),
                           "applies": h["at"] is not None, "line": h["at"][0] + 1 if h["at"] else None}
                          for h in hunks(data["base_body"], data["body"], current)]}


def applied(current: str, chosen: list[dict]) -> str:
    """`current` with the chosen hunks in place; its block markers stay where they were."""
    lines, marks = [], []
    for line in current.rstrip("\n").split("\n"):
        if marker(line):
            marks.append([len(lines), line])
        else:
            lines.append(line)
    for h in sorted(chosen, key=lambda h: h["at"], reverse=True):
        start, end = h["at"]
        for mark in marks:
            if mark[0] >= end:
                mark[0] += len(h["new"]) - (end - start)
            elif mark[0] > start:
                mark[0] = start + len(h["new"])
        lines[start:end] = h["new"]
    for index, line in reversed(marks):
        lines.insert(index, line)
    return "\n".join(lines) + "\n"


def request_accept(project: Project, ident: str, sha: str, picks=None) -> str:
    """Saved through `wiki.save_page`, so a note changed since it was looked at is a conflict."""
    with wiki.lock(project):
        data = request_of(project, ident)
        if data["status"] != "open":
            raise wiki_fs.error(409, "closed", "이미 처리한 요청입니다.")
        _, current = current_of(project, data)
        every = hunks(data["base_body"], data["body"], current)
        if picks is not None and not (isinstance(picks, list) and all(type(n) is int for n in picks)):
            raise wiki.WikiError("picks: 번호 목록이어야 합니다.")
        chosen = [h for h in every if h["at"] is not None and (picks is None or h["n"] in picks)]
        if not chosen:
            raise wiki.WikiError("반영할 수 있는 부분이 없습니다.")
        wiki.save_page(project, data["path"], sha, applied(current, chosen), request=True)
        data.update(status="accepted" if len(chosen) == len(every) else "partly", closed=now())
        write_request(project, data)
    return data["status"]


def request_reject(project: Project, ident: str) -> None:
    with wiki.lock(project):
        data = request_of(project, ident)
        if data["status"] != "open":
            raise wiki_fs.error(409, "closed", "이미 처리한 요청입니다.")
        data.update(status="rejected", closed=now())
        write_request(project, data)


def follow_requests(project: Project, mapped) -> None:
    for _, path in request_files(project):
        data = read_request(path)
        target = mapped(data["path"]) if data else None
        if target is not None and target != data["path"]:
            write_request(project, {**data, "path": target})


def open_requests(project: Project) -> dict[str, int]:
    """{rel: how many open requests} for the list."""
    out: dict[str, int] = {}
    for _, path in request_files(project):
        data = read_request(path)
        if data and data["status"] == "open":
            out[data["path"]] = out.get(data["path"], 0) + 1
    return out
