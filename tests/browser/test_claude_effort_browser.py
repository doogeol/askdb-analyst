"""Use note_server’s local Claude stand-in in both composers and the wiki AI dialog."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
play = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
from test_notechat_browser import NOTE_URL, browser, server, show_chat  # noqa: E402, F401


def test_claude_levels_across_chat_and_note(browser, server):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(5000)
    try:
        page.goto(server["url"].split("#")[0] + "#/p/ask/" + server["cid"])
        effort = page.locator('[data-key="pick-effort"]:visible')
        effort.click()
        for level in ("low", "medium", "high", "xhigh", "max"):
            assert page.locator(f'[data-key="eff-{level}"]').is_visible()
        page.click('[data-key="eff-max"]')
        play.expect(effort.locator(".mp-val")).to_have_text("최대")
        page.reload()
        effort.wait_for()
        play.expect(effort.locator(".mp-val")).to_have_text("최대")
        effort.click()
        page.click('[data-key="eff-auto"]')
        play.expect(effort.locator(".mp-val")).to_have_text("자동")
        page.goto(server["url"].split("#")[0] + NOTE_URL)
        page.wait_for_selector(".wk-scroll [data-line]")
        page.click("[data-key=wk-ai]")
        levels = page.locator("#wa-effort")
        levels.select_option("xhigh")
        assert levels.input_value() == "xhigh"
        page.keyboard.press("Escape")
        show_chat(page)
        page.click("[data-key=nc-effort]")
        page.click("[data-key=nc-effort-high]")
        play.expect(page.locator("[data-key=nc-effort]")).to_contain_text("높음")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()


@pytest.fixture
def note(browser, server):
    from test_notechat_browser import open_note
    page = open_note(browser, server, tab="chat")
    page.set_default_timeout(4500)
    try:
        yield page
    finally:
        page.close()


def level(page, name):
    play.expect(page.locator("[data-key=nc-effort]")).to_be_visible(timeout=2500)
    page.click("[data-key=nc-effort]")
    page.click(f"[data-key=nc-effort-{name}]")


def test_claude_note_choices_belong_to_one_conversation(note, server):
    level(note, "low")
    chip = note.locator("[data-key=nc-effort]")
    play.expect(chip).to_contain_text("낮음")
    note.click("[data-key=nc-new]")
    play.expect(chip).to_contain_text("자동", timeout=1500)
    level(note, "max")
    play.expect(chip).to_contain_text("최대")
    note.click("[data-key=nc-list]")
    note.click(f"[data-key=nc-chat-{server['cid']}]")
    play.expect(chip).to_contain_text("낮음")


def test_claude_note_switch_during_patch_keeps_new_composer_usable(note):
    note.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        if (args[1]?.method === 'PATCH' && String(args[0]).includes('/chats/'))
          await new Promise(resolve => { window.releasePatch = resolve; });
        return original(...args);
      };
    }""")
    level(note, "max")
    note.wait_for_function("() => !!window.releasePatch")
    note.click("[data-key=nc-new]")
    note.fill(".nc-input", "새 질문")
    with note.expect_response(lambda r: r.request.method == "PATCH" and "/chats/" in r.url):
        note.evaluate("window.releasePatch()")
    play.expect(note.locator("[data-key=nc-send]")).to_be_enabled(timeout=1500)
    level(note, "high")
    play.expect(note.locator("[data-key=nc-effort]")).to_contain_text("높음")


def test_claude_note_retry_saves_effort_before_question(note):
    patches = []

    def intercept(route):
        if route.request.method == "PATCH":
            patches.append(route.request.post_data_json)
            if len(patches) == 1:
                return route.fulfill(status=503, json={"error": "일시 오류"})
        route.continue_()

    note.route("**/chats/*", intercept)
    note.click("[data-key=nc-new]")
    level(note, "max")
    note.fill(".nc-input", "노트 요약해 줘")
    with note.expect_response(lambda r: r.request.method == "PATCH" and "/chats/" in r.url):
        note.click("[data-key=nc-send]")
    play.expect(note.locator(".nc-input")).to_have_value("노트 요약해 줘")
    with note.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/ask")) as sent:
        note.click("[data-key=nc-send]")
    assert sent.value.status == 202
    assert patches == [{"effort": "max"}, {"effort": "max"}]
