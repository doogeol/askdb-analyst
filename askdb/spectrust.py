"""The deterministic anchor of spec answers (docs/design-spec-trust.md §3.1, §3.2, §3.4 merge, §5.4 mutate).

No model is called here. `facts()` and `quoted()` are the two normalising functions every checker,
grader and probe shares; `verify()` runs C1–C9 on an answer; `merge()` folds in the judgements a
model made (a judgement only counts when its deciding quote is a substring of the text it judged);
`mutate()` plants the six kinds of error the verifier is measured with. Data shapes: docs/trust-contract.md.
"""
from __future__ import annotations

import math
import random
import re
import unicodedata
from dataclasses import dataclass, field
from itertools import groupby

import duckdb

TITLES = {"C1": "인용", "C2": "토큰", "C3": "묶임", "C4": "인용문", "C5": "순서", "C6": "수준", "C7": "그림",
          "C8": "빠진 조건", "C9": "부정"}
DET_ONLY = "결정적 검사만"
NO_HUMAN = "사람 확인 없음"
QUOTE_MIN = 12
LEVEL_RANK = {"may": 1, "should": 2, "must": 3, "mustnot": 3}

_NO = r"(?<![A-Za-z0-9_])"
_AFTER = r"(?![A-Za-z0-9_])"
_HEX = r"(?:0x[0-9A-Fa-f]+|[0-9A-Fa-f]*\d[0-9A-Fa-f]*h)"
ADDR_RANGE = re.compile(_NO + "(" + _HEX + r")\s*(?:–|—|-|~|\bto\b)\s*(" + _HEX + ")" + _AFTER)
HEXNUM = re.compile(_NO + r"(0x[0-9A-Fa-f]+|[0-9A-Fa-f]*\d[0-9A-Fa-f]*h)" + _AFTER)
BINARY = re.compile(_NO + r"([01]+)b" + _AFTER)
DECIMAL_EQ = re.compile(r"=\s*(\d+)(?![\d.])")
BITS_BRACKET = re.compile(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]")
BITS_ONE = re.compile(r"\[(\d+)\]")
BITS_WORD = re.compile(r"(?i)(?<![A-Za-z])bits?\s*(\d+)(?:\s*(?:[:–-]|\.\.)\s*(\d+))?|비트\s*(\d+)(?:\s*(?:[:–-])\s*(\d+))?")
UNITS = {"ps": ("s", 1e-12), "ns": ("s", 1e-9), "nsec": ("s", 1e-9), "us": ("s", 1e-6), "usec": ("s", 1e-6),
         "ms": ("s", 1e-3), "msec": ("s", 1e-3), "s": ("s", 1.0), "sec": ("s", 1.0),
         "Hz": ("Hz", 1.0), "kHz": ("Hz", 1e3), "MHz": ("Hz", 1e6), "GHz": ("Hz", 1e9),
         "bps": ("bps", 1.0), "kbps": ("bps", 1e3), "Mbps": ("bps", 1e6), "Gbps": ("bps", 1e9),
         "V": ("V", 1.0), "mV": ("V", 1e-3), "mA": ("A", 1e-3), "%": ("%", 0.01)}
QTY = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(" + "|".join(sorted(
    (re.escape(u) for u in list(UNITS) + ["µs", "μs"]), key=len, reverse=True)) + r")(?![A-Za-z0-9_])")
VERSION = re.compile(r"(?i)(?:\bv|\bversion\s*|개정\s*)(\d+\.\d+)(?![\d.])")
NAME = re.compile(_NO + r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+" + _AFTER)
SYMBOL = re.compile(_NO + r"T\d{1,2}" + _AFTER)
LOC = [("sec", re.compile(r"§\s*(\d+(?:\.\d+)*)")), ("sec", re.compile(r"(?i)\bsection\s+(\d+(?:\.\d+)*)")),
       ("table", re.compile(r"(?i)\btable\s+([A-Z]?\d+(?:[-.]\d+)*)")),
       ("fig", re.compile(r"(?i)\b(?:figure|fig\.)\s*([A-Z]?\d+(?:[-.]\d+)*)")),
       ("fig", re.compile(r"그림\s*(\d+(?:[-.]\d+)*)")),
       ("page", re.compile(r"(\d+)\s*쪽")), ("page", re.compile(r"(?i)\bpages?\s+(\d+)")),
       ("page", re.compile(r"(?i)\bp\.\s*(\d+)"))]
LEVELS = [("mustnot", re.compile(r"(?i)\b(?:shall|must)\s+not\b|금지|해서는\s*안|하지\s*않아야|되지\s*않아야")),
          ("must", re.compile(r"(?i)\b(?:shall|must)\b|해야\s*(?:한다|합니다|함)|필수")),
          ("should", re.compile(r"(?i)\bshould\b|권장")),
          ("may", re.compile(r"(?i)\bmay\b|할\s*수\s*있(?:다|습니다)|선택"))]
ACCESS = [("W1C", re.compile(r"(?i)write[- ]?1[- ]?to[- ]?clear" + "|" + _NO + r"W1C" + _AFTER)),
          ("RO", re.compile(r"(?i)read[- ]?only|읽기\s*전용|" + _NO + r"RO" + _AFTER)),
          ("WO", re.compile(r"(?i)write[- ]?only|쓰기\s*전용|" + _NO + r"WO" + _AFTER)),
          ("RW", re.compile(r"(?i)read\s*/\s*write|읽기\s*/\s*쓰기|읽기\s*및\s*쓰기|R/W|" + _NO + r"RW" + _AFTER)),
          ("RC", re.compile(_NO + r"RC" + _AFTER))]
CITE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]|\{F(\d+)\}")
LIST_ITEM = re.compile(r"^\s*(?:(\d+)[.)]|[-*•])\s+(.*)$")
SENTENCE_END = re.compile(r"([.!?。](?:\s*(?:\[\d+(?:\s*,\s*\d+)*\]|\{F\d+\}))*)(?:\s+|$)")
QUOTES = [re.compile(r'"([^"\n]+)"'), re.compile(r"“([^”\n]+)”"), re.compile(r"「([^」\n]+)」")]
WRITE_VERB = re.compile(r"(?i)쓴다|쓰|쓴 |설정|켠|켜|활성|지운|\b(?:set|write|writes|program|enable|clear)\b")
NEGATION = re.compile(r"없다|없습니다|않는다|않습니다|필요\s*없|지원하지|(?i:not supported|no need|does not|is not required|cannot)")
NEG_OK = re.compile(r"근거에 없음|창고에 없음|이 문서에 (?:없|정의 없)|근거를 찾지 못")
COND_TRIM = [re.compile(r"\((?:[^()]*?(?:=|일 때|when|if|If)[^()]*?)\)"), re.compile(r"^(?:If|When|if|when)\b[^,]*,\s*"),
             re.compile(r"^[^,.]*?(?:일 때|인 경우|이면|면)\s*,?\s*")]


