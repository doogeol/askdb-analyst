// Editing keeps the original Markdown as the authority. Walk the wiki parser's tree and the source
// in lockstep. A boundary in the rendered DOM maps to the exact UTF-16 offset used by the editor,
// even with repeated words, escapes and nested emphasis. Never serialize browser markup back to text.
import { parse } from "./markdown.js";

export const TEXT_COLORS = ["red", "orange", "green", "blue", "purple", "gray"];
const unsupported = Symbol("unsupported");
const expect = (ok) => { if (!ok) throw unsupported; };
const punctuation = /[!-/:-@[-`{-~]/;
const inlineMarks = { strong: 2, em: 1, mark: 2, del: 2 };

// Inserting a mark before typing temporarily has no content. Make it parse as a real mark without
// persisting a placeholder or mistaking a rule, fence or empty delimiter elsewhere for this insertion.
function vacant(source, caret) {
  return Number.isInteger(caret) && ["**", "*", "~~", "==", "`"].some((m) =>
    caret >= m.length && source.startsWith(m + m, caret - m.length));
}

export function project(source, { cell = false, caret = null } = {}) {
  if (source.includes("\r") || source.length > 200000 || (cell && source.includes("\n"))) return null;
  const attempt = (pad) => {
    try {
      return build(source, cell, pad);
    } catch (error) {
      if (error === unsupported) return null;
      throw error;
    }
  };
  const normal = attempt(-1);
  if (!vacant(source, caret)) return normal;
  // Clicking the middle of an existing "**" delimiter is not an empty italic insertion.
  if (normal?.marks.some((m) => m.from < caret && caret < m.to)) return normal;
  const typed = attempt(caret);
  return typed?.marks.some((m) => m.start === caret && m.end === caret) ? typed : normal;
}

