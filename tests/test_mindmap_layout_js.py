"""The mind map's layout in the page (static/mindmaplayout.js, design mindmap §7), run in a JavaScript engine.

The invariants L1-L8 of §7.4 are checked on hand cases and on 300 seeded random trees; the numbers themselves are
compared with the Python twin (askdb/mindmap_svg.py) by tests/test_mindmap_layout_mirror.py."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest


JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
CASES = Path(__file__).with_name("mindmap_layout_cases.json")
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

PROBE = r"""
import { layout, width, wrap, ROOT, NODE, H_GAP, MARGIN } from "%LAYOUT%";
import { walk, count, SHOW_CHILDREN } from "%MODEL%";
const CASES = %CASES%;

let seed = 12345;
const random = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
const pick = (n) => Math.floor(random() * n);
let serial = 0;
const mk = (label, kids = [], extra = {}) => ({ id: extra.id || `n${serial++}`, label, summary: "", sources: [], edited: false, added: false,
  folded: false, children: kids, ...extra });
const wrapTree = (root, layoutMode = "auto") => ({ version: 1, title: root.label, from: null, layout: layoutMode, removed: [], root: { ...root, id: "r" } });
const chain = (n) => { let node = mk("끝"); for (let i = n - 1; i > 0; i -= 1) node = mk(`단계 ${i}`, [node]); return node; };
const SAMPLE = ["영업", "목표", "위험 관리", "Customer relationship management", "환율 변동 대응 계획과 가격표 개정 절차", "Q1", "supercalifragilisticexpialidocious-and-so-on-and-on-and-on-and-on-and-on-and-on",
  "일정", "ABC", "가나다라마바사", "😀 이모지", "a b c d e f g h i j k l m n o p q r s t u v w x y z a b c d e f g h i j k l m n o p q r s t u v w x y z"];
const label = () => SAMPLE[pick(SAMPLE.length)];
function grow(depth, maxDepth, fan) {
  const kids = [];
  if (depth < maxDepth) for (let i = 0, n = pick(fan + 1); i < n; i += 1) kids.push(grow(depth + 1, maxDepth, fan));
  return mk(label(), kids);
}

const hand = {};
hand.single = wrapTree(mk("영업 계획"));
hand.chain7 = wrapTree(mk("뿌리", [chain(7)]));
hand.wide60 = wrapTree(mk("중심", Array.from({ length: 60 }, (_, i) => mk(`가지 ${i + 1}`))));
hand.longLabels = wrapTree(mk("긴 이름", [mk(SAMPLE[4]), mk(SAMPLE[3]), mk(SAMPLE[6]), mk(SAMPLE[11]), mk(SAMPLE[1], [mk(SAMPLE[4]), mk(SAMPLE[6])])]));
hand.right = wrapTree(mk("R", Array.from({ length: 8 }, (_, i) => mk(`b${i}`, [mk("x"), mk("y")]))), "right");
hand.both = wrapTree(mk("R", Array.from({ length: 8 }, (_, i) => mk(`b${i}`, [mk("x"), mk("y")]))), "both");
hand.autoFew = wrapTree(mk("R", [mk("a", [mk("a1"), mk("a2")]), mk("b"), mk("c"), mk("d")]));
hand.autoMany = wrapTree(mk("R", [mk("a", [mk("a1"), mk("a2"), mk("a3")]), mk("b"), mk("c"), mk("d"), mk("e", [mk("e1")])]));
hand.leftHeavy = wrapTree(mk("R", [mk("big", Array.from({ length: 20 }, (_, i) => mk(`k${i}`))), mk("s1"), mk("s2"), mk("s3"), mk("s4"), mk("s5")]), "both");
hand.twoKids = wrapTree(mk("R", [mk("a"), mk("b")]), "both");
hand.more = wrapTree(mk("R", Array.from({ length: 30 }, (_, i) => mk(`c${i}`, [mk("x")]))));
hand.sample = wrapTree(mk("영업 계획", [mk("목표", [mk("1분기 12억")]), mk("위험", [mk("환율")]), mk("일정")]));

