// State, requests, routing, polling and the shell around the views.
import { h, icon, fill, btn, busy, callout, openDialog, toast, when, setApp, openMenu, closeMenu, splitter } from "./ui.js";
import * as explorer from "./explorer.js";
import * as ask from "./ask.js";
import * as sources from "./sources.js";
import * as review from "./review.js";
import * as sql from "./sql.js";
import * as settings from "./settings.js";

const MODE_KEY = "askdb.mode";
const THEME_KEY = "askdb.theme";
const UI_KEY = "askdb.ui";
const UI_LIMIT = 8192;  // bytes of the UI_KEY item
const PER_PROJECT = new Set(["expanded", "last"]);
const VIEWS = { ask: "질문", sources: "자료", review: "기준", sql: "SQL", settings: "설정" };
const modules = { ask, sources, review, sql, settings };
const NAME = /^[A-Za-z0-9가-힣_-]{1,64}$/;
const CID = /^(c[0-9a-f]{10}|new)$/;
const LOST = "서버와 연결이 끊겼습니다. 터미널에서 askdb web 이 실행 중인지 확인하세요.";
const BLOCKED = "브라우저가 새 창을 막았습니다. 주소창의 팝업 허용을 켜거나 탭을 복제하세요.";

const $ = (id) => document.getElementById(id);
const rootElement = document.documentElement;
const wide = matchMedia("(min-width: 1024px)");
const darkSystem = matchMedia("(prefers-color-scheme: dark)");
const banner = $("banner");  // kept: it moves into the view that is open

const state = { status: null, id: null, view: null, mode: "app", lost: false, ended: false, error: null, turn: 0,
  chats: null, cid: null, chat: null, deleted: false, scrollTo: null, newParent: null };
const unread = new Set();  // answered while not open in this window
let arrived = false;  // the open conversation was answered while the window was hidden
let mutating = 0;  // own changes in flight: a conversation that goes then was not deleted elsewhere

function resetProject() {
  Object.assign(state, {
    project: null, review: null, reviewError: null, rules: [],
    chats: null, cid: null, chat: null, deleted: false, scrollTo: null, newParent: null,
    meta: { stamp: null, tables: [], counts: null },
    justSynced: false, error: null,
  });
  unread.clear();
  arrived = false;
}

// --- preferences --------------------------------------------------------------------------------

let remembered = {};  // used when the browser refuses storage

const isMap = (value) => !!value && typeof value === "object" && !Array.isArray(value);

function readPrefs() {
  let text = null;
  try {
    text = localStorage.getItem(UI_KEY);
  } catch {
    return remembered;
  }
  if (text === null) return {};
  try {
    const value = JSON.parse(text);
    return isMap(value) ? value : {};
  } catch {
    return {};
  }
}

function pref(name) {
  let value = readPrefs()[name];
  if (PER_PROJECT.has(name)) value = isMap(value) && Object.hasOwn(value, state.id) ? value[state.id] : undefined;
  if (name === "panelW") return Number.isFinite(value) ? Math.min(480, Math.max(220, Math.round(value))) : null;
  if (name === "collapsed") return value === true;
  if (name === "expanded") return Array.isArray(value) ? value.filter((id) => typeof id === "string") : [];
  if (name === "last") return typeof value === "string" ? value : null;
  return value;
}

function setPref(name, value) {
  const all = { ...readPrefs() };
  if (PER_PROJECT.has(name)) {
    if (!state.id) return;
    const map = isMap(all[name]) ? { ...all[name] } : {};
    delete map[state.id];  // the project used now goes last, so it is dropped last
    map[state.id] = value;
    all[name] = map;
  } else {
    all[name] = value;
  }
  remembered = shrink(all);
  try {
    localStorage.setItem(UI_KEY, JSON.stringify(remembered));
  } catch {
    // Storage is unavailable or full: the choice lasts until the page is closed.
  }
}

function shrink(all) {
  const size = () => new TextEncoder().encode(JSON.stringify(all)).length;
  for (const name of PER_PROJECT) {
    if (!isMap(all[name])) continue;
    for (const id of Object.keys(all[name])) {
      if (size() <= UI_LIMIT) return all;
      if (id !== state.id) delete all[name][id];
    }
  }
  while (size() > UI_LIMIT) {
    const open = all.expanded?.[state.id];
    if (!open?.length) return {};  // something else is in there: start over
    all.expanded[state.id] = open.slice(Math.ceil(open.length / 2));
  }
  return all;
}

// --- requests -----------------------------------------------------------------------------------

async function api(path, method = "GET", body) {
  const options = { method };
  if (method !== "GET") {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body || {});
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    setLost(true);
    throw new Error(LOST);
  }
  setLost(false);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) endSession();
  if (!response.ok) {
    throw Object.assign(new Error(data.error || `HTTP ${response.status}`),
      { status: response.status, code: data.code, snippet: data.snippet });
  }
  return data;
}

