"""The dashboard grid engine in JavaScript (static/dashlayout.js, and the list/layout part of static/dashgrid.js).

The modules are pure, so they run here in a JavaScript engine (`jsc -m`, as test_treefold.py does): unit cases of every
function of design-dash-grid §2, seeded fuzz of the invariants of §2.10, a speed check with 100 cards, the per-kind table
against dash_fs.SIZES, the ops list (record, layoutOf, plan), and the PARITY test: 500 seeded cases made in Python are run
through both engines and must give equal JSON (askdb/dash_layout.py is the twin). The pointer and the DOM are checked in
a browser; the source is read for the parts that must be there (test_static_dashpage.py)."""
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

HEAD = r"""
import * as L from "%LAYOUT%";
import * as G from "%GRID%";
const out = {};
const show = (v) => JSON.stringify(v);
"""
TAIL = '\n(globalThis.print || console.log)(JSON.stringify(out));\n'


def run(body: str, tmp_path, *, data=None, timeout=120):
    """Runs `body` after the imports (L = dashlayout.js, G = dashgrid.js); `DATA` holds `data`. Returns the printed JSON."""
    def where(name):
        path = web.STATIC / name
        return path.as_uri() if "node" in ENGINE[0] else str(path)
    source = HEAD.replace("%LAYOUT%", where("dashlayout.js")).replace("%GRID%", where("dashgrid.js"))
    source += f"const DATA = {json.dumps(data)};\n" + body + TAIL
    probe = tmp_path / "probe.mjs"
    probe.write_text(source, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


LIMITS = "{ minW: 2, maxW: 12, minH: 2, maxH: 24 }"


def test_engine_units(tmp_path):
    got = run(r"""
const A = { a: [0, 0, 6, 4], b: [6, 0, 6, 2], c: [6, 2, 6, 2], d: [0, 4, 12, 2] };
const frozen = JSON.stringify(A);
out.overlaps = [L.overlaps([0, 0, 2, 2], [2, 0, 2, 2]), L.overlaps([0, 0, 3, 2], [2, 1, 2, 2]), L.overlaps([0, 0, 2, 2], [0, 2, 2, 2])];
out.reading = L.readingOrder({ b: [3, 0, 3, 2], a: [3, 0, 3, 2], c: [0, 2, 3, 2], d9: [0, 0, 3, 2], d10: [0, 0, 3, 2] });
out.valid = [L.valid(A), L.valid({ a: [0, 0, 6, 4], b: [5, 0, 6, 2] }), L.valid({ a: [0, 0, 1, 4] }), L.valid({ a: [10, 0, 3, 2] }),
  L.valid({ a: [0, 999, 4, 2] }), L.valid({ a: [0, 0, 4, 25] }), L.valid({ a: [0, 0, 4, 24] }), L.valid({})];
out.legacyW = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12].map(L.legacyW);
out.legacyH = [2, 3, 4, 5, 6, 12, 13, 14, 20].map(L.legacyH);
out.fitRows = [0, 40, 41, 96, 208].map(L.fitRows);
// flowPack: a wide card after a narrow one wraps, a short one fills the gap beside a tall one
out.flowWrap = L.flowPack(["a", "b", "c", "d"], { a: [8, 2], b: [6, 2], c: [4, 4], d: [12, 2] });
out.flowTall = L.flowPack(["t", "x", "y", "z"], { t: [4, 6], x: [4, 2], y: [4, 2], z: [6, 2] });
out.flowTwelveAfterThree = L.flowPack(["s", "f", "n"], { s: [3, 2], f: [12, 2], n: [3, 2] });
out.flowCut = L.flowPack(["a"], { a: [20, 2] });
// firstFree
out.freeHole = L.firstFree({ a: [0, 0, 6, 2], b: [6, 0, 3, 2], c: [0, 2, 12, 2] }, 3, 2);
out.freeBottom = L.firstFree({ a: [0, 0, 12, 2] }, 12, 4);
out.freeEmpty = L.firstFree({}, 6, 6);
out.freeBesideTall = L.firstFree({ a: [0, 0, 6, 6], b: [6, 0, 6, 2] }, 6, 2);
// sweep, its three modes
const over = { a: [0, 0, 6, 4], b: [3, 2, 6, 4], c: [0, 4, 4, 2] };
out.sweepPlain = L.sweep(over, null, false);
out.sweepFirstTie = L.sweep({ a: [0, 0, 6, 4], b: [3, 0, 6, 4] }, "b", false);
out.sweepFirstTieOther = L.sweep({ a: [0, 0, 6, 4], b: [3, 0, 6, 4] }, "a", false);
out.sweepFirstBelow = L.sweep({ a: [0, 0, 6, 4], b: [3, 2, 6, 4] }, "b", false);
out.sweepPin = L.sweep({ a: [0, 0, 6, 4], b: [3, 2, 6, 4] }, "b", true);
out.sweepPinNeverMoves = L.sweep(over, "c", true).c;
out.sweepKeepsValid = L.valid(L.sweep(over, "b", true));
// compact
out.compact = L.compact({ a: [0, 3, 4, 2], b: [4, 5, 4, 2], c: [0, 9, 8, 2], d: [8, 7, 4, 2] });
out.compactIdempotent = show(L.compact(L.compact({ a: [0, 3, 4, 2], b: [4, 5, 4, 2], c: [0, 9, 8, 2] }))) === show(L.compact({ a: [0, 3, 4, 2], b: [4, 5, 4, 2], c: [0, 9, 8, 2] }));
// moveTo
out.moveFree = L.moveTo(A, "b", 6, 6, false);
out.moveClampX = L.moveTo(A, "b", 99, 0, false).b;
out.moveClampLow = L.moveTo(A, "b", -5, -5, false).b;
out.moveClampY = L.moveTo(A, "b", 0, 5000, false).b;
out.movePush = L.moveTo({ a: [0, 0, 6, 2], b: [6, 0, 6, 2] }, "b", 0, 0, false);
out.moveCompact = L.moveTo({ a: [0, 0, 6, 2], b: [6, 0, 6, 2], c: [0, 2, 6, 2] }, "a", 6, 0, true);
// the eight handles of a card at [4, 4, 4, 4] with room all round, and both clamps
const R = { r: [4, 4, 4, 4] }, lim = { minW: 3, maxW: 7, minH: 3, maxH: 7 };
const one = (handle, dx, dy) => L.resizeFrom(R, "r", handle, dx, dy, lim, false).r;
out.handles = { e: one("e", 2, 9), w: one("w", -2, 9), s: one("s", 9, 2), n: one("n", 9, -2), se: one("se", 1, 1), sw: one("sw", -1, 1), ne: one("ne", 1, -1), nw: one("nw", -1, -1) };
out.clampHigh = { e: one("e", 50, 0), w: one("w", -50, 0), s: one("s", 0, 50), n: one("n", 0, -50) };
out.clampLow = { e: one("e", -50, 0), w: one("w", 50, 0), s: one("s", 0, -50), n: one("n", 0, 50) };
out.clampEdge = { e: L.resizeFrom({ r: [8, 0, 2, 2] }, "r", "e", 50, 0, { minW: 2, maxW: 12, minH: 2, maxH: 24 }, false).r,
  w: L.resizeFrom({ r: [3, 4, 2, 2] }, "r", "w", -50, 0, { minW: 2, maxW: 12, minH: 2, maxH: 24 }, false).r,
  n: L.resizeFrom({ r: [0, 3, 2, 2] }, "r", "n", 0, -50, { minW: 2, maxW: 12, minH: 2, maxH: 24 }, false).r };
out.resizePushes = L.resizeFrom({ a: [0, 0, 6, 2], b: [0, 2, 6, 2] }, "a", "s", 0, 3, { minW: 2, maxW: 12, minH: 2, maxH: 24 }, false);
// autoArrange
out.arrange = L.autoArrange({}, ["a", "b", "c"], { a: [6, 2], b: [6, 4], c: [12, 2] }, true);
out.arrangeKeepsHoles = L.autoArrange({}, ["a", "b"], { a: [12, 2], b: [12, 2] }, false);
// nudge
const N = { a: [0, 0, 6, 2], b: [6, 0, 6, 2] };
out.nudgeEdges = [L.nudge(N, "a", -1, 0, false), L.nudge(N, "b", 1, 0, false), L.nudge(N, "a", 0, -1, false), L.nudge(N, "a", 0, 1, false)];
out.nudgeDown = L.nudge({ a: [0, 0, 6, 2], b: [0, 2, 6, 2] }, "a", 0, 1, false);
out.nudgeSpring = L.nudge({ a: [0, 0, 6, 2], b: [6, 0, 6, 2] }, "b", 0, 1, true);
out.nudgeRight = L.nudge({ a: [0, 0, 3, 2] }, "a", 1, 0, false);
out.untouched = show(A) === frozen;
""", tmp_path)
    assert got["overlaps"] == [False, True, False]
    assert got["reading"] == ["d10", "d9", "a", "b", "c"]
    assert got["valid"] == [True, False, False, False, False, False, True, True]
    assert got["legacyW"] == [3, 3, 4, 6, 6, 8, 8, 8, 12, 12, 12]
    assert got["legacyH"] == [1, 2, 2, 3, 3, 6, 6, 6, 6]
    assert got["fitRows"] == [1, 1, 2, 2, 4]
    assert got["flowWrap"] == {"a": [0, 0, 8, 2], "b": [0, 2, 6, 2], "c": [6, 2, 4, 4], "d": [0, 6, 12, 2]}
    assert got["flowTall"] == {"t": [0, 0, 4, 6], "x": [4, 0, 4, 2], "y": [8, 0, 4, 2], "z": [4, 2, 6, 2]}
    assert got["flowTwelveAfterThree"] == {"s": [0, 0, 3, 2], "f": [0, 2, 12, 2], "n": [0, 4, 3, 2]}
    assert got["flowCut"] == {"a": [0, 0, 12, 2]}
    assert got["freeHole"] == [9, 0] and got["freeBottom"] == [0, 2] and got["freeEmpty"] == [0, 0] and got["freeBesideTall"] == [6, 2]
    assert got["sweepPlain"] == {"a": [0, 0, 6, 4], "b": [3, 4, 6, 4], "c": [0, 8, 4, 2]}
    assert got["sweepFirstTie"] == {"a": [0, 4, 6, 4], "b": [3, 0, 6, 4]}
    assert got["sweepFirstTieOther"] == {"a": [0, 0, 6, 4], "b": [3, 4, 6, 4]}
    assert got["sweepFirstBelow"] == {"a": [0, 0, 6, 4], "b": [3, 4, 6, 4]}  # dropped under a card whose top is above its own
    assert got["sweepPin"] == {"a": [0, 6, 6, 4], "b": [3, 2, 6, 4]}
    assert got["sweepPinNeverMoves"] == [0, 4, 4, 2] and got["sweepKeepsValid"] is True
    assert got["compact"] == {"a": [0, 0, 4, 2], "b": [4, 0, 4, 2], "c": [0, 2, 8, 2], "d": [8, 0, 4, 2]}
    assert got["compactIdempotent"] is True
    assert got["moveFree"] == {"a": [0, 0, 6, 4], "b": [6, 6, 6, 2], "c": [6, 2, 6, 2], "d": [0, 4, 12, 2]}
    assert got["moveClampX"] == [6, 0, 6, 2] and got["moveClampLow"] == [0, 0, 6, 2] and got["moveClampY"] == [0, 998, 6, 2]
    assert got["movePush"] == {"a": [0, 2, 6, 2], "b": [0, 0, 6, 2]}  # the dropped card wins the tie at the same top
    assert got["moveCompact"] == {"a": [6, 0, 6, 2], "b": [6, 2, 6, 2], "c": [0, 0, 6, 2]}
    assert got["handles"] == {"e": [4, 4, 6, 4], "w": [2, 4, 6, 4], "s": [4, 4, 4, 6], "n": [4, 2, 4, 6],
                              "se": [4, 4, 5, 5], "sw": [3, 4, 5, 5], "ne": [4, 3, 5, 5], "nw": [3, 3, 5, 5]}
    assert got["clampHigh"] == {"e": [4, 4, 7, 4], "w": [1, 4, 7, 4], "s": [4, 4, 4, 7], "n": [4, 1, 4, 7]}
    assert got["clampLow"] == {"e": [4, 4, 3, 4], "w": [5, 4, 3, 4], "s": [4, 4, 4, 3], "n": [4, 5, 4, 3]}
    assert got["clampEdge"] == {"e": [8, 0, 4, 2], "w": [0, 4, 5, 2], "n": [0, 0, 2, 5]}
    assert got["resizePushes"] == {"a": [0, 0, 6, 5], "b": [0, 5, 6, 2]}
    assert got["arrange"] == {"a": [0, 0, 6, 2], "b": [6, 0, 6, 4], "c": [0, 4, 12, 2]}
    assert got["arrangeKeepsHoles"] == {"a": [0, 0, 12, 2], "b": [0, 2, 12, 2]}
    assert got["nudgeEdges"][:3] == [None, None, None]
    assert got["nudgeEdges"][3] == {"a": [0, 1, 6, 2], "b": [6, 0, 6, 2]}  # one row down is allowed down to the bottom of the page
    assert got["nudgeDown"] == {"a": [0, 1, 6, 2], "b": [0, 3, 6, 2]}
    assert got["nudgeSpring"] is None  # with 자동 정렬 on a card with nothing above it springs back at every step: the edge
    assert got["nudgeRight"]["a"] == [1, 0, 3, 2]
    assert got["untouched"] is True


def test_settle_steps(tmp_path):
    got = run(r"""
const card = (id, w, h) => ({ id, w, h });
const block = (items, extra = {}) => ({ version: 1, cols: 12, compact: false, items, ...extra });
const trim = (r) => ({ compact: r.compact, order: r.order, items: r.items, legacy: r.legacy, changed: r.changed });
// 0. parse: garbage is no block
const cards3 = [card("a", 6, 2), card("b", 6, 2), card("c", 12, 1)];
out.noBlock = trim(L.settle(cards3, null));
out.garbage = [L.settle(cards3, "x").compact, L.settle(cards3, { version: 2, cols: 12, items: {} }).changed, L.settle(cards3, { version: 1, cols: 6, items: {} }).changed,
  L.settle(cards3, { version: 1, cols: 12, items: [] }).changed, L.settle(cards3, { version: true, cols: 12, items: {} }).changed];
out.compactDefault = L.settle([card("a", 6, 2)], { version: 1, cols: 12, items: { a: [0, 0, 6, 4] } }).compact;
out.compactGiven = L.settle([card("a", 6, 2)], { version: 1, cols: 12, compact: false, items: { a: [0, 0, 6, 4] } }).compact;
// 1. keep: an entry of no card is dropped; bad entries are dropped silently (the card is placed again)
out.dropped = trim(L.settle([card("a", 6, 2)], block({ a: [0, 0, 6, 4], gone: [0, 4, 6, 4] })));
out.badEntries = Object.keys(L.settle([card("a", 6, 2), card("b", 6, 2)], block({ a: [0, 0, 6, 4], b: [0, 0, 6, true] }), true).items);
out.badValues = [[0, 0, 6], [0, 0, 6.5, 2], [-1, 0, 6, 2], [0, 0, 0, 2], [8, 0, 6, 2], [0, 0, 6, 0], [0, 999, 6, 2], ["0", 0, 6, 2]].map((r) =>
  L.settle([card("a", 6, 2)], block({ a: r }), true).items.a);
// 2. none: the flow of the legacy sizes, doubled; no compaction ever; changed
const flowed = L.settle([card("a", 3, 1), card("b", 12, 2), card("c", 3, 1), card("d", 8, 3)], null);
out.none = trim(flowed);
out.noneUnknown = L.settle([card("a", "x", null), card("b", 3, 9)], null).items;
out.noneEmpty = trim(L.settle([], null));
// 3. resized by the old app: per dimension
const base = block({ a: [0, 0, 6, 4], b: [6, 0, 6, 4] });
out.resizedW = L.settle([card("a", 3, 2), card("b", 6, 2)], base).items;
out.resizedH = L.settle([card("a", 6, 3), card("b", 6, 2)], base).items;
out.resizedX = L.settle([card("a", 6, 2), card("b", 12, 2)], base).items.b;
out.sameLegacy = trim(L.settle([card("a", 6, 2), card("b", 6, 2)], base));
out.fiveWide = trim(L.settle([card("a", 6, 2), card("b", 8, 2)], block({ a: [0, 0, 5, 3], b: [5, 0, 7, 3] })));
out.skippedByTrust = L.settle([card("a", 3, 1), card("b", 3, 1)], base, true).items;
out.unknownKeepsItem = L.settle([card("a", "wide", "tall"), card("b", 6, 2)], base).items.a;
// 4. reordered by the old app: everything flows again in file order, sizes kept
out.reordered = trim(L.settle([card("b", 6, 2), card("a", 6, 2)], base));
out.reorderedTrust = L.settle([card("b", 6, 2), card("a", 6, 2)], base, true).changed;
// 5. new cards: the first free cell at the legacy size (a gap beside the tall one is used)
out.added = L.settle([card("a", 6, 2), card("b", 6, 1), card("n", 3, 1)], block({ a: [0, 0, 6, 4], b: [6, 0, 6, 2] })).items.n;
out.addedBottom = L.settle([card("a", 12, 2), card("n", 12, 1)], block({ a: [0, 0, 12, 4] })).items.n;
// 6. clamp and 7. collisions
out.clamped = L.settle([card("a", 6, 2)], block({ a: [0, 0, 1, 1] }), true).items.a;
out.overlapping = trim(L.settle([card("a", 6, 2), card("b", 6, 2)], block({ a: [0, 0, 6, 4], b: [3, 2, 6, 4] }), true));
out.overlappingCompact = L.settle([card("a", 6, 2), card("b", 6, 2), card("c", 6, 2)], block({ a: [0, 0, 6, 4], b: [3, 2, 6, 4], c: [0, 20, 6, 4] }, { compact: true }), true).items;
out.cleanKeptVerbatim = trim(L.settle([card("a", 6, 2), card("b", 6, 2)], block({ a: [0, 4, 6, 4], b: [6, 8, 6, 4] }, { compact: true }), true));
// the properties: settle of its own output with the same cards changes nothing
const again = (cards, b) => { const first = L.settle(cards, b); const second = L.settle(cards, block(first.items, { compact: first.compact })); return [second.changed, show(second.items) === show(first.items)]; };
out.stable = [again(cards3, null), again([card("a", 3, 1), card("b", 12, 2)], base), again([card("b", 6, 2), card("a", 6, 2)], base)];
out.legacyOut = L.settle([card("a", 6, 2)], block({ a: [0, 0, 5, 3] })).legacy;
""", tmp_path)
    assert got["noBlock"]["compact"] is False and got["noBlock"]["changed"] is True
    assert got["noBlock"]["items"] == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4], "c": [0, 4, 12, 2]}
    assert got["noBlock"]["order"] == ["a", "b", "c"] and got["noBlock"]["legacy"] == {"a": [6, 2], "b": [6, 2], "c": [12, 1]}
    assert got["garbage"] == [False, True, True, True, True]
    assert got["compactDefault"] is True and got["compactGiven"] is False
    assert got["dropped"]["items"] == {"a": [0, 0, 6, 4]} and got["dropped"]["changed"] is True
    assert sorted(got["badEntries"]) == ["a", "b"]
    assert got["badValues"] == [[0, 0, 6, 4]] * 8  # a bad entry is no entry: the card is placed at its legacy size
    assert got["none"]["items"] == {"a": [0, 0, 3, 2], "b": [0, 2, 12, 4], "c": [0, 6, 3, 2], "d": [3, 6, 8, 6]}
    assert got["none"]["compact"] is False and got["none"]["changed"] is True
    assert got["noneUnknown"] == {"a": [0, 0, 6, 6], "b": [6, 0, 6, 6]}
    assert got["noneEmpty"]["items"] == {} and got["noneEmpty"]["changed"] is True
    assert got["resizedW"] == {"a": [0, 0, 3, 4], "b": [6, 0, 6, 4]}
    assert got["resizedH"] == {"a": [0, 0, 6, 6], "b": [6, 0, 6, 4]}
    assert got["resizedX"] == [0, 4, 12, 4]  # x pulled in so that it fits; then the collision sends it below the first
    assert got["sameLegacy"]["changed"] is False and got["sameLegacy"]["items"] == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4]}
    assert got["fiveWide"]["changed"] is False and got["fiveWide"]["legacy"] == {"a": [6, 2], "b": [8, 2]}
    assert got["skippedByTrust"] == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4]}
    assert got["unknownKeepsItem"] == [0, 0, 6, 4]
    assert got["reordered"]["items"] == {"b": [0, 0, 6, 4], "a": [6, 0, 6, 4]} and got["reordered"]["order"] == ["b", "a"]
    assert got["reordered"]["changed"] is True and got["reorderedTrust"] is False
    assert got["added"] == [6, 2, 3, 2] and got["addedBottom"] == [0, 4, 12, 2]
    assert got["clamped"] == [0, 0, 2, 2]
    assert got["overlapping"]["items"] == {"a": [0, 0, 6, 4], "b": [3, 4, 6, 4]} and got["overlapping"]["changed"] is True
    assert got["overlappingCompact"] == {"a": [0, 0, 6, 4], "b": [3, 4, 6, 4], "c": [0, 8, 6, 4]}
    assert got["cleanKeptVerbatim"]["items"] == {"a": [0, 4, 6, 4], "b": [6, 8, 6, 4]} and got["cleanKeptVerbatim"]["changed"] is False
    assert got["stable"] == [[False, True]] * 3
    assert got["legacyOut"] == {"a": [6, 2]}


