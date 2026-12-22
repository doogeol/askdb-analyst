// 질문: one thread of question/answer blocks, each answer carrying its own evidence, the answer in
// the making with its expected time, and a composer that is never re-created (design §5, §8).
import * as formats from "./writing.js";
import { diagramNode } from "./wikidiagram.js";
import { checkIn } from "./tableqa.js";
import { scheduleNode, todayLocal } from "./scheduleview.js";
import { mindmapNode } from "./mindmap.js";
import { createFrom as createMindmap } from "./mindmapjobs.js";
import { openChatShare } from "./wikishare.js";
import { ASKED, textArt } from "./boxdiagram.js";
import * as visuals from "./visuals.js";
import * as vplan from "./visualplan.js";
import * as perfline from "./perfline.js";
import { h, icon, fill, btn, busy, callout, codeBlock as plainCode, confirmDialog, openDialog, dataTable, emptyState,
  num, seconds, tableButtons, copyText, copyOrShow, downloadFrom, iconButton, openMenu, cellText, toast, viewhead,
  when, floatingOpen, summary, openPopover, scopeList, questionScopeList, koreanCount } from "./ui.js";
import { renderInto, renderText } from "./markdown.js";
import * as keywords from "./keywords.js";
import { fitFrame, fitId, routeMessage } from "./appfit.js";
import { deckViewer, exportDeck } from "./slides.js";
import { syncInfo, itemLine, itemNode, start as startSync, openAdd } from "./sources.js";
import { appButton } from "./tabs.js";
import * as width from "./width.js";
import * as diffView from "./diff.js";
import * as showView from "./show.js";
import { openGraph } from "./wikigraph.js";
import * as citeView from "./cite.js";
import * as basisView from "./basis.js";
import * as followups from "./followups.js";
import * as scrollbottom from "./scrollbottom.js";
import * as saved from "./saved.js";
import * as wikinotes from "./wikinotes.js";
import * as correct from "./correct.js";
import * as board from "./board.js";
import * as syncwork from "./syncwork.js";
import * as objects from "./dashobj.js";
import * as files from "./files.js";
import * as upload from "./upload.js";
import * as pictures from "./pictures.js";
import * as evals from "./evals.js";
import * as models from "./models.js";
import * as connections from "./connections.js";
import * as relpics from "./relpics.js"; // relpics
import * as koguard from "./koguard.js";
import * as wikisend from "./wikisend.js";
import * as research from "./research.js";  // research.js: 딥리서치
import * as ext from "./extensions.js";
import * as fit from "./fit.js";  // fit.js: the control row stays inside the box (design-responsive)
import * as noteref from "./noteref.js";  // note chat: [§3] citations
import * as notescope from "./notescope.js";  // note chat: 위키 범위

// A code block scrolls and takes the keyboard focus: it is a named region (the name says what is in it).
const codeBlock = (text, options = {}) => {
  const box = plainCode(text, options);
  const pre = box.querySelector("pre.code");
  pre?.setAttribute("role", "region");
  pre?.setAttribute("aria-label", options.lang === "sql" ? "SQL 코드" : "코드");
  return box;
};

const STOPPED = "중지했습니다.";
const ESC_HINT = "Esc 두 번으로 중지";
const NOTE_SHORT = "질문과 조회 결과는 연결된 모델로 전송됩니다.";
// 일반 대화 (design-plain-chat): a conversation that needs no data category. The model gets no tools and no data
// unless the person asks: the conversation's search switch, or @ picks for one message.
const NOTE_PLAIN = "질문과 대화 내용만 연결된 모델로 전송됩니다.";
const KINDS = { data: "자료 질문", plain: "일반 대화" };  // the kind of a conversation (not the answer mode)
const KIND_GLYPHS = { data: "table", plain: "chat" };
const PLAIN_NOTICE = "이 대화에는 등록한 자료가 사용되지 않습니다";
const PLAIN_SEARCH = "필요하면 등록한 모든 자료를 찾아봅니다";
const MAX_PICKS = 20;  // plainchat.MAX_PICKS
const LONG = 25 * 60;  // seconds after which the limit is announced
const SOURCES_SHOWN = 5;
const ROWS_SHOWN = 50;  // files of a result that get an 열기 button
// `source/path`, `source/path:12` or `source/path:12-15`
const REFERENCE = /^([^/\n]+)\/([^:\n]*[^:/\n])(?::(\d{1,7})(?:-(\d{1,7}))?)?$/;
const PHASES = [["queued", "대기"], ["starting", "준비"], ["compacting", "앞부분 대화를 요약하는 중"],
  ["model", "모델 응답 대기"], ["query", "조회 실행"], ["continuing", "이어서 쓰는 중…"], ["finishing", "표와 차트 만드는 중"]];

// Chat attachments (design §10). The types are uploads.ACCEPTED (tests/test_attach.py compares);
// a name without an extension is left to the server, which reads it.
const EXTENSIONS = ("adoc asm asp aspx bat c cc cfg cjs clj cmake cmd conf cpp cs cshtml css csv cxx dart docx eml erl ex exs "
  + "f90 go gradle graphql groovy h hh hpp htm html hwp hwpx ini java js json json5 jsonl jsp jsx kt kts less log lua m md "
  + "asciidoc creole markdown mdown mediawiki mkd org pod rdoc textile wiki mjs mk mm msg ndjson parquet pas pdf php pl pm pptx properties proto ps1 py r rb rs rst sbt scala scss sh sql svelte "
  + "swift tf toml ts tsv tsx txt vb vue xlsx xml yaml yml"
  + " png jpg jpeg gif webp bmp mp4 m4v webm"  // photos and videos (design 0.7b §2.1)
  + " svg tif tiff emf wmf emz wmz").split(" ");  // pictures that are read, not shown (그림 읽기)
const MAX_ATTACHED = 10, MAX_BYTES = 50_000_000;
const UNREAD = ["uploading", "reading"];  // a question waits for these
const READING = "파일을 읽는 중입니다";
const QUIET = 180;  // seconds in one step before the person is told what is being waited for
const NOTICE = "첨부한 파일은 이 프로젝트의 자료(첨부)로 저장되어 다음 질문에도 쓰입니다. 원본 파일은 AI로 보내지 않습니다.";
const WORDS = { uploading: "올리는 중", reading: "읽는 중", ready: "준비됨", failed: "읽지 못함", stalled: "읽지 못함",
  refused: "올리지 못함" };

// Shared by every question view on purpose: `working` (the tab bar of one group stops a chat through it),
// `estimates` (a cache) and the counter that makes ids and item keys.
const working = new Set();  // conversations whose send or stop request is on its way
const estimates = new Map();  // model name -> last seen estimate, for a conversation not yet made
let serial = 0;
const made = [];  // every question view made by create()
// A running app could still send what it holds out through a name lookup the browser makes for a link
// (docs/release-notes-0.8.2.md 알려진 한계): the rows go in only after a warning and a second yes.
export const APP_DATA_WARN = "이 앱이 표의 내용을 볼 수 있습니다. 앱이 악의적이면 인터넷 이름 조회를 통해 내용이 밖으로 나갈 수 있습니다. 신뢰하는 앱에만 켜세요.";
export const REDRAW = "방금 답에서 글자로 그린 그림을 다이어그램(```diagram 블록)으로 다시 그려줘. 선 문자로 그리지 마.";

// One question view in `host` (the section of the one view, or a group's body). `app` is the app object, or the
// dock's facade of one group. Returns the instance: { paint, enter, reset, advanced, renameDialog, runFrame,
// webProgress, aiFix, stopChat, stopAll, root, front }.
export const MODES = [
  ["auto", "자동", "질문을 보고 가볍게, 보통, 깊게 가운데 고릅니다."],
  ["light", "가벼운", "빠르게: 추론을 낮추고 검사 일부를 건너뛰어 빨리 답합니다. 설명이 짧습니다."],
  ["normal", "보통", "한 번에 조사해 답합니다. 두 갈래 질문이면 보조가 하나 돕습니다."],
  ["deep", "깊은", "꼼꼼하게(느림): 보조가 나눠 조사한 뒤 하나로 답합니다. 모델을 여러 번 불러 오래 걸립니다."],
];

