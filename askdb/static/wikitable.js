// Tables for the wiki editor (design wiki editor 3.5, 3.6): a grid pasted from a spreadsheet becomes a markdown
// table, `표` finds the table around the caret, and the grid dialog edits it as cells. Pure text in, text out:
// cells are data and only ever reach the page as input values and text nodes.
import { h, btn, openDialog } from "./ui.js";

export const MAX_ROWS = 50, MAX_COLS = 12;
const MAX_PASTE = 60000;       // characters read as a grid
const MAX_PASTE_ROWS = 2000;
const MAX_HTML = 2_000_000;  // same clipboard limit as wikimd.js, independent of a note's length
const MAX_SHEET_CELLS = 20_000, MAX_SHEET_COLS = 1000;  // bound rendering and HTML colspan
const MAX_CELL = 200;
const ALIGNS = [["", "기본"], ["left", "왼쪽"], ["center", "가운데"], ["right", "오른쪽"]];

// --- text <-> cells -------------------------------------------------------------------------------

// A cell as one line of a markdown table: no line break, `|` escaped.
export const cellText = (value) => String(value).replace(/\s*\n\s*/g, " ").replaceAll("|", "\\|").trim();

export function format(rows, align = []) {
  const width = Math.max(1, ...rows.map((row) => row.length));
  const line = (cells) => `| ${Array.from({ length: width }, (_, c) => cellText(cells[c] ?? "")).join(" | ")} |`;
  const rule = Array.from({ length: width }, (_, c) => ({ left: ":---", center: ":---:", right: "---:" })[align[c]] || "---");
  return [line(rows[0] || []), `| ${rule.join(" | ")} |`, ...rows.slice(1).map(line)].join("\n");
}

// What a spreadsheet puts on the clipboard: tab between cells, line break between rows, a cell with a tab, a line
// break or a quote inside is wrapped in quotes with the quotes doubled. Null unless it is a grid: at least two
// lines with the same number of cells, at least two cells in each. Only a confirmed HTML
// table can request a single row or column, to check for a matching merged range.
export function parseGrid(text, allowSingleAxis = false) {
  const value = String(text).replace(/\r\n?/g, "\n");
  if (value.length > MAX_PASTE || (!allowSingleAxis && (!value.includes("\t") || !value.includes("\n")))) return null;
  const rows = [];
  let row = [], cell = "", i = 0, quoted = false;
  const endCell = () => { row.push(cell); cell = ""; };
  const endRow = () => { endCell(); rows.push(row); row = []; };
  while (i < value.length) {
    const c = value[i];
    if (quoted) {
      if (c !== '"') cell += c;
      else if (value[i + 1] === '"') { cell += '"'; i++; } else quoted = false;
    } else if (c === '"' && cell === "") quoted = true;
    else if (c === "\t") endCell();
    else if (c === "\n") { endRow(); if (rows.length > MAX_PASTE_ROWS) return null; } else cell += c;
    i++;
  }
  if (quoted) return null;
  if (cell !== "" || row.length) endRow();
  if (!rows.length || rows.length > MAX_PASTE_ROWS || rows.some((r) => r.length !== rows[0].length)) return null;
  if (!allowSingleAxis && (rows.length < 2 || rows[0].length < 2)) return null;
  return rows;
}

// Spreadsheets (and tables of a web page) put a picture of the cells next to their text: the text wins. A copied
// picture or a screenshot has no text, or HTML that is only an <img>, and stays a picture.
export const isSheet = (text, html) => String(text).trim() !== "" && (!!parseGrid(text) || /<table[\s>]/i.test(html || ""));

