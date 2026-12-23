// The live surface for one paragraph, heading, list, quotation or table cell. Source offsets,
// history, saving and undo all belong to the same editor used for code and split editing.
import { h, toast } from "./ui.js";
import { project, TEXT_COLORS } from "./wikirichtext.js";
import { tokens as mdxTokens } from "./mdx.js";
export { TEXT_COLORS };

const formats = { formatBold: "**", formatItalic: "*", formatStrikeThrough: "~~" };
const segmenter = typeof Intl.Segmenter === "function" ? new Intl.Segmenter(undefined, { granularity: "grapheme" }) : null;

// Source and visual editing use the very same delimiter positions, including for nested emphasis.
// In a source window inspect only the current line, not the whole note on every selection change.
function sourceMarks(value, s, e, colorsOnly = false) {
  const first = s ? value.lastIndexOf("\n", s - 1) + 1 : 0;
  const next = value.indexOf("\n", e);
  const line = value.slice(first, next < 0 ? value.length : next);
  if (colorsOnly && !line.includes(":color[")) return [];
  const parsed = project(line, { cell: true });
  return parsed?.marks.map(({ from, start, end, to, ...rest }) =>
    ({ from: first + from, start: first + start, end: first + end, to: first + to, ...rest }));
}

function coveringColor(marks, s, e) {
  return marks?.find((m) => m.color && ((m.start <= s && m.end >= e) || (m.from === s && m.to === e)));
}

export function sourceActiveColor(value, s, e) {
  return coveringColor(sourceMarks(value, s, e, true), s, e)?.color || null;
}

function colored(text, color) {
  return color && text ? ":color[" + text + "](" + color + ")" : text;
}

export function sourceColor(value, s, e, color, marks = sourceMarks(value, s, e)) {
  if ((color && !TEXT_COLORS.includes(color)) || !marks || value.slice(s, e).includes("\n")) return null;
  const before = [s, e];
  const active = coveringColor(marks, s, e);
  for (const m of marks) {
    if ([s, e].some((p) => (m.from < p && p < m.start) || (m.end < p && p < m.to))) return null;
  }
  if (s === e && !active) {
    if (!color) return null;
    return { at: s, del: "", ins: ":color[](" + color + ")", before, after: [s + 7, s + 7] };
  }
  // Grow a complete inner mark to include its delimiters before splitting the enclosing color.
  for (const m of marks) {
    if (s === m.start && e >= m.end) s = m.from;
    if (e === m.end && s <= m.from) e = m.to;
  }
  if (active && s === e) {
    const pos = active.from + (color ? 7 : 0) + s - active.start;
    return { at: active.from, del: value.slice(active.from, active.to),
      ins: colored(value.slice(active.start, active.end), color), before, after: [pos, pos] };
  }
  const overlap = marks.filter((m) => m.color && m.end > s && m.start < e);
  if (!color && !overlap.length) return null;
  // Split at crossed delimiters, never inside one. In particular, coloring one syllable
  // of an already colored bold word must keep both sides bold without nesting colors.
  let a = s, b = e;
  const edges = [{ from: s, to: s }, { from: e, to: e }];
  for (const m of marks) {
    if (m.end <= s || m.start >= e) continue;
    if (m.color) {
      a = Math.min(a, m.from);
      b = Math.max(b, m.to);
      edges.push({ from: m.from, to: m.start, open: m.color }, { from: m.end, to: m.to, close: true });
    } else if (m.from < s || m.to > e) {
      edges.push({ from: m.from, to: m.start }, { from: m.end, to: m.to });
    }
  }
  const colors = [];
  let pos = a, ins = "", start, end;
  edges.push({ from: b, to: b });
  for (const edge of edges.sort((x, y) => x.from - y.from || x.to - y.to)) {
    if (edge.from < pos || edge.to > b) continue;
    if (edge.from > pos) {
      const selected = pos >= s && pos < e;
      const body = value.slice(pos, edge.from);
      if (selected) {
        start ??= a + ins.length + (color ? 7 : 0);
        end = a + ins.length + (color ? 7 : 0) + body.length;
      }
      ins += colored(body, selected ? color : colors.at(-1));
    }
    if (edge.open) colors.push(edge.open);
    else if (edge.close) colors.pop();
    else ins += value.slice(edge.from, edge.to);
    pos = edge.to;
  }
  if (start == null) return null;
  return { at: a, del: value.slice(a, b), ins, before, after: [start, end] };
}

