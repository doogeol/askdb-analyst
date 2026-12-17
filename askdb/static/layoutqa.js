// Layout quality gate, the geometry half (docs/design-layout-qa.md §4). No DOM and no imports: it runs in a bare
// JavaScript engine for the tests, and wikidiagram.js / tableqa.js bring it the measured rectangles.
//
//   rect   {l, t, r, b}                          box   rect + {id, layer?, text?: rect}
//   route  {id, a, b, pts: [[x, y], ...], both, self?}      tag   rect + {edge}
//   input  {boxes, routes, tags, frames, stage: {w, h, minText?}}
//
// The rule ids, weights and the OK limit are the same as askdb/layout_qa.py (a test in each side pins them).

export const RULES = [
  "node_overlap", "out_of_bounds", "text_overflow", "endpoint_off", "head_dir", "through_node", "self_loop_same",
  "tag_on_node", "tag_on_tag", "tag_on_line", "card_on_border", "collinear", "track_tight", "crossing",
  "heads_piled", "along_frame", "tag_far", "layer_uneven", "aspect", "small_text", "drift",
];

export const HARD = new Set(["node_overlap", "out_of_bounds", "text_overflow", "endpoint_off", "head_dir",
  "through_node", "self_loop_same", "tag_on_node"]);

export const WEIGHTS = {
  tag_on_tag: 30, tag_on_line: 12, card_on_border: 20, collinear: 15, track_tight: 4, crossing: 6, heads_piled: 10,
  along_frame: 8, tag_far: 8, layer_uneven: 2, aspect: 40, small_text: 40, drift: 5,
};
export const OK = 24;

// The rules `check` can see in a page's boxes (the others need the server's drawing).
export const SEEN = new Set(["node_overlap", "out_of_bounds", "text_overflow", "endpoint_off", "head_dir",
  "through_node", "self_loop_same", "tag_on_node", "tag_on_tag", "tag_on_line", "collinear", "track_tight",
  "crossing", "heads_piled", "along_frame", "tag_far", "aspect", "small_text"]);

