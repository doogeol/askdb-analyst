// 질문: one thread, each answer carrying its own evidence, and a composer that is never re-created.
import { h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, dataTable, duration, emptyState,
  num, skeleton, tableButtons, toast, cellText } from "./ui.js";
import { syncInfo, start as startSync, openAdd } from "./sources.js";

const STOPPED = "중지했습니다.";
let app, root, sub, clear, thread, emptyBox, items, pendingBox, composer, why, input, send, note;
const shown = new Map();  // entry id -> its element
let pending = null, ticking = null, whyKey = "", sendKind = "", composerError = null, position = null;  // null: show the latest

export function init(given) {
  app = given;
  root = document.getElementById("v-ask");
  sub = h("p", { class: "sub" });
  clear = btn("새 대화", newConversation, { kind: "quiet", attrs: { "data-key": "new-chat" } });
  emptyBox = h("div");
  items = h("div");
  pendingBox = h("div");
  thread = h("div", { class: "thread" }, emptyBox, items, pendingBox);
  why = h("div");
  input = h("textarea", { id: "question", rows: "1", maxlength: "4000", "aria-label": "질문", enterkeyhint: "send",
    placeholder: "데이터에 대해 물어보세요", oninput: () => { grow(); paintSend(); },
    onkeydown: (e) => {
      // Enter sends in desktop mode only: phone keyboards have no Shift+Enter. Never during composition.
      if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || app.state.mode === "app") return;
      e.preventDefault();
      submit();
    } });
  send = h("button", { type: "submit", class: "btn iconbtn primary", "data-key": "send" });
  note = h("p", { class: "note" });
  composer = h("div", { class: "composer" }, why,
    h("form", { class: "box", novalidate: true, onsubmit: (e) => { e.preventDefault(); if (running()) stop(); else submit(); } },
      input, send), note);
  root.append(h("div", { class: "viewhead" }, h("h1", null, "질문"), sub, h("div", { class: "actions" }, clear)), thread, composer);
  new ResizeObserver(grow).observe(input);
}

export function reset() {
  shown.clear();
  fill(items);
  fill(pendingBox);
  fill(emptyBox);
  endPending();
  input.value = "";
  composerError = null;
  whyKey = sendKind = "";
  position = null;
  widths.disconnect();
}

export function leave() { position = nearBottom() ? null : thread.scrollTop; }

export function enter() {
  // `askdb doctor` in a terminal may have changed this since the page loaded.
  if (app.state.status && !app.state.status.ai.ready) app.loadStatus().then(paint, () => {});
  drawCharts();
  if (position === null) showLatest();
  else thread.scrollTop = position;
  grow();
}

// The newest answer from its question on; the answer in the making at its end.
function showLatest() {
  if (pending) thread.scrollTop = thread.scrollHeight;
  else if (items.lastElementChild) {
    thread.scrollTop += items.lastElementChild.getBoundingClientRect().top - thread.getBoundingClientRect().top - 4;
  }
}

const running = () => app.state.chat.busy === "ask";
const nearBottom = () => thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;