def test_kinds_table_matches_the_server_sizes(tmp_path):
    from askdb import dash_fs
    got = run("out.kinds = L.KINDS;", tmp_path)["kinds"]
    assert set(got) == {"number", "chart", "table", "text", "link", "image", "wiki", "diagram", "svg", "pictures", "app", "other"}
    for kind, (w, h) in dash_fs.SIZES.items():
        key = kind if kind in got else {"snap": "table"}.get(kind)
        assert key, kind
        assert [got[key]["w"], got[key]["h"]] == [w, 2 * h], kind
    for kind, row in got.items():
        assert row["minW"] <= row["w"] <= row["maxW"] and row["minH"] <= row["h"] <= row["maxH"], kind
        assert row["minW"] <= row["small"][0] <= row["maxW"] and row["minH"] <= row["small"][1] <= row["maxH"], kind
        assert row["minW"] <= row["large"][0] <= row["maxW"] and row["minH"] <= row["large"][1] <= row["maxH"], kind
        assert row["minW"] >= 2 and row["minH"] >= 2 and row["maxW"] <= 12 and row["maxH"] <= 24, kind
    assert got["number"]["rank"] == got["link"]["rank"] == 0
    assert all(got[k]["rank"] == 2 for k in ("table", "app", "text"))
    assert all(got[k]["rank"] == 1 for k in ("chart", "image", "svg", "pictures", "wiki", "diagram", "other"))


