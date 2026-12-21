"""Keyboard scrolling of the reading regions (static/keyscroll.js): the routing, in a JavaScript engine against
stand-in elements, and the markup/CSS that the routing relies on."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb import web

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
ENGINE = [str(JSC), "-m"] if JSC.exists() else None
NO_ENGINE = pytest.mark.mark if False else pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def read(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


def run_stage(stage: str, files: dict[str, str]) -> list:
    with tempfile.TemporaryDirectory() as folder:
        for name, text in files.items():
            (Path(folder) / name).write_text(text, encoding="utf-8")
        (Path(folder) / "stage.js").write_text(stage, encoding="utf-8")
        done = subprocess.run([*ENGINE, str(Path(folder) / "stage.js")], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, cwd=folder)
    assert done.returncode == 0, done.stderr + done.stdout
    return json.loads(done.stdout.strip().splitlines()[-1])


def failed(results: list) -> list:
    assert results
    return [name for name, ok in results if not ok]


STAGE = r"""
import * as K from "./keyscroll.js";
const out = [];
const check = (name, ok) => out.push([name, !!ok]);

// stand-in elements carry their own facts; the env reads them
const region = () => { const r = { name: "R" }; r.region = r; return r; };
const R = region(), DIALOG = region();
const el = (flags = {}) => ({ ...flags });
function env(over = {}) {
  return Object.assign({
    focus: null, mac: false,
    isField: (e) => !!e.field, emptyComposer: (e) => !!e.field && !!e.empty,
    scrollerOf: (e) => e.scroller || null, regionOf: (e) => e.region || null,
    active: () => R, composite: (e) => !!e.composite, pressable: (e) => !!e.press,
  }, over);
}
const key = (k, o = {}) => ({ key: k, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false,
  defaultPrevented: false, isComposing: false, keyCode: 0, ...o });
const go = (k, o, e) => K.route(key(k, o), env(e));
const same = (got, want) => { const f = (x) => x && JSON.stringify(x, (k, v) => (k === "region" ? (v === R ? "R" : v && v.name ? "other" : v) : v)); return f(got) === f(want); };
const to = (r, op, dir, adopt) => ({ region: r, op, dir, adopt });
const strip = (got) => got && { op: got.op, dir: got.dir, adopt: got.adopt, ok: got.region === R };

// focus nowhere (body): the region in front takes the key and the focus
const BODY = [["PageDown", {}, "page", 1], ["PageUp", {}, "page", -1], [" ", {}, "page", 1], [" ", { shiftKey: true }, "page", -1],
  ["Home", {}, "edge", -1], ["End", {}, "edge", 1], ["ArrowUp", {}, "line", -1], ["ArrowDown", {}, "line", 1]];
for (const [k, o, op, dir] of BODY)
  check("body " + k + JSON.stringify(o), same(strip(go(k, o)), { op, dir, adopt: true, ok: true }));
check("body Spacebar legacy", same(strip(go("Spacebar")), { op: "page", dir: 1, adopt: true, ok: true }));
check("body no region", go("PageDown", {}, { active: () => null }) === null);
check("body Ctrl+End", same(strip(go("End", { ctrlKey: true })), { op: "edge", dir: 1, adopt: true, ok: true }));

// the composer
const EMPTY = el({ field: true, empty: true }), TEXT = el({ field: true, empty: false }), OTHER = el({ field: true });
for (const [k, o, op, dir] of [["PageUp", {}, "page", -1], ["PageDown", {}, "page", 1], ["Home", {}, "edge", -1], ["End", {}, "edge", 1],
    ["Home", { ctrlKey: true }, "edge", -1], ["End", { ctrlKey: true }, "edge", 1]])
  check("empty composer " + k + JSON.stringify(o), same(strip(go(k, o, { focus: EMPTY })), { op, dir, adopt: false, ok: true }));
