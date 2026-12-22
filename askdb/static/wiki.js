// The wiki screen (design §11, wiki §7.3). Left: the pages by kind, with a filter, and above them the
// card of a running or finished build. Right: the page app.state.route names (`…/wiki/{folder}/{name}`),
// with its 근거 lines opening the source panel. Page text is data: it becomes text nodes only.
import { activity } from "./statsnav.js";
import * as formats from "./writing.js";
import { h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, copyText, emptyState, errorCallout, num,
  iconButton, openDialog, openMenu, searchBox, seconds, skeleton, toast, viewhead, floatingOpen, mark } from "./ui.js";
import * as markdown from "./markdown.js";
import * as files from "./files.js";
import * as width from "./width.js";
import { createConfirm } from "./wikiconfirm.js";
import { createTree, chipOf, objectParticle, folderName, folderLabel, SYSTEM } from "./wikitree.js";
import { saveAsTemplate } from "./wikitemplates.js";
import { dueChip, isDue, openDue } from "./wikidue.js";
import { openGraph } from "./wikigraph.js";
import { diagramNode } from "./wikidiagram.js";
import { checkIn } from "./tableqa.js";
import { scheduleNode, todayLocal } from "./scheduleview.js";
import { openSchedule } from "./wikischedule.js";
import { mindmapNode } from "./mindmap.js";
import * as mindmapjobs from "./mindmapjobs.js";
import { createComments } from "./wikicomments.js";
import { openRequests, requestFromFile } from "./wikirequests.js";
import { openReadText } from "./wikireadtext.js";
import { createEditor, lineEnd, offsetOfLine } from "./wikiedit.js";
import { readMergedSheet } from "./wikitable.js";
import { createBlocks } from "./wikiblocks.js";
import { createImages } from "./wikiimage.js";
import { createComfort } from "./wikimenu.js";
import { view as diffView } from "./diff.js";
import { createFind } from "./wikifind.js";
import { assistAt, assistJobs, initAssist, openAssist, openJobAt, refresh, syncAssist } from "./wikiai.js";
import { hold as holdItems } from "./aijobs.js";
import { openShare, shareChip } from "./wikishare.js";
import { guideCheck } from "./wikiguidecheck.js";
import { batchWords, enter as guideEnter, initGuide, leftover, paintWhy, resultLines } from "./wikiguide.js";
import { hooks as faithfulHooks, exportPdf } from "./wikiapps.js";
import { canZoom, createZoom, readView } from "./wikizoom.js";
import { WHOLE, assetUrl, createInfo, createPreview, grow, grownOutline, hooks as viewHooks, imagePath, infoButton, linkKey, onGrown,
  outlineOf, partsOf, plainExcerpt, reach, resolvePage, scrollToHeading, shiftLines, textOutline } from "./wikiview.js";
import * as notechat from "./notechat.js";
import { LINK_MARK, dropTitle, evidenceRange, marked, memoAt, readable, tableLinks, unlink, withoutFront } from "./wikitext.js";
import { keyRows as scrollRows } from "./keyscroll.js";
import { isPage, stemOf, typeOf } from "./wikipath.js";
import { renderMdx } from "./mdxview.js";
import { createListing } from "./treestore.js";

const POLL = 1500;
const GROUPS = [["terms", "용어"], ["rules", "규칙"], ["topics", "주제"], ["sources", "자료 개요"]];
const KINDS = { term: "용어", rule: "규칙", topic: "주제", source: "자료 개요", index: "목차", note: "노트" };
const RECENT = 30;
const STAGES = { read: "읽는 중", write: "쓰는 중", check: "검증 중", files: "파일 쓰는 중", index: "색인 중" };
const STOPPED = {
  time: "시간 한도가 되어 멈췄습니다.", calls: "모델 호출 한도가 되어 멈췄습니다.", cancel: "중지했습니다.",
  errors: "모델이 응답하지 않아 멈췄습니다. 지금까지 만든 것은 저장했습니다.",
};
// The build runs until it is done or 중지 is pressed; a limit is only the person's own choice.
const LIMITS = [["", "제한 없음"], ["30", "30분"], ["60", "1시간"], ["180", "3시간"]];
const HINT_AI = "AI가 고친 글입니다. 저장하면 확정이 풀립니다.";
const DONE = {
  review: "확정했습니다", unreview: "확정을 취소했습니다", reject: "사용 안 함으로 바꿨습니다",
  restore: "되살렸습니다", accept: "새 초안으로 바꿨습니다", keep: "지금 문서를 그대로 둡니다",
  edit: "저장했습니다",
};
const NEXT_FOCUS = { review: "wk-unreview", unreview: "wk-review", reject: "wk-restore", restore: "wk-reject",
  edit: "wk-edit" };
const MOVED = "그 사이 문서가 바뀌어 다시 불러왔습니다. 확인하고 다시 누르세요.";
const SEARCH_AFTER = 250;


let app, root, body, grid, side, searchInput, filterSeg, card, list, main, col, tree, info;
let dueButton, why;
let confirmBox;
let comments;
let requestButton;
let head = null, headFor = "";

let data = null;      // GET /wiki
let failed = null;    // why there is none
let asked = 0;        // replies older than the newest request are dropped
let timer = null;
let visible = false;
let cancelling = false, finishing = false;
let term = "", only = "all";
let page = null;      // {key, segs, path, data, error, sig, proposed}
let wantHeading = null;   // {path, text, at}: a link `[[page#heading]]` was followed; the heading is scrolled to once drawn
let found = { q: "", results: [], more: false };  // the server's answer to the search box (design 8)
let searchSeq = 0, searchTimer = 0, searching = false;
let namesSig = "", knownFor = null, known = new Set();
const edits = new Map();  // path -> an edit (see newEdit): kept until saved, cancelled or left with a choice
const parked = new Map(); // "project path" -> an edit whose project was left: it comes back with the page
let lastMode = "block";   // the editing mode 읽기 ⇄ 편집 returns to (memory only)
let docked = false, canSplit = false, infoOpen = false;
const listing = createListing();  // the tree's listing: one asked for before a change of the tree never wins
let leaving = "";         // a path (or folder) being renamed, moved or deleted: it is not read or saved meanwhile
let said = null;          // what a screen reader is told when saving stops and when it goes on
let zoomer = null, finder = null, findTimer = 0;
let proposedNote = "";    // a new note whose proposed text is to be opened as soon as the page is read
let wrap = true;          // 자동 줄 바꿈 (remembered with the zoom)
const SPLIT_TIP = "창이 좁아 나란히 볼 수 없습니다";
// Autosave (design wiki autosave): the file follows the typing; a draft is kept only where the save cannot land.
const SAVE_AFTER = 2000, SAVE_MOST = 15000, DRAFT_AFTER = 5000, SYNC_RETRY = 3000;
const OFFLINE_RETRY = [3000, 6000, 12000, 30000, 60000];
const KEEPALIVE_MAX = 60000;   // bytes of a request the browser still sends when the page goes away
// Whether a request may go as keepalive: a longer text is not even turned into JSON twice to find out (it goes the
// usual way, and closing the window meanwhile asks first: atRisk).
const keepable = (record, text) => text.length <= KEEPALIVE_MAX && new Blob([JSON.stringify(record)]).size <= KEEPALIVE_MAX;
const MOVE_WAIT = 1000;        // how long another page waits for a save in flight

// What the note sidebar (notechat.js) may ask of this screen.
const chatHost = {
  visible: () => visible && app.wikiFront?.() !== false,
  page: () => (page ? { path: page.path, title: page.data?.title || entryOf(page.path)?.title || "", kind: page.data?.kind,
    editable: !!page.data && canEdit(page.data), ready: !!page.data } : null),
  edit: () => (page ? edits.get(page.path) || null : null),          // {ed, view, blocks, preview} or null
  unsaved: () => { const edit = page && edits.get(page.path); return !!edit && (pending(edit) || !!edit.hold); },
  scroll: () => col.querySelector(".wk-scroll"),
  text: () => (page?.data ? (edits.get(page.path) ? edits.get(page.path).ed.value() : withoutFront(page.data.text)) : null),
  open: (path, heading) => openLink(path, heading),
  apply: (result, path) => applyJob(result, path, { close() {} }),   // the reviewed, undoable insert
  askAI: (ask) => askAI(ask),
  relayout: () => layout(),
  listing: () => data,                                               // the folders and pages the scope picker draws
};

const newContentMenu = () => iconButton("more", "위키에 추가", (event) => openMenu(event.currentTarget, [
    { label: "HTML 파일 올리기", icon: "up", key: "wk-new-html", onSelect: () => tree.uploadHtml({}) },
    { label: "새 폴더", icon: "folder-plus", onSelect: () => tree.newFolder({}) },
  ]), { cls: "small" });

export function init(given) {
  app = given;
  mindmapjobs.init(app, { reload: () => reloadList() });
  initAssist(app, { textNow, apply: applyJob, create: createJob, again: askAgain, folders: jobFolders, open: (path) => go(path),
    savedNote,
    render: (rel, value) => renderText(rel ? unmarked(value) : value, new Map(), { rel, proposal: true }) || h("div", { class: "md" }),
    changed: () => {
      if (!visible || !data) return;
      paintList();
      const shown = col.querySelector("[data-key=wk-ai]");   // in place: nothing else of the page is drawn again
      if (shown && page?.data) shown.replaceWith(assistButton());
    } });
  initGuide(app, { blocked, started: afterStart, reload: () => load() });   // 위키 가이드 (wikiguide.js)
  // 설정 › 위키 changed the note size limit: the counts and the next save use it before the listing is read again
  app.wikiLimitChanged = (limit) => {
    if (data?.limits) data.limits.edit = limit;
    for (const edit of allEdits()) {
      // a text refused for its size is tried once more under the new limit
      if (edit.hold === "refused" && edit.holdText !== null && SIZE_REFUSED.has(edit.holdShort)) { edit.holdText = null; arm(edit, 0); }
      paintEdit(edit);
    }
  };
  root = document.getElementById("v-wiki");
  const search = searchBox({ label: "문서 제목 찾기", placeholder: "문서 검색", key: "wk-search", attrs: { maxlength: "100" },
    oninput: (value) => { term = value; askServer(); paintList(); } });
  searchInput = search.input;
  searchInput.addEventListener("keydown", (e) => {   // Enter opens the first row of what is shown
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    const first = list.querySelector(".wk-row");
    if (first) { e.preventDefault(); first.click(); }
  });
  filterSeg = h("fieldset", { class: "wk-filter" }, h("legend", { class: "sr" }, "보기"),
    h("div", { class: "seg" }, [["all", "전체"], ["look", "확인 필요"], ["reviewed", "확정"], ["recent", "최근"]].map(([value, word]) =>
      h("label", null, h("input", { type: "radio", name: "wk-only", value, checked: value === "all",
        "data-key": `wk-only-${value}`, onchange: () => { only = value; paintList(); } }), h("span", null, word)))));
  confirmBox = createConfirm({ app, data: () => data, reload: () => load(), open: (path) => go(path) });
  card = h("div", { class: "wk-cardbox" });
  list = h("div", { class: "wk-list", "data-scroll": "wk-list" });
  tree = createTree({
    repaintList: paintList,
    aiAt: (path) => assistAt(path),
    aiJobs: () => assistJobs(),
    app,
    data: () => data,
    listing,
    reload: () => load(),
    current: () => page?.path || "",
    open: (path) => go(path),
    refresh: () => { if (page) loadPage(); },   // the open page was rewritten where it stands (a title-only rename)
    closed: () => app.go("wiki"),
    moved,
    heldSha,
    dirtyUnder,
    prepareDelete,
    flushUnder,
    stuckAt,
    changed: () => { if (!page && data) paintPage(); },
    showTree: showAll,
    leaving: (path) => { leaving = path || ""; },
    reject: (p) => rejectAt(p),
    restore: (p) => restore(null, p),
    assistNew,
    mindmap: (origin, defaults) => mindmapjobs.createFrom(app, origin, defaults),
  });
  const adds = h("div", { class: "wk-adds" },
    btn("노트", () => tree.newNote({}), { kind: "small", glyph: "plus", attrs: { "data-key": "wk-new-note", "aria-label": "새 노트" } }),
    btn("폴더", () => tree.newFolder({}), { kind: "small", glyph: "folder-plus", attrs: { "data-key": "wk-new-folder", "aria-label": "새 폴더" } }),
    newContentMenu());
  dueButton = btn("점검할 노트", showDue, { kind: "quiet small wk-duebtn", glyph: "history", attrs: { "data-key": "wk-due" } });
  requestButton = btn("변경 요청", () => showRequests(null), { kind: "quiet small", glyph: "history", attrs: { "data-key": "wk-requests" } });
  requestButton.hidden = true;
  side = h("aside", { class: "wk-side", "aria-label": "문서 목록" },
    search, filterSeg, confirmBox.el, adds, tree.bar, card, tree.pager, list, h("div", { class: "wk-sidetools" }, dueButton,
      btn("일정 모아보기", showSchedule, { kind: "quiet small", glyph: "history", attrs: { "data-key": "wk-schedule" } }),
      btn("링크 그래프", () => showGraph(null), { kind: "quiet small", glyph: "diagram", attrs: { "data-key": "wk-graph" } }),
      btn("위키에 질문", () => notechat.openWiki(), { kind: "quiet small", glyph: "chat", attrs: { "data-key": "wk-ask" } }), requestButton));
  col = h("div", { class: "wk-page" });
  info = createInfo({ activity: () => activity(app, "wiki", page.path), setProps, go: (path) => go(path), close: () => closeInfo(true), history: () => openHistory(),
    check: () => setProps({}, "check"), graph: () => showGraph(page?.path) });
  comments = createComments({ app, area: () => col });
  info.el.append(comments.el);
  why = h("section", { class: "wk-isec wk-why", hidden: true });
  info.el.append(why);
  const scrim = h("div", { class: "wk-scrim", "aria-hidden": "true", onclick: () => closeInfo(true) });
  main = h("section", { class: "wk-main", "aria-label": "문서", "data-info": "closed" }, col, scrim, info.el);
  notechat.mount({ app, main, col, info: info.el, host: chatHost });   // the sidebar: 대화 and 정보
  grid = h("div", { class: "wk" }, side, main);
  side.hidden = true;  // until there is a list
  app.pane("wiki", side, grid);  // on the desktop the list is in the sidebar
  body = h("div", { class: "wk-body" });
  said = h("p", { class: "sr", role: "status" });
  root.append(body, said);
  zoomer = createZoom({ app, col, host: main, changed: paintZoom });
  finder = createFind({ host: findHost });
  wrap = readView(app).wrap;
  addEventListener("beforeprint", beforePrint);
  addEventListener("afterprint", () => col.querySelector(".wk-printonly")?.remove());
  // `/` goes to the search, as long as no text is being typed anywhere (design 8).
  document.addEventListener("keydown", (e) => {
    if (!visible || e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229) return;
    if (e.target.closest?.("input, textarea, select") || e.target.isContentEditable || document.getElementById("dlg").open) return;
    if (!searchInput.offsetParent && !app.openSide()) return;  // in the rail the sidebar opens for it
    e.preventDefault();
    searchInput.focus();
    searchInput.select();
  });
  // `?` shows the keys, as long as no text is being typed anywhere.
  document.addEventListener("keydown", (e) => {
    if (!visible || e.key !== "?" || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229) return;
    if (e.target.closest?.("input, textarea, select") || e.target.isContentEditable || document.getElementById("dlg").open || floatingOpen()) return;
    e.preventDefault();
    openKeys();
  });
  document.addEventListener("keydown", onKeys, true);
  document.addEventListener("pointerdown", (e) => {
    if (infoOpen && !docked && !info.el.contains(e.target) && !e.target.closest?.("[data-key=wk-info-open], .wk-scrim")) closeInfo(false);
  }, true);
  addEventListener("hashchange", onHash);
  addEventListener("beforeunload", onUnload);
  addEventListener("pagehide", () => allEdits().forEach(flushOut));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") { allEdits().forEach(flushOut); return; }
    retryOffline();
    recheck();
  });
  addEventListener("blur", () => allEdits().forEach(autosave));
  addEventListener("focus", recheck);
  addEventListener("online", retryOffline);
  if (typeof ResizeObserver === "function") new ResizeObserver(() => layout()).observe(main);
}

// --- find, go to line and Notepad's other functions (design wiki notepad) -----------------------------------------

const viewNow = () => edits.get(page?.path)?.view || "read";

const findHost = {
  editor: () => edits.get(page?.path)?.ed || null,
  ed: () => (viewNow() === "edit" || viewNow() === "split" ? edits.get(page.path).ed : null),
  roots: () => [...col.querySelectorAll(viewNow() === "block" ? ".wk-stage > .md" : ".wk-scroll .wk-read-body")],
  source() {
    const edit = edits.get(page?.path);
    return edit ? edit.blocks.settled() : withoutFront(page?.data?.text);
  },
  toSource: () => setView("edit"),
  openAt(node) {
    let top = node;
    while (top.parentElement && !top.parentElement.matches(".wk-stage > .md")) top = top.parentElement;
    const line = Number(top.getAttribute("data-line"));
    if (viewNow() === "block" && line) edits.get(page.path).blocks.open(line);
  },
  lines: () => linesOf(findHost.source()),
  goto(line) {
    const edit = edits.get(page.path);
    if (edit.view === "block") { edit.blocks.toLine(line); return; }
    if (edit.view === "split") edit.preview.toLine(line);
    edit.ed.gotoLine(line);
  },
};

function findAgain() {
  if (finder.isOpen()) requestAnimationFrame(() => { if (page?.data) finder.refresh(); });
}

// The selection, when it is one short line: the term a search starts with.
function findSeed() {
  const edit = edits.get(page?.path), box = edit?.ed.box;
  const value = box && document.activeElement === box ? box.value.slice(box.selectionStart, box.selectionEnd) : String(getSelection());
  return value.length <= 200 && !value.includes("\n") ? value : "";
}

// Replacing works on the source: the block view and 읽기 go there first.
function openReplace() {
  if (!page?.data || !canEdit(page.data)) return;
  const seed = findSeed(), view = viewNow();
  if (view !== "edit" && view !== "split") {
    setView("edit");
    if (viewNow() !== "edit") return;   // a draft is asked about first
    toast("바꾸기는 원문에서 합니다.");
  }
  finder.open("replace", seed);
}

function openGoto() {
  if (!page?.data) return;
  if (viewNow() === "read") { toast("줄 이동은 편집 보기에서 합니다."); return; }
  finder.open("goto");
}

function insertDate(edit) {
  const d = new Date();
  edit.ed.insert(`${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${clock(d)}`);
}

function toggleWrap() {
  wrap = !wrap;
  app.setPref("wikiView", { ...readView(app), wrap });
  for (const edit of allEdits()) { edit.ed.setWrap(wrap); edit.mirror?.el.classList.toggle("nowrap", !wrap); }
  findAgain();
}

// 복사본 만들기: what is typed is written first, then the copy is opened.
async function copyPage() {
  const wanted = page, turn = app.state.turn;
  if (!wanted?.data || wanted.data.kind === "index") return;
  const edit = edits.get(wanted.path);
  try {
    if (edit && !(await saveNow(edit))) { toast("저장하지 못한 글이 있어 복사본을 만들지 않았습니다."); return; }
    const made = await app.api(`${app.base()}/wiki/tree/duplicate`, "POST", { path: wanted.path });
    if (turn !== app.state.turn) return;
    await load();
    go(made.path);
    toast("만들었습니다");
  } catch (error) {
    if (turn === app.state.turn) toast(error.message || String(error), { ms: 6000 });
  }
}

// PDF로 저장: the server's PDF of the saved page (apps as pictures of their first screen); the print window without a browser.
async function pdfPage() {
  const wanted = page, turn = app.state.turn;
  if (!wanted?.data) return;
  const edit = edits.get(wanted.path);
  if (edit && !(await saveNow(edit))) { toast("저장하지 못한 글이 있어 PDF를 만들 수 없습니다.", { ms: 6000 }); return; }
  if (turn !== app.state.turn || page?.path !== wanted.path) return;
  toast("PDF를 만드는 중입니다…");
  await exportPdf(app, wanted.path, () => window.print());
}

async function printPage() {
  const edit = edits.get(page?.path);
  if (edit && !(await saveNow(edit))) toast("저장하지 못한 글이 있습니다. 화면의 글을 인쇄합니다.");
  window.print();
}

// 공유…: the file is made from the saved page, so what is typed is written first (a hidden or blurred part of a
// picture replaces the original only then).
async function sharePage(tab) {
  const wanted = page, turn = app.state.turn;
  if (!wanted?.data) return;
  const edit = edits.get(wanted.path);
  if (edit && !(await saveNow(edit))) { toast("저장하지 못한 글이 있어 공유할 수 없습니다.", { ms: 6000 }); return; }
  if (turn !== app.state.turn || page?.path !== wanted.path) return;
  openShare(app, wanted.path, tab === "link" ? "link" : "file");
}

// What is printed is always the page as it reads: in an editing view the text as it is now is drawn once for it.
function beforePrint() {
  col.querySelector(".wk-printonly")?.remove();
  const edit = edits.get(page?.path), found = page?.data;
  if (!visible || !found || !edit || edit.view === "read") return;
  col.append(h("div", { class: "wk-printonly wk-prose" }, pageText(edit.blocks.settled(), found.title, found.sources || [])));
}

// 블록 · 읽기: Ctrl+A takes the whole page as it reads (to copy); an open block's own text comes first.
function selectAll(e, edit) {
  const view = viewNow(), box = edit?.ed.box, inBox = !!box && document.activeElement === box;
  if (view === "edit" || view === "split") return;
  if (inBox && !(box.selectionStart === 0 && box.selectionEnd === box.value.length)) return;
  if (!inBox && e.target.closest?.("input:not([type=radio], [type=checkbox]), textarea, select")) return;   // their own text
  const whole = () => {
    const node = col.querySelector(view === "block" ? ".wk-stage > .md" : ".wk-scroll .wk-read-body");
    if (node) getSelection().selectAllChildren(node);
  };
  e.preventDefault();
  e.stopPropagation();
  if (view !== "block" || !edit) { whole(); return; }
  if (inBox) box.blur();
  edit.blocks.close();
  edit.blocks.paint();
  requestAnimationFrame(whole);
}

// The tree again, whatever search or filter hid it.
function showAll() {
  if (!term && only === "all") return;
  term = "";
  only = "all";
  searchInput.value = "";
  searchInput.dispatchEvent(new Event("input"));
  filterSeg.querySelector("input[value=all]").checked = true;
  paintList();
}

export function reset() {
  finder.close();
  asked += 1;
  clearTimeout(timer);
  data = failed = page = null;
  visible = cancelling = false;
  term = "";
  only = "all";
  searchSeq += 1;
  clearTimeout(searchTimer);
  searching = false;
  found = { q: "", results: [], more: false };
  wantHeading = null;
  proposedNote = "";
  namesSig = "";
  searchInput.value = "";
  searchInput.dispatchEvent(new Event("input"));  // the clear button follows
  filterSeg.querySelector("input[value=all]").checked = true;
  // What is typed is saved; what cannot be is kept for when the project is open again. The rest goes.
  for (const [path, edit] of edits) {
    flush(edit, { leaving: true });
    if (pending(edit)) parked.set(`${edit.project} ${path}`, edit);
    else dispose(edit);
  }
  edits.clear();
  infoOpen = false;
  notechat.reset();
  tree.reset();
  headFor = "";  // the heading is rebuilt for the new project; the banner may sit beside it
  side.hidden = true;
  fill(card);
  fill(list);
  fill(col);
  fill(body);
  queueMicrotask(() => { if (app.FEATURES.wiki) syncAssist(app.state.id); });   // its AI job, if it has one
  // The nav count of the project just opened, before the view is ever shown.
  queueMicrotask(() => { if (app.FEATURES.wiki && app.state.id && !visible) load(true); });
}

