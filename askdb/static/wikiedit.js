// The wiki editor (design wiki editor 3): a textarea holding markdown, one function for every change, an own
// history, the IME rules of 3.3, a toolbar, the keys of 3.4, and paste/drop of images and spreadsheet grids.
// Visual editing projects one source window onto a styled paragraph or cell. The rest of the document
// waits outside it and the shared history uses whole-page offsets. Only source text is saved.
import { createVisual, sourceColor, sourceActiveColor, TEXT_COLORS } from "./wikivisual.js";
import { h, btn, openMenu, openDialog, toast } from "./ui.js";
import * as tables from "./wikitable.js";
import { docNotice, linkKey } from "./wikiview.js";
import { folderLabel, SYSTEM } from "./wikitree.js";
import { htmlToMarkdown, isProse, indented, INDENT } from "./wikimd.js";
import { KIND_WORDS, MAX_MARK_TEXT, strip as unmarked } from "./keywords.js";
import { dayNumber, dayOf } from "./schedule.js";
import { todayLocal } from "./scheduleview.js";
import { stemOf } from "./wikipath.js";
import * as mdx from "./mdx.js";

// ================================================================================================
// Core: apply(op), history, IME. Nothing below this section writes to the textarea except through it.
//
// op = {at, del, ins, before:[s,e], after:[s,e]}: at `at`, the text `del` is replaced by `ins`; `before` and
// `after` are the selection around it. Typed input has already changed the textarea: its op is found by the
// common start and end of the old and the new value and only recorded.
//
// The document is `head + box.value + tail`: head and tail are empty unless the box is narrowed to a window of it.
// History records are in document offsets; apply(op) takes box offsets, applyDoc(op) document offsets.
// ================================================================================================

const MAX_RECORDS = 500;
const MAX_BYTES = 2 * 1024 * 1024;   // of text held by the history (two bytes a character)
const MERGE_MS = 1000;
const TYPING = new Set(["insertText", "insertCompositionText", "deleteContentBackward", "deleteContentForward"]);

const sizeOf = (op) => (op.ins.length + op.del.length) * 2;
const isHigh = (code) => code >= 0xD800 && code <= 0xDBFF;
const isLow = (code) => code >= 0xDC00 && code <= 0xDFFF;

// `near`: where the change is believed to start, `kept`: how many characters at the end it is believed to leave (from
// the selection). Both are checked with one native comparison, so a long note is not walked character by character
// on every key; a wrong guess only costs that walk. The result is the same either way.
function diff(a, b, near = 0, kept = 0) {
  let start = 0;
  const most = Math.min(a.length, b.length);
  if (near > 256 && near <= most && a.startsWith(b.slice(0, near))) start = near;
  while (start < most && a.charCodeAt(start) === b.charCodeAt(start)) start++;
  if (start > 0 && isHigh(a.charCodeAt(start - 1))) start--;   // never between the halves of a pair
  let end = 0;
  if (kept > 256 && kept <= most - start && a.endsWith(b.slice(b.length - kept))) end = kept;
  while (end < most - start && a.charCodeAt(a.length - 1 - end) === b.charCodeAt(b.length - 1 - end)) end++;
  if (end > 0 && isLow(a.charCodeAt(a.length - end))) end--;
  return { at: start, del: a.slice(start, a.length - end), ins: b.slice(start, b.length - end) };
}

export function createCore(box, { changed }) {
  let undoStack = [], redoStack = [], bytes = 0;
  let baseline = box.value;     // the text as last saved
  let mirror = box.value;       // the box's text as the core last knew it
  let head = "", tail = "";     // the document around the window
  let narrowed = false;
  let composing = false;
  let before = [0, 0];          // the selection before the change in flight
  let kind = "";                // inputType of the event in flight
  let fresh = false;            // after an undo or redo the next typing starts a record of its own
  const waiting = [];           // actions that came during a composition, in order

  function record(op, typed) {
    const now = performance.now();
    const last = undoStack[undoStack.length - 1];
    redoStack = [];
    if (typed && last?.typed && !fresh && merges(last, op, now)) return;
    fresh = false;
    undoStack.push({ ...op, typed, t: now });
    bytes += sizeOf(op);
    while (undoStack.length > 1 && (undoStack.length > MAX_RECORDS || bytes > MAX_BYTES)) bytes -= sizeOf(undoStack.shift());
  }

  // Typing joins the last record when it goes on from it, the same way, within a second, on one line.
  function merges(last, op, now) {
    if (now - last.t > MERGE_MS || /\n/.test(op.ins + op.del + last.ins + last.del)) return false;
    let joined = true;
    bytes -= sizeOf(last);
    if (!op.del && !last.del && op.at === last.at + last.ins.length) last.ins += op.ins;
    else if (!op.ins && !last.ins && op.at + op.del.length === last.at) { last.at = op.at; last.del = op.del + last.del; }
    else if (!op.ins && !last.ins && op.at === last.at) last.del += op.del;
    else joined = false;
    if (joined) { last.after = op.after; last.t = now; }
    bytes += sizeOf(last);
    return joined;
  }

  const value = () => head + box.value + tail;
  const span = () => (narrowed ? { from: head.length, to: head.length + box.value.length } : null);
  const inBox = (p) => Math.max(0, Math.min(p - head.length, box.value.length));

  // The box holds the range `from..to` of the document only. No record, no `changed`: the text is the same.
  function narrow(from, to) {
    if (composing) { waiting.push(() => narrow(from, to)); return; }
    const all = value();
    head = all.slice(0, from);
    tail = all.slice(to);
    box.value = mirror = all.slice(from, to);
    narrowed = true;
    fresh = true;   // typing here never joins what was typed in another window
    box.setSelectionRange(0, 0);
  }

  function widen() {
    if (composing) { waiting.push(widen); return; }
    if (!narrowed) return;
    const off = head.length, s = box.selectionStart, e = box.selectionEnd;
    box.value = mirror = value();
    head = tail = "";
    narrowed = false;
    fresh = true;
    box.setSelectionRange(off + s, off + e);
  }

  // Whether the change of `out` into `put` at document offset `at` stays in the window. A whole block put in at an
  // edge of the window (undo of a removal) is a block of its own, not text of the open one.
  function fits(at, out, put) {
    if (!narrowed) return true;
    const from = head.length, to = from + box.value.length;
    if (at < from || at + out.length > to) return false;
    return !(!out && (at === from || at === to) && /\n[ \t]*\n/.test(put));
  }

  // Every change of the text that is not typing.
  // `join`: the change belongs to the typing before it (a table cell tidied as it closes): one undo takes both.
  function apply(op, { typed = false, widened = false, join = false, mark = null } = {}) {
    if (composing) { waiting.push(() => apply(op, { typed, widened, join, mark })); return false; }
    const { at, del, ins } = op;
    if (box.value.slice(at, at + del.length) !== del) return false;   // the text moved on: this op no longer fits
    const from = op.before || [box.selectionStart, box.selectionEnd];
    box.setRangeText(ins, at, at + del.length, "preserve");
    box.setSelectionRange(op.after[0], op.after[1]);
    mirror = box.value;
    const off = head.length, moved = ([s, e]) => [s + off, e + off];
    record({ at: at + off, del, ins, before: moved(from), after: moved(op.after), joined: join, mark }, typed);
    changed({ composing: false, scripted: true, widened });
    return true;
  }

  // A change at document offsets: inside the window it is applied there, outside it the window is given up first.
  // `mark(on)`: told when this change is taken back (false) or made again (true).
  function applyDoc(op, { join = false, mark = null } = {}) {
    if (composing) { waiting.push(() => applyDoc(op, { join, mark })); return false; }
    let widened = false;
    if (!fits(op.at, op.del, op.ins)) { widen(); widened = true; }
    if (value().slice(op.at, op.at + op.del.length) !== op.del) return false;
    const off = head.length, moved = (range) => range && [range[0] - off, range[1] - off];
    return apply({ at: op.at - off, del: op.del, ins: op.ins, before: moved(op.before), after: moved(op.after) },
      { widened, join, mark });
  }

  function step(from, to, undoing) {
    if (composing) return false;
    const rec = from.pop();
    if (!rec) return false;
    const [out, put, where] = undoing ? [rec.ins, rec.del, rec.before] : [rec.del, rec.ins, rec.after];
    let widened = false;
    if (!fits(rec.at, out, put)) { widen(); widened = true; }
    box.setRangeText(put, rec.at - head.length, rec.at - head.length + out.length, "preserve");
    box.setSelectionRange(inBox(where[0]), inBox(where[1]));
    bytes += undoing ? -sizeOf(rec) : sizeOf(rec);
    to.push(rec);
    fresh = true;
    mirror = box.value;
    rec.mark?.(!undoing);
    if (undoing ? rec.joined : from[from.length - 1]?.joined) step(from, to, undoing);
    changed({ composing: false, scripted: true, step: true, widened });
    return true;
  }

  const undo = () => step(undoStack, redoStack, true);
  const redo = () => step(redoStack, undoStack, false);

  // Typed input: the textarea is already changed.
  function commit(typed, ended = false) {
    const now = box.value;
    if (now === mirror) return;
    const op = diff(mirror, now, Math.min(before[0], box.selectionStart), now.length - Math.max(box.selectionEnd, 0));
    mirror = now;
    const off = head.length;
    record({ ...op, at: op.at + off, before: [before[0] + off, before[1] + off],
      after: [box.selectionStart + off, box.selectionEnd + off] }, typed);
    changed({ composing: false, scripted: false, ended });
  }

  // One failing action never drops the ones queued behind it (a Ctrl+S may wait there).
  const flush = () => {
    for (const run of waiting.splice(0)) {
      try { run(); } catch (error) { console.error(error); }
    }
  };

  box.addEventListener("beforeinput", (e) => {
    if (e.inputType === "historyUndo" || e.inputType === "historyRedo") {
      e.preventDefault();   // the context menu and the browser's own keys: the same history as ours
      if (e.inputType === "historyUndo") undo(); else redo();
      return;
    }
    kind = e.inputType;
    if (!composing && !e.isComposing) before = [box.selectionStart, box.selectionEnd];
  });
  box.addEventListener("compositionstart", () => {
    composing = true;
    before = [box.selectionStart, box.selectionEnd];
  });
  // While composing the text is the IME's: the dirty flag, preview and counts follow, the history waits.
  box.addEventListener("input", (e) => {
    if (composing || e.isComposing) { changed({ composing: true, scripted: false }); return; }
    commit(TYPING.has(kind));
  });
  box.addEventListener("compositionend", () => {
    composing = false;
    commit(true, true);                 // the whole composition is one record
    setTimeout(flush, 0);               // after the last input event the browser may still send
  });

  // Every change `work` makes counts as one: one undo takes them all back.
  function group(work) {
    const from = undoStack.length;
    fresh = true;
    work();
    for (const rec of undoStack.slice(from + 1)) rec.joined = true;
    fresh = true;
  }

  return {
    apply, applyDoc, undo, redo, value, narrow, widen, group,
    // the length of the whole text without copying it out of the box
    length: () => head.length + (box.textLength ?? box.value.length) + tail.length,
    window: span,
    composing: () => composing,
    dirty: () => value() !== baseline,
    markSaved: (text) => { baseline = text; changed({ composing, scripted: false }); },
    // A new text: history gone, nothing dirty.
    reset(text) {
      if (composing) { waiting.push(() => this.reset(text)); return; }
      const hadWindow = narrowed;
      head = tail = "";
      narrowed = false;
      box.value = text;
      mirror = baseline = text;
      undoStack = [];
      redoStack = [];
      bytes = 0;
      box.setSelectionRange(0, 0);
      changed({ composing: false, scripted: true, widened: hadWindow, reset: true });
    },
    // Runs `work` now, or when the composition in progress ends.
    later(work) { if (composing) waiting.push(work); else work(); },
    depth: () => undoStack.length, canRedo: () => redoStack.length > 0,
    // No record is told of undo and redo any more (the change it marked has been saved).
    unmark: () => { for (const rec of [...undoStack, ...redoStack]) rec.mark = null; },
    // The last record undone is not offered to redo (a change that was only ever a means, taken back unused).
    forget: () => { redoStack.pop(); },
  };
}

