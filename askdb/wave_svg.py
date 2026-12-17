"""```wave fences: digital timing diagrams (a WaveDrom-compatible subset) and analog / measured waveforms,
drawn as one self-contained SVG (and as native shapes on a slide). docs/design-wave.md is the spec.

Pure Python, no I/O (project data arrives through a resolver the caller passes), deterministic: the same
source gives the same bytes. The reader is tolerant: it mends what it can, draws, and writes what it
mended inside the picture; it raises `DiagramError` only for "too big", "nothing to draw" and the kinds
it cannot draw at all. When lanes exist but cannot be laid out as waves it draws a table, never the code.
"""
from __future__ import annotations

import base64
import bisect
import html
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import NamedTuple

from . import diagram, diagram_svg, look as lk, svg as svgcheck, wave_base
from .diagram import DiagramError
from .wave_base import LIMITS, PADL, PADR, fmt, measure, shorten, sx

MAX_SOURCE = LIMITS["source"]
MAX_DOWNLOAD = 300_000
MIN_W = 240
LANE_H = 32
SLOPE = 3
GAP_ROWS = 24


# --- the model -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Lane:
    name: str
    wave: str
    data: tuple = ()
    node: str = ""
    period: float = 1.0
    phase: float = 0.0


@dataclass(frozen=True)
class Group:
    name: str
    items: tuple = ()


@dataclass(frozen=True)
class Edge:
    a: str
    b: str
    shape: str
    label: str = ""


@dataclass(frozen=True)
class Mark:
    at: float
    label: str = ""


@dataclass(frozen=True)
class Span:
    a: object
    b: object
    lane: str | None = None
    label: str = ""


@dataclass(frozen=True)
class Rail:
    text: str = ""
    tick: int | None = None
    tock: int | None = None
    every: int = 1


@dataclass(frozen=True)
class RawAnalog:
    """Analog statements kept as read when askdb.wave_analog cannot take them (drawn as a "needs" box)."""
    statements: tuple = ()


@dataclass(frozen=True)
class Model:
    title: str = ""
    items: tuple = ()
    edges: tuple = ()
    marks: tuple = ()
    spans: tuple = ()
    head: Rail = Rail()
    foot: Rail = Rail()
    config: tuple = ()
    tick_time: float | None = None
    analog: tuple = ()
    notes: tuple = ()
    user_notes: tuple = ()

    def core(self) -> "Model":
        """What WaveDrom holds: the lanes, edges, head and foot and `hscale`."""
        return Model(items=self.items, edges=self.edges, head=self.head, foot=self.foot,
                     config=tuple(kv for kv in self.config if kv[0] == "hscale" and kv[1] != 1))

    def setting(self, key: str, default=None):
        return dict(self.config).get(key, default)


