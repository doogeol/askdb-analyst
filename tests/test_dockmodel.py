"""The dock's layout model (static/dockmodel.js, docs/design-dock.md §1).

The model runs here in a JavaScript engine, the way test_treefold.py does it: unit cases of every function and a
fuzz (a seeded generator in the probe, 300 sequences of 200 random operations, every argument frozen)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

PROBE = r"""
import * as M from "%MODEL%";
const out = {};
const freeze = (v) => { if (v && typeof v === "object") { for (const k of Object.keys(v)) freeze(v[k]); Object.freeze(v); } return v; };
const C = (i) => "c" + String(i).padStart(10, "0");
const shape = (l) => {
  const node = (n) => (n.t === "g" ? { tabs: n.tabs, active: n.active } : { dir: n.dir, sizes: n.sizes, kids: n.kids.map(node) });
  const all = M.groups(l);
  return { root: node(l.root), focus: all.findIndex((g) => g.id === l.focus), max: all.findIndex((g) => g.id === l.max) };
};
const tabsOf = (l) => M.groups(l).map((g) => g.tabs);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const A = C(1), B = C(2), D = C(3), E = C(4);

let l = freeze(M.initial([A, B, D]));
out.initial = [tabsOf(l), M.check(l), tabsOf(M.initial([])), tabsOf(M.initial("junk"))];
out.front = [M.front(l), M.chats(l), M.find(l, B).index, M.find(l, "n:x"), M.kindOf("n:a/b"), M.kindOf(A), M.isPlain(l)];
out.openNew = tabsOf(M.open(l, E));
out.openSame = M.open(l, A) === l;
out.openOther = M.front(M.open(l, B));
out.openAt = tabsOf(M.open(l, E, { index: 1 }));
out.openBad = M.open(l, "zzz") === l && M.open(l, "n:") === l;
out.activate = [M.front(M.activate(l, D)), M.activate(l, E) === l, M.activate(l, A) === l];
out.cycle = [M.front(M.cycle(l, -1)), M.front(M.cycle(l, 1)), M.cycle(M.initial([A]), 1) === null, M.cycle(freeze(M.initial([A])), 1).root.active];
out.close = [tabsOf(M.close(l, A)), M.front(M.close(l, A)), M.front(M.close(M.activate(l, D), D)), M.close(l, E) === l];
const single = freeze(M.initial([]));
out.closeLast = [M.close(single, "new") === single, tabsOf(M.close(M.initial([A]), A))];
out.closeOthers = [tabsOf(M.closeOthers(l, B)), M.closeOthers(M.initial([A]), A).root.tabs, M.closeOthers(single, "new") === single];
const two = freeze(M.split(l, B, "g1", "right"));
out.split = [tabsOf(two), two.root.dir, two.root.sizes, two.focus, M.check(two), M.isPlain(two)];
out.splitSides = ["left", "top", "bottom"].map((s) => { const r = M.split(l, B, "g1", s); return [r.root.dir, tabsOf(r)]; });
out.splitRefused = [M.split(l, A, "g9", "right") === l, M.split(M.initial([A]), A, "g1", "right") === null,
  (() => { const s = freeze(M.initial([A])); return M.split(s, A, "g1", "right") === s; })(), M.split(l, A, "g1", "middle") === l];
out.splitNew = tabsOf(M.split(l, "n:notes/a", "g1", "bottom"));
let six = l;
for (let i = 4; i <= 8; i += 1) six = freeze(M.split(six, C(i), M.groups(six)[M.groups(six).length - 1].id, "right"));
out.six = [M.groups(six).length, M.split(six, C(9), "g1", "right") === six, six.root.sizes, M.check(six)];
let deep = l;
let steps = 0;
for (const [i, side] of [[5, "right"], [6, "bottom"], [7, "right"], [8, "bottom"]]) {
  const last = M.groups(deep)[M.groups(deep).length - 1].id;
  const after = M.split(deep, C(i), last, side);
  if (after !== deep) steps += 1;
  deep = after;
}
out.deep = [steps, M.check(deep)];
out.focus = [M.focusGroup(two, "g1").focus, M.focusGroup(two, "g9") === two, M.focusNth(two, 1).focus, M.focusNth(two, 5) === two, M.focusNth(two, 2) === two];
out.move = [tabsOf(M.move(two, A, { group: "g2", index: 0 })), M.move(two, A, { group: "g9" }) === two,
  tabsOf(M.move(two, B, { group: "g1" })), M.move(two, B, { group: "g2", index: 0 }) === two];
