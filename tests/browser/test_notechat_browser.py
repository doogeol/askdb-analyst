"""The note sidebar in a real browser (design note chat §13, tests 28-36). Skipped when Playwright or Chrome is missing; not
part of the default run:  pytest -m browser tests/browser
Seeded answers carry the citations; the stand-in model (fake_note_claude.py, FAKE_LOG) answers what is asked here."""
import json
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402

NOTE_URL = "#/p/wiki/" + "/".join(quote(part) for part in note_server.NOTE.split("/"))
TEXT_START = "Meta+ArrowUp" if sys.platform == "darwin" else "Control+Home"
TEXT_END = "Meta+ArrowDown" if sys.platform == "darwin" else "Control+End"


@pytest.fixture  # ui.json, note edits and the last open tab are persisted by the server
def server(tmp_path_factory):
    from askdb.config import Project
    root = tmp_path_factory.mktemp("ws")
    project = Project(root / "p")
    project.init()
    note_server.make_wiki(project)
    cid = note_server.seed(project)
    log = root / "fake.log"
    proc, url = note_server.start(root, tmp_path_factory.mktemp("cfg"), log)
    yield {"url": url, "cid": cid, "log": log, "project": project}
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # no Chrome installed
            pytest.skip(f"no browser: {e}")
        yield b
        b.close()