class Box(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float
    words: str
    look: str


@dataclass
class RowBox:
    t0: int
    t1: int
    x0: float
    x1: float
    y0: int
    y1: int


@dataclass
class LaneBox:
    name: str
    row: int
    top: int
    hi: float
    lo: float
    mid: float
    cells: list = field(default_factory=list)   # [(t_start, t_end, state, label, shown)]


@dataclass
class Layout:
    width: int = 0
    height: int = 0
    x0: float = 0.0
    pitch: int = 32
    ticks: int = 0
    gutter: int = 0
    cols: int = 0
    rows: list = field(default_factory=list)
    lanes: list = field(default_factory=list)
    transitions: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    degraded: str | None = None
    analog: object = None
    notes: list = field(default_factory=list)


# --- reading: numbers, tokens ----------------------------------------------------------------------------------

_PREFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9}
_QTY = re.compile(r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([fpnuµμmkMG]?)([A-Za-zΩ°%]*)")


def quantity(text: str) -> float | None:
    """`10ns` -> 1e-8, `1k` -> 1000, `3.5` -> 3.5; None when it is not a quantity."""
    found = _QTY.fullmatch(str(text).strip())
    if not found:
        return None
    value = float(found[1])
    prefix, unit = found[2], found[3]
    return value * _PREFIX.get(prefix, 1.0)


def _num(text, default=None):
    try:
        value = float(str(text).strip())
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _clip(text, most: int) -> str:
    one = re.sub(r"\s+", " ", str(text)).strip()
    one = "".join(c for c in one if c >= " ")
    return one if len(one) <= most else one[:most - 1] + "…"


def _label(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return _clip(value, LIMITS["label"])


def _int_or_float(v: float):
    return int(v) if float(v).is_integer() else v


# --- reading: the wave string ------------------------------------------------------------------------------------

VALID = frozenset("pnPNhlHL01zudx=23456789.|")
_MAP = {"_": "0", "‾": "1", "¯": "1", "^": "1", "X": "x", "Z": "z", "U": "u", "D": "d", "-": ".", "~": ".", "·": ".",
        "。": ".", "?": "x", "*": "x", "│": "|", "¦": "|", "…": "..."}
_INVISIBLE = {"​", "‌", "‍", "﻿", "⁠"}
_REPEAT_GROUP = re.compile(r"\(([^()\s]*)\)\{(\d+)\}")
_REPEAT_ONE = re.compile(r"([^\s{}()])\{(\d+)\}")


def expand_repeats(text: str, notes: list | None = None) -> str:
    """`p{8}` -> `p.......`; `(01){4}` -> `01010101`. n is 1..2000."""
    def many(n: str) -> int:
        k = int(n)
        if notes is not None and (k < 1 or k > LIMITS["ticks"]):
            notes.append(f"반복 횟수 {k}는 1~{LIMITS['ticks']} 사이로 맞췄습니다")
        return max(1, min(LIMITS["ticks"], k))
    for _ in range(4):
        new = _REPEAT_GROUP.sub(lambda m: m[1] * many(m[2]), text)
        new = _REPEAT_ONE.sub(lambda m: m[1] + "." * (many(m[2]) - 1), new)
        if new == text:
            break
        text = new
    return text


def mend_wave(name: str, wave: str) -> tuple[str, list[str]]:
    """The wave with unknown characters mended, and what was done (Korean)."""
    wave = str(wave)
    notes: list[str] = []
    if wave and set(wave) <= VALID:
        out = wave
        swapped: list[str] = []
    else:
        out_chars: list[str] = []
        swapped = []
        unknown: list[str] = []
        for c in wave:
            if c in VALID:
                out_chars.append(c)
            elif c in _INVISIBLE or c.isspace():
                continue
            elif c in _MAP:
                to = _MAP[c]
                out_chars.append(to)
                swapped.append(f"{c}→{to}")
            else:
                folded = unicodedata.normalize("NFKC", c)
                if folded and all(f in VALID or f in _MAP for f in folded) and folded != c:
                    for f in folded:
                        out_chars.append(_MAP.get(f, f))
                elif c not in unknown:
                    unknown.append(c)
                    out_chars.append("x")
                else:
                    out_chars.append("x")
        out = "".join(out_chars)
        if swapped:
            notes.append(f"{name}: 알 수 없는 글자를 바꿨습니다({', '.join(dict.fromkeys(swapped))})")
        for c in unknown:
            notes.append(f"{name}: 알 수 없는 글자 '{c if c >= ' ' else '?'}'를 x로 바꿨습니다")
    if out[:1] in (".", "|"):
        notes.append(f"{name}: 첫 글자가 이어짐({out[0]})이라 x로 그렸습니다")
        out = "x" + out[1:]
    return out, notes


def lane_ticks(lane: Lane) -> int:
    return max(0, math.ceil(len(lane.wave) * lane.period - max(lane.phase, 0.0) - 1e-9)) if lane.wave else 0


def padded(lane: Lane, ticks: int) -> str:
    """The wave padded with `.` so that it covers `ticks` (an empty wave stays empty)."""
    if not lane.wave:
        return ""
    need = math.ceil((ticks + max(lane.phase, 0.0)) / lane.period - 1e-9) - len(lane.wave)
    return lane.wave + "." * need if need > 0 else lane.wave


# --- reading: JSON5 --------------------------------------------------------------------------------------------

class _JsonError(Exception):
    def __init__(self, at: int, message: str):
        super().__init__(message)
        self.at, self.message = at, message


class _Json:
    DEPTH = 8
    ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "/": "/", "\\": "\\", '"': '"', "'": "'", "0": "\0"}

    def __init__(self, text: str):
        self.s, self.i, self.n, self.root = text, 0, len(text), None

    def fail(self, message: str):
        raise _JsonError(self.i, message)

    def ws(self):
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c.isspace() or c in "﻿​":
                self.i += 1
            elif s.startswith("//", self.i):
                end = s.find("\n", self.i)
                self.i = n if end < 0 else end + 1
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    self.fail("주석이 닫히지 않았습니다")
                self.i = end + 2
            else:
                break

    def put(self, parent, key, value):
        if parent is None:
            self.root = value
        elif isinstance(parent, list):
            parent.append(value)
        else:
            parent[key] = value

    def string(self) -> str:
        quote = self.s[self.i]
        self.i += 1
        out = []
        while self.i < self.n:
            c = self.s[self.i]
            if c == quote:
                self.i += 1
                return "".join(out)
            if c == "\\":
                self.i += 1
                e = self.s[self.i:self.i + 1]
                if e == "u":
                    hexa = self.s[self.i + 1:self.i + 5]
                    if not re.fullmatch(r"[0-9a-fA-F]{4}", hexa):
                        self.fail("\\u 뒤에 16진수 4자리가 와야 합니다")
                    out.append(chr(int(hexa, 16)))
                    self.i += 5
                    continue
                out.append(self.ESC.get(e, e))
                self.i += 1
                continue
            if c == "\n":
                self.fail("문자열이 닫히지 않았습니다")
            out.append(c)
            self.i += 1
        self.fail("문자열이 닫히지 않았습니다")

    def value(self, depth: int, parent, key):
        self.ws()
        if self.i >= self.n:
            self.fail("값이 없습니다")
        c = self.s[self.i]
        if c in "{[":
            if depth >= self.DEPTH:
                self.fail("너무 깊이 겹쳐 있습니다")
            close = "}" if c == "{" else "]"
            box: dict | list = {} if c == "{" else []
            self.put(parent, key, box)
            self.i += 1
            while True:
                self.ws()
                if self.i >= self.n:
                    self.fail(f"{close} 가 없습니다")
                if self.s[self.i] == close:
                    self.i += 1
                    return box
                if self.s[self.i] == ",":
                    self.i += 1
                    continue
                if c == "{":
                    k = self.key()
                    self.ws()
                    if self.s[self.i:self.i + 1] != ":":
                        self.fail(": 가 필요합니다")
                    self.i += 1
                    self.value(depth + 1, box, k)
                else:
                    self.value(depth + 1, box, None)
                self.ws()
                if self.i < self.n and self.s[self.i] not in ",}]":
                    self.fail("쉼표가 필요합니다")
        if c in "\"'":
            self.put(parent, key, self.string())
            return None
        m = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?").match(self.s, self.i)
        if m:
            self.i = m.end()
            text = m[0]
            self.put(parent, key, float(text) if re.search(r"[.eE]", text) else int(text))
            return None
        m = re.compile(r"[A-Za-z_$][\w$]*").match(self.s, self.i)
        if m:
            self.i = m.end()
            word = m[0]
            self.put(parent, key, {"true": True, "false": False, "null": None}.get(word, word))
            return None
        self.fail(f"읽을 수 없는 글자 '{c}'")

    def key(self) -> str:
        self.ws()
        c = self.s[self.i:self.i + 1]
        if c in ("\"", "'"):
            return self.string()
        m = re.compile(r"[A-Za-z_$][\w$-]*|-?\d+(?:\.\d+)?").match(self.s, self.i)
        if not m:
            self.fail("이름이 필요합니다")
        self.i = m.end()
        return m[0]


def read_json5(text: str):
    """(value, error): the value read (what was read before an error stays), and None or (line, reason)."""
    reader = _Json(text)
    err = None
    try:
        reader.value(0, None, None)
        reader.ws()
        if reader.s[reader.i:reader.i + 1] == ";":
            reader.i += 1
            reader.ws()
        if reader.i < reader.n:
            reader.fail("뒤에 읽을 수 없는 내용이 남았습니다")
    except _JsonError as exc:
        err = (text.count("\n", 0, exc.at) + 1, exc.message)
    except IndexError:
        err = (text.count("\n") + 1, "끝이 맞지 않습니다")
    return reader.root, err


# --- reading: the line DSL ---------------------------------------------------------------------------------------

KEYS = {
    "title": "title", "제목": "title", "edge": "edge", "화살표": "edge", "marker": "marker", "마커": "marker",
    "표시": "marker", "표시선": "marker", "span": "span", "구간": "span", "head": "head", "머리": "head",
    "foot": "foot", "꼬리": "foot", "tick": "tick", "틱": "tick", "config": "config", "설정": "config",
    "note": "note", "메모": "note", "주": "note", "fixed": "fixed", "고침": "fixed", "analog": "analog",
    "아날로그": "analog", "trace": "trace", "트레이스": "trace", "csv": "csv", "from": "from", "x": "x", "y": "y",
    "style": "style", "모양": "style", "interp": "interp", "보간": "interp", "measure": "measure", "측정": "measure",
    "cursor": "cursor", "커서": "cursor", "range": "range", "범위": "range", "yrange": "yrange", "height": "height",
    "높이": "height", "width": "width", "너비": "width",
}
ANALOG_KEYS = frozenset({"analog", "trace", "csv", "from", "x", "y", "style", "interp", "measure", "cursor", "range",
                         "yrange", "height", "width"})
_QUOTED = re.compile(r'^"((?:[^"\\]|\\.)*)"\s*:\s*(.*)$')
_TRACE = re.compile(r"^(trace|트레이스)\s+(.+?)\s*:\s*(.*)$", re.IGNORECASE)
_KEYLINE = re.compile(r"^([^\s:\"\[][^:]*?)\s*:\s*(.*)$")
_PAIRS = re.compile(r"^[\s\d.eE+\-_/]+$")
_RAIL = re.compile(r"^(tick|tock|틱)\s+(-?\d+)(?:\s+every\s+(\d+))?$", re.IGNORECASE)
_SHAPE = re.compile(r"^(<?)([-~|+]+)(>?)$")
SHAPES = ("-", "~", "-~", "~-", "-|", "|-", "-|-", "+")


@dataclass
class _Raw:
    title: str = ""
    items: list = field(default_factory=list)
    edges: list = field(default_factory=list)       # (line, text)
    marks: list = field(default_factory=list)       # (line, text)
    spans: list = field(default_factory=list)       # (line, text)
    head: Rail = Rail()
    foot: Rail = Rail()
    config: dict = field(default_factory=dict)
    tick: str = ""
    notes: list = field(default_factory=list)       # structural notes
    fixed: list = field(default_factory=list)       # char-level notes already mended in the text
    user: list = field(default_factory=list)
    analog: list = field(default_factory=list)      # (line, key, rest, block)
    skipped: list = field(default_factory=list)
    unknown: list = field(default_factory=list)


def _rail(text: str) -> Rail:
    left, bar, right = text.partition("|")
    found = _RAIL.fullmatch(left.strip())
    if found:
        kind = found[1].lower()
        value = int(found[2])
        every = max(1, min(64, int(found[3]))) if found[3] else 1
        return Rail(_clip(right, LIMITS["head"]) if bar else "", value if kind != "tock" else None,
                    value if kind == "tock" else None, every)
    return Rail(_clip(text, LIMITS["head"]))


def _config_of(text: str, raw: _Raw, line: int):
    for part in re.split(r"[,;]", text):
        part = part.strip()
        if not part:
            continue
        found = re.fullmatch(r"([A-Za-z가-힣]+)\s*[= ]\s*(.+)", part)
        if not found:
            raw.notes.append(f"{line}번째 줄: 설정 '{part}'를 읽지 못했습니다")
            continue
        key, value = found[1].lower(), found[2].strip()
        if key == "hscale":
            n = _num(value)
            raw.config["hscale"] = max(1, min(8, int(n))) if n else 1
        elif key == "pitch":
            n = _num(value)
            if n:
                p = max(16, min(64, int(n)))
                raw.config["pitch"] = p + (p % 2)
        elif key == "wrap":
            n = _num(value)
            raw.config["wrap"] = 0 if value.lower() in ("off", "끔") else (max(1, int(n)) if n else 0)
        elif key == "grid":
            raw.config["grid"] = 0 if value.lower() in ("off", "끔", "0") else 1
        elif key == "lane":
            n = _num(value)
            if n:
                v = max(24, min(48, int(n)))
                raw.config["lane"] = v + (v % 2)
        elif key == "names":
            n = _num(value)
            if n:
                raw.config["names"] = max(48, min(240, int(n)))
        elif key == "skin":
            continue
        else:
            raw.notes.append(f"{line}번째 줄: 알 수 없는 설정 '{key}'를 건너뛰었습니다")


def _attrs(rest: str, line: int, raw: _Raw) -> tuple[dict, str, tuple]:
    """(attributes, labels text, split data) from what follows the wave token."""
    attrs: dict = {}
    labels = ""
    for found in re.finditer(r"\S+", rest):
        token = found[0]
        if token.startswith("|"):
            labels = rest[found.start() + 1:].strip()
            break
        m = re.fullmatch(r"(period|phase|node|주기|위상|지점)=(.*)", token, re.IGNORECASE)
        if m:
            attrs[{"주기": "period", "위상": "phase", "지점": "node"}.get(m[1].lower(), m[1].lower())] = m[2]
        else:
            raw.notes.append(f"{line}번째 줄: 알 수 없는 항목 '{_clip(token, 20)}'를 건너뛰었습니다")
    data = tuple(_clip(x, LIMITS["label"]) for x in (re.split(r"\s*,\s*", labels) if "," in labels else labels.split()) if x)
    return attrs, labels, data


def _lane_of(name: str, rest: str, line: int, raw: _Raw, number: int) -> Lane:
    rest = rest.strip()
    token, _, tail = rest.partition(" ")
    attrs, _, data = _attrs(tail, line, raw)
    wave = expand_repeats(token, raw.notes)
    return _make_lane(name, wave, data, attrs.get("node", ""), attrs.get("period"), attrs.get("phase"), raw, number, line)


def _make_lane(name, wave, data, node, period, phase, raw: _Raw, number: int, line: int) -> Lane:
    name = _clip(name, LIMITS["name"]) or f"신호 {number}"
    p = _num(period, 1.0) if period not in (None, "") else 1.0
    if p <= 0 or p > 64:
        raw.notes.append(f"{name}: period {period}는 1로 바꿨습니다")
        p = 1.0
    ph = _num(phase, 0.0) if phase not in (None, "") else 0.0
    if phase not in (None, "") and _num(phase) is None:
        raw.notes.append(f"{name}: phase {phase}는 0으로 바꿨습니다")
    wave, notes = mend_wave(name, wave)
    raw.fixed.extend(notes)
    node = "".join(c for c in str(node) if c.isalpha() or c in ".")[:LIMITS["ticks"]] if node else ""
    return Lane(name, wave, tuple(data), node, float(p), float(ph))


def _read_dsl(text: str, raw: _Raw) -> None:
    lines = text.split("\n")
    stack: list = raw.items            # where lanes go: the top level or the open group's list
    group: list | None = None
    lane_no = 0
    i = 0
    while i < len(lines):
        number = i + 1
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#") or line.startswith("%%"):
            continue
        if re.fullmatch(r"-{3,}", line):
            stack.append(None)
            continue
        found = re.fullmatch(r"\[([^\]]*)\]", line)
        if found:
            name = found[1].strip()
            if name in ("", "/"):
                stack = raw.items
                group = None
            else:
                group = [_clip(name, LIMITS["name"])]
                raw.items.append(group)
                stack = group
            continue
        if re.fullmatch(r"end", line, re.IGNORECASE):
            continue
        found = _QUOTED.match(line)
        if found:
            lane_no += 1
            stack.append(_lane_of(found[1].replace('\\"', '"'), found[2], number, raw, lane_no))
            continue
        found = _TRACE.match(line)
        if found:
            block = []
            while i < len(lines) and lines[i].strip() and _PAIRS.match(lines[i]) and "/" in lines[i]:
                block.append(lines[i])
                i += 1
            raw.analog.append((number, "trace", f"{found[2]}: {found[3]}", tuple(block)))
            continue
        found = _KEYLINE.match(line)
        if not found:
            raw.skipped.append(number)
            continue
        key, rest = found[1].strip(), found[2].strip()
        canon = KEYS.get(key.lower()) if " " not in key else None
        if canon is None:
            lane_no += 1
            stack.append(_lane_of(key, rest, number, raw, lane_no))
            continue
        if canon == "title":
            raw.title = _clip(rest, LIMITS["title"])
        elif canon == "edge":
            raw.edges.append((number, rest))
        elif canon == "marker":
            raw.marks.append((number, rest))
        elif canon == "span":
            raw.spans.append((number, rest))
        elif canon == "head":
            raw.head = _rail(rest)
        elif canon == "foot":
            raw.foot = _rail(rest)
        elif canon == "tick":
            raw.tick = rest
        elif canon == "config":
            _config_of(rest, raw, number)
        elif canon == "note":
            if rest:
                raw.user.append(_clip(rest, LIMITS["note"]))
        elif canon == "fixed":
            if rest:
                raw.fixed.append(_clip(rest, 300))
        else:
            block: list = []
            if canon == "csv":
                while i < len(lines):
                    row = lines[i]
                    i += 1
                    if row.strip().lower() == "end":
                        break
                    block.append(row)
            raw.analog.append((number, canon, rest, tuple(block)))


# --- reading: WaveDrom JSON -------------------------------------------------------------------------------------

def _text_of(value) -> str:
    """A string, or the text of a JsonML tree (`['tspan', {…}, 'text']`)."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _label(value)
    if isinstance(value, list):
        rest = value[1:] if value and isinstance(value[0], str) and len(value) > 1 and not value[0].strip().count(" ") \
            and re.fullmatch(r"[A-Za-z][\w:-]*", value[0]) else value
        return "".join(_text_of(v) for v in rest if not isinstance(v, dict))
    return ""


def _json_items(signal, raw: _Raw, depth: int, counter: list) -> list:
    out: list = []
    if depth > LIMITS["depth"]:
        raw.notes.append("묶음이 너무 깊어 일부를 건너뛰었습니다")
        return out
    for entry in signal:
        if isinstance(entry, dict):
            if not entry:
                out.append(None)
                continue
            counter[0] += 1
            data = entry.get("data")
            if isinstance(data, str):
                data = data.split()
            elif not isinstance(data, list):
                data = []
            wave = entry.get("wave", "")
            out.append(_make_lane(_text_of(entry.get("name", "")), _text_of(wave) if not isinstance(wave, str) else wave,
                                  tuple(_label(d) for d in data if not isinstance(d, (dict, list))),
                                  _text_of(entry.get("node", "")), entry.get("period"), entry.get("phase"), raw,
                                  counter[0], 0))
        elif isinstance(entry, list):
            if entry and isinstance(entry[0], (str, int, float)):
                name, body = _clip(_text_of(entry[0]), LIMITS["name"]), entry[1:]
            else:
                name, body = "", entry
            out.append([name] + _json_items(body, raw, depth + 1, counter))
        elif isinstance(entry, str) and entry:
            raw.notes.append(f"신호 목록의 '{_clip(entry, 20)}'는 신호가 아니어서 건너뛰었습니다")
    return out


def _read_json(text: str, raw: _Raw) -> None:
    value, err = read_json5(text)
    if isinstance(value, list):
        value = {"signal": value}
    if not isinstance(value, dict):
        raise DiagramError(err[0] if err else 1, f"파형 코드를 읽지 못했습니다: {err[1] if err else '{ signal: [...] } 모양이 아닙니다'}")
    if "assign" in value or "reg" in value:
        raise DiagramError(1, "이 종류(논리 회로·레지스터 그림)는 아직 그리지 못합니다.", "unsupported")
    signal = value.get("signal")
    if err:
        if not isinstance(signal, list) or not signal:
            raise DiagramError(err[0], f"파형 코드를 읽지 못했습니다: {err[1]}")
        raw.notes.append(f"{err[0]}번째 줄을 읽지 못해 그 앞까지만 그렸습니다: {err[1]}")
    if isinstance(signal, list):
        raw.items.extend(_json_items(signal, raw, 1, [0]))
    elif "signal" in value:
        raw.notes.append("signal 이 목록이 아니어서 건너뛰었습니다")
    edge = value.get("edge")
    if isinstance(edge, list):
        raw.edges.extend((0, _text_of(e)) for e in edge if isinstance(e, (str, list)))
    for key in ("head", "foot"):
        part = value.get(key)
        if isinstance(part, dict):
            rail = Rail(_clip(_text_of(part.get("text", "")), LIMITS["head"]),
                        part["tick"] if isinstance(part.get("tick"), int) and not isinstance(part.get("tick"), bool) else None,
                        part["tock"] if isinstance(part.get("tock"), int) and not isinstance(part.get("tock"), bool) else None,
                        part["every"] if isinstance(part.get("every"), int) and 1 <= part["every"] <= 64 else 1)
            setattr(raw, key, rail)
    config = value.get("config")
    if isinstance(config, dict) and isinstance(config.get("hscale"), (int, float)):
        raw.config["hscale"] = max(1, min(8, int(config["hscale"])))
    if isinstance(value.get("title"), str):
        raw.title = _clip(value["title"], LIMITS["title"])
    other = [k for k in value if k not in ("signal", "edge", "head", "foot", "config", "title")]
    if other:
        raw.notes.append(f"알 수 없는 항목을 건너뛰었습니다: {', '.join(_clip(k, 20) for k in other[:6])}")


_LEAD = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.DOTALL)


def _is_json(text: str) -> bool:
    s = text[_LEAD.match(text).end():]
    if s[:1] == "{":
        return True
    return bool(re.match(r"\[\s*(?:[{\"'\[]|\])", s)) and not re.match(r"\[\s*\]", s)


# --- from raw to the model -------------------------------------------------------------------------------------

def _to_groups(items: list) -> tuple:
    out = []
    for item in items:
        if isinstance(item, list):
            out.append(Group(item[0], _to_groups(item[1:])))
        else:
            out.append(item)
    return tuple(out)


def lanes_of(items) -> list[Lane]:
    out: list[Lane] = []
    for item in items:
        if isinstance(item, Lane):
            out.append(item)
        elif isinstance(item, Group):
            out.extend(lanes_of(item.items))
    return out


def figure_ticks(model_or_lanes) -> int:
    lanes = model_or_lanes if isinstance(model_or_lanes, list) else lanes_of(model_or_lanes.items)
    return max([lane_ticks(l) for l in lanes] or [0])


def _node_letters(lane: Lane):
    for i, c in enumerate(lane.node):
        if c.isalpha():
            yield i, c


def _edge_of(text: str, line: int, nodes: dict, notes: list) -> Edge | None:
    m = re.fullmatch(r"\s*([A-Za-z])\s*(<?[-~|+]+>?)\s*([A-Za-z])(?:\s+(.*))?", text, re.DOTALL)
    if not m:
        notes.append(f"화살표 '{_clip(text, 24)}'를 읽지 못해 뺐습니다")
        return None
    a, shape, b, label = m[1], m[2], m[3], _clip(m[4] or "", 80)
    for letter in (a, b):
        if letter not in nodes:
            notes.append(f"화살표 {a}{shape}{b}: {letter} 지점이 없어 뺐습니다")
            return None
    parts = _SHAPE.fullmatch(shape)
    if parts and parts[2] in SHAPES:
        return Edge(a, b, shape, label)
    notes.append(f"화살표 {a}{shape}{b}: 모양을 몰라 직선으로 그렸습니다")
    return Edge(a, b, f"{parts[1] if parts else ''}-{parts[3] if parts else ''}", label)


def _finish(raw: _Raw, text_len: int = 0) -> Model:
    notes: list[str] = []
    items = _to_groups(raw.items)
    lanes = lanes_of(items)
    if len(lanes) > LIMITS["lanes"]:
        raise DiagramError(0, f"신호는 {LIMITS['lanes']}개까지입니다.", "too_big")
    ticks = figure_ticks(lanes)
    if ticks > LIMITS["ticks"]:
        raise DiagramError(0, f"칸은 {LIMITS['ticks']}개까지입니다.", "too_big")
    if len(lanes) * ticks > LIMITS["cells"]:
        raise DiagramError(0, f"신호 수 × 칸 수는 {LIMITS['cells']:,}까지입니다.", "too_big")

    def depth_of(its, d=1):
        return max([d] + [depth_of(i.items, d + 1) for i in its if isinstance(i, Group)])
    if depth_of(items) - 1 > LIMITS["depth"]:
        raise DiagramError(0, f"묶음은 {LIMITS['depth']}단계까지입니다.", "too_big")
    lengths = {l.name: lane_ticks(l) for l in lanes
               if lane_ticks(l) and abs(len(l.wave) * l.period - max(l.phase, 0.0) - ticks) >= 1}
    if lengths:
        shown = ", ".join(f"{n}({v}→{ticks})" for n, v in list(lengths.items())[:6])
        notes.append(f"길이가 달라 맞췄습니다: {shown}")
    for lane in lanes:
        cells = sum(1 for c in lane.wave if c in "=23456789")
        if len(lane.data) > cells:
            notes.append(f"{lane.name}: 라벨이 {len(lane.data) - cells}개 남았습니다")
    if raw.notes:
        notes.extend(raw.notes)
    # nodes
    nodes: dict[str, tuple] = {}
    for li, lane in enumerate(lanes):
        for i, c in _node_letters(lane):
            if c in nodes:
                notes.append(f"지점 {c}: 두 번 쓰여 처음 것만 씁니다")
            else:
                nodes[c] = (li, i)
    edges = []
    for line, text in raw.edges[:LIMITS["edges"]]:
        edge = _edge_of(text, line, nodes, notes)
        if edge:
            edges.append(edge)
    if len(raw.edges) > LIMITS["edges"]:
        notes.append(f"화살표는 {LIMITS['edges']}개까지 그립니다")
    tick_time = None
    if raw.tick:
        tick_time = quantity(raw.tick)
        if tick_time is None or tick_time <= 0:
            notes.append(f"tick: {_clip(raw.tick, 20)}는 시간이 아니라 무시했습니다")
            tick_time = None
    marks = []
    for line, text in raw.marks[:LIMITS["markers"]]:
        first, _, label = text.strip().partition(" ")
        at = _num(first)
        if at is None and first:
            q = quantity(first)
            if q is not None and tick_time:
                at = q / tick_time
        if at is None:
            notes.append(f"marker {_clip(first, 12)}: 위치를 읽지 못해 뺐습니다")
            continue
        if ticks and (at < 0 or at > ticks):
            notes.append(f"marker {_clip(first, 12)}: 범위를 벗어나 뺐습니다")
            continue
        marks.append(Mark(float(at), _clip(label, LIMITS["label"])))
    spans = []
    for line, text in raw.spans[:LIMITS["spans"]]:
        m = re.fullmatch(r"\s*([A-Za-z]|[-\d.]+[A-Za-zµμ]*)\s*-\s*([A-Za-z]|[-\d.]+[A-Za-zµμ]*)(?:\s+@(\S+))?(?:\s+(.*))?", text)
        if not m:
            notes.append(f"span '{_clip(text, 20)}'를 읽지 못해 뺐습니다")
            continue
        ends = []
        for token in (m[1], m[2]):
            if len(token) == 1 and token.isalpha():
                if token not in nodes:
                    notes.append(f"span {m[1]}-{m[2]}: {token} 지점이 없어 뺐습니다")
                    ends = []
                    break
                ends.append(token)
            else:
                v = _num(token)
                if v is None and tick_time:
                    q = quantity(token)
                    v = q / tick_time if q is not None else None
                if v is None:
                    notes.append(f"span {m[1]}-{m[2]}: 위치를 읽지 못해 뺐습니다")
                    ends = []
                    break
                if ticks and (v < 0 or v > ticks):
                    notes.append(f"span {m[1]}-{m[2]}: 범위를 벗어나 끝으로 옮겼습니다")
                    v = max(0.0, min(float(ticks), v))
                ends.append(float(v))
        if len(ends) == 2:
            lane = m[3]
            if lane and not any(l.name == lane for l in lanes):
                notes.append(f"span {m[1]}-{m[2]}: 신호 {_clip(lane, 12)}가 없어 위쪽 줄에 그렸습니다")
                lane = None
            spans.append(Span(ends[0], ends[1], lane, _clip(m[4] or "", LIMITS["label"])))
    for number in raw.skipped[:6]:
        notes.append(f"{number}번째 줄을 읽지 못해 건너뛰었습니다")
    if len(raw.skipped) > 6:
        notes.append(f"읽지 못한 줄이 {len(raw.skipped) - 6}개 더 있습니다")
    analog = ()
    if raw.analog:
        analog, more = _analog_of(raw.analog)
        notes.extend(more)
    if not lanes and not analog and not raw.title:
        raise DiagramError(1, "그릴 신호가 없습니다.", "empty")
    if not lanes and not analog:
        raise DiagramError(1, "그릴 신호가 없습니다.", "empty")
    notes = [*notes, *raw.fixed]
    config = tuple(sorted(raw.config.items()))
    return Model(raw.title, items, tuple(edges), tuple(marks), tuple(spans), raw.head, raw.foot, config, tick_time,
                 tuple(analog), tuple(notes), tuple(raw.user[:LIMITS["note_lines"]]))


def _analog_of(statements: list) -> tuple[tuple, list[str]]:
    try:
        from . import wave_analog
        reader = wave_analog.parse_lines
    except (ImportError, AttributeError):
        return (RawAnalog(tuple(statements)),), []
    specs, notes = reader(statements)
    return tuple(specs), list(notes)


def parse(source: str) -> Model:
    """The model of a fence body (tolerant). DiagramError only for: too big, nothing to draw, unsupported."""
    text = str(source or "").replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_SOURCE:
        raise DiagramError(0, f"파형 코드는 {MAX_SOURCE:,}자까지입니다.", "too_big")
    text = text.replace("\u00a0", " ").replace("﻿", "")
    raw = _Raw()
    if _is_json(text):
        _read_json(text, raw)
    else:
        _read_dsl(text, raw)
    return _finish(raw)


def repair(source: str) -> tuple[str, list[str]]:
    """The source with the text-level mends applied (wave characters), and the notes; idempotent. The mends
    are also written as `fixed:` lines so that the mended source draws the same notes as the original.
    A JSON body is returned as it is (`parse` mends it when it draws)."""
    text = str(source or "").replace("\r\n", "\n").replace("\r", "\n")
    if _is_json(text):
        try:
            return text, list(parse(text).notes)
        except DiagramError:
            return text, []
    notes: list[str] = []
    out: list[str] = []
    lines = text.split("\n")
    i = 0
    lane_no = 0
    while i < len(lines):
        raw_line = lines[i]
        i += 1
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("%%") or re.fullmatch(r"-{3,}|\[[^\]]*\]|end", line, re.I):
            out.append(raw_line)
            continue
        tmp = _Raw()
        m = _QUOTED.match(line)
        name, rest = (m[1], m[2]) if m else (None, None)
        if name is None and not _TRACE.match(line):
            k = _KEYLINE.match(line)
            if k and " " not in k[1].strip() and KEYS.get(k[1].strip().lower()):
                canon = KEYS[k[1].strip().lower()]
                out.append(raw_line)
                if canon == "csv":   # a block is not ours to touch
                    while i < len(lines):
                        out.append(lines[i])
                        i += 1
                        if lines[i - 1].strip().lower() == "end":
                            break
                continue
            if k:
                name, rest = k[1].strip(), k[2].strip()
        if name is None:
            out.append(raw_line)
            continue
        token, _, tail = rest.strip().partition(" ")
        fresh = _Raw()
        lane_no += 1
        lane = _lane_of(name, rest, 0, fresh, lane_no)
        notes.extend(fresh.fixed)
        original = expand_repeats(token)
        if lane.wave != original:
            at = raw_line.index(token) if token in raw_line else -1
            if at >= 0:
                raw_line = raw_line[:at] + lane.wave + raw_line[at + len(token):]
        out.append(raw_line)
    if notes:
        have = {l.strip()[l.strip().index(":") + 1:].strip() for l in out if re.match(r"\s*(fixed|고침)\s*:", l, re.I)}
        for note in notes:
            if note not in have:
                out.append(f"fixed: {note}")
    return "\n".join(out), notes


# --- WaveDrom JSON ---------------------------------------------------------------------------------------------

def _lane_json(lane: Lane) -> dict:
    out: dict = {"name": lane.name, "wave": lane.wave}
    if lane.data:
        out["data"] = list(lane.data)
    if lane.node:
        out["node"] = lane.node
    if lane.period != 1.0:
        out["period"] = _int_or_float(lane.period)
    if lane.phase != 0.0:
        out["phase"] = _int_or_float(lane.phase)
    return out


def _items_json(items) -> list:
    out: list = []
    for item in items:
        if item is None:
            out.append({})
        elif isinstance(item, Group):
            out.append([item.name, *_items_json(item.items)])
        else:
            out.append(_lane_json(item))
    return out


def _rail_json(rail: Rail) -> dict:
    out: dict = {}
    if rail.text:
        out["text"] = rail.text
    if rail.tick is not None:
        out["tick"] = rail.tick
    if rail.tock is not None:
        out["tock"] = rail.tock
    if rail.every != 1:
        out["every"] = rail.every
    return out


def to_wavedrom(model: Model) -> str:
    """Strict JSON of what WaveDrom holds (`model.core()`); "{}" when there is no digital lane."""
    core = model.core()
    if not lanes_of(core.items):
        return "{}"
    doc: dict = {"signal": _items_json(core.items)}
    if core.edges:
        doc["edge"] = [f"{e.a}{e.shape}{e.b}" + (f" {e.label}" if e.label else "") for e in core.edges]
    for key in ("head", "foot"):
        part = _rail_json(getattr(core, key))
        if part:
            doc[key] = part
    hscale = core.setting("hscale")
    if hscale and hscale != 1:
        doc["config"] = {"hscale": hscale}
    return json.dumps(doc, indent=2, ensure_ascii=False)


# --- the geometry of one lane ----------------------------------------------------------------------------------

CLOCKS = frozenset("pnPN")
CLOCK_FAMILY = frozenset("pnPNhlHL")
SOLO_SLOPED = frozenset("01zud")
HI_STATES = frozenset("1huH")
LO_STATES = frozenset("0ldL")
BUS_CHARS = frozenset("=23456789")
STYLE = {"z": "sig-z", "u": "sig-pu", "d": "sig-pu"}


class Cell:
    __slots__ = ("i0", "i1", "kind", "state", "label", "gaps", "xa", "xb")

    def __init__(self, i0, i1, kind, state, label=""):
        self.i0, self.i1, self.kind, self.state, self.label, self.gaps = i0, i1, kind, state, label, []
        self.xa = self.xb = 0.0


def cells_of(wave: str, data: tuple) -> list[Cell]:
    """The cells of a (mended, padded) wave: levels, clock cycles, bus and x cells; `.` extends, `|` extends
    with a gap mark."""
    out: list[Cell] = []
    labels = iter(data)
    for i, c in enumerate(wave):
        last = out[-1] if out else None
        if c in ".|":
            if last is None:
                last = Cell(i, i + 1, "x", "x")
                out.append(last)
            elif last.kind == "clk":
                last = Cell(i, i + 1, "clk", last.state)
                out.append(last)
            else:
                last.i1 = i + 1
            if c == "|":
                last.gaps.append(i)
            continue
        if c in CLOCKS:
            out.append(Cell(i, i + 1, "clk", c))
        elif c in BUS_CHARS:
            out.append(Cell(i, i + 1, "bus", c, next(labels, "")))
        elif c == "x":
            if last is not None and last.kind == "x":
                last.i1 = i + 1
            else:
                out.append(Cell(i, i + 1, "x", "x"))
        else:
            if last is not None and last.kind == "lvl" and last.state == c:
                last.i1 = i + 1
            else:
                out.append(Cell(i, i + 1, "lvl", c))
    return out


def rail_y(state: str, hi: float, lo: float, mid: float) -> float:
    return hi if state in HI_STATES else lo if state in LO_STATES else mid


def start_y(cell: Cell, hi, lo, mid) -> float:
    if cell.kind == "clk":
        return lo if cell.state in "pP" else hi
    return rail_y(cell.state, hi, lo, mid)


def end_y(cell: Cell, hi, lo, mid) -> float:
    return start_y(cell, hi, lo, mid)   # a cycle starts and ends on the same level


def slope_of(a: Cell, b: Cell) -> int:
    """The half width of a sloped transition between two cells (3 px, less between very short cells)."""
    m = min(a.xb - a.xa, b.xb - b.xa)
    return SLOPE if m >= 8 else max(0, int((m - 2) // 2))


def is_vertical(a: Cell, b: Cell) -> bool:
    return a.kind == "clk" or b.kind == "clk" or a.state in CLOCK_FAMILY or b.state in CLOCK_FAMILY


def tidy(points: list) -> list:
    """No repeated points, no collinear middles on flat or upright runs, no there-and-back spikes."""
    out: list = []
    for p in points:
        if out and out[-1] == p:
            continue
        if len(out) >= 2 and out[-2] == p:   # a spike: drop the point it went to
            out.pop()
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (a[1] == b[1] == p[1] and (a[0] <= b[0] <= p[0] or a[0] >= b[0] >= p[0])) or \
               (a[0] == b[0] == p[0] and (a[1] <= b[1] <= p[1] or a[1] >= b[1] >= p[1])):
                out[-1] = p
                continue
        out.append(p)
    return out


def clip_line(points: list, lo: float, hi: float) -> list:
    """An x-monotone polyline clipped to lo <= x < hi (the cut ends are interpolated)."""
    if points[0][0] >= lo and points[-1][0] <= hi and not (points[-1][0] == hi and points[-2][0] == hi):
        return points
    out: list = []
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        if ax == bx:
            if lo <= ax < hi:
                out += [(ax, ay), (bx, by)]
            continue
        if bx < lo or ax > hi:
            continue
        x1, y1, x2, y2 = ax, ay, bx, by
        if x1 < lo:
            y1 = ay + (by - ay) * (lo - ax) / (bx - ax)
            x1 = lo
        if x2 > hi:
            y2 = ay + (by - ay) * (hi - ax) / (bx - ax)
            x2 = hi
        if x1 == x2:
            continue
        out += [(x1, sx(y1) if y1 != ay and y1 != by else y1), (x2, sx(y2) if y2 != ay and y2 != by else y2)]
    return tidy(out)


def lane_strokes(cells: list[Cell], k0: int, k1: int, hi: float, lo: float, mid: float):
    """Level and clock lines of cells k0..k1 (global x) as runs [(look, points)], and the arrowheads
    [(x, up)]. Each run is one polyline of one line style."""
    runs: list = []
    arrows: list = []
    pen = None

    def go(style, x, y):
        nonlocal pen
        if pen is None:
            pen = (x, y)
            return
        if (x, y) == pen:
            return
        if runs and runs[-1][0] == style and runs[-1][1][-1] == pen:
            runs[-1][1].append((x, y))
        else:
            runs.append([style, [pen, (x, y)]])
        pen = (x, y)

    for k in range(k0, k1 + 1):
        c = cells[k]
        prev = cells[k - 1] if k > 0 else None
        nxt = cells[k + 1] if k + 1 < len(cells) else None
        if c.kind in ("bus", "x"):
            pen = None
            continue
        s_y = start_y(c, hi, lo, mid)
        if pen is None:
            if prev is not None and prev.kind in ("bus", "x"):
                s = slope_of(prev, c) if c.state in SOLO_SLOPED and c.kind == "lvl" else 0
                pen = (c.xa + s, s_y)
            else:
                pen = (c.xa, s_y)
        style = STYLE.get(c.state, "sig")
        if c.kind == "clk":
            xm = sx((c.xa + c.xb) / 2)
            other = hi if c.state in "pP" else lo
            go(style, c.xa, s_y)
            go(style, c.xa, other)
            go(style, xm, other)
            go(style, xm, s_y)
            go(style, c.xb, s_y)
            if c.state in "PN":
                arrows.append((c.xa, c.state == "P"))
        else:
            if c.state in "HL" and prev is not None and prev.kind in ("lvl", "clk"):
                if end_y(prev, hi, lo, mid) != s_y:
                    arrows.append((c.xa, c.state == "H"))
            x_end = c.xb
            if nxt is not None:
                if nxt.kind in ("bus", "x"):
                    x_end = c.xb - slope_of(c, nxt) if c.state in SOLO_SLOPED else c.xb
                elif not is_vertical(c, nxt) and rail_y(nxt.state, hi, lo, mid) != s_y:
                    x_end = c.xb - slope_of(c, nxt)
            go(style, x_end, s_y)
        if nxt is None:
            continue
        if nxt.kind in ("bus", "x"):
            pen = None
            continue
        ys = start_y(nxt, hi, lo, mid)
        if ys == s_y:
            continue
        link = "sig" if (STYLE.get(c.state) is None or STYLE.get(nxt.state) is None) else STYLE[nxt.state]
        if is_vertical(c, nxt):
            go(link, c.xb, ys)
        else:
            s = slope_of(c, nxt)
            go(link, c.xb + s, ys)
    out = [(style, tidy(pts)) for style, pts in runs]
    return [r for r in out if len(r[1]) >= 2], arrows


# --- the figure --------------------------------------------------------------------------------------------------

def _box(x, y, words, look, anchor="start") -> Box:
    w = measure(words, look)
    size = wave_base.LOOKS[look]["size"]
    left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
    return Box(left, y - size * .8, left + w, y + size * .25, words, look)


def _hit(a, b, pad=0) -> bool:
    return a[0] < b[2] + pad and a[2] > b[0] - pad and a[1] < b[3] + pad and a[3] > b[1] - pad


def _fmt_time(seconds: float) -> str:
    if seconds == 0:
        return "0 s"
    for scale, prefix in ((1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f")):
        if abs(seconds) >= scale * .9995:
            v = seconds / scale
            return f"{v:.3g} {prefix}s"
    return f"{seconds:.3g} s"


class _Entry(NamedTuple):
    kind: str          # "lane" | "group" | "space"
    lane: object       # Lane, group name, or None
    depth: int
    index: int         # lane index (kind lane), group id (kind group)


def _flatten(items, depth, out: list, groups: list) -> None:
    for item in items:
        if item is None:
            out.append(_Entry("space", None, depth, -1))
        elif isinstance(item, Group):
            gid = len(groups)
            groups.append({"name": item.name, "depth": depth, "first": len(out), "last": len(out)})
            out.append(_Entry("group", item.name, depth, gid))
            _flatten(item.items, depth + 1, out, groups)
            groups[gid]["last"] = len(out) - 1
        else:
            out.append(_Entry("lane", item, depth, sum(1 for e in out if e.kind == "lane")))


class _Fig:
    def __init__(self, model: Model, data=None, hatch: int = 6, grid_every: int = 1, extra: dict | None = None):
        self.hatch, self.grid_every = hatch, grid_every
        self.extra = dict(extra or {})      # lane index -> px of headroom above it for a label that found no free spot
        self.failed: set = set()
        self.m = model
        self.data = data
        self.canvas = wave_base.Canvas()
        self.layout = Layout()
        self.boxes: list[Box] = []
        self.ink: list = []
        self.edges_here = False
        self.notes: list[str] = list(model.notes)
        self.extra_notes: list[str] = []
        if hatch != 6:
            self.extra_notes.append("그림이 커서 x 칸의 빗금을 " + ("줄였습니다." if hatch else "생략했습니다."))
        if grid_every != 1:
            self.extra_notes.append(f"그림이 커서 칸 선을 {grid_every}칸마다 그렸습니다.")

    # -- text --
    def say(self, x, y, words, look, anchor="start", tip=None):
        if words or tip:
            self.canvas.text(x, y, words, look, anchor, tip)
            if words:
                self.boxes.append(_box(x, y, words, look, anchor))

    # -- the build --
    def build(self) -> None:
        m = self.m
        L = self.layout
        lanes = lanes_of(m.items)
        T = figure_ticks(lanes)
        analog = [a for a in m.analog]
        hscale = m.setting("hscale", 1)
        P = min(256, m.setting("pitch", 32) * hscale)
        lane_h = m.setting("lane", LANE_H)
        self.lane_h = lane_h
        self.P, self.T = P, T
        entries: list[_Entry] = []
        groups: list = []
        _flatten(m.items, 0, entries, groups)
        maxdepth = max([g["depth"] + 1 for g in groups] or [0])
        indent = 10 * maxdepth
        name_w = 0
        for lane in lanes:
            name_w = max(name_w, measure(lane.name, "name") + 2)
        name_w = int(math.ceil(max(48, min(m.setting("names", 180), name_w))))
        self.name_w = name_w
        # wrap
        wrap = m.setting("wrap", None)
        every = max(2, m.head.every)
        if T == 0:
            cols = 0
        elif wrap:
            cols = min(wrap, T)
        elif wrap == 0:
            cols = T
            if T * P > 16000:
                raise DiagramError(0, "줄바꿈을 끄면 그릴 수 있는 폭(16 000px)을 넘습니다.", "too_big")
        elif T * P > 1040:
            cols = max(1, 1040 // P)
            cols = max(every, cols // every * every) if cols >= every else cols
            cols = min(cols, T)
        else:
            cols = T
        rows = math.ceil(T / cols) if cols else 0
        self.cols, self.rows_n = cols, rows
        # the gutter: analog lanes may ask for more
        x0 = PADL + indent + name_w + 10 + .5
        mod = self._analog_module()
        if analog and mod is None:
            mod = False
        self.mod = mod
        self.indent = indent
        gutter_now = x0 - .5
        analog_layout = None
        self.right = PADR
        plot_w_analog = 0
        if analog and mod:
            if T:
                plot_w_analog = cols * P if rows == 1 else 1040
                if rows > 1:
                    self.extra_notes.append("줄이 나뉜 파형이라 아날로그 파형의 시간축은 따로 그렸습니다.")
            else:
                plot_w_analog = max([getattr(a, "width", 0) for a in analog] + [0]) or 720
                plot_w_analog = max(320, min(1040, plot_w_analog))
        self.analog_specs = analog
        if analog and mod and not T:
            probe = self._analog_build(analog, gutter_now + .5, plot_w_analog, 0, mod)
            if probe is not None:
                self.right = max(PADR, getattr(probe, "right", 0))
            if probe is not None and probe.gutter + PADL > x0 - .5:
                x0 = float(PADL + probe.gutter) + .5
            name_w = max(name_w, int(x0 - .5 - PADL - indent - 10))
            self.name_w = name_w
        elif analog and mod and T:
            probe = self._analog_build(analog, x0, plot_w_analog, 0, mod)
            if probe is not None:
                self.right = max(PADR, getattr(probe, "right", 0))
            if probe is not None and probe.gutter > x0 - .5:
                extra = int(math.ceil(probe.gutter - (x0 - .5)))
                x0 += extra
                name_w += extra
                self.name_w = name_w
        gutter = int(x0 - .5)
        plot_w = (cols * P) if T else plot_w_analog or 0
        title_w = int(math.ceil(measure(m.title, "title"))) + PADL + PADR if m.title else 0
        width = max(MIN_W, gutter + plot_w + (self.right if analog else PADR), min(title_w, 720))
        if T == 0 and not analog:
            raise DiagramError(1, "그릴 신호가 없습니다.", "empty")
        self.x0, self.W = x0, width
        L.x0, L.pitch, L.ticks, L.gutter, L.cols, L.width = x0, P, T, gutter, cols, width
        self.entries, self.groups, self.lanes = entries, groups, lanes
        self.lane_pos = {id(e.lane): None for e in entries if e.kind == "lane"}
        # cells and nodes
        self.cells: list[list[Cell]] = []
        self.xs: list[list[float]] = []
        for lane in lanes:
            wave = padded(lane, T)
            cells = cells_of(wave, lane.data)
            xs = [sx(x0 + (i * lane.period - lane.phase) * P) for i in range(len(wave) + 1)]
            for c in cells:
                c.xa, c.xb = xs[c.i0], xs[c.i1]
            self.cells.append(cells)
            self.xs.append(xs)
        self.ends = [[c.xb for c in cells] for cells in self.cells]
        self.starts = [[c.xa for c in cells] for cells in self.cells]
        if any(c.kind == "clk" and int(c.xb - c.xa) % 2 for cells in self.cells for c in cells):
            self.extra_notes.append("클럭 한 칸의 폭이 홀수 픽셀이라 가운데 선을 반올림했습니다.")
        self._nodes()
        self._plan_rows()
        self._draw()

    def _analog_module(self):
        if not self.m.analog:
            return None
        if any(isinstance(a, RawAnalog) for a in self.m.analog):
            return False
        try:
            from . import wave_analog
            return wave_analog if hasattr(wave_analog, "build") else False
        except ImportError:
            return False

    def _analog_build(self, specs, x0, plot_w, top, mod, room_right=None):
        try:
            return mod.build(specs, x0, plot_w, top, self.data, self.m.tick_time, self.T or None, room_right)
        except DiagramError:
            raise
        except Exception as exc:   # noqa: BLE001 - analog lanes never take the digital figure down
            self.extra_notes.append(f"아날로그 파형을 그리지 못했습니다: {_clip(str(exc), 80)}")
            return None

    # -- nodes, edges --
    def _nodes(self) -> None:
        self.nodes: dict[str, tuple] = {}
        for li, lane in enumerate(self.lanes):
            xs = self.xs[li]
            for i, c in _node_letters(lane):
                if c in self.nodes or i >= len(xs) - 1:
                    continue
                tick = i * lane.period - lane.phase
                if tick < -1e-9 or tick > self.T + 1e-9:
                    self.extra_notes.append(f"지점 {c}: 그림 밖에 있어 뺐습니다")
                    continue
                self.nodes[c] = (li, i, tick, xs[i])

    def tick_row(self, t: float) -> int:
        if not self.cols:
            return 0
        return min(self.rows_n - 1, max(0, int(t // self.cols)))

    def span_end(self, v) -> float | None:
        if isinstance(v, str):
            node = self.nodes.get(v)
            return None if node is None else node[2]
        return float(v)

    # -- the vertical plan --
    def _plan_rows(self) -> None:
        m, P, T, cols = self.m, self.P, self.T, self.cols
        y = 12
        self.title_y = None
        if m.title:
            self.title_y = y + 20
            y += 30
        self.head_text_y = None
        if m.head.text:
            self.head_text_y = y + 14
            y += 20
        self.plan: list[dict] = []
        spans = []
        for s in m.spans:
            a, b = self.span_end(s.a), self.span_end(s.b)
            if a is None or b is None:
                continue
            if a > b:
                a, b = b, a
            spans.append((s, a, b))
        self.spans = spans
        lane_owner = {l.name: i for i, l in enumerate(self.lanes)}
        for r in range(max(1, self.rows_n)):
            t0 = r * cols
            t1 = min(T, t0 + cols) if cols else 0
            row = {"r": r, "t0": t0, "t1": t1, "top": y}
            row["tick_y"] = y
            if m.head.tick is not None or m.head.tock is not None:
                y += 16
            last = r == self.rows_n - 1
            inrow = [(s, max(a, t0), min(b, t1), a < t0, b > t1) for s, a, b in spans
                     if cols and ((a < t1 and b > t0) or (a == b and (t0 <= a < t1 or (last and a == t1))))]
            band = [x for x in inrow if x[0].lane is None or x[0].lane not in lane_owner]
            own: dict[int, list] = {}
            for x in inrow:
                if x[0].lane in lane_owner:
                    own.setdefault(lane_owner[x[0].lane], []).append(x)
            # pack the band spans into rows
            placed: list[list] = []
            row["band"] = []
            for s, a, b, ol, orr in band:
                xa, xb = self.x_at(a, t0), self.x_at(b, t0)
                text = self.span_text(s, a, b)
                tw = measure(text, "lbl") if text else 0
                if text and tw > xb - xa - 4:
                    left, right = xa, xb + 8 + tw
                else:
                    left, right = min(xa, (xa + xb) / 2 - tw / 2), max(xb, (xa + xb) / 2 + tw / 2)
                for k, occupied in enumerate(placed):
                    if all(right + 6 < o[0] or left - 6 > o[1] for o in occupied):
                        occupied.append((left, right))
                        row["band"].append((k, s, a, b, ol, orr, text))
                        break
                else:
                    placed.append([(left, right)])
                    row["band"].append((len(placed) - 1, s, a, b, ol, orr, text))
            row["own"] = own
            y_band = y
            y += 22 * len(placed)
            labelled = [mk for mk in m.marks if t0 <= mk.at < t1 or (r == self.rows_n - 1 and mk.at == t1 and mk.at >= t0)]
            row["marks"] = [mk for mk in labelled]
            row["marks_y"] = y
            if any(mk.label for mk in labelled):
                y += 16
            row["lanes_top"] = y
            row["y"] = {}
            row["groups"] = {}
            row["extra_y"] = {}
            row["spaces"] = []
            for e in self.entries:
                if e.kind == "group":
                    row["groups"][e.index] = y
                    y += 20
                elif e.kind == "space":
                    y += 12
                else:
                    if self.extra.get(e.index):
                        row["extra_y"][e.index] = y
                        y += self.extra[e.index]
                    if e.index in own:
                        y += 20
                    row["y"][e.index] = y
                    y += self.lane_h
            row["lanes_bottom"] = y
            row["foot_y"] = y
            if m.foot.tick is not None or m.foot.tock is not None:
                y += 16
            row["bottom"] = y
            row["band_y"] = y_band
            self.plan.append(row)
            y += GAP_ROWS
        y -= GAP_ROWS
        self.y_after_rows = y

    def x_at(self, t: float, t0: float) -> float:
        return sx(self.x0 + (t - t0) * self.P)

    def span_text(self, s: Span, a: float, b: float) -> str:
        text = s.label
        if self.m.tick_time and not re.search(r"\d", text):
            time = _fmt_time((b - a) * self.m.tick_time)
            return f"{text} {time}".strip()
        return text

    # -- drawing --
    def _draw(self) -> None:
        m, canvas, L = self.m, self.canvas, self.layout
        if self.title_y is not None:
            title, tip = shorten(m.title, "title", self.W - PADL - PADR)
            self.say(PADL, self.title_y, title if tip else m.title, "title", "start", m.title if tip else None)
        if self.head_text_y is not None:
            plot_mid = self.x0 + self.cols * self.P / 2
            text, short = shorten(m.head.text, "name", self.cols * self.P)
            self.say(plot_mid, self.head_text_y, text if short else m.head.text, "name", "middle",
                     m.head.text if short else None)
        for row in self.plan:
            if not self.T:
                continue
            self._draw_row(row)
            L.rows.append(RowBox(row["t0"], row["t1"], self.x0, self.x0 + (row["t1"] - row["t0"]) * self.P,
                                 row["top"], row["bottom"]))
        for li in range(len(self.lanes)):
            self._record_transitions(li)
        if getattr(self, "cross_rows", 0):
            self.extra_notes.append(f"줄이 나뉘어 화살표 {self.cross_rows}개를 그리지 않았습니다.")
        y = self.y_after_rows if self.plan else 12
        # foot text
        if m.foot.text:
            plot_mid = self.x0 + self.cols * self.P / 2
            text, short = shorten(m.foot.text, "name", self.cols * self.P)
            self.say(plot_mid, y + 16, text if short else m.foot.text, "name", "middle", m.foot.text if short else None)
            y += 20
        # analog
        if self.analog_specs:
            y = self._draw_analog(y)
        y = self._draw_notes(y)
        L.labels = [Box(*b) for b in canvas.boxes()]
        L.height = int(max(y + 12, max([b.y1 for b in L.labels] + [0]) + 8))
        L.notes = list(self.notes) + self.extra_notes

    def _draw_analog(self, y: int) -> int:
        mod = self.mod
        specs = self.analog_specs
        if mod:
            plot_w = self.cols * self.P if self.T and self.rows_n == 1 else (1040 if self.T else max(320, min(1040, max(
                [getattr(a, "width", 0) for a in specs] + [0]) or 720)))
            gap = 18 if self.T else 0
            built = self._analog_build(specs, self.x0, plot_w, y + gap, mod, int(self.W - self.x0 + .5 - plot_w))
            if built is not None:
                built.draw(self.canvas)
                self.layout.analog = built
                self.extra_notes.extend(n for n in built.notes if n not in self.extra_notes)
                self.boxes_analog = True
                return y + gap + built.height
        # without the analog module (or when it failed): a dashed box, honestly
        top = y + 16
        raw = [a for a in specs]
        self.canvas.rect(PADL + .5, top + .5, self.W - PADL - PADR - 1, 44, "frame", 6)
        self.say(PADL + 14, top + 26, "아날로그 파형을 이 환경에서는 그리지 못했습니다.", "leg")
        if mod is False:
            self.extra_notes.append("아날로그 파형 그리기가 준비되지 않았습니다.")
        return top + 44 + 4

    def _draw_notes(self, y: int) -> int:
        notes = list(self.m.user_notes)
        mended = list(self.notes) + self.extra_notes
        shown = mended[:LIMITS["notes"]]
        if len(mended) > LIMITS["notes"]:
            shown.append(f"외 {len(mended) - LIMITS['notes']}건")
        lines: list[str] = []
        most = self.W - PADL - PADR
        for text in notes:
            lines += lk.wrap(text, most, "sub")
        for text in shown:
            wrapped = lk.wrap("※ " + text, most, "sub")
            lines += wrapped
        if not lines:
            return y
        y += 8
        for line in lines:
            y += 18
            self.say(PADL, y - 5, line, "note")
        return y

    # -- one row --
    def _draw_row(self, row: dict) -> None:
        m, canvas, P = self.m, self.canvas, self.P
        t0, t1 = row["t0"], row["t1"]
        shift = t0 * P
        self.ink = []
        self.edges_here = any(self.tick_row(self.nodes[e.a][2]) == row["r"] for e in m.edges
                              if e.a in self.nodes and e.b in self.nodes)
        x0 = self.x0
        xa, xb = x0, x0 + (t1 - t0) * P
        top, bottom = row["lanes_top"], row["lanes_bottom"]
        if m.setting("grid", 1) and bottom > top:
            canvas.segs([(x0 + (k - t0) * P, top, x0 + (k - t0) * P, bottom) for k in range(t0, t1 + 1)
                         if k % self.grid_every == 0 or k in (t0, t1)], "grid")
        # group brackets
        for g_id, gy in row["groups"].items():
            g = self.groups[g_id]
            x = PADL + 10 * g["depth"] + 3.5
            last_lane = None
            for e in self.entries[g["first"]:g["last"] + 1]:
                if e.kind == "lane":
                    last_lane = e.index
            bottom_y = row["y"][last_lane] + self.lane_h - 5.5 if last_lane is not None else gy + 20
            self.say(PADL + 10 * g["depth"], gy + 14, g["name"], "grp")
            canvas.pl([(x + 4, gy + 20.5), (x, gy + 20.5), (x, bottom_y), (x + 4, bottom_y)], "brk")
        # lanes
        for li, lane in enumerate(self.lanes):
            y = row["y"][li]
            self._draw_lane(li, lane, y, row, shift)
        # markers
        placed_x = -1e9
        marks_top = row["marks_y"] + 15 if any(mk.label for mk in row["marks"]) else row["lanes_top"]
        for mk in row["marks"]:
            x = sx(x0 + (mk.at - t0) * P)
            canvas.segs([(x, marks_top, x, bottom)], "mark")
            self.ink.append((x, marks_top, x, bottom))
            if mk.label:
                w = measure(mk.label, "lbl")
                cx = max(x, placed_x + w / 2 + 6)
                self.say(cx, row["marks_y"] + 12, mk.label, "lbl", "middle")
                placed_x = cx + w / 2
        # spans
        for k, s, a, b, ol, orr, text in row["band"]:
            self._draw_span(row, s, a, b, ol, orr, text, row["band_y"] + 22 * k + 16.5, row["lanes_top"])
        for li, group in row["own"].items():
            for s, a, b, ol, orr in group:
                ly = row["y"][li]
                self._draw_span(row, s, a, b, ol, orr, self.span_text(s, a, b), ly - 4.5, ly + 4.5)
        # edges
        self._draw_edges(row)
        # tick numbers
        self._tick_numbers(row, m.head, row["tick_y"], t0, t1)
        if m.foot.tick is not None or m.foot.tock is not None:
            self._tick_numbers(row, m.foot, row["foot_y"], t0, t1)

    def _tick_numbers(self, row, rail: Rail, y: int, t0: int, t1: int) -> None:
        if rail.tick is None and rail.tock is None:
            return
        P = self.P
        start = rail.tick if rail.tick is not None else rail.tock
        every = rail.every
        widest = max([measure(str(start + k), "tick") for k in (t0, max(t0, t1 - 1))] + [measure("00", "tick")])
        while widest + 4 > every * P and every < 4096:
            every *= 2
        base_y = y + 12
        if rail.tick is not None:
            for k in range(t0, t1 + 1):
                if k % every == 0:
                    self.say(self.x0 + (k - t0) * P, base_y, str(start + k), "tick", "middle")
        else:
            for k in range(t0, t1):
                if k % every == 0:
                    self.say(self.x0 + (k - t0 + .5) * P, base_y, str(start + k), "tick", "middle")

    # -- one lane --
    def _draw_lane(self, li: int, lane: Lane, top: int, row: dict, shift: int) -> None:
        canvas = self.canvas
        lh = self.lane_h
        hi, lo = top + 6.5, top + lh - 5.5
        mid = (hi + lo) / 2
        t0, t1 = row["t0"], row["t1"]
        x0, P = self.x0, self.P
        xg0, xg1 = x0 + t0 * P, x0 + t1 * P
        cells, xs = self.cells[li], self.xs[li]
        if row["r"] == 0:
            self.layout.lanes.append(LaneBox(lane.name, 0, top, hi, lo, mid))
            box = self.layout.lanes[-1]
            for c in cells:
                box.cells.append([c.i0 * lane.period - lane.phase, c.i1 * lane.period - lane.phase, c.state, c.label, ""])
        else:
            box = None
        canvas.open("wv-lane")
        # the name
        name, short = shorten(lane.name, "name", self.name_w)
        self.say(x0 - 10.5, mid + 4, name if short else lane.name, "name", "end", lane.name if short else None)
        if cells:
            k0 = bisect.bisect_right(self.ends[li], xg0)
            k1 = bisect.bisect_left(self.starts[li], xg1) - 1
            if k0 <= k1:
                self._lane_body(li, lane, cells, k0, k1, hi, lo, mid, top, xg0, xg1, shift)
        canvas.close()

    def _lane_body(self, li, lane, cells, k0, k1, hi, lo, mid, top, xg0, xg1, shift):
        canvas = self.canvas
        runs, arrows = lane_strokes(cells, max(0, k0 - 1), k1, hi, lo, mid)
        loc = lambda pts: [(x - shift, y) for x, y in pts]   # noqa: E731
        # the fills and outlines of bus and x cells
        for k in range(k0, k1 + 1):
            c = cells[k]
            if c.kind in ("bus", "x"):
                self._bus(li, cells, k, hi, lo, mid, xg0, xg1, shift)
        for look, pts in runs:
            pts = clip_line(pts, xg0, xg1)
            if len(pts) >= 2:
                canvas.pl(loc(pts), look)
                if self.edges_here:
                    self.ink.extend((min(a[0], b[0]) - shift, min(a[1], b[1]), max(a[0], b[0]) - shift, max(a[1], b[1]))
                                    for a, b in zip(pts, pts[1:]))
        tri = []
        for x, up in arrows:
            if xg0 <= x < xg1:
                px = x - shift
                tri.append([(px, mid - 5), (px - 4, mid + 3), (px + 4, mid + 3)] if up
                           else [(px, mid + 5), (px - 4, mid - 3), (px + 4, mid - 3)])
        for t in tri:
            canvas.pg(t, "arw")
        # gaps
        xs = self.xs[li]
        for k in range(k0, k1 + 1):
            for i in cells[k].gaps:
                c = sx((xs[i] + xs[i + 1]) / 2)
                if xg0 < c < xg1:
                    px = c - shift
                    canvas.rect(px - 5.5, top + 3, 11, self.lane_h - 5, "mask")
                    canvas.segs([(px - 5, lo + 3, px - 1, hi - 3), (px + 1, lo + 3, px + 5, hi - 3)], "gap")

    def _bus(self, li, cells, k, hi, lo, mid, xg0, xg1, shift):
        canvas = self.canvas
        c = cells[k]
        prev = cells[k - 1] if k else None
        nxt = cells[k + 1] if k + 1 < len(cells) else None
        xa, xb = max(c.xa, xg0), min(c.xb, xg1)
        if xb <= xa:
            return
        open_l = prev is None or c.xa <= xg0
        open_r = nxt is None or c.xb >= xg1

        def end(other, x, side, is_open):
            """(tip, inset): the pointed end towards `other` (a pinch or a slope), or a flat edge."""
            if is_open or other is None:
                return None, 0
            s = slope_of(c, other)
            if other.kind in ("bus", "x"):
                return (x, mid), s
            if other.kind == "lvl" and other.state in SOLO_SLOPED:
                return (x + side * s, rail_y(other.state, hi, lo, mid)), s
            return None, 0
        tip_l, sl = end(prev, xa, -1, open_l)
        tip_r, sr = end(nxt, xb, 1, open_r)
        if xb - xa <= sl + sr + 1:
            tip_l = tip_r = None
            sl = sr = 0
        TL, TR, BL, BR = (xa + sl, hi), (xb - sr, hi), (xa + sl, lo), (xb - sr, lo)
        left = [TL] + ([tip_l] if tip_l else []) + [BL]            # top -> bottom
        right = [TR] + ([tip_r] if tip_r else []) + [BR]
        poly = [left[0]] + right + list(reversed(left))[:-1]
        tone = "x" if c.kind == "x" else ("2" if c.state in "=2" else c.state)
        label = c.label if c.kind == "bus" else ""
        text, short = shorten(label, "val", (xb - xa) - 12) if label else ("", False)
        tip = label if (label and short) else None
        grouped = bool(tip) and not text
        loc = lambda pts: [(x - shift, y) for x, y in pts]   # noqa: E731
        if self.edges_here:
            self.ink.extend([(xa - shift, hi, xb - shift, hi), (xa - shift, lo, xb - shift, lo),
                             (xa - shift, hi, xa - shift, lo), (xb - shift, hi, xb - shift, lo)])
        if grouped:
            canvas.open("wv-t", label)
        if not open_l and not open_r:
            canvas.pg(loc(poly), f"b{tone}")
        else:
            canvas.pg(loc(poly), f"f{tone}")
            if open_l and open_r:
                canvas.pl(loc([TL, TR]), f"o{tone}")
                canvas.pl(loc([BL, BR]), f"o{tone}")
            elif open_l:
                canvas.pl(loc([TL] + right + [BL]), f"o{tone}")
            else:
                canvas.pl(loc([TR] + left + [BR]), f"o{tone}")
        if grouped:
            canvas.close()
        if c.kind == "x":
            segs = []
            lo_x, hi_x = xa + sl, xb - sr
            span = lo - hi
            step = self.hatch
            cx = self.x0 + step * math.ceil((lo_x - self.x0 - span) / step) if step else hi_x
            while cx < hi_x:
                x1, x2 = max(cx, lo_x), min(cx + span, hi_x)
                if x2 > x1:
                    segs.append((x1 - shift, lo - (x1 - cx), x2 - shift, lo - (x2 - cx)))
                cx += step
            canvas.segs(segs, "hatch")
        if text:
            cx = (xa + xb) / 2 - shift
            canvas.text(cx, mid + 4, text, "val", "middle", tip)
            self.boxes.append(_box(cx, mid + 4, text, "val", "middle"))
            cell = self.layout.lanes[li].cells[k]
            if not cell[4]:
                cell[4] = text

    def _record_transitions(self, li: int) -> None:
        cells = self.cells[li]
        lane = self.lanes[li]
        hi, lo, mid = 0.0, 20.0, 10.0
        out = self.layout.transitions
        for k in range(1, len(cells)):
            a, b = cells[k - 1], cells[k]
            if a.kind in ("bus", "x") or b.kind in ("bus", "x"):
                other = b if a.kind in ("bus", "x") else a
                kind = "slope" if (a.kind in ("bus", "x") and b.kind in ("bus", "x")) or \
                    (other.kind == "lvl" and other.state in SOLO_SLOPED) else "edge"
                out.append((li, b.i0, b.xa, kind))
            else:
                ey, sy = end_y(a, hi, lo, mid), start_y(b, hi, lo, mid)
                if ey != sy or b.kind == "clk":
                    out.append((li, b.i0, b.xa, "edge" if is_vertical(a, b) else "slope"))

    # -- spans --
    def _draw_span(self, row, s: Span, a: float, b: float, open_l: bool, open_r: bool, text: str, line_y: float,
                   ext_to: float) -> None:
        canvas, t0 = self.canvas, row["t0"]
        xa, xb = self.x_at(a, t0), self.x_at(b, t0)
        if not open_l:
            canvas.line(xa, line_y, xa, ext_to, "ext")
            self.ink.append((xa, line_y, xa, ext_to))
        if not open_r:
            canvas.line(xb, line_y, xb, ext_to, "ext")
            self.ink.append((xb, line_y, xb, ext_to))
        narrow = xb - xa < 28
        tri = []
        if narrow:   # the heads sit outside, pointing in
            canvas.line(xa - (0 if open_l else 8), line_y, xb + (0 if open_r else 8), line_y, "span")
            if not open_l:
                tri.append([(xa, line_y), (xa - 6, line_y - 2.5), (xa - 6, line_y + 2.5)])
            if not open_r:
                tri.append([(xb, line_y), (xb + 6, line_y - 2.5), (xb + 6, line_y + 2.5)])
        else:
            canvas.line(xa, line_y, xb, line_y, "span")
            if not open_l:
                tri.append([(xa, line_y), (xa + 6, line_y - 2.5), (xa + 6, line_y + 2.5)])
            if not open_r:
                tri.append([(xb, line_y), (xb - 6, line_y - 2.5), (xb - 6, line_y + 2.5)])
        for t in tri:
            canvas.pg(t, "shd")
        if text:
            w = measure(text, "lbl")
            marks = [sx(self.x0 + (mk.at - t0) * self.P) for mk in row["marks"]]
            right = xb + (14 if narrow and not open_r else 8)
            left = xa - (14 if narrow and not open_l else 8)
            centre = (xa + xb) / 2
            spots = [(centre, "middle", centre - w / 2, centre + w / 2)] if w <= xb - xa - 4 else []
            spots += [(right, "start", right, right + w), (left, "end", left - w, left)]
            spots += [(x, "start", x, x + w) for x in (xa + 4, xb - 4 - w) if w <= xb - xa - 8]
            spots += [(centre, "middle", centre - w / 2, centre + w / 2)]
            pick = next((sp for sp in spots if not any(sp[2] - 3 < m < sp[3] + 3 for m in marks)), spots[0])
            self.say(pick[0], line_y - 4, text, "lbl", pick[1])

    # -- edges --
    def _draw_edges(self, row) -> None:
        canvas, t0 = self.canvas, row["t0"]
        placed = [b for b in self.boxes if row["top"] - 2 <= b.y0 and b.y1 <= row["bottom"] + 2]
        used: dict = {}
        todo = []
        for e in self.m.edges:
            na, nb = self.nodes.get(e.a), self.nodes.get(e.b)
            if na is None or nb is None:
                continue
            if self.tick_row(na[2]) != row["r"] or self.tick_row(nb[2]) != row["r"]:
                if row["r"] == 0:
                    self.cross_rows = getattr(self, "cross_rows", 0) + 1
                continue
            todo.append((e, na, nb))
        if not todo:
            return
        for e, na, nb in todo:
            ay = row["y"][na[0]] + 6.5 + (self.lane_h - 12) / 2
            by = row["y"][nb[0]] + 6.5 + (self.lane_h - 12) / 2
            used[e.a] = (na[3] - t0 * self.P, ay)
            used[e.b] = (nb[3] - t0 * self.P, by)
        # what a label may not cover: the rails of every lane, the strokes drawn, markers and span lines
        x_lo, x_hi = self.x0 - 2, self.x0 + (row["t1"] - t0) * self.P + 2
        walls = []
        for li, top in row["y"].items():
            hi, lo = top + 6.5, top + self.lane_h - 5.5
            walls += [(x_lo, hi - 2, x_hi, hi + 2), (x_lo, lo - 2, x_hi, lo + 2)]
        dots = [(px - 4, py - 4, px + 4, py + 4) for px, py in used.values()]
        drawn: list = []
        lane_ys = sorted((top, li) for li, top in row["y"].items())
        for e, na, nb in todo:
            a, b = used[e.a], used[e.b]
            canvas.open("wv-e")
            flat = self._edge(e, a, b)
            canvas.close()
            if e.label:
                text, short = shorten(e.label, "lbl", 280)
                shown = text if short else e.label
                w = measure(shown, "lbl") + 8
                obstacles = walls + self.ink + dots + drawn

                def bad(r):
                    if r[0] < 2 or r[2] > self.W - 2 or r[1] < row["top"] or r[3] > row["bottom"]:
                        return True
                    if any(_hit(r, o, 1) for o in placed):
                        return True
                    return any(q[0] - 2 < r[2] and q[2] + 2 > r[0] and q[1] - 2 < r[3] and q[3] + 2 > r[1] for q in obstacles)
                cands = []
                half = w / 2 + 4
                for f in (.5, .35, .65, .2, .8, .1, .9):
                    cx0, cy0 = _along(flat, f)
                    for dx in (0, -half, half):
                        for dy in (0, -10, 12, -18, 20, -26, 28, -42, 44):
                            cands.append((abs(f - .5) * 2 + abs(dy) / 100 + abs(dx) / 200, cx0 + dx, cy0 + dy))
                for li, ey in row["extra_y"].items():   # the headroom made for labels
                    for f in (.5, .35, .65, .2, .8, .1, .9):
                        cands.append((.5 + abs(f - .5), _along(flat, f)[0], ey + 8.5))
                cands.sort(key=lambda c: c[0])
                chosen = None
                for _, cx, cy in cands:
                    r = (cx - w / 2, cy - 8, cx + w / 2, cy + 8)
                    if not bad(r):
                        chosen = (cx, cy, r)
                        break
                if chosen is None:   # nothing free: ask for a label band above the lane nearest the middle of the path
                    mx, my = _along(flat, .5)
                    near = min(lane_ys, key=lambda t: abs(t[0] + self.lane_h / 2 - my))[1]
                    self.failed.add(near)
                    cx, cy = mx, my - 10
                    chosen = (cx, cy, (cx - w / 2, cy - 8, cx + w / 2, cy + 8))
                cx, cy, r = chosen
                self.say(cx, cy + 4, shown, "lbl", "middle", e.label if short else None)
                placed.append(Box(r[0], r[1], r[2], r[3], shown, "lbl"))
            drawn.extend((min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1])) for p, q in zip(flat, flat[1:]))
        for letter, (px, py) in used.items():
            canvas.dot(px, py, 2.5, "node")

    def _edge(self, e: Edge, a, b):
        canvas = self.canvas
        parts = _SHAPE.fullmatch(e.shape)
        tail, body, head_ = (parts[1], parts[2], parts[3]) if parts else ("", "-", ">")
        if body not in SHAPES:
            body = "-"
        ax, ay = a
        bx, by = b
        mx, my = sx((ax + bx) / 2), sx((ay + by) / 2)
        if body in ("-", "+"):
            segs = [("L", (bx, by))]
        elif body == "~":
            segs = [("Q", (mx, ay), (mx, my)), ("Q", (mx, by), (bx, by))]
        elif body == "-~":
            segs = [("Q", (bx, ay), (bx, by))]
        elif body == "~-":
            segs = [("Q", (ax, by), (bx, by))]
        elif body == "-|":
            segs = [("L", (bx, ay)), ("L", (bx, by))]
        elif body == "|-":
            segs = [("L", (ax, by)), ("L", (bx, by))]
        else:
            segs = [("L", (mx, ay)), ("L", (mx, by)), ("L", (bx, by))]

        def unit(p, q):
            d = math.hypot(q[0] - p[0], q[1] - p[1])
            return ((q[0] - p[0]) / d, (q[1] - p[1]) / d) if d > 1e-6 else None
        pts = [(ax, ay)]
        for s in segs:
            pts.append(s[-1])
        # the tangents at the ends
        last = segs[-1]
        before = last[1] if last[0] == "Q" else pts[-2]
        end_dir = unit(before, (bx, by)) or unit((ax, ay), (bx, by)) or (1.0, 0.0)
        first = segs[0]
        after = first[1] if first[0] == "Q" else first[1]
        start_dir = unit((ax, ay), after) or unit((ax, ay), (bx, by)) or (1.0, 0.0)
        end_pt, start_pt = (bx, by), (ax, ay)
        if ">" in head_:
            end_pt = (bx - 7 * end_dir[0], by - 7 * end_dir[1])
        if "<" in tail:
            start_pt = (ax + 7 * start_dir[0], ay + 7 * start_dir[1])
        flat = [start_pt]
        cur = start_pt
        quads = []
        for idx, s in enumerate(segs):
            target = end_pt if idx == len(segs) - 1 else s[-1]
            if s[0] == "L":
                flat.append(target)
                quads.append(((cur[0] + target[0]) / 2, (cur[1] + target[1]) / 2, target[0], target[1]))
            else:
                ctl = s[1]
                for k in range(1, 9):
                    t = k / 8
                    flat.append(((1 - t) ** 2 * cur[0] + 2 * (1 - t) * t * ctl[0] + t * t * target[0],
                                 (1 - t) ** 2 * cur[1] + 2 * (1 - t) * t * ctl[1] + t * t * target[1]))
                quads.append((ctl[0], ctl[1], target[0], target[1]))
            cur = target
        if all(s[0] == "L" for s in segs):
            canvas.pl([start_pt] + [q[2:] for q in quads], "e")
        else:
            canvas.curve(start_pt, quads, "e")
        if body == "+":
            d = unit((ax, ay), (bx, by)) or (1.0, 0.0)
            n = (-d[1] * 4, d[0] * 4)
            canvas.segs([(ax - n[0], ay - n[1], ax + n[0], ay + n[1]), (bx - n[0], by - n[1], bx + n[0], by + n[1])], "e")
        for show, tip, u in ((">" in head_, (bx, by), end_dir), ("<" in tail, (ax, ay), (-start_dir[0], -start_dir[1]))):
            if show:
                base = (tip[0] - 8 * u[0], tip[1] - 8 * u[1])
                canvas.pg([tip, (base[0] - 3.5 * u[1], base[1] + 3.5 * u[0]), (base[0] + 3.5 * u[1], base[1] - 3.5 * u[0])],
                          "ehd")
        return flat


def _along(flat: list, f: float) -> tuple[float, float]:
    """The point at fraction `f` of the length of a polyline."""
    total = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(flat, flat[1:]))
    goal, run = total * f, 0.0
    for p, q in zip(flat, flat[1:]):
        seg = math.hypot(q[0] - p[0], q[1] - p[1])
        if seg and run + seg >= goal:
            t = (goal - run) / seg
            return p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t
        run += seg
    return flat[-1]


# --- the fallback table --------------------------------------------------------------------------------------

def _table(model: Model, reason: str) -> tuple[Layout, wave_base.Canvas]:
    canvas = wave_base.Canvas()
    lanes = lanes_of(model.items)
    layout = Layout(degraded="table")
    name_w = int(min(220, max([measure(l.name, "name") for l in lanes] + [48]) + 20))
    wave_w = 520
    width = PADL + name_w + wave_w + PADR
    y = 12
    if model.title:
        canvas.text(PADL, y + 20, model.title, "title")
        y += 34
    row_h = 24
    canvas.rect(PADL + .5, y + .5, name_w, row_h, "tblh")
    canvas.rect(PADL + name_w + .5, y + .5, wave_w, row_h, "tblh")
    canvas.text(PADL + 8, y + 16, "신호", "name")
    canvas.text(PADL + name_w + 8, y + 16, "파형", "name")
    y += row_h
    for lane in lanes:
        canvas.rect(PADL + .5, y + .5, name_w, row_h, "tbl")
        canvas.rect(PADL + name_w + .5, y + .5, wave_w, row_h, "tbl")
        name, short = shorten(lane.name, "name", name_w - 16)
        canvas.text(PADL + 8, y + 16, name if short else lane.name, "name", "start", lane.name if short else None)
        wave = lane.wave
        cut = wave if len(wave) <= 60 else wave[:59] + "…"
        canvas.text(PADL + name_w + 8, y + 16, cut, "code", "start", wave if len(wave) > 60 else None)
        y += row_h
    y += 8
    for line in lk.wrap(f"※ 파형으로 그리지 못해 표로 보여 드립니다: {reason}", width - PADL - PADR, "sub"):
        y += 18
        canvas.text(PADL, y - 5, line, "note")
    layout.width, layout.height = width, y + 12
    layout.labels = [Box(*b) for b in canvas.boxes()]
    return layout, canvas


def lay_out(model: Model, data=None, hatch: int = 6, grid_every: int = 1):
    """(layout, canvas, figure) of the drawing, or an exception (the door turns any into a table). A label that
    finds no free spot gets a band of headroom above the lane nearest to it and the figure is laid out again
    (at most three rounds, always the same result for the same source)."""
    extra: dict = {}
    for _ in range(4):
        fig = _Fig(model, data, hatch, grid_every, extra)
        fig.build()
        fresh = {li: 18 for li in fig.failed if li not in extra}
        if not fresh:
            break
        extra.update(fresh)
    return fig.layout, fig.canvas, fig


# --- the door ---------------------------------------------------------------------------------------------------

def _desc(model: Model, layout: Layout) -> str:
    lanes = lanes_of(model.items)
    parts = []
    if lanes:
        parts.append(f"신호 {len(lanes)}개, {layout.ticks}틱.")
    for lane in lanes[:24]:
        if re.search(r"[pnPN]", lane.wave):
            parts.append(f"{lane.name}: 클럭.")
        elif lane.data:
            parts.append(f"{lane.name}: 값 {' '.join(lane.data[:6])}.")
        else:
            parts.append(f"{lane.name}.")
    if model.analog:
        parts.append(f"아날로그 {len(model.analog)}개.")
    if model.notes:
        parts.append(f"고친 곳 {len(model.notes)}건.")
    return " ".join(parts)[:1500]


class WaveScene(diagram_svg.Scene):
    """kind "wave"; `items` stays empty: the picture is the canvas."""

    def __init__(self, model: Model, layout: Layout, canvas: wave_base.Canvas, fig=None):
        super().__init__("wave", "", _desc(model, layout))
        self.model, self.layout, self.canvas, self.fig = model, layout, canvas, fig
        self.name = model.title or "파형"

    def svg(self, theme="auto", paper=None, page=False):
        w, h = self.layout.width, self.layout.height
        out = self.canvas.svg(w, h, self.name, self.desc, theme, paper, page)
        if not svgcheck.safe(out):
            raise DiagramError(1, "이 파형은 너무 커서 그리지 못합니다. 신호나 칸을 줄이거나 줄바꿈을 늘려 보세요.", "too_big")
        return out, w, h

    def bounds(self):
        return 0.0, 0.0, float(self.layout.width), float(self.layout.height)

    def readout(self) -> dict:
        L = self.layout
        if L.degraded:
            return {"v": 1, "none": True}
        m = self.model
        out: dict = {"v": 1, "w": L.width, "h": L.height,
                     "tick": {"time": m.tick_time, "unit": "s"} if m.tick_time else None,
                     "rows": [{"x0": r.x0, "x1": r.x1, "y0": r.y0, "y1": r.y1, "t0": r.t0, "t1": r.t1} for r in L.rows],
                     "lanes": [], "analog": [], "cursors": []}
        cap = 200_000
        for box, lane in zip(L.lanes, lanes_of(m.items)):
            cells = []
            for t_start, t_end, state, label, _ in box.cells:
                s = {"h": "1", "H": "1", "l": "0", "L": "0", "P": "p", "N": "n"}.get(state, state)
                cells.append([round(t_start, 4), round(t_end, 4), s, label])
            entry = {"name": box.name, "row": box.row, "y0": box.top, "y1": box.top + self.fig.lane_h if self.fig else box.top + 32,
                     "cells": cells}
            if any(c[2] in "pn" for c in cells):
                entry.update({"period": lane.period, "phase": lane.phase})
            out["lanes"].append(entry)
        if L.analog is not None and hasattr(L.analog, "readout"):
            out["analog"] = list(L.analog.readout)
            out["cursors"] = []
        text = json.dumps(out, separators=(",", ":"))
        while len(text) > cap and out["lanes"]:
            for lane in reversed(out["lanes"]):
                if lane["cells"]:
                    lane["cells"] = []
                    break
            else:
                break
            text = json.dumps(out, separators=(",", ":"))
        return out

    def pptx(self, shapes, x_in, y_in, w_in, h_in) -> None:
        self.canvas.pptx(shapes, x_in, y_in, w_in, h_in, self.layout.width, self.layout.height)


def scene(source: str, data=None) -> WaveScene:
    """The scene of a ```wave fence, or DiagramError (too big, nothing to draw, unsupported)."""
    model = parse(source)
    try:
        ladder = ((6, 1), (12, 1), (0, 1), (0, 2), (0, 4), (0, 8))   # a very big figure thins hatching, then the grid
        for rung, (step, every) in enumerate(ladder):
            layout, canvas, fig = lay_out(model, data, step, every)
            if rung == len(ladder) - 1 or len(canvas.items) < 1500 \
                    or len(canvas.svg(layout.width, layout.height, "", "")) < 285_000:
                break
        return WaveScene(model, layout, canvas, fig)
    except DiagramError:
        raise
    except Exception as exc:   # noqa: BLE001 - lanes were read: show them as a table, never the code
        if not lanes_of(model.items):
            raise DiagramError(1, f"파형을 그리지 못했습니다: {_clip(str(exc), 120)}") from exc
        layout, canvas = _table(model, _clip(str(exc) or exc.__class__.__name__, 120))
        return WaveScene(model, layout, canvas, None)


def problem(source: str) -> str | None:
    """Why `source` is not a waveform picture (it raised, or fell back to a table); None when it is one."""
    try:
        s = scene(source)
    except DiagramError as exc:
        return diagram_svg.why(exc)
    if s.layout.degraded:
        return "파형으로 그리지 못해 표로 보여 드립니다."
    try:
        s.svg("light")
    except DiagramError as exc:
        return diagram_svg.why(exc)
    return None


def freeze(source: str, data) -> tuple[str, int]:
    """`from:` lines replaced by frozen data (see wave_analog.freeze_ref); (text, how many were frozen)."""
    text = str(source or "")
    if data is None or _is_json(text):
        return text, 0
    try:
        from . import wave_analog
        model = parse(text)
    except (ImportError, DiagramError):
        return text, 0
    refs = {}
    for spec in model.analog:
        for tr in getattr(spec, "traces", ()):
            if isinstance(tr, getattr(wave_analog, "DataRef", ())) and tr.line:
                refs[tr.line] = tr
    if not refs:
        return text, 0
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    count = 0
    for n, line in enumerate(lines, 1):
        ref = refs.get(n)
        if ref is None:
            out.append(line)
            continue
        try:
            out.extend(wave_analog.freeze_ref(ref, data, line))
            count += 1
        except ValueError as exc:
            out.append(f"# from: {line.strip()[5:].strip()} ({exc})")
    return "\n".join(out), count


def figure_html(source: str, number: int = 1, download: bool = True) -> tuple[str, bool]:
    """(HTML, drawn) for a page: the picture, the source in a <details>, the downloads."""
    code = html.escape(str(source or ""))
    try:
        sc = scene(source)
        out, width, _ = sc.svg(page=True)
    except DiagramError as exc:
        return (f'<div class="dg-fail" role="note"><p><strong>파형을 그리지 못했습니다.</strong> '
                f"{html.escape(diagram_svg.why(exc))}</p><details class=\"dg-src\" open><summary>파형 원본</summary>"
                f"<pre><code>{code}</code></pre></details></div>"), False
    # A waveform keeps its own size on a narrow screen (its words are 11 px; shrunk they cannot be read): the
    # page scrolls it sideways instead. Print still fits it to the page (diagram_svg.PAGE_CSS).
    wide = " dg-wide"
    tools = ""
    if download:
        parts = []
        try:
            alone = sc.svg("auto")[0]
        except DiagramError:
            alone = ""
        if alone and len(alone) <= MAX_DOWNLOAD:
            data = base64.b64encode(alone.encode("utf-8")).decode("ascii")
            parts.append(f'<a class="dg-dl" download="wave-{int(number)}.svg" href="data:image/svg+xml;base64,{data}">'
                         "SVG로 내려받기</a>")
        js = to_wavedrom(sc.model)
        if js != "{}" and len(js) <= MAX_DOWNLOAD:
            data = base64.b64encode(js.encode("utf-8")).decode("ascii")
            parts.append(f'<a class="dg-dl" download="wave-{int(number)}.json" '
                         f'href="data:application/json;base64,{data}">WaveDrom JSON</a>')
        if parts:
            tools = f'<p class="dg-tools">{" ".join(parts)}</p>'
    return (f'<figure class="dg-fig{wide}"><div class="dg-scroll">{out}</div>'
            f'<details class="dg-src"><summary>파형 원본 보기</summary><pre><code>{code}</code></pre></details>'
            f"{tools}</figure>"), True


def app_reply(source: str, theme: str, data=None) -> dict:
    """What POST /wiki/diagram answers for lang "wave"."""
    sc = scene(source, data)
    mode = "dark" if theme == "dark" else "light"
    out, width, height = sc.svg(mode, diagram_svg.APP_PAPER[mode])
    js = to_wavedrom(sc.model)
    return {"svg": out, "width": width, "height": height, "readout": sc.readout(),
            "notes": list(sc.layout.notes), "degraded": sc.layout.degraded,
            "wavedrom": None if js == "{}" else js, "frozen": None}


# --- the AI authoring note ----------------------------------------------------------------------------------------

ASKED = re.compile(
    r"파형|웨이브폼|타이밍\s*(?:다이어그램|도|차트|그림)|waveform|wave\s?form|timing\s?(?:diagram|chart)|wavedrom|오실로"
    r"|(?:클럭|클록|clock|신호|signal|타이밍|timing|SPI|I2C|I²C|UART|핸드셰이크|handshake|셋업|홀드|setup|hold)"
    r"[^\n]{0,40}(?:그려|그림|그리|도식|보여|draw|plot|diagram)", re.IGNORECASE)

RULE = """[파형] 사용자가 신호 파형·타이밍 다이어그램·측정 파형을 요청했다. 이런 그림은 ```diagram 이나 ```mermaid 가 아니라
```wave 블록으로 쓴다(다른 다이어그램 규칙보다 이 규칙이 먼저다). 글자(_|‾, ASCII)로 파형을 그리지 않는다.
블록 앞뒤에 짧은 설명 글을 붙인다.
```wave 문법(한 줄에 하나):
제목: 그림 제목                    (선택)
이름: 파형글자 | 라벨, 라벨          신호 한 줄. 글자 하나가 한 칸(틱)이다
  글자: p n 클럭(P N 은 화살표), 0 1 낮음·높음, x 모름, z 하이임피던스, = 버스 값(라벨을 순서대로 씀),
        3~9 색 있는 버스 값, . 앞 상태 유지, | 생략 표시. p{8} 은 p 를 8칸, (01){4} 는 01 을 4번
  옵션: period=2 (한 글자가 2칸), phase=0.5 (반 칸 앞당김), node=..a.b (화살표를 붙일 지점 이름)
[그룹 이름] … [/]                   신호 묶음
edge: a~>b 글                       지점 a 에서 b 로 가는 화살표 (-> 직선, ~> 곡선, <-> 양쪽)
marker: 4 글                        세로 표시선.  span: 2-5 글  구간 치수(셋업·홀드 등)
head: tick 0                        칸 번호.  tick: 10ns  한 칸의 시간
아날로그: trace 이름: sin freq=1k amp=1.5 noise=0.1 (sin square tri saw pulse step decay chirp noise),
  trace 이름: 0 0.5 1 0.5 dt=1ns (직접 값), from: result t=열 v=열1,열2 (이 답의 조회 결과),
  x: s / y: V 단위, range: 0..5m, style: stacked|overlay|bars, measure: min max rms freq duty, cursor: 1m 2m
모든 신호의 길이(칸 수)를 같게 쓴다. 신호 이름과 라벨은 짧게 쓴다. 실제 측정값이 조회 결과에 있으면 지어내지 말고
from: result 를 쓴다.
예 1(핸드셰이크):
```wave
제목: valid/ready 핸드셰이크
tick: 10ns
clk:   p{8}
valid: 0.1..0.. node=..a
ready: 0..1.0.. node=...b
data:  x.=..x.. | 0xA5
edge: a~>b 준비될 때까지 유지
marker: 4 전송
```
예 2(SPI):
```wave
제목: SPI 모드 0, 1바이트 전송
[SPI]
CS_n: 10.........1
SCLK: 0.p{8}0.
MOSI: x.========x. phase=0.5 | b7, b6, b5, b4, b3, b2, b1, b0
MISO: z.========z. phase=0.5 | r7, r6, r5, r4, r3, r2, r1, r0
[/]
head: tick 0
```
예 3(아날로그):
```wave
제목: 1 kHz 사인과 기준 구형파
x: 시간 s
y: V
range: 0..5m
trace vout: sin freq=1k amp=1.5 noise=0.1 seed=7
trace ref: square freq=1k amp=1 duty=0.5
measure: min max rms freq
cursor: 1m 2m
```"""

WIKI_RULE = ("- 신호 파형·타이밍 그림은 ```wave 블록으로 씁니다: `이름: 파형글자 | 라벨` 한 줄에 신호 하나(p n 클럭, 0 1, x, z,\n"
             "  = 버스 값, . 유지), `edge: a~>b 글`, `marker: 4 글`, 아날로그는 `trace 이름: sin freq=1k amp=1`.")


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for a waveform, and with no other."""
    return ([RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}
