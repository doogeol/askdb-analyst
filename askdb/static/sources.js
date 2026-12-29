// 자료: what to read, filed under categories, the sync that reads it, and what could not be read.
import { h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, duration, emptyState,
  errorCallout, iconButton, num, openDialog, openMenu, searchBox, skeleton, summary, switchControl, toast, viewhead,
  when, withDiagnosis } from "./ui.js";
import * as upload from "./upload.js";
import { sourceDialog, openCatalog } from "./imgread.js";
import { locationRow, repointDialog } from "./data.js";
import { OUTLOOK, cleanTyped, droppedPath, isRemote, osInfo, pathField, pathText, reveal } from "./picker.js";
import * as repo from "./repo.js";
import * as github from "./github.js";
import * as jobs from "./jobs.js";
import { attach as attachFold } from "./treefold.js";
import { statusLine as semanticLine } from "./semanticstatus.js";
import { detailBox, mailPicker, scopeWords } from "./mailpick.js";
import * as ao from "./autoorg.js";
import { wikiLine } from "./repowiki.js";
import * as syncwork from "./syncwork.js";
import { beforeSync, sourceClose } from "./set_mail.js";
import { WORDS as SYNC_WORDS, removalOf, sourceChip, workOf } from "./syncworkmodel.js";

const KINDS = { folder: { word: "폴더", glyph: "src" }, github: { word: "GitHub", glyph: "git" }, site: { word: "웹사이트", glyph: "globe" },
  files: { word: "파일", glyph: "doc" }, "outlook-live": { word: "Outlook 앱 (실험적)", glyph: "mail" } };
const DRAGGED = "application/x-askdb-source";
const DEPTH = 3;  // levels of categories
const STATES = { pending: ["대기", "warn"], ready: ["준비됨", "good"], failed: ["실패", "crit"] };
const AFTER_ADDING = "동기화하면 질문과 파일 보기에 나타납니다.";
const STALE = "다른 곳에서 분류가 바뀌어 새로 불러왔습니다. 다시 시도하세요.";
const LISTED = 200;  // files of a bundle shown before "더 보기"
const EVERY = [["off", "끔"], ["1h", "1시간마다"], ["2h", "2시간마다"], ["3h", "3시간마다"], ["4h", "4시간마다"], ["6h", "6시간마다"],
  ["8h", "8시간마다"], ["12h", "12시간마다"], ["24h", "매일 (시각 지정)"], ["weekdays", "평일만 매일 (시각 지정)"],
  ["weekly", "매주 (요일과 시각)"], ["custom", "직접 입력 (시간 단위)"]];
const FIXED = new Set(["24h", "weekdays", "weekly"]);  // run at a time of day; the others count from the last run
const DAYS = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"];  // 0 is Monday, as the server counts
const MAX_HOURS = 168;
// A run of the automatic sync: the word, its glyph and the glyph's tone.
const RUNS = { ok: ["성공", "tick", "good"], failed: ["실패", "warn", "crit"], yielded: ["미룸", "queue", ""], cancelled: ["중지", "stop", ""] };
const RECENT = 5;  // runs shown before "전체 보기"

// The bar of the three 자료 views (등록, 파일, 비교): drawer button and the segment, nothing else (design §4.9).
// The title of the page is its own block in the scroll area.
export function segHead(app, current, key = "") {
  const head = viewhead({ title: "자료" });
  const seg = h("nav", { class: "seg", "aria-label": "자료 화면" },
    [["sources", "등록"], ["files", "파일"], ["diff", "비교"]].map(([view, label]) =>
      h("a", { href: app.hashOf(view), "aria-current": view === current ? "page" : null,
        "data-key": key ? `${key}-${view}` : null }, label)));
  head.querySelector(".vh-title").replaceWith(seg);
  head.classList.add("seghead");
  return head;
}

let app, root, actions, column, guide, card, layout, side, search, searchField, tree, treeSelect, selectMore, newTop, damaged, list, left;
let noPull = false, fullBuild = false, lastPull = null, runningCard = null, logsOpen = false, filter = "", skippedOpen = false;
// One switch for the whole list. A row can make an exception without changing the others.
let detailed = false, modes;
const detailOverrides = new Set();
let kindFilter = "", skipSearch = "";
let head = null, headFor = "", seg = null;
let autoBox, autoNotesBox, auto = null, autoError = null, autoDraft = null, autoAll = false, autoPainted = "", shownAuto = false;
let autoOpen = false, line, lineFor = "", reading = "";  // reading: the source the running sync is on
let cats = null, catsError = null, catsLoading = null;
let selected = "all", query = "", focused = null;  // "all", "none" (미분류) or a category id
let fold = null;  // treefold.js: the categories closed in the tree
const bundles = new Map();  // name -> {stamp, data, error}
let docItems = { stamp: "", data: null };  // 그림 N · 표 N of every source (/doc-items/counts), read once per sync
const opened = new Map();  // bundle name -> how many of its files are shown, while its list is open

export function init(given) {
  app = given;
  repo.init(given);
  github.init(given);
  root = document.getElementById("v-sources");
  actions = h("div", { class: "actions" });
  modes = h("div", { class: "src-modes", role: "group", "aria-label": "자료 표시 방식" },
    btn("간단히 보기", () => showDetails(false), { kind: "quiet small", attrs: { "data-key": "src-simple" } }),
    btn("자세한 설정", () => showDetails(true), { kind: "quiet small", attrs: { "data-key": "src-detailed" } }));
  guide = h("div");
  card = h("div");
  line = h("div", { class: "syncline-box" });
  autoNotesBox = h("div", { class: "stack" });
  autoBox = h("div", { class: "stack", id: "auto-card" });
  list = h("div", { class: "src-list" });
  left = h("div", { class: "stack src-left" });
  damaged = h("div");
  searchField = searchBox({ label: "자료 검색", placeholder: "자료 검색", key: "src-search", attrs: { maxlength: "100" },
    oninput: (value) => { query = value.trim(); paintList(); } });
  search = searchField.input;
  tree = h("div", { class: "cat-tree", role: "tree", "aria-label": "분류", onkeydown: onTreeKey, onclick: onTreeClick,
    oncontextmenu: onTreeMenu, ondragover: onDragOver, ondragleave: onDragLeave, ondrop: onDrop });
  fold = attachFold(tree, {
    key: "sources", project: () => app.state.id, prefs: { get: app.pref, set: app.setPref },
    nodes: () => {
      if (!cats || cats.error) return null;
      const parents = new Set(nodes().map((c) => c.parent));
      return nodes().map((c) => ({ id: c.id, parent: c.parent || null, folder: parents.has(c.id) }));
    },
    rowSelector: ".cat-row", getId: (row) => row.dataset.id, getLevel: (row) => Number(row.getAttribute("aria-level")),
    isFolder: (row) => row.hasAttribute("aria-expanded"), chevron: ".cat-chev", label: ".cat-name",
    active: () => (nodeOf(selected) ? selected : null), typeahead: true, rowToggles: () => false,
    onChange: () => { paintTree(); },
  });
  treeSelect = h("select", { "aria-label": "분류", "data-key": "cat-select", onchange: () => { selected = treeSelect.value; paintSources(); } });
  selectMore = iconButton("more", "고른 분류 메뉴", (e) => openMenu(e.currentTarget, categoryItems(selected)), { cls: "cat-selmore" });
  selectMore.setAttribute("data-key", "cat-selmore");
  newTop = btn("분류", () => createDialog(null), { kind: "quiet small cat-new", glyph: "plus", attrs: { "data-key": "cat-new" } });
  const orgButton = btn("정리", () => ao.menu("sources", orgButton), { kind: "quiet small cat-org", glyph: "spark", menu: true });
  const org = ao.attach(app, "sources", { button: orgButton, selected: () => [], inbox: false, refresh: () => loadCategories(), empty: () => nodes().length === 0,
    onMarks: () => { if (app.state.view === "sources") paintList(); },
    // AI가 넣은 자료만 다시 봅니다: 직접 넣은 자료는 그대로입니다 (autoorg.candidates_for "all").
    more: () => [{ label: "이미 분류된 자료 다시 정리…", icon: "spark", sub: "AI가 넣은 자료만 다시 봅니다",
      onSelect: () => ao.openRun("sources", { scope: "all" }) }] });
  side = h("div", { class: "src-side" }, searchField, fold.bar(), org.slot, tree,
    h("div", { class: "cat-narrow field" }, treeSelect, selectMore),
    h("div", { class: "cat-controls" }, newTop, orgButton));
  ao.decorate("sources", tree, (box) => [...box.querySelectorAll(".cat-row[data-id]")].filter((row) => row.dataset.id !== "all").map((row) => ({
    row, id: row.dataset.id, kind: row.dataset.id === "none" ? "inbox" : "folder", at: row.dataset.id === "none" ? row.querySelector(".cat-more") : row.querySelector(".cat-n") })));
  ao.decorate("sources", list, (box) => [...box.querySelectorAll(".src[data-source] .src-name")].map((row) => ({
    row, id: row.closest(".src").dataset.source, kind: "item" })));
  layout = h("div", { class: "src-layout" }, side, h("div", { class: "src-main" }, damaged, list, left));
  app.pane("sources", side, layout, { view: "sources", rail: false });
  column = h("div", { class: "column src-page" },
    h("div", { class: "pagehead" },
      h("div", { class: "pagehead-text src-title" }, h("h1", null, "자료"), modes),
      actions),
    guide, line, semanticLine(app), card, autoNotesBox, autoBox, layout);
  root.append(h("div", { class: "scroll", tabindex: "-1", role: "region", "aria-label": "자료 등록 내용" }, column));
}

// The bar names the project in app mode: it is rebuilt when the mode or the project changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = segHead(app, "sources");
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

// The clear button of the search box follows the text that was set from here.
function clearSearch() {
  search.value = "";
  search.dispatchEvent(new Event("input"));
}

export function reset() {
  detailOverrides.clear();
  liveChecks.clear();
  detailed = false;
  noPull = fullBuild = logsOpen = skippedOpen = false;
  kindFilter = skipSearch = "";
  lastPull = runningCard = null;
  reading = "";
  cats = catsError = catsLoading = null;
  filter = query = "";
  selected = "all";
  focused = null;
  fold?.reset();
  bundles.clear();
  docItems = { stamp: "", data: null };
  opened.clear();
  repo.reset();
  github.reset();
  clearSearch();
  autoOpen = false;
  lineFor = "";
  auto = autoError = autoDraft = null;
  autoAll = shownAuto = false;
  autoPainted = "";
  for (const node of [card, line, autoNotesBox, autoBox, list, left, guide, actions, tree, damaged]) fill(node);
}

export function enter() {
  ao.load().catch(() => {});  // show pending proposals on entry, without waiting for the menu
  loadCategories();
  loadAuto();
}

export function leave() { app.state.justSynced = false; }

const syncing = () => app.state.project?.busy === "sync";
// Whether the last sync, running or ended, was one askdb started by itself.
const automatic = () => !!(app.FEATURES.auto && app.state.project?.sync.auto);

export function paint() {
  const { project, review } = app.state;
  paintHead();
  if (!project) {
    layout.hidden = true;
    fill(card, skeleton());
    fill(line);
    fill(autoNotesBox);
    fill(autoBox);
    autoPainted = "";
    return;
  }
  paintActions();
  fill(guide, (!project.sources.length || detailed) && !project.warehouse.exists && app.stepsGuide());
  progress();
  paintLine();
  paintAuto();
  layout.hidden = false;
  paintSources();
  fill(left, review && leftOut(review));
  if (!cats && !catsError) loadCategories();
}

// The sync button goes away while a sync runs and comes back when it ends: the focus it held must not fall to the
// page body. `wantSync` is set by the press; the paints of the actions and of the card give it back (to 중지 while
// it runs), unless the person has moved on by then.
let wantSync = null;
function pressSync(button, work) {
  wantSync = button.getAttribute("data-key");
  const off = new AbortController();
  const drop = () => { wantSync = null; off.abort(); };
  addEventListener("pointerdown", drop, { signal: off.signal, capture: true });
  addEventListener("keydown", drop, { signal: off.signal, capture: true });
  return busy(button, work);
}

function holdSync() {
  if (!wantSync) return;
  const active = document.activeElement;
  if (active && active !== document.body && active.isConnected && !active.disabled) return;
  const found = root.querySelector(`[data-key="${CSS.escape(wantSync)}"]`);
  const target = found && !found.disabled ? found : root.querySelector('[data-key="sync-stop"]:not(:disabled)');
  if (!target) return;
  if (target === found) wantSync = null;
  target.focus({ preventScroll: true });
}

function showDetails(all) {
  if (detailed === all && !detailOverrides.size) return;
  detailed = all;
  detailOverrides.clear();
  // Never let a hidden option change the meaning of "지금 동기화".
  if (!all) noPull = fullBuild = autoOpen = false;
  paint();
}

function paintActions() {
  const { project, justSynced } = app.state;
  const sources = project.sources;
  for (const [name, check] of liveChecks) {
    const site = sources.find((source) => source.name === name);
    if (!site || !liveOn(site) || site.url !== check.url || site.live_agreed !== check.agreed) liveChecks.delete(name);
  }
  modes.hidden = !sources.length;
  modes.firstElementChild.setAttribute("aria-pressed", String(!detailed));
  modes.lastElementChild.setAttribute("aria-pressed", String(detailed));
  const remote = sources.some((s) => s.type === "github" || s.type === "site");
  const sync = project.sync;
  shownAuto = syncing() && automatic();
  const open = actions.querySelector("details")?.open;
  fill(actions, [
    detailed && sources.length > 0 && !syncing() && h("details", { class: "options", open }, summary("옵션", { "data-key": "sync-options" }),
      h("div", { class: "card panel" }, remote && h("label", { class: "check" },
        h("input", { type: "checkbox", checked: noPull, "data-key": "no-pull", onchange: (e) => { noPull = e.target.checked; } }),
        h("span", null, "원격 자료는 새로 받지 않기")), h("label", { class: "check" },
        h("input", { type: "checkbox", checked: fullBuild, "data-key": "full-build", onchange: (e) => { fullBuild = e.target.checked; } }),
        h("span", null, "전체 다시 만들기 (바뀌지 않은 파일도 처음부터 읽기)")))),
    project.warehouse.exists && !syncing() && !justSynced && btn("동기화 상세보기", () => syncDetails(), { attrs: { "data-key": "sync-detail" } }),
    btn("자료 추가", () => openAdd(), { glyph: "plus", attrs: { "data-key": "add-source" } }),
    shownAuto && btn("자동 동기화 중 · 중지", (e) => busy(e.currentTarget, stop), { glyph: "stop", attrs: { "data-key": "auto-stop" } }),
    sources.length > 1 && !syncing() && btn("선택 동기화…", chooseSyncSources,
      { attrs: { "data-key": "sync-select" } }),
    sources.length > 0 && !syncing() && btn("지금 동기화", (e) => pressSync(e.currentTarget, start),
      { kind: justSynced ? "" : "primary", glyph: "sync", attrs: { "data-key": "sync" } }),
  ]);
  holdSync();
}

// --- sync ---------------------------------------------------------------------------------------

export function syncInfo() {
  const { project } = app.state;
  const events = project.sync.events;
  const last = (stage) => events.filter((e) => e.stage === stage).pop();
  const now = events.filter((e) => e.stage !== "log").pop();
  lastPull = last("pull") || lastPull;
  // The server keeps the last events only: after a reload the position comes from the source name.
  const n = lastPull?.n || project.sources.length || 1;
  const at = project.sources.findIndex((s) => s.name === now?.source) + 1;
  const i = lastPull && (!now?.source || lastPull.source === now.source) ? lastPull.i : at || 1;
  const part = now?.total !== undefined ? now.done / Math.max(1, now.total) : 0;
  const quick = !!project.sync.quick;
  const table = {
    pull: ["자료 가져오는 중", 1, 10 * (i - 1) / n, now?.source],
    crawl: ["사이트 수집하는 중", 1, 10 * ((i - 1) + part) / n,
      `페이지 ${count(now?.done)}/최대 ${count(now?.total)} · ${now?.source}${now?.render ? ` · ${now.render}` : ""}`],
    load: ["파일 읽는 중", 2, 10 + 70 * ((i - 1) + part) / n, `${now?.source} · 파일 ${count(now?.done)}/${count(now?.total)}`],
    model: ["분석용 데이터 만드는 중", 3, 85],
    swap: ["마무리하는 중", 4, 97],
    swap_wait: ["새 자료 반영 준비 중", 4, 97, "진행 중인 답변은 그대로 이어집니다. 새로 시작하는 질문에는 반영이 끝난 자료를 사용합니다."],
    swapped: ["마무리하는 중", 4, 99],
    done: ["마무리하는 중", 4, 100],
  };
  let [label, step, percent, detail] = table[now?.stage] || ["시작하는 중", 1, null, ""];
  if (now?.stage === "pull" && now.wiki) label = "위키 받는 중";
  // An Outlook data file tells its folders (mailbox.py): 폴더 n/m · 메일 x건 새로.
  if (now?.stage === "load" && now.unit === "folder") {
    label = "메일 읽는 중";
    detail = `${now.source} · 폴더 ${num(now.done)}/${num(now.total)} · 메일 ${num(now.new || 0)}건 새로`;
  }
  if (now?.parallel?.length > 1) {
    label = `자료 ${num(now.parallel.length)}개 동시 동기화 중`;
    detail = now.parallel.join(" · ") + (now.unit === "folder" ? ` · ${now.source} 새 메일 ${num(now.new || 0)}통` : "");
    percent = null;
  }
  // A quick sync reads only the files added to the bundles. When it has to build everything
  // after all, its load events name other sources too, and the ordinary words stay.
  const added = project.sources.some((s) => s.type === "files" && s.name === now?.source);
  if (quick && (added || !now || now.stage === "log")) {
    label = now?.total !== undefined ? `첨부 파일 읽는 중 · ${now.done}/${now.total}` : "첨부 파일 읽는 중";
    percent = now?.total !== undefined ? 90 * part : null;
    detail = now?.source ? upload.shownName(now.source) : "";
  }
  return { label, step, quick, percent: Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : null, detail: detail || "",
    logs: events.filter((e) => e.stage === "log").slice(-5).map((e) => e.message) };
}

const count = (n) => (typeof n === "number" ? num(n) : "?");

// The name of the file being read: one quiet line that the next one replaces. It is kept out of
// screen readers (the title and the bar say how far the sync is). Without a name the last one fades.
let shownItem = "";
export function itemLine(node) {
  const name = app.state.project.sync.item || "";
  node.classList.toggle("gone", !name);
  if (name && (name !== shownItem || !node.firstChild)) fill(node, h("span", null, name));
  if (name) shownItem = name;
  return node;
}
export const itemNode = () => h("p", { class: "small muted sync-item gone", "aria-hidden": "true" });

// Repaints the sync card only, so that polling never disturbs the rest of the view.
export function progress() {
  const { project } = app.state;
  if (!project) return;
  if (syncing()) {
    if (!runningCard) {
      runningCard = buildRunning();
      fill(card, runningCard.node);
      paintActions();
    } else if (shownAuto !== automatic()) {
      paintActions();
    }
    updateRunning();
    paintLine();
    holdSync();
    return;
  }
  if (runningCard) loadAuto();  // a sync just ended: the history and the next time have moved
  runningCard = lastPull = null;
  reading = "";
  if (asking) {  // pressed, and the server has not answered yet
    fill(card, h("div", { class: "card sync pad sync-running", "data-key": "sync-asking" },
      h("div", { class: "head" }, h("span", { class: "spin", "aria-hidden": "true" }),
        h("div", { class: "grow" }, h("b", { class: "title", "aria-live": "polite" }, "동기화를 시작하는 중…"),
          h("p", { class: "small muted" }, "서버에 요청을 보냈습니다. 곧 진행 상황이 나타납니다.")))));
    paintLine();
    return;
  }
  fill(card, restingCard());
  paintLine();
  holdSync();
}

