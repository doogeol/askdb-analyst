// 질문: one thread of question/answer blocks, each answer carrying its own evidence, the answer in
// the making with its expected time, and a composer that is never re-created (design §5, §8).
import { h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, openDialog, dataTable, emptyState,
  num, seconds, skeleton, tableButtons, copyText, cellText, viewhead } from "./ui.js";
import { renderText } from "./markdown.js";
import { deckViewer } from "./slides.js";
import { syncInfo, start as startSync, openAdd } from "./sources.js";

const STOPPED = "중지했습니다.";
const LONG = 25 * 60;  // seconds after which the limit is announced
const SOURCES_SHOWN = 5;
const PHASES = [["queued", "대기"], ["starting", "준비"], ["model", "모델 응답 대기"], ["query", "조회 실행"],
  ["finishing", "표와 차트 만드는 중"]];

let app, root, head, thread, emptyBox, items, pendingBox, composer, why, form, input, send, hint, note;
let shownCid = null, headKey = "", whyKey = "", sendKind = "", composerError = null, sending = false;
let position = null;  // null: show the latest
let pending = null, ticking = null;
const shown = new Map();   // entry id -> its element
const drafts = new Map();  // conversation id -> unsent text
const estimates = new Map();  // model name -> last seen estimate, for a conversation not yet made

export function init(given) {
  app = given;
  root = document.getElementById("v-ask");
  head = h("header", { class: "viewhead" });
  emptyBox = h("div");
  items = h("div", { class: "entries" });
  pendingBox = h("div");
  thread = h("div", { class: "thread" }, emptyBox, items, pendingBox);
  why = h("div", { class: "composer-why" });
  input = h("textarea", { id: "question", rows: "1", maxlength: "4000", "aria-label": "질문", enterkeyhint: "send",
    placeholder: "데이터에 대해 물어보세요", oninput: () => { grow(); paintSend(); },
    onkeydown: (e) => {
      // Enter sends in desktop mode only: phone keyboards have no Shift+Enter. Never during composition.
      if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || app.state.mode === "app") return;
      e.preventDefault();
      submit();
    } });
  send = h("button", { type: "submit", class: "btn iconbtn primary", "data-key": "send" });
  form = h("form", { class: "composer-box", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); if (runningItem()) stop(send); else submit(); } }, input, send);
  hint = h("p", { class: "composer-hint" });
  note = h("p", { class: "composer-note" });
  composer = h("div", { class: "composer" }, why, form, hint, note);
  root.append(head, thread, composer);
  new ResizeObserver(grow).observe(input);
}

export function reset() {
  clearThread();
  drafts.clear();
  estimates.clear();
  shownCid = null;
  input.value = "";
  headKey = "";
  fill(emptyBox);
}

export function leave() { position = nearBottom() ? null : thread.scrollTop; }

export function enter() {
  // `askdb doctor` in a terminal may have changed this since the page loaded.
  if (app.state.status && !app.state.status.ai.ready) app.loadStatus().then(paint, () => {});
  drawCharts();
  if (position === null) showLatest();
  else thread.scrollTop = position;
  toScrollTarget();
  grow();
}

// --- state --------------------------------------------------------------------------------------

// The loaded body of the open conversation, if it is the one that is open.
const current = () => (app.state.chat?.node?.id === app.state.cid ? app.state.chat : null);

const isReal = (cid) => !!cid && cid !== "new";

// The question being answered in this conversation. The tree is polled every second, so its
// item is fresher than the one that came with the conversation.
function runningItem() {
  const { cid, deleted } = app.state;
  if (!isReal(cid) || deleted) return null;
  const chat = current();
  const item = app.busyChat(cid) || chat?.running || null;
  return item && !chat?.entries.some((e) => e.id === item.id) ? item : null;
}

const node = () => {
  const { chats, cid } = app.state;
  return chats?.nodes?.find((n) => n.id === cid) || current()?.node || null;
};

const url = (cid) => `${app.base()}/chats/${cid}`;

// --- scrolling ----------------------------------------------------------------------------------

const nearBottom = () => thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;

