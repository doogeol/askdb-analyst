"""맨 아래로 (scrollbottom.js): the scroll controller run in a JavaScript engine on a fake scroll box (landing, the settle
window, the person's hand, near the bottom, a pending jump, the setting off), and where ask.js, research.js and
settings.js use it (string checks in the style of test_static.py)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import BANNED, SCRIPTS, static_files

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)

# A scroll box as a browser keeps it: scrollTop is clamped to [0, scrollHeight - clientHeight] and a change queues a
# scroll event (sent by flush(), as the browser sends it later). Frames and the clock are driven by the test.
HARNESS = r"""
const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));
function fakeBox(height = 3000, client = 500) {
  const handlers = {};
  let top = 0, queued = false;
  const box = {
    scrollHeight: height, clientHeight: client,
    get scrollTop() { return top; },
    set scrollTop(v) {
      const next = Math.max(0, Math.min(v, box.scrollHeight - box.clientHeight));
      if (next !== top) queued = true;
      top = next;
    },
    addEventListener(name, fn) { (handlers[name] ||= []).push(fn); },
    fire(name, e = {}) { for (const fn of handlers[name] || []) fn({ type: name, ...e }); },
    flush() { if (queued) { queued = false; box.fire("scroll"); } },
    resize(h) { box.scrollHeight = h; box.scrollTop = top; },  // a shorter box clamps, as a browser does
    gap() { return box.scrollHeight - top - box.clientHeight; },
  };
  return box;
}
function rig(options = {}, height, client) {
  const box = fakeBox(height, client);
  const frames = [];
  let clock = 0, setting = true;
  const holds = [];
  const ctl = create(box, { frame: (f) => { frames.push(f); return frames.length; }, cancel: (id) => { frames[id - 1] = null; },
    now: () => clock, enabled: () => setting, onHold: (on) => holds.push(on), ...options });
  const tick = (ms = 16) => { clock += ms; const due = frames.splice(0); for (const f of due) if (f) f(); box.flush(); };
  return { box, ctl, tick, holds, set: (v) => { setting = v; }, wait: (ms) => { clock += ms; }, frames };
}
"""


def run(tmp_path, body: str):
    if ENGINE is None:
        pytest.skip("no JavaScript engine here")
    node = "node" in ENGINE[0]
    src = web.STATIC / "scrollbottom.js"
    head = f"import {{ create, NEAR, SETTLE, userKey }} from {json.dumps(src.as_uri() if node else str(src))};\n"
    probe = tmp_path / "probe.mjs"
    probe.write_text(head + HARNESS + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_landing_goes_to_the_last_line_and_settles_through_late_content(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick } = rig();
const first = ctl.land({ key: "a" });
const atFirst = box.gap();
box.scrollHeight = 4200;            // a picture, a table, a turn laid out as it comes into view
tick();
const afterLate = box.gap();
box.scrollHeight = 2000; box.scrollTop = box.scrollTop; box.flush();   // the browser clamps (content-visibility)
box.scrollHeight = 5000; tick();    // and the real heights come back within the settle window
const afterBounce = box.gap();
for (let i = 0; i < 200; i++) tick(16);   // past SETTLE: no more checks
const settled = ctl.settling();
out({ first, atFirst, afterLate, afterBounce, held: ctl.held(), settled, near: NEAR, settle: SETTLE });
""")
    assert got["first"] == "bottom" and got["atFirst"] == 0
    assert got["afterLate"] == 0 and got["afterBounce"] == 0
    assert got["held"] is True and got["settled"] is False
    assert got["near"] == 80 and 1000 <= got["settle"] <= 2000


def test_the_persons_hand_stops_the_settle_and_going_up_lets_go(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick } = rig();
ctl.land();
tick();
box.fire("wheel", { deltaY: -120 });   // up: the settle stops before the scroll happens
const stopped = !ctl.settling();
box.scrollTop -= 400; box.flush();
const free = !ctl.held();
box.scrollHeight += 900; ctl.grew(); tick();   // new content below a reader who went up: not moved
const kept = box.gap();
// a touch alone stops the settle; the following move up is theirs
const r2 = rig(); r2.ctl.land(); r2.box.fire("touchstart"); const touchStopped = !r2.ctl.settling();
r2.box.scrollTop -= 300; r2.box.flush();
// keys: Home lets go; a key typed in a text box of the thread does nothing
const r3 = rig(); r3.ctl.land();
r3.box.fire("keydown", { key: "ArrowUp", target: { closest: () => ({}) } });
const typing = r3.ctl.held() && r3.ctl.settling();
r3.box.fire("keydown", { key: "Home", target: { closest: () => null } });
out({ stopped, free, kept, touchStopped, touchFree: !r2.ctl.held(), typing, homeFree: !r3.ctl.held() });
""")
    assert got == {"stopped": True, "free": True, "kept": 1300, "touchStopped": True, "touchFree": True,
                   "typing": True, "homeFree": True}


def test_a_key_keyscroll_redirects_is_the_persons_own_and_the_first_page_up_is_not_pulled_back(tmp_path):
    got = run(tmp_path, r"""
