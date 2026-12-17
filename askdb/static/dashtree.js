// The dashboard tree in the sidebar (design-dashboard-tree §7): folders and dashboards, made like notes.
// It is also the 대시보드 view's module for app.js: it owns the list, the route `#/<project>/dash/<id>` and the
// empty page; the page of one dashboard (cards, grid, edit mode) is board.js, which exports `open(id)`,
// `close()` and `dirty()`. Behaviour follows the wiki tree (wikitree.js) and its rows and dialogs are drawn with
// the same classes; nothing of wikitree.js or explorer.js is changed.
import { h, icon, fill, btn, busy, openDialog, confirmDialog, openMenu, toast, num, searchBox, callout, when,
  emptyState, skeleton, errorCallout } from "./ui.js";
import * as board from "./board.js";
import { newDashboard, aiDashboard, folderOptions, onChange, registerDashAi } from "./dashnew.js";
import { jobList, onJobs, openJob, stateOf } from "./aijobs.js";
import * as busymodel from "./busymodel.js";
import * as bz from "./busy.js";

const TYPE = "application/x-askdb-dash";
const HOVER = 800;  // ms over a closed folder while dragging
const LEVELS = 3;
const TOO_DEEP = "폴더는 세 단계까지 만들 수 있습니다.";
const EMPTY_NAME = "이름에 쓸 수 없는 글자가 있거나 비어 있습니다.";
const LEAVE = "저장하지 않은 변경이 있습니다. 이 대시보드를 떠날까요?";
const names = new Intl.Collator("ko");
const DASH_ID = /^b[0-9a-f]{10}$/;

// The AI dashboards of this project that work or wait for 검토하기 (aijobs.js, kind "dash"), for the marks of the tree.
const dashJobs = () => jobList(app?.state.id, "dash").map((job) => ({ id: job.id, state: stateOf(job), since: job.started_at || null,
  folder: job.folder || "", job }));

const dirOf = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");
const within = (path, folder) => path === folder || path.startsWith(`${folder}/`);
const segments = (path) => (path ? path.split("/") : []);
const objectParticle = (word) => {
  const last = String(word).trim().slice(-1);
  const code = last.charCodeAt(0);
  if (code >= 0xac00 && code <= 0xd7a3) return (code - 0xac00) % 28 === 0 ? "를" : "을";
  return "을(를)";
};

let app = null, root = null, side = null, home = null, back = null, landing = null, tree = null, results = null, said = null;
let hint = null, search = null, newButton = null;
let data = null, error = null;
let current = null;  // the open dashboard's id
let opened = false;  // board.open(current) was called
let asked = 0;
let rowOf = new Map();  // row element -> row
let rowFocus = "";
let wanted = null;  // {id, at}: where the keyboard goes once the row is drawn
const expanded = new Set();
let query = "", found = null, timer = null, searched = 0;
let drag = null, hover = null, refused = "", later = false;
let drawn = "";

const api = (rest = "", method = "GET", body) => app.api(`${app.base()}/dash${rest}`, method, body);
const say = (failure) => toast(failure?.message || String(failure), { ms: 6000 });

// --- the module of the view ---------------------------------------------------------------------

export function init(given) {
  app = given;
  board.init?.(app);
  registerDashAi(context());   // a proposal that arrives in another menu, or after a reload, opens here
  root = document.getElementById("v-dash");
  search = searchBox({ label: "대시보드 찾기", placeholder: "검색", key: "dt-search", attrs: { maxlength: "100" },
    oninput: (value) => { query = value.trim(); ask(); } });
  search.input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    const first = results.querySelector(".dt-hit");
    if (first) { e.preventDefault(); first.click(); }
  });
  newButton = btn("대시보드", () => start(), { kind: "small", glyph: "plus", attrs: { "data-key": "dt-new", "aria-label": "새 대시보드" } });
  const adds = h("div", { class: "dt-adds" }, newButton,
    btn("폴더", () => newFolder({}), { kind: "small", glyph: "folder-plus", attrs: { "data-key": "dt-new-folder", "aria-label": "새 폴더" } }),
    btn("AI", () => aiDashboard(context(), { folder: folderNow() }), { kind: "small", glyph: "spark",
      attrs: { "data-key": "dt-ai", "aria-label": "AI에게 시키기", title: "AI에게 시키기" } }));
  hint = h("div", { class: "dt-hint" });
  said = h("p", { class: "sr", role: "status" });
  tree = h("div", { class: "wk-tree dt-tree", role: "tree", "aria-label": "대시보드 트리" });
  results = h("div", { class: "dt-results", role: "list", "aria-label": "찾은 대시보드", hidden: true });
  side = h("aside", { class: "wk-side dt-side", "aria-label": "대시보드 목록" }, search, adds, hint, tree, results, said);
  side.hidden = true;  // until there is a list
  tree.addEventListener("click", onClick);
  tree.addEventListener("keydown", onKey);
  tree.addEventListener("contextmenu", onContext);
  tree.addEventListener("dragstart", onDragStart);
  tree.addEventListener("dragover", onDragOver);
  tree.addEventListener("drop", onDrop);
  tree.addEventListener("dragend", onDragEnd);
  home = h("div", { class: "dt-home" });
  back = h("div", { class: "dt-back" },
    btn("대시보드 목록", () => app.go("dash"), { kind: "quiet small", glyph: "left", attrs: { "data-key": "dt-back" } }));
  landing = h("div", { class: "scroll pg dt-landing", tabindex: "-1", role: "region", "aria-label": "대시보드" });
  root.prepend(back, home, landing);
  root.dataset.dash = "none";
  app.pane("dash", side, home);
  onChange(() => reload());
  onJobs(() => paintAll());  // an AI dashboard started, finished or seen: the marks follow
  addEventListener("keydown", onUndoKey);
}

