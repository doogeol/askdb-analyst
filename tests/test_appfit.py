"""A running app's frame fitted to its page (design chat web app, fit): the measuring script the server puts
in, and the card's side of it (static/appfit.js) run in a JavaScript engine against stand-in elements."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb import htmlapp, web

ID = "0123456789abcdef01234567"
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
ENGINE = [str(JSC), "-m"] if JSC.exists() else None


# --- the measuring script ---------------------------------------------------------------------------

def test_the_measuring_script_goes_in_once_after_the_boot_script_and_only_with_an_id():
    page = htmlapp.run_page("<!doctype html><html><head></head><body><p>a</p></body></html>", fit=ID).decode()
    assert page.count('kind:"fit"') == 1 and page.count(json.dumps(ID)) == 1
    assert page.index(htmlapp.BOOT) < page.index('kind:"fit"') < page.index("<html>")
    assert page.startswith('<!doctype html><meta charset="utf-8"><script>(function(){')
    # without an id, or with one askdb never makes, the page is as before
    plain = htmlapp.run_page("<p>a</p>").decode()
    assert 'kind:"fit"' not in plain
    for bad in (None, "", "short", "x" * 65, ID + "<", '"+alert(1)+"', "</script><script>alert(1)//aaaaaaaa",
                "abcdefghijklmnop\n", "abcdefghijklmnopé", 123):
        assert htmlapp.run_page("<p>a</p>", fit=bad).decode() == plain, bad
        assert htmlapp.fit_script(bad) == ""


def test_the_measuring_script_works_with_pages_lacking_head_or_body_and_keeps_the_rows_and_walls():
    fragment = htmlapp.run_page("<p>c</p>", {"columns": ["a"], "rows": [[1]], "truncated": False}, fit=ID).decode()
    assert fragment.startswith('<!doctype html><html lang="ko"><head><meta charset')
    assert fragment.index('kind:"fit"') < fragment.index("ASKDB_DATA") < fragment.index("<body><p>c</p>")
    bare = htmlapp.run_page("<!DOCTYPE html><p>d</p><iframe src=x></iframe>", fit=ID).decode()
    assert bare.count('kind:"fit"') == 1 and "<askdb-blocked-iframe src=x>" in bare
    # a page that itself holds the script's words gets it once more, not twice more
    echo = htmlapp.run_page("<p>" + htmlapp.fit_script(ID) + "</p>", fit=ID).decode()
    assert echo.count(htmlapp.fit_script(ID)) == 2 and echo.index(htmlapp.fit_script(ID)) < echo.index("<body>")


def test_the_measuring_script_sends_sizes_only_and_never_the_viewport_as_content():
    fit = htmlapp.FIT
    assert fit.count("A(post,P,[") == 2 and 'kind:"fit",id:I,height:h,width:w,fill:fill,own:' in fit
    assert '{askdbApp:1,kind:"wheel",id:I,dy:dy}' in fit and "{passive:true}" in fit and "if(++wn>40)return;" in fit
    assert "if(n-last<100)" in fit and "if(h===lh&&w===lw&&f===lf)return;" in fit  # rate and change only
    # the body's box (collapsed margins included), not the viewport; an A-B-A flip settles on the larger
    assert "b.getBoundingClientRect().bottom" in fit and "d.scrollHeight>v+1" in fit
    assert "if(h===l2&&h!==lh)h=M.max(h,lh);" in fit
    assert "M.abs((h-v)-(ph-pv))<=2)fill=true" in fit  # a page that grows with its frame
    assert "M.min(M.ceil(h),100000)" in fit and "--askdb-frame-height" in fit
    for banned in ("innerHTML", "location", "localStorage", "fetch", "open("):
        assert banned not in fit, banned


def test_the_run_route_passes_the_frame_id_through():  # served for real in test_webapp
    source = (Path(web.__file__).parent / "web_htmlapp.py").read_text(encoding="utf-8")
    assert 'request.query_params.get("fit")' in source and "htmlapp.run_page(page, data, fit)" in source


def test_the_card_asks_for_its_frame_with_a_fresh_id():
    ask = (web.STATIC / "ask.js").read_text(encoding="utf-8")
    card = ask[ask.index("function appCard("):ask.index("// --- the files behind an answer")]
    assert "const id = fitId();" in card and "runFrame(src, `?fit=${id}${data ? \"&data=1\" : \"\"}`" in card
    assert "if (fitter?.heard(data)) return;" in card
    for words in ("높이 자동 맞춤", "축소해서 맞추기", "새로고침", "전체 화면", "큰 창으로", "코드 보기", "중지"):
        assert words in card, words
    css = (web.STATIC / "chat.css").read_text(encoding="utf-8")
    assert ".preview-frame.fit{" in css and "var(--fit-h" in css and "scale(var(--fit-s,1))" in css
    assert ":root[data-mode=app] .preview-frame:not(.fit){height:320px}" in css


# --- the card's side, in a JavaScript engine --------------------------------------------------------

STAGE = r"""
import * as F from "./appfit.js";
const out = [];
const check = (name, ok) => out.push([name, !!ok]);
let clock = 0, frames = [];
globalThis.innerHeight = 1000;
let seed = 7;
globalThis.crypto = globalThis.crypto || { getRandomValues: (a) => { for (let i = 0; i < a.length; i++) a[i] = (seed = (seed * 1103515245 + 12345) % 2147483648) & 255; return a; } };
globalThis.requestAnimationFrame = (f) => { frames.push(f); return frames.length; };
globalThis.cancelAnimationFrame = () => {};
globalThis.setTimeout = () => 1;
globalThis.clearTimeout = () => {};
globalThis.getComputedStyle = () => ({ paddingBottom: "0px" });
globalThis.ResizeObserver = class { constructor(f) { this.f = f; } observe() {} disconnect() {} };
const run = () => { const now = frames; frames = []; now.forEach((f) => f()); };
function el(width) {
  const props = new Map(), cls = new Set();
  return { props, cls, clientWidth: width, clientHeight: 0, isConnected: true,
    style: { setProperty: (k, v) => props.set(k, v), removeProperty: (k) => props.delete(k) },
    classList: { add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)),
      toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)), contains: (c) => cls.has(c) },
    closest: () => null };
}
const ID = "0123456789abcdef01234567";
const msg = (o) => Object.assign({ askdbApp: 1, kind: "fit", id: ID, height: 300, width: 500 }, o);

