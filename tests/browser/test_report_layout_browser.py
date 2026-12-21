"""Navigation stays keyboard accessible after progressive rendering on desktop and mobile."""
import pytest

from askdb import chats, report_layout
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_navigation_after_progressive_render(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "보고서")["id"]
    raw = "# 제목\n\n## 시작\n\n[ S1 ] [S2, S3]\n\n" + "상세 내용입니다.\n\n" * 5200
    raw += "#### 끝\n\n| 값 |\n|---|\n| 1 |\n\n```mermaid\nsequenceDiagram\nA->>B: 전달\n```\n"
    store.append(cid, {"id": "e123", "text": raw, "question": "조사", "research": "r0000000000",
                       "report_layout": report_layout.view(raw)})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.rs-outline button').length === 4")
        assert page.evaluate("document.querySelector('.rs-outline').textContent.includes('1.1 끝')")
        assert page.evaluate("document.querySelector('.rs-outline').textContent.includes('그림 목차')")
        assert page.evaluate("document.querySelector('.rs-cite').textContent") == "[2]"
        assert page.evaluate("getComputedStyle(document.querySelector('.rs-outline')).position") == "static"
        page.evaluate("document.querySelector('.rs-outline button').focus()")
        page.key("ArrowDown", "ArrowDown", 40)
        page.key("Enter", "Enter", 13)
        page.wait("document.activeElement?.textContent === '1.1 끝'")
        page.size(390, 800, touch=True)
        page.settle()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
