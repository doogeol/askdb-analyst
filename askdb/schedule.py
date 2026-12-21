"""Schedule blocks of a note: ```kanban and ```timeline (design-boards.md).

One plain-text grammar, one model (`Model`), two fence names. The text is the truth: `parse` is total
(no input fails), keeps every line as written, and `serialise(parse(x)) == x` byte for byte for any `x`.
Edits are text operations (`edit` -> `{at, del, ins}`, minimal: only what the operation names changes),
`canonical` writes the form new lines, the first edit of a foreign body and the AI's repaired output use.

No clock and no I/O here, except `gather` (reads the wiki's pages): every date arithmetic works on day
numbers of `YYYY-MM-DD` strings and `today` is always an argument. static/schedule.js mirrors the
grammar part of this module rule by rule; tests/schedule_cases.json holds the cases both must pass.
Regular expressions use explicit ASCII classes (never `\\s`, `\\d`, `\\w`, `.`) so that Python and
JavaScript read a line alike. Lengths are counted in code points.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field

LANGS = ("kanban", "timeline")
MAX_ITEMS, MAX_SECTIONS, MAX_CHECKS, MAX_BODY, MAX_LINE = 500, 20, 20, 200_000, 2000
SP = " \t"
KEYS = {"제목": "title", "title": "title", "보기": "view", "view": "view", "단위": "zoom", "zoom": "zoom",
        "완료": "done", "done": "done"}
KEY_ORDER = ("title", "view", "zoom", "done")
KEY_WORD = {"title": "제목", "view": "보기", "zoom": "단위", "done": "완료"}
VIEWS = {"보드": "board", "board": "board", "kanban": "board", "칸반": "board", "타임라인": "timeline",
         "timeline": "timeline", "간트": "timeline", "gantt": "timeline", "표": "table", "table": "table"}
VIEW_WORD = {"board": "보드", "timeline": "타임라인", "table": "표"}
ZOOMS = {"일": "day", "day": "day", "주": "week", "week": "week", "월": "month", "month": "month",
         "분기": "quarter", "quarter": "quarter"}
ZOOM_WORD = {"day": "일", "week": "주", "month": "월", "quarter": "분기"}
PRIORITIES = {"높음": "high", "보통": "mid", "낮음": "low", "high": "high", "mid": "mid", "low": "low", "긴급": "high"}
PRIORITY_WORD = {"high": "높음", "mid": "보통", "low": "낮음"}
DONE_NAMES = ("완료", "끝", "done")
ID_CLASS = "[A-Za-z0-9가-힣_-]"

_ID = re.compile(f"^{ID_CLASS}{{1,24}}$")
_SECTION = re.compile(r"^#{1,3}[ \t]+")
_BRACKET = re.compile(r"^\[([^\[\]]+)\][ \t]*$")
_ITEM = re.compile(r"^[-*][ \t]+")
_BOX = re.compile(r"^\[([ xX])\](?:[ \t]+|$)")
_MILE = re.compile(r"^(?:◆|<>)(?:[ \t]+|$)")
_CHECK = re.compile(r"^[-*][ \t]+\[([ xX])\](?:[ \t]+|$)")
_NOTE = re.compile(r"^메모[ \t]*:[ \t]*")
_LINK_LINE = re.compile(r"^\[\[([^\[\]]{1,200})\]\][ \t]*$")
_LINK = re.compile(r"^\[\[([^\[\]]{1,200})\]\]$")
_AFTER = re.compile(f"^<\\^({ID_CLASS}{{1,24}})$")
_DATE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})(?:~([0-9]{4}-[0-9]{2}-[0-9]{2}))?$")
_ISO = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_PERCENT = re.compile(r"^([0-9]{1,3})%$")


# --- small text helpers (the same words in schedule.js) -------------------------------------------------

def alow(text: str) -> str:
    """ASCII-only lower case: `str.lower` differs between languages for some letters."""
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in text)


def trim(text: str) -> str:
    """Spaces and tabs off both ends (never `str.strip`: it also takes other white space)."""
    a, b = 0, len(text)
    while a < b and text[a] in SP:
        a += 1
    while b > a and text[b - 1] in SP:
        b -= 1
    return text[a:b]


def one_line(text) -> str:
    """Single-line text: every line break becomes a space, then trimmed."""
    return trim("".join(" " if c in "\r\n\u2028\u2029" else c for c in str(text if text is not None else "")))


def _blank(text: str) -> bool:
    return all(c in SP for c in text)


def _lead(text: str) -> tuple[int, int]:
    """(width of the leading white space, tabs counting 4; its length)."""
    width = i = 0
    while i < len(text) and text[i] in SP:
        width += 4 if text[i] == "\t" else 1
        i += 1
    return width, i


# --- dates (day numbers; no clock) ------------------------------------------------------------------------

def valid_date(text) -> bool:
    found = _ISO.match(text) if isinstance(text, str) else None
    if not found:
        return False
    y, m, d = int(found[1]), int(found[2]), int(found[3])
    if not (1900 <= y <= 2199 and 1 <= m <= 12):
        return False
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    return 1 <= d <= (29 if leap else 28) if m == 2 else 1 <= d <= (30 if m in (4, 6, 9, 11) else 31)


def day_number(text: str) -> int:
    """Days since 0001-01-01 of an ISO date (`date.toordinal`)."""
    return dt.date(int(text[:4]), int(text[5:7]), int(text[8:10])).toordinal()


def day_of(number: int) -> str:
    return dt.date.fromordinal(number).isoformat()


# --- the model ----------------------------------------------------------------------------------------------

@dataclass
class Tok:
    kind: str       # assignee label date priority progress id after link
    a: int          # span in the line
    b: int
    extra: bool = False  # a repeated single-value token: kept, not used


@dataclass
class Sub:
    kind: str       # check note unknown
    line: int
    text: str = ""  # the whole line (unknown) or the text of a check / note
    done: bool = False
    box: int = -1   # index of the box character of a check
    a: int = 0      # span of the text in the line
    b: int = 0


@dataclass
class Item:
    line: int
    last: int
    section: int
    indent: int = 0
    title: str = ""        # as written
    shown: str = ""        # the backslash of an escaped token-like word dropped
    checked: bool | None = None
    milestone: bool = False
    assignees: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    start: str | None = None
    end: str | None = None
    priority: str | None = None
    progress: int | None = None
    id: str | None = None
    after: list = field(default_factory=list)
    link: str | None = None
    subs: list = field(default_factory=list)
    warn: list = field(default_factory=list)
    toks: list = field(default_factory=list)
    bullet_end: int = 0
    box: int = -1          # index of the x / space of the item's own box
    box_end: int = 0
    mile: tuple | None = None
    text_start: int = 0
    title_span: tuple = (0, 0)
    link_at: tuple | None = None   # ("tok", a, b) | ("sub", line, a, b): where the link's inner text stands

    @property
    def checks(self) -> list:
        return [s for s in self.subs if s.kind == "check"]

    @property
    def notes(self) -> list:
        return [s for s in self.subs if s.kind == "note"]


@dataclass
class Section:
    name: str
    line: int          # -1 for a virtual one (a foreign body)
    a: int = 0         # span of the name in its line
    b: int = 0
    done: bool = False


@dataclass
class Meta:
    key: str
    line: int
    a: int             # span of the value in its line
    b: int
    value: str


@dataclass
class Model:
    lang: str = "kanban"
    form: str = "native"
    rows: list = field(default_factory=list)       # [[text, eol]]: "\n", "\r\n", "" (the last line)
    meta: dict = field(default_factory=lambda: {"title": None, "view": None, "zoom": None, "done": None})
    metas: list = field(default_factory=list)
    sections: list = field(default_factory=list)
    items: list = field(default_factory=list)
    unknown: list = field(default_factory=list)
    skip: list = field(default_factory=list)       # lines of a foreign table that are neither rows nor unknown
    body: str = ""


def _split(body: str) -> list:
    parts = body.split("\n")
    rows = []
    for n, part in enumerate(parts):
        if n == len(parts) - 1:
            rows.append([part, ""])
        elif part.endswith("\r"):
            rows.append([part[:-1], "\r\n"])
        else:
            rows.append([part, "\n"])
    return rows


def serialise(model: Model) -> str:
    return "".join(text + eol for text, eol in model.rows)


# --- tokens --------------------------------------------------------------------------------------------------

def _words(s: str, start: int) -> list:
    out, i, n = [], start, len(s)
    while i < n:
        while i < n and s[i] in SP:
            i += 1
        if i >= n:
            break
        a = j = i
        if s.startswith("[[", a):
            close = s.find("]]", a + 2)
            if close != -1:
                j = close + 2
        while j < n and s[j] not in SP:
            j += 1
        out.append((a, j))
        i = j
    return out


def _token(w: str):
    """(kind, value) when the word is a trailing token, else None."""
    c, n = w[0], len(w)
    if c == "@":
        return ("assignee", w[1:]) if 2 <= n <= 41 else None
    if c == "#":
        return ("label", w[1:]) if 2 <= n <= 31 else None
    if c == "^":
        return ("id", w[1:]) if _ID.match(w[1:]) else None
    if c == "<":
        found = _AFTER.match(w)
        return ("after", found[1]) if found else None
    if c == "!":
        key = PRIORITIES.get(alow(w[1:]))
        return ("priority", key) if key else None
    if c == "[":
        found = _LINK.match(w)
        return ("link", trim(found[1])) if found and trim(found[1]) else None
    if c in "0123456789":
        found = _PERCENT.match(w)
        if found:
            return ("progress", int(found[1])) if int(found[1]) <= 100 else None
        found = _DATE.match(w)
        if found and valid_date(found[1]) and (found[2] is None or valid_date(found[2])):
            return ("date", (found[1], found[2]))
    return None


def _token_like(word: str) -> bool:
    return bool(word) and _token(word) is not None


def unescape(title: str) -> str:
    """A token-like word written with a leading backslash (`\\#1`) shows without it."""
    out, last = [], 0
    for a, b in _words(title, 0):
        if title[a] == "\\" and _token_like(title[a + 1:b]):
            out += [title[last:a], title[a + 1:b]]
            last = b
    out.append(title[last:])
    return "".join(out)


def escape(title) -> str:
    """The title as one line, with the trailing words that would read as tokens written with a backslash."""
    text = one_line(title)
    words = _words(text, 0)
    out, last = [], 0
    k = len(words)
    marks = []
    while k > 0 and _token_like(text[words[k - 1][0]:words[k - 1][1]]):
        marks.append(words[k - 1][0])
        k -= 1
    for a in reversed(marks):
        out += [text[last:a], "\\"]
        last = a
    out.append(text[last:])
    return "".join(out)


# --- reading -------------------------------------------------------------------------------------------------

def parse(body, lang: str = "kanban") -> Model:
    """The model of a body. Total: every input gives one, every line is kept (`serialise` returns it)."""
    body = body if isinstance(body, str) else ""
    m = Model(lang=lang if lang in LANGS else "kanban", rows=_split(body), body=body)
    cur: Item | None = None
    in_meta = True
    for n, (s, _) in enumerate(m.rows):
        if _blank(s):
            cur = None
            continue
        width, i = _lead(s)
        if cur is not None and width >= cur.indent + 2:
            _sub(m, cur, n, s, i)
            continue
        cur = None
        if len(s) > MAX_LINE or width > 3:
            m.unknown.append(n)
            continue
        rest = s[i:]
        found = _SECTION.match(rest)
        if found and trim(rest[found.end():]):
            name = trim(rest[found.end():])
            a = i + found.end()
            m.sections.append(Section(name, n, a, a + len(name)))
            in_meta = False
            continue
        found = _BRACKET.match(rest)
        if found and trim(found[1]):
            name = trim(found[1])
            a = i + 1 + (len(found[1]) - len(found[1].lstrip(SP)))
            m.sections.append(Section(name, n, a, a + len(name)))
            in_meta = False
            continue
        if _ITEM.match(rest):
            cur = _item(m, n, s, i, width)
            m.items.append(cur)
            in_meta = False
            continue
        if in_meta and (meta := _meta(m, n, s, i)):
            m.metas.append(meta)
            continue
        m.unknown.append(n)
    _finish(m)
    return m


def _meta(m: Model, n: int, s: str, i: int):
    colon = s.find(":", i)
    if colon == -1:
        return None
    key = KEYS.get(alow(trim(s[i:colon])))
    if key is None or any(x.key == key for x in m.metas):
        return None
    a = colon + 1
    while a < len(s) and s[a] in SP:
        a += 1
    b = len(s)
    while b > a and s[b - 1] in SP:
        b -= 1
    return Meta(key, n, a, b, s[a:b])


def _sub(m: Model, it: Item, n: int, s: str, i: int) -> None:
    it.last = n
    rest = s[i:]
    if len(s) > MAX_LINE:
        it.subs.append(Sub("unknown", n, s))
        m.unknown.append(n)
        return
    if found := _CHECK.match(rest):
        a = i + found.end()
        b = len(s)
        while b > a and s[b - 1] in SP:
            b -= 1
        it.subs.append(Sub("check", n, s[a:b], found[1] in "xX", i + rest.index("[") + 1, a, b))
        return
    if found := _NOTE.match(rest):
        a = i + found.end()
        b = len(s)
        while b > a and s[b - 1] in SP:
            b -= 1
        it.subs.append(Sub("note", n, s[a:b], False, -1, a, b))
        return
    if (found := _LINK_LINE.match(rest)) and it.link is None and trim(found[1]):
        a = i + 2
        it.link = trim(found[1])
        inner = found[1]
        lead = len(inner) - len(inner.lstrip(SP))
        it.link_at = ("sub", n, a + lead, a + lead + len(it.link))
        return
    it.subs.append(Sub("unknown", n, s))
    m.unknown.append(n)


def _item(m: Model, n: int, s: str, i: int, width: int) -> Item:
    it = Item(line=n, last=n, section=len(m.sections) - 1, indent=width)
    pos = i + _ITEM.match(s[i:]).end()
    it.bullet_end = pos
    if found := _BOX.match(s[pos:]):
        it.checked = found[1] in "xX"
        it.box = pos + 1
        pos += found.end()
    it.box_end = pos
    if found := _MILE.match(s[pos:]):
        it.milestone = True
        it.mile = (pos, pos + found.end())
        pos += found.end()
    it.text_start = pos
    words = _words(s, pos)
    found_tokens = []
    k = len(words)
    while k > 0:
        a, b = words[k - 1]
        token = _token(s[a:b])
        if token is None:
            break
        found_tokens.append((token, a, b))
        k -= 1
    end = words[k - 1][1] if k > 0 else pos
    it.title_span = (pos, end)
    it.title = s[pos:end]
    it.shown = unescape(it.title)
    taken: set = set()
    warn: list = []
    links = []
    for (kind, value), a, b in found_tokens:        # nearest the end first
        tok = Tok(kind, a, b)
        it.toks.append(tok)
        if kind in ("date", "priority", "progress", "id"):
            if kind in taken:
                tok.extra = True
                warn.append("repeat")
                continue
            taken.add(kind)
        if kind == "date":
            it.start, it.end = (value[0], value[1]) if value[1] is not None else (None, value[0])
        elif kind == "priority":
            it.priority = value
        elif kind == "progress":
            it.progress = value
        elif kind == "id":
            it.id = value
        elif kind == "assignee":
            it.assignees.insert(0, value)
        elif kind == "label":
            it.labels.insert(0, value)
        elif kind == "after":
            it.after.insert(0, value)
        else:
            links.append(tok)
            it.link = value
            it.link_at = ("tok", a + 2, b - 2)
            inner = s[a + 2:b - 2]
            lead = len(inner) - len(inner.lstrip(SP))
            it.link_at = ("tok", a + 2 + lead, a + 2 + lead + len(value))
    for tok in links[:-1]:
        tok.extra = True
        warn.append("repeat")
    it.toks.reverse()
    if it.start is not None and it.end is not None and it.end < it.start:
        warn.append("range")
    for w in warn:
        if w not in it.warn:
            it.warn.append(w)
    return it


def _finish(m: Model) -> None:
    """Meta values, the done section, foreign forms."""
    for meta in m.metas:
        if meta.key == "title":
            m.meta["title"] = meta.value or None
        elif meta.key == "view":
            m.meta["view"] = VIEWS.get(alow(meta.value))
        elif meta.key == "zoom":
            m.meta["zoom"] = ZOOMS.get(alow(meta.value))
        else:
            m.meta["done"] = meta.value or None
    if not m.sections and not m.metas:
        if _table(m):
            pass
        elif m.items and all(it.checked is not None for it in m.items) and not any(
                not any(it.line <= n <= it.last for it in m.items) for n in m.unknown):
            m.form = "tasks"
            m.sections = [Section("할 일", -1), Section("완료", -1)]
            for it in m.items:
                it.section = 1 if it.checked else 0
    _mark_done(m)


def _mark_done(m: Model) -> None:
    for sec in m.sections:
        sec.done = False
    names = [alow(trim(sec.name)) for sec in m.sections]
    wanted = alow(m.meta["done"]) if m.meta["done"] else None
    pick = names.index(wanted) if wanted in names else next((k for k, x in enumerate(names) if x in DONE_NAMES), None)
    if pick is not None:
        m.sections[pick].done = True


# --- foreign bodies: a Markdown table -----------------------------------------------------------------------

_RULE_CELL = re.compile(r"^:?-+:?$")
_HEADS = (
    ("title", ("제목", "이름", "작업", "할 일", "항목")),
    ("section", ("상태", "열", "묶음", "그룹", "구분")),
    ("assignees", ("담당", "담당자")),
    ("labels", ("라벨", "태그")),
    ("start", ("시작", "시작일")),
    ("end", ("끝", "종료", "마감", "마감일", "기한")),
    ("priority", ("우선순위",)),
    ("progress", ("진행", "진행률")),
)


def _cells(line: str) -> list:
    text = trim(line)
    if text.startswith("|"):
        text = text[1:]
    out, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if c == "|":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    tail = "".join(cur)
    if not out or not _blank(tail) or text.endswith("\\|"):
        out.append(tail)
    return [trim(x) for x in out]


def _table(m: Model) -> bool:
    filled = [n for n, (s, _) in enumerate(m.rows) if not _blank(s)]
    if len(filled) < 2 or filled[1] != filled[0] + 1:
        return False
    head_line, rule_line = m.rows[filled[0]][0], m.rows[filled[1]][0]
    if _lead(head_line)[0] > 3 or _lead(rule_line)[0] > 3 or len(head_line) > MAX_LINE or "|" not in head_line:
        return False
    head, rule = _cells(head_line), _cells(rule_line)
    if len(head) != len(rule) or not all(_RULE_CELL.match(c) for c in rule):
        return False
    kinds = []
    for name in head:
        key = " ".join(w for w in alow(name).split(" ") if w)
        kinds.append(next((kind for kind, names in _HEADS if key in names), None))
    if "title" not in kinds:
        kinds[next((k for k, x in enumerate(kinds) if x is None), 0)] = "title"
    last = filled[1]
    m.items, m.sections, m.unknown, m.skip = [], [], [], [filled[0], filled[1]]
    names: list[str] = []
    n = filled[1] + 1
    while n < len(m.rows) and not _blank(m.rows[n][0]) and "|" in m.rows[n][0] and len(m.rows[n][0]) <= MAX_LINE:
        cells = _cells(m.rows[n][0])
        it = Item(line=n, last=n, section=-1)
        for k, kind in enumerate(kinds):
            value = cells[k] if k < len(cells) else ""
            if kind is None and value:
                it.subs.append(Sub("note", n, f"{head[k]}: {value}"))
            elif kind == "title":
                it.title = it.shown = value
            elif kind == "section":
                if value:
                    if value not in names:
                        names.append(value)
                    it.section = names.index(value)
            elif kind in ("assignees", "labels"):
                cut = "@" if kind == "assignees" else "#"
                for word in re.split(r"[,，、;/ \t]+", value):
                    word = word[1:] if word.startswith(cut) else word
                    if word:
                        getattr(it, kind).append("_".join(word.split())[:40 if kind == "assignees" else 30])
            elif kind in ("start", "end"):
                if not value:
                    continue
                if valid_date(value):
                    setattr(it, kind, value)
                else:
                    it.subs.append(Sub("note", n, f"{head[k]}: {value}"))
            elif kind == "priority":
                if not value:
                    continue
                got = PRIORITIES.get(alow(value))
                if got:
                    it.priority = got
                else:
                    it.subs.append(Sub("note", n, f"{head[k]}: {value}"))
            elif kind == "progress":
                if not value:
                    continue
                found = re.match(r"^([0-9]{1,3})%?$", value)
                if found and int(found[1]) <= 100:
                    it.progress = int(found[1])
                else:
                    it.subs.append(Sub("note", n, f"{head[k]}: {value}"))
        m.items.append(it)
        last = n
        n += 1
    m.sections = [Section(name, -1) for name in names]
    m.unknown = [k for k, (s, _) in enumerate(m.rows) if not _blank(s) and k not in m.skip
                 and not (filled[1] < k <= last)]
    m.form = "table"
    return True


# --- the JSON both languages produce -----------------------------------------------------------------------

def plain(m: Model) -> dict:
    items = []
    for it in m.items:
        items.append({
            "line": it.line, "last": it.last, "section": it.section, "title": it.shown, "checked": it.checked,
            "milestone": it.milestone, "assignees": list(it.assignees), "labels": list(it.labels),
            "start": it.start, "end": it.end, "priority": it.priority, "progress": it.progress, "id": it.id,
            "after": list(it.after), "link": it.link,
            "checks": [{"line": s.line, "done": s.done, "text": s.text} for s in it.checks],
            "notes": [s.text for s in it.notes], "warn": list(it.warn)})
    return {"lang": m.lang, "form": m.form, "meta": dict(m.meta),
            "sections": [{"name": s.name, "line": s.line, "done": s.done} for s in m.sections],
            "items": items, "unknown": list(m.unknown)}


def over_limit(m: Model) -> bool:
    return (len(m.items) > MAX_ITEMS or len(m.sections) > MAX_SECTIONS or len(m.body) > MAX_BODY
            or any(len(it.checks) > MAX_CHECKS for it in m.items))


# --- derived (never stored) ----------------------------------------------------------------------------------

def done(m: Model, it: Item) -> bool:
    return (it.checked is True or it.progress == 100
            or (0 <= it.section < len(m.sections) and m.sections[it.section].done))


def span(it: Item) -> tuple[int, int] | None:
    """(first day, last day) as day numbers: a single date is one day, a range with end < start is the
    one day of its start, no date is None."""
    if it.end is None and it.start is None:
        return None
    if it.end is None:
        return (day_number(it.start),) * 2
    if it.start is None:
        return (day_number(it.end),) * 2
    a, b = day_number(it.start), day_number(it.end)
    return (a, a) if b < a else (a, b)


def status(m: Model, it: Item, today: dt.date | None = None) -> str:
    if m.lang == "kanban":
        return m.sections[it.section].name if it.section >= 0 else "미분류"
    if done(m, it):
        return "완료"
    now = span(it)
    if (it.progress or 0) > 0 or (today is not None and now is not None and now[0] <= today.toordinal() <= now[1]):
        return "진행 중"
    return "예정"


def overdue(m: Model, it: Item, today: dt.date | None) -> bool:
    now = span(it)
    return today is not None and now is not None and now[1] < today.toordinal() and not done(m, it)


# --- canonical form --------------------------------------------------------------------------------------------

def _tail_tokens(it) -> list:
    out = []
    if it.link:
        out.append(f"[[{it.link}]]")
    out += [f"@{a}" for a in it.assignees] + [f"#{x}" for x in it.labels]
    if it.end is not None or it.start is not None:
        end = it.end if it.end is not None else it.start
        out.append(f"{it.start}~{end}" if it.start is not None and it.end is not None else end)
    if it.priority:
        out.append("!" + PRIORITY_WORD[it.priority])
    if it.progress is not None:
        out.append(f"{it.progress}%")
    if it.id:
        out.append(f"^{it.id}")
    out += [f"<^{x}" for x in it.after]
    return out


def _item_text(it, indent: int = 0) -> str:
    head = " " * indent + "- "
    if it.checked is not None:
        head += "[x] " if it.checked else "[ ] "
    if it.milestone:
        head += "◆ "
    title = escape(it.shown)
    return head + " ".join(([title] if title else []) + _tail_tokens(it))


def canonical(m: Model) -> str:
    """The body in canonical form (design 1.6). Lines that were not understood go to the end as written."""
    out = []
    for key in KEY_ORDER:
        value = m.meta[key]
        if value:
            out.append(f"{KEY_WORD[key]}: " + (VIEW_WORD[value] if key == "view" else ZOOM_WORD[value] if key == "zoom"
                                                 else one_line(value)))

    def put(it) -> None:
        out.append(_item_text(it))
        for sub in it.subs:
            if sub.kind == "check":
                out.append(f"  - [{'x' if sub.done else ' '}] {one_line(sub.text)}")
            elif sub.kind == "note":
                out.append(f"  메모: {one_line(sub.text)}")
            else:
                out.append(sub.text)

    for it in (x for x in m.items if x.section < 0):
        put(it)
    for k, sec in enumerate(m.sections):
        out.append(f"## {one_line(sec.name)}")
        for it in (x for x in m.items if x.section == k):
            put(it)
    inside = [(it.line, it.last) for it in m.items]
    out += [m.rows[n][0] for n in m.unknown if not any(a <= n <= b for a, b in inside)]
    return "\n".join(out)


def item_lines(fields: dict) -> list:
    """The canonical lines of a new item from a dict of the plain() item's keys."""
    it = Item(line=0, last=0, section=0)
    it.shown = one_line(fields.get("title"))
    it.checked = fields.get("checked") if isinstance(fields.get("checked"), bool) else None
    it.milestone = bool(fields.get("milestone"))
    it.assignees = [x for x in (_name(v, 40) for v in fields.get("assignees") or []) if x]
    it.labels = [x for x in (_name(v, 30) for v in fields.get("labels") or []) if x]
    start, end = fields.get("start"), fields.get("end")
    it.start = start if valid_date(start) else None
    it.end = end if valid_date(end) else None
    if it.end is None and it.start is not None:
        it.start, it.end = None, it.start
    it.priority = fields.get("priority") if fields.get("priority") in PRIORITY_WORD else None
    p = fields.get("progress")
    it.progress = p if type(p) is int and 0 <= p <= 100 else None
    it.id = fields.get("id") if isinstance(fields.get("id"), str) and _ID.match(fields["id"]) else None
    it.after = [x for x in fields.get("after") or [] if isinstance(x, str) and _ID.match(x)]
    it.link = _link(fields.get("link"))
    lines = [_item_text(it)]
    for row in fields.get("checks") or []:
        if isinstance(row, dict):
            lines.append(f"  - [{'x' if row.get('done') else ' '}] {one_line(row.get('text'))}")
    for text in fields.get("notes") or []:
        if one_line(text):
            lines.append(f"  메모: {one_line(text)}")
    return lines


