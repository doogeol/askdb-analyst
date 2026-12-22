"""The warm browser pool of askdb/webrender.py: one browser process serves several pages of the same launch
configuration, each in its own throw-away browser context, and ends when idle, old, worn out, failed or timed out.
Same loopback setup as test_webrender (fake DNS, no real web); the browser tests are skipped without a drivable browser."""
import os
import subprocess
import sys
import threading
import time

import pytest

from askdb import webrender
from test_webrender import (APP, Server, canary, leftovers, net, running, scratch, site,  # noqa: F401
                            spa_pages)

# The probe of conftest (once per run) leaves a warm browser of its own behind: `fresh` ends it and zeroes the counts.
needs_browser = pytest.mark.usefixtures("drivable_browser", "fresh")
HANG = "setTimeout(() => { for (;;) {} }, 100);"
STORE = """const seen = document.cookie + '|' + (localStorage.getItem('k') || 'none');
document.cookie = 'a=1; path=/'; localStorage.setItem('k', 'v');
document.body.innerHTML = '<p>SEEN[' + seen + '] SET[' + document.cookie + '|' + localStorage.getItem('k') + ']</p>';"""


def zero():
    webrender.close_idle()
    webrender.reset_failures()
    for name in ("launches", "reuses", "reaped", "peak"):
        webrender._STATS[name] = 0


@pytest.fixture
def fresh():
    zero()


@pytest.fixture(autouse=True)
def pool(monkeypatch, scratch):
    """A clean pool for each test and a census at its end: no browser process and no profile folder is left."""
    zero()
    monkeypatch.setattr(webrender, "IDLE", 30.0)  # test_webrender's `scratch` keeps no warm browser; these do
    monkeypatch.setattr(webrender, "_free_mb", lambda: None)  # memory is not what these tests look at
    yield
    webrender.close_idle()
    deadline = time.monotonic() + 5
    while running(scratch) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert running(scratch) == [] and leftovers(scratch) == []


def mains(folder):
    """The browser processes themselves (not their renderer, GPU and utility helpers)."""
    if os.name == "nt" or sys.platform.startswith("linux"):
        # PowerShell can outlast the idle limit. On Linux a Chrome launcher may rewrite
        # its command line. Verify actual OS process liveness using each profile owner
        # and retain the independent full process census at teardown.
        found = []
        for owner in folder.glob(webrender.PREFIX + "*/askdb-owner"):
            try:
                pid = int(owner.read_text("ascii").split()[1])
            except (OSError, ValueError, IndexError):  # launched or reaped during this sample
                continue
            if webrender._alive(pid):
                found.append(str(pid))
        return sorted(found)
    return [line for line in running(folder) if " --type=" not in line]


def draw(site_, path="/docs/", **more):
    return webrender.render(site_.url(path), "private", wait_ms=1000, **more)


@needs_browser
def test_two_pages_of_one_site_share_a_browser(site, scratch):
    first = draw(site)
    assert "그려진 문서" in first.html and first.launch_ms > 0
    pids = mains(scratch)
    assert len(pids) == 1, '\n'.join(l[-160:] for l in pids)
    pid = webrender._GATE.idle[0].run.proc.pid
    second = draw(site, "/docs/two")
    assert "그려진 문서" in second.html and second.launch_ms == 0
    assert mains(scratch) == pids and webrender._GATE.idle[0].run.proc.pid == pid  # the same process
    found = webrender.stats()
    assert found["launches"] == 1 and found["reuses"] == 1 and found["warm"] == 1 and found["alive"] == 1


@needs_browser
def test_nothing_of_one_page_is_seen_by_the_next(site):
    site.pages["/app.js"] = ("text/javascript", STORE)
    first, second, third = draw(site), draw(site), draw(site, "/docs/two")
    assert "SEEN[|none] SET[a=1|v]" in first.html
    assert "SEEN[|none] SET[a=1|v]" in second.html and "SEEN[|none] SET[a=1|v]" in third.html
    assert webrender.stats()["launches"] == 1 and webrender.stats()["reuses"] == 2


