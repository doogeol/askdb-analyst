// The mind map's layout (design mindmap §7). Pure: no DOM, no fonts, no clock, no randomness. It is the twin of
// askdb/mindmap_svg.py `layout`: the same table of widths, the same wrap, the same rounding (half), the same side
// split, so that the page and every export draw the same numbers. Change one only with the other.
import { visible, defaultOpen } from "./mindmapmodel.js";

export { visible };

const WIDE = [[0x1100, 0x115f], [0x2e80, 0x303e], [0x3041, 0x33ff], [0x3400, 0x4dbf], [0x4e00, 0x9fff], [0xa000, 0xa4cf], [0xac00, 0xd7a3],
  [0xf900, 0xfaff], [0xfe30, 0xfe4f], [0xff00, 0xff60], [0xffe0, 0xffe6], [0x1f300, 0x1faff], [0x20000, 0x3fffd]];
const wide = (cp) => WIDE.some(([a, b]) => cp >= a && cp <= b);
const em = (cp) => (wide(cp) ? 1.0 : cp >= 65 && cp <= 90 ? 0.68 : 0.56);

const points = (text) => Array.from(String(text), (ch) => ch.codePointAt(0));

// size × Σ em, the sum added from the left.
export function width(text, size) {
  let sum = 0;
  for (const cp of points(text)) sum += em(cp);
  return size * sum;
}

const rstrip = (s) => s.replace(/\s+$/u, "");

// -> {lines, truncated}
export function wrap(label, max, size, lines) {
  const out = [];
  let cur = "", truncated = false;
  for (let word of String(label).split(" ")) {
    const trial = cur ? `${cur} ${word}` : word;
    if (width(trial, size) <= max) { cur = trial; continue; }
    if (cur) { out.push(cur); cur = ""; }
    while (width(word, size) > max) {
      const chars = Array.from(word);
      let k = 1;
      while (k < chars.length && width(chars.slice(0, k + 1).join(""), size) <= max) k += 1;
      out.push(chars.slice(0, k).join(""));
      word = chars.slice(k).join("");
    }
    cur = word;
  }
  if (cur) out.push(cur);
  if (out.length > lines) {
    let last = Array.from(out[lines - 1]);
    out.length = lines;
    while (last.length && width(`${last.join("")}…`, size) > max) last.pop();
    out[lines - 1] = `${rstrip(last.join(""))}…`;
    truncated = true;
  }
  return { lines: out, truncated };
}

export const ROOT = { size: 16, line: 22, wrap: 240, padX: 16, padY: 10, lines: 3 };
export const NODE = { size: 14, line: 20, wrap: 200, padX: 12, padY: 7, lines: 3 };
export const H_GAP = 56, V_GAP = 12, MARGIN = 16;

const half = (v) => Math.floor(2 * v + 0.5) / 2;
const ceil4 = (v) => 4 * Math.ceil(v / 4);

function measure(node, root) {
  const k = root ? ROOT : NODE;
  const { lines, truncated } = wrap(node.label, k.wrap, k.size, k.lines);
  let widest = 0;
  for (const line of lines) widest = Math.max(widest, width(line, k.size));
  return { lines, truncated, w: Math.max(48, ceil4(1.06 * widest + 2 * k.padX)), h: lines.length * k.line + 2 * k.padY };
}

const weigh = (node) => 1 + node.children.reduce((sum, c) => sum + weigh(c), 0);

// tree: the whole tree of §2. {open, all, mode}: open defaults to the rule of §7.1. -> {width, height, nodes, links}
export function layout(tree, { open, all, mode = "auto" } = {}) {
  const shown = visible(tree, open || defaultOpen(tree), all || new Set());
  const whole = new Map();
  const fill = (node) => { whole.set(node.id, node); node.children.forEach(fill); };
  fill(tree.root);

  const boxes = new Map();   // id -> the measured and placed box
  const order = [];          // pre-order of the visible tree
  const build = (node, parent, depth, branch) => {
    const box = { id: node.id, node, parent, depth, branch, more: node.more, hidden: node.hidden, ...measure(node, depth === 0), x: 0, y: 0, cy: 0, side: "right", kids: [] };
    boxes.set(node.id, box);
    order.push(box);
    node.children.forEach((c, i) => box.kids.push(build(c, box, depth + 1, depth === 0 ? i : branch)));
    return box;
  };
  const root = build(shown, null, 0, -1);
  root.side = "root";

  const extent = (box) => {
    if (!box.kids.length) return (box.ext = box.h);
    let sum = 0;
    for (const kid of box.kids) sum += extent(kid);
    return (box.ext = Math.max(box.h, sum + V_GAP * (box.kids.length - 1)));
  };
  extent(root);

  // sides
  const kids = root.kids;
  const weights = kids.map((k) => (k.more ? 1 : weigh(whole.get(k.id))));
  let split = kids.length;
  if (!(mode === "right" || (mode === "auto" && kids.length < 5) || kids.length < 2)) {
    const total = weights.reduce((a, b) => a + b, 0);
    let best = Infinity, left = 0;
    for (let s = 1; s < kids.length; s += 1) {
      left += weights[s - 1];
      const diff = Math.abs(left - (total - left));
      if (diff < best) { best = diff; split = s; }
    }
  }
  const rightKids = kids.slice(0, split), leftKids = kids.slice(split);

  const place = (box, x, top) => {
    box.x = x;
    box.cy = top + box.ext / 2;
    box.y = box.cy - box.h / 2;
    let sum = 0;
    for (const kid of box.kids) sum += kid.ext;
    sum += V_GAP * Math.max(0, box.kids.length - 1);
    let cursor = box.cy - sum / 2;
    for (const kid of box.kids) { place(kid, box.x + box.w + H_GAP, cursor); cursor += kid.ext + V_GAP; }
  };
  root.x = -root.w / 2;
  root.cy = 0;
  root.y = -root.h / 2;
  const group = (list, side) => {
    let sum = 0;
    for (const kid of list) sum += kid.ext;
    sum += V_GAP * Math.max(0, list.length - 1);
    let cursor = -sum / 2;
    for (const kid of list) { place(kid, root.x + root.w + H_GAP, cursor); cursor += kid.ext + V_GAP; }
    const mark = (box) => { box.side = side; if (side === "left") box.x = -box.x - box.w; box.kids.forEach(mark); };
    list.forEach(mark);
  };
  group(rightKids, "right");
  group(leftKids, "left");

  // normalise
  let minX = Infinity, minY = Infinity;
  for (const b of order) { minX = Math.min(minX, b.x); minY = Math.min(minY, b.y); }
  const dx = MARGIN - minX, dy = MARGIN - minY;
  let maxX = -Infinity, maxY = -Infinity;
  for (const b of order) { b.x += dx; b.y += dy; b.cy += dy; maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h); }

  const links = [];
  for (const b of order) {
    if (!b.parent) continue;
    const p = b.parent, left = b.side === "left";
    const x1 = left ? p.x : p.x + p.w, y1 = p.cy, x2 = left ? b.x + b.w : b.x, y2 = b.cy;
    links.push({ from: p.id, to: b.id, x1: half(x1), y1: half(y1), x2: half(x2), y2: half(y2), mx: half((x1 + x2) / 2) });
  }
  return {
    width: half(maxX + MARGIN), height: half(maxY + MARGIN),
    nodes: order.map((b) => ({ id: b.id, x: half(b.x), y: half(b.y), w: half(b.w), h: half(b.h), cy: half(b.cy), lines: b.lines,
      truncated: b.truncated, side: b.side, depth: b.depth, branch: b.branch, more: b.more, hidden: b.hidden })),
    links,
  };
}