@dataclass(frozen=True)
class Fact:
    kind: str
    value: object
    span: tuple
    raw: str


@dataclass
class Claim:
    idx: int
    text: str
    cites: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    quotes: list = field(default_factory=list)
    item: int | None = None
    span: tuple = (0, 0)
    table: bool = False


@dataclass
class Planted:
    kind: str
    text: str
    original: str
    check: str
    expect: str = "caught"


# --- facts ------------------------------------------------------------------------------------------

def _num(raw: str) -> tuple[int, int | None, bool]:
    """(integer, digit count, was a hex form) of a hex literal."""
    t = raw.lower()
    if t.startswith("0x"):
        return int(t[2:], 16), len(t) - 2, True
    return int(t[:-1], 16), len(t) - 1, True


def _bitref(text: str, at: int) -> bool:
    """A `[n]` at `at` is a bit when the token just before it is an address or a name."""
    before = text[:at]
    return bool(re.search(r"(?:0x[0-9A-Fa-f]+|(?<![A-Za-z0-9_])[0-9A-Fa-f]*\d[0-9A-Fa-f]*h|[A-Z][A-Z0-9]*_[A-Z0-9_]+)$", before))


def facts(text: str, names=()) -> list[Fact]:
    """The hard tokens of a text, normalised (docs/trust-contract.md). `names`: more names to find
    (register, field and procedure names the warehouse knows)."""
    out: list[Fact] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return not any(a < y and x < b for x, y in taken)

    def add(kind, value, a, b):
        taken.append((a, b))
        out.append(Fact(kind, value, (a, b), text[a:b]))

    for m in ADDR_RANGE.finditer(text):
        (lo, nlo, _), (hi, nhi, _) = _num(m[1]), _num(m[2])
        if min(nlo, nhi) >= 3 and lo <= hi and free(*m.span()):
            add("addr", (lo, hi), *m.span())
    for m in HEXNUM.finditer(text):
        if not free(*m.span()):
            continue
        n, digits, _ = _num(m[1])
        if digits >= 3:
            add("addr", (n, n), *m.span())
        else:
            add("value", (n, digits if m[1].lower().endswith("h") else None), *m.span())
    for m in BITS_BRACKET.finditer(text):
        a, b = int(m[1]), int(m[2])
        if free(*m.span()):
            add("bits", (max(a, b), min(a, b)), *m.span())
    for m in BITS_ONE.finditer(text):
        if _bitref(text, m.start()) and free(*m.span()):
            add("bits", (int(m[1]), int(m[1])), *m.span())
    for m in BITS_WORD.finditer(text):
        hi, lo = (m[1], m[2]) if m[1] else (m[3], m[4])
        a, b = int(hi), int(lo if lo is not None else hi)
        if free(*m.span()):
            add("bits", (max(a, b), min(a, b)), *m.span())
    for m in QTY.finditer(text):
        unit = {"µs": "us", "μs": "us"}.get(m[2], m[2])
        dim, mult = UNITS[unit]
        if free(*m.span()):
            add("qty", (float(f"{float(m[1]) * mult:.12g}"), dim), *m.span())
    for m in VERSION.finditer(text):
        if free(*m.span()):
            add("ver", m[1], *m.span())
    for m in BINARY.finditer(text):
        if free(*m.span()):
            add("value", (int(m[1], 2), len(m[1])), *m.span())
    for m in DECIMAL_EQ.finditer(text):
        if free(m.start(1), m.end(1)):
            add("value", (int(m[1]), None), m.start(1), m.end(1))
    for m in NAME.finditer(text):
        if free(*m.span()):
            add("name", m[0].upper(), *m.span())
    for name in sorted({n for n in names if n and len(n) >= 3 and n.upper() != "RESERVED"}, key=len, reverse=True):
        for m in re.finditer(_NO + re.escape(name) + _AFTER, text, re.I):
            if free(*m.span()):
                add("name", name.upper(), *m.span())
    for m in SYMBOL.finditer(text):
        if free(*m.span()):
            add("sym", m[0], *m.span())
    for kind, pattern in LOC:
        for m in pattern.finditer(text):
            if free(*m.span()):
                add("loc", (kind, m[1]), *m.span())
    for level, pattern in LEVELS:
        for m in pattern.finditer(text):
            if free(*m.span()):
                add("level", level, *m.span())
    for access, pattern in ACCESS:
        for m in pattern.finditer(text):
            if free(*m.span()):
                add("access", access, *m.span())
    return sorted(out, key=lambda f: f.span)


_DASH = str.maketrans({"–": "-", "—": "-", "‐": "-", "‑": "-", "−": "-", "“": '"', "”": '"', "‘": "'", "’": "'",
                       " ": " ", "­": ""})


def _norm(text: str, join_hyphen: bool) -> str:
    t = unicodedata.normalize("NFKC", text).translate(_DASH)
    t = re.sub(r"-[ \t]*\n[ \t]*", "" if join_hyphen else "-", t)
    return re.sub(r"\s+", " ", t).strip()


def quoted(quote: str, source_text: str) -> bool:
    """True when `quote` (after normalising white space, a hyphen at a line break, dashes and quote
    marks) is a substring of `source_text`. Case counts. `…` or `...` between pieces: each piece
    must be found, in order."""
    if not quote or not source_text:
        return False
    parts = [p for p in re.split(r"…|\.\.\.", quote.strip().strip('"“”「」')) if p.strip()]
    if not parts:
        return False
    for join in (True, False):
        hay, at = _norm(source_text, join), 0
        for part in parts:
            needle = _norm(part, join)
            found = hay.find(needle, at) if needle else -1
            if found < 0:
                break
            at = found + len(needle)
        else:
            return True
    return False