function grow() {
  if (!input.clientWidth) return;
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight}px`;
}

export function paint() {
  const { project, meta } = app.state;
  const counts = meta.counts;
  sub.textContent = [app.state.id, counts && `표 ${num(counts.tables)}개`, counts && `문서 ${num(counts.docs)}개`]
    .filter(Boolean).join(" · ");
  clear.hidden = !app.state.chat.entries.length;
  clear.disabled = running();
  paintEntries();
  paintPending();
  paintEmpty();
  paintComposer();
  if (!project) fill(emptyBox, skeleton());
}

// --- entries ------------------------------------------------------------------------------------

function paintEntries() {
  const entries = app.state.chat.entries;
  const ids = new Set(entries.map((e) => e.id));
  for (const [id, node] of shown) if (!ids.has(id)) { node.remove(); shown.delete(id); }
  const added = entries.filter((e) => !shown.has(e.id));
  if (!added.length) return;
  const follow = nearBottom() || !shown.size;
  for (const entry of added) {
    const node = entryNode(entry);
    shown.set(entry.id, node);
    items.append(node);
  }
  if (pending && ids.has(pending.id)) endPending();
  drawCharts();  // now, so that scrolling counts their height
  if (follow && !root.hidden) showLatest();
}

const bubble = (text) => h("div", { class: "q" }, h("p", null, text));

function headline(error) {
  if (error.includes("인증")) return { head: "AI 연결을 확인하세요", settings: true };
  if (error.includes("연결 테스트")) return { head: "답을 만들지 못했습니다", settings: true };
  if (error.includes("한도")) return { head: "요청이 많아 잠시 쉬어야 합니다" };
  if (error.includes("연결할 수 없습니다")) return { head: "AI 서비스에 연결하지 못했습니다" };
  return { head: "답을 만들지 못했습니다" };
}

function reuse(question) {
  input.value = question;
  grow();
  paintSend();
  input.focus();
}

function errorBlock(entry) {
  const again = btn("다시 질문", () => reuse(entry.question), { kind: "small", attrs: { "data-key": `${entry.id}-again` } });
  if (entry.error === STOPPED) return callout("info", h("p", null, "답변을 중지했습니다."), { action: again });
  const { head, settings } = headline(entry.error);
  return callout("crit", h("p", { class: "message" }, entry.error), {
    head,
    action: h("div", { class: "row" }, settings && btn("설정에서 연결하기", () => app.go("settings"), { kind: "small" }), again),
  });
}

function entryNode(entry) {
  const result = entry.result;
  const single = result && result.columns.length === 1 && result.rows.length === 1;
  const parts = [
    single && h("div", { class: "stat" }, h("span", { class: "label" }, result.columns[0]),
      h("span", { class: "value" }, result.rows[0][0] === null ? "–" : cellText(result.rows[0][0]))),
    entry.text && h("p", { class: "prose" }, entry.text),
    entry.clarification && callout("info", h("p", { class: "message" }, entry.clarification), {
      head: "확인이 필요해요", glyph: "ask", action: btn("답하기", () => input.focus(), { kind: "small" }),
    }),
    entry.assumptions.length > 0 && callout("warn", h("ul", null, entry.assumptions.map((a) => h("li", null, a))),
      { head: "이렇게 가정했어요" }),
    entry.error && errorBlock(entry),
    entry.chart && chartCard(entry.chart),
    result && !single && dataTable(result, { first: 8, key: `${entry.id}-table`, label: `결과 표: ${entry.question}` }),
  ];
  const how = h("div", { class: "card how", hidden: true, id: `how-${entry.id}` });
  const toggle = btn("계산 방법", () => {
    how.hidden = !how.hidden;
    toggle.setAttribute("aria-expanded", String(!how.hidden));
    if (!how.hidden && !how.childElementCount) fillHow(how, entry);
  }, { kind: "quiet small", glyph: "code", attrs: { "aria-expanded": "false", "aria-controls": `how-${entry.id}`, "data-key": `${entry.id}-how` } });
  const facts = [result && `${num(result.rows.length)}${result.truncated ? "+" : ""}행`, `쿼리 ${entry.queries.length}개`,
    entry.at.slice(11, 16), [entry.backend, entry.model].filter(Boolean).join(" · ")].filter(Boolean).join(" · ");
  const explain = entry.sql || entry.queries.length || entry.tokens.in || entry.tokens.out || entry.artifact;
  return h("div", { class: "entry" }, bubble(entry.question),
    h("article", { class: "answer", "aria-label": `답변: ${entry.question}` }, parts,
      h("div", { class: "evidence" }, h("span", { class: "facts" }, facts), explain && toggle,
        result && tableButtons(result, entry.question, entry.id)),
      how));
}

function fillHow(how, entry) {
  fill(how,
    entry.sql && [h("h3", null, "최종 SQL"), codeBlock(entry.sql),
      h("div", { class: "row" }, btn("SQL 화면에서 열기", () => app.openSql(entry.sql), { kind: "small", glyph: "table" }))],
    entry.queries.length > 0 && h("details", { open: !entry.sql }, h("summary", null, `살펴본 쿼리 ${entry.queries.length}개`),
      entry.queries.map((q) => codeBlock(q))),
    (entry.tokens.in > 0 || entry.tokens.out > 0)
      && h("p", { class: "small muted num" }, `토큰 입력 ${num(entry.tokens.in)} · 출력 ${num(entry.tokens.out)}`),
    entry.artifact && h("div", null, h("p", { class: "small muted" }, "리포트 파일"), codeBlock(entry.artifact)));
}

// Charts are drawn at the width they have, and again when it changes.
let resizing = null;
const widths = new ResizeObserver((entries) => {
  const waiting = entries.map((e) => e.target).filter((box) => {
    if (!box.childElementCount) { draw(box); return false; }
    if (Math.round(box.clientWidth) === box.drawnAt) return false;
    return true;
  });
  if (!waiting.length) return;
  clearTimeout(resizing);
  resizing = setTimeout(() => waiting.forEach(draw), 150);
});

function draw(box) {
  const width = Math.round(box.clientWidth);
  if (!width || width === box.drawnAt) return;
  box.drawnAt = width;
  box.replaceChildren();
  window.drawChart(box, document.getElementById("tip"), box.spec);
}

const drawCharts = () => items.querySelectorAll(".chart").forEach(draw);

function chartCard(spec) {
  const box = h("figure", { class: "chart" });
  box.spec = spec;
  widths.observe(box);
  return h("div", { class: "card figure" }, box);
}

// --- the answer being made ----------------------------------------------------------------------

function endPending() {
  clearInterval(ticking);
  ticking = pending = null;
  if (pendingBox) fill(pendingBox);
}

function paintPending() {
  const now = app.state.chat.running;
  if (!now) { endPending(); return; }
  if (!pending || pending.id !== now.id) {
    endPending();
    const live = h("span", { class: "sr", "aria-live": "polite" });
    const text = h("span", { "aria-hidden": "true" });
    const queries = h("div");
    const details = h("details", { hidden: true }, h("summary", null, "실행한 쿼리 보기"), queries);
    pending = { id: now.id, count: -1, live, text, details, queries, started: now.started_at };
    fill(pendingBox, h("div", { class: "entry pending" }, bubble(now.question), h("article", { class: "answer", "aria-label": "답변 작성 중" },
      h("div", { class: "skel w80", "aria-hidden": "true" }), h("div", { class: "skel w60", "aria-hidden": "true" }),
      h("p", { class: "status" }, h("span", { class: "spin", "aria-hidden": "true" }), text, live), details)));
    ticking = setInterval(elapsed, 1000);
    if (!root.hidden) thread.scrollTop = thread.scrollHeight;
  }
  if (pending.count !== now.queries.length) {
    pending.count = now.queries.length;
    pending.live.textContent = `데이터를 살펴보는 중, 쿼리 ${pending.count}개`;
    pending.details.hidden = !pending.count;
    fill(pending.queries, now.queries.map((q) => codeBlock(q)));
  }
  elapsed();
}

function elapsed() {
  if (pending) pending.text.textContent = `데이터를 살펴보는 중 · 쿼리 ${pending.count < 0 ? 0 : pending.count}개 · ${duration(pending.started)}`;
}

// --- empty states -------------------------------------------------------------------------------

function suggestions() {
  const { review, meta } = app.state;
  const found = (review?.metrics || []).filter((m) => m.file_status === "reviewed" && m.description)
    .slice(0, 3).map((m) => `${m.description} 알려줘`);
  for (const table of meta.tables) {
    if (found.length >= 4) break;
    if (table.description) found.push(`${table.description} 데이터를 요약해줘`);
  }
  if (found.length < 4 && meta.counts?.docs > 0) found.push("문서에서 중요한 내용을 찾아 요약해줘");
  return found.length ? found : ["어떤 데이터가 있는지 알려줘"];
}

function paintEmpty() {
  const { project, chat, meta, status } = app.state;
  if (!project || chat.entries.length || chat.running) { fill(emptyBox); return; }
  const syncing = project.busy === "sync";
  const goSources = () => app.go("sources");
  if (!project.sources.length) {
    fill(emptyBox, emptyState({ glyph: "src", title: "먼저 자료를 추가하세요", text: "질문하려면 분석할 자료가 필요합니다.",
      extra: app.stepsGuide(),
      actions: btn("자료 추가", () => { goSources(); openAdd(); }, { kind: "primary", glyph: "plus", attrs: { "data-key": "ask-add" } }) }));
  } else if (!project.warehouse.exists && syncing) {
    const info = syncInfo();
    fill(emptyBox, emptyState({ glyph: "sync", title: "자료를 읽는 중입니다", text: info.label,
      extra: h("div", { class: "stack" }, h("progress", { max: "100", value: info.percent, "aria-label": "동기화 진행" }),
        h("p", { class: "small muted" }, info.detail)),
      actions: btn("진행 상황 보기", goSources, { attrs: { "data-key": "ask-progress" } }) }));
  } else if (!project.warehouse.exists) {
    fill(emptyBox, emptyState({ glyph: "sync", title: "동기화하면 질문할 수 있어요", text: "등록한 자료를 한 번 읽어 와야 합니다.",
      extra: app.stepsGuide(),
      actions: btn("동기화", (e) => busy(e.currentTarget, async () => { goSources(); await startSync(); }),
        { kind: "primary", glyph: "sync", attrs: { "data-key": "ask-sync" } }) }));
  } else {
    const summary = [app.state.id, meta.counts && `표 ${num(meta.counts.tables)}개`, meta.counts && `문서 ${num(meta.counts.docs)}개`,
      `${app.when(project.warehouse.synced_at)} 동기화`].filter(Boolean).join(" · ");
    fill(emptyBox, emptyState({ glyph: "ask", title: "무엇이 궁금하세요?", text: summary,
      extra: status?.ai.ready && !syncing && h("div", { class: "suggest" }, suggestions().map((text, i) =>
        h("button", { type: "button", "data-key": `suggest-${i}`, onclick: () => reuse(text) }, text))) }));
  }
}

// --- composer -----------------------------------------------------------------------------------

const blocked = () => {
  const { project, status } = app.state;
  if (!project || !status || !project.warehouse.exists) return "wait";
  if (project.busy === "sync") return "sync";
  return status.ai.ready ? "" : "ai";
};

function paintSend() {
  const kind = running() ? "stop" : "send";
  if (kind !== sendKind) {
    sendKind = kind;
    fill(send, icon(kind === "stop" ? "stop" : "up"));
    send.setAttribute("aria-label", kind === "stop" ? "중지" : "보내기");
    send.classList.toggle("primary", kind === "send");
  }
  if (!send.hasAttribute("aria-busy")) send.disabled = kind === "send" && (!!blocked() || !input.value.trim());
}

function paintComposer() {
  const { project, status, chat } = app.state;
  composer.hidden = !project || (!project.warehouse.exists && !chat.entries.length);
  const reason = blocked();
  const key = [reason, reason === "ai" ? status.ai.reason : "", composerError?.message || ""].join("|");
  if (key !== whyKey) {
    whyKey = key;
    fill(why,
      composerError && callout("crit", h("p", { class: "message" }, composerError.message), { head: "질문을 보내지 못했습니다" }),
      reason === "sync" && callout("info", h("p", null, "동기화 중에는 질문할 수 없습니다."),
        { action: btn("진행 상황 보기", () => app.go("sources"), { kind: "small" }) }),
      reason === "ai" && callout("warn", h("p", null, status.ai.reason), { head: "AI 연결이 필요합니다.",
        action: btn("설정에서 연결하기", () => app.go("settings"), { kind: "small", attrs: { "data-key": "connect" } }) }));
  }
  input.disabled = !!reason && !running();
  note.textContent = status?.ai.destination
    ? `${status.ai.destination}${app.state.mode === "app" ? "" : " Enter로 보내고 Shift+Enter로 줄을 바꿉니다."}` : "";
  paintSend();
  grow();
}

async function submit() {
  const question = input.value.trim();
  if (!question || blocked() || running() || send.disabled) return;
  const { state } = app;
  const turn = state.turn;
  composerError = null;
  await busy(send, async () => {
    try {
      await app.api(`${app.base()}/chat`, "POST", { question });
      if (turn !== state.turn) return;
      input.value = "";
      grow();
      await app.loadChat();
    } catch (error) {
      if (turn !== state.turn) return;
      composerError = error;
      await app.loadStatus().catch(() => {});
    }
  });
  if (turn === state.turn && state.view === "ask") paint();
  app.schedule();
}

async function stop() {
  await busy(send, async () => {
    try {
      await app.api(`${app.base()}/chat/cancel`, "POST");
      await Promise.all([app.loadChat(), app.loadStatus()]);
    } catch (error) {
      app.fail(error);
    }
  });
  paint();
}

async function newConversation() {
  const sure = await confirmDialog({ title: "새 대화", ok: "새 대화",
    text: "지금까지의 대화를 지우고 새로 시작할까요? 저장된 리포트 파일은 남습니다." });
  if (!sure) return;
  try {
    await app.api(`${app.base()}/chat`, "DELETE");
    await app.loadChat();
    composerError = null;
    paint();
    input.focus();
    toast("새 대화를 시작합니다");
  } catch (error) {
    app.fail(error);
  }
}