// One Korean sentence per rule and way: [what was done, what is left]. `{n}` is the count. The same words as FIXED and LEFT
// of askdb/layout_qa.py (a test pins them).
export const SAY = {
  node_overlap: ["겹쳐 있던 상자 {n}곳을 떼어 놓았습니다", "겹쳐 있는 상자가 {n}곳 남아 있습니다"],
  out_of_bounds: ["그림 밖으로 나가던 부분 {n}곳을 안으로 넣었습니다", "그림 밖으로 나간 부분이 {n}곳 남아 있습니다"],
  text_overflow: ["상자 밖으로 넘치던 글 {n}곳을 맞췄습니다", "상자 밖으로 넘치는 글이 {n}곳 남아 있습니다"],
  endpoint_off: ["상자에서 떨어져 있던 선 끝 {n}곳을 붙였습니다", "상자에서 떨어진 선 끝이 {n}곳 남아 있습니다"],
  head_dir: ["방향이 어긋난 화살표 머리 {n}곳을 바로잡았습니다", "방향이 어긋난 화살표 머리가 {n}곳 남아 있습니다"],
  through_node: ["다른 상자를 가로지르던 선 {n}곳을 돌려 놓았습니다", "다른 상자를 가로지르는 선이 {n}곳 남아 있습니다"],
  self_loop_same: ["겹쳐 그려지던 자기 자신으로 가는 화살표 {n}곳을 나눠 그렸습니다", "겹쳐 그려진 자기 자신으로 가는 화살표가 {n}곳 남아 있습니다"],
  tag_on_node: ["상자를 덮던 글 {n}곳을 옮겼습니다", "상자를 덮은 글이 {n}곳 남아 있습니다"],
  tag_on_tag: ["서로 겹치던 글 {n}곳을 떼어 놓았습니다", "서로 겹친 글이 {n}곳 남아 있습니다"],
  tag_on_line: ["다른 선을 덮던 글 {n}곳을 옮겼습니다", "다른 선을 덮은 글이 {n}곳 남아 있습니다"],
  card_on_border: ["상자 테두리에 붙어 있던 관계 표기 {n}곳을 띄웠습니다", "상자 테두리에 붙은 관계 표기가 {n}곳 남아 있습니다"],
  collinear: ["겹쳐 보이던 선 {n}곳을 띄웠습니다", "선이 겹쳐 보이는 곳이 {n}곳 남아 있습니다"],
  track_tight: ["너무 붙어 있던 나란한 선 {n}곳을 벌렸습니다", "나란한 선이 너무 붙은 곳이 {n}곳 남아 있습니다"],
  crossing: ["엇갈리던 선 {n}곳을 줄였습니다", "선이 서로 엇갈리는 곳이 {n}곳 남아 있습니다"],
  heads_piled: ["한곳에 몰려 있던 화살표 머리 {n}곳을 나눴습니다", "화살표 머리가 한곳에 몰린 곳이 {n}곳 남아 있습니다"],
  along_frame: ["묶음 테두리를 따라가던 선 {n}곳을 띄웠습니다", "묶음 테두리를 따라가는 선이 {n}곳 남아 있습니다"],
  tag_far: ["선에서 멀리 떨어져 있던 글 {n}곳을 가까이 옮겼습니다", "선에서 멀리 떨어진 글이 {n}곳 남아 있습니다"],
  layer_uneven: ["들쭉날쭉하던 상자 높이 {n}줄을 맞췄습니다", "높이가 다른 상자 줄이 {n}줄 남아 있습니다"],
  aspect: ["너무 길쭉하던 그림 모양을 고쳤습니다", "그림이 너무 넓거나 길어 옆으로 밀어서 봐야 합니다"],
  small_text: ["작아서 읽기 어렵던 글을 읽을 수 있게 키웠습니다", "그림이 넓어서 글자가 작게 보입니다"],
  drift: ["아래 상자들의 가운데에서 벗어나 있던 위 상자 {n}곳을 가운데로 옮겼습니다", "아래 상자들의 가운데에서 벗어난 위 상자가 {n}곳 남아 있습니다"],
  t_hscroll: ["옆으로 밀어 볼 수 있게 표시했습니다", "표가 화면보다 넓어 옆으로 밀어서 봐야 합니다"],
  t_cell_overflow: ["칸 밖으로 넘치던 글 {n}곳을 줄바꿈되게 했습니다", "칸 밖으로 넘치는 글이 {n}곳 남아 있습니다"],
  t_child_out: ["칸 밖으로 나가던 내용 {n}곳을 맞췄습니다", "칸 밖으로 나간 내용이 {n}곳 남아 있습니다"],
  t_code_chopped: ["토막 나던 코드 {n}곳을 읽기 좋게 끊었습니다", "토막 나는 코드가 {n}곳 남아 있습니다"],
  t_token_wide: ["칸을 넓히던 긴 주소나 코드 {n}곳을 줄바꿈되게 했습니다", "칸을 넓히는 긴 주소나 코드가 {n}곳 남아 있습니다"],
  t_head_forces: ["너비를 차지하던 긴 제목 {n}곳을 줄바꿈되게 했습니다", "너비를 차지하는 긴 제목이 {n}곳 남아 있습니다"],
  t_head_x: ["본문과 어긋나던 제목 {n}곳을 맞췄습니다", "본문과 어긋난 제목이 {n}곳 남아 있습니다"],
  t_num_align: ["오른쪽으로 맞추지 않았던 숫자 {n}곳을 맞췄습니다", "오른쪽으로 맞추지 않은 숫자가 {n}곳 남아 있습니다"],
  t_small: ["너무 작던 글자 {n}곳을 키웠습니다", "너무 작은 글자가 {n}곳 남아 있습니다"],
  x_arrow_start: ["줄 맨 앞에 오던 화살표 {n}곳을 앞 글자에 붙였습니다", "줄 맨 앞에 오는 화살표가 {n}곳 남아 있습니다"],
  // what the page repairs by itself (not rules of the checker)
  flip: ["너무 넓어서 방향을 가로에서 세로로 바꿨습니다", ""],
  wrap: ["한 줄에 많던 상자를 여러 줄로 나눴습니다", ""],
  ladder: ["깔끔하게 그리지 못해 자동 배치로 다시 그렸습니다", ""],
  ports: ["화살표가 몰리던 상자 {n}개를 넓혔습니다", ""],
  scroll: ["옆으로 밀어 볼 수 있게 표시했습니다", ""],
  more: ["그 밖에 {n}개", "그 밖에 {n}개"],
  cards: ["좁은 화면이라 표를 카드로 바꿨습니다", ""],
  clip: ["너무 긴 칸 {n}개를 줄여 보이고 누르면 펼쳐지게 했습니다", ""],
};

