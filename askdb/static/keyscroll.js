// Reading regions scroll with the keyboard the standard way: PageUp/PageDown, Space/Shift+Space, Home/End, the
// arrows, Ctrl+Home/Ctrl+End (Cmd+↑/↓ on a Mac).
//
// Why they did nothing (bug from 0.8.9): html and body never scroll (app.css: body overflow clip), only inner boxes
// do (the conversation, the wiki page, a dialog's body). A route change focuses #main (tabindex -1, overflow clip),
// and a click on plain text of the conversation focused #main too, because the conversation was not focusable: the
// browser then sends the keys to a box that cannot scroll. The same when the focused node was drawn anew (an answer
// or a run that finished): the focus falls back to body. And the composer keeps PageUp/PageDown for its caret.
//
// What this module does, and nothing else:
// - a key with the focus nowhere useful (body, #main, a button with no scrolling box around it, a dialog's ×) scrolls
//   the region in front and gives it the focus, so the next keys are the browser's own;
// - the empty composer (data-keyscroll-empty) passes PageUp/PageDown/Home/End and Ctrl+Home/End to the region; a
//   composer with text keeps every key;
// - inside a region Ctrl+Home/Ctrl+End (Cmd+↑/↓) go to its start and end, which Chrome does not do for a box;
// - a key some handler already took (defaultPrevented), a text field, a composite widget's arrows and a button's
//   Space are never touched.
// A region is an element with data-keyscroll, tabindex 0, role region and a label (test_keyscroll.py checks them).

import { userKey } from "./scrollbottom.js";

export const REGION = "[data-keyscroll]";
export const LINE = 40;  // px, as the browser's own arrow step
const FIELD = "input, textarea, select, [contenteditable], [role=textbox]:not([aria-readonly=true])";
const PRESS = "button, a[href], summary, input, select, [role=button], [role=link], [role=checkbox], [role=switch], [role=menuitem], [role=option], [role=tab], [role=treeitem]";
const COMPOSITE = "[role=tab], [role=tablist], [role=treeitem], [role=tree], [role=option], [role=listbox], [role=menuitem], [role=menu], [role=radio], [role=radiogroup], [role=slider], [role=separator], [role=grid], [role=gridcell], [role=row]";

let app = null;

// The keys as a table for the 단축키 dialog (wiki.js openKeys).
export function keyRows(mac) {
  const mod = mac ? "Cmd" : "Ctrl";
  return [["한 화면 아래 / 위", "PageDown / PageUp, Space / Shift+Space"], ["한 줄 아래 / 위", "↓ ↑"],
    ["처음 / 끝", mac ? "Home / End, Cmd+↑ / Cmd+↓" : "Home / End, Ctrl+Home / Ctrl+End"],
    ["질문 칸이 비었을 때 대화 넘기기", `PageUp / PageDown, Home / End, ${mod}+Home / ${mod}+End`],
    ["읽는 곳으로 가기", "본문을 한 번 누르거나 Tab (테두리가 보이는 곳이 키를 받습니다)"]];
}

// What a key asks for: {op: "page" | "line" | "edge", dir: -1 | 1, strong, space}, or null for any other key.
export function intent(e, mac) {
  if (e.altKey) return null;
  const key = e.key === "Spacebar" ? " " : e.key;
  // Ctrl+Home/End on every computer (a Mac keyboard with those keys too), Cmd+Home/End on a Mac
  if ((key === "Home" || key === "End") && !e.shiftKey && (e.ctrlKey || (mac && e.metaKey)) && !(e.ctrlKey && e.metaKey)) {
    return { op: "edge", dir: key === "End" ? 1 : -1, strong: true };
  }
  const mod = mac ? e.metaKey : e.ctrlKey;
  const other = mac ? e.ctrlKey : e.metaKey;
  if (other) return null;
  if (key === "PageDown" || key === "PageUp") return mod ? null : { op: "page", dir: key === "PageDown" ? 1 : -1 };
  if (key === " ") return mod ? null : { op: "page", dir: e.shiftKey ? -1 : 1, space: true };
  if (key === "Home" || key === "End") return e.shiftKey ? null : { op: "edge", dir: key === "End" ? 1 : -1, strong: mod };
  if (key === "ArrowDown" || key === "ArrowUp") {
    if (e.shiftKey) return null;
    const dir = key === "ArrowDown" ? 1 : -1;
    return mod ? { op: "edge", dir, strong: true } : { op: "line", dir };
  }
  return null;
}

