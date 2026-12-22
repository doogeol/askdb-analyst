"""Credential entry is transient. No actual credentials, network access or backup are needed."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
from test_workspace_browser import browser, workspace  # noqa: E402,F401


def reach(page, term, selector):
    page.click("#tabs [data-view=settings]")
    find = page.get_by_role("searchbox", name="설정 검색")
    find.fill(term)
    find.press("Enter")
    page.wait_for_selector(selector, timeout=4000)


def test_settings_backup_forgets_opted_out_or_abandoned_passphrases(workspace):
    page = workspace()
    selector = "[data-key=acct-vault]"
    reach(page, "설정 백업", selector)
    tick = page.locator(selector)
    first, second = page.locator("#acct-pass"), page.locator("#acct-pass2")
    for leave in [False, True]:
        tick.check()
        first.fill("sample-backup-secret")
        second.fill("sample-backup-secret")
        if leave:
            page.click("#tabs [data-view=ask]")
            page.wait_for_selector("#question")
        else:
            tick.uncheck()
        assert first.input_value() == second.input_value() == ""
        assert not tick.is_checked()


def test_proxy_password_leaves_neither_html_nor_an_inactive_mode_with_secret(workspace):
    page = workspace()
    manual = "[data-key=net-mode-manual]"
    reach(page, "프록시", manual)
    page.check(manual)
    page.fill("#net-address", "proxy.invalid:1234")
    page.fill("#net-password", "sample-proxy-secret")
    page.check("[data-key=net-mode-off]")
    page.check(manual)
    assert page.input_value("#net-password") == ""
    assert page.input_value("#net-address") == "proxy.invalid:1234"
    page.fill("#net-password", "sample-proxy-secret")
    page.route("**/api/settings/proxy/check", lambda r: r.fulfill(json={"ok": False, "message": "시험"}))
    page.click("[data-key=net-check]")
    page.wait_for_selector("[data-key=net-result]")
    assert "sample-proxy-secret" not in page.locator("#set-network").inner_html()
    page.click("#tabs [data-view=ask]")
    page.wait_for_selector("#question")
    assert page.input_value("#net-password") == ""