# --- claims -----------------------------------------------------------------------------------------

def _cites(text: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for m in CITE.finditer(text):
        if m[1] is not None:
            if _bitref(text, m.start()):
                continue
            found += [("n", int(x)) for x in re.split(r"\s*,\s*", m[1])]
        else:
            found.append(("F", int(m[2])))
    return found


def claims(text: str, names=()) -> list[Claim]:
    """The sentences of an answer (a list item and a table row each count as one), with their cites,
    hard tokens and quoted passages."""
    out: list[Claim] = []
    pos, fenced = 0, False
    for line in text.split("\n"):
        start, pos = pos, pos + len(line) + 1
        body = line.strip()
        if body.startswith("```"):
            fenced = not fenced
            continue
        if fenced or not body or body.startswith("#") or re.fullmatch(r"[|:\-\s]+", body):
            continue
        offset = start + (len(line) - len(line.lstrip()))
        number = None
        table = body.startswith("|")
        item = LIST_ITEM.match(body)
        if item:
            number = int(item[1]) if item[1] else None
            offset += len(body) - len(item[2])
            body = item[2]
        pieces: list[tuple[int, str]] = []
        if table or item:
            pieces = [(0, body)]
        else:
            last = 0
            for m in SENTENCE_END.finditer(body):
                pieces.append((last, body[last:m.end(1)]))
                last = m.end()
            if last < len(body):
                pieces.append((last, body[last:]))
        for rel, piece in pieces:
            piece_text = piece.strip()
            if not re.search(r"\w", piece_text):
                continue
            a = offset + rel + (len(piece) - len(piece.lstrip()))
            cleaned = piece_text
            c = Claim(idx=len(out), text=piece_text, cites=_cites(cleaned), item=number, span=(a, a + len(piece_text)),
                      table=table)
            c.facts = facts(cleaned, names)
            c.quotes = [q for pattern in QUOTES for q in pattern.findall(cleaned) if len(q.strip()) >= QUOTE_MIN]
            out.append(c)
    return out


# --- the warehouse side -----------------------------------------------------------------------------

def _lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _where(scope, alias: str = "") -> str:
    if scope is None:
        return "TRUE"
    a = alias + "." if alias else ""
    if not scope:
        return "FALSE"
    return "(" + " OR ".join(f"({a}source = {_lit(s)} AND {a}path = {_lit(p)})" for s, p in scope) + ")"


def _rows(con, sql: str) -> list[tuple]:
    try:
        return con.execute(sql).fetchall()
    except duckdb.Error:
        return []


def known_names(con, scope=None) -> list[str]:
    where = _where(scope)
    names: set[str] = set()
    for table in ("fields", "regs", "procs"):
        names |= {r[0] for r in _rows(con, f"SELECT DISTINCT name FROM docs.{table} WHERE {where} AND name IS NOT NULL")}
    return sorted(n for n in names if n)


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-15)


class _Pool:
    """The hard tokens of a text, to ask 'is this one in it'."""

    def __init__(self, text: str, names=()):
        self.text = text
        self.upper = text.upper()
        self.facts = facts(text, names)
        self.ints = {int(m[0]) for m in re.finditer(r"(?<![\w.])\d+(?![\w.])", text)}
        for f in self.facts:
            if f.kind == "value":
                self.ints.add(f.value[0])
            elif f.kind == "addr":
                self.ints.add(f.value[0])

    def has(self, fact: Fact) -> bool:
        kind, v = fact.kind, fact.value
        same = [f.value for f in self.facts if f.kind == kind]
        if kind == "addr":
            return any(lo <= v[0] and v[1] <= hi for lo, hi in same)
        if kind == "value":
            return v[0] in self.ints
        if kind == "qty":
            return any(d == v[1] and _close(a, v[0]) for a, d in same)
        if kind in ("bits", "loc"):
            return v in same
        if kind == "ver":
            return v in same or bool(re.search(r"(?<![\d.])" + re.escape(v) + r"(?![\d.])", self.text))
        if kind in ("name", "sym"):
            return bool(re.search(_NO + re.escape(str(v).upper()) + _AFTER, self.upper))
        return True


def _in_scope(con, scope, fact: Fact) -> bool:
    """(c): is the token somewhere in the documents in range."""
    where, kind, v = _where(scope), fact.kind, fact.value
    one = lambda sql: bool(_rows(con, sql))  # noqa: E731
    if kind == "addr":
        return one(f"SELECT 1 FROM docs.regs WHERE {where} AND addr_lo <= {v[0]} AND {v[1]} <= addr_hi LIMIT 1") or \
            one(f"SELECT 1 FROM docs.spec_rows WHERE {where} AND addr_lo <= {v[0]} AND {v[1]} <= addr_hi LIMIT 1")
    if kind == "bits":
        return one(f"SELECT 1 FROM docs.fields WHERE {where} AND bit_hi = {v[0]} AND bit_lo = {v[1]} LIMIT 1")
    if kind == "value":
        return (one(f"SELECT 1 FROM docs.field_values WHERE {where} AND value = {v[0]} LIMIT 1")
                or one(f"SELECT 1 FROM docs.proc_steps WHERE {where} AND value = {v[0]} LIMIT 1")
                or one(f"SELECT 1 FROM docs.regs WHERE {where} AND (addr_lo = {v[0]} OR size_bytes = {v[0]}) LIMIT 1"))
    if kind == "qty":
        if v[1] == "s" and one(f"SELECT 1 FROM docs.proc_steps WHERE {where} AND abs(timeout_us - {v[0] * 1e6!r}) < 1e-6 LIMIT 1"):
            return True
        return one(f"SELECT 1 FROM docs.chunks WHERE {where} AND contains(content, {_lit(fact.raw)}) LIMIT 1")
    if kind == "name":
        name = _lit(str(v))
        return any(one(f"SELECT 1 FROM docs.{t} WHERE {where} AND upper(name) = {name} LIMIT 1")
                   for t in ("fields", "regs", "procs")) or \
            one(f"SELECT 1 FROM docs.chunks WHERE {where} AND contains(upper(content), {name}) LIMIT 1")
    if kind == "ver":
        return one(f"SELECT 1 FROM docs.edges WHERE {where} AND rev_min = {_lit(v)} LIMIT 1") or \
            one(f"SELECT 1 FROM docs.chunks WHERE {where} AND contains(content, {_lit(v)}) LIMIT 1")
    if kind == "sym":
        return one(f"SELECT 1 FROM docs.chunks WHERE {where} AND contains(content, {_lit(v)}) LIMIT 1")
    if kind == "loc":
        sub, n = v
        if sub == "sec":
            return one(f"SELECT 1 FROM docs.sections WHERE {where} AND number = {_lit(n)} LIMIT 1")
        if sub == "page":
            return one(f"SELECT 1 FROM docs.chunk_meta WHERE {where} AND page = {int(n)} LIMIT 1")
        word = {"table": "Table", "fig": "Figure"}[sub]
        return one(f"SELECT 1 FROM docs.chunks WHERE {where} AND contains(content, {_lit(word + ' ' + n)}) LIMIT 1")
    return True