// Excel's plain text owns every value. Read only table geometry from the accompanying
// clipboard string. Never load markup, URLs or styles. If either grid disagrees use TSV.
export function sheetMerges(html, rows) {
  const height = rows.length, width = rows[0]?.length;
  if (!width || height * width > MAX_PASTE || !html || html.length > MAX_HTML ||
      !/(?:row|col)span\s*=/i.test(html) || rows.some(row => row.length !== width)) return [];
  const used = new Uint8Array(height * width), merges = [];
  // Quoted attribute values may contain '>' or words like "colspan=2". Scan each once.
  const tag = /<(\/?[a-z0-9:!-]+)\b((?:"[^"]*"|'[^']*'|[^"'<>])*)>/iy;
  const attr = /\s+([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>]+)))?/gy;
  let i = 0, row = -1, col = 0, inside = false, done = false;
  while ((i = html.indexOf("<", i)) >= 0) {
    if (html.startsWith("<!--", i)) {
      i = html.indexOf("-->", i + 4);
      if (i < 0) return [];
      i += 3;
      continue;
    }
    // Excel may append a zero-height row for legacy viewers outside a regular HTML comment.
    if (html.startsWith("<![if", i)) {
      if (!/^<!\[if\s+!?supportMisalignedColumns\]>/i.test(html.slice(i, i + 64))) return [];
      const end = html.indexOf("<![endif]>", i + 5);
      if (end < 0) return [];
      i = end + 10;
      continue;
    }
    tag.lastIndex = i;
    const token = tag.exec(html);
    if (!token) return [];
    i = tag.lastIndex;
    const name = token[1].toLowerCase();
    if (/^(?:script|iframe|template)$/.test(name)) return [];
    if (name === "table") {
      if (inside || done) return [];
      inside = true;
    } else if (inside && name === "/table") {
      inside = false;
      done = true;
    } else if (inside && name === "tr") {
      if (++row >= height) return [];
      col = 0;
    } else if (inside && (name === "td" || name === "th")) {
      if (row < 0) return [];
      while (col < width && used[row * width + col]) col++;
      const spans = {}, attrs = token[2].trimEnd();
      attr.lastIndex = 0;
      while (attr.lastIndex < attrs.length) {
        const field = attr.exec(attrs);
        if (!field) return [];
        const key = field[1].toLowerCase();
        if (key !== "colspan" && key !== "rowspan") continue;
        const value = field[2] ?? field[3] ?? field[4];
        if (spans[key] || !/^[1-9]\d{0,4}$/.test(value)) return [];
        spans[key] = Number(value);
      }
      const { rowspan = 1, colspan = 1 } = spans;
      if (row + rowspan > height || col + colspan > width) return [];
      for (let r = row; r < row + rowspan; r++) {
        for (let c = col; c < col + colspan; c++) {
          if (used[r * width + c] || ((r !== row || c !== col) && rows[r][c] !== "")) return [];
          used[r * width + c] = 1;
        }
      }
      if (rowspan > 1 || colspan > 1) merges.push({ row, col, rowspan, colspan });
      col += colspan;
    }
  }
  return done && row + 1 === height && !used.includes(0) ? merges : [];
}

// A covered coordinate maps to null. Unmerged cells have no entry. Clip ranges for previews.
export function sheetSpans(merges, height, width) {
  const spans = new Map();
  if (!Array.isArray(merges) || merges.length > MAX_PASTE || !Number.isSafeInteger(height)
      || !Number.isSafeInteger(width) || height <= 0 || width <= 0 || height * width > MAX_PASTE) return spans;
  for (const m of merges) {
    if (!m || ![m.row, m.col, m.rowspan, m.colspan].every(Number.isSafeInteger)
        || m.row < 0 || m.col < 0 || m.rowspan < 1 || m.colspan < 1) return new Map();
    const rowspan = Math.min(m.rowspan, height - m.row), colspan = Math.min(m.colspan, width - m.col);
    if (rowspan < 1 || colspan < 1 || rowspan * colspan === 1) continue;
    for (let r = m.row; r < m.row + rowspan; r++) {
      for (let c = m.col; c < m.col + colspan; c++) {
        const key = `${r}:${c}`;
        if (spans.has(key)) return new Map();
        spans.set(key, r === m.row && c === m.col ? { rowspan, colspan } : null);
      }
    }
  }
  return spans;
}

export const toMarkdown = (rows) => format(rows.map((r) => r.map((c) => c.trim())), []);

