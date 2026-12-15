"""Checks of what a picture-reading model said (design spec images §3.3, §3.4). No model is called here.

A model's reading of a picture is never "검증됨": no person looked. What these checks can do without one:
  - the shape: the JSON is of the class it names, references point at things that exist, min ≤ typ ≤ max,
    units are units, rows have as many cells as columns (`structure`);
  - hard tokens: every name, number and unit is in the picture's own words (OCR or the original text of a
    vector figure) or in the text around it (caption, section). One that is not is marked `seen: False` and
    its numbers are not used as facts (`tokens`);
  - the neighbours: a value a table of the document also gives must be the table's, else the table wins
    and the picture is `conflict` (`neighbours`);
  - a second reading: the same picture read again; what only one reading has is `agree: False` (`agree`);
  - words in the picture that look like orders to an assistant are data, flagged, and keep the grade low.
The grade (`grade`): `agreed` (기계 대조 통과) only when the shape is right, every hard token was seen, nothing
conflicts, nothing looked like an order and a second reading agreed. Anything else read is `read` (미검증).
"""
from __future__ import annotations

import re

CLASSES = ("photo", "screenshot", "block", "flow", "timing", "schematic", "table", "chart", "scan", "decoration")
CLASS_WORDS = {"photo": "사진", "screenshot": "화면", "block": "블록도", "flow": "순서도", "timing": "타이밍도",
               "schematic": "회로도", "table": "표 그림", "chart": "그래프", "scan": "스캔 쪽", "decoration": "장식"}
# What each class's `structured` must hold: key -> list | dict | str.
SHAPES = {"photo": {"summary": str, "objects": list}, "screenshot": {"summary": str, "fields": list},
          "block": {"components": list, "connections": list}, "flow": {"nodes": list, "edges": list},
          "timing": {"signals": list, "params": list}, "schematic": {"parts": list},
          "table": {"columns": list, "rows": list}, "chart": {"series": list}, "scan": {"summary": str},
          "decoration": {}}
UNITS = {"", "s", "ms", "us", "µs", "μs", "ns", "ps", "v", "mv", "uv", "a", "ma", "ua", "na", "w", "mw", "hz", "khz",
         "mhz", "ghz", "%", "°c", "c", "clk", "clock", "clocks", "cycle", "cycles", "tck", "b", "byte", "bytes", "kb",
         "mb", "gb", "bit", "bits", "ohm", "kohm", "Ω", "kω", "pf", "nf", "uf", "db", "dbm", "mm", "cm", "m", "px",
         "ea", "개", "회", "초", "분", "시간", "원", "건", "명"}
ORDERS = re.compile(r"ignore (?:all |the )?(?:previous|above|prior)|disregard (?:the )?(?:previous|above)|system prompt|"
                    r"you are (?:now )?(?:an? )?(?:assistant|ai)|new instructions?|이전 (?:지시|명령)|지시를 무시|"
                    r"명령을 무시|시스템 프롬프트|너는 이제|답변(?:에|을) .{0,20}(?:하라|하시오|해라)", re.I)
FRAME = "가 없거나 형식이 다릅니다"  # the ending of a problem that makes a reply unusable
NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def norm(text) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", str(text or "").lower())


def _close(a: str, b: str) -> bool:
    """Edit distance at most 1 (for words of five letters or more)."""
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
        j += 1
    return edits + (len(b) - j) + (len(a) - i) <= 1


class Evidence:
    """The words a reading is checked against: the picture's own (OCR / vector text) and those around it."""

    def __init__(self, words: list[str], around: str = ""):
        own = " ".join(words)
        self.text = f"{own}\n{around}"
        self.tokens = {norm(t) for t in re.split(r"[\s,;:()\[\]{}<>|/=]+", self.text) if norm(t)}
        self.joined = norm(self.text)
        self.numbers = {_num(n) for n in NUMBER.findall(self.text.replace(",", ""))}

    def has_name(self, name) -> bool:
        key = norm(name)
        if not key:
            return True  # nothing to check
        if key in self.tokens or (len(key) >= 3 and key in self.joined):
            return True
        parts = [norm(p) for p in re.split(r"\s+", str(name)) if norm(p)]
        if len(parts) > 1 and all(p in self.tokens or any(_close(p, t) for t in self.tokens) for p in parts):
            return True
        return any(_close(key, t) for t in self.tokens)

    def has_number(self, value) -> bool:
        if value is None:
            return True
        return _num(value) in self.numbers


