// Markdown for answers (design §8.1). Nothing is ever read as HTML: tags and entities stay as typed.
//
// parse(text, options) -> Block[]  (pure; never throws)
//   Every block also has `line` and `end`, its first and last 1-based source line (nothing in answers reads them).
//   Image nodes have `src`.
//   options.wiki === true turns on the wiki dialect (design wiki editor 4.5), and only then:
//     `==text==` -> Inline {type:"mark", children}; `![alt|300](src)` -> image {alt, src, width: 300};
//     `> [!note] Title` (kinds note info tip warn caution) -> Block {type:"callout", kind, title, blocks};
//     every list item has `line`; `[[target]]`, `[[target|label]]`, `[[target#heading]]`, `[[#heading]]` -> Inline
//     {type:"wikilink", target, heading, label} (all strings, "" when absent; read before any bracket logic; the
//     same rule as wiki_links.WIKILINK: each part at most 200 characters, no line break, an unclosed `[[` stays
//     text; in a table cell the bar is written `\|`, which the cell splitter has already turned into `|`);
//     `#tag` after the start of a line or white space, a letter first, then letters, digits, `_` `/` `-`, at most 50
//     -> Inline {type:"tag", name} (text nodes only: never in code spans or fences; a heading `# x` is not a tag).
//     Without the option the output is what answers always had.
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
//           {type:"color", color, children} {type:"link", href, children} {type:"image", alt} {type:"br"}
//           {type:"kw", kind, text}   a model mark `{{k:…}}` (keywords.js markAt: kinds k n w d t, at most 12 a block,
//                                     60 characters, never in a code span; a broken one loses its markers)
//   options.partial === true: the text is still arriving; an unfinished marker at its end is held back.
//           wiki only: {type:"mark", children} {type:"wikilink", target, heading, label} {type:"tag", name}
//
// render(blocks, ctx) -> Node[]    renderText(text, ctx) -> Node[]  (parse + render; never blank)
//   The caller puts the nodes into an element with class "md". ctx, all supplied by the caller:
//     codeBlock(text, {lang}) -> Node            every fence except the two below (lang may be "")
//     htmlPreview(code, index) -> Node           a top-level `html` fence; index is the n of .../html/{n}
//     svgPreview(code, index) -> Node | null     optional: a top-level `svg` fence, counted from 0 (the n of
//                                                .../svg/{n}); null leaves it a plain code block
//     diagram(code, lang) -> Node                optional: a top-level `mermaid` or `diagram` fence (the wiki's own drawing).
//     schedule(code, lang, block) -> Node        optional: a top-level `kanban` or `timeline` fence (scheduleview.js). Absent: codeBlock.
//     mindmap(code) -> Node                      optional: a top-level `mindmap` fence (an indented outline, design mindmap §3); without it a code block.
//     deck(code, slidesIndex) -> Node            a top-level `slides` fence; counted from 0, the n of ?block={n}
//     table(align, head, rows) -> Node           align: as above, with "right" filled in for columns that
//                                                look numeric; head: Node[][] (one list per column);
//                                                rows: Node[][][] (row, column, nodes). Cells may hold
//                                                strings as well as elements: pass them to h() or append().
//     openExternal(url) -> void                  a link was activated; url is http:, https: or mailto:
//                                                exactly as written. Nothing has been opened yet.
//     diff(text, n) -> Node                      optional: a `diff` or `patch` fence, counted from 0.
//                                                Absent: codeBlock.
//     fileRef(text) -> Node | null               optional: the text of an inline code span. Absent or
//                                                null: an ordinary code span.
//     show(text, n) -> Node | null               optional: a top-level `show` fence, counted from 0 (the n of
//                                                the entry's shows[n]). Absent or null: codeBlock.
//     cite(n) -> Node | null                     optional: one evidence number found in running text as [n]
//                                                or [n, m] (not after a letter, digit, _ or ), not before (,
//                                                never in a code span). null draws nothing. Absent: the
//                                                text stays as typed.
//     image(node) -> Node | null                 optional: an image node; null or absent: the text [이미지: alt]
//     embed(node) -> Node | null                 optional: an image that is a paragraph's only content, drawn as
//                                                the block itself; null or absent: the paragraph as usual
//     callout(block, children) -> Node           optional: a wiki callout block with its drawn blocks; absent: a quote
//     wikilink(node) -> Node | null              optional (wiki): a wikilink. Absent or null: the text as typed
//     tag(node) -> Node | null                   optional (wiki): a #tag. Absent or null: the text as typed
//     block(block, node) -> void                 optional: called for every block with the node drawn for it
//     item(item, li) -> void                     optional: called for every list item with its <li>
//     keywords: false                            optional: no keyword marks at all (their words stay as plain text);
//                                                otherwise the marks follow the 설정 › 화면 choice (keywords.js)
//   Quoted `html`, `slides` and `show` fences go to codeBlock.