@needs_browser
def test_a_page_of_another_origin_gets_another_browser(site, scratch):
    other = Server(spa_pages())
    try:
        draw(site)
        draw(other)  # other port: other host rules, never the process of the first
        found = webrender.stats()
        assert found["launches"] == 2 and found["reuses"] == 0 and found["alive"] == 2
        assert len(mains(scratch)) == 2
        draw(site)
        draw(other)
        assert webrender.stats()["launches"] == 2 and webrender.stats()["reuses"] == 2
    finally:
        other.close()


@needs_browser
def test_other_hosts_are_still_blocked_on_a_warm_page(site, canary, scratch):
    draw(site)  # the browser is warm now
    port = canary.port
    probes = "".join(f"fetch('{u}').catch(() => 0);" for u in (
        f"http://127.0.0.1:{port}/ip", f"http://localhost:{port}/localhost", f"http://site.test:{port}/same-host",
        f"http://canary.test:{port}/name", f"http://[::1]:{port}/v6"))
    worker = f"try {{ new Worker(URL.createObjectURL(new Blob([\"fetch('http://127.0.0.1:{port}/worker')\"]))); }} catch (e) {{}}"
    image = f"document.body.appendChild(Object.assign(document.createElement('img'), {{src: 'http://127.0.0.1:{port}/img'}}));"
    site.pages["/app.js"] = ("text/javascript", APP + probes + worker + image)
    site.pages["/docs/two"] = site.pages["/docs/"]
    drawn = webrender.render(site.url("/docs/two"), "private", wait_ms=3000)
    assert drawn.launch_ms == 0 and "그려진 문서" in drawn.html  # drawn by the warm browser
    time.sleep(1.0)
    assert canary.hits == []
    assert {"127.0.0.1", "localhost", "canary.test"} <= set(drawn.blocked)
    assert webrender.stats()["launches"] == 1


@needs_browser
def test_an_idle_browser_ends_and_leaves_nothing(site, scratch, monkeypatch):
    monkeypatch.setattr(webrender, "IDLE", 0.5)
    draw(site)
    assert len(mains(scratch)) == 1
    time.sleep(1.5)
    assert running(scratch) == [] and leftovers(scratch) == []
    found = webrender.stats()
    assert found["warm"] == 0 and found["alive"] == 0 and found["reaped"] == 1
    assert draw(site).launch_ms > 0  # a new one starts for the next page


@needs_browser
def test_a_browser_ends_after_its_pages_or_its_age(site, monkeypatch):
    monkeypatch.setattr(webrender, "MAX_PAGES", 2)
    for _ in range(3):
        draw(site)
    assert webrender.stats()["launches"] == 2  # the third page needed a new one
    webrender.close_idle()
    monkeypatch.setattr(webrender, "MAX_AGE", 0.4)
    draw(site)
    time.sleep(0.7)
    assert webrender.stats()["warm"] == 0 and draw(site).launch_ms > 0


