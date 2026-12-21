"""Answers with pictures by default (설정 › 대화 › 시각화 기본 포함): the level, the note that goes with a
question, and the repairs of what a model writes wrong.

Levels: "always" (항상, the default the owner asked for), "auto" (자동, the model decides) and "off" (끔). A
conversation may override the saved level (its node's `visuals`). The note goes through `ctx.extra_hooks`
like chart.CHART_RULE; agent.SYSTEM and agent.FORMAT are never touched. Its words are pinned by
tests/test_visuals.py.

Repairs (pure, no I/O): numbers a model wrote as text ("1,234", "12%", "42건"; a multiplier word such as
만·억·k is refused, never guessed), a chart kind that is not one of the six (the closest one), `y` given as one name, and a diagram fence
with another language word or without its first line (```sequence, a mermaid block that starts with a
message). A fence that still cannot be drawn is counted, so the page can say so and offer 다시 그리기.
"""
from __future__ import annotations

import re

from . import modepick

LEVELS = ("off", "less", "auto", "always")
WORDS = {"off": "끄기", "less": "적게", "auto": "자동", "always": "많이"}
DEFAULT = "always"

# --- the notes (Korean, as CHART_RULE and diagram.RULE are) ----------------------------------------------

# 항상, a 자료 질문: short, with one example of each grammar, for weaker models too.
VISUAL_RULE = """[시각화: 항상] 내용이 있는 답에는 표·차트·다이어그램을 함께 보인다. 순서: 짧은 설명 글 먼저, 그다음 그림.
그림마다 바로 앞에 한 줄 이유를 쓴다(예: "차트: 월별 추이", "시퀀스: 호스트와 장치의 명령 순서").
1) 조회 결과는 표로 보인다(report.sql 의 결과가 표가 된다).
2) 수치가 항목·시간·두 수치·구성비에 걸치면 report.chart 도 넣는다: bar 항목 비교, line 시간 추이, area 누적 추이,
stacked 항목별 구성, scatter 두 수치 관계, donut 구성비(6개 이하). 축은 하나, 계열은 6개까지, 단위가 다르면 나눈다.
예: "chart": {"type": "line", "title": "월별 매출", "x": "월", "y": ["매출"]}
3) 절차·흐름·구조는 ```diagram, 주고받는 메시지(프로토콜·요청/응답·타이밍·레지스터 순서)는 ```mermaid sequenceDiagram,
상태 변화는 ```mermaid stateDiagram-v2 로 그린다. 선 문자(│ ─ ┌ +--+)로 그리지 않는다.
```diagram
req: 요청
chk: 유효한가? @판단
ok: 처리 #강조
req -> chk
chk -> ok: 예
```
```mermaid
sequenceDiagram
  participant H as 호스트
  participant D as 장치
  H->>D: 명령
  D-->>H: 응답
```
4) 수치 하나면 그림 없이 숫자만. 꾸미기용 그림은 넣지 않는다."""

# 항상, 일반 대화 (no report tool, no table from a query): Markdown tables and the same diagrams.
VISUAL_RULE_PLAIN = """[시각화: 항상] 내용이 있는 답에는 표나 다이어그램을 함께 보인다. 짧은 설명 글 먼저, 그다음 그림.
그림마다 바로 앞에 한 줄 이유를 쓴다(예: "표: 방식 비교", "시퀀스: 요청과 응답 순서").
비교·목록·수치는 Markdown 표로. 절차·흐름·구조는 ```diagram(한 줄에 하나: `id: 상자 이름`, `a -> b: 글`),
주고받는 메시지는 ```mermaid sequenceDiagram(`A->>B: 요청`, `B-->>A: 응답`), 상태 변화는 ```mermaid stateDiagram-v2.
선 문자로 그리지 않는다. 한 문장으로 끝나는 답이나 꾸미기용 그림은 넣지 않는다."""

# 빠른 답: tables, and at most one picture.
VISUAL_FAST = """[시각화: 빠른 답] 결과는 표로 보인다. 도움이 되면 차트나 다이어그램 하나만 더한다(앞에 한 줄 이유).
차트는 report.chart(bar·line·area·stacked·scatter·donut), 흐름은 ```diagram, 메시지 순서는 ```mermaid sequenceDiagram."""

# 자동: the model decides; only the forms are named.
VISUAL_AUTO = """[시각화: 자동] 표·차트·다이어그램이 이해를 도울 때만 넣는다(앞에 한 줄 이유). 차트는 report.chart,
흐름·구조는 ```diagram, 메시지 순서는 ```mermaid sequenceDiagram, 상태는 ```mermaid stateDiagram-v2."""


def check_level(value) -> str:
    if isinstance(value, str) and value in LEVELS:
        return value
    raise ValueError("시각화 기본 포함은 off, less, auto, always 중 하나여야 합니다.")


def level_of(node: dict | None, settings: dict | None) -> str:
    """The conversation's own level, else the saved one, else the default."""
    for found in ((node or {}).get("visuals"), (settings or {}).get("visuals")):
        if found in LEVELS:
            return found
    return DEFAULT