// Which region a key goes to, or null when the browser (or another handler) keeps it. `env` is the page, or a stand-in
// in the tests: {focus, mac, isField(el), emptyComposer(el), scrollerOf(el), regionOf(el), active(), composite(el),
// pressable(el)}. The answer is {region, op, dir, adopt}: adopt means the region also takes the focus.
export function route(e, env) {
  if (!e || e.defaultPrevented || e.isComposing || e.keyCode === 229) return null;
  const want = intent(e, env.mac);
  if (!want) return null;
  const focus = env.focus;
  if (focus && env.isField(focus)) {
    // a text field keeps its keys; the empty composer passes paging and the ends to the region
    if (!env.emptyComposer(focus) || want.space || want.op === "line") return null;
    const region = env.active();
    return region ? { region, op: want.op, dir: want.dir, adopt: false } : null;
  }
  const region = focus ? env.regionOf(focus) : null;
  if (region) {
    // inside a region the browser scrolls; Ctrl+Home/End and Cmd+↑/↓ it does not do for a box
    if (!want.strong || (focus !== region && env.composite(focus))) return null;
    return { region, op: want.op, dir: want.dir, adopt: false };
  }
  if (focus && env.scrollerOf(focus)) return null;  // the sidebar, a menu, a list: their own box scrolls
  if (focus && want.space && env.pressable(focus)) return null;  // Space presses a button
  if (focus && want.op !== "page" && env.composite(focus)) return null;  // a tab strip's or a tree's own keys
  const target = env.active();
  return target ? { region: target, op: want.op, dir: want.dir, adopt: true } : null;
}

// Where a region goes for one key: the new scrollTop.
export function nextTop(box, op, dir) {
  const max = Math.max(0, box.scrollHeight - box.clientHeight);
  const step = op === "page" ? Math.max(LINE, Math.round(box.clientHeight * 0.875)) : op === "line" ? LINE : Infinity;
  const to = op === "edge" ? (dir > 0 ? max : 0) : box.scrollTop + dir * step;
  return Math.min(max, Math.max(0, to));
}

// --- the page --------------------------------------------------------------------------------------------------

const shown = (el) => !!el && el.isConnected && el.getClientRects().length > 0 && !el.closest("[hidden], [inert]");

function scrollerOf(el) {
  for (let node = el; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    if (node.id === "main") return null;
    const style = getComputedStyle(node);
    if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight + 1) return node;
  }
  return null;
}

// The region in front: a modal dialog's own, else the biggest one shown in the page.
export function active() {
  const dialog = [...document.querySelectorAll("dialog[open]")].pop();
  const scope = dialog || document.getElementById("main") || document;
  let best = null, area = 0;
  for (const el of scope.querySelectorAll(REGION)) {
    if (!shown(el)) continue;
    const box = el.getBoundingClientRect(), size = box.width * box.height;
    if (size > area) { best = el; area = size; }
  }
  return best;
}

function env() {
  const focus = document.activeElement && document.activeElement !== document.documentElement ? document.activeElement : null;
  return {
    focus: focus === document.body ? null : focus,
    mac: /Mac|iPhone|iPad/.test(navigator.platform || ""),
    isField: (el) => !!el.closest?.(FIELD) || el.isContentEditable,
    emptyComposer: (el) => el.matches?.("[data-keyscroll-empty]") && !String(el.value || "").length,
    scrollerOf: (el) => (el.id === "main" || el.matches?.("dialog") ? null : scrollerOf(el)),
    regionOf: (el) => el.closest?.(REGION) || null,
    active,
    composite: (el) => !!el.closest?.(COMPOSITE),
    pressable: (el) => !!el.closest?.(PRESS),
  };
}

function onKey(e) {
  const got = route(e, env());
  if (!got || !shown(got.region)) return;
  e.preventDefault();
  const top = nextTop(got.region, got.op, got.dir);
  userKey(got.region, e.key);  // a key of the person's: a conversation settling at its last line stops and lets go
  if (got.adopt) got.region.focus({ preventScroll: true });  // the next keys are the browser's own
  got.region.scrollTo({ top, behavior: "instant" });
}

// The focus fell on #main (a route change, the skip link) or nowhere (the window came back): the region in front
// takes it, never from a field or anything else the person is in.
function settle() {
  const now = document.activeElement;
  if (now && now !== document.body && now.id !== "main" && now !== document.documentElement) return;
  const region = active();
  if (region && !document.querySelector("dialog[open]")) region.focus({ preventScroll: true });
}

export function init(given) {
  app = given;
  document.addEventListener("keydown", onKey);  // bubbling, last: every other handler had the key first
  document.addEventListener("focusin", (e) => { if (e.target?.id === "main") requestAnimationFrame(settle); });
  addEventListener("focus", () => requestAnimationFrame(settle));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) requestAnimationFrame(settle); });
  return app;
}