FUZZ = r"""
// mulberry32: the same numbers on every engine
const rng = (seed) => { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; };
const bad = [];
const pick = (r, n) => Math.floor(r() * n);
const between = (r, lo, hi) => lo + pick(r, hi - lo + 1);
const ABC = "abcdefghijklmnopqrstuvwxyz";
const freeze = (v) => JSON.stringify(v);
const inside = (items) => Object.values(items).every(([x, y, w, h]) => x >= 0 && x + w <= 12 && y >= 0 && y + h <= 1000 && w >= 2 && h >= 2 && h <= 24);
const same = (a, b) => JSON.stringify(Object.keys(a).sort().map((k) => [k, a[k]])) === JSON.stringify(Object.keys(b).sort().map((k) => [k, b[k]]));
const check = (name, seed, ok, extra) => { if (!ok) bad.push([name, seed, extra]); };
for (let seed = 1; seed <= 2000; seed += 1) {
  const r = rng(seed);
  const n = between(r, 1, 24);
  const ids = Array.from({ length: n }, (_, i) => `${ABC[i]}${i % 3 ? "" : i * 7}`);
  const sizes = {};
  for (const id of ids) sizes[id] = [between(r, 2, 12), between(r, 2, 8)];
  const order = ids.slice().sort(() => r() - 0.5);
  const flow = L.flowPack(order, sizes);
  const items = r() < 0.5 ? flow : L.compact(flow);
  const compact = r() < 0.5;
  const before = freeze(items);
  check("flow valid", seed, L.valid(flow));
  check("compact valid", seed, L.valid(L.compact(flow)));
  const id = ids[pick(r, n)];
  const moved = L.moveTo(items, id, between(r, -3, 15), between(r, -3, 40), compact);
  check("move", seed, L.valid(moved) && inside(moved) && Object.keys(moved).length === n && same(Object.fromEntries(Object.keys(moved).map((k) => [k, 0])), Object.fromEntries(ids.map((k) => [k, 0]))) && moved[id][2] === items[id][2] && moved[id][3] === items[id][3]);
  const handle = ["n", "s", "e", "w", "ne", "nw", "se", "sw"][pick(r, 8)];
  const [, , w0, h0] = items[id];
  const limits = { minW: between(r, 2, w0), maxW: between(r, w0, 12), minH: between(r, 2, h0), maxH: between(r, h0, 24) };
  const resized = L.resizeFrom(items, id, handle, between(r, -9, 9), between(r, -9, 9), limits, compact);
  const [, , w1, h1] = resized[id];
  check("resize", seed, L.valid(resized) && inside(resized) && Object.keys(resized).length === n && w1 >= limits.minW && w1 <= limits.maxW && h1 >= limits.minH && h1 <= limits.maxH, [handle, limits, items[id], resized[id]]);
  const arranged = L.autoArrange(items, order, sizes, compact);
  check("arrange", seed, L.valid(arranged) && Object.keys(arranged).length === n);
  // sweep of rects that overlap
  const rough = {};
  for (const k of ids) { const w = between(r, 2, 8), h = between(r, 2, 6); rough[k] = [between(r, 0, 12 - w), between(r, 0, 10), w, h]; }
  const first = r() < 0.5 ? null : ids[pick(r, n)];
  const swept = L.sweep(rough, first, r() < 0.5);
  check("sweep", seed, L.valid(swept) && Object.keys(swept).length === n && ids.every((k) => swept[k][1] >= rough[k][1] && swept[k][0] === rough[k][0]));
  // settle: a card list and any block, good or garbage
  const cards = ids.map((k) => ({ id: k, w: [3, 4, 6, 8, 12, 5, null, "x", 3.5][pick(r, 9)], h: [1, 2, 3, 6, 7, 0, null, true, -1][pick(r, 9)] }));
  const kind = pick(r, 6);
  const block = kind === 0 ? null : kind === 1 ? "garbage" : kind === 2 ? { version: 1, cols: 12, compact: r() < 0.5, items: Object.fromEntries(ids.filter(() => r() < 0.7).map((k) => [k, [between(r, -2, 14), between(r, -2, 30), between(r, 0, 14), between(r, 0, 30)]])) }
    : kind === 3 ? { version: 1, cols: 12, items: Object.fromEntries(Object.entries(items).filter(() => r() < 0.8)) }
    : kind === 4 ? { version: 1, cols: 12, compact: true, items: { ...items, stranger: [0, 0, 3, 2] } } : { version: 2, cols: 12, items: items };
  const trust = r() < 0.3;
  const settled = L.settle(cards, block, trust);
  check("settle valid", seed, L.valid(settled.items) && Object.keys(settled.items).length === n && ids.every((k) => settled.items[k] && settled.legacy[k]) && settled.order.length === n);
  // the file as the server writes it: cards in reading order, each with its legacy size
  const written = settled.order.map((k) => ({ id: k, w: settled.legacy[k][0], h: settled.legacy[k][1] }));
  const again = L.settle(written, { version: 1, cols: 12, compact: settled.compact, items: settled.items });
  check("settle twice", seed, again.changed === false && same(again.items, settled.items) && again.order.join() === settled.order.join(), [again.changed]);
  const twice = L.settle(written, { version: 1, cols: 12, compact: settled.compact, items: settled.items }, true);
  check("settle trust", seed, twice.changed === false && same(twice.items, settled.items));
  check("input unchanged", seed, freeze(items) === before);
}
out.bad = bad.slice(0, 5);
out.count = bad.length;
"""


