"""Mode changes use one note, including protected sources and a recovered draft."""
import re

import pytest

from askdb import wiki, wiki_fs
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser
ACTIVE = "document.querySelector('.wk-modes input:checked')?.value"
BOX = "document.querySelector('textarea.wk-text')"


def editor(tmp_path, text, *, name="page.md", draft=None):
    project = Project(tmp_path / "ws/p")
    project.init()
    rel = "drafts/" + name
    note = project.wiki / rel
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text, encoding="utf8", newline="")
    if draft is not None:
        wiki_fs.draft_put(project, rel, wiki.sha(note.read_bytes()), draft)
    return opened(project, "wiki/" + rel)


def choose(page, mode):
    page.wait("document.querySelector('.wk-modes')?.offsetWidth")
    page.evaluate(f"document.querySelector('.wk-modes input[value={mode}]').click()")
    page.settle()


def test_draft_cancel_keeps_reading_and_resume_uses_the_requested_mode(tmp_path):
    draft = "# 초안\n\n아직 저장되지 않은 글\n"
    with editor(tmp_path, "# 문서\n", draft=draft) as page:
        choose(page, "split")
        page.evaluate("document.querySelector('[data-key=wk-ask-cancel]').click()")
        page.settle()
        assert page.evaluate(ACTIVE) == "read"
        choose(page, "split")
        page.evaluate("document.querySelector('[data-key=wk-ask-resume]').click()")
        page.wait(ACTIVE + " === 'split' && " + BOX)
        assert page.evaluate(BOX + ".value") == draft


@pytest.mark.parametrize("name", ["page.mdx", "large.md"])
def test_protected_notes_keep_exact_source(tmp_path, name):
    mdx = name.endswith(".mdx")
    raw = '# 사용자 가이드\n\n<Card title="제목 없음" />\n' if mdx else "# 장문\n\n" + "버전 관리 원칙\n" * 23000
    with editor(tmp_path, raw, name=name) as page:
        choose(page, "edit" if mdx else "block")
        assert page.evaluate(ACTIVE) == "edit"
        assert page.evaluate(BOX + ".value") == raw
        if mdx:
            assert page.evaluate("document.querySelector('.wk-modes input[value=block]') === null")
            choose(page, "split")
            assert page.evaluate(BOX + ".value") == raw


def test_split_resize_and_visual_keyboard_on_a_narrow_screen(tmp_path):
    raw = "# 이름\n\n다음 **내부** 단계\n\n> 시작합니다.\n"
    with editor(tmp_path, raw) as page:
        page.size(1420, 902)
        choose(page, "split")
        panes = "Array.from(document.querySelectorAll('.wk-panes>*'),e=>e.getBoundingClientRect().x)"
        left, right = page.evaluate(panes)
        assert left < right
        offset = raw.index("내부")
        page.evaluate(f"{BOX}.setSelectionRange({offset}, {offset + 2})")
        page.size(320, 664, touch=True)
        page.wait("document.documentElement.dataset.mode === 'app'")
        page.settle()
        assert page.evaluate(ACTIVE) == "split"
        left, right = page.evaluate(panes)
        assert left == right
        assert page.evaluate("Array.from(document.querySelectorAll('.wk-modes span'),e=>e.offsetHeight >= 44).every(Boolean)")
        choose(page, "block")
        assert page.evaluate("String(getSelection())") == "내부"
        page.key("F5", "F5", 116)
        page.settle()
        text = page.evaluate("document.activeElement.innerText")
        assert re.fullmatch(r"다음 \d{4}-\d\d-\d\d \d\d:\d\d 단계", text)
        # Send the browser's default command so the open paragraph gets the first press.
        mod = 4 if page.evaluate("/Mac|iPhone|iPad/.test(navigator.platform)") else 2
        for whole in (False, True):
            for kind in ("keyDown", "keyUp"):
                page.page("Input.dispatchKeyEvent", {"type": kind, "key": "a", "code": "KeyA",
                          "windowsVirtualKeyCode": 65, "modifiers": mod, "commands": ["selectAll"] if kind == "keyDown" else []})
            page.settle()
            selected = page.evaluate("String(getSelection())")
            if whole:
                assert "이름" in selected and text in selected and "시작합니다." in selected
            else:
                assert selected == text


@pytest.mark.parametrize("cancel", [True, False])
def test_ime_defers_pending_autosave_until_the_final_value(tmp_path, cancel):
    initial = "# 노트\n"
    with editor(tmp_path, initial) as page:
        path = Project(tmp_path / "ws/p").wiki / "drafts/page.md"
        before = path.read_bytes()
        choose(page, "block")
        page.wait("document.activeElement?.matches('.wk-rich-body')")
        page.page("Input.insertText", {"text": "작성 중 "})
        page.page("Input.imeSetComposition", {"text": "ㅎ", "selectionStart": 1, "selectionEnd": 1})
        page.wait("document.activeElement.textContent.includes('ㅎ')")
        page.evaluate("new Promise(done => setTimeout(done, 2300))")
        assert path.read_bytes() == before
        if cancel:
            page.page("Input.imeSetComposition", {"text": "", "selectionStart": 0, "selectionEnd": 0})
        else:
            page.page("Input.insertText", {"text": "한"})
        page.wait("document.querySelector('.wk-state')?.textContent.includes('저장됨')", seconds=6)
        expected = initial + "\n작성 중 " + ("" if cancel else "한") + "\n"
        assert wiki.held_body(wiki.read_page(path.name, path)) == expected


def test_empty_visual_hint_never_enters_text_and_slash_menu_takes_keys(tmp_path):
    with editor(tmp_path, "# 제목\n") as page:
        page.size(320, 664, touch=True)
        choose(page, "block")
        page.wait("document.activeElement?.matches('.wk-rich-body')")
        hint = "getComputedStyle(document.querySelector('.wk-rich-document > p'), '::before').content"
        assert "/" in page.evaluate(hint)
        assert page.evaluate("document.activeElement.textContent") == ""
        page.page("Input.imeSetComposition", {"text": "ㅎ", "selectionStart": 1, "selectionEnd": 1})
        assert page.evaluate(hint) == "none"
        page.page("Input.imeSetComposition", {"text": "", "selectionStart": 0, "selectionEnd": 0})
        page.wait("document.querySelector('.wk-state')?.dataset.tone === 'saved'")
        assert "/" in page.evaluate(hint)
        page.page("Input.insertText", {"text": "/"})
        page.wait("document.querySelector('.wk-suggest:not([hidden])')")
        page.key("ArrowDown", "ArrowDown", 40)
        page.wait("document.querySelector('.wk-sopt[aria-selected=true]')?.textContent === '제목 1'")
        page.key("Enter", "Enter", 13)
        page.page("Input.insertText", {"text": "다음"})
        page.wait("document.querySelector('.wk-rich-document h1')?.textContent === '다음'")
        choose(page, "edit")
        assert page.evaluate(BOX + ".value") == "# 제목\n\n# 다음\n"
