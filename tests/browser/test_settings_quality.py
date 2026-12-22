"""Real navigation from the words a person knows, including on a phone without the index."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
from test_workspace_browser import browser, workspace  # noqa: E402,F401


@pytest.mark.parametrize("width", [390, 1366])
def test_settings_search_finds_controls_by_task_and_recovers_without_losing_focus(workspace, width):
    page = workspace(width=width, height=800, dark=width < 600)
    page.click("#tabs [data-view=settings]")
    search = page.get_by_role("searchbox", name="설정 검색")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    for term, want in [("Edge 진단", "live"), ("chrome", "live"), ("아웃룩 메일", "mail"),
                       ("병렬 동기화", "sync"), ("질문 소요 시간", "diagnostics"),
                       ("양식", "answers"), ("의미검색", "search"), ("다크 모드", "screen")]:
        search.fill(term)
        hits = page.locator(".set-results button:visible")
        assert hits.count() > 0, term
        assert hits.first.get_attribute("data-setting") == want, term
        assert not page.locator(".set-sec:visible").count()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        search.press("Enter")
        page.wait_for_selector(f"#set-{want}-h:focus", timeout=3000)
        assert not search.input_value()
    search.fill("없는설정키워드_90")
    assert page.get_by_text("일치하는 설정", exact=False).is_visible()
    page.get_by_role("button", name="검색 지우기").click()
    assert search.evaluate("x => x === document.activeElement && !x.value")
    assert not errors


def test_settings_keyboard_results_do_not_launch_or_change_the_wrong_control(workspace):
    page = workspace()
    page.click("#tabs [data-view=settings]")
    field = page.get_by_role("searchbox", name="설정 검색")
    field.fill("백업")
    buttons = page.locator(".set-results button:visible")
    assert buttons.count() >= 2
    field.press("ArrowDown")
    assert buttons.first.evaluate("e => e === document.activeElement")
    page.keyboard.press("ArrowDown")
    focus = buttons.nth(1)
    assert focus.evaluate("e => e === document.activeElement")
    page.keyboard.press("Escape")
    assert field.evaluate("e => e === document.activeElement && !e.value")
    field.fill("브라우저 진단")
    field.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    assert field.input_value() == "브라우저 진단"
