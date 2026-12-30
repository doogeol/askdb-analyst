"""The planner of 자동 시각화 (docs/design-auto-visuals.md): it reads a finished answer (the SQL result, the Markdown
tables, the lists and the prose) and decides which figures to draw, with no model call. `plan` is a pure function:
the same arguments give the same plan except `ms`. Measurements come from the result or the answer's table
or list. Explicit choices may also use an existing chart or structured data in the question (design section E).

The stored shape is `entry["visual_plan"]` (design section A); the page, the 근거 panel, the exports and the
dashboard pins all read it.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import time

from . import chart as chart_layer, md, visuals

# --- words and settings ---------------------------------------------------------------------------------------

VERSION = 1
CATEGORIES = ("chart", "table", "flow", "diagram", "mindmap", "timeline", "wave")
DEFAULT_MAX = 4
DRAWN = ("diagram", "mermaid", "wave", "mindmap")   # the languages a planner figure is drawn in (diagram_svg.LANGS)
MAX_FIGURES = 8
MAX_DECISIONS = 12
MAX_TEXT = 60_000
MAX_ROWS, MAX_COLUMNS, MAX_TABLES, MAX_LISTS, MAX_LINES = 500, 40, 20, 20, 400
MAX_LINE_CHARS = 2000
MAX_PLAN_BYTES = 60_000
BUDGET = 0.25          # seconds of the whole planner, checked between detectors
SPREAD = 50            # series on one axis may differ at most this much in size (static/visuals.js SPREAD)
WANTS = ("chart", "flow", "diagram", "timeline", "wave")
FROMS = ("sql", "md_table", "text")
MISSING = "답에서 이 항목을 찾을 수 없습니다."
SECRET_NOTE = "(민감한 열이 있는 결과라 차트는 넣지 않았습니다.)"

MADE = {"line": "선 그래프", "area": "영역 그래프", "bar": "막대 그래프", "stacked": "누적 막대", "scatter": "산점도",
        "donut": "도넛", "histogram": "분포 막대", "kpi": "숫자 타일", "table": "데이터 막대 표", "matrix": "비교 표",
        "flow": "흐름도", "tree": "구조도", "sequence": "시퀀스", "er": "관계도", "timeline": "타임라인",
        "state": "상태 다이어그램", "wave": "신호 파형"}
CATEGORY_OF = {"line": "chart", "area": "chart", "bar": "chart", "stacked": "chart", "scatter": "chart",
               "donut": "chart", "histogram": "chart", "kpi": "chart", "table": "table", "matrix": "table",
               "flow": "flow", "tree": "diagram", "sequence": "diagram", "er": "diagram", "state": "diagram",
               "timeline": "timeline", "wave": "wave"}
KIND_OF = {"kpi": "kpi", "table": "table", "matrix": "table", "flow": "diagram", "tree": "diagram",
           "sequence": "diagram", "er": "diagram", "state": "diagram", "timeline": "diagram", "wave": "diagram"}
WANT_TYPES = {"chart": {"line", "area", "bar", "stacked", "scatter", "donut", "histogram", "kpi"}, "flow": {"flow"},
              "diagram": {"tree", "sequence", "er", "state"}, "timeline": {"timeline"}, "wave": {"wave"}}
BASE = {"line": .85, "before_after": .80, "sequence": .80, "state": .75, "er_sql": .85, "er": .65, "bar": .70,
        "donut": .65, "stacked": .70, "pivot": .70, "flow": .75, "timeline": .70, "kpi": .60, "scatter": .55,
        "histogram": .50, "wave": .70, "tree": .55, "chain": .65, "cause": .45, "table": .45, "matrix": .50, "area": .85}
WEIGHT = {"sql": 1.0, "md_table": .95, "list": .90, "text": .85, "fence": 1.0}
ORDER = {"sql": 0, "md_table": 1, "list": 2, "text": 3, "fence": 4}


def default_types() -> dict:
    return {name: True for name in CATEGORIES}


def check_types(value) -> dict:
    """The per-category switches: missing keys are on; an unknown key or a non-bool is refused."""
    if value is None:
        return default_types()
    if not isinstance(value, dict) or any(k not in CATEGORIES for k in value) \
            or any(not isinstance(v, bool) for v in value.values()):
        raise ValueError("시각화 종류는 켬/끔만 정할 수 있습니다.")
    return {**default_types(), **value}


def check_max(value) -> int:
    if type(value) is int and 1 <= value <= MAX_FIGURES:
        return value
    raise ValueError("그림 수는 1~8입니다.")


def saved() -> dict:
    """{"visual_types", "visual_max"} as saved (the page's status line carries them)."""
    from . import backends

    settings = backends.load_settings()[0]
    return {"visual_types": settings.get("visual_types") or default_types(),
            "visual_max": settings.get("visual_max") or DEFAULT_MAX}


# --- the clock (a test replaces it) ------------------------------------------------------------------------------

def _now() -> float:
    return time.monotonic()


# --- time, ids, units (TIME_NAME and TIME_VALUE are static/visuals.js's, tests compare them) -------------------

TIME_NAME = re.compile(r"(?:^|[_\s])(?:date|day|week|month|year|quarter|time|period|dt|ym|yyyymm)(?:$|[_\s])|날짜|일자|일시|연도|년도|년월|월|주차|분기|기간|시간|시각", re.IGNORECASE)
TIME_VALUE = re.compile(r"^(?:(?:19|20)\d{2}(?:[-./]\d{1,2}(?:[-./]\d{1,2})?)?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?|(?:19|20)\d{2}\s*년(?:\s*\d{1,2}\s*월)?|\d{1,2}\s*월|(?:19|20)\d{2}-?Q[1-4]|Q[1-4])$", re.IGNORECASE)
TIME_EXTRA = re.compile(r"^(?:\d{1,2}\s*주차|(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:[0-3]\d)?|(?:19|20)\d{2}-?W\d{1,2}|[1-4]\s*분기)$", re.IGNORECASE)
INDEX_NAME = re.compile(r"^(?:단계|순서|순번|순위|번호|no\.?|#|rank|step|idx|index)$", re.IGNORECASE)
ID_NAME = re.compile(r"(?:^|_)id$|^id_|번호$|코드$", re.IGNORECASE)
_NUM = re.compile(r"([₩$€£¥])?\s*[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)\s*(%|[A-Za-z가-힣]{1,4})?")
_ORDINALS = {
    "weekday": re.compile(r"^[월화수목금토일](?:요일)?$"),
    "quarter": re.compile(r"^[1-4]\s*분기$"),
    "level": re.compile(r"^(?:상|중|하|높음|보통|낮음)$"),
    "step": re.compile(r"^\d{1,2}\s*단계$"),
    "age": re.compile(r"^\d{1,2}\s*대(?:\s*이상)?$"),
}
_AFTER = re.compile(r"(?:^|\s)(?:전|후)$|이전|이후|작년|올해|전년|금년|전월|당월|지난\s*\w+|이번\s*\w+|\b(?:before|after)\b", re.IGNORECASE)
_PARTS = re.compile(r"비율|비중|구성|점유|share|ratio|pct|percent|%", re.IGNORECASE)
_CUM = re.compile(r"누적|cumulative", re.IGNORECASE)
_SPARK = re.compile(r"^(?:\d{1,2}\s*월|(?:19|20)\d{2}(?:[-./]\d{1,2})?|Q[1-4]|W\d{1,2}|\d{1,2}\s*주차|[1-4]\s*분기)$", re.IGNORECASE)


def is_time_value(text) -> bool:
    text = str(text).strip()
    return bool(TIME_VALUE.match(text) or TIME_EXTRA.match(text))


def time_key(text):
    """A sortable key of a time label, or None when it is not one this reads."""
    s = str(text).strip()
    m = re.match(r"^((?:19|20)\d{2})[-./](\d{1,2})(?:[-./](\d{1,2}))?(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
    if m:
        return (int(m[1]), int(m[2]), int(m[3] or 0), int(m[4] or 0), int(m[5] or 0), int(m[6] or 0))
    m = re.match(r"^((?:19|20)\d{2})(0[1-9]|1[0-2])([0-3]\d)?$", s)
    if m:
        return (int(m[1]), int(m[2]), int(m[3] or 0), 0, 0, 0)
    m = re.match(r"^((?:19|20)\d{2})\s*년(?:\s*(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?)?$", s)
    if m:
        return (int(m[1]), int(m[2] or 0), int(m[3] or 0), 0, 0, 0)
    m = re.match(r"^(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?$", s)
    if m:
        return (0, int(m[1]), int(m[2] or 0), 0, 0, 0)
    m = re.match(r"^((?:19|20)\d{2})?-?Q([1-4])$", s, re.IGNORECASE)
    if m:
        return (int(m[1] or 0), (int(m[2]) - 1) * 3 + 1, 0, 0, 0, 0)
    m = re.match(r"^([1-4])\s*분기$", s)
    if m:
        return (0, (int(m[1]) - 1) * 3 + 1, 0, 0, 0, 0)
    m = re.match(r"^(\d{1,2})\s*주차$", s)
    if m:
        return (0, 0, int(m[1]), 0, 0, 0)
    m = re.match(r"^((?:19|20)\d{2})-?W(\d{1,2})$", s, re.IGNORECASE)
    if m:
        return (int(m[1]), 0, int(m[2]), 0, 0, 0)
    m = re.match(r"^((?:19|20)\d{2})$", s)
    if m:
        return (int(m[1]), 0, 0, 0, 0, 0)
    return None


def _hangul(text) -> bool:
    return bool(re.search(r"[가-힣]", str(text or "")))


def _units(text: str) -> float:
    return sum(0.5 if ord(c) < 128 else 1.0 for c in text)


def _cut_units(text: str, most: float) -> str:
    if _units(text) <= most:
        return text
    out, used = [], 0.0
    for c in text:
        w = 0.5 if ord(c) < 128 else 1.0
        if used + w > most - 1:
            break
        out.append(c)
        used += w
    return "".join(out).rstrip() + "…"


_CLAUSE = re.compile(r"[,，;；:：(（—]|\.(?=\s|$)|\s그리고\s|하고(?=[\s,，.]|$)|하며(?=[\s,，.]|$)|한 뒤\s|후에\s")
_CITE = re.compile(r"\[\d{1,3}(?:\s*,\s*\d{1,3})*\]")
_IMG = re.compile(r"\{\{img:[^}]*\}\}")
_MARKER = re.compile(r"^\s*(?:[-*+•▪◦]\s+|\d{1,3}[.)]\s+|\(\d{1,3}\)\s+|[①-⑳]\s*|#{1,6}\s+)")


def clip(text, units: float = 20.0) -> str:
    """A label of the answer: first clause, no marks, at most `units` display units (a Hangul counts 1, an ASCII 0.5)."""
    s = _IMG.sub("", str(text or ""))
    s = md.plain(s.replace("\n", " "))
    s = _CITE.sub("", s)
    s = _MARKER.sub("", s).strip()
    for found in _CLAUSE.finditer(s):
        if len(s[:found.start()].strip()) >= 4:
            s = s[:found.start()]
            break
    s = re.sub(r"\s+", " ", s).strip(" \t.,;:·-–—")
    return _cut_units(s, units)


def _whole(text, units: float = 24.0) -> str:
    """A chart label: the words as they are, cut to `units`."""
    return _cut_units(re.sub(r"\s+", " ", str(text)).strip(), units)


def fmt(value) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    value = round(float(value), 10)
    return str(int(value)) if value == int(value) and abs(value) < 1e15 else f"{value:.10g}"


def _shown(value) -> str:
    """A cell as written (a number grouped as the page groups it)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return format(value, ",")
    return str(value)


# --- sanitising the words that go into a drawing ---------------------------------------------------------------

def s_diagram(text: str) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    s = s.replace("|", "/")
    s = re.sub(r"->|~>|\.\.>", "→", s)
    if s.startswith("["):
        s = "(" + s[1:]
    s = re.sub(r"\s*([#@])(\S+)\s*$", lambda m: " " + {"#": "＃", "@": "＠"}[m[1]] + m[2], s)
    s = re.sub(r"^(제목|title)\s*:", lambda m: m[1] + "：", s, flags=re.IGNORECASE)
    if s.startswith(("//", "%%")):
        s = "／" + s[2:]
    return s.strip() or "·"


def s_mermaid(text: str) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    s = re.sub(r'["`;{}]', "", s).replace("%%", "")
    s = s.replace(":", "：").replace("--", "–").replace("<", "‹").replace(">", "›")
    return s.strip() or "·"


def _ident(text: str) -> str:
    return re.sub(r"[^\w가-힣]", "_", str(text)).strip("_") or "x"


# --- columns -------------------------------------------------------------------------------------------------------

def _secret(name) -> bool:
    from .ingest import sensitive_column

    return sensitive_column(str(name))


class Col:
    __slots__ = ("name", "kind", "cells", "nums", "unit", "distinct", "secret", "idx")

    def __init__(self, name, idx):
        self.name, self.idx = str(name), idx
        self.kind, self.cells, self.nums, self.unit, self.distinct, self.secret = "text", [], [], "", 0, False


def _empty(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip() in ("", "-", "–", "—", "N/A", "n/a", "NA", "null", "None"))


def _number(value):
    """(ok, number or None): None for empty, the number visuals.to_number reads, ok False when it refuses."""
    try:
        number = visuals.to_number(value)
        if number is not None and not math.isfinite(number):
            return False, None
        return True, number
    except (ValueError, TypeError, OverflowError):
        return False, None


def _header_unit(name: str) -> str:
    m = re.search(r"[(（\[]\s*([^)）\]]{1,6})\s*[)）\]]\s*$", name)
    if m:
        return m[1].strip()
    if re.search(r"(?:_pct|_percent)$|비율$|율$|%$", name):
        return "%"
    m = re.search(r"_(ms|sec|kg|km|usd|krw)$", name, re.IGNORECASE)
    return m[1].lower() if m else ""


def _unit_of(name: str, cells: list) -> str:
    units = set()
    for v in cells:
        if isinstance(v, str):
            m = _NUM.fullmatch(v.strip())
            if m:
                units.add((m[1] or "") + (m[2] or ""))
    return units.pop() if len(units) == 1 and units != {""} else (_header_unit(name) if not units - {""} else "")


def _mixed_units(name: str, cells: list) -> bool:
    """A bare cell can inherit the header's unit but not an adjacent cell's unit."""
    header = _header_unit(name)
    units = {header} if header else set()
    for value in cells:
        m = _NUM.fullmatch(value.strip()) if isinstance(value, str) else None
        unit = (m[1] or "") + (m[2] or "") if m else ""
        units.add(unit or header)
    return len(units) > 1


def _plausible_time_numbers(nums: list) -> bool:
    for v in nums:
        if v is None:
            continue
        if isinstance(v, float) and v != int(v):
            return False
        v = int(v)
        if not (1 <= v <= 53 or 1900 <= v <= 2200 or 190001 <= v <= 220012 or 19000101 <= v <= 22001231):
            return False
    return True


def _consecutive(nums: list) -> bool:
    vals = [v for v in nums if v is not None]
    return len(vals) >= 2 and all(isinstance(v, (int, float)) and v == int(v) for v in vals) \
        and [int(v) for v in vals] == list(range(int(vals[0]), int(vals[0]) + len(vals))) and int(vals[0]) in (0, 1)


def _is_time_col(name: str, real: list, numeric: bool) -> bool:
    # A duration in milliseconds is a measure even when every value is also a valid week number.
    if numeric and _unit_of(name, real).lower() in {"ns", "μs", "µs", "us", "ms", "sec", "s", "초", "밀리초"}:
        return False
    named = bool(TIME_NAME.search(name)) and not (is_time_value(name.strip()) or _SPARK.match(name.strip()))
    nums = [_number(v)[1] for v in real] if numeric else []
    if all(is_time_value(v) for v in real):
        if any(not re.fullmatch(r"\d+", str(v).strip()) for v in real):
            return True  # "2024-01", "3월", "Q1": a time whatever the column is called
        return named and _plausible_time_numbers(nums)
    if named:
        if numeric:
            return _plausible_time_numbers(nums) and not all(isinstance(v, float) and v != int(v) for v in nums if v is not None)
        return True
    return False


def analyze(columns, rows) -> list[Col]:
    """Typed columns of up to MAX_COLUMNS columns and MAX_ROWS rows (design B.2)."""
    cols = []
    rows = rows[:MAX_ROWS]
    for i, name in enumerate(list(columns)[:MAX_COLUMNS]):
        col = Col(name, i)
        col.cells = [r[i] if isinstance(r, (list, tuple)) and i < len(r) else None for r in rows]
        real = [v for v in col.cells if not _empty(v)]
        col.secret = _secret(col.name)
        col.distinct = len({str(v) for v in real})
        checks = [_number(v) for v in real]
        numeric = bool(real) and all(ok for ok, _ in checks) and not any(isinstance(v, bool) for v in real)
        if numeric:
            col.nums = [None if _empty(v) else _number(v)[1] for v in col.cells]
        if col.secret:
            col.kind = "secret"
        elif numeric and INDEX_NAME.match(col.name.strip()) and _consecutive(col.nums):
            col.kind = "index"
        elif ID_NAME.search(col.name):
            col.kind = "id"
        elif not real:
            col.kind = "empty"
        elif _is_time_col(col.name, real, numeric):
            col.kind = "time"
        elif any(all(rx.match(str(v).strip()) for v in real) for rx in _ORDINALS.values()):
            col.kind = "ordinal"
        elif numeric and _mixed_units(col.name, real):
            col.kind = "mixed"
        elif numeric:
            col.kind = "number"
            col.unit = _unit_of(col.name, real)
        else:
            col.kind = "category" if col.distinct <= 60 else "wide"
        cols.append(col)
    return cols


def _maxabs(col: Col) -> float:
    return max((abs(v) for v in col.nums if v is not None), default=0.0)


_MONEY = re.compile(r"매출|비용|이익|금액|원가|수익|가격|단가|손익|예산|급여|수당|revenue|cost|profit|price|amount|sales", re.IGNORECASE)
_COUNT = re.compile(r"(?:수|건|명|개|횟수)(?:\(.*\))?$|count|^n_|_cnt$|_count$", re.IGNORECASE)


def _family(col: Col) -> str:
    """What a measure means: money, a count, a rate, or its own unit; '' when nothing says (then it stands alone)."""
    if col.unit in ("%",):
        return "rate"
    if col.unit in ("원", "₩", "$", "달러") or _MONEY.search(col.name):
        return "money"
    if col.unit in ("건", "명", "개", "회") or _COUNT.search(col.name):
        return "count"
    return "unit:" + col.unit if col.unit else ""


def _compatible(a: Col, b: Col) -> bool:
    """One axis only for measures of one meaning: the same unit, or both money, or both counts. Without a unit the
    sizes must be within 10x; with a stated unit within SPREAD."""
    fa, fb = _family(a), _family(b)
    if a.unit != b.unit and not (fa == fb and fa in ("money", "count", "rate")):
        return False
    if not fa or fa != fb:
        return False
    x, y = _maxabs(a), _maxabs(b)
    limit = SPREAD if a.unit and a.unit == b.unit else 10
    return x == 0 or y == 0 or max(x, y) / min(x, y) <= limit


def _groups(measures: list[Col], most: int = 4) -> list[list[Col]]:
    """Measures that may share one axis (one unit, within SPREAD), in source order; at most `most` each."""
    out, left = [], list(measures)
    while left:
        group = [left.pop(0)]
        for col in list(left):
            if len(group) < most and _compatible(group[0], col):
                group.append(col)
                left.remove(col)
        out.append(group)
    return out


# --- the plan's parameters (design B.1) -------------------------------------------------------------------------

def params(level: str, forced: bool, target, settings: dict | None, want) -> dict:
    settings = settings or {}
    top = settings.get("visual_max")
    top = top if type(top) is int and 1 <= top <= MAX_FIGURES else DEFAULT_MAX
    if forced:
        return dict(name="forced", T=.20, N=1 if target else MAX_FIGURES, rows=2, max_rows=60, line_rows=500, steps=2,
                    chain=2, dates=2, msgs=1, trans=1, tree=(3, 1), items=2, cap=12, prose=None, kpi=True, bars=True,
                    diagrams=3)
    if level == "less":
        return dict(name="less", T=.75, N=1, rows=4, max_rows=30, line_rows=30, steps=4, chain=4, dates=4, msgs=3,
                    trans=3, tree=(6, 2), items=4, cap=9, prose=("procedure", "sequence"), kpi=False, bars=False,
                    diagrams=2)
    if level == "always":
        return dict(name="always", T=.35, N=min(MAX_FIGURES, top + 2), rows=2, max_rows=60, line_rows=500, steps=3,
                    chain=3, dates=3, msgs=2, trans=2, tree=(3, 2), items=3, cap=12, prose=None, kpi=True, bars=True,
                    diagrams=3)
    return dict(name="auto", T=.50, N=top, rows=3, max_rows=60, line_rows=500, steps=3, chain=3, dates=3, msgs=2,
                trans=2, tree=(4, 2), items=3, cap=9, prose=None, kpi=True, bars=True, diagrams=2)


# --- candidates -------------------------------------------------------------------------------------------------------

SOURCES = {"sql": lambda n: "SQL 결과", "md_table": lambda n: f"답의 표 {n + 1}", "list": lambda n: "답의 글",
           "text": lambda n: "답의 글", "fence": lambda n: f"모델 그림 {n + 1}"}


class Ctx:
    def __init__(self, text, result, chart, question, P, types, forced, target, want):
        self.text, self.result, self.chart, self.question = text, result, chart, str(question or "")
        self.P, self.types, self.forced, self.target, self.want = P, types, forced, target, want
        self.ko = _hangul(text) if text.strip() else (_hangul(self.question) if self.question.strip() else True)
        self.t0 = _now()
        self.late = False
        self.list_tables = []  # validated numeric lists, shared by explicitly chosen charts

    def over(self) -> bool:
        if _now() - self.t0 > BUDGET:
            self.late = True
            return True
        return False

    def cap(self, ko: str, en: str) -> str:
        return ko if self.ko else en


def _where(name: str, n: int = 0) -> dict:
    return {"from": name, "n": n, "label": SOURCES[name](n)}


def cand(ctx: Ctx, type_: str, source: dict, caption: str, payload: dict, base: float, why: str, *, comfy=False,
         clipped=False, cut=0.0, flat=False, lang=None, text=None, sig=None, base_key=None) -> dict:
    kind = KIND_OF.get(type_, "chart")
    raw = BASE[base_key or type_] + (.05 if comfy else 0) - (.15 if clipped else 0) - (.10 if cut > .3 else 0) - (.20 if flat else 0)
    out = {"kind": kind, "type": type_, "category": CATEGORY_OF[type_], "caption": caption, "source": source,
           "_raw": raw, "_w": WEIGHT[source["from"]], "_why": why, "_sig": sig, **payload}
    if kind == "diagram":
        out["lang"], out["text"] = lang, text
    return out


def _spec(type_: str, title: str, x: list, series: list, xname: str, xv=None, folded=None) -> dict:
    spec = {"type": type_, "title": title, "x": x, "series": series, "xname": xname}
    if xv is not None:
        spec["xv"] = xv
    if folded:
        spec["folded"] = folded
    return spec


def _flat(values: list) -> bool:
    nums = [v for v in values if v is not None]
    if len(nums) < 2:
        return False
    if len(set(nums)) == 1:
        return True
    total = sum(abs(v) for v in nums)
    return total > 0 and max(abs(v) for v in nums) / total > .95 and len(nums) >= 3


def _sig(spec: dict):
    """The data of a chart whatever its kind or row order: each series as its sorted (label, value) pairs."""
    labels = list(map(str, spec["x"]))
    return json.dumps(sorted([s["name"], sorted(zip(labels, map(str, s["values"])))] for s in spec["series"]),
                      sort_keys=True, ensure_ascii=False, default=str)


# --- tables: SQL results and Markdown tables ------------------------------------------------------------------

class Tab:
    def __init__(self, columns, rows, src: dict, truncated=False):
        self.columns = [str(c) for c in columns][:MAX_COLUMNS]
        self.total = len(rows)
        self.rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in rows[:MAX_ROWS]]
        self.src = src
        self.cols = analyze(self.columns, self.rows)
        self.R = len(self.rows)
        self.cut = truncated or self.total > MAX_ROWS or len(columns) > MAX_COLUMNS


def _suffix(ctx: Ctx, tab: Tab, extra: str = "") -> str:
    bits = []
    if tab.cut:
        bits.append(ctx.cap(f"앞 {tab.R}행 기준", f"first {tab.R} rows"))
    if extra:
        bits.append(extra)
    return (" · " + " · ".join(bits)) if bits else ""


def shapes(ctx: Ctx, tab: Tab, mk_ok: bool = True, wide_ok: bool = True) -> tuple[list[dict], str | None]:
    """S1..S10 of design B.3 for one typed table: (candidates, why none when empty)."""
    P, cols, R, src = ctx.P, tab.cols, tab.R, tab.src
    from_sql = src["from"] == "sql"
    measures = [c for c in cols if c.kind == "number"]
    labels = [c for c in cols if c.kind in ("time", "ordinal", "category")]
    if not labels:
        ids = [c for c in cols if c.kind == "id" and 1 < c.distinct <= 60]
        if ids and not measures:
            labels = ids[:1]
    if not labels and any(c.secret for c in cols) and not measures:
        return [], "건너뜀: 민감한 열"
    if R == 0:
        return [], "건너뜀: 0행"
    out: list[dict] = []
    if from_sql and (er := _er_sql(ctx, tab)):   # S2 first: one relation is a row too
        return [er], None
    # S1: one row, several measures
    if R == 1:
        if len(measures) >= 2:
            tiles = [{"label": c.name, "value": _shown(tab.rows[0][c.idx])} for c in measures[:6]]
            out.append(cand(ctx, "kpi", src, ctx.cap("핵심 수치", "Key figures"), {"tiles": tiles}, 0,
                            f"1행, 숫자 {len(measures)}개 → 숫자 타일", sig=json.dumps(tiles, sort_keys=True, ensure_ascii=False)))
            return out, None
        return [], "건너뜀: 1행"
    if not measures:
        made = _text_table(ctx, tab)
        if made:
            return [made], None
        return [], ("건너뜀: 민감한 열" if any(c.secret for c in cols) else "건너뜀: 숫자 열이 없음")
    periods = [c for c in measures if _SPARK.match(c.name.strip())]
    if len(periods) >= 4:  # months or years as columns: one sparkline per row, not one series per month
        measures = [c for c in measures if c not in periods]
        if not measures:
            wide = _wide(ctx, tab) if from_sql and R >= 3 else None
            return ([wide], None) if wide else ([], "건너뜀: 열이 시기로만 되어 있음")
    twin = [c for c in labels if c.kind in ("time", "category", "ordinal")]
    pivot = None
    if len(twin) >= 2 and len(measures) >= 1:
        pivot = _pivot(ctx, tab, twin, measures[0])
    if pivot:
        out.append(pivot)
    elif twin:
        main = next((c for c in twin if c.kind == "time"), twin[0])
        found, why = _one_label(ctx, tab, main, measures)
        out += found
        if not found and why:
            return [], why
    else:
        found, why = _no_label(ctx, tab, measures, cols, labels)
        out += found
        if not found:
            return [], why
    # secondary: a wide table also gets the table with bars
    if from_sql and wide_ok and len(tab.columns) >= 5 and len([c for c in cols if c.kind == "number"]) >= 2 and R >= 3 \
            and not any(c["type"] == "table" for c in out):
        extra = _wide(ctx, tab)
        if extra:
            out.append(extra)
    return out, None


def _text_table(ctx: Ctx, tab: Tab):
    """A table with no measure: a time column and a text column are a timeline; a step number (or '1단계') and a
    text column are a procedure."""
    P = ctx.P
    texts = [c for c in tab.cols if c.kind in ("category", "wide")]
    time_col = next((c for c in tab.cols if c.kind == "time"), None)
    if time_col is not None and texts and not any(c.kind == "number" for c in tab.cols):
        said = texts[0]
        rows = [(str(r[time_col.idx]).strip(), str(r[said.idx]).strip()) for r in tab.rows
                if not _empty(r[time_col.idx]) and not _empty(r[said.idx])]
        periods = list(dict.fromkeys(d for d, _ in rows))
        if len(periods) < P["dates"]:
            return None
        keys = [time_key(d) for d in periods]
        if all(k is not None for k in keys):
            periods = [periods[j] for j in sorted(range(len(periods)), key=lambda j: (keys[j], j))]
        kept = periods[:12]
        events = {d: [t for dd, t in rows if dd == d][:3] for d in kept}

        def build(units):
            return "\n".join(["timeline"] + [f"  {s_mermaid(d)} : " + " : ".join(s_mermaid(clip(e, units + 6)) or "·" for e in events[d]) for d in kept])

        text, _ = _mk_diagram(ctx, build, "mermaid")
        if text is None:
            return None
        n = len(kept)
        return cand(ctx, "timeline", tab.src, ctx.cap(f"일정 {n}개 시점", f"Schedule, {n} dates"), {}, 0, f"날짜 {n}개 → 타임라인",
                    lang="mermaid", text=text, comfy=4 <= n <= 8, clipped=len(periods) > 12, sig=text)
    order = next((c for c in tab.cols if c.kind in ("index", "ordinal") and (c.kind == "index" or _ORDINALS["step"].match(str(c.cells[0]).strip()))), None)
    if order is not None and texts and tab.src["from"] == "md_table":
        said = next((c for c in texts if c is not order), None)
        if said is None:
            return None
        steps = [str(r[said.idx]).strip() for r in tab.rows if not _empty(r[said.idx])]
        if len(steps) < P["steps"]:
            return None
        cap = P["cap"]

        def build(units):
            nodes, edges, focal, folded = _steps_to_flow(ctx, steps, units, cap)
            build.folded = folded
            return _flow_text(nodes, edges, focal)

        build.folded = 0
        text, _ = _mk_diagram(ctx, build, "diagram")
        if text is None:
            return None
        n = len(steps)
        cap_text = ctx.cap(f"절차 {n}단계", f"Process, {n} steps")
        return cand(ctx, "flow", tab.src, cap_text, {}, 0, f"순서 {n}단계 표 → 흐름도", lang="diagram", text=text,
                    comfy=4 <= n <= 7, clipped=bool(build.folded), sig=text)
    return None


def _er_sql(ctx: Ctx, tab: Tab):
    names = {c.lower(): i for i, c in enumerate(tab.columns)}
    forms = [("left_table", "left_column", "right_table", "right_column", False),
             ("from_table", "from_column", "to_table", "to_column", True),
             ("table", "column", "ref_table", "ref_column", True)]
    for a, ac, b, bc, flip in forms:
        if all(k in names for k in (a, ac, b, bc)):
            pairs = []
            for row in tab.rows:
                get = lambda k: "" if row[names[k]] is None else str(row[names[k]]).strip()
                ta, ca, tb, cb = get(a), get(ac), get(b), get(bc)
                if ta and tb:
                    pairs.append((tb, cb, ta, ca) if flip else (ta, ca, tb, cb))
            pairs = list(dict.fromkeys(pairs))
            if not pairs:
                return None
            degree: dict[str, int] = {}
            for x, _, y, _ in pairs:
                degree[x] = degree.get(x, 0) + 1
                degree[y] = degree.get(y, 0) + 1
            keep = sorted(degree, key=lambda k: (-degree[k], k))[:12]
            shown = [p for p in pairs if p[0] in keep and p[2] in keep]
            left = len(degree) - len(keep)
            lines = ["erDiagram"] + [f'  {_ident(x)} ||--o{{ {_ident(y)} : "{s_mermaid(f"{xc} = {yc}") if xc or yc else "관계"}"' for x, xc, y, yc in shown]
            text = "\n".join(lines)
            if not _drawable("mermaid", text):
                return None
            more = ctx.cap(f" · 외 {left}개 테이블", f" · {left} more tables") if left > 0 else ""
            return cand(ctx, "er", tab.src, ctx.cap(f"테이블 관계 {len(shown)}개", f"{len(shown)} table relations") + more,
                        {}, 0, f"{len(shown)}개 관계 → 관계도", lang="mermaid", text=text, base_key="er_sql", comfy=len(shown) <= 12,
                        sig=text)
    return None


def _label_strings(tab: Tab, col: Col) -> list[str]:
    return ["" if _empty(v) else str(v).strip() for v in col.cells]


def _sorted_time(labels: list[str]):
    """Indexes in time order when every label parses, else None."""
    keys = [time_key(s) for s in labels]
    if any(k is None for k in keys):
        return None
    return sorted(range(len(labels)), key=lambda i: (keys[i], i))


def _one_label(ctx: Ctx, tab: Tab, lab: Col, measures: list[Col]) -> tuple[list[dict], str | None]:
    P, R, src = ctx.P, tab.R, tab.src
    names = _label_strings(tab, lab)
    pairs = [i for i, s in enumerate(names) if s]
    if len({names[i] for i in pairs}) != len(pairs):
        return [], "건너뜀: 같은 항목이 여러 행"
    if len(pairs) < 2:
        return [], f"건너뜀: {len(pairs)}행뿐"
    groups = _groups(measures)
    whole = _total_split(measures, pairs) if len(measures) >= 3 and lab.kind != "time" else None
    if whole:   # parts and their total column: one stacked bar, whatever the sizes
        groups = [whole] + [g for g in _groups([m for m in measures if m not in whole and m.name != "합계"])]
    out = []
    time_like = lab.kind == "time"
    before_after = (len(pairs) == 2 and P["name"] != "less" and (all(_AFTER.search(names[i]) for i in pairs) or time_like))
    note = ""
    first = groups[0]
    for gi, group in enumerate(groups[:2] if P["name"] in ("always", "forced") else groups[:1]):
        idx = pairs
        if time_like and not before_after:
            order = _sorted_time([names[i] for i in pairs])
            if order is not None:
                idx = [pairs[j] for j in order]
        # which chart
        single = group[0]
        series_ = lambda cols_, rows_: [{"name": c.name, "values": [c.nums[i] for i in rows_]} for c in cols_]
        label = lab.name
        suffix = _suffix(ctx, tab)
        if before_after:
            if R < 2:
                continue
            x = [_whole(names[i]) for i in idx]
            spec = _spec("bar", "", x, series_(group, idx), label)
            cap = ctx.cap(f"{label}별 {', '.join(c.name for c in group)}", f"{', '.join(c.name for c in group)} by {label}")
            spec["title"] = cap
            out.append(cand(ctx, "bar", src, cap + suffix, {"spec": spec}, 0, f"2행, 전/후 → 막대 그래프",
                            base_key="before_after", comfy=True, flat=_flat(single.nums), sig=_sig(spec)))
            continue
        if time_like:
            if len(idx) < P["rows"]:
                if not out:
                    return out, f"건너뜀: 시기가 {len(idx)}개뿐(최소 {P['rows']}개)"
                continue
            use = idx[:P["line_rows"]]
            area = any(_CUM.search(c.name) for c in group) and all(v is None or v >= 0 for c in group for v in c.nums)
            type_ = "area" if area else "line"
            spec = _spec(type_, "", [_whole(names[i], 24 if len(use) <= 12 else 12) for i in use], series_(group, use), label)
            cap = ctx.cap(f"{label}별 {', '.join(c.name for c in group)} 추이", f"{', '.join(c.name for c in group)} over {label}")
            spec["title"] = cap
            more = len(idx) > len(use)
            out.append(cand(ctx, type_, src, cap + _suffix(ctx, tab, ctx.cap(f"앞 {len(use)}개 시점", f"first {len(use)} points") if more else ""),
                            {"spec": spec}, 0, f"{len(use)}행, 시간+값 → {MADE[type_]}", base_key=type_ if area else "line",
                            comfy=4 <= len(use) <= 20, clipped=more, flat=_flat(single.nums), sig=_sig(spec)))
            if gi == 1:
                out[-1]["_raw"] -= .05
                out[-1]["_slot"] = 1
            continue
        # category / ordinal bars
        if len(idx) < P["rows"] or len(idx) > P["max_rows"]:
            if len(idx) > P["max_rows"]:
                if not out:
                    return out, f"건너뜀: {len(idx)}행은 막대로 그리기엔 많음"
            elif not out:
                return out, f"건너뜀: {len(idx)}행뿐(최소 {P['rows']}행)"
            continue
        # parts of a whole
        donut = False
        if len(group) == 1 and lab.kind == "category" and 2 <= len(idx) <= 8 and gi == 0:
            vals = [group[0].nums[i] for i in idx]
            if all(v is not None and v >= 0 for v in vals):
                total = sum(vals)
                donut = bool(_PARTS.search(group[0].name) or 99 <= total <= 101 or .99 <= total <= 1.01)
        if donut:
            x = [names[i] for i in idx]
            values = [group[0].nums[i] for i in idx]
            fx, fv, folded = chart_layer.fold(x, values)
            fx = [_whole(s) for s in fx]
            spec = _spec("donut", "", fx, [{"name": group[0].name, "values": fv}], label, folded=folded or None)
            cap = ctx.cap(f"{group[0].name} 구성", f"{group[0].name} share")
            spec["title"] = cap
            out.append(cand(ctx, "donut", src, cap + _suffix(ctx, tab), {"spec": spec}, 0, f"{len(idx)}행, 구성비 → 도넛",
                            comfy=3 <= len(idx) <= 6, flat=_flat(fv), sig=_sig(spec)))
            continue
        # stacked: parts that add up to a total column
        stacked = None
        if whole is not None and group is whole:
            stacked = whole
        elif len(group) >= 3:
            stacked = _total_split(group, idx)
        if stacked:
            group = stacked
        order = list(idx)
        if lab.kind == "category":
            order.sort(key=lambda i: (-(group[0].nums[i] if group[0].nums[i] is not None else float("-inf")), i))
        top = order[:20]
        rest = len(order) - len(top)
        x = [_whole(names[i], 24 if len(top) <= 12 else 12) for i in top]
        type_ = "stacked" if stacked else "bar"
        spec = _spec(type_, "", x, series_(group, top), label)
        cap = ctx.cap(f"{label}별 {', '.join(c.name for c in group)}", f"{', '.join(c.name for c in group)} by {label}")
        spec["title"] = cap
        out.append(cand(ctx, type_, src, cap + _suffix(ctx, tab, ctx.cap(f"상위 20개, 외 {rest}개", f"top 20, {rest} more") if rest else ""),
                        {"spec": spec}, 0, f"{len(idx)}행, {'순서 있는 항목' if lab.kind == 'ordinal' else '항목'}+값 → {MADE[type_]}",
                        base_key="stacked" if stacked else "bar", comfy=4 <= len(top) <= 20, clipped=bool(rest),
                        flat=_flat(group[0].nums if not stacked else [sum(v or 0 for v in (c.nums[i] for c in group)) for i in idx]),
                        sig=_sig(spec)))
        if gi == 1:
            out[-1]["_raw"] -= .05
            out[-1]["_slot"] = 1
    # a wide result also gets the table with bars (decided by the caller)
    return out, None if out else "건너뜀: 그릴 수 있는 모양이 아님"


def _total_split(group: list[Col], idx: list[int]):
    for j, total in enumerate(group):
        parts = [c for k, c in enumerate(group) if k != j]
        if len(parts) < 2:
            continue
        ok = True
        for i in idx:
            vals = [c.nums[i] for c in parts]
            t = total.nums[i]
            if t is None or any(v is None or v < 0 for v in vals) or abs(sum(vals) - t) > 1e-6 * max(1.0, abs(t)):
                ok = False
                break
        if ok:
            return parts
    return None


def _pivot(ctx: Ctx, tab: Tab, twin: list[Col], measure: Col):
    """S7: long form, two label columns and one measure."""
    a, b = twin[0], twin[1]
    A, B = _label_strings(tab, a), _label_strings(tab, b)
    rows = [i for i in range(tab.R) if A[i] and B[i]]
    if len(rows) < 3 or not (len(set(A)) < len(rows) or len(set(B)) < len(rows)):
        return None
    if len({(A[i], B[i]) for i in rows}) != len(rows):
        return None
    time_col, other = (a, b) if a.kind == "time" else (b, a) if b.kind == "time" else (None, None)
    P = ctx.P
    if time_col is not None:
        T, O = (A, B) if time_col is a else (B, A)
        xs = list(dict.fromkeys(T[i] for i in rows))
        order = _sorted_time(xs)
        if order is not None:
            xs = [xs[j] for j in order]
        if len(xs) < P["rows"] or len(xs) > P["line_rows"]:
            return None
        total: dict[str, float] = {}
        for i in rows:
            total[O[i]] = total.get(O[i], 0) + abs(measure.nums[i] or 0)
        names = sorted(total, key=lambda k: (-total[k], k))[:8]
        dropped = len(total) - len(names)
        cell = {(T[i], O[i]): measure.nums[i] for i in rows}
        series = [{"name": n, "values": [cell.get((x, n)) for x in xs]} for n in names]
        spec = _spec("line", "", [_whole(x, 24 if len(xs) <= 12 else 12) for x in xs], series, time_col.name)
        cap = ctx.cap(f"{time_col.name}별 {other.name}의 {measure.name} 추이", f"{measure.name} by {other.name} over {time_col.name}")
        spec["title"] = cap
        more = ctx.cap(f"외 {dropped}개 계열 제외", f"{dropped} more series left out") if dropped else ""
        return cand(ctx, "line", tab.src, cap + _suffix(ctx, tab, more), {"spec": spec}, 0,
                    f"{len(rows)}행, 시간+구분+값 → 선 그래프({len(names)}개 계열)", base_key="pivot", comfy=4 <= len(xs) <= 20,
                    clipped=bool(dropped), sig=_sig(spec))
    # no time: stacked bars, x = the label with more distinct values (up to 20)
    xa, xb = len(set(A[i] for i in rows)), len(set(B[i] for i in rows))
    (X, XC, S, SC) = (A, a, B, b) if xa >= xb else (B, b, A, a)
    xs = list(dict.fromkeys(X[i] for i in rows))
    if not 2 <= len(xs) <= 20:
        return None
    total = {}
    for i in rows:
        total[S[i]] = total.get(S[i], 0) + abs(measure.nums[i] or 0)
    names = sorted(total, key=lambda k: (-total[k], k))[:8]
    dropped = len(total) - len(names)
    cell = {(X[i], S[i]): measure.nums[i] for i in rows}
    series = [{"name": n, "values": [cell.get((x, n)) for x in xs]} for n in names]
    if len(series) < 2 or any(v is not None and v < 0 for s in series for v in s["values"]):
        return None
    spec = _spec("stacked", "", [_whole(x, 24 if len(xs) <= 12 else 12) for x in xs], series, XC.name)
    cap = ctx.cap(f"{XC.name}별 {SC.name}의 {measure.name}", f"{measure.name} by {XC.name} and {SC.name}")
    spec["title"] = cap
    more = ctx.cap(f"외 {dropped}개 계열 제외", f"{dropped} more series left out") if dropped else ""
    return cand(ctx, "stacked", tab.src, cap + _suffix(ctx, tab, more), {"spec": spec}, 0,
                f"{len(rows)}행, 구분 2개+값 → 누적 막대", base_key="pivot", comfy=4 <= len(xs) <= 20, clipped=bool(dropped), sig=_sig(spec))


def _no_label(ctx: Ctx, tab: Tab, measures: list[Col], cols: list[Col], labels: list[Col]):
    P, R, src = ctx.P, tab.R, tab.src
    real = [c for c in measures if c.kind == "number"]
    if len(real) >= 2 and R >= 8:
        x, y = real[0], real[1]
        pts = [(x.nums[i], y.nums[i]) for i in range(R) if x.nums[i] is not None and y.nums[i] is not None][:500]
        if len(pts) >= 8:
            xv = [p[0] for p in pts]
            spec = _spec("scatter", "", [fmt(v) for v in xv], [{"name": y.name, "values": [p[1] for p in pts]}], x.name, xv=xv)
            cap = ctx.cap(f"{x.name}와 {y.name}의 관계", f"{y.name} vs {x.name}")
            spec["title"] = cap
            return [cand(ctx, "scatter", src, cap + _suffix(ctx, tab), {"spec": spec}, 0, f"{len(pts)}행, 숫자 2개 → 산점도",
                         comfy=True, sig=_sig(spec))], None
    if len(real) == 1 and R >= 10:
        values = [v for v in real[0].nums if v is not None]
        hist = _histogram(values)
        if hist is None:
            return [], "건너뜀: 값이 모두 같음"
        labels_, counts = hist
        spec = _spec("bar", "", labels_, [{"name": ctx.cap("건수", "count"), "values": counts}], real[0].name)
        cap = ctx.cap(f"{real[0].name} 분포 ({len(values)}건)", f"{real[0].name} distribution (n={len(values)})")
        spec["title"] = cap
        return [cand(ctx, "histogram", src, cap + _suffix(ctx, tab), {"spec": spec}, 0, f"{len(values)}행, 숫자 1개 → 분포 막대",
                     comfy=5 <= len(counts) <= 12, flat=_flat(counts), sig=_sig(spec))], None
    wide = _wide(ctx, tab) if src["from"] == "sql" and len(tab.columns) >= 5 and len(real) >= 2 and R >= 3 else None
    if wide:
        return [wide], None
    if len(real) >= 2 and R < 8:
        return [], f"건너뜀: {R}행뿐(최소 8행)"
    return [], f"건너뜀: {R}행뿐(최소 10행)" if len(real) == 1 else "건너뜀: 그릴 수 있는 모양이 아님"


def _histogram(values: list):
    lo, hi = min(values), max(values)
    if lo == hi:
        return None
    bins = min(12, math.ceil(math.sqrt(len(values))))
    raw = (hi - lo) / bins
    if not math.isfinite(raw) or raw < 1e-300:
        return None
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if raw <= m * mag + 1e-12)
    start = math.floor(lo / step + 1e-12) * step
    nb = max(1, math.ceil((hi - start) / step - 1e-12))
    while nb > 12:
        step *= 2
        start = math.floor(lo / step + 1e-12) * step
        nb = max(1, math.ceil((hi - start) / step - 1e-12))
    counts = [0] * nb
    for v in values:
        counts[min(int((v - start) // step + 1e-12), nb - 1)] += 1
    labels = [f"{fmt(start + i * step)}–{fmt(start + (i + 1) * step)}" for i in range(nb)]
    return labels, counts


def _wide(ctx: Ctx, tab: Tab):
    """S10: many columns, a table with data bars (and a sparkline per row for a run of period columns)."""
    cols = [c for c in tab.cols if c.kind != "secret"]
    measures = [c for c in cols if c.kind == "number"]
    if len(measures) < 2 or tab.R < 3:
        return None
    spark = [c for c in measures if _SPARK.match(c.name.strip())]
    if len(spark) < 4:
        spark = []
    pool = [c for c in measures if c not in spark and all(v is None or v >= 0 for v in c.nums)]

    def spread(c):
        top = _maxabs(c) or 1.0
        vals = [(v or 0) / top for v in c.nums]
        mean = sum(vals) / len(vals)
        return sum((v - mean) ** 2 for v in vals) / len(vals)

    bars = sorted(pool, key=lambda c: (-spread(c), c.idx))[:4]
    if not bars and not spark:
        return None
    keep = [c for c in tab.cols if c.kind != "secret"]
    pos = {c.idx: k for k, c in enumerate(keep)}
    rows = [[_cellout(tab.rows[r][c.idx]) for c in keep] for r in range(min(tab.R, 30))]
    table = {"columns": [c.name for c in keep], "rows": rows, "bars": sorted(pos[c.idx] for c in bars),
             "spark": sorted(pos[c.idx] for c in spark)}
    cap = ctx.cap("수치 열을 막대로 본 표", "Table with data bars") if bars else ctx.cap("추이를 줄마다 본 표", "Table with sparklines")
    return cand(ctx, "table", tab.src, cap + _suffix(ctx, tab), {"table": table}, 0,
                f"{len(keep)}열 {tab.R}행 → 데이터 막대 표", comfy=3 <= tab.R <= 30,
                sig=json.dumps(table, sort_keys=True, ensure_ascii=False, default=str))


def _cellout(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value if not (isinstance(value, float) and (math.isnan(value) or math.isinf(value))) else None
    if value is None or isinstance(value, bool):
        return value
    return str(value)[:200]


def _same_table(columns, rows, result) -> bool:
    """A Markdown table that only repeats the SQL result (same columns case-folded, same first rows)."""
    rc = [str(c).strip().casefold() for c in result.get("columns") or []]
    if [str(c).strip().casefold() for c in columns] != rc or not rc:
        return False
    for mine, theirs in zip(rows[:20], (result.get("rows") or [])[:20]):
        for a, b in itertools.zip_longest(mine, list(theirs), fillvalue=None):
            ok1, x = _number(a)
            ok2, y = _number(b)
            if ok1 and ok2 and x is not None and y is not None:
                if abs(x - y) > 1e-9 * max(1.0, abs(x)):
                    return False
            elif str("" if a is None else a).strip() != str("" if b is None else b).strip():
                return False
    return len(rows[:20]) == len((result.get("rows") or [])[:20])


# --- prose ------------------------------------------------------------------------------------------------------------

_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$|^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")


def prose_lines(text: str) -> list[tuple[int, str]]:
    """(index, line) of the lines that are neither code, table rows nor quotes; long lines are skipped."""
    lines = md._lines(text)
    out, i = [], 0
    while i < len(lines):
        fence = md._fence_at(lines, i)
        if fence:
            i = fence[2]
            continue
        line = lines[i]
        if line.strip() and not _TABLE_ROW.match(line) and not line.lstrip().startswith(">") and len(line) <= MAX_LINE_CHARS:
            out.append((i, line))
        i += 1
    return out[:MAX_LINES * 5]


def _plain_line(line: str) -> str:
    s = _IMG.sub("", line)
    s = md.plain(s)
    return _CITE.sub("", s).strip()


def _body(line: str) -> str:
    """The words of a line without its list marker or bold marks."""
    return _MARKER.sub("", _plain_line(line)).strip()


def _sentences(lines: list[tuple[int, str]]):
    for i, line in lines:
        body = _body(line)
        for part in re.split(r"(?<=[.!?。])\s+", body):
            part = part.strip()
            if part:
                yield i, part


# ---- procedures -----------------------------------------------------------------------------------------------------

_ORD_WORDS = ["첫째", "둘째", "셋째", "넷째", "다섯째", "여섯째", "일곱째", "여덟째", "아홉째", "열째"]
_MARK_LIST = [
    ("num", re.compile(r"^(?P<ind>\s?)(?:[-*+]\s+)?(?:\*\*)?(?P<n>\d{1,2})[.)](?:\*\*)?\s+(?P<t>\S.*)$")),
    ("paren", re.compile(r"^(?P<ind>\s?)(?:[-*+]\s+)?\((?P<n>\d{1,2})\)\s+(?P<t>\S.*)$")),
    ("circle", re.compile(r"^(?P<ind>\s?)(?:[-*+]\s+)?(?P<n>[①-⑳])\s*(?P<t>\S.*)$")),
    ("word", re.compile(r"^(?P<ind>\s?)(?:[-*+]\s+)?(?:\*\*)?(?P<n>첫째|둘째|셋째|넷째|다섯째|여섯째|일곱째|여덟째|아홉째|열째)(?:\*\*)?\s*[,.:)]?\s*(?P<t>\S.*)$")),
    ("step", re.compile(r"^(?P<ind>\s?)(?:[-*+]\s+)?(?:\*\*)?(?:(?P<n>\d{1,2})\s*단계|step\s*(?P<n2>\d{1,2}))(?:\*\*)?\s*[:.)\-–—]?\s*(?P<t>\S.*)$", re.IGNORECASE)),
]
_CUE_FIRST = re.compile(r"^(?:먼저|우선|처음에|처음으로|가장 먼저)[,\s]\s*")
_CUE_MID = re.compile(r"^(?:그다음에?|다음으로|이어서|그 후에?|그리고 나서|이후에|그런 다음|그 뒤에)[,\s]\s*")
_CUE_ORD = re.compile(r"^(?:첫째|둘째|셋째|넷째|다섯째|여섯째|일곱째|여덟째|아홉째|열째)[,\s]\s*")
_CUE_LAST = re.compile(r"^(?:마지막으로|끝으로|최종적으로|마침내)[,\s]\s*")
_BRANCH = re.compile(r"(.+?(?:이면|하면|라면|면|일 때|경우))\s*,?\s*(.+?)\s*[,，]\s*(그렇지 않으면|아니라면|아니면|else|otherwise)\s*,?\s*(.+)", re.IGNORECASE)
_IFWORD = re.compile(r"(?:이면|하면|라면|면|일 때|경우|아니면|그렇지 않으면|\bif\b|\belse\b)", re.IGNORECASE)


def _marker(line: str):
    for family, rx in _MARK_LIST:
        m = rx.match(line)
        if m:
            raw = m["n"] if family != "step" else (m["n"] or m["n2"])
            if family == "circle":
                num = ord(raw) - 0x2460 + 1
            elif family == "word":
                num = _ORD_WORDS.index(raw) + 1
            else:
                num = int(raw)
            return family, num, m["t"]
    return None


def _runs(lines: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    """Runs of items of one marker family numbered 1, 2, 3..; an indented line belongs to the item above."""
    runs, cur, family, last = [], [], None, 0
    for i, line in lines:
        mark = _marker(line)
        if mark and cur and mark[0] == family and mark[1] == last + 1:
            cur.append((i, mark[2]))
            last = mark[1]
            continue
        if mark and mark[1] == 1:
            if cur:
                runs.append(cur)
            cur, family, last = [(i, mark[2])], mark[0], 1
            continue
        if cur and line[:1] in " \t":
            continue
        if cur:
            runs.append(cur)
            cur, family, last = [], None, 0
    if cur:
        runs.append(cur)
    return runs


def _branch_of(text: str, cap_left: int):
    """(decision label, yes label, no label, yes edge, no edge) of a step that holds 'A면 X, 아니면 Y'."""
    m = _BRANCH.match(text)
    if m and cap_left >= 2:
        return m
    return None


def _flow_text(nodes: list[tuple[str, str, str]], edges: list[tuple[str, str, str]], focal: str | None) -> str:
    lines = []
    for ident, label, role in nodes:
        mark = (" @판단" if role == "decision" else "") + (" #강조" if ident == focal else "")
        lines.append(f"{ident}: {s_diagram(label)}{mark}")
    for a, b, label in edges:
        lines.append(f"{a} -> {b}" + (f": {s_diagram(label)}" if label else ""))
    return "\n".join(lines)


def _steps_to_flow(ctx: Ctx, steps: list[str], units: float, cap: int):
    """Nodes and edges of a procedure, with decision boxes for 'A면 X, 아니면 Y' steps."""
    kept = steps if len(steps) <= cap else steps[:cap - 1]
    folded = len(steps) - len(kept)
    nodes, edges, prev = [], [], []
    count = len(kept) + (1 if folded else 0)
    for k, step in enumerate(kept, 1):
        ident = f"s{k}"
        branch = _branch_of(step, cap - count) if " " in step else None
        if branch and _BRANCH.match(step):
            m = _BRANCH.match(step)
            cond, yes, word, no = clip(m[1], units), clip(m[2], units), m[3], clip(m[4], units)
            if cond and yes and no:
                d, y, n = ident, f"{ident}y", f"{ident}n"
                nodes += [(d, cond, "decision"), (y, yes, "process"), (n, no, "process")]
                for p, pl in prev:
                    edges.append((p, d, pl))
                edges += [(d, y, "예" if re.search(r"(?<![가-힣])예(?![가-힣])", step) else ""),
                          (d, n, "아니오" if re.search(r"아니오", step) else word)]
                prev = [(y, ""), (n, "")]
                count += 2
                continue
        label = clip(step, units)
        role = "decision" if re.search(r"\?\s*$", step.strip()) and _IFWORD.search(step) else "process"
        nodes.append((ident, label or "·", role))
        for p, pl in prev:
            edges.append((p, ident, pl))
        prev = [(ident, "")]
    if folded:
        nodes.append(("s0", f"외 {folded}단계", "process"))
        for p, pl in prev:
            edges.append((p, "s0", pl))
    focal = next((i for i, _, role in nodes if role == "decision"), nodes[-1][0] if nodes else None)
    return nodes, edges, focal, folded


def _mk_diagram(ctx: Ctx, builder, lang: str):
    """Build with 20 units; when the reader refuses, once more with 12; (text, why)."""
    why = None
    for units in (20.0, 12.0):
        text = builder(units)
        if not text:
            return None, "빈 그림"
        ok, why = _try(lang, text)
        if ok:
            return text, None
    return None, why


def _try(lang: str, text: str):
    from . import diagram_svg
    from .diagram import DiagramError

    try:
        # through the layout gate (diagram-qa): a figure whose layout the gate could not make clean is not shown
        # (a mind map and a waveform have their own layouts and are drawn as they are: diagram_svg._checked)
        _, record = diagram_svg.checked_scene(lang, text)
        if record.get("state") == "unfixed":
            return False, "배치를 고치지 못함"
        return True, None
    except DiagramError as exc:
        return False, diagram_svg.why(exc)[:80]
    except Exception:
        return False, "그리지 못했습니다"


def _drawable(lang: str, text: str) -> bool:
    return _try(lang, text)[0]


class Hit:
    """One thing a prose detector found: its lines, the figure made and why not when it was not."""

    def __init__(self, name, lines, fig=None, near=None):
        self.name, self.lines, self.fig, self.near = name, set(lines), fig, near


_PROCESS_WORDS = re.compile(r"절차|순서|단계|흐름|방법|어떻게|과정|프로세스|먼저|process|steps?|flow", re.IGNORECASE)
_CLAUSE_SPLIT = re.compile(r"(?<=고),?\s+|(?<=면),?\s+(?=[가-힣A-Za-z0-9])|(?<=[가-힣])\s+(?:뒤|다음|후)에?,?\s+|(?<=[가-힣]),\s+(?=[가-힣A-Za-z0-9].*(?:한|은|ㄴ)\s+(?:뒤|다음|후))")
_CLAUSE_TAIL = re.compile(r"(?:하)?고,?$|\s*(?:뒤|다음|후)에?,?$|[,，]$")


def _clause_steps(ctx: Ctx, lines, need: int):
    """Sequential clauses of one sentence, or of up to three sentences in a row (-고, / -면 / -한 뒤 / 다음 / 후): the
    clause texts as steps, when the question or the sentences speak of a process. Each step is a clause of the answer,
    stem only, nothing added."""
    sentences = list(_sentences(lines))
    for start in range(len(sentences)):
        for size in (1, 2, 3):
            window = sentences[start:start + size]
            if len(window) < size or any(b[0] - a[0] > 1 for a, b in zip(window, window[1:])):
                continue
            parts = [[x for x in _CLAUSE_SPLIT.split(sent) if x and x.strip()] for _, sent in window]
            if any(len(p_) < 2 for p_ in parts):
                continue   # a sentence with no connective is not a run of steps
            pieces = [x for p_ in parts for x in p_]
            pieces = [x for x in pieces if not re.fullmatch(r"\s*(?:됩니다|합니다|된다|한다|하면 됩니다)[.。]?\s*", x)]
            if len(pieces) < max(3, need) or len(pieces) > 9:
                continue
            if not _PROCESS_WORDS.search(ctx.question + " " + " ".join(sent for _, sent in window)):
                continue
            steps = []
            for piece in pieces:
                piece = _CLAUSE_TAIL.sub("", piece.strip().rstrip(".。")).strip()
                piece = _CLAUSE_TAIL.sub("", piece).strip()
                if len(piece) < 2:
                    break
                steps.append(piece)
            else:
                return steps, {i for i, _ in window}
    return None


def d_procedure(ctx: Ctx, lines):
    P = ctx.P
    runs = _runs(lines)
    best = max(runs, key=len) if runs else None
    steps, where = None, None
    if best and len(best) >= P["steps"]:
        steps, where = [t for _, t in best], {i for i, _ in best}
    else:
        cues = []
        for i, sentence in _sentences(lines):
            for rx in (_CUE_FIRST, _CUE_MID, _CUE_LAST, _CUE_ORD):
                m = rx.match(sentence)
                if m and sentence[m.end():].strip():
                    cues.append((i, sentence[m.end():].strip()))
                    break
        if len(cues) >= P["steps"] and len(cues) >= 3:
            steps, where = [t for _, t in cues], {i for i, _ in cues}
        elif (got := _clause_steps(ctx, lines, P["steps"])) is not None:
            steps, where = got
        else:
            n = max(len(best) if best else 0, len(cues))
            return Hit("procedure", [], near=f"순서 {n}단계뿐" if n >= 2 else None)
    cap = P["cap"]

    def build(units):
        nodes, edges, focal, folded = _steps_to_flow(ctx, steps, units, cap)
        build.folded, build.n = folded, len(nodes)
        return _flow_text(nodes, edges, focal)

    build.folded = 0
    text, why = _mk_diagram(ctx, build, "diagram")
    if text is None:
        return Hit("procedure", where, near=f"그리지 못함({why})")
    n = len(steps)
    folded = build.folded
    if folded:
        caption = ctx.cap(f"절차 {n}단계 · 앞 {n - folded}단계만 그림", f"Process, first {n - folded} of {n} steps")
    else:
        caption = ctx.cap(f"절차 {n}단계", f"Process, {n} steps")
    labels = [clip(s) for s in steps]
    cut = sum(1 for s, lb in zip(steps, labels) if lb.endswith("…")) / max(1, n)
    fig = cand(ctx, "flow", _where("text"), caption, {}, 0, f"순서 {n}단계 → 흐름도", lang="diagram", text=text,
               comfy=4 <= n <= 7, clipped=bool(folded), cut=cut, sig=text)
    return Hit("procedure", where, fig)


_ARROW = re.compile(r"\s*(?:→|➜|⇒|->|=>|▶)\s*")
_ARROW_GT = re.compile(r"\s+>\s+")
_CHAIN_PREFIX = re.compile(r"^[^:：→>=\-]{1,14}[:：]\s*(?=.*(?:→|➜|⇒|->|=>|▶| > ))")


def d_chain(ctx: Ctx, lines):
    P = ctx.P
    chains, where = [], set()
    for i, line in lines:
        body = _plain_line(line)
        body = _MARKER.sub("", body)
        body = _CHAIN_PREFIX.sub("", body).strip()
        if "`" in body:
            body = body.replace("`", "")
        parts = _ARROW.split(body) if _ARROW.search(body) else None
        if parts is None and _ARROW_GT.search(body):
            parts = _ARROW_GT.split(body)
            if len(parts) < 3:
                parts = None
        if not parts or len(parts) < 2:
            continue
        parts = [p.strip(" .") for p in parts]
        if any(not p or len(p) > 40 for p in parts):
            continue
        chains.append(parts)
        where.add(i)
    if not chains:
        return Hit("chain", [])
    ids: dict[str, str] = {}
    labels: dict[str, str] = {}
    pairs: list[tuple[str, str]] = []
    for parts in chains:
        keys = []
        for p in parts:
            lb = clip(p)
            if lb not in ids:
                ids[lb] = f"n{len(ids) + 1}"
                labels[ids[lb]] = lb
            keys.append(ids[lb])
        for a, b in zip(keys, keys[1:]):
            if a != b and (a, b) not in pairs:
                pairs.append((a, b))
    if len(ids) < P["chain"]:
        return Hit("chain", where, near=f"화살표로 이은 상자 {len(ids)}개뿐")
    cap = P["cap"]
    order = list(labels)
    kept = order[:cap]
    drop = len(order) - len(kept)

    def build(units):
        nodes = [(k, clip(labels[k], units) or "·", "process") for k in kept]
        edges = [(a, b, "") for a, b in pairs if a in kept and b in kept]
        return _flow_text(nodes, edges, kept[-1])

    text, why = _mk_diagram(ctx, build, "diagram")
    if text is None:
        return Hit("chain", where, near=f"그리지 못함({why})")
    n = len(kept)
    fig = cand(ctx, "flow", _where("text"), ctx.cap(f"흐름 {n}단계", f"Flow, {n} steps"), {}, 0, f"화살표 {n}개 상자 → 흐름도",
               lang="diagram", text=text, base_key="chain", comfy=4 <= n <= 7, clipped=bool(drop), sig=text)
    return Hit("chain", where, fig)


_CAUSE = [
    re.compile(r"^(.{1,60}?)(?:으로|로)\s*인해\s*(.{2,60}?)[.。]?$"),
    re.compile(r"^(.{1,60}?)\s*때문에\s*(.{2,60}?)[.。]?$"),
    re.compile(r"^(.{2,60}?(?:하면|되면|이면|으면))\s+(.{2,60}?(?:한다|된다|진다|합니다|됩니다|집니다|해진다))[.。]?$"),
    re.compile(r"^원인\s*[:은는]\s*(.{2,60}?)\s*[,，;]?\s*결과\s*[:은는]\s*(.{2,60}?)[.。]?$"),
]


def _terms(text: str) -> set[str]:
    """The first two letters of each word: '도로가' and '도로' are one term."""
    return {w[:2].lower() for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", text)}


def d_cause(ctx: Ctx, lines):
    pairs, where = [], set()
    for i, sentence in _sentences(lines):
        for rx in _CAUSE:
            m = rx.match(sentence)
            if m:
                pairs.append((m[1].strip(), m[2].strip()))
                where.add(i)
                break
    if len(pairs) < 2:
        return Hit("cause", [])
    linked = [(a, b) for a, b in pairs]
    chained = any(_terms(b) & _terms(c) for (_, b), (c, _) in itertools.permutations(linked, 2))
    if not chained:
        return Hit("cause", where, near="원인과 결과가 이어지지 않음")
    ids: list[str] = []
    labels: dict[str, str] = {}

    def node_of(text):
        for k in ids:
            if text == labels[k] or (_terms(text) & _terms(labels[k]) and (text in labels[k] or labels[k] in text)):
                return k
        k = f"n{len(ids) + 1}"
        ids.append(k)
        labels[k] = text
        return k

    edges = []
    for a, b in linked:
        # a node shared by the effect of one sentence and the cause of the next is one box
        ka, kb = node_of(a), node_of(b)
        if ka != kb and (ka, kb) not in edges:
            edges.append((ka, kb))
    # link a cause that shares a term with an earlier effect
    for (_, e1), (c2, _) in itertools.permutations(linked, 2):
        k1, k2 = node_of(e1), node_of(c2)
        if k1 != k2 and _terms(e1) & _terms(c2) and (k1, k2) not in edges and (k2, k1) not in edges:
            edges.append((k1, k2))
    if len(ids) > ctx.P["cap"]:
        ids = ids[:ctx.P["cap"]]
        edges = [e for e in edges if e[0] in ids and e[1] in ids]
    if len(ids) < 3:
        return Hit("cause", where, near="원인과 결과가 이어지지 않음")

    def build(units):
        return _flow_text([(k, clip(labels[k], units) or "·", "process") for k in ids], [(a, b, "") for a, b in edges], None)

    text, why = _mk_diagram(ctx, build, "diagram")
    if text is None:
        return Hit("cause", where, near=f"그리지 못함({why})")
    fig = cand(ctx, "flow", _where("text"), ctx.cap(f"원인과 결과 {len(edges)}개", f"Cause and effect, {len(edges)} links"), {}, 0,
               f"원인→결과 {len(edges)}개 → 흐름도", lang="diagram", text=text, base_key="chain" if len(ids) >= 3 and len(edges) >= 2 else "cause",
               comfy=len(ids) <= 7, sig=text)
    return Hit("cause", where, fig)


_SEQ_VERBS = r"(?:요청|전송|전달|응답|반환|호출|보낸다|보내|송신|수신|조회|통지|회신|통보|답신|넘기|넘깁|알리|알립|답하|답변)"
_SEQ_KO = re.compile(r"^(?P<a>[가-힣A-Za-z0-9_ ]{1,20}?)(?:가|이|는|은)\s+(?P<b>[가-힣A-Za-z0-9_ ]{1,20}?)(?:에게|한테|에|로|으로)\s+(?P<m>.{0,50}?" + _SEQ_VERBS + r".{0,16})$")
_SEQ_ARROW = re.compile(r"^(?P<a>[^\s:→<>\-=][^:→<>=]{0,30}?)\s*(?P<arrow>--?>>|--?>|→|⇒)\s*(?P<b>[^:→<>=]{1,30}?)\s*:\s*(?P<m>\S.{0,80})$")
_SEQ_BACK = re.compile(r"^(?P<a>[가-힣A-Za-z0-9_ ]{1,20}?)(?:가|이|는|은)\s+(?P<m>.{0,40}?(?:응답|반환|회신|통보|답신).{0,10})$")
_REPLY = re.compile(r"응답|반환|회신|리턴|return|reply|response", re.IGNORECASE)


_COND = re.compile(r"^.*?(?:으면|라면|하면|면)\s+(?=\S)")
_SUBJ = re.compile(r"^(?P<a>[가-힣A-Za-z0-9_ ]{1,20}?)(?:가|이|는|은)\s+(?P<rest>.+)$")
_TARGET = re.compile(r"^(?:(?P<obj>.{0,24}?[을를])\s+)?(?P<b>[가-힣A-Za-z0-9_ ]{1,20}?)(?P<p>에게|한테|에|로|으로)\s+(?P<m>.{0,40}?" + _SEQ_VERBS + r".{0,12})$")
_QUERY = re.compile(r"^(?P<b>[가-힣A-Za-z0-9_ ]{1,20}?)[을를]\s+(?P<m>(?:조회|호출).{0,12})$")
_CLAUSES = re.compile(r"(?<=고),?\s+|,\s*|(?<=면)\s+(?=[가-힣A-Za-z0-9])")


def _actor(text: str) -> str:
    return re.split(r"[을를]\s+", text.strip())[-1].strip()


def _clause_msgs(sentence: str, last: str | None):
    """Messages of the clauses of one sentence: 'A가 … B로 … 넘기고, B가 C를 조회합니다'. The subject carries over to a
    clause that has none. ([(a, b, text, reply)], the last subject)."""
    out = []
    for clause in _CLAUSES.split(sentence.strip().rstrip(".。")):
        c = re.sub(r"고$", "", clause.strip())
        c = _COND.sub("", c) if _COND.match(c) else c
        if not c:
            continue
        subject = _SUBJ.match(c)
        a, rest = (_actor(subject["a"]), subject["rest"]) if subject else (last, c)
        if subject and subject["rest"].endswith("면"):
            continue   # an if-clause gives no message and does not change who is speaking
        if a is None:
            continue
        m = _QUERY.match(rest)
        if m:
            out.append((a, _actor(m["b"]), m["m"].strip(), False))
            last = a
            continue
        m = _TARGET.match(rest)
        if m and _SEQ_VERBS and re.search(_SEQ_VERBS, m["m"]):
            out.append((a, _actor(m["b"]), m["m"].strip(), bool(_REPLY.search(m["m"]))))
        last = a
    return out, last


def d_sequence(ctx: Ctx, lines):
    P = ctx.P
    msgs, where = [], set()
    for i, sentence in _sentences(lines):
        s = sentence.strip().strip("`")
        m = _SEQ_ARROW.match(s)
        if m and "->" not in m["a"] and "→" not in m["a"]:
            reply = m["arrow"].startswith("--") or bool(_REPLY.search(m["m"]))
            msgs.append((m["a"].strip(), m["b"].strip(), m["m"].strip(), reply))
            where.add(i)
            continue
        m = _SEQ_KO.match(s)
        if not _SEQ_ARROW.match(s):
            more, _ = _clause_msgs(s, None)
            if more and (len(more) >= 2 or not m):
                msgs += more
                where.add(i)
                continue
        if not m and msgs and (r := _SEQ_BACK.match(s)) and r["a"].strip() == msgs[-1][1]:
            msgs.append((r["a"].strip(), msgs[-1][0], r["m"].strip().rstrip("."), True))   # a reply goes back to the asker
            where.add(i)
            continue
        if m:
            msgs.append((_actor(m["a"]), _actor(m["b"]), m["m"].strip().rstrip("."), bool(_REPLY.search(m["m"]))))
            where.add(i)
    actors = list(dict.fromkeys(x for a, b, _, _ in msgs for x in (a, b)))
    if len(msgs) < P["msgs"] or len(actors) < 2 or len(actors) > 6:
        n = len(msgs)
        return Hit("sequence", where if n and len(actors) <= 6 else [], near=(f"메시지 {n}개뿐" if 0 < n < P["msgs"] else
                                                                               "주고받는 쪽이 6곳을 넘음" if len(actors) > 6 else None))
    cap = 16
    use = msgs[:cap]

    def build(units):
        names = {a: f"p{k + 1}" for k, a in enumerate(actors)}
        out = ["sequenceDiagram"]
        out += [f"  participant {names[a]} as {s_mermaid(clip(a, min(units, 12)) or a)}" for a in actors]
        for a, b, m, reply in use:
            out.append(f"  {names[a]}{'-->>' if reply else '->>'}{names[b]}: {s_mermaid(clip(m, units + 4)) or '·'}")
        return "\n".join(out)

    text, why = _mk_diagram(ctx, build, "mermaid")
    if text is None:
        return Hit("sequence", where, near=f"그리지 못함({why})")
    n = len(use)
    fig = cand(ctx, "sequence", _where("text"), ctx.cap(f"주고받는 순서 ({n}개 메시지)", f"Message order ({n} messages)"), {}, 0,
               f"메시지 {n}개 → 시퀀스", lang="mermaid", text=text, comfy=3 <= n <= 10, clipped=len(msgs) > cap, sig=text)
    return Hit("sequence", where, fig)


_STATE_A = re.compile(r"^(?P<a>[가-힣A-Za-z0-9_ ]{1,16}?)(?:에서|→|->)\s*(?P<b>[가-힣A-Za-z0-9_ ]{1,16}?)(?:으로|로)?\s*(?:전이|바[뀌뀔뀐뀝뀜]|변경|전환|이동|된다|됩니다)[가-힣]*(?P<rest>.*)$")
_STATE_B = re.compile(r"^(?P<a>[가-힣A-Za-z0-9_ ]{1,16}?)\s*(?:→|->)\s*(?P<b>[가-힣A-Za-z0-9_ ]{1,16}?)\s*(?:[:：]\s*(?P<c>.{1,30}))?$")
_STATE_WORD = re.compile(r"상태|state|status|라이프사이클|lifecycle", re.IGNORECASE)


class _TopicStripped:
    """A state match whose subject lost its leading topic phrase ('주문 상태는 접수' -> '접수')."""

    def __init__(self, m):
        self.m = m

    def __getitem__(self, key):
        value = self.m[key]
        return re.sub(r"^.*?상태\s*[은는이가]\s+", "", value) if key == "a" else value


def d_state(ctx: Ctx, lines):
    P = ctx.P
    items, where = [], set()
    pool = list(lines)
    heads = {i for i, line in pool if _STATE_WORD.search(line)}
    for k, (i, line) in enumerate(pool):
        for sentence in re.split(r"(?<=[.!?。])\s+", _body(line)):
            s = sentence.strip().strip("`")
            m = _STATE_A.match(s)
            if m:
                m = _TopicStripped(m)
            if m and m["a"].strip() != m["b"].strip():
                cond = re.sub(r"^[\s,.(:：-]+|[)\s.]+$", "", m["rest"]) if m["rest"] else ""
                items.append((m["a"].strip(), m["b"].strip(), "" if len(cond) > 30 or re.search(r"수도|니다$|다$", cond) else cond))
                where.add(i)
                continue
            if _ARROW.search(s) and _STATE_WORD.search(s):
                parts = [x.strip(" .,") for x in _ARROW.split(s)]
                if len(parts) >= 3 and all(parts):
                    names = [parts[0].split()[-1]] + parts[1:-1] + [parts[-1].split()[0]]
                    if all(len(n) <= 16 for n in names) and len(set(names)) == len(names):
                        items += [(a, b, "") for a, b in zip(names, names[1:])]
                        where.add(i)
                        continue
            m = _STATE_B.match(s)
            if m and any(abs(j - i) <= 3 for j in heads):
                items.append((m["a"].strip(), m["b"].strip(), (m["c"] or "").strip()))
                where.add(i)
    items = list(dict.fromkeys(items))
    states = list(dict.fromkeys(x for a, b, _ in items for x in (a, b)))
    if len(items) < P["trans"]:
        return Hit("state", where if items else [], near=f"상태 전이 {len(items)}개뿐" if items else None)
    if len(states) > 12:
        items = [t for t in items if t[0] in states[:12] and t[1] in states[:12]]
        states = states[:12]
    start = None
    for state in states:
        if re.search(r"(?:시작|초기)\s*(?:상태)?\s*(?:는|은|:|：)?\s*" + re.escape(state), ctx.text):
            start = state
            break

    def build(units):
        names = {s: f"s{k + 1}" for k, s in enumerate(states)}
        out = ["stateDiagram-v2"]
        out += [f'  state "{s_mermaid(clip(s, units) or s)}" as {names[s]}' for s in states]
        if start:
            out.append(f"  [*] --> {names[start]}")
        for a, b, c in items:
            out.append(f"  {names[a]} --> {names[b]}" + (f": {s_mermaid(clip(c, units))}" if c else ""))
        return "\n".join(out)

    text, why = _mk_diagram(ctx, build, "mermaid")
    if text is None:
        return Hit("state", where, near=f"그리지 못함({why})")
    n = len(items)
    fig = cand(ctx, "state", _where("text"), ctx.cap(f"상태 전이 {n}개", f"{n} state transitions"), {}, 0,
               f"상태 전이 {n}개 → 상태 다이어그램", lang="mermaid", text=text, comfy=3 <= n <= 9, sig=text)
    return Hit("state", where, fig)


_DATES = [
    re.compile(r"^(?P<d>(?:19|20)\d{2}[-./]\d{1,2}(?:[-./]\d{1,2})?)(?![\d])\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$"),
    re.compile(r"^(?P<d>(?:19|20)\d{2}\s*년(?:\s*\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?)?)\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$"),
    re.compile(r"^(?P<d>\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?)\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$"),
    re.compile(r"^(?P<d>(?:(?:19|20)\d{2}\s*년?\s*)?Q[1-4]|[1-4]\s*분기)\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$", re.IGNORECASE),
    re.compile(r"^(?P<d>\d{1,2}\s*주차)\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$"),
    re.compile(r"^(?P<d>D-?\d{1,3})\s*(?:[:：)\-–—]\s*|\s+)(?P<t>.+)$"),
]


def d_timeline(ctx: Ctx, lines):
    P = ctx.P
    found, where = [], set()
    for i, line in lines:
        body = _body(line)
        for part in [body] + [s for s in re.split(r"(?<=[.!?。])\s+", body)][1:]:
            subs = [x for x in re.split(r"[,，]\s*", part) if x.strip()]
            dated = [x for x in subs if any(rx.match(x.strip()) for rx in _DATES)]
            for piece in (subs if len(subs) >= 2 and len(dated) >= 2 else [part]):
                for rx in _DATES:
                    m = rx.match(piece.strip())
                    if m and re.search(r"[가-힣A-Za-z]", m["t"]):
                        found.append((re.sub(r"\s+", " ", m["d"]).strip(), m["t"].strip().rstrip(".。")))
                        where.add(i)
                        break
    periods = list(dict.fromkeys(d for d, _ in found))
    if len(periods) < P["dates"]:
        return Hit("timeline", where if found else [], near=f"시점 {len(periods)}개뿐" if found else None)
    keys = [time_key(d) for d in periods]
    kinds = {tuple(bool(k) for k in (key or ())) for key in keys}
    if all(k is not None for k in keys) and len(kinds) == 1:
        order = sorted(range(len(periods)), key=lambda j: (keys[j], j))
        periods = [periods[j] for j in order]
    kept = periods[:12]
    events: dict[str, list[str]] = {d: [] for d in kept}
    for d, t in found:
        if d in events:
            events[d].append(t)

    def build(units):
        out = ["timeline"]
        for d in kept:
            out.append(f"  {s_mermaid(d)} : " + " : ".join(s_mermaid(clip(e, units + 6)) or "·" for e in events[d][:3]))
        return "\n".join(out)

    text, why = _mk_diagram(ctx, build, "mermaid")
    if text is None:
        return Hit("timeline", where, near=f"그리지 못함({why})")
    n = len(kept)
    fig = cand(ctx, "timeline", _where("text"), ctx.cap(f"일정 {n}개 시점", f"Schedule, {n} dates"), {}, 0, f"날짜 {n}개 → 타임라인",
               lang="mermaid", text=text, comfy=4 <= n <= 8, clipped=len(periods) > 12, sig=text)
    return Hit("timeline", where, fig)


_ER_DOT = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*(?:→|->|=>|==?)\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)")
_ER_CARD = re.compile(r"\b([A-Za-z_]\w*)\b\s*\(?\s*(1\s*:\s*[1Nn]|[Nn]\s*:\s*[1MmNn]|1\s*:\s*1)\s*\)?\s*\b([A-Za-z_]\w*)\b")


def d_er(ctx: Ctx, lines):
    rels, where = [], set()
    for i, line in lines:
        body = _plain_line(line).replace("`", "")
        for m in _ER_DOT.finditer(body):
            if m[1] != m[3]:
                rels.append((m[1], f"{m[2]} = {m[4]}", m[3], "||--o{"))
                where.add(i)
        for m in _ER_CARD.finditer(body):
            card = re.sub(r"\s", "", m[2]).upper()
            link = {"1:1": "||--||", "N:M": "}o--o{", "1:N": "||--o{", "N:1": "}o--||"}.get(card, "||--o{")
            rels.append((m[1], card, m[3], link))
            where.add(i)
    rels = list(dict.fromkeys(rels))
    need = 2 if ctx.P["name"] != "forced" else 1
    if len(rels) < need:
        return Hit("er", where if rels else [], near=f"관계 {len(rels)}개뿐" if rels else None)
    rels = rels[:12]

    def build(units):
        return "\n".join(["erDiagram"] + [f'  {_ident(a)} {link} {_ident(b)} : "{s_mermaid(label)}"' for a, label, b, link in rels])

    text, why = _mk_diagram(ctx, build, "mermaid")
    if text is None:
        return Hit("er", where, near=f"그리지 못함({why})")
    fig = cand(ctx, "er", _where("text"), ctx.cap(f"테이블 관계 {len(rels)}개", f"{len(rels)} table relations"), {}, 0,
               f"관계 {len(rels)}개 → 관계도", lang="mermaid", text=text, comfy=len(rels) <= 8, sig=text)
    return Hit("er", where, fig)


# ---- trees, lists, matrices (from the Markdown blocks) ---------------------------------------------------------

_TREE_HEAD = re.compile(r"구성|구조|조직|체계|분류|계층|hierarchy|structure", re.IGNORECASE)
def _mind_text(nodes, keep, folded, fold_parent, units) -> str:
    """The ```mindmap fence (an indented outline, askdb/mindmap.py) of the kept items of a list."""
    from . import mindmap

    kids: dict = {}
    for k, (ident, parent, label, depth) in enumerate(nodes):
        if k in keep:
            kids[ident] = {"label": clip(label, units) or "·", "children": []}
    top = None
    for k, (ident, parent, label, depth) in enumerate(nodes):
        if k not in keep:
            continue
        if parent in kids:
            kids[parent]["children"].append(kids[ident])
        elif top is None:
            top = kids[ident]
        else:   # a second root: it hangs under the first
            top["children"].append(kids[ident])
    if top is None:
        return ""
    if folded:
        (kids.get(fold_parent) or top)["children"].append({"label": f"외 {folded}개", "children": []})

    def outline(node, level):
        yield "  " * level + "- " + node["label"]
        for child in node["children"]:
            yield from outline(child, level + 1)

    return f"제목: {top['label']}\n" + "\n".join(outline(top, 0)) + "\n"


_MIND = re.compile(r"마인드맵|개념|아이디어|브레인스토밍|mind\s*map", re.IGNORECASE)


def _tree_fig(ctx: Ctx, items: list[dict], heading: str | None, number: int, mind: bool):
    P = ctx.P
    nodes = []  # (id, parent id or None, label, depth)
    stack: list[tuple[int, str]] = []
    root = None
    if heading:
        root = "n1"
        nodes.append((root, None, heading, 0))
        stack = [(-1, root)]
    for item in items:
        level = int(item.get("level") or 0)
        while stack and stack[-1][0] >= level:
            stack.pop()
        ident = f"n{len(nodes) + 1}"
        nodes.append((ident, stack[-1][1] if stack else None, item["text"], level + (1 if heading else 0)))
        stack.append((level, ident))
    need_nodes, need_levels = P["tree"]
    levels = len({d for *_, d in nodes})
    if len(nodes) < need_nodes or levels < need_levels:
        return None, f"구조 {len(nodes)}개 상자, {levels}단계뿐"
    cap = P["cap"]
    order = sorted(range(len(nodes)), key=lambda k: (nodes[k][3], k))
    folded = 0
    keep = {k for k in order[:cap if len(nodes) <= cap else cap - 1]}
    dropped = [k for k in range(len(nodes)) if k not in keep]
    folded = len(dropped)
    fold_parent = None
    if dropped:
        for k in dropped:
            fold_parent = nodes[k][1]
            if fold_parent is not None and any(nodes[j][0] == fold_parent and j in keep for j in range(len(nodes))):
                break

    def build(units):
        out = []
        for k, (ident, parent, label, depth) in enumerate(nodes):
            if k in keep:
                out.append(f"{ident}: {s_diagram(clip(label, units) or '·')}")
        for k, (ident, parent, label, depth) in enumerate(nodes):
            if k in keep and parent is not None and any(nodes[j][0] == parent and j in keep for j in range(len(nodes))):
                out.append(f"{parent} -> {ident}")
        if folded:
            out.append(f"x0: 외 {folded}개")
            if fold_parent is not None:
                out.append(f"{fold_parent} -> x0")
        return "\n".join(out)

    if mind:   # asked for as a mind map: drawn by the mind map's own renderer (mindmap_svg), not as boxes
        text, why = _mk_diagram(ctx, lambda units: _mind_text(nodes, keep, folded, fold_parent, units), "mindmap")
        if text is not None:
            cut = sum(1 for n in nodes if clip(n[2]).endswith("…")) / len(nodes)
            fig = cand(ctx, "tree", _where("list", number), ctx.cap("마인드맵", "Mind map"), {}, 0,
                       f"계층 {len(nodes)}개 항목 → 마인드맵", lang="mindmap", text=text, comfy=4 <= len(nodes) <= 9,
                       clipped=bool(folded), cut=cut, sig=text)
            fig["category"] = "mindmap"
            return fig, None
    text, why = _mk_diagram(ctx, build, "diagram")   # (a mind map that cannot be drawn is the structure diagram)
    if text is None:
        return None, f"그리지 못함({why})"
    cut = sum(1 for n in nodes if clip(n[2]).endswith("…")) / len(nodes)
    fig = cand(ctx, "tree", _where("list", number), ctx.cap("구성", "Structure"), {}, 0,
               f"계층 {len(nodes)}개 상자 → 구조도", lang="diagram", text=text, comfy=4 <= len(nodes) <= 9,
               clipped=bool(folded), cut=cut, sig=text)
    return fig, None


def _blocks_of(text: str) -> list[dict]:
    out = []

    def walk(blocks):
        for b in blocks:
            out.append(b)
            if b.get("type") == "quote":
                walk(b.get("blocks") or [])

    walk(md.blocks(text))
    return out


_LISTNUM = re.compile(r"^(?P<label>.{1,40}?)\s*[:：=–\-]\s*(?P<v>[₩$€£¥]?\s*[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?:%|[A-Za-z가-힣]{1,4})?)\s*$")
_LISTNUM2 = re.compile(r"^(?P<label>.{1,40}?)\s*[(（]\s*(?P<v>[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?:%|[A-Za-z가-힣]{1,4})?)\s*[)）]\s*$")


_PARTICLE = re.compile(r"(?:에서|으로|은|는|이|가|을|를|로|와|과|의|에)$")


def bad_label(label: str) -> bool:
    """A label that is a word with a particle ('매출은', '원에서') is a sentence piece, not an item name."""
    return bool(_PARTICLE.search(label)) and not is_time_value(label)


# Only trailing citations may be removed from a measurement. "12[S1]4" is not 124.
_SOURCE_SUFFIX = re.compile(r"(?:\[S?[1-9]\d{0,5}(?:\s*,\s*S?[1-9]\d{0,5})*\]\s*){1,8}$")


def _label_values(texts: list[str]):
    """[(label, raw value)] when every line is 'label: number'; else None."""
    out = []
    for t in texts:
        s = md.plain(_IMG.sub("", t)).strip()
        s = _SOURCE_SUFFIX.sub("", s).strip()
        m = _LISTNUM.match(s) or _LISTNUM2.match(s)
        if not m:
            return None
        label = m["label"].strip().strip("*_ ")
        if not label or (not re.search(r"[가-힣A-Za-z]", label) and not is_time_value(label)) or bad_label(label):
            return None
        out.append((label, m["v"].strip()))
    return out


def _list_chart(ctx: Ctx, pairs, number: int):
    """A chart of 'label: number' items: the table shapes with the list as source."""
    tab = _list_tab(ctx, pairs, number)
    if tab is None:
        return [], "건너뜀: 값의 단위나 항목 이름을 확인할 수 없음"
    ctx.list_tables.append(tab)
    found, why = shapes(ctx, tab, wide_ok=False)
    found = [f for f in found if f["kind"] == "chart"]
    return found, (None if found else why or "건너뜀: 그릴 수 있는 모양이 아님")


def _list_tab(ctx: Ctx, pairs, number: int):
    values = [v for _, v in pairs]
    tab = Tab([ctx.cap("항목", "item"), ctx.cap("값", "value")], [[l, v] for l, v in pairs], _where("list", number))
    num = tab.cols[1]
    if all(is_time_value(l) for l, _ in pairs):
        tab.cols[0].kind = "time"
    units = {re.sub(r"[\d,.\s+-]", "", v) for v in values}
    if (num.kind != "number" or len(units) != 1
            or tab.cols[0].kind not in ("time", "category", "ordinal")):
        return None
    return tab


def _wave_fig(ctx: Ctx, head: list, rows: list, number: int):
    """A table of 0 and 1 (a signal a row, or a signal a column) as a waveform (wave_svg), or None. Needs 2 to 8
    signals of 6 to 64 steps; every cell is exactly 0 or 1."""
    def bits(cells):
        return all(c in ("0", "1") for c in cells) and 6 <= len(cells) <= 64

    named = []
    if len(head) >= 2 and 2 <= len(rows) <= 8 and all(len(r) == len(head) and bits(r[1:]) for r in rows):
        named = [(r[0], "".join(r[1:])) for r in rows]
    elif (2 <= len(head) - 1 <= 8 and 6 <= len(rows) <= 64 and all(len(r) == len(head) for r in rows)
          and all(bits([r[i] for r in rows]) for i in range(1, len(head)))):
        named = [(head[i], "".join(r[i] for r in rows)) for i in range(1, len(head))]
    if len(named) < 2 or any(not n or ":" in n or len(n) > 24 for n, _ in named):
        return None
    text = "\n".join(f"{n}: {w}" for n, w in named) + "\n"
    ok, _ = _try("wave", text)
    if not ok:
        return None
    return cand(ctx, "wave", _where("md_table", number), ctx.cap("신호 파형", "Waveform"), {}, 0,
                f"신호 {len(named)}개의 0·1 표 → 파형", lang="wave", text=text, comfy=len(named) <= 6, sig=text)


def _md_figs(ctx: Ctx, tab_block: dict, number: int, result):
    head = [md.plain(c).strip() for c in tab_block["head"]]
    rows = [[md.plain(c).strip() for c in row] for row in tab_block["rows"]]
    if any(_secret(c) for c in head):
        return [], "건너뜀: 민감한 열"
    if result and _same_table(head, rows, result):
        return [], "건너뜀: SQL 결과와 같은 표"
    wave = _wave_fig(ctx, head, rows, number)
    if wave is not None:
        return [wave], None
    tab = Tab(head, rows, _where("md_table", number))
    found, why = shapes(ctx, tab, wide_ok=False)
    found = [f for f in found if f["type"] != "table"]
    if not found:
        if not any(c.kind == "number" for c in tab.cols) and why and "숫자 열이 없음" in why:
            return [], "건너뜀: 이미 표로 보임" if len(tab.cols) >= 3 else why
        return [], why or "건너뜀: 그릴 수 있는 모양이 아님"
    return found, None


def _matrix(ctx: Ctx, lines):
    """Options (### headings or bold lines) each followed by 'key: value' lines that share keys."""
    sections, cur = [], None
    for i, line in lines:
        s = line.strip()
        head = re.match(r"^#{2,4}\s+(.{1,30}?)\s*$", s) or re.match(r"^\*\*(.{1,30}?)\*\*\s*[:：]?\s*$", s)
        if head:
            cur = {"name": md.plain(head[1]).strip(), "kv": {}, "lines": {i}}
            sections.append(cur)
            continue
        m = re.match(r"^\s*(?:[-*+•]\s+)?\**\s*(.{1,20}?)\s*\**\s*[:：]\s*(\S.{0,60})$", line)
        if m and cur is not None:
            cur["kv"].setdefault(md.plain(m[1]).strip("*_ "), md.plain(m[2]).strip())
            cur["lines"].add(i)
        elif cur is not None and line.strip() and not line.startswith(("  ", "\t")):
            cur = None
    sections = [s for s in sections if len(s["kv"]) >= 2]
    if len(sections) < 2:
        return None
    shared = [k for k in sections[0]["kv"] if all(k in s["kv"] for s in sections[1:])]
    if len(shared) < 2:
        return None
    sections = sections[:6]
    columns = [ctx.cap("항목", "item")] + [clip(s["name"], 20) for s in sections]
    rows = [[k] + [_cut_units(s["kv"][k], 30) for s in sections] for k in shared[:12]]
    table = {"columns": columns, "rows": rows, "bars": [], "spark": []}
    where = set().union(*(s["lines"] for s in sections))
    fig = cand(ctx, "matrix", _where("text"), ctx.cap(f"{len(sections)}가지 비교", f"Comparison of {len(sections)} options"),
               {"table": table}, 0, f"선택지 {len(sections)}개, 공통 항목 {len(shared)}개 → 비교 표", comfy=True,
               sig=json.dumps(table, sort_keys=True, ensure_ascii=False))
    return Hit("matrix", where, fig)


# --- the model's own fences ---------------------------------------------------------------------------------------

_SCENE_TYPES = {"flow": {"flow", "tree"}, "box": {"flow", "tree"}, "sequence": {"sequence"}, "state": {"state"},
                "er": {"er"}, "timeline": {"timeline"}}
_FENCE_EDGE = re.compile(r"^\s*([\w가-힣.\-]+)(?:\s*[\[({]+\s*\"?([^\])}\"]*)\"?\s*[\])}]+)?\s*(<?--?>>?|==>|-\.->|---|~>)\s*(?:\|([^|]*)\|\s*)?([\w가-힣.\-]+)(?:\s*[\[({]+\s*\"?([^\])}\"]*)\"?\s*[\])}]+)?\s*(?::\s*(.*))?$")
_FENCE_NODE = re.compile(r"^\s*([\w가-힣.\-]+)\s*(?:[\[({]+\s*\"?([^\])}\"]*)\"?\s*[\])}]+|:\s*(.+))\s*$")


def fences_of(text: str) -> list[dict]:
    """The drawn fences in `visuals.check_fences` order: {n, lang, body, ok, scene_kind}."""
    from . import diagram_svg
    from .diagram import DiagramError

    out, n = [], 0
    for found in visuals.FENCE.finditer(text or ""):
        lang = found["lang"].lower()
        if lang not in ("diagram", "mermaid"):
            continue
        if n >= visuals.MAX_FENCES:
            break
        body = found["body"].rstrip("\n")
        item = {"n": n, "lang": lang, "body": body, "ok": False, "kind": None}
        try:
            item["kind"] = diagram_svg.scene_of(lang, body).kind
            item["ok"] = True
        except (DiagramError, Exception):
            pass
        out.append(item)
        n += 1
    return out


def fence_fallback(ctx: Ctx, fence: dict):
    """A figure from the lines of a fence that cannot be drawn (design B.5 'Fallback')."""
    labels, edges, speakers = {}, [], False
    for raw in fence["body"].split("\n"):
        line = raw.strip()
        if not line or line.startswith(("%%", "//")) or re.match(r"^(?:flowchart|graph|sequenceDiagram|stateDiagram|erDiagram|timeline|title|participant|actor|end|subgraph)\b", line):
            m = re.match(r"^(?:participant|actor)\s+([\w가-힣.\-]+)(?:\s+as\s+(.+))?$", line)
            if m:
                labels[m[1]] = (m[2] or m[1]).strip()
                speakers = True
            if line.startswith("sequenceDiagram"):
                speakers = True
            continue
        m = _FENCE_EDGE.match(line)
        if m:
            a, la, arrow, el, b, lb, msg = m.groups()
            for k, v in ((a, la), (b, lb)):
                if v and v.strip():
                    labels[k] = v.strip()
                else:
                    labels.setdefault(k, k)
            if ">>" in arrow:
                speakers = True
            edges.append((a, b, ((msg or el or "").strip()), arrow.startswith("--") and ">>" in arrow))
            continue
        m = _FENCE_NODE.match(line)
        if m:
            labels[m[1]] = (m[2] or m[3] or m[1]).strip()
    if len(labels) < 2 or not edges:
        return None
    ids = {k: f"n{j + 1}" for j, k in enumerate(labels)}
    src = _where("fence", fence["n"])
    if speakers or any(e[2] for e in edges) and fence["lang"] == "mermaid" and "sequence" in fence["body"].split("\n")[0]:
        def build(units):
            out = ["sequenceDiagram"] + [f"  participant {ids[k]} as {s_mermaid(clip(v, min(units, 12)) or k)}" for k, v in labels.items()]
            out += [f"  {ids[a]}{'-->>' if rep else '->>'}{ids[b]}: {s_mermaid(clip(m, units + 4)) or '·'}" for a, b, m, rep in edges[:16]]
            return "\n".join(out)
        lang, type_ = "mermaid", "sequence"
    else:
        def build(units):
            nodes = [(ids[k], clip(v, units) or "·", "process") for k, v in list(labels.items())[:ctx.P["cap"]]]
            keep = {n[0] for n in nodes}
            return _flow_text(nodes, [(ids[a], ids[b], clip(m, 8)) for a, b, m, _ in edges if ids[a] in keep and ids[b] in keep], None)
        lang, type_ = "diagram", "flow"
    text, _ = _mk_diagram(ctx, build, lang)
    if text is None:
        return None
    return cand(ctx, type_, src, ctx.cap("모델이 쓴 그림을 다시 그림", "Redrawn from the model's own drawing"), {}, 0,
                "모델 그림을 다시 그림", lang=lang, text=text, base_key="sequence", comfy=True, sig=text)


# --- scoring and choosing -----------------------------------------------------------------------------------------

_ASK = {
    "chart": re.compile(chart_layer.ASKED.pattern + r"|추이|분포|비중|점유", re.IGNORECASE),
    "flow": re.compile(r"순서도|흐름도|플로우|절차|순서|단계|프로세스|flow|process", re.IGNORECASE),
    "sequence": re.compile(r"시퀀스|순서|메시지|프로토콜|sequence", re.IGNORECASE),
    "tree": re.compile(r"구조도?|구성도?|조직|계층|분류|체계|마인드맵|structure|hierarchy", re.IGNORECASE),
    "er": re.compile(r"관계도?|er\s*다이어그램|erd|relation", re.IGNORECASE),
    "state": re.compile(r"상태|state|lifecycle", re.IGNORECASE),
    "timeline": re.compile(r"타임라인|일정|연표|스케줄|timeline|schedule", re.IGNORECASE),
}
_DIAGRAM_ASK = None


def _asked(question: str, type_: str) -> bool:
    global _DIAGRAM_ASK
    if type_ == "matrix":
        return bool(re.search(r"비교|차이|vs|장단점|compare", question, re.IGNORECASE))
    if type_ in ("kpi", "table"):
        return False
    if type_ in ("line", "area", "bar", "stacked", "scatter", "donut", "histogram"):
        return bool(_ASK["chart"].search(question))
    if _DIAGRAM_ASK is None:
        from . import diagram

        _DIAGRAM_ASK = diagram.ASKED
    return bool(_ASK.get(type_, _ASK["flow"]).search(question) or _DIAGRAM_ASK.search(question))


def _score(c: dict, ctx: Ctx, want: bool) -> float:
    raw = c["_raw"] + (.15 if _asked(ctx.question, c["type"]) else 0) + (.30 if want else 0)
    return round(max(0.0, min(1.0, raw)) * c["_w"], 3)


_BOX = re.compile(r"^[\w가-힣.\-]+:\s*(.+?)(?:\s+[#@]\S+)*$")


def _labels(c: dict) -> set[str]:
    """The clipped labels of a ```diagram figure (the words of its boxes)."""
    if c.get("lang") != "diagram":
        return set()
    return {m[1].strip().rstrip("…") for line in c["text"].splitlines() if (m := _BOX.match(line))}


def _words(label: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", label)}


def _overlap(a: set[str], b: set[str]) -> float:
    """The share of the smaller set whose labels share a word with a label of the other."""
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    other = [_words(x) for x in big]
    hit = sum(1 for x in small if x in big or any(_words(x) & w for w in other))
    return hit / max(1, len(small))


def _nodes(c: dict) -> int:
    return len(_labels(c))


def _id_of(c: dict) -> str:
    payload = c.get("spec") or c.get("tiles") or c.get("table") or [c.get("lang"), c.get("text")]
    blob = json.dumps([c["kind"], c["type"], payload], sort_keys=True, ensure_ascii=False, default=str)
    return "vp-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


def _public(c: dict) -> dict:
    out = {"id": _id_of(c), "kind": c["kind"], "type": c["type"], "category": c["category"], "caption": c["caption"],
           "source": c["source"], "score": c["_score"]}
    for key in ("spec", "tiles", "table", "lang", "text"):
        if key in c:
            out[key] = c[key]
    return out


def _model_chart_ok(result, chart) -> bool:
    if not chart or not isinstance(result, dict) or not result.get("rows"):
        return False
    try:
        return chart_layer.chart_spec(result, chart) is not None
    except Exception:
        return False


def _valid_result(result) -> bool:
    return isinstance(result, dict) and isinstance(result.get("columns"), list) and bool(result["columns"]) \
        and isinstance(result.get("rows"), list)


class Source:
    def __init__(self, name: str, n: int, what: str):
        self.name, self.n, self.what = name, n, what
        self.cands: list[dict] = []
        self.skip: str | None = None


def plan(text, result, chart, question, level, settings, target=None, want=None, forced=False, *, required=None) -> dict:
    """The plan of one answer (design A, contract). LookupError when `target` names nothing in the answer."""
    t0 = _now()
    text = text if isinstance(text, str) else ""
    level = level if level in visuals.LEVELS else "auto"
    settings = settings or {}
    try:
        types = check_types(settings.get("visual_types"))
    except ValueError:
        types = default_types()
    required = visuals.required_of({"visual_required": required}) if target is None and not want else []
    if required:
        # A required figure is shown in the answer, outside the opt-in evidence panel.
        if result_is_secret({"result": result}):
            result = chart = None
        elif not _valid_result(result):
            result = None
        types = default_types()
    P = params(level, forced or bool(required), target, settings, want)
    text = _IMG.sub("", md.unmarked(text))
    ctx = Ctx(text[:MAX_TEXT], result, chart, question, P, types, forced, target, want)
    ctx.t0 = t0
    notes: list[dict] = []
    if len(text) > MAX_TEXT:
        notes.append({"what": "답의 글", "made": None, "why": "글이 길어 앞 60,000자만 봄"})
    repaired, _ = visuals.repair_fences(ctx.text)
    ctx.text = repaired
    sources: list[Source] = []
    pick = (lambda name, n=0: target is None or (target.get("from") == name and (name != "md_table" or target.get("n") == n)))  # noqa: E731

    # the model's own drawings
    fences = fences_of(ctx.text)
    covered: set[str] = set()
    for f in fences:
        if f["ok"]:
            covered |= _SCENE_TYPES.get(f["kind"], set())
    has_chart_fence = bool(re.search(r"^`{3,}\s*chart\b", ctx.text, re.MULTILINE))
    model_chart = _model_chart_ok(result, chart) or has_chart_fence
    blocks = _blocks_of(ctx.text)
    tables = [b for b in blocks if b["type"] == "table"][:MAX_TABLES]
    found_target = target is None

    # 1. the SQL result
    if _valid_result(result):
        if pick("sql"):
            found_target = True
            src = Source("sql", 0, "SQL 결과")
            tab = Tab(result["columns"], result["rows"], _where("sql"), bool(result.get("truncated")))
            src.cands, src.skip = shapes(ctx, tab)
            sources.append(src)
    # 2. Markdown tables
    for n, block in enumerate(tables):
        if pick("md_table", n):
            found_target = True
            src = Source("md_table", n, f"답의 표 {n + 1}")
            src.cands, src.skip = _md_figs(ctx, block, n, result if _valid_result(result) else None)
            sources.append(src)
    # 3-4. lists and prose
    if pick("text"):
        found_target = found_target or bool(ctx.text.strip())
        sources += _list_sources(ctx, blocks)
        if ctx.text.strip():
            sources.append(_prose(ctx, prose_lines(ctx.text), P))
    if not found_target:
        raise LookupError(MISSING)
    # fallback for a fence that cannot be drawn
    if target is None:
        for f in fences:
            if not f["ok"]:
                src = Source("fence", f["n"], f"모델 그림 {f['n'] + 1}")
                fig = fence_fallback(ctx, f)
                src.cands = [fig] if fig else []
                src.skip = None if fig else "건너뜀: 다시 그릴 수 없음"
                sources.append(src)
    if required:
        from . import visual_required
        return visual_required.finish(ctx, sources, required, level, forced, notes)
    return _finish(ctx, sources, covered, model_chart, notes, t0, level, forced)


_INLINE = re.compile(r"(?:(?<=^)|(?<=[\s,(]))(?P<l>\d{1,2}월|(?:19|20)\d{2}년?|Q[1-4]|[1-4]분기|[가-힣A-Za-z]{1,10})\s*(?P<v>\d[\d,]*(?:\.\d+)?)(?!\s*(?:월|일|년|주|분기|시|분|초|차|위|등|[만억천조](?!원)|[kKmMbB]\b))\s*(?P<u>%|명|건|원|개|대|회|곳|점|억원|만원|천원|달러|kg|km|ms|)?(?![0-9])")


_PCT_PIECE = re.compile(r"^(?P<l>[가-힣A-Za-z]{1,10}?)(?:가|이|는|은)?(?:\s+[가-힣 ]{1,12}?)?\s*\(?(?P<v>\d+(?:\.\d+)?)\s*%\)?[가-힣]*$")


def _bullet_flow(ctx: Ctx, steps: list[str], number: int):
    """Unnumbered bullets that read as a procedure (the question or lead-in says so)."""
    cap = ctx.P["cap"]

    def build(units):
        nodes, edges, focal, folded = _steps_to_flow(ctx, steps, units, cap)
        build.folded = folded
        return _flow_text(nodes, edges, focal)

    build.folded = 0
    text, _ = _mk_diagram(ctx, build, "diagram")
    if text is None:
        return None
    n = len(steps)
    folded = build.folded
    caption = ctx.cap(f"절차 {n}단계", f"Process, {n} steps") + (ctx.cap(f" · 앞 {n - folded}단계만 그림", "") if folded else "")
    return cand(ctx, "flow", _where("list", number), caption, {}, 0, f"목록 {n}개, 절차 → 흐름도", lang="diagram", text=text,
                comfy=4 <= n <= 7, clipped=bool(folded), sig=text)


def _list_sources(ctx: Ctx, blocks: list[dict]) -> list[Source]:
    """'label: number' lists become charts; nested lists (and a structure heading's list) become trees."""
    P = ctx.P
    out, number, heading, lead = [], 0, None, False
    for b in blocks:
        if b["type"] == "heading":
            heading, lead = b["text"], False
            continue
        if b["type"] == "paragraph" and "\n" not in b["text"] and len(b["text"]) <= 60:
            heading, lead = b["text"], True   # a one-line lead-in ("…다음으로 구성됩니다.") is a cue, not a root box
            continue
        if b["type"] != "list":
            heading = None
            continue
        if number >= MAX_LISTS:
            break
        items = b["items"]
        src = Source("list", number, "답의 글")
        deep = any(it["level"] for it in items)
        head = heading if heading and _TREE_HEAD.search(heading) else None
        pairs = _label_values([it["text"] for it in items]) if len(items) >= P["items"] else None
        if pairs and len({k for k, _ in pairs}) == len(pairs):
            src.cands, src.skip = _list_chart(ctx, pairs, number)
            out.append(src)
        elif not deep and not items[0]["ordered"] and len(items) >= P["steps"] and len(items) <= 9 \
                and (head is None or lead) and _PROCESS_WORDS.search(ctx.question + " " + (heading or "") + " " + items[0]["text"]):
            made = _bullet_flow(ctx, [it["text"] for it in items], number)
            src.cands = [made] if made else []
            src.skip = None if made else "건너뜀: 그리지 못함"
            out.append(src)
        elif (deep and not items[0]["ordered"]) or (head and not (items and items[0]["ordered"] and not deep)):
            mind = bool(_MIND.search(ctx.question) or (heading and _MIND.search(heading)))
            fig, why = _tree_fig(ctx, [{"text": it["text"], "level": it["level"]} for it in items],
                                 clip(head, 24) if head and not (lead and deep) else None, number, mind)
            if fig is not None and head:
                fig["_raw"] += .05      # the words before the list say it is a structure
            src.cands = [fig] if fig else []
            src.skip = None if fig else f"건너뜀: {why}"
            out.append(src)
        number += 1
        heading = None
    if not any(s.cands for s in out):  # '인건비가 가장 크고(60%), 임차료 20%, …': shares in one sentence
        for _, sentence in _sentences(prose_lines(ctx.text)):
            pieces = [x.strip().rstrip(".。") for x in re.split(r"[,，]\s*", sentence) if x.strip()]
            pairs = [(m["l"], m["v"] + "%") for x in pieces if (m := _PCT_PIECE.match(x))]
            if len(pairs) >= max(3, P["items"]) and len(pairs) == len(pieces) and len({k for k, _ in pairs}) == len(pairs):
                src = Source("list", number, "답의 글")
                src.cands, src.skip = _list_chart(ctx, pairs, number)
                if src.cands:
                    out.append(src)
                    number += 1
                    break
    if not any(s.cands for s in out):  # 'label number' pairs inside one sentence
        for _, sentence in _sentences(prose_lines(ctx.text)):
            pairs = [(m["l"], m["v"] + (m["u"] or "")) for m in _INLINE.finditer(sentence)]
            if len(pairs) >= max(3, P["items"]) and not any(bad_label(k) for k, _ in pairs) and len({k for k, _ in pairs}) == len(pairs) \
                    and len({re.sub(r"[\d,.\s]", "", v) for _, v in pairs}) == 1:
                src = Source("list", number, "답의 글")
                src.cands, src.skip = _list_chart(ctx, pairs, number)
                if src.cands:
                    out.append(src)
                    number += 1
                    break
    if not any(s.cands for s in out):  # consecutive 'label: number' lines that are not a list
        groups, run, last = [], [], -9
        for i, line in prose_lines(ctx.text):
            body = _body(line)
            if _label_values([body]) and not _marker(line):
                if run and i - last > 1:
                    groups.append(run)
                    run = []
                run.append(body)
                last = i
            elif run:
                groups.append(run)
                run = []
        if run:
            groups.append(run)
        for g in groups:
            pairs = _label_values(g)
            if pairs and len(pairs) >= P["items"] and len({k for k, _ in pairs}) == len(pairs):
                src = Source("list", number, "답의 글")
                src.cands, src.skip = _list_chart(ctx, pairs, number)
                out.append(src)
                number += 1
                break
    return out


def _prose(ctx: Ctx, lines, P) -> Source:
    src = Source("text", 0, "답의 글")
    order = [("sequence", d_sequence), ("state", d_state), ("timeline", d_timeline), ("er", d_er),
             ("procedure", d_procedure), ("chain", d_chain), ("cause", d_cause)]
    allowed = P["prose"]
    claimed: set[int] = set()
    near = []
    for name, fn in order:
        if allowed and name not in allowed:
            continue
        if ctx.over():
            break
        pool = [(i, l) for i, l in lines if i not in claimed]
        hit = fn(ctx, pool)
        if hit.fig is not None:
            if hit.lines & claimed:
                continue
            src.cands.append(hit.fig)
            claimed |= hit.lines
        elif hit.near:
            near.append(hit.near)
    if (not allowed or "matrix" in allowed) and not ctx.over():
        pool = [(i, l) for i, l in lines if i not in claimed]
        hit = _matrix(ctx, pool)
        if hit is not None:
            src.cands.append(hit.fig)
            claimed |= hit.lines
    if not src.cands:
        src.skip = "건너뜀: " + (near[0] if near else "그림으로 그릴 만한 구조를 찾지 못함")
    return src


def _finish(ctx: Ctx, sources: list[Source], covered: set, model_chart: bool, notes: list, t0: float, level: str, forced: bool) -> dict:
    P, want = ctx.P, ctx.want
    wanted_types = WANT_TYPES.get(want) if want else None
    explicit = forced and (ctx.target is not None or want is not None)
    decisions = list(notes)
    sql_chart = any(c["kind"] == "chart" for src in sources if src.name == "sql" for c in src.cands)
    pool: list[tuple[Source, dict]] = []
    for src in sources:
        for c in src.cands:
            c["_score"] = _score(c, ctx, bool(wanted_types and c["type"] in wanted_types))
            c["_src"] = src
        keep = []
        for c in src.cands:
            why = None
            if c["kind"] == "chart" and c["source"]["from"] in ("list", "text") and sql_chart and not explicit:
                why = "건너뜀: SQL 결과에 같은 수치가 있음"
            elif c["category"] == "chart" and c["source"]["from"] == "sql" and model_chart and not explicit:
                why = "건너뜀: 모델이 차트를 그림"
            elif c["type"] in covered and not explicit and c["kind"] == "diagram":
                why = "건너뜀: 모델이 같은 종류의 그림을 그림"
            elif wanted_types is not None and c["type"] not in wanted_types:
                why = f"건너뜀: 요청한 종류가 아님"
            elif not (explicit and want is not None) and not ctx.types.get(c["category"], True):
                why = "건너뜀: 설정에서 이 종류를 껐음"
            elif c["_score"] < P["T"]:
                why = f"건너뜀: 점수 {c['_score']:.2f}가 기준 {P['T']:.2f}보다 낮음"
            if why:
                src.skip = src.skip or why
                c["_drop"] = why
                continue
            keep.append(c)
            pool.append((src, c))
    # one per (source, kind); same data once; prose diagrams capped
    pool.sort(key=lambda sc: (-sc[1]["_score"], ORDER[sc[0].name], sc[0].n, sc[1]["type"]))
    chosen, seen_sig, seen_id, seen_kind, prose_diagrams = [], set(), set(), set(), 0
    for src, c in pool:
        ident = _id_of(c)
        key = (src.name, src.n, c["kind"], c.get("_slot", 0))
        if ident in seen_id:
            c["_drop"] = "건너뜀: 같은 그림이 이미 있음"
            continue
        if c.get("_sig") is not None and (c["kind"], c["_sig"]) in seen_sig:
            c["_drop"] = "건너뜀: 같은 자료의 그림이 이미 있음"
            continue
        mine = _labels(c) if c["kind"] == "diagram" else set()
        twin = next((o for _, o in chosen if o["category"] == c["category"] and mine and _labels(o)
                     and _overlap(mine, _labels(o)) >= .5), None)
        if twin is not None:   # the same steps drawn twice (a model's fence redrawn and the list): keep the fuller one
            if _nodes(c) > _nodes(twin):
                chosen = [(s_, o) for s_, o in chosen if o is not twin]
                twin["_drop"] = "건너뜀: 같은 내용의 그림이 이미 있음"
            else:
                c["_drop"] = "건너뜀: 같은 내용의 그림이 이미 있음"
                continue
        if key in seen_kind:
            c["_drop"] = "건너뜀: 같은 곳에서 같은 종류가 이미 있음"
            continue
        if c["kind"] == "diagram" and src.name in ("text", "list"):
            if prose_diagrams >= P["diagrams"]:
                c["_drop"] = "건너뜀: 글에서 만드는 그림 수 제한"
                continue
            prose_diagrams += 1
        seen_id.add(ident)
        seen_sig.add((c["kind"], c.get("_sig")))
        seen_kind.add(key)
        chosen.append((src, c))
    over = chosen[P["N"]:]
    chosen = chosen[:P["N"]]
    for src, c in over:
        c["_drop"] = f"건너뜀: 그림 수 제한({P['N']}개)"
    # keep 'made' lines in the order the reader sees the sources
    figures = [_public(c) for _, c in chosen]
    out_dec = list(notes)
    for src in sources:
        made = [c for s, c in chosen if s is src]
        for c in made:
            out_dec.append({"what": src.what, "made": MADE[c["type"]], "why": c["_why"]})
        dropped = [c for c in src.cands if c.get("_drop")]
        if not made:
            reason = dropped[0]["_drop"] if dropped else (src.skip or "건너뜀: 그릴 만한 내용이 없음")
            out_dec.append({"what": src.what, "made": None, "why": reason})
        else:
            for c in dropped:
                out_dec.append({"what": src.what, "made": None, "why": c["_drop"]})
    if ctx.late:
        out_dec.append({"what": "답의 글", "made": None, "why": "건너뜀: 시간 초과"})
    if not sources:
        out_dec.append({"what": "답", "made": None, "why": "건너뜀: 그림으로 그릴 내용이 없음"})
    result = {"v": VERSION, "level": "off" if forced and level == "off" else level, "figures": figures,
              "decisions": _dedupe_decisions(out_dec)[:MAX_DECISIONS], "ms": 0.0, "forced": bool(forced)}
    _fit_size(result)
    result["ms"] = round((_now() - t0) * 1000, 1)
    return result


def _dedupe_decisions(items: list[dict]) -> list[dict]:
    out = []
    for d in items:
        if d not in out:
            out.append(d)
    return out


def _fit_size(plan_: dict) -> None:
    """Drop the lowest-scoring figures until the stored plan fits MAX_PLAN_BYTES."""
    while len(json.dumps(plan_, ensure_ascii=False, default=str).encode("utf-8")) > MAX_PLAN_BYTES and plan_["figures"]:
        worst = min(range(len(plan_["figures"])), key=lambda k: (plan_["figures"][k]["score"], -k))
        gone = plan_["figures"].pop(worst)
        if plan_.get("requests"):
            from .visual_required import _kind
            for item in plan_["requests"]:
                if (item.get("status") == "added" and item["type"] in (_kind(gone), gone["type"])
                        and not any(item["type"] in (_kind(f), f["type"]) for f in plan_["figures"])):
                    item.update(status="missing", reason="그림이 저장 용량을 초과했습니다. 자료 범위를 줄여 주세요.")
        plan_["decisions"].append({"what": gone["source"]["label"], "made": None, "why": "건너뜀: 저장 크기 제한"})
        plan_["decisions"] = plan_["decisions"][:MAX_DECISIONS]


# --- the hook and the forced run ------------------------------------------------------------------------------------

def warm() -> None:
    """Load what the first plan would load (the sensitive-column check, the diagram words), so the first answer is fast."""
    try:
        _secret("x")
        _asked("", "flow")
        plan("1. a\n2. b\n3. c", {"columns": ["월", "a"], "rows": [["1월", 1], ["2월", 2], ["3월", 3]]}, None, "", "auto", {})
    except Exception:
        pass


def _required_answer(text, result, chart, question, level, settings, required, *, forced=False):
    """The answer hook and a whole-answer redraw use exactly the same sources and fallback."""
    from . import visual_complete, visual_required

    try:
        made = plan(text, result, chart, question, level, settings, forced=forced, required=required)
    except Exception:
        made = visual_required.failed(required, level, "그림을 만들지 못했습니다. 시각화 만들기로 다시 시도하세요.")
        made["forced"] = forced
    return visual_complete.fill(made, text=text, question=question, required=required)


def hook(project, hub, ask, found) -> dict:
    """`ctx.answer_hooks`: the plan of the answer, stored with it (never changes the answer's own text)."""
    from . import backends

    settings = backends.load_settings()[0]
    level = (getattr(ask, "entry", None) or {}).get("visuals")
    if level not in visuals.LEVELS:
        level = visuals.level_of(None, settings)
    required = visuals.required_of(getattr(ask, "entry", None))
    if level == "off" and not required:
        return {}
    args = (getattr(found, "text", "") or "", getattr(found, "result", None), getattr(found, "chart", None),
            getattr(ask, "question", "") or "", level, settings)
    if required:
        return {"visual_plan": _required_answer(*args, required)}
    try:
        return {"visual_plan": plan(*args)}
    except Exception:
        return {}


def forced(entry: dict, settings: dict, target=None, want=None) -> tuple[dict, int]:
    """The plan the 시각화 만들기 button makes: (the plan to store, how many figures are new). The whole answer
    replaces the stored plan; one target is merged in front. LookupError when the target is not in the answer."""
    old = entry.get("visual_plan") if isinstance(entry.get("visual_plan"), dict) else None
    level = entry.get("visuals") if entry.get("visuals") in visuals.LEVELS else visuals.level_of(None, settings)
    required = visuals.required_of(entry)
    args = (entry.get("text") or "", entry.get("result"), entry.get("chart"), entry.get("question") or "", level, settings)
    if required and target is None and not want:
        made = _required_answer(*args, required, forced=True)
    else:
        made = plan(*args, target=target, want=want, forced=True)
    if target is None:
        return made, len(made["figures"])
    base = old if old else {"v": VERSION, "level": level, "figures": [], "decisions": [], "ms": 0.0, "forced": True}
    have = [f for f in base.get("figures") or [] if isinstance(f, dict)]
    fresh = [f for f in made["figures"] if f["id"] not in {h.get("id") for h in have}]
    if required and base.get("requests"):
        # A one-table action can add a figure but must never evict an explicit selection.
        figures = (have + fresh)[:max(len(required), MAX_FIGURES)]
    else:
        figures = (made["figures"] + [h for h in have if h.get("id") not in {f["id"] for f in made["figures"]}])[:MAX_FIGURES]
    merged = {**base, "v": VERSION, "figures": figures,
              "decisions": _dedupe_decisions(made["decisions"] + [d for d in base.get("decisions") or [] if isinstance(d, dict)])[:MAX_DECISIONS],
              "ms": made["ms"], "forced": True}
    _fit_size(merged)
    return merged, sum(f in merged["figures"] for f in fresh)


# --- exports ---------------------------------------------------------------------------------------------------------

def _figures(entry: dict) -> list[dict]:
    p = entry.get("visual_plan") if isinstance(entry, dict) else None
    if not isinstance(p, dict) or not isinstance(p.get("figures"), list):
        return []
    return [f for f in p["figures"] if isinstance(f, dict) and f.get("kind") in ("chart", "kpi", "table", "diagram")]


def figure(entry: dict, n: int) -> dict | None:
    found = _figures(entry)
    return found[n] if type(n) is int and 0 <= n < len(found) else None


def result_is_secret(entry: dict) -> bool:
    result = entry.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("columns"), list):
        return False
    return any(_secret(c) for c in result["columns"])


def _fence(lang: str, text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    mark = "`" * max(3, longest + 1)
    return f"{mark}{lang}\n{text.rstrip(chr(10))}\n{mark}"


def _mask_deep(value, mask):
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [_mask_deep(v, mask) for v in value]
    if isinstance(value, dict):
        return {k: _mask_deep(v, mask) for k, v in value.items()}
    return value


def _md_cell(value) -> str:
    return " ".join(str(_shown(value)).split()).replace("\\", "\\\\").replace("|", "\\|") or " "


def export_markdown(entry: dict, mask=None) -> str:
    """The figures of the plan as Markdown fences, each after its caption in bold (design H)."""
    figures = _figures(entry)
    if not figures:
        return ""
    secret = result_is_secret(entry)
    ident = mask if callable(mask) else (lambda s: s)
    parts, note = [], False
    for f in figures:
        if f.get("source", {}).get("from") == "sql" and secret:
            note = True
            continue
        caption = ident(" ".join(str(f.get("caption") or "").split()))
        head = f"**{caption}**" if caption else ""
        kind = f["kind"]
        if kind == "chart" and isinstance(f.get("spec"), dict):
            body = _fence("chart", json.dumps(_mask_deep(f["spec"], ident), ensure_ascii=False, default=str))
        elif kind == "kpi" and isinstance(f.get("tiles"), list):
            body = "\n\n".join(_fence("kpi", json.dumps(_mask_deep({"label": t.get("label"), "value": t.get("value")}, ident),
                                                         ensure_ascii=False, default=str)) for t in f["tiles"] if isinstance(t, dict))
        elif kind == "table" and isinstance(f.get("table"), dict):
            t = f["table"]
            cols = [ident(str(c)) for c in t.get("columns") or []]
            if not cols:
                continue
            lines = ["| " + " | ".join(_md_cell(c) for c in cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
            for row in t.get("rows") or []:
                row = list(row) + [None] * (len(cols) - len(row))
                lines.append("| " + " | ".join(_md_cell(ident(v) if isinstance(v, str) else v) for v in row[:len(cols)]) + " |")
            body = "\n".join(lines)
        elif kind == "diagram" and f.get("lang") in DRAWN and isinstance(f.get("text"), str):
            body = _fence(f["lang"], ident(f["text"]))
        else:
            continue
        parts.append((head + "\n\n" if head else "") + body)
    if note:
        parts.append(SECRET_NOTE)
    return "\n\n".join(parts)


def slide_blocks(entry: dict) -> list[tuple[str, dict]]:
    """(caption, deck block) for the auto deck: up to 3 charts and the diagrams (design H)."""
    secret = result_is_secret(entry)
    out, charts = [], 0
    for f in _figures(entry):
        if f.get("source", {}).get("from") == "sql" and secret:
            continue
        caption = str(f.get("caption") or "")[:60] or ("차트" if f["kind"] == "chart" else "그림")
        if f["kind"] == "chart" and isinstance(f.get("spec"), dict) and charts < 3:
            charts += 1
            out.append((caption, {"type": "chart", "spec": f["spec"]}))
        elif f["kind"] == "diagram" and f.get("lang") in DRAWN and isinstance(f.get("text"), str):
            out.append((caption, {"type": "diagram", "lang": f["lang"], "text": f["text"]}))
    return out[:6]
