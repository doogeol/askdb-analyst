"""Pictures of web apps and PDF files drawn by the PC's Edge or Chrome (`appshot`), with a fake renderer and,
when this PC has a browser, with the real one: offline, 2x pictures, and a PDF with no code text in it."""
from __future__ import annotations

import datetime as dt
import io
import socket
import struct
import threading
import time

import pytest

from askdb import appshot, chat_share, faithful, webrender
from tests import faithful_fixture as fx
from tests.test_wiki_assets import project  # noqa: F401

# Skipped (with the reason) without a browser, or with one this PC cannot drive (e.g. a CI runner's).
needs_browser = pytest.mark.usefixtures("drivable_browser")


class Fake:
    def __init__(self):
        self.asked, self.printed = [], []

    def shots(self, pages, width):
        self.asked.append((list(pages), width))
        return {page: fx.png(width // 100, 3) for page in pages if "카운터" in page}

    def print_pdf(self, page, title):
        self.printed.append((page, title))
        return b"%PDF-1.7 fake"


@pytest.fixture
def fake(monkeypatch):
    made = Fake()
    monkeypatch.setattr(appshot, "RENDERER", made)
    return made


def size_of(png: bytes) -> tuple[int, int]:
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    return struct.unpack(">II", png[16:24])


# --- without a browser ------------------------------------------------------------------------------

def test_the_fake_renderer_is_asked_once_per_page(fake):
    got = appshot.shots([fx.COUNTER, fx.CALCULATOR, fx.COUNTER])
    assert fake.asked == [([fx.COUNTER, fx.CALCULATOR], 760)]
    assert got[fx.CALCULATOR] is None and size_of(got[fx.COUNTER]) == (7, 3)
    assert appshot.available() and appshot.print_pdf(b"<p>x</p>", "t") == b"%PDF-1.7 fake"


def test_no_browser(monkeypatch):
    monkeypatch.setattr(appshot, "RENDERER", None)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
    assert not appshot.available()
    assert appshot.shots([fx.COUNTER, fx.CALCULATOR]) == {fx.COUNTER: None, fx.CALCULATOR: None}
    with pytest.raises(appshot.NoBrowser):
        appshot.print_pdf(b"<p>x</p>")


def test_the_page_of_a_picture_is_the_shared_files_app():
    page = appshot.shot_page(fx.COUNTER).decode()
    assert f'sandbox="{faithful.SANDBOX}"' in page and "allow-same-origin" not in page
    assert page.count('http-equiv="Content-Security-Policy"') == 2 and "fx-frame" in page
    assert "connect-src &#x27;none&#x27;" in page or "connect-src 'none'" in page
    assert appshot.shot_page("<!doctype html><p>" + "x" * (600 * 1024)) is None  # a share would not run it either


def test_the_request_check():
    s = appshot._Session(webrender.Channel(), time.monotonic() + 1, "file:///tmp/askdb-render-x/askdb-pages/")
    assert s.permits("file:///tmp/askdb-render-x/askdb-pages/p1.html")
    assert s.permits("data:image/png;base64,AAAA") and s.permits("about:srcdoc") and s.permits("blob:null/1")
    for bad in ("http://127.0.0.1/", "https://example.com/x.js", "file:///etc/passwd", "ws://x/",
                "file:///tmp/askdb-render-x/askdb-pages/../../etc/passwd", "file:///tmp/askdb-render-x/other.html"):
        assert not s.permits(bad), bad


def test_the_flags_keep_it_offline():
    flags = webrender.flags(appshot.PLAN)
    assert "--host-resolver-rules=MAP * ~NOTFOUND" in flags and "--no-proxy-server" in flags
    assert not any(f.startswith("--proxy-server") for f in flags)


def test_a_browser_that_ends_at_once_says_why(monkeypatch, tmp_path):
    """No AttributeError and no bare "closed": the pictures fall back to none, the PDF says why."""
    closed = []

    class Run:
        def __init__(self, browser, flags, transport):
            self.profile = tmp_path / "profile"
            self.profile.mkdir(exist_ok=True)

        def why(self):
            return "브라우저가 바로 끝남, 종료 코드 1, 브라우저 메시지: No usable sandbox!"

        def close(self):
            closed.append(True)

    def gone(run, deadline):
        raise webrender.Gone("closed")

    monkeypatch.setattr(appshot, "RENDERER", None)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: webrender.Browser("/x/chrome", "Google Chrome", "140.0"))
    monkeypatch.setattr(webrender, "_sweep_once", lambda: None)
    monkeypatch.setattr(webrender, "Run", Run)
    monkeypatch.setattr(webrender, "_session_channel", gone)
    assert appshot.shots([fx.COUNTER]) == {fx.COUNTER: None}
    with pytest.raises(appshot.RenderError) as caught:
        appshot.print_pdf(b"<p>x</p>", "t")
    assert str(caught.value).startswith(appshot.PDF_FAILED) and "Google Chrome 140" in str(caught.value)
    assert "No usable sandbox" in str(caught.value) and len(closed) == 2


# --- with the real browser ------------------------------------------------------------------------------

@needs_browser
def test_a_real_picture_of_the_counter_app():
    got = appshot.shots([fx.COUNTER])
    width, height = size_of(got[fx.COUNTER])
    assert width == 760 * appshot.SCALE and 100 < height <= appshot.MAX_HEIGHT * appshot.SCALE


@needs_browser
def test_a_page_reaches_nothing():
    """Even a page without any policy of its own: no request leaves the browser (host rules and request checks)."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.2)
    port, came, over = listener.getsockname()[1], [], threading.Event()

    def accept():
        while not over.is_set():
            try:
                came.append(listener.accept()[0])
            except OSError:
                continue

    waiting = threading.Thread(target=accept, daemon=True)
    waiting.start()
    page = (f'<!doctype html><img src="http://127.0.0.1:{port}/a.png"><img src="http://localhost:{port}/b.png">'
            f'<script>fetch("http://127.0.0.1:{port}/c").catch(()=>0);</script><p>x</p>').encode()
    driver = appshot._Driver(time.monotonic() + 30)
    try:
        driver.load(page, 1.0)
        blocked = list(driver.s.blocked)
    finally:
        driver.close()
    over.set()
    waiting.join()
    listener.close()
    assert came == [] and blocked
    assert not driver.run.profile.exists()  # the profile is gone


@needs_browser
def test_a_real_pdf_of_the_fixture_chat(project):
    pypdf = pytest.importorskip("pypdf")
    cid = fx.make(project)
    shots = appshot.shots([fx.COUNTER, fx.CALCULATOR, fx.DATA_APP])
    assert all(shots.values())
    built = chat_share.build(project, cid, shots=shots, today=dt.date(2026, 12, 16))
    assert built.report["apps_shot"] == 3 and built.report["apps_boxed"] == 0 and not built.report["apps_running"]
    pdf = appshot.print_pdf(built.data, built.report["title"])
    assert pdf.startswith(b"%PDF")
    reader = pypdf.PdfReader(io.BytesIO(pdf))
    text = "\n".join(page.extract_text() for page in reader.pages)
    for raw in ("```", '"series"', "addEventListener", "getElementById", "<circle", "flowchart LR", "customer -> server"):
        assert raw not in text, raw
    assert "모든 블록" in text and "할인 계산기" in text and "2,650" in text and faithful.SHOT_CAPTION in text
    images = sum(len(page.images) for page in reader.pages)
    assert images >= 4  # three app pictures and the photo
    drawn = b"".join(page.get_contents().get_data() for page in reader.pages)
    assert drawn.count(b" re") + drawn.count(b" l\n") + drawn.count(b" c\n") > 20  # charts and diagrams as vectors
