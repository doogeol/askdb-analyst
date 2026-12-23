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


@pytest.mark.parametrize("count", [1, 2])
def test_wiki_delete_undo_restores_original_notes(workspace, tmp_path, count):
    from askdb.config import Project

    page = workspace()
    folder = Project(tmp_path / "work" / "shop").wiki / "노트"
    folder.mkdir(parents=True, exist_ok=True)
    originals = {}
    for index in range(3):  # keep a third note so the tree stays visible
        note = folder / f"memo{index}.md"
        originals[note] = f"# 메모 {index}\n\n원본 {index}\n".encode()
        note.write_bytes(originals[note])

    page.click("#tabs [data-view=wiki]")
    branch = page.locator('[data-key="wk-f 노트"]')
    if branch.get_attribute("aria-expanded") == "false":
        branch.click()
    rows = [page.locator(f'[data-key="wk-p 노트/{note.name}"]') for note in originals]
    if count == 1:
        rows[0].press("Delete")
    else:
        page.locator(".wk-tbar").get_by_role("button", name="여러 개 선택", exact=True).click()
        for row in rows[:count]:
            row.click()
        page.locator(".wk-pickbar").get_by_role("button", name="삭제", exact=True).click()
    page.click("#dlg [data-key=wt-ok]")
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    undo.wait_for()
    assert [note.exists() for note in originals] == [False] * count + [True] * (3 - count)
    undo.click()
    page.locator("#toasts").get_by_text("되살렸습니다", exact=True).wait_for()
    for row, (note, body) in zip(rows, originals.items()):
        row.wait_for()
        assert note.read_bytes() == body


@pytest.mark.parametrize("how", ["row", "key", "mixed", "single", "reviewed", "rejected", "direct", "fresh"])
def test_wiki_direct_delete_for_every_author(workspace, tmp_path, how):
    from askdb import __version__, wiki, wiki_fs
    from askdb.config import Project

    page = workspace()
    project = Project(tmp_path / "work" / "shop")
    wiki.write_pages(project, [{"kind": "term", "title": "정산", "key": "term-sales", "body": "composed",
                               "tentative": False, "block": lambda link: "AI가 정리한 내용입니다.\n",
                               "sources": [{"source": "s", "path": "p.md", "lines": "1-2", "sha256": "x"}]}],
                     True, set())
    built = "terms/정산.md"
    human = wiki_fs.new_note(project, "", "사람")
    ai = wiki_fs.new_ai_page(project, "", "새 AI 노트", "본문", "example")
    if how == "reviewed":
        wiki.act(project, built, None, "review", None)
    elif how == "rejected":
        entry = wiki.find(project, built)
        wiki.write_file(entry.path, wiki.rewrite(entry, {**entry.meta, "status": "rejected"}))
    assert wiki.detail(project, built)["built"]
    paths = [built, human, ai]
    page.click("#tabs [data-view=wiki]")
    sync_api.expect(page.locator('[data-key="wk-app-version"]')).to_have_text(f"v{__version__}")

    def reveal(path):
        parent = path.rsplit("/", 1)[0]
        branch = page.locator(f'[data-key="wk-f {parent}"]')
        if branch.get_attribute("aria-expanded") == "false":
            branch.click()
        return page.locator(f'[data-key="wk-p {path}"]')

    row = reveal(built)
    targets = [built]
    if how == "fresh":
        page.click("[data-key=wk-new-note]:visible")
        page.fill("#wt-title", "빈노트")
        page.click("#dlg [data-key=wt-ok]")
        page.wait_for_selector("[data-key=wk-more]:visible")
        fresh = next(p.rel for p in wiki.pages(project) if p.title == "빈노트")
        paths.append(fresh)
        targets = [fresh]
        page.click("[data-key=wk-more]:visible")
        page.locator("[data-key=wk-menu-delete]").click(timeout=2500)
    elif how == "direct":
        row.click()
        page.click("[data-key=wk-delete-page]:visible")
    elif how in ("mixed", "single"):
        targets = paths[:] if how == "mixed" else [built]
        rows = [reveal(path) for path in targets]
        page.locator(".wk-tbar").get_by_role("button", name="여러 개 선택", exact=True).click()
        for item in rows:
            item.click()
        page.locator(".wk-pickbar").get_by_role("button", name="삭제", exact=True).click()
    elif how == "key":
        row.press("Delete")
    elif how == "reviewed":
        row.click()
        page.click("[data-key=wk-more]:visible")
        page.locator("[data-key=wk-menu-delete]").click(timeout=2500)
    else:
        row.click(button="right")
        assert not page.locator("#menu").get_by_text("사용 안 함", exact=True).count()
        page.locator("#menu").get_by_text("삭제", exact=True).click(timeout=2500)

    page.wait_for_selector("#dlg[open] [data-key=wt-ok]", timeout=2500)
    assert "휴지통" in page.inner_text("#dlg") and "삭제하지 않는 항목" not in page.inner_text("#dlg")
    before = {path: (project.wiki / path).read_bytes() for path in paths}
    page.click("#dlg [data-key=wt-ok]")
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    undo.wait_for()
    assert all((project.wiki / path).exists() == (path not in targets) for path in paths)
    assert len(wiki_fs.trash(project)["items"]) == len(targets)
    undo.click()
    page.locator("#toasts").get_by_text("되살렸습니다", exact=True).wait_for()
    assert {path: (project.wiki / path).read_bytes() for path in paths} == before


