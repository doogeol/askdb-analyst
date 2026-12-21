// 대시보드 (design-dashboard-tree §4, docs/design-dash-grid.md): the page of one dashboard. A 12-column grid of cards placed
// freely (dashcards.js draws what is in them, dashlayout.js is the layout engine, dashgrid.js moves and sizes them by
// pointer and keys), an edit mode that keeps its changes as a list and a draft, and a refresh that
// only asks for what is out of date. The server keeps and runs the SQL; none of it comes to this page.
//
// For the shell (app.js): init(app) reset() enter() leave() paint(), and
//   open(id)  show the dashboard with this id     close()  leave it (an unsaved edit is kept as a draft)
//   dirty()   there is unsaved text in edit mode  pinnable(entry)  pin(cid, entry)  as before
// The page tells others of a change with the event `dash:changed` ({detail: {id, title}}) on `document`.
import { h, fill, btn, icon, openMenu, openDialog, confirmDialog, iconButton, toast, busy, viewhead, errorCallout, skeleton,
  downloadFrom, codeBlock } from "./ui.js";
import * as reports from "./reports.js";
import { openDashShare } from "./wikishare.js";
import * as keywords from "./keywords.js";
import * as cards from "./dashcards.js";
import * as appcards from "./dashapp.js";
import * as grid from "./dashgrid.js";
import * as lay from "./dashlayout.js";
import * as pick from "./dashpick.js";
import * as objects from "./dashobj.js";
import * as basis from "./basis.js";
import * as correct from "./correct.js";
import * as syncwork from "./syncwork.js";

export const pinnable = pick.pinnable;
// A page block of a chat answer, pinned as a web app card (the app card's 대시보드에 고정 in ask.js).
export const pinApp = (cid, entryId, n, title) => appcards.pinApp(app, cid, entryId, n, title,
  (target) => { if (app.openDash) app.openDash(target); else { open(target); app.go("dash"); } });
const AGAIN = 3000;      // ms before a refresh that a sync put off is asked for again
const DRAFT_AFTER = 2000;

let app, root, column, noteLine, syncRow, toolbar, gridEl, foot, say, head = null, headKey = "";
let id = null, data = null, error = null, turn = 0, timer = null, seen = null;
let computing = new Set(), editing = false, ops = [], draftTimer = null, draftAt = null, conflict = null, saving = false;
let drawn = new Map();  // card id -> {key, element}
let past = [], future = [], lastStep = null, dragger = null, memo = null;  // undo and redo: snapshots of `ops`
let toolbarParts = null;

const url = (rest = "") => `${app.base()}/dash/b/${id}${rest}`;
const short = (iso) => String(iso || "").slice(5, 16).replace("T", " ");
const fail = (failure) => app.fail(failure);

export function init(given) {
  app = given;
  app.openDash = openDashboard;
  root = document.getElementById("v-dash");
  noteLine = h("p", { class: "board-note", role: "status" });
  syncRow = h("div", { class: "board-sync" });
  toolbar = h("div", { class: "dc-toolbar", hidden: true });
  gridEl = h("div", { class: "dc-grid" });
  say = h("p", { class: "sr", role: "status", "aria-live": "polite" });
  foot = h("div", { class: "dc-foot", hidden: true });
  column = h("div", { class: "column board-column" }, h("p", { class: "dc-print-title" }), syncRow, noteLine, toolbar, gridEl);
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "대시보드 내용" }, column), foot, say);
  dragger = grid.attach(gridEl, {
    free: () => editing && isFree(),
    cardOf: (el) => el?.dataset.card || null,
    layout: () => { const now = view(); return { items: now.items, compact: now.compact }; },
    kindOf: (cid) => grid.kindOf(shown().find((c) => c.id === cid) || {}),
    nameOf: (cid) => nameOfId(cid),
    preview: (items, skip) => placeCards(items, skip),
    commit: (items, words, opts = {}) => setLayout(items, words, opts.step || null),
    cancel: () => placeCards(view().items),
    say: announce,
  });
  document.addEventListener("keydown", undoKeys);
}

// The CSS decides whether cards are free (wide) or in one column (under 700 px): one source.
const isFree = () => getComputedStyle(gridEl).getPropertyValue("--dc-free").trim() === "1";

// Undo and redo (Ctrl/Cmd+Z, Ctrl/Cmd+Shift+Z, Ctrl+Y) anywhere in edit mode but in a field or an open dialog.
function undoKeys(e) {
  if (!editing || !id || app.state.view !== "dash" || !(e.ctrlKey || e.metaKey) || e.altKey) return;
  const key = String(e.key).toLowerCase();
  const wantUndo = key === "z" && !e.shiftKey, wantRedo = (key === "z" && e.shiftKey) || (key === "y" && e.ctrlKey && !e.shiftKey);
  if (!wantUndo && !wantRedo) return;
  if (e.target?.closest?.("input, textarea, select, [contenteditable], dialog") || document.querySelector("dialog[open]")) return;
  e.preventDefault();
  if (wantUndo) undo(); else redo();
}

export function reset() {
  flushDraft();
  stop();
  turn += 1;
  id = data = error = seen = null;
  editing = saving = false;
  ops = [];
  conflict = null;
  computing = new Set();
  drawn = new Map();
  cards.forgetPages();
  headKey = "";
  past = [];
  future = [];
  head?.remove();
  head = null;
  if (gridEl) fill(gridEl);
  if (noteLine) noteLine.textContent = "";
  if (foot) foot.hidden = true;
}

export function enter() {
  if (id) load();
  else paint();
}

export function leave() {
  stop();
  flushDraft();
}

export function open(next) {
  if (next === id && data) { load(); return; }
  flushDraft();
  stop();
  turn += 1;
  id = next;
  data = error = seen = null;
  editing = saving = false;
  ops = [];
  past = [];
  future = [];
  conflict = null;
  computing = new Set();
  drawn = new Map();
  cards.forgetPages();
  paint();
  load();
}

export function close() {
  flushDraft();
  stop();
  turn += 1;
  id = data = null;
  editing = false;
  ops = [];
  past = [];
  future = [];
}

export const dirty = () => editing && ops.length > 0;

function stop() {
  clearTimeout(timer);
  timer = null;
}

const announce = (text) => {
  say.textContent = "";
  setTimeout(() => { say.textContent = text; }, 30);
};

