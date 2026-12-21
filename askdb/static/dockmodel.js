// The layout of the dock (docs/design-dock.md §1), as pure data. No imports, no page, no clock, no chance.
// Every function returns a new layout and never changes its argument; an operation that cannot be done returns
// the SAME object, so the controller compares by identity.
//
//   layout = { root: node, focus: "g2", max: null | "g2", seq: 3 }          seq: the next group number
//   node   = { t: "g", id: "g1", tabs: ["c0a1b2c3d4e", "n:topics/x"], active: 0 }
//          | { t: "s", dir: "row" | "col", kids: [node, node, ...], sizes: [600, 400] }   permille

export const MAX_GROUPS = 6;
export const MAX_NOTES = 8;
export const MAX_CHATS = 20;
export const MIN_SIZE = 150;
export const BUDGET = 1024;  // bytes of UTF-8 of the stored form, per project
const MAX_DEPTH = 3;         // splits inside splits
const LONG_NOTE = 200;       // a longer note id is not stored (it lives until reload)
const LONGEST = 1000;        // a longer string is not a tab at all
const CHAT = /^(c[0-9a-f]{10}|new)$/;

export const kindOf = (id) => (typeof id === "string" && id.startsWith("n:") ? "note" : "chat");

const isTab = (id) => typeof id === "string" && id.length <= LONGEST && (CHAT.test(id) || (id.length > 2 && id.startsWith("n:")));
const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);

// --- walking ------------------------------------------------------------------------------------

const walk = (node, out) => {
  if (node.t === "g") out.push(node);
  else for (const kid of node.kids) walk(kid, out);
  return out;
};

export const groups = (layout) => walk(layout.root, []);

export function find(layout, tab) {
  for (const group of groups(layout)) {
    const index = group.tabs.indexOf(tab);
    if (index >= 0) return { group, index };
  }
  return null;
}

const byId = (layout, gid) => groups(layout).find((g) => g.id === gid) || null;

export const front = (layout) => {
  const group = byId(layout, layout.focus) || groups(layout)[0];
  return group.tabs[group.active];
};

export const chats = (layout) => groups(layout).flatMap((g) => g.tabs.filter((t) => kindOf(t) === "chat"));

export const isPlain = (layout) => {
  const all = groups(layout);
  return all.length === 1 && all[0].tabs.every((t) => kindOf(t) === "chat");
};

const count = (all, kind) => all.reduce((n, g) => n + g.tabs.filter((t) => kindOf(t) === kind).length, 0);
const full = (all, tab) => (kindOf(tab) === "note" ? count(all, "note") >= MAX_NOTES : count(all, "chat") >= MAX_CHATS);

const depthOf = (node) => (node.t === "g" ? 0 : 1 + Math.max(...node.kids.map(depthOf)));

// --- shaping ------------------------------------------------------------------------------------

const copy = (node) => (node.t === "g" ? { t: "g", id: node.id, tabs: [...node.tabs], active: node.active }
  : { t: "s", dir: node.dir, kids: node.kids.map(copy), sizes: [...node.sizes] });

const clone = (layout) => ({ root: copy(layout.root), focus: layout.focus, max: layout.max, seq: layout.seq });

// Integers of MIN_SIZE or more that sum to 1000, in the proportions given. A valid list comes back unchanged.
function fixSizes(sizes, n) {
  let list = Array.from({ length: n }, (_, i) => {
    const v = sizes?.[i];
    return Number.isFinite(v) && v > 0 ? Math.min(v, 1e9) : 1000 / n;
  });
  const total = list.reduce((a, b) => a + b, 0);
  if (total !== 1000) list = list.map((v) => (v * 1000) / total);
  const free = 1000 - MIN_SIZE * n;
  const extra = list.map((v) => Math.max(0, v - MIN_SIZE));
  const sum = extra.reduce((a, b) => a + b, 0);
  const exact = extra.map((v) => MIN_SIZE + (sum > 0 ? (v * free) / sum : free / n));
  const out = exact.map((v) => Math.floor(v + 1e-9));
  let rest = 1000 - out.reduce((a, b) => a + b, 0);
  const order = exact.map((v, i) => i).sort((a, b) => (exact[b] - out[b]) - (exact[a] - out[a]) || a - b);
  for (let i = 0; rest > 0; i = (i + 1) % n) { out[order[i]] += 1; rest -= 1; }
  return out;
}

