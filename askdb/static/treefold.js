// Fold and unfold for every tree in a side panel (the chats, the notes, the categories, and any tree
// that adopts it). One module owns what was closed, keeps it per project and per tree, draws the
// chevron buttons, the tree's control bar and the keyboard, and tells the tree when to paint again.
//
//   const fold = attach(treeElement, {
//     key: "chat",                                  // the tree's name (the project is added to it)
//     project: () => app.state.id,
//     prefs: { get: app.pref, set: app.setPref },   // the same preference store as the other panel settings
//     nodes: () => [{ id, parent, folder }] | null,  // every node in display order; null: not loaded yet
//     rowSelector: ".ex-row", getId: (row) => id, getLevel: (row) => 1, isFolder: (row) => true,
//     chevron: ".ex-chev", label: ".ex-title",       // parts of a row
//     active: () => id, attention: () => [ids],      // the open item; items that want a look (unread, running)
//     onChange: (change) => paint(),                 // something folded or unfolded: draw the rows again
//                                                    // (`change` is { id, open } for one folder, else null)
//   });
//   fold.sync() at the start of a paint, fold.isOpen(id) while drawing, fold.refresh() at its end.
import { h, icon, iconButton, openMenu } from "./ui.js";
import * as M from "./treefoldmodel.js";

export { M as model };

const ANIMATE_MAX = 80;  // rows that fade in or out; more than this appears at once
const MS = 120;
const BIG = 400;  // rows from which the browser skips the layout of rows that are out of sight
const NARROW = 150;  // px the bar needs to show its four buttons (else one ⋯ button)
const FINE = { get reduced() { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } };

let sprite = false;
function ensureSprite() {
  if (sprite) return;
  sprite = true;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "tf-sprite");
  svg.setAttribute("width", "0");
  svg.setAttribute("height", "0");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const symbol = document.createElementNS(NS, "symbol");
  symbol.setAttribute("id", "i-tf-locate");
  symbol.setAttribute("viewBox", "0 0 24 24");
  const circle = document.createElementNS(NS, "circle");
  circle.setAttribute("cx", "12");
  circle.setAttribute("cy", "12");
  circle.setAttribute("r", "3.500");
  const path = document.createElementNS(NS, "path");
  path.setAttribute("d", "M12 3v3.500M12 17.500V21M3 12h3.500M17.500 12H21");
  symbol.append(circle, path);
  svg.append(symbol);
  document.body.append(svg);
}

export const SHORTCUT = {
  expandAll: "Alt+Shift+↓", collapseAll: "Alt+Shift+↑", locate: "Alt+0", level1: "Alt+1", level2: "Alt+2", level3: "Alt+3",
};