function endSession() {
  state.ended = true;
  clearTimeout(timer);
  rootElement.removeAttribute("data-collapsed");
  document.body.className = "solo";
  document.body.replaceChildren(h("main", { class: "card solo-card" },
    h("h1", null, "세션이 끝났습니다"), h("p", null, "터미널에 표시된 주소로 다시 여세요.")));
}

function setLost(lost) {
  if (state.lost === lost || state.ended) return;
  state.lost = lost;
  paintBanner();
  if (lost) schedule();
}

const base = (id = state.id) => `/api/projects/${encodeURIComponent(id)}`;

// Fetches one part of the open project; a reply for a project left meanwhile is dropped.
async function load(part, path) {
  const turn = state.turn;
  const data = await api(base() + path);
  if (turn === state.turn) state[part] = data;
}

const loadStatus = async () => { state.status = await api("/api/status"); };
const loadProject = () => load("project", "");

const query = async (text) => (await api(`${base()}/sql`, "POST", { sql: text }));
const records = (result) => result.rows.map((row) => Object.fromEntries(result.columns.map((c, i) => [c, row[i]])));

// Table names, descriptions and counts, shared by the views; reread after each sync.
async function loadMeta() {
  const warehouse = state.project?.warehouse;
  const turn = state.turn;
  if (!warehouse?.exists) { state.meta = { stamp: null, tables: [], counts: null }; return; }
  const [tables, counts] = await Promise.all([
    query("SELECT table_name, description, grain, row_count, status, source FROM agents.tables ORDER BY 1").then(records, () => []),
    query("SELECT (SELECT count(*) FROM agents.tables) AS tables, (SELECT count(*) FROM docs.files) AS docs, "
      + "(SELECT count(*) FROM agents.skipped) AS skipped").then((r) => records(r)[0], () => null),
  ]);
  if (turn === state.turn) state.meta = { stamp: warehouse.synced_at, tables, counts };
}

async function loadReview() {
  const turn = state.turn;
  try {
    const data = await api(`${base()}/review`);
    const rules = data.warehouse
      ? await query("SELECT content FROM agents.root WHERE section = 'rule' ORDER BY ord")
        .then((r) => r.rows.map((row) => row[0]), () => [])
      : [];
    if (turn !== state.turn) return;
    Object.assign(state, { review: data, rules, reviewError: null });
  } catch (error) {
    // A lost connection has its own banner; what was loaded stays on screen.
    if (turn === state.turn && !state.lost) state.reviewError = error;
  }
  paintShell();
}

// "표 이름" for people: the description when there is one, else the name after the source prefix.
const friendly = (table) => state.meta.tables.find((t) => t.table_name === table)?.description
  || table.split(".").pop().split("__").pop();

// How many definitions wait for a decision.
function undecided() {
  const data = state.review;
  if (!data) return 0;
  return data.problems.length + data.metrics.filter((m) => m.file_status === "draft").length
    + data.joins.filter((j) => j.file_status === null).length;
}

// --- conversations ------------------------------------------------------------------------------

let sent = 0, applied = 0;  // order of the tree requests, so that an older reply never wins
let chatAsked = 0, chatLoading = 0;

const nodeOf = (cid) => state.chats?.nodes.find((n) => n.id === cid);
const busyChat = (cid) => state.chats?.running.find((r) => r.chat === cid);
const isOpen = (cid) => state.view === "ask" && state.cid === cid;

async function loadChats() {
  if (!state.id) return;
  const turn = state.turn, order = ++sent, rev = state.chats?.rev;
  const data = await api(`${base()}/chats${rev === undefined ? "" : `?rev=${rev}`}`);
  if (turn !== state.turn || order < applied) return;
  applied = order;

  const before = state.chats;
  const next = { rev: data.rev, nodes: data.nodes || before?.nodes || [], running: data.running,
    busy: data.busy, max_asks: data.max_asks };
  const same = before && JSON.stringify([before.rev, before.running, before.busy])
    === JSON.stringify([next.rev, next.running, next.busy]);
  state.chats = next;

  let gone = false;
  if (before && !same) {
    const counts = new Map(before.nodes.map((n) => [n.id, n.count]));
    const ids = new Set(next.nodes.map((n) => n.id));
    for (const node of next.nodes) {
      if (node.type !== "chat" || !(node.count > (counts.get(node.id) ?? 0))) continue;
      if (!isOpen(node.id)) unread.add(node.id);
      else if (document.hidden) arrived = true;
    }
    for (const id of unread) if (!ids.has(id)) unread.delete(id);
    gone = counts.has(state.cid) && !ids.has(state.cid);
  }
  if (gone) lostChat();
  else await syncChat();
  if (turn !== state.turn) return;

  if (!same) {
    paintChats();
    // A question can withdraw the proof, so look at the AI connection again when one ends.
    const now = new Set(next.running.map((r) => r.id));
    if (before?.running.some((r) => !now.has(r.id))) loadStatus().then(paintChats, () => {});
  }
  // A sync started in another window.
  if (next.busy === "sync" && state.project && state.project.busy !== "sync") {
    loadProject().then(() => { render(); schedule(); }, () => {});
  }
  schedule();
}