// Another window started or discarded an AI job.
export const jobChanged = (project) => { refresh(project); };

// Pages or folders were made outside this screen (a chat answer's proposal): the list is read again.
export function reloadList() {
  if (app.FEATURES.wiki && app.state.id) load(true);
}

export function enter() {
  visible = true;
  load();
}

export function leave() {
  visible = false;
  clearTimeout(timer);
  for (const edit of edits.values()) flush(edit, { leaving: true });
}

// --- what the server says -----------------------------------------------------------------------

const building = () => !!data?.build?.running;
const entryOf = (path) => data?.pages.find((p) => p.path === path) || null;
const needsLook = (p) => p.kind !== "index" && p.kind !== "note" && p.status !== "rejected"
  && (p.stale || (p.status === "draft" && p.origin !== "human"));

const showDue = () => openDue(app, { open: (path) => go(path), changed: afterCheck }).catch((error) => toast(error.message || String(error)));

const showSchedule = () => openSchedule(app, { open: (path) => go(path), today: todayLocal() }).catch((error) => toast(error.message || String(error)));

const showGraph = (path) => openGraph(app, { path: path && path !== "index.md" ? path : null, open: (to) => go(to) });

const showRequests = (path) => openRequests(app, { path, changed: afterCheck }).catch((error) => toast(error.message || String(error)));

function afterCheck() {
  if (page?.data && !edits.get(page.path)) loadPage();
  load();
}

async function load(quiet = false, withPlan = false) {
  clearTimeout(timer);
  const turn = app.state.turn, order = ++asked, ticket = listing.ask();
  const wasBuilding = building();
  let next;
  try {
    const previous = data;
    next = await app.api(`${app.base()}/wiki?plan=${withPlan ? 1 : 0}&revision=${previous?.revision || ""}`);
    if (next.unchanged && previous?.revision === next.revision) next = { ...previous, ...next };
  } catch (error) {
    if (turn !== app.state.turn || order !== asked || quiet) return;
    if (!data) failed = error;
    else if (!app.state.lost) app.fail(error);
    if (visible) paintBody();
    schedule();
    return;
  }
  if (turn !== app.state.turn || order !== asked || !listing.accept(ticket)) return;
  data = { ...next, pages: next.pages || [], scope: next.scope || [], build: next.build || {} };
  tree.refreshNoteFolders();
  failed = null;
  if (!data.build.running) { cancelling = false; finishing = false; }
  app.setBadge("wiki", data.pages.filter(needsLook).length);
  const overdue = data.pages.filter((p) => !p.snoozed && isDue(p)).length;
  const waiting = Object.values(data.requests || {}).reduce((a, b) => a + b, 0);
  requestButton.hidden = !waiting;
  requestButton.lastChild.textContent = `변경 요청 ${num(waiting)}`;
  dueButton.lastChild.textContent = overdue ? `점검할 노트 ${num(overdue)}` : "점검할 노트";
  const sig = JSON.stringify([data.names || {}, data.ambiguous || []]);
  const renamed = sig !== namesSig && namesSig !== "";
  namesSig = sig;
  if (!visible) return;
  confirmBox.paint();
  paintHeadActions();
  paintBody();
  followEntry(wasBuilding && !building());
  if (renamed) redrawLinks();
  schedule();
}

// The names pages answer to changed (a note made, a title changed): what is drawn is drawn again, so that links
// that were broken now lead somewhere. A page being typed in is only redrawn in its preview.
function redrawLinks() {
  if (!page?.data) return;
  const edit = edits.get(page.path);
  if (!edit || edit.view === "read") { paintPage(); return; }
  if (edit.view === "split") edit.preview.now(unmarked(edit.ed.value()));
  else if (edit.view === "block") edit.blocks.paint();
}

function schedule() {
  clearTimeout(timer);
  if (visible && building()) timer = setTimeout(load, POLL);
}

// The open page follows its line in the list: changed by a build or in another window, it is read again.
function followEntry(finished) {
  if (!page) return;
  const sig = JSON.stringify(entryOf(page.path));
  const before = page.sig;
  page.sig = sig;
  if (before === sig && !finished) return;
  if (leaving && (page.path === leaving || page.path.startsWith(`${leaving}/`))) return;
  if (before === undefined) paintPage();  // `body: listed` is known from the list only
  else loadPage(undefined, !finished);
}

// --- the shell of the view ----------------------------------------------------------------------

// The heading differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted !== headFor || !head?.isConnected) {
    headFor = wanted;
    const next = viewhead({ title: "위키" });
    next.querySelector(".vh-title").after(h("span", { class: "sub" }, "자료에서 정리한 용어·규칙·주제"));
    if (head?.isConnected) head.replaceWith(next);
    else root.prepend(next);
    head = next;
  }
  paintHeadActions();
}

function paintHeadActions() {
  if (!head) return;
  // The empty state has its own button; a running build has its card.
  const shown = !!data && data.pages.length > 0 && !building();
  // The 52 px bar of the app mode holds an icon button; the words are in its label and tip.
  const build = (e) => openBuild(e.currentTarget);
  let button = false;
  if (shown && app.state.mode === "app") {
    button = iconButton("book", "위키 만들기", build);
    button.setAttribute("data-key", "wk-build");
  } else if (shown) {
    button = btn("위키 만들기", build, { kind: "small", glyph: "book", attrs: { "data-key": "wk-build" } });
  }
  fill(head.querySelector(".actions"), button, width.infoButton(), width.button());  // width.js
}

export function paint() {
  paintHead();
  paintBody();
  layout();
}

function paintBody() {
  side.hidden = !app.state.project || !data;
  side.classList.toggle("unused", !!data && !data.pages.length && !building());
  if (!app.state.project) { show(skeleton()); return; }
  if (!data) {
    show(failed ? h("div", { class: "wk-pad" }, errorCallout(failed, "위키를 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", () => { failed = null; paintBody(); load(); },
        { attrs: { "data-key": "wk-retry" } }))) : skeleton());
    return;
  }
  if (!data.pages.length && !building()) { paintEmpty(); paintList(); return; }
  show(grid);
  paintCard();
  paintList();
  followRoute();
}

function show(node) {
  if (body.firstChild !== node || body.childElementCount !== 1) fill(body, node);
}

function paintEmpty() {
  page = null;
  fill(col);   // not `main`: the page column and the info pane are built once and stay in it
  fill(body, h("div", { class: "wk-pad", "data-scroll": "wk-empty" }, emptyState({
    glyph: "book", title: "자료를 읽고 위키를 만듭니다",
    text: "문서에서 용어·규칙·주제를 뽑아 근거와 함께 정리합니다. 확정하기 전까지는 AI 초안으로 표시됩니다.",
    extra: resultCard(),
    actions: [btn("위키 만들기", (e) => openBuild(e.currentTarget),
      { kind: "primary", glyph: "book", attrs: { "data-key": "wk-build" } }),
    btn("새 노트", () => tree.newNote({}), { glyph: "plus", attrs: { "data-key": "wk-new-note" } }),
    newContentMenu(),
    btn("AI에게 초안 시키기", () => assistNew(), { glyph: "spark", attrs: { "data-key": "wk-empty-ai" } }),
    data.trash?.count > 0 && btn(`휴지통 ${num(data.trash.count)}`, () => tree.openTrash(),
      { kind: "quiet", glyph: "trash", attrs: { "data-key": "wk-trash" } })],
  })));
}

// --- the build card -----------------------------------------------------------------------------

function paintCard() {
  fill(card, building() ? runningCard() : resultCard());
}

function runningCard() {
  const event = data.build.event || null;
  const total = Number(event?.total) || 0;
  const done = Math.min(Number(event?.done) || 0, total);
  const stage = STAGES[event?.stage] || "준비 중";
  const batch = batchWords(event);   // a build in batches: which one
  const line = total ? `${stage} · ${num(done)}/${num(total)}` : stage;
  const began = Date.parse(data.build.started_at);  // painted again at every look, so the time moves
  return h("div", { class: "card wk-card" },
    h("div", { class: "wk-cardhead" }, h("span", { class: "spin", "aria-hidden": "true" }),
      h("p", { class: "wk-stage", role: "status" }, batch ? `${batch} · ${line}` : line),
      btn(cancelling ? "중지하는 중" : "중지", cancel,
        { kind: "small", glyph: "stop", attrs: { "data-key": "wk-cancel", disabled: cancelling } })),
    h("div", { class: "row" }, btn(finishing ? "만드는 중" : "지금까지 모은 것으로 만들기", finishNow,
      { kind: "small", attrs: { "data-key": "wk-finish", disabled: finishing || cancelling } })),
    h("progress", { "aria-label": line, max: total ? String(total) : null, value: total ? String(done) : null }),
    began > 0 && h("p", { class: "wk-elapsed", "aria-hidden": "true" },
      `경과 ${seconds(Math.max(0, Math.round((Date.now() - began) / 1000)))}`),
    event?.item && h("p", { class: "wk-item" }, String(event.item)),
    (event?.gated || data.build.gated) && h("p", { class: "help" }, "질문에 답하는 동안 잠시 멈춥니다"));
}

function resultCard() {
  const { result, error } = data?.build || {};
  if (!result && !error) return null;
  const problem = error && callout("crit", h("p", { class: "message" }, String(error.message || error)));
  if (!result) return problem;
  const pages = result.pages || {}, parts = result.parts || {};
  const counts = [["새 문서", pages.new], ["고친 문서", pages.updated], ["지운 문서", pages.removed],
    ["확인 대기", pages.waiting], ["읽지 못한 부분", parts.failed]]
    .filter(([, n], i) => n > 0 || i < 2).map(([word, n]) => `${word} ${num(Number(n) || 0)}`).join(" · ");
  return h("div", { class: "card wk-card", role: "status" },
    h("p", { class: "wk-stage" }, counts),
    STOPPED[result.stopped] && h("p", { class: "help" }, STOPPED[result.stopped]),
    resultLines(result),   // a guided build: what did not match the guide, what the build did not do
    problem,
    leftover(result) && result.guide && h("div", { class: "row" },
      h("span", { class: "help grow" }, `남은 부분 ${num(parts.left || 0)}`),
      btn("남은 부분 이어서 읽기", (e) => openBuild(e.currentTarget), { kind: "small", attrs: { "data-key": "wk-resume" } })),
    parts.left > 0 && !result.guide && h("div", { class: "row" },
      h("span", { class: "help grow" }, `남은 부분 ${num(parts.left)}`),
      btn("이어서 만들기", (e) => openBuild(e.currentTarget), { kind: "small", attrs: { "data-key": "wk-resume" } })));
}

// 지금까지 모은 것으로 만들기: no more reading; the notes made so far are written as pages.
async function finishNow() {
  finishing = true;
  paintCard();
  try {
    await app.api(`${app.base()}/wiki/build/finish`, "POST", {});
    toast("지금까지 모은 것으로 문서를 만듭니다.");
  } catch (error) {
    finishing = false;
    app.fail(error);
  }
  load();
}

// A build began from a dialog of wikiguide.js (the summary): the card takes over.
function afterStart() {
  if (!visible) return;
  if (data) data.build = { running: true };
  cancelling = false;
  finishing = false;
  paintHeadActions();
  paintBody();
  card.querySelector("[data-key=wk-cancel]")?.focus({ preventScroll: true });
  load();
}

async function cancel() {
  cancelling = true;
  paintCard();
  try {
    await app.api(`${app.base()}/wiki/build/cancel`, "POST", {});
  } catch (error) {
    cancelling = false;
    app.fail(error);
  }
  load();
}

// --- the build dialog ---------------------------------------------------------------------------

function blocked() {
  const ai = app.state.status?.ai, project = app.state.project;
  if (!project?.warehouse.exists) return "먼저 자료를 동기화하세요.";
  if (project.busy === "sync") return "동기화가 끝나면 시작할 수 있습니다.";
  if (!ai) return "AI 연결을 확인하는 중입니다. 잠시 뒤에 다시 여세요.";
  if (!ai.ready) return "AI 연결이 필요합니다. 설정에서 연결 테스트를 통과하세요.";
  if (building()) return "위키를 만드는 중입니다.";
  return "";
}

async function openBuild(button) {
  const turn = app.state.turn, key = button.getAttribute("data-key");
  await busy(button, () => Promise.all([load(false, true), app.loadStatus().catch(() => {})]));
  if (turn !== app.state.turn || !visible || !data || !data.plan) return;
  // The button was disabled meanwhile: the dialog is to give the keyboard back to it.
  document.querySelector(`[data-key="${key}"]`)?.focus({ preventScroll: true });  // the card is in the sidebar
  // Existing guides still open for reading and editing. New wikis use the ordinary build dialog.
  if (data.has_guide) return guideEnter();
  const scope = data.scope, plan = data.plan || {};
  const boxes = scope.map((s, i) => h("input", { type: "checkbox", value: s.source, checked: !!s.selected,
    "data-key": `wk-scope-${i}` }));
  const saved = boxes.map((box) => box.checked).join();
  const minutes = h("select", { id: "wk-minutes" }, LIMITS.map(([value, word]) =>
    h("option", { value }, word)));
  const planLine = h("p", { class: "wk-plan", "aria-live": "polite" });
  const reason = h("p", { class: "error", id: "wk-why", role: "status" });
  const start = h("button", { type: "submit", class: "btn primary", "aria-describedby": "wk-why" }, "시작");
  const picked = () => boxes.filter((box) => box.checked).map((box) => box.value);

  const paintPlan = () => {
    const documents = scope.reduce((sum, s, i) => sum + (boxes[i].checked ? Number(s.documents) || 0 : 0), 0);
    // The server counted calls for the saved choice only.
    const calls = boxes.map((box) => box.checked).join() === saved && plan.calls !== undefined
      ? `모델 호출 약 ${num(plan.calls)}회 (이미 읽은 부분 제외)` : "모델 호출 수는 시작한 뒤에 계산합니다";
    planLine.textContent = `문서 ${num(documents)}개 · ${calls}`;
    const why = blocked() || (picked().length ? "" : "자료를 하나 이상 고르세요.");
    reason.textContent = why;
    reason.hidden = !why;
    start.disabled = !!why;
  };

  const connection = app.state.status?.ai?.label || "설정한 AI 연결";
  const dialog = openDialog({
    title: "위키 만들기",
    body: [
      h("fieldset", { class: "wk-scope", onchange: paintPlan }, h("legend", null, "읽을 자료"),
        scope.length ? scope.map((s, i) => h("label", { class: "check" }, boxes[i],
          h("span", { class: "wk-scope-name" }, s.source),
          h("span", { class: "wk-scope-n" }, `문서 ${num(Number(s.documents) || 0)}개`)))
          : h("p", { class: "help" }, "읽을 문서가 있는 자료가 없습니다.")),
      planLine,
      h("div", { class: "field" }, h("label", { for: "wk-minutes" }, "시간 한도"), minutes),
      h("p", { class: "help" }, `선택한 자료의 문서 내용(비밀값은 가림)이 ${connection}로 전송됩니다. 원본 파일은 보내지 않습니다.`),
      reason,
    ],
    footer: [btn("취소", () => dialog.close()), start],
    onSubmit: () => {
      if (turn !== app.state.turn) { dialog.close(); return; }
      if (start.disabled) return;
      busy(start, async () => {
        await app.api(`${app.base()}/wiki/build`, "POST", { sources: picked(), basic: true,
          ...(minutes.value ? { minutes: Number(minutes.value) } : {}) });
        if (turn !== app.state.turn) return;
        dialog.close();
        if (data) data.build = { running: true };
        cancelling = false;
        paintHeadActions();
        paintBody();
        card.querySelector("[data-key=wk-cancel]")?.focus({ preventScroll: true });
        load();
      }).catch((error) => {
        dialog.setError(error);
        load();
      });
    },
  });
  paintPlan();
}

// --- the list -----------------------------------------------------------------------------------

const FLAT = [...GROUPS, ["notes", "노트"]];
const folderOf = (path) => (path === "index.md" ? "index" : path.split("/")[0]);
const argOf = (path) => ({ rest: path === "index.md" ? ["index", "index"] : path.split("/") });
// Leaving a page with typed text asks first (design 6.4); the same dialog guards the other ways out (onHash).
const go = (path) => guarded(() => app.go("wiki", app.state.id, argOf(path)), path);
const toList = () => guarded(() => app.go("wiki"));
// The history of a page asked for from another view (에이전트 › 다른 PC가 고친 문서): opened once the page is read.
let historyWanted = "";

export function openHistoryOf(path) {
  historyWanted = isPage(path) ? path : `${path}.md`;
  if (page?.path === historyWanted) page.key = null;  // the same page is read again
  app.go("wiki", app.state.id, argOf(historyWanted));
}

// The page a route names: `index/index` is index.md; an old address without `.md` still opens.
// The page a route names: `index/index` is index.md; an old address without an extension still opens (`.md`, then `.mdx`: the server finds it).
const relOf = (rest) => (rest.join("/") === "index/index" || rest.join("/") === "index" ? "index.md"
  : isPage(rest.join("/")) ? rest.join("/") : `${rest.join("/")}.md`);

// With a search term or a filter the tree gives way to this flat list (design 4.2).
function row(p, where = false) {
  return h("button", { type: "button", class: "wk-row", "data-kind": "note", "data-key": `wk-p ${p.path}`, title: p.title,
    "aria-current": page?.path === p.path ? "true" : null, onclick: () => go(p.path) },
  icon(p.html ? "code" : "doc", "kind-ico"), h("span", { class: "tk-word" }, "위키 노트 "),
  h("span", { class: "wk-name" }, p.title, where && p.folder && h("span", { class: "wk-where" }, folderLabel(p.folder))),
  p.status !== "rejected" && chipOf(p));  // the group says it
}

function recentPages(pages, limit) {
  return pages.filter((p) => p.kind !== "index" && p.status !== "rejected")
    .sort((a, b) => (Number(b.changed) || 0) - (Number(a.changed) || 0)).slice(0, limit);
}

function wikiHome() {
  const pages = recentPages(data?.pages || [], 4);
  if (!pages.length || app.state.mode === "app") return null;
  return h("section", { class: "wk-recent" },
    h("h3", null, "최근 수정한 문서"),
    pages.map((p) => {
      const link = row(p, true);
      link.dataset.key = `wk-recent ${p.path}`;
      return link;
    }));
}

function paintList() {
  if (!data) return;
  const wanted = term.trim().normalize("NFC").toLocaleLowerCase();
  if (!wanted && only === "all") {
    if (list.firstChild !== tree.el || list.childElementCount !== 2) fill(list, tree.el, tree.bound);
    tree.paint();
    return;
  }
  const fits = (p) => (!wanted || String(p.title).normalize("NFC").toLocaleLowerCase().includes(wanted))
    && (only === "all" || only === "recent" || (only === "look" ? needsLook(p) : p.status === "reviewed"));
  let shown = data.pages.filter(fits);
  if (only === "recent") {
    shown = recentPages(shown, RECENT);
  } else {
    shown.sort((a, b) => String(a.title).localeCompare(String(b.title), "ko"));
  }
  if (only !== "all") shown = shown.filter((p) => p.status !== "rejected");
  shown = tree.windowOf(shown, JSON.stringify([wanted, only]));
  const live = shown.filter((p) => p.status !== "rejected");
  const rejected = only === "all" ? shown.filter((p) => p.status === "rejected") : [];
  const heading = (word, n) => h("h2", { class: "wk-group" }, word, h("span", { class: "wk-n" }, num(n)));
  const inGroup = (p, folder) => (folder === "notes" ? p.kind === "note" : p.kind !== "note" && folderOf(p.path) === folder);
  const parts = only === "recent" ? live.map((p) => row(p, true)) : [
    live.filter((p) => folderOf(p.path) === "index").map((p) => row(p)),
    FLAT.map(([folder, word]) => {
      const group = live.filter((p) => inGroup(p, folder));
      return group.length > 0 && [heading(word, group.length), group.map((p) => row(p, folder === "notes"))];
    }),
    rejected.length > 0 && [heading("사용 안 함", rejected.length), rejected.map((p) =>
      h("div", { class: "wk-rejected" }, row(p),
        btn("되살리기", (e) => restore(e.currentTarget, p),
          { kind: "quiet small", attrs: { "data-key": `wk-r ${p.path}`, "aria-label": `${p.title} 되살리기` } })))],
  ].flat(Infinity).filter(Boolean);
  const hits = only === "all" ? hitRows(heading) : [];
  if (parts.length || hits.length) { fill(list, parts, hits); return; }
  const none = searching ? h("p", { class: "help wk-note", role: "status" }, "본문에서 찾는 중…")
    : term.trim()
    ? h("div", { class: "wk-none" }, h("p", { class: "help" }, `'${term.trim()}'에 맞는 문서가 없습니다.`),
      btn("이 이름으로 새 노트 만들기", () => tree.newNote({ title: term.trim() }),
        { kind: "small", glyph: "plus", attrs: { "data-key": "wk-search-new" } }))
    : h("p", { class: "help wk-note" }, !data.pages.length ? "만든 문서가 여기에 나타납니다."
      : only === "look" ? "확인할 문서가 없습니다." : only === "recent" ? "바뀐 문서가 없습니다." : "확정한 문서가 없습니다.");
  fill(list, none);
}

// --- searching the text (design 8) -----------------------------------------------------------------

// From two characters the server looks in the text, after a pause; a reply that is no longer for what is typed is dropped.
function askServer() {
  clearTimeout(searchTimer);
  const order = ++searchSeq, query = term.trim();
  searching = false;
  if (found.q && found.q !== query) found = { q: "", results: [], more: false };
  if ([...query].length < 2 || query.length > 100 || !app.state.project) return;
  searching = true;
  const turn = app.state.turn;
  searchTimer = setTimeout(async () => {
    let reply;
    try {
      reply = await app.api(`${app.base()}/wiki/search?q=${encodeURIComponent(query)}&limit=30`);
    } catch {
      if (order === searchSeq) { searching = false; paintList(); }   // the titles above are still there
      return;
    }
    if (order !== searchSeq || turn !== app.state.turn) return;
    searching = false;
    found = { q: query, results: reply.results || [], more: !!reply.more };
    paintList();
  }, SEARCH_AFTER);
}

// `text` with the first place `needle` occurs marked; compared as NFC and lower case (a Mac types NFD).
function markedText(text, needle) {
  const shown = String(text).normalize("NFC"), low = shown.toLowerCase(), want = String(needle).normalize("NFC").toLowerCase();
  const at = want && low.length === shown.length ? low.indexOf(want) : -1;
  return at < 0 ? [shown] : mark(shown.slice(0, at), shown.slice(at, at + want.length), shown.slice(at + want.length));
}

// The rows the server found beyond the titles: 태그, 본문에서 찾음.
function hitRows(heading) {
  const query = term.trim();
  if (found.q !== query) return [];
  const needle = query.startsWith("#") ? query.slice(1) : query;
  const row = (r) => h("button", { type: "button", class: "wk-row wk-hit", "data-kind": "note", "data-key": `wk-hit ${r.where} ${r.path} ${r.line ?? ""}`,
    "aria-current": page?.path === r.path ? "true" : null, onclick: () => go(r.path) },
  icon("doc", "kind-ico"), h("span", { class: "tk-word" }, "위키 노트 "),
  h("span", { class: "wk-name" }, r.title,
    r.where === "body" && entryOf(r.path)?.folder && h("span", { class: "wk-where" }, folderLabel(entryOf(r.path).folder)),
    r.excerpt && h("span", { class: "wk-where wk-excerpt" }, markedText(plainExcerpt(r.excerpt).text, needle))));
  const group = (where, word) => {
    const rows = found.results.filter((r) => r.where === where);
    return rows.length > 0 && [heading(word, rows.length), rows.map(row)];
  };
  return [group("tag", "태그"), group("body", "본문에서 찾음"),
    group("html", "HTML 문서 속 글자"), group("image", "그림 속 글자"), group("meaning", "뜻이 비슷한 문서"),
    found.more && h("p", { class: "help wk-note" }, "결과가 더 있습니다. 검색어를 더 길게 쓰면 줄어듭니다.")].flat(Infinity).filter(Boolean);
}