export const TABLE_RULES = ["t_hscroll", "t_cell_overflow", "t_child_out", "t_code_chopped", "t_token_wide",
  "t_head_forces", "t_head_x", "t_num_align", "t_small", "x_arrow_start"];
export const TABLE_HARD = new Set(["t_cell_overflow", "t_child_out", "t_head_x"]);
export const TABLE_WEIGHTS = { t_hscroll: 10, t_code_chopped: 8, t_token_wide: 8, t_head_forces: 6, t_num_align: 3,
  t_small: 8, x_arrow_start: 4 };

export const say = (rule, n, done) => {
  const pair = SAY[rule] || ["", ""];
  return (done ? pair[0] : pair[1]).replace("{n}", String(n));
};

// --- rectangles and segments ----------------------------------------------------------------------------------

const rect = (o) => ({ l: o.l, t: o.t, r: o.r, b: o.b });
const hit = (a, b, by = 0) => a.l < b.r - by && b.l < a.r - by && a.t < b.b - by && b.t < a.b - by;
const grow = (a, by) => ({ l: a.l - by, t: a.t - by, r: a.r + by, b: a.b + by });
const segs = (pts) => pts.slice(1).map((q, i) => [pts[i], q]).filter(([p, q]) => p[0] !== q[0] || p[1] !== q[1]);
const level = (s) => Math.abs(s[0][1] - s[1][1]) < 0.5;
const upright = (s) => Math.abs(s[0][0] - s[1][0]) < 0.5;
const span = (s, axis) => [Math.min(s[0][axis], s[1][axis]), Math.max(s[0][axis], s[1][axis])];
const segRect = (s) => ({ l: Math.min(s[0][0], s[1][0]), r: Math.max(s[0][0], s[1][0]), t: Math.min(s[0][1], s[1][1]), b: Math.max(s[0][1], s[1][1]) });
const segHitsRect = (s, r, by = 0) => {
  const q = segRect(s);
  return q.l < r.r - by && q.r > r.l + by && q.t < r.b - by && q.b > r.t + by;
};

// Pairs of rects whose x ranges overlap, found by sort and sweep (never every pair).
export function pairs(rects, visit) {
  const order = rects.map((r, i) => i).sort((p, q) => rects[p].l - rects[q].l || p - q);
  for (let a = 0; a < order.length; a += 1) {
    const i = order[a];
    for (let b = a + 1; b < order.length; b += 1) {
      const j = order[b];
      if (rects[j].l > rects[i].r) break;
      visit(Math.min(i, j), Math.max(i, j));
    }
  }
}

const tipOf = (route, end) => (end === "b" ? route.pts[route.pts.length - 1] : route.pts[0]);
const distToRect = (p, r) => {
  const dx = Math.max(r.l - p[0], 0, p[0] - r.r), dy = Math.max(r.t - p[1], 0, p[1] - r.b);
  if (dx || dy) return Math.hypot(dx, dy);
  return -Math.min(p[0] - r.l, r.r - p[0], p[1] - r.t, r.b - p[1]);
};