// --- loading and refreshing ----------------------------------------------------------------------------------------

const current = (mine, which) => mine === turn && which === id;

// The dashboard as it is, then what is out of date is computed (all of it with `force`, one card with `only`).
async function load(force = false) {
  stop();
  const mine = ++turn, which = id;
  if (!which) return;
  seen = app.state.project?.warehouse.synced_at ?? null;
  syncwork.seen("board");
  try {
    let found = await app.api(url());
    if (!current(mine, which)) return;
    take(found);
    error = null;
    paint();
    const pending = found.cards.filter((c) => c.type === "query" && c.state === "pending");
    if (!found.warehouse || !(pending.length || force) || !found.cards.some((c) => c.type === "query")) return;
    computing = new Set(force ? found.cards.filter((c) => c.type === "query").map((c) => c.id) : pending.map((c) => c.id));
    paint();
    found = await app.api(url("/refresh"), "POST", { force });
    if (!current(mine, which)) return;
    computing = new Set();
    take(found);
    paint();
    // The server says it is busy (a restore, or the swap to new data): asked for again shortly. A running sync is no
    // reason to ask again: the cards were computed from the data that is read now.
    if ((found.busy || found.cards.some((c) => c.state === "pending")) && app.state.view === "dash") {
      timer = setTimeout(() => load(force && found.busy), AGAIN);
    }
  } catch (failure) {
    if (!current(mine, which)) return;
    computing = new Set();
    error = failure;
    paint();
    if (failure?.status === 404) app.reloadTree?.("dash");  // listed but gone (deleted in another window): the tree follows
  }
}

// While editing, the file the edit is based on stays (its sha is what a save sends); only the state of the cards moves.
function take(found) {
  if (editing && data && found.sha !== data.sha) {
    data = { ...data, cards: data.cards.map((c) => found.cards.find((n) => n.id === c.id && n.type === "query" && c.type === "query") || c),
      synced_at: found.synced_at, busy: found.busy, warehouse: found.warehouse };
    return;
  }
  data = found;
}

async function retry(cid) {
  const mine = turn, which = id;
  computing.add(cid);
  paint();
  try {
    const found = await app.api(url("/refresh"), "POST", { card: cid, force: true });
    if (!current(mine, which)) return;
    take(found);
  } catch (failure) {
    fail(failure);
  } finally {
    computing.delete(cid);
    paint();
  }
}

// --- the cards as shown ---------------------------------------------------------------------------------------------

// The layout the page shows: the server's own in view mode, the list's in edit mode (cached while neither changes).
const NONE = [];
function view() {
  if (!data) return { cards: [], items: {}, compact: true };
  const list = editing ? ops : NONE;
  if (memo && memo.data === data && memo.ops === list) return memo.value;
  memo = { data, ops: list, value: grid.layoutOf(data, list) };
  return memo.value;
}
const shown = () => view().cards;
const nameOfId = (cid) => { const card = shown().find((c) => c.id === cid); return card ? keywords.strip(cards.nameOf(card)) : ""; };
const titleNow = () => ops.findLast?.((o) => o.op === "title")?.title || data?.title || "";

const env = () => ({ app, page: data, editing, computing: (cid) => computing.has(cid), retry, fill: fillSlot, commit: change, reload: load });

// --- the head --------------------------------------------------------------------------------------------------------

function exportMenuItems() {
  const file = (kind) => () => downloadFrom(url(`/export.${kind}`), `dashboard.${kind}`);
  return [
    { label: "웹 문서 (.html)", icon: "export", onSelect: file("html") },
    app.hasExcel() && { label: "엑셀 (.xlsx)", icon: "down", onSelect: file("xlsx") },
    { label: "파워포인트 (.pptx)", icon: "slides", onSelect: file("pptx") },
    { label: "PDF (.pdf)", icon: "print", onSelect: savePdf },
  ].filter(Boolean);
}

function pageMenu() {
  const busyNow = editing || !data;
  return [
    { label: "전체 새로 고침", icon: "sync", disabled: !data?.warehouse, onSelect: () => load(true) },
    "sep",
    ...exportMenuItems().map((item) => ({ ...item, disabled: busyNow || !data.cards.length })),
    { label: "링크로 공유…", icon: "link", disabled: busyNow || !data.cards.length, onSelect: () => openDashShare(app, id, titleNow() || data.title) },
    { label: "예약 보고서", icon: "clock", disabled: busyNow, onSelect: () => reports.open(app, data.cards) },
    "sep",
    { label: "이름 바꾸기", icon: "edit", onSelect: () => head?.editTitle() },
    { label: "이동…", icon: "move", disabled: busyNow, onSelect: moveDashboard },
    { label: "복제", icon: "copy", disabled: busyNow, onSelect: duplicate },
    { label: "삭제", icon: "trash", danger: true, disabled: busyNow, onSelect: removeDashboard },
  ];
}

