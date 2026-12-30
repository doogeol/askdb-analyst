"""Saved research and chat answers draw measured JSON fences without losing their original source."""
import json

import pytest

from askdb import chats, report_layout, visual_plan
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def fence(lang, obj):
    return f"```{lang}\n{json.dumps(obj, ensure_ascii=False)}\n```"


def test_research_report_and_chat_draw_numeric_evidence(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "장치 연결")["id"]
    label = "<img src=x onerror=alert(1)>"
    bar = {"type": "bar", "x": ["A", "B"], "series": [{"name": "성공", "values": [1, 3]}]}
    scatter = {**bar, "type": "scatter", "xv": [10, 17], "xname": "전류", "title": "전류와 성공"}
    figs = [
        {"id": "vp-00000001", "kind": "chart", "type": "bar", "caption": "성공 비교", "spec": bar},
        {"id": "vp-00000002", "kind": "chart", "type": "scatter", "caption": "전류와 성공", "spec": scatter},
        {"id": "vp-00000003", "kind": "kpi", "type": "kpi", "caption": "요약",
         "tiles": [{"label": "오류", "value": 0}, {"label": label, "value": "3회"}]},
        {"id": "vp-00000004", "kind": "table", "type": "table", "caption": "성공 건수",
         "table": {"columns": ["장치", "건수"], "rows": [["A", 1], ["B", 3]]}},
    ]
    plan = {"v": 1, "figures": figs}
    report = "## 측정 결과\n\n두 장치 비교 [S1]\n\n" + visual_plan.export_markdown({"visual_plan": plan})
    bad = [
        fence("chart", {**bar, "series": [None]}),
        fence("chart", {**bar, "series": [{"name": "성공", "values": [1]}]}),
        fence("chart", {**bar, "series": [{"name": "성공", "values": [1, True]}]}),
        fence("chart", {**bar, "series": [{"name": "성공", "values": [1, "2"]}]}),
        fence("chart", {**bar, "type": "script"}),
        fence("chart", {**bar, "type": "donut", "series": [{"values": [-1, 2]}]}),
        fence("chart", {**bar, "type": "stacked"}),
        fence("chart", {**scatter, "xv": [1, "2"]}),
        fence("chart", {**bar, "type": "scatter", "x": ["0x10", 2]}),
        fence("kpi", {"label": label, "value": {"html": label}}),
        fence("kpi", {"label": "값 누락"}),
    ]
    # Adjacent readings must still allow both numeric axes to complete.
    adjacent = {"kind": "scatter", "x": ["1", "1.0000000000000002"], "series": [{"values": [1, 1.0000000000000002]}]}
    valid = [fence("chart", {**bar, "title": label}), fence("kpi", {"label": "장치", "value": 2}), fence("chart", adjacent)]
    for eid, text, extra in [("r1", report, {"research": "research1", "report_layout": report_layout.view(report)}),
                             ("a1", "\n\n".join(valid + bad), {}),
                             ("a2", "장치별 비교", {"visual_plan": plan, "visual_required": ["bar", "scatter", "kpi", "table"]})]:
        store.append(cid, {"id": eid, "question": "장치 연결 " + eid, "at": "2026-12-17T10:00:00", "text": text,
                           "chart": None, "result": None, "sql": None, "assumptions": [], "error": None, **extra})

    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.answer .md').length === 3")
        page.settle(5)
        page.evaluate("window.answers = [...document.querySelectorAll('.answer')]")
        page.evaluate("answers[0].scrollIntoView({block:'start'})")
        page.settle(5)
        assert page.evaluate("answers[0].querySelectorAll('.md .ch-svg').length") == 2
        assert page.evaluate("answers[0].querySelectorAll('.md .rs-cite').length") == 1
        assert page.evaluate("answers[0].querySelector('.md .tablecard tbody tr')?.textContent")
        assert page.evaluate("[...answers[0].querySelectorAll('.md .vp-tile dd')].map(e=>e.textContent)") == ["0", "3회"]
        assert page.evaluate("answers[0].querySelectorAll('.md .codebox pre').length") == 0
        assert page.evaluate("answers[0].querySelector('.md .vp-tiles')?.childElementCount") == 2
        assert page.evaluate("answers[0].querySelector('.md .chart-title')?.offsetWidth") == 0
        assert page.evaluate("[...answers[0].querySelectorAll('.md>p')].map(p=>p.textContent)"
                             ".filter(t=>t.startsWith('그림 ')).slice(0,2)") == ["그림 1 · 측정 결과", "그림 2 · 측정 결과"]
        assert page.evaluate("!document.querySelector('.answer .md img, .answer .md script')")
        assert page.evaluate("answers[1].querySelector('.md .chart-title')?.textContent") == label
        assert page.evaluate("answers[1].querySelectorAll('.md .ch-svg').length") == 2
        assert page.evaluate("!answers[1].querySelector('.ch-svg [cx=NaN], .ch-svg [cy=NaN]')")
        assert page.evaluate("answers[1].querySelector('.md .vp-tile dd')?.textContent") == "2"
        assert page.evaluate("answers[1].querySelectorAll('.md .codebox pre').length") == len(bad)
        assert page.evaluate("answers[2].querySelectorAll('.vp-fig').length") == 4
        assert page.evaluate("!answers[2].querySelector('.vp-missing, .vp-fig .chart-title')")
        assert page.evaluate("[...answers[2].querySelectorAll('.vp-fig>figcaption')].map(e=>e.textContent)") == [
            fig["caption"] for fig in figs]
        page.evaluate("answers[0].querySelector('.md .ch-tablebtn').click()")
        page.wait("answers[0].querySelector('.chart table')?.offsetWidth")
        page.evaluate("answers[0].querySelector('.md .vp-inline summary').click()")
        page.wait("answers[0].querySelector('.md .vp-inline pre')?.offsetWidth")
        assert json.loads(page.evaluate("answers[0].querySelector('.md .vp-inline pre').textContent")) == bar
        for width in (1280, 390):
            page.dark(width == 390)
            page.size(width, 825, touch=width < 500)
            page.settle(5)
            page.evaluate("answers[0].querySelector('.vp-inline').scrollIntoView({block:'start'})")
            page.settle(14)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("[...document.querySelectorAll('.answer .ch-svg')].every(svg=>"
                                 "svg.clientWidth>0 && svg.clientWidth<=svg.closest('.answer').clientWidth)")