const eps = 0.001;
const inside = (b, x, y) => x > b.x + eps && x < b.x + b.w - eps && y > b.y + eps && y < b.y + b.h - eps;

function check(name, tree, options) {
  const out = layout(tree, options);
  const bad = [];
  const by = new Map(out.nodes.map((n) => [n.id, n]));
  const whole = new Map([...walk(tree)].map(([n]) => [n.id, n]));
  const half = (v) => Number.isFinite(v) && Math.abs(v * 2 - Math.round(v * 2)) < 1e-9;
  // L1
  for (let i = 0; i < out.nodes.length; i += 1) for (let j = i + 1; j < out.nodes.length; j += 1) {
    const a = out.nodes[i], b = out.nodes[j];
    if (a.x - 2 < b.x + b.w + 2 && b.x - 2 < a.x + a.w + 2 && a.y - 2 < b.y + b.h + 2 && b.y - 2 < a.y + a.h + 2) bad.push(`L1 ${a.id} ${b.id}`);
  }
  // L2
  for (const n of out.nodes) {
    for (const v of [n.x, n.y, n.w, n.h, n.cy]) if (!half(v)) bad.push(`L2 number ${n.id}`);
    if (n.x < MARGIN - 0.5 || n.y < MARGIN - 0.5 || n.x + n.w > out.width - MARGIN + 0.5 || n.y + n.h > out.height - MARGIN + 0.5) bad.push(`L2 box ${n.id}`);
  }
  if (!half(out.width) || !half(out.height)) bad.push("L2 size");
  // L3, L4
  for (const link of out.links) {
    const p = by.get(link.from), c = by.get(link.to);
    const left = c.side === "left";
    const want = left ? [p.x, p.cy, c.x + c.w, c.cy] : [p.x + p.w, p.cy, c.x, c.cy];
    if (link.x1 !== want[0] || link.y1 !== want[1] || link.x2 !== want[2] || link.y2 !== want[3]) bad.push(`L3 ${link.from}>${link.to}`);
    if (!(Math.min(link.x1, link.x2) < link.mx && link.mx < Math.max(link.x1, link.x2))) bad.push(`L3 mx ${link.to}`);
    for (let k = 0; k <= 16; k += 1) {
      const t = k / 16, u = 1 - t;
      const x = u * u * u * link.x1 + 3 * u * u * t * link.mx + 3 * u * t * t * link.mx + t * t * t * link.x2;
      const y = u * u * u * link.y1 + 3 * u * u * t * link.y1 + 3 * u * t * t * link.y2 + t * t * t * link.y2;
      for (const n of out.nodes) if (n.id !== link.from && n.id !== link.to && inside(n, x, y)) bad.push(`L4 ${link.from}>${link.to} through ${n.id}`);
    }
  }
  // L5: siblings keep order top to bottom, a parent's cy lies between its first and last child
  const kids = new Map();
  for (const link of out.links) { if (!kids.has(link.from)) kids.set(link.from, []); kids.get(link.from).push(by.get(link.to)); }
  for (const [id, list] of kids) {
    const rootSides = id === "r" ? ["right", "left"] : [null];
    for (const side of rootSides) {
      const part = side ? list.filter((n) => n.side === side) : list;
      for (let i = 1; i < part.length; i += 1) if (part[i].cy <= part[i - 1].cy) bad.push(`L5 order ${id}`);
      if (part.length && id !== "r") { const p = by.get(id); if (p.cy < part[0].cy - 0.5 || p.cy > part[part.length - 1].cy + 0.5) bad.push(`L5 cy ${id}`); }
    }
  }
  // L6
  for (const n of out.nodes) {
    const k = n.depth === 0 ? ROOT : NODE;
    if (n.lines.length > k.lines) bad.push(`L6 lines ${n.id}`);
    for (const line of n.lines) if (1.06 * width(line, k.size) + 2 * k.padX > n.w + 1e-9) bad.push(`L6 width ${n.id}`);
    const label = n.more ? null : whole.get(n.id)?.label;
    if (label && !n.truncated && n.lines.join(" ").replace(/ +/g, " ") !== label.replace(/ +/g, " ") && n.lines.join("").replace(/ /g, "") !== label.replace(/ /g, "")) bad.push(`L6 text ${n.id}`);
    if (label && n.truncated && !n.lines[n.lines.length - 1].endsWith("…")) bad.push(`L6 cut ${n.id}`);
  }
  // L7
  const root = by.get("r");
  const weigh = (n) => 1 + n.children.reduce((s, c) => s + weigh(c), 0);
  const sides = { left: 0, right: 0 };
  let biggest = 0;
  for (const n of out.nodes) {
    if (n.side === "right" && n.x < root.x + root.w + H_GAP - 0.5) bad.push(`L7 right ${n.id}`);
    if (n.side === "left" && n.x + n.w > root.x - H_GAP + 0.5) bad.push(`L7 left ${n.id}`);
    if (n.depth === 1) { const w = n.more ? 1 : weigh(whole.get(n.id)); sides[n.side] += w; biggest = Math.max(biggest, w); }
  }
  if (sides.left > 0 && Math.abs(sides.left - sides.right) > biggest) bad.push("L7 balance");
  // L8
  if (JSON.stringify(layout(tree, options)) !== JSON.stringify(out)) bad.push("L8 same input");
  return { name, bad, nodes: out.nodes.length, left: out.nodes.filter((n) => n.side === "left").length };
}

