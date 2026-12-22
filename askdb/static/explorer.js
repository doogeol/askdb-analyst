// The conversation explorer (design §4): one element, shown in the side panel or in the drawer.
// The tree is updated row by row, never rebuilt, so that a poll cannot take away the keyboard
// position, a rename that is being typed, a drag or a running spinner.
import { activity } from "./statsnav.js";
import { h, icon, fill, btn, busy, toast, skeleton, openDialog, confirmDialog, iconButton, openMenu, mark, downloadFrom } from "./ui.js";
import { openChatShare } from "./wikishare.js";
import { openOrganize, registerOrganize } from "./explorerai.js";
import { attach as attachFold } from "./treefold.js";
import * as keywords from "./keywords.js";
import * as ao from "./autoorg.js";
import * as bz from "./busy.js";
import * as busymodel from "./busymodel.js";
import { createFrom as createMindmap } from "./mindmapjobs.js";
import { createSelection, macToggle, topmost } from "./selection.js";
import { chunks, tally } from "./treestore.js";

const TYPE = "application/x-askdb-node";
const MAX_DEPTH = 6;  // folders inside folders
const MAX_TITLE = 80;
const names = new Intl.Collator("ko");
// A fine pointer (mouse, pen) can drag; a touch screen scrolls and long-presses. Read when needed, never at load.
const FINE = { get matches() { return window.matchMedia("(pointer: fine)").matches; } };

let app = null;
let el = null;  // the one explorer element and its parts
let fold = null;  // treefold.js: what is closed, the chevrons, the bar and the fold keys of the tree
const rows = new Map();  // "p-<id>" (pinned) and "t-<id>" (tree) -> row element
const SORTS = [["recent", "최근 순"], ["name", "이름 순"], ["manual", "수동"]];

const ui = {
  project: null,
  busy: new Map(),  // folder id -> {running, waiting, failed} below it, for this drawing
  marks: new Map(),  // conversation id -> its mark (busymodel.js), for this drawing
  sort: {},  // folder id ("" for the top) -> "name" | "manual"; "recent" is not written
  sel: createSelection(),  // ids picked for a bulk action, and the anchor a shift-click or shift-arrow range starts from
  selecting: false,  // taps pick instead of open (the phone's 선택, and after a long press)
  clip: new Set(),  // ids cut with Ctrl+X, waiting for Ctrl+V
  show: null,  // while the search box has text: { show, hit } ids of the rows that stay
  dragIds: [],
  press: null,  // { x, y, timer } of a long press
  swallow: false,  // the click that ends a long press is not a click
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
  touch: false,
  painting: false,
};

