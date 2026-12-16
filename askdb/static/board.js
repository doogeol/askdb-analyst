// 대시보드 (design-dashboard-tree §4): the page of one dashboard. A 12-column grid of cards (dashcards.js draws what is in
// them, dashgrid.js moves and sizes them), an edit mode that keeps its changes as a list and a draft, and a refresh that
// only asks for what is out of date. The server keeps and runs the SQL; none of it comes to this page.
//
// For the shell (app.js): init(app) reset() enter() leave() paint(), and
//   open(id)  show the dashboard with this id     close()  leave it (an unsaved edit is kept as a draft)
//   dirty()   there is unsaved text in edit mode  pinnable(entry)  pin(cid, entry)  as before
// The page tells others of a change with the event `dash:changed` ({detail: {id, title}}) on `document`.
import { h, fill, btn, icon, openMenu, openDialog, confirmDialog, iconButton, toast, busy, viewhead, errorCallout, skeleton,
  downloadFrom, codeBlock } from "./ui.js";
import * as reports from "./reports.js";
import * as keywords from "./keywords.js";
import * as cards from "./dashcards.js";
import * as appcards from "./dashapp.js";
import * as grid from "./dashgrid.js";
import * as pick from "./dashpick.js";
import * as objects from "./dashobj.js";
import * as basis from "./basis.js";
import * as correct from "./correct.js";

export const pinnable = pick.pinnable;
// A page block of a chat answer, pinned as a web app card (the app card's 대시보드에 고정 in ask.js).
export const pinApp = (cid, entryId, n, title) => appcards.pinApp(app, cid, entryId, n, title,
  (target) => { if (app.openDash) app.openDash(target); else { open(target); app.go("dash"); } });
const AGAIN = 3000;      // ms before a refresh that a sync put off is asked for again
const DRAFT_AFTER = 2000;

let app, root, column, noteLine, toolbar, gridEl, foot, say, head = null, headKey = "";
let id = null, data = null, error = null, turn = 0, timer = null, seen = null;
let computing = new Set(), editing = false, ops = [], draftTimer = null, draftAt = null, conflict = null, saving = false;
let drawn = new Map();  // card id -> {key, element}

const url = (rest = "") => `${app.base()}/dash/b/${id}${rest}`;
const short = (iso) => String(iso || "").slice(5, 16).replace("T", " ");
const fail = (failure) => app.fail(failure);