function paintHead() {
  if (!data) {
    if (head) { head.remove(); head = null; headKey = ""; }
    return;
  }
  const key = `${titleNow()} ${editing} ${saving} ${data.warehouse}`;
  if (key === headKey) return;
  headKey = key;
  const refresh = btn("새로 고침", (e) => { const shift = e.shiftKey; busy(e.currentTarget, () => load(shift)); },
    { glyph: "sync", attrs: { "data-key": "db-refresh", "aria-label": "새로 고침 (Shift: 전부 다시 계산)" } });
  refresh.hidden = !data.warehouse || editing || !data.cards.some((c) => c.type === "query");
  const edit = btn("편집", () => startEdit(), { glyph: "edit", attrs: { "data-key": "db-edit" } });
  edit.hidden = editing;
  const next = viewhead({ title: titleNow(), actions: [refresh, edit], menu: pageMenu,
    titleEdit: (value) => (editing ? commitOps(grid.record(ops.filter((o) => o.op !== "title"), { op: "title", title: value }))
      : change([{ op: "title", title: value }])) });
  const focused = head?.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
  if (focused) head.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function statusLine() {
  if (!data) return "";
  if (!data.cards.length) return "";
  if (!data.warehouse) return "자료를 동기화하면 카드를 계산합니다.";
  const at = data.synced_at ? short(data.synced_at) : "";
  const asking = computing.size ? " · 계산 중…" : "";
  return `${at ? `자료 기준 ${at}` : "자료 기준 시각을 알 수 없습니다"}${asking}`;
}

// --- painting --------------------------------------------------------------------------------------------------------

export function paint() {
  if (!gridEl) return;
  paintHead();
  fill(syncRow, id && data && data.warehouse ? syncwork.banner("board", () => load()) : null);
  if (data && !editing && (app.state.project?.warehouse.synced_at ?? null) !== seen) { load(); return; }
  if (!id) {
    drawn = new Map();
    fill(gridEl, h("p", { class: "board-empty" }, "왼쪽 목록에서 대시보드를 고르거나 새로 만드세요."));
    noteLine.textContent = "";
    toolbar.hidden = foot.hidden = true;
    return;
  }
  if (error) {
    drawn = new Map();
    noteLine.textContent = "";
    fill(gridEl, errorCallout(error, "대시보드를 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", () => load(), { attrs: { "data-key": "db-retry" } })));
    toolbar.hidden = foot.hidden = true;
    return;
  }
  if (!data) {
    fill(gridEl, skeleton());
    toolbar.hidden = foot.hidden = true;
    return;
  }
  column.querySelector(".dc-print-title").textContent = `${titleNow()}${data.synced_at ? ` · 자료 기준 ${short(data.synced_at)}` : ""}`;
  noteLine.textContent = statusLine();
  column.classList.toggle("editing", editing);
  paintToolbar();
  paintFoot();
  if (dragger?.busy()) return;
  const now = view(), list = now.cards;
  if (!list.length) {
    drawn = new Map();
    fill(gridEl, emptyState());
    return;
  }
  const next = new Map();
  const nodes = list.map((card) => {
    const rest = { ...card };  // the key holds nothing of the place: a move sets four properties on the kept element
    delete rest.w;
    delete rest.h;
    const key = JSON.stringify([rest, editing, computing.has(card.id), data.synced_at]);
    const held = drawn.get(card.id);
    const found = held?.key === key ? held : { key, element: cardNode(card) };
    next.set(card.id, found);
    return found.element;
  });
  drawn = next;
  if (nodes.length !== gridEl.children.length || nodes.some((node, i) => gridEl.children[i] !== node)) {
    const focused = gridEl.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
    gridEl.replaceChildren(...nodes);
    if (focused) gridEl.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }
  placeCards(now.items);
}

// Every card takes its rect (a move re-sets four properties; nothing is drawn again). `skip`: a card the drag places itself.
function placeCards(items, skip = null) {
  for (const el of gridEl.querySelectorAll(":scope > .dc-card")) {
    const cid = el.dataset.card, rect = items[cid];
    if (!rect || cid === skip) continue;
    grid.place(el, rect);
    const note = el.querySelector(".dc-size-note");
    if (note) note.textContent = grid.sizeWords(rect);
  }
}

function emptyState() {
  return h("div", { class: "board-empty dc-empty" }, h("p", null, "카드가 없습니다."),
    h("div", { class: "row" },
      btn("카드 추가", () => { if (!editing) startEdit().then(() => addMenu(toolbar.querySelector("[data-key=dc-add]"))); else addMenu(toolbar.querySelector("[data-key=dc-add]")); },
        { glyph: "plus", attrs: { "data-key": "dc-empty-add" } }),
      btn("대화로 가기", () => app.go("ask"), { kind: "quiet", glyph: "chat", attrs: { "data-key": "dc-empty-chat" } })));
}

const HINT = "카드 머리를 끌어 옮기고, 가장자리나 모서리를 끌어 크기를 바꿉니다. 손잡이에서 화살표로 옮기고 Shift+화살표로 크기를 바꿉니다.";

function paintToolbar() {
  toolbar.hidden = !editing;
  if (!editing) return;
  if (!toolbarParts) {
    const add = btn("카드 추가", (e) => addMenu(e.currentTarget), { glyph: "plus", menu: true, attrs: { "data-key": "dc-add" } });
    const undoButton = iconButton("undo", "실행 취소", () => undo());
    const redoButton = iconButton("redo", "다시 실행", () => redo());
    undoButton.setAttribute("data-key", "dc-undo");
    redoButton.setAttribute("data-key", "dc-redo");
    const fitAll = btn("내용에 맞추기", () => fitToContent(null), { glyph: "full", attrs: { "data-key": "dc-fit" } });
    const arrange = btn("자동 배치", (e) => openMenu(e.currentTarget, [
      { label: "순서대로", icon: "queue", onSelect: () => arrangeAll("order") },
      { label: "종류별로", icon: "dash", onSelect: () => arrangeAll("kind") },
    ]), { glyph: "queue", menu: true, attrs: { "data-key": "dc-arrange" } });
    const auto = btn("자동 정렬: 켜기", () => toggleCompact(), { glyph: "up", attrs: { "data-key": "dc-compact", "aria-pressed": "true" } });
    toolbarParts = { undoButton, redoButton, fitAll, auto };
    toolbar.append(add, undoButton, redoButton, fitAll, arrange, auto, h("span", { class: "dc-hint" }, HINT));
  }
  const { undoButton, redoButton, fitAll, auto } = toolbarParts;
  undoButton.disabled = !past.length;
  redoButton.disabled = !future.length;
  fitAll.disabled = !isFree() || !view().cards.length;
  const on = view().compact;
  auto.setAttribute("aria-pressed", String(on));
  auto.lastChild.textContent = on ? "자동 정렬: 켜기" : "자동 정렬: 끄기";
}

function paintFoot() {
  foot.hidden = !editing;
  if (!editing) return;
  const save = h("button", { type: "button", class: "btn primary", "data-key": "dc-save", onclick: (e) => busy(e.currentTarget, () => saveEdit()) },
    "저장");
  save.disabled = saving;
  const cancel = btn("취소", () => cancelEdit(), { attrs: { "data-key": "dc-cancel" } });
  fill(foot,
    conflict && h("div", { class: "dc-conflict", role: "alert" },
      h("p", null, icon("warn"), "다른 곳에서 바뀌었습니다. 내 변경은 아직 저장되지 않았습니다."),
      h("div", { class: "row" },
        btn("내 변경 다시 적용", () => reapply(), { kind: "small", attrs: { "data-key": "dc-reapply" } }),
        btn("서버 것 보기", () => discardEdit(), { kind: "small", attrs: { "data-key": "dc-server" } }))),
    h("div", { class: "dc-foot-bar" },
      h("span", { class: "dc-foot-state" }, !ops.length ? "바꾼 것 없음" : draftAt ? `${ops.length}가지 변경 · 임시 저장 ${draftAt}` : `${ops.length}가지 변경 · 저장 전`),
      h("span", { class: "dc-foot-actions" }, cancel, save)));
}

