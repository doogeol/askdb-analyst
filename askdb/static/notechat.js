// The note sidebar (design note chat §3): a right-hand pane inside the note's own container with the tabs 대화 and
// 정보 (the info pane the wiki screen always had). A note conversation is an ordinary conversation of the chat
// store; this file draws it beside the note, sends the question with the note's text and scope, and turns the
// citations of an answer (`[§3]`) into a scroll to the passage. It owns no text of the note: every write goes
// through the wiki screen's reviewed, undoable insert (`host.apply`).
import * as formats from "./writing.js";
import { effortLabel } from "./models.js";
import * as scrollbottom from "./scrollbottom.js";
import * as busymodel from "./busymodel.js";
import * as bz from "./busy.js";
import { h, icon, fill, btn, busy, callout, iconButton, openDialog, openMenu, summary, toast, num, seconds, floatingOpen } from "./ui.js";
import * as ask from "./ask.js";
import * as noteref from "./noteref.js";
import * as notescope from "./notescope.js";
import * as followups from "./followups.js";
import * as wikiai from "./wikiai.js";
import { linkKey, reach, scrollToHeading } from "./wikiview.js";
import { linesBefore } from "./wikiedit.js";

const MIN = 280, DEFAULT_CHAT = 380, DEFAULT_INFO = 280, MAX = 720, KEEP_NOTE = 420, STEP = 16;
const DOCK_AT = 900, FIRST_OPEN = 1000, WIDE_ONLY = 1100;   // widths of the note's own container, never of the window
const MAX_QUESTION = 4000, SEL_WAIT = 150, HIT_MS = 2400, POLL = 1000;
const STARTERS = [["요약", "이 노트를 핵심만 요약해줘."], ["핵심 용어", "이 노트의 핵심 용어를 뽑아 한 줄씩 설명해줘."],
  ["빠진 내용은?", "이 노트에서 빠졌거나 보완하면 좋을 내용을 알려줘."], ["전체 교정", "이 노트 전체를 교정해줘. 한자를 한글로 풀고 문장을 자연스럽게 다듬어줘."]];
const PICKED_STARTERS = [["이 부분 설명", "선택한 부분을 쉽게 설명해줘."], ["이 부분 요약", "선택한 부분을 짧게 요약해줘."]];
const PHASES = { queued: "대기", starting: "준비", compacting: "앞부분 대화를 요약하는 중", model: "모델 응답 대기",
  query: "조회 실행", continuing: "이어서 쓰는 중…", finishing: "표와 차트 만드는 중" };
const ROLES = { note: "이 노트", picked: "고른 노트", linked: "연결된 노트", search: "폴더에서 찾은 부분" };
const GONE = "노트를 찾을 수 없어 노트 없이 답했습니다.";

let app = null, main = null, col = null, infoEl = null, host = null;
let aside, grip, scrim, tabButtons = {}, panels = {}, ctxLine, headChat, expandButton, thread, composer, input, sendButton, scopeBar,
  presetButton, scopeButton, sumLine, refuse, selChip, pickButton, modeButton, modelButton, effortButton, note, tail, jump, landedKey = null;
let view = { open: undefined, tab: "info", width: null, wide: false };   // remembered per project
let viewFor = null;
let wikiMode = false;      // 위키에 질문: a conversation of the whole wiki, no note anchor
let lastPage = null;       // the path of the page the sidebar last knew
let takenPx = 0, lastMode = "closed", opened = null;   // opened: the element that had the focus when the overlay opened
let ctx = null;            // the conversation shown: {path, cid, chat, list, scope, summary, model, mode, sel, pinned, ...}
let loadTurn = 0, sumTurn = 0, pollTimer = 0, tickTimer = 0, inPage = false;
let catalog = null, catalogAt = 0;
let candidate = null;      // the note's selection while it is held: {text, from, to, lines}
let caret = null;          // where the caret was in the source editor: its offset
let revealing = null;      // {ref, until}: a note was opened to show a passage
let selTimer = 0, unsavedNow = false, pageSig = "";
const drawn = new Map();   // entry id -> {sig, node}
const lastChat = new Map();   // path -> the conversation last shown for it (this page load only)

const isMap = (value) => !!value && typeof value === "object" && !Array.isArray(value);
const calm = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
const clamp = (low, value, high) => Math.max(low, Math.min(high, value));
const dlgOpen = () => !!document.getElementById("dlg")?.open;
const argOf = (path) => ({ rest: path === "index.md" ? ["index", "index"] : path.split("/") });
const base = () => app.base();

// --- what is remembered -----------------------------------------------------------------------------------------

function loadView() {
  const id = app.state.id;
  if (viewFor === id) return;
  viewFor = id;
  const all = app.pref("noteChat"), mine = isMap(all) && isMap(all[id]) ? all[id] : {};
  view = { open: typeof mine.open === "boolean" ? mine.open : undefined, tab: mine.tab === "chat" ? "chat" : "info",
    width: Number.isFinite(mine.width) ? Math.round(mine.width) : null, wide: mine.wide === true };
}

function saveView() {
  const id = app.state.id;
  if (!id) return;
  const all = app.pref("noteChat"), map = isMap(all) ? { ...all } : {};
  delete map[id];   // the project used now goes last
  map[id] = { open: view.open, tab: view.tab, width: view.width, wide: view.wide };
  app.setPref("noteChat", map);
}

// --- state of the pane ------------------------------------------------------------------------------------------

const hasPage = () => !!host.page() || wikiMode;
const overlay = () => app.state.mode === "app" || main.clientWidth < DOCK_AT;
function isOpen() {
  if (!hasPage()) return false;
  // A dock left open on a monitor must not obscure the note when opened on a phone.
  if (overlay()) return !!view.overlay;
  return view.open ?? main.clientWidth >= FIRST_OPEN;
}
const maxWidth = (width) => Math.max(MIN, Math.min(MAX, width - KEEP_NOTE));
const defaultWidth = () => (view.tab === "chat" ? DEFAULT_CHAT : DEFAULT_INFO);

function layoutMode() {
  if (!isOpen()) return "closed";
  if (overlay()) return "over";
  return view.wide ? "wide" : "docked";
}

function widthNow(state) {
  const width = main.clientWidth;
  if (state === "docked") return clamp(MIN, view.width ?? defaultWidth(), maxWidth(width));
  if (state === "wide") return Math.max(MIN, width - clamp(320, width * 0.34, 480));
  return 0;
}

// The pixels the docked sidebar takes from the note's container (0 when closed or over it).
export const taken = () => takenPx;
export const shown = (tab) => lastMode !== "closed" && view.tab === tab && isOpen();

function apply() {
  if (!aside) return;
  loadView();
  if (main.clientWidth && !overlay()) {
    if (view.overlay) view.open = true;
    view.overlay = false;
  } else if (main.clientWidth && takenPx && aside.contains(document.activeElement)) {
    view.overlay = true; // keep a draft in focus while resizing
  }
  const state = layoutMode(), width = widthNow(state);
  aside.hidden = state === "closed";
  col.inert = state === "over";
  main.setAttribute("data-nc", state);
  main.toggleAttribute("data-nc-wide", view.wide && state !== "over");
  main.toggleAttribute("data-nc-only", state === "wide" && main.clientWidth < WIDE_ONLY);
  if (state === "docked" || state === "wide") main.style.setProperty("--nc-w", `${width}px`);
  const room = main.clientWidth;
  grip.setAttribute("aria-valuemin", String(MIN));
  grip.setAttribute("aria-valuemax", String(maxWidth(room)));
  grip.setAttribute("aria-valuenow", String(Math.round(width || widthNow("docked"))));
  const was = takenPx;
  takenPx = state === "docked" || state === "wide" ? width : 0;
  lastMode = state;
  paintTabs();
  paintOpeners();
  if (was !== takenPx) host.relayout();
}

// Before a change of the pane's size or state the note's reading place is noted and put back after, so that the text
// stays where it is read (design §3.1).
function anchor() {
  try {
    const edit = host.edit();
    const box = edit?.ed?.box;
    if (box?.isConnected && (edit.view === "edit" || edit.view === "split")) {
      const top = box.scrollTop, typing = document.activeElement === box;
      return () => { box.scrollTop = top; requestAnimationFrame(() => { box.scrollTop = top; if (typing) edit.ed.reveal?.(); }); };
    }
    const scroller = host.scroll() || col.querySelector(".wk-stage");
    if (scroller) {
      const edge = scroller.getBoundingClientRect().top;
      const first = [...scroller.querySelectorAll("[data-line]")].find((node) => node.getBoundingClientRect().bottom > edge);
      if (first) {
        const offset = first.getBoundingClientRect().top - edge, top = scroller.scrollTop;
        const put = () => {
          if (!first.isConnected) { scroller.scrollTop = top; return; }
          scroller.scrollTop += first.getBoundingClientRect().top - scroller.getBoundingClientRect().top - offset;
        };
        return () => { put(); requestAnimationFrame(put); };
      }
    }
  } catch {
    // a note that is being redrawn: nothing to keep
  }
  return () => {};
}

function change(work) {
  const restore = anchor();
  work();
  apply();
  restore();
}

export function toggle(tab) {
  loadView();
  if (!hasPage()) return;
  if (isOpen() && view.tab === tab && lastMode !== "closed") { close(true); return; }
  show(tab, { focus: true });
}

