// SQL: browse what the warehouse holds and read it with one SELECT.
import { h, icon, fill, btn, busy, callout, codeBlock, dataTable, emptyState, num, openDialog, skeleton,
  tableButtons, viewhead } from "./ui.js";

const GROUPS = { model: "분석용", raw: "원본", docs: "문서", agents: "안내" };
const PLACEHOLDER = "SELECT * FROM agents.root ORDER BY ord";

let app, root, body, grid, editor, run, output, side, stamp = null, tables = null, tablesError = null;
let result = null, term = "", sheet = null, scrolled = 0;
let head = null, headFor = "";
const openGroups = new Set(["model"]), openTables = new Set(), columns = new Map();

export function init(given) {
  app = given;
  root = document.getElementById("v-sql");
  editor = h("textarea", { id: "sql", rows: "8", maxlength: "20000", "aria-label": "SQL", spellcheck: "false",
    autocapitalize: "off", autocomplete: "off", lang: "en", translate: "no", placeholder: PLACEHOLDER,
    onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); execute(); } } });
  run = btn("실행", execute, { kind: "primary", attrs: { "data-key": "run" } });
  const browse = btn("테이블 보기", openSheet, { glyph: "table", attrs: { "data-key": "browse" } });
  const hint = h("span", { class: "small muted" }, "⌘/Ctrl + Enter");
  output = h("div", { class: "sqlresult", "aria-live": "polite" });
  side = browserParts();
  grid = h("div", { class: "sqlgrid" },
    h("aside", { class: "card schema", "aria-label": "테이블" }, h("h2", null, "테이블"), side.search, side.tree),
    h("div", { class: "sqlmain" }, h("p", { class: "help" }, "읽기 전용입니다. SELECT 문 하나를 실행합니다."), editor,
      h("div", { class: "row" }, browse, hint), output));
  body = h("div", { class: "view" });
  root.append(body);
  const phone = new MutationObserver(arrange);
  phone.observe(document.documentElement, { attributeFilter: ["data-mode"] });
  function arrange() {
    const app_ = document.documentElement.getAttribute("data-mode") === "app";
    browse.hidden = !app_;
    hint.hidden = app_;
    browse.classList.toggle("grow", app_);
    editor.rows = app_ ? 6 : 8;
    if (!app_) sheet?.close();
  }
  arrange();
}

export function reset() {
  stamp = tables = tablesError = result = null;
  term = "";
  openGroups.clear();
  openGroups.add("model");
  openTables.clear();
  columns.clear();
  editor.value = "";
  side.search.querySelector("input").value = "";
  fill(output);
}

export function load(text) { editor.value = text; }
export function leave() { scrolled = output.scrollTop; }
export function enter() { output.scrollTop = scrolled; }

// The header differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = viewhead({ title: "SQL", actions: [run] });
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function paint() {
  const { project } = app.state;
  paintHead();
  run.hidden = !project?.warehouse.exists;
  if (!project) { fill(body, skeleton()); return; }
  if (!project.warehouse.exists) {
    fill(body, emptyState({ glyph: "table", title: "동기화하면 데이터를 볼 수 있어요",
      actions: btn("자료로 가기", () => app.go("sources"), { kind: "primary" }) }));
    return;
  }
  if (body.firstChild !== grid) fill(body, grid);
  if (stamp !== project.warehouse.synced_at) loadTables(project.warehouse.synced_at);
  else paintTree(side.tree);
}

// --- running ------------------------------------------------------------------------------------

async function execute() {
  const sql = editor.value.trim() || PLACEHOLDER;
  if (run.disabled || !app.state.project?.warehouse.exists) return;
  const turn = app.state.turn;
  await busy(run, async () => {
    const started = performance.now();
    let found;
    try {
      found = { ...await app.query(sql), seconds: (performance.now() - started) / 1000 };
    } catch (error) {
      found = { error };
    }
    if (turn !== app.state.turn) return;
    result = found;
    paintResult();
  });
}

function paintResult() {
  if (!result) { fill(output); return; }
  if (result.error) {
    fill(output, callout("crit", codeBlock(result.error.message, { cls: "pre" }), { head: "SQL을 실행하지 못했습니다" }));
    return;
  }
  const count = result.truncated ? `${num(result.rows.length)}행까지만 표시합니다` : `${num(result.rows.length)}행`;
  fill(output,
    result.rows.length ? dataTable(result, { key: "sql-table", label: "SQL 결과", footer: false })
      : h("div", { class: "card pad muted" }, "결과가 없습니다 (0행)"),
    h("div", { class: "row" }, h("span", { class: "small muted num grow" }, `${count} · ${result.seconds.toFixed(2)}초`),
      result.rows.length > 0 && tableButtons(result, "askdb-query", "sql")));
}

// --- the table browser --------------------------------------------------------------------------

function browserParts() {
  const tree = h("div", { class: "tree", "data-scroll": "tree" });
  const input = h("input", { type: "text", "aria-label": "테이블·컬럼 찾기", placeholder: "테이블·컬럼 찾기", autocomplete: "off",
    spellcheck: "false", value: term, oninput: (e) => { term = e.target.value; paintTree(tree); } });
  return { tree, search: h("div", { class: "searchbox" }, icon("search"), input) };
}

function openSheet() {
  const parts = browserParts();
  const dialog = openDialog({ title: "테이블", body: [parts.search, parts.tree], onClose: () => { sheet = null; } });
  sheet = { tree: parts.tree, close: dialog.close };
  paintTree(parts.tree);
}