@needs_browser
def test_the_pool_never_holds_more_browsers_than_its_size(site, scratch, monkeypatch):
    monkeypatch.setattr(webrender, "POOL", 2)
    seen, stop = [], threading.Event()

    def sample():
        while not stop.is_set():
            seen.append(len(mains(scratch)))
            time.sleep(0.05)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    out, errors = [], []

    def work(i):
        try:
            out.append(draw(site, "/docs/" if i % 2 else "/docs/two"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    stop.set()
    sampler.join(5)
    assert not errors and len(out) == 4 and all("그려진 문서" in r.html for r in out)
    found = webrender.stats()
    assert found["peak"] <= 2 and max(seen) <= 2 and found["launches"] + found["reuses"] == 4


@needs_browser
def test_a_full_pool_ends_an_idle_browser_for_a_page_of_another_kind(site, monkeypatch):
    monkeypatch.setattr(webrender, "POOL", 1)
    other = Server(spa_pages())
    try:
        draw(site)
        draw(other)
        found = webrender.stats()
        assert found["launches"] == 2 and found["reaped"] == 1 and found["alive"] == 1 and found["peak"] <= 1
    finally:
        other.close()


@needs_browser
def test_low_memory_means_one_browser_and_no_warm_one(site, scratch, monkeypatch):
    monkeypatch.setattr(webrender, "_free_mb", lambda: 100.0)
    monkeypatch.setattr(webrender, "POOL", 3)
    out, errors = [], []

    def work(path):
        try:
            out.append(draw(site, path))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(p,)) for p in ("/docs/", "/docs/two", "/docs/")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors and len(out) == 3
    found = webrender.stats()
    assert found["peak"] == 1 and found["warm"] == 0 and found["launches"] == 3 and running(scratch) == []


@needs_browser
def test_a_timed_out_page_ends_its_browser_and_it_is_not_reused(site, scratch):
    site.pages["/hang/"] = ("text/html; charset=utf-8", spa_pages()["/docs/"][1].replace("/app.js", "/hang.js"))
    site.pages["/hang.js"] = ("text/javascript", HANG)
    draw(site)
    assert webrender.stats()["alive"] == 1
    begun = time.monotonic()
    with pytest.raises(webrender.RenderError, match="시간 초과"):
        webrender.render(site.url("/hang/"), "private", wait_ms=20000, seconds=5)
    assert time.monotonic() - begun < 15
    assert running(scratch) == [] and leftovers(scratch) == [] and webrender.stats()["alive"] == 0
    assert draw(site).launch_ms > 0  # not the process that hung
    assert webrender.stats()["launches"] == 2 and webrender.stats()["reuses"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for the browser")
def test_a_browser_that_cannot_start_is_not_tried_for_every_page(net, scratch, monkeypatch):
    fake = scratch.parent / "msedge"
    count = scratch.parent / "starts.txt"
    fake.write_text(f"#!/bin/sh\necho x >> '{count}'\n"
                    "echo '[1:1:1216/101010.1:FATAL:zygote_host_impl_linux.cc(128)] No usable sandbox!' >&2\nexit 7\n",
                    encoding="utf-8")
    fake.chmod(0o755)
    browser = webrender.Browser(str(fake), "Microsoft Edge", "158.0.1")
    with pytest.raises(webrender.RenderError) as first:
        webrender.render("http://site.test:9/docs/", "private", browser=browser, seconds=5)
    begun = time.monotonic()
    with pytest.raises(webrender.RenderError) as second:
        webrender.render("http://site.test:9/docs/two", "private", browser=browser, seconds=5)
    assert time.monotonic() - begun < 1.0
    assert str(second.value).startswith(str(first.value)) and "No usable sandbox!" in str(second.value)
    assert "다시 시작하지 않습니다" in str(second.value)
    assert count.read_text().count("x") == 3  # initial, fresh profile and GPU variant; none for page two
    webrender.reset_failures()  # after the memory: tried again
    with pytest.raises(webrender.RenderError):
        webrender.render("http://site.test:9/docs/", "private", browser=browser, seconds=5)
    assert count.read_text().count("x") == 6  # all variants after reset
    assert leftovers(scratch) == []


def test_the_pool_size_is_clamped(monkeypatch):
    monkeypatch.setattr(webrender, "POOL", 3)
    assert webrender._cap() == 3
    for value, want in (("9", 4), ("0", 1), ("2", 2), ("many", 3)):
        monkeypatch.setenv(webrender.POOL_ENV, value)
        assert webrender._cap() == want
    monkeypatch.setattr(webrender, "_free_mb", lambda: 10.0)
    assert webrender._cap() == 1


def test_sweep_still_removes_orphans(scratch):
    dead = scratch / (webrender.PREFIX + "dead")
    dead.mkdir()
    (dead / "askdb-owner").write_text("999999 999998", "ascii")
    os.utime(dead, (1_600_000_000, 1_600_000_000))  # filesystem timestamps can lead time.time() on Windows
    assert webrender.sweep(older=0) == 1 and leftovers(scratch) == []