def test_short_reply_and_exported_report_render_all_eighteen_figures(tmp_path):
    from askdb import research_report, research_visuals, visuals

    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "절전 동작")["id"]
    entry = {"id": "e1", "question": "절전 모드 동작은?", "at": "2026-12-17T10:00:00", "text": "예",
             "chart": None, "result": None, "sql": None, "assumptions": [], "error": None}
    choices = list(visuals.REQUIRED_TYPES)
    plan, count = visual_plan.forced({**entry, "visual_required": choices}, {"visual_max": 1})
    assert count == 18
    store.append(cid, {**entry, "visual_required": choices, "visual_plan": plan})
    questions = [{"id": "q1", "text": "대기 전류"}, {"id": "q2", "text": "절전 전류"}]
    findings = {"q1": {"findings": [{"sources": ["S1"]}]}, "q2": {"findings": [{"sources": ["S2"]}]}}
    sources = [{"id": "S1", "kind": "doc"}, {"id": "S2", "kind": "sql"}]
    figures = research_visuals.section(entry["question"], "전류 비교", [], questions, findings, sources)
    draft = research_report.assemble("전류", entry["question"], "전류 비교 [S1]", "", [("조사 결과 시각화", figures)],
                                     [], "전류 측정", [], "", "2026-12-17")
    report, _ = research_report.verify(draft, {item["id"]: item for item in sources})
    store.append(cid, {**entry, "id": "r1", "research": "research1", "report_layout": report_layout.view(report), "text": report})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.answer .md').length === 2")
        page.settle(5)
        assert page.evaluate("document.querySelectorAll('.answer .vp-fig').length") == 18
        assert page.evaluate("document.querySelector('.answer .vp-summary').textContent") == "필수 시각화 18종 반영"
        assert page.evaluate("!document.querySelector('.answer .vp-missing, .answer details .vp-fig')")
        for host, tiles in [(".answer .vp", 2), (".answer .md:has(.vp-inline)", 3)]:
            page.evaluate(f"window.shown = document.querySelector('{host}'); shown.scrollIntoView()")
            page.wait("shown.querySelectorAll('.ch-svg').length===8")
            page.wait("shown.querySelectorAll('.wk-diagram-view').length===7")
            page.wait("shown.querySelector('.mm-svg')?.clientWidth")
            page.wait("shown.querySelector('.wv-view img')?.naturalWidth")
            assert page.evaluate("shown.querySelector('.tablecard table, .vp-table tbody')?.textContent")
            assert page.evaluate("shown.querySelectorAll('.vp-tile').length") == tiles
            assert page.evaluate("!shown.querySelector('.vis-fail, .mm-empty, .wk-diagram-why')")
            assert page.evaluate("!shown.innerText.includes('그림 1. 조회 결과')")
        assert page.evaluate("[...shown.querySelectorAll('.vp-tile dd')].map(t=>t.textContent)") == ["2", "2", "2"]
        page.size(390, 825, touch=True)
        page.settle(15)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