// The rules, run on measured rectangles. -> {items: [{rule, hard, n, where}], counts, hard, score}
export function check({ boxes = [], routes = [], tags = [], frames = [], stage = {} } = {}) {
  const counts = {}, where = {};
  const add = (rule, at) => { counts[rule] = (counts[rule] || 0) + 1; (where[rule] = where[rule] || []).push(at); };
  const byId = new Map(boxes.map((b) => [b.id, b]));

  pairs(boxes, (i, j) => { if (hit(boxes[i], boxes[j], 0.5)) add("node_overlap", [boxes[i].id, boxes[j].id]); });

  if (stage.w !== undefined) {
    const out = (x, y) => x < -0.5 || y < -0.5 || x > stage.w + 0.5 || y > stage.h + 0.5;
    for (const b of boxes) if (out(b.l, b.t) || out(b.r, b.b)) add("out_of_bounds", b.id);
    for (const r of routes) if (r.pts.some(([x, y]) => out(x, y))) add("out_of_bounds", r.id);
    for (const t of tags) if (out(t.l, t.t) || out(t.r, t.b)) add("out_of_bounds", t.edge);
    if (stage.w > (stage.view || Infinity) && (stage.w / Math.max(1, stage.h) > 3.2 || stage.h / Math.max(1, stage.w) > 3.2)) add("aspect", "stage");
    if (stage.minText !== undefined && stage.minText < 11) add("small_text", "stage");
  }
  for (const b of boxes) {
    const s = b.text;
    if (s && (s.l < b.l - 0.5 || s.r > b.r + 0.5 || s.t < b.t - 0.5 || s.b > b.b + 0.5)) add("text_overflow", b.id);
  }

  for (const r of routes) {
    if (r.self) continue;
    for (const [end, id] of [["a", r.a], ["b", r.b]]) {
      const box = byId.get(id);
      if (box && Math.abs(distToRect(tipOf(r, end), box)) > 0.5) { add("endpoint_off", r.id); break; }
    }
    if (r.head) {   // {tip, l, r}: the drawn head, to be on the last segment's axis
      const s = segs(r.pts).pop();
      if (s) {
        const want = Math.atan2(s[1][1] - s[0][1], s[1][0] - s[0][0]);
        const axis = Math.atan2(r.head.tip[1] - (r.head.l[1] + r.head.r[1]) / 2, r.head.tip[0] - (r.head.l[0] + r.head.r[0]) / 2);
        let d = Math.abs(want - axis);
        d = Math.min(d, 2 * Math.PI - d);
        if (d > 0.05) add("head_dir", r.id);
      }
    }
    for (const s of segs(r.pts)) {
      let bad = false;
      for (const b of boxes) if (b.id !== r.a && b.id !== r.b && segHitsRect(s, b, 1.5)) { add("through_node", [r.id, b.id]); bad = true; break; }
      if (bad) break;
    }
  }

  // self loops of one box that share a segment
  const loops = new Map();
  for (const r of routes) if (r.self) { if (!loops.has(r.a)) loops.set(r.a, []); loops.get(r.a).push(r); }
  for (const list of loops.values()) {
    for (let i = 0; i < list.length; i += 1) for (let j = i + 1; j < list.length; j += 1) {
      const clash = segs(list[i].pts).some((p) => segs(list[j].pts).some((q) => level(p) === level(q)
        && Math.abs((level(p) ? p[0][1] - q[0][1] : p[0][0] - q[0][0])) < 2 && overlap(span(p, level(p) ? 0 : 1), span(q, level(p) ? 0 : 1)) > 0));
      if (clash) add("self_loop_same", list[i].a);
    }
  }

  for (const t of tags) for (const b of boxes) if (hit(t, b, 0.5)) { add("tag_on_node", t.edge); break; }
  pairs(tags, (i, j) => { if (hit(tags[i], tags[j], 0.5)) add("tag_on_tag", [tags[i].edge, tags[j].edge]); });
  for (const t of tags) {
    let bad = false;
    for (const r of routes) {
      if (r.id === t.edge) continue;
      if (segs(r.pts).some((s) => segHitsRect(s, t, 0.5) || segHitsRect(s, grow(t, 0), 0))) { bad = true; break; }
    }
    if (bad) add("tag_on_line", t.edge);
    const own = routes.find((r) => r.id === t.edge);
    if (own) {
      const c = [(t.l + t.r) / 2, (t.t + t.b) / 2];
      const far = Math.min(...segs(own.pts).map((s) => distToSeg(c, s)));
      if (far > 28) add("tag_far", t.edge);
    }
  }

  const all = [];
  for (const r of routes) for (const s of segs(r.pts)) all.push({ s, id: r.id });
  const rects = all.map((x) => grow(segRect(x.s), 6));
  // parallel runs of different edges: touching (collinear) or close (track_tight)
  const seenPair = new Set();
  pairs(rects, (i, j) => {
    const p = all[i], q = all[j];
    if (p.id === q.id) return;
    const horizontal = level(p.s) && level(q.s);
    if (!horizontal && !(upright(p.s) && upright(q.s))) return;
    const ax = horizontal ? 0 : 1;
    const gap = horizontal ? Math.abs(p.s[0][1] - q.s[0][1]) : Math.abs(p.s[0][0] - q.s[0][0]);
    const lap = overlap(span(p.s, ax), span(q.s, ax));
    if (lap <= 4) return;
    const key = `${p.id}:${q.id}:${horizontal}`;
    if (gap < 10) { if (!seenPair.has(key)) { seenPair.add(key); add("collinear", [p.id, q.id]); } } else if (gap <= 12 && lap > 24) {
      if (!seenPair.has(key)) { seenPair.add(key); add("track_tight", [p.id, q.id]); }
    }
  });
  // proper crossings, horizontal over vertical, one count per pair of edges
  const crossed = new Set();
  const hs = all.filter((x) => level(x.s)), vs = all.filter((x) => upright(x.s));
  for (const a of hs) {
    const [x0, x1] = span(a.s, 0), y = a.s[0][1];
    for (const b of vs) {
      if (a.id === b.id) continue;
      const x = b.s[0][0], [y0, y1] = span(b.s, 1);
      if (x > x0 + 1 && x < x1 - 1 && y > y0 + 1 && y < y1 - 1) crossed.add(a.id < b.id ? `${a.id}|${b.id}` : `${b.id}|${a.id}`);
    }
  }
  for (const key of crossed) add("crossing", key);

  // two heads on one box side, closer than 10
  const tips = [];
  for (const r of routes) {
    if (r.self) continue;
    tips.push({ box: r.b, p: r.pts[r.pts.length - 1], id: r.id });
    if (r.both) tips.push({ box: r.a, p: r.pts[0], id: r.id });
  }
  const sided = new Map();
  for (const t of tips) {
    const box = byId.get(t.box);
    if (!box) continue;
    const side = Math.abs(t.p[1] - box.t) < 1 ? "t" : Math.abs(t.p[1] - box.b) < 1 ? "b" : Math.abs(t.p[0] - box.l) < 1 ? "l" : "r";
    const key = `${t.box}${side}`;
    if (!sided.has(key)) sided.set(key, []);
    sided.get(key).push([side === "t" || side === "b" ? t.p[0] : t.p[1], t.id]);
  }
  for (const list of sided.values()) {
    list.sort((p, q) => p[0] - q[0]);
    for (let i = 1; i < list.length; i += 1) if (list[i][0] - list[i - 1][0] < 10) add("heads_piled", list[i][1]);
  }

  // a run lying along a group's border for more than 16
  for (const f of frames) {
    const sides = [[true, f.t], [true, f.b], [false, f.l], [false, f.r]];
    let found = false;
    for (const r of routes) {
      for (const s of segs(r.pts)) {
        for (const [isLevel, at] of sides) {
          if (isLevel !== level(s) || (!isLevel && !upright(s))) continue;
          const here = isLevel ? s[0][1] : s[0][0];
          const [a, b] = span(s, isLevel ? 0 : 1);
          const [lo, hi] = isLevel ? [f.l, f.r] : [f.t, f.b];
          if (Math.abs(here - at) < 4 && overlap([a, b], [lo, hi]) > 16) found = true;
        }
      }
    }
    if (found) add("along_frame", [f.l, f.t]);
  }

  const items = RULES.filter((rule) => counts[rule]).map((rule) => ({ rule, hard: HARD.has(rule), n: counts[rule], where: where[rule].slice(0, 6) }));
  const hard = items.reduce((sum, i) => sum + (i.hard ? i.n : 0), 0);
  const score = 1000 * hard + items.reduce((sum, i) => sum + (i.hard ? 0 : (WEIGHTS[i.rule] || 0) * i.n), 0);
  return { items, counts, hard, score };
}

