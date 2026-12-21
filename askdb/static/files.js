// The file browser and viewer (design §4). Left: a lazy tree of each source, with a category filter
// and a file name search. Right: 500 lines of the file app.state.route names; a cited range
// (`…/{a}-{b}`) is highlighted and scrolled to the middle. Only what the warehouse holds is read.
// The same viewer opens beside an answer as the source panel (`openPanel`, design §6).
import { h, icon, fill, btn, callout, copyText, emptyState, lineBlock, num, openMenu, searchBox, skeleton, toast, when } from "./ui.js";
import { langOf } from "./code.js";
import { segHead } from "./sources.js";

const PAGE = 500;
const UNFILED = "-";  // the filter value for sources without a category
const GLYPHS = { folder: "src", github: "git", site: "globe", files: "archive" };
const LANGS = { sql: "SQL", python: "Python", javascript: "JavaScript", jsx: "JSX", typescript: "TypeScript",
  tsx: "TSX", json: "JSON", html: "HTML", xml: "XML", svg: "SVG", css: "CSS", bash: "Shell",
  powershell: "PowerShell", java: "Java", kotlin: "Kotlin", scala: "Scala", groovy: "Groovy", go: "Go",
  rust: "Rust", c: "C", cpp: "C++", csharp: "C#", ruby: "Ruby", php: "PHP", swift: "Swift",
  objc: "Objective-C", r: "R", lua: "Lua", perl: "Perl", yaml: "YAML", toml: "TOML", ini: "INI",
  properties: "Properties", bat: "Batch", hcl: "HCL", protobuf: "Protobuf", graphql: "GraphQL" };

let app, root, body, grid, side, filterBox, searchField, searchInput, tree, main, splitEl;
let head = null, headFor = "";

let cats = null;       // GET /categories
let filter = "";
let term = "", found = null, timer = null, asked = 0;
let stamp = null;      // the sync the tree and the file were read from
let generation = 0;    // replies from before a reset or a sync are dropped
const open = new Set();   // keys of unfolded folders
const dirs = new Map();   // key -> {data} | {error} | {} while loading
let shown = null;      // {source, path, a, b, start, data, error, block}
let routeKey = "";
let reveal = false;    // scroll the tree to the shown file once its row exists
let kept = null;       // scroll positions while another view is open
let compare = null;    // the 비교 controls of the shown file
let panel = null;      // the #srcpanel element
let held = null;       // what the panel shows: shown's fields, plus the answer's time and the opener
const STALE = "이 답 이후 자료가 바뀌었습니다";
const STALE_NOTE = "줄 번호가 달라졌을 수 있습니다.";
const SP_MIN = 360, SP_MAX = 720;  // the width of the panel, by dragging its left edge
let wrapLines = false;  // 줄바꿈: long lines of the numbered lines wrap instead of scrolling
// What the full-screen sheet covers; menus, dialogs and toasts stay usable above it.
const COVERED = ["rail", "panel", "split", "main", "statusbar"];

export function init(given) {
  app = given;
  root = document.getElementById("v-files");
  filterBox = h("select", { class: "input", "aria-label": "분류", "data-key": "fv-filter",
    onchange: (e) => { filter = e.target.value; paintTree(); } });
  searchField = searchBox({ label: "파일 이름 찾기", placeholder: "파일 이름", key: "fv-search", attrs: { maxlength: "100" },
    oninput: typed });
  searchInput = searchField.input;
  tree = h("div", { class: "fv-tree", "data-scroll": "fv-tree" });
  side = h("aside", { class: "fv-side", "aria-label": "파일 목록" }, filterBox, searchField, tree);
  main = h("section", { class: "fv-main", "aria-label": "파일 내용" });
  grid = h("div", { class: "fv" }, side, main);
  side.hidden = true;  // until there is something to list
  app.pane("sources", side, grid, { view: "files" });  // on the desktop the list is in the sidebar
  body = h("div", { class: "fv-body" });
  root.append(body);
  panel = document.getElementById("srcpanel");
  splitEl = splitterOf();
  const kept = app.pref("srcW");
  if (kept) panelWidth(kept);
  panel.addEventListener("click", (e) => { if (e.target === panel && app.state.mode === "app") closePanel(true); });  // the scrim of a sheet
  addEventListener("resize", reach);
  addEventListener("hashchange", () => closePanel(false));  // another view or conversation
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !held || e.defaultPrevented || e.isComposing) return;
    if (document.getElementById("dlg").open || document.getElementById("drawer").open) return;
    e.preventDefault();
    closePanel(true);
  });
  new MutationObserver(shape).observe(document.documentElement, { attributeFilter: ["data-mode"] });
}

