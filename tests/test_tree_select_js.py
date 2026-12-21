"""static/selection.js (the one selection model of the three sidebar trees) and static/treestore.js (a change of a
tree: taken out at once, put back on failure, a listing from before the change never shown), in a bare JavaScript
engine."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def js(tmp_path, body: str):
    def url(name):
        module = STATIC / name
        return json.dumps(module.as_uri() if "node" in ENGINE[0] else str(module))
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as S from {url('selection.js')};\nimport * as T from {url('treestore.js')};\n"
        "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


ORDER = ["a", "b", "c", "d", "e", "f"]


@needs_js
def test_a_plain_click_places_the_anchor_and_shift_takes_the_range_from_it(tmp_path):
    found = js(tmp_path, f"""
const O = {json.dumps(ORDER)};
const s = S.createSelection();
s.place("b"); out([s.list(), s.anchor]);
s.range("e", O); out(s.list());
s.range("a", O); out(s.list());          // the anchor stays: the range turns round
s.range("zz", O); out(s.list());         // not shown: nothing changes
s.place("f"); s.range("d", O); out(s.list());
""")
    assert found == [[[], "b"], ["b", "c", "d", "e"], ["a", "b"], ["a", "b"], ["d", "e", "f"]]


@needs_js
def test_the_first_toggle_keeps_the_open_row_and_a_toggle_moves_the_anchor(tmp_path):
    found = js(tmp_path, f"""
const O = {json.dumps(ORDER)};
const s = S.createSelection();
s.place("b"); s.toggle("d", s.anchor); out([s.list().sort(), s.anchor]);
s.toggle("b"); out(s.list());           // off again
s.toggle("f"); s.range("c", O, {{ add: true }}); out(s.list().sort());   // Ctrl+Shift keeps what was chosen
const t = S.createSelection(); t.toggle("c", null); out(t.list());   // nothing open: only the row
const u = S.createSelection(); u.toggle("c", "c"); out(u.list());    // the base is the row itself: it is on
""")
    assert found == [[["b", "d"], "d"], ["d"], ["c", "d", "e", "f"], ["c"], ["c"]]


@needs_js
def test_without_an_anchor_in_the_shown_rows_a_range_is_the_row_alone(tmp_path):
    # a filtered view (search) or a closed folder: the anchor is not among the rows shown
    found = js(tmp_path, """
const s = S.createSelection();
s.place("hidden"); s.range("c", ["a", "c", "e"]); out([s.list(), s.anchor]);
s.range("e", ["a", "c", "e"]); out(s.list());
""")
    assert found == [[["c"], "c"], ["c", "e"]]


@needs_js
def test_select_all_prune_after_a_refresh_and_remap_after_a_move(tmp_path):
    found = js(tmp_path, f"""
const O = {json.dumps(ORDER)};
const s = S.createSelection();
s.all(O); out([s.size, s.anchor]);
out(s.prune((k) => k !== "b" && k !== "a")); out([s.list(), s.anchor]);   // gone in a refresh: dropped, anchor too
s.remap((k) => (k === "c" ? "x/c" : k)); out(s.has("x/c"));
s.clear(); out([s.size, s.anchor]);
""")
    assert found == [[6, "a"], 2, [["c", "d", "e", "f"], None], True, [0, None]]


@needs_js
def test_folder_semantics_topmost_and_subtree(tmp_path):
    found = js(tmp_path, """
const up = { "f1": null, "f2": "f1", "n1": "f2", "n2": "f1", "n3": null };
out(S.topmost(["n1", "f1", "n3", "n2"], (k) => up[k] ?? null));
const nodes = Object.entries(up).map(([id, parent]) => ({ id, parent }));
out([...T.subtreeIds(nodes, ["f2"])].sort());
out([...T.subtreeIds(nodes, ["f1", "n3"])].sort());
""")
    assert found == [["f1", "n3"], ["f2", "n1"], ["f1", "f2", "n1", "n2", "n3"]]


@needs_js
def test_what_a_pointer_event_asks_and_a_macs_ctrl_click(tmp_path):
    found = js(tmp_path, """
out([S.intent({ shiftKey: true }), S.intent({ ctrlKey: true }), S.intent({ metaKey: true }), S.intent({})]);
out(S.macToggle({ type: "contextmenu", ctrlKey: true, metaKey: false, button: 0 }, true));
out(S.macToggle({ type: "contextmenu", ctrlKey: true, metaKey: false, button: 0 }, false));   // Windows: the real menu
out(S.macToggle({ type: "contextmenu", ctrlKey: false, metaKey: false, button: 2 }, true));   // a right click
""")
    assert found == [["range", "toggle", "toggle", "open"], True, False, False]


@needs_js
def test_a_listing_asked_before_a_change_ended_is_never_shown(tmp_path):
    found = js(tmp_path, """
const L = T.createListing();
const poll = L.ask();                       // the 2-second refresh, on its way
let release;
const change = L.change({ run: () => new Promise((r) => { release = r; }) });
const during = L.ask();
out([L.changing, L.accept(poll), L.accept(during)]);   // nothing is shown while the change is on its way
release("ok");
const result = await change;
out([result, L.changing, L.accept(poll), L.accept(during)]);   // still old: asked before the change ended
const fresh = L.ask();
out(L.accept(fresh));
const older = L.ask(), newer = L.ask();
out([L.accept(newer), L.accept(older)]);   // an older reply after a newer one never wins
""")
    assert found == [[True, False, False], ["ok", False, False, False], True, [True, False]]


@needs_js
def test_a_change_takes_items_out_at_once_and_a_failure_puts_them_back(tmp_path):
    found = js(tmp_path, """
const L = T.createListing();
let shown = [{ path: "a" }, { path: "a/x.md" }, { path: "b.md" }, { path: "ab.md" }];
const hide = (gone) => { const before = shown; shown = T.withoutPaths(shown, gone); return () => { shown = before; }; };
let seen = null;
await L.change({ optimistic: () => hide(["a"]), run: async () => { seen = shown.map((i) => i.path); return 1; } });
out([seen, shown.map((i) => i.path)]);
shown = [{ path: "a" }, { path: "b.md" }];
let thrown = "";
try { await L.change({ optimistic: () => hide(["b.md"]), run: async () => { throw new Error("거부"); } }); } catch (e) { thrown = e.message; }
out([thrown, shown.map((i) => i.path), L.changing]);
out(T.withoutIds([{ id: 1 }, { id: 2 }, { id: 3 }], [2]).map((n) => n.id));
""")
    assert found == [[["b.md", "ab.md"], ["b.md", "ab.md"]], ["거부", ["a", "b.md"], False], [1, 3]]


@needs_js
def test_tally_of_a_bulk_delete_and_chunks_of_five_hundred(tmp_path):
    found = js(tmp_path, """
out(T.tally({ removed: ["a"], failed: [{ id: "b", code: "busy", error: "답변 중" }, { id: "c", code: "not_found", error: "없음" }] }, 3));
out(T.tally({ failed: [] }, 2));
const ids = Array.from({ length: 1201 }, (_, i) => i);
out(T.chunks(ids, 500).map((part) => part.length));
""")
    assert found == [{"done": 2, "failed": 1, "reasons": ["답변 중"]}, {"done": 2, "failed": 0, "reasons": []}, [500, 500, 201]]
