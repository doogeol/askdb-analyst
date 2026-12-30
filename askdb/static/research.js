// 딥리서치: a long, planned investigation of one wide question, answered with a report (an entry of the
// conversation). The switch sits in the composer's control row; the cards of the investigations of the open
// conversation stand after its entries; a report entry gets an outline, its sources and two actions.
// Everything from the server is drawn as text; links to the web go through app.openExternal.
import * as connections from "./connections.js";
import * as formats from "./writing.js";
import * as wikisend from "./wikisend.js";
import { h, icon, fill, btn, busy, callout, confirmDialog, openDialog, iconButton, toast, num, bytes, when,
  stepper, summary, downloadFrom, copyOrShow } from "./ui.js";
import * as perfline from "./perfline.js";

const PLACEHOLDER = "조사할 질문을 적어 주세요 (넓고 어려운 질문에 긴 보고서로 답합니다)";
const FOLLOW = "보고서에 이어서 물어보세요";
const SCOPES = [["docs", "내 자료"], ["wiki", "위키"], ["web", "실시간 웹"], ["sql", "데이터베이스"]];
const SCOPE = Object.fromEntries(SCOPES);
const KINDS = { doc: "자료", wiki: "위키", web: "웹", sql: "SQL" };
const Q_WORDS = { pending: "대기", running: "조사 중", done: "완료", failed: "실패", stopped: "중지", skipped: "건너뜀" };
const Q_TONE = { running: "info", done: "good", failed: "crit", stopped: "warn", skipped: "warn" };
const PHASES = { clarify: 0, plan: 0, research: 1, review: 2, write: 3, check: 4, done: 5 };
const LIVE = new Set(["running", "planning", "elsewhere"]);
const RESUMABLE = new Set(["stopped", "interrupted", "limit", "failed"]);
const POLL = 1500;
const AUTO = "알아서 다하기";
const AUTO_HELP = "전체 위임: 질문과 계획 확인 없이 끝까지 진행합니다. 가정은 보고서에 적힙니다";
const MIN_ROWS = 4, MAX_ROWS = 22;  // 4–16 planned, and up to 3 added by each of 2 review rounds (research.edit_plan)

// One set of cards and one switch for one question view. input: the composer's text box; after: the element the
// cards' box is placed after; paint: repaint the conversation view. Returns { toggle, on, paint, start, decorate }.
export function displayText(entry) {
  const marks = entry.report_layout?.items || [];
  if ((!marks.length && !entry.writing_headings) || (entry.edited_at && !entry.currentWriting)) return entry.text;
  const lines = entry.text.split(/\r\n?|\n/);
  for (const [row, label] of Object.entries(entry.writing_headings || {})) {
    if (lines[row] != null) lines[row] = "## " + label;
  }
  for (const mark of marks) {
    const line = lines[mark.line];
    if (line == null) continue;
    if (mark.kind === "section") lines[mark.line] = "#".repeat(mark.level) + " " + mark.label;
    else lines[mark.line] = "**" + mark.label + "**\n\n" + line;
  }
  return lines.join("\n");
}

export function outlineOpen(kept, roomy) {
  return typeof kept === "boolean" ? kept : !!roomy;
}

