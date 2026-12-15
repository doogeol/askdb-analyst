// The conversation explorer (design §4): one element, shown in the side panel or in the drawer.
// The tree is updated row by row, never rebuilt, so that a poll cannot take away the keyboard
// position, a rename that is being typed, a drag or a running spinner.
import { h, icon, fill, btn, busy, toast, skeleton, openDialog, confirmDialog, iconButton, openMenu, mark, downloadFrom } from "./ui.js";
import { openChatShare } from "./wikishare.js";

const TYPE = "application/x-askdb-node";
const MAX_DEPTH = 6;  // folders inside folders
const MAX_TITLE = 80;
const names = new Intl.Collator("ko");

let app = null;
let el = null;  // the one explorer element and its parts
const rows = new Map();  // "p-<id>" (pinned) and "t-<id>" (tree) -> row element

const ui = {
  project: null,
  expanded: new Set(),
  focus: { p: null, t: null },  // roving tabindex: the last focused row of each tree
  revealed: null,  // the open conversation whose folders were already opened
  renaming: null,  // { key, id, input, started }
  titles: new Map(),  // id -> new title, while the rename is on its way
  query: "",
  searchOpen: false,  // the search field under the heading (always there in the drawer)
  found: null,  // { q, rev, hits, error }
  asked: 0,
  searching: false,
  timer: null,
  drag: null,  // id of the node being dragged in this window
  hover: null,  // { id, timer } of a closed folder under the pointer
  touch: false,
  painting: false,
};

export function init(given) {
  app = given;
}

export function mount(parent) {
  el ||= build();
  if (el.root.parentNode !== parent) {
    ui.painting = true;  // moving it blurs a rename in progress, which must not end it
    parent.append(el.root);
    ui.painting = false;
    if (ui.renaming) ui.renaming.started = false;  // and takes the keyboard again
  }
  paint();
}

// --- the nodes ----------------------------------------------------------------------------------

const newest = (a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0);
const byName = (a, b) => names.compare(a.title, b.title) || (a.id < b.id ? -1 : 1);

function model() {
  const nodes = app.state.chats?.nodes || [];
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const kids = new Map();
  for (const node of nodes) {
    const parent = byId.get(node.parent)?.type === "folder" ? node.parent : null;
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(node);
  }
  for (const list of kids.values()) {
    list.sort((a, b) => (a.type !== b.type ? (a.type === "folder" ? -1 : 1) : a.type === "folder" ? byName(a, b) : newest(a, b)));
  }
  return { nodes, byId, kids, children: (id) => kids.get(id) || [] };
}

const title = (node) => ui.titles.get(node.id) ?? node.title;

// The folder itself and those above it, nearest first.
function chain(m, id) {
  const found = [];
  for (let node = m.byId.get(id); node && !found.includes(node.id); node = m.byId.get(node.parent)) found.push(node.id);
  return found;
}

const height = (m, id) => 1 + Math.max(0, ...m.children(id).filter((n) => n.type === "folder").map((n) => height(m, n.id)));

// May the node go into `target` (a folder id, or null for the root)?
function canMove(m, id, target) {
  const node = m.byId.get(id);
  if (!node || (node.parent ?? null) === target) return false;
  if (target !== null && m.byId.get(target)?.type !== "folder") return false;
  if (node.type !== "folder") return true;
  const above = chain(m, target);
  return !above.includes(id) && above.length + height(m, id) <= MAX_DEPTH;
}

const chatsUnder = (m, id) => m.children(id)
  .reduce((sum, n) => sum + (n.type === "chat" ? 1 : chatsUnder(m, n.id)), 0);

const subtree = (m, id) => [id, ...m.children(id).flatMap((n) => subtree(m, n.id))];

// --- requests -----------------------------------------------------------------------------------

// One change on the server; the caller's `app.base()` is read now, not after a dialog.
const change = (path, method, body, base = app.base()) =>
  app.mutateChats(() => app.api(`${base}/chats${path}`, method, body));

async function attempt(work) {
  try {
    return await work();
  } catch (error) {
    toast(error.message || String(error));
    return null;
  }
}

// --- actions ------------------------------------------------------------------------------------

function saveExpanded(m = model()) {
  if (!app.state.chats?.nodes) return;
  app.setPref("expanded", [...ui.expanded].filter((id) => m.byId.get(id)?.type === "folder"));
}