// The newest answer from its question on; the answer in the making at its end.
function showLatest() {
  if (pending) thread.scrollTop = thread.scrollHeight;
  else if (items.lastElementChild) {
    thread.scrollTop += items.lastElementChild.getBoundingClientRect().top - thread.getBoundingClientRect().top - 8;
  }
}

// A search hit: bring its exchange to the top, once. Deferred, so that the `enter()` which follows
// a `paint()` in the same turn does not put the thread back where it was.
const toScrollTarget = () => queueMicrotask(scrollToEntry);

function scrollToEntry() {
  const id = app.state.scrollTo;
  if (!id || root.hidden) return;
  const target = shown.get(id);
  if (!target) {
    if (current()) app.state.scrollTo = null;  // not in this conversation
    return;
  }
  app.state.scrollTo = null;
  target.scrollIntoView({ block: "start" });
  target.classList.add("found");
  setTimeout(() => target.classList.remove("found"), 2000);
}

function grow() {
  if (!input.clientWidth) return;
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight}px`;
}

// --- paint --------------------------------------------------------------------------------------

export function paint() {
  const { project, cid } = app.state;
  if (cid !== shownCid) switchTo(cid);
  const chat = current();
  if (chat) remember(chat);
  paintHead();
  if (chat) paintEntries(chat);
  paintPending();
  paintEmpty();
  paintComposer();
  if (!project) fill(emptyBox, skeleton());
  toScrollTarget();
}

function clearThread() {
  shown.clear();
  fill(items);
  endPending();
  widths.disconnect();
  composerError = null;
  whyKey = sendKind = "";
  position = null;
}

function switchTo(cid) {
  if (isReal(shownCid) || shownCid === "new") drafts.set(shownCid, input.value);
  clearThread();
  fill(emptyBox);
  shownCid = cid;
  input.value = drafts.get(cid) || "";
}

const modelName = () => {
  const ai = app.state.status?.ai;
  return ai ? `${ai.label}|${ai.model_label}` : "";
};

function remember(chat) {
  if (modelName()) estimates.set(modelName(), chat.estimate);
}

// --- viewhead -----------------------------------------------------------------------------------

function folders(from) {
  const nodes = app.state.chats?.nodes || [];
  const found = [];
  for (let id = from; id && found.length < 8;) {
    const folder = nodes.find((n) => n.id === id);
    if (!folder) break;
    found.unshift(folder.title);
    id = folder.parent;
  }
  return found;
}

function paintHead() {
  if (head.querySelector("input")) return;  // a rename is being typed there
  const { cid, mode, newParent, deleted } = app.state;
  const found = isReal(cid) && !deleted ? node() : null;
  const title = found ? found.title : cid === "new" ? "새 대화" : "질문";
  const crumbs = [app.state.id, ...folders(found ? found.parent : cid === "new" ? newParent : null)].filter(Boolean);
  const answering = !!runningItem();
  const key = JSON.stringify([mode, cid, title, crumbs, found?.pinned, !!found, answering]);
  if (key === headKey) return;
  headKey = key;

  const appMode = mode === "app";
  const newButton = appMode && btn(null, () => app.newChat(found?.parent ?? null),
    { kind: "quiet iconbtn", glyph: "edit", attrs: { "aria-label": "새 대화", "data-tip": "새 대화", "data-key": "new-chat" } });
  const exportName = "Markdown으로 내보내기";
  const actions = [];
  if (appMode) actions.push(newButton);
  else if (found) {
    actions.push(
      btn("새 창", () => app.openWindow(cid), { kind: "quiet small", glyph: "window", attrs: { "data-key": "open-window" } }),
      h("a", { class: "btn quiet small", href: app.exportUrl(cid), download: "", "data-key": "export", title: exportName },
        icon("export"), "내보내기"));
  }
  const menu = found && [
    appMode && { label: "새 창에서 열기", icon: "window", onSelect: () => app.openWindow(cid) },
    { label: "이름 바꾸기", icon: "edit", onSelect: () => renameDialog(found) },
    { label: found.pinned ? "고정 해제" : "고정", icon: "pin", onSelect: () => patch(found.id, { pinned: !found.pinned }) },
    { label: "이동…", icon: "move", onSelect: () => moveDialog(found) },
    appMode && { label: exportName, icon: "export", onSelect: () => download(app.exportUrl(cid)) },
    "sep",
    { label: "삭제", icon: "trash", danger: true, disabled: answering, onSelect: () => remove(found) },
  ].filter(Boolean);
  const next = viewhead({
    title, crumbs, actions: actions.filter(Boolean), menu: menu || null,
    // viewhead puts the old title back and reports when this rejects.
    titleEdit: found ? (value) => app.mutateChats(() => app.api(url(found.id), "PATCH", { title: value })) : null,
  });
  head.replaceWith(next);
  head = next;
}

function download(href) {
  const link = h("a", { href, download: "", hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
}

async function patch(id, change) {
  try {
    await app.mutateChats(() => app.api(url(id), "PATCH", change));
  } catch (error) {
    app.fail(error);
  }
  paint();
}

function renameDialog(chat) {
  const field = h("input", { type: "text", class: "input", maxlength: "80", value: chat.title,
    "aria-label": "대화 이름", autocomplete: "off" });
  const ok = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "이름 바꾸기",
    body: h("div", { class: "field" }, field),
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const title = field.value.trim();
      if (!title) { field.focus(); return; }
      try {
        await app.mutateChats(() => app.api(url(chat.id), "PATCH", { title }));
        dialog.close();
        paint();
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
  field.focus();
  field.select();
}

function moveDialog(chat) {
  const all = (app.state.chats?.nodes || []).filter((n) => n.type === "folder");
  const choice = (id, title, depth) => {
    const radio = h("input", { type: "radio", name: "move-to", value: id || "", checked: (chat.parent || null) === id });
    const label = h("label", { class: "check move-row" }, radio, icon("folder"), h("span", null, title));
    label.style.paddingLeft = `${depth * 16}px`;
    return label;
  };
  const rows = (parent, depth) => all.filter((f) => f.parent === parent)
    .flatMap((f) => [choice(f.id, f.title, depth), ...rows(f.id, depth + 1)]);
  const list = h("div", { class: "move-list", role: "radiogroup", "aria-label": "옮길 폴더" },
    choice(null, "루트", 0), rows(null, 1));
  const ok = h("button", { type: "submit", class: "btn primary" }, "이동");
  const dialog = openDialog({
    title: "이동",
    body: list,
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const parent = list.querySelector("input:checked")?.value || null;
      try {
        await app.mutateChats(() => app.api(url(chat.id), "PATCH", { parent }));
        dialog.close();
        paint();
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
  list.querySelector("input:checked")?.focus();
}

async function remove(chat) {
  const sure = await confirmDialog({
    title: "대화 삭제", ok: "삭제", danger: true,
    text: `‘${chat.title}’ 대화를 삭제할까요? 질문 ${num(chat.count || 0)}개가 지워집니다.`,
  });
  if (!sure) return;
  try {
    await app.mutateChats(() => app.api(url(chat.id), "DELETE"));
    drafts.delete(chat.id);
    if (app.state.cid === chat.id) app.newChat(chat.parent ?? null);
  } catch (error) {
    app.fail(error);
  }
}

// --- entries ------------------------------------------------------------------------------------

function paintEntries(chat) {
  const entries = chat.entries;
  const ids = new Set(entries.map((e) => e.id));
  for (const [id, element] of shown) if (!ids.has(id)) { element.remove(); shown.delete(id); }
  const added = entries.filter((e) => !shown.has(e.id));
  if (!added.length) return;
  const follow = nearBottom() || !shown.size;
  for (const entry of added) {
    const element = entryNode(chat.node.id, entry);
    shown.set(entry.id, element);
    items.append(element);
  }
  if (pending && ids.has(pending.id)) endPending();
  drawCharts();  // now, so that scrolling counts their height
  if (follow && !root.hidden) showLatest();
}

function reuse(question) {
  input.value = question;
  grow();
  paintSend();
  input.focus();
}

function questionBlock(question, id) {
  const text = h("p", { class: "q-text" }, question);
  return h("div", { class: "qblock" },
    h("div", { class: "q-head" }, h("span", { class: "q-label" }, "질문"),
      h("div", { class: "q-acts" },
        btn("다시 질문", () => reuse(question), { kind: "quiet small", attrs: { "data-key": `${id}-again` } }),
        btn("복사", () => copyText(question, text), { kind: "quiet small", attrs: { "data-key": `${id}-qcopy` } }))),
    text);
}

function headline(error) {
  if (error.includes("인증")) return { head: "AI 연결을 확인하세요", settings: true };
  if (error.includes("연결 테스트")) return { head: "답을 만들지 못했습니다", settings: true };
  if (error.includes("한도")) return { head: "요청이 많아 잠시 쉬어야 합니다" };
  if (error.includes("연결할 수 없습니다")) return { head: "AI 서비스에 연결하지 못했습니다" };
  return { head: "답을 만들지 못했습니다" };
}

function errorBlock(entry) {
  const again = btn("다시 질문", () => reuse(entry.question), { kind: "small", attrs: { "data-key": `${entry.id}-retry` } });
  if (entry.error === STOPPED) return callout("info", h("p", null, "답변을 중지했습니다."), { action: again });
  const { head: title, settings } = headline(entry.error);
  return callout("crit", h("p", { class: "message" }, entry.error), {
    head: title,
    action: h("div", { class: "row" },
      settings && btn("설정에서 연결하기", () => app.go("settings"), { kind: "small" }), again),
  });
}

// What markdown.js asks its caller to build.
function context(cid, entry) {
  let blocks = 0;
  const entryUrl = `${url(cid)}/entries/${encodeURIComponent(entry.id)}`;
  return {
    codeBlock: (text, { lang }) => codeBlock(text, { lang, key: `${entry.id}-code-${blocks++}` }),
    htmlPreview: (code, index) => previewCard(`${entryUrl}/html/${index}`, code, `${entry.id}-html-${index}`),
    deck: (code, index) => deckViewer({
      app, code, source: `${entryUrl}/deck?block=${index}`, file: `${entryUrl}/deck.pptx?block=${index}`,
    }),
    table: (align, headCells, rows) => markdownTable(align, headCells, rows, `${entry.id}-md-${blocks++}`),
    openExternal: app.openExternal,
  };
}

function markdownTable(align, headCells, rows, key) {
  const cls = (i) => (align[i] === "right" ? "n" : align[i] === "center" ? "c" : null);
  const body = rows.map((row) => h("tr", null, row.map((cell, i) => {
    const td = h("td", { class: cls(i) }, cell);
    if (td.textContent.length > 32) td.classList.add("wrap");
    return td;
  })));
  return h("div", { class: "card tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표", "data-scroll": key },
      h("table", null,
        h("thead", null, h("tr", null, headCells.map((cell, i) => h("th", { class: cls(i), scope: "col" }, cell)))),
        h("tbody", null, body))));
}

// The page a model wrote: framed with every sandbox restriction, from its own strict route.
function previewCard(src, code, key) {
  const frame = h("div", { class: "preview-frame" }, h("iframe", { sandbox: "", src, title: "HTML 미리보기",
    loading: "lazy", referrerpolicy: "no-referrer" }));
  const source = h("div", { class: "preview-code", hidden: true });
  const choose = (value) => {
    frame.hidden = value !== "view";
    source.hidden = value === "view";
    if (value !== "view" && !source.childElementCount) fill(source, codeBlock(code, { lang: "html", key: `${key}-code` }));
  };
  const option = (value, label) => h("label", null,
    h("input", { type: "radio", name: key, value, checked: value === "view", "data-key": `${key}-${value}`,
      onchange: () => choose(value) }),
    h("span", null, label));
  return h("div", { class: "card preview" },
    h("div", { class: "preview-bar" },
      h("div", { class: "seg", role: "radiogroup", "aria-label": "보기 방식" }, option("view", "미리보기"), option("code", "코드")),
      h("a", { class: "btn quiet small", href: src, target: "_blank", rel: "noopener noreferrer" },
        icon("window"), "새 창에서 보기"),
      h("p", { class: "preview-note" }, "스크립트와 외부 자원은 차단됩니다.")),
    frame, source);
}

function sourcesRow(sources) {
  if (!sources?.length) return null;
  return h("div", { class: "files" },
    h("span", { class: "files-label" }, "참고한 파일"),
    h("ul", null, sources.slice(0, SOURCES_SHOWN).map((s) => {
      const text = `${s.source} · ${s.path}${s.lines ? `:${s.lines}` : ""}`;
      return h("li", { title: text }, text);
    })),
    sources.length > SOURCES_SHOWN && h("span", { class: "files-more" }, `외 ${num(sources.length - SOURCES_SHOWN)}개`));
}

function entryNode(cid, entry) {
  const result = entry.result;
  const single = result && result.columns.length === 1 && result.rows.length === 1;
  const queries = entry.queries || [];
  const tokens = entry.tokens || { in: 0, out: 0 };
  const how = h("div", { class: "card how", hidden: true, id: `how-${entry.id}` });
  const deck = h("div", { class: "auto-deck", hidden: true, id: `deck-${entry.id}` });
  const panelButton = (label, glyph, panel, build, key) => {
    const button = btn(label, () => {
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
      if (!panel.hidden && !panel.childElementCount) build();
    }, { kind: "quiet small", glyph, attrs: { "aria-expanded": "false", "aria-controls": panel.id, "data-key": key } });
    return button;
  };
  const entryUrl = `${url(cid)}/entries/${encodeURIComponent(entry.id)}`;
  const explain = entry.sql || queries.length || tokens.in || tokens.out || entry.artifact;
  const facts = [result && `${num(result.rows.length)}${result.truncated ? "+" : ""}행`, `쿼리 ${num(queries.length)}개`,
    typeof entry.seconds === "number" && seconds(Math.round(entry.seconds)), entry.at?.slice(11, 16),
    entry.backend, entry.model].filter(Boolean).join(" · ");

  const answer = h("article", { class: "answer", "aria-label": `답변: ${entry.question}` },
    single && h("div", { class: "stat" }, h("span", { class: "label" }, result.columns[0]),
      h("span", { class: "value" }, result.rows[0][0] === null ? "–" : cellText(result.rows[0][0]))),
    entry.text && h("div", { class: "md" }, renderText(entry.text, context(cid, entry))),
    entry.clarification && callout("info", h("p", { class: "message" }, entry.clarification), {
      head: "확인이 필요해요", glyph: "ask", action: btn("답하기", () => input.focus(), { kind: "small" }),
    }),
    entry.assumptions?.length > 0 && callout("warn", h("ul", null, entry.assumptions.map((a) => h("li", null, a))),
      { head: "이렇게 가정했어요" }),
    entry.error && errorBlock(entry),
    entry.chart && chartCard(entry.chart),
    result && !single && dataTable(result, { first: 8, key: `${entry.id}-table`, label: `결과 표: ${entry.question}` }),
    sourcesRow(entry.sources),
    h("div", { class: "evidence" }, h("span", { class: "facts" }, facts),
      explain && panelButton("계산 방법", "code", how, () => fillHow(how, entry), `${entry.id}-how`),
      result && tableButtons(result, entry.question, entry.id),
      (entry.text || result) && panelButton("슬라이드", "slides", deck, () => fill(deck, deckViewer({
        app, source: `${entryUrl}/deck?block=auto`, file: `${entryUrl}/deck.pptx?block=auto`,
      })), `${entry.id}-slides`),
      entry.text && btn("답 복사", () => copyText(entry.text, null, "답변을 복사했습니다"),
        { kind: "quiet small", glyph: "copy", attrs: { "data-key": `${entry.id}-answer-copy` } })),
    how, deck);
  return h("div", { class: "entry" }, questionBlock(entry.question, entry.id), answer);
}

function fillHow(how, entry) {
  const queries = entry.queries || [];
  const tokens = entry.tokens || { in: 0, out: 0 };
  fill(how,
    entry.sql && [h("h3", null, "최종 SQL"), codeBlock(entry.sql, { lang: "sql", key: `${entry.id}-sql` }),
      h("div", { class: "row" }, btn("SQL 화면에서 열기", () => app.openSql(entry.sql), { kind: "small", glyph: "table" }))],
    queries.length > 0 && h("details", { open: !entry.sql }, h("summary", null, `살펴본 쿼리 ${num(queries.length)}개`),
      queries.map((q, i) => codeBlock(q, { lang: "sql", key: `${entry.id}-q${i}` }))),
    (tokens.in > 0 || tokens.out > 0)
      && h("p", { class: "how-tokens" }, `토큰 입력 ${num(tokens.in)} · 출력 ${num(tokens.out)}`),
    entry.artifact && h("div", null, h("p", { class: "how-tokens" }, "리포트 파일"),
      codeBlock(entry.artifact, { key: `${entry.id}-artifact` })));
}

// --- charts -------------------------------------------------------------------------------------

// Drawn at the width they have, and again when it changes.
let resizing = null;
const widths = new ResizeObserver((entries) => {
  const waiting = entries.map((e) => e.target).filter((box) => {
    if (!box.childElementCount) { draw(box); return false; }
    return Math.round(box.clientWidth) !== box.drawnAt;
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

const drawCharts = () => items.querySelectorAll(".figure>.chart").forEach(draw);

function chartCard(spec) {
  const box = h("figure", { class: "chart" });
  box.spec = spec;
  widths.observe(box);
  return h("div", { class: "card figure" }, box);
}

// --- the answer being made ----------------------------------------------------------------------

function estimateText(estimate) {
  if (!estimate?.n) return "이 모델로 답한 기록이 아직 없어 예상 시간을 알 수 없습니다.";
  if (estimate.n < 3) return `지난번 ${seconds(Math.round(estimate.last))}`;
  return `보통 ${seconds(Math.round(estimate.median))}, 대부분 ${seconds(Math.round(estimate.p80))} 안 (최근 ${num(estimate.n)}건)`;
}

function endPending() {
  clearInterval(ticking);
  ticking = pending = null;
  if (pendingBox) fill(pendingBox);
}

function paintPending() {
  const item = runningItem();
  if (!item) { endPending(); return; }
  const follow = nearBottom();
  let made = false;
  if (!pending || pending.id !== item.id) {
    endPending();
    made = true;
    const stopButton = btn("중지", () => stop(stopButton), { kind: "small", glyph: "stop", attrs: { "data-key": "pending-stop" } });
    const list = h("ol", { class: "steps-list" });
    const queries = h("div", { class: "steps-sql" });
    const summary = h("summary", null, "실행한 쿼리 보기");
    const count = h("span", { class: "steps-count" });
    const details = h("details", null, summary, queries);
    const box = h("div", { class: "steps-queries", hidden: true }, count, details);
    const time = h("p", { class: "steps-time" });
    const bar = h("progress", { max: "100", value: "0", "aria-label": "예상 시간 대비 진행", hidden: true });
    const live = h("p", { class: "sr", "aria-live": "polite" });
    pending = { id: item.id, item, list, box, count, queries, shownQueries: -1, time, bar, live };
    fill(pendingBox, h("div", { class: "entry pending" }, questionBlock(item.question, item.id),
      h("article", { class: "answer", "aria-label": "답변 작성 중" },
        h("section", { class: "card steps-card" },
          h("div", { class: "steps-head" }, h("span", { class: "spin", "aria-hidden": "true" }),
            h("b", null, "답변 작성 중"), stopButton),
          list, box, time, bar, live))));
    ticking = setInterval(tickPending, 1000);
  }
  pending.item = item;
  const queries = item.queries || [];
  if (pending.shownQueries !== queries.length) {
    pending.shownQueries = queries.length;
    pending.box.hidden = !queries.length;
    pending.count.textContent = `조회 ${num(queries.length)}개 실행`;
    fill(pending.queries, queries.map((q, i) => codeBlock(q, { lang: "sql", key: `${item.id}-live-${i}` })));
  }
  tickPending();
  if (!root.hidden && (made || follow)) thread.scrollTop = thread.scrollHeight;
}

function phaseRows(item, now) {
  const spent = new Map();
  const phases = item.phases || [];
  phases.forEach(([name, at], i) => {
    const until = i + 1 < phases.length ? Date.parse(phases[i + 1][1]) : now;
    spent.set(name, (spent.get(name) || 0) + Math.max(0, (until - Date.parse(at)) / 1000));
  });
  return PHASES.flatMap(([name, label]) => {
    const active = item.phase === name;
    // A finished query or table step is told by the query count, not by a row of its own.
    if (!active && (!spent.has(name) || name === "query" || name === "finishing")) return [];
    let text = label, extra = null;
    if (name === "queued" && active) {
      text = "대기 중";
      if (item.ahead > 0) text += ` · 앞에 ${num(item.ahead)}개`;
    } else if (name === "model" && item.turn > 0) text += ` · ${num(item.turn)}번째 응답`;
    else if (name === "query") text += ` (${num((item.queries || []).length)}번째)`;
    if (name === "starting") extra = "AI를 시작하고 조회 도구를 연결";
    return [h("li", { class: active ? "active" : "done" },
      h("span", { class: "mark", "aria-hidden": "true" }, active ? "●" : "✓"),
      h("span", { class: "label" }, text),
      !active && h("span", { class: "took" }, seconds(Math.round(spent.get(name)))),
      extra && h("span", { class: "extra" }, extra))];
  });
}

function tickPending() {
  if (!pending) return;
  const { item, list, time, bar, live } = pending;
  const now = Date.now();
  fill(list, phaseRows(item, now));
  const started = item.started_at ? Date.parse(item.started_at) : null;
  const elapsed = started ? Math.max(0, (now - started) / 1000) : 0;
  const estimate = item.estimate;
  const measured = estimate?.n >= 3 && estimate.p80 > 0 && started;
  const over = !!measured && elapsed > estimate.p80;
  const lines = [started ? `경과 ${seconds(Math.floor(elapsed))} · ${estimateText(estimate)}` : estimateText(estimate)];
  if (over) lines.push("평소보다 오래 걸리고 있습니다. 계속 기다리거나 중지할 수 있습니다.");
  if (typeof item.limit === "number" && elapsed > LONG) {
    lines.push(`${Math.round(item.limit / 60)}분이 되면 자동으로 중지합니다.`);
  }
  time.textContent = lines.join("\n");
  bar.hidden = !measured;
  if (measured) bar.value = Math.min(100, Math.round((elapsed / estimate.p80) * 100));
  bar.classList.toggle("over", over);
  // Read out only when the step changes, not every second.
  const label = PHASES.find(([name]) => name === item.phase)?.[1] || "";
  const queries = (item.queries || []).length;
  const summary = `답변 작성 중: ${label}${queries ? `, 조회 ${queries}개` : ""}${over ? ", 평소보다 오래 걸림" : ""}`;
  if (live.textContent !== summary) live.textContent = summary;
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
  const { project, cid, deleted, meta, status } = app.state;
  const chat = current();
  if (!project || deleted || items.childElementCount || pending) { fill(emptyBox); return; }
  if (isReal(cid) && !chat) { fill(emptyBox, skeleton()); return; }
  if (!cid) { fill(emptyBox); return; }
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

// Why a question cannot be sent now; "" when it can.
function blocked() {
  const { project, status, chats, cid, deleted } = app.state;
  if (deleted) return "gone";
  if (!project || !status || !cid || !project.warehouse.exists) return "wait";
  if (project.busy === "sync" || chats?.busy === "sync") return "sync";
  return status.ai.ready ? "" : "ai";
}

function paintSend() {
  const kind = runningItem() ? "stop" : "send";
  if (kind !== sendKind) {
    sendKind = kind;
    fill(send, icon(kind === "stop" ? "stop" : "up"));
    send.setAttribute("aria-label", kind === "stop" ? "중지" : "보내기");
    send.classList.toggle("primary", kind === "send");
  }
  if (!send.hasAttribute("aria-busy")) {
    send.disabled = kind === "send" && (sending || !!blocked() || !input.value.trim());
  }
}

function paintComposer() {
  const { project, status, cid, deleted, mode } = app.state;
  const chat = current();
  composer.hidden = !project || !cid
    || (!deleted && !project.warehouse.exists && !chat?.entries.length && !items.childElementCount);
  const reason = blocked();
  const key = [reason, reason === "ai" ? status.ai.reason : "", composerError?.message || ""].join("|");
  if (key !== whyKey) {
    whyKey = key;
    fill(why,
      reason === "gone" && callout("warn", h("p", null, "이 대화는 다른 창에서 삭제됐습니다."),
        { action: btn("새 대화", () => app.newChat(), { kind: "small", attrs: { "data-key": "gone-new" } }) }),
      composerError && callout("crit", h("p", { class: "message" }, composerError.message), { head: "질문을 보내지 못했습니다" }),
      reason === "sync" && callout("info", h("p", null, "동기화 중에는 질문할 수 없습니다."),
        { action: btn("진행 상황 보기", () => app.go("sources"), { kind: "small" }) }),
      reason === "ai" && callout("warn", h("p", null, status.ai.reason), { head: "AI 연결이 필요합니다.",
        action: btn("설정에서 연결하기", () => app.go("settings"), { kind: "small", attrs: { "data-key": "connect" } }) }));
  }
  const answering = !!runningItem();
  form.hidden = reason === "gone";
  input.disabled = !answering && (reason === "sync" || reason === "ai" || (!!project && !project.warehouse.exists));
  hint.textContent = reason === "gone" ? "" : answering
    ? "이 대화는 답변 중입니다. 다른 대화에서는 바로 질문할 수 있습니다."
    : expected();
  hint.hidden = !hint.textContent;
  note.textContent = reason !== "gone" && status?.ai.destination
    ? `${status.ai.destination}${mode === "app" ? "" : " Enter로 보내고 Shift+Enter로 줄을 바꿉니다."}` : "";
  note.hidden = !note.textContent;
  paintSend();
  grow();
}

// A conversation not yet made has no estimate of its own: the last one seen for this model is used.
function expected() {
  const { cid, status } = app.state;
  const chat = current();
  if (!status?.ai.ready) return "";
  if (chat) return `예상 답변 시간: ${estimateText(chat.estimate)}`;
  return cid === "new" && estimates.has(modelName()) ? `예상 답변 시간: ${estimateText(estimates.get(modelName()))}` : "";
}

async function submit() {
  const question = input.value.trim();
  if (!question || sending || blocked() || runningItem()) return;
  const { state } = app;
  const project = state.id, from = state.cid;
  let cid = from, failed = null;
  sending = true;
  composerError = null;
  await busy(send, async () => {
    try {
      if (cid === "new") {
        const made = await app.mutateChats(() => app.api(`${app.base(project)}/chats`, "POST",
          { type: "chat", parent: state.newParent ?? null }));
        cid = made.node.id;
      }
      await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}/ask`, "POST", { question }));
    } catch (error) {
      failed = error;
    }
  });
  sending = false;
  if (state.id !== project) return;
  const stayed = state.cid === from;
  if (stayed && from === "new" && cid !== "new") {
    // Even when the question was refused: asking again must not make a second conversation.
    shownCid = cid;
    drafts.delete("new");
    app.chatCreated(cid);
  }
  if (!failed) {
    drafts.delete(from);
    drafts.delete(cid);
    if (state.cid === cid) {
      input.value = "";
      grow();
    }
  } else if (stayed) {
    composerError = failed;
    await app.loadStatus().catch(() => {});
  } else {
    app.fail(failed);
  }
  if (state.cid === cid && isReal(cid)) await app.loadChat().catch(app.fail);
  if (state.view === "ask") paint();
  if (!failed && state.cid === cid) thread.scrollTop = thread.scrollHeight;
  app.schedule();
}

async function stop(button) {
  const cid = app.state.cid;
  if (!isReal(cid)) return;
  await busy(button, async () => {
    try {
      await app.mutateChats(() => app.api(`${url(cid)}/cancel`, "POST"));
      await app.loadChat();
    } catch (error) {
      app.fail(error);
    }
  });
  paint();
}