def _defs(con, scope, name: str) -> list[dict]:
    """The field definitions of a name: bits, access, register range, listed values."""
    rows = _rows(con, (
        "SELECT f.bit_hi, f.bit_lo, f.access, f.reserved, r.addr_lo, r.addr_hi, r.name, r.size_bytes, f.field_key, f.source, f.path "
        f"FROM docs.fields f JOIN docs.regs r ON r.source = f.source AND r.path = f.path AND r.reg_key = f.reg_key "
        f"WHERE {_where(scope, 'f')} AND upper(f.name) = {_lit(name.upper())}"))
    out = []
    for hi, lo, access, reserved, a, b, reg, size, key, source, path in rows:
        values = _rows(con, (f"SELECT value, reserved FROM docs.field_values WHERE source = {_lit(source)} AND path = {_lit(path)} "
                             f"AND field_key = {_lit(key)}"))
        out.append({"hi": hi, "lo": lo, "access": access, "reserved": reserved, "lo_addr": a, "hi_addr": b, "reg": reg,
                    "size": size, "key": key, "source": source, "path": path,
                    "values": [v for v, r in values if v is not None and not r], "has_values": bool(values)})
    return out


def _regs(con, scope, name: str) -> list[tuple]:
    return _rows(con, f"SELECT addr_lo, addr_hi FROM docs.regs WHERE {_where(scope)} AND upper(name) = {_lit(name.upper())}")


def _steps(con, scope) -> list[dict]:
    rows = _rows(con, (
        "SELECT t.source, t.path, t.proc_key, p.name, t.step_no, t.text, f.name, t.timeout_us, t.timeout_text, t.page "
        "FROM docs.proc_steps t JOIN docs.procs p ON p.source = t.source AND p.path = t.path AND p.proc_key = t.proc_key "
        "LEFT JOIN docs.fields f ON f.source = t.source AND f.path = t.path AND f.field_key = t.field_key "
        f"WHERE {_where(scope, 't')} ORDER BY t.source, t.path, t.proc_key, t.step_no"))
    return [{"source": s, "path": pa, "proc": k, "name": pn, "no": no, "text": tx, "field": fn, "us": us, "tt": tt,
             "page": pg} for s, pa, k, pn, no, tx, fn, us, tt, pg in rows]


# --- the checks -------------------------------------------------------------------------------------

def _check(name, ok, level=None, note=""):
    return {"name": name, "title": TITLES[name], "ok": ok, "level": level, "note": note}


def _factual(c: Claim) -> bool:
    return bool(c.facts) or len(c.text) > 8


def _evidence_texts(evidence, frame):
    items, rows = {}, {}
    for e in evidence or []:
        n = e.get("n")
        if n is None:
            continue
        meta = f" {e.get('spec') or ''}"
        items[int(n)] = {"text": f"{e.get('text') or ''}{meta}", "item": e}
    for r in (frame or {}).get("rows", []):
        m = re.search(r"\d+", str(r.get("id", "")))
        if m:
            meta = f" §{r['section']}" if r.get("section") else ""
            meta += f" {r['page']}쪽" if r.get("page") else ""
            rows[int(m[0])] = {"text": f"{r.get('text') or ''} {r.get('quote') or ''}{meta}", "row": r}
    return items, rows


def _c3(con, scope, c: Claim, steps) -> tuple[str, str] | None:
    """('bad'|'warn', note) when the claim ties a name to a bit, address, access or value its table row does not."""
    names = sorted({f.value for f in c.facts if f.kind == "name"})
    fields = {n: _defs(con, scope, n) for n in names}
    fields = {n: d for n, d in fields.items() if d}
    regs = {n: _regs(con, scope, n) for n in names if n not in fields}
    regs = {n: r for n, r in regs.items() if r}
    bits = [f for f in c.facts if f.kind == "bits"]
    addrs = [f for f in c.facts if f.kind == "addr"]
    access = [f for f in c.facts if f.kind == "access"]
    values = [f for f in c.facts if f.kind == "value" and f.value[1] is not None]
    qtys = [f for f in c.facts if f.kind == "qty" and f.value[1] == "s"]
    if len(fields) == 1:
        (name, defs), = fields.items()
        for f in bits:
            if not any((d["hi"], d["lo"]) == f.value for d in defs):
                hi, lo = defs[0]["hi"], defs[0]["lo"]
                return "bad", f"창고와 다름: 표는 [{hi}:{lo}]" if hi != lo else f"창고와 다름: 표는 [{hi}]"
        for f in addrs:
            if not any(d["lo_addr"] <= f.value[0] and f.value[1] <= d["hi_addr"] for d in defs):
                return "bad", f"창고와 다름: 표는 {defs[0]['lo_addr']:05X}h"
        for f in access:
            if not any(d["access"] == f.value for d in defs):
                return "bad", f"창고와 다름: 표는 {defs[0]['access']}"
        for f in values:
            v = f.value[0]
            width = max(d["hi"] - d["lo"] + 1 for d in defs)
            if v >= 2 ** width or (f.value[1] is not None and f.raw.lower().endswith("b") and f.value[1] > width):
                return "bad", f"창고와 다름: 값이 {width}비트 폭을 넘음"
            if any(d["has_values"] for d in defs) and not any(v in d["values"] for d in defs):
                return "warn", "표에 없는 값"
        mine = [s for s in steps if s["field"] and s["field"].upper() == name and s["us"] is not None]
        for f in qtys:
            if mine and not any(_close(s["us"] * 1e-6, f.value[0]) for s in mine):
                return "bad", f"창고와 다름: 표는 {mine[0]['tt']}"
        return None
    if len(fields) >= 2:
        alld = [d for ds in fields.values() for d in ds]
        for f in bits:
            if not any((d["hi"], d["lo"]) == f.value for d in alld):
                return "warn", "이름과 비트가 한 행에 묶이지 않음"
        for f in addrs:
            if not any(d["lo_addr"] <= f.value[0] and f.value[1] <= d["hi_addr"] for d in alld):
                return "warn", "이름과 주소가 한 행에 묶이지 않음"
        return None
    if regs:
        for f in addrs:
            if not any(lo <= f.value[0] and f.value[1] <= hi for r in regs.values() for lo, hi in r):
                (name, r), = list(regs.items())[:1]
                return "bad", f"창고와 다름: 표는 {r[0][0]:05X}h"
    return None