const repaintTrees = () => { paintTree(side.tree); if (sheet) paintTree(sheet.tree); };

async function loadTables(wanted) {
  stamp = wanted;
  const turn = app.state.turn;
  columns.clear();
  if (!tables) fill(side.tree, skeleton());
  try {
    const found = await app.query("SELECT table_schema, table_name FROM information_schema.tables ORDER BY 1, 2");
    if (turn !== app.state.turn) return;
    tables = found;
    tablesError = null;
  } catch (error) {
    if (turn !== app.state.turn) return;
    tables = null;
    tablesError = error;
    stamp = null;
    fill(side.tree, callout("crit", h("p", { class: "message" }, tablesError.message), { head: "테이블 목록을 불러오지 못했습니다" }));
    return;
  }
  repaintTrees();
  for (const name of openTables) loadColumns(name);
}

const literal = (text) => `'${text.replaceAll("'", "''")}'`;

async function loadColumns(name) {
  const [schema, table] = [name.slice(0, name.indexOf(".")), name.slice(name.indexOf(".") + 1)];
  const turn = app.state.turn;
  try {
    let found = await app.query(`SELECT column_name, data_type, description FROM agents.columns WHERE table_name = ${literal(name)} ORDER BY rowid`);
    if (!found.rows.length) {
      found = await app.query("SELECT column_name, data_type FROM information_schema.columns "
        + `WHERE table_schema = ${literal(schema)} AND table_name = ${literal(table)} ORDER BY ordinal_position`);
    }
    if (turn !== app.state.turn) return;
    columns.set(name, found.rows);
  } catch (error) {
    if (turn !== app.state.turn) return;
    columns.set(name, { error });
  }
  repaintTrees();
}

function typeWord(type) {
  if (/^(U?(TINY|SMALL|BIG|HUGE)INT|U?INTEGER|DECIMAL|DOUBLE|FLOAT|REAL)/.test(type)) return "숫자";
  if (type === "VARCHAR") return "글자";
  if (/^(DATE|TIMESTAMP)/.test(type)) return "날짜";
  if (type === "BOOLEAN") return "참/거짓";
  return type.toLowerCase();
}

// Quoted only when the name is not a plain identifier.
const identifier = (part) => (/^[\p{L}_][\p{L}\p{N}_]*$/u.test(part) ? part : `"${part.replaceAll('"', '""')}"`);

function preview(schema, table) {
  editor.value = `SELECT * FROM ${identifier(schema)}.${identifier(table)} LIMIT 100`;
  sheet?.close();
  execute();
}

function paintTree(tree) {
  if (!tables) return;
  const meta = new Map(app.state.meta.tables.map((t) => [t.table_name, t]));
  const needle = term.trim().toLowerCase();
  const groups = new Map(Object.keys(GROUPS).map((g) => [g, []]));
  for (const [schema, table] of tables.rows) {
    const name = `${schema}.${table}`;
    const info = meta.get(name);
    const friendly = info?.description || table.split("__").pop();
    const known = columns.get(name);
    const haystack = [friendly, name, ...(Array.isArray(known) ? known.map((c) => c[0]) : [])].join(" ").toLowerCase();
    if (needle && !haystack.includes(needle)) continue;
    if (!groups.has(schema)) groups.set(schema, []);
    groups.get(schema).push({ schema, table, name, info, friendly });
  }
  const parts = [];
  for (const [schema, found] of groups) {
    if (!found.length) continue;
    const opened = needle !== "" || openGroups.has(schema);
    parts.push(h("button", { type: "button", class: "group-head", "aria-expanded": String(opened), "data-key": `g-${schema}`,
      onclick: () => { if (openGroups.has(schema)) openGroups.delete(schema); else openGroups.add(schema); repaintTrees(); } },
    icon("chev"), `${GROUPS[schema] || schema}${GROUPS[schema] ? ` (${schema})` : ""} ${found.length}`));
    if (opened) parts.push(...found.map(tableRow));
  }
  if (tables.truncated) parts.push(h("p", { class: "help" }, "테이블이 많아 일부만 보입니다."));
  if (!parts.length) parts.push(h("p", { class: "help" }, needle ? "찾는 이름이 없습니다." : "테이블이 없습니다."));
  fill(tree, parts);
}

function tableRow({ schema, table, name, info, friendly }) {
  const opened = openTables.has(name);
  const row = h("button", { type: "button", class: "trow", "aria-expanded": String(opened), "data-key": `t-${name}`,
    onclick: () => {
      if (openTables.has(name)) openTables.delete(name);
      else { openTables.add(name); if (!columns.has(name)) loadColumns(name); }
      repaintTrees();
    } },
  icon("chev"), h("span", { class: "tname" }, friendly, h("small", { lang: "en", translate: "no" }, table)),
  info && info.row_count !== null && h("span", { class: "rows" }, `${num(info.row_count)}행`));
  if (!opened) return row;
  const known = columns.get(name);
  return [row, h("div", { class: "detail" },
    info?.description && h("p", null, info.description),
    info?.grain && h("p", { class: "muted" }, `한 줄 = ${info.grain}`),
    btn("미리 보기", () => preview(schema, table), { kind: "small", attrs: { "data-key": `p-${name}` } }),
    !known ? h("p", { class: "muted" }, "컬럼을 읽는 중…") : known.error ? h("p", { class: "error" }, known.error.message)
      : known.map(([column, type, description]) => h("div", { class: "col" },
        h("span", { class: "mono", lang: "en", translate: "no" }, column), h("span", { class: "chip" }, typeWord(type)),
        description && h("span", { class: "desc" }, description))))];
}
