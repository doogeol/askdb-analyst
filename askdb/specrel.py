"""Registers, fields, procedures and the relations between them, read from a spec without a model
(docs/design-spec-relations.md piece 1: §2, §3.1, §3.3, §4.1).

`extract(parsed, lines)` is pure: the registers and bit fields of the position tables (`specparse`),
the steps of the numbered procedures, and edges only where both ends resolve to a known name
(principle 3: an unresolved or ambiguous sentence is an issue, never an edge). Every row carries
section, page, line and a quote that is a stored line (redacted) of that section. `crosscheck`
adds the issues of §3.1(d). A person's decisions live outside the warehouse in
`<project>/specs/relations.json` and are put on again at every build (`apply_decisions`); a
decision made on other section text becomes `stale`. The extraction of a file is cached beside its
parse (sha256, PARSER, RELX). The relations are rebuilt after the documents are loaded
(`build_all`), so the warehouse reuse of unchanged files needs nothing more.
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, fields as dc_fields
from pathlib import Path

from . import osdep, specparse, specstore

RELX = 1
TABLES = {
    "docs.regs": ("source VARCHAR, path VARCHAR, reg_key VARCHAR, addr_lo BIGINT, addr_hi BIGINT, name VARCHAR, "
                  "size_bytes INTEGER, access VARCHAR, block VARCHAR, section_id BIGINT, page INTEGER, line BIGINT, "
                  "quote VARCHAR, origin VARCHAR, status VARCHAR, confidence DOUBLE"),
    "docs.fields": ("source VARCHAR, path VARCHAR, field_key VARCHAR, reg_key VARCHAR, bit_hi INTEGER, bit_lo INTEGER, "
                    "name VARCHAR, access VARCHAR, reset VARCHAR, reserved BOOLEAN, descr VARCHAR, rev_min VARCHAR, "
                    "section_id BIGINT, page INTEGER, line BIGINT, quote VARCHAR, origin VARCHAR, status VARCHAR, "
                    "confidence DOUBLE"),
    "docs.field_values": ("source VARCHAR, path VARCHAR, field_key VARCHAR, value BIGINT, value_text VARCHAR, "
                          "meaning VARCHAR, reserved BOOLEAN, page INTEGER, line BIGINT"),
    "docs.procs": ("source VARCHAR, path VARCHAR, proc_key VARCHAR, name VARCHAR, section_id BIGINT, page_from INTEGER, "
                   "page_to INTEGER, n_steps INTEGER, origin VARCHAR, status VARCHAR"),
    "docs.proc_steps": ("source VARCHAR, path VARCHAR, proc_key VARCHAR, step_no INTEGER, label VARCHAR, "
                        "parent_no INTEGER, actor VARCHAR, action VARCHAR, reg_key VARCHAR, field_key VARCHAR, "
                        "target_text VARCHAR, value_text VARCHAR, value BIGINT, timeout_text VARCHAR, timeout_us BIGINT, "
                        "cond VARCHAR, on_fail VARCHAR, text VARCHAR, page INTEGER, line BIGINT, origin VARCHAR, "
                        "status VARCHAR, confidence DOUBLE"),
    "docs.edges": ("source VARCHAR, path VARCHAR, edge_key VARCHAR, kind VARCHAR, from_kind VARCHAR, from_key VARCHAR, "
                   "to_kind VARCHAR, to_key VARCHAR, cond VARCHAR, rev_min VARCHAR, section_id BIGINT, page INTEGER, "
                   "line BIGINT, quote VARCHAR, origin VARCHAR, status VARCHAR, confidence DOUBLE"),
    "docs.rel_issues": ("source VARCHAR, path VARCHAR, issue_no INTEGER, kind VARCHAR, subject VARCHAR, "
                        "message VARCHAR, section_id BIGINT, page INTEGER, line BIGINT"),
}
NAME = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
BITS_LINE = re.compile(r"^Bits?\s+(\d{1,2})(?:\s*:\s*(\d{1,2}))?\s*[=:–-]\s*([A-Za-z][\w]*)")
VALUE_LINE = re.compile(r"^(All other values|[0-9A-Fa-f]+[hb]?)\s*=\s*(.+)$")
REV = re.compile(r"(?i)\beDP\s*v?(\d+\.\d+)|\bDPCD\s*r(\d+\.\d+)")
QUOTE = 200
ROLES = [("addr", r"address|addr|offset"), ("bits", r"^bits?$"), ("access", r"read/write|access|^type$|r/w"),
         ("reset", r"default|reset"), ("name", r"^(?:name|field)$"), ("defn", r"definition|description|name|field")]
GATED = re.compile(r"(?i)valid only (?:when|if)|\bonly (?:when|if)\b|shall be ignored (?:when|unless)|"
                   r"applicable only when|\bif \w+ is cleared")
EXCLUSIVE = re.compile(r"(?i)shall not be (?:set|enabled) (?:simultaneously|at the same time)|but not both")
STATUS = re.compile(r"(?i)\bindicates\b|status of|result of")
ENABLES = re.compile(r"(?i)\benables\b|\bwhen set\b")
AFTER = re.compile(r"(?i)\bafter (?:completing|successful(?:ly)?(?: completing)?)\s+(?:the\s+)?(.+?)"
                   r"(?:\s*\((?:see\s+)?Section\s+([\d.]+)\))?[.,;]")
ACTIONS = [("poll", r"\bpoll"), ("wait", r"\bwait|\bdelay|\bafter at least"), ("write", r"\b(?:write|set|clear|program)"),
           ("read", r"\bread"), ("check", r"\b(?:verif|check|confirm)")]
SOURCES, SINKS = r"\b(?:Source|DPTX|TX|host)\b", r"\b(?:Sink|DPRX|RX|panel|TCON)\b"


@dataclass
class Reg:
    reg_key: str
    addr_lo: int
    addr_hi: int
    name: str | None
    size_bytes: int
    access: str
    block: str | None
    section_id: int | None
    page: int
    line: int
    quote: str
    origin: str = "table"
    status: str = "proposed"
    confidence: float = 0.9


@dataclass
class Field:
    field_key: str
    reg_key: str
    bit_hi: int
    bit_lo: int
    name: str
    access: str
    reset: str | None
    reserved: bool
    descr: str
    rev_min: str | None
    section_id: int | None
    page: int
    line: int
    quote: str
    origin: str = "table"
    status: str = "proposed"
    confidence: float = 0.9


@dataclass
class Value:
    field_key: str
    value: int | None
    value_text: str
    meaning: str
    reserved: bool
    page: int
    line: int


@dataclass
class Proc:
    proc_key: str
    name: str
    section_id: int | None
    page_from: int
    page_to: int
    n_steps: int
    origin: str = "steps"
    status: str = "proposed"


@dataclass
class Step:
    proc_key: str
    step_no: int
    label: str
    parent_no: int | None
    actor: str
    action: str
    reg_key: str | None
    field_key: str | None
    target_text: str | None
    value_text: str | None
    value: int | None
    timeout_text: str | None
    timeout_us: int | None
    cond: str | None
    on_fail: str | None
    text: str
    page: int
    line: int
    origin: str = "steps"
    status: str = "proposed"
    confidence: float = 0.9


@dataclass
class Edge:
    edge_key: str
    kind: str
    from_kind: str
    from_key: str
    to_kind: str
    to_key: str
    cond: str | None
    rev_min: str | None
    section_id: int | None
    page: int
    line: int
    quote: str
    origin: str = "pattern"
    status: str = "proposed"
    confidence: float = 0.7


@dataclass
class Issue:
    issue_no: int
    kind: str
    subject: str
    message: str
    section_id: int | None
    page: int | None
    line: int | None


@dataclass
class Rel:
    regs: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    values: list = field(default_factory=list)
    procs: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    edges: list = field(default_factory=list)
    issues: list = field(default_factory=list)

    PARTS = {"regs": Reg, "fields": Field, "values": Value, "procs": Proc, "steps": Step, "edges": Edge,
             "issues": Issue}

    def to_json(self) -> dict:
        return {name: [asdict(x) for x in getattr(self, name)] for name in self.PARTS}

    @classmethod
    def from_json(cls, data: dict) -> Rel:
        return cls(**{name: [kind(**x) for x in data[name]] for name, kind in cls.PARTS.items()})


# --- reading --------------------------------------------------------------------------------------

def access_of(text: str | None) -> str:
    t = (text or "").lower().replace(" ", "")
    if not t:
        return "?"
    if "sticky" in t:
        return "RWS"
    if "write1toclear" in t or "w1c" in t or "r/wc" in t or "rwc" in t:
        return "W1C"
    if "clearonread" in t or t == "rc":
        return "RC"
    if t in ("ro", "readonly", "r"):
        return "RO"
    if t in ("wo", "writeonly", "w"):
        return "WO"
    if t in ("rw", "r/w", "read/write", "readwrite"):
        return "RW"
    if "reserved" in t or t == "rsvd":
        return "RSVD"
    return "?"


def number_of(text: str) -> int | None:
    t = text.strip().lower()
    try:
        if t.startswith("0x"):
            return int(t, 16)
        if t.endswith("b") and set(t[:-1]) <= set("01") and t[:-1]:
            return int(t[:-1], 2)
        if t.endswith("h"):
            return int(t[:-1], 16)
        return int(t)
    except ValueError:
        return None


def key_of(kind: str, a: str, b: str) -> str:
    return hashlib.sha1(f"{kind}|{a}|{b}".encode()).hexdigest()[:12]


class _Context:
    def __init__(self, parsed, lines: list[str]):
        self.parsed, self.lines = parsed, lines
        marks = parsed.pages
        self.page_lines = [line for _, _, line in marks]
        self.page_numbers = [page for page, _, _ in marks]
        starts = sorted((s.line_from, s.id) for s in parsed.sections)
        self.starts = [a for a, _ in starts]
        self.ids = [sid for _, sid in starts]
        self.rel = Rel()

    def page(self, no: int) -> int:
        from bisect import bisect_right

        at = bisect_right(self.page_lines, no) - 1
        return self.page_numbers[max(at, 0)] if self.page_numbers else 1

    def section(self, no: int) -> int | None:
        from bisect import bisect_right

        at = bisect_right(self.starts, no) - 1
        return self.ids[at] if at >= 0 else None

    def quote(self, no: int) -> str:
        return self.lines[no - 1][:QUOTE]

    def issue(self, kind: str, subject: str, message: str, no: int | None) -> None:
        self.rel.issues.append(Issue(len(self.rel.issues) + 1, kind, subject, message,
                                     self.section(no) if no else None, self.page(no) if no else None, no))


def extract(parsed, lines: list[str]) -> Rel:
    """The relations of one parsed spec. `lines`: its stored (redacted) lines."""
    ctx = _Context(parsed, lines)
    _registers(ctx)
    names = {f.name.upper(): f for f in ctx.rel.fields if not f.reserved}
    regs = {r.name.upper(): r for r in ctx.rel.regs if r.name}
    _procedures(ctx, names, regs)
    _edges(ctx, names)
    return ctx.rel


def _roles(columns: list[str]) -> dict[str, int]:
    roles: dict[str, int] = {}
    for k, head in enumerate(columns):
        h = head.strip().lower()
        for role, pattern in ROLES:
            if role not in roles and re.search(pattern, h):
                roles[role] = k
                break
    return roles


def _registers(ctx: _Context) -> None:
    rel = ctx.rel
    for table in ctx.parsed.tables:
        roles = _roles(table.columns)
        if "addr" not in roles:
            continue  # no address column: not a register table
        for row in table.rows:
            cells = [specstore._clean(c) for c in row["cells"]]
            low, high, _, _ = specparse.row_keys([table.columns[roles["addr"]]], [cells[roles["addr"]]])
            if low is None:
                continue
            key = f"r:{low:05X}"
            no = row["line"]
            access = access_of(cells[roles["access"]]) if "access" in roles else "?"
            name_cell = cells[roles.get("name", roles.get("defn", 0))] if "bits" not in roles else ""
            found = NAME.search(name_cell)
            reg = next((r for r in rel.regs if r.reg_key == key), None)
            if reg is None:
                reg = Reg(key, low, high, found[0] if found else None, high - low + 1, access, None,
                          ctx.section(no), row["page"], no, ctx.quote(no))
                rel.regs.append(reg)
            elif found and reg.name and reg.name != found[0]:
                ctx.issue("name_conflict", key, f"{key} 이(가) {reg.name} 와 {found[0]} 두 이름으로 나옵니다", no)
            if "bits" in roles:  # a Bits column: one field a row
                bits = re.match(r"^\s*(\d{1,2})(?:\s*:\s*(\d{1,2}))?", cells[roles["bits"]] or "")
                name = cells[roles["name"]] if "name" in roles else ""
                if bits and name.strip():
                    hi = int(bits[1])
                    lo = int(bits[2]) if bits[2] else hi
                    hi, lo = max(hi, lo), min(hi, lo)
                    descr = cells[roles["defn"]] if "defn" in roles and roles["defn"] != roles.get("name") else ""
                    faccess = access_of(cells[roles["access"]]) if "access" in roles else access
                    _field(ctx, reg, hi, lo, name.strip(), faccess, descr, no,
                           cells[roles["reset"]] if "reset" in roles else None)
                continue
            current = None
            descr: list[str] = []
            for line_no in range(no + 1, row["last"] + 1):  # the definition cell, line by line
                text = ctx.lines[line_no - 1].strip()
                if specparse.PAGE_MARK.match(text):
                    continue
                bits = BITS_LINE.match(text)
                value = VALUE_LINE.match(text)
                if bits:
                    if current:
                        current.descr = " ".join(descr)
                        _rev(current)
                    hi = int(bits[1])
                    lo = int(bits[2]) if bits[2] else hi
                    current = _field(ctx, reg, max(hi, lo), min(hi, lo), bits[3], access, "", line_no, None)
                    descr = []
                elif value and current:
                    meaning = value[2].strip()
                    other = value[1].lower().startswith("all other")
                    rel.values.append(Value(current.field_key, None if other else number_of(value[1]), value[1],
                                            meaning, other or meaning.lower().startswith("reserved"),
                                            ctx.page(line_no), line_no))
                elif current:
                    descr.append(text)
                    current.__dict__.setdefault("_lines", []).append((line_no, text))
            if current:
                current.descr = " ".join(descr)
                _rev(current)


def _field(ctx, reg: Reg, hi: int, lo: int, name: str, access: str, descr: str, no: int, reset) -> Field:
    reserved = name.upper() in ("RESERVED", "RSVD")
    item = Field(f"{reg.reg_key}[{hi}:{lo}]", reg.reg_key, hi, lo, name, "RSVD" if reserved else access, reset,
                 reserved, descr, None, ctx.section(no), ctx.page(no), no, ctx.quote(no))
    if descr:
        item.__dict__["_lines"] = [(no, ctx.lines[no - 1])]
        _rev(item)
    ctx.rel.fields.append(item)
    return item


def _rev(item: Field) -> None:
    found = REV.search(item.descr or "")
    if found:
        item.rev_min = found[1] or found[2]


def _procedures(ctx: _Context, names: dict, regs: dict) -> None:
    rel = ctx.rel
    by_id = {s.id: s for s in ctx.parsed.sections}
    for block in ctx.parsed.blocks:
        if block.kind != "steps" or block.section is None:
            continue
        section = by_id[block.section]
        key = f"p:{section.number or section.id}"
        if any(p.proc_key == key for p in rel.procs):
            key = f"{key}@{block.line_from}"
        marks = block.marks
        rel.procs.append(Proc(key, section.title, section.id, ctx.page(block.line_from), ctx.page(block.line_to),
                              len(marks)))
        for k, mark in enumerate(marks):
            end = marks[k + 1] - 1 if k + 1 < len(marks) else block.line_to
            text = " ".join(ctx.lines[i - 1].strip() for i in range(mark, end + 1)
                            if not specparse.PAGE_MARK.match(ctx.lines[i - 1]))
            rel.steps.append(_step(ctx, key, k + 1, text, mark, names, regs))
        for k in range(1, len(marks)):  # step n+1 comes after step n
            a, b = f"{key}#{k + 1}", f"{key}#{k}"
            step = rel.steps[-len(marks) + k]
            rel.edges.append(Edge(key_of("follows", a, b), "follows", "step", a, "step", b, step.cond, None,
                                  section.id, ctx.page(marks[k]), marks[k], ctx.quote(marks[k]), origin="steps",
                                  confidence=0.9))
        for no in range(section.line_from, section.line_to + 1):  # after completing <another procedure>
            found = AFTER.search(ctx.lines[no - 1])
            if not found:
                continue
            target = None
            for other in ctx.parsed.sections:
                if (found[2] and other.number == found[2]) or (
                        not found[2] and other.title.lower().startswith(found[1].strip().lower())):
                    target = other
                    break
            if target is None:
                ctx.issue("unresolved", found[1], f"'{found[1]}' 에 해당하는 절을 찾지 못했습니다", no)
                continue
            pending = (key, f"p:{target.number or target.id}", no, section.id)
            ctx.rel.__dict__.setdefault("_after", []).append(pending)
    for key, target, no, sid in ctx.rel.__dict__.pop("_after", []):
        if any(p.proc_key == target for p in rel.procs):
            rel.edges.append(Edge(key_of("follows", key, target), "follows", "proc", key, "proc", target, None, None,
                                  sid, ctx.page(no), no, ctx.quote(no)))
        else:
            ctx.issue("unresolved", target, f"{target} 은(는) 번호 절차가 아닙니다", no)


def _step(ctx, proc_key, n, text, no, names, regs) -> Step:
    label = re.match(r"^\s*(?:Step\s+)?([\dA-Za-z①-⑳]{1,3})[.):]?", text)[1]
    body = re.sub(r"^\s*(?:Step\s+)?[\dA-Za-z①-⑳]{1,3}[.):]?\s*", "", text)
    cond = None
    head = re.match(r"^((?:If|When)\s[^,]+),\s*", body)
    if head:
        cond, body = head[1], body[head.end():]
    on_fail = None
    split = re.split(r",?\s*\b(?:otherwise|else)\b,?\s*", body, maxsplit=1)
    if len(split) == 2:
        body, on_fail = split[0], split[1].rstrip(".")
    actor = "?"
    for word in re.finditer(rf"{SOURCES}|{SINKS}", body):
        actor = "source" if re.fullmatch(SOURCES, word[0]) else "sink"
        break
    action = next((name for name, pattern in ACTIONS if re.search(pattern, body, re.I)), "other")
    field_key = reg_key = target_text = None
    candidates = NAME.findall(body)
    for name in candidates:
        if name.upper() in names:
            field_key = names[name.upper()].field_key
            reg_key = names[name.upper()].reg_key
            break
        if name.upper() in regs:
            reg_key = regs[name.upper()].reg_key
            break
    if not (field_key or reg_key):
        address = specparse.hex_value(body)
        reg = next((r for r in ctx.rel.regs if address is not None and r.addr_lo <= address <= r.addr_hi), None)
        if reg:
            reg_key = reg.reg_key
        elif candidates:
            target_text = candidates[0]
            ctx.issue("unresolved", candidates[0], f"단계 {n} 의 {candidates[0]} 이(가) 어느 표에도 없습니다", no)
    value_text = None
    found = (re.search(r"\b(?:writes?|sets?)\s+(0x[0-9a-fA-F]+|[0-9a-fA-F]+[hb]|\d+)\s+to\b", body)
             or re.search(r"(?:=|\bwith|\bto|\bis)\s+(0x[0-9a-fA-F]+|[0-9a-fA-F]+[hb]|\d+)\b(?!\s*(?:us|ms|µs|s)\b)", body))
    if found and action in ("write", "poll", "check"):
        value_text = found[1]
    timeout_text = timeout_us = None
    time = re.search(r"(\d+(?:\.\d+)?)\s*(us|µs|ms|s)\b", body)
    if time:
        timeout_text = time[0]
        timeout_us = int(float(time[1]) * {"us": 1, "µs": 1, "ms": 1000, "s": 1_000_000}[time[2]])
    else:
        symbol = re.search(r"\b(?:for|within)\s+(T\d+|t[A-Z][\w]*)\b", body)
        timeout_text = symbol[1] if symbol else None
    return Step(proc_key, n, label, None, actor, action, reg_key, field_key, target_text, value_text,
                number_of(value_text) if value_text else None, timeout_text, timeout_us, cond, on_fail, text,
                ctx.page(no), no)


def _edges(ctx: _Context, names: dict) -> None:
    rel = ctx.rel
    rev_field = next((f for f in rel.fields if re.search(r"_REV$|REVISION", f.name)), None)
    for item in rel.fields:
        for no, text in item.__dict__.pop("_lines", []):
            others = [n for n in dict.fromkeys(NAME.findall(text)) if n.upper() != item.name.upper()]
            known = [n for n in others if n.upper() in names]
            unknown = [n for n in others if n.upper() not in names]
            rev = REV.search(text)
            if rev and rev_field:
                version = rev[1] or rev[2]
                rel.edges.append(Edge(key_of("requires_rev", item.field_key, rev_field.field_key), "requires_rev",
                                      "field", item.field_key, "field", rev_field.field_key, f">= {version}", version,
                                      item.section_id, ctx.page(no), no, ctx.quote(no)))
            kind = ("mutually_exclusive" if EXCLUSIVE.search(text) else "gated_by" if GATED.search(text)
                    else "status_of" if STATUS.search(text) and item.access in ("RO", "W1C", "RC") and others
                    else "enables" if ENABLES.search(text) and others else None)
            if kind is None:
                continue
            if len(others) >= 2:
                ctx.issue("ambiguous", item.name, f"한 문장에 이름이 {len(others) + 1}개라 방향을 정하지 않았습니다", no)
                continue
            if unknown or not known:
                ctx.issue("unresolved", (unknown or ["?"])[0], f"{item.name} 의 문장이 가리키는 이름을 표에서 찾지 못했습니다", no)
                continue
            other = names[known[0].upper()]
            cond = re.search(rf"{re.escape(known[0])}\s*(=\s*\w+|is (?:set|cleared))", text)
            rel.edges.append(Edge(key_of(kind, item.field_key, other.field_key), kind, "field", item.field_key,
                                  "field", other.field_key, f"{known[0]} {cond[1]}" if cond else None, None,
                                  item.section_id, ctx.page(no), no, ctx.quote(no)))


# --- checks ---------------------------------------------------------------------------------------

def crosscheck(rel: Rel, lines: list[str] | None = None) -> list[Issue]:
    """The issues of §3.1(d), numbered after those already in `rel`."""
    found: list[Issue] = []

    def add(kind, subject, message, item=None):
        found.append(Issue(len(rel.issues) + len(found) + 1, kind, subject, message,
                           getattr(item, "section_id", None), getattr(item, "page", None), getattr(item, "line", None)))

    by_reg: dict[str, list[Field]] = {}
    for f in rel.fields:
        by_reg.setdefault(f.reg_key, []).append(f)
    regs = {r.reg_key: r for r in rel.regs}
    for key, items in by_reg.items():
        size = regs[key].size_bytes * 8 if key in regs else 8
        for f in items:
            if f.bit_hi >= size:
                add("out_of_range", f.field_key, f"{f.name}: 비트 {f.bit_hi} 이(가) 레지스터 크기({size}비트) 밖입니다", f)
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if a.bit_lo <= b.bit_hi and b.bit_lo <= a.bit_hi:
                    add("overlap", f"{a.field_key} {b.field_key}", f"{a.name} 와 {b.name} 의 비트가 겹칩니다", b)
    fields = {f.field_key: f for f in rel.fields}
    for v in rel.values:
        f = fields.get(v.field_key)
        if f and v.value is not None and v.value >= 1 << (f.bit_hi - f.bit_lo + 1):
            add("value_width", v.field_key, f"{f.name} 의 값 {v.value_text} 이(가) {f.bit_hi - f.bit_lo + 1}비트에 들어가지 않습니다", v)
    for s in rel.steps:
        f = fields.get(s.field_key or "")
        if f and s.action == "write" and f.access in ("RO", "RSVD"):
            add("ro_write", s.field_key, f"단계 {s.label}: 읽기 전용 {f.name} 에 씁니다", s)
    gated: dict[str, list[str]] = {}
    for e in rel.edges:
        if e.kind == "gated_by":
            gated.setdefault(e.from_key, []).append(e.to_key)

    def cycles(start, at, seen) -> bool:
        for nxt in gated.get(at, []):
            if nxt == start or (nxt not in seen and cycles(start, nxt, seen | {nxt})):
                return True
        return False

    for start in gated:
        if cycles(start, start, {start}):
            add("cycle", start, f"{fields[start].name if start in fields else start} 의 gated_by 가 순환합니다")
    known = set()
    for v in rel.values:
        found_rev = REV.search(v.meaning)
        if found_rev:
            known.add(found_rev[1] or found_rev[2])
    for e in rel.edges:
        if e.kind == "requires_rev" and known and e.rev_min not in known:
            add("unknown_rev", e.from_key, f"개정 {e.rev_min} 이(가) 문서의 개정 목록 {sorted(known)} 에 없습니다", e)
    return found


# --- decisions --------------------------------------------------------------------------------------

def decisions_file(project) -> Path:
    return project.root / "specs" / "relations.json"


def read_decisions(project) -> dict:
    try:
        data = json.loads(decisions_file(project).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def row_key(part: str, item) -> str:
    return {"regs": lambda x: x.reg_key, "fields": lambda x: x.field_key, "procs": lambda x: x.proc_key,
            "steps": lambda x: f"{x.proc_key}#{x.step_no}", "edges": lambda x: x.edge_key}[part](item)


def apply_decisions(rel: Rel, decisions: dict, section_sha: dict) -> Rel:
    """Confirmed, edited (origin person) or dropped (rejected); `stale` when the section's text is
    no longer what it was when the person decided."""
    for part in ("regs", "fields", "procs", "steps", "edges"):
        kept = []
        for item in getattr(rel, part):
            found = decisions.get(row_key(part, item))
            if not isinstance(found, dict):
                kept.append(item)
                continue
            if found.get("decision") == "rejected":
                continue
            if found.get("decision") == "edited":
                names = {f.name for f in dc_fields(item)}
                for k, v in (found.get("edit") or {}).items():
                    if k in names and not k.endswith("_key"):
                        setattr(item, k, v)
                item.origin = "person"
            if found.get("decision") in ("confirmed", "edited"):
                sid = getattr(item, "section_id", None)
                same = found.get("section_sha") in (None, section_sha.get(sid))
                item.status = "confirmed" if same else "stale"
                if hasattr(item, "confidence") and same:
                    item.confidence = 1.0
            kept.append(item)
        setattr(rel, part, kept)
    gone = {row_key("fields", f) for f in rel.fields} | {row_key("regs", r) for r in rel.regs} | {
        f"{p.proc_key}#{n}" for p in rel.procs for n in range(1, p.n_steps + 1)} | {p.proc_key for p in rel.procs}
    rel.edges = [e for e in rel.edges if e.from_key in gone and (e.to_key in gone or e.to_kind == "rev")]
    return rel


def decide(project, key: str, decision: str, edit: dict | None = None) -> None:
    """Record one decision in relations.json; its section text is taken from the warehouse."""
    import duckdb

    if decision not in ("confirmed", "rejected", "edited"):
        raise ValueError(decision)
    sha = None
    try:
        con = duckdb.connect(str(project.warehouse), read_only=True)
        try:
            steps = ("(SELECT t.source, t.path, t.proc_key || '#' || t.step_no AS k, p.section_id "
                     "FROM docs.proc_steps t JOIN docs.procs p USING (source, path, proc_key))")
            union = " UNION ALL ".join(
                f"SELECT source, path, section_id FROM {t} AS x WHERE {k} = ?" for t, k in (
                    ("docs.regs", "reg_key"), ("docs.fields", "field_key"), ("docs.procs", "proc_key"),
                    ("docs.edges", "edge_key"), (steps, "k")))
            row = con.execute(f"SELECT s.sha FROM ({union}) AS k JOIN docs.sections s USING (source, path, section_id) "
                              "LIMIT 1", [key] * 5).fetchone()
            sha = row[0] if row else None
        finally:
            con.close()
    except duckdb.Error:
        pass
    data = read_decisions(project)
    data[key] = {"decision": decision, **({"edit": edit} if edit else {}), "section_sha": sha,
                 "at": dt.datetime.now().isoformat(timespec="seconds")}
    target = decisions_file(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    osdep.replace(temp, target)


# --- storage --------------------------------------------------------------------------------------

def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")


def store(con, source: str, path: str, rel: Rel) -> None:
    from .ingest import insert_rows

    for (name, body), part in zip(TABLES.items(), Rel.PARTS):
        kinds = tuple(" ".join(c.split()[1:]) for c in body.split(", "))
        rows = [(source, path, *[getattr(x, f.name) for f in dc_fields(x)]) for x in getattr(rel, part)]
        insert_rows(con, name, kinds, rows)


def _cache(folder: Path, sha: str) -> Path:
    return folder / f"{sha}-{specparse.PARSER}-rel{RELX}.json.gz"


def relations_of(folder: Path | None, sha: str, parsed, lines: list[str]) -> Rel:
    """The extraction of one file, from the cache when its bytes, the parser and RELX are the same."""
    if folder is not None:
        try:
            return Rel.from_json(json.loads(gzip.decompress(_cache(folder, sha).read_bytes())))
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            pass
    rel = extract(parsed, lines)
    rel.issues += crosscheck(rel)
    if folder is not None:
        try:
            temp = _cache(folder, sha).with_suffix(".tmp")
            temp.write_bytes(gzip.compress(json.dumps(rel.to_json(), ensure_ascii=False).encode(), 6))
            osdep.replace(temp, _cache(folder, sha))
        except OSError:
            pass
    return rel


def build_all(con, project) -> dict:
    """(Re)make the relation tables of every spec PDF in the warehouse from the parse cache, with
    the person's decisions on. Returns counts. A PDF whose parse is not cached is left out."""
    from .ingest import redact

    create(con)
    for name in TABLES:
        con.execute(f"DELETE FROM {name}")
    folder = project.root / "specs" / "parsed"
    decisions = read_decisions(project)
    shas = {}
    for source, path, sid, sha in con.execute("SELECT source, path, section_id, sha FROM docs.sections").fetchall():
        shas.setdefault((source, path), {})[sid] = sha
    for source, path, digest in con.execute(
            "SELECT source, path, sha256 FROM docs.files f WHERE lower(ext) = '.pdf' AND EXISTS "
            "(SELECT 1 FROM docs.sections s WHERE s.source = f.source AND s.path = f.path)").fetchall():
        parsed = specstore.load(folder, digest)
        if not parsed or parsed is specstore.MISSING:
            continue
        lines = redact("\n".join(parsed.lines), keep_lines=True)[0].splitlines()
        rel = relations_of(folder, digest, parsed, lines)
        rel = apply_decisions(Rel.from_json(rel.to_json()), decisions, shas.get((source, path), {}))
        store(con, source, path, rel)
    return {name.split(".")[1]: con.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in TABLES}
