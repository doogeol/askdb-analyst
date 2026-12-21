// The dock (docs/design-dock.md §2, §3): the groups of the main area, their seams, focus, commands, keys and the
// stored arrangement. The layout itself is pure data (dockmodel.js); this module draws it and carries it out.
//
// The shell provides project and view adapters:
//   init(app, views)
//     app    state.mode, tabs.{list, close}, pref(name), setPref(name, value), writeTabs(list),
//            showFront(tab) (put the address on the tab, no history entry, and paint the shell),
//            presentation?(docked)
//     views  chat(host, group) -> { paint, reset, enter?, leave?, focus? }
//            bar(element, group) -> { paint, reset }         the tab bar; it places `group.menu` at its right end
//            note?(host, group) -> { paint, reset, focus? }  (B6; a placeholder without it)
//   `group` is the handle below (handleOf): what a view or a bar may ask about its group.
import * as M from "./dockmodel.js";
import { h, icon, toast, openMenu } from "./ui.js";

const DOCK_AT = 900, UNDOCK_AT = 880;      // px of the main area, with hysteresis
const MIN_W = 320, MIN_H = 200;            // px of a group
const STEP = 20;                           // permille of a split per arrow key (2%)

// Every word of design §9 (noteview.js and the trees' menus read theirs here too).
export const WORDS = {
  splitRight: "오른쪽으로 나누기", splitDown: "아래로 나누기", moveOther: "다른 화면으로 옮기기", closeOthers: "다른 탭 닫기", closeTab: "탭 닫기",
  groupMenu: "화면 메뉴", maximise: "화면 크게 보기", restore: "원래 크기로", equalize: "화면 크기 똑같이", closeGroup: "화면 닫기",
  arrange: "배치", one: "1분할", two: "2분할", three: "3분할", grid: "격자", goTo: "화면으로 이동",
  openBeside: "옆에 열기", edit: "편집", reload: "새로 고침", readOnly: "읽기 전용으로 보는 중입니다. 편집은 한 번에 한 노트에서 합니다.",
  noNote: "노트를 찾을 수 없습니다",
  tooMany: "화면은 6개까지 나눌 수 있습니다. 하나를 닫고 다시 나누세요.",
  tooManyNotes: "노트 탭은 8개까지 열 수 있습니다. 하나를 닫고 다시 여세요.",
  tooManyChats: "탭을 20개까지 열 수 있습니다. 하나를 닫고 다시 여세요.",
  narrow: "창이 좁아 더 나눌 수 없습니다", onlyTab: "탭이 하나뿐인 화면은 나눌 수 없습니다", widen: "창을 넓히면 나눈 화면이 다시 보입니다",
  seam: "화면 크기 조절", saidRight: "화면을 오른쪽으로 나눴습니다", saidDown: "화면을 아래로 나눴습니다",
  saidMax: "화면을 크게 봅니다", saidRestore: "원래 크기로 돌아왔습니다", saidClosed: "화면을 닫았습니다",
};
const groupName = (n) => `화면 ${n}`;
const groupLabel = (n, total) => `화면 ${n} / ${total}`;
const saidPlaced = (n) => `탭을 화면 ${n}에 놓았습니다`;
export const DROP_WORDS = { left: "왼쪽에 나누기", right: "오른쪽에 나누기", top: "위에 나누기", bottom: "아래에 나누기", move: "이 화면으로 옮기기", open: "여기에 열기" };
export const KEY_ROWS = [
  ["Ctrl+\\", "오른쪽으로 나누기"], ["Alt+Shift+1…6", "화면으로 이동"], ["Alt+Shift+M", "화면 크게 보기"], ["Alt+W", "탭 닫기"],
  ["Alt+, / Alt+.", "이전 탭 / 다음 탭"], ["", "Ctrl+W, Ctrl+Tab, Ctrl+1…6 은 앱 창에서만 동작합니다"],
];