// Empty groups leave (their room goes to the neighbour), a split of one is its kid, a split inside a split of the
// same direction is taken up. Returns the node, or null when nothing is left.
function tidy(node) {
  if (node.t === "g") return node.tabs.length ? node : null;
  const kids = [], sizes = [];
  let spare = 0;
  node.kids.forEach((kid, i) => {
    const done = tidy(kid);
    const size = Number.isFinite(node.sizes?.[i]) && node.sizes[i] > 0 ? node.sizes[i] : 1000 / node.kids.length;
    if (!done) {
      if (sizes.length) sizes[sizes.length - 1] += size; else spare += size;
      return;
    }
    if (done.t === "s" && done.dir === node.dir) {
      const inner = fixSizes(done.sizes, done.kids.length);
      done.kids.forEach((k, j) => { kids.push(k); sizes.push((inner[j] * (size + spare)) / 1000); });
    } else {
      kids.push(done);
      sizes.push(size + spare);
    }
    spare = 0;
  });
  if (!kids.length) return null;
  if (kids.length === 1) return kids[0];
  return { t: "s", dir: node.dir, kids, sizes: fixSizes(sizes, kids.length) };
}

// The same layout, whatever `seq` says.
const sig = (layout) => JSON.stringify([layout.root, layout.focus, layout.max]);
const done = (old, next) => (sig(old) === sig(next) ? old : next);

// The focus goes to another group: a maximised one does not keep covering it.
const look = (next, gid) => {
  next.focus = gid;
  if (next.max && next.max !== gid) next.max = null;
};

// Takes the group at `gid` out; returns the id of the group that takes its room.
function heir(root, gid) {
  const all = walk(root, []);
  const at = all.findIndex((g) => g.id === gid);
  const parentOf = (node) => {
    if (node.t === "g") return null;
    if (node.kids.some((k) => k.t === "g" && k.id === gid)) return node;
    for (const kid of node.kids) { const found = parentOf(kid); if (found) return found; }
    return null;
  };
  const parent = parentOf(root);
  if (parent) {
    const i = parent.kids.findIndex((k) => k.t === "g" && k.id === gid);
    const beside = i > 0 ? walk(parent.kids[i - 1], []).pop() : walk(parent.kids[i + 1], [])[0];
    if (beside) return beside.id;
  }
  return (all[at - 1] || all[at + 1])?.id || null;
}

// The tab leaves its group; the active one is the right neighbour, else the left (app.js `neighbour`).
function take(group, index) {
  group.tabs.splice(index, 1);
  if (group.active > index || group.active >= group.tabs.length) group.active = Math.max(0, group.active - 1);
}

// After tabs left `next`: the empty groups collapse and the focus and `max` still name groups.
function settle(next, emptied) {
  const gone = emptied.find((gid) => gid === next.focus);
  const to = gone ? heir(next.root, gone) : null;
  const root = tidy(next.root);
  if (!root) return initial([]);
  next.root = root;
  const all = walk(root, []);
  if (!all.some((g) => g.id === next.focus)) next.focus = all.some((g) => g.id === to) ? to : all[0].id;
  if (next.max && (all.length < 2 || !all.some((g) => g.id === next.max))) next.max = null;
  if (next.max && next.max !== next.focus) next.max = null;
  return next;
}

// --- building -----------------------------------------------------------------------------------

const clean = (ids) => [...new Set(Array.isArray(ids) ? ids.filter((id) => typeof id === "string" && CHAT.test(id)) : [])].slice(0, MAX_CHATS);