def mode_of(node: dict | None, settings: dict | None) -> str:
    """"plain" (일반 대화 that looks nothing up, branch plain-chat), "fast" (빠른 답, branch fast-answers) or
    "data". Read from the node's fields of those branches; on a branch without them it is always "data"."""
    node = node or {}
    if node.get("mode") == "plain" and not node.get("search"):
        return "plain"
    if modepick.normalize(node.get("answer_mode") or (settings or {}).get("answer_mode"), None) == "light":
        return "fast"
    return "data"


def note_for(level: str, mode: str = "data") -> str | None:
    from . import visual_hints

    found = visual_hints.note(level, mode)
    if found:
        return found
    if level == "off":
        return None
    if level == "auto":
        return VISUAL_AUTO
    return {"plain": VISUAL_RULE_PLAIN, "fast": VISUAL_FAST}.get(mode, VISUAL_RULE)


def saved_level() -> str:
    from . import backends

    return level_of(None, backends.load_settings()[0])


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the note of the level and mode; the level goes in the entry (the 근거 panel says it)."""
    from . import backends

    settings = backends.load_settings()[0]
    level = level_of(node, settings)
    note = note_for(level, mode_of(node, settings))
    return ([note] if note else []), None, {"visuals": level}


# --- numbers written as text ------------------------------------------------------------------------------

_NUMBER = re.compile(r"[₩$€£¥]?\s*([+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+))\s*(%|[A-Za-z가-힣]{1,4})?")
MULTIPLIERS = {"천", "만", "억", "조", "k", "m", "b", "bn", "mn"}  # 3.5억 is not 3.5: refused, not guessed
_GROUPED = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?|[+-]?\.\d+")


def to_number(value):
    """A number as a chart may use it: numbers as they are; text like "1,234", "12.5%", "₩3,000", "42건" as the
    number; None for empty, "-", "N/A". Anything else raises ValueError. static/visuals.js toNumber is the same
    (tests/test_visuals.py compares)."""
    if value is None or isinstance(value, bool):
        if isinstance(value, bool):
            raise ValueError("boolean")
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if text in ("", "-", "–", "—") or text.lower() in ("n/a", "na", "null", "none"):
        return None
    found = _NUMBER.fullmatch(text)
    if not found or not _GROUPED.fullmatch(found[1]):
        raise ValueError(text)
    if found[2] and found[2].lower() in MULTIPLIERS:
        raise ValueError(text)
    digits = found[1].replace(",", "")
    number = float(digits)
    return int(number) if re.fullmatch(r"[+-]?\d+", digits) and abs(number) < 2 ** 53 else number


# --- chart kinds ---------------------------------------------------------------------------------------------

KINDS = ("bar", "line", "area", "stacked", "scatter", "donut")
ALIASES = {"column": "bar", "columns": "bar", "histogram": "bar", "barh": "bar", "hbar": "bar", "horizontalbar": "bar",
           "막대": "bar", "timeseries": "line", "trend": "line", "spline": "line", "선": "line", "꺾은선": "line",
           "stackedarea": "area", "영역": "area", "stackedbar": "stacked", "stack": "stacked", "누적": "stacked",
           "누적막대": "stacked", "point": "scatter", "points": "scatter", "bubble": "scatter", "dot": "scatter",
           "산점도": "scatter", "pie": "donut", "doughnut": "donut", "ring": "donut", "도넛": "donut", "파이": "donut",
           "원": "donut"}


def closest_kind(kind) -> str:
    """One of the six for what a model wrote: "Pie" → donut, "stacked_bar" → stacked, "line chart" → line; bar
    when nothing fits."""
    word = re.sub(r"[\s_\-]+|chart$|차트$|그래프$", "", str(kind or "").strip().lower())
    word = re.sub(r"chart$|차트$|그래프$", "", word)
    if word in KINDS:
        return word
    if word in ALIASES:
        return ALIASES[word]
    for name in KINDS:
        if word.startswith(name):
            return name
    return "bar"


def repair_chart(chart) -> dict | None:
    """The chart object of a report with the common mistakes mended, or None when there is nothing to mend
    into a chart (no x, no y)."""
    if not isinstance(chart, dict):
        return None
    y = chart.get("y")
    y = [y] if isinstance(y, str) else [str(name) for name in y] if isinstance(y, list) else []
    x = chart.get("x")
    if not isinstance(x, str) or not x or not y:
        return chart if chart.get("x") and chart.get("y") else None
    return {**chart, "type": closest_kind(chart.get("type")), "title": str(chart.get("title") or ""), "x": x, "y": y}


# --- diagram fences --------------------------------------------------------------------------------------------

FENCE = re.compile(r"^(?P<open>`{3,})[ \t]*(?P<lang>[\w-]*)[^\n]*\n(?P<body>.*?)^(?P=open)[ \t]*$", re.MULTILINE | re.DOTALL)
WAVE_ALIASES = frozenset({"wavedrom", "timing", "waveform"})  # renamed to ```wave
FENCE_ALIASES = {"sequence": "sequenceDiagram", "sequencediagram": "sequenceDiagram", "seq": "sequenceDiagram",
                 "flowchart": "flowchart TD", "flow": "flowchart TD", "graph": "flowchart TD",
                 "state": "stateDiagram-v2", "statediagram": "stateDiagram-v2", "statediagram-v2": "stateDiagram-v2"}
HEADS = re.compile(r"\s*(?:%%[^\n]*\n\s*)*(?:flowchart|graph|sequenceDiagram|stateDiagram(?:-v2)?|erDiagram|timeline|"
                   r"gantt|classDiagram|pie|journey|mindmap|gitGraph)\b")
_MESSAGE = re.compile(r"^\s*(?:participant|actor)\s|^[^\n:]*?(?:-->>|->>|--\)|-\)|--x|-x)[^\n]*:", re.MULTILINE)
_STATE = re.compile(r"\[\*\]")
_FLOW = re.compile(r"-->|---|==>|-\.->")
MAX_FENCES = 40


def head_of(body: str) -> str | None:
    """The first line a mermaid block forgot, guessed from its lines; None when it has one or none fits."""
    if HEADS.match(body):
        return None
    if _MESSAGE.search(body):
        return "sequenceDiagram"
    if _STATE.search(body):
        return "stateDiagram-v2"
    if _FLOW.search(body):
        return "flowchart TD"
    return None


def repair_fences(text: str) -> tuple[str, int]:
    """(text, how many fences were mended): ```sequence / ```flowchart / ```state become ```mermaid with their
    first line; a ```mermaid block without its first line gets the one its lines show. Nothing else changes."""
    fixed = 0

    def one(found: re.Match) -> str:
        nonlocal fixed
        lang, body = found["lang"].lower(), found["body"]
        if lang in WAVE_ALIASES:
            fixed += 1
            return f"{found['open']}wave\n" + body + found["open"]
        if lang in FENCE_ALIASES:
            head = None if HEADS.match(body) else FENCE_ALIASES[lang]
        elif lang == "mermaid":
            head = head_of(body)
            if head is None:
                return found[0]
        else:
            return found[0]
        fixed += 1
        return f"{found['open']}mermaid\n" + (f"{head}\n" if head else "") + body + found["open"]

    if not isinstance(text, str) or "```" not in text:
        return text, 0
    return FENCE.sub(one, text), fixed


