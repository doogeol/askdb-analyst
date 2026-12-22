"""Workspace navigation, a new project's first steps and responsive controls on a real page.
Run with pytest -m browser tests/browser. Every workspace and its UI preferences are disposable."""
import os
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(Path(__file__).parent))
import make_showcase  # noqa: E402
import note_server  # noqa: E402


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as play:
        try:
            client = play.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        yield client
        client.close()


@pytest.fixture
def workspace(tmp_path, browser):
    """Keep UI state local to the test, including when the page reloads."""
    from askdb.chats import ChatStore
    from askdb.config import Project

    root, config = tmp_path / "work", tmp_path / "config"
    root.mkdir()
    windows, servers = [], []

    def visit(*, blank=False, data=False, width=1366, height=768, dark=False, answer=False, chart=False,
              accounting=False, extra_turns=0):
        dest = ""
        if not blank:
            project = Project(root / "shop")
            project.init()
            if data:
                source = root / "shop" / "files" / "shop"
                shutil.copytree(ROOT / "examples" / "shop" / "data", source)
                project.save({"sources": [{"name": "shop", "path": str(source), "type": "folder"}]})
                subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root), "--no-pull", "--quick"],
                               env={**os.environ, "ASKDB_CONFIG_DIR": str(config)}, check=True, capture_output=True)
            store = ChatStore(project)
            cid = store.create("chat", None, "월별 매출 현황")["id"]
            store.append(cid, make_showcase.entry("지난달 매출은?", "예시 답변",
                                                  chart=make_showcase.CHART if chart else None))
            for i in range(extra_turns):
                store.append(cid, make_showcase.entry(f"추가 질문 {i}", f"공통 답변 {i}"))
            if data:
                counts = store.create("chat", None, "주문 건수")["id"]
                store.append(counts, make_showcase.entry(
                    "총 주문 수는?", sql="SELECT 17 AS n",
                    result={"columns": ["n"], "rows": [[17]], "truncated": False}))
                store.append(counts, make_showcase.entry(
                    "월별 주문 수는?", sql="SELECT '10월' AS m, 8 AS n UNION ALL SELECT '11월', 9",
                    result={"columns": ["m", "n"], "rows": [["10월", 8], ["11월", 9]], "truncated": False},
                    chart={"type": "bar", "x": ["10월", "11월"], "series": [{"name": "n", "values": [8, 9]}]}))
                if accounting:
                    from askdb import db
                    account = store.create("chat", None, "정산")["id"]
                    sql = "SELECT '서울' AS 지점, 508 AS 지점, 1234567890123456.78 AS 금액"
                    result = db.run_query(project.warehouse, sql)
                    store.append(account, make_showcase.entry("지점별 금액은?", sql=sql, result=result))
            other = Project(root / "private")
            other.init()
            ChatStore(other).create("chat", None, "다른 프로젝트의 제목")
            dest = "#/shop/ask/" + (cid if answer else "new")
        process, url = note_server.start(root, config, tmp_path / "fake.log")
        servers.append(process)
        page = browser.new_page(viewport={"width": width, "height": height}, has_touch=width < 768,
                                is_mobile=width < 768, color_scheme="dark" if dark else "light")
        windows.append(page)
        page.set_default_timeout(10000)
        page.goto(url.split("#")[0] + dest)
        page.wait_for_selector("#project-name" if blank else "#question")
        return page

    yield visit
    for page in windows:
        page.close()
    for process in servers:
        process.terminate()
        process.wait(10)


def test_project_search_handles_korean_composition_and_preserves_focus(workspace):
    page = workspace()
    page.click("#quick")
    field = page.locator("[data-key=quick-input]")
    field.fill("다른 프로젝트의 제목")
    assert not page.locator("#quick-results [role=option]").count()
    field.fill(unicodedata.normalize("NFD", "월 별매출현황"))
    selected = page.locator("#quick-results [aria-selected=true]")
    assert selected.inner_text().startswith("월별 매출 현황")
    assert field.get_attribute("aria-activedescendant") == selected.get_attribute("id")
    field.dispatch_event("keydown", {"key": "Enter", "code": "Enter", "isComposing": True})
    assert page.locator("#dlg[open]").is_visible()
    field.press("Enter")
    page.wait_for_selector(".entries .entry")
    assert "월별 매출 현황" in page.locator(".viewhead:visible h1").first.inner_text()
    page.click("#quick")
    field.press("ArrowDown")
    assert field.get_attribute("aria-activedescendant") == "quick-option-1"
    field.press("Escape")
    page.wait_for_selector("#quick:focus")
    page.keyboard.press("Control+k")
    field.fill("테마")
    field.press("Enter")
    page.wait_for_selector("#set-screen-h:focus")
    page.wait_for_selector("[data-key=set-go-screen][aria-current]")
    assert page.evaluate("""() => {
      const y = document.getElementById('set-screen').getBoundingClientRect().top;
      const top = document.querySelector('.pg-set').getBoundingClientRect().top;
      return y >= top && y - top < 60;
    }""")