def _match_steps(c: Claim, steps) -> dict[str, tuple[int, float]]:
    """proc key -> (best matching step no, score) of a list item."""
    mine = {f.value for f in c.facts if f.kind == "name"}
    out: dict[str, tuple[int, float]] = {}
    if not mine:
        return out
    for s in steps:
        theirs = {f.value for f in facts(s["text"])}
        theirs = {x for x in theirs if isinstance(x, str)} | ({s["field"].upper()} if s["field"] else set())
        common = mine & theirs
        if not common or len(common) / max(len(theirs), 1) < 0.5:
            continue
        score = len(common) / max(len(theirs | mine), 1)
        key = (s["source"], s["path"], s["proc"])
        if key not in out or score > out[key][1]:
            out[key] = (s["no"], score)
    return out


def verify(con, answer_text: str, evidence: list[dict], frame: dict | None, scope) -> dict:
    """C1–C9 on an answer (docs/design-spec-trust.md §3.2). Never raises on a missing table."""
    names = known_names(con, scope)
    cl = claims(answer_text or "", names)
    items, rows = _evidence_texts(evidence, frame)
    b_text = "\n".join(v["text"] for v in items.values()) + "\n" + "\n".join(v["text"] for v in rows.values())
    steps = _steps(con, scope)
    pools_b = {("n", n): _Pool(v["text"], names) for n, v in items.items()}
    pools_b.update({("F", n): _Pool(v["text"], names) for n, v in rows.items()})
    whole_b = _Pool(b_text, names)
    out_claims, additions = [], []
    answer_upper = (answer_text or "").upper()
    list_matches: list[tuple[Claim, dict]] = []

    for c in cl:
        checks, reasons, fixed, added = [], [], [], None
        cites = list(c.cites)
        notes_missing = [k for k in cites if k not in pools_b]
        # C1
        exempt = bool(NEG_OK.search(c.text)) or (not c.facts and (len(c.text) <= 8 or c.text.rstrip().endswith((":", "：")))) \
            or (c.table and not c.facts)
        if cites and not notes_missing:
            checks.append(_check("C1", True))
        elif cites:
            checks.append(_check("C1", False, "warn", "없는 인용 " + ", ".join(f"[{k[1]}]" for k in notes_missing)))
        elif exempt:
            checks.append(_check("C1", None))
        else:
            tokens = [f for f in c.facts if f.kind in ("addr", "bits", "value", "qty", "name", "sym", "loc")]
            fits = [k for k, p in pools_b.items() if tokens and k[0] == "n" and all(p.has(f) for f in tokens)]
            if len(fits) == 1:
                added = fits[0][1]
                cites = [fits[0]]
                checks.append(_check("C1", True, None, f"인용 보탬 [{added}]"))
                reasons.append(f"인용 보탬 [{added}]")
            else:
                checks.append(_check("C1", False, "warn", "인용 없음"))
        known_cites = [k for k in cites if k in pools_b]
        a_text = "\n".join((items.get(k[1]) if k[0] == "n" else rows.get(k[1]))["text"] for k in known_cites)
        a_pool = _Pool(a_text, names) if known_cites else whole_b
        # C2
        bad, outside, moved, found_a = [], [], [], 0
        for f in c.facts:
            if f.kind in ("level", "access"):
                continue
            if a_pool.has(f):
                found_a += 1
                continue
            home = next((k for k, p in pools_b.items() if k[0] == "n" and p.has(f)), None)
            if home or whole_b.has(f):
                moved.append(home[1] if home else None)
            elif _in_scope(con, scope, f):
                outside.append(f)
            else:
                bad.append(f)
        if bad:
            checks.append(_check("C2", False, "bad", "근거 없음: " + ", ".join(f.raw for f in bad)))
        elif outside:
            checks.append(_check("C2", False, "warn", "주어진 근거 밖: " + ", ".join(f.raw for f in outside)))
        else:
            checks.append(_check("C2", True if c.facts else None))
            targets = {n for n in moved if n}
            old = [k[1] for k in known_cites if k[0] == "n"]
            if moved and not found_a and len(targets) == 1 and old and old[0] not in targets:
                new = targets.pop()
                fixed.append([old[0], new])
                reasons.append(f"인용 고침 [{old[0]}]→[{new}]")
        # C3
        c3 = _c3(con, scope, c, steps) if c.facts else None
        checks.append(_check("C3", c3 is None if (c.facts and any(f.kind in ("bits", "addr", "access", "value", "qty") for f in c.facts)) else None,
                             c3[0] if c3 else None, c3[1] if c3 else ""))
        # C4
        if c.quotes:
            pool_text = a_text if known_cites else b_text
            missing = [q for q in c.quotes if not quoted(q, pool_text)]
            if missing and known_cites and all(quoted(q, b_text) for q in missing):
                checks.append(_check("C4", True, None, "다른 인용의 글"))
            elif missing:
                checks.append(_check("C4", False, "bad", "인용문이 원문에 없음"))
            else:
                checks.append(_check("C4", True))
        else:
            checks.append(_check("C4", None))
        # C6
        levels = [f.value for f in c.facts if f.kind == "level"]
        source_levels = [f.value for f in a_pool.facts if f.kind == "level"] if levels else []
        if levels and source_levels:
            top = max(LEVEL_RANK[x] for x in source_levels)
            mine = max(levels, key=lambda x: LEVEL_RANK[x])
            if "mustnot" in levels and "mustnot" not in source_levels:
                checks.append(_check("C6", False, "warn", "원문은 금지가 아님"))
            elif LEVEL_RANK[mine] > top:
                word = {1: "MAY", 2: "SHOULD"}.get(top, "")
                checks.append(_check("C6", False, "warn", f"원문은 {word}"))
            else:
                checks.append(_check("C6", True))
        else:
            checks.append(_check("C6", None))
        # C7
        syms = [f for f in c.facts if f.kind == "sym"]
        times = [f for f in c.facts if f.kind == "qty" and f.value[1] == "s"]
        figure_only = any(k[0] == "F" and rows.get(k[1], {}).get("row", {}).get("kind") == "figure" for k in known_cites)
        if (syms and times) or (figure_only and any(f.kind == "qty" for f in c.facts)):
            ok = False
            if syms and not figure_only:
                for s in syms:
                    for text in [a_pool.text, whole_b.text] + [r[0] for r in _rows(
                            con, f"SELECT content FROM docs.chunks WHERE {_where(scope)} AND contains(content, {_lit(s.value)})")]:
                        for m in re.finditer(re.escape(s.value) + _AFTER, text):
                            window = facts(text[m.end():m.end() + 60])
                            if any(f.kind == "qty" and any(f.value == t.value or (f.value[1] == t.value[1] and _close(f.value[0], t.value[0])) for t in times) for f in window):
                                ok = True
            checks.append(_check("C7", ok, None if ok else "bad", "" if ok else "스펙 글에 없는 수치"))
        else:
            checks.append(_check("C7", None))
        # C9
        if NEGATION.search(c.text) and not NEG_OK.search(c.text):
            checks.append(_check("C9", False, "warn", "없다는 주장"))
        else:
            checks.append(_check("C9", None))
        if c.item is not None:
            match = _match_steps(c, steps)
            if match:
                list_matches.append((c, match))
        out_claims.append({"claim": c, "checks": checks, "reasons": reasons, "fixed": fixed, "added": added,
                           "cites": cites, "rows": [rows[k[1]]["row"] for k in known_cites if k[0] == "F" and k[1] in rows]})

    # C5 and the steps in between (C8)
    if list_matches:
        votes: dict[tuple, int] = {}
        for _, m in list_matches:
            for k in m:
                votes[k] = votes.get(k, 0) + 1
        best = max(votes, key=votes.get)
        if votes[best] >= 2:
            seq = [(c, m[best][0]) for c, m in list_matches if best in m]
            for (c0, n0), (c1, n1) in zip(seq, seq[1:]):
                if n1 < n0:
                    entry = out_claims[c1.idx]
                    entry["checks"].append(_check("C5", False, "bad", f"순서가 다름: {n1}↔{n0}"))
            nos = [n for _, n in seq]
            proc_steps = [s for s in steps if (s["source"], s["path"], s["proc"]) == best]
            if nos == sorted(nos):
                for lo, hi in zip(nos, nos[1:]):
                    for s in proc_steps:
                        if lo < s["no"] < hi:
                            additions.append({"kind": "C8", "text": f"빠진 단계 보탬: {s['name']} 단계 {s['no']} — {s['text'][:80]}",
                                              "source": s["source"], "path": s["path"], "key": f"{s['proc']}#{s['no']}",
                                              "page": s["page"], "quote": s["text"]})
    for entry in out_claims:
        if not any(k["name"] == "C5" for k in entry["checks"]):
            entry["checks"].append(_check("C5", None))
    # C8 missing preconditions of a field the answer says to write
    seen_edges: set[str] = set()
    for entry in out_claims:
        c = entry["claim"]
        if not WRITE_VERB.search(c.text):
            continue
        for name in sorted({f.value for f in c.facts if f.kind == "name"}):
            for d in _defs(con, scope, name):
                for kind, a, cond, rev, quote, page, ekey, other in _rows(con, (
                        "SELECT e.kind, e.from_key, e.cond, e.rev_min, e.quote, e.page, e.edge_key, "
                        "CASE WHEN e.from_key = " + _lit(d["key"]) + " THEN e.to_key ELSE e.from_key END "
                        f"FROM docs.edges e WHERE e.source = {_lit(d['source'])} AND e.path = {_lit(d['path'])} "
                        "AND e.kind IN ('gated_by', 'requires_rev', 'mutually_exclusive') AND (e.from_key = " + _lit(d["key"]) +
                        " OR (e.kind = 'mutually_exclusive' AND e.to_key = " + _lit(d["key"]) + "))")):
                    if ekey in seen_edges:
                        continue
                    other_name = next((r[0] for r in _rows(con, (
                        f"SELECT name FROM docs.fields WHERE source = {_lit(d['source'])} AND path = {_lit(d['path'])} AND field_key = {_lit(other)} "
                        f"UNION ALL SELECT name FROM docs.regs WHERE source = {_lit(d['source'])} AND path = {_lit(d['path'])} AND reg_key = {_lit(other)}"))), None)
                    if kind == "gated_by":
                        said = bool(other_name) and other_name.upper() in answer_upper
                        text = "빠진 선행 조건 보탬: " + re.sub(r"\s*=\s*", "=", cond or other_name or "")
                    elif kind == "requires_rev":
                        said = bool(rev) and rev in (answer_text or "")
                        text = f"빠진 선행 조건 보탬: 개정 {rev} 이상"
                    else:
                        said = bool(other_name) and other_name.upper() in answer_upper
                        text = f"빠진 선행 조건 보탬: {other_name} 와 같이 설정 금지"
                    if not said:
                        seen_edges.add(ekey)
                        additions.append({"kind": "C8", "text": text, "source": d["source"], "path": d["path"], "key": ekey,
                                          "page": page, "quote": quote})
    # assemble
    result, patches = [], []
    for entry in out_claims:
        c, checks = entry["claim"], entry["checks"]
        levels = [k["level"] for k in checks if k["ok"] is False]
        mark = "bad" if "bad" in levels else "warn" if "warn" in levels else "part"
        reasons = [k["note"] for k in checks if k["ok"] is False and k["note"]] + entry["reasons"]
        agree = [r.get("agree") for r in entry["rows"]]
        if mark == "part":
            if any(a == "unresolved" or a == "low" for a in agree):
                reasons.append("미해결 근거")
            elif any(a == "judged" for a in agree):
                reasons.append("모델이 판정한 근거")
            else:
                reasons.append(DET_ONLY)
        passed = [k["title"] for k in checks if k["ok"] is True]
        if entry["fixed"]:
            patches.append((c.span, c.text, c.text.replace(f"[{entry['fixed'][0][0]}]", f"[{entry['fixed'][0][1]}]", 1)))
        elif entry["added"]:
            patches.append((c.span, c.text, c.text + f" [{entry['added']}]"))
        result.append({"idx": c.idx, "text": c.text, "cites": [list(k) for k in c.cites], "mark": mark, "folded": mark == "bad",
                       "reasons": reasons, "checks": checks, "passed": passed, "fixed_cites": entry["fixed"],
                       "added_cite": entry["added"], "judge": None,
                       "agree": next((a for a in agree if a in ("low", "unresolved")), None)})
    text = answer_text or ""
    for (a, b), old, new in sorted(patches, reverse=True):
        if text[a:b] == old:
            text = text[:a] + new + text[b:]
    verdict = {"claims": result, "additions": additions, "text": text, "mode": "det", "models": [], "invalid_findings": []}
    return _finish(verdict)