export function initial(chatIds) {
  const tabs = clean(chatIds);
  return { root: { t: "g", id: "g1", tabs: tabs.length ? tabs : ["new"], active: 0 }, focus: "g1", max: null, seq: 2 };
}

// Anything (a stored preference, a wrong one) as a valid layout; never throws.
export function normalize(value, chatIds) {
  const layout = isObject(value) && value.v === 1 ? expand(value) : value;
  if (!isObject(layout) || !isObject(layout.root)) return initial(chatIds);
  const seen = new Set(), ids = new Map(), used = new Set();
  const made = [];
  let notes = 0, chatsIn = 0, budget = 2000;
  const accept = (tab) => {
    if (!isTab(tab) || seen.has(tab)) return false;
    if (kindOf(tab) === "note") { if (notes >= MAX_NOTES) return false; notes += 1; } else { if (chatsIn >= MAX_CHATS) return false; chatsIn += 1; }
    seen.add(tab);
    return true;
  };
  const read = (node, depth) => {
    if (!isObject(node) || depth > 16 || (budget -= 1) < 0) return null;
    if (node.t === "s" && Array.isArray(node.kids)) {
      const kids = [], sizes = [];
      node.kids.slice(0, 64).forEach((kid, i) => {
        const got = read(kid, depth + 1);
        if (got) { kids.push(got); sizes.push(Array.isArray(node.sizes) ? node.sizes[i] : undefined); }
      });
      return kids.length ? { t: "s", dir: node.dir === "col" ? "col" : "row", kids, sizes } : null;
    }
    if (node.t !== "g" || !Array.isArray(node.tabs)) return null;
    const list = node.tabs.slice(0, 200);
    const current = list[Number.isInteger(node.active) ? node.active : 0];
    const tabs = list.filter(accept);
    if (!tabs.length) return null;
    if (made.length >= MAX_GROUPS) {  // no room for another group: its tabs join the last one
      made[made.length - 1].tabs.push(...tabs);
      return null;
    }
    const group = { t: "g", id: typeof node.id === "string" ? node.id : "", tabs, active: Math.max(0, tabs.indexOf(current)) };
    made.push(group);
    return group;
  };
  let root = read(layout.root, 0);
  if (!root) return initial(chatIds);
  let seq = 1;
  for (const group of made) {
    const old = group.id;
    if (!/^g[1-9]\d{0,6}$/.test(old) || used.has(old)) {
      while (used.has(`g${seq}`)) seq += 1;
      group.id = `g${seq}`;
    }
    used.add(group.id);
    if (!ids.has(old)) ids.set(old, group.id);
  }
  root = tidy(root);
  const flat = (node, depth) => {
    if (node.t === "g") return node;
    if (depth >= MAX_DEPTH) {
      const inside = walk(node, []);
      return { t: "g", id: inside[0].id, tabs: inside.flatMap((g) => g.tabs), active: inside[0].active };
    }
    return { ...node, kids: node.kids.map((k) => flat(k, depth + 1)) };
  };
  root = tidy(flat(root, 0));
  const all = walk(root, []);
  const named = (id) => (typeof id === "string" && all.some((g) => g.id === ids.get(id)) ? ids.get(id) : null);
  const focus = named(layout.focus) || all[0].id;
  let max = named(layout.max);
  if (all.length < 2 || max !== focus) max = null;
  const top = Math.max(1, ...all.map((g) => Number(g.id.slice(1))));
  const next = { root, focus, max, seq: Math.max(top + 1, Number.isSafeInteger(layout.seq) && layout.seq < 1e9 ? layout.seq : 0) };
  return Array.isArray(chatIds) ? reconcile(next, chatIds) : next;
}