export function create(app, { input, after, choice, saveTabChoice, modeChanged, paint: repaint }) {
let box, toggle, autoButton, placeholder = "";
let auto = null, autoAsked = false;  // the person's 알아서 다하기 settings, as the server last said
let shownKey = "", asked = 0, poller = null, ticker = null, starting = false, followFor = null, drawnKey = "";
let items = [], settings = null, pressing = false;
const modes = new Map();       // cid -> the switch, as the server last said or as just pressed
const answers = new Map();     // rid -> typed answers to the clarifying questions
const drafts = new Map();      // rid -> the plan being edited: [{id?, text, scopes, expect}]
const problems = new Map();    // rid -> a refusal to show in its card
const opened = new Set();      // keys of <details> the reader opened (rounds, sources)
const ledgers = new Map();     // rid -> {count, sources} or a promise of them
const slots = new Set();       // the one-line chips above report entries
const clocks = [];             // [element, () => text] updated every second

// The cards' box is placed after `after` (the answer in the making), so that it never stands between it and
// the entries above.
function init() {
  placeholder = input.getAttribute("placeholder") || "";
  // perfline.js: a diagnosis line with a setting asks for it to be opened.
  document.addEventListener("askdb:open-setting", (e) => openSetting(e.detail?.which));
  box = h("div", { class: "rs-box", hidden: true });
  after.after(box);
  // A press in progress is never interrupted by a redraw: it waits for the button to be let go.
  box.addEventListener("pointerdown", () => { pressing = true; });
  addEventListener("pointerup", () => { if (pressing) { pressing = false; queueMicrotask(draw); } }, true);
  addEventListener("pointercancel", () => { pressing = false; }, true);
  toggle = h("button", { type: "button", class: "btn quiet small cbtn rs-toggle", "aria-pressed": "false",
    "aria-label": "딥리서치", "data-tip": "딥리서치: 넓은 질문을 계획을 세워 조사하고 긴 보고서로 답합니다", "data-key": "research",
    onclick: () => press().catch(app.fail),
    oncontextmenu: (e) => { e.preventDefault(); openSettings(); } },
  icon("book"), h("span", { class: "cb-lbl" }, "딥리서치"));
  autoButton = h("button", { type: "button", class: "btn quiet small cbtn rs-auto-toggle", "aria-pressed": "false", hidden: true,
    "aria-label": AUTO, "data-tip": AUTO_HELP, "data-key": "research-auto",
    onclick: () => pressAuto().catch(app.fail) },
  icon("spark"), h("span", { class: "cb-lbl" }, AUTO));
  const both = document.createDocumentFragment();  // 알아서 다하기 stands right after 딥리서치, shown while it is on
  both.append(toggle, autoButton);
  return both;
}

// The person's setting is read once; a press writes it and takes the answer.
async function loadAuto() {
  if (auto || autoAsked) return;
  autoAsked = true;
  try {
    auto = await app.api("/api/autopilot");
  } catch (error) {
    autoAsked = false;
    return;
  }
  paintToggle();
}

async function pressAuto() {
  const was = auto?.research === true;
  auto = { ...(auto || {}), research: !was };
  paintToggle();
  try {
    auto = await app.api("/api/autopilot", "PUT", { research: !was });
  } catch (error) {
    auto = { ...(auto || {}), research: was };
    throw error;
  } finally {
    paintToggle();
  }
}

const base = (project = app.state.id) => `${app.base(project)}/research`;
const rurl = (rid, project) => `${base(project)}/${encodeURIComponent(rid)}`;
const isReal = (cid) => !!cid && cid !== "new";

// Whether the send button starts an investigation in the open conversation.
function on() {
  const { cid } = app.state;
  if (!cid || !app.state.id) return false;
  if (cid === "new") return app.tabs.cache("new").research === true;
  return modes.get(cid) === true;
}

async function press() {
  const { cid } = app.state, project = app.state.id;
  if (!cid || !project) return;
  const next = !on();
  followFor = null;
  if (cid === "new") {
    app.tabs.cache("new").research = next;
  } else {
    modes.set(cid, next);
    paintToggle();
    try {
      const data = await app.api(`${base(project)}/mode`, "PUT", { chat: cid, on: next });
      modes.set(cid, data.mode === true);
    } catch (error) {
      modes.set(cid, !next);
      throw error;
    } finally {
      asked += 1;  // a listing on its way says what was before
    }
  }
  paintToggle();
  if (app.state.mode !== "app") input.focus({ preventScroll: true });
}

function paintToggle() {
  const pressed = on();
  const changed = toggle.getAttribute("aria-pressed") !== String(pressed);
  toggle.hidden = !app.state.id;
  toggle.setAttribute("aria-pressed", String(pressed));
  toggle.classList.toggle("on", pressed);
  if (!auto && !autoAsked && app.state.id) loadAuto();
  const delegated = auto?.research === true;
  autoButton.hidden = !app.state.id || !pressed;
  autoButton.setAttribute("aria-pressed", String(delegated));
  autoButton.classList.toggle("on", delegated);
  const wanted = pressed ? PLACEHOLDER : followFor === app.state.cid ? FOLLOW : placeholder;
  if (input.getAttribute("placeholder") !== wanted) input.setAttribute("placeholder", wanted);
  if (changed) modeChanged?.();
}

// --- loading --------------------------------------------------------------------------------------

function paint() {
  const { id, cid, view } = app.state;
  const key = `${id}|${cid}`;
  if (key !== shownKey) {
    shownKey = key;
    items = [];
    drawnKey = "";
    clearTimeout(poller);
    poller = null;
    if (followFor !== cid) followFor = null;
    if (isReal(cid) && id) load();
  } else if (view === "ask" && !poller && running() && isReal(cid)) {
    poller = setTimeout(load, POLL);
  }
  paintToggle();
  draw();
  paintSlots();
}

const running = () => items.some((v) => LIVE.has(v.status) || (v.status === "clarifying" && !v.clarify?.questions?.length));

async function load() {
  clearTimeout(poller);
  poller = null;
  const { id, cid } = app.state, key = shownKey, turn = ++asked;
  if (!id || !isReal(cid)) return;
  let data;
  try {
    data = await app.api(`${base(id)}?chat=${encodeURIComponent(cid)}`);
  } catch (error) {
    if (key !== shownKey) return;
    if (error.status !== 404) problems.set("", error);
    data = null;
  }
  if (key !== shownKey) return;
  if (data) {
    problems.delete("");
    const before = new Map(items.map((v) => [v.id, v.status]));
    items = Array.isArray(data.items) ? data.items : [];
    if (turn === asked) modes.set(cid, data.mode === true);
    if (data.settings) settings = data.settings;
    // A report came: the conversation is read again so that its entry is drawn.
    const done = items.some((v) => v.status === "done" && before.has(v.id) && before.get(v.id) !== "done");
    if (done) await app.loadChat().catch(app.fail);
  }
  paintToggle();
  draw();
  paintSlots();
  if (key === shownKey && app.state.view === "ask" && running() && !poller) poller = setTimeout(load, POLL);
}

function upsert(view) {
  if (!view || view.chat !== app.state.cid) return;
  const at = items.findIndex((v) => v.id === view.id);
  if (at < 0) items.push(view);
  else items[at] = view;
}

// The send button with the switch on (ask.js submit): the typed question becomes an investigation.
async function start(once = null) {
  const question = input.value.trim();
  if (!question || starting) return;
  const project = app.state.id, from = app.state.cid;
  const tab = app.tabs.cache(from);
  let cid = from;
  starting = true;
  try {
    if (cid === "new") {
      const made = await app.mutateChats(() => app.api(`${app.base(project)}/chats`, "POST",
        { type: "chat", parent: app.state.newParent ?? null, mode: "data" }));
      cid = made.node.id;
      modes.set(cid, true);
      if (app.state.id === project && app.state.cid === "new" && app.state.view === "ask") app.chatCreated(cid);
      await app.api(`${base(project)}/mode`, "PUT", { chat: cid, on: true });
      delete tab.research;
    }
    await saveTabChoice(project, cid, tab);
    const body = { chat: cid, question, autopilot: auto?.research === true };
    if (once) Object.assign(body, once);
    const consume = await formats.apply(app, project, from, cid, body);
    const data = await app.api(base(project), "POST", body);
    consume();
    if (tab.draft?.trim() === question) tab.draft = "";
    if (app.state.cid === cid && input.value.trim() === question) input.value = "";
    upsert(data.research);
  } catch (error) {
    app.fail(error);
  } finally {
    starting = false;
  }
  if (app.state.id !== project) return;
  if (app.state.cid === cid && isReal(cid)) await app.loadChat().catch(app.fail);
  if (app.state.cid === cid) await load();
  repaint();  // the thread follows its last line (ask.js): nothing else is scrolled, the window least of all
}

// One request of a card; the card shows a refusal.
async function act(button, rid, path, method = "POST", body) {
  const project = app.state.id;
  const work = async () => {
    try {
      const data = await app.api(`${rurl(rid, project)}${path}`, method, body);
      problems.delete(rid);
      if (data.research) upsert(data.research);
      return data;
    } catch (error) {
      problems.set(rid, error);
      return null;
    }
  };
  const data = button ? await busy(button, work) : await work();
  if (app.state.id !== project) return null;
  drawnKey = "";
  draw();
  if (data) load();
  return data;
}

// --- the cards ------------------------------------------------------------------------------------

const reported = (view) => view.status === "done" && view.entry
  && !view.plan?.questions?.some((q) => q.status === "failed")
  && (app.state.chat?.entries || []).some((e) => e.id === view.entry);

// What changes with every beat is not drawn again: the clocks read it (a button must not be replaced under a press).
// The server's watch list is diagnostic only. A quiet sub-question is still running, so it changes neither
// the card nor its actions. The clocks keep the other live values up to date.
const VOLATILE = new Set(["heartbeat", "updated_at", "size_bytes", "calls", "last_activity", "seconds", "web",
  "live", "parallel", "watch", "perf"]);
const latest = new Map();  // rid -> the newest view, for the clocks
const steady = (view) => ({ ...Object.fromEntries(Object.entries(view).filter(([k]) => !VOLATILE.has(k))),
  _live: !!view.live, _parallel: view.parallel ? [view.parallel.link || "", view.parallel.link_text || ""] : null,
  _perf: !!view.perf });

function draw() {
  const shown = items.filter((v) => v.chat === app.state.cid && !reported(v));
  for (const view of shown) latest.set(view.id, view);
  // what is typed is kept in `answers` and `drafts` and never redraws by itself (the caret would move)
  const key = JSON.stringify([shown.map(steady), [...opened], [...drafts].map(([k, rows]) => [k, rows.length]), [...problems].map(([k, e]) => [k, e.message]),
    [...ledgers].map(([k, l]) => [k, l.count ?? -1])]);
  if (key === drawnKey || pressing) return;
  drawnKey = key;
  clocks.length = 0;
  const focused = box.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  box.hidden = !shown.length && !problems.has("");
  fill(box, problems.has("") && callout("crit", h("p", { class: "message" }, problems.get("").message),
    { head: "딥리서치 목록을 불러오지 못했습니다" }), shown.map(card));
  if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  tick();
  clearInterval(ticker);
  ticker = shown.some((v) => LIVE.has(v.status) || v.status === "clarifying") ? setInterval(tick, 1000) : null;
}

function tick() {
  if (!box.isConnected) { clearInterval(ticker); ticker = null; return; }
  for (const [element, text] of clocks) element.textContent = text();
}

const ago = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000)) || 0;
const clock = (total) => {
  const s = Math.max(0, Math.floor(total));
  const hours = Math.floor(s / 3600), minutes = Math.floor((s % 3600) / 60), rest = String(s % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
};

function elapsed(view) {
  const from = Date.parse(view.started_at || view.created_at);
  if (Number.isNaN(from)) return "";
  const live = LIVE.has(view.status) || view.status === "clarifying";
  const until = live ? Date.now() : Date.parse(view.updated_at) || Date.now();
  return `걸린 시간 ${clock((until - from) / 1000)}`;
}

function connectionInfo(view) {
  const id = view.connection;
  const name = view.connection_name || (id && connections.byId(id)?.name) || id || view.backend;
  const effort = { low: "낮음", medium: "보통", high: "높음", xhigh: "매우 높음", max: "최대" }[view.effort] || view.effort;
  const line = [name, view.model, effort && `추론 ${effort}`].filter(Boolean).join(" · ");
  return line && h("p", { class: "rs-facts", "data-key": "rs-connection-info" }, line);
}

function card(view) {
  const rid = view.id;
  const live = LIVE.has(view.status);
  const queuedRetries = new Set((view.plan?.questions || [])
    .filter((q) => live && q.status === "running" && q.retry_waiting).map((q) => q.id));
  const now = () => latest.get(rid) || view;
  const timer = h("span", { class: "rs-clock" });
  clocks.push([timer, () => elapsed(now())]);
  const beat = live || view.status === "clarifying" ? h("span", { class: "rs-beat" }) : null;
  if (beat) clocks.push([beat, () => (now().heartbeat
    ? `마지막 활동: ${now().last_activity || "–"} · ${num(ago(now().heartbeat))}초 전` : `마지막 활동: ${now().last_activity || "–"}`)]);
  const calls = h("span");
  clocks.push([calls, () => (now().max_calls ? `모델 호출 ${num(now().calls || 0)}/${num(now().max_calls)}회`
    : `모델 호출 ${num(now().calls || 0)}회 (한도 없음)`)]);
  const size = h("span");
  clocks.push([size, () => (now().size_bytes > 0 ? `저장 용량 ${bytes(now().size_bytes)}` : "")]);
  const gear = iconButton("gear", "딥리서치 설정", () => openSettings(view.connection), { cls: "small" });
  gear.setAttribute("aria-haspopup", "dialog");
  gear.setAttribute("data-key", `rs-${rid}-gear`);
  const problem = problems.get(rid);
  return h("section", { class: "rs-card", "aria-label": `딥리서치: ${view.question}`, "data-status": view.status },
    h("header", { class: "rs-head" },
      h("span", { class: "chip accent rs-badge" }, icon("book"), "딥리서치"),
      view.autopilot && h("span", { class: "chip accent rs-badge rs-auto" }, AUTO),
      h("h3", { class: "rs-question" }, view.question),
      gear),
    connectionInfo(view),
    phaseRow(view),
    h("p", { class: "rs-facts" },
      live && h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { class: "rs-phase", role: "status" }, view.phase_label || ""),
      timer,
      calls, size),
    beat && h("p", { class: "rs-facts rs-beat-line" }, beat),
    liveBlock(view, now),
    perfBlock(view),
    view.status === "elsewhere" && callout("info", h("p", null, "다른 곳(명령줄)에서 진행 중입니다")),
    view.status === "failed" && view.error && callout("crit", h("p", { class: "message" }, view.error),
      { head: "조사하지 못했습니다" }),
    view.status === "limit" && callout("warn", h("p", { class: "message" }, view.stop_reason || "한도에 닿아 멈췄습니다."),
      { head: "한도에 닿았습니다" }),
    problem && callout("crit", h("p", { class: "message" }, problem.message), {
      action: iconButton("x", "알림 닫기", () => { problems.delete(rid); drawnKey = ""; draw(); }, { cls: "small" }),
    }),
    workers(view, queuedRetries),
    queuedRetries.size > 0 && h("p", { class: "rs-wait", role: "status" },
      "한 번에 하나씩 재시도합니다. 앞선 시도가 끝난 뒤 최소 30초를 기다립니다."),
    body(view, queuedRetries),
    decisions(view),
    rounds(view),
    ledgerBlock(view),
    buttons(view));
}

