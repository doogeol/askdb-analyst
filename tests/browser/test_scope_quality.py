"""Question scope on a real temporary server. No remote source or Outlook is accessed."""
import os
from pathlib import Path
import re
import sys

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from askdb import categories, chats, model, sources
    from askdb.config import Project

    base = tmp_path_factory.mktemp("scopes")
    root = base / "projects"
    project = Project(root / "team")
    project.init()
    note_server.make_wiki(project)
    for name in ("계약서", "메일양식", "고객문의", "첨부"):
        folder = base / name
        folder.mkdir()
        if name == "고객문의":
            (folder / "2026.eml").write_bytes(b"Subject: Quality review\r\n\r\nTest content")
        else:
            (folder / "memo.md").write_text("매출 보고서", encoding="utf-8")
        sources.add(project, str(folder), name=name)
    sources.add(project, "", "attachments", kind="files")
    model.sync(project, pull=False)
    # Register metadata only. The tests neither trigger a sync nor send a question.
    data = project.load()
    data["sources"].extend([
        {"name": "고객 지원", "type": "outlook-live", "consent": True, "consent_at": "2026-12-16T09:00:00"},
        {"name": "제품 소개", "type": "site", "url": "https://catalog.invalid/", "dir": "catalog",
         "network": "public", "max_pages": 20},
    ])
    project.save(data)
    ids = []
    for team, name in (("영업팀", "계약서"), ("지원팀", "고객 지원")):
        parent = categories.create(project, team)[0]
        child = categories.create(project, "주간 보고", parent["id"])[0]
        categories.assign(project, name, child["id"])
        ids.append(child["id"])
    store = chats.ChatStore(project)
    cids = {width: store.create("chat", None, "자료 확인", mode="data")["id"] for width in (1366, 390)}
    proc, url = note_server.start(root, base / "config", base / "fake.log")
    try:
        yield url.split("#")[0] + "#/team/ask/", ids, cids
    finally:
        proc.terminate()
        proc.wait(10)


def picture(page, name):
    if path := os.environ.get("ASKDB_SCOPE_SCREENSHOTS"):
        page.screenshot(path=Path(path) / f"scope-{page.viewport_size['width']}-{name}.png")


@pytest.mark.parametrize("width", [1366, 390])
def test_question_scope_groups_filter_and_persist(browser, server, width):
    url, (sales, support), cids = server
    page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width < 600, is_mobile=width < 600,
                            reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(6000)
    try:
        page.goto(url + cids[width])
        button = page.locator('[data-key="scope"]')
        button.click()
        dialog = page.locator("#dlg[open]")
        dialog.locator(".scope-list").wait_for()
        search = dialog.locator("input[type=search]")

        def box(key):
            return dialog.locator(f'input[value="{key}"]')

        def fits():
            assert dialog.evaluate("""d => d.getBoundingClientRect().bottom <= innerHeight + 1 &&
                [d, d.querySelector('.dlg-body'), d.querySelector('.scope-list')].every(e => e.scrollWidth <= e.clientWidth + 1)
                && d.querySelector('footer').getBoundingClientRect().bottom <= innerHeight + 1""")

        assert "영업팀 / 주간 보고" in box(sales).locator("..").inner_text()
        assert "지원팀 / 주간 보고" in box(support).locator("..").inner_text()
        for name, kind in (("고객 지원", "메일"), ("메일양식", "폴더"), ("제품 소개", "웹사이트"),
                           ("attachments", "파일"), ("wiki", "위키")):
            assert kind in box("s:" + name).locator("xpath=ancestor::section[1]").locator(".scope-head").inner_text()
        assert "메일 1통" in box("s:고객문의").locator("..").inner_text()
        assert "첨부 (attachments)" in box("s:attachments").locator("..").inner_text()
        assert "attachments" not in box("s:첨부").locator("..").inner_text()
        fits()
        picture(page, "all")
        search.fill("영업팀")
        assert box(sales).is_visible() and not box(support).is_visible() and box("s:계약서").is_visible()
        search.press("ArrowDown")
        assert page.evaluate("document.activeElement.type") == "checkbox"
        box(sales).press("Space")
        search.fill("Outlook")
        assert box("s:고객 지원").is_visible() and not box("s:메일양식").is_visible()
        box("s:고객 지원").press("Space")
        search.fill("찾을 수 없는 이름")
        assert dialog.get_by_text("검색 결과가 없습니다.").is_visible()
        search.fill("")
        assert "선택 2개" in dialog.locator(".scope-count").inner_text()
        assert "위키 포함" in dialog.inner_text()
        box("s:wiki").check()
        assert dialog.locator(".qs-extra").inner_text() == "+1"
        dialog.locator(".qs-extra").click()
        assert dialog.locator("section label:visible").count() == 3
        box("s:wiki").uncheck()
        dialog.locator("[data-key=scope-picked]").click()
        assert dialog.locator("section label:visible").count() == 2
        fits()
        picture(page, "selected")
        box(sales).press("Enter")
        dialog.wait_for(state="hidden")
        sync_api.expect(button).to_have_accessible_name(re.compile("영업팀 / 주간 보고"))
        picture(page, "composer")
        page.reload()
        button.click()
        assert box(sales).is_checked() and box("s:고객 지원").is_checked()
        dialog.get_by_role("button", name="영업팀 / 주간 보고 해제", exact=True).click()
        assert not box(sales).is_checked() and box("s:고객 지원").is_checked()
        page.keyboard.press("Escape")
        button.click()
        assert box(sales).is_checked()
        dialog.locator("[data-key=scope-reset]").click()
        dialog.get_by_role("button", name="적용", exact=True).click()
        dialog.wait_for(state="hidden")
        page.reload()
        sync_api.expect(button).to_have_accessible_name("질문 범위: 전체")
        assert not errors
    finally:
        page.close()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as play:
        client = play.chromium.launch()
        yield client
        client.close()
