// State, requests, routing, polling and the shell around the views.
import { h, icon, fill, btn, busy, callout, errorCallout, skeleton, copyText, openDialog, confirmDialog, toast, when,
  setApp, openMenu, closeMenu, splitter, summary } from "./ui.js";
import { setColouring } from "./code.js";
import * as keywords from "./keywords.js";
import * as explorer from "./explorer.js";
import * as ask from "./ask.js";
import * as dock from "./dock.js";
import * as wikisend from "./wikisend.js";
import { noteReader } from "./noteview.js";
import * as sources from "./sources.js";
import * as review from "./review.js";
import * as sql from "./sql.js";
import * as settings from "./settings.js";
import * as tabs from "./tabs.js";
import * as files from "./files.js";
import * as diff from "./diff.js";
import * as wiki from "./wiki.js";
import * as evals from "./evals.js";
import * as storage from "./data.js";
import * as dash from "./dashtree.js";
import * as agent from "./agent.js";
import * as calendar from "./calendar.js";
import { stickies } from "./stickies.js";
import * as stats from "./stats.js";
import * as hub from "./hub.js";
import { folderOf, nameProblem, normalizeName, shownName } from "./projname.js";
import * as jobs from "./jobs.js";
import { initJobs, marks as aiMarks, onJobs, refreshJobs } from "./aijobs.js";
import * as uiprefs from "./uiprefs.js";
import * as account from "./account.js";
import * as picker from "./picker.js";
import * as width from "./width.js";
import * as keyscroll from "./keyscroll.js";
import * as semantic from "./semanticstatus.js";
import * as eta from "./progressbar.js";
import * as busymodel from "./busymodel.js";
import * as bz from "./busy.js";
import { quickJump } from "./quickjump.js";
import { createListing } from "./treestore.js";
import * as syncwork from "./syncwork.js";
import { WORDS as SYNC_WORDS, appliesToast, retryDecision, statusLine as pendingLine } from "./syncworkmodel.js";

const MODE_KEY = "askdb.mode";
const THEME_KEY = "askdb.theme";
const UI_KEY = "askdb.ui";
const UI_LIMIT = 8192;  // bytes of the UI_KEY item
const PER_PROJECT = new Set(["treefold", "dock", "sort", "wikiOpen", "wikiSort", "expanded", "last", "tabs", "dashLast"]);  // in this order dropped when over the limit
const VIEWS = { ask: "대화", dash: "대시보드", sources: "자료", review: "기준", sql: "SQL", settings: "설정",
  files: "파일", diff: "비교", agent: "에이전트", hub: "중계 서버", stats: "통계", calendar: "달력", stickies: "포스트잇", wiki: "위키", evals: "답변 평가" };
const panels = {
  init: initPanels,
  reset() { dock.reset(); },
  advanced: ask.advanced, enter: dock.enter, leave: dock.leave, paint: dock.paint,
};
const modules = { ask: panels, dash, sources, review, sql, settings, files, diff, agent, hub, stats, calendar, stickies, wiki, evals };
// The menu item a view belongs to (design nav sidebar §2.1).
const SECTION = { ask: "ask", dash: "dash", sources: "sources", files: "sources", diff: "sources", agent: "agent", hub: "hub", stats: "stats", calendar: "calendar", stickies: "stickies", wiki: "wiki",
  settings: "settings", review: "settings", evals: "settings", sql: "settings" };
const LIST_VIEWS = new Set(["sql", "diff"]);  // tool views: below 1280 the sidebar is a rail here (design 3.1)
const SIDE_MIN = 216, SIDE_MAX = 400;  // the sidebar's width, as dragged
// Parts of phases still to come stay hidden until the task that needs one switches it on here.
const FEATURES = { wiki: true, evals: true, attach: true, panel: true, auto: true, backup: true, show: true, cite: true };
const TAB_LIMIT = 20;
const TABS_FULL = "탭을 20개까지 열 수 있습니다. 하나를 닫고 다시 여세요.";
const CONTINUES = "답변은 계속됩니다. 대화 목록에서 다시 열 수 있습니다.";
const CID = /^(c[0-9a-f]{10}|new)$/;
const LOST = "서버와 연결이 끊겼습니다. 터미널에서 askdb web 이 실행 중인지 확인하세요.";
const BLOCKED = "브라우저가 새 창을 막았습니다. 주소창의 팝업 허용을 켜거나 탭을 복제하세요.";

const $ = (id) => document.getElementById(id);
const rootElement = document.documentElement;
const wide = matchMedia("(min-width: 1024px)");
const desktopFits = matchMedia("(min-width: 900px)");
const shortSide = matchMedia("(max-height: 600px)");  // the menu of the sidebar is a row of icons (fit.css)
const darkSystem = matchMedia("(prefers-color-scheme: dark)");
const banner = $("banner");  // kept: it moves into the view that is open

const state = { status: null, id: null, view: null, mode: "app", lost: false, ended: false, error: null, turn: 0,
  chats: null, hub: false, route: null, tabs: new Map(), compare: { a: null, b: null } };
// A slot holds what one shown conversation needs: `cid`, `chat`, `deleted`, `scrollTo`, `newParent` of `state` are the
// front slot's (so a plain window has one slot and everything reads as before); `asked` and `loading` order its loads.
const newSlot = () => ({ cid: null, chat: null, deleted: false, scrollTo: null, newParent: null, asked: 0, loading: 0 });
let frontSlot = newSlot();
const chatSlots = new Set();  // the dock's reusable panes, including those hidden by a note or a narrow window
for (const key of ["cid", "chat", "deleted", "scrollTo", "newParent"]) {
  Object.defineProperty(state, key, { get: () => frontSlot[key], set: (value) => { frontSlot[key] = value; },
    enumerable: true, configurable: true });
}
const unread = new Set();  // answered while not open in this window
let arrived = false;  // the open conversation was answered while the window was hidden
const badges = {};  // view -> count a view asked its nav item to show (`app.setBadge`)
let mutating = 0;  // own changes in flight: a conversation that goes then was not deleted elsewhere

function resetProject() {
  panelLinks = "";
  Object.assign(state, {
    project: null, review: null, reviewError: null, rules: [],
    chats: null, cid: null, chat: null, deleted: false, scrollTo: null, newParent: null,
    meta: { stamp: null, tables: [], counts: null },
    justSynced: false, error: null, route: null, tabs: new Map(), compare: { a: null, b: null },
  });
  held = [];
  used.clear();
  unread.clear();
  arrived = false;
  for (const view of Object.keys(badges)) delete badges[view];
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

// The 파워포인트로 내려받기 dialog's choices (slides.js), as slides.OPTION_DEFAULTS on the server: one set for
// every project. A stored value that is not one of these takes its default.
const SLIDES_DEFAULTS = { template: "light", density: "normal", rows: 12, code: true, notes: true, cover: true, marks: true };

function slidesOptions(value) {
  const given = isMap(value) ? value : {};
  const out = { ...SLIDES_DEFAULTS };
  if (["light", "dark"].includes(given.template)) out.template = given.template;
  if (["brief", "normal", "detailed"].includes(given.density)) out.density = given.density;
  if (Number.isInteger(given.rows)) out.rows = Math.min(20, Math.max(6, given.rows));
  for (const key of ["code", "notes", "cover", "marks"]) {
    if (typeof given[key] === "boolean") out[key] = given[key];
  }
  return out;
}

function pref(name) {
  let value = readPrefs()[name];
  if (PER_PROJECT.has(name)) value = isMap(value) && Object.hasOwn(value, state.id) ? value[state.id] : undefined;
  if (name === "panelW") return Number.isFinite(value) ? Math.min(SIDE_MAX, Math.max(SIDE_MIN, Math.round(value))) : null;
  if (name === "menuPos") return value === "side" ? "side" : "bar";
  if (name === "sideW") return isMap(value) ? value : {};
  if (name === "srcW") return Number.isFinite(value) ? Math.min(720, Math.max(360, Math.round(value))) : null;  // files.js
  if (name === "collapsed") return value === true;
  if (name === "diffMode") return value === "unified" ? "unified" : "split";  // diff.js
  if (name === "advanced") return value !== false;  // 고급 기능 표시 is on unless it was switched off
  if (name === "syntax") return value !== false;  // 코드 문법 색 is on unless it was switched off
  if (name === "kinds") return value !== false;  // 이름 색 구분 (treekinds.css) is on unless it was switched off
  if (name === "kindIcons") return value === "bold" ? "bold" : "normal";  // 아이콘 크기/굵기
  if (name === "density") return value === "compact" ? "compact" : "standard";
  if (name === "keywords") return keywords.normalize(value);  // 중요 키워드 색 강조 (keywords.js)
  if (name === "sort") return isMap(value) ? value : {};  // explorer.js: folder id (or "") -> "name" | "manual"
  if (name === "treefold") return isMap(value) ? value : {};  // treefold.js: tree name -> its closed folders
  if (name === "expanded") return Array.isArray(value) ? value.filter((id) => typeof id === "string") : [];
  if (name === "last") return typeof value === "string" ? value : null;
  if (name === "tabs") {
    const ids = Array.isArray(value) ? value.filter((id) => typeof id === "string" && CID.test(id)) : [];
    return [...new Set(ids)].slice(0, TAB_LIMIT);
  }
  if (name === "slidesOptions") return slidesOptions(value);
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
    // Storage is unavailable or full: the server's copy (ui.json) still keeps it.
  }
  uiprefs.changed(allPrefs);
}

// Everything the page keeps, as the server stores it (ui.json in the account folder; askdb/account.py).
const allPrefs = () => ({ [MODE_KEY]: mode, [THEME_KEY]: theme, [UI_KEY]: readPrefs() });

// The server's preferences, read once at start, become the page's: the browser's cache was written
// by `uiprefs.sync`, and `remembered` holds them where the browser keeps nothing.
function takePrefs(prefs) {
  if (!isMap(prefs)) return;
  remembered = isMap(prefs[UI_KEY]) ? prefs[UI_KEY] : {};
  mode = prefs[MODE_KEY] === "app" || prefs[MODE_KEY] === "desktop" ? prefs[MODE_KEY] : null;
  theme = prefs[THEME_KEY] === "light" || prefs[THEME_KEY] === "dark" ? prefs[THEME_KEY] : null;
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
    const folds = all.treefold?.[state.id];
    if (isMap(folds) && Object.keys(folds).length) { delete all.treefold[state.id][Object.keys(folds)[0]]; continue; }
    const open = all.expanded?.[state.id];
    if (!open?.length) return {};  // something else is in there: start over
    all.expanded[state.id] = open.slice(Math.ceil(open.length / 2));
  }
  return all;
}

// 고급 기능 표시 (design nav sidebar §2.14): off, SQL and 답변 평가 are not drawn. It hides, it does not protect; the
// server edition is to answer this from the account's role.
const advanced = () => pref("advanced");
// The address of a copy, a download or a slide deck: without the answer's SQL while it is off.
const sqlFree = (url) => (advanced() ? url : `${url}${url.includes("?") ? "&" : "?"}sql=0`);
let advancedDrawn = true;
const ADVANCED_VIEWS = ["sql", "evals"];
const stowed = new Map();  // view -> its section's content, held out of the page while 고급 기능 표시 is off

// The SQL screen and 답변 평가 keep what was typed and run there, but while the switch is off it is not in the page:
// their sections' content is held here and put back when it is on again.
function stowAdvanced() {
  for (const view of ADVANCED_VIEWS) {
    const section = $(`v-${view}`);
    if (!advanced() && !stowed.has(view)) {
      const held = document.createDocumentFragment();
      held.append(...section.childNodes);
      stowed.set(view, held);
    } else if (advanced() && stowed.has(view)) {
      section.append(stowed.get(view));
      stowed.delete(view);
    }
  }
}

