// State, requests, routing, polling and the shell around the views.
import { h, icon, fill, btn, busy, callout, openDialog, toast, when } from "./ui.js";
import * as ask from "./ask.js";
import * as sources from "./sources.js";
import * as review from "./review.js";
import * as sql from "./sql.js";
import * as settings from "./settings.js";

const MODE_KEY = "askdb.mode";
const THEME_KEY = "askdb.theme";
const VIEWS = { ask: "질문", sources: "자료", review: "기준", sql: "SQL", settings: "설정" };
const modules = { ask, sources, review, sql, settings };
const NAME = /^[A-Za-z0-9가-힣_-]{1,64}$/;
const LOST = "서버와 연결이 끊겼습니다. 터미널에서 askdb web 이 실행 중인지 확인하세요.";

const $ = (id) => document.getElementById(id);
const wide = matchMedia("(min-width: 1024px)");
const darkSystem = matchMedia("(prefers-color-scheme: dark)");

const state = { status: null, id: null, view: null, mode: "app", lost: false, ended: false, error: null, turn: 0 };
let timer = null;

function resetProject() {
  Object.assign(state, {
    project: null, review: null, reviewError: null, rules: [],
    chat: { entries: [], running: null, busy: null },
    meta: { stamp: null, tables: [], counts: null },
    justSynced: false, error: null,
  });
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
const loadChat = () => load("chat", "/chat");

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
  const banner = $("banner");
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
  const head = document.querySelector(`#v-${state.view} > .viewhead`);
  if (head && head.nextElementSibling !== banner) head.after(banner);
}

async function retry() {
  try {
    await loadStatus();
    if (state.id) await Promise.all([loadProject(), loadChat()]);
    if (state.id) await Promise.all([loadMeta(), loadReview()]);
    render();
    schedule();
  } catch (error) {
    fail(error);
  }
}

// --- shell --------------------------------------------------------------------------------------