function show(tab, { focus = false, pane = false } = {}) {
  if (tab === "info" && !host.page()) tab = "chat";
  if (!aside.contains(document.activeElement)) opened = document.activeElement;
  change(() => { if (overlay()) view.overlay = true; else view.open = true; view.tab = tab; });
  saveView();
  paintTabs();
  if (tab === "chat") {
    refreshChat();
    if (focus) input.focus({ preventScroll: true });
  } else if (focus && (pane || lastMode === "over")) {
    infoEl.focus({ preventScroll: true });
  }
}

function close(back) {
  const had = aside.contains(document.activeElement);
  change(() => { if (overlay()) view.overlay = false; else view.open = false; });
  saveView();
  if (back || had) {
    const target = opened?.isConnected && opened !== document.body && !aside.contains(opened) ? opened
      : col.querySelector("[data-key=nc-open]");
    target?.focus({ preventScroll: true });
  }
  opened = null;
}

function setWide(on) {
  if (overlay()) { if (!isOpen()) show("chat", { focus: true }); return; }
  change(() => { view.wide = on; if (on) { view.open = true; view.tab = "chat"; } });
  saveView();
  paintTabs();
  if (on) refreshChat();
}

// --- the shell: head, tabs, grip --------------------------------------------------------------------------------

function paintTabs() {
  if (!aside) return;
  const noPage = !host.page();
  for (const name of ["chat", "info"]) {
    const on = view.tab === name && !(name === "info" && noPage);
    tabButtons[name].setAttribute("aria-selected", String(on));
    tabButtons[name].tabIndex = on ? 0 : -1;
    panels[name].hidden = !on;
    if (name === "info") {
      if (noPage) tabButtons.info.setAttribute("aria-disabled", "true"); else tabButtons.info.removeAttribute("aria-disabled");
    }
  }
  if (noPage && view.tab === "info") { panels.chat.hidden = false; tabButtons.chat.setAttribute("aria-selected", "true"); tabButtons.chat.tabIndex = 0; }
  headChat.hidden = panels.chat.hidden;
  expandButton.setAttribute("aria-pressed", String(view.wide));
  expandButton.setAttribute("aria-label", view.wide ? "대화 되돌리기" : "대화 넓게 보기");
  expandButton.setAttribute("data-tip", view.wide ? "원래 너비로 되돌리기 (Alt+Shift+E)" : "넓게 보기 (Alt+Shift+E)");
  aside.setAttribute("data-tab", noPage ? "chat" : view.tab);
}

function paintOpeners() {
  const open = lastMode !== "closed";
  for (const button of col.querySelectorAll("[data-key=nc-open]")) {
    button.setAttribute("aria-expanded", String(open && view.tab === "chat"));
  }
  for (const button of col.querySelectorAll("[data-key=wk-info-open]")) {
    button.setAttribute("aria-expanded", String(open && view.tab === "info"));
  }
}

// What this note's conversation does, as the side trees say it (busymodel.js): answering, waiting, a new answer not seen.
let busyMark = { state: "idle", word: "", tip: "", since: null };
function paintBusy() {
  const chat = ctx?.chat;
  const running = chat?.running || (ctx?.sending ? { phase: "starting", started_at: new Date(ctx.sending.at).toISOString() } : null);
  busyMark = ctx ? busymodel.chatMark(chat?.node || null, running, null, Date.now()) : { state: "idle", word: "", tip: "", since: null };
  const targets = [...(tabButtons.chat ? [tabButtons.chat] : []), ...(col?.querySelectorAll("[data-key=nc-open]") || [])];
  for (const button of targets) {
    let slot = button.querySelector(":scope > .bz");
    if (!slot) { slot = bz.glyph(null); button.append(slot); }
    bz.setGlyph(slot, busyMark);
    if (busyMark.state !== "idle") button.setAttribute("data-busy", busyMark.state); else button.removeAttribute("data-busy");
    if (button.getAttribute("data-key") === "nc-open") button.setAttribute("data-tip", busyMark.tip ? `${busyMark.tip} · 이 노트에 대해 묻기 (Alt+Shift+C)` : "이 노트에 대해 묻기 (Alt+Shift+C)");
  }
}

// The 대화 button of the note's bar (made again with every paint of the bar).
export function opener() {
  const button = btn("대화", () => toggle("chat"), { kind: "small nc-opener", glyph: "chat",
    attrs: { "data-key": "nc-open", "aria-controls": "nc-aside", "aria-expanded": String(shown("chat")),
      "data-tip": "이 노트에 대해 묻기 (Alt+Shift+C)" } });
  if (busyMark.state !== "idle") {
    const slot = bz.glyph(busyMark);
    button.append(slot);
    button.setAttribute("data-busy", busyMark.state);
    button.setAttribute("data-tip", `${busyMark.tip} · 이 노트에 대해 묻기 (Alt+Shift+C)`);
  }
  return button;
}

function buildShell() {
  const tab = (name, label) => h("button", { type: "button", role: "tab", class: "nc-tab", id: `nc-tab-${name}`, "aria-controls": `nc-panel-${name}`,
    "aria-selected": "false", "data-key": `nc-tab-${name}`, onclick: () => { if (name === "info" && !host.page()) return; change(() => { view.tab = name; }); saveView(); paintTabs(); if (name === "chat") refreshChat(); } }, label);
  tabButtons = { chat: tab("chat", "대화"), info: tab("info", "정보") };
  const tabs = h("div", { class: "nc-tabs", role: "tablist", "aria-label": "노트 사이드바",
    onkeydown: (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const next = document.activeElement === tabButtons.chat ? tabButtons.info : tabButtons.chat;
      if (next.getAttribute("aria-disabled") === "true") return;
      e.preventDefault();
      next.click();
      next.focus();
    } }, tabButtons.chat, tabButtons.info);
  headChat = h("div", { class: "nc-headchat" },
    iconButton("plus", "새 대화", () => newConversation(), { cls: "small" }),
    iconButton("list", "대화 목록", (e) => listMenu(e.currentTarget), { cls: "small" }));
  headChat.children[0].setAttribute("data-key", "nc-new");
  headChat.children[1].setAttribute("data-key", "nc-list");
  headChat.children[1].setAttribute("aria-haspopup", "menu");
  expandButton = iconButton("full", "대화 넓게 보기", () => setWide(!view.wide), { cls: "small nc-expand" });
  expandButton.setAttribute("data-key", "nc-wide");
  expandButton.setAttribute("aria-pressed", "false");
  const fold = iconButton("x", "사이드바 접기", () => close(true), { cls: "small" });
  fold.setAttribute("data-key", "nc-close");
  const head = h("div", { class: "nc-head" }, tabs, h("span", { class: "grow" }), headChat, expandButton, fold);
  ctxLine = h("p", { class: "nc-ctx", hidden: true });
  buildChat();
  panels = { chat: h("div", { class: "nc-panel", id: "nc-panel-chat", role: "tabpanel", "aria-labelledby": "nc-tab-chat", "data-tab": "chat", hidden: true },
    ctxLine, thread, jump, composer),
  info: h("div", { class: "nc-panel", id: "nc-panel-info", role: "tabpanel", "aria-labelledby": "nc-tab-info", "data-tab": "info", hidden: true }, infoEl) };
  grip = h("div", { class: "nc-grip", role: "separator", "aria-orientation": "vertical", tabindex: "0", "data-key": "nc-grip",
    "aria-label": "사이드바 너비 조절", "data-tip": "끌어서 너비 조절 · 두 번 누르면 처음 너비" });
  aside = h("aside", { class: "nc", id: "nc-aside", "aria-label": "노트 사이드바", hidden: true }, grip, head, panels.chat, panels.info);
  scrim = h("div", { class: "nc-scrim", "aria-hidden": "true", onclick: () => { if (lastMode === "over") close(true); } });
  wireGrip();
}

function wireGrip() {
  const write = (px) => {
    main.style.setProperty("--nc-w", `${px}px`);
    grip.setAttribute("aria-valuenow", String(px));
  };
  const commit = (px) => {
    const restore = anchor();
    view.width = clamp(MIN, px, maxWidth(main.clientWidth));
    saveView();
    apply();
    restore();
  };
  grip.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || lastMode !== "docked") return;
    e.preventDefault();
    const from = takenPx, start = e.clientX, high = maxWidth(main.clientWidth);
    let next = from, frame = 0;
    const restore = anchor();
    const off = new AbortController();
    grip.setPointerCapture(e.pointerId);
    document.documentElement.setAttribute("data-resizing", "");
    grip.addEventListener("pointermove", (move) => {
      next = clamp(MIN, Math.round(from + start - move.clientX), high);
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; write(next); restore(); });
    }, { signal: off.signal });
    const end = () => {
      off.abort();
      cancelAnimationFrame(frame);
      document.documentElement.removeAttribute("data-resizing");
      if (next !== from) commit(next);
    };
    grip.addEventListener("pointerup", end, { signal: off.signal });
    grip.addEventListener("pointercancel", end, { signal: off.signal });
    grip.addEventListener("lostpointercapture", end, { signal: off.signal });
  });
  grip.addEventListener("keydown", (e) => {
    if (lastMode !== "docked") return;
    const high = maxWidth(main.clientWidth);
    const next = { ArrowLeft: takenPx + STEP, ArrowRight: takenPx - STEP, Home: MIN, End: high }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    commit(clamp(MIN, next, high));
  });
  grip.addEventListener("dblclick", () => {
    const restore = anchor();
    view.width = null;
    saveView();
    apply();
    restore();
  });
}