export function reset() {
  asked += 1;
  closeBoard();
  board.reset?.();
  data = error = found = null;
  current = null;
  query = "";
  search.input.value = "";
  expanded.clear();
  rowFocus = "";
  drawn = "";
  clearTimeout(timer);
  root.dataset.dash = "none";
  paintAll();
}

export async function enter() {
  const turn = ++asked;
  try {
    await load();
  } catch (failure) {
    if (turn === asked) { error = failure; paintAll(); }
    return;
  }
  if (turn === asked) settle();
}

export function leave() {
  asked += 1;
  closeBoard();
}

export function paint() {
  if (opened) board.paint?.();
  paintAll();
}

// The tree after something changed in the open page (a rename, a card added): counts and titles follow.
export const refresh = () => reload();
export const select = (id) => { current = id; paintAll(); };
export function mount(el) { home.append(el); }

function closeBoard() {
  if (!opened) return;
  opened = false;
  (board.close || board.leave)?.call(board);
}

// What the route says (the open dashboard) is shown; no id on the desktop opens the last one used.
function settle() {
  let id = app.state.route?.id || null;
  if (id && !byId(id)) {
    toast("대시보드를 찾을 수 없습니다");
    id = null;
  }
  if (!id && app.state.mode === "desktop" && data.dashboards.some((d) => d.id)) {
    const last = app.pref("dashLast");
    id = byId(last)?.id || data.dashboards.find((d) => d.id)?.id || null;
  }
  const wantHash = app.hashOf("dash", id ? { id } : null);
  if (location.hash !== wantHash) history.replaceState(null, "", wantHash);
  app.state.route = id ? { id } : null;
  show(id);
}

function show(id) {
  if (id === current && opened === !!id) { paintAll(); return; }
  closeBoard();
  current = id;
  root.dataset.dash = id ? "open" : "none";
  if (id) {
    app.setPref("dashLast", id);
    opened = true;
    board.open?.(id);
    for (let at = byId(id)?.folder || ""; at; at = dirOf(at)) expanded.add(at);
    wanted = { id: `d:${byId(id)?.path}`, at: Date.now() };
  }
  paintAll();
}

const dirty = () => !!(opened && board.dirty?.());

async function load() {
  const found = await api();
  data = found;
  error = null;
  return found;
}

async function reload() {
  const turn = asked;
  try {
    await load();
  } catch (failure) {
    if (turn === asked) error = failure;
  }
  if (turn !== asked) return;
  if (current && !byId(current)) {  // taken away (by the person here or elsewhere)
    app.go("dash");
    return;
  }
  paintAll();
}

const byId = (id) => (id && data ? data.dashboards.find((d) => d.id === id) : null);

// --- what the listing says ----------------------------------------------------------------------

function model() {
  const kids = new Map(), boards = new Map(), known = new Set();
  for (const f of data.folders) known.add(f.path);
  for (const d of data.dashboards) if (d.folder && !known.has(d.folder)) known.add(d.folder);  // never hide a dashboard
  for (const path of [...known]) {
    const parent = dirOf(path);
    if (parent && !known.has(parent)) known.add(parent);
  }
  const count = new Map(data.folders.map((f) => [f.path, f.count]));
  for (const path of known) kids.set(dirOf(path), [...(kids.get(dirOf(path)) || []), path]);
  for (const list of kids.values()) list.sort((a, b) => names.compare(a.slice(a.lastIndexOf("/") + 1), b.slice(b.lastIndexOf("/") + 1)));
  for (const d of data.dashboards) boards.set(d.folder, [...(boards.get(d.folder) || []), d]);
  for (const list of boards.values()) list.sort((a, b) => names.compare(a.title, b.title) || (a.path < b.path ? -1 : 1));
  return { kids, boards, count, known };
}

const nameOf = (path) => path.slice(path.lastIndexOf("/") + 1);

