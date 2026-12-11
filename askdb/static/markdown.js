// Markdown for answers (design §8.1). Nothing is ever read as HTML: tags and entities stay as typed.
//
// parse(text) -> Block[]  (pure; never throws)
//   {type:"heading", level:1..4, inline}
//   {type:"paragraph", inline, pre?:true}        pre: the fallback, the whole text kept as it is
//   {type:"list", ordered, start? (ordered only), items:[{inline, checked:true|false|null, children:List[]}]}
//   {type:"quote", blocks}
//   {type:"rule"}
//   {type:"table", align:("left"|"center"|"right"|null)[], head:Inline[][], rows:Inline[][][]}
//   {type:"code", lang (lower case, may be ""), text, index}
//       index: 0, 1, ... for top-level `html` fences in document order (the server's md.fences);
//       null for every other fence.
//   Inline: {type:"text", text} {type:"code", text} {type:"strong"|"em"|"del", children}
//           {type:"link", href, children} {type:"image", alt} {type:"br"}
//
// render(blocks, ctx) -> Node[]    renderText(text, ctx) -> Node[]  (parse + render; never blank)
//   The caller puts the nodes into an element with class "md". ctx, all supplied by the caller:
//     codeBlock(text, {lang}) -> Node            every fence except the two below (lang may be "")
//     htmlPreview(code, index) -> Node           a top-level `html` fence; index is the n of .../html/{n}
//     deck(code, slidesIndex) -> Node            a top-level `slides` fence; counted from 0, the n of ?block={n}
//     table(align, head, rows) -> Node           align: as above, with "right" filled in for columns that
//                                                look numeric; head: Node[][] (one list per column);
//                                                rows: Node[][][] (row, column, nodes). Cells may hold
//                                                strings as well as elements: pass them to h() or append().
//     openExternal(url) -> void                  a link was activated; url is http:, https: or mailto:
//                                                exactly as written. Nothing has been opened yet.
//   Quoted `html` and `slides` fences go to codeBlock.

import { h } from "./ui.js";

const LIMIT = 200000;       // characters
const MAX_NEST = 16;        // emphasis inside emphasis
const MAX_QUOTE = 8;        // quotes inside quotes
const MAX_LEVEL = 4;        // list levels
const MAX_COLUMNS = 64;     // more is not read as a table
const MAX_CELLS = 20000;    // more and the text is shown as it is: short rows are padded to every column

const SAFE_URL = /^(?:https?:\/\/|mailto:)[^\u0000- \u007f-\u009f]*$/i;
const FENCE = /^ {0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)/;  // ASCII, as in md.py
const FENCE_END = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
const HEADING = /^ {0,3}(#{1,6})(?=[ \t]|$)/;
const QUOTE = /^ {0,3}>/;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}\.)(?=[ \t]|$)/;

// --- inline -------------------------------------------------------------------------------------