export function init(given) {
  app = given;
  app.openDash = openDashboard;
  root = document.getElementById("v-dash");
  noteLine = h("p", { class: "board-note", role: "status" });
  toolbar = h("div", { class: "dc-toolbar", hidden: true });
  gridEl = h("div", { class: "dc-grid" });
  say = h("p", { class: "sr", role: "status", "aria-live": "polite" });
  foot = h("div", { class: "dc-foot", hidden: true });
  column = h("div", { class: "column board-column" }, h("p", { class: "dc-print-title" }), noteLine, toolbar, gridEl);
  root.append(h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "대시보드 내용" }, column), foot, say);
  grid.attach(gridEl, {
    wide: () => !matchMedia("(max-width: 599px)").matches && editing,
    cardOf: (el) => el?.dataset.card || null,
    order: () => shown().map((c) => c.id),
    cards: () => Object.fromEntries(shown().map((c) => [c.id, c])),
    say: announce,
    move: (cid, to) => reorder(cid, to),
    restore: (order, cid, size) => { setOrder(order); resize(cid, size.w, size.h); },
    resize: (cid, w, h, live) => (live ? previewSize(cid, w, h) : resize(cid, w, h)),
  });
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
    // A sync or a restore is running, or the data changed under a card: asked for again shortly.
    if ((found.busy || found.cards.some((c) => c.state === "pending")) && app.state.view === "dash") {
      timer = setTimeout(() => load(force && found.busy), AGAIN);
    }
  } catch (failure) {
    if (!current(mine, which)) return;
    computing = new Set();
    error = failure;
    paint();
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

const shown = () => (data ? (editing ? grid.simulate(data.cards, ops) : data.cards) : []);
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
    titleEdit: (value) => (editing ? (ops = grid.record(ops.filter((o) => o.op !== "title"), { op: "title", title: value }), changed())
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
  const syncing = data.busy || app.state.project?.busy === "sync";
  const at = data.synced_at ? short(data.synced_at) : "";
  if (syncing) return `동기화 중 · ${at ? `이전 자료 기준 ${at}` : "이전 자료로 보여 드립니다"}`;
  const asking = computing.size ? " · 계산 중…" : "";
  return `${at ? `자료 기준 ${at}` : "자료 기준 시각을 알 수 없습니다"}${asking}`;
}

// --- painting --------------------------------------------------------------------------------------------------------

export function paint() {
  if (!gridEl) return;
  paintHead();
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
  const list = shown();
  if (!list.length) {
    drawn = new Map();
    fill(gridEl, emptyState());
    return;
  }
  const next = new Map();
  const nodes = list.map((card) => {
    const key = JSON.stringify([card, editing, computing.has(card.id), data.synced_at]);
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
}

function emptyState() {
  return h("div", { class: "board-empty dc-empty" }, h("p", null, "카드가 없습니다."),
    h("div", { class: "row" },
      btn("카드 추가", () => { if (!editing) startEdit().then(() => addMenu(toolbar.querySelector("[data-key=dc-add]"))); else addMenu(toolbar.querySelector("[data-key=dc-add]")); },
        { glyph: "plus", attrs: { "data-key": "dc-empty-add" } }),
      btn("대화로 가기", () => app.go("ask"), { kind: "quiet", glyph: "chat", attrs: { "data-key": "dc-empty-chat" } })));
}

function paintToolbar() {
  toolbar.hidden = !editing;
  if (!editing) return;
  if (toolbar.firstChild) return;
  toolbar.append(btn("카드 추가", (e) => addMenu(e.currentTarget), { glyph: "plus", menu: true, attrs: { "data-key": "dc-add" } }),
    h("span", { class: "dc-hint" }, "카드의 손잡이를 끌거나, 선택해 Space·화살표로 옮깁니다. 크기는 Shift+화살표."));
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

function cardNode(card) {
  const spec = cards.specOf(card.type);
  const titled = !!spec.titled;
  const name = keywords.strip(cards.nameOf(card));  // a heading carries no keyword marks
  const titleId = `dc-t-${card.id}`;
  const more = iconButton("more", `카드 메뉴: ${name}`, () => openMenu(more, cardMenu(card)), { tip: "카드 메뉴" });
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("data-key", `dc-menu-${card.id}`);
  const handle = editing && h("button", { type: "button", class: "dc-handle", "aria-roledescription": "옮길 수 있는 카드",
    "aria-label": `${name} 옮기기`, "aria-pressed": "false", "data-key": `dc-handle-${card.id}`,
    title: "끌어서 옮기기 (또는 Space 후 화살표)" }, icon("move"));
  const times = timesOf(card);
  const body = h("div", { class: "dc-body" }, spec.body(card, env()));
  const typeClass = `t-${cards.known(card.type) ? card.type : "unknown"}`;
  return h("article", { class: `card dc-card ${typeClass} w${card.w} h${card.h}${titled ? "" : " untitled"}${card.fresh ? " fresh" : ""}`,
    "aria-labelledby": titleId, "data-card": card.id },
  h("header", null, handle, h("h2", { id: titleId, title: keywords.strip(card.question || "") || null }, name), chipFor(card), more),
  body, times && h("p", { class: "dc-times" }, times),
  editing && h("span", { class: "dc-sizer", "aria-hidden": "true", title: "끌어서 크기 바꾸기" }),
  editing && h("span", { class: "dc-size-note" }, grid.sizeWords(card)));
}

function cardMenu(card) {
  const spec = cards.specOf(card.type);
  const list = shown();
  const at = list.findIndex((c) => c.id === card.id);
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
    out.push({ label: "앞으로", icon: "left", disabled: at <= 0, onSelect: () => reorder(card.id, at - 1, true) },
      { label: "뒤로", icon: "right", disabled: at >= list.length - 1, onSelect: () => reorder(card.id, at + 1, true) },
      { label: "넓게", icon: "expand-right", disabled: card.w === 12, onSelect: () => resize(card.id, grid.stepWidth(card.w, 1), card.h, true) },
      { label: "좁게", icon: "sidebar", disabled: card.w === 3, onSelect: () => resize(card.id, grid.stepWidth(card.w, -1), card.h, true) },
      { label: "높게", icon: "up", disabled: card.h >= grid.MAX_ROWS, onSelect: () => resize(card.id, card.w, card.h + 1, true) },
      { label: "낮게", icon: "down", disabled: card.h <= 1, onSelect: () => resize(card.id, card.w, card.h - 1, true) },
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
  if (editing) { ops = grid.record(ops, { op: "remove", id: card.id }); changed(); announce(`‘${cards.nameOf(card)}’ 카드를 뺐습니다. 저장하면 지워집니다.`); return; }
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
    const saved = await app.api(url("/draft"), "PUT", { sha: data.sha, ops: grid.withOrder(data.cards, ops) });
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
  app.api(url("/draft"), "PUT", { sha: data.sha, ops: grid.withOrder(data.cards, ops) }, { keepalive: true }).catch(() => {});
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
    drawn = new Map();
    paint();
    announce("서버의 파일을 불러왔습니다. 내 변경은 그대로입니다. 저장을 다시 누르세요.");
  } catch (failure) { fail(failure); }
}

// One save is up to two requests: the changes, then the order (a card made now has no id until the first is answered).
async function saveEdit({ stay = false } = {}) {
  if (saving) return false;
  if (!hasWork()) { if (!stay) { await app.api(url("/draft"), "DELETE").catch(() => {}); await leaveEdit(); } return true; }
  saving = true;
  clearTimeout(draftTimer);
  paintFoot();
  try {
    const todo = grid.plan(data.cards, ops);
    let done = await app.api(url(), "PATCH", { sha: data.sha, ops: todo.first });
    const second = todo.then(done.dashboard.cards.map((c) => c.id));
    if (second) {
      try {
        done = await app.api(url(), "PATCH", { sha: done.sha, ops: [second] });
      } catch (failure) {
        toast("변경은 저장했지만 카드 순서는 바꾸지 못했습니다. 다시 옮겨 보세요.");
      }
    }
    data = done.dashboard;
    saving = false;
    announceChange();
    await app.api(url("/draft"), "DELETE").catch(() => {});
    ops = [];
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

function reorder(cid, to, speak = false) {
  const order = shown().map((c) => c.id);
  setOrder(grid.moved(order, cid, to));
  gridEl.querySelector(`[data-key="dc-handle-${CSS.escape(cid)}"]`)?.focus({ preventScroll: true });
  if (speak) announce(`${to + 1}번째로 옮겼습니다 · 전체 ${order.length}개`);
}

function setOrder(order) {
  ops = [...ops.filter((o) => o.op !== "order"), { op: "order", order }];
  changed();
}

function resize(cid, w, h, speak = false) {
  ops = grid.record(ops, { op: "size", id: cid, w, h });
  changed();
  gridEl.querySelector(`[data-key="dc-handle-${CSS.escape(cid)}"]`)?.focus({ preventScroll: true });
  if (speak) announce(`너비 ${w}칸 · 높이 ${h}줄`);
}

// While the corner is dragged only the classes move; nothing is listed until it is let go.
function previewSize(cid, w, h) {
  const element = gridEl.querySelector(`[data-card="${CSS.escape(cid)}"]`);
  if (!element) return;
  element.className = element.className.replace(/\bw\d+\b/, `w${w}`).replace(/\bh\d+\b/, `h${h}`);
  element.querySelector(".dc-size-note").textContent = grid.sizeWords({ w, h });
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
      ops = grid.record(ops, { op: "card", id: card.id, title });
      changed();
    },
  });
  field.focus();
  field.select();
}

async function editCard(card) {
  const fields = await cards.specOf(card.type).edit(card, env());
  if (!fields) return;
  ops = grid.record(ops, { ...fields, id: card.id });
  changed();
}

function addMenu(anchor) {
  if (!anchor) return;
  const add = (type) => async () => {
    const fields = await cards.specOf(type).edit(null, env());
    if (!fields) return;
    const tmp = grid.tmpId();
    ops = [...ops, { ...fields, tmp }];
    changed();
    announce(`${cards.labelOf(type)} 카드를 끝에 넣었습니다. 저장하면 만들어집니다.`);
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