function rowsOf(m) {
  const out = [];
  const walk = (path, level) => {
    for (const kid of m.kids.get(path) || []) {
      const isOpen = expanded.has(kid);
      out.push({ type: "folder", id: `f:${kid}`, path: kid, level, open: isOpen, count: m.count.get(kid) || 0 });
      if (isOpen) walk(kid, level + 1);
    }
    for (const d of m.boards.get(path) || []) out.push({ type: "dash", id: `d:${d.path}`, d, level });
  };
  walk("", 1);
  out.push({ type: "trash", id: "trash", level: 1, count: data.trash || 0 });
  return out;
}

function rowEl(row) {
  const folder = row.type === "folder", trash = row.type === "trash";
  const title = folder ? nameOf(row.path) : trash ? "휴지통" : row.d.title;
  const damaged = row.type === "dash" && row.d.damaged;
  const selected = row.type === "dash" && !!row.d.id && row.d.id === current;
  const label = folder ? `${title}, 대시보드 ${num(row.count)}개` : trash ? `휴지통 ${num(row.count)}개`
    : [title, damaged ? "손상됨" : `카드 ${num(row.d.cards)}장`].join(", ");
  const draggable = app.state.mode === "desktop" && !trash && !damaged;
  const node = h("div", { class: `wk-trow dt-trow${folder ? " is-folder" : ""}${trash ? " is-trash" : ""}`, role: "treeitem",
    tabindex: "-1", "data-key": trash ? "dt-trash" : folder ? `dt-f ${row.path}` : `dt-d ${row.d.path}`, "data-row": row.id,
    "data-depth": String(row.level - 1), "aria-level": String(row.level),
    "aria-expanded": folder ? String(row.open) : null, "aria-selected": String(selected), "aria-label": label,
    title, draggable: draggable ? "true" : null },
  h("span", { class: "wk-tchev", "aria-hidden": "true" }, folder && icon("chev")),
  icon(trash ? "trash" : folder ? (row.open ? "folder-open" : "folder") : "dash", "wk-tglyph"),
  h("span", { class: "wk-tname" }, title),
  folder && jobsGlyph(row.path),
  damaged && h("span", { class: "chip warn", "aria-hidden": "true" }, "손상됨"),
  (folder || (trash && row.count > 0)) && h("span", { class: "wk-tcount", "aria-hidden": "true" }, num(row.count)),
  !trash && h("button", { type: "button", class: "wk-more", tabindex: "-1", "aria-haspopup": "menu",
    "aria-label": `${title} 메뉴`, "data-key": `dt-more ${row.id}` }, icon("more")));
  rowOf.set(node, row);
  return node;
}

// The mark of a folder: the AI dashboards being made in it or below it, or waiting there (busymodel.folderMark).
function jobsGlyph(path) {
  const mark = busymodel.folderMark(busymodel.jobCounts(dashJobs().filter((j) => j.folder === path || j.folder.startsWith(`${path}/`))));
  if (mark.state === "idle") return null;
  const glyph = bz.glyph(mark);
  glyph.title = `AI 대시보드: ${mark.tip}`;
  return glyph;
}

// 'AI 작업 2개' above the tree while a dashboard is being made or its proposal waits: opens the first that waits.
function jobsLine() {
  const jobs = dashJobs();
  const mark = busymodel.jobsMark(jobs, Date.now());
  if (mark.state === "idle") return null;
  const first = jobs.find((j) => j.state === "ready") || jobs[0];
  return h("button", { type: "button", class: "dt-ai-line quiet", "data-key": "dt-ai-jobs", title: mark.tip,
    "aria-label": `${mark.tip}. ${mark.state === "waiting" ? "검토하기" : "보기"}`, onclick: () => openJob(first.job) },
  bz.glyph(mark), h("span", { class: "dt-ai-word" }, mark.word), mark.state === "waiting" && h("span", { class: "dt-ai-go" }, "검토하기"));
}

function paintAll() {
  if (!app || !side) return;
  const key = JSON.stringify([!!data, error?.message, current, [...expanded], found?.hits?.length ?? null, query,
    app.state.mode, data?.dashboards.map((d) => [d.path, d.title, d.cards, d.damaged]), data?.folders.map((f) => f.path),
    data?.trash, dashJobs().map((j) => [j.id, j.state, j.folder])]);
  if (drag) { later = true; return; }
  paintLanding();
  if (key === drawn && !wanted) return;
  drawn = key;
  paintSide();
}