def test_panel_width_is_per_section_and_menu_choice_survives_reload(workspace):
    page = workspace()
    page.wait_for_selector("html[data-nav-bar] #panel")
    page.locator("#split").press("End")
    assert page.locator("#panel").bounding_box()["width"] == 400
    page.click("#tabs [data-view=settings]")
    page.wait_for_selector("#set-more")
    assert page.locator("#panel").bounding_box()["width"] < 400
    page.click("[data-key=set-go-screen]")
    page.click("[data-key=menu-pos-side] + span")
    page.wait_for_selector("html:not([data-nav-bar])")
    page.reload()
    page.wait_for_selector("[data-key=menu-pos-side]:checked", state="attached")
    page.click("[data-key=menu-pos-bar] + span")
    page.click("#tabs [data-view=ask]")
    page.wait_for_selector("html[data-nav-bar][data-view=ask] #panel")
    assert page.locator("#panel").bounding_box()["width"] == 400
    page.keyboard.press("Control+b")
    page.wait_for_selector("html[data-rail] #quick")
    assert not page.locator("#panel").is_visible()
    page.click("#tabs [data-view=ask]")
    page.wait_for_selector("#panel")
    page.locator("#tabs [data-view=ask]").press("ArrowDown")
    assert page.locator("#tabs :focus").get_attribute("data-view") == "dash"


def test_forced_desktop_falls_back_then_returns_without_a_horizontal_page(workspace):
    page = workspace()
    page.click("#tabs [data-view=settings]")
    page.click("[data-key=set-go-screen]")
    page.click("[data-key=mode-setting-desktop] + span")
    for width, mode in [(940, "desktop"), (375, "app"), (940, "desktop")]:
        page.set_viewport_size({"width": width, "height": 660})
        page.wait_for_selector(f'html[data-mode={mode}] #v-settings:not([hidden])')
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("[data-key=mode-setting-desktop]").is_checked()


def test_examples_append_once_to_the_draft_without_sending(workspace):
    page = workspace(data=True)
    example = page.locator("[data-key=suggest-0]")
    example.wait_for()
    question = page.locator("#question")
    question.fill("내가 쓴 초안")
    text = example.get_attribute("aria-description")
    assert text and example.locator(".suggest-copy span").inner_text()
    example.click()
    example.click()
    assert question.input_value() == "내가 쓴 초안\n" + text
    assert question.evaluate("el => el === document.activeElement")
    assert page.url.endswith("/ask/new") and not page.locator(".entries .entry").count()


def test_answer_chart_fits_a_laptop_and_keeps_the_table_and_focus_on_resize(workspace):
    page = workspace(answer=True, chart=True)
    assert page.locator(".answer .ch-svg").count() == 0
    page.get_by_role("button", name="근거 그림 1").click()
    chart = page.locator(".thread .how .ch-svg")
    chart.wait_for()
    thread = page.locator(".thread").bounding_box()
    assert page.locator(".q-title").bounding_box()["y"] >= thread["y"]
    evidence = page.locator(".evidence").bounding_box()
    assert evidence["y"] + evidence["height"] <= thread["y"] + thread["height"] + 1
    original = chart.bounding_box()["height"]
    toggle = page.locator(".thread .ch-tablebtn")
    toggle.focus()
    toggle.press("Enter")
    page.wait_for_selector(".thread .ch-tablewrap:not([hidden])")
    page.set_viewport_size({"width": 1366, "height": 950})
    page.wait_for_function("h => document.querySelector('.thread .ch-svg').getBoundingClientRect().height > h", arg=original)
    assert toggle.get_attribute("aria-expanded") == "true"
    assert toggle.evaluate("el => el === document.activeElement")
    assert page.locator(".thread .ch-tablewrap").is_visible()


@pytest.mark.parametrize("width,height,dark", [(320, 420, False), (390, 580, True), (820, 640, False)])
def test_send_scope_and_options_remain_reachable(workspace, width, height, dark):
    page = workspace(answer=True, width=width, height=height, dark=dark)
    page.wait_for_selector(".scope-pick")
    assert page.evaluate("""() => {
      const row = document.querySelector('.composer .mp-row');
      const rect = name => row.querySelector('[data-key=' + name + ']').getBoundingClientRect();
      const send = rect('send');
      return rect('scope').width > 0 && send.top < rect('attach').bottom && send.bottom <= innerHeight
        && Math.abs(send.right - row.getBoundingClientRect().right) < 15;
    }""")
    if width < 768:
        page.click(".arow-more")
        page.wait_for_selector(".mp-row[data-open]")
        if height >= 580:
            assert page.evaluate("""() => {
              const row = document.querySelector('.composer .mp-row');
              return row.querySelector('[data-key=send]').getBoundingClientRect().bottom <=
                document.querySelector('.composer').getBoundingClientRect().bottom;
            }""")
        page.keyboard.press("Escape")
        page.wait_for_selector(".arow-more:focus")
        page.click("[data-key=vh-drawer]")
        page.wait_for_selector("#drawer[open] .ex-scroll")
        assert page.locator("#drawer .ex-scroll").bounding_box()["height"] > 45
        page.click("#drawer-quick")
        page.wait_for_selector("[data-key=quick-input]:focus")
        assert not page.locator("#drawer").is_visible()


