// Diagrams in a note (design wiki more §6): the server draws the SVG (askdb/diagram_svg.py, the same drawing the
// share files and reports carry), it is shown as a picture, which runs no script and loads nothing. The code block
// stays until the drawing comes, and after a refusal. A ```diagram fence (boxdiagram.js) is drawn here in the page
// instead, in the same look: boxes of text that can be focused and read, arrows at right angles in an SVG layer.
import { h, btn, codeBlock } from "./ui.js";
import { parseSpec, layersOf, directionOf, isMermaid, SpecError } from "./boxdiagram.js";
import { check, spreadPorts, portsFit, assignTracks, placeTag, needsFlip, summarize, say } from "./layoutqa.js";
import { qaNote, scrollOn, scrollOff } from "./tableqa.js";
import { waveNode } from "./wavediagram.js";

const drawn = new Map();   // theme + view + source -> the reply, or {error}
const KEEP = 60;
let base = null, api = null;

const theme = () => (document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light");

// The server lays a picture out for one width: the nearest of 360 / 680 / 1100 at or below the room it has (§4.2).
const VIEWS = [360, 680, 1100];
const viewOf = (figure) => {
  const room = figure.clientWidth || figure.parentElement?.clientWidth || 680;
  return VIEWS.filter((v) => v <= room).pop() || VIEWS[0];
};
const keyOf = (source, view) => `${theme()}\n${view}\n${source}`;

async function ask(source, view) {
  const key = keyOf(source, view);
  let found = drawn.get(key);
  if (found) return found;
  try {
    found = await api(`${base}/wiki/diagram`, "POST", { source, theme: theme(), view });
  } catch (error) {
    if (error.code !== "diagram") return { error: error.message || String(error) };  // not kept: tried again
    found = { error: error.message };
  }
  drawn.set(key, found);
  if (drawn.size > KEEP) drawn.delete(drawn.keys().next().value);
  return found;
}

const dataUrl = (svg) => {
  let binary = "";
  for (const byte of new TextEncoder().encode(svg)) binary += String.fromCharCode(byte);
  return `data:image/svg+xml;base64,${btoa(binary)}`;
};

function codeToggle(source, lang) {
  const code = codeBlock(source, { lang });
  code.hidden = true;
  const toggle = btn("코드 보기", () => {
    code.hidden = !code.hidden;
    toggle.setAttribute("aria-expanded", String(!code.hidden));
  }, { kind: "quiet small", attrs: { "aria-expanded": "false" } });
  return [toggle, code];
}

function show(figure, source, reply) {
  if (reply.error && figure.failed) {   // an answer in the chat: its own note, never the code as the picture
    figure.replaceChildren(figure.failed(reply.error));
    return;
  }
  if (reply.error) {   // the reason first; the code is one press away (코드 보기)
    figure.replaceChildren(h("p", { class: "help wk-diagram-why", role: "note" }, reply.error),
      ...codeToggle(source, "mermaid"));
    return;
  }
  const name = source.split("\n").map((line) => line.trim()).filter((line) => line && !line.startsWith("%%"))[1] || "";
  const qa = reply.qa && typeof reply.qa === "object" ? reply.qa : null;   // an older server sends none: no note
  const natural = !!(qa && qa.natural);
  const picture = h("img", { src: dataUrl(reply.svg), width: String(reply.width), height: String(reply.height),
    alt: `다이어그램: ${name.slice(0, 80)}`, class: natural ? "lq-natural" : null });
  const view = h("div", { class: "wk-diagram-view" }, picture);
  figure.replaceChildren(view, ...codeToggle(source, "mermaid"));
  figure.qa = qa;
  if (natural) {   // readable text at its own size and a hint to scroll, instead of a thumbnail
    requestAnimationFrame(() => { if (view.isConnected && view.scrollWidth > view.clientWidth + 1) scrollOn(view); });
  }
  if (qa && qa.fixed && qa.left) qaNote(figure, qa, { after: view });
}

function paint(figure, source, wait) {
  const view = viewOf(figure);
  const held = drawn.get(keyOf(source, view));
  if (held) { show(figure, source, held); return; }
  setTimeout(async () => {
    if (wait && !figure.isConnected) return;   // the preview has moved on: nothing is asked for it
    const reply = await ask(source, viewOf(figure));
    show(figure, source, reply);
  }, wait);
}

// --- the box diagram ---------------------------------------------------------------------------------------

const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs) => {
  const element = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
  return element;
};
const r1 = (value) => Math.round(value * 10) / 10;