function setExpanded(id, value) {
  if (value === ui.expanded.has(id)) return;
  if (value) ui.expanded.add(id);
  else ui.expanded.delete(id);
  saveExpanded();
  paint();
}

function reveal(m, folder) {
  const hidden = chain(m, folder).filter((id) => !ui.expanded.has(id));
  if (!hidden.length) return;
  for (const id of hidden) ui.expanded.add(id);
  saveExpanded(m);
}

async function newFolder(parent = null) {
  const project = app.state.id;
  const result = await attempt(() => change("", "POST", { type: "folder", parent }));
  if (!result || project !== app.state.id) return;
  clearSearch();
  if (parent) reveal(model(), parent);
  // It takes the keyboard in the paint where its row first appears.
  ui.renaming = { key: `t-${result.node.id}`, id: result.node.id, input: null, started: false };
  paint();
}

function startRename(key) {
  const id = key.slice(2);
  if (!model().byId.has(id)) return;
  if (ui.renaming) finishRename(false, false);
  ui.renaming = { key, id, input: null, started: false };
  paint();
}

function renameInput(value) {
  const input = h("input", { type: "text", class: "ex-rename", name: "ex-rename", maxlength: String(MAX_TITLE), value,
    autocomplete: "off", spellcheck: "false", "aria-label": "새 이름" });
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();  // arrows and Delete belong to the text
    if (e.isComposing || e.keyCode === 229) return;  // Korean input: Enter ends the syllable first
    if (e.key === "Enter") { e.preventDefault(); finishRename(true, true); }
    if (e.key === "Escape") { e.preventDefault(); finishRename(false, true); }  // not the drawer
  });
  input.addEventListener("input", () => input.removeAttribute("aria-invalid"));
  input.addEventListener("blur", () => {
    // Moved by a repaint, or the window lost focus: still editing.
    if (ui.painting || document.activeElement === input || ui.renaming?.input !== input) return;
    finishRename(true, false);
  });
  return input;
}

async function finishRename(keep, refocus) {
  const editing = ui.renaming;
  if (!editing) return;
  const node = model().byId.get(editing.id);
  const value = (editing.input?.value ?? "").trim();
  if (keep && !value && refocus) {  // Enter on nothing: say why and stay
    editing.input.setAttribute("aria-invalid", "true");
    toast(`제목은 1~${MAX_TITLE}자여야 합니다.`);
    return;
  }
  ui.renaming = null;
  const changed = keep && node && value && value !== node.title;
  if (changed) ui.titles.set(editing.id, value);
  paint();
  if (refocus) rows.get(editing.key)?.focus();
  if (!changed) return;
  await attempt(() => change(`/${editing.id}`, "PATCH", { title: value }));
  if (ui.titles.get(editing.id) === value) ui.titles.delete(editing.id);
  paint();
}

const togglePin = (node) => attempt(() => change(`/${node.id}`, "PATCH", { pinned: !node.pinned }));

async function moveTo(id, target, base = app.base()) {
  if (target) reveal(model(), target);
  await change(`/${id}`, "PATCH", { parent: target }, base);
  paint();
}

function exportChat(id) {
  const link = h("a", { href: app.exportUrl(id), download: true, hidden: true });
  el.root.append(link);
  link.click();
  link.remove();
}

async function remove(id) {
  const m = model();
  const node = m.byId.get(id);
  if (!node) return;
  const base = app.base();
  const folder = node.type === "folder";
  const yes = await confirmDialog({
    title: folder ? "폴더 삭제" : "대화 삭제",
    text: folder ? `‘${title(node)}’ 폴더와 안의 대화 ${chatsUnder(m, id)}개를 삭제할까요?`
      : `‘${title(node)}’ 대화를 삭제할까요? 질문 ${node.count || 0}개가 지워집니다.`,
    ok: "삭제", danger: true,
  });
  if (!yes) return;
  // The row that gets the keyboard afterwards.
  const gone = new Set(subtree(m, id));
  const shown = visibleRows();
  const at = shown.findIndex((row) => row.dataset.id === id);
  const stays = (row) => !gone.has(row.dataset.id);
  const next = at < 0 ? null : shown.slice(at + 1).find(stays) || shown.slice(0, at).reverse().find(stays);
  const result = await attempt(() => change(`/${id}`, "DELETE", undefined, base));
  if (result && next?.isConnected) next.focus();
}