def open_note(browser, server, size=(1440, 900), tab=None):
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.errors = []
    page.on("console", lambda m: page.errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.goto(server["url"] + NOTE_URL)
    page.wait_for_selector(".wk-scroll [data-line]", timeout=15000)
    if tab == "chat":
        show_chat(page)
    return page


def show_chat(page):
    if not page.locator(".nc-input").is_visible():
        page.click("[data-key=nc-open]")
    page.wait_for_selector("aside.nc:not([hidden]) .nc-input")


def state(page):
    return page.evaluate("""() => { const m = document.querySelector('.wk-main'), a = document.querySelector('aside.nc'), s = document.querySelector('.wk-scroll');
      const first = [...s.querySelectorAll('[data-line]')].find((n) => n.getBoundingClientRect().bottom > s.getBoundingClientRect().top);
      return {nc: m.dataset.nc, w: Math.round(a.getBoundingClientRect().width), hidden: a.hidden, horiz: document.documentElement.scrollWidth > innerWidth,
              line: first && Number(first.getAttribute('data-line')), top: first && Math.round(first.getBoundingClientRect().top - s.getBoundingClientRect().top)}; }""")


def no_csp_errors(page):
    bad = [e for e in page.errors if "Content Security Policy" in e or "violates" in e]
    assert not bad, bad


@pytest.mark.parametrize("size,expected", [((1440, 900), "docked"), ((1024, 800), "over"), ((768, 800), "over"), ((360, 700), "over")])
def test_layout_states_and_keys(browser, server, size, expected):
    page = open_note(browser, server, size)
    page.click("[data-key=nc-open]")
    page.wait_for_selector("aside.nc:not([hidden])")
    now = state(page)
    assert now["nc"] == expected and not now["horiz"]
    assert page.evaluate("document.activeElement.className") == "nc-input"
    page.keyboard.press("Alt+Shift+KeyC")
    assert page.locator(".wk-scroll").evaluate("el => el === document.activeElement")
    assert state(page)["nc"] == ("closed" if expected == "over" else expected)
    page.keyboard.press("Alt+Shift+KeyC")
    assert page.evaluate("document.activeElement.className") == "nc-input"
    if expected == "over":
        page.keyboard.press("Escape")
        assert state(page)["nc"] == "closed"
        assert page.locator(".wk-scroll").evaluate("el => el === document.activeElement")
        page.click("[data-key=nc-open]")
        page.keyboard.press("Escape")
        assert page.evaluate("document.activeElement.getAttribute('data-key')") == "nc-open"
    no_csp_errors(page)
    page.close()


def test_the_note_does_not_jump_and_the_drag_clamps_and_survives_reload(browser, server):
    page = open_note(browser, server)
    page.evaluate("document.querySelector('.wk-scroll').scrollTop = 600")
    page.click("[data-key=nc-open]")
    before = state(page)
    page.keyboard.press("Alt+Shift+KeyE")
    page.keyboard.press("Alt+Shift+KeyE")
    page.click("[data-key=nc-close]")
    page.click("[data-key=nc-open]")
    after = state(page)
    assert abs((after["top"] or 0) - (before["top"] or 0)) <= 12 and abs((after["line"] or 0) - (before["line"] or 0)) <= 2
    grip = page.locator("[data-key=nc-grip]").bounding_box()
    y = grip["y"] + 200
    page.mouse.move(grip["x"] + 4, y)
    page.mouse.down()
    page.mouse.move(grip["x"] - 2000, y, steps=5)
    page.mouse.up()
    # Keep 420px for the note even when the navigation and tree are both visible.
    main_width = page.locator(".wk-main").evaluate("el => el.clientWidth")
    assert state(page)["w"] == min(720, main_width - 420)
    grip = page.locator("[data-key=nc-grip]").bounding_box()
    page.mouse.move(grip["x"] + 4, y)
    page.mouse.down()
    page.mouse.move(2000, y, steps=5)
    page.mouse.up()
    assert state(page)["w"] == 280
    page.reload()
    page.wait_for_selector("aside.nc:not([hidden])")
    assert state(page)["w"] == 280
    page.close()


def test_an_open_desktop_dock_does_not_cover_a_note_on_a_phone(browser, server):
    page = open_note(browser, server, tab="chat")
    page.reload()
    page.wait_for_selector("aside.nc:not([hidden]) .nc-input")
    page.set_viewport_size({"width": 360, "height": 500})
    page.reload()
    page.wait_for_selector(".wk-scroll [data-line]")
    assert state(page)["nc"] == "closed"
    show_chat(page)
    assert state(page)["nc"] == "over"
    page.keyboard.press("Escape")
    assert state(page)["nc"] == "closed"
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_selector(".wk-main[data-nc=docked] .nc-input")
    page.close()


def test_typing_in_the_note_and_in_the_composer_is_not_disturbed(browser, server):
    page = open_note(browser, server)
    page.click("label:has-text('마크다운')")  # 편집 opens the block editor
    box = page.locator("textarea.wk-text").first
    box.click()
    box.press(TEXT_END)
    box.type("\n\n첫 줄 타이핑")
    show_chat(page)
    page.fill(".nc-input", "질문 초안")
    box.click()
    box.press(TEXT_END)
    box.type(" 계속")
    assert box.input_value().endswith("첫 줄 타이핑 계속")
    assert page.input_value(".nc-input") == "질문 초안"
    page.wait_for_function("() => !document.querySelector('.wk-foot-edit')?.textContent.includes('저장 중')", timeout=10000)
    page.close()


def test_citation_click_scrolls_and_lights_the_passage_and_the_thread_survives_reload(browser, server):
    page = open_note(browser, server, tab="chat")
    page.wait_for_selector(".nc-ref")
    assert page.locator(".nc-scope-div").count() == 1  # the scope changed between the two answers
    page.click(".nc-ref >> nth=1")
    page.wait_for_selector(".nc-hit")
    assert state(page)["line"] is not None
    assert page.locator(".nc-sent").count() == 2
    page.reload()
    page.wait_for_selector(".nc-ref")
    assert page.locator(".nc-turn").count() == 2
    no_csp_errors(page)
    page.close()


def test_a_citation_of_another_note_opens_it(browser, server):
    page = open_note(browser, server, tab="chat")
    page.click(".nc-ref >> nth=2")
    page.wait_for_function("() => location.hash.includes('%EC%A0%90%EA%B2%80') || document.querySelector('.wk-title')?.textContent.includes('점검')", timeout=10000)
    page.close()


def test_unsaved_text_is_shown_and_selection_makes_a_chip(browser, server):
    page = open_note(browser, server, tab="chat")
    page.click("label:has-text('마크다운')")
    box = page.locator("textarea.wk-text").first
    box.click()
    box.press(TEXT_END)
    box.type("\n\n저장전에쓴문장")
    page.click(".nc-sum .ns-link")
    page.wait_for_selector("#dlg[open] .nc-srclist")
    assert "저장 안 된 글" in page.inner_text("#dlg")
    page.click("[data-key=nc-dlg-close]")
    box.click()
    box.press(TEXT_START)
    box.press("Shift+ArrowDown")
    box.press("Shift+ArrowDown")
    assert box.evaluate("el => el.selectionStart === 0 && el.selectionEnd > 0")
    page.click("[data-key=nc-pick]")
    assert "선택한 부분 ·" in page.inner_text(".nc-selchip")
    page.close()


def test_the_actions_of_an_answer(browser, server):
    page = open_note(browser, server, tab="chat")
    page.wait_for_selector(".nc-acts")
    page.click("[data-key$=nc-add] >> nth=0")
    page.wait_for_function("() => document.querySelector('.wk-main').innerText.includes('대화에서 AI가 쓴 답')", timeout=10000)
    page.keyboard.press("Control+z")
    page.click("[data-key$=nc-fix] >> nth=0")
    page.wait_for_selector("#dlg[open]")
    page.close()


def test_new_chat_during_answer_keeps_origin_and_cancels_only_selected_chat(browser, tmp_path, monkeypatch):
    """Two exchanges on the same note use separate conversations, even while both are running."""
    import asyncio
    import secrets
    import socket
    import threading
    import time
    from unittest.mock import AsyncMock

    import uvicorn

    from askdb import agent, chats, web
    from askdb.config import Project

    project = Project(tmp_path / "ws/p")
    project.init()
    note_server.make_wiki(project)
    first = note_server.seed(project)
    release = threading.Event()

    async def answer(*args, **kwargs):
        while not release.is_set():
            await asyncio.sleep(.05)
        return agent.Answer(text="기존 대화에 남아야 하는 답변입니다."), None

    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setattr(web, "answered", answer)
    monkeypatch.setattr(web.ctxwindow, "ask_anthropic", AsyncMock())
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port, token = listener.getsockname()[1], secrets.token_hex(16)
        app = web.create_app(project.root.parent, port, token)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        page = None
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            page = open_note(browser, {"url": f"http://127.0.0.1:{port}/?token={token}"}, tab="chat")
            page.set_default_timeout(8000)
            page.wait_for_selector(".nc-turn")
            page.fill(".nc-input", "첫 대화의 질문")
            page.click("[data-key=nc-send]")
            page.wait_for_selector("[data-key=nc-stop]")
            page.click("[data-key=nc-new]")
            page.wait_for_selector(".nc-empty")
            assert not page.locator(".nc-pending").count()
            page.fill(".nc-input", "두 번째 대화의 질문")
            with page.expect_response(lambda r: r.url.endswith("/note-chats") and r.request.method == "POST") as made:
                page.click("[data-key=nc-send]")
            second = made.value.json()["node"]["id"]
            assert first != second
            page.wait_for_selector("[data-key=nc-stop]")
            page.click("[data-key=nc-list]")
            assert "첫 대화의 질문" in page.inner_text(f"[data-key=nc-chat-{first}]")
            assert "두 번째 대화의 질문" in page.inner_text(f"[data-key=nc-chat-{second}]")
            page.click(f"[data-key=nc-chat-{first}]")
            page.locator(".nc-pending", has_text="첫 대화의 질문").wait_for()
            page.click("[data-key=nc-list]")
            page.click(f"[data-key=nc-chat-{second}]")
            page.locator(".nc-pending", has_text="두 번째 대화의 질문").wait_for()
            with page.expect_response(lambda r: r.url.endswith("/cancel")) as stopped:
                page.click("[data-key=nc-stop]")
            assert stopped.value.url.endswith(f"/chats/{second}/cancel")
            page.locator(".nc-turn", has_text=chats.STOPPED).wait_for()
            release.set()
            page.click("[data-key=nc-list]")
            page.click(f"[data-key=nc-chat-{first}]")
            page.locator(".nc-turn", has_text="기존 대화에 남아야 하는 답변").wait_for()
            stored = chats.ChatStore(project)
            assert stored.entries(first)[-1]["question"] == "첫 대화의 질문"
            assert [e["error"] for e in stored.entries(second)] == [chats.STOPPED]
            assert not page.errors
        finally:
            release.set()
            if page:
                page.close()
            server.should_exit = True
            thread.join(10)