// The switch moved (here or in another window): what was drawn with or without SQL is drawn again.
function applyAdvanced() {
  if (advanced() === advancedDrawn) return;
  advancedDrawn = advanced();
  stowAdvanced();
  closeMenu(false);
  for (const module of Object.values(modules)) module.advanced?.();
  if (!advancedDrawn && ADVANCED_VIEWS.includes(state.view)) route().catch(fail);
  else render();
}

// --- requests -----------------------------------------------------------------------------------

let appliedAt = 0;  // when the last "다음 동기화에 반영됩니다" toast was shown
// `keepalive`: the browser finishes the request even if the page goes away (small bodies only).
async function api(path, method = "GET", body, { keepalive = false, signal, attempt = 0 } = {}) {
  const options = { method, keepalive, signal };
  if (method !== "GET") {
    const raw = body instanceof Blob;  // a picture for the wiki: the bytes as they are, as octet-stream exactly
    const form = body instanceof FormData;  // a file with fields: the browser writes the type and its boundary
    if (!form) options.headers = { "Content-Type": raw ? "application/octet-stream" : "application/json" };
    options.body = raw || form ? body : JSON.stringify(body || {});
  }
  let response;
  try {
    // the browser holds little in such requests at once: one over that goes the usual way
    response = await fetch(path, options).catch((error) => (keepalive ? fetch(path, { ...options, keepalive: false }) : Promise.reject(error)));
  } catch (error) {
    if (signal?.aborted) throw error;
    setLost(true);
    throw new Error(LOST);
  }
  setLost(false);
  const reply = await response.json().catch(() => ({}));
  if (signal?.aborted) throw signal.reason || new Error(LOST);
  if (response.status === 401 && reply.code !== "hub_locked" && reply.code !== "bad_password") endSession();
  if (response.status === 503 && (reply.code === "no_workspace" || reply.code === "restarting" || reply.code === "moving")) {
    clearTimeout(timer);  // the screen is replaced (setup) or waits for the new boot: nothing polls meanwhile
    storage.unavailable(reply.code, state.status?.data?.boot);
  }
  if (!response.ok) {
    // A read held for the swap to new data timed out: asked for once more after the wait the server named.
    const wait = retryDecision(response.status, reply.code, response.headers.get("Retry-After"), attempt);
    if (wait !== null) {
      await new Promise((resolve) => setTimeout(resolve, wait));
      return api(path, method, body, { keepalive, signal, attempt: attempt + 1 });
    }
    throw Object.assign(new Error(reply.error || `HTTP ${response.status}`),
      { status: response.status, code: reply.code, snippet: reply.snippet, refusal: reply.refusal, wait: reply.wait, reply });
  }
  if (method !== "GET" && appliesToast(reply, appliedAt, Date.now())) {
    appliedAt = Date.now();
    toast(SYNC_WORDS.applied);
  }
  return reply;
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

// A truncated 200 response falls back to {} in api(). Never replace a complete snapshot
// with it: the poll must still know a sync is running and be able to recover on its next pass.
function checkSnapshot(part, valid) {
  if (!valid) throw Object.assign(new Error(`${part} 상태를 모두 받지 못했습니다.`), { snapshot: part });
  if (failure?.snapshot === part) fail(null);
}

async function loadProject() {
  const turn = state.turn;
  const data = await api(base());
  if (turn !== state.turn) return;
  checkSnapshot("프로젝트", data?.id === state.id && Array.isArray(data.sources) && data.warehouse
    && Object.hasOwn(data, "busy") && Array.isArray(data.sync?.events) && data.sync.running === (data.busy === "sync"));
  state.project = data;
}

async function loadStatus() {
  const data = await api("/api/status");
  checkSnapshot("서버", Array.isArray(data?.projects));
  state.status = data;
}

// The 중계 서버 menu item follows the mode; another PC is refused the route and never sees it.
function setHub(on) {
  if (state.hub === !!on) return;
  state.hub = !!on;
  paintShell();
  if (!state.hub && state.view === "hub") go("settings");
}
const loadHub = async () => {
  try { setHub((await api("/api/hub/mode")).on); } catch { setHub(false); }
};

const query = async (text) => (await api(`${base()}/sql`, "POST", { sql: text }));
const records = (result) => result.rows.map((row) => Object.fromEntries(result.columns.map((c, i) => [c, row[i]])));

// Table names, descriptions and counts, shared by the views; reread after each sync.
async function loadMeta() {
  const warehouse = state.project?.warehouse;
  const turn = state.turn;
  if (!warehouse?.exists) { state.meta = { stamp: null, tables: [], counts: null }; knownNames(); return; }
  const [tables, counts] = await Promise.all([
    query("SELECT table_name, description, grain, row_count, status, source FROM agents.tables ORDER BY 1").then(records, () => []),
    query("SELECT (SELECT count(*) FROM agents.tables) AS tables, (SELECT count(*) FROM docs.files) AS docs, "
      + "(SELECT count(*) FROM agents.skipped) AS skipped").then((r) => records(r)[0], () => null),
  ]);
  if (turn !== state.turn) return;
  state.meta = { stamp: warehouse.synced_at, tables, counts };
  knownNames();
}

// The warehouse names the keyword marks know (keywords.js setNames): the tables already read above, each also
// without its schema and source prefix. Columns are not fetched for this: only what the app already holds.
function knownNames() {
  const names = new Set();
  for (const { table_name: name } of state.meta.tables) {
    if (typeof name !== "string") continue;
    names.add(name);
    const bare = name.split(".").pop();
    names.add(bare);
    names.add(bare.split("__").pop());
  }
  keywords.setNames([...names]);
}

async function loadReview() {
  const turn = state.turn;
  try {
    const data = await api(`${base()}/review`);
    if (turn !== state.turn) return;
    checkSnapshot("기준", Array.isArray(data?.problems) && Array.isArray(data.metrics) && Array.isArray(data.joins)
      && Array.isArray(data.skipped?.rows));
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

const chatList = createListing();  // order of the tree requests: an older reply, or one from before a change, never wins
const hiding = new Set();  // conversations and folders being deleted here: out of the tree until the server has said

const nodeOf = (cid) => state.chats?.nodes.find((n) => n.id === cid);
const busyChat = (cid) => state.chats?.running.find((r) => r.chat === cid);
const researchOf = (cid) => (state.chats?.research || []).filter((r) => r.chat === cid);
// What the side tree and the tabs mark for one conversation (busymodel.js): running, waiting, failed, stopped.
const busyOf = (cid) => busymodel.chatMark(nodeOf(cid), busyChat(cid) || null, researchOf(cid), Date.now());
// A research that asks the person something: key -> "waiting" (one polite line when it starts to ask).
const asking = (research) => new Map((research || []).map((r) => [r.chat,
  r.status === "clarifying" || r.status === "waiting_plan" ? "waiting" : "idle"]));
let askedBefore = null;
const isOpen = (cid) => state.view === "ask" && app.slots().some((slot) => slot.cid === cid);

async function loadChats() {
  if (!state.id) return;
  const turn = state.turn, ticket = chatList.ask(), rev = state.chats?.rev;
  const data = await api(`${base()}/chats${rev === undefined ? "" : `?rev=${rev}`}`);
  if (turn !== state.turn || !chatList.accept(ticket)) return;
  checkSnapshot("대화", Array.isArray(data?.running) && (Array.isArray(data.nodes)
    || (data.nodes === null && rev !== undefined && data.rev === rev)));

  const before = state.chats;
  const next = { rev: data.rev, nodes: data.nodes || before?.nodes || [], running: data.running,
    busy: data.busy, max_asks: data.max_asks, research: data.research || [],
    default_mode: data.default_mode === "plain" ? "plain" : "data" };  // the mode a new conversation starts in
  const same = before && JSON.stringify([before.rev, before.running, before.busy, before.research])
    === JSON.stringify([next.rev, next.running, next.busy, next.research]);
  state.chats = next;
  if (!before) askedBefore = null;  // the first reading of a project says nothing
  const askedNow = asking(next.research);
  for (const { key } of busymodel.transitions(askedBefore, askedNow)) {
    const node = next.nodes.find((n) => n.id === key);
    const research = next.research.find((r) => r.chat === key);
    if (node && !(isOpen(key) && !document.hidden)) {
      toast(`‘${node.title}’ ${research?.status === "clarifying" ? "조사: 범위를 정해 주세요" : "조사: 계획을 확인해 주세요"}`);
    }
  }
  askedBefore = askedNow;

  let gone = [];  // the slots whose conversation left the tree
  const strip = readTabs();  // as it was before conversations that are gone leave it
  if (!before) writeTabs(strip.filter(listed));  // dropped at load
  if (before && !same) {
    const counts = new Map(before.nodes.map((n) => [n.id, n.count]));
    const ids = new Set(next.nodes.map((n) => n.id));
    for (const node of next.nodes) {
      if (node.type !== "chat" || !(node.count > (counts.get(node.id) ?? 0))) continue;
      if (!isOpen(node.id)) unread.add(node.id);
      else if (document.hidden) arrived = true;
    }
    for (const id of unread) if (!ids.has(id)) unread.delete(id);
    gone = app.slots().filter((slot) => counts.has(slot.cid) && !ids.has(slot.cid));
    const removed = [...counts.keys()].filter((id) => !ids.has(id));
    if (removed.length) {
      removed.forEach(forget);
      writeTabs(readTabs().filter((id) => !removed.includes(id)));
    }
  }
  for (const slot of gone) lostChat(slot, strip);
  for (const slot of app.slots()) if (!gone.includes(slot)) await syncChat(slot);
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

// Brings the conversation of a slot (default: the front one) up to date with what the tree says about it.
async function syncChat(slot = frontSlot) {
  const cid = slot.cid;
  if (!cid || cid === "new" || slot.deleted) return;
  const invalidated = state.tabs.get(cid)?.relatedSkip;
  if (!slot.chat || invalidated != null) {
    // A picture edit may have succeeded while its follow-up read failed. Retry on the next poll.
    if (!slot.loading) await loadChat(slot, invalidated ?? 0);
    return;
  }
  const node = nodeOf(cid), running = busyChat(cid), held = slot.chat.node;
  if ((node && (node.updated_at !== held.updated_at || node.count !== held.count)) || !!slot.chat.running !== !!running) {
    await loadChat(slot);
    return;
  }
  if (node) slot.chat.node = node;
  if (running) slot.chat.running = running;
}

async function loadChat(slot = frontSlot, skip = 0) {
  const turn = state.turn, cid = slot.cid;
  if (!cid || cid === "new") {
    slot.chat = null;
    paintAsk(slot);
    return;
  }
  const order = ++slot.asked;
  const stale = () => turn !== state.turn || cid !== slot.cid || order !== slot.asked;
  // A cached tab invalidated by a picture change should reopen on its previous page.
  if (arguments.length < 2 && !slot.chat) skip = state.tabs.get(cid)?.relatedSkip || 0;
  let data;
  slot.loading = 1;
  slot.pageSkip = skip;
  const path = `${base()}/chats/${encodeURIComponent(cid)}`;
  const focus = slot.scrollTo ? `&focus=${encodeURIComponent(slot.scrollTo)}` : "";
  try {
    data = await api(`${path}?skip=${skip}${focus}`);
  } catch (error) {
    if (stale()) return;
    if (error.status !== 404) throw error;
    const listed = !!nodeOf(cid);
    lostChat(slot);
    if (listed) loadChats().catch(() => {});  // the tree still lists it: it was deleted elsewhere, the tree follows
    return;
  } finally {
    if (slot.asked === order) slot.loading = 0;  // an older request cannot end a newer one
  }
  if (stale()) return;
  if (data.context === null && slot.chat?.node.id === cid && slot.chat.node.count === data.node.count
      && slot.chat.node.updated_at === data.node.updated_at && slot.chat.context && skip) {
    data.context = slot.chat.context;
  }
  slot.chat = data;
  slot.deleted = false;
  const tab = cacheOf(cid);
  tab.chat = data;
  delete tab.relatedSkip;
  paintAsk(slot);
  if (data.context === null) {
    api(`${path}?usage=1`).then(({ context }) => {
      if (stale() || slot.chat !== data) return;
      data.context = context;
      paintAsk(slot);
    }).catch(() => {});  // optional estimate. Keep the conversation readable on failure.
  }
  paintShell();
  schedule();
}

// Changes to a picture do not alter the chat's date or count, so normal tree polling misses them.
function pageSkip(chat) {
  return chat?.newer == null ? 0 : Math.max(0, chat.node.count - chat.start - chat.entries.length);
}

async function reloadRelated(cid, scope) {
  if (state.ended || !state.id || !["source", "output"].includes(scope)) return;
  const affected = id => id && id !== "new" && (scope === "source" || id === cid);
  for (const [id, tab] of state.tabs) {
    if (!affected(id) || !tab.chat) continue;
    tab.relatedSkip = pageSkip(tab.chat);
    tab.chat = null;  // leave the draft, attachments and saved scroll position alone
  }
  const targets = [...chatSlots].filter(slot => affected(slot.cid) && !slot.deleted);
  await Promise.all(targets.map(slot => {
    const skip = slot.loading ? slot.pageSkip : pageSkip(slot.chat);
    return loadChat(slot, skip);
  }));
}

async function refreshRelated(cid, scope, project = state.id) {
  if (!project) return;
  channel?.postMessage({ project, related: { cid, scope } });
  if (project === state.id) await reloadRelated(cid, scope);
}

// The conversation of a slot no longer exists.
function lostChat(slot = frontSlot, strip = readTabs()) {
  const cid = slot.cid;
  if (mutating) {  // removed from this window: move on without a word
    const next = neighbour(strip, cid, readTabs().filter((id) => id !== cid)) || pickChat(cid);
    if (state.view !== "ask") {
      slot.cid = slot.chat = null;
      return;
    }
    if (slot === frontSlot) history.replaceState(null, "", hashOf(state.id, "ask", next));
    writeTabs(readTabs().filter((id) => id !== cid));
    ensureTab(next);
    selectChat(next, slot);
    if (slot === frontSlot) {
      render();
      ask.enter?.();
    }
    loadChat(slot).catch(fail);
    return;
  }
  slot.deleted = true;
  slot.chat = null;
  paintAsk(slot);
  paintShell();
}

// The conversation `#/p/ask` stands for: the last one opened here, else the newest, else a new one.
function pickChat(except) {
  const chats = (state.chats?.nodes || []).filter((n) => n.type === "chat" && n.id !== except);
  const last = pref("last");
  if (chats.some((n) => n.id === last)) return last;
  return chats.reduce((best, n) => (!best || n.updated_at > best.updated_at ? n : best), null)?.id || "new";
}

// What this window last showed of a tab, while it still says what the tree says. A conversation
// with newer entries is loaded afresh, so that the thread opens at the newest answer.
function cached(cid, slot = frontSlot) {
  const chat = state.tabs.get(cid)?.chat, node = nodeOf(cid);
  if (!chat || !node || chat.node.count !== node.count || chat.node.updated_at !== node.updated_at) return null;
  if (slot.scrollTo && !chat.entries.some((entry) => entry.id === slot.scrollTo)) return null;
  return { ...chat, node, running: busyChat(cid) || null };
}

function selectChat(cid, slot = frontSlot) {
  slot.cid = cid;
  slot.chat = cached(cid, slot);
  slot.deleted = false;
  arrived = false;
  if (cid === "new") {
    slot.newParent = state.tabs.get("new")?.parent ?? null;
    return;
  }
  slot.newParent = null;
  unread.delete(cid);
  if (slot === frontSlot) setPref("last", cid);
}

function openChat(cid, { entry } = {}) {
  state.scrollTo = entry ?? null;
  closeDrawer();
  go("ask", state.id, cid);
}

function newChat(parent = null) {
  cacheOf("new").parent = parent;
  state.newParent = parent;
  closeDrawer();
  go("ask", state.id, "new");
}

function chatCreated(cid, slot = frontSlot) {
  const entry = state.tabs.get("new"), strip = readTabs();
  if (entry) {  // "새 대화" becomes the conversation's tab, where it stands
    state.tabs.delete("new");
    state.tabs.set(cid, entry);
  }
  dock.replace("new", cid);
  if (strip.includes("new")) {
    used.set(cid, ++uses);
    writeTabs(strip.filter((id) => id !== cid).map((id) => (id === "new" ? cid : id)));
  } else {
    ensureTab(cid);
  }
  if (slot === frontSlot) history.replaceState(null, "", hashOf(state.id, "ask", cid));
  selectChat(cid, slot);
  paintChats();
}

const channel = "BroadcastChannel" in window ? new BroadcastChannel("askdb") : null;

// One change of the tree. `removing`: ids that leave the tree at once (a delete); they come back if the change fails.
// The tree is read again whether the change worked or not (a partial failure, or a reply lost on the way, is reconciled
// with what the server has), and other windows are told.
async function mutateChats(fn, { removing = [] } = {}) {
  const project = state.id;
  mutating += 1;
  for (const id of removing) hiding.add(id);
  if (removing.length) paintChats();
  try {
    return await chatList.change({ run: fn });
  } finally {
    channel?.postMessage({ project });
    if (project === state.id) await loadChats().catch(() => {});
    for (const id of removing) hiding.delete(id);
    mutating -= 1;
    if (removing.length) paintChats();
  }
}

// A tree of another kind (wiki, dash) changed here: other windows read it again.
const treeChanged = (kind) => channel?.postMessage({ project: state.id, tree: kind });
function reloadTree(kind) {
  if (kind === "wiki") wiki.reloadList();
  else if (kind === "dash") dash.refresh?.();
  else refresh();
}

function openWindow(cid) {
  const url = location.pathname + hashOf(state.id, "ask", cid);
  if (!window.open(url, "_blank", "popup,width=1180,height=820")) toast(BLOCKED);
}

// A new tab opened by the person's own press and given its address later (iPad Safari opens none after a wait).
// Returns `(url) => void`, or null when the browser refused.
function openLater(waiting) {
  const opened = window.open("", "_blank");
  if (!opened) { toast(BLOCKED); return null; }
  opened.opener = null;
  opened.document.title = "askdb";
  opened.document.body.textContent = waiting;
  return (url) => opened.location.replace(url);
}

// An address from an answer: shown in full, opened only on a second, deliberate click.
function openExternal(url, { direct = false } = {}) {
  let address;
  try {
    address = new URL(url);
  } catch {
    return;
  }
  if (!["http:", "https:", "mailto:"].includes(address.protocol)) return;
  if (direct) {  // the caller knows the address (design 0.7b §3.2): one click opens it
    window.open(url, "_blank", "noopener,noreferrer");
    return;
  }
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

const exportUrl = (cid) => sqlFree(`${base()}/chats/${encodeURIComponent(cid)}/export.md`);
const excelUrl = (cid) => sqlFree(`${base()}/chats/${encodeURIComponent(cid)}/export.xlsx`);
const hasExcel = () => state.status?.xlsx === true;  // the server can make .xlsx files

// A new conversation with its composer filled ("이 파일로 질문", "이 diff 설명 요청"). `extra` goes
// into the tab's cache beside the draft.
function askNew(draft, extra = {}) {
  Object.assign(cacheOf("new"), extra, { draft });
  newChat(null);
}

// --- tabs ---------------------------------------------------------------------------------------

// The open set is a preference shared by every window; the active tab of a window is its address.
let held = [];          // the strip as this window last saw it
let uses = 0;
const used = new Map();  // cid -> when it was last active in this window
const marking = new Set();

const readTabs = () => pref("tabs");
const listed = (cid) => cid === "new" || !state.chats || !!nodeOf(cid);

function cacheOf(cid) {
  if (!state.tabs.has(cid)) state.tabs.set(cid, { chat: null, draft: "", tray: [] });
  return state.tabs.get(cid);
}

function forget(cid) {
  state.tabs.delete(cid);
  used.delete(cid);
}

function writeTabs(list) {
  const before = readTabs();
  held = list;
  if (before.join() === list.join()) return;
  setPref("tabs", list);
  dock.syncTabs(list);
  channel?.postMessage({ project: state.id, tabs: true });
  paintShell();
}

// §1.2, from a node of the tree and its running item only.
function tabState(node, running, now) {
  const found = { state: "idle", title: node?.title || running?.question || "대화", ahead: null, elapsed: null,
    estimate: null };
  if (running?.phase === "queued") return { ...found, state: "queued", ahead: running.ahead || 0 };
  if (running) {
    const since = running.started_at ? (now - Date.parse(running.started_at)) / 1000 : 0;
    return { ...found, state: "answering", elapsed: Math.max(0, Math.floor(since) || 0),
      estimate: running.estimate || null };
  }
  if (isUnseen(node)) found.state = node.last === "error" ? "failed" : node.last === "stopped" ? "stopped" : "done";
  return found;
}

const stateOf = (cid) => (cid === "new" ? { ...tabState(null, null, 0), title: "새 대화" }
  : tabState(nodeOf(cid), busyChat(cid), Date.now()));

// An answer or a failure this browser has not shown yet (the server keeps `seen` and `last`).
const isUnseen = (node) => !!node && node.type === "chat" && node.count > (node.seen ?? node.count)
  && (node.last === "ok" || node.last === "error" || node.last === "stopped");

async function markSeen(cid, count) {
  const node = nodeOf(cid), project = state.id;
  if (!node || !(Math.min(count, node.count) > (node.seen ?? node.count))) return;
  const key = `${project} ${cid} ${count}`;
  if (marking.has(key)) return;
  marking.add(key);
  try {
    await api(`${base(project)}/chats/${encodeURIComponent(cid)}/seen`, "POST", { count });
    channel?.postMessage({ project });
    await loadChats();
  } catch {
    // The mark stays; the next look tries again. A lost connection has its own banner.
  } finally {
    marking.delete(key);
  }
}

// Puts the conversation on the strip. False: the strip is full of tabs that must stay.
function ensureTab(cid) {
  let list = readTabs();
  if (!list.includes(cid)) {
    if (!listed(cid)) return true;  // gone: the view says so, no tab is made for it
    if (list.length >= TAB_LIMIT) {
      const idle = list.filter((id) => stateOf(id).state === "idle");
      if (!idle.length) {
        toast(TABS_FULL);
        return false;
      }
      const oldest = idle.reduce((a, b) => ((used.get(b) || 0) < (used.get(a) || 0) ? b : a));
      forget(oldest);
      list = list.filter((id) => id !== oldest);
    }
    list = [...list, cid];
  }
  used.set(cid, ++uses);
  writeTabs(list);
  return true;
}

// The tab to go to when `cid` leaves: the right neighbour of `before`, else the left one.
function neighbour(before, cid, remaining) {
  const at = before.indexOf(cid);
  if (at < 0) return null;
  const open = (id) => remaining.includes(id) && listed(id);
  return before.slice(at + 1).find(open) || before.slice(0, at).reverse().find(open) || null;
}

// The active tab left the strip: this window goes elsewhere.
function moveTo(cid) {
  if (state.view === "ask") {
    history.replaceState(null, "", hashOf(state.id, "ask", cid));
    route().catch(fail);
  } else {  // not on screen: loaded when the view is opened again
    state.cid = cid;
    state.chat = null;
    state.deleted = false;
    paintShell();
    explorer.paint();
  }
}

function closeTab(cid) {
  const list = readTabs();
  if (!list.includes(cid)) return;
  const rest = list.filter((id) => id !== cid);
  const next = neighbour(list, cid, rest) || "new";
  forget(cid);
  writeTabs(rest);
  if (busyChat(cid)) toast(CONTINUES);
  if (state.cid === cid) moveTo(next);
}

function moveTab(cid, index) {
  const list = readTabs();
  if (!list.includes(cid)) return;
  const rest = list.filter((id) => id !== cid);
  const before = rest.filter(listed)[Math.max(0, index)];  // `index` counts in list()
  rest.splice(before ? rest.indexOf(before) : rest.length, 0, cid);
  writeTabs(rest);
}

// Another window changed the set.
async function tabsElsewhere() {
  if (state.ended || !state.id || !state.chats) return;
  const before = held, now = readTabs(), turn = state.turn;
  if (before.join() === now.join()) return;
  held = now;
  dock.syncTabs(now);
  for (const id of before) if (!now.includes(id)) forget(id);
  paintShell();
  const cid = state.cid;
  const closed = !!cid && before.includes(cid) && !now.includes(cid);
  if (!closed && now.every(listed)) return;
  await loadChats().catch(() => {});
  // A conversation deleted there, not closed, says so itself.
  if (closed && turn === state.turn && state.cid === cid && !state.deleted && !readTabs().includes(cid)) {
    moveTo(neighbour(before, cid, readTabs()) || "new");
  }
}

const tabApi = {
  limit: TAB_LIMIT,
  list: () => readTabs().filter(listed),
  open: (cid, options) => openChat(cid, options),
  close: closeTab,
  move: moveTab,
  stateOf,
  cache: cacheOf,
};

// Alt+1…8 the nth tab, Alt+9 the last, Alt+, Alt+. the one before and after, Alt+N new, Alt+W close.
// `code`, not `key`: also with a Korean keyboard, and with Option on a Mac.
function tabKey(e) {
  if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const digit = /^Digit([1-9])$/.exec(e.code)?.[1];
  if (!digit && !["Comma", "Period", "KeyN", "KeyW"].includes(e.code)) return;
  if (state.ended || !state.id || !state.project || $("dlg").open) return;
  e.preventDefault();
  if (e.repeat && e.code === "KeyW") return;  // a held key does not close the whole strip
  closeMenu(false);
  const list = tabApi.list(), at = list.indexOf(state.cid);
  if (e.code === "KeyN") newChat(null);
  else if (e.code === "KeyW") closeTab(state.cid);
  else if (list.length) {
    const step = e.code === "Period" ? at + 1 : at < 0 ? list.length - 1 : at - 1;
    const target = digit ? list[digit === "9" ? list.length - 1 : digit - 1] : list[(step + list.length) % list.length];
    if (target) openChat(target);
  }
}

// --- banner -------------------------------------------------------------------------------------

let failure = null;
let legacy = null;  // settings or projects an earlier askdb left elsewhere (/api/data/legacy), offered until chosen

async function lookForLegacy() {
  try {
    legacy = await api("/api/data/legacy");
  } catch {
    legacy = null;
  }
  paintBanner();
}

// An error with no better place: shown above the current view until dismissed or the view changes.
function fail(error) {
  if (state.ended) return;
  failure = error && !state.lost ? error : null;
  paintBanner();
}

function paintBanner() {
  if (state.ended) return;
  // On 자료 the sync line already says it.
  const stale = state.project?.warehouse.stale && state.project.busy !== "sync"
    && state.view !== "settings" && state.view !== "sources";
  const newer = FEATURES.backup && state.project?.newer_format;
  const items = [
    state.lost && callout("crit", h("p", null, LOST), { action: btn("다시 시도", (e) => busy(e.currentTarget, retry), { kind: "small" }) }),
    failure && callout("crit", h("p", { class: "message" }, failure.message), {
      action: btn(null, () => fail(null), { kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": "알림 닫기" } }),
    }),
    state.error && callout("crit", h("p", { class: "message" }, `프로젝트를 불러오지 못했습니다. ${state.error.message}`), {
      action: btn("다시 시도", () => open(state.id).then(route), { kind: "small" }),
    }),
    newer && callout("warn", h("p", { class: "message" }, "이 프로젝트는 더 새 askdb로 만들었습니다. 이 버전에서 쓰면 "
      + `새 기능의 정보가 빠질 수 있습니다. 백업은 ${newer.folder}에 있습니다.`)),
    legacy?.offer && state.view !== "settings" && account.legacyCallout(legacy, (next) => { legacy = next; paintBanner(); }),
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

// --- the sidebar's content ----------------------------------------------------------------------

// Below the menu, one slot for each section (#panel-body > .pn[data-sec]) and only that of the open view is shown.
// A view's list stands there on the desktop and goes back into its view elsewhere (app mode).
const PANEL_LABELS = { ask: "대화 목록", dash: "대시보드", sources: "자료 목록", agent: "에이전트", hub: "중계 서버", stats: "통계", calendar: "달력", stickies: "포스트잇", wiki: "문서 목록", settings: "설정 메뉴" };
const slotOf = (section) => document.querySelector(`#panel-body > .pn[data-sec=${section}]`);
const panes = [];

// `view`: shown only while that view is open. `rail: false`: in the rail the element goes home too, where the view
// has its own narrow form of it; otherwise it stays with the sidebar, which the rail hides.
function pane(section, element, home, { view = null, rail = true } = {}) {
  const box = h("div", { class: "pn-view" });
  const slot = slotOf(section);
  slot.insertBefore(box, slot.querySelector(":scope > .pn-tail"));
  panes.push({ element, home, box, view, rail });
}

// Moving an element takes its scroll positions and the keyboard with it: both are put back.
function placePanes() {
  for (const { element, home, box, view, rail } of panes) {
    box.hidden = !!view && view !== state.view;
    const away = state.mode === "desktop" && !!state.id && (rail || !railNow());
    home.classList.toggle("pn-away", away);
    if (element.parentNode === (away ? box : home)) continue;
    const active = element.contains(document.activeElement) ? document.activeElement : null;
    const scrolled = [element, ...element.querySelectorAll("*")].filter((node) => node.scrollTop)
      .map((node) => [node, node.scrollTop]);
    if (away) box.append(element);
    else home.prepend(element);
    for (const [node, top] of scrolled) node.scrollTop = top;
    active?.focus({ preventScroll: true });
  }
}

// The rows of a section that are links: 자료's three views, and what of 설정 is a view of its own.
function buildSlots() {
  slotOf("sources").append(h("nav", { class: "pn-nav", "aria-label": "자료 화면" }));
  slotOf("settings").append(h("nav", { class: "pn-nav", "aria-label": "설정 화면" }),
    h("p", { class: "pn-cap", "aria-hidden": "true" }, "설정"), h("div", { class: "pn-tail" }));
}

const PANEL_LINKS = {
  sources: [["sources", "등록"], ["files", "파일"], ["diff", "비교"]],
  settings: [["review", "기준"]],
  tail: [["evals", "답변 평가"], ["sql", "SQL"]],
};
const PANEL_ICONS = { sources: "src", files: "folder", diff: "diff", review: "list-check", evals: "gauge", sql: "code" };
let panelLinks = "";

function paintPanelNav() {
  const count = undecided();
  const wanted = JSON.stringify([state.id, state.view, count, advanced()]);
  if (wanted === panelLinks) return;
  panelLinks = wanted;
  const link = ([view, label]) => h("a", { href: hashOf(state.id || "", view), "data-key": `pn-${view}`,
    "aria-current": view === state.view ? "page" : null,
    "aria-label": view === "review" && count ? `기준 ${count}` : null,
    "aria-description": view === "review" && count ? `확인 필요 ${count}개` : null },
  icon(PANEL_ICONS[view]), h("span", { class: "label" }, label), " ", view === "review" && count > 0 && h("span", { class: "nb count warn" }, String(count)));
  fill(slotOf("sources").querySelector(".pn-nav"), PANEL_LINKS.sources.map(link));
  fill(slotOf("settings").querySelector(".pn-nav"), PANEL_LINKS.settings.map(link));
  fill(slotOf("settings").querySelector(".pn-tail"), advanced() && [h("p", { class: "pn-cap", "aria-hidden": "true" }, "고급"),
    h("nav", { class: "pn-nav", "aria-label": "고급" }, PANEL_LINKS.tail.map(link))]);
}

// --- shell --------------------------------------------------------------------------------------

let explorerIn = null;

// The one explorer element lives in the panel (desktop) or in the drawer (app).
function placeExplorer() {
  const parent = state.mode === "app" ? $("drawer-slot") : slotOf("ask");
  if (parent !== explorerIn) {
    explorer.mount(parent);
    explorerIn = parent;
  }
  explorer.paint();
}

// A slot may carry its own `paint` (the dock sets it); a plain window paints the one question view.
const paintAsk = (slot = frontSlot) => { if (!state.ended && state.view === "ask" && state.id) (slot.paint || dock.paint)(); };

function paintChats() {
  if (state.ended) return;
  explorer.paint();
  paintShell();
  paintAsk();
}

let railOpen = false;  // the user opened the sidebar that a list view had turned into a rail (not remembered)

const autoRail = () => LIST_VIEWS.has(state.view) && !matchMedia("(min-width: 1280px)").matches;

// Is the sidebar the 56 px rail now? By choice (remembered), or by autoRail.
function railNow() {
  if (state.mode !== "desktop" || !state.id) return false;
  if (pref("collapsed")) return true;
  return autoRail() && !railOpen;
}

const defaultWidth = () => (matchMedia("(min-width: 1280px)").matches ? 264 : 232);

// Keep the old shared width as a fallback. A long wiki path and a short list of chats need different amounts of room.
function sectionWidth(section) {
  const width = pref("sideW")[section];
  return Number.isFinite(width) ? Math.max(SIDE_MIN, Math.min(SIDE_MAX, Math.round(width))) : pref("panelW");
}

function paintLayout() {
  const desktop = state.mode === "desktop";
  const rail = railNow();
  const bar = desktop && !!state.id && pref("menuPos") === "bar";
  rootElement.toggleAttribute("data-nav-bar", bar);
  rootElement.toggleAttribute("data-collapsed", desktop && pref("collapsed"));
  rootElement.toggleAttribute("data-rail", rail);
  if (state.view) rootElement.setAttribute("data-view", state.view);
  else rootElement.removeAttribute("data-view");
  applyDensity();
  applySyntax();
  applyKinds();
  applyKeywords();
  $("panel").hidden = $("split").hidden = !desktop || rail || !state.id;
  const section = SECTION[state.view] || "ask";
  for (const slot of $("panel-body").children) slot.hidden = slot.dataset.sec !== section;
  $("panel").setAttribute("aria-label", PANEL_LABELS[section]);
  placePanes();
  if (rootElement.hasAttribute("data-resizing")) return;  // the splitter is writing the width
  const width = desktop && !rail ? sectionWidth(section) : null;
  if (width) rootElement.style.setProperty("--panel-w", `${width}px`);
  else rootElement.style.removeProperty("--panel-w");
  $("split").setAttribute("aria-valuenow", String(width || defaultWidth()));
}

// The sync item of the status bar, with what an automatic schedule adds to it.
function syncStatus(syncLine, syncing) {
  const auto = FEATURES.auto && state.status?.projects.find((p) => p.id === state.id)?.auto;
  if (!auto || auto.every === "off" || syncing) return { line: syncLine, glyph: "sync" };
  if (auto.paused) return { line: "자동 동기화 멈춤", glyph: "warn" };  // the item leads to 자료
  const next = auto.next ? ` · 다음 ${when(auto.next).replace(/^오늘 /, "")}` : "";
  return { line: `${syncLine}${next}`, glyph: "sync" };
}

function paintStatus(ai, sync) {
  const aiLine = !ai ? "AI 확인 중" : ai.ready ? "AI 연결됨" : "AI 연결 필요";
  const which = ai?.label ? `${ai.label} · ${ai.model_label}` : "";
  const text = [aiLine, which].filter(Boolean).join(" · ");
  // The foot is narrow: the short words there, the whole line as its tip; the drawer has room for it.
  for (const [button, line, shown] of [["sb-ai", text, aiLine], ["dr-ai", text, text], ["sb-sync", sync.line, sync.line],
    ["dr-sync", sync.line, sync.line]]) {
    const element = $(button);
    const label = element.querySelector(".text");
    if (label.textContent !== shown) {
      // "오늘 16:37 동기화": in the narrow foot the word goes before the time is cut (CSS hides .sb-word there).
      const split = button === "sb-sync" && /^(.*?)( 동기화)(?= ·|$)(.*)$/.exec(shown);
      if (split) label.replaceChildren(split[1], h("span", { class: "sb-word" }, split[2]), split[3]);
      else label.textContent = shown;
    }
    element.querySelector(".dot")?.classList.toggle("warn", !ai?.ready);
    element.setAttribute("data-tip", line);
    if (button.startsWith("sb-")) {
      element.setAttribute("aria-label", line);  // starts with the visible words; the rail shows only a dot
    }
  }
  for (const id of ["sb-sync", "dr-sync"]) $(id).querySelector("use").setAttribute("href", `#i-${sync.glyph}`);
  // "동기화 중 · 동기화 후 적용 3건": the count opens the list; hidden at 0.
  const after = pendingLine(state.project?.sync_work);
  for (const id of ["sb-after", "dr-after"]) {
    const item = $(id);
    item.hidden = !after;
    if (!after) continue;
    if (item.querySelector(".text").textContent !== after) item.querySelector(".text").textContent = after;
    item.setAttribute("data-tip", after);
    item.setAttribute("aria-label", after);
  }
  const running = state.chats?.running || [];
  const answering = running.filter((r) => r.started_at).length;
  const waiting = running.length - answering;
  const button = $("sb-run");
  button.hidden = !running.length;
  const line = [answering && `답변 중 ${answering}`, waiting && `대기 ${waiting}`].filter(Boolean).join(" · ");
  button.querySelector(".text").textContent = line;
  button.querySelector(".sb-n").textContent = String(running.length);
  button.setAttribute("data-tip", line);
  const version = state.status?.version;
  $("sb-version").textContent = version ? `askdb ${version}` : "askdb";
  paintRepo();
}

// 저장소 분석 of the open project: one item in the status bar, and a toast once per publish. The toast is in the polite live
// region and never takes the focus. The first reading of a project only notes the toast that is there already.
const REPO_WORDS = { auth: "인증 필요", failed: "확인 실패", limit: "한도 초과", running: "받는 중", ready: "준비됨" };
const toasts = new Map();  // project -> id of the last toast seen
const repoOf = () => state.status?.projects.find((p) => p.id === state.id)?.repo || null;

function paintRepo() {
  const repo = repoOf();
  const button = $("sb-repo");
  button.hidden = !repo;
  if (!repo) return;
  const word = repo.state === "pending" ? `반영 대기${repo.pending ? ` ${repo.pending}` : ""}` : REPO_WORDS[repo.state] || "준비됨";
  const line = `저장소 · ${word}`;
  const label = button.querySelector(".text");
  if (label.textContent !== line) label.textContent = line;
  button.setAttribute("data-tip", line);
  button.setAttribute("aria-label", line);
  button.querySelector("use").setAttribute("href", `#i-${repo.state === "auth" ? "lock" : repo.state === "failed" || repo.state === "limit" ? "warn" : "git"}`);
  const id = repo.toast?.id || null;
  if (toasts.has(state.id) && id && id !== toasts.get(state.id) && repo.toast.text) toast(repo.toast.text);
  toasts.set(state.id, id || toasts.get(state.id) || null);
}

// 예약 보고서 of the open project: a toast once for each one made while the page is open. The first reading of a
// project only notes what is there; the count on 대시보드 says it. Its title only: no number is in a notice.
const reportSeen = new Map();  // project -> id of the latest report noted
const reportsOf = () => state.status?.projects.find((p) => p.id === state.id)?.reports || null;

function noticeReport() {
  if (!state.status?.projects.some((p) => p.id === state.id)) return;
  const last = reportsOf()?.last || null;
  if (reportSeen.has(state.id) && last && last.id !== reportSeen.get(state.id)) {
    toast(last.result === "failed" ? `‘${last.title}’ 보고서를 만들지 못했습니다` : `‘${last.title}’ 보고서를 만들었습니다`, { action: { label: "대시보드 열기", onclick: () => go("dash") } });
  }
  reportSeen.set(state.id, last?.id || reportSeen.get(state.id) || null);
}

// One question or all of them: stopping keeps the answer so far, so a single one goes at once and
// several ask once (design 5.9).
async function stopEverything() {
  const count = state.chats?.running.length || 0;
  if (count >= 2 && !(await confirmDialog({ title: "모두 중지", text: `답변 ${count}개를 중지할까요? 지금까지의 답은 남습니다.`,
    ok: "모두 중지", danger: true }))) return;
  await ask.stopAll();
}

const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

function runningMenu(anchor) {
  const running = state.chats?.running || [];
  const now = Date.now();
  openMenu(anchor, [...running.map((r) => {
    const since = r.started_at ? Math.max(0, Math.floor((now - Date.parse(r.started_at)) / 1000)) : 0;
    return {
      label: nodeOf(r.chat)?.title || r.question,
      sub: r.started_at ? `답변 중 · ${clock(since)}` : `대기 ${(r.ahead || 0) + 1}`,
      icon: r.started_at ? "clock" : "queue",
      hint: "중지",  // the row opens the chat; the word tells where to stop it
      onSelect: () => openChat(r.chat),
    };
  }), "sep",
  running.length === 1
    ? { label: "중지", icon: "stop", danger: true, onSelect: () => ask.stopChat(running[0].chat).catch(fail) }
    : { label: "모두 중지", icon: "stop", danger: true, onSelect: () => stopEverything() }]);
}

function projectMenu(anchor) {
  const projects = state.status?.projects || [];
  openMenu(anchor, [
    ...projects.map((p) => ({ label: p.name || p.id, icon: p.id === state.id ? "tick" : null,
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
  const ids = projects.map((p) => `${p.id}\t${p.name || p.id}`);
  if (select.dataset.ids !== ids.join("\n")) {
    select.dataset.ids = ids.join("\n");
    fill(select, projects.map((p) => h("option", { value: p.id }, p.name || p.id)));
  }
  if (state.id) select.value = state.id;

  const projectButton = $("projbtn");
  const name = state.id ? shownName(state.status, state.id) : "";
  const chatCount = state.chats?.nodes.filter((n) => n.type === "chat").length;
  const meta = [state.project && `자료 ${state.project.sources.length}`, chatCount !== undefined && `대화 ${chatCount}`]
    .filter(Boolean).join(" · ");
  const part = (selector, value) => {
    const element = projectButton.querySelector(selector);
    if (element.textContent !== value) element.textContent = value;
  };
  projectButton.querySelector(".pj-initials").dataset.initials = Array.from(name).slice(0, 2).join("");
  part(".pj-name", name);
  part(".pj-meta", meta);
  // Starts with what is written on the button (label in name), then says what it does.
  const shown = [name, !projectButton.querySelector(".pj-chip").hidden && "개인", meta].filter(Boolean).join(" ");
  projectButton.setAttribute("aria-label", shown || "프로젝트 바꾸기");
  projectButton.setAttribute("aria-description", "프로젝트 바꾸기");
  projectButton.setAttribute("data-tip", `프로젝트 · ${name}`);

  const ai = state.status?.ai;
  const syncing = state.project?.busy === "sync";
  const warehouse = state.project?.warehouse;
  const syncLine = syncing ? "동기화 중…" : warehouse?.exists ? `${when(warehouse.synced_at)} 동기화` : "아직 동기화 안 함";

  const rail = railNow();
  const vertical = state.mode === "desktop" && pref("menuPos") === "bar";
  for (const link of $("tabs").querySelectorAll("a")) {
    const view = link.dataset.view;
    if (view === "wiki") link.hidden = !FEATURES.wiki;
    if (view === "hub") link.hidden = !state.hub;
    link.href = hashOf(state.id || "", view, view === "ask" ? state.cid : null);
    if (view === SECTION[state.view]) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    const badge = link.querySelector(".nb");
    let text = "", kind = "", name = VIEWS[view];
    if (view === "ask" && state.chats?.running.length) {
      kind = "spin";
      name = "대화, 답변 중";
    } else if (view === "settings" && undecided()) {  // 기준 lives under 설정: its count stands there
      text = String(undecided());
      name = `설정, 기준 확인 필요 ${text}개${ai && !ai.ready ? ", AI 연결 필요" : ""}`;
    } else if (view === "sources" && syncing) {
      kind = "spin";
      name = "자료, 동기화 중";
    } else if (view === "sources" && warehouse?.stale) {
      kind = "dot warn";
      name = "자료, 동기화 필요";
    } else if (view === "settings" && ai && !ai.ready) {
      kind = "dot warn";
      name = "설정, AI 연결 필요";
    } else if (view === "dash" && reportsOf()?.unseen) {
      text = reportsOf().unseen > 99 ? "99+" : String(reportsOf().unseen);
      name = `${VIEWS[view]}, 새 보고서 ${text}개`;
    } else if (badges[view]) {
      text = badges[view] > 99 ? "99+" : String(badges[view]);
      name = `${VIEWS[view]}, 확인 필요 ${badges[view]}개`;
    }
    badge.hidden = !(text || kind);
    badge.className = `nb ${text ? "count warn" : kind}`.trim();
    badge.textContent = text;
    link.setAttribute("aria-label", text ? `${VIEWS[view]} ${text}` : name);
    if (text) link.setAttribute("aria-description", name);
    else link.removeAttribute("aria-description");
    // The words stand in the rail's tooltips; elsewhere they are written out.
    if (rail || shortSide.matches) link.setAttribute("data-tip", name);  // fit.css: icons only on a short window
    else link.removeAttribute("data-tip");
    if (vertical && view === state.view) {
      link.setAttribute("aria-controls", "panel");
      link.setAttribute("aria-expanded", String(!rail));
      link.setAttribute("data-tip", name + (rail ? " 목록 펼치기" : " 목록 접기") + " (Ctrl+B)");
    } else {
      link.removeAttribute("aria-controls");
      link.removeAttribute("aria-expanded");
    }
  }

  paintStatus(ai, syncStatus(syncLine, syncing));
  noticeReport();
  settings.paintCounts();
  paintPanelNav();
  for (const line of document.querySelectorAll(".vh-project")) line.textContent = state.id || "";
  paintTitle();
  paintLayout();
  tabs.paint();
}

// A count on a view's nav item, none at 0. It belongs to the open project and is dropped with it.
// A mark the shell itself puts on that item (answering, syncing, ...) goes first.
function setBadge(view, n) {
  const count = Number.isInteger(n) && n > 0 ? n : 0;
  if ((badges[view] || 0) === count) return;
  badges[view] = count;
  paintShell();
}

function paintTitle() {
  let title = "askdb";
  if (state.view && state.id) {
    const name = state.view !== "ask" ? VIEWS[state.view]
      : state.cid === "new" ? "새 대화" : nodeOf(state.cid)?.title || state.chat?.node.title || VIEWS.ask;
    const marks = busymodel.chatMarks(state.chats?.nodes, state.chats?.running, state.chats?.research, Date.now());
    // ● something waits for you (a conversation's new answer, an AI proposal to 검토하기), … something works (an answer, an AI job)
    const mark = arrived ? "● " : busymodel.titleMark([...marks.values(), ...aiMarks()]);
    title = `${mark}${name} · ${shownName(state.status, state.id)} · askdb`;
  }
  title = `${jobs.titlePrefix()}${title}`;  // "⟳ 동기화 중 1,204/4,000 — " while something runs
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

// Opens the sidebar when it is the rail, for a shortcut whose field is in it. True when it did.
function openSide() {
  if (state.mode !== "desktop" || !railNow()) return false;
  togglePanel();
  return true;
}

// The sidebar: the drawer in app mode; on the desktop it folds to the rail and back. A rail that a list view made
// by itself opens for this visit only.
function togglePanel() {
  if (state.mode === "app") {
    if ($("drawer").open) closeDrawer();
    else openDrawer();
    return;
  }
  const opening = railNow();
  const inside = ["rail", "panel", "split", "statusbar"].some((id) => $(id).contains(document.activeElement));
  const onLink = $("tabs").contains(document.activeElement);
  const auto = autoRail();
  if (opening) {
    if (pref("collapsed")) setPref("collapsed", false);
    if (auto) railOpen = true;
  } else if (auto && railOpen) {
    railOpen = false;
  } else {
    setPref("collapsed", true);
  }
  rootElement.setAttribute("data-animate", "");
  setTimeout(() => rootElement.removeAttribute("data-animate"), 300);
  paintShell();
  explorer.paint();
  if (!inside || onLink) return;
  if (opening) $("side-toggle").focus();
  else $("side-expand").focus();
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
  if (drawer?.open) drawer.close();  // none on the connection-lost screen
}

// --- routing ------------------------------------------------------------------------------------

// `arg`: ask — the conversation id; files — {source, path, from, to}; wiki — {rest: [segment]}; dash — {id};
// agent — {tab, job, sub}.
function hashOf(id, view, arg) {
  const parts = view === "evals" ? ["review", "evals"] : view ? [view] : [];
  if (view === "ask" && arg) parts.push(arg);
  else if (view === "files" && arg?.source) {
    parts.push(encodeURIComponent(arg.source));
    if (arg.path) parts.push(encodeURIComponent(arg.path));
    if (arg.path && arg.from) parts.push(`${arg.from}-${arg.to || arg.from}`);
  } else if (view === "wiki" && arg?.rest) parts.push(...arg.rest.map(encodeURIComponent));
  else if (view === "agent" && arg?.tab) parts.push(...[arg.tab, arg.job, arg.job && arg.sub].filter(Boolean).map(encodeURIComponent));
  else if (view === "dash" && arg?.id) parts.push(encodeURIComponent(arg.id));
  return [`#/${encodeURIComponent(id)}`, ...parts].join("/");
}

function parseHash() {
  const match = /^#\/([^/]+)(?:\/(.*))?$/.exec(location.hash);
  if (!match) return {};
  try {
    const id = decodeURIComponent(match[1]);
    const [name, ...rest] = (match[2] || "").split("/");
    let view = Object.hasOwn(VIEWS, name) && name !== "evals" ? name : null;
    let cid = null, params = null;
    if (view === "ask") cid = rest.length === 1 && CID.test(rest[0]) ? rest[0] : null;
    else if (view === "review" && rest[0] === "evals" && FEATURES.evals) view = "evals";
    else if (view === "files") {
      const [source, path, lines] = rest.map(decodeURIComponent);
      const range = /^(\d{1,7})-(\d{1,7})$/.exec(lines || "");
      if (source) {
        params = { source, path: path || null, from: path && range ? Number(range[1]) : null,
          to: path && range ? Number(range[2]) : null };
      }
    } else if (view === "dash") {
      if (/^b[0-9a-f]{10}$/.test(rest[0] || "")) params = { id: rest[0] };
    } else if (view === "wiki") {
      if (!FEATURES.wiki) view = null;
      else if (rest.length) params = { rest: rest.map(decodeURIComponent) };
    } else if (view === "agent" && rest[0]) {
      const [tab, job, sub] = rest.map(decodeURIComponent);
      params = { tab, job: job || null, sub: sub || null };
    }
    return { id, view, cid, params };
  } catch {
    return {};
  }
}

function go(view, id = state.id, arg = null) {
  const target = hashOf(id, view, arg);
  if (location.hash === target) route();
  else location.hash = target;
}

async function open(id) {
  state.turn += 1;
  const turn = state.turn;
  state.id = id;
  resetProject();
  for (const module of Object.values(modules)) module.reset();
  tabs.reset();
  failure = null;
  closeMenu(false);
  explorer.paint();
  render();
  try {
    await Promise.all([loadProject(), loadChats()]);
    await Promise.all([loadMeta(), loadReview()]);
    agent.refresh();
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
  let { id, view, cid, params } = parseHash();
  if (!ids.includes(id)) [id, view, cid, params] = [ids[0], null, null, null];
  if (id !== state.id || !state.project) {
    if (id !== state.id || state.error) {
      state.view = view || state.view || "sources";  // where the skeleton shows
      state.route = params || null;
      await open(id);
    } else {
      return;  // still loading; the load in flight finishes the routing
    }
    const now = parseHash();
    if (now.id && now.id !== id && ids.includes(now.id)) return;
    if (now.id === id) ({ view, cid, params } = now);
  }
  view = view || (state.project?.warehouse.exists ? "ask" : "sources");
  // The old address of a hidden screen leads to the switch that brings it back.
  const hidden = !advanced() && (view === "sql" || view === "evals");
  if (hidden) [view, params] = ["settings", null];
  if (view === "hub" && !state.hub) [view, params] = ["settings", null];  // the mode is off
  if (view === "ask") {
    // Not listed yet: made in another window since the last look.
    if (!state.chats || (cid && cid !== "new" && cid !== state.cid && !nodeOf(cid))) {
      const hash = location.hash;
      await loadChats().catch(fail);
      if (location.hash !== hash) return;  // the newer address is routed by its own call
    }
    if (!cid && state.chats) cid = pickChat();
    if (cid && !ensureTab(cid)) {  // nothing opens: stay where this window is
      state.scrollTo = null;
      if (!first && state.view !== "ask") {
        history.replaceState(null, "", hashOf(id, state.view, state.route));
        return;
      }
      const strip = readTabs();
      cid = strip.includes(state.cid) ? state.cid : strip[strip.length - 1];
    }
  } else {
    cid = null;
  }
  const target = hashOf(id, view, view === "ask" ? cid : params);
  if (location.hash !== target) history.replaceState(null, "", target);
  state.route = params || null;
  enter(view, cid);
  if (hidden) {
    settings.showAdvanced();
    toast("고급 기능이 꺼져 있습니다.");
  }
}

function enter(view, cid) {
  const changed = view !== state.view || first;
  const switching = view === "ask" && !!cid && cid !== state.cid;
  if (view !== state.view) {
    modules[state.view]?.leave?.();
    railOpen = false;  // a rail opened by hand closes again on the next list view
    failure = null;
    $("tip").style.display = "none";
    $("tip").classList.remove("ch-tip");  // a chart's readout (chart.js) goes with its view
  }
  closeMenu(false);
  state.view = view;
  if (view === "ask" && cid) {
    const target = state.scrollTo;
    state.scrollTo = null;
    dock.reveal(cid);
    dock.enter();
    state.scrollTo = target;
    if (state.cid !== cid) selectChat(cid);
    else if (target && !state.chat?.entries.some((entry) => entry.id === target)) state.chat = null;
  }
  else if (view === "ask" && state.cid) {
    unread.delete(state.cid);
    arrived = false;
  }
  render();
  if (view !== "ask") modules[view].enter?.();
  else {
    if (pendingSplit) {
      const wanted = pendingSplit;
      pendingSplit = null;
      dock.command("beside", { tab: wanted });
    }
    if (state.scrollTo) ask.enter();
  }
  if (changed) window.dispatchEvent(new Event("askdb-view"));
  explorer.paint();
  // A cached conversation is on screen already; it is refreshed all the same.
  if (view === "ask" && state.cid && state.cid !== "new" && (switching || !state.chat) && !state.deleted) {
    loadChat().catch(fail);
  }
  if (view === "review" && state.project) loadReview().then(() => state.view === "review" && review.paint());  // the file may have changed
  if (changed && !first && !$("drawer").open) $("main").focus({ preventScroll: true });
  first = false;
  schedule();
}

// --- polling ------------------------------------------------------------------------------------

let timer = null, due = 0, ticking = false, statusAt = 0, swapSeen = "";
const swapKey = () => { const w = state.project?.sync_work; return w ? [w.swapping, w.swapped_at, w.synced_at].join("|") : ""; };
const REPO_EVERY = 10000;  // ms between two readings of /api/status while the open project has 저장소 분석
const STATUS_EVERY = 30000;  // and without it: a scheduled report may have been made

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
          // The swap to new data (or a follow-up sync right after it) happened between two polls: the data views
          // take the new data or say that it is there (the banner), never keep the old time on screen.
          const key = swapKey();
          if (key !== swapSeen) {
            swapSeen = key;
            if (state.view === "dash" || state.view === "sql") modules[state.view].paint();
          }
        }
      }
      if (!left() && state.project) await loadChats();
      if (settings.testing()) await settings.poll();
      // The status line of the repositories (and the toast of a publish) moves without anything here asking for it.
      if (!left() && Date.now() - statusAt > (repoOf() ? REPO_EVERY : STATUS_EVERY)) {
        await loadStatus();
        statusAt = Date.now();
        if (!left()) paintShell();
        if (!left()) agent.refresh();
      }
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
  const turn = state.turn;
  const { error, cancelled } = state.project.sync;
  const done = !error && !cancelled;
  state.justSynced = done;
  // The project already confirmed completion. A separate status error must not leave
  // the old progress and stop button on screen while we retry the status read.
  const status = loadStatus().catch((err) => {
    statusAt = 0;
    if (turn === state.turn) fail(err);
  });
  await Promise.all([status, loadMeta(), loadReview()]);
  if (turn === state.turn) render();  // what it did is told once by the 작업 chip (jobs.js), with its numbers
}

// --- first run and new projects -----------------------------------------------------------------

function nameField(value) {
  const input = h("input", { type: "text", id: "project-name", maxlength: "64", value, autocomplete: "off",
    "aria-describedby": "project-name-help project-name-folder project-name-error" });
  const error = h("p", { class: "error", id: "project-name-error", hidden: true });
  // The folder the name makes: shown as it is typed, so a space is no surprise (docs/project-names.md).
  const folder = h("p", { class: "help", id: "project-name-folder" });
  const paintFolder = () => { folder.textContent = `폴더 이름: ${folderOf(input.value)}`; };
  paintFolder();
  const check = () => {
    const problem = nameProblem(input.value);
    error.textContent = problem;
    error.hidden = !problem;
    input.setAttribute("aria-invalid", String(!!problem));
    return !problem;
  };
  input.addEventListener("input", () => { paintFolder(); if (!error.hidden) check(); });
  const node = h("div", { class: "field" }, h("label", { for: "project-name" }, "프로젝트 이름"), input,
    h("p", { class: "help", id: "project-name-help" }, "함께 분석할 자료 묶음의 이름입니다. 띄어쓰기를 쓸 수 있고, 나중에 설정에서 바꿀 수 있습니다."),
    folder, error);
  const refuse = (message) => { error.textContent = message; error.hidden = false; input.setAttribute("aria-invalid", "true"); input.focus(); };
  return { node, input, check, refuse };
}

async function create(field) {
  if (!field.check()) { field.input.focus(); return false; }
  const name = normalizeName(field.input.value);
  let made;
  try {
    made = await api("/api/projects", "POST", { name });
  } catch (error) {
    field.refuse(error.message);
    return false;
  }
  await loadStatus();
  $("dlg").close();
  location.hash = hashOf(made.id, "sources");  // the folder name: addresses use it, the screen shows `name`
  await route();
  // The empty project already contains the type chooser. Leave it in context.
  document.querySelector("#v-sources [data-key=start-kind-folder]")?.focus({ preventScroll: true });
  return true;
}

function welcome() {
  const root = $("v-welcome");
  if (root.childElementCount) return;
  const field = nameField("내자료");
  const start = h("button", { type: "submit", class: "btn primary", "data-key": "welcome-start" }, "시작하기", icon("right"));
  const form = h("form", { class: "stack", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); busy(start, () => create(field)).then((done) => { if (done) fill(root); }); } },
    field.node, start);
  const intro = h("div", { class: "welcome-intro" },
    h("p", { class: "wordmark" }, icon("askdb"), "askdb"),
    h("h1", null, "자료에 대해 ", h("br"), "우리말로 물어보세요"),
    h("p", { class: "lede" }, "원본 파일은 그대로 두고, 필요한 답과 근거를 표와 차트로 확인하세요."),
    h("ol", null, [["folder", "자료 추가", "폴더, 파일, 저장소나 웹사이트를 고릅니다."],
      ["sync", "동기화", "자료를 읽어 분석할 준비를 합니다."],
      ["chat", "질문", "궁금한 내용을 평소 쓰는 말로 질문하세요."]].map(([glyph, title, line]) =>
      h("li", null, icon(glyph), h("div", null, h("b", null, title), h("span", { class: "line" }, line))))));
  fill(root, h("div", { class: "welcome" }, intro,
    h("section", { class: "welcome-project", "aria-labelledby": "start-title" },
      h("h2", { id: "start-title" }, "첫 프로젝트 만들기"), form,
      FEATURES.backup && restoreBlock(),
      FEATURES.backup && h("details", { class: "welcome-move" }, summary("다른 PC에서 가져오는 방법"), transferGuide()))));
  const place = storage.firstRunBlock(state.status);
  if (place) root.firstElementChild.prepend(place);
}

// 다른 PC에서 쓰던 askdb를 옮기는 순서 (design §7.4); step 3 is the folder field of the block below it.
const TRANSFER_STEPS = ["이전 PC: 설정 › 백업과 복원 › 다른 PC로 내보내기 (프로젝트마다)", "만들어진 zip 파일을 이 PC로 복사",
  "아래에 그 폴더를 적고 [찾기] → 가져올 파일 선택", "설정 › AI 연결에서 다시 연결 (API 키는 옮겨지지 않습니다)",
  "폴더 자료가 있으면 [자료 폴더 연결], 그다음 [지금 동기화]"];

function transferGuide() {
  return h("section", { class: "transfer", "aria-labelledby": "transfer-title" },
    h("h2", { id: "transfer-title" }, "다른 PC에서 쓰던 askdb를 옮기려면"),
    h("ol", null, TRANSFER_STEPS.map((text) => h("li", null, text))));
}

// After an import whose backup lists folder sources: say so, and offer the dialog that points them at folders here.
function importedDialog(name, count) {
  const connect = h("button", { type: "submit", class: "btn primary", "data-key": "connect-imported" }, "자료 폴더 연결");
  const dialog = openDialog({
    title: "자료 폴더 연결",
    body: h("p", null, `가져왔습니다. 폴더 자료 ${count}개를 이 PC의 폴더에 연결하세요.`),
    footer: [btn("나중에", () => dialog.close()), connect],
    onSubmit: () => storage.repointDialog(base(name), { done: () => loadProject().then(render, fail) }),
  });
}

// With no project there is no 설정 to restore from: the first screen offers the backups itself.
// No project is open, so the app does not poll; the block looks again while a restore runs.
function restoreBlock() {
  const content = h("div", { class: "stack" });
  const block = h("details", { class: "restore" }, summary("백업에서 복원", { id: "restore-title" }), content);
  let list = null, error = null, pending = null, timer = null, autoOpened = false;
  let scanText = "", scan = null, scanError = null, scanning = false;  // 다른 폴더의 백업에서 복원

  const again = (label) => h("div", { class: "row" },
    // Not `busy`: a disabled button loses the keyboard focus that the repaint keeps.
    btn(label, () => look(), { kind: "small", glyph: "sync", attrs: { "data-key": "welcome-again" } }));

  const row = (item, place = null) => h("li", null,
    h("span", { class: "grow" }, settings.backupLine(item)),
    btn("새 프로젝트로 복원…", () => settings.restoreDialog(item, { onDone: started, place }), { kind: "small", attrs: {
      disabled: !!list.restore.running, "data-key": `welcome-restore-${place ? "scan-" : ""}${item.file}` } }));

  async function lookIn(text) {
    const wanted = text.trim();
    if (!wanted) return;
    scanning = true;
    scanError = null;
    paint();
    try {
      scan = await api("/api/backups/scan", "POST", { folder: wanted });
    } catch (failed) {
      scan = null;
      scanError = failed;
    }
    scanning = false;
    if (block.isConnected) paint();
  }

  const scanField = () => {
    const input = h("input", { type: "text", id: "welcome-scan", value: scanText, autocomplete: "off", spellcheck: "false",
      "data-key": "welcome-scan", oninput: (e) => { scanText = e.target.value; },
      onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); lookIn(scanText); } } });
    return h("div", { class: "field" },
      h("label", { for: "welcome-scan" }, "다른 폴더의 백업에서 복원"),
      h("div", { class: "dl-inline" }, input,
        picker.pickButtons({ kind: "folder", key: "welcome-scan", title: "백업 파일이 있는 폴더", initial: () => scanText,
          onPick: (path) => { scanText = path; lookIn(path); } }),
        btn("찾기", () => lookIn(scanText), { attrs: { disabled: scanning, "data-key": "welcome-scan-go" } })),
      scanning && h("p", { class: "help", role: "status" }, "찾는 중…"),
      scanError && callout("crit", h("p", { class: "message" }, scanError.message)),
      scan && h("p", null, picker.pathText(scan.folder, { key: "welcome-scan-folder", reveal: "folder" })),
      scan && (scan.backups.length
        ? h("ul", { class: "restorelist", "aria-label": "찾은 백업 목록", "data-scroll": "restore-scan" },
          scan.backups.map((item) => row(item, scan.place)))
        : h("p", { class: "help", role: "status" }, "이 폴더에 askdb 백업 파일이 없습니다.")));
  };

  function paint() {
    if (!list) {
      fill(content, error ? [errorCallout(error, "백업 목록을 불러오지 못했습니다."), again("다시 보기")] : skeleton());
      return;
    }
    const folder = h("span", { class: "mono", lang: "en", translate: "no" }, picker.displayText(list.folder));
    if (!autoOpened && list.backups.length) { block.open = true; autoOpened = true; }
    fill(content,
      h("p", { class: "help" }, "백업 zip 파일을 아래 폴더에 두면 여기에서 새 프로젝트로 복원할 수 있습니다. "
        + "파일 이름은 만든 그대로 두세요."),
      h("div", { class: "folderline" }, folder,
        btn("복사", () => copyText(picker.displayText(list.folder), folder), { kind: "small", glyph: "copy",
          attrs: { "aria-label": "백업 폴더 복사", "data-key": "welcome-folder" } }),
        picker.revealButton(list.folder, { key: "welcome-folder-open" })),
      list.restore.running && h("p", { class: "help", role: "status" }, `${list.restore.name} 으로 복원하는 중입니다…`),
      list.restore.error && callout("crit", h("p", { class: "message" }, `복원하지 못했습니다. ${list.restore.error}`)),
      error && errorCallout(error),
      list.backups.length
        ? h("ul", { class: "restorelist", "aria-label": "백업 목록", "data-scroll": "restore" }, list.backups.map((item) => row(item)))
        : h("p", { class: "help" }, "찾은 백업이 없습니다"),
      (!list.backups.length || error) && again("다시 보기"),
      scanField());
  }

  async function started(name) {
    pending = name;
    await look();
  }

  async function look() {
    clearTimeout(timer);
    try {
      list = await api("/api/backups");
      error = null;
    } catch (failed) {
      error = failed;
    }
    if (state.ended) return;
    if (!error && list.restore.running) {
      pending = list.restore.name;  // also one started before this page was loaded
      timer = setTimeout(look, 1000);
    } else if (!error && pending) {
      const name = pending;
      pending = null;
      if (!list.restore.error) {
        await restored(name, list.restore.folder_sources || 0).catch(fail);
        return;
      }
    }
    if (block.isConnected) paint();
  }

  async function restored(name, folders) {
    await loadStatus();
    if (block.isConnected) {
      fill($("v-welcome"));
      location.hash = hashOf(name, "sources");
      await route();
    } else {  // a project was made meanwhile: whoever is in it is not taken away
      paintShell();
    }
    if (folders > 0) importedDialog(name, folders);
    else toast("복원했습니다. 동기화하면 질문할 수 있습니다.");
  }

  paint();
  queueMicrotask(look);  // after the card is on the page
  return block;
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
    { title: "자료 추가", done: count > 0, line: count ? `자료 ${count}개 등록됨` : "폴더, 저장소, 웹사이트, 파일을 고릅니다" },
    { title: "동기화", done: !!state.project?.warehouse.exists, line: "자료를 읽어 분석용 데이터로 만듭니다" },
    { title: "질문", done: false, line: state.status?.ai?.ready ? "우리말로 물어보면 표와 차트로 답합니다" : "질문하기 전에 AI 연결을 선택하세요" },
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
  const desktop = mode === "desktop" ? desktopFits.matches : !mode && wide.matches;
  state.mode = desktop ? "desktop" : "app";
  rootElement.setAttribute("data-mode", state.mode);
  rootElement.toggleAttribute("data-forced", mode === state.mode);
  for (const radio of document.querySelectorAll("input[data-choice=mode]")) radio.checked = radio.value === (mode || "auto");
  applyDensity();
}

// 보통 or 촘촘하게 (remembered in the prefs); compact is for the desktop only, the phone keeps its touch sizes.
function applyDensity() {
  const value = pref("density");
  if (state.mode === "desktop" && value === "compact") rootElement.setAttribute("data-density", "compact");
  else rootElement.removeAttribute("data-density");
  for (const radio of document.querySelectorAll("input[data-choice=density]")) radio.checked = radio.value === value;
}

// 코드 문법 색 (설정 > 화면): off, code is shown plain. The attribute (a CSS rule) takes the colour from what is drawn at once;
// code.js draws nothing coloured while it is off, and render() draws it again when it is back on.
let syntaxDrawn = true;
function applySyntax(again = false) {
  const on = pref("syntax");
  setColouring(on);
  rootElement.setAttribute("data-syntax", on ? "on" : "off");
  if (again && on !== syntaxDrawn) render();
  syntaxDrawn = on;
}

// 이름 색 구분 and 아이콘 크기/굵기 (설정 > 화면): the attributes are read by treekinds.css.
function applyKinds() {
  const on = pref("kinds"), size = pref("kindIcons");
  rootElement.setAttribute("data-kinds", on ? "on" : "off");
  rootElement.setAttribute("data-kind-icons", size);
  for (const radio of document.querySelectorAll("input[data-choice=kinds]")) radio.checked = radio.value === (on ? "on" : "off");
  for (const radio of document.querySelectorAll("input[data-choice=kindIcons]")) radio.checked = radio.value === size;
}

// 중요 키워드 색 강조 (설정 > 화면): keywords.js draws by the choice, the root's data-kw and data-kw-strength carry it
// to the style sheet. A change of what is drawn (not only the strength, which is CSS alone) draws the views again.
let keywordsDrawn = null;
function applyKeywords(again = false) {
  const now = pref("keywords");
  keywords.setPrefs(now);
  keywords.applyRoot(rootElement, now);
  const drawn = JSON.stringify({ ...now, strength: null });
  if (again && keywordsDrawn !== null && drawn !== keywordsDrawn) render();
  keywordsDrawn = drawn;
}

function setKeywords(value) {
  setPref("keywords", keywords.normalize(value));
  applyKeywords(true);
}

function chooseDensity(value) {
  setPref("density", value === "compact" ? "compact" : "standard");
  applyDensity();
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
  button.replaceChildren(icon(glyph), h("span", { class: "text" }, "테마"));
}

function chooseMode(value) {
  mode = value === "auto" ? null : value;
  try {
    if (mode) localStorage.setItem(MODE_KEY, mode);
    else localStorage.removeItem(MODE_KEY);
  } catch {
    // Storage is unavailable: the server's copy (ui.json) still keeps it.
  }
  uiprefs.changed(allPrefs);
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
  uiprefs.changed(allPrefs);
  applyTheme();
}

// The public app state follows focus. Delayed callbacks in a pane keep their own conversation.
let pendingSplit = null;
function beside(tab) {
  if (state.view === "ask") return dock.command("beside", { tab });
  pendingSplit = tab;
  go("ask", state.id, state.cid || pickChat());
}

function initPanels(given) {
  wikisend.init(given);
  const contexts = new WeakMap();
  function context(group) {
    if (contexts.has(group)) return contexts.get(group);
    const slot = newSlot();
    chatSlots.add(slot);
    const local = Object.create(state);
    for (const k of ["cid", "chat", "deleted", "scrollTo", "newParent"]) {
      Object.defineProperty(local, k, { get: () => slot[k], set: (v) => { slot[k] = v; } });
    }
    const api = Object.create(given);
    Object.assign(api, { state: local, front: group.front,
      chatCreated: (cid) => chatCreated(cid, slot), loadChat: (skip = 0) => loadChat(slot, skip), syncChat: () => syncChat(slot),
      tabs: { ...tabApi, list: group.tabs, close: group.close, move: group.reorder,
        menu: group.menu, items: group.menuItems, active: group.active,
        preview: dock.preview, endPreview: dock.endPreview,
        drop: (tab, target) => dock.command("drop", { tab, ...target }),
        open: (id) => { group.open(id); },
        stateOf: (id) => id.startsWith("n:") ? { state: "idle", title: id.split("/").pop().replace(/\.mdx?$/, "") } : stateOf(id) },
    });
    const value = { api, slot };
    contexts.set(group, value);
    return value;
  }
  dock.init(given, {
    bar(root, group) {
      const { api } = context(group);
      const id = group.element.id;
      group.body.id = id + "-panel";
      return tabs.create(api, { root, group: id, body: group.body });
    },
    chat(root, group) {
      const { api, slot } = context(group);
      const view = ask.create(api, root);
      slot.paint = view.paint;
      return { ...view, slot, reset() {
        view.reset();
        Object.assign(slot, newSlot(), { asked: slot.asked + 1 });
      }, focus: () => root.querySelector("textarea")?.focus(),
      select(cid) {
        if (group.front()) frontSlot = slot;
        if (slot.cid === cid) return;
        selectChat(cid, slot);
        if (state.chats && cid !== "new") loadChat(slot).catch(fail);
      } };
    },
    note: (root, group) => noteReader(given, root, group),
  });
}

// --- start --------------------------------------------------------------------------------------

export const app = {
  state, api, base, query, records, friendly, undecided, stepsGuide, newProject,
  loadStatus, loadProject, loadChats, loadChat, syncChat, selectChat, newSlot, loadMeta, loadReview, when, refreshRelated,
  slots: () => dock.slots().map((item) => item.slot),
  beside, canSplit: dock.canSplit, writeTabs, showFront(tab) {
    if (state.view !== "ask") return;
    if (tab && !tab.startsWith("n:")) {
      history.replaceState(null, "", hashOf(state.id, "ask", tab));
      setPref("last", tab);
    }
    paintShell();
    explorer.paint();
  },
  setFront: (slot) => { frontSlot = slot; },  // the slot `state.cid` and the rest read and write
  openSql: (text) => { if (advanced()) { sql.load(text); go("sql"); } },
  setKinds: (value) => { setPref("kinds", !!value); applyKinds(); }, kinds: () => pref("kinds"),
  setKindIcons: (value) => { setPref("kindIcons", value === "bold" ? "bold" : "normal"); applyKinds(); },
  setSyntax: (value) => { setPref("syntax", !!value); applySyntax(true); }, syntax: () => pref("syntax"),
  keywords: () => pref("keywords"), setKeywords,
  advanced, sqlFree, setAdvanced: (value) => { setPref("advanced", !!value); applyAdvanced(); },
  go, fail, render, paintShell, paintTitle, schedule, setHub,
  chooseMode, chooseTheme, chooseDensity, stopAll: stopEverything,
  choices: () => ({ mode: mode || "auto", theme: theme || "auto", density: pref("density") }),
  mutateChats, hidden: (id) => hiding.has(id), treeChanged, reloadTree, openChat, newChat, chatCreated, openWindow, openLater, openExternal, exportUrl, excelUrl, hasExcel, pref, setPref,
  togglePanel, openSide, pane, openDrawer, closeDrawer, busyChat, busyOf, unread,
  FEATURES, tabs: tabApi, isUnseen, markSeen, askNew, setBadge, wikiChanged: () => wiki.reloadList(),
  announceJob: (project) => channel?.postMessage({ project, job: true }),
  projectName: (id = state.id) => shownName(state.status, id),  // the display name of a project id
  hashOf: (view, arg = null, id = state.id) => hashOf(id, view, arg),
  // A filesystem path written the way the server's computer writes it (status.os; picker.js, paths.js).
  displayPath: (path, { tilde = false } = {}) => picker.displayText(path, { tilde }),
};

function wire() {
  const find = (inSettings = false) => {
    if (!state.id || state.ended || $("dlg").open) return;
    closeDrawer();
    quickJump(app, VIEWS, settings.destinations(), inSettings);
  };
  app.findSettings = () => find(true);
  $("quick").addEventListener("click", () => find());
  $("quick").setAttribute("data-tip", "빠른 이동 (Ctrl+K / ⌘K)");
  $("drawer-quick").addEventListener("click", () => find());
  document.addEventListener("keydown", (e) => {
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.shiftKey || !(e.ctrlKey || e.metaKey)) return;
    if (e.code !== "KeyK" || !state.id || state.ended || document.querySelector("dialog[open]")) return;
    if (e.target.closest?.("input,textarea,[contenteditable]") && e.target.id !== "question") return;
    e.preventDefault();
    find();
  });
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
  for (const id of ["sb-after", "dr-after"]) $(id).addEventListener("click", () => { closeDrawer(); syncwork.openPending(); });
  $("sb-run").addEventListener("click", (e) => runningMenu(e.currentTarget));
  $("sb-repo").addEventListener("click", () => go("sources"));
  $("tabs").addEventListener("click", (e) => {
    const link = e.target.closest("a");
    if (!link || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    // In the rail the icon of the section that is open unfolds the sidebar, where its content is.
    if ((railNow() && SECTION[link.dataset.view] === SECTION[state.view]) ||
        (rootElement.hasAttribute("data-nav-bar") && link.dataset.view === state.view)) {
      e.preventDefault();
      if (e.detail < 2) togglePanel();
    }
    else if (link.getAttribute("href") === location.hash) { e.preventDefault(); route(); }
  });
  $("tabs").addEventListener("keydown", (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
    const row = state.mode === "app" || (shortSide.matches && !railNow() && pref("menuPos") === "side");
    const list = [...$("tabs").querySelectorAll("a,button")].filter((el) => el.getClientRects().length);
    const at = list.indexOf(e.target);
    if (at === -1) return;
    const next = { Home: 0, End: list.length - 1, [row ? "ArrowLeft" : "ArrowUp"]: at - 1,
      [row ? "ArrowRight" : "ArrowDown"]: at + 1 }[e.key];
    if (!Number.isInteger(next)) return;
    e.preventDefault();
    list[(next + list.length) % list.length].focus();
  });
  $("side-toggle").addEventListener("click", togglePanel);
  $("side-expand").addEventListener("click", togglePanel);
  splitter($("split"), {
    min: SIDE_MIN, max: SIDE_MAX,
    reset: defaultWidth,
    read: () => $("panel").getBoundingClientRect().width,
    commit: (width) => setPref("sideW", { ...pref("sideW"), [SECTION[state.view] || "ask"]: width }),
  });
  document.addEventListener("keydown", (e) => {
    // `code`, not `key`: the shortcut also works while a Korean keyboard is on.
    if (e.code !== "KeyB" || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.defaultPrevented ||
        e.isComposing || e.keyCode === 229 || !state.id || document.querySelector("dialog[open]:not(#drawer)")) return;
    if (e.target.closest?.("input,textarea,[contenteditable]") && e.target.id !== "question") return;
    e.preventDefault();
    togglePanel();
  });
  document.addEventListener("keydown", tabKey);
  addEventListener("storage", (e) => {
    if (e.key !== UI_KEY && e.key !== null) return;
    applyDensity();
    applySyntax(true);
    applyKeywords(true);
    settings.syncKeywords();
    applyKinds();
    applyAdvanced();
    paintLayout();
    tabsElsewhere();
  });
  document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
  wide.addEventListener("change", reshape);
  desktopFits.addEventListener("change", reshape);
  shortSide.addEventListener("change", paintShell);
  darkSystem.addEventListener("change", applyTheme);
  matchMedia("(min-width: 1280px)").addEventListener("change", paintShell);
  addEventListener("hashchange", () => { if (!location.hash.startsWith("#/")) return; route().catch(fail); });
  bz.watchHidden();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || state.ended) return;
    arrived = false;
    paintTitle();
    refresh();
    if (state.view === "wiki") reloadTree("wiki");  // a change made in another window that this one missed
    else if (state.view === "dash") reloadTree("dash");
    loadHub();  // another window may have turned the mode on or off
    schedule();
  });
  channel?.addEventListener("message", (e) => {
    if (e.data?.job) { refreshJobs(e.data.project); return; }
    if (e.data?.project !== state.id) return;
    if (e.data.related) reloadRelated(e.data.related.cid, e.data.related.scope).catch(fail);
    else if (e.data.tabs) tabsElsewhere();
    else if (e.data.tree) reloadTree(e.data.tree);
    else refresh();
  });
}

async function start() {
  setApp(app);
  const [gate, prefs] = await Promise.all([storage.fetchStatus().catch(() => null), uiprefs.sync()]);
  takePrefs(prefs);
  if (gate?.data?.setup) {  // no usable workspace: nothing else of the page works
    state.status = gate;
    storage.setupScreen(gate);
    return;
  }
  if (gate?.data?.moving) {  // a move is running (started in another tab or window): only its progress
    state.status = gate;
    storage.movingScreen(gate.data.boot);
    return;
  }
  buildSlots();
  initJobs(app);  // the AI jobs of every page (aijobs.js): before the screens that register their kinds
  for (const module of [...Object.values(modules), explorer]) module.init(app);
  syncwork.init(app);  // the banner of the data views and the list of what waits for the sync to end
  jobs.init(app);  // the 작업 chip of every page
  onJobs(() => paintTitle());  // '… ' in the tab title while a job works, '● ' when its result waits (after jobs.init: it reads its state)
  account.init(app);  // the offer of an earlier askdb's places, the account folder, the settings backup
  width.init(app);  // 본문 너비 (layout.css)
  keyscroll.init(app);  // PageUp/PageDown/Home/End in the reading regions
  $("sb-jobs").after(semantic.indicator(app));  // AI 검색 색인 중 N%, only while it runs
  $("sb-run").after(eta.indicator(app));  // 예상 시간 of what runs now (progress.py)
  resetProject();
  advancedDrawn = advanced();
  stowAdvanced();
  applyMode();
  applyTheme();
  applyKeywords();
  wire();
  placeExplorer();
  try {
    await Promise.all([loadStatus(), loadHub()]);
    await route();
  } catch (error) {
    fail(error);
  }
  lookForLegacy();
}

start();
