// 딥리서치: a long, planned investigation of one wide question, answered with a report (an entry of the
// conversation). The switch sits in the composer's control row; the cards of the investigations of the open
// conversation stand after its entries; a report entry gets an outline, its sources and two actions.
// Everything from the server is drawn as text; links to the web go through app.openExternal.
import { h, icon, fill, btn, busy, callout, confirmDialog, openDialog, iconButton, toast, num, bytes, when,
  stepper, summary, downloadFrom } from "./ui.js";

const PLACEHOLDER = "조사할 질문을 적어 주세요 (넓고 어려운 질문에 긴 보고서로 답합니다)";
const FOLLOW = "보고서에 이어서 물어보세요";
const SCOPES = [["docs", "내 자료"], ["wiki", "위키"], ["web", "실시간 웹"], ["sql", "데이터베이스"]];
const SCOPE = Object.fromEntries(SCOPES);
const KINDS = { doc: "자료", wiki: "위키", web: "웹", sql: "SQL" };
const Q_WORDS = { pending: "대기", running: "조사 중", done: "완료", failed: "실패", stopped: "중지" };
const Q_TONE = { running: "info", done: "good", failed: "crit", stopped: "warn" };
const PHASES = { clarify: 0, plan: 0, research: 1, review: 2, write: 3, check: 4, done: 5 };
const LIVE = new Set(["running", "planning", "elsewhere"]);
const RESUMABLE = new Set(["stopped", "interrupted", "limit", "failed"]);
const POLL = 1500;
const MIN_ROWS = 4, MAX_ROWS = 18;  // 4–12 planned, and up to 3 added by each of 2 review rounds (research.edit_plan)

let app, input, repaint, box, toggle, placeholder = "";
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

// given: the app; input: the composer's text box; paint: repaint the conversation view. Returns the switch;
// the cards' box is placed after `after` (the answer in the making), so that it never stands between it and
// the entries above.
export function init(given, { input: field, after, paint }) {
  app = given;
  input = field;
  repaint = paint;
  placeholder = input.getAttribute("placeholder") || "";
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
  return toggle;
}

const base = (project = app.state.id) => `${app.base(project)}/research`;
const rurl = (rid, project) => `${base(project)}/${encodeURIComponent(rid)}`;
const isReal = (cid) => !!cid && cid !== "new";

// Whether the send button starts an investigation in the open conversation.
export function on() {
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
  toggle.hidden = !app.state.id;
  toggle.setAttribute("aria-pressed", String(pressed));
  toggle.classList.toggle("on", pressed);
  const wanted = pressed ? PLACEHOLDER : followFor === app.state.cid ? FOLLOW : placeholder;
  if (input.getAttribute("placeholder") !== wanted) input.setAttribute("placeholder", wanted);
}

// --- loading --------------------------------------------------------------------------------------

