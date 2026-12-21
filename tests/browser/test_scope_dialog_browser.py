"""질문 범위 dialog in a real browser. Skipped when Playwright or Chrome is missing; not part of the default run:
    pytest -m browser tests/browser
It starts its own server on a free port with a throw-away project (30 sources); nothing is logged in to."""
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")

SIZES = [(360, 500), (360, 700), (768, 700), (1024, 700), (1440, 500), (1920, 900)]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from askdb.config import Project
    root = tmp_path_factory.mktemp("ws")
    project = Project(root / "p")
    project.init()
    sources = []
    for i in range(30):
        folder = root / "p" / "files" / f"매우긴이름의_영업관리_분기별_실적_자료집_{i:02d}_최종_수정본_사본"
        folder.mkdir(parents=True)
        (folder / "a.md").write_text("# a\n", encoding="utf-8")
        sources.append({"name": folder.name, "type": "folder", "path": str(folder)})
    project.save({"sources": sources})
    sync = subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root), "--no-pull", "--quick"],
                          capture_output=True, text=True, encoding="utf-8", env=_env(tmp_path_factory))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "askdb", "web", "--no-open", "--port", str(port), str(root)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", env=_env(tmp_path_factory))
    line = ""
    for _ in range(100):
        line = proc.stdout.readline()
        if "token=" in line:
            break
    url = line.split("askdb 웹:")[1].strip()
    for _ in range(50):
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    yield url.replace("/?token", "/?token"), sync.returncode
    proc.terminate()
    proc.wait(10)


def _env(factory):
    import os
    return {**os.environ, "ASKDB_CONFIG_DIR": str(factory.mktemp("cfg"))}


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # no Chrome installed
            pytest.skip(f"no browser: {e}")
        yield b
        b.close()


def open_dialog(browser, url, size):
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(url + "#/p/ask")
    page.wait_for_selector(".scope-pick", state="visible", timeout=15000)
    page.click(".scope-pick")
    page.wait_for_selector("#dlg[open] .scope-list")
    # The bottom sheet starts 24px below its final position.
    page.locator("#dlg").evaluate("d => Promise.allSettled(d.getAnimations().map(a => a.finished))")
    return page


@pytest.mark.parametrize("size", SIZES)
def test_dialog_fits_and_the_list_scrolls(browser, server, size):
    url, _ = server
    page = open_dialog(browser, url, size)
    m = page.evaluate("""() => {
      const d = document.getElementById('dlg'), r = d.getBoundingClientRect(), f = d.querySelector('footer').getBoundingClientRect(),
            l = d.querySelector('.scope-list');
      const sc = [...d.querySelectorAll('*')].filter(e => /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 1);
      return {x: r.x, y: r.y, r: r.right, b: r.bottom, fb: f.bottom, fy: f.y, vw: innerWidth, vh: innerHeight,
              page: document.documentElement.scrollWidth > innerWidth, body: d.querySelector('.dlg-body').scrollWidth > d.querySelector('.dlg-body').clientWidth + 1,
              scrollers: sc.map(e => e.className), listH: l.getBoundingClientRect().height, canScroll: l.scrollHeight > l.clientHeight};
    }""")
    assert m["x"] >= 0 and m["y"] >= 0 and m["r"] <= m["vw"] and m["b"] <= m["vh"]
    assert m["fy"] >= 0 and m["fb"] <= m["vh"]
    assert not m["page"] and not m["body"]
    assert m["scrollers"] == ["scope-list"] and m["canScroll"]
    assert m["listH"] >= 130
    page.close()


def test_focus_stays_inside_and_keys_work(browser, server):
    url, _ = server
    page = open_dialog(browser, url, (1024, 700))
    for _ in range(12):
        page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('dlg').contains(document.activeElement)")
    page.focus(".scope-list input >> nth=1")
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement === document.querySelectorAll('.scope-list input')[2]")
    page.keyboard.press("Space")
    assert "선택 1개" in page.inner_text(".scope-count")
    page.keyboard.press("Escape")
    assert not page.evaluate("document.getElementById('dlg').open")
    page.close()