// What is going on now (view.parallel, view.live): lines the clocks keep current without drawing the card again.
function liveBlock(view, now) {
  if (view.status !== "running" || !(view.parallel || view.live)) return null;
  const rid = view.id;
  const rows = [];
  if (view.parallel) {
    const line = h("span", { class: "rs-par-line" });
    clocks.push([line, () => now().parallel?.line || ""]);
    const link = view.parallel.link && view.parallel.link_text && btn(view.parallel.link_text,
      () => openSetting(view.parallel.link), { kind: "quiet small", attrs: { "data-key": `rs-${rid}-par-link` } });
    rows.push(h("p", { class: "rs-facts rs-par" }, line, link));
  }
  if (view.live) {
    const line = h("span", { class: "rs-live-line" });
    clocks.push([line, () => now().live?.line || ""]);
    const eta = h("span", { class: "rs-live-eta" });
    clocks.push([eta, () => now().live?.eta_text || ""]);
    const last = h("span", { class: "rs-live-last" });
    clocks.push([last, () => (now().live?.last ? `마지막 활동: ${now().live.last}` : "")]);
    rows.push(h("p", { class: "rs-facts rs-live" }, line, eta, last));
  }
  return h("div", { class: "rs-now" }, rows);
}

// The time line: live while it runs, '시간 내역' once it is over. perfline.js reads the newest view each second
// (no second poll: load() above feeds `latest`).
function perfBlock(view) {
  if (!view.perf) return null;
  const rid = view.id;
  const holder = h("div", { class: "rs-perf" });
  perfline.mount(holder, () => latest.get(rid)?.perf || null,
    view.status === "running" ? { key: `rs-${rid}` } : { label: "시간 내역", key: `rs-${rid}-done` });
  return holder;
}

function openSetting(which) {
  if (which === "research") { openSettings(); return; }
  if (which === "chat" || which === "connection") location.hash = `#/${encodeURIComponent(app.state.id)}/settings`;
}

async function writeNow(button, view) {
  const sure = await confirmDialog({ title: "지금까지 모은 것으로 바로 쓰기", ok: "바로 쓰기",
    text: "조사를 멈추고 지금까지 모은 근거로 보고서를 씁니다. 모은 근거는 그대로 남습니다." });
  if (!sure) return;
  await act(button?.isConnected ? button : null, view.id, "/write-now");
}

