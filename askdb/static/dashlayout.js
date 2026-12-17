// 대시보드의 칸 배치 엔진 (docs/design-dash-grid.md §2): pure, no DOM, no kinds. `items` is a map id -> [x, y, w, h] in
// grid cells (12 columns). No function changes its input; each returns a new map with new arrays. Every loop over ids
// runs over an explicitly sorted list, so the result never depends on the order of keys. askdb/dash_layout.py is its twin:
// the two give the same answers bit for bit (tests/test_dashlayout_js.py).

export const COLS = 12, ROW = 40, GAP = 16, MIN_W = 2, MIN_H = 2, MAX_H = 24, MAX_Y = 1000;
export const WIDTHS = [3, 4, 6, 8, 12];
export const LEGACY_W = { 2: 3, 3: 3, 4: 4, 5: 6, 6: 6, 7: 8, 8: 8, 9: 8, 10: 12, 11: 12, 12: 12 };
export const DEFAULT = [6, 6];

// The per-kind table of the contract (§6), data only: the 보통 size, the floor and cap of the drag handles, the menu's
// 작게 and 크게, and the rank 종류별로 sorts by. Sizes are columns x rows.
export const KINDS = {
  number: { w: 3, h: 2, minW: 2, minH: 2, maxW: 6, maxH: 6, small: [2, 2], large: [4, 4], rank: 0 },
  chart: { w: 6, h: 6, minW: 3, minH: 4, maxW: 12, maxH: 16, small: [4, 5], large: [8, 8], rank: 1 },
  table: { w: 12, h: 8, minW: 4, minH: 4, maxW: 12, maxH: 24, small: [6, 6], large: [12, 12], rank: 2 },
  text: { w: 12, h: 2, minW: 3, minH: 2, maxW: 12, maxH: 24, small: [6, 2], large: [12, 6], rank: 2 },
  link: { w: 3, h: 2, minW: 2, minH: 2, maxW: 12, maxH: 4, small: [2, 2], large: [6, 2], rank: 0 },
  image: { w: 6, h: 6, minW: 2, minH: 2, maxW: 12, maxH: 24, small: [3, 4], large: [8, 10], rank: 1 },
  wiki: { w: 6, h: 8, minW: 3, minH: 4, maxW: 12, maxH: 24, small: [4, 6], large: [12, 12], rank: 1 },
  diagram: { w: 12, h: 8, minW: 4, minH: 4, maxW: 12, maxH: 24, small: [6, 6], large: [12, 12], rank: 1 },
  svg: { w: 6, h: 6, minW: 3, minH: 4, maxW: 12, maxH: 24, small: [4, 4], large: [8, 10], rank: 1 },
  pictures: { w: 12, h: 6, minW: 4, minH: 4, maxW: 12, maxH: 24, small: [6, 4], large: [12, 10], rank: 1 },
  app: { w: 12, h: 10, minW: 4, minH: 6, maxW: 12, maxH: 24, small: [6, 8], large: [12, 16], rank: 2 },
  other: { w: 6, h: 6, minW: 2, minH: 2, maxW: 12, maxH: 24, small: [4, 4], large: [8, 8], rank: 1 },
};

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const isInt = (v) => typeof v === "number" && Number.isInteger(v);
const sortedIds = (items) => Object.keys(items).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
const copy = (items) => {
  const out = {};
  for (const id of sortedIds(items)) out[id] = items[id].slice();
  return out;
};
const byRead = (items) => (a, b) => {
  const p = items[a], q = items[b];
  return p[1] - q[1] || p[0] - q[0] || (a < b ? -1 : a > b ? 1 : 0);
};

export function overlaps(a, b) {
  return a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];
}

export const readingOrder = (items) => Object.keys(items).sort(byRead(items));

const anyOverlap = (items) => {
  const ids = sortedIds(items);
  for (let i = 0; i < ids.length; i += 1) for (let k = i + 1; k < ids.length; k += 1) if (overlaps(items[ids[i]], items[ids[k]])) return true;
  return false;
};

export function valid(items) {
  for (const id of sortedIds(items)) {
    const r = items[id];
    if (!Array.isArray(r) || r.length !== 4 || !r.every(isInt)) return false;
    const [x, y, w, h] = r;
    if (w < MIN_W || w > COLS || h < MIN_H || h > MAX_H || x < 0 || x + w > COLS || y < 0 || y + h > MAX_Y) return false;
  }
  return !anyOverlap(items);
}

export function legacyW(w) {
  if (LEGACY_W[w] !== undefined) return LEGACY_W[w];
  let best = WIDTHS[0];
  for (const x of WIDTHS) if (Math.abs(x - w) <= Math.abs(best - w)) best = x;  // a tie takes the larger
  return best;
}