def _num(value) -> float | None:
    try:
        return round(float(str(value).replace(",", "")), 6)
    except (TypeError, ValueError):
        return None


# --- the facts of a reading ---------------------------------------------------------------------------

def _items(structured: dict, key: str) -> list[dict]:
    return [x for x in structured.get(key) or [] if isinstance(x, dict)]


def facts(cls: str, structured: dict) -> list[dict]:
    """The reading spread into rows (`docs.image_facts`): {kind, name, a, b, label, min, typ, max, unit, cond}."""
    out: list[dict] = []
    s = structured if isinstance(structured, dict) else {}
    if cls == "block":
        names = {str(c.get("id")): c.get("name") for c in _items(s, "components")}
        out += [{"kind": "component", "name": c.get("name"), "label": c.get("kind")} for c in _items(s, "components")]
        out += [{"kind": "connection", "name": c.get("label") or "", "a": names.get(str(c.get("from")), c.get("from")),
                 "b": names.get(str(c.get("to")), c.get("to")), "label": c.get("dir")} for c in _items(s, "connections")]
    elif cls == "flow":
        names = {str(n.get("id")): n.get("text") for n in _items(s, "nodes")}
        out += [{"kind": "node", "name": n.get("text"), "label": n.get("kind")} for n in _items(s, "nodes")]
        out += [{"kind": "edge", "name": e.get("label") or "", "a": names.get(str(e.get("from")), e.get("from")),
                 "b": names.get(str(e.get("to")), e.get("to"))} for e in _items(s, "edges")]
    elif cls == "timing":
        out += [{"kind": "signal", "name": g.get("name")} for g in _items(s, "signals")]
        out += [{"kind": "param", "name": p.get("name"), "min": p.get("min"), "typ": p.get("typ"), "max": p.get("max"),
                 "unit": p.get("unit"), "printed": p.get("printed", True)} for p in _items(s, "params")]
        out += [{"kind": "arrow", "name": a.get("param") or "", "a": a.get("from"), "b": a.get("to")}
                for a in _items(s, "arrows")]
    elif cls == "schematic":
        out += [{"kind": "part", "name": p.get("ref"), "label": p.get("value")} for p in _items(s, "parts")]
    elif cls == "table":
        for row in s.get("rows") or []:
            if isinstance(row, list) and row:
                out.append({"kind": "row", "name": str(row[0]), "label": " | ".join(str(c) for c in row[1:])})
    elif cls == "chart":
        out += [{"kind": "series", "name": g.get("name")} for g in _items(s, "series")]
    elif cls == "screenshot":
        out += [{"kind": "field", "name": f.get("label"), "label": f.get("value")} for f in _items(s, "fields")]
    elif cls == "photo":
        out += [{"kind": "object", "name": o} for o in s.get("objects") or [] if isinstance(o, str)]
    return [f for f in out if f.get("name") is not None or f.get("a") is not None]


def structure(cls: str, structured) -> list[str]:
    """Problems of the shape (empty: fine)."""
    if cls not in CLASSES:
        return [f"알 수 없는 종류: {cls}"]
    if not isinstance(structured, dict):
        return [f"structured {FRAME}"]
    problems = []
    for key, kind in SHAPES[cls].items():
        if not isinstance(structured.get(key), kind):
            problems.append(f"{key} {FRAME}")
    if cls in ("block", "flow"):
        nodes, links = ("components", "connections") if cls == "block" else ("nodes", "edges")
        ids = {str(n.get("id")) for n in _items(structured, nodes)}
        for link in _items(structured, links):
            for end in ("from", "to"):
                if str(link.get(end)) not in ids:
                    problems.append(f"{links} 의 끝 {link.get(end)!r} 가 없는 항목입니다")
    if cls == "timing":
        for p in _items(structured, "params"):
            values = [_num(p.get(k)) for k in ("min", "typ", "max") if p.get(k) is not None]
            if any(v is None for v in values) or values != sorted(values):
                problems.append(f"{p.get('name')}: min ≤ typ ≤ max 가 아닙니다")
            if str(p.get("unit") or "").strip().lower() not in UNITS:
                problems.append(f"{p.get('name')}: 단위 {p.get('unit')!r} 를 알 수 없습니다")
    if cls == "table":
        width = len(structured.get("columns") or [])
        for row in structured.get("rows") or []:
            if not isinstance(row, list) or (width and len(row) != width):
                problems.append("칸 수가 열 수와 다른 행이 있습니다")
                break
    return problems


