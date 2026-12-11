"use strict";
// Everything from the server reaches the page as text nodes or attributes, never as markup.
const MODE_KEY = "askdb.mode";
const $ = (id) => document.getElementById(id);
const wide = matchMedia("(min-width: 1024px)");
const STAGES = { pull: "소스 가져오기", crawl: "사이트 수집", load: "파일 적재", model: "모델·프로파일 생성", swap: "웨어하우스 교체", done: "완료", log: "로그" };
const VIEWS = ["sources", "chat", "review", "sql"];
const STEP_STATES = { wait: "대기", run: "진행 중", ok: "통과", fail: "실패", skip: "건너뜀" };

const state = { mode: "app", view: "sources", creating: false, id: null, status: null, test: null };
let timer = null, testTimer = null, ended = false;

function resetProject() {
  Object.assign(state, {
    project: null, review: null, chat: { entries: [], running: null, busy: null },
    selected: null, queriesOpen: false, runs: {}, pull: null, sqlResult: null,
  });
}

function h(tag, attrs, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else element.setAttribute(key, value === true ? "" : value);
  }
  element.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return element;
}

const fill = (id, ...children) => $(id).replaceChildren(...children.flat(Infinity).filter(Boolean));

// --- requests ---------------------------------------------------------------------------------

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
    throw new Error("서버에 연결할 수 없습니다. 터미널에서 askdb web 이 실행 중인지 확인하세요.");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    ended = true;
    clearTimeout(timer);
    document.body.replaceChildren(h("p", { class: "box" }, "세션이 끝났습니다. 터미널에 표시된 주소로 다시 여세요."));
  }
  if (!response.ok) {
    throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { code: data.code, snippet: data.snippet });
  }
  return data;
}

const base = () => `/api/projects/${encodeURIComponent(state.id)}`;

function notify(error) {
  if (ended) return;
  $("notice").hidden = !error;
  fill("notice", error && error.message, error && error.snippet && h("pre", null, error.snippet));
}

// Runs one user action: its button stays disabled until the request is back.
async function act(button, work) {
  notify(null);
  if (button) button.disabled = true;
  try {
    await work();
  } catch (error) {
    notify(error);
  } finally {
    if (button) button.disabled = false;
    if (!ended) { paintChrome(); paintControls(); schedule(); }
  }
}

function button(label, work, attrs) {
  return h("button", { type: "button", ...attrs, onclick: (e) => act(e.currentTarget, work) }, label);
}

async function loadStatus() {
  state.status = await api("/api/status");
}

// Fetches one part of the open project; a reply for a project left meanwhile is dropped.
async function load(part, path) {
  const id = state.id;
  const data = await api(base() + path);
  if (id === state.id) state[part] = data;
}

const loadProject = () => load("project", "");
const loadReview = () => load("review", "/review");

async function loadChat() {
  const before = state.chat.entries.map((e) => e.id).join();
  await load("chat", "/chat");
  const entries = state.chat.entries;
  const changed = entries.map((e) => e.id).join() !== before;
  if (changed) state.selected = entries.length ? entries[entries.length - 1].id : null;
  return changed;
}

async function openProject(id) {
  state.id = id;
  state.creating = false;
  resetProject();
  for (const form of ["add", "new-form"]) $(form).reset();
  typeChanged("folder");
  $("question").value = $("sql").value = "";
  paint();
  if (!id) return;
  await Promise.all([loadProject(), loadChat(), loadReview().catch(notify)]);
  paint();
  schedule();
}

// --- polling, only while something runs -------------------------------------------------------

const running = () => (state.project && state.project.busy === "sync") || state.chat.busy === "ask";

function schedule() {
  if (!timer && !ended && running()) timer = setTimeout(tick, 1000);
}

async function tick() {
  try {
    if (state.project && state.project.busy === "sync") {
      await loadProject();
      if (state.project.busy !== "sync") {
        await Promise.all([loadStatus(), loadReview()]);
        paint();
      } else {
        paintProgress();
      }
    } else if (state.chat.busy === "ask") {
      const changed = await loadChat();
      if (changed) paintChat(); else paintRunning();
      // A question can withdraw the proof, so look at the AI connection again when it ends.
      if (state.chat.busy !== "ask") { await loadStatus(); paintChrome(); paintAi(); }
      paintControls();
    }
  } catch (error) {
    notify(error);
  }
  timer = null;
  schedule();
}