export function create(app, host) {
let root, head, thread, emptyBox, olderBox, items, newerBox, pendingBox, followBox, composer, why, chips, form, input, send, hint, note, noteText, noteInfo, usage;
let noteEstimate = "";  // the estimate that opens the note line (one line, design §5.9)
let graph = null;  // a single answer graph belongs to this chat pane
let shownCid = null, headKey = "", whyKey = "", chipKey = "", sendKind = "", composerError = null;
let formatButton, onceButton, scopeButton, modeButton, visualButton, categories = [], sourceNames = [];  // of the open project, for the scope chip; the wiki is one of the sources
let kindButton, pickButton, plainLine, plainText, searchBox, wikiButton, wikiLine;  // 일반 대화: the mode chip, @자료, the notice and its switch
const markers = new Map();  // "index:mode" -> the line drawn before that entry (node.switches)
let jump, jumpText, escArmed = null;  // the pill to the last line; the timer of the first Esc
let tail;  // scrollbottom.js: the thread lands at its last line and follows it until the reader goes up
const FRESH = "맨 아래로 (새 내용)";
let pending = null, ticking = null;
const shown = new Map();   // entry id -> its element

let modelBar, savedList, deep;  // the model bar, the saved questions and the 딥리서치 cards of this view
let clip, picker, tray, drop, trayKey = "", noticed = false;
let waitLine = null, leaving = false;  // what a held question waits for; "send without" is under way
let extButton, extPending;  // 외부 도구·스킬 picker and the '물어보고 실행' cards (extensions.js)
let photo, photoPicker, shots, shotKey = "", dropHead, dropSub;  // pictures to show the AI (pictures.js)
let support = { key: null, value: null };  // whether they may be sent: /image-support for `key`
let shotLine, shotMoved = "";  // what is being done to the pictures, or where one was moved to
let shotQueue = Promise.resolve();  // pictures are read and shrunk one at a time: twenty at once would fill the memory
let queue = Promise.resolve();  // attached files are sent one by one
const freshBatch = () => ({ timer: null, poll: null, sync: null, after: 0, active: new Set() });
let unread = freshBatch();

function init() {
  root = host;
  head = h("header", { class: "viewhead" });
  emptyBox = h("div", { class: "ask-start" });
  olderBox = h("div", { class: "row", hidden: true });
  items = h("div", { class: "entries" });
  newerBox = h("div", { class: "row", hidden: true });
  pendingBox = h("div");
  followBox = h("div");
  // The pill shown while the thread is scrolled up: 새 답 when one arrived below (design §11.2), else 맨 아래로.
  jumpText = h("span");
  jump = h("div", { class: "jump", role: "status", hidden: true },
    btn(jumpText, toLatest, { kind: "small", glyph: "chev-down", attrs: { "data-key": "new-answer" } }));
  thread = h("div", { class: "thread", role: "region", "aria-label": "대화 내용", tabindex: "0", "data-keyscroll": "" }, emptyBox, olderBox, items, newerBox, pendingBox, followBox, jump);
  // 창 전환 시 맨 아래로 (설정 › 화면, on unless switched off): off, a conversation seen before goes back to its place.
  tail = scrollbottom.create(thread, { enabled: () => app.pref("scrollBottom") !== false, visible: () => !root.hidden,
    onHold: (on) => { thread.classList.toggle("stuck", on); if (on) jump.hidden = true; }, mark: markPlace, goTo: goToPlace });
  thread.addEventListener("scroll", scrolled, { passive: true });
  // What is opened by a press (근거, a long question, a table) stays where it is read: nothing moves under it.
  thread.addEventListener("click", (e) => { if (e.target.closest("button, summary")) tail.release(); }, true);
  new MutationObserver((list) => { for (const { addedNodes } of list) addedNodes.forEach(watchWide); })
    .observe(thread, { childList: true, subtree: true });
  why = h("div", { class: "composer-why" });
  chips = h("div", { class: "composer-chips", hidden: true });
  // The scope chip of the control row (design §5.9, owner decision Q6): the same dialog and requests as ever.
  scopeButton = h("button", { type: "button", class: "btn quiet small cbtn scope-pick", "data-key": "scope",
    "aria-haspopup": "dialog", onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") scopeDialog().catch(app.fail); } },
  icon("src"), h("span", { class: "cb-text" }, h("span", { class: "cb-lbl" }, "범위: "), h("span", { class: "cb-val" })),
  icon("chev-down", "chev"));
  // The answer mode chip: 자동 / 가벼운 / 보통 / 깊은, remembered per conversation (a menu like the other chips).
  modeButton = h("button", { type: "button", class: "btn quiet small cbtn mode-pick", "data-key": "answer-mode",
    "aria-haspopup": "menu", onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") modeMenu(e.currentTarget); } },
  icon("gauge"), h("span", { class: "cb-text" }, h("span", { class: "cb-lbl" }, "답: "), h("span", { class: "cb-val" })),
  icon("chev-down", "chev"));
  // The 시각화 chip: this conversation's own level of 시각화 기본 포함, or the saved one (visuals.js).
  visualButton = h("button", { type: "button", class: "btn quiet small cbtn vis-pick", "data-key": "visuals",
    "aria-haspopup": "menu", onclick: (e) => visualMenu(e.currentTarget) },
  icon("diagram"), h("span", { class: "cb-text" }, h("span", { class: "cb-lbl" }, "시각화: "), h("span", { class: "cb-val" })),
  icon("chev-down", "chev"));
  // The mode of the conversation (자료 질문 / 일반 대화): a chip of the control row that opens a two-row menu.
  kindButton = h("button", { type: "button", class: "btn quiet small cbtn kind-pick", "data-key": "mode",
    "aria-haspopup": "menu", onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") kindMenu(e.currentTarget); } });
  // 일반 대화 only: sources for the next message only (the same picker as the scope dialog).
  pickButton = h("button", { type: "button", class: "btn quiet small cbtn pick-src", "data-key": "picks", hidden: true,
    "aria-haspopup": "dialog", onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") picksDialog().catch(app.fail); } },
  h("span", { class: "cb-text" }, "@자료"));
  // 일반 대화 only: the notes and folders of the wiki this conversation may read (note chat, notescope.js).
  wikiButton = h("button", { type: "button", class: "btn quiet small cbtn wiki-scope", "data-key": "wiki-scope", hidden: true,
    "aria-haspopup": "dialog", onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") wikiScopeDialog(); } },
  h("span", { class: "cb-text" }, "위키 범위"));
  wikiLine = h("p", { class: "composer-wikiscope help", hidden: true });
  plainText = h("span", { class: "cp-text", role: "status" });
  searchBox = h("input", { type: "checkbox", "data-key": "plain-search", onchange: () => chooseSearch(searchBox.checked) });
  plainLine = h("div", { class: "composer-plain", hidden: true }, icon("info", "s14"), plainText,
    h("label", { class: "check cp-search" }, searchBox, h("span", null, "필요하면 자료도 찾아보기")));
  input = h("textarea", { id: made.length === 0 ? "question" : `question-${made.length + 1}`, rows: "1", maxlength: "1000000", "aria-label": "질문", enterkeyhint: "send",
    "data-keyscroll-empty": "",  // empty: PageUp/PageDown/Home/End scroll the conversation (keyscroll.js)
    placeholder: "데이터에 대해 물어보세요", oninput: () => { keepDraft(); grow(); paintSend(); },
    onkeydown: (e) => {
      // Enter sends in desktop mode only: phone keyboards have no Shift+Enter. Never during composition.
      if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229 || app.state.mode === "app") return;
      e.preventDefault();
      submit();
    } });
  // The send slot: 보내기 while idle, 중지 while this tab answers (paintSend).
  send = h("button", { type: "button", class: "btn iconbtn primary", "data-key": "send",
    onclick: () => {
      if (runningItem()) { stop(send); return; }
      submit();
      input.focus({ preventScroll: true });  // after sending, the focus stays in the textarea (design §10.5)
    } });
  picker = h("input", { type: "file", multiple: true, hidden: true, accept: EXTENSIONS.map((e) => `.${e}`).join(","),
    onchange: () => { const found = [...picker.files]; picker.value = ""; attach(found); } });
  clip = btn(null, () => picker.click(), { kind: "quiet iconbtn small", glyph: "clip",
    attrs: { "aria-label": "파일 첨부", "data-tip": "파일 첨부", "data-key": "attach", hidden: true } });
  photoPicker = h("input", { type: "file", multiple: true, hidden: true, accept: pictures.KINDS.join(","),
    onchange: () => { const found = [...photoPicker.files]; photoPicker.value = ""; attachPictures(found); } });
  photo = btn(null, () => photoPicker.click(), { kind: "quiet iconbtn small", glyph: "image",
    attrs: { "aria-label": "사진 붙이기 (AI에게 보여 주기)", "data-tip": "사진 붙이기", "data-key": "photo" } });
  form = h("form", { class: "composer-box", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); if (runningItem()) stop(send); else submit(); } }, picker, photoPicker, input);
  shots = h("div", { class: "stack composer-shots", role: "group", "aria-label": "붙일 사진", hidden: true });
  shotLine = h("p", { class: "help", role: "status" });
  tray = h("div", { class: "stack composer-tray", role: "group", "aria-label": "첨부 파일", hidden: true });
  hint = h("p", { class: "composer-hint" });
  // One line under the box: the estimate and where the question goes; the long sentences sit behind the info button.
  noteText = h("p", { class: "cn-text", role: "status" });
  noteInfo = h("button", { type: "button", class: "cn-info", "aria-label": "전송 방식과 입력 방법 자세히 보기",
    "data-tip": "전송 방식과 입력 방법", "data-key": "note-info", hidden: true, onclick: () => openNoteInfo() }, icon("info", "s16"));
  note = h("div", { class: "composer-note" }, noteText, noteInfo);
  modelBar = models.create(app, {
    choice: choiceOf,
    choose: chooseModel,
    answering: () => !!runningItem(),
    repaint: () => { if (app.state.view === "ask") paint(); },
  });
  composer = h("div", { class: "composer" }, why, chips, tray, shots, form, modelBar.bar, hint, note);
  // How much of the model's window this conversation fills, as the next question would send it (show_chat's `context`).
  usage = gaugeBox();
  composer.append(usage);
  // One box, one tab order (textarea, attach, scope, model, effort, send): the controls live in the row of
  // models.js, which the stylesheet draws inside the box (chat.css: .composer is a grid).
  savedList = saved.create(app, { why: () => sendWhy(true) });
  composer.prepend(savedList.box);
  // 외부 도구·스킬: picks are kept per chat in memory; the cards of a waiting call sit above the box.
  extButton = ext.composerButton(app, () => app.state.cid, () => kindOf() === "plain");
  extPending = ext.pendingWatcher(app, () => app.state.cid, () => !!runningItem());
  composer.prepend(extPending.node);
  composer.insertBefore(plainLine, chips);  // above the box: what this conversation sends
  plainLine.after(wikiLine);
  modelBar.row.prepend(clip, photo, extButton.node, kindButton, scopeButton, pickButton, modeButton, visualButton);
  formatButton = formats.button(app, () => ({ chat: app.state.cid || "new" }), "writing-open");
  modeButton.after(formatButton);
  pickButton.after(wikiButton);
  deep = research.create(app, { input, after: pendingBox, paint: () => { if (app.state.view === "ask") paint(); } });
  scopeButton.after(deep.toggle);  // research.js: switch and cards
  // Late content (a chart, a picture, a font, a turn laid out when it comes into view, a deep research card that grows)
  // and a box resized by the composer or a phone keyboard: a thread that was at its last line stays there.
  const boxes = [...thread.children].filter((box) => box !== jump);  // the research cards' box is one of them
  const pin = new ResizeObserver(() => tail.grew());
  for (const box of [thread, ...boxes]) pin.observe(box);
  // What is being written (the answer in the making, a research card) changed below a reader who went up: the pill.
  const cards = pendingBox.nextElementSibling;
  const fresh = new ResizeObserver(() => {
    if (!root.hidden && !tail.held() && !tail.nearBottom() && (pending || !cards.hidden)) offerJump(FRESH);
  });
  fresh.observe(pendingBox);
  fresh.observe(cards);
  new ResizeObserver(() => {
    if (!root.clientWidth || app.state.view !== "ask" || !head.isConnected) return;
    paintHead();
    if (items.querySelector(".figure>.chart")) resizeCharts();
  }).observe(root);
  onceButton = btn(null, () => {
    if (!input.value.trim()) { toast("먼저 질문을 입력하세요"); return; }
    openMenu(onceButton, [{ label: "이 질문만 다른 연결로…", icon: "swap", key: "once-connection", onSelect: async () => {
      const once = await connections.chooseOnce(app, { current: choiceOf().connection });
      if (once) submit(undefined, once);
    } }]);
  }, { kind: "quiet iconbtn small", glyph: "swap", menu: true, attrs: { "data-key": "once-menu", hidden: true,
    "aria-label": "이 질문만 다른 연결로…", "data-tip": "이 질문만 다른 연결로…" } });
  modelBar.row.append(h("span", { class: "mp-fill", "aria-hidden": "true" }), onceButton, send);
  // Narrow boxes: the row wraps inside the box, then folds its least used chips behind 더보기 (fit.css).
  const more = h("button", { type: "button", class: "btn quiet small cbtn", "data-key": "composer-more" },
    icon("more"), h("span", { class: "cb-text cb-lbl" }, "더보기"));
  fit.actionRow(modelBar.row, { primary: "[data-key=attach],[data-key=photo],[data-key=scope],[data-key=send]",
    secondary: ".kind-pick,.mode-pick,.pick-src,.mp-model", more, closeOn: send });
  root.append(head, thread, composer);
  dropTarget();
  // Also with the focus elsewhere on this view: a screenshot is pasted "into the chat".
  document.addEventListener("paste", paste);
  new ResizeObserver(grow).observe(input);
  document.addEventListener("visibilitychange", seen);
  // Back from another window of the computer: what came meanwhile is caught up with (a held thread only).
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pending?.listener?.abort();
    else if (!root.hidden) {
      tail.grew();
      if (pending) watchAnswer(pending);
    }
  });
  document.addEventListener("keydown", escape);
  correct.init(app, { changed: markCorrected });
  addEventListener("beforeprint", () => openForPrint());
  addEventListener("afterprint", () => closeAfterPrint());
}

// Paper has the 근거 of every answer it shows, opened or not; the screen goes back to what it was.
let unfolded = [], restore = [];
function openForPrint() {
  for (const panel of items.querySelectorAll(".how[hidden]")) {
    if (!panel.childElementCount) builders.get(panel)?.();
    panel.hidden = false;
    unfolded.push(panel);
  }
  restore = [...items.querySelectorAll(".tablecard")].map((box) => box.unfold?.()).filter(Boolean);
  drawCharts();
}
function closeAfterPrint() {
  for (const panel of unfolded) panel.hidden = true;
  for (const fold of restore) fold();
  unfolded = [];
  restore = [];
}

// 이 주제로 질문하기 (mindmapjobs.js): the question is written in the composer, not sent. extra.mindmap goes with that one
// question ({path, n, node}); extra.here: in the open conversation (a map inside an answer), else in a new one.
function prefill(question, extra = {}) {
  if (extra.here && app.state.view === "ask" && isReal(app.state.cid)) {
    app.tabs.cache(app.state.cid).draft = question;
    input.value = question;
    input.focus();
    return;
  }
  const tab = app.tabs.cache("new");
  tab.draft = question;
  if (extra.mindmap) tab.mindmap = extra.mindmap; else delete tab.mindmap;
  app.newChat(null);
}

function reset() {
  clearThread();
  categories = [];
  sourceNames = [];
  scopeFiling.clear();
  modelBar.reset();
  shownCid = null;
  input.value = "";
  headKey = chipKey = trayKey = shotKey = "";
  support = { key: null, value: null };
  clearTimeout(unread.timer);
  unread.poll?.abort();
  for (const item of unread.active) finishAttachment(item, "stalled");
  unread = freshBatch();
  queue = Promise.resolve();
  fill(tray);
  tray.hidden = true;
  fill(shots);
  shots.hidden = true;
  shotLine.textContent = shotMoved = "";
  fill(chips);
  fill(emptyBox);
}

// 고급 기능 표시 moved: the turns drawn so far are dropped and drawn again when the thread is next painted.
function advanced() {
  graph?.dispose();
  for (const element of shown.values()) element.remove();
  shown.clear();
  endPending();
}

function enter() {
  // `askdb doctor` in a terminal may have changed this since the page loaded.
  if (app.state.status && !app.state.status.ai.ready) app.loadStatus().then(paint, () => {});
  drawCharts();
  land();
  toScrollTarget();
  grow();
  loadCategories();
  savedList.load();
  correct.load();
  modelBar.warm();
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

// What the tab of a conversation keeps, if it keeps anything yet.
const peek = (cid) => app.state.tabs.get(cid);

function keepDraft() {
  if (shownCid) app.tabs.cache(shownCid).draft = input.value;
}

// Seen: the tab is in front, the window can be seen, and the newest entry is on the page.
function seen() {
  const chat = current();
  if (!chat || app.state.view !== "ask" || root.hidden || document.visibilityState !== "visible") return;
  const newest = chat.entries[chat.entries.length - 1];
  if (chat.newer == null && newest && shown.has(newest.id)) app.markSeen(app.state.cid, chat.node.count);
}

// --- scrolling ----------------------------------------------------------------------------------

const nearBottom = () => tail.nearBottom();
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// Sending: the last line, and follow from there.
function stick() {
  tail.stick();
  jump.hidden = true;
}

// Coming back to a conversation (a tab, a view, a reload): the last line, unless a link to one answer waits.
function land() {
  // A short window should start with the welcome text, even when the last example is below the fold.
  if (emptyBox.querySelector(".empty") && !app.state.scrollTo && pendingBox.nextElementSibling.hidden) {
    tail.release();
    thread.scrollTop = 0;
    jump.hidden = true;
    return;
  }
  tail.land({ key: shownCid, pending: !!app.state.scrollTo });
  if (tail.held()) jump.hidden = true;
}

// Leaving the view: its place is kept (창 전환 시 맨 아래로 off goes back to it).
function leave() {
  tail.leave(shownCid);
}

// A kept place is the first turn at the top and how far into it: turns drawn anew are not as tall as they were.
function markPlace() {
  const top = thread.getBoundingClientRect().top;
  for (const [id, element] of shown) {
    const box = element.getBoundingClientRect();
    if (box.bottom > top) return { id, offset: top - box.top };
  }
  return null;
}

function goToPlace(place) {
  const element = shown.get(place.id);
  if (!element?.isConnected) return false;
  const off = element.getBoundingClientRect().top - thread.getBoundingClientRect().top + place.offset;
  if (Math.abs(off) > 1) thread.scrollTop += off;
  return true;
}

function offerJump(text) {
  jumpText.textContent = text;
  jump.hidden = false;
}

// The pill goes away at the last line; going up while an answer is made offers it.
function scrolled() {
  if (nearBottom()) jump.hidden = true;
  else if (!tail.held() && pending && jump.hidden) offerJump("맨 아래로");
}

// The pill: to the last line, smoothly unless motion is reduced; it follows from there.
function toLatest() {
  jump.hidden = true;
  if (calm()) { stick(); return; }
  thread.addEventListener("scrollend", () => { if (nearBottom()) stick(); }, { once: true });
  thread.scrollTo({ top: thread.scrollHeight, behavior: "smooth" });
}

// A search hit: bring its exchange to the top, once. Deferred, so that the `enter()` which follows
// a `paint()` in the same turn does not put the thread back where it was.
const toScrollTarget = () => queueMicrotask(scrollToEntry);

function scrollToEntry() {
  const id = app.state.scrollTo;
  if (!id || root.hidden) return;
  const target = shown.get(id);
  if (!target) {
    if (current()) { app.state.scrollTo = null; land(); }  // not in this conversation: the last line after all
    return;
  }
  app.state.scrollTo = null;
  tail.release();  // a link to one answer goes there and stays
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

function paint() {
  const { project, cid } = app.state;
  if (cid !== shownCid) switchTo(cid);
  const chat = current();
  if (chat) remember(chat);
  paintHead();
  if (chat) {
    paintEntries(chat);
    const pinned = peek(cid)?.answerGraph;
    if (pinned && !graph) shown.get(pinned.id)?.restoreGraph?.(pinned);
  }
  paintPending();
  deep.paint();  // research.js: the cards of this conversation and the switch
  paintEmpty();
  paintComposer();
  paintFollowups(chat);
  savedList.paint();
  extButton.paint();
  // A running question may wait for 허용 (also after a reload, when this window no longer knows the picks).
  if (runningItem() && !extPending.watching()) extPending.watch(true);
  if (!project) fill(emptyBox, threadSkeleton());
  toScrollTarget();
  seen();
}

// Under the last answer only, and not while the next one is being made.
function paintFollowups(chat) {
  const entry = chat && chat.newer == null && !app.state.deleted && !runningItem() ? chat.entries[chat.entries.length - 1] : null;
  followups.paint(followBox, { entry, held: working.has(app.state.cid) ? "보내는 중입니다" : sendWhy(true),
    ask: (text) => { if (app.state.mode !== "app") input.focus({ preventScroll: true }); submit(text); } });
}

function clearThread() {
  graph?.dispose();
  shown.clear();
  markers.clear();
  olderBox.hidden = newerBox.hidden = true;
  fill(items);
  followups.paint(followBox, { entry: null });
  endPending();
  widths.disconnect();
  composerError = null;
  whyKey = sendKind = "";
  jump.hidden = true;
}

function switchTo(cid) {
  if (shownCid && !root.hidden) tail.leave(shownCid);
  clearThread();
  fill(emptyBox);
  shownCid = cid;
  input.value = peek(cid)?.draft || "";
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
  const title = found ? found.title : cid === "new" ? "새 대화" : "대화";
  const crumbs = [app.state.id, ...folders(found ? found.parent : cid === "new" ? newParent : null)].filter(Boolean);
  const answering = !!runningItem();
  const talk = cid && !deleted ? kindOf() : null;  // 자료 질문 / 일반 대화
  const appMode = mode === "app";
  const compact = appMode || root.clientWidth < 760;
  const modeVisible = !appMode || (talk === "plain" && root.clientWidth >= 420);
  // 고급 기능 표시 is in the key: the 내보내기 link's address carries it (`sql=0`).
  const key = JSON.stringify([mode, compact, modeVisible, cid, title, crumbs, found?.pinned, !!found, answering, app.hasExcel(), app.advanced(), talk]);
  if (key === headKey) return;
  headKey = key;

  const newButton = appMode && btn(null, () => app.newChat(found?.parent ?? null),
    { kind: "quiet iconbtn", glyph: "edit", attrs: { "aria-label": "새 대화", "data-tip": "새 대화", "data-key": "new-chat" } });
  const exportName = "Markdown으로 내보내기", excelName = "엑셀로 내보내기";
  const actions = [];
  // On a small phone the plain-mode control stays in the composer, leaving room for the title.
  if (talk && modeVisible) {
    actions.push(h("button", { type: "button", "aria-haspopup": "menu", disabled: answering,
      onclick: (e) => kindMenu(e.currentTarget), class: `chip mode-chip${talk === "plain" ? " plain" : ""}`, "data-key": "mode-chip",
      title: talk === "plain" ? "일반 대화: 등록한 자료 없이 답합니다" : "자료 질문: 등록한 자료에서 찾아 답합니다" },
    icon(KIND_GLYPHS[talk], "s14"), KINDS[talk], icon("chev-down", "s14")));
  }
  if (appMode) actions.push(newButton, cid && appButton());
  if (!compact && found) {
    actions.push(
      btn("새 창", () => app.openWindow(cid), { kind: "quiet small", glyph: "window", attrs: { "data-key": "open-window" } }),
      btn("공유…", () => openChatShare(app, cid), { kind: "quiet small", glyph: "export", attrs: { "data-key": "chat-share" } }),
      h("a", { class: "btn quiet small", href: app.exportUrl(cid), download: "", "data-key": "export", title: exportName },
        icon("export"), "내보내기"),
      app.hasExcel() && btn("엑셀", () => downloadFrom(app.excelUrl(cid), "askdb.xlsx"),
        { kind: "quiet small", glyph: "down", attrs: { "data-key": "export-xlsx", title: excelName } }));
  }
  actions.push(width.button());  // 본문 너비 (width.js)
  const menu = found && [
    compact && { label: "새 창에서 열기", icon: "window", onSelect: () => app.openWindow(cid) },
    { label: "이름 바꾸기", icon: "edit", onSelect: () => renameDialog(found) },
    { label: found.pinned ? "고정 해제" : "고정", icon: "pin", onSelect: () => patch(found.id, { pinned: !found.pinned }) },
    { label: "이동…", icon: "move", onSelect: () => moveDialog(found) },
    { label: "답변 언어…", icon: "globe", onSelect: () => koguard.chatLanguagePicker(app.state.id, cid, app) },
    { label: "공유…", icon: "export", onSelect: () => openChatShare(app, cid) },
    { label: "마인드맵 만들기", icon: "mindmap", onSelect: () => createMindmap(app, { type: "chat", cid }, { what: `대화 '${title}'`, title }) },
    compact && { label: exportName, icon: "export", onSelect: () => download(app.exportUrl(cid)) },
    compact && app.hasExcel() && { label: excelName, icon: "export",
      onSelect: () => downloadFrom(app.excelUrl(cid), "askdb.xlsx") },
    "sep",
    { label: "삭제", icon: "trash", danger: true, disabled: answering, onSelect: () => remove(found) },
  ].filter(Boolean);
  const next = viewhead({
    title, crumbs, actions: actions.filter(Boolean), menu: menu || null,
    // viewhead puts the old title back and reports when this rejects.
    titleEdit: found ? (value) => app.mutateChats(() => app.api(url(found.id), "PATCH", { title: value })) : null,
  });
  const focused = head.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  head.replaceWith(next);
  head = next;
  if (focused) head.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

// --- the scope of a question ---------------------------------------------------------------------

async function loadCategories() {
  const id = app.state.id;
  if (!id) return;
  try {
    const data = await app.api(`${app.base(id)}/categories`);
    if (id !== app.state.id) return;
    categories = data.categories;
    scopeFiling = new Map(Object.entries(data.sources));
    sourceNames = [...data.names, ...(data.wiki ? ["wiki"] : [])];
  } catch {
    return;  // the chip stays as it was; a lost connection has its own banner
  }
  if (app.state.view === "ask") paintComposer();
}

// A conversation not yet made keeps its choice in the tab until it exists.
const scopeOf = (cid) => peek(cid)?.scope ?? (isReal(cid) ? node()?.scope : null) ?? [];

// A choice is a category id ("k…") or "s:" and the name of a source.
function scopeName(id, full) {
  if (id.startsWith("s:")) return id === "s:wiki" ? "위키" : id.slice(2);
  const found = categories.find((c) => c.id === id);
  return (full ? found?.path : found?.name) ?? "삭제된 분류";
}

// Updates the chip; false only where there is no conversation. The chip stays in its place whatever the state, so that the
// row of controls never shifts: while an answer is made, or when there is nothing to choose, it is aria-disabled.
function paintScope() {
  const { cid, deleted } = app.state;
  if (!cid || deleted) return false;
  const ids = scopeOf(cid);
  const describe = (id) => {
    if (!id.startsWith("s:")) return `분류 · ${scopeName(id, true)}`;
    if (id === "s:wiki") return "위키";
    const name = id.slice(2);
    const source = app.state.project?.sources.find((item) => item.name === name);
    return `${scopeKinds[scopeKind(source)][0]} · ${sourceScopeName(source, name)}`;
  };
  const text = !ids.length ? "전체" : ids.length > 1 ? `선택 ${num(ids.length)}개` : describe(ids[0]);
  const label = ids.length ? `질문 범위: ${ids.map(describe).join(", ")}` : "질문 범위: 전체";
  const short = ids.length ? `선택 ${num(ids.length)}` : "전체";
  const chip = scopeButton.querySelector(".cb-text");
  if (chip.dataset.short !== short) chip.dataset.short = short;
  const span = scopeButton.querySelector(".cb-val");
  if (span.textContent !== text) span.textContent = text;
  scopeButton.classList.toggle("narrowed", ids.length > 0);
  const why = runningItem() ? "답변 중에는 범위를 바꿀 수 없습니다"
    : !categories.length && !sourceNames.length && !ids.length ? "고를 자료가 없습니다" : "";
  if (why) scopeButton.setAttribute("aria-disabled", "true");
  else scopeButton.removeAttribute("aria-disabled");
  scopeButton.setAttribute("aria-label", why ? `${label} (${why})` : label);
  scopeButton.setAttribute("data-tip", why ? `${label} · ${why}` : label);
  return true;
}

// --- 시각화: the conversation's own level, or the saved one ------------------------------------------------

const savedVisuals = () => visuals.levelOr(app.state.status?.visuals);
// The conversation's own choice (null: the saved setting): the tab's while it is not stored yet.
function ownVisuals(cid) {
  const tab = peek(cid);
  if (tab && "visuals" in tab) return tab.visuals;
  return isReal(cid) ? visuals.levelOr(node()?.visuals, null) : null;
}

function paintVisuals() {
  const { cid, deleted } = app.state;
  if (!cid || deleted) return false;
  const own = ownVisuals(cid);
  const level = own ?? savedVisuals();
  const span = visualButton.querySelector(".cb-val");
  if (span.textContent !== visuals.WORDS[level]) span.textContent = visuals.WORDS[level];
  visualButton.classList.toggle("narrowed", own !== null);
  const label = `시각화: ${visuals.WORDS[level]}${own === null ? " (설정 따름)" : " (이 대화만)"}`;
  visualButton.setAttribute("aria-label", `${label}, 시각화 선택`);
  visualButton.setAttribute("data-tip", label);
  return true;
}

const VISUAL_SUB = { auto: "내용에 맞는 그림을 앱이 고릅니다", always: "가능한 그림을 넉넉히", less: "가장 중요한 그림 하나", off: "그림을 만들지 않습니다" };
function visualMenu(button) {
  const { cid } = app.state;
  const own = ownVisuals(cid);
  const item = (value, label, sub) => ({ label, sub, radio: true, checked: own === value, key: `visuals-${value ?? "saved"}`,
    onSelect: () => chooseVisuals(cid, value).catch(app.fail) });
  openMenu(button, [item(null, `설정 따름 (${visuals.WORDS[savedVisuals()]})`, "설정 › 대화의 값"), "sep",
    ...["auto", "always", "less", "off"].map((value) => item(value, visuals.WORDS[value], VISUAL_SUB[value]))]);
}

// Remembered by the conversation (PATCH visuals); one not yet made keeps it in its tab until the question goes.
async function chooseVisuals(cid, value) {
  if (cid !== app.state.cid) return;
  if (!isReal(cid)) {
    app.tabs.cache(cid).visuals = value;
  } else {
    await app.mutateChats(() => app.api(url(cid), "PATCH", { visuals: value }));
    const tab = peek(cid);
    if (tab) delete tab.visuals;
  }
  if (app.state.view === "ask") paint();
}

// --- the model and the level of a question ------------------------------------------------------------

// What the tab holds for a conversation not yet made, or one whose choice was not stored yet.
const chosenInTab = (cid) => {
  const tab = peek(cid);
  return tab && ("model" in tab || "effort" in tab || "connection" in tab) ? tab : null;
};

const chosenModel = () => choiceOf().model || "";

function choiceOf() {
  const { cid, deleted } = app.state;
  if (!cid || deleted) return { connection: null, model: null, effort: null };
  const tab = chosenInTab(cid);
  const from = tab || (isReal(cid) ? node() : null);
  return { connection: from?.connection ?? null, model: from?.model ?? null, effort: from?.effort ?? null };
}

// A conversation not yet made keeps the choice in its tab; the question stores it first (see submit).
// Throws when the server refuses, which the picker shows.
async function chooseModel(change) {
  const { cid } = app.state;
  const tab = chosenInTab(cid) || (cid === "new" ? app.tabs.cache(cid) : null);
  if (tab) {
    if ("connection" in change) tab.connection = change.connection;
    if ("model" in change) {
      tab.model = change.model;
      tab.effort = null;  // a new model drops the level (the server does the same)
    }
    if ("effort" in change) tab.effort = change.effort;
    if (cid === "new" && !tab.model && !tab.effort && !tab.connection) { delete tab.model; delete tab.effort; delete tab.connection; }
    return;
  }
  await app.mutateChats(() => app.api(url(cid), "PATCH", change));
}

// --- the answer mode of a conversation -------------------------------------------------------------


const modeName = (id) => MODES.find(([key]) => key === id)?.[1];

// --- 알아서 다하기 (전체 위임): no questions, no plan to confirm; 자료 질문 only ----------------------------------

const AUTO_HELP = "전체 위임: 질문과 계획 확인 없이 끝까지 진행합니다. 가정은 보고서에 적힙니다";
const autoChats = new Map();   // cid -> on, as the server last said (a conversation not yet made keeps it in its tab)
const autoAsked = new Set();   // cids whose setting was asked for

const autoOnce = (cid) => peek(cid)?.autoOnce === true;
function autoChat(cid) {
  if (cid === "new") return peek(cid)?.autoChat === true;
  if (isReal(cid) && !autoAsked.has(cid)) {
    autoAsked.add(cid);
    const project = app.state.id;
    app.api(`${app.base(project)}/autopilot/chats?chat=${encodeURIComponent(cid)}`).then((data) => {
      autoChats.set(cid, data.on === true);
      if (app.state.id === project && app.state.cid === cid) paintMode();
    }, () => autoAsked.delete(cid));
  }
  return autoChats.get(cid) === true;
}
const autoNow = (cid) => !plainNow() && (autoOnce(cid) || autoChat(cid));

async function chooseAutoChat(on) {
  const { cid } = app.state, project = app.state.id;
  if (cid === "new") {
    app.tabs.cache(cid).autoChat = on;
    paintMode();
    return;
  }
  const was = autoChats.get(cid) === true;
  autoChats.set(cid, on);
  paintMode();
  try {
    const data = await app.api(`${app.base(project)}/autopilot/chats`, "PUT", { chat: cid, on });
    autoChats.set(cid, data.on === true);
  } catch (error) {
    autoChats.set(cid, was);
    throw error;
  } finally {
    paintMode();
  }
}

// null: the conversation follows the default of the settings. A conversation not yet made keeps it in its tab.
function modeOf(cid) {
  const tab = peek(cid);
  if (tab && "mode" in tab) return tab.mode;
  return (isReal(cid) ? node() : null)?.answer_mode ?? null;
}

function paintMode() {
  const { cid, deleted } = app.state;
  if (!cid || deleted) return false;
  const mode = modeOf(cid);
  const delegated = autoNow(cid);
  const text = (modeName(mode) || "기본") + (delegated ? " · 알아서" : "");
  const span = modeButton.querySelector(".cb-val");
  if (span.textContent !== text) span.textContent = text;
  modeButton.classList.toggle("narrowed", mode === "light" || mode === "deep" || delegated);
  const why = runningItem() ? "답변 중에는 바꿀 수 없습니다" : "";
  if (why) modeButton.setAttribute("aria-disabled", "true");
  else modeButton.removeAttribute("aria-disabled");
  const label = `답 방식: ${modeName(mode) || "설정의 기본값"}${delegated ? " · 알아서 다하기" : ""}`;
  modeButton.setAttribute("aria-label", `답: ${text}${why ? ` (${why})` : ""}`);
  modeButton.setAttribute("aria-description", label);
  modeButton.setAttribute("data-tip", why ? `${label} · ${why}` : label);
  return true;
}

// --- 일반 대화: the mode of a conversation, its search switch and the @ picks of one message ------------

// A conversation not yet made keeps its mode in the tab; its first value is the listing's `default_mode`.
function kindOf() {
  const { cid, chats } = app.state;
  const kept = peek(cid)?.kind;
  if (kept) return kept;
  if (isReal(cid)) return node()?.mode === "plain" ? "plain" : "data";
  return chats?.default_mode === "plain" ? "plain" : "data";
}

const plainNow = () => !!app.state.cid && kindOf() === "plain";

function searchOf() {
  const { cid } = app.state;
  const kept = peek(cid)?.search;
  return typeof kept === "boolean" ? kept : !!(isReal(cid) && node()?.search);
}

const picksOf = () => peek(app.state.cid)?.picks || [];

// Whether the next message of a plain conversation looks the data up (the switch, or @ picks).
const looksUp = () => plainNow() && (searchOf() || picksOf().length > 0);

function kindMenu(kindButton) {
  const now = kindOf();
  openMenu(kindButton, ["data", "plain"].map((mode) => ({
    label: KINDS[mode], icon: KIND_GLYPHS[mode], radio: true, checked: now === mode, key: `mode-${mode}`,
    sub: mode === "plain" ? "자료 없이 대화합니다" : "등록한 자료에서 찾아 답합니다",
    onSelect: () => chooseKind(mode),
  })));
}

// Mid-chat switching keeps the history; the server draws the marker line (node.switches).
async function chooseKind(mode) {
  const { cid } = app.state;
  if (!cid || mode === kindOf()) return;
  if (!isReal(cid)) app.tabs.cache(cid).kind = mode;
  else {
    try {
      await app.mutateChats(() => app.api(url(cid), "PATCH", { mode }));
    } catch (error) {
      app.fail(error);  // 409 busy while it answers: the chip is disabled then, another window may not be
      paint();
      return;
    }
  }
  if (mode === "data") delete peek(cid)?.picks;  // @ picks are of 일반 대화 only
  paint();
}

// 필요하면 자료도 찾아보기: kept in the tab until the server has it, so that a repaint does not undo the press.
async function chooseSearch(on) {
  const { cid } = app.state;
  if (!cid) return;
  const tab = app.tabs.cache(cid);
  tab.search = on;
  paintComposer();
  if (!isReal(cid)) return;  // stored with the first question (see submit)
  try {
    await app.mutateChats(() => app.api(url(cid), "PATCH", { search: on }));
  } catch (error) {
    app.fail(error);
  }
  if (tab.search === on) delete tab.search;
  paint();
}

// The categories and sources the next message alone looks in (the scope picker; nothing chosen is nothing looked up).
async function picksDialog() {
  const { cid, id: project } = app.state;
  await loadCategories();
  if (app.state.cid !== cid || app.state.id !== project) return;
  const picker = scopeList(categories, sourceNames, picksOf());
  const none = picker.nodes.find((n) => n?.classList?.contains("scope-list"))?.querySelector(":scope>label.check>span");
  if (none) none.textContent = "고르지 않음";
  const ok = h("button", { type: "submit", class: "btn primary" }, "고르기");
  const dialog = openDialog({
    title: "이번 메시지에 쓸 자료",
    body: [...picker.nodes,
      h("p", { class: "help" }, `고른 자료는 다음 메시지 하나에만 쓰이고, 보낸 뒤에는 지워집니다. ${MAX_PICKS}개까지 고를 수 있습니다.`)],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const ids = picker.ids();
      if (ids.length > MAX_PICKS) {
        dialog.setError(new Error(`자료는 ${MAX_PICKS}개까지 고를 수 있습니다.`));
        return;
      }
      if (app.state.cid !== cid) { dialog.close(); return; }
      const tab = app.tabs.cache(cid);
      if (ids.length) tab.picks = ids;
      else delete tab.picks;
      dialog.close();
      paint();
      input.focus({ preventScroll: true });
    },
  });
}

function takePick(id) {
  const tab = peek(app.state.cid);
  if (!tab?.picks) return;
  tab.picks = tab.picks.filter((other) => other !== id);
  if (!tab.picks.length) delete tab.picks;
  paintComposer();
  input.focus({ preventScroll: true });
}

// The mode chip of the control row; false where there is no conversation. Disabled (not hidden) while it answers.
function paintKind() {
  const { cid, deleted } = app.state;
  if (!cid || deleted) return false;
  const mode = kindOf();
  if (kindButton.getAttribute("data-mode") !== mode) {
    kindButton.setAttribute("data-mode", mode);
    fill(kindButton, icon(KIND_GLYPHS[mode]), h("span", { class: "cb-text" }, h("span", { class: "cb-val" }, KINDS[mode])),
      icon("chev-down", "chev"));
  }
  kindButton.classList.toggle("plain", mode === "plain");
  const label = `대화 방식: ${KINDS[mode]}`;
  const why = runningItem() ? "답변 중에는 대화 방식을 바꿀 수 없습니다" : "";
  if (why) kindButton.setAttribute("aria-disabled", "true");
  else kindButton.removeAttribute("aria-disabled");
  kindButton.setAttribute("aria-label", why ? `${label} (${why})` : label);
  kindButton.setAttribute("data-tip", why ? `${label} · ${why}` : label);
  return true;
}

async function chooseMode(mode) {
  const { cid } = app.state;
  if (cid === "new") {
    const tab = app.tabs.cache(cid);
    if (mode === null) delete tab.mode; else tab.mode = mode;
    paint();
    return;
  }
  await patch(cid, { answer_mode: mode });
}

function modeMenu(anchor) {
  const now = modeOf(app.state.cid);
  openMenu(anchor, [
    ...MODES.map(([id, label, sub]) => ({ label, sub, radio: true, checked: now === id, key: `mode-${id}`,
      onSelect: () => chooseMode(id) })),
    "sep",
    { label: "설정의 기본값 따르기", radio: true, checked: now === null, key: "mode-default", onSelect: () => chooseMode(null) },
    ...(plainNow() ? [] : [
      "sep",
      { label: "이번 질문만 알아서 다하기", sub: AUTO_HELP, check: true, checked: autoOnce(app.state.cid), key: "auto-once",
        onSelect: () => { const tab = app.tabs.cache(app.state.cid); tab.autoOnce = !tab.autoOnce; paintMode(); } },
      { label: "이 대화에서 계속 알아서 다하기", check: true, checked: autoChat(app.state.cid), key: "auto-chat",
        onSelect: () => chooseAutoChat(!autoChat(app.state.cid)).catch(app.fail) },
    ]),
  ]);
}

// 일반 대화: the notice line with its switch above the box, and the @자료 button. Hidden in 자료 질문.
function paintPlain(reason) {
  const plain = reason !== "gone" && !app.state.deleted && plainNow();
  plainLine.hidden = !plain;
  pickButton.hidden = !plain;
  paintWikiScope(plain);
  if (!plain) return;
  const picks = picksOf(), search = searchOf();
  const text = picks.length ? `이번 메시지는 고른 자료 ${num(picks.length)}개를 찾아봅니다` : search ? PLAIN_SEARCH : PLAIN_NOTICE;
  if (plainText.textContent !== text) plainText.textContent = text;
  if (searchBox.checked !== search) searchBox.checked = search;
  plainLine.classList.toggle("looks", picks.length > 0 || search);
  const why = runningItem() ? "답변 중입니다"
    : !app.state.project?.warehouse.exists ? "동기화한 자료가 없어 고를 수 없습니다"
    : !categories.length && !sourceNames.length ? "고를 자료가 없습니다" : "";
  const label = "이번 메시지에 쓸 자료 고르기";
  if (why) pickButton.setAttribute("aria-disabled", "true");
  else pickButton.removeAttribute("aria-disabled");
  pickButton.setAttribute("aria-label", why ? `${label} (${why})` : label);
  pickButton.setAttribute("data-tip", why ? `${label} · ${why}` : label);
}

// The thin line before the entry where the conversation changed its mode.
const switchLine = (mode) => h("div", { class: "mode-switch", role: "separator",
  "aria-label": mode === "plain" ? "여기부터 일반 대화" : "여기부터 자료 질문" },
h("span", null, mode === "plain" ? "여기부터 일반 대화" : "여기부터 자료 질문"));

// node.switches: [entry index, mode], drawn before the entry at that index (at the end while it has not come yet).
function paintSwitches(chat) {
  const entries = chat.entries;
  const switches = (isReal(app.state.cid) && node()?.switches) || chat.node.switches || [];
  const wanted = new Set();
  for (const [at, mode] of switches) {
    if (!Number.isInteger(at) || at <= 0 || !KINDS[mode]) continue;  // nothing before the first entry to set apart
    const local = at - (chat.start || 0);
    if (local < 0 || local > entries.length || (local === entries.length && chat.newer != null)) continue;
    const key = `${at}:${mode}`;
    wanted.add(key);
    let line = markers.get(key);
    if (!line) markers.set(key, line = switchLine(mode));
    const next = entries[local] ? shown.get(entries[local].id) : null;
    if (next) { if (line.nextSibling !== next) items.insertBefore(line, next); }
    else if (line.parentNode !== items || line.nextSibling) items.append(line);
  }
  for (const [key, line] of markers) if (!wanted.has(key)) { line.remove(); markers.delete(key); }
}

// --- 위키 범위: the wiki notes a 일반 대화 may read (design note chat §3.3) -----------------------------------------

const wikiScopeOf = (cid) => peek(cid)?.noteScope ?? (isReal(cid) ? node()?.note_scope : null) ?? null;
let wikiSummary = { key: "", value: null };

function paintWikiScope(plain) {
  const { cid } = app.state;
  const scope = plain && cid ? wikiScopeOf(cid) : null;
  const label = "위키 범위";
  wikiButton.hidden = !plain || !cid;
  wikiButton.classList.toggle("narrowed", !!scope);
  const why = runningItem() ? "답변 중에는 범위를 바꿀 수 없습니다" : "";
  if (why) wikiButton.setAttribute("aria-disabled", "true"); else wikiButton.removeAttribute("aria-disabled");
  wikiButton.setAttribute("aria-label", why ? `${label} (${why})` : label);
  wikiButton.setAttribute("data-tip", why ? `${label} · ${why}` : "이 대화가 읽을 위키 노트와 폴더");
  wikiLine.hidden = !scope;
  if (!scope) { fill(wikiLine); return; }
  const key = JSON.stringify([cid, scope]);
  if (wikiSummary.key !== key) {
    wikiSummary = { key, value: null };
    notescope.summaryOf(app, scope, node()?.note?.path).then((value) => {
      if (wikiSummary.key !== key) return;
      wikiSummary.value = value;
      paintWikiScope(plainNow());
    }, () => {});
  }
  fill(wikiLine, "위키 범위: ", notescope.summaryLine(wikiSummary.value, { key: "ask-ns" }));
}

function wikiScopeDialog() {
  const { cid } = app.state;
  notescope.open({ app, cid: isReal(cid) ? cid : null, anchor: (isReal(cid) ? node()?.note?.path : null) || null, scope: wikiScopeOf(cid),
    onApply: async (scope) => {
      if (!isReal(cid)) app.tabs.cache(cid).noteScope = scope;
      else {
        await notescope.save(app, cid, scope);
        await app.loadChats();
        await app.loadChat();
      }
      paint();
    } });
}

// Types come from the project inventory, filing and paths from the latest category listing.
const scopeKinds = {
  mail: ["메일", "mail"], folder: ["폴더", "folder"], files: ["파일", "doc"],
  site: ["웹사이트", "globe"], github: ["GitHub", "git"], wiki: ["위키", "book"], other: ["기타 자료", "src"],
};
let scopeFiling = new Map();

function sourceScopeName(source, name) {
  if (source?.type !== "files") return name;
  const shown = upload.shownName(name);
  return shown !== name && sourceNames.includes(shown) ? `${shown} (${name})` : shown;
}

function scopeKind(source) {
  if (source?.file || source?.type === "outlook-live") return "mail";
  return Object.hasOwn(scopeKinds, source?.type) ? source.type : "other";
}

function questionGroups(ids) {
  const files = new Map(app.state.project.sources.map((source) => [source.name, source]));
  const byId = new Map(categories.map((c) => [c.id, c]));
  const grouped = Object.fromEntries(Object.entries(scopeKinds).map(([key, [title, glyph]]) =>
    [key, { title, glyph, items: [] }]));
  for (const name of sourceNames) {
    const source = files.get(name);
    const kind = name === "wiki" ? "wiki" : scopeKind(source);
    const category = byId.get(scopeFiling.get(name));
    const mail = source?.mail_index?.indexed;
    const status = source?.pending === "sync" ? "동기화 전" : mail != null && `메일 ${num(mail)}통`;
    const origin = kind === "mail" ? (source.type === "outlook-live" ? "Outlook 앱" : "Outlook 파일") : "";
    const detail = kind === "wiki" ? "위키 문서 전체"
      : [origin, status, category?.path || "미분류"].filter(Boolean).join(" · ");
    grouped[kind].items.push({ id: `s:${name}`, name: kind === "wiki" ? "위키" : sourceScopeName(source, name), detail, terms: name });
  }
  const children = new Map();
  for (const item of categories) {
    const parent = item.parent ?? null;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(item);
  }
  const tree = (parent) => (children.get(parent) || []).flatMap((item) => [
    { id: item.id, name: item.path, detail: `자료 ${num(item.count)}개` }, ...tree(item.id),
  ]);
  const groups = [{ title: "분류", glyph: "tag", category: true, items: tree(null) }, ...Object.values(grouped)];
  // A lost listing should never silently expand a saved restriction into unrestricted search.
  const known = new Set(groups.flatMap(({ items }) => items.map((item) => item.id)));
  const missing = ids.filter((id) => !known.has(id));
  if (missing.length) groups.unshift({ title: "확인 필요", glyph: "warn", items: missing.map((id) =>
    ({ id, name: scopeName(id, true), detail: "현재 목록에 없음" })) });
  return groups;
}

async function scopeDialog() {
  const { cid, id: project } = app.state;
  await loadCategories();
  if (app.state.cid !== cid || app.state.id !== project) return;
  const count = h("span", { class: "scope-count", role: "status" });
  const paintCount = (ids) => {
    const wiki = sourceNames.includes("wiki") && ids.some((id) => !id.startsWith("s:"));
    count.textContent = ids.length ? `선택 ${ids.length}개${wiki ? " · 위키 포함" : ""}` : "전체 자료";
  };
  const current = scopeOf(cid);
  const picker = questionScopeList(questionGroups(current), current, paintCount);
  const ok = h("button", { type: "submit", class: "btn primary" }, "적용");
  const dialog = openDialog({
    title: "질문 범위",
    wide: true,
    cls: "scope-dlg",
    body: [...picker.nodes,
      h("p", { class: "help" }, sourceNames.includes("wiki") ? "분류를 고르면 하위 자료와 위키도 검색합니다. " : "분류는 하위 자료까지 포함합니다. ",
        "앞선 대화는 그대로 유지됩니다.")],
    footer: [count, btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const ids = picker.ids();
      if (cid === "new") app.tabs.cache(cid).scope = ids;
      else {
        try {
          await app.mutateChats(() => app.api(url(cid), "PATCH", { scope: ids }));
        } catch (error) {
          dialog.setError(error);
          return;
        }
        delete peek(cid)?.scope;
      }
      dialog.close();
      paint();
    }),
  });
  // Enter applies, the arrows move between the rows (Space toggles, as a checkbox does).
  dialog.body.addEventListener("keydown", (e) => {
    const box = e.target;
    if (!(box instanceof HTMLInputElement) || box.type !== "checkbox") return;
    if (e.key === "Enter") { e.preventDefault(); dialog.form.requestSubmit(); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const boxes = [...dialog.body.querySelectorAll(".scope-list input[type=checkbox]")].filter((b) => !b.closest("[hidden]"));
    const next = boxes[boxes.indexOf(box) + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) { e.preventDefault(); next.focus(); }
  });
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
    if (app.state.cid === chat.id) app.newChat(chat.parent ?? null);
  } catch (error) {
    app.fail(error);
  }
}

// --- entries ------------------------------------------------------------------------------------

function paintPages(chat) {
  olderBox.hidden = chat.older == null && chat.newer == null;
  newerBox.hidden = chat.newer == null;
  if (olderBox.hidden) return;
  const key = [chat.node.id, chat.start, chat.node.count, chat.older, chat.newer].join("/");
  if (olderBox.dataset.page === key) return;
  olderBox.dataset.page = key;
  const page = (label, skip) => btn(label, () => app.loadChat(skip).catch(app.fail), { kind: "small" });
  fill(olderBox, chat.older != null && page("이전 문답 보기", chat.older),
    h("span", { class: "small muted" }, `전체 ${chat.node.count}건 중 ${chat.start + 1}~${chat.start + chat.entries.length}번째 문답`));
  fill(newerBox, chat.newer != null && page("다음 문답 보기", chat.newer),
    chat.newer > 0 && page("최신 문답으로", 0));
}

function paintEntries(chat) {
  paintPages(chat);
  const entries = chat.entries;
  const ids = new Set(entries.map((e) => e.id));
  for (const [id, element] of shown) if (!ids.has(id)) { element.remove(); shown.delete(id); }
  for (const [at, entry] of entries.entries()) {
    const old = shown.get(entry.id);
    if (!old) continue;
    if ((old.dataset.revision || "") !== (entry.edit_revision || "") || (old.dataset.assets || "") !== (entry.asset_revision || "")) {
      const fresh = entryNode(chat.node.id, entry, (chat.start || 0) + at + 1, entries[at - 1]);
      old.replaceWith(fresh);
      shown.set(entry.id, fresh);
    } else wikinotes.update(old, entry);
  }
  if (graph && !graph.trigger.isConnected) graph.dispose();
  const added = entries.filter((e) => !shown.has(e.id));
  if (!added.length) { paintSwitches(chat); markCorrected(); return; }
  const first = !shown.size;
  const follow = first || tail.held() || nearBottom();
  for (const entry of added) {
    const at = entries.indexOf(entry);
    const element = entryNode(chat.node.id, entry, (chat.start || 0) + at + 1, entries[at - 1]);
    shown.set(entry.id, element);
    items.append(element);
  }
  paintSwitches(chat);
  markCorrected();
  if (pending && ids.has(pending.id)) endPending();
  drawCharts();  // now, so that scrolling counts their height
  if (root.hidden) return;
  if (first) land();  // a conversation drawn anew: as on coming back to it
  else if (follow) stick();
  else offerJump("새 답");  // arrived below the reader: never moved under them
}

function markCorrected() {
  const chat = current();
  if (chat) for (const [id, element] of shown) correct.mark(element, chat.node.id, id);
}

function reuse(question, images, cid) {
  if (images?.length) reattach(cid, images);  // never asked again without what it was about
  input.value = question;
  keepDraft();
  grow();
  paintSend();
  input.focus();
}

// The diff attached to a question is askdb's own, so it carries askdb's chip, not the model's.
const diffNode = (text, key) => (typeof diffView.block === "function" ? diffView.block(text, { chip: diffView.CHIP_RESOLVED })
  : codeBlock(text, { key }));

// The diff that went with a question, folded; drawn when it is first opened.
function attachedDiff(attached, key) {
  if (attached?.kind !== "diff") return null;
  const body = h("div");
  const box = h("details", { class: "q-diff" }, summary(`첨부 diff: ${attached.title}`, { "data-key": key }), body);
  box.addEventListener("toggle", () => {
    if (box.open && !body.childElementCount) fill(body, diffNode(attached.text, `${key}-code`));
  });
  return box;
}

// A name cut in the middle, so that its start and its extension stay.
const short = (name) => (name.length > 24 ? `${name.slice(0, 13)}…${name.slice(-10)}` : name);

// The files that went with a question; each opens in the source panel.
function attachedFiles(paths, id, at) {
  if (!app.FEATURES.attach || !paths?.length) return null;
  return h("div", { class: "q-files" }, paths.map((path, i) => (app.FEATURES.panel
    ? h("button", { type: "button", class: "btn quiet small", title: path, "aria-haspopup": "dialog",
      "aria-label": `첨부 파일 ${path}`, "data-key": `${id}-att-${i}`,
      onclick: () => files.openPanel({ source: upload.ATTACHMENTS, path, at }) },
    icon("clip"), h("span", { translate: "no" }, short(path)))
    : h("span", { class: "chip", title: path, translate: "no" }, short(path)))));
}

// A question of more than 120 characters or with a line break is a quieter 16/26 and folded to six lines.
const FOLD_CHARS = 120;
// Wide blocks (a table, code, a photo) grow to the right of the column only when their content needs 80 px or more
// (design 3.3, H7); otherwise they keep the column, so that neighbours share the right edge.
const BLEED_NEEDS = 80;
const WIDE = ":is(.answer,.md)>:is(.tablecard,.codebox),.show-group>.show-media";  // a diff takes the whole pane (chat.css)
const watched = new WeakSet();
// A code box grows for any line that does not fit; what still does not fit scrolls inside, with a fade on the
// clipped right edge (the fade goes when the end is in view).
const fade = (box) => {
  const code = box.querySelector(":scope>.code");
  if (code) box.classList.toggle("fade", code.scrollWidth - code.clientWidth - code.scrollLeft > 1);
};
const fitting = new ResizeObserver((list) => {
  for (const { target: box } of list) {
    const column = box.parentElement?.clientWidth;
    if (!box.isConnected || !column) continue;
    box.classList.remove("bleed");
    box.classList.add("measure");
    const need = box.offsetWidth - column;
    box.classList.remove("measure");
    box.classList.toggle("bleed", need >= (box.classList.contains("codebox") ? 1 : BLEED_NEEDS));
    if (box.classList.contains("codebox")) fade(box);
  }
});
function watchWide(node) {
  if (node.nodeType !== 1) return;
  for (const box of [...(node.matches(WIDE) ? [node] : []), ...node.querySelectorAll(WIDE)]) {
    if (watched.has(box)) continue;
    watched.add(box);
    fitting.observe(box);
    box.querySelector(":scope>.code")?.addEventListener("scroll", () => fade(box), { passive: true });
    box.addEventListener("click", () => requestAnimationFrame(() => fade(box)));  // 줄바꿈 changes what is clipped
  }
}

const measures = new WeakMap();
const clamps = new ResizeObserver((list) => { for (const { target } of list) measures.get(target)?.(); });

// The facts of the question, one line (13 --ink3): when, the scope it was asked in, what went with it.
function questionMeta({ at, scope, paths, id, attached, mode, lookup }) {
  const facts = [
    at && h("span", { class: "q-fact" }, icon("clock", "s14"), when(at)),
    mode === "plain" && h("span", { class: "q-fact q-plain", title: lookup === "all" ? "필요하면 등록한 모든 자료를 찾아봄"
      : lookup === "picked" ? "고른 자료를 찾아봄" : "등록한 자료 없이 답함" }, icon("chat", "s14"), "일반 대화"),
    scope?.length > 0 && h("span", { class: "q-fact", title: scope.join(", ") }, icon("src", "s14"),
      `범위: ${scope.length > 1 ? `${scope[0]} 외 ${num(scope.length - 1)}` : scope[0]}`),
  ].filter(Boolean);
  const attachments = attachedFiles(paths, id, at);
  const diff = attachedDiff(attached, `${id}-diff`);
  if (!facts.length && !attachments && !diff) return null;
  return h("div", { class: "q-meta" }, facts, attachments, diff);
}

// The question as the heading of its turn (design §5.2). The word 질문 stays for screen readers only.
function questionBlock(question, id, details) {
  const { images, cid } = details;
  const parts = pictures.split(question);  // pasted tables are drawn as tables below the words
  const long = parts.text.length > FOLD_CHARS || parts.text.includes("\n");
  const text = h("span", { class: "q-text" }, parts.text);
  const again = () => reuse(question, images, cid);
  const title = h("h2", { class: "q-title", "data-long": long || null }, h("span", { class: "sr" }, "질문: "), text);
  let fold = null;
  if (long) {
    // Only a question that really is cut shows the button.
    const measure = () => { fold.hidden = !title.hasAttribute("data-open") && text.scrollHeight <= text.clientHeight + 1; };
    fold = btn("펼치기", () => {
      const open = title.toggleAttribute("data-open");
      fold.textContent = open ? "접기" : "펼치기";
      fold.setAttribute("aria-expanded", String(open));
    }, { kind: "quiet small", attrs: { "aria-expanded": "false", "data-key": `${id}-qfold`, hidden: true } });
    measures.set(text, measure);
    clamps.observe(text);
  }
  // Desktop: the two words beside the heading, revealed by hover or focus. App: one ⋯ button at the right of the heading.
  const more = iconButton("more", "질문 메뉴", () => openMenu(more, [
    { label: "다시 질문", icon: "ask", onSelect: again },
    { label: "복사", icon: "copy", onSelect: () => copyText(question, text) },
    { label: "질문 저장", icon: "star", onSelect: () => savedList.save(question) },
  ]), { tip: "질문 메뉴", cls: "q-more" });
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("data-key", `${id}-qmenu`);
  return h("header", { class: "q" },
    h("div", { class: "q-row" }, title,
      h("div", { class: "q-acts" },
        btn("다시 질문", again, { kind: "quiet small", attrs: { "data-key": `${id}-again` } }),
        btn("복사", () => copyText(question, text), { kind: "quiet small", attrs: { "data-key": `${id}-qcopy` } }),
        btn("저장", () => savedList.save(question), { kind: "quiet small", glyph: "star",
          attrs: { "data-key": `${id}-qsave`, "aria-label": "질문 저장" } })),
      more),
    fold, ...pictures.tableViews(parts.tables),
    pictures.sent(images, (name) => pictureUrl(cid, name), { again: () => reattach(cid, images) }),
    questionMeta({ id, ...details }));
}

function headline(error) {
  if (error.includes("자동 재시도") || error.includes("시간 초과")) return { head: "AI 서비스가 답하지 않았습니다", next: "잠시 뒤 다시 질문하세요. 되풀이되면 아래 내용을 확인하세요." };
  if (error.includes("인증")) return { head: "AI 연결을 확인하세요", settings: true, next: "AI 연결 정보를 확인한 뒤 다시 질문하세요." };
  if (error.includes("연결 테스트")) return { head: "답을 만들지 못했습니다", settings: true, next: "설정에서 연결을 확인한 뒤 다시 질문하세요." };
  if (error.includes("한도")) return { head: "요청이 많아 잠시 쉬어야 합니다", next: "잠시 뒤에 다시 질문하세요." };
  if (error.includes("연결할 수 없습니다")) return { head: "AI 서비스에 연결하지 못했습니다", next: "연결 상태를 확인한 뒤 다시 질문하세요." };
  return { head: "답을 만들지 못했습니다", next: "같은 질문을 다시 해 보세요. 되풀이되면 아래 내용을 확인하세요." };
}

// A stopped answer keeps what it did before: the queries that ran and how long it ran. It is an
// information row with the square glyph, never an error (design §5.8).
function stoppedBlock(entry, again) {
  const ran = entry.queries || [];
  const queries = app.advanced() ? ran : [];
  const waited = !ran.length && !(entry.seconds > 0);  // stopped before it started: it only waited
  return callout("info", [
    h("p", null, waited ? "대기 중에 중지했습니다." : "답변을 중지했습니다."),
    entry.seconds > 0 && h("p", { class: "small muted" }, `${seconds(Math.round(entry.seconds))} 동안 실행하다 중지했습니다.`),
    queries.length > 0 && h("details", { class: "stopped-queries" },
      summary(`중지 전에 실행한 조회 ${num(queries.length)}개`),
      queries.map((q, i) => codeBlock(q, { lang: "sql", key: `${entry.id}-stop-${i}` }))),
  ], { action: again, glyph: "stop" });
}

function errorBlock(entry, cid) {
  const stopped = entry.error === STOPPED;
  // 다시 질문 is the one primary action of a failure; a stopped answer is not one, so its button is plain.
  const again = btn("다시 질문", () => reuse(entry.question, entry.images, cid),
    { kind: stopped ? "small" : "primary small", attrs: { "data-key": `${entry.id}-retry` } });
  if (stopped) return stoppedBlock(entry, again);
  const { head: title, settings, next } = headline(entry.error);
  // The technical message folds; a short one is left open, it is often all there is to say.
  const open = entry.error.length <= 140 && !entry.error.includes("\n");
  return callout("crit", [
    h("p", null, next),
    h("details", { class: "error-more", open },
      summary("자세한 내용", { "data-key": `${entry.id}-error-more` }),
      h("p", { class: "message mono" }, entry.error)),
  ], {
    head: title,
    action: h("div", { class: "row" },
      settings && btn("설정에서 연결하기", () => app.go("settings"), { kind: "small" }), again),
  });
}

// What markdown.js asks its caller to build.
// A turn drawn without pins (a summary): every object is left as it is.
const NO_PINS = { mark: (node) => node };

// What visualplan.js draws with: the chart and diagram drawers of this page, the pin, the request of the route, and
// what to refresh when a plan arrives (the 근거 panel, if it was opened). Answers without a plan keep 차트로 보기.
function visualCtx(cid, entry, pins, legacy) {
  const entryUrl = `${url(cid)}/entries/${encodeURIComponent(entry.id)}`;
  return {
    chart: (spec) => chartCard(spec, false),
    diagram: (code, lang, n) => (lang === "mindmap" ? mindmapNode(app, code, { chat: { cid, eid: entry.id } })
      : diagramNode(app, code, false, lang, { failed: (why) => diagramFailed(entry, code, lang, why, `vp${n}`) })),
    pin: (node, n) => pins.mark(node, { kind: "figure", n }, ".vp-acts"),
    post: (target, want) => app.api(`${entryUrl}/visuals`, "POST", { target, want }),
    changed: () => {
      const panel = document.getElementById(`how-${entry.id}`);
      if (panel?.childElementCount) builders.get(panel)?.();
    },
    legacy,
  };
}

function context(cid, entry, pins = NO_PINS) {
  let blocks = 0, refs = 0, tables = 0, drawings = 0;
  const entryUrl = `${url(cid)}/entries/${encodeURIComponent(entry.id)}`;
  return {
    codeBlock: (text, { lang }) => pins.mark(codeBlock(text, { lang, key: `${entry.id}-code-${blocks++}` }), { kind: "code", text }, ".codehead"),
    htmlPreview: (code, index) => pins.mark(appCard(`${entryUrl}/html/${index}`, code, `${entry.id}-html-${index}`, entry),
      { kind: "html", n: index }, ".preview-bar"),
    diagram: (code, lang) => {
      const n = drawings++;
      return pins.mark(diagramNode(app, code, false, lang, { failed: (why) => diagramFailed(entry, code, lang, why, n) }),
        { kind: "diagram", text: code });
    },
    schedule: (code, lang) => scheduleNode(code, lang, { today: todayLocal(), mode: "read" }),
    mindmap: (code) => mindmapNode(app, code, { chat: { cid, eid: entry.id } }),
    // Only a block the server found safe is drawn; any other stays a code block.
    svgPreview: (code, index) => (entry.svgs || []).includes(index)
      ? pins.mark(previewCard(`${entryUrl}/svg/${index}`, code, `${entry.id}-svg-${index}`, { lang: "svg", title: "SVG 그림" }),
        { kind: "svg", n: index }, ".preview-bar")
      : null,
    deck: (code, index) => deckViewer({
      app, code, source: `${entryUrl}/deck?block=${index}`, file: `${entryUrl}/deck.pptx?block=${index}`,
    }),
    // The n of a Markdown table is its place among the tables of this text, counted here (the server counts the same way).
    table: (align, headCells, rows) => {
      const n = tables++, node = markdownTable(align, headCells, rows, `${entry.id}-md-${blocks++}`);
      if (pins !== NO_PINS && !entry.error) node.append(vplan.quickActions(entry, { from: "md_table", n }, visualCtx(cid, entry, pins)));
      return pins.mark(node, { kind: "mdtable", n });
    },
    openExternal: app.openExternal,
    fileRef: app.FEATURES.panel ? (text) => fileRef(text, entry, `${entry.id}-ref-${refs++}`) : undefined,
    diff: typeof diffView.block === "function" ? (text) => diffView.block(text) : undefined,
    show: app.FEATURES.show ? (text, n) => showView.group(cid, entry, n) : undefined,
    // Numbers in the text are bound only when the question asked for them: with the request off a
    // "[1]" the model wrote means nothing and stays as typed (the 근거 list still shows).
    cite: app.FEATURES.cite && entry.evidence && entry.cite ? (n) => citeView.marker(entry, n, { sql: app.advanced() }) : undefined,
  };
}

function markdownTable(align, headCells, rows, key) {
  const cls = (i) => (align[i] === "right" ? "n" : align[i] === "center" ? "c" : null);
  const body = rows.map((row) => h("tr", null, row.map((cell, i) => {
    const td = h("td", { class: cls(i) }, cell);
    if (td.textContent.length > 32) td.classList.add("wrap");
    return td;
  })));
  // In an answer a table has no card (design §4.5): rules only, the caption above when there is one.
  const card = h("div", { class: "tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표", "data-scroll": key },
      h("table", null,
        h("thead", null, h("tr", null, headCells.map((cell, i) => h("th", { class: cls(i), scope: "col" }, cell)))),
        h("tbody", null, body))));
  checkIn(card);   // the layout gate (tableqa.js): reads it when idle, repairs by class, says what it did
  return card;
}

// The page a model wrote: framed with every sandbox restriction, from its own strict route.
function previewCard(src, code, key, { lang = "html", title = "HTML 미리보기" } = {}) {
  const frame = h("div", { class: "preview-frame" }, h("iframe", { sandbox: "", src, title,
    loading: "lazy", referrerpolicy: "no-referrer" }));
  const source = h("div", { class: "preview-code", hidden: true });
  const choose = (value) => {
    frame.hidden = value !== "view";
    source.hidden = value === "view";
    if (value !== "view" && !source.childElementCount) fill(source, codeBlock(code, { lang, key: `${key}-code` }));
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

// --- a page the model wrote, run on a press (design chat web app) -------------------------------
// The first view is the dead preview. 실행 puts in its place a frame of the `/run` route: an opaque
// origin with scripts only (the route's policy forbids every connection, frame, form target and base,
// and its boot script refuses navigations). Messages from it are words for the error list, nothing more.

const APP_MAX = 512 * 1024;  // htmlapp.MAX_APP: bytes of a page that may run
const APP_LINES = 30;  // error lines kept in a card
const APP_SILENT = 6000;  // ms without a beat from a visible running app before it is called stuck
const appRunning = new Map();  // card key -> { data }: what runs, for this page's life only
const appFrames = new Map();  // running iframe -> its card's handler
const appDataOk = new Set();  // card keys whose rows the person agreed to give the app, for this page's life only

// The one frame that runs a page (the chat's app card and the dashboard's, dashapp.js): scripts and forms only, from a
// `/run` route, without a referrer.
function runFrame(src, query, { title, onload } = {}) {
  return h("iframe", { sandbox: "allow-scripts allow-forms", src: `${src}/run${query}`, title, referrerpolicy: "no-referrer", onload });
}

const appFit = new Map();  // card key -> { height, auto, shrink }: the last fit, so a card drawn again does not jump
// Only the frame's own window, from an opaque origin, reaches its card (appfit.routeMessage).
addEventListener("message", (e) => routeMessage(e, appFrames));

function appCard(src, code, key, entry) {
  const bytes = new TextEncoder().encode(code).length;
  const hasData = Array.isArray(entry.result?.columns) && entry.result.columns.length > 0;
  const tooBig = bytes > APP_MAX;
  const box = h("div", { class: "preview-frame" });
  const source = h("div", { class: "preview-code", hidden: true });
  const lines = h("ol", { class: "app-log-lines" });
  const more = h("p", { class: "app-log-more", hidden: true });
  const log = h("div", { class: "app-log", role: "log", "aria-label": "앱 오류", hidden: true },
    h("p", { class: "app-log-head" }, "앱이 알린 오류와 막힌 동작"), lines, more);
  const stuck = h("p", { class: "app-stuck", role: "status", hidden: true },
    icon("warn"), "앱이 응답하지 않습니다. 중지를 누르면 멈춥니다.");
  const note = h("p", { class: "preview-note" });
  const dataBox = hasData && h("input", { type: "checkbox", "data-key": `${key}-data`,
    checked: !!appRunning.get(key)?.data, onchange: () => { warn(); if (appRunning.has(key)) begin(); } });
  const dataWarn = hasData && h("p", { class: "app-data-warn", role: "note", hidden: !dataBox.checked },
    icon("warn"), APP_DATA_WARN);
  const warn = () => { if (dataWarn) dataWarn.hidden = !dataBox.checked; };
  let frame = null, dropped = 0, beat = 0, timer = null, loads = 0, shown = false, fitter = null;
  const fitPrefs = () => appFit.get(key) || { auto: true, shrink: true };

  const say = (kind, text) => {
    if (lines.childElementCount >= APP_LINES) {
      dropped++;
      more.hidden = false;
      more.textContent = `외 ${num(dropped)}건`;
      return;
    }
    lines.append(h("li", { class: kind === "error" ? "app-log-error" : null }, String(text).slice(0, 300)));
    log.hidden = false;
  };
  const heard = (data) => {
    if (fitter?.heard(data)) return;  // a size, for the frame only (appfit.fitReader)
    if (!data || typeof data !== "object" || data.askdbApp !== 1 || typeof data.kind !== "string"
      || typeof data.text !== "string") return;
    if (data.kind === "tick") { beat = Date.now(); stuck.hidden = true; return; }
    if (data.kind === "error" || data.kind === "blocked") say(data.kind, data.text);
  };
  const deadFrame = () => h("iframe", { sandbox: "", src, title: "HTML 미리보기", loading: "lazy",
    referrerpolicy: "no-referrer" });
  const forget = () => {
    clearInterval(timer);
    timer = null;
    if (frame) appFrames.delete(frame);
    fitter?.stop();
    fitter = null;
    drawFit(null);
  };
  const stop = (why) => {
    forget();
    appRunning.delete(key);
    frame = null;
    fill(box, deadFrame());
    stuck.hidden = true;
    if (why) say("blocked", why);
    draw();
  };
  // The rows go in after a second yes, asked once per app block in this page's life.
  async function begin() {
    if (dataBox?.checked && !appDataOk.has(key)) {
      const yes = await confirmDialog({ title: "앱에 답의 표를 넣을까요?", text: APP_DATA_WARN, ok: "표를 넣고 실행", danger: true });
      if (yes) appDataOk.add(key);
      else {
        dataBox.checked = false;
        warn();
      }
    }
    start();
  }
  function start() {
    forget();
    const data = !!dataBox?.checked;
    appRunning.set(key, { data });
    lines.replaceChildren();
    log.hidden = more.hidden = true;
    dropped = loads = 0;
    shown = false;
    beat = Date.now();
    const id = fitId();  // its size messages carry it (htmlapp.FIT); messages with another are dropped
    frame = runFrame(src, `?fit=${id}${data ? "&data=1" : ""}`, { title: "HTML 앱 실행 화면",
      // A second load is the page navigating (refused by askdb's frame-src, or a reload the guard refuses): the frame goes.
      onload: () => { if (++loads > 1) stop("앱이 다른 페이지로 이동하려 해서 멈췄습니다."); } });
    appFrames.set(frame, heard);
    const prefs = fitPrefs();
    fitter = fitFrame(box, frame, { id, start: prefs.height, auto: prefs.auto, shrink: prefs.shrink,
      onState: (state) => { appFit.set(key, { height: state.height, auto: state.auto, shrink: state.shrink }); drawFit(state); } });
    fill(box, frame);
    timer = setInterval(() => {
      if (!frame?.isConnected) { if (shown) forget(); return; }  // the card was drawn over
      shown = true;
      const visible = document.visibilityState === "visible" && !box.hidden;
      if (!visible) { beat = Date.now(); return; }
      if (Date.now() - beat > APP_SILENT) stuck.hidden = false;
    }, 2000);
    draw();
  }
  const runBtn = btn("실행", () => (appRunning.has(key) ? stop() : begin()), {
    kind: "small primary", attrs: { "data-key": `${key}-run` } });
  const bigBtn = btn("큰 창으로", () => big(!card.classList.contains("app-big")), {
    kind: "quiet small", glyph: "full", attrs: { "data-key": `${key}-big`, "aria-pressed": "false" } });
  const onKey = (e) => { if (e.key === "Escape") big(false); };
  // The frame's height: fitted to the page (auto) or as the person drags it (fixed); wide pages shrunk or scrolled.
  const autoBtn = btn("높이 자동 맞춤", () => { const on = autoBtn.getAttribute("aria-pressed") !== "true"; fitter?.auto(on); }, {
    kind: "quiet small", attrs: { "data-key": `${key}-fit-auto`, "aria-pressed": "true", hidden: true,
      title: "끄면 높이가 고정되고 아래 모서리를 끌어 바꿀 수 있습니다" } });
  const shrinkBtn = btn("축소해서 맞추기", () => { const on = shrinkBtn.getAttribute("aria-pressed") !== "true"; fitter?.shrink(on); }, {
    kind: "quiet small", attrs: { "data-key": `${key}-fit-shrink`, "aria-pressed": "true", hidden: true,
      title: "앱 화면이 칸보다 넓을 때 줄여서 한눈에 보여 줍니다. 끄면 옆으로 스크롤합니다" } });
  const reloadBtn = btn("새로고침", () => start(), {
    kind: "quiet small", glyph: "sync", attrs: { "data-key": `${key}-reload`, hidden: true } });
  const fullBtn = btn("전체 화면", () => (document.fullscreenElement === card ? document.exitFullscreen() : card.requestFullscreen?.())
    ?.catch?.(() => toast("전체 화면으로 열 수 없습니다")), {
    kind: "quiet small", glyph: "window", attrs: { "data-key": `${key}-fullscreen`, hidden: true } });
  function drawFit(state) {
    const on = !!state;
    autoBtn.hidden = reloadBtn.hidden = !on;
    fullBtn.hidden = !on || !document.fullscreenEnabled;
    if (!on) { shrinkBtn.hidden = true; return; }
    autoBtn.setAttribute("aria-pressed", String(state.auto));
    shrinkBtn.setAttribute("aria-pressed", String(state.shrink));
    shrinkBtn.hidden = !(state.over === "shrink" || state.scaled);  // only when the page is wider than the frame
  }
  // The card itself goes to the top layer (a manual popover): moved in the DOM, the frame would load again.
  function big(on) {
    if (on === card.classList.contains("app-big")) return;
    if (on) {
      card.setAttribute("popover", "manual");
      card.showPopover?.();
    } else if (card.hasAttribute("popover")) {
      if (card.matches(":popover-open")) card.hidePopover();
      card.removeAttribute("popover");
    }
    card.classList.toggle("app-big", on);
    fitter?.refit();
    bigBtn.setAttribute("aria-pressed", String(on));
    bigBtn.lastChild.textContent = on ? "작게 보기" : "큰 창으로";
    if (on) document.addEventListener("keydown", onKey);
    else document.removeEventListener("keydown", onKey);
  }
  const draw = () => {
    const on = appRunning.has(key);
    runBtn.textContent = on ? "중지" : "실행";
    runBtn.setAttribute("aria-label", on ? "앱 중지" : "앱 실행");
    note.textContent = tooBig
      ? "앱이 너무 커서(512KB 초과) 실행하지 않고 코드만 보여 줍니다."
      : on ? "실행 중 · 네트워크·저장소·페이지 이동은 막혀 있습니다."
        : "스크립트는 꺼져 있습니다. 실행을 누르면 격리된 칸에서 켜집니다.";
  };
  const choose = (value) => {
    box.hidden = value !== "view";
    source.hidden = value === "view";
    if (value !== "view" && !source.childElementCount) fill(source, codeBlock(code, { lang: "html", key: `${key}-code` }));
  };
  const option = (value, label) => h("label", null,
    h("input", { type: "radio", name: key, value, checked: value === (tooBig ? "code" : "view"), disabled: tooBig && value === "view",
      "data-key": `${key}-${value}`, onchange: () => choose(value) }),
    h("span", null, label));
  const save = (e) => busy(e.currentTarget, async () => {
    try {
      const made = await app.api(`${src}/wiki`, "POST", {});
      toast(`위키에 ‘${made.title}’ 문서를 만들었습니다`);
    } catch (error) {
      toast(error.message || "위키에 저장하지 못했습니다");
    }
  });
  const card = h("div", { class: "card preview app-card" },
    h("div", { class: "preview-bar" },
      h("div", { class: "seg", role: "radiogroup", "aria-label": "보기 방식" }, option("view", "미리보기"), option("code", "코드 보기")),
      !tooBig && runBtn,
      !tooBig && hasData && h("label", { class: "app-data", title: "결과 표를 마스킹해 window.ASKDB_DATA 로 넣습니다" },
        dataBox, h("span", null, "답의 표를 앱에 넣기")),
      !tooBig && bigBtn,
      !tooBig && fullBtn,
      !tooBig && reloadBtn,
      !tooBig && autoBtn,
      !tooBig && shrinkBtn,
      btn("다운로드", () => downloadFrom(`${src}/file`, "askdb-app.html"), {
        kind: "quiet small", glyph: "down", attrs: { "data-key": `${key}-file` } }),
      btn("위키에 저장", save, { kind: "quiet small", glyph: "book", attrs: { "data-key": `${key}-wiki` } }),
      btn("복사", (e) => copyText(code, e.currentTarget, "HTML을 복사했습니다"), {
        kind: "quiet small", glyph: "copy", attrs: { "data-key": `${key}-copy` } }),
      note),
    dataWarn || null, stuck, box, source, log);
  if (tooBig) choose("code");
  else if (appRunning.has(key)) start();
  else fill(box, deadFrame());
  draw();
  return card;
}

// --- the files behind an answer: they open in the source panel (design §6) ----------------------

function refButton(label, ref, key) {
  return h("button", { type: "button", class: "srcref", "aria-haspopup": "dialog", "data-key": key,
    // A reference inside a link opens the panel, not the link.
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); files.openPanel(ref); } }, label);
}

// The text of an inline code span that names a file of a registered source, as a button.
function fileRef(text, entry, key) {
  const found = REFERENCE.exec(text);
  if (!found || !app.state.project?.sources.some((s) => s.name === found[1])) return null;
  const [, source, path, from, to] = found;
  return refButton(text, { source, path, from: from ? Number(from) : null, to: to ? Number(to) : null,
    at: entry.at }, key);
}

const spanText = (source, path, from, to) => `${source}/${path}${from ? ` · ${from}${to && to !== from ? `-${to}` : ""}행` : ""}`;

// The rows of the result that name a file (a docs.chunks or docs.search query), for the 근거 panel.
function resultFiles(entry) {
  const result = app.FEATURES.panel && entry.result;
  if (!result) return null;
  const columns = result.columns.map((c) => String(c).toLowerCase());
  const [source, path, start, end] = ["source", "path", "start_line", "end_line"].map((c) => columns.indexOf(c));
  if (source < 0 || path < 0) return null;
  const found = new Map();
  for (const row of result.rows) {
    if (typeof row[source] !== "string" || typeof row[path] !== "string") continue;
    const from = Number(row[start]) || null, to = from && (Number(row[end]) || from);
    found.set(JSON.stringify([row[source], row[path], from, to]), { source: row[source], path: row[path], from, to });
    if (found.size >= ROWS_SHOWN) break;
  }
  if (!found.size) return null;
  return h("div", null, h("h3", null, "결과에 나온 자료"), h("ul", { class: "sp-rows" }, [...found.values()].map((ref, i) => {
    const label = spanText(ref.source, ref.path, ref.from, ref.to);
    return h("li", null, h("span", null, label), btn("열기", () => files.openPanel({ ...ref, at: entry.at }),
      { kind: "small", attrs: { "aria-label": `${label} 열기`, "aria-haspopup": "dialog",
        "data-key": `${entry.id}-row-${i}` } }));
  })));
}

function sourcesRow(entry) {
  const sources = entry.sources;
  if (!sources?.length) return null;
  const panel = app.FEATURES.panel;
  return h("div", { class: "files" },
    h("span", { class: "files-label" }, panel ? "참고한 자료" : "참고한 파일"),
    h("ul", null, sources.slice(0, SOURCES_SHOWN).map((s, i) => {
      const meaning = citeView.foundChip(s);
      if (!panel) {
        const text = `${s.source} · ${s.path}${s.lines ? `:${s.lines}` : ""}`;
        return h("li", { title: text }, text, meaning);
      }
      const [from, to] = String(s.lines || "").split("-").map((n) => Number(n) || null);
      return h("li", { class: "sp-li" }, refButton(spanText(s.source, s.path, from, to),
        { source: s.source, path: s.path, from, to, at: entry.at }, `${entry.id}-src-${i}`), meaning);
    })),
    sources.length > SOURCES_SHOWN && h("span", { class: "files-more" }, `외 ${num(sources.length - SOURCES_SHOWN)}개`));
}

// "추론 높음"; "추론 자동" when the model has levels and none was chosen; nothing when it has none.
function effortFact(entry) {
  if (entry.effort) return h("span", { title: entry.effort }, `추론 ${models.effortLabel(entry.effort)}`);
  return models.hasLevels(entry.model) ? "추론 자동" : null;
}

// The mode an answer ran in, when it was not 보통 (older entries say fast and detailed).
const TAGS = { light: "가벼운", deep: "깊은", fast: "가벼운", detailed: "깊은" };

function answerDuration(value) {
  if (value < 0.01) return "0.01초 미만";
  return value < 60 ? `${num(value, value < 1 ? 2 : 1)}초` : seconds(value);
}

// The stored wall clock includes the queue. The earlier execution-only seconds remain a fallback for old chats.
function answerTime(entry, panel) {
  if (entry.error === STOPPED) return "중지됨";
  const split = entry.timing?.time_split;
  const total = split?.total;
  const fallback = Number.isFinite(entry.seconds) && entry.seconds > 0 && `실행 ${answerDuration(entry.seconds)}`;
  if (!Number.isFinite(total) || total < 0) return fallback;
  if (entry.error) return `오류까지 ${answerDuration(total)}`;
  const label = `답변 ${answerDuration(total)}`;
  const button = h("button", { type: "button", class: "fact-elapsed", "aria-controls": panel.id,
    "aria-expanded": "false", "aria-label": `${label} · 시간 내역`,
    onclick: () => {
      if (!panel.childElementCount) {
        const first = entry.timing.first_text;
        fill(panel, h("p", { class: "small" }, `질문 접수부터 답변 완료까지 ${answerDuration(total)}`,
          Number.isFinite(first) && first >= 0 && first <= total && ` · 첫 본문 수신 ${answerDuration(first)}`),
          basisView.timeSplit(split));
      }
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
    } }, label, icon("chev-down", "s14"));
  return button;
}

// The footer facts of a turn (13 --ink3, tabular): what it cost and what answered. Model and effort are on every
// answer, and stand out (700) when they are not those of the turn before.
function turnFacts(entry, before, elapsed) {
  const queries = entry.queries || [];
  const changed = !!before?.model && !!entry.model && (before.model !== entry.model || before.effort !== entry.effort);
  // Each fact is one unbroken piece (the stylesheet puts the dot after it): the line may wrap between facts, never inside one.
  const said = connections.answeredBy(entry);  // 답한 연결: <label> · <model>; an old entry has none
  const who = [said ? h("span", { class: "fact-conn" }, said) : entry.backend,
    h("span", { class: changed ? "fact-changed" : null }, [said ? null : entry.model, effortFact(entry)].filter(Boolean)
      .flatMap((part, i) => (i ? [" · ", part] : [part])))].filter((part) => part && (typeof part === "string" || part.textContent))
    .flatMap((part, i) => (i ? [" · ", part] : [part]));
  const note = entry.sync_note;
  const pages = basisView.livePages(entry);
  const info = entry.mode_info;
  // 자동 says what it chose, with one press to fix the mode (shown under the latest answer only: chat.css).
  const tag = info?.asked === "auto"
    ? h("span", { class: "fact-mode" }, basisView.autoLabel(info), h("span", { class: "mode-change" }, " · ",
      h("button", { type: "button", class: "mode-change-btn", "data-key": `${entry.id}-mode`, "aria-haspopup": "menu",
        onclick: (e) => { if (!runningItem()) modeMenu(e.currentTarget); } }, "바꾸기")))
    : TAGS[entry.answer_mode] || null;
  const parts = [note ? [note.syncing ? `동기화 중 · ${app.when(note.synced_at)} 데이터로 답함`
    : `${app.when(note.synced_at)} 동기화 기준 · 바뀐 내용 미반영`] : [], [tag],
  [!(entry.mode === "plain" && !entry.lookup) && `쿼리 ${num(queries.length)}개`], [pages > 0 && `실시간 ${num(pages)}쪽`],
    [answerTime(entry, elapsed)],
    [connections.switchedFrom(entry)],
    [entry.continued > 0 && `답이 길어 ${num(entry.continued)}번 이어서 썼습니다`],
    [entry.length_cut > 0 && `설정한 길이 제한 ${num(entry.length_cut)}자 적용`], who];
  return parts.filter((part) => part.length && part[0]).map((part) => h("span", { class: "fact" }, part));
}

// A diagram was asked for and the answer typed it in characters (─│┌, +---+): one press asks again for a drawing.
// Not done by itself: a second run costs the person's model time, and a typed tree may be what they wanted.
function redrawOffer(entry) {
  if (!entry.text || entry.error || !ASKED.test(entry.question || "") || !textArt(entry.text)) return null;
  return callout("info", h("p", { class: "message" }, "글자로 그린 그림이 있습니다. 상자와 화살표로 다시 그리게 할 수 있습니다."), {
    glyph: "diagram", action: btn("다이어그램으로 다시 그리기", () => submit(REDRAW),
      { kind: "small", attrs: { "data-key": `${entry.id}-redraw` } }),
  });
}

// Why the answer is short or old: the program stopped at its step limit, or an earlier answer is shown again.
function answerNotes(entry) {
  const again = entry.reused;
  const notes = [];
  if (again?.text) notes.push(callout("info", h("p", { class: "message" }, `${again.text}${again.at ? ` (${app.when(again.at)})` : ""}`)));
  if (entry.budget?.text) notes.push(callout("warn", h("p", { class: "message" }, entry.budget.text)));
  if (entry.mindmap_check?.failed?.length) notes.push(callout("warn", h("p", { class: "message" }, "마인드맵을 그리지 못했습니다. 코드는 그대로 둡니다.")));
  return notes;
}

// The answer text: a long one is drawn in steps (markdown.js renderInto), once, when the turn is made.
function answerText(cid, entry, pins) {
  const box = h("div", { class: "md" });
  renderInto(box, entry.text, context(cid, entry, pins));
  return box;
}

// Older exchanges were summarised for this answer (show_chat `compacted`); they are still the first turns above.
function compactedNote(entry, said = null) {
  const done = entry.compacted;
  if (!done || !(done.turns > 0)) return null;
  const toFirst = () => {
    const first = items.querySelector(".entry");
    if (!first) return;
    tail.release();
    first.scrollIntoView({ block: "start" });
    const target = first.querySelector(".q-title") || first;
    if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
  };
  return h("div", { class: "turn-compacted" },
    h("p", { class: "tc-line" }, icon("info", "s14"), h("span", null, said || `앞부분 ${num(done.turns)}개 대화를 요약해 이어갑니다`),
      btn("원래 대화 보기", toFirst, { kind: "quiet small", attrs: { "data-key": `${entry.id}-compacted-first` } })),
    (done.summary || said && entry.text) && h("details", { class: "tc-summary", "data-key": `${entry.id}-compacted` },
      summary("요약 보기", { "data-key": `${entry.id}-compacted-toggle` }),
      h("div", { class: "md" }, renderText(done.summary || entry.text, summaryContext(entry)))));
}

// The summary is askdb's own text, not the answer: its blocks are shown as code, never run or numbered.
function summaryContext(entry) {
  let blocks = 0;
  const code = (text, { lang } = {}) => codeBlock(text, { lang, key: `${entry.id}-sum-code-${blocks++}` });
  return { codeBlock: code, htmlPreview: (text) => code(text, { lang: "html" }), deck: (text) => code(text, { lang: "slides" }),
    table: (align, headCells, rows) => markdownTable(align, headCells, rows, `${entry.id}-sum-${blocks++}`),
    openExternal: app.openExternal };
}

// A summary made by 요약하기 or 새 대화로 이어가기 (kind "summary"): a quiet turn, the summary folded, no answer controls.
function summaryEntry(entry) {
  const from = entry.continued_from;
  const known = from && (app.state.chats?.nodes || []).some((n) => n.id === from);
  const marker = entry.compacted ? compactedNote(entry, entry.question) : h("div", { class: "turn-compacted" },
    h("p", { class: "tc-line" }, icon("info", "s14"), h("span", null, entry.question || "이전 대화 요약"),
      from && btn("원래 대화 열기", () => app.openChat(from), { kind: "quiet small",
        attrs: { "data-key": `${entry.id}-continued-from`, disabled: !known, title: known ? null : "원래 대화를 찾을 수 없습니다" } })),
    entry.text && h("details", { class: "tc-summary", "data-key": `${entry.id}-summary` },
      summary("요약 보기", { "data-key": `${entry.id}-summary-toggle` }),
      h("div", { class: "md" }, renderText(entry.text, summaryContext(entry)))));
  return h("section", { class: "entry entry-summary", "aria-label": entry.question || "이전 대화 요약" }, marker);
}

// A drawing of the answer that cannot be drawn: a short note, its lines as words, 다시 그리기 (only the picture is
// asked again), and the source behind a button. Never the code as the picture.
function diagramFailed(entry, source, lang, why, n) {
  const lines = visuals.asText(source);
  const code = codeBlock(source, { lang: lang === "diagram" || lang === "wave" ? lang : "mermaid" });
  code.hidden = true;
  const toggle = btn("원본 보기", () => {
    code.hidden = !code.hidden;
    toggle.setAttribute("aria-expanded", String(!code.hidden));
  }, { kind: "quiet small", attrs: { "aria-expanded": "false", "data-key": `${entry.id}-vis-src-${n}` } });
  return h("div", { class: "vis-fail", role: "note" },
    h("p", { class: "vis-fail-head" }, icon("warn", "s16"), h("span", null, lang === "wave" ? "파형을 그리지 못했습니다 (형식 오류)" : "다이어그램을 그리지 못했습니다 (형식 오류)")),
    why && h("p", { class: "help" }, String(why).slice(0, 200)),
    lines.length > 0 && h("ul", { class: "vis-fail-lines" }, lines.map((line) => h("li", null, line))),
    h("div", { class: "row" },
      !entry.error && btn("다시 그리기", () => submit(visuals.redrawQuestion(why)),
        { kind: "small", glyph: "diagram", attrs: { "data-key": `${entry.id}-vis-redraw-${n}` } }),
      toggle),
    code);
}

// 차트로 보기: a chart made from the result table here, with no model call (visuals.autoChart). 항상 draws it
// under the table (folded when the table is long); 자동 offers it folded; 끔 and an answer with a chart: nothing.
function autoChartNode(entry, result) {
  const level = visuals.levelOr(entry.visuals, "auto");
  if (level === "off" || entry.chart || entry.error) return null;
  const spec = visuals.autoChart(result);
  if (!spec) return null;
  const { reason, ...drawn } = spec;
  const body = h("div", { class: "vis-auto-body" });
  if (level === "always" && result.rows.length <= visuals.AUTO_FOLD_ROWS) {
    fill(body, h("p", { class: "vis-why" }, reason), chartCard(drawn, false));  // the one-line reason, then the chart
    return h("div", { class: "vis-auto" }, body);
  }
  const build = () => { if (!body.childElementCount) fill(body, chartCard(drawn, false)); };  // the summary says why
  const box = h("details", { class: "vis-auto", ontoggle: () => { if (box.open) build(); } },
    summary(`차트로 보기 · ${reason.replace(/^차트: /, "")}`, { "data-key": `${entry.id}-autochart` }), body);
  return box;
}

// One exchange as the 대화 screen draws it, for the note sidebar (notechat.js).
const entryView = (cid, entry, turn) => entryNode(cid, entry, turn, null);

// 알아서 다하기: a chip, and what it did, decided and left open, folded. The answer says the same in its own words.
function autopilotNote(entry) {
  const log = entry.autopilot;
  if (!log || typeof log !== "object") return null;
  const list = (value) => (Array.isArray(value) ? value : []);
  const steps = list(log.steps), decisions = list(log.decisions), open = list(log.open);
  const items = (texts) => texts.map((text) => h("li", null, text));
  return h("div", { class: "ap-log" }, h("span", { class: "chip accent" }, "알아서 다하기"),
    (steps.length > 0 || decisions.length > 0 || open.length > 0) && h("details", null, summary("단계 기록"),
      steps.length > 0 && h("ol", null, items(steps)),
      decisions.length > 0 && h("ul", null, items(decisions)),
      open.length > 0 && [h("p", { class: "rs-hint" }, "확인할 것"), h("ul", null, items(open))]));
}

function editAnswer(cid, entry, url) {
  const field = h("textarea", { class: "input answer-source", rows: "12", "aria-label": "답변 본문", spellcheck: "false" });
  field.value = entry.text;
  const preview = h("div", { class: "md answer-preview", hidden: true });
  const history = h("input", { type: "checkbox", checked: entry.use_for_history !== false });
  const submit = h("button", { class: "btn primary", type: "submit" }, "저장");
  const cancel = btn("취소", () => { if (guard()) dialog.close(); });
  const discard = btn("변경 버리기", () => dialog.close(), { kind: "danger", attrs: { hidden: true } });
  const review = btn("미리보기", () => {
    if (preview.hidden) {
      fill(preview, renderText(field.value, summaryContext(entry)));
      field.hidden = true;
      preview.hidden = false;
      review.textContent = "편집";
    } else {
      preview.hidden = true;
      field.hidden = false;
      review.textContent = "미리보기";
      field.focus();
    }
  });
  const dirty = () => field.value !== entry.text || history.checked !== (entry.use_for_history !== false);
  function guard() {
    if (submit.disabled) return false;
    if (!dirty()) return true;
    discard.hidden = false;
    dialog.setError(new Error("저장하지 않은 수정 내용이 있습니다. 버리면 이전 답변이 유지됩니다."));
    return false;
  }
  const leaving = (event) => { if (dirty()) { event.preventDefault(); event.returnValue = ""; } };
  async function save() {
    if (submit.disabled) return;
    if (!dirty()) { dialog.close(); return; }
    if (!field.value.trim()) { dialog.setError(new Error("답변 본문을 입력하세요.")); return; }
    submit.disabled = discard.disabled = field.disabled = history.disabled = true;
    try {
      await app.api(url + "/edit", "POST", { text: field.value, revision: entry.edit_revision || "", use_for_history: history.checked });
    } catch (error) {
      dialog.setError(error);
      submit.disabled = discard.disabled = field.disabled = history.disabled = false;
      return;
    }
    dialog.close();
    toast("답변을 저장했습니다.");
    if (app.state.cid === cid) app.loadChat().catch(app.fail);
  }
  const revisions = [...(entry.edit_history || [])].reverse();
  if (entry.original_text) revisions.unshift({ text: entry.original_text, at: "원문" });
  const versions = revisions.map((version) => h("details", null, summary(version.at === "원문" ? "원문 보기" : when(version.at)),
    h("pre", { class: "answer-original" }, version.text), btn(version.at === "원문" ? "원문으로 되돌리기" : "이 버전 불러오기", () => {
      if (submit.disabled) return;
      if (field.hidden) review.click();
      field.value = version.text;
      field.focus();
      checkRefs();
    }, { kind: "small" })));
  const warning = h("p", { class: "help", role: "status" });
  function checkRefs() {
    const missing = [...field.value.matchAll(/근거\s*(표|그림)\s*(\d+)/g)].some(([, kind, n]) =>
      Number(n) !== 1 || !(kind === "표" ? entry.result : entry.chart));
    warning.textContent = missing ? "연결된 근거에 없는 표 또는 그림 번호가 있습니다." : "";
    warning.hidden = !missing;
  }
  field.addEventListener("input", checkRefs);
  field.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) { e.preventDefault(); save(); }
  });
  const dialog = openDialog({ title: "답변 수정", wide: true, guard,
    body: [h("p", { class: "help" }, "본문만 바뀝니다. 원문과 근거는 보존됩니다. Ctrl 또는 ⌘ + Enter로 저장할 수 있습니다."),
      field, preview, warning, h("label", { class: "check" }, history, "이후 질문에 수정한 답변 사용"), versions],
    footer: [review, discard, cancel, submit], onSubmit: save, onClose: () => removeEventListener("beforeunload", leaving) });
  addEventListener("beforeunload", leaving);
  checkRefs();
}