export function reset() {
  generation += 1;
  clearTimeout(timer);
  closePanel(false);
  cats = found = stamp = shown = kept = compare = null;
  filter = term = routeKey = "";
  reveal = false;
  open.clear();
  dirs.clear();
  searchInput.value = "";
  searchInput.dispatchEvent(new Event("input"));  // the clear button of the box
  side.hidden = true;
  fill(tree);
  fill(main);
}

// 고급 기능 표시 moved: the table rows and the empty page say different things.
export function advanced() {
  paintTree();
  if (main.firstChild) paintFile();
}

export function enter() {
  if (!ready()) return;
  loadCats();  // 분류 may have changed in the 자료 view
  paintCompare();
  if (!kept) return;
  const { top, left, treeTop } = kept;
  kept = null;
  tree.scrollTop = treeTop;
  if (!shown?.block) return;
  if (shown.a) place();  // a citation followed again shows its lines again
  else Object.assign(shown.block, { scrollTop: top, scrollLeft: left });
}

export function leave() {
  kept = { top: shown?.block?.scrollTop || 0, left: shown?.block?.scrollLeft || 0, treeTop: tree.scrollTop };
}

const ready = () => !!app.state.project?.warehouse.exists;

// The bar of the 자료 views: the segment, with 파일 current. The page's own heading is for screen readers here:
// the file viewer fills the area.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor && head?.isConnected) return;
  headFor = wanted;
  const next = segHead(app, "files", "fv-seg");
  next.append(h("h1", { class: "sr" }, "파일"));
  if (head?.isConnected) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function paint() {
  paintHead();
  const { project } = app.state;
  side.hidden = !ready();
  if (!project) { fill(body, skeleton()); return; }
  if (!project.warehouse.exists) {
    fill(body, emptyState({ glyph: "doc", title: "동기화하면 파일을 볼 수 있어요",
      actions: btn("자료로 가기", () => app.go("sources"), { kind: "primary" }) }));
    return;
  }
  if (body.firstChild !== grid) fill(body, grid);
  if (stamp !== project.warehouse.synced_at) refresh(project.warehouse.synced_at);
  followRoute();
  paintFilter();
  paintTree();
}

// A sync happened: what is open is read again.
function refresh(wanted) {
  const first = stamp === null;
  stamp = wanted;
  generation += 1;
  dirs.clear();
  loadCats();
  for (const key of open) loadDir(key);
  if (term.length >= 2) search();
  if (!first && shown) loadFile();
}

async function loadCats() {
  const turn = app.state.turn;
  try {
    const data = await app.api(`${app.base()}/categories`);
    if (turn !== app.state.turn) return;
    cats = data;
  } catch {
    return;  // without it the filter stays as it was; the tree works
  }
  paintFilter();
  paintTree();
}

// --- the tree -----------------------------------------------------------------------------------

const keyOf = (source, dir) => JSON.stringify([source, dir]);

function paintFilter() {
  const list = [...(cats?.categories || [])].sort((a, b) => a.path.localeCompare(b.path, "ko"));
  if (filter && filter !== UNFILED && !list.some((c) => c.id === filter)) filter = "";
  if (!list.length) filter = "";
  filterBox.hidden = !list.length;
  const options = [["", "전체"], ...list.map((c) => [c.id, c.path]), [UNFILED, "미분류"]];
  const signature = JSON.stringify(options);
  if (filterBox.dataset.options !== signature) {
    filterBox.dataset.options = signature;
    fill(filterBox, options.map(([value, label]) => h("option", { value }, label)));
  }
  filterBox.value = filter;
}

// The sources the category filter lets through.
function visibleSources() {
  const all = app.state.project?.sources || [];
  if (!filter || !cats) return all;
  if (filter === UNFILED) return all.filter((s) => !cats.sources[s.name]);
  const parents = new Map(cats.categories.map((c) => [c.id, c.parent]));
  const below = (id) => {
    for (const seen = new Set(); id && !seen.has(id); id = parents.get(id)) {
      if (id === filter) return true;
      seen.add(id);
    }
    return false;
  };
  return all.filter((s) => below(cats.sources[s.name]));
}