// --- shared pieces ----------------------------------------------------------------------------

const when = (iso) => (iso ? iso.replace("T", " ").slice(0, 16) : "없음");

function cell(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return value.toLocaleString(undefined, { maximumFractionDigits: 10 });
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function table(result) {
  return [
    h("div", { class: "scroll", tabindex: "0" }, h("table", null,
      h("thead", null, h("tr", null, result.columns.map((c) => h("th", null, c)))),
      h("tbody", null, result.rows.map((row) =>
        h("tr", null, row.map((v) => h("td", { class: typeof v === "number" ? "n" : null }, cell(v)))))))),
    h("p", { class: "muted" }, `${result.rows.length}행${result.truncated ? " (일부만 표시)" : ""}`),
  ];
}

// A table that turns into one card per row in app mode.
function cards(headings, rows) {
  return h("div", { class: "scroll plain" }, h("table", { class: "cards" },
    h("thead", null, h("tr", null, headings.map((t) => h("th", null, t)))),
    h("tbody", null, rows.map((cells) => h("tr", null, cells.map((content, i) =>
      h("td", { "data-label": headings[i] || null, class: headings[i] ? null : "actions" }, content)))))));
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    throw new Error("복사하지 못했습니다. 직접 선택해 복사하세요.");
  }
}

// --- header, banner, AI panel -----------------------------------------------------------------