let app = null, views = null;
let root = null, host = null, dropBox = null, said = null;
let layout = M.initial([]);
let wide = false, docked = false, onScreen = false, keys = null;
let ready = false;          // reset() has read a project's arrangement: views and bars are made from then on
const closing = new Set();  // chats the dock is closing one by one: not "new" to the layout meanwhile
let stored = "null";
const pool = [];       // the group slots made so far (6 at most); never destroyed
const byGroup = new Map();  // group id -> slot
const seamBoxes = [];

// --- setting up -----------------------------------------------------------------------------------

export function init(given, factories) {
  app = given;
  views = factories;
  host = document.getElementById("v-ask");
  root = h("div", { class: "dk-root", "data-plain": true });
  dropBox = h("div", { class: "dk-drop", "aria-hidden": "true", hidden: true });
  said = h("p", { class: "sr", "aria-live": "polite" });
  root.append(dropBox, said);
  const strip = document.getElementById("tabstrip");
  host.prepend(root);
  const first = addSlot(strip);
  // Entry viewers, including the wiki, can open before the first visit to a conversation.
  first.chat = views.chat(first.chatHost, first.handle);
  wireDrops();
  root.addEventListener("pointerdown", (e) => touched(e.target), true);
  root.addEventListener("focusin", (e) => touched(e.target));
  const main = host.parentElement;
  wide = main.clientWidth >= DOCK_AT;
  new ResizeObserver(() => {
    const width = main.clientWidth;
    if (!width) return;
    const now = width >= (wide ? UNDOCK_AT : DOCK_AT);
    if (now === wide) return;
    wide = now;
    render();
  }).observe(main);
  new MutationObserver(() => render()).observe(document.documentElement, { attributeFilter: ["data-mode"] });
  render();
}

// The project changed: every instance starts over, and the stored arrangement of the new one is read.
export function reset() {
  for (const slot of pool) {
    for (const view of [slot.chat, slot.note, slot.bar]) view?.reset();
    slot.shownTab = null;
  }
  ready = true;
  const value = app.pref("dock") ?? null;
  stored = JSON.stringify(value);
  layout = M.parse(value, app.tabs.list());
  render();
}

export const canSplit = () => roomy();
const roomy = () => wide && document.documentElement.getAttribute("data-mode") === "desktop";

export const docking = () => docked;
export { docking as docked };
export const plain = () => !docked;
export const front = () => M.front(layout);

// --- slots ------------------------------------------------------------------------------------------

function addSlot(strip) {
  const slot = { index: pool.length, gid: null, chat: null, note: null, bar: null, shownTab: null, dirty: false };
  const n = slot.index + 1;
  slot.strip = strip || h("div", { class: "tabstrip" });
  slot.body = h("div", { class: "dk-body", tabindex: "-1" });
  slot.chatHost = h("div", { class: "dk-chat", hidden: true });
  slot.noteHost = h("div", { class: "dk-note", hidden: true });
  slot.body.append(slot.chatHost, slot.noteHost);
  slot.el = h("div", { class: "dk-group", id: `dk-g${n}` }, slot.strip, slot.body);
  slot.menu = h("button", { type: "button", class: "btn quiet iconbtn small dk-menu", "aria-label": WORDS.groupMenu,
    title: WORDS.groupMenu, "aria-haspopup": "menu", "data-key": `dk-menu-${n}`, hidden: true,
    onclick: () => groupMenu(slot) }, icon("more"));
  slot.handle = handleOf(slot);
  pool.push(slot);
  return slot;
}