// the focus was not in the box: its keydown never came here, keyscroll.js scrolls it and says so through userKey
const { box, ctl, tick } = rig();
ctl.land();
const settling = ctl.settling();
const known = userKey(box, "PageUp");
const stopped = !ctl.settling();
box.scrollTop -= 400; box.flush();
const free = !ctl.held();
tick(); tick();
const kept = box.gap();
const other = userKey({}, "PageUp");
const r2 = rig(); r2.ctl.land(); userKey(r2.box, "PageDown");
out({ settling, known, stopped, free, kept, other, down: r2.ctl.held() });
""")
    assert got["settling"] is True and got["known"] is True and got["stopped"] is True
    assert got["free"] is True and got["kept"] >= 400
    assert got["other"] is False and got["down"] is True


def test_keyscroll_tells_scrollbottom_about_the_keys_it_redirects():
    keys = (web.STATIC / "keyscroll.js").read_text(encoding="utf-8")
    assert 'import { userKey } from "./scrollbottom.js"' in keys
    assert keys.index("userKey(got.region, e.key)") < keys.index("got.region.scrollTo(")


def test_moves_up_by_the_browser_alone_do_not_let_go_while_settling(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick, wait } = rig();
ctl.land();
box.scrollTop -= 28; box.flush();      // no hand, inside the settle window (a clamp, a turn laid out above)
const keptDuring = ctl.held();
tick();
const backDown = box.gap();
box.resize(2600); box.flush();         // the content got shorter: a clamp is never the reader
const keptClamp = ctl.held();
for (let i = 0; i < 200; i++) tick(16);
box.scrollTop -= 300; box.flush();     // after the settle, up with the same height: find in page, a screen reader
out({ keptDuring, backDown, keptClamp, laterFree: !ctl.held() });
""")
    assert got == {"keptDuring": True, "backDown": 0, "keptClamp": True, "laterFree": True}


def test_near_the_bottom_and_coming_back_takes_hold_again(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick } = rig();
ctl.land();
for (let i = 0; i < 200; i++) tick(16);
box.fire("wheel", { deltaY: -100 }); box.scrollTop = box.scrollHeight - box.clientHeight - 79; box.flush();
const near79 = ctl.nearBottom();
box.fire("wheel", { deltaY: -100 }); box.scrollTop = box.scrollHeight - box.clientHeight - 80; box.flush();
const near80 = ctl.nearBottom(), freeAt80 = !ctl.held();
box.scrollTop = box.scrollHeight - box.clientHeight - 10; box.flush();   // down near the last line again
const heldAgain = ctl.held();
box.scrollHeight += 500; ctl.grew(); tick();
out({ near79, near80, freeAt80, heldAgain, follows: box.gap() });
""")
    assert got == {"near79": True, "near80": False, "freeAt80": True, "heldAgain": True, "follows": 0}


def test_a_pending_jump_to_one_entry_wins(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick } = rig();
box.scrollTop = 700; box.flush();
const how = ctl.land({ key: "a", pending: true });
tick();
const top = box.scrollTop;
ctl.release();                          // the caller scrolled to the entry: it stays there
box.scrollHeight += 800; ctl.grew(); tick();
out({ how, top, after: box.scrollTop, held: ctl.held() });
""")
    assert got == {"how": "pending", "top": 700, "after": 700, "held": False}