@pytest.fixture
def editing_note(workspace, tmp_path):
    from askdb.config import Project

    page = workspace()
    folder = Project(tmp_path / "work" / "shop").wiki / "drafts"
    folder.mkdir(parents=True)
    note, other = folder / "memo.md", folder / "other.md"
    note.write_text("# 메모\n\n마지막 저장본\n", encoding="utf-8")
    other.write_text("# 다른 노트\n", encoding="utf-8")
    (folder.parent / "keep.md").write_text("# 그대로\n", encoding="utf-8")
    page.click("#tabs [data-view=wiki]")
    branch = page.locator('[data-key="wk-f drafts"]')
    if branch.get_attribute("aria-expanded") == "false":
        branch.click()
    row = page.locator('[data-key="wk-p drafts/memo.md"]')
    row.click()
    page.click(".wk-modes label:has-text('코드편집')")
    box = page.locator("textarea.wk-text").first
    box.wait_for()
    return page, note, row, box


@pytest.mark.parametrize("which", ["note", "folder", "selection"])
def test_wiki_delete_unsavable_text_without_saving_first(editing_note, which):
    page, note, row, box = editing_note
    other = note.with_name("other.md")
    saved = note.read_bytes()
    box.fill("")  # An empty note cannot be saved, even manually.
    box.press("Control+s")

    def delete():
        if which == "selection":
            page.locator(".wk-tbar").get_by_role("button", name="여러 개 선택", exact=True).click()
            row.click()
            page.locator('[data-key="wk-p drafts/other.md"]').click()
            page.locator(".wk-pickbar").get_by_role("button", name="삭제", exact=True).click()
        else:
            target = row if which == "note" else page.locator('[data-key="wk-f drafts"]')
            target.press("Delete")
        page.wait_for_selector("#dlg[open] [data-key=wt-ok]", timeout=2500)
        assert "마지막 저장본" in page.inner_text("#dlg")

    delete()
    if which == "note":
        page.get_by_role("button", name="취소", exact=True).click()
        assert box.input_value() == "" and note.read_bytes() == saved
        delete()
    page.click("#dlg [data-key=wt-ok]")
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    undo.wait_for()
    assert not page.locator("#dlg[open]").count()
    assert not note.exists() and other.exists() == (which == "note")
    undo.click()
    page.locator("#toasts").get_by_text("되살렸습니다", exact=True).wait_for()
    assert note.read_bytes() == saved and other.exists()
    assert not page.locator("[data-key=wk-resume-draft]").count()


def test_wiki_delete_failure_keeps_edits(editing_note):
    page, note, row, box = editing_note
    box.fill("  ")
    row.press("Delete")
    page.wait_for_selector("#dlg[open] [data-key=wt-ok]", timeout=2500)
    note.write_text("# 다른 창에서 저장\n", encoding="utf-8")
    page.click("#dlg [data-key=wt-ok]")
    page.locator("#toasts").get_by_text("하지 못했습니다", exact=False).wait_for()
    assert note.read_text(encoding="utf-8") == "# 다른 창에서 저장\n"
    assert box.input_value() == "  "