// --- keys -------------------------------------------------------------------------------------------------------

function onKey(e) {
  if (!host.visible() || e.isComposing || e.keyCode === 229 || dlgOpen()) return;
  const spot = document.activeElement;
  if (e.key === "Escape" && lastMode === "over" && !e.defaultPrevented && !floatingOpen() && document.getElementById("menu")?.hidden !== false
    && (!spot || aside.contains(spot) || !spot.matches("input, textarea, select, [contenteditable]"))) {   // the overlay covers the note: Esc closes it unless typing there
    e.preventDefault();
    e.stopPropagation();
    close(true);
    return;
  }
  if (!e.altKey || !e.shiftKey || e.ctrlKey || e.metaKey) return;
  if (e.code === "KeyC") {
    e.preventDefault();
    e.stopPropagation();
    if (lastMode !== "closed" && view.tab === "chat" && document.activeElement === input) backToNote();
    else show("chat", { focus: true });
  } else if (e.code === "KeyE") {
    e.preventDefault();
    e.stopPropagation();
    if (!hasPage()) return;
    setWide(!view.wide);
  } else if (e.code === "KeyI") {
    e.preventDefault();
    e.stopPropagation();
    if (host.page()) show("info", { focus: true, pane: true });
  }
}

function backToNote() {
  if (lastMode === "over") close(false);
  const box = host.edit()?.ed?.box;
  if (box?.isConnected) box.focus({ preventScroll: true });
  else host.scroll()?.focus({ preventScroll: true });
}

// --- the page the sidebar is about -----------------------------------------------------------------------------

export function mount(given) {
  ({ app, main, col, info: infoEl, host } = given);
  buildShell();
  main.append(scrim, aside);
  if (typeof ResizeObserver === "function") new ResizeObserver(() => { if (!inPage) apply(); }).observe(main);
  document.addEventListener("keydown", onKey, true);
  const watch = () => { clearTimeout(selTimer); selTimer = setTimeout(capture, SEL_WAIT); };
  document.addEventListener("selectionchange", watch);
  for (const name of ["mouseup", "keyup", "select", "input", "focusin"]) col.addEventListener(name, watch, true);
  app.noteRef = reveal;
  paintTabs();
  paintChat();
}

// The wiki screen says it painted (or has no page now): the conversation follows the note.
export function pageChanged() {
  if (!aside || inPage) return;
  inPage = true;
  try {
    const page = host.page(), path = page?.path ?? null;
    if (path !== lastPage) {
      if (lastPage !== null || path !== null) wikiMode = false;
      lastPage = path;
      candidate = caret = null;
    }
    apply();
    const where = wikiMode ? null : path;
    if (!ctx || ctx.path !== where || ctx.project !== app.state.id) switchContext(where);
    if (where !== null && ctx) ctx.title = page.title || ctx.title;
    paintCtx();
    paintOpeners();
    checkReveal();
    unsavedNow = host.unsaved();
    if (!aside.hidden) paintScope();
    const sig = `${path}|${page?.ready ? 1 : 0}|${page?.editable ? 1 : 0}`;
    if (sig !== pageSig) { pageSig = sig; if (ctx?.chat?.entries?.length) paintChat(); }
  } finally {
    inPage = false;
  }
}

export function openWiki() {
  loadView();
  wikiMode = true;
  switchContext(null);
  show("chat", { focus: true });
  paintCtx();
}

export function reset() {
  clearTimeout(pollTimer);
  clearInterval(tickTimer);
  loadTurn += 1;
  sumTurn += 1;
  ctx = null;
  wikiMode = false;
  lastPage = null;
  viewFor = null;
  candidate = caret = revealing = null;
  catalog = null;
  drawn.clear();
  lastChat.clear();
  if (aside) { aside.hidden = true; col.inert = false; main.setAttribute("data-nc", "closed"); takenPx = 0; lastMode = "closed"; paintChat(); }
}

function switchContext(path) {
  clearTimeout(pollTimer);
  clearInterval(tickTimer);
  tickTimer = 0;
  const keep = ctx?.cid || null;
  ctx = { project: app.state.id, path, title: path ? host.page()?.title || "" : "위키 대화", cid: keep, chat: null, list: [], limits: null,
    scope: null, summary: null, model: undefined, mode: undefined, pinned: null, sending: null, refusal: null, error: null, stored: false };
  drawn.clear();
  paintChat();
  if (isOpen() && view.tab === "chat") loadChats();
  else ctx.dirty = true;
}

function landChat() {
  if (thread.querySelector(".nc-empty")) {
    tail.release();
    thread.scrollTop = 0;
    jump.hidden = true;
  } else tail.land({ key: landedKey });
}

function refreshChat() {
  if (!ctx) return;
  if (landedKey !== null) queueMicrotask(landChat);
  if (ctx.dirty) { ctx.dirty = false; loadChats(); return; }
  if (ctx.cid) loadChat();
  loadCatalog();
}

function paintCtx() {
  if (!ctxLine) return;
  const page = host.page();
  ctxLine.hidden = !wikiMode;
  if (wikiMode) {
    fill(ctxLine, "위키 전체에 대한 대화입니다. ", page && h("button", { type: "button", class: "ns-link", "data-key": "nc-back-note",
      onclick: () => { wikiMode = false; switchContext(page.path); paintCtx(); } }, "이 노트 대화로"));
  }
  paintTabs();
  input.setAttribute("aria-label", ctx?.path ? "노트에 대해 질문" : "위키에 대해 질문");
  input.placeholder = ctx?.path ? "이 노트에 대해 질문하세요" : "위키에 대해 질문하세요";
}

// --- conversations of this note ---------------------------------------------------------------------------------

async function loadChats() {
  if (!ctx) return;
  const mine = ctx, turn = ++loadTurn;
  const url = `${base()}/note-chats${mine.path ? `?path=${encodeURIComponent(mine.path)}` : ""}`;
  let data;
  try {
    data = await app.api(url);
  } catch (error) {
    if (ctx === mine && turn === loadTurn) { mine.error = error; paintChat(); }
    return;
  }
  if (ctx !== mine || turn !== loadTurn) return;
  mine.list = data.chats || [];
  mine.limits = data.limits || null;
  mine.error = null;
  const wanted = mine.cid && mine.list.some((chat) => chat.id === mine.cid) ? mine.cid
    : lastChat.get(mine.path ?? "") && mine.list.some((chat) => chat.id === lastChat.get(mine.path ?? "")) ? lastChat.get(mine.path ?? "")
    : mine.list[0]?.id || null;
  mine.cid = wanted;
  if (wanted) { mine.stored = true; await loadChat(); }
  else { mine.chat = null; mine.stored = false; mine.scope = null; refreshSummary(); paintChat(); }
  loadCatalog();
}

async function loadChat() {
  const mine = ctx;
  if (!mine?.cid) return;
  const cid = mine.cid;
  let data;
  try {
    data = await app.api(`${base()}/chats/${encodeURIComponent(cid)}`);
  } catch (error) {
    if (ctx === mine && mine.cid === cid) {
      if (error.status === 404) { mine.cid = null; mine.chat = null; mine.stored = false; loadChats(); return; }
      mine.error = error;
      paintChat();
    }
    return;
  }
  if (ctx !== mine || mine.cid !== cid) return;
  const was = mine.chat, wasRunning = !!was?.running;
  mine.chat = data;
  const listed = mine.list.find((chat) => chat.id === cid);
  if (listed) {
    listed.question = data.running?.question || data.entries.at(-1)?.question;
    listed.count = data.node?.count ?? listed.count;
  }
  mine.error = null;
  mine.stored = true;
  lastChat.set(mine.path ?? "", cid);
  const stored = data.node?.note_scope || null;
  const scopeChanged = JSON.stringify(stored) !== JSON.stringify(mine.scope);
  if (stored || !mine.scope) mine.scope = stored;
  if (scopeChanged || was?.node?.updated_at !== data.node?.updated_at) refreshSummary();
  if (mine.sending && data.running) mine.sending = null;
  paintChat();
  if (data.running || mine.sending) schedulePoll();
  if (wasRunning && !data.running) { app.loadChats().catch(() => {}); app.schedule(); }
  const last = data.entries[data.entries.length - 1];
  if (last && !data.running && isOpen() && view.tab === "chat" && document.visibilityState === "visible") app.markSeen(cid, data.entries.length);
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const mine = ctx;
  pollTimer = setTimeout(async () => {
    if (ctx !== mine) return;
    if (document.hidden) { schedulePoll(); return; }
    await loadChat();
  }, POLL);
}