const results = [];
for (const [name, tree] of Object.entries(hand)) results.push(check(name, tree, { mode: tree.layout }));

// folding never moves a branch to the other side
const sidesOf = (out) => Object.fromEntries(out.nodes.filter((n) => n.depth === 1 && !n.more).map((n) => [n.id, n.side]));
const base = hand.both, closed = new Set(["r"]);
const a = sidesOf(layout(base, { mode: "both" })), b = sidesOf(layout(base, { open: closed, mode: "both" }));
const wholeOpen = new Set([...walk(base)].map(([n]) => n.id));
const c = sidesOf(layout(base, { open: wholeOpen, mode: "both" }));
const folds = { same: JSON.stringify(a) === JSON.stringify(b) && JSON.stringify(a) === JSON.stringify(c), left: Object.values(a).filter((s) => s === "left").length };

// random trees
let randomBad = [];
for (let i = 0; i < 300; i += 1) {
  serial = 0;
  const tree = wrapTree(grow(0, 1 + pick(6), 2 + pick(5)), ["auto", "right", "both"][pick(3)]);
  tree.root.children = tree.root.children.slice(0, 1 + pick(14));
  const ids = [...walk(tree)].map(([n]) => n.id);
  const open = pick(3) === 0 ? undefined : new Set(ids.filter(() => random() < 0.7));
  const all = new Set(ids.filter(() => random() < 0.3));
  const got = check(`random ${i}`, tree, { open, all, mode: tree.layout });
  if (got.bad.length) randomBad.push([got.name, got.bad.slice(0, 4)]);
}