const moved = M.move(two, A, { group: "g2" });
out.moveFocus = [moved.focus, M.front(moved)];
out.replace = [tabsOf(M.replace(M.initial(["new"]), "new", E)), M.replace(two, "new", E) === two, tabsOf(M.replace(two, A, B))];
const notes = freeze(M.open(two, "n:a"));
out.replaceNote = [M.find(M.replace(notes, "n:a", "n:b"), "n:b") !== null, M.replace(notes, "n:a", "n:a") === notes];
out.closeGroup = [tabsOf(M.closeGroup(two, "g2")), M.closeGroup(two, "g2").focus, M.closeGroup(l, "g1") === l, M.closeGroup(two, "g9") === two,
  M.closeGroup(two, "g1").root.tabs];
out.resize = [M.resize(two, [], 0, 100).root.sizes, M.resize(two, [], 0, 900).root.sizes, M.resize(two, [], 0, -900).root.sizes,
  M.resize(two, [], 1, 10) === two, M.resize(two, [0], 0, 10) === two, M.resize(two, [], 0, 0) === two];
out.equalize = [M.equalize(M.resize(two, [], 0, 100), []).root.sizes, M.equalize(two, []) === two, M.equalize(l, []) === l];
const max = freeze(M.toggleMax(two, "g1"));
out.max = [max.max, max.focus, M.rects(max), M.seams(max), M.toggleMax(max, "g1").max, M.toggleMax(l, "g1") === l,
  M.focusGroup(max, "g2").max, M.check(max)];
out.preset = ["1", "2", "3", "grid"].map((n) => { const r = M.preset(two, n); return [n, tabsOf(r), r.root.dir || "g", M.check(r)]; });
out.presetBad = [M.preset(two, "9") === two, M.preset(M.preset(two, "1"), "1") !== null];
const one = freeze(M.initial([A]));
out.presetNew = [tabsOf(M.preset(one, "3")), tabsOf(M.preset(one, "grid"))];
const gridful = M.preset(M.initial([A, B, D, E]), "grid");
out.grid = [gridful.root.dir, gridful.root.kids.map((k) => k.dir), M.rects(gridful).map((r) => [r.x, r.y, r.w, r.h])];
const three = freeze(M.preset(l, "3"));
out.rects = M.rects(three).map((r) => [r.x, r.w]);
out.seams = M.seams(three).map((s) => [s.index, s.dir, s.x, s.len, s.now, s.min, s.max]);
out.zones = [M.zoneAt(600, 400, 10, 200), M.zoneAt(600, 400, 590, 200), M.zoneAt(600, 400, 300, 10), M.zoneAt(600, 400, 300, 390),
  M.zoneAt(600, 400, 300, 200), M.zoneAt(600, 400, 121, 200), M.zoneAt(100, 100, 10, 50)];
out.reconcile = [tabsOf(M.reconcile(two, [A, B, D, E])), tabsOf(M.reconcile(two, [A, D])), M.reconcile(two, [A, B, D]) === two,
  tabsOf(M.reconcile(two, [])), tabsOf(M.reconcile(notes, [])), tabsOf(M.reconcile(two, [E]))];
out.serialize = [M.serialize(l), M.serialize(two)];
out.parse = [same(shape(M.parse(M.serialize(two), [A, B, D])), shape(two)), same(shape(M.parse(M.serialize(max), M.chats(max))), shape(max)),
  tabsOf(M.parse(null, [A, B])), tabsOf(M.parse(M.serialize(two), [A]))];