def test_first_project_offers_sources_without_forcing_a_modal(workspace):
    page = workspace(blank=True, width=375, height=630)
    page.fill("#project-name", "첫프로젝트")
    page.click("[data-key=welcome-start]")
    page.wait_for_selector("[data-key=start-kind-folder]")
    assert page.locator(".src-choices button").count() == 5
    assert not page.locator("#dlg").is_visible()
    page.click("[data-key=start-kind-folder]")
    page.wait_for_selector("#dlg[open] [data-key=add-folder]")
    page.click("[data-key=add-back]")
    page.click("[data-key=add-kind-site]")
    assert page.locator("#dlg input:visible").count() > 0
    page.keyboard.press("Escape")
    page.wait_for_selector("[data-key=start-kind-folder]:focus")


def test_compare_presets_keep_both_drafts_and_wait_for_submit(workspace):
    page = workspace()
    page.click("#tabs [data-view=sources]")
    page.click("[data-key=pn-diff]")
    page.click("[data-key=dv-pair-text-text]")
    left, right = (page.locator(f"[data-key=dv-text-{i}]") for i in range(2))
    left.fill("공통\n이전 문장")
    right.fill("공통\n새 문장")
    page.click("[data-key=dv-pair-file-text]")
    page.wait_for_selector("[data-key=dv-pick-0]:focus")
    assert right.input_value() == "공통\n새 문장"
    page.click("[data-key=dv-pair-text-text]")
    page.wait_for_selector("[data-key=dv-text-0]:focus")
    assert left.input_value() == "공통\n이전 문장" and right.input_value() == "공통\n새 문장"
    assert not page.locator(".dv-resultbox .dv-result").count()
    page.click("[data-key=dv-run]")
    page.wait_for_selector(".dv-resultbox .dv-line.add")
    assert "새 문장" in page.locator(".dv-line.add").inner_text()
    assert "이전 문장" in page.locator(".dv-line.del").inner_text()
    page.set_viewport_size({"width": 375, "height": 620})
    page.wait_for_selector("html[data-mode=app] .dv-line.add")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_dashboard_number_slot_filters_and_selects_the_only_matching_answer(workspace):
    page = workspace(data=True)
    page.click("#tabs [data-view=dash]")
    page.click("[data-key=dt-land-new]")
    page.fill("[data-key=dn-title]", "실적")
    page.check('[data-key="dn-tpl metrics"]')
    page.click("[data-key=dn-ok]")
    page.locator("button.dc-slot").first.click()
    page.select_option("#dp-chat", label="월별 매출 현황")
    page.get_by_text("한 행에 숫자가 있는 답이 없습니다", exact=False).wait_for()
    submit = page.locator("#dlg button[type=submit]")
    assert submit.is_disabled()
    page.select_option("#dp-chat", label="주문 건수")
    page.wait_for_selector(".dp-answer input:checked")
    assert page.locator(".dp-answer").count() == 1
    assert "총 주문 수는?" in page.locator(".dp-answer").inner_text()
    page.fill("#dp-name", "총 주문")
    submit.click()
    page.wait_for_selector(".dc-number strong")
    assert page.locator(".dc-number strong").inner_text() == "17"
    assert page.locator("button.dc-slot").count() == 4

    page.locator("button.dc-slot").last.click()
    page.select_option("#dp-chat", label="주문 건수")
    page.wait_for_selector(".dp-answer input:checked")
    assert "월별 주문 수는?" in page.locator(".dp-answer").inner_text()
    submit.click()
    page.wait_for_selector(".dc-body .ch-svg")
    page.reload()
    page.wait_for_selector(".dc-body .ch-svg")
    for width in (1366, 900, 1366):
        page.set_viewport_size({"width": width, "height": 768})
        page.wait_for_function("""() => {
          const bodies = [...document.querySelectorAll('.dc-card.t-query .dc-body')];
          return bodies.length === 2 && bodies.every(b => b.clientHeight > 0 &&
            b.scrollHeight <= b.clientHeight + 1 && b.scrollWidth <= b.clientWidth + 1);
        }""")

    # Adding a card without a template should keep all answers and offer every compatible view.
    page.click("[data-key=db-edit]")
    page.click("[data-key=dc-add]")
    page.get_by_text("답에서 고르기", exact=True).click()
    page.select_option("#dp-chat", label="주문 건수")
    page.wait_for_selector(".dp-answer")
    assert page.locator(".dp-answer").count() == 2
    assert submit.is_disabled()
    page.locator(".dp-answer", has_text="총 주문 수는?").click()
    assert page.locator(".dp-views [value=number]").is_checked()
    page.locator(".dp-views [value=table]").check()
    assert submit.is_enabled()
    page.select_option("#dp-chat", value="")
    assert submit.is_disabled()
    assert not page.locator(".dp-views").is_visible()