def _label(verdict: dict, kinds: int) -> str:
    c, mode = verdict["counts"], verdict.get("mode", "det")
    parts = []
    if c["bad"]:
        parts.append(f"근거와 다른 문장 {c['bad']}")
    if c["warn"]:
        parts.append(f"일부 미확인 {c['warn']}")
    total = sum(c.values())
    if c["ok"] and c["ok"] == total:
        parts.append(f"기계 검사 {kinds}종 통과")
    elif c["part"]:
        words = {x for cl in verdict["claims"] if cl["mark"] == "part" for x in cl["reasons"]
                 if x in (DET_ONLY, "같은 모델이 검사", "미해결 근거", "모델이 판정한 근거")}
        parts.append(" · ".join(sorted(words)) if words else DET_ONLY)
    elif not parts:
        parts.append(DET_ONLY)
    if mode == "same" and "같은 모델이 검사" not in " ".join(parts):
        parts.append("같은 모델이 검사")
    return " · ".join(parts + [NO_HUMAN])


# --- merge: what a model judged ---------------------------------------------------------------------

def _valid(j: dict) -> bool:
    if j.get("valid") is not None:
        return bool(j["valid"])
    return bool(j.get("text")) and quoted(j.get("quote") or "", j["text"])


def merge(verdict: dict, judgements: dict | None) -> dict:
    """§3.4: the sentence marks after J1 and J2. A deterministic ✘ stays. A judgement counts only with
    a valid deciding quote; with none (or `mode` off) every sentence stays at most ✔(일부)."""
    import copy

    v = copy.deepcopy(verdict)
    state = (judgements or {}).get("state") or {}
    mode = state.get("mode", "off") if judgements else "off"
    v["mode"], v["models"] = mode, list(state.get("models") or [])
    if mode == "off" or not judgements:
        v["mode"] = "det" if not judgements else "off"
        return _finish(v)
    j1 = {int(k): list(x) for k, x in (judgements.get("j1") or {}).items()}
    j2_all = list(judgements.get("j2") or [])
    j2: dict[int, list] = {}
    for f in j2_all:
        if f.get("idx") is None or not _valid(f):
            v["invalid_findings"].append({k: f.get(k) for k in ("model", "idx", "kind", "quote", "note")})
        else:
            j2.setdefault(int(f["idx"]), []).append(f)
    for c in v["claims"]:
        i = c["idx"]
        mine, finds = j1.get(i, []), j2.get(i, [])
        c["judge"] = {"j1": [{"model": j.get("model"), "verdict": j.get("verdict"), "quote": j.get("quote"),
                              "valid": _valid(j)} for j in mine],
                      "j2": [{"model": f.get("model"), "kind": f.get("kind"), "quote": f.get("quote"), "note": f.get("note")} for f in finds]}
        if c["mark"] == "bad":
            continue
        eff = []
        for j in mine:
            ok = _valid(j)
            verdict_ = j.get("verdict")
            if verdict_ == "S":
                eff.append("S" if ok else "void")
            elif verdict_ == "N":
                eff.append("N" if ok else "void")
            else:
                eff.append("U" if verdict_ == "U" else "void")
        wrong = [f for f in finds if f.get("kind") == "wrong"]
        other = [f for f in finds if f.get("kind") != "wrong"]
        n_models = len({j.get("model") for j in mine})
        reasons = [r for r in c["reasons"] if r not in (DET_ONLY, "같은 모델이 검사")]
        flagged = "N" in eff or bool(wrong)
        if flagged:
            if len(eff) > 1 and eff[1] == "S":
                c["mark"] = "warn"
                reasons.append("판정 모델끼리 갈림")
            else:
                said = next((j for j, e in zip(mine, eff) if e == "N"), None)
                c["mark"], c["folded"] = "bad", True
                note = (wrong[0].get("note") or wrong[0].get("quote")) if wrong else (said.get("quote") if said else "")
                reasons.append("근거와 맞지 않음: " + (note or "")[:80])
        elif other:
            c["mark"] = "warn"
            reasons.append(("근거에 없는 가정: " if other[0].get("kind") == "assumption" else "빠진 조건: ")
                           + (other[0].get("note") or other[0].get("quote") or "")[:80])
        elif not eff:
            c["mark"] = "warn" if c["mark"] == "warn" else "part"
            reasons.append(DET_ONLY)
        elif "U" in eff or "void" in eff or ("S" not in eff):
            c["mark"] = "warn"
            reasons.append("판정 무효" if "void" in eff else "이 글로는 알 수 없음")
        elif len(eff) > 1 and eff[1] != "S":
            c["mark"] = "warn"
            reasons.append("판정 모델끼리 갈림")
        elif c["mark"] == "warn":
            pass
        elif c.get("agree") in ("low", "unresolved"):
            c["mark"] = "part"
            reasons.append("미해결 근거")
        elif mode == "same":
            c["mark"] = "part"
            reasons.append("같은 모델이 검사")
        else:
            c["mark"] = "ok"
            reasons = [r for r in reasons if not r.startswith("결정적")]
            c["passed"] = c["passed"] + [f"판정: 모델 {mine[0].get('model')}", "반박 없음"] + \
                ([f"판정: 모델 {mine[1].get('model')}"] if n_models > 1 and len(mine) > 1 else [])
        c["reasons"] = reasons
    return _finish(v)


