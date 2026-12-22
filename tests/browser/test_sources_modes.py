"""Exercise the compact and detailed source views in Chromium against a disposable local project."""
import io
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402


@pytest.fixture(scope="module")
def sources_server(tmp_path_factory):
    from askdb import sources, uploads
    from askdb.config import Project

    base = tmp_path_factory.mktemp("source-modes")
    root, config = base / "projects", base / "config"
    project = Project(root / "shop")
    project.init()
    folder = base / "documents"
    folder.mkdir()
    (folder / "memo.md").write_text("# 회의 자료\n\n이번 달 일정\n", encoding="utf-8")
    project.save({"sources": [{"type": "folder", "name": "회의자료", "path": str(folder)}]})
    bundle = sources.add(project, "", "reports", kind="files")
    for name, data in [("sales.csv", b"day,amount\n2026-01-01,5\n"), ("broken.docx", b"PK\x03\x04 not a document")]:
        uploads.store(project, bundle, name, io.BytesIO(data), len(data))
    subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root), "--no-pull", "--quick"],
                   check=True, capture_output=True, env={**os.environ, "ASKDB_CONFIG_DIR": str(config)})

    # Only local files were synced. Register a site without verification, crawling or a live request.
    data = project.load()
    data["sources"].append({"type": "site", "name": "catalog", "url": "https://catalog.invalid/docs/",
                            "dir": "catalog", "network": "public", "max_pages": 20,
                            "live": True, "live_agreed": "2026-01-01T00:00:00"})
    project.save(data)
    server, url = note_server.start(root, config, base / "fake.log")
    try:
        yield url.split("#")[0] + "#/shop/sources"
    finally:
        server.terminate()
        server.wait(10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as play:
        try:
            client = play.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        yield client
        client.close()


def assert_fits(page):
    assert page.evaluate("""() => {
      const view = document.querySelector("#v-sources");
      return document.documentElement.scrollWidth <= innerWidth + 1 && view.scrollWidth <= view.clientWidth + 1 &&
        view.querySelector(".scroll").scrollWidth <= view.querySelector(".scroll").clientWidth + 1 &&
        [...view.querySelectorAll('[data-source]')].every(row => row.scrollWidth <= row.clientWidth + 1);
    }""")


@pytest.mark.parametrize("width", [1366, 375])
def test_source_modes_keep_counts_errors_and_actions(browser, sources_server, width):
    page = browser.new_page(viewport={"width": width, "height": 780}, has_touch=width < 768, is_mobile=width < 768)
    page.set_default_timeout(8000)
    errors, blocked, reads = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        url = urlsplit(route.request.url)
        if url.netloc == urlsplit(sources_server).netloc and url.path.endswith("/catalog/live-check"):
            reads.append(url.path)
            route.fulfill(json={"ok": True, "title": "자료실", "chars": 711})
            return
        if url.netloc != urlsplit(sources_server).netloc or url.path.endswith(("/live-check", "/search-check", "/sync")):
            blocked.append(url.path)
            route.abort()
        else:
            route.continue_()

    page.route("**/*", local_only)
    try:
        page.goto(sources_server)
        view = page.locator("#v-sources")

        def control(key):
            # The category pane moves outside #v-sources on a desktop.
            parent = page if key == "src-search" else view
            return parent.locator(f'[data-key="{key}"]')

        reports = view.locator('[data-source="reports"]')
        site = view.locator('[data-source="catalog"]')
        documents = view.locator('[data-source="회의자료"]')
        site.wait_for()
        sync_api.expect(reports).to_contain_text(re.compile(r"파일\s*2개"), use_inner_text=True)
        sync_api.expect(reports).to_contain_text(re.compile(r"실패\s*1"), use_inner_text=True)
        for key in ("sync", "add-source", "sync-select", "src-search", "src-simple", "src-detailed"):
            assert control(key).is_visible(), key
        for key in ("live-check-catalog", "render-catalog", "sync-options"):
            assert not control(key).is_visible(), key
        assert_fits(page)

        control("add-source").click()
        page.locator("[data-key=add-kind-folder]").wait_for()
        page.keyboard.press("Escape")
        control("sync-select").click()
        start = page.locator("[data-key=sync-select-start]")
        assert start.is_disabled()
        page.get_by_role("checkbox", name="회의자료", exact=True).check()
        assert start.is_enabled()
        page.keyboard.press("Escape")

        search = control("src-search")
        search.fill("회의자료")
        assert documents.is_visible() and not reports.is_visible() and not site.is_visible()
        search.fill("")
        toggle = control("src-details-catalog")
        toggle.click()
        assert control("live-check-catalog").is_visible() and control("render-catalog").is_visible()
        assert not control("sync-options").is_visible()
        assert_fits(page)
        control("live-check-catalog").click()
        sync_api.expect(control("live-result-catalog")).to_contain_text("711자")
        toggle.click()
        assert not control("live-check-catalog").is_visible() and not control("render-catalog").is_visible()

        control("src-detailed").click()
        for key in ("live-check-catalog", "render-catalog", "sync-options", "files-add-reports", "files-reports"):
            sync_api.expect(control(key)).to_be_visible()
        sync_api.expect(control("live-result-catalog")).to_contain_text("711자", timeout=1500)
        assert len(reads) == 1
        control("sync-options").click()
        assert control("no-pull").is_visible() and control("full-build").is_visible()
        control("no-pull").check()
        control("full-build").check()
        control("sync-options").click()
        assert_fits(page)
        control("src-simple").click()
        assert not control("sync-options").is_visible() and not control("live-check-catalog").is_visible()
        assert reports.is_visible() and site.is_visible() and documents.is_visible()
        assert_fits(page)
        control("src-detailed").click()
        control("sync-options").click()
        assert not control("no-pull").is_checked() and not control("full-build").is_checked()
        assert not blocked and not errors
    finally:
        page.close()