def test_fuzz_invariants_hold_for_2000_seeds(tmp_path):
    got = run(FUZZ, tmp_path, timeout=300)
    assert got["count"] == 0, got["bad"]


def test_a_hundred_cards_move_fast(tmp_path):
    got = run(r"""
const items = {};
const ids = Array.from({ length: 100 }, (_, i) => `d${String(i).padStart(3, "0")}`);
const order = ids.slice();
const sizes = Object.fromEntries(ids.map((k, i) => [k, [[3, 4, 6, 12][i % 4], 2 + (i % 5)]]));
let layout = L.autoArrange({}, order, sizes, true);
const start = Date.now();
for (let i = 0; i < 200; i += 1) layout = L.moveTo(layout, ids[(i * 7) % 100], (i * 5) % 12, (i * 3) % 60, true);
out.ms = Date.now() - start;
out.valid = L.valid(layout);
const t2 = Date.now();
for (let i = 0; i < 50; i += 1) L.settle(ids.map((k) => ({ id: k, w: 6, h: 2 })), { version: 1, cols: 12, compact: true, items: layout });
out.settleMs = Date.now() - t2;
""", tmp_path)
    assert got["valid"] is True
    assert got["ms"] < 1000, got  # 200 moves with compaction: far below one frame each
    assert got["settleMs"] < 1000, got