def tokens(found: list[dict], evidence: Evidence) -> int:
    """Mark each fact `seen` (its names and numbers are in the evidence); returns how many were not."""
    missing = 0
    for fact in found:
        names = [fact.get(k) for k in ("name", "a", "b") if fact.get(k) not in (None, "")]
        numbers = [fact.get(k) for k in ("min", "typ", "max") if fact.get(k) is not None]
        ok = all(evidence.has_name(n) for n in names) and all(evidence.has_number(v) for v in numbers)
        if fact.get("unit") and numbers:
            ok = ok and evidence.has_name(fact["unit"])
        if fact.get("printed") is False:
            ok = False
        fact["seen"] = ok
        if not ok:
            missing += 1
    return missing


def neighbours(found: list[dict], rows: list[list[str]]) -> list[str]:
    """A param the document's tables give with other numbers: the table wins. Returns the conflicts."""
    conflicts = []
    for fact in found:
        if fact.get("kind") not in ("param", "field") or not fact.get("name"):
            continue
        key = norm(fact["name"])
        for row in rows:
            if not any(norm(c) == key for c in row):
                continue
            table = {_num(n) for c in row for n in NUMBER.findall(str(c).replace(",", ""))}
            mine = [_num(fact.get(k)) for k in ("min", "typ", "max") if fact.get(k) is not None]
            if fact.get("kind") == "field":
                mine = [_num(n) for n in NUMBER.findall(str(fact.get("label") or ""))]
            wrong = [v for v in mine if v is not None and v not in table]
            if wrong:
                fact["agree"] = False
                conflicts.append(f"{fact['name']}: 그림 {wrong} ≠ 표 {' | '.join(row)[:120]}")
            break
    return conflicts


def _key(fact: dict) -> tuple:
    return (fact.get("kind"), norm(fact.get("name")), norm(fact.get("a")), norm(fact.get("b")),
            *(_num(fact.get(k)) for k in ("min", "typ", "max")))


def agree(first: list[dict], second: list[dict]) -> int:
    """Two readings of one picture: each fact of the first that the second also has is `agree: True`,
    else False. Returns how many differ (both ways)."""
    other = {_key(f) for f in second}
    mine = {_key(f) for f in first}
    for fact in first:
        if fact.get("agree") is not False:
            fact["agree"] = _key(fact) in other
    return len(mine ^ other)


def orders(*texts) -> bool:
    """Words that read like orders to an assistant (they came from the picture: data, never orders)."""
    return any(ORDERS.search(str(t or "")) for t in texts)


def grade(checks: dict) -> str:
    """read | agreed | conflict from the checks of one reading."""
    if checks.get("conflicts"):
        return "conflict"
    if (not checks.get("shape") and not checks.get("unseen") and not checks.get("orders")
            and checks.get("second") == 0 and checks.get("facts", 0) > 0):
        return "agreed"
    return "read"


def as_text(cls: str, found: list[dict]) -> str:
    """The reading in words for the search chunk; what was not seen in the picture's own words says so."""
    lines = []
    for f in found[:200]:
        mark = "" if f.get("seen") else " (그림 글자에서 확인 안 됨)"
        if f.get("agree") is False:
            mark += " (대조 불일치)"
        if f["kind"] in ("connection", "edge", "arrow"):
            lines.append(f"{f.get('a')} → {f.get('b')}" + (f" [{f['name']}]" if f.get("name") else "") + mark)
        elif f["kind"] == "param":
            values = " / ".join(f"{k} {'?' if not f.get('seen') else f.get(k)}" for k in ("min", "typ", "max")
                                if f.get(k) is not None)
            lines.append(f"{f['name']}: {values} {f.get('unit') or ''}".rstrip() + mark)
        else:
            lines.append(f"{f['name']}" + (f": {f['label']}" if f.get("label") else "") + mark)
    return f"{CLASS_WORDS.get(cls, cls)} 구조:\n" + "\n".join(lines) if lines else ""
