// 대시보드의 칸 배치 (docs/design-dash-grid.md §5): the list of changes made in edit mode, the layout it means, and how a
// card is moved and resized (pointer, keyboard). A change is an op of the PATCH route; the page keeps the list, shows
// the cards as `layoutOf(page, list)` and saves the list in one or two requests. Nothing here touches the DOM except
// `place` (a card's four position properties) and `attach` (the drag and the keys), which call back for the rest.
import { KINDS, COLS, ROW, GAP, moveTo, resizeFrom, nudge, settle, sameItems } from "./dashlayout.js";

const KEEP_OUT = new Set(["op", "id", "tmp"]);
const FIELD_OPS = new Set(["text", "link", "image", "wiki", "diagram"]);

export const sizeOf = (card) => ({ w: card.w, h: card.h });
export const sizeWords = (rect) => {
  const w = Array.isArray(rect) ? rect[2] : rect.w, h = Array.isArray(rect) ? rect[3] : rect.h;
  return `너비 ${w}칸 · 높이 ${h}줄`;
};

// The kind of a card, for its sizes (dashlayout.KINDS): a result by its view, a slot by what it wants.
export function kindOf(card) {
  if (card.type === "query" || card.type === "snap") return KINDS[card.view] ? card.view : "table";
  if (card.type === "slot") return KINDS[card.want] ? card.want : "other";
  return KINDS[card.type] ? card.type : "other";
}

// The drag handles' floor and cap for a card of `kind` now `rect`: widened to the hard limits and to its present size.
export function limitsFor(kind, rect) {
  const k = KINDS[kind] || KINDS.other;
  return { minW: Math.max(2, Math.min(k.minW, rect[2])), maxW: Math.min(12, Math.max(k.maxW, rect[2])),
    minH: Math.max(2, Math.min(k.minH, rect[3])), maxH: Math.min(24, Math.max(k.maxH, rect[3])) };
}

// A card's place on the grid: four custom properties the stylesheet reads (never a style attribute), and two size classes.
export function place(el, rect) {
  const [x, y, w, h] = rect;
  el.style.setProperty("--gx", String(x + 1));
  el.style.setProperty("--gy", String(y + 1));
  el.style.setProperty("--gw", String(w));
  el.style.setProperty("--gh", String(h));
  el.classList.toggle("short", h <= 2);
  el.classList.toggle("low", h <= 4);
}

// --- the list ----------------------------------------------------------------------------------------------

let counter = 0;
export const tmpId = () => `n${Date.now().toString(36)}${(counter += 1)}`;

export const isTmp = (id) => typeof id === "string" && /^n[0-9a-z]+$/.test(id);

// `ops` with `op` added, folded into what is already there: a second size of one card replaces the first, a change to
// a card that is not made yet goes into its making, a card made and removed leaves nothing. A `layout` op is at most
// one and always last: a new one replaces it.
export function record(ops, op) {
  if (op.op === "layout") return [...ops.filter((o) => o.op !== "layout"), op];
  const layout = ops.find((o) => o.op === "layout");
  const out = recordOne(ops.filter((o) => o.op !== "layout"), op);
  return layout ? [...out, layout] : out;
}

function recordOne(list, op) {
  const out = list.slice();
  const made = op.id !== undefined && isTmp(op.id) ? out.findIndex((o) => o.tmp === op.id) : -1;
  if (op.op === "remove") {
    if (made >= 0) return out.filter((o) => o.tmp !== op.id && o.id !== op.id);
    return [...out.filter((o) => o.id !== op.id), op];
  }
  if (made >= 0) {  // into the making of the card
    const { id, op: kind, ...fields } = op;
    if (kind === "size" || kind === "card" || FIELD_OPS.has(kind)) out[made] = { ...out[made], ...fields };
    else if (kind === "app.version" && out[made].op === "app.new") out[made] = { ...out[made], asset: fields.asset };
    return out;
  }
  if (op.id !== undefined && op.op !== "fill") {
    const same = out.findIndex((o) => o.op === op.op && o.id === op.id);
    if (same >= 0) { out[same] = op; return out; }
  }
  out.push(op);
  return out;
}

const newCard = (op) => {
  const k = KINDS[op.op] || KINDS.other;
  const { op: kind, tmp, ...fields } = op;
  return { id: tmp, type: kind, w: k.w, h: k.h / 2, ...fields, fresh: true };
};