// ================================================================================================
// The editor: toolbar, keys, paste and drop, around a core.
// ================================================================================================

const MAC = /Mac|iPhone|iPad/.test(globalThis.navigator?.platform || "");
const MOD = MAC ? "Cmd" : "Ctrl";
const LIST = /^([ \t]*)(?:([-*+])|(\d{1,9})([.)]))[ \t]+(\[[ xX]\][ \t]+)?/;
const QUOTE = /^[ \t]*(?:>[ \t]?)+/;
const HEADING = /^(#{1,6})[ \t]+/;
const TASK = /^([ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\[)([ xX])(\])/;
const IMAGE_TYPE = /^image\/(?:png|jpe?g|gif|webp)$/;
const IMAGE_NAME = /\.(?:png|jpe?g|gif|webp)$/i;
const DOC_NAME = /\.html?$/i;
const isDoc = (file) => DOC_NAME.test(file.name || "") || file.type === "text/html";
const NOT_IMAGE = "그림(PNG, JPG, GIF, WebP)이나 HTML 파일만 넣을 수 있습니다.";
const NOT_MHT = " (MHT 파일은 지원하지 않습니다.)";
const MAX_IMAGES = 10;
const MODIFIERS = new Set(["Shift", "Control", "Alt", "Meta"]);
const KINDS = { term: "용어", rule: "규칙", topic: "주제", source: "자료 개요", index: "목차", note: "노트" };
const SHOWN = 8;                // rows of the link list (design 5.1)
const BAD_LABEL = /[[\]|\\#]/g;     // what cannot stand inside [[…]] as it is (replaced by a space)
const HAS_BAD = /[[\]|\\#]/;
let suggestions = 0;

const lineStart = (v, i) => (i <= 0 ? 0 : v.lastIndexOf("\n", i - 1) + 1);
export const lineEnd = (v, i) => { const k = v.indexOf("\n", i); return k < 0 ? v.length : k; };

export function linesBefore(v, pos) {
  let n = 1;
  for (let i = v.indexOf("\n"); i >= 0 && i < pos; i = v.indexOf("\n", i + 1)) n++;
  return n;
}

export function offsetOfLine(v, line) {
  let at = 0;
  for (let n = 1; n < line; n++) {
    const k = v.indexOf("\n", at);
    if (k < 0) return v.length;
    at = k + 1;
  }
  return at;
}

const isImage = (file) => IMAGE_TYPE.test(file.type) || (!file.type && IMAGE_NAME.test(file.name));
const altOf = (name) => String(name).replace(/\.[^.]*$/, "").replace(/[[\]|\\\n]/g, " ").replace(/\s+/g, " ").trim() || "그림";

// opts: {title, describedby, text, upload(file) -> Promise<{name}>, imagePath(name) -> string,
//        onChange({value, composing}), onCaret(line),
//        image?: {atCaret() -> the caret is in a picture's source, fromCaret(anchor) -> true when its card opened},
//        links?: {pages() -> listed pages, names() -> {key: rel}, ambiguous() -> [key], headings(rel) -> Promise<string[]>,
//                 make(title) -> Promise<{path, title}|null>, self() -> rel}   (the link list; absent: none)}
// The block view (wikiblocks.js) stages the editor: stage(node), open(range, how), shut(), move(anchor), and sets
// `keys(event)` and `tool(key)`, which are asked first and answer true when the key or the tool was theirs.
const DIAGRAMS = {
  flow: "flowchart TD\n  A[시작] --> B{확인?}\n  B -- 예 --> C[처리]\n  B -- 아니오 --> A",
  sequence: "sequenceDiagram\n  participant 요청자\n  participant 담당자\n  요청자->>담당자: 요청\n  담당자-->>요청자: 답변",
  boxes: "제목: 구조\n[화면] #파랑\nweb: 웹 화면\n[서버] #초록\napi: API | 요청 처리\ndb: DB\nweb -> api: 요청\napi -> db",
};
// Schedule blocks (scheduleview.js): the start of a ```kanban or ```timeline; `today` is the editor's one clock read for them.
const SCHEDULES = {
  kanban: () => "제목: 새 칸반 보드\n## 할 일\n- 새 카드\n## 진행 중\n## 완료",
  timeline: (today) => {
    const day = dayNumber(today);
    return `제목: 새 타임라인\n단위: 주\n## 1단계\n- 작업 1 ${dayOf(day)}~${dayOf(day + 6)}\n- ◆ 마일스톤 ${dayOf(day + 13)}`;
  },
};
const DIAGRAM_HELP = `\`\`\`diagram   (구조도: 상자와 화살표)
  제목: 그림 제목
  [묶음 이름] #파랑            묶음(층). 다음 [묶음]까지의 상자가 듭니다
  id: 상자 이름 | 메모 #초록    상자 (메모와 색은 선택)
  a -> b: 화살표 글             a -> b -> c, a <-> b 도 됩니다
  db: 주문 DB @데이터           모양: @판단 @데이터 @사람 @외부 @메모
  a ~> b   a ..> b              점선, 점점선
  색: #파랑 #초록 #주황 #빨강 #보라 #청록 #회색

\`\`\`mermaid
flowchart TD        (위에서 아래로. LR 은 왼쪽에서 오른쪽)
  A[상자]  B(둥근 상자)  C{갈림}  D((원))  E[[겹상자]]
  F[(데이터)]  G([사람])
  A --> B        화살표
  A --- B        선
  A -.-> B       점선
  A ==> B        굵은 선
  A -- 예 --> B  글이 붙은 화살표  (A -->|예| B 도 됩니다)
  subgraph 묶음 ... end  (한 단계)

sequenceDiagram
  participant 고객
  고객->>서버: 주문
  서버-->>고객: 확인
  Note over 서버: 재고 확인
  loop / alt / else / opt ... end

%% 로 시작하는 줄은 설명입니다.`;

function diagramHelp() {
  const dialog = openDialog({ title: "지원하는 문법", body: [h("pre", { class: "wt-preview wk-diagram-help" }, DIAGRAM_HELP)],
    footer: [btn("닫기", () => dialog.close())] });
}

export function createEditor(opts) {
  const box = h("textarea", { class: "input wk-text", spellcheck: "false", "data-key": "wk-text",
    "data-scroll": "wk-text", id: "wk-text", "aria-label": `${opts.title} 문서 내용`, "aria-describedby": opts.describedby });
  box.value = opts.text;
  const listId = `wk-suggest-${++suggestions}`;
  if (opts.links) {
    box.setAttribute("aria-autocomplete", "list");
    box.setAttribute("aria-controls", listId);
    // No aria-expanded: it is not a property of a plain textbox (and a role=combobox on a textarea is not allowed by
    // HTML-ARIA). Whether the list is open is said by the live count (`said`) and by aria-activedescendant.
  }
  const mirror = h("div", { class: "wk-mirror", "aria-hidden": "true" });
  const layer = h("div", { class: "wk-findlayer", "aria-hidden": "true", hidden: true });   // behind the text: find's hits
  let found = { ranges: [], at: -1 };
  const buttons = new Map();
  let escaped = false;          // Esc was the last key: Tab then moves on, whatever the line
  let uploading = 0;
  let seq = 0;

  let queued = false;
  const soon = () => {   // the toolbar state and the caret line once per frame, not once per key
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; refresh(); });
  };
  // --- staging (design wiki blocks 2.2) --------------------------------------------------------------------
  let staged = null;            // the node shown in the field's place; null: the editor as it always is
  let visual = null;
  let placed = null;            // while a window is open: {scope: "block"|"cell", was}
  const scope = () => (!staged ? "doc" : placed ? placed.scope : "none");
  const app = () => document.documentElement.getAttribute("data-mode") === "app";

  // The box is as high as its text: it never scrolls, the stage does.
  function autosize() {
    if (!placed || !box.isConnected || visual?.element()) return;
    const top = staged.scrollTop;
    box.style.setProperty("height", "auto");
    box.style.setProperty("height", `${box.scrollHeight}px`);
    staged.scrollTop = top;
  }

  const core = createCore(box, { changed: (info) => {
    if (placed && !placed.mono && !info.composing && !info.widened && !info.reset) visual.render();
    autosize();
    // Not when a composition ends: a press elsewhere ends it, and a scroll then would move what was pressed.
    if (info.scripted || (placed && !info.ended && document.activeElement === box)) reveal();
    soon();
    opts.onChange?.({ value: core.value(), composing: info.composing, step: !!info.step, widened: !!info.widened, reset: !!info.reset });
  } });

  // --- where the caret is ---------------------------------------------------------------------

  // The pixel row of `pos` in the textarea's own scroll space, measured in a hidden copy of its text.
  function topOf(pos) {
    mirror.style.setProperty("width", `${box.clientWidth}px`);
    const marker = h("span", null, "​");
    mirror.replaceChildren(box.value.slice(0, pos), marker);
    return { top: marker.offsetTop, left: marker.offsetLeft, height: marker.offsetHeight || 22 };
  }

  function reveal(center = false) {
    if (staged) {
      if (!placed || !box.isConnected) return;
      if (visual?.element()) {
        const caret = visual.pointOf(box.selectionEnd);
        if (!caret) return;
        const view = staged.getBoundingClientRect(), gap = 14;
        if (caret.y < view.top + gap) staged.scrollTop += caret.y - view.top - gap;
        else if (caret.y + caret.height > view.bottom - gap) staged.scrollTop += caret.y + caret.height - view.bottom + gap;
        return;
      }
      // the box's own lengths are unzoomed, the rectangles are what is on screen
      const z = opts.zoom?.() || 1, caret = topOf(box.selectionEnd), view = staged.getBoundingClientRect(), gap = 16;
      const at = box.getBoundingClientRect().top + caret.top * z, height = caret.height * z;
      if (at - gap < view.top) staged.scrollTop -= view.top - at + gap;
      else if (at + height + gap > view.bottom) staged.scrollTop += at + height + gap - view.bottom;
      return;
    }
    const { top, left, height } = topOf(box.selectionEnd);
    if (left < box.scrollLeft) box.scrollLeft = Math.max(0, left - 32);   // lines that do not wrap
    else if (left > box.scrollLeft + box.clientWidth - 32) box.scrollLeft = left - box.clientWidth + 64;
    if (center) box.scrollTop = Math.max(0, top - box.clientHeight / 4);
    else if (top < box.scrollTop) box.scrollTop = top;
    else if (top + height > box.scrollTop + box.clientHeight) box.scrollTop = top + height - box.clientHeight + height;
  }

  const caretLine = () => linesBefore(box.value, box.selectionStart);

  function refresh() {
    paintTools();
    drawSyntax?.();
    opts.onCaret?.(caretLine());
  }

  // --- changes ----------------------------------------------------------------------------------

  const here = () => [box.selectionStart, box.selectionEnd];
  const change = (at, del, ins, after) => core.apply({ at, del, ins, before: here(), after });

  // Rewrites the lines the selection touches; `edit(line, index)` returns the new line.
  function onLines(edit) {
    const v = box.value, [s, e] = here();
    const from = lineStart(v, s);
    const to = lineEnd(v, e > s && v[e - 1] === "\n" ? e - 1 : e);
    const old = v.slice(from, to);
    const text = old.split("\n").map(edit).join("\n");
    if (text === old) return;
    const grew = text.length - old.length;
    change(from, old, text, s === e ? [Math.max(from, s + grew), Math.max(from, s + grew)] : [from, from + text.length]);
  }

  const blankLine = (line) => line.trim() === "";
  const unlist = (line) => line.replace(LIST, "$1");

  function setList(type) {
    const kindOf = (line) => { const m = LIST.exec(line); return !m ? "" : m[5] ? "task" : m[2] ? "ul" : "ol"; };
    const all = [];
    const v = box.value, [s, e] = here();
    const from = lineStart(v, s), to = lineEnd(v, e > s && v[e - 1] === "\n" ? e - 1 : e);
    for (const line of v.slice(from, to).split("\n")) if (!blankLine(line)) all.push(kindOf(line));
    const off = all.length > 0 && all.every((k) => k === type);
    let n = 0;
    onLines((line) => {
      if (blankLine(line) && (s !== e || !visual?.element())) return line;
      const bare = unlist(line);
      if (off) return bare;
      const indent = /^[ \t]*/.exec(bare)[0], rest = bare.slice(indent.length);
      n += 1;
      return `${indent}${type === "ol" ? `${n}. ` : type === "task" ? "- [ ] " : "- "}${rest}`;
    });
  }

  function setQuote() {
    const v = box.value, [s, e] = here();
    const from = lineStart(v, s), to = lineEnd(v, e > s && v[e - 1] === "\n" ? e - 1 : e);
    const mine = v.slice(from, to).split("\n").filter((line) => !blankLine(line));
    const off = mine.length > 0 && mine.every((line) => QUOTE.test(line));
    onLines((line) => (blankLine(line) && (s !== e || !visual?.element()) ? line : off ? line.replace(/^([ \t]*)>[ \t]?/, "$1") : `> ${line}`));
  }

  function setHeading(level) {
    const v = box.value, [s] = here();
    const from = lineStart(v, s), to = lineEnd(v, s);
    const line = v.slice(from, to), found = HEADING.exec(line);
    const body = found ? line.slice(found[0].length) : line;
    const text = level && !(found && found[1].length === level) ? `${"#".repeat(level)} ${body}` : body;
    if (text === line) return;
    const d = text.length - line.length;
    change(from, line, text, [Math.max(from, s + d), Math.max(from, s + d)]);
  }

  // A mark just outside the selection, or at both its ends: taken off; otherwise put around it.
  function wrapState(mark) {
    const v = box.value, [s, e] = here(), n = mark.length;
    const italic = mark === "*";   // `**` is not an italic mark
    const outer = v.slice(s - n, s) === mark && v.slice(e, e + n) === mark && s >= n
      && !(italic && (v[s - n - 1] === "*" || v[e + n] === "*"));
    const sel = v.slice(s, e);
    const inner = sel.length >= 2 * n && sel.startsWith(mark) && sel.endsWith(mark) && !(italic && sel.startsWith("**"));
    return { outer, inner, sel, s, e, n };
  }

  function wrap(mark) {
    if (visual?.format(mark)) return;
    const { outer, inner, sel, s, e, n } = wrapState(mark);
    if (outer) change(s - n, mark + sel + mark, sel, [s - n, e - n]);
    else if (inner) change(s, sel, sel.slice(n, -n), [s, e - 2 * n]);
    else change(s, sel, mark + sel + mark, s === e ? [s + n, s + n] : [s + n, e + n]);
  }

  // 중요 표시 (keywords.js): the selection as `{{k:…}}`, the markers kept as text. The same kind again takes the mark
  // off, another kind changes it. A mark holds one line of at most 60 characters with no backtick and no brace.
  const MARKED = /^\{\{([a-z]):([^{}\n`]*)\}\}$/;
  function markAround() {
    const v = box.value, [s, e] = here();
    const inner = MARKED.exec(v.slice(s, e));
    if (inner) return { from: s, to: e, kind: inner[1], words: inner[2] };
    const outer = s >= 4 && v.slice(s - 4, s - 2) === "{{" && /^[a-z]$/.test(v[s - 2]) && v[s - 1] === ":" && v.startsWith("}}", e)
      && !/[{}\n`]/.test(v.slice(s, e));
    return outer ? { from: s - 4, to: e + 2, kind: v[s - 2], words: v.slice(s, e) } : null;
  }

  function markKeyword(kind) {
    const v = box.value, [s, e] = here();
    const found = markAround();
    if (found) {
      const whole = v.slice(found.from, found.to);
      if (found.kind === kind) change(found.from, whole, found.words, [found.from, found.from + found.words.length]);
      else change(found.from + 2, found.kind, kind, [s, e]);
      return;
    }
    const sel = v.slice(s, e), words = sel.trim();
    if (!words) { toast("표시할 글자를 먼저 고르세요."); return; }
    if (/[\n`{}]/.test(words) || words.length > MAX_MARK_TEXT) {
      toast(`중요 표시는 한 줄 안의 ${MAX_MARK_TEXT}자 이하에만 쓸 수 있고, \`, {, } 는 넣을 수 없습니다.`, { ms: 6000 });
      return;
    }
    const at = s + sel.indexOf(words), ins = `{{${kind}:${words}}}`;
    change(at, words, ins, [at + 4, at + 4 + words.length]);
  }

  function clearKeywords() {
    const v = box.value, [s, e] = here();
    const found = markAround();
    if (found) {
      change(found.from, v.slice(found.from, found.to), found.words, [found.from, found.from + found.words.length]);
      return;
    }
    const sel = v.slice(s, e), plain = unmarked(sel);
    if (plain === sel) { toast(sel ? "고른 글자에 중요 표시가 없습니다." : "지울 중요 표시를 먼저 고르세요."); return; }
    change(s, sel, plain, [s, s + plain.length]);
  }

  // The color menu uses the same names and marks in the source and the rendered paragraph.
  const colorNames = { red: "빨강", orange: "주황", green: "초록", blue: "파랑", purple: "보라", gray: "회색" };
  const swatch = (color) => h("span", { class: color ? "wk-swatch md-color-" + color : "wk-swatch", "aria-hidden": "true" });
  const colorSample = swatch(null);
  function selectedColor() {
    if (scope() === "none" || core.composing()) return null;
    return visual?.element() ? visual.activeColor() : sourceActiveColor(box.value, ...here());
  }

  function colorMenu(anchor) {
    const current = selectedColor();
    const choose = (color) => () => core.later(() => {
      if (scope() === "none") return;
      if (!visual.color(color)) {
        const op = sourceColor(box.value, ...here(), color);
        if (op) core.apply(op);
        else if (color && box.selectionStart === box.selectionEnd) toast("색을 바꿀 글자를 먼저 선택하세요.");
        else if (color) toast("한 줄 안에서 색을 바꿀 글자만 선택하세요.");
        else toast("기본색으로 돌릴 글자를 선택하세요.");
      }
      focusField();
      soon();
    });
    const option = (color) => ({
      label: h("span", { class: "wk-color-option" }, swatch(color), colorNames[color] || "기본색"),
      key: "wk-color-" + (color || "clear"), radio: true, checked: (current || null) === color, onSelect: choose(color),
    });
    openMenu(anchor, [...TEXT_COLORS.map(option), "sep", option(null)]);
  }

  function keywordMenu(anchor) {
    const run = (work) => () => { work(); focusField(); };
    openMenu(anchor, [
      ...["k", "n", "w", "d", "t"].map((kind) => ({ label: KIND_WORDS[kind], key: `wk-kw-${kind}`,
        hint: kind === "k" ? `${MOD}+Shift+K` : undefined, onSelect: run(() => markKeyword(kind)) })),
      "sep",
      { label: "표시 지우기", key: "wk-kw-clear", onSelect: run(clearKeywords) },
    ]);
  }

  function codeBlock() {
    const v = box.value, [s, e] = here();
    const sel = v.slice(s, e);
    const pre = s > 0 && v[s - 1] !== "\n" ? "\n" : "", post = e < v.length && v[e] !== "\n" ? "\n" : "";
    const head = pre + "```\n";
    change(s, sel, `${head}${sel}\n\`\`\`${post}`, [s + head.length, s + head.length + sel.length]);
  }

  // `text` on lines of its own: in place of a blank line, else under the line the caret is in, a blank line between
  // it and what stands around it. `pick` [from, to]: what of `text` is selected afterwards.
  function putBlock(text, pick = [text.length, text.length]) {
    const v = box.value, [s] = here();
    const from = lineStart(v, s), to = lineEnd(v, s);
    const empty = blankLine(v.slice(from, to));
    const at = empty ? from : to, end = to;
    const before = v.slice(0, at), after = v.slice(end);
    const lead = !before || /\n[ \t]*\n$/.test(before) ? "" : before.endsWith("\n") ? "\n" : "\n\n";
    const post = !after || /^\n[ \t]*\n/.test(after) ? "" : "\n";
    change(at, v.slice(at, end), `${lead}${text}${post}`, [at + lead.length + pick[0], at + lead.length + pick[1]]);
  }

  function callout() { putBlock("> [!note] 알림\n> 내용", [14, 16]); }

  // A web address as a markdown link, around the selection; the address is picked, to be typed over.
  function webLink() {
    const [s, e] = here(), sel = box.value.slice(s, e);
    const words = sel || "글";
    const at = s + words.length + 3;
    change(s, sel, `[${words}](https://)`, [at, at + 8]);
  }

  // --- the clipboard, from a menu ------------------------------------------------------------------

  // True when the selection really is on the clipboard: a cut removes nothing otherwise.
  async function copySelection() {
    const [s, e] = here();
    if (s === e) return false;
    try {
      await navigator.clipboard.writeText(box.value.slice(s, e));
      return true;
    } catch {   // e.g. a page opened by address over plain http: the keys still work
      focusField();
      box.setSelectionRange(s, e);
      toast(`브라우저가 메뉴에서의 복사를 막았습니다. ${MOD}+C (잘라내기는 ${MOD}+X)를 누르세요.`, { ms: 6000 });
      return false;
    }
  }

  async function cutSelection() {
    const [s, e] = here(), text = box.value.slice(s, e), whole = core.value();
    if (!(await copySelection())) return;
    core.later(() => {   // only the very words that were copied, and only if the text has not moved since
      if (core.value() !== whole || box.value.slice(s, e) !== text) return;
      core.apply({ at: s, del: text, ins: "", before: [s, e], after: [s, s] });
      focusField();
    });
  }

  const noPaste = () => toast(`브라우저가 메뉴에서의 붙여넣기를 막았습니다. ${MOD}+V를 누르세요.`, { ms: 6000 });

  async function pasteClipboard() {
    let text = "";
    try {
      text = await navigator.clipboard.readText();
    } catch { noPaste(); return; }
    if (!text) { noPaste(); return; }
    core.later(() => {
      if (staged && !placed) return;
      let ins = text.replace(/\r\n?/g, "\n");
      if (scope() === "cell") ins = ins.replace(/\n$/, "").replace(/[\t\n]+/g, " ");
      const [s, e] = here();
      core.apply({ at: s, del: box.value.slice(s, e), ins, before: [s, e], after: [s + ins.length, s + ins.length] });
      focusField();
    });
  }

  // A starter fence on lines of its own; the drawing follows the typing in 나란히.
  function diagram(kind) {
    const v = box.value, [s] = here();
    const at = lineEnd(v, s), sample = DIAGRAMS[kind];
    const pre = blankLine(v.slice(lineStart(v, s), at)) ? "" : "\n\n", post = at < v.length ? "\n" : "";
    const head = `${pre}\`\`\`${kind === "boxes" ? "diagram" : "mermaid"}\n`;
    change(at, "", `${head}${sample}\n\`\`\`${post}`, [at + head.length, at + head.length + sample.length]);
  }

  function schedule(kind) {
    const v = box.value, [s] = here();
    const at = lineEnd(v, s), sample = SCHEDULES[kind](opts.today?.() ?? todayLocal());
    const pre = blankLine(v.slice(lineStart(v, s), at)) ? "" : "\n\n", post = at < v.length ? "\n" : "";
    const head = `${pre}\`\`\`${kind}\n`;
    change(at, "", `${head}${sample}\n\`\`\`${post}`, [at + head.length, at + head.length + sample.length]);
  }

  let refreshing = false;
  async function refreshDiagrams() {
    if (refreshing || core.composing() || !opts.redraw.active()) return;
    if (core.window()) api.outside?.();
    const text = core.value();
    refreshing = true;
    try {
      const result = await opts.redraw.run(text);
      if (!opts.redraw.active()) return;
      if (core.composing() || core.value() !== text) {
        toast("작업 중 본문이 바뀌었습니다. 표를 확인하고 다시 시도하세요.");
        return;
      }
      if (text !== result.text) {
        const before = here().map((p) => p + (core.window()?.from || 0));
        core.applyDoc({ ...diff(text, result.text), before, after: before.map(result.move) });
      }
      toast(result.message, { ms: 8500 });
      if (box.isConnected && !box.hidden) focusField();
    } catch (error) {
      if (opts.redraw.active()) toast(error.message);
    } finally {
      refreshing = false;
    }
  }

  function diagramMenu(anchor) {
    const add = (kind) => () => { diagram(kind); focusField(); };
    openMenu(anchor, [
      ...(opts.redraw?.visible(core.value()) ? [
        { label: "표로 그림 새로 그리기", key: "wk-diagram-refresh", onSelect: refreshDiagrams }, "sep"] : []),
      { label: "순서도", key: "wk-diagram-flow", onSelect: add("flow") },
      { label: "시퀀스", key: "wk-diagram-seq", onSelect: add("sequence") },
      { label: "구조도", key: "wk-diagram-boxes", onSelect: add("boxes") },
      { label: "칸반 보드", key: "wk-diagram-kanban", onSelect: () => { schedule("kanban"); focusField(); } },
      { label: "타임라인", key: "wk-diagram-timeline", onSelect: () => { schedule("timeline"); focusField(); } },
      "sep",
      { label: "지원하는 문법", icon: "help", key: "wk-diagram-help", onSelect: diagramHelp },
    ]);
  }

  // 컴포넌트 넣기 (`.mdx` only): the snippets of mdx.js, put in the way a block is, on lines of its own.
  const snippetOf = (value) => (typeof value === "string" ? { text: value } : value || {});
  function componentMenu(anchor) {
    const items = Object.entries(mdx.SNIPPETS || {}).map(([name, value]) => ({ name, ...snippetOf(value) }))
      .filter((item) => typeof item.text === "string");
    openMenu(anchor, items.map((item) => ({ label: item.label || item.name, key: `wk-component-${item.name}`,
      onSelect: () => { insertBlock(item.text); focusField(); } })));
  }

  function insertBlock(text) {
    const v = box.value, [s, e] = here();
    // A staged paragraph excludes the surrounding newlines. Count them before adding separators.
    const doc = core.value(), off = core.window()?.from || 0;
    const before = doc.slice(0, off + s), after = doc.slice(off + e);
    const lead = before === "" || before.endsWith("\n\n") ? "" : before.endsWith("\n") ? "\n" : "\n\n";
    const body = String(text).replace(/\r\n?/g, "\n").replace(/\n+$/, "");
    const tail = !after ? "\n" : after === "\n" || after.startsWith("\n\n") ? "" : after.startsWith("\n") ? "\n" : "\n\n";
    const ins = lead + body + tail;
    const at = s + lead.length + body.length;
    change(s, v.slice(s, e), ins, [at, at]);
  }

  function rule() {
    const v = box.value, [s] = here();
    const from = lineStart(v, s), to = lineEnd(v, s);
    const empty = blankLine(v.slice(from, to));
    const at = empty ? from : to;
    const text = empty ? "---\n" : "\n\n---\n";
    change(at, "", text, [at + text.length, at + text.length]);
  }

  // `링크`: a page link, [[…]], and the list of pages to choose from.
  function link() {
    const [s, e] = here(), sel = box.value.slice(s, e);
    change(s, sel, `[[${sel}]]`, s === e ? [s + 2, s + 2] : [s + 2, e + 2]);
    core.later(() => evaluate(true));
  }

  function table(anchor) {
    const found = tables.find(box.value, box.selectionStart);
    if (found) openGrid(found); else pickTable(anchor);
  }

  // A new table of `rows` × `cols` (the head row counts) on lines of its own.
  function insertTable(rows, cols, typed = null) {
    const grid = Array.from({ length: rows }, (_, r) => Array.from({ length: cols }, (_, c) => (r ? "" : `제목 ${c + 1}`)));
    const text = tables.format(grid);
    const [head, rule] = text.split("\n");
    // in the first cell of the second row; a table of one row: its first head, picked
    const pick = rows > 1 ? [head.length + rule.length + 4, head.length + rule.length + 4] : [2, 2 + grid[0][0].length];
    core.later(() => core.group(() => {
      if (typed) dropTyped(typed);
      putBlock(text, pick);
      focusField();
      api.showAt?.((core.window()?.from || 0) + box.selectionStart);
    }));
  }

  // The size is chosen on a grid (wikimenu.js, `onPick`); without one, three columns and two rows.
  function pickTable(anchor, typed = null) {
    const done = (rows, cols) => insertTable(rows, cols, typed);
    if (api.onPick) api.onPick(anchor, done); else done(2, 3);
  }

  // The "/…" typed for a command goes, where it still stands.
  function dropTyped({ at, text }) {
    if (box.value.slice(at, at + text.length) === text) change(at, text, "", [at, at]);
  }

  function openGrid(found) {
    if (found.big) { tables.tooBig(); return; }
    tables.openTableDialog({ rows: found.rows, align: found.align, at: tables.cellAt(box.value, found, box.selectionStart), onApply: ({ rows, align }) => {
      const text = tables.format(rows, align);
      const v = box.value;
      if (v.slice(found.from, found.to) === text) { focusField(); return; }
      core.later(() => {
        // the table lines are found again: the text may have moved while the dialog was open
        const now = tables.find(box.value, Math.min(found.from, box.value.length)) || found;
        core.apply({ at: now.from, del: box.value.slice(now.from, now.to), ins: text, before: here(),
          after: [now.from + text.length, now.from + text.length] });
        focusField();
      });
    } });
  }

  // One level in or out for the lines the selection touches: a paragraph's full-width space, a list item's (and a
  // code line's) two spaces. Headings, quotes, tables and rules stay as they are.
  function indent(out) {
    const v = box.value, start = lineStart(v, box.selectionStart);
    const upto = core.value().slice(0, (core.window()?.from || 0) + start);
    let fence = (upto.match(/^ {0,3}(?:```|~~~)/gm) || []).length % 2 === 1;
    let at = start;
    onLines((line) => {
      const here_ = at;
      at += line.length + 1;
      if (/^ {0,3}(?:```|~~~)/.test(line)) { fence = !fence; return line; }
      const spaced = !out ? `  ${line}` : line.startsWith("\t") ? line.slice(1) : line.replace(/^ {1,2}/, "");
      if (fence || LIST.test(line)) return spaced;
      if (isProse(line) && !tables.find(v, here_)) return indented(line, out);
      return line;
    });
  }

  const proseHere = () => {
    const v = box.value, s = box.selectionStart, line = v.slice(lineStart(v, s), lineEnd(v, s));
    return scope() !== "cell" && isProse(line) && !fenced() && !tables.find(v, s);
  };

  // The lines the selection touches, one line up or down; false at an edge of the text box.
  function lineMove(up) {
    const v = box.value, [s, e] = here();
    const from = lineStart(v, s), to = lineEnd(v, e > s && v[e - 1] === "\n" ? e - 1 : e);
    if (up ? from === 0 : to === v.length) return false;
    const a = up ? lineStart(v, from - 1) : from, b = up ? to : lineEnd(v, to + 1);
    const own = v.slice(from, to), other = up ? v.slice(a, from - 1) : v.slice(to + 1, b);
    const shift = up ? a - from : other.length + 1;
    change(a, v.slice(a, b), up ? `${own}\n${other}` : `${other}\n${own}`, [s + shift, e + shift]);
    return true;
  }

  // --- paste and drop ------------------------------------------------------------------------------

  function takeFiles(files, fromDrop) {
    const taken = files.filter((file) => isImage(file) || isDoc(file));
    if (taken.length < files.length) toast(files.some((f) => /\.mht(?:ml)?$/i.test(f.name)) ? NOT_IMAGE + NOT_MHT : NOT_IMAGE);
    if (!taken.length) return;
    const jobs = taken.slice(0, MAX_IMAGES).map((file) => ({ file, doc: isDoc(file),
      token: `![올리는 중…](askdb-upload:${++seq}-${Date.now().toString(36)})` }));
    // a document stands in a paragraph of its own, a blank line around it; pictures a line each
    const apart = jobs.some((job) => job.doc);
    const text = jobs.map((job) => job.token).join(apart ? "\n\n" : "\n");
    core.later(() => {
      const [s, e] = here(), v = box.value;
      // a picture stands on a line of its own: a break before and after when the caret is not at a line's edge
      const inline = scope() === "cell";   // a cell is one line
      let pre = !inline && s > 0 && v[s - 1] !== "\n" ? "\n" : "", post = !inline && e < v.length && v[e] !== "\n" ? "\n" : "";
      if (apart && !inline) {
        const before = v.slice(0, s), after = v.slice(e);
        if (before && !/\n[ \t]*\n$/.test(before)) pre = before.endsWith("\n") ? "\n" : "\n\n";
        if (after && !/^\n[ \t]*\n/.test(after)) post = after.startsWith("\n") ? "\n" : "\n\n";
      }
      const end = s + pre.length + text.length;
      core.apply({ at: s, del: v.slice(s, e), ins: `${pre}${text}${post}`, before: [s, e], after: [end, end] });
    });
    let placed = 0;
    const documents = [];
    for (const job of jobs) {
      uploading += 1;
      Promise.resolve((job.doc ? opts.uploadDoc : opts.upload)(job.file)).then((reply) => {
        if (job.doc) documents.push(reply); else placed += 1;
        const name = job.doc ? altOf(job.file.name.replace(DOC_NAME, "")) : fromDrop ? altOf(job.file.name) : "붙여넣은 그림";
        swap(job.token, reply.name, name);
      }, (error) => {
        swap(job.token, null);
        toast(error?.message || NOT_IMAGE);
      }).finally(() => {
        uploading -= 1;
        if (uploading > 0) return;
        if (documents.length) toast(docNotice(documents.splice(0)), { ms: 10000 });
        else if (placed > 0) toast("그림을 넣었습니다");
        placed = 0;
      });
    }
  }

  // The placeholder becomes the picture (its alt text selected when the caret still sits there), or goes.
  function swap(token, name, alt) {
    core.later(() => {
      let at = core.value().indexOf(token);
      if (at < 0) return;
      const open = core.window();
      // The block with the placeholder was closed and another is open: the stage lets go first (which may take a
      // few characters out above the placeholder, so it is looked for again), and opens its block afterwards.
      if (open && (at < open.from || at + token.length > open.to)) {
        api.outside?.();
        at = core.value().indexOf(token);
        if (at < 0) return;
      }
      const ins = name ? `![${alt}](${opts.imagePath(name)})` : "";
      const end = at + token.length, delta = ins.length - token.length;
      const off = core.window()?.from || 0;
      const [s, e] = here().map((p) => p + off);
      const sits = s >= at && e <= end;
      const move = (p) => (p >= end ? p + delta : p > at ? at + Math.min(p - at, ins.length) : p);
      const after = !name ? [move(s), move(e)] : sits ? [at + 2, at + 2 + alt.length] : [move(s), move(e)];
      core.applyDoc({ at, del: token, ins, before: [s, e], after });
    });
  }

  function onPaste(e) {
    const data = e.clipboardData;
    if (!data || core.composing()) return;
    const files = [...(data.files || [])];
    const text = data.getData("text/plain") || "";
    if (plainAsked) { plainAsked = false; return; }   // Ctrl/Cmd+Shift+V: the browser's own plain paste
    const grid = tables.parseGrid(text);
    const sheet = tables.isSheet(text, data.getData("text/html"));
    const [ss, se] = here(), picked = box.value.slice(ss, se), url = text.trim();
    if (picked && !/[[\]\n]/.test(picked) && !/^https?:/i.test(picked) && /^https?:\/\/[^\s<>]+$/i.test(url) && !fenced()) {
      e.preventDefault();   // an address over words: the words become the link
      const to = /[()]/.test(url) ? `<${url}>` : url, ins = `[${picked}](${to})`;
      core.apply({ at: ss, del: picked, ins, before: [ss, se], after: [ss + ins.length, ss + ins.length] });
      return;
    }
    // a web page's or a word processor's headings, lists, links and tables, as markdown
    const rich = scope() !== "cell" && !fenced() && htmlToMarkdown(data.getData("text/html"), text);
    if (rich && rich !== text.trim()) { e.preventDefault(); pasteRich(text.replace(/\r\n?/g, "\n"), rich); return; }
    if (files.length && !sheet) { e.preventDefault(); takeFiles(files, false); return; }
    if (sheet && (!grid || scope() === "cell")) {   // one cell, row or column; or any of it into a table cell
      e.preventDefault();
      const cell = scope() === "cell";
      let ins = text.replace(/\r\n?/g, "\n").replace(/\n$/, "");   // a copied cell ends with a break
      if (cell) ins = ins.replace(/[\t\n]+/g, " ");   // a cell is one line
      visual.pasteText(ins);
      return;
    }
    if (scope() === "cell") return;   // a cell holds no table: the browser's own plain-text paste
    if (!grid) return;   // anything else is the browser's own plain-text paste
    e.preventDefault();
    const plain = text.replace(/\r\n?/g, "\n");
    // Two records: one undo returns the text as it came, the next restores the previous selection.
    const s = visual.pasteText(plain, true), end = s + plain.length, v = box.value;
    const md = `${s > 0 && v[s - 1] !== "\n" ? "\n" : ""}${tables.toMarkdown(grid)}${end < v.length && v[end] !== "\n" ? "\n" : ""}`;
    core.apply({ at: s, del: plain, ins: md, before: [s + plain.length, s + plain.length], after: [s + md.length, s + md.length] });
  }

  // Two records, as for a grid: the plain text as it came, then the markdown in its place; one undo gives the text.
  function pasteRich(plain, markdown) {
    const many = /\n/.test(markdown) || /^(?:#{1,6} |[-*] |\d+\. |> |\|)/.test(markdown);
    const s = visual.pasteText(plain, many), end = s + plain.length;
    const v = box.value, before = v.slice(0, s), after = v.slice(end);
    const lead = !many || !before || /\n[ \t]*\n$/.test(before) ? "" : before.endsWith("\n") ? "\n" : "\n\n";
    const post = !many || !after || /^\n[ \t]*\n/.test(after) ? "" : after.startsWith("\n") ? "\n" : "\n\n";
    const ins = `${lead}${markdown}${post}`, caret = s + lead.length + markdown.length;
    core.apply({ at: s, del: plain, ins, before: [s + plain.length, s + plain.length], after: [caret, caret] });
    if (many) api.showAt?.((core.window()?.from || 0) + caret);
  }

  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  let plainAsked = false;
  box.addEventListener("keydown", (e) => { plainAsked = e.shiftKey && (e.ctrlKey || e.metaKey) && e.code === "KeyV"; });
  box.addEventListener("paste", onPaste);
  box.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    box.classList.add("wk-dropping");
  });
  box.addEventListener("dragleave", () => box.classList.remove("wk-dropping"));
  box.addEventListener("drop", (e) => {
    box.classList.remove("wk-dropping");
    if (!hasFiles(e)) return;
    e.preventDefault();
    takeFiles([...e.dataTransfer.files], true);
  });

  const picker = h("input", { type: "file", multiple: true, hidden: true, tabindex: "-1", "aria-hidden": "true",
    accept: "image/png,image/jpeg,image/gif,image/webp,.html,.htm,text/html",
    onchange: () => { const files = [...picker.files]; picker.value = ""; if (files.length) takeFiles(files, true); } });

  // --- the list of pages for [[ (design 5.1) ---------------------------------------------------------------
  //
  // It follows the text before the caret (the query is what stands after `[[`) and writes nothing until a row is
  // accepted; a composition only changes the query (design 3.3). It never takes the focus: a press on a row is
  // kept in the textarea, and the keys are read here before the editor's own.

  const list = h("div", { class: "wk-suggest", role: "listbox", id: listId, "aria-label": "링크할 문서", hidden: true });
  const said = h("div", { class: "sr", role: "status", "aria-live": "polite" });
  let comp = null;                    // {key, rows, active, at} while the list is open
  let turn = 0;                       // a heading list that arrives late is dropped
  const headings = new Map();         // target path -> its headings (one read per opening)

  // "/" at the start of a line: what can be put there, narrowed by what is typed after it.
  const marker = (mark) => (rest, at, del) => change(at, del, `${mark}${rest}`, [at + mark.length, at + mark.length]);
  const inPlace = (run) => (rest, at, del) => core.group(() => { change(at, del, rest, [at, at]); run(); });
  const SLASH = [
    ["본문", "text p", marker("")], ["제목 1", "h1 heading", marker("# ")], ["제목 2", "h2", marker("## ")], ["제목 3", "h3", marker("### ")],
    ["글머리 목록", "ul bullet list", marker("- ")], ["번호 목록", "ol number", marker("1. ")], ["체크 목록", "todo task check 할 일", marker("- [ ] ")],
    ["인용", "quote", marker("> ")],
    ["표", "table", (rest, at, del, query) => pickTable(pointBelow(), { at: at + del.indexOf("/"), text: `/${query}` })],
    // the typed words stay picked: the picture put in takes their place, in one change
    ["그림", "image", (rest, at, del) => { box.setSelectionRange(at + del.indexOf("/"), at + del.length - rest.length); picker.click(); }],
    ["링크", "link url", inPlace(webLink)], ["위키 링크", "wiki [[", inPlace(link)],
    ["구분선", "hr rule", inPlace(() => putBlock("---"))], ["코드 블록", "code", inPlace(codeBlock)], ["콜아웃", "callout note", inPlace(callout)],
    ["순서도", "flow diagram 다이어그램", inPlace(() => diagram("flow"))], ["순서 다이어그램", "sequence 다이어그램", inPlace(() => diagram("sequence"))],
    ["칸반 보드", "kanban board 보드 일정", inPlace(() => schedule("kanban"))], ["타임라인", "timeline roadmap gantt 일정 로드맵", inPlace(() => schedule("timeline"))],
    ["날짜", "date today", inPlace(() => opts.date?.())],
  ];
  let slashed = false;   // "/" was typed: a line that merely starts with one opens nothing

  const pointBelow = () => { const p = pointOf(box.selectionStart); return { x: p.x, y: p.y + p.height + 4 }; };

  function fenced() {
    const upto = core.value().slice(0, (core.window()?.from || 0) + box.selectionStart);
    return (upto.match(/^ {0,3}(?:```|~~~)/gm) || []).length % 2 === 1;
  }

  const squash = (text) => text.toLowerCase().replace(/\s+/g, "");
  function slashRows(query) {
    const want = squash(query);
    return SLASH.filter(([label, alias]) => !want || squash(label).includes(want) || alias.split(" ").some((a) => a.startsWith(want)))
      .map(([label, , run]) => ({ title: label, meta: "", run }));
  }

  function runSlash(row, now) {
    const v = box.value, from = lineStart(v, now.caret), to = lineEnd(v, now.caret), rest = v.slice(now.caret, to);
    close();
    focusField();   // first: a command may move it on (the table's size grid)
    row.run(rest, from, v.slice(from, to), now.query);
  }

  // Where the caret stands inside an open `[[`: {mode, start, caret, query, target?} or null.
  function context() {
    const v = box.value, caret = box.selectionEnd, from = lineStart(v, caret);
    const command = scope() !== "cell" && /^[ \t]*\/([^\s/[\]]{0,12}(?: [^\s/[\]]{0,8})?)$/.exec(v.slice(from, caret));
    if (command && slashed && !fenced()) return { mode: "slash", start: caret - command[1].length, caret, query: command[1] };
    const upto = v.slice(from, caret), open = upto.lastIndexOf("[[");
    if (open < 0 || upto.length - open > 400) return null;
    const typed = upto.slice(open + 2);
    if (/[\]|[]/.test(typed)) return null;   // `]]` ends the link, `|` starts the label, `[` is not a name
    const start = from + open + 2, hash = typed.indexOf("#");
    return hash < 0 ? { mode: "page", start, caret, query: typed }
      : { mode: "heading", start: start + hash + 1, caret, target: typed.slice(0, hash).trim(), query: typed.slice(hash + 1) };
  }

  function evaluate(allowOpen) {
    if (!opts.links) return;
    const now = context();
    if (!now) { const armed = slashed && box.value[box.selectionEnd - 1] === "/"; close(); slashed = armed; return; }
    if (comp || allowOpen) show(now);
  }

  // In a cell (a table's box would clip it) and on a phone the list of a staged editor docks under the toolbar.
  function home() {
    const under = staged && (scope() === "cell" || app());
    const want = under ? dock : field;
    if (list.parentNode !== want) want.append(list);
    return under;
  }

  function close() {
    slashed = false;
    if (!comp && list.hidden) return;
    comp = null;
    turn += 1;
    headings.clear();
    list.hidden = true;
    list.replaceChildren();
    said.textContent = "";
    box.removeAttribute("aria-activedescendant");
  }

  const inTable = () => !!tables.find(box.value, box.selectionStart);

  // How the link to `page` is written: its title, or `folder/file|title` when the title is not the only one's.
  function written(page) {
    if (!HAS_BAD.test(page.title) && !opts.links.ambiguous().includes(linkKey(page.title))) return page.title;
    const bar = inTable() ? "\\|" : "|";
    return `${stemOf(page.path)}${bar}${String(page.title).replace(BAD_LABEL, " ").replace(/\s+/g, " ").trim()}`;
  }

  function pageRows(query) {
    const want = linkKey(query), found = [];
    for (const page of opts.links.pages()) {
      if (page.status === "rejected") continue;
      const stem = stemOf(page.path).split("/").pop();
      let best = -1, via = "";
      for (const name of [page.title, ...(page.aliases || []), stem]) {
        const key = linkKey(name);
        const rank = !want ? 2 : key.startsWith(want) ? 0 : key.includes(want) ? 1 : -1;
        if (rank >= 0 && (best < 0 || rank < best)) { best = rank; via = name; }
      }
      if (best >= 0) found.push({ page, rank: best, via });
    }
    found.sort((a, b) => a.rank - b.rank || (Number(b.page.changed) || 0) - (Number(a.page.changed) || 0)
      || String(a.page.title).localeCompare(String(b.page.title), "ko"));
    const rows = found.slice(0, SHOWN).map(({ page, via }) => ({ title: page.title, insert: written(page),
      meta: [via !== page.title && via !== stemOf(page.path).split("/").pop() ? `별칭 ${via}` : "",
        // a system folder is its kind; a person's folder is its path
        page.folder && !SYSTEM[page.folder.split("/")[0]] ? folderLabel(page.folder) : KINDS[page.kind]].filter(Boolean).join(" · ") }));
    const name = query.trim().replace(/\s+/g, " ");
    if (name && !opts.links.pages().some((page) => page.status !== "rejected" && linkKey(page.title) === linkKey(name))) {
      rows.push({ title: `'${name}' 새 노트 만들기`, meta: "", create: name });
    }
    return rows;
  }

  function headingRows(texts, query) {
    const want = linkKey(query);
    const found = texts.filter((text) => text && !/[[\]|\\]/.test(text))
      .map((text) => ({ text, rank: !want ? 2 : linkKey(text).startsWith(want) ? 0 : linkKey(text).includes(want) ? 1 : -1 }))
      .filter((item) => item.rank >= 0).sort((a, b) => a.rank - b.rank);
    return found.slice(0, SHOWN).map((item) => ({ title: item.text, insert: item.text, meta: "" }));
  }

  const ownHeadings = () => {
    const out = [];
    let fence = false;
    for (const line of core.value().split("\n")) {
      if (/^ {0,3}(```|~~~)/.test(line)) fence = !fence;
      const m = !fence && /^ {0,3}#{1,6}[ \t]+(.{1,200}?)(?:[ \t]+#+)?[ \t]*$/.exec(line);
      if (m) out.push(m[1].trim());
    }
    return out;
  };

  function show(now) {
    const key = `${now.mode} ${now.start} ${now.query}`;
    if (comp?.key === key) { place(); return; }
    const mine = ++turn;
    if (now.mode === "slash") { draw(now, key, slashRows(now.query)); return; }
    if (now.mode === "page") { draw(now, key, pageRows(now.query)); return; }
    const path = now.target ? opts.links.names()[linkKey(now.target)] : opts.links.self();
    if (!path) { draw(now, key, []); return; }
    const own = !now.target;
    const have = own ? Promise.resolve(ownHeadings()) : headings.get(path) || headings.set(path, Promise.resolve(opts.links.headings(path))).get(path);
    have.then((texts) => { if (mine === turn) draw(now, key, headingRows(texts || [], now.query)); },
      () => { if (mine === turn) draw(now, key, []); });
  }

  function draw(now, key, rows) {
    comp = { key, rows, active: 0, at: now.caret };
    list.setAttribute("aria-label", now.mode === "slash" ? "넣기" : "링크할 문서");
    list.replaceChildren(...rows.map((row, i) => h("div", { class: `wk-sopt${row.create ? " is-new" : ""}`, role: "option",
      id: `${listId}-${i}`, "aria-selected": String(i === 0), "data-key": `wk-suggest ${i}`,
      onpointerdown: (e) => e.preventDefault(),   // the textarea keeps the focus
      onclick: () => core.later(() => accept(i)) },
    h("span", { class: "wk-stitle" }, row.title), row.meta && h("span", { class: "wk-smeta" }, row.meta))));
    list.hidden = rows.length === 0;
    const what = now.mode === "slash" ? "넣을 것" : "링크 후보";
    said.textContent = rows.length ? `${what} ${rows.length}개` : `${what}이 없습니다`.replace("후보이", "후보가");
    if (rows.length) box.setAttribute("aria-activedescendant", `${listId}-0`); else box.removeAttribute("aria-activedescendant");
    place();
  }

  // Under the caret; on a phone, or when the caret cannot be measured, docked under the toolbar.
  function place() {
    if (!comp || list.hidden) return;
    let docked = home() || app();
    if (!docked) {
      const width = box.clientWidth;
      mirror.style.setProperty("width", `${width}px`);
      const marker = h("span", null, "​");
      mirror.replaceChildren(box.value.slice(0, comp.at), marker);
      const left = marker.offsetLeft - box.scrollLeft, top = marker.offsetTop - box.scrollTop, height = marker.offsetHeight;
      if (!width || !height || !Number.isFinite(left + top)) docked = true;
      else {
        const wide = Math.min(360, width - 8);
        list.style.setProperty("--wk-sw", `${wide}px`);
        list.style.setProperty("--wk-sx", `${Math.max(4, Math.min(left, width - wide - 4))}px`);
        list.style.setProperty("--wk-sy", `${top + height + 2}px`);
        const room = box.clientHeight - (top + height + 2);
        if (list.offsetHeight > room && top - 2 >= list.offsetHeight) list.style.setProperty("--wk-sy", `${top - list.offsetHeight - 2}px`);
      }
    }
    list.classList.toggle("docked", docked);
    if (staged && !docked) list.scrollIntoView?.({ block: "nearest" });
  }

  function pick(next) {
    if (!comp?.rows.length) return;
    comp.active = (next + comp.rows.length) % comp.rows.length;
    list.querySelectorAll("[role=option]").forEach((node, i) => node.setAttribute("aria-selected", String(i === comp.active)));
    const node = list.children[comp.active];
    box.setAttribute("aria-activedescendant", node.id);
    node.scrollIntoView({ block: "nearest" });
  }

  // Writes `text]]` where the query stands (and over a `]]` already there), as one history record.
  function insert(now, text) {
    const v = box.value, tail = v.startsWith("]]", now.caret) ? 2 : 0, body = `${text}]]`;
    close();
    core.apply({ at: now.start, del: v.slice(now.start, now.caret + tail), ins: body, before: here(),
      after: [now.start + body.length, now.start + body.length] });
  }

  function accept(i) {
    const row = comp?.rows[i], now = context();
    if (!row || !now) { close(); return; }
    if (row.run) { if (now.mode === "slash") runSlash(row, now); else close(); return; }
    if (!row.create) { insert(now, row.insert); return; }
    close();
    Promise.resolve(opts.links.make(row.create)).then((made) => {
      if (!made) return;
      core.later(() => {   // the text may have moved while the note was made: the link goes where the query still is
        const again = context();
        if (again?.mode === "page" && again.start === now.start) insert(again, made.title.replace(BAD_LABEL, " "));
      });
    });
  }

  function onSuggestKey(e) {
    if (!comp || e.isComposing || e.keyCode === 229) return;   // a composition's Enter never accepts (design 3.3)
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey;
    const take = () => { e.preventDefault(); e.stopImmediatePropagation(); };
    if (e.key === "Escape") { take(); close(); } else if (!comp.rows.length || !plain) return;
    else if (e.key === "ArrowDown") { take(); pick(comp.active + 1); }
    else if (e.key === "ArrowUp") { take(); pick(comp.active - 1); }
    else if (e.key === "Enter" || e.key === "Tab") { take(); accept(comp.active); }
  }

  if (opts.links) {
    box.addEventListener("keydown", onSuggestKey);   // before the editor's own keys below
    box.addEventListener("input", (e) => {
      if (e.data === "/") slashed = true;
      evaluate(String(e.inputType || "").startsWith("insert"));
    });
    box.addEventListener("compositionend", () => evaluate(true));
    box.addEventListener("keyup", (e) => { if (!["ArrowUp", "ArrowDown", "Enter", "Tab", "Escape"].includes(e.key) && !e.isComposing) evaluate(false); });
    box.addEventListener("pointerup", () => evaluate(false));
    box.addEventListener("blur", close);
    box.addEventListener("scroll", place);
  }

  // --- keys -------------------------------------------------------------------------------------------

  function onEnter() {
    const v = box.value, [s, e] = here();
    if (s !== e) return false;
    const from = lineStart(v, s), to = lineEnd(v, s), line = v.slice(from, to), col = s - from;
    const item = LIST.exec(line);
    const quote = !item && QUOTE.exec(line);
    const marker = item ? item[0] : quote ? quote[0] : "";
    if (!marker || col < marker.length) return false;   // inside the marker, or no list: a plain Enter
    if (s === to && line.slice(marker.length).trim() === "") {   // an empty item ends the list
      change(from, line, "", [from, from]);
      return true;
    }
    const next = item
      ? `${item[1]}${item[2] ? `${item[2]} ` : `${Number(item[3]) + 1}${item[4]} `}${item[5] ? "[ ] " : ""}`
      : quote[0].replace(/[ \t]*$/, " ");
    const { at, left, right } = visual.breakAt(s);
    const ins = left + "\n" + next + right;
    change(at, "", ins, [at + ins.length, at + ins.length]);
    return true;
  }

  function onTab(shift) {
    if (escaped) { escaped = false; return false; }
    const v = box.value, [s, e] = here();
    const multi = v.slice(s, e).includes("\n"), line = v.slice(lineStart(v, s), lineEnd(v, s));
    // no trap: focus moves (Esc, then Tab, always does)
    if (!multi && !LIST.test(line) && !(proseHere() && (!shift || line.startsWith(INDENT)))) return false;
    indent(shift);
    return true;
  }

  function onKey(e) {
    if (e.isComposing || e.keyCode === 229) {
      // the text is the IME's: nothing is done, but Ctrl+B and Ctrl+I are not the sidebar's either
      if ((e.ctrlKey || e.metaKey) && (e.code === "KeyB" || e.code === "KeyI")) e.stopPropagation();
      return;
    }
    if (api.keys?.(e)) return;
    if (!MODIFIERS.has(e.key) && e.key !== "Escape" && e.key !== "Tab") escaped = false;
    const mod = e.ctrlKey || e.metaKey;
    const stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (mod && !e.altKey) {
      // `stop` also keeps Ctrl+B from reaching the sidebar toggle of the app
      const run = e.shiftKey
        ? { Digit7: () => setList("ol"), Digit8: () => setList("ul"), Digit9: () => setList("task"), KeyZ: () => core.redo(),
          KeyK: () => markKeyword("k") }
        : { KeyB: () => wrap("**"), KeyI: () => wrap("*"), KeyK: link, KeyZ: () => core.undo(), KeyY: () => core.redo() };
      // in a cell the line tools do nothing (the key is still kept from the browser)
      if (run[e.code]) { stop(); if (!(scope() === "cell" && e.shiftKey && e.code !== "KeyZ" && e.code !== "KeyK")) run[e.code](); }
      return;
    }
    if (mod && e.altKey && !e.shiftKey) {
      const level = { Digit1: 1, Digit2: 2, Digit3: 3, Digit0: 0 }[e.code];
      if (level !== undefined) { stop(); if (scope() !== "cell") setHeading(level); }
      return;
    }
    if (e.altKey && e.shiftKey && !mod && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      stop();
      lineMove(e.key === "ArrowUp");
      return;
    }
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "Enter" && !e.shiftKey && onEnter()) e.preventDefault();
    else if (e.key === "Tab" && onTab(e.shiftKey)) e.preventDefault();
    else if (e.key === "Escape") escaped = true;
  }

  box.addEventListener("keydown", onKey);
  // "[] " at the start of a line is a checkbox (the other starts — "- ", "1. ", "# ", "> ", "---" — are markdown as typed).
  box.addEventListener("input", (e) => {
    if (e.isComposing || core.composing() || e.inputType !== "insertText" || e.data !== " " || scope() === "cell") return;
    const v = box.value, s = box.selectionStart, from = lineStart(v, s);
    const found = /^([ \t]*)(?:[-*+] )?\[ ?\] $/.exec(v.slice(from, s));
    if (!found || fenced()) return;
    const text = `${found[1]}- [ ] `;
    if (text !== found[0]) change(from, found[0], text, [from + text.length, from + text.length]);
  });
  for (const name of ["keyup", "pointerup", "focus"]) box.addEventListener(name, () => { if (!core.composing()) refresh(); });

  // --- the toolbar ---------------------------------------------------------------------------------------

  const tool = (key, label, glyph, run, extra = {}) => ({ key, label, glyph, run, ...extra });
  const press = (state) => (state ? "true" : "false");
  const TOOLS = [
    tool("undo", "실행 취소", "undo", () => core.undo(), { keys: `${MOD}+Z` }),
    tool("redo", "다시 실행", "redo", () => core.redo(), { keys: `${MOD}+Shift+Z` }),
    "sep",
    tool("block", "아래에 블록 추가", "plus", () => {}, { keys: `${MOD}+Enter`, staged: true }),   // the stage's (`tool`)
    tool("heading", "제목", "heading", (e) => headingMenu(e.currentTarget), { menu: true }),
    tool("bold", "굵게", "bold", () => wrap("**"), { keys: `${MOD}+B`, pressed: () => on("**") }),
    tool("italic", "기울임", "italic", () => wrap("*"), { keys: `${MOD}+I`, pressed: () => on("*") }),
    tool("strike", "취소선", "strike", () => wrap("~~"), { pressed: () => on("~~") }),
    tool("code", "코드", "code", () => wrap("`"), { pressed: () => on("`") }),
    tool("color", "글자색", null, (e) => colorMenu(e.currentTarget),
      { menu: true, text: h("span", { class: "wk-color-tool" }, colorSample, "글자색") }),
    tool("keyword", "중요 표시", null, (e) => keywordMenu(e.currentTarget), { menu: true, text: "A", keys: `${MOD}+Shift+K` }),
    "sep",
    tool("ul", "글머리 목록", "list", () => setList("ul"), { keys: `${MOD}+Shift+8`, pressed: () => kindHere() === "ul" }),
    tool("ol", "번호 목록", "list-ol", () => setList("ol"), { keys: `${MOD}+Shift+7`, pressed: () => kindHere() === "ol" }),
    tool("task", "체크 목록", "list-check", () => setList("task"), { keys: `${MOD}+Shift+9`, pressed: () => kindHere() === "task" }),
    tool("quote", "인용", "quote", setQuote, { pressed: () => QUOTE.test(lineHere()) }),
    tool("indent", "들여쓰기", "indent", () => indent(false), { keys: "Tab" }),
    tool("outdent", "내어쓰기", "outdent", () => indent(true), { keys: "Shift+Tab" }),
    "sep",
    tool("link", "링크", "link", link, { keys: `${MOD}+K` }),
    // with the caret in a picture's source the tool opens that picture's card, else the file picker
    tool("image", "그림", "image", () => { if (!opts.image?.fromCaret(el)) picker.click(); }),
    tool("table", "표", "table", (e) => table(e.currentTarget), { pressed: () => !!tables.find(box.value, box.selectionStart) }),
    tool("codeblock", "코드 블록", "codeblock", codeBlock),
    tool("diagram", "다이어그램", "diagram", (e) => diagramMenu(e.currentTarget), { menu: true }),
    tool("rule", "구분선", "rule", rule),
    ...(opts.mdx ? [tool("component", "컴포넌트 넣기", null, (e) => componentMenu(e.currentTarget), { menu: true, text: "컴포넌트" })] : []),
  ];

  const lineHere = () => { const v = box.value; return v.slice(lineStart(v, box.selectionStart), lineEnd(v, box.selectionStart)); };
  const kindHere = () => { const m = LIST.exec(lineHere()); return !m ? "" : m[5] ? "task" : m[2] ? "ul" : "ol"; };
  const on = (mark) => {
    if (visual?.element()) return visual.marked(mark);
    const t = wrapState(mark);
    return t.outer || t.inner;
  };

  function headingMenu(anchor) {
    const now = HEADING.exec(lineHere())?.[1].length || 0;
    const choose = (level) => () => { setHeading(level); focusField(); };
    openMenu(anchor, [
      ...[1, 2, 3].map((n) => ({ label: `제목 ${n}`, hint: `${MOD}+Alt+${n}`, radio: true, checked: now === n, onSelect: choose(n) })),
      { label: "본문", hint: `${MOD}+Alt+0`, radio: true, checked: now === 0 || now > 3, onSelect: choose(0) },
    ]);
  }

  // Which tools work where (design wiki blocks 2.2): with no window open only the history; a cell has no line tools.
  const ALLOWED = { none: ["undo", "redo"], cell: ["bold", "italic", "strike", "code", "color", "keyword", "link", "image", "table", "undo", "redo"] };
  const allowed = (key) => {
    if (key === "undo") return core.depth() > 0;
    if (key === "redo") return core.canRedo();
    return ALLOWED[scope()]?.includes(key) ?? true;
  };

  function paintTools() {
    for (const item of TOOLS) {
      if (item === "sep") continue;
      const button = buttons.get(item.key);
      if (!button) continue;
      const ok = allowed(item.key);
      if (ok) button.removeAttribute("aria-disabled"); else button.setAttribute("aria-disabled", "true");
      if (item.key === "color") {
        const color = ok && selectedColor();
        colorSample.className = color ? "wk-swatch md-color-" + color : "wk-swatch";
        const current = colorNames[color] || "기본색";
        button.setAttribute("aria-description", current);
        button.setAttribute("data-tip", "글자색 · " + current);
      }
      if (item.key === "image" && opts.image) {
        const word = opts.image.atCaret() ? "그림 고치기" : "그림";
        button.setAttribute("aria-label", word);
        button.setAttribute("data-tip", word);
      }
      if (item.pressed) button.setAttribute("aria-pressed", press(ok && scope() !== "none" && item.pressed()));
    }
  }

  function use(item, target) {
    visual?.capture();
    if (!allowed(item.key) || api.tool?.(item.key)) return;
    item.run(target);
  }

  const seps = [];
  const toolbar = h("div", { class: "wk-toolbar", role: "toolbar", "aria-label": "서식", "aria-controls": "wk-text" },
    TOOLS.map((item) => {
      if (item === "sep") {
        const sep = h("span", { class: "wk-tsep", role: "separator", "aria-orientation": "vertical" });
        seps.push(sep);
        return sep;
      }
      const tip = item.keys ? `${item.label} (${item.keys})` : item.label;
      const button = item.menu
        ? btn(item.text || "", (e) => { const target = { currentTarget: e.currentTarget }; core.later(() => use(item, target)); }, { kind: "quiet small wk-tbtn", glyph: item.glyph, menu: true,
          attrs: { "aria-label": item.label, "data-tip": tip, "data-key": `wk-tool ${item.key}`, tabindex: "-1" } })
        : btn(null, (e) => { const target = { currentTarget: e.currentTarget }; core.later(() => use(item, target)); }, { kind: "quiet iconbtn small wk-tbtn", glyph: item.glyph,
          attrs: { "aria-label": item.label, "data-tip": tip, "data-key": `wk-tool ${item.key}`, tabindex: "-1",
            "aria-pressed": item.pressed ? "false" : null, "aria-keyshortcuts": item.keys ? item.keys.replace("Cmd", "Meta") : null } });
      if (item.staged) button.hidden = true;
      buttons.set(item.key, button);
      return button;
    }));
  // 더 보기: on a desktop the tools that do not fit in the one row are listed here (on a phone the row scrolls sideways).
  const more = btn(null, () => core.later(() => moreMenu(more)), { kind: "quiet iconbtn small wk-tbtn wk-tmore", glyph: "more",
    attrs: { "aria-label": "도구 더 보기", "aria-haspopup": "menu", "data-tip": "도구 더 보기", "data-key": "wk-tool more", tabindex: "-1" } });
  more.hidden = true;
  toolbar.append(more);
  const stops = () => [...buttons.values(), more].filter((button) => !button.hidden);
  const rove = (button) => { for (const other of [...buttons.values(), more]) other.setAttribute("tabindex", other === button ? "0" : "-1"); };
  rove(buttons.get("heading"));

  function moreMenu(anchor) {
    const hidden = TOOLS.filter((item) => item !== "sep" && buttons.get(item.key)?.hidden && (!item.staged || staged));
    openMenu(anchor, hidden.map((item) => ({
      label: item.label, hint: item.keys, icon: item.glyph, key: `wk-more ${item.key}`,
      check: !!item.pressed, checked: !!item.pressed?.(), disabled: !allowed(item.key),
      onSelect: () => core.later(() => {
        use(item, { currentTarget: anchor });
        if ((!staged || placed) && !item.menu && !["image", "table"].includes(item.key)) focusField();
      }),
    })));
  }

  // The tools that fit stay in the row, in order; the rest (from the end) go to 더 보기. A separator shows only
  // between two shown tools.
  let fitting = false;
  function fit() {
    if (fitting) return;
    fitting = true;
    try {
      for (const item of TOOLS) if (item.staged && !staged) buttons.get(item.key).hidden = true;
      const tools = TOOLS.filter((item) => item !== "sep" && (!item.staged || staged)).map((item) => buttons.get(item.key));
      const show = (count) => {
        tools.forEach((button, i) => { button.hidden = i >= count; });
        more.hidden = count >= tools.length;
        let seen = false, pending = null;
        for (const node of toolbar.children) {
          if (node.classList.contains("wk-tsep")) { node.hidden = true; pending = node; continue; }
          if (node === more || node.hidden) continue;
          if (pending && seen) pending.hidden = false;
          pending = null;
          seen = true;
        }
      };
      show(tools.length);
      if (document.documentElement.getAttribute("data-mode") !== "app" && toolbar.clientWidth > 0) {
        for (let count = tools.length - 1; count > 0 && toolbar.scrollWidth - toolbar.clientWidth > 1; count--) show(count);
      }
      const now = stops();
      if (!now.some((button) => button.getAttribute("tabindex") === "0")) rove(now[0]);
    } finally { fitting = false; }
    edge();
  }
  // A press keeps the textarea's focus (and a composition in progress); a click then waits for compositionend.
  toolbar.addEventListener("pointerdown", (e) => { if (e.target.closest("button")) e.preventDefault(); });
  toolbar.addEventListener("focusin", (e) => {
    if (!stops().includes(e.target)) return;
    rove(e.target);
    e.target.scrollIntoView?.({ block: "nearest", inline: "nearest" });  // roving focus keeps the button in sight
  });
  // The fade at the right edge shows only while there is more to scroll to.
  function edge() {
    const beyond = toolbar.scrollWidth - toolbar.clientWidth - toolbar.scrollLeft > 1;
    if (toolbar.hasAttribute("data-more") !== beyond) toolbar.toggleAttribute("data-more", beyond);
  }
  toolbar.addEventListener("scroll", edge, { passive: true });
  let lastWidth = -1;
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => {
      const width = toolbar.clientWidth;
      if (width !== lastWidth) { lastWidth = width; fit(); } else edge();
    }).observe(toolbar);
  }
  toolbar.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const all = stops();
    const at = all.indexOf(document.activeElement);
    if (at < 0) return;
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    all[(to + all.length) % all.length].focus();
  });
  // After a toolbar action by the keyboard the focus goes back to the text.
  toolbar.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (button && e.detail === 0 && button !== more && button.getAttribute("aria-expanded") !== "true" && button.dataset.key !== "wk-tool image"
      && button.getAttribute("aria-disabled") !== "true" && (!staged || placed)) {
      focusField();
    }
  });

  // `.mdx`: the source coloured from mdx.tokens, in a layer under the text (the text itself is then transparent, the
  // caret is not). Off while an IME composition is open, in a staged window and above SYNTAX_MAX characters.
  const syntax = opts.mdx ? h("pre", { class: "wk-synlayer", "aria-hidden": "true", hidden: true }) : null;
  const SYNTAX_MAX = 200_000, TOKEN_KINDS = new Set(["tag", "attr", "string", "expr", "comment", "esm", "fence"]);
  function drawSyntax() {
    if (!syntax) return;
    const value = box.value;
    const off = !!staged || core.composing() || value.length > SYNTAX_MAX;
    box.toggleAttribute("data-syntax", !off);
    syntax.hidden = off;
    if (off) { syntax.replaceChildren(); return; }
    syntax.style.setProperty("width", `${box.clientWidth}px`);
    syntax.style.setProperty("height", `${box.clientHeight}px`);
    let marks = [];
    try { marks = mdx.tokens(value) || []; } catch { marks = []; }
    const parts = [];
    let from = 0;
    for (const [start, end, kind] of marks) {
      if (!(start >= from && end > start && end <= value.length) || !TOKEN_KINDS.has(kind)) continue;
      parts.push(value.slice(from, start), h("span", { class: `wk-tok wk-tok-${kind}` }, value.slice(start, end)));
      from = end;
    }
    syntax.replaceChildren(...parts, `${value.slice(from)}\n `);
    syntax.scrollTop = box.scrollTop;
    syntax.scrollLeft = box.scrollLeft;
  }
  if (syntax) {
    box.addEventListener("scroll", () => { syntax.scrollTop = box.scrollTop; syntax.scrollLeft = box.scrollLeft; });
    box.addEventListener("compositionstart", () => { box.removeAttribute("data-syntax"); syntax.hidden = true; });
    box.addEventListener("compositionend", () => setTimeout(drawSyntax, 0));
  }
  const field = h("div", { class: "wk-editor" }, syntax, layer, box, mirror, opts.links && list, opts.links && said);

  const focusField = () => visual.focus();
  visual = createVisual({
    box, field, core, toolbar, scope, refresh: soon, close, wrap, mdx: !!opts.mdx,
    key(e) {
      plainAsked = e.shiftKey && (e.ctrlKey || e.metaKey) && e.code === "KeyV";
      if (opts.links) onSuggestKey(e);
      if (!e.defaultPrevented) onKey(e);
    },
    paste: onPaste,
    suggest(text) {
      // Also run the normal slash, link and checkbox recognisers. The core already recorded the edit.
      box.dispatchEvent(new InputEvent("input", { data: text, inputType: text ? "insertText" : "deleteContentBackward" }));
    },
  });

  // The hits of find, drawn under the text (the box keeps its selection to itself while it has not the keyboard).
  function drawFound() {
    const { ranges, at } = found, value = box.value;
    layer.hidden = !ranges.length || !!staged;
    if (layer.hidden) { layer.replaceChildren(); return; }
    layer.style.setProperty("width", `${box.clientWidth}px`);
    layer.style.setProperty("height", `${box.clientHeight}px`);
    const parts = [];
    let from = 0;
    ranges.forEach(([start, end], i) => {
      parts.push(value.slice(from, start), h("mark", { class: i === at ? "now" : null }, value.slice(start, end)));
      from = end;
    });
    layer.replaceChildren(...parts, `${value.slice(from)}\n `);
    followFound();
  }
  const followFound = () => { layer.scrollTop = box.scrollTop; layer.scrollLeft = box.scrollLeft; };
  box.addEventListener("scroll", followFound);
  box.addEventListener("select", soon);
  const dock = h("div", { class: "wk-dock" });   // a row of no height under the toolbar, for the docked link list
  const el = h("div", { class: "wk-ed" }, toolbar, dock, field, picker);
  refresh();

  // --- staging: the field leaves the editor for a place in the page, and comes back -------------------------
  function park() {
    if (!placed) return;
    close();
    visual.detach();
    placed = null;
    el.insertBefore(field, picker);
    field.hidden = true;
    box.style.removeProperty("height");
    box.removeAttribute("data-scope");
    box.removeAttribute("data-mono");
    box.setAttribute("aria-label", `${opts.title} 문서 내용`);
    paintTools();
  }

  function stage(node) {
    if (node) {
      if (staged === node) return;
      staged = node;
      el.classList.add("staged");
      el.insertBefore(node, field);
      field.hidden = true;
      box.rows = 1;
    } else {
      if (!staged) return;
      shut();
      staged.remove();
      staged = null;
      el.classList.remove("staged");
      field.hidden = false;
      box.removeAttribute("rows");
      if (opts.links) field.append(list);
    }
    drawSyntax();
    paintTools();
    lastWidth = -1;
    fit();
  }

  // The window `from..to` of the document, in the place of `anchor` (staged only).
  function open({ from, to }, { anchor, scope: kind, mono = false, label, caret = 0 }) {
    if (!staged || core.composing()) return;
    park();
    core.narrow(from, to);
    placed = { scope: kind, was: box.value, mono };
    box.setAttribute("aria-label", label);
    box.setAttribute("data-scope", kind);
    box.toggleAttribute("data-mono", mono);
    field.hidden = false;
    anchor.replaceWith(field);
    const at = Math.max(0, Math.min(caret, box.value.length));
    box.setSelectionRange(at, at);
    if (!mono) visual.render(true);
    autosize();
    focusField();
    if (app()) field.scrollIntoView?.({ block: "nearest" });
    reveal();
    paintTools();
    soon();
  }

  // The open field into another place (the page around it was drawn again).
  function move(anchor) {
    if (!placed) return;
    field.hidden = false;
    anchor.replaceWith(field);
    autosize();
  }

  // Closes the window: {from, to, was, now} of the document, or null when there is none.
  function shut() {
    visual.capture();
    const range = core.window();
    const done = range && placed ? { ...range, was: placed.was, now: box.value } : null;
    core.widen();
    park();
    return done;
  }

  if (typeof ResizeObserver === "function") {
    let wide = 0;
    new ResizeObserver(() => {
      if (field.clientWidth !== wide) { wide = field.clientWidth; autosize(); drawSyntax(); }
      if (found.ranges.length) drawFound();
    }).observe(field);
  }

  // Where the character at box offset `pos` stands on the screen: {x, y (its top), height}.
  function pointOf(pos) {
    const rich = visual?.pointOf(pos);
    if (rich) return rich;
    const z = opts.zoom?.() || 1, at = topOf(pos), rect = box.getBoundingClientRect();
    return { x: rect.left + (at.left - box.scrollLeft) * z, y: rect.top + (at.top - box.scrollTop) * z, height: at.height * z };
  }

  // A row or column change of the table at the caret (the block view does it its own way, `onTable`).
  function tableChange(kind) {
    if (api.onTable?.(kind)) return true;
    const found = tables.change(box.value, box.selectionStart, kind);
    if (!found) return false;
    core.apply({ at: found.from, del: box.value.slice(found.from, found.to), ins: found.text, before: here(),
      after: [found.caret, found.caret] });
    focusField();
    return true;
  }

  const cmd = {
    bold: () => wrap("**"), italic: () => wrap("*"), strike: () => wrap("~~"), mark: () => wrap("=="), code: () => wrap("`"),
    keyword: markKeyword, unkeyword: clearKeywords,
    marked: (mark) => on(mark), heading: setHeading, list: setList, quote: setQuote,
    link: link, weblink: webLink, image: () => picker.click(), codeblock: codeBlock, diagram: (kind) => diagram(kind), schedule: (kind) => schedule(kind),
    rule: () => putBlock("---"), callout, date: () => opts.date?.(), put: putBlock,
    table: pickTable,
    indent: () => indent(false), outdent: () => indent(true),
    cut: cutSelection, copy: copySelection, paste: pasteClipboard, diagramHelp,
  };

  const api = {
    el, box, core, cmd, pointOf, tableChange, onTable: null, onPick: null, showAt: null, lineMove,
    keys: null, tool: null, outside: null,
    stage, open, shut, move, scope,
    visual: visual.element, atEdge: visual.atEdge, breakAt: visual.breakAt, capture: visual.capture, selectText: visual.selectText, visibleText: visual.text,
    windowed: () => core.window(),
    field: () => field,
    takeFiles,
    // The table at the document offset `offset`, in the dialog (no window open).
    tableAt(offset) {
      const found = tables.find(box.value, offset);
      if (!found) return;
      box.setSelectionRange(offset, offset);
      openGrid(found);
    },
    // After the block view: the caret where it was, in sight.
    show: () => { focusField(); reveal(true); refresh(); },
    value: () => core.value(),
    dirty: () => core.dirty(),
    markSaved: (text) => core.markSaved(text),
    reset: (text) => core.reset(text),
    focus: focusField,
    fit,
    caretLine,
    // Where the caret stands, in the document's lines and columns (UTF-16 units, as Notepad counts); null when no
    // text box holds it (the block view with no block open).
    caret() {
      if (staged && !placed) return null;
      const value = core.value(), off = core.window()?.from || 0;
      const at = off + (box.selectionDirection === "backward" ? box.selectionStart : box.selectionEnd);
      return { line: linesBefore(value, at), col: at - (at ? value.lastIndexOf("\n", at - 1) : -1),
        selected: box.selectionEnd - box.selectionStart };
    },
    // Text put where the caret is, as one change.
    insert(text) {
      core.later(() => {
        if (staged && !placed) return;
        const [s, e] = here();
        change(s, box.value.slice(s, e), text, [s + text.length, s + text.length]);
        focusField();
      });
    },
    setWrap(on) {
      el.classList.toggle("nowrap", !on);
      if (on) box.scrollLeft = 0;
      if (found.ranges.length) drawFound();
    },
    findLayer(ranges, at) { found = { ranges, at }; drawFound(); },
    reveal: (center) => reveal(center),
    uploading: () => uploading,
    // The caret on the start of a source line, shown near the top (a click in the preview, a heading).
    gotoLine(line) {
      const at = offsetOfLine(box.value, line);
      focusField();
      box.setSelectionRange(at, at);
      reveal(true);
      refresh();
    },
    // A box ticked in the preview: the same change as typing it.
    toggleTask(line) {
      const v = box.value, from = offsetOfLine(v, line);
      const found = TASK.exec(v.slice(from, lineEnd(v, from)));
      if (!found) return;
      const at = from + found[1].length, now = here();
      core.apply({ at, del: found[2], ins: found[2] === " " ? "x" : " ", before: now, after: now });
    },
  };
  return api;
}