async function sendDiagnostic(button, view) {
  await busy(button, async () => {
    try {
      const data = await app.api(`${rurl(view.id)}/diagnostic`, "POST");
      await copyOrShow(String(data.text || ""), "상태를 복사했습니다(내용 없이 숫자만)", "지금 상태");
    } catch (error) {
      app.fail(error);
    }
  });
}

// The sub-workers at work: one line, and what each item is doing.
function workers(view, queuedRetries) {
  const crew = view.status === "running" && view.workers;
  if (!crew) return null;
  return h("div", { class: "rs-crew" },
    h("p", { class: "rs-facts", role: "status" }, crew.line),
    h("ul", { class: "rs-crew-items" }, (crew.items || []).map((item) => h("li", { "data-state": item.state },
      h("span", { class: "rs-crew-label" }, item.label),
      h("span", { class: "help" }, queuedRetries.has(item.key) ? "재시도 대기" :
        [item.state === "running" && item.role_word, item.state_word].filter(Boolean).join(" · "))))));
}

// What the AI decided by itself (알아서 다하기): folded, and what it leaves for the person to check.
function decisions(view) {
  const made = view.decisions || [], open = view.open_questions || [];
  if (!made.length && !open.length) return null;
  const key = `auto-${view.id}`;
  return h("div", { class: "rs-auto-box" },
    made.length > 0 && h("details", { open: opened.has(key), ontoggle: (e) => {
      if (e.currentTarget.open) opened.add(key); else opened.delete(key);
    } }, summary(`자동으로 정한 것 (${num(made.length)})`),
    h("ul", { class: "rs-decisions" }, made.map((d) => h("li", null, d.text)))),
    open.length > 0 && h("div", { class: "rs-open" }, h("p", { class: "rs-hint" }, "확인할 것"),
      h("ul", null, open.map((q) => h("li", null, q)))));
}

function phaseRow(view) {
  const p = view.progress || {};
  const [done, total] = p.research || [0, 0];
  const questions = view.plan?.questions || [];
  const failed = questions.filter((q) => q.status === "failed").length;
  const succeeded = questions.filter((q) => q.status === "done").length;
  const [k, K] = p.write || [0, 0];
  const steps = ["계획", failed ? `성공 ${num(succeeded)} · 실패 ${num(failed)}` : total ? `조사 ${num(done)}/${num(total)}` : "조사",
    `점검${p.rounds ? ` (${num(p.round || 0)}/${num(p.rounds)}회)` : ""}`,
    K ? `작성 ${num(k)}/${num(K)}` : "작성", "확인", "완료"];
  return h("div", { class: "rs-steps" }, stepper(steps, view.status === "done" ? 6 : PHASES[view.phase] ?? 0));
}

function body(view, queuedRetries) {
  if (view.status === "clarifying") return clarify(view);
  if (view.status === "planning") return h("p", { class: "rs-wait" }, "조사 계획을 세우고 있습니다…");
  if (view.status === "waiting_plan") return drafts.has(view.id) ? planEditor(view) : planView(view);
  return progressList(view, queuedRetries);
}

function clarify(view) {
  const asks = view.clarify?.questions || [];
  if (!asks.length) return h("p", { class: "rs-wait" }, "질문을 살펴보고 있습니다…");
  const typed = answers.get(view.id) || asks.map(() => "");
  answers.set(view.id, typed);
  const go = btn("답하고 계획 세우기", (e) => act(e.currentTarget, view.id, "/clarify", "POST",
    { answers: typed.map((t) => t.trim()) }).then((d) => { if (d) answers.delete(view.id); }),
  { kind: "primary small", attrs: { "data-key": `rs-${view.id}-answer` } });
  const skip = btn("건너뛰기", (e) => act(e.currentTarget, view.id, "/clarify", "POST", { skip: true }),
    { kind: "small", attrs: { "data-key": `rs-${view.id}-skip` } });
  return h("div", { class: "rs-clarify" },
    h("p", { class: "rs-hint" }, "범위·기간·기준을 정해 주세요"),
    asks.map((text, i) => h("div", { class: "field" },
      h("label", { for: `rs-${view.id}-a${i}` }, text),
      h("input", { type: "text", id: `rs-${view.id}-a${i}`, maxlength: "1000", autocomplete: "off", value: typed[i] || "",
        "data-key": `rs-${view.id}-a${i}`, oninput: (e) => { typed[i] = e.currentTarget.value; } }))),
    view.estimate?.text && h("p", { class: "help" }, view.estimate.text),
    h("div", { class: "row" }, go, skip));
}

const scopeChips = (scopes) => (scopes || []).map((s) => h("span", { class: "chip edge" }, SCOPE[s] || s));

function planView(view) {
  const questions = view.plan?.questions || [];
  return h("div", { class: "rs-plan" },
    h("p", { class: "rs-hint" }, "이 계획으로 조사합니다. 고칠 곳이 있으면 계획 수정을 누르세요."),
    h("ol", { class: "rs-qs" }, questions.map((q) => h("li", { class: "rs-q" },
      h("p", { class: "rs-q-text" }, q.text),
      h("div", { class: "rs-q-meta" }, scopeChips(q.scopes),
        q.expect && h("span", { class: "help" }, `기대 근거: ${q.expect}`))))),
    view.estimate?.text && h("p", { class: "help" }, view.estimate.text));
}