// A line through `pts` at right angles, each bend rounded (r = 8), as askdb/diagram_svg.py draws them.
function elbow(pts) {
  let d = `M${r1(pts[0][0])} ${r1(pts[0][1])}`;
  for (let i = 1; i < pts.length - 1; i += 1) {
    const [ax, ay] = pts[i - 1], [bx, by] = pts[i], [cx, cy] = pts[i + 1];
    const first = Math.hypot(bx - ax, by - ay) || 1, second = Math.hypot(cx - bx, cy - by) || 1;
    const r = Math.min(8, first / 2, second / 2);
    d += `L${r1(bx - ((bx - ax) / first) * r)} ${r1(by - ((by - ay) / first) * r)}`
      + `Q${r1(bx)} ${r1(by)} ${r1(bx + ((cx - bx) / second) * r)} ${r1(by + ((cy - by) / second) * r)}`;
  }
  const last = pts[pts.length - 1];
  return `${d}L${r1(last[0])} ${r1(last[1])}`;
}

// The point `by` px back from `p` toward `q`: a line stops under its arrowhead.
const back = (p, q, by) => {
  const d = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, k = Math.min(by, d / 2) / d;
  return [p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k];
};

// The arrows, measured from where the boxes stand now. Down (or up) between layers, sideways within one; each
// arrow has its own attach point on a box's side, spread in the order of where the other end is. `across`: the
// layers stand left to right (a long, narrow flow), so an arrow to a box beside it leaves sideways.
//
// The layout gate (design-layout-qa §4.1) lives here: the same arrows are routed twice, the plain way (what this file
// drew before) and with the repairs, both are checked (layoutqa.check), and the better one is drawn. The repairs, in
// order: attach points at least 12 apart (a crowded side is widened), detours inside the stage (a lane right of the
// boxes, a lane above the row, room for them reserved by --bx-side / --bx-top), the middle runs of one gap on tracks
// 12 apart (never near a group border), labels beside their own line and off every box. -> {again, record}
const NEAR = 12;   // px between attach points, lanes and tracks