def check_fences(text: str) -> list[dict]:
    """[{"n": the fence's number among the drawn ones (0-based), "lang", "why"}] of the diagram fences that
    cannot be drawn. Each is read by the drawing's own reader, which keeps its own caps."""
    from . import diagram_svg
    from .diagram import DiagramError

    failed, n = [], 0
    for found in FENCE.finditer(text or ""):
        lang = found["lang"].lower()
        if lang not in ("diagram", "mermaid", "wave"):
            continue
        if n >= MAX_FENCES:
            break
        try:
            if lang == "wave":
                from . import wave_svg
                why = wave_svg.problem(found["body"].rstrip("\n"))
                if why:
                    failed.append({"n": n, "lang": lang, "why": why[:200]})
                n += 1
                continue
            diagram_svg.scene_of(lang, found["body"].rstrip("\n"))
        except DiagramError as exc:
            failed.append({"n": n, "lang": lang, "why": diagram_svg.why(exc)[:200]})
        except Exception:  # a reader's own bug: the page draws it or says it could not
            failed.append({"n": n, "lang": lang, "why": "그리지 못했습니다."})
        n += 1
    return failed


def freeze_fences(text: str, found=None, ask=None, project=None) -> tuple[str, int]:
    """(text, how many ```wave fences were frozen): each `from:` of a wave fence is replaced by its data (an
    envelope or an exact CSV, wave_svg.freeze), so what is stored, shared and exported needs no data access."""
    if "```wave" not in text:
        return text, 0
    from . import scoped, wave_data, wave_svg

    only = getattr(getattr(ask, "extra", None), "only", None)
    if only is not None and project is not None:  # a question limited to some sources reads the copy that holds only those
        try:
            project = scoped.narrowed(project, only)
        except Exception:  # no copy, no table: `from: table` is then not resolved
            project = None
    data = wave_data.resolver(project, getattr(found, "result", None), tables=not getattr(ask, "plain", False))
    count = 0

    def one(m: re.Match) -> str:
        nonlocal count
        if m["lang"].lower() != "wave":
            return m[0]
        body, n = wave_svg.freeze(m["body"], data)
        count += n
        return m[0] if not n else f"{m['open']}wave\n{body.rstrip(chr(10))}\n{m['open']}"

    return FENCE.sub(one, text), count


def answer_hook(project, hub, ask, found) -> dict:
    """`ctx.answer_hooks`: the fences mended in the answer's text, and what still cannot be drawn."""
    text = getattr(found, "text", "") or ""
    if "```" not in text:
        return {}
    text, fixed = repair_fences(text)
    text, frozen = freeze_fences(text, found, ask, project)
    fixed += frozen
    if fixed:
        found.text = text
    failed = check_fences(text)
    if not fixed and not failed:
        return {}
    return {"visual_check": {"fixed": fixed, "failed": failed}}
