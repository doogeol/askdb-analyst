// The block view of the wiki (design wiki blocks 4, 5): the page as it reads; a block or a table cell that is picked
// becomes the editor's one textarea, narrowed to its source lines and standing in its place (wikiedit.js). Here is the
// drawing, the picking, the keys and the table cells. The page text is data: it is drawn by the caller's `render` as
// text nodes; every change of it goes through the editor's history.
import { h, btn, toast } from "./ui.js";
import * as tables from "./wikitable.js";
import { linesBefore, offsetOfLine, lineEnd } from "./wikiedit.js";

const HELP = "블록을 누르거나 Enter를 누르면 그 자리에서 고칩니다. 위아래 화살표로 블록을 옮깁니다.";
const INERT = ".wk-link, .wk-tag, .md-link, a";
const PROBE = 12;   // characters before a click that are looked for in the source
let seq = 0;

const lineOf = (node) => Number(node.getAttribute("data-line"));
const endOf = (node) => Number(node.getAttribute("data-end"));
const count = (v) => linesBefore(v, v.length);
const isTable = (node) => node.classList.contains("tablecard");
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");

function labelOf(node) {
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
    "data-scroll": "wk-stage" }, help, add);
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

  // What was drawn becomes the blocks of the stage: links and boxes leave the tab order, a table gets its buttons.
  function dress() {
    for (const node of md.querySelectorAll("a, button, input, iframe, [tabindex]")) node.setAttribute("tabindex", "-1");
    for (const node of blocks()) {
      const line = lineOf(node);
      node.setAttribute("data-key", `wk-blk ${line}`);
      if (!isTable(node)) continue;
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
    const typing = held === ed.box, ringed = !!held?.matches(":focus-visible"), caret = [ed.box.selectionStart, ed.box.selectionEnd];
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
      ed.box.focus({ preventScroll: true });
      ed.box.setSelectionRange(caret[0], caret[1]);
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
    mine = { kind: "block", line, lines: count(v) };
    ed.open({ from, to }, { anchor: node, scope: "block", mono: node.classList.contains("codebox"), label: labelOf(node), caret: at });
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
  function open(line, { row = 0, col = 0, caret } = {}) {
    ed.core.later(() => {
      const was = closeNow();
      if (line > was.line) line += was.delta;
      draw();
      const node = blockAt(line);
      if (!node) return;
      if (isTable(node)) openCell(node, row, col, caret); else openBlock(node, caret);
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

  // --- keys ----------------------------------------------------------------------------------------------

  // The block next to the open one that can be typed in as a whole (tables and rules are stepped over).
  function sibling(up) {
    let node = ed.field();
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
    if (e.key !== "Tab") return false;
    const next = row * cols + col + (e.shiftKey ? -1 : 1);
    if (next >= 0 && next < rows * cols) {
      stop();
      open(table, { row: Math.floor(next / cols), col: next % cols });
    } else leaveWindow({ focusVisible: true });   // the key then moves on from the table: no trap
    return true;
  }

  // Asked by the editor before its own keys, after its IME guard.
  function windowKey(e) {
    if (!mine) return false;
    const mod = e.ctrlKey || e.metaKey;
    const stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (e.key === "Escape") { stop(); leaveWindow(); return true; }
    if (mod && !e.altKey && !e.shiftKey && e.key === "Enter") { stop(); under(); return true; }
    if (mod || e.altKey) return false;
    if (mine.kind === "cell") return cellKey(e, stop);
    if (e.shiftKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return false;
    const up = e.key === "ArrowUp", { selectionStart: s, selectionEnd: end, value } = ed.box;
    if (s !== end || s !== (up ? 0 : value.length)) return false;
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

  // Where in the source a click was: the line of the innermost drawn line, and the words before the hit.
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
    const before = text?.nodeType === 3 && node.contains(text) ? text.data.slice(Math.max(0, offset - PROBE), offset) : "";
    return (source) => {
      const start = offsetOfLine(source, rel + 1);
      const found = before ? source.indexOf(before, start) : -1;
      return found >= 0 ? found + before.length : lineEnd(source, start);
    };
  }

  // What was pressed decides, not where the button came up: the end of a composition may scroll in between.
  function pick(e, link) {
    const field = ed.field(), target = e.detail && pressed && el.contains(pressed) ? pressed : e.target;
    if (field.contains(e.target) || field.contains(target)) return;   // the open editor's own
    if (!link && target.closest("button, input, select, textarea, label")) return;   // a box, a button
    if (String(getSelection())) return;   // words are being picked up
    const node = topBlock(target);
    if (!node) { if (mine) leaveWindow({ focusVisible: false }); return; }
    if (!isTable(node)) { open(lineOf(node), { caret: probe(e, node, target) }); return; }
    const cell = target.closest("th, td");
    if (cell && !cell.contains(field)) {
      open(lineOf(node), { row: cell.parentElement.rowIndex, col: cell.cellIndex, caret: probe(e, cell, target) });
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

  ed.keys = windowKey;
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

  return {
    el, open,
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
    // Entering the view opens nothing: the block holding the caret gets the keyboard.
    focus() {
      ed.core.later(() => {
        if (mine) { ed.box.focus({ preventScroll: true }); return; }
        focusBlock(nearest(linesBefore(ed.value(), ed.box.selectionStart)));
      });
    },
    // An open cell written out as it will be saved, and opened again.
    settle() {
      if (mine?.kind !== "cell" || !ed.windowed() || !broken(ed.box.value)) return;
      const { table, row, col } = mine, caret = ed.box.selectionStart, typing = document.activeElement === ed.box;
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
      ed.keys = ed.tool = ed.outside = null;
    },
  };
}