export function paint() {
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
export async function start() {
  const question = input.value.trim();
  if (!question || starting) return;
  const project = app.state.id, from = app.state.cid;
  const tab = app.tabs.cache(from);
  let cid = from;
  starting = true;
  try {
    if (cid === "new") {
      const made = await app.mutateChats(() => app.api(`${app.base(project)}/chats`, "POST",
        { type: "chat", parent: app.state.newParent ?? null }));
      cid = made.node.id;
      modes.set(cid, true);
      if (app.state.id === project && app.state.cid === "new" && app.state.view === "ask") app.chatCreated(cid);
      await app.api(`${base(project)}/mode`, "PUT", { chat: cid, on: true });
      delete tab.research;
    }
    const data = await app.api(base(project), "POST", { chat: cid, question });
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
  repaint();
  box.lastElementChild?.scrollIntoView({ block: "nearest" });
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
  && (app.state.chat?.entries || []).some((e) => e.id === view.entry);

// What changes with every beat is not drawn again: the clocks read it (a button must not be replaced under a press).
const VOLATILE = new Set(["heartbeat", "updated_at", "size_bytes", "calls", "last_activity", "seconds", "web"]);
const latest = new Map();  // rid -> the newest view, for the clocks
const steady = (view) => Object.fromEntries(Object.entries(view).filter(([k]) => !VOLATILE.has(k)));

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

function card(view) {
  const rid = view.id;
  const live = LIVE.has(view.status);
  const now = () => latest.get(rid) || view;
  const timer = h("span", { class: "rs-clock" });
  clocks.push([timer, () => elapsed(now())]);
  const beat = live || view.status === "clarifying" ? h("span", { class: "rs-beat" }) : null;
  if (beat) clocks.push([beat, () => (now().heartbeat
    ? `마지막 활동: ${now().last_activity || "–"} · ${num(ago(now().heartbeat))}초 전` : `마지막 활동: ${now().last_activity || "–"}`)]);
  const calls = h("span");
  clocks.push([calls, () => `모델 호출 ${num(now().calls || 0)}/${num(now().max_calls || 0)}회`]);
  const size = h("span");
  clocks.push([size, () => (now().size_bytes > 0 ? `저장 용량 ${bytes(now().size_bytes)}` : "")]);
  const gear = iconButton("gear", "딥리서치 설정", () => openSettings(), { cls: "small" });
  gear.setAttribute("aria-haspopup", "dialog");
  gear.setAttribute("data-key", `rs-${rid}-gear`);
  const problem = problems.get(rid);
  return h("section", { class: "rs-card", "aria-label": `딥리서치: ${view.question}`, "data-status": view.status },
    h("header", { class: "rs-head" },
      h("span", { class: "chip accent rs-badge" }, icon("book"), "딥리서치"),
      h("h3", { class: "rs-question" }, view.question),
      gear),
    phaseRow(view),
    h("p", { class: "rs-facts" },
      live && h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { class: "rs-phase", role: "status" }, view.phase_label || ""),
      timer,
      calls, size),
    beat && h("p", { class: "rs-facts rs-beat-line" }, beat),
    view.status === "elsewhere" && callout("info", h("p", null, "다른 곳(명령줄)에서 진행 중입니다")),
    view.status === "failed" && view.error && callout("crit", h("p", { class: "message" }, view.error),
      { head: "조사하지 못했습니다" }),
    view.status === "limit" && callout("warn", h("p", { class: "message" }, view.stop_reason || "한도에 닿아 멈췄습니다."),
      { head: "한도에 닿았습니다" }),
    problem && callout("crit", h("p", { class: "message" }, problem.message), {
      action: iconButton("x", "알림 닫기", () => { problems.delete(rid); drawnKey = ""; draw(); }, { cls: "small" }),
    }),
    body(view),
    rounds(view),
    ledgerBlock(view),
    buttons(view));
}

function phaseRow(view) {
  const p = view.progress || {};
  const [done, total] = p.research || [0, 0];
  const [k, K] = p.write || [0, 0];
  const steps = ["계획", total ? `조사 ${num(done)}/${num(total)}` : "조사",
    `점검${p.rounds ? ` (${num(p.round || 0)}/${num(p.rounds)}회)` : ""}`,
    K ? `작성 ${num(k)}/${num(K)}` : "작성", "확인", "완료"];
  return h("div", { class: "rs-steps" }, stepper(steps, view.status === "done" ? 6 : PHASES[view.phase] ?? 0));
}

function body(view) {
  if (view.status === "clarifying") return clarify(view);
  if (view.status === "planning") return h("p", { class: "rs-wait" }, "조사 계획을 세우고 있습니다…");
  if (view.status === "waiting_plan") return drafts.has(view.id) ? planEditor(view) : planView(view);
  return progressList(view);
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
  const redraw = () => { drawnKey = ""; draw(); };
  const message = h("p", { class: "error", role: "alert" });
  const save = btn("저장", async (e) => {
    const bad = planProblem(rows);
    if (bad) { message.textContent = bad; return; }
    const questions = rows.map((r) => ({ ...(r.id ? { id: r.id } : {}), text: r.text.trim(), scopes: r.scopes, expect: r.expect.trim() }));
    const data = await act(e.currentTarget, view.id, "/plan", "PUT", { questions });
    if (data) { drafts.delete(view.id); redraw(); }
  }, { kind: "primary small", attrs: { "data-key": `rs-${view.id}-save` } });
  const cancel = btn("취소", () => { drafts.delete(view.id); redraw(); },
    { kind: "small", attrs: { "data-key": `rs-${view.id}-cancel` } });
  const add = btn("하위 질문 추가", () => {
    if (rows.length >= MAX_ROWS) { message.textContent = `하위 질문은 ${MAX_ROWS}개까지입니다.`; return; }
    rows.push({ text: "", scopes: ["docs"], expect: "" });
    redraw();
    box.querySelector(`[data-key="rs-${CSS.escape(view.id)}-t${rows.length - 1}"]`)?.focus();
  }, { kind: "quiet small", glyph: "plus", attrs: { "data-key": `rs-${view.id}-add` } });
  return h("div", { class: "rs-plan editing" },
    h("p", { class: "rs-hint" }, `하위 질문을 ${MIN_ROWS}–${MAX_ROWS}개로 정하세요. 질문마다 찾아볼 곳을 하나 이상 고릅니다.`),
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

function planProblem(rows) {
  if (rows.length < MIN_ROWS || rows.length > MAX_ROWS) return `하위 질문은 ${MIN_ROWS}–${MAX_ROWS}개여야 합니다.`;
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

function progressList(view) {
  const questions = view.plan?.questions || [];
  if (!questions.length) return null;
  return h("ol", { class: "rs-qs rs-progress" }, questions.map((q) => {
    // Not while it runs: the server asks for a stop first (web_research.idle).
    const redo = (q.status === "done" || q.status === "failed") && !LIVE.has(view.status)
      && btn("이 부분만 다시 조사", (e) => act(e.currentTarget, view.id, `/questions/${encodeURIComponent(q.id)}/redo`),
        { kind: "quiet small", glyph: "sync", attrs: { "data-key": `rs-${view.id}-redo-${q.id}` } });
    return h("li", { class: "rs-q", "data-status": q.status },
      h("div", { class: "rs-q-line" },
        h("span", { class: `chip ${Q_TONE[q.status] || ""}`.trim() },
          q.status === "running" && h("span", { class: "spin", "aria-hidden": "true" }), Q_WORDS[q.status] || q.status),
        h("span", { class: "rs-q-text" }, q.text),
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
    h("td", { class: "mono" }, s.id),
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
export function decorate(cid, entry, section) {
  const rid = entry?.research;
  if (!rid) return section;
  const answer = section.querySelector(":scope>.answer");
  const md = answer?.querySelector(":scope>.md");
  const slot = h("div", { class: "rs-slot", "data-research": rid });
  slots.add(slot);
  section.prepend(slot);
  paintSlot(slot);
  if (md) {
    citations(md, rid);
    const heads = [...md.querySelectorAll("h2, h3")];
    if (heads.length > 1) {
      answer.before(h("nav", { class: "rs-outline", "aria-label": "목차" },
        h("details", { open: !matchMedia("(max-width: 699px)").matches }, summary("목차"),  // closed on a phone: it stays on top
          h("ol", null, heads.map((head) => h("li", { class: head.tagName === "H3" ? "sub" : null },
            h("button", { type: "button", onclick: () => head.scrollIntoView({ block: "start", behavior: "smooth" }) },
              head.textContent)))))));
    }
  }
  const project = app.state.id;
  const wiki = btn("위키로 보내기", (e) => busy(e.currentTarget, async () => {
    try {
      const data = await app.api(`${rurl(rid, project)}/wiki`, "POST");
      const note = data.note || {};
      toast(`위키 문서 제안을 만들었습니다: ${[note.folder, note.title].filter(Boolean).join("/")}`);
      if (app.state.cid === cid) await app.loadChat();
    } catch (error) {
      app.fail(error);
    }
  }), { kind: "small", glyph: "book", attrs: { "data-key": `${entry.id}-rs-wiki` } });
  const follow = btn("후속 질문", () => followUp(cid).catch(app.fail),
    { kind: "small", glyph: "ask", attrs: { "data-key": `${entry.id}-rs-follow` } });
  const sources = btn("출처", () => openSources(rid), { kind: "small", glyph: "doc",
    attrs: { "aria-haspopup": "dialog", "data-key": `${entry.id}-rs-sources` } });
  const report = btn("보고서 내려받기 (.md)", () => downloadFrom(`${rurl(rid, project)}/report.md`, "report.md"),
    { kind: "quiet small", glyph: "down", attrs: { "data-key": `${entry.id}-rs-md` } });
  (answer || section.lastElementChild).after(h("div", { class: "row rs-report-acts" }, sources, wiki, follow, report));
  return section;
}

// [S12] in the report's text: a button that opens the sources at that row. Text nodes only, never markup.
function citations(md, rid) {
  const walker = document.createTreeWalker(md, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => (node.parentElement?.closest("pre, code, button, a") || !/\[S\d+\]/.test(node.data)
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const found = [];
  while (walker.nextNode()) found.push(walker.currentNode);
  for (const node of found) {
    const parts = [];
    let last = 0;
    for (const match of node.data.matchAll(/\[(S\d+)\]/g)) {
      if (match.index > last) parts.push(document.createTextNode(node.data.slice(last, match.index)));
      const id = match[1];
      parts.push(h("button", { type: "button", class: "rs-cite", "aria-label": `출처 ${id} 보기`,
        onclick: () => openSources(rid, id) }, `[${id}]`));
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

async function openSettings() {
  let current;
  try {
    current = await app.api("/api/research/settings");
  } catch (error) {
    app.fail(error);
    return;
  }
  settings = current;
  const most = Math.max(1, current.max_concurrency || 1);
  const pages = current.max_web_pages || 2000, asks = current.max_web_requests || 4000;
  const field = (label, name, min, max, help) => {
    const id = `rs-set-${name}`;
    return h("div", { class: "field" }, h("label", { for: id }, label),
      h("input", { type: "number", id, name, min: String(min), max: String(max), step: "1", inputmode: "numeric",
        value: String(current[name] ?? min), "data-key": id }),
      help && h("p", { class: "help" }, help));
  };
  const confirm = h("input", { type: "checkbox", name: "confirm_plan", checked: current.confirm_plan !== false });
  const ok = h("button", { type: "submit", class: "btn primary" }, "저장");
  const LIMITS = { concurrency: [1, most], max_calls: [10, 2000], max_rounds: [0, 5], web_pages: [0, pages], web_requests: [0, asks] };
  const dialog = openDialog({
    title: "딥리서치 설정",
    body: h("div", { class: "stack" },
      h("label", { class: "check" }, confirm, "계획 확인 후 시작"),
      field("동시에 조사할 수", "concurrency", 1, most, `1–${num(most)}`),
      field("모델 호출 한도", "max_calls", 10, 2000, "한 조사에서 이만큼 부르면 멈춥니다 (10–2,000)"),
      field("점검 횟수", "max_rounds", 0, 5, "0–5"),
      field("실시간 웹 쪽수 한도", "web_pages", 0, pages, `조사 전체에서 (0–${num(pages)})`),
      field("실시간 웹 요청 한도", "web_requests", 0, asks, `조사 전체에서 (0–${num(asks)})`)),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const next = { ...current, confirm_plan: confirm.checked };
      for (const [name, [min, max]] of Object.entries(LIMITS)) {
        const element = dialog.form.querySelector(`input[name="${name}"]`);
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
        settings = await app.api("/api/research/settings", "PUT", next);
        dialog.close();
        toast("딥리서치 설정을 저장했습니다");
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
}
