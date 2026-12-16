"""Fold and unfold of the side trees (static/treefold.js, treefoldmodel.js, treefold.css).

The state model runs here in a JavaScript engine (the same way as test_wiki_table.py): toggle, expand and
collapse all, levels, the way to one item, branch, prune, the default rule, the filter and its restore, what is
saved, the spring-loaded folder with a fake clock, the table of fold keys and type-ahead. What the page does with
it (chevron buttons, bar, animation, timing) is checked in a browser; here the source is read for the parts that
must be there. Preferences are in the browser's storage, so there is nothing to store on the server."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import static_files

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

PROBE = r"""
import * as M from "%MODEL%";
const out = {};
const same = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
// a tree: a (a1 (a1x, a1y), a2), b (b1), c ; page rows p1 in a1, p2 at root
const nodes = [
  { id: "a", parent: null, folder: true }, { id: "a1", parent: "a", folder: true }, { id: "a1x", parent: "a1", folder: true },
  { id: "p1", parent: "a1", folder: false }, { id: "a1y", parent: "a1x", folder: false }, { id: "a2", parent: "a", folder: false },
  { id: "b", parent: null, folder: true }, { id: "b1", parent: "b", folder: false }, { id: "c", parent: null, folder: true },
  { id: "p2", parent: null, folder: false },
];
const m = M.buildModel(nodes);
out.levels = Object.fromEntries(m.level);
out.folders = [...m.folder].sort();
out.counts = Object.fromEntries(M.counts(m));
out.ancestors = M.ancestors(m, "a1y");
out.below = M.below(m, "a");
// loops and orphans never hang
const bad = M.buildModel([{ id: "x", parent: "y", folder: true }, { id: "y", parent: "x", folder: true }, { id: "z", parent: "gone", folder: false }]);
out.loop = [bad.level.get("x") >= 1, bad.level.get("z"), M.ancestors(bad, "x").length <= 2];

// the default rule: all open up to 40 rows, then only the top level
const many = [];
for (let i = 0; i < 6; i += 1) { many.push({ id: "t" + i, parent: null, folder: true }); many.push({ id: "u" + i, parent: "t" + i, folder: true });
  for (let k = 0; k < 6; k += 1) many.push({ id: `i${i}-${k}`, parent: "u" + i, folder: false }); }
const big = M.buildModel(many);
out.defaultSmall = [...M.defaultCollapsed(m)];
out.defaultBigRows = big.ids.length;
out.defaultBig = [...M.defaultCollapsed(big)].sort();
out.defaultAtLimit = M.defaultCollapsed(M.buildModel(many.slice(0, 40))).size;
out.defaultOver = M.defaultCollapsed(M.buildModel(many.slice(0, 41))).size;

// toggle, set, expand, collapse
let c = new Set();
c = M.toggled(c, "a");
out.toggle1 = [...c];
out.toggle2 = [...M.toggled(c, "a")];
out.sameSet = M.withCollapsed(c, "a", true) === c;
out.collapseAll = [...M.collapseAll(m)].sort();
out.expandAll = [...M.expandAll()];
out.levels1 = [...M.showLevels(m, 1)].sort();
out.levels2 = [...M.showLevels(m, 2)].sort();
out.levels3 = [...M.showLevels(m, 3)].sort();
out.onlyPath = [...M.onlyPath(m, "a1y")].sort();
out.onlyPathFolder = [...M.onlyPath(m, "b")].sort();
out.branchClose = [...M.branch(new Set(), m, "a", true)].sort();
out.branchOpen = [...M.branch(M.collapseAll(m), m, "a", false)].sort();
out.revealed = (() => { const r = M.revealPath(M.collapseAll(m), m, "a1y"); return [r.changed, [...r.collapsed].sort()]; })();
out.revealNothing = (() => { const s = new Set(["b"]); const r = M.revealPath(s, m, "a1y"); return [r.changed, r.collapsed === s]; })();
out.visibleAll = M.visible(m, new Set());
out.visibleClosed = M.visible(m, new Set(["a", "b"]));
out.reach = M.reach(m, new Set(["a", "zzz"]));