def _name(value, most: int) -> str:
    text = "_".join(w for w in re.split(r"[ \t\r\n\u2028\u2029]+", str(value if value is not None else "")) if w)
    return text.lstrip("@#")[:most] if text else ""


def _link(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = trim("".join(" " if c in "\r\n[]" else c for c in value))
    return text[:200] or None


# --- edits ---------------------------------------------------------------------------------------------------------

def _diff(old: str, new: str) -> dict | None:
    if old == new:
        return None
    lim = min(len(old), len(new))
    p = 0
    while p < lim and old[p] == new[p]:
        p += 1
    s = 0
    while s < lim - p and old[-1 - s] == new[-1 - s]:
        s += 1
    return {"at": p, "del": len(old) - p - s, "ins": new[p:len(new) - s]}


def _fix(rows: list, nl: str) -> list:
    if not rows:
        return [["", ""]]
    for k, row in enumerate(rows):
        row[1] = "" if k == len(rows) - 1 else (row[1] or nl)
    return rows


def _nl(m: Model) -> str:
    return "\r\n" if len(m.rows) > 1 and m.rows[0][1] == "\r\n" else "\n"


def _join(rows: list) -> str:
    return "".join(t + e for t, e in rows)


def edit(m: Model, op: dict) -> dict | None:
    """`{at, del, ins}` over the body for the operation, or None when nothing is to change (design 2).
    A foreign body (task list, table) is replaced whole by the canonical body after the edit, except for
    ticking a task-list box, which changes one character."""
    if not isinstance(op, dict):
        return None
    old = serialise(m)
    kind = op.get("kind")
    direct = m.form == "native" or (m.form == "tasks" and kind == "set" and op.get("field") == "checked"
                                    and isinstance(op.get("value"), bool))
    if direct:
        new = _apply(m, op)
        return None if new is None else _diff(old, new)
    base = parse(canonical(m), m.lang)
    order = [k for sec in range(-1, len(m.sections)) for k, it in enumerate(m.items) if it.section == sec]
    op = dict(op)           # the op's item numbers are the model's; the canonical body lists the items by section
    for key in ("item", "before"):
        if type(op.get(key)) is int and (key == "item" or op[key] >= 0):
            if op[key] not in order:
                return None
            op[key] = order.index(op[key])
    new = _apply(base, op)
    if new is None:
        return None
    if _nl(m) == "\r\n":
        new = new.replace("\n", "\r\n")
    return None if new == old else {"at": 0, "del": len(old), "ins": new}


def _apply(m: Model, op: dict) -> str | None:
    kind = op.get("kind")
    func = _OPS.get(kind)
    if func is None:
        return None
    try:
        rows = [list(r) for r in m.rows]
        got = func(m, rows, op)
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if got is None:
        return None
    new = _join(_fix(got, _nl(m)))
    return None if new == serialise(m) else new


def _item_of(m: Model, op: dict) -> Item:
    k = op.get("item")
    if type(k) is not int or not 0 <= k < len(m.items):
        raise IndexError
    return m.items[k]


def _dest(m: Model, section: int, before) -> int:
    if type(section) is not int or not -1 <= section < len(m.sections):
        raise IndexError
    if type(before) is int and 0 <= before < len(m.items) and m.items[before].section == section:
        return m.items[before].line
    inside = [it.last for it in m.items if it.section == section]
    if inside:
        return max(inside) + 1
    if section >= 0:
        return m.sections[section].line + 1
    return max((x.line for x in m.metas), default=-1) + 1


def _op_move(m, rows, op):
    it = _item_of(m, op)
    where = _dest(m, op.get("section"), op.get("before"))
    if where in range(it.line, it.last + 2):
        return None
    moved = rows[it.line:it.last + 1]
    rest = rows[:it.line] + rows[it.last + 1:]
    d = where if where <= it.line else where - len(moved)
    return rest[:d] + moved + rest[d:]


def _put(text: str, edits: list) -> str:
    for a, b, ins in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        text = text[:a] + ins + text[b:]
    return text


def _end_pos(s: str) -> int:
    b = len(s)
    while b > 0 and s[b - 1] in SP:
        b -= 1
    return b


def _op_dates(m, rows, op):
    it = _item_of(m, op)
    start, end = op.get("start"), op.get("end")
    if start is not None and not valid_date(start) or end is not None and not valid_date(end):
        return None
    if end is None and start is not None:
        start, end = None, start
    text = rows[it.line][0]
    tok = next((t for t in it.toks if t.kind == "date" and not t.extra), None)
    new = None if end is None else (f"{start}~{end}" if start is not None else end)
    if tok is not None:
        edits = [_token_edit(text, it, tok, new)]
    elif new is None:
        return None
    else:
        edits = [(_end_pos(text), _end_pos(text), " " + new)]
    rows[it.line][0] = _put(text, edits)
    return rows


def _token_edit(text: str, it: Item, tok: Tok, new: str | None) -> tuple:
    """Replace a token's characters, or remove it with the one space before it."""
    if new is not None:
        return (tok.a, tok.b, new)
    if tok.a > it.text_start:
        return (tok.a - 1, tok.b, "")
    return (tok.a, tok.b + (1 if tok.b < len(text) and text[tok.b] in SP else 0), "")


def _multi(m, rows, it, kind: str, texts: list):
    line = rows[it.line][0]
    have = [t for t in it.toks if t.kind == kind and not t.extra]
    edits = []
    for k, tok in enumerate(have):
        edits.append(_token_edit(line, it, tok, texts[k] if k < len(texts) else None))
    if len(texts) > len(have):
        end = _end_pos(line)
        edits.append((end, end, " " + " ".join(texts[len(have):])))
    rows[it.line][0] = _put(line, [e for e in edits if line[e[0]:e[1]] != e[2]])
    return rows


def _op_set(m, rows, op):
    it = _item_of(m, op)
    field_, value = op.get("field"), op.get("value")
    line = rows[it.line][0]
    if field_ == "title":
        new = escape(value)
        a, b = it.title_span
        first = next((t for t in it.toks), None)
        if a == b:
            if not new:
                return None
            ins = new + (" " if first is not None and first.a == a else "")
            edits = [(a, a, ins)]
        elif not new:
            edits = [(a, first.a if first is not None else b, "")]
        else:
            edits = [(a, b, new)]
        rows[it.line][0] = _put(line, edits)
        return rows
    if field_ == "checked":
        if value is not None and not isinstance(value, bool):
            return None
        if it.box >= 0:
            edits = [(it.box, it.box + 1, "x" if value else " ")] if value is not None else [(it.box - 1, it.box_end, "")]
        elif value is None:
            return None
        else:
            edits = [(it.bullet_end, it.bullet_end, "[x] " if value else "[ ] ")]
        rows[it.line][0] = _put(line, edits)
        return rows
    if field_ == "milestone":
        if it.mile and not value:
            edits = [(it.mile[0], it.mile[1], "")]
        elif not it.mile and value:
            edits = [(it.box_end, it.box_end, "◆ ")]
        else:
            return None
        rows[it.line][0] = _put(line, edits)
        return rows
    if field_ in ("assignees", "labels", "after"):
        if not isinstance(value, list):
            return None
        if field_ == "after":
            texts = [f"<^{x}" for x in value if isinstance(x, str) and _ID.match(x)]
        else:
            sign, most = ("@", 40) if field_ == "assignees" else ("#", 30)
            texts = [sign + x for x in (_name(v, most) for v in value) if x]
        return _multi(m, rows, it, {"assignees": "assignee", "labels": "label", "after": "after"}[field_], texts)
    if field_ in ("priority", "progress", "id", "link"):
        if value is None:
            texts = []
        elif field_ == "priority":
            if value not in PRIORITY_WORD:
                return None
            texts = ["!" + PRIORITY_WORD[value]]
        elif field_ == "progress":
            if type(value) is not int or not 0 <= value <= 100:
                return None
            texts = [f"{value}%"]
        elif field_ == "id":
            if not isinstance(value, str) or not _ID.match(value):
                return None
            texts = [f"^{value}"]
        else:
            link = _link(value)
            if link is None:
                texts = []
            else:
                if it.link_at and it.link_at[0] == "sub":
                    _, n, a, b = it.link_at
                    rows[n][0] = rows[n][0][:a] + link + rows[n][0][b:]
                    return rows
                texts = [f"[[{link}]]"]
        if field_ == "link" and it.link_at and it.link_at[0] == "sub":      # removed: the line goes
            del rows[it.link_at[1]]
            return rows
        return _multi(m, rows, it, {"priority": "priority", "progress": "progress", "id": "id", "link": "link"}[field_],
                      texts)
    return None


def _row_of(it: Item, op: dict) -> Sub:
    k = op.get("row")
    rows = it.checks
    if type(k) is not int or not 0 <= k < len(rows):
        raise IndexError
    return rows[k]


def _op_check(m, rows, op):
    it = _item_of(m, op)
    sub = _row_of(it, op)
    now = op.get("value") if isinstance(op.get("value"), bool) else not sub.done
    text = rows[sub.line][0]
    rows[sub.line][0] = text[:sub.box] + ("x" if now else " ") + text[sub.box + 1:]
    return rows


def _op_check_add(m, rows, op):
    it = _item_of(m, op)
    text = one_line(op.get("text"))
    if not text:
        return None
    rows.insert(it.last + 1, [" " * (it.indent + 2) + f"- [{'x' if op.get('done') else ' '}] " + text,
                              rows[it.last][1] or _nl(m)])
    return rows


def _op_check_del(m, rows, op):
    sub = _row_of(_item_of(m, op), op)
    del rows[sub.line]
    return rows


def _op_check_text(m, rows, op):
    sub = _row_of(_item_of(m, op), op)
    text, new = rows[sub.line][0], one_line(op.get("text"))
    pad = " " if sub.a == sub.b == len(text) and not text.endswith(" ") and new else ""
    rows[sub.line][0] = text[:sub.a] + pad + new + text[sub.b:]
    return rows


def _op_note(m, rows, op):
    it = _item_of(m, op)
    text = one_line(op.get("text"))
    first = next((s for s in it.subs if s.kind == "note"), None)
    if first is None:
        if not text:
            return None
        rows.insert(it.last + 1, [" " * (it.indent + 2) + "메모: " + text, rows[it.last][1] or _nl(m)])
    elif not text:
        del rows[first.line]
    else:
        line = rows[first.line][0]
        rows[first.line][0] = line[:first.a] + text + line[first.b:]
    return rows


def _op_add(m, rows, op):
    section = op.get("section", -1)
    fields = op.get("fields")
    if not isinstance(fields, dict):
        fields = {}
    where = _dest(m, section, None)
    new = [[text, _nl(m)] for text in item_lines(fields)]
    if rows == [["", ""]]:
        return new
    if where >= len(rows):  # after the last line: it needs a line end now
        rows[-1][1] = rows[-1][1] or _nl(m)
    rows[where:where] = new
    return rows


def _op_remove(m, rows, op):
    it = _item_of(m, op)
    del rows[it.line:it.last + 1]
    return rows


def _end_of(rows: list) -> int:
    return len(rows) - (1 if len(rows) > 1 and rows[-1][0] == "" else 0)


def _sec_name(op) -> str:
    return one_line(op.get("name"))


def _op_section_add(m, rows, op):
    name = _sec_name(op)
    if not name:
        return None
    if rows == [["", ""]]:
        return [["## " + name, ""]]
    end = _end_of(rows)
    if end >= len(rows):
        rows[-1][1] = rows[-1][1] or _nl(m)
    rows.insert(end, ["## " + name, _nl(m)])
    return rows


def _section_of(m: Model, op: dict) -> Section:
    k = op.get("section")
    if type(k) is not int or not 0 <= k < len(m.sections):
        raise IndexError
    return m.sections[k]


def _op_section_rename(m, rows, op):
    sec, name = _section_of(m, op), _sec_name(op)
    if not name:
        return None
    line = rows[sec.line][0]
    rows[sec.line][0] = line[:sec.a] + name + line[sec.b:]
    return rows


def _op_section_remove(m, rows, op):
    sec = _section_of(m, op)
    if any(it.section == op["section"] for it in m.items):
        return None
    del rows[sec.line]
    return rows


def _op_section_move(m, rows, op):
    _section_of(m, op)
    k, to = op["section"], op.get("to")
    if type(to) is not int:
        raise IndexError
    n = len(m.sections)
    to = max(0, min(n - 1, to))
    end = _end_of(rows)
    cuts = [s.line for s in m.sections] + [end]
    ranges = [rows[cuts[i]:cuts[i + 1]] for i in range(n)]
    order = list(range(n))
    order.remove(k)
    order.insert(to, k)
    new = rows[:cuts[0]]
    for i in order:
        new += ranges[i]
    return new + rows[end:]


def _op_meta(m, rows, op):
    key, value = op.get("key"), op.get("value")
    if key not in KEY_WORD:
        return None
    if value is not None:
        if key == "view":
            value = VIEW_WORD.get(VIEWS.get(alow(str(value))))
        elif key == "zoom":
            value = ZOOM_WORD.get(ZOOMS.get(alow(str(value))))
        else:
            value = one_line(value)
        if not value:
            return None
    have = next((x for x in m.metas if x.key == key), None)
    if have is not None:
        if value is None:
            del rows[have.line]
        else:
            line = rows[have.line][0]
            rows[have.line][0] = line[:have.a] + value + line[have.b:]
        return rows
    if value is None:
        return None
    rank = KEY_ORDER.index(key)
    later = next((x for x in m.metas if KEY_ORDER.index(x.key) > rank), None)
    where = later.line if later is not None else (max((x.line for x in m.metas), default=-1) + 1)
    new = [f"{KEY_WORD[key]}: {value}", _nl(m)]
    if rows == [["", ""]]:
        return [[new[0], ""]]
    if where >= len(rows):
        rows[-1][1] = rows[-1][1] or _nl(m)
    rows.insert(where, new)
    return rows


_OPS = {"move": _op_move, "dates": _op_dates, "set": _op_set, "check": _op_check, "checkAdd": _op_check_add,
        "checkDel": _op_check_del, "checkText": _op_check_text, "note": _op_note, "add": _op_add,
        "remove": _op_remove, "sectionAdd": _op_section_add, "sectionRename": _op_section_rename,
        "sectionMove": _op_section_move, "sectionRemove": _op_section_remove, "meta": _op_meta}


# --- the lenient reader (read) and AI repair -----------------------------------------------------------------------

_KO_DATE = re.compile(r"^([0-9]{4})년$")
_KO_MONTH = re.compile(r"^([0-9]{1,2})월$")
_KO_DAY = re.compile(r"^([0-9]{1,2})일$")
_LOOSE = re.compile(r"^([0-9]{4})[./-]([0-9]{1,2})[./-]([0-9]{1,2})$")
_RANGE_MARK = ("-", "→", "~", "–", "—", "->", "=>")
_PAREN_OWNER = re.compile(r"\((?:담당자|담당)[ \t]*[:：][ \t]*([^()\s]{1,40})\)")
_META_WIDE = re.compile(r"^([^ \t:：]{1,20})[ \t]*：")


def _iso(y: int, m: int, d: int) -> str | None:
    text = f"{y:04d}-{m:02d}-{d:02d}"
    return text if valid_date(text) else None


def _loose_word(word: str) -> str | None:
    found = _LOOSE.match(word)
    return _iso(int(found[1]), int(found[2]), int(found[3])) if found else None


def _trailing(line: str, start: int) -> str:
    """Pass one: loose dates among the trailing words become ISO (right to left, as tokens are read)."""
    words = _words(line, start)
    k = len(words)
    edits = []
    while k > 0:
        a, b = words[k - 1]
        w = line[a:b]
        if k >= 3 and _KO_DAY.match(w):
            year, month = line[words[k - 3][0]:words[k - 3][1]], line[words[k - 2][0]:words[k - 2][1]]
            if _KO_DATE.match(year) and _KO_MONTH.match(month):
                got = _iso(int(year[:-1]), int(month[:-1]), int(w[:-1]))
                if got:
                    edits.append((words[k - 3][0], b, got))
                    k -= 3
                    continue
        got = _loose_word(w)
        if got:
            edits.append((a, b, got))
        elif not (_token_like(w) or w in _RANGE_MARK):
            break
        k -= 1
    for a, b, new in edits:     # from the end: the offsets before stay valid
        line = line[:a] + new + line[b:]
    return line


def _join_range(line: str, start: int) -> str:
    """Pass two: `2026-03-10 - 2026-03-14`, `→` and `~` with spaces around become `2026-03-10~2026-03-14`."""
    words = _words(line, start)
    k = len(words)
    edits = []
    while k > 0:
        a, b = words[k - 1]
        w = line[a:b]
        if k >= 3 and valid_date(w) and line[words[k - 2][0]:words[k - 2][1]] in _RANGE_MARK \
                and valid_date(line[words[k - 3][0]:words[k - 3][1]]):
            edits.append((words[k - 3][0], b, f"{line[words[k - 3][0]:words[k - 3][1]]}~{w}"))
            k -= 3
        elif _token_like(w):
            k -= 1
        else:
            break
    for a, b, new in edits:
        line = line[:a] + new + line[b:]
    return line


def _lenient_item(line: str) -> str:
    """The trailing words of an item line written the way a person or a model might: dates with / or .,
    `2026년 3월 5일`, `start - end`, `(담당: 이름)`. Anything else is left as it is."""
    width, i = _lead(line)
    found = _ITEM.match(line[i:])
    if width > 3 or not found:
        return line
    line = _PAREN_OWNER.sub(lambda f: "@" + f[1], line)
    start = i + found.end()
    return _join_range(_trailing(line, start), start)


def _from_json(text: str) -> tuple[str, bool] | None:
    stripped = trim(text)
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    title = None
    columns: list = []
    if isinstance(data, dict):
        title = data.get("title") or data.get("제목") or data.get("name")
        got = next((data[k] for k in ("columns", "sections", "lanes", "열", "묶음") if isinstance(data.get(k), list)), None)
        if got is not None:
            for col in got:
                if not isinstance(col, dict):
                    continue
                name = next((col[k] for k in ("name", "title", "이름", "열", "status") if isinstance(col.get(k), str)), "")
                cards = next((col[k] for k in ("cards", "items", "tasks", "카드", "항목") if isinstance(col.get(k), list)), [])
                columns.append((name, cards))
        else:
            cards = next((data[k] for k in ("items", "cards", "tasks", "항목", "카드") if isinstance(data.get(k), list)), None)
            if cards is None:
                return None
            columns.append((None, cards))
    elif isinstance(data, list):
        columns.append((None, data))
    else:
        return None
    m = Model()
    if isinstance(title, str) and one_line(title):
        m.meta["title"] = one_line(title)
    names: list = []
    for name, cards in columns:
        for card in cards:
            if isinstance(card, str):
                card = {"title": card}
            if not isinstance(card, dict):
                continue
            it = Item(line=0, last=0, section=-1)
            it.shown = one_line(_pick(card, ("title", "name", "제목", "task", "summary", "text", "이름", "작업")) or "")
            sec = name if name else _pick(card, ("status", "column", "상태", "열", "section", "group", "묶음"))
            if isinstance(sec, str) and one_line(sec):
                sec = one_line(sec)
                if sec not in names:
                    names.append(sec)
                it.section = names.index(sec)
            it.start = _loose_date(_pick(card, ("start", "from", "시작", "시작일", "startDate", "start_date")))
            it.end = _loose_date(_pick(card, ("end", "due", "to", "마감", "마감일", "종료", "기한", "endDate", "end_date",
                                              "deadline", "due_date")))
            if it.end is None and it.start is not None:
                it.start, it.end = None, it.start
            for key, names_ in (("assignees", ("assignee", "assignees", "owner", "담당", "담당자")),
                                ("labels", ("labels", "label", "tags", "tag", "라벨", "태그"))):
                got = _pick(card, names_)
                got = [got] if isinstance(got, str) else got if isinstance(got, list) else []
                setattr(it, key, [x for x in (_name(v, 40 if key == "assignees" else 30) for v in got
                                              if isinstance(v, (str, int))) if x])
            pri = _pick(card, ("priority", "우선순위"))
            it.priority = PRIORITIES.get(alow(str(pri))) if pri is not None else None
            prog = _pick(card, ("progress", "진행", "진행률", "percent"))
            if isinstance(prog, str) and re.match(r"^[0-9]{1,3}%?$", prog):
                prog = int(prog.rstrip("%"))
            it.progress = prog if type(prog) is int and 0 <= prog <= 100 else None
            for key in ("note", "notes", "메모", "description", "설명"):
                if isinstance(card.get(key), str) and one_line(card[key]):
                    it.subs.append(Sub("note", 0, one_line(card[key])))
                    break
            if isinstance(card.get("checked"), bool):
                it.checked = card["checked"]
            m.items.append(it)
    m.sections = [Section(n, -1) for n in names]
    return canonical(m), True


def _pick(card: dict, keys: tuple):
    return next((card[k] for k in keys if k in card and card[k] is not None), None)


def _loose_date(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = trim(value)
    if valid_date(text):
        return text
    found = _LOOSE.match(text)
    if found:
        return _iso(int(found[1]), int(found[2]), int(found[3]))
    found = re.match(r"^([0-9]{4})년[ \t]*([0-9]{1,2})월[ \t]*([0-9]{1,2})일$", text)
    return _iso(int(found[1]), int(found[2]), int(found[3])) if found else None


def lenient(body: str) -> tuple[str, bool]:
    """(the body with the lenient rules applied, whether any fired). A JSON body becomes canonical text."""
    body = body if isinstance(body, str) else ""
    got = _from_json(body)
    if got is not None:
        return got
    rows = _split(body)
    fired = False
    first_item = False
    for n, row in enumerate(rows):
        s = row[0]
        if len(s) > MAX_LINE:
            continue
        width, i = _lead(s)
        rest = s[i:]
        if not first_item and width <= 3 and (_SECTION.match(rest) or _ITEM.match(rest)):
            first_item = True
        if not first_item and (found := _META_WIDE.match(rest)) and alow(found[1]) in KEYS:
            row[0] = s[:i] + found[1] + ":" + rest[found.end():]
        elif _ITEM.match(rest):
            row[0] = _lenient_item(s)
        fired = fired or row[0] != s
    return (_join(rows), fired) if fired else (body, False)


def read(body, lang: str = "kanban") -> Model:
    """`parse` after the lenient rules: what a reader (chat, share file, 모아보기) draws. Never used to
    write minimal diffs."""
    return parse(lenient(body if isinstance(body, str) else "")[0], lang)


def repair(body: str, lang: str = "kanban") -> tuple[str, bool]:
    """(the body, changed): the canonical body only when a rule fired or the body is a foreign form."""
    text, fired = lenient(body)
    m = parse(text, lang)
    if not fired and m.form == "native":
        return body, False
    new = canonical(m)
    return (new, new != body) if m.items or m.sections else (body, False)


def repair_text(markdown: str, was: str = "") -> tuple[str, bool]:
    """A Markdown text with every top-level kanban / timeline fence repaired (the wiki AI's reply). A fence
    whose body is in `was` is left alone. A fence that holds no item after repair becomes the plain
    paragraph of its unreadable lines (or nothing); one over the limits becomes a Markdown table."""
    from . import md

    text = str(markdown or "")
    if "```" not in text and "~~~" not in text:
        return text, False
    lines = md._lines(text)
    changed = False
    out: list = []
    i = 0
    while i < len(lines):
        found = md._fence_at(lines, i)
        if not found:
            out.append(lines[i])
            i += 1
            continue
        lang, body, after = found
        if lang not in LANGS or (was and body and body in was):
            out += lines[i:after]
            i = after
            continue
        mark = md._FENCE.match(lines[i])[2]
        closed = after - 1 > i and md._closes(lines[after - 1], mark)
        new, did = repair(body, lang)
        m = read(new, lang)
        if not m.items and not m.sections:
            rest = [lines[n] for n in range(i + 1, after - (1 if closed else 0)) if not _blank(lines[n])]
            out += rest and ["\n".join(rest)] or []
            changed = True
        elif over_limit(m):
            out += to_markdown_table(m).split("\n")
            changed = True
        elif did:
            out += [lines[i], *new.split("\n"), *([lines[after - 1]] if closed else [mark])]
            changed = True
        else:
            out += lines[i:after]
        i = after
    return ("\n".join(out), True) if changed else (text, False)


# --- the timeline's geometry (the same numbers in schedule.js; the static SVG and the live view agree) -----------

UNIT_PX = {"day": 32, "week": 12, "month": 4, "quarter": 1.5}   # px of one day at each unit
UNIT_ORDER = ("day", "week", "month", "quarter")
MAX_SPAN, NEAR_TODAY = 1100, 60


def r1(value: float) -> float:
    """Rounded to one decimal, halves up, the same way in both languages."""
    import math
    return math.floor(value * 10 + 0.5) / 10


def unit_bounds(unit: str, n: int) -> tuple[int, int]:
    """(first day, last day) of the unit that holds day number `n`: a day, an ISO week (Monday first),
    a calendar month, a calendar quarter."""
    if unit == "day":
        return n, n
    if unit == "week":
        first = n - (n + 6) % 7
        return first, first + 6
    d = dt.date.fromordinal(n)
    step = 1 if unit == "month" else 3
    month = (d.month - 1) // step * step + 1
    first = dt.date(d.year, month, 1)
    after = dt.date(first.year + (first.month + step - 1) // 12, (first.month + step - 1) % 12 + 1, 1)
    return first.toordinal(), after.toordinal() - 1


def axis_range(m: Model, unit: str, today: dt.date | None) -> tuple[int, int] | None:
    """(first, last) day numbers of the drawing: the earliest start (or end) to the latest end, widened to
    whole units, one unit more on each side, and today when it is within 60 days of that."""
    spans = [x for x in (span(it) for it in m.items) if x]
    if not spans:
        return None
    first = unit_bounds(unit, unit_bounds(unit, min(a for a, _ in spans))[0] - 1)[0]
    last = unit_bounds(unit, unit_bounds(unit, max(b for _, b in spans))[1] + 1)[1]
    if today is not None:
        t = today.toordinal()
        if first - NEAR_TODAY <= t <= last + NEAR_TODAY:
            first, last = min(first, unit_bounds(unit, t)[0]), max(last, unit_bounds(unit, t)[1])
    return first, last


def pick_unit(m: Model, today: dt.date | None, widest: int = 1000) -> str:
    """The block's own 단위, else the smallest unit whose drawing is at most `widest` px wide."""
    if m.meta["zoom"]:
        return m.meta["zoom"]
    for unit in UNIT_ORDER:
        got = axis_range(m, unit, today)
        if got is None or (got[1] - got[0] + 1) * UNIT_PX[unit] <= widest:
            return unit
    return UNIT_ORDER[-1]


def layout_rows(m: Model) -> list:
    """The rows of the timeline: [("section", k)] and [("item", index)], the unnamed section without a head."""
    out = []
    for k in range(-1, len(m.sections)):
        mine = [n for n, it in enumerate(m.items) if it.section == k]
        if k >= 0:
            out.append(("section", k))
        out += [("item", n) for n in mine]
    return out


def geometry(m: Model, unit: str, today: dt.date | None) -> dict | None:
    """`{bars: [{item, x, w, row}], todayX, width}`; None when nothing is dated or the span is over 1,100 days."""
    got = axis_range(m, unit, today) if unit in UNIT_PX else None
    if got is None or got[1] - got[0] + 1 > MAX_SPAN:
        return None
    first, last = got
    px = UNIT_PX[unit]
    bars = []
    for row, (kind, n) in enumerate(layout_rows(m)):
        now = span(m.items[n]) if kind == "item" else None
        if now:
            bars.append({"item": n, "x": r1((now[0] - first) * px), "w": r1((now[1] - now[0] + 1) * px), "row": row})
    t = today.toordinal() if today is not None else None
    return {"bars": bars, "todayX": r1((t - first) * px + px / 2) if t is not None and first <= t <= last else None,
            "width": r1((last - first + 1) * px)}


# --- the 표 (table) view and its Markdown ------------------------------------------------------------------------

def to_rows(m: Model, limit: int = MAX_ITEMS) -> tuple[list, list, bool]:
    """(head, rows, cut): 제목 · 열|묶음 · 담당자 · 라벨 · 시작일 · 마감일 · 우선순위 · 진행률, empty columns left out."""
    cells = []
    for it in m.items[:limit]:
        sec = m.sections[it.section].name if it.section >= 0 else ""
        cells.append([it.shown, sec, ", ".join(it.assignees), ", ".join(f"#{x}" for x in it.labels), it.start or "",
                      it.end or "", PRIORITY_WORD.get(it.priority or "", ""),
                      "" if it.progress is None else f"{it.progress}%"])
    head = ["제목", "열" if m.lang == "kanban" else "묶음", "담당자", "라벨", "시작일", "마감일", "우선순위", "진행률"]
    keep = [0] + [k for k in range(1, 8) if any(row[k] for row in cells)]
    return [head[k] for k in keep], [[row[k] for k in keep] for row in cells], len(m.items) > limit


def to_markdown_table(m: Model) -> str:
    head, rows, _ = to_rows(m)

    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ")

    out = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    out += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


# --- 일정 모아보기 (read-only, across notes) -------------------------------------------------------------------------

MAX_GATHER = 2000


def gather(project, today: dt.date, folder: str = "") -> dict:
    """Every dated item of every kanban / timeline block of the wiki's pages (design 5). The page's line is
    the 1-based line of the fence's opening in the file's text, as the editor numbers it; `block` and
    `item` count from 0."""
    from . import md, wiki

    folder = (folder or "").strip("/")
    items: list = []
    seen: dict = {}   # the same words (status, @who, #label) come back on every card: hide secrets in each only once

    def clean(text):
        got = seen.get(text)
        if got is None:
            got = seen[text] = wiki.redact(text)[0]
        return got

    facets = {"folders": set(), "assignees": set(), "labels": set(), "statuses": []}
    for page in wiki.iter_pages(project, full=True):
        if page.kind == "index" or page.status == "rejected" or page.rel == "index.md":
            continue
        if folder and page.folder != folder and not page.folder.startswith(folder + "/"):
            continue
        text = page.raw.decode("utf-8", "replace")
        if "kanban" not in text and "timeline" not in text:
            continue
        note = clean(page.title)
        block = 0
        for lang, body, line in md.fences(text):
            if lang not in LANGS:
                continue
            m = read(body, lang)
            board = clean(m.meta["title"] or "")
            for k, it in enumerate(m.items):
                if it.start is None and it.end is None:
                    continue
                state = status(m, it, today)
                row = {"path": page.rel, "note": note, "block": block, "line": line + 1, "item": k, "lang": lang,
                       "board": board, "title": clean(it.shown), "status": clean(state),
                       "done": done(m, it), "overdue": overdue(m, it, today), "start": it.start, "end": it.end,
                       "assignees": [clean(x) for x in it.assignees],
                       "labels": [clean(x) for x in it.labels],
                       "priority": it.priority, "progress": it.progress, "milestone": it.milestone}
                items.append(row)
                if page.folder and page.folder != "index":
                    facets["folders"].add(page.folder)
                facets["assignees"].update(row["assignees"])
                facets["labels"].update(row["labels"])
                if row["status"] not in facets["statuses"]:
                    facets["statuses"].append(row["status"])
            block += 1
    items.sort(key=lambda r: (r["end"] or r["start"], r["path"], r["line"], r["item"]))
    return {"today": today.isoformat(), "truncated": len(items) > MAX_GATHER, "items": items[:MAX_GATHER],
            "facets": {"folders": sorted(facets["folders"]), "assignees": sorted(facets["assignees"]),
                       "labels": sorted(facets["labels"]), "statuses": facets["statuses"]}}


# --- the AI's rules ---------------------------------------------------------------------------------------------------

ASKED = re.compile(r"칸반|간트|타임라인|로드맵|일정표|일정 ?보드|보드로|kanban|gantt|timeline|roadmap", re.IGNORECASE)
SYNTAX = """```kanban / ```timeline 문법(한 줄에 하나, 둘은 같은 문법):
제목: 글                    (선택, 맨 앞) 보기: 보드|타임라인|표, 단위: 일|주|월|분기 는 쓰지 않는다
## 열 이름                 열(timeline 은 묶음). 카드는 바로 아래 줄들
- 카드 제목 [[노트]] @담당 #라벨 2026-03-20 !높음 40% ^id <^앞선id   뒤쪽 표시는 모두 선택, 이 순서와 무관
  기간은 2026-03-10~2026-03-14 (공백 없이), 하나만 쓰면 마감일. ◆ 를 제목 앞에 쓰면 마일스톤
  - [ ] 할 일 / - [x] 한 일    카드 아래 두 칸 들여써서 체크리스트, `메모: 글` 은 메모
날짜는 YYYY-MM-DD 로만 쓰고, 모르는 날짜는 지어내지 않고 비워 둔다. 담당과 라벨에는 공백을 쓰지 않는다."""
EXAMPLE_KANBAN = """```kanban
제목: 3월 출시 준비
## 할 일
- 로그인 화면 시안 @김민수 #디자인 2026-03-20 !높음
- 결제 오류 수정 @이서연 #버그 2026-03-10~2026-03-14 40%
## 진행 중
- 베타 시험 2026-03-15~2026-03-25
## 완료
- 요구사항 정리 @김민수
```"""
EXAMPLE_TIMELINE = """```timeline
제목: 3월 출시 일정
단위: 주
## 1단계
- 설계 2026-03-02~2026-03-13 ^design
- 구현 2026-03-09~2026-03-27 60% ^build <^design
## 2단계
- ◆ 출시 2026-03-31
```"""
RULE = f"""[일정 보드] 사용자가 일정·할 일을 칸반 보드나 타임라인(간트)으로 보여 달라고 했다. 표나 글머리 목록으로 흉내 내지 않는다.
answer 에 ```kanban(상태별 열: 할 일·진행 중·완료) 또는 ```timeline(날짜가 있는 작업의 기간·마일스톤) 블록을 넣는다.
둘 다 필요하면 블록을 둘 쓴다. 블록 앞뒤에 짧은 설명 글을 붙인다.
{SYNTAX}
예 1(칸반):
{EXAMPLE_KANBAN}
예 2(타임라인):
{EXAMPLE_TIMELINE}"""
WIKI_RULE = ("- 일정·할 일을 보드로 보여야 하면 표나 글머리 목록으로 흉내 내지 말고 ```kanban(열마다 카드) 또는 "
             "```timeline(기간이 있는 작업) 블록으로 씁니다.\n"
             "  문법: `## 열 이름` 아래에 `- 카드 제목 @담당 #라벨 2026-03-20 !높음 40%` 한 줄에 하나, 기간은 2026-03-10~2026-03-14.\n"
             "  날짜는 YYYY-MM-DD 로만 쓰고, 모르는 날짜는 지어내지 않고 비워 둡니다.\n"
             "  `제목:` 말고 `보기:` `단위:` 줄은 쓰지 않습니다.\n")


def wiki_rule(ask: str) -> str:
    """The wiki AI's rule, only for a request that asks for a board or a timeline."""
    return WIKI_RULE if ASKED.search(str(ask or "")) else ""


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for a board or a timeline, and with no other."""
    return ([RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}