function paintChrome() {
  const projects = state.status ? state.status.projects : [];
  fill("project", projects.map((p) => h("option", { value: p.id }, p.id)));
  $("project").value = state.id || "";
  $("project").hidden = !projects.length;
  const ai = state.status && state.status.ai;
  $("ai").textContent = !ai ? "AI 확인 중" : ai.ready ? "AI 연결됨" : "AI 연결 필요";
  $("destination").textContent = (ai && ai.destination) || "";
  const warehouse = state.project && state.project.warehouse;
  $("synced").textContent = warehouse ? `마지막 동기화 ${when(warehouse.synced_at)}` : "";

  const stale = warehouse && warehouse.stale && state.project.busy !== "sync";
  $("banner").hidden = !stale;
  if (stale) {
    fill("banner", h("span", null, "대상/정의가 바뀌었습니다. 동기화하면 반영됩니다."),
      button("동기화", async () => { show("sources"); await startSync(); }));
  }
  const create = state.creating || (state.status && !projects.length);
  for (const view of VIEWS) $(`v-${view}`).hidden = create || state.view !== view;
  $("v-new").hidden = !create;
  $("new-cancel").hidden = !projects.length;
  for (const tab of $("tabs").children) {
    if (tab.getAttribute("data-view") === state.view && !create) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
}

function paintAi() {
  const ai = state.status && state.status.ai;
  const hint = state.project && state.project.mcp_hint;
  const test = state.test;
  fill("ai-panel",
    h("p", null, !ai ? "AI 확인 중" : ai.ready ? `${ai.label} · ${ai.model_label}` : ai.reason),
    ai && ai.ready && h("p", { class: "muted" }, ai.destination),
    h("p", { class: "muted" }, "연결 테스트는 모델에 짧은 요청을 한 번 보냅니다(연습용 데이터). 인증 없이도 대상 추가·동기화·검수·SQL은 사용할 수 있습니다."),
    h("div", { class: "row" },
      button("연결 테스트", startTest, { disabled: test && test.running }),
      test && test.report && button("진단 결과 복사", () => copy(test.report)),
      button("다시 확인", async () => { await loadStatus(); paintAi(); })),
    test && h("ul", { "aria-live": "polite" }, test.steps.map((s) =>
      h("li", null, `${s.code} ${s.label} — ${STEP_STATES[s.state]}`,
        s.state === "fail" && h("p", { class: "error" }, s.hint)))),
    test && test.error && h("p", { class: "error" }, test.error),
    test && test.result && test.result.error && h("p", { class: "error" }, test.result.error),
    test && test.result && test.result.ok && h("p", null, "연결을 확인했습니다. 이제 질문할 수 있습니다."),
    hint && [h("p", { class: "muted" }, "다른 AI 도구에 MCP로 연결:"), h("code", null, hint),
      h("div", { class: "row" }, button("복사", () => copy(hint)))]);
}

// --- connection test --------------------------------------------------------------------------

async function loadTest() {
  state.test = await api("/api/settings/test");
  paintAi();
}

function pollTest() {
  if (testTimer || ended || !(state.test && state.test.running)) return;
  testTimer = setTimeout(async () => {
    try {
      await loadTest();
      if (!state.test.running) {
        await loadStatus();
        paintChrome(); paintAi(); paintOutcome(); paintControls();
      }
    } catch (error) {
      notify(error);
    }
    testTimer = null;
    pollTest();
  }, 1000);
}

async function startTest() {
  await api("/api/settings/test", "POST");
  await loadTest();
  pollTest();
}

function show(view) {
  state.view = view;
  state.creating = false;
  paintChrome();
}

// --- sources and sync -------------------------------------------------------------------------

async function sourcesChanged() {
  await Promise.all([loadProject(), loadStatus()]);
  paintSources();
}

function typeChanged(kind) {
  $("verify-row").hidden = kind === "folder";
  $("site-row").hidden = $("site-note").hidden = kind !== "site";
  $("include-row").hidden = kind === "site";
}

function paintSources() {
  const sources = state.project ? state.project.sources : [];
  fill("source-list", !sources.length && h("p", { class: "muted" }, "아직 대상이 없습니다. 추가한 뒤 동기화하세요."),
    sources.map((s) => h("div", { class: "box source" },
      h("strong", null, s.name), " ",
      h("span", { class: "badge" }, { folder: "폴더", github: "GitHub", site: "웹사이트" }[s.type] || s.type),
      h("p", null, s.path || s.url),
      s.type === "site" && h("p", { class: "muted" },
        `${s.max_pages === 1 ? "이 페이지만" : `최대 ${s.max_pages}쪽`}${s.network === "private" ? " · 내부망" : ""}`),
      s.include && h("p", { class: "muted" }, `포함: ${[].concat(s.include).join(", ")}`),
      s.exclude && h("p", { class: "muted" }, `제외: ${[].concat(s.exclude).join(", ")}`),
      button("제거", async () => {
        if (!confirm(`대상 '${s.name}' 을 제거할까요? 원본 파일은 지우지 않습니다.`)) return;
        await api(`${base()}/sources/${encodeURIComponent(s.name)}`, "DELETE");
        await sourcesChanged();
      }, { "data-lock": "sync" }))));
}

async function startSync() {
  await api(`${base()}/sync`, "POST", { pull: !$("no-pull").checked });
  state.pull = null;
  await loadProject();
  paint();
}

function paintProgress() {
  const sync = state.project && state.project.sync;
  if (!sync || !sync.started_at) return fill("progress");
  const events = sync.events;
  const last = (stage) => events.filter((e) => e.stage === stage).pop();
  state.pull = last("pull") || state.pull;
  const now = events.filter((e) => e.stage !== "log").pop();
  const files = last("load");
  const pages = last("crawl");
  const crawling = sync.running && now && now.stage === "crawl";
  const logs = events.filter((e) => e.stage === "log").slice(-5);
  fill("progress",
    h("p", null, sync.running ? `진행 중: ${now ? STAGES[now.stage] || now.stage : "시작"}` :
      sync.cancelled ? "중지했습니다." : sync.error ? "실패했습니다." : "완료했습니다."),
    sync.running && state.pull && h("p", { class: "muted" }, `소스 ${state.pull.i}/${state.pull.n} (${state.pull.source})`),
    crawling && [
      h("p", { class: "muted" }, `페이지 ${pages.done}/최대 ${pages.total} (${pages.source})`),
      h("progress", { value: pages.done, max: Math.max(1, pages.total) })],
    sync.running && !crawling && files && [
      h("p", { class: "muted" }, `파일 ${files.done}/${files.total}`),
      h("progress", { value: files.done, max: Math.max(1, files.total) })],
    logs.length > 0 && h("pre", null, logs.map((e) => e.message).join("\n")),
    sync.error && h("pre", { class: "error" }, sync.error));
}

function paintOutcome() {
  const project = state.project, review = state.review;
  const stats = project && project.sync.result;
  const idle = !project || project.busy !== "sync";
  const ready = state.status && state.status.ai.ready;
  const skipped = review ? review.skipped : { rows: [], truncated: false };
  const total = `${skipped.rows.length}${skipped.truncated ? "+" : ""}`;
  fill("outcome",
    idle && stats && [
      h("p", null, `테이블 ${stats.tables} · 문서 ${stats.docs} · 조인 ${stats.joins} · 지표 ${stats.metrics} · 문제 ${stats.problems.length} · 제외 ${stats.skipped}`),
      ready ? button("질문하러 가기", async () => show("chat"), { class: "primary" })
        : h("p", { class: "muted" }, "검수·SQL은 지금 사용할 수 있습니다.")],
    review && review.problems.length > 0 && [h("h3", null, "문제"), h("ul", null, review.problems.map((p) => h("li", null, p)))],
    skipped.rows.length > 0 && [
      h("h3", null, `제외 항목 (전체 ${total}건 중 ${Math.min(200, skipped.rows.length)}건)`),
      table({ columns: ["source", "path", "reason"], rows: skipped.rows.slice(0, 200).map((r) => [r.source, r.path, r.reason]) })]);
}

// --- chat -------------------------------------------------------------------------------------

function details(entry) {
  const chart = h("div", { class: "chart" });
  if (entry.chart) drawChart(chart, $("tip"), entry.chart);
  return [
    chart,
    entry.result && table(entry.result),
    entry.sql && [h("h3", null, "SQL"), h("pre", null, entry.sql), h("div", { class: "row" },
      button("복사", () => copy(entry.sql)),
      button("SQL 탭에서 열기", async () => { $("sql").value = entry.sql; show("sql"); }))],
    entry.queries.length > 0 && h("details", null, h("summary", null, `탐색 쿼리 ${entry.queries.length}개`),
      entry.queries.map((q) => h("pre", null, q))),
    h("p", { class: "muted" }, `${when(entry.at)} · 토큰 입력 ${cell(entry.tokens.in)} / 출력 ${cell(entry.tokens.out)}`),
    entry.artifact && h("p", { class: "muted" }, `리포트: ${entry.artifact}`),
  ];
}

function select(id) {
  state.selected = state.mode === "app" && state.selected === id ? null : id;
  paintChat();
}

function paintChat() {
  $("tip").style.display = "none";
  const inline = state.mode === "app";
  fill("log", state.chat.entries.map((entry) => {
    const open = entry.id === state.selected;
    return h("article", { class: open ? "entry selected" : "entry" },
      h("button", { type: "button", class: "question", "aria-expanded": inline ? String(open) : null,
        "aria-pressed": inline ? null : String(open), onclick: () => select(entry.id) }, entry.question),
      h("div", { onclick: () => { if (!String(getSelection())) select(entry.id); } },
        entry.text && h("p", { class: "answer" }, entry.text),
        entry.assumptions.length > 0 && h("p", { class: "muted" }, `가정: ${entry.assumptions.join(" / ")}`),
        entry.clarification && h("p", { class: "box" }, `확인 요청: ${entry.clarification}`),
        entry.error && h("p", { class: "error" }, entry.error)),
      inline && open && h("div", { class: "details" }, details(entry)));
  }));
  const chosen = state.chat.entries.find((e) => e.id === state.selected);
  fill("panel", !inline && (chosen
    ? [chosen.error && h("p", { class: "error" }, chosen.error), details(chosen)]
    : h("p", { class: "muted" }, "답을 선택하면 차트·표·SQL이 여기에 보입니다.")));
  paintRunning();
}

function paintRunning() {
  const now = state.chat.running;
  fill("running", now && [
    h("p", { class: "question" }, now.question),
    h("details", { open: state.queriesOpen, ontoggle: (e) => { state.queriesOpen = e.target.open; } },
      h("summary", null, `쿼리 ${now.queries.length}개 실행 중`), now.queries.map((q) => h("pre", null, q)))]);
}

async function send() {
  const question = $("question").value.trim();
  if (!question || $("send").disabled) return;
  await act($("send"), async () => {
    await api(`${base()}/chat`, "POST", { question });
    $("question").value = "";
    await loadChat();
    paintChat();
  });
}

// --- review -----------------------------------------------------------------------------------

// Whether the file says something the warehouse does not show yet.
function pending(file, warehouse) {
  if (file === null || warehouse === "broken") return false;
  return file === "rejected" ? warehouse !== null : file !== warehouse;
}

function decision(file, warehouse) {
  return [file === null ? "-" : file, " ", pending(file, warehouse) && h("span", { class: "badge" }, "다음 동기화에 반영")];
}

async function edit(kind, body) {
  try {
    await api(`${base()}/review/${kind}`, "POST", { ...body, sha: state.review.overrides.sha });
  } finally {
    await Promise.all([loadReview(), loadProject()]);
    paintReview();
  }
}

function paintReview() {
  const data = state.review;
  if (!data) return fill("review");
  const lock = { "data-lock": data.overrides.editable ? "sync" : "always" };
  const joins = data.joins.map((j) => [
    `${j.left} → ${j.right}`, j.relationship,
    j.match_ratio === null ? "-" : `${(j.match_ratio * 100).toFixed(1)}%`,
    j.warehouse_status || "-", decision(j.file_status, j.warehouse_status),
    [["승인", "reviewed"], ["반려", "rejected"]].map(([label, status]) =>
      button(label, () => edit("joins", { left: j.left, right: j.right, status }), lock))]);
  const metrics = data.metrics.map((m) => [
    h("strong", null, m.name), m.description || "-", h("pre", null, m.sql || ""),
    m.error ? h("span", { class: "error" }, m.error) : "-",
    [m.warehouse_status || "-", " / ", decision(m.file_status, m.warehouse_status)],
    [button("실행해 보기", async () => {
      try {
        state.runs[m.name] = await api(`${base()}/sql`, "POST", { sql: m.sql || "" });
      } catch (error) {
        state.runs[m.name] = { error: error.message };
      }
      paintReview();
    }),
    [["승인", "reviewed"], ["반려", "rejected"], ["초안", "draft"]].map(([label, status]) =>
      button(label, () => edit("metrics", { name: m.name, status }), lock)),
    state.runs[m.name] && (state.runs[m.name].error
      ? h("p", { class: "error" }, state.runs[m.name].error) : table(state.runs[m.name]))]]);
  fill("review",
    h("p", { class: "muted" }, data.overrides.path),
    data.overrides.error && h("p", { class: "error" }, data.overrides.error),
    !data.warehouse && h("p", { class: "muted" }, "동기화하면 추정 조인과 지표 상태가 보입니다."),
    h("h2", null, "정의 문제"),
    data.problems.length ? h("ul", null, data.problems.map((p) => h("li", null, p))) : h("p", { class: "muted" }, "없음"),
    h("div", { class: "review-cols" },
      h("div", null, h("h2", null, `조인 ${joins.length}`),
        cards(["조인 (왼→오)", "관계", "일치율", "웨어하우스", "파일 결정", ""], joins)),
      h("div", null, h("h2", null, `지표 ${metrics.length}`),
        cards(["이름", "설명", "SQL", "오류", "웨어하우스 / 파일", ""], metrics))),
    h("h2", null, `검수 안 된 테이블 ${data.tables.length}`),
    cards(["테이블", "그레인", "상태", "행"], data.tables.map((t) => [t.table, t.grain, t.status, cell(t.rows)])));
  paintControls();
}

// --- SQL --------------------------------------------------------------------------------------

function paintSql() {
  const result = state.sqlResult;
  fill("sql-result", result && (result.error ? h("pre", { class: "error" }, result.error) : table(result)));
}

async function runSql() {
  const sql = $("sql").value.trim() || $("sql").placeholder;
  if ($("run").disabled || !state.id) return;
  await act($("run"), async () => {
    try {
      state.sqlResult = await api(`${base()}/sql`, "POST", { sql });
    } catch (error) {
      state.sqlResult = { error: error.message };
    }
    paintSql();
  });
}

// --- enabling, painting, mode -----------------------------------------------------------------

function paintControls() {
  const project = state.project;
  const syncing = !!project && project.busy === "sync";
  const asking = state.chat.busy === "ask";
  const why = !project || !project.warehouse.exists ? "먼저 대상을 추가하고 동기화하세요."
    : syncing ? "동기화 중입니다."
      : !(state.status && state.status.ai.ready) ? (state.status ? state.status.ai.reason : "AI 확인 중") : "";
  $("why").textContent = why;
  $("question").disabled = !!why;
  $("send").disabled = !!why || asking;
  $("stop").disabled = !asking;
  $("clear").disabled = asking;
  $("sync-start").disabled = !project || !!project.busy || !project.sources.length;
  $("sync-stop").disabled = !syncing;
  $("add").querySelector("button").disabled = !project || syncing;
  for (const b of document.querySelectorAll("[data-lock]")) {
    b.disabled = syncing || b.getAttribute("data-lock") === "always";
  }
}

function paint() {
  paintChrome();
  paintAi();
  paintSources();
  paintProgress();
  paintOutcome();
  paintChat();
  paintReview();
  paintSql();
  paintControls();
}

function modeChoice() {
  try {
    const value = localStorage.getItem(MODE_KEY);
    return value === "app" || value === "desktop" ? value : null;
  } catch {
    return null;
  }
}

let choice = modeChoice();

function applyMode() {
  state.mode = choice || (wide.matches ? "desktop" : "app");
  document.documentElement.setAttribute("data-mode", state.mode);
  document.documentElement.toggleAttribute("data-forced", !!choice);
  for (const radio of $("mode").querySelectorAll("input")) radio.checked = radio.value === (choice || "auto");
}

function chooseMode(value) {
  choice = value === "auto" ? null : value;
  try {
    if (choice) localStorage.setItem(MODE_KEY, choice);
    else localStorage.removeItem(MODE_KEY);
  } catch {
    // Storage is unavailable: the choice lasts until the page is closed.
  }
  applyMode();
  paintChat();
}

function listen() {
  $("mode").addEventListener("change", (e) => chooseMode(e.target.value));
  wide.addEventListener("change", () => { applyMode(); paintChat(); });
  $("project").addEventListener("change", (e) => act(null, () => openProject(e.target.value)));
  $("new").addEventListener("click", () => { state.creating = true; paintChrome(); });
  $("new-cancel").addEventListener("click", () => { state.creating = false; paintChrome(); });
  for (const tab of $("tabs").children) {
    tab.addEventListener("click", () => {
      notify(null);
      show(tab.getAttribute("data-view"));
      // The file may have been edited by hand since the last look.
      if (state.view === "review" && state.id) act(null, async () => { await loadReview(); paintReview(); });
    });
  }
  $("ai").addEventListener("click", () => {
    $("ai-panel").hidden = !$("ai-panel").hidden;
    $("ai").setAttribute("aria-expanded", String(!$("ai-panel").hidden));
    paintAi();
    if (!$("ai-panel").hidden) act(null, async () => { await loadStatus(); await loadTest(); pollTest(); });
  });
  $("new-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = e.target.elements.name.value.trim();
    act(e.submitter, async () => {
      await api("/api/projects", "POST", { name });
      await loadStatus();
      state.view = "sources";
      await openProject(name);
    });
  });
  $("add").addEventListener("change", (e) => {
    if (e.target.name === "type") typeChanged(e.target.value);
  });
  $("add").addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target, fields = form.elements;
    const list = (text) => text.split(",").map((p) => p.trim()).filter(Boolean);
    act(e.submitter, async () => {
      const site = fields.type.value === "site";
      await api(`${base()}/sources`, "POST", {
        type: fields.type.value, target: fields.target.value.trim(), name: fields.name.value.trim(),
        exclude: list(fields.exclude.value), verify: fields.verify.checked,
        ...(site ? { max_pages: Number(fields.max_pages.value) } : { include: list(fields.include.value) }),
      });
      form.reset();
      typeChanged("folder");
      await sourcesChanged();
    });
  });
  $("sync-start").addEventListener("click", (e) => act(e.currentTarget, startSync));
  $("sync-stop").addEventListener("click", (e) => act(e.currentTarget, () => api(`${base()}/sync/cancel`, "POST")));
  $("send").addEventListener("click", send);
  $("question").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    send();
  });
  $("stop").addEventListener("click", (e) => act(e.currentTarget, async () => {
    await api(`${base()}/chat/cancel`, "POST");
    await loadChat();
    paintChat();
  }));
  $("clear").addEventListener("click", (e) => act(e.currentTarget, async () => {
    await api(`${base()}/chat`, "DELETE");
    await loadChat();
    paintChat();
  }));
  $("run").addEventListener("click", runSql);
  $("sql").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runSql(); }
  });
}

resetProject();
applyMode();
listen();
paint();
act(null, async () => {
  await loadStatus();
  const first = state.status.projects[0];
  await openProject(first ? first.id : null);
});