function paintShell() {
  if (state.ended) return;
  const projects = state.status?.projects || [];
  const select = $("project");
  const ids = projects.map((p) => p.id);
  if (select.dataset.ids !== ids.join("\n")) {
    select.dataset.ids = ids.join("\n");
    fill(select, ids.map((id) => h("option", { value: id }, id)));
  }
  if (state.id) select.value = state.id;
  const none = !projects.length;
  document.querySelector(".projectrow").hidden = none;
  $("tabs").hidden = none;
  $("side-status").hidden = none;
  $("status").hidden = none || state.mode !== "app";

  const ai = state.status?.ai;
  const syncing = state.project?.busy === "sync";
  const warehouse = state.project?.warehouse;
  const aiLine = !ai ? "AI 확인 중" : ai.ready ? "AI 연결됨" : "AI 연결 필요";
  const which = ai?.label ? `${ai.label} · ${ai.model_label}` : "";
  const syncLine = syncing ? "동기화 중…" : warehouse?.exists ? `${when(warehouse.synced_at)} 동기화` : "아직 동기화 안 함";

  for (const link of $("tabs").children) {
    const view = link.dataset.view;
    link.href = hashOf(state.id || "", view);
    if (view === state.view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    const badge = link.querySelector(".badge");
    let text = "", cls = "", name = null;
    if (view === "review" && undecided()) {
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
    if (name) link.setAttribute("aria-label", name);
    else link.removeAttribute("aria-label");
  }

  const dot = () => h("span", { class: ai?.ready ? "dot" : "dot warn", "aria-hidden": "true" });
  fill($("side-status"),
    h("button", { type: "button", "data-key": "side-ai", onclick: () => go("settings") },
      dot(), h("span", null, aiLine, which && h("span", { class: "sub" }, which))),
    h("button", { type: "button", "data-key": "side-sync", onclick: () => go("sources") }, icon("sync"), h("span", null, syncLine)));
  const status = $("status");
  fill(status, dot());
  status.setAttribute("aria-label", [aiLine, which, syncLine, "설정 열기"].filter(Boolean).join(", "));

  document.title = state.view && state.id ? `${VIEWS[state.view]} · ${state.id} · askdb` : "askdb";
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

// --- routing ------------------------------------------------------------------------------------

const hashOf = (id, view) => `#/${encodeURIComponent(id)}${view ? `/${view}` : ""}`;

function parseHash() {
  const match = /^#\/([^/]+)(?:\/([a-z]+))?$/.exec(location.hash);
  if (!match) return {};
  try {
    return { id: decodeURIComponent(match[1]), view: Object.hasOwn(VIEWS, match[2]) ? match[2] : null };
  } catch {
    return {};
  }
}

function go(view, id = state.id) {
  const target = hashOf(id, view);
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
  render();
  try {
    await Promise.all([loadProject(), loadChat()]);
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
  let { id, view } = parseHash();
  if (!ids.includes(id)) [id, view] = [ids[0], null];
  if (id !== state.id || !state.project) {
    if (id !== state.id || state.error) {
      state.view = view || state.view || "sources";  // where the skeleton shows
      await open(id);
    } else {
      return;  // still loading; the load in flight finishes the routing
    }
    const now = parseHash();
    if (now.id && now.id !== id && ids.includes(now.id)) return;
    view = now.id === id ? now.view : view;
  }
  view = view || (state.project?.warehouse.exists ? "ask" : "sources");
  if (location.hash !== hashOf(id, view)) history.replaceState(null, "", hashOf(id, view));
  enter(view);
}

function enter(view) {
  const changed = view !== state.view || first;
  if (view !== state.view) {
    modules[state.view]?.leave?.();
    failure = null;
    $("tip").style.display = "none";
  }
  state.view = view;
  render();
  modules[view].enter?.();
  if (view === "review" && state.project) loadReview().then(() => state.view === "review" && review.paint());  // the file may have changed
  if (changed && !first) $("main").focus({ preventScroll: true });
  first = false;
  schedule();
}

// --- polling, only while something runs ---------------------------------------------------------

const working = () => state.lost || state.project?.busy === "sync" || state.chat?.busy === "ask" || settings.testing();

function schedule() {
  if (!timer && !state.ended && working()) timer = setTimeout(tick, state.lost ? 5000 : 1000);
}

async function tick() {
  const turn = state.turn;
  const left = () => turn !== state.turn;  // another project was opened meanwhile
  try {
    if (state.lost) await retry();
    if (!left() && state.project?.busy === "sync") {
      await loadProject();
      if (left()) { /* nothing of the old project is left to paint */ }
      else if (state.project.busy !== "sync") await synced();
      else {
        paintShell();
        if (state.view === "sources") sources.progress();
        if (state.view === "ask") ask.paint();
      }
    }
    if (!left() && state.chat?.busy === "ask") {
      await loadChat();
      // A question can withdraw the proof, so look at the AI connection again when it ends.
      if (state.chat.busy !== "ask") await loadStatus();
      paintShell();
      if (state.view === "ask") ask.paint();
    }
    if (settings.testing()) await settings.poll();
  } catch (error) {
    if (!state.lost) fail(error);
  }
  timer = null;
  schedule();
}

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
  return h("ol", { class: "card steps", "aria-label": "시작하는 순서" }, steps.map((s, i) =>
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
  document.documentElement.setAttribute("data-mode", state.mode);
  document.documentElement.toggleAttribute("data-forced", !!mode);
  for (const radio of document.querySelectorAll("input[data-choice=mode]")) radio.checked = radio.value === (mode || "auto");
}

function applyTheme() {
  document.documentElement.setAttribute("data-theme", theme || (darkSystem.matches ? "dark" : "light"));
  for (const radio of document.querySelectorAll("input[data-choice=theme]")) radio.checked = radio.value === (theme || "auto");
}

function chooseMode(value) {
  mode = value === "auto" ? null : value;
  try {
    if (mode) localStorage.setItem(MODE_KEY, mode);
    else localStorage.removeItem(MODE_KEY);
  } catch {
    // Storage is unavailable: the choice lasts until the page is closed.
  }
  applyMode();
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
  loadStatus, loadProject, loadChat, loadMeta, loadReview, when,
  openSql: (text) => { sql.load(text); go("sql"); },
  go, fail, render, paintShell, schedule,
  chooseMode, chooseTheme, choices: () => ({ mode: mode || "auto", theme: theme || "auto" }),
};

async function start() {
  for (const module of Object.values(modules)) module.init(app);
  resetProject();
  applyMode();
  applyTheme();
  $("mode").addEventListener("change", (e) => chooseMode(e.target.value));
  wide.addEventListener("change", () => { applyMode(); render(); });
  darkSystem.addEventListener("change", applyTheme);
  $("project").addEventListener("change", (e) => { location.hash = hashOf(e.target.value, null); });
  $("new").addEventListener("click", newProject);
  $("status").addEventListener("click", () => go("settings"));
  $("tabs").addEventListener("click", (e) => {
    const link = e.target.closest("a");
    if (link && link.getAttribute("href") === location.hash) { e.preventDefault(); route(); }
  });
  document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
  addEventListener("hashchange", () => { if (!location.hash.startsWith("#/")) return; route().catch(fail); });
  try {
    await loadStatus();
    await route();
  } catch (error) {
    fail(error);
  }
}

start();