function paintSide() {
  const has = !!data;
  side.hidden = !has && !error;
  newButton.disabled = !has;
  results.hidden = !query;
  tree.hidden = !!query;
  if (!data) {
    fill(hint, error && callout("crit", [h("p", null, error.message || String(error)),
      btn("다시 시도", () => reload(), { kind: "small", attrs: { "data-key": "dt-retry" } })], { head: "대시보드를 불러오지 못했습니다" }));
    fill(tree);
    return;
  }
  fill(hint, data.notice && callout("warn", data.notice), jobsLine(),
    !data.dashboards.length && !data.folders.length && h("p", { class: "help dt-none" },
      "대시보드가 없습니다. 답의 차트나 표를 고정하거나 새로 만드세요."));
  if (query) { paintResults(); return; }
  const m = model();
  rowOf = new Map();
  fill(tree, rowsOf(m).map(rowEl));
  const all = rows();
  const stop = all.find((node) => node.dataset.row === rowFocus) || all.find((node) => node.getAttribute("aria-selected") === "true") || all[0];
  for (const node of all) node.setAttribute("tabindex", node === stop ? "0" : "-1");
  if (wanted && Date.now() - wanted.at > 2000) wanted = null;
  if (wanted) {
    const target = all.find((node) => node.dataset.row === wanted.id);
    if (target && target.offsetParent !== null) {
      wanted = null;
      rowFocus = target.dataset.row;
      for (const node of all) node.setAttribute("tabindex", node === target ? "0" : "-1");
      if (document.activeElement === document.body || side.contains(document.activeElement)) target.focus({ preventScroll: false });
    }
  }
}

const rows = () => [...tree.querySelectorAll(".dt-trow")];

function paintLanding() {
  const none = !current;
  landing.hidden = !none;
  if (!none) return;
  if (error && !data) {
    fill(landing, h("div", { class: "column" }, errorCallout(error, "대시보드를 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", () => reload(), { attrs: { "data-key": "dt-land-retry" } }))));
    return;
  }
  if (!data) { fill(landing, h("div", { class: "column" }, skeleton())); return; }
  const empty = !data.dashboards.length;
  fill(landing, emptyState({ glyph: "dash",
    title: empty ? "대시보드가 없습니다" : "대시보드를 고르세요",
    text: empty ? "답의 차트나 표를 고정하거나 새로 만드세요." : "왼쪽 목록에서 열거나 새로 만들 수 있습니다.",
    actions: [btn("새 대시보드", () => start(), { kind: "primary", glyph: "plus", attrs: { "data-key": "dt-land-new" } }),
      btn("AI에게 시키기", () => aiDashboard(context(), { folder: folderNow() }), { glyph: "spark", attrs: { "data-key": "dt-land-ai" } })] }));
}

// --- search ---------------------------------------------------------------------------------------

function ask() {
  clearTimeout(timer);
  const turn = ++searched;
  found = null;
  drawn = "";
  paintAll();
  if (!query) return;
  timer = setTimeout(async () => {
    let reply;
    try {
      reply = await api(`/search?q=${encodeURIComponent(query)}`);
    } catch (failure) {
      if (turn === searched) { found = { error: failure, hits: [] }; drawn = ""; paintAll(); }
      return;
    }
    if (turn !== searched) return;
    found = reply;
    drawn = "";
    paintAll();
  }, 200);
}

const KIND = { dashboard: "대시보드", card: "카드", text: "글" };

function paintResults() {
  if (!found) { fill(results, h("p", { class: "help" }, "찾는 중…")); return; }
  if (found.error) { fill(results, h("p", { class: "help" }, found.error.message || String(found.error))); return; }
  if (!found.hits.length) { fill(results, h("p", { class: "help" }, "찾은 것이 없습니다.")); said.textContent = "찾은 것이 없습니다."; return; }
  said.textContent = `${num(found.hits.length)}개를 찾았습니다.`;
  fill(results, found.hits.map((hit, i) => h("button", { type: "button", class: "dt-hit", role: "listitem",
    "data-key": `dt-hit ${i}`, onclick: () => { openById(hit.id); } },
  h("span", { class: "dt-hittop" }, h("span", { class: "dt-hitname" }, hit.title), h("span", { class: "chip" }, KIND[hit.kind] || "")),
  hit.kind !== "dashboard" && h("span", { class: "help dt-snippet" }, hit.snippet))));
}

// --- the keyboard and the pointer --------------------------------------------------------------------

function openById(id) {
  if (!id) return;
  if (id === current) return;
  if (dirty() && !confirmLeave(() => app.go("dash", app.state.id, { id }))) return;
  app.go("dash", app.state.id, { id });
}

// A page with unsaved changes asks before another one replaces it; returns true when it is safe to go on.
function confirmLeave(go) {
  confirmDialog({ title: "저장하지 않은 변경", text: LEAVE, ok: "떠나기", danger: true }).then((yes) => { if (yes) go(); });
  return false;
}

function activate(row) {
  if (row.type === "trash") { openTrash(); return; }
  if (row.type === "dash") {
    if (row.d.damaged) { toast("이 파일을 읽을 수 없습니다. 휴지통으로 옮기거나 파일을 확인하세요.", { ms: 6000 }); return; }
    openById(row.d.id);
    return;
  }
  toggle(row.path);
}

function toggle(path, force) {
  const next = force ?? !expanded.has(path);
  if (next) expanded.add(path); else expanded.delete(path);
  drawn = "";
  paintAll();
}

function rove(node) {
  rowFocus = node.dataset.row;
  for (const other of rows()) other.setAttribute("tabindex", other === node ? "0" : "-1");
}