function build(source, cell, pad) {
  const raw = pad < 0 ? source : source.slice(0, pad) + "가" + source.slice(pad);
  const real = (offset) => pad < 0 || offset <= pad ? offset : offset - 1;
  const root = document.createElement("div");
  root.className = "wk-rich-document";
  const marks = [], places = new WeakMap(), positions = [], first = [], last = [];
  const visible = [], plainAt = [], starts = new Map(), tasks = new WeakMap();
  let pos = 0, empty = 0, line = 1;

  // Store both sides of an invisible delimiter. In "a**b**", one displayed position can mean
  // the end of the plain run (1) or the beginning of the bold run (3).
  function place(node, offset, at = pos) {
    const index = real(at), count = visible.length;
    let slots = places.get(node);
    if (!slots) { slots = []; places.set(node, slots); }
    const old = positions[slots[offset]];
    if (old && old.node === node && old.offset === offset) positions[slots[offset]] = undefined;
    slots[offset] = index;
    plainAt[index] = count;
    if (!positions[index] || node.nodeType === 3) positions[index] = { node, offset };
  }

  function character(char, at, end) {
    if (at === pad) return;
    const i = visible.push(char) - 1;
    first[i] = real(at);
    last[i + 1] = real(end);
  }

  function child(parent, tag, cls) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    place(parent, parent.childNodes.length);
    parent.append(el);
    return el;
  }

  function finish(el) {
    place(el, el.childNodes.length);
    if (el.parentNode) place(el.parentNode, el.parentNode.childNodes.length);
  }

  function take(part) {
    expect(raw.startsWith(part, pos));
    pos += part.length;
  }

  function match(re) {
    re.lastIndex = pos;
    const found = re.exec(raw);
    expect(found);
    pos = re.lastIndex;
    return found;
  }

  function words(parent, content, escapes = false) {
    const node = document.createTextNode("");
    place(parent, parent.childNodes.length);
    parent.append(node);
    place(node, 0);
    const start = visible.length;
    for (let i = 0; i < content.length; i++) {
      const at = pos;
      if (escapes && raw[pos] === "\\" && punctuation.test(raw[pos + 1] || "")) pos++;
      expect(raw[pos] === content[i]);
      character(content[i], at, ++pos);
      place(node, visible.length - start);
    }
    node.data = visible.slice(start).join("");
    place(parent, parent.childNodes.length);
  }

  function spaces(parent) {
    const end = pos;
    while (raw[pos] === " " || raw[pos] === "\t") pos++;
    const text = raw.slice(end, pos);
    pos = end;
    if (text) words(parent, text);
  }

  function marked(parent, tag, token, before, render, after, cls) {
    const el = child(parent, tag, cls);
    const from = real(pos);
    before();
    const start = real(pos);
    place(el, 0);
    render(el);
    const end = real(pos);
    finish(el);
    after();
    const to = real(pos);
    marks.push({ from, start, end, to, mark: token });
    place(parent, parent.childNodes.length);
  }

  function link(parent, item) {
    if (raw[pos] !== "[") {
      const angle = raw[pos] === "<";
      marked(parent, "span", "link", () => take(angle ? "<" : ""), (span) => words(span, item.href),
        () => take(angle ? ">" : ""), "wk-rich-link");
      return;
    }
    marked(parent, "span", "link", () => take("["), (span) => inline(span, item.children),
      () => {
        take("](");
        // The parser has already accepted this URL. Skip the exact destination, including its
        // optional title. Do not put a URL or any attribute derived from it on a live element.
        match(/[ \t]*/y);
        if (raw[pos] === "<") {
          take("<");
          take(item.href);
          take(">");
        } else {
          for (const ch of item.href) {
            if (raw[pos] === "\\" && punctuation.test(raw[pos + 1] || "")) pos++;
            take(ch);
          }
        }
        match(/[ \t]*(?:(?:"[^"\n]*"|'[^'\n]*')[ \t]*)?\)/y);
      }, "wk-rich-link");
  }

  function wikiLink(parent, item) {
    const end = raw.indexOf("]]", pos);
    expect(end >= pos);
    const content = raw.slice(pos + 2, end);
    const start = item.label ? content.indexOf("|") + 1 : content.startsWith("#") ? 1 : 0;
    const body = content.slice(start).trim();
    expect(body);
    marked(parent, "span", "wikilink", () => { pos += 2 + content.indexOf(body, start); },
      (span) => words(span, body), () => { pos = end + 2; }, "wk-rich-link");
  }

  function code(parent, item) {
    const ticks = match(/`+/y)[0];
    pos -= ticks.length;
    const gap = raw.startsWith(ticks + " " + item.text + " " + ticks, pos) ? " " : "";
    marked(parent, "code", ticks, () => take(ticks + gap), (span) => words(span, item.text),
      () => take(gap + ticks), "md-code");
  }

  function inline(parent, items, depth = 0) {
    for (const item of items) {
      if (item.type === "text") words(parent, item.text, true);
      else if (item.type === "tag") words(parent, "#" + item.name);
      else if (item.type === "kw") {
        marked(parent, "span", "kw", () => take("{{" + item.kind + ":"), (span) => words(span, item.text),
          () => take("}}"), "kw kw-" + item.kind);
      } else if (item.type === "link") link(parent, item);
      else if (item.type === "wikilink") wikiLink(parent, item);
      else if (item.type === "code") code(parent, item);
      else if (item.type === "color") {
        expect(TEXT_COLORS.includes(item.color));
        marked(parent, "span", "color", () => take(":color["), (el) => inline(el, item.children, depth),
          () => take("](" + item.color + ")"), "md-color md-color-" + item.color);
        marks[marks.length - 1].color = item.color;
      }
      else if (inlineMarks[item.type]) {
        const token = raw.slice(pos, pos + inlineMarks[item.type]);
        marked(parent, item.type, token, () => take(token), (el) => inline(el, item.children, depth), () => take(token));
      } else if (item.type === "br") {
        spaces(parent);
        if (raw.startsWith("\\\n", pos)) pos++;
        newline(parent);
        quotePrefix(depth);
        spaces(parent);
      } else throw unsupported; // image or a future format with its own editor
    }
  }

  function newline(parent) {
    const start = pos;
    const el = parent && child(parent, "br");
    take("\n");
    line++;
    character("\n", start, pos);
    if (el) place(parent, parent.childNodes.length);
  }

  function quotePrefix(depth) {
    for (let i = 0; i < depth; i++) match(/ {0,3}> ?/y);
  }

  function body(el, items, depth, heading = false) {
    // A caret arriving from source may be in an invisible line prefix. In visual
    // editing, typing at the beginning of a heading or list must keep its prefix.
    const lineStart = pos ? raw.lastIndexOf("\n", pos - 1) + 1 : 0;
    if (!cell && pos > lineStart) starts.set(real(lineStart), real(pos));
    place(el, el.childNodes.length);
    const start = visible.length;
    spaces(el);
    inline(el, items, depth);
    if (heading && /[ \t#]/.test(raw[pos] || "")) {
      const closing = /[ \t]*#+[ \t]*(?=\n|$)/y;
      closing.lastIndex = pos;
      if (closing.test(raw)) pos = closing.lastIndex;
    }
    spaces(el);
    if (visible.length === start) {
      empty = real(pos);
      child(el, "br");
    }
    finish(el);
  }

  // The reader omits blank lines. During editing each of them needs a real caret stop, including
  // the last line just inserted with Shift+Enter and the blank line between two pasted paragraphs.
  function between(parent, depth, end = Infinity) {
    const group = parent.matches("ul,ol");
    if ((group || parent.firstChild) && raw[pos] === "\n") newline(null);
    for (;;) {
      const start = pos;
      quotePrefix(depth);
      const blank = /[ \t]*(?=\n|$)/y;
      blank.lastIndex = pos;
      if (!blank.test(raw)) { pos = start; return; }
      // An empty line between numbered entries is a continuation, never another list item.
      const container = group ? parent.lastElementChild : parent;
      expect(container);
      body(child(container, "p"), [], depth);
      if (pos === raw.length || line === end) return;
      newline(null);
    }
  }

  function list(parent, block, depth) {
    const group = child(parent, block.ordered ? "ol" : "ul");
    if (block.ordered && block.start !== 1) group.start = block.start;
    for (const item of block.items) {
      between(group, depth);
      quotePrefix(depth);
      match(/[ \t]*(?:[-*+]|\d{1,9}\.)[ \t]?/y);
      const li = child(group, "li", item.checked === null ? "" : "md-task");
      if (item.checked !== null) {
        match(/[ \t]*\[[ xX]\][ \t]?/y);
        const check = child(li, "input");
        check.type = "checkbox";
        tasks.set(check, real(raw.lastIndexOf("]", pos - 1) - 1));
        check.setAttribute("aria-label", "완료 표시");
        check.checked = item.checked;
      }
      body(li, item.inline, depth);
      for (const nested of item.children) list(li, nested, depth);
      finish(li);
    }
    finish(group);
  }

  function blocks(parent, parsed, depth = 0) {
    for (const block of parsed) {
      between(parent, depth);
      if (block.type === "quote") {
        const quote = child(parent, "blockquote");
        blocks(quote, block.blocks, depth + 1);
        if (!block.blocks.length || line < block.end) between(quote, depth + 1, block.end);
        finish(quote);
      } else if (block.type === "list") list(parent, block, depth);
      else if (block.type === "paragraph" || block.type === "heading") {
        expect(!block.pre);
        quotePrefix(depth);
        const heading = block.type === "heading";
        const tag = heading ? "h" + match(/ {0,3}(#{1,6})[ \t]?/y)[1].length : "p";
        body(child(parent, tag), block.inline, depth, heading);
      } else throw unsupported; // diagrams, code, tables and rules retain their specialized editors
    }
  }

  if (cell) {
    // Cells use inline Markdown even when their text begins with e.g. "# " or "- ".
    const [block] = parse("x " + raw, { wiki: true });
    const firstItem = block.inline.shift();
    expect(firstItem.type === "text" && firstItem.text.startsWith("x"));
    if (firstItem.text.length > 2) block.inline.unshift({ type: "text", text: firstItem.text.slice(2) });
    body(root, block.inline, 0);
  } else {
    const parsed = parse(raw, { wiki: true });
    blocks(root, parsed);
    if (raw[pos] === "\n" || !parsed.length) between(root, 0);
    finish(root);
  }
  expect(pos === raw.length);
  const text = visible.join("");
  const toSource = (node, offset) => places.get(node)?.[offset] ?? null;
  function toText(node, offset) {
    const at = toSource(node, offset);
    return at === null ? null : plainAt[at];
  }
  function fromText(index, bias = "right") {
    const i = Math.max(0, Math.min(text.length, index));
    if (pad >= 0 && plainAt[pad] === i) return pad;
    const at = bias === "left" ? last[i] ?? first[i] : first[i] ?? last[i];
    if (at == null) return empty;
    if (positions[at]) return at;
    // A line break before a quote or list may share its right-hand boundary with a hidden prefix.
    for (let j = at + 1; j <= source.length; j++) if (positions[j]) return j;
    return at;
  }
  function point(offset) {
    const at = Math.max(0, Math.min(source.length, offset));
    if (positions[at]) return positions[at];
    for (let gap = 1; gap <= source.length; gap++) {
      const nearest = positions[at + gap] || positions[at - gap];
      if (nearest) return nearest;
    }
    return { node: root, offset: 0 };
  }
  function select(from, to = from) {
    const a = point(from), b = point(to);
    root.ownerDocument.getSelection().setBaseAndExtent(a.node, a.offset, b.node, b.offset);
  }
  function entry(at) {
    const start = at ? source.lastIndexOf("\n", at - 1) + 1 : 0;
    return Math.max(at, starts.get(start) ?? at);
  }
  return { node: root, marks, text, toSource, toText, fromText, point, select, entry, taskAt: (el) => tasks.get(el) };
}