def _finish(v: dict) -> dict:
    """`passed` of a claim now holds the judge names too; the label counts them."""
    counts = {"ok": 0, "part": 0, "warn": 0, "bad": 0}
    for c in v["claims"]:
        counts[c["mark"]] += 1
    v["counts"] = counts
    sets = [set(c["passed"]) for c in v["claims"] if c["mark"] == "ok"]
    common = set.intersection(*sets) if sets else set()
    v["passed"] = sorted(common)
    v["label"] = _label(v, len(common)) if sets else _label(v, 0)
    return v


# --- T3: planted errors ------------------------------------------------------------------------------

def _hexdigit(raw: str, rng: random.Random) -> str:
    body = raw[2:] if raw.lower().startswith("0x") else raw[:-1]
    suffix = "" if raw.lower().startswith("0x") else raw[-1]
    prefix = raw[:2] if raw.lower().startswith("0x") else ""
    at = len(body) - 1 - rng.randrange(min(2, len(body)))
    digit = int(body[at], 16)
    new = "0123456789ABCDEF"[(digit + 1 + rng.randrange(3)) % 16]
    if body[at].islower():
        new = new.lower()
    return prefix + body[:at] + new + body[at + 1:] + suffix


def mutate(claim, con, seed: int) -> list[Planted]:
    """The planted errors of one right sentence: a hex digit, a bit ±1, a subject, a dropped condition,
    a quote the text never had, a level raised. Only the kinds that apply."""
    c = claim if isinstance(claim, Claim) else None
    text = claim.text if c else (claim["text"] if isinstance(claim, dict) else str(claim))
    rng = random.Random(f"{seed}:{text}")
    fs = (c.facts if c else None) or facts(text)
    out: list[Planted] = []
    hexes = [f for f in fs if f.kind in ("addr", "value") and re.search(r"0x|h$", f.raw, re.I) and f.kind == "addr"]
    if hexes:
        f = hexes[0]
        new = _hexdigit(f.raw, rng)
        if new != f.raw:
            out.append(Planted("hex", text[:f.span[0]] + new + text[f.span[1]:], text, "C2"))
    bit = next((f for f in fs if f.kind == "bits"), None)
    if bit:
        hi, lo = bit.value
        bump = hi + 1 + rng.randrange(2)
        shown = f"[{bump}:{lo}]" if hi != lo and bit.raw.startswith("[") else f"[{bump}]" if bit.raw.startswith("[") else f"bit {bump}"
        out.append(Planted("bit", text[:bit.span[0]] + shown + text[bit.span[1]:], text, "C3"))
    names = [f for f in fs if f.kind == "name"]
    if names:
        pool = [n for n in known_names(con, None) if n.upper() not in {x.value for x in names} and "_" in n]
        pool = [n for n in pool if _defs(con, None, n)] or pool
        if pool:
            other = sorted(pool)[rng.randrange(len(pool))]
            f = names[0]
            out.append(Planted("subject", text[:f.span[0]] + other + text[f.span[1]:], text, "C3"))
    for pattern in COND_TRIM:
        m = pattern.search(text)
        if m and len(text) - (m.end() - m.start()) > 12:
            dropped = (text[:m.start()] + text[m.end():]).strip()
            fieldname = next((f.value for f in fs if f.kind == "name" and _defs(con, None, f.value)), None)
            if dropped and fieldname and WRITE_VERB.search(dropped):
                out.append(Planted("cond", re.sub(r"\s{2,}", " ", dropped), text, "C8"))
                break
    out.append(Planted("quote", text.rstrip() + ' "The sink shall ignore every write to this field until power cycle"', text, "C4"))
    swaps = [("should", "shall"), ("may", "shall"), ("권장", "필수"), ("할 수 있다", "해야 한다"), ("할 수 있습니다", "해야 합니다")]
    for old, new in swaps:
        m = re.search(r"(?i)\b" + old + r"\b" if old.isascii() else old, text)
        if m:
            out.append(Planted("level", text[:m.start()] + new + text[m.end():], text, "C6"))
            break
    return [p for p in out if p.text != text]


