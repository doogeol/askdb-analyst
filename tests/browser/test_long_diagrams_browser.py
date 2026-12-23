"""Long diagrams use the document scroll. Overview fits the entire drawing and keeps its place."""
import json

import pytest

from askdb import chats, wiki
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser
FLOW = "sequenceDiagram\n" + "\n".join(f"A->>B: 요청 {n}" for n in range(35))
BOX = "\n".join([*(f"s{n}: 단계 {n}" for n in range(12)), *(f"s{n} -> s{n+1}" for n in range(11))])
WAVE = json.dumps({"signal": [{"name": f"CH{n}", "wave": "01.0.1"} for n in range(34)]})
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="2200" viewBox="0 0 300 2200">'
       '<rect width="300" height="2200" fill="teal"/><text x="20" y="2180">끝</text></svg>')


def example(project, mode):
    raw = ("# 검토\n\n```mermaid\n" + FLOW + "\n```\n\n```diagram\n" + BOX
           + "\n```\n\n```svg\n" + SVG + "\n```\n\n```wave\n" + WAVE + "\n```\n\n마지막 줄")
    if mode == "chat":
        store = chats.ChatStore(project)
        cid = store.create("chat", None, "시각 자료", mode="plain")["id"]
        store.append(cid, {"id": "e123", "text": raw, "question": "검토", "svgs": [0]})
        return "ask/" + cid
    path = project.wiki / "drafts/long.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(wiki.dump_front({"title": "시각 자료"}) + raw, encoding="utf-8")
    return "wiki/drafts/long.md"


@pytest.mark.parametrize("mode", ["chat", "wiki"])
@pytest.mark.parametrize(("width", "height"), [(1360, 830), (390, 790)])
def test_long_diagram_has_no_inner_vertical_scroll(tmp_path, mode, width, height):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, example(project, mode)) as page:
        page.size(width, height, touch=width < 600)
        svg = ".preview-frame" if mode == "chat" else ".wk-svg-box"
        page.wait("document.querySelector('.wk-diagram-view img')?.naturalWidth")
        page.wait("document.querySelector('.bx-view .bx-lines')?.getAttribute('height') > 0")
        page.wait("document.querySelector('.wv-stage img')?.naturalWidth")
        page.wait(f"document.querySelector('{svg}')?.offsetHeight")
        page.settle(8)
        for selector in (".wk-diagram:not(.bx):not(.wv) .wk-diagram-view", ".bx-view", svg, ".wv-view"):
            view = f"document.querySelector('{selector}')"
            page.evaluate(view + ".scrollIntoView({block:'start'})")
            page.settle(5)
            visible, total = page.evaluate(f"[{view}.clientHeight,{view}.scrollHeight]")
            assert visible > height and total <= visible + 1, (selector, visible, total)
            if selector == svg and mode == "chat":
                assert page.evaluate(view + ".querySelector('iframe').getAttribute('sandbox')") == ""
            button = f"{view}.parentNode.querySelector('.drawing-open')"
            assert page.evaluate(button + "?.offsetWidth")
            page.evaluate(button + ".focus()")
            page.settle()
            before = page.evaluate(view + ".getBoundingClientRect().top")
            page.evaluate(button + ".click()")
            page.wait("document.querySelector('#dlg[open].drawing-dialog .drawing-sheet')?.offsetWidth")
            page.settle(4)
            assert page.evaluate("""(() => {
              const paper = document.querySelector('.drawing-sheet').getBoundingClientRect();
              const frame = document.querySelector('.drawing-space').getBoundingClientRect();
              return paper.height > 100 && paper.left >= frame.left - 1 && paper.right <= frame.right + 1
                && paper.top >= frame.top - 1 && paper.bottom <= frame.bottom + 1;
            })()""")
            page.key("Escape", "Escape", 27)
            page.wait("!document.querySelector('#dlg[open]')")
            page.settle()
            assert page.evaluate("document.activeElement === " + button)
            assert abs(page.evaluate(view + ".getBoundingClientRect().top") - before) <= 2
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