function selectConversation(cid) {
  if (!ctx) return;
  if (ctx.sending) { toast("질문을 보내고 있습니다. 전송이 끝나면 대화를 바꿀 수 있습니다."); return; }
  clearTimeout(pollTimer);
  // Invalidate the previous chat's in-flight reads without cancelling its answer.
  ctx = { ...ctx, cid, stored: !!cid, chat: null, scope: null, summary: null, pinned: null, refusal: null, error: null,
    mode: undefined, model: undefined, effort: undefined, changingModel: false };
  drawn.clear();
  if (!cid) { lastChat.delete(ctx.path ?? ""); refreshSummary(); }
  paintChat();
  if (cid) loadChat();
  else input.focus({ preventScroll: true });
}

function newConversation() { selectConversation(null); }

function listMenu(anchorEl) {
  if (!ctx) return;
  const items = ctx.list.map((chat) => {
    const active = chat.id === ctx.cid ? ctx.chat?.running : app.busyChat(chat.id);
    const label = (active?.question || chat.question || chat.title || "대화").slice(0, 40);
    return { label, sub: active ? "답변 중" : `${num(chat.count || 0)}번 주고받음`, radio: true, checked: chat.id === ctx.cid,
      key: `nc-chat-${chat.id}`, onSelect: () => selectConversation(chat.id) };
  });
  openMenu(anchorEl, [...(items.length ? items : [{ label: "이 노트의 대화가 아직 없습니다", disabled: true }]), "sep",
    ctx.cid && { label: "대화 화면에서 열기", icon: "chat", key: "nc-open-chat", onSelect: () => app.go("ask", app.state.id, ctx.cid) },
    { label: "새 대화", icon: "plus", key: "nc-new-menu", onSelect: newConversation }].filter(Boolean));
}

// --- the scope --------------------------------------------------------------------------------------------------

const scopeNow = () => ctx?.scope || notescope.presetScope(ctx?.path ? "note" : "wiki", ctx?.path);

function refreshSummary() {
  if (!ctx) return;
  const mine = ctx, turn = ++sumTurn;
  setTimeout(async () => {
    if (ctx !== mine || turn !== sumTurn) return;
    try {
      const found = await notescope.summaryOf(app, scopeNow(), mine.path);
      if (ctx !== mine || turn !== sumTurn) return;
      mine.summary = found;
      paintScope();
    } catch {
      // the line stays as it was
    }
  }, 60);
}

let scopeSaving = Promise.resolve();
function setScope(scope) {
  if (!ctx) return Promise.resolve();
  const mine = ctx;
  mine.scope = scope;
  paintScope();
  if (!mine.cid) { refreshSummary(); return Promise.resolve(); }
  scopeSaving = (async () => {
    try {
      const reply = await notescope.saveScope(app, mine.cid, scope);
      if (ctx !== mine) return;
      mine.scope = reply.node?.note_scope || scope;
      mine.summary = reply.scope || mine.summary;
      paintScope();
      app.loadChats().catch(() => {});
    } catch (error) {
      toast(error.message || String(error), { ms: 6000 });
      if (ctx === mine) loadChat();
    }
  })();
  return scopeSaving;
}

function presetMenu(anchorEl) {
  const now = notescope.presetOf(ctx.scope, ctx.path);
  const keep = { linked: scopeNow().linked, data: scopeNow().data };
  const anchored = !!ctx.path;
  openMenu(anchorEl, notescope.PRESETS.filter(([id]) => anchored || id === "wiki" || id === "custom").map(([id, label]) => ({
    label, radio: true, checked: now === id, key: `nc-preset-${id}`,
    onSelect: () => (id === "custom" ? openPicker() : setScope(notescope.presetScope(id, ctx.path, keep))),
    disabled: !!ctx.chat?.running, tip: ctx.chat?.running ? "답변 중에는 바꿀 수 없습니다" : null })));
}

function openPicker() {
  if (!ctx || ctx.chat?.running) return;
  const mine = ctx;
  notescope.open({ app, cid: mine.cid, anchor: mine.path, scope: scopeNow(), listing: () => host.listing?.() || null,
    onApply: (scope) => (ctx === mine ? setScope(scope) : Promise.resolve()) });
}

function paintScope() {
  if (!ctx || !presetButton) return;
  const id = notescope.presetOf(ctx.scope, ctx.path);
  const text = notescope.presetName(id);
  const label = presetButton.querySelector(".nc-presettext");
  if (label.textContent !== text) label.textContent = text;
  const running = !!ctx.chat?.running;
  for (const button of [presetButton, scopeButton]) {
    if (running) button.setAttribute("aria-disabled", "true"); else button.removeAttribute("aria-disabled");
  }
  const lead = ctx.path && unsavedNow ? "이 노트 · 저장 안 된 글 포함" : "";
  fill(sumLine, notescope.summaryLine(ctx.summary, { lead, key: "nc", preview: () => openPreview(),
    dismiss: ctx.summary?.dropped?.length ? () => setScope({ ...scopeNow(), dropped: undefined }) : null }));
}

// --- selection of the note -------------------------------------------------------------------------------------

// The lines of the note a read-view range covers, from the blocks that hold its ends.
const lineMaps = () => noteref.readLineMap(host.text?.() ?? "", host.page()?.title ?? "");

function readLines(range, scroller) {
  const found = readLinesRaw(range, scroller);
  if (!found) return null;
  const map = lineMaps();
  return { from: map.toBody(found.from), to: map.toBody(found.to) };
}

function readLinesRaw(range, scroller) {
  const block = (node) => (node?.nodeType === 1 ? node : node?.parentElement)?.closest?.("[data-line]");
  const first = block(range.startContainer), last = block(range.endContainer);
  if (!first || !scroller.contains(first)) return null;
  const from = Number(first.getAttribute("data-line"));
  let to = from;
  if (last && scroller.contains(last)) {
    const end = Number(last.getAttribute("data-end"));
    if (end >= from) to = end;
    else {
      const after = [...scroller.querySelectorAll("[data-line]")].map((n) => Number(n.getAttribute("data-line"))).find((n) => n > Number(last.getAttribute("data-line")));
      to = after ? Math.max(from, after - 1) : Math.max(from, Number(last.getAttribute("data-line")));
    }
  }
  return { from, to: Math.max(from, to) };
}

function capture() {
  if (!aside || !host.visible()) return;
  const active = document.activeElement;
  if (active && aside.contains(active)) return;   // focus is in the sidebar: the note's selection is held as it was
  unsavedNow = host.unsaved();
  const edit = host.edit(), had = !!candidate;
  const box = edit?.ed?.box;
  if (box?.isConnected && (edit.view === "edit" || edit.view === "split") && active === box) {
    caret = box.selectionStart;
    if (box.selectionStart !== box.selectionEnd) {
      const value = box.value, start = box.selectionStart;
      let end = box.selectionEnd;
      if (value[end - 1] === "\n" && end > start) end -= 1;
      const text = value.slice(box.selectionStart, box.selectionEnd);
      candidate = { text, from: linesBefore(value, start), to: linesBefore(value, end) };
    } else candidate = null;
  } else if (!(edit && edit.view !== "read" && edit.view !== "block")) {
    const scroller = host.scroll() || col.querySelector(".wk-stage");
    const selection = getSelection();
    if (scroller && selection && !selection.isCollapsed && selection.rangeCount && scroller.contains(selection.anchorNode)) {
      const lines = readLines(selection.getRangeAt(0), scroller);
      candidate = lines ? { text: String(selection), from: lines.from, to: lines.to } : null;
    } else if (scroller && (!selection || selection.isCollapsed)) candidate = null;
  }
  if (candidate) candidate.lines = candidate.from === candidate.to ? `${candidate.from}` : `${candidate.from}-${candidate.to}`;
  paintSelection();
  if (!aside.hidden) paintScope();
  if (had !== !!candidate && ctx && !ctx.chat?.entries?.length && !ctx.chat?.running && !ctx.sending) paintChat();
}

function paintSelection() {
  if (!ctx || !pickButton) return;
  const can = !!candidate && !!candidate.text.trim() && !!ctx.path;
  if (can) pickButton.removeAttribute("aria-disabled"); else pickButton.setAttribute("aria-disabled", "true");
  pickButton.setAttribute("data-tip", can ? `선택한 부분 (${candidate.lines}행)에 대해 질문` : "노트에서 부분을 고르면 그 부분에 대해 물을 수 있습니다");
  selChip.hidden = !ctx.pinned;
  if (ctx.pinned) {
    fill(selChip, h("span", { class: "nc-selchip-text" }, `선택한 부분 · ${ctx.pinned.lines}행`),
      h("button", { type: "button", class: "nc-selx", "data-key": "nc-selx", "aria-label": "선택한 부분 빼기",
        onclick: () => { ctx.pinned = null; paintSelection(); paintChat(); } }, icon("x")));
  }
}

function pinSelection() {
  if (!ctx || !candidate || !candidate.text.trim()) return false;
  ctx.pinned = { ...candidate };
  paintSelection();
  paintChat();
  return true;
}

// --- sending ----------------------------------------------------------------------------------------------------

// The `note` of a question: the open note's path, its text as the editor holds it, the pinned selection.
function noteBody() {
  if (!ctx?.path) return { path: null };
  const body = { path: ctx.path };
  const edit = host.edit();
  if (edit) {
    const text = edit.ed.value();
    body.text = text;
  }
  if (ctx.pinned) body.selection = { text: ctx.pinned.text, from: ctx.pinned.from, to: ctx.pinned.to };
  return body;
}