// Chats no longer open leave; new ones join the focused group.
export function reconcile(layout, chatIds) {
  const wanted = clean(chatIds);
  const next = clone(layout);
  const emptied = [];
  for (const group of walk(next.root, [])) {
    for (let i = group.tabs.length - 1; i >= 0; i -= 1) {
      if (kindOf(group.tabs[i]) === "chat" && !wanted.includes(group.tabs[i])) take(group, i);
    }
    if (!group.tabs.length) emptied.push(group.id);
  }
  const have = new Set(chats(next));
  const missing = wanted.filter((id) => !have.has(id));
  if (missing.length) {
    let target = byId(next, next.focus);
    if (!target?.tabs.length) target = walk(next.root, []).find((g) => g.tabs.length);
    if (!target) return done(layout, initial(wanted));
    target.tabs.push(...missing);
  }
  if (!walk(next.root, []).some((g) => g.tabs.length)) return done(layout, initial(wanted));
  return done(layout, settle(next, emptied));
}

// --- the tabs and the focus -----------------------------------------------------------------------

export function open(layout, tab, at = {}) {
  if (!isTab(tab)) return layout;
  if (find(layout, tab)) return activate(layout, tab);
  if (full(groups(layout), tab)) return layout;
  const next = clone(layout);
  const group = byId(next, at.group ?? next.focus);
  if (!group) return layout;
  const index = Number.isInteger(at.index) ? Math.max(0, Math.min(at.index, group.tabs.length)) : group.tabs.length;
  group.tabs.splice(index, 0, tab);
  group.active = index;
  look(next, group.id);
  return next;
}

export function activate(layout, tab) {
  const found = find(layout, tab);
  if (!found) return layout;
  const next = clone(layout);
  byId(next, found.group.id).active = found.index;
  look(next, found.group.id);
  return done(layout, next);
}

export function focusGroup(layout, gid) {
  if (!byId(layout, gid)) return layout;
  const next = clone(layout);
  look(next, gid);
  return done(layout, next);
}

export function focusNth(layout, n) {
  const group = groups(layout)[n - 1];
  return group ? focusGroup(layout, group.id) : layout;
}

export function cycle(layout, step) {
  const group = byId(layout, layout.focus);
  if (!group || group.tabs.length < 2) return layout;
  const at = (group.active + (step < 0 ? -1 : 1) + group.tabs.length) % group.tabs.length;
  return activate(layout, group.tabs[at]);
}

export function close(layout, tab) {
  const found = find(layout, tab);
  if (!found) return layout;
  const next = clone(layout);
  const group = byId(next, found.group.id);
  take(group, found.index);
  return done(layout, settle(next, group.tabs.length ? [] : [group.id]));
}

export function closeOthers(layout, tab) {
  const found = find(layout, tab);
  if (!found || found.group.tabs.length < 2) return layout;
  const next = clone(layout);
  const group = byId(next, found.group.id);
  group.tabs = [tab];
  group.active = 0;
  return done(layout, next);
}

export function closeGroup(layout, gid) {
  if (!byId(layout, gid) || groups(layout).length < 2) return layout;
  const next = clone(layout);
  const group = byId(next, gid);
  group.tabs = [];
  group.active = 0;
  return done(layout, settle(next, [gid]));
}

export function move(layout, tab, at = {}) {
  const found = find(layout, tab);
  if (!found || !byId(layout, at.group)) return layout;
  const next = clone(layout);
  const from = byId(next, found.group.id), to = byId(next, at.group);
  take(from, found.index);
  const index = Number.isInteger(at.index) ? Math.max(0, Math.min(at.index, to.tabs.length)) : to.tabs.length;
  to.tabs.splice(index, 0, tab);
  to.active = index;
  look(next, to.id);
  return done(layout, settle(next, from.tabs.length ? [] : [from.id]));
}

const SIDES = { left: ["row", 0], right: ["row", 1], top: ["col", 0], bottom: ["col", 1] };