// The graph is outside the scrollable thread. Keeping its DOM alive preserves the viewport,
// active filters and focused node when moving between a long answer and its references.
function showAnswerGraph(trigger, entry, answer, openSource, restoring) {
  if (graph?.trigger === trigger) { graph.expand(); return; }
  // The wiki's note chat also uses entryNode. Its answers never replace this pane's graph.
  const attached = root.contains(trigger);
  let marked = null;
  if (!attached) { openGraph(app, { entry, open: follow }); return; }
  graph?.dispose();
  // Store only a pointer in this tab's in-memory cache. On return, use the freshly rendered answer.
  const tab = app.tabs.cache(shownCid);
  const pin = restoring || { id: entry.id, folded: false };
  tab.answerGraph = pin;
  const id = `answer-graph-${++serial}`;
  const close = btn(null, () => dispose(true), { kind: "quiet small iconbtn", glyph: "x",
    attrs: { "aria-label": "그래프 닫기", "data-tip": "그래프 닫기", "data-key": "graph-close" } });
  const minimize = btn("접기", fold, { kind: "quiet small", attrs: { "data-key": "graph-minimize" } });
  const panel = h("aside", { class: "answer-graph", id, "aria-label": "답변 관계 그래프" });
  const back = btn("그래프로 돌아가기", expand, { kind: "small graph-return", glyph: "diagram",
    attrs: { "data-key": "graph-return", "aria-controls": id, hidden: true } });
  // Leave at least 360 px for the conversation and 290 px for the graph.
  let returning = !!restoring;
  const resize = () => {
    if (!root.clientWidth) return;
    const narrow = root.clientWidth < 650;
    // Returning to a tab should neither steal keyboard focus nor cover the answer on a small phone.
    if (returning) {
      panel.hidden = pin.folded || narrow;
      back.hidden = !panel.hidden;
      trigger.setAttribute("aria-expanded", String(!panel.hidden));
      returning = false;
    }
    root.classList.toggle("graph-narrow", narrow);
    thread.inert = narrow && !panel.hidden;
  };
  const observer = new ResizeObserver(resize);
  function dispose(restore = false) {
    observer.disconnect();
    marked?.classList.remove("graph-target");
    panel.remove();
    back.remove();
    root.classList.remove("graph-host", "graph-narrow");
    thread.inert = false;
    trigger.removeAttribute("aria-controls");
    trigger.setAttribute("aria-expanded", "false");
    graph = null;
    if (restore && tab.answerGraph === pin) delete tab.answerGraph;
    if (restore && trigger.isConnected) trigger.focus({ preventScroll: true });
  }
  function fold() {
    pin.folded = true;
    panel.hidden = true;
    back.hidden = false;
    thread.inert = false;
    trigger.setAttribute("aria-expanded", "false");
    back.focus({ preventScroll: true });
  }
  function expand() {
    pin.folded = false;
    panel.hidden = false;
    resize();
    back.hidden = true;
    trigger.setAttribute("aria-expanded", "true");
    (panel.querySelector('.wg-stage [aria-pressed="true"]') || minimize).focus({ preventScroll: true });
  }
  function follow(node) {
    if (attached) {
      if (graph?.trigger !== trigger) return;
      tail.release();
      if (root.classList.contains("graph-narrow")) fold();
    }
    marked?.classList.remove("graph-target");
    marked = null;
    if (node.source) { openSource(node); return; }
    if (node.kind !== "answer") {
      const needle = (node.kind === "owner" ? "@" : node.kind === "issue" ? "#" : "") + node.title;
      const exact = node.kind === "concept" && [...answer.querySelectorAll(".md strong")].find((el) => el.textContent === needle);
      marked = exact || [...answer.querySelectorAll(".md :is(p,li,td,th,h1,h2,h3,h4,h5,h6,blockquote)")]
        .find((el) => el.textContent.includes(needle));
      if (attached) marked?.classList.add("graph-target");
    }
    (marked || answer).scrollIntoView({ block: marked ? "center" : "start" });
  }
  graph = { trigger, dispose, expand, escape: () => panel.hidden ? dispose(true) : fold() };
  trigger.setAttribute("aria-controls", id);
  openGraph(app, { entry, open: follow, mount: ({ controls, note, save }) => {
    panel.append(h("div", { class: "graph-heading" }, icon("diagram"),
      h("div", null, h("h2", null, "답변 관계 그래프"),
        h("p", { class: "graph-question", title: entry.question }, entry.question), note), minimize, close),
      h("div", { class: "graph-content" }, ...controls),
      h("div", { class: "graph-actions" }, btn("답변으로", () => follow({ kind: "answer" }),
        { kind: "small quiet", attrs: { "data-key": "graph-answer" } }), save));
  } });
  root.classList.add("graph-host");
  root.append(panel, back);
  observer.observe(root);
  if (restoring) resize();
  else expand();
}

