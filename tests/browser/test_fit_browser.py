"""Fit (docs/design-responsive.md §7.1): nothing leaves its box at any width, in a real browser.

    pytest -p no:cacheprovider -m browser tests/browser/test_fit_browser.py

The PC's own Chrome or Edge is driven over the DevTools protocol (tests/browser/cdp.py, nothing installed); skipped
when there is none. One server on a free port with a throw-away project (the showcase conversations, a few wiki
pages), one browser, one page, every case in turn. Browser zoom needs no run of its own: zoom z at a window W wide
lays out as a window W/z wide (1280 at 150 % = 853, at 200 % = 640; 1024 at 200 % = 512), and those are cases."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

WIDTHS = [1600, 1280, 1024, 900, 853, 768, 640, 600, 512, 480, 390, 320]
HEIGHTS = [800, 600, 420]
SIZES = [(w, h) for w in WIDTHS for h in HEIGHTS]
PROBE = (HERE / "fitprobe.js").read_text(encoding="utf-8")
# What the probe calls a failure of the composer (the owner's report): its controls outside the box or the window.
COMPOSER = {"page-scroll-x", "composer-escape", "composer-off-screen", "composer-row-scroll", "composer-line-overflow",
            "composer-below-viewport"}
# Every chip shown, and a model name of 40 letters: the states a connection can put the row in.
STRESS = ("document.querySelectorAll('.mp-row > *').forEach(e => { if (!e.matches('.mp-plain')) e.hidden = false; });"
          "document.querySelectorAll('.mp-model .mp-text').forEach(t => t.textContent = 'corp/very-long-model-name-for-testing-40c');")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from askdb.config import Project
    import faithful_fixture
    import make_showcase
    root = tmp_path_factory.mktemp("ws")
    project = root / "p"
    showcase, _ = make_showcase.seed(project)
    chat = faithful_fixture.make(Project(project))
    wiki = project / "wiki" / "운영" / "아주긴폴더이름_분기별_영업실적_정리_자료_최종본"
    wiki.mkdir(parents=True)
    (wiki / "문서.md").write_text("# 긴 폴더 안\n\n내용\n", encoding="utf-8")
    (project / "wiki" / "운영" / "개요.md").write_text(
        "# 개요\n\n끊을곳이없는아주긴낱말이화면밖으로나가면안됩니다_https://example.invalid/a/very/long/path\n\n"
        "| 지역 | 매출 | 주문수 | 환불률 | 비고 | 담당 | 긴 메모 열 |\n|---|---|---|---|---|---|---|\n"
        "| 서울 | 128,400,000 | 1,204 | 2.1% | 정상 | 김 | 아주 긴 메모 내용이 들어가는 칸입니다 |\n", encoding="utf-8")
    env = {**os.environ, "ASKDB_CONFIG_DIR": str(tmp_path_factory.mktemp("cfg"))}
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "askdb", "web", "--no-open", "--port", str(port), str(root)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", env=env)
    line = ""
    for _ in range(200):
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
    yield {"url": url, "chat": chat, "showcase": showcase}
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def page():
    from cdp import CdpError, Page
    try:
        p = Page()
    except CdpError as e:
        pytest.skip(f"no browser: {e}")
    yield p
    p.close()


def open_screen(page, server, route: str, size, ready: str, dark: bool = False, touch: bool | None = None):
    page.dark(dark)
    page.size(*size, touch=size[0] < 768 if touch is None else touch)
    page.goto(server["url"].split("#")[0] + route)
    time.sleep(0.3)
    page.wait(f"document.querySelector({json.dumps(ready)})", 20)
    time.sleep(0.6)
    page.settle()


def probe(page, kinds=None):
    fails = page.evaluate(PROBE) or []
    return [f for f in fails if kinds is None or f["kind"] in kinds]


def ask(page, server, size, **kw):
    open_screen(page, server, f"#/p/ask/{server['chat']}", size, ".composer .mp-row [data-key=send]", **kw)


# --- the composer (the owner's report) ----------------------------------------------------------------------------

@pytest.mark.parametrize("size", SIZES, ids=[f"{w}x{h}" for w, h in SIZES])
def test_the_composer_keeps_its_controls_inside_the_box(page, server, size):
    ask(page, server, size)
    assert probe(page, COMPOSER) == []
    page.evaluate(STRESS)
    page.settle()
    assert probe(page, COMPOSER) == []


@pytest.mark.parametrize("size", [(1280, 800), (768, 600), (480, 800), (390, 420), (320, 600)],
                         ids=lambda s: f"{s[0]}x{s[1]}")
def test_every_control_is_in_sight_or_behind_more(page, server, size):
    ask(page, server, size)
    page.evaluate(STRESS)
    page.settle()
    state = page.evaluate("""(() => {
      const row = document.querySelector('.mp-row'), box = document.querySelector('.composer');
      const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).display !== 'none';
      const more = row.querySelector('.arow-more');
      const items = [...row.children].filter(e => e.hasAttribute('data-pri') && !e.hidden && e !== more);
      return { more: shown(more), folded: items.filter(e => !shown(e)).map(e => e.dataset.key || e.className) };
    })()""")
    if not state["folded"]:
        return
    assert state["more"], state
    page.evaluate("document.querySelector('.arow-more').click()")
    page.settle()
    opened = page.evaluate("""(() => {
      const row = document.querySelector('.mp-row'), box = document.querySelector('.composer');
      const more = row.querySelector('.arow-more');
      const b = box.getBoundingClientRect();
      const out = [];
      for (const e of row.children) {
        if (!e.hasAttribute('data-pri') || e.hidden || e.matches('.composer.plain-chat .rs-toggle, .composer.plain-talk .ext-pick')) continue;
        e.scrollIntoView({ block: 'nearest' });
        const r = e.getBoundingClientRect();
        if (!r.width || r.left < b.left - 1 || r.right > b.right + 1 || r.top < b.top - 1 || r.bottom > b.bottom + 1
            || r.right > innerWidth + 1 || r.bottom > innerHeight + 1) out.push(e.dataset.key || e.className);
      }
      return { expanded: more.getAttribute('aria-expanded'), focus: document.activeElement.dataset.key || '', out,
               thread: document.querySelector('.thread').clientHeight };
    })()""")
    assert opened["expanded"] == "true" and opened["out"] == [], opened
    assert opened["focus"] not in ("", "composer-more"), opened  # the first revealed control has the focus
    assert opened["thread"] >= 79, opened
    page.key("Escape", "Escape", 27)
    page.settle()
    closed = page.evaluate("[document.querySelector('.mp-row').hasAttribute('data-open'), document.activeElement.dataset.key]")
    assert closed == [False, "composer-more"]


@pytest.mark.parametrize("size", [(1280, 800), (600, 800), (390, 600)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_typing_never_moves_the_row(page, server, size):
    ask(page, server, size)
    rects = "[...document.querySelectorAll('.mp-row > *')].map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width)]; })"
    before = page.evaluate(rects)
    page.evaluate("(() => { const t = document.getElementById('question'); t.value = '가'.repeat(3000) + '\\n'.repeat(30);"
                  " t.dispatchEvent(new Event('input', { bubbles: true })); })()")
    page.settle()
    assert page.evaluate(rects) == before
    grown = page.evaluate("(() => { const t = document.getElementById('question'), s = getComputedStyle(t);"
                          " return [t.getBoundingClientRect().height, parseFloat(s.maxHeight), t.scrollHeight > t.clientHeight]; })()")
    assert grown[0] <= grown[1] + 1 and grown[2]  # capped, and it scrolls inside
    assert probe(page, COMPOSER) == []
    page.evaluate("(() => { const t = document.getElementById('question'); t.value = ''; t.dispatchEvent(new Event('input', { bubbles: true })); })()")


@pytest.mark.parametrize("size", [(768, 800), (390, 800)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_touch_targets_are_at_least_40px(page, server, size):
    ask(page, server, size, touch=True)
    small = page.evaluate("""(() => matchMedia('(pointer:coarse)').matches ? [...document.querySelectorAll('.mp-row > :is(button,.btn)')]
      .filter(e => e.getClientRects().length && getComputedStyle(e).display !== 'none')
      .map(e => [e.dataset.key, Math.round(e.getBoundingClientRect().width), Math.round(e.getBoundingClientRect().height)])
      .filter(([, w, h]) => w < 40 || h < 40) : null)()""")
    assert small in ([], None)


def test_dark_and_light_fit_alike(page, server):
    for dark in (False, True):
        ask(page, server, (480, 600), dark=dark)
        assert probe(page, COMPOSER) == []


# --- every screen (the app-wide audit, docs/layout-audit.md) ------------------------------------------------------

SCREENS = {  # name -> (route, what is there once it is drawn)
    "대화": ("#/p/ask/{chat}", ".composer .mp-row [data-key=send]"),
    "대화 요소 모음": ("#/p/ask/{showcase}", ".composer .mp-row [data-key=send]"),
    "달력": ("#/p/calendar", "#v-calendar .cal-grid"),
    "포스트잇": ("#/p/stickies", "#v-stickies .sn-heading"),
    "위키 목록": ("#/p/wiki", "#v-wiki"),
    "위키 문서": ("#/p/wiki/%EC%9A%B4%EC%98%81/%EA%B0%9C%EC%9A%94.md", "#v-wiki table"),
    "대시보드": ("#/p/dash", "#v-dash"),
    "자료": ("#/p/sources", "#v-sources"),
    "파일": ("#/p/files", "#v-files"),
    "설정": ("#/p/settings", "#v-settings .set-layout, #v-settings section"),
}
GRID = [(w, h) for w in (1600, 1280, 1024, 900, 768, 600, 480, 390, 320) for h in (800, 420)]


@pytest.mark.parametrize("screen", list(SCREENS))
def test_no_screen_lets_anything_out_of_its_box(page, server, screen):
    route, ready = SCREENS[screen]
    failures = {}
    for size in GRID:
        open_screen(page, server, route.format(**server), size, ready)
        found = probe(page)
        if found:
            failures[f"{size[0]}x{size[1]}"] = found[:5]
    assert not failures, json.dumps(failures, ensure_ascii=False, indent=1)


SURFACES = {  # what opens a floating surface on the 대화 screen
    "답 방식 메뉴": "document.querySelector('[data-key=answer-mode]').click()",
    "모델 고르기": "document.querySelector('[data-key=pick-model]').click()",
    "범위 대화 상자": "document.querySelector('[data-key=scope]').click()",
    "머리 메뉴": "document.querySelector('#v-ask .viewhead [data-key=vh-more]').click()",
    "열린 대화": "document.querySelector('#v-ask .viewhead [data-key=open-tabs]')?.click()",  # app mode only
}


@pytest.mark.parametrize("surface", list(SURFACES))
@pytest.mark.parametrize("size", [(1280, 800), (1024, 420), (768, 600), (390, 420), (320, 600)],
                         ids=lambda s: f"{s[0]}x{s[1]}")
def test_menus_popovers_and_dialogs_stay_in_the_window(page, server, surface, size):
    ask(page, server, size)
    page.evaluate(SURFACES[surface])
    time.sleep(0.4)
    page.settle()
    opened = page.evaluate("!!document.querySelector('dialog[open], #menu:not([hidden]), .pop')")
    if not opened and surface == "열린 대화" and size[0] >= 1024:
        return  # the desktop has the tab strip instead
    assert opened, surface
    assert probe(page) == []
    page.key("Escape", "Escape", 27)


def test_a_short_desktop_window_keeps_room_for_the_sidebar_list(page, server):
    ask(page, server, (1280, 420), touch=False)
    room = page.evaluate("(() => { const s = document.querySelector('#panel .ex-scroll'); return s ? s.clientHeight : -1; })()")
    assert room >= 120
    tips = page.evaluate("[...document.querySelectorAll('#tabs a:not([hidden])')].map(a => a.getAttribute('data-tip'))")
    assert tips and all(tips)  # the names hidden from sight are in the tooltips