const PLAIN = /[^\\`*_~[\]!<\nhH]+/y;
const ANGLE = /<((?:https?:\/\/|mailto:)[^\s<>]*)>/iy;
const BARE = /https?:\/\/[^\s<>`[\]]+/iy;
const ASCII_PUNCT = /[!-/:-@[-`{-~]/;
const SPACE = /\s/;
const PUNCT = /[\p{P}\p{S}]/u;
const WORD = /[\p{L}\p{N}]/u;
const CJK = /[\p{sc=Hangul}\p{sc=Han}\p{sc=Hiragana}\p{sc=Katakana}]/u;

const text = (value) => ({ type: "text", text: value });

// A link destination starting at the "(" at `i`: {url, end} or null. One level of parentheses.
function destination(src, i) {
  const n = src.length;
  const skip = () => { while (i < n && (src[i] === " " || src[i] === "\t" || src[i] === "\n")) i++; };
  i++;
  skip();
  let url = "";
  if (src[i] === "<") {
    let j = i + 1;
    while (j < n && src[j] !== ">" && src[j] !== "<" && src[j] !== "\n") j++;
    if (src[j] !== ">") return null;
    url = src.slice(i + 1, j);
    i = j + 1;
  } else {
    let depth = 0, from = i;
    for (; i < n; i++) {
      const c = src[i];
      if (c === " " || c === "\t" || c === "\n") break;
      if (c === "\\" && i + 1 < n && ASCII_PUNCT.test(src[i + 1])) {
        url += src.slice(from, i);
        from = ++i;
      } else if (c === "(") {
        if (++depth > 1) return null;
      } else if (c === ")") {
        if (depth === 0) break;
        depth--;
      }
    }
    url += src.slice(from, i);
  }
  const before = i;
  skip();
  if (i > before && (src[i] === '"' || src[i] === "'")) {  // a title: accepted, not shown
    const quote = src[i];
    let j = i + 1;
    while (j < n && src[j] !== quote && src[j] !== "\n") j++;
    if (src[j] !== quote) return null;
    i = j + 1;
    skip();
  }
  return src[i] === ")" ? { url, end: i + 1 } : null;
}

// Punctuation after a bare address belongs to the sentence, and so do Korean particles.
function trimUrl(url) {
  let open = 0, close = 0;
  for (const c of url) {
    if (c === "(") open++;
    else if (c === ")") close++;
  }
  let end = url.length;
  let hangul = end;
  while (hangul > 0 && url.charCodeAt(hangul - 1) > 127) hangul--;
  if (hangul < end && /[A-Za-z0-9)]/.test(url[hangul - 1] || "")) end = hangul;
  while (end > 0) {
    const c = url[end - 1];
    if (c === ")" && close > open) close--;
    else if (!".,:;!?\"'*_~".includes(c)) break;
    end--;
  }
  return url.slice(0, end);
}

// Joins neighbouring text nodes, here and below.
function merged(nodes) {
  const result = [];
  let run = "";
  const flush = () => { if (run) result.push(text(run)); run = ""; };
  for (const node of nodes) {
    if (node.type === "text") {
      run += node.text;
      continue;
    }
    flush();
    if (node.children) node.children = merged(node.children);
    result.push(node);
  }
  flush();
  return result;
}

function plainText(nodes) {
  let result = "";
  for (const node of nodes) {
    if (node.type === "br") result += " ";
    else if (node.children) result += plainText(node.children);
    else result += node.text ?? node.alt;
  }
  return result;
}

const unlinked = (nodes) => nodes.flatMap((node) => {
  if (node.type === "link") return unlinked(node.children);
  if (node.children) node.children = unlinked(node.children);
  return [node];
});

function parseInline(src) {
  if (!src) return [];
  const out = [];
  const brackets = [];
  let deadBelow = 0;  // "[" openers below this index are inside a finished link
  // Open emphasis delimiters of the innermost bracket: a pair never crosses "[" or "]". Each one
  // keeps in `inner` the depth of what follows it, so a closer never has to walk the content.
  let stack = [], count = { "*": 0, _: 0, "~": 0 };
  let deepest = 0;  // the deepest nesting made since that bracket opened

  const ticks = new Map();  // length of a backtick run -> where such runs start
  for (const match of src.matchAll(/`+/g)) {
    const found = ticks.get(match[0].length);
    if (found) found.at.push(match.index);
    else ticks.set(match[0].length, { at: [match.index], next: 0 });
  }
  const closingTicks = (length, after) => {
    const found = ticks.get(length);
    if (!found) return -1;
    while (found.next < found.at.length && found.at[found.next] <= after) found.next++;
    return found.next < found.at.length ? found.at[found.next] : -1;
  };

  const deepen = (depth) => {
    if (depth > deepest) deepest = depth;
    const top = stack[stack.length - 1];
    if (top && depth > top.inner) top.inner = depth;
  };
  const drop = () => {
    const gone = stack.pop();
    count[gone.ch]--;
    deepen(gone.inner);
  };

  function delimiter(ch, start, length) {
    const prev = start > 0 ? src[start - 1] : " ";
    const next = src[start + length] || " ";
    const left = !SPACE.test(next) && (!PUNCT.test(next) || SPACE.test(prev) || PUNCT.test(prev) || CJK.test(prev));
    const right = !SPACE.test(prev) && (!PUNCT.test(prev) || SPACE.test(next) || PUNCT.test(next) || CJK.test(next));
    let opens = left, closes = right;
    if (ch === "_") {  // not inside words
      opens = left && !WORD.test(prev);
      closes = right && !WORD.test(next);
    }
    if ((ch === "~" && length < 2) || (ch === "*" && length === 1 && prev === "(" && next === ")")) {
      opens = closes = false;  // COUNT(*)
    }
    let rest = length;
    while (closes && rest > 0 && count[ch] > 0 && (ch !== "~" || rest >= 2)) {
      while (stack[stack.length - 1].ch !== ch) drop();
      const opener = stack[stack.length - 1];
      const use = ch === "~" || (opener.length >= 2 && rest >= 2) ? 2 : 1;
      const depth = opener.inner + 1;
      if (depth > MAX_NEST) {  // too deep: everything still open stays as typed
        stack.length = 0;
        count = { "*": 0, _: 0, "~": 0 };
        break;
      }
      const node = { type: ch === "~" ? "del" : use === 2 ? "strong" : "em", children: out.splice(opener.at + 1) };
      opener.length -= use;
      rest -= use;
      if (opener.length === 0 || (ch === "~" && opener.length < 2)) {
        stack.pop();
        count[ch]--;
        if (opener.length === 0) out.pop();
        else out[opener.at] = text(ch.repeat(opener.length));
      } else out[opener.at] = text(ch.repeat(opener.length));
      out.push(node);
      deepen(depth);
    }
    if (rest === 0) return;
    if (opens && (ch !== "~" || rest >= 2)) {
      stack.push({ ch, length: rest, at: out.length, inner: 0 });
      count[ch]++;
    }
    out.push(text(ch.repeat(rest)));
  }

  function closeBracket(i) {
    const bracket = brackets.pop();
    if (!bracket) return 0;
    const within = deepest;
    ({ stack, count, deepest } = bracket);
    if (!bracket.image) deepen(within);  // linked or not, what was inside stays in the tree
    const alive = bracket.image || brackets.length >= deadBelow;
    deadBelow = Math.min(deadBelow, brackets.length);
    if (!alive || src[i + 1] !== "(") return 0;
    const found = destination(src, i + 1);
    if (!found || (!bracket.image && !SAFE_URL.test(found.url))) return 0;
    const content = out.splice(bracket.at + 1);
    out.pop();
    if (bracket.image) out.push({ type: "image", alt: plainText(content) });
    else {
      const node = { type: "link", href: found.url, children: unlinked(content) };
      out.push(node);
      deadBelow = brackets.length;
    }
    return found.end;
  }

  const link = (href, label) => out.push({ type: "link", href, children: [text(label)] });
  let i = 0;
  while (i < src.length) {
    PLAIN.lastIndex = i;
    const run = PLAIN.exec(src);
    if (run) {
      out.push(text(run[0]));
      i = PLAIN.lastIndex;
      continue;
    }
    const c = src[i];
    if (c === "\n") {
      out.push({ type: "br" });
      i++;
    } else if (c === "\\") {
      const next = src[i + 1] || "";
      if (ASCII_PUNCT.test(next)) {
        out.push(text(next));
        i += 2;
      } else {
        if (next !== "\n") out.push(text(c));  // before a line break it only marks the break
        i++;
      }
    } else if (c === "`" || c === "*" || c === "_" || c === "~") {
      let end = i + 1;
      while (src[end] === c) end++;
      const length = end - i;
      if (c === "`") {
        const close = closingTicks(length, i);
        if (close < 0) out.push(text(src.slice(i, end)));
        else {
          let code = src.slice(end, close).replaceAll("\n", " ");
          if (code.startsWith(" ") && code.endsWith(" ") && code.trim()) code = code.slice(1, -1);
          out.push({ type: "code", text: code });
          end = close + length;
        }
      } else delimiter(c, i, length);
      i = end;
    } else if (c === "[" || (c === "!" && src[i + 1] === "[")) {
      const image = c === "!";
      brackets.push({ at: out.length, image, stack, count, deepest });
      deepest = 0;
      stack = [];
      count = { "*": 0, _: 0, "~": 0 };
      out.push(text(image ? "![" : "["));
      i += image ? 2 : 1;
    } else if (c === "]") {
      const end = closeBracket(i);
      if (end) i = end;
      else {
        out.push(text(c));
        i++;
      }
    } else if (c === "<") {
      ANGLE.lastIndex = i;
      const match = ANGLE.exec(src);
      if (match && SAFE_URL.test(match[1])) {
        link(match[1], match[1]);
        i = ANGLE.lastIndex;
      } else {
        out.push(text(c));
        i++;
      }
    } else if ((c === "h" || c === "H") && !(i > 0 && /[A-Za-z0-9]/.test(src[i - 1]))) {
      BARE.lastIndex = i;
      const match = BARE.exec(src);
      const url = match && trimUrl(match[0]);
      if (url && SAFE_URL.test(url) && !/^https?:\/\/$/i.test(url)) {
        link(url, url);
        i += url.length;
      } else {
        out.push(text(c));
        i++;
      }
    } else {
      out.push(text(c));
      i++;
    }
  }
  return merged(out);
}