function entryNode(cid, entry, turn, before) {
  if (entry.kind === "summary") return summaryEntry(entry);
  const result = entry.result;
  const single = result && result.columns.length === 1 && result.rows.length === 1;
  const how = h("div", { class: "card how", hidden: true, id: `how-${entry.id}` });
  const deck = h("div", { class: "auto-deck", hidden: true, id: `deck-${entry.id}` });
  const panelButton = (label, glyph, panel, build, key) => {
    const button = btn(h("span", { class: "btn-lbl" }, label), () => {
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
      if (!panel.hidden && !panel.childElementCount) build();
    }, { kind: "quiet small", glyph, attrs: { "aria-expanded": "false", "aria-controls": panel.id, "data-key": key,
      "aria-label": label, "data-tip": label } });
    return button;
  };
  const entryUrl = `${url(cid)}/entries/${encodeURIComponent(entry.id)}`;
  const pins = objects.scope(cid, entry);
  const tableBox = result && !single ? pins.button({ kind: "table" }) : null;
  const vctx = visualCtx(cid, entry, pins, () => (result && !single ? autoChartNode(entry, result) : null));
  // A long answer is drawn in steps (answerText); one with pictures in its words is drawn whole, so that every
  // {{img:…}} is there for relpics.inline.
  // 언어 점검: an answer with stray runs left is drawn whole, so that every one gets its mark.
  const stray = !entry.edited_at && entry.koguard?.left > 0 && entry.koguard.left_scripts;
  const displayed = entry.report_layout && !entry.edited_at ? { ...entry, text: research.displayText(entry) } : entry;  // research.js: report labels
  const md = entry.text && (stray ? koguard.markStray(h("div", { class: "md" }, renderText(displayed.text, context(cid, entry, pins))), stray)
    : String(entry.text).includes("{{") ? h("div", { class: "md" }, renderText(displayed.text, context(cid, entry, pins)))
    : answerText(cid, displayed, pins));
  relpics.inline(md, app, cid, entry, entryUrl); // relpics
  if (entry.note?.refs) noteref.decorate(md, entry, (ref) => app.noteRef?.(ref));  // [§3]: the passage of a note
  if (md) checkIn(md);   // the arrows of the text (tableqa.js); its tables are checked as they are drawn
  const answer = h("article", { class: "answer", "aria-label": `답변: ${entry.question}` },
    single && pins.mark(h("div", { class: "stat" }, h("span", { class: "label" }, result.columns[0]),
      h("span", { class: "value" }, result.rows[0][0] === null ? "–" : cellText(result.rows[0][0]))), { kind: "number" }),
    entry.edited_at && btn("수정됨 · 원문 보기", () => editAnswer(cid, entry, entryUrl),
      { kind: "quiet small edit-stamp", attrs: { "data-key": `${entry.id}-original` } }),
    compactedNote(entry),
    formats.label(entry, entryUrl),
    autopilotNote(entry),
    koguard.reasoningSection(entry),
    md,
    redrawOffer(entry),
    answerNotes(entry),
    wikinotes.box(entry, { app, cid, table: markdownTable, code: (text, lang, key) => codeBlock(text, { lang, key }) }),
    app.FEATURES.show && showView.rest(cid, entry),
    entry.error && errorBlock(entry, cid),
    relpics.strip(app, cid, entry, entryUrl), // relpics
    vplan.figuresNode(entry, vctx));
  const figure = entry.chart && pins.mark(chartCard(entry.chart, !(result && !single)), { kind: "chart" });
  const sourceTable = result && !single && pins.own(dataTable(result, { first: 8, key: `${entry.id}-table`, label: `결과 표: ${entry.question}`,
      card: false, caption: "표 1. 조회 결과",
      actions: [tableButtons(result, entry.question, entry.id, app.hasExcel() ? `${entryUrl}/result.xlsx` : null), tableBox,
        vplan.quickActions(entry, { from: "sql", n: 0 }, vctx)] }), tableBox);
  const outputs = [figure && ["그림 1", figure], sourceTable && ["표 1", sourceTable]].filter(Boolean);
  if (outputs.length) {
    const refs = h("div", { class: "row answer-refs", "aria-label": "조회 근거" });
    for (const [label, target] of outputs) {
      target.tabIndex = -1;
      refs.append(btn("근거 " + label, () => {
        how.dispatchEvent(new Event("basis-open"));
        requestAnimationFrame(() => {
          drawCharts();
          target.focus({ preventScroll: true });
          target.scrollIntoView({ block: "nearest" });
        });
      }, { kind: "small", glyph: "doc", attrs: { "aria-controls": how.id } }));
    }
    answer.append(refs);
  }
  pins.attach(answer);
  // Made now, in the same call as the answer text: cite.js hands the numbers of that text to it.
  const cited = app.FEATURES.cite && citeView.section(entry, { sql: app.advanced() });

  const documents = [cited || sourcesRow(entry), resultFiles(entry)].filter(Boolean);
  const explain = !!outputs.length || basisView.has(entry, basisParts(entry, documents));
  const buildHow = () => {
    basisView.fillPanel(how, entry, basisParts(entry, documents));
    if (outputs.length) how.prepend(h("div", { class: "basis-outputs" }, outputs.map(([, target]) => target)));
  };
  builders.set(how, buildHow);
  // A number in the text opens the panel to show its item (cite.js).
  how.addEventListener("basis-open", () => {
    if (!how.childElementCount) buildHow();
    how.hidden = false;
    how.parentElement.querySelector(`[aria-controls="${how.id}"]`)?.setAttribute("aria-expanded", "true");
  });

  const openGraphSource = (node) => {
    const ref = node.source;
    if (ref?.source === "wiki" && ref.path) app.go("wiki", app.state.id, { rest: ref.path.split("/") });
    else if (ref && app.FEATURES.panel && !["sql", "mail"].includes(ref.kind)) citeView.openSource(entry, ref, answer);
    else if (ref && explain) {
      how.dispatchEvent(new Event("basis-open"));
      how.scrollIntoView({ block: "start" });
    }
  };
  const graphButton = !entry.error && (entry.text || entry.sources?.length > 0 || entry.evidence?.length > 0) &&
    btn(h("span", { class: "btn-lbl" }, "그래프 보기"), () => showAnswerGraph(graphButton, entry, answer, openGraphSource),
      { kind: "quiet small", glyph: "diagram", attrs: { "data-key": `${entry.id}-graph`, "aria-expanded": "false", "aria-label": "그래프 보기", "data-tip": "그래프 보기" } });
  const elapsed = h("div", { class: "answer-elapsed", id: `elapsed-${++serial}`, hidden: true });
  const foot = h("footer", { class: "evidence" }, h("div", { class: "evidence-row" }, h("p", { class: "facts" }, turnFacts(entry, before, elapsed)),
    h("div", { class: "evidence-acts" },
      explain && panelButton("근거", "doc", how, buildHow, `${entry.id}-how`),
      graphButton,
      (entry.text || result) && panelButton("슬라이드로", "slides", deck, () => fill(deck, deckViewer({
        app, source: app.sqlFree(`${entryUrl}/deck?block=auto`), file: app.sqlFree(`${entryUrl}/deck.pptx?block=auto`),
      })), `${entry.id}-slides`),
      !entry.error && (entry.text || result) && vplan.footButton(entry, vctx),
      !entry.error && (entry.text || result) && btn(h("span", { class: "btn-lbl" }, "정정"), () => correct.open(cid, entry, turn),
        { kind: "quiet small", glyph: "edit", attrs: { "data-key": `${entry.id}-fix`, "aria-label": "정정", "data-tip": "정정" } }),
      entry.text && !entry.error && btn(h("span", { class: "btn-lbl" }, "수정"), () => editAnswer(cid, entry, entryUrl),
        { kind: "quiet small", glyph: "edit", attrs: { "data-key": `${entry.id}-edit`, "aria-label": "답변 수정", "data-tip": "답변 수정" } }),
      entry.text && btn(h("span", { class: "btn-lbl" }, "답변 복사"), () => copyText(keywords.strip(relpics.plainText(entry)), null, "답변을 복사했습니다"),
        { kind: "quiet small", glyph: "copy", attrs: { "data-key": `${entry.id}-answer-copy`, "aria-label": "답변 복사", "data-tip": "답변 복사" } }),
      pins.answerButton(() => board.pin(cid, entry)),
      pins.foot(),
      !entry.error && !entry.research && wikisend.button(entry, wikiUrl(entry, entryUrl), { key: `${entry.id}-wiki-state`, kind: "quiet small" }),
      !entry.error && exportButton(entry, entryUrl, cid, turn),
      turnMenuButton(cid, entry, turn))), elapsed);
  const section = deep.decorate(cid, entry, h("section", { class: "entry", "data-revision": entry.edit_revision || "", "data-assets": entry.asset_revision || "" },  // research.js: a report's outline and sources
    questionBlock(entry.question, entry.id, { at: entry.at, scope: entry.scope, paths: entry.attachments,
      attached: entry.attached, images: entry.images, cid, mode: entry.mode, lookup: entry.lookup }), answer, foot, how, deck));
  if (graphButton) section.restoreGraph = (pin) => showAnswerGraph(graphButton, entry, answer, openGraphSource, pin);
  return section;
}

