"""The same constrained color marks are readable in MD and MDX. Code and other colors stay literal."""
import pytest

from askdb import wiki
from askdb.config import Project
from doc_workspace import opened
from test_long_tables_browser import chat, note
from test_rich_wiki_browser import RICH, edit, find, mode

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("ext", ["md", "mdx"])
def test_color_is_inline_formatted_text_not_a_link(tmp_path, ext):
    p = Project(tmp_path / "ws/p")
    p.init()
    note = p.wiki / "drafts" / ("colors." + ext)
    note.parent.mkdir(parents=True, exist_ok=True)
    source = """# 글자색

앞:color[**중요**](red) 뒤 :color[검토](blue) :color[상태](green)

| 항목 | 표시 |
|---|---|
| 장치 | :color[보류](orange) |

:color[일정](purple)과 :color[참고](gray) / :color[원문](unknown) / `:color[코드](red)`
"""
    note.write_text(wiki.dump_front({"title": "글자색"}) + source, encoding="utf-8")
    with opened(p, "wiki/drafts/" + note.name) as page:
        page.wait("document.querySelector('.wk-read-body')?.innerText.includes('보류')")
        page.settle()
        assert page.evaluate("""Array.from(document.querySelectorAll('.wk-read-body .md-color'),
            node => node.textContent)""") == ["중요", "검토", "상태", "보류", "일정", "참고"]
        assert page.evaluate("!!document.querySelector('.wk-read-body .md-color-red strong')")
        assert page.evaluate("!document.querySelector('.wk-read-body a.md-link')")
        assert page.evaluate("document.querySelector('.wk-read-body').innerText.includes(':color[원문](unknown)')")
        assert page.evaluate("document.querySelector('.wk-read-body code')?.textContent.includes(':color[코드](red)')")
        for dark in (False, True):
            page.dark(dark)
            page.settle()
            assert page.evaluate("""new Set(Array.from(document.querySelectorAll('.wk-read-body .md-color'),
              node => getComputedStyle(node).color)).size""") == 6


def test_auto_emphasis_keeps_chat_and_wiki_prose_and_authored_color(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    prose = "펌웨어 업데이트는 장치 연결을 확인합니다. 회신 기한은 12월 24일입니다."
    source = prose + "\n\n진척률 :color[12.5%](red)"
    note(project, source)

    def check_red(page, scope):
        red = find(scope + " .md-color-red")
        page.wait(red + "?.offsetWidth")
        assert page.evaluate(red + ".textContent") == "12.5%"
        assert page.evaluate(red + ".querySelector('.kw-auto') === null")
        color = page.evaluate(f"getComputedStyle({red}).color")
        assert color != page.evaluate(f"getComputedStyle({red}.parentElement).color")
        return color

    def check_prose(page, scope):
        paragraph = find(scope + " p")
        page.wait(paragraph + "?.offsetWidth")
        colors = {}
        for dark in (False, True):
            page.dark(dark)
            page.settle()
            assert page.evaluate(paragraph + ".textContent") == prose
            assert page.evaluate(paragraph + ".querySelectorAll('.kw-auto').length") >= 2
            ratio = page.evaluate(f"""(() => {{
                const style = getComputedStyle({paragraph});
                return parseFloat(style.lineHeight) / parseFloat(style.fontSize);
            }})()""")
            assert ratio >= 1.85
            colors[dark] = check_red(page, scope)
        return colors

    with chat(project, text=source) as page:
        page.size(1660, 960)
        colors = check_prose(page, ".thread .answer .md")
        page.evaluate("location.hash='#/p/wiki/drafts/memo.md'")
        assert check_prose(page, ".wk-read-body .md") == colors
        mode(page, "block")
        edit(page, "p:has(.md-color-red)")
        assert check_red(page, RICH) == colors[True]