function buildRunning() {
  const title = h("b", { class: "title", "aria-live": "polite" });
  const meta = h("p", { class: "small muted num" });
  const bar = h("progress", { max: "100", "aria-label": "동기화 진행" });
  const detail = h("p", { class: "small muted num sync-detail" });
  const item = itemNode();
  const log = h("pre", { class: "code", lang: "en" });
  const where = h("p", { class: "small muted" }, "서버에서 실행 중입니다. 다른 메뉴로 가거나 창을 닫아도 멈추지 않습니다. "
    + `그동안 대화는 이전 동기화 데이터로 답합니다. ${SYNC_WORDS.panel}`);
  const late = h("div");
  const details = h("details", { hidden: true, open: logsOpen, ontoggle: (e) => { logsOpen = e.target.open; } },
    summary("자세한 기록"), log);
  const cancel = btn("중지", (e) => busy(e.currentTarget, stop), { kind: "small", glyph: "stop", attrs: { "data-key": "sync-stop" } });
  const node = h("div", { class: "card sync pad sync-running" },
    h("div", { class: "head" }, h("span", { class: "spin", "aria-hidden": "true" }), h("div", { class: "grow" }, title, meta), cancel),
    bar, item, detail, late, where, details);
  return { node, title, meta, bar, detail, item, log, details, late, where, lateFor: -1 };
}

async function stop() {
  try {
    await app.api(`${app.base()}/sync/cancel`, "POST");
  } catch (error) {
    app.fail(error);
  }
}

function updateRunning() {
  const info = syncInfo();
  // The row of the source being read says 받는 중: repainted when the sync moves to another one.
  const events = app.state.project.sync.events.filter((e) => e.stage !== "log");
  const on = ["pull", "crawl", "load"].includes(events.at(-1)?.stage) ? events.at(-1).source : "";
  if (on !== reading) {
    reading = on;
    paintList();
  }
  const ui = runningCard;
  const set = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const since = duration(app.state.project.sync.started_at);
  const follow = !!app.state.project.sync.follow_up;
  set(ui.title, follow ? `${SYNC_WORDS.followUpRunning} · ${info.label}` : info.quick ? info.label : `동기화 중 · ${info.label}`);
  set(ui.meta, info.quick ? since : `${info.step}/4 단계 · ${since}`);
  if (info.percent === null) ui.bar.removeAttribute("value");
  else ui.bar.value = info.percent;
  set(ui.detail, info.detail);
  itemLine(ui.item);
  // No sign of life for a while: said, with what was read last, instead of a bar that only looks frozen.
  const job = jobs.jobOf("sync");
  const quiet = jobs.stalled(job);
  const step = quiet ? Math.floor(quiet / 15) : -1;
  if (step !== ui.lateFor) {
    ui.lateFor = step;
    fill(ui.late, quiet > 0 && callout("warn", h("p", null, `${quiet}초째 진행이 없습니다.${job.item ? ` 마지막: ${job.item}.` : ""} `
      + "큰 파일은 오래 걸릴 수 있습니다. 기다리거나 중지하세요."), { head: "아직 실행 중일까요?",
      action: btn("작업 보기", () => jobs.open(), { kind: "small", attrs: { "data-key": "sync-late" } }) }));
  }
  if (job && !job.chat) set(ui.where, "서버에서 실행 중입니다. 다른 메뉴로 가거나 창을 닫아도 멈추지 않습니다. 완료되면 읽은 자료 수와 AI 연결 상태를 확인하세요.");
  ui.details.hidden = !info.logs.length;
  set(ui.log, info.logs.join("\n"));
}

// The one line under the title: how the last sync went, and at the right the automatic sync.
function paintLine() {
  const { project, meta } = app.state;
  if (!project || syncing()) {
    lineFor = "";
    fill(line);
    return;
  }
  const { warehouse, sources } = project;
  const stamp = JSON.stringify([warehouse, sources.length, meta.counts, project.sync.error, project.sync.result?.failed_sources, detailed, autoLabel(), autoOpen, app.FEATURES.auto]);
  if (stamp === lineFor) return;
  const focused = line.contains(document.activeElement) && document.activeElement.getAttribute("data-key");
  lineFor = stamp;
  let state = null;
  if (project.sync.error || project.sync.result?.failed_sources?.length) {
    state = statusLine("warn", "warn", "동기화 확인 필요", "실패한 자료와 마지막 성공 시각을 확인하고 다시 시도하세요.");
  } else if (!warehouse.exists) {
    state = sources.length > 0 && statusLine("clock", "", "아직 동기화하지 않았습니다.",
      "자료를 읽어 분석용 데이터로 만듭니다. 자료가 많으면 몇 분 걸릴 수 있습니다.");
  } else if (!meta.counts?.tables && meta.counts?.docs === 0) {
    state = statusLine("warn", "warn", "검색할 자료가 없습니다.", "폴더에 파일을 추가하거나 가져오지 못한 항목을 확인하세요.");
  } else if (warehouse.stale) {
    state = statusLine("warn", "warn", "바뀐 내용이 있습니다.", "동기화하면 반영됩니다.");
  } else {
    const counts = meta.counts;
    state = statusLine("tick", "good", `${when(warehouse.synced_at)}에 동기화했습니다.`, counts
      && [`표 ${num(counts.tables)}개와 문서 ${num(counts.docs)}개를 읽었습니다.`,
        counts.skipped > 0 && `가져오지 못한 항목 ${num(counts.skipped)}개.`].filter(Boolean).join(" "));
  }
  const withAuto = detailed && app.FEATURES.auto && sources.length > 0;
  fill(line, (state || withAuto) && h("div", { class: "syncline" }, state || h("div", { class: "syncline-text" }), withAuto && autoToggle()));
  if (focused) line.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus();
}

const statusLine = (glyph, tone, title, text) => h("div", { class: "syncline-text" }, icon(glyph, tone),
  h("b", { class: "title" }, title), text && h("span", { class: "small muted" }, text));

// "1시간마다", "매일 09:00", "매주 월요일 09:00 · 07:00–22:00": what the schedule is.
function autoWords(data) {
  const base = data.every === "custom" ? `${data.hours}시간마다`
    : data.every === "weekly" ? `매주 ${DAYS[data.day] || ""} ${data.at || ""}`
      : data.every === "weekdays" ? `평일 매일 ${data.at || ""}`
        : data.every === "24h" ? `매일 ${data.at || ""}`
          : EVERY.find(([value]) => value === data.every)?.[1] || data.every;
  return `${base.trim()}${data.window ? ` · ${data.window.from}–${data.window.to}` : ""}`;
}

// "자동 동기화 1시간마다", "자동 동기화 끔": what the automatic sync is set to.
function autoLabel() {
  const data = auto || app.state.status?.auto;
  if (!data) return "자동 동기화";
  if (data.every === "off") return "자동 동기화 끔";
  return `자동 동기화 ${auto ? autoWords(data) : (EVERY.find(([value]) => value === data.every)?.[1] || data.every)}${data.paused ? " · 멈춤" : ""}`;
}

function autoToggle() {
  const button = btn(autoLabel(), () => { autoOpen = !autoOpen; paintLine(); paintAuto(); },
    { kind: "quiet small", glyph: "clock", attrs: { "data-key": "auto-toggle", "aria-expanded": String(autoOpen), "aria-controls": "auto-card" } });
  button.append(icon("chev-down", "chev"));
  return button;
}

const SYNC_STATES = { failed: "실패", partial: "일부 반영", excluded: "제외", empty: "결과 없음", ready: "반영", reused: "재사용" };
const SYNC_INFO = {
  failed: "파일을 열 수 있는지 확인한 뒤 다시 동기화하세요.",
  partial: "일부 내용만 반영했습니다.",
  excluded: "자료의 포함·제외 규칙이나 파일 형식을 확인하세요.",
  empty: "읽었지만 저장할 문서나 표가 없습니다.",
  ready: "이번에 읽어 반영했습니다.",
  reused: "변경이 없어 이전 결과를 사용했습니다.",
};

function syncDetails(initial = "") {
  const base = app.base();
  let seq = 0, timer = 0, state = "", query = "", offset = 0, limit = 50, changed = false;
  const source = h("select", { class: "input", "aria-label": "자료 선택", "data-key": "detail-source",
    onchange: () => request(0) }, h("option", { value: "" }, "전체 자료"),
    app.state.project.sources.map((s) => h("option", { value: s.name, selected: initial === s.name }, labelOf(s))));
  const search = searchBox({ label: "파일명 또는 사유 검색", placeholder: "파일명 또는 사유 검색",
    key: "detail-search", attrs: { maxlength: "200" }, oninput: (v) => { query = v; request(0, 220); } });
  const intro = h("p", { class: "small muted" });
  const filters = h("div", { class: "sd-filter", role: "group", "aria-label": "처리 상태" });
  const notice = h("div", { class: "sd-info" });
  const rows = h("div", { class: "sd-rows", role: "list", "aria-label": "동기화 항목" });
  const count = h("span", { role: "status", class: "small num" });
  const prev = btn("이전", () => request(offset - limit), { kind: "small", attrs: { "data-key": "detail-prev" } });
  const next = btn("다음", () => request(offset + limit), { kind: "small", attrs: { "data-key": "detail-next" } });
  prev.disabled = next.disabled = true;
  const dialog = openDialog({ title: "동기화 상세보기", cls: "sync-detail", wide: true,
    body: [intro, h("div", { class: "sd-controls" }, source, search), filters, notice, rows],
    footer: [count, prev, next, btn("닫기", () => dialog.close(), { kind: "primary" })],
    onClose: () => {
      clearTimeout(timer);
      seq++;
      if (changed && base === app.base()) app.loadProject().catch(app.fail);
    } });

  async function toggleFile(button, row) {
    const excluded = !row.excluded;
    button.disabled = true;
    try {
      await app.api(`${base}/sync/exclusion`, "POST", { source: row.source, path: row.path, excluded });
      if (base !== app.base()) return;
      changed = true;
      if (rows.isConnected) request(offset, 0, rows.scrollTop);
      else await app.loadProject();
      toast(excluded ? "제외 목록에 추가했습니다. 다음 동기화부터 적용됩니다." : "제외를 해제했습니다. 다음 동기화에서 다시 확인합니다.");
    } catch (err) {
      button.disabled = false;
      app.fail(err);
    }
  }

  function request(start, delay = 0, scroll = 0) {
    const id = ++seq;
    clearTimeout(timer);
    count.textContent = "불러오는 중…";
    prev.disabled = next.disabled = true;
    timer = setTimeout(async () => {
      const args = new URLSearchParams({ source: source.value, state, q: query, offset: String(start) });
      try {
        const data = await app.api(`${base}/sync/details?${args}`);
        if (id !== seq || !rows.isConnected || app.base() !== base) return;
        if (!data.available && data.future && state !== "future") {
          state = "future";
          request(0);
          return;
        }
        if (!data.available && state !== "future") {
          intro.textContent = "아직 볼 수 있는 기록이 없습니다. 자료를 동기화하면 여기에 결과가 표시됩니다.";
          fill(filters); fill(notice); fill(rows); count.textContent = "기록 없음";
          return;
        }
        if (start && !data.rows.length) { request(Math.max(0, start - limit)); return; }
        offset = data.offset; limit = data.limit;
        const mode = { all: "전체 동기화", selected: "선택 동기화", quick: "빠른 동기화 · 새 파일만" }[data.mode];
        intro.textContent = state === "future" ? "동기화 제외 목록 · 원본은 유지됩니다. 해제한 파일은 다음 동기화에서 다시 확인합니다."
          : `마지막 완료 · ${when(data.at)} · ${mode} · 제외 설정은 다음 동기화부터 적용됩니다.`;
        const active = filters.querySelector(":focus")?.dataset.key;
        const option = (k, name, n) => btn(`${name} ${num(n)}`, () => { state = k; request(0); },
          { kind: "small", attrs: { "aria-pressed": String(state === k), "data-key": "detail-" + (k || "all") } });
        fill(filters, option("", "전체", total(data.counts)), Object.entries(SYNC_STATES).map(([k, label]) =>
          option(k, label, data.counts?.[k] || 0)), option("future", "제외 목록", data.future));
        if (active) filters.querySelector(`[data-key="${CSS.escape(active)}"]`)?.focus({ preventScroll: true });
        const held = data.retained.filter((name) => !source.value || name === source.value);
        const warnings = data.warnings.filter(([name]) => !source.value || name === source.value || name === "-");
        if (state === "future") fill(notice);
        else fill(notice, held.length > 0 && h("p", { class: "help" }, "선택하지 않아 이전 자료 유지 · " + held.join(", ")),
          source.value && !data.sources.includes(source.value) && h("p", { class: "help" }, "마지막 동기화 이후 추가된 자료입니다."),
          warnings.map(([name, path, why]) => h("p", { class: "help" }, [name, path, why].join(" · "))));
        const first = data.matched ? offset + 1 : 0;
        count.textContent = data.matched ? `${num(first)}–${num(offset + data.rows.length)} / ${num(data.matched)}건` : "0건";
        prev.disabled = offset === 0;
        next.disabled = offset + data.limit >= data.matched;
        fill(rows, data.rows.length ? data.rows.map((r) => h("div", { class: "sd-row", role: "listitem" },
          h("span", { class: "chip " + ({ failed: "crit", partial: "warn", ready: "ok" }[r.state] || "") }, r.state === "future" ? "제외 설정" : SYNC_STATES[r.state]),
          h("div", null, h("strong", { class: "sd-path" }, r.path),
            h("p", { class: "small muted" }, [r.source, r.reason || SYNC_INFO[r.state]].join(" · "))),
          h("div", { class: "sd-actions" },
          btn(r.excluded ? "제외 해제" : "앞으로 제외", (e) => toggleFile(e.currentTarget, r), { kind: "small",
            attrs: { "data-key": "detail-toggle-" + r.source + "/" + r.path, "aria-label": [r.source, r.path, r.excluded ? "제외 해제" : "앞으로 동기화에서 제외"].join(" ") } }),
          !r.excluded && r.state === "failed" && UNREAD[kindOf(r.reason)] && btn("다시 시도", (e) => {
            dialog.close();
            retrySkipped(e.currentTarget, { source: r.source, path: r.path });
          }, { kind: "small", attrs: { "aria-label": r.path + " 다시 시도" } }))))
          : h("p", { class: "sd-empty" }, state === "future" && !query ? "직접 제외한 파일이 없습니다." : query || state ? "조건에 맞는 항목이 없습니다." : "이번에 처리한 파일이 없습니다."));
        rows.scrollTop = scroll;
      } catch (err) {
        if (id !== seq || !rows.isConnected) return;
        fill(rows, h("p", { role: "alert" }, "동기화 기록을 불러오지 못했습니다."), btn("다시 불러오기", () => request(0)));
        count.textContent = "조회 실패";
      }
    }, delay);
  }
  request(0);
}


function restingCard() {
  const { project, status, justSynced } = app.state;
  const { sync, warehouse } = project;
  const partial = sync.result?.mailbox_failures || sync.result?.failed_sources?.length;
  const failed = sync.error && callout("crit", [
    h("p", null, partial ? "읽지 못한 자료가 있습니다. 자료별 적재 결과와 제외 사유를 확인하세요."
      : warehouse.exists ? "이전 데이터는 그대로입니다." : "자료를 확인한 뒤 다시 시도하세요."),
    codeBlock(sync.error),
    Object.entries(sync.source_errors || {}).map(([name, reason]) =>
      h("p", null, h("strong", null, name), " · ", reason)),
  ], { head: "동기화하지 못했습니다.", action: btn("다시 시도", (e) => busy(e.currentTarget, () => start(sync.selected_sources)),
    { kind: "small", attrs: { "data-key": "sync-retry" } }) });
  // An automatic sync that gave way is told in its history, not here.
  const cancelled = sync.cancelled && !automatic() && callout("info",
    h("p", null, warehouse.exists ? "동기화를 중지했습니다. 이전 데이터는 그대로입니다." : "동기화를 중지했습니다."));
  // Repository snapshots have their own result schema. They do not rebuild the
  // tables, metrics or problem list, and their skipped field contains rows.
  if (justSynced && !failed && !cancelled && Array.isArray(sync.result?.published)) {
    const { published, documents, needs_full: rebuild, skipped } = sync.result;
    const changed = published.length ? `저장소 ${num(published.length)}개 반영 · 문서 ${num(documents ?? 0)}개`
      : "새로 반영한 저장소가 없습니다.";
    return h("div", { class: "card sync pad", "data-key": "sync-published" },
      h("div", { class: "row" }, h("p", { class: "grow" }, changed),
        warehouse.exists && btn("동기화 상세보기", () => syncDetails(), { attrs: { "data-key": "sync-detail" } })),
      skipped?.length > 0 && h("p", { class: "help" }, `건너뛴 항목 ${num(skipped.length)}개`),
      rebuild?.length > 0 && h("p", { class: "help" }, "남은 변경 사항을 반영하려면 ‘지금 동기화’를 누르세요."));
  }
  const stats = (justSynced || partial) && sync.result;
  const why = stats && breakdown(stats.skipped_by_reason);
  const files = stats && (readingLine(stats) || filesLine(stats));
  const next = stats && h("div", { class: "row" },
    h("div", { class: "stats grow" }, [`표 ${num(stats.tables)}`, `문서 ${num(stats.docs)}`, `표 연결 ${num(stats.joins)}`,
      `계산식 ${num(stats.metrics)}`, docItemsOf(stats)].filter(Boolean).map((t) => h("span", { class: "chip" }, t)),
    stats.problems?.length > 0 && h("span", { class: "chip crit" }, icon("warn"), `문제 ${stats.problems.length}`)),
    btn("동기화 상세보기", () => syncDetails(), { attrs: { "data-key": "sync-detail" } }),
    status?.ai.ready && (stats.tables || stats.docs) && !stats.mailbox_failures && !stats.failed_sources && btn("질문하러 가기", () => app.go("ask"), { kind: "primary", attrs: { "data-key": "go-ask" } }));
  if (!failed && !cancelled && !stats) return null;
  return [failed || cancelled, stats && h("div", { class: "card sync pad" },
    stats.selected_sources && h("p", { class: "small", "data-key": "sync-selected-result" },
      `동기화한 자료 ${stats.selected_sources.join(", ")}`),
    stats.unchanged && h("p", { class: "small muted" }, stats.note),
    stats.tables > 0 && !partial && !stats.unchanged && h("p", { class: "help" },
      "표의 연결 관계와 계산식을 자동으로 확인했습니다.", stats.broken_metrics > 0 && " 사용할 수 없는 계산식은 답변에서 제외합니다."),
    stats.outlook_notes?.map((note) => h("p", { class: "help" }, note)),
    !sync.source_errors && stats.mailbox_failures && callout("warn", Object.entries(stats.mailbox_failures)
      .map(([name, reason]) => h("p", null, h("strong", null, name), " · ", reason))),
    files && h("p", { class: "small num", "data-key": "sync-files" }, files),
    why && h("p", { class: "small muted num" }, `제외 ${num(total(stats.skipped_by_reason))}개 · ${why}`), next)];
}