// The Markdown of this turn, of the start through it, or of the whole conversation, to the clipboard.
async function copyMarkdown(cid, turn, scope) {
  const query = scope === "all" ? "" : scope === "upto" ? `?turn=${turn}&upto=1` : `?turn=${turn}`;
  let data;
  try {
    data = await app.api(app.sqlFree(`${url(cid)}/markdown${query}`));
  } catch (error) {
    toast(error.message);
    return;
  }
  const done = { turn: "이 답을 Markdown으로 복사했습니다", upto: `처음부터 ${turn}번째 답까지 복사했습니다`,
    all: "대화 전체를 Markdown으로 복사했습니다" }[scope];
  await copyOrShow(data.text, done, "Markdown");
}

// Prints one turn: the print style sheet shows only the marked turn (design 9.3).
function printTurn(entry) {
  const node = shown.get(entry.id);
  if (!node) return;
  node.dataset.print = "";
  window.print();
  delete node.dataset.print;
}

// One place to take an answer out of askdb: a file of the server's (xlsx, pptx, pdf) or the browser's
// print window, where "PDF로 저장" makes the PDF.
function exportButton(entry, entryUrl, cid, turn) {
  const button = btn(h("span", { class: "btn-lbl" }, "내보내기"), () => openMenu(button, [
    { label: "근거 포함 복사", icon: "copy", onSelect: () => copyMarkdown(cid, turn, "turn") },
    app.hasExcel() && { label: "엑셀 (.xlsx)", icon: "down",
      onSelect: () => downloadFrom(app.sqlFree(`${entryUrl}/answer.xlsx`), "askdb.xlsx") },
    (entry.text || entry.result) && { label: "파워포인트 (.pptx)", icon: "slides",
      onSelect: () => exportDeck(app, app.sqlFree(`${entryUrl}/deck.pptx?block=auto`), "askdb.pptx") },
    { label: "PDF로 저장", icon: "down", onSelect: () => savePdf(entry, cid, turn) },
    { label: "PDF로 저장 (인쇄 창)", icon: "print", onSelect: () => printPdf(entry) },
    ...((entry.text || entry.result) ? wikisend.menuItems(entry, wikiUrl(entry, entryUrl), app.state.id) : []),
  ].filter(Boolean)), { kind: "quiet small", glyph: "export", menu: true, attrs: { "data-key": `${entry.id}-export`,
    "aria-label": "이 답 내보내기", "data-tip": "내보내기" } });
  return button;
}

// 위키에 보내기 saves at once (wikisend.js); a deep research report goes through its own route.
function wikiUrl(entry, entryUrl) {
  return entry.research && !entry.edited_at ? `${app.base()}/research/${encodeURIComponent(entry.research)}/wiki` : `${entryUrl}/wiki-note`;
}