check("empty composer space", go(" ", {}, { focus: EMPTY }) === null);
check("empty composer shift space", go(" ", { shiftKey: true }, { focus: EMPTY }) === null);
check("empty composer arrows", go("ArrowUp", {}, { focus: EMPTY }) === null && go("ArrowDown", {}, { focus: EMPTY }) === null);
check("empty composer no region", go("PageDown", {}, { focus: EMPTY, active: () => null }) === null);
for (const k of ["PageUp", "PageDown", "Home", "End", " ", "ArrowUp", "ArrowDown"]) {
  check("text composer " + k, go(k, {}, { focus: TEXT }) === null);
  check("other field " + k, go(k, {}, { focus: OTHER }) === null);
}
check("text composer ctrl end", go("End", { ctrlKey: true }, { focus: TEXT }) === null);

// inside a region
const INSIDE = el({ region: R }), TAB_IN = el({ region: R, composite: true });
for (const k of ["PageDown", "PageUp", " ", "Home", "End", "ArrowDown", "ArrowUp"])
  check("inside region native " + k, go(k, {}, { focus: INSIDE }) === null && go(k, {}, { focus: R }) === null);
check("inside Ctrl+End", same(go("End", { ctrlKey: true }, { focus: INSIDE }), to(R, "edge", 1, false)));
check("inside Ctrl+Home", same(go("Home", { ctrlKey: true }, { focus: R }), to(R, "edge", -1, false)));
check("inside Cmd+Down mac", same(go("ArrowDown", { metaKey: true }, { focus: INSIDE, mac: true }), to(R, "edge", 1, false)));
check("inside Cmd+Up mac", same(go("ArrowUp", { metaKey: true }, { focus: INSIDE, mac: true }), to(R, "edge", -1, false)));
check("inside Cmd+End mac", same(go("End", { metaKey: true }, { focus: INSIDE, mac: true }), to(R, "edge", 1, false)));
check("inside Ctrl+End mac too", same(go("End", { ctrlKey: true }, { focus: INSIDE, mac: true }), to(R, "edge", 1, false)));
check("ctrl+cmd+End is nothing", go("End", { ctrlKey: true, metaKey: true }, { focus: INSIDE, mac: true }) === null);
check("inside Cmd+End non-mac is nothing", go("End", { metaKey: true }, { focus: INSIDE }) === null);
check("composite inside Ctrl+Home", go("Home", { ctrlKey: true }, { focus: TAB_IN }) === null);

// focus with its own scroller, buttons, composites
const SIDEBAR = el({ scroller: {} }), BUTTON = el({ press: true }), TAB = el({ composite: true, press: true });
for (const k of ["PageDown", "PageUp", " ", "Home", "End", "ArrowDown", "ArrowUp"])
  check("own scroller " + k, go(k, {}, { focus: SIDEBAR }) === null);
check("space on button", go(" ", {}, { focus: BUTTON }) === null && go(" ", { shiftKey: true }, { focus: BUTTON }) === null);
check("pagedown on button routes", same(strip(go("PageDown", {}, { focus: BUTTON })), { op: "page", dir: 1, adopt: true, ok: true }));
check("arrows on button route", same(strip(go("ArrowDown", {}, { focus: BUTTON })), { op: "line", dir: 1, adopt: true, ok: true }));
check("arrows on tab", go("ArrowDown", {}, { focus: TAB }) === null && go("ArrowUp", {}, { focus: TAB }) === null);
check("home on tab", go("Home", {}, { focus: TAB }) === null && go("End", {}, { focus: TAB }) === null);
check("pagedown on tab routes", same(strip(go("PageDown", {}, { focus: TAB })), { op: "page", dir: 1, adopt: true, ok: true }));
check("pageup on tab routes", same(strip(go("PageUp", {}, { focus: TAB })), { op: "page", dir: -1, adopt: true, ok: true }));

// modifiers and other keys
check("alt pagedown", go("PageDown", { altKey: true }) === null);
check("ctrl pagedown", go("PageDown", { ctrlKey: true }) === null);
check("cmd pagedown mac", go("PageDown", { metaKey: true }, { mac: true }) === null);
check("ctrl combos mac", go("ArrowDown", { ctrlKey: true }, { mac: true }) === null
  && go("PageDown", { ctrlKey: true }, { mac: true }) === null && go(" ", { ctrlKey: true }, { mac: true }) === null);
