"""Choose multiple figures, submit through the actual web UI and reopen the saved answer."""
from unittest.mock import AsyncMock

import pytest

from askdb import agent, chats, web
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import click, find

pytestmark = pytest.mark.browser


def options(page):
    page.wait("['visuals','composer-more'].some(k => document.querySelector('[data-key='+k+']')?.offsetWidth)")
    if not page.evaluate(f"{find('[data-key=visuals]')}?.offsetWidth"):
        click(page, "[data-key=composer-more]")
    click(page, "[data-key=visuals]")
    click(page, "[data-key=visuals-required]")
    page.wait("document.querySelectorAll('dialog[open].vis-required input[name=visual_required]').length === 18")


@pytest.mark.parametrize("width", [1400, 390])
def test_choose_required_in_plain_chat(tmp_path, monkeypatch, width):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "장치 검토", mode="plain")["id"]
    store.update(cid, visuals="off")
    other = store.create("chat", None, "다른 대화", mode="plain")["id"]
    answer = agent.Answer(text="1. 부팅\n2. 절전\n3. 복귀\n\n| 항목 | 시간(ms) |\n|---|---|\n| 부팅 | 30 |\n| 절전 | 15 |\n| 복귀 | 18 |")
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setattr(web, "answered", AsyncMock(return_value=(answer, None)))
    monkeypatch.setattr(web.ctxwindow, "ask_anthropic", AsyncMock())
    with opened(project, "ask/" + cid) as page:
        page.size(width, 830, touch=width < 500)
        page.wait("document.querySelector('#question')?.offsetWidth")
        page.settle(5)
        options(page)
        click(page, "[data-key=visuals-all]")
        assert page.evaluate("document.querySelectorAll('.vis-options input:checked').length") == 18
        click(page, "[data-key=visuals-clear]")
        assert page.evaluate("document.querySelectorAll('.vis-options input:checked').length") == 0
        for kind in ["chart", "table", "flow", "wave"]:
            click(page, f'input[name=visual_required][value="{kind}"]')
        assert page.evaluate("document.querySelectorAll('.vis-options input:checked').length") == 4
        assert page.evaluate("document.querySelector('.vis-options').scrollWidth <= document.querySelector('.vis-options').clientWidth+1")
        click(page, "[data-key=visuals-apply]")
        page.wait("!document.querySelector('dialog[open]')")
        assert chats.ChatStore(project)._node(cid)["visual_required"] == ["chart", "table", "flow", "wave"]
        assert "visual_required" not in chats.ChatStore(project)._node(other)
        click(page, "#question")
        page.page("Input.insertText", {"text": "장치 동작을 요약해줘"})
        click(page, "[data-key=send]")
        page.wait("document.querySelector('.answer .vp-requests')?.offsetWidth")
        saved = chats.ChatStore(project).entries(cid)[-1]
        assert saved["visual_required"] == ["chart", "table", "flow", "wave"]
        assert page.evaluate("document.querySelectorAll('.answer .vp-fig').length") == 3
        assert page.evaluate("document.querySelector('.answer .vp-summary').textContent") == "필수 시각화 4종 반영"
        assert page.evaluate("!document.querySelector('.answer .vp-missing')")
        page.wait("document.querySelector('.answer .wv-view img')?.naturalWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.page("Page.reload", {})
        page.wait("document.querySelector('.answer .vp-summary')?.offsetWidth")
        page.settle()
        options(page)
        assert page.evaluate("document.querySelectorAll('.vis-options input:checked').length") == 4
        click(page, "[data-key=visuals-clear]")
        click(page, "[data-key=visuals-apply]")
        page.wait("!document.querySelector('dialog[open]')")
        assert "visual_required" not in chats.ChatStore(project)._node(cid)
        assert chats.ChatStore(project).entries(cid)[-1]["visual_required"] == saved["visual_required"]


def test_all_eighteen_choices_in_a_saved_answer_and_inline_sql(tmp_path):
    from askdb import visual_plan
    from test_required_figures import ALL, ANSWER, LIMITS, MORE

    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "자료 분석", mode="data")["id"]
    store.update(cid, visual_required=ALL + MORE)
    times = {"columns": ["버전", "준비(ms)", "연결(ms)"],
             "rows": [[f"v{i}", 20 + i, 9 + i] for i in range(10)], "truncated": False}
    result = {"columns": ["구분", "소비량"], "rows": [["앱", 40], ["장치", 80]], "truncated": False}
    chart = {"type": "bar", "x": ["앱", "장치"], "series": [{"name": "소비량", "values": [40, 80]}]}
    for eid, kinds, text, table, spec in [("e1", ALL + MORE, ANSWER, times, None),
                                          ("e2", ["table", "chart"], "소비량 비교", result, chart)]:
        plan = visual_plan.plan(text, table, spec, "비교", "less", LIMITS, required=kinds)
        store.append(cid, {"id": eid, "question": "데이터 " + eid, "at": "2026-12-17T10:00:00", "text": text,
                           "chart": spec, "result": table, "sql": None, "assumptions": [], "error": None,
                           "visuals": "less", "visual_required": kinds, "visual_plan": plan})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.answer .vp-summary').length===2")
        assert page.evaluate("document.querySelector('.answer .vp-summary').innerText") == "필수 시각화 18종 반영"
        assert page.evaluate("document.querySelectorAll('.answer .vp-fig').length===16")
        assert page.evaluate("!document.querySelector('.answer .vp-missing, .answer details .vp-fig')")
        assert page.evaluate("document.querySelectorAll('.answer')[1].querySelector('.chart')?.offsetWidth>0")
        assert page.evaluate("document.querySelectorAll('.answer')[1].querySelector('table')?.offsetWidth>0")
        for width in [1280, 390]:
            page.size(width, 825, touch=width < 500)
            page.settle(5)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("Array.from(document.querySelectorAll('.vp-fig')).every(f=>f.offsetWidth>0)")