function overlap(a, b) { return Math.min(a[1], b[1]) - Math.max(a[0], b[0]); }
function distToSeg(c, s) {
  const [p, q] = s, dx = q[0] - p[0], dy = q[1] - p[1], len = dx * dx + dy * dy || 1;
  const k = Math.max(0, Math.min(1, ((c[0] - p[0]) * dx + (c[1] - p[1]) * dy) / len));
  return Math.hypot(c[0] - (p[0] + k * dx), c[1] - (p[1] + k * dy));
}

// --- the repairs ------------------------------------------------------------------------------------------------

// Where `count` attach points go on a side `length` long, in order. As far apart as the side lets them be: the old even
// spread when that is already `min` or more, else a cluster `min` apart around the middle, else every point on the
// side as evenly as it holds (portsFit says whether that is enough).
export function spreadPorts(length, count, min = 12) {
  if (count <= 0) return [];
  if (count === 1) return [length / 2];
  const m = Math.min(8, length / 4), room = Math.max(0, length - 2 * m);
  if (room / (count + 1) >= min) return Array.from({ length: count }, (_, i) => m + (room * (i + 1)) / (count + 1));
  const m2 = Math.min(4, length / 4), room2 = Math.max(0, length - 2 * m2);
  if ((count - 1) * min <= room2) return Array.from({ length: count }, (_, i) => length / 2 - ((count - 1) * min) / 2 + min * i);
  return Array.from({ length: count }, (_, i) => m2 + (room2 * i) / (count - 1));
}