async function ensureConversation() {
  if (ctx.cid) { await scopeSaving; return; }
  const mine = ctx;
  const made = await app.api(`${base()}/note-chats`, "POST", { path: mine.path, scope: scopeNow() });
  if (ctx !== mine) throw new Error("노트가 바뀌어 보내지 않았습니다.");
  mine.cid = made.node.id;
  mine.stored = true;
  mine.chat = { node: made.node, entries: [], running: null };
  mine.scope = made.node.note_scope || scopeNow();
  mine.summary = made.scope || mine.summary;
  lastChat.set(mine.path ?? "", mine.cid);
  mine.list = [{ id: mine.cid, title: made.node.title, count: 0 }, ...mine.list];
  app.loadChats().catch(() => {});
}

// The unsaved choice belongs to this draft. Keep it until the server confirms the patch,
// including a retry when creating the conversation worked but saving its choice failed.
async function saveChoice(mine, change = {}) {
  const patch = {};
  if (mine.model !== undefined) patch.model = mine.model;
  if (mine.effort !== undefined) patch.effort = mine.effort;
  Object.assign(patch, change);
  if (!Object.keys(patch).length) return;
  const { node } = await app.api(`${base()}/chats/${mine.cid}`, "PATCH", patch);
  if (mine.chat) mine.chat.node = node;
  mine.model = mine.effort = undefined;
}

async function send(given, resume = null) {
  const question = (given ?? input.value).trim();
  if (!ctx || !question || ctx.changingModel || ctx.sending || ctx.chat?.running || (ctx.stored && !ctx.chat)) return;
  if (question.length > MAX_QUESTION) { ctx.refusal = { message: `질문은 ${num(MAX_QUESTION)}자까지 보낼 수 있습니다.` }; paintRefusal(); return; }
  const mine = ctx;
  mine.refusal = null;
  mine.sending = { id: "", question, at: Date.now() };
  paintChat();
  tail.stick();  // a question just sent goes to the last line
  try {
    await ensureConversation();
    if (ctx !== mine) return;
    if (mine.model !== undefined || mine.effort !== undefined) await saveChoice(mine);
    if (ctx !== mine) return;
    const body = { question, keywords: app.keywords().mode };
    const consume = await formats.apply(app, app.state.id, mine.cid, mine.cid, body, mine.path);
    if (ctx !== mine) return;
    if (resume) body.note_resume = resume;
    if (mine.mode !== undefined && mine.mode !== null) body.mode = mine.mode;
    if (mine.path) body.note = noteBody();
    await app.api(`${base()}/note-chats/${mine.cid}/ask`, "POST", body);
    consume();
    if (ctx === mine) mine.sending = null;
    if (ctx === mine && given === undefined && input.value.trim() === question) input.value = "";
    if (ctx === mine) { mine.pinned = null; input.rows = 3; paintSend(); }
    app.loadChats().catch(() => {});
    app.schedule();
    if (ctx === mine) { paintSelection(); await loadChat(); }
  } catch (error) {
    if (ctx === mine) { mine.sending = null; mine.refusal = error; paintChat(); }
    return;
  }
  if (ctx === mine) schedulePoll();
}

async function stop() {
  const mine = ctx;
  if (!mine?.cid) return;
  try {
    await app.api(`${base()}/chats/${mine.cid}/cancel`, "POST", {});
    if (ctx === mine) toast("답변을 중지했습니다");
  } catch (error) {
    toast(error.message || String(error), { ms: 5000 });
  }
  if (ctx === mine) loadChat();
}

function paintRefusal() {
  if (!refuse) return;
  const error = ctx?.refusal;
  if (!error) { fill(refuse); refuse.hidden = true; return; }
  refuse.hidden = false;
  fill(refuse, callout(error.plain ? "info" : "warn", h("p", { class: "message" }, error.message || String(error)),
    { action: error.code === "ai_not_ready" ? btn("설정 열기", () => app.go("settings"), { kind: "small", attrs: { "data-key": "nc-settings" } }) : null }));
}

// --- the composer and the thread ------------------------------------------------------------------------------