function paintTree() {
  if (!ready()) return;
  const sources = visibleSources();
  if (term.length >= 2) fill(tree, results(sources));
  else if (term) fill(tree, note("2글자 이상 입력하세요."));
  else if (!sources.length) {
    fill(tree, note(app.state.project.sources.length ? "이 분류에는 자료가 없습니다." : "등록한 자료가 없습니다."));
  } else fill(tree, sources.map((s) => folder(s.name, "", s.name, GLYPHS[s.git ? "github" : s.type] || "src")));
  revealRow();
}

const note = (text) => h("p", { class: "help fv-note" }, text);

// A source (`dir` is "") or one of its folders, with its content when unfolded.
function folder(source, dir, label, glyph) {
  const key = keyOf(source, dir);
  const opened = open.has(key);
  const row = h("button", { type: "button", class: `fv-row${dir ? "" : " fv-source"}`, "aria-expanded": String(opened),
    "data-key": `d ${key}`, onclick: () => toggle(key) },
  icon("chev", "fv-chev"), icon(glyph || (opened ? "folder-open" : "folder")), h("span", { class: "fv-name" }, label));
  return h("div", null, row, opened && h("div", { class: "fv-kids" }, children(source, dir, key)));
}

function children(source, dir, key) {
  const entry = dirs.get(key);
  if (!entry || (!entry.data && !entry.error)) return note("불러오는 중…");
  if (entry.error) return h("p", { class: "error fv-note" }, entry.error.message);
  const { data } = entry;
  const parts = [
    ...data.dirs.map((name) => folder(source, dir ? `${dir}/${name}` : name, name)),
    ...data.files.map((file) => fileRow(file)),
    ...data.tables.map((table) => tableRow(table)),
  ];
  if (data.truncated) parts.push(note("항목이 많아 일부만 보입니다. 파일 이름으로 찾으세요."));
  if (!parts.length) parts.push(note("파일이 없습니다."));
  return parts;
}

const baseName = (path) => path.slice(path.lastIndexOf("/") + 1);

function fileRow({ source, path }, where) {
  const current = shown?.source === source && shown.path === path;
  return h("button", { type: "button", class: "fv-row fv-file", "aria-current": current ? "true" : null,
    "data-key": `f ${keyOf(source, path)}`, title: path,
    onclick: () => app.go("files", app.state.id, { source, path }) },
  icon(langOf(path) ? "code" : "doc"),
  h("span", { class: "fv-name" }, baseName(path), where && h("small", null, where)));
}

// A table of a data file: its text is not here, the SQL view reads it.
function tableRow({ source, name, origin }, where) {
  return h("div", { class: "fv-table" }, icon("table"),
    h("span", { class: "fv-name" }, baseName(origin), h("small", { lang: "en", translate: "no" }, where || name)),
    app.advanced() && btn("SQL에서 열기", () => app.openSql(`SELECT * FROM ${quoted(name)} LIMIT 100`),
      { kind: "quiet small", attrs: { "data-key": `t ${keyOf(source, name)}`, "aria-label": `${name} SQL에서 열기` } }));
}

// "raw.shop__orders" -> "raw"."shop__orders": every part quoted, whatever it holds.
function quoted(name) {
  const dot = name.indexOf(".");
  const parts = dot < 0 ? [name] : [name.slice(0, dot), name.slice(dot + 1)];
  return parts.map((part) => `"${part.replaceAll('"', '""')}"`).join(".");
}

function toggle(key) {
  if (open.has(key)) open.delete(key);
  else {
    open.add(key);
    const entry = dirs.get(key);
    if (!entry || entry.error) loadDir(key);
  }
  paintTree();
}

async function loadDir(key) {
  const [source, dir] = JSON.parse(key);
  const entry = {};
  const turn = app.state.turn, from = generation;
  dirs.set(key, entry);
  try {
    entry.data = await app.api(`${app.base()}/files?source=${encodeURIComponent(source)}&dir=${encodeURIComponent(dir)}`);
  } catch (error) {
    entry.error = error;
  }
  if (turn === app.state.turn && from === generation) paintTree();
}

// Unfolds the folders down to `path` (or the source alone).
function unfold(source, path) {
  const parts = path ? path.split("/").slice(0, -1) : [];
  for (let i = 0; i <= parts.length; i += 1) {
    const key = keyOf(source, parts.slice(0, i).join("/"));
    open.add(key);
    if (!dirs.has(key)) loadDir(key);
  }
}

function revealRow() {
  if (!reveal) return;
  const row = tree.querySelector(".fv-row[aria-current]");
  if (!row || !tree.clientHeight) return;
  reveal = false;
  const top = row.getBoundingClientRect().top - tree.getBoundingClientRect().top;
  if (top < 0 || top + row.offsetHeight > tree.clientHeight) tree.scrollTop += top - tree.clientHeight / 3;
}

