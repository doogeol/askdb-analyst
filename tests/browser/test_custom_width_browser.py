"""Custom text widths preview locally, persist on apply and stay within the current pane."""
import pytest

from askdb import chats
from askdb.config import Project
from doc_workspace import opened
from test_long_tables_browser import chat, note
from test_rich_wiki_browser import click, find, mode

pytestmark = pytest.mark.browser
TOOL = ".view:not([hidden]) [data-key=width-custom]"
PIXELS = "#dlg [data-key=width-pixels]"
RANGE = "#dlg [data-key=width-range]"


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    return project


def change(page, selector, value):
    page.evaluate(f"""(() => {{
      const input = {find(selector)};
      input.value = '{value}';
      input.dispatchEvent(new Event('input', {{bubbles:true}}));
    }})()""")
    page.settle()


def test_chat_custom_width_preview_apply_cancel_and_reset(project):
    with chat(project, text="대화 본문 " * 80) as page:
        page.size(1850, 980)
        body = ".thread .answer .md p"
        page.wait(find(body) + "?.offsetWidth")
        before = page.evaluate(find(body) + ".offsetWidth")
        assert before > 780
        click(page, TOOL)
        change(page, RANGE, 720)
        assert page.evaluate(find(PIXELS) + ".value") == "720"
        assert page.evaluate(find(body) + ".offsetWidth") == 720
        page.key("Escape", vk=27)
        page.wait(find(body) + f".offsetWidth === {before}")
        click(page, TOOL)
        change(page, PIXELS, 24)
        assert page.evaluate("document.querySelector('#dlg [data-key=width-apply]').disabled")
        change(page, PIXELS, 737)
        click(page, "#dlg [data-key=width-apply]")
        assert page.evaluate(find(body) + ".offsetWidth") == 737
        page.evaluate("location.reload()")
        page.wait(find(body) + "?.offsetWidth === 737")
        page.size(380, 780, touch=True)
        page.settle(8)
        assert page.evaluate(find(body) + ".offsetWidth <= innerWidth && document.documentElement.scrollWidth <= innerWidth")
        page.size(1850, 980)
        page.wait(find(body) + ".offsetWidth === 737")
        click(page, TOOL)
        click(page, "#dlg [data-key=width-reset]")
        assert page.evaluate("document.documentElement.dataset.width") == "fit"
        click(page, ".view:not([hidden]) [data-key=width-cycle]")
        assert page.evaluate("document.documentElement.dataset.width") == "wide"


def test_wiki_custom_width_applies_to_the_reader_and_editor(project):
    note(project, "문단 " * 50)
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(2050, 1050)
        page.wait("document.querySelector('.wk-read-body .md p')?.offsetWidth")
        click(page, TOOL)
        change(page, PIXELS, 688)
        click(page, "#dlg [data-key=width-apply]")
        assert page.evaluate("document.querySelector('.wk-read-body .md p').offsetWidth") == pytest.approx(688, abs=2)
        mode(page, "block")
        page.wait("document.querySelector('.wk-stage')?.offsetWidth")
        assert page.evaluate("document.querySelector('.wk-stage').offsetWidth") == pytest.approx(688, abs=4)
        mode(page, "read")
        assert page.evaluate("document.querySelector('.wk-read-body .md p').offsetWidth") == pytest.approx(688, abs=2)


def test_settings_pixel_width_takes_priority_over_line_limit(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "너비 확인", mode="plain")["id"]
    store.append(cid, {"id": "ea1234567", "question": "질문", "text": "문장 " * 180})
    with opened(project, "settings") as page:
        page.size(2350, 1020)
        page.wait("document.querySelector('[data-key=settings-search]')?.offsetWidth")
        change(page, "[data-key=settings-search]", "본문 너비")
        click(page, "[data-key=measure]")
        page.wait("document.documentElement.dataset.measure === 'on'")
        click(page, "[data-key=width-configure]")
        change(page, PIXELS, 1250)
        click(page, "#dlg [data-key=width-apply]")
        assert "1250px" in page.evaluate("document.querySelector('.wl-choice').textContent")
        page.evaluate(f"location.hash='#/p/ask/{cid}'")
        page.wait("document.querySelector('.thread .answer .md p')?.offsetWidth === 1250")
        assert page.evaluate("document.documentElement.dataset.measure") == "on"


def test_wiki_can_keep_a_different_width_from_chat(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "대화 너비", mode="plain")["id"]
    store.append(cid, {"id": "ea1234568", "question": "너비", "text": "문장 " * 180})
    note(project, "위키 본문 " * 80)
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(2020, 1010)
        page.wait(find(TOOL) + "?.offsetWidth")
        click(page, TOOL)
        click(page, "#dlg [data-key=width-only]")
        change(page, PIXELS, 613)
        click(page, "#dlg [data-key=width-apply]")
        page.wait("document.querySelector('.wk-read-body p')?.offsetWidth === 613")
        page.evaluate(f"location.hash='#/p/ask/{cid}'")
        page.wait("document.querySelector('.thread .answer .md p')?.offsetWidth > 740")
        click(page, TOOL)
        click(page, "#dlg [data-key=width-only]")
        change(page, PIXELS, 813)
        click(page, "#dlg [data-key=width-apply]")
        page.wait("document.querySelector('.thread .answer .md p')?.offsetWidth === 813")
        page.evaluate("location.hash='#/p/wiki/drafts/memo.md'")
        page.wait("document.querySelector('.wk-read-body p')?.offsetWidth === 613")
        page.evaluate("location.reload()")
        page.wait("document.querySelector('.wk-read-body p')?.offsetWidth === 613")
        click(page, TOOL)
        assert page.evaluate("document.querySelector('#dlg [data-key=width-only]').checked")
        click(page, "#dlg [data-key=width-only]")
        change(page, PIXELS, 721)
        click(page, "#dlg [data-key=width-apply]")
        page.evaluate(f"location.hash='#/p/ask/{cid}'")
        page.wait("document.querySelector('.thread .answer .md p')?.offsetWidth === 721")


def test_dismissing_width_dialog_does_not_steal_a_new_selection(project):
    with opened(project, "settings") as page:
        page.size(1450, 940)
        page.wait(find("[data-key=settings-search]") + "?.offsetWidth")
        change(page, "[data-key=settings-search]", "본문 너비")
        page.evaluate("document.querySelector('[data-key=width-configure]').focus()")
        click(page, "[data-key=width-configure]")
        page.wait(find(PIXELS) + "?.offsetWidth")
        # The native close event is queued. A fast click in the search box wins.
        page.evaluate("""(() => {
          document.querySelector('#dlg').close();
          const field = document.querySelector('[data-key=settings-search]');
          field.focus();
          field.select();
        })()""")
        page.settle(6)
        assert page.evaluate("document.activeElement.dataset.key") == "settings-search"