// The server's PDF of this answer: drawn as the share file is, with each web app as a picture of its first
// screen. Without Edge or Chrome on this PC (409) the browser's print window does it instead.
async function savePdf(entry, cid, turn) {
  toast("PDF를 만드는 중입니다…", { ms: 3000 });
  let response;
  try {
    response = await fetch(app.sqlFree(`${url(cid)}/export.pdf?turn=${turn}`));
  } catch {
    toast("서버에 연결하지 못했습니다");
    return;
  }
  if (response.status === 409) {
    printPdf(entry);
    return;
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    toast(data.error || `PDF를 만들지 못했습니다 (HTTP ${response.status})`, { ms: 8000,
      action: { label: "인쇄 창으로", onclick: () => printPdf(entry) } });
    return;
  }
  const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
  let file = "askdb.pdf";
  try { file = named ? decodeURIComponent(named[1]) : file; } catch { /* keep the fallback */ }
  const blobUrl = URL.createObjectURL(await response.blob());
  const link = h("a", { href: blobUrl, download: file, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  const apps = /boxed=(\d+)/.exec(response.headers.get("X-Askdb-Apps") || "");
  const boxed = apps ? Number(apps[1]) : 0;
  toast(boxed ? `PDF를 내려받았습니다 · 앱 ${num(boxed)}개는 화면을 그리지 못해 안내 상자로 들어갔습니다` : "PDF를 내려받았습니다",
    { ms: boxed ? 8000 : 4000 });
}

function printPdf(entry) {
  const live = basisView.livePages(entry, true);
  toast("인쇄 창에서 'PDF로 저장'을 고르세요" + (live ? ` · 실시간으로 읽은 주소 ${num(live)}개가 포함됩니다` : ""), { ms: 8000 });
  // After the menu has closed and the notice is drawn: printing holds the page.
  setTimeout(() => printTurn(entry), 200);
}

function turnMenuButton(cid, entry, turn) {
  const button = iconButton("more", `${turn}번째 답 메뉴`, () => openMenu(button, [
    { label: "Markdown 복사", icon: "copy", onSelect: () => copyMarkdown(cid, turn, "turn") },
    { label: "여기까지 복사", icon: "copy", onSelect: () => copyMarkdown(cid, turn, "upto") },
    { label: "대화 전체 복사", icon: "copy", onSelect: () => copyMarkdown(cid, turn, "all") },
    entry.text && { label: "이 답으로 마인드맵 만들기", icon: "mindmap",
      onSelect: () => createMindmap(app, { type: "answer", cid, eid: entry.id }, { what: "이 답", title: String(entry.question || "").slice(0, 40) }) },
    app.FEATURES.evals && app.advanced() && "sep",
    app.FEATURES.evals && app.advanced() && { label: "평가 문항으로 추가", icon: "check",
      onSelect: () => evals.addCaseFrom({ question: entry.question, sql: entry.sql || "" }).catch(app.fail) },
  ].filter(Boolean)), { tip: "이 답 메뉴" });
  button.setAttribute("aria-haspopup", "menu");
  button.setAttribute("data-key", `${entry.id}-menu`);
  return button;
}

const builders = new WeakMap();  // panel element -> fills it

// What basis.js needs of this view. With 고급 기능 표시 off no SQL reaches the panel.
function basisParts(entry, documents) {
  const tokens = entry.tokens || { in: 0, out: 0 };
  return { documents, sql: app.advanced(), open: (sql) => app.openSql(sql),
    code: (text, key, lang = "sql") => codeBlock(text, lang ? { lang, key } : { key }),
    tokens: tokens.in > 0 || tokens.out > 0 ? `토큰 입력 ${num(tokens.in)} · 출력 ${num(tokens.out)}` : null };
}

// --- charts -------------------------------------------------------------------------------------

// A short answer has about 528px of other content (navigation, question, text, actions
// and composer). Keep axis text full-sized by laying out a shorter plot on laptops.
// Use the view height, not the composer, so typing never makes the chart jump.
let resizing = null;
function resizeCharts() {
  clearTimeout(resizing);
  resizing = setTimeout(drawCharts, 150);
}
const widths = new ResizeObserver((entries) => {
  for (const { target: box } of entries) {
    if (!box.childElementCount) draw(box);
    else if (box.clientWidth !== box.drawnAt) resizeCharts();
  }
});

function draw(box) {
  const width = box.clientWidth;
  if (!width) return;
  const reserve = width < 560 ? 584 : 528;  // on phones, actions and text wrap onto extra lines
  const framed = width >= 560 && box.closest(".basis-outputs");
  const maxHeight = framed ? Math.min(340, Math.max(180, root.clientHeight - 552))
    : Math.min(340, Math.max(216, root.clientHeight - reserve));
  if (width === box.drawnAt && maxHeight === box.drawnHeight) return;
  const focus = box.contains(document.activeElement)
    ? (document.activeElement.matches(".ch-tablebtn") ? ".ch-tablebtn" : ".ch-svg") : null;
  box.drawnAt = width;
  box.drawnHeight = maxHeight;
  box.replaceChildren();
  window.drawChart(box, document.getElementById("tip"), box.spec, { table: box.table, maxHeight });
  if (focus) box.querySelector(focus)?.focus({ preventScroll: true });
}

const drawCharts = () => items.querySelectorAll(".figure>.chart").forEach(draw);

// No card (design §5.4): the caption above ("그림 1. …"), the plot, nothing around them.
function chartCard(spec, table) {
  const box = h("figure", { class: "chart" });
  box.table = table;
  box.spec = { ...spec, title: `그림 1. ${spec.title || "조회 결과"}` };
  widths.observe(box);
  return h("div", { class: "figure" }, box);
}

// --- the answer being made ----------------------------------------------------------------------

function estimateText(estimate) {
  if (!estimate?.n) return "이 모델로 답한 기록이 아직 없어 예상 시간을 알 수 없습니다.";
  if (estimate.n < 3) return `지난번 ${seconds(Math.round(estimate.last))}`;
  return `보통 ${seconds(Math.round(estimate.median))}, 대부분 ${seconds(Math.round(estimate.p80))} 안 (최근 ${num(estimate.n)}건)`;
}

// The ordinary status refresh still drives progress. A small, bounded wait wakes the visible chat
// immediately when the draft arrives or the answer is saved, without repeatedly loading its history.
async function watchAnswer(view) {
  // Keep listening state inside each pane and leave browser connections free for user actions.
  if (view.listener || view.unavailable || made.filter((pane) => pane.listening()).length >= 2) return;
  const { id, item } = view;
  const turn = app.state.turn;
  const active = () => pending === view && app.state.turn === turn && app.state.cid === item.chat &&
    app.state.view === "ask" && !app.state.ended && !document.hidden && !root.hidden;
  if (!active()) return;
  const hasDraft = !!item.draft;
  const controller = new AbortController();
  view.listener = controller;
  const timeout = setTimeout(() => controller.abort(), 8000);
  const started = performance.now();
  let renew = false;
  try {
    const path = `${url(item.chat)}/answer-update?id=${encodeURIComponent(id)}&draft=${hasDraft ? 1 : 0}`;
    const result = await app.api(path, "GET", undefined, { signal: controller.signal });
    if (!active() || controller.signal.aborted) return;
    if (result.busy) view.unavailable = true;
    renew = !result.busy && result.changed === false && performance.now() - started >= 1000;
    if (result.changed) await app.loadChats();
  } catch {
    // Reloads, an older server and connection errors all retain the normal refresh path.
    if (!controller.signal.aborted) view.unavailable = true;
  } finally {
    clearTimeout(timeout);
    view.listener = null;
    // At most one follow-up per transition. A stale reply must never start a tight retry loop.
    if (active() && (renew || !!view.item.draft !== hasDraft)) watchAnswer(view);
  }
}

function endPending() {
  pending?.listener?.abort();
  clearInterval(ticking);
  ticking = pending = null;
  if (pendingBox) fill(pendingBox);
}

// Elapsed time as 0:42, in the head of the block (read out only when a step changes, never every second).
const clock = (total) => `${Math.floor(total / 60)}:${String(Math.floor(total % 60)).padStart(2, "0")}`;

function pendingEntry(item, answer) {
  const sent = peek(app.state.cid)?.sent;
  return h("section", { class: "entry pending" },
    questionBlock(item.question, item.id, { at: item.queued_at, paths: sent?.id === item.id ? sent.paths : item.attachments,
      images: item.images, cid: app.state.cid }),
    h("article", { class: "answer", "aria-label": "답변 작성 중" }, answer));
}

// Queued (design §5.8): one row, nothing else moves. The question heading is already in place.
function queuedPending(item) {
  const cancel = btn("대기 취소", () => stop(cancel), { kind: "quiet small", attrs: { "data-key": "pending-stop" } });
  const wait = h("span", { class: "steps-wait" });
  const live = h("p", { class: "sr", "aria-live": "polite" });
  fill(pendingBox, pendingEntry(item, h("div", { class: "steps-queued" }, icon("queue"), wait, cancel, live)));
  return { id: item.id, item, queued: true, wait, live };
}

// The 진행 block: no card, a 2 px accent bar at its left; steps, queries, the time line and a bar.
function workingPending(item) {
  const stopButton = btn("중지", () => stop(stopButton), { kind: "small", glyph: "stop", attrs: { "data-key": "pending-stop" } });
  const heading = h("b", null, "답을 만들고 있습니다");
  const breakdown = h("div", { class: "steps-split", hidden: true });
  const list = h("ol", { class: "steps-list" });
  const queries = h("div", { class: "steps-sql" });
  const count = h("span", { class: "steps-count" });
  const details = app.advanced() && h("details", null, summary("실행한 쿼리 보기"), queries);
  const box = h("div", { class: "steps-queries", hidden: true }, count, details);
  const time = h("p", { class: "steps-time" });
  const conn = h("p", { class: "steps-conn", hidden: true });
  // Live web (design-live-web §14.4): "웹에서 찾는 중 · 12쪽 읽음 · 검색 3번 · example.co.kr". 중지 stops it too.
  const web = h("p", { class: "steps-web", hidden: true, "data-key": "pending-web" });
  // 답 방식 보통 / 깊은: what the helpers are doing ("보조 2/3 · 조사 중").
  const crew = h("p", { class: "steps-web", hidden: true, "data-key": "pending-crew" });
  const over = h("p", { class: "steps-over", hidden: true }, icon("warn", "s14"),
    h("span", null, "평소보다 오래 걸리고 있습니다. 계속 기다리거나 중지할 수 있습니다."));
  const waited = h("span", null);
  const quiet = h("p", { class: "steps-over", hidden: true }, icon("warn", "s14"), waited);
  const bar = h("progress", { max: "100", value: "0", "aria-label": "예상 시간 대비 진행", hidden: true });
  const live = h("p", { class: "sr", "aria-live": "polite" });
  const elapsed = h("span", { class: "steps-clock" });
  const beat = h("p", { class: "steps-beat" });
  const draftText = h("div", { class: "md" });
  const draft = h("div", { class: "steps-draft", hidden: true }, h("p", { class: "steps-draft-label" }, "답을 정리하는 중"), draftText);
  // 성능 (perfline.js): '지금: 모델 응답 기다리는 중 · 18초', and the split when opened. Reads the newest running
  // item that the status poll already brings (no poll of its own).
  const perf = h("div", { class: "steps-perf", "data-key": "pending-perf" });
  const answerId = item.id;
  perfline.mount(perf, () => {
    const now = runningItem();
    if (now?.id !== answerId || !now.perf) return null;
    // The measured stage is already in the heading. Keep the detailed timing panel available.
    return now.time_split ? { ...now.perf, line: "시간 내역", now: { ...now.perf.now, line: "" } } : now.perf;
  }, { key: `ask-${answerId}` });
  fill(pendingBox, pendingEntry(item,
    h("section", { class: "steps-card" },
      h("div", { class: "steps-head" }, h("span", { class: "spin", "aria-hidden": "true" }),
        heading, item.autopilot && h("span", { class: "chip accent" }, "알아서 진행 중"), elapsed, stopButton),
      breakdown, list, crew, web, bar, h("div", { class: "steps-meta" }, time, box, perf), conn, beat, over, quiet, draft,
      h("p", { class: "steps-esc" }, "Esc 로 중지 (두 번)"), live)));
  return { id: item.id, item, queued: false, heading, breakdown, list, box, count, queries, shownQueries: -1, time, conn, over, quiet, waited, bar, live,
    elapsed, beat, draft, draftText, shownDraft: "", web, crew };
}

function webProgress(web) {
  const pages = Number.isFinite(web.pages) ? web.pages : 0, searches = Number.isFinite(web.searches) ? web.searches : 0;
  return ["웹에서 찾는 중", `${num(pages)}쪽 읽음`, searches > 0 && `검색 ${num(searches)}번`,
    typeof web.host === "string" && web.host].filter(Boolean).join(" · ");
}

function paintPending() {
  const item = runningItem();
  if (!item) { endPending(); return; }
  const follow = tail.held() || nearBottom();
  let made = false;
  const queued = item.phase === "queued";
  if (!pending || pending.id !== item.id || pending.queued !== queued) {
    endPending();
    made = true;
    pending = queued ? queuedPending(item) : workingPending(item);
    ticking = setInterval(tickPending, 1000);
  }
  pending.item = item;
  watchAnswer(pending);
  if (!pending.queued && pending.crew) {
    const retrying = typeof item.retry?.text === "string" ? item.retry.text : "";  // 재시도 3/20 (Request timed out)
    const text = retrying || (typeof item.crew?.line === "string" ? item.crew.line : "");
    pending.crew.hidden = !text;
    if (pending.crew.textContent !== text) pending.crew.textContent = text;
  }
  if (!pending.queued && pending.web) {
    const web = item.web && typeof item.web === "object" ? item.web : null;
    const text = web ? webProgress(web) : "";
    pending.web.hidden = !text;
    if (pending.web.textContent !== text) pending.web.textContent = text;
  }
  const queries = item.queries || [];
  if (!pending.queued && pending.shownQueries !== queries.length) {
    pending.shownQueries = queries.length;
    pending.box.hidden = !queries.length;
    pending.count.textContent = `조회 ${num(queries.length)}개 실행`;
    fill(pending.queries, app.advanced() && queries.map((q, i) => codeBlock(q, { lang: "sql", key: `${item.id}-live-${i}` })));
  }
  if (!pending.queued) {
    const text = typeof item.draft === "string" ? item.draft : "";
    if (pending.shownDraft !== text) {
      pending.shownDraft = text;
      pending.draft.hidden = !text;
      fill(pending.draftText, text && renderText(text, context(app.state.cid, { id: item.id })));
    }
  }
  tickPending();
  if (root.hidden) return;
  if (follow) stick();
  else if (made) offerJump("맨 아래로");
}

// Done: a tick (--good); now: the turning arc; the steps to come are not guessed.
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
    if (name === "model" && item.turn > 0) text += ` · ${num(item.turn)}번째 응답`;
    else if (name === "query") text += ` (${num((item.queries || []).length)}번째)`;
    if (name === "starting") extra = "AI를 시작하고 조회 도구를 연결";
    return [h("li", { class: active ? "active" : "done" },
      h("span", { class: "mark", "aria-hidden": "true" }, active ? h("span", { class: "spin" }) : icon("tick", "s14")),
      h("span", { class: "label" }, text),
      !active && h("span", { class: "took" }, seconds(Math.round(spent.get(name)))),
      extra && h("span", { class: "extra" }, extra))];
  });
}

function tickPending() {
  if (!pending) return;
  const { item, live } = pending;
  if (pending.queued) {
    const since = item.queued_at ? Math.max(0, (Date.now() - Date.parse(item.queued_at)) / 1000) : null;
    const where = item.position > 0 ? connections.queueText(item) : `대기 중${item.ahead > 0 ? ` · 앞에 ${num(item.ahead)}개` : ""}`;
    const text = `${where}${since !== null ? ` · 대기 ${clock(since)}` : ""}`;
    if (pending.wait.textContent !== text) pending.wait.textContent = text;
    if (live.textContent !== text) live.textContent = text;
    return;
  }
  const { list, time, bar, over: overLine, elapsed: clockNode } = pending;
  const now = Date.now();
  const where = connections.queueText(item);  // 시작 중 · the connection it goes to
  if (pending.conn.textContent !== where) pending.conn.textContent = where;
  pending.conn.hidden = !where;
  const split = item.time_split;
  const splitKey = JSON.stringify(split);  // refetching identical values should leave the live graph in place
  if (pending.lastSplit !== splitKey) {
    const chart = basisView.timeSplit(split);
    pending.lastSplit = splitKey;
    pending.breakdown.hidden = !chart;
    fill(pending.breakdown, chart);
  }
  const measuredStage = !pending.breakdown.hidden;
  const stage = measuredStage && ({ model: "AI 응답 생성 중", db: "DB 조회 중", other: "기타 작업 중" })[split.current];
  pending.heading.textContent = stage || "답을 만들고 있습니다";
  list.hidden = measuredStage;
  if (!measuredStage) fill(list, phaseRows(item, now));
  const started = item.started_at ? Date.parse(item.started_at) : null;
  const elapsed = started ? Math.max(0, (now - started) / 1000) : 0;
  const estimate = item.estimate;
  const measured = estimate?.n >= 3 && estimate.p80 > 0 && started;
  const over = !!measured && elapsed > estimate.p80;
  const expected = measured ? `예상 ${seconds(estimate.median)}` : estimateText(estimate);
  const lines = [measuredStage || !started ? expected : measured ? `${expected} · 지금 ${seconds(Math.floor(elapsed))}`
    : `경과 ${seconds(Math.floor(elapsed))} · ${expected}`];
  if (typeof item.limit === "number" && elapsed > LONG) {
    lines.push(`${Math.round(item.limit / 60)}분이 되면 자동으로 중지합니다.`);
  }
  time.textContent = lines.join("\n");
  clockNode.textContent = measuredStage && Number.isFinite(split.total) ? clock(split.total) : started ? clock(elapsed) : "";
  const last = item.last_activity ? Date.parse(item.last_activity) : null;
  pending.beat.hidden = measuredStage || !last;
  if (last) pending.beat.textContent = `마지막 활동 ${seconds(Math.max(0, Math.floor((now - last) / 1000)))} 전`;
  overLine.hidden = !over;
  // Nothing ends a question by itself: after a long quiet step, say what it waits for and how to stop.
  const since = item.phases?.length ? (now - Date.parse(item.phases[item.phases.length - 1][1])) / 1000 : 0;
  pending.quiet.hidden = measuredStage || since < QUIET || !["model", "query"].includes(item.phase);
  if (!pending.quiet.hidden) {
    const what = item.phase === "model" ? "AI 모델의 응답" : "조회 결과를 받은 AI 모델의 다음 응답";
    pending.waited.textContent = `${Math.floor(since / 60)}분째 ${what}을 기다리고 있습니다. 모델이 오래 걸리는 중일 수도, `
      + "연결이 멈췄을 수도 있습니다. 중지를 누르고 다시 물을 수 있습니다.";
  }
  bar.hidden = measuredStage || !measured;
  if (measured) { const share = Math.round((elapsed / estimate.p80) * 100); if (Number.isFinite(share)) bar.value = Math.max(0, Math.min(100, share)); }
  bar.classList.toggle("over", over);
  // Read out only when the step changes, not every second.
  const label = stage || PHASES.find(([name]) => name === item.phase)?.[1] || "";
  const queries = (item.queries || []).length;
  const said = `답변 작성 중: ${label}${item.crew?.line ? `, ${item.crew.line}` : ""}${queries ? `, 조회 ${queries}개` : ""}${over ? ", 평소보다 오래 걸림" : ""}`;
  if (live.textContent !== said) live.textContent = said;
}

// --- empty states -------------------------------------------------------------------------------

// The example identifies the source, and previews the full, editable request on hover or focus.
const TABLE_ASKS = [
  ["bars", "상위 5개 비교", (name) => `${name}에서 가장 큰 항목 5개를 표로 비교해 줘`],
  ["trend", "월별 추이 살펴보기", (name) => `${name}에 날짜가 있다면 월별 추이를 그래프로 보여 줘`],
  ["search", "누락된 값 찾기", (name) => `${name}에서 비어 있는 값이 많은 열과 그 비율을 알려 줘`],
  ["table", "표 구조 파악하기", (name) => `${name}의 행 수와 각 열의 의미를 알려 줘`],
];

const REPO_TABLE = /^model\.git_(?!_)/;  // model.git_commits, … (a source named "git" gives model.git__x)

function suggestions() {
  const { review, meta } = app.state;
  const found = (review?.metrics || []).filter((m) => m.file_status === "reviewed" && m.description)
    .slice(0, 3).map((m) => ({ glyph: "gauge", title: m.description, source: "검토한 지표", text: `${m.description} 알려줘` }));
  let asked = 0;
  const repo = meta.tables.some((t) => t.table_name === "model.git_commits");
  for (const table of meta.tables) {
    if (found.length >= 4) break;
    if (!table.description || REPO_TABLE.test(table.table_name) || (repo && /__git_commits(_\d+)?$/.test(table.table_name))) continue;
    const [glyph, title, prompt] = TABLE_ASKS[asked++];
    const name = table.description.replace(/^(.+?) 의 /, "$1의 ");
    found.push({ glyph, title, source: table.description.replace(/^(.+?) 의 /, "$1 / "), text: prompt(name) });
  }
  if (found.length < 4 && meta.counts?.docs > 0) {
    found.push({ glyph: "doc", title: "핵심 내용 요약하기", source: "등록한 문서", text: "문서에서 중요한 내용을 찾아 요약해줘" });
  }
  return found.length ? found : [{ glyph: "src", title: "자료 둘러보기", source: app.state.id, text: "어떤 데이터가 있는지 알려줘" }];
}

// An example is an edit, never a submission. Keep an unfinished question (and its attachments) intact.
function example({ glyph, title, source, text }, key) {
  return h("button", { type: "button", "data-key": key, "data-tip": text, "aria-description": text, onclick: () => {
    const draft = input.value;
    if (draft.trimEnd().endsWith(text)) { input.focus(); return; }
    if (draft.length + text.length + 1 > input.maxLength) { toast("입력할 수 있는 글자 수를 초과합니다."); return; }
    reuse(draft.trim() ? `${draft}\n${text}` : text);
  } }, h("span", { class: "suggest-icon" }, icon(glyph)),
  h("span", { class: "suggest-copy" }, h("strong", null, title), source && h("span", null, source)),
  icon("right", "s16"));
}

// 저장소 분석 starters (design repo-analytics 6.4): only when the repository tables are there; the ones about issues and
// pull requests only when those exist. At most four, in this order.
const REPO_ASKS = ["월별 커밋 수와 기여자 수 추이를 보여줘", "최근 3개월 동안 가장 자주 바뀐 파일 20개와 주로 바꾼 사람을 알려줘",
  "오래 방치된 브랜치를 찾아줘", "한 사람에게 변경이 몰린 폴더를 찾아줘"];

function repoSuggestions() {
  const names = new Set(app.state.meta.tables.map((t) => String(t.table_name).replace(/^model\./, "")));
  if (!names.has("git_commits")) return [];
  const issues = names.has("issues"), pulls = names.has("pulls");
  return [...REPO_ASKS,
    issues && "이슈가 닫히기까지 걸리는 시간이 어떻게 변했는지 보여줘",
    pulls && "PR이 첫 리뷰를 받기까지 걸리는 시간을 주별로 보여줘",
    (issues || pulls) && "이슈 번호가 없는 커밋 비율을 월별로 보여줘"].filter(Boolean).slice(0, 4);
}

// One group of starters under its own small heading.
const repoLabel = `suggest-repo-label-${++serial}`;
function repoGroup(texts) {
  return h("div", { class: "suggest", role: "group", "aria-labelledby": repoLabel },
    h("p", { class: "suggest-label", id: repoLabel }, "저장소 분석"),
    texts.map((text, i) => example({ glyph: "git", title: text, text }, `suggest-repo-${i}`)));
}

// What a conversation is while it loads, in the heights of what comes: the question (34), its facts (20), three lines of
// the answer (28 each) in the reading column, so that nothing moves when the turn arrives.
const threadSkeleton = () => h("div", { class: "thread-skel", "aria-busy": "true" },
  h("span", { class: "sr" }, "불러오는 중"),
  h("div", { class: "skel sk-title" }), h("div", { class: "skel sk-meta" }),
  h("div", { class: "skel sk-line" }), h("div", { class: "skel sk-line" }), h("div", { class: "skel sk-line w60" }));

// The usual suggestions as they were; with repository tables, the labelled group under them.
const withRepo = (usual, texts) => (texts.length ? h("div", { class: "suggest-groups" }, usual, repoGroup(texts)) : usual);

function paintEmpty() {
  const { project, cid, deleted, meta, status } = app.state;
  const chat = current();
  if (!project || deleted || items.childElementCount || pending) { fill(emptyBox); return; }
  if (isReal(cid) && !chat) { fill(emptyBox, threadSkeleton()); return; }
  if (!cid) { fill(emptyBox); return; }
  const syncing = project.busy === "sync";
  const goSources = () => app.go("sources");
  if (plainNow()) {  // 일반 대화 needs no data: neither the sources nor a sync hold it
    fill(emptyBox, emptyState({ glyph: "chat", title: "무엇이든 물어보세요",
      text: project.sources.length ? "파일이나 표를 분석하려면 자료 질문으로 전환하세요." : "파일이나 표를 분석하려면 자료를 추가하세요.",
      actions: project.sources.length ? btn("자료 질문으로 전환", () => chooseKind("data"),
        { kind: "quiet", glyph: "table", attrs: { "data-key": "ask-use-data" } }) : btn("자료 추가", () => { goSources(); openAdd(); },
        { kind: "quiet", glyph: "plus", attrs: { "data-key": "ask-add" } }) }));
    return;
  }
  if (!project.sources.length) {
    fill(emptyBox, emptyState({ glyph: "src", title: "먼저 자료를 추가하세요", text: "질문하려면 분석할 자료가 필요합니다.",
      extra: app.stepsGuide(),
      actions: btn("자료 추가", () => { goSources(); openAdd(); }, { kind: "primary", glyph: "plus", attrs: { "data-key": "ask-add" } }) }));
  } else if (!project.warehouse.exists && syncing) {
    const info = syncInfo();
    fill(emptyBox, emptyState({ glyph: "sync", title: "첫 동기화 중입니다", text: `${info.label} · 완료되면 읽은 자료 수와 AI 연결 상태를 확인하세요.`,
      extra: h("div", { class: "stack" }, h("progress", { max: "100", value: info.percent, "aria-label": "동기화 진행" }), itemLine(itemNode()),
        h("p", { class: "small muted" }, info.detail)),
      actions: btn("진행 상황 보기", goSources, { attrs: { "data-key": "ask-progress" } }) }));
  } else if (!project.warehouse.exists) {
    fill(emptyBox, emptyState({ glyph: "sync", title: "동기화하면 질문할 수 있어요", text: "등록한 자료를 한 번 읽어 와야 합니다.",
      extra: app.stepsGuide(),
      actions: btn("동기화", (e) => busy(e.currentTarget, async () => { goSources(); await startSync(); }),
        { kind: "primary", glyph: "sync", attrs: { "data-key": "ask-sync" } }) }));
  } else {
    if (project.sync?.error && !syncing) {
      fill(emptyBox, emptyState({ glyph: "warn", title: "동기화 결과를 확인하세요",
        text: "일부 자료가 이전 상태이거나 검색에서 빠졌을 수 있습니다.",
        actions: btn("자료 확인", goSources, { kind: "primary" }) }));
      return;
    }
    if (meta.counts?.tables === 0 && meta.counts?.docs === 0 && !syncing) {
      fill(emptyBox, emptyState({ glyph: "src", title: "검색할 자료가 없습니다",
        text: "가져온 표와 문서가 없습니다. 폴더 내용과 제외 사유를 확인하세요.",
        actions: btn("자료 확인", goSources, { kind: "primary" }) }));
      return;
    }
    const line = [app.projectName(), meta.counts && `표 ${num(meta.counts.tables)}개`, meta.counts && `문서 ${num(meta.counts.docs)}개`,
      `${app.when(project.warehouse.synced_at)} 동기화`].filter(Boolean).join(" · ");
    fill(emptyBox, emptyState({ glyph: "askdb", title: "무엇이 궁금하세요?", text: line,
      extra: status?.ai.ready && withRepo(h("div", { class: "suggest", role: "group", "aria-label": "예시 질문" },
        suggestions().map((idea, i) => example(idea, `suggest-${i}`))), repoSuggestions()) }));
  }
}

// --- composer -----------------------------------------------------------------------------------

// Why a question cannot be sent now; "" when it can.
function blocked() {
  const { project, status, chats, cid, deleted } = app.state;
  if (deleted) return "gone";
  // 일반 대화 without @ picks needs no data, so no sync either (the server answers it as a plain question).
  if (!project || !status || !cid || (!project.warehouse.exists && !(plainNow() && !picksOf().length))) return "wait";
  // A running sync builds a new file: questions read the last one meanwhile (the server swaps it in after them).
  if (!status.ai.ready) return "ai";
  return modelBar.unavailable() ? "model" : "";  // a chosen model the list no longer has: choose another (design §5.9)
}

// What exactly is missing for questions (status.ai.need), and the one button that fixes it or opens the place
// that does. A connection that passed its test elsewhere is offered first: never the bare "connection needed".
const NEEDS = {
  choose: "AI 연결을 고르지 않았습니다", credentials: "API 인증이 없습니다", not_found: "AI 프로그램을 찾지 못했습니다",
  lost: "전에 쓰던 연결을 지금 쓸 수 없습니다", login: "로그인이 풀렸습니다", consent: "데이터 전송 동의가 필요합니다",
  env: "환경 변수 사용 확인이 필요합니다", blocked: "이 PC에서는 이 연결을 쓸 수 없습니다",
  settings: "연결 설정을 고쳐야 합니다", proof_failed: "연결 확인에 실패했습니다",
};
const NEED_BUTTONS = { choose: "연결 고르기", consent: "동의하러 가기", env: "환경 변수 확인하기", test: "연결 테스트하러 가기",
  not_found: "설치·경로 확인하기", lost: "다시 찾아보기", login: "로그인 확인하기" };

function aiFix(ai) {
  const head = NEEDS[ai?.need] || "AI 연결을 확인하세요";
  const alt = ai?.alternative;
  if (alt) {
    const name = `${alt.label} · ${alt.model_label}`;
    return { head, label: `${name}(으)로 바꾸기`, key: "use-tested", note: `${name}은(는) 연결 테스트를 통과했습니다.`,
      run: async () => {
        await app.api("/api/settings/use", "POST", { backend: alt.backend, model: alt.model });
        await app.loadStatus();
        models.stale();
        app.paintShell();
        toast(`${name}을(를) 기본으로 저장했습니다`);
      } };
  }
  if (ai?.need === "proof_failed") {
    return { head, label: "그래도 사용", key: "proof-override", run: async () => {
      if (!await confirmDialog({ title: "그래도 사용", ok: "그래도 사용",
        text: "잠금(askdb의 조회 도구만 쓰기)이 확인되지 않은 연결입니다. 매 실행의 검사는 그대로 하지만, 이 확인 없이 씁니다." })) return;
      await app.api("/api/settings/override", "POST", { backend: ai.backend, on: true });
      await app.loadStatus();
      app.paintShell();
    } };
  }
  return { head, label: NEED_BUTTONS[ai?.need] || "설정 › AI 연결 열기", key: "connect", run: () => app.go("settings") };
}

