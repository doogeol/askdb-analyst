"""The editable part of MDX is its original Markdown, never the lowered component preview."""
import json

import pytest

from askdb import wiki
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import RICH, SOURCE, click, edit, find, mode, saved, select

pytestmark = pytest.mark.browser

COMPONENT = ('<Mystery   onClick={window.__unsafe = 1}  label="한글" >\n'
             '  **두 줄**  \n\n  내부 {window.__unsafe = 2}\n</Mystery>')
INLINE = '혼합 <Badge>표시</Badge> 그리고 {window.__unsafe = 3}'
BODY = ('# 회의 자료\n\n'
        'import Component from "./local"\nexport const NAME = "기기"\n\n'
        '<!-- 주석 -->\n\n' + COMPONENT + '\n\n'
        '일반 :color[**강조**](red) 텍스트\n\n' + INLINE + '\n\n'
        '| 기능 | 일정 |\n| --- | --- |\n| 연동 | *수요일* |\n\n'
        '{window.__unsafe = 4}\n\n'
        '마지막 문단\n')


def note(tmp_path, source):
    project = Project(tmp_path / "ws/p")
    project.init()
    path = project.wiki / "drafts/memo.mdx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(wiki.dump_front({"title": "회의록"}) + source, encoding="utf-8")
    return project, path


def test_visual_mdx_body_and_table_preserve_opaque_source_and_offsets(tmp_path):
    project, path = note(tmp_path, BODY)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        mode(page, "block")
        assert page.evaluate("""Array.from(document.querySelectorAll('.wk-stage .wk-mdx-opaque'),
            node => [+node.dataset.line, +node.dataset.end])""") == [
                [3, 3], [4, 4], [6, 6], [8, 12], [16, 16], [22, 22]]
        assert page.evaluate("!document.querySelector('.wk-stage .wk-mdx-opaque [data-line], .wk-stage [onclick]')")
        edit(page, 'p[data-line="14"]')
        assert page.evaluate(find(RICH + ' .md-color-red strong') + '.textContent') == '강조'
        select(page, '강조')
        page.page("Input.insertText", {"text": "변경"})
        click(page, '.wk-stage tbody td:last-child')
        page.wait(find(RICH + ' em') + "?.textContent === '수요일'")
        select(page, '수요일')
        page.page("Input.insertText", {"text": "목요일"})
        mode(page, "edit")
        changed = BODY.replace("강조", "변경").replace("수요일", "목요일")
        assert page.evaluate(find(SOURCE) + ".value") == changed
        mode(page, "split")
        click(page, '.wk-preview p[data-line="24"]')
        page.wait(find(RICH) + "?.textContent === '마지막 문단'")
        select(page, '마지막')
        page.page("Input.insertText", {"text": "끝"})
        mode(page, "read")
        saved(path, changed.replace('마지막', '끝'))
        assert page.evaluate("window.__unsafe === undefined")


def test_component_and_inline_have_exact_editable_source_windows(tmp_path):
    project, path = note(tmp_path, BODY)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        mode(page, "block")
        expected = BODY
        for line, original, word, replacement in [(8, COMPONENT, '한글', '단어'), (16, INLINE, '표시', '태그')]:
            click(page, f'.wk-stage .wk-mdx-opaque[data-line="{line}"]')
            box = find(SOURCE + '[data-mono][aria-label="MDX 코드 편집"]')
            page.wait(box + " === document.activeElement")
            assert page.evaluate(box + ".value") == original
            assert page.evaluate(find(RICH) + " === null")
            page.evaluate(f"""(() => {{
                const box = {box}, i = box.value.indexOf({json.dumps(word)});
                box.setSelectionRange(i, i + {len(word)});
            }})()""")
            page.page("Input.insertText", {"text": replacement})
            expected = expected.replace(word, replacement)
            page.key("Escape", vk=27)
            page.settle()
        mode(page, "edit")
        assert page.evaluate(find(SOURCE) + ".value") == expected
        mode(page, "read")
        saved(path, expected)
        assert page.evaluate("window.__unsafe === undefined")


