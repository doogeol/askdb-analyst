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
        search = control("src-search")
        # Use the search before the queued dialog close event can restore focus a second time.
        search.evaluate("""input => new Promise(done => {
          const dialog = document.querySelector("#dlg");
          dialog.addEventListener("close", () => done(), { once: true });
          dialog.close();
          input.focus();
        })""")
        sync_api.expect(search).to_be_focused(timeout=1000)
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
        control("sync-select").click()
        sync_api.expect(page.get_by_text("원격 자료는 새로 받지 않고 저장된 사본을 읽습니다.")).to_be_visible()
        sync_api.expect(page.get_by_text("전체 다시 만들기는 다음 전체 동기화에 적용됩니다.")).to_be_visible()
        page.keyboard.press("Escape")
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


@pytest.mark.parametrize("width", [1366, 375])
def test_selected_sync_keeps_previous_source_time(browser, tmp_path, width):
    """After reopening the app an unselected source must not get the new warehouse timestamp."""
    from askdb import model, sources
    from askdb.config import Project

    root = tmp_path / "projects"
    project = Project(root / "shop")
    project.init()
    for name in ("chosen", "other"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "memo.md").write_text("공지", encoding="utf-8")
        sources.add(project, str(folder), name=name)
    model.sync(project, pull=False)
    (tmp_path / "other").rename(tmp_path / "offline")
    model.sync(project, pull=False, only=["chosen"])
    server, url = note_server.start(root, tmp_path / "config", tmp_path / "server.log")
    page = browser.new_page(viewport={"width": width, "height": 780}, has_touch=width < 768, is_mobile=width < 768)
    try:
        page.goto(url.split("#")[0] + "#/shop/sources")
        view = page.locator("#v-sources")
        other = view.locator('[data-source="other"]')
        view.locator('[data-key="src-detailed"]').click(timeout=8000)
        sync_api.expect(other).to_contain_text("이번 동기화 제외")
        assert not other.locator(".src-time").is_visible()
        assert view.locator('[data-source="chosen"] .src-time').is_visible()
        sync_api.expect(view.locator(".syncline")).to_contain_text("선택 동기화")
        sync_api.expect(view.locator(".syncline")).to_contain_text("제외 1개")
        assert_fits(page)
    finally:
        page.close()
        server.terminate()
        server.wait(10)


def test_progress_shows_all_active_sources_and_only_selected_total(browser, sources_server):
    """Reload during parallel reads when the earlier pull events have aged out of the history."""
    from datetime import datetime

    page = browser.new_page(viewport={"width": 1366, "height": 780})
    phase = {"stage": "load", "source": "catalog", "done": 2, "total": 4, "parallel": ["reports", "catalog"]}
    start = datetime.now().isoformat(timespec="seconds")

    def running(route):
        response = route.fetch()
        data = response.json()
        data["busy"] = "sync"
        for source in data["sources"]:
            source["pending"] = None  # pinned by this run
        data["sync"].update(running=True, started_at=start, events=[phase], selected_sources=["reports", "catalog"])
        route.fulfill(response=response, json=data)

    page.route("**/api/projects/shop", running)
    try:
        page.goto(sources_server)
        view = page.locator("#v-sources")
        sync_api.expect(view.locator(".sync-running .title")).to_contain_text("자료 2개 동시")
        sync_api.expect(view.locator('[data-source="회의자료"] .src-state')).to_contain_text("이번 동기화 제외")
        assert view.locator(".src-state").get_by_text("받는 중").count() == 2
        # A partial response must not replace the active run or stop the next poll.
        for pattern, partial in [
            ("**/api/projects/shop", {"id": "shop", "busy": "sync", "sync": {"running": True, "events": []},
                                      "warehouse": {"exists": True}}),
            ("**/api/projects/shop/chats?*", None),
        ]:
            page.route(pattern, lambda route: route.fulfill(json=partial) if partial is not None
                       else route.fulfill(body="{", content_type="application/json"), times=1)
            sync_api.expect(page.locator("#banner")).to_contain_text("상태를 모두 받지 못했습니다")
            sync_api.expect(view.locator(".sync-running .title")).to_contain_text("자료 2개 동시")
            sync_api.expect(view.locator('[data-key="sync-stop"]')).to_be_enabled()
            sync_api.expect(page.locator("#banner")).to_be_hidden()
        del phase["parallel"]  # same event source, but the other reader has finished
        sync_api.expect(view.locator(".sync-running progress")).to_have_attribute("value", "62.5")
        assert view.locator(".src-state").get_by_text("받는 중").count() == 1
        assert_fits(page)
    finally:
        page.close()


@pytest.mark.parametrize(("kind", "result", "expected"), [
    ("publish", {"published": ["shop"], "documents": 4, "skipped": [], "needs_full": ["shop"]},
     ["저장소 1개 반영", "문서 4개", "전체 동기화 필요", "shop"]),
    ("publish", {"published": [], "documents": 0, "skipped": [], "needs_full": []},
     ["저장소 변경 없음"]),
    ("sync", {"tables": 1, "docs": 508, "selected_sources": ["회의자료"]},
     ["동기화한 자료 회의자료", "표 1", "문서 508"]),
])
def test_completed_sync_uses_available_counts(browser, sources_server, kind, result, expected):
    """The poll can finish a repository publish (not a warehouse build) or a sparse sync result."""
    from datetime import datetime

    page = browser.new_page(viewport={"width": 1366, "height": 780})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    started = datetime.now().isoformat(timespec="seconds")
    running = True

    def project(route):
        response = route.fetch()
        data = response.json()
        data["busy"] = "sync" if running else None
        data["sync"].update(running=running, started_at=started, kind=kind, auto=kind == "publish",
                            events=[{"stage": "model" if running else "done"}],
                            result=None if running else result)
        route.fulfill(response=response, json=data)

    page.route("**/api/projects/shop", project)
    try:
        page.goto(sources_server)
        view = page.locator("#v-sources")
        sync_api.expect(view.locator(".sync-running")).to_be_visible()
        if kind == "sync":
            page.route("**/api/status", lambda route: route.fulfill(body="{", content_type="application/json"), times=1)
        running = False
        page.wait_for_selector("#banner .message:visible, #v-sources .card.sync:not(.sync-running)", timeout=8000)
        sync_api.expect(page.locator("#banner")).not_to_contain_text("Cannot read properties")
        card = view.locator(".card.sync:not(.sync-running)")
        for text in expected:
            sync_api.expect(card).to_contain_text(text)
        sync_api.expect(card).not_to_contain_text(re.compile("undefined|NaN|—"))
        sync_api.expect(view.locator(".sync-running, [data-key=sync-stop]")).to_have_count(0)
        sync_api.expect(view.locator('[data-key="sync"]')).to_be_enabled()
        sync_api.expect(page.locator("#banner")).to_be_hidden(timeout=9000)
        assert not errors
    finally:
        page.close()