// --- search -------------------------------------------------------------------------------------

function typed(value) {
  term = value.trim();
  clearTimeout(timer);
  asked += 1;
  found = null;
  if (term.length >= 2) timer = setTimeout(search, 250);
  tree.scrollTop = 0;
  paintTree();
}

async function search() {
  const turn = app.state.turn, order = ++asked, wanted = term;
  let next;
  try {
    next = { data: await app.api(`${app.base()}/files?q=${encodeURIComponent(wanted)}`) };
  } catch (error) {
    next = { error };
  }
  if (turn !== app.state.turn || order !== asked) return;
  found = next;
  paintTree();
}

function results(sources) {
  if (!found) return note("찾는 중…");
  if (found.error) return h("p", { class: "error fv-note" }, found.error.message);
  const names = new Set(sources.map((s) => s.name));
  const through = (entry) => !filter || names.has(entry.source);
  const files = found.data.files.filter(through), tables = found.data.tables.filter(through);
  const folderOf = (source, path) => `${source}/${path}`.split("/").slice(0, -1).join("/");
  const parts = [
    ...files.map((f) => fileRow(f, folderOf(f.source, f.path))),
    ...tables.map((t) => tableRow(t, `${folderOf(t.source, t.origin)} · ${t.name}`)),
  ];
  if (!parts.length) parts.push(note("찾는 이름이 없습니다."));
  if (found.data.truncated) parts.push(note("결과가 많아 일부만 보입니다. 이름을 더 입력하세요."));
  return parts;
}

// --- the viewer ---------------------------------------------------------------------------------

const pageOf = (line) => Math.floor((line - 1) / PAGE) * PAGE + 1;

// Brings the viewer to what the address names.
function followRoute() {
  const route = app.state.route;
  const key = route?.source ? JSON.stringify([route.source, route.path, route.from, route.to]) : "";
  if (key === routeKey && (shown || !route?.path) && main.firstChild) return;
  routeKey = key;
  const before = shown;
  shown = null;
  kept = null;
  grid.classList.toggle("reading", !!route?.path);
  if (route?.source) unfold(route.source, route.path);
  if (!route?.path) {
    paintFile();
    // Back from a file on a narrow screen: the keyboard returns to its row.
    if (before && app.state.mode === "app") {
      paintTree();
      tree.querySelector(`[data-key="${CSS.escape(`f ${keyOf(before.source, before.path)}`)}"]`)?.focus();
    }
    return;
  }
  const lines = route.from ? [route.from, route.to].map((n) => Math.max(1, n)).sort((x, y) => x - y) : [null, null];
  shown = { source: route.source, path: route.path, a: lines[0], b: lines[1],
    start: lines[0] ? pageOf(lines[0]) : 1, data: null, error: null, block: null };
  reveal = true;
  loadFile();
  if (app.state.mode === "app") main.querySelector("[data-key=fv-back]")?.focus({ preventScroll: true });
}

async function loadFile() {
  const file = shown, turn = app.state.turn, from = generation, start = file.start;
  const stale = () => turn !== app.state.turn || from !== generation || shown !== file || file.start !== start;
  file.error = null;
  if (!file.data) paintFile();  // turning a page keeps the one on screen, and the keyboard on its button
  let data;
  try {
    data = await readText(file.source, file.path, start);
  } catch (error) {
    if (stale()) return;
    Object.assign(file, { error, data: null, block: null });
    paintFile();
    return;
  }
  if (stale()) return;
  if (data.lines > 0 && data.from > data.lines) {  // a range past the end: the file has changed since
    file.start = pageOf(data.lines);
    loadFile();
    return;
  }
  const pressed = main.contains(document.activeElement) && document.activeElement.getAttribute("data-key");
  file.data = data;
  paintFile();
  // The last page greys out the button that led there: the keyboard goes to the text.
  if (pressed && main.querySelector(`[data-key="${CSS.escape(pressed)}"]`)?.disabled) {
    file.block?.focus({ preventScroll: true });
  }
  place();
}

function place() {
  const box = shown?.block;
  if (!box || !box.clientHeight) {
    kept = kept || { top: 0, left: 0, treeTop: tree.scrollTop };  // done by enter()
    return;
  }
  centre(box);
}