def test_malformed_mdx_is_recoverable_as_exact_source(tmp_path):
    broken = '# 고장\n\n<Badge label="열림">\n\n{window.__unsafe = 10}\n'
    project, path = note(tmp_path, broken)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.wait("document.querySelector('.wk-mdx-error')?.offsetWidth")
        mode(page, "block")
        click(page, '.wk-stage .wk-mdx-opaque')
        box = find(SOURCE + '[data-mono]')
        assert page.evaluate(box + ".value") == broken
        page.evaluate(box + ".setSelectionRange(0,0)")
        page.page("Input.insertText", {"text": "설명\n\n"})
        mode(page, "read")
        saved(path, "설명\n\n" + broken)
        assert page.evaluate("window.__unsafe === undefined")


def test_multiline_inline_prop_and_shared_closing_line_are_each_one_window(tmp_path):
    prop = '문단 <Unseen label="시작\n\n# 속성의 일부\n\n끝" /> 나머지'
    shared = '<First>\n하나\n</First><Second>\n둘\n</Second>'
    source = '# 확인\n\n' + prop + '\n\n' + shared + '\n\n마무리\n'
    project, path = note(tmp_path, source)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        mode(page, "block")
        assert page.evaluate("""Array.from(document.querySelectorAll('.wk-stage .wk-mdx-opaque'),
            node => [+node.dataset.line, +node.dataset.end])""") == [[3, 7], [9, 13]]
        for line, expected in [(3, prop), (9, shared)]:
            click(page, f'.wk-stage .wk-mdx-opaque[data-line="{line}"]')
            assert page.evaluate(find(SOURCE) + ".value") == expected
            page.key("Escape", vk=27)
            page.settle()
        edit(page, 'p[data-line="15"]')
        select(page, '마무리')
        page.page("Input.insertText", {"text": "종료"})
        mode(page, "read")
        saved(path, source.replace("마무리", "종료"))


def test_recolor_only_part_of_nested_emphasis_and_reset(tmp_path):
    source = '# 색상\n\n일반 :color[**손목시계**](red) 문장\n'
    project, path = note(tmp_path, source)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        mode(page, "block")
        edit(page, "p")
        select(page, '목시')
        for color in ('blue', 'clear'):
            click(page, '[data-key="wk-tool color"]')
            click(page, f'[data-key="wk-color-{color}"]')
            assert page.evaluate("String(getSelection())") == '목시'
            assert page.evaluate(find(RICH + ' strong') + '.textContent') == '손목시계'
            assert page.evaluate(f"Array.from({find(RICH)}.querySelectorAll('.md-color-red'), n=>n.textContent)") == ['손', '계']
            if color == 'blue':
                assert page.evaluate(find(RICH + ' .md-color-blue') + '.textContent') == '목시'
        mode(page, "read")
        saved(path, source.replace(':color[**손목시계**](red)', '**:color[손](red)목시:color[계](red)**'))


def test_color_for_next_korean_character_is_not_saved_until_typing(tmp_path):
    source = '# 입력\n\n작업\n'
    project, path = note(tmp_path, source)
    with opened(project, "wiki/drafts/memo.mdx") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-scroll h1[data-line]')?.offsetWidth")
        mode(page, "block")
        edit(page, "p")
        select(page, '작업', collapse=True)
        click(page, '[data-key="wk-tool color"]')
        click(page, '[data-key=wk-color-green]')
        assert page.evaluate(find(SOURCE) + ".value") == "작업"
        for syllable in ("ㅈ", "주", "중"):
            page.page("Input.imeSetComposition", {"text": syllable, "selectionStart": 1, "selectionEnd": 1})
        page.page("Input.insertText", {"text": "중"})
        page.wait(find(RICH + " .md-color-green") + "?.textContent === '중'")
        click(page, '[data-key="wk-tool color"]')
        click(page, '[data-key=wk-color-clear]')
        page.page("Input.insertText", {"text": "입니다"})
        mode(page, "read")
        saved(path, source.replace('작업', '작업:color[중](green)입니다'))
