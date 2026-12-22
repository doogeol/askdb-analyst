"""Every template is reachable, a chat default survives a fresh page, and a note keeps its own selection."""
import json
from urllib.parse import quote

import pytest

from askdb import chats, writing_styles, wiki_fs
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def click(page, key):
    selector = f"document.querySelector('[data-key={key}]')"
    page.wait(selector + "?.offsetWidth")
    page.evaluate(selector + ".click()")


def test_every_template_and_remembered_choice(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "양식", mode="plain")["id"]
    for n, model in enumerate(writing_styles.BUILTIN.values()):
        text = "\n\n".join("## " + word + "\n\n내용" for word in model["sections"]) or "일반 글"
        entry = {"id": f"e{n}", "text": text, "question": model["name"], **writing_styles.annotated(model, text)}
        store.append(cid, entry)
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.entry .writing-used').length === 15")
        click(page, "writing-open")
        page.wait("document.querySelector('#dlg select[name=writing]')")
        assert page.evaluate("document.querySelector('#dlg select[name=writing]').length") == 16
        for model in writing_styles.BUILTIN.values():
            page.evaluate(f"""(() => {{
              const el = document.querySelector('#dlg select[name=writing]');
              el.value = {json.dumps(model["id"])};
              el.dispatchEvent(new Event('change'));
            }})()""")
            preview = page.evaluate("Array.from(document.querySelectorAll('#dlg .writing-outline li strong'), n => n.textContent)")
            assert len(preview) == len(model["sections"])
            assert all(label.endswith(s) for label, s in zip(preview, model["sections"]))
            assert page.evaluate("document.querySelector('#dlg .writing-outline-head span').textContent") == "." + model["export"]
        page.evaluate("document.querySelector('#dlg select[name=writing]').value='paper'")
        page.evaluate("document.querySelector('#dlg select[name=writing]').dispatchEvent(new Event('change'))")
        click(page, "writing-apply")
        page.wait("document.querySelector('[data-key=writing-open]').textContent === '논문'")
        page.size(390, 810, touch=True)
        page.dark(True)
        page.evaluate("location.reload()")
        page.wait("document.querySelector('[data-key=writing-open]')?.textContent === '논문'")
        page.settle()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert writing_styles.resolve(project, cid)["id"] == "paper"


def test_wiki_chosen_default_and_copy(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    path = wiki_fs.new_note(project, "", "메모")
    with opened(project, "wiki/" + quote(path)) as page:
        click(page, "wk-writing-open")
        page.wait("document.querySelector('#dlg select[name=writing]')")
        page.evaluate("document.querySelector('#dlg details').open = true")
        page.evaluate("document.querySelector('#dlg input[name=name]').value = '나의 순서'")
        page.evaluate("document.querySelector('#dlg textarea').value = '질문\\n검토\\n결과'")
        click(page, "writing-save")
        page.wait("document.querySelector('#dlg select[name=writing]').value.startsWith('custom-')")
        click(page, "writing-apply")
        page.wait("document.querySelector('[data-key=wk-writing-open]').textContent === '나의 순서'")
        assert writing_styles.resolve(project, path=path)["name"] == "나의 순서"