// The cited lines land a third of the way down the box, label row first; a range taller than two thirds of the
// box starts at its first line.
function centre(box) {
  const marked = box.querySelectorAll(".lb-no.mark");
  if (!marked.length) return;
  const edge = box.getBoundingClientRect().top - box.scrollTop;
  const top = marked[0].getBoundingClientRect().top - edge;
  const bottom = marked[marked.length - 1].getBoundingClientRect().bottom - edge;
  const label = box.querySelector(".lb-label")?.offsetHeight || 0;
  const start = top - label;
  box.scrollTop = bottom - start > box.clientHeight * 2 / 3 ? start : start - box.clientHeight / 3;
  box.scrollLeft = 0;
}

function turnPage(step) {
  shown.start = Math.max(1, shown.start + step * PAGE);
  loadFile();
}

const sizeText = (bytes) => (bytes < 1024 ? `${num(bytes)} B`
  : bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`);

function langName(path) {
  const lang = langOf(path);
  if (lang) return LANGS[lang] || lang;
  const name = baseName(path), dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toUpperCase() : "";
}

const readText = (source, path, start) => app.api(`${app.base()}/files/text?source=${encodeURIComponent(source)}`
  + `&path=${encodeURIComponent(path)}&from=${start}&count=${PAGE}`);

// --- parts of the viewer, shared with the source panel (`key` keeps their data-keys apart) --------

const titleBlock = (source, path, data, { id = null, lead = "" } = {}) => h("div", { class: "fv-title" },
  h("h2", { id, class: langOf(path) ? "fv-path code" : "fv-path", tabindex: id ? "-1" : null, "data-key": id || null, lang: "en", translate: "no" }, `${source} / ${path}`),
  data && h("span", { class: "fv-meta" },
    [lead, langName(path), `${num(data.lines)}행`, sizeText(data.bytes)].filter(Boolean).join(" · ")));

// The numbered lines with the cited range, or null when there is nothing to show.
function fileBlock(file, data, key) {
  if (!(data.lines > 0 && data.to >= data.from)) return null;
  const box = lineBlock(data.text.split("\n"), { from: data.from, lang: langOf(file.path),
    mark: file.a ? { a: file.a, b: file.b, label: `인용 ${file.a}–${file.b}행` } : null });
  box.setAttribute("role", "region");
  box.setAttribute("aria-label", `${file.path} 내용`);
  box.setAttribute("data-key", `${key}-text`);
  box.classList.toggle("wrap", wrapLines);
  return box;
}

// 줄바꿈: the same switch for the viewer and the panel.
function wrapButton(block, key) {
  const button = btn("줄바꿈", () => {
    wrapLines = !wrapLines;
    button.setAttribute("aria-pressed", String(wrapLines));
    block?.classList.toggle("wrap", wrapLines);
  }, { kind: "small", attrs: { "data-key": `${key}-wrap`, "aria-pressed": String(wrapLines), disabled: !block } });
  return button;
}

function copyButton(data, block, key) {
  const whole = data.from === 1 && data.to >= data.lines;
  return btn("복사", () => copyText(data.text, block,
    whole ? "복사했습니다" : `${num(data.from)}–${num(data.to)}행을 복사했습니다`),
  { kind: "small", glyph: "copy", attrs: { "data-key": `${key}-copy`, disabled: !block,
    title: whole ? null : "지금 보이는 쪽을 복사합니다" } });
}

// 비교 A/B for one file, and the line that says which files are held.
function compareParts(file, key) {
  const buttons = ["a", "b"].map((slot) => btn(`비교 ${slot.toUpperCase()}`, () => remember(file, slot),
    { kind: "small", attrs: { "data-key": `${key}-cmp-${slot}`, "aria-pressed": "false" } }));
  const noted = h("p", { class: "fv-compare", "aria-live": "polite" });
  const paint = () => {
    const kept = [];
    for (const [i, slot] of ["a", "b"].entries()) {
      const chosen = app.state.compare[slot];
      buttons[i].setAttribute("aria-pressed",
        String(chosen?.kind === "file" && chosen.source === file.source && chosen.path === file.path));
      if (chosen?.kind === "file") kept.push([slot.toUpperCase(), `${chosen.source}/${chosen.path}`]);
    }
    noted.hidden = !kept.length;
    fill(noted, kept.map(([slot, name]) => h("span", { class: "chip", title: name }, `비교 ${slot}: ${baseName(name)}`)),
      kept.length > 0 && h("a", { href: app.hashOf("diff") }, "비교 화면으로"));
  };
  return { buttons, note: noted, paint };
}

function remember(file, slot) {
  app.state.compare[slot] = { kind: "file", source: file.source, path: file.path };
  toast(`비교 ${slot.toUpperCase()}에 담았습니다: ${baseName(file.path)}`);
  compare?.paint();
  held?.compare?.paint();
}

function footBlock(data, start, turn, key) {
  const notes = [data.synced_at && `${when(data.synced_at)} 동기화 기준입니다.`, ...data.notes].filter(Boolean);
  return h("div", { class: "fv-foot" },
    h("p", { class: "fv-notes" }, icon("info"), h("span", null, notes.join(" · "))),
    data.lines > PAGE && h("div", { class: "fv-pager" },
      h("span", { class: "num" }, `${num(data.from)}–${num(data.to)}행`),
      btn(`앞 ${PAGE}행`, () => turn(-1),
        { kind: "small", glyph: "left", attrs: { "data-key": `${key}-prev`, disabled: start <= 1 } }),
      btn(`다음 ${PAGE}행`, () => turn(1),
        { kind: "small", glyph: "right", attrs: { "data-key": `${key}-next`, disabled: data.to >= data.lines } })));
}

// --- the 파일 view's file -----------------------------------------------------------------------

function paintFile() {
  compare = null;
  if (!shown) {
    fill(main, emptyState({ glyph: "doc", title: "왼쪽에서 파일을 고르세요",
      text: `읽어 둔 문서와 코드를 줄 번호와 함께 봅니다.${app.advanced() ? " 데이터 파일의 표는 SQL에서 엽니다." : ""}`,
      // shown only while the sidebar is the rail: the list is in the sidebar
      actions: btn("목록 열기", () => app.openSide(), { kind: "only-rail", glyph: "sidebar", attrs: { "data-key": "fv-open-list" } }) }));
    return;
  }
  const { source, path, data, error, start } = shown;
  const back = btn("목록", () => app.go("files"), { kind: "quiet small only-app", glyph: "left",
    attrs: { "data-key": "fv-back" } });
  const title = titleBlock(source, path, data);
  if (error) {
    fill(main, h("div", { class: "fv-head" }, back, title),
      h("div", { class: "fv-pad" }, callout("warn", h("p", { class: "message" }, error.message))));
    return;
  }
  if (!data) {
    fill(main, h("div", { class: "fv-head" }, back, title), h("div", { class: "fv-pad" }, skeleton()));
    return;
  }

  shown.block = fileBlock(shown, data, "fv");
  compare = compareParts(shown, "fv");
  const ask = btn("이 파일로 질문", () => app.askNew(`\`${source}/${path}\` 파일을 설명해 줘`),
    { kind: "small", glyph: "chat", attrs: { "data-key": "fv-ask" } });
  fill(main,
    h("div", { class: "fv-head" }, back, title,
      h("div", { class: "fv-acts" }, copyButton(data, shown.block, "fv"), compare.buttons, wrapButton(shown.block, "fv"), ask), compare.note),
    shown.block || h("div", { class: "fv-pad" }, h("p", { class: "muted" }, "내용이 없습니다.")),
    footBlock(data, start, turnPage, "fv"));
  compare.paint();
}