// --- blocks -------------------------------------------------------------------------------------

const isRule = (line) => /^ {0,3}[-*_]/.test(line) && /^(?:-{3,}|\*{3,}|_{3,})$/.test(line.replace(/[ \t]+/g, ""));
const blank = (line) => line.trim() === "";
const indentOf = (space) => space.replaceAll("\t", "    ").length;
const leading = (line) => indentOf(line.slice(0, line.length - line.trimStart().length));

function itemAt(line) {
  const match = ITEM.exec(line);
  if (!match) return null;
  const ordered = match[2].length > 1 || (match[2] >= "0" && match[2] <= "9");
  return { indent: indentOf(match[1]), ordered, number: ordered ? parseInt(match[2], 10) : 0,
    rest: line.slice(match[0].length).trim() };
}

function cells(line) {
  const source = line.trim();
  const result = [];
  let cell = "", from = source.startsWith("|") ? 1 : 0, closed = false;
  for (let i = from; i < source.length; i++) {
    if (source[i] === "\\" && source[i + 1] === "|") {
      cell += source.slice(from, i);
      from = ++i;
    } else if (source[i] === "\\") {
      i++;
    } else if (source[i] === "|") {
      result.push((cell + source.slice(from, i)).trim());
      cell = "";
      from = i + 1;
      closed = i === source.length - 1;
    }
  }
  if (!closed) result.push((cell + source.slice(from)).trim());
  return result;
}