// A new group beside `gid` holding `tab` (taken from where it was; a tab not in the layout yet is new).
export function split(layout, tab, gid, side) {
  const way = SIDES[side];
  const target = byId(layout, gid);
  if (!way || !target || !isTab(tab) || groups(layout).length >= MAX_GROUPS) return layout;
  const found = find(layout, tab);
  if (found && found.group.id === gid && target.tabs.length === 1) return layout;
  if (!found && full(groups(layout), tab)) return layout;
  const [dir, after] = way;
  const next = clone(layout);
  let emptied = [];
  if (found) {
    const from = byId(next, found.group.id);
    take(from, found.index);
    if (!from.tabs.length) emptied = [from.id];
  }
  const fresh = { t: "g", id: `g${next.seq}`, tabs: [tab], active: 0 };
  next.seq += 1;
  const place = (node, parent, i) => {
    if (node.t === "s") return node.kids.some((k, j) => place(k, node, j));
    if (node.id !== gid) return false;
    if (parent && parent.dir === dir) {
      const size = parent.sizes[i];
      parent.kids.splice(i + after, 0, fresh);
      parent.sizes.splice(i, 1, size / 2, size / 2);
      parent.sizes = fixSizes(parent.sizes, parent.kids.length);
      return true;
    }
    const pair = { t: "s", dir, kids: after ? [node, fresh] : [fresh, node], sizes: [500, 500] };
    if (parent) parent.kids[i] = pair; else next.root = pair;
    return true;
  };
  place(next.root, null, 0);
  look(next, fresh.id);
  const out = settle(next, emptied);
  return depthOf(out.root) > MAX_DEPTH ? layout : done(layout, out);
}

// `new` becomes its cid; a note renamed or navigated in place.
export function replace(layout, from, to) {
  const found = find(layout, from);
  if (!found || from === to || !isTab(to)) return layout;
  if (find(layout, to)) return activate(close(layout, from), to);
  if (kindOf(from) !== kindOf(to) && full(groups(layout), to)) return layout;
  const next = clone(layout);
  byId(next, found.group.id).tabs[found.index] = to;
  return next;
}

// --- sizes and arrangements -----------------------------------------------------------------------

const splitAt = (node, path) => {
  let at = node;
  for (const i of Array.isArray(path) ? path : []) at = at?.t === "s" ? at.kids[i] : null;
  return at?.t === "s" ? at : null;
};

// The seam between kids[index] and kids[index + 1] of the split at `path`; `delta` in permille of that split.
export function resize(layout, path, index, delta) {
  if (!splitAt(layout.root, path) || !Number.isFinite(delta)) return layout;
  const next = clone(layout);
  const node = splitAt(next.root, path);
  if (!Number.isInteger(index) || index < 0 || index >= node.kids.length - 1) return layout;
  const a = node.sizes[index], b = node.sizes[index + 1];
  const by = Math.max(MIN_SIZE - a, Math.min(Math.round(delta), b - MIN_SIZE));
  node.sizes[index] = a + by;
  node.sizes[index + 1] = b - by;
  return done(layout, next);
}

export function equalize(layout, path) {
  if (!splitAt(layout.root, path)) return layout;
  const next = clone(layout);
  const node = splitAt(next.root, path);
  node.sizes = fixSizes([], node.kids.length);
  return done(layout, next);
}

export function toggleMax(layout, gid) {
  if (!byId(layout, gid) || groups(layout).length < 2) return layout;
  const next = clone(layout);
  if (next.max === gid) next.max = null;
  else { next.max = gid; next.focus = gid; }
  return next;
}

const SLOTS = { 1: 1, 2: 2, 3: 3, grid: 4 };

