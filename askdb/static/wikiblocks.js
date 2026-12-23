// The block view of the wiki (design wiki blocks 4, 5): the page as it reads; a block or a table cell that is picked
// becomes the visual editor with one underlying source window (wikiedit.js). Here is the
// drawing, the picking, the keys and the table cells. The page text is data: it is drawn by the caller's `render` as
// text nodes; every change of it goes through the editor's history.
import { h, btn, toast } from "./ui.js";
import * as tables from "./wikitable.js";
import { linesBefore, offsetOfLine, lineEnd } from "./wikiedit.js";
import { turnInto, reorder } from "./wikimd.js";

const HELP = "본문이나 표의 칸을 눌러 바로 고칩니다. 글자를 선택하면 서식을 바꿀 수 있습니다. Esc를 누르면 문단에서 나옵니다.";
const INERT = ".wk-link, .wk-tag, .md-link, a";
const PROBE = 12;   // fallback for blocks that can only be edited as source
let seq = 0;

const lineOf = (node) => Number(node.getAttribute("data-line"));
const endOf = (node) => Number(node.getAttribute("data-end"));
const count = (v) => linesBefore(v, v.length);
const isTable = (node) => node.classList.contains("tablecard");
const opaque = (node) => node.classList.contains("wk-mdx-opaque");
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");

function labelOf(node) {
  if (opaque(node)) return "MDX 코드 편집";
  if (/^H[1-6]$/.test(node.tagName)) return "제목 편집";
  if (node.tagName === "UL" || node.tagName === "OL") return "목록 편집";
  if (node.tagName === "BLOCKQUOTE") return "인용 편집";
  if (node.classList.contains("wk-callout")) return "콜아웃 편집";
  if (node.classList.contains("codebox")) return "코드 편집";
  if (node.classList.contains("wk-html")) return "HTML 문서 줄 편집";
  if (node.tagName === "HR") return "구분선 편집";
  return "문단 편집";
}

// The typed source of a cell as it may stand between two bars: a line break becomes a space and a bar that is not
// escaped yet gets its backslash. A backslash escapes the one character after it, as the row is split
// (wikitable.cellsOf, markdown.cells): `a\|b` and `C:\\` stay as typed, and `C:\\|x` becomes `C:\\\|x`, not a new column.
export function cellSource(typed) {
  const text = String(typed).replace(/\s*\n\s*/g, " ").trim();
  let out = "";
  for (let i = 0; i < text.length; i++) {
    if (text[i] === "\\") { out += text.slice(i, i + 2); i++; } else out += text[i] === "|" ? "\\|" : text[i];
  }
  return out;
}

const broken = (value) => value.includes("\n") || cellSource(value) !== value.trim();   // a cell text that would break its row

// What a changed cell puts between its two bars at `at..end` of `text`; a row without outer bars keeps its columns
// when a cell is emptied.
function cellInner(text, at, end, typed) {
  const words = cellSource(typed);
  const open = !words && text[at - 1] !== "|" ? "|" : "", close = !words && text[end] !== "|" ? "|" : "";
  return { words, lead: open.length + 1, ins: `${open} ${words} ${close}` };
}

