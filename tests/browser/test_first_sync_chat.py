"""A first sync keeps the composer usable before any warehouse exists."""
from unittest.mock import AsyncMock

import pytest

from askdb import agent, chats, model, sources, web
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import click, find

pytestmark = pytest.mark.browser

NOW = "첫 동기화 중에는 질문과 대화 내용으로 먼저 답합니다. 새 자료는 완료 후 다음 질문부터 사용합니다."
WAIT = "선택한 자료로 답하기 위해 첫 동기화가 끝날 때까지 기다립니다."
NOTE = "[data-key=first-sync-note]"


@pytest.fixture
def pending_project(tmp_path, monkeypatch):
    project = Project(tmp_path / "ws/p")
    project.init()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "memo.md").write_text("테스트 자료", encoding="utf8")
    sources.add(project, str(docs), "memo")
    hub = web.Hub(sync=web.new_sync_state(running=True, started_at=web.stamp()))
    monkeypatch.setattr(web, "Hub", lambda: hub)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setattr(web, "answered", AsyncMock(return_value=(agent.Answer(text="가상 답변입니다."), None)))
    monkeypatch.setattr(web.ctxwindow, "ask_anthropic", AsyncMock())
    return project, hub


@pytest.mark.parametrize("width", [390, 1400])
def test_first_sync_can_send_and_marks_the_answer(pending_project, width):
    project, hub = pending_project
    cid = chats.ChatStore(project).create("chat", None, "질문", mode="data")["id"]
    with opened(project, "ask/" + cid) as page:
        page.size(width, 844, touch=width < 500)
        page.wait(f"{find('[data-key=ask-progress]')}?.offsetWidth")
        page.settle()
        assert page.evaluate(f"{find('#question')}.offsetWidth > 0 && !{find('#question')}.disabled")
        assert page.evaluate(f"{find(NOTE)}?.innerText") == NOW
        assert page.evaluate(f"{find('#question')}.placeholder") == "무엇이든 물어보세요"
        assert page.evaluate("""document.documentElement.scrollWidth <= innerWidth &&
            ['[data-key=first-sync-note]', '#question', '[data-key=send]'].every(sel => {
              const rect = document.querySelector(sel).getBoundingClientRect();
              return rect.height > 0 && rect.top >= 0 && rect.bottom <= innerHeight &&
                     rect.left >= 0 && rect.right <= innerWidth;
            })""")
        click(page, "#question")
        page.page("Input.insertText", {"text": "동기화 중 보낸 질문"})
        click(page, "[data-key=send]")
        page.wait("document.body.innerText.includes('가상 답변입니다.')")
        assert hub.sync["running"]
        assert page.evaluate("document.body.innerText.includes('첫 동기화 중 · 새 자료 미반영')")


@pytest.mark.parametrize("mode, key", [("data", "scope"), ("plain", "picks")])
def test_first_sync_waits_for_explicit_sources(pending_project, mode, key):
    project, hub = pending_project
    cid = chats.ChatStore(project).create("chat", None, "질문", mode=mode)["id"]
    with opened(project, "ask/" + cid) as page:
        control = f"[data-key={key}]"
        page.wait(f"{find(control)}?.offsetWidth && {find(control)}.getAttribute('aria-disabled') !== 'true'")
        click(page, control)
        click(page, '#dlg input[value="s:memo"]')
        click(page, '#dlg button[type=submit]')
        page.wait(f"!{find('#dlg')}.open")
        assert page.evaluate(f"{find(NOTE)}?.innerText") == WAIT
        if mode == "data":
            assert page.evaluate(f"{find('#question')}.placeholder") == "데이터에 대해 물어보세요"
        click(page, "#question")
        page.page("Input.insertText", {"text": "고른 자료를 요약해 주세요"})
        click(page, "[data-key=send]")
        page.wait(f"{find('.steps-wait')}?.offsetWidth")
        assert "선택한 자료 동기화 중" in page.evaluate(f"{find('.steps-wait')}.innerText")
        assert not web.answered.called
        if mode == "plain":
            click(page, "[data-key=pending-stop]")
            page.wait(f"!{find('.steps-wait')}")
            assert hub.sync["running"]
        else:
            model.sync(project, pull=False)
            hub.sync["running"] = False
            page.wait("document.body.innerText.includes('가상 답변입니다.')")
            page.wait(f"!{find(NOTE)}")
            assert not page.evaluate("document.body.innerText.includes('새 자료 미반영')")
            assert web.answered.await_count == 1


def test_plain_search_uses_the_conversation_until_first_sync(pending_project):
    project, hub = pending_project
    cid = chats.ChatStore(project).create("chat", None, "질문", mode="plain")["id"]
    with opened(project, "ask/" + cid) as page:
        page.wait(f"{find('[data-key=plain-search]')}?.offsetWidth")
        assert not page.evaluate(f"{find(NOTE)}")
        click(page, "[data-key=plain-search]")
        page.wait(f"{find(NOTE)}?.offsetWidth")
        assert page.evaluate(f"{find(NOTE)}.innerText") == NOW
        click(page, "#question")
        page.page("Input.insertText", {"text": "일반 대화 질문"})
        page.key("Enter", vk=13)
        page.wait("document.body.innerText.includes('가상 답변입니다.')")
        assert page.evaluate("document.body.innerText.includes('첫 동기화 중 · 새 자료 미반영')")
        assert hub.sync["running"]


def test_no_warehouse_or_sync_still_offers_sync_first(pending_project):
    project, hub = pending_project
    hub.sync = web.new_sync_state()
    cid = chats.ChatStore(project).create("chat", None, "질문", mode="data")["id"]
    with opened(project, "ask/" + cid) as page:
        page.wait(f"{find('[data-key=ask-sync]')}?.offsetWidth")
        assert not page.evaluate(f"{find('#question')}.offsetWidth")
        assert not page.evaluate(f"{find(NOTE)}")


def test_first_sync_research_explains_wait_and_can_stop(pending_project):
    project, hub = pending_project
    cid = chats.ChatStore(project).create("chat", None, "조사", mode="data")["id"]
    with opened(project, "ask/" + cid) as page:
        page.size(1400, 844)
        page.wait(f"{find(NOTE)}?.offsetWidth && {find('[data-key=research]')}?.offsetWidth")
        page.settle()
        click(page, "[data-key=research]")
        page.wait(f"{find('[data-key=research]')}.getAttribute('aria-pressed') === 'true'")
        assert "딥리서치" in page.evaluate(f"{find(NOTE)}.innerText")
        click(page, "#question")
        page.page("Input.insertText", {"text": "어떤 장비가 연동되는지 조사"})
        click(page, "[data-key=send]")
        page.wait("document.body.innerText.includes('첫 동기화 대기 중')")
        click(page, ".rs-card [data-key$='-stop']")
        page.wait(f"{find('.rs-card[data-status=stopped]')}?.offsetWidth")
        assert hub.sync["running"] and not web.answered.called
