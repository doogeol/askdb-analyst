"""Issues, pull requests and Projects v2 as Markdown documents. Pure text: no clock, no network.

Everything here came from the API and is untrusted: it is written as plain document text (front matter
through `json.dumps`, board cards through `schedule.item_lines`) and never read as an instruction.
File names are made of integers and `slug()` only. `write_if_changed` is the one function that writes.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import unicodedata
from pathlib import Path

from . import osdep, schedule

PREFIX = "github/"          # where the documents stand for ingest (`github-api/` on a clash: the text only names it)
BODY_CHARS, COMMENT_CHARS, DOC_BYTES = 300_000, 60_000, 900_000
CUT = "… 크기 한도로 줄였습니다"
MAX_CARDS, MAX_SECTIONS, MAX_TITLE = 500, 20, 200
EXTRA_DONE = {"done", "complete", "completed", "closed", "shipped", "released", "finished", "resolved",
              "완료", "끝", "종료", "배포 완료", "해결"}
PRIORITY_NAMES = {"priority", "우선순위", "우선 순위"}
HIGH = {"p0", "p1", "high", "urgent", "critical", "긴급", "높음", "상"}
MID = {"p2", "medium", "normal", "보통", "중"}
LOW = {"p3", "p4", "low", "낮음", "하"}


# --- names -----------------------------------------------------------------------------------------------------

def slug(title) -> str:
    """NFC; [0-9A-Za-z가-힣_-] stay, every other run becomes "-"; at most 40 characters; may be empty."""
    text = unicodedata.normalize("NFC", str(title if title is not None else ""))
    out = re.sub(r"[^0-9A-Za-z가-힣_-]+", "-", text).strip("-")
    return out[:40].strip("-")


def _number(number) -> int:
    if type(number) is not int or number < 0:
        raise ValueError("number must be an int")
    return number


def issue_file(kind: str, number, title) -> str:
    """"issues/0123-slug.md" or "pulls/0045-slug.md"; the number leads, so no name is reserved or dots only."""
    name = slug(title)
    folder = "pulls" if kind == "pull" else "issues"
    return f"{folder}/{_number(number):04d}{'-' + name if name else ''}.md"


def project_file(number, title) -> str:
    name = slug(title)
    return f"projects/{name}-{_number(number)}.md" if name else f"projects/{_number(number)}.md"


# --- text helpers ------------------------------------------------------------------------------------------------

def _text(value) -> str:
    """Untrusted text: line ends unified, no NUL or other control character but tab and newline."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127))


def _cut_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    return text if len(raw) <= limit else raw[:max(limit, 0)].decode("utf-8", "ignore")