// The column alignments, when lines i and i+1 open a table.
function tableAt(lines, i) {
  const head = lines[i], rule = lines[i + 1];
  if (rule === undefined || !rule.includes("|") || !head.includes("|") || !/^[ \t|:-]+$/.test(rule)) return null;
  const marks = cells(rule);
  if (!marks.every((mark) => /^:?-+:?$/.test(mark))) return null;
  if (marks.length > MAX_COLUMNS || cells(head).length !== marks.length) return null;
  return marks.map((mark) => mark.endsWith(":") ? (mark.startsWith(":") ? "center" : "right")
    : mark.startsWith(":") ? "left" : null);
}

// Whether line i ends the block before it. `list`: list items count as well.
function interrupts(lines, i, depth, list = true) {
  const line = lines[i];
  if (FENCE.test(line) || HEADING.test(line) || isRule(line)) return true;
  if (depth < MAX_QUOTE && QUOTE.test(line)) return true;
  if (list) {
    const item = itemAt(line);
    // As in CommonMark: an empty item, or a number other than 1, does not cut a paragraph.
    if (item && item.indent <= 3 && item.rest && (!item.ordered || item.number === 1)) return true;
  }
  return tableAt(lines, i) !== null;
}

function parseList(lines, start, depth) {
  const first = itemAt(lines[start]);
  const make = (item) => item.ordered ? { type: "list", ordered: true, start: item.number, items: [] }
    : { type: "list", ordered: false, items: [] };
  const root = make(first);
  const levels = [{ indent: first.indent, list: root }];
  const parts = new Map();  // item -> its lines
  const top = () => levels[levels.length - 1];
  const last = () => top().list.items[top().list.items.length - 1];
  const add = (found) => {
    const task = /^\[([ xX])\](?=[ \t]|$)/.exec(found.rest);
    const item = { inline: [], checked: task ? task[1] !== " " : null, children: [] };
    parts.set(item, [task ? found.rest.slice(3).trim() : found.rest]);
    top().list.items.push(item);
  };
  add(first);
  let i = start + 1, gap = false;
  while (i < lines.length) {
    const line = lines[i];
    if (blank(line)) {
      let j = i + 1;
      while (j < lines.length && blank(lines[j])) j++;
      if (j === lines.length || !(itemAt(lines[j]) || leading(lines[j]) >= 2)) break;
      gap = true;
      i = j;
      continue;
    }
    const found = !isRule(line) && itemAt(line);
    if (found) {
      while (levels.length > 1 && found.indent < top().indent) levels.pop();
      if (found.indent >= top().indent + 2 && levels.length < MAX_LEVEL) {
        const list = make(found);
        last().children.push(list);
        levels.push({ indent: found.indent, list });
      } else if (found.ordered !== top().list.ordered) {
        if (levels.length === 1) break;
        const list = make(found);
        levels.pop();
        last().children.push(list);
        levels.push({ indent: found.indent, list });
      }
      add(found);
    } else if (leading(line) >= 2 && !interrupts(lines, i, depth, false)) {
      while (levels.length > 1 && leading(line) <= top().indent) levels.pop();
      const held = parts.get(last());
      if (gap) held.push("");
      held.push(line.trim());
    } else break;
    gap = false;
    i++;
  }
  for (const [item, held] of parts) item.inline = parseInline(held.join("\n"));
  return [root, i];
}