def test_wiki_delete_receives_the_save_already_in_flight(editing_note):
    page, note, row, box = editing_note
    # The server has committed a save but the editor has not received its new revision yet.
    page.evaluate("""() => {
        const original = window.fetch;
        window.fetch = async (...args) => {
            const response = await original(...args);
            if (String(args[0]).includes("/wiki/pages/") && args[1]?.method === "POST") {
                await new Promise(resolve => { window.finishSave = resolve; });
            }
            return response;
        };
    }""")
    box.fill("# 저장 중인 노트")
    box.press("Control+s")
    page.wait_for_function("() => !!window.finishSave")
    saved = note.read_bytes()
    assert "저장 중인 노트".encode() in saved
    row.press("Delete")
    page.wait_for_selector("#dlg[open] [data-key=wt-ok]", timeout=2500)
    page.click("#dlg [data-key=wt-ok]")
    page.evaluate("() => window.finishSave()")
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    undo.wait_for()
    assert not note.exists()
    undo.click()
    page.locator("#toasts").get_by_text("되살렸습니다", exact=True).wait_for()
    assert note.read_bytes() == saved


@pytest.mark.parametrize("action", ["undo", "paste"])
def test_wiki_move_never_changes_another_project(workspace, tmp_path, action):
    from askdb.config import Project

    page = workspace()
    roots = {name: Project(tmp_path / "work" / name).wiki for name in ("shop", "private")}
    # In the second project a different note has exactly the path the stale action would use.
    other = "dest" if action == "undo" else "src"
    for name, root in roots.items():
        for folder in ("src", "dest"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        note = root / ("src" if name == "shop" else other) / "alpha.md"
        note.write_text(f"# alpha\n\n{name}\n", encoding="utf-8")

    page.click("#tabs [data-view=wiki]")
    source = page.locator('[data-key="wk-f src"]')
    dest = page.locator('[data-key="wk-f dest"]')
    if source.get_attribute("aria-expanded") == "false":
        source.click()
    page.locator('[data-key="wk-p src/alpha.md"]').press("Control+x")
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    if action == "undo":
        dest.press("Control+v")
        undo.wait_for()
        assert (roots["shop"] / "dest/alpha.md").is_file()

    with page.expect_response(lambda response: "/private/wiki?" in response.url):
        page.evaluate("location.hash = '#/private/wiki'")
    page.wait_for_selector(f'[data-key="wk-f {other}"][aria-label="폴더 {other} 1"]')
    changes = []

    def record(request):
        if request.method == "POST" and "/private/wiki/tree/" in request.url:
            changes.append(request.url)

    page.on("request", record)
    if action == "paste":
        dest.press("Control+v")
    elif undo.is_visible():
        undo.click()
    # Wait for all immediate keystroke handlers, including the page SHA lookup before a paste.
    page.wait_for_load_state("networkidle")
    assert not changes
    assert (roots["private"] / other / "alpha.md").read_text(encoding="utf-8") == "# alpha\n\nprivate\n"


def test_wiki_sent_answer_opens_moved_note_and_a_deleted_note_stays_deleted(workspace, tmp_path):
    from askdb import wiki, wiki_fs
    from askdb.config import Project

    page = workspace(answer=True)
    chat_url = page.url
    project = Project(tmp_path / "work" / "shop")
    export = page.get_by_role("button", name="이 답 내보내기", exact=True)
    export.click()
    with page.expect_response(lambda response: response.url.endswith("/wiki-note")) as result:
        page.locator("#menu").get_by_text("위키에 보내기", exact=True).click()
    saved = result.value.json()
    folder = wiki_fs.new_folder(project, "", "보관")
    moved = wiki_fs.move(project, saved["path"], "page", folder)["path"]
    assert wiki_fs.new_note(project, saved["folder"], saved["title"]) == saved["path"]
    page.locator('[data-key$="-wiki-state"]:visible').click()
    page.wait_for_selector(f'[data-key="wk-p {moved}"][aria-selected=true]')
    page.goto(chat_url)
    wiki_fs.delete(project, moved, "page")
    export.click()
    page.locator("#menu").get_by_text("위키에서 열기", exact=True).click()
    page.locator("#toasts").get_by_text("저장한 노트를 찾을 수 없습니다.", exact=False).wait_for()
    assert page.url == chat_url
    assert not any(p.meta.get("from_entry") for p in wiki.pages(project))


def test_wiki_guide_hidden_for_new_wikis_and_after_writing_a_note(workspace):
    page = workspace(data=True)
    builds = []

    def start(route):
        builds.append(route.request.post_data_json)
        route.fulfill(json={}, status=202)

    page.route("**/wiki/build", start)
    page.click("#tabs [data-view=wiki]")
    page.click("[data-key=wk-build]:visible")
    page.wait_for_selector("#dlg[open] #wk-minutes")
    assert "전송됩니다" in page.inner_text("#dlg")
    assert "가이드" not in page.inner_text("#dlg")
    assert not builds
    page.keyboard.press("Escape")
    page.click("[data-key=wk-new-note]:visible")
    page.fill("#wt-title", "기본 위키 노트")
    page.click("[data-key=wt-ok]")
    page.click("[data-key=wk-more]:visible")
    page.wait_for_selector("[data-key=wk-menu-print]")
    assert not page.locator("[data-key=wk-guide-check], [data-key=wk-retro]").count()
    page.keyboard.press("Escape")
    page.click("[data-key=wk-build]:visible")
    page.wait_for_selector("#wk-minutes")
    assert "가이드" not in page.inner_text("#dlg")
    assert not builds
    page.click("#dlg button[type=submit]")
    page.wait_for_selector("#dlg[open]", state="hidden")
    assert len(builds) == 1 and builds[0]["basic"] is True and builds[0]["sources"] == ["shop"]


def test_wiki_guide_saved_guide_still_opens_and_can_be_edited(workspace, tmp_path):
    from askdb import wiki_guide
    from askdb.config import Project

    page = workspace()
    project = Project(tmp_path / "work" / "shop")
    saved, _ = wiki_guide.save(project, {"type": "rules", "subject": "온라인 주문의 환불·취소·교환 기준"}, 0)
    page.click("#tabs [data-view=wiki]")
    page.click("[data-key=wk-build]:visible")
    page.click("[data-key=wg-edit-guide]")
    page.wait_for_selector("[data-key=wg-subject]")
    assert page.input_value("[data-key=wg-subject]") == saved["subject"]
    assert page.is_editable("[data-key=wg-subject]")
    assert not page.locator("[data-key=wg-draft]").count()
    assert wiki_guide.load(project) == saved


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


@pytest.mark.parametrize("width", [1366, 390])
def test_wiki_delete_unsaved_ai_document_from_editor(workspace, tmp_path, width):
    """Delete the last AI-built document from its editor, including when the tree is hidden."""
    from askdb import wiki, wiki_fs
    from askdb.config import Project

    page = workspace(width=width, height=780)
    project = Project(tmp_path / "work" / "shop")
    wiki.write_pages(project, [{"kind": "term", "title": "정산", "key": "term-sales", "body": "composed",
                                "tentative": False, "block": lambda link: "AI가 정리한 내용입니다.\n",
                                "sources": [{"source": "s", "path": "p.md", "lines": "1-2", "sha256": "x"}]}],
                     True, set())
    path = "terms/정산.md"
    note = project.wiki / path
    original = note.read_bytes()
    assert wiki.detail(project, path)["built"]
    errors, mutations = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: mutations.append(req.url) if req.method == "POST" and "/wiki/" in req.url else None)
    page.evaluate("(path) => {location.hash = '#/shop/wiki/' + path;}", path)
    page.click(".wk-modes label:has-text('코드편집')")
    editor = page.locator("textarea.wk-text").first
    editor.fill("")  # It cannot be saved. The trash should keep the last saved file.
    page.locator("[data-key=wk-delete-page]:visible").click(timeout=3500)
    dialog = page.locator("#dlg[open]")
    sync_api.expect(dialog).to_contain_text("마지막 저장본")
    assert "사용 안 함" not in dialog.inner_text()
    with page.expect_response("**/wiki/tree/delete-many") as deleted:
        dialog.locator("[data-key=wt-ok]").click()
    assert deleted.value.ok and deleted.value.json()["removed"] == [path]
    undo = page.locator("#toasts").get_by_role("button", name="되돌리기", exact=True)
    undo.wait_for()
    assert not note.exists() and len(wiki_fs.trash(project)["items"]) == 1
    assert not any("/wiki/pages/" in url for url in mutations)
    undo.click()
    page.locator("#toasts").get_by_text("되살렸습니다", exact=True).wait_for()
    assert note.read_bytes() == original and not errors
