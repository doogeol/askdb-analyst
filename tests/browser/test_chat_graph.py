"""Use a long, real answer to check that readers can reuse its graph without scrolling to the footer."""
import os
import re
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))
import make_showcase  # noqa: E402
import note_server  # noqa: E402

from askdb.chats import ChatStore  # noqa: E402
from askdb.config import Project  # noqa: E402


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        channel = os.environ.get("ASKDB_TEST_BROWSER_CHANNEL")
        try:
            client = pw.chromium.launch(channel=channel)
        except sync_api.Error as error:
            if channel:
                raise
            pytest.skip(f"no browser: {error}")
        yield client
        client.close()


def key(page, name):
    return page.locator(f'[data-key="{name}"]:visible')


def visit(page, route):
    page.goto(page.url.split("#")[0] + "#/shop/" + route)


@pytest.fixture
def conversation(browser, tmp_path):
    root = tmp_path / "work"
    project = Project(root / "shop")
    project.init()
    note_server.make_wiki(project)
    store = ChatStore(project)
    cid = store.create("chat", None, "다음 달 계획", mode="plain")["id"]
    store.append(cid, make_showcase.entry("지난달 일정은?", "**기존 일정**을 확인하세요."))
    paragraphs = [f"{n}번 거래처의 입고 수량을 확인하고 출고일과 비교합니다." for n in range(75)]
    paragraphs[0] = "첫 단계는 **월초 수요**를 확인하는 것입니다."
    paragraphs[35] = "다음 단계는 **납기 조정**입니다. @담당 #배송"
    store.append(cid, make_showcase.entry("다음 달 일정은?", "\n\n".join(paragraphs)))
    proc, url = note_server.start(root, tmp_path / "config", tmp_path / "fixture.log")
    pages, errors = [], []

    def open_page(width):
        small = width < 768
        page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=small, is_mobile=small,
                                color_scheme="dark" if small else "light")
        pages.append(page)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        page.goto(url.split("#")[0] + "#/shop/ask/" + cid)
        expect(page.locator(".entry .answer")).to_have_count(2)
        return page

    yield open_page
    for page in pages:
        page.close()
    proc.terminate()
    proc.wait(10)
    assert not errors