import { h } from "./ui.js";
import { sniff } from "./code.js";
import * as kw from "./keywords.js";

const LIMIT = 200000;       // characters read in one go: a longer text is read in pieces (chunks)
const MAX_NEST = 16;        // emphasis inside emphasis
const MAX_QUOTE = 8;        // quotes inside quotes
const MAX_LEVEL = 4;        // list levels
const MAX_COLUMNS = 64;     // more is not read as a table
const MAX_CELLS = 20000;    // more and that table is shown as it is: short rows are padded to every column
let WIKI = false;           // set by parse() for the duration of one call

const SAFE_URL = /^(?:https?:\/\/|mailto:)[^\u0000- \u007f-\u009f]*$/i;
const FENCE = /^ {0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)/;  // ASCII, as in md.py
const PAGE_LANGS = ["html", "htm", "xhtml"];  // htmlapp.LANGS
const BARE_PAGE = /^\s*(?:<!doctype\s+html|<html[\s>])/i;  // htmlapp.BARE
const FENCE_END = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
const HEADING = /^ {0,3}(#{1,6})(?=[ \t]|$)/;
const QUOTE = /^ {0,3}>/;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}\.)(?=[ \t]|$)/;

// --- inline -------------------------------------------------------------------------------------

const PLAIN = /[^\\`*_~[\]!<\nhH{}]+/y;
const ANGLE = /<((?:https?:\/\/|mailto:)[^\s<>]*)>/iy;
const BARE = /https?:\/\/[^\s<>`[\]]+/iy;
const ASCII_PUNCT = /[!-/:-@[-`{-~]/;
const SPACE = /\s/;
const PUNCT = /[\p{P}\p{S}]/u;
const WORD = /[\p{L}\p{N}]/u;
const CJK = /[\p{sc=Hangul}\p{sc=Han}\p{sc=Hiragana}\p{sc=Katakana}]/u;

const text = (value) => ({ type: "text", text: value });

// [[target]] [[target#heading]] [[target|label]] (design 5.2): same character classes and caps as
// wiki_links.WIKILINK, so the editor and the server read the same links. Sticky: tried only where "[[" stands.
const WIKILINK = /\[\[([^[\]|\\#\r\n\0]{0,200})(?:#([^[\]|\\\r\n\0]{0,200}))?(?:\\?\|([^[\]\r\n\0]{0,200}))?\]\]/y;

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
    else if (node.type === "wikilink") result += node.label || node.target || node.heading;
    else if (node.type === "tag") result += `#${node.name}`;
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
  let marks = 0, orphans = 0;  // model marks made here; stray `}}` still to drop after a nested `{{`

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
    // Palette names are literal tokens, never CSS values or link destinations. Reuse the
    // bracket stack so nested emphasis, escapes and the parser's depth limit still apply.
    const prefix = out[bracket.at - 1];
    if (!bracket.image && prefix?.type === "text" && prefix.text.endsWith(":color") &&
        within < MAX_NEST && out.length > bracket.at + 1) {
      const match = /^\((red|orange|green|blue|purple|gray)\)/.exec(src.slice(i + 1, i + 10));
      if (match) {
        const children = out.splice(bracket.at + 1);
        out.pop();
        prefix.text = prefix.text.slice(0, -6);
        out.push({ type: "color", color: match[1], children });
        deepen(within + 1);
        return i + 1 + match[0].length;
      }
    }
    const found = destination(src, i + 1);
    if (!found || (!bracket.image && !SAFE_URL.test(found.url))) return 0;
    const content = out.splice(bracket.at + 1);
    out.pop();
    if (bracket.image) {
      const node = { type: "image", alt: plainText(content), src: found.url };
      const size = WIKI && /\|(\d{1,5})$/.exec(node.alt);
      if (size) {
        node.alt = node.alt.slice(0, size.index).trimEnd();
        node.width = Number(size[1]);
      }
      out.push(node);
    } else {
      const node = { type: "link", href: found.url, children: unlinked(content) };
      out.push(node);
      deadBelow = brackets.length;
    }
    return found.end;
  }

  const link = (href, label) => out.push({ type: "link", href, children: [text(label)] });
  // A wikilink at `at` (the first "["): pushed and true, or false and nothing changed.
  function wikilink(at) {
    WIKILINK.lastIndex = at;
    const found = WIKILINK.exec(src);
    if (!found) return false;
    const target = found[1].trim(), heading = (found[2] ?? "").trim(), label = (found[3] ?? "").trim();
    if (!target && !heading) return false;
    out.push({ type: "wikilink", target, heading, label });
    return true;
  }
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
    } else if (c === "{") {
      const found = kw.markAt(src, i);
      if (!found) {
        out.push(text(c));
        i++;
      } else {
        if (found.nested) orphans++;
        if (found.kind && marks < kw.MAX_MARKS) {
          marks++;
          out.push({ type: "kw", kind: found.kind, text: found.text });
        } else if (found.text) out.push(text(found.text));
        i = found.end;
      }
    } else if (c === "}") {
      if (orphans > 0 && src[i + 1] === "}") {
        orphans--;
        i += 2;
      } else {
        out.push(text(c));
        i++;
      }
    } else if (WIKI && c === "[" && src[i + 1] === "[" && wikilink(i)) {
      i = WIKILINK.lastIndex;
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
  return WIKI ? tagged(marked(merged(out)), true) : merged(out);
}