export function preset(layout, name) {
  const want = SLOTS[name];
  if (!want) return layout;
  const old = groups(layout).map((g) => ({ ...g, tabs: [...g.tabs] }));
  let seq = layout.seq;
  const at = old.findIndex((g) => g.id === layout.focus);
  const slots = old.slice(0, want);
  if (old.length > want) {
    const last = slots[want - 1];
    const rest = old.slice(want);
    const active = at >= want ? old[at].tabs[old[at].active] : last.tabs[last.active];
    last.tabs.push(...rest.flatMap((g) => g.tabs));
    last.active = last.tabs.indexOf(active);
  }
  const focusId = slots[Math.max(0, Math.min(at, slots.length - 1))].id;
  while (slots.length < want) {
    const giver = slots.reduce((a, b) => (b.tabs.length > a.tabs.length ? b : a));
    let tab = null;
    if (giver.tabs.length > 1) {
      const i = giver.active === giver.tabs.length - 1 ? giver.tabs.length - 2 : giver.tabs.length - 1;
      tab = giver.tabs[i];
      take(giver, i);
    } else if (!slots.some((g) => g.tabs.includes("new")) && !full(slots, "new")) {
      tab = "new";
    }
    if (!tab) break;
    slots.push({ t: "g", id: `g${seq}`, tabs: [tab], active: 0 });
    seq += 1;
  }
  const row = (kids) => (kids.length === 1 ? kids[0] : { t: "s", dir: "row", kids, sizes: fixSizes([], kids.length) });
  let root;
  if (name !== "grid" || slots.length < 3) root = row(slots);
  else root = { t: "s", dir: "col", kids: [row(slots.slice(0, 2)), row(slots.slice(2))], sizes: [500, 500] };
  return done(layout, { root, focus: focusId, max: null, seq });
}

// --- geometry -------------------------------------------------------------------------------------

// Where each kid of a split starts along it, in permille of the root.
const cuts = (start, span, sizes) => {
  const out = [start];
  let sum = 0;
  for (const size of sizes) { sum += size; out.push(start + Math.round((span * sum) / 1000)); }
  return out;
};

function geometry(node, box, path, rects, seams) {
  if (node.t === "g") { rects.push({ id: node.id, ...box }); return; }
  const row = node.dir === "row";
  const edges = cuts(row ? box.x : box.y, row ? box.w : box.h, node.sizes);
  node.kids.forEach((kid, i) => {
    const size = edges[i + 1] - edges[i];
    geometry(kid, row ? { x: edges[i], y: box.y, w: size, h: box.h } : { x: box.x, y: edges[i], w: box.w, h: size }, [...path, i], rects, seams);
    if (i < node.kids.length - 1) {
      seams.push({ path, index: i, dir: node.dir, x: row ? edges[i + 1] : box.x, y: row ? box.y : edges[i + 1],
        len: row ? box.h : box.w, span: row ? box.w : box.h,
        now: node.sizes[i], min: MIN_SIZE, max: node.sizes[i] + node.sizes[i + 1] - MIN_SIZE });
    }
  });
}

const shape = (layout) => {
  const rects = [], seams = [];
  geometry(layout.root, { x: 0, y: 0, w: 1000, h: 1000 }, [], rects, seams);
  return { rects, seams };
};

export function rects(layout) {
  return layout.max ? [{ id: layout.max, x: 0, y: 0, w: 1000, h: 1000 }] : shape(layout).rects;
}

// `now`, `min`, `max`: permille of the split (the first side of the seam); `span`: the split's length in permille of the root.
export function seams(layout) {
  return layout.max ? [] : shape(layout).seams;
}

export function zoneAt(w, h, px, py) {
  const band = (side) => Math.max(32, Math.min(120, side * 0.25));
  const near = [["left", px, band(w)], ["right", w - px, band(w)], ["top", py, band(h)], ["bottom", h - py, band(h)]]
    .filter(([, d, b]) => d <= b).sort((a, b) => a[1] / a[2] - b[1] / b[2]);
  return near.length ? near[0][0] : "center";
}

// --- storing --------------------------------------------------------------------------------------

function utf8(text) {
  let n = 0;
  for (const c of text) {
    const code = c.codePointAt(0);
    n += code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
  }
  return n;
}

const encode = (layout) => {
  const all = groups(layout);
  const node = (n) => (n.t === "g" ? [n.tabs, n.active] : [n.dir === "row" ? "r" : "c", n.sizes, ...n.kids.map(node)]);
  return { v: 1, f: all.findIndex((g) => g.id === layout.focus), m: all.findIndex((g) => g.id === layout.max), r: node(layout.root) };
};

