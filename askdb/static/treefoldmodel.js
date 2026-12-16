// The state model of a folding tree (no DOM, so that it runs and is tested without a browser).
// A tree is a list of nodes { id, parent, folder } in display order. What a person closed is kept as a
// set of COLLAPSED folder ids: a folder that is not in it is open, so a new folder starts open and the
// saved list stays small.

export const LIMIT = 40;  // rows: a tree with more than this opens its top level only

export function buildModel(nodes) {
  const ids = [], parent = new Map(), folder = new Set(), kids = new Map(), level = new Map();
  const known = new Set(nodes.map((n) => n.id));
  for (const n of nodes) {
    ids.push(n.id);
    const up = n.parent !== null && n.parent !== undefined && n.parent !== n.id && known.has(n.parent) ? n.parent : null;
    parent.set(n.id, up);
    if (n.folder) folder.add(n.id);
    if (!kids.has(up)) kids.set(up, []);
    kids.get(up).push(n.id);
  }
  const depth = (id) => {
    let d = 1;
    const seen = new Set([id]);
    for (let at = parent.get(id); at !== null && at !== undefined; at = parent.get(at)) {
      if (seen.has(at)) break;  // a loop in the data: stop, never hang
      seen.add(at);
      d += 1;
    }
    return d;
  };
  for (const id of ids) level.set(id, depth(id));
  return { ids, parent, folder, kids, level };
}

// The folders above `id`, nearest first.
export function ancestors(model, id) {
  const out = [];
  const seen = new Set([id]);
  for (let at = model.parent.get(id); at !== null && at !== undefined && !seen.has(at); at = model.parent.get(at)) {
    out.push(at);
    seen.add(at);
  }
  return out;
}

// Everything below `id` (folders and items), in display order.
export function below(model, id) {
  const out = [];
  const walk = (at) => {
    for (const kid of model.kids.get(at) || []) {
      out.push(kid);
      if (model.folder.has(kid)) walk(kid);
    }
  };
  walk(id);
  return out;
}

// Items (not folders) inside each folder, nested ones included.
export function counts(model) {
  const out = new Map();
  for (const id of model.ids) {
    if (model.folder.has(id)) continue;
    for (const up of ancestors(model, id)) out.set(up, (out.get(up) || 0) + 1);
  }
  for (const id of model.folder) if (!out.has(id)) out.set(id, 0);
  return out;
}

// --- the rules ----------------------------------------------------------------------------------

// A new tree: all open when it is small, else the top level open and what is deeper closed.
export function defaultCollapsed(model, limit = LIMIT) {
  if (model.ids.length <= limit) return new Set();
  return new Set([...model.folder].filter((id) => model.level.get(id) >= 2));
}

export function withCollapsed(collapsed, id, value) {
  if (collapsed.has(id) === value) return collapsed;
  const next = new Set(collapsed);
  if (value) next.add(id); else next.delete(id);
  return next;
}

export const toggled = (collapsed, id) => withCollapsed(collapsed, id, !collapsed.has(id));
export const expandAll = () => new Set();
export const collapseAll = (model) => new Set(model.folder);

// Folders at level n and deeper are closed: n = 1 shows the top rows only, n = 2 one level more.
export const showLevels = (model, n) => new Set([...model.folder].filter((id) => model.level.get(id) >= n));

// Opens (value false) or closes (true) `id` and every folder under it.
export function branch(collapsed, model, id, value) {
  const next = new Set(collapsed);
  for (const at of [id, ...below(model, id)]) {
    if (!model.folder.has(at)) continue;
    if (value) next.add(at); else next.delete(at);
  }
  return next;
}

// Everything is closed except the way to `id` (and `id` itself when it is a folder).
export function onlyPath(model, id) {
  const open = new Set(ancestors(model, id));
  if (model.folder.has(id)) open.add(id);
  return new Set([...model.folder].filter((f) => !open.has(f)));
}

// The folders above `id` are opened. Returns { collapsed, changed }.
export function revealPath(collapsed, model, id) {
  const hidden = ancestors(model, id).filter((f) => collapsed.has(f));
  if (!hidden.length) return { collapsed, changed: false };
  const next = new Set(collapsed);
  for (const f of hidden) next.delete(f);
  return { collapsed: next, changed: true };
}

// Folders that are gone are forgotten.
export function prune(collapsed, model) {
  const next = new Set([...collapsed].filter((id) => model.folder.has(id)));
  return next.size === collapsed.size ? collapsed : next;
}

// While a filter has hits, the folders above them open. The saved set is not touched, so clearing the
// filter brings the earlier state back by itself. `hits` are ids; a folder that is a hit opens too.
export function filtered(collapsed, model, hits) {
  if (!hits || !hits.size) return collapsed;
  const next = new Set(collapsed);
  for (const id of hits) {
    for (const up of ancestors(model, id)) next.delete(up);
  }
  return next;
}

// Rows that are shown: no folder above them is closed.
export function visible(model, collapsed) {
  const out = [];
  const walk = (at) => {
    for (const id of model.kids.get(at) || []) {
      out.push(id);
      if (model.folder.has(id) && !collapsed.has(id)) walk(id);
    }
  };
  walk(null);
  return out;
}

// The closed folders that have a flagged row inside (the dot of a closed folder).
export function flagged(model, collapsed, ids) {
  const out = new Set();
  for (const id of ids) {
    const up = ancestors(model, id);
    for (let i = up.length - 1; i >= 0; i -= 1) {
      if (collapsed.has(up[i])) { out.add(up[i]); break; }  // only the outermost closed one shows it
    }
  }
  return out;
}