// The press is answered at once: the card says the request went out before the server answers, and every
// answer is said (started, already running, refused), never nothing.
let asking = false;
export async function start(only = null) {
  if (asking) return;
  const word = only ? "선택 동기화" : fullBuild ? "전체 동기화" : "동기화";
  const done = jobs.starting(word);
  asking = true;
  progress();
  try {
    const base = app.base();
    const close = osInfo().kind === "windows" && await beforeSync(app, only);
    if (close === null || app.base() !== base) return;
    app.state.justSynced = false;
    await app.api(`${app.base()}/sync`, "POST", { pull: !noPull, ...(close ? { outlook_close: true } : {}),
      ...(only ? { sources: only } : fullBuild ? { full: true } : {}) });
    if (!only) fullBuild = false;  // once
    lastPull = runningCard = null;
    await app.loadProject();
    toast(`${word}를 시작했습니다. 서버에서 실행되므로 다른 메뉴로 가도 계속됩니다.`);
  } catch (error) {
    if (error.code === "busy") jobs.refused(error);
    else app.fail(error);
  } finally {
    asking = false;
    done();
    progress();
  }
  app.render();
  app.schedule();
}

function chooseSyncSources() {
  const { sources } = app.state.project;
  const rows = sources.map((source) => ({ source, box: h("input", { type: "checkbox" }) }));
  const go = btn("선택 동기화", () => {
    const names = rows.filter(({ box }) => box.checked).map(({ source }) => source.name);
    if (!names.length) return;
    dialog.close();
    start(names);
  }, { kind: "primary", attrs: { "data-key": "sync-select-start", disabled: true } });
  const update = () => { go.disabled = !rows.some(({ box }) => box.checked); };
  for (const { box } of rows) box.addEventListener("change", update);
  const dialog = openDialog({ title: "동기화할 자료 선택",
    body: [h("p", { class: "help" }, "선택한 자료만 원본에서 읽습니다. 나머지는 마지막으로 동기화한 데이터를 사용합니다."),
      ...rows.map(({ source, box }) => h("label", { class: "check" }, box, labelOf(source)))],
    footer: [btn("취소", () => dialog.close()), go] });
}

// After files were added or deleted: read them in, without fetching anything remote. A quick sync
// builds everything by itself when appending is not enough (a deleted file).
async function syncFiles(base) {
  try {
    await app.api(`${base}/sync`, "POST", { quick: true });
  } catch (error) {
    if (error.code === "busy") jobs.refused(error);
    else app.fail(error);
  }
  if (base !== app.base()) return;
  app.state.justSynced = false;
  lastPull = runningCard = null;
  await reloadProject();
  app.schedule();
}

