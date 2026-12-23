"""The same constrained color marks are readable in MD and MDX. Code and other colors stay literal."""
import pytest

from askdb import wiki
from askdb.config import Project
from doc_workspace import opened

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