function wire(stage, lines, spec, boxes, across) {
  lines.setAttribute("width", "0");   // the last drawing must not widen what is measured now
  lines.setAttribute("height", "0");
  lines.replaceChildren();
  const at = stage.getBoundingClientRect();
  if (!at.width) return { again: false, record: null };
  const rel = (r) => ({ l: r.left - at.left, r: r.right - at.left, t: r.top - at.top, b: r.bottom - at.top });
  const placed = new Map();
  const place = (id) => {
    if (!placed.has(id)) {
      const r = rel(boxes.get(id).getBoundingClientRect());
      placed.set(id, { ...r, id, x: (r.l + r.r) / 2, y: (r.t + r.b) / 2 });
    }
    return placed.get(id);
  };
  const layerOf = new Map(), layerRect = new Map();
  for (const id of boxes.keys()) {
    const layer = boxes.get(id).closest(".bx-layer");
    layerOf.set(id, layer);
    if (layer && !layerRect.has(layer)) layerRect.set(layer, rel(layer.getBoundingClientRect()));
  }
  const frames = [...layerRect].filter(([layer]) => layer.classList.contains("bx-named")).map(([, r]) => r);
  const names = [...stage.querySelectorAll(".bx-layer-name")].map((n) => rel(n.getBoundingClientRect()));
  const every = [...boxes.keys()].map(place);
  const style = getComputedStyle(stage);
  const pad = { top: parseFloat(style.paddingTop) || 0, side: parseFloat(style.paddingRight) || 0 };

  const behind = (pts, own) => pts.slice(1).some((q, k) => {
    const p = pts[k];
    const x0 = Math.min(p[0], q[0]), x1 = Math.max(p[0], q[0]), y0 = Math.min(p[1], q[1]), y1 = Math.max(p[1], q[1]);
    return every.some((r) => !own.includes(r) && x0 < r.r - 2 && x1 > r.l + 2 && y0 < r.b - 2 && y1 > r.t + 2);
  });
  // The empty band along the main axis after (or before) an arrow's own box: where its middle run lies. Top to bottom the
  // bands are those between rows of boxes as they stand now (a layer that wrapped has several rows), narrowed so that no
  // track lies on a group frame; left to right they are the gaps between layers (columns); within a row, the gap between
  // the two boxes.
  const rows = [];
  if (!across) {
    for (const r of [...every].sort((p, q) => p.t - q.t)) {
      const last = rows[rows.length - 1];
      if (last && r.t < last.b - 2) { last.b = Math.max(last.b, r.b); last.ids.push(r.id); } else rows.push({ t: r.t, b: r.b, ids: [r.id] });
    }
  }
  const gapOf = ({ upright, out, a, b }, start, end) => {
    const axis = upright ? 1 : 0;   // the run goes along this axis
    const lo = upright ? "t" : "l", hi = upright ? "b" : "r";
    const forward = out === "b" || out === "r";
    let from, to;
    if (!across && upright) {
      const at = rows.findIndex((row) => row.ids.includes(a.id));
      const next = rows[at + (forward ? 1 : -1)];
      if (next) {
        if (forward) { from = rows[at].b; to = next.t; } else { from = next.b; to = rows[at].t; }
        for (const f of frames) {
          if (f.b > from && f.b < to) from = f.b;
          if (f.t > from && f.t < to) to = f.t;
        }
      }
    } else if (across && !upright && layerOf.get(a.id) !== layerOf.get(b.id)) {
      const ra = layerRect.get(layerOf.get(a.id));
      const others = [...layerRect.values()];
      if (forward) {
        from = ra[hi];
        to = Math.min(end[axis], ...others.map((r) => r[lo]).filter((v) => v > from + 0.5));
      } else {
        to = ra[lo];
        from = Math.max(end[axis], ...others.map((r) => r[hi]).filter((v) => v < to - 0.5));
      }
    } else if (forward) { from = a[hi]; to = b[lo]; } else { from = b[hi]; to = a[lo]; }
    if (!(to - from >= 14)) { from = Math.min(start[axis], end[axis]); to = Math.max(start[axis], end[axis]); }
    return [from, to];
  };

  // which side each arrow leaves and enters. With the repairs a sideways arrow that would pass behind a box in its row
  // goes over the row instead: out at the top of one box, in at the top of the other (no pile of heads at a side)
  const sidesOf = (smart, force) => {
    const plans = [], sides = new Map();
    const want = (id, side, key, other) => {
      const k = `${id}\n${side}`;
      if (!sides.has(k)) sides.set(k, []);
      sides.get(k).push({ key, other });
    };
    spec.edges.forEach((edge, i) => {
      if (edge.from === edge.to) return;
      const a = place(edge.from), b = place(edge.to);
      let out, inn;
      if (across && (b.l >= a.r - 1 || b.r <= a.l + 1)) {
        out = b.l >= a.r - 1 ? "r" : "l"; inn = out === "r" ? "l" : "r";
      } else if (b.t >= a.b - 1) { out = "b"; inn = "t"; } else if (b.b <= a.t + 1) { out = "t"; inn = "b"; } else {
        out = b.l >= a.r ? "r" : "l"; inn = out === "r" ? "l" : "r";
      }
      let upright = out === "b" || out === "t", over = false;
      if (smart && !upright) {
        const x1 = out === "r" ? a.r : a.l, x2 = inn === "l" ? b.l : b.r;
        const room = Math.abs(x2 - x1), words = sizes.get(`e${i}`);   // a label wider than the gap would cover a box
        if (force.has(`e${i}`) || behind([[x1, a.y], [x2, b.y]], [a, b]) || (words && words.w + 8 > room)) { over = true; out = "t"; inn = "t"; }
      }
      plans.push({ edge, i, id: `e${i}`, upright, over, out, inn, a, b });
      want(edge.from, out, `${i}a`, upright || over ? b.x : b.y);
      want(edge.to, inn, `${i}b`, upright || over ? a.x : a.y);
    });
    return { plans, sides };
  };

  // one routing of all arrows. `smart`: with the repairs; `force`: arrow ids that must take a detour
  const route = (smart, force = new Set()) => {
    const grew = new Set();
    const port = new Map();
    const { plans, sides } = sidesOf(smart, force);
    for (const [k, list] of sides) {
      const [id, side] = k.split("\n");
      const r = place(id);
      list.sort((p, q) => p.other - q.other);
      const vertical = side === "t" || side === "b";
      const length = vertical ? r.r - r.l : r.b - r.t;
      let offsets;
      if (smart) {
        offsets = spreadPorts(length, list.length, NEAR);
        if (!portsFit(length, list.length, NEAR)) grew.add(id);
      } else {
        const m = Math.min(8, length / 4);
        offsets = list.map((_, n) => m + ((length - 2 * m) * (n + 1)) / (list.length + 1));
      }
      list.forEach((p, n) => port.set(p.key, vertical ? [r.l + offsets[n], side === "t" ? r.t : r.b]
        : [side === "l" ? r.l : r.r, r.t + offsets[n]]));
    }
    const items = [];
    for (const plan of plans) {
      const { upright, a, b } = plan;
      const start = port.get(`${plan.i}a`), end = port.get(`${plan.i}b`);
      const axis = upright ? 1 : 0, cross = upright ? 0 : 1;
      const straight = Math.abs(start[cross] - end[cross]) < 0.5;
      const gap = gapOf(plan, start, end);
      const mid = smart ? (gap[0] + gap[1]) / 2 : (start[axis] + end[axis]) / 2;
      const make = (m) => (upright ? [start, [start[0], m], [end[0], m], end] : [start, [m, start[1]], [m, end[1]], end]);
      const pts = straight ? [start, end] : make(mid);
      const round = plan.over || force.has(plan.id) || behind(pts, [a, b]);
      items.push({ plan, start, end, straight, gap, make, pts, round });
    }
    // detours share a lane when their spans along it do not meet (interval colouring), so few lanes are reserved
    const lanesOf = new Map();
    const lanePick = (key, lo, hi) => {
      if (!smart) { const k = lanesOf.get(key) || 0; lanesOf.set(key, k + 1); return k; }
      const list = lanesOf.get(key) || [];
      lanesOf.set(key, list);
      let k = list.findIndex((spans) => spans.every(([x, y]) => hi < x - 6 || lo > y + 6));
      if (k < 0) { list.push([]); k = list.length - 1; }
      list[k].push([lo, hi]);
      return k;
    };
    const sideBase = smart ? at.width - pad.side + 8 : Math.max(...every.map((r) => r.r)) + 20;
    let minY = Infinity;
    const runs = new Map();   // gap -> the horizontal runs lying in it, to be put on tracks
    const addRun = (gap, a, b, id, set) => {
      const key = `${Math.round(gap[0])}:${Math.round(gap[1])}`;
      if (!runs.has(key)) runs.set(key, { gap, list: [] });
      runs.get(key).list.push({ id, a, b, set });
    };
    for (const it of items) {
      const { plan, start, end } = it, { upright, out, inn, a, b } = plan;
      if (!it.round) {
        if (smart && !it.straight) {   // a middle run on a track of its own gap
          const forward = out === "b" || out === "r", cross = upright ? 0 : 1;
          const [s0, e0] = [start[cross], end[cross]];
          addRun(it.gap, forward ? s0 : e0, forward ? e0 : s0, `${plan.id}`, (m) => { it.pts = it.make(m); });
        }
        continue;
      }
      if (upright) {
        const forward = out === "b";
        const x = sideBase + NEAR * lanePick("side", Math.min(start[1], end[1]), Math.max(start[1], end[1]));
        if (!smart) {
          const s1 = [start[0], start[1] + (forward ? 14 : -14)], e1 = [end[0], end[1] + (inn === "t" ? -14 : 14)];
          it.pts = [start, s1, [x, s1[1]], [x, e1[1]], e1, end];
          continue;
        }
        // leave in the gap beside the source, enter from the gap beside the target, the lane between
        const g1 = gapOf(plan, start, end), g2 = gapOf({ upright, out: inn, a: b, b: a }, end, start);
        const ys = [(g1[0] + g1[1]) / 2, (g2[0] + g2[1]) / 2];
        const build = () => { it.pts = [start, [start[0], ys[0]], [x, ys[0]], [x, ys[1]], [end[0], ys[1]], end]; };
        build();
        addRun(g1, forward ? start[0] : x, forward ? x : start[0], `${plan.id}:s`, (m) => { ys[0] = m; build(); });
        addRun(g2, forward ? x : end[0], forward ? end[0] : x, `${plan.id}:e`, (m) => { ys[1] = m; build(); });
      } else {
        // A wrapped label between two short boxes can extend above both endpoints.
        const row = rows.find((r) => r.ids.includes(a.id) && r.ids.includes(b.id));
        const top = row?.t ?? Math.min(a.t, b.t), key = `row${Math.round(top / 4)}`;
        const k = lanePick(key, Math.min(start[0], end[0]), Math.max(start[0], end[0]));
        const over = smart ? top - 10 - NEAR * k : top - 14;
        minY = Math.min(minY, over);
        if (plan.over) it.pts = [start, [start[0], over], [end[0], over], end];
        else {
          const s1 = [start[0] + (out === "r" ? 10 : -10), start[1]], e1 = [end[0] + (inn === "l" ? -10 : 10), end[1]];
          it.pts = [start, s1, [s1[0], over], [e1[0], over], e1, end];
        }
      }
    }
    // the runs of one gap: those that overlap are 12 apart, in the order that crosses least
    for (const { gap, list } of runs.values()) {
      const at = assignTracks(list, gap[0], gap[1], NEAR);
      for (const run of list) run.set(at.get(run.id));
    }
    return { items, grew, lanes: smart ? (lanesOf.get("side") || []).length : 0, minY };
  };

  // the labels, measured once (they must be in the page for that)
  const labels = new Map();
  spec.edges.forEach((edge, i) => {
    if (!edge.label || edge.from === edge.to) return;
    const words = svgEl("text", { class: "bx-tag" });
    words.textContent = edge.label;
    labels.set(`e${i}`, words);
  });
  lines.replaceChildren(...labels.values());
  const sizes = new Map([...labels].map(([id, words]) => {
    const box = words.getBBox();
    return [id, { w: box.width || 7 * words.textContent.length, h: box.height || 14 }];
  }));

  const stageBox = { w: Math.ceil(stage.scrollWidth), h: Math.ceil(stage.scrollHeight) };
  const shape = (item) => ({ id: item.plan.id, a: item.plan.edge.from, b: item.plan.edge.to, pts: item.pts, both: !!item.plan.edge.both });
  const boxList = every.map((r) => ({ id: r.id, l: r.l, t: r.t, r: r.r, b: r.b }));
  const taken = [...boxList.map((r) => ({ l: r.l - 2, t: r.t - 2, r: r.r + 2, b: r.b + 2 })), ...names,
    { l: stageBox.w, t: -1e6, r: 1e6, b: 1e6 }, { l: -1e6, t: -1e6, r: 0, b: 1e6 }];   // a label stays inside the stage
  // labels: the old rule (beside the middle run) or the placement beside the longest free run
  const tagsOf = (result, smart) => {
    const out = [], put = [...taken];
    for (const item of result.items) {
      const size = sizes.get(item.plan.id);
      if (!size) continue;
      const { pts } = item;
      if (smart) {
        const others = result.items.filter((o) => o !== item).map((o) => o.pts);
        const spot = placeTag(shape(item), size, put, others);
        item.tag = spot;
        out.push({ edge: item.plan.id, l: spot.l, t: spot.t, r: spot.r, b: spot.b });
        put.push(spot);
      } else {
        const [p, q] = item.round ? [pts[2], pts[3]] : pts.length === 4 ? [pts[1], pts[2]] : [pts[0], pts[1]];
        const level = Math.abs(p[1] - q[1]) < 0.5;
        const spot = level
          ? { x: r1((p[0] + q[0]) / 2), y: r1(p[1] - 7), anchor: "middle" }
          : { x: r1(p[0] + 8), y: r1((p[1] + q[1]) / 2 + 4), anchor: "start" };
        const l = spot.anchor === "middle" ? spot.x - size.w / 2 : spot.x;
        item.tag = { ...spot, l, r: l + size.w, t: spot.y - size.h + 3, b: spot.y + 2 };
        out.push({ edge: item.plan.id, l, t: item.tag.t, r: l + size.w, b: item.tag.b });
      }
    }
    return out;
  };
  const run = (result, smart) => {
    const tags = tagsOf(result, smart);
    return check({ boxes: boxList, routes: result.items.map(shape), tags, frames, stage: stageBox });
  };

  const plain = route(false);
  const before = run(plain, false);
  let best = route(true), after = run(best, true);
  // an arrow still through a box or out of the stage goes round by the corridor instead, once
  const bad = new Set();
  for (const item of after.items) {
    if (!["through_node", "out_of_bounds"].includes(item.rule)) continue;
    for (const w of item.where) for (const id of [].concat(w)) if (typeof id === "string" && /^e\d+$/.test(id)) bad.add(id);
  }
  const reserved = best.minY < 6 || (best.lanes > 0 && pad.side < 14 + NEAR * best.lanes);
  if (bad.size && !reserved) {
    const again = route(true, bad);
    const next = run(again, true);
    if (next.hard < after.hard || (next.hard === after.hard && next.score < after.score)) { best = again; after = next; }
  }

  // room for the detours: above the row and right of the boxes
  let moved = false;
  const lowTag = Math.min(...best.items.map((i) => (i.tag ? i.tag.t : Infinity)));
  const need = Math.max(6 - best.minY, 2 - lowTag);
  if (need > 0) { stage.style.setProperty("--bx-top", `${Math.ceil(pad.top + need)}px`); moved = true; }
  if (best.lanes > 0 && pad.side < 14 + NEAR * best.lanes - 0.5) { stage.style.setProperty("--bx-side", `${14 + NEAR * best.lanes}px`); moved = true; }
  // a side with more arrows than it holds: its box is widened one step
  let widened = 0;
  for (const id of best.grew) {
    const box = boxes.get(id);
    if (!box.classList.contains("bx-wide")) { box.classList.add("bx-wide"); widened += 1; moved = true; }
  }

  // draw
  const parts = [];
  const head = (tip, from) => {
    const angle = Math.atan2(tip[1] - from[1], tip[0] - from[0]);
    const a = 8, w = 3.5, c = Math.cos(angle), s = Math.sin(angle);
    const [x, y] = tip;
    const p = [[x, y], [x - a * c + w * s, y - a * s - w * c], [x - a * c - w * s, y - a * s + w * c]];
    parts.push(svgEl("path", { d: `M${p.map(([px, py]) => `${r1(px)} ${r1(py)}`).join("L")}Z`, class: "bx-head" }));
  };
  let right = stageBox.w, bottom = stageBox.h;
  for (const item of best.items) {
    const { plan, pts, start, end } = item, { edge } = plan;
    const drawn = pts.map((q) => [...q]);
    drawn[drawn.length - 1] = back(end, pts[pts.length - 2], 6);
    if (edge.both) drawn[0] = back(start, pts[1], 6);
    const way = edge["style"] || "solid";   // solid, dashed (~>) or dotted (..>), read by its key
    parts.push(svgEl("path", { d: elbow(drawn), class: `bx-line${way !== "solid" ? ` bx-line-${way}` : ""}` }));
    head(end, pts[pts.length - 2]);
    if (edge.both) head(start, pts[1]);
    for (const [x, y] of pts) { right = Math.max(right, x + 2); bottom = Math.max(bottom, y + 2); }
    const words = labels.get(plan.id);
    if (words) {
      words.setAttribute("x", String(r1(item.tag.x)));
      words.setAttribute("y", String(r1(item.tag.y)));
      words.setAttribute("text-anchor", item.tag.anchor);
      parts.push(words);
      right = Math.max(right, item.tag.r + 2); bottom = Math.max(bottom, item.tag.b + 2);
    }
  }
  // a name or note cut to three lines: the box shows the whole of it on hover
  for (const box of boxes.values()) {
    const cut = [...box.children].some((part) => part.scrollHeight > part.clientHeight + 1);
    if (cut) box.setAttribute("title", box.full); else box.removeAttribute("title");
  }
  lines.setAttribute("width", String(Math.ceil(right)));
  lines.setAttribute("height", String(Math.ceil(bottom)));
  lines.replaceChildren(...parts);

  const changes = [];
  if (widened) changes.push({ rule: "ports", n: widened });
  const record = summarize(before, after, changes, { what: "diagram", view: Math.round(at.width) });
  return { again: moved, record };
}

