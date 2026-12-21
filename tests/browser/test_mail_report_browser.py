"""View the actual saved mail report with charts and evidence, desktop and phone."""
import pytest

from askdb import chats, mail_report
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_mail_report_mobile_and_wide(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "메일 분석")["id"]
    text, fields = mail_report.report([dict(subject=f"보고 {n % 3}", sender=f"사람{n % 10} <p{n % 10}@example.test>",
                                           to="팀장", date=f"2026-10-{n % 28 + 1:02}") for n in range(200)])
    store.append(cid, {"id": "e123", "text": text, "question": "메일 분석", **fields})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.entry table').length >= 4")
        page.wait("document.querySelectorAll('.entry .sc-bar').length === 3")
        page.wait("document.querySelector('.entry .cite')")
        page.evaluate("document.querySelector('.entry .cite').click()")
        page.wait("document.querySelector('.cite-item .cite-body')?.offsetWidth")
        for width in [1300, 390]:
            page.size(width, 850, touch=width < 700)
            page.dark(width < 700)
            page.settle()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("!document.body.innerText.includes('@example.test')")