// --- one card --------------------------------------------------------------------------------------------------------

function chipFor(card) {
  if (card.type !== "query") return null;
  if (card.state === "pending") return h("span", { class: "chip" }, computing.has(card.id) ? "계산 중" : "대기");
  if (card.state === "error") return h("span", { class: "chip warn" }, "오류");
  if (card.synced_at && data.synced_at && card.synced_at < data.synced_at) return h("span", { class: "chip warn" }, "이전 자료");
  return null;
}

function timesOf(card) {
  if (card.type === "query" && card.state === "ok") {
    const differs = card.synced_at && card.synced_at !== data.synced_at;
    if (differs) return `자료 기준 ${short(card.synced_at)}${card.ran_at ? ` · 계산 ${short(card.ran_at)}` : ""}`;
  }
  // A card made from an answer says when that answer was made (a kept result and a drawing say it in their own body).
  // A query card is of the data it was computed from (said above), never of the answer it came from.
  const own = card.type === "snap" || card.type === "svg" || card.type === "query";
  return card.as_of && !own ? `${short(card.as_of)} 기준` : null;
}

const RESIZE = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];

function cardNode(card) {
  const spec = cards.specOf(card.type);
  const titled = !!spec.titled;
  const name = keywords.strip(cards.nameOf(card));  // a heading carries no keyword marks
  const titleId = `dc-t-${card.id}`;
  const more = iconButton("more", `카드 메뉴: ${name}`, () => openMenu(more, cardMenu(card)), { tip: "카드 메뉴" });
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("data-key", `dc-menu-${card.id}`);
  const handle = editing && h("button", { type: "button", class: "dc-handle", "aria-roledescription": "옮길 수 있는 카드",
    "aria-label": `${name} 옮기기`, "data-key": `dc-handle-${card.id}`,
    title: "끌어서 옮기기 (또는 화살표, 크기는 Shift+화살표)" }, icon("move"));
  const times = timesOf(card);
  const body = h("div", { class: "dc-body" }, spec.body(card, env()));
  const typeClass = `t-${cards.known(card.type) ? card.type : "unknown"}`;
  return h("article", { class: `card dc-card g ${typeClass}${titled ? "" : " untitled"}${card.fresh ? " fresh" : ""}`,
    "aria-labelledby": titleId, "data-card": card.id },
  h("header", null, handle, h("h2", { id: titleId, title: keywords.strip(card.question || "") || null }, name), chipFor(card), more),
  body, times && h("p", { class: "dc-times" }, times),
  editing && RESIZE.map((where) => h("span", { class: `dc-rz rz-${where}`, "aria-hidden": "true" })),
  editing && h("span", { class: "dc-size-note" }));
}

function cardMenu(card) {
  const spec = cards.specOf(card.type);
  const query = card.type === "query" && card.from;
  const out = [];
  if (query && !card.fresh) {
    out.push({ label: "근거 보기", icon: "book", onSelect: () => showBasis(card) },
      { label: "정정", icon: "edit", onSelect: () => correctAnswer(card) });
  }
  if (card.from?.chat && !card.fresh) {
    out.push({ label: "원본 열기 (대화의 답)", icon: "chat", onSelect: () => app.openChat(card.from.chat, { entry: card.from.entry }) });
  }
  if (card.type === "query") out.push({ label: "다시 계산", icon: "sync", disabled: !data.warehouse || computing.has(card.id), onSelect: () => retry(card.id) });
  if (card.type === "query" && card.state === "ok" && !editing && !card.fresh) {
    out.push({ label: "결과를 카드에 저장…", icon: "doc", onSelect: () => keepResult(card) });
  }
  if (editing) {
    out.push("sep");
    if (spec.titled) out.push({ label: "이름 바꾸기", icon: "edit", onSelect: () => renameCard(card) });
    if (spec.edit) out.push({ label: spec.editLabel || "내용 고치기", icon: "edit", onSelect: () => editCard(card) });
    if (spec.menu) out.push(...spec.menu(card, env()));
    const kind = lay.KINDS[grid.kindOf(card)] || lay.KINDS.other;
    const rect = view().items[card.id] || [0, 0, kind.w, kind.h];
    const is = (w, h) => rect[2] === w && rect[3] === h;
    out.push({ label: "크기: 작게", icon: "collapse", disabled: is(...kind.small), onSelect: () => preset(card, kind.small[0], kind.small[1]) },
      { label: "크기: 보통", icon: "width", disabled: is(kind.w, kind.h), onSelect: () => preset(card, kind.w, kind.h) },
      { label: "크기: 크게", icon: "expand-right", disabled: is(...kind.large), onSelect: () => preset(card, kind.large[0], kind.large[1]) },
      { label: "크기: 전체 폭", icon: "full", disabled: rect[2] === 12, onSelect: () => preset(card, 12, rect[3]) },
      { label: "내용에 맞추기", icon: "down", disabled: !isFree(), onSelect: () => fitToContent(card) },
      "sep", { label: "카드 삭제", icon: "trash", danger: true, onSelect: () => dropCard(card) });
  } else {
    if (spec.menu && !card.fresh) out.push(...spec.menu(card, env()));
    out.push("sep");
    if (card.type !== "app" && !card.fresh) out.push({ label: "다른 대시보드로 옮기기…", icon: "move", onSelect: () => moveCard(card) });
    out.push({ label: "카드 삭제", icon: "trash", danger: true, onSelect: () => dropCard(card) });
  }
  return out;
}

