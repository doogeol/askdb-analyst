"""Keyboard use, draft safety and form recovery on both the desktop and phone layouts."""
import re
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sys.path.insert(0, str(Path(__file__).parent))
from test_workspace_browser import browser, workspace  # noqa: E402,F401

from askdb import writing_styles  # noqa: E402
from askdb.config import Project  # noqa: E402


def key(page, name):
    return page.locator(f'[data-key="{name}"]:visible').first


def enter(page, view):
    page.goto(page.url.split("#")[0] + "#/shop/" + view)


def fits(page):
    assert page.evaluate("""() => [document.documentElement, ...document.querySelectorAll('#dlg[open] .dlg-body')]
        .every(e => e.scrollWidth <= e.clientWidth + 1)""")


@pytest.mark.parametrize("width", [1366, 390])
def test_calendar_roving_dates_survive_month_crossing(workspace, width):
    page = workspace(width=width, height=844)
    enter(page, "calendar")
    date = page.locator('.cal-tools input[type=date]')
    date.fill("2027-01-31")
    expect(page.locator(".cal-status")).to_contain_text("기간 내")
    key(page, "cal-date-2027-01-31").press("ArrowRight")
    expect(date).to_have_value("2027-02-01")
    expect(page.locator(".cal-status")).to_contain_text("기간 내")
    expect(key(page, "cal-date-2027-02-01")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(key(page, "cal-date-2027-02-02")).to_be_focused()
    assert page.locator(".cal-cell").evaluate_all("(cells) => cells.filter(c => c.tabIndex === 0).length") == 1
    page.keyboard.press("End")
    expect(key(page, "cal-date-2027-02-07")).to_be_focused()
    page.keyboard.press("Home")
    expect(key(page, "cal-date-2027-02-01")).to_be_focused()
    fits(page)


@pytest.mark.parametrize("view,add,save", [("calendar", "cal-add", "cal-save"), ("stickies", "sn-add", "sn-save")],
                         ids=["calendar", "sticky"])
def test_calendar_sticky_discard_requires_explicit_action(workspace, view, add, save):
    page = workspace(width=390, height=844, dark=True)
    enter(page, view)
    key(page, add).click()
    dlg = page.locator("#dlg")
    if view == "stickies":
        key(page, "sn-table-add").click()
        value = key(page, "sn-cell-0-0")
    else:
        value = dlg.locator("input[name=title]")
    value.fill("입력 내용 보존")
    page.keyboard.press("Escape")
    expect(dlg).to_be_visible(timeout=1500)
    expect(value).to_have_value("입력 내용 보존")
    expect(dlg.get_by_role("button", name="버리기", exact=True)).to_be_visible(timeout=1500)
    fits(page)
    dlg.get_by_role("button", name="계속 편집", exact=True).click()
    expect(value).to_have_value("입력 내용 보존")
    dlg.get_by_role("button", name="취소", exact=True).click()
    dlg.get_by_role("button", name="버리기", exact=True).click()
    expect(dlg).to_be_hidden()
    key(page, add).click()
    expect(dlg.locator("input[name=title]")).to_have_value("")
    expect(key(page, "sn-cell-0-0")).to_have_count(0)
    expect(key(page, save)).to_be_enabled()
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()


def test_sticky_reset_search_and_color_and_status_in_one_click(workspace):
    page = workspace()
    enter(page, "stickies")
    key(page, "sn-add").click()
    page.locator('#dlg input[name=title]').fill("분기 결산")
    page.keyboard.press("Control+Enter")
    expect(page.locator(".sn-card")).to_contain_text("분기 결산")
    page.get_by_role("searchbox", name="포스트잇 검색").fill("다른 제목")
    page.get_by_label("색상 필터").select_option("sky")
    key(page, "sn-done").click()
    reset = page.locator(".sn-list").get_by_role("button", name="필터 초기화")
    expect(reset).to_be_visible(timeout=1500)
    reset.click()
    expect(page.locator(".sn-card")).to_contain_text("분기 결산")
    expect(key(page, "sn-all")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_label("색상 필터")).to_have_value("")
    expect(page.get_by_role("searchbox", name="포스트잇 검색")).to_have_value("")


@pytest.mark.parametrize("width", [1366, 390])
def test_wiki_new_note_returns_from_template_manager_with_draft(workspace, tmp_path, width):
    page = workspace(width=width, height=844)
    # Open the dialog from the cached list before a slow directory refresh finishes.
    enter(page, "wiki")
    expect(key(page, "wk-new-note")).to_be_visible()
    enter(page, "ask/new")
    expect(page.locator("#question")).to_be_visible()
    (Project(tmp_path / "work" / "shop").wiki / "연구").mkdir(parents=True)
    pending = []
    page.route("**/wiki?plan=*", lambda route: pending.append(route), times=1)
    with page.expect_request(lambda r: "/shop/wiki?" in r.url):
        enter(page, "wiki")
    key(page, "wk-new-note").click()
    key(page, "wt-title").fill("공급사 미팅")
    where = key(page, "wt-where")
    where.select_option("terms")
    expect(where).not_to_contain_text("연구")
    pending[0].continue_()
    expect(where).to_contain_text("연구", timeout=2500)
    expect(where).to_have_value("terms")
    where.select_option("연구")
    key(page, "wt-format-mdx").check(force=True)
    key(page, "wt-template").select_option(index=1)
    picked = key(page, "wt-template").input_value()
    key(page, "wt-manage").click()
    expect(page.locator("#dlg-title")).to_have_text("내 템플릿")
    page.keyboard.press("Escape")
    expect(key(page, "wt-title")).to_have_value("공급사 미팅", timeout=1500)
    expect(key(page, "wt-where")).to_have_value("연구")
    expect(page.locator('[data-key=wt-format-mdx]')).to_be_checked()
    expect(key(page, "wt-template")).to_have_value(picked)
    fits(page)
    key(page, "wt-manage").click()
    key(page, "wt-tnew").click()
    key(page, "wt-tname").fill("산출물")
    key(page, "wt-tbody").fill("## 완료 항목")
    key(page, "wt-ok").click()
    expect(page.locator("#dlg-title")).to_have_text("내 템플릿")
    page.locator("#dlg .wt-trow").get_by_role("button", name="지우기").click()
    page.route("**/wiki/templates/*", lambda r: r.fulfill(status=503, json={"error": "일시 오류"}), times=1)
    page.locator("#dlg footer").get_by_role("button", name="지우기", exact=True).click()
    expect(key(page, "wt-title")).to_have_value("공급사 미팅")
    expect(key(page, "wt-template")).to_have_value(picked)
    expect(key(page, "wt-template")).to_contain_text("산출물")


def test_wiki_templates_retry_keeps_typed_title(workspace):
    page = workspace()
    enter(page, "wiki")
    page.route("**/wiki/templates", lambda r: r.fulfill(status=503, json={"error": "일시 오류"}), times=1)
    key(page, "wk-new-note").click()
    key(page, "wt-title").fill("유지할 제목")
    retry = page.locator("#dlg").get_by_role("button", name="다시 시도")
    expect(retry).to_be_visible(timeout=2000)
    retry.click()
    key(page, "wt-template").select_option(index=1)
    expect(key(page, "wt-title")).to_have_value("유지할 제목")
    expect(page.locator(".wt-preview")).to_be_visible()


def writing(page):
    if not key(page, "writing-open").is_visible() and key(page, "composer-more").is_visible():
        key(page, "composer-more").click()
    key(page, "writing-open").click()
    key(page, "writing-select").select_option("technical")
    page.locator("#dlg summary").click()
    page.locator("#dlg [name=name]").fill("주간 기록")
    page.locator("#dlg [name=sections]").fill("실적\n다음 주 계획")
    page.locator("#dlg [name=export]").select_option("html")


@pytest.mark.parametrize("width", [1366, 390])
def test_writing_live_structure_is_saved_on_apply(workspace, tmp_path, width):
    page = workspace(width=width, height=844, dark=width < 600)
    writing(page)
    preview = page.locator("#dlg .help").first
    expect(preview).to_contain_text("다음 주 계획", timeout=1200)
    expect(preview).to_contain_text(".html")
    fits(page)
    page.keyboard.press("Escape")
    page.get_by_role("button", name="계속 편집", exact=True).click()
    expect(page.locator("#dlg [name=sections]")).to_have_value("실적\n다음 주 계획")
    page.locator("#dlg [name=scope]").select_option("project")
    expect(key(page, "writing-apply")).to_have_text("저장 후 적용")
    key(page, "writing-apply").click()
    expect(page.locator("#dlg")).to_be_hidden()
    model = writing_styles.resolve(Project(tmp_path / "work" / "shop"))
    assert model["name"] == "주간 기록" and model["sections"] == ["실적", "다음 주 계획"]
    assert model["export"] == "html"


def test_writing_copy_does_not_duplicate_during_a_slow_save(workspace, tmp_path):
    page = workspace()
    writing(page)
    page.evaluate("""() => {
      const raw = window.fetch;
      window.copyRequests = 0;
      window.fetch = async (...args) => {
        if (String(args[0]).endsWith('/writing') && JSON.parse(args[1].body).template) {
          window.copyRequests++;
          await new Promise(resolve => { window.continueCopy = resolve; });
        }
        return raw(...args);
      };
    }""")
    page.evaluate("""() => {
        const copy = document.querySelector('[data-key=writing-save]');
        copy.click();
        copy.click();
    }""")
    page.wait_for_function("() => !!window.continueCopy")
    assert page.evaluate("window.copyRequests") == 1
    page.keyboard.press("Escape")
    expect(page.locator("#dlg")).to_be_visible()
    page.evaluate("window.continueCopy()")
    expect(key(page, "writing-select")).to_have_value(re.compile("^custom-"))
    project = Project(tmp_path / "work" / "shop")
    assert len([x for x in writing_styles.catalog(project).values() if x["name"] == "주간 기록"]) == 1