// the wrap and the width, by hand
const unit = {
  korean: width("가나다", 14), latin: width("abc", 14), upper: width("ABC", 14), mixed: width("a가B", 10),
  wrapSplit: wrap("aaaa bbbb", 30, 10, 3), wrapGiant: wrap("abcdefghijklmnopqrstuvwxyz", 30, 10, 10), wrapCut: wrap("가나다라 마바사아 자차카타 파하거너", 40, 10, 2),
  wrapKorean: wrap("가나다라마바사아자차", 40, 10, 3), wrapOne: wrap("가", 5, 10, 3),
};
const big = grow(0, 1, 1);
const many = wrapTree(mk("big", Array.from({ length: 50 }, (_, i) => mk(`b${i}`, Array.from({ length: 9 }, (_, j) => mk(`l${i}-${j}`))))));
const t0 = Date.now();
const bigOut = layout(many, { open: new Set([...walk(many)].map(([n]) => n.id)), all: new Set([...walk(many)].map(([n]) => n.id)), mode: "both" });
const ms = Date.now() - t0;
// the corpus of the server track: the numbers are the Python twin's, the page gives the same ones
const corpus = CASES ? CASES.map((c) => {
  const got = layout(c.tree, { open: c.open ? new Set(c.open) : undefined, all: c.all ? new Set(c.all) : undefined, mode: c.mode || "auto" });
  const checked = check(c.name, c.tree, { open: c.open ? new Set(c.open) : undefined, all: c.all ? new Set(c.all) : undefined, mode: c.mode || "auto" });
  return [c.name, JSON.stringify(got) === JSON.stringify(c.layout), checked.bad.slice(0, 3)];
}) : null;
(globalThis.print || console.log)(JSON.stringify({ corpus, results, folds, randomBad, unit, big: bigOut.nodes.length, ms, show: SHOW_CHILDREN }));
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mmlayout")
    layout, model = STATIC / "mindmaplayout.js", STATIC / "mindmapmodel.js"
    fix = (lambda p: p.as_uri() if "node" in ENGINE[0] else str(p))
    probe = tmp / "probe.mjs"
    cases = json.dumps(json.loads(CASES.read_text(encoding="utf-8"))) if CASES.is_file() else "null"
    probe.write_text(PROBE.replace("%LAYOUT%", fix(layout)).replace("%MODEL%", fix(model)).replace("%CASES%", cases), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_hand_cases_keep_every_invariant(got):
    assert len(got["results"]) == 12
    for case in got["results"]:
        assert case["bad"] == [], case


def test_both_sides_split_a_wide_map_and_a_narrow_one_stays_right(got):
    by = {case["name"]: case for case in got["results"]}
    assert by["right"]["left"] == 0 and by["autoFew"]["left"] == 0 and by["twoKids"]["left"] > 0
    assert by["both"]["left"] > 0 and by["autoMany"]["left"] > 0 and by["leftHeavy"]["left"] > 0
    assert by["single"]["nodes"] == 1 and by["wide60"]["nodes"] == 1 + 11 + 1  # 12 shown: 11 children and a 더 보기 node


def test_folding_and_unfolding_never_changes_the_side_of_a_branch(got):
    assert got["folds"]["same"] and got["folds"]["left"] > 0


def test_random_trees_keep_every_invariant(got):
    assert got["randomBad"] == []


def test_width_and_wrap_follow_the_table(got):
    unit = got["unit"]
    assert unit["korean"] == pytest.approx(42) and unit["latin"] == pytest.approx(14 * 0.56 * 3)
    assert unit["upper"] == pytest.approx(14 * 0.68 * 3) and unit["mixed"] == pytest.approx(10 * (0.56 + 1.0 + 0.68))
    assert unit["wrapSplit"] == {"lines": ["aaaa", "bbbb"], "truncated": False}
    assert unit["wrapGiant"]["lines"][0] == "abcde"
    assert "".join(unit["wrapGiant"]["lines"]) == "abcdefghijklmnopqrstuvwxyz" and not unit["wrapGiant"]["truncated"]
    assert unit["wrapCut"]["truncated"] and unit["wrapCut"]["lines"][1].endswith("…") and len(unit["wrapCut"]["lines"]) == 2
    assert unit["wrapKorean"]["lines"] == ["가나다라", "마바사아", "자차"] and unit["wrapOne"]["lines"] == ["가"]


def test_five_hundred_nodes_are_laid_out_fast(got):
    assert got["big"] > 400 and got["ms"] < 1000


def test_the_corpus_of_the_server_track_is_laid_out_to_the_number(got):
    if got["corpus"] is None:
        pytest.skip("tests/mindmap_layout_cases.json is not there yet")
    assert [(name, bad) for name, same, bad in got["corpus"] if not same or bad] == []