function parseBlocks(lines, depth, seen) {
  const blocks = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (blank(line)) {
      i++;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const [, mark, lang] = fence;
      const indent = line.indexOf(mark[0]);
      const body = [];
      for (i++; i < lines.length; i++) {
        const end = FENCE_END.exec(lines[i]);
        if (end && end[1][0] === mark[0] && end[1].length >= mark.length) break;
        let strip = 0;
        while (strip < indent && lines[i][strip] === " ") strip++;
        body.push(lines[i].slice(strip));
      }
      if (i === lines.length && body[body.length - 1] === "") body.pop();  // the text's last newline
      i++;
      const name = lang.toLowerCase();
      blocks.push({ type: "code", lang: name, text: body.join("\n"),
        index: depth === 0 && name === "html" ? seen.html++ : null });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      let content = line.slice(heading[0].length).trim();
      let end = content.length;
      while (end > 0 && content[end - 1] === "#") end--;
      if (end < content.length && (end === 0 || content[end - 1] === " " || content[end - 1] === "\t")) {
        content = content.slice(0, end).trim();
      }
      blocks.push({ type: "heading", level: Math.min(heading[1].length, 4), inline: parseInline(content) });
      i++;
      continue;
    }
    if (isRule(line)) {
      blocks.push({ type: "rule" });
      i++;
      continue;
    }
    if (depth < MAX_QUOTE && QUOTE.test(line)) {
      const inner = [];
      for (; i < lines.length && QUOTE.test(lines[i]); i++) inner.push(lines[i].replace(/^ {0,3}> ?/, ""));
      blocks.push({ type: "quote", blocks: parseBlocks(inner, depth + 1, seen) });
      continue;
    }
    const align = tableAt(lines, i);
    if (align) {
      const row = (source) => {
        const found = cells(source);
        return align.map((_, column) => parseInline(found[column] || ""));
      };
      const head = row(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && !interrupts(lines, i, depth); i++) {
        rows.push(row(lines[i]));
        if (rows.length * align.length > MAX_CELLS) throw new RangeError("table too large");
      }
      blocks.push({ type: "table", align, head, rows });
      continue;
    }
    const item = itemAt(line);
    if (item && item.indent <= 3) {
      const [list, next] = parseList(lines, i, depth);
      blocks.push(list);
      i = next;
      continue;
    }
    const held = [line.trim()];
    for (i++; i < lines.length && !blank(lines[i]) && !interrupts(lines, i, depth); i++) held.push(lines[i].trim());
    blocks.push({ type: "paragraph", inline: parseInline(held.join("\n")) });
  }
  return blocks;
}