// prune: folders that are gone are forgotten
out.prune = [...M.prune(new Set(["a", "gone", "p1"]), m)];
out.pruneSame = (() => { const s = new Set(["a"]); return M.prune(s, m) === s; })();

// the filter opens what holds a hit; the saved set is not touched, so clearing it restores the state
const saved = M.collapseAll(m);
const during = M.filtered(saved, m, new Set(["a1y"]));
out.filterDuring = [...during].sort();
out.filterRestored = same(saved, M.collapseAll(m)) && M.filtered(saved, m, new Set()) === saved && M.filtered(saved, m, null) === saved;

// flags of a closed folder: only the outermost closed one shows it
out.flagged = [...M.flagged(m, new Set(["a", "a1"]), ["a1y"])];
out.flaggedOpen = [...M.flagged(m, new Set(), ["a1y"])];
out.flaggedInner = [...M.flagged(m, new Set(["a1"]), ["a1y"])];

// a path-like id renamed or moved
out.remap = [...M.remap(new Set(["x/y", "x/y/z", "x/yy", "q"]), "x/y", "w/v")].sort();
out.remapSame = (() => { const s = new Set(["a"]); return M.remap(s, "a", "a") === s; })();

// saving: the shorter of the two lists, capped; reading back, also an older plain list
const enc1 = M.encode(new Set(["a"]), m);
const enc2 = M.encode(M.collapseAll(m), m);
out.enc = [enc1, enc2];
out.dec = [[...M.decode(enc1, m)], [...M.decode(enc2, m)].sort(), M.decode(undefined, m), M.decode({ c: ["a", "gone"] }, m) && [...M.decode({ c: ["a", "gone"] }, m)], [...M.decode(["a", 3], m)]];
const lots = M.buildModel(Array.from({ length: 300 }, (_, i) => ({ id: "f" + i, parent: null, folder: true })));
out.capC = M.encode(new Set(lots.ids.slice(0, 150)), lots).e?.length ?? M.encode(new Set(lots.ids.slice(0, 150)), lots).c.length;
out.capE = M.encode(new Set(lots.ids.slice(0, 20)), lots).c.length;
out.fromOpen = [M.fromOpen([], m), [...M.fromOpen(["a"], m)].sort(), M.fromOpen(undefined, m)];

// the spring: 600 ms over a closed folder opens it; leaving first cancels; the drop keeps its way open
const clock = { now: 0, list: [], setTimeout(fn, ms) { const t = { at: this.now + ms, fn }; this.list.push(t); return t; },
  clearTimeout(t) { this.list = this.list.filter((x) => x !== t); }, tick(ms) { this.now += ms; for (const t of this.list.filter((x) => x.at <= this.now)) { this.list = this.list.filter((x) => x !== t); t.fn(); } } };
const opened = [];
const sp = new M.Spring((id) => opened.push(id), clock);
sp.enter("a"); clock.tick(599); const early = opened.length; clock.tick(1);
out.springOpens = [early, opened.slice()];
sp.enter("a"); clock.tick(5000);
out.springOnce = opened.length;
sp.enter("a1"); clock.tick(300); sp.enter(null); clock.tick(1000);
out.springCancelled = opened.slice();
sp.enter("a1"); clock.tick(600); sp.enter("b"); clock.tick(600);
out.springOpened = opened.slice();
out.springBack = sp.finish("a1x", m);
out.springBackAfter = sp.finish(null, m);
const sp2 = new M.Spring((id) => opened.push(id), clock); sp2.enter("b"); clock.tick(600);
out.springNoDrop = sp2.finish(null, m);