// When a selection crosses the edge of a formatted span, a replacement must not strand a delimiter.
// Keep the untouched fragment formatted. Whole tokens disappear when their last letter is deleted.
export function replaceSpan(value, marks, from, to, text) {
  let a = from, b = to, left = "", right = "";
  if (from !== to) {
    for (const m of [...marks].sort((x, y) => (x.to - x.from) - (y.to - y.from))) {
      if (a >= m.end || b <= m.start) continue;
      if (a <= m.start && b >= m.end && !(text && a === m.start && b === m.end)) {
        a = Math.min(a, m.from);
        b = Math.max(b, m.to);
      } else if (a >= m.start && b > m.end) {
        left += value.slice(m.end, m.to);
      } else if (a < m.start && b <= m.end) {
        right = value.slice(m.from, m.start) + right;
      }
    }
  }
  const at = a + left.length + text.length;
  return { at: a, del: value.slice(a, b), ins: left + text + right, before: [from, to], after: [at, at] };
}

function nextGrapheme(text, at, back) {
  const i = back ? at - 1 : at;
  if (i < 0 || i >= text.length) return at;
  if (segmenter) {
    const s = segmenter.segment(text).containing(i);
    if (s) return back ? s.index : s.index + s.segment.length;
  }
  const half = text.charCodeAt(i);
  return back ? at - (half >= 0xdc00 && half <= 0xdfff ? 2 : 1) : at + (half >= 0xd800 && half <= 0xdbff ? 2 : 1);
}