function onKey(e) {
  if (e.isComposing || e.keyCode === 229) return;
  const node = e.target.closest?.(".dt-trow");
  if (!node || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.target.matches(".wk-more") && (e.key === "Enter" || e.key === " ")) return;
  const row = rowOf.get(node);
  if (!row) return;
  const list = rows(), i = list.indexOf(node);
  const go = (target) => target?.focus();
  const level = Number(node.getAttribute("aria-level"));
  const folder = row.type === "folder";
  const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
  if (e.key === "ArrowDown") go(list[i + 1]);
  else if (e.key === "ArrowUp") go(list[i - 1]);
  else if (e.key === "Home") go(list[0]);
  else if (e.key === "End") go(list[list.length - 1]);
  else if (e.key === "ArrowRight") {
    if (folder && !row.open) toggle(row.path, true);
    else if (folder && Number(list[i + 1]?.getAttribute("aria-level")) > level) go(list[i + 1]);
  } else if (e.key === "ArrowLeft") {
    if (folder && row.open) toggle(row.path, false);
    else go(list.slice(0, i).reverse().find((r) => Number(r.getAttribute("aria-level")) < level));
  } else if (e.key === "Enter" || e.key === " ") activate(row);
  else if (e.key === "F2") rename(row);
  else if (e.key === "Delete") remove(row);
  else if (menuKey) menu(node);
  else return;
  e.preventDefault();
}

function onClick(e) {
  const node = e.target.closest?.(".dt-trow");
  const row = node && rowOf.get(node);
  if (!row) return;
  if (e.target.closest(".wk-more")) { menu(node); return; }
  node.focus({ preventScroll: true });
  rove(node);
  activate(row);
}

function onContext(e) {
  const node = e.target.closest?.(".dt-trow");
  if (!node || !rowOf.get(node)) return;
  e.preventDefault();
  if (app.state.mode === "app") return;
  node.focus({ preventScroll: true });
  rove(node);
  menu(node, e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : undefined);
}

let undoing = null;
function undoToast(message, run) {
  const mine = { node: null, run: () => { undoing = null; run(); } };
  toast(message, { ms: 8000, action: { label: "되돌리기", onclick: mine.run } });
  mine.node = document.getElementById("toasts")?.lastElementChild || null;
  undoing = mine;
}
function onUndoKey(e) {
  if (e.code !== "KeyZ" || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.isComposing) return;
  if (e.target.closest?.("input, textarea, select") || !undoing?.node?.isConnected || !side.contains(document.activeElement)) return;
  e.preventDefault();
  const { node, run } = undoing;
  node.remove();
  run();
}

// --- the row menu -------------------------------------------------------------------------------

const itemOf = (row) => (row.type === "dash"
  ? { type: "dashboard", id: row.d.id, path: row.d.path, title: row.d.title, sha: row.d.sha, damaged: row.d.damaged, folder: row.d.folder }
  : { type: "folder", path: row.path, title: nameOf(row.path), count: row.count });

function menu(node, at) {
  const row = rowOf.get(node);
  if (!row || row.type === "trash") return;
  const item = itemOf(row);
  const anchor = node.querySelector(".wk-more") || node;
  let items;
  if (row.type === "dash" && row.d.damaged) {
    items = [{ label: "삭제", icon: "trash", danger: true, hint: "Delete", onSelect: () => remove(row) }];
  } else if (row.type === "dash") {
    items = [
      { label: "열기", icon: "dash", onSelect: () => activate(row) },
      { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => rename(row) },
      { label: "옮기기…", icon: "move", onSelect: () => moveDialog(item) },
      { label: "복제", icon: "copy", onSelect: () => duplicate(item) },
      "sep",
      { label: "삭제", icon: "trash", danger: true, hint: "Delete", onSelect: () => remove(row) },
    ];
  } else {
    items = [
      { label: "새 대시보드", icon: "plus", onSelect: () => start({ folder: row.path }) },
      segments(row.path).length < LEVELS && { label: "새 폴더", icon: "folder-plus", onSelect: () => newFolder({ parent: row.path }) },
      { label: "이름 바꾸기", icon: "edit", hint: "F2", onSelect: () => rename(row) },
      { label: "옮기기…", icon: "move", onSelect: () => moveDialog(item) },
      "sep",
      { label: "삭제", icon: "trash", danger: true, hint: "Delete", onSelect: () => remove(row) },
    ];
  }
  openMenu(anchor, items, { at });
}

// --- drag (desktop) ---------------------------------------------------------------------------------

function heightOf(path, m) {
  return Math.max(1, ...[...m.known].filter((f) => within(f, path)).map((f) => segments(f).length - segments(path).length + 1));
}

// What a move of `item` into `to` ("" is the top) would be: {ok} or {ok: false, say}.
function verdict(item, to, m) {
  if ((item.type === "folder" ? dirOf(item.path) : item.folder) === to) return { ok: false, say: null };
  if (item.type === "dashboard") return item.damaged ? { ok: false, say: null } : { ok: true };
  if (within(to, item.path)) return { ok: false, say: null };
  if ((to ? segments(to).length : 0) + heightOf(item.path, m) > LEVELS) return { ok: false, say: TOO_DEEP };
  return { ok: true };
}