function planEditor(view) {
  const rows = drafts.get(view.id);
  const most = view.max_rows || MAX_ROWS;
  const redraw = () => { drawnKey = ""; draw(); };
  const message = h("p", { class: "error", role: "alert" });
  const save = btn("저장", async (e) => {
    const bad = planProblem(rows, most);
    if (bad) { message.textContent = bad; return; }
    const questions = rows.map((r) => ({ ...(r.id ? { id: r.id } : {}), text: r.text.trim(), scopes: r.scopes, expect: r.expect.trim() }));
    const data = await act(e.currentTarget, view.id, "/plan", "PUT", { questions });
    if (data) { drafts.delete(view.id); redraw(); }
  }, { kind: "primary small", attrs: { "data-key": `rs-${view.id}-save` } });
  const cancel = btn("취소", () => { drafts.delete(view.id); redraw(); },
    { kind: "small", attrs: { "data-key": `rs-${view.id}-cancel` } });
  const add = btn("하위 질문 추가", () => {
    if (rows.length >= most) { message.textContent = `하위 질문은 ${most}개까지입니다.`; return; }
    rows.push({ text: "", scopes: ["docs"], expect: "" });
    redraw();
    box.querySelector(`[data-key="rs-${CSS.escape(view.id)}-t${rows.length - 1}"]`)?.focus();
  }, { kind: "quiet small", glyph: "plus", attrs: { "data-key": `rs-${view.id}-add` } });
  return h("div", { class: "rs-plan editing" },
    h("p", { class: "rs-hint" }, `하위 질문을 ${MIN_ROWS}–${most}개로 정하세요. 질문마다 찾아볼 곳을 하나 이상 고릅니다.`),
    h("ol", { class: "rs-qs" }, rows.map((row, i) => {
      const key = `rs-${view.id}-${i}`;
      return h("li", { class: "rs-q rs-edit" },
        h("div", { class: "rs-edit-top" },
          h("input", { type: "text", class: "input", maxlength: "500", value: row.text, "aria-label": `하위 질문 ${i + 1}`,
            "data-key": `rs-${view.id}-t${i}`, oninput: (e) => { row.text = e.currentTarget.value; } }),
          (() => {
            const remove = iconButton("trash", `하위 질문 ${i + 1} 빼기`, () => {
              if (rows.length <= MIN_ROWS) { message.textContent = `하위 질문은 ${MIN_ROWS}개 이상이어야 합니다.`; return; }
              rows.splice(i, 1);
              redraw();
            }, { cls: "small" });
            remove.setAttribute("data-key", `${key}-x`);
            return remove;
          })()),
        h("fieldset", { class: "rs-scopes" }, h("legend", { class: "sr" }, `하위 질문 ${i + 1}에서 찾아볼 곳`),
          SCOPES.map(([id, label]) => h("label", { class: "check" },
            h("input", { type: "checkbox", checked: row.scopes.includes(id), "data-key": `${key}-${id}`,
              onchange: (e) => {
                row.scopes = e.currentTarget.checked ? [...new Set([...row.scopes, id])] : row.scopes.filter((s) => s !== id);
              } }), label))),
        h("input", { type: "text", class: "input", maxlength: "300", value: row.expect, placeholder: "기대 근거 (예: 2024년 매출 표)",
          "aria-label": `하위 질문 ${i + 1}의 기대 근거`, "data-key": `${key}-e`,
          oninput: (e) => { row.expect = e.currentTarget.value; } }));
    })),
    message,
    h("div", { class: "row" }, add, h("span", { class: "grow" }), cancel, save));
}

function planProblem(rows, most = MAX_ROWS) {
  if (rows.length < MIN_ROWS || rows.length > most) return `하위 질문은 ${MIN_ROWS}–${most}개여야 합니다.`;
  const empty = rows.findIndex((r) => !r.text.trim());
  if (empty >= 0) return `하위 질문 ${empty + 1}이 비어 있습니다.`;
  const none = rows.findIndex((r) => !r.scopes.length);
  if (none >= 0) return `하위 질문 ${none + 1}에서 찾아볼 곳을 고르세요.`;
  return "";
}

function editPlan(view) {
  drafts.set(view.id, (view.plan?.questions || []).map((q) => ({ id: q.id, text: q.text || "",
    scopes: [...(q.scopes || [])], expect: q.expect || "" })));
  drawnKey = "";
  draw();
  box.querySelector(`[data-key="rs-${CSS.escape(view.id)}-t0"]`)?.focus();
}

function retryLabel(q) {
  const next = (q.retries || 0) + 1;
  // Manual requests wait in the same queue without spending an automatic attempt.
  return next <= q.retry_max ? `재시도 대기 ${num(next)}/${num(q.retry_max)}` : "재시도 대기";
}

function progressList(view, queuedRetries) {
  const questions = view.plan?.questions || [];
  if (!questions.length) return null;
  return h("ol", { class: "rs-qs rs-progress" }, questions.map((q) => {
    // Not while it runs: the server asks for a stop first (web_research.idle).
    const redo = (q.status === "done" || q.status === "failed") && !LIVE.has(view.status)
      && btn("이 부분만 다시 조사", (e) => act(e.currentTarget, view.id, `/questions/${encodeURIComponent(q.id)}/redo`),
        { kind: "quiet small", glyph: "sync", attrs: { "data-key": `rs-${view.id}-redo-${q.id}` } });
    const waiting = queuedRetries.has(q.id);
    return h("li", { class: "rs-q", "data-status": q.status },
      h("div", { class: "rs-q-line" },
        waiting ? h("span", { class: "chip edge" }, retryLabel(q)) :
          h("span", { class: `chip ${Q_TONE[q.status] || ""}`.trim() },
            q.status === "running" && h("span", { class: "spin", "aria-hidden": "true" }), Q_WORDS[q.status] || q.status),
        h("span", { class: "rs-q-text" }, q.text),
        !waiting && q.retries > 0 && h("span", { class: "chip edge" }, `재시도 ${num(q.retries)}회`),
        q.origin === "review" && h("span", { class: "chip accent" }, "점검에서 추가"),
        h("span", { class: "rs-q-count" }, `근거 ${num(q.sources || 0)}`),
        redo),
      q.error && h("p", { class: "error" }, q.error));
  }));
}

function rounds(view) {
  const list = view.rounds || [];
  if (!list.length) return null;
  const text = new Map((view.plan?.questions || []).map((q) => [q.id, q.text]));
  return h("div", { class: "rs-rounds" }, list.map((r) => {
    const key = `${view.id}-round-${r.n}`;
    const part = (title, lines) => lines.length > 0 && [h("p", { class: "rs-sub" }, title),
      h("ul", null, lines.map((line) => h("li", null, line)))];
    return h("details", { open: opened.has(key), ontoggle: (e) => { if (e.currentTarget.open) opened.add(key); else opened.delete(key); } },
      summary(`점검 ${num(r.n)}: 모순 ${num(r.contradictions?.length || 0)} · 빈 곳 ${num(r.gaps?.length || 0)} · 추가 질문 ${num(r.added?.length || 0)}`,
        { "data-key": `rs-${key}` }),
      h("div", { class: "rs-round-body" },
        part("모순", r.contradictions || []), part("빈 곳", r.gaps || []),
        part("추가 질문", (r.added || []).map((id) => text.get(id) || id)),
        !(r.contradictions?.length || r.gaps?.length || r.added?.length) && h("p", { class: "help" }, "고칠 곳이 없었습니다.")));
  }));
}

function buttons(view) {
  const rid = view.id, s = view.status;
  if (s === "elsewhere") return null;
  const key = (name) => ({ "data-key": `rs-${rid}-${name}` });
  const list = [];
  if (s === "running" || s === "planning") {
    list.push(btn("중지", (e) => act(e.currentTarget, rid, "/stop"), { kind: "small", glyph: "stop", attrs: key("stop") }));
  }
  if (s === "running") {
    list.push(btn("지금까지 모은 것으로 바로 쓰기", (e) => writeNow(e.currentTarget, view), { kind: "small", attrs: key("write-now") }),
      btn("지금 상태 보내기", (e) => sendDiagnostic(e.currentTarget, view), { kind: "quiet small", attrs: key("diagnostic") }));
  }
  if (s === "waiting_plan" && !drafts.has(rid)) {
    list.push(btn("시작", (e) => act(e.currentTarget, rid, "/approve"), { kind: "primary small", attrs: key("approve") }),
      btn("계획 수정", () => editPlan(view), { kind: "small", glyph: "edit", attrs: key("edit") }));
  }
  if (RESUMABLE.has(s)) {
    list.push(btn("이어서 하기", (e) => act(e.currentTarget, rid, "/continue"), { kind: "primary small", attrs: key("continue") }));
  }
  if (RESUMABLE.has(s) || s === "waiting_plan" || s === "clarifying" || s === "done") {
    list.push(btn("삭제", (e) => remove(e.currentTarget, view), { kind: "quiet small", glyph: "trash", attrs: key("delete") }));
  }
  return list.length ? h("div", { class: "row rs-acts" }, list) : null;
}