// Which files 비교 holds, and whether the open one is among them.
const paintCompare = () => compare?.paint();

// --- the source panel (design §5.7) -------------------------------------------------------------------------

// Shows a file at the cited lines. Docked beside the answer from 1360 px, over the text below that, a sheet from
// the right at 600–1023 px, the whole window under 600. `at` is the time of the answer that cites it. Optional,
// from the caller that knows them: `n` (the number of the evidence) and `sentences` (the sentences of the answer
// that cite this: [{text, jump}], `jump()` brings the answer to that sentence).
export function openPanel({ source, path, from = null, to = null, at = null, n = null, sentences = [] }) {
  if (!app.FEATURES.panel) return;
  const inside = held && panel.contains(document.activeElement);
  const opener = inside ? held.opener : document.activeElement;
  const openerKey = inside ? held.openerKey : opener?.getAttribute?.("data-key");
  const lines = from ? [from, to || from].map((x) => Math.max(1, x)).sort((x, y) => x - y) : [null, null];
  held = { source, path, a: lines[0], b: lines[1], at, n, sentences, opener, openerKey,
    start: lines[0] ? pageOf(lines[0]) : 1, data: null, error: null, block: null, compare: null };
  panel.hidden = false;
  paintPanel();
  shape();
  panel.querySelector(".fv-path").focus({ preventScroll: true });
  loadPanel();
}