function dropOf(e) {
  const under = e.target.nodeType === 1 ? e.target : e.target.parentElement;
  const node = under?.closest?.(".dt-trow");
  const row = node && rowOf.get(node);
  if (row?.type === "folder") return { to: row.path, node, row };
  if (!node) return { to: "", node: null, row: null };  // between the rows: the top
  return null;
}

function stopHover() { clearTimeout(hover?.timer); hover = null; }
function outline(node) {
  for (const old of tree.querySelectorAll(".wk-drop")) if (old !== node) old.classList.remove("wk-drop");
  node?.classList.add("wk-drop");
}
function endDrag() {
  stopHover();
  outline(null);
  drag = null;
  refused = "";
  if (later) { later = false; drawn = ""; paintAll(); }
}

function onDragStart(e) {
  const node = e.target.closest?.(".dt-trow");
  const row = node && rowOf.get(node);
  if (!row || app.state.mode !== "desktop" || row.type === "trash") { e.preventDefault(); return; }
  drag = itemOf(row);
  refused = "";
  e.dataTransfer.setData(TYPE, row.id);
  e.dataTransfer.effectAllowed = "move";
}

function onDragOver(e) {
  if (!drag || !e.dataTransfer.types.includes(TYPE)) return;
  const over = dropOf(e);
  const row = over?.row;
  const closed = row && !row.open && !within(row.path, drag.path) ? row.path : null;
  if (closed !== (hover?.path ?? null)) {
    stopHover();
    if (closed) hover = { path: closed, timer: setTimeout(() => toggle(closed, true), HOVER) };
  }
  const result = over ? verdict(drag, over.to, model()) : { ok: false, say: null };
  refused = over && !result.ok && result.say ? result.say : "";
  outline(over?.node && result.ok ? over.node : null);
  if (!result.ok) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
}

function onDrop(e) {
  if (!drag) return;
  e.preventDefault();
  const over = dropOf(e), item = drag;
  const result = over ? verdict(item, over.to, model()) : { ok: false };
  endDrag();
  if (over && result.ok) moveTo(item, over.to);
}

function onDragEnd(e) {
  if (refused && e.dataTransfer?.dropEffect === "none") toast(refused, { ms: 6000 });
  endDrag();
}

// --- changes -------------------------------------------------------------------------------------------

const target = (item) => (item.type === "dashboard" && item.id ? { type: "dashboard", id: item.id } : { type: item.type, path: item.path });
const touches = (item) => !!current && (item.type === "dashboard" ? item.id === current : within(byId(current)?.folder || "", item.path));

async function mutate(work) {
  try {
    const done = await work();
    return done ?? true;
  } catch (failure) {
    say(failure);
    await reload();
    if (failure?.code === "changed" && current) board.open?.(current);
    return null;
  }
}

async function moveTo(item, to) {
  if (touches(item) && dirty()) { toast("저장하지 않은 변경이 있어 옮기지 않았습니다. 먼저 저장하거나 버리세요.", { ms: 6000 }); return; }
  const done = await mutate(() => api("/move", "POST", { ...target(item), to, ...(item.sha ? { sha: item.sha } : {}) }));
  if (!done) return;
  if (to) expanded.add(to);
  wanted = { id: item.type === "folder" ? `f:${done.path}` : `d:${done.path}`, at: Date.now() };
  await reload();
  if (touches(item) && current) board.open?.(current);
  said.textContent = `${item.title}${objectParticle(item.title)} ${to ? nameOf(to) : "맨 위"}로 옮겼습니다.`;
  toast(`${to ? `‘${nameOf(to)}’` : "맨 위"}로 옮겼습니다`);
}

function rename(row) {
  if (row.type === "trash" || (row.type === "dash" && row.d.damaged)) return;
  renameDialog(itemOf(row));
}

function renameDialog(item) {
  const page = item.type === "dashboard";
  const input = h("input", { type: "text", id: "dt-rename", maxlength: page ? "120" : "60", autocomplete: "off",
    value: item.title, autofocus: true, "data-key": "dt-name" });
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "dt-ok" }, "바꾸기");
  const dialog = openDialog({
    title: "이름 바꾸기",
    body: [h("div", { class: "field" }, h("label", { for: "dt-rename" }, page ? "제목" : "이름"), input)],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const value = input.value.trim();
      if (!value) { dialog.setError(new Error(EMPTY_NAME)); input.focus(); return; }
      if (value === item.title) { dialog.close(); return; }
      if (touches(item) && dirty()) { dialog.setError(new Error("저장하지 않은 변경이 있습니다. 먼저 저장하거나 버리세요.")); return; }
      busy(ok, async () => {
        dialog.setError(null);
        const done = await api("/rename", "POST", { ...target(item), [page ? "title" : "name"]: value, ...(item.sha ? { sha: item.sha } : {}) });
        dialog.close();
        if (item.type === "folder" && expanded.delete(item.path)) expanded.add(done.path);
        wanted = { id: page ? `d:${done.path}` : `f:${done.path}`, at: Date.now() };
        await reload();
        if (touches(item) && current) board.open?.(current);
        toast("이름을 바꿨습니다");
      }).catch(async (failure) => { dialog.setError(failure); if (failure?.code === "changed") await reload(); });
    },
  });
  input.select();
}