def test_the_list_the_layout_and_the_two_step_save(tmp_path):
    got = run(r"""
const page = { cards: [
  { id: "d1", type: "query", view: "number", w: 3, h: 1, title: "건수" },
  { id: "d2", type: "query", view: "chart", w: 6, h: 3, title: "추이" },
  { id: "d3", type: "text", w: 12, h: 1, text: "글" }],
  layout: { cols: 12, row: 40, gap: 16, compact: true, items: { d1: [0, 0, 3, 2], d2: [3, 0, 6, 6], d3: [0, 6, 12, 2] } } };
// record: one layout op, always last
let ops = G.record([], { op: "card", id: "d1", title: "a" });
ops = G.record(ops, { op: "layout", items: { d1: [0, 0, 3, 2] }, compact: true });
ops = G.record(ops, { op: "card", id: "d2", title: "b" });
ops = G.record(ops, { op: "layout", items: { d1: [1, 0, 3, 2] }, compact: false });
out.recorded = ops.map((o) => o.op);
out.layoutReplaced = ops[ops.length - 1].items.d1;
out.removeMade = G.record(G.record([], { op: "text", text: "x", tmp: "nabc1" }), { op: "remove", id: "nabc1" });
// layoutOf without ops: what the server will do (the page's own, settled)
const plain = G.layoutOf(page, []);
out.plain = [plain.cards.map((c) => c.id), plain.items, plain.compact];
// an old draft: a size op and an order op still mean what they did
const old = G.layoutOf(page, [{ op: "size", id: "d1", w: 6, h: 2 }]);
out.oldSize = old.items.d1;
const oldOrder = G.layoutOf(page, [{ op: "order", order: ["d3", "d1", "d2"] }]);
out.oldOrder = [oldOrder.cards.map((c) => c.id), oldOrder.items];
// a new card is shown at the first free cell at the size of its kind
const added = G.layoutOf(page, [{ op: "link", url: "https://example.org", title: "t", tmp: "nnew1" }]);
out.added = added.items.nnew1;
const appAdded = G.layoutOf(page, [{ op: "app.new", tmp: "napp1", title: "앱", asset: "a1" }]);
out.appAdded = appAdded.items.napp1;
// with a layout op its items are the truth
const moved = G.layoutOf(page, [{ op: "layout", items: { d1: [9, 0, 3, 2], d2: [0, 0, 6, 6], d3: [0, 6, 12, 2] }, compact: false }]);
out.moved = [moved.cards.map((c) => c.id), moved.items.d1, moved.compact];
// plan: no layout op, nothing more to send
const p0 = G.plan(page, [{ op: "card", id: "d1", title: "a" }]);
out.p0 = [p0.first, p0.then([])];
// plan: a layout op and no new card: one request
const lo = { op: "layout", items: { d1: [9, 0, 3, 2], d2: [0, 0, 6, 6], d3: [0, 6, 12, 2] }, compact: true };
const p1 = G.plan(page, [{ op: "card", id: "d1", title: "a" }, lo]);
out.p1 = [p1.first.map((o) => o.op), p1.first[1].items, p1.then([])];
// plan: a new card, then the layout with its real id
const make = { op: "text", text: "새 글", tmp: "nnew2" };
const lo2 = { op: "layout", items: { d1: [0, 0, 3, 2], d2: [3, 0, 6, 6], d3: [0, 6, 12, 2], nnew2: [0, 8, 12, 2] }, compact: true };
const p2 = G.plan(page, [{ op: "remove", id: "d3" }, make, lo2]);
out.p2first = p2.first;
out.p2then = p2.then([{ op: 1, id: "dNEW" }]);
// plan: a draft of the previous release (order and size ops) is sent as the layout it means
const p3 = G.plan(page, [{ op: "order", order: ["d3", "d1", "d2"] }, { op: "size", id: "d1", w: 6, h: 2 }]);
out.p3 = [p3.first.map((o) => o.op), p3.first[0].items, p3.then([])];
// the kind of a card and the limits of its handles
out.kinds = [G.kindOf({ type: "query", view: "number" }), G.kindOf({ type: "snap", view: "chart" }), G.kindOf({ type: "snap" }), G.kindOf({ type: "slot", want: "app" }),
  G.kindOf({ type: "slot" }), G.kindOf({ type: "text" }), G.kindOf({ type: "pictures" }), G.kindOf({ type: "mystery" })];
out.limits = [G.limitsFor("chart", [0, 0, 6, 6]), G.limitsFor("chart", [0, 0, 2, 3]), G.limitsFor("number", [0, 0, 9, 9])];
out.words = [G.sizeWords([0, 0, 6, 4]), G.sizeWords({ w: 3, h: 2 })];
""", tmp_path)
    assert got["recorded"] == ["card", "card", "layout"] and got["layoutReplaced"] == [1, 0, 3, 2]
    assert got["removeMade"] == []
    assert got["plain"][0] == ["d1", "d2", "d3"] and got["plain"][2] is True
    assert got["plain"][1] == {"d1": [0, 0, 3, 2], "d2": [3, 0, 6, 6], "d3": [0, 6, 12, 2]}
    assert got["oldSize"] == [0, 0, 6, 4]
    assert got["oldOrder"][0] == ["d3", "d1", "d2"]
    assert got["added"] == [9, 0, 3, 2] and got["appAdded"] == [0, 8, 12, 10]
    assert got["moved"] == [["d2", "d1", "d3"], [9, 0, 3, 2], False]
    assert got["p0"] == [[{"op": "card", "id": "d1", "title": "a"}], None]
    assert got["p1"][0] == ["card", "layout"] and got["p1"][1] == {"d1": [9, 0, 3, 2], "d2": [0, 0, 6, 6], "d3": [0, 6, 12, 2]} and got["p1"][2] is None
    assert got["p2first"] == [{"op": "remove", "id": "d3"}, {"op": "text", "text": "새 글"}]
    assert got["p2then"]["op"] == "layout" and got["p2then"]["compact"] is True and "nnew2" not in got["p2then"]["items"]
    assert got["p2then"]["items"]["dNEW"] == [0, 6, 12, 2]  # d3 left in the same save: 자동 정렬 closes its row
    assert got["p3"] == [["layout"], {"d3": [0, 0, 12, 2], "d1": [0, 2, 6, 4], "d2": [6, 2, 6, 6]}, None]
    assert got["kinds"] == ["number", "chart", "table", "app", "other", "text", "pictures", "other"]
    assert got["limits"][0] == {"minW": 3, "maxW": 12, "minH": 4, "maxH": 16}
    assert got["limits"][1] == {"minW": 2, "maxW": 12, "minH": 3, "maxH": 16}
    assert got["limits"][2] == {"minW": 2, "maxW": 9, "minH": 2, "maxH": 9}
    assert got["words"] == ["너비 6칸 · 높이 4줄", "너비 3칸 · 높이 2줄"]


