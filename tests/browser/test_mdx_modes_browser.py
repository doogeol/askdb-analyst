"""MDX uses the wiki's regular editor and saves its component source byte for byte."""
import json

import pytest

from askdb import wiki
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import RICH, SOURCE, click, edit, find, mode, saved, select

pytestmark = pytest.mark.browser
MODES = ["읽기", "편집", "코드편집", "나란히편집"]
COMPONENT = '<Callout type="tip" title="연결">\n  장치를 **먼저** 켜세요.\n</Callout>'
BODY = ("# 연결 가이드\n\n첫 **단계** 확인\n\n" + COMPONENT +
        '\n\n{/* 편집 시 보존 */}\n\n{window.__ran = true}\n\n'
        '<Widget name="예시" onClick={window.__ran = true} />\n\n'
        '| 장치 | 상태 |\n| --- | --- |\n| 센서 | 대기 |\n\n마지막 줄\n')
COLOR = '[data-key="wk-tool color"]'


def note(tmp_path, text=BODY, ext="mdx"):
    project = Project(tmp_path / "ws/p")
    project.init()
    file = project.wiki / ("drafts/test." + ext)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(wiki.dump_front({"title": "연결 가이드"}) + text, encoding="utf-8")
    return file, opened(project, "wiki/drafts/" + file.name)


def source_select(page, text):
    page.evaluate(f"""(() => {{
      const box = {find(SOURCE)}, text = {json.dumps(text)}, at = box.value.indexOf(text);
      if (at < 0) throw Error('missing text');
      box.focus();
      box.setSelectionRange(at, at + text.length);
    }})()""")
    page.settle()


def toggle(page, expected):
    mod = 4 if page.evaluate("/Mac|iPhone|iPad/.test(navigator.platform)") else 2
    for kind in ("keyDown", "keyUp"):
        page.page("Input.dispatchKeyEvent", {"type": kind, "key": "e", "code": "KeyE",
                                           "windowsVirtualKeyCode": 69, "modifiers": mod})
    page.wait(f"document.querySelector('.wk-modes input:checked')?.value === '{expected}'")


def test_mdx_prose_component_and_table_keep_full_source(tmp_path):
    file, browser = note(tmp_path)
    with browser as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-modes')?.offsetWidth")
        assert page.evaluate("Array.from(document.querySelectorAll('.wk-modes label'), l => l.innerText)") == MODES
        mode(page, "block")
        edit(page, "p")
        select(page, "단계")
        for char in ("ㅈ", "주", "준"):
            page.page("Input.imeSetComposition", {"text": char, "selectionStart": 1, "selectionEnd": 1})
        page.page("Input.insertText", {"text": "준비"})
        page.wait(find(RICH + " strong") + "?.textContent === '준비'")
        result = BODY.replace("단계", "준비")
        click(page, ".wk-stage .wk-mdx-opaque")
        page.wait(find(SOURCE) + "?.hasAttribute('data-mono')")
        assert page.evaluate(find(SOURCE) + ".value") == COMPONENT
        source_select(page, "장치를")
        page.page("Input.insertText", {"text": "제품을"})
        page.settle()
        result = result.replace("장치를", "제품을")
        click(page, ".wk-stage tbody td:last-child")
        page.wait(find(RICH) + "?.textContent === '대기'")
        select(page, "대기")
        page.page("Input.insertText", {"text": "연결됨"})
        result = result.replace("대기", "연결됨")
        mode(page, "edit")
        assert page.evaluate(find(SOURCE) + ".value") == result
        assert page.evaluate("!!document.querySelector('.wk-synlayer:not([hidden]) .wk-tok-tag')")
        mode(page, "split")
        click(page, ".wk-preview .wk-mdx-opaque")
        assert page.evaluate(find(SOURCE) + ".selectionStart") == result.index("<Callout")
        assert page.evaluate("!document.querySelector('.wk-stage')")
        click(page, ".wk-preview p[data-line]")
        page.wait(find(RICH) + "?.textContent.includes('준비')")
        assert page.evaluate("document.querySelector('.wk-pair .wk-text').textContent") == result
        mode(page, "read")
        saved(file, result)
        assert page.evaluate("window.__ran === undefined && !document.querySelector('.wk-read-body [onclick]')")
        toggle(page, "split")
        page.wait(find(SOURCE) + "?.offsetWidth")
        assert page.evaluate(find(SOURCE) + ".value") == result
        toggle(page, "read")
        assert page.evaluate("window.__ran === undefined")


def test_mdx_component_insert_in_visual_mode_and_narrow_split(tmp_path):
    file, browser = note(tmp_path, "# 편집\n\n장치 설정\n")
    with browser as page:
        page.size(390, 790, touch=True)
        mode(page, "block")
        edit(page, "p")
        select(page, "설정", collapse=True)
        click(page, '[data-key="wk-tool component"]')
        click(page, '[data-key="wk-component-Details"]')
        mode(page, "split")
        value = page.evaluate(find(SOURCE) + ".value")
        assert '장치 설정\n\n<Details summary="자세히 보기">\n  내용을 적습니다.\n</Details>' in value
        assert page.evaluate("document.querySelector('.wk-preview .wk-mdx-opaque')?.offsetHeight > 0")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        mode(page, "read")
        saved(file, value)
        assert page.evaluate("document.querySelector('.wk-mdx-details summary')?.textContent") == "자세히 보기"