def fits(page):
    assert page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
        '#v-ask .thread, .answer-graph, #dlg[open] .dlg-body'
    )].every(e => e.scrollWidth <= e.clientWidth + 1)""")


def trigger(page):
    return page.get_by_role("button", name="그래프 보기", exact=True).last


def term(page, text):
    return page.locator(".thread article.answer").get_by_text(text, exact=True)


def node(page, text):
    return page.locator(f'.wg-node[data-id="concept:{text}"]:visible')


def test_chat_graph_keyboard_exploration_preserves_search_and_zoom(conversation):
    page = conversation(1440)
    trigger(page).press("Enter")
    panel = page.locator(".answer-graph")
    expect(panel).to_be_visible(timeout=1800)
    expect(page.locator("dialog[open]")).to_have_count(0)
    key(page, "wg-find").fill("월초")
    expect(node(page, "월초 수요")).to_have_class(re.compile(r"is-match"))
    key(page, "wg-in").click()
    zoom = panel.locator(".wg-svg").get_attribute("viewBox")
    for width, title in [(1440, "월초 수요"), (1024, "납기 조정"), (768, "월초 수요")]:
        page.set_viewport_size({"width": width, "height": 844})
        item = node(page, title)
        item.press("Enter")
        expect(term(page, title)).to_be_in_viewport()
        expect(trigger(page)).not_to_be_in_viewport()
        expect(panel).to_be_in_viewport()
        body = page.locator(".thread").bounding_box()
        assert body["width"] >= 360 and body["x"] + body["width"] <= panel.bounding_box()["x"] + 1
        expect(page.locator("#question")).to_be_editable()
        expect(item).to_have_attribute("aria-pressed", "true")
        expect(panel.locator('.wg-node[aria-pressed=true]')).to_have_count(1)
        expect(key(page, "wg-find")).to_have_value("월초")
        expect(panel.locator(".wg-svg")).to_have_attribute("viewBox", zoom)
        fits(page)


@pytest.mark.parametrize("width", [390, 320])
def test_chat_graph_touch_return_without_scrolling_past_long_answer(conversation, width):
    page = conversation(width)
    trigger(page).tap()
    panel = page.locator(".answer-graph")
    expect(panel).to_be_visible(timeout=1800)
    fits(page)
    for title in ("월초 수요", "납기 조정"):
        node(page, title).locator("circle").tap()
        expect(panel).to_be_hidden()
        expect(term(page, title)).to_be_in_viewport()
        expect(trigger(page)).not_to_be_in_viewport()
        shortcut = key(page, "graph-return")
        expect(shortcut).to_be_in_viewport(ratio=1)
        expect(page.locator("#question")).to_be_in_viewport()
        fits(page)
        shortcut.tap()
        expect(panel).to_be_visible()
        expect(node(page, title)).to_have_attribute("aria-pressed", "true")
    key(page, "graph-close").tap()
    expect(panel).to_be_hidden()
    expect(key(page, "graph-return")).to_have_count(0)


def test_chat_graph_escape_minimizes_then_dismisses_without_losing_draft(conversation):
    page = conversation(1440)
    page.locator("#question").fill("추가로 확인할 내용")
    trigger(page).click()
    key(page, "wg-find").press("Escape")
    shortcut = key(page, "graph-return")
    expect(shortcut).to_be_focused(timeout=1800)
    page.keyboard.press("Enter")
    expect(key(page, "graph-minimize")).to_be_visible()
    key(page, "graph-minimize").click()
    expect(shortcut).to_be_focused()
    page.keyboard.press("Escape")
    expect(shortcut).to_have_count(0)
    expect(page.locator(".answer-graph")).to_be_hidden()
    expect(page.locator("#question")).to_have_value("추가로 확인할 내용")


def test_chat_graph_changes_answers_and_clears_on_new_chat(conversation):
    page = conversation(1440)
    original = page.url
    trigger(page).click()
    expect(node(page, "월초 수요")).to_be_visible()
    expect(page.locator(".answer-graph")).to_be_visible(timeout=1800)
    page.get_by_role("button", name="그래프 보기", exact=True).first.click()
    expect(node(page, "기존 일정")).to_be_visible()
    expect(node(page, "월초 수요")).to_have_count(0)
    expect(page.locator(".answer-graph")).to_have_count(1)
    visit(page, "ask/new")
    expect(page.locator(".thread .entry")).to_have_count(0)
    expect(page.locator(".answer-graph")).to_be_hidden()
    page.goto(original)
    expect(node(page, "기존 일정")).to_be_visible()
    expect(node(page, "월초 수요")).to_have_count(0)
    page.locator("#question").fill("한 번 더 확인")
    key(page, "send").click()
    expect(page.locator(".entry .answer")).to_have_count(3, timeout=15000)
    expect(node(page, "기존 일정")).to_be_visible()
    expect(page.locator(".graph-question")).to_have_text("지난달 일정은?")
    key(page, "graph-minimize").click()
    expect(key(page, "graph-return")).to_be_visible()
    visit(page, "ask/new")
    expect(page.locator(".thread .entry")).to_have_count(0)
    expect(key(page, "graph-return")).to_have_count(0)
    expect(page.locator(".answer-graph")).to_be_hidden()
    page.goto(original)
    expect(key(page, "graph-return")).to_be_visible()
    key(page, "graph-return").click()
    key(page, "graph-close").click()
    visit(page, "ask/new")
    expect(page.locator(".thread .entry")).to_have_count(0)
    page.goto(original)
    expect(page.locator(".entry .answer")).to_have_count(3)
    expect(page.locator(".answer-graph")).to_be_hidden()
    expect(key(page, "graph-return")).to_have_count(0)


@pytest.mark.parametrize("view", ["wiki", "stats"])
def test_chat_graph_wiki_and_stats_keep_independent_link_dialog(conversation, view):
    page = conversation(1440)
    original = page.url
    trigger(page).click()
    key(page, "wg-find").fill("월초")
    visit(page, view)
    if view == "wiki":
        key(page, "wk-graph").click()
    else:
        key(page, "st-tab-wiki").click()
        page.get_by_role("button", name="링크 그래프 열기").click()
    dialog = page.get_by_role("dialog", name="링크 그래프")
    expect(dialog).to_be_visible()
    expect(dialog.locator(".wg-node").first).to_be_visible()
    key(page, "wg-list").click()
    expect(dialog.locator(".wg-table")).to_contain_text("설치 안내")
    fits(page)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(key(page, "graph-return")).to_have_count(0)
    page.goto(original)
    expect(key(page, "wg-find")).to_have_value("월초")
    expect(node(page, "월초 수요")).to_be_visible()
