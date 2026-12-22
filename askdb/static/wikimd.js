// Pure changes of markdown text for the wiki editor: what a web page or a word processor put on the clipboard as
// markdown, a block turned into another kind, and blocks put in another order. Text in, text out; no page, no DOM.
// The clipboard's HTML is read by the small reader here and only ever becomes characters.

// --- HTML from the clipboard --------------------------------------------------------------------------

const MAX_HTML = 2_000_000;
const TOKEN = /<!--[\s\S]*?-->|<![^>]*>|<\?[^>]*>|<\/?[a-zA-Z](?:"[^"]*"|'[^']*'|[^"'<>])*>|[^<]+|</g;
const VOID = new Set("area base br col embed hr img input link meta source track wbr".split(" "));
const SKIPPED = new Set("script style head title noscript template svg iframe object".split(" "));
const BLOCKS = new Set(("address article aside blockquote body caption dd div dl dt figcaption figure footer h1 h2 h3 h4 h5 h6 "
  + "header hr html li main nav ol p pre section table tbody td tfoot th thead tr ul center").split(" "));
const NAMED = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", ndash: "–", mdash: "—", hellip: "…",
  lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”", middot: "·", bull: "•", times: "×", rarr: "→", larr: "←", copy: "©" };

const decode = (text) => text.replace(/&(#x?[0-9a-fA-F]+|\w+);/g, (whole, name) => {
  if (name[0] !== "#") return NAMED[name] ?? whole;
  const code = name[1] === "x" || name[1] === "X" ? parseInt(name.slice(2), 16) : Number(name.slice(1));
  return code > 0 && code <= 0x10FFFF ? String.fromCodePoint(code) : whole;
});