export function attach(treeEl, o) {
  const prefs = o.prefs;
  const st = { project: undefined, c: null, model: null, stamp: undefined, filter: null, eff: null, loaded: false };
  let pending = null;  // { id, flash, until }: a row to scroll to once it is drawn
  let before = null;  // ids of the rows before an unfolding, to fade the new ones in
  let outTimer = null;
  let barEl = null;
  const parts = {};
  const ahead = new M.TypeAhead();
  const spring = new M.Spring((id) => setOne(id, true));

  const rowsOf = () => [...treeEl.querySelectorAll(o.rowSelector)];
  const rowFor = (id) => rowsOf().find((row) => o.getId(row) === id) || null;
  const nameOf = (row) => (o.label ? row.querySelector(o.label)?.textContent : row.textContent) || "";

  // --- the state --------------------------------------------------------------------------------

  const mapOf = () => {
    const value = prefs.get("treefold");
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  };

  function save() {
    if (!st.model) return;
    prefs.set("treefold", { ...mapOf(), [o.key]: M.encode(st.c, st.model) });
  }

  // Reads the nodes once for a paint (and again when `stamp` says the tree changed), loads what was
  // saved the first time, forgets folders that are gone.
  function sync() {
    const project = o.project();
    if (project !== st.project) Object.assign(st, { project, c: null, model: null, stamp: undefined, filter: null, eff: null, loaded: false });
    const stamp = o.stamp?.();
    if (st.model && stamp !== undefined && stamp === st.stamp) return st.model;
    const nodes = o.nodes();
    if (!nodes) return st.model;
    st.stamp = stamp;
    st.model = M.buildModel(nodes);
    if (!st.model.ids.length) { st.c ||= new Set(); st.eff = null; return st.model; }
    if (!st.loaded) {
      const saved = M.decode(mapOf()[o.key], st.model);
      const legacy = saved ? null : M.fromOpen(o.legacyOpen?.(), st.model);
      st.c = saved || legacy || M.defaultCollapsed(st.model);
      st.loaded = true;
      if (!saved) save();
    } else {
      const next = M.prune(st.c, st.model);
      if (next !== st.c) { st.c = next; save(); }
    }
    st.eff = null;
    return st.model;
  }

  const collapsed = () => {
    if (!st.model) sync();
    if (!st.c) return new Set();
    if (!st.filter) return st.c;
    return (st.eff ||= M.filtered(st.c, st.model, st.filter));
  };

  const isOpen = (id) => !collapsed().has(id);
  const folders = () => st.model?.folder.size || 0;

  // --- changing it ------------------------------------------------------------------------------

  function afterRows(ids) {
    // Rows that were not there before the unfolding fade in.
    if (!ids) return;
    const fresh = rowsOf().filter((row) => !ids.has(o.getId(row)));
    if (!fresh.length || fresh.length > ANIMATE_MAX || FINE.reduced) return;
    for (const row of fresh) row.classList.add("tf-in");
    setTimeout(() => { for (const row of fresh) row.classList.remove("tf-in"); }, MS + 40);
  }

  function below(row) {
    const level = o.getLevel(row);
    const list = [];
    for (let at = row.nextElementSibling; at; at = at.nextElementSibling) {
      if (!at.matches(o.rowSelector)) continue;
      if (o.getLevel(at) <= level) break;
      list.push(at);
    }
    return list;
  }

  // `next` is the new set. `animate`: the id of the one folder whose rows fade out or in.
  function commit(next, animate = null, { quiet = false } = {}) {
    sync();
    if (next === st.c || !st.model) return;
    const closing = animate !== null && next.has(animate) && !st.c.has(animate);
    const opening = animate !== null && !next.has(animate) && st.c.has(animate);
    st.c = next;
    st.eff = null;
    save();
    if (quiet) return;
    clearTimeout(outTimer);
    const row = animate !== null ? rowFor(animate) : null;
    if (row) {
      row.setAttribute("aria-expanded", String(opening));
      row.querySelector(".tf-chev")?.setAttribute("aria-expanded", String(opening));
    }
    const go = () => {
      outTimer = null;
      before = opening ? new Set(rowsOf().map(o.getId)) : null;
      const kept = before;
      o.onChange(animate !== null ? { id: animate, open: opening } : null);  // one folder: a tree may change only its rows
      refresh();
      afterRows(kept);
    };
    const going = closing && row && !FINE.reduced ? below(row) : [];
    if (going.length && going.length <= ANIMATE_MAX) {
      for (const r of going) r.classList.add("tf-out");
      outTimer = setTimeout(go, MS);
    } else {
      go();
    }
  }

  function setOne(id, open) {
    sync();
    if (!st.model?.folder.has(id) || st.c.has(id) === !open) return;
    commit(M.withCollapsed(st.c, id, !open), id);
  }

  const toggle = (id, { deep = false } = {}) => {
    sync();
    if (!st.model?.folder.has(id)) return;
    if (deep) {
      // Shift: the folder and everything under it, to the other state than the folder has now.
      commit(M.branch(st.c, st.model, id, !st.c.has(id)));
      return;
    }
    commit(M.toggled(st.c, id), id);
  };

  const all = (fn) => { sync(); if (st.model) commit(fn(st.model)); };
  const expandAll = () => all(() => M.expandAll());
  const collapseAll = () => all((m) => M.collapseAll(m));
  const levels = (n) => all((m) => M.showLevels(m, n));
  const locate = () => {
    const id = o.active?.();
    if (id === null || id === undefined) return;
    all((m) => (m.parent.has(id) ? M.onlyPath(m, id) : st.c));
    reveal(id, { quiet: false });
  };
  const branchOf = (id, open) => { sync(); if (st.model) commit(M.branch(st.c, st.model, id, !open)); };

  function expandSiblings(id) {
    sync();
    const m = st.model;
    if (!m) return;
    const up = m.parent.get(id) ?? null;
    let next = st.c;
    for (const sib of m.kids.get(up) || []) if (m.folder.has(sib)) next = M.withCollapsed(next, sib, false);
    commit(next);
  }

  // Opens the folders above `id`. `quiet`: only the state (the caller paints next).
  function reveal(id, { quiet = false, flash = true, scroll = true } = {}) {
    sync();
    if (!st.model) return false;
    const { collapsed: next, changed } = M.revealPath(st.c, st.model, id);
    if (scroll) pending = { id, flash: flash && changed, until: Date.now() + 3000 };
    if (changed) commit(next, null, { quiet });
    else if (!quiet && scroll) refresh();
    return changed;
  }

  // The folder `id` itself and the ones above it are opened (an item was put into it).
  function open(id, opts = {}) {
    sync();
    if (!st.model?.folder.has(id)) return false;
    const next = M.revealPath(M.withCollapsed(st.c, id, false), st.model, id).collapsed;
    if (next === st.c) return false;
    commit(next, null, opts);
    return true;
  }

  const remap = (from, to) => { sync(); if (st.c) { st.c = M.remap(st.c, from, to); st.eff = null; save(); } };
  const setFilter = (hits) => { st.filter = hits && hits.size ? hits : null; st.eff = null; };

  // --- the controls -----------------------------------------------------------------------------

  const tip = (label, name) => (SHORTCUT[name] ? `${label} (${SHORTCUT[name]})` : label);

  function menuItems(id) {
    sync();
    const m = st.model;
    if (!m?.folder.has(id)) return [];
    const under = M.below(m, id).filter((x) => m.folder.has(x));
    const some = (want) => [id, ...under].some((x) => st.c.has(x) === want);
    return [
      { label: "이 폴더 아래 모두 펴기", icon: "expand-right", disabled: !some(true), onSelect: () => branchOf(id, true) },
      { label: "이 폴더 아래 모두 접기", icon: "collapse", disabled: !some(false), onSelect: () => branchOf(id, false) },
    ];
  }

  const levelItems = () => [
    { label: "1단계만 보기", hint: SHORTCUT.level1, onSelect: () => levels(1) },
    { label: "2단계까지 보기", hint: SHORTCUT.level2, onSelect: () => levels(2) },
    { label: "3단계까지 보기", hint: SHORTCUT.level3, onSelect: () => levels(3) },
  ];

  function bar() {
    if (barEl) return barEl;
    ensureSprite();
    const act = (glyph, label, name, onclick) => {
      const button = iconButton(glyph, label, onclick, { tip: tip(label, name), cls: "small tf-act" });
      button.dataset.tf = name;
      return button;
    };
    parts.expand = act("expand-right", "모두 펴기", "expandAll", expandAll);
    parts.collapse = act("collapse", "모두 접기", "collapseAll", collapseAll);
    parts.locate = act("tf-locate", "현재 위치만 펴기", "locate", locate);
    parts.levels = act("list", "단계별로 보기", "levels", () => openMenu(parts.levels, levelItems()));
    parts.levels.setAttribute("aria-haspopup", "menu");
    parts.more = iconButton("more", "폴더 펴기와 접기 더 보기", () => openMenu(parts.more, [
      { label: "모두 펴기", icon: "expand-right", hint: SHORTCUT.expandAll, disabled: parts.expand.disabled, onSelect: expandAll },
      { label: "모두 접기", icon: "collapse", hint: SHORTCUT.collapseAll, disabled: parts.collapse.disabled, onSelect: collapseAll },
      { label: "현재 위치만 펴기", icon: "tf-locate", hint: SHORTCUT.locate, disabled: parts.locate.disabled, onSelect: locate },
      "sep", ...levelItems(),
    ]), { tip: "폴더 펴기와 접기", cls: "small tf-over" });
    parts.more.setAttribute("aria-haspopup", "menu");
    barEl = h("div", { class: "tf-bar", role: "group", "aria-label": "폴더 펴기와 접기", hidden: true },
      parts.expand, parts.collapse, parts.locate, parts.levels, parts.more);
    if (typeof ResizeObserver === "function") {
      // Too narrow for the four buttons: they become one ⋯ button (and come back with room to spare).
      const watch = new ResizeObserver(() => {
        const narrow = barEl.classList.contains("tf-narrow");
        if (!narrow && barEl.scrollWidth > barEl.clientWidth + 1) barEl.classList.add("tf-narrow");
        else if (narrow && barEl.clientWidth >= NARROW) barEl.classList.remove("tf-narrow");
      });
      watch.observe(barEl);
    }
    return barEl;
  }

  function paintBar() {
    if (!barEl) return;
    const m = st.model;
    const r = m ? M.reach(m, collapsed()) : { folders: 0, closed: 0, open: 0 };
    barEl.hidden = r.folders === 0;
    parts.expand.disabled = r.closed === 0;
    parts.collapse.disabled = r.open === 0;
    parts.locate.disabled = !(m && o.active?.() && m.parent.has(o.active()) && !!(M.ancestors(m, o.active()).length || m.folder.has(o.active())));
    parts.levels.disabled = r.folders === 0;
    parts.more.disabled = r.folders === 0;
  }

  // --- rows -------------------------------------------------------------------------------------

  // One delegated hover listener per tree. Reuse the row order already used for keyboard navigation.
  let hovering = null, under = [];
  function shade(row) {
    if (row === hovering) return;
    for (const child of under) child.classList.remove("tf-under");
    hovering = row;
    under = row ? below(row) : [];
    for (const child of under) child.classList.add("tf-under");
  }
  treeEl.addEventListener("pointerover", (event) => {
    if (event.pointerType === "touch") return;
    const row = event.target.closest(o.rowSelector);
    shade(row && o.isFolder(row) ? row : null);
  });
  treeEl.addEventListener("pointerleave", () => shade(null));

  function refresh() {
    if (!st.model) sync();
    const m = st.model;
    const c = collapsed();
    ensureSprite();
    if (!treeEl.id) treeEl.id = `tf-tree-${o.key}`;
    const active = o.active?.();
    const here = m && active !== null && active !== undefined ? M.flagged(m, c, [active]) : new Set();
    const attn = m ? M.flagged(m, c, o.attention?.() || []) : new Set();
    const list = rowsOf();
    treeEl.classList.toggle("tf-big", list.length > BIG);
    if (hovering && !treeEl.contains(hovering)) shade(null);
    const path = new Set(m && active != null ? M.ancestors(m, active) : []);
    const parents = [], last = new Map();
    const deep = list.some((row) => o.getLevel(row) >= 8);
    for (const row of list) {
      const level = o.getLevel(row);
      if (level > 1) last.set(parents[level - 2], row);
      if (Number.isInteger(level) && level > 0) {
        parents.length = level - 1;
        if (o.isFolder(row)) parents.push(row);
      }
      row.classList.toggle("tf-deep", deep);
      if (level >= 8) {
        const label = [...parents.filter((p) => p !== row), row].map(nameOf).join(" › ");
        if (row.title !== label) row.title = label;
      }
    }
    const ends = new Set(last.values());
    for (const row of list) {
      row.classList.toggle("tf-end", ends.has(row));
      if (!o.isFolder(row)) continue;
      row.classList.toggle("tf-path", path.has(o.getId(row)));
      const id = o.getId(row);
      const closed = c.has(id);
      const holder = row.querySelector(o.chevron);
      if (holder) {
        let button = holder.querySelector(":scope > .tf-chev");
        if (!button) {
          button = h("button", { type: "button", class: "tf-chev", tabindex: "-1", "aria-controls": treeEl.id }, icon("chev"));
          holder.replaceChildren(button);
        }
        const label = `폴더 접기/펴기: ${nameOf(row)}`;
        if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
        const value = String(!closed);
        if (button.getAttribute("aria-expanded") !== value) button.setAttribute("aria-expanded", value);
      }
      const wantHere = here.has(id), wantAttn = attn.has(id);
      let dots = row.querySelector(":scope > .tf-dots");
      if (wantHere || wantAttn) {
        if (!dots) {
          dots = h("span", { class: "tf-dots", "aria-hidden": "true" });
          (row.querySelector(o.label) || row.firstChild).after(dots);
        }
        const sig = `${wantHere}${wantAttn}`;
        if (dots.dataset.sig !== sig) {
          dots.dataset.sig = sig;
          dots.replaceChildren(...[wantAttn && h("span", { class: "tf-dot is-attn", title: "안에 확인할 항목이 있음" }),
            wantHere && h("span", { class: "tf-dot is-here", title: "열어 둔 항목이 안에 있음" })].filter(Boolean));
        }
        const base = (row.getAttribute("aria-label") || "").replace(/, (열어 둔 항목이 안에 있음|확인할 항목이 안에 있음)/g, "");
        const extra = [wantHere && "열어 둔 항목이 안에 있음", wantAttn && "확인할 항목이 안에 있음"].filter(Boolean).join(", ");
        row.setAttribute("aria-label", `${base}, ${extra}`);
      } else if (dots) {
        dots.remove();
      }
    }
    paintBar();
    if (pending) {
      if (Date.now() > pending.until) pending = null;
      else {
        const row = rowFor(pending.id);
        if (row && row.offsetParent !== null) {
          row.scrollIntoView({ block: "nearest" });
          if (pending.flash && !FINE.reduced) {
            row.classList.add("tf-flash");
            setTimeout(() => row.classList.remove("tf-flash"), 1300);
          }
          pending = null;
        }
      }
    }
  }

  // --- the keyboard and the pointer ---------------------------------------------------------------

  function focusRow(row) { row?.focus(); }

  function onKey(e) {
    if (e.isComposing || e.keyCode === 229 || e.target.closest?.("input, textarea, select")) return;
    const row = e.target.closest?.(o.rowSelector);
    if (!row || e.target.closest?.(".tf-chev")) return;
    sync();
    const m = st.model;
    if (!m) return;
    const id = o.getId(row);
    const folder = o.isFolder(row);
    const ctx = { folder, open: folder && isOpen(id), hasKids: (m.kids.get(id) || []).length > 0,
      hasParent: m.parent.get(id) !== null && m.parent.get(id) !== undefined, enterToggles: !!o.enterToggles };
    const action = M.keyAction(e, ctx);
    if (!action) {
      if (o.typeahead && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && e.key !== " " && e.key !== "*") {
        const list = rowsOf();
        const at = ahead.press(e.key, list.map(nameOf), list.indexOf(row));
        if (at >= 0) { focusRow(list[at]); e.preventDefault(); e.stopPropagation(); }
      }
      return;
    }
    const list = rowsOf();
    const i = list.indexOf(row);
    if (action === "expand") setOne(id, true);
    else if (action === "collapse") setOne(id, false);
    else if (action === "toggle") toggle(id);
    else if (action === "firstChild") focusRow(list[i + 1]);
    else if (action === "parent") focusRow(rowFor(m.parent.get(id)));
    else if (action === "expandSiblings") expandSiblings(id);
    else if (action === "expandAll") expandAll();
    else if (action === "collapseAll") collapseAll();
    else if (action === "locate") locate();
    else if (action === "level1") levels(1);
    else if (action === "level2") levels(2);
    else if (action === "level3") levels(3);
    else return;
    e.preventDefault();
    e.stopPropagation();  // the tree's own handler does not see a key that was a fold key
  }

  function onClick(e) {
    const button = e.target.closest?.(".tf-chev");
    if (!button) {
      // A double click (the second click of two): a row that one click does not fold folds now. The
      // browser's own dblclick is not sent when the tree was drawn again between the clicks.
      if (e.detail === 2 && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.target.closest?.("input, button")) {
        const at = e.target.closest?.(o.rowSelector) || document.elementFromPoint(e.clientX, e.clientY)?.closest?.(o.rowSelector);
        if (at && treeEl.contains(at) && o.isFolder(at) && !o.rowToggles?.(o.getId(at))) toggle(o.getId(at));
      }
      return;
    }
    const row = button.closest(o.rowSelector);
    if (!row) return;
    e.preventDefault();
    e.stopPropagation();
    row.focus({ preventScroll: true });
    toggle(o.getId(row), { deep: e.shiftKey });
  }

  treeEl.addEventListener("keydown", onKey, true);
  treeEl.addEventListener("click", onClick, true);

  return {
    sync, refresh, isOpen, toggle, open, reveal, remap, expandAll, collapseAll, levels, locate, bar, menuItems, setFilter,
    set: (id, openValue) => setOne(id, openValue),
    branch: branchOf,
    collapsedIds: () => [...collapsed()],
    hasFolders: () => folders() > 0,
    // The drag of an item over the tree: `dragOver(id)` for the folder under the pointer (null for none),
    // `dragEnd(target)` when the drag is over, with the folder it was dropped into.
    dragOver: (id) => spring.enter(id !== null && id !== undefined && st.model?.folder.has(id) && !isOpen(id) ? id : null),
    dragEnd: (target = null) => {
      sync();
      for (const id of spring.finish(target, st.model || M.buildModel([]))) setOne(id, false);
    },
    reset: () => Object.assign(st, { project: undefined, c: null, model: null, stamp: undefined, filter: null, eff: null, loaded: false }),
  };
}

export const TreeFold = { attach, ...M };
