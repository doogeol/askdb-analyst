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