@pytest.mark.parametrize("width", [390, 1366])
def test_group_search_and_answer_revision(workspace, width):
    page = workspace(answer=True, width=width, height=800, dark=width < 600)
    page.click("#tabs [data-view=settings]")
    search = page.get_by_role("searchbox", name="설정 검색")
    search.fill("브라우저 진단")
    search.press("Enter")
    page.wait_for_selector("#set-live-h:focus")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#tabs [data-view=ask]")
    page.get_by_role("button", name="답변 수정", exact=True).click()
    field = page.get_by_role("textbox", name="답변 본문")
    field.fill("**검토한** 매출")
    page.get_by_role("button", name="미리보기", exact=True).click()
    page.wait_for_selector(".answer-preview strong")
    page.get_by_role("button", name="편집", exact=True).click()
    field.press("Escape")
    page.wait_for_selector("#dlg .danger")
    field.press("Control+Enter")
    page.wait_for_selector(".edit-stamp")
    page.reload()
    page.wait_for_selector(".answer strong")
    page.click(".edit-stamp")
    page.locator("#dlg summary").first.click()
    page.get_by_role("button", name="원문으로 되돌리기").click()
    page.locator("#dlg [type=submit]").click()
    page.wait_for_selector(".edit-stamp", state="detached")


def test_dashboard_picks_a_specific_number_and_preserves_precise_values(workspace):
    page = workspace(data=True, accounting=True)
    page.click("#tabs [data-view=dash]")
    page.click("[data-key=dt-land-new]")
    page.fill("[data-key=dn-title]", "매출")
    page.check('[data-key="dn-tpl metrics"]')
    page.click("[data-key=dn-ok]")
    for index, title, value in [(1, "지점", "508"), (2, "금액", "1234567890123456.78")]:
        page.locator("button.dc-slot").first.click()
        page.select_option("#dp-chat", label="정산")
        picker = page.get_by_label("표시할 숫자 열")
        picker.wait_for()
        assert picker.input_value() == ""
        assert picker.locator("option").count() == 3  # placeholder and the two numeric columns
        submit = page.locator("#dlg button[type=submit]")
        submit.click()
        assert picker.is_visible()
        picker.select_option(str(index))
        assert f"{index + 1}열 · {title} · {value}" == picker.locator("option:checked").inner_text()
        assert value in page.locator("#dlg [role=status]", has_text="미리보기").inner_text()
        submit.click()
        page.locator(".dc-number strong", has_text=value).wait_for()
    page.reload()
    page.locator(".dc-number strong").nth(1).wait_for()
    assert page.locator(".dc-number strong").all_inner_texts() == ["508", "1234567890123456.78"]


def test_long_chat_pages_and_search_jump(workspace):
    page = workspace(answer=True, extra_turns=101)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    thread = page.locator(".thread:visible")
    thread.get_by_text("전체 102건 중 53~102번째 문답").wait_for()
    assert thread.get_by_text("지난달 매출은?").count() == 0
    thread.get_by_role("button", name="이전 문답 보기").click()
    thread.get_by_text("전체 102건 중 3~52번째 문답").wait_for()
    thread.get_by_role("button", name="다음 문답 보기").click()
    thread.get_by_text("전체 102건 중 53~102번째 문답").wait_for()
    page.get_by_role("button", name="대화 검색", exact=True).click()
    field = page.locator(".ex-input:visible")
    field.fill("공통")
    page.locator(".ex-cap:visible").filter(has_text="대화 1개 · 일치 문답 50건").first.wait_for()
    page.get_by_role("button", name="문답 더 보기").click()
    page.locator(".ex-hit:visible").nth(99).wait_for()
    field.fill("지난달")
    page.locator(".ex-hit:visible").first.click()
    thread.get_by_text("전체 102건 중 1~2번째 문답").wait_for()
    thread.get_by_text("지난달 매출은?").first.wait_for()
    thread.get_by_role("button", name="최신 문답으로").click()
    thread.get_by_text("전체 102건 중 53~102번째 문답").wait_for()
    assert not errors
