"""Opt-in representative project, kept outside the normal browser smoke run.

ASKDB_PERF=1 pytest -m browser tests/browser/test_navigation_budget.py
Set TMPDIR to a volume with space for the synthetic workspace and the warehouse.
"""
import os
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.browser, pytest.mark.skipif(os.getenv("ASKDB_PERF") != "1", reason="large synthetic project")]
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))
import make_showcase  # noqa: E402
import note_server  # noqa: E402

PROBE = """async view => {
    performance.clearResourceTimings();
    const start = performance.now();
    document.querySelector('#tabs a[data-view=' + view + ']').click();
    while (document.documentElement.dataset.view !== view) {
      if (performance.now() - start > 4000) throw new Error('Navigation timeout');
      await new Promise(r => setTimeout(r, 5));
    }
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const paint = performance.now() - start;
    await new Promise(r => setTimeout(r, 650));
    const calls = performance.getEntriesByType('resource');
    return {paint, calls:calls.length, bytes:calls.reduce((t, r) => t + r.encodedBodySize, 0),
      elements:document.getElementsByTagName('*').length,
      overflow:document.documentElement.scrollWidth - innerWidth,
      wiki:calls.filter(r => r.name.includes('/wiki?')).map(r => [r.encodedBodySize, r.responseEnd - start])};
}"""


def test_navigation_at_scale(tmp_path, monkeypatch):
    from askdb.chats import ChatStore
    from askdb.config import Project

    root = tmp_path / "projects"
    config = tmp_path / "test-config"
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(config))
    project = Project(root / "shop")
    project.init()
    note_server.make_wiki(project, notes=2400)
    store = ChatStore(project)
    for number in range(300):
        cid = store.create("chat", None, f"매출 비교 {number}")["id"]
    store.append(cid, make_showcase.entry("매출을 비교해 줘", "집계 결과입니다.", sql="SELECT 1",
                 result={"columns": ["번호", "합계"], "rows": [[n, 20*n] for n in range(10000)], "truncated": False}))
    source = tmp_path / "input"
    for n in range(20000):
        folder = source / f"자료 {n % 50}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{n}.txt").write_text(f"품목 {n} 물품 현황", encoding="utf-8")
    project.save({"sources": [{"name": "shop", "path": str(source), "type": "folder"}]})
    subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root), "--no-pull", "--quick"],
                   check=True, capture_output=True)
    proc, url = note_server.start(root, config, tmp_path / "fixture.log")
    try:
        with sync_api.sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.goto(url.split("#")[0] + "#/shop/ask/" + cid)
            page.wait_for_selector("#question")
            page.wait_for_timeout(1100)
            runs = {view: [] for view in ("wiki", "sources", "dash", "settings", "ask")}
            for _ in range(3):
                for view, samples in runs.items():
                    sample = page.evaluate(PROBE, view)
                    print(view, sample)
                    assert sample["overflow"] <= 1
                    samples.append(sample)
            for view, samples in runs.items():
                assert statistics.median(sample["paint"] for sample in samples) < 150, view
            repeats = [row for sample in runs["wiki"][1:] for row in sample["wiki"]]
            assert repeats and max(row[0] for row in repeats) < 8192
            assert statistics.median(row[1] for row in repeats) < 300
            browser.close()
    finally:
        proc.terminate()
        proc.wait(15)