// Brings the open conversation up to date with what the tree says about it.
async function syncChat() {
  const cid = state.cid;
  if (!cid || cid === "new" || state.deleted) return;
  if (!state.chat) {
    if (!chatLoading) await loadChat();
    return;
  }
  const node = nodeOf(cid), running = busyChat(cid), held = state.chat.node;
  if ((node && (node.updated_at !== held.updated_at || node.count !== held.count)) || !!state.chat.running !== !!running) {
    await loadChat();
    return;
  }
  if (node) state.chat.node = node;
  if (running) state.chat.running = running;
}

async function loadChat() {
  const turn = state.turn, cid = state.cid;
  if (!cid || cid === "new") {
    state.chat = null;
    paintAsk();
    return;
  }
  const order = ++chatAsked;
  const stale = () => turn !== state.turn || cid !== state.cid || order !== chatAsked;
  let data;
  chatLoading += 1;
  try {
    data = await api(`${base()}/chats/${encodeURIComponent(cid)}`);
  } catch (error) {
    if (stale()) return;
    if (error.status !== 404) throw error;
    lostChat();
    return;
  } finally {
    chatLoading -= 1;
  }
  if (stale()) return;
  state.chat = data;
  state.deleted = false;
  paintAsk();
  paintShell();
  schedule();
}

// The open conversation no longer exists.
function lostChat() {
  const cid = state.cid;
  if (mutating) {  // removed from this window: move on without a word
    const next = pickChat(cid);
    if (state.view !== "ask") {
      state.cid = state.chat = null;
      return;
    }
    history.replaceState(null, "", hashOf(state.id, "ask", next));
    ask.leave?.();
    selectChat(next);
    render();
    ask.enter?.();
    loadChat().catch(fail);
    return;
  }
  state.deleted = true;
  state.chat = null;
  paintAsk();
  paintShell();
}

// The conversation `#/p/ask` stands for: the last one opened here, else the newest, else a new one.
function pickChat(except) {
  const chats = (state.chats?.nodes || []).filter((n) => n.type === "chat" && n.id !== except);
  const last = pref("last");
  if (chats.some((n) => n.id === last)) return last;
  return chats.reduce((best, n) => (!best || n.updated_at > best.updated_at ? n : best), null)?.id || "new";
}

function selectChat(cid) {
  state.cid = cid;
  state.chat = null;
  state.deleted = false;
  arrived = false;
  if (cid === "new") return;
  state.newParent = null;
  unread.delete(cid);
  setPref("last", cid);
}

function openChat(cid, { entry } = {}) {
  state.scrollTo = entry ?? null;
  closeDrawer();
  go("ask", state.id, cid);
}

function newChat(parent = null) {
  state.newParent = parent;
  closeDrawer();
  go("ask", state.id, "new");
}

function chatCreated(cid) {
  history.replaceState(null, "", hashOf(state.id, "ask", cid));
  selectChat(cid);
  paintChats();
}

const channel = "BroadcastChannel" in window ? new BroadcastChannel("askdb") : null;

async function mutateChats(fn) {
  const project = state.id;
  mutating += 1;
  try {
    const result = await fn();
    channel?.postMessage({ project });
    await loadChats();
    return result;
  } finally {
    mutating -= 1;
  }
}

function openWindow(cid) {
  const url = location.pathname + hashOf(state.id, "ask", cid);
  if (!window.open(url, "_blank", "popup,width=1180,height=820")) toast(BLOCKED);
}

// An address from an answer: shown in full, opened only on a second, deliberate click.
function openExternal(url) {
  let address;
  try {
    address = new URL(url);
  } catch {
    return;
  }
  if (!["http:", "https:", "mailto:"].includes(address.protocol)) return;
  let shown = String(url);
  try {
    const decoded = decodeURI(shown);
    // Never show characters that reorder or hide the text.
    if (!/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/.test(decoded)) shown = decoded;
  } catch {
    // Not UTF-8 underneath: shown as written.
  }
  const dialog = openDialog({
    title: "외부 주소 열기",
    body: [h("p", { class: "mono url", lang: "en", translate: "no" }, shown),
      h("p", { class: "help" }, "askdb 밖의 주소입니다. 주소에 자료 내용이 담겨 있지 않은지 확인하고 여세요.")],
    footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }),
      h("button", { type: "submit", class: "btn primary" }, "열기")],
    onSubmit: () => {
      dialog.close();
      window.open(url, "_blank", "noopener,noreferrer");
    },
  });
}

const exportUrl = (cid) => `${base()}/chats/${encodeURIComponent(cid)}/export.md`;

// --- banner -------------------------------------------------------------------------------------

let failure = null;

// An error with no better place: shown above the current view until dismissed or the view changes.
function fail(error) {
  if (state.ended) return;
  failure = error && !state.lost ? error : null;
  paintBanner();
}