export function init(given) {
  app = given;
  registerOrganize(app);   // a proposal that arrives later (or after a reload) opens with it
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

const sortOf = (parent) => ui.sort[parent ?? ""] || "recent";
const isOpen = (id) => (ui.show ? ui.show.show.has(id) : fold.isOpen(id));
const norm = (text) => String(text).normalize("NFC").toLowerCase();
const newest = (a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0);
const byName = (a, b) => names.compare(a.title, b.title) || (a.id < b.id ? -1 : 1);

function model() {
  // What is being deleted here is out at once (app.js puts it back if the delete fails).
  const nodes = (app.state.chats?.nodes || []).filter((n) => !app.hidden?.(n.id));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const kids = new Map();
  for (const node of nodes) {
    const parent = byId.get(node.parent)?.type === "folder" ? node.parent : null;
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(node);
  }
  for (const [parent, list] of kids) {
    const mode = sortOf(parent);
    list.sort((a, b) => {
      if (a.type !== b.type) return a.type === "folder" ? -1 : 1;
      if (mode === "manual") {
        const by = (a.rank ?? 1e9) - (b.rank ?? 1e9);
        if (by) return by;
      }
      return mode === "name" || a.type === "folder" ? byName(a, b) : newest(a, b);
    });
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

// The folder and those above it open (the caller paints next).
const reveal = (m, folder) => fold.open(folder, { quiet: true });
const setExpanded = (id, value) => fold.set(id, value);

async function newFolder(parent = null) {
  const project = app.state.id;
  const result = await attempt(() => change("", "POST", { type: "folder", parent }));
  if (!result || project !== app.state.id) return;
  clearSearch();
  if (parent) reveal(model(), parent);
  fold.reveal(result.node.id, { quiet: true, flash: false });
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

// One bulk change on the server (move, order, pin); a toast offers to take it back.
const noun = (node) => (node.type === "folder" ? "폴더" : "대화");
const placeText = (m, parent) => (parent ? `‘${title(m.byId.get(parent))}’ 폴더` : "맨 위");
const plural = (m, ids, text) => (ids.length === 1 ? `‘${title(m.byId.get(ids[0]))}’ ${noun(m.byId.get(ids[0]))}를 ${text}` : `${ids.length}개를 ${text}`);

let undoing = null;  // { node, run }: while its toast is shown, Ctrl+Z does the same
function undoToast(message, run) {
  const mine = { node: null, run: () => { undoing = null; run(); } };
  toast(message, { ms: 8000, action: { label: "되돌리기", onclick: mine.run } });
  mine.node = document.getElementById("toasts")?.lastElementChild || null;
  undoing = mine;
}

async function put(ids, body, base = app.base()) {
  const m = model();
  ids = ids.filter((id) => m.byId.has(id));
  if (!ids.length) return false;
  if (body.parent) reveal(m, body.parent);
  const done = await attempt(() => change("/bulk", "POST", { ids, ...body }, base));
  if (!done) return false;
  if (body.parent) fold.reveal(ids[0], { quiet: true });  // the moved row is shown and scrolled to
  const kept = model();
  if (body.pinned !== undefined) {
    undoToast(plural(kept, ids, body.pinned ? "고정했습니다" : "고정에서 풀었습니다"),
      () => attempt(() => change("/bulk", "POST", { ids, pinned: !body.pinned }, base)));
    return true;
  }
  const back = new Map();
  for (const node of done.nodes) {
    const was = done.was[node.id];
    if (body.parent === undefined || was === undefined || was === (node.parent ?? null)) continue;
    if (!back.has(was)) back.set(was, []);
    back.get(was).push(node.id);
  }
  if (back.size) {
    const moved = [...back.values()].flat();
    undoToast(plural(kept, moved, `${placeText(kept, body.parent)}로 옮겼습니다`), () => attempt(async () => {
      for (const [parent, group] of back) await change("/bulk", "POST", { ids: group, parent }, base);
    }));
  }
  return true;
}

const togglePin = (node) => put([node.id], { pinned: !node.pinned });

// A folder that is put in order by hand becomes 수동, with the order it was shown in.
function setSort(parent, mode) {
  if (mode === "recent") delete ui.sort[parent ?? ""];
  else ui.sort[parent ?? ""] = mode;
  const m = model();
  app.setPref("sort", Object.fromEntries(Object.entries(ui.sort).filter(([id]) => id === "" || m.byId.has(id))));
  paint();
}

function shownOrder(parent) {
  return model().children(parent).map((n) => n.id);
}

// Before `before` (a sibling's id, null for the end) in `parent`.
function placeAt(ids, parent, before) {
  const order = shownOrder(parent);
  if (sortOf(parent) !== "manual") setSort(parent, "manual");
  return put(ids, { parent, before, order });
}

function nudge(ids, step) {
  const m = model();
  const nodes = ids.map((id) => m.byId.get(id)).filter(Boolean);
  if (!nodes.length) return;
  const parent = nodes[0].parent ?? null;
  if (nodes.some((n) => (n.parent ?? null) !== parent)) {
    toast("같은 폴더 안의 항목만 순서를 바꿀 수 있습니다.");
    return;
  }
  const kind = nodes[0].type;
  const same = m.children(parent).filter((n) => n.type === kind).map((n) => n.id);
  const mine = same.filter((id) => ids.includes(id));
  const at = same.map((id, i) => (mine.includes(id) ? i : -1)).filter((i) => i >= 0);
  if (step < 0 ? at[0] === 0 : at[at.length - 1] === same.length - 1) return;
  placeAt(mine, parent, step < 0 ? same[at[0] - 1] : same[at[at.length - 1] + 2] ?? null);
}

function cut(ids) {
  ui.clip = new Set(ids);
  paint();
  toast(`${ids.length}개를 잘라냈습니다. 놓을 폴더에서 Ctrl+V 를 누르세요.`);
}

function paste(parent) {
  const m = model();
  const ids = [...ui.clip].filter((id) => canMove(m, id, parent));
  ui.clip = new Set();
  paint();
  if (!ids.length) toast("그 위치로는 옮길 수 없습니다.");
  else put(ids, { parent });
}

function exportChat(id) {
  const link = h("a", { href: app.exportUrl(id), download: true, hidden: true });
  el.root.append(link);
  link.click();
  link.remove();
}

const MAX_DELETE = 500;  // ids in one request (web_chats_tree.bulk_delete)

// One confirmation with the counts and what will not be deleted (a conversation that is answering, or a folder
// that holds one); then one action on the server per 500, whose per-item results are told.
async function remove(ids) {
  const m = model();
  const above = (id) => (m.byId.has(m.byId.get(id)?.parent) ? m.byId.get(id).parent : null);
  ids = topmost(ids.filter((id) => m.byId.has(id)), above);  // what is in a chosen folder goes with it
  if (!ids.length) return;
  const base = app.base();
  const busyIn = (id) => subtree(m, id).some((x) => m.byId.get(x)?.type === "chat" && app.busyChat(x));
  const blocked = ids.filter(busyIn);
  const going = ids.filter((id) => !blocked.includes(id));
  if (!going.length) {
    toast(blocked.length > 1 ? "답변 중인 대화가 있어 삭제하지 않았습니다." : "답변 중인 대화는 삭제할 수 없습니다. 먼저 중지하세요.");
    return;
  }
  const all = new Set(going.flatMap((id) => subtree(m, id)));
  const folders = [...all].filter((id) => m.byId.get(id).type === "folder").length;
  const chats = all.size - folders;
  const node = m.byId.get(going[0]);
  const folder = node.type === "folder";
  const listed = (list) => list.slice(0, 3).map((id) => `‘${title(m.byId.get(id))}’`).join(", ") + (list.length > 3 ? ` 외 ${list.length - 3}개` : "");
  const held = blocked.length ? ` 답변 중인 대화가 있는 ${listed(blocked)}는 지우지 않습니다.` : "";
  const hint = " 지운 직후에는 ‘복구’ 단추로 되살릴 수 있습니다.";
  const yes = await confirmDialog({
    title: going.length > 1 ? "선택한 항목 삭제" : folder ? "폴더 삭제" : "대화 삭제",
    text: going.length > 1 ? `선택한 ${going.length}개를 삭제할까요? 대화 ${chats}개${folders ? `와 폴더 ${folders}개` : ""}가 지워집니다.${held}${hint}`
      : folder ? `‘${title(node)}’ 폴더와 안의 대화 ${chatsUnder(m, going[0])}개를 삭제할까요?${held}${hint}`
        : `‘${title(node)}’ 대화를 삭제할까요? 질문 ${node.count || 0}개가 지워집니다.${held}${hint}`,
    ok: "삭제", danger: true,
  });
  if (!yes) return;
  // The row that gets the keyboard afterwards.
  const shown = visibleRows();
  const at = shown.findIndex((row) => row.dataset.id === going[0]);
  const stays = (row) => !all.has(row.dataset.id);
  const next = at < 0 ? null : shown.slice(at + 1).find(stays) || shown.slice(0, at).reverse().find(stays);
  const result = { removed: [], failed: [] };
  let failure = null;
  try {
    await app.mutateChats(async () => {
      for (const part of chunks(going, MAX_DELETE)) {
        const done = await app.api(`${base}/chats/bulk-delete`, "POST", { ids: part });
        result.removed.push(...(done.removed || []));
        result.failed.push(...(done.failed || []));
      }
    }, { removing: [...all] });
  } catch (error) {
    failure = error;
  }
  ui.sel.prune((id) => model().byId.has(id));
  paint();
  if (next?.isConnected) next.focus();
  if (failure && !result.removed.length) { toast(failure.message || String(failure)); return; }
  const count = tally(result, going.length);
  const said = failure ? `일부만 삭제했습니다. ${failure.message || failure}`
    : `${count.done ? `${count.done}개를 삭제했습니다.` : ""}${count.failed ? ` ${count.failed}개는 지우지 못했습니다: ${count.reasons[0]}` : ""}`.trim();
  const removed = result.removed;
  toast(said, removed.length ? { ms: 9000, action: { label: "복구", onclick: () => attempt(() => change("/restore", "POST", { ids: removed }, base)) } } : { ms: 7000 });
}

function moveDialog(ids) {
  const m = model();
  ids = ids.filter((id) => m.byId.has(id));
  if (!ids.length) return;
  const base = app.base();
  const parents = new Set(ids.map((id) => m.byId.get(id).parent ?? null));
  const current = parents.size === 1 ? [...parents][0] : undefined;
  let target = current;
  const ok = h("button", { type: "submit", class: "btn primary", disabled: true }, "이동");
  const option = (folder, level) => {
    const value = folder?.id ?? null;
    const here = value === current;
    const radio = h("input", { type: "radio", name: "ex-target", checked: here, autofocus: here,
      disabled: !here && !ids.some((id) => canMove(m, id, value)),
      onchange: () => { target = value; ok.disabled = target === current; } });
    const row = h("label", { class: "ex-pick", "data-kind": "folder" }, radio, icon("folder", "kind-ico"),
      h("span", { class: "tk-word" }, "폴더 "),
      h("span", { class: "ex-pickname" }, folder ? title(folder) : "루트"),
      here && h("span", { class: "ex-here" }, "현재 위치"));
    row.style.paddingInlineStart = `${8 + level * 16}px`;
    return row;
  };
  const options = (parent, level) => m.children(parent).filter((n) => n.type === "folder")
    .flatMap((folder) => [option(folder, level), ...options(folder.id, level + 1)]);
  const dialog = openDialog({
    title: "이동",
    body: [h("p", { class: "ex-moving" }, ids.length === 1 ? `‘${title(m.byId.get(ids[0]))}’ 을(를) 옮길 위치를 고르세요.` : `선택한 ${ids.length}개를 옮길 위치를 고르세요.`),
      h("div", { class: "ex-picker", role: "radiogroup", "aria-label": "옮길 위치" }, option(null, 0), options(null, 1))],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (target === undefined || target === current) return;
      busy(ok, () => put(ids.filter((id) => canMove(model(), id, target)), { parent: target }, base)).then(dialog.close, dialog.setError);
    },
  });
}

// --- menus --------------------------------------------------------------------------------------

const sortItems = (parent) => SORTS.map(([mode, label]) => ({
  label: `정렬: ${label}`, radio: true, checked: sortOf(parent) === mode, onSelect: () => setSort(parent, mode) }));

const emptyItems = () => [
  { label: "새 대화", icon: "plus", onSelect: () => app.newChat(null) },
  { label: "새 폴더", icon: "folder-plus", onSelect: () => newFolder(null) },
  ui.clip.size > 0 && { label: "여기에 붙여넣기", icon: "move", hint: "Ctrl+V", onSelect: () => paste(null) },
  "sep", ...sortItems(null),
  "sep", { label: "AI로 정리하기", icon: "spark", onSelect: () => openOrganize(app) },
];

function bulkItems(ids) {
  const m = model();
  const chats = ids.map((id) => m.byId.get(id)).filter((n) => n?.type === "chat");
  const all = chats.length > 0 && chats.every((n) => n.pinned);
  return [
    { label: `${ids.length}개 이동…`, icon: "move", onSelect: () => moveDialog(ids) },
    { label: "잘라내기", icon: "move", hint: "Ctrl+X", onSelect: () => cut(ids) },
    chats.length > 0 && { label: all ? "고정 해제" : "고정", icon: "pin", onSelect: () => put(chats.map((n) => n.id), { pinned: !all }) },
    ...ao.itemItems("chats", ids),
    "sep", { label: "선택 해제", icon: "x", onSelect: () => endSelecting() },
    "sep", { label: `${ids.length}개 삭제`, icon: "trash", hint: "Del", danger: true, onSelect: () => remove(ids) },
  ];
}

function nodeItems(m, node, key) {
  const id = node.id;
  const manual = sortOf(node.parent ?? null) === "manual";
  const rename = { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => startRename(key) };
  const move = { label: "이동…", icon: "move", onSelect: () => moveDialog([id]) };
  const common = [
    { label: "잘라내기", icon: "move", hint: "Ctrl+X", onSelect: () => cut([id]) },
    manual && { label: "위로 옮기기", icon: "up", hint: "Alt+↑", onSelect: () => nudge([id], -1) },
    manual && { label: "아래로 옮기기", icon: "down", hint: "Alt+↓", onSelect: () => nudge([id], 1) },
    { label: "여러 개 선택", icon: "list-check", onSelect: () => { ui.selecting = true; ui.sel.set([id], id); paint(); } },
  ];
  const erase = { label: "삭제", icon: "trash", hint: "Del", danger: true, onSelect: () => remove([id]) };
  if (node.type === "folder") {
    return [
      { label: "이 폴더에 새 대화", icon: "plus", onSelect: () => { reveal(model(), id); paint(); app.newChat(id); } },
      { label: "새 폴더", icon: "folder-plus", disabled: chain(m, id).length >= MAX_DEPTH, onSelect: () => newFolder(id) },
      ui.clip.size > 0 && { label: "여기에 붙여넣기", icon: "move", hint: "Ctrl+V", onSelect: () => paste(id) },
      "sep", rename, move, ...common,
      "sep", ...fold.menuItems(id), ...sortItems(id),
      { label: "이 폴더의 활동", icon: "history", onSelect: () => activity(app, "chat", id) },
      ...ao.folderItems("chats", id, title(node)),
      "sep", erase,
    ];
  }
  return [
    { label: "열기", icon: "chat", onSelect: () => app.openChat(id) },
    app.canSplit?.() && { label: "옆에 열기", icon: "window", onSelect: () => app.beside(id) },
    { label: "새 창에서 열기", icon: "window", onSelect: () => app.openWindow(id) },
    "sep", rename,
    { label: node.pinned ? "고정 해제" : "고정", icon: "pin", onSelect: () => togglePin(node) },
    move, ...common,
    ...ao.itemItems("chats", [id]),
    { label: "이 대화의 활동", icon: "history", onSelect: () => activity(app, "chat", id) },
    { label: "공유…", icon: "export", onSelect: () => openChatShare(app, id) },
    { label: "마인드맵 만들기", icon: "mindmap", onSelect: () => createMindmap(app, { type: "chat", cid: id }, { what: `대화 '${title(node)}'`, title: title(node) }) },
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
  if (!node) return;
  const items = ui.sel.size > 1 && ui.sel.has(node.id) ? bulkItems(picked()) : nodeItems(m, node, row.dataset.row);
  openMenu(anchor, items, at ? { at } : {});
}

// --- search -------------------------------------------------------------------------------------

const isSearching = () => [...ui.query].length >= 2;

function clearSearch() {
  ui.request?.abort();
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

// While the search box has text: the rows whose name has it, the folders above them and what is in a
// folder that has it.
function visibleSet(m) {
  const q = norm(ui.query);
  const hit = new Set(m.nodes.filter((n) => norm(title(n)).includes(q)).map((n) => n.id));
  const show = new Set();
  for (const id of hit) {
    for (const up of chain(m, id)) show.add(up);
    if (m.byId.get(id).type === "folder") for (const down of subtree(m, id)) show.add(down);
  }
  return { show, hit };
}

function paintBar(m) {
  const n = ui.sel.size;
  el.bar.hidden = !n && !ui.selecting;
  el.barCount.textContent = n ? `${n}개 선택됨` : "고를 항목을 누르세요";
  const chats = ui.sel.list().map((id) => m.byId.get(id)).filter((x) => x?.type === "chat");
  const all = chats.length > 0 && chats.every((x) => x.pinned);
  for (const button of el.bar.querySelectorAll("[data-bulk]")) button.disabled = !n;
  el.barPin.disabled = !chats.length;
  el.barPin.lastChild.textContent = all ? "고정 해제" : "고정";
  el.select.setAttribute("aria-pressed", String(ui.selecting));
}

function typed() {
  const query = el.input.value.trim();
  if (query === ui.query) { paint(); return; }
  ui.query = query;
  ui.request?.abort();
  clearTimeout(ui.timer);
  ui.asked += 1;  // an answer on its way is for an old text
  ui.searching = false;
  ui.timer = isSearching() ? setTimeout(search, 250) : null;
  ui.found = null;
  paint();
}

async function search(append = false) {
  clearTimeout(ui.timer);
  ui.timer = null;
  if (!isSearching()) return;
  const turn = ++ui.asked;
  const q = ui.query;
  const rev = app.state.chats?.rev;
  const previous = append && ui.found?.q === q && ui.found.rev === rev ? ui.found.hits : [];
  ui.request?.abort();
  const request = ui.request = new AbortController();
  ui.searching = true;
  let found;
  try {
    const data = await app.api(`${app.base()}/chats/search?q=${encodeURIComponent(q)}&offset=${previous.length}`,
      "GET", undefined, { signal: request.signal });
    found = { q, rev, hits: previous.concat(data.hits.filter((hit) => hit.entry != null)), more: data.more };
  } catch (error) {
    if (request.signal.aborted) return;
    found = { q, rev, hits: previous, more: previous.length > 0, error: error.message };
    if (turn === ui.asked) toast(error.message);
  }
  if (turn !== ui.asked) return;
  ui.searching = false;
  ui.found = found;
  paint();
}

// The pieces of a search hit without keyword markers (keywords.js), stripped as one text so that a mark across the
// match keeps its words in the right piece. The match stays the <mark> background, never a keyword colour.
const SEP = "\u0000";
function unmarked(before, match, after) {
  const given = [before, match, after].map((piece) => String(piece ?? ""));
  const pieces = keywords.strip(given.join(SEP)).split(SEP);
  return pieces.length === 3 ? pieces : given.map(keywords.strip);
}

function hitRow(hit, i) {
  const message = hit.entry !== null && hit.entry !== undefined;
  const snippet = mark(...unmarked(hit.before, hit.match, hit.after));
  return h("button", { type: "button", class: "ex-hit", "data-kind": "chat", "data-key": `ex-hit-${hit.chat}-${hit.entry ?? "title"}`,
    "data-hit": String(i), onclick: () => app.openChat(hit.chat, message ? { entry: hit.entry } : {}) },
    icon("chat", "kind-ico"), h("span", { class: "tk-word" }, "대화 "),
    h("span", { class: "ex-hittext" },
      h("span", { class: "ex-hittitle", title: keywords.strip(hit.title) }, message ? keywords.strip(hit.title) : snippet),
      message && h("span", { class: "ex-snippet" }, snippet)));
}

// The tree above keeps the titles that match; this list is what the questions and answers say.
function paintResults(matches) {
  const { found } = ui;
  const waiting = !found || found.q !== ui.query;
  const hits = found?.hits || [];
  const counts = `대화 ${new Set(hits.map((hit) => hit.chat)).size}개 · 일치 문답 ${hits.length}건`;
  let note = null;
  if (!hits.length) note = waiting ? "대화 내용 검색 중…" : found.error || (matches ? null : `‘${ui.query}’ 가 들어간 대화가 없습니다.`);
  const signature = JSON.stringify([note, hits, found?.more]);
  if (el.results.dataset.signature !== signature) {
    el.results.dataset.signature = signature;
    fill(el.results, hits.length > 0 && h("p", { class: "ex-cap ex-section" }, found.more ? `현재 표시 · ${counts}` : counts),
      note && h("p", { class: "ex-note" }, note), hits.map(hitRow),
      found?.more && btn("문답 더 보기", () => search(true), { kind: "quiet small" }));
  }
  const said = waiting ? "" : `이름이 맞는 항목 ${matches}개, ${counts}`;
  if (el.status.textContent !== said) el.status.textContent = said;
}

// --- rows ---------------------------------------------------------------------------------------

const set = (element, name, value) => {
  if (value === null) element.removeAttribute(name);
  else if (element.getAttribute(name) !== value) element.setAttribute(name, value);
};

function makeRow(key) {
  const id = key.slice(2);
  const kind = icon("chat", "ex-kind kind-ico");
  const row = h("div", { class: "ex-row", role: "treeitem", tabindex: "-1", "data-key": `ex-${key}`, "data-row": key, "data-id": id },
    h("span", { class: "ex-chev" }, icon("chev")),
    kind,
    h("span", { class: "ex-title" }),
    h("span", { class: "ex-count", "aria-hidden": "true", hidden: true }),
    h("span", { class: "ex-state", "aria-hidden": "true", hidden: true }, bz.glyph(null), h("span", { class: "ex-word" })),
    h("button", { type: "button", class: "ex-more", tabindex: "-1" }, icon("more")));
  // The parts are looked up once: a long tree draws thousands of rows.
  row.parts = { use: row.querySelector(".ex-kind use"), label: row.querySelector(".ex-title"), counter: row.querySelector(".ex-count"),
    state: row.querySelector(".ex-state"), bz: row.querySelector(".bz"), word: row.querySelector(".ex-word"), more: row.querySelector(".ex-more") };
  rows.set(key, row);
  return row;
}

let fine = true;  // a mouse or pen (read once for each drawing of the tree)

function updateRow(m, key, node, level, position, size) {
  const row = rows.get(key) || makeRow(key);
  const folder = node.type === "folder";
  const pinnedRow = !folder && key.startsWith("p-");
  const open_ = folder && isOpen(node.id);
  const count = folder ? chatsUnder(m, node.id) : 0;
  const isPicked = ui.sel.has(node.id);
  const name = title(node);
  const mark = folder ? busymodel.folderMark(ui.busy.get(node.id)) : ui.marks.get(node.id) || app.busyOf(node.id);
  const unread = !folder && app.isUnseen(node);  // the server's rule, as on the tabs
  const failed = unread && node.last === "error";
  const stopped = unread && node.last === "stopped";
  const current = !folder && node.id === app.state.cid;
  const selected = ui.sel.size ? isPicked : current;
  const editing = ui.renaming?.key === key ? ui.renaming : null;
  // Glyph and word, never a colour alone (design 2.4); the short word is shown, the longer one is the name.
  // A folder shows the glyph of what is under it (its tip says how many); busy.js draws it.
  const shape = mark.state === "idle" ? "" : mark.state;
  const word = folder ? "" : mark.word;
  const status = !shape ? null : folder ? mark.tip : ({ 대기: "대기 중", "새 답": "새 답변" })[mark.word] || mark.word;

  set(row, "aria-level", String(level));
  set(row, "aria-posinset", String(position));
  set(row, "aria-setsize", String(size));
  set(row, "aria-expanded", folder ? String(open_) : null);
  set(row, "aria-busy", !folder && mark.state === "running" ? "true" : null);
  set(row, "aria-selected", String(selected));
  let kindWord = folder ? "폴더" : pinnedRow ? "고정됨 대화" : "대화";  // the kind is said, never only coloured (treekinds.css)
  if (node.note && kindWord === "대화") kindWord = "노트 대화";
  set(row, "data-kind", folder ? "folder" : pinnedRow ? "pinned" : "chat");
  const rowName = `${kindWord} ${name}`;
  set(row, "aria-label", [folder ? `${rowName} ${count}개 대화` : rowName, status].filter(Boolean).join(", "));
  set(row, "draggable", fine && !editing ? "true" : null);  // not on a touch screen: it scrolls and long-presses
  row.style.setProperty("--ex-depth", String(level - 1));
  row.classList.toggle("is-folder", folder);
  row.classList.toggle("is-new", unread && !failed && !stopped);
  row.classList.toggle("is-picked", isPicked);
  row.classList.toggle("is-open", current);
  row.classList.toggle("is-cut", ui.clip.has(node.id));
  set(row.parts.use, "href", `#i-${folder ? (open_ ? "folder-open" : "folder") : pinnedRow ? "pin" : node.note ? "doc" : "chat"}`);

  const label = row.parts.label;
  const marked = ui.show && ui.show.hit.has(node.id) ? ui.query : "";
  if (label.dataset.sig !== `${name}|${marked}`) {
    label.dataset.sig = `${name}|${marked}`;
    const at = marked ? norm(name).indexOf(norm(marked)) : -1;
    if (at < 0) label.textContent = name;
    else label.replaceChildren(...mark(name.slice(0, at), name.slice(at, at + marked.length), name.slice(at + marked.length)));
  }
  set(label, "title", name);
  // Keep the empty folder's action inside its tree item. The folder itself is still a drop target.
  const counter = row.parts.counter;
  if (folder && !row.parts.start) {
    row.parts.start = iconButton("plus", "이 폴더에 새 대화", (e) => {
      e.stopPropagation();
      app.newChat(node.id);
    }, { cls: "small ex-hole" });
    counter.after(row.parts.start);
  }
  if (row.parts.start) {
    row.parts.start.hidden = !folder || !open_ || !!ui.show || !!m.children(node.id).length || !!editing || ui.selecting;
    set(row.parts.start, "aria-label", `${name} 폴더에 새 대화`);
  }
  counter.hidden = !folder;
  if (folder && counter.textContent !== String(count)) counter.textContent = String(count);
  label.hidden = !!editing;
  if (editing) {
    editing.input ||= renameInput(name);
    if (editing.input.parentNode !== row) label.after(editing.input);
  }
  if (row.children.length > 6) for (const input of row.querySelectorAll(".ex-rename")) if (input !== editing?.input) input.remove();

  const state = row.parts.state;
  bz.setGlyph(row.parts.bz, mark);
  if (state.dataset.shape !== shape) { state.dataset.shape = shape; state.hidden = !shape; }
  if (row.parts.word.textContent !== word) row.parts.word.textContent = word;
  set(state, "title", shape ? mark.tip : null);
  set(row.parts.bz, "title", shape ? mark.tip : null);
  set(row.parts.more, "aria-label", `${name} 메뉴`);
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
  const list = [...box.children].filter((row) => row.classList.contains("ex-row"));
  if (!list.length) return;
  const find = (id) => id && list.find((row) => row.dataset.id === id);
  const stop = find(ui.focus[tree]) || find(app.state.cid) || list[0];
  for (const row of list) set(row, "tabindex", row === stop ? "0" : "-1");
}

function paintTree(m) {
  fine = FINE.matches;
  // What is working, waiting or failed under each folder: counted once for the whole drawing.
  // One pass over the feed (a long tree has thousands of rows: no lookup per row).
  const parentOf = new Map(m.nodes.map((n) => [n.id, n.parent ?? null]));
  const feed = app.state.chats || {};
  ui.marks = busymodel.chatMarks(m.nodes, feed.running, feed.research, Date.now());
  ui.busy = busymodel.aggregate(parentOf, ui.marks);
  const kept = (n) => !ui.show || ui.show.show.has(n.id);
  const pinned = m.nodes.filter((n) => n.type === "chat" && n.pinned && kept(n)).sort(newest);
  const pins = pinned.map((n, i) => updateRow(m, `p-${n.id}`, n, 1, i + 1, pinned.length));
  const tree = [];
  const walk = (parent, level) => {
    const list = m.children(parent).filter(kept);
    list.forEach((node, i) => {
      tree.push(updateRow(m, `t-${node.id}`, node, level, i + 1, list.length));
      if (node.type !== "folder" || !isOpen(node.id)) return;
      walk(node.id, level + 1);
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
  el.nomatch.hidden = !ui.show || tree.length > 0 || pins.length > 0;
}

const visibleRows = () => (el.trees.hidden ? [] : [...el.pins.children, ...el.tree.children].filter((r) => r.classList.contains("ex-row")));

// --- painting -----------------------------------------------------------------------------------

function newProject() {
  clearSearch();
  ui.project = app.state.id;
  const sorts = app.state.id ? app.pref("sort") : {};
  ui.sort = Object.fromEntries(Object.entries(sorts).filter(([, mode]) => mode === "name" || mode === "manual"));
  Object.assign(ui, { renaming: null, revealed: null, drag: null, dragIds: [], focus: { p: null, t: null }, searchOpen: false,
    sel: createSelection(), selecting: false, clip: new Set(), show: null });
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
  ui.show = ui.query ? visibleSet(m) : null;
  el.clear.hidden = !el.input.value;
  el.results.hidden = !searching;
  el.loading.hidden = loaded;
  el.empty.hidden = !loaded || m.nodes.length > 0;
  el.trees.hidden = !loaded || !m.nodes.length;
  if (!loaded && !el.loading.firstChild) el.loading.append(skeleton());
  if (loaded) el.loading.replaceChildren();
  paintBar(m);

  if (searching) {
    // Renamed, moved or deleted meanwhile: ask again.
    if (ui.found && ui.found.rev !== app.state.chats?.rev && !ui.searching && !ui.timer) ui.timer = setTimeout(search, 250);
    paintResults(ui.show?.hit.size || 0);
  } else {
    el.status.textContent = "";
  }
  if (!loaded) return;

  // Open the folders around the conversation that was just opened.
  const cid = app.state.cid;
  let scrollTo = null;
  if (cid !== ui.revealed) {
    if (m.byId.has(cid)) {
      ui.revealed = cid;
      fold.reveal(cid, { quiet: true });
      if (!el.root.contains(document.activeElement)) ui.focus.t = ui.focus.p = null;
      scrollTo = `t-${cid}`;
    } else if (!cid || cid === "new") ui.revealed = cid;  // else: wait until it is in the tree
  }

  const editing = ui.renaming;
  if (editing?.started && !m.byId.has(editing.id)) ui.renaming = null;  // deleted in another window
  const had = el.trees.contains(document.activeElement) ? document.activeElement : null;
  ui.painting = true;
  try {
    fold.sync();
    paintTree(m);
    fold.refresh();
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

// --- selection ----------------------------------------------------------------------------------

const picked = () => ui.sel.list().filter((id) => model().byId.has(id));
const targetsOf = (id) => (ui.sel.has(id) ? picked() : [id]);
// The rows of the box `row` is in (the 고정 list or the tree), as shown: a range never takes what is not seen.
const orderOf = (row) => [...row.parentNode.children].filter((r) => r.classList.contains("ex-row")).map((r) => r.dataset.id);

function endSelecting() {
  ui.selecting = false;
  ui.sel.clear();
  paint();
}

// Ctrl/Cmd+click: the first one keeps the row that was open or focused (the anchor) when it is in the same box.
// Without an anchor yet (nothing clicked since the page opened), the open conversation is where it starts.
const startOf = () => ui.sel.anchor ?? app.state.cid ?? null;

function toggleSel(row) {
  const base = !ui.sel.size && orderOf(row).includes(startOf()) ? startOf() : null;
  ui.sel.toggle(row.dataset.id, base);
  paint();
}

function range(row, add = false) {
  if (ui.sel.anchor === null && !ui.sel.size) ui.sel.place(startOf());
  ui.sel.range(row.dataset.id, orderOf(row), { add });
  paint();
}

async function pinPicked() {
  const m = model();
  const chats = picked().map((id) => m.byId.get(id)).filter((n) => n.type === "chat");
  if (chats.length) await put(chats.map((n) => n.id), { pinned: !chats.every((n) => n.pinned) });
}

// --- the keyboard and the pointer ---------------------------------------------------------------

function onTreeKey(e) {
  const row = e.target.closest(".ex-row");
  if (!row || e.target.matches("input")) return;
  const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
  const eraseKey = e.key === "Delete" || (e.key === "Backspace" && e.metaKey);
  const mod = (e.ctrlKey || e.metaKey) && !eraseKey;
  if (e.target.matches("button") && (e.key === "Enter" || e.key === " ")) return;  // the ⋯ button itself
  const list = visibleRows();
  const i = list.indexOf(row);
  const id = row.dataset.id;
  const folder = row.classList.contains("is-folder");
  const expanded = row.getAttribute("aria-expanded") === "true";
  // A move of the keyboard: with nothing chosen, the row it reaches is where a Shift range starts.
  const go = (target) => { if (target && !ui.sel.size) ui.sel.place(target.dataset.id); target?.focus(); };
  const up = e.key === "ArrowUp", down = e.key === "ArrowDown";

  if (e.altKey && !mod && (up || down)) nudge(targetsOf(id), up ? -1 : 1);
  else if (e.altKey) return;
  else if (mod && e.code === "KeyA") { ui.sel.all(orderOf(row)); paint(); }
  else if (mod && e.code === "KeyX") cut(targetsOf(id));
  else if (mod && e.code === "KeyV") {
    if (!ui.clip.size) return;
    const node = model().byId.get(id);
    paste(folder ? id : node?.parent ?? null);
  } else if (mod && e.code === "KeyZ" && !e.shiftKey && undoing?.node?.isConnected) {
    const { node, run } = undoing;
    node.remove();
    run();
  } else if (mod) return;
  else if (e.shiftKey && (up || down)) {
    const to = list[i + (up ? -1 : 1)];
    if (!to) return go(null);
    if (!ui.sel.size || !ui.sel.anchor) ui.sel.place(id);
    range(to);  // before the focus moves: a focus with nothing chosen would move the anchor
    to.focus();
  } else if (down) go(list[i + 1]);
  else if (up) go(list[i - 1]);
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
    if (ui.selecting) toggleSel(row);
    else if (folder) setExpanded(id, !expanded);
    else app.openChat(id);
  } else if (e.key === "Escape" && (ui.sel.size || ui.clip.size || ui.selecting)) {
    ui.clip = new Set();
    endSelecting();
  } else if (e.key === "F2") startRename(row.dataset.row);
  else if (eraseKey) remove(targetsOf(id));
  else if (menuKey) rowMenu(row);
  else return;
  e.preventDefault();
}

function onClick(e) {
  const row = e.target.closest(".ex-row");
  if (ui.swallow) { ui.swallow = false; return; }
  if (!row || e.target.matches("input")) return;
  const more = e.target.closest(".ex-more");
  if (more) { rowMenu(row, more); return; }
  row.focus({ preventScroll: true });  // Safari does not focus on click by itself
  const id = row.dataset.id;
  if (e.shiftKey) { range(row, e.ctrlKey || e.metaKey); return; }
  if (e.ctrlKey || e.metaKey || (ui.selecting && !e.target.closest(".ex-chev"))) { toggleSel(row); return; }
  if (!ui.selecting) { ui.sel.place(id); paint(); }  // a later Shift+click starts here
  if (row.classList.contains("is-folder")) fold.toggle(id);
  else app.openChat(id);
}

function onContextMenu(e) {
  if (e.target.matches("input")) return;  // the platform's own menu
  if (ui.touch) { e.preventDefault(); return; }  // a long press is ours (below)
  const row = e.target.closest(".ex-row");
  e.preventDefault();
  if (row && macToggle(e)) { row.focus({ preventScroll: true }); toggleSel(row); return; }  // a Mac's Ctrl+click
  // A menu key (not a pointer) gives no position: open at the row.
  const at = e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : undefined;
  if (row) {
    row.focus({ preventScroll: true });
    rowMenu(row, row, at);
  } else {
    openMenu(el.scroll, emptyItems(), { at: at || below(el.input) });
  }
}

function clearPress() {
  clearTimeout(ui.press?.timer);
  ui.press = null;
}

// A finger held on a row for half a second opens its menu (the same as right-click).
function startPress(e) {
  clearPress();
  ui.swallow = false;
  const row = e.target.closest?.(".ex-row");
  if (e.pointerType !== "touch" || !row || e.target.closest(".ex-more, input")) return;
  const at = { x: e.clientX, y: e.clientY };
  ui.press = { ...at, timer: setTimeout(() => {
    ui.press = null;
    ui.swallow = true;
    navigator.vibrate?.(10);
    rowMenu(row, row, at);
  }, 500) };
}

function movePress(e) {
  if (ui.press && Math.hypot(e.clientX - ui.press.x, e.clientY - ui.press.y) > 10) clearPress();
}

// --- drag and drop ------------------------------------------------------------------------------

// Where a drop at this event would put what is dragged: { parent, before (undefined: no order, null: the
// end, an id), mark: [element, class] } or undefined (nowhere).
function dropPlace(e) {
  const under = e.target.nodeType === 1 ? e.target : e.target.parentElement;
  if (!under || el.pinned.contains(under)) return undefined;
  const m = model();
  const dragged = ui.dragIds.map((id) => m.byId.get(id)).filter(Boolean);
  const folders = dragged.filter((n) => n.type === "folder").length;
  const row = under.closest(".ex-row");
  if (!row) return { parent: null, mark: [el.tree, "ex-drop"] };
  const node = m.byId.get(row.dataset.id);
  if (!node || ui.dragIds.includes(node.id)) return undefined;
  const box = row.getBoundingClientRect();
  const f = (e.clientY - box.top) / box.height;
  const sibling = (after) => {
    if (!after) return { parent: node.parent ?? null, before: node.id, mark: [row, "ex-drop-before"] };
    const same = m.children(node.parent ?? null).filter((n) => n.type === node.type && !ui.dragIds.includes(n.id));
    return { parent: node.parent ?? null, before: same[same.findIndex((n) => n.id === node.id) + 1]?.id ?? null,
      mark: [row, "ex-drop-after"] };
  };
  if (node.type === "folder") {
    if (dragged.length && folders === dragged.length && (f < 0.25 || f > 0.75)) return sibling(f > 0.75);
    return { parent: node.id, mark: [row, "ex-drop"] };
  }
  if (dragged.length && folders === 0) return sibling(f >= 0.5);
  const above = node.parent ?? null;  // a folder dropped on a conversation goes next to it
  return { parent: above, mark: [above ? rows.get(`t-${above}`) : el.tree, "ex-drop"] };
}

const noHover = () => fold.dragOver(null);

function outline(place) {
  const wanted = place?.mark?.[0] ?? null;
  for (const old of el.scroll.querySelectorAll(".ex-drop,.ex-drop-before,.ex-drop-after")) {
    if (old !== wanted) old.classList.remove("ex-drop", "ex-drop-before", "ex-drop-after");
  }
  if (!wanted) return;
  wanted.classList.remove("ex-drop", "ex-drop-before", "ex-drop-after");
  wanted.classList.add(place.mark[1]);
}

// What of the dragged nodes may go to this place; empty when nothing may.
function movable(place) {
  const m = model();
  return ui.dragIds.filter((id) => {
    const node = m.byId.get(id);
    if (!node || id === place.before) return false;
    const same = (node.parent ?? null) === place.parent;
    if (same) return place.before !== undefined;  // a reorder
    return canMove(m, id, place.parent);
  });
}

function endDrag(dropped = null) {
  fold.dragEnd(dropped);  // a folder the drag opened closes again, except the one that was dropped into
  outline(undefined);
  ui.drag = null;
  ui.dragIds = [];
  for (const row of el.scroll.querySelectorAll(".is-dragging")) row.classList.remove("is-dragging");
}

function onDragStart(e) {
  const row = e.target.closest?.(".ex-row");
  if (!row) return;
  ui.drag = row.dataset.id;
  ui.dragIds = targetsOf(row.dataset.id);
  e.dataTransfer.setData(TYPE, row.dataset.id);
  e.dataTransfer.effectAllowed = "move";
  for (const id of ui.dragIds) rows.get(`t-${id}`)?.classList.add("is-dragging");
}

function onDragOver(e) {
  if (!e.dataTransfer.types.includes(TYPE) || el.trees.hidden) return;
  const box = el.scroll.getBoundingClientRect();
  if (e.clientY < box.top + 28) el.scroll.scrollTop -= 14;  // the list follows a drag to its edge
  else if (e.clientY > box.bottom - 28) el.scroll.scrollTop += 14;
  const place = dropPlace(e);
  // A closed folder opens after 600 ms under the pointer.
  const folder = place && place.before === undefined && place.parent && !ui.show && !ui.dragIds.includes(place.parent) ? place.parent : null;
  fold.dragOver(folder);
  // A drag from another window cannot be read before the drop; it is checked then.
  const valid = !!place && (!ui.drag || movable(place).length > 0);
  outline(valid ? place : undefined);
  if (!valid) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
}

function onDrop(e) {
  const id = e.dataTransfer.getData(TYPE);
  if (!id) return;
  e.preventDefault();
  if (!ui.dragIds.length) ui.dragIds = [id];
  const place = dropPlace(e);
  const ids = place ? movable(place) : [];
  endDrag(place?.parent ?? null);
  if (!place || !ids.length) return;
  if (place.before === undefined) put(ids, { parent: place.parent });
  else placeAt(ids, place.parent, place.before);
}

// --- the element --------------------------------------------------------------------------------

function build() {
  const action = (glyph, label, onclick) => iconButton(glyph, label, onclick, { tip: label, cls: "small ex-act" });
  const parts = {};
  parts.ai = action("spark", "정리", () => ao.menu("chats", parts.ai));  // the 정리 menu holds the old 'AI로 정리하기' too
  parts.select = action("list-check", "여러 개 선택", () => (ui.selecting ? endSelecting() : (ui.selecting = true, paint())));
  parts.select.setAttribute("aria-pressed", "false");
  parts.tools = action("list", "정렬", () => openMenu(parts.tools, [
    ...SORTS.map(([mode, label]) => ({ label, radio: true, checked: sortOf(null) === mode, onSelect: () => setSort(null, mode) })),
  ]));
  parts.tools.setAttribute("aria-haspopup", "menu");
  parts.search = action("search", "대화 검색", () => toggleSearch());
  // The tree read again by hand (a change elsewhere that this window has not heard of).
  parts.reload = action("sync", "목록 새로 고치기", () => app.loadChats().then(() => paint(), (error) => toast(error.message || String(error))));
  parts.search.setAttribute("aria-expanded", "false");
  const head = h("div", { class: "ex-head" },
    h("h2", { class: "sr" }, "대화"),
    btn("새 대화", () => app.newChat(null), { glyph: "plus", kind: "ex-new", attrs: { "data-key": "ex-new" } }),
    action("folder-plus", "새 폴더", () => newFolder(null)), parts.search, parts.reload);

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

  parts.barCount = h("span", { class: "ex-barcount", role: "status" });
  parts.barPin = h("button", { type: "button", class: "btn quiet small", "data-bulk": "", onclick: () => pinPicked() },
    icon("pin"), h("span", null, "고정"));
  parts.bar = h("div", { class: "ex-bar", role: "toolbar", "aria-label": "선택한 항목", hidden: true },
    parts.barCount,
    h("div", { class: "ex-barbtns" },
      btn("이동…", () => moveDialog(picked()), { kind: "quiet small", glyph: "move", attrs: { "data-bulk": "" } }),
      parts.barPin,
      btn("삭제", () => remove(picked()), { kind: "quiet small", glyph: "trash", attrs: { "data-bulk": "" } }),
      iconButton("x", "선택 끝내기", () => endSelecting(), { tip: "선택 끝내기 (Esc)", cls: "small" })));
  parts.nomatch = h("p", { class: "ex-note", hidden: true }, "이름이 맞는 항목이 없습니다.");
  parts.pins = h("div", { class: "ex-tree", role: "tree", "aria-multiselectable": "true", "aria-label": "고정한 대화" });
  parts.pinned = h("div", { class: "ex-pinned", hidden: true }, h("p", { class: "ex-cap ex-section" }, "고정"), parts.pins);
  parts.treeLabel = h("p", { class: "ex-cap ex-section", hidden: true }, "대화");
  parts.tree = h("div", { class: "ex-tree ex-main", role: "tree", "aria-multiselectable": "true", "aria-label": "대화" });
  parts.trees = h("div", { class: "ex-trees", hidden: true }, parts.pinned, parts.treeLabel, parts.nomatch, parts.tree);
  fold = attachFold(parts.tree, {
    key: "chat", project: () => app.state.id, prefs: { get: app.pref, set: app.setPref },
    nodes: () => {
      const nodes = app.state.chats?.nodes;
      if (!nodes) return null;
      const folders = new Set(nodes.filter((n) => n.type === "folder").map((n) => n.id));
      return nodes.map((n) => ({ id: n.id, parent: folders.has(n.parent) ? n.parent : null, folder: n.type === "folder" }));
    },
    stamp: () => app.state.chats?.nodes,
    rowSelector: ".ex-row", getId: (row) => row.dataset.id, getLevel: (row) => Number(row.getAttribute("aria-level")),
    isFolder: (row) => row.classList.contains("is-folder"), chevron: ".ex-chev", label: ".ex-title",
    active: () => (app.state.chats?.nodes?.some((n) => n.id === app.state.cid) ? app.state.cid : null),
    attention: () => (!fold.hasFolders() ? [] : app.state.chats?.nodes || []).filter((n) => n.type === "chat" && (app.busyChat(n.id) || app.isUnseen(n))).map((n) => n.id),
    legacyOpen: () => app.pref("expanded"), typeahead: true, rowToggles: () => true, onChange: () => paint(),
  });
  parts.results = h("div", { class: "ex-results", hidden: true });
  parts.empty = h("div", { class: "ex-empty", hidden: true }, icon("chat"),
    h("p", null, "질문을 보내면 이곳에 대화가 저장됩니다."));
  parts.loading = h("div", { class: "ex-loading", hidden: true });
  parts.status = h("p", { class: "sr", role: "status" });
  parts.scroll = h("div", { class: "ex-scroll", tabindex: "-1" }, parts.loading, parts.trees, parts.results, parts.empty);
  const org = ao.attach(app, "chats", { button: parts.ai, selected: () => picked(), refresh: () => app.loadChats(),
    empty: () => !model().nodes.some((n) => n.type === "folder"), legacy: { label: "AI로 정리하기 (직접 고르기)", run: () => openOrganize(app) } });
  ao.decorate("chats", parts.trees, (root) => [...root.querySelectorAll(".ex-row[data-id]")].map((row) => ({
    row, id: row.dataset.id, kind: row.classList.contains("is-folder") ? "folder" : "item", at: row.querySelector(".ex-count") })));
  const controls = h("div", { class: "ex-controls" },
    fold.bar(), h("div", { class: "ex-acts" }, parts.ai, parts.select, parts.tools));
  parts.root = h("section", { class: "ex", "aria-label": "대화 탐색기" },
    head, parts.searchBox, controls, org.slot, parts.bar, parts.scroll, parts.status);

  // `ui.closeMenu` clears aria-expanded on its anchor, which may be a folder row: put it back.
  new MutationObserver((records) => {
    for (const { target } of records) {
      if (!target.classList.contains("ex-row")) continue;
      set(target, "aria-expanded", target.classList.contains("is-folder") ? String(fold.isOpen(target.dataset.id)) : null);
    }
  }).observe(parts.trees, { subtree: true, attributeFilter: ["aria-expanded"] });

  parts.trees.addEventListener("keydown", onTreeKey);
  bz.liveTips(parts.trees, (row) => (row.dataset.kind === "folder" ? null : app.busyOf(row.dataset.id).tip));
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
  parts.scroll.addEventListener("pointerdown", (e) => { ui.touch = e.pointerType === "touch"; if (ui.drag) endDrag(); startPress(e); });
  parts.scroll.addEventListener("pointermove", movePress);
  for (const name of ["pointerup", "pointercancel", "scroll"]) parts.scroll.addEventListener(name, clearPress);
  parts.scroll.addEventListener("dragstart", onDragStart);
  parts.scroll.addEventListener("dragover", onDragOver);
  parts.scroll.addEventListener("drop", onDrop);
  parts.scroll.addEventListener("dragleave", (e) => {
    if (!parts.scroll.contains(e.relatedTarget)) { noHover(); outline(undefined); }
  });
  parts.scroll.addEventListener("dragend", () => endDrag());

  parts.root.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === "KeyN") {
      e.preventDefault();
      app.newChat(null);
    }
  });
  return parts;
}
