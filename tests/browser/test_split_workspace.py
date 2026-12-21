"""Verify the visible editors and layout, including the transition to a narrow window."""
import pytest

from askdb import chats
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_split_drafts_and_resize(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    other = store.create("chat", None, "두 번째", mode="plain")["id"]
    cid = store.create("chat", None, "첫 번째", mode="plain")["id"]
    store.append(cid, {"id": "e123", "text": "보고 내용", "question": "요약해 줘"})
    fields = "[...document.querySelectorAll('.dk-chat textarea[aria-label=질문]')].filter(e => e.offsetWidth)"
    with opened(project, "ask/" + cid) as page:
        page.size(1536, 900)
        page.wait("document.querySelector('.entry .evidence-acts')?.offsetWidth")
        row = f"""document.querySelector('.ex-row[data-id="{other}"]')"""
        page.wait(row)
        page.evaluate(row + ".click()")
        page.wait("document.querySelectorAll('.tb').length === 2")
        page.evaluate("""document.dispatchEvent(new KeyboardEvent('keydown',
                        {ctrlKey:true,code:'Backslash',bubbles:true}))""")
        page.wait(fields + ".length === 2")
        page.evaluate(fields + """.forEach((field, i) => {
            field.value = ['왼쪽', '오른쪽'][i];
            field.dispatchEvent(new Event('input', {bubbles:true}));
        })""")
        seam = "document.querySelector('.dk-seam')"
        before = page.evaluate(seam + ".getAttribute('aria-valuenow')")
        page.evaluate(seam + ".dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight'}))")
        assert page.evaluate(seam + ".getAttribute('aria-valuenow')") != before
        page.size(390, 810, touch=True)
        page.wait(fields + ".length === 1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.size(1536, 900)
        page.wait(fields + ".length === 2")
        assert page.evaluate(fields + ".map(e=>e.value)") == ["왼쪽", "오른쪽"]
        page.wait("document.querySelector('.entry .evidence-acts')?.offsetWidth")
        assert page.evaluate("[...document.querySelectorAll('.evidence-acts')].every(e=>e.scrollWidth<=e.clientWidth+1)")