// ==text== (wiki only): inside one text node, so a mark never crosses another node.
const MARKED = /==(?=\S)([^=\n]{1,500}?)(?<=\S)==/g;

function marked(nodes) {
  return nodes.flatMap((node) => {
    if (node.children) {
      node.children = marked(node.children);
      return [node];
    }
    if (node.type !== "text" || !node.text.includes("==")) return [node];
    const parts = [];
    let last = 0;
    for (const found of node.text.matchAll(MARKED)) {
      if (found.index > last) parts.push(text(node.text.slice(last, found.index)));
      parts.push({ type: "mark", children: [text(found[1])] });
      last = found.index + found[0].length;
    }
    if (last < node.text.length) parts.push(text(node.text.slice(last)));
    return parts;
  });
}

// #tag (wiki only): in a text node, after white space; at the start of a node only when that node starts the
// line (the first one, or after a line break), as in wiki_links.TAG which reads the raw line.
const TAGGED = /#(\p{L}[\p{L}\p{N}_/-]{0,49})(?![\p{L}\p{N}_/-])/gu;

function tagged(nodes, top) {
  return nodes.flatMap((node, k) => {
    if (node.children) {
      node.children = tagged(node.children, false);
      return [node];
    }
    if (node.type !== "text" || !node.text.includes("#")) return [node];
    const start = top && (k === 0 || nodes[k - 1].type === "br");
    const parts = [];
    let last = 0;
    for (const found of node.text.matchAll(TAGGED)) {
      const before = found.index > 0 ? node.text[found.index - 1] : null;
      if (before === null ? !start : !SPACE.test(before)) continue;
      if (found.index > last) parts.push(text(node.text.slice(last, found.index)));
      parts.push({ type: "tag", name: found[1] });
      last = found.index + found[0].length;
    }
    if (!parts.length) return [node];
    if (last < node.text.length) parts.push(text(node.text.slice(last)));
    return parts;
  });
}

// --- blocks -------------------------------------------------------------------------------------

const isRule = (line) => /^ {0,3}[-*_]/.test(line) && /^(?:-{3,}|\*{3,}|_{3,})$/.test(line.replace(/[ \t]+/g, ""));
const blank = (line) => line.trim() === "";
const indentOf = (space) => space.replaceAll("\t", "    ").length;
// Spaces and tabs only: a full-width space (U+3000) at the start of a paragraph is its indent, not white space.
const bare = (line) => line.replace(/^[ \t\r\f\v]+|[ \t\r\f\v]+$/g, "");
const leading = (line) => indentOf(/^[ \t]*/.exec(line)[0]);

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

