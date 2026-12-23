"""Old review links remain safe, no definition check interrupts a sync or appears in settings."""
import pytest

from askdb.config import Project
from doc_workspace import opened
from test_custom_width_browser import change
from test_rich_wiki_browser import click, find

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("pixels", [1410, 384])
def test_automatic_definitions_and_advanced_tools(tmp_path, pixels):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "review") as page:
        page.size(pixels, 926, touch=pixels < 600)
        search = "[data-key=settings-search]"
        page.wait(find(search) + "?.offsetWidth")
        assert not page.evaluate("document.querySelector('[data-tool=review], [data-key=pn-review], #v-review') !== null")
        assert "정의 검수" not in page.evaluate("document.body.innerText")
        change(page, search, "기준")
        assert "일치하는 설정이 없습니다" in page.evaluate("document.body.innerText")
        change(page, search, "고급 도구")
        page.wait(find('[data-tool=sql]') + "?.offsetWidth")
        change(page, search, "고급 기능")
        click(page, "[data-key=advanced]")
        change(page, search, "고급 도구")
        assert "일치하는 설정이 없습니다" in page.evaluate("document.body.innerText")
        change(page, search, "고급 기능")
        click(page, "[data-key=advanced]")
        change(page, search, "고급 도구")
        page.wait(find('[data-tool=sql]') + "?.offsetWidth")
        if page.evaluate("!!document.querySelector('[data-tool=evals]')"):
            click(page, "[data-tool=evals]")
            page.wait("document.querySelector('#v-evals h1')?.offsetWidth")
            assert page.evaluate("document.querySelector('#v-evals h1').textContent") == "답변 평가"
            assert not page.evaluate("!!document.querySelector('[data-key=ev-seg-review]')")