// The cards as they will be once `ops` are saved (the server's own cards stay as they are). `title` and `note`
// ops are not about cards. An `order` op of an old draft names the order; a card it does not name keeps its place at the
// end. A `size` op of an old draft changes the card's legacy size (layoutOf turns it into a layout). `layout` ops are
// not about cards.
export function simulate(cards, ops) {
  let work = cards.map((c) => ({ ...c }));
  let order = null;
  for (const op of ops) {
    const at = work.findIndex((c) => c.id === op.id);
    switch (op.op) {
      case "order": order = op.order; break;
      case "size": if (at >= 0) work[at] = { ...work[at], w: op.w ?? work[at].w, h: op.h ?? work[at].h }; break;
      case "remove": work = work.filter((c) => c.id !== op.id); break;
      case "card": if (at >= 0) work[at] = { ...work[at], title: op.title }; break;
      // A web app (dashapp.js): made from an uploaded source; a new version waits for the save.
      case "app.new":
        work.push({ id: op.tmp, type: "app", w: op.w || 12, h: op.h || 5, title: op.title, description: op.description || "",
          current: op.asset, data: [], versions: [], fresh: true });
        break;
      case "app.version": if (at >= 0) work[at] = { ...work[at], next: op.asset }; break;
      case "fill":
        if (at >= 0) work[at] = { id: work[at].id, type: "query", w: work[at].w, h: work[at].h, view: op.view,
          title: op.title || "고른 답", state: "pending", chosen: true };
        break;
      default:
        if (FIELD_OPS.has(op.op)) {
          if (at >= 0) {
            const fields = Object.fromEntries(Object.entries(op).filter(([k]) => !KEEP_OUT.has(k)));
            work[at] = { ...work[at], ...fields };
          } else if (op.id === undefined) work.push(newCard(op));
        }
    }
  }
  if (order) {
    const by = new Map(work.map((c) => [c.id, c]));
    const named = order.filter((id) => by.has(id));
    work = [...named.map((id) => by.get(id)), ...work.filter((c) => !named.includes(c.id))];
  }
  return work;
}

// The layout `ops` mean for `page` (the server's answer): {cards, items, compact}. With a `layout` op its items are the
// truth (trusted); without one the page's own are settled as the server will, so that what is shown is what is saved.
export function layoutOf(page, ops) {
  const cards0 = simulate(page.cards, ops.filter((o) => o.op !== "layout"));
  const op = ops.find((o) => o.op === "layout");
  const block = op ? { version: 1, cols: 12, compact: op.compact, items: op.items }
    : page.layout ? { version: 1, cols: 12, compact: page.layout.compact, items: page.layout.items } : null;
  const got = settle(cards0.map((c) => ({ id: c.id, w: c.w, h: c.h })), block, !!op);
  const by = new Map(cards0.map((c) => [c.id, c]));
  return { cards: got.order.map((id) => by.get(id)), items: got.items, compact: got.compact };
}

// What the server is sent: {first, then(made)}. `first`: the ops with `tmp` taken off (and the layout when no card is
// made now); `then(made)`: the layout op of a list that makes cards, its tmp ids replaced by the ids the server answered
// (`made`: [{op, id}] of the first request), or null when there is nothing more to send.
export function plan(page, ops) {
  // A draft of the previous release holds `order` and `size` ops: they become the layout they mean (the server still takes
  // them, but an order that names a card made now has no id yet).
  const older = ops.some((o) => o.op === "order" || o.op === "size");
  let list = ops;
  if (older && !ops.some((o) => o.op === "layout")) {
    const L = layoutOf(page, ops);
    list = [...ops.filter((o) => o.op !== "order" && o.op !== "size"), { op: "layout", items: L.items, compact: L.compact }];
  } else if (older) list = ops.filter((o) => o.op !== "order" && o.op !== "size");
  const content = list.filter((o) => o.op !== "layout");
  const first = content.map(({ tmp, ...rest }) => rest);
  if (!list.some((o) => o.op === "layout")) return { first, then: () => null };
  const L = layoutOf(page, list);
  const tmps = [];
  content.forEach((o, index) => { if (o.tmp) tmps.push([o.tmp, index]); });
  if (!tmps.length) return { first: [...first, { op: "layout", items: L.items, compact: L.compact }], then: () => null };
  return {
    first,
    then(made) {
      const real = new Map(tmps.map(([tmp, index]) => [tmp, (made || []).find((m) => m.op === index)?.id]));
      const items = {};
      for (const cid of Object.keys(L.items)) items[real.get(cid) ?? cid] = L.items[cid];
      return { op: "layout", items, compact: L.compact };
    },
  };
}

// --- the pointer and the keyboard --------------------------------------------------------------------------------