def _value(value) -> str:
    """One front matter value: JSON on one line."""
    return json.dumps(value, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _line(value) -> str:
    return schedule.one_line(_text(value))


def _cell(value, most: int = 160) -> str:
    text = _line(value).replace("\\", "\\\\").replace("|", "\\|")
    return (text[:most] + "…") if len(text) > most else text


def _names(items) -> list[str]:
    return [str(x) for x in items or [] if x]


# --- issues -------------------------------------------------------------------------------------------------------

def issue_md(issue: dict, comments: list[dict]) -> str:
    number = _number(issue["number"])
    kind = "pull" if issue.get("kind") == "pull" else "issue"
    keys = [("github", kind), ("number", number), ("title", _line(issue.get("title"))), ("state", issue.get("state"))]
    if issue.get("state_reason"):
        keys.append(("state_reason", issue["state_reason"]))
    if kind == "pull":
        keys += [("merged", bool(issue.get("merged"))), ("draft", bool(issue.get("draft")))]
    keys += [("author", issue.get("author")), ("assignees", _names(issue.get("assignees"))),
             ("labels", _names(issue.get("labels"))), ("milestone", issue.get("milestone")),
             ("created", issue.get("created")), ("updated", issue.get("updated")), ("closed", issue.get("closed")),
             ("comments", int(issue.get("comments") or 0)), ("reactions", int(issue.get("reactions") or 0)),
             ("url", issue.get("url"))]
    if kind == "pull":
        keys += [("base", issue.get("base")), ("head", issue.get("head")), ("merged_at", issue.get("merged_at"))]
    head = "---\n" + "".join(f"{key}: {_value(value)}\n" for key, value in keys) + "---\n\n"
    head += f"# #{number} {_line(issue.get('title'))}\n\n"
    room = DOC_BYTES - len(head.encode("utf-8")) - 600
    body = _text(issue.get("body")) or "(본문 없음)"
    cut = False
    if len(body) > BODY_CHARS:
        body, cut = body[:BODY_CHARS], True
    limit = max(room * 7 // 10, 1000)
    if len(body.encode("utf-8")) > limit:
        body, cut = _cut_bytes(body, limit), True
    out = [head, body.rstrip("\n"), "\n"]
    used = len("".join(out).encode("utf-8"))
    kept = 0
    ordered = sorted(comments, key=lambda c: (str(c.get("created") or ""), c.get("id") or 0))
    block = [f"\n## 댓글 ({len(ordered)})\n"]
    used += len(block[0].encode("utf-8"))
    for one in ordered:
        text = _text(one.get("body"))
        shortened = len(text) > COMMENT_CHARS
        text = text[:COMMENT_CHARS]
        piece = f"\n### @{_line(one.get('author')) or '?'} · {_line(one.get('created'))}\n\n{text.rstrip(chr(10))}"
        piece += f"\n{CUT}\n" if shortened else "\n"
        size = len(piece.encode("utf-8"))
        if used + size > DOC_BYTES - 300:
            break
        block.append(piece)
        used += size
        kept += 1
    if ordered:
        out += block
    omitted = len(ordered) - kept
    if cut or omitted:
        out.append(f"\n{CUT}" + (f" (댓글 {omitted}개 생략)" if omitted else "") + "\n")
    return "".join(out)


def _status(item: dict) -> str:
    if item.get("kind") == "pull":
        return "merged" if item.get("merged") else item.get("state") or ""
    return item.get("state") or ""


def index_md(items: list[dict], labels: list[dict] | None = None) -> str:
    """README-issues.md: open first, then by number, newest first. `items` carry the summary of each document."""
    rows = sorted(items, key=lambda i: (i.get("state") != "open", -int(i["number"])))
    out = ["# 이슈·PR 목록", "", f"이슈와 PR {len(rows)}건. 각 문서의 본문과 댓글은 아래 문서에 있습니다.", "",
           "| 번호 | 제목 | 상태 | 담당 | 라벨 | 마일스톤 | 수정일 | 문서 |", "|---|---|---|---|---|---|---|---|"]
    for item in rows:
        mark = f"#{item['number']}" + (" (PR)" if item.get("kind") == "pull" else "")
        out.append("| " + " | ".join([
            mark, _cell(item.get("title")), _cell(_status(item)), _cell(", ".join(_names(item.get("assignees")))),
            _cell(", ".join(_names(item.get("labels")))), _cell(item.get("milestone")),
            _cell(str(item.get("updated") or "")[:10]), _cell(PREFIX + str(item.get("file") or ""))]) + " |")
    if labels:
        out += ["", "## 라벨", "", "| 라벨 | 설명 |", "|---|---|"]
        out += [f"| {_cell(x.get('name'))} | {_cell(x.get('description'))} |" for x in labels[:500]]
    return _cut_bytes("\n".join(out), DOC_BYTES) + "\n"


def milestones_md(meta: dict) -> str:
    rows = [m for m in meta.get("milestones") or [] if isinstance(m, dict)]
    out = ["# 마일스톤", "", "| 번호 | 제목 | 상태 | 마감 | 열림 | 닫힘 | 설명 |", "|---|---|---|---|---|---|---|"]
    for m in sorted(rows, key=lambda m: (m.get("state") != "open", int(m.get("number") or 0))):
        out.append("| " + " | ".join([
            str(int(m.get("number") or 0)), _cell(m.get("title")), _cell(m.get("state")),
            _cell(str(m.get("due") or "")[:10]), str(int(m.get("open") or 0)), str(int(m.get("closed") or 0)),
            _cell(m.get("description"), 300)]) + " |")
    return "\n".join(out) + "\n"


def releases_md(meta: dict) -> str:
    out = ["# 릴리스", ""]
    for r in (meta.get("releases") or [])[:300]:
        if not isinstance(r, dict):
            continue
        flags = " · ".join(x for x, on in (("초안", r.get("draft")), ("사전 릴리스", r.get("prerelease"))) if on)
        out += [f"## {_line(r.get('name') or r.get('tag')) or '(이름 없음)'}", "",
                f"- 태그: {_line(r.get('tag'))}", f"- 날짜: {_line(r.get('published'))}",
                f"- 작성: {_line(r.get('author'))}" + (f"\n- 표시: {flags}" if flags else ""), ""]
        body = _text(r.get("body")).strip()
        if body:
            out += [body[:20000] + (f"\n{CUT}" if len(body) > 20000 else ""), ""]
    return _cut_bytes("\n".join(out), DOC_BYTES) + "\n"


# --- projects -----------------------------------------------------------------------------------------------------

def priority_of(name) -> str | None:
    key = re.sub(r"^[^\w가-힣]+", "", str(name or "").strip().casefold())
    return "high" if key in HIGH else "mid" if key in MID else "low" if key in LOW else None


def _fields(project: dict) -> list[dict]:
    return [f for f in project.get("fields") or [] if isinstance(f, dict) and f.get("name")]


def _status_field(project: dict) -> dict | None:
    singles = [f for f in _fields(project) if f.get("type") == "single"]
    named = [f for f in singles if str(f["name"]).casefold() in ("status", "상태")]
    return (named or singles or [None])[0]


def _val(item: dict, field: dict | None):
    one = (item.get("values") or {}).get(field["name"]) if field else None
    return one.get("v") if isinstance(one, dict) else None


def _dates(project: dict, item: dict) -> tuple[str | None, str | None]:
    """(start, end): the first date field the item has, else its iteration."""
    for f in _fields(project):
        if f.get("type") == "date":
            day = _val(item, f)
            if schedule.valid_date(day):
                return None, day
    for f in _fields(project):
        if f.get("type") == "iteration":
            it = _val(item, f)
            if isinstance(it, dict) and schedule.valid_date(it.get("start")):
                try:
                    days = max(int(it.get("days") or 1), 1)
                    end = (dt.date.fromisoformat(it["start"]) + dt.timedelta(days=days - 1)).isoformat()
                except (ValueError, OverflowError):
                    return None, it["start"]
                return (it["start"], end) if schedule.valid_date(end) and end > it["start"] else (None, it["start"])
    return None, None


def _title(item: dict) -> str:
    if item.get("number") is not None and item.get("kind") in ("issue", "pull"):
        head = f"#{item['number']}" if not item.get("repo") or item.get("local") else f"{item['repo']}#{item['number']}"
        text = f"{head} {_line(item.get('title'))}".strip()
    else:
        text = _line(item.get("title")) or "(제목 없음)"
    return text[:MAX_TITLE]


def _doc(item: dict, known: dict[int, str]) -> str | None:
    if item.get("local") and item.get("number") in known:
        return PREFIX + known[item["number"]]
    return None


def _values(project: dict, item: dict) -> list[tuple[str, dict]]:
    """(field name, value) of the item: the fields of the schema in its order, then any the schema did not list."""
    have = {k: v for k, v in (item.get("values") or {}).items() if isinstance(v, dict)}
    order = [f["name"] for f in _fields(project) if f["name"] in have]
    return [(name, have[name]) for name in order + [k for k in have if k not in order]]


def _users(project: dict, item: dict) -> list[str]:
    return [p for _, one in _values(project, item) if one.get("t") == "users" for p in _names(one.get("v"))]


def _card(project: dict, item: dict, index: int, known: dict[int, str]) -> dict:
    status = _status_field(project)
    notes = []
    doc = _doc(item, known)
    if doc:
        notes.append(doc)
    if item.get("kind") == "draft" and _line(item.get("body")):
        notes.append(_line(item["body"])[:200])
    priority, people, labels = None, [], []
    for name, one in _values(project, item):
        if status and name == status["name"]:
            continue
        kind, value = one.get("t"), one.get("v")
        if kind == "single" and str(name).casefold() in PRIORITY_NAMES:
            priority = priority_of(value)
            if priority is None and value:
                notes.append(f"{name}: {value}")
        elif kind == "users":
            people += _names(value)
        elif kind == "labels":
            labels += _names(value)
        elif kind in ("text", "number", "single", "milestone", "repo"):
            if value not in (None, ""):
                shown = int(value) if kind == "number" and float(value) == int(float(value)) else value
                notes.append(f"{name}: {_line(shown)[:200]}")
        elif kind == "iteration" and isinstance(value, dict):
            notes.append(f"{name}: {_line(value.get('title'))}")
    start, end = _dates(project, item)
    fields = {"title": _title(item), "assignees": people, "labels": labels, "start": start, "end": end,
              "priority": priority, "id": f"i{item['number']}" if item.get("local") and item.get("number") is not None
              else f"x{index}", "notes": notes[:8]}
    return fields


def _done(name: str) -> bool:
    return str(name).strip().casefold() in schedule.DONE_NAMES


def _limit(sections: list[list], done_name: str | None) -> tuple[list[list], int]:
    """Sections as [name, [(order, card)…]]: at most 20 sections (the 19 largest, then `기타`) and 500 cards
    (done cards go first, then the oldest). Returns them and how many cards were left out."""
    if len(sections) > MAX_SECTIONS:
        by_size = sorted(range(len(sections)), key=lambda k: (-len(sections[k][1]), k))[:MAX_SECTIONS - 1]
        keep = sorted(by_size)
        rest = [pair for k, sec in enumerate(sections) if k not in keep for pair in sec[1]]
        sections = [sections[k] for k in keep] + [["기타", sorted(rest, key=lambda p: p[0])]]
    total = sum(len(s[1]) for s in sections)
    over = total - MAX_CARDS
    left_out = 0
    if over > 0:
        def finished(sec) -> bool:
            return _done(sec[0]) or (done_name is not None and sec[0] == done_name)
        pool = [(0 if finished(sec) else 1, order, k) for k, sec in enumerate(sections) for order, _ in sec[1]]
        pool.sort()
        gone = {(k, order) for _, order, k in pool[:over]}
        sections = [[sec[0], [p for p in sec[1] if (k, p[0]) not in gone]] for k, sec in enumerate(sections)]
        left_out = over
    return sections, left_out


def _block(lang: str, title: str, sections: list[list], done_name: str | None) -> str:
    out = [f"```{lang}"]
    if _line(title):
        out.append(f"제목: {_line(title)[:200]}")
    if done_name and not _done(done_name):
        out.append(f"완료: {_line(done_name)}")
    for name, cards in sections:
        out.append(f"## {_line(name)[:100] or '항목'}")
        for _, card in cards:
            out += schedule.item_lines(card)
    out.append("```")
    return "\n".join(out)


def _fit(lang: str, title: str, sections: list[list], done_name: str | None) -> tuple[str, int]:
    """The block, small enough for the editor's limit (200,000 characters): notes shrink first, then the last cards go."""
    text, dropped = _block(lang, title, sections, done_name), 0
    if len(text) <= schedule.MAX_BODY - 4000:
        return text, 0
    sections = [[n, [(o, {**c, "notes": [x[:120] for x in c["notes"][:2]], "title": c["title"][:120]}) for o, c in cs]]
                for n, cs in sections]
    text = _block(lang, title, sections, done_name)
    while len(text) > schedule.MAX_BODY - 4000 and any(cs for _, cs in sections):
        for _, cs in sections:  # one card from the end of every section, so no column is emptied first
            if cs:
                cs.pop()
                dropped += 1
        text = _block(lang, title, sections, done_name)
    return text, dropped


def project_md(project: dict, items: list[dict], known: dict[int, str]) -> str:
    title = _line(project.get("title")) or f"프로젝트 {project.get('number')}"
    out = [f"# {title}", ""]
    if _line(project.get("description")):
        out += [_text(project["description"]).strip(), ""]
    if project.get("url"):
        out += [f"주소: {_line(project['url'])}", ""]
    views = [v for v in project.get("views") or [] if isinstance(v, dict) and v.get("name")]
    if views:
        out += ["## 보기", ""] + [f"- {_line(v['name'])} ({_line(v.get('layout'))})" for v in views] + [""]
    fields = _fields(project)
    out += ["## 필드", "", "| 이름 | 종류 | 선택지 |", "|---|---|---|"]
    for f in fields:
        choices = f.get("options") or [i.get("title") for i in f.get("iterations") or []]
        out.append(f"| {_cell(f['name'])} | {_cell(f.get('type'))} | {_cell(', '.join(_names(choices)), 300)} |")
    out.append("")

    status = _status_field(project)
    shown = [(k, item) for k, item in enumerate(items) if not item.get("archived")]
    cards = [(k, item, _card(project, item, k, known)) for k, item in shown]
    names = [str(o) for o in (status or {}).get("options") or []] if status else []
    for _, item, _c in cards:
        value = _val(item, status)
        if isinstance(value, str) and value and value not in names:
            names.append(value)
    if not status:
        names = ["항목"]
    pick = {n: [] for n in names}
    blank = []
    for k, item, card in cards:
        value = _val(item, status) if status else "항목"
        (pick[value] if value in pick else blank).append((k, card))
    sections = [[n, pick[n]] for n in names]
    if blank:
        sections.append(["상태 없음", blank])
    done_name = next((n for n in names if _done(n)), None) or next(
        (n for n in names if n.strip().casefold() in EXTRA_DONE), None)
    limited, left = _limit(sections, done_name)
    block, more = _fit("kanban", title, limited, done_name)
    out += [block, ""]
    skipped = len(items) - len(shown) + left + more
    if skipped:
        out += [f"보드에 싣지 못한 항목 {skipped}개", ""]

    dated = [(k, item, card) for k, item, card in cards if card["start"] or card["end"]]
    if dated:
        iteration = next((f for f in fields if f.get("type") == "iteration"), None)
        groups: dict[str, list] = {}
        if iteration:
            order = sorted((i for i in iteration.get("iterations") or [] if isinstance(i, dict)),
                           key=lambda i: str(i.get("start") or ""))
            groups = {str(i.get("title")): [] for i in order}
        for k, item, card in dated:
            if iteration:
                value = _val(item, iteration)
                name = str(value.get("title")) if isinstance(value, dict) else "반복 없음"
            else:
                name = _val(item, status) if status and _val(item, status) else "상태 없음"
            groups.setdefault(name, []).append((k, card))
        rows = [[n, c] for n, c in groups.items() if c]
        limited_t, left_t = _limit(rows, done_name)
        block, more = _fit("timeline", title, limited_t, done_name)
        out += [block, ""]
        if left_t + more:
            out += [f"타임라인에 싣지 못한 항목 {left_t + more}개", ""]

    out += ["## 항목", "", "| 번호 | 제목 | 상태 | 담당 | 문서 | 주소 |", "|---|---|---|---|---|---|"]
    for k, item in enumerate(items):
        if item.get("kind") in ("issue", "pull") and item.get("number") is not None:
            mark = (f"#{item['number']}" if item.get("local") else f"{_line(item.get('repo'))}#{item['number']}")
        else:
            mark = "초안" if item.get("kind") == "draft" else "-"
        people = _users(project, item)
        state = _val(item, status) if status else None
        state = (state or _status(item) or "") + (" (보관됨)" if item.get("archived") else "")
        out.append("| " + " | ".join([_cell(mark), _cell(item.get("title")), _cell(state), _cell(", ".join(people)),
                                      _cell(_doc(item, known) or ""), _cell(item.get("url"))]) + " |")
    return _cut_bytes("\n".join(out), DOC_BYTES) + "\n"


# --- writing ------------------------------------------------------------------------------------------------------

def write_if_changed(path: Path, text: str) -> bool:
    """Write `text` (UTF-8, \\n) through a temp file unless the bytes are what is there. True when written."""
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "wb") as file:
        file.write(data)
    osdep.replace(temp, path)
    return True


def remove(path: Path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
