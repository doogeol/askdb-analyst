// 대시보드의 칸 배치 (design-dashboard-tree §4.2): the list of changes made in edit mode, and how a card is moved
// and resized (pointer, keyboard, menu). A change is an op of the PATCH route; the page keeps the list, shows
// the cards as `simulate(server cards, list)`, and saves the list in one request. Nothing here touches the DOM
// except `attach`, which only reads positions and calls back.

export const WIDTHS = [3, 4, 6, 8, 12];
export const MAX_ROWS = 6;
export const DEFAULTS = { text: [12, 1], link: [3, 1], image: [6, 3], wiki: [6, 4], diagram: [12, 4], slot: [3, 1] };

const KEEP_OUT = new Set(["op", "id", "tmp"]);
const FIELD_OPS = new Set(["text", "link", "image", "wiki", "diagram"]);

export const sizeOf = (card) => ({ w: card.w, h: card.h });
export const clampH = (h) => Math.max(1, Math.min(MAX_ROWS, h));

// One step along the widths: -1 narrower, +1 wider; the same width at either end.
export function stepWidth(w, step) {
  const at = WIDTHS.indexOf(w);
  const from = at < 0 ? WIDTHS.findIndex((x) => x >= w) : at;
  return WIDTHS[Math.max(0, Math.min(WIDTHS.length - 1, (from < 0 ? WIDTHS.length - 1 : from) + step))];
}

export const nearestWidth = (value) => WIDTHS.reduce((best, x) => (Math.abs(x - value) < Math.abs(best - value) ? x : best), WIDTHS[0]);

// --- the list ----------------------------------------------------------------------------------------------

let counter = 0;
export const tmpId = () => `n${Date.now().toString(36)}${(counter += 1)}`;

export const isTmp = (id) => typeof id === "string" && /^n[0-9a-z]+$/.test(id);

// `ops` with `op` added, folded into what is already there: a second size of one card replaces the first, a change to
// a card that is not made yet goes into its making, a card made and removed leaves nothing.
export function record(ops, op) {
  const out = ops.slice();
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
  const [w, h] = DEFAULTS[op.op] || [6, 3];
  const { op: kind, tmp, ...fields } = op;
  return { id: tmp, type: kind, w, h, ...fields, fresh: true };
};

// The cards as they will be once `ops` are saved (the server's own cards stay as they are). `title` and `note`
// ops are not about cards. An `order` op names the order; a card it does not name keeps its place at the end.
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

export const natural = (cards, ops) => simulate(cards, ops.filter((o) => o.op !== "order")).map((c) => c.id);

// The ops with the order made explicit, for the draft: new cards keep their `tmp` ids in it.
export function withOrder(cards, ops) {
  const base = ops.filter((o) => o.op !== "order");
  const shown = simulate(cards, ops).map((c) => c.id);
  return shown.join() === natural(cards, base).join() ? base : [...base, { op: "order", order: shown }];
}

// What the server is sent, in two steps (a new card has no id until the first is answered):
//   first: every op but the order, with the `tmp` taken off;  then(ids): the `order` op, or null when it is already so.
export function plan(cards, ops) {
  const base = ops.filter((o) => o.op !== "order");
  const wanted = simulate(cards, ops).map((c) => c.id);
  const made = base.filter((o) => o.tmp).map((o) => o.tmp);
  const first = base.map(({ tmp, ...rest }) => rest);
  return {
    first,
    then(after) {
      const fresh = after.slice(after.length - made.length);
      const real = new Map(made.map((t, i) => [t, fresh[i]]));
      const order = wanted.map((id) => real.get(id) ?? id);
      return order.join() === after.join() ? null : { op: "order", order };
    },
  };
}

// --- moving ------------------------------------------------------------------------------------------------

export function moved(order, id, to) {
  const from = order.indexOf(id);
  if (from < 0) return order;
  const out = order.filter((x) => x !== id);
  out.splice(Math.max(0, Math.min(out.length, to)), 0, id);
  return out;
}

export const sizeWords = (card) => `너비 ${card.w}칸 · 높이 ${card.h}줄`;

// --- the pointer and the keyboard --------------------------------------------------------------------------------

const GAP = 16, ROW = 96;