function boxView(figure, source) {
  let spec;
  try {
    spec = parseSpec(source);
  } catch (error) {
    if (!(error instanceof SpecError)) throw error;
    if (figure.failed) {
      figure.replaceChildren(figure.failed(`${error.line ? `${error.line}번째 줄: ` : ""}${error.message}`));
      return;
    }
    figure.replaceChildren(codeBlock(source, { lang: "diagram" }), h("p", { class: "help wk-diagram-why", role: "note" },
      `${error.line ? `${error.line}번째 줄: ` : ""}${error.message} 그림 대신 코드를 보여 드립니다.`));
    return;
  }
  const byId = new Map(spec.nodes.map((n) => [n.id, n]));
  const label = (id) => byId.get(id).label;
  const boxes = new Map();
  const tint = (colour) => (colour ? ` bx-c-${colour}` : "");
  const role = (name) => (name && name !== "process" ? ` bx-r-${name}` : "");
  const order = layersOf(spec);
  const across = directionOf(spec, order) === "LR";
  const layers = order.map((layer) => h("section", { class: `bx-layer${layer.name ? " bx-named" : ""}${tint(layer.colour)}`,
    "aria-label": layer.name || null },
  layer.name && h("p", { class: "bx-layer-name", "aria-hidden": "true" }, layer.name),
  h("div", { class: "bx-row" }, layer.ids.map((id) => {
    const n = byId.get(id);
    const outs = spec.edges.filter((e) => e.from === id || (e.both && e.to === id))
      .map((e) => `${label(e.from === id ? e.to : e.from)}${e.label ? `(${e.label})` : ""}`);
    const ins = spec.edges.filter((e) => e.to === id && !e.both).map((e) => `${label(e.from)}${e.label ? `(${e.label})` : ""}`);
    const kind = n.role && n.role !== "process" ? globalThis.askdbLook?.roles?.[n.role]?.label : "";   // look.js
    const said = [n.label, kind, n.note, outs.length && `다음: ${outs.join(", ")}`, ins.length && `이전: ${ins.join(", ")}`]
      .filter(Boolean).join(". ");
    const box = h("div", { class: `bx-node${tint(n.colour)}${role(n.role)}`, tabindex: "0", role: "group", "aria-label": said },
      h("span", { class: "bx-label" }, n.label), n.note && h("span", { class: "bx-note" }, n.note));
    box.full = [n.label, n.note].filter(Boolean).join(" — ");
    boxes.set(id, box);
    return box;
  }))));
  const lines = svgEl("svg", { class: "bx-lines", "aria-hidden": "true", focusable: "false" });
  const stage = h("div", { class: `bx-stage${across ? " bx-lr" : ""}` }, layers);
  stage.prepend(lines);
  const name = spec.title || "상자 다이어그램";
  figure.setAttribute("aria-label", `다이어그램: ${name}`);
  const view = h("div", { class: "wk-diagram-view bx-view" }, stage);
  figure.replaceChildren(spec.title && h("figcaption", { class: "bx-title" }, spec.title), view, ...codeToggle(source, "diagram"));
  let queued = false, settling = 0;
  // one wiring pass; true when it changed the layout (room for detours, a wider box) and must be measured again
  const run = () => {
    if (!stage.isConnected) return false;
    // 1. a row wider than its view is turned top to bottom (the CSS column layout takes over), and back when it fits
    lines.setAttribute("width", "0");
    lines.setAttribute("height", "0");
    let side = across;
    if (across) {
      stage.classList.add("bx-lr");
      side = !needsFlip(stage.scrollWidth, view.clientWidth);
      if (!side) stage.classList.remove("bx-lr");
    }
    const { again, record } = wire(stage, lines, spec, boxes, side);
    if (record && !side && across) {
      record.fixed.unshift({ rule: "flip", n: 1, text: say("flip", 1, true) });
      if (record.state === "pass") record.state = "fixed";
    }
    if (again && settling < 2) { settling += 1; return true; }
    settling = 0;
    if (!record) return false;
    // 7. still wider than its view: the edge fades and a line says it scrolls
    if (view.scrollWidth > view.clientWidth + 1) scrollOn(view); else scrollOff(view);
    figure.qa = record;
    qaNote(figure, record, { after: figure.querySelector(".lq-hint") || view });
    return false;
  };
  const redraw = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (run()) redraw();
    });
  };
  figure.settle = () => { for (let k = 0; k < 4 && run(); k += 1); };   // now, without waiting for a frame (tests, print)
  new ResizeObserver(redraw).observe(stage);
  redraw();
}

// The `diagram` hook of markdown.js. `live`: the preview of the text being typed. `lang`: the fence's.
// `failed(why) -> Node`: what a drawing that cannot be drawn shows instead (the chat's note and 다시 그리기);
// without it the code stays with the reason under it (the wiki, where the code is being written).
export function diagramNode(app, source, live = false, lang = "mermaid", { failed } = {}) {
  if (lang === "wave") return waveNode(app, source, live, { failed });
  if (lang === "diagram" && !isMermaid(source)) {
    const figure = h("figure", { class: "wk-diagram bx" }, codeBlock(source, { lang: "diagram" }));
    figure.failed = failed;
    boxView(figure, source);
    return figure;
  }
  base = app.base();
  api = app.api;
  const figure = h("figure", { class: "wk-diagram" }, failed ? h("p", { class: "help" }, "그림을 그리는 중…")
    : codeBlock(source, { lang: "mermaid" }));
  figure.failed = failed;
  figure.source = source;
  paint(figure, source, live ? 300 : 0);
  return figure;
}

new MutationObserver(() => {
  for (const figure of document.querySelectorAll("figure.wk-diagram")) if (figure.source) paint(figure, figure.source, 0);
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