// A tag chip in a page: the search box takes it.
function runSearch(value) {
  searchInput.value = value;
  searchInput.dispatchEvent(new Event("input"));
  if (app.state.mode === "app" && page) toList();
  else searchInput.focus({ preventScroll: true });
}

// --- links between pages (design 5) -----------------------------------------------------------------

const linkTools = () => ({ names: data?.names || {}, open: openLink, create: (title) => makeNote(title, true), search: runSearch });

// The set of listed paths, as `resolvePage` wants it.
function knownPages() {
  if (knownFor !== data) { knownFor = data; known = new Set((data?.pages || []).map((p) => p.path.normalize("NFC"))); }
  return known;
}

function openLink(path, heading) {
  if (heading) wantHeading = { path, text: heading, at: Date.now() };
  if (page?.path === path) applyHeading();
  else go(path);
}

// After the page is drawn: the heading a link named, in the reader or the editor.
function applyHeading() {
  if (!wantHeading || !page?.data) return;
  if (wantHeading.path !== page.path || Date.now() - wantHeading.at > 5000) { if (Date.now() - wantHeading.at > 5000) wantHeading = null; return; }
  const { text } = wantHeading;
  wantHeading = null;
  const edit = edits.get(page.path);
  if (edit && edit.view !== "read") {
    const key = linkKey(text);
    const items = outlineFor(unmarked(edit.ed.value()));
    const at = items.find((item) => linkKey(item.text) === key);
    if (at && edit.view === "block") edit.blocks.toLine(at.line);
    else if (at) { if (edit.view === "split") edit.preview.toLine(at.line); edit.ed.gotoLine(at.line); }
    return;
  }
  scrollToHeading(col.querySelector(".wk-scroll"), text);
}

// The folder a note made from a link goes into: the folder of the open page, `노트` from a system folder.
function noteFolder() {
  const dir = page ? page.path.split("/").slice(0, -1).join("/") : "";
  if (dir && !SYSTEM[dir.split("/")[0]]) return dir;
  return data?.folders?.some((f) => f.path === "노트") ? "노트" : "";
}

// A note by title for a link that leads nowhere. `open`: go there (from the reader); the editor stays where it is.
async function makeNote(title, open) {
  const turn = app.state.turn, word = String(title).replace(/\s+/g, " ").trim().slice(0, 120);
  if (!word) return null;
  try {
    const made = await app.api(`${app.base()}/wiki/tree/note`, "POST", { folder: noteFolder(), title: word });
    if (turn !== app.state.turn) return null;
    toast("만들었습니다");
    await load();
    if (open) go(made.path);
    return { path: made.path, title: word };
  } catch (error) {
    if (turn === app.state.turn) toast(error.message || String(error), { ms: 6000 });
    return null;
  }
}

