"""The notes that go to the model with a question, by 시각화 level and mode (design B.6). The planner of
`visual_plan` draws what the model leaves out; these notes make a weaker model leave out less. Short on purpose:
at most 1,400 characters for 자동, exactly six compact examples, every example drawable by the app's own readers
(tests/test_visual_hints.py draws each). `visuals.note_for` asks `note` first; the old VISUAL_RULE* constants stay
(their words are pinned) and are the body of 많이.
"""
from __future__ import annotations

from . import visuals

MAX_AUTO = 1400

RULES = """수치 결과에는 반드시 차트를, 절차에는 반드시 흐름도를 함께 낸다.
차트는 report.chart, 없으면 머리글과 숫자 열이 있는 Markdown 표(앱이 차트로 그린다).
그림마다 앞에 한 줄 이유. 선 문자로 그리지 않는다. 값은 결과에 있는 것만 쓴다.
한 문장 답·수치 하나에는 그림 없음."""

RULES_PLAIN = """수치 결과에는 반드시 차트를, 절차에는 반드시 흐름도를 함께 낸다.
차트는 머리글과 숫자 열이 있는 Markdown 표(앱이 차트로 그린다).
그림마다 앞에 한 줄 이유. 선 문자로 그리지 않는다. 값은 표에 있는 것만 쓴다. 한 문장 답에는 그림 없음."""

TAIL = "수치 결과에는 반드시 차트를, 절차에는 반드시 흐름도를 함께 낸다. 값은 결과에 있는 것만 쓴다."

EX_CHART = '예1) 수치: "chart": {"type":"line","x":"월","y":["매출"]}'
EX_TABLE = "예1) 수치:\n| 월 | 매출 |\n|---|---|\n| 1월 | 10 |\n| 2월 | 12 |\n| 3월 | 15 |"
EXAMPLES = [
    '예2) 절차: 번호 목록과 함께\n```diagram\na: 접수\nb: 확인 #강조\na -> b\n```',
    "예3) 메시지:\n```mermaid\nsequenceDiagram\n  A->>B: 요청\n  B-->>A: 응답\n```",
    "예4) 상태:\n```mermaid\nstateDiagram-v2\n  [*] --> 대기\n  대기 --> 실행: 시작\n```",
    "예5) 일정:\n```mermaid\ntimeline\n  2024-01 : 시작\n  2024-03 : 출시\n```",
    "예6) 구조:\n```diagram\na -> b\na -> c\n```",
]


def examples(plain: bool = False, count: int = 6) -> list[str]:
    return ([EX_TABLE if plain else EX_CHART] + EXAMPLES)[:count]


def auto_note(plain: bool = False) -> str:
    head = "[시각화: 자동] 앱이 답을 읽고 빠진 그림을 더하지만, 모델도 그림을 낸다.\n"
    return head + (RULES_PLAIN if plain else RULES) + "\n" + "\n".join(examples(plain))


def less_note(plain: bool = False) -> str:
    head = "[시각화: 적게] 가장 중요한 그림 하나만 낸다(앞에 한 줄 이유). 선 문자로 그리지 않는다. 값은 결과에 있는 것만 쓴다.\n"
    return head + "\n".join(examples(plain, 2))


def note(level: str, mode: str = "data") -> str | None:
    """The note of a level and mode, or None when `visuals.note_for` keeps its own (끄기; 많이 in 빠른 답)."""
    plain = mode == "plain"
    if level == "auto":
        return less_note(plain) if mode == "fast" else auto_note(plain)
    if level == "less":
        return less_note(plain)
    if level == "always":
        if mode == "fast":
            return None
        return (visuals.VISUAL_RULE_PLAIN if plain else visuals.VISUAL_RULE) + "\n" + TAIL
    return None