function aiCallout(ai) {
  const fix = aiFix(ai);
  return callout("warn", [h("p", null, ai.reason), fix.note && h("p", { class: "small" }, fix.note)], { head: `${fix.head}.`,
    action: btn(fix.label, (e) => busy(e.currentTarget, async () => {
      try { await fix.run(); } catch (error) { app.fail(error); }
    }), { kind: "small", attrs: { "data-key": fix.key } }) });
}

// Why 보내기 does nothing now; "" when it will send. `given`: a question that does not come from the box,
// so neither an empty box nor the files in the tray hold it.
function sendWhy(given = false) {
  const reason = blocked();
  if (reason === "gone") return "이 대화는 삭제됐습니다";
  if (reason === "wait") return "자료를 읽는 중입니다";
  if (reason === "ai") return aiFix(app.state.status.ai).head;
  if (reason === "model") return "다른 모델을 고르세요";
  if (given) return "";
  return holding() || holdingShots() || (input.value.trim() ? "" : "질문을 입력하세요");
}

// The send slot: 보내기 (36×36, primary) while idle; 중지 (.ink, icon and word) while this tab answers.
function paintSend() {
  const running = !!runningItem();
  const held = working.has(app.state.cid);  // only the tab that sent waits
  const shape = `${running ? "stop" : "send"} ${held}`;
  if (shape !== sendKind) {
    sendKind = shape;
    send.className = running ? "btn ink send-stop" : "btn iconbtn primary";
    fill(send, held ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(running ? "stop" : "up"),
      running && h("span", { class: "send-label" }, held ? "중지하는 중" : "중지"));
    send.setAttribute("aria-label", running ? (held ? "중지하는 중" : "답변 중지 (Esc)") : "보내기");
    if (held) send.setAttribute("aria-busy", "true");
    else send.removeAttribute("aria-busy");
  }
  send.disabled = held;
  const why = running ? "" : sendWhy();
  if (why) {
    send.setAttribute("aria-disabled", "true");
    send.setAttribute("data-tip", why);
  } else {
    send.removeAttribute("aria-disabled");
    send.removeAttribute("data-tip");
  }
}

// "diff: …" that goes with the next question of this tab.
// In 일반 대화, also the @ picks of the next message, each with its own 빼기.
function paintChips(reason) {
  const { cid } = app.state;
  const diff = reason === "gone" ? null : peek(cid)?.diff;
  const picks = reason === "gone" || !plainNow() ? [] : picksOf();
  const key = diff || picks.length ? JSON.stringify([cid, diff?.id, diff?.title, picks, picks.map((id) => scopeName(id, true))]) : "";
  chips.hidden = !diff && !picks.length;
  if (key === chipKey) return;
  chipKey = key;
  const focused = chips.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  fill(chips, picks.map((id, i) => h("span", { class: "chip pick", title: scopeName(id, true) }, `@${scopeName(id)}`,
    btn(null, () => takePick(id), { kind: "quiet iconbtn small", glyph: "x",
      attrs: { "aria-label": `고른 자료 빼기: ${scopeName(id, true)}`, "data-key": `pick-x-${i}` } }))),
  diff && h("span", { class: "chip" }, `diff: ${diff.title}`,
    btn(null, () => {
      delete peek(cid)?.diff;
      paintChips(blocked());
      input.focus();
    }, { kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": `첨부한 diff 빼기: ${diff.title}`, "data-key": "diff-remove" } })));
  if (focused && !chips.querySelector(`[data-key="${CSS.escape(focused)}"]`)) input.focus({ preventScroll: true });
}

function paintComposer() {
  const { project, status, cid, deleted, mode } = app.state;
  const chat = current();
  composer.hidden = !project || !cid
    || (!deleted && !project.warehouse.exists && !plainNow() && !chat?.entries.length && !items.childElementCount
      && !(app.FEATURES.attach && trayOf(cid).length) && !shotsOf(cid).length);
  const reason = blocked();
  // A question held by attached files, or by the sync that reads them, is never held silently.
  const waiting = reason !== "gone" && (reason === "reading" || !!holding());
  const running = project?.busy === "sync";
  const key = [reason, JSON.stringify(reason === "ai" ? [status.ai.reason, status.ai.need, status.ai.alternative] : [status?.ai?.warning]), composerError?.message || "", reason === "model" ? chosenModel() : "",
    waiting, running, !!project?.warehouse.exists, leaving, syncwork.stateKey(), project?.warehouse.stale, project?.warehouse.synced_at,
    plainNow() && !looksUp()].join("|");
  if (key !== whyKey) {
    whyKey = key;
    fill(why,
      reason === "gone" && callout("warn", h("p", null, "이 대화는 다른 창에서 삭제됐습니다."),
        { action: btn("새 대화", () => app.newChat(), { kind: "small", attrs: { "data-key": "gone-new" } }) }),
      composerError && (composerError.code === "connection_unavailable" && composerError.refusal
        ? connections.refusalNotice(composerError, { settings: () => app.go("settings"),
          again: (once) => { composerError = null; submit(undefined, once); } })
        : callout("crit", h("p", { class: "message" }, composerError.message), { head: "질문을 보내지 못했습니다" })),
      waiting && waitNote(running, project.warehouse.exists),
      !waiting && reason !== "gone" && !(plainNow() && !looksUp()) && dataNote(project, running),
      reason === "model" && callout("warn", h("p", null, "이 모델은 지금 목록에 없습니다. 아래 모델 선택에서 다른 모델을 고르세요."),
        { head: `${chosenModel()} · 사용할 수 없음` }),
      reason === "ai" && aiCallout(status.ai),
      reason !== "ai" && status?.ai?.warning && callout("warn", h("p", { class: "small" }, status.ai.warning),
        { action: btn("설정 열기", () => app.go("settings"), { kind: "small", attrs: { "data-key": "proof-warning" } }) }));
  }
  if (waiting && waitLine) waitLine.textContent = waitingFor();
  const answering = !!runningItem();
  // Changed from outside the box: "이 diff 설명 요청" while the new tab is already in front.
  const draft = peek(cid)?.draft || "";
  if (shownCid === cid && input.value !== draft) input.value = draft;
  paintChips(reason);
  paintTray();
  paintShots();
  form.hidden = reason === "gone";
  clip.hidden = !app.FEATURES.attach;
  photo.hidden = reason === "gone";
  const plain = plainNow();
  scopeButton.hidden = !paintScope() || plain;  // 일반 대화 has no scope: @자료 picks for one message instead
  kindButton.hidden = !paintKind();
  modeButton.hidden = !paintMode();
  formats.paint(app, formatButton);
  onceButton.hidden = !connections.multi() || answering || reason === "gone";
  visualButton.hidden = !paintVisuals() || (plain && !looksUp());  // no chart note goes with a talk without data
  paintPlain(reason);
  composer.classList.toggle("plain-chat", plain);  // the 딥리서치 switch searches the data: not offered here
  composer.classList.toggle("plain-talk", plain && !looksUp());  // a talk has no tool: no external tool to pick
  // Only this view's own placeholder is put back: the 딥리서치 switch has words of its own.
  if (plain) input.placeholder = "무엇이든 물어보세요";
  else if (input.placeholder === "무엇이든 물어보세요") input.placeholder = "데이터에 대해 물어보세요";
  if (!answering && escArmed) disarmEsc();
  input.disabled = !answering && (reason === "ai" || (!!project && !project.warehouse.exists && !plain));
  const held = holding();
  hint.textContent = reason === "gone" ? "" : held ? held
    : reason === "reading" ? "첨부 파일을 읽는 중입니다"
    : answering ? "이 대화는 답변 중입니다. 다른 대화에서는 바로 질문할 수 있습니다." : "";
  noteEstimate = hint.textContent || reason === "gone" ? "" : expected();
  hint.hidden = !hint.textContent;
  paintNote(reason);
  paintUsage(reason === "gone" ? null : chat?.context);
  paintSend();
  modelBar.paint(reason !== "gone");
  grow();
}

// The note line (12/16 --ink3), one line: the estimate and where the question goes; for two seconds after a first
// Esc, the hint that a second one stops the answer (a polite live region, design §5.9). The whole sentences
// (where the data goes, the connection's settings, Enter and Shift+Enter) open from the info button at its end.
const noteFull = () => {
  const { status, mode } = app.state;
  return `${status?.ai.destination || ""}${mode === "app" ? "" : " Enter로 보내고 Shift+Enter로 줄을 바꿉니다."}`.trim();
};

function openNoteInfo() {
  openPopover(noteInfo, { title: "전송 방식", status: { kind: "info", text: noteFull(), action: false }, foot: "", placement: "top" });
}

function paintNote(reason = blocked()) {
  const { status } = app.state;
  const dest = reason !== "gone" && !!status?.ai.destination;
  // 일반 대화 that looks nothing up sends the talk only; with the switch on or @ picks, the data note applies.
  const sent = plainNow() && !looksUp() ? NOTE_PLAIN : NOTE_SHORT;
  noteText.textContent = escArmed ? ESC_HINT : reason === "gone" ? "" : [noteEstimate, dest && sent].filter(Boolean).join(" · ");
  noteText.title = noteText.textContent;  // a narrow window ellipsises the line; the tooltip has all of it
  noteInfo.hidden = !dest;
  note.hidden = !noteText.textContent && !dest;
  note.classList.toggle("armed", !!escArmed);
}

// --- the context gauge (show_chat `context`) under the composer -------------------------------------------------
// "이 대화 약 3.4만토큰(추정) / 한도 20만토큰 (17%) · 연결이 알려준 값", a bar coloured by step with the same words for
// screen readers, 자세히 for the parts, and for a very long conversation the two ways to make it shorter.
const STEP_WORDS = { ok: "여유", warn: "주의", high: "거의 가득" };
const PARTS = [["system", "지시문"], ["tools", "도구 (추정)"], ["history", "이전 대화"], ["attachments", "첨부"], ["reserve", "답 자리"]];
const SLOW = "이 대화는 길어서 답이 느려질 수 있습니다";
let gauge = null;  // its parts
let shrink = { cid: null, busy: null, error: "" };  // 새 대화로 이어가기 / 요약하기 of one conversation

function gaugeBox() {
  const text = h("span", { class: "cu-text" });
  const short = h("span", { class: "cu-short", "aria-hidden": "true" });
  const bar = h("progress", { class: "cu-bar", max: "100", value: "0" });
  const parts = h("ul", { class: "cu-parts" });
  const method = h("p", { class: "cu-method" });
  const noteLine = h("p", { class: "cu-note" });
  const more = h("details", { class: "cu-more", "data-key": "gauge-more" }, summary("자세히", { "data-key": "gauge-more-toggle" }),
    parts, method, noteLine);
  const again = btn("새 대화로 이어가기", () => shorten("continue"), { kind: "small", attrs: { "data-key": "gauge-continue" } });
  const compact = btn("요약하기", () => shorten("compact"), { kind: "quiet small", attrs: { "data-key": "gauge-compact" } });
  const busyLine = h("p", { class: "cu-busy", role: "status" });
  const error = h("p", { class: "error cu-error", role: "alert" });
  const slow = h("div", { class: "cu-slow" }, h("p", { class: "cu-slow-text" }, icon("warn", "s14"), h("span", null, SLOW)),
    h("div", { class: "row" }, again, compact), busyLine, error);
  gauge = { text, short, bar, parts, method, noteLine, more, again, compact, busyLine, error, slow };
  return h("div", { class: "composer-usage", hidden: true }, h("p", { class: "cu-line" }, text, short, bar), more, slow);
}

async function shorten(kind) {
  const cid = app.state.cid;
  if (!current() || shrink.busy) return;
  shrink = { cid, busy: kind, error: "" };
  paintUsage(current()?.context);
  try {
    const path = kind === "continue" ? "/continue" : "/compact";
    const done = await app.mutateChats(() => app.api(`${url(cid)}${path}`, "POST", {}));
    shrink = { cid, busy: null, error: "" };
    if (kind === "continue" && done?.node?.id) app.openChat(done.node.id);
    else if (app.state.cid === cid) await app.loadChat();
  } catch (error) {
    shrink = { cid, busy: null, error: error?.message || "요청을 처리하지 못했습니다." };
  }
  if (app.state.cid === cid) paintUsage(current()?.context);
}

function paintUsage(context) {
  const g = gauge;
  const tokens = Number(context?.tokens) || 0, chars = Number(context?.chars) || 0;
  const shown = tokens > 0 || chars > 0;
  usage.hidden = !shown;
  if (!shown) return;
  const measured = context.basis === "measured";
  const used = tokens > 0 ? `${measured ? "" : "약 "}${koreanCount(tokens)}토큰(${measured ? "측정" : "추정"})` : `약 ${koreanCount(chars)}자`;
  const known = context.window > 0;
  const percent = Number.isFinite(context.percent) ? context.percent : null;
  const step = ["ok", "warn", "high"].includes(context.step) ? context.step : null;
  const line = [`이 대화 ${used}${known ? ` / 한도 ${koreanCount(context.window)}토큰${percent !== null ? ` (${num(percent)}%)` : ""}` : ""}`,
    known ? context.source_label : "한도 알 수 없음",
    context.compacting && "곧 앞부분을 요약합니다"].filter(Boolean).join(" · ");
  if (g.text.textContent !== line) g.text.textContent = line;
  g.text.title = [line, context.note].filter(Boolean).join("\n");
  const brief = [used, known && percent !== null && `${num(percent)}%`, context.compacting && "곧 앞부분을 요약합니다"].filter(Boolean).join(" · ");
  if (g.short.textContent !== brief) g.short.textContent = brief;
  g.short.title = g.text.title;
  g.bar.hidden = !known || percent === null;
  g.bar.value = Math.max(0, Math.min(100, percent ?? 0));
  for (const name of ["ok", "warn", "high"]) g.bar.classList.toggle(`cu-${name}`, step === name);
  g.bar.setAttribute("aria-label", percent === null ? "한도 사용량" : `한도의 ${percent}% 사용${step ? ` · ${STEP_WORDS[step]}` : ""}`);
  const breakdown = context.breakdown || {};
  fill(g.parts, PARTS.filter(([key]) => typeof breakdown[key] === "number")
    .map(([key, label]) => h("li", null, h("span", null, label), h("span", { class: "cu-n" }, `${koreanCount(breakdown[key])}토큰`))));
  g.method.textContent = context.method || "";
  g.method.hidden = !context.method;
  g.noteLine.textContent = context.note || "";
  g.noteLine.hidden = !context.note;
  g.more.hidden = !g.parts.childElementCount && !context.method && !context.note;
  const mine = shrink.cid === app.state.cid;
  const busyNow = mine && !!shrink.busy;
  g.slow.hidden = !context.slow && !(mine && (shrink.busy || shrink.error));
  g.again.disabled = g.compact.disabled = busyNow || !!runningItem();
  g.busyLine.textContent = busyNow ? "요약하는 중…" : "";
  g.busyLine.hidden = !busyNow;
  g.error.textContent = mine ? shrink.error : "";
  g.error.hidden = !g.error.textContent;
}

function disarmEsc() {
  clearTimeout(escArmed);
  escArmed = null;
  paintNote();
}

// A conversation not yet made has no estimate of its own: the last one seen for this model is used.
function expected() {
  const { cid, status } = app.state;
  const chat = current();
  if (!status?.ai.ready) return "";
  const line = (estimate) => estimate?.n ? `예상 답변 시간: ${estimateText(estimate)}` : "";
  if (chat) return line(chat.estimate);
  return cid === "new" && estimates.has(modelName()) ? line(estimates.get(modelName())) : "";
}

// --- attachments (design §10) --------------------------------------------------------------------

const trayOf = (cid) => peek(cid)?.tray || [];
const everyItem = () => [...app.state.tabs.values()].flatMap((tab) => tab.tray);
const canAttach = () => app.FEATURES.attach && !!app.state.project && !!app.state.cid && !app.state.deleted;

// Why a question must wait for the tray of this tab; "" when it need not.
function holding() {
  if (!app.FEATURES.attach) return "";
  return trayOf(app.state.cid).some((item) => UNREAD.includes(item.state)) ? READING : "";
}

// One quiet line over the box while the data is not the newest: questions are answered all the same, from the
// last sync, and the line says from when.
function dataNote(project, running) {
  const warehouse = project?.warehouse;
  if (!warehouse?.exists) return null;
  // The sync's own words (the banner of the data views): syncing, swapping, and the new data once it is in.
  const banner = syncwork.banner("ask", () => app.loadMeta());
  if (banner) return banner;
  if (!(running || warehouse.stale)) return null;
  const at = app.when(warehouse.synced_at);
  const text = running ? `동기화 중 · 질문은 ${at} 동기화 데이터로 답합니다. 끝나면 새 데이터로 바뀝니다.`
    : `마지막 동기화 ${at} 기준입니다 · 바뀐 내용은 아직 반영되지 않았습니다.`;
  return h("p", { class: "small muted datanote", "data-key": "data-note" }, text, " ",
    running ? btn("진행 보기", () => app.go("sources"), { kind: "quiet small" })
      : btn("지금 동기화", (e) => busy(e.currentTarget, async () => { app.go("sources"); await startSync(); }),
        { kind: "quiet small", attrs: { "data-key": "note-sync" } }));
}

// What the held question waits for, in words that change as it goes.
function waitingFor() {
  const { project } = app.state;
  const states = trayOf(app.state.cid).map((i) => i.state);
  if (states.includes("uploading")) return "첨부 파일을 올리는 중입니다.";
  if (project?.busy === "sync") {
    if (project.sync.swapping) return "진행 중인 작업이 이전 자료를 다 읽으면 새 자료를 반영합니다.";
    const info = syncInfo();
    return [info.label, info.detail, project.sync.item, project.sync.current?.step].filter(Boolean).join(" · ");
  }
  return "첨부 파일 읽기를 기다립니다.";
}

function waitNote(running, built) {
  waitLine = h("p", { class: "message" }, waitingFor());
  const actions = h("div", { class: "row" },
    built && btn("읽는 파일 빼고 보내기", (e) => busy(e.currentTarget, sendWithout),
      { kind: "small", attrs: { "data-key": "att-without" } }),
    running && btn("진행 상황 보기", () => app.go("sources"), { kind: "quiet small" }));
  return callout("info", [waitLine, !built && h("p", null, "첫 동기화가 끝나야 질문할 수 있습니다.")],
    { head: "질문이 기다리는 중입니다", action: actions });
}

// Each deadline runs independently of polling. A dead connection or a sync that never
// reports completion must not keep this tab's question waiting.
function finishAttachment(item, state, notes = []) {
  unread.active.delete(item);
  clearTimeout(item.deadline);
  item.abort?.abort();
  Object.assign(item, { state, notes, abort: null, deadline: null });
}

function stopIfUnused() {
  if (everyItem().some((item) => item.state === "reading")) return;
  clearTimeout(unread.timer);
  unread.timer = null;
  unread.poll?.abort();
  const id = unread.sync;
  unread.sync = null;
  if (id) attachmentRequest(`${app.base()}/sync/cancel`, "POST", { sync_id: id }).catch(() => {});
}

function cancelAttachment(item, reason = "첨부를 취소했습니다.") {
  finishAttachment(item, "stalled", [reason]);
  stopIfUnused();
  repaint();
}

// Only the current tray changes. Never cancel a sync that someone else started.
async function sendWithout() {
  if (!input.value.trim()) { toast("질문을 입력하세요"); input.focus(); return; }
  const tab = peek(app.state.cid);
  if (!tab || leaving) return;
  leaving = true;
  try {
    const left = tab.tray.filter((i) => UNREAD.includes(i.state));
    for (const item of left) finishAttachment(item, "stalled");
    tab.tray = tab.tray.filter((i) => !left.includes(i));
    stopIfUnused();
    paintComposer();
    await submit();
  } finally {
    leaving = false;
    repaint();
  }
}

function repaint() {
  if (app.state.view === "ask" && !root.hidden) paintComposer();
}

function refusal(file) {
  const name = file.name || "";
  if (!file.size) return "빈 파일(0바이트)은 읽을 수 없습니다.";
  if (/\.zip$/i.test(name)) return "zip 은 자료 추가에서 올리세요";
  const dot = name.lastIndexOf(".");
  if (dot > 0 && !EXTENSIONS.includes(name.slice(dot + 1).toLowerCase())) return "지원하지 않는 형식";
  return file.size > MAX_BYTES ? "파일이 너무 큽니다" : "";
}

function attach(found) {
  if (!canAttach() || !found.length) return;
  const tab = app.tabs.cache(app.state.cid);
  for (const file of found) {
    if (tab.tray.filter((i) => i.state !== "refused").length >= MAX_ATTACHED) {
      toast(`첨부는 ${MAX_ATTACHED}개까지입니다.`);
      break;
    }
    const reason = refusal(file);
    const item = { key: ++serial, name: file.name || "파일", path: null, state: reason ? "refused" : "uploading",
      notes: reason ? [reason] : [] };
    tab.tray = [...tab.tray, item];
    if (!reason) {
      item.file = file;
      enqueue(tab, item);
    }
  }
  repaint();
}

function enqueue(tab, item) {
  const base = app.base(), turn = app.state.turn, controller = new AbortController();
  unread.active.add(item);
  Object.assign(item, { state: "uploading", notes: [], abort: controller });
  item.deadline = setTimeout(() => cancelAttachment(item, "2분 안에 올리지 못했습니다. 연결을 확인한 뒤 다시 시도하세요."), 120000);
  const active = () => turn === app.state.turn && tab.tray.includes(item) && !controller.signal.aborted;
  queue = queue.then(async () => {
    while (active()) {
      try {
        const data = await upload.attach(base, item.file, controller.signal);
        if (!active()) return;
        const stored = data.stored?.[0];
        if (!stored) {
          finishAttachment(item, "refused", [data.refused?.[0]?.reason || "올리지 못했습니다"]);
          delete item.file;
          return;
        }
        for (const other of tab.tray) {
          if (other !== item && other.path === stored.path) finishAttachment(other, "refused");
        }
        tab.tray = tab.tray.filter((other) => other === item || other.path !== stored.path);
        Object.assign(item, { path: stored.path, name: stored.path, replaced: !!stored.replaced });
        delete item.file;
        readAgain(item);
        return;
      } catch (error) {
        if (!active()) return;
        if (error.code !== "busy") {
          finishAttachment(item, "stalled", [error.message]);
          if (error.status === 401) app.loadStatus().catch(() => {});
          return;
        }
        await new Promise((done) => setTimeout(done, 3000));
      }
    }
  }).catch(app.fail).finally(() => { repaint(); watch(); });
}

function readAgain(item) {
  if (!item.path) {
    enqueue(peek(app.state.cid), item);
    repaint();
    return;
  }
  const retry = item.state === "failed" || item.retry;
  finishAttachment(item, "reading");
  unread.active.add(item);
  Object.assign(item, { retry, rounds: 0, mark: null, started: Date.now() });
  item.deadline = setTimeout(() => cancelAttachment(item, "5분 동안 읽기 진행을 확인하지 못했습니다. 다시 읽거나 파일을 나눠 주세요."), 300000);
  unread.after = 0;
  repaint();
  watch();
}

// Cancel both fetch and response-body reads. The timer also releases a stalled transport.
async function attachmentRequest(url, method = "GET", body, controller = new AbortController()) {
  const { signal } = controller;
  let stop;
  const aborted = new Promise((_, reject) => {
    stop = () => reject(new Error("서버 응답이 늦습니다."));
    signal.addEventListener("abort", stop, { once: true });
  });
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    return await Promise.race([app.api(url, method, body, { signal }), aborted]);
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", stop);
  }
}

function watch() {
  if (unread.timer || unread.poll || !everyItem().some((item) => item.state === "reading")) return;
  const batch = unread;
  batch.timer = setTimeout(async () => {
    batch.timer = null;
    const controller = new AbortController();
    batch.poll = controller;
    try {
      await settle(batch, controller);
    } catch (error) {
      if (batch !== unread) return;
      if (error.status === 404) stall("첨부 자료가 지워졌습니다");
      else if (!controller.signal.aborted) batch.after = Date.now() + 5000;
    } finally {
      batch.poll = null;
      if (batch === unread) { repaint(); watch(); }
    }
  }, 1000);
}

function stall(reason) {
  for (const item of everyItem()) {
    if (item.state === "reading") finishAttachment(item, "stalled", [reason]);
  }
  stopIfUnused();
}

async function settle(batch, controller) {
  const { project } = app.state, base = app.base();
  const stale = () => batch !== unread || controller.signal.aborted;
  const reading = everyItem().filter((i) => i.state === "reading");
  if (!reading.length || !project || Date.now() < batch.after) return;
  if (project.busy === "sync" && !project.sync.auto) {
    // Count new work, never repeated heartbeats. A large file can make progress for up to 15 minutes.
    const step = project.sync.current;
    // The sync has finished parsing and is waiting for readers of the old warehouse.
    // Keep the absolute deadline, without treating this wait as a stalled parser.
    const swapping = project.sync.swapping && batch.sync && batch.sync === project.sync.sync_id;
    if (swapping || (step?.source === upload.ATTACHMENTS && step.step)) {
      const mark = swapping ? "swap:" + batch.sync : [step.path, step.step].join("|");
      for (const item of reading) {
        if (item.mark === mark || (swapping && !item.rounds)) continue;
        item.mark = mark;
        clearTimeout(item.deadline);
        const remaining = Math.max(0, item.started + 900000 - Date.now());
        item.deadline = setTimeout(() => cancelAttachment(item, swapping
          ? "새 자료 반영이 늦어지고 있습니다. 진행 중인 작업이 끝나면 다시 읽어 주세요."
          : "첨부 읽기 제한 시간을 넘겼습니다. 파일을 나눠서 다시 시도하세요."), swapping ? remaining : Math.min(300000, remaining));
      }
    }
    return;
  }
  if (everyItem().some((i) => i.state === "uploading")) return;
  const data = await attachmentRequest(`${base}/sources/${upload.ATTACHMENTS}/files`, "GET", undefined, controller);
  if (stale()) return;
  const listed = new Map(data.files.map((file) => [file.path, file]));
  const pending = [];
  for (const item of reading) {
    if (item.state !== "reading") continue;
    const file = listed.get(item.path);
    if (!file) finishAttachment(item, "refused", ["자료에서 지워진 파일입니다"]);
    else if (file.state === "pending" || (file.state === "failed" && item.retry)) pending.push(item);
    else if (!["ready", "failed"].includes(file.state)) finishAttachment(item, "stalled", ["읽기 상태를 확인하지 못했습니다."]);
    else {
      const notes = [...(file.notes || [])];
      if (file.state === "failed" && !notes.length) notes.push("읽을 수 있는 내용이 없습니다.");
      if (item.replaced) notes.push("같은 이름의 파일을 덮어썼습니다");
      finishAttachment(item, file.state, notes);
      Object.assign(item, { document: file.document, tables: file.tables?.length || 0 });
    }
  }
  const last = batch.sync;
  batch.sync = null;
  if (!pending.length) return;
  if (last && last === project.sync.sync_id && (project.sync.error || project.sync.cancelled)) {
    return stall(project.sync.error ? "동기화하지 못했습니다. 자료에서 오류를 확인하세요." : "동기화를 중지했습니다.");
  }
  // Other conversations may keep using the old warehouse. The server gates its replacement.
  if (pending.some((item) => item.rounds >= 3)) return stall("읽기를 완료하지 못했습니다. 자료에서 오류를 확인하세요.");
  const retry = pending.filter((item) => item.retry);
  try {
    // A failed parse is cached. Reopen only those paths, then rebuild the attachment source.
    for (const item of retry) {
      await attachmentRequest(`${base}/skipped/retry`, "POST", { source: upload.ATTACHMENTS, path: item.path }, controller);
      if (stale()) return;
    }
    const mode = retry.length ? { sources: [upload.ATTACHMENTS], pull: false } : { quick: true };
    // Let the start reply deliver its id even if the last file was cancelled while starting.
    const run = await attachmentRequest(`${base}/sync`, "POST", { ...mode, attachment: true });
    if (stale()) {
      if (run.sync_id && batch === unread) {
        attachmentRequest(`${base}/sync/cancel`, "POST", { sync_id: run.sync_id }).catch(() => {});
      }
      return;
    }
    batch.sync = run.sync_id;
    for (const item of pending) {
      if (item.state !== "reading") continue;
      item.retry = false;
      item.rounds += 1;
    }
  } catch (error) {
    if (stale()) return;
    if (error.code !== "busy") return stall(error.message);
    batch.after = Date.now() + 5000;
    return;
  }
  app.state.justSynced = false;
  app.loadProject().then(() => {
    if (batch === unread) { app.render(); app.schedule(); }
  }).catch(() => {});
  batch.after = Date.now() + 2000;
}

function takeOut(item) {
  const tab = peek(app.state.cid);
  if (!tab) return;
  finishAttachment(item, "refused");
  tab.tray = tab.tray.filter((other) => other !== item);
  stopIfUnused();
  paintComposer();
  input.focus();
}

function chipState(item) {
  if (item.state !== "ready") return WORDS[item.state];
  const what = [item.document && "문서", item.tables && `표 ${num(item.tables)}개`].filter(Boolean);
  return [WORDS.ready, ...what].join(" · ");
}

function trayChip(item) {
  const moving = item.state === "uploading" || item.state === "reading";
  const tone = item.state === "ready" ? "good" : moving ? "" : "crit";
  return h("span", { class: `chip ${tone}`.trim(), title: item.name },
    moving && h("span", { class: "spin", "aria-hidden": "true" }),
    h("span", { translate: "no" }, short(item.name)), h("span", null, `· ${chipState(item)}`),
    moving && btn("취소", () => cancelAttachment(item), { kind: "quiet small", attrs: {
      "aria-label": `${item.name} 첨부 취소`, "data-key": `att-cancel-${item.key}` } }),
    (item.state === "stalled" || item.state === "failed") && btn(item.path ? "다시 읽기" : "다시 올리기", () => readAgain(item), { kind: "quiet small", attrs: { "data-key": `att-again-${item.key}` } }),
    btn(null, () => takeOut(item), { kind: "quiet iconbtn small", glyph: "x",
      attrs: { "aria-label": `첨부에서 빼기: ${item.name}`, title: "첨부에서 빼기", "data-key": `att-x-${item.key}` } }));
}

// The attached files of this tab. Drawn again only when something in it changed, to keep the focus.
function paintTray() {
  const list = canAttach() ? trayOf(app.state.cid) : [];
  const key = JSON.stringify([app.state.cid, noticed,
    list.map((i) => [i.key, i.state, i.name, i.notes[0], i.document, i.tables])]);
  tray.hidden = !list.length;
  if (key === trayKey) return;
  trayKey = key;
  const focused = tray.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  const noted = list.filter((item) => item.notes[0]);
  fill(tray, list.length > 0 && [
    h("div", { class: "row" }, list.map(trayChip)),
    noted.length > 0 && h("div", { role: "status" },
      noted.map((item) => h("p", { class: "help" }, `${short(item.name)}: ${item.notes[0]}`))),
    !noticed && h("div", { class: "row" }, h("p", { class: "help grow" }, NOTICE),
      btn(null, () => { noticed = true; paintTray(); input.focus(); }, { kind: "quiet iconbtn small", glyph: "x",
        attrs: { "aria-label": "안내 닫기", "data-key": "att-notice" } })),
  ]);
  if (focused) (tray.querySelector(`[data-key="${CSS.escape(focused)}"]`) || input).focus({ preventScroll: true });
}

// --- pictures to show the AI (docs/design-chat-images.md) -----------------------------------------

const shotsOf = (cid) => peek(cid)?.shots || [];
const canPaste = () => !!app.state.project && !!app.state.cid && !app.state.deleted && !composer.hidden;

// Screenshots and picture files go to the tray of pictures; any other file is project data, as before.
function takeFiles(found) {
  attachPictures(found.filter(pictures.isPicture));
  attach(found.filter((file) => !pictures.isPicture(file)));
}

function paste(e) {
  if (app.front?.() === false) return;  // another group's view is in front
  if (app.state.view !== "ask" || root.hidden || e.defaultPrevented || document.querySelector("dialog[open]")) return;
  const inBox = e.target === input;
  if (!inBox && e.target instanceof Element && e.target.closest("input, textarea, select, [contenteditable]")) return;
  if (!canPaste()) return;
  const found = pictures.pasted(e.clipboardData);
  if (found.files) {
    if (!found.files.some(pictures.isPicture) && !canAttach()) return;
    e.preventDefault();
    takeFiles(found.files);
  } else if (found.table || (found.text && !inBox)) {
    e.preventDefault();
    if (input.disabled) return;
    if (!pictures.insert(input, found.table || found.text, !!found.table)) {
      toast("표가 너무 깁니다. 질문은 4,000자까지입니다. 필요한 부분만 복사하거나 파일로 첨부하세요.");
    }
    input.focus();
  }
}

function attachPictures(found) {
  if (!canPaste() || !found.length) return;
  const tab = app.tabs.cache(app.state.cid);
  let left = 0;
  for (const file of found) {
    const list = (tab.shots || []).filter((i) => i.state !== "refused");
    if (list.length >= pictures.MAX_PICTURES) { left += 1; continue; }
    const item = { key: ++serial, state: "reading", url: null };
    tab.shots = [...list, item];
    shotQueue = shotQueue.then(() => readShot(tab, item, file));
  }
  if (left) toast(`사진은 질문 하나에 ${pictures.MAX_PICTURES}장까지입니다. ${left}장은 붙이지 않았습니다.`);
  shotQueue = shotQueue.then(() => fitShots(tab));
  shotMoved = "";
  repaint();
}

async function readShot(tab, item, file) {
  if (!tab.shots?.includes(item)) return;  // taken out while it waited
  try {
    Object.assign(item, await pictures.prepare(file), { state: "ready" });
  } catch {
    Object.assign(item, { state: "refused", note: "읽지 못한 사진입니다. PNG, JPEG, WebP 만 보낼 수 있습니다." });
  }
  repaint();
}

// Shrinks the pictures of a tab until they fit one question together. What still does not fit is said, not dropped.
async function fitShots(tab) {
  const ready = (tab.shots || []).filter((i) => i.state === "ready");
  if (pictures.size(ready) <= pictures.MAX_QUESTION_BYTES) return;
  try {
    await pictures.fit(ready, (n, of) => { tab.shrinking = `사진 줄이는 중 ${n}/${of}`; repaint(); });
  } catch (error) {
    app.fail(error);
  } finally {
    delete tab.shrinking;
    repaint();
  }
}

// The model a question of this tab would go to, as far as the screen knows: what support is asked for.
function supportKey() {
  const { project, status, cid } = app.state;
  return JSON.stringify([project?.name, cid, choiceOf().model, status?.ai.backend, status?.ai.model, status?.ai.label]);
}

function askSupport() {
  const key = supportKey();
  if (support.key === key) return;
  support = { key, value: null };
  const { cid } = app.state, model = choiceOf().model;
  const query = new URLSearchParams({ ...(isReal(cid) ? { chat: cid } : {}), ...(model ? { model } : {}) });
  app.api(`${app.base()}/image-support?${query}`).then(
    (value) => { if (support.key === key) { support.value = value; repaint(); } },
    (error) => { if (support.key === key) { support.value = { ok: false, reason: error.message }; repaint(); } });
}

// Why a question with pictures must wait; "" without pictures or when they can go.
function holdingShots() {
  const list = shotsOf(app.state.cid).filter((i) => i.state !== "refused");
  if (!list.length) return "";
  if (list.some((i) => i.state === "reading")) return "사진을 읽는 중입니다";
  if (peek(app.state.cid)?.shrinking) return "사진을 줄이는 중입니다";
  if (pictures.size(list) > pictures.MAX_QUESTION_BYTES) return pictures.OVER;
  if (support.key !== supportKey() || !support.value) return "사진을 보낼 수 있는지 확인하는 중입니다";
  return support.value.ok ? "" : "이 연결에는 사진을 보낼 수 없습니다. 사진을 빼거나 위의 안내를 확인하세요.";
}

async function markModel(on) {
  try {
    await app.api("/api/settings/image-model", "POST", { model: support.value.model, on });
  } catch (error) {
    app.fail(error);
  }
  support = { key: null, value: null };
  repaint();
}

function paintShots() {
  const list = app.state.deleted ? [] : shotsOf(app.state.cid);
  if (list.length) askSupport();
  const value = support.key === supportKey() ? support.value : null;
  // The line is set on its own: the thumbnails are not drawn again for each step of the progress.
  const kept = list.filter((i) => i.state !== "refused");
  const reading = kept.filter((i) => i.state === "reading").length;
  const busy = peek(app.state.cid)?.shrinking
    || (reading ? `사진 줄이는 중 ${kept.length - reading + 1}/${kept.length}` : "");
  const line = busy || (list.length ? shotMoved : "");
  if (shotLine.textContent !== line) shotLine.textContent = line;
  shotLine.hidden = !line;
  const key = JSON.stringify([app.state.cid, list.map((i) => [i.key, i.state, i.bytes]), !!busy, value]);
  shots.hidden = !list.length;
  if (key === shotKey) return;
  shotKey = key;
  const focused = shots.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
  fill(shots, list.length > 0 && pictures.tray(list, value, {
    remove: (item) => {
      const tab = peek(app.state.cid);
      if (tab) tab.shots = shotsOf(app.state.cid).filter((other) => other !== item);
      paintComposer();
      input.focus();
    },
    move: (item, to) => {
      const tab = peek(app.state.cid);
      const next = [...shotsOf(app.state.cid)];
      const at = next.indexOf(item);
      if (!tab || at < 0 || to < 0 || to >= next.length || to === at) return;
      next.splice(at, 1);
      next.splice(to, 0, item);
      tab.shots = next;
      shotMoved = `사진을 ${to + 1}번째로 옮겼습니다`;
      paintComposer();
    },
    mark: markModel,
    busy: !!busy,
  }), shotLine);
  if (focused) (shots.querySelector(`[data-key="${CSS.escape(focused)}"]`) || input).focus({ preventScroll: true });
}

// 다시 첨부, 다시 질문: the stored pictures of an earlier question back into the tray.
async function reattach(cid, images) {
  const tab = app.tabs.cache(app.state.cid);
  try {
    const found = [];
    for (const image of images) {
      const response = await fetch(pictureUrl(cid, image.name));
      if (!response.ok) throw new Error("저장한 사진을 읽지 못했습니다.");
      const blob = await response.blob();
      const data = await pictures.dataUrl(blob);
      found.push({ key: ++serial, state: "ready", url: data, data: data.slice(data.indexOf(",") + 1),
        width: image.width, height: image.height, bytes: blob.size, source: blob });
    }
    // Added to what is there: a picture just pasted is not thrown away, and the same one is not put in twice.
    const kept = (tab.shots || []).filter((i) => i.state !== "refused");
    const fresh = found.filter((one) => !kept.some((other) => other.data === one.data));
    if (kept.length + fresh.length > pictures.MAX_PICTURES) toast(`사진은 질문 하나에 ${pictures.MAX_PICTURES}장까지입니다.`);
    tab.shots = [...kept, ...fresh].slice(0, pictures.MAX_PICTURES);
    shotQueue = shotQueue.then(() => fitShots(tab));
    repaint();
    input.focus();
  } catch (error) {
    app.fail(error);
  }
}

const pictureUrl = (cid, name) => `${url(cid)}/images/${name}`;

// Files dragged over the 질문 view: an overlay says what a drop does.
function dropTarget() {
  dropHead = h("p", { class: "attach-drop-head" });
  dropSub = h("p", { class: "attach-drop-sub" });
  drop = h("div", { class: "attach-drop", hidden: true, "aria-hidden": "true" },
    h("div", { class: "attach-drop-note" }, icon("clip", "s24"), dropHead, dropSub));
  root.classList.add("attach-host");
  root.append(drop);
  // On the question box a picture is shown to the AI; anywhere else a file becomes project data.
  const onBox = (e) => composer.contains(e.target);
  const dragged = (e) => !!e.dataTransfer?.types.includes("Files") && (canAttach() || (onBox(e) && canPaste()));
  const over = (e) => {
    if (!dragged(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    dropHead.textContent = onBox(e) ? "여기에 놓아 질문에 붙이기" : "여기에 놓아 첨부";
    dropSub.textContent = onBox(e) ? "PNG·JPEG·WebP 사진은 AI에게 보여 줍니다. 다른 파일은 자료로 저장됩니다"
      : "이 프로젝트의 자료로 저장되어 다음 질문에도 쓰입니다";
    drop.hidden = false;
  };
  root.addEventListener("dragenter", over);
  root.addEventListener("dragover", over);
  root.addEventListener("dragleave", (e) => { if (!root.contains(e.relatedTarget)) drop.hidden = true; });
  root.addEventListener("drop", (e) => {
    drop.hidden = true;
    if (!dragged(e)) return;
    e.preventDefault();
    // Entries and files are taken inside the event: the transfer is empty afterwards.
    const entries = [...(e.dataTransfer.items || [])].filter((i) => i.kind === "file");
    const folder = (item) => !!item.webkitGetAsEntry?.()?.isDirectory;
    const found = entries.length ? entries.filter((i) => !folder(i)).map((i) => i.getAsFile()).filter(Boolean)
      : [...e.dataTransfer.files];
    if (entries.some(folder)) toast("폴더는 자료 추가에서 등록하세요");
    if (onBox(e)) takeFiles(found);
    else attach(found);
  });
}

// `given`: a question of its own (a 이어서 물어보기 chip): what is typed, the diff and the tray stay.
async function submit(given, once = null) {
  if (given === undefined && !once && deep.on() && !plainNow()) {  // research.js: the switch is on
    if (input.value.trim()) stick();  // the card of the investigation is followed as an answer is
    return deep.start();
  }
  const own = given === undefined;
  const question = (own ? input.value : given).trim();
  const { state } = app;
  const project = state.id, from = state.cid;
  if (!question || working.has(from) || blocked() || runningItem() || (own && (holding() || holdingShots()))) return;
  const tab = app.tabs.cache(from);  // the same object stays with the tab when it gets its id
  const attached = own ? tab.diff : undefined;
  const carried = own && app.FEATURES.attach ? tab.tray.filter((i) => i.state === "ready" || i.state === "failed") : [];
  const paths = [...new Set(carried.map((i) => i.path))];
  const shown = own ? (tab.shots || []).filter((i) => i.state === "ready") : [];
  // 중요 키워드 색 강조: off | model | auto; with off the model is not asked to mark words at all.
  const body = { question, keywords: app.keywords().mode };
  if (tab.mindmap) { body.mindmap = tab.mindmap; delete tab.mindmap; }  // 이 주제로 질문하기: for this one question
  const kind = kindOf();  // of the conversation as it is shown: a new one is made in it
  const picks = kind === "plain" ? (tab.picks || []) : [];  // @ picks: this message only, 일반 대화 only
  if (picks.length) body.picks = picks;
  if (shown.length) body.images = shown.map((i) => i.data);
  if (attached) body.diff = attached.id;
  if (paths.length) body.attachments = paths;
  if (from === "new" && tab.mode) body.mode = tab.mode;  // chosen before the conversation existed
  const delegated = kind !== "plain" && (tab.autoOnce === true || tab.autoChat === true || autoChats.get(from) === true);
  if (delegated) body.autopilot = true;  // 알아서 다하기: this question, or the whole conversation
  if (once) Object.assign(body, once);  // 이 질문만 다른 연결로: {connection, model}, for this one question
  Object.assign(body, extButton.body(from));  // ext_tools, skills picked for this chat (extensions.js)
  let cid = from, failed = null, accepted = null;
  working.add(from);
  composerError = null;
  paintSend();
  stick();  // whoever asks is taken to the last line, and follows the answer from there
  try {
    if (cid === "new") {
      const made = await app.mutateChats(() => app.api(`${app.base(project)}/chats`, "POST",
        { type: "chat", parent: state.newParent ?? null, mode: kind }));
      cid = made.node.id;
      if (tab.kind === kind) delete tab.kind;  // the conversation has it now
      working.add(cid);
      extButton.carry(from, cid);  // the picks of the new chat go with its id
      // At once, also when the question is then refused: asking again must not make a second conversation.
      if (state.id === project && state.cid === "new" && state.view === "ask") {
        working.delete(from);
        app.chatCreated(cid);
      }
    }
    if (tab.noteScope) {  // 위키 범위, chosen before the conversation existed
      const wiki = tab.noteScope;
      await notescope.save(app, cid, wiki);
      if (tab.noteScope === wiki) delete tab.noteScope;
    }
    if (tab.scope) {  // chosen before the conversation existed: stored before the question goes
      const scope = tab.scope;
      await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}`, "PATCH", { scope }));
      if (tab.scope === scope) delete tab.scope;
    }
    if (typeof tab.search === "boolean") {  // 필요하면 자료도 찾아보기, chosen before the conversation existed
      const search = tab.search;
      await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}`, "PATCH", { search }));
      if (tab.search === search) delete tab.search;
    }
    if ("visuals" in tab) {  // 시각화 chosen before the conversation existed: stored before the question goes
      const level = tab.visuals;
      await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}`, "PATCH", { visuals: level }));
      if (tab.visuals === level) delete tab.visuals;
    }
    const picked = chosenInTab(cid) === tab ? { connection: tab.connection, model: tab.model, effort: tab.effort } : null;

    if (picked) {  // chosen before the conversation existed (or refused earlier): stored before the question goes
      const change = Object.fromEntries(Object.entries(picked).filter(([, value]) => value !== undefined));
      await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}`, "PATCH", change));
      if (tab.model === picked.model && tab.effort === picked.effort && tab.connection === picked.connection) { delete tab.model; delete tab.effort; delete tab.connection; }
    }
    const consume = await formats.apply(app, project, from, cid, body);
    const made = await app.mutateChats(() => app.api(`${app.base(project)}/chats/${cid}/ask`, "POST", body));
    accepted = made.id;
    consume();
    if (body.mode && tab.mode === body.mode) delete tab.mode;  // the conversation holds it from now on
    delete tab.autoOnce;  // 이번 질문만: used up
    if (from === "new" && tab.autoChat) {  // 이 대화에서 계속: the conversation holds it from now on
      autoChats.set(cid, true);
      autoAsked.add(cid);
      delete tab.autoChat;
      app.api(`${app.base(project)}/autopilot/chats`, "PUT", { chat: cid, on: true }).catch(app.fail);
    }
    if (paths.length) tab.sent = { id: made.id, paths };  // the running item does not say them
    if (body.ext_tools) extPending.watch(true);  // a picked tool may ask before it runs; the watcher stops itself
  } catch (error) {
    failed = error;
  }
  working.delete(from);
  working.delete(cid);
  if (state.id !== project) return;
  if (!failed) {
    if (own && tab.draft.trim() === question) tab.draft = "";
    if (attached && tab.diff === attached) delete tab.diff;
    if (picks.length && tab.picks === picks) delete tab.picks;  // the next message starts without them
    // The tray is emptied of what went with the question; files added meanwhile stay.
    if (app.FEATURES.attach) tab.tray = tab.tray.filter((i) => !carried.includes(i) && i.state !== "refused" && i.state !== "stalled");
    tab.shots = (tab.shots || []).filter((i) => !shown.includes(i) && i.state !== "refused");
    if (paths.length && pending?.id === tab.sent?.id) endPending();  // drawn again with its files
  } else if (state.cid === cid || state.cid === from) {
    composerError = failed;
    whyKey = "";  // the refusal of a connection is drawn again with its buttons
    if (failed.code === "no_images") support = { key: null, value: null };  // ask again what it takes
    await app.loadStatus().catch(() => {});
  } else {
    app.fail(failed);
  }
  // mutateChats already reconciled this slot in most cases. Do not fetch and measure a long chat twice.
  if (state.cid === cid && isReal(cid) && (!accepted || state.chat?.running?.id !== accepted)) {
    await app.loadChat().catch(app.fail);
  }
  if (state.view === "ask") paint();
  app.schedule();
}