export const legacyH = (h) => Math.min(6, Math.max(1, Math.floor((h + 1) / 2)));

// 2.1: CSS Grid's sparse `grid-auto-flow: row` in 12 columns. order: ids; sizes: id -> [w, h].
export function flowPack(order, sizes) {
  let cx = 0, cy = 0;
  const out = {}, placed = [];
  for (const id of order) {
    const w = Math.min(COLS, sizes[id][0]), h = sizes[id][1];
    for (;;) {
      while (cx + w <= COLS && placed.some((c) => overlaps([cx, cy, w, h], c))) cx += 1;
      if (cx + w <= COLS) break;
      cy += 1;
      cx = 0;
    }
    const rect = [cx, cy, w, h];
    out[id] = rect;
    placed.push(rect);
  }
  return out;
}

// 2.2: the first place, row by row, where a w x h card fits among `items`.
export function firstFree(items, w, h) {
  const rects = sortedIds(items).map((id) => items[id]);
  const wide = Math.min(COLS, w);
  for (let y = 0; ; y += 1) {
    for (let x = 0; x <= COLS - wide; x += 1) {
      if (!rects.some((c) => overlaps([x, y, wide, h], c))) return [x, y];
    }
  }
}

// 2.3: one pass that leaves no overlap; items only move down.
export function sweep(items, first = null, pin = false) {
  const ids = sortedIds(items), read = byRead(items);
  let order;
  if (first !== null && pin) order = [first, ...ids.filter((id) => id !== first).sort(read)];
  else if (first !== null) {
    order = ids.slice().sort((a, b) => items[a][1] - items[b][1] || (a === first ? 0 : 1) - (b === first ? 0 : 1)
      || items[a][0] - items[b][0] || (a < b ? -1 : a > b ? 1 : 0));
  } else order = ids.slice().sort(read);
  const placed = [], out = {};
  for (const id of order) {
    const r = items[id].slice();
    for (;;) {
      const hits = placed.filter((c) => overlaps(c, r));
      if (!hits.length) break;
      r[1] = Math.max(...hits.map((c) => c[1] + c[3]));
    }
    placed.push(r);
    out[id] = r;
  }
  return out;
}

// 2.4: every card as far up as its columns allow. Input has no overlap.
export function compact(items) {
  const placed = [], out = {};
  for (const id of readingOrder(items)) {
    const r = items[id].slice();
    let y = 0;
    for (const c of placed) if (c[0] < r[0] + r[2] && r[0] < c[0] + c[2]) y = Math.max(y, c[1] + c[3]);
    r[1] = y;
    placed.push(r);
    out[id] = r;
  }
  return out;
}

// 2.5
export function moveTo(items, id, x, y, compacting) {
  if (!items[id]) return copy(items);
  const work = copy(items), [, , w, h] = work[id];
  work[id] = [clamp(x, 0, COLS - w), clamp(y, 0, MAX_Y - h), w, h];
  const swept = sweep(work, id, false);
  return compacting ? compact(swept) : swept;
}

// 2.6: `handle` one of n s e w ne nw se sw; dx, dy in cells from the start of the drag.
export function resizeFrom(items, id, handle, dx, dy, limits, compacting) {
  if (!items[id]) return copy(items);
  const work = copy(items), [x0, y0, w0, h0] = items[id];
  let x = x0, y = y0, w = w0, h = h0;
  const { minW, minH, maxW, maxH } = limits;
  if (handle.includes("e")) w = clamp(w0 + dx, minW, Math.min(maxW, COLS - x0));
  if (handle.includes("w")) {
    const right = x0 + w0;
    w = clamp(w0 - dx, minW, Math.min(maxW, right));
    x = right - w;
  }
  if (handle.includes("s")) h = clamp(h0 + dy, minH, Math.min(maxH, MAX_Y - y0));
  if (handle.includes("n")) {
    const bottom = y0 + h0;
    h = clamp(h0 - dy, minH, Math.min(maxH, bottom));
    y = bottom - h;
  }
  work[id] = [x, y, w, h];
  const swept = sweep(work, id, true);
  return compacting ? compact(swept) : swept;
}

// 2.7: the caller builds `order` and `sizes`.
export function autoArrange(items, order, sizes, compacting) {
  const packed = flowPack(order, sizes);
  return compacting ? compact(packed) : packed;
}

export const fitRows = (px) => Math.max(1, Math.floor((Math.max(0, Math.ceil(px)) + 16 + 55) / 56));

const validPair = (card) => WIDTHS.includes(card.w) && isInt(card.h) && card.h >= 1 && card.h <= 6;
const sizeOfCard = (card) => (validPair(card) ? [card.w, 2 * card.h] : DEFAULT.slice());
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