check("meta combos non-mac", go("End", { metaKey: true }) === null && go("PageDown", { metaKey: true }) === null);
check("ctrl space", go(" ", { ctrlKey: true }) === null);
check("shift home/end", go("Home", { shiftKey: true }) === null && go("End", { shiftKey: true }) === null);
check("shift arrows", go("ArrowDown", { shiftKey: true }) === null && go("ArrowUp", { shiftKey: true }) === null);
check("defaultPrevented", go("PageDown", { defaultPrevented: true }) === null);
check("composing", go("PageDown", { isComposing: true }) === null);
check("keyCode 229", go("PageDown", { keyCode: 229 }) === null);
check("no event", K.route(null, env()) === null);
for (const k of ["a", "Enter", "Tab", "Escape", "ArrowLeft", "ArrowRight"]) check("unrelated " + k, go(k) === null);
check("mod arrows non-mac", same(strip(go("ArrowDown", { ctrlKey: true })), { op: "edge", dir: 1, adopt: true, ok: true }));

// intent
check("intent page", same(K.intent(key("PageDown"), false), { op: "page", dir: 1 }));
check("intent space", same(K.intent(key(" ", { shiftKey: true }), false), { op: "page", dir: -1, space: true }));
check("intent null", K.intent(key("x"), false) === null);

// nextTop
const box = (top, h, sh) => ({ scrollTop: top, clientHeight: h, scrollHeight: sh });
check("LINE", K.LINE === 40 && K.REGION === "[data-keyscroll]");
check("page step", K.nextTop(box(0, 800, 5000), "page", 1) === 700);
check("page step rounds", K.nextTop(box(0, 801, 5000), "page", 1) === Math.round(801 * 0.875));
check("page up", K.nextTop(box(1000, 800, 5000), "page", -1) === 300);
check("page min LINE", K.nextTop(box(0, 20, 5000), "page", 1) === 40);
check("page clamps low", K.nextTop(box(100, 800, 5000), "page", -1) === 0);
check("page clamps high", K.nextTop(box(4000, 800, 5000), "page", 1) === 4200);
check("page clamps to max", K.nextTop(box(4100, 800, 5000), "page", 1) === 4200);
check("line", K.nextTop(box(100, 800, 5000), "line", 1) === 140 && K.nextTop(box(100, 800, 5000), "line", -1) === 60);
check("line clamps", K.nextTop(box(10, 800, 5000), "line", -1) === 0 && K.nextTop(box(4190, 800, 5000), "line", 1) === 4200);
check("edge", K.nextTop(box(100, 800, 5000), "edge", 1) === 4200 && K.nextTop(box(100, 800, 5000), "edge", -1) === 0);
check("no overflow", K.nextTop(box(0, 800, 500), "edge", 1) === 0 && K.nextTop(box(0, 800, 500), "page", 1) === 0);