const long = M.open(M.open(two, "n:" + "a".repeat(250)), "n:short");
out.longNote = [JSON.stringify(M.serialize(long)).includes("aaaa"), JSON.stringify(M.serialize(long)).includes("n:short")];
let big = M.open(two, "n:x0");
for (let i = 1; i < 8; i += 1) big = M.open(big, `n:${"ㄱ".repeat(150)}${i}`, { group: "g1" });
const value = M.serialize(big);
const bytes = (v) => unescape(encodeURIComponent(JSON.stringify(v))).length;
out.budget = [bytes(value), M.check(M.parse(value, M.chats(big))), M.chats(M.parse(value, M.chats(big))).length];

// --- garbage -------------------------------------------------------------------------------------
const bad = [null, 1, "x", [], {}, { root: 1 }, { root: { t: "g", tabs: "no" } }, { v: 1, r: "no" }, { v: 1, r: [] },
  { root: { t: "g", id: "g1", tabs: [A, A, A, 5, {}, "zz", "n:" + "q".repeat(5000)], active: 99 } },
  { root: { t: "s", dir: "diag", kids: Array.from({ length: 40 }, (_, i) => ({ t: "g", id: "g1", tabs: [C(i), "n:" + i], active: -1 })), sizes: [1, 2] }, focus: "nope", max: "g1" },
  { root: { t: "s", dir: "row", sizes: [1, 2], kids: [{ t: "g", tabs: [A] }, { t: "g", tabs: [B] }] } },
  (() => { let n = { t: "g", tabs: [A] }; for (let i = 0; i < 9; i += 1) n = { t: "s", dir: i % 2 ? "row" : "col", kids: [n, { t: "g", tabs: [C(20 + i)] }], sizes: [] }; return { root: n }; })(),
  (() => { let r = [[A], 0]; for (let i = 0; i < 40; i += 1) r = [i % 2 ? "r" : "c", [500, 500], r, [[C(i)], 0]]; return { v: 1, f: 7, m: 3, r }; })()];
const loop = { t: "s", dir: "row", kids: [], sizes: [] }; loop.kids.push(loop, loop); bad.push({ root: loop });
out.garbage = bad.map((v) => { try { return [M.check(M.normalize(v, [A, B])), M.check(M.parse(v, [A])), M.check(M.normalize(v))]; } catch (e) { return String(e); } });