const asIs = (source) => [{ type: "paragraph", pre: true, inline: [text(source)] }];

export function parse(source) {
  const value = String(source ?? "");
  if (value.length > LIMIT) return asIs(value);
  try {
    return parseBlocks(value.split(/\r\n?|\n/), 0, { html: 0 });
  } catch {
    return asIs(value);
  }
}

// --- DOM ----------------------------------------------------------------------------------------

const NUMBER = /^[-+−]?[$₩€¥]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?: ?(?:%|%p|원|건|개|명|억|만|천))?$/;

function numericAlign(block) {
  return block.align.map((given, column) => {
    if (given) return given;
    const values = block.rows.map((row) => plainText(row[column]).trim()).filter((v) => v && v !== "-" && v !== "–");
    return values.length && values.every((v) => NUMBER.test(v)) ? "right" : null;
  });
}

function inlineNodes(nodes, ctx) {
  return nodes.map((node) => {
    switch (node.type) {
      case "text": return node.text;
      case "br": return h("br");
      case "code": return h("code", { class: "md-code" }, node.text);
      case "image": return h("span", { class: "md-img" }, `[이미지: ${node.alt}]`);
      case "link": {
        const open = (event) => {
          event.preventDefault();
          ctx.openExternal(node.href);
        };
        // No href: nothing navigates without the confirmation behind openExternal.
        return h("a", { class: "md-link", role: "link", tabindex: "0", title: node.href, onclick: open,
          onkeydown: (event) => { if (event.key === "Enter" && !event.isComposing) open(event); } },
          inlineNodes(node.children, ctx));
      }
      default: return h(node.type, null, inlineNodes(node.children, ctx));  // strong, em, del
    }
  });
}

function listNode(block, ctx) {
  return h(block.ordered ? "ol" : "ul", { start: block.ordered && block.start !== 1 ? String(block.start) : null },
    block.items.map((item) => {
      const task = item.checked !== null;
      return h("li", { class: task ? "md-task" : null },
        task && h("input", { type: "checkbox", disabled: true, checked: item.checked,
          "aria-label": item.checked ? "완료" : "미완료" }),
        inlineNodes(item.inline, ctx),
        item.children.map((child) => listNode(child, ctx)));
    }));
}

function blockNodes(blocks, ctx, seen, top) {
  return blocks.map((block) => {
    switch (block.type) {
      case "heading": return h(`h${block.level}`, null, inlineNodes(block.inline, ctx));
      case "paragraph": return h("p", { class: block.pre ? "md-pre" : null }, inlineNodes(block.inline, ctx));
      case "list": return listNode(block, ctx);
      case "quote": return h("blockquote", null, blockNodes(block.blocks, ctx, seen, false));
      case "rule": return h("hr");
      case "table": {
        const row = (cellsOf) => cellsOf.map((cell) => inlineNodes(cell, ctx));
        return ctx.table(numericAlign(block), row(block.head), block.rows.map(row));
      }
      default: {
        if (top && block.lang === "html" && block.index !== null) return ctx.htmlPreview(block.text, block.index);
        if (top && block.lang === "slides") return ctx.deck(block.text, seen.slides++);
        return ctx.codeBlock(block.text, { lang: block.lang });
      }
    }
  });
}

export const render = (blocks, ctx) => blockNodes(blocks, ctx, { slides: 0 }, true);

export function renderText(source, ctx) {
  try {
    return render(parse(source), ctx);
  } catch (error) {
    console.error(error);
    return [h("p", { class: "md-pre" }, String(source ?? ""))];
  }
}