// What a view or a tab bar may ask about its group.
function handleOf(slot) {
  const group = () => M.groups(layout).find((g) => g.id === slot.gid);
  const tabs = () => (docked ? group()?.tabs || [] : M.chats(layout));  // plain: the bar lists every chat
  return {
    element: slot.el, body: slot.body, menu: slot.menu,
    id: () => slot.gid,
    tabs,
    active: () => shownTab(slot),
    front: () => slot.gid === layout.focus || (!docked && slot === plainSlot()),
    shown: () => onScreen && !slot.el.hidden && slot.el.isConnected,
    docked: () => docked,
    open: (tab) => act(M.activate(layout, tab), { address: true }),
    close: (tab) => command("close", { tab }),
    reorder: (tab, index) => command("reorder", { tab, index }),
    menuItems: (tab) => tabMenuItems(tab),
  };
}

// The tab a group shows. Plain presentation shows chats only.
function shownTab(slot) {
  const group = M.groups(layout).find((g) => g.id === slot.gid);
  if (!group) return null;
  const tab = group.tabs[group.active];
  if (docked || M.kindOf(tab) === "chat") return tab;
  return group.tabs.find((t) => M.kindOf(t) === "chat") || null;
}

// The group the plain presentation shows: the focused one, else the first that has a chat.
function plainSlot() {
  const all = M.groups(layout);
  const hasChat = (g) => g.tabs.some((t) => M.kindOf(t) === "chat");
  const group = all.find((g) => g.id === layout.focus && hasChat(g)) || all.find(hasChat) || all[0];
  return byGroup.get(group.id) || null;
}

// Gives every group a slot. A slot keeps its group, so a group's page is never moved in the document.
function assign() {
  const all = M.groups(layout);
  for (const [gid, slot] of byGroup) {
    if (all.some((g) => g.id === gid)) continue;
    byGroup.delete(gid);
    for (const view of [slot.chat, slot.note, slot.bar]) view?.reset();
    slot.gid = null;
    slot.shownTab = null;
    slot.el.remove();
  }
  for (const group of all) {
    if (byGroup.has(group.id)) continue;
    const slot = pool.find((s) => !s.gid) || addSlot();
    slot.gid = group.id;
    byGroup.set(group.id, slot);
  }
  // Only the slots that are not in the document are put in, before the next one in leaf order that is.
  let next = dropBox;
  for (let i = all.length - 1; i >= 0; i -= 1) {
    const slot = byGroup.get(all[i].id);
    if (slot.el.parentNode !== root) root.insertBefore(slot.el, next);
    next = slot.el;
  }
}

// --- drawing ----------------------------------------------------------------------------------------

function place(element, box) {
  for (const [name, value] of Object.entries(box)) element.style.setProperty(`--dk-${name}`, String(value));
}

const unplace = (element) => { for (const name of ["x", "y", "w", "h"]) element.style.removeProperty(`--dk-${name}`); };

function render() {
  if (!root) return;
  const was = docked;
  docked = roomy() && !M.isPlain(layout);
  assign();
  root.toggleAttribute("data-docked", docked);
  root.toggleAttribute("data-plain", !docked);
  const all = M.groups(layout);
  const boxes = new Map(M.rects(layout).map((r) => [r.id, r]));
  const only = docked ? null : plainSlot();
  all.forEach((group, i) => {
    const slot = byGroup.get(group.id);
    const box = boxes.get(group.id);
    slot.el.hidden = docked ? !box : slot !== only;
    slot.el.toggleAttribute("data-front", group.id === layout.focus || slot === only);
    if (docked && box) place(slot.el, { x: box.x, y: box.y, w: box.w, h: box.h });
    else unplace(slot.el);
    if (docked) {
      slot.el.setAttribute("role", "group");
      slot.el.setAttribute("aria-label", groupLabel(i + 1, all.length));
      slot.body.setAttribute("role", "tabpanel");
    } else {
      slot.el.removeAttribute("role");
      slot.el.removeAttribute("aria-label");
      slot.body.removeAttribute("role");
    }
    // The single panel looks as it did: no menu button until there is something to arrange.
    slot.menu.hidden = !(document.documentElement.getAttribute("data-mode") === "desktop" && (docked || (roomy() && group.tabs.length > 1)));
    if (i === 0) slot.strip.id = "tabstrip";
    else slot.strip.removeAttribute("id");
  });
  drawSeams();
  if (!docked) hideDrop();
  bindKeys(roomy());
  paint();
  if (was !== docked) app.presentation?.(docked);
}

