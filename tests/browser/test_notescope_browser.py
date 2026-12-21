"""범위 설정 (the scope picker of a note conversation) in a real browser (design note chat §13, tests 37-43). Skipped when
Playwright or Chrome is missing; not part of the default run:  pytest -m browser tests/browser"""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402
from test_notechat_browser import NOTE_URL, show_chat  # noqa: E402

SIZES = [(360, 500), (360, 700), (768, 700), (1024, 700), (1440, 500), (1920, 900)]


@pytest.fixture
def server(tmp_path_factory):
    from askdb.config import Project
    root = tmp_path_factory.mktemp("ws")
    project = Project(root / "p")
    project.init()
    note_server.make_wiki(project, notes=60)
    note_server.seed(project)
    proc, url = note_server.start(root, tmp_path_factory.mktemp("cfg"), root / "fake.log")
    yield {"url": url, "project": project}
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        yield b
        b.close()


def picker(browser, server, size=(1440, 900)):
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(server["url"] + NOTE_URL)
    page.wait_for_selector(".wk-scroll [data-line]", timeout=15000)
    show_chat(page)
    page.click("[data-key=nc-scope]")
    page.wait_for_selector("#dlg[open] .scope-list .ns-row")
    page.locator("#dlg").evaluate("d => Promise.allSettled(d.getAnimations().map(a => a.finished))")
    return page


@pytest.mark.parametrize("size", SIZES)
def test_picker_fits_one_scroller_and_a_visible_footer(browser, server, size):
    page = picker(browser, server, size)
    m = page.evaluate("""() => { const d = document.getElementById('dlg'), r = d.getBoundingClientRect(), f = d.querySelector('footer').getBoundingClientRect();
      const sc = [...d.querySelectorAll('*')].filter((e) => /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 1);
      const row = d.querySelector('.ns-row').getBoundingClientRect();
      return {r: r.right, b: r.bottom, vw: innerWidth, vh: innerHeight, fy: f.y, fb: f.bottom, rowH: row.height, scrollers: sc.map((e) => e.className),
              body: d.querySelector('.dlg-body').scrollWidth > d.querySelector('.dlg-body').clientWidth + 1}; }""")
    assert m["r"] <= m["vw"] and m["b"] <= m["vh"] and m["fy"] >= 0 and m["fb"] <= m["vh"] and not m["body"]
    assert all(name.split()[0] == "scope-list" for name in m["scrollers"]) and len(m["scrollers"]) <= 1
    if size[0] <= 600:
        assert m["rowH"] >= 44
    page.close()


def test_fold_search_and_kind_colours(browser, server):
    page = picker(browser, server)
    assert page.locator(".ns-row[data-kind=folder]").count() >= 1 and page.locator(".ns-row[data-kind=note]").count() >= 1
    first = page.locator(".ns-row[data-kind=folder] .tf-chev").first
    first.click()
    page.keyboard.press("Escape")
    page.close()
    page = picker(browser, server)
    page.fill("[data-key=ns-search]", "문서 07")
    page.wait_for_selector(".ns-row[data-kind=note]")
    assert page.locator(".ns-row[data-kind=note]").count() == 1
    ink = page.evaluate("getComputedStyle(document.querySelector('.ns-row[data-kind=note] .ns-name')).color")
    assert ink != "rgb(0, 0, 0)"
    page.close()


def test_a_ticked_folder_covers_its_descendants_and_the_count_follows(browser, server):
    page = picker(browser, server)
    page.click("[data-key='ns-f-분류0']")
    assert page.locator(".ns-row.ns-covered").count() >= 1
    page.click("[data-key='ns-deep-분류0']")  # 하위 폴더 포함 off
    assert page.locator(".ns-row.ns-covered").count() == 0
    page.wait_for_function("() => document.querySelector('.scope-count').textContent.includes('폴더')", timeout=5000)
    page.click("[data-key=ns-apply]")
    page.wait_for_selector("#dlg:not([open])", state="attached")
    page.wait_for_function("() => document.querySelector('.nc-sum').textContent.includes('폴더 1')", timeout=5000)
    page.reload()
    page.wait_for_function("() => document.querySelector('.nc-sum')?.textContent.includes('폴더 1')", timeout=10000)
    page.close()


def test_presets_write_what_the_picker_shows(browser, server):
    page = picker(browser, server)
    page.close()
    page = browser_page(browser, server)
    page.click("[data-key=nc-preset]")
    page.click("[data-key=nc-preset-tree]")
    page.wait_for_function("() => document.querySelector('.nc-presettext').textContent === '이 폴더와 하위'", timeout=5000)
    page.click("[data-key=nc-scope]")
    page.wait_for_selector("#dlg[open] .scope-list .ns-row")
    assert page.locator("[data-key='ns-f-노트']").is_checked()
    page.keyboard.press("Escape")
    page.click("[data-key=nc-preset]")
    page.click("[data-key=nc-preset-custom]")
    page.wait_for_selector("#dlg[open] .scope-list")
    page.close()


def browser_page(browser, server):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(server["url"] + NOTE_URL)
    page.wait_for_selector(".wk-scroll [data-line]", timeout=15000)
    page.evaluate("document.querySelector('[data-key=nc-tab-chat]').click()")
    return page


def test_the_wiki_chat_has_the_same_picker_and_summary(browser, server):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(server["url"] + "#/p/wiki")
    page.wait_for_selector("[data-key=wk-ask]", timeout=15000)
    page.click("[data-key=wk-ask]")
    page.wait_for_selector("aside.nc:not([hidden]) .nc-sum")
    assert page.inner_text(".nc-presettext") == "프로젝트 전체"
    page.click("[data-key=nc-scope]")
    page.wait_for_selector("#dlg[open] .scope-list .ns-row")
    page.close()