// the keys of a tree (WAI-ARIA tree pattern)
const k = (key, extra = {}, ctx = {}) => M.keyAction({ key, code: extra.code || "", ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...extra }, ctx);
const folderClosed = { folder: true, open: false, hasKids: true, hasParent: true };
const folderOpen = { folder: true, open: true, hasKids: true, hasParent: true };
const folderOpenEmpty = { folder: true, open: true, hasKids: false, hasParent: false };
const leaf = { folder: false, hasParent: true };
out.keys = {
  rightClosed: k("ArrowRight", {}, folderClosed), rightOpen: k("ArrowRight", {}, folderOpen), rightEmpty: k("ArrowRight", {}, folderOpenEmpty), rightLeaf: k("ArrowRight", {}, leaf),
  leftOpen: k("ArrowLeft", {}, folderOpen), leftClosed: k("ArrowLeft", {}, folderClosed), leftLeaf: k("ArrowLeft", {}, leaf), leftTop: k("ArrowLeft", {}, folderOpenEmpty),
  enterToggles: k("Enter", {}, { ...folderClosed, enterToggles: true }), enterOwn: k("Enter", {}, folderClosed), spaceToggles: k(" ", {}, { ...folderOpen, enterToggles: true }), enterLeaf: k("Enter", {}, { ...leaf, enterToggles: true }),
  star: k("*", { shiftKey: true }, leaf), allDown: k("ArrowDown", { altKey: true, shiftKey: true }), allUp: k("ArrowUp", { altKey: true, shiftKey: true }),
  locate: k("0", { altKey: true, code: "Digit0" }), l1: k("1", { altKey: true, code: "Digit1" }), l2: k("2", { altKey: true, code: "Digit2" }), l3: k("3", { altKey: true, code: "Digit3" }),
  ctrlRight: k("ArrowRight", { ctrlKey: true }, folderClosed), altRight: k("ArrowRight", { altKey: true }, folderClosed), plainDigit: k("1", { code: "Digit1" }, leaf), letter: k("a", {}, leaf),
  home: k("Home", {}, leaf), down: k("ArrowDown", {}, leaf),
};

