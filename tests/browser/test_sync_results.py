"""A background publish and a full rebuild have different result fields."""
import pytest

from askdb import model, sources, web
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("changed", [False, True])
def test_show_publish_after_sync(tmp_path, monkeypatch, changed):
    project = Project(tmp_path / "ws/p")
    project.init()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "data.md").write_text("문서", encoding="utf-8")
    sources.add(project, str(docs), "docs")
    model.sync(project, pull=False)
    hub = web.Hub(sync=web.new_sync_state(running=True, auto=True, kind="publish", started_at=web.stamp()))
    monkeypatch.setattr(web, "Hub", lambda: hub)
    with opened(project, "sources") as page:
        page.wait("document.querySelector('[data-key=sync-stop]')?.offsetWidth")
        result = model.sync(project, publish=True)
        assert result["published"] == [] and "problems" not in result
        if changed:
            result.update(published=["repo"], documents=3, skipped=[{"path": "excluded"}], needs_full=["repo"])
        hub.sync.update(running=False, result=result)
        page.wait("document.body.innerText.includes('length') || document.querySelector('[data-key=sync-detail]')?.offsetWidth")
        assert "reading 'length'" not in page.evaluate("document.body.innerText")
        assert page.evaluate("document.querySelector('[data-key=sync-detail]')?.offsetWidth")
        assert not page.evaluate("document.querySelector('[data-key=sync-stop]')?.offsetWidth")
        panel = page.evaluate("document.querySelector('[data-key=sync-published]').innerText")
        if changed:
            assert "저장소 1개 반영 · 문서 3개" in panel
            assert "건너뛴 항목 1개" in panel and "지금 동기화" in panel
        else:
            assert "새로 반영한 저장소가 없습니다." in panel