// A folder renamed or moved: its id, and the ids under it, change by their start (path-like ids).
export function remap(collapsed, from, to, sep = "/") {
  if (from === to) return collapsed;
  const next = new Set();
  for (const id of collapsed) {
    if (id === from) next.add(to);
    else if (id.startsWith(from + sep)) next.add(to + id.slice(from.length));
    else next.add(id);
  }
  return next;
}

// How much there is to do (for the disabled state of the buttons).
export function reach(model, collapsed) {
  const folders = model.folder.size;
  let closed = 0;
  for (const id of collapsed) if (model.folder.has(id)) closed += 1;
  return { folders, closed, open: folders - closed };
}

// --- saving -------------------------------------------------------------------------------------

export const CAP = 100;  // ids kept for one tree: the browser's storage is small

// { c: [closed ids] } or, when that is longer, { e: [open ids] } (an unknown folder is then closed).
export function encode(collapsed, model, cap = CAP) {
  const c = [...collapsed].filter((id) => model.folder.has(id));
  const e = [...model.folder].filter((id) => !collapsed.has(id));
  return e.length < c.length ? { e: e.slice(0, cap) } : { c: c.slice(0, cap) };
}

// The saved value as a set of closed ids, or null when nothing was saved (the default rule applies).
export function decode(saved, model) {
  if (Array.isArray(saved)) return new Set(saved.filter((id) => typeof id === "string"));  // plain list of closed ids
  if (!saved || typeof saved !== "object") return null;
  if (Array.isArray(saved.c)) return new Set(saved.c.filter((id) => typeof id === "string" && model.folder.has(id)));
  if (Array.isArray(saved.e)) {
    const open = new Set(saved.e.filter((id) => typeof id === "string"));
    return new Set([...model.folder].filter((id) => !open.has(id)));
  }
  return null;
}

// What a person's earlier setting (a list of OPEN folders) means: every other folder is closed.
// An empty list was the old default, not a choice: it gives null.
export function fromOpen(open, model) {
  if (!Array.isArray(open) || !open.length) return null;
  const set = new Set(open.filter((id) => typeof id === "string"));
  return new Set([...model.folder].filter((id) => !set.has(id)));
}

// --- the drag of an item over a closed folder (spring-loaded) --------------------------------

export const SPRING_MS = 600;

// `clock` is { setTimeout, clearTimeout } (a fake one in tests). `open(id)` opens the folder.
export class Spring {
  constructor(open, clock = globalThis, ms = SPRING_MS) {
    this.open = open;
    this.clock = clock;
    this.ms = ms;
    this.over = null;
    this.timer = null;
    this.opened = [];  // opened by this drag, in order
  }

  // The pointer is over `id` (a closed folder), or over nothing/an open one (null).
  enter(id) {
    if (id === this.over) return;
    this.cancel();
    this.over = id;
    if (id === null || id === undefined) return;
    this.timer = this.clock.setTimeout(() => {
      this.timer = null;
      this.opened.push(id);
      this.open(id);
    }, this.ms);
  }

  cancel() {
    if (this.timer !== null) this.clock.clearTimeout(this.timer);
    this.timer = null;
    this.over = null;
  }

  // The drag ended. `target` is the folder the item was dropped into (or null: dropped nowhere).
  // Returns the folders to close again: the ones this drag opened, except the way to the drop.
  finish(target, model) {
    this.cancel();
    const keep = new Set(target !== null && target !== undefined ? [target, ...ancestors(model, target)] : []);
    const back = this.opened.filter((id) => !keep.has(id));
    this.opened = [];
    return back;
  }
}

// --- the keyboard -------------------------------------------------------------------------------

// The table of the keys of a tree (WAI-ARIA tree pattern). `ctx`: { folder, open, hasKids, hasParent }.
// Returns the name of the action, or null when the key is not a fold key.
export function keyAction(e, ctx = {}) {
  const { key, code } = e;
  const mod = e.ctrlKey || e.metaKey;
  if (e.altKey && e.shiftKey && !mod) {
    if (key === "ArrowDown") return "expandAll";
    if (key === "ArrowUp") return "collapseAll";
  }
  if (e.altKey && !e.shiftKey && !mod) {
    if (code === "Digit0") return "locate";
    if (code === "Digit1") return "level1";
    if (code === "Digit2") return "level2";
    if (code === "Digit3") return "level3";
  }
  if (e.altKey || mod) return null;
  if (key === "*") return "expandSiblings";
  if (key === "ArrowRight") {
    if (!ctx.folder) return null;
    if (!ctx.open) return "expand";
    return ctx.hasKids ? "firstChild" : null;
  }
  if (key === "ArrowLeft") {
    if (ctx.folder && ctx.open) return "collapse";
    return ctx.hasParent ? "parent" : null;
  }
  if ((key === "Enter" || key === " ") && ctx.folder && ctx.enterToggles) return "toggle";
  return null;
}

// --- type-ahead ---------------------------------------------------------------------------------

// Letters typed within `gap` ms make one prefix. `now()` is a clock (a fake one in tests).
export class TypeAhead {
  constructor(now = () => Date.now(), gap = 700) {
    this.now = now;
    this.gap = gap;
    this.text = "";
    this.at = -Infinity;
  }

  // Returns the index in `names` to go to, or -1. `from` is the current row.
  press(char, names, from) {
    const t = this.now();
    this.text = t - this.at > this.gap ? char : this.text + char;
    this.at = t;
    const prefix = this.text.toLocaleLowerCase();
    const same = [...prefix].every((c) => c === prefix[0]);
    const key = same ? prefix[0] : prefix;
    const start = same ? from + 1 : from;  // one letter typed again goes on; several letters start where the row is
    for (let k = 0; k < names.length; k += 1) {
      const at = (start + k + names.length) % names.length;
      if (names[at].toLocaleLowerCase().startsWith(key)) return at;
    }
    return -1;
  }
}
