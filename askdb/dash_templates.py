"""Built-in dashboard templates (design-dashboard-tree §3.1): a list of cards, slots for what the person fills.

`{{날짜}}` and `{{제목}}` in a text are filled by `fill`. A template holds no SQL: a slot is filled from a
stored answer, never from here.
"""
from __future__ import annotations

import datetime as dt
import secrets

BUILTINS = {
    "blank": {"title": "빈 대시보드", "cards": []},
    "metrics": {"title": "핵심 지표", "cards": [
        *[{"type": "slot", "want": "number", "hint": "숫자 한 개로 보일 조회", "w": 3, "h": 1}] * 4,
        {"type": "slot", "want": "chart", "hint": "추이를 보일 차트", "w": 12, "h": 3}]},
    "overview": {"title": "표와 차트", "cards": [
        {"type": "slot", "want": "chart", "hint": "차트로 보일 조회", "w": 6, "h": 3},
        {"type": "slot", "want": "table", "hint": "표로 보일 조회", "w": 6, "h": 3},
        {"type": "text", "text": "{{제목}} · {{날짜}}", "w": 12, "h": 1}]},
    "weekly": {"title": "주간 보고", "cards": [
        {"type": "text", "text": "{{제목}} · {{날짜}} 주", "w": 12, "h": 1},
        *[{"type": "slot", "want": "number", "hint": "이번 주 숫자", "w": 4, "h": 1}] * 3,
        {"type": "slot", "want": "chart", "hint": "주간 추이", "w": 6, "h": 3},
        {"type": "slot", "want": "table", "hint": "자세한 표", "w": 6, "h": 3},
        {"type": "text", "text": "메모", "w": 12, "h": 1}]},
    "apps": {"title": "앱 모음", "cards": [
        {"type": "text", "text": "{{제목}}", "w": 12, "h": 1},
        {"type": "slot", "want": "app", "hint": "웹 앱", "w": 6, "h": 5},
        {"type": "slot", "want": "app", "hint": "웹 앱", "w": 6, "h": 5},
        {"type": "link", "title": "위키 열기", "url": "#/wiki", "w": 3, "h": 1}]},
}


def listing() -> list[dict]:
    return [{"id": key, "title": item["title"], "cards": len(item["cards"])} for key, item in BUILTINS.items()]


def fill(text: str, title: str) -> str:
    return text.replace("{{날짜}}", dt.date.today().isoformat()).replace("{{제목}}", title)


def cards(template, title: str) -> list[dict] | None:
    """New cards (fresh ids) of a template, None when there is no such template."""
    item = BUILTINS.get(template or "blank")
    if item is None:
        return None
    out = []
    for card in item["cards"]:
        made = {"id": f"d{secrets.token_hex(5)}", **card}
        if made["type"] == "text":
            made["text"] = fill(made["text"], title)
        out.append(made)
    return out