// The result as it is now goes into the file (masked and cut by the server), after a yes that says where it will travel.
async function keepResult(card) {
  if (editing) return;
  const yes = await confirmDialog({ title: "결과를 카드에 저장", ok: "저장",
    text: "지금 결과를 이 대시보드 파일에 저장합니다. 파일을 공유하거나 내보내면 이 값도 함께 갑니다. 민감한 열은 가립니다." });
  if (!yes || editing) return;
  const which = id;
  try {
    const got = await app.api(url(`/cards/${card.id}/snapshot`), "POST", { sha: data.sha, keep: true });
    if (which !== id) return;
    if (!editing && got.dashboard) take(got.dashboard);
    toast("결과를 카드에 저장했습니다");
  } catch (failure) {
    fail(failure);
  } finally {
    if (which === id) paint();
  }
}

// --- answers: 근거 and 정정 -------------------------------------------------------------------------------------------

async function answerOf(card) {
  try {
    const got = await app.api(`${app.base()}/chats/${encodeURIComponent(card.from.chat)}`);
    const index = got.entries.findIndex((e) => e.id === card.from.entry);
    if (index >= 0) return { entry: got.entries[index], turn: got.entries.slice(0, index + 1).filter((e) => e.question).length || 1 };
  } catch (failure) {
    if (failure.status !== 404) { fail(failure); return null; }
  }
  toast("원래 답을 찾을 수 없습니다. 대화가 지워졌을 수 있습니다.");
  return null;
}

async function showBasis(card) {
  const found = await answerOf(card);
  if (!found) return;
  const { entry } = found;
  const panel = h("div", { class: "basis-panel" });
  const parts = { documents: [], sql: app.advanced(), open: (sql) => { dialog.close(); app.openSql(sql); },
    code: (text, key, lang = "sql") => codeBlock(text, lang ? { lang, key } : { key }), tokens: null };
  if (basis.has(entry, parts)) basis.fillPanel(panel, entry, parts);
  else panel.append(h("p", { class: "basis-note" }, "이 답에는 근거 정보가 없습니다."));
  const dialog = openDialog({ title: `근거: ${card.title}`, wide: true, body: panel, footer: [btn("닫기", () => dialog.close())] });
}

async function correctAnswer(card) {
  const found = await answerOf(card);
  if (found) correct.open(card.from.chat, found.entry, found.turn);
}

// --- changes: view mode sends them at once, edit mode lists them ----------------------------------------------------------

async function change(list) {
  try {
    const done = await app.api(url(), "PATCH", { sha: data.sha, ops: list });
    data = done.dashboard;
    announceChange();
  } catch (failure) {
    if (failure.code === "changed") { toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다."); await load(); return; }
    fail(failure);
    headKey = "";  // a title that was not accepted goes back
  }
  paint();
}

function announceChange() {
  document.dispatchEvent(new CustomEvent("dash:changed", { detail: { id, title: data.title } }));
}

async function dropCard(card) {
  if (editing) { commitOps(grid.record(ops, { op: "remove", id: card.id })); announce(`‘${cards.nameOf(card)}’ 카드를 뺐습니다. 저장하면 지워집니다.`); return; }
  const sure = await confirmDialog({ title: "카드 삭제", ok: "삭제", danger: true,
    text: `‘${cards.nameOf(card)}’ 카드를 뗄까요? 대화와 답은 지워지지 않습니다.` });
  if (sure) await change([{ op: "remove", id: card.id }]);
}

async function moveCard(card) {
  let tree;
  try {
    tree = await app.api(`${app.base()}/dash`);
  } catch (failure) { fail(failure); return; }
  const others = tree.dashboards.filter((d) => d.id && d.id !== id);
  if (!others.length) { toast("옮길 다른 대시보드가 없습니다. 새 대시보드를 만드세요."); return; }
  const select = h("select", { class: "input", id: "dc-move-to", "aria-label": "옮길 대시보드" },
    others.map((d) => h("option", { value: d.id }, d.path.replace(/\.dash\.json$/, ""))));
  const ok = h("button", { type: "submit", class: "btn primary" }, "옮기기");
  const dialog = openDialog({
    title: "다른 대시보드로 옮기기",
    body: [h("div", { class: "field" }, h("label", { for: "dc-move-to" }, `‘${cards.nameOf(card)}’ 카드를 옮길 곳`), select),
      h("p", { class: "help" }, "카드는 그 대시보드의 맨 끝에 놓입니다.")],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const to = others.find((d) => d.id === select.value);
      try {
        await app.api(url(`/cards/${card.id}/move`), "POST", { sha: data.sha, to: to.id, to_sha: to.sha });
        dialog.close();
        toast(`‘${cards.nameOf(card)}’ 카드를 옮겼습니다`, { action: { label: "그 대시보드 열기", onclick: () => goto(to.id) } });
        announceChange();
        await load();
      } catch (failure) {
        if (failure.code === "changed") { dialog.close(); toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다."); await load(); return; }
        dialog.setError(failure);
      }
    }),
  });
}

// --- the dashboard itself: rename (title edit), move, duplicate, delete -----------------------------------------------------

// To a dashboard from anywhere (the chat's 고정됨 chip, a toast): the page is shown first, then the dashboard is opened.
export function openDashboard(target) {
  open(target);
  app.go("dash");
}
const goto = openDashboard;

async function duplicate() {
  try {
    const made = await app.api(`${app.base()}/dash/duplicate`, "POST", { id });
    announceChange();
    toast("복제했습니다", { action: { label: "열기", onclick: () => goto(made.id) } });
  } catch (failure) { fail(failure); }
}

async function removeDashboard() {
  const sure = await confirmDialog({ title: "대시보드 삭제", ok: "휴지통으로", danger: true,
    text: `‘${data.title}’ 대시보드를 휴지통으로 옮길까요? 휴지통에서 되돌릴 수 있습니다.` });
  if (!sure) return;
  try {
    await app.api(`${app.base()}/dash/delete`, "POST", { type: "dashboard", id, sha: data.sha });
  } catch (failure) {
    if (failure.code === "changed") { toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다."); await load(); return; }
    fail(failure);
    return;
  }
  announceChange();
  toast("휴지통으로 옮겼습니다");
  close();
  app.go("dash");
}

async function moveDashboard() {
  let list;
  try {
    list = await app.api(`${app.base()}/dash`);
  } catch (failure) { fail(failure); return; }
  const select = h("select", { class: "input", id: "dc-folder", "aria-label": "옮길 폴더" },
    h("option", { value: "" }, "(맨 위)"), list.folders.map((f) => h("option", { value: f.path }, f.path)));
  select.value = data.folder || "";
  const ok = h("button", { type: "submit", class: "btn primary" }, "옮기기");
  const dialog = openDialog({
    title: "대시보드 이동", body: h("div", { class: "field" }, h("label", { for: "dc-folder" }, "폴더"), select),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      try {
        await app.api(`${app.base()}/dash/move`, "POST", { type: "dashboard", id, to: select.value, sha: data.sha });
        dialog.close();
        announceChange();
        await load();
      } catch (failure) {
        dialog.setError(failure);
      }
    }),
  });
}