def test_with_the_setting_off_a_conversation_goes_back_to_its_place(tmp_path):
    got = run(tmp_path, r"""
const { box, ctl, tick, set } = rig();
set(false);
const fresh = ctl.land({ key: "a" });      // never seen: the last line all the same
box.fire("wheel", { deltaY: -100 }); box.scrollTop = 900; box.flush();
ctl.leave("a");
box.scrollTop = 0; box.flush();
const back = ctl.land({ key: "a" });
const top = box.scrollTop, free = !ctl.held();
box.scrollHeight += 600; tick();           // late content: the place is kept, not the last line
const kept = box.scrollTop;
ctl.leave("b");                            // left at the last line? then it comes back at the last line
const r = rig(); r.set(false); r.ctl.land({ key: "b" }); r.ctl.leave("b"); r.box.scrollTop = 0; r.box.flush();
const atEnd = r.ctl.land({ key: "b" });
set(true);
const on = ctl.land({ key: "a" });         // the setting on again: always the last line
out({ fresh, back, top, free, kept, atEnd, endGap: r.box.gap(), on, onGap: box.gap() });
""")
    assert got == {"fresh": "bottom", "back": "kept", "top": 900, "free": True, "kept": 900, "atEnd": "bottom",
                   "endGap": 0, "on": "bottom", "onGap": 0}


def test_a_place_is_kept_by_its_content_when_the_caller_can(tmp_path):
    got = run(tmp_path, r"""
const calls = [];
let where = 400;
const { box, ctl, tick, set } = rig({ mark: () => ({ id: "e3", offset: 12 }), goTo: (m) => { calls.push(m.id); box.scrollTop = where; return true; } });
set(false);
ctl.land({ key: "a" });
box.fire("wheel", { deltaY: -100 }); box.scrollTop = 400; box.flush();
ctl.leave("a");
where = 1100;                              // drawn anew: the same turn is lower now
ctl.land({ key: "a" });
tick(); tick();
out({ calls: calls.length >= 2 && calls.every((id) => id === "e3"), top: box.scrollTop });
""")
    assert got == {"calls": True, "top": 1100}


def test_a_hidden_box_is_not_moved(tmp_path):
    got = run(tmp_path, r"""
let shown = true;
const { box, ctl, tick } = rig({ visible: () => shown });
ctl.land();
shown = false;
box.scrollTop = 100; box.flush();
box.scrollHeight += 900;
const moved = ctl.grew(); tick();
out({ moved, top: box.scrollTop });
""")
    assert got == {"moved": False, "top": 100}


# --- where it is used -----------------------------------------------------------------------------------------------

def test_the_module_is_served_and_draws_nothing():
    read = static_files()
    assert "scrollbottom.js" in SCRIPTS
    src = read["scrollbottom.js"]
    for banned in BANNED:
        assert banned not in src, banned
    assert not re.search(r"\bstyle\b|\.focus\(|scrollIntoView|behavior|aria-live|document\.", src)
    assert "import" not in src  # no dependencies: testable on its own


def test_ask_lands_follows_and_offers_the_pill():
    ask = static_files()["ask.js"]
    assert 'import * as scrollbottom from "./scrollbottom.js";' in ask
    assert 'scrollbottom.create(thread, { enabled: () => app.pref("scrollBottom") !== false' in ask
    assert 'const FRESH = "맨 아래로 (새 내용)";' in ask and "offerJump(FRESH)" in ask
    assert "tail.land({ key: shownCid, pending: !!app.state.scrollTo })" in ask
    assert "export function leave()" in ask and "tail.leave(shownCid)" in ask
    enter = ask[ask.index("export function enter()"):]
    enter = enter[:enter.index("\n}\n")]
    assert "land();" in enter and "stick();" not in enter
    # the research cards' box is watched too (it is not one of the boxes made in ask.js)
    assert "[...thread.children].filter((box) => box !== jump)" in ask
    assert "fresh.observe(cards)" in ask
    # the old scroll state is gone
    assert not re.search(r"\blet stuck\b|\blastTop\b|\bhold\(", ask)
    # reduced motion: no smooth scroll
    latest = ask[ask.index("function toLatest()"):]
    latest = latest[:latest.index("\n}\n")]
    assert "if (calm()) { stick(); return; }" in latest
    # sending a research question follows its card
    assert "if (input.value.trim()) stick();" in ask


def test_research_no_longer_scrolls_the_window():
    research = static_files()["research.js"]
    start = research[research.index("export async function start()"):]
    start = start[:start.index("\n}\n")]
    assert "scrollIntoView" not in start
    css = static_files()["research.css"]
    assert ".rs-card>.rs-facts:not(.rs-beat-line){position:sticky;top:0" in css


def test_the_setting_is_on_the_screen_page():
    settings = static_files()["settings.js"]
    assert 'label: "창 전환 시 맨 아래로", checked: app.pref("scrollBottom") !== false' in settings
    assert 'app.setPref("scrollBottom", !!next)' in settings
    assert 'h("div", { class: "set-row set-advanced" }, bottomSwitch,' in settings