function attrsOf(source) {
  const out = {};
  for (const m of source.matchAll(/([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)) {
    out[m[1].toLowerCase()] = decode(m[2] ?? m[3] ?? m[4] ?? "");
  }
  return out;
}

// {tag, attrs, kids}; a text is a string.
function parse(html) {
  const root = { tag: "root", attrs: {}, kids: [] };
  const open = [root];
  let skip = "", marker = null;
  // How many of each tag are open: a close or an implied close of a tag that is not open never walks the stack,
  // so thousands of open tags and thousands of stray closes stay linear, not a frozen tab.
  const count = new Map();
  const cut = (i) => {
    for (let j = i; j < open.length; j++) count.set(open[j].tag, count.get(open[j].tag) - 1);
    open.length = i;
  };
  const closeTo = (tags, stop) => {
    if (![...tags].some((tag) => count.get(tag) > 0)) return;
    for (let i = open.length - 1; i > 0 && i > open.length - 256; i--) {   // an implied close is near the top
      if (stop.has(open[i].tag)) return;
      if (tags.has(open[i].tag)) { cut(i); return; }
    }
  };
  for (const [token] of html.matchAll(TOKEN)) {
    if (skip) { if (token.toLowerCase().startsWith(`</${skip}`)) skip = ""; continue; }
    if (token.startsWith("<!")) {   // Word writes its list bullet between these two
      if (/\[if !supportLists\]/i.test(token)) marker = { text: "", node: open[open.length - 1] };
      else if (marker && /\[endif\]/i.test(token)) { marker.node.marker = marker.text.trim(); marker = null; }
      continue;
    }
    if (token.startsWith("<?")) continue;
    if (token.length > 1 && token[0] === "<") {
      const closing = token[1] === "/";
      const tag = /^<\/?([a-zA-Z][\w:-]*)/.exec(token)[1].toLowerCase();
      if (closing) {
        if (count.get(tag) > 0) for (let i = open.length - 1; i > 0; i--) if (open[i].tag === tag) { cut(i); break; }
        continue;
      }
      if (SKIPPED.has(tag)) { if (!token.endsWith("/>")) skip = tag; continue; }
      if (tag === "li") closeTo(new Set(["li"]), new Set(["ul", "ol"]));
      else if (tag === "tr") closeTo(new Set(["tr"]), new Set(["table"]));
      else if (tag === "td" || tag === "th") closeTo(new Set(["td", "th"]), new Set(["tr", "table"]));
      else if (BLOCKS.has(tag)) closeTo(new Set(["p"]), new Set(["td", "th", "li", "div", "blockquote", "table"]));
      const node = { tag, attrs: attrsOf(token.slice(tag.length + 1, -1)), kids: [] };
      open[open.length - 1].kids.push(node);
      if (!VOID.has(tag) && !token.endsWith("/>")) { open.push(node); count.set(tag, (count.get(tag) || 0) + 1); }
      continue;
    }
    if (marker) marker.text += decode(token);
    else open[open.length - 1].kids.push(decode(token));
  }
  return root;
}

const styleOf = (node) => String(node.attrs.style || "").toLowerCase();
const isBlock = (node) => typeof node !== "string" && BLOCKS.has(node.tag);
const flat = (node) => (typeof node === "string" ? node : node.tag === "br" ? "\n" : node.kids.map(flat).join(""));

// Characters that would otherwise be read as markdown.
const escapeText = (text) => text.replace(/[\\`*[\]]/g, "\\$&").replace(/(^|[^\p{L}\p{N}])_|_(?![\p{L}\p{N}])/gu, (m) => m.replace("_", "\\_"))
  .replace(/~~/g, "\\~\\~").replace(/==/g, "\\=\\=");
const escapeStart = (line) => line.replace(/^([ \t]*)(#{1,6} |>|[-+] |\|)/, "$1\\$2").replace(/^([ \t]*\d{1,9})([.)] )/, "$1\\$2");

const around = (text, mark) => {
  const [, lead, body, tail] = /^(\s*)([\s\S]*?)(\s*)$/.exec(text);
  return body && !body.includes("\n") ? `${lead}${mark}${body}${mark}${tail}` : text;
};

// A keyword mark copied from an answer or a page (keywords.js span: class "kw kw-k" … "kw kw-t") goes back to its marker
// `{{k:words}}` (the words as they are: a marker takes no escapes), when they fit one (at most 60 characters, no backtick
// or brace). An automatic mark ("kw-auto") is drawn again by itself, so only its words are kept.
const KW_CLASS = /(?:^|\s)kw-([knwdt])(?:\s|$)/;
function keywordOf(node) {
  if (node.tag !== "span") return null;
  const names = String(node.attrs.class || "");
  if (!/(?:^|\s)kw(?:\s|$)/.test(names) || /(?:^|\s)kw-auto(?:\s|$)/.test(names)) return null;
  return KW_CLASS.exec(names)?.[1] || null;
}

const webAddress = (url) => /^(?:https?:|mailto:)/i.test(url || "");
const address = (url) => (/[()\s<>]/.test(url) ? `<${url.replace(/[<>\s]/g, (c) => encodeURIComponent(c))}>` : url);

function inline(node, on) {
  if (typeof node === "string") return escapeText(node.replace(/[ \t\r\n]+/g, " ").replace(/ /g, " "));
  const tag = node.tag, style = styleOf(node);
  if (/display\s*:\s*none|mso-element\s*:\s*comment/.test(style)) return "";
  if (tag === "br") return "\n";
  if (tag === "img") {
    const alt = escapeText(node.attrs.alt || "");
    return webAddress(node.attrs.src) ? `[${alt || "그림"}](${address(node.attrs.src)})` : alt;
  }
  if (tag === "code" || tag === "tt" || tag === "kbd") {
    const text = flat(node).replace(/\s+/g, " ");
    return text.trim() && !text.includes("`") ? around(text, "`") : escapeText(text);
  }
  const kind = keywordOf(node);
  if (kind) {
    const words = flat(node).replace(/[ \t\r\n]+/g, " ").replace(/\u00a0/g, " ");
    const [, lead, body, tail] = /^(\s*)([\s\S]*?)(\s*)$/.exec(words);
    return body && body.length <= 60 && !/[`{}]/.test(body) ? `${lead}{{${kind}:${body}}}${tail}` : escapeText(words);
  }
  const plain = /font-weight\s*:\s*(normal|400)/.test(style);
  const bold = !on.bold && !plain && (tag === "b" || tag === "strong" || /font-weight\s*:\s*(bold|[6-9]00)/.test(style));
  const italic = !on.italic && (tag === "i" || tag === "em" || /font-style\s*:\s*italic/.test(style));
  const struck = !on.struck && (tag === "s" || tag === "del" || tag === "strike" || /line-through/.test(style));
  const next = { bold: on.bold || bold, italic: on.italic || italic, struck: on.struck || struck };
  let out = node.kids.map((kid) => inline(kid, next)).join("");
  if (isBlock(node)) out = `\n${out}\n`;
  if (tag === "mark") out = around(out, "==");
  if (struck) out = around(out, "~~");
  if (italic) out = around(out, "*");
  if (bold) out = around(out, "**");
  if (tag === "a" && webAddress(node.attrs.href) && out.trim()) {
    const words = out.replace(/\s*\n\s*/g, " ").trim();
    out = `[${words}](${address(node.attrs.href)})`;
  }
  return out;
}

const tidy = (text) => text.split("\n").map((line) => line.replace(/ {2,}/g, " ").replace(/^[ \t\r]+|[ \t\r]+$/g, ""))
  .filter((line) => line.trim());
const paragraph = (nodes, on = {}) => tidy(nodes.map((node) => inline(node, on)).join("")).map(escapeStart).join("\n");

function listLines(node, depth) {
  const lines = [];
  let number = Number(node.attrs.start) || 1;
  for (const item of node.kids) {
    if (typeof item === "string") continue;
    if (item.tag === "ul" || item.tag === "ol") { lines.push(...listLines(item, depth + 1)); continue; }
    const box = find(item, (n) => n.tag === "input" && n.attrs.type === "checkbox");
    const mark = node.tag === "ol" ? `${number++}. ` : box ? `- [${"checked" in box.attrs ? "x" : " "}] ` : "- ";
    const own = item.kids.filter((kid) => typeof kid === "string" || (kid.tag !== "ul" && kid.tag !== "ol"));
    const words = tidy(own.map((kid) => inline(kid, {})).join("")).join(" ");
    const pad = "  ".repeat(depth);
    if (words) lines.push(`${pad}${mark}${words}`);
    for (const inner of item.kids) if (inner.tag === "ul" || inner.tag === "ol") lines.push(...listLines(inner, depth + 1));
  }
  return lines;
}

function find(node, test) {
  for (const kid of node.kids || []) {
    if (typeof kid === "string") continue;
    const hit = test(kid) ? kid : find(kid, test);
    if (hit) return hit;
  }
  return null;
}

function tableBlock(node) {
  const rows = [];
  const walk = (at) => {
    for (const kid of at.kids) {
      if (typeof kid === "string") continue;
      if (kid.tag === "tr") {
        const cells = [];
        for (const cell of kid.kids) {
          if (cell.tag !== "td" && cell.tag !== "th") continue;
          cells.push(tidy(cell.kids.map((n) => inline(n, { bold: cell.tag === "th" })).join("")).join(" ").replace(/\|/g, "\\|"));
          for (let n = 1; n < (Number(cell.attrs.colspan) || 1) && n < 50; n++) cells.push("");
        }
        if (cells.length) rows.push(cells);
      } else if (kid.tag !== "table") walk(kid);
    }
  };
  walk(node);
  if (!rows.length) return "";
  const width = Math.max(...rows.map((row) => row.length));
  const line = (row) => `| ${Array.from({ length: width }, (_, c) => row[c] ?? "").join(" | ")} |`;
  return [line(rows[0]), `| ${Array(width).fill("---").join(" | ")} |`, ...rows.slice(1).map(line)].join("\n");
}

// The blocks of `nodes`, in order; `kind` of each: "list" blocks that follow each other are one list.
function blocksOf(nodes, out) {
  let run = [];
  const flush = () => {
    const text = paragraph(run);
    if (text) out.push({ text });
    run = [];
  };
  for (const node of nodes) {
    if (typeof node === "string") { run.push(node); continue; }
    const tag = node.tag, style = styleOf(node), list = /mso-list\s*:[^;]*level(\d)/.exec(style);
    const deep = !!find(node, isBlock);
    if (list) {   // a list line of Word
      flush();
      const mark = /^(\d{1,9}|[a-zA-Z])[.)]$/.test(node.marker || "") ? `${/^\d/.test(node.marker) ? parseInt(node.marker, 10) : 1}. ` : "- ";
      const words = tidy(node.kids.map((kid) => inline(kid, {})).join("")).join(" ");
      if (words) out.push({ text: `${"  ".repeat(Number(list[1]) - 1)}${mark}${words}`, list: true });
    } else if (/^h[1-6]$/.test(tag)) {
      flush();
      const words = tidy(node.kids.map((kid) => inline(kid, { bold: true })).join("")).join(" ");
      if (words) out.push({ text: `${"#".repeat(Number(tag[1]))} ${words}` });
    } else if (tag === "ul" || tag === "ol") {
      flush();
      const lines = listLines(node, 0);
      if (lines.length) out.push({ text: lines.join("\n") });
    } else if (tag === "table") {
      flush();
      const text = tableBlock(node);
      if (text) out.push({ text });
    } else if (tag === "pre") {
      flush();
      const code = flat(node).replace(/\r\n?/g, "\n").replace(/^\n|\n$/g, "");
      const fence = "`".repeat(Math.max(3, ...[...code.matchAll(/`{3,}/g)].map((m) => m[0].length + 1)));
      if (code.trim()) out.push({ text: `${fence}\n${code}\n${fence}` });
    } else if (tag === "blockquote") {
      flush();
      const inner = blocksOf(node.kids, []);
      if (inner.length) out.push({ text: join(inner).split("\n").map((line) => `> ${line}`.trimEnd()).join("\n") });
    } else if (tag === "hr") {
      flush();
      out.push({ text: "---" });
    } else if (isBlock(node) || deep) {
      flush();
      if (deep) blocksOf(node.kids, out);
      else { const text = paragraph([node]); if (text) out.push({ text }); }
    } else run.push(node);
  }
  flush();
  return out;
}

const join = (blocks) => blocks.reduce((text, block, i) => text + (i ? (block.list && blocks[i - 1].list ? "\n" : "\n\n") : "") + block.text, "");

// Every letter and digit of the plain text stands, in order, in the markdown: nothing was dropped on the way.
function keeps(markdown, plain) {
  const marks = /^[ \t]*(?:[•·o§▪‣◦*-]|\d{1,9}[.)]|[a-zA-Z][.)]|[ivx]+[.)])[ \t]+/gm;
  const chars = (text) => text.replace(/[^\p{L}\p{N}]/gu, "");
  const want = chars(plain.replace(marks, "")), have = chars(markdown);
  let at = 0;
  for (let i = 0; i < want.length; i++) {
    at = have.indexOf(want[i], at) + 1;
    if (!at) return false;
  }
  return true;
}

// The tab-separated copy has empty cells but no indication of which ones were merged.
// Trust the HTML geometry only for a single matching table. Never insert clipboard markup.
export function mergedGrid(html, plain, { allowSimple = false } = {}) {
  const source = String(html || "");
  if (!source || source.length > MAX_HTML || (!allowSimple && !/\b(?:row|col)span\s*=/i.test(source))
      || String(plain || "").length > 60000 || (source.match(/<table[\s>]/gi) || []).length !== 1) return null;
  try {
    const root = parse(source), table = find(root, (n) => n.tag === "table");
    if (!table) return null;
    const records = [];
    const walk = (node) => {
      for (const kid of node.kids) {
        if (typeof kid === "string") continue;
        if (kid.tag === "tr") records.push(kid.kids.filter((v) => v.tag === "td" || v.tag === "th"));
        else walk(kid);
      }
    };
    walk(table);
    if (!records.length || records.length > 2000) return null;
    const rows = records.map(() => []), spans = [], words = [];
    let width = 0, size = 0;
    for (const [r, cells] of records.entries()) {
      let c = 0;
      for (const cell of cells) {
        while (rows[r][c] !== undefined) c++;
        const h = Number(cell.attrs.rowspan ?? 1), w = Number(cell.attrs.colspan ?? 1);
        if (!Number.isInteger(h) || !Number.isInteger(w) || h < 1 || w < 1 || r + h > rows.length
            || c + w > 256 || (c + w) * rows.length > 60000) return null;
        const value = flat(cell).trim().replace(/\s*\n\s*/g, " ");
        words.push(value);
        size += value.length;
        if (size > 60000) return null;
        if (h > 1 || w > 1) spans.push({ r, c, h, w, value });
        for (let i = r; i < r + h; i++) for (let j = c; j < c + w; j++) {
          if (rows[i][j] !== undefined) return null;
          rows[i][j] = i === r && j === c ? value : "";
        }
        c += w;
        width = Math.max(width, c);
      }
    }
    if ((!allowSimple && !spans.length) || !width) return null;
    const compact = (s) => s.replace(/\s/g, "");
    const unquoted = String(plain || "").replace(/(^|[\t\r\n])"((?:[^"]|"")*)"(?=[\t\r\n]|$)/g,
      (_, sep, s) => sep + s.replaceAll('""', '"'));
    if (plain && compact(words.join("")) !== compact(unquoted)) return null;
    // HTML-only copies must not swallow text outside the table, or turn one cell into a table.
    if (allowSimple && (rows.length * width < 2 || !words.some(Boolean)
        || (!plain && compact(flat(root)) !== compact(words.join(""))))) return null;
    for (const row of rows) for (let i = 0; i < width; i++) row[i] ??= "";
    if (!spans.length) return rows;
    const label = (s) => s.length <= 512 && /\p{L}/u.test(s) && !/^[-+.,\d\s%₩$€()]+(?:원|개|명|건)?$/u.test(s);
    const headings = (row) => row.every((s) => !s || label(s));
    const textual = rows.slice(0, 8).map(headings);
    let depth = 1;
    for (const { r, c, h, w, value } of spans) {
      if (r >= depth || !value || value.length > 512) continue;
      if (r + h <= 8 && textual.slice(depth, r + h).every(Boolean)) depth = Math.max(depth, r + h);
      const below = rows[r + h];
      if (w > 1 && below && r + h < 8 && textual[r + h] && below.slice(c, c + w).filter(label).length >= 2) {
        depth = Math.max(depth, r + h + 1);
      }
      size += value.length * (w - 1);
      if (size > 120000) return null;
      for (let j = c + 1; j < c + w; j++) rows[r][j] = value;
    }
    const occupied = rows.map((row) => row.some(Boolean));
    for (const { r, c, h, w, value } of spans) {
      if (r < depth || w !== 1 || !label(value)) continue;
      size += value.length * (h - 1);
      if (size > 120000) return null;
      for (let i = r + 1; i < r + h; i++) if (occupied[i]) rows[i][c] = value;
    }
    const head = rows[0].map((_, c) => rows.slice(0, depth).map((row) => row[c]).filter(Boolean)
      .filter((s, i, all) => !i || s !== all[i - 1]).join(" / "));
    return [head, ...rows.slice(depth)];
  } catch { return null; }
}

// What to paste instead of `plain`, or null: the HTML has no structure markdown could keep, is an editor's or a
// spreadsheet's own, or its markdown would lose words of the plain text.
export function htmlToMarkdown(html, plain) {
  const source = String(html || "");
  if (!source || source.length > MAX_HTML) return null;
  if (!/<(?:h[1-6]|li|strong|em|blockquote|pre|table)[\s>]|<a\s[^>]*href|<[bi][\s>]|mso-list|<span\s[^>]*class=["']?[^"'>]*\bkw-[knwdt]\b/i.test(source)) return null;
  if (/\b(?:row|col)span\s*=/i.test(source) && /<table[\s>]/i.test(source)) {
    const rows = mergedGrid(source, plain);
    if (rows) {
      const line = (row) => '| ' + row.map((s) => escapeText(s).replace(/\|/g, "\\|")).join(" | ") + " |";
      return [line(rows[0]), line(rows[0].map(() => "---")), ...rows.slice(1).map(line)].join("\n");
    }
    if ((source.match(/<table[\s>]/gi) || []).length === 1) return null;
  }
  if (/urn:schemas-microsoft-com:office:excel|google-sheets-html-origin|data-sheets-|vscode/i.test(source)) return null;
  let markdown;
  try {
    markdown = join(blocksOf(parse(source).kids, []));
  } catch {   // e.g. nested past what the engine takes: the plain text it is
    return null;
  }
  return markdown && keeps(markdown, String(plain || "")) ? markdown : null;
}

// --- a block turned into another kind -------------------------------------------------------------------

const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const ITEM = /^([ \t]*)(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[([ xX])\][ \t]+)?/;

// `source` of one block as `kind`: p h1 h2 h3 ul ol task quote callout code. The words stay; only the marks change.
export function turnInto(source, kind) {
  let lines = source.split("\n");
  const fence = FENCE.exec(lines[0]);
  if (kind === "code") {
    if (fence) return source;
    const ticks = "`".repeat(Math.max(3, ...[...source.matchAll(/`{3,}/g)].map((m) => m[0].length + 1)));
    return `${ticks}\n${source}\n${ticks}`;
  }
  let listed = false;
  if (fence) {
    lines = lines.slice(1);
    if (lines.length && lines.at(-1).trim().startsWith(fence[1])) lines.pop();
  } else {
    const callout = /^[ \t]*>[ \t]?\[!\w+\][+-]?[ \t]*(.*)$/.exec(lines[0]);
    if (callout) lines = [...(callout[1] ? [`> ${callout[1]}`] : []), ...lines.slice(1)];
    if (lines.every((line) => !line.trim() || /^[ \t]*>/.test(line))) lines = lines.map((line) => line.replace(/^[ \t]*>[ \t]?/, ""));
    listed = lines.some((line) => ITEM.test(line));
  }
  const items = lines.filter((line) => line.trim()).map((line) => {
    if (fence) return { indent: "", done: " ", text: line };
    const item = ITEM.exec(line);
    return { indent: item ? item[1] : "", done: item?.[2] || " ",
      text: (item ? line.slice(item[0].length) : line).replace(/^[ \t]*#{1,6}[ \t]+/, "") };
  });
  if (!items.length) items.push({ indent: "", done: " ", text: "" });
  if (kind === "p") return items.map((item) => item.text).join(listed ? "\n\n" : "\n");
  if (/^h[123]$/.test(kind)) {
    const mark = "#".repeat(Number(kind[1]));
    return items.map((item, i) => (i === 0 || listed ? `${mark} ${item.text}` : item.text)).join(listed ? "\n\n" : "\n");
  }
  if (kind === "quote") return items.map((item) => `> ${item.text}`).join("\n");
  if (kind === "callout") return ["> [!note]", ...items.map((item) => `> ${item.text}`)].join("\n");
  let n = 0;
  return items.map((item) => `${item.indent}${kind === "ol" ? `${++n}. ` : kind === "task" ? `- [${item.done}] ` : "- "}${item.text}`).join("\n");
}

// --- blocks in another order ----------------------------------------------------------------------------

const APART = /\n[ \t]*\n/;

// The block `ranges[from]` (each [start, end] of `text`) moved to the place `to`: {at, del, ins, caret}. Null when it
// cannot: something that is not drawn (a marker line, a title) stands between the blocks it would pass.
export function reorder(text, ranges, from, to) {
  if (from === to || !ranges[from] || !ranges[to]) return null;
  const lo = Math.min(from, to), hi = Math.max(from, to);
  const pieces = ranges.slice(lo, hi + 1).map(([a, b]) => text.slice(a, b));
  const gaps = [];
  for (let i = lo; i < hi; i++) {
    const gap = text.slice(ranges[i][1], ranges[i + 1][0]);
    if (gap.trim()) return null;
    gaps.push(APART.test(gap) ? gap : "\n\n");
  }
  const [moved] = pieces.splice(from - lo, 1);
  pieces.splice(to - lo, 0, moved);
  const at = ranges[lo][0], end = ranges[hi][1], before = text.slice(0, at), after = text.slice(end);
  const lead = !before || /\n[ \t]*\n[ \t]*$/.test(before) ? "" : before.endsWith("\n") ? "\n" : "\n\n";
  const post = !after.trim() || /^\n[ \t]*\n/.test(after) ? "" : "\n";
  let ins = lead, caret = at;
  pieces.forEach((piece, i) => {
    if (i === to - lo) caret = at + ins.length;
    ins += piece + (gaps[i] || "");
  });
  return { at, del: text.slice(at, end), ins: ins + post, caret };
}

// --- a paragraph's indent -------------------------------------------------------------------------------

// Markdown has no indent for a paragraph, and four spaces would make a code block: a level is one full-width space
// (U+3000) at the start of the line, which any editor shows.
export const INDENT = "\u3000";
const MARKED = /^[ \t]*(?:#|>|\||[-*+](?:[ \t]|$)|\d{1,9}[.)](?:[ \t]|$)|```|~~~|<!--|!\[|(?:[-*_][ \t]*){3,}$)/;

// Whether `line` is a line of a plain paragraph (not a heading, list, quote, table, code fence, rule or picture).
export const isProse = (line) => line.trim() !== "" && !MARKED.test(line);
export const indented = (line, out) => (out ? (line.startsWith(INDENT) ? line.slice(1) : line) : `${INDENT}${line}`);