// Esc stops the question of the conversation in front, unless something else owns the key, and only on a
// second press within two seconds (owner decision Q4): the first one shows the hint in the note line.
function escape(e) {
  if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.repeat
    || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
  if (app.front?.() === false) return;  // another group is in front: its Esc is not ours
  if (app.state.ended || app.state.view !== "ask" || root.hidden) return;
  if (document.querySelector("dialog[open]") || !document.getElementById("menu").hidden || models.isOpen() || floatingOpen()
    || document.querySelector(".tb-dragged")) return;
  if (graph && (root.contains(e.target) || e.target === document.body)) {
    e.preventDefault();
    graph.escape();
    return;
  }
  const target = e.target;
  const field = target instanceof Element && target.closest("input, textarea, select, [contenteditable]");
  if (field && (field !== input || input.selectionStart !== input.selectionEnd)) return;
  // Focus in the composer or the thread (or nowhere in particular), not in the sidebar or the tab strip.
  const spot = document.activeElement;
  if (spot && spot !== document.body && spot.id !== "main" && !composer.contains(spot) && !thread.contains(spot)) return;
  const cid = app.state.cid;
  if (!runningItem() || working.has(cid)) return;
  e.preventDefault();
  if (!escArmed) {
    escArmed = setTimeout(disarmEsc, 2000);
    paintNote();
    return;
  }
  disarmEsc();
  stopChat(cid).then((stopped) => { if (stopped) toast("답변을 중지했습니다"); }, app.fail);
}

// Stops the question of one conversation, whichever tab is in front. True when the server stopped it.
async function stopChat(cid) {
  if (!isReal(cid) || working.has(cid)) return false;
  working.add(cid);
  if (cid === app.state.cid) paintSend();
  let stopped = true;
  try {
    await app.mutateChats(() => app.api(`${url(cid)}/cancel`, "POST"));
    if (cid === app.state.cid) await app.loadChat();
  } catch (error) {
    stopped = false;
    app.fail(error);
  }
  working.delete(cid);
  if (app.state.view === "ask") paint();
  return stopped;
}

// Every question of the project, the queued ones too.
async function stopAll() {
  const project = app.state.id;
  try {
    const done = await app.mutateChats(() => app.api(`${app.base(project)}/chats/cancel-all`, "POST"));
    toast(done.cancelled ? `질문 ${num(done.cancelled)}개를 중지했습니다` : "중지할 질문이 없습니다");
    if (project === app.state.id && isReal(app.state.cid)) await app.loadChat();
  } catch (error) {
    app.fail(error);
  }
  if (app.state.view === "ask") paint();
}

async function stop(button) {
  const cid = app.state.cid;
  if (!isReal(cid)) return;
  const cancel = async () => {
    try {
      await app.mutateChats(() => app.api(`${url(cid)}/cancel`, "POST"));
      await app.loadChat();
    } catch (error) {
      app.fail(error);
    }
  };
  if (button === send) {  // shared by every tab: held for this one only
    working.add(cid);
    paintSend();
    await cancel();
    working.delete(cid);
  } else {
    await busy(button, cancel);
  }
  paint();
}

init();
const instance = { paint, enter, leave, entryView, prefill, reset, advanced, renameDialog, runFrame, webProgress, aiFix, stopChat, stopAll, root,
  front: () => app.front?.() !== false, listening: () => !!pending?.listener };
made.push(instance);
return instance;
}

// What the rest of the app calls: the view in front (the first, while no group says it is in front); a project
// change and the 고급 기능 switch reach every view.
const any = () => made.find((view) => view.front()) || made[0];
export function init(given) { wikisend.init(given); return create(given, document.getElementById("v-ask")); }
export function paint() { return any().paint(); }
export function enter() { return any().enter(); }
export function reset() {  // a project change: every view, and what they share
  made.forEach((view) => view.reset());
  working.clear();
  estimates.clear();
}
export function advanced() { made.forEach((view) => view.advanced()); }
export function renameDialog(...args) { return any().renameDialog(...args); }
export function runFrame(...args) { return any().runFrame(...args); }
export function webProgress(...args) { return any().webProgress(...args); }
export function aiFix(...args) { return any().aiFix(...args); }
export function stopChat(...args) { return any().stopChat(...args); }
export function stopAll(...args) { return any().stopAll(...args); }

export function leave() { return any().leave(); }
export function prefill(...args) { return any().prefill(...args); }
export function entryView(...args) { return any().entryView(...args); }
