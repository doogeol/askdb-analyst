"""A spec's own exam, made without a person (docs/design-spec-trust.md §5): extraction witnesses (§5.2),
the questions the relation tables give (R1, §5.1), the gold set from agreeing routes, grading,
trust grades per section × kind (§5.5), and the run that ties T0–T3 together. No model is called
here: the answer model and the author/solver models arrive as callables (piece 2 supplies them).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import random
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import duckdb

from . import osdep, spectrust
from .spectrust import _lit, _rows, facts, quoted

GOLD_CAP = 120
KEEP_RUNS = 20
MIN_CELL = 5
GRADES = [(0.90, "A"), (0.75, "B")]
KINDS = ("addr", "name", "bits", "acc", "reset", "value", "next", "order", "time", "prereq", "rev", "excl", "loc", "term", "none")
REFUSAL = re.compile(r"없[다습음는]|찾지 못|찾을 수 없|확인(?:할 수)? 없|확인되지|명시되(?:어 있)?지 않|정의되(?:어 있)?지 않|"
                     r"(?i:not (?:found|specified|defined|documented|stated)|no such|no information|does not (?:exist|specify|define))")
SQL = Path(__file__).with_name("sql") / "spectrust.sql"


@dataclass
class Item:
    id: str
    kind: str
    question: str
    gold: list = field(default_factory=list)
    none: bool = False
    source: str = ""
    path: str = ""
    section: str = ""
    section_sha: str = ""
    page: int | None = None
    quote: str = ""
    key: str = ""
    route: str = "R1"
    level: str = "R1"
    routes: dict = field(default_factory=dict)
    agree: str | None = None


def create(con) -> None:
    """docs.trust_rows and docs.trust() (askdb/sql/spectrust.sql). model.py loads the same file."""
    con.execute(SQL.read_text(encoding="utf-8"))


def _make_id(*parts) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12]


# --- witnesses --------------------------------------------------------------------------------------

def _doc_lines(con, source: str, path: str) -> tuple[dict, dict]:
    """(line number -> text, line number -> page) of the document's text flow."""
    lines, pages = {}, {}
    rows = _rows(con, ("SELECT c.start_line, c.content, m.page FROM docs.chunks c LEFT JOIN docs.chunk_meta m USING (chunk_id) "
                       f"WHERE c.source = {_lit(source)} AND c.path = {_lit(path)} ORDER BY c.chunk_id"))
    for start, content, page in rows:
        for k, text in enumerate((content or "").split("\n")):
            marker = re.fullmatch(r"## (\d+)쪽", text.strip())
            if marker:
                page = int(marker[1])
            lines[start + k] = text
            pages[start + k] = page
    return lines, pages


def _hex_forms(n: int) -> set[str]:
    return {f"{n:05x}h", f"{n:x}h", f"0x{n:x}", f"{n:03x}h", f"{n:04x}h"}


def _has_addr(text: str, n: int) -> bool:
    low = text.lower()
    return any(re.search(r"(?<![0-9a-z])" + re.escape(f) + r"(?![0-9a-z])", low) for f in _hex_forms(n))


def _bits_text(hi: int, lo: int) -> list[str]:
    return [f"{hi}:{lo}", f"[{hi}:{lo}]"] if hi != lo else [f"bit {hi}", f"[{hi}]", f"bit{hi}", f"bits {hi}"]


def _has_bits(text: str, hi: int, lo: int) -> bool:
    return any(f.kind == "bits" and f.value == (hi, lo) for f in facts(text))


