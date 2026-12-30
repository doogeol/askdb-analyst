"""Whole answers, not only the extractor, must satisfy every chosen view."""
import json
from types import SimpleNamespace

import pytest

from askdb import backends, diagram_svg, md, visual_plan as vp, visuals

ALL = list(visuals.REQUIRED_TYPES)


def make(monkeypatch, text, required=ALL, result=None):
    monkeypatch.setattr(backends, "load_settings", lambda: ({"visual_max": 1}, None))
    ask = SimpleNamespace(entry={"visuals": "off", "visual_required": required}, question="절전 모드 동작은?")
    return vp.hook(None, None, ask, SimpleNamespace(text=text, result=result))["visual_plan"]


def validate(plan):
    assert [r["type"] for r in plan["requests"]] == ALL
    assert all(not r.get("reason") and r["status"] in ("included", "added") for r in plan["requests"])
    figures = plan["figures"]
    assert len({f["id"] for f in figures}) + sum(r["status"] == "included" for r in plan["requests"]) == len(ALL)
    assert len(json.dumps(plan, ensure_ascii=False).encode()) <= vp.MAX_PLAN_BYTES
    for f in figures:
        if f["kind"] == "diagram":
            scene, record = diagram_svg.checked_scene(f["lang"], f["text"])
            assert record.get("state") != "unfixed", (scene.kind, f["text"], record)
            assert "<svg" in diagram_svg.render(f["lang"], f["text"]).svg
        elif f["kind"] == "chart":
            assert all(len(s["values"]) == len(f["spec"]["x"]) for s in f["spec"]["series"])


@pytest.mark.parametrize("text", ["예", "", "장치는 절전 모드입니다.", "## 전원\n\n대기 상태입니다.\n\n## 연결\n\n앱에서 시작합니다.",
                                  "\x60\x60\x60sql\nselect 'example'\n\x60\x60\x60", "표 없는 긴 자료입니다. " * 10000],
                         ids=["yes", "empty", "sentence", "headings", "code", "long"])
def test_render_all_even_for_one_word(monkeypatch, text):
    plan = make(monkeypatch, text)
    validate(plan)
    assert "빠진" not in str(plan) and "건너뜀" not in str(plan)
    assert len(md.blocks(vp.export_markdown({"visual_plan": plan}))) >= 18


def test_metric_priority_and_storage(monkeypatch):
    result = {"columns": ["기기", "거리(m)"], "rows": [["A", 12], ["B", 34]]}
    plan = make(monkeypatch, "거리 비교", result=result)
    validate(plan)
    bar = next(f for f in plan["figures"] if f["type"] == "bar" and f["source"]["from"] == "sql")
    assert bar["spec"]["series"][0]["values"] == [12, 34]
    result["rows"] = [["가" * 90 + str(n), n] for n in range(500)]
    validate(make(monkeypatch, "거리 비교", result=result))
    result["columns"][0] = "password"
    secret = make(monkeypatch, "거리 비교", result=result)
    validate(secret)
    assert "가가가가" not in str(secret)


def test_selected_only_and_redraw(monkeypatch):
    text = "한 줄 요약"
    required = ["wave", "scatter", "timeline"]
    plan = make(monkeypatch, text, required)
    assert [f["type"] for f in plan["figures"]] == required
    again, n = vp.forced({"text": text, "question": "절전 모드 동작은?", "visual_required": required}, {})
    assert n == 3 and again["figures"] == plan["figures"]
    assert "포함 여부" in plan["figures"][0]["caption"]
    assert "부족한 자료를 명시" not in visuals.required_note(required, "plain")

def test_derived_labels_never_reveal_code_or_secret_cells():
    from askdb.visual_complete import _text_views

    text = "password: doNotEcho\n\n|password|\n|---|\n|doNotEcho|"
    query = "인증\n\n~~~sql\ndoNotEcho\n~~~\n\n|token|\n|---|\n|doNotEcho|"
    assert "doNotEcho" not in str(_text_views(text, query, False))