function moveDialog(id) {
  const m = model();
  const node = m.byId.get(id);
  if (!node) return;
  const base = app.base();
  const current = node.parent ?? null;
  let target = current;
  const ok = h("button", { type: "submit", class: "btn primary", disabled: true }, "이동");
  const option = (folder, level) => {
    const value = folder?.id ?? null;
    const here = value === current;
    const radio = h("input", { type: "radio", name: "ex-target", checked: here, autofocus: here,
      disabled: !here && !canMove(m, id, value),
      onchange: () => { target = value; ok.disabled = target === current; } });
    const row = h("label", { class: "ex-pick" }, radio, icon("folder"),
      h("span", { class: "ex-pickname" }, folder ? title(folder) : "루트"),
      here && h("span", { class: "ex-here" }, "현재 위치"));
    row.style.paddingInlineStart = `${8 + level * 16}px`;
    return row;
  };
  const options = (parent, level) => m.children(parent).filter((n) => n.type === "folder")
    .flatMap((folder) => [option(folder, level), ...options(folder.id, level + 1)]);
  const dialog = openDialog({
    title: "이동",
    body: [h("p", { class: "ex-moving" }, `‘${title(node)}’ 을(를) 옮길 위치를 고르세요.`),
      h("div", { class: "ex-picker", role: "radiogroup", "aria-label": "옮길 위치" }, option(null, 0), options(null, 1))],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (target === current) return;
      busy(ok, () => moveTo(id, target, base)).then(dialog.close, dialog.setError);
    },
  });
}

// --- menus --------------------------------------------------------------------------------------

const emptyItems = () => [
  { label: "새 대화", icon: "plus", onSelect: () => app.newChat(null) },
  { label: "새 폴더", icon: "folder-plus", onSelect: () => newFolder(null) },
];

function nodeItems(m, node, key) {
  const id = node.id;
  const rename = { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => startRename(key) };
  const move = { label: "이동…", icon: "move", onSelect: () => moveDialog(id) };
  const erase = { label: "삭제", icon: "trash", hint: "Del", danger: true, onSelect: () => remove(id) };
  if (node.type === "folder") {
    return [
      { label: "여기에 새 대화", icon: "plus", onSelect: () => { reveal(model(), id); paint(); app.newChat(id); } },
      { label: "새 폴더", icon: "folder-plus", disabled: chain(m, id).length >= MAX_DEPTH, onSelect: () => newFolder(id) },
      "sep", rename, move, "sep", erase,
    ];
  }
  return [
    { label: "열기", icon: "chat", onSelect: () => app.openChat(id) },
    { label: "새 창에서 열기", icon: "window", onSelect: () => app.openWindow(id) },
    "sep", rename,
    { label: node.pinned ? "고정 해제" : "고정", icon: "pin", onSelect: () => togglePin(node) },
    move,
    { label: "공유…", icon: "export", onSelect: () => openChatShare(app, id) },
    { label: "Markdown으로 내보내기", icon: "export", onSelect: () => exportChat(id) },
    app.hasExcel() && { label: "엑셀로 내보내기", icon: "export", onSelect: () => downloadFrom(app.excelUrl(id), "askdb.xlsx") },
    "sep", erase,
  ];
}

// A row as anchor is always given a position, below it when there is no pointer.
const below = (element) => {
  const box = element.getBoundingClientRect();
  return { x: box.left + 24, y: box.bottom };
};

function rowMenu(row, anchor = row, at = anchor === row ? below(row) : undefined) {
  const m = model();
  const node = m.byId.get(row.dataset.id);
  if (node) openMenu(anchor, nodeItems(m, node, row.dataset.row), at ? { at } : {});
}

// --- search -------------------------------------------------------------------------------------

const isSearching = () => [...ui.query].length >= 2;

function clearSearch() {
  clearTimeout(ui.timer);
  ui.asked += 1;
  Object.assign(ui, { query: "", found: null, searching: false, timer: null });
  el.input.value = "";
}

// The ⌕ button of the heading shows or hides the field; hiding it ends the search.
function toggleSearch() {
  if (ui.searchOpen || el.input.value) {
    clearSearch();
    ui.searchOpen = false;
    paint();
    el.search.focus();
    return;
  }
  ui.searchOpen = true;
  paint();
  el.input.focus();
}

function typed() {
  const query = el.input.value.trim();
  if (query === ui.query) { paint(); return; }
  ui.query = query;
  clearTimeout(ui.timer);
  ui.asked += 1;  // an answer on its way is for an old text
  ui.searching = false;
  ui.timer = isSearching() ? setTimeout(search, 250) : null;
  if (!isSearching()) ui.found = null;
  paint();
}