// the dialog's table
for (const mac of [false, true]) {
  const text = JSON.stringify(K.keyRows(mac));
  check("rows PageDown " + mac, text.includes("PageDown") && text.includes("Home / End"));
  check("rows rows " + mac, K.keyRows(mac).every((r) => r.length === 2 && r[0] && r[1]));
}
check("rows ctrl", JSON.stringify(K.keyRows(false)).includes("Ctrl+Home") && !JSON.stringify(K.keyRows(false)).includes("Cmd+↑"));
check("rows cmd", JSON.stringify(K.keyRows(true)).includes("Cmd+↑") && JSON.stringify(K.keyRows(true)).includes("Cmd+Home"));
print(JSON.stringify(out));
"""

OUTLINE_STAGE = r"""
%s
const out = [];
const check = (name, ok) => out.push([name, !!ok]);
check("kept true wins", outlineOpen(true, false) === true);
check("kept false wins", outlineOpen(false, true) === false);
check("undefined -> roomy", outlineOpen(undefined, true) === true && outlineOpen(undefined, false) === false);
check("null -> roomy", outlineOpen(null, true) === true && outlineOpen(null, false) === false);
check("strings -> roomy", outlineOpen("false", true) === true && outlineOpen("true", false) === false && outlineOpen("", true) === true);
check("numbers -> roomy", outlineOpen(0, true) === true && outlineOpen(1, false) === false);
check("result is boolean", outlineOpen(undefined, "yes") === true && outlineOpen(undefined, 0) === false);
print(JSON.stringify(out));
"""


@NO_ENGINE
def test_keys_go_to_the_right_region_and_only_then():
    assert failed(run_stage(STAGE, {"keyscroll.js": read("keyscroll.js"), "scrollbottom.js": read("scrollbottom.js")})) == []


@NO_ENGINE
def test_the_outline_is_open_by_what_was_kept_else_by_room():
    source = read("research.js")
    start = source.index("export function outlineOpen")
    end = source.index("\n}\n", start) + 3
    function = source[start:end].replace("export function", "function", 1)
    assert "matchMedia" not in function
    assert failed(run_stage(OUTLINE_STAGE % function, {})) == []


# --- the markup and styles it relies on ---------------------------------------------------------------------

def attribute_objects() -> list[tuple[str, str]]:
    found = []
    for path in sorted(web.STATIC.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r'"data-keyscroll": ""', text):
            start = text.rfind("{", 0, m.start())
            end = text.index("}", m.end())
            found.append((path.name, text[start:end + 1]))
    return found


def test_every_reading_region_is_focusable_and_named():
    found = attribute_objects()
    assert {name for name, _ in found} >= {"ask.js", "wiki.js", "wikiview.js", "ui.js"}
    for name, attrs in found:
        assert 'tabindex: "0"' in attrs, (name, attrs)
        assert 'role: "region"' in attrs, (name, attrs)
        assert '"aria-label":' in attrs or '"aria-labelledby":' in attrs, (name, attrs)


def test_only_the_composer_of_the_conversation_passes_its_keys():
    ask = read("ask.js")
    start = ask.index('input = h("textarea"')
    assert '"data-keyscroll-empty": ""' in ask[start:start + 400]
    assert ask.count("data-keyscroll-empty") == 1


def test_the_page_starts_keyscroll_once():
    app = read("app.js")
    assert len(re.findall(r'import \* as keyscroll from "\./keyscroll\.js";', app)) == 1
    assert app.count("keyscroll.js") == 1
    assert app.count("keyscroll.init(app)") == 1


def test_keyscroll_stays_plain_and_listens_last():
    source = read("keyscroll.js")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "sessionStorage", "localStorage", "document.write",
                   "eval(", ".cssText", 'setAttribute("style"'):
        assert banned not in source, banned
    assert not re.search(r"\.style\b", source)
    listeners = re.findall(r'document\.addEventListener\("keydown",[^;]*;', source)
    assert len(listeners) == 1
    assert "true" not in listeners[0] and "capture" not in listeners[0] and "onKey" in listeners[0]
    assert "defaultPrevented" in source
    assert "keydown" in source and source.count('"keydown"') == 1


def test_the_outline_is_a_block_of_the_report():
    css = read("research.css")
    for rule in re.finditer(r"([^{}]*\.rs-outline[^{}]*)\{([^}]*)\}", css):
        selector, body = rule.group(1), rule.group(2)
        assert not re.search(r"position:\s*(sticky|fixed)", body), selector
        if re.search(r"\.rs-outline\s+ol\b", selector):
            assert "max-height" not in body and "overflow" not in body, selector
    assert not re.search(r"\.rs-outline[^{]*\{[^}]*position:\s*(sticky|fixed)", css)
    assert "scroll-margin-top" in css and ":is(h2,h3,h4,h5,h6,.rs-caption)" in css
    js = read("research.js")
    assert "max-width: 699px" not in js
    assert "export function outlineOpen" in js


def test_the_keys_dialog_lists_the_reading_keys():
    wiki = read("wiki.js")
    dialog = wiki[wiki.index("function openKeys"):]
    dialog = dialog[:dialog.index("\n}\n")]
    assert "scrollRows(MOD_WORD" in dialog
    assert 'import { keyRows as scrollRows } from "./keyscroll.js";' in wiki