// routing: only the frame's own window, only from an opaque origin
{
  const win = {}, other = {}, got = [];
  const frames = new Map([[{ contentWindow: win }, (d) => got.push(d)]]);
  check("route other window", F.routeMessage({ source: other, origin: "null", data: 1 }, frames) === false && got.length === 0);
  check("route no source", F.routeMessage({ source: null, origin: "null", data: 1 }, frames) === false);
  check("route wrong origin", F.routeMessage({ source: win, origin: "http://x", data: 1 }, frames) === true && got.length === 0);
  check("route ok", F.routeMessage({ source: win, origin: "null", data: 7 }, frames) && got[0] === 7);
}
// reading: wrong id, kinds, sizes that are no sizes, floods
{
  const read = F.fitReader(ID, () => clock);
  check("reads", JSON.stringify(read(msg({ height: 300.2 }))) === JSON.stringify({ height: 301, width: 500, fill: false, own: false, dark: false }));
  check("wrong id", read(msg({ id: "fedcba9876543210fedcba98" })) === null);
  check("no id", read(msg({ id: undefined })) === null);
  check("other kind", read(msg({ kind: "error" })) === null && read(msg({ askdbApp: 2 })) === null);
  for (const v of [NaN, Infinity, -Infinity, -1, 1e6, "300", null, undefined, {}, [300]])
    check("bad height " + String(v), read(msg({ height: v })) === null && read(msg({ width: v })) === null);
  check("flags only when true", read(msg({ fill: "yes", own: 1, dark: true })).dark === true && read(msg({ fill: "yes" })).fill === false);
  check("bad reader id", F.fitReader("short")(msg({ id: "short" })) === null && F.fitReader(undefined)(msg({ id: undefined })) === null);
  clock = 5000;
  const flood = F.fitReader(ID, () => clock);
  let ok = 0;
  for (let i = 0; i < 100; i++) if (flood(msg({ height: 200 + i }))) ok++;
  check("flood capped", ok === F.FIT_BURST);
  clock += F.FIT_WINDOW;
  check("flood window passes", flood(msg({})) !== null);
}
// limits
check("clamp low", F.clampHeight(10) === F.FIT_MIN && F.clampHeight(-50) === F.FIT_MIN && F.clampHeight(NaN) === F.FIT_MIN);
check("clamp high", F.clampHeight(5000) === F.FIT_MAX && F.clampHeight(400) === 400 && F.clampHeight(400, 300) === 300);
check("limit share", F.fitLimit(500) === 400 && F.fitLimit(5000) === F.FIT_MAX && F.fitLimit(50) === F.FIT_MIN && F.fitLimit(NaN) === F.FIT_MAX);
check("overflow", F.overflow(500, 600) === "fit" && F.overflow(601, 600) === "fit" && F.overflow(900, 600) === "shrink"
  && F.overflow(1200, 600) === "shrink" && F.overflow(1201, 600) === "scroll" && F.overflow(500, 0) === "fit");