async function search() {
  clearTimeout(ui.timer);
  ui.timer = null;
  if (!isSearching()) return;
  const turn = ++ui.asked;
  const q = ui.query;
  const rev = app.state.chats?.rev;
  ui.searching = true;
  let found;
  try {
    const data = await app.api(`${app.base()}/chats/search?q=${encodeURIComponent(q)}`);
    found = { q, rev, hits: data.hits };
  } catch (error) {
    found = { q, rev, hits: [], error: error.message };
    if (turn === ui.asked) toast(error.message);
  }
  if (turn !== ui.asked) return;
  ui.searching = false;
  ui.found = found;
  paint();
}

function hitRow(hit, i) {
  const message = hit.entry !== null && hit.entry !== undefined;
  return h("button", { type: "button", class: "ex-hit", "data-key": `ex-hit-${hit.chat}-${hit.entry ?? "title"}`,
    "data-hit": String(i), onclick: () => app.openChat(hit.chat, message ? { entry: hit.entry } : {}) },
    icon("chat"),
    h("span", { class: "ex-hittext" },
      h("span", { class: "ex-hittitle", title: hit.title }, message ? hit.title : mark(hit.before, hit.match, hit.after)),
      message && h("span", { class: "ex-snippet" }, mark(hit.before, hit.match, hit.after))));
}

function paintResults() {
  const { found } = ui;
  const waiting = !found || found.q !== ui.query;
  const hits = found?.hits || [];
  let note = null;
  if (!hits.length) {
    note = waiting ? "검색 중…" : found.error || `‘${ui.query}’ 가 들어간 대화가 없습니다.`;
  }
  const signature = JSON.stringify([note, hits]);
  if (el.results.dataset.signature !== signature) {
    el.results.dataset.signature = signature;
    fill(el.results, note && h("p", { class: "ex-note" }, note), hits.map(hitRow));
  }
  const said = waiting ? "" : hits.length ? `검색 결과 ${hits.length}개` : note;
  if (el.status.textContent !== said) el.status.textContent = said;
}

// --- rows ---------------------------------------------------------------------------------------

const set = (element, name, value) => {
  if (value === null) element.removeAttribute(name);
  else if (element.getAttribute(name) !== value) element.setAttribute(name, value);
};

function makeRow(key) {
  const id = key.slice(2);
  const kind = icon("chat", "ex-kind");
  const row = h("div", { class: "ex-row", role: "treeitem", tabindex: "-1", "data-key": `ex-${key}`, "data-row": key, "data-id": id },
    h("span", { class: "ex-chev" }, icon("chev")),
    kind,
    h("span", { class: "ex-title" }),
    h("span", { class: "ex-state", "aria-hidden": "true", hidden: true }),
    h("button", { type: "button", class: "ex-more", tabindex: "-1" }, icon("more")));
  rows.set(key, row);
  return row;
}