function closePanel(refocus) {
  if (!held) return;
  const { opener, openerKey } = held;
  held = null;
  panel.hidden = true;
  fill(panel);
  shape();
  if (!refocus) return;
  const back = opener?.isConnected && opener !== document.body ? opener
    : openerKey && document.querySelector(`[data-key="${CSS.escape(openerKey)}"]`);
  if (!back) return;
  back.focus({ preventScroll: true });
  // the opener may have scrolled away (a marker in a long answer): bring it back where the eye is
  back.scrollIntoView({ block: "center", behavior: "instant" });
}

// A modal sheet in app mode; beside the page, which stays usable, in desktop mode.
function shape() {
  const sheet = !!held && app.state.mode === "app";
  panel.setAttribute("role", sheet ? "dialog" : "complementary");
  if (sheet) panel.setAttribute("aria-modal", "true");
  else panel.removeAttribute("aria-modal");
  panel.setAttribute("aria-labelledby", "sp-title");
  for (const id of COVERED) document.getElementById(id)?.toggleAttribute("inert", sheet);
  document.documentElement.toggleAttribute("data-srcpanel", !!held);
  reach();
}

// Over the text, the panel stops above the composer: the send button stays where it is.
let watching = null;
function reach() {
  const composer = held && app.state.mode === "desktop" && innerWidth < 1360
    ? document.querySelector("#v-ask:not([hidden]) .dk-group[data-front] .composer, #v-ask:not([hidden]):not(:has(.dk-group)) .composer") : null;
  if (!composer) {
    panel.style.removeProperty("--sp-bottom");
    watching?.disconnect();
    watching = null;
    return;
  }
  const set = () => panel.style.setProperty("--sp-bottom", `${Math.max(0, Math.round(innerHeight - composer.getBoundingClientRect().top))}px`);
  set();
  if (typeof ResizeObserver !== "function" || watching?.target === composer) return;
  watching?.disconnect();
  watching = new ResizeObserver(set);
  watching.target = composer;
  watching.observe(composer);
}

// The left edge: drag, ←/→ by 16 px, Home/End, double-click for the default. The width is remembered (pref srcW).
export function panelWidth(value) {
  if (value === undefined) return Math.round(panel.getBoundingClientRect().width);
  const width = Math.round(Math.min(SP_MAX, Math.max(SP_MIN, value)));
  document.documentElement.style.setProperty("--sp-w", `${width}px`);
  splitEl.setAttribute("aria-valuenow", String(width));
  return width;
}

function splitterOf() {
  const el = h("div", { class: "sp-split", role: "separator", "aria-orientation": "vertical", "aria-label": "근거 패널 너비",
    tabindex: "0", "aria-valuemin": String(SP_MIN), "aria-valuemax": String(SP_MAX) });
  el.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const from = e.clientX, was = panelWidth();
    const off = new AbortController();
    el.setPointerCapture(e.pointerId);
    document.documentElement.setAttribute("data-resizing", "");
    el.addEventListener("pointermove", (move) => panelWidth(was + from - move.clientX), { signal: off.signal });
    const end = () => {
      off.abort();
      document.documentElement.removeAttribute("data-resizing");
      app.setPref("srcW", panelWidth());
    };
    el.addEventListener("pointerup", end, { signal: off.signal });
    el.addEventListener("pointercancel", end, { signal: off.signal });
    el.addEventListener("lostpointercapture", end, { signal: off.signal });
  });
  el.addEventListener("keydown", (e) => {
    const next = { ArrowLeft: () => panelWidth() + 16, ArrowRight: () => panelWidth() - 16, Home: () => SP_MIN, End: () => SP_MAX }[e.key];
    if (!next) return;
    e.preventDefault();
    app.setPref("srcW", panelWidth(next()));
  });
  el.addEventListener("dblclick", () => {
    document.documentElement.style.removeProperty("--sp-w");
    el.setAttribute("aria-valuenow", String(panelWidth()));
    app.setPref("srcW", null);
  });
  return el;
}

async function loadPanel() {
  const file = held, turn = app.state.turn, start = file.start;
  const stale = () => turn !== app.state.turn || held !== file || file.start !== start;
  let data;
  try {
    data = await readText(file.source, file.path, start);
  } catch (error) {
    if (stale()) return;
    Object.assign(file, { error, data: null, block: null });
    paintPanel();
    return;
  }
  if (stale()) return;
  if (data.lines > 0 && data.from > data.lines) {  // a range past the end: the file has changed since
    file.start = pageOf(data.lines);
    loadPanel();
    return;
  }
  const pressed = panel.contains(document.activeElement) && document.activeElement.getAttribute("data-key");
  Object.assign(file, { data, error: null });
  paintPanel();
  if (pressed && panel.querySelector(`[data-key="${CSS.escape(pressed)}"]`)?.disabled) {
    file.block?.focus({ preventScroll: true });
  }
  if (file.block) centre(file.block);
}