// `ed`: the editor (createEditor). `render(text)`: the page drawn from the whole text. `onTask(line)`: ticks a box.
export function createBlocks({ ed, render, onTask }) {
  const help = h("p", { class: "sr", id: `wk-stage-help-${++seq}` }, HELP);
  const add = btn("블록 추가", () => ed.core.later(addAtEnd), { kind: "quiet wk-block-add", glyph: "plus",
    attrs: { "data-key": "wk-block-add" } });
  const el = h("div", { class: "wk-stage wk-prose", role: "region", "aria-label": "문서 편집", "aria-describedby": help.id,
    tabindex: "0", "data-keyscroll": "", "data-scroll": "wk-stage" }, help, add);  // keyscroll.js: the keys scroll it
  let md = null, none = null;    // the drawn page; the words of an empty one
  // The open window: {kind: "block"|"new"|"cell", line (its first line), lines (of the document when opened), …}
  let mine = null;
  let drawn = null;              // the text the page was last drawn from
  let roving = 1;                // the line of the block holding the one tab stop
  let picked = false;            // the person has been on a block: `roving` is theirs
  let frame = 0, stepped = false, lost = false, quiet = false, pressed = null;

  const blocks = () => (md ? [...md.children].filter((node) => node.hasAttribute("data-end")) : []);
  const blockAt = (line) => blocks().find((node) => lineOf(node) <= line && line <= endOf(node)) || null;
  const nearest = (line) => blockAt(line) || blocks().filter((node) => lineOf(node) <= line).pop() || blocks()[0] || null;
  // The top-level block holding `target`, or null (the stage's own background).
  function topBlock(target) {
    let node = target;
    while (node && node.parentElement !== md) node = node.parentElement;
    return node?.hasAttribute("data-end") ? node : null;
  }

  // --- drawing ------------------------------------------------------------------------------------------

  // One tab stop for the whole page: the block in turn, and the two buttons of a table in turn.
  function rove(node) {
    for (const other of blocks()) {
      const stop = other === node ? "0" : "-1";
      other.setAttribute("tabindex", stop);
      for (const button of other.querySelectorAll(".wk-tblacts button")) button.setAttribute("tabindex", stop);
    }
    if (node) roving = lineOf(node);
  }

  function focusBlock(node, how = {}) {
    if (!node) { add.focus({ preventScroll: true }); return; }
    rove(node);
    node.focus({ preventScroll: true, ...how });
    node.scrollIntoView({ block: "nearest" });
  }

  const tableButton = (label, glyph, key, run) => btn(null, run, { kind: "quiet iconbtn small", glyph,
    attrs: { "aria-label": label, "data-tip": label, "data-key": key } });

  // The + at the foot and at the side of a table: one more row, one more column.
  const grow = (way, label, line) => {
    const button = btn(way === "row" ? "행" : "열", () => {
      const table = blockAt(line)?.querySelector("table");
      if (!table) return;
      tableOp(way === "row" ? "rowBelow" : "colRight", line,
        way === "row" ? { row: table.rows.length - 1, col: 0 } : { row: 0, col: table.rows[0].cells.length - 1 });
    }, { kind: `quiet small wk-tadd wk-tadd-${way}`, glyph: "plus",
      attrs: { "aria-label": label, "data-tip": label, "data-key": `wk-tadd-${way} ${line}`, tabindex: "-1" } });
    return button;
  };

  // What was drawn becomes the blocks of the stage: links and boxes leave the tab order, a table gets its buttons.
  function dress() {
    for (const node of md.querySelectorAll("a, button, input, iframe, [tabindex]")) node.setAttribute("tabindex", "-1");
    for (const node of blocks()) {
      const line = lineOf(node);
      node.setAttribute("data-key", `wk-blk ${line}`);
      if (!isTable(node)) continue;
      node.append(grow("row", "행 추가", line), grow("col", "열 추가", line));
      node.prepend(h("div", { class: "wk-tblacts" },
        tableButton("표 편집", "table", `wk-tbl-edit ${line}`, () => editTable(lineOf(node))),
        tableButton("표 지우기", "trash", `wk-tbl-drop ${line}`, () => removeBlock(node))));
    }
    rove(blockAt(roving) || blocks()[0]);
  }

  // The open field back into the page just drawn: in its cell, or in place of the blocks its lines made.
  function place() {
    const range = ed.windowed(), v = ed.value();
    const first = linesBefore(v, range.from), last = linesBefore(v, range.to);
    const slot = h("div", { class: mine.kind === "cell" ? "wk-cellslot" : null });
    if (mine.kind === "cell") {
      const cell = blockAt(mine.table)?.querySelector("table")?.rows[mine.row]?.cells[mine.col];
      if (!cell) return false;
      cell.replaceChildren(slot);
    } else {
      const inside = blocks().filter((node) => lineOf(node) <= last && endOf(node) >= first);
      if (inside.length) {
        inside[0].replaceWith(slot);
        for (const node of inside.slice(1)) node.remove();
      } else insert(slot, first);
      mine.line = first;
      mine.lines = count(v);
    }
    ed.move(slot);
    return true;
  }

  // `slot` where a block of the line `line` would be drawn.
  function insert(slot, line) {
    none?.remove();
    const next = blocks().find((node) => lineOf(node) > line);
    if (next) next.before(slot); else md.append(slot);
  }

  // Draws the page again. An open window stays open, with its caret.
  function draw() {
    const range = mine && ed.windowed();
    if (!range) { mine = null; ed.shut(); }
    const held = el.contains(document.activeElement) ? document.activeElement : null;
    ed.capture();
    const typing = held === ed.box || (held && held === ed.visual()), ringed = !!held?.matches(":focus-visible"), caret = [ed.box.selectionStart, ed.box.selectionEnd];
    const text = ed.value();
    drawn = text;
    // a cell's text is drawn as it will be written, so that a bar typed in it does not move the columns
    const shown = range && mine.kind === "cell"
      ? text.slice(0, range.from) + cellSource(text.slice(range.from, range.to)) + text.slice(range.to) : text;
    const top = el.scrollTop;
    const next = render(shown);
    md?.remove();
    none?.remove();
    md = next;
    add.before(md);
    none = md.childElementCount ? null : h("p", { class: "help wk-stage-none" }, "아직 쓴 내용이 없습니다.");
    if (none) add.before(none);
    dress();
    if (range && !place()) { mine = null; ed.shut(); }
    el.scrollTop = top;
    if (typing && mine) {
      ed.box.setSelectionRange(caret[0], caret[1]);
      ed.focus();
    } else if (held && !held.isConnected) focusBlock(blockAt(roving) || blocks()[0], { focusVisible: ringed });
  }

  // --- the window: closing --------------------------------------------------------------------------------

  // The block at `from..to` goes, with the blank lines that set it apart.
  function cut(from, to) {
    const v = ed.value();
    let next = -1;
    for (let at = v.indexOf("\n", to); at >= 0; at = v.indexOf("\n", at + 1)) {
      if (v.slice(at + 1, lineEnd(v, at + 1)).trim()) { next = at + 1; break; }
    }
    let a = from, b = next;
    if (next < 0) {   // at the end of the text: the blank lines before it go, what follows stays
      const before = v.slice(0, from).trimEnd();
      a = before ? lineEnd(v, before.length) : 0;
      b = to;
    }
    if (b > a) ed.core.applyDoc({ at: a, del: v.slice(a, b), ins: "", before: [to, to], after: [a, a] });
  }

  // A block that was added and left empty: exactly what was put in goes again.
  function takeBack(added, done) {
    const at = done.from - added.offset, v = ed.value();
    const del = v.slice(at, at + added.ins.length + done.now.length);
    if (del.trim()) { cut(done.from, done.to); return; }
    ed.core.applyDoc({ at, del, ins: "", before: [done.from, done.from], after: [at, at] });
  }

  // Closes the window, if any: {line, delta} say which lines below it moved, and by how much.
  function closeNow() {
    const was = mine;
    mine = null;
    const caret = ed.box.selectionStart;
    const done = ed.shut();
    if (!was || !done) return { line: Infinity, delta: 0 };
    if (was.kind === "cell") {
      if (done.now !== done.was) {
        const at = done.from - was.lead, end = done.to + was.trail, v = ed.value();
        const { words, lead, ins } = cellInner(v, at, end, done.now);
        const after = at + lead + Math.min(caret, words.length);
        if (ins !== v.slice(at, end)) {
          ed.core.applyDoc({ at, del: v.slice(at, end), ins, before: [done.from + caret, done.from + caret], after: [after, after] },
            { join: true });
        }
      } else if (was.completed && ed.core.depth() === was.completed) {
        // the row was completed only to have a cell to type in, and nothing was typed: as it was
        quiet = true;
        if (ed.core.undo()) ed.core.forget();   // not to come back with a redo: the row's bytes are as they were
        quiet = false;
      }
    } else if (!done.now.trim()) {
      if (was.added) takeBack(was.added, done); else cut(done.from, done.to);
    }
    return { line: was.line, delta: count(ed.value()) - was.lines };
  }

  // --- the window: opening --------------------------------------------------------------------------------

  function openBlock(node, caret) {
    const v = ed.value(), line = lineOf(node);
    const from = offsetOfLine(v, line), to = lineEnd(v, offsetOfLine(v, endOf(node)));
    const source = v.slice(from, to);
    const at = typeof caret === "function" ? caret(source) : caret === "start" ? 0 : typeof caret === "number" ? caret : source.length;
    roving = line;
    picked = true;
    mine = { kind: "block", line, lines: count(v), opaque: opaque(node) };
    ed.open({ from, to }, { anchor: node, scope: "block", mono: mine.opaque || node.classList.contains("codebox"),
      label: labelOf(node), caret: at });
  }

  function openCell(node, row, col, caret) {
    const table = lineOf(node), rows = node.querySelector("table").rows.length, cols = node.querySelector("table").rows[0].cells.length;
    const r = Math.max(0, Math.min(row, rows - 1)), c = Math.max(0, Math.min(col, cols - 1));
    const line = r === 0 ? table : table + 1 + r;   // the rule line is between the head and the body
    let filled = null;
    let v = ed.value();
    const start = offsetOfLine(v, line);
    let text = v.slice(start, lineEnd(v, start)), spans = tables.spans(text), completed = 0;
    if (spans.length <= c) {   // a short row is completed, so that the cell has a place
      const words = text.trimEnd(), barred = spans[spans.length - 1].raw[1] === words.length - 1;
      const ins = `${barred ? "" : " |"}${"  |".repeat(cols - spans.length)}`, at = start + words.length;
      ed.core.applyDoc({ at, del: "", ins, before: [at, at], after: [at, at] });
      completed = ed.core.depth();
      filled = { at, size: ins.length };
      draw();
      node = blockAt(table);
      v = ed.value();
      text = v.slice(start, lineEnd(v, start));
      spans = tables.spans(text);
    }
    const span = spans[c], cell = node?.querySelector("table").rows[r].cells[c];
    if (!span || !cell) return;
    const style = getComputedStyle(cell);
    const wide = cell.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const slot = h("div", { class: "wk-cellslot" });
    if (wide > 0) slot.style.setProperty("min-width", `${Math.floor(wide)}px`);
    cell.replaceChildren(slot);
    roving = table;
    picked = true;
    const source = v.slice(start + span.from, start + span.to);
    const at = typeof caret === "function" ? caret(source) : caret === "start" ? 0 : typeof caret === "number" ? caret : source.length;
    mine = { kind: "cell", line, table, row: r, col: c, rows, cols, lines: count(v), completed, filled,
      lead: span.from - span.raw[0], trail: span.raw[1] - span.to };
    ed.open({ from: start + span.from, to: start + span.to },
      { anchor: slot, scope: "cell", label: `표 칸 편집 (${r + 1}행 ${c + 1}열)`, caret: at });
  }

  // Opens the block of the source line `line` (as drawn now): {row, col} in a table, `caret` "start", "end", an offset
  // or a function of the block's source.
  function open(line, { row = 0, col = 0, caret, points } = {}) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      draw();
      const node = blockAt(line);
      if (!node) return;
      if (isTable(node)) openCell(node, row, col, caret); else openBlock(node, caret);
      if (points) selectPoints(points);
    });
  }

  // The block (or the cell) holding the document offset `offset`, after an undo or a redo.
  function openAt(offset) {
    const v = ed.value(), line = linesBefore(v, offset), node = blockAt(line);
    if (!node) { focusBlock(nearest(line), { focusVisible: false }); return; }
    if (!isTable(node)) { openBlock(node, Math.max(0, offset - offsetOfLine(v, lineOf(node)))); return; }
    const row = line === lineOf(node) ? 0 : Math.max(1, line - lineOf(node) - 1);
    const start = offsetOfLine(v, row === 0 ? lineOf(node) : lineOf(node) + 1 + row);
    const spans = tables.spans(v.slice(start, lineEnd(v, start)));
    let col = spans.findIndex((span) => offset - start <= span.raw[1]);
    if (col < 0) col = spans.length - 1;
    openCell(node, row, col, Math.max(0, offset - start - (spans[col]?.from || 0)));
  }

  // The window closed, and the keyboard on its block as drawn again.
  function leaveWindow(how) {
    ed.core.later(() => {
      if (!mine) return;
      const line = mine.kind === "cell" ? mine.table : mine.line;
      closeNow();
      draw();
      focusBlock(blockAt(line) || blocks().find((node) => lineOf(node) >= line) || blocks().pop(), how);
    });
  }

  // --- adding and removing --------------------------------------------------------------------------------

  // A new, empty block: after the document offset `to` (a line's end), or, `before`, at `to` (the start of the first
  // block drawn: a leading `# title` line, which is not drawn, stays first).
  function addAt(to, before = false) {
    const v = ed.value();
    let start = 0, added = null;
    if (v.trim()) {
      // a line that follows at once gets a blank line of its own, or the new text would run into it
      const ins = !before && /^\n[ \t]*\S/.test(v.slice(to)) ? "\n\n\n" : "\n\n";
      start = before ? to : to + 2;
      added = { ins, offset: start - to };
      ed.core.applyDoc({ at: to, del: "", ins, before: [to, to], after: [start, start] });
    }
    draw();
    const text = ed.value(), line = linesBefore(text, start);
    const slot = h("div", null);
    insert(slot, line);
    mine = { kind: "new", line, lines: count(text), added };
    ed.open({ from: start, to: start }, { anchor: slot, scope: "block", label: "문단 편집", caret: 0 });
  }

  function addAtEnd() {
    closeNow();
    const v = ed.value();
    addAt(lineEnd(v, v.trimEnd().length));
  }

  // A new block under the block of the source line `line`, or under the open one.
  function under(line) {
    ed.core.later(() => {
      let after = line;
      if (after === undefined) {
        if (!mine) return;
        after = mine.kind === "cell" ? mine.table : linesBefore(ed.value(), ed.windowed().to);
      }
      // an emptied block goes as it closes: the new one then stands where it was
      const opened = mine, gone = line === undefined && opened?.kind !== "cell" && !ed.box.value.trim();
      const was = closeNow();
      if (line !== undefined && after > was.line) after += was.delta;
      draw();
      const node = gone ? blocks().filter((n) => endOf(n) < opened.line).pop() : blockAt(after) || nearest(after);
      if (!node) {   // nothing drawn above: the new block goes before the first one, or after the text
        const first = blocks()[0], v = ed.value();
        if (first) addAt(offsetOfLine(v, lineOf(first)), true); else addAt(lineEnd(v, v.trimEnd().length));
        return;
      }
      const v = ed.value();
      addAt(lineEnd(v, offsetOfLine(v, endOf(node))));
    });
  }

  function removeBlock(target, how) {
    let line = lineOf(target), end = endOf(target);
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) { line += was.delta; end += was.delta; }
      draw();
      const at = blocks().indexOf(blockAt(line));
      const v = ed.value();
      cut(offsetOfLine(v, line), lineEnd(v, offsetOfLine(v, end)));
      draw();
      toast("블록을 지웠습니다", { action: { label: "되돌리기", onclick: () => ed.core.later(() => ed.core.undo()) } });
      const left = blocks();
      focusBlock(left[Math.min(Math.max(at, 0), left.length - 1)], how);
    });
  }

  // The table of the line `line` in the grid dialog; `cell` {row, col}: where the grid starts.
  function editTable(line, cell = null) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      roving = line;
      draw();
      const v = ed.value();
      let at = offsetOfLine(v, line);
      if (cell) {
        const start = offsetOfLine(v, cell.row === 0 ? line : line + 1 + cell.row);
        at = start + (tables.spans(v.slice(start, lineEnd(v, start)))[cell.col]?.from || 0);
      }
      ed.tableAt(at);
    });
  }

  function task(line) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      const v = ed.value(), at = lineEnd(v, offsetOfLine(v, line));
      ed.box.setSelectionRange(at, at);   // an undo comes back to this line
      onTask(line);
      draw();
      focusBlock(nearest(line), { focusVisible: false });
    });
  }

  // A change made from inside a drawn block (a schedule view): the open window is closed first, as for a ticked box.
  function scripted(line, run) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      const v = ed.value(), at = lineEnd(v, offsetOfLine(v, line));
      ed.box.setSelectionRange(at, at);   // an undo comes back to this line
      run(line);
      draw();
      focusBlock(nearest(line), { focusVisible: false });
    });
  }

  // --- keys ----------------------------------------------------------------------------------------------

  // The block next to the open one that can be typed in as a whole (tables and rules are stepped over).
  function sibling(up, from = ed.field()) {
    let node = from;
    do node = up ? node.previousElementSibling : node.nextElementSibling;
    while (node && (!node.hasAttribute("data-end") || isTable(node) || node.tagName === "HR"));
    return node;
  }

  function cellKey(e, stop) {
    const { table, row, col, rows, cols } = mine;
    if (e.key === "Enter") {
      stop();
      if (e.shiftKey) return true;   // a cell is one line
      if (row + 1 < rows) open(table, { row: row + 1, col }); else leaveWindow();
      return true;
    }
    if (e.key !== "Tab") return !e.shiftKey && arrowKey(e, stop);
    const next = row * cols + col + (e.shiftKey ? -1 : 1);
    if (next >= 0 && next < rows * cols) {
      stop();
      open(table, { row: Math.floor(next / cols), col: next % cols });
    } else if (next >= 0) { stop(); tableOp("rowBelow", table, { row: rows - 1, col: 0 }); }   // Esc leaves
    else leaveWindow({ focusVisible: true });   // the key then moves on from the table: no trap
    return true;
  }

  // Plain arrows in a cell: to the next cell once the caret has nowhere to go in this one, and past the table's edges
  // to the block above or below. A selection keeps the arrows for itself.
  function arrowKey(e, stop) {
    const { table, row, col, rows, cols } = mine;
    const { selectionStart: start, selectionEnd: end, value } = ed.box;
    if (start !== end || !e.key.startsWith("Arrow")) return false;
    const here = ed.pointOf(start), level = (pos) => Math.abs(ed.pointOf(pos).y - here.y) < here.height / 2;
    const step = tables.arrowStep(e.key, { row, col, rows, cols, start, end, length: value.length,
      top: level(0), bottom: level(value.length) });
    if (!step) return false;
    if (!step.leave) { stop(); open(table, step); return true; }
    const node = sibling(step.leave === "up", blockAt(table));
    if (!node) return false;
    stop();
    open(lineOf(node), { caret: step.caret });
    return true;
  }

  // --- Enter and Backspace in an open block: one document, block after block -----------------------------------

  // Enter at the end of a block opens the next one; in the middle of a paragraph it makes two. Lists and quotes go on
  // as the editor continues them; code and tables typed by hand keep their line breaks. True: the key was taken.
  function enterKey(stop) {
    const { selectionStart: caret, selectionEnd: end, value } = ed.box;
    if (caret !== end) return false;
    const { at: s, left, right } = ed.breakAt(caret);
    const fences = (value.match(/^ {0,3}(?:```|~~~)/gm) || []).length;
    if (fences) {
      if (fences % 2 || s !== value.length || !/(?:```|~~~)[ \t]*$/.test(value)) return false;
    } else if (/^[ \t]*(?:\||<!--)/m.test(value)) return false;
    const from = value.lastIndexOf("\n", s - 1) + 1;
    const line = value.slice(s ? from : 0, lineEnd(value, s ? from : 0));
    const marked = /^[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]|>)/.test(line);
    if (marked && s > 0) return false;
    if (!value.trim()) { stop(); return true; }
    if (s === value.length) {
      stop();
      const kept = value.trimEnd().length;
      ed.core.group(() => {
        if (kept < value.length) ed.core.apply({ at: kept, del: value.slice(kept), ins: "", before: [s, s], after: [kept, kept] });
        under();
      });
      return true;
    }
    if (s === 0) {   // an empty block above
      stop();
      ed.core.later(() => {
        const first = mine.line;
        closeNow();
        draw();
        const v = ed.value();
        addAt(offsetOfLine(v, first), true);
      });
      return true;
    }
    if (marked || /^[ \t]*(?:[-*+]|\d{1,9}[.)]|>)[ \t]/.test(value)) return false;
    stop();
    ed.core.later(() => {
      const head = value.slice(0, s).endsWith("\n") ? 1 : 0, tail = value[s] === "\n" ? 1 : 0;
      const ins = left + "\n".repeat(Math.max(0, 2 - head - tail)) + right;
      const at = ed.windowed().from + s + ins.length + tail;
      ed.core.apply({ at: s, del: "", ins, before: [caret, caret], after: [s + ins.length, s + ins.length] });
      closeNow();
      draw();
      openAt(at);
    });
    return true;
  }

  // Backspace at the start: an empty block goes and the one above is typed in; a paragraph joins the one above.
  function backKey(stop) {
    const { selectionStart: s, selectionEnd: end, value } = ed.box;
    if (s !== 0 || end !== 0) return false;
    if (!value.trim()) {
      const node = sibling(true);
      if (!node) return false;
      stop();
      open(lineOf(node), { caret: "end" });
      return true;
    }
    const prev = ed.field().previousElementSibling;
    if (prev?.tagName !== "P" || /^[ \t]*(?:#|[-*+] |\d+[.)] |>|\||```|~~~|!\[)/.test(value)) return false;
    stop();
    ed.core.later(() => {
      const first = mine.line, above = lineOf(prev), last = endOf(prev);
      closeNow();
      draw();
      const v = ed.value(), a = lineEnd(v, offsetOfLine(v, last)), b = offsetOfLine(v, first);
      if (!blockAt(above) || v.slice(a, b).trim()) { openAt(b); return; }
      ed.core.applyDoc({ at: a, del: v.slice(a, b), ins: "\n", before: [b, b], after: [a + 1, a + 1] });
      draw();
      openAt(a + 1);
    });
    return true;
  }

  // --- a block as a whole ----------------------------------------------------------------------------

  const rangesOf = (v) => blocks().map((node) => [offsetOfLine(v, lineOf(node)), lineEnd(v, offsetOfLine(v, endOf(node)))]);

  // Runs `work(node, index, text)` on the block of the line `line`, the window closed and the page drawn.
  function onBlock(line, work) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      draw();
      const node = blockAt(line);
      if (node) work(node, blocks().indexOf(node), ed.value());
    });
  }

  const replace = (at, del, ins) => ed.core.applyDoc({ at, del, ins, before: [at, at], after: [at, at] });

  // `to(index)` -> the new place. `again`: what to do with the block where it lands.
  function moveBlock(line, to, again) {
    onBlock(line, (node, i, v) => {
      const ranges = rangesOf(v);
      const j = Math.max(0, Math.min(to(i), ranges.length - 1));
      const next = reorder(v, ranges, i, j);
      if (!next) { if (i !== j) toast("이 블록은 옮길 수 없습니다. 마크다운에서 옮기세요."); again?.(node); return; }
      replace(next.at, next.del, next.ins);
      draw();
      const moved = blockAt(linesBefore(ed.value(), next.caret));
      if (moved) { if (again) again(moved); else focusBlock(moved, { focusVisible: false }); }
    });
  }

  function duplicate(line) {
    onBlock(line, (node, i, v) => {
      const [from, to] = rangesOf(v)[i];
      const tail = /^\n[ \t]*(?:\n|$)/.test(v.slice(to)) || to === v.length ? "" : "\n";
      replace(to, "", `\n\n${v.slice(from, to)}${tail}`);
      draw();
      focusBlock(blockAt(linesBefore(ed.value(), to + 2)), { focusVisible: false });
    });
  }

  function turn(line, kind) {
    onBlock(line, (node, i, v) => {
      if (isTable(node) || opaque(node) || node.tagName === "HR") return;
      const [from, to] = rangesOf(v)[i], text = turnInto(v.slice(from, to), kind);
      if (text !== v.slice(from, to)) replace(from, v.slice(from, to), text);
      draw();
      openAt(from + text.length);
    });
  }

  // Alt+Shift+arrows: a table's row or column, else the lines of the open block, else the block itself.
  function moveKey(e, stop) {
    const way = { ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right" }[e.key];
    if (!way) return false;
    if (mine.kind === "cell") {
      stop();
      tableOp({ Up: "rowUp", Down: "rowDown", Left: "colMoveLeft", Right: "colMoveRight" }[way]);
      return true;
    }
    if (way === "Left" || way === "Right") return false;
    stop();
    const up = way === "Up", caret = ed.box.selectionStart;
    if (!ed.lineMove(up) && mine.kind === "block") {
      moveBlock(mine.line, (i) => i + (up ? -1 : 1), (node) => {
        if (!isTable(node)) openBlock(node, caret);
      });
    }
    return true;
  }

  // Asked by the editor before its own keys, after its IME guard.
  function windowKey(e) {
    if (!mine) return false;
    const mod = e.ctrlKey || e.metaKey;
    const stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (e.key === "Escape") { stop(); leaveWindow(); return true; }
    if (mod && !e.altKey && !e.shiftKey && e.key === "Enter") { stop(); under(); return true; }
    if (mine.opaque) return false;  // Enter edits the component source, never breaks it into two blocks
    if (e.altKey && e.shiftKey && !mod) return moveKey(e, stop);
    if (mod || e.altKey) return false;
    if (mine.kind === "cell") return cellKey(e, stop);
    if (!e.shiftKey && e.key === "Enter") return enterKey(stop);
    if (!e.shiftKey && e.key === "Backspace") return backKey(stop);
    const across = e.key === "ArrowLeft" || e.key === "ArrowRight";
    if (e.shiftKey || (across ? !ed.visual() : (e.key !== "ArrowUp" && e.key !== "ArrowDown"))) return false;
    const rtl = across && getComputedStyle(ed.visual()).direction === "rtl";
    const up = across ? e.key === (rtl ? "ArrowRight" : "ArrowLeft") : e.key === "ArrowUp";
    if (!ed.atEdge(up)) return false;
    const node = sibling(up);
    if (!node) return false;
    stop();
    open(lineOf(node), { caret: up ? "end" : "start" });
    return true;
  }

  el.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const node = e.target;
    if (node.parentElement !== md || !node.hasAttribute("data-end")) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.altKey && (e.code === "KeyZ" || e.code === "KeyY")) {
      e.preventDefault();
      e.stopPropagation();
      const redo = e.code === "KeyY" || e.shiftKey;
      ed.core.later(() => (redo ? ed.core.redo() : ed.core.undo()));
      return;
    }
    if (mod && !e.altKey && !e.shiftKey && e.key === "Enter") { e.preventDefault(); under(lineOf(node)); return; }
    if (e.altKey && e.shiftKey && !mod && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      e.preventDefault();
      const by = e.key === "ArrowUp" ? -1 : 1;
      moveBlock(lineOf(node), (i) => i + by, (moved) => focusBlock(moved, { focusVisible: true }));
      return;
    }
    if (mod || e.altKey || e.shiftKey) return;
    const list = blocks(), i = list.indexOf(node);
    const to = { ArrowUp: i - 1, ArrowDown: i + 1, Home: 0, End: list.length - 1 }[e.key];
    if (to !== undefined) { e.preventDefault(); focusBlock(list[Math.max(0, Math.min(to, list.length - 1))]); }
    else if (e.key === "Enter" || e.key === "F2") { e.preventDefault(); open(lineOf(node)); }
    else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); removeBlock(node, { focusVisible: true }); }
  });
  el.addEventListener("focusin", (e) => {
    if (e.target.parentElement === md && e.target.hasAttribute("data-end")) { rove(e.target); picked = true; }
  });

  // --- the pointer ---------------------------------------------------------------------------------------

  // Keep the line and its entire visible prefix before the inactive block is replaced. A Range's
  // string omits BRs, includes screen-reader hints, and cannot distinguish duplicate words by itself.
  function textPoint(node, container, offset) {
    if (!container || !node.contains(container) || !node.matches("p,h1,h2,h3,h4,h5,h6,ul,ol,blockquote,td,th")) return null;
    const parent = container.nodeType === 3 ? container.parentElement : container;
    const part = parent.closest("p,h1,h2,h3,h4,h5,h6,li,td,th");
    if (!part || !node.contains(part) || (node !== part && !part.hasAttribute("data-line"))) return null;
    let line = lineOf(part) - lineOf(node) + 1, before = "";
    const prefix = document.createRange();
    prefix.selectNodeContents(part);
    prefix.setEnd(container, offset);
    for (const sep of part.querySelectorAll("br,.sr")) {
      if (!prefix.intersectsNode(sep)) break;
      if (sep.tagName === "BR") { line++; before = ""; }
      else {
        const chunk = prefix.cloneRange();
        chunk.setEndBefore(sep);
        before += chunk.toString();
      }
      prefix.setStartAfter(sep);
    }
    return { line, before: before + prefix.toString(), bias: offset ? "left" : "right" };
  }

  function selectionPoints(node, sel) {
    if (!node || !sel?.rangeCount || sel.isCollapsed) return null;
    const range = sel.getRangeAt(0);
    const a = textPoint(node, range.startContainer, range.startOffset);
    const b = textPoint(node, range.endContainer, range.endOffset);
    return a && b ? [a, b] : null;
  }

  function textOffset(text, { line, before }) {
    const start = offsetOfLine(text, line);
    const row = text.slice(start, lineEnd(text, start));
    const bare = row.replace(/^[ \t]+/, "");  // reading trims indentation, the editor preserves it
    if (bare.startsWith(before)) return start + row.length - bare.length + before.length;
    return row.startsWith(before) ? start + before.length : null;
  }

  function selectPoints([a, b = a]) {
    const text = ed.visibleText();
    if (text == null) return false;
    const start = textOffset(text, a), end = b === a ? start : textOffset(text, b);
    if (start == null || end == null || end < start) return false;
    ed.selectText(start, end, a.bias);
    return true;
  }

  // A projected block uses the same point mapping as a drag. Keep a source caret for code and
  // specialized blocks which have no live visual representation.
  function probe(e, node, target) {
    const hit = target.closest("[data-line]");
    const rel = hit && node.contains(hit) ? lineOf(hit) - lineOf(node) : 0;
    let text = null, offset = 0;
    if (e.detail && document.caretPositionFromPoint) {
      const at = document.caretPositionFromPoint(e.clientX, e.clientY);
      text = at?.offsetNode;
      offset = at?.offset || 0;
    } else if (e.detail && document.caretRangeFromPoint) {
      const at = document.caretRangeFromPoint(e.clientX, e.clientY);
      text = at?.startContainer;
      offset = at?.startOffset || 0;
    }
    const point = textPoint(node, text, offset);
    const before = text?.nodeType === 3 && node.contains(text) ? text.data.slice(Math.max(0, offset - PROBE), offset) : "";
    const caret = (source) => {
      const exact = point && textOffset(source, point);
      if (exact != null) return exact;
      const start = offsetOfLine(source, point?.line ?? rel + 1);
      const found = before ? source.indexOf(before, start) : -1;
      return found >= 0 ? found + before.length : lineEnd(source, start);
    };
    return { caret, points: point && [point] };
  }

  // What was pressed decides, not where the button came up: the end of a composition may scroll in between.
  function pick(e, link) {
    const field = ed.field(), target = e.detail && pressed && el.contains(pressed) ? pressed : e.target;
    if (field.contains(e.target) || field.contains(target)) return;   // the open editor's own
    if (!link && target.closest("button, input, select, textarea, label, .sc-view")) return;   // a box, a button
    const node = topBlock(target);
    if (node && opaque(node)) { open(lineOf(node), { caret: "start" }); return; }
    const sel = getSelection();
    if (sel && !sel.isCollapsed && String(sel)) {
      // Dragging across words on a previously inactive paragraph should immediately enable the
      // formatting tools. A selection across distinct blocks remains available for copying.
      const part = node && (isTable(node) ? target.closest("td, th") : node);
      const points = selectionPoints(part, sel);
      if (points) {
        const coords = isTable(node) ? { row: part.parentElement.rowIndex, col: part.cellIndex } : {};
        open(lineOf(node), { ...coords, points });
      }
      return;
    }
    if (!node) {
      const last = blocks().pop() || (mine ? ed.field() : null);
      // under the last block: the next one is typed there
      if (e.detail && (!last || e.clientY > last.getBoundingClientRect().bottom)) {
        if (!(mine?.kind === "new" && !ed.box.value.trim())) ed.core.later(addAtEnd);
      } else if (mine) leaveWindow({ focusVisible: false });
      return;
    }
    if (!isTable(node)) { open(lineOf(node), probe(e, node, target)); return; }
    const cell = target.closest("th, td");
    if (cell && !cell.contains(field)) {
      open(lineOf(node), { row: cell.parentElement.rowIndex, col: cell.cellIndex, ...probe(e, cell, target) });
    }
  }

  el.addEventListener("pointerdown", (e) => { pressed = e.target; });
  // links, tags and page links lead nowhere here: a click on one opens its block (읽기 is for following)
  el.addEventListener("click", (e) => {
    const link = e.target.closest(INERT);
    if (!link || !md?.contains(link) || link.closest(".wk-html-bar")) return;   // (a document's download is its own)
    e.preventDefault();
    e.stopPropagation();
    pick(e, link);
  }, true);
  el.addEventListener("click", (e) => pick(e, null));

  // Image files dropped on the page: a new block under the one dropped on, else at the end.
  el.addEventListener("dragover", (e) => {
    if (e.defaultPrevented || !hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  el.addEventListener("drop", (e) => {
    if (e.defaultPrevented || !hasFiles(e)) return;
    e.preventDefault();
    const files = [...e.dataTransfer.files], node = topBlock(e.target);
    ed.core.later(() => {
      if (files.some((file) => /^image\//.test(file.type) || /\.(?:png|jpe?g|gif|webp|html?)$/i.test(file.name))) {
        if (node && node.isConnected) {
          under(lineOf(node));
        } else addAtEnd();
      }
      ed.takeFiles(files, true);
    });
  });

  // --- for the menus ---------------------------------------------------------------------------------------

  // The window opened on what is under `target` (where it already is, it stays): {kind: "text"} with the caret at the
  // press, {kind: "cell"}, or {kind: "page"} for the empty page. `words` picked on the drawn page are picked in the
  // the visual editor by position or in the source when they stand there exactly once. Null: nothing of the page's.
  function openFor(target, event, words = "") {
    const field = ed.field();
    if (mine && field.contains(target)) return { kind: mine.kind === "cell" ? "cell" : "text" };
    const node = topBlock(target);
    if (!node) return { kind: "page" };
    if (opaque(node)) {
      open(lineOf(node), { caret: "start" });
      return { kind: "text", missed: !!words };
    }
    const cell = isTable(node) ? target.closest("th, td") : null;
    if (isTable(node) && !cell) return { kind: "table", line: lineOf(node) };
    const { caret, points } = probe({ detail: 1, clientX: event.clientX, clientY: event.clientY }, cell || node, target);
    const range = words ? selectionPoints(cell || node, getSelection()) : points;
    let found = -1, size = 0;
    const at = !words ? caret : (source) => {
      const i = source.indexOf(words);
      if (i < 0 || source.indexOf(words, i + 1) >= 0) return caret(source);
      found = i;
      size = words.length;
      return i;
    };
    open(lineOf(node), cell ? { row: cell.parentElement.rowIndex, col: cell.cellIndex, caret: at } : { caret: at });
    if (!mine) return null;
    const placed = range && selectPoints(range);
    if (!placed && found >= 0) { ed.box.setSelectionRange(found, found + size); ed.focus(); }
    return { kind: mine.kind === "cell" ? "cell" : "text", missed: !!words && !placed && found < 0 };
  }

  // Runs `work` with a window to type in: the open one, or a new block at the end.
  function withWindow(work) {
    ed.core.later(() => {
      if (!mine) addAtEnd();
      work();
    });
  }

  // Rows and columns of the table of the line `line` (the open cell's when null).
  function tableOp(kind, line = null, cell = null) {
    if (line === null && mine?.kind !== "cell") return false;
    ed.core.later(() => {
      let { row, col } = cell || { row: 0, col: 0 };
      if (line === null) ({ table: line, row, col } = mine);
      const was = closeNow();
      if (line > was.line) line += was.delta;
      draw();
      const v = ed.value();
      let at = offsetOfLine(v, row === 0 ? line : line + 1 + row);
      at += tables.spans(v.slice(at, lineEnd(v, at)))[col]?.from || 0;
      const next = tables.change(v, at, kind);
      if (next) {
        ed.core.applyDoc({ at: next.from, del: v.slice(next.from, next.to), ins: next.text, before: [at, at], after: [next.caret, next.caret] });
        draw();
      }
      const node = blockAt(line);
      if (node && isTable(node)) openCell(node, next?.row ?? row, next?.col ?? col, "end");
    });
    return true;
  }

  // A table just put into the open window: it is drawn, and the cell at `offset` of the text opened.
  function showAt(offset) {
    ed.core.later(() => {
      if (!mine) return;
      closeNow();
      draw();
      openAt(offset);
    });
  }

  function dropBlock(line) {
    const node = blockAt(line);
    if (node) removeBlock(node);
  }

  // --- the handle beside a block: a press for its menu, a drag to move it ----------------------------------------

  const handle = h("button", { type: "button", class: "wk-handle", tabindex: "-1", hidden: true, "aria-label": "블록 메뉴 (끌어서 옮기기)",
    "data-tip": "눌러서 메뉴, 끌어서 옮기기", "data-key": "wk-handle" }, "⋮⋮");
  const dropLine = h("div", { class: "wk-dropline", hidden: true, "aria-hidden": "true" });
  el.append(handle, dropLine);
  let handled = 0, drag = null;   // the line of the handle's block

  const offsetIn = (y) => y - el.getBoundingClientRect().top + el.scrollTop;
  el.addEventListener("pointermove", (e) => {
    if (drag || e.pointerType === "touch" || e.target === handle) return;
    let node = e.target;
    while (node && node.parentElement !== md) node = node.parentElement;
    if (!node) return;   // the gutter keeps the handle of the block beside it
    handled = node.hasAttribute("data-end") ? lineOf(node) : mine && node === ed.field() ? mine.line : 0;
    handle.hidden = !handled;
    if (handled) handle.style.setProperty("top", `${offsetIn(node.getBoundingClientRect().top)}px`);
  });
  el.addEventListener("pointerleave", () => { if (!drag) handle.hidden = true; });
  el.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (!drag) handle.hidden = true;
  }, true);

  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();   // the open field keeps its focus and its composition
    e.stopPropagation();
    drag = { y: e.clientY, line: handled, moved: false, to: null };
    handle.setPointerCapture?.(e.pointerId);
  });
  handle.addEventListener("pointermove", (e) => {
    if (!drag || (!drag.moved && Math.abs(e.clientY - drag.y) < 6)) return;
    drag.moved = true;
    const nodes = [...md.children].filter((node) => node.hasAttribute("data-end") || node === ed.field());
    let to = nodes.findIndex((node) => { const r = node.getBoundingClientRect(); return e.clientY < r.top + r.height / 2; });
    if (to < 0) to = nodes.length;
    drag.to = to;
    drag.from = nodes.findIndex((node) => (node === ed.field() ? mine?.line : lineOf(node)) === drag.line);
    const rect = (nodes[to] || nodes.at(-1))?.getBoundingClientRect();
    if (!rect) return;
    dropLine.style.setProperty("top", `${offsetIn(to < nodes.length ? rect.top : rect.bottom) - 2}px`);
    dropLine.hidden = false;
    const view = el.getBoundingClientRect();
    if (e.clientY < view.top + 32) el.scrollTop -= 16; else if (e.clientY > view.bottom - 32) el.scrollTop += 16;
  });
  const dropped = (cancelled) => {
    const was = drag;
    drag = null;
    dropLine.hidden = true;
    if (!was || cancelled) return;
    if (!was.moved) {
      const r = handle.getBoundingClientRect();
      api.onHandle?.(was.line, { x: Math.round(r.right), y: Math.round(r.bottom) });
    } else if (was.to !== null && was.from >= 0) {
      handle.hidden = true;
      moveBlock(was.line, () => (was.to > was.from ? was.to - 1 : was.to));
    }
  };
  handle.addEventListener("pointerup", () => dropped(false));
  handle.addEventListener("pointercancel", () => dropped(true));
  handle.addEventListener("click", (e) => e.stopPropagation());

  ed.keys = windowKey;
  ed.onTable = (kind) => tableOp(kind);
  ed.showAt = (offset) => { if (el.isConnected) showAt(offset); };
  ed.tool = (key) => {
    if (key === "block") { under(); return true; }
    if (key === "table" && mine?.kind === "cell") { editTable(mine.table, { row: mine.row, col: mine.col }); return true; }
    return false;
  };
  // The editor changes a place outside the open window (an upload that ended): let go, and open again after.
  ed.outside = () => {
    if (!mine) return;
    lost = true;
    closeNow();
  };

  // --- after changes ---------------------------------------------------------------------------------------

  function sync() {
    frame = 0;
    ed.core.later(() => {
      const again = stepped || lost;
      stepped = lost = false;
      if (!el.isConnected) return;
      if (again) {
        mine = null;
        ed.shut();
        draw();
        openAt(ed.box.selectionStart);
      } else if (ed.value() !== drawn && !(mine && ed.windowed())) draw();
    });
  }

  const api = {
    moveBlock, duplicate, turn, onHandle: null,
    el, open, openFor, withWindow, tableOp, dropBlock, editTable,
    opened: () => (mine ? { ...mine } : null),
    // The page from the text as it is; an open window stays open.
    paint: () => ed.core.later(draw),
    // Every change of the text (the editor's onChange): typing in the open window redraws nothing.
    changed(info) {
      if (quiet) return;
      if (info.reset) mine = null;
      if (ed.windowed() && !info.widened) return;
      if (info.step) stepped = true;
      else if (info.widened && mine) lost = true;
      if (!frame) frame = requestAnimationFrame(sync);
    },
    close: () => ed.core.later(closeNow),
    // An undo or a redo asked for from a picture: the page is drawn again and no block is opened.
    history(redo) {
      ed.core.later(() => {
        closeNow();
        quiet = true;
        if (redo) ed.core.redo(); else ed.core.undo();
        quiet = false;
        draw();
      });
    },
    // The top-level block the person is on, as offsets of the whole text; an open window is closed first. Null when
    // they have been on none. To be called through `ed.core.later`.
    current() {
      const empty = mine?.kind === "new" && !ed.box.value.trim();
      const line = mine ? (mine.kind === "cell" ? mine.table : mine.line) : picked ? roving : 0;
      if (mine) closeNow();
      draw();
      const node = !empty && line ? blockAt(line) : null;
      if (!node) return null;
      const v = ed.value();
      return { from: offsetOfLine(v, lineOf(node)), to: lineEnd(v, offsetOfLine(v, endOf(node))) };
    },
    task,
    scripted,
    // The block of a source line (the outline, a link to a heading), in sight and in turn.
    toLine(line) {
      ed.core.later(() => {
        const node = nearest(line);
        if (!node) return;
        rove(node);
        node.focus({ preventScroll: true });
        node.scrollIntoView({ block: "start" });
      });
    },
    // Returning from source keeps the original selection if it fits in one visual window.
    focus(fromSource = false) {
      ed.core.later(() => {
        if (mine) { ed.focus(); return; }
        const { selectionStart: start, selectionEnd: end } = ed.box;
        const nodes = blocks();
        if (!nodes.length && !ed.value().trim()) { addAtEnd(); return; }
        if (fromSource) {
          openAt(start);
          const range = ed.windowed();
          if (range && end <= range.to && start >= range.from) {
            ed.box.setSelectionRange(start - range.from, end - range.from);
            ed.focus();
          }
          return;
        }
        if (nodes.length === 1 && nodes[0].tagName === "H1") { addAtEnd(); return; }
        focusBlock(nearest(linesBefore(ed.value(), start)));
      });
    },
    // An open cell written out as it will be saved, and opened again.
    settle() {
      if (mine?.kind !== "cell" || !ed.windowed() || !broken(ed.box.value)) return;
      const { table, row, col } = mine, caret = ed.box.selectionStart, typing = document.activeElement === ed.box || document.activeElement === ed.visual();
      closeNow();
      draw();
      const node = blockAt(table);
      if (node && typing) openCell(node, row, col, caret);
    },
    // The whole text with an open cell written as it will be (for the draft; the window is left alone).
    settled() {
      const v = ed.value(), open = mine && ed.windowed();
      // an added block still empty, or a short row completed only to have a cell: not yet the person's text
      if (open && mine.kind === "new" && mine.added && ed.box.value === "") {
        const at = open.from - mine.added.offset;
        return v.slice(0, at) + v.slice(at + mine.added.ins.length);
      }
      if (open && mine.kind === "cell" && mine.completed && ed.core.depth() === mine.completed) {
        return v.slice(0, mine.filled.at) + v.slice(mine.filled.at + mine.filled.size);
      }
      const range = mine?.kind === "cell" && open;
      if (!range || !broken(ed.box.value)) return v;
      const at = range.from - mine.lead, end = range.to + mine.trail;
      return v.slice(0, at) + cellInner(v, at, end, ed.box.value).ins + v.slice(end);
    },
    destroy() {
      cancelAnimationFrame(frame);
      ed.keys = ed.tool = ed.outside = ed.onTable = ed.showAt = null;
    },
  };
  return api;
}