function updateRow(m, key, node, level, position, size) {
  const row = rows.get(key) || makeRow(key);
  const folder = node.type === "folder";
  const open_ = folder && ui.expanded.has(node.id);
  const name = title(node);
  const running = folder ? null : app.busyChat(node.id);
  const unread = !folder && app.isUnseen(node);  // the server's rule, as on the tabs
  const failed = unread && node.last === "error";
  const stopped = unread && node.last === "stopped";
  const selected = !folder && node.id === app.state.cid;
  const editing = ui.renaming?.key === key ? ui.renaming : null;
  const queued = running?.phase === "queued";
  // Glyph and word, never a colour alone (design 2.4); the short word is shown, the longer one is the name.
  const [shape, word, status] = running ? (queued ? ["queue", "대기", "대기 중"] : ["spin", "답변 중", "답변 중"])
    : failed ? ["fail", "실패", "실패"] : stopped ? ["stop", "중지됨", "중지됨"]
      : unread ? ["dot", "새 답", "새 답변"] : ["", "", null];

  set(row, "aria-level", String(level));
  set(row, "aria-posinset", String(position));
  set(row, "aria-setsize", String(size));
  set(row, "aria-expanded", folder ? String(open_) : null);
  set(row, "aria-selected", String(selected));
  set(row, "aria-label", status ? `${name}, ${status}` : name);
  set(row, "draggable", app.state.mode === "desktop" && !editing ? "true" : null);
  row.style.paddingInlineStart = `${4 + (level - 1) * 16}px`;
  row.style.setProperty("--ex-depth", String(level - 1));
  row.classList.toggle("is-folder", folder);
  row.classList.toggle("is-new", unread && !failed && !stopped);
  set(row.querySelector(".ex-kind use"), "href", `#i-${folder ? (open_ ? "folder-open" : "folder") : "chat"}`);

  const label = row.querySelector(".ex-title");
  if (label.textContent !== name) label.textContent = name;
  set(label, "title", name);
  label.hidden = !!editing;
  if (editing) {
    editing.input ||= renameInput(name);
    if (editing.input.parentNode !== row) label.after(editing.input);
  }
  for (const input of row.querySelectorAll(".ex-rename")) if (input !== editing?.input) input.remove();

  const state = row.querySelector(".ex-state");
  if (state.dataset.shape !== shape) {
    state.dataset.shape = shape;
    const glyph = { spin: () => h("span", { class: "ex-spin" }), dot: () => h("span", { class: "ex-dot" }),
      fail: () => icon("warn", "ex-fail"), queue: () => icon("queue", "ex-queue"), stop: () => icon("stop", "ex-sq") }[shape];
    fill(state, glyph && h("span", { class: "ex-glyph" }, glyph()), glyph && h("span", { class: "ex-word" }, word));
    state.hidden = !shape;
  }
  set(state, "title", status);
  set(row.querySelector(".ex-more"), "aria-label", `${name} 메뉴`);
  return row;
}

// Puts `wanted` into `box` in order. The focused or dragged row is never moved (moving an element
// takes its focus and ends its drag): the others are arranged around it.
function arrange(box, wanted) {
  const keep = new Set(wanted);
  for (const child of [...box.children]) if (!keep.has(child)) child.remove();
  const held = wanted.findIndex((row) => row.parentNode === box
    && (row.dataset.id === ui.drag || row.contains(document.activeElement)));
  let next = null;
  for (let i = wanted.length - 1; i >= 0; i -= 1) {
    const row = wanted[i];
    if (i !== held && (row.parentNode !== box || row.nextSibling !== next)) box.insertBefore(row, next);
    if (i === held) {
      // Whatever still stands after the held row but belongs before it moves up.
      while (row.nextSibling !== next) box.insertBefore(row.nextSibling, row);
    }
    next = row;
  }
}

function rove(box, tree) {
  const list = [...box.children];
  if (!list.length) return;
  const find = (id) => id && list.find((row) => row.dataset.id === id);
  const stop = find(ui.focus[tree]) || find(app.state.cid) || list[0];
  for (const row of list) set(row, "tabindex", row === stop ? "0" : "-1");
}

function paintTree(m) {
  const pinned = m.nodes.filter((n) => n.type === "chat" && n.pinned).sort(newest);
  const pins = pinned.map((n, i) => updateRow(m, `p-${n.id}`, n, 1, i + 1, pinned.length));
  const tree = [];
  const walk = (parent, level) => {
    const list = m.children(parent);
    list.forEach((node, i) => {
      tree.push(updateRow(m, `t-${node.id}`, node, level, i + 1, list.length));
      if (node.type === "folder" && ui.expanded.has(node.id)) walk(node.id, level + 1);
    });
  };
  walk(null, 1);
  el.pinned.hidden = !pins.length;
  el.treeLabel.hidden = !pins.length;
  arrange(el.pins, pins);
  arrange(el.tree, tree);
  rove(el.pins, "p");
  rove(el.tree, "t");
  const shown = new Set([...pins, ...tree]);
  for (const [key, row] of rows) if (!shown.has(row)) rows.delete(key);
}

const visibleRows = () => (el.trees.hidden ? [] : [...el.pins.children, ...el.tree.children]);

// --- painting -----------------------------------------------------------------------------------

function newProject() {
  clearSearch();
  ui.project = app.state.id;
  const saved = app.state.id ? app.pref("expanded") : null;
  ui.expanded = new Set(Array.isArray(saved) ? saved : []);
  Object.assign(ui, { renaming: null, revealed: null, drag: null, focus: { p: null, t: null }, searchOpen: false });
  ui.titles.clear();
  rows.clear();
  el.pins.replaceChildren();
  el.tree.replaceChildren();
}