// hooks: cardOf(element) -> id | null · order() -> ids · cards() -> {id: {w, h}} · move(id, index) · resize(id, w, h) ·
// say(text) · live: the wide layout is on (no drag on a phone)
export function attach(grid, hooks) {
  let drag = null;
  const clear = () => {
    for (const el of grid.querySelectorAll(".drop-before,.drop-after,.dragging,.sizing")) el.classList.remove("drop-before", "drop-after", "dragging", "sizing");
  };

  const targetAt = (x, y, id) => {
    const found = document.elementsFromPoint(x, y).map((el) => el.closest?.(".dc-card")).find((el) => el && el.parentNode === grid);
    if (!found || hooks.cardOf(found) === id) return null;
    const rect = found.getBoundingClientRect(), wide = rect.width > grid.clientWidth * 0.8;
    return { id: hooks.cardOf(found), el: found, before: wide ? y < rect.top + rect.height / 2 : x < rect.left + rect.width / 2 };
  };

  grid.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !hooks.wide()) return;
    const handle = e.target.closest?.(".dc-handle"), sizer = e.target.closest?.(".dc-sizer");
    const el = (handle || sizer)?.closest(".dc-card");
    if (!el) return;
    e.preventDefault();
    const id = hooks.cardOf(el);
    drag = { kind: handle ? "move" : "size", id, el, pointer: e.pointerId, hit: null, w: hooks.cards()[id].w, h: hooks.cards()[id].h,
      from: hooks.order().indexOf(id) };
    (handle || sizer).setPointerCapture?.(e.pointerId);
    el.classList.add(handle ? "dragging" : "sizing");
  });

  grid.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.pointer) return;
    if (drag.kind === "move") {
      for (const el of grid.querySelectorAll(".drop-before,.drop-after")) el.classList.remove("drop-before", "drop-after");
      drag.hit = targetAt(e.clientX, e.clientY, drag.id);
      drag.hit?.el.classList.add(drag.hit.before ? "drop-before" : "drop-after");
      return;
    }
    const rect = drag.el.getBoundingClientRect(), whole = grid.getBoundingClientRect();
    const column = (whole.width - 11 * GAP) / 12;
    const w = nearestWidth((e.clientX - rect.left + GAP) / (column + GAP));
    const h = clampH(Math.round((e.clientY - rect.top + GAP) / (ROW + GAP)));
    if (w !== drag.w || h !== drag.h) {
      drag.w = w;
      drag.h = h;
      hooks.resize(drag.id, w, h, true);  // live: not yet a change of the list
    }
  });

  const end = (e, cancelled) => {
    if (!drag || e.pointerId !== drag.pointer) return;
    const { kind, id, hit, w, h } = drag;
    drag = null;
    clear();
    if (cancelled) { if (kind === "size") hooks.resize(id, ...Object.values(sizeOf(hooks.cards()[id])), false); return; }
    if (kind === "size") { hooks.resize(id, w, h, false); return; }
    if (!hit) return;
    const order = hooks.order().filter((x) => x !== id);
    const at = order.indexOf(hit.id) + (hit.before ? 0 : 1);
    hooks.move(id, at, true);
  };
  grid.addEventListener("pointerup", (e) => end(e, false));
  grid.addEventListener("pointercancel", (e) => end(e, true));

  // The keyboard: the handle is a button. Space or Enter picks the card up, the arrows move it, Shift+arrows size it,
  // Space drops it, Esc puts it back.
  let held = null;  // {id, order, size}
  grid.addEventListener("keydown", (e) => {
    const handle = e.target.closest?.(".dc-handle");
    if (!handle) return;
    const id = hooks.cardOf(handle.closest(".dc-card"));
    const order = hooks.order(), at = order.indexOf(id), card = hooks.cards()[id];
    const picked = held?.id === id;
    const key = e.key;
    if (key === " " || key === "Enter") {
      e.preventDefault();
      if (picked) {
        held = null;
        handle.setAttribute("aria-pressed", "false");
        hooks.say(`${at + 1}번째에 놓았습니다 · 전체 ${order.length}개`);
      } else {
        held = { id, order: order.slice(), size: sizeOf(card) };
        handle.setAttribute("aria-pressed", "true");
        hooks.say(`카드를 집었습니다. ${at + 1}번째 · 전체 ${order.length}개. 화살표로 옮기고 Space로 놓으세요. Shift와 화살표는 크기입니다.`);
      }
      return;
    }
    if (key === "Escape" && picked) {
      e.preventDefault();
      e.stopPropagation();
      hooks.restore(held.order, id, held.size);
      held = null;
      handle.setAttribute("aria-pressed", "false");
      hooks.say("원래 자리와 크기로 되돌렸습니다.");
      return;
    }
    const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[key];
    if (!arrows) return;
    if (e.shiftKey) {
      e.preventDefault();
      const w = arrows[0] ? stepWidth(card.w, arrows[0]) : card.w, h = arrows[1] ? clampH(card.h + arrows[1]) : card.h;
      if (w === card.w && h === card.h) { hooks.say(`더 ${arrows[0] ? (arrows[0] < 0 ? "좁게" : "넓게") : (arrows[1] < 0 ? "낮게" : "높게")} 할 수 없습니다 · ${sizeWords(card)}`); return; }
      hooks.resize(id, w, h, false);
      hooks.say(arrows[0] ? `너비 ${w}칸` : `높이 ${h}줄`);
      return;
    }
    if (!picked) return;
    e.preventDefault();
    const step = arrows[0] + arrows[1];
    const to = at + step;
    if (to < 0 || to >= order.length) { hooks.say(step < 0 ? "맨 앞입니다" : "맨 뒤입니다"); return; }
    hooks.move(id, to, false);
    hooks.say(`${to + 1}번째로 옮겼습니다 · 전체 ${order.length}개`);
  });
  grid.addEventListener("focusout", (e) => {
    if (held && e.target.closest?.(".dc-handle") && !grid.contains(e.relatedTarget)) {
      held = null;
      e.target.setAttribute("aria-pressed", "false");
    }
  });
  return { drop: () => { held = null; } };
}