// The stored value, or null for a plain layout (the `tabs` preference alone restores it).
export function serialize(layout) {
  let current = layout;
  for (const group of groups(layout)) {
    for (const tab of group.tabs) if (kindOf(tab) === "note" && tab.length > LONG_NOTE) current = close(current, tab);
  }
  while (!isPlain(current)) {
    const value = encode(current);
    if (utf8(JSON.stringify(value)) <= BUDGET) return value;
    const holders = groups(current).filter((g) => g.tabs.some((t) => kindOf(t) === "note"));
    if (!holders.length) return null;  // one group of chats: nothing to say
    const fullest = holders.reduce((a, b) => (b.tabs.length > a.tabs.length ? b : a));
    const note = [...fullest.tabs].reverse().find((t) => kindOf(t) === "note");
    const less = close(current, note);
    if (less === current) return null;
    current = less;
  }
  return null;
}

// The stored form as a layout-shaped value (not yet checked).
function expand(value) {
  if (!isObject(value) || value.v !== 1) return value;
  let n = 0, budget = 500;
  const node = (r, depth) => {
    if (!Array.isArray(r) || depth > 16 || (budget -= 1) < 0) return null;
    if (r[0] === "r" || r[0] === "c") {
      return { t: "s", dir: r[0] === "r" ? "row" : "col", sizes: r[1], kids: r.slice(2, 66).map((k) => node(k, depth + 1)) };
    }
    n += 1;
    return { t: "g", id: `g${n}`, tabs: r[0], active: r[1] };
  };
  const root = node(value.r, 0);
  return { root, focus: `g${Number.isInteger(value.f) ? value.f + 1 : 1}`,
    max: Number.isInteger(value.m) && value.m >= 0 ? `g${value.m + 1}` : null };
}

export const parse = (value, chatIds) => normalize(expand(value), chatIds);

// --- checking -------------------------------------------------------------------------------------

// The first broken invariant of §1.2, or null.
export function check(layout) {
  if (!isObject(layout) || !isObject(layout.root)) return "no root";
  const all = [];
  let broken = null;
  const visit = (node, dir, depth) => {
    if (broken) return;
    if (node.t === "g") { all.push(node); return; }
    if (node.t !== "s" || (node.dir !== "row" && node.dir !== "col") || !Array.isArray(node.kids)) broken = "I1 not a node";
    else if (node.kids.length < 2) broken = "I1 a split with one kid";
    else if (node.dir === dir) broken = "I1 not flattened";
    else if (depth >= MAX_DEPTH) broken = "I1 too deep";
    else if (node.sizes?.length !== node.kids.length || node.sizes.some((s) => !Number.isInteger(s) || s < MIN_SIZE)
      || node.sizes.reduce((a, b) => a + b, 0) !== 1000) broken = "I2 sizes";
    else node.kids.forEach((kid) => visit(kid, node.dir, depth + 1));
  };
  visit(layout.root, null, 0);
  if (broken) return broken;
  if (all.length < 1 || all.length > MAX_GROUPS) return "I3 group count";
  if (new Set(all.map((g) => g.id)).size !== all.length) return "I3 ids";
  if (all.some((g) => !g.tabs.length || !Number.isInteger(g.active) || g.active < 0 || g.active >= g.tabs.length)) return "I3 tabs";
  const tabs = all.flatMap((g) => g.tabs);
  if (tabs.some((t) => !isTab(t))) return "I4 bad tab";
  if (new Set(tabs).size !== tabs.length) return "I4 twice";
  if (count(all, "chat") > MAX_CHATS || count(all, "note") > MAX_NOTES) return "I4 too many";
  if (!all.some((g) => g.id === layout.focus)) return "I5 focus";
  if (layout.max !== null && !all.some((g) => g.id === layout.max)) return "I5 max";
  return null;
}