// `표` on an empty spot: 3 columns, a head row and one more.
export const template = () => format([["제목 1", "제목 2", "제목 3"], ["", "", ""]], []);

// --- finding the table around the caret -----------------------------------------------------------

function cellsOf(line) {
  const source = line.trim(), out = [];
  let cell = "", from = source.startsWith("|") ? 1 : 0, closed = false;
  for (let i = from; i < source.length; i++) {
    if (source[i] === "\\" && source[i + 1] === "|") { cell += source.slice(from, i); from = ++i; } else if (source[i] === "\\") i++;
    else if (source[i] === "|") {
      out.push((cell + source.slice(from, i)).trim());
      cell = "";
      from = i + 1;
      closed = i === source.length - 1;
    }
  }
  if (!closed) out.push((cell + source.slice(from)).trim());
  return out;
}

// Where the cells of a table line stand, split exactly as `cellsOf` splits it: `from..to` is the trimmed text of a
// cell, `raw` everything between its two bars (offsets in `line`).
export function spans(line) {
  const source = line.trim(), lead = line.length - line.trimStart().length, raw = [];
  let start = source.startsWith("|") ? 1 : 0, closed = false;
  for (let i = start; i < source.length; i++) {
    if (source[i] === "\\") i++;
    else if (source[i] === "|") {
      raw.push([start, i]);
      start = i + 1;
      closed = i === source.length - 1;
    }
  }
  if (!closed) raw.push([start, source.length]);
  return raw.map(([a, b]) => {
    const inside = source.slice(a, b), words = inside.trim();
    const from = words ? a + inside.indexOf(words) : a + Math.min(1, b - a);
    return { from: lead + from, to: lead + from + words.length, raw: [lead + a, lead + b] };
  });
}

function alignsOf(lines, i) {
  const head = lines[i], rule = lines[i + 1];
  if (rule === undefined || !rule.includes("|") || !head.includes("|") || !/^[ \t|:-]+$/.test(rule)) return null;
  const marks = cellsOf(rule);
  if (!marks.every((m) => /^:?-+:?$/.test(m)) || marks.length !== cellsOf(head).length) return null;
  return marks.map((m) => (m.endsWith(":") ? (m.startsWith(":") ? "center" : "right") : m.startsWith(":") ? "left" : ""));
}

// {from, to, rows, align, big} for the table holding offset `caret`, or null. `to` is the end of its last line.
export function find(value, caret) {
  const lines = value.split("\n");
  const starts = [];
  let at = 0;
  for (const line of lines) { starts.push(at); at += line.length + 1; }
  let row = starts.findLastIndex((start) => start <= caret);
  if (row < 0 || !lines[row].includes("|")) return null;
  let top = row, bottom = row;
  while (top > 0 && lines[top - 1].includes("|") && lines[top - 1].trim()) top--;
  while (bottom < lines.length - 1 && lines[bottom + 1].includes("|") && lines[bottom + 1].trim()) bottom++;
  for (let i = Math.min(row, bottom - 1); i >= top; i--) {
    const align = alignsOf(lines, i);
    if (!align) continue;
    const found = [lines[i], ...lines.slice(i + 2, bottom + 1)].map((line) => {
      const cells = cellsOf(line).map((c) => c.replaceAll("\\|", "|"));
      // cells beyond the head's columns are kept (empty ones at the end are only spare bars)
      let size = cells.length;
      while (size > align.length && !cells[size - 1]) size -= 1;
      return Array.from({ length: Math.max(size, align.length) }, (_, c) => cells[c] ?? "");
    });
    return { from: starts[i], to: starts[bottom] + lines[bottom].length, rows: found, align,
      big: found.length > MAX_ROWS || found.some((cells) => cells.length > MAX_COLS) || align.length > MAX_COLS };
  }
  return null;
}