// The headings of a page, for `[[page#`: read once from the page itself.
async function headingsOf(path) {
  const found = await app.api(pageUrl(argOf(path).rest));
  const out = [];
  let fence = false;
  for (const line of withoutFront(found.text).split("\n")) {
    if (/^ {0,3}(```|~~~)/.test(line)) fence = !fence;
    const m = !fence && /^ {0,3}#{1,6}[ \t]+(.{1,200}?)(?:[ \t]+#+)?[ \t]*$/.exec(line);
    if (m) out.push(m[1].trim());
  }
  return out;
}

// --- the keys dialog (design 3.4, 4.2) ---------------------------------------------------------------

const MOD_WORD = /Mac|iPhone|iPad/.test(navigator.platform || "") ? "Cmd" : "Ctrl";
const KEYS_EDIT = [["지금 저장", "S"], ["굵게", "B"], ["기울임", "I"], ["페이지 링크", "K"], ["읽기 ⇄ 편집", "E"],
  ["번호 목록", "Shift+7"], ["글머리 목록", "Shift+8"], ["체크 목록", "Shift+9"], ["제목 1·2·3", "Alt+1·2·3"],
  ["본문", "Alt+0"], ["실행 취소", "Z"], ["다시 실행", "Shift+Z"]].map(([what, key]) => [what, `${MOD_WORD}+${key}`]);
const KEYS_NOTEPAD = MOD_WORD === "Cmd"
  ? [["찾기", "Cmd+F"], ["다음 / 이전 찾기", "Cmd+G / Cmd+Shift+G, F3"], ["바꾸기", "Cmd+Option+F"], ["줄 이동", "Ctrl+G"],
    ["노트 대화 열기 / 입력으로 가기", "Option+Shift+C"], ["대화 넓게 보기", "Option+Shift+E"],
    ["새 노트", "Option+Shift+N"], ["검색으로 가기", "Cmd+O"], ["복사본 만들기", "Cmd+Shift+S"], ["인쇄", "Cmd+P"],
    ["날짜와 시간", "F5 (글 상자), Option+Shift+D"], ["자동 줄 바꿈", "Option+Z"], ["확대 / 축소 / 100%", "Cmd + +, −, 0 · Cmd+휠"]]
  : [["찾기", "Ctrl+F"], ["다음 / 이전 찾기", "F3 / Shift+F3"], ["바꾸기", "Ctrl+H"], ["줄 이동", "Ctrl+G"],
    ["노트 대화 열기 / 입력으로 가기", "Alt+Shift+C"], ["대화 넓게 보기", "Alt+Shift+E"],
    ["새 노트", "Alt+Shift+N"], ["검색으로 가기", "Ctrl+O"], ["복사본 만들기", "Ctrl+Shift+S"], ["인쇄", "Ctrl+P"],
    ["날짜와 시간", "F5 (글 상자), Alt+Shift+D"], ["자동 줄 바꿈", "Alt+Z"], ["확대 / 축소 / 100%", "Ctrl + +, −, 0 · Ctrl+휠"]];
const KEYS_NOTES = [
  "Ctrl+N, Ctrl+T, Ctrl+W는 브라우저의 키라서 askdb가 쓸 수 없습니다. 새 노트는 Alt+Shift+N입니다.",
  "문서가 열려 있는 동안 Ctrl + +/−/0 과 Ctrl + 휠은 문서 글만 키웁니다. 화면 전체는 브라우저 메뉴의 확대/축소로 바꿉니다.",
  "블록 보기에서 전체 선택은 복사용입니다.",
];
const KEYS_BLOCK = [["위 / 아래 블록, 처음 / 끝", "↑ ↓ Home End"], ["블록 고치기", "Enter / F2"], ["블록 닫기", "Esc"],
  ["아래에 블록 추가", `${MOD_WORD}+Enter`], ["블록 지우기", "Delete / Backspace"], ["고치는 중 이전 / 다음 블록", "↑ ↓ (글의 처음 / 끝에서)"],
  ["표: 아래 칸", "Enter"], ["표: 다음 / 이전 칸 (마지막 칸의 Tab은 새 행)", "Tab / Shift+Tab"],
  ["다음 블록 / 문단 나누기, 줄만 바꾸기", "Enter, Shift+Enter"], ["빈 블록 지우기 · 앞 문단과 합치기", "블록 처음에서 Backspace"],
  ["블록(줄) 위 / 아래로 옮기기", "Alt+Shift+↑ ↓"], ["표의 행 / 열 옮기기", "Alt+Shift+↑ ↓ ← →"]];
const KEYS_OTHER = [["넣기 메뉴 (줄 처음에서)", "/"], ["편집 메뉴", "오른쪽 클릭, Shift+F10"], ["브라우저 메뉴 (맞춤법)", "Shift+오른쪽 클릭"],
  ["서식 없이 붙여넣기", `${MOD_WORD}+Shift+V`], ["고른 글을 링크로", "주소 붙여넣기"], ["체크 칸", "[] 뒤에 띄어쓰기"],
  ["다음 목록 항목 / 인용", "Enter"], ["들여쓰기 / 내어쓰기 (문단, 목록)", "Tab / Shift+Tab (Esc 뒤의 Tab은 다음 칸으로 이동)"],
  ["링크 후보 닫기", "Esc"], ["링크 후보 고르기", "↑ ↓ Enter Tab"]];
const KEYS_TREE = [["위 / 아래 행", "↑ ↓"], ["폴더 열기 / 안으로", "→"], ["폴더 닫기 / 위로", "←"], ["처음 / 끝", "Home / End"],
  ["열기", "Enter"], ["이름 바꾸기", "F2"], ["삭제", "Delete"], ["행 메뉴", "Shift+F10"], ["이름으로 찾아가기", "글자 입력"],
  ["검색으로 가기", "/"], ["이 목록", "?"],
  ["이동·삭제 되돌리기 (알림이 보이는 동안)", `${MOD_WORD}+Z`]];

function openKeys() {
  const table = (caption, rows) => h("table", { class: "wk-keys" }, h("caption", null, caption),
    h("tbody", null, rows.map(([what, key]) => h("tr", null, h("th", { scope: "row" }, what), h("td", null, h("kbd", null, key))))));
  const dialog = openDialog({ title: "단축키",
    body: [table("편집", KEYS_EDIT), table("찾기·보기", KEYS_NOTEPAD), KEYS_NOTES.map((line) => h("p", { class: "help" }, line)),
      table("블록 편집", KEYS_BLOCK), table("글 쓸 때", KEYS_OTHER), table("목록", KEYS_TREE),
      table("읽기·넘기기 (대화, 위키, 보고서, 대화 상자)", scrollRows(MOD_WORD === "Cmd"))],
    footer: [btn("닫기", () => dialog.close(), { kind: "primary", attrs: { "data-key": "wk-keys-close" } })] });
}

// One page, from the tree or the list: its sha is read first, so that a change made elsewhere is not overwritten.
async function restore(button, p) {
  const turn = app.state.turn;
  const run = async () => {
    const found = await app.api(pageUrl(argOf(p.path).rest));
    await app.api(pageUrl(argOf(p.path).rest), "POST", { action: "restore", sha: found.sha });
    if (turn !== app.state.turn) return;
    toast(DONE.restore);
    await load();
  };
  try {
    if (button) await busy(button, run); else await run();
  } catch (error) {
    if (turn !== app.state.turn) return;
    if (error.code === "stale") toast(MOVED);
    else app.fail(error);
    load();
  }
}

async function rejectAt(p) {
  const turn = app.state.turn;
  const yes = await confirmDialog({ title: "사용 안 함", ok: "사용 안 함", danger: true,
    text: `'${p.title}'${objectParticle(p.title)} 쓰지 않을까요? 다시 만들지 않으며 질문에도 쓰이지 않습니다.` });
  if (!yes || turn !== app.state.turn) return;
  try {
    const found = await app.api(pageUrl(argOf(p.path).rest));
    await app.api(pageUrl(argOf(p.path).rest), "POST", { action: "reject", sha: found.sha });
    if (turn !== app.state.turn) return;
    toast(DONE.reject);
    await load();
  } catch (error) {
    if (turn !== app.state.turn) return;
    if (error.code === "stale") toast(MOVED);
    else app.fail(error);
    load();
  }
}

// --- the reader ---------------------------------------------------------------------------------

const pageUrl = (segs) => `${app.base()}/wiki/pages/${segs.map(encodeURIComponent).join("/")}`;

function followRoute() {
  const rest = app.state.route?.rest || [];
  const key = rest.join("/");
  grid.classList.toggle("reading", !!key || (app.state.mode === "app" && !!emptyFolder()));
  if (key === (page?.key || "") && col.firstChild) return;  // a poll leaves the reader as it is
  const before = page;
  const inside = main.contains(document.activeElement);  // a link followed from the page itself
  finder.close();
  page = key ? { key, segs: rest, path: relOf(rest), data: null, error: null, sig: undefined, proposed: false } : null;
  for (const [path, edit] of edits) if (path !== page?.path && !pending(edit)) { poke(edit); dispose(edit); edits.delete(path); }
  if (page) {
    const back = parked.get(`${app.state.id} ${page.path}`);
    if (back) { parked.delete(`${app.state.id} ${page.path}`); edits.set(page.path, back); }
    const here = edits.get(page.path);
    if (here) here.aside = false;
  }
  if (page && data) page.sig = JSON.stringify(entryOf(page.path));
  if (page) tree.follow(page.path);  // its folders open, no folder is marked
  paintList();
  paintPage();
  if (page) loadPage(inside && app.state.mode !== "app" ? "wk-title" : undefined);
  if (app.state.mode !== "app") return;
  // On a narrow screen the page covers the list: the keyboard goes with it, and back to the row.
  if (page) main.querySelector("[data-key=wk-back]")?.focus({ preventScroll: true });
  else if (before && !tree.selected()) list.querySelector(`[data-key="${CSS.escape(`wk-p ${before.path}`)}"]`)?.focus();
}

// `quiet`: the page may only have been saved by this window, or not changed at all: it is then not drawn again.
async function loadPage(focus, quiet = false) {
  const wanted = page, turn = app.state.turn;
  if (!wanted) return;
  const order = wanted.order = (wanted.order || 0) + 1;
  const stale = () => turn !== app.state.turn || page !== wanted || wanted.order !== order;
  const before = edits.get(wanted.path), saves = before?.saves;
  let found;
  try {
    found = await app.api(pageUrl(wanted.segs));
  } catch (error) {
    if (stale()) return;
    // listed but gone (deleted in another window): the tree follows at once
    if (error.status === 404 && entryOf(wanted.path)) load(true);
    // an editor (or a page already shown) is never replaced by an error of a later look
    if (wanted.data && (quiet || edits.has(wanted.path))) return;
    Object.assign(wanted, { error, data: null });
    paintPage();
    return;
  }
  if (stale()) return;
  if (found.path && found.path !== wanted.path) wanted.path = found.path;  // an old address, now by its name
  const edit = edits.get(wanted.path);
  // an answer asked for before the last save may hold the text of before it: it says nothing
  const old = !!edit && (edit.sending !== null || edit.moving || (edit === before && edit.saves !== saves));
  if (old && wanted.data) return;
  if (quiet && wanted.data && unchanged(wanted.data, found, edit)) {
    const links = JSON.stringify(wanted.data.backlinks) !== JSON.stringify(found.backlinks);
    Object.assign(wanted.data, found);
    refreshHead();
    if (links) paintInfo();
    return;
  }
  // An edit follows the page: changed elsewhere while nothing was typed it takes that text, else it is a conflict.
  const apply = () => {
    if (stale()) return;
    Object.assign(wanted, { data: found, error: null });
    if (edit && !old && !edit.dead) reconcile(edit, found);
    paintPage();
    if (historyWanted === wanted.path) { historyWanted = ""; openHistory(); }
    if (proposedNote === wanted.path) {
      proposedNote = "";
      if (found.draft && !edits.has(wanted.path)) resume(null).then(() => {
        const made = edits.get(wanted.path);
        if (!made?.ai) return;
        made.aiDepth = made.ed.core.depth();   // the proposal alone: nothing was typed on it yet
        saidProposal(made);
      });
    }
    if (focus) {
      (col.querySelector(`[data-key="${focus}"]`) || col.querySelector("[data-key=wk-title]"))
        ?.focus({ preventScroll: true });
    }
  };
  if (edit) edit.ed.core.later(apply);   // a composition is never cut
  else apply();
}

function unchanged(shown, found, edit) {
  return found.sha === (edit ? edit.sha : shown.sha) && found.stale === shown.stale && found.proposed === shown.proposed
    && (!!edit || !!found.draft === !!shown.draft);
}

function reconcile(edit, found) {
  if (found.sha === edit.sha) return;
  const server = withoutFront(found.text);
  if (!unsaved(edit)) {
    edit.sha = found.sha;
    edit.savedOnce = false;
    edit.unacked = [];
    release(edit);
    if (!same(server, edit.sent)) {
      edit.sent = server;
      ownership(edit, found);
      edit.ed.reset(server);
    }
    return;
  }
  const mine = [edit.sent, ...edit.unacked].find((known) => same(server, known));
  if (mine !== undefined) {   // the body is the one typed on: only the front matter changed, or a reply was lost
    edit.sha = found.sha;
    edit.sent = mine;
    edit.savedOnce = false;
  } else if (edit.hold !== "conflict") conflicted(edit, found, false);
}

function recheck() {
  if (visible && page?.data && !leaving) loadPage(undefined, true);
}

function pageLink({ label, path }) {
  return h("button", { type: "button", class: "wk-link", role: "link", "data-key": `wk-to ${path}`,
    onclick: () => go(path) }, label);
}

// This is one editable fence in the block editor. Keep all rows in one row group because a
// spreadsheet heading can extend into the next row. Clipboard values are always text.
function mergedSheetNode(code) {
  const sheet = readMergedSheet(code);
  if (!sheet) return null;
  const { rows, spans } = sheet;
  const body = h("tbody", null, rows.map((row, r) => h("tr", null, row.map((value, c) => {
    const span = spans.get(r + ":" + c);
    if (span === null) return null;
    return h(r ? "td" : "th", { ...span, scope: !r && !span ? "col" : null }, value);
  }))));
  return h("div", { class: "card wk-sheet" },
    !spans.size && h("p", { class: "help" }, "셀 병합 범위와 내용이 맞지 않아 모든 셀을 표시합니다."),
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "스프레드시트 표" },
      h("table", null, body)));
}

const simpleTable = (align, columns, rows) => {
  const side = (i) => (align[i] === "right" ? "n" : "wrap");
  const card = h("div", { class: "card tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표" }, h("table", null,
      h("thead", null, h("tr", null, columns.map((cell, i) => h("th", { scope: "col", class: side(i) }, cell)))),
      h("tbody", null, rows.map((cells) => h("tr", null, cells.map((cell, i) => h("td", { class: side(i) }, cell))))))));
  checkIn(card);   // the layout gate (tableqa.js)
  return card;
};

// The "표만 새 창에서 보기" links (wikitext.tableLinks). Text still on its way is saved first: the tab is then opened by
// the press itself and given its address once the file is written.
// A long page drawn in parts gets them as its later parts come (numbered again from the first table).
function linkTables(root, path, lines = null) {
  const options = tableOptions(path, lines);
  tableLinks(root, options);
  if (root) onGrown(root, () => tableLinks(root, options));
  return root;
}

const tableOptions = (path, lines) => ({
  lines,
  address: (n) => tableAddress(path, n),
  press(e, n) {
    const link = e.currentTarget, edit = edits.get(path);
    const waiting = !!edit && edit.project === app.state.id && pending(edit);
    // a proposal or a conflict is not saved by this: the saved page is shown, and the window says so
    const stopped = waiting && (held(edit) || edit.hold === "conflict");
    link.setAttribute("href", tableAddress(path, n, stopped));
    if (!waiting || stopped) return;
    e.preventDefault();
    const open = app.openLater("저장한 뒤 표를 엽니다…");
    if (open) saveNow(edit).then((ok) => open(tableAddress(path, n, !ok)));
  },
});

// The keyword choice in a few letters for the table window's address ("" for the default): mode-strength-kinds-cells,
// e.g. "model-high-nw-0". tablewin.js reads it back.
function keywordsWord(prefs) {
  const kinds = Object.keys(prefs.kinds).filter((kind) => prefs.kinds[kind]).join("");
  const word = `${prefs.mode}-${prefs.strength}-${kinds}-${prefs.cells ? 1 : 0}`;
  return word === "auto-normal-nwdt-0" ? "" : word;
}

// Project, page and number stay after the `#`: nothing of them is in a request, and a reload reads the same.
function tableAddress(path, n, unsaved_ = false) {
  const given = new URLSearchParams({ project: app.state.id, page: path, n: String(n) });
  const theme = app.choices().theme;
  if (theme !== "auto") given.set("t", theme);
  const marks = keywordsWord(app.keywords());   // 중요 키워드 색 강조: the window cannot read the choice itself
  if (marks) given.set("k", marks);
  if (unsaved_) given.set("u", "1");
  return `/?table#${given}`;
}

// The headings of a text: parsed when markdown.js reads it whole, else from its lines (wikiview.textOutline).
const outlineFor = (text) => (text.length > WHOLE ? textOutline(text) : outlineOf(markdown.parse(text, { wiki: true })));

// `extra`: {rel, live, onTask, outline: [], grow, reuse}; the headings of the text are added to `extra.outline`.
// A text longer than markdown.js reads at once is read and drawn in parts (wikiview.grow): with `grow` (the 읽기
// view, the preview) the first parts now and the rest later or by 더 보기, else all of them now. Display only.
function renderText(text, refs = new Map(), extra = {}) {
  if (!/\S/.test(text)) return null;
  const rel = extra.rel ?? page?.path ?? "";
  let maps = 0;   // the n of a ```mindmap fence: its place among the top-level mindmap fences of this text
  const ctxOf = (links) => ({
    ...viewHooks({ base: app.base(), rel, live: !!extra.live, onTask: extra.onTask, links: linkTools(), zoom: zoomer }),
    // Apps, SVG, ```chart and ```kpi blocks as the chat shows them (wikiapps.js); an app runs only in 읽기.
    ...faithfulHooks(app, { rel, mode: extra.live ? "edit" : extra.proposal ? "proposal" : "read",
      plain: (code, { lang }) => (lang === "askdb-sheet" && mergedSheetNode(code)) || codeBlock(code, { lang }) }),
    deck: (code) => codeBlock(code),
    diagram: (code, lang) => diagramNode(app, code, !!extra.live, lang),
    schedule: (code, lang, block) => scheduleNode(code, lang, { today: todayLocal(), line: block.line, mode: extra.live ? "edit" : "read",
      open: (target) => { const to = data?.names?.[linkKey(target)]; if (to) openLink(to); else toast("없는 문서입니다"); },
      ...(extra.live && extra.onSchedule ? { edit: extra.onSchedule.edit, undo: extra.onSchedule.undo, source: () => extra.onSchedule.source(block.line) } : {}) }),
    mindmap: (code) => mindmapNode(app, code, { path: extra.proposal ? null : rel || null, n: maps++, live: !!extra.live || !!extra.proposal, reload: () => loadPage(undefined, true) }),
    table: simpleTable,
    fileRef: (value) => {
      const found = value.startsWith(LINK_MARK) && links[Number(value.slice(LINK_MARK.length))];
      return found ? pageLink(found) : null;
    },
  });
  if (typeOf(rel) === "mdx") return renderMdxText(text, refs, extra, rel, ctxOf);
  const parts = partsOf(text);
  if (parts.length > 1) return renderParts(parts, text, refs, extra, rel, ctxOf);
  const { source, links } = marked(text, rel, knownPages());
  const blocks = unlink(markdown.parse(source, { wiki: true }));
  extra.outline?.push(...outlineOf(blocks));
  const node = h("div", { class: "md" }, markdown.render(blocks, ctxOf(links)));
  // a page that is nothing but one document reads as that web page
  if (node.children.length === 1 && node.firstElementChild.classList.contains("wk-html")) node.firstElementChild.classList.add("solo");
  pills(node, refs);
  checkIn(node);   // arrows at a line start (tableqa.js)
  return node;
}

// An `.mdx` note (docs/design-mdx.md §6.3): mdxview.js draws the tree; each Markdown run of it is drawn here, as a
// page always was (links, pictures, callouts, tables), a long run in parts.
function renderMdxText(text, refs, extra, rel, ctxOf) {
  const runNodes = (run, before) => {
    const out = [];
    for (const part of partsOf(run)) {
      const { source, links } = marked(part.text, rel, knownPages());
      const blocks = shiftLines(unlink(markdown.parse(source, { wiki: true })), before + part.line);
      if (extra.outline) for (const item of outlineOf(blocks)) extra.outline.push(item);
      out.push(...markdown.render(blocks, ctxOf(links)));
    }
    for (const node of out) if (node instanceof Element) pills(node, refs);
    return out;
  };
  return renderMdx(text, { runNodes });
}

function renderParts(parts, text, refs, extra, rel, ctxOf) {
  const outline = textOutline(text);
  if (extra.outline) for (const item of outline) extra.outline.push(item);   // not push(...): a long list overflows
  const draw = (part) => {
    const { source, links } = marked(part.text, rel, knownPages());
    const nodes = markdown.render(shiftLines(unlink(markdown.parse(source, { wiki: true })), part.line), ctxOf(links));
    for (const node of nodes) if (node instanceof Element) pills(node, refs);
    return nodes;
  };
  return grow(h("div", { class: "md" }), parts, draw, { whole: !extra.grow, outline, reuse: extra.reuse || null });
}

// "근거": rows as in an answer (design 5.6; the classes of cite.css): the number, the kind, the name that opens the source
// panel, the locator, then the quoted words. Returns the section and what each number points at, so that the
// numbers in the prose can open the same source.
const UNCONFIRMED = /\s*\(근거 문장 미확인\)\s*$/;
const rangeWord = (from, to) => (from ? `${from}${to && to !== from ? `–${to}` : ""}행` : "");
const scrollCalmly = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

function evidence(lines, sources) {
  const used = new Set(), refs = new Map();
  let unconfirmed = 0;
  const open = (source, from, to) => files.openPanel({ source: source.source, path: source.path, from, to });
  const button = (source, range, n) => {
    const [from, to] = range;
    const label = `${source.source}/${source.path}`;
    return h("button", { type: "button", class: "cite-name", "data-key": `wk-ref ${n} ${label} ${rangeWord(from, to)}`.trim(),
      "aria-label": `${label} ${rangeWord(from, to)} 열기`.replace(/\s+/g, " "), onclick: () => open(source, from, to) }, label);
  };
  const refRow = (n, source, range, quote) => {
    const where = range && rangeWord(range[0], range[1]);
    const row = h("li", { class: "cite-item", "data-kind": "doc", tabindex: "-1", "data-key": `wk-ref-item ${n ?? "-"}` },
      h("span", { class: "cite-no", "aria-hidden": n === undefined ? "true" : null },
        n === undefined ? "–" : [h("span", { class: "sr" }, "근거 "), String(n)]),
      h("span", { class: "cite-kind" }, icon("doc", "s14"), "문서"),
      h("div", { class: "cite-main" }, source && button(source, range, n ?? "-"), where && h("span", { class: "cite-loc" }, where)),
      quote && h("div", { class: "cite-body" }, h("p", { class: "cite-text" }, quote)));
    if (n !== undefined && source) refs.set(n, { source, from: range[0], to: range[1], row });
    return row;
  };
  const rangeOf = (value) => {
    const found = /(\d+)(?:\s*[-~–]\s*(\d+))?/.exec(String(value ?? ""));
    return found ? [Number(found[1]), Number(found[2] || found[1])] : [null, null];
  };
  const items = [];
  for (const line of lines) {
    const found = /^\s*(\d+)\.\s+(.*)$/.exec(line);
    if (found) items.push({ n: Number(found[1]), text: found[2] });
    else if (items.length && line.trim()) items[items.length - 1].text += ` ${line.trim()}`;
  }
  const rows = items.map(({ n, text }) => {
    const unsure = UNCONFIRMED.test(text);
    const said = text.replace(UNCONFIRMED, "");
    if (unsure) unconfirmed += 1;
    for (const [i, source] of sources.entries()) {
      const name = `${source.source}/${source.path} `;
      const rest = said.startsWith(name) && /^(\d+)(?:\s*[-~–]\s*(\d+))?행\s*:?\s*(.*)$/.exec(said.slice(name.length));
      if (!rest) continue;
      used.add(i);
      return refRow(n, source, [Number(rest[1]), Number(rest[2] || rest[1])], rest[3]);
    }
    return refRow(n, null, null, said);
  });
  // A page written by hand may name its sources in the front matter only.
  sources.forEach((source, i) => {
    if (!used.has(i) && !items.length) rows.push(refRow(undefined, source, rangeOf(source.lines), ""));
  });
  if (!rows.length) return { node: null, refs };
  // The words that were not found are said once, quietly, not on every row.
  const note = unconfirmed > 0 && h("p", { class: "cite-note" }, icon("info", "s14"),
    `${unconfirmed === items.length ? "모든 근거" : "일부 근거"}가 근거 문장 미확인입니다. 파일과 줄 범위만 표시합니다.`);
  return { refs, node: h("section", { class: "cite-sec wk-evidence", "aria-label": "근거" }, h("h3", { class: "cite-title" }, "근거"),
    h("ul", { class: "cite-list" }, rows), note) };
}

// 근거 numbers in the prose ("[1]") are the pill of an answer when the page's 근거 names a source for them:
// it opens the source panel and brings the row of 근거 into view.
function pills(root, refs) {
  if (!refs.size) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: (node) =>
    (node.parentElement.closest("code, pre, button, a, .md-code, .codebox") ? NodeFilter.FILTER_REJECT
      : /\[\d+\]/.test(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP) });
  const found = [];
  while (walker.nextNode()) found.push(walker.currentNode);
  const pill = (n, ref) => h("button", { type: "button", class: "cite", "data-key": `wk-cite-${n}`, "aria-label": `근거 ${n} 열기`,
    onclick: (event) => {
      event.currentTarget.focus({ preventScroll: true });  // where the focus returns to when the panel closes
      ref.row.scrollIntoView({ block: "center", behavior: scrollCalmly() });
      ref.row.classList.add("hit");
      setTimeout(() => ref.row.classList.remove("hit"), 1600);
      files.openPanel({ source: ref.source.source, path: ref.source.path, from: ref.from, to: ref.to });
    } }, String(n));
  for (const node of found) {
    const parts = node.nodeValue.split(/(\[\d+\])/).map((part) => {
      const n = /^\[(\d+)\]$/.exec(part)?.[1];
      return n && refs.has(Number(n)) ? pill(Number(n), refs.get(Number(n))) : part;
    }).filter((part) => part !== "");
    node.replaceWith(...parts);
  }
}

// The part a person writes ("## 메모") is a box of its own: dashed while it still holds askdb's placeholder only.
const MEMO_HINT = "(사람이 쓰는 곳. askdb는 표시 밖을 건드리지 않습니다.)";

function withMemo(text, refs, growing = false) {
  const lines = text.split("\n");
  const at = memoAt(lines);
  if (at < 0) return renderText(text, refs, { grow: growing });
  const written = lines.slice(at + 1).join("\n").replace(/^(?:[ \t\r]*\n)+|\s+$/g, "");
  const empty = !written || written === MEMO_HINT;
  return [renderText(lines.slice(0, at).join("\n"), refs, { grow: growing }),
    h("section", { class: empty ? "wk-memo blank" : "wk-memo", "aria-label": "메모" }, h("h3", null, "메모"),
      empty ? h("p", { class: "help" }, "아직 쓴 메모가 없습니다. 편집에서 적으면 askdb는 이 부분을 바꾸지 않습니다.")
        : renderText(written, new Map(), { grow: growing }))];
}

const isBlank = (text, title) => !dropTitle(readable(text).split("\n"), title).join("").trim();

// `growing`: a long page is drawn in parts as it is read (the 읽기 view); printing draws it whole.
function pageText(text, title, sources, growing = false) {
  const raw = readable(text).split("\n");
  let lines = dropTitle([...raw], title);
  // An `.mdx` page keeps its line numbers (a parse error names the editor's line): the title becomes blank lines.
  if (typeOf(page?.path ?? "") === "mdx" && lines.length < raw.length) lines = [...Array(raw.length - lines.length).fill(""), ...lines];
  const cut = evidenceRange(lines);
  if (!cut) {
    const { node, refs } = evidence([], sources);
    return [withMemo(lines.join("\n"), refs, growing), node];
  }
  const [start, end] = cut;
  const { node, refs } = evidence(lines.slice(start + 1, end), sources);
  return [renderText(lines.slice(0, start).join("\n"), refs, { grow: growing }), node,
    withMemo(lines.slice(end).join("\n"), new Map(), growing)];
}

// Title, chips, place and date: the top of the page. Nothing typed is in it, so it is redrawn alone after a save.
// On a phone the editing modes give the screen to the text: the head keeps only what a reader of the screen needs (the
// title as a heading, clipped away from view), and 목록 goes to the top row of the bar.
const compactHead = (view) => app.state.mode === "app" && view !== "read";

// The pencil keeps its slot in 읽기 too (invisible and out of the tab order), so nothing moves when the mode changes.
function renameSlot(found, entry, on) {
  const button = iconButton("edit", "제목 바꾸기", () => tree.renamePage(entry || found), { cls: on ? "small" : "small wk-ghost" });
  if (on) button.setAttribute("data-key", "wk-rename");
  else { button.setAttribute("aria-hidden", "true"); button.setAttribute("tabindex", "-1"); button.disabled = true; }
  return button;
}

function headOf(found, entry, view, editable) {
  const compact = compactHead(view);
  const back = !compact && btn("목록", toList, { kind: "quiet small only-app", glyph: "left", attrs: { "data-key": "wk-back" } });
  const title = h("div", { class: "wk-title" },
    h("h2", { tabindex: "-1", "data-key": "wk-title" }, found.title),
    renameSlot(found, entry, view !== "read" && editable),
    KINDS[found.kind] && h("span", { class: "chip edge" }, KINDS[found.kind]),
    // Both marks when both hold: 확정 or AI 초안, and 원본 바뀜.
    chipOf({ ...found, stale: false }), found.stale && found.status !== "rejected" && chipOf(found),
    editable && !entry?.snoozed && dueChip(found, { check: () => setProps({}, "check"),
      change: () => showCycle(), later: snoozeDue }),
    found.from_chat ? h("button", { type: "button", class: "chip edge", "data-key": "wk-fromchat",
      title: "이 노트를 만든 대화를 엽니다", onclick: () => app.go("ask", app.state.id, found.from_chat) }, "대화에서 만든 노트") : null,
    data?.requests?.[page.path] ? h("button", { type: "button", class: "chip edge wk-duechip", "data-key": "wk-reqchip",
      onclick: () => showRequests(page.path) }, `변경 요청 ${num(data.requests[page.path])}`) : null);
  const assist = !compact && app.state.mode === "app" && editable && app.state.status?.ai ? assistButton() : null;
  return h("div", { class: compact ? "wk-head compact" : "wk-head" }, back, crumbs(found.folder ?? entry?.folder ?? ""), assist, title,
    h("p", { class: "wk-meta" }, h("span", { class: "mono", lang: "en", translate: "no" }, `wiki/${page.path}`),
      (entry?.updated || found.updated) && h("span", null, `${entry?.updated || found.updated} 갱신`)));
}

// 주기 바꾸기: the pane is opened at the cycle field.
function showCycle() {
  if (!notechat.shown("info")) notechat.toggle("info");
  info.el.querySelector('[data-key="wk-prop-cycle"]')?.focus();
}

async function snoozeDue() {
  try {
    await app.api(`${app.base()}/wiki/due/snooze`, "POST", { path: page.path });
    await load();
    refreshHead();
    toast("7일 뒤에 다시 알려 드립니다");
  } catch (error) { toast(error.message || String(error)); }
}

function refreshHead() {
  const found = page?.data, old = col.querySelector(".wk-head");
  if (!found || !old) return;
  const edit = edits.get(page.path);
  old.replaceWith(headOf(found, entryOf(page.path), edit?.view || "read", canEdit(found)));
}

// Shown only while the sidebar is the rail: the list is in the sidebar.
const openList = () => btn("목록 열기", () => app.openSide(), { glyph: "sidebar", kind: "only-rail", attrs: { "data-key": "wk-open-list" } });

// The folder chosen in the tree when nothing is in it.
function emptyFolder() {
  const folder = tree.selected();
  return folder && !data?.pages.some((p) => p.folder === folder || p.folder.startsWith(`${folder}/`)) ? folder : null;
}

// What this window has open is never moved or renamed by organising (aijobs.hold): the page shown, and every
// page with an editor kept open (unsaved text, a parked tab).
function holdOpen() {
  const items = [page?.path, ...allEdits().filter((e) => e.project === app.state.id && !e.dead).map((e) => e.path)];
  holdItems("wiki-open", app.state.id, "wiki", { items: [...new Set(items.filter(Boolean))] });
}

function paintPage() {
  holdOpen();
  if (!page) {
    const folder = tree.selected();
    const empty = emptyFolder();
    // On a phone the list covers this column: an empty folder shows it over the list, with a way back.
    const phone = app.state.mode === "app" && !!empty;
    const wasShown = grid.classList.contains("reading");
    grid.classList.toggle("reading", phone);
    fill(col, empty
      ? [phone && h("div", { class: "wk-head" }, btn("목록", () => { tree.clearFolder(); tree.paint(); paintPage(); },
        { kind: "quiet small only-app", glyph: "left", attrs: { "data-key": "wk-back" } })),
      emptyState({ glyph: "folder", title: folderLabel(folder), text: "비어 있습니다. 새 노트를 만들거나 문서를 여기로 옮기세요.",
        actions: [openList(), btn("새 노트", () => tree.newNote({ folder }), { kind: "primary", glyph: "plus", attrs: { "data-key": "wk-empty-new" } }),
          btn("AI에게 초안 시키기", () => assistNew({ folder }), { glyph: "spark", attrs: { "data-key": "wk-empty-ai" } })] })]
      : [emptyState({ glyph: "book", title: "문서를 열거나 새 노트를 만드세요",
        text: "직접 쓴 노트와 자료에서 정리한 문서를 서로 연결할 수 있습니다.",
        actions: [openList(), btn("새 노트", () => tree.newNote({ folder: folder || undefined }),
          { kind: "primary", glyph: "plus", attrs: { "data-key": "wk-empty-new" } }),
        btn("AI에게 초안 시키기", () => assistNew({ folder: folder || undefined }), { glyph: "spark", attrs: { "data-key": "wk-empty-ai" } })] }), wikiHome()]);
    col.classList.remove("editing");
    layout();
    if (phone && !wasShown) col.querySelector("[data-key=wk-back]")?.focus({ preventScroll: true });
    else if (!phone && wasShown && app.state.mode === "app" && tree.selected() === null) list.querySelector(".wk-trow[tabindex='0']")?.focus({ preventScroll: true });
    return;
  }
  const back = btn("목록", toList, { kind: "quiet small only-app", glyph: "left",
    attrs: { "data-key": "wk-back" } });
  const { data: found, error } = page;
  const entry = entryOf(page.path);
  if (!found) {
    fill(col, h("div", { class: "wk-head" }, back, crumbs(entry?.folder ?? ""),
      h("div", { class: "wk-title" }, h("h2", null, entry?.title || folderName(stemOf(page.path))))),
    h("div", { class: "wk-scroll" }, error ? [callout("warn", h("p", { class: "message" }, error.message)),
      h("div", { class: "row" }, btn("다시 보기", () => { page.error = null; paintPage(); loadPage(); },
        { kind: "small", attrs: { "data-key": "wk-again" } }))] : skeleton()));
    layout();
    return;
  }
  const edit = edits.get(page.path) || null;
  const view = edit?.view || "read";
  const editable = canEdit(found);
  col.classList.toggle("editing", view !== "read");
  col.classList.toggle("split", view === "split" || paired(edit));
  const headBox = headOf(found, entry, view, editable);
  const bar = barOf(found, edit, view, editable);

  const draft = found.status === "draft" && found.origin !== "human" && found.kind !== "index";
  const proposed = found.stale && typeof found.proposed === "string" ? found.proposed : null;
  const note = draft && callout("info", [
    h("p", null, "AI가 자료에서 정리한 초안입니다. 근거를 확인한 뒤 확정하세요."),
    entry?.body === "listed" && h("p", null, "검증을 통과하지 못해 자료 문장을 그대로 나열했습니다."),
  ]);
  const changed = found.stale && found.status !== "rejected" && h("div", { class: "callout warn" }, icon("warn"),
    h("div", { class: "body" },
      h("p", { class: "head" }, "이 문서를 쓴 뒤 원본 자료가 바뀌었습니다."),
      proposed === null && h("p", null, "비교할 새 초안이 없습니다. 근거를 확인하고, 필요하면 위키를 다시 만드세요."),
      proposed !== null && h("div", { class: "row" },
        btn(page.proposed ? "새 초안 접기" : "새 초안 보기", () => { page.proposed = !page.proposed; paintPage(); },
          { kind: "small", attrs: { "data-key": "wk-proposed", "aria-expanded": String(page.proposed) } }),
        act("accept", "새 초안으로 바꾸기", { kind: "small" }),
        act("keep", "그대로 두기", { kind: "small" }))));

  if (view !== "read") {
    // the editor is moved into the new work area (a page drawn again after a save, too): the text box keeps the
    // keyboard, the caret and the scroll it had
    const box = edit.ed.box, typing = document.activeElement === box;
    const kept = [box.selectionStart, box.selectionEnd, box.selectionDirection, box.scrollTop];
    const finding = finder.el.contains(document.activeElement) ? document.activeElement : null;
    fill(col, headBox, bar, finder.el, workOf(edit, view), footOf(edit, found));
    finding?.focus({ preventScroll: true });
    paintNotes(edit);
    paintEdit(edit);
    if (typing && box.isConnected) {
      box.focus({ preventScroll: true });
      box.setSelectionRange(kept[0], kept[1], kept[2]);
      box.scrollTop = kept[3];
    }
    if (view === "split") edit.preview.now(unmarked(edit.ed.value()));
    else if (view === "block") edit.blocks.paint();
    else refreshOutline(edit);
    layout();
    paintInfo();
    applyHeading();
    findAgain();
    return;
  }

  let review = null;
  const actions = found.kind === "index" ? []
    : found.status === "rejected" ? [act("restore", "되살리기")]
      : [found.kind !== "note" && btn("사용 안 함", (e) => reject(e.currentTarget), { kind: "quiet wk-away", attrs: { "data-key": "wk-reject" } }),
        found.status === "reviewed" ? act("unreview", "확정 취소")
          : (review = act("review", "확정", { kind: "primary", glyph: "tick" }))];
  const shown = edit ? edit.ed.value() : found.text;
  if (edit) edit.nodes.notes = h("div", { class: "wk-notes" });
  const finding = finder.el.contains(document.activeElement) ? document.activeElement : null;
  fill(col, headBox, bar, finder.el,
    h("div", { class: "wk-scroll wk-prose", tabindex: "0", role: "region", "aria-label": "위키 페이지 내용", "data-keyscroll": "", "data-scroll": `wk-read ${page.path}`, "data-key": "wk-read" },
      edit?.nodes.notes,
      draftNotice(found),
      note, changed,
      h("div", { class: "wk-read-body" },   // the page's text: what the zoom scales
        found.kind === "note" && isBlank(shown, found.title)
          ? h("div", { class: "wk-blank" }, h("p", { class: "help" }, "아직 쓴 내용이 없습니다."),
            editable && btn("편집", () => setView(lastMode), { glyph: "edit", attrs: { "data-key": "wk-edit-empty" } }))
          : pageText(shown, found.title, found.sources || [], true),
        proposed !== null && page.proposed && h("section", { class: "wk-proposed", "aria-label": "새 초안" },
          h("h3", null, "새 초안"), pageText(proposed, found.title, found.sources || [], true)))),
    footRead(shown, actions));
  linkTables(col.querySelector(".wk-read-body"), page.path);
  finding?.focus({ preventScroll: true });
  if (edit) { edit.nodes.review = review; paintEdit(edit); paintNotes(edit); }
  layout();
  paintInfo();
  applyHeading();
  findAgain();
}

// 위키 / 폴더 / …: each folder is a button that shows it in the tree.
function crumbs(folder) {
  const parts = folder ? folder.split("/") : [];
  const item = (label, onclick, key) => h("li", null, h("button", { type: "button", class: "wk-crumb", "data-kind": "folder",
    "aria-label": `폴더 ${label}`, onclick, "data-key": key }, icon("folder", "kind-ico s14"), h("span", { class: "tk-name" }, label)));
  return h("nav", { class: "wk-crumbs", "aria-label": "위치" }, h("ol", null,
    item("위키", toList, "wk-crumb-root"),
    parts.map((_, i) => {
      const path = parts.slice(0, i + 1).join("/");
      return item(folderName(path), () => showFolder(path), `wk-crumb ${path}`);
    })));
}

function showFolder(path) {
  if (app.state.mode === "app" && page) toList();  // the list is under the page
  app.openSide();
  tree.reveal(path, { select: true, own: true });
}

// --- changing a page ----------------------------------------------------------------------------

const act = (action, label, options = {}) => btn(label, (e) => send(e.currentTarget, action),
  { ...options, attrs: { "data-key": `wk-${action}` } });

async function send(button, action) {
  const wanted = page, turn = app.state.turn;
  if (!wanted?.data) return;
  const edit = edits.get(wanted.path);
  if (edit && !(await saveNow(edit, { auto: false }))) {
    toast(held(edit) ? "AI 제안을 먼저 저장하거나 되돌리세요." : "저장하지 못한 글이 있어 할 수 없습니다.");
    return;
  }
  if (turn !== app.state.turn || page !== wanted || !wanted.data) return;
  const sha = edit ? edit.sha : wanted.data.sha;   // the action is for the saved text
  try {
    await busy(button, () => app.api(pageUrl(wanted.segs), "POST", { action, sha }));
  } catch (error) {
    if (turn !== app.state.turn) return;
    if (error.code === "stale") toast(MOVED);
    else app.fail(error);
    await loadPage();
    load();
    return;
  }
  if (turn !== app.state.turn) return;
  if (edit) edit.savedOnce = false;
  toast(DONE[action]);
  if (action === "accept" || action === "keep") wanted.proposed = false;
  await loadPage(NEXT_FOCUS[action] || "wk-title");
  load();
}

async function reject(button) {
  const title = page?.data?.title;
  if (!title) return;
  const wanted = page;
  const yes = await confirmDialog({ title: "사용 안 함", ok: "사용 안 함", danger: true,
    text: `'${title}'${objectParticle(title)} 쓰지 않을까요? 다시 만들지 않으며 질문에도 쓰이지 않습니다.` });
  if (yes && page === wanted) send(button, "reject");
}

// --- editing (design 3, 4.3, 6.2-6.4) -----------------------------------------------------------------
//
// An edit is {path, project, view: read|block|edit|split, sha, ed (the editor), blocks (the block view of it), preview,
// owned, block0, error, outline, nodes, timers} and what autosave knows of it: `sent` (the text the file has, as this
// window last read or wrote it), `opened` (the text when the edit began), `sending`/`flight` (a save under way),
// `since` (when the oldest unsaved change was made), `hold` (null | conflict | sync | offline | refused | ai: why the
// timer does not save), `draftAt`/`hasDraft`. It lives in `edits` from the first click on 편집 until its page is left
// with everything saved.

// No page is too long to edit (wiki_limits): only the safety ceiling and a limit the person set refuse a save.
const canEdit = (found) => found.kind !== "index" && found.status !== "rejected";
const pageUrlAt = (project, path) => `${app.base(project)}/wiki/pages/${argOf(path).rest.map(encodeURIComponent).join("/")}`;
const draftUrl = (edit) => `${app.base(edit.project)}/wiki/drafts/${edit.path.split("/").map(encodeURIComponent).join("/")}`;
const allEdits = () => [...edits.values(), ...parked.values()];
// The text as it will be once an open table cell is closed; whether it differs from the file; whether it is in danger.
const unsaved = (edit) => edit.blocks.settled() !== edit.sent;
const pending = (edit) => edit.sending !== null || unsaved(edit);
const current = (edit) => edit.project === app.state.id && page?.path === edit.path && edits.get(edit.path) === edit;
const same = (a, b) => String(a).replace(/\n+$/, "") === String(b).replace(/\n+$/, "");

const pad2 = (n) => String(n).padStart(2, "0");
const clock = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
const dayClock = (d) => `${d.getMonth() + 1}월 ${d.getDate()}일 ${clock(d)}`;
function whenOf(value) {
  const d = typeof value === "number" ? new Date(value < 1e12 ? value * 1000 : value) : new Date(String(value ?? ""));
  return Number.isNaN(d.getTime()) ? null : d;
}

const MARKER_LINE = /^[ \t]*<!--[ \t]*askdb:auto\b.*-->[ \t]*$/gm;
// askdb's marker lines are not drawn; they become empty lines, so that the lines still count as in the text.
const unmarked = (text) => text.replace(MARKER_LINE, "");

// The text between the marker lines as the server compares it (block_sha): line ends trimmed, edge breaks off.
function blockOf(text) {
  const lines = String(text).replace(/\r\n?/g, "\n").split("\n");
  const start = lines.findIndex((line) => line.startsWith("<!-- askdb:auto:start"));
  if (start < 0) return null;
  const end = lines.findIndex((line, i) => i > start && line.trimEnd() === "<!-- askdb:auto:end -->");
  if (end < 0) return null;
  return lines.slice(start + 1, end).map((line) => line.trimEnd()).join("\n").replace(/^\n+|\n+$/g, "");
}

function newEdit(found, view, { text = null, sha = found.sha, hold: held = null, ai = false } = {}) {
  const path = page.path, body = withoutFront(found.text);
  // a text the parser gives up on has no blocks to pick (a draft or a proposal may be one): the source is opened
  if (view === "block" && tooBigToDraw(text ?? body)) view = "edit";
  const edit = { path, project: app.state.id, title: found.title, view, sha, error: null, outline: [], nodes: {}, timers: {},
    sent: body, opened: body, sending: null, flight: null, sendingKept: false, slow: false, since: 0, savedAt: null,
    saves: 0, savedOnce: false, unsettled: false, hold: null, holdWhy: "", holdShort: "", holdText: null, tries: 0,
    triedAt: 0, adopted: 0, unacked: [], force: false, restore: false, ai, asked: false, aiDepth: 0, touched: false, aside: false,
    moving: false, deleting: false, dead: false, draftAt: null, hasDraft: !!found.draft, dropping: null, erasing: new Set() };
  if (held) edit.hold = held;
  ownership(edit, found);
  edit.ed = createEditor({
    title: found.title, describedby: "wk-edit-help", text: body, mdx: typeOf(path) === "mdx",
    upload: (file) => app.api(`${app.base(edit.project)}/wiki/assets`, "POST", file),
    uploadDoc: (file) => app.api(`${app.base(edit.project)}/wiki/html`, "POST", file),
    imagePath: (name) => imagePath(edit.path, name),
    onChange: (info) => {
      if (info.reset) Object.assign(edit, { ai: false, asked: false });   // another text: the proposal is not in it
      changed(edit, info.value);
      edit.blocks.changed(info);
      if (edit.pair) mirrorLater(edit);
    },
    onCaret: (line) => { if (edit.view === "split") edit.preview?.mark(line); if (edit.ed) paintEdit(edit); },   // not while being made
    zoom: () => zoomer.value(),
    date: () => insertDate(edit),
    image: { atCaret: () => !!edit.images?.atCaret(), fromCaret: (anchor) => !!edit.images?.fromCaret(anchor) },
    links: {
      pages: () => data?.pages || [], names: () => data?.names || {}, ambiguous: () => data?.ambiguous || [],
      headings: (path) => (path ? headingsOf(path) : Promise.resolve(null)),
      make: (title) => makeNote(title, false), self: () => edit.path,
    },
  });
  // the lines go with the preview only when the text may hold 근거 (tableLinks): a long text is not split for nothing
  edit.preview = createPreview({ render: (value) => linkTables(renderEditing(edit, value, true), edit.path,
    /^##\s+근거\s*$/m.test(value) ? value.split("\n") : null), onLine: (line, target) => takeBlocks(edit, line, target) });
  edit.blocks = createBlocks({ ed: edit.ed, render: (value) => renderEditing(edit, unmarked(value)),
    onTask: (line) => edit.ed.toggleTask(line) });
  edit.images = createImages(pictureHost(edit));
  edit.images.attach(edit.blocks.el);
  edit.images.attach(edit.preview.el);
  createComfort({ ed: edit.ed, blocks: edit.blocks });
  edit.ed.box.addEventListener("scroll", () => { if (edit.view === "split") edit.preview.follow(edit.ed.box); });
  edit.ed.box.setSelectionRange(0, 0);
  edit.ed.setWrap(wrap);
  if (text !== null && text !== body) {
    edit.ed.core.applyDoc({ at: 0, del: body, ins: text, before: [0, 0], after: [0, 0] }, { mark: ai ? proposalMark(edit) : null });
  }
  edits.set(path, edit);
  return edit;
}

// Whether askdb still owns the block between the marker lines, and what it held when the page was read.
function ownership(edit, found) {
  edit.block0 = blockOf(found.text);
  edit.owned = !!found.built && found.origin !== "human" && edit.block0 !== null;
}

function dispose(edit) {
  edit.dead = true;
  for (const timer of Object.values(edit.timers)) clearTimeout(timer);
  edit.images.destroy();
  edit.preview.destroy();
  edit.blocks.destroy();
}

function discard(edit) {
  clearTimeout(edit.timers.draft);
  if (edit.hasDraft) dropDraft(edit);
  if (edits.get(edit.path) === edit) edits.delete(edit.path);
  const key = `${edit.project} ${edit.path}`;
  if (parked.get(key) === edit) parked.delete(key);
  dispose(edit);
}

function setView(value) {
  const found = page?.data;
  if (!found) return;
  const edit = edits.get(page.path);
  edit?.images.close();
  if (edit) edit.pair = false;
  if (value === "read") {
    if (edit) { edit.blocks.close(); edit.view = "read"; flush(edit, { leaving: false }); }
    paintPage();
    col.querySelector("[data-key=wk-edit]")?.focus({ preventScroll: true });
    return;
  }
  if (!canEdit(found)) return;
  let next = value === "split" && !canSplit ? "edit" : value;
  if (!edit && found.draft) { askDraft(found, next); return; }
  lastMode = next;
  // A text the parser gives up on has no blocks to pick: the source is opened.
  if (next === "block" && tooBigToDraw(edit ? edit.ed.value() : withoutFront(found.text))) {
    next = "edit";
    if (!noBlocks()) toast("문서가 커서 마크다운으로 엽니다.");
  }
  const was = edit?.view;
  const now = edit || newEdit(found, next);
  now.view = next;
  paintPage();
  focusEditor(now, was);
}

// An `.mdx` note has no block view (docs/design-mdx.md D10): the textarea writes what was typed, nothing re-writes it.
const noBlocks = (path = page?.path) => typeOf(path) === "mdx";
const tooBigToDraw = (text, path = page?.path) => noBlocks(path) || text.length > WHOLE
  || markdown.parse(unmarked(text), { wiki: true })[0]?.pre === true;

// The keyboard into the editor of the view in use.
function focusEditor(edit, was = null) {
  if (edit.view === "block") edit.blocks.focus();
  else if (was === "block") edit.ed.show();
  else edit.ed.focus();
}

// A page with a draft behind it: nothing is sent or deleted until the person has chosen (design 6.4).
let askingDraft = false;
async function askDraft(found, next) {
  if (askingDraft) return;
  askingDraft = true;
  const wanted = page;
  const at = whenOf(found.draft.at);
  const choice = await new Promise((resolve) => {
    let picked = "cancel";
    const pick = (value) => () => { picked = value; dialog.close(); };
    const dialog = openDialog({
      title: "저장하지 못한 글",
      body: h("p", null, `저장하지 못한 글이 있습니다${at ? ` (${dayClock(at)})` : ""}.`),
      footer: [btn("이어서 쓰기", pick("resume"), { kind: "primary", attrs: { "data-key": "wk-ask-resume" } }),
        btn("버리기", pick("drop"), { attrs: { "data-key": "wk-ask-drop" } }),
        btn("취소", pick("cancel"), { attrs: { autofocus: true, "data-key": "wk-ask-cancel" } })],
      onClose: () => resolve(picked),
    });
  }).finally(() => { askingDraft = false; });
  if (page !== wanted || !wanted.data?.draft) return;
  if (choice === "resume") await resume(null);
  else if (choice === "drop") {
    if (await throwDraft(null)) setView(next);
  }
}

const toggleMode = () => setView(edits.get(page.path)?.view && edits.get(page.path).view !== "read" ? "read" : lastMode);

// What 읽기 · 편집 · 나란히 looks like. 나란히 is not offered on a phone; on a narrow desktop pane it is off, and says why:
// the radio stays reachable (aria-disabled, not disabled), a help line shows while it is focused, hovered or tapped,
// and the same words are its description for a screen reader.
let helpTimer = 0;
const splitHelp = () => col.querySelector("#wk-split-help");
function showSplitHelp(on, for_ = 0) {
  const help = splitHelp();
  clearTimeout(helpTimer);
  if (!help) return;
  help.hidden = !on;
  if (on && for_) helpTimer = setTimeout(() => { help.hidden = true; }, for_);
}

function modeSeg(view) {
  const source = noBlocks();   // MDX: 읽기 · 원문 · 나란히 (no block view)
  const items = (source ? [["read", "읽기"], ["edit", "원문"], ["split", "나란히"]] : [["read", "읽기"], ["block", "편집"], ["edit", "마크다운"], ["split", "나란히"]])
    .filter(([value]) => value !== "split" || app.state.mode !== "app");
  const off = !canSplit;
  const seg = h("fieldset", { class: "wk-modes" }, h("legend", { class: "sr" }, "보기 방식"),
    h("div", { class: "seg" }, items.map(([value, word]) => {
      const split = value === "split";
      const input = h("input", { type: "radio", name: "wk-mode", value, checked: view === value,
        "aria-disabled": split && off ? "true" : null, "aria-describedby": split && off ? "wk-split-help" : null,
        "data-key": value === "block" || (source && value === "edit") ? "wk-edit" : `wk-mode-${value}`,
        onchange: (e) => {
          if (split && !canSplit) {   // refused: the radio of the mode in use is checked again, and the reason shown
            e.currentTarget.checked = false;
            e.currentTarget.closest(".seg").querySelector(`input[value=${view}]`).checked = true;
            showSplitHelp(true, 6000);
            return;
          }
          setView(value);
        } });
      if (split) {
        input.addEventListener("focus", () => { if (!canSplit) showSplitHelp(true); });
        input.addEventListener("blur", () => showSplitHelp(false));
      }
      const tip = split && off ? SPLIT_TIP : source && value === "edit" ? "MDX 노트는 원문으로 편집합니다" : null;
      const label = h("label", { title: tip, "data-tip": tip }, input, h("span", null, word));
      if (split) {
        label.addEventListener("pointerenter", () => { if (!canSplit) showSplitHelp(true); });
        label.addEventListener("pointerleave", () => { if (document.activeElement !== input) showSplitHelp(false); });
      }
      return label;
    })));
  return [seg, h("p", { class: "wk-modehelp", id: "wk-split-help", hidden: true }, SPLIT_TIP)];
}

function barOf(found, edit, view, editable) {
  if (edit) edit.nodes = {};
  const compact = compactHead(view);
  const modes = editable && modeSeg(paired(edit) ? "split" : view);
  let state = null;
  if (edit) state = edit.nodes.state = h("span", { class: "wk-state" });   // silent: `said` tells what matters
  const writing = !!edit && view !== "read", source = view === "edit" || view === "split";
  const more = iconButton("more", "더 보기", (e) => openMenu(e.currentTarget, [
    { label: "찾기", icon: "search", hint: `${MOD_WORD}+F`, key: "wk-menu-find", onSelect: () => finder.open("find", findSeed()) },
    ...(editable ? [{ label: "바꾸기", icon: "edit", hint: MOD_WORD === "Cmd" ? "Cmd+Option+F" : "Ctrl+H", key: "wk-menu-replace",
      onSelect: openReplace }] : []),
    { label: "문서 양식", icon: "doc", key: "wk-writing", onSelect: () => formats.open(app, { path: page.path }).catch(app.fail) },
    { label: "줄 이동", icon: "list-ol", hint: "Ctrl+G", key: "wk-menu-goto", onSelect: openGoto },
    ...(writing ? [{ label: "날짜와 시간", icon: "plus", hint: "F5", key: "wk-menu-date", onSelect: () => insertDate(edit) }] : []),
    ...(writing && source ? [{ label: "자동 줄 바꿈", check: true, checked: wrap, hint: "Alt+Z", key: "wk-menu-wrap", onSelect: toggleWrap }] : []),
    ...(found.kind !== "index" ? [{ label: "복사본 만들기", icon: "copy", hint: `${MOD_WORD}+Shift+S`, key: "wk-menu-copy", onSelect: copyPage }] : []),
    ...(editable && found.kind !== "index" && !found.built ? [{ label: typeOf(page.path) === "mdx" ? "마크다운으로 바꾸기" : "MDX로 바꾸기",
      icon: "edit", key: "wk-menu-convert", onSelect: () => tree.convertPage(entryOf(page.path) || { ...page.data, path: page.path }) }] : []),
    ...(data?.has_guide ? [{ label: "가이드 준수 점검", icon: "check", key: "wk-guide-check",
      onSelect: () => guideCheck(app, { current: found.kind !== "index" ? found.path : "", open: go, changed: afterCheck }) }] : []),
    { label: "인쇄", icon: "print", hint: `${MOD_WORD}+P`, key: "wk-menu-print", onSelect: printPage },
    { label: "PDF로 저장", icon: "down", key: "wk-menu-pdf", onSelect: pdfPage },
    { label: "공유…", icon: "export", key: "wk-menu-share", onSelect: sharePage },
    ...(found.kind !== "index" ? [{ label: "마인드맵 만들기", icon: "mindmap", key: "wk-menu-mindmap",
      onSelect: () => mindmapjobs.createFrom(app, { type: "notes", paths: [page.path] }, { what: `노트 '${found.title}'`, title: found.title }) }] : []),
    ...(editable && found.kind !== "index" ? [{ label: "받은 파일로 변경 요청…", icon: "up", key: "wk-menu-request",
      onSelect: () => requestFromFile(app, page.path, { changed: afterCheck }) }] : []),
    ...(found.kind !== "index" ? [{ label: "그림·HTML 속 글자…", icon: "image", key: "wk-menu-readtext",
      onSelect: () => openReadText(app, page.path, edit ? edit.ed.value() : page.data.text).catch((error) => toast(error.message || String(error))) }] : []),
    ...(found.kind !== "index" ? [{ label: "템플릿으로 저장…", icon: "copy", key: "wk-menu-template",
      onSelect: () => saveAsTemplate(app, page.path, page.data.title) }] : []),
    "sep",
    ...(edit && compact ? [{ label: "제목 바꾸기", icon: "edit", key: "wk-rename-menu", onSelect: () => tree.renamePage(entryOf(page.path) || page.data) }] : []),
    ...(edit && view !== "read" ? [{ label: "고치기 전으로", icon: "undo", key: "wk-revert", disabled: edit.ed.value() === edit.opened,
      onSelect: () => replaceText(edit, edit.opened) }] : []),
    ...(found.kind !== "index" ? [{ label: "이전 버전", icon: "history", key: "wk-history", onSelect: openHistory }, "sep"] : []),
    { label: "단축키", icon: "help", hint: "?", key: "wk-keys", onSelect: openKeys },
    ...(found.kind !== "index" ? ["sep", { label: "삭제", icon: "trash", key: "wk-menu-delete", danger: true,
      onSelect: () => tree.deletePage(found) }] : [])]), { cls: "small" });
  more.setAttribute("data-key", "wk-more");
  more.setAttribute("aria-haspopup", "menu");
  const assist = (compact || app.state.mode !== "app") && editable && app.state.status?.ai ? assistButton() : null;
  if (compact) {
    // One row `‹ 목록 · save state`, then the mode and 정보 · ⋯.
    const back = btn("목록", toList, { kind: "quiet small only-app", glyph: "left", attrs: { "data-key": "wk-back" } });
    return [h("div", { class: "wk-bar wk-top" }, back, h("span", { class: "wk-current" }, found.title), state, assist),
      h("div", { class: "wk-bar" }, modes, h("span", { class: "grow" }), notechat.opener(), infoButton(toggleInfo), more)];
  }
  const parts = [modes, formats.button(app, () => ({ path: page.path }), "wk-writing-open")];
  parts.push(state, h("span", { class: "grow" }), shareChip(app, page.path, () => sharePage("link")));
  parts.push(assist, notechat.opener(), infoButton(toggleInfo), more);
  return h("div", { class: "wk-bar" }, parts);
}

// The page bar's button; it says so when a proposal waits for this note.
function assistButton() {
  const ready = assistAt(page.path) === "ready";
  const word = ready ? "AI 제안 도착" : "AI에게 시키기";
  const ask = () => askAI();
  if (app.state.mode !== "app") return btn(word, ask, { kind: ready ? "small primary" : "small", glyph: "spark", attrs: { "data-key": "wk-ai" } });
  const button = iconButton("spark", word, ask, { cls: ready ? "small wk-ai-ready" : "small" });
  button.setAttribute("data-key", "wk-ai");
  return button;
}

function workOf(edit, view) {
  edit.nodes.notes = h("div", { class: "wk-notes" });
  if (view === "block") edit.ed.stage(edit.blocks.el);
  else { edit.blocks.close(); edit.ed.stage(null); }
  return h("div", { class: "wk-work", "data-view": paired(edit) ? "split" : view }, edit.nodes.notes,
    h("div", { class: "wk-panes" }, paired(edit) && mirrorOf(edit), edit.ed.el, view === "split" && edit.preview.el));
}

// 나란히 edits on both sides. There is one text box: the side clicked takes it. The source on the left (view "split")
// has the drawn page beside it; the page on the right (view "block" with `pair`) has the source beside it, read-only,
// drawn from the text as it will be saved (a short table row completed only to open a cell is not shown). A side is
// taken only after an IME composition has ended, and only on the page it was clicked on.
const paired = (edit) => !!edit && edit.pair === true && edit.view === "block";

function mirrorOf(edit) {
  if (!edit.mirror) {
    // not a second text box: one text node, so that a click's offset in it is the offset in the text
    const box = h("div", { class: "wk-text", tabindex: "0", role: "textbox", "aria-readonly": "true", "aria-multiline": "true",
      "data-key": "wk-mirror", "aria-label": `${edit.title} 문서 내용 (누르면 여기서 편집)` });
    box.addEventListener("click", () => takeSource(edit));
    box.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); takeSource(edit); } });
    edit.mirror = { box, el: h("div", { class: "wk-ed wk-pair" }, h("div", { class: "wk-editor" }, box)) };
  }
  edit.mirror.el.classList.toggle("nowrap", !wrap);
  paintMirror(edit);
  return edit.mirror.el;
}

function paintMirror(edit) {
  const box = edit.mirror?.box;
  if (!box || !paired(edit) || edit.dead) return;
  const text = edit.blocks.settled();
  if (box.textContent === text) return;
  const top = box.scrollTop;
  box.textContent = text;
  box.scrollTop = top;
}

// After the change is done (a cell opened in a short row first completes it, then says it is only for the cell).
function mirrorLater(edit) {
  if (edit.mirrorFrame) return;
  edit.mirrorFrame = requestAnimationFrame(() => { edit.mirrorFrame = 0; paintMirror(edit); });
}

// The page on the right was clicked: it takes the text box, at the block (or table cell) clicked.
function takeBlocks(edit, line, target) {
  if (edit.view !== "split" || !current(edit)) return;
  if (tooBigToDraw(edit.ed.value())) { edit.ed.gotoLine(line); return; }
  const cell = target?.closest?.("td, th"), row = cell?.closest("tr");
  edit.ed.core.later(() => {
    if (edit.view !== "split" || !current(edit) || edit.dead) return;
    const top = edit.ed.box.scrollTop;
    edit.images.close();
    edit.pair = true;
    edit.view = "block";
    paintPage();
    edit.mirror.box.scrollTop = top;
    edit.blocks.open(line, cell && row ? { row: row.rowIndex, col: cell.cellIndex } : {});
  });
}

// The source on the left was clicked: it takes the text box, with the caret (or selection) where it was clicked.
function takeSource(edit) {
  if (!paired(edit) || !current(edit)) return;
  const box = edit.mirror.box, top = box.scrollTop, sel = getSelection(), node = box.firstChild;
  const offset = (at, n) => (at === node ? n : at === box && n > 0 ? box.textContent.length : 0);
  let from = 0, to = 0;
  if (node && sel.rangeCount && box.contains(sel.anchorNode)) {
    const range = sel.getRangeAt(0);
    from = offset(range.startContainer, range.startOffset);
    to = offset(range.endContainer, range.endOffset);
  }
  edit.ed.core.later(() => {
    if (!paired(edit) || !current(edit) || edit.dead) return;
    edit.images.close();
    edit.pair = false;
    edit.view = "split";
    paintPage();   // the block is closed: the text is as the left side showed it
    const ed = edit.ed.box, n = ed.value.length;
    ed.focus({ preventScroll: true });
    ed.setSelectionRange(Math.min(from, n), Math.min(to, n));
    ed.scrollTop = top;
  });
}

function footOf(edit, found) {
  edit.nodes.hint = h("p", { class: "wk-hint", id: "wk-edit-help", role: "status" });
  edit.nodes.count = h("span", { class: "wk-count" });
  return h("div", { class: "wk-foot wk-foot-edit" }, edit.nodes.hint, edit.nodes.count, zoomButton(),
    // 확정 stays on the desktop foot; on a phone it is in 읽기 only (design 4.1).
    found.status === "reviewed" ? act("unreview", "확정 취소", { kind: "only-desktop" })
      : (edit.nodes.review = act("review", "확정", { kind: "primary only-desktop", glyph: "tick" })));
}

// The reader's foot: the counts and the zoom, then the page's actions.
function footRead(text, actions) {
  const body = withoutFront(text);
  return h("div", { class: "wk-foot wk-foot-read" }, h("span", { class: "wk-count" }, `${num(body.length)}자 · ${num(linesOf(body))}행`),
    zoomButton(), actions);
}

function linesOf(value) {
  let lines = 1;
  for (let at = value.indexOf("\n"); at >= 0; at = value.indexOf("\n", at + 1)) lines++;
  return lines;
}

// `100%` in the foot: a press puts the zoom back. Not there when the browser cannot zoom a part of a page.
function zoomButton() {
  if (!canZoom()) return null;
  return btn(zoomer.word(), () => zoomer.reset(), { kind: "quiet small wk-zoomnow",
    attrs: { "data-key": "wk-zoom-reset", "aria-label": `확대 ${zoomer.word()}, 100%로` } });
}

function paintZoom() {
  for (const button of col.querySelectorAll(".wk-html-pct")) {
    button.textContent = zoomer.word();
    button.setAttribute("aria-label", `확대 ${zoomer.word()}, 100%로`);
  }
  for (const button of col.querySelectorAll("[data-key=wk-zoom-reset]")) {
    button.textContent = zoomer.word();
    button.setAttribute("aria-label", `확대 ${zoomer.word()}, 100%로`);
  }
}

// 설정 › 위키 › 노트 크기 제한: null (제한 없음, the default) or characters; the listing says it (limits.edit).
const sizeLimit = () => (Number.isSafeInteger(data?.limits?.edit) ? data.limits.edit : null);
const CEILING = 100_000_000;   // bytes of one note (wiki_limits.CEILING): a text longer in characters is surely over
const ceiling = () => (Number.isSafeInteger(data?.limits?.ceiling) ? data.limits.ceiling : CEILING);
const overLimit = (n, limit) => `노트 길이(${num(n)}자)가 설정한 노트 크기 제한(${num(limit)}자)을 넘어 저장하지 않았습니다. `
  + "설정 › 위키에서 제한을 바꾸거나 노트를 나누세요. 입력한 글은 그대로 있고 임시 보관됩니다.";
const SIZE_REFUSED = new Set(["노트 크기 제한을 넘었습니다", "안전 한도를 넘었습니다", "크기 제한을 넘었습니다"]);
const OVER_CEILING = "노트가 안전 한도 100 MB를 넘어 저장하지 않았습니다. 노트를 나누세요. 입력한 글은 이 창에 그대로 있습니다.";
const HINT_OWN = "표시 밖만 고쳤습니다. AI 초안은 계속 갱신됩니다.";
const HINT_TOOK = `AI가 쓴 부분을 고쳤습니다. 이제 askdb는 이 문서를 덮어쓰지 않습니다. 되돌리면(${/Mac|iPhone|iPad/.test(navigator.platform || "") ? "Cmd" : "Ctrl"}+Z) 다시 갱신됩니다.`;
const GONE = "문서가 없어졌습니다. 내 글을 복사해 새 노트에 붙이세요.";

function stateOf(edit) {
  if (edit.sending !== null && edit.slow) return ["저장 중…", "saving"];
  if (edit.hold) {
    const word = { sync: "동기화가 끝나면 저장합니다", offline: "저장하지 못했습니다 · 다시 시도 중",
      conflict: "저장 멈춤 · 다른 곳에서 바뀌었습니다", refused: `저장 멈춤 · ${edit.holdShort}`, ai: "AI 제안 확인 중 · 저장 전" }[edit.hold];
    const kept = edit.draftAt ? ` · 임시 보관 ${clock(edit.draftAt)}` : edit.hold === "offline" ? " · 이 창에만 있습니다" : "";
    return [word + kept, edit.hold === "sync" || edit.hold === "ai" ? "wait" : "error"];
  }
  return pending(edit) ? ["고치는 중…", "pending"] : ["저장됨", "saved"];
}

// The counts walk the whole text: a long one is counted a moment after the typing stops (longer for a longer text),
// not on every key. Display only: nothing of the text waits for them.
const COUNT_NOW = 100_000, UNACKED_LONG = 1_000_000;
const countDelay = (n) => Math.min(1500, Math.max(150, Math.round(n / 20_000)));

// The words around the editor: the save state, the counts and the hint. The state runs on every change; the counts
// and the hint too while the text is short (see COUNT_NOW).
function paintEdit(edit) {
  const n = edit.nodes;
  if (n.state) {
    const [word, tone] = stateOf(edit);
    if (n.state.textContent !== word) n.state.textContent = word;
    n.state.setAttribute("data-tone", tone);
    if (tone === "saved" && edit.savedAt) n.state.setAttribute("title", `${clock(edit.savedAt)}에 저장`);
    else n.state.removeAttribute("title");
  }
  if (!n.count && !n.hint) return;
  clearTimeout(edit.timers.count);
  const length = edit.ed.core.length?.() ?? edit.ed.value().length;
  if (length <= COUNT_NOW) paintCounts(edit);
  else edit.timers.count = setTimeout(() => { if (!edit.dead) paintCounts(edit); }, countDelay(length));
}

function paintCounts(edit) {
  const n = edit.nodes, value = edit.ed.value();
  if (n.count) {
    const lines = linesOf(value), caret = edit.view === "read" ? null : edit.ed.caret();
    const where = caret ? `줄 ${num(caret.line)}, 열 ${num(caret.col)} · ` : "";
    const picked = caret?.selected ? ` (${num(caret.selected)}자 선택)` : "";
    const bare = edit.view === "read" ? 0 : (value.match(/!\[\s*(?:\|\d+)?\s*\]\(/g) || []).length;
    // with a limit set (설정 › 위키) the count says it; without one there is none to say
    const limit = sizeLimit();
    n.count.classList.toggle("warn", limit !== null && value.length > limit * 0.9);
    const chars = limit !== null ? `${num(value.length)} / ${num(limit)}자` : `${num(value.length)}자`;
    n.count.textContent = `${where}${chars}${picked} · ${num(lines)}행${bare ? ` · 대체 글이 없는 그림 ${num(bare)}개` : ""}`;
  }
  if (n.hint) {
    const next = !edit.owned ? (edit.ai && page?.data?.status === "reviewed" && current(edit) ? HINT_AI : "")
      : blockOf(value) === edit.block0 ? HINT_OWN : HINT_TOOK;
    if (n.hint.textContent !== next) n.hint.textContent = next;
  }
}

// The notices above the text: why nothing is saved, a 확정 page being edited, an error. Drawn again only when what
// they say changes, so that a button in them keeps the keyboard.
function paintNotes(edit, focus = false) {
  const box = edit.nodes.notes;
  if (!box) return;
  const reviewed = !edit.ai && edit.touched && current(edit) && page.data?.status === "reviewed";
  const erasing = edit.erasing.size && pending(edit) ? edit.erasing.size : 0;
  const stuck = [...heldPictures.values()].filter((item) => item.project === edit.project);
  const shown = JSON.stringify([edit.hold, edit.holdWhy, reviewed, edit.error?.message || "", erasing, stuck]);
  if (box.dataset.shown !== shown) {
    box.dataset.shown = shown;
    const small = (label, run, key, kind = "small") => btn(label, run, { kind, attrs: { "data-key": key } });
    const copy = () => small("내 글 복사", () => copyText(edit.ed.value(), null, "복사했습니다"), "wk-copy-mine");
    const stop = {
      conflict: () => callout("warn", [
        h("p", { class: "message" }, "그 사이 문서가 바뀌어 저장하지 않았습니다. 입력한 글은 그대로 있습니다."),
        h("div", { class: "row" }, small("차이 보기", () => showConflict(edit), "wk-diff"), copy(),
          small("최신 내용 불러오기", () => takeLatest(edit), "wk-latest"),
          small("내 글로 덮어쓰기", () => overwrite(edit), "wk-overwrite"))]),
      sync: () => callout("info", h("p", { class: "message" }, "동기화 중이라 저장을 기다립니다. 끝나면 저장합니다.")),
      offline: () => callout("warn", [
        h("p", { class: "message" }, "서버에 닿지 않아 저장하지 못했습니다. 입력한 글은 이 창에 그대로 있습니다."),
        h("div", { class: "row" }, small("다시 시도", () => retry(edit), "wk-retry-save"), copy())]),
      refused: () => callout("warn", [h("p", { class: "message" }, edit.holdWhy), h("div", { class: "row" }, copy())]),
      ai: () => callout("info", [h("p", { class: "message" }, "AI 제안이 들어 있습니다. 확인한 뒤 저장하세요."),
        h("div", { class: "row" }, small("저장", () => saveKey(edit), "wk-save", "small primary"),
          small("되돌리기", () => undoProposal(edit), "wk-ai-undo"))]),
    }[edit.hold];
    fill(box, [stop?.(),
      reviewed && callout("info", [h("p", { class: "message" }, "확정 문서를 고치고 있습니다. 고친 글은 확정 상태로 바로 저장됩니다."),
        h("div", { class: "row" }, act("unreview", "확정 취소", { kind: "small" }),
          small("고치기 전으로", () => replaceText(edit, edit.opened), "wk-revert-note"))]),
      erasing && callout("info", h("p", { class: "message" }, `저장하면 원본 그림 ${num(erasing)}개를 지웁니다.`)),
      stuck.length && heldCallout(edit, stuck),
      edit.error && errorCallout(edit.error)].filter(Boolean));
  }
  if (focus && box.firstChild) {
    box.firstChild.setAttribute("tabindex", "-1");
    box.firstChild.focus({ preventScroll: false });
  }
}

function repaint(edit) {
  paintEdit(edit);
  paintNotes(edit);
}

function changed(edit, value) {
  if (edit.dead) return;
  edit.draftAt = null;
  plan(edit);
  repaint(edit);
  edit.images?.changed();
  if (finder.isOpen() && current(edit)) {
    clearTimeout(findTimer);
    findTimer = setTimeout(findAgain, 150);
  }
  // a text without askdb's marker lines is not searched through for them on every key
  if (edit.view === "split") edit.preview.schedule(value.includes("askdb:auto") ? unmarked(value) : value);
  else if (edit.view === "edit" || edit.view === "block") {
    clearTimeout(edit.timers.outline);
    // a long text is read for its headings a moment after the typing stops, longer for a longer one
    edit.timers.outline = setTimeout(() => refreshOutline(edit), value.length > 20000 ? Math.max(400, 2 * countDelay(value.length)) : 150);
  }
}

// The schedule blocks (scheduleview.js) change the note through the editor's one history: `edit(line, make)` finds the fence
// that opens at document line `line` in the text as it is now, lets `make(body)` give {at, del, ins} over its body, and
// applies that as one change (one undo, the draft and the leave guard as for typing). In the block view an open text
// window is closed first (blocks.scripted).
function scheduleTools(edit) {
  const lost = () => toast("글이 바뀌어 다시 그렸습니다.");
  return {
    edit(line, make) {
      let ok = false;
      const run = (at) => {
        const v = edit.ed.value(), from = offsetOfLine(v, at);
        const open = /^(`{3,}|~{3,})[ \t]*(?:kanban|timeline)[ \t]*$/i.exec(v.slice(from, lineEnd(v, from)));
        if (!open) { lost(); return; }
        const start = lineEnd(v, from) + 1;
        let end = v.length;
        for (let i = start; i <= v.length;) {
          const stop = lineEnd(v, i), close = /^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$/.exec(v.slice(i, stop));
          if (close && close[1][0] === open[1][0] && close[1].length >= open[1].length) { end = Math.max(start, i - 1); break; }
          if (stop >= v.length) { if (v.endsWith("\n")) end = Math.max(start, v.length - 1); break; }
          i = stop + 1;
        }
        const body = start > v.length ? "" : v.slice(start, end);
        const change = make(body);
        if (!change) return;
        const a = start + change.at;
        ok = edit.ed.core.applyDoc({ at: a, del: change.del, ins: change.ins, before: [a, a], after: [a, a] });
        if (!ok) lost();
      };
      edit.ed.core.later(() => (edit.view === "block" ? edit.blocks.scripted(line, run) : run(line)));
      return ok;
    },
    undo: (redo) => { if (edit.view === "block") edit.blocks.history(redo); else edit.ed.core.later(() => (redo ? edit.ed.core.redo() : edit.ed.core.undo())); },
    source: (line) => { if (edit.view === "block") edit.blocks.open(line); else edit.ed.gotoLine(line); },
  };
}

// The leading h1 that repeats the title is not drawn, as in 읽기; its lines stay (blank) so that line numbers hold.
// Only the head of the text is looked at: a long one is not split into lines for it.
function blankTitle(value, title) {
  const head = /^(?:[^\S\n]*\n)*[^\n]*/.exec(value)[0];
  const lines = head.split("\n"), kept = dropTitle([...lines], title);
  return kept.length < lines.length ? "\n".repeat(lines.length - kept.length) + value.slice(head.length + 1) : value;
}

// The preview's drawing (and the block view's), which also gives the outline of the text it drew. `growing`: the
// preview draws a long text in parts, keeping the parts it already drew that did not change.
function renderEditing(edit, value, growing = false) {
  const outline = [];
  value = blankTitle(value, (page?.path === edit.path && page.data?.title) || edit.title);
  const node = renderText(value, new Map(), { rel: edit.path, live: true, outline, grow: growing,
    reuse: growing ? edit.preview?.el.querySelector(".wk-grow") : null,
    onTask: (line) => (edit.view === "block" ? edit.blocks.task(line) : edit.ed.toggleTask(line)),
    onSchedule: scheduleTools(edit) }) || h("div", { class: "md" });
  edit.outline = outline;
  paintOutline(edit);
  return node;
}

function refreshOutline(edit) {
  edit.outline = outlineFor(unmarked(edit.ed.value()));
  paintOutline(edit);
}

const paintOutline = (edit) => {
  if (page?.path === edit.path && edit.view !== "read") info.paintOutline(outlineItems(edit));
};

const outlineItems = (edit) => edit.outline.map((item) => ({ ...item, go: () => {
  if (edit.view === "block") { edit.blocks.toLine(item.line); return; }
  if (edit.view === "split") edit.preview.toLine(item.line);
  edit.ed.gotoLine(item.line);
} }));

// The 읽기 view's outline: the headings drawn, and every heading of a long page drawn in parts (its part is drawn
// when its row is pressed).
function domOutline() {
  const items = [];
  for (const md of col.querySelectorAll(".wk-scroll .md")) {
    const long = grownOutline(md);
    if (long) {
      for (const item of long) items.push({ ...item, go: () => {
        reach(md, item.line, Infinity);
        const node = md.querySelector(`[data-line="${item.line}"]`);
        node?.scrollIntoView({ block: "start", behavior: scrollCalmly() });
      } });
      continue;
    }
    for (const node of md.querySelectorAll(":is(h1,h2,h3,h4)")) {
      if (node.closest(".md") !== md) continue;
      items.push({ level: Number(node.tagName[1]), text: node.textContent, go: () => node.scrollIntoView({ block: "start", behavior: scrollCalmly() }) });
    }
  }
  return items;
}

// --- the info pane and the size of the page ---------------------------------------------------------------

function paintInfo() {
  const found = page?.data;
  if (!found) return;
  const edit = edits.get(page.path);
  comments.show(page.path);
  info.paintOutline(edit && edit.view !== "read" ? outlineItems(edit) : domOutline());
  info.paintLinks(found.backlinks || []);
  info.paintProps({ page: found, editable: canEdit(found), aliases: found.aliases || [], tags: found.tags || [],
    sources: Array.isArray(found.sources) ? found.sources.length : found.sources,
    owners: [...new Set((data?.pages || []).map((p) => p.owner).filter(Boolean))].sort() });
  paintWhy(why, found);   // 이 문서는 왜 있나 (a page a guide wrote)
  notechat.pageChanged();
}

// 속성 are saved at once; the sha the page now has comes back with the reply.
async function setProps(changes, action = "props") {
  const wanted = page, found = page?.data;
  if (!found) return;
  const edit = edits.get(wanted.path);
  try {
    if (edit) await saveNow(edit);
    const reply = await app.api(pageUrlAt(app.state.id, wanted.path), "POST",
      { action, sha: edit ? edit.sha : found.sha, ...changes });
    if (edit) { edit.sha = reply.sha; edit.saves++; edit.savedOnce = false; }
    const fresh = await app.api(pageUrlAt(app.state.id, wanted.path));
    if (page !== wanted) return;
    Object.assign(found, { sha: fresh.sha, aliases: fresh.aliases, tags: fresh.tags, updated: fresh.updated,
      owner: fresh.owner, review_days: fresh.review_days, checked: fresh.checked, due: fresh.due });
    // changed elsewhere in between: the sha is taken only for the body the editor knows
    if (edit && same(withoutFront(fresh.text), edit.sent)) edit.sha = fresh.sha;
    else if (edit) edit.ed.core.later(() => reconcile(edit, fresh));
    refreshHead();
    paintInfo();
    load();
  } catch (error) {
    if (error.code === "stale") { toast(MOVED); loadPage(); } else toast(error.message || String(error), { ms: 6000 });
  }
}

// Docked when the pane has room (1000 px; 1160 beside the preview), else opened over the right edge.
function layout() {
  notechat.pageChanged();   // the sidebar follows the page (it may also change how much room the note has)
  const width = main.clientWidth - notechat.taken();
  if (!width) return;
  const desktop = app.state.mode === "desktop";
  const edit = page ? edits.get(page.path) : null;
  const split = edit?.view === "split" || paired(edit);
  canSplit = desktop && width >= 880;
  docked = false;   // 정보 lives in the note sidebar (notechat.js)
  if (docked || !page?.data) infoOpen = false;
  main.setAttribute("data-info", !page?.data ? "closed" : docked ? "docked" : infoOpen ? "open" : "closed");
  const opener = col.querySelector("[data-key=wk-info-open]");
  if (opener) {
    opener.hidden = docked;
    opener.setAttribute("aria-expanded", String(notechat.shown("info")));
  }
  const radio = col.querySelector("input[name=wk-mode][value=split]");
  if (radio) {
    const label = radio.closest("label");
    if (canSplit) {
      radio.removeAttribute("aria-disabled");
      radio.removeAttribute("aria-describedby");
      label.removeAttribute("title");
      label.removeAttribute("data-tip");
      showSplitHelp(false);
    } else {
      radio.setAttribute("aria-disabled", "true");
      radio.setAttribute("aria-describedby", "wk-split-help");
      label.setAttribute("title", SPLIT_TIP);
      label.setAttribute("data-tip", SPLIT_TIP);
    }
  }
  if (split && !canSplit) { edit.pair = false; edit.view = "edit"; paintPage(); }
}

function toggleInfo() {
  notechat.toggle("info");
}

function closeInfo(focus) {
  infoOpen = false;
  layout();
  if (focus) col.querySelector("[data-key=wk-info-open]")?.focus({ preventScroll: true });
}

// --- autosave (design wiki autosave §1-§4) ---------------------------------------------------------------
//
// The timer's save is the `save` action with `auto`. It reads `blocks.settled()` and touches neither the text box nor
// an open block, so it may run during a composition. Only `saveNow` settles the box first.

function hold(edit, kind, { why = "", short = "", text = null } = {}) {
  const before = edit.hold;
  Object.assign(edit, { hold: kind, holdWhy: why, holdShort: short, holdText: text });
  if (before !== kind && said) {
    said.textContent = { sync: "동기화가 끝나면 저장합니다", offline: "저장하지 못했습니다. 다시 시도합니다.",
      conflict: "다른 곳에서 바뀌어 저장을 멈췄습니다.", refused: why, ai: "AI 제안이 들어 있습니다. 확인한 뒤 저장하세요." }[kind] || "";
  }
}

function release(edit) {
  if (!edit.hold) return;
  clearTimeout(edit.timers.retry);
  Object.assign(edit, { hold: null, holdWhy: "", holdShort: "", holdText: null, tries: 0 });
}

function arm(edit, wait = Math.max(0, Math.min(SAVE_AFTER, edit.since + SAVE_MOST - Date.now()))) {
  clearTimeout(edit.timers.save);
  edit.timers.save = setTimeout(() => autosave(edit), wait);
}

// What is to be done about the text as it is now.
function plan(edit) {
  clearTimeout(edit.timers.draft);
  if (!unsaved(edit)) {
    clearTimeout(edit.timers.save);
    edit.since = 0;
    edit.asked = false;
    if (edit.hold && edit.hold !== "conflict") release(edit);
    if (edit.hasDraft && edit.sending === null) dropDraft(edit);
    return;
  }
  edit.since ||= Date.now();
  if (current(edit) && page.data?.status === "reviewed") edit.touched = true;
  if (edit.hold === "ai" && !held(edit)) release(edit);
  else if (!edit.hold && held(edit)) { clearTimeout(edit.timers.save); hold(edit, "ai"); }
  if (!edit.hold) { arm(edit); return; }
  edit.timers.draft = setTimeout(() => putDraft(edit), DRAFT_AFTER);
  // a refused text is not sent again; a changed one is tried
  if (edit.hold === "refused" && edit.holdText !== null && edit.blocks.settled() !== edit.holdText) arm(edit);
  if (edit.hold === "offline" && Date.now() - edit.triedAt > 2000) {
    clearTimeout(edit.timers.retry);
    edit.timers.retry = setTimeout(() => retry(edit), 300);
  }
}

const movingAway = (edit) => edit.moving || (!!leaving && (edit.path === leaving || edit.path.startsWith(`${leaving}/`)));

function autosave(edit) {
  if (edit.dead || edit.sending !== null || ["conflict", "ai", "sync", "offline"].includes(edit.hold)) return;
  if (edit.ed.uploading() || movingAway(edit)) { arm(edit, 1000); return; }   // the text holds a placeholder
  if (unsaved(edit)) doSave(edit, { auto: true });
}

// The next try after a sync, or with the server out of reach.
function retry(edit) {
  clearTimeout(edit.timers.retry);
  if (edit.dead || edit.sending !== null || (edit.hold !== "sync" && edit.hold !== "offline")) return;
  if (edit.ed.uploading() || movingAway(edit)) { edit.timers.retry = setTimeout(() => retry(edit), 1000); return; }
  if (!unsaved(edit)) { release(edit); repaint(edit); return; }
  doSave(edit, { auto: true });
}

function retryOffline() {
  for (const edit of allEdits()) if (edit.hold === "offline") retry(edit);
}

// Why the server would refuse a text, before it is sent.
function refusal(text) {
  const limit = sizeLimit();
  if (limit !== null && text.length > limit) return { why: overLimit(text.length, limit), short: "노트 크기 제한을 넘었습니다" };
  if (text.length > ceiling()) return { why: OVER_CEILING, short: "안전 한도를 넘었습니다" };
  if (!/\S/.test(text)) return { why: "빈 문서는 저장하지 않습니다.", short: "빈 문서" };
  if (/^---\n(?=[A-Za-z_]+:|\{)[\s\S]*?\n---[ \t]*(?:\n|$)/.test(text)) {
    return { why: "본문 맨 앞에 문서 정보(---) 블록을 넣을 수 없습니다.", short: "문서 정보(---)로 시작합니다" };
  }
  return null;
}

// One save at a time for an edit: a second call gets the one under way.
function doSave(edit, how = {}) {
  if (edit.sending !== null) return edit.flight;
  edit.flight = push(edit, how);
  return edit.flight;
}

async function push(edit, how) {
  if (!unsaved(edit)) return true;
  // The one gate of every write of the typed text: a model's proposal goes to the file only after the person has
  // pressed 저장 (or 덮어쓰기) on it. Timers, leaving, hiding and closing all come through here.
  if (edit.dead || edit.deleting || edit.ed.uploading() || held(edit)) return false;
  const text = edit.blocks.settled();
  const bad = refusal(text);
  if (bad) {
    if (edit.hold !== "refused" || edit.holdWhy !== bad.why) hold(edit, "refused", { ...bad, text });
    edit.holdText = text;
    clearTimeout(edit.timers.draft);
    edit.timers.draft = setTimeout(() => putDraft(edit), DRAFT_AFTER);
    repaint(edit);
    return false;
  }
  if (edit.hold === "refused" && text === edit.holdText) return false;
  const request = { action: "save", sha: edit.sha, text, auto: !!how.auto, settle: !!how.settle, keep: true,
    first: !edit.savedOnce, force: edit.force, restore: edit.restore, ai: edit.ai,
    ...(edit.restore && edit.version ? { version: edit.version } : {}) };
  // sent so that it arrives even if the page goes away meanwhile, when the browser allows that size
  const kept = keepable(request, text);
  clearTimeout(edit.timers.save);
  clearTimeout(edit.timers.retry);
  Object.assign(edit, { sending: text, sendingKept: kept, slow: false, error: null, triedAt: Date.now() });
  edit.timers.slow = setTimeout(() => { edit.slow = true; paintEdit(edit); }, 400);
  repaint(edit);
  let reply = null, problem = null;
  try {
    reply = await app.api(pageUrlAt(edit.project, edit.path), "POST", request, { keepalive: kept });
  } catch (error) {
    problem = error;
  }
  if (problem?.code === "stale" && !edit.dead) return staled(edit, text, how);   // `sending` stays: no second save
  clearTimeout(edit.timers.slow);
  Object.assign(edit, { sending: null, slow: false });
  if (edit.dead) return false;
  if (problem) { notSaved(edit, problem, text); return false; }
  saved(edit, text, reply, how, request.ai);
  return true;
}

function saved(edit, text, reply, how, proposal) {
  const stopped = edit.hold;
  release(edit);
  Object.assign(edit, { sha: reply.sha, sent: text, saves: edit.saves + 1, savedOnce: true, savedAt: new Date(), since: 0,
    unacked: [], adopted: 0, force: false, restore: false, version: null, unsettled: !how.settle, draftAt: null });
  if (proposal) { Object.assign(edit, { ai: false, asked: false }); edit.ed.core.unmark(); }
  if (stopped && said) said.textContent = "다시 저장됩니다";
  if (edit.hasDraft) dropDraft(edit);
  if (current(edit) && page.data) Object.assign(page.data, { sha: reply.sha, text, draft: null });
  edit.erasing.clear();
  reapPictures(edit);
  plan(edit);
  if (unsaved(edit)) arm(edit, 500);   // typed while it was on its way
  repaint(edit);
  if (reply.listed || how.settle) afterSave(edit);
  retire(edit);
}

function notSaved(edit, error, text) {
  if (error.code === "busy") {   // a sync runs; the server kept the text as a draft
    hold(edit, "sync");
    Object.assign(edit, { hasDraft: true, draftAt: new Date() });
    edit.timers.retry = setTimeout(() => retry(edit), SYNC_RETRY);
  } else if (!error.status || error.status >= 500) {
    hold(edit, "offline");
    // the reply may be all that was lost; of a long note only the last text is held (memory)
    edit.unacked = text.length > UNACKED_LONG ? [text] : [...edit.unacked.slice(-4), text];
    edit.timers.retry = setTimeout(() => retry(edit), OFFLINE_RETRY[Math.min(edit.tries, OFFLINE_RETRY.length - 1)]);
    edit.tries += 1;
    edit.timers.draft = setTimeout(() => putDraft(edit), DRAFT_AFTER);
  } else {
    // the server's words as they are (a note over the limit or the ceiling: 413 too_large); nothing is cut
    const gone = error.status === 404, big = error.code === "too_large";
    const why = gone ? GONE : error.message;
    hold(edit, "refused", { why, short: big ? "크기 제한을 넘었습니다" : why, text: gone ? null : text });
    edit.timers.draft = setTimeout(() => putDraft(edit), DRAFT_AFTER);
  }
  repaint(edit);
}

// The page changed since its sha was read. When its body is one this window sent (a reply was lost) or the one typed
// on (properties, 확정, a build that stamped it) the sha is taken and the save goes on; else the person chooses.
async function staled(edit, text, how) {
  let found = null, problem = null;
  try {
    found = await app.api(pageUrlAt(edit.project, edit.path));
  } catch (error) {
    problem = error;
  }
  clearTimeout(edit.timers.slow);
  Object.assign(edit, { sending: null, slow: false });
  if (edit.dead) return false;
  if (problem) { notSaved(edit, problem, text); return false; }
  const server = withoutFront(found.text);
  const mine = [edit.sent, text, ...edit.unacked].find((known) => same(server, known));
  if (mine !== undefined && edit.adopted < 3) {
    Object.assign(edit, { sha: found.sha, sent: mine, unacked: [], adopted: edit.adopted + 1, savedOnce: false,
      saves: edit.saves + 1, hasDraft: true, drafted: null });   // the server kept the refused text
    if (current(edit) && page.data) Object.assign(page.data, found);
    release(edit);
    plan(edit);
    repaint(edit);
    if (current(edit)) refreshHead();
    return unsaved(edit) ? doSave(edit, how) : true;
  }
  conflicted(edit, found);
  Object.assign(edit, { hasDraft: true, draftAt: new Date(), drafted: null });   // the server kept it
  repaint(edit);
  return false;
}

function conflicted(edit, found, focus = true) {
  clearTimeout(edit.timers.save);
  clearTimeout(edit.timers.retry);
  hold(edit, "conflict");
  if (current(edit) && page.data) Object.assign(page.data, found);
  putDraft(edit);
  paintEdit(edit);
  paintNotes(edit, focus);
}

// Everything written, an open cell settled first. True when nothing is unsaved afterwards.
function saveNow(edit, how = {}) {
  return new Promise((resolve) => edit.ed.core.later(async () => {
    edit.blocks.settle();   // a bar typed in an open table cell is escaped before it is sent
    if (how.hand && edit.ai && edit.hold !== "conflict") {   // the person's own press
      edit.asked = true;
      if (edit.hold === "ai") release(edit);
    }
    for (let round = 0; round < 4 && !edit.dead; round++) {
      if (edit.sending !== null) { await edit.flight; continue; }
      // a model's proposal is saved by the person's own press only
      if (!unsaved(edit) || edit.hold === "conflict" || held(edit)) break;
      if (!(await doSave(edit, { auto: true, ...how }))) break;
    }
    resolve(!pending(edit));
  }));
}

// The page is being left: `leaving` asks the server to bring search and answers up to date now.
function flush(edit, { leaving: left }) {
  return saveNow(edit, { settle: left }).then((ok) => { if (ok && left) poke(edit); return ok; });
}

// Everything saved already, but not yet searched: the same body again writes nothing and asks for the index.
function poke(edit) {
  if (!edit.unsettled || edit.hold || edit.sending !== null || unsaved(edit)) return;
  edit.unsettled = false;
  app.api(pageUrlAt(edit.project, edit.path), "POST", { action: "save", sha: edit.sha, text: edit.sent, auto: true, settle: true })
    .catch(() => {});
}

// The window is hidden or going: nothing is settled (the page may be frozen next), the text is sent as it will be.
function flushOut(edit) {
  if (edit.dead || edit.sending !== null || !unsaved(edit) || edit.hold === "conflict") return;
  // a held proposal is not saved by closing the window: what was typed on it is kept as a draft
  if (held(edit)) { if (!edit.draftAt) putDraft(edit, true); return; }
  if (!edit.ed.uploading()) doSave(edit, { auto: true, settle: true });
}

// Whether closing the window now would lose something typed.
function atRisk(edit) {
  if (edit.ed.uploading()) return true;
  if (!pending(edit)) return false;
  if (edit.hold && edit.hold !== "sync") return true;
  if (edit.sending === null) return true;
  return !edit.sendingKept || edit.blocks.settled() !== edit.sending;
}

function onUnload(e) {
  let warn = false;
  for (const edit of allEdits()) {
    flushOut(edit);
    warn = atRisk(edit) || warn;
  }
  if (!warn) return;
  e.preventDefault();
  e.returnValue = "";
}

// Ctrl+S: save now, and say so.
function saveKey(edit) {
  if (edit.ed.uploading()) { toast("그림을 올리는 중입니다. 끝난 뒤에 저장하세요."); return; }
  saveNow(edit, { auto: false, settle: true, hand: true }).then((ok) => {
    if (ok) { poke(edit); toast(DONE.edit); } else if (edit.hold) paintNotes(edit, true);
  });
}

// An edit that no page shows and that has nothing left to save.
function retire(edit) {
  if (current(edit) || pending(edit) || edit.dead) return;
  const kept = `${edit.project} ${edit.path}`;
  if (edits.get(edit.path) === edit) edits.delete(edit.path);
  else if (parked.get(kept) === edit) parked.delete(kept);
  else return;
  poke(edit);
  dispose(edit);
  if (data && visible) paintList();
}

// The page as the server has it now (its chips, its date), without touching the text being typed.
async function afterSave(edit) {
  load();
  if (!current(edit)) return;
  const saves = edit.saves;
  try {
    const fresh = await app.api(pageUrlAt(edit.project, edit.path));
    if (!current(edit) || !page.data || edit.saves !== saves || fresh.sha !== edit.sha) return;
    Object.assign(page.data, fresh);
    refreshHead();
    repaint(edit);
    paintInfo();
  } catch {
    // The list refresh shows the change; nothing here is lost.
  }
}

// The whole text replaced by `text` as one change: Ctrl+Z brings back what was there.
function replaceText(edit, text) {
  edit.ed.core.later(() => {
    const value = edit.ed.value(), { box, core } = edit.ed;
    if (value === text || edit.dead) return;
    const off = core.window()?.from || 0;
    core.applyDoc({ at: 0, del: value, ins: text, before: [off + box.selectionStart, off + box.selectionEnd], after: [0, 0] });
  });
}

// --- the conflict's choices -----------------------------------------------------------------------------------

// Two texts side by side, compared by the wiki's own route (both redacted there): no limit on the length of a
// note, only what differs is matched. A very long difference is cut for display (`truncated`), never the texts.
async function difference(project, before, after, names) {
  if (before === after) return h("p", { class: "help" }, "달라진 곳이 없습니다.");
  const reply = await app.api(`${app.base(project)}/wiki/diff`, "POST",
    { a: { text: before, name: names[0] }, b: { text: after, name: names[1] } });
  if (!reply.patch?.text) return h("p", { class: "help" }, "달라진 곳이 없습니다.");
  // diff.js draws a long difference a few thousand rows at a time, with 더 보기 (display only)
  const view = diffView(reply.patch.text, { mode: "unified" });
  return reply.patch.truncated
    ? h("div", { class: "stack" }, callout("info", h("p", { class: "message" }, "차이가 매우 길어 앞부분만 보여 줍니다. 글은 그대로 있습니다.")), view)
    : view;
}

async function showConflict(edit) {
  try {
    const found = await app.api(pageUrlAt(edit.project, edit.path));
    const shown = await difference(edit.project, withoutFront(found.text), edit.blocks.settled(), ["지금 저장된 글", "내 글"]);
    const dialog = openDialog({ title: "차이 보기", wide: true, body: [shown],
      footer: [btn("닫기", () => dialog.close(), { kind: "primary", attrs: { "data-key": "wk-diff-close" } })] });
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
  }
}

// The sha is read again and the person asked once: what was written elsewhere is then replaced.
async function overwrite(edit) {
  let found;
  try {
    found = await app.api(pageUrlAt(edit.project, edit.path));
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
    return;
  }
  const yes = await confirmDialog({ title: "내 글로 덮어쓰기", ok: "덮어쓰기", danger: true,
    text: "다른 곳에서 바뀐 내용을 지우고 내 글로 덮어씁니다. 지워지는 글은 '이전 버전'에 남습니다. 계속할까요?" });
  if (!yes || edit.dead) return;
  release(edit);
  Object.assign(edit, { sha: found.sha, sent: withoutFront(found.text), force: true, adopted: 0, unacked: [],
    asked: edit.ai });   // 덮어쓰기 is the person's own save
  plan(edit);
  await saveNow(edit, { auto: false, settle: true });
  repaint(edit);
}

async function takeLatest(edit) {
  const yes = await confirmDialog({ title: "최신 내용 불러오기", ok: "최신 내용 불러오기", danger: true,
    text: "지금 저장된 내용을 불러옵니다. 내 글은 '이전 버전'에 남습니다." });
  if (!yes || edit.dead) return;
  try {
    // my text first: it is given up only once it is kept
    await app.api(historyUrl(edit.project, edit.path), "POST", { text: edit.blocks.settled() });
    const found = await app.api(pageUrlAt(edit.project, edit.path));
    edit.ed.core.later(() => {
      const text = withoutFront(found.text);
      release(edit);
      Object.assign(edit, { sha: found.sha, sent: text, unacked: [], saves: edit.saves + 1, savedOnce: false, error: null });
      ownership(edit, found);
      edit.ed.reset(text);
      if (edit.hasDraft) dropDraft(edit);
      if (current(edit)) { Object.assign(page.data, found); paintPage(); }
      load();
    });
  } catch (error) {
    edit.error = error;
    paintNotes(edit, true);
  }
}

// --- earlier versions (design wiki autosave §7) -----------------------------------------------------------------

const WHY = { convert: "형식을 바꾸기 전", edit: "고치기 전", session: "확정이던 글", ai: "AI 적용 전", overwrite: "덮어쓰기 전", restore: "되돌리기 전",
  mine: "내 글", picture: "그림 바꾸기 전", request: "변경 요청 반영 전",
  job: "예약 작업이 쓰기 전", peer: "다른 PC가 고치기 전" };
const historyUrl = (project, path) => `${app.base(project)}/wiki/history/${path.split("/").map(encodeURIComponent).join("/")}`;

async function openHistory() {
  const wanted = page, turn = app.state.turn;
  if (!wanted?.data) return;
  const project = app.state.id, url = historyUrl(project, wanted.path);
  const edit = edits.get(wanted.path);
  let versions;
  try {
    if (edit) await saveNow(edit);
    ({ versions } = await app.api(url));
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
    return;
  }
  if (turn !== app.state.turn || page !== wanted || !wanted.data) return;
  const now = () => (edits.get(wanted.path) ? edits.get(wanted.path).blocks.settled() : withoutFront(wanted.data.text));
  let chosen = null, chosenId = null, asked = 0;
  const shown = h("div", { class: "wk-vshown" });
  const back = btn("이 글로 되돌리기", () => { dialog.close(); restoreVersion(wanted, chosen, chosenId); },
    { kind: "primary", attrs: { "data-key": "wk-version-back", disabled: true } });
  const pick = async (item, button) => {
    const mine = ++asked;
    for (const other of rows.querySelectorAll("button")) other.setAttribute("aria-pressed", String(other === button));
    back.disabled = true;
    try {
      const version = await app.api(`${url}?id=${encodeURIComponent(item.id)}`);
      const view = await difference(project, version.text, now(), ["이 버전", "지금 글"]);
      if (mine !== asked) return;
      chosen = version.text;
      chosenId = item.id;
      fill(shown, view);
      back.disabled = !canEdit(wanted.data);
    } catch (error) {
      if (mine === asked) fill(shown, errorCallout(error));
    }
  };
  const rows = h("ul", { class: "wk-versions", "aria-label": "이전 버전" }, versions.map((item, i) => {
    const at = whenOf(item.at);
    const button = h("button", { type: "button", class: "wk-row", "aria-pressed": "false", "data-key": `wk-version ${i}`,
      onclick: (e) => pick(item, e.currentTarget) },
    h("span", { class: "wk-name" }, `${at ? dayClock(at) : item.at} · ${WHY[item.why] || item.why}`),
    h("span", { class: "wk-n" }, `${num(item.chars)}자`));
    return h("li", null, button);
  }));
  const dialog = openDialog({ title: "이전 버전", wide: true,
    body: [versions.length ? [rows, shown]
      : h("p", { class: "help" }, "아직 이전 버전이 없습니다. 고친 지 10분이 지난 뒤의 저장부터 남습니다."),
    h("p", { class: "help" }, "문서마다 20개, 30일까지 남습니다.")],
    footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "wk-version-close" } }), versions.length > 0 && back] });
  if (versions.length) pick(versions[0], rows.querySelector("button"));
}

// Restoring is editing: the old body goes into the editor as one change, and is saved like typing.
function restoreVersion(wanted, text, id = null) {
  if (page !== wanted || !wanted.data || text === null) return;
  if (!edits.get(wanted.path) || edits.get(wanted.path).view === "read") setView(lastMode);
  const edit = edits.get(wanted.path);
  if (!edit) return;   // a draft was found: it is asked about first
  edit.restore = true;
  edit.version = id;   // the server finds the secrets the shown text has masked in it
  replaceText(edit, text);
}

// --- "AI에게 시키기" (design wiki ai §3, §4; autosave §9.1) ----------------------------------------------------
//
// The model only proposes. 적용 puts the proposal into the editor as one change and holds it: nothing writes it to
// the file until the person presses 저장 (`held`, and the gate in `push`).

const held = (edit) => edit.ai && !edit.asked;
const proposalMark = (edit) => (on) => { edit.ai = on; edit.asked = false; };
const STALE_APPLY = "그 사이 글이 바뀌어 넣을 수 없습니다. 다시 시키세요.";

// The offsets of the whole text without its leading `# title` line: that line is never sent.
function pageScope(text, title) {
  const norm = (v) => String(v).normalize("NFC").replace(/\s+/g, " ").trim();
  let at = 0;
  for (const line of text.split("\n")) {
    if (line.trim() && !/^\s*<!--\s*askdb:auto\b/.test(line)) {
      const head = /^#\s+(.*?)(?:\s+#+)?\s*$/.exec(line);
      if (!head || norm(head[1]) !== norm(title)) return 0;
      let from = Math.min(text.length, at + line.length + 1);
      while (from < text.length && text[from] === "\n") from++;
      return from;
    }
    at += line.length + 1;
  }
  return 0;
}

async function askAI(ask = "") {
  if (page?.data && ["ready", "failed"].includes(assistAt(page.path))) { openJobAt(page.path); return; }
  const wanted = page, turn = app.state.turn, found = page?.data;
  if (!found || !canEdit(found)) return;
  const gone = () => turn !== app.state.turn || page !== wanted || !wanted.data;
  const edit = edits.get(wanted.path);
  if (edit?.ed.uploading()) { toast("그림을 올리는 중입니다. 끝난 뒤에 시키세요."); return; }
  if (!edit && found.draft) { toast("저장하지 않은 글이 있습니다. 이어서 쓰거나 버린 뒤 시키세요."); return; }
  if (edit?.hold === "conflict") { toast("먼저 위의 충돌을 해결하세요."); return; }
  if (edit && held(edit) && unsaved(edit)) { toast("먼저 넣은 AI 제안을 저장하거나 되돌리세요."); return; }
  // what is typed is in the file before the model is asked, so that a hold covers the proposal only
  if (edit && !(await saveNow(edit))) { toast("저장하지 못한 글이 있어 시킬 수 없습니다."); return; }
  if (gone()) return;

  let part = null, label = "";
  if (edit && edit.view === "block") {
    part = await new Promise((resolve) => edit.ed.core.later(() => resolve(edit.blocks.current())));
    label = "이 블록";
  } else if (edit && (edit.view === "edit" || edit.view === "split")) {
    const { box } = edit.ed, v = edit.ed.value(), s = box.selectionStart, e = box.selectionEnd;
    if (s < e) {
      const last = v[e - 1] === "\n" ? e - 1 : e, end = v.indexOf("\n", last);
      part = { from: v.lastIndexOf("\n", s - 1) + 1, to: end < 0 ? v.length : end };
      if (s === 0) part.from = 0;
      label = "선택한 부분";
    }
  }
  if (edit && !(await saveNow(edit))) { toast("저장하지 못한 글이 있어 시킬 수 없습니다."); return; }   // a cell just closed
  if (gone()) return;
  const base = () => (edits.get(wanted.path) ? edits.get(wanted.path).ed.value() : withoutFront(wanted.data.text));
  const text = base(), start = pageScope(text, found.title);
  const scopes = [];
  if (part && part.from >= start && part.to > part.from) scopes.push({ key: "part", label, from: part.from, to: part.to });
  scopes.push({ key: "page", label: "문서 전체", from: start, to: text.length });
  openAssist({ mode: "edit", path: wanted.path, title: found.title, scopes, ask, base: () => (gone() ? null : base()) });
}

// --- what the review of a proposal asks of this screen (wikiai.js) --------------------------------------------

const pause = () => new Promise((resolve) => setTimeout(resolve, 50));

// The text of a note as it is now: what an open editor holds, else the page's own.
async function textNow(path) {
  const edit = edits.get(path);
  if (edit) return edit.ed.value();
  return withoutFront((await app.api(pageUrl(argOf(path).rest))).text);
}

// The note is shown, and its page read.
async function visit(path) {
  const turn = app.state.turn;
  const there = () => visible && page?.path === path && !!page.data;
  if (!there()) go(path);
  for (let n = 0; n < 100 && turn === app.state.turn && !there(); n++) await pause();
  if (turn !== app.state.turn || !there()) throw new Error("문서를 열지 못했습니다. 문서를 연 뒤에 다시 하세요.");
}

async function applyJob(result, path, how) {
  await visit(path);
  const edit = edits.get(path), found = page.data;
  if (!canEdit(found)) throw new Error("이 문서는 고칠 수 없습니다.");
  if (edit?.ed.uploading()) throw new Error("그림을 올리는 중입니다. 끝난 뒤에 적용하세요.");
  if (!edit && found.draft) throw new Error("저장하지 않은 글이 있습니다. 이어서 쓰거나 버린 뒤 적용하세요.");
  if (edit?.hold === "conflict") throw new Error("먼저 문서의 충돌을 해결하세요.");
  if (edit && held(edit) && unsaved(edit)) throw new Error("먼저 넣은 AI 제안을 저장하거나 되돌리세요.");
  await applyProposal(page, app.state.turn, result, how);
}

async function askAgain(job) {
  if (job.mode === "new") {
    await jobFolders();
    assistNew({ folder: job.folder, ask: job.ask });
    return;
  }
  try {
    await visit(job.path);
    await askAI(job.ask);
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
  }
}

// The folders a new note can be made in; the list is read first when the wiki was not looked at yet.
async function jobFolders(folder) {
  if (!data) await load();
  if (!data) throw new Error("위키를 불러오지 못했습니다.");
  return tree.noteFolders(folder);
}

function saidProposal(edit) {
  toast("AI 제안을 넣었습니다. 확인하고 저장하세요.", { action: { label: "되돌리기", onclick: () => undoProposal(edit) } });
}

async function applyProposal(wanted, turn, result, how) {
  const stale = () => turn !== app.state.turn || page !== wanted || !wanted.data;
  const now = () => (edits.get(wanted.path) ? edits.get(wanted.path).ed.value() : withoutFront(wanted.data.text));
  if (stale() || now() !== result.base) throw new Error(STALE_APPLY);
  let edit = edits.get(wanted.path);
  if (edit && !(await saveNow(edit))) throw new Error("저장하지 못한 글이 있어 넣을 수 없습니다.");
  if (stale() || now() !== result.base) throw new Error(STALE_APPLY);
  edit = edits.get(wanted.path) || newEdit(wanted.data, lastMode);
  if (edit.view === "read") edit.view = lastMode;
  if (edit.view === "block" && tooBigToDraw(result.text)) edit.view = "edit";
  await new Promise((resolve, reject) => edit.ed.core.later(() => {
    edit.blocks.close();
    const base = edit.ed.value(), text = result.text;
    if (base !== result.base) { reject(new Error(STALE_APPLY)); return; }
    let head = 0, tail = 0;
    while (head < base.length && head < text.length && base[head] === text[head]) head++;
    while (tail < base.length - head && tail < text.length - head && base[base.length - 1 - tail] === text[text.length - 1 - tail]) tail++;
    const at = head, del = base.slice(head, base.length - tail), ins = text.slice(head, text.length - tail);
    Object.assign(edit, { ai: true, asked: false });
    if (!edit.ed.core.applyDoc({ at, del, ins, before: [at, at], after: [at, at + ins.length] }, { mark: proposalMark(edit) })) {
      edit.ai = false;
      reject(new Error(STALE_APPLY));
      return;
    }
    edit.aiDepth = edit.ed.core.depth();
    resolve();
  }));
  how.close();
  putDraft(edit);   // at once: a tab closed now still has it
  paintPage();
  const line = linesOf(result.base.slice(0, firstDifference(result.base, result.text)));
  if (edit.view === "block") edit.blocks.toLine(line);
  else edit.ed.gotoLine(line);
  saidProposal(edit);
}

function firstDifference(a, b) {
  let at = 0;
  while (at < a.length && a[at] === b[at]) at++;
  return at;
}

// Back to the text before 적용. What was typed on top of the proposal goes with it, so that is asked first; either
// way Ctrl+Shift+Z brings it back, held again. A resumed draft is one change, proposal and typing together
// (`aiDepth` is then 0), so it is always asked.
async function undoProposal(edit) {
  if (edit.dead || !edit.ai) return;
  if (edit.ed.core.depth() !== edit.aiDepth) {
    const yes = await confirmDialog({ title: "AI 제안 되돌리기", ok: "되돌리기",
      text: "제안을 넣은 뒤에 고친 글도 함께 되돌립니다. 다시 실행(Ctrl+Shift+Z)으로 살릴 수 있습니다." });
    if (!yes || edit.dead) return;
  }
  edit.ed.core.later(() => {
    edit.blocks.close();
    // A rename since 적용 rewrote the `# title` line (a record after the proposal's, which never holds that line):
    // undoing down to the proposal must not bring the old title back into the page.
    const titled = !!titleLine(edit.ed.value(), [edit.title, edit.title]);
    while (edit.ai && edit.ed.core.undo()) { /* one record at a time, down to the proposal */ }
    if (titled && !edit.ai && !titleLine(edit.ed.value(), [edit.title, edit.title])) {
      const first = edit.ed.value().split("\n").find((line) => line.trim() !== "");
      if (first?.startsWith("# ")) retitleText(edit, [first.slice(2), edit.title]);
    }
    if (edit.ai) {   // the history no longer reaches it
      Object.assign(edit, { ai: false, asked: false });
      replaceText(edit, edit.sent);
    }
    if (current(edit)) focusEditor(edit);
  });
}

// A new page: the model's text for a note that does not exist yet. 적용 makes the blank note as 새 노트 does and keeps
// the text as a held draft of it, which the page then opens with; so nothing is lost if the tab goes now.
function assistNew(given = {}) {
  const known = given.options ? { options: given.options, start: given.folder } : tree.noteFolders(given.folder);
  openAssist({ mode: "new", folders: known.options, folder: known.start,
    ask: given.ask || (given.title ? `"${given.title}" 문서를 만들어 줘.` : ""), type: given.type });
}

// A new note the model wrote is on the disk already (the server saved it): the list shows it now. If the list cannot
// be read just now, that is said with a way to try again; the note itself is safe either way.
async function savedNote(project, path) {
  if (project !== app.state.id) return;
  await load(true);
  if (project !== app.state.id || data?.pages?.some((p) => p.path === path)) return;
  toast("새 노트는 저장되어 있지만 목록을 새로 고치지 못했습니다.", { ms: 12000,
    action: { label: "다시 불러오기", onclick: () => savedNote(project, path) } });
}

async function createJob(result, how) {
  const turn = app.state.turn;
  const made = await app.api(`${app.base()}/wiki/tree/note`, "POST", { folder: how.folder, title: how.title.trim(), ...(how.type === "mdx" ? { type: "mdx" } : {}) });
  if (turn !== app.state.turn) return;
  const found = await app.api(pageUrl(argOf(made.path).rest));
  await app.api(`${app.base()}/wiki/drafts/${made.path.split("/").map(encodeURIComponent).join("/")}`, "PUT",
    { sha: found.sha, text: `# ${found.title}\n\n${result.text}`, hold: "ai" });
  if (turn !== app.state.turn) return;
  how.close(made.path);
  proposedNote = made.path;
  await load();
  go(made.path);
}

// --- pictures (design wiki image edit §3.6, §5.4) ------------------------------------------------------------

const heldPictures = new Map();   // name -> an original that could not be erased yet, until dismissed
const askedPictures = new Set();  // the originals this window asked to erase
const assetsUrl = (project) => `${app.base(project)}/wiki/assets`;
// Why the original cannot be erased now: it needs a save, and a text that is held is not to be saved for it.
const eraseBlock = (edit) => (edit.hold || held(edit) ? "저장이 멈춰 있는 동안에는 원본을 지울 수 없습니다. 먼저 저장한 뒤 다시 고치세요." : "");

function pictureHost(edit) {
  return {
    ed: edit.ed, rel: () => edit.path, base: app.base(edit.project), alive: () => !edit.dead && current(edit),
    closeWindow: () => { edit.blocks.close(); edit.blocks.paint(); },
    history: (redo) => {
      if (edit.view === "block") edit.blocks.history(redo);
      else edit.ed.core.later(() => (redo ? edit.ed.core.redo() : edit.ed.core.undo()));
    },
    upload: (blob) => app.api(assetsUrl(edit.project), "POST", blob),
    uses: (name) => app.api(`${assetsUrl(edit.project)}/${name}/uses?path=${encodeURIComponent(edit.path)}`),
    keep: (name) => { app.api(`${assetsUrl(edit.project)}/${name}/keep`, "POST", {}).catch(() => {}); },
    eraseBlock: () => eraseBlock(edit),
    erase: (old, by, others, change) => eraseOriginal(edit, old, by, others, change),
  };
}

// The text is changed, the server is told that the original is to go, the page is saved at once, and then the file
// is erased. Nothing held is saved for it (`eraseBlock` above), and the server erases only what a saved page replaced.
async function eraseOriginal(edit, old, by, others, change) {
  if (eraseBlock(edit)) throw new Error(eraseBlock(edit));
  if (edit.sending !== null) await edit.flight;   // a save of the text as it was must not arrive afterwards
  if (eraseBlock(edit)) throw new Error(eraseBlock(edit));
  // Another page open here with the picture in a text that is not saved and will not be (held, a proposal, a
  // conflict): the server cannot see it, and would erase what that text still shows.
  const stem = old.split(".")[0], rest = allEdits().filter((e) => e !== edit && e.project === edit.project && !e.dead);
  if (rest.some((e) => (e.hold || held(e)) && pending(e) && e.ed.value().includes(stem))) {
    throw new Error("저장이 멈춘 다른 문서에 이 그림이 있어 원본을 지울 수 없습니다. 그 문서가 저장된 뒤 다시 고치세요.");
  }
  await change();
  try {
    // what is typed in other pages is written first: the server then sees every page that still shows the original,
    // and with `others` it rewrites what was typed, not what was there before
    await Promise.all(rest.filter((e) => !e.hold && pending(e)).map((e) => saveNow(e)));
    await app.api(`${assetsUrl(edit.project)}/${old}/retire`, "POST", { by, path: edit.path, others });
  } catch {
    toast("그림은 바꿨지만 원본을 지우도록 표시하지 못했습니다.", { ms: 8000 });
    return;
  }
  askedPictures.add(old);
  edit.erasing.add(old);
  toast("그림을 바꿨습니다. 저장하면 원본을 지웁니다.");
  const saved_ = await saveNow(edit, { auto: false, settle: true });
  if (saved_) { edit.erasing.clear(); await reapPictures(edit); }
  if (!edit.dead) repaint(edit);
}

// After a save: originals nothing names any more are erased; of those asked for here, what still holds one is said.
let reaping = Promise.resolve();
function reapPictures(edit) {
  reaping = reaping.then(async () => {
    await edit.dropping;   // the page's own draft, which may name the old picture, goes first
    const reply = await app.api(`${assetsUrl(edit.project)}/reap`, "POST", {});
    const erased = reply.erased || [];
    for (const name of erased) {
      heldPictures.delete(name);
      // the browser's own copy of the erased file is asked for anew, so that it goes too
      fetch(assetUrl(app.base(edit.project), name), { cache: "reload" }).catch(() => {});
    }
    if (erased.length) toast(`원본 그림 ${num(erased.length)}개를 지웠습니다. 이미 만든 백업에는 남아 있습니다.`, { ms: 8000 });
    const still = new Map((reply.held || []).map((item) => [item.name, item]));
    for (const [name, item] of heldPictures) if (item.project === edit.project && !still.has(name)) heldPictures.delete(name);
    for (const [name, item] of still) if (askedPictures.has(name)) heldPictures.set(name, { ...item, project: edit.project });
    if (!edit.dead) repaint(edit);
  }).catch(() => {});   // tried again after the next save
  return reaping;
}

function heldCallout(edit, stuck) {
  const where = (item) => {
    const parts = item.pages.map((p) => h("button", { type: "button", class: "wk-link", "data-key": `wk-held-to ${p.path}`,
      onclick: () => go(p.path) }, p.title));
    if (item.more) parts.push(h("span", null, `외 ${num(item.more)}곳`));
    if (item.trash) parts.push(h("span", null, `휴지통의 문서 ${num(item.trash)}개 — 휴지통을 비우면 지워집니다`));
    if (item.drafts) parts.push(h("span", null, `저장하지 않은 초안 ${num(item.drafts)}개`));
    return parts;
  };
  const dismiss = () => { heldPictures.clear(); repaint(edit); };
  const keep = async () => {
    try {
      for (const item of stuck) await app.api(`${assetsUrl(edit.project)}/${item.name}/keep`, "POST", {});
      toast("원본 그림을 지우지 않고 남겨 둡니다.");
      dismiss();
    } catch (error) {
      toast(error.message || String(error), { ms: 6000 });
    }
  };
  return callout("warn", [h("p", { class: "message" }, `원본 그림 ${num(stuck.length)}개를 아직 지우지 못했습니다.`),
    stuck.map((item, i) => h("p", { class: "row" }, h("span", null, `원본 ${i + 1}:`), where(item))),
    h("div", { class: "row" },
      btn("지우지 않고 남기기", keep, { kind: "small", attrs: { "data-key": "wk-held-keep" } }),
      btn("닫기", dismiss, { kind: "small", attrs: { "data-key": "wk-held-close" } }))]);
}

// --- the draft on the server (design 6.4) ---------------------------------------------------------------

async function putDraft(edit, leaving_ = false) {
  if (edit.dead || edit.deleting || !unsaved(edit)) return;
  const text = edit.blocks.settled();
  // the server holds this very text already: a long note is not sent again for nothing
  if (edit.hasDraft && edit.drafted === text && edit.draftedSha === edit.sha && edit.draftedAi === !!edit.ai) {
    if (!edit.draftAt) { edit.draftAt = new Date(); paintEdit(edit); }
    return;
  }
  try {
    const record = { sha: edit.sha, text, ...(edit.ai ? { hold: "ai" } : {}) };
    await app.api(draftUrl(edit), "PUT", record, { keepalive: leaving_ && keepable(record, text) });
    Object.assign(edit, { hasDraft: true, drafted: text, draftedSha: record.sha, draftedAi: !!record.hold });
    if (!unsaved(edit)) dropDraft(edit);   // saved while it was on its way
    else if (edit.blocks.settled() === text) { edit.draftAt = new Date(); paintEdit(edit); }
  } catch {
    // The text is still here in memory; the next change tries again.
  }
}

function dropDraft(edit) {
  edit.hasDraft = false;
  edit.draftAt = null;
  edit.drafted = null;
  edit.dropping = app.api(draftUrl(edit), "DELETE", {}).catch(() => {});
}

// A page opened with a draft behind it (the tab was closed before saving): ask what to do with it.
function draftNotice(found) {
  if (!found.draft || edits.has(page.path)) return null;
  const at = whenOf(found.draft.at);
  return callout("info", [
    h("p", { class: "message", role: "status" }, `저장하지 못한 글이 있습니다${at ? ` (${dayClock(at)})` : ""}.`),
    h("div", { class: "row" },
      btn("이어서 쓰기", (e) => resume(e.currentTarget), { kind: "small primary", attrs: { "data-key": "wk-resume-draft" } }),
      btn("버리기", (e) => throwDraft(e.currentTarget), { kind: "small", attrs: { "data-key": "wk-drop-draft" } }))]);
}

async function resume(button) {
  const wanted = page, found = page.data;
  try {
    const read = () => app.api(`${app.base()}/wiki/drafts/${wanted.path.split("/").map(encodeURIComponent).join("/")}`);
    const kept = await (button ? busy(button, read) : read());
    if (page !== wanted) return;
    // Written on the text it names: a page changed since is a conflict at once, never a silent overwrite.
    const since = !!kept.base && kept.base !== found.sha;
    const edit = newEdit(found, lastMode, { text: String(kept.text ?? ""), sha: kept.base || found.sha,
      hold: since ? "conflict" : kept.hold === "ai" ? "ai" : null, ai: kept.hold === "ai" });
    edit.hasDraft = true;
    edit.draftAt = whenOf(kept.at);
    if (!unsaved(edit)) { release(edit); edit.sha = found.sha; dropDraft(edit); }
    paintPage();
    focusEditor(edit);
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
  }
}

async function throwDraft(button) {
  const wanted = page;
  try {
    const drop = () => app.api(`${app.base()}/wiki/drafts/${wanted.path.split("/").map(encodeURIComponent).join("/")}`, "DELETE", {});
    await (button ? busy(button, drop) : drop());
    if (page !== wanted) return false;
    wanted.data.draft = null;
    paintPage();
    return true;
  } catch (error) {
    toast(error.message || String(error), { ms: 6000 });
    return false;
  }
}

// --- leaving a page with typed text (design 6.4) -----------------------------------------------------------

function leaveDialog(edit) {
  return new Promise((resolve) => {
    let choice = "stay";
    const pick = (value) => () => { choice = value; dialog.close(); };
    const dialog = openDialog({
      title: "저장하지 못한 글이 있습니다",
      body: h("p", null, `'${edit.title}': ${edit.holdWhy || stateOf(edit)[0]}`),
      footer: [btn("계속 편집", pick("stay"), { kind: "primary", attrs: { autofocus: true, "data-key": "wk-leave-stay" } }),
        btn("그대로 두고 이동", pick("aside"), { attrs: { "data-key": "wk-leave-aside" } }),
        btn("버리기", pick("discard"), { kind: "danger", attrs: { "data-key": "wk-leave-drop" } })],
      onClose: () => resolve(choice),
    });
  });
}

let asking = false, passed = 0;
const leavingEdits = () => [...edits.values()].filter((edit) => !edit.aside && pending(edit));

// true when every page with typed text is saved, on its way, or let go by the person.
async function guardLeave(list) {
  for (const edit of list) {
    if (edit.dead) continue;
    await Promise.race([flush(edit, { leaving: true }), new Promise((resolve) => setTimeout(resolve, MOVE_WAIT))]);
    if (!pending(edit) || !edit.hold) continue;   // saved, or still on its way: it finishes on its own
    const choice = await leaveDialog(edit);
    if (choice === "stay") return false;
    if (choice === "aside") { edit.aside = true; putDraft(edit); } else discard(edit);
  }
  return true;
}

async function guarded(run, to) {
  // going to the page an edit is of (a page renamed or moved while its text is held) is not leaving it
  const list = () => leavingEdits().filter((edit) => to === undefined || edit.path !== to || edit.project !== app.state.id);
  if ((to !== undefined && page?.path === to) || !list().length) { run(); return; }
  if (asking) return;
  asking = true;
  const ok = await guardLeave(list()).finally(() => { asking = false; });
  if (ok) { passed = Date.now(); run(); }
}

// The other ways out of the page (a sidebar link, the browser's back, a project): the address has changed
// already, so a choice to stay goes back to the page.
function onHash() {
  if (!visible || asking || Date.now() - passed < 1000) return;
  const now = /^#\/([^/]+)\/wiki\/(.+)$/.exec(location.hash);
  const stays = (edit) => {
    try {
      return !!now && decodeURIComponent(now[1]) === edit.project && relOf(now[2].split("/").map(decodeURIComponent)) === edit.path;
    } catch {
      return false;   // an address that does not decode is not this page
    }
  };
  const list = leavingEdits().filter((edit) => !stays(edit));
  if (!list.length) return;
  const here = list[0];
  asking = true;
  guardLeave(list).then((ok) => { if (!ok) app.go("wiki", here.project, argOf(here.path)); }).finally(() => { asking = false; });
}

function onKeys(e) {
  if (!visible) return;
  const dlg = document.getElementById("dlg");
  if (e.isComposing || e.keyCode === 229) {
    // Ctrl+S while a syllable is being composed: the browser's own save is kept away, and the page is saved once the
    // composition has ended (saveNow waits for it), so the syllable is whole in what is sent
    const edit = page?.data && !dlg.open && edits.get(page.path);
    if (edit && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.code === "KeyS") {
      e.preventDefault();
      saveKey(edit);
    }
    return;
  }
  if (e.key === "Escape" && infoOpen && !docked && !dlg.open && !floatingOpen()) {
    e.preventDefault();
    e.stopPropagation();
    closeInfo(true);
    return;
  }
  if (dlg.open) return;
  // `mod` is the platform's own key: on a Mac Ctrl+F, +N, +A … move the caret in a text box and are left alone
  const mac = MOD_WORD === "Cmd", mod = mac ? e.metaKey : e.ctrlKey, any = e.ctrlKey || e.metaKey;
  const plain = !e.altKey && !e.shiftKey;
  const take = () => { e.preventDefault(); e.stopPropagation(); };
  if (e.code === "KeyN" && ((e.altKey && e.shiftKey && !any) || (mod && plain))) { take(); tree.newNote({}); return; }
  if (e.code === "KeyO" && mod && plain && (searchInput.offsetParent || app.openSide())) { take(); searchInput.focus(); searchInput.select(); return; }
  if (!page?.data) return;
  if (any && !e.altKey && zoomer.key(e)) { take(); return; }   // the page's text, not the whole browser
  if (e.code === "KeyF" && mod && plain) {
    if (finder.hasFocus(document.activeElement)) return;   // pressed again: the browser's own find
    take();
    finder.open("find", findSeed());
    return;
  }
  if (e.code === "F3" && !any && !e.altKey) { take(); finder.next(e.shiftKey ? -1 : 1); return; }
  if (mac && e.metaKey && !e.altKey && e.code === "KeyG") { take(); finder.next(e.shiftKey ? -1 : 1); return; }
  if (mac ? e.metaKey && e.altKey && !e.shiftKey && e.code === "KeyF" : e.ctrlKey && plain && e.code === "KeyH") {
    take();
    openReplace();
    return;
  }
  if (e.ctrlKey && !e.metaKey && plain && e.code === "KeyG") { take(); openGoto(); return; }
  if (e.target === searchInput) return;
  const edit = edits.get(page.path);
  if (e.code === "KeyS" && mod && e.shiftKey && !e.altKey) { take(); copyPage(); return; }
  if (e.code === "KeyZ" && e.altKey && !any && !e.shiftKey && edit && (edit.view === "edit" || edit.view === "split")) {
    take();
    toggleWrap();
    return;
  }
  // the date goes into the page, never into the find bar, the tree's search or a dialog's field
  const typingElsewhere = e.target !== edit?.ed.box && !!e.target.closest?.("input, textarea, select");
  if (edit && edit.view !== "read" && !typingElsewhere) {
    // F5 only where the text is typed: anywhere else it reloads as ever
    if ((e.code === "F5" && !any && plain && e.target === edit.ed.box) || (e.code === "KeyD" && e.altKey && e.shiftKey && !any)) {
      take();
      insertDate(edit);
      return;
    }
  }
  if (e.code === "KeyA" && mod && plain) { selectAll(e, edit); return; }
  if (!any || e.altKey || e.shiftKey) return;
  if (e.code === "KeyS" && edit) {
    e.preventDefault();
    saveKey(edit);
  } else if (e.code === "KeyE" && canEdit(page.data)) {
    e.preventDefault();
    e.stopPropagation();
    toggleMode();
  }
}

// Unsaved text in a page (or under a folder) about to be deleted; and letting it go once the page is gone.
const editsUnder = (path) => allEdits()
  .filter((edit) => edit.project === app.state.id && (edit.path === path || edit.path.startsWith(`${path}/`)));
function dirtyUnder(path) { return editsUnder(path).some(pending); }
// Do not start a save to delete a note. Give an existing save time to supply its new SHA, while
// keeping the server revision check for edits from another window. A failed deletion resumes editing.
function prepareDelete(paths) {
  const targets = new Set(paths.flatMap(editsUnder));
  const saving = [];
  for (const edit of targets) {
    edit.deleting = true;
    if (edit.sending !== null) saving.push(edit.flight);
  }
  return {
    ready: saving.length ? Promise.race([Promise.allSettled(saving), new Promise((resolve) => setTimeout(resolve, MOVE_WAIT))]) : null,
    finish(removed) {
      for (const edit of targets) {
        edit.deleting = false;
        if (edit.dead) continue;
        if (removed.some((path) => edit.path === path || edit.path.startsWith(`${path}/`))) {
          // The server already removed the draft. Do not send a second DELETE after a possible undo.
          edit.hasDraft = false;
          discard(edit);
        } else plan(edit);
      }
    },
  };
}
// Before a rename, a move or a copy: what is typed is written first. False when something could not be.
const flushUnder = (path) => Promise.all(editsUnder(path).map((edit) => saveNow(edit))).then((done) => done.every(Boolean));
// A page left with text that could not be saved: its row in the tree says so.
const stuckAt = (path) => editsUnder(path).some((edit) => edit.path === path && !current(edit) && pending(edit));

// A page or folder was renamed or moved: its edits follow it, and the navigation that comes next is no leaving.
// `titles` [old, new]: the server changed a leading `# old` line to `# new`; the typed text gets the same change.
function moved(from, to, titles = null) {
  for (const [key, edit] of [...edits]) {
    if (key !== from && !key.startsWith(`${from}/`)) continue;
    edits.delete(key);
    edit.path = to + key.slice(from.length);
    edits.set(edit.path, edit);
    const named = titles && key === from ? titles : null;
    resync(edit, named, named && unsaved(edit));
  }
  passed = Date.now();
}

// The server rewrote the page (its heading, its links after a move) and dropped the draft of the old path. The sha it
// has now is taken only when its body is the one this editor knows; nothing is saved until that is settled.
async function resync(edit, titles, retitle_) {
  edit.moving = true;
  edit.hasDraft = false;
  edit.draftAt = null;
  clearTimeout(edit.timers.draft);
  if (edit.hold === "refused" && edit.holdText === null) release(edit);   // "문서가 없어졌습니다": it has moved
  if (titles) edit.title = titles[1];
  if (retitle_) retitleText(edit, titles);
  let found = null;
  try {
    found = await app.api(pageUrlAt(edit.project, edit.path));
  } catch {
    // the next save finds out
  }
  edit.ed.core.later(() => {
    edit.moving = false;
    if (edit.dead) return;
    if (found) {
      const server = withoutFront(found.text);
      const expected = titles ? retitled(edit.sent, titles) : edit.sent;
      if (!unsaved(edit)) {
        edit.sha = found.sha;
        if (!same(server, edit.sent)) { edit.sent = server; edit.ed.reset(server); }
      } else if (same(server, expected) || same(server, edit.blocks.settled())) {
        edit.sha = found.sha;
        edit.sent = server;
      } else if (edit.hold !== "conflict") conflicted(edit, found, false);
      edit.saves++;
      edit.savedOnce = false;
      edit.unacked = [];
    }
    plan(edit);
    repaint(edit);
  });
}

// The first non-blank line, when it is exactly `# old`: {at, line, ins}, else null.
function titleLine(text, [old, now]) {
  const same_ = (a, b) => String(a).normalize("NFC").split(/\s+/).filter(Boolean).join(" ") === String(b).normalize("NFC").split(/\s+/).filter(Boolean).join(" ");
  let at = 0;
  for (const line of text.split("\n").slice(0, 50)) {
    if (line.trim() === "") { at += line.length + 1; continue; }
    return line.startsWith("# ") && same_(line.slice(2), old) ? { at, line, ins: `# ${now}` } : null;
  }
  return null;
}

function retitled(text, titles) {
  const found = titleLine(text, titles);
  return found ? text.slice(0, found.at) + found.ins + text.slice(found.at + found.line.length) : text;
}

// The same change in the typed text (one history record).
function retitleText(edit, titles) {
  const found = titleLine(edit.ed.value(), titles);
  if (!found) return;
  const { at, line, ins } = found, { box, core } = edit.ed, delta = ins.length - line.length;
  const off = core.window()?.from || 0;   // the box may hold one block only: offsets are the document's
  const move = (p) => (p >= at + line.length ? p + delta : p > at + 2 ? Math.min(p, at + ins.length) : p);
  const sel = [off + box.selectionStart, off + box.selectionEnd];
  core.applyDoc({ at, del: line, ins, before: sel, after: sel.map(move) });
}

// What the person saw of a page that is open (the edit's base, or the page as read), for a rename, move or delete.
function heldSha(path) {
  const edit = editsUnder(path).find((item) => item.path === path);
  if (edit?.sha) return edit.sha;
  return page?.path === path ? page.data?.sha || "" : "";
}