async function remove(button, view) {
  const sure = await confirmDialog({ title: "딥리서치 삭제", ok: "삭제", danger: true,
    text: "이 조사와 근거 목록을 지웁니다. 되돌릴 수 없습니다." });
  if (!sure) return;
  const data = await act(button?.isConnected ? button : null, view.id, "", "DELETE");
  if (data) {
    items = items.filter((v) => v.id !== view.id);
    drafts.delete(view.id);
    answers.delete(view.id);
    ledgers.delete(view.id);
    drawnKey = "";
    draw();
  }
}

// --- the sources --------------------------------------------------------------------------------

async function ledgerOf(rid, count, project = app.state.id) {
  const known = ledgers.get(rid);
  if (known && !(known instanceof Promise) && (count === undefined || known.count === count)) return known.sources;
  if (known instanceof Promise) return known;
  const asking = app.api(`${rurl(rid, project)}/ledger`).then((data) => {
    const sources = Array.isArray(data.sources) ? data.sources : [];
    ledgers.set(rid, { count: count ?? sources.length, sources });
    return sources;
  }, (error) => { ledgers.delete(rid); throw error; });
  ledgers.set(rid, asking);
  return asking;
}

function ledgerBlock(view) {
  const key = `${view.id}-ledger`;
  const holder = h("div", { class: "rs-ledger" });
  const show = () => ledgerOf(view.id, view.sources_count).then((sources) => {
    fill(holder, sourceTable(sources, view));
  }, (error) => fill(holder, callout("crit", h("p", { class: "message" }, error.message))));
  const details = h("details", { open: opened.has(key), ontoggle: (e) => {
    if (e.currentTarget.open) { opened.add(key); fill(holder, h("p", { class: "rs-wait" }, "불러오는 중…")); show(); }
    else opened.delete(key);
  } }, summary(`근거 목록 (${num(view.sources_count || 0)})`, { "data-key": `rs-${key}` }), holder);
  if (opened.has(key)) show();
  return (view.sources_count || 0) > 0 || opened.has(key) ? details : null;
}

const httpOnly = (url) => typeof url === "string" && /^https?:\/\//i.test(url);

function sourceTable(sources, view, hit = null) {
  if (!sources.length) return h("p", { class: "help" }, "아직 모은 근거가 없습니다.");
  const names = new Map((view?.plan?.questions || []).map((q, i) => [q.id, `${i + 1}. ${q.text}`]));
  const rows = sources.map((s) => h("tr", { "data-source": s.id, class: s.id === hit ? "rs-hit" : null },
    h("td", { class: "mono" }, s.id.replace(/^S(\d+)$/, "[$1]")),
    h("td", { class: "wrap", title: s.snippet || null }, s.title || "–"),
    h("td", { class: "wrap" }, s.locator || s.path || "",
      httpOnly(s.url) && h("button", { type: "button", class: "rs-link", title: s.url,
        onclick: () => app.openExternal(s.url) }, s.url)),
    h("td", null, KINDS[s.kind] || s.kind || ""),
    h("td", { class: "rs-at" }, s.at ? when(s.at) : ""),
    h("td", null, (s.questions || []).map((id) => h("span", { class: "chip edge", title: names.get(id) || id }, id)))));
  return h("div", { class: "tablewrap rs-table", tabindex: "0", role: "region", "aria-label": "근거 목록" },
    h("table", null,
      h("thead", null, h("tr", null, ["id", "제목", "위치", "종류", "수집 시각", "질문"].map((c) => h("th", { scope: "col" }, c)))),
      h("tbody", null, rows)));
}

async function openSources(rid, hit = null) {
  const view = items.find((v) => v.id === rid) || null;
  const holder = h("div", { class: "rs-ledger" }, h("p", { class: "rs-wait" }, "불러오는 중…"));
  const dialog = openDialog({ title: "출처", body: holder, wide: true,
    footer: [btn("닫기", () => dialog.close())] });
  try {
    const sources = await ledgerOf(rid, view?.sources_count);
    fill(holder, sourceTable(sources, view, hit));
    if (hit) holder.querySelector(`tr[data-source="${CSS.escape(hit)}"]`)?.scrollIntoView({ block: "center" });
    if (hit && !sources.some((s) => s.id === hit)) holder.prepend(h("p", { class: "warn-text" }, `${hit}는 근거 목록에 없습니다.`));
  } catch (error) {
    dialog.setError(error);
    fill(holder);
  }
}

// --- the report entry -----------------------------------------------------------------------------

// ask.js entryNode: an entry that is the report of an investigation gets its chip, an outline, its sources
// behind the [S#] marks and its own actions. Returns the section.


function decorate(cid, entry, section) {
  const rid = entry?.research;
  if (!rid && !entry.report_layout) return section;
  const answer = section.querySelector(":scope>.answer");
  const md = answer?.querySelector(":scope>.md");
  const slot = h("div", { class: "rs-slot", "data-research": rid });
  if (rid) {
    slots.add(slot);
    section.prepend(slot);
    paintSlot(slot);
  }
  if (md) {
    const finish = () => {
      if (rid) citations(md, rid);
      const marks = entry.edited_at && !entry.currentWriting ? [] : entry.report_layout?.items || [];
      const heads = [...md.querySelectorAll(":scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > h6")];
      const captions = [...md.querySelectorAll(":scope > p")].filter((p) => /^(표|그림) \d+( · |$)/.test(p.textContent));
      let head = 0, caption = 0;
      for (const mark of marks) {
        const node = mark.kind === "section" ? heads[head++] : captions[caption++];
        if (!node) continue;
        node.id = entry.id + "-" + mark.id;
        if (mark.kind !== "section") node.classList.add("rs-caption");
      }
      if (heads.length || captions.length) {
        const longForm = md.dataset.writing === "feature_spec" && heads.length > 8;
        answer.before(longForm ? chapterMenu(heads, captions) : outline(heads, entry.id, captions));
      }
    };
    // Very large reports arrive in blocks. Bind links once all their destination nodes exist.
    if (md.hasAttribute("aria-busy")) {
      const watcher = new MutationObserver(() => {
        if (!md.hasAttribute("aria-busy")) { watcher.disconnect(); finish(); }
      });
      watcher.observe(md, { attributes: true, attributeFilter: ["aria-busy"] });
    } else finish();
  }
  if (!rid) return section;
  const project = app.state.id;
  // Saves the report as a wiki note at once (wikisend.js); the button turns into 열기 only after the server replied.
  wikisend.init(app);
  const wikiUrl = `${rurl(rid, project)}/wiki`;
  const wiki = wikisend.button(entry, wikiUrl, { idle: "위키로 보내기", key: `${entry.id}-rs-wiki` });
  const wikiAgain = wikisend.button(entry, wikiUrl, { again: true, kind: "quiet small", key: `${entry.id}-rs-wiki-again` });
  const follow = btn("후속 질문", () => followUp(cid).catch(app.fail),
    { kind: "small", glyph: "ask", attrs: { "data-key": `${entry.id}-rs-follow` } });
  const sources = btn("출처", () => openSources(rid), { kind: "small", glyph: "doc",
    attrs: { "aria-haspopup": "dialog", "data-key": `${entry.id}-rs-sources` } });
  const url = `${rurl(rid, project)}/report.md`;
  const files = ["md", "html", "docx"].map((format) => btn(format === "md" ? "보고서 내려받기 (.md)" : `.${format} 내려받기`,
    () => downloadFrom(url + "?format=" + format, "report." + format), { kind: "quiet small", glyph: "down",
      attrs: { "data-key": `${entry.id}-rs-${format}` } }));
  (answer || section.lastElementChild).after(h("div", { class: "row rs-report-acts" }, sources, wiki, wikiAgain, follow, ...files));
  return section;
}