@pytest.mark.parametrize("ext", ["md", "mdx"])
def test_text_color_selection_palette_reset_and_source_roundtrip(tmp_path, ext):
    start = "# 색상\n\n표시할 **단계** 확인\n"
    file, browser = note(tmp_path, start, ext)
    with browser as page:
        page.size(1680, 970)
        mode(page, "block")
        edit(page, "p")
        select(page, "단계")
        page.evaluate(find(COLOR) + ".focus()")
        page.key(" ", "Space", 32)
        page.wait("document.activeElement.matches('#menu [data-key=wk-color-red]')")
        assert page.evaluate("""Array.from(document.querySelectorAll('#menu [role=menuitemradio]'),
            row => row.textContent)""") == ["빨강", "주황", "초록", "파랑", "보라", "회색", "기본색"]
        page.key("ArrowDown", "ArrowDown", 40)
        page.key(" ", "Space", 32)
        page.settle()
        assert page.evaluate(find(RICH + " .md-color-orange") + "?.textContent") == "단계"
        assert page.evaluate(find(RICH + " strong") + "?.textContent") == "단계"
        assert page.evaluate("document.activeElement === " + find(RICH))
        assert page.evaluate("String(getSelection())") == "단계"
        click(page, COLOR)
        assert page.evaluate("document.querySelector('#menu [aria-checked=true]')?.textContent") == "주황"
        click(page, "[data-key=wk-color-clear]")
        mode(page, "edit")
        assert page.evaluate(find(SOURCE) + ".value") == start
        source_select(page, "확인")
        click(page, COLOR)
        click(page, "[data-key=wk-color-blue]")
        blue = start.replace("확인", ":color[확인](blue)")
        assert page.evaluate(find(SOURCE) + ".value") == blue
        mode(page, "split")
        source_select(page, "확인")
        click(page, COLOR)
        click(page, "[data-key=wk-color-green]")
        page.wait("document.querySelector('.wk-preview .md-color-green')?.textContent === '확인'")
        mode(page, "read")
        saved(file, blue.replace("(blue)", "(green)"))
        assert page.evaluate("document.querySelector('.wk-read-body .md-color-green')?.textContent") == "확인"


def test_narrow_mdx_table_cell_color_keeps_its_selection_and_can_be_undone(tmp_path):
    start = "# 점검\n\n| 장치 | 상태 |\n| --- | --- |\n| 센서 | 대기 |\n"
    file, browser = note(tmp_path, start)
    with browser as page:
        page.size(360, 760, touch=True)
        mode(page, "block")
        click(page, ".wk-stage tbody td:last-child")
        page.wait(find(RICH) + "?.textContent === '대기'")
        select(page, "대기")
        click(page, COLOR)
        assert page.evaluate("""new Set([...document.querySelectorAll('#menu .wk-swatch')]
            .map(s => getComputedStyle(s).color)).size >= 6""")
        click(page, "[data-key=wk-color-purple]")
        assert page.evaluate(find(RICH + " .md-color-purple") + "?.textContent") == "대기"
        assert page.evaluate("String(getSelection())") == "대기"
        assert page.evaluate(find(COLOR) + ".getAttribute('aria-description')") == "보라"
        click(page, '[data-key="wk-tool undo"]')
        mode(page, "edit")
        assert page.evaluate(find(SOURCE) + ".value") == start
        mode(page, "read")
        saved(file, start)


@pytest.mark.parametrize("ext", ["md", "mdx"])
def test_overflow_submenus_keep_focus_and_text_selection(tmp_path, ext):
    file, browser = note(tmp_path, "# 연결\n\n센서 대기\n", ext)
    with browser as page:
        page.size(1570, 945)
        mode(page, "edit")
        click(page, ".view:not([hidden]) [data-key=width-custom]")
        page.evaluate("""(() => {
          const input = document.querySelector('#dlg [data-key=width-pixels]');
          input.value = '320';
          input.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        click(page, "#dlg [data-key=width-apply]")
        page.settle(10)
        for tool, word, option in [("keyword", "센서", "wk-kw-k"), ("color", "대기", "wk-color-red")]:
            source_select(page, word)
            click(page, '[data-key="wk-tool more"]')
            click(page, f'[data-key="wk-more {tool}"]')
            page.wait("document.activeElement.closest('#menu') !== null")
            click(page, f'[data-key="{option}"]')
        assert page.evaluate(find(SOURCE) + ".value") == "# 연결\n\n{{k:센서}} :color[대기](red)\n"