// --- fuzz ----------------------------------------------------------------------------------------
let state = 12345;
const rand = (n) => { state = (Math.imul(state, 1664525) + 1013904223) >>> 0; return Math.floor((state / 4294967296) * n); };
const pick = (list) => list[rand(list.length)];
const POOL = [...Array.from({ length: 24 }, (_, i) => C(i)), "new", ...Array.from({ length: 10 }, (_, i) => "n:topics/note" + i), "n:" + "긴".repeat(120)];
const SIDES = ["left", "right", "top", "bottom"];
const failures = [];
let ops = 0, changed = 0, maxBytes = 0, plain = 0, stored = 0, truncated = 0;
for (let seq = 0; seq < 300 && failures.length < 5; seq += 1) {
  let l = freeze(M.initial(Array.from({ length: rand(8) }, () => pick(POOL.slice(0, 25)))));
  for (let step = 0; step < 200; step += 1) {
    const gs = M.groups(l), gid = pick([...gs.map((g) => g.id), "g999"]);
    const all = gs.flatMap((g) => g.tabs);
    const tab = () => (rand(3) ? pick(all) : pick(POOL));
    const path = () => { let n = l.root; const p = []; while (n.t === "s" && rand(2)) { const i = rand(n.kids.length); p.push(i); n = n.kids[i]; } return p; };
    const kind = rand(17);
    const op = [
      () => M.open(l, tab(), rand(2) ? { group: gid, index: rand(6) } : undefined),
      () => M.close(l, tab()), () => M.closeOthers(l, tab()), () => M.closeGroup(l, gid),
      () => M.split(l, tab(), gid, pick(SIDES)), () => M.split(l, tab(), gid, pick(SIDES)),
      () => M.move(l, tab(), { group: gid, index: rand(5) }),
      () => M.resize(l, path(), rand(4), rand(1400) - 700), () => M.equalize(l, path()),
      () => M.preset(l, pick(["1", "2", "3", "grid"])), () => M.toggleMax(l, gid),
      () => M.replace(l, tab(), pick(POOL)),
      () => M.reconcile(l, Array.from({ length: rand(10) }, () => pick(POOL.slice(0, 25)))),
      () => M.focusNth(l, rand(8)), () => M.cycle(l, rand(2) ? 1 : -1), () => M.activate(l, tab()), () => M.focusGroup(l, gid),
    ][kind];
    ops += 1;
    const next = op();
    const broken = M.check(next);
    if (broken) { failures.push([seq, step, kind, broken, shape(next)]); break; }
    if (next !== l) changed += 1;
    else if (JSON.stringify(shape(next)) !== JSON.stringify(shape(l))) failures.push([seq, step, kind, "same object differs"]);
    if (next !== l && JSON.stringify(next) === JSON.stringify(l)) { failures.push([seq, step, kind, "a refusal made a new object"]); break; }
    l = freeze(next);
    const s = M.serialize(l);
    if (s === null) {
      plain += 1;
      if (M.isPlain(l) && !same(tabsOf(M.parse(s, M.chats(l))), tabsOf(M.initial(M.chats(l))))) failures.push([seq, step, kind, "plain parse"]);
    } else {
      stored += 1;
      const size = bytes(s);
      maxBytes = Math.max(maxBytes, size);
      const back = M.parse(s, M.chats(l));
      if (M.check(back)) failures.push([seq, step, kind, "parse " + M.check(back)]);
      const long = M.groups(l).some((g) => g.tabs.some((t) => t.length > 200));
      const kept = M.groups(back).reduce((n, g) => n + g.tabs.length, 0), had = M.groups(l).reduce((n, g) => n + g.tabs.length, 0);
      if (kept !== had) { truncated += 1; if (!long && size < 900) failures.push([seq, step, kind, "lost tabs", kept, had]); }
      else if (!same(shape(back), shape(l))) failures.push([seq, step, kind, "round trip", shape(back), shape(l)]);
    }
    if (failures.length >= 5) break;
  }
}
out.fuzz = { failures, ops, changed, maxBytes, plain, stored, truncated };
(globalThis.print || console.log)(JSON.stringify(out));
"""


def run_probe(tmp_path):
    model = web.STATIC / "dockmodel.js"
    path = model.as_uri() if "node" in ENGINE[0] else str(model)
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE.replace("%MODEL%", path), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return run_probe(tmp_path_factory.mktemp("dock"))


C = lambda i: "c" + str(i).zfill(10)  # noqa: E731
A, B, D, E = C(1), C(2), C(3), C(4)


def test_initial_and_looking(got):
    assert got["initial"] == [[[A, B, D]], None, [["new"]], [["new"]]]
    assert got["front"] == [A, [A, B, D], 1, None, "note", "chat", True]


def test_open_activate_cycle(got):
    assert got["openNew"] == [[A, B, D, E]] and got["openSame"] and got["openOther"] == B
    assert got["openAt"] == [[A, E, B, D]] and got["openBad"]
    assert got["activate"] == [D, True, True]
    assert got["cycle"][:2] == [D, B] and got["cycle"][3] == 0


def test_close_takes_the_right_neighbour_else_the_left(got):
    assert got["close"] == [[[B, D]], B, B, True]
    assert got["closeLast"] == [True, [["new"]]]
    assert got["closeOthers"] == [[[B]], [A], True]


def test_split_on_every_side_and_the_refusals(got):
    tabs, direction, sizes, focus, broken, plain = got["split"]
    assert tabs == [[A, D], [B]] and direction == "row" and sizes == [500, 500] and focus == "g2" and broken is None and plain is False
    assert got["splitSides"] == [["row", [[B], [A, D]]], ["col", [[B], [A, D]]], ["col", [[A, D], [B]]]]
    assert got["splitRefused"][0] and got["splitRefused"][2] and got["splitRefused"][3]
    assert got["splitNew"] == [[A, B, D], ["n:notes/a"]]
    groups, refused, sizes, broken = got["six"]
    assert groups == 6 and refused and sum(sizes) == 1000 and min(sizes) >= 150 and broken is None
    assert got["deep"][0] >= 2 and got["deep"][1] is None


def test_focus_move_replace_close_group(got):
    assert got["focus"] == ["g1", True, "g1", True, True]
    assert got["move"] == [[[D], [A, B]], True, [[A, D, B]], True]
    assert got["moveFocus"] == ["g2", A]
    assert got["replace"] == [[[E]], True, [[D], [B]]]
    assert got["replaceNote"] == [True, True]
    assert got["closeGroup"] == [[[A, D]], "g1", True, True, [B]]


def test_sizes_maximise_and_presets(got):
    assert got["resize"] == [[600, 400], [850, 150], [150, 850], True, True, True]
    assert got["equalize"] == [[500, 500], True, True]
    max_, focus, rects, seams, off, one, other, broken = got["max"]
    assert (max_, focus, off, one, other, broken) == ("g1", "g1", None, True, None, None)
    assert rects == [{"id": "g1", "x": 0, "y": 0, "w": 1000, "h": 1000}] and seams == []
    for name, tabs, direction, broken in got["preset"]:
        assert broken is None, name
        assert len(tabs) == {"1": 1, "2": 2, "3": 3, "grid": 4}[name]  # the grid's empty slot gets a new chat
        assert sorted(t for group in tabs for t in group if t != "new") == [A, B, D]
    assert got["presetNew"] == [[[A], ["new"]], [[A], ["new"]]]
    direction, kids, rects = got["grid"]
    assert direction == "col" and kids == ["row", "row"]
    assert rects == [[0, 0, 500, 500], [500, 0, 500, 500], [0, 500, 500, 500], [500, 500, 500, 500]]


def test_rects_seams_and_zones(got):
    assert got["rects"] == [[0, 334], [334, 333], [667, 333]]
    # index, direction, x, length, size of the first side, its limits
    assert got["seams"] == [[0, "row", 334, 1000, 334, 150, 517], [1, "row", 667, 1000, 333, 150, 516]]
    assert got["zones"] == ["left", "right", "top", "bottom", "center", "center", "left"]


def test_reconcile(got):
    assert got["reconcile"][0] == [[A, D], [B, E]]  # a new chat joins the focused group (g2)
    assert got["reconcile"][1] == [[A, D]] and got["reconcile"][2] is True
    assert got["reconcile"][3] == [["new"]]
    assert got["reconcile"][4] == [["n:a"]]
    assert got["reconcile"][5] == [[E]]


def test_storing_reading_back_and_the_budget(got):
    plain, two = got["serialize"]
    assert plain is None and two == {"v": 1, "f": 1, "m": -1, "r": ["r", [500, 500], [[A, D], 0], [[B], 0]]}
    assert got["parse"] == [True, True, [[A, B]], [[A]]]
    assert got["longNote"] == [False, True]
    size, broken, chats = got["budget"]
    assert size <= 1024 and broken is None and chats == 3


def test_garbage_never_throws_and_comes_out_valid(got):
    assert got["garbage"] == [[None, None, None]] * len(got["garbage"])


def test_fuzz(got):
    fuzz = got["fuzz"]
    assert fuzz["failures"] == []
    assert fuzz["ops"] == 60000 and fuzz["changed"] > 10000
    assert fuzz["maxBytes"] <= 1024 and fuzz["stored"] > 1000