// The report's 목차: a block at the top of the report that scrolls with it, never over the text (bug 0.8.9: it was
// sticky at the top of the conversation and covered what was read). Open on a roomy screen, closed on a phone or a
// short window; once the person opens or closes one, that is remembered for the next reports.


// The specification has more than a hundred destinations. Keep the entire index within one line.
function chapterMenu(heads, captions) {
  const sections = heads.filter((node) => node.tagName === "H2");
  const figures = captions.filter((node) => node.textContent.startsWith("그림 "));
  const tables = captions.filter((node) => node.textContent.startsWith("표 "));
  const targets = [];
  const pick = h("select", { "aria-label": "명세서 목차", class: "rs-spec-choice" });
  for (const [name, nodes] of [["장", sections], ["그림", figures], ["표", tables],
    ["세부 항목", heads.filter((node) => node.tagName !== "H2")]]) {
    if (!nodes.length) continue;
    const menu = h("optgroup", { label: name + " (" + nodes.length + ")" });
    for (const node of nodes) {
      menu.append(h("option", { value: String(targets.length) }, node.textContent));
      targets.push(node);
    }
    pick.append(menu);
  }
  const go = () => {
    const target = targets[+pick.value];
    if (!target?.isConnected) return;
    target.setAttribute("tabindex", "-1");
    target.scrollIntoView({ block: "start" });
    target.focus({ preventScroll: true });
  };
  const jump = h("button", { type: "button", class: "btn small", onclick: go }, "이동");
  return h("nav", { class: "rs-spec-nav", "aria-label": "명세서 바로 가기" },
    h("span", null, "목차"), pick, jump);
}

function outline(heads, key, captions = []) {
  const roomy = matchMedia("(min-width: 700px) and (min-height: 700px)").matches;
  const box = h("details", { open: outlineOpen(app.pref("rsOutline"), roomy) },
    summary(`목차 (${heads.length})`, { "data-key": `${key}-rs-toc` }));
  let asked = false;
  box.firstChild.addEventListener("click", () => { asked = true; });  // also Enter and Space on the summary
  box.addEventListener("toggle", () => { if (asked) app.setPref("rsOutline", box.open); asked = false; });
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const go = (head) => {
    if (!head.hasAttribute("tabindex")) head.setAttribute("tabindex", "-1");
    head.scrollIntoView({ block: "start", behavior: still ? "auto" : "smooth" });
    head.focus({ preventScroll: true });  // the keys go on from the heading (PageDown reads on)
  };
  const list = (nodes) => h("ol", null, nodes.map((head) => h("li", { class: /^H[3-6]$/.test(head.tagName) ? "sub" : null },
    h("button", { type: "button", onclick: () => go(head), "aria-controls": head.id || null }, head.textContent))));
  box.append(list(heads));
  for (const word of ["표", "그림"]) {
    const items = captions.filter((cap) => cap.textContent.startsWith(word + " "));
    if (items.length) box.append(h("strong", null, word + " 목차"), list(items));
  }
  box.addEventListener("keydown", (event) => {
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key) || !event.target.matches("button")) return;
    const buttons = [...box.querySelectorAll("button")];
    const i = buttons.indexOf(event.target);
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : i + (event.key === "ArrowUp" ? -1 : 1);
    event.preventDefault();
    buttons[Math.max(0, Math.min(buttons.length - 1, next))]?.focus();
  });
  return h("nav", { class: "rs-outline", "aria-label": "목차" }, box);
}