// --- edit mode ------------------------------------------------------------------------------------------------------

function changed() {
  conflict = null;
  paint();
  clearTimeout(draftTimer);
  draftTimer = setTimeout(putDraft, DRAFT_AFTER);
}

const hasWork = () => ops.length > 0;

async function putDraft() {
  clearTimeout(draftTimer);
  draftTimer = null;
  if (!editing || !id || !data) return;
  if (!hasWork()) { app.api(url("/draft"), "DELETE").catch(() => {}); draftAt = null; return; }
  try {
    const saved = await app.api(url("/draft"), "PUT", { sha: data.sha, ops });
    draftAt = String(saved.saved_at || "").slice(11, 16);
    paintFoot();
  } catch {
    draftAt = null;  // the foot says "저장 전"; a lost connection has its own banner
  }
}

// Leaving the page, or another dashboard: what is unsaved goes to the draft now.
function flushDraft() {
  if (!draftTimer || !editing || !id || !data) return;
  clearTimeout(draftTimer);
  draftTimer = null;
  app.api(url("/draft"), "PUT", { sha: data.sha, ops }, { keepalive: true }).catch(() => {});
}

async function startEdit() {
  if (editing || !data) return;
  let resume = null;
  if (data.draft) {
    let found = null;
    try { found = await app.api(url("/draft")); } catch { found = null; }
    if (found?.ops?.length) {
      const words = found.stale ? "저장하지 않은 변경이 있습니다. 다만 그 뒤에 파일이 바뀌어 일부는 맞지 않을 수 있습니다." : "저장하지 않은 변경이 있습니다.";
      const answer = await askDraft(words, found.saved_at);
      if (answer === null) return;
      if (answer === "resume") resume = found.ops;
      else await app.api(url("/draft"), "DELETE").catch(() => {});
    }
  }
  editing = true;
  forgetHistory();
  ops = resume || [];
  conflict = null;
  draftAt = resume ? "" : null;
  headKey = "";
  drawn = new Map();
  paint();
  if (resume) announce("이어서 편집합니다.");
  gridEl.querySelector(".dc-handle")?.focus({ preventScroll: true });
}

// Asked before edit mode opens, as the wiki does: 이어서 편집 / 버리기 (Esc leaves the page as it was).
function askDraft(words, at) {
  return new Promise((resolve) => {
    let answer = null;
    const resume = h("button", { type: "button", class: "btn primary", onclick: () => { answer = "resume"; dialog.close(); } }, "이어서 편집");
    const dialog = openDialog({
      title: "저장하지 않은 변경", body: h("p", null, `${words}${at ? ` (임시 저장 ${short(at)})` : ""}`),
      footer: [btn("버리기", () => { answer = "discard"; dialog.close(); }), resume], onClose: () => resolve(answer),
    });
    resume.focus();
  });
}

async function leaveEdit() {
  editing = false;
  forgetHistory();
  ops = [];
  conflict = null;
  draftAt = null;
  clearTimeout(draftTimer);
  draftTimer = null;
  headKey = "";
  drawn = new Map();
  paint();
  gridEl.closest(".scroll")?.focus?.({ preventScroll: true });
  head?.querySelector("[data-key=db-edit]")?.focus({ preventScroll: true });
}

async function cancelEdit() {
  if (hasWork()) {
    const sure = await confirmDialog({ title: "변경 버리기", ok: "버리기", danger: true, text: `${ops.length}가지 변경을 저장하지 않고 버릴까요?` });
    if (!sure) return;
  }
  await app.api(url("/draft"), "DELETE").catch(() => {});
  await leaveEdit();
}

async function discardEdit() {
  await app.api(url("/draft"), "DELETE").catch(() => {});
  await leaveEdit();
  await load();
}

// Take the file as it is now and keep the list: what no longer fits is told by the server at the next save.
async function reapply() {
  try {
    const found = await app.api(url());
    data = found;
    conflict = null;
    forgetHistory();
    drawn = new Map();
    paint();
    announce("서버의 파일을 불러왔습니다. 내 변경은 그대로입니다. 저장을 다시 누르세요.");
  } catch (failure) { fail(failure); }
}

// One save is up to two requests: the changes, then the layout (a card made now has no id until the first is answered).
async function saveEdit({ stay = false } = {}) {
  if (saving) return false;
  if (!hasWork()) { if (!stay) { await app.api(url("/draft"), "DELETE").catch(() => {}); await leaveEdit(); } return true; }
  saving = true;
  clearTimeout(draftTimer);
  paintFoot();
  try {
    const todo = grid.plan(data, ops);
    let done = await app.api(url(), "PATCH", { sha: data.sha, ops: todo.first });
    const second = todo.then(done.made);
    if (second) {
      try {
        done = await app.api(url(), "PATCH", { sha: done.sha, ops: [second] });
      } catch (failure) {
        toast("변경은 저장했지만 배치는 저장하지 못했습니다. 다시 배치해 보세요.");
      }
    }
    data = done.dashboard;
    saving = false;
    announceChange();
    await app.api(url("/draft"), "DELETE").catch(() => {});
    ops = [];
    forgetHistory();
    draftAt = null;
    if (stay) { headKey = ""; drawn = new Map(); paint(); } else { await leaveEdit(); toast("저장했습니다"); }
    if (data.cards.some((c) => c.state === "pending")) load();
    return true;
  } catch (failure) {
    saving = false;
    if (failure.code === "changed") { conflict = true; paint(); announce("다른 곳에서 바뀌었습니다."); return false; }
    fail(failure);
    paint();
    return false;
  }
}

// An action that writes to the server on its own (a pinned answer) saves the list first.
async function afterSaving(work) {
  if (editing && hasWork()) {
    const sure = await confirmDialog({ title: "먼저 저장합니다", ok: "저장하고 계속", text: "답을 넣으려면 지금까지의 변경을 먼저 저장해야 합니다." });
    if (!sure || !(await saveEdit({ stay: true }))) return;
  }
  await work();
}

