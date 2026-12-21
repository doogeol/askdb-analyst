// The selection of a sidebar tree (대화, 위키, 대시보드): one model for the three, without the page. A tree gives
// keys (strings) and, for a range, the keys of its rows as they are shown now (a closed folder's rows and rows a search
// hides are not in that order, so a range never takes what the person cannot see).
//
// A plain click places the anchor (and opens the row); Shift+click and Shift+arrow take the range from the anchor;
// Ctrl/Cmd+click toggles, and the first toggle keeps the row that was open (`base`), as in a file manager.

export function createSelection() {
  let keys = new Set();
  let anchor = null;
  const model = {
    get size() { return keys.size; },
    get anchor() { return anchor; },
    has: (key) => keys.has(key),
    list: () => [...keys],
    // Replaces the selection; `at` is the new anchor (kept when not given).
    set(next, at = anchor) {
      keys = new Set(next);
      anchor = at ?? null;
      return model;
    },
    clear() {
      keys = new Set();
      anchor = null;
      return model;
    },
    // A plain click or a move of the keyboard: the place a later Shift range starts from, nothing selected.
    place(key) {
      keys = new Set();
      anchor = key ?? null;
      return model;
    },
    // Ctrl/Cmd+click. `base`: the row that was open or focused before; it joins the first toggle.
    toggle(key, base = null) {
      if (!keys.size && base !== null && base !== undefined && base !== key) keys.add(base);
      if (!keys.delete(key)) keys.add(key);
      anchor = key;
      return model;
    },
    // Shift+click / Shift+arrow: from the anchor to `key` over `order` (the keys shown, top to bottom). `add`
    // (Ctrl+Shift) keeps what was selected before. Without an anchor in `order` the range is the row alone.
    range(key, order, { add = false } = {}) {
      const to = order.indexOf(key);
      if (to < 0) return model;
      const from = order.indexOf(anchor);
      if (from < 0) {
        keys = new Set(add ? [...keys, key] : [key]);
        anchor = key;
        return model;
      }
      const span = order.slice(Math.min(from, to), Math.max(from, to) + 1);
      keys = new Set(add ? [...keys, ...span] : span);
      return model;
    },
    // Ctrl+A: every key of `order`.
    all(order) {
      keys = new Set(order);
      if (!order.includes(anchor)) anchor = order[0] ?? null;
      return model;
    },
    // After the listing changed: keys that are gone leave; gives back how many left.
    prune(exists) {
      const before = keys.size;
      keys = new Set([...keys].filter(exists));
      if (anchor !== null && !exists(anchor)) anchor = null;
      return before - keys.size;
    },
    // A rename or move gave keys new names: `map(key)` gives the new key (or the same).
    remap(map) {
      keys = new Set([...keys].map(map));
      if (anchor !== null) anchor = map(anchor);
      return model;
    },
  };
  return model;
}

// What a pointer event asks of a selectable row: "range", "toggle" or "open". On a Mac, Ctrl+click is the platform's
// right click and arrives as `contextmenu` (see `macToggle`).
export function intent(e) {
  if (e.shiftKey) return "range";
  if (e.ctrlKey || e.metaKey) return "toggle";
  return "open";
}

// A Mac's Ctrl+click with the main button: the browser sends `contextmenu`, the person meant "add to the selection".
export const macToggle = (e, mac = isMac()) => mac && e.type === "contextmenu" && e.ctrlKey && !e.metaKey && e.button === 0;

export function isMac() {
  const nav = globalThis.navigator;
  return !!nav && /mac|iphone|ipad/i.test(nav.userAgentData?.platform || nav.platform || "");
}

// The keys of a selection with nothing below another chosen key: a folder that is chosen takes its contents with it.
// `parentOf(key)` gives the key of the folder above (null at the top).
export function topmost(list, parentOf) {
  const chosen = new Set(list);
  return list.filter((key) => {
    const seen = new Set();
    for (let up = parentOf(key); up !== null && up !== undefined && !seen.has(up); up = parentOf(up)) {
      if (chosen.has(up)) return false;
      seen.add(up);
    }
    return true;
  });
}