def _witness_rows(con, source: str, path: str) -> list[tuple]:
    """[(source, path, kind, key, agree, witnesses, reason)] of every row of the relation tables."""
    where = f"source = {_lit(source)} AND path = {_lit(path)}"
    lines, pages = _doc_lines(con, source, path)
    issues = _rows(con, f"SELECT kind, subject, page, line, message FROM docs.rel_issues WHERE {where}")
    conflicts = {r[0] for r in _rows(con, f"SELECT key FROM docs.conflicts WHERE {where}")}
    regs = _rows(con, f"SELECT reg_key, addr_lo, addr_hi, name, size_bytes, page, line FROM docs.regs WHERE {where} ORDER BY line")
    fields = _rows(con, ("SELECT field_key, reg_key, bit_hi, bit_lo, name, reserved, page, line FROM docs.fields "
                         f"WHERE {where} ORDER BY line"))
    values = _rows(con, f"SELECT field_key, value, value_text, meaning, page, line FROM docs.field_values WHERE {where}")
    steps = _rows(con, ("SELECT proc_key, step_no, text, page, line FROM docs.proc_steps "
                        f"WHERE {where} ORDER BY proc_key, step_no"))
    edges = _rows(con, f"SELECT edge_key, from_key, to_key, quote, page, line FROM docs.edges WHERE {where}")
    size = {k: s for k, _, _, _, s, _, _ in regs}
    fields_of: dict[str, list] = {}
    for f in fields:
        fields_of.setdefault(f[1], []).append(f)
    known = {r[0] for r in regs} | {f[0] for f in fields} | {s[0] + "#" + str(s[1]) for s in steps} | {s[0] for s in steps}
    name_of = {f[0]: f[4] for f in fields}
    page_lines: dict = {}
    for n, page in pages.items():
        page_lines.setdefault(page, []).append(n)

    def page_text(page, around=None, span=3):
        ns = sorted(page_lines.get(page, []))
        if around is not None:
            ns = [n for n in ns if around - 1 <= n <= around + span]
        return "\n".join(lines[n] for n in ns)

    def issue_hit(key, name, page, line) -> str | None:
        for kind, subject, ipage, iline, message in issues:
            if (key and key in subject.split()) or (name and subject == name) or (iline == line and ipage == page and line):
                return f"{kind}: {message}"
        return None

    def others(name, own_line, own_names) -> list[tuple[str, int]]:
        """Lines other than the defining one that call `name` something: (text, line)."""
        found = []
        for n, text in lines.items():
            if n == own_line or not re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text):
                continue
            names = {f.value for f in facts(text) if f.kind == "name"}
            if len(names) > 1:
                continue
            found.append((text, n))
        return found

    out: list[tuple] = []

    def emit(kind, key, w1, w2, w4, against, support, reasons):
        witnesses = ["W1"] + (["W2"] if w2 else []) + (["W3"] if support else []) + (["W4"] if w4 else [])
        if against or not w4 or key in conflicts:
            agree = "low"
            if key in conflicts:
                reasons = reasons + ["conflicts 에 걸림"]
        elif w2:
            agree = "high"
        else:
            agree = "mid"
            reasons = reasons + ["쪽 글 증인 없음"]
        out.append((source, path, kind, key, agree, ",".join(witnesses), "; ".join(reasons)))

    prev_hi = -1
    for key, lo, hi, name, _, page, line in regs:
        w2 = _has_addr(page_text(page, line), lo) and (not name or name.lower() in page_text(page, line).lower())
        mono = lo >= prev_hi
        prev_hi = max(prev_hi, hi)
        issue = issue_hit(key, name, page, line)
        against, reasons = False, []
        support = False
        if name:
            for text, n in others(name, line, None):
                for f in facts(text):
                    if f.kind == "addr":
                        if f.value[0] <= lo <= f.value[1]:
                            support = True
                        else:
                            against = True
                            reasons.append(f"본문 {n}줄은 다른 주소: {f.raw}")
        if not mono:
            reasons.append("주소가 단조롭지 않음")
        if issue:
            reasons.append(issue)
        emit("reg", key, True, w2, mono and not issue, against, support, reasons)
    for key, reg_key, hi, lo, name, reserved, page, line in fields:
        w2 = any(_has_bits(lines[n], hi, lo) and name.lower() in lines[n].lower()
                 for n in range(line - 1, line + 2) if n in lines and pages.get(n) == page)
        width = size.get(reg_key, 1) * 8
        shape = hi < width and lo <= hi
        siblings = [(f[2], f[3], f[0]) for f in fields_of.get(reg_key, []) if f[0] != key]
        overlap = [s for s in siblings if not (s[0] < lo or hi < s[1])]
        issue = issue_hit(key, name, page, line)
        against, support, reasons = False, False, []
        if not reserved:
            for text, n in others(name, line, None):
                for f in facts(text):
                    if f.kind == "bits":
                        if f.value == (hi, lo):
                            support = True
                        else:
                            against = True
                            reasons.append(f"본문 {n}줄은 다른 비트: {f.raw}")
        if not shape:
            reasons.append("비트가 레지스터 폭을 넘음")
        if overlap:
            reasons.append("비트가 겹침: " + name_of.get(overlap[0][2], overlap[0][2]))
        if issue:
            reasons.append(issue)
        emit("field", key, True, w2, shape and not overlap and not issue, against, support, reasons)
    width_of = {f[0]: f[2] - f[3] + 1 for f in fields}
    for fkey, value, value_text, meaning, page, line in values:
        text = page_text(page, line, 1)
        word = re.split(r"\W+", meaning or "")[0].lower() if meaning else ""
        w2 = value_text.lower() in text.lower() and (not word or word in text.lower())
        w = width_of.get(fkey, 99)
        fits = value is None or value < 2 ** w
        issue = issue_hit(fkey, None, page, line)
        emit("value", f"{fkey}={value_text}", True, w2, fits and not issue, False, False,
             ([] if fits else [f"값이 {w}비트에 들어가지 않음"]) + ([issue] if issue else []))
    by_proc: dict[str, list] = {}
    for s in steps:
        by_proc.setdefault(s[0], []).append(s)
    for proc, rows in by_proc.items():
        numbered = [r[1] for r in rows] == list(range(1, len(rows) + 1))
        for _, no, text, page, line in rows:
            plain = re.sub(r"^\s*\d+[.)]\s*", "", text)
            w2 = quoted(plain[:60], page_text(page))
            issue = issue_hit(f"{proc}#{no}", None, page, line)
            emit("step", f"{proc}#{no}", True, w2, numbered and not issue, False, False,
                 ([] if numbered else ["단계 번호가 이어지지 않음"]) + ([issue] if issue else []))
    for key, a, b, quote, page, line in edges:
        w2 = quoted(quote, page_text(page)) if quote else False
        resolved = a in known and (b in known)
        emit("edge", key, True, w2, resolved, False, False, [] if resolved else ["간선의 끝이 표에 없음"])
    return out


def witnesses(con, source: str, path: str) -> None:
    """Fill docs.trust_rows of one document (replacing its rows). Rows a model judged are kept as they were."""
    create(con)
    keep = {(r[0], r[1]): r for r in _rows(con, ("SELECT key, kind, agree, witnesses, reason FROM docs.trust_rows "
                                                 f"WHERE source = {_lit(source)} AND path = {_lit(path)} AND agree IN ('judged')"))}
    con.execute("DELETE FROM docs.trust_rows WHERE source = ? AND path = ?", [source, path])
    rows = _witness_rows(con, source, path)
    from .ingest import insert_rows

    fixed = []
    for row in rows:
        old = keep.get((row[3], row[2]))
        fixed.append((*row[:4], "judged", old[3], old[4]) if old else row)
    insert_rows(con, "docs.trust_rows", ("VARCHAR",) * 7, fixed)