export const portsFit = (length, count, min = 12) =>
  count <= 1 || (count - 1) * min <= Math.max(0, length - 2 * Math.min(4, length / 4)) + 1e-9;

// Runs are {id, a, b}: the cross-axis ends of a run's middle section (a at the start, b at the end), running from the
// near side of a gap (`lo`) to the far side (`hi`). Runs that overlap get separate tracks, `min` apart, never within 6 of
// the gap's borders; the order of the tracks is the one that makes the fewest crossings (adjacent swaps until no gain).
// -> Map(id -> position on the main axis)
export function assignTracks(runs, lo, hi, min = 12) {
  const out = new Map();
  if (!runs.length) return out;
  const items = runs.map((r) => ({ ...r, lo: Math.min(r.a, r.b), hi: Math.max(r.a, r.b) }));
  items.sort((p, q) => p.lo - q.lo || p.hi - q.hi || String(p.id).localeCompare(String(q.id)));
  const levels = [];   // each: runs not overlapping (by more than 0.5)
  for (const it of items) {
    let level = levels.find((list) => list.every((o) => it.lo >= o.hi - 0.5 || it.hi <= o.lo + 0.5));
    if (!level) { level = []; levels.push(level); }
    level.push(it);
  }
  const inside = (x, it) => x > it.lo + 0.5 && x < it.hi - 0.5;
  // cost of run `i` on a nearer track than run `j` (the main axis grows from the run's start to its end)
  const above = (i, j) => (inside(j.a, i) ? 1 : 0) + (inside(i.b, j) ? 1 : 0);
  const total = (order) => {
    let sum = 0;
    for (let x = 0; x < order.length; x += 1) for (let y = x + 1; y < order.length; y += 1) {
      for (const i of order[x]) for (const j of order[y]) sum += above(i, j);
    }
    return sum;
  };
  let best = total(levels);
  for (let pass = 0; pass < 12; pass += 1) {
    let moved = false;
    for (let x = 0; x + 1 < levels.length; x += 1) {
      [levels[x], levels[x + 1]] = [levels[x + 1], levels[x]];
      const now = total(levels);
      if (now < best) { best = now; moved = true; } else [levels[x], levels[x + 1]] = [levels[x + 1], levels[x]];
    }
    if (!moved) break;
  }
  const n = levels.length;
  const room = Math.max(0, hi - lo - 12);
  const step = n > 1 ? Math.min(room / (n - 1), Math.max(min, 18)) : 0;
  const start = n > 1 ? (lo + hi) / 2 - (step * (n - 1)) / 2 : (lo + hi) / 2;
  levels.forEach((list, k) => { for (const it of list) out.set(it.id, start + step * k); });
  return out;
}

// The positions of `count` lanes for detours, `step` apart, the first at `from`.
export const lanes = (count, from, step = 12) => Array.from({ length: Math.max(0, count) }, (_, k) => from + step * k);