// Bars and views of the groups on screen; one that is hidden is painted when it comes back.
export function paint() {
  if (!root || !ready) return;
  for (const slot of byGroup.values()) {
    if (slot.el.hidden || !onScreen) { slot.dirty = true; continue; }
    slot.bar ||= views.bar(slot.strip, slot.handle);
    slot.bar.paint();
    const tab = shownTab(slot);
    if (!tab) continue;
    const note = M.kindOf(tab) === "note";
    if (slot.shownTab && slot.shownTab !== tab) {
      if (M.kindOf(slot.shownTab) === "chat") slot.chat?.leave?.();
      else slot.note?.leave?.();
    }
    slot.chatHost.hidden = note;
    slot.noteHost.hidden = !note;
    if (note) paintNote(slot, tab);
    else {
      const fresh = !slot.chat;
      slot.chat ||= views.chat(slot.chatHost, slot.handle);
      slot.chat.select(tab);
      if (fresh || slot.dirty || slot.shownTab !== tab) slot.chat.enter?.();
      slot.chat.paint();
    }
    slot.shownTab = tab;
    slot.dirty = false;
  }
}

function paintNote(slot, tab) {
  slot.note ||= views.note(slot.noteHost, slot.handle);
  slot.note.paint();
}

export function enter() {
  onScreen = true;
  render();
}

export function leave() {
  onScreen = false;
  for (const slot of byGroup.values()) slot.chat?.leave?.();
}

// --- seams ------------------------------------------------------------------------------------------

const percent = (part, pair) => Math.round((part * 100) / pair);

function drawSeams() {
  const list = docked ? M.seams(layout) : [];
  while (seamBoxes.length < list.length) seamBoxes.push(makeSeam(seamBoxes.length));
  seamBoxes.forEach((box, i) => {
    const seam = list[i];
    box.hidden = !seam;
    if (!seam) return;
    const row = seam.dir === "row";
    const pair = seam.max + seam.min;
    box.setAttribute("aria-orientation", row ? "vertical" : "horizontal");
    box.setAttribute("aria-valuemin", String(percent(seam.min, pair)));
    box.setAttribute("aria-valuemax", String(percent(seam.max, pair)));
    box.setAttribute("aria-valuenow", String(percent(seam.now, pair)));
    place(box, row ? { x: seam.x, y: seam.y, w: 0, h: seam.len } : { x: seam.x, y: seam.y, w: seam.len, h: 0 });
  });
}

// True when the new sizes would push a group under the smallest that can be used (and it was not already).
function tooSmall(next) {
  const box = host.getBoundingClientRect();
  if (!box.width || !box.height) return false;
  const size = (l) => M.rects({ ...l, max: null }).map((r) => [r.id, (r.w * box.width) / 1000, (r.h * box.height) / 1000]);
  const before = new Map(size(layout).map(([id, w, hh]) => [id, [w, hh]]));
  return size(next).some(([id, w, hh]) => {
    const old = before.get(id);
    return (w < MIN_W && (!old || w < old[0])) || (hh < MIN_H && (!old || hh < old[1]));
  });
}

function sizeTo(next) {
  if (next === layout || tooSmall(next)) return;
  layout = next;
  render();
  save();
}

