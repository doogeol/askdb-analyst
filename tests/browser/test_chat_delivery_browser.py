"""Completed-answer time is accessible on desktop and mobile and truthful for old or failed turns."""
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.browser
pytest.importorskip("playwright.sync_api")

from test_research_progress import page  # noqa: E402, F401


def test_chat_elapsed_is_visible_and_precise(page):
    tab, url, cid = page
    errors = []
    tab.on("pageerror", lambda error: errors.append(str(error)))
    stamp = datetime.now(timezone.utc).isoformat()
    split = {"total": .53, "model": .25, "db": .1, "other": .18, "current": None}
    timed = {"timing": {"first_text": .25, "time_split": split}, "seconds": .1}
    records = [
        {"seconds": .075},
        {"timing": {"time_split": {"total": -3}}},
        {**timed, "error": "중지했습니다.", "text": ""},
        {**timed, "error": "실행 오류", "text": ""},
        {"timing": {"first_text": 1234, "time_split": {**split, "total": .004}}},
        timed,
    ]

    def intercept(route):
        response = route.fetch()
        data = response.json()
        data["entries"] = [{"id": f"e{n:010d}", "question": f"질문 {n}", "text": "시험 답변", "at": stamp, **record}
                           for n, record in enumerate(records)]
        data["node"]["count"] = len(records)
        route.fulfill(response=response, json=data)

    tab.route("**/chats/" + cid + "?skip=*", intercept)
    tab.goto(url)
    facts = tab.locator(".entry .facts")
    facts.nth(5).wait_for()
    assert "실행 0.08초" in facts.nth(0).inner_text()
    assert "-3" not in facts.nth(1).inner_text()
    assert "중지됨" in facts.nth(2).inner_text()
    assert "오류까지 0.53초" in facts.nth(3).inner_text()
    assert tab.locator(".fact-elapsed").count() == 2
    small = facts.nth(4).locator(".fact-elapsed")
    assert "0.01초 미만" in small.inner_text()
    small.click()
    assert "첫 본문" not in tab.locator(".answer-elapsed:visible").inner_text()
    small.click()
    for width, height in ((1440, 900), (390, 844)):
        tab.set_viewport_size({"width": width, "height": height})
        button = facts.nth(5).locator(".fact-elapsed")
        assert button.inner_text().strip() == "답변 0.53초"
        button.press("Enter")
        assert button.get_attribute("aria-expanded") == "true"
        panel = tab.locator("#" + button.get_attribute("aria-controls"))
        assert "첫 본문 수신 0.25초" in panel.inner_text()
        assert panel.locator(".split-track > span").count() == 3
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1")
        button.press("Space")
        assert button.get_attribute("aria-expanded") == "false"
        assert not panel.is_visible()
    assert not errors
