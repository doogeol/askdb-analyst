"""Bulk confirmation reports the outcome without offering to revert the batch."""
import pytest

from askdb import wiki, wiki_confirm
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import click, find

pytestmark = pytest.mark.browser


def test_confirm_results_without_batch_undo_even_after_reload(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    folder = wiki.folder_for(project, "term")
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(2):
        block = f"# 용어 {number}\n\n설명 {number}\n"
        meta = {"title": f"용어 {number}", "kind": "term", "status": "draft", "aliases": [],
                "updated": "2026-12-01", "built_from": f"k{number}", "auto_sha": wiki.block_sha(block),
                "sources": [{"source": "shop", "path": "a.md", "lines": "1-2", "sha256": "0" * 64}]}
        wiki.write_file(folder / f"term{number}.md", wiki_confirm.stamped(wiki.new_page_text(meta, block)))

    with opened(project, "wiki") as page:
        page.size(1500, 940)
        click(page, "[data-key=wk-confirm-open]")
        click(page, "[data-key=wk-confirm-submit]:not(:disabled)")
        page.wait(f"{find('#toasts')}.textContent.includes('확정 2개')")
        assert "되돌리기" not in page.evaluate(f"{find('#toasts')}.textContent")
        result = "[data-key=wk-confirm-result]"
        for refresh in (False, True):
            if refresh:
                page.evaluate("window.beforeReload = true; location.reload()")
                page.wait("!window.beforeReload && document.readyState === 'complete'")
            page.wait(f"{find(result)}?.offsetWidth")
            assert not page.evaluate(f"!!{find('[data-key=wk-confirm-undo]')}")
            assert "방금 확정한" not in page.evaluate(f"{find('[data-key=wk-confirm-box]')}.textContent")
            click(page, result)
            assert page.evaluate(f"{find('[data-key=wcf-result-line]')}.textContent") == "확정 2 · 건너뜀 0"
            click(page, "[data-key=wcf-result-close]")