// The cell {r, c} of the grid that offset `caret` is in (`found` is what `find` gave): a line of the head is row 0, the
// rule line counts as the first row after it, and a caret before the first bar is in the first column.
export function cellAt(value, found, caret) {
  const lines = value.slice(found.from, found.to).split("\n");
  let start = found.from, n = 0;
  while (n < lines.length - 1 && caret > start + lines[n].length) { start += lines[n].length + 1; n += 1; }
  const line = lines[n], upto = line.slice(0, Math.max(0, Math.min(caret - start, line.length)));
  let bars = 0;
  for (let i = 0; i < upto.length; i++) {
    if (upto[i] === "\\") i++;
    else if (upto[i] === "|") bars++;
  }
  const lead = line.trimStart().startsWith("|") ? 1 : 0;
  const r = n === 0 ? 0 : Math.min(Math.max(n - 1, 1), found.rows.length - 1);
  return { r: Math.max(0, r), c: Math.max(0, Math.min(bars - lead, found.align.length - 1)) };
}

// --- rows and columns in place ----------------------------------------------------------------------
// Only the bars move: every cell's own bytes stay, also cells a ragged row has beyond the head's columns.

function splitRow(line) {
  const source = line.trim(), raw = spans(line).map((s) => line.slice(...s.raw));
  const last = spans(line).at(-1);
  return { lead: line.slice(0, line.length - line.trimStart().length), raw,
    left: source.startsWith("|"), right: source.length > 1 && !!last && last.raw[1] < line.trimEnd().length };
}

function joinRow({ lead, raw, left, right }) {
  const l = left || raw.length < 2 || !raw[0].trim(), r = right || raw.length < 2 || !raw.at(-1).trim();
  return `${lead}${l ? "|" : ""}${raw.join("|")}${r ? "|" : ""}`;
}

// `kind`: rowAbove rowBelow rowDelete rowUp rowDown colLeft colRight colDelete colMoveLeft colMoveRight
// left center right (the column's alignment). The table around `caret`, or null when there is none or the change
// cannot be: {from, to, text, caret, row, col} — `text` replaces from..to, the caret stands in the cell (row, col).
export function change(value, caret, kind) {
  const found = find(value, caret);
  if (!found) return null;
  const lines = value.slice(found.from, found.to).split("\n").map(splitRow);
  const rule = lines.splice(1, 1)[0];
  let { r, c } = cellAt(value, found, caret);
  const cols = found.align.length, fill = (row, n) => { while (row.raw.length < n) row.raw.push("  "); };
  const blank = () => ({ ...lines[r], raw: Array.from({ length: cols }, () => "  "), left: true, right: true });
  const swapRows = (to) => {
    if (to < 0 || to >= lines.length) return false;
    [lines[r], lines[to]] = [lines[to], lines[r]];
    r = to;
    return true;
  };
  const swapCols = (to) => {
    if (to < 0 || to >= cols) return false;
    for (const row of [...lines, rule]) {
      if (row.raw.length <= Math.min(c, to)) continue;
      fill(row, Math.max(c, to) + 1);
      [row.raw[c], row.raw[to]] = [row.raw[to], row.raw[c]];
    }
    c = to;
    return true;
  };
  const addCol = (at) => {
    for (const row of lines) if (row.raw.length >= at) row.raw.splice(at, 0, "  ");
    rule.raw.splice(at, 0, " --- ");
    c = at;
    return true;
  };
  const work = {
    rowAbove: () => { lines.splice(r, 0, blank()); return true; },
    rowBelow: () => { lines.splice(r + 1, 0, blank()); r += 1; return true; },
    rowDelete: () => {
      if (lines.length < 2) return false;
      lines.splice(r, 1);
      r = Math.min(r, lines.length - 1);
      return true;
    },
    rowUp: () => swapRows(r - 1),
    rowDown: () => swapRows(r + 1),
    colLeft: () => addCol(c),
    colRight: () => addCol(c + 1),
    colDelete: () => {
      if (cols < 2) return false;
      for (const row of [...lines, rule]) row.raw.splice(c, 1);
      for (const row of lines) if (!row.raw.length) row.raw.push("  ");
      c = Math.min(c, cols - 2);
      return true;
    },
    colMoveLeft: () => swapCols(c - 1),
    colMoveRight: () => swapCols(c + 1),
  };
  for (const [name, mark] of [["left", ":---"], ["center", ":---:"], ["right", "---:"]]) {
    work[name] = () => { rule.raw[c] = ` ${found.align[c] === name ? "---" : mark} `; return true; };
  }
  if (!work[kind]?.()) return null;
  const out = [lines[0], rule, ...lines.slice(1)].map(joinRow);
  const text = out.join("\n");
  const at = r === 0 ? 0 : r + 1;
  const cell = spans(out[at])[c];
  const start = out.slice(0, at).reduce((n, line) => n + line.length + 1, 0);
  return { from: found.from, to: found.to, text, row: r, col: c,
    caret: found.from + start + (cell ? cell.to : out[at].length) };
}