const EDGE = { ArrowLeft: "맨 왼쪽입니다", ArrowRight: "맨 오른쪽입니다", ArrowUp: "맨 위입니다", ArrowDown: "더 내릴 수 없습니다" };
const KEYS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
const THRESHOLD = 4, NEAR = 48, SCROLL = 12;
const sameRect = (a, b) => a.every((v, i) => v === b[i]);

// hooks: free() the wide layout is on and editing · cardOf(el) -> id · layout() -> {items, compact} · kindOf(id) ·
// nameOf(id) · preview(items, id) the other cards take their rects (not the card `id`: attach places that one) ·
// commit(items, words, {step}) records one change and announces `words` · cancel() · say(text)
// Returns {busy()}: a drag is going on.
export function attach(gridEl, hooks) {
  let drag = null, ghost = null, raf = 0, token = 0, focusItems = null;
  const scroller = () => gridEl.closest(".scroll") || document.scrollingElement;

  const cellSize = () => ({ x: (gridEl.clientWidth - (COLS - 1) * GAP) / COLS + GAP, y: ROW + GAP });

  const clean = () => {
    if (!drag) return;
    const { el } = drag;
    el.classList.remove("dragging", "sizing");
    el.style.removeProperty("--dx");
    el.style.removeProperty("--dy");
    gridEl.classList.remove("moving");
    ghost?.remove();
    ghost = null;
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    try { gridEl.releasePointerCapture?.(drag.pointer); } catch { /* already gone */ }
  };

  const update = () => {
    const sc = scroller(), cell = cellSize();
    const ox = drag.lastX - drag.startX, oy = drag.lastY - drag.startY + (sc.scrollTop - drag.scroll0);
    const dx = Math.round(ox / cell.x), dy = Math.round(oy / cell.y);
    if (drag.kind === "move") {
      drag.el.style.setProperty("--dx", `${Math.round(ox)}px`);
      drag.el.style.setProperty("--dy", `${Math.round(oy)}px`);
    }
    if (drag.seen && dx === drag.dx && dy === drag.dy) return;
    drag.seen = true;
    drag.dx = dx;
    drag.dy = dy;
    const [x0, y0] = drag.r0;
    drag.last = drag.kind === "move" ? moveTo(drag.start, drag.id, x0 + dx, y0 + dy, drag.compact)
      : resizeFrom(drag.start, drag.id, drag.handle, dx, dy, drag.limits, drag.compact);
    hooks.preview(drag.last, drag.id);
    const mine = drag.last[drag.id];
    if (drag.kind === "move") {
      if (!ghost) { ghost = document.createElement("div"); ghost.className = "dc-ghost g"; ghost.setAttribute("aria-hidden", "true"); }
      if (!ghost.isConnected) gridEl.append(ghost);
      place(ghost, mine);
    } else {
      place(drag.el, mine);
      const note = drag.el.querySelector(".dc-size-note");
      if (note) note.textContent = sizeWords(mine);
    }
  };

  const tick = () => {
    raf = 0;
    if (!drag || !drag.active) return;
    const sc = scroller();
    const box = sc === document.scrollingElement ? { top: 0, bottom: innerHeight } : sc.getBoundingClientRect();
    let by = 0;
    if (drag.lastY < box.top + NEAR) by = -SCROLL;
    else if (drag.lastY > box.bottom - NEAR) by = SCROLL;
    if (!by) return;
    const before = sc.scrollTop;
    sc.scrollTop += by;
    if (sc.scrollTop !== before) update();
    raf = requestAnimationFrame(tick);
  };

  const begin = () => {
    drag.active = true;
    drag.el.classList.add(drag.kind === "move" ? "dragging" : "sizing");
    gridEl.classList.add("moving");
  };

  const finish = (cancelled) => {
    const d = drag;
    if (!d) return;
    clean();
    drag = null;
    token += 1;
    if (!d.active) return;
    if (cancelled || sameItems(d.last, d.start)) { hooks.cancel(); return; }
    const rect = d.last[d.id];
    hooks.commit(d.last, d.kind === "move" ? `‘${hooks.nameOf(d.id)}’ 카드를 ${rect[0] + 1}열 ${rect[1] + 1}행으로 옮겼습니다` : sizeWords(rect), {});
    d.handleEl?.focus?.({ preventScroll: true });
  };

  gridEl.addEventListener("pointerdown", (e) => {
    if (drag || e.button !== 0 || !hooks.free()) return;
    const card = e.target.closest?.(".dc-card");
    if (!card || card.parentNode !== gridEl) return;
    const zone = e.target.closest(".dc-rz"), handleEl = e.target.closest(".dc-handle");
    let kind = null, which = null;
    if (zone && zone.parentNode === card) {
      kind = "size";
      which = [...zone.classList].find((c) => c.startsWith("rz-"))?.slice(3) || null;
      if (!which) return;
    } else if (handleEl) kind = "move";
    else if (e.pointerType !== "touch") {
      const head = e.target.closest("header");
      if (head && head.parentNode === card && !e.target.closest("button, a, input, select, textarea")) kind = "move";
    }
    if (!kind) return;
    const id = hooks.cardOf(card);
    const { items, compact } = hooks.layout();
    if (!id || !items[id]) return;
    e.preventDefault();
    const r0 = items[id];
    const sc = scroller();
    drag = { kind, id, el: card, handle: which, handleEl: handleEl || null, pointer: e.pointerId, startX: e.clientX, startY: e.clientY,
      lastX: e.clientX, lastY: e.clientY, scroll0: sc.scrollTop, start: items, compact, r0, last: items, dx: 0, dy: 0, seen: false,
      active: false, limits: limitsFor(hooks.kindOf(id), r0) };
    try { gridEl.setPointerCapture?.(e.pointerId); } catch { /* the pointer is gone */ }
    if (kind === "size") begin();
  });

  gridEl.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.pointer) return;
    drag.lastX = e.clientX;
    drag.lastY = e.clientY;
    if (!drag.active) {
      if (Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) < THRESHOLD) return;
      begin();
    }
    update();
    if (!raf) raf = requestAnimationFrame(tick);
  });
  gridEl.addEventListener("pointerup", (e) => { if (drag && e.pointerId === drag.pointer) finish(false); });
  gridEl.addEventListener("pointercancel", (e) => { if (drag && e.pointerId === drag.pointer) finish(true); });
  document.addEventListener("keydown", (e) => {
    if (drag && e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(true); }
  }, true);

  // The keyboard: focus on a handle; the arrows move one cell, Shift+arrows size. No pick-up step.
  // A handle that is drawn again keeps its focus (the page puts it back), so only a move of the focus elsewhere ends the
  // run of steps that is one undo entry, and the layout Esc goes back to is the one when the handle first took focus.
  let focusId = null;
  gridEl.addEventListener("focusin", (e) => {
    const handle = e.target.closest?.(".dc-handle");
    if (!handle) return;
    const id = hooks.cardOf(handle.closest(".dc-card"));
    if (id === focusId && focusItems) return;
    focusId = id;
    focusItems = hooks.layout().items;
    token += 1;
  });
  gridEl.addEventListener("focusout", (e) => {
    if (!e.target.closest?.(".dc-handle") || !e.relatedTarget) return;
    focusId = null;
    focusItems = null;
    token += 1;
  });
  gridEl.addEventListener("pointerdown", () => { token += 1; }, true);
  gridEl.addEventListener("keydown", (e) => {
    const handle = e.target.closest?.(".dc-handle");
    if (!handle || drag || e.ctrlKey || e.metaKey || e.altKey) return;
    const id = hooks.cardOf(handle.closest(".dc-card"));
    if (!id) return;
    const { items, compact } = hooks.layout();
    if (!items[id]) return;
    if (e.key === "Escape") {
      if (!focusItems || sameItems(items, focusItems)) return;
      e.preventDefault();
      e.stopPropagation();
      hooks.commit(focusItems, "원래 자리와 크기로 되돌렸습니다.", { step: `${id}:${token}` });
      return;
    }
    const dir = KEYS[e.key];
    if (!dir) return;
    e.preventDefault();
    const r0 = items[id], step = { step: `${id}:${token}` };
    if (e.shiftKey) {
      const next = resizeFrom(items, id, "se", dir[0], dir[1], limitsFor(hooks.kindOf(id), r0), compact);
      if (sameRect(next[id], r0)) { hooks.say(`더 ${dir[0] + dir[1] < 0 ? "줄일" : "늘릴"} 수 없습니다 · ${sizeWords(r0)}`); return; }
      hooks.commit(next, sizeWords(next[id]), step);
      return;
    }
    const next = nudge(items, id, dir[0], dir[1], compact);
    if (!next) { hooks.say(EDGE[e.key]); return; }
    const rect = next[id];
    hooks.commit(next, `‘${hooks.nameOf(id)}’ 카드를 ${rect[0] + 1}열 ${rect[1] + 1}행으로 옮겼습니다`, step);
  });
  return { busy: () => !!drag?.active };
}