function parseList(lines, start, depth, base) {
  const first = itemAt(lines[start]);
  const make = (item) => item.ordered ? { type: "list", ordered: true, start: item.number, items: [] }
    : { type: "list", ordered: false, items: [] };
  const root = make(first);
  const levels = [{ indent: first.indent, list: root }];
  const parts = new Map();  // item -> its lines
  const top = () => levels[levels.length - 1];
  const last = () => top().list.items[top().list.items.length - 1];
  const add = (found, at) => {
    const task = /^\[([ xX])\](?=[ \t]|$)/.exec(found.rest);
    const item = { inline: [], checked: task ? task[1] !== " " : null, children: [] };
    if (WIKI) item.line = base + at + 1;
    parts.set(item, [task ? found.rest.slice(3).trim() : found.rest]);
    top().list.items.push(item);
  };
  add(first, start);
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
      add(found, i);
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

const CALLOUT = /^\[!(note|info|tip|warn|caution)\][ \t]*(.*)$/i;

// `base`: the number of source lines above lines[0] (a quote is read from the lines inside it).
function parseBlocks(lines, depth, seen, base = 0) {
  const blocks = [];
  let i = 0, at = 0;
  // called once `i` has passed the block: `end` is its last line
  const put = (block) => blocks.push({ ...block, line: base + at + 1, end: base + Math.min(i, lines.length) });
  while (i < lines.length) {
    const line = lines[i];
    if (blank(line)) {
      i++;
      continue;
    }
    at = i;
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
      // A page labelled htm/xhtml, or with no label but plainly a page, is an html block (the server's htmlapp.pages).
      const text = body.join("\n");
      const name = PAGE_LANGS.includes(lang.toLowerCase()) || (!lang && BARE_PAGE.test(text)) ? "html" : lang.toLowerCase();
      put({ type: "code", lang: name, text,
        index: depth === 0 && (name === "html" || name === "svg") ? seen[name]++ : null });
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
      i++;
      put({ type: "heading", level: Math.min(heading[1].length, 4), inline: parseInline(content) });
      continue;
    }
    if (isRule(line)) {
      i++;
      put({ type: "rule" });
      continue;
    }
    if (depth < MAX_QUOTE && QUOTE.test(line)) {
      const inner = [];
      for (; i < lines.length && QUOTE.test(lines[i]); i++) inner.push(lines[i].replace(/^ {0,3}> ?/, ""));
      const callout = WIKI && CALLOUT.exec(inner[0]);
      if (callout) {
        put({ type: "callout", kind: callout[1].toLowerCase(), title: callout[2].trim(),
          blocks: parseBlocks(inner.slice(1), depth + 1, seen, base + at + 1) });
      } else put({ type: "quote", blocks: parseBlocks(inner, depth + 1, seen, base + at) });
      continue;
    }
    const align = tableAt(lines, i);
    if (align) {
      const row = (source) => {
        const found = cells(source);
        return align.map((_, column) => parseInline(found[column] || ""));
      };
      const head = row(line);
      let rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && !interrupts(lines, i, depth); i++) {
        if (!rows) continue;  // too large: read to its end, kept as typed
        rows.push(row(lines[i]));
        if (rows.length * align.length > MAX_CELLS) rows = null;
      }
      // Only this table falls back to its text; the rest of the answer keeps its formatting.
      if (rows) put({ type: "table", align, head, rows });
      else put({ type: "paragraph", pre: true, inline: [text(lines.slice(at, i).join("\n"))] });
      continue;
    }
    const item = itemAt(line);
    if (item && item.indent <= 3) {
      const [list, next] = parseList(lines, i, depth, base);
      i = next;
      while (blank(lines[i - 1])) i--;   // blank lines after a list are not part of it
      put(list);
      continue;
    }
    const held = [bare(line)];
    for (i++; i < lines.length && !blank(lines[i]) && !interrupts(lines, i, depth); i++) held.push(bare(lines[i]));
    put({ type: "paragraph", inline: parseInline(held.join("\n")) });
  }
  return blocks;
}

const asIs = (source, line = 1, end = line) => [{ type: "paragraph", pre: true, inline: [text(kw.strip(source))], line, end }];

// A text longer than LIMIT is cut at top-level block boundaries (a blank line outside a fence) into pieces of at
// most LIMIT characters, each read on its own: [from, to) line ranges. A single block longer than LIMIT is a piece
// of its own (and is kept as typed).
export function chunkLines(lines, limit = LIMIT) {
  const pieces = [];
  let start = 0, size = 0, cut = -1, cutSize = 0, open = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (open) {
      const end = FENCE_END.exec(line);
      if (end && end[1][0] === open[0] && end[1].length >= open.length) open = null;
    } else {
      const fence = FENCE.exec(line);
      if (fence) open = fence[1];
      else if (blank(line) && i > start) { cut = i; cutSize = size; }
    }
    size += line.length + 1;
    if (size > limit && cut > start) {
      pieces.push([start, cut]);
      start = cut;
      size -= cutSize;
      cut = -1;
    }
  }
  if (start < lines.length || !pieces.length) pieces.push([start, lines.length]);
  return pieces;
}