// --- the grid dialog ------------------------------------------------------------------------------

export function tooBig() {
  const close = btn("닫기", () => dialog.close());
  const dialog = openDialog({
    title: "표 편집",
    body: h("p", null, `표가 커서 여기서 고칠 수 없습니다 (${MAX_ROWS}행 ${MAX_COLS}열까지). 글로 고치세요.`),
    footer: close,
  });
}

// config: {rows, align, onApply({rows, align})}. `적용` is one change for the editor's history.
// Where a plain arrow goes from the cell at `row`, `col`: {row, col, caret}, {leave: "up" | "down", caret} past an
// edge of the table, or null when the key is the text's own. `start`..`end` is the selection in `length` characters;
// `top`, `bottom`: the caret is on the first, the last line as drawn.
export function arrowStep(key, { row, col, rows, cols, start, end, length, top = true, bottom = true }) {
  const back = key === "ArrowUp" || key === "ArrowLeft", caret = back ? "end" : "start";
  let next;
  if (key === "ArrowUp" || key === "ArrowDown") {
    if (!(back ? top : bottom)) return null;
    next = (row + (back ? -1 : 1)) * cols + col;
  } else if (key === "ArrowLeft" || key === "ArrowRight") {
    if (start !== end || start !== (back ? 0 : length)) return null;
    next = row * cols + col + (back ? -1 : 1);
  } else return null;
  if (next < 0 || next >= rows * cols) return { leave: back ? "up" : "down", caret };
  return { row: Math.floor(next / cols), col: next % cols, caret };
}