function moveDialog(item) {
  const m = model();
  const choices = [{ path: "", depth: 0, top: true },
    ...[...m.known].sort((a, b) => a.localeCompare(b, "ko")).map((path) => ({ path, depth: segments(path).length }))];
  const here = item.type === "folder" ? dirOf(item.path) : item.folder;
  const radios = choices.map((c, i) => {
    const result = verdict(item, c.path, m);
    const same = c.path === here;
    const input = h("input", { type: "radio", name: "dt-to", value: c.path, id: `dt-to-${i}`, disabled: !result.ok && !same,
      checked: same, autofocus: same, "data-key": `dt-to ${c.path}` });
    return { c, input, same, row: h("label", { class: "wk-pick dt-pick", for: `dt-to-${i}`, "data-depth": String(c.depth) }, input,
      icon("folder"), h("span", { class: "wk-pickname" }, c.top ? "맨 위" : nameOf(c.path)),
      same && h("span", { class: "wk-here" }, "지금 여기")) };
  });
  const choice = () => radios.find((r) => r.input.checked);
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "dt-ok", disabled: true }, "옮기기");
  const dialog = openDialog({
    title: "옮기기",
    body: [h("p", { class: "wk-moving" }, `'${item.title}'${objectParticle(item.title)} 옮길 곳을 고르세요.`),
      h("fieldset", { class: "wk-picker", onchange: () => { const now = choice(); ok.disabled = !now || now.same; } },
        h("legend", { class: "sr" }, "옮길 곳"), radios.map((r) => r.row))],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const now = choice();
      if (!now || now.same) return;
      dialog.close();
      moveTo(item, now.c.path);
    },
  });
  return dialog;
}

async function duplicate(item) {
  const done = await mutate(() => api("/duplicate", "POST", { id: item.id }));
  if (!done) return;
  await reload();
  toast("복제했습니다", { action: { label: "열기", onclick: () => openById(done.id) } });
}

function remove(row) {
  if (row.type === "trash") return;
  const item = itemOf(row);
  const order = rows();
  const near = order[order.indexOf(rowNode(row.id)) + 1] || order[order.indexOf(rowNode(row.id)) - 1];
  (async () => {
    if (touches(item) && dirty()) {
      if (!(await confirmDialog({ title: "저장하지 않은 변경", text: "저장하지 않은 변경이 있습니다. 이 대시보드를 삭제할까요?", ok: "삭제", danger: true }))) return;
    }
    let dry;
    try {
      dry = await api("/delete", "POST", { ...target(item), dry: true });
    } catch (failure) {
      say(failure);
      return;
    }
    const text = item.type === "folder"
      ? `‘${item.title}’ 폴더와 안의 대시보드 ${num(dry.dashboards || 0)}개(카드 ${num(dry.cards || 0)}장)를 휴지통으로 옮깁니다. 휴지통에서 되살릴 수 있습니다.`
      : `‘${item.title}’${objectParticle(item.title)} 휴지통으로 옮깁니다(카드 ${num(dry.cards || 0)}장). 휴지통에서 되살릴 수 있습니다.`;
    if (!(await confirmDialog({ title: "삭제", text, ok: "휴지통으로 옮기기", danger: true }))) return;
    const gone = touches(item);
    const done = await mutate(() => api("/delete", "POST", { ...target(item), ...(item.sha ? { sha: item.sha } : {}) }));
    if (!done) return;
    if (item.type === "folder") expanded.delete(item.path);
    if (near?.dataset.row !== row.id) wanted = { id: near?.dataset.row || "", at: Date.now() };
    if (gone) { current = null; closeBoard(); }
    await reload();
    if (gone) app.go("dash");
    undoToast("휴지통으로 옮겼습니다", () => restore(done.trash));
  })();
}

const rowNode = (id) => rows().find((node) => node.dataset.row === id) || null;

async function restore(id) {
  const done = await mutate(() => api(`/trash/${encodeURIComponent(id)}/restore`, "POST", {}));
  if (!done) return null;
  await reload();
  toast(done.id ? "되살렸습니다" : "폴더를 되살렸습니다", done.id ? { action: { label: "열기", onclick: () => openById(done.id) } } : {});
  return done;
}

// --- dialogs: new dashboard, new folder -------------------------------------------------------------------

const folderNow = () => {
  const d = byId(current);
  return d ? d.folder : "";
};

function context() {
  return { app, data: () => data, reload, open: (id) => app.go("dash", app.state.id, { id }) };
}