# --- parity with askdb/dash_layout.py -----------------------------------------------------------------------------

POOL = ["a", "b", "c", "d9", "d10", "d1", "e", "Z", "m_1", "m-2", "x1", "x10", "x2", "q", "r", "s", "t", "u", "v", "w"]
HANDLES = ["n", "s", "e", "w", "ne", "nw", "se", "sw"]


def _flow(layout, rng, n):
    ids = rng.sample(POOL, n)
    sizes = {i: [rng.randint(2, 12), rng.randint(2, 8)] for i in ids}
    order = ids[:]
    rng.shuffle(order)
    return ids, sizes, order, layout.flow_pack(order, sizes)


def make_cases(layout, count=500, seed=20241217):
    rng = random.Random(seed)
    cases = []
    kinds = ["flowPack", "sweep", "compact", "moveTo", "resizeFrom", "autoArrange", "settle"]
    for n in range(count):
        kind = kinds[n % len(kinds)]
        size = rng.randint(1, 14)
        ids, sizes, order, flow = _flow(layout, rng, size)
        items = flow if rng.random() < 0.5 else layout.compact(flow)
        flag = rng.random() < 0.5
        if kind == "flowPack":
            cases.append({"fn": kind, "args": [order, sizes]})
        elif kind == "sweep":
            rough = {}
            for i in ids:
                w, h = rng.randint(2, 8), rng.randint(2, 6)
                rough[i] = [rng.randint(0, 12 - w), rng.randint(0, 10), w, h]
            first = None if rng.random() < 0.4 else rng.choice(ids)
            cases.append({"fn": kind, "args": [rough, first, rng.random() < 0.5]})
        elif kind == "compact":
            cases.append({"fn": kind, "args": [layout.sweep({i: [rng.randint(0, 6), rng.randint(0, 9), rng.randint(2, 6), rng.randint(2, 5)] for i in ids}, None, False)]})
        elif kind == "moveTo":
            cases.append({"fn": kind, "args": [items, rng.choice(ids), rng.randint(-3, 15), rng.randint(-3, 40), flag]})
        elif kind == "resizeFrom":
            i = rng.choice(ids)
            _, _, w, h = items[i]
            limits = {"minW": rng.randint(2, w), "maxW": rng.randint(w, 12), "minH": rng.randint(2, h), "maxH": rng.randint(h, 24)}
            cases.append({"fn": kind, "args": [items, i, rng.choice(HANDLES), rng.randint(-9, 9), rng.randint(-9, 9), limits, flag]})
        elif kind == "autoArrange":
            cases.append({"fn": kind, "args": [items, order, sizes, flag]})
        else:
            cards = [{"id": i, "w": rng.choice([3, 4, 6, 8, 12, 5, None, "x", 3.5]), "h": rng.choice([1, 2, 3, 6, 7, 0, None, True, -1])} for i in ids]
            for card in cards:
                if rng.random() < 0.1:
                    card.pop(rng.choice(["w", "h"]))
            how = rng.randint(0, 7)
            if how == 0:
                block = None
            elif how == 1:
                block = rng.choice(["garbage", 5, [], {"version": 1}])
            elif how == 2:
                block = {"version": 1, "cols": 12, "compact": flag, "items": {i: [rng.randint(-2, 14), rng.randint(-2, 30), rng.randint(0, 14), rng.randint(0, 30)] for i in ids if rng.random() < 0.7}}
            elif how == 3:
                block = {"version": 1, "cols": 12, "items": {i: r for i, r in items.items() if rng.random() < 0.8}}
            elif how == 4:
                block = {"version": 1, "cols": 12, "compact": True, "items": {**items, "stranger": [0, 0, 3, 2]}}
            elif how == 5:
                block = {"version": 2, "cols": 12, "items": items}
            elif how == 6:
                bad = rng.choice([[0, 0, 6], [0, 0, 6.5, 2], [0, 0, True, 2], ["0", 0, 6, 2], [0, 0, 6, 2, 1], None, "x"])
                block = {"version": 1, "cols": 12, "compact": flag, "items": {**items, ids[0]: bad}}
            else:
                lessen = {i: r for i, r in items.items() if rng.random() < 0.6}
                block = {"version": 1, "cols": 12, "compact": rng.choice([True, False, "yes"]), "items": lessen}
            if how in (3, 4, 5, 7) and rng.random() < 0.5:  # an older app reordered the file
                rng.shuffle(cards)
            cases.append({"fn": "settle", "args": [cards, block, rng.random() < 0.3]})
    return cases