export function openTableDialog({ rows: given, align: aligned, at: start = { r: 0, c: 0 }, onApply }) {
  // a row longer than the head widens the grid: every cell is shown, and `적용` writes every one
  const width = Math.max(aligned.length, ...given.map((row) => row.length));
  const rows = given.map((row) => Array.from({ length: width }, (_, c) => row[c] ?? ""));
  const align = Array.from({ length: width }, (_, c) => aligned[c] ?? "");
  let at = { r: Math.min(start.r, Math.max(0, given.length - 1)), c: Math.min(start.c, Math.max(0, width - 1)) };
  const holder = h("div", { class: "wk-gridwrap", role: "region", "aria-label": "표 칸", tabindex: "-1" });
  const tools = {};
  const cols = () => align.length;

  const focusCell = (r, c) => holder.querySelector(`input[data-r="${r}"][data-c="${c}"]`)?.focus();

  function paint(focus) {
    const head = h("tr", null, h("th", { scope: "col", class: "wk-gh" }, h("span", { class: "sr" }, "정렬")),
      align.map((value, c) => h("th", { scope: "col" }, h("select", { "aria-label": `${c + 1}열 정렬`, "data-key": `wg-align ${c}`,
        onchange: (e) => { align[c] = e.currentTarget.value; } },
      ALIGNS.map(([v, word]) => h("option", { value: v, selected: v === value }, word))))));
    const body = rows.map((row, r) => h("tr", null,
      h("th", { scope: "row", class: "wk-gh" }, r === 0 ? "머리글" : String(r + 1)),
      row.map((value, c) => h("td", null, h("input", { type: "text", class: r === 0 ? "wk-gh-in" : null, value, maxlength: String(MAX_CELL),
        autocomplete: "off", "aria-label": `${r + 1}행 ${c + 1}열`, "data-r": String(r), "data-c": String(c),
        "data-key": `wg ${r} ${c}`,
        onfocus: () => { at = { r, c }; paintTools(); },
        oninput: (e) => { rows[r][c] = e.currentTarget.value; },
        onkeydown: (e) => onKey(e, r, c),
        onpaste: (e) => onPaste(e, r, c) })))));
    holder.replaceChildren(h("table", { class: "wk-grid" }, h("thead", null, head), h("tbody", null, body)));
    paintTools();
    if (focus) focusCell(focus.r, focus.c);
  }

  function paintTools() {
    tools.addRow.disabled = rows.length >= MAX_ROWS;
    tools.delRow.disabled = rows.length <= 1;
    tools.addCol.disabled = cols() >= MAX_COLS;
    tools.delCol.disabled = cols() <= 1;
    tools.up.disabled = at.r <= 0;
    tools.down.disabled = at.r >= rows.length - 1;
  }

  const blankRow = () => Array.from({ length: cols() }, () => "");
  const act = (work) => () => { work(); paint(at); };
  const actions = [
    ["addRow", "행 추가", act(() => { rows.splice(at.r + 1, 0, blankRow()); at = { r: at.r + 1, c: at.c }; })],
    ["delRow", "행 삭제", act(() => { rows.splice(at.r, 1); at = { r: Math.min(at.r, rows.length - 1), c: at.c }; })],
    ["addCol", "열 추가", act(() => { rows.forEach((row) => row.splice(at.c + 1, 0, "")); align.splice(at.c + 1, 0, ""); at = { r: at.r, c: at.c + 1 }; })],
    ["delCol", "열 삭제", act(() => { rows.forEach((row) => row.splice(at.c, 1)); align.splice(at.c, 1); at = { r: at.r, c: Math.min(at.c, cols() - 1) }; })],
    ["up", "위로", act(() => { [rows[at.r - 1], rows[at.r]] = [rows[at.r], rows[at.r - 1]]; at = { r: at.r - 1, c: at.c }; })],
    ["down", "아래로", act(() => { [rows[at.r + 1], rows[at.r]] = [rows[at.r], rows[at.r + 1]]; at = { r: at.r + 1, c: at.c }; })],
  ];
  const bar = h("div", { class: "wk-gridtools", role: "group", "aria-label": "표 고치기" }, actions.map(([name, label, run]) => {
    tools[name] = btn(label, run, { kind: "small", attrs: { "data-key": `wg-${name}` } });
    return tools[name];
  }));

  function onKey(e, r, c) {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;
    const box = e.target;
    const step = arrowStep(e.key, { row: r, col: c, rows: rows.length, cols: cols(), start: box.selectionStart,
      end: box.selectionEnd, length: box.value.length });
    if (step && !step.leave) {   // past an edge the key stays the field's own
      e.preventDefault();
      focusCell(step.row, step.col);
      const to = holder.querySelector(`input[data-r="${step.row}"][data-c="${step.col}"]`);
      const at = step.caret === "start" ? 0 : to.value.length;
      to.setSelectionRange(at, at);
    }
    if (e.key !== "Enter") return;
    e.preventDefault();
    if (r + 1 < rows.length) focusCell(r + 1, c);
    else if (rows.length < MAX_ROWS) { rows.push(blankRow()); at = { r: r + 1, c }; paint(at); }
  }

  // A grid from a spreadsheet fills from this cell on, as far as the table may grow.
  function onPaste(e, r, c) {
    const text = e.clipboardData?.getData("text/plain") ?? "";
    if (!text.includes("\t") && !text.includes("\n")) return;
    const cells = parseGrid(text.endsWith("\n") ? text : `${text}\n`)
      || text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n").map((line) => line.split("\t"));
    e.preventDefault();
    cells.forEach((line, dr) => line.forEach((value, dc) => {
      const row = r + dr, col = c + dc;
      if (row >= MAX_ROWS || col >= MAX_COLS) return;
      while (rows.length <= row) rows.push(blankRow());
      while (cols() <= col) { rows.forEach((x) => x.push("")); align.push(""); }
      rows[row][col] = String(value).replace(/\s*\n\s*/g, " ").slice(0, MAX_CELL);
    }));
    at = { r, c };
    paint(at);
  }

  const apply = h("button", { type: "submit", class: "btn primary", "data-key": "wg-ok" }, "적용");
  const dialog = openDialog({
    title: "표 편집",
    wide: true,
    body: [h("p", { class: "help" }, `${MAX_ROWS}행 ${MAX_COLS}열까지 여기서 고칩니다. 첫 줄은 머리글입니다. Tab과 화살표로 칸을 옮기고 Enter로 아래 칸으로 갑니다.`),
      bar, holder],
    footer: [btn("취소", () => dialog.close()), apply],
    onSubmit: () => {
      dialog.close();
      onApply({ rows: rows.map((row) => row.map((v) => v.trim())), align: [...align] });
    },
  });
  paint(at);
  return dialog;
}