// The top-level html and svg fences of lines that were not read: counted all the same, so the blocks after them
// keep the numbers of the server's md.fences.
function countFences(lines, seen) {
  let open = null;
  for (const line of lines) {
    if (open) {
      const end = FENCE_END.exec(line);
      if (end && end[1][0] === open[0] && end[1].length >= open.length) open = null;
      continue;
    }
    const fence = FENCE.exec(line);
    if (!fence) continue;
    open = fence[1];
    const lang = fence[2].toLowerCase();
    const name = PAGE_LANGS.includes(lang) ? "html" : lang;
    if (name === "html" || name === "svg") seen[name]++;
  }
}

export function parse(source, options) {
  const value = options?.partial === true ? kw.settled(source) : String(source ?? "");
  WIKI = options?.wiki === true;
  try {
    const lines = value.split(/\r\n?|\n/);
    if (value.length <= LIMIT) {
      try {
        return parseBlocks(lines, 0, { html: 0, svg: 0 });
      } catch {
        return asIs(value);
      }
    }
    const seen = { html: 0, svg: 0 };
    return chunkLines(lines).flatMap(([from, to]) => {
      const part = lines.slice(from, to);
      const size = part.reduce((sum, line) => sum + line.length + 1, 0);
      const kept = { ...seen };
      if (size <= LIMIT) {
        try {
          return parseBlocks(part, 0, seen, from);
        } catch {
          Object.assign(seen, kept);  // a piece that failed is kept as typed; the others are read as usual
        }
      }
      countFences(part, seen);
      const typed = part.join("\n").replace(/^\n+|\n+$/g, "");
      return typed ? asIs(typed, from + 1, to) : [];
    });
  } finally {
    WIKI = false;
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

// An evidence marker (design 0.7b §4.2); cite.py uses the same pattern.
const CITE = /(?<![A-Za-z0-9_)])\[(\d{1,2}(?:\s*,\s*\d{1,2}){0,4})\](?!\()/g;

function citeNodes(value, ctx) {
  const out = [];
  let last = 0;
  for (const found of value.matchAll(CITE)) {
    if (found.index > last) out.push(value.slice(last, found.index));
    for (const n of found[1].split(",")) {
      const chip = ctx.cite(Number(n));
      if (chip) out.push(chip);
    }
    last = found.index + found[0].length;
  }
  if (last < value.length) out.push(value.slice(last));
  return out;
}

// A wikilink as it was typed.
const wikiText = (node) => `[[${node.target}${node.heading ? `#${node.heading}` : ""}${node.label ? `|${node.label}` : ""}]]`;

// Where a run of inline nodes stands decides which keyword marks it may carry (keywords.js):
//   "prose"  model marks and auto marks (paragraphs, list items, callouts)
//   "model"  model marks only (quoted evidence, table cells unless 표 셀에도 is on)
//   "plain"  none: the markers go and the words stay (headings, table heads, links)
// The auto marks of one block are chosen together, so its caps hold for the whole paragraph.
function autoPlan(nodes) {
  const all = [];
  let explicit = false;
  const walk = (list) => {
    for (const node of list) {
      if (node.type === "kw") explicit = true;
      if (node.type === "text") {
        for (const one of kw.candidates(node.text, undefined, true)) {
          all.push({ ...one, node, term: node.text.slice(one.start, one.end) });
        }
      } else if (node.children && node.type !== "link" && node.type !== "color") {
        walk(node.children);
      }
    }
  };
  walk(nodes);
  if (!all.length) return null;
  const plan = new Map();
  for (const one of kw.chooseProse(all, kw.wordCount(plainText(nodes)), explicit)) {
    if (!plan.has(one.node)) plan.set(one.node, []);
    plan.get(one.node).push(one);
  }
  return plan;
}

function textNodes(value, ctx) {
  return ctx.cite ? citeNodes(value, ctx) : value;
}

function zoned(nodes, ctx, zone) {
  return inlineNodes(nodes, ctx, zone, zone === "prose" && kw.autoOn() && ctx.keywords !== false ? autoPlan(nodes) : null);
}

function inlineNodes(nodes, ctx, zone = "plain", plan = null) {
  return nodes.flatMap((node) => {
    switch (node.type) {
      case "text": {
        const ranges = plan?.get(node);
        if (!ranges) return textNodes(node.text, ctx);
        return kw.paint(node.text, ranges).flatMap((piece) => typeof piece === "string" ? textNodes(piece, ctx) : piece);
      }
      case "kw": return zone !== "plain" && ctx.keywords !== false && kw.modelOn() && kw.kindOn(node.kind)
        ? kw.span(node.kind, node.text) : node.text;
      case "br": return h("br");
      case "wikilink": return ctx.wikilink?.(node) || wikiText(node);
      case "tag": return ctx.tag?.(node) || `#${node.name}`;
      case "code": return ctx.fileRef?.(node.text) || h("code", { class: "md-code" }, node.text);
      case "image": return ctx.image?.(node) || h("span", { class: "md-img" }, `[이미지: ${node.alt}]`);
      case "color": return h("span", { class: "md-color md-color-" + node.color },
        inlineNodes(node.children, ctx, zone, plan));
      case "link": {
        const open = (event) => {
          event.preventDefault();
          ctx.openExternal(node.href);
        };
        // No href: nothing navigates without the confirmation behind openExternal.
        return h("a", { class: "md-link", role: "link", tabindex: "0", title: node.href, onclick: open,
          onkeydown: (event) => { if (event.key === "Enter" && !event.isComposing) open(event); } },
          inlineNodes(node.children, ctx, "plain"));
      }
      case "strong": {
        // Give short, author-emphasised phrases a screen cue without inserting
        // more text nodes into the editor, copies or exported HTML.
        const [child] = node.children;
        const cue = zone === "prose" && ctx.keywords !== false && kw.autoOn() && node.children.length === 1
          && child.type === "text" && child.text.length <= 28 && !plan?.has(child);
        return h("strong", cue ? { class: "md-key-phrase" } : null, inlineNodes(node.children, ctx, zone, plan));
      }
      default: return h(node.type, null, inlineNodes(node.children, ctx, zone, plan));  // em, del
    }
  });
}

// The image that is all a paragraph holds (white space around it aside), or null.
function sole(nodes) {
  const held = nodes.filter((node) => node.type !== "br" && !(node.type === "text" && !node.text.trim()));
  return held.length === 1 && held[0].type === "image" ? held[0] : null;
}

function listNode(block, ctx, zone) {
  return h(block.ordered ? "ol" : "ul", { start: block.ordered && block.start !== 1 ? String(block.start) : null },
    block.items.map((item) => {
      const task = item.checked !== null;
      const li = h("li", { class: task ? "md-task" : null },
        task && h("input", { type: "checkbox", disabled: true, checked: item.checked,
          "aria-label": item.checked ? "완료" : "미완료" }),
        zoned(item.inline, ctx, zone),
        item.children.map((child) => listNode(child, ctx, zone)));
      ctx.item?.(item, li);
      return li;
    }));
}

function blockNodes(blocks, ctx, seen, top, zone = "prose") {
  const nodes = blocks.map((block) => {
    const node = drawBlock(block, ctx, seen, top, zone);
    ctx.block?.(block, node);
    return node;
  });
  return top && ctx.layoutFigures ? ctx.layoutFigures(nodes) : nodes;
}

function drawBlock(block, ctx, seen, top, zone) {
  switch (block.type) {
    case "heading": return h(`h${block.level}`, null, inlineNodes(block.inline, ctx, "plain"));
    case "paragraph": {
      const only = ctx.embed && sole(block.inline);
      return (only && ctx.embed(only)) || h("p", { class: block.pre ? "md-pre" : null },
        block.pre ? inlineNodes(block.inline, ctx, "plain") : zoned(block.inline, ctx, zone));
    }
    case "list": return listNode(block, ctx, zone);
    case "quote": return h("blockquote", null, blockNodes(block.blocks, ctx, seen, false, "model"));
    case "callout": {
      const inner = blockNodes(block.blocks, ctx, seen, false, zone);
      return ctx.callout ? ctx.callout(block, inner) : h("blockquote", null, inner);
    }
    case "rule": return h("hr");
    case "table": {
      const row = (cellsOf, where) => cellsOf.map((cell) => zoned(cell, ctx, where));
      const body = zone === "prose" && kw.cellsOn() ? "prose" : zone === "plain" ? "plain" : "model";
      return ctx.table(numericAlign(block), row(block.head, "plain"), block.rows.map((cells) => row(cells, body)));
    }
    default: {
      if (top && block.lang === "html" && block.index !== null) return ctx.htmlPreview(block.text, block.index);
      if (top && block.lang === "svg" && block.index !== null && ctx.svgPreview) {
        const drawn = ctx.svgPreview(block.text, block.index);
        if (drawn) return drawn;
        return ctx.codeBlock(block.text, { lang: block.lang || sniff(block.text) });
      }
      if (top && (block.lang === "chart" || block.lang === "kpi") && ctx.dataFigure) {
        const figure = ctx.dataFigure(block.lang, block.text);
        if (figure) return figure;
      }
      if (top && block.lang === "mindmap" && ctx.mindmap) return ctx.mindmap(block.text);
      if (top && (block.lang === "mermaid" || block.lang === "diagram" || block.lang === "wave") && ctx.diagram) return ctx.diagram(block.text, block.lang);
      if (top && (block.lang === "kanban" || block.lang === "timeline") && ctx.schedule) return ctx.schedule(block.text, block.lang, block);
      if (top && block.lang === "slides") return ctx.deck(block.text, seen.slides++);
      if (top && block.lang === "show" && ctx.show) {
        const shown = ctx.show(block.text, seen.shows++);
        if (shown) return shown;
        return ctx.codeBlock(block.text, { lang: block.lang || sniff(block.text) });
      }
      if (ctx.diff && (block.lang === "diff" || block.lang === "patch")) return ctx.diff(block.text, seen.diffs++);
      return ctx.codeBlock(block.text, { lang: block.lang || sniff(block.text) });
    }
  }
}

export const render = (blocks, ctx) => blockNodes(blocks, ctx, { slides: 0, diffs: 0, shows: 0 }, true);

export function renderText(source, ctx) {
  try {
    return render(parse(source), ctx);
  } catch (error) {
    console.error(error);
    return [h("p", { class: "md-pre" }, kw.strip(source))];
  }
}

export const PROGRESSIVE = 60000;  // characters: a longer text is drawn into its box in steps
const STEP = 20000;                // characters of source drawn per step

const later = (work) => (typeof requestIdleCallback === "function" ? requestIdleCallback(work, { timeout: 200 })
  : setTimeout(work, 0));

// renderText into `box`, all of it. A text longer than PROGRESSIVE (and a ctx without `cite`, whose numbers must all
// be known when the answer is made) is drawn in steps: the first one now, the rest in later tasks, so that the page
// keeps answering. Nothing is left out; the steps stop when the box has left the page. aria-busy while drawing.
export function renderInto(box, source, ctx) {
  const value = String(source ?? "");
  if (value.length <= PROGRESSIVE || ctx.cite) {
    box.append(...renderText(value, ctx));
    return;
  }
  let blocks;
  try {
    blocks = parse(value);
  } catch (error) {
    console.error(error);
    box.append(h("p", { class: "md-pre" }, value));
    return;
  }
  const lines = value.split(/\r\n?|\n/);
  const sizeOf = (block) => {
    let size = 0;
    for (let i = (block.line || 1) - 1; i < Math.min(block.end || block.line || 1, lines.length); i++) size += lines[i].length + 1;
    return size;
  };
  const seen = { slides: 0, diffs: 0, shows: 0 };
  let next = 0, started = false;
  const step = () => {
    if (started && !box.isConnected) return;  // the turn was taken off the page
    started = true;
    const from = next;
    let size = 0;
    while (next < blocks.length && (next === from || size < STEP)) size += sizeOf(blocks[next++]);
    const part = blocks.slice(from, next);
    try {
      box.append(...blockNodes(part, ctx, seen, true));
    } catch (error) {
      console.error(error);
      const first = (part[0].line || 1) - 1, last = part[part.length - 1].end || lines.length;
      box.append(h("p", { class: "md-pre" }, lines.slice(first, last).join("\n")));
    }
    if (next < blocks.length) later(step);
    else box.removeAttribute("aria-busy");
  };
  if (blocks.length > 1) box.setAttribute("aria-busy", "true");
  step();
}