// 2.8: what to keep of a file's layout. cards: [{id, w, h}] in FILE order; block: the raw `layout` value or null.
// Returns {compact, order, items, legacy, changed}. Never throws. `trust`: the block is the page's own (no old-app steps).
export function settle(cards, block, trust = false) {
  const ids = cards.map((c) => c.id);
  const known = new Set(ids);
  // 0. PARSE
  let compacting = false;
  const stored = {};
  if (isObject(block) && block.version === 1 && block.cols === COLS && isObject(block.items)) {
    compacting = typeof block.compact === "boolean" ? block.compact : true;
    for (const id of Object.keys(block.items).sort()) {
      const r = block.items[id];
      if (!Array.isArray(r) || r.length !== 4 || !r.every(isInt)) continue;
      const [x, y, w, h] = r;
      if (x >= 0 && w >= 1 && x + w <= COLS && y >= 0 && h >= 1 && y + h <= MAX_Y) stored[id] = r.slice();
    }
  }
  // 1. KEEP
  let items = {};
  let changed = false;
  for (const id of Object.keys(stored)) if (!known.has(id)) changed = true;
  for (const id of ids) if (stored[id]) items[id] = stored[id].slice();
  const has = (id) => items[id] !== undefined;
  const finish = (it) => {
    const order = readingOrder(it), legacy = {};
    for (const id of order) legacy[id] = [legacyW(it[id][2]), legacyH(it[id][3])];
    return { compact: compacting, order, items: it, legacy, changed };
  };
  // 2. NONE
  if (!Object.keys(items).length) {
    const sizes = {};
    for (const card of cards) sizes[card.id] = validPair(card) ? [card.w, card.h] : [6, 3];
    const flow = flowPack(ids, sizes);
    items = {};
    for (const id of ids) items[id] = [flow[id][0], flow[id][1] * 2, flow[id][2], flow[id][3] * 2];
    changed = true;
    return finish(items);
  }
  const before = copy(items);
  let reflowed = false;
  if (!trust) {
    // 3. RESIZED BY THE OLD APP
    for (const card of cards) {
      if (!has(card.id) || !validPair(card)) continue;
      const r = items[card.id];
      if (card.w !== legacyW(r[2])) { r[2] = card.w; r[0] = Math.min(r[0], COLS - r[2]); changed = true; }
      if (card.h !== legacyH(r[3])) { r[3] = 2 * card.h; changed = true; }
    }
    // 4. REORDERED BY THE OLD APP
    const have = ids.filter(has), want = readingOrder(before).filter((id) => has(id));
    if (have.join("\u0000") !== want.join("\u0000")) {
      const sizes = {};
      for (const card of cards) sizes[card.id] = has(card.id) ? [items[card.id][2], items[card.id][3]] : sizeOfCard(card);
      items = flowPack(ids, sizes);
      changed = true;
      reflowed = true;
    }
  }
  // 5. NEW CARDS
  if (!reflowed) {
    for (const card of cards) {
      if (has(card.id)) continue;
      const [w, h] = sizeOfCard(card), [x, y] = firstFree(items, w, h);
      items[card.id] = [x, y, w, h];
      changed = true;
    }
  }
  // 6. CLAMP
  for (const id of sortedIds(items)) {
    const [x, y, w0, h0] = items[id];
    const w = clamp(w0, MIN_W, COLS), h = clamp(h0, MIN_H, MAX_H);
    const next = [Math.min(x, COLS - w), Math.min(y, MAX_Y - h), w, h];
    if (next[0] !== x || next[1] !== y || w !== w0 || h !== h0) changed = true;
    items[id] = next;
  }
  // 7. COLLISIONS
  if (anyOverlap(items)) {
    items = sweep(items, null, false);
    changed = true;
  }
  if (changed && compacting) items = compact(items);
  // 8. OUT
  return finish(items);
}

const differs = (a, b) => {
  const ids = Object.keys(a);
  if (ids.length !== Object.keys(b).length) return true;
  return ids.some((id) => !b[id] || a[id].some((v, i) => v !== b[id][i]));
};
export const sameItems = (a, b) => !differs(a, b);

// 2.9: one keyboard step (exactly one of dx, dy is +-1), or null at the edge. With 자동 정렬 on, one row down often
// springs back, so the target goes on one more cell until something changes.
export function nudge(items, id, dx, dy, compacting) {
  const [x0, y0, w] = items[id];
  const bottom = Math.max(...Object.keys(items).map((k) => items[k][1] + items[k][3]));
  for (let k = 1; ; k += 1) {
    const x = x0 + dx * k, y = y0 + dy * k;
    if (x < 0 || x + w > COLS || y < 0 || y > bottom) return null;
    const r = moveTo(items, id, x, y, compacting);
    if (differs(r, items)) return r;
  }
}