// Markdown pipe tables have no spans. A literal fence keeps these rows editable and inert in
// both Markdown and MDX. The first line stores height x width and 1-based row:col:height:width.
// Every data line starts with a bar, so even pasted backticks cannot close the fence.
export function mergedSheet(rows, html) {
  if (!rows.length || rows.length * rows[0].length > MAX_SHEET_CELLS || rows[0].length > MAX_SHEET_COLS) return null;
  const merges = sheetMerges(html, rows);
  if (!merges.length) return null;
  const ranges = merges.map((m) => [m.row + 1, m.col + 1, m.rowspan, m.colspan].join(":"));
  const escaped = rows.map((row) => row.map((value) => value.replaceAll("\\", "\\\\").replaceAll("\n", "\\n").replaceAll("\t", "\\t")));
  return ["```askdb-sheet", rows.length + "x" + rows[0].length + " " + ranges.join(" "), format(escaped), "```"].join("\n");
}

// Recheck hand edits before allocating spans. Never hide a nonempty cell. Bad geometry shows
// the whole unmerged grid; a broken table falls back to the original literal code block.
export function readMergedSheet(code) {
  if (code.length > 500_000) return null;
  const [meta, ...lines] = code.split("\n");
  if (lines.length < 2 || lines.length > MAX_PASTE_ROWS + 1 || !lines.every((line) => /^\s*\|.*\|\s*$/.test(line))) return null;
  // Bound the number of split fields before allocating their individual offsets.
  if ((code.match(/\|/g) || []).length > MAX_PASTE + MAX_SHEET_CELLS + MAX_PASTE_ROWS + MAX_SHEET_COLS + 1) return null;
  const rows = lines.map((line) => spans(line).map(({ from, to }) =>
    line.slice(from, to).replace(/\\([\\|nt])/g, (_, ch) => ch === "n" ? "\n" : ch === "t" ? "\t" : ch)));
  const [rule] = rows.splice(1, 1);
  const height = rows.length, width = rule.length;
  if (!width || width > MAX_SHEET_COLS || height * width > MAX_SHEET_CELLS || !rule.every((text) => /^:?-+:?$/.test(text))
      || rows.some((row) => row.length !== width)) return null;
  const [shape, ...ranges] = meta.split(" ");
  const plain = { rows, spans: new Map() };
  if (shape !== height + "x" + width || !ranges.length || ranges.length > height * width / 2) return plain;
  const merges = [];
  for (const range of ranges) {
    if (!/^[1-9]\d{0,4}(:[1-9]\d{0,4}){3}$/.test(range)) return plain;
    const [r, c, rowspan, colspan] = range.split(":").map(Number);
    const row = r - 1, col = c - 1;
    if (row + rowspan > height || col + colspan > width || rowspan * colspan < 2) return plain;
    merges.push({ row, col, rowspan, colspan });
  }
  const spansByCell = sheetSpans(merges, height, width);
  if (rows.some((row, r) => row.some((text, c) => text && spansByCell.get(r + ":" + c) === null))) return plain;
  return { rows, spans: spansByCell };
}