// A label's place beside its own route: -> {x, y, anchor, l, t, r, b}. `size` {w, h}; `taken`: rects it must not cover
// (boxes, group names, tags already put); `others`: other routes' points arrays it should not lie on.
export function placeTag(route, size, taken = [], others = []) {
  const { w, h } = size;
  const own = segs(route.pts);
  const order = own.map((s, i) => ({ s, i, len: Math.abs(s[0][0] - s[1][0]) + Math.abs(s[0][1] - s[1][1]) }))
    .sort((p, q) => q.len - p.len || p.i - q.i);
  const foreign = others.flatMap((pts) => segs(pts));
  let best = null;
  const tries = [0.5, 0.35, 0.65, 0.2, 0.8];
  for (const { s, len } of order) {
    if (len < 4) continue;
    for (const f of tries) {
      const x = s[0][0] + (s[1][0] - s[0][0]) * f, y = s[0][1] + (s[1][1] - s[0][1]) * f;
      const cands = level(s)
        ? [{ x, y: y - 6, anchor: "middle", l: x - w / 2, r: x + w / 2, t: y - 6 - h + 3, b: y - 4 },
          { x, y: y + h + 1, anchor: "middle", l: x - w / 2, r: x + w / 2, t: y + 3, b: y + h + 3 }]
        : [{ x: x + 8, y: y + h / 2 - 3, anchor: "start", l: x + 6, r: x + 8 + w, t: y - h / 2, b: y + h / 2 },
          { x: x - 8, y: y + h / 2 - 3, anchor: "end", l: x - 8 - w, r: x - 6, t: y - h / 2, b: y + h / 2 }];
      for (const c of cands) {
        const covered = taken.filter((r) => hit(c, r, 0.5)).length;
        const lines = foreign.filter((q) => segHitsRect(q, c, 0.5)).length;
        const cost = covered * 100 + lines * 10 + (len < w && level(s) ? 4 : 0) + Math.abs(f - 0.5) * 2;
        if (!best || cost < best.cost) best = { ...c, cost };
        if (cost < 3) return finish(best);
      }
    }
  }
  return finish(best || { x: route.pts[0][0], y: route.pts[0][1], anchor: "middle", l: route.pts[0][0] - w / 2, r: route.pts[0][0] + w / 2, t: route.pts[0][1] - h, b: route.pts[0][1], cost: 0 });
}
const finish = ({ x, y, anchor, l, t, r, b }) => ({ x, y, anchor, l, t, r, b });

// A row of boxes left to right that is wider than its view by more than 8 is turned top to bottom.
export const needsFlip = (stageWidth, viewWidth) => stageWidth > viewWidth + 8;

// The record of §1. before/after: results of check(); changes: [{rule, n, text?}] of what the page did by itself.
export function summarize(before, after, changes = [], extra = {}) {
  const fixed = [];
  for (const c of changes) fixed.push({ rule: c.rule, n: c.n || 1, text: c.text || say(c.rule, c.n || 1, true) });
  const have = new Set(changes.map((c) => c.rule));
  for (const rule of Object.keys((before && before.counts) || {})) {
    const drop = before.counts[rule] - ((after && after.counts[rule]) || 0);
    if (drop > 0 && !have.has(rule) && SAY[rule] && SAY[rule][0]) fixed.push({ rule, n: drop, text: say(rule, drop, true) });
  }
  const left = ((after && after.items) || []).filter((i) => i.hard || (WEIGHTS[i.rule] || TABLE_WEIGHTS[i.rule] || 0) >= 8)
    .map((i) => ({ rule: i.rule, n: i.n, hard: !!i.hard, text: say(i.rule, i.n, false) }));
  const cut = (list) => (list.length <= 12 ? list : [...list.slice(0, 11), { rule: "more", n: list.length - 11, text: say("more", list.length - 11, true) }]);
  const score = after ? after.score : 0;
  const hard = after ? after.hard : 0;
  const state = hard > 0 || score > 4 * OK ? "unfixed" : fixed.length ? "fixed" : "pass";
  return { v: 1, what: extra.what || "diagram", state, plan: "", score, fixed: cut(fixed), left: cut(left),
    view: extra.view || 0, min_text_px: extra.min_text_px || 0, natural: !!extra.natural };
}