function start({ folder } = {}) {
  newDashboard(context(), { folder: folder ?? folderNow() });
}

function newFolder({ parent } = {}) {
  if (!data) return;
  const where = h("select", { id: "dt-fparent", "data-key": "dt-fparent" },
    folderOptions({ folders: data.folders.filter((f) => f.depth < LEVELS) }, parent ?? folderNow().split("/").slice(0, LEVELS - 1).join("/")));
  const input = h("input", { type: "text", id: "dt-fname", maxlength: "60", autocomplete: "off", autofocus: true, "data-key": "dt-fname" });
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "dt-ok" }, "만들기");
  const dialog = openDialog({
    title: "새 폴더",
    body: [h("div", { class: "field" }, h("label", { for: "dt-fname" }, "이름"), input),
      h("div", { class: "field" }, h("label", { for: "dt-fparent" }, "위치"), where)],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (!input.value.trim()) { dialog.setError(new Error(EMPTY_NAME)); input.focus(); return; }
      busy(ok, async () => {
        dialog.setError(null);
        const made = await api("/folders", "POST", { parent: where.value, name: input.value.trim() });
        dialog.close();
        for (let at = made.path; at; at = dirOf(at)) expanded.add(at);
        wanted = { id: `f:${made.path}`, at: Date.now() };
        await reload();
        toast("폴더를 만들었습니다");
      }).catch((failure) => dialog.setError(failure));
    },
  });
}

// --- the trash ----------------------------------------------------------------------------------------

async function openTrash() {
  let shown;
  try {
    shown = await api("/trash");
  } catch (failure) {
    say(failure);
    return;
  }
  const list = h("div", { class: "dt-trash" });
  const foot = h("div", { class: "row" });
  const paintTrash = () => {
    const items = shown.items || [], unused = shown.unused || [];
    fill(list, items.length ? h("ul", { class: "wk-trashlist" }, items.map((item) => h("li", { class: "wk-trashrow" },
      icon(item.type === "folder" ? "folder" : "dash"),
      h("div", { class: "wk-ttext" }, h("p", { class: "wk-ttitle" }, item.title || "(이름 없음)"),
        h("p", { class: "wk-tmeta" }, [item.rel ? `${item.rel} · ` : "", item.deleted_at ? when(item.deleted_at) : "",
          item.type === "folder" || item.dashboards > 1 ? ` · 대시보드 ${num(item.dashboards || 0)}개` : ""].join(""))),
      h("div", { class: "wk-tacts" },
        btn("되살리기", async (e) => {
          await busy(e.currentTarget, async () => {
            await restore(item.id);
            shown = await api("/trash");
            paintTrash();
          });
        }, { kind: "small", attrs: { "data-key": `dt-t ${item.id}`, "aria-label": `${item.title} 되살리기` } }),
        btn("완전히 지우기", async () => {
          if (!(await confirmDialog({ title: "완전히 지우기", ok: "완전히 지우기", danger: true,
            text: `‘${item.title}’${objectParticle(item.title)} 완전히 지울까요? 되살릴 수 없습니다.` }))) { openTrash(); return; }
          try {
            await api(`/trash/${encodeURIComponent(item.id)}`, "DELETE");
          } catch (failure) {
            say(failure);
          }
          await reload();
          openTrash();
        }, { kind: "quiet small", attrs: { "data-key": `dt-tp ${item.id}`, "aria-label": `${item.title} 완전히 지우기` } })))))
    : h("p", { class: "help" }, "휴지통이 비어 있습니다."),
    unused.length > 0 && h("p", { class: "help" }, `어느 카드에서도 쓰지 않는 그림·웹 앱 ${num(unused.length)}개가 있습니다. 휴지통을 비울 때 함께 지웁니다.`));
    fill(foot, (items.length > 0 || unused.length > 0) && btn("휴지통 비우기", async () => {
      if (!(await confirmDialog({ title: "휴지통 비우기", ok: "휴지통 비우기", danger: true,
        text: "휴지통의 모든 것을 완전히 지웁니다. 되살릴 수 없습니다." }))) { openTrash(); return; }
      try {
        await api("/trash", "DELETE");
        toast("휴지통을 비웠습니다");
      } catch (failure) {
        say(failure);
      }
      await reload();
      openTrash();
    }, { kind: "quiet", attrs: { "data-key": "dt-t-empty" } }));
  };
  paintTrash();
  const dialog = openDialog({ title: `휴지통${shown.items?.length ? ` ${num(shown.items.length)}` : ""}`, body: [list],
    footer: [foot, btn("닫기", () => dialog.close(), { attrs: { "data-key": "dt-t-close" } })] });
  const shell = document.getElementById("dlg");
  const settled = () => {
    if (shell.open) return;
    shell.removeEventListener("close", settled);
    [...document.querySelectorAll('[data-key="dt-trash"]')].find((node) => node.offsetParent !== null)?.focus({ preventScroll: true });
  };
  shell.addEventListener("close", settled);
}
