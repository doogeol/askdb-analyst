"""A visible wiki selection is edited and saved as Markdown through the same editor in each mode."""
import json
import time
from urllib.parse import quote

import pytest

from askdb import wiki, wiki_fs
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser

RICH = ".wk-stage .wk-rich-body[contenteditable]"
SOURCE = "textarea.wk-text"
TAIL = "\n\n[[연결 문서|참조]]와 `x < y`\n\n| 항목 | 값 |\n| --- | --- |\n| 기한 | 금요일 |\n"
ORIGINAL = "# 한글 제목\n\n일반 **굵은** 글자" + TAIL


@pytest.fixture
def note(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    path = project.wiki / "drafts/memo.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(wiki.dump_front({"title": "회의록"}) + ORIGINAL, encoding="utf-8")
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        yield page, path


def find(css):
    return f"document.querySelector({json.dumps(css)})"


def click(page, css):
    """Use a pointer so focus, native selection and toolbar mouse handling are exercised."""
    el = find(css)
    page.wait(f"{el}?.offsetWidth")
    x, y = page.evaluate(f"""(() => {{
      const el = {el};
      el.scrollIntoView({{block:'nearest', inline:'nearest', behavior:'instant'}});
      const r = el.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    }})()""")
    for action in ("mousePressed", "mouseReleased"):
        page.page("Input.dispatchMouseEvent", {"type": action, "x": x, "y": y, "button": "left", "clickCount": 1})
    page.settle()


def mode(page, name):
    click(page, f'.wk-modes label:has(input[value="{name}"])')
    page.wait(f"document.querySelector('.wk-modes input:checked')?.value === '{name}'")


def select(page, words, *, collapse=False):
    page.evaluate(f"""(() => {{
      const root = {find(RICH)}, words = {json.dumps(words)};
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {{
        const n = walker.currentNode, start = n.data.indexOf(words);
        if (start < 0) continue;
        const end = start + words.length;
        getSelection().setBaseAndExtent(n, {('end' if collapse else 'start')}, n, end);
        return;
      }}
      throw Error('단어를 찾지 못했습니다');
    }})()""")
    page.settle()


def edit(page, block):
    click(page, ".wk-stage > .md > " + block + "[data-line]")
    page.wait(f"{find(RICH)}?.isContentEditable && {find(RICH)}.contains(document.activeElement)", seconds=4)


def saved(path, expected):
    until = time.monotonic() + 6
    while time.monotonic() < until:
        if wiki.held_body(wiki.read_page(path.name, path)) == expected:
            return
        time.sleep(.05)
    assert wiki.held_body(wiki.read_page(path.name, path)) == expected


def test_heading_korean_composition_retains_format_across_modes_and_reload(note):
    page, path = note
    mode(page, "block")
    edit(page, "h1")
    title = find(RICH + " h1")
    assert page.evaluate(title + ".textContent") == "한글 제목"
    select(page, "제목", collapse=True)
    for syllable in ("ㄹ", "라", "란"):
        page.page("Input.imeSetComposition", {"text": syllable, "selectionStart": 1, "selectionEnd": 1})
        assert page.evaluate(title + ".textContent") == "한글 제목" + syllable
    page.page("Input.insertText", {"text": "란"})
    page.settle()
    assert page.evaluate(title + ".textContent") == "한글 제목란"
    result = ORIGINAL.replace("제목", "제목란")
    mode(page, "edit")
    assert page.evaluate(find(SOURCE) + ".value") == result
    mode(page, "read")
    saved(path, result)
    page.evaluate("location.reload()")
    page.wait("document.querySelector('.wk-scroll h1[data-line]')?.textContent === '한글 제목란'")


def test_visual_format_button_undo_redo_and_native_input_preserve_other_blocks(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    rich = find(RICH)
    assert page.evaluate(rich + ".textContent") == "일반 굵은 글자"
    assert page.evaluate(rich + ".querySelector('strong').textContent") == "굵은"
    select(page, "일반")
    click(page, '[data-key="wk-tool bold"]')
    assert page.evaluate(rich + ".querySelectorAll('strong').length") == 2
    click(page, '[data-key="wk-tool undo"]')
    assert page.evaluate(rich + ".querySelectorAll('strong').length") == 1
    click(page, '[data-key="wk-tool redo"]')
    assert page.evaluate(rich + ".querySelectorAll('strong').length") == 2
    select(page, "굵은")
    page.page("Input.insertText", {"text": "중요한"})
    page.wait(rich + ".querySelectorAll('strong')[1]?.textContent === '중요한'")
    assert page.evaluate(rich + ".textContent") == "일반 중요한 글자"
    result = ORIGINAL.replace("일반 **굵은**", "**일반** **중요한**")
    mode(page, "edit")
    assert page.evaluate(find(SOURCE) + ".value") == result
    mode(page, "read")
    saved(path, result)
    page.wait("document.querySelectorAll('.wk-scroll p strong').length === 2")


def test_split_source_and_visual_panes_edit_one_note(note):
    page, path = note
    mode(page, "split")
    preview = ".wk-preview p[data-line]"
    page.wait(f"{find(preview)}?.textContent === '일반 굵은 글자'")
    source = find(SOURCE)
    page.evaluate(f"""(() => {{
      const box={source}, start=box.value.indexOf('일반');
      box.focus();
      box.setSelectionRange(start, start+2);
    }})()""")
    page.page("Input.insertText", {"text": "새로운"})
    page.wait(f"{find(preview)}?.textContent === '새로운 굵은 글자'")
    click(page, preview)
    page.wait(f"{find(RICH)}?.isContentEditable", seconds=4)
    select(page, "글자")
    page.page("Input.insertText", {"text": "문장"})
    result = ORIGINAL.replace("일반", "새로운").replace("글자", "문장")
    page.wait(f"document.querySelector('[data-key=wk-mirror]')?.textContent === {json.dumps(result)}")
    click(page, "[data-key=wk-mirror]")
    assert page.evaluate(source + ".value") == result
    mode(page, "read")
    saved(path, result)


def test_narrow_screen_visual_paste_keeps_emphasis_without_clipboard_markup(note):
    page, path = note
    page.size(360, 760, touch=True)
    page.dark(True)
    page.settle()
    assert page.evaluate("Array.from(document.querySelectorAll('.wk-modes label span'), el => el.textContent)") == [
        "읽기", "편집", "코드편집", "나란히편집"]
    mode(page, "block")
    edit(page, "p")
    select(page, "일반")
    page.evaluate(f"""(() => {{
      const data = new DataTransfer();
      data.setData('text/plain', '강조');
      data.setData('text/html', '<p><em style="color:red" data-original="paste">강조</em></p>');
      {find(RICH)}.dispatchEvent(new ClipboardEvent('paste', {{clipboardData:data,bubbles:true,cancelable:true}}));
    }})()""")
    page.wait(find(RICH + " em") + "?.textContent === '강조'")
    assert page.evaluate(find(RICH) + ".querySelector('[style], [data-original]') === null")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    mode(page, "read")
    saved(path, ORIGINAL.replace("일반", "*강조*"))


def test_enter_starts_a_visual_paragraph_then_edit_a_table_cell(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    select(page, "글자", collapse=True)
    page.key("Enter", vk=13)
    page.settle()
    page.page("Input.insertText", {"text": "새 문단"})
    page.wait(find(RICH) + "?.textContent === '새 문단'")
    click(page, ".wk-stage tbody td:last-child")
    page.wait(find(RICH) + "?.textContent === '금요일'")
    select(page, "금요일")
    page.page("Input.insertText", {"text": "목요일"})
    page.wait(find(RICH) + "?.textContent === '목요일'")
    mode(page, "read")
    saved(path, ORIGINAL.replace("글자", "글자\n\n새 문단").replace("금요일", "목요일"))


def shortcut(page, letter):
    for action in ("keyDown", "keyUp"):
        page.page("Input.dispatchKeyEvent", {"type": action, "key": letter, "code": "Key" + letter.upper(),
                                             "modifiers": 2, "windowsVirtualKeyCode": ord(letter.upper())})
    page.settle()


def test_typing_in_enabled_bold_then_leaving_it_and_erasing_one_grapheme(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    select(page, "글자", collapse=True)
    shortcut(page, "b")
    page.page("Input.insertText", {"text": "추가"})
    page.settle()
    assert page.evaluate(find(RICH) + ".querySelectorAll('strong')[1]?.textContent") == "추가"
    shortcut(page, "b")
    page.page("Input.insertText", {"text": "문구👩‍💻"})
    page.key("Backspace", vk=8)
    page.settle()
    assert page.evaluate(find(RICH) + ".textContent") == "일반 굵은 글자추가문구"
    mode(page, "read")
    saved(path, ORIGINAL.replace("글자", "글자**추가**문구"))


def test_replace_selection_spanning_bold_boundary_and_undo(note):
    page, _ = note
    mode(page, "block")
    edit(page, "p")
    page.evaluate(f"""(() => {{
      const bold={find(RICH + " strong")};
      getSelection().setBaseAndExtent(bold.firstChild, 1, bold.nextSibling, 2);
    }})()""")
    page.settle()
    assert page.evaluate("getSelection().toString()") == "은 글"
    page.page("Input.insertText", {"text": "변경"})
    page.settle()
    rich = find(RICH)
    assert page.evaluate(rich + ".textContent") == "일반 굵변경자"
    assert page.evaluate(rich + ".querySelector('strong')?.textContent") == "굵"
    shortcut(page, "z")
    assert page.evaluate(rich + ".textContent") == "일반 굵은 글자"
    mode(page, "edit")
    assert page.evaluate(find(SOURCE) + ".value") == ORIGINAL


def test_new_note_accepts_typing_immediately_and_does_not_save_an_untouched_placeholder(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    rel = wiki_fs.new_note(project, "", "메모")
    path = project.wiki / rel
    before = path.read_bytes()
    with opened(project, "wiki/" + quote(rel)) as page:
        mode(page, "block")
        page.wait(f"document.activeElement === {find(RICH)} && document.activeElement.isContentEditable")
        mode(page, "read")
        mode(page, "edit")
        assert page.evaluate(find(SOURCE) + ".value") == "# 메모\n"
        mode(page, "read")
        assert path.read_bytes() == before
        mode(page, "block")
        page.wait(f"document.activeElement === {find(RICH)} && document.activeElement.isContentEditable")
        page.page("Input.insertText", {"text": "첫 문단입니다."})
        mode(page, "read")
        saved(path, "# 메모\n\n첫 문단입니다.\n")


def test_code_selection_is_carried_to_the_visible_paragraph(note):
    page, path = note
    mode(page, "edit")
    page.evaluate(f"""(() => {{
      const box={find(SOURCE)}, start=box.value.indexOf('굵은');
      box.focus();
      box.setSelectionRange(start, start+2);
    }})()""")
    mode(page, "block")
    assert page.evaluate("getSelection().toString()") == "굵은"
    page.page("Input.insertText", {"text": "새"})
    mode(page, "read")
    saved(path, ORIGINAL.replace("굵은", "새"))


def test_drag_on_an_inactive_paragraph_then_apply_mini_toolbar(note):
    page, path = note
    mode(page, "block")
    start, end, y = page.evaluate("""(() => {
      const el = document.querySelector('.wk-stage > .md > p[data-line]');
      const range = document.createRange();
      range.setStart(el.firstChild, 0);
      range.setEnd(el.firstChild, 2);
      const r = range.getBoundingClientRect();
      return [r.left+1, r.right-1, (r.top+r.bottom)/2];
    })()""")
    for action, x in [("mousePressed", start), ("mouseMoved", (start+end)/2), ("mouseMoved", end),
                      ("mouseReleased", end)]:
        page.page("Input.dispatchMouseEvent", {"type": action, "x": x, "y": y, "button": "left", "clickCount": 1,
                                              "buttons": 0 if action == "mouseReleased" else 1})
    page.settle()
    assert page.evaluate("getSelection().toString()") == "일반"
    assert page.evaluate("""document.querySelector('.wk-mini').getBoundingClientRect().top >=
        document.querySelector('.wk-stage h1').getBoundingClientRect().bottom""")
    click(page, "[data-key=wk-mini-italic]")
    assert page.evaluate(find("[data-key=wk-mini-italic]") + ".getAttribute('aria-pressed')") == "true"
    assert page.evaluate(find(RICH + " em") + "?.textContent") == "일반"
    mode(page, "read")
    saved(path, ORIGINAL.replace("일반", "*일반*"))


@pytest.mark.parametrize(("before", "left", "right"), [
    ("굵", "일반 **굵**", "**은** 글자"),
    ("굵은", "일반 **굵은**", "글자"),
], ids=["inside-bold", "after-bold"])
def test_enter_splits_paragraph_without_exposing_bold_markers(note, before, left, right):
    page, _ = note
    mode(page, "block")
    edit(page, "p")
    select(page, before, collapse=True)
    page.key("Enter", vk=13)
    page.settle()
    assert page.evaluate(find(RICH) + "?.textContent.trim()") == right.replace("**", "")
    mode(page, "edit")
    result = page.evaluate(find(SOURCE) + ".value")
    assert result.endswith(TAIL)
    assert [line.strip() for line in result[:-len(TAIL)].split("\n\n")] == ["# 한글 제목", left, right]


@pytest.mark.parametrize(("tool", "selector", "prefix"), [
    ("ul", "ul li", "- "),
    ("ol", "ol li", "1. "),
    ("task", "ul li.md-task", "- [ ] "),
    ("quote", "blockquote", "> "),
], ids=["bullet", "ordered", "task", "quote"])
def test_toolbar_formats_a_new_empty_paragraph_before_typing(note, tool, selector, prefix):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    select(page, "글자", collapse=True)
    page.key("Enter", vk=13)
    page.wait(find(RICH) + "?.textContent === ''")
    click(page, f'[data-key="wk-tool {tool}"]')
    assert page.evaluate(f"document.activeElement === {find(RICH)}")
    page.page("Input.insertText", {"text": "신규 문단"})
    page.settle()
    assert page.evaluate(find(RICH + " " + selector) + "?.textContent") == "신규 문단"
    mode(page, "read")
    saved(path, ORIGINAL.replace("글자", "글자\n\n" + prefix + "신규 문단"))


def test_visual_typing_from_source_offset_zero_keeps_heading(note):
    page, path = note
    mode(page, "edit")
    page.evaluate(f"{find(SOURCE)}.focus()")
    page.evaluate(f"{find(SOURCE)}.setSelectionRange(0, 0)")
    mode(page, "block")
    page.page("Input.insertText", {"text": "새 "})
    page.settle()
    assert page.evaluate(find(RICH + " h1") + "?.textContent") == "새 한글 제목"
    mode(page, "read")
    saved(path, ORIGINAL.replace("한글 제목", "새 한글 제목"))


def replace_first_paragraph(page, text):
    mode(page, "edit")
    page.evaluate(f"""(() => {{
      const box = {find(SOURCE)};
      box.focus();
      box.setSelectionRange(box.value.indexOf('일반'), box.value.indexOf('글자') + 2);
    }})()""")
    page.page("Input.insertText", {"text": text})
    mode(page, "read")
    mode(page, "block")


def test_drag_repeated_words_after_line_break_edits_second_occurrence(note):
    page, path = note
    replace_first_paragraph(page, "검토 결과\n검토 결과")
    start, end, y = page.evaluate("""(() => {
      const secondLine = document.querySelector('.wk-stage > .md > p[data-line] br').nextSibling;
      const range = document.createRange();
      range.setStart(secondLine, 0);
      range.setEnd(secondLine, 2);
      const r = range.getBoundingClientRect();
      return [r.left+1, r.right-1, (r.top+r.bottom)/2];
    })()""")
    for action, x in [("mousePressed", start), ("mouseMoved", (start+end)/2), ("mouseMoved", end),
                      ("mouseReleased", end)]:
        page.page("Input.dispatchMouseEvent", {"type": action, "x": x, "y": y, "button": "left", "clickCount": 1,
                                              "buttons": 0 if action == "mouseReleased" else 1})
    page.settle()
    assert page.evaluate("getSelection().toString()") == "검토"
    page.page("Input.insertText", {"text": "수정"})
    mode(page, "read")
    saved(path, ORIGINAL.replace("일반 **굵은** 글자", "검토 결과\n수정 결과"))


def test_active_task_checkbox_toggles_and_undo_restores_unchecked(note):
    page, path = note
    replace_first_paragraph(page, "- [ ] 확인")
    edit(page, "ul")
    checkbox = RICH + " input[type=checkbox]"
    assert page.evaluate(find(checkbox) + ".checked") is False
    click(page, checkbox)
    assert page.evaluate(find(checkbox) + ".checked") is True
    saved(path, ORIGINAL.replace("일반 **굵은** 글자", "- [x] 확인"))
    click(page, '[data-key="wk-tool undo"]')
    assert page.evaluate(find(checkbox) + ".checked") is False
    mode(page, "read")
    saved(path, ORIGINAL.replace("일반 **굵은** 글자", "- [ ] 확인"))


def test_cancelled_korean_composition_preserves_selected_bold_text(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    select(page, "굵은")
    for text in ("ㅁ", "마", ""):
        page.page("Input.imeSetComposition", {"text": text, "selectionStart": len(text), "selectionEnd": len(text)})
        if text:
            assert page.evaluate(find(RICH) + ".textContent") == f"일반 {text} 글자"
    page.settle()
    assert page.evaluate(find(RICH + " strong") + "?.textContent") == "굵은"
    mode(page, "edit")
    assert page.evaluate(find(SOURCE) + ".value") == ORIGINAL
    mode(page, "read")
    saved(path, ORIGINAL)


def test_bold_across_mixed_selection_merges_overlapping_marks(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    page.evaluate(f"""(() => {{
      const bold = {find(RICH + " strong")};
      getSelection().setBaseAndExtent(bold.previousSibling, 0, bold.firstChild, 1);
    }})()""")
    page.settle()
    assert page.evaluate("getSelection().toString()") == "일반 굵"
    click(page, '[data-key="wk-tool bold"]')
    assert page.evaluate(find(RICH) + ".textContent") == "일반 굵은 글자"
    assert page.evaluate(find(RICH) + ".querySelectorAll('strong').length") == 1
    assert page.evaluate(find(RICH + " strong") + ".textContent") == "일반 굵은"
    mode(page, "read")
    saved(path, ORIGINAL.replace("일반 **굵은**", "**일반 굵은**"))


def test_keyboard_crosses_the_visible_edges_of_formatted_paragraphs(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    select(page, "글자", collapse=True)
    page.key("ArrowRight", vk=39)
    page.settle()
    assert page.evaluate(find(RICH) + ".textContent") == "참조와 x < y"
    page.key("ArrowLeft", vk=37)
    page.settle()
    assert page.evaluate(find(RICH) + ".textContent") == "일반 굵은 글자"
    page.page("Input.insertText", {"text": "!"})
    mode(page, "read")
    saved(path, ORIGINAL.replace("글자", "글자!"))


def test_rich_paste_over_partly_bold_selection_can_be_undone_in_two_steps(note):
    page, path = note
    mode(page, "block")
    edit(page, "p")
    page.evaluate(f"""(() => {{
      const strong = {find(RICH + " strong")};
      getSelection().setBaseAndExtent(strong.previousSibling, 0, strong.firstChild, 1);
      const data = new DataTransfer();
      data.setData("text/plain", "새로");
      data.setData("text/html", "<p><em>새로</em></p>");
      {find(RICH)}.dispatchEvent(new ClipboardEvent('paste', {{clipboardData:data,bubbles:true,cancelable:true}}));
    }})()""")
    page.settle()
    assert page.evaluate(find(RICH) + ".textContent") == "새로은 글자"
    assert page.evaluate(find(RICH + " em") + "?.textContent") == "새로"
    assert page.evaluate(find(RICH + " strong") + "?.textContent") == "은"
    click(page, '[data-key="wk-tool undo"]')
    assert page.evaluate(find(RICH + " em") + " === null")
    assert page.evaluate(find(RICH + " strong") + "?.textContent") == "은"
    click(page, '[data-key="wk-tool undo"]')
    mode(page, "read")
    saved(path, ORIGINAL)


@pytest.mark.parametrize("width", [320, 360, 390])
def test_mini_toolbar_leaves_wrapped_text_visible_on_a_phone(note, width):
    page, _ = note
    mode(page, "edit")
    page.evaluate(f"""(() => {{
      const box = {find(SOURCE)};
      box.setSelectionRange(box.value.indexOf('[[연결'), box.value.indexOf('[[연결'));
      box.focus();
    }})()""")
    page.page("Input.insertText", {"text": "## 시험 순서\n\n"})
    page.size(width, 844, touch=True)
    page.wait("document.documentElement.dataset.mode === 'app'")
    page.settle(6)
    mode(page, "block")
    edit(page, "p")
    select(page, "글자")
    page.page("Input.insertText", {"text": "내용을 작성한 뒤 다시 살펴봅니다."})
    select(page, "굵은")
    page.evaluate("document.activeElement.dispatchEvent(new PointerEvent('pointerup', {bubbles:true}))")
    page.wait("document.querySelector('.wk-mini')?.offsetHeight > 0")
    assert page.evaluate("""(() => {
        const bar = document.querySelector('.wk-mini').getBoundingClientRect();
        const body = document.querySelector('.wk-rich-body').getBoundingClientRect();
        const heading = document.createRange();
        heading.selectNodeContents(document.querySelector('.wk-stage h2'));
        const title = heading.getBoundingClientRect();
        return bar.top >= body.bottom && bar.left >= 0 && bar.right <= innerWidth &&
            (bar.left > title.right || bar.bottom < title.top);
    })()""")
    click(page, "[data-key=wk-mini-more]")
    assert page.evaluate(find("[data-key=wk-ctx-code]") + "?.offsetWidth > 0")


def test_visual_selection_keeps_focus_and_the_invisible_source_out_of_the_tab_order(note):
    """WebKit moves focus when a selection is mirrored to a display:none textarea."""
    page, _ = note
    mode(page, "block")
    edit(page, "p")
    select(page, "굵은")
    assert page.evaluate(f"""(() => {{
      const box = {find(SOURCE)}, surface = {find(RICH)}, css = getComputedStyle(box);
      if (!box.hidden || css.visibility !== 'hidden' || css.display === 'none' ||
          css.position !== 'absolute' || box.offsetWidth > 1 || box.offsetHeight > 1) return false;
      if (box.value.slice(box.selectionStart, box.selectionEnd) !== '굵은') return false;
      box.focus();
      return document.activeElement === surface && getSelection().toString() === '굵은';
    }})()""")
    mode(page, "edit")
    assert page.evaluate(find(SOURCE) + ".offsetWidth > 1")