export function paint() {
  if (!el || !app || ui.painting) return;
  if (app.state.id !== ui.project) newProject();
  const phone = app.state.mode === "app";
  const field = phone || ui.searchOpen || !!el.input.value;
  el.searchBox.hidden = !field;
  el.search.hidden = phone;
  set(el.search, "aria-expanded", String(field));

  const loaded = !!app.state.chats?.nodes;
  const m = model();
  const searching = isSearching();
  el.clear.hidden = !el.input.value;
  el.results.hidden = !searching;
  el.loading.hidden = searching || loaded;
  el.empty.hidden = searching || !loaded || m.nodes.length > 0;
  el.trees.hidden = searching || !loaded || !m.nodes.length;
  if (!loaded && !el.loading.firstChild) el.loading.append(skeleton());
  if (loaded) el.loading.replaceChildren();

  if (searching) {
    // Renamed, moved or deleted meanwhile: ask again.
    if (ui.found && ui.found.rev !== app.state.chats?.rev && !ui.searching && !ui.timer) ui.timer = setTimeout(search, 250);
    paintResults();
    return;
  }
  el.status.textContent = "";
  if (!loaded) return;

  // Open the folders around the conversation that was just opened.
  const cid = app.state.cid;
  let scrollTo = null;
  if (cid !== ui.revealed) {
    if (m.byId.has(cid)) {
      ui.revealed = cid;
      reveal(m, m.byId.get(cid).parent);
      if (!el.root.contains(document.activeElement)) ui.focus.t = ui.focus.p = null;
      scrollTo = `t-${cid}`;
    } else if (!cid || cid === "new") ui.revealed = cid;  // else: wait until it is in the tree
  }

  const editing = ui.renaming;
  if (editing?.started && !m.byId.has(editing.id)) ui.renaming = null;  // deleted in another window
  const had = el.trees.contains(document.activeElement) ? document.activeElement : null;
  ui.painting = true;
  try {
    paintTree(m);
    if (had?.isConnected && document.activeElement !== had) had.focus({ preventScroll: true });
  } finally {
    ui.painting = false;
  }
  // The focused row went away (deleted elsewhere, folder closed): stay in the tree.
  if (had && !had.isConnected) el.trees.querySelector('[tabindex="0"]')?.focus({ preventScroll: true });

  const rename = ui.renaming;
  if (rename?.input?.isConnected && !rename.started) {
    rename.started = true;
    rename.input.focus();
    rename.input.select();
  }
  if (scrollTo) rows.get(scrollTo)?.scrollIntoView({ block: "nearest" });
}

// --- the keyboard and the pointer ---------------------------------------------------------------

function onTreeKey(e) {
  const row = e.target.closest(".ex-row");
  if (!row || e.target.matches("input")) return;
  const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
  const eraseKey = e.key === "Delete" || (e.key === "Backspace" && e.metaKey);
  if (e.altKey || ((e.ctrlKey || e.metaKey) && !eraseKey)) return;
  if (e.target.matches("button") && (e.key === "Enter" || e.key === " ")) return;  // the ⋯ button itself
  const list = visibleRows();
  const i = list.indexOf(row);
  const id = row.dataset.id;
  const folder = row.classList.contains("is-folder");
  const expanded = row.getAttribute("aria-expanded") === "true";
  const go = (target) => target?.focus();

  if (e.key === "ArrowDown") go(list[i + 1]);
  else if (e.key === "ArrowUp") go(list[i - 1]);
  else if (e.key === "Home") go(list[0]);
  else if (e.key === "End") go(list[list.length - 1]);
  else if (e.key === "ArrowRight") {
    if (folder && !expanded) setExpanded(id, true);
    else if (folder && Number(list[i + 1]?.getAttribute("aria-level")) > Number(row.getAttribute("aria-level"))) go(list[i + 1]);
  } else if (e.key === "ArrowLeft") {
    if (folder && expanded) setExpanded(id, false);
    else {
      const level = Number(row.getAttribute("aria-level"));
      go(list.slice(0, i).reverse().find((r) => Number(r.getAttribute("aria-level")) < level));
    }
  } else if (e.key === "Enter" || e.key === " ") {
    if (folder) setExpanded(id, !expanded);
    else app.openChat(id);
  } else if (e.key === "F2") startRename(row.dataset.row);
  else if (eraseKey) remove(id);
  else if (menuKey) rowMenu(row);
  else return;
  e.preventDefault();
}

