"""Numbered evidence of an answer (design 0.7b §4.2).

`markers` and `strip` share one pattern with `static/markdown.js`: `[3]` or `[1, 3]`, not preceded by
an ASCII letter, digit, `_` or `)` and not followed by `(`, never inside a code span or a fence.
`bind` turns what the model was given, and the files its answer names, into numbered items;
`hook` is the answer hook of `web.run_ask`. Blocks (reads the warehouse): call it off the event loop.
"""
from __future__ import annotations

import re

from . import files, md
from .config import Project

PATTERN = re.compile(r"(?<![A-Za-z0-9_)])\[(\d{1,2}(?:\s*,\s*\d{1,2}){0,4})\](?!\()")
# The same shape as `REFERENCE` in static/ask.js: `source/path`, `source/path:12`, `source/path:12-15`.
REFERENCE = re.compile(r"([^/\n]+)/([^:\n]*[^:/\n])(?::(\d{1,7})(?:-(\d{1,7}))?)?")
TEXT_CHARS = 1200  # of one item
REF_LINES, REF_FIRST, MAX_REFS = 40, 12, 10
_TICKS = re.compile(r"`+")
_BEFORE = re.compile(r"[ \t]*\Z")


def _code_spans(line: str) -> list[tuple[int, int]]:
    """(start, end) of the inline code spans of one line: a run of backticks up to the next run of
    the same length. Linear: the runs are matched from the right."""
    runs = [(m.start(), m.end()) for m in _TICKS.finditer(line)]
    nxt: dict[int, int] = {}  # length -> index of the next run of that length
    follow = [-1] * len(runs)
    for i in range(len(runs) - 1, -1, -1):
        length = runs[i][1] - runs[i][0]
        follow[i] = nxt.get(length, -1)
        nxt[length] = i
    spans, i = [], 0
    while i < len(runs):
        j = follow[i]
        if j < 0:
            i += 1
            continue
        spans.append((runs[i][0], runs[j][1]))
        i = j + 1
    return spans


def _scan(text: str) -> tuple[str, list[tuple[str, bool]]]:
    """(text with line endings made "\\n", [(line, inside a top-level fence)])."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        fence = md._fence_at(lines, i)
        end = fence[2] if fence else i + 1
        out += [(line, bool(fence)) for line in lines[i:end]]
        i = end
    return text, out


def _masked(text: str) -> tuple[str, str]:
    """(the text, the same with every character of a fence or a code span replaced by NUL, so that
    offsets agree)."""
    text, lines = _scan(text)
    out = []
    for line, fenced in lines:
        hidden = list(line)
        for start, end in [(0, len(line))] if fenced else _code_spans(line):
            hidden[start:end] = "\0" * (end - start)
        out.append("".join(hidden))
    return text, "\n".join(out)


def markers(text: str) -> list[int]:
    """The evidence numbers an answer cites, in order of appearance (repeats kept)."""
    _, masked = _masked(text)
    return [int(n) for found in PATTERN.finditer(masked) for n in re.split(r"\s*,\s*", found[1])]


def strip(text: str) -> str:
    """`text` without its markers (and the spaces right before them)."""
    text, masked = _masked(text)
    parts, at = [], 0
    for found in PATTERN.finditer(masked):
        start = found.start() - len(_BEFORE.search(masked, at, found.start())[0])
        parts.append(text[at:start])
        at = found.end()
    parts.append(text[at:])
    return "".join(parts)


def _span(lines: str) -> tuple[int, int] | None:
    found = re.fullmatch(r"(\d+)-(\d+)", str(lines or ""))
    return (int(found[1]), int(found[2])) if found else None


def _references(text: str, known: set[str]) -> list[tuple[str, str, int | None, int | None]]:
    """The inline code spans outside fences that name a file of a known source, in order of first
    appearance, without repeats, at most MAX_REFS."""
    found, seen = [], set()
    for line, fenced in _scan(text)[1]:
        for start, end in [] if fenced else _code_spans(line):
            ticks = len(_TICKS.match(line, start)[0])
            ref = REFERENCE.fullmatch(line[start + ticks:end - ticks])
            if not ref or ref[1] not in known:
                continue
            a = int(ref[3]) if ref[3] else None
            key = (ref[1], ref[2], a, int(ref[4]) if ref[4] else a)
            if key not in seen:
                seen.add(key)
                found.append(key)
            if len(found) == MAX_REFS:
                return found
    return found


def bind(project: Project, answer) -> list[dict]:
    """The numbered items of an answer: `doc` for each snippet it was given (n = 1…k), `sql` (n = k+1)
    when it has a final SQL and snippets were numbered, `ref` for each file its text names that no
    snippet covers (the next numbers). Item: {"n", "kind", "source", "path", "lines", "text"}; `sql`
    has only "n" and "kind"."""
    items = [{"n": int(s["n"]), "kind": "doc", "source": s["source"], "path": s["path"], "lines": s["lines"],
              "text": str(s.get("content") or s.get("text") or "")[:TEXT_CHARS],
              **({"by": "meaning"} if s.get("by") == "meaning" else {}),  # found by 의미 검색 alone
              **({"found": s["found"]} if s.get("found") in ("words", "meaning", "both") else {}),  # 키워드 · 의미 · 둘 다
              **({"scores": s["scores"]} if isinstance(s.get("scores"), dict) and s["scores"] else {}),
              **({"spec": s["spec"]} if s.get("spec") else {}),  # '§3.5.1.2 · 212쪽' of a spec section
              **({"image": s["image"]} if s.get("image") else {}),  # a picture's sha (imgstore): its chip shows it
              **({"table": int(s["table"])} if isinstance(s.get("table"), int) else {})}  # a table's id (doctables)
             for s in answer.evidence or []]
    if items and answer.sql and answer.cite:  # the number was only offered when they were numbered
        items.append({"n": len(items) + 1, "kind": "sql"})
    known = {s["name"] for s in project.load().get("sources", []) if isinstance(s, dict) and "name" in s}
    docs = [i for i in items if i["kind"] == "doc"]
    for source, path, a, b in _references(answer.text or "", known):
        if any(d["source"] == source and d["path"] == path and _overlaps(d["lines"], a, b) for d in docs):
            continue
        item = _read(project, source, path, a, b)
        if item:
            items.append({"n": len(items) + 1, **item})
    return items


def _overlaps(lines: str, a: int | None, b: int | None) -> bool:
    span = _span(lines)
    if a is None:  # the file as a whole
        return True
    return bool(span) and a <= span[1] and span[0] <= (b or a)


def _read(project: Project, source: str, path: str, a: int | None, b: int | None) -> dict | None:
    """A `ref` item from the warehouse, or None when it does not hold the file (or those lines)."""
    start = a or 1
    count = min((b or a) - start + 1, REF_LINES) if a else REF_FIRST
    try:
        got = files.read(project, source, path, start, max(1, count))
    except Exception:  # no warehouse, a query that fails: no item
        return None
    if not got or got["to"] < got["from"]:
        return None
    return {"kind": "ref", "source": source, "path": path, "lines": f"{got['from']}-{got['to']}",
            "text": got["text"][:TEXT_CHARS]}


def hook(project: Project, hub, ask, answer) -> dict:
    """Answer hook: what is added to the entry. {} when the question asked for no numbers and the
    answer names no file the warehouse holds."""
    items = bind(project, answer)
    if not (answer.cite or any(i["kind"] == "ref" for i in items)):
        return {}
    return {"evidence": items, "cite": bool(answer.cite)}