// --- one change, undo and redo -------------------------------------------------------------------------------------------

// Every change of the list goes through here: the list before it is one undo step. `step`: the key of a run of keyboard
// steps on one card, which together are one entry.
function commitOps(next, step = null) {
  if (!(step && step === lastStep)) {
    past.push(ops);
    if (past.length > 100) past.shift();
  }
  future = [];
  lastStep = step;
  ops = next;
  changed();
}

function undo() {
  if (!past.length) { announce("되돌릴 것이 없습니다"); return; }
  future.push(ops);
  ops = past.pop();
  lastStep = null;
  changed();
  announce("실행 취소했습니다");
}

function redo() {
  if (!future.length) { announce("다시 실행할 것이 없습니다"); return; }
  past.push(ops);
  ops = future.pop();
  lastStep = null;
  changed();
  announce("다시 실행했습니다");
}

const forgetHistory = () => { past = []; future = []; lastStep = null; };

// The layout of the list with `items` (and the flag `compacting`, else the present one): one `layout` op.
function setLayout(items, words, step = null, compacting = view().compact) {
  commitOps(grid.record(ops, { op: "layout", items, compact: compacting }), step);
  if (words) announce(words);
}

// 크기: a preset sets w and h (a wide card keeps its place inside the 12 columns), then the others make room.
function preset(card, w, hh) {
  const now = view(), rect = now.items[card.id];
  if (!rect) return;
  const work = { ...now.items, [card.id]: [Math.min(rect[0], 12 - w), rect[1], w, hh] };
  let out = lay.sweep(work, card.id, true);
  if (now.compact) out = lay.compact(out);
  setLayout(out, grid.sizeWords([0, 0, w, hh]));
}

function toggleCompact() {
  const now = view(), on = !now.compact;
  setLayout(on ? lay.compact(now.items) : now.items, on ? "자동 정렬을 켰습니다. 빈 줄을 위로 채웁니다." : "자동 정렬을 껐습니다. 카드를 빈 곳에 둘 수 있습니다.", null, on);
}

// 자동 배치: 순서대로 keeps the reading order and every size; 종류별로 gathers small cards first, then drawings, then
// wide ones, in the same order inside each group.
function arrangeAll(mode) {
  const now = view(), order = lay.readingOrder(now.items), by = new Map(now.cards.map((c) => [c.id, c]));
  const kindOf = (cid) => lay.KINDS[grid.kindOf(by.get(cid))] || lay.KINDS.other;
  const sizes = {};
  let sorted = order;
  if (mode === "kind") {
    sorted = order.map((cid, at) => [cid, at]).sort((a, b) => kindOf(a[0]).rank - kindOf(b[0]).rank || a[1] - b[1]).map((pair) => pair[0]);
    for (const cid of order) {
      const k = kindOf(cid), hh = now.items[cid][3];
      sizes[cid] = k.rank === 0 ? [k.w, hh] : k.rank === 1 ? [6, hh] : [12, hh];
    }
  } else for (const cid of order) sizes[cid] = [now.items[cid][2], now.items[cid][3]];
  setLayout(lay.autoArrange(now.items, sorted, sizes, now.compact), mode === "kind" ? "종류별로 다시 배치했습니다" : "순서대로 다시 배치했습니다");
}

// --- 내용에 맞추기 -------------------------------------------------------------------------------------------------------------

const FIT_CAP = 16;
const TABLE_ROWS = 12;

// The height in rows a card wants at its present width, or null when it cannot be measured.
// `natural`: the body's natural px height of a card measured in a pass of its own (number, link, text, wiki, diagram...).
function wantedRows(card, el, natural) {
  const k = lay.KINDS[grid.kindOf(card)] || lay.KINDS.other, kind = grid.kindOf(card);
  const cap = Math.min(k.maxH, FIT_CAP);
  const rows = (px) => Math.max(2, Math.min(cap, lay.fitRows(px)));
  const body = el.querySelector(":scope > .dc-body");
  if (!body) return null;
  const chrome = el.offsetHeight - body.clientHeight;
  if (kind === "table") {
    const table = body.querySelector("table");
    if (!table) return natural.has(card.id) ? rows(chrome + natural.get(card.id)) : null;
    const wrap = body.querySelector(".tablewrap"), box = wrap?.closest(".tablecard");
    const extra = wrap && box ? Math.max(0, box.offsetHeight - wrap.clientHeight) : 0;
    const first = table.tBodies[0]?.rows[0];
    const count = table.tBodies[0]?.rows.length || 0;
    return rows(chrome + extra + (table.tHead?.offsetHeight || 0) + Math.min(count, TABLE_ROWS) * (first?.offsetHeight || 32));
  }
  // A chart: its aspect at this width, or what it really takes with its legend and buttons when that is more.
  if (kind === "chart") return rows(chrome + Math.max(natural.get(card.id) || 0, Math.max(180, Math.min(420, Math.round(body.clientWidth * 0.45)))));
  if (kind === "image") {
    const img = body.querySelector("img");
    if (!img || !img.naturalWidth) return null;
    return rows(chrome + Math.round(body.clientWidth * img.naturalHeight / img.naturalWidth));
  }
  if (kind === "svg") return null;
  if (kind === "app") {
    const frame = body.querySelector(".dap-stage > iframe"), wanted = appcards.fitHeight(card.id);
    if (!frame || !wanted) return null;
    return rows(chrome + Math.max(0, body.clientHeight - frame.clientHeight) + wanted);
  }
  return natural.has(card.id) ? rows(chrome + natural.get(card.id)) : null;
}