function makeSeam(at) {
  const box = h("div", { class: "dk-seam", role: "separator", tabindex: "0", "aria-label": WORDS.seam, "data-key": `dk-seam-${at}` });
  root.insertBefore(box, dropBox);
  const seam = () => M.seams(layout)[at];
  box.addEventListener("pointerdown", (e) => {
    const found = seam();
    if (e.button !== 0 || !found) return;
    e.preventDefault();
    const start = layout, row = found.dir === "row";
    const whole = root.getBoundingClientRect();
    const length = ((row ? whole.width : whole.height) * found.span) / 1000;
    const from = row ? e.clientX : e.clientY;
    const off = new AbortController();
    box.setPointerCapture(e.pointerId);
    root.setAttribute("data-resizing", found.dir);
    box.addEventListener("pointermove", (move) => {
      if (!length) return;
      const delta = (((row ? move.clientX : move.clientY) - from) * 1000) / length;
      sizeTo(M.resize(start, found.path, found.index, delta));
    }, { signal: off.signal });
    const end = () => { off.abort(); root.removeAttribute("data-resizing"); };
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) box.addEventListener(name, end, { signal: off.signal });
  });
  box.addEventListener("keydown", (e) => {
    const found = seam();
    if (!found || e.ctrlKey || e.metaKey || e.altKey) return;
    const back = found.dir === "row" ? "ArrowLeft" : "ArrowUp", ahead = found.dir === "row" ? "ArrowRight" : "ArrowDown";
    const delta = { [back]: -STEP, [ahead]: STEP, Home: -1000, End: 1000 }[e.key];
    if (delta !== undefined) sizeTo(M.resize(layout, found.path, found.index, delta));
    else if (e.key === "Enter") sizeTo(M.equalize(layout, found.path));
    else return;
    e.preventDefault();
  });
  box.addEventListener("dblclick", () => { const found = seam(); if (found) sizeTo(M.equalize(layout, found.path)); });
  return box;
}

// --- the drop indicator -------------------------------------------------------------------------------

// Over the half (edge zones) or the whole (centre) of a group, with its words.
export function showDrop(gid, zone, fromTree = false) {
  const box = M.rects(layout).find((r) => r.id === gid);
  if (!box) return hideDrop();
  const half = { left: [0, 0, 0.5, 1], right: [0.5, 0, 0.5, 1], top: [0, 0, 1, 0.5], bottom: [0, 0.5, 1, 0.5], center: [0, 0, 1, 1] }[zone];
  place(dropBox, { x: box.x + box.w * half[0], y: box.y + box.h * half[1], w: box.w * half[2], h: box.h * half[3] });
  dropBox.textContent = DROP_WORDS[zone === "center" ? (fromTree ? "open" : "move") : zone];
  dropBox.hidden = false;
}

export function hideDrop() {
  dropBox.hidden = true;
}

