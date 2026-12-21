"""Use the actual project UI and API to move a note between the two views."""
import pytest

from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_postit_roundtrip(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "calendar") as page:
        def click(selector):
            target = f"document.querySelector('{selector}')"
            page.wait(target + "?.offsetWidth")
            page.evaluate(target + ".click()")

        page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")
        click("[data-key=cal-year]")
        page.wait("document.querySelectorAll('.cal-month').length === 12")
        click("[data-key=cal-month]")
        page.wait("document.querySelector('.cal-cell')")
        click("[data-key=cal-sticky]")
        page.evaluate("document.querySelector('#dlg [name=title]').value = '메모 확인'")
        click("#dlg [data-paper=mint]")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.cal-item[data-paper=mint] strong')?.textContent === '메모 확인'")
        click("#tabs [data-view=stickies]")
        page.wait("document.querySelector('.sn-card[data-paper=mint]')")
        click(".sn-actions button")
        page.wait("document.querySelector('.sn-card[data-done]')")
        click(".sn-top button")
        page.wait("document.querySelector('.cal-item[data-done]')")
        click(".cal-item")
        page.evaluate("document.querySelector('#dlg [name=start]').value = ''")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.cal-empty') && !document.querySelector('.cal-item')")
        page.size(390, 820, touch=True)
        click("#tabs [data-view=stickies]")
        page.wait("document.querySelector('.sn-card .sn-top span')?.innerText === '날짜 없음'")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate("document.querySelectorAll('.sn-card').length") == 1