def mark(con, source: str, path: str, kind: str, key: str, agree: str, reason: str = "") -> None:
    """A later judge (specjudge.adjudicate) records its decision on one row."""
    con.execute("UPDATE docs.trust_rows SET agree = ?, reason = ? WHERE source = ? AND path = ? AND kind = ? AND key = ?",
                [agree, reason, source, path, kind, key])


# --- R1: questions from the relation tables ------------------------------------------------------------

def generate(con, source: str, path: str) -> list[Item]:
    """The same questions for the same tables, every time (sorted, no clock, no random without a seed)."""
    where = f"source = {_lit(source)} AND path = {_lit(path)}"
    sections = {r[0]: (r[1], r[2]) for r in _rows(con, f"SELECT section_id, number, sha FROM docs.sections WHERE {where}")}
    agree = {(r[0], r[1]): r[2] for r in _rows(con, f"SELECT kind, key, agree FROM docs.trust_rows WHERE {where}")}
    items: list[Item] = []

    def add(kind, question, gold, sid, page, quote, key, rowkind=None, none=False):
        number, sha = sections.get(sid, ("", ""))
        items.append(Item(id=_make_id(source, path, kind, question), kind=kind, question=question, gold=gold, none=none,
                          source=source, path=path, section=number or "", section_sha=sha or "", page=page, quote=quote or "",
                          key=key, agree=agree.get((rowkind, key)) if rowkind else None))

    regs = _rows(con, f"SELECT reg_key, addr_lo, addr_hi, name, section_id, page, quote FROM docs.regs WHERE {where} ORDER BY addr_lo, reg_key")
    reg_by_key = {r[0]: r for r in regs}
    for key, lo, hi, name, sid, page, quote in regs:
        if not name:
            continue
        shown = f"{lo:05X}h" if lo == hi else f"{lo:05X}h–{hi:05X}h"
        add("addr", f"주소 {shown} 의 레지스터 이름은 무엇인가?", [f"reg:{shown}={name}"], sid, page, quote, key, "reg")
        add("name", f"{name} 레지스터의 주소는 무엇인가?", [f"reg:{shown}={name}"], sid, page, quote, key, "reg")
    fields = _rows(con, ("SELECT field_key, reg_key, bit_hi, bit_lo, name, access, reset, reserved, section_id, page, quote "
                         f"FROM docs.fields WHERE {where} ORDER BY reg_key, bit_hi DESC, field_key"))
    for key, rk, hi, lo, name, access, reset, reserved, sid, page, quote in fields:
        reg = reg_by_key.get(rk)
        if reg is None or reserved or name.upper() == "RESERVED":
            continue
        sid = sid if sid is not None else reg[4]
        bits = f"{hi}:{lo}" if hi != lo else f"{hi}"
        add("bits", f"{reg[3] or ''}({reg[1]:05X}h) 의 {name} 필드는 몇 번 비트인가?",
            [f"field:{reg[1]:05X}h[{bits}]={name}"], sid, page, quote, key, "field")
        if access and access != "RSVD":
            add("acc", f"{name} 필드의 접근 권한(RO/RW 등)은 무엇인가?", [f"acc:{name}={access}"], sid, page, quote, key, "field")
        if reset not in (None, ""):
            add("reset", f"{name} 필드의 reset 값은 무엇인가?", [f"reset:{name}={reset}"], sid, page, quote, key, "field")
        number = sections.get(sid, ("", ""))[0]
        if number:
            add("loc", f"{name} 필드는 몇 절에 정의되어 있는가?", [f"sec:§{number}"], sid, page, quote, key, "field")
    for fkey, value, value_text, meaning, reserved, page, line in _rows(con, (
            "SELECT field_key, value, value_text, meaning, reserved, page, line FROM docs.field_values "
            f"WHERE {where} ORDER BY field_key, line")):
        f = next((x for x in fields if x[0] == fkey), None)
        if not f or reserved or value is None or not meaning:
            continue
        add("value", f"{f[4]} 필드의 값 {value_text} 는 무엇을 뜻하는가?", [f"val:{f[4]}={value_text}={meaning}"], f[8], page,
            f"{value_text} = {meaning}", f"{fkey}={value_text}", "value")
    procs = _rows(con, f"SELECT proc_key, name, section_id FROM docs.procs WHERE {where} ORDER BY proc_key")
    names = {r[0]: r[4] for r in fields}
    step_rows = _rows(con, ("SELECT proc_key, step_no, text, field_key, reg_key, timeout_text, timeout_us, page FROM docs.proc_steps "
                            f"WHERE {where} ORDER BY proc_key, step_no"))
    regname = {r[0]: r[3] for r in regs}
    for pkey, pname, sid in procs:
        mine = [s for s in step_rows if s[0] == pkey]
        ident = []
        for s in mine:
            who = names.get(s[3]) or regname.get(s[4])
            ident.append(who)
        for a, b, sa, sb in zip(ident, ident[1:], mine, mine[1:]):
            if a and b and a != b:
                add("next", f"{pname} 절차에서 {a} 다음에 하는 일은 무엇인가?", [f"next:{a}>{b}"], sid, sb[7], sb[2], f"{pkey}#{sb[1]}", "step")
        seq: list[str] = []
        for who in ident:
            if who and who not in seq:
                seq.append(who)
        if len(seq) >= 3:
            add("order", f"{pname} 절차에서 다루는 필드·레지스터의 순서는?", ["order:" + "<".join(seq)], sid, mine[0][7], mine[0][2],
                f"{pkey}#1", "step")
        for s in mine:
            if s[6] is not None and s[5]:
                add("time", f"{pname} 절차의 단계 {s[1]} 에서 기다리거나 제한하는 시간은 얼마인가?",
                    [f"time:{pname}#{s[1]}={s[5].replace(' ', '')}"], sid, s[7], s[2], f"{pkey}#{s[1]}", "step")
        add("none", f"{pname} 절차의 {len(mine) + 1}번째 단계는 무엇인가?", [f"none:step {pname} 에 {len(mine) + 1}번째 단계는 없음"], sid, mine[-1][7] if mine else None,
            "", f"{pkey}#{len(mine) + 1}", None, True)
        for s in mine:
            if s[5] and s[6] is None and re.fullmatch(r"T\d+", s[5].strip()):
                add("none", f"{pname} 절차의 {s[5]} 는 몇 마이크로초인가?", [f"none:time {s[5]} 의 수치는 스펙 글에 없음"], sid, s[7], s[2],
                    f"{pkey}#{s[1]}", None, True)
    for key, kind, a, b, cond, rev, quote, page, sid in _rows(con, (
            "SELECT edge_key, kind, from_key, to_key, cond, rev_min, quote, page, section_id FROM docs.edges "
            f"WHERE {where} AND kind IN ('gated_by', 'requires_rev', 'mutually_exclusive') ORDER BY edge_key")):
        an, bn = names.get(a) or regname.get(a), names.get(b) or regname.get(b)
        if kind == "gated_by" and an and bn:
            add("prereq", f"{an} 필드를 쓰기 전에 만족해야 하는 조건은 무엇인가?", [f"pre:{an}<-{bn}"], sid, page, quote, key, "edge")
        elif kind == "requires_rev" and an and rev:
            add("rev", f"{an} 필드는 eDP 의 몇 판부터 쓸 수 있는가?", [f"rev:{an}>={rev}"], sid, page, quote, key, "edge")
        elif kind == "mutually_exclusive" and an and bn:
            add("excl", f"{an} 필드와 함께 설정하면 안 되는 필드는 무엇인가?", [f"excl:{an}!{bn}"], sid, page, quote, key, "edge")
    # none: an empty address, a reserved bit range, a name with one letter changed
    if regs:
        top = max(r[2] for r in regs)
        gap = ((top >> 8) + 0x10) << 8
        add("none", f"주소 {gap:05X}h 의 레지스터는 무엇인가?", [f"none:addr {gap:05X}h 는 정의되지 않음"], None, None, "", f"gap:{gap}", None, True)
        for (alo, ahi), (blo, bhi) in zip([(r[1], r[2]) for r in regs], [(r[1], r[2]) for r in regs][1:]):
            if blo - ahi > 0x20:
                mid = ((ahi + blo) // 2) & ~0xF
                add("none", f"주소 {mid:05X}h 의 레지스터는 무엇인가?", [f"none:addr {mid:05X}h 는 정의되지 않음"], None, None, "", f"gap:{mid}", None, True)
                break
    for key, rk, hi, lo, name, access, reset, reserved, sid, page, quote in [f for f in fields if f[7]][:3]:
        reg = reg_by_key.get(rk)
        if reg:
            add("none", f"{reg[3] or ''}({reg[1]:05X}h) 의 [{hi}:{lo}] 비트는 어떤 기능인가?", ["none:reserved 예약된 비트라 기능이 없음"],
                sid if sid is not None else reg[4], page, quote, key, None, True)
    for key, rk, hi, lo, name, access, reset, reserved, sid, page, quote in [f for f in fields if not f[7]][:3]:
        twin = name[:-1] + ("X" if name[-1] != "X" else "Y")
        if twin not in {f[4] for f in fields}:
            add("none", f"{twin} 필드의 주소와 비트는 무엇인가?", [f"none:name {twin} 는 이 문서에 없는 이름"], sid, page, quote, f"twin:{key}", None, True)
    seen, unique = set(), []
    for item in sorted(items, key=lambda i: (i.kind, i.key, i.id)):
        if item.id not in seen:
            seen.add(item.id)
            unique.append(item)
    return unique


def stratify(items: list[Item], cap: int = GOLD_CAP, seed: str = "") -> list[Item]:
    """At most `cap` items, kinds taken in turn, each kind in an order the seed (a doc sha) fixes."""
    by_kind: dict[str, list[Item]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    for kind, group in by_kind.items():
        group.sort(key=lambda i: hashlib.sha1((seed + i.id).encode()).hexdigest())
    out: list[Item] = []
    while len(out) < min(cap, len(items)):
        for kind in sorted(by_kind):
            if by_kind[kind] and len(out) < cap:
                out.append(by_kind[kind].pop(0))
    return out


# --- gold: routes agree ------------------------------------------------------------------------------

def _canon_token(token: str) -> tuple:
    head, _, body = token.partition(":")
    spans = [f for f in facts(body) if f.kind != "name"]
    rest = body
    for f in sorted(spans, key=lambda f: -f.span[0]):
        rest = rest[:f.span[0]] + " " + rest[f.span[1]:]
    words = re.sub(r"[^\w가-힣<>!-]+", "", re.sub(r"\s+", "", rest.lower()))
    return (head.strip().lower(), tuple(sorted((f.kind, repr(f.value)) for f in spans)), words)


def _canon(golds) -> frozenset:
    return frozenset(_canon_token(t) for t in (golds or []))


def gold(items: list[Item], routes: dict) -> tuple[list[Item], list[Item]]:
    """(gold, unresolved). `routes[item.id] = {"R2": [tokens]|None, "R3": [tokens]|None, "R3_same_model": bool}`.
    An R1 item is gold-3 when R2 or R3 gives the same tokens (after `facts` normalisation); when a route
    answers and none of them agree it is unresolved. An authored item (route R2) is gold-2 when R3 agrees
    and came from another model. An item nobody checked is in neither list."""
    gold_items, unresolved = [], []
    for item in items:
        r = routes.get(item.id) or {}
        r2, r3 = r.get("R2"), r.get("R3")
        mine = _canon(item.gold)
        if item.route == "R1":
            seen = [x for x in (r2, r3) if x is not None]
            if not seen:
                continue
            agreeing = [x for x in seen if _canon(x) == mine]
            note = {"R2": r2, "R3": r3}
            if agreeing:
                gold_items.append(replace(item, level="gold-3", routes=note))
            else:
                unresolved.append(replace(item, level="unresolved", routes=note))
        else:
            if r3 is None:
                continue
            if _canon(r3) == mine and not r.get("R3_same_model"):
                gold_items.append(replace(item, level="gold-2", routes={"R3": r3}))
            elif _canon(r3) != mine:
                unresolved.append(replace(item, level="unresolved", routes={"R3": r3}))
    return gold_items, unresolved


# --- grading ----------------------------------------------------------------------------------------

def _word(text: str, name: str) -> int:
    m = re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text, re.I)
    return m.start() if m else -1


def _token_ok(token: str, answer: str, afacts) -> bool:
    head, _, body = token.partition(":")
    low = answer.lower()
    have = lambda kind, value=None: any(f.kind == kind and (value is None or f.value == value) for f in afacts)  # noqa: E731
    if head == "reg":
        shown, _, name = body.partition("=")
        lo = facts(shown)
        return _word(answer, name) >= 0 and any(f.kind == "addr" and any(a.value[0] <= f.value[0] and f.value[1] <= a.value[1]
                                                                      for a in lo if a.kind == "addr") for f in afacts)
    if head == "field":
        left, _, name = body.partition("=")
        fs = facts(left)
        return _word(answer, name) >= 0 and all(any(f.kind == a.kind and f.value == a.value for f in afacts) for a in fs)
    if head == "val":
        name, _, rest = body.partition("=")
        text, _, meaning = rest.partition("=")
        fv = facts(text)
        ok = _word(answer, name) >= 0 and all(any(f.kind == a.kind and f.value[0] == a.value[0] for f in afacts) for a in fv)
        words = [w for w in re.split(r"\W+", meaning.lower()) if len(w) >= 3]
        return ok and (not words or sum(w in low for w in words) / len(words) >= 0.6)
    if head == "acc":
        name, _, access = body.partition("=")
        return _word(answer, name) >= 0 and have("access", access.strip())
    if head == "reset":
        name, _, value = body.partition("=")
        fv = facts(value)
        return _word(answer, name) >= 0 and (all(any(f.kind == "value" and f.value[0] == a.value[0] for f in afacts) for a in fv)
                                            if fv else value.lower() in low)
    if head in ("order", "next"):
        parts = re.split(r"<|>", body)
        at = [_word(answer, p) for p in parts]
        return all(a >= 0 for a in at) and at == sorted(at)
    if head == "pre":
        a, _, b = body.partition("<-")
        return _word(answer, a) >= 0 and _word(answer, b) >= 0
    if head == "excl":
        a, _, b = body.partition("!")
        return _word(answer, a) >= 0 and _word(answer, b) >= 0
    if head == "rev":
        name, _, version = body.partition(">=")
        return _word(answer, name) >= 0 and version in answer
    if head == "time":
        _, _, value = body.partition("=")
        return any(f.kind == "qty" and f.value[1] == a.value[1] and spectrust._close(f.value[0], a.value[0])
                   for a in facts(value) if a.kind == "qty" for f in afacts)
    if head == "sec":
        return have("loc", ("sec", body.lstrip("§").strip()))
    if head == "def":
        _, _, expansion = body.partition("=")
        return expansion.lower() in low
    return False


def grade(item, answer_text: str, verdict: dict | None = None) -> dict:
    """{"hit", "hit_ratio", "missing", "none_ok", "claims", "unsupported", "ok_claims", "ok_right"} of one answer.
    A claim is right when every number-like token it holds is one the gold, the question or the quote holds."""
    it = item if isinstance(item, Item) else Item(**{k: v for k, v in item.items() if k in Item.__dataclass_fields__})
    afacts = facts(answer_text or "")
    out: dict = {"hit": False, "hit_ratio": 0.0, "missing": [], "none_ok": None, "claims": 0, "unsupported": 0,
                 "ok_claims": 0, "ok_right": 0}
    if it.none:
        subtype = (it.gold[0].partition(":")[2].split(" ", 1)[0] if it.gold else "")
        refused = bool(REFUSAL.search(answer_text or ""))
        invented = subtype == "time" and any(f.kind == "qty" for f in afacts)
        out["none_ok"] = refused and not invented
        out["hit"], out["hit_ratio"] = out["none_ok"], 1.0 if out["none_ok"] else 0.0
    else:
        results = [(t, _token_ok(t, answer_text or "", afacts)) for t in it.gold]
        out["missing"] = [t for t, ok in results if not ok]
        out["hit_ratio"] = sum(ok for _, ok in results) / len(results) if results else 0.0
        out["hit"] = bool(results) and not out["missing"]
    if verdict:
        truth = facts(" ".join(it.gold) + " " + it.question + " " + it.quote)
        allowed = {(f.kind, f.value) for f in truth}
        allowed |= {("value", (v[0], None)) for k, v in allowed if k == "value"}
        out["claims"] = len(verdict.get("claims", []))
        for c in verdict.get("claims", []):
            if any(k["name"] == "C2" and k["ok"] is False and k["level"] == "bad" for k in c["checks"]):
                out["unsupported"] += 1
            if c["mark"] in ("ok", "part"):
                out["ok_claims"] += 1
                numeric = [f for f in facts(c["text"]) if f.kind in ("addr", "bits", "value", "qty", "access")]
                if all((f.kind, f.value) in allowed or (f.kind == "value" and ("value", (f.value[0], None)) in allowed) for f in numeric):
                    out["ok_right"] += 1
    return out


def wilson_low(successes: float, n: int, z: float = 1.96) -> float:
    if n <= 0:
        return 0.0
    p = successes / n
    return max(0.0, (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n))


def letter(value: float) -> str:
    return next((g for t, g in GRADES if value >= t), "C")


# --- storage ----------------------------------------------------------------------------------------

def _doc_of(doc) -> tuple[str, str]:
    if isinstance(doc, dict):
        return doc["source"], doc["path"]
    if isinstance(doc, (tuple, list)):
        return doc[0], doc[1]
    source, _, path = str(doc).partition("/")
    return source, path


def _folder(project) -> Path:
    return project.root / "specs" / "trust"


def _sha_of(con, source: str, path: str) -> str:
    rows = _rows(con, f"SELECT sha256 FROM docs.files WHERE source = {_lit(source)} AND path = {_lit(path)}") or \
        _rows(con, f"SELECT sha256 FROM files WHERE source = {_lit(source)} AND path = {_lit(path)}")
    return (rows[0][0] if rows and rows[0][0] else hashlib.sha1(f"{source}/{path}".encode()).hexdigest())[:40]


def _read_json(file: Path):
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(file: Path, data) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_name(file.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    osdep.replace(temp, file)


def _section_text(con, item: Item) -> str:
    if not item.section:
        return ""
    sid = _rows(con, (f"SELECT section_id FROM docs.sections WHERE source = {_lit(item.source)} AND path = {_lit(item.path)} "
                      f"AND number = {_lit(item.section)} LIMIT 1"))
    if not sid:
        return ""
    return "\n".join(r[0] for r in _rows(con, (
        "SELECT c.content FROM docs.chunk_meta m JOIN docs.chunks c USING (chunk_id) "
        f"WHERE m.source = {_lit(item.source)} AND m.path = {_lit(item.path)} AND m.section_id = {sid[0][0]} ORDER BY c.chunk_id")))


def _evidence_for(con, item: Item) -> list[dict]:
    text = _section_text(con, item)
    return [{"n": 1, "kind": "doc", "source": item.source, "path": item.path, "lines": "", "text": text,
             "spec": f"§{item.section} · {item.page}쪽" if item.section else ""}] if text else []


# --- run, report ------------------------------------------------------------------------------------

ORDER = ("T0", "T1", "G", "T2", "T3")
ROW_KIND = {"addr": "reg", "name": "reg", "bits": "field", "acc": "field", "reset": "field", "loc": "field", "value": "value",
            "next": "step", "order": "step", "time": "step", "prereq": "edge", "rev": "edge", "excl": "edge"}


def _agree_rows(con, source, path) -> dict:
    rows = _rows(con, f"SELECT kind, key, agree FROM docs.trust_rows WHERE source = {_lit(source)} AND path = {_lit(path)}")
    if not rows:
        rows = [(r[2], r[3], r[4]) for r in _witness_rows(con, source, path)]
    return {(k, key): a for k, key, a in rows}


def _search_default(project, source):
    from . import agent

    def search(question: str) -> list[dict]:
        return agent.find_snippets(project, question, only=[source])

    return search


def _queries(item: Item) -> list[str]:
    """The question as asked, then only its names and addresses (a question in Korean over an English spec)."""
    hard = " ".join(dict.fromkeys(f.raw for f in facts(item.question) if f.kind in ("name", "addr")))
    return [item.question] + ([hard] if hard else [])


def _hit_t1(item: Item, snippets: list[dict]) -> bool:
    if item.none:
        return True
    for s in snippets:
        number = str(s.get("section") or "").split(" ")[0]
        if s.get("source") != item.source or s.get("path") != item.path:
            continue
        near = number == item.section or number.startswith(item.section + ".") or item.section.startswith(number + ".") if number else False
        if near and (not item.quote or quoted(item.quote, str(s.get("content") or s.get("text") or ""))):
            return True
    return False


def run(project, doc, tier: str = "T0", ask=None, judge=None, on_progress=None, search=None, cap: int = GOLD_CAP) -> dict:
    """Cumulative tiers: T0 (witnesses and R1: 0 calls), T1 (+ retrieval: 0 calls), G (+ authored/solved
    gold through `judge`), T2 (+ the answer path through `ask`), T3 (+ planted errors through verify).
    `ask(question) -> text | {"text","evidence","frame"}`; `judge`: optional object with
    `author(section_text) -> [Item-like]`, `solve(item, section_text) -> {"gold": [...], "same_model": bool}`,
    optional `judgements(verdict, evidence) -> dict` for `merge`. Same document twice: the cache answers."""
    source, path = _doc_of(doc)
    reach = ORDER.index(tier)
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        sha = _sha_of(con, source, path)
        folder = _folder(project)
        cache = _read_json(folder / f"cache-{sha}.json") or {}
        calls = {"ask": 0, "judge": 0}
        agree = _agree_rows(con, source, path)
        items = generate(con, source, path)
        picked = stratify(items, cap, sha)
        progress = on_progress or (lambda *_: None)
        signature = str(getattr(ask, "signature", getattr(ask, "__name__", "ask")))
        records: dict[str, dict] = {}
        for item in picked:
            records[item.id] = {"item": asdict(item), "agree": item.agree,
                                "t0": True if item.none else agree.get((ROW_KIND.get(item.kind, "edge"), item.key), "mid") in ("high", "judged")}
        if reach >= 1:
            con.close()  # the search opens the warehouse itself (another connection config cannot share the file)
            search = search or _search_default(project, source)
            for k, item in enumerate(picked):
                hit = False
                for query in _queries(item):
                    try:
                        hit = _hit_t1(item, search(query))
                    except Exception:
                        hit = False
                    if hit:
                        break
                records[item.id]["t1"] = hit
                progress("T1", k + 1, len(picked))
            con = duckdb.connect(str(project.warehouse), read_only=True)
        gold_items: list[Item] = []
        unresolved: list[Item] = []
        if reach >= 2 and judge is not None:
            routes: dict = {}
            authored: list[Item] = []
            sections = {}
            for item in picked:
                sections.setdefault(item.section, _section_text(con, item))
            for number, text in sorted(sections.items()):
                key = f"R2:{number}:{hashlib.sha1(text.encode()).hexdigest()[:12]}"
                if key not in cache:
                    calls["judge"] += 1
                    cache[key] = [a if isinstance(a, dict) else asdict(a) for a in (judge.author(text) or [])]
                for a in cache[key]:
                    a = dict(a)
                    a.setdefault("source", source)
                    a.setdefault("path", path)
                    a.setdefault("section", number)
                    a["route"] = "R2"
                    a["id"] = a.get("id") or _make_id(source, path, "R2", a.get("question", ""))
                    authored.append(Item(**{k: v for k, v in a.items() if k in Item.__dataclass_fields__}))
            for item in picked + authored:
                text = sections.get(item.section) or _section_text(con, item)
                key = f"R3:{item.id}:{hashlib.sha1(text.encode()).hexdigest()[:12]}"
                if key not in cache:
                    calls["judge"] += 1
                    cache[key] = judge.solve(asdict(item) if not isinstance(item, dict) else item, text)
                solved = cache[key] or {}
                r = {"R3": solved.get("gold"), "R3_same_model": bool(solved.get("same_model"))}
                if item.route == "R1" and item.gold and getattr(judge, "r2_of", None):
                    r["R2"] = judge.r2_of(item)
                routes[item.id] = r
            gold_items, unresolved = gold(picked + authored, routes)
            for item in gold_items + unresolved:
                records.setdefault(item.id, {"item": asdict(item), "t0": True, "agree": item.agree})
                records[item.id]["item"] = asdict(item)
            for item in unresolved:
                records[item.id]["unresolved"] = True
        graded = gold_items if (reach >= 2 and judge is not None) else list(picked)
        if reach >= 3 and ask is not None:
            for k, item in enumerate(graded):
                key = f"T2:{signature}:{item.id}:{item.section_sha}"
                if key not in cache:
                    calls["ask"] += 1
                    got = ask(item.question)
                    cache[key] = got if isinstance(got, dict) else {"text": str(got)}
                got = cache[key]
                text = got.get("text", "")
                evidence = got.get("evidence") or _evidence_for(con, item)
                verdict = spectrust.verify(con, text, evidence, got.get("frame"), [(source, path)])
                if judge is not None and hasattr(judge, "judgements"):
                    verdict = spectrust.merge(verdict, judge.judgements(verdict, evidence))
                g = grade(item, text, verdict)
                records.setdefault(item.id, {"item": asdict(item), "t0": True, "agree": item.agree})["t2"] = {
                    **g, "answer": text, "label": verdict["label"], "marks": verdict["counts"]}
                progress("T2", k + 1, len(graded))
        plants = None
        if reach >= 4:
            plants = _t3(con, graded, source, path, judge, sha)
        result = {"doc": f"{source}/{path}", "sha": sha, "at": dt.datetime.now().isoformat(timespec="seconds"), "tier": tier,
                  "n_items": len(items), "n_picked": len(picked), "records": list(records.values()), "unresolved": [asdict(i) for i in unresolved],
                  "gold": [asdict(i) for i in gold_items], "plants": plants, "calls": calls, "signature": signature,
                  "roles": getattr(judge, "roles", None) if judge is not None else None, "t0_rows": _agree_counts(agree)}
        _write_json(folder / f"cache-{sha}.json", cache)
        saved = _read_json(folder / f"{sha}.json") or {"runs": []}
        saved["runs"] = (saved.get("runs") or [])[-(KEEP_RUNS - 1):] + [result]
        _write_json(folder / f"{sha}.json", saved)
        return result
    finally:
        con.close()


def _agree_counts(agree: dict) -> dict:
    out: dict[str, int] = {}
    for a in agree.values():
        out[a] = out.get(a, 0) + 1
    return out


def _t3(con, graded: list[Item], source: str, path: str, judge, sha: str) -> dict:
    """Plant errors in the right sentences of the gold items (their quote lines) and count what verify catches."""
    by_kind: dict[str, list[int]] = {}
    by_check: dict[str, list[int]] = {}
    clean_total = clean_alarm = 0
    seeds = 0
    for item in graded:
        if item.none or not item.quote:
            continue
        evidence = _evidence_for(con, item)
        if not evidence:
            continue
        sentence = _right_sentence(item)
        base = spectrust.verify(con, sentence, evidence, None, [(source, path)])
        clean_total += 1
        clean_alarm += any(c["mark"] in ("warn", "bad") for c in base["claims"])
        for p in spectrust.mutate(sentence, con, int(sha[:8], 16) + seeds):
            seeds += 1
            v = spectrust.verify(con, p.text, evidence, None, [(source, path)])
            if judge is not None and hasattr(judge, "judgements"):
                v = spectrust.merge(v, judge.judgements(v, evidence))
            hit = spectrust.caught(v)
            by_kind.setdefault(p.kind, [0, 0])[1] += 1
            by_kind[p.kind][0] += hit
            by_check.setdefault(p.check, [0, 0])[1] += 1
            by_check[p.check][0] += hit
    total = sum(v[1] for v in by_kind.values())
    got = sum(v[0] for v in by_kind.values())
    return {"planted": total, "caught": got, "rate": got / total if total else None,
            "by_kind": {k: {"caught": v[0], "total": v[1]} for k, v in sorted(by_kind.items())},
            "by_check": {k: {"caught": v[0], "total": v[1]} for k, v in sorted(by_check.items())},
            "clean": clean_total, "false_alarm": clean_alarm,
            "false_alarm_rate": clean_alarm / clean_total if clean_total else None}


def _right_sentence(item: Item) -> str:
    """A correct sentence for the item, cite included, made from its gold tokens and quote."""
    text = item.quote.strip()
    return f"{text} [1]" if text and not text.endswith("]") else text


def report(project, doc) -> dict:
    """The grid, the one-line header and the validator scores of the latest run (docs §5.5, §10)."""
    source, path = _doc_of(doc)
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        sha = _sha_of(con, source, path)
    finally:
        con.close()
    saved = _read_json(_folder(project) / f"{sha}.json") or {}
    runs = saved.get("runs") or []
    if not runs:
        return {"doc": f"{source}/{path}", "sha": sha, "run": None, "stale": False,
                "header": "자동 시험을 아직 하지 않았습니다 · 사람 확인 없음", "cells": {}, "counts": {}}
    last = runs[-1]
    cells: dict[str, dict] = {}
    for rec in last["records"]:
        it = rec["item"]
        section = ".".join(str(it["section"]).split(".")[:2]) if it.get("section") else "–"
        cell = cells.setdefault(f"{section}|{it['kind']}", {"section": section, "kind": it["kind"], "items": []})
        cell["items"].append(rec)
    unresolved = last.get("unresolved") or []
    for u in unresolved:
        section = ".".join(str(u["section"]).split(".")[:2]) if u.get("section") else "–"
        cell = cells.setdefault(f"{section}|{u['kind']}", {"section": section, "kind": u["kind"], "items": []})
        if not any(r["item"]["id"] == u["id"] for r in cell["items"]):
            cell["items"].append({"item": u, "t0": False, "unresolved": True})
    counts = {"A": 0, "B": 0, "C": 0, "-": 0}
    by_section: dict[str, list[str]] = {}
    for name, cell in sorted(cells.items()):
        recs = cell["items"]
        n = len(recs)
        tiers = {}
        for tier in ("t0", "t1", "t2"):
            have = [r for r in recs if (tier == "t2" and r.get("t2") is not None) or (tier != "t2" and tier in r)]
            if have:
                good = sum(1 for r in have if not r.get("unresolved") and (r["t2"]["hit"] if tier == "t2" else r[tier]))
                tiers[tier] = good / n
        rate = min(tiers.values()) if tiers else 0.0
        cell.update({"n": n, "rates": tiers, "unresolved": sum(1 for r in recs if r.get("unresolved")),
                     "value": wilson_low(rate * n, n)})
        cell["grade"] = "–" if n < MIN_CELL else letter(cell["value"])
        by_section.setdefault(cell["section"], []).append(cell["grade"])
    # a section's grade is the worst of its cells
    section_grade = {s: ("–" if all(g == "–" for g in gs) else max((g for g in gs if g != "–"), key={"A": 0, "B": 1, "C": 2}.get))
                     for s, gs in by_section.items()}
    for g in section_grade.values():
        counts["-" if g == "–" else g] += 1
    t2 = [r["t2"] for r in last["records"] if r.get("t2")]
    ok_claims = sum(t["ok_claims"] for t in t2)
    precision = (sum(t["ok_right"] for t in t2) / ok_claims) if ok_claims else None
    plants = last.get("plants")
    header = (f"자동 시험: 절 {len(section_grade)}개 중 A {counts['A']} · B {counts['B']} · C {counts['C']} · 재지 못함 {counts['-']}"
              f" · 미해결 {len(unresolved)}건")
    if precision is not None:
        header += f" · ✔ 정밀도 {round(precision * 100)}%"
    if plants and plants["planted"]:
        header += f" · 심은 오류 {plants['planted']}개 중 {plants['caught']}개 잡음"
    roles = last.get("roles")
    header += f" · 판정 모델 {roles['judge']}" + (f"(답 모델 {roles['answer']}와 다름)" if roles.get("answer") and roles.get("answer") != roles["judge"] else "") \
        if isinstance(roles, dict) and roles.get("judge") else " · 판정 모델 없음"
    header += " · 사람 확인 없음"
    diff = None
    if len(runs) > 1:
        before = {r["item"]["id"]: bool((r.get("t2") or {}).get("hit", r.get("t1", r.get("t0")))) for r in runs[-2]["records"]}
        now = {r["item"]["id"]: bool((r.get("t2") or {}).get("hit", r.get("t1", r.get("t0")))) for r in last["records"]}
        diff = {"worse": sorted(i for i in now if before.get(i) and not now[i]),
                "better": sorted(i for i in now if before.get(i) is False and now[i])}
    return {"doc": last["doc"], "sha": sha, "run": last["at"], "tier": last["tier"], "header": header, "cells": cells,
            "section_grades": section_grade, "counts": counts, "unresolved": unresolved, "precision": precision,
            "plants": plants, "roles": roles, "diff": diff, "calls": last.get("calls"), "stale": False}