// One card (`only`) or all: only the height changes, at the present width. One layout op.
function fitToContent(only) {
  if (!isFree()) return;
  const now = view(), targets = only ? now.cards.filter((c) => c.id === only.id) : now.cards;
  const elements = new Map();
  for (const card of targets) {
    const el = gridEl.querySelector(`:scope > [data-card="${CSS.escape(card.id)}"]`);
    if (el) elements.set(card.id, el);
  }
  // Natural heights: the class `measuring` on every card that needs it, all read, all taken off (one reflow).
  const natural = new Map(), measured = [];
  for (const card of targets) {
    const kind = grid.kindOf(card), el = elements.get(card.id);
    if (!el || ["image", "svg", "app"].includes(kind)) continue;
    if (kind === "table" && el.querySelector("table")) continue;
    measured.push([card.id, el]);
  }
  for (const [, el] of measured) el.classList.add("measuring");
  for (const [cid, el] of measured) natural.set(cid, el.querySelector(":scope > .dc-body").offsetHeight);
  for (const [, el] of measured) el.classList.remove("measuring");
  const next = {};
  for (const cid of Object.keys(now.items)) next[cid] = now.items[cid].slice();
  let count = 0, last = 0;
  for (const card of targets) {
    const el = elements.get(card.id), rect = next[card.id];
    if (!el || !rect) continue;
    const hh = wantedRows(card, el, natural);
    if (hh === null || hh === rect[3]) continue;
    rect[3] = hh;
    count += 1;
    last = hh;
  }
  if (!count) { announce(only && !elements.size ? "이 카드는 내용에 맞출 수 없습니다." : "이미 내용에 맞습니다"); return; }
  let out;
  if (only) out = lay.resizeFrom(now.items, only.id, "s", 0, last - now.items[only.id][3], { minW: 2, maxW: 12, minH: 2, maxH: 24 }, now.compact);
  else {
    out = lay.sweep(next, null, false);
    if (now.compact) out = lay.compact(out);
  }
  setLayout(out, only ? `내용에 맞췄습니다 · 높이 ${last}줄` : `카드 ${count}장을 내용에 맞췄습니다`);
}

async function renameCard(card) {
  const field = h("input", { type: "text", class: "input", maxlength: "80", value: card.title, "aria-label": "카드 이름", autocomplete: "off" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "이름 바꾸기", body: h("div", { class: "field" }, field), footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const title = field.value.trim();
      if (!title) { field.focus(); return; }
      dialog.close();
      commitOps(grid.record(ops, { op: "card", id: card.id, title }));
    },
  });
  field.focus();
  field.select();
}

async function editCard(card) {
  const fields = await cards.specOf(card.type).edit(card, env());
  if (!fields) return;
  commitOps(grid.record(ops, { ...fields, id: card.id }));
}

function addMenu(anchor) {
  if (!anchor) return;
  const add = (type) => async () => {
    const fields = await cards.specOf(type).edit(null, env());
    if (!fields) return;
    const tmp = grid.tmpId();
    commitOps([...ops, { ...fields, tmp }]);
    announce(`${cards.labelOf(type)} 카드를 빈 자리에 넣었습니다. 저장하면 만들어집니다.`);
    gridEl.querySelector(`[data-key="dc-handle-${CSS.escape(tmp)}"]`)?.focus({ preventScroll: true });
  };
  openMenu(anchor, [
    { label: "답에서 고르기", icon: "chat", onSelect: () => addAnswer() },
    { label: "글", icon: "doc", onSelect: add("text") },
    { label: "링크", icon: "link", onSelect: add("link") },
    { label: "그림", icon: "image", onSelect: add("image") },
    { label: "위키 문서", icon: "book", onSelect: add("wiki") },
    { label: "다이어그램", icon: "diagram", onSelect: add("diagram") },
    { label: "웹 앱", icon: "window", onSelect: add("app") },
  ]);
}

async function addAnswer() {
  const chosen = await pick.pickAnswer(app, { title: "답에서 고르기", ok: "카드로 넣기" });
  if (!chosen) return;
  await afterSaving(async () => {
    try {
      const made = await app.api(url("/cards"), "POST", { sha: data.sha, ...chosen });
      announceChange();
      toast(`‘${made.title}’ 카드를 넣었습니다`);
    } catch (failure) {
      if (failure.code === "changed") toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다.");
      else fail(failure);
    }
    headKey = "";
    drawn = new Map();
    await load();
  });
}

async function fillSlot(slot) {
  const chosen = await pick.pickAnswer(app, { title: "빈 칸 채우기", ok: "채우기", want: slot.want === "app" ? null : slot.want });
  if (!chosen) return;
  await afterSaving(async () => {
    try {
      const done = await app.api(url(), "PATCH", { sha: data.sha, ops: [{ op: "fill", id: slot.id, ...chosen }] });
      data = done.dashboard;
      announceChange();
    } catch (failure) {
      if (failure.code === "changed") toast("다른 곳에서 바뀌었습니다. 새로 불러옵니다.");
      else fail(failure);
    }
    drawn = new Map();
    await load();
  });
}

// --- printing ---------------------------------------------------------------------------------------------------------

// PDF: the server's file first (the exported page with a picture of each app's screen, drawn by Edge or Chrome on this
// PC); when it has no browser for it, the browser's print window, where every row of every table goes on paper and a
// running app prints as it is.
let pdfBusy = false;
async function savePdf() {
  if (pdfBusy) return;
  pdfBusy = true;
  toast("PDF를 만드는 중…");
  let response = null;
  try {
    response = await fetch(url("/export.pdf"));
  } catch { /* no server: the print window */ }
  try {
    if (response?.ok) {
      const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
      let file = "dashboard.pdf";
      try { file = named ? decodeURIComponent(named[1]) : file; } catch { /* keep it */ }
      const blobUrl = URL.createObjectURL(await response.blob());
      const link = h("a", { href: blobUrl, download: file, hidden: true });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
      return;
    }
    const said = response ? await response.json().catch(() => ({})) : {};
    if (response && !(response.status === 409 && ["no_browser", "render_failed"].includes(said.code))) {
      toast(said.error || `PDF를 만들지 못했습니다 (HTTP ${response.status})`);
      return;
    }
    if (said.error) toast(said.error, { ms: 8000 });
    printPage();
  } finally {
    pdfBusy = false;
  }
}

function printPage() {
  toast("인쇄 창에서 'PDF로 저장'을 고르세요", { ms: 8000 });
  setTimeout(() => {
    const folds = [...gridEl.querySelectorAll(".tablecard")].map((box) => box.unfold?.());
    window.print();
    folds.forEach((fold) => fold?.());
  }, 200);
}

// --- pinning an answer from a conversation (kept for the old call) ---------------------------------------------------------

export function pin(cid, entry) {
  objects.openPicker({ cid, entry, objects: [{ kind: "answer" }] });
}