export function createVisual({ box, field, core, toolbar, scope, key, paste, suggest, refresh, wrap, close, mdx = false }) {
  // Even a browser-native paste can only supply text. Rich fragments are read by the existing
  // clipboard-to-Markdown converter, never attached to the page.
  const body = h("div", { class: "wk-rich-body", contenteditable: "plaintext-only", "data-key": "wk-visual",
    spellcheck: "true", role: "textbox", "aria-multiline": "true", dir: "auto" });
  let map = null, source = null, ime = null, pending = null;
  const focused = () => document.activeElement === body;
  const has = (node) => !!node && body.contains(node);
  const here = () => [box.selectionStart, box.selectionEnd];
  const cell = () => scope() === "cell";

  function position(node, offset, visible = false) {
    if (!map || !has(node)) return null;
    if (node === body) {
      node = map.node;
      offset = offset ? node.childNodes.length : 0;
    }
    return visible ? map.toText(node, offset) : map.toSource(node, offset);
  }

  function capture() {
    if (!map || ime || core.composing() || source !== box.value) return;
    const sel = getSelection();
    if (!sel?.rangeCount || !has(sel.anchorNode) || !has(sel.focusNode)) return;
    const r = sel.getRangeAt(0);
    let s = position(r.startContainer, r.startOffset), e = position(r.endContainer, r.endOffset);
    if (s === null || e === null) return;
    if (r.collapsed) s = e = map.entry(s);
    // Keep a source caret just outside a delimiter when it shares a screen position
    // with the last character inside it.
    if (r.collapsed && box.selectionStart === box.selectionEnd) {
      const p = map.point(box.selectionStart);
      if (p && p.node === r.startContainer && p.offset === r.startOffset) return;
    }
    if (s !== box.selectionStart || e !== box.selectionEnd) {
      box.setSelectionRange(Math.min(s, e), Math.max(s, e), sel.anchorNode === r.endContainer &&
        sel.anchorOffset === r.endOffset ? "backward" : "forward");
      pending = null;
      refresh();
    }
  }

  function select(s, e = s) {
    if (map && s === e) s = e = map.entry(s);
    box.setSelectionRange(s, e);
    if (map && !ime) map.select(s, e);
  }

  function focus() {
    if (!map) { box.focus({ preventScroll: true }); return; }
    const range = here();
    body.focus({ preventScroll: true });
    if (!ime) select(...range);
  }

  function detach() {
    document.removeEventListener("selectionchange", capture);
    map = source = pending = null;
    body.remove();
    body.replaceChildren();
    field.classList.remove("wk-rich-active");
    box.hidden = false;
    toolbar.setAttribute("aria-controls", box.id);
  }

  function render(force = false) {
    if (ime || !core.window() || (!force && source === box.value)) return;
    const keep = focused() || document.activeElement === box;
    const [s, e] = here();
    const opaque = mdx && /[<{]|^(?:import|export)\b/m.test(box.value) &&
      mdxTokens(box.value).some(([, , kind]) => kind !== "fence");
    const next = !opaque && project(box.value, { cell: cell(), caret: s });
    if (!next || body.contentEditable !== "plaintext-only") {
      detach();
      if (keep) focus();
      return;
    }
    source = box.value;
    map = next;
    pending = null;
    body.id = "wk-visual";
    body.setAttribute("aria-label", box.getAttribute("aria-label"));
    body.setAttribute("aria-multiline", String(!cell()));
    toolbar.setAttribute("aria-controls", body.id);
    if (!body.parentNode) field.prepend(body);
    field.classList.add("wk-rich-active");
    box.hidden = true;
    body.replaceChildren(map.node);
    if (keep) {
      body.focus({ preventScroll: true });
      select(s, e);
    }
  }

  function pointOf(pos) {
    const p = map?.point(pos);
    if (!p || !has(p.node)) return null;
    const range = document.createRange();
    range.setStart(p.node, p.offset);
    range.collapse(true);
    const rect = range.getClientRects()[0] || body.getBoundingClientRect();
    return { x: rect.left, y: rect.top, height: rect.height };
  }

  function current(mark) {
    if (!map) return null;
    const [a, b] = here();
    return map.marks.find((m) => m.mark === mark && m.start <= a && m.end >= b) || null;
  }

  function activeColor() {
    return pending?.color || current("color")?.color || null;
  }

  function color(name) {
    if (!map) return false;
    if (name && !TEXT_COLORS.includes(name)) return true;
    const [s, e] = here(), v = box.value;
    const active = current("color");
    if (s === e && (!active || s === active.end || s === active.start)) {
      if (active && name !== active.color) select(s === active.end ? active.to : active.from);
      pending ||= new Set();
      pending.color = name && name !== active?.color ? name : null;
      refresh();
      return true;
    }
    const op = sourceColor(v, s, e, name, map.marks);
    if (op) {
      const next = project(v.slice(0, op.at) + op.ins + v.slice(op.at + op.del.length), { cell: cell() });
      if (next && next.text === map.text) {
        if (s !== e) {
          const index = (pos) => { const p = map.point(pos); return map.toText(p.node, p.offset); };
          op.after = [next.fromText(index(s)), next.fromText(index(e), "left")];
        }
        core.apply(op);
        return true;
      }
    }
    if (name || map.marks.some((m) => m.color && m.end > s && m.start < e)) {
      toast("글자색을 적용할 수 없습니다. 한 줄 안에서 글자를 나누어 선택해 주세요.");
    }
    return true;
  }

  function format(mark) {
    if (!map) return false;
    const [a, b] = here(), m = current(mark), v = box.value;
    if (a === b) {
      if (m && b === m.end) { select(m.to); refresh(); return true; }
      if (m && a === m.start) { select(m.from); refresh(); return true; }
      // Toggling before typing must not insert empty Markdown into the saved document.
      const next = new Set(pending);
      next.color = pending?.color;
      if (next.has(mark)) next.delete(mark); else next.add(mark);
      pending = next;
      refresh();
      return true;
    }
    // Retain the same visible selection, even when merging with an existing bold span
    // removes delimiters before or inside the selection.
    const index = (pos) => { const p = map.point(pos); return map.toText(p.node, p.offset); };
    const lo = index(a), hi = index(b);
    const apply = (at, end, ins) => {
      const next = project(v.slice(0, at) + ins + v.slice(end), { cell: cell() });
      if (!next || next.text !== map.text || lo == null || hi == null) return false;
      const after = [next.fromText(lo), next.fromText(hi, "left")];
      return core.apply({ at, del: v.slice(at, end), ins, before: [a, b], after });
    };
    if (m) {
      const keepLeft = a > m.start, keepRight = b < m.end;
      const at = keepLeft ? a : m.from, end = keepRight ? b : m.to;
      if (apply(at, end, (keepLeft ? m.mark : "") + v.slice(a, b) + (keepRight ? m.mark : ""))) return true;
    } else {
      const spans = map.marks.filter((run) => run.start < b && run.end > a);
      let from = a, to = b;
      const skip = [];
      for (const run of spans) {
        if (run.mark === mark) {
          from = Math.min(from, run.from);
          to = Math.max(to, run.to);
          skip.push([run.from, run.start], [run.end, run.to]);
        } else {
          if (from === run.start && to > run.end) from = run.from;
          if (to === run.end && from < run.start) to = run.to;
        }
      }
      let body = v.slice(from, to);
      for (const [x, y] of skip.sort((a, b) => b[0] - a[0])) body = body.slice(0, x - from) + body.slice(y - from);
      const styled = (text) => text.replace(/^(\s*)(\S(?:[\s\S]*\S)?)(\s*)$/, "$1" + mark + "$2" + mark + "$3");
      const crosses = spans.some((r) => (r.start < from && from < r.end && r.end < to)
        || (from < r.start && r.start < to && to < r.end));
      if (!crosses && !body.includes("\n") && apply(from, to, styled(body))) return true;
      // A selection can start in bold and end in plain text. Apply the other style
      // inside each run separately instead of crossing two pairs of delimiters.
      const parts = [];
      for (const r of spans) parts.push([r.from, r.start], [r.end, r.to]);
      for (const br of v.slice(a, b).matchAll(/\n/g)) parts.push([a + br.index, a + br.index + 1]);
      let cursor = a, result = "";
      for (const [x, y] of parts.sort((a, b) => a[0] - b[0])) {
        if (x < cursor || y > b) continue;
        result += styled(v.slice(cursor, x)) + v.slice(x, y);
        cursor = y;
      }
      if (apply(a, b, result + styled(v.slice(cursor, b)))) return true;
    }
    toast("이 범위는 서식을 유지할 수 없습니다. 글자를 나누어 선택하거나 코드편집에서 고쳐 주세요.");
    return true;
  }

  // Inner marks are recorded first. A break between two visible letters must close
  // them inside out, then reopen in reverse order on the other side of the break.
  function breakAt(pos) {
    let at = pos, left = "", right = "";
    for (const m of map?.marks || []) {
      if (at === m.start) at = m.from;
      else if (at === m.end) at = m.to;
      else if (m.start < at && at < m.end) {
        left += box.value.slice(m.end, m.to);
        right = box.value.slice(m.from, m.start) + right;
      }
    }
    return { at, left, right };
  }

  function replacement(start, end, input) {
    const text = cell() ? input.replace(/[\n\r\t]+/g, " ") : input;
    if ((pending?.size || pending?.color) && start === end && text) {
      const wraps = [...pending];
      const left = (pending.color ? ":color[" : "") + wraps.join("");
      const right = wraps.reverse().join("") + (pending.color ? "](" + pending.color + ")" : "");
      const pos = start + left.length + text.length;
      return { at: start, del: "", ins: left + text + right, before: [start, end], after: [pos, pos] };
    }
    return replaceSpan(box.value, map.marks, start, end, text);
  }

  function replace(text, start = box.selectionStart, end = box.selectionEnd, typed = true) {
    const op = replacement(start, end, text);
    if (!op.del && !op.ins) return;
    core.apply(op, { typed });
    if (map) suggest(text);
  }

  // First insert the plain clipboard contents in one undo record. Return only their
  // extent, excluding any delimiters added to preserve surrounding words.
  function pasteText(text, block = false) {
    const [s, e] = here();
    let op;
    if (map && block) {
      const start = breakAt(s), end = breakAt(e);
      const pos = start.at + start.left.length + text.length;
      op = { at: start.at, del: box.value.slice(start.at, end.at), ins: start.left + text + end.right,
        before: [s, e], after: [pos, pos] };
    } else op = replaceSpan(box.value, map?.marks || [], s, e, text);
    core.apply(op);
    return op.after[0] - text.length;
  }

  function remove(back, type) {
    const [s, e] = here();
    if (s !== e) { replace(""); return; }
    const p = map.point(s), at = p && map.toText(p.node, p.offset);
    if (at == null) return;
    const text = map.text;
    let other = nextGrapheme(text, at, back);
    if (/Word/.test(type)) {
      const words = back ? text.slice(0, at).match(/\S+\s*$/u) : text.slice(at).match(/^\s*\S+/u);
      if (words) other = at + words[0].length * (back ? -1 : 1);
    }
    if (other === at) {
      const first = map.fromText(0, "right");
      if (back && !cell() && first && /^(?:#{1,6} |> |[-+*] (?:\[[ xX]\] )?|\d+[.)] )$/.test(box.value.slice(0, first))) {
        replace("", 0, first, false);
      }
      return;
    }
    replace("", map.fromText(Math.min(at, other), "right"), map.fromText(Math.max(at, other), "left"));
  }

  // A composition is owned by the native input method. Leave its DOM and selection alone until it
  // commits. Mirror only the composing text, so a save, navigation and undo see one coherent change.
  body.addEventListener("compositionstart", () => {
    capture();
    const [s, e] = here();
    ime = { value: box.value, s, e, text: "" };
    box.dispatchEvent(new CompositionEvent("compositionstart"));
  });

  function composing(text) {
    if (!ime) return;
    ime.text = text;
    const { s, e, value } = ime;
    box.value = value;
    const op = replacement(s, e, text);
    box.value = value.slice(0, op.at) + op.ins + value.slice(op.at + op.del.length);
    box.setSelectionRange(...op.after);
    box.dispatchEvent(new InputEvent("input", { data: text, isComposing: true, inputType: "insertCompositionText" }));
  }
  body.addEventListener("compositionend", (e) => {
    if (!ime) return;
    if (e.data === "") {
      // Cancelling an IME replacement restores the original range, even over a styled word.
      box.value = ime.value;
      box.setSelectionRange(ime.s, ime.e);
    } else composing(e.data ?? ime.text);
    ime = null;
    box.dispatchEvent(new CompositionEvent("compositionend", { data: e.data }));
    render(true);
    refresh();
  });

  function enter(shift = false) {
    const event = new KeyboardEvent("keydown", { key: "Enter", code: "Enter", shiftKey: shift, cancelable: true });
    key(event);
    if (!event.defaultPrevented && map && !cell()) replace("\n", ...here(), false);
  }

  body.addEventListener("change", (e) => {
    const pos = map?.taskAt(e.target);
    if (pos == null || ime) return;
    const range = here();
    core.apply({ at: pos, del: box.value[pos], ins: e.target.checked ? "x" : " ", before: range, after: range });
    focus();
  });
  body.addEventListener("beforeinput", (e) => {
    if (!map || ime || e.isComposing || !e.cancelable) return;
    e.preventDefault();
    capture();
    const type = e.inputType;
    if (type === "historyUndo" || type === "historyRedo") { if (type === "historyUndo") core.undo(); else core.redo(); return; }
    if (type === "insertParagraph" || type === "insertLineBreak") { enter(type === "insertLineBreak"); return; }
    if (type === "insertFromPaste" || type === "insertFromDrop") return;
    if (formats[type]) { wrap(formats[type]); return; }
    if (type.startsWith("delete")) { remove(type.endsWith("Backward"), type); return; }
    const data = e.data ?? e.dataTransfer?.getData("text/plain");
    if (typeof data === "string") replace(data.replace(/\r\n?/g, "\n"));
  });
  body.addEventListener("input", (e) => {
    if (e.target !== body) return;
    if (ime) { if (e.data != null) composing(e.data); return; }
    // Some dictation/OS replacements cannot be cancelled. Rebuild exclusively from text.
    if (!map) return;
    if (e.inputType === "insertReplacementText" && e.data) replace(e.data);
    else render(true);
  });

  body.addEventListener("keydown", (e) => {
    if (!map || ime || e.isComposing || e.keyCode === 229) return;
    capture();
    key(e);
  });
  body.addEventListener("focus", () => document.addEventListener("selectionchange", capture));
  body.addEventListener("blur", () => {
    capture();
    close();
    document.removeEventListener("selectionchange", capture);
  });
  body.addEventListener("pointerup", capture);
  body.addEventListener("keyup", capture);
  body.addEventListener("paste", (e) => {
    capture();
    paste(e);
    if (e.defaultPrevented) return;
    e.preventDefault();
    if (!ime && e.clipboardData) replace(e.clipboardData.getData("text/plain").replace(/\r\n?/g, "\n"), ...here(), false);
  });
  body.addEventListener("drop", (e) => {
    if (e.dataTransfer?.files?.length) return; // the stage handles image/file drops
    e.preventDefault();
    const text = e.dataTransfer?.getData("text/plain");
    if (text && !ime) { capture(); replace(text, ...here(), false); }
  });
  body.addEventListener("cut", (e) => {
    capture();
    if (!e.clipboardData || ime || box.selectionEnd === box.selectionStart) return;
    e.preventDefault();
    e.clipboardData.setData("text/plain", getSelection().toString());
    replace("", ...here(), false);
  });
  toolbar.addEventListener("mousedown", (e) => {
    if (!map || !focused() || !e.target.closest("button")) return;
    capture();
    if (!ime) e.preventDefault();
  });

  return {
    element: () => map ? body : null, text: () => map?.text, render, capture, focus, detach, pointOf, format, breakAt, pasteText,
    color, activeColor,
    atEdge(start) {
      const [a, b] = here();
      if (a !== b) return false;
      if (!map) return start ? a === 0 : a === box.value.length;
      const point = map.point(a);
      return map.toText(point.node, point.offset) === (start ? 0 : map.text.length);
    },
    marked: (mark) => !!current(mark) !== !!pending?.has(mark),
    selectText(s, e, bias = "right") {
      if (!map) return;
      focus();
      if (s === e) select(map.fromText(s, bias));
      else select(map.fromText(s, "right"), map.fromText(e, "left"));
    },
  };
}