function turnPanel(step) {
  held.start = Math.max(1, held.start + step * PAGE);
  loadPanel();
}

// The whole 파일 view, at the cited lines.
function openFull() {
  const { source, path, a, b } = held;
  closePanel(false);
  app.go("files", app.state.id, { source, path, from: a, to: b });
}

// The sentences of the answer that cite this file: a click brings the answer to that sentence.
function sentencesBlock(list) {
  if (!list?.length) return null;
  return h("div", { class: "sp-sentences" }, h("h3", null, "이 근거를 쓴 문장"),
    list.map((item, i) => h("button", { type: "button", class: "sp-sentence", "data-key": `sp-sentence-${i}`,
      onclick: () => item.jump?.() }, `“${item.text}”`)));
}

function paintPanel() {
  const { source, path, data, error, at, start, n, sentences } = held;
  const close = btn(null, () => closePanel(true),
    { kind: "quiet iconbtn", glyph: "x", attrs: { "aria-label": "닫기", "data-key": "sp-close" } });
  const back = btn("답으로 돌아가기", () => closePanel(true), { kind: "quiet small only-app", glyph: "left",
    attrs: { "data-key": "sp-back" } });
  // Times are local ISO strings of one shape: they compare as text.
  const synced = data?.synced_at || app.state.project?.warehouse.synced_at;
  const later = at && synced && synced > at && h("div", { class: "sp-stale", role: "note" }, icon("warn"),
    h("span", null, h("b", null, `${STALE}.`), " ", STALE_NOTE));
  const full = btn("전체 화면으로", openFull,
    { kind: "small", glyph: "window", attrs: { "data-key": "sp-full" } });
  const panelCompare = () => btn("비교", () => {
    const [a, b] = [app.state.compare.a, app.state.compare.b];
    const here = (x) => x?.kind === "file" && x.source === source && x.path === path;
    if (here(a) || here(b)) toast(`이미 비교 ${here(a) ? "A" : "B"}에 담았습니다: ${baseName(path)}`);
    else remember(held, a ? "b" : "a");
  }, { kind: "small", glyph: "diff", attrs: { "data-key": "sp-cmp", title: "비교 화면에서 볼 파일로 담습니다" } });
  const panelMore = () => btn(null, (e) => openMenu(e.currentTarget, [
    { label: "줄바꿈", key: "sp-wrap", check: true, checked: wrapLines, onSelect: () => {
      wrapLines = !wrapLines;
      held?.block?.classList.toggle("wrap", wrapLines);
    } },
    "sep",
    ...["a", "b"].map((slot) => {
      const chosen = app.state.compare[slot];
      return { label: `비교 ${slot.toUpperCase()}에 담기`, key: `sp-cmp-${slot}`, check: true, onSelect: () => remember(held, slot),
        checked: chosen?.kind === "file" && chosen.source === source && chosen.path === path };
    }),
    app.state.compare.a || app.state.compare.b ? { label: "비교 화면으로", icon: "diff", onSelect: () => app.go("diff") } : null,
  ]), { kind: "quiet iconbtn small", glyph: "more", attrs: { "aria-label": "더 보기", "aria-haspopup": "menu", "data-key": "sp-more" } });
  held.block = data ? fileBlock(held, data, "sp") : null;
  held.compare = data ? compareParts(held, "sp") : null;
  fill(panel, splitEl, back,
    h("div", { class: "fv-head sp-head" },
      h("div", { class: "sp-top" }, titleBlock(source, path, data, { id: "sp-title", lead: n ? `근거 ${n}` : "" }), close),
      h("div", { class: "fv-acts" }, data && [copyButton(data, held.block, "sp"), panelCompare(), full, panelMore()]),
      held.compare?.note, later),
    error ? h("div", { class: "fv-pad" }, callout("warn", h("p", { class: "message" }, error.message)))
      : !data ? h("div", { class: "fv-pad" }, skeleton())
        : held.block || h("div", { class: "fv-pad" }, h("p", { class: "muted" }, "내용이 없습니다.")),
    sentencesBlock(sentences),
    data && footBlock(data, start, turnPanel, "sp"));
  held.compare?.paint();
}