async function reloadProject() {
  try {
    await app.loadProject();
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

// --- categories ---------------------------------------------------------------------------------

// --- automatic sync -----------------------------------------------------------------------------

function loadAuto() {
  if (!app.FEATURES.auto || !app.state.id) return;
  const base = app.base();
  app.api(`${base}/autosync`).then((data) => {
    if (base !== app.base()) return;
    auto = data;
    autoError = null;
    paintAuto();
  }, (error) => {
    if (base !== app.base()) return;
    autoError = error;
    paintAuto();
  });
}

// `more` holds what the form sets besides the interval; the pause switch sends none and the server keeps them.
async function saveAuto(every, at, paused, more = {}) {
  const base = app.base();
  try {
    const data = await app.api(`${base}/autosync`, "PUT", { every, at: FIXED.has(every) ? at : null, paused, ...more });
    if (base !== app.base()) return;
    auto = data;
    autoDraft = autoError = null;
    await app.loadStatus();
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

// Rebuilt only when what it shows changed: a poll must not take the focus out of the time field.
function paintAuto() {
  if (!app.FEATURES.auto || !app.state.project) return;
  const stamp = JSON.stringify([auto, autoError?.message, autoDraft?.every, autoDraft?.limit, autoAll, syncing(), autoOpen]);
  if (stamp === autoPainted) return;
  autoPainted = stamp;
  paintLine();
  if (autoError) {
    fill(autoNotesBox, callout("crit", h("p", { class: "message" }, autoError.message), { head: "자동 동기화 설정을 불러오지 못했습니다.",
      action: btn("다시 시도", () => { autoError = null; loadAuto(); }, { kind: "small", attrs: { "data-key": "auto-retry" } }) }));
    fill(autoBox);
    return;
  }
  if (!auto) {
    fill(autoNotesBox);
    fill(autoBox);
    return;
  }
  fill(autoNotesBox, autoNotes());
  fill(autoBox, autoOpen && [autoForm(), autoRuns()]);
}

// The schedule has its own rows (설정 › 동기화) unless it is the old single one or none: then the form below edits it.
function autoMany() {
  const entries = auto?.entries;
  return Array.isArray(entries) && entries.length > 0 && !(entries.length === 1 && entries[0].legacy);
}

// A pause or a resume of a schedule of rows keeps the rows: the old body would write one schedule over them.
async function savePause(value) {
  if (!autoMany()) return saveAuto(auto.every, auto.at, value);
  const base = app.base();
  try {
    const rows = auto.entries.map(({ next, legacy, ...entry }) => entry);
    const data = await app.api(`${base}/autosync`, "PUT", { entries: rows, paused: value, catch_up: auto.catch_up });
    if (base !== app.base()) return;
    auto = data;
    autoDraft = autoError = null;
    await app.loadStatus();
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

const openSyncSettings = () => (app.openSyncSettings ? app.openSyncSettings() : app.go("settings"));

function autoNotes() {
  const on = auto.every !== "off";
  return [
    auto.damaged && callout("warn", h("p", null, "설정 파일을 읽을 수 없어 꺼진 상태입니다. 저장하면 새로 쓰고, 이전 파일은 autosync.json.bad로 남깁니다.")),
    on && auto.paused && callout(auto.fails >= 3 ? "crit" : "info",
      h("p", null, auto.fails >= 3 ? "연속 3번 실패해 자동 동기화를 멈췄습니다. 아래 기록에서 사유를 확인하세요."
        : "자동 동기화를 일시 중지했습니다. 설정한 주기는 그대로입니다."), {
        action: btn("다시 켜기", (e) => busy(e.currentTarget, () => savePause(false)), { kind: "small", attrs: { "data-key": "auto-resume" } }),
      }),
    on && !auto.paused && auto.yields >= 3 && callout("warn", h("p", null, "자동 동기화가 다른 작업으로 3번 연속 미뤄졌습니다. 지금 동기화하거나 시각을 바꾸세요."), {
      action: !syncing() && btn("지금 동기화", (e) => pressSync(e.currentTarget, start), { kind: "small", attrs: { "data-key": "auto-now" } }),
    }),
  ];
}

// What the form shows: the saved settings with the person's unsaved choices over them.
function autoValues() {
  const draft = autoDraft || {};
  const saved = auto.window;
  return {
    every: draft.every ?? auto.every, at: draft.at ?? auto.at ?? "09:00", day: draft.day ?? auto.day ?? 0,
    hours: draft.hours ?? auto.hours ?? 3, limit: draft.limit ?? Boolean(saved), from: draft.since ?? saved?.from ?? "07:00",
    to: draft.until ?? saved?.to ?? "22:00", catchUp: draft.catchUp ?? auto.catch_up,
  };
}

// The request body for what the form shows: only what the chosen interval uses.
function autoBody(v) {
  const interval = !FIXED.has(v.every);
  return { day: v.every === "weekly" ? Number(v.day) : null, hours: v.every === "custom" ? Number(v.hours) : null,
    window: interval && v.limit ? { from: v.from, to: v.to } : null, catch_up: v.catchUp };
}

function autoValid(v) {
  if (v.every === "off") return true;
  if (FIXED.has(v.every) && !v.at) return false;
  if (v.every === "custom" && !(Number.isInteger(Number(v.hours)) && Number(v.hours) >= 1 && Number(v.hours) <= MAX_HOURS)) return false;
  return !(!FIXED.has(v.every) && v.limit && (!v.from || !v.to || v.from === v.to));
}

function autoForm() {
  const v = autoValues();
  const interval = v.every !== "off" && !FIXED.has(v.every);
  const draft = (change, repaint) => { autoDraft = { ...autoDraft, ...change }; repaint ? paintAuto() : check(); };
  const unchanged = () => {
    const now = autoValues(), body = autoBody(now), kept = autoBody({ ...now, every: auto.every, day: auto.day ?? 0, hours: auto.hours ?? 3,
      limit: Boolean(auto.window), from: auto.window?.from ?? "07:00", to: auto.window?.to ?? "22:00", catchUp: auto.catch_up });
    return !auto.damaged && now.every === auto.every && JSON.stringify(body) === JSON.stringify(kept)
      && (!FIXED.has(now.every) || now.at === auto.at);
  };
  const save = btn("저장", (e) => busy(e.currentTarget, () => saveAuto(autoValues().every, autoValues().at, false, autoBody(autoValues()))),
    { attrs: { "data-key": "auto-save" } });
  const check = () => { save.disabled = unchanged() || !autoValid(autoValues()); };
  const select = h("select", { "data-key": "auto-every", onchange: (e) => draft({ every: e.target.value }, true) },
    EVERY.map(([value, label]) => h("option", { value, selected: value === v.every }, label)));
  const day = h("select", { "data-key": "auto-day", onchange: (e) => draft({ day: Number(e.target.value) }) },
    DAYS.map((label, index) => h("option", { value: String(index), selected: index === Number(v.day) }, label)));
  const time = (key, value, name, label) => h("input", { type: "time", class: "input", value, "data-key": key, "aria-label": label,
    oninput: (e) => draft({ [name]: e.target.value }) });
  const hours = h("input", { type: "number", class: "input", min: "1", max: String(MAX_HOURS), step: "1", value: String(v.hours),
    "data-key": "auto-hours", oninput: (e) => draft({ hours: e.target.value }) });
  check();
  const timing = "askdb가 켜져 있을 때만 실행됩니다. 이 컴퓨터의 시각을 따릅니다.";
  const parallel = "질문을 보내도 동기화는 계속됩니다. 답변에는 마지막으로 동기화를 마친 자료를 사용합니다.";
  const last = auto.history[auto.history.length - 1];
  const next = auto.every === "off" ? "꺼져 있습니다."
    : auto.paused ? "멈춰 있습니다."
      : auto.running ? "지금 자동 동기화 중입니다."
        : auto.next && new Date(auto.next) > new Date() ? `다음 동기화: ${when(auto.next)}`
          : "다음 동기화: 실행 순서를 기다리고 있습니다.";
  const line = auto.every === "off" ? next
    : [autoMany() && auto.summary ? auto.summary : autoWords(auto), last && `마지막 ${when(last.ended_at)} ${(RUNS[last.result] || [last.result])[0]}`,
      auto.running || auto.paused || !auto.next || new Date(auto.next) <= new Date() ? next.replace(/^다음 동기화: /, "다음 ") : `다음 ${when(auto.next)}`]
      .filter(Boolean).join(" · ");
  // The switch pauses what is set; the saved schedule stays. It is only there while a schedule is on.
  const pause = auto.every !== "off" && !auto.damaged && switchControl({ label: "일시 중지", checked: auto.paused, key: "auto-pause",
    onchange: (value) => savePause(value) });
  if (autoMany()) {
    return h("div", { class: "card pad stack autocard" },
      h("h2", { class: "section-title" }, "자동 동기화"),
      h("p", { class: "num", "data-key": "auto-summary" }, auto.summary || `예약 ${num(auto.entries.length)}건`),
      h("p", { class: "small num", role: "status", "data-key": "auto-status" }, line),
      pause,
      btn("설정 › 동기화에서 바꾸기", openSyncSettings, { kind: "small", attrs: { "data-key": "auto-open-settings" } }),
      h("p", { class: "help" }, `${timing} 같은 시각의 예약은 하나로 합쳐 실행합니다. ${parallel}`));
  }
  const limit = interval && switchControl({ label: "실행 시간대 제한", checked: v.limit, key: "auto-limit",
    onchange: (value) => { draft({ limit: value }, true); } });
  const catchUp = v.every !== "off" && switchControl({ label: "꺼져 있던 동안 놓친 동기화는 시작할 때 한 번 실행", checked: v.catchUp, key: "auto-catchup",
    onchange: (value) => { draft({ catchUp: value }); } });
  return h("div", { class: "card pad stack autocard" },
    h("h2", { class: "section-title" }, "자동 동기화"),
    h("div", { class: "row autoform" }, field("auto-every", "주기", select),
      v.every === "weekly" && field("auto-day", "요일", day),
      FIXED.has(v.every) && field("auto-at", "시각", time("auto-at", v.at, "at", "시각")),
      v.every === "custom" && field("auto-hours", "시간 (1–168)", hours), save),
    limit,
    interval && v.limit && h("div", { class: "row autoform" }, field("auto-since", "부터", time("auto-since", v.from, "since", "시작 시각")),
      field("auto-until", "까지", time("auto-until", v.to, "until", "끝 시각"))),
    catchUp,
    h("p", { class: "small num", role: "status", "data-key": "auto-status" }, line),
    pause,
    h("p", { class: "help" }, `${timing} ${parallel}`));
}

// Time · result · what it read or why not: one row per run.
function autoRuns() {
  const runs = [...auto.history].reverse();
  if (!runs.length) return null;
  const scoped = (run) => (run.scope === "changed" ? "바뀐 것만" : run.scope && typeof run.scope === "object"
    ? `자료 ${num((run.scope.sources || []).length + (run.scope.categories || []).length)}개` : "");
  const detail = (run) => [run.stats && `표 ${num(run.stats.tables)} · 문서 ${num(run.stats.documents)} · 제외 ${num(run.stats.skipped)}`,
    scoped(run), run.note, run.reason].filter(Boolean).join(" · ");
  return [
    h("ul", { class: "card autoruns", tabindex: "0", role: "region", "aria-label": "자동 동기화 기록", "data-scroll": "auto-runs" },
      (autoAll ? runs : runs.slice(0, RECENT)).map((run) => {
        const [word, glyph, tone] = RUNS[run.result] || [String(run.result), "clock", ""];
        return h("li", null, h("span", { class: "small muted num autotime" }, when(run.ended_at)),
          h("span", { class: `chip ${tone}` }, icon(glyph), word),
          h("span", { class: "small autowhy" }, detail(run)));
      })),
    runs.length > RECENT && btn(autoAll ? "접기" : `기록 ${num(runs.length)}개 모두 보기`, () => { autoAll = !autoAll; paintAuto(); },
      { kind: "quiet small", attrs: { "data-key": "auto-all" } }),
  ];
}

function loadCategories() {
  if (!app.state.id) return Promise.resolve();
  const base = app.base();
  if (catsLoading?.base === base) return catsLoading.done;
  const done = app.api(`${base}/categories`).then((data) => {
    if (base !== app.base()) return;
    cats = data;
    catsError = null;
  }, (error) => {
    if (base === app.base()) catsError = error;
  }).finally(() => {
    if (catsLoading?.done === done) catsLoading = null;
    // A list that cannot be drawn is not a failed change: the change is saved, and the dialog that made it closes.
    if (base === app.base()) { try { paintSources(); } catch (error) { console.error(error); toast("자료 목록을 다시 그리지 못했습니다. 화면을 새로 고치세요."); } }
  });
  catsLoading = { base, done };
  return done;
}

const nodes = () => cats?.categories || [];
const nodeOf = (id) => nodes().find((c) => c.id === id) || null;
const childrenOf = (parent) => nodes().filter((c) => c.parent === parent)
  .sort((a, b) => a.name.localeCompare(b.name, "ko"));
const below = (id) => [id, ...childrenOf(id).flatMap((c) => below(c.id))];
const depthOf = (node) => (node?.parent ? 1 + depthOf(nodeOf(node.parent)) : node ? 1 : 0);
const height = (id) => 1 + Math.max(0, ...childrenOf(id).map((c) => height(c.id)));
const inTreeOrder = (parent = null, level = 1) => childrenOf(parent)
  .flatMap((node) => [{ node, level }, ...inTreeOrder(node.id, level + 1)]);

// The category a source is filed under, or "none".
function categoryOf(source) {
  const id = cats ? cats.sources[source.name] : source.category;
  return id && nodeOf(id) ? id : "none";
}

function countOf(id) {
  const sources = app.state.project.sources;
  if (id === "all") return sources.length;
  const ids = id === "none" ? ["none"] : below(id);
  return sources.filter((s) => ids.includes(categoryOf(s))).length;
}

// One change of the categories file. `call(base, sha)`; what is on screen is reread afterwards.
async function change(call) {
  const base = app.base();
  if (!cats) await loadCategories();
  let result;
  try {
    result = await call(base, cats?.sha || "");
  } catch (error) {
    if (error.code !== "stale" && error.code !== "damaged" && error.code !== "not_found") throw error;
    await loadCategories();
    throw error.code === "stale" ? new Error(STALE) : error;
  }
  await loadCategories();
  await reloadProject();
  return result;
}

const createCategory = (name, parent) => change((base, sha) => app.api(`${base}/categories`, "POST", { name, parent, sha }));

function fileSource(name, category) {
  return change((base, sha) => app.api(`${base}/sources/${encodeURIComponent(name)}/category`, "PUT", { category, sha }));
}

// A dialog with one change in it: submit, show a refusal inside, close when done.
function changeDialog({ title, body, ok, submit }) {
  const yes = h("button", { type: "submit", class: "btn primary" }, ok);
  const dialog = openDialog({
    title, body,
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, async () => {
      dialog.setError(null);
      try {
        await submit();
        dialog.close();
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
  return dialog;
}

function nameDialog(title, value, ok, submit) {
  const input = h("input", { type: "text", id: "cat-name", maxlength: "30", value, autocomplete: "off", spellcheck: "false", autofocus: true });
  changeDialog({
    title, ok,
    body: h("div", { class: "field" }, h("label", { for: "cat-name" }, "분류 이름"), input),
    submit: async () => {
      if (!input.value.trim()) { input.focus(); throw new Error("분류 이름을 입력하세요."); }
      await submit(input.value.trim());
    },
  });
  input.focus();
  input.select();
}

function createDialog(parent) {
  nameDialog(parent ? `‘${nodeOf(parent).name}’의 하위 분류` : "새 분류", "", "만들기", async (name) => {
    const { category } = await createCategory(name, parent);
    if (parent) fold.open(parent, { quiet: true });
    paintSources();
    // The new row takes the focus, after the dialog has handed it back to its opener.
    document.getElementById("dlg").addEventListener("close", () => focusRow(category.id), { once: true });
  });
}

function renameDialog(id) {
  const node = nodeOf(id);
  nameDialog("분류 이름 바꾸기", node.name, "저장",
    (name) => change((base, sha) => app.api(`${base}/categories/${id}`, "PATCH", { name, sha })));
}

// Radios of the tree for the move and "분류 바꾸기" dialogs.
function radios(first, current, allowed = () => true) {
  const row = (value, label, level) => h("label", { class: `cat-pick cat-d${level}` },
    h("input", { type: "radio", name: "cat", value, checked: value === current, autofocus: value === current,
      disabled: !allowed(value) }),
    h("span", null, label));
  const box = h("fieldset", { class: "cat-picker" }, h("legend", { class: "sr" }, "분류"),
    row(first[0], first[1], 1), inTreeOrder().map(({ node, level }) => row(node.id, node.name, level)));
  return { box, value: () => box.querySelector("input:checked")?.value,
    focus: () => (box.querySelector("input:checked") || box.querySelector("input:not(:disabled)"))?.focus() };
}

function moveDialog(id) {
  const node = nodeOf(id);
  const own = new Set(below(id));
  const levels = height(id);
  const pick = radios(["", "최상위"], node.parent || "",
    (value) => !value || (!own.has(value) && depthOf(nodeOf(value)) + levels <= DEPTH));
  changeDialog({
    title: `‘${node.name}’ 옮기기`, ok: "옮기기", body: pick.box,
    submit: () => change((base, sha) => app.api(`${base}/categories/${id}`, "PATCH", { parent: pick.value() || null, sha })),
  });
  pick.focus();
}

function categoryDialog(source) {
  const now = categoryOf(source);
  const pick = radios(["none", "미분류"], now);
  changeDialog({
    title: `‘${labelOf(source)}’의 분류 바꾸기`, ok: "바꾸기", body: pick.box,
    submit: async () => {
      const value = pick.value();
      if (value !== now) await fileSource(source.name, value === "none" ? null : value);
    },
  });
  pick.focus();
}

// The right particle after a Korean word.
function particle(word, withFinal, without) {
  const code = word.charCodeAt(word.length - 1) - 0xac00;
  const last = code >= 0 && code < 11172 ? code % 28 : 0;
  return last && !(withFinal === "으로" && last === 8) ? withFinal : without;
}

async function removeCategory(id) {
  const node = nodeOf(id);
  if (!node) return;
  const to = node.parent ? nodeOf(node.parent).name : "미분류";
  const count = app.state.project.sources.filter((s) => categoryOf(s) === id).length;
  const sure = await confirmDialog({ title: "분류 삭제", ok: "삭제", danger: true,
    text: `분류 ‘${node.name}’${particle(node.name, "을", "를")} 지울까요? 들어 있던 자료 ${num(count)}개는 ‘${to}’${particle(to, "으로", "로")} 옮겨집니다.`
      + (childrenOf(id).length ? " 하위 분류는 한 단계 위로 올라갑니다." : "") });
  if (!sure) return;
  try {
    await change((base, sha) => app.api(`${base}/categories/${id}`, "DELETE", { sha }));
    if (selected === id) selected = node.parent || "all";
    paintSources();
    focusRow(node.parent || "all");
  } catch (error) {
    app.fail(error);
  }
}

async function remakeCategories() {
  const sure = await confirmDialog({ title: "분류 파일 새로 만들기", ok: "새로 만들기", danger: true,
    text: "읽을 수 없는 categories.yml 을 빈 파일로 바꿉니다. 그 안에 적힌 분류는 사라지고, 자료는 지우지 않습니다." });
  if (!sure) return;
  try {
    await change((base, sha) => app.api(`${base}/categories`, "POST", { reset: true, sha }));
  } catch (error) {
    app.fail(error);
  }
}

// --- the tree -----------------------------------------------------------------------------------

function categoryItems(id) {
  const node = nodeOf(id);
  if (!node) return [];
  return [
    { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => { keep(id); renameDialog(id); } },
    { label: "하위 분류", icon: "folder-plus", disabled: depthOf(node) >= DEPTH, onSelect: () => { keep(id); createDialog(id); } },
    ...(childrenOf(id).length ? fold.menuItems(id) : []),
    { label: "이동…", icon: "move", onSelect: () => { keep(id); moveDialog(id); } },
    ...ao.folderItems("sources", id, node.name),
    "sep",
    { label: "삭제", icon: "trash", hint: "Delete", danger: true, onSelect: () => { keep(id); removeCategory(id); } },
  ];
}

const rows = () => [...tree.querySelectorAll("[role=treeitem]")];
const rowOf = (id) => rows().find((row) => row.dataset.id === id);
const focusRow = (id) => rowOf(id)?.focus();
// A dialog opened from a row's menu gives the focus back to the row, not to its ⋯ button.
const keep = (id) => { if (app.state.mode !== "app") focusRow(id); };

function treeRow(id, name, level, { parent = false, menu = false } = {}) {
  const count = countOf(id);
  // 자료 분류 (source), 미분류 (unfiled) and 전체: the kind is in the icon, the weight and the label, not only the colour.
  const kind = id === "none" ? "unfiled" : "source";
  return h("div", { class: `cat-row cat-d${level}`, role: "treeitem", tabindex: "-1", "data-id": id, "data-key": `cat-${id}`, "data-kind": kind,
    "aria-level": String(level), "aria-selected": String(selected === id), "aria-expanded": parent ? String(fold.isOpen(id)) : null,
    "aria-label": `${name} ${num(count)}`,
    "aria-description": kind === "unfiled" ? "정리 안 된 자료" : id === "all" ? "자료 전체" : `자료 분류 ${name}` },
  h("span", { class: "cat-chev" }, parent && icon("chev")),
  icon(kind === "unfiled" ? "inbox" : "src", "cat-kind kind-ico"),
  h("span", { class: "cat-name", title: name }, name),
  " ", h("span", { class: "cat-n" }, num(count)),
  menu ? h("button", { type: "button", class: "cat-more", tabindex: "-1", "aria-label": `${name} 메뉴`, "data-key": `catmore-${id}` }, icon("more"))
    : h("span", { class: "cat-more" }));
}

function paintTree() {
  fold.sync();
  const found = [treeRow("all", "전체", 1)];
  const walk = (parent, level) => {
    for (const node of childrenOf(parent)) {
      const parentRow = childrenOf(node.id).length > 0;
      found.push(treeRow(node.id, node.name, level, { parent: parentRow, menu: true }));
      if (fold.isOpen(node.id)) walk(node.id, level + 1);
    }
  };
  walk(null, 1);
  found.push(treeRow("none", "미분류", 1));
  fill(tree, found);
  const stop = rowOf(focused) || rowOf(selected) || rows()[0];
  stop?.setAttribute("tabindex", "0");
  fold.refresh();

  const option = (value, label, level) => h("option", { value, selected: value === selected },
    `${"　".repeat(level - 1)}${label} (${countOf(value)})`);
  fill(treeSelect, option("all", "전체", 1), inTreeOrder().map(({ node, level }) => option(node.id, node.name, level)),
    option("none", "미분류", 1));
  selectMore.hidden = !nodeOf(selected);
  newTop.disabled = !cats || !!cats.error;
}

function choose(id) {
  selected = id;
  focused = id;
  paintSources();
}

function setFolded(id, value) {
  fold.set(id, !value);
  focusRow(id);
}

function onTreeClick(e) {
  const row = e.target.closest(".cat-row");
  if (!row) return;
  const id = row.dataset.id;
  if (e.target.closest("button.cat-more")) {
    openMenu(e.target.closest("button"), categoryItems(id));
    return;
  }
  focused = id;
  if (e.target.closest(".cat-chev") && row.hasAttribute("aria-expanded")) {
    fold.toggle(id);
    return;
  }
  choose(id);
  focusRow(id);
}

function onTreeMenu(e) {
  const row = e.target.closest(".cat-row");
  if (!row || !nodeOf(row.dataset.id)) return;
  e.preventDefault();
  const at = e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : undefined;
  openMenu(row.querySelector("button.cat-more"), categoryItems(row.dataset.id), { at });
}

function onTreeKey(e) {
  const row = e.target.closest(".cat-row");
  if (!row) return;
  const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
  const eraseKey = e.key === "Delete" || (e.key === "Backspace" && e.metaKey);
  if (e.altKey || ((e.ctrlKey || e.metaKey) && !eraseKey)) return;
  if (e.target.matches("button") && (e.key === "Enter" || e.key === " ")) return;
  const all = rows();
  const i = all.indexOf(row);
  const id = row.dataset.id;
  const node = nodeOf(id);
  const expanded = row.getAttribute("aria-expanded");
  const level = Number(row.getAttribute("aria-level"));
  const go = (target) => {
    if (!target) return;
    focused = target.dataset.id;
    for (const other of all) other.setAttribute("tabindex", other === target ? "0" : "-1");
    target.focus();
  };

  if (e.key === "ArrowDown") go(all[i + 1]);
  else if (e.key === "ArrowUp") go(all[i - 1]);
  else if (e.key === "Home") go(all[0]);
  else if (e.key === "End") go(all[all.length - 1]);
  else if (e.key === "ArrowRight") {
    if (expanded === "false") setFolded(id, false);
    else if (expanded === "true") go(all[i + 1]);
  } else if (e.key === "ArrowLeft") {
    if (expanded === "true") setFolded(id, true);
    else go(all.slice(0, i).reverse().find((r) => Number(r.getAttribute("aria-level")) < level));
  } else if (e.key === "Enter" || e.key === " ") choose(id);
  else if (e.key === "F2" && node) renameDialog(id);
  else if (eraseKey && node) removeCategory(id);
  else if (menuKey && node) openMenu(row.querySelector("button.cat-more"), categoryItems(id));
  else return;
  e.preventDefault();
}

// A card dragged onto a row is filed there.
const dropRow = (e) => {
  if (!e.dataTransfer.types.includes(DRAGGED)) return null;
  const row = e.target.closest?.(".cat-row");
  return row && row.dataset.id !== "all" ? row : null;
};
const unmark = () => { for (const row of tree.querySelectorAll(".cat-drop")) row.classList.remove("cat-drop"); };

function onDragOver(e) {
  const row = dropRow(e);
  if (!row?.classList.contains("cat-drop")) unmark();
  if (!row) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  row.classList.add("cat-drop");
}

function onDragLeave(e) {
  if (!tree.contains(e.relatedTarget)) unmark();
}

async function onDrop(e) {
  const row = dropRow(e);
  unmark();
  if (!row) return;
  e.preventDefault();
  const name = e.dataTransfer.getData(DRAGGED);
  const source = app.state.project.sources.find((s) => s.name === name);
  const to = row.dataset.id;
  if (!source || categoryOf(source) === to) return;
  try {
    await fileSource(name, to === "none" ? null : to);
    toast(`‘${name}’의 분류를 바꿨습니다`);
  } catch (error) {
    app.fail(error);
  }
}

// --- source cards -------------------------------------------------------------------------------

function paintSources() {
  const project = app.state.project;
  if (!project || app.state.view !== "sources") return;
  if (selected !== "all" && selected !== "none" && cats && !nodeOf(selected)) selected = "all";
  fill(damaged,
    cats?.error && callout("crit", h("p", { class: "message" }, cats.error), { head: "분류 파일을 읽을 수 없습니다.",
      action: btn("새로 만들기", () => remakeCategories(), { kind: "small", attrs: { "data-key": "cat-reset" } }) }),
    catsError && callout("crit", h("p", { class: "message" }, catsError.message), { head: "분류를 불러오지 못했습니다.",
      action: btn("다시 시도", () => { catsError = null; loadCategories(); }, { kind: "small", attrs: { "data-key": "cat-retry" } }) }));
  const bare = !project.sources.length && !nodes().length && !cats?.error;
  side.hidden = bare;
  layout.classList.toggle("bare", bare);
  paintTree();
  paintList();
}

const targetOf = (source) => (source.type === "outlook-live" ? `Outlook › ${source.outlook_file || source.store || "모든 저장소"}` : source.file ? `${source.path}${source.path.includes("\\") ? "\\" : "/"}${source.file}`
  : source.path || source.url || "");
const isMailbox = (source) => source.type === "folder" && !!source.file;

function registerSkippedArchive(source, relative) {
  const parts = relative.split(/[\\/]/);
  if (!source.path || !parts.every((part) => part && part !== "." && part !== ".." && !part.includes(":"))) return;
  const sep = osInfo().sep;
  const target = [source.path.replace(/[\\/]+$/, ""), ...parts].join(sep);
  openAdd({ presetPath: target });
}

function mailImportLine(source) {
  if (!Object.hasOwn(source, "mail_index")) return null;
  const index = source.mail_index;
  const indexed = index ? `검색 데이터 ${num(index.indexed)}통` : "검색 데이터 확인 필요";
  return h("div", { class: "row mail-import-status", "data-key": `mail-index-${source.name}` },
    h("strong", { class: "num" }, indexed),
    index?.separate > 0 && h("span", { class: "chip warn" }, `별도로 추가할 PST·OST ${num(index.separate)}개`),
    btn("적재 결과 보기", () => openMailImport(source), { kind: "small", attrs: { "data-key": `mail-import-${source.name}` } }));
}

function openMailImport(source) {
  const base = app.base(), project = app.state.id;
  const url = `${base}/sources/${encodeURIComponent(source.name)}/mail-import`;
  const body = h("div", { class: "stack", "aria-live": "polite" });
  const dialog = openDialog({ title: `${labelOf(source)} · 메일 적재 결과`, body, wide: true });
  const store = source.mailbox;
  const metadata = () => [
    Number.isInteger(store?.mails) && h("p", { class: "small" }, `읽기 기록 ${num(store.mails)}통`),
    Number.isInteger(store?.candidate_items) && h("p", { class: "small" },
      `선택 폴더에 있는 Outlook 항목 ${num(store.candidate_items)}개 · 기간 적용 전`),
    store?.checked_at && h("p", { class: "small muted" }, `마지막 시도 ${when(store.checked_at)}`),
    store?.reason && callout("info", [h("p", null, store.reason), detailBox(store.detail, "mail-import-detail")]),
    isMailbox(source) && h("p", { class: "small muted" }, `읽는 범위 ${scopeWords(source.mail_scope || store?.scope) || "파일 전체"}`),
    source.type === "outlook-live" && h("p", { class: "small muted" }, `읽는 범위 ${outlookWords(source)}`),
  ];

  async function load(page = 1, skippedPage = 1) {
    fill(body, h("p", { class: "help" }, "적재 결과를 확인하는 중입니다."));
    try {
      const found = await app.api(`${url}?page=${page}&skipped_page=${skippedPage}`);
      if (!body.isConnected) return;
      const skipped = found.skipped || [];
      fill(body, h("h3", null, `검색 데이터 ${num(found.indexed)}통`),
        found.searchable !== found.indexed && h("p", { class: "small muted" },
          `검색할 본문 조각이 있는 메일 ${num(found.searchable)}통`),
        metadata(),
        skipped.length > 0 && h("section", { class: "stack", "aria-label": "건너뛴 이유" },
          h("h3", null, `건너뛴 이유 · ${num(found.skipped_total ?? skipped.length)}건`), skipped.map((item) => h("div", { class: "stack" },
            h("p", { class: "small mono" }, item.path),
            item.linked ? btn(`${item.linked}에 연결됨 · 적재 결과 보기`, () => {
              const target = app.state.project.sources.find((entry) => entry.name === item.linked);
              if (target) { dialog.close(); openMailImport(target); }
            }, { kind: "small" }) : h("p", { class: "small" }, item.reason),
            item.register && source.type === "folder" && !isRemote() &&
              btn("Outlook 파일로 추가…", () => {
                dialog.close();
                registerSkippedArchive(source, item.path);
              }, { kind: "small" }))),
          (skippedPage > 1 || found.skipped_after) && h("div", { class: "row" },
            skippedPage > 1 && btn("이전 제외 항목", () => load(page, skippedPage - 1), { kind: "small" }),
            h("span", { class: "small" }, `${num(skippedPage)}쪽`),
            found.skipped_after && btn("다음 제외 항목", () => load(page, found.skipped_after), { kind: "small" }))),
        found.items.length > 0 && h("section", { class: "stack", "aria-label": "가져온 메일" },
          h("h3", null, "가져온 메일"),
          h("ul", { class: "mail-import-list" }, found.items.map((item) => h("li", null,
            btn(item.path.split("/").pop(), () => {
              dialog.close();
              app.go("files", project, { source: source.name, path: item.path });
            }, { kind: "quiet small", glyph: "mail", attrs: { title: item.path, lang: "en", translate: "no" } }))))),
        !found.indexed && !skipped.length && h("p", { class: "help" },
          "현재 검색 데이터에 이 자료의 메일이 없습니다. 읽을 폴더와 기간, 마지막 동기화 결과를 확인하세요."),
        (page > 1 || found.after) && h("div", { class: "row" },
          page > 1 && btn("이전 메일", () => load(page - 1, skippedPage), { kind: "small" }),
          h("span", { class: "small" }, `${num(page)}쪽`),
          found.after && btn("다음 메일", () => load(found.after, skippedPage), { kind: "small" })));
    } catch (error) {
      if (body.isConnected) fill(body, metadata(), errorCallout(error));
    }
  }
  load();
}

// The counts of an Outlook data file's last sync (mailbox.py summary): 폴더, 메일, 새로, 삭제, when.
function mailboxLine(source, expanded) {
  const box = source.mailbox;
  if (!box) {
    return expanded && h("p", { class: "small muted", "data-key": `mailbox-${source.name}` },
      "아직 동기화하지 않았습니다. 첫 동기화는 오래 걸리고, 다음부터는 바뀐 메일만 읽습니다.");
  }
  const parts = [box.folders !== undefined && `폴더 ${num(box.folders)}개`, box.mails !== undefined && `읽기 기록 ${num(box.mails)}통`,
    box.new !== undefined && `새로 ${num(box.new + (box.modified || 0))}`, box.deleted !== undefined && `삭제 ${num(box.deleted)}`,
    box.bytes !== undefined && upload.bytes(box.bytes), box.synced_at && `마지막 동기화 ${when(box.synced_at)}`].filter(Boolean);
  const warn = ["locked", "denied", "refused", "failed"].includes(box.state);
  const scope = source.type === "folder" && (source.mail_scope || box.scope);
  return [expanded && h("p", { class: "small muted num", "data-key": `mailbox-${source.name}` }, parts.join(" · ")),
    box.mails === 0 && !warn && h("p", { class: "small muted" }, "읽은 메일이 0통입니다. 읽을 폴더와 기간을 확인하세요."),
    box.reason && callout(warn ? "warn" : "info", [h("p", null, box.reason),
      detailBox(box.detail, `mailbox-detail-${source.name}`)]),
    expanded && isMailbox(source) && h("p", { class: "small muted" }, `읽는 범위: ${scopeWords(scope) || "파일 전체"} `,
      btn("폴더·기간 바꾸기", () => editMailScope(source), { kind: "small quiet", attrs: { "data-key": `mailbox-scope-${source.name}` } }))];
}

// The folders and period of a registered data file: the same picker as when it was added.
async function editMailScope(source) {
  const base = app.base();
  const body = h("div", { class: "stack" }, h("p", { class: "help" }, "파일을 확인하는 중"));
  let pick = null;
  const save = btn("저장", async () => {
    if (!pick) return;
    try {
      await busy(save, () => app.api(`${base}/sources/${encodeURIComponent(source.name)}/mail-scope`, "PUT",
        { mail_scope: pick.scope(), mail_copy: pick.copy() }));
    } catch (error) {
      return dialog.setError(error);
    }
    dialog.close();
    toast("읽는 범위를 바꿨습니다. 다음 동기화에 반영됩니다.");
    if (base === app.base()) await app.loadProject();
    app.render();
  }, { kind: "primary", attrs: { "data-key": "mail-scope-save", disabled: true } });
  const dialog = openDialog({ title: "읽을 폴더와 기간", body, footer: save, wide: true });
  try {
    const found = await app.api(`${base}/sources/mailbox-check`, "POST", { target: targetOf(source), scope: source.mail_scope || null });
    pick = mailPicker(found, { scope: source.mail_scope || null, copy: source.mail_copy === true, key: "mail-scope" });
    fill(body, found.problem ? callout("warn", [h("p", { class: "message" }, found.problem), detailBox(found.detail, "mail-scope-detail")])
      : pick.element);
    save.disabled = !!found.problem;
  } catch (error) {
    fill(body, callout("warn", h("p", { class: "message" }, error.message || String(error))));
  }
}
const matches = (source, wanted) => [source.name, labelOf(source), targetOf(source), source.type, KINDS[source.type]?.word]
  .some((value) => String(value || "").toLocaleLowerCase().includes(wanted));

const KIND_ROWS = [["folder", "폴더", "folder", "이 컴퓨터나 공유 폴더의 문서와 표, Outlook 메일 파일(.pst/.ost)을 읽습니다."],
    ["github", "GitHub 저장소", "git", "저장소의 코드와 문서를 가져옵니다."],
    ["site", "웹사이트", "globe", "주소 아래의 페이지를 수집합니다."],
    ["files", "파일 올리기", "doc", "파일이나 폴더를 끌어다 놓거나 골라 올립니다."],
    ["outlook-live", "Outlook 앱에서 읽기 (실험적)", "mail", "Windows에서 실행 중인 클래식 Outlook의 메일을 읽습니다."]];

// Both the empty page and the dialog open the very same forms and checks.
function sourceChoices(prefix, select, focus = false) {
  return KIND_ROWS.map(([value, label, glyph, line], i) => h("button", { type: "button", class: "kindrow",
    "data-key": `${prefix}-${value}`, autofocus: focus && i === 0, onclick: () => select(value) },
  icon(glyph), h("span", { class: "grow" }, h("b", null, label), h("span", { class: "small muted" }, line)), icon("right")));
}

function paintList() {
  const project = app.state.project;
  if (!project) return;
  const sources = project.sources;
  if (!sources.length && !nodes().length) {
    fill(list, h("section", { class: "src-start", "aria-label": "자료 종류" },
      h("h2", null, "어떤 자료를 분석할까요?"),
      h("p", { class: "help" }, "원본은 그대로 두고 표와 문서를 읽습니다. 자료는 나중에 더 추가할 수 있어요."),
      locationRow(app.state.status),
      h("div", { class: "src-choices" }, sourceChoices("start-kind", (type) => openAdd({ type })))));
    return;
  }
  const wanted = query.toLocaleLowerCase();
  const ids = selected === "all" ? [...inTreeOrder().map(({ node }) => node.id), "none"]
    : selected === "none" ? ["none"] : below(selected);
  const groups = ids.map((id) => [id, sources.filter((s) => categoryOf(s) === id && (!wanted || matches(s, wanted)))])
    .filter(([, found]) => found.length);
  if (detailed || detailOverrides.size) loadDocItems();
  fill(list, pendingBar(), detailed && docItemsBar(), groups.map(([id, found]) => h("section", { class: "src-group" },
    h("h2", { class: "src-path" }, h("span", null, id === "none" ? "미분류" : pathOf(id)),
      h("span", { class: "src-count num" }, `자료 ${num(found.length)}개`)),
    found.map(sourceCard))),
  !groups.length && h("p", { class: "muted src-none", role: "status" },
    wanted ? `‘${query}’에 맞는 자료가 없습니다.` : "이 분류에는 자료가 없습니다."));
}

// A source as it is named on screen: the bundle of chat attachments is "첨부".
const labelOf = (source) => (source.type === "files" ? upload.shownName(source.name) : source.name);

const pathOf = (id) => {
  const node = nodeOf(id);
  return node ? [node.parent && pathOf(node.parent), node.name].filter(Boolean).join(" / ") : "";
};

// The tables and the left-out files a source gave: from what the views already read.
const tablesOf = (source) => app.state.meta.tables.filter((t) => t.source === source.name).length;
const skippedOf = (source) => (app.state.review?.skipped.rows || []).filter((r) => r.source === source.name).length;
const CHIP_SPIN = () => h("span", { class: "spin", "aria-hidden": "true" });

// How the source stands: a glyph and a word (colour only helps). The server gives the state of the whole
// sync, not of each source: a failure and a change are told for all of them, 받는 중 for the one being read.
function stateChip(source) {
  const { project } = app.state;
  // Waiting for the sync that runs (added after it began) or for it to end (removal asked meanwhile).
  const wait = sourceChip(source);
  if (wait) {
    const item = wait.cancel ? removalOf(workOf(project), source.name) : null;
    return h("span", { class: "chip warn pending-chip", "data-key": `src-pending-${source.name}` }, icon("clock"), wait.word,
      item && btn("취소", (e) => busy(e.currentTarget, () => syncwork.cancelItem(item.id)), { kind: "quiet small", attrs: { "data-key": `src-unqueue-${source.name}` } }));
  }
  const { warehouse, sync } = project;
  const remote = source.type === "github" || source.type === "site";
  const now = syncing() ? sync.events.filter((e) => e.stage !== "log").pop() : null;
  if (now?.source === source.name && ["pull", "crawl", "load"].includes(now.stage)) {
    return h("span", { class: "chip info", role: "status" }, CHIP_SPIN(), "받는 중");
  }
  const excluded = sync.selected_sources ? !sync.selected_sources.includes(source.name)
    : warehouse.retained_sources?.includes(source.name);
  if (excluded) {
    return h("span", { class: "chip" }, "이번 동기화 제외");
  }
  if (["locked", "denied", "refused", "failed"].includes(source.mailbox?.state)) {
    return h("span", { class: "chip warn" }, icon("warn"), "메일 확인 필요");
  }
  // Match the entire name so a failure for "mail2" never marks "mail" failed.
  const failed = sourceError(sync, source.name);
  if (failed || (app.state.review?.problems || []).includes(`소스 실패: ${source.name}`)) {
    return /로그인|접근이 거부|인증/.test(failed) && remote
      ? h("span", { class: "chip warn" }, icon("lock"), "인증 필요")
      : h("span", { class: "chip crit" }, icon("warn"), "동기화 실패");
  }
  if (!warehouse.exists) return h("span", { class: "chip" }, icon("clock"), "동기화 전");
  if (warehouse.stale) return h("span", { class: "chip warn" }, icon("warn"), "변경 있음");
  return h("span", { class: "chip good" }, icon("tick"), "최신");
}

// 자료 폴더 다시 연결 (design §7.3): the dialog of the whole project, then the project is read again.
const reconnect = () => repointDialog(app.base(), { done: () => app.loadProject().catch(app.fail) });
// A folder source whose folder the last sync could not find.
function sourceError(sync, name) {
  if (!sync?.error) return "";
  if (!sync.source_errors) return sync.error;
  return Object.hasOwn(sync.source_errors, name) ? sync.source_errors[name] : "";
}
const folderLost = (source) => source.type === "folder" && source.path
  && sourceError(app.state.project?.sync, source.name).includes("폴더가 없습니다")
  && sourceError(app.state.project?.sync, source.name).includes(source.path);

function shortTarget(source) {
  if (Object.hasOwn(source, "mail_index")) return "";
  const target = targetOf(source);
  if (source.type === "site") {
    try {
      const host = new URL(source.url).host;
      return liveOn(source) ? `${host} · 실시간 켜짐` : host;
    } catch { return target; }
  }
  if (source.type === "folder") {
    const leaf = target.split(/[\\/]/).filter(Boolean).pop() || target;
    return leaf === labelOf(source) ? "" : leaf;
  }
  return target;
}

function sourceCard(source) {
  const kind = KINDS[source.type] || { word: source.type, glyph: "doc" };
  const patterns = (value) => [].concat(value || []).join(", ");
  const bundle = source.type === "files";
  const attached = bundle && source.name === upload.ATTACHMENTS;
  const name = labelOf(source);
  const missing = attached && upload.missingFormats(app.state.status);
  const listing = bundle ? listingOf(source) : null;
  const count = (state) => listing?.data?.files.filter((f) => f.state === state).length || 0;
  const { warehouse } = app.state.project;
  const menu = iconButton("more", `${name} 메뉴`, (e) => openMenu(e.currentTarget, [
    { label: "이 자료만 동기화", icon: "sync", disabled: syncing(), onSelect: () => start([source.name]) },
    warehouse.exists && { label: "파일 보기", icon: "doc", onSelect: () => app.go("files", app.state.id, { source: source.name }) },
    warehouse.exists && { label: "그림과 표…", icon: "image", onSelect: () => openCatalog(app, { source: source.name }) },
    warehouse.exists && { label: "그림 읽기…", icon: "doc", onSelect: () => sourceDialog(app, source.name) },
    cats && !cats.error && { label: "분류 바꾸기…", icon: "tag", onSelect: () => categoryDialog(source) },
    cats && !cats.error && ao.itemItems("sources", [source.name])[0],
    cats && !cats.error && nodeOf(categoryOf(source)) && { label: `항상 ‘${nodeOf(categoryOf(source)).name}’로…`, icon: "pin",
      onSelect: () => ao.pinDialog("sources", source.name, { label: labelOf(source), folder: categoryOf(source),
        folderName: nodeOf(categoryOf(source)).name, options: pinOptions(source) }) },
    bundle && { label: "파일 추가…", icon: "plus", onSelect: () => addFiles(source) },
    bundle && { label: "붙여넣기…", icon: "copy", onSelect: () => addFiles(source, true) },
    source.type === "folder" && !isMailbox(source) && { label: "자료 폴더 다시 연결…", icon: "src", onSelect: reconnect },
    source.type === "folder" && !isRemote() && { label: isMailbox(source) ? "파일 위치 보기" : "폴더 열기", icon: "folder-open",
      onSelect: () => reveal(targetOf(source), isMailbox(source)) },
    "sep",
    { label: "제거", icon: "trash", danger: true, onSelect: () => remove(source) },
  ]), { cls: "small src-more" });
  menu.setAttribute("data-key", `src-more-${source.name}`);
  const draggable = app.state.mode === "desktop" && cats && !cats.error && nodes().length > 0;
  const counts = [tablesOf(source) > 0 && `표 ${num(tablesOf(source))}`, skippedOf(source) > 0 && `제외 ${num(skippedOf(source))}`]
    .filter(Boolean).join(" · ");
  const expanded = detailed !== detailOverrides.has(source.name);
  const toggle = btn(expanded ? "접기" : "설정", () => {
    if (expanded === detailed) detailOverrides.add(source.name);
    else detailOverrides.delete(source.name);
    paintList();
  }, { kind: "small quiet src-expand", attrs: { "data-key": `src-details-${source.name}`,
    "aria-label": `${name} 설정 ${expanded ? "접기" : "펼치기"}`, "aria-expanded": String(expanded) } });
  toggle.append(icon("chev-down", "chev"));
  const mail = Object.hasOwn(source, "mail_index");
  const element = h("div", { class: "src", "data-source": source.name, "data-kind": mail ? "mail" : source.type,
    draggable: draggable ? "true" : null,
    ondragstart: (e) => {
      if (e.target !== element) return;
      e.dataTransfer.setData(DRAGGED, source.name);
      e.dataTransfer.effectAllowed = "move";
    },
    ondragend: unmark },
  h("div", { class: "tile" }, icon(mail ? "mail" : attached ? "clip" : kind.glyph)),
  h("div", { class: "body" },
    h("p", { class: "src-name" }, h("span", { class: "name" }, name), h("span", { class: "kind" }, kind.word)),
    bundle ? h("p", { class: "small muted num" }, source.files === undefined ? "폴더를 읽을 수 없습니다"
      : `파일 ${num(source.files)}개 · ${upload.bytes(source.bytes)}`)
      : !expanded ? h("p", { class: "src-brief" }, shortTarget(source))
      : source.type === "folder" ? h("p", { class: "src-target" }, pathText(targetOf(source), { max: 72, key: `src-path-${source.name}` }))
      : h("p", { class: "mono src-target", lang: "en", translate: "no" }, targetOf(source)),
    h("div", { class: "meta" },
      expanded && source.type === "site" && h("span", { class: "chip" }, source.max_pages === 1 ? "이 페이지만" : `최대 ${num(source.max_pages)}쪽`),
      expanded && source.proxy === false && h("span", { class: "chip" }, "프록시 없이"),
      expanded && source.network === "private" && h("span", { class: "chip" }, "내부망"),
      expanded && liveOn(source) && h("span", { class: "chip" }, "실시간"),
      expanded && renderOn(source) && h("span", { class: "chip" }, source.render.mode === "always" ? "브라우저로 읽기(항상)" : "브라우저로 읽기"),
      count("pending") > 0 && h("span", { class: "chip warn" }, `대기 ${num(count("pending"))}`),
      count("failed") > 0 && h("span", { class: "chip crit" }, `실패 ${num(count("failed"))}`),
      expanded && source.include && h("span", { class: "chip" }, `포함: ${patterns(source.include)}`),
      source.sync_excluded?.length > 0 && h("span", { class: "chip" }, `동기화 제외 ${num(source.sync_excluded.length)}개`),
      expanded && source.exclude && h("span", { class: "chip" }, `제외: ${patterns(source.exclude)}`)),
    missing && callout("info", missing.map((text) => h("p", null, text))),
    mailImportLine(source),
    (isMailbox(source) || source.type === "outlook-live") && mailboxLine(source, expanded),
    expanded && osInfo().kind === "windows" && isMailbox(source) && /\.pst$/i.test(source.file) && sourceClose(app, source),
    expanded && docItemsLine(source),
    expanded && whyLine(source),
    expanded && source.type === "outlook-live" && outlookLine(source),
    expanded && source.type === "folder" && !isMailbox(source) && h("div", { class: "row" },
      !isRemote() && btn("폴더 열기", () => reveal(targetOf(source), false), { kind: "quiet small", glyph: "folder-open" }),
      !folderLost(source) && btn("자료 폴더 다시 연결", reconnect, { kind: "quiet small" })),
    folderLost(source) && callout("warn", h("p", null, "폴더가 없습니다."), {
      action: btn("자료 폴더 다시 연결", reconnect, { kind: "small", attrs: { "data-key": `src-reconnect-${source.name}` } }) })),
  h("div", { class: "src-right" }, h("span", { class: "src-counts num" }, counts),
    expanded && warehouse.exists && h("span", { class: "src-time num" }, when(warehouse.synced_at))),
  h("div", { class: "src-state" }, stateChip(source)),
  h("div", { class: "src-tools" },
    warehouse.exists && !syncing() && btn("상세보기", () => syncDetails(source.name), { kind: "quiet small",
      attrs: { "data-key": "sync-detail-" + source.name, "aria-label": labelOf(source) + " 동기화 상세보기" } }),
    toggle, menu),
  bundle && bundleBody(source, listing, count("pending"), expanded),
  expanded && source.type === "github" && h("div", { class: "src-extra src-settings stack" },
    wikiLine(app, source), repoSection(source), githubSection(source)),
  expanded && source.type === "site" && h("div", { class: "src-extra src-settings stack" },
    liveSection(source), renderSection(source)));
  if (bundle) upload.dropZone(element, (transfer) => dropped(source, transfer));
  return element;
}

// The rules '항상 이 분류로' can make for a source: the server checks that the source has what the rule needs.
function pinOptions(source) {
  const host = (() => { try { return new URL(source.url).hostname; } catch { return ""; } })();
  const parent = source.type === "folder" && source.path ? source.path.replace(/[\\/][^\\/]*[\\/]?$/, "") : "";
  return [host && ["host", `같은 호스트 (${host})`], source.type === "folder" && source.git && ["host", "같은 원격 저장소 호스트"],
    ["class", "같은 종류 (Git 저장소, 웹사이트, 문서 …)"], parent && ["path", `같은 폴더 아래 (${parent})`]].filter(Boolean);
}

// Why the AI filed this source here: one quiet line under the card.
function whyLine(source) {
  const why = ao.whyOf("sources", source.name);
  return why ? h("p", { class: "small muted src-why", "data-key": `src-why-${source.name}` }, icon("spark"), ` 분류 이유: ${why}`) : null;
}

// --- 문서 속 그림과 표 (0.8.5) ------------------------------------------------------------------------

// Read once for each sync of the project (the list is painted often); a failure only hides the lines.
function loadDocItems() {
  const { project } = app.state;
  if (!project?.warehouse.exists) return;
  const stamp = `${app.state.id} ${project.warehouse.synced_at}`;
  if (docItems.stamp === stamp) return;
  docItems = { stamp, data: null };
  app.api(`${app.base()}/doc-items/counts`).then((got) => {
    if (docItems.stamp !== stamp) return;
    docItems.data = got.sources || {};
    if (app.state.view === "sources") paintList();
  }, () => {});
}

const docCountOf = (source) => (app.state.project?.warehouse.exists && docItems.data?.[source.name]) || null;

// "그림 12 · 표 3" under a source; nothing when it has neither.
function docItemsLine(source) {
  const found = docCountOf(source);
  if (!found || (!found.pictures && !found.tables)) return null;
  return h("p", { class: "small muted num src-docitems", "data-key": `src-docitems-${source.name}` },
    `문서 속 그림 ${num(found.pictures)} · 표 ${num(found.tables)}`);
}

// What waits for the running sync to end, and whether a sync follows it by itself; above the list.
function pendingBar() {
  const waiting = syncwork.pendingList();
  if (!waiting && (!detailed || !app.state.project?.sources.length)) return null;
  return h("div", { class: "stack syncbar" }, waiting, detailed && h("div", { class: "syncfollow" }, syncwork.followUpSwitch()));
}

// The way into the browser of every source, above the list.
function docItemsBar() {
  if (!app.state.project?.warehouse.exists || !docItems.data) return null;
  const all = Object.values(docItems.data).reduce((sum, c) => ({ pictures: sum.pictures + (c.pictures || 0),
    tables: sum.tables + (c.tables || 0) }), { pictures: 0, tables: 0 });
  if (!all.pictures && !all.tables) return null;
  return h("div", { class: "row src-docbar" },
    h("span", { class: "small muted num grow" }, `문서 속 그림 ${num(all.pictures)}장 · 표 ${num(all.tables)}개`),
    btn("문서 속 그림과 표", () => openCatalog(app, { source: "" }), { kind: "small", glyph: "image",
      attrs: { "data-key": "src-docitems-open", "aria-haspopup": "dialog" } }));
}

// The sync result's 그림 N · 표 N. `tables` of a result is the count of data tables, so the tables inside
// documents are read from `doc_tables` (or `doc_pictures`/`pictures` for the pictures) when the server sends them.
function docItemsOf(stats) {
  const pictures = stats.doc_pictures ?? stats.pictures;
  if (pictures === undefined) return null;
  return [`문서 속 그림 ${num(pictures)}`, stats.doc_tables !== undefined && `표 ${num(stats.doc_tables)}`].filter(Boolean).join(" · ");
}

// --- 실시간으로 읽기 (design-live-web §3, §10) --------------------------------------------------

// On only with the consent time recorded; a hand-edited `live: true` alone reads as off.
const liveOn = (source) => source.type === "site" && source.live === true && !!source.live_agreed;
const consentLines = (priv) => [
  h("p", null, h("strong", null, "실시간으로 읽기를 켭니다.")),
  h("ul", null,
    h("li", null, "질문에 답하는 동안 이 사이트의 페이지를 이 컴퓨터에서 바로 읽습니다. 사이트의 접속 기록에 이 컴퓨터(또는 프록시)의 주소와 읽은 시각이 남습니다."),
    h("li", null, priv ? h("strong", null, "내부 사이트입니다. ") : null,
      priv ? h("strong", null, "읽은 글은 답을 만들기 위해 연결된 AI 서비스로 보내집니다. 내부 사이트라면 내부 글이 바깥으로 나갈 수 있습니다.")
        : "읽은 글은 답을 만들기 위해 연결된 AI 서비스로 보내집니다. 내부 사이트라면 내부 글이 바깥으로 나갈 수 있습니다."),
    h("li", null, "읽은 내용은 저장하지 않습니다. 등록한 주소 아래의 페이지만, 읽기(GET)만, 로그인 없이 읽습니다.")),
];

async function setLive(source, on) {
  const base = app.base();
  if (on) {
    const sure = await new Promise((resolve) => {
      let answer = false;
      const dialog = openDialog({ title: "실시간으로 읽기", body: h("div", { class: "stack" }, consentLines(source.network === "private")),
        footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }),
          h("button", { type: "submit", class: "btn primary", "data-key": "live-agree" }, "켜기")],
        onSubmit: () => { answer = true; dialog.close(); }, onClose: () => resolve(answer) });
    });
    if (!sure) return false;
  }
  await app.api(`${base}/sources/${encodeURIComponent(source.name)}`, "PATCH", on ? { live: true, agreed: true } : { live: false });
  if (base === app.base()) await app.loadProject();
  toast(on ? "실시간으로 읽기를 켰습니다." : "실시간으로 읽기를 껐습니다.");
  app.render();
  return true;
}

// Keep the same check and status nodes during a list repaint, even while a request is in flight.
const liveChecks = new Map();

function liveTest(source) {
  const saved = liveChecks.get(source.name);
  if (saved) return saved.row;
  const result = h("p", { class: "small muted live-result", role: "status", "aria-live": "polite", "data-key": `live-result-${source.name}` });
  const check = btn("지금 읽어 보기", async () => {
    const base = app.base();
    if (Date.now() - (liveChecks.get(source.name)?.when || 0) < 60000) {
      toast("60초에 한 번만 읽어 볼 수 있습니다.");
      return;
    }
    liveChecks.set(source.name, { row, when: Date.now(), url: source.url, agreed: source.live_agreed });
    fill(result, "읽는 중…");
    try {
      await busy(check, async () => {
        const got = await app.api(`${base}/sources/${encodeURIComponent(source.name)}/live-check`, "POST", {});
        fill(result, got.ok ? `읽음 · ${got.title || "제목 없음"} · ${num(got.chars)}자` : ["읽지 못함 · ", withDiagnosis(got.reason)]);
      });
    } catch (error) {
      fill(result, `읽지 못함 · ${error.message || error}`);
    }
  }, { kind: "small", attrs: { "data-key": `live-check-${source.name}` } });
  const row = h("div", { class: "row" }, check, result);
  return row;
}

function liveSection(source) {
  const on = liveOn(source);
  const toggle = switchControl({ label: "실시간으로 읽기", checked: on, key: `live-${source.name}`,
    describedby: `live-help-${source.name}`,
    onchange: async (next, element) => { if (!(await setLive(source, next))) element.setChecked(!next); } });
  return h("div", { class: "src-extra live-box", "data-live": on ? "on" : "off" },
    toggle,
    h("p", { class: "small muted", id: `live-help-${source.name}` }, on
      ? `질문할 때 지금 페이지를 읽습니다 · 동의 ${String(source.live_agreed).slice(0, 10)}`
      : "질문할 때 이 사이트의 지금 페이지를 읽습니다. 메뉴·공지처럼 자주 바뀌는 사이트에 켜세요."),
    on && liveTest(source),
    on && findingBox(source));
}

// 검색 주소 and how much one question may read (design-live-web §14): the person enters the site's own search
// address; askdb fills {q} with the words of a question. The numbers say what reading more costs.
const BUDGETS = [["live_pages", "쪽수", 20, 1, 100], ["live_requests", "요청 수", 40, 1, 200],
  ["live_seconds", "시간(초)", 120, 10, 600], ["live_mb", "받는 양(MB)", 20, 1, 100]];

// What the person typed and has not saved, by source: the list is drawn again while a sync or a poll runs.
const findingDrafts = new Map();

function findingBox(source) {
  const id = (part) => `live-${part}-${source.name}`;
  const draft = findingDrafts.get(source.name) || {};
  const keep = (key) => (e) => { findingDrafts.set(source.name, { ...(findingDrafts.get(source.name) || {}), [key]: e.target.value }); };
  const search = h("input", { type: "url", id: id("search"), "data-key": id("search"), value: draft.search ?? source.search ?? "", maxlength: "400",
    spellcheck: "false", autocomplete: "off", placeholder: "https://사이트/search?q={q}", "aria-describedby": id("search-help"),
    oninput: keep("search") });
  const probe = h("input", { type: "text", id: id("probe"), "data-key": id("probe"), maxlength: "80", value: draft.probe ?? "",
    placeholder: "시험할 검색어", "aria-label": "시험할 검색어", oninput: keep("probe") });
  const tried = h("div", { class: "small muted live-result", role: "status", "aria-live": "polite", "data-key": id("search-result") });
  const numbers = BUDGETS.map(([key, label, fallback, low, high]) => [key, h("input", { type: "number", id: id(key), "data-key": id(key),
    inputmode: "numeric", min: String(low), max: String(high), step: "1", value: String(draft[key] ?? source[key] ?? fallback),
    oninput: keep(key) }), label, low, high]);
  const testButton = btn("검색 시험", async () => {
    const base = app.base();
    fill(tried, "검색하는 중…");
    try {
      await busy(testButton, async () => {
        const got = await app.api(`${base}/sources/${encodeURIComponent(source.name)}/search-check`, "POST",
          { search: search.value.trim(), query: probe.value });
        fill(tried, got.ok
          ? [h("p", null, `검색함 · ${got.url} · 결과 링크 ${num(got.count)}개`),
            got.results.length > 0 && h("ul", null, got.results.map((r) => h("li", null, `${r.text || "(글 없음)"} · ${r.url}`)))]
          : h("p", null, `검색하지 못함 · ${got.reason}${got.url ? ` · ${got.url}` : ""}`));
      });
    } catch (error) {
      fill(tried, `검색하지 못함 · ${error.message || error}`);
    }
  }, { kind: "small", attrs: { "data-key": id("search-check") } });
  const saveButton = btn("저장", async () => {
    const body = { search: search.value.trim() || null };
    for (const [key, input, label, low, high] of numbers) {
      const value = Number.parseInt(input.value, 10);
      if (!Number.isInteger(value) || value < low || value > high) { toast(`${label}는 ${low}에서 ${high} 사이로 적으세요.`); input.focus(); return; }
      body[key] = value;
    }
    const base = app.base();
    try {
      await busy(saveButton, () => app.api(`${base}/sources/${encodeURIComponent(source.name)}`, "PATCH", body));
      findingDrafts.delete(source.name);
      if (base === app.base()) await app.loadProject();
      toast("실시간 읽기 설정을 저장했습니다.");
      app.render();
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
  }, { kind: "small primary", attrs: { "data-key": id("save") } });
  return h("details", { class: "live-finding", "data-key": id("finding") },
    summary("페이지 찾기와 읽는 양", { "data-key": id("finding-sum") }),
    h("div", { class: "stack" },
      h("div", { class: "field" }, h("label", { for: id("search") }, "검색 주소 (선택)"), search,
        h("p", { class: "help", id: id("search-help") }, "이 사이트의 검색 결과 주소에서 검색어 자리를 {q} 로 바꿔 적으세요. 등록한 주소 아래의 같은 사이트만 됩니다. "
          + "질문할 때 AI가 고른 짧은 검색어가 이 주소로 사이트에 보내지고, 근거에 그대로 보입니다.")),
      h("div", { class: "row" }, probe, testButton), tried,
      h("p", { class: "help" }, "한 질문이 이 사이트에서 읽을 수 있는 양입니다. 많이 읽을수록 답이 늦어지고 사이트에 요청이 늘어납니다. "
        + "AI에는 쪽마다 맞는 구절만 보내고, 한 답에 보내는 웹 글은 120,000자까지라 쪽수를 늘려도 AI 사용량은 그 안에서만 늘어납니다. 설정 › 실시간 웹의 상한을 넘지 않습니다."),
      h("div", { class: "row wrap" }, numbers.map(([key, input, label, low, high]) => h("div", { class: "field" },
        h("label", { for: id(key) }, label), input, h("p", { class: "help" }, `${num(low)}–${num(high)}`)))),
      h("div", { class: "row" }, saveButton)));
}

// --- JavaScript로 그리는 페이지 읽기 (webrender.py) -----------------------------------------------

// On only with the consent time recorded; a hand-edited entry without it reads as off.
const renderOn = (source) => source.type === "site" && !!source.render && ["auto", "always"].includes(source.render.mode)
  && !!source.render.agreed;
function renderLines() {
  return [
    h("p", null, h("strong", null, "이 PC의 Edge·Chrome으로 페이지를 그려서 읽습니다.")),
    h("ul", null,
      h("li", null, "사이트의 스크립트가 이 PC의 브라우저 안에서 실행됩니다. 쿠키·로그인이 없는 임시 프로필을 쓰고, 끝나면 지웁니다."),
      h("li", null, "브라우저가 사이트의 다른 호스트(CDN·API)에 접속할 수 있습니다. 이 사이트와 널리 쓰는 CDN, 직접 허용한 호스트만 됩니다. "
        + "이 컴퓨터와 사내 주소에는 접속하지 못하게 막습니다(내부망으로 등록한 사이트 자신은 예외)."),
      h("li", null, "robots.txt와 수집 범위는 그대로 지킵니다. 페이지마다 최대 40초, 한 번에 2개까지 그립니다. 읽기만 합니다(글 보내기·클릭·다운로드 없음).")),
  ];
}

async function setRender(source, value) {
  const base = app.base();
  if (value && !renderOn(source)) {
    const sure = await new Promise((resolve) => {
      let answer = false;
      const dialog = openDialog({ title: "JavaScript로 그리는 페이지 읽기", body: h("div", { class: "stack" }, renderLines()),
        footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }),
          h("button", { type: "submit", class: "btn primary", "data-key": "render-agree" }, "켜기")],
        onSubmit: () => { answer = true; dialog.close(); }, onClose: () => resolve(answer) });
    });
    if (!sure) return false;
  }
  await app.api(`${base}/sources/${encodeURIComponent(source.name)}`, "PATCH", { render: value ? { ...value, agreed: true } : null });
  if (base === app.base()) await app.loadProject();
  toast(value ? "브라우저로 그려 읽기 설정을 저장했습니다. 다음 동기화부터 적용됩니다." : "브라우저로 그려 읽기를 껐습니다.");
  app.render();
  return true;
}

function renderSection(source) {
  const on = renderOn(source);
  const now = source.render || {};
  const toggle = switchControl({ label: "JavaScript로 그리는 페이지 읽기 (이 PC의 Edge/Chrome 사용)", checked: on,
    key: `render-${source.name}`, describedby: `render-help-${source.name}`,
    onchange: async (next, element) => {
      if (!(await setRender(source, next ? { mode: now.mode || "auto", hosts: now.hosts || [], wait: now.wait || 5000 } : null))) {
        element.setChecked(!next);
      }
    } });
  const help = h("p", { class: "small muted", id: `render-help-${source.name}` }, on
    ? `동의 ${String(now.agreed).slice(0, 10)} · 받은 HTML에 본문이 없으면 이 PC의 브라우저로 그려서 읽습니다.`
    : "받은 HTML에 본문이 없는 페이지(React·Vue 문서, 대시보드)를 이 PC의 Edge·Chrome으로 그려서 읽습니다.");
  if (!on) return h("div", { class: "src-extra live-box", "data-render": "off" }, toggle, help);
  const mode = h("select", { id: `render-mode-${source.name}` },
    h("option", { value: "auto" }, "자동 (본문이 없을 때만)"), h("option", { value: "always" }, "항상"));
  mode.value = now.mode;
  const hosts = text({ id: `render-hosts-${source.name}`, placeholder: "api.example.com, *.cdn.example.com" });
  hosts.value = (now.hosts || []).join(", ");
  const wait = h("input", { type: "number", min: "1", max: "20", value: String(Math.round((now.wait || 5000) / 1000)),
    inputmode: "numeric", id: `render-wait-${source.name}` });
  const status = h("p", { class: "small muted live-result", role: "status", "aria-live": "polite" });
  const save = btn("저장", async () => {
    const seconds = Number(wait.value);
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > 20) return fill(status, "기다리는 시간은 1~20초입니다.");
    try {
      await busy(save, () => setRender(source, { mode: mode.value, hosts: hosts.value.split(/[,\s]+/).filter(Boolean),
        wait: seconds * 1000 }));
    } catch (error) {
      fill(status, error.message || String(error));
    }
    return undefined;
  }, { kind: "small", attrs: { "data-key": `render-save-${source.name}` } });
  return h("div", { class: "src-extra live-box", "data-render": "on" }, toggle, help,
    h("details", null, summary("브라우저로 읽기 설정"), h("div", { class: "stack" },
      h("div", { class: "field" }, h("label", { for: mode.id }, "언제"), mode),
      h("div", { class: "field" }, h("label", { for: hosts.id }, "더 허용할 호스트"), hosts,
        h("p", { class: "help" }, "페이지가 글을 받아 오는 다른 호스트(API 서버 등). 쉼표로 나눕니다. IP 주소·localhost 는 안 됩니다.")),
      h("div", { class: "field" }, h("label", { for: wait.id }, "그리기를 기다리는 최대 시간(초)"), wait),
      h("div", { class: "row" }, save, status))));
}

// 저장소 분석 of a GitHub source (repo.js keeps the section across repaints of the list).
function repoSection(source) {
  const holder = h("div", { class: "src-extra" });
  repo.mount(holder, source);
  return holder;
}

// GitHub 이슈·PR·프로젝트 of a GitHub source (github.js keeps the section across repaints of the list).
function githubSection(source) {
  const holder = h("div", { class: "src-extra" });
  github.mount(holder, source);
  return holder;
}

// The files of a bundle with their state, read when the bundle or the warehouse changed.
function listingOf(source) {
  const stamp = `${source.files} ${source.bytes} ${app.state.project.warehouse.synced_at}`;
  let found = bundles.get(source.name);
  if (found?.stamp === stamp) return found;
  found = { stamp, data: found?.data || null, error: null };
  bundles.set(source.name, found);
  if (!source.files) {
    found.data = { files: [] };
    return found;
  }
  const base = app.base(), entry = found;
  app.api(`${base}/sources/${encodeURIComponent(source.name)}/files`).then((data) => { entry.data = data; },
    (error) => { entry.error = error; }).finally(() => {
    if (base === app.base() && bundles.get(source.name) === entry) paintList();
  });
  return found;
}

function bundleBody(source, listing, pending, expanded) {
  const job = upload.job(app.base(), source.name);
  const files = listing.data?.files || [];
  const shown = opened.get(source.name) || LISTED;
  return h("div", { class: "src-extra stack" },
    h("div", { class: "row" },
      btn("파일 추가", () => addFiles(source), { kind: "small", glyph: "plus", attrs: { "data-key": `files-add-${source.name}` } }),
      expanded && h("span", { class: "help only-desktop" }, "파일이나 폴더를 이 카드에 끌어다 놓아도 됩니다.")),
    job?.node,
    pending > 0 && !syncing() && !job?.running && callout("info", h("p", null, AFTER_ADDING)),
    listing.error && errorCallout(listing.error),
    files.length > 0 && h("details", { open: opened.has(source.name), ontoggle: (e) => {
      if (e.target.open === opened.has(source.name)) return;
      if (e.target.open) opened.set(source.name, LISTED);
      else opened.delete(source.name);
      paintList();
    } },
    summary(`올린 파일 ${num(files.length)}개 보기`, { "data-key": `files-${source.name}` }),
    opened.has(source.name) && h("ul", { class: "upfiles", "data-scroll": `files-${source.name}`, "aria-label": `${labelOf(source)}의 파일` },
      files.slice(0, shown).map((file) => h("li", null,
        h("span", { class: "grow" }, h("span", { class: "mono", lang: "en", translate: "no" }, file.path),
          file.notes.length > 0 && h("span", { class: "help" }, file.notes.slice(0, 3).join(" · "))),
        h("span", { class: "small muted num" }, upload.bytes(file.bytes)),
        h("span", { class: `chip ${STATES[file.state][1]}` }, STATES[file.state][0]),
        iconButton("trash", `${file.path} 삭제`, () => removeFile(source, file.path), { tip: "삭제" })))),
    opened.has(source.name) && files.length > shown && btn(`더 보기 (${num(files.length - shown)}개 남음)`,
      () => { opened.set(source.name, shown + LISTED); paintList(); }, { kind: "quiet small", attrs: { "data-key": `files-rest-${source.name}` } })));
}

function sendFiles(source, { items, refused }) {
  const base = app.base(), name = source.name;
  upload.send({ base, name, items, refused,
    onDismiss: () => { if (base === app.base()) paintList(); },
    onDone: async (job) => {
      if (base === app.base()) bundles.delete(name);
      if (job.stored && !upload.uploading(base)) await syncFiles(base);
      else if (base === app.base()) await reloadProject();
    } });
  paintList();
}

function addFiles(source, paste = false) {
  upload.openUpload({ title: paste ? "붙여넣기" : `‘${labelOf(source)}’에 파일 추가`, paste,
    onItems: (found) => sendFiles(source, found) });
}

async function dropped(source, transfer) {
  try {
    const found = await upload.fromDrop(transfer);
    if (found.items.length || found.refused.length) sendFiles(source, found);
  } catch (error) {
    app.fail(error);
  }
}

async function removeFile(source, path) {
  const base = app.base();
  const sure = await confirmDialog({ title: "파일 삭제", ok: "삭제", danger: true,
    text: `‘${labelOf(source)}’에서 ‘${path}’ 파일을 지울까요? 올린 사본이 지워지며 되돌릴 수 없습니다.` });
  if (!sure || base !== app.base()) return;
  try {
    await app.api(`${base}/sources/${encodeURIComponent(source.name)}/files`, "DELETE", { path });
  } catch (error) {
    app.fail(error);
    return;
  }
  bundles.delete(source.name);
  toast("파일을 지웠습니다");
  await syncFiles(base);
}

// 제거 while a sync runs: wait for it to end (the server queues it), or stop it and remove now.
async function removeDuringSync(source) {
  const choice = await syncwork.removeDialog(labelOf(source));
  if (!choice) return;
  const base = app.base();
  try {
    const reply = await app.api(`${base}/sources/${encodeURIComponent(source.name)}${choice === "stop" ? "?stop=1" : ""}`, "DELETE");
    if (reply.queued) toast("동기화가 끝난 뒤 지웁니다");
    else {
      upload.forget(base, source.name);
      bundles.delete(source.name);
      opened.delete(source.name);
      toast(choice === "stop" ? "동기화를 멈추고 자료를 지웠습니다. 새로 동기화합니다." : "자료를 뺐습니다");
    }
    await Promise.all([app.loadProject(), app.loadStatus(), loadCategories()]);
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

async function remove(source) {
  if (syncing() && source.pending !== "sync") return removeDuringSync(source);  // one added during the sync goes at once
  const bundle = source.type === "files";
  const sure = await confirmDialog({ title: "자료 제거", ok: bundle ? "지우기" : "제거", danger: true,
    text: bundle ? `‘${labelOf(source)}’${particle(labelOf(source), "과", "와")} 올린 파일 ${num(source.files || 0)}개를 지울까요?`
      : `자료 '${source.name}'을 목록에서 뺄까요? 원본 파일은 지우지 않습니다. 다음 동기화부터 빠집니다.` });
  if (!sure) return;
  try {
    const base = app.base();
    const reply = await app.api(`${base}/sources/${encodeURIComponent(source.name)}`, "DELETE");
    if (!reply.queued) {
      upload.forget(base, source.name);
      bundles.delete(source.name);
      opened.delete(source.name);
    }
    await Promise.all([app.loadProject(), app.loadStatus(), loadCategories()]);
    toast(reply.queued ? "동기화가 끝난 뒤 지웁니다" : "자료를 뺐습니다");
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

// --- what could not be read ---------------------------------------------------------------------

const total = (byReason) => Object.values(byReason || {}).reduce((sum, count) => sum + count, 0);

// "reason count · …", the most frequent first (the server's order), the rest summed.
function breakdown(byReason) {
  const found = Object.entries(byReason || {});
  const parts = found.slice(0, 5).map(([reason, count]) => `${reason} ${num(count)}`);
  if (found.length > 5) parts.push(`그 외 ${num(total(Object.fromEntries(found.slice(5))))}`);
  return parts.join(" · ");
}

// Kinds of reasons a file could not be opened or parsed (askdb/isolate.py), as the summary names them.
const UNREAD = { "암호화/보안 문서": "보안 문서", "읽는 중 응답 없음": "응답 없음", "다른 프로그램이 사용 중": "사용 중",
  "클라우드 전용 파일": "클라우드 전용", "형식이 맞지 않음": "형식 불일치", "너무 큼": "너무 큼", "읽다가 오류": "오류" };
const kindOf = (reason) => String(reason).split(":")[0].trim();

// "파일 4,000개 중 3,950개 읽음 · 50개 건너뜀: 보안 문서 41, 응답 없음 3, …"
function filesLine(stats) {
  if (!stats || stats.files_total === undefined) return null;
  const left = stats.files_total - stats.files_read;
  const kinds = Object.entries(stats.unread_by_reason || {}).filter(([kind]) => UNREAD[kind])
    .map(([kind, count]) => `${UNREAD[kind]} ${num(count)}`);
  return `파일 ${num(stats.files_total)}개 중 ${num(stats.files_read)}개 읽음`
    + (left > 0 ? ` · ${num(left)}개 건너뜀${kinds.length ? `: ${kinds.join(", ")}` : ""}` : "");
}

// What this sync opened and what it left alone (stats.reading, askdb/model.py); null for older results.
// "변경 없음 3,950개 건너뜀 · 새로/바뀐 42개 읽음 · 읽지 못함 8개(다시 시도하지 않음, 파일이 바뀌면 다시 시도) · 읽은 양 1.2MB"
function readingLine(stats) {
  const r = stats?.reading;
  if (!r || typeof r !== "object") return null;
  const n = (key) => Number(r[key]) || 0;
  const parts = [
    n("unchanged") + n("same_content") > 0 && `변경 없음 ${num(n("unchanged") + n("same_content"))}개 건너뜀`,
    n("read") > 0 && `새로/바뀐 ${num(n("read"))}개 읽음`,
    n("unreadable") > 0 && `읽지 못함 ${num(n("unreadable"))}개(다시 시도하지 않음, 파일이 바뀌면 다시 시도)`,
    n("failed_retried") > 0 && `다음 동기화에 다시 시도 ${num(n("failed_retried"))}개`,
    n("bytes_read") > 0 && `읽은 양 ${upload.bytes(n("bytes_read"))}`,
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : null;
}

// 다시 시도: the files remembered as unreadable are opened again, by a sync started now.
async function retrySkipped(target, what) {
  try {
    await app.api(`${app.base()}/skipped/retry`, "POST", what);
  } catch (error) {
    if (error.code === "busy") { toast("동기화가 끝난 뒤 다시 시도하세요."); return; }
    app.fail(error);
    return;
  }
  await busy(target, start);
}

function skippedTable(found) {
  const shown = found.slice(0, 200);
  return h("div", { class: "card tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "제외된 파일", "data-scroll": "skipped" },
      h("table", null,
        h("thead", null, h("tr", null, ["자료", "경로", "이유", ""].map((c) => h("th", { scope: "col" }, c)))),
        h("tbody", null, shown.map((r) => h("tr", null,
          h("td", null, r.source), h("td", { class: "wrap mono", lang: "en", translate: "no" }, r.path),
          h("td", { class: "wrap" }, withDiagnosis(r.reason)),
          h("td", null, UNREAD[kindOf(r.reason)] && btn("다시 시도",
            (e) => retrySkipped(e.currentTarget, { source: r.source, path: r.path }),
            { kind: "quiet small", attrs: { "data-key": `skip-retry-${r.source}-${r.path}`, "aria-label": `${r.path} 다시 시도` } }))))))),
    h("div", { class: "tablefoot" }, h("span", null, found.length > 200 ? `${num(found.length)}개 중 처음 200개` : `${num(found.length)}개`)));
}

function leftOut(review) {
  const { rows, truncated, by_reason: byReason } = review.skipped;
  if (!review.problems.length && !rows.length) return null;
  const names = [...new Set(rows.map((r) => r.source))];
  if (!names.includes(filter)) filter = "";
  const kinds = Object.keys(byReason || {});
  if (!kinds.includes(kindFilter)) kindFilter = "";
  const pick = () => {
    const words = skipSearch.trim().toLowerCase();
    return rows.filter((r) => (!filter || r.source === filter) && (!kindFilter || kindOf(r.reason) === kindFilter)
      && (!words || `${r.path} ${r.reason}`.toLowerCase().includes(words)));
  };
  const table = h("div");
  const paintTable = () => {
    const found = pick();
    const again = kindFilter && UNREAD[kindFilter] && found.length > 0 && btn(`‘${UNREAD[kindFilter]}’ 모두 다시 시도`,
      (e) => retrySkipped(e.currentTarget, { kind: kindFilter, ...(filter && { source: filter }) }),
      { kind: "small", attrs: { "data-key": "skip-retry-kind" } });
    fill(table, again && h("div", { class: "row" }, again), found.length ? skippedTable(found)
      : h("p", { class: "help" }, "맞는 파일이 없습니다."));
  };
  paintTable();
  // The reasons are counted over all rows, also when the list itself is cut off.
  const count = total(byReason) ? num(total(byReason)) : `${num(rows.length)}${truncated ? "+" : ""}`;
  const why = breakdown(byReason);
  return [
    h("h2", { class: "section-title" }, "가져오지 못한 항목"),
    review.problems.map((p) => callout("crit", h("p", { class: "message" }, p))),
    rows.length > 0 && h("details", { open: skippedOpen, ontoggle: (e) => { skippedOpen = e.target.open; } },
      summary(`제외된 파일 ${count}개${why ? ` · ${why}` : ""}`, { "data-key": "skipped" }),
      h("p", { class: "help" }, "소스 코드와 설정 파일(.py .vue .java .xml 등)도 읽습니다. 비밀값 파일(.env, 키), 바이너리, 지원하지 않는 형식(이미지 등)은 건너뛰며, 크기 제한을 넘는 파일도 건너뜁니다. PDF, 한글(.hwp), Outlook 메일(.msg)은 읽는 구성 요소가 설치되어 있어야 가져옵니다. Outlook 데이터 파일(.pst/.ost)은 폴더와 함께 읽지 않고, 자료 추가 › 폴더에서 [파일 선택…]으로 골라 따로 등록하면 바뀐 메일만 읽습니다."),
      h("p", { class: "help" }, "보안(DRM)·암호화 문서, 여는 데 응답이 없는 파일, 다른 프로그램이 잠근 파일은 건너뛰고 동기화를 계속합니다. 바뀌지 않은 보안 문서는 다음 동기화 때 다시 열지 않습니다. ‘다시 시도’를 누르면 다시 열어 봅니다."),
      h("div", { class: "row skipfilters" },
        names.length > 1 && h("div", { class: "field skipfilter" }, h("label", { for: "skip-source" }, "자료"),
          h("select", { id: "skip-source", "data-key": "skip-source", onchange: (e) => { filter = e.target.value; paintTable(); } },
            h("option", { value: "" }, "전체"), names.map((n) => h("option", { value: n, selected: n === filter }, n)))),
        kinds.length > 1 && h("div", { class: "field skipfilter" }, h("label", { for: "skip-kind" }, "이유"),
          h("select", { id: "skip-kind", "data-key": "skip-kind", onchange: (e) => { kindFilter = e.target.value; paintTable(); } },
            h("option", { value: "" }, "전체"),
            kinds.map((k) => h("option", { value: k, selected: k === kindFilter }, `${k} ${num(byReason[k])}`)))),
        h("div", { class: "field skipfilter" }, h("label", { for: "skip-search" }, "찾기"),
          searchBox({ label: "경로나 이유로 찾기", value: skipSearch, key: "skip-search", attrs: { id: "skip-search" },
            oninput: (value) => { skipSearch = value; paintTable(); } }))),
      table),
  ];
}

// --- add dialog ---------------------------------------------------------------------------------

function field(id, label, control, help) {
  control.id = id;
  if (help) control.setAttribute("aria-describedby", `${id}-help`);
  return h("div", { class: "field" }, h("label", { for: id }, label), control, help && h("p", { class: "help", id: `${id}-help` }, help));
}

const text = (attrs) => h("input", { type: "text", maxlength: "1000", autocomplete: "off", spellcheck: "false", ...attrs });
const checkbox = () => h("input", { type: "checkbox", checked: true });

// --- Outlook 앱에서 읽기 (outlook_live.py): folders, period and attachments of an 'outlook-live' source ---
const OUTLOOK_PERIODS = [[3, "최근 3개월"], [6, "최근 6개월"], [12, "최근 12개월"], [24, "최근 2년"], [60, "최근 5년"]];

// The controls of the settings. `ask()`: the body of POST /sources/outlook-live/folders (asking runs
// the read-only script once). `entry`: the source's settings when it exists. Returns { element, load, values }.
function outlookOptions(ask, entry = {}, fromFile = () => !!entry.outlook_file) {
  const scopeHelp = () => fromFile()
    ? "고르지 않으면 이 파일에서 읽을 수 있는 모든 메일 폴더를 동기화합니다."
    : "고르지 않으면 받은 편지함(하위 폴더 포함)과 보낸 편지함을 읽습니다.";
  const tree = h("div", { class: "stack", "data-key": "outlook-folders", "aria-live": "polite" },
    h("p", { class: "help" }, scopeHelp()));
  const period = h("select", { id: "outlook-period", "data-key": "outlook-period" },
    OUTLOOK_PERIODS.map(([months, words]) => h("option", { value: String(months) }, words)),
    h("option", { value: "since" }, "이 날짜부터"),
    h("option", { value: "all" }, "전체 기간"));
  if (entry.months && !OUTLOOK_PERIODS.some(([months]) => months === entry.months)) {
    period.append(h("option", { value: String(entry.months) }, `최근 ${num(entry.months)}개월`));
  }
  period.value = entry.all_dates ? "all" : entry.since ? "since" : String(entry.months || 12);
  const since = h("input", { type: "date", "data-key": "outlook-since", "aria-label": "이 날짜부터" });
  since.value = entry.since || "";
  since.hidden = period.value !== "since";
  period.addEventListener("change", () => { since.hidden = period.value !== "since"; });
  const attach = h("input", { type: "checkbox", "data-key": "outlook-attachments" });
  attach.checked = entry.attachments === true;
  let rows = null, touched = false, turn = 0;
  const reset = () => {
    turn += 1;
    rows = null;
    touched = false;
    fill(tree, h("p", { class: "help" }, scopeHelp()));
  };
  const load = async () => {
    const mine = ++turn;
    fill(tree, h("p", { class: "help" }, "Outlook에서 폴더 목록을 받는 중입니다. Outlook 보안 확인 창이 뜨면 답하세요."));
    try {
      const found = await app.api(`${app.base()}/sources/outlook-live/folders`, "POST", ask());
      if (mine !== turn) return;
      touched = false;
      rows = found.folders.filter((f) => !f.top || f.mail).map((f) => {
        const box = h("input", { type: "checkbox", "data-key": "outlook-folder", "data-id": f.id, disabled: !f.mail || f.blocked });
        box.checked = !!f.selected;
        box.addEventListener("change", () => { touched = true; });
        const depth = Math.min(5, f.path.split("/").length - 1);
        return { f, box, label: h("label", { class: `check mail-folder depth-${depth}` }, box, h("span", null, f.name),
          h("span", { class: "muted num" }, f.count == null ? "개수 확인 불가" : `${num(f.count)}통`),
          f.blocked ? h("span", { class: "chip" }, "읽지 않음") : null) };
      });
      fill(tree, h("fieldset", { class: "mail-folders" }, h("legend", null, "읽을 폴더"), rows.map((row) => row.label)),
        h("p", { class: "help" }, `${scopeHelp()} 지운 편지함과 정크 메일은 읽지 않습니다.`),
        (found.notes || []).map((note) => h("p", { class: "small muted" }, note)));
    } catch (error) {
      if (mine !== turn) return;
      rows = null;
      fill(tree, callout("warn", h("p", { class: "message" }, error.message || String(error))));
    }
  };
  const values = () => {
    const out = { attachments: attach.checked };
    if (period.value === "since") {
      if (!since.value) throw Object.assign(new Error("읽기 시작할 날짜를 고르세요."), { control: since });
      Object.assign(out, { since: since.value, months: null });
    } else if (period.value === "all") Object.assign(out, { all_dates: true });
    else Object.assign(out, { months: Number(period.value), since: null });
    if (rows && touched) {
      const ids = rows.filter((row) => row.box.checked && !row.box.disabled).map((row) => row.f.id);
      if (!ids.length) throw Object.assign(new Error("읽을 폴더를 하나 이상 고르세요."), { control: tree });
      out.folders = ids;
    }
    return out;
  };
  const element = h("div", { class: "stack" }, tree,
    h("div", { class: "field" }, h("label", { for: "outlook-period" }, "기간"), period, since,
      h("p", { class: "help" }, "받은 날짜가 이 기간 안인 메일만 읽습니다.")),
    h("label", { class: "check" }, attach, h("span", null, "첨부 내용도 읽기 (PDF·한글·Word·PowerPoint·텍스트, 한 개 10MB까지)")),
    h("p", { class: "help" }, "끄면 첨부는 이름과 크기만 적습니다. 켜면 첨부를 Outlook에서 받아 이 컴퓨터에서 글자만 뽑습니다."));
  return { element, load, values, reset };
}

const outlookWords = (source) => [Array.isArray(source.folders) ? `폴더 ${num(source.folders.length)}개`
  : source.outlook_file ? "이 파일의 메일 폴더" : "받은 편지함·보낸 편지함",
  source.all_dates ? "전체 기간" : source.since ? `${source.since}부터` : `최근 ${num(source.months || 12)}개월`,
  source.attachments === true && "첨부 내용 포함"]
  .filter(Boolean).join(" · ");

function outlookLine(source) {
  return h("p", { class: "small muted" }, `읽는 범위: ${outlookWords(source)} `,
    btn("폴더·기간 바꾸기", () => editOutlook(source), { kind: "small quiet", attrs: { "data-key": `outlook-scope-${source.name}` } }));
}

// The settings of an added source: the same controls, the folders asked of Outlook again.
function editOutlook(source) {
  const base = app.base();
  const options = outlookOptions(() => ({ name: source.name }), source);
  const save = btn("저장", async () => {
    let values;
    try {
      values = options.values();
    } catch (error) {
      return dialog.setError(error);
    }
    try {
      await busy(save, () => app.api(`${base}/sources/${encodeURIComponent(source.name)}/outlook-live`, "POST", values));
    } catch (error) {
      return dialog.setError(error);
    }
    dialog.close();
    toast("읽는 범위를 바꿨습니다. 다음 동기화에 반영됩니다.");
    if (base === app.base()) await app.loadProject();
    app.render();
  }, { kind: "primary", attrs: { "data-key": "outlook-scope-save" } });
  const dialog = openDialog({ title: "Outlook에서 읽을 폴더와 기간", body: options.element, footer: save, wide: true });
  options.load();
}
// --- end Outlook 앱에서 읽기 ---

export function openAdd({ presetPath = "", type = "" } = {}) {
  if (!app.state.project || document.getElementById("dlg").open) return;
  const base = app.base();
  const folder = text({ placeholder: osInfo().kind === "windows" ? "C:\\Users\\이름\\Documents\\매출" : "/Users/이름/Documents/매출",
    "data-key": "add-folder" });
  const repo = text({ placeholder: "owner/repo 또는 https://github.com/owner/repo" });
  const address = text({ placeholder: "https://docs.example.com/guide/", inputmode: "url" });
  const scope = h("select", null, h("option", { value: "tree" }, "하위 페이지까지"), h("option", { value: "page" }, "이 페이지만"));
  const pages = h("input", { type: "number", min: "1", max: "500", value: "50", inputmode: "numeric" });
  scope.addEventListener("change", () => { pages.disabled = scope.value === "page"; });
  const checks = { github: checkbox(), site: checkbox() };
  const verify = (kind) => h("label", { class: "check" }, checks[kind], h("span", null, "추가하기 전에 접근할 수 있는지 확인"));
  let dialog = null;
  // Whether this site is collected through the proxy the computer is set to; on unless it is unchecked.
  const useProxy = checkbox(), proxyName = h("span", null, "시스템 설정 프록시 사용"), proxyFound = h("span", null, "확인하는 중");
  const proxyRow = h("div", { class: "field" }, h("label", { class: "check" }, useProxy, proxyName),
    h("p", { class: "help", "data-key": "add-proxy-found" }, proxyFound, " · ",
      btn("설정 › 네트워크", () => { document.getElementById("dlg").close(); app.openNetworkSettings(); },
        { kind: "quiet small", attrs: { "data-key": "add-proxy-settings" } })));
  app.api("/api/settings/proxy").then((net) => {
    const now = net.found;
    proxyName.textContent = net.mode === "manual" ? "설정 › 네트워크의 프록시 사용"
      : `${net.windows ? "Windows" : "시스템 설정"} 프록시 ${net.windows ? "설정 " : ""}사용`;
    proxyFound.textContent = net.mode === "manual" ? `직접 입력한 프록시: ${net.address}`
      : net.mode === "off" ? "설정에서 '사용 안 함'이라 직접 접속합니다"
      : now.script ? `자동 구성 스크립트가 주소마다 정합니다 (지금 예: ${now.proxy || "직접"})`
      : `찾은 프록시: ${now.proxy || "없음"}`;
  }).catch(() => { proxyFound.textContent = "프록시 설정을 확인하지 못했습니다"; });
  // 실시간으로 읽기: off by default; turning it on opens the consent text, and 추가 waits for the second box.
  const liveBox = checkbox(), liveSure = checkbox();
  liveBox.checked = false;
  liveSure.checked = false;
  const sureRow = h("div", { class: "field live-consent", hidden: true },
    h("div", { class: "callout info" }, h("div", { class: "body" }, consentLines(false))),
    h("label", { class: "check" }, liveSure, h("span", null, "위 내용을 확인했습니다")));
  const liveRow = h("div", { class: "field" }, h("label", { class: "check" }, liveBox, h("span", null, "실시간으로 읽기")),
    h("p", { class: "help" }, "질문할 때 이 사이트의 지금 페이지를 읽습니다. 메뉴·공지처럼 자주 바뀌는 사이트에 켜세요."), sureRow);
  const gate = () => {
    sureRow.hidden = !liveBox.checked;
    add.disabled = (kind === "site" && liveBox.checked && !liveSure.checked) || (kind === "outlook-live" && !outlookSure.checked);
  };
  liveBox.addEventListener("change", () => { liveSure.checked = false; gate(); });
  liveSure.addEventListener("change", gate);
  // JavaScript로 그리는 페이지 읽기: off by default; checking it next to its consent text is the consent.
  const renderBox = checkbox();
  renderBox.checked = false;
  const renderConsent = h("div", { class: "field live-consent", hidden: true },
    h("div", { class: "callout info" }, h("div", { class: "body" }, renderLines())));
  const renderRow = h("div", { class: "field" }, h("label", { class: "check" }, renderBox,
    h("span", null, "JavaScript로 그리는 페이지 읽기 (이 PC의 Edge/Chrome 사용)")),
  h("p", { class: "help" }, "받은 HTML에 본문이 없을 때만 이 PC의 브라우저로 그려서 읽습니다."), renderConsent);
  renderBox.addEventListener("change", () => { renderConsent.hidden = !renderBox.checked; });
  // Shown when the check found an empty JavaScript page: one click turns the above on and checks again.
  const jsNote = h("div", { "data-key": "add-js-note", "aria-live": "polite" });
  const offerRender = (error) => {
    const reply = error.reply || {};
    fill(jsNote, callout("info", [
      h("p", null, h("strong", null, "이 주소는 페이지를 JavaScript로 그립니다.")),
      h("p", null, reply.consent || ""),
      reply.browser ? h("p", { class: "small muted" }, `이 PC의 브라우저: ${reply.browser}`)
        : h("p", { class: "message" }, reply.browser_missing || "이 PC에서 Edge·Chrome을 찾지 못했습니다.")], {
      action: reply.browser && btn("이 PC의 브라우저로 읽어 보기", () => {
        renderBox.checked = true;
        renderConsent.hidden = false;
        fill(jsNote);
        submit().catch((e) => app.fail(e));
      }, { kind: "small", attrs: { "data-key": "add-render-try" } }) }));
    jsNote.scrollIntoView({ block: "nearest" });
    jsNote.querySelector("[data-key=add-render-try]")?.focus();
  };
  const pick = upload.picker({ onError: (error) => dialog?.setError(error) });
  // A path to an Outlook data file: its size and the time of a first sync, before it is added.
  const mailboxNote = h("div", { "data-key": "add-mailbox", "aria-live": "polite" });
  const isOutlookPath = () => /\.(pst|ost)$/i.test(cleanTyped(folder.value));
  const addLabel = () => kind === "folder" && isOutlookPath() ? "파일 직접 읽기로 추가" : "추가";
  let mailboxAsked = "", mailboxPick = null;
  const checkMailbox = async () => {
    const value = folder.value.trim().replace(/^["']+|["']+$/g, "").trim();
    if (!/\.(pst|ost)$/i.test(value)) {
      mailboxAsked = "";
      mailboxPick = null;
      fill(mailboxNote);
      return;
    }
    if (value === mailboxAsked) return;
    mailboxAsked = value;
    fill(mailboxNote, h("p", { class: "help" }, "파일을 확인하는 중"));
    try {
      const found = await app.api(`${base}/sources/mailbox-check`, "POST", { target: value });
      if (mailboxAsked !== value) return;
      const [low, high] = found.estimate.map((s) => Math.max(1, Math.round(s / 60)));
      fill(mailboxNote, callout(found.problem ? "warn" : "info", [
        h("p", { class: "num" }, `Outlook 데이터 파일 · ${upload.bytes(found.size)} · 첫 동기화 예상 ${num(low)}~${num(high)}분`),
        h("p", null, "큰 파일의 첫 동기화는 오래 걸립니다. 그동안 다른 자료의 동기화도 함께 기다립니다. 다음부터는 바뀐 메일만 읽어 빠릅니다."),
        h("p", null, "메일 본문과 보낸·받는 사람, 날짜를 읽습니다. 첨부는 이름과 크기만 적고 내용은 읽지 않습니다. 일정·연락처·작업은 읽지 않습니다."),
        found.problem && h("p", { class: "message" }, found.problem),
        found.problem && detailBox(found.detail, "add-mailbox-detail"),
        found.scan_problem && h("p", { class: "small" }, `폴더 목록을 읽지 못해 폴더와 기간은 나중에 고를 수 있습니다: ${found.scan_problem}`)]));
      mailboxPick = found.folders ? mailPicker(found, { key: "add-mail" }) : null;
      if (mailboxPick) {
        mailboxNote.append(found.big ? mailboxPick.element
          : h("details", { class: "mail-more" }, summary("읽을 폴더와 기간 고르기 (고르지 않으면 파일 전체)"), mailboxPick.element));
      }
    } catch (error) {
      if (mailboxAsked === value) fill(mailboxNote, callout("warn", h("p", { class: "message" }, error.message || String(error))));
    }
  };
  folder.addEventListener("change", () => { checkMailbox(); });
  folder.addEventListener("blur", () => { checkMailbox(); });
  // Outlook 앱에서 읽기 (experimental): 추가 waits for the consent box.
  let outlookFile = "";
  const outlookFileLabel = h("p", { class: "help", hidden: true, "data-key": "add-outlook-file" });
  const viaOutlook = btn("Outlook을 켠 채 동기화", () => step("outlook-live", cleanTyped(folder.value)), {
    kind: "small", glyph: "mail", attrs: { "data-key": "add-outlook-for-file", hidden: true },
  });
  const mailboxMode = h("div", { class: "callout info", hidden: true }, icon("mail"),
    h("div", { class: "body" }, h("p", { class: "head" }, "Outlook 데이터 파일 읽기"),
      h("p", null, "Outlook에서 열고 있지 않은 파일이나 내보낸 PST 사본은 파일 직접 읽기로 추가하세요."),
      osInfo().kind === "windows" && h("p", null, "클래식 Outlook에서 파일을 열어 둔 상태라면 아래 버튼을 누르세요."),
      viaOutlook));
  const showOutlookChoice = () => {
    mailboxMode.hidden = !isOutlookPath();
    viaOutlook.hidden = osInfo().kind !== "windows";
    if (kind === "folder" && !add.hasAttribute("aria-busy")) add.textContent = addLabel();
  };
  folder.addEventListener("input", showOutlookChoice);
  folder.addEventListener("change", showOutlookChoice);
  const outlookStore = text({ placeholder: "비워 두면 모든 저장소" });
  const storeField = field("add-outlook-store", "Outlook 저장소 이름 (선택)", outlookStore,
    "Outlook 왼쪽 폴더 목록 맨 위의 이름(메일 주소나 데이터 파일 이름)입니다.");
  const outlookSure = checkbox();
  outlookSure.checked = false;
  outlookSure.setAttribute("data-key", "add-outlook-consent");
  outlookSure.addEventListener("change", () => { gate(); outlookAsk.disabled = !outlookSure.checked; });
  const outlookTarget = () => outlookFile ? { outlook_file: outlookFile } : { store: outlookStore.value.trim() };
  const outlook = outlookOptions(() => ({ consent: true, ...outlookTarget() }), {}, () => !!outlookFile);
  outlookStore.addEventListener("input", outlook.reset);
  const outlookAsk = btn("Outlook에서 폴더 불러오기", () => outlook.load(), { kind: "small", attrs: { "data-key": "add-outlook-folders" } });
  outlookAsk.disabled = true;
  const panels = {
    "outlook-live": h("div", { class: "stack", "data-type-panel": "outlook-live", hidden: true },
      callout("warn", [
        h("p", null, "실험적 기능입니다. Windows에서 클래식 Outlook이 실행 중일 때만 읽습니다. 새 Outlook은 지원하지 않습니다."),
        h("p", null, "새 Outlook에는 메일을 읽는 데 필요한 COM 연결이 없습니다. 조직에서 허용하면 시작 메뉴에서 Outlook (classic)을 열어 주세요."),
        h("p", null, "새 Outlook을 계속 쓰려면 필요한 메일만 별도 폴더에 .eml 또는 .msg로 저장한 뒤 그 폴더를 추가하세요. 폴더 안의 다른 파일도 함께 읽습니다."),
        btn("메일 폴더로 추가", () => step("folder"), { kind: "small", attrs: { "data-key": "add-outlook-as-folder" } }),
        h("p", null, "Outlook에 연결해 고른 폴더의 메일 본문과 보낸·받는 사람, 날짜, 첨부 이름을 읽습니다(첨부 내용은 켰을 때만). 아무것도 보내거나 지우거나 바꾸지 않고, 지운 편지함과 정크 메일은 읽지 않습니다."),
        h("p", null, "읽는 동안 Outlook 보안 확인 창이 뜰 수 있습니다. 허용해야 읽습니다. 처음에는 오래 걸리고, Outlook이 느려지지 않게 조금씩 나눠 읽습니다. 다음부터는 바뀐 메일만 읽습니다.")],
        { head: "Outlook 앱에서 읽기 (실험적)" }),
      storeField, outlookFileLabel,
      h("label", { class: "check" }, outlookSure, h("span", null, "위 내용을 확인했고 Outlook에서 메일을 읽는 데 동의합니다")),
      h("div", null, outlookAsk), outlook.element),
    folder: h("div", { class: "stack", "data-type-panel": "folder" }, pathField({ input: folder, key: "add-folder", kind: "either",
      label: "폴더 또는 Outlook 데이터 파일", filters: OUTLOOK, purpose: "source", project: app.state.id,
      help: "[폴더 선택…]이나 [파일 선택…]으로 고르거나 경로를 직접 적습니다. 저장한 메일(.eml·.msg)은 폴더를, Outlook 데이터(.pst·.ost)는 파일을 선택하세요." }).node,
    mailboxMode, mailboxNote),
    github: h("div", { class: "stack", "data-type-panel": "github", hidden: true },
      field("add-repo", "저장소", repo, "비공개 저장소는 이 컴퓨터의 git 로그인을 그대로 씁니다. "
        + "git 저장소는 위키가 있으면 함께 받습니다(위키 주소를 붙여 넣어도 됩니다)."), verify("github")),
    site: h("div", { class: "stack", "data-type-panel": "site", hidden: true },
      field("add-url", "주소", address, "같은 사이트의 하위 페이지만 수집합니다. 로그인이 필요한 사이트는 지원하지 않습니다. "
        + ".html 로 끝나지 않는 주소(/guide/, .php, .aspx, #!/ 화면)도 됩니다."),
      field("add-scope", "범위", scope), field("add-pages", "최대 페이지 수", pages), verify("site"), proxyRow, liveRow, renderRow, jsNote),
    files: h("div", { class: "stack", "data-type-panel": "files", hidden: true }, pick.node,
      upload.missingFormats(app.state.status)
        && callout("info", upload.missingFormats(app.state.status).map((text) => h("p", null, text)))),
  };

  const category = h("select", null);
  const categoryName = text({ maxlength: "30" });
  const categoryRow = field("add-category", "분류", category);
  const nameRow = field("add-category-name", "새 분류 이름", categoryName);
  nameRow.hidden = true;
  category.addEventListener("change", () => {
    nameRow.hidden = category.value !== "new";
    if (!nameRow.hidden) categoryName.focus();
  });
  const paintCategories = (value) => {
    fill(category, h("option", { value: "" }, "미분류"),
      inTreeOrder().map(({ node, level }) => h("option", { value: node.id }, `${"　".repeat(level - 1)}${node.name}`)),
      h("option", { value: "new" }, "새 분류…"));
    category.value = value;
    categoryRow.hidden = !!cats?.error;
  };
  paintCategories(nodeOf(selected) ? selected : "");
  if (!cats) loadCategories().then(() => { if (base === app.base()) paintCategories(category.value); });

  const name = text({ maxlength: "64" });
  const nameField = field("add-name", "이름 (선택)", name, "비워 두면 폴더·저장소·사이트 이름을 씁니다.");
  const include = text({ placeholder: "*.csv, docs/*" });
  const exclude = text({ placeholder: "backups/*" });
  const includeRow = field("add-include", "이 파일만 가져오기", include);
  const filters = summary("가져올 파일 고르기 (선택)");
  const filterBox = h("details", null, filters, h("div", { class: "stack" }, includeRow,
    field("add-exclude", "이 파일은 빼기", exclude, "쉼표로 구분합니다. * 는 아무 글자나 뜻합니다.")));
  let kind = "folder";
  // Two steps in one dialog: the kinds as a list of rows, then the form of the kind that was chosen.
  const kindList = h("div", { class: "kindlist", role: "group", "aria-label": "자료 종류" },
    sourceChoices("add-kind", (kind) => step(kind), true));
  const kindHead = h("div", { class: "kindhead" },
    btn("종류", () => step(null), { kind: "quiet small", glyph: "left", attrs: { "data-key": "add-back", "aria-label": "종류 다시 고르기" } }),
    h("b", { class: "kindname" }));
  const form = h("div", { class: "stack", hidden: true }, kindHead, panels.folder, panels.github, panels.site, panels.files,
    panels["outlook-live"], nameField, categoryRow, nameRow, filterBox);
  const step = (value, file = "") => {
    const picking = value === null;
    kindList.hidden = !picking;
    form.hidden = picking;
    add.hidden = picking;
    dialog?.setError(null);
    if (picking) {
      kindList.querySelector(`[data-key=add-kind-${kind}]`)?.focus();
      return;
    }
    if (value === "outlook-live") {
      outlookFile = file;
      storeField.hidden = !!file;
      outlookFileLabel.hidden = !file;
      outlookFileLabel.textContent = file ? `클래식 Outlook에서 이 파일을 연 상태로 두세요. 선택한 파일만 읽습니다. ${file}` : "";
      outlookSure.checked = false;
      outlookAsk.disabled = true;
      outlook.reset();
    }
    choose(value);
    gate();
    kindHead.querySelector(".kindname").textContent = KIND_ROWS.find(([key]) => key === value)[1];
    const first = form.querySelector(`[data-type-panel=${value}] input:not([type=hidden],[type=checkbox],[type=file]),[data-type-panel=${value}] .picker .btn`);
    (first || form.querySelector("[data-key=add-back]"))?.focus();
  };
  const choose = (value) => {
    kind = value;
    add.textContent = addLabel();
    for (const [key, panel] of Object.entries(panels)) panel.hidden = key !== kind;
    includeRow.hidden = kind === "site";
    filterBox.hidden = kind === "files" || kind === "outlook-live";
    nameField.querySelector(".help").textContent = kind === "files" ? "비워 두면 올린 폴더의 이름을 씁니다."
      : "비워 두면 폴더·저장소·사이트 이름을 씁니다.";
    exclude.placeholder = kind === "site" ? "blog/*" : "backups/*";
    filters.lastChild.textContent = kind === "site" ? "제외할 주소 고르기 (선택)" : "가져올 파일 고르기 (선택)";
    dialog?.setError(null);
  };
  const add = h("button", { type: "submit", class: "btn primary", hidden: true }, "추가");
  const target = () => ({ folder, github: repo, site: address })[kind];
  const wrong = (control, message) => {
    dialog.setError(new Error(message));
    control.setAttribute("aria-invalid", "true");
    control.focus();
  };

  async function submit() {
    if (add.disabled) return;
    for (const control of [folder, repo, address, pages, categoryName]) control.removeAttribute("aria-invalid");
    dialog.setError(null);
    let body = { type: kind, name: name.value.trim() }, files = null;
    if (kind === "outlook-live") {
      if (!outlookSure.checked) return wrong(outlookSure, "Outlook 앱에서 읽기의 안내를 확인하고 동의하세요.");
      try {
        Object.assign(body, outlookTarget(), { consent: true }, outlook.values());
      } catch (error) {
        return error.control ? wrong(error.control, error.message) : dialog.setError(error);
      }
    } else if (kind === "files") {
      try {
        files = pick.collect();
      } catch (error) {
        return dialog.setError(error);
      }
      // One chosen folder names the bundle.
      const tops = new Set(files.items.map((item) => (item.path.includes("/") ? item.path.split("/")[0] : "")));
      if (!body.name && tops.size === 1) body.name = [...tops][0].slice(0, 64);
    } else {
      // A path pasted from a file manager often comes wrapped in quotes.
      const value = target().value.trim().replace(/^["']+|["']+$/g, "").trim();
      if (!value) return wrong(target(), { folder: "폴더 경로를 입력하세요.", github: "저장소를 입력하세요.", site: "주소를 입력하세요." }[kind]);
      const split = (s) => s.split(",").map((p) => p.trim()).filter(Boolean);
      Object.assign(body, { target: value, exclude: split(exclude.value), verify: kind === "folder" ? true : checks[kind].checked });
      // A big data file always says what to read; a small one only when something was picked.
      if (kind === "folder" && mailboxPick && mailboxAsked === value && (mailboxNote.querySelector("[data-key=add-mail-pick]"))) {
        const big = !mailboxNote.querySelector("details.mail-more");
        if (big || mailboxPick.dirty()) {
          try {
            Object.assign(body, { mail_scope: mailboxPick.scope(), mail_copy: mailboxPick.copy() });
          } catch (error) {
            return dialog.setError(error);
          }
        }
      }
      if (kind === "site") {
        body.proxy = useProxy.checked;
        if (liveBox.checked) {
          if (!liveSure.checked) return wrong(liveSure, "실시간으로 읽기의 안내를 확인했는지 체크하세요.");
          Object.assign(body, { live: true, agreed: true });
        }
        if (renderBox.checked) body.render = { mode: "auto", agreed: true };
        body.max_pages = scope.value === "page" ? 1 : Number(pages.value);
        if (!Number.isInteger(body.max_pages) || body.max_pages < 1 || body.max_pages > 500) {
          return wrong(pages, "최대 페이지 수는 1에서 500 사이의 정수입니다.");
        }
      } else body.include = split(include.value);
    }
    if (category.value === "new" && !categoryName.value.trim()) return wrong(categoryName, "새 분류 이름을 입력하세요.");

    add.textContent = "확인하는 중…";
    let entry, cid = category.value || null;
    try {
      await busy(add, async () => {
        if (cid === "new") {
          const made = await createCategory(categoryName.value.trim(), null);
          cid = made.category.id;
          paintCategories(cid);  // a second try after a refused source uses it, not another one
          nameRow.hidden = true;
        }
        entry = (await app.api(`${base}/sources`, "POST", { ...body, category: cid })).source;
      });
    } catch (error) {
      add.textContent = addLabel();
      dialog.setError(error);
      if (error.code === "js_only") offerRender(error);
      return target()?.setAttribute("aria-invalid", "true");
    }
    dialog.close();
    toast(entry.file ? "자료를 추가했습니다. 첫 동기화는 오래 걸리고, 다음부터는 바뀐 메일만 읽습니다."
      : kind === "files" ? "자료를 추가했습니다."
      : kind === "github" ? "자료를 추가했습니다. 모든 브랜치와 전체 이력을 곧 받습니다."
      : "자료를 추가했습니다. 동기화하면 반영됩니다.");
    // The new card is brought into view.
    if (selected !== "all" && !(selected === "none" ? !cid : below(selected).includes(cid))) selected = "all";
    clearSearch();
    await loadCategories();
    await Promise.all([app.loadProject(), app.loadStatus()]);
    app.render();
    actions.querySelector("[data-key=add-source]")?.focus();
    if (files && (files.items.length || files.refused.length)) sendFiles(entry, files);
    // Registering a repository is all there is to do: it is read in now.
    if (kind === "github" && !syncing()) await start();
    return undefined;
  }

  dialog = openDialog({
    title: "자료 추가",
    body: [kindList, form],
    footer: [btn("취소", () => dialog.close()), add],
    onSubmit: () => submit().catch((error) => app.fail(error)),
  });
  if (type && KIND_ROWS.some(([key]) => key === type)) step(type);
  if (presetPath) {
    step("folder");
    folder.value = presetPath;
    folder.dispatchEvent(new Event("input", { bubbles: true }));
    folder.dispatchEvent(new Event("change", { bubbles: true }));
  }
  // Files dropped on the dialog choose the type 파일. Best effort: where the desktop app's webview names the dropped
  // folder's or file's real path (droppedPath; browsers never do), it fills the 폴더 box instead of uploading.
  upload.dropZone(dialog.form, (transfer) => {
    const path = droppedPath(transfer);
    if (path) {
      step("folder");
      folder.value = path;
      folder.dispatchEvent(new Event("input"));
      folder.dispatchEvent(new Event("change"));
      folder.focus();
      return;
    }
    step("files");
    pick.drop(transfer);
  });
}