function buildChat() {
  thread = h("div", { class: "nc-thread", role: "log", "aria-label": "대화 내용", "aria-live": "off", tabindex: "0", "data-scroll": "nc-thread" });
  // 맨 아래로 (scrollbottom.js, the same controller as the conversation screen): the thread lands at its last line and
  // follows what is written until the reader goes up; the pill brings the reader back.
  jump = h("div", { class: "nc-jump", role: "status", hidden: true },
    btn("맨 아래로", () => { jump.hidden = true; tail.stick(); }, { kind: "small", glyph: "chev-down", attrs: { "data-key": "nc-jump" } }));
  tail = scrollbottom.create(thread, { enabled: () => app.pref("scrollBottom") !== false, visible: () => thread.clientHeight > 0 && isOpen(),
    onHold: (on) => { thread.classList.toggle("stuck", on); if (on) jump.hidden = true; } });
  thread.addEventListener("scroll", () => {
    if (tail.nearBottom()) jump.hidden = true;
    else if (!tail.held() && (ctx?.chat?.running || ctx?.sending)) jump.hidden = false;
  }, { passive: true });
  thread.addEventListener("click", (e) => { if (e.target.closest("button, summary")) tail.release(); }, true);  // what is opened by a press stays
  new MutationObserver(() => tail.grew()).observe(thread, { childList: true, subtree: true });  // late pictures, tables, a longer answer
  refuse = h("div", { class: "nc-refuse", role: "alert", hidden: true });
  presetButton = h("button", { type: "button", class: "btn quiet small nc-preset", "data-key": "nc-preset", "aria-haspopup": "menu",
    onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true" && ctx) presetMenu(e.currentTarget); } },
  icon("src"), h("span", { class: "nc-presettext" }, "이 노트만"), icon("chev-down", "chev"));
  scopeButton = btn("범위 설정", () => openPicker(), { kind: "quiet small nc-scopebtn", attrs: { "data-key": "nc-scope", "aria-haspopup": "dialog" } });
  sumLine = h("p", { class: "nc-sum", "aria-live": "polite" });
  scopeBar = h("div", { class: "nc-scope", role: "group", "aria-label": "보낼 자료" },
    h("div", { class: "nc-scoperow" }, presetButton, scopeButton), sumLine);
  selChip = h("div", { class: "nc-selchip", hidden: true });
  input = h("textarea", { class: "nc-input", rows: "3", maxlength: String(MAX_QUESTION), "aria-label": "노트에 대해 질문",
    placeholder: "이 노트에 대해 질문하세요", "data-key": "nc-input", autocomplete: "off",
    onkeydown: (e) => {
      if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      if (!ctx?.chat?.running) send();
    },
    oninput: () => {
      input.rows = clamp(3, input.value.split("\n").length, 8);
      if (ctx?.refusal) { ctx.refusal = null; paintRefusal(); }
      paintSend();
    } });
  pickButton = btn("이 부분에 대해 질문", () => { if (pinSelection()) input.focus({ preventScroll: true }); },
    { kind: "quiet small nc-pick", attrs: { "data-key": "nc-pick", "aria-disabled": "true" } });
  modeButton = h("button", { type: "button", class: "btn quiet small cbtn nc-mode", "data-key": "nc-mode", "aria-haspopup": "menu",
    onclick: (e) => modeMenu(e.currentTarget) }, icon("gauge"), h("span", { class: "nc-modetext" }), icon("chev-down", "chev"));
  effortButton = h("button", { type: "button", class: "btn quiet small cbtn nc-effort", "data-key": "nc-effort",
    "aria-haspopup": "menu", hidden: true, onclick: (e) => effortMenu(e.currentTarget) },
    icon("gauge"), h("span", { class: "nc-efforttext" }), icon("chev-down", "chev"));
  modelButton = h("button", { type: "button", class: "btn quiet small cbtn nc-model", "data-key": "nc-model", "aria-haspopup": "menu", hidden: true,
    onclick: (e) => modelMenu(e.currentTarget) }, icon("cpu"), h("span", { class: "nc-modeltext" }), icon("chev-down", "chev"));
  sendButton = h("button", { type: "button", class: "btn primary nc-send", "data-key": "nc-send",
    onclick: () => { if (ctx?.chat?.running) stop(); else send(); } }, "보내기");
  note = h("p", { class: "help nc-note" }, "질문과 범위에 든 노트의 글이 연결된 AI 모델로 전송됩니다.");
  composer = h("div", { class: "nc-composer" }, refuse, scopeBar, selChip, input,
    h("div", { class: "nc-row" }, pickButton, formats.button(app, () => ({ chat: ctx?.cid || "new", path: ctx?.path }), "nc-writing"),
      h("span", { class: "grow" }), modeButton, modelButton, effortButton, sendButton), note);
}

function paintSend() {
  if (!sendButton) return;
  const running = !!ctx?.chat?.running, sending = !!ctx?.sending && !running;
  const warning = "질문과 범위에 든 노트의 글이 연결된 AI 모델로 전송됩니다.";
  const chars = ctx?.path && !running ? (ctx.pinned?.text || host.text?.() || "").length : 0;
  const estimate = (size) => `약 ${num(Math.ceil(chars / size))}회 · ${num(Math.ceil(chars / size / 2))}분`;
  note.textContent = chars > 3200 ? `${warning} 교정 ${estimate(3200)}${chars > 60000 ? ` / 읽기 ${estimate(10000)}` : ""} (구간당 30초 기준)` : warning;
  sendButton.className = running ? "btn ink nc-send" : "btn primary nc-send";
  const label = running ? "중지" : sending ? "보내는 중" : "보내기";
  if (sendButton.textContent !== label) sendButton.textContent = label;
  sendButton.disabled = sending || !!ctx?.changingModel || !!(ctx?.stored && !ctx.chat);
  if (!running && !sending && !input.value.trim()) sendButton.setAttribute("aria-disabled", "true");
  else sendButton.removeAttribute("aria-disabled");
  sendButton.setAttribute("aria-label", running ? "답변 중지" : "보내기");
}

function modeMenu(anchorEl) {
  const now = ctx?.mode !== undefined ? ctx.mode : ctx?.chat?.node?.answer_mode ?? null;
  const choose = async (id) => {
    ctx.mode = id;
    paintComposerChips();
    if (ctx.cid) {
      try { await app.api(`${base()}/chats/${ctx.cid}`, "PATCH", { answer_mode: id }); } catch (error) { toast(error.message || String(error)); }
    }
  };
  openMenu(anchorEl, [...ask.MODES.map(([id, label, sub]) => ({ label, sub, radio: true, checked: now === id, key: `nc-mode-${id}`, onSelect: () => choose(id) })),
    "sep", { label: "설정의 기본값 따르기", radio: true, checked: now === null, key: "nc-mode-default", onSelect: () => choose(null) }]);
}

async function loadCatalog() {
  if (catalog && Date.now() - catalogAt < 60000) { paintComposerChips(); return; }
  try {
    catalog = await app.api("/api/models");
    catalogAt = Date.now();
  } catch {
    catalog = null;
  }
  paintComposerChips();
}

const modelOn = () => !!catalog?.supported && catalog.backend !== "claude_api" && (!catalog.app || !!catalog.app_efforts?.length);
const noteEffort = () => {
  const level = ctx?.effort !== undefined ? ctx.effort : ctx?.chat?.node?.effort;
  return catalog?.app_efforts?.includes(level) ? level : null;
};

async function chooseModel(change) {
  const mine = ctx;
  if (!mine || mine.sending || mine.changingModel) return;
  mine.changingModel = true;
  paintSend();
  try {
    if (mine.cid) await saveChoice(mine, change);
    else Object.assign(mine, change);
  } catch (error) {
    toast(error.message || String(error));
  } finally {
    mine.changingModel = false;
    if (mine === ctx) { paintComposerChips(); paintSend(); }
  }
}

function effortMenu(anchorEl) {
  const now = noteEffort();
  const levels = catalog?.app_efforts || [];
  openMenu(anchorEl, [null, ...levels].map((level) => ({
    label: level ? effortLabel(level) : "설정 따르기",
    sub: level || effortLabel(catalog.default_effort || "자동"), radio: true, checked: now === level,
    key: `nc-effort-${level || "default"}`, onSelect: () => chooseModel({ effort: level }),
  })));
}

function modelMenu(anchorEl) {
  if (!modelOn()) return;
  const now = ctx.model !== undefined ? ctx.model : ctx.chat?.node?.model || null;
  const choose = (id) => id !== now && chooseModel({ model: id, effort: null });
  const listed = (catalog.models || []).filter((m) => catalog.app || m.proven || m.id === now);
  openMenu(anchorEl, [{ label: "프로젝트 기본값", sub: catalog.default?.resolved ? `지금은 ${catalog.default.resolved}` : null, radio: true, checked: !now,
    key: "nc-model-default", onSelect: () => choose(null) },
  ...listed.map((m) => ({ label: m.id, radio: true, checked: m.id === now, key: `nc-model-${m.id}`, onSelect: () => choose(m.id) }))]);
}

function paintComposerChips() {
  if (!modeButton) return;
  const id = ctx?.mode !== undefined ? ctx.mode : ctx?.chat?.node?.answer_mode ?? null;
  const name = ask.MODES.find(([key]) => key === id)?.[1] || "기본";
  modeButton.querySelector(".nc-modetext").textContent = name;
  modeButton.setAttribute("aria-label", `답변 방식: ${name}`);
  modelButton.hidden = !modelOn();
  effortButton.hidden = modelButton.hidden || !catalog?.app_efforts?.length;
  if (!effortButton.hidden) {
    const text = effortLabel(noteEffort() || catalog.default_effort || "자동");
    effortButton.querySelector(".nc-efforttext").textContent = text;
    effortButton.setAttribute("aria-label", `추론 강도 · ${text}`);
    effortButton.title = noteEffort() ? "추론 강도" : "추론 강도 · 설정 따르기";
  }
  if (!modelButton.hidden) {
    const model = ctx?.model !== undefined ? ctx.model : ctx?.chat?.node?.model || null;
    const text = model || catalog.default?.resolved || "기본 모델";
    modelButton.querySelector(".nc-modeltext").textContent = text;
    modelButton.setAttribute("aria-label", `모델: ${text}`);
    modelButton.setAttribute("title", text);
  }
}

// The place this thread is drawn for: another note or conversation lands at its last line (or where it was left).
const placeKey = () => `${ctx?.project || ""}\0${ctx?.path ?? ""}\0${ctx?.cid || ""}`;

// Draws the thread: the stored exchanges, the divider where the scope changed, the question being answered.
function paintChat() {
  formats.paint(app, composer?.querySelector('[data-key="nc-writing"]'));
  if (!thread) return;
  paintScope();
  paintSelection();
  paintComposerChips();
  paintRefusal();
  paintSend();
  if (!ctx) { fill(thread); paintBusy(); return; }
  const chat = ctx.chat, entries = chat?.entries || [];
  const parts = [];
  if (ctx.error && !chat) {
    parts.push(callout("warn", h("p", { class: "message" }, ctx.error.message || String(ctx.error)),
      { action: btn("다시 불러오기", () => { ctx.error = null; loadChats(); }, { kind: "small", attrs: { "data-key": "nc-again" } }) }));
  }
  const keep = new Set();
  let before = null;
  entries.forEach((entry, i) => {
    if (entry.kind === "summary") return;
    const key = notescopeKey(entry);
    if (before !== null && key && key !== before.key) parts.push(scopeDivider(entry.note.scope));
    if (key) before = { key };
    keep.add(entry.id);
    parts.push(turnNode(entry, i, entries));
  });
  for (const id of [...drawn.keys()]) if (!keep.has(id)) drawn.delete(id);
  const item = chat?.running || null;
  if (item || ctx.sending) parts.push(pendingNode(item));
  else if (!entries.length) parts.push(emptyNode());
  const last = entries[entries.length - 1];
  if (last && !item && !ctx.sending && !last.error && !ctx.refusal) {
    const box = h("div", { class: "nc-followups" });
    followups.paint(box, { entry: last, held: "", ask: (text) => send(text) });
    parts.push(box);
  }
  const key = placeKey(), top = thread.scrollTop, held = tail.held();
  if (landedKey !== key) tail.leave(landedKey);  // the place of the one that was shown is kept
  fill(thread, parts);
  if (landedKey !== key) { landedKey = key; landChat(); }
  else if (held) tail.grew();
  else thread.scrollTop = top;
  tickPending();
  paintBusy();
  if (item || ctx.sending) { if (!tickTimer) tickTimer = setInterval(tickPending, 1000); } else { clearInterval(tickTimer); tickTimer = 0; }
}

const notescopeKey = (entry) => entry.note?.scope?.key || "";

const scopeDivider = (scope) => h("div", { class: "nc-scope-div", role: "separator", "aria-label": `범위 변경: ${scope?.label || ""}` },
  h("span", null, `범위 변경: ${scope?.label || ""}`));

function emptyNode() {
  const chosen = ctx.pinned || candidate;
  const picked = !!chosen && !!ctx.path;
  const preset = notescope.presetOf(ctx.scope, ctx.path);
  const line = !ctx.path ? "고른 범위의 글만 보냅니다. 범위는 아래에서 바꿀 수 있습니다."
    : preset === "note" ? "이 노트의 글만 보냅니다. 범위는 아래에서 바꿀 수 있습니다."
      : "고른 범위의 글을 보냅니다. 범위는 아래에서 바꿀 수 있습니다.";
  return h("div", { class: "nc-empty" },
    h("p", { class: "nc-empty-title" }, ctx.path ? "이 노트에 대해 물어보세요." : "이 위키에 대해 물어보세요."),
    h("p", { class: "help" }, line),
    h("div", { class: "nc-starters", role: "group", "aria-label": "질문 예시" },
      (picked ? PICKED_STARTERS : ctx.path ? STARTERS : STARTERS.slice(0, 3)).map(([label, question], i) => h("button", { type: "button", class: "chip nc-starter",
        "data-key": `nc-starter-${i}`, onclick: () => { if (picked && !ctx.pinned) pinSelection(); send(question); } }, label))));
}

// --- one exchange -----------------------------------------------------------------------------------------------

function turnNode(entry, i, entries) {
  const sig = [entry.id, (entry.text || "").length, entry.error ? 1 : 0, entry.corrected ? 1 : 0, entry.followups?.length || 0,
    (entry.note?.sources || []).length, ctx.path === (host.page()?.path ?? null) ? 1 : 0, host.page()?.editable ? 1 : 0].join(":");
  const kept = drawn.get(entry.id);
  if (kept && kept.sig === sig) return kept.node;
  let body;
  try {
    body = ask.entryView(ctx.cid, entry, i + 1);
    for (const node of body.querySelectorAll("[id^='how-'], [id^='deck-']")) {   // the same answer may be drawn in the 대화 screen too
      const old = node.id;
      node.id = `nc-${old}`;
      for (const button of body.querySelectorAll(`[aria-controls="${CSS.escape(old)}"]`)) button.setAttribute("aria-controls", node.id);
    }
  } catch {
    body = h("section", { class: "entry" }, h("p", { class: "nc-q" }, entry.question), h("p", null, entry.text || ""));
  }
  void entries;
  const work = entry.long_note;
  const resume = work?.token && entry.error ? btn("이어서 하기", () => send(entry.question, work.token),
    { kind: "small", attrs: { "data-key": `${entry.id}-resume` } }) : null;
  const node = h("div", { class: "nc-turn", "data-eid": entry.id }, body, sentLine(entry),
    resume, entry.text && !entry.error ? actions(entry) : null);
  drawn.set(entry.id, { sig, node });
  return node;
}

// `보낸 자료: 이 노트(저장 안 된 글 포함) · 폴더 2에서 찾은 노트 5 · 일부만 보냄`: what the question carried.
function sentLine(entry) {
  const data = entry.note;
  if (!data) return null;
  if (data.gone) return h("p", { class: "nc-sent gone" }, GONE);
  const sources = data.sources || [];
  const parts = [];
  const by = (role) => sources.filter((s) => s.role === role);
  if (by("note").length) parts.push(`이 노트${data.unsaved ? "(저장 안 된 글 포함)" : ""}`);
  if (by("picked").length) parts.push(`고른 노트 ${num(by("picked").length)}`);
  if (by("linked").length) parts.push(`연결된 노트 ${num(by("linked").length)}`);
  const found = by("search");
  if (found.length) parts.push(`폴더에서 찾은 노트 ${num(new Set(found.map((s) => s.path)).size)}`);
  if (data.lookup) parts.push("등록한 자료");
  const work = entry.long_note;
  if (work?.chars) parts.push(`${num(work.chars)}자 중 ${num(work.sent)}자 처리 · ${num(work.done)}/${num(work.total)}구간`);
  for (const s of sources.filter((s) => s.cut && s.role !== "search")) {
    parts.push(`${num(s.chars)}자 중 ${num(s.sent)}자 전달`);
  }
  if (sources.some((s) => s.cut)) parts.push("일부만 보냄");
  if (!parts.length) parts.push("보낸 글 없음");
  const label = `보낸 자료: ${parts.join(" · ")}`;
  return h("button", { type: "button", class: "nc-sent", "data-key": `${entry.id}-sent`, title: data.scope?.label ? `범위: ${data.scope.label}` : null,
    "aria-haspopup": "dialog", onclick: () => openSources(data, { title: "보낸 자료", question: entry.question }) }, icon("doc"), h("span", null, label));
}

function actions(entry) {
  const page = host.page();
  const here = !!ctx.path && page?.path === ctx.path;
  const editable = here && page.editable && page.ready !== false;
  const why = !here ? "이 노트를 연 상태에서만 할 수 있습니다" : !editable ? "이 노트는 고칠 수 없습니다" : "";
  const act = (label, glyph, key, onclick, reason) => btn(label, (e) => { if (e.currentTarget.getAttribute("aria-disabled") === "true") return; onclick(e.currentTarget); },
    { kind: "quiet small", glyph, attrs: { "data-key": `${entry.id}-${key}`, "aria-disabled": reason ? "true" : null, "data-tip": reason || null } });
  if (entry.long_note?.edit) {
    return entry.long_note.draft ? h("div", { class: "nc-acts" },
      act("교정 초안 검토", "doc", "nc-review", (button) => reviewDraft(entry, button), why)) : null;
  }
  return h("div", { class: "nc-acts", role: "group", "aria-label": "이 답으로 하기" },
    ctx.path && act("노트에 추가", "plus", "nc-add", () => addToNote(entry), why),
    act("새 노트로 저장", "doc", "nc-new", (button) => saveAsNote(entry, button), ""),
    ctx.path && act("이 답으로 노트 고치기 제안", "spark", "nc-fix", () => proposeFix(), why));
}

async function reviewDraft(entry, button) {
  const mine = ctx, path = mine.path, source = host.text?.();
  await busy(button, async () => {
    try {
      const result = await app.api(`${base()}/note-chats/${mine.cid}/proposal`, "POST", { id: entry.id, path, base: source });
      if (ctx !== mine || host.page()?.path !== path || host.text() !== source) throw new Error("노트가 바뀌었습니다. 다시 확인하세요.");
      const dialog = openDialog({ title: "교정 초안 검토", wide: true, cls: "nc-dlg",
        body: [h("p", { class: "help" }, "초안은 30일간 보관합니다. 편집기에 넣은 뒤 저장하거나 되돌릴 수 있습니다."),
          h("pre", { class: "nc-pre", tabindex: "0", "aria-label": "교정한 글" }, result.text)],
        footer: [btn("닫기", () => dialog.close(), { kind: "quiet", attrs: { "data-key": "nc-review-close" } }),
          btn("편집기에 넣기", async () => {
            if (ctx !== mine || host.page()?.path !== path) { dialog.close(); return; }
            dialog.close();
            try { await host.apply({ base: source, text: result.text }, path); }
            catch (error) { toast(error.message || String(error), { ms: 6000 }); }
          }, { kind: "primary", attrs: { "data-key": "nc-review-apply" } })] });
    } catch (error) {
      toast(error.message || String(error), { ms: 6000 });
    }
  });
}

async function addToNote(entry) {
  const page = host.page();
  const base0 = host.text?.();
  if (!page || typeof base0 !== "string") { toast("노트를 열어야 추가할 수 있습니다."); return; }
  let at = base0.length;
  const edit = host.edit();
  if (edit && (edit.view === "edit" || edit.view === "split") && caret !== null && caret <= base0.length) {
    const rest = /\n[ \t]*\n/.exec(base0.slice(caret));
    at = rest ? caret + rest.index : base0.length;
  }
  const d = new Date(), day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const result = noteref.composeInsert(base0, at, entry.question, entry.text, day);
  try {
    await host.apply(result, page.path);
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
  }
}

async function saveAsNote(entry, button) {
  await busy(button, async () => {
    try {
      const made = await app.api(`${base()}/chats/${ctx.cid}/entries/${encodeURIComponent(entry.id)}/wiki-note`, "POST", {});
      toast("새 노트를 만들었습니다", { action: made.path ? { label: "열기", onclick: () => host.open(made.path) } : null, ms: 8000 });
      app.wikiChanged?.();
    } catch (error) {
      toast(error.message || "새 노트로 저장하지 못했습니다", { ms: 6000 });
    }
  });
}

function proposeFix() {
  wikiai.carryOver(app.state.id, { chats: [ctx.cid] });
  host.askAI("이 대화의 마지막 답을 반영해 노트를 고쳐줘.");
}

// --- the question being answered ---------------------------------------------------------------------------------

let pendingRefs = null;
function pendingNode(item) {
  const question = item?.question || ctx.sending?.question || "";
  const state = h("p", { class: "nc-wait", role: "status" });
  const phases = h("ul", { class: "nc-phases" });
  const est = h("p", { class: "help nc-est" });
  const draft = h("div", { class: "nc-draft", hidden: true });
  const stopper = btn("중지", () => stop(), { kind: "small", glyph: "stop", attrs: { "data-key": "nc-stop" } });
  pendingRefs = { state, phases, est, draft, item, stopper };
  return h("section", { class: "nc-pending", "aria-label": "답변을 만드는 중" },
    h("p", { class: "nc-q" }, question), state, phases, est, draft, h("div", { class: "row" }, stopper));
}

function tickPending() {
  if (!pendingRefs || !ctx) return;
  const item = ctx.chat?.running || null;
  const { state, phases, est, draft, stopper } = pendingRefs;
  stopper.hidden = !item;
  if (!item) {
    state.textContent = "AI에게 보내는 중";
    fill(phases);
    return;
  }
  const queued = item.phase === "queued";
  if (queued) {
    const ahead = item.ahead > 0 ? item.ahead : Math.max(0, (item.position || 0) - 1);
    state.textContent = ahead > 0 ? `대기 중 · 앞에 ${num(ahead)}개` : "대기 중";
  } else {
    const name = PHASES[item.phase] || "답하는 중";
    const started = item.started_at ? Date.parse(item.started_at) : null;
    state.textContent = started ? `${name} · 경과 ${seconds(Math.max(0, Math.floor((Date.now() - started) / 1000)))}` : name;
  }
  const rows = [];
  for (const [name] of item.phases || []) {
    if (name === item.phase || !PHASES[name] || name === "queued" || rows.some((r) => r.name === name)) continue;
    rows.push({ name, done: true });
  }
  if (!queued && PHASES[item.phase]) rows.push({ name: item.phase, done: false });
  fill(phases, rows.map((row) => h("li", { class: row.done ? "done" : "active" },
    row.done ? icon("tick", "s14") : h("span", { class: "spin", "aria-hidden": "true" }), h("span", null, PHASES[row.name]))));
  const e = item.estimate;
  est.textContent = item.long_note ? "" : e?.n >= 3 && e.median > 0 ? `보통 ${seconds(Math.round(e.median))}` : e?.n ? `지난번 ${seconds(Math.round(e.last))}` : "";
  const text = typeof item.draft === "string" ? item.draft : "";
  draft.hidden = !text;
  if (draft.textContent !== text) draft.textContent = text;
}

// --- what was sent -----------------------------------------------------------------------------------------------

function sourceItem(source, refs, unsavedPage) {
  const lines = refs.filter((r) => r.path === source.path && r.lines).map((r) => `${r.lines}행`);
  return h("li", { class: "nc-src" },
    h("div", { class: "nc-src-name" }, h("strong", null, source.title || source.path), source.unsaved || (unsavedPage && source.role === "note")
      ? h("span", { class: "chip warn" }, "저장 안 된 글") : null),
    h("div", { class: "nc-src-meta" }, h("span", { class: "mono", lang: "en", translate: "no" }, source.path),
      lines.length > 0 && h("span", null, lines.slice(0, 6).join(", ")),
      Number.isFinite(source.sent) && Number.isFinite(source.chars) && h("span", null, `${num(source.sent)}자 / ${num(source.chars)}자`),
      source.cut && h("span", { class: "chip warn" }, "일부만 보냄"),
      source.masked > 0 && h("span", { class: "chip" }, `가린 값 ${num(source.masked)}곳`)));
}

function sourcesBody(data, { question = "", block = "" } = {}) {
  const sources = data.sources || [], refs = data.refs || [];
  const whole = sources.filter((s) => s.role !== "search"), found = sources.filter((s) => s.role === "search");
  const out = [];
  const work = data.long_note;
  if (work) out.push(h("p", { class: "help" },
    `${work.edit ? "교정" : "읽기"} · ${num(work.chars)}자 · ${num(work.total)}구간 · 예상 호출 ${num(work.calls)}회 · 약 ${seconds(work.seconds)} (구간당 30초 기준)`));
  if (data.scope?.label) out.push(h("p", { class: "help" }, `범위: ${data.scope.label}`));
  if (data.selection) out.push(h("p", null, `선택한 부분 (${data.selection.lines}행)을 보냈습니다.`));
  if (whole.length) out.push(h("section", { class: "nc-srcgroup" }, h("h3", null, "노트별 전달 범위"), h("ul", { class: "nc-srclist" }, whole.map((s) => sourceItem(s, refs, data.unsaved)))));
  if (found.length) out.push(h("section", { class: "nc-srcgroup" }, h("h3", null, "폴더에서 찾은 부분"), h("ul", { class: "nc-srclist" }, found.map((s) => sourceItem(s, refs, false)))));
  if (!sources.length) out.push(h("p", { class: "help" }, "보낸 노트 글이 없습니다."));
  if (!question.trim() && (data.scope?.folders > 0 || data.summary?.folders > 0) && block !== "") {
    out.push(h("p", { class: "help" }, "질문을 보내면 폴더에서 맞는 부분을 찾아 보냅니다."));
  }
  if (data.notices?.length) out.push(h("section", { class: "nc-srcgroup" }, h("h3", null, "알림"), h("ul", { class: "nc-notices" }, data.notices.map((n) => h("li", null, n)))));
  if (data.lookup) out.push(h("p", { class: "help" }, "등록한 자료는 질문에 맞는 조각을 찾아서 보냅니다. 무엇을 찾았는지는 답의 근거에 나옵니다."));
  if (block) {
    out.push(h("details", { class: "nc-block" }, summary(work ? "구간 처리 안내 보기" : "보낼 글 전체 보기"), h("pre", { class: "nc-pre", tabindex: "0", role: "region", "aria-label": "보낼 글" }, block)));
  }
  return out;
}

function openSources(data, { title, question = "", block = "" }) {
  const dialog = openDialog({ title, wide: true, cls: "nc-dlg", body: sourcesBody(data, { question, block }),
    footer: [btn("닫기", () => dialog.close(), { kind: "primary", attrs: { "data-key": "nc-dlg-close" } })] });
  return dialog;
}

async function openPreview() {
  if (!ctx) return;
  const mine = ctx, question = input.value;
  const dialog = openDialog({ title: "보내는 자료", wide: true, cls: "nc-dlg", body: h("p", { class: "help", role: "status" }, "보낼 자료를 모으는 중…"),
    footer: [btn("닫기", () => dialog.close(), { kind: "primary", attrs: { "data-key": "nc-dlg-close" } })] });
  try {
    const body = { cid: mine.cid, question, note: noteBody() };
    if (!mine.cid) body.scope = scopeNow();
    const found = await app.api(`${base()}/note-chats/preview`, "POST", body);
    const data = { ...found, scope: found.scope || found.summary, selection: found.selection ? { ...found.selection, lines: found.selection.lines || "" } : null };
    fill(dialog.body, sourcesBody(data, { question, block: found.block || "" }));
  } catch (error) {
    dialog.setError(error);
    fill(dialog.body);
  }
}

// --- citations ---------------------------------------------------------------------------------------------------

const linesOf = (text) => {
  const found = /^(\d+)(?:-(\d+))?$/.exec(String(text || "").trim());
  return found ? [Number(found[1]), Number(found[2] || found[1])] : [1, 1];
};

function headingLineOf(text, heading) {
  const want = linkKey(heading);
  let fence = false, n = 0;
  for (const line of text.split("\n")) {
    n += 1;
    if (/^ {0,3}(```|~~~)/.test(line)) fence = !fence;
    const found = !fence && /^ {0,3}#{1,6}[ \t]+(.{1,200}?)(?:[ \t]+#+)?[ \t]*$/.exec(line);
    if (found && linkKey(found[1].trim()) === want) return n;
  }
  return 0;
}

// Another note: it is opened, and the passage shown once it is drawn. This note: scroll to it and light it up.
export function reveal(ref) {
  if (!ref?.path || !aside) {
    if (ref?.path && app) goToNote(ref);
    return;
  }
  const page = host.page();
  if (!host.visible() || !page || page.path !== ref.path) {
    revealing = { ref, until: Date.now() + 10000 };
    if (lastMode === "over") close(false);
    if (host.visible()) host.open(ref.path, ref.heading || undefined); else goToNote(ref);
    return;
  }
  if (lastMode === "over") close(false);
  requestAnimationFrame(() => showPassage(ref));
}

function goToNote(ref) {
  revealing = { ref, until: Date.now() + 10000 };
  app.go("wiki", app.state.id, argOf(ref.path));
}

function checkReveal() {
  if (!revealing) return;
  if (Date.now() > revealing.until) { revealing = null; return; }
  const page = host.page();
  if (!page || page.path !== revealing.ref.path || page.ready === false) return;
  const { ref } = revealing;
  revealing = null;
  setTimeout(() => showPassage(ref), 120);
}

function missed() { toast("노트가 바뀌어 그 위치를 찾지 못했습니다."); }

function showPassage(ref) {
  let [a, b] = linesOf(ref.lines);
  const edit = host.edit();
  if (edit && edit.view !== "read") {
    const text = edit.ed.value();
    let line = a;
    if (ref.heading && ref.level > 0) {
      const at = /^ {0,3}#{1,6}[ \t]+(.{1,200}?)(?:[ \t]+#+)?[ \t]*$/.exec(text.split("\n")[a - 1] || "");
      if (!at || linkKey(at[1].trim()) !== linkKey(ref.heading)) {
        line = headingLineOf(text, ref.heading);
        if (!line) { missed(); return; }
      }
    }
    if (edit.view === "block") edit.blocks.toLine(line);
    else { if (edit.view === "split") edit.preview?.toLine(line); edit.ed.gotoLine(line); }
    return;
  }
  const scroller = host.scroll();
  if (!scroller) { missed(); return; }
  const map = lineMaps();
  [a, b] = [map.toRead(a), map.toRead(b)];
  reach(scroller, a, Infinity);
  const blocks = [...scroller.querySelectorAll("[data-line]")];
  let target = null;
  for (const node of blocks) {
    if (Number(node.getAttribute("data-line")) > a) break;
    target = node;
  }
  target ||= blocks[0] || null;
  const isHeading = (node) => /^H[1-6]$/.test(node?.tagName || "");
  if (target && ref.heading && ref.level > 0 && isHeading(target) && Number(target.getAttribute("data-line")) === a
    && linkKey(target.textContent.trim()) !== linkKey(ref.heading)) target = null;
  if (!target) {
    if (ref.heading && scrollToHeading(scroller, ref.heading)) return;
    missed();
    return;
  }
  target.scrollIntoView({ block: "start", behavior: calm() });
  const lit = blocks.filter((node) => { const line = Number(node.getAttribute("data-line")); return line >= Number(target.getAttribute("data-line")) && line <= b; }).slice(0, 40);
  if (!lit.length) lit.push(target);
  for (const node of lit) node.classList.add("nc-hit");
  setTimeout(() => { for (const node of lit) node.classList.remove("nc-hit"); }, HIT_MS);
}