function paintBanner() {
  if (state.ended) return;
  const stale = state.project?.warehouse.stale && state.project.busy !== "sync" && state.view !== "settings";
  const items = [
    state.lost && callout("crit", h("p", null, LOST), { action: btn("다시 시도", (e) => busy(e.currentTarget, retry), { kind: "small" }) }),
    failure && callout("crit", h("p", { class: "message" }, failure.message), {
      action: btn(null, () => fail(null), { kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": "알림 닫기" } }),
    }),
    state.error && callout("crit", h("p", { class: "message" }, `프로젝트를 불러오지 못했습니다. ${state.error.message}`), {
      action: btn("다시 시도", () => open(state.id).then(route), { kind: "small" }),
    }),
    stale && callout("warn", h("p", null, "바뀐 자료나 기준이 아직 반영되지 않았습니다."), {
      action: btn("지금 동기화", (e) => busy(e.currentTarget, async () => { go("sources"); await sources.start(); })
        .catch(fail), { kind: "small", attrs: { "data-key": "banner-sync" } }),
    }),
  ].filter(Boolean);
  fill(banner, items);
  banner.hidden = !items.length;
  // Under the heading of the view that is open.
  const head = state.view && document.querySelector(`#v-${state.view} > .viewhead`);
  if (head) {
    if (head.nextElementSibling !== banner) head.after(banner);
  } else if (banner.parentElement !== $("main")) {
    $("main").prepend(banner);
  }
}

async function retry() {
  try {
    await loadStatus();
    if (state.id) await Promise.all([loadProject(), loadChats(), loadChat()]);
    if (state.id) await Promise.all([loadMeta(), loadReview()]);
    render();
    schedule();
  } catch (error) {
    fail(error);
  }
}

// --- shell --------------------------------------------------------------------------------------

let explorerIn = null;

// The one explorer element lives in the panel (desktop) or in the drawer (app).
function placeExplorer() {
  const parent = $(state.mode === "app" ? "drawer-slot" : "panel-body");
  if (parent !== explorerIn) {
    explorer.mount(parent);
    explorerIn = parent;
  }
  explorer.paint();
}

const paintAsk = () => { if (!state.ended && state.view === "ask" && state.id) ask.paint(); };

function paintChats() {
  if (state.ended) return;
  explorer.paint();
  paintShell();
  paintAsk();
}

function paintLayout() {
  const desktop = state.mode === "desktop";
  const here = desktop && state.view === "ask" && !!state.id;
  const collapsed = pref("collapsed");
  const open = here && !collapsed;
  rootElement.toggleAttribute("data-collapsed", here && collapsed);
  $("panel").hidden = $("split").hidden = !open;
  if (rootElement.hasAttribute("data-resizing")) return;  // the splitter is writing the width
  if (!desktop) {
    rootElement.style.removeProperty("--panel-w");
  } else if (!open) {
    rootElement.style.setProperty("--panel-w", "0px");
  } else {
    const width = pref("panelW");
    if (width) rootElement.style.setProperty("--panel-w", `${width}px`);
    else rootElement.style.removeProperty("--panel-w");
    $("split").setAttribute("aria-valuenow", String(width || defaultWidth()));
  }
}

const defaultWidth = () => (matchMedia("(min-width: 1280px)").matches ? 280 : 240);

function paintStatus(ai, syncLine) {
  const aiLine = !ai ? "AI 확인 중" : ai.ready ? "AI 연결됨" : "AI 연결 필요";
  const which = ai?.label ? `${ai.label} · ${ai.model_label}` : "";
  const text = [aiLine, which].filter(Boolean).join(" · ");
  for (const [button, line] of [["sb-ai", text], ["dr-ai", text], ["sb-sync", syncLine], ["dr-sync", syncLine]]) {
    const element = $(button);
    const label = element.querySelector(".text");
    if (label.textContent !== line) label.textContent = line;
    element.querySelector(".dot")?.classList.toggle("warn", !ai?.ready);
  }
  const running = state.chats?.running || [];
  const answering = running.filter((r) => r.started_at).length;
  const waiting = running.length - answering;
  const button = $("sb-run");
  button.hidden = !running.length;
  button.querySelector(".text").textContent = [answering && `답변 중 ${answering}`, waiting && `대기 ${waiting}`]
    .filter(Boolean).join(" · ");
  const version = state.status?.version;
  $("sb-version").textContent = version ? `askdb ${version}` : "askdb";
}

function runningMenu(anchor) {
  openMenu(anchor, (state.chats?.running || []).map((r) => ({
    label: nodeOf(r.chat)?.title || r.question,
    icon: r.started_at ? "chat" : "queue",
    hint: r.started_at ? "답변 중" : "대기",
    onSelect: () => openChat(r.chat),
  })));
}

function projectMenu(anchor) {
  const projects = state.status?.projects || [];
  openMenu(anchor, [
    ...projects.map((p) => ({ label: p.id, icon: p.id === state.id ? "tick" : null,
      hint: p.busy === "ask" ? "답변 중" : p.busy === "sync" ? "동기화 중" : null,
      onSelect: () => { location.hash = hashOf(p.id, null); } })),
    "sep",
    { label: "새 프로젝트", icon: "plus", onSelect: newProject },
  ]);
}

function paintShell() {
  if (state.ended) return;
  const projects = state.status?.projects || [];
  rootElement.toggleAttribute("data-welcome", !!state.status && !projects.length);

  const select = $("project");
  const ids = projects.map((p) => p.id);
  if (select.dataset.ids !== ids.join("\n")) {
    select.dataset.ids = ids.join("\n");
    fill(select, ids.map((id) => h("option", { value: id }, id)));
  }
  if (state.id) select.value = state.id;

  const projectButton = $("projbtn");
  const short = Array.from(state.id || "").slice(0, 2).join("");
  if (projectButton.textContent !== short) projectButton.textContent = short;
  projectButton.setAttribute("aria-label", `프로젝트 ${state.id || ""}, 바꾸기`);
  projectButton.setAttribute("data-tip", `프로젝트 · ${state.id || ""}`);

  const ai = state.status?.ai;
  const syncing = state.project?.busy === "sync";
  const warehouse = state.project?.warehouse;
  const syncLine = syncing ? "동기화 중…" : warehouse?.exists ? `${when(warehouse.synced_at)} 동기화` : "아직 동기화 안 함";

  for (const link of $("tabs").querySelectorAll("a")) {
    const view = link.dataset.view;
    link.href = hashOf(state.id || "", view, view === "ask" ? state.cid : null);
    if (view === state.view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    const badge = link.querySelector(".badge");
    let text = "", cls = "", name = VIEWS[view];
    if (view === "ask" && state.chats?.running.length) {
      cls = "busy";
      name = "질문, 답변 중";
    } else if (view === "review" && undecided()) {
      text = String(undecided());
      name = `기준, 확인 필요 ${text}개`;
    } else if (view === "sources" && syncing) {
      cls = "busy";
      name = "자료, 동기화 중";
    } else if (view === "sources" && warehouse?.stale) {
      cls = "dotted";
      name = "자료, 동기화 필요";
    } else if (view === "settings" && ai && !ai.ready) {
      cls = "dotted";
      name = "설정, AI 연결 필요";
    }
    badge.hidden = !(text || cls);
    badge.className = `badge ${cls}`.trim();
    badge.textContent = text;
    link.setAttribute("aria-label", name);
    link.setAttribute("data-tip", name);
  }

  paintStatus(ai, syncLine);
  for (const line of document.querySelectorAll(".vh-project")) line.textContent = state.id || "";
  paintTitle();
  paintLayout();
}

function paintTitle() {
  let title = "askdb";
  if (state.view && state.id) {
    const name = state.view !== "ask" ? VIEWS[state.view]
      : state.cid === "new" ? "새 대화" : nodeOf(state.cid)?.title || state.chat?.node.title || VIEWS.ask;
    title = `${arrived ? "● " : ""}${name} · ${state.id} · askdb`;
  }
  if (document.title !== title) document.title = title;
}

function render() {
  if (state.ended) return;
  const welcome = state.status && !state.status.projects.length;
  $("v-welcome").hidden = !welcome;
  for (const view of Object.keys(modules)) $(`v-${view}`).hidden = welcome || view !== state.view;
  paintShell();
  if (!welcome && state.view) modules[state.view].paint();
  paintBanner();
}

function togglePanel() {
  if (state.mode === "app") {
    if ($("drawer").open) closeDrawer();
    else openDrawer();
    return;
  }
  if (state.view !== "ask") return;
  const collapsed = !pref("collapsed");
  const inside = $("panel").contains(document.activeElement) || document.activeElement === $("split");
  setPref("collapsed", collapsed);
  rootElement.setAttribute("data-animate", "");
  setTimeout(() => rootElement.removeAttribute("data-animate"), 220);
  paintShell();
  explorer.paint();
  if (collapsed && inside) document.querySelector("#v-ask .vh-panel")?.focus();
  else if (!collapsed) $("panel").querySelector("button, input, [tabindex='0']")?.focus();
}

function openDrawer() {
  const drawer = $("drawer");
  if (state.mode !== "app" || drawer.open) return;
  closeMenu(false);
  placeExplorer();
  paintShell();
  drawer.showModal();
}

function closeDrawer() {
  const drawer = $("drawer");
  if (drawer.open) drawer.close();
}

// --- routing ------------------------------------------------------------------------------------

function hashOf(id, view, cid) {
  return `#/${encodeURIComponent(id)}${view ? `/${view}` : ""}${view === "ask" && cid ? `/${cid}` : ""}`;
}

function parseHash() {
  const match = /^#\/([^/]+)(?:\/([a-z]+))?(?:\/([^/]*))?$/.exec(location.hash);
  if (!match) return {};
  try {
    const view = Object.hasOwn(VIEWS, match[2]) ? match[2] : null;
    return { id: decodeURIComponent(match[1]), view, cid: view === "ask" && CID.test(match[3] || "") ? match[3] : null };
  } catch {
    return {};
  }
}

function go(view, id = state.id, cid = null) {
  const target = hashOf(id, view, cid);
  if (location.hash === target) route();
  else location.hash = target;
}

async function open(id) {
  state.turn += 1;
  const turn = state.turn;
  state.id = id;
  resetProject();
  for (const module of Object.values(modules)) module.reset();
  failure = null;
  closeMenu(false);
  explorer.paint();
  render();
  try {
    await Promise.all([loadProject(), loadChats()]);
    await Promise.all([loadMeta(), loadReview()]);
  } catch (error) {
    if (turn === state.turn) state.error = error;
  }
}

let first = true;

async function route() {
  if (state.ended || !state.status) return;
  const ids = state.status.projects.map((p) => p.id);
  if (!ids.length) {
    state.id = state.view = null;
    welcome();
    render();
    return;
  }
  let { id, view, cid } = parseHash();
  if (!ids.includes(id)) [id, view, cid] = [ids[0], null, null];
  if (id !== state.id || !state.project) {
    if (id !== state.id || state.error) {
      state.view = view || state.view || "sources";  // where the skeleton shows
      await open(id);
    } else {
      return;  // still loading; the load in flight finishes the routing
    }
    const now = parseHash();
    if (now.id && now.id !== id && ids.includes(now.id)) return;
    if (now.id === id) ({ view, cid } = now);
  }
  view = view || (state.project?.warehouse.exists ? "ask" : "sources");
  if (view === "ask") {
    // Not listed yet: made in another window since the last look.
    if (!state.chats || (cid && cid !== "new" && cid !== state.cid && !nodeOf(cid))) {
      const hash = location.hash;
      await loadChats().catch(fail);
      if (location.hash !== hash) return;  // the newer address is routed by its own call
    }
    if (!cid && state.chats) cid = pickChat();
  } else {
    cid = null;
  }
  const target = hashOf(id, view, cid);
  if (location.hash !== target) history.replaceState(null, "", target);
  enter(view, cid);
}

function enter(view, cid) {
  const changed = view !== state.view || first;
  const switching = view === "ask" && !!cid && cid !== state.cid;
  if (view !== state.view) {
    modules[state.view]?.leave?.();
    failure = null;
    $("tip").style.display = "none";
  } else if (switching && state.cid) {
    ask.leave?.();  // while `state.cid` still names the conversation being left
  }
  closeMenu(false);
  state.view = view;
  if (switching) selectChat(cid);
  else if (view === "ask" && state.cid) {
    unread.delete(state.cid);
    arrived = false;
  }
  render();
  modules[view].enter?.();
  explorer.paint();
  if (view === "ask" && state.cid && state.cid !== "new" && !state.chat && !state.deleted) loadChat().catch(fail);
  if (view === "review" && state.project) loadReview().then(() => state.view === "review" && review.paint());  // the file may have changed
  if (changed && !first && !$("drawer").open) $("main").focus({ preventScroll: true });
  first = false;
  schedule();
}

// --- polling ------------------------------------------------------------------------------------

let timer = null, due = 0, ticking = false;

const working = () => state.project?.busy === "sync" || state.chats?.busy === "sync"
  || !!state.chats?.running.length || !!state.chat?.running || settings.testing();

// Every second while something runs, also in a hidden window so that its title can say an
// answer came; else every five seconds, and not at all while hidden.
function delay() {
  if (state.ended) return 0;
  if (state.lost) return 5000;
  if (working()) return 1000;
  return state.id && document.visibilityState === "visible" ? 5000 : 0;
}

function schedule() {
  if (ticking) return;
  const wanted = delay();
  if (!wanted || (timer && due <= Date.now() + wanted)) return;
  clearTimeout(timer);
  due = Date.now() + wanted;
  timer = setTimeout(tick, wanted);
}

async function tick() {
  clearTimeout(timer);
  timer = null;
  if (ticking || !delay()) return;
  ticking = true;
  const turn = state.turn;
  const left = () => turn !== state.turn;  // another project was opened meanwhile
  try {
    if (state.lost) {
      await retry();
    } else {
      if (!left() && state.project?.busy === "sync") {
        await loadProject();
        if (left()) { /* nothing of the old project is left to paint */ }
        else if (state.project.busy !== "sync") await synced();
        else {
          paintShell();
          if (state.view === "sources") sources.progress();
          paintAsk();
        }
      }
      if (!left() && state.project) await loadChats();
      if (settings.testing()) await settings.poll();
    }
  } catch (error) {
    if (!state.lost) fail(error);
  } finally {
    ticking = false;
    schedule();
  }
}

// Something may have changed elsewhere: look now instead of at the next turn.
const refresh = () => { if (state.project) loadChats().catch(() => {}); };

async function synced() {
  const { error, cancelled } = state.project.sync;
  const done = !error && !cancelled;
  state.justSynced = done;
  await Promise.all([loadStatus(), loadMeta(), loadReview()]);
  render();
  if (done) toast("동기화를 마쳤습니다");
}

// --- first run and new projects -----------------------------------------------------------------

function nameField(value) {
  const input = h("input", { type: "text", id: "project-name", maxlength: "64", value, autocomplete: "off",
    "aria-describedby": "project-name-help project-name-error" });
  const error = h("p", { class: "error", id: "project-name-error", hidden: true });
  const check = () => {
    const ok = NAME.test(input.value.trim());
    error.textContent = ok ? "" : "띄어쓰기와 특수문자는 쓸 수 없습니다.";
    error.hidden = ok;
    input.setAttribute("aria-invalid", String(!ok));
    return ok;
  };
  input.addEventListener("input", () => { if (!error.hidden) check(); });
  const node = h("div", { class: "field" }, h("label", { for: "project-name" }, "프로젝트 이름"), input,
    h("p", { class: "help", id: "project-name-help" }, "함께 분석할 자료 묶음의 이름입니다. 한글·영문·숫자·-·_ 를 쓸 수 있습니다."), error);
  const refuse = (message) => { error.textContent = message; error.hidden = false; input.setAttribute("aria-invalid", "true"); input.focus(); };
  return { node, input, check, refuse };
}

async function create(field) {
  if (!field.check()) { field.input.focus(); return false; }
  const name = field.input.value.trim().normalize("NFC");
  try {
    await api("/api/projects", "POST", { name });
  } catch (error) {
    field.refuse(error.message);
    return false;
  }
  await loadStatus();
  $("dlg").close();  // the "new project" dialog makes room for "add a source"
  location.hash = hashOf(name, "sources");
  await route();
  sources.openAdd();
  return true;
}

function welcome() {
  const root = $("v-welcome");
  if (root.childElementCount) return;
  const field = nameField("내자료");
  const start = h("button", { type: "submit", class: "btn primary" }, "시작하기");
  const form = h("form", { class: "stack", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); busy(start, () => create(field)).then((done) => { if (done) fill(root); }); } },
    field.node, start);
  fill(root, h("div", { class: "card welcome" },
    h("h1", null, "자료에 대해 우리말로 물어보세요"),
    h("p", { class: "muted" }, "폴더, GitHub 저장소, 웹사이트를 등록하면 askdb가 내용을 읽어 두고, 질문에 표와 차트로 답합니다. 원본 파일은 읽기만 합니다."),
    h("ol", null, [["자료 추가", "분석할 폴더나 저장소, 웹사이트를 고릅니다"], ["동기화", "자료를 읽어 분석용 데이터로 만듭니다"],
      ["질문", "궁금한 것을 물어보면 답과 근거를 보여 줍니다"]].map(([title, line], i) =>
      h("li", null, h("span", { class: "stepnum", "aria-hidden": "true" }, String(i + 1)),
        h("div", null, h("b", null, title), h("span", { class: "line" }, line))))),
    form));
}

function newProject() {
  const field = nameField("");
  const make = h("button", { type: "submit", class: "btn primary" }, "만들기");
  const dialog = openDialog({
    title: "새 프로젝트", body: field.node,
    footer: [btn("취소", () => dialog.close()), make],
    onSubmit: () => busy(make, () => create(field)).catch((error) => dialog.setError(error)),
  });
  field.input.focus();
}

// The three steps of a project, until the first sync is done.
function stepsGuide() {
  const count = state.project?.sources.length || 0;
  const steps = [
    { title: "자료 추가", done: count > 0, line: count ? `자료 ${count}개 등록됨` : "폴더, 저장소, 웹사이트를 고릅니다" },
    { title: "동기화", done: !!state.project?.warehouse.exists, line: "자료를 읽어 분석용 데이터로 만듭니다" },
    { title: "질문", done: false, line: "우리말로 물어보면 표와 차트로 답합니다" },
  ];
  const current = steps.findIndex((s) => !s.done);
  return h("ol", { class: "card guide", "aria-label": "시작하는 순서" }, steps.map((s, i) =>
    h("li", { class: s.done ? "done" : null, "aria-current": i === current ? "step" : null },
      h("span", { class: "stepnum" }, s.done ? [icon("tick"), h("span", { class: "sr" }, "완료")] : String(i + 1)),
      h("div", null, h("b", null, s.title), h("span", { class: "line" }, s.line)))));
}

// --- mode and theme -----------------------------------------------------------------------------

function storedMode() {
  try {
    const value = localStorage.getItem(MODE_KEY);
    return value === "app" || value === "desktop" ? value : null;
  } catch {
    return null;
  }
}

function storedTheme() {
  try {
    const value = localStorage.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

let mode = storedMode();
let theme = storedTheme();

function applyMode() {
  state.mode = mode || (wide.matches ? "desktop" : "app");
  rootElement.setAttribute("data-mode", state.mode);
  rootElement.toggleAttribute("data-forced", !!mode);
  for (const radio of document.querySelectorAll("input[data-choice=mode]")) radio.checked = radio.value === (mode || "auto");
}

// After the mode changed: the explorer moves and everything is painted for the new shape.
function reshape() {
  const before = state.mode;
  applyMode();
  if (before === state.mode) return;
  closeMenu(false);
  closeDrawer();
  placeExplorer();
  render();
}

const THEMES = { auto: ["theme", "자동", "light"], light: ["sun", "밝게", "dark"], dark: ["moon", "어둡게", "auto"] };
const THEME_WORDS = { auto: "자동", light: "밝게", dark: "어둡게" };

function applyTheme() {
  rootElement.setAttribute("data-theme", theme || (darkSystem.matches ? "dark" : "light"));
  for (const radio of document.querySelectorAll("input[data-choice=theme]")) radio.checked = radio.value === (theme || "auto");
  const [glyph, word, next] = THEMES[theme || "auto"];
  const button = $("theme");
  const label = `테마: ${word}. 누르면 ${THEME_WORDS[next]}`;
  button.setAttribute("aria-label", label);
  button.setAttribute("data-tip", label);
  button.replaceChildren(icon(glyph));
}

function chooseMode(value) {
  mode = value === "auto" ? null : value;
  try {
    if (mode) localStorage.setItem(MODE_KEY, mode);
    else localStorage.removeItem(MODE_KEY);
  } catch {
    // Storage is unavailable: the choice lasts until the page is closed.
  }
  reshape();
  applyMode();  // the radios, also when the shape did not change
  render();
}

function chooseTheme(value) {
  theme = value === "auto" ? null : value;
  try {
    if (theme) localStorage.setItem(THEME_KEY, theme);
    else localStorage.removeItem(THEME_KEY);
  } catch {
    // As above.
  }
  applyTheme();
}

// --- start --------------------------------------------------------------------------------------

export const app = {
  state, api, base, query, records, friendly, undecided, stepsGuide, newProject,
  loadStatus, loadProject, loadChats, loadChat, loadMeta, loadReview, when,
  openSql: (text) => { sql.load(text); go("sql"); },
  go, fail, render, paintShell, schedule,
  chooseMode, chooseTheme, choices: () => ({ mode: mode || "auto", theme: theme || "auto" }),
  mutateChats, openChat, newChat, chatCreated, openWindow, openExternal, exportUrl, pref, setPref,
  togglePanel, openDrawer, closeDrawer, busyChat, unread,
};

function wire() {
  $("theme").addEventListener("click", () => chooseTheme(THEMES[theme || "auto"][2]));
  $("projbtn").addEventListener("click", (e) => projectMenu(e.currentTarget));
  $("project").addEventListener("change", (e) => { location.hash = hashOf(e.target.value, null); });
  $("new").addEventListener("click", () => { closeDrawer(); newProject(); });
  $("drawer-close").addEventListener("click", closeDrawer);
  $("drawer").addEventListener("close", () => closeMenu(false));
  $("drawer").addEventListener("click", (e) => {  // the backdrop
    if (e.target === e.currentTarget && e.clientX > e.currentTarget.getBoundingClientRect().right) closeDrawer();
  });
  for (const [button, view] of [["sb-ai", "settings"], ["dr-ai", "settings"], ["sb-sync", "sources"], ["dr-sync", "sources"]]) {
    $(button).addEventListener("click", () => { closeDrawer(); go(view); });
  }
  $("sb-run").addEventListener("click", (e) => runningMenu(e.currentTarget));
  $("tabs").addEventListener("click", (e) => {
    const link = e.target.closest("a");
    if (link && link.getAttribute("href") === location.hash) { e.preventDefault(); route(); }
  });
  splitter($("split"), {
    reset: () => 280,
    read: () => $("panel").getBoundingClientRect().width,
    commit: (width) => setPref("panelW", width),
  });
  document.addEventListener("keydown", (e) => {
    // `code`, not `key`: the shortcut also works while a Korean keyboard is on.
    if (e.code !== "KeyB" || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || $("dlg").open) return;
    if (state.mode === "desktop" && state.view !== "ask") return;
    e.preventDefault();
    togglePanel();
  });
  document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
  wide.addEventListener("change", reshape);
  darkSystem.addEventListener("change", applyTheme);
  matchMedia("(min-width: 1280px)").addEventListener("change", paintShell);
  addEventListener("hashchange", () => { if (!location.hash.startsWith("#/")) return; route().catch(fail); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || state.ended) return;
    arrived = false;
    paintTitle();
    refresh();
    schedule();
  });
  channel?.addEventListener("message", (e) => { if (e.data?.project === state.id) refresh(); });
}

async function start() {
  setApp(app);
  for (const module of [...Object.values(modules), explorer]) module.init(app);
  resetProject();
  applyMode();
  applyTheme();
  wire();
  placeExplorer();
  try {
    await loadStatus();
    await route();
  } catch (error) {
    fail(error);
  }
}

start();
