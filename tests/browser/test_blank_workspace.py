"""The first wiki actions work without a warehouse or a connected AI."""
import pytest

from askdb import location
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import click, find

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [390, 1366])
def test_folder_before_first_note(tmp_path, width):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "wiki") as page:
        page.size(width, 780, touch=width < 500)
        page.wait(f"{find('.wk-pad [data-key=wk-build]')}?.offsetWidth")
        assert page.evaluate("""['wk-new-note', 'wk-new-folder'].every(key => {
          const el = document.querySelector('.wk-pad [data-key=' + key + ']');
          const rect = el?.getBoundingClientRect();
          return rect && rect.height >= 56 && rect.width > 115 && rect.left >= 0 &&
                 rect.right <= innerWidth && rect.bottom <= innerHeight;
        })""")
        click(page, ".wk-pad [data-key=wk-new-folder]")
        click(page, "#wt-name")
        page.page("Input.insertText", {"text": "Specs"})
        click(page, "#dlg [data-key=wt-ok]")
        page.wait("document.querySelector('.wk-page .empty h2')?.innerText.includes('Specs')")
        click(page, ".wk-page [data-key=wk-empty-new]")
        assert page.evaluate("document.querySelector('#wt-where').value") == "Specs"
        click(page, "#wt-title")
        page.page("Input.insertText", {"text": "Boot"})
        click(page, "#dlg [data-key=wt-ok]")
        page.wait("location.hash.includes('Specs/') && !document.querySelector('#dlg').open")
        assert list((project.wiki / "Specs").glob("*.md"))


def test_change_storage_in_empty_project(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    place = location.Place(project.root.parent, "saved", "ok")
    with opened(project, "sources", place=place) as page:
        page.wait("document.querySelector('.src-start')?.offsetWidth")
        assert page.evaluate("document.querySelector('[data-key=dl-change]')?.offsetWidth")
        click(page, ".src-start [data-key=dl-change]")
        click(page, "#dlg [data-key=dl-move]")
        page.wait("document.querySelector('#dlg [data-key=dl-next]')?.offsetWidth")
        page.key("Escape", vk=27)
        page.wait("!document.querySelector('#dlg').open")
        click(page, ".src-start [data-key=dl-change]")
        click(page, "#dlg [data-key=dl-use]")
        page.wait("document.querySelector('#dlg .dl-inline input:not([readonly])')?.offsetWidth")
        assert project.root.is_dir()


def test_first_run_does_not_create_at_default_with_other_selected(tmp_path, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    place = location.prepare(location.resolve(None, False))
    project = Project(place.path / "p")
    with opened(project, "sources", place=place) as page:
        click(page, '.dl-first [value="other"]')
        assert page.evaluate("document.querySelector('[data-key=welcome-start]').disabled")
        click(page, '.dl-first [value="default"]')
        click(page, ".dl-first button[type=submit]")
        page.wait("document.querySelector('#v-welcome [data-key=dl-change]')?.offsetWidth")
        assert not page.evaluate("document.querySelector('[data-key=welcome-start]').disabled")
        assert not location.projects(place.path)


def test_launcher_selects_storage_and_next_launch_uses_it(tmp_path, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    place = location.prepare(location.resolve(None, False))
    wanted = tmp_path / "New 폴더"
    project = Project(wanted / "p")
    with opened(project, "", place=place, fragment="change-storage") as page:
        page.wait("document.querySelector('#dlg[open] .dl-inline input')?.offsetWidth")
        assert page.evaluate("location.hash") == ""
        click(page, "#dlg .dl-inline input")
        page.evaluate("document.querySelector('#dlg .dl-inline input').select()")
        page.page("Input.insertText", {"text": str(wanted)})
        click(page, "#dlg .dl-inline button")
        page.wait("document.querySelector('#dlg button[type=submit]:enabled')")
        click(page, "#dlg button[type=submit]")
        page.wait("document.querySelector('#dlg .dl-restart')")
    next_place = location.resolve(None, False)
    assert next_place.path == wanted.resolve()
    assert not location.projects(place.path)
    with opened(project, "", place=next_place) as page:
        page.wait("document.querySelector('#v-welcome [data-key=dl-change]')?.offsetWidth")
        click(page, "#project-name")
        page.evaluate("document.querySelector('#project-name').select()")
        page.page("Input.insertText", {"text": "p"})
        click(page, "[data-key=welcome-start]")
        page.wait("document.querySelector('.src-start')?.offsetWidth")
        assert (project.root / "project.yaml").exists()
        assert not location.projects(place.path)


def test_first_note_without_sources_or_folders(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "wiki") as page:
        click(page, ".wk-pad [data-key=wk-new-note]")
        click(page, "#wt-title")
        page.page("Input.insertText", {"text": "Guide"})
        click(page, "#dlg [data-key=wt-ok]")
        page.wait("location.hash.includes('Guide') && !document.querySelector('#dlg').open")
        assert list(project.wiki.rglob("Guide.md"))
        # The old page's heading is still visible while reload begins.
        page.evaluate("document.documentElement.dataset.beforeReload = '1'")
        page.page("Page.reload")
        page.wait("!document.documentElement.dataset.beforeReload && document.querySelector('.wk-page .wk-prose')?.offsetWidth")
        assert "Guide" in page.evaluate("document.querySelector('.wk-page .wk-head').innerText")