// type-ahead: letters within 700 ms make one prefix; the same letter again goes on to the next row
let now = 0;
const ta = new M.TypeAhead(() => now);
const names = ["Alpha", "Beta", "Bravo", "Brick", "Gamma"];
out.ta = [];
out.ta.push(ta.press("b", names, 0)); now += 100; out.ta.push(ta.press("r", names, 2)); now += 100; out.ta.push(ta.press("i", names, 2));
now += 2000; out.ta.push(ta.press("b", names, 3)); now += 2000; out.ta.push(ta.press("b", names, 1)); now += 100; out.ta.push(ta.press("b", names, 2));
now += 2000; out.ta.push(ta.press("x", names, 0));
(globalThis.print || console.log)(JSON.stringify(out));
"""


def run_probe(tmp_path):
    model = web.STATIC / "treefoldmodel.js"
    path = model.as_uri() if "node" in ENGINE[0] else str(model)
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE.replace("%MODEL%", path), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return run_probe(tmp_path_factory.mktemp("treefold"))


def test_levels_ancestors_and_counts(got):
    assert got["levels"] == {"a": 1, "a1": 2, "a1x": 3, "p1": 3, "a1y": 4, "a2": 2, "b": 1, "b1": 2, "c": 1, "p2": 1}
    assert got["folders"] == ["a", "a1", "a1x", "b", "c"]
    assert got["counts"] == {"a": 3, "a1": 2, "a1x": 1, "b": 1, "c": 0}  # items inside, nested ones included
    assert got["ancestors"] == ["a1x", "a1", "a"]  # nearest first
    assert got["below"] == ["a1", "a1x", "a1y", "p1", "a2"]
    assert got["loop"] == [True, 1, True]  # a loop or a missing parent never hangs


def test_the_default_rule_opens_all_of_a_small_tree_and_the_top_of_a_large_one(got):
    assert got["defaultSmall"] == []
    assert got["defaultBigRows"] == 48
    assert got["defaultBig"] == [f"u{i}" for i in range(6)]  # level 2 and deeper closed, the top level open
    assert got["defaultAtLimit"] == 0 and got["defaultOver"] > 0  # more than 40 rows


def test_toggle_expand_collapse_levels_and_path(got):
    assert got["toggle1"] == ["a"] and got["toggle2"] == [] and got["sameSet"] is True
    assert got["collapseAll"] == ["a", "a1", "a1x", "b", "c"] and got["expandAll"] == []
    assert got["levels1"] == got["collapseAll"]  # 1단계만 보기: top rows only
    assert got["levels2"] == ["a1", "a1x"]  # 2단계까지: the top folders open
    assert got["levels3"] == ["a1x"]
    assert got["branchClose"] == ["a", "a1", "a1x"] and got["branchOpen"] == ["b", "c"]
    assert got["revealed"] == [True, ["b", "c"]]  # the folders above the item open, others stay
    assert got["revealNothing"] == [False, True]
    assert got["visibleAll"] == ["a", "a1", "a1x", "a1y", "p1", "a2", "b", "b1", "c", "p2"]
    assert got["visibleClosed"] == ["a", "b", "c", "p2"]
    assert got["reach"] == {"folders": 5, "closed": 1, "open": 4}  # a folder that is gone is not counted


def test_only_the_way_to_the_open_item_stays_open(got):
    # the path to a1y: a, a1, a1x; everything else is closed
    assert got["onlyPath"] == ["b", "c"]
    assert got["onlyPathFolder"] == ["a", "a1", "a1x", "c"]  # a folder shown as the place stays open itself


def test_prune_forgets_folders_that_are_gone(got):
    assert got["prune"] == ["a"] and got["pruneSame"] is True


def test_a_filter_opens_the_branches_with_hits_and_clearing_it_restores_the_state(got):
    assert got["filterDuring"] == ["b", "c"]  # a, a1 and a1x open while the hit is shown
    assert got["filterRestored"] is True


def test_a_closed_folder_shows_what_is_inside(got):
    assert got["flagged"] == ["a"]  # only the outermost closed one
    assert got["flaggedOpen"] == [] and got["flaggedInner"] == ["a1"]


def test_a_renamed_folder_keeps_its_state(got):
    assert got["remap"] == ["q", "w/v", "w/v/z", "x/yy"]
    assert got["remapSame"] is True


def test_what_is_saved_is_the_shorter_list_and_reads_back(got):
    enc1, enc2 = got["enc"]
    assert enc1 == {"c": ["a"]} and enc2 == {"e": []}  # all closed: nothing is open
    dec = got["dec"]
    assert dec[0] == ["a"] and dec[1] == ["a", "a1", "a1x", "b", "c"] and dec[2] is None and dec[3] == ["a"] and dec[4] == ["a"]
    assert got["capC"] <= 100 and got["capE"] == 20
    assert got["fromOpen"][0] is None and got["fromOpen"][1] == ["a1", "a1x", "b", "c"] and got["fromOpen"][2] is None  # an empty list was the old default


def test_a_dragged_item_opens_a_closed_folder_after_600_ms_and_it_closes_again(got):
    assert got["springOpens"] == [0, ["a"]]
    assert got["springOnce"] == 1  # still over the same folder: not again
    assert got["springCancelled"] == ["a"]  # leaving before 600 ms opens nothing
    assert got["springOpened"] == ["a", "a1", "b"]
    # dropped into a1x: a and a1 are on its way (they stay open), b was only passed (closed again)
    assert got["springBack"] == ["b"]
    assert got["springBackAfter"] == []
    assert got["springNoDrop"] == ["b"]


def test_the_table_of_fold_keys(got):
    k = got["keys"]
    assert (k["rightClosed"], k["rightOpen"], k["rightEmpty"], k["rightLeaf"]) == ("expand", "firstChild", None, None)
    assert (k["leftOpen"], k["leftClosed"], k["leftLeaf"], k["leftTop"]) == ("collapse", "parent", "parent", "collapse")
    assert (k["enterToggles"], k["enterOwn"], k["spaceToggles"], k["enterLeaf"]) == ("toggle", None, "toggle", None)
    assert (k["star"], k["allDown"], k["allUp"]) == ("expandSiblings", "expandAll", "collapseAll")
    assert (k["locate"], k["l1"], k["l2"], k["l3"]) == ("locate", "level1", "level2", "level3")
    assert (k["ctrlRight"], k["altRight"], k["plainDigit"], k["letter"], k["home"], k["down"]) == (None,) * 6


def test_type_ahead_goes_to_the_next_row_that_starts_with_the_letters(got):
    # b -> Beta; "br" -> Bravo; "bri" -> Brick; later b -> next b after row 3 is Beta (wraps); bb stays on the same letter
    assert got["ta"][:3] == [1, 2, 3]
    assert got["ta"][3] == 1 and got["ta"][4] == 2 and got["ta"][5] == 3 and got["ta"][6] == -1


# --- the files ------------------------------------------------------------------------------------

def test_the_module_is_plain_and_the_trees_use_it():
    read = static_files()
    fold, model, css = read["treefold.js"], read["treefoldmodel.js"], read["treefold.css"]
    assert not re.search(r"^import ", model, re.M)  # the model needs nothing from the page
    assert 'import * as M from "./treefoldmodel.js"' in fold and "export function attach(treeEl, o)" in fold and "export const TreeFold" in fold
    for word in ("회사",):
        assert word not in fold + model + css
    # one attach call in each tree, with its own name
    for name, key in (("explorer.js", "chat"), ("wikitree.js", "wiki"), ("sources.js", "sources")):
        text = read[name]
        assert text.count("attachFold(") == 1 and f'key: "{key}"' in text and 'from "./treefold.js"' in text, name
        assert "fold.sync()" in text and "fold.refresh()" in text and "fold.menuItems(" in text and "fold.bar()" in text, name
        assert "innerHTML" not in text
    assert 'href="/static/treefold.css"' in read["index.html"]


def test_rows_get_the_aria_of_a_fold_button():
    fold = static_files()["treefold.js"]
    for part in ('"aria-controls"', "폴더 접기/펴기: ", '"aria-expanded"', 'tabindex: "-1"', 'type: "button"', 'class: "tf-chev"',
                 'role: "group"', '"aria-label": "폴더 펴기와 접기"', "aria-haspopup"):
        assert part in fold, part
    # the bar names its buttons and says the shortcut in the tip
    for label in ("모두 펴기", "모두 접기", "현재 위치만 펴기", "1단계만 보기", "2단계까지 보기", "이 폴더 아래 모두 펴기", "이 폴더 아래 모두 접기"):
        assert label in fold, label
    for shortcut in ("Alt+Shift+↓", "Alt+Shift+↑", "Alt+0", "Alt+1", "Alt+2"):
        assert shortcut in fold, shortcut
    assert "shiftKey" in fold  # Shift+click on the chevron: everything below


def test_the_css_has_the_touch_motion_and_contrast_rules():
    css = static_files()["treefold.css"]
    assert ".tf-chev{" in css and "width:24px;height:24px" in css
    assert "@media (pointer:coarse)" in css and "width:40px;height:40px" in css and "min-height:40px" in css
    assert "prefers-reduced-motion:reduce" in css and "forced-colors:active" in css and ":focus-visible" in css
    assert "120ms" in css and "tf-narrow" in css and "content-visibility:auto" in css


def test_preferences_are_per_project_and_per_tree():
    app = static_files()["app.js"]
    assert re.search(r'const PER_PROJECT = new Set\(\["treefold",', app)  # the key is the project, then the tree's name
    assert 'if (name === "treefold") return isMap(value) ? value : {};' in app
    fold = static_files()["treefold.js"]
    assert 'prefs.set("treefold", { ...mapOf(), [o.key]: M.encode(st.c, st.model) })' in fold


def test_the_fold_keys_come_first_and_the_trees_own_keys_still_work():
    fold = static_files()["treefold.js"]
    assert 'treeEl.addEventListener("keydown", onKey, true)' in fold and 'treeEl.addEventListener("click", onClick, true)' in fold
    assert "e.isComposing" in fold and 'closest?.("input, textarea, select")' in fold  # a name being typed is left alone
    assert "e.detail === 2" in fold  # double click: the browser's dblclick is lost when the tree is drawn again between the clicks