// [S12] in the report's text: a button that opens the sources at that row. Text nodes only, never markup.
function citations(md, rid) {
  for (const cell of md.querySelectorAll("td:first-child")) {
    if (/^S\d+$/.test(cell.textContent.trim())) cell.textContent = `[${cell.textContent.trim()}]`;
  }
  const walker = document.createTreeWalker(md, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => (node.parentElement?.closest("pre, code, button, a") || !/\[S\d+/.test(node.data)
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const found = [];
  while (walker.nextNode()) found.push(walker.currentNode);
  for (const node of found) {
    const parts = [];
    node.data = node.data.replace(/\[S\d+(?:\s*,\s*S\d+)+\]/g, (group) =>
      group.match(/S\d+/g).map((id) => `[${id}]`).join(""));
    let last = 0;
    for (const match of node.data.matchAll(/\[(S\d+)\]/g)) {
      if (match.index > last) parts.push(document.createTextNode(node.data.slice(last, match.index)));
      const id = match[1];
      parts.push(h("button", { type: "button", class: "rs-cite", "aria-label": `출처 ${id} 보기`,
        onclick: () => openSources(rid, id) }, `[${id.slice(1)}]`));
      last = match.index + match[0].length;
    }
    if (last < node.data.length) parts.push(document.createTextNode(node.data.slice(last)));
    node.replaceWith(...parts);
  }
}

async function followUp(cid) {
  if (app.state.cid !== cid) return;
  if (on()) await press();
  followFor = cid;
  paintToggle();
  input.focus();
}

function paintSlots() {
  for (const slot of [...slots]) {
    if (!slot.isConnected) { slots.delete(slot); continue; }
    paintSlot(slot);
  }
}

function paintSlot(slot) {
  const view = items.find((v) => v.id === slot.getAttribute("data-research"));
  const p = view?.progress || {};
  const parts = view ? [
    `하위 질문 ${num(view.plan?.questions?.length || 0)}개`,
    `근거 ${num(view.sources_count || 0)}개`,
    p.rounds ? `점검 ${num(p.round || 0)}회` : "",
    view.check ? `인용 ${num(view.check.cited || 0)}개${view.check.unverified ? ` · 확인 안 된 문장 ${num(view.check.unverified)}개` : ""}` : "",
    elapsed(view),
  ].filter(Boolean) : [];
  const text = parts.join(" · ");
  if (slot.getAttribute("data-shown") === text) return;
  slot.setAttribute("data-shown", text);
  fill(slot, h("p", { class: "rs-chip" }, h("span", { class: "chip accent" }, icon("book"), "딥리서치 보고서"),
    text && h("span", { class: "rs-chip-text" }, text)));
}

// --- settings -------------------------------------------------------------------------------------

async function openSettings(activeId) {
  const { id: project, cid } = app.state;
  let current;
  try {
    current = await app.api(`${base(project)}/settings`);
  } catch (error) {
    app.fail(error);
    return;
  }
  settings = current;
  try {
    auto = await app.api("/api/autopilot");
  } catch (error) {
    auto = auto || { research: false, wiki: false };
  }
  const sendUrl = `${app.base(project)}/wiki/send-settings`;
  const sending = await app.api(sendUrl).catch(() => null);  // the wiki save after a report (wikisend.js)
  await connections.load(app);
  if (app.state.id !== project || app.state.cid !== cid) return;
  const picked = choice();
  const selected = activeId || picked.connection || (picked.model || picked.effort ? current.model_connection : current.default_connection);
  const card = selected ? connections.byId(selected) : connections.defaultCard();
  const most = Math.max(1, Math.min(16, current.max_concurrency || 1));
  const pages = current.max_web_pages || 2000, asks = current.max_web_requests || 4000;
  const field = (label, name, min, max, help) => {
    const id = `rs-set-${name}`;
    return h("div", { class: "field" }, h("label", { for: id }, label),
      h("input", { type: "number", id, name, min: String(min), max: String(max), step: "1", inputmode: "numeric",
        value: NULLABLE.has(name) && current[name] === null ? "" : String(current[name] ?? min), "data-key": id,
        ...(NULLABLE.has(name) ? { placeholder: "제한 없음" } : {}) }),
      help && h("p", { class: "help" }, help));
  };
  const numbered = h("input", { type: "checkbox", name: "numbered", checked: current.numbered !== false });
  const confirm = h("input", { type: "checkbox", name: "confirm_plan", checked: current.confirm_plan !== false });
  const delegate = h("input", { type: "checkbox", name: "autopilot", "aria-describedby": "rs-set-auto-help", checked: auto?.research === true });
  const autoSave = h("input", { type: "checkbox", name: "auto_research", checked: !!sending?.auto_research });
  const autoFolder = h("input", { type: "text", id: "rs-set-auto-folder", name: "auto_folder", autocomplete: "off",
    placeholder: sending?.folders?.research || "노트/딥리서치", value: sending?.auto_folder || "", "data-key": "rs-set-auto-folder" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "저장");
  const NULLABLE = new Set(["max_calls", "web_pages", "web_requests"]);  // empty: 제한 없음 (0.8.10 default)
  const LIMITS = { concurrency: [1, most], max_calls: [10, 4000], max_rounds: [0, 5], web_pages: [0, pages], web_requests: [0, asks] };
  const cap = field("동시에 조사할 수", "concurrency", 1, most,
    `1–${num(most)}개 · 동시에 요청할수록 메모리 사용량이 늘고 AI 사용 한도에 빨리 닿을 수 있습니다.`);
  const workers = cap.querySelector("input");
  const initial = Math.min(current.concurrency || 1, most);
  workers.value = String(initial);
  const align = h("input", { type: "checkbox", "data-key": "rs-align-limit" });
  const alignText = h("span");
  const raise = h("label", { class: "check", hidden: true }, align, alignText);
  if (card) {
    const name = card.name || card.label || card.connection;
    const limit = card.limit_effective ?? card.limit;
    if (Number.isInteger(limit)) {
      cap.append(h("p", { class: "help" }, `${name} 연결 한도 · 동시 ${num(limit)}개`), raise);
      const update = () => {
        const value = workers.valueAsNumber;
        align.checked = false;
        raise.hidden = !Number.isInteger(value) || value > most || value <= limit;
        if (!raise.hidden) fill(alignText, `${name} 연결 한도도 ${num(value)}개로 올리기 (모든 프로젝트에 적용)`);
      };
      workers.addEventListener("input", update);
      update();
    }
  }
  const dialog = openDialog({
    title: "딥리서치 설정",
    body: h("div", { class: "stack" },
      h("label", { class: "check" }, confirm, "계획 확인 후 시작"),
      h("label", { class: "check" }, numbered, "제목에 번호 붙이기"),
      h("div", { class: "field" }, h("label", { class: "check" }, delegate, "알아서 다하기 (전체 위임)"),
        h("p", { class: "help", id: "rs-set-auto-help" }, AUTO_HELP)),
      sending && h("label", { class: "check" }, autoSave, "딥리서치가 끝나면 위키에 자동 저장"),
      sending && h("div", { class: "field" }, h("label", { for: "rs-set-auto-folder" }, "자동 저장 폴더"), autoFolder,
        h("p", { class: "help" }, "비워 두면 기본 폴더에 저장합니다")),
      cap,
      field("모델 호출 한도", "max_calls", 10, 4000, "비우면 제한 없음(기본). 정하면 한 조사에서 이만큼 부르면 멈춥니다 (10–4,000). "
        + "제한이 없으면 조사가 길어질수록 모델 호출과 비용이 늘어납니다. 진행 카드의 호출 수를 보고 언제든 중지할 수 있습니다."),
      field("점검 횟수", "max_rounds", 0, 5, "0–5"),
      field("실시간 웹 쪽수 한도", "web_pages", 0, pages, `비우면 제한 없음 · 조사 전체에서 (0–${num(pages)})`),
      field("실시간 웹 요청 한도", "web_requests", 0, asks, `비우면 제한 없음 · 조사 전체에서 (0–${num(asks)})`)),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const next = { ...current, confirm_plan: confirm.checked, numbered: numbered.checked };
      for (const [name, [min, max]] of Object.entries(LIMITS)) {
        const element = dialog.form.querySelector(`input[name="${name}"]`);
        if (NULLABLE.has(name) && element.value.trim() === "") { element.removeAttribute("aria-invalid"); next[name] = null; continue; }
        const value = Number(element.value);
        if (!Number.isInteger(value) || value < min || value > max) {
          element.setAttribute("aria-invalid", "true");
          element.focus();
          dialog.setError(new Error(`${element.labels?.[0]?.textContent || name}: ${num(min)}–${num(max)} 사이의 정수로 적어 주세요.`));
          return;
        }
        element.removeAttribute("aria-invalid");
        next[name] = value;
      }
      try {
        // Saving an unrelated setting must not turn an inherited or globally capped count into a preference.
        const requestedLimit = card && !raise.hidden && align.checked ? next.concurrency : null;
        if (next.concurrency === initial) delete next.concurrency;
        settings = await app.api("/api/research/settings", "PUT", next);
        if (requestedLimit !== null) {
          try {
            await connections.setLimit(card.connection, requestedLimit);
          } catch (error) {
            dialog.setError("조사 설정을 저장했지만 연결 한도는 바뀌지 않았습니다. " + error.message);
            return;
          }
        }
        if (delegate.checked !== (auto?.research === true)) auto = await app.api("/api/autopilot", "PUT", { research: delegate.checked });
        paintToggle();
        if (sending) {
          await app.api(sendUrl, "PUT", { auto_research: autoSave.checked, auto_folder: autoFolder.value.trim() || null });
        }
        dialog.close();
        toast("딥리서치 설정을 저장했습니다");
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
}

const toggleButton = init();
return { toggle: toggleButton, on, paint, start, decorate };
}