function onClick(e) {
  const row = e.target.closest(".ex-row");
  if (!row || e.target.matches("input")) return;
  const more = e.target.closest(".ex-more");
  if (more) { rowMenu(row, more); return; }
  row.focus({ preventScroll: true });  // Safari does not focus on click by itself
  if (row.classList.contains("is-folder")) setExpanded(row.dataset.id, !ui.expanded.has(row.dataset.id));
  else app.openChat(row.dataset.id);
}

function onContextMenu(e) {
  if (e.target.matches("input") || isSearching()) return;  // the platform's own menu
  if (app.state.mode === "app" && ui.touch) { e.preventDefault(); return; }  // long press is not used
  const row = e.target.closest(".ex-row");
  e.preventDefault();
  // A menu key (not a pointer) gives no position: open at the row.
  const at = e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : undefined;
  if (row) {
    row.focus({ preventScroll: true });
    rowMenu(row, row, at);
  } else {
    openMenu(el.scroll, emptyItems(), { at: at || below(row || el.input) });
  }
}

// --- drag and drop (desktop mode) ---------------------------------------------------------------

// Where a drop at this event would put the node: a folder id, null (root) or undefined (nowhere).
function dropTarget(e) {
  const under = e.target.nodeType === 1 ? e.target : e.target.parentElement;
  const row = under.closest(".ex-row");
  if (el.pinned.contains(under)) return undefined;
  if (!row) return null;
  return row.classList.contains("is-folder") ? row.dataset.id : undefined;
}

function noHover() {
  clearTimeout(ui.hover?.timer);
  ui.hover = null;
}

function outline(target) {
  const wanted = target === undefined ? null : target === null ? el.tree : rows.get(`t-${target}`);
  for (const old of el.scroll.querySelectorAll(".ex-drop")) if (old !== wanted) old.classList.remove("ex-drop");
  wanted?.classList.add("ex-drop");
}

function endDrag() {
  noHover();
  outline(undefined);
  ui.drag = null;
}

function onDragStart(e) {
  const row = e.target.closest?.(".ex-row");
  if (!row || app.state.mode !== "desktop") return;
  ui.drag = row.dataset.id;
  e.dataTransfer.setData(TYPE, row.dataset.id);
  e.dataTransfer.effectAllowed = "move";
}

function onDragOver(e) {
  if (!e.dataTransfer.types.includes(TYPE) || el.trees.hidden) return;
  const target = dropTarget(e);
  // A closed folder opens after 600 ms under the pointer.
  const closed = typeof target === "string" && target !== ui.drag && !ui.expanded.has(target) ? target : null;
  if (closed !== (ui.hover?.id ?? null)) {
    noHover();
    if (closed) ui.hover = { id: closed, timer: setTimeout(() => setExpanded(closed, true), 600) };
  }
  // A drag from another window cannot be read before the drop; it is checked then.
  const valid = target !== undefined && (!ui.drag || canMove(model(), ui.drag, target));
  outline(valid ? target : undefined);
  if (!valid) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
}

function onDrop(e) {
  const id = e.dataTransfer.getData(TYPE);
  if (!id) return;
  e.preventDefault();
  const target = dropTarget(e);
  endDrag();
  if (target !== undefined && canMove(model(), id, target)) attempt(() => moveTo(id, target));
}

// --- the element --------------------------------------------------------------------------------