def caught(verdict: dict, planted_text: str | None = None) -> bool:
    """A planted sentence counts as caught when its claim is ⚠/✘ or the checks add a missing precondition."""
    if verdict.get("additions"):
        return True
    return any(c["mark"] in ("warn", "bad") for c in verdict["claims"])


# --- the hook ---------------------------------------------------------------------------------------

def hook(project, hub, ask, answer) -> dict:
    """Answer hook: {"trust": Verdict} for an answer that stands on spec text; {} for any other.
    A failing check never takes the answer away: the verdict then says `결정적 검사만`."""
    from . import cite

    evidence = [dict(i) for i in (getattr(answer, "evidence", None) or []) if isinstance(i, dict)]
    frame = getattr(answer, "frame", None)
    if not (any(e.get("spec") for e in evidence) or frame):
        return {}
    try:
        items = cite.bind(project, answer)
        con = duckdb.connect(str(project.warehouse), read_only=True)
        try:
            scope = sorted({(i["source"], i["path"]) for i in items if i.get("source") and i.get("path")}) or None
            return {"trust": verify(con, getattr(answer, "text", "") or "", items, frame, scope)}
        finally:
            con.close()
    except Exception as error:  # the answer stays
        return {"trust": {"claims": [], "additions": [], "text": getattr(answer, "text", "") or "", "mode": "off", "models": [],
                          "counts": {"ok": 0, "part": 0, "warn": 0, "bad": 0}, "passed": [], "invalid_findings": [],
                          "label": f"{DET_ONLY} · {NO_HUMAN}", "error": str(error)[:200]}}