check("ids", /^[0-9a-f]{24}$/.test(F.fitId()) && F.fitId() !== F.fitId());

// the controller
{
  const box = el(600), frame = el(600), states = [];
  const fit = F.fitFrame(box, frame, { id: ID, viewport: () => 1000, onState: (s) => states.push(s), now: () => clock });
  check("skeleton", box.cls.has("fit") && box.cls.has("fit-wait") && box.props.get("--fit-h") === "240px");
  check("ignores other id", fit.heard(msg({ id: "fedcba9876543210fedcba98", height: 900 })) === true && !states.length);
  check("not a size", fit.heard({ askdbApp: 1, kind: "error", text: "x" }) === false && fit.heard(null) === false);
  fit.heard(msg({ height: 333 }));
  check("first measure at once", box.props.get("--fit-h") === "333px" && frame.props.get("--fit-ih") === "333px");
  run();
  check("skeleton gone", !box.cls.has("fit-wait"));
  fit.heard(msg({ height: 5000 })); run();
  check("capped at the share", box.props.get("--fit-h") === "720px" && states.at(-1).height === 720);
  fit.heard(msg({ height: 10 })); run();
  check("raised to the least", box.props.get("--fit-h") === F.FIT_MIN + "px");
  fit.heard(msg({ height: Infinity })); run();
  check("absurd ignored", box.props.get("--fit-h") === F.FIT_MIN + "px");
  // a page up to twice as wide is drawn at its own width and shrunk
  fit.heard(msg({ height: 400, width: 900 })); run();
  check("shrunk", frame.props.get("--fit-w") === "900px" && frame.props.get("--fit-s") === String(Math.round(600 / 900 * 10000) / 10000)
    && box.props.get("--fit-h") === "267px" && frame.props.get("--fit-ih") === "400.5px" && states.at(-1).scaled);
  // its width follows the frame's: given up, it scrolls sideways
  fit.heard(msg({ height: 400, width: 920 })); run();
  check("loop to scroll", !frame.props.has("--fit-w") && !frame.props.has("--fit-s") && states.at(-1).over === "shrink" && !states.at(-1).scaled);
  fit.heard(msg({ height: 400, width: 900 })); run();
  check("stays scrolled", !frame.props.has("--fit-w"));
  fit.shrink(true);  // the person asks again
  run();
  check("asked again", frame.props.get("--fit-w") === "900px");
  fit.shrink(false); run();
  check("shrink off", !frame.props.has("--fit-w") && states.at(-1).shrink === false && states.at(-1).over === "shrink");
  fit.shrink(true); run();
  // the box grows wider than the page: no longer shrunk
  box.clientWidth = frame.clientWidth = 1000; run(); fit.refit(); run();
  check("wider box", !frame.props.has("--fit-w"));
  fit.heard(msg({ height: 400, width: 2500 })); run();
  check("too wide scrolls", !frame.props.has("--fit-w") && states.at(-1).over === "scroll");
  // a page that grows with its frame
  fit.heard(msg({ height: 300, width: 500, fill: true })); run();
  check("fill", box.props.get("--fit-h") === F.FIT_FILL + "px" && states.at(-1).fill);
  fit.heard(msg({ height: 700, width: 500, fill: false })); run();
  check("fill stays", box.props.get("--fit-h") === F.FIT_FILL + "px");
  // fixed: the box keeps its height, the frame fills it
  box.clientHeight = 350;
  fit.auto(false); run();
  check("fixed", box.cls.has("fit-fixed") && frame.props.get("--fit-ih") === "350px" && states.at(-1).auto === false);
  fit.auto(true); run();
  check("auto again", !box.cls.has("fit-fixed"));
  // the wheel a page could not use scrolls the chat, within limits, from this frame's id only
  const scrolled = [];
  const wbox = el(600), wframe = el(600);
  const wfit = F.fitFrame(wbox, wframe, { id: ID, viewport: () => 1000, now: () => clock, scroller: () => ({ scrollBy: (o) => scrolled.push(o.top) }) });
  const wh = (o) => Object.assign({ askdbApp: 1, kind: "wheel", id: ID, dy: 120 }, o);
  check("wheel", wfit.heard(wh({})) === true && scrolled.join() === "120");
  wfit.heard(wh({ id: "fedcba9876543210fedcba98" })); wfit.heard(wh({ dy: NaN })); wfit.heard(wh({ dy: Infinity }));
  wfit.heard(wh({ dy: 5000 })); wfit.heard(wh({ dy: 0 })); wfit.heard(wh({ dy: "9" }));
  check("bad wheels", scrolled.length === 1);
  for (let i = 0; i < 100; i++) wfit.heard(wh({ dy: -1 }));
  check("wheel flood", scrolled.length === F.WHEEL_BURST);
  clock += F.FIT_WINDOW;
  scrolled.length = 0;
  for (let i = 0; i < 100; i++) wfit.heard(wh({ dy: 400 }));
  check("wheel distance", scrolled.every((v) => v === F.WHEEL_MAX) && scrolled.reduce((a, v) => a + v, 0) === F.WHEEL_RATE);
  wfit.stop();
  wfit.heard(wh({}));
  check("no wheel after stop", scrolled.length === F.WHEEL_RATE / F.WHEEL_MAX);
  fit.stop();
  check("stop", !box.cls.has("fit") && !box.props.has("--fit-h") && fit.heard(msg({ height: 999 })) === true);
  run();
  check("nothing after stop", !box.props.has("--fit-h"));
}
print(JSON.stringify(out));
"""


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here; the source checks still ran")
def test_the_card_believes_only_its_frame_and_fits_within_limits():
    with tempfile.TemporaryDirectory() as folder:
        shutil.copy(web.STATIC / "appfit.js", Path(folder) / "appfit.js")
        stage = Path(folder) / "stage.js"
        stage.write_text(STAGE, encoding="utf-8")
        done = subprocess.run([*ENGINE, str(stage)], capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=folder)
    assert done.returncode == 0, done.stderr
    results = json.loads(done.stdout.strip().splitlines()[-1])
    assert results and [name for name, ok in results if not ok] == []