// Only drags begun on this page can open a project item. Never navigate to a path from a drop payload.
let treeTab = null;
function wireDrops() {
  document.addEventListener("dragstart", (event) => {
    treeTab = null;
    const row = event.target.closest?.(".ex-row[data-kind=chat],.ex-row[data-kind=pinned]");
    if (row && app.state.chats?.nodes.some((n) => n.id === row.dataset.id && n.type === "chat")) treeTab = row.dataset.id;
  }, true);
  document.addEventListener("dragend", () => { treeTab = null; endPreview(); });
  host.addEventListener("dragover", (event) => {
    if (!treeTab || !preview(event.clientX, event.clientY, true)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
  });
  host.addEventListener("dragleave", (event) => {
    if (!host.contains(event.relatedTarget)) endPreview();
  });
  host.addEventListener("drop", (event) => {
    if (!treeTab) return;
    event.preventDefault();
    const target = preview(event.clientX, event.clientY, true);
    const tab = treeTab;
    treeTab = null;
    endPreview();
    if (target) command("drop", { tab, ...target });
  });
}

export function preview(x, y, fromTree = false) {
  if (roomy() && onScreen) {
    for (const [group, slot] of byGroup) {
      if (!slot.handle.shown()) continue;
      const r = (docked ? slot.el : host).getBoundingClientRect();
      if (x < r.left || y < r.top || x >= r.right || y >= r.bottom) continue;
      const zone = M.zoneAt(r.width, r.height, x - r.left, y - r.top);
      root.setAttribute("data-dragging", "");
      showDrop(group, zone, fromTree);
      return { group, zone };
    }
  }
  endPreview();
  return null;
}

export function endPreview() {
  root.removeAttribute("data-dragging");
  hideDrop();
}

// --- the layout changes -------------------------------------------------------------------------------

// Persist the active project's layout immediately. uiprefs batches the disk writes.
function save() {
  const value = M.serialize(layout);
  const text = JSON.stringify(value);
  if (text === stored) return;
  stored = text;
  app.setPref("dock", value);
}

const say = (line) => { said.textContent = line; };

// Takes a new layout. `address`: a person's doing, so the front tab gets the address; `write`: false when app.js is
// about to change the set of chats itself. False when nothing changed.
function act(next, { address = false, write = true } = {}) {
  if (next === layout) return false;
  const before = layout;
  layout = next;
  render();
  save();
  if (write && M.chats(before).join() !== M.chats(next).join()) app.writeTabs(M.chats(next));
  if (address && M.front(before) !== M.front(next)) app.showFront(M.front(next));
  return true;
}

// The open chats changed (app.js writeTabs, also from another window).
export function syncTabs(list) {
  if (act(M.reconcile(layout, list.filter((cid) => !closing.has(cid))), { write: false })) return;
  paint();
}

// route(): the tab is shown where it is, else opened in the front group.
export function reveal(tab) {
  if (M.find(layout, tab)) return act(M.activate(layout, tab), { write: false }) || (paint(), false);
  const shown = M.front(layout);
  const next = M.kindOf(tab) === "note" && M.kindOf(shown) === "note" ? M.replace(layout, shown, tab) : M.open(layout, tab);
  if (next === layout) toast(M.kindOf(tab) === "note" ? WORDS.tooManyNotes : WORDS.tooManyChats);
  return act(next, { write: false });
}

export function replace(from, to) {
  act(M.replace(layout, from, to), { write: false });
}

export function showing(cid) {
  return [...byGroup.values()].some((slot) => slot.handle.shown() && shownTab(slot) === cid);
}

// The chat views on screen (app.js keeps each one's conversation up to date).
export function slots() {
  return [...byGroup.values()].filter((s) => s.chat && s.handle.shown() && M.kindOf(shownTab(s) || "n:") === "chat").map((s) => s.chat);
}

// The keyboard goes to the group in front: its composer, else its body.
function focusFront() {
  const slot = byGroup.get(layout.focus);
  if (!slot || slot.el.hidden) return;
  const view = M.kindOf(shownTab(slot) || "") === "note" ? slot.note : slot.chat;
  if (view?.focus) view.focus();
  else slot.body.focus({ preventScroll: true });
}

function touched(target) {
  if (!docked) return;
  const element = target.closest?.(".dk-group");
  const slot = element && pool.find((s) => s.el === element);
  if (slot?.gid) act(M.focusGroup(layout, slot.gid), { address: true });
}

// --- commands -----------------------------------------------------------------------------------------

const number = (gid) => M.groups(layout).findIndex((g) => g.id === gid) + 1;
const groupOf = (tab) => M.find(layout, tab)?.group.id;

// Why a split or a placement was refused.
function refusal(tab, gid) {
  const target = M.groups(layout).find((g) => g.id === gid);
  if (M.groups(layout).length >= M.MAX_GROUPS) return WORDS.tooMany;
  if (target?.tabs.length === 1 && target.tabs[0] === tab) return WORDS.onlyTab;
  if (!M.find(layout, tab)) return M.kindOf(tab) === "note" ? WORDS.tooManyNotes : WORDS.tooManyChats;
  return WORDS.narrow;
}

function splitTo(tab, gid, side) {
  if (!roomy()) { toast(WORDS.narrow); return false; }
  const next = M.split(layout, tab, gid, side);
  if (next === layout) { toast(refusal(tab, gid)); return false; }
  if (tooSmall(next)) { toast(WORDS.narrow); return false; }
  act(next, { address: true });
  say(side === "right" ? WORDS.saidRight : side === "bottom" ? WORDS.saidDown : saidPlaced(number(next.focus)));
  focusFront();
  return true;
}

function closeChats(next, tabs) {
  const chats = tabs.filter((t) => M.kindOf(t) === "chat");
  if (!act(next, { write: false })) return false;
  for (const cid of chats) closing.add(cid);
  try {
    for (const cid of chats) app.tabs.close(cid);
  } finally {
    closing.clear();
  }
  app.showFront(M.front(layout));
  focusFront();
  return true;
}

function placeIn(tab, gid) {
  const found = M.find(layout, tab);
  const next = found ? M.move(layout, tab, { group: gid }) : M.open(layout, tab, { group: gid });
  if (next === layout) {
    if (!found) toast(refusal(tab, gid));
    return false;
  }
  act(next, { address: true });
  say(saidPlaced(number(next.focus)));
  focusFront();
  return true;
}

const COMMANDS = {
  beside: ({ tab }) => {
    const right = M.split(layout, tab, layout.focus, "right");
    return splitTo(tab, layout.focus, tooSmall(right) ? "bottom" : "right");
  },
  splitRight: ({ tab = M.front(layout) } = {}) => splitTo(tab, groupOf(tab) || layout.focus, "right"),
  splitDown: ({ tab = M.front(layout) } = {}) => splitTo(tab, groupOf(tab) || layout.focus, "bottom"),
  drop: ({ tab, group, zone }) => (zone === "center" ? placeIn(tab, group) : splitTo(tab, group, zone)),
  moveTo: ({ tab, n }) => { const group = M.groups(layout)[n - 1]; return !!group && placeIn(tab, group.id); },
  reorder: ({ tab, index }) => act(M.move(layout, tab, { group: groupOf(tab), index })),
  focus: ({ n }) => {
    const next = M.focusNth(layout, n);
    if (!M.groups(layout)[n - 1]) return false;
    act(next, { address: true });
    say(groupName(n));
    focusFront();
    return true;
  },
  next: () => act(M.cycle(layout, 1), { address: true }) && (focusFront(), true),
  prev: () => act(M.cycle(layout, -1), { address: true }) && (focusFront(), true),
  close: ({ tab = M.front(layout) } = {}) => closeChats(M.close(layout, tab), [tab]),
  closeOthers: ({ tab = M.front(layout) } = {}) => {
    const group = M.find(layout, tab)?.group;
    return !!group && closeChats(M.closeOthers(layout, tab), group.tabs.filter((t) => t !== tab));
  },
  closeGroup: ({ group = layout.focus } = {}) => {
    const found = M.groups(layout).find((g) => g.id === group);
    if (!found || !closeChats(M.closeGroup(layout, group), found.tabs)) return false;
    say(WORDS.saidClosed);
    return true;
  },
  max: ({ group = layout.focus } = {}) => {
    if (!act(M.toggleMax(layout, group), { address: true })) return false;
    say(layout.max ? WORDS.saidMax : WORDS.saidRestore);
    focusFront();
    return true;
  },
  equalize: () => {
    let next = layout;
    for (const seam of M.seams({ ...layout, max: null })) next = M.equalize(next, seam.path);
    return act(next);
  },
  preset: ({ name }) => act(M.preset(layout, name), { address: true }) && (focusFront(), true),
};

// Menus, keys and drag all end here.
export function command(name, arg) {
  return Object.hasOwn(COMMANDS, name) ? COMMANDS[name](arg || {}) : false;
}

// --- menus --------------------------------------------------------------------------------------------

// The rows the dock adds to a tab's menu (tabs.js puts them among its own). `닫기`, `다른 탭 닫기` are the bar's.
export function tabMenuItems(tab) {
  if (document.documentElement.getAttribute("data-mode") !== "desktop" || !roomy()) return [];
  const all = M.groups(layout);
  const from = groupOf(tab);
  const others = all.map((g, i) => ({ id: g.id, n: i + 1 })).filter((g) => g.id !== from);
  return [
    { label: WORDS.splitRight, onSelect: () => command("splitRight", { tab }) },
    { label: WORDS.splitDown, onSelect: () => command("splitDown", { tab }) },
    others.length && { label: WORDS.moveOther, onSelect: () => {
      const slot = byGroup.get(from);
      if (slot) openMenu(slot.menu, others.map((g) => ({ label: groupName(g.n), onSelect: () => command("moveTo", { tab, n: g.n }) })));
    } },
  ].filter(Boolean);
}

function groupMenu(slot) {
  const all = M.groups(layout);
  const gid = slot.gid;
  const heading = (label) => ({ label, disabled: true });
  if (!docked) {
    openMenu(slot.menu, [heading(WORDS.widen)]);
    return;
  }
  openMenu(slot.menu, [
    { label: layout.max === gid ? WORDS.restore : WORDS.maximise, hint: "Alt+Shift+M", disabled: all.length < 2,
      onSelect: () => command("max", { group: gid }) },
    { label: WORDS.equalize, disabled: all.length < 2, onSelect: () => command("equalize") },
    { label: WORDS.closeGroup, disabled: all.length < 2, onSelect: () => command("closeGroup", { group: gid }) },
    "sep",
    { label: WORDS.splitRight, hint: "Ctrl+\\", onSelect: () => command("splitRight") },
    { label: WORDS.splitDown, onSelect: () => command("splitDown") },
    "sep",
    heading(WORDS.arrange),
    ...[["1", WORDS.one], ["2", WORDS.two], ["3", WORDS.three], ["grid", WORDS.grid]]
      .map(([name, label]) => ({ label, onSelect: () => command("preset", { name }) })),
    "sep",
    heading(WORDS.goTo),
    ...all.map((g, i) => ({ label: `${groupName(i + 1)} (Alt+Shift+${i + 1})`, radio: true, checked: g.id === layout.focus,
      onSelect: () => command("focus", { n: i + 1 }) })),
  ]);
}

// --- keys ----------------------------------------------------------------------------------------------

// `code`, not `key`: also with a Korean keyboard. Ctrl+W, Ctrl+Tab and Ctrl+1..8 reach the page only in the desktop
// window; the Alt forms always do (Alt+W, Alt+, and Alt+. are app.js's tabKey).
function onKey(e) {
  if (e.isComposing || e.defaultPrevented || document.querySelector("dialog[open]")) return;
  const mod = (e.ctrlKey || e.metaKey) && !e.altKey;
  const digit = /^Digit([1-6])$/.exec(e.code)?.[1];
  let run = null;
  if (mod && !e.shiftKey && e.code === "Backslash") run = () => command("splitRight");
  else if (!docked) return;
  else if (mod && !e.shiftKey && digit) run = () => command("focus", { n: Number(digit) });
  else if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey && digit) run = () => command("focus", { n: Number(digit) });
  else if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey && e.code === "KeyM") run = () => command("max");
  else if (e.ctrlKey && !e.altKey && !e.metaKey && e.code === "Tab") run = () => command(e.shiftKey ? "prev" : "next");
  else if (mod && !e.shiftKey && e.code === "KeyW") run = () => { if (!e.repeat) command("close"); };
  if (!run || !onScreen) return;
  e.preventDefault();
  run();
}

// Bound while the window has room to dock (Ctrl+\ is how the first split is made).
function bindKeys(on) {
  if (on && !keys) {
    keys = new AbortController();
    document.addEventListener("keydown", onKey, { signal: keys.signal });
  } else if (!on && keys) {
    keys.abort();
    keys = null;
  }
}