PY_NAMES = {"flowPack": "flow_pack", "sweep": "sweep", "compact": "compact", "moveTo": "move_to", "resizeFrom": "resize_from",
            "autoArrange": "auto_arrange", "settle": "settle"}

PARITY = r"""
const results = DATA.map(({ fn, args }) => L[fn](...args));
out.results = results;
"""


def test_the_two_engines_agree_on_500_seeded_cases(tmp_path):
    layout = pytest.importorskip("askdb.dash_layout")
    cases = make_cases(layout)
    got = run(PARITY, tmp_path, data=cases)["results"]
    assert len(got) == len(cases) == 500
    wrong = []
    for n, case in enumerate(cases):
        expect = getattr(layout, PY_NAMES[case["fn"]])(*json.loads(json.dumps(case["args"])))
        if json.loads(json.dumps(expect)) != got[n]:
            wrong.append((n, case["fn"]))
    assert not wrong, wrong[:10]
    assert {case["fn"] for case in cases} == set(PY_NAMES)


def test_the_constants_and_small_functions_agree(tmp_path):
    layout = pytest.importorskip("askdb.dash_layout")
    got = run(r"""
out.constants = [L.COLS, L.ROW, L.GAP, L.MIN_W, L.MIN_H, L.MAX_H, L.MAX_Y, L.WIDTHS, L.LEGACY_W, L.DEFAULT];
out.legacyW = Array.from({ length: 11 }, (_, i) => L.legacyW(i + 2));
out.legacyH = Array.from({ length: 30 }, (_, i) => L.legacyH(i + 1));
out.fit = Array.from({ length: 700 }, (_, i) => L.fitRows(i));
""", tmp_path)
    assert got["constants"] == [layout.COLS, layout.ROW, layout.GAP, layout.MIN_W, layout.MIN_H, layout.MAX_H, layout.MAX_Y,
                                list(layout.WIDTHS), {str(k): v for k, v in layout.LEGACY_W.items()}, list(layout.DEFAULT)]
    assert got["legacyW"] == [layout.legacy_w(w) for w in range(2, 13)]
    assert got["legacyH"] == [layout.legacy_h(h) for h in range(1, 31)]
    assert got["fit"] == [layout.fit_rows(px) for px in range(700)]