function build() {
  const action = (glyph, label, onclick) => iconButton(glyph, label, onclick, { tip: label, cls: "small ex-act" });
  const parts = {};
  parts.search = action("search", "대화 검색", () => toggleSearch());
  parts.search.setAttribute("aria-expanded", "false");
  const head = h("div", { class: "ex-head" },
    h("h2", { class: "ex-cap" }, "대화"),
    h("div", { class: "ex-acts" },
      parts.search,
      action("edit", "새 대화", () => app.newChat(null)),
      action("folder-plus", "새 폴더", () => newFolder(null)),
      action("collapse", "모두 접기", () => { ui.expanded.clear(); saveExpanded(); paint(); })));

  parts.input = h("input", { type: "text", class: "ex-input", name: "ex-search", placeholder: "대화 검색", "aria-label": "대화 검색",
    maxlength: "100", autocomplete: "off", spellcheck: "false", enterkeyhint: "search" });
  parts.clear = iconButton("x", "검색어 지우기", () => { clearSearch(); paint(); parts.input.focus(); },
    { tip: "지우기 (Esc)", cls: "small ex-clear" });
  parts.clear.hidden = true;
  parts.searchBox = h("div", { class: "ex-search", hidden: true }, icon("search", "s16"), parts.input, parts.clear);

  parts.input.addEventListener("input", typed);
  parts.input.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape" && parts.input.value) {
      e.preventDefault();
      clearSearch();
      paint();
    } else if (e.key === "Escape" && app.state.mode === "desktop") {
      e.preventDefault();  // an empty box closes (in the drawer it leaves Esc to the drawer)
      toggleSearch();
    } else if (e.key === "Enter" && isSearching()) {
      e.preventDefault();
      if (ui.found?.q === ui.query) parts.results.querySelector(".ex-hit")?.click();
      else search();
    } else if (e.key === "ArrowDown") {
      const first = isSearching() ? parts.results.querySelector(".ex-hit") : parts.trees.querySelector('[tabindex="0"]');
      if (first) { e.preventDefault(); first.focus(); }
    }
  });

  parts.pins = h("div", { class: "ex-tree", role: "tree", "aria-label": "고정한 대화" });
  parts.pinned = h("div", { class: "ex-pinned", hidden: true }, h("p", { class: "ex-cap ex-section" }, "고정"), parts.pins);
  parts.treeLabel = h("p", { class: "ex-cap ex-section", hidden: true }, "대화");
  parts.tree = h("div", { class: "ex-tree ex-main", role: "tree", "aria-label": "대화" });
  parts.trees = h("div", { class: "ex-trees", hidden: true }, parts.pinned, parts.treeLabel, parts.tree);
  parts.results = h("div", { class: "ex-results", hidden: true });
  parts.empty = h("div", { class: "ex-empty", hidden: true }, h("p", null, "아직 대화가 없습니다"),
    btn("새 대화", () => app.newChat(null), { kind: "primary small", glyph: "plus", attrs: { "data-key": "ex-first" } }));
  parts.loading = h("div", { class: "ex-loading", hidden: true });
  parts.status = h("p", { class: "sr", role: "status" });
  parts.scroll = h("div", { class: "ex-scroll", tabindex: "-1" }, parts.loading, parts.trees, parts.results, parts.empty);
  parts.root = h("section", { class: "ex", "aria-label": "대화 탐색기" }, head, parts.searchBox, parts.scroll, parts.status);

  // `ui.closeMenu` clears aria-expanded on its anchor, which may be a folder row: put it back.
  new MutationObserver((records) => {
    for (const { target } of records) {
      if (!target.classList.contains("ex-row")) continue;
      set(target, "aria-expanded", target.classList.contains("is-folder") ? String(ui.expanded.has(target.dataset.id)) : null);
    }
  }).observe(parts.trees, { subtree: true, attributeFilter: ["aria-expanded"] });

  parts.trees.addEventListener("keydown", onTreeKey);
  parts.trees.addEventListener("click", onClick);
  parts.trees.addEventListener("focusin", (e) => {
    const row = e.target.closest(".ex-row");
    if (!row) return;
    const tree = row.dataset.row[0];
    ui.focus[tree] = row.dataset.id;
    rove(row.parentNode, tree);
  });
  parts.results.addEventListener("keydown", (e) => {
    const list = [...parts.results.querySelectorAll(".ex-hit")];
    const i = list.indexOf(e.target.closest(".ex-hit"));
    if (e.key === "Escape") { clearSearch(); paint(); parts.input.focus(); }
    else if (e.key === "ArrowDown") list[i + 1]?.focus();
    else if (e.key === "ArrowUp") (list[i - 1] || parts.input).focus();
    else if (e.key === "Home") list[0]?.focus();
    else if (e.key === "End") list[list.length - 1]?.focus();
    else return;
    e.preventDefault();
  });

  parts.scroll.addEventListener("contextmenu", onContextMenu);
  parts.scroll.addEventListener("pointerdown", (e) => { ui.touch = e.pointerType === "touch"; if (ui.drag) endDrag(); });
  parts.scroll.addEventListener("dragstart", onDragStart);
  parts.scroll.addEventListener("dragover", onDragOver);
  parts.scroll.addEventListener("drop", onDrop);
  parts.scroll.addEventListener("dragleave", (e) => {
    if (!parts.scroll.contains(e.relatedTarget)) { noHover(); outline(undefined); }
  });
  parts.scroll.addEventListener("dragend", endDrag);

  parts.root.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === "KeyN") {
      e.preventDefault();
      app.newChat(null);
    }
  });
  return parts;
}
