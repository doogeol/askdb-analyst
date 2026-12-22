"""The layout gate in a real browser (docs/design-layout-qa.md §8): the corpus of tables, text and box drawings is
drawn at three widths the way the chat draws it, the gate runs, and what a reader would see is measured. Skipped without
an installed Edge/Chrome/Chromium."""
import functools
import http.server
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from askdb import web, webrender

HERE = Path(__file__).parent
STATIC = Path(web.STATIC)
needs_browser = pytest.mark.usefixtures("drivable_browser")


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lqsite")
    (folder / "static").symlink_to(STATIC, target_is_directory=True)
    # The corpus must load with the module graph. A fetch after page load races the headless
    # browser's virtual clock, which can dump a blank page even before rendering starts.
    corpus = {name: (HERE / f"layoutqa_{name}.md").read_text("utf-8") for name in ("tables", "boxes", "mixed")}
    (folder / "corpus.js").write_text("export default " + json.dumps(corpus) + ";", encoding="utf-8")
    for name in ("layoutqa_harness.html", "layoutqa_harness.js"):
        shutil.copy(HERE / name, folder / name)
    class Quiet(http.server.SimpleHTTPRequestHandler):
        # Reuse connections for the stylesheets and modules before headless Chrome dumps the DOM.
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

    handler = functools.partial(Quiet, directory=str(folder))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", folder
    server.shutdown()


def run(site, corpus, width, dark=False):
    base, folder = site
    url = f"{base}/layoutqa_harness.html?c={corpus}&w={width}{'&dark=1' if dark else ''}"
    profile = folder / f"profile-{corpus}-{width}-{int(dark)}"
    done = subprocess.run([webrender.find().path, "--headless=new", "--disable-gpu", "--no-first-run",
                           f"--user-data-dir={profile}", "--disk-cache-size=1", "--virtual-time-budget=6000",
                           f"--window-size={width + 40},900", "--dump-dom", url],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    found = re.search(r'<pre id="qa">(.*?)</pre>', done.stdout, re.S)
    assert found, done.stderr[-400:] + done.stdout[-400:]
    return json.loads(found.group(1).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"'))


WIDTHS = (360, 720, 1100)


@needs_browser
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("corpus", ["tables", "mixed"])
def test_tables_and_text_pass_the_gate_at_every_width(site, corpus, width):
    seen = run(site, corpus, width)
    assert seen["res"] == []   # no clipped cell, no scroll without a hint, no arrow starting a line, no short code piece
    assert seen["tables"] and all(r and r["v"] == 1 and r["what"] == "table" for r in seen["tables"])
    assert all(r["state"] in ("pass", "fixed") for r in seen["tables"]), seen["tables"]
    assert len(seen["notes"]) >= len(seen["tables"])   # a quiet line for every table


def _win_known(width):
    """Known on the Windows runner only (Edge there, other faces): the gate reports one 'edge_through_node' at 720 and
    1100 px that it does not report with the Chrome/Edge on a Mac or Linux. Not yet reproduced off that runner; the
    release notes name it. Not strict: a runner that does not show it passes."""
    if sys.platform == "win32" and width in (720, 1100):
        return pytest.param(width, marks=pytest.mark.xfail(
            strict=False, reason="Windows Edge: one edge_through_node in the box-drawing corpus (font widths differ)"))
    return width


@needs_browser
@pytest.mark.parametrize("width", [_win_known(w) for w in WIDTHS])
def test_box_drawings_stay_inside_their_stage_with_a_note(site, width):
    seen = run(site, "boxes", width)
    assert seen["res"] == []   # every route point and label inside the stage, none over a box, a hint when it scrolls
    assert len(seen["figures"]) == 2 and all(r and r["v"] == 1 and r["what"] == "diagram" for r in seen["figures"])
    assert all(r["state"] in ("pass", "fixed", "unfixed") for r in seen["figures"])
    if width >= 720:   # room enough: nothing the gate cannot mend
        assert all(r["state"] != "unfixed" for r in seen["figures"]), seen["figures"]


@needs_browser
def test_a_long_row_is_turned_top_to_bottom_when_it_does_not_fit(site):
    narrow = run(site, "boxes", 360)
    wide = run(site, "boxes", 1100)
    assert any(f["rule"] == "flip" for f in narrow["figures"][1]["fixed"])
    assert not any(f["rule"] == "flip" for f in wide["figures"][1]["fixed"])


@needs_browser
def test_a_narrow_wide_table_becomes_cards_with_a_way_back_and_dark_mode_passes_too(site):
    seen = run(site, "tables", 360)
    assert any("카드로 보기" in n or "표로 보기" in n for n in seen["notes"])
    dark = run(site, "tables", 360, dark=True)
    assert dark["res"] == []
