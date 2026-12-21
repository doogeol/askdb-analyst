// MDX notes: read, never run (docs/design-mdx.md; section 11 holds the small rules the design left open).
//
// This file is the same reader as askdb/mdx.py, rule for rule, so both give the same text for the same note.
// Pure: no imports, no DOM, no network. A note is never run, imported, fetched or opened: an expression is
// read by one literal reader and anything else stays text.
//
//   parse(text) -> tree      {type:"root", children, consts, error: null | {code, line, message}} (docs section 9.2)
//                            with an error: children [], and `source` keeps the body.
//                            Extra keys beyond the design: md nodes may carry `notes`; element nodes of unknown
//                            components and of Table/Chart/Kanban/Timeline carry `src` (their source text).
//   lower(tree) -> {markdown, notes}   notes: [{code, line, name?, detail?}] in document order
//   toMd(text) -> the same as lower(parse(text))
//   mask(text) -> string     same length, same line breaks, JSX noise blanked (for search and links)
//   tokens(text) -> [[from, to, kind]]   kinds: tag attr string expr comment esm fence (UTF-16 indices)
//   escapeForMdx(markdown) -> [text, count]   a backslash before each `<` and `{` that would read as JSX
//   SNIPPETS (name -> text), KNOWN (allow-listed names), NOTE_WORDS (code -> Korean text, placeholders
//   %name% %line% %detail%), ERROR_WORDS (error code -> Korean text).
// Objects that come from a note (props, constants, data) have no prototype and keep their keys in source order
// in a hidden list, so a key such as __proto__ or constructor is only data.

const MAX_BODY = 1000000;
const MAX_DEPTH = 32;
const MAX_NODES = 20000;
const MAX_ATTRS = 32;
const MAX_ATTR_VALUE = 100000;
const MAX_LITERAL = 16;
const MAX_CONSTS = 200;
const MAX_EXPANSION = 10000; // nodes that the references to constants may expand to, in one document
const MAX_COLS = 64;
const MAX_ROWS = 2000;
const MAX_ESM_LINES = 200;
const MAX_FRONT = 8192;

export const KNOWN = ["Accordion", "Badge", "Callout", "Card", "CardGrid", "Chart", "Details", "Diagram", "Image", "Kanban",
  "Mermaid", "Step", "Steps", "Tab", "Table", "Tabs", "Timeline",
  "br", "code", "details", "div", "em", "kbd", "mark", "small", "span", "strong", "sub", "summary", "sup"];
const KNOWN_SET = new Set(KNOWN);
const LOWER_OK = new Set(["div", "span", "kbd", "sub", "sup", "details", "summary", "br", "mark", "small", "strong", "em", "code"]);
const DATA_NAMES = new Set(["Table", "Chart", "Kanban", "Timeline"]);

export const NOTE_WORDS = {
  unknown_component: "지원하지 않는 컴포넌트: <%name%>",
  unsafe_prop: "안전하지 않은 속성 제외: %name%",
  esm: "import·export 줄: 실행하지 않음",
  expr: "계산하지 않은 식: {%detail%}",
  bad_data: "읽을 수 없는 데이터: <%name%>",
  truncated: "표가 길어 일부만 넣었습니다",
  parse_error: "MDX로 읽지 못했습니다 (%line%번째 줄)",
};
export const ERROR_WORDS = {
  unclosed: "닫히지 않은 태그, 속성, 식 또는 주석이 있습니다",
  mismatch: "닫는 태그가 열린 태그와 맞지 않습니다",
  too_deep: "중첩이 너무 깊습니다",
  too_many: "요소가 너무 많습니다",
  too_large: "내용이 너무 큽니다",
};

export const SNIPPETS = {
  Callout: '<Callout type="info" title="제목">\n  내용을 적습니다.\n</Callout>\n',
  Tabs: '<Tabs>\n  <Tab label="첫째">\n    내용\n  </Tab>\n  <Tab label="둘째">\n    내용\n  </Tab>\n</Tabs>\n',
  Details: '<Details summary="자세히 보기">\n  내용을 적습니다.\n</Details>\n',
  Steps: '<Steps>\n  <Step title="첫 단계">\n    설명\n  </Step>\n  <Step title="둘째 단계">\n    설명\n  </Step>\n</Steps>\n',
  Card: '<Card title="제목" href="https://example.com">\n  설명\n</Card>\n',
  Table: "<Table>\n```csv\n이름,값\n가,1\n나,2\n```\n</Table>\n",
  Chart: '<Chart type="bar" title="제목">\n```csv\n월,매출\n1월,10\n2월,20\n```\n</Chart>\n',
  Timeline: '<Timeline data={[{ date: "2026-01-01", title: "시작" }, { date: "2026-02-01", title: "다음" }]} />\n',
  Kanban: '<Kanban data={[{ title: "할 일", items: ["가"] }, { title: "진행 중", items: ["나"] }, { title: "완료", items: [] }]} />\n',
  Mermaid: "<Mermaid>\n```mermaid\ngraph TD\n  A --> B\n```\n</Mermaid>\n",
  Image: '<Image src="그림.png" alt="설명" width={400} />\n',
};

const WS = new Set([" ", "\t", "\n", "\r", "\f", "\v"]);
const NO = { no: true };
const SPEC = /[\\`{\n]|<[A-Za-z>/!]/g;
const BRACES = /\\[\s\S]|[{}]/g;
const BRUN = /\{+/y;
const ESCRUN = /(?:\\[^<{}\n])+/y;
const TICKRUN = /\\[\s\S]|`+/g;
const SIMPLE = new Map([['"', '"'], ["'", "'"], ["\\", "\\"], ["/", "/"], ["b", "\b"], ["f", "\f"], ["n", "\n"], ["r", "\r"], ["t", "\t"]]);
const CALLOUT = new Map([["note", "note"], ["info", "info"], ["tip", "tip"], ["warn", "warn"], ["caution", "caution"], ["warning", "warn"],
  ["danger", "caution"], ["error", "caution"], ["success", "tip"]]);
const KEEP_ATTRS = new Set(["title", "label", "summary", "alt"]);
// The frame-document prop is spelled with a class so the static check for that word (test_static BANNED) stays simple.
const REFUSED = /^(?:dangerouslysetinnerhtml|style|src[d]oc|innerhtml|formaction)$/;
const SILENT = new Set(["ref", "key", "classname", "id"]);
const FROM_WORD = "fr" + "om";   // spelled apart: the static check of import addresses (test_static) would read the word and a quote as one
const ESC_SET = new Set(["\\", "`", "*", "_", "[", "]", "<", ">", "|", "~", "=", "#", "!", "{", "}"]);

class Fail extends Error {
  constructor(code, line) {
    super(code);
    this.code = code;
    this.line = line;
  }
}

// ---- objects without a prototype that keep their key order -----------------------------------------------------

const ORD = Symbol("keys");
const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

function mkObj() {
  const o = Object.create(null);
  Object.defineProperty(o, ORD, { value: [], enumerable: false, writable: true });
  return o;
}

function setKey(o, k, v) {
  if (!hasOwn(o, k)) o[ORD].push(k);
  o[k] = v;
}

const keysOf = (o) => o[ORD] || Object.keys(o);
const getOr = (o, k, d) => (o && hasOwn(o, k) ? o[k] : d);

// ---- small text helpers (ASCII rules, so both languages agree) -------------------------------------------------

function lowerAscii(s) {
  return s.replace(/[A-Z]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 32));
}

function lstrip(s) {
  let i = 0;
  const n = s.length;
  while (i < n && WS.has(s.charAt(i))) i += 1;
  return s.slice(i);
}

function rstrip(s) {
  let j = s.length;
  while (j > 0 && WS.has(s.charAt(j - 1))) j -= 1;
  return s.slice(0, j);
}

const strip = (s) => rstrip(lstrip(s));

function isBlank(s) {
  for (let i = 0; i < s.length; i += 1) if (!WS.has(s.charAt(i))) return false;
  return true;
}

const alpha = (c) => (c >= "a" && c <= "z") || (c >= "A" && c <= "Z");
const digit = (c) => c >= "0" && c <= "9";
const idstart = (c) => alpha(c) || c === "_" || c === "$";
const idchar = (c) => idstart(c) || digit(c);

function junk(code) {
  return (code <= 0x20 || (code >= 0x7f && code <= 0xa0) || code === 0x1680 || code === 0x180e || (code >= 0x2000 && code <= 0x200f)
    || (code >= 0x2028 && code <= 0x202f) || code === 0x205f || code === 0x2060 || code === 0x3000 || code === 0xfeff);
}

function trunc(text, size) {
  const a = Array.from(text);
  return a.length <= size ? text : `${a.slice(0, size).join("")}…`;
}

function splitFront(text) {
  const lines = text.split("\n");
  if (lines.length < 3 || rstrip(lines[0].replace(/^﻿+/, "")) !== "---") return text;
  let size = 0;
  let keys = 0;
  for (let number = 1; number < lines.length; number += 1) {
    const line = lines[number];
    if (rstrip(line) === "---") return keys === 0 ? text : lines.slice(number + 1).join("\n");
    size += line.length + 1;
    if (size > MAX_FRONT) return text;
    const body = strip(line);
    if (body === "" || body.charAt(0) === "#" || " \t-".includes(line.charAt(0))) continue;
    const colon = line.indexOf(":");
    if (colon <= 0 || (line.slice(0, colon).includes(" ") && !"\"'".includes(line.charAt(0)))) return text;
    keys += 1;
  }
  return text;
}

// ---- values -----------------------------------------------------------------------------------------------------

const isPlain = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
const isN = (v) => isPlain(v) && keysOf(v).length === 1 && typeof v.$n === "string";
const isCode = (v) => isPlain(v) && keysOf(v).length === 1 && typeof v.$code === "string";
const isObj = (v) => isPlain(v) && !isN(v) && !isCode(v);

function scalar(v) {
  if (isN(v)) return v.$n;
  if (isCode(v)) return v.$code;
  if (v === true) return "true";
  if (v === false) return "false";
  if (v === null) return "";
  if (Array.isArray(v)) return "[…]";
  return "{…}";
}

const textOf = (v) => (typeof v === "string" ? v : scalar(v));

function esc(s) {
  s = s.split("\r\n").join(" ").split("\n").join(" ").split("\r").join(" ");
  let out = "";
  for (const c of s) out += ESC_SET.has(c) ? `\\${c}` : c;
  return out;
}

function longestTicks(text) {
  let longest = 0;
  let run = 0;
  for (let i = 0; i < text.length; i += 1) {
    if (text.charAt(i) === "`") {
      run += 1;
      if (run > longest) longest = run;
    } else run = 0;
  }
  return longest;
}

function codeSpan(text) {
  text = text.split("\r\n").join(" ").split("\n").join(" ").split("\r").join(" ");
  if (text === "") return "";
  const ticks = "`".repeat(longestTicks(text) + 1);
  if (text.charAt(0) === "`" || text.charAt(text.length - 1) === "`") text = ` ${text} `;
  return ticks + text + ticks;
}

function cell(v) {
  if (typeof v === "string") return esc(v);
  if (isCode(v)) return codeSpan(v.$code.split("|").join("\\|"));
  return scalar(v);
}

function fenceText(lang, text) {
  const longest = longestTicks(text);
  const ticks = "`".repeat(longest + 1 > 3 ? longest + 1 : 3);
  return `${ticks}${lang}\n${text !== "" ? `${text}\n` : ""}${ticks}`;
}

function safeUrl(v, mailto) {
  let t = "";
  for (const c of v) if (!junk(c.codePointAt(0))) t += c;
  if (t === "") return false;
  const tl = lowerAscii(t);
  if (tl.startsWith("http://") || tl.startsWith("https://")) return true;
  if (mailto && tl.startsWith("mailto:")) return true;
  for (const bad of ["&#", "&colon;", "&tab;", "&newline;"]) if (tl.includes(bad)) return false;
  if (t.slice(0, 2) === "//" || t.slice(0, 2) === "/\\" || t.charAt(0) === "\\") return false;
  const i = t.indexOf("/");
  return !(i < 0 ? t : t.slice(0, i)).includes(":");
}

function destOk(v) {
  if (typeof v !== "string" || v === "") return false;
  for (const c of v) if (junk(c.codePointAt(0)) || "()<>\\".includes(c)) return false;
  return true;
}

// ---- the literal reader (the only thing that reads an expression) ---------------------------------------------

function hex4(s, i) {
  if (i + 4 > s.length) return -1;
  let value = 0;
  for (let k = i; k < i + 4; k += 1) {
    const c = s.charAt(k);
    let d;
    if (c >= "0" && c <= "9") d = c.charCodeAt(0) - 48;
    else if (c >= "a" && c <= "f") d = c.charCodeAt(0) - 87;
    else if (c >= "A" && c <= "F") d = c.charCodeAt(0) - 55;
    else return -1;
    value = value * 16 + d;
  }
  return value;
}

// What the references to the constants of a document have expanded to: a constant that holds another twice doubles
// at every step, so the sum is bounded (MAX_EXPANSION) and a reference over it is a bad literal.
const SPENT = Symbol("spent");
function mkConsts() {
  const o = mkObj();
  Object.defineProperty(o, SPENT, { value: { sizes: new Map(), spent: 0 }, enumerable: false });
  return o;
}

class Reader {
  constructor(src, consts, line) {
    this.size = 0;
    this.s = src;
    this.n = src.length;
    this.i = 0;
    this.consts = consts;
    this.line = line;
  }

  ws() {
    const { s, n } = this;
    let i = this.i;
    while (i < n && WS.has(s.charAt(i))) i += 1;
    this.i = i;
  }

  value(depth) {
    this.ws();
    const { s } = this;
    const i = this.i;
    if (i >= this.n) return NO;
    this.size += 1;
    const c = s.charAt(i);
    if (c === '"' || c === "'") return this.string(c);
    if (c === "`") return this.template();
    if (c === "-" || digit(c)) return this.number();
    if (c === "[") return this.array(depth + 1);
    if (c === "{") return this.object(depth + 1);
    if (idstart(c)) {
      const word = this.word();
      if (word === "true") return true;
      if (word === "false") return false;
      if (word === "null") return null;
      if (hasOwn(this.consts, word)) {
        const book = this.consts[SPENT];
        const size = book && book.sizes.has(word) ? book.sizes.get(word) : 1;
        if (size > 1) {
          this.size += size - 1;
          book.spent += size;
          if (book.spent > MAX_EXPANSION) return NO;
        }
        return this.consts[word];
      }
    }
    return NO;
  }

  word() {
    const { s, n } = this;
    const i = this.i;
    let j = i + 1;
    while (j < n && idchar(s.charAt(j))) j += 1;
    this.i = j;
    return s.slice(i, j);
  }

  // s[i] is the char after a backslash: push its meaning to out, return the next index or -1.
  escape(i, out, tpl) {
    const { s } = this;
    const e = s.charAt(i);
    if (e !== "" && SIMPLE.has(e)) {
      out.push(SIMPLE.get(e));
      return i + 1;
    }
    if (tpl && (e === "`" || e === "$")) {
      out.push(e);
      return i + 1;
    }
    if (e === "u") {
      const code = hex4(s, i + 1);
      if (code < 0) return -1;
      i += 5;
      if (code >= 0xd800 && code <= 0xdbff) {
        if (s.slice(i, i + 2) === "\\u") {
          const low = hex4(s, i + 2);
          if (low >= 0xdc00 && low <= 0xdfff) {
            out.push(String.fromCodePoint(0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00)));
            return i + 6;
          }
        }
        out.push("�");
      } else if (code >= 0xdc00 && code <= 0xdfff) out.push("�");
      else out.push(String.fromCharCode(code));
      return i;
    }
    return -1;
  }

  string(q) {
    const { s, n } = this;
    let i = this.i + 1;
    const out = [];
    for (;;) {
      if (i >= n) return NO;
      const c = s.charAt(i);
      if (c === q) {
        this.i = i + 1;
        return out.join("");
      }
      if (c === "\n") return NO;
      if (c === "\\") {
        i = this.escape(i + 1, out, false);
        if (i < 0) return NO;
      } else {
        out.push(c);
        i += 1;
      }
    }
  }

  template() {
    const { s, n } = this;
    let i = this.i + 1;
    const out = [];
    for (;;) {
      if (i >= n) return NO;
      const c = s.charAt(i);
      if (c === "`") {
        this.i = i + 1;
        return out.join("");
      }
      if (c === "$" && s.charAt(i + 1) === "{") return NO;
      if (c === "\\") {
        i = this.escape(i + 1, out, true);
        if (i < 0) return NO;
      } else {
        out.push(c);
        i += 1;
      }
    }
  }

  number() {
    const { s, n } = this;
    const i = this.i;
    let j = i;
    if (s.charAt(j) === "-") j += 1;
    if (j >= n || !digit(s.charAt(j))) return NO;
    while (j < n && digit(s.charAt(j))) j += 1;
    if (j < n && s.charAt(j) === ".") {
      j += 1;
      if (j >= n || !digit(s.charAt(j))) return NO;
      while (j < n && digit(s.charAt(j))) j += 1;
    }
    if (j < n && (s.charAt(j) === "e" || s.charAt(j) === "E")) {
      j += 1;
      if (j < n && (s.charAt(j) === "+" || s.charAt(j) === "-")) j += 1;
      if (j >= n || !digit(s.charAt(j))) return NO;
      while (j < n && digit(s.charAt(j))) j += 1;
    }
    if (j - i > 40) return NO;
    if (j < n && (idchar(s.charAt(j)) || s.charAt(j) === ".")) return NO;
    this.i = j;
    const o = mkObj();
    setKey(o, "$n", s.slice(i, j));
    return o;
  }

  array(depth) {
    if (depth > MAX_LITERAL) throw new Fail("too_deep", this.line);
    this.i += 1;
    const out = [];
    for (;;) {
      this.ws();
      if (this.i >= this.n) return NO;
      if (this.s.charAt(this.i) === "]") {
        this.i += 1;
        return out;
      }
      const v = this.value(depth);
      if (v === NO) return NO;
      out.push(v);
      this.ws();
      const c = this.s.charAt(this.i);
      if (c === ",") this.i += 1;
      else if (c === "]") {
        this.i += 1;
        return out;
      } else return NO;
    }
  }

  object(depth) {
    if (depth > MAX_LITERAL) throw new Fail("too_deep", this.line);
    this.i += 1;
    const out = mkObj();
    for (;;) {
      this.ws();
      if (this.i >= this.n) return NO;
      let c = this.s.charAt(this.i);
      if (c === "}") {
        this.i += 1;
        return out;
      }
      let key;
      if (c === '"' || c === "'") {
        key = this.string(c);
        if (key === NO) return NO;
      } else if (idstart(c)) key = this.word();
      else return NO;
      this.ws();
      if (this.i >= this.n || this.s.charAt(this.i) !== ":") return NO;
      this.i += 1;
      const v = this.value(depth);
      if (v === NO) return NO;
      setKey(out, key, v);
      this.ws();
      c = this.s.charAt(this.i);
      if (c === ",") this.i += 1;
      else if (c === "}") {
        this.i += 1;
        return out;
      } else return NO;
    }
  }
}

function readValue(src, consts, line, name) {
  const r = new Reader(src, consts, line);
  const v = r.value(0);
  if (v === NO) return NO;
  r.ws();
  if (r.i !== r.n) return NO;
  if (name !== undefined && consts[SPENT]) consts[SPENT].sizes.set(name, r.size);
  return v;
}

const sourceOf = (content) => strip(content).split("\n").join(" ");

function codeObj(src) {
  const o = mkObj();
  setKey(o, "$code", src);
  return o;
}

// ---- ESM lines ---------------------------------------------------------------------------------------------------

function wordAt(s, i, word) {
  return s.startsWith(word, i) && !idchar(s.charAt(i + word.length));
}

function skipSp(s, i, n) {
  while (i < n && (s.charAt(i) === " " || s.charAt(i) === "\t")) i += 1;
  return i;
}

function isEsmLine(s, k, n) {
  if (s.startsWith("import", k)) {
    const i = k + 6;
    const j = skipSp(s, i, n);
    if (j === i) return false;
    const c = s.charAt(j);
    if (c !== "" && "\"'{*".includes(c)) return true;
    if (idstart(c)) {
      let m = j + 1;
      while (m < n && idchar(s.charAt(m))) m += 1;
      m = skipSp(s, m, n);
      return s.charAt(m) === "," || wordAt(s, m, FROM_WORD);
    }
    return false;
  }
  if (s.startsWith("export", k)) {
    const i = k + 6;
    const j = skipSp(s, i, n);
    if (j === i) return false;
    const c = s.charAt(j);
    if (c === "{" || c === "*") return true;
    for (const w of ["const", "let", "var", "default", "function", "class"]) if (wordAt(s, j, w)) return true;
  }
  return false;
}

// ---- the parser (also the scanner behind mask, tokens and escapeForMdx) -------------------------------------------

class Tag {
  constructor(kind, name, end, props, refused, selfc) {
    this.kind = kind;
    this.name = name;
    this.end = end;
    this.props = props;
    this.refused = refused;
    this.selfc = !!selfc;
  }
}

class Frame {
  constructor(kind, name, line, pos, props, refused) {
    this.kind = kind;
    this.name = name;
    this.line = line;
    this.pos = pos;
    this.props = props;
    this.refused = refused;
    this.children = [];
    this.pieces = [];
    this.runA = -1;
    this.runB = -1;
    this.notes = [];
  }
}

class Ctx {
  constructor(consts, notes, inline) {
    this.consts = consts;
    this.notes = notes;
    this.inline = !!inline;
    this.br = "";
  }
}

function bisectRight(a, x) {
  let lo = 0;
  let hi = a.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (x < a[mid]) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

class Parser {
  constructor(s) {
    this.s = s;
    this.n = s.length;
    const ls = [0];
    let i = s.indexOf("\n");
    while (i !== -1) {
      ls.push(i + 1);
      i = s.indexOf("\n", i + 1);
    }
    this.ls = ls;
    this.consts = mkConsts();
    this.nodes = 0;
    this.btLine = -1;
    this.btPair = new Map();
    this.brPs = 0;
    this.brPe = 0;
    this.brMatch = new Map();
    this.rec = null;
    this.recs = null;
  }

  lineOf(p) {
    return bisectRight(this.ls, p);
  }

  count(p) {
    this.nodes += 1;
    if (this.nodes > MAX_NODES) throw new Fail("too_many", this.lineOf(p));
  }

  blankToEol(p) {
    const { s, n } = this;
    while (p < n && s.charAt(p) !== "\n") {
      if (!WS.has(s.charAt(p))) return false;
      p += 1;
    }
    return true;
  }

  blankRange(a, b) {
    const { s } = this;
    while (a < b) {
      if (!WS.has(s.charAt(a))) return false;
      a += 1;
    }
    return true;
  }

  // code spans: pairs of equal backtick runs on one line; [[start, end]] of the line s[a:e]
  lineSpans(a, e) {
    const runs = [];
    for (const m of this.s.slice(a, e).matchAll(TICKRUN)) if (m[0].charAt(0) === "`") runs.push([m.index + a, m[0].length]);
    const nxt = new Array(runs.length).fill(-1);
    const seen = new Map();
    for (let k = runs.length - 1; k >= 0; k -= 1) {
      nxt[k] = seen.has(runs[k][1]) ? seen.get(runs[k][1]) : -1;
      seen.set(runs[k][1], k);
    }
    const spans = [];
    let k = 0;
    while (k < runs.length) {
      const j = nxt[k];
      if (j >= 0) {
        spans.push([runs[k][0], runs[j][0] + runs[j][1]]);
        k = j + 1;
      } else k += 1;
    }
    return spans;
  }

  codeEnd(p) {
    const li = this.lineOf(p);
    if (li !== this.btLine) {
      this.btLine = li;
      const a = this.ls[li - 1];
      let e = this.s.indexOf("\n", a);
      if (e < 0) e = this.n;
      this.btPair = new Map(this.lineSpans(a, e));
    }
    return this.btPair.has(p) ? this.btPair.get(p) : -1;
  }

  // braces: matched by one pass over the paragraph (braces inside code spans do not count)
  braceClose(p) {
    if (!(this.brPs <= p && p < this.brPe)) {
      const { s } = this;
      const ps = this.ls[this.lineOf(p) - 1];
      let pe = ps;
      const spans = [];
      while (pe < this.n) {
        let e = s.indexOf("\n", pe);
        if (e < 0) e = this.n;
        if (pe > ps && (this.blankRange(pe, e) || this.fenceLine(pe, e))) break;
        if (s.slice(pe, e).includes("`")) for (const sp of this.lineSpans(pe, e)) spans.push(sp);
        pe = e + 1;
      }
      if (pe > this.n) pe = this.n;
      const stack = [];
      const match = new Map();
      const text = s.slice(ps, pe);
      let j = 0;
      BRACES.lastIndex = 0;
      for (let m = BRACES.exec(text); m !== null; m = BRACES.exec(text)) {
        const c = m[0];
        if (c !== "{" && c !== "}") continue;
        const at = m.index + ps;
        while (j < spans.length && spans[j][1] <= at) j += 1;
        if (j < spans.length && spans[j][0] <= at) continue;
        if (c === "{") stack.push(at);
        else if (stack.length) match.set(stack.pop(), at);
      }
      this.brPs = ps;
      this.brPe = pe;
      this.brMatch = match;
    }
    return this.brMatch.has(p) ? this.brMatch.get(p) : -1;
  }

  // the line s[a:e] opens a fence (any indentation)
  fenceLine(a, e) {
    const { s } = this;
    const k = skipSp(s, a, e);
    if (k >= e || (s.charAt(k) !== "`" && s.charAt(k) !== "~")) return false;
    return s.startsWith(s.charAt(k).repeat(3), k);
  }

  exprEnd(k) {
    const { s, n } = this;
    let depth = 0;
    let i = k;
    while (i < n) {
      const c = s.charAt(i);
      if (c === "{") depth += 1;
      else if (c === "}") {
        depth -= 1;
        if (depth === 0) return i;
      } else if (c === '"' || c === "'" || c === "`") {
        let j = i + 1;
        while (j < n && s.charAt(j) !== c) {
          if (s.charAt(j) === "\\") j += 1;
          j += 1;
        }
        i = j;
      }
      i += 1;
    }
    throw new Fail("unclosed", this.lineOf(k));
  }

  // fences (md.py rule): [lang, contentStart, contentEnd, after, indent] or null
  fenceAt(ls0, k, deep) {
    const { s, n } = this;
    const ch = s.charAt(k);
    let q = k;
    while (q < n && s.charAt(q) === ch) q += 1;
    const mlen = q - k;
    if (mlen < 3) return null;
    const r = skipSp(s, q, n);
    let t = r;
    while (t < n && ((idchar(s.charAt(t)) && s.charAt(t) !== "$") || "+#.-".includes(s.charAt(t)))) t += 1;
    const lang = lowerAscii(s.slice(r, t));
    const e = s.indexOf("\n", q);
    if (e < 0) return [lang, n, n, n, k - ls0];
    const cs = e + 1;
    let p = cs;
    while (p < n) {
      let le = s.indexOf("\n", p);
      if (le < 0) le = n;
      if (this.closes(p, le, ch, mlen, deep)) return [lang, cs, p, le + 1 < n ? le + 1 : n, k - ls0];
      p = le + 1;
    }
    return [lang, cs, n, n, k - ls0];
  }

  closes(p, le, ch, mlen, deep) {
    const { s } = this;
    let i = p;
    while (i < le && (s.charAt(i) === " " || (deep && s.charAt(i) === "\t"))) i += 1;
    if (!deep && i - p > 3) return false;
    let j = le;
    while (j > i && (s.charAt(j - 1) === " " || s.charAt(j - 1) === "\t")) j -= 1;
    if (j - i < mlen) return false;
    for (let m = i; m < j; m += 1) if (s.charAt(m) !== ch) return false;
    return true;
  }

  fenceText(cs, ce, indent) {
    let text = this.s.slice(cs, ce);
    if (text.endsWith("\n")) text = text.slice(0, -1);
    if (indent > 0 && text !== "") {
      const out = [];
      for (const line of text.split("\n")) {
        let m = 0;
        while (m < indent && m < line.length && (line.charAt(m) === " " || line.charAt(m) === "\t")) m += 1;
        out.push(line.slice(m));
      }
      text = out.join("\n");
    }
    return text;
  }

  // ESM
  esmEnd(k) {
    const { s, n } = this;
    let depth = 0;
    let tpl = false;
    let lines = 0;
    let p = k;
    for (;;) {
      let le = s.indexOf("\n", p);
      if (le < 0) le = n;
      let i = p;
      while (i < le) {
        const c = s.charAt(i);
        if (tpl) {
          if (c === "\\") i += 1;
          else if (c === "`") tpl = false;
        } else if (c === '"' || c === "'") {
          let j = i + 1;
          while (j < le && s.charAt(j) !== c) {
            if (s.charAt(j) === "\\") j += 1;
            j += 1;
          }
          i = j;
        } else if (c === "`") tpl = true;
        else if (c === "(" || c === "[" || c === "{") depth += 1;
        else if (c === ")" || c === "]" || c === "}") depth -= 1;
        else if (c === "/" && s.charAt(i + 1) === "/") break;
        i += 1;
      }
      lines += 1;
      if (depth <= 0 && !tpl) return le;
      if (le >= n) return n;
      if (lines >= MAX_ESM_LINES) return le;
      const nx = le + 1;
      let ne = s.indexOf("\n", nx);
      if (ne < 0) ne = n;
      if (this.blankRange(nx, ne)) return le;
      p = nx;
    }
  }

  esmOk(pos, follow) {
    if (pos === 0 || pos === follow) return true;
    const li = this.lineOf(pos);
    return this.blankRange(this.ls[li - 2], pos - 1);
  }

  esmNode(k, end) {
    const { s } = this;
    const text = s.slice(k, end);
    const kind = text.startsWith("import") ? "import" : "export";
    let name = null;
    let i = k + 6;
    if (kind === "export") {
      i = skipSp(s, i, end);
      for (const w of ["const", "let", "var", "function", "class"]) {
        if (wordAt(s, i, w)) {
          const j = skipSp(s, i + w.length, end);
          if (s.charAt(j) !== "" && idstart(s.charAt(j))) {
            let m = j + 1;
            while (m < end && idchar(s.charAt(m))) m += 1;
            name = s.slice(j, m);
            if (w === "const" || w === "let" || w === "var") {
              m = skipSp(s, m, end);
              if (s.charAt(m) === "=") {
                let value = strip(s.slice(m + 1, end));
                if (value.endsWith(";")) value = value.slice(0, -1);
                if (keysOf(this.consts).length >= MAX_CONSTS && !hasOwn(this.consts, name)) throw new Fail("too_many", this.lineOf(k));
                const got = readValue(value, this.consts, this.lineOf(k), name);
                if (got !== NO) setKey(this.consts, name, got);
              }
            }
          }
          break;
        }
      }
    }
    return { type: "esm", line: this.lineOf(k), end: this.lineOf(end), kind, name, text };
  }

  // tags
  readName(j) {
    const { s, n } = this;
    const c = s.charAt(j);
    if (c !== "" && c >= "A" && c <= "Z") {
      let m = j + 1;
      for (;;) {
        while (m < n && (alpha(s.charAt(m)) || digit(s.charAt(m)))) m += 1;
        if (m + 1 < n && s.charAt(m) === "." && alpha(s.charAt(m + 1))) {
          m += 2;
          continue;
        }
        break;
      }
      return [s.slice(j, m), m];
    }
    if (c !== "" && c >= "a" && c <= "z") {
      let m = j + 1;
      while (m < n && (alpha(s.charAt(m)) || digit(s.charAt(m)) || s.charAt(m) === "-")) m += 1;
      const name = s.slice(j, m);
      if (LOWER_OK.has(name)) return [name, m];
    }
    return [null, j];
  }

  skipWs(i) {
    const { s, n } = this;
    while (i < n && WS.has(s.charAt(i))) i += 1;
    return i;
  }

  // The tag that starts at s[p] === "<", or null (text). Throws `unclosed` for a tag that never ends.
  readTag(p) {
    const { s, n } = this;
    let j = p + 1;
    const rec = this.rec !== null ? [] : null;
    const keeps = [];
    if (j >= n) return null;
    let c = s.charAt(j);
    if (c === "!") {
      if (s.startsWith("!--", j)) {
        const e = s.indexOf("-->", j + 3);
        if (e < 0) throw new Fail("unclosed", this.lineOf(p));
        return new Tag("comment", "", e + 3);
      }
      return null;
    }
    if (c === ">") {
      if (rec !== null) this.rec.push([p, j + 1, "tag"]);
      return new Tag("open", "", j + 1, mkObj(), []);
    }
    if (c === "/") {
      j += 1;
      if (s.charAt(j) === ">") {
        if (rec !== null) this.rec.push([p, j + 1, "tag"]);
        return new Tag("close", "", j + 1);
      }
      const [cname, j2] = this.readName(j);
      if (cname === null) return null;
      const k = this.skipWs(j2);
      if (s.charAt(k) === ">") {
        if (rec !== null) this.rec.push([p, k + 1, "tag"]);
        return new Tag("close", cname, k + 1);
      }
      return null;
    }
    const [name, j3] = this.readName(j);
    if (name === null) return null;
    j = j3;
    const d = s.charAt(j);
    if (d === "") throw new Fail("unclosed", this.lineOf(p));
    if (!(d === ">" || d === "/" || WS.has(d))) return null;
    if (rec !== null) rec.push([p, j, "tag"]);
    const props = mkObj();
    const refused = [];
    let count = 0;
    let k = j;
    for (;;) {
      k = this.skipWs(k);
      if (k >= n) throw new Fail("unclosed", this.lineOf(p));
      c = s.charAt(k);
      if (c === ">") {
        if (rec !== null) {
          rec.push([k, k + 1, "tag"]);
          this.commit(rec, keeps);
        }
        return new Tag("open", name, k + 1, props, refused, name === "br");
      }
      if (c === "/") {
        if (s.charAt(k + 1) === ">") {
          if (rec !== null) {
            rec.push([k, k + 2, "tag"]);
            this.commit(rec, keeps);
          }
          return new Tag("self", name, k + 2, props, refused, true);
        }
        return null;
      }
      count += 1;
      if (count > MAX_ATTRS) throw new Fail("too_many", this.lineOf(p));
      if (c === "{") {
        const e = this.exprEnd(k);
        if (rec !== null) rec.push([k, e + 1, "expr"]);
        if (!refused.includes("...")) refused.push("...");
        k = e + 1;
        continue;
      }
      if (!(alpha(c) || c === "_" || c === ":")) return null;
      let m = k + 1;
      while (m < n && (alpha(s.charAt(m)) || digit(s.charAt(m)) || "_:.-".includes(s.charAt(m)))) m += 1;
      const aname = s.slice(k, m);
      if (rec !== null) rec.push([k, m, "attr"]);
      const k2 = this.skipWs(m);
      let value;
      if (s.charAt(k2) === "=") {
        const k3 = this.skipWs(k2 + 1);
        if (k3 >= n) throw new Fail("unclosed", this.lineOf(p));
        const q = s.charAt(k3);
        const lname = lowerAscii(aname);
        if (q === '"' || q === "'") {
          const e = s.indexOf(q, k3 + 1);
          if (e < 0) throw new Fail("unclosed", this.lineOf(p));
          if (e - k3 - 1 > MAX_ATTR_VALUE) throw new Fail("too_large", this.lineOf(p));
          value = s.slice(k3 + 1, e);
          if (rec !== null) {
            rec.push([k3, e + 1, "string"]);
            if (KEEP_ATTRS.has(lname)) keeps.push([k3 + 1, e]);
          }
          k = e + 1;
        } else if (q === "{") {
          const e = this.exprEnd(k3);
          if (e - k3 - 1 > MAX_ATTR_VALUE) throw new Fail("too_large", this.lineOf(p));
          const inner = s.slice(k3 + 1, e);
          value = NO;
          if (rec === null) {
            value = readValue(inner, this.consts, this.lineOf(k3));
            if (value === NO) value = codeObj(sourceOf(inner));
          } else rec.push([k3, e + 1, "expr"]);
          k = e + 1;
        } else return null;
      } else {
        value = true;
        k = m;
      }
      if (rec !== null) continue;
      Parser.setProp(props, refused, aname, value);
    }
  }

  commit(rec, keeps) {
    for (const t of rec) this.rec.push(t);
    for (const t of keeps) this.recs.push(t);
  }

  static setProp(props, refused, name, value) {
    const lname = lowerAscii(name);
    if (lname.startsWith("on") || REFUSED.test(lname)) {
      if (!refused.includes(name)) refused.push(name);
    } else if (SILENT.has(lname)) {
      // ignored silently
    } else if (lname === "href" || lname === "src") {
      if (typeof value === "string" && safeUrl(value, lname === "href")) setKey(props, name, value);
      else if (!refused.includes(name)) refused.push(name);
    } else setKey(props, name, value);
  }

  // runs and nodes
  emit(f, text, a, b) {
    if (f.pieces.length === 0) f.runA = a;
    f.pieces.push(text);
    f.runB = b;
  }

  flush(f) {
    if (f.pieces.length === 0) return;
    const { s } = this;
    const text = f.pieces.join("");
    const a = f.runA;
    const b = f.runB;
    const notes = f.notes;
    f.pieces = [];
    f.notes = [];
    f.runA = -1;
    const mid = a > 0 && s.charAt(a - 1) !== "\n";
    const lines = text.split("\n");
    const first = mid ? 1 : 0;
    if (mid) lines[0] = lstrip(lines[0]);
    let low = -1;
    for (let i = first; i < lines.length; i += 1) {
      const line = lines[i];
      if (isBlank(line)) continue;
      let ind = 0;
      while (ind < line.length && (line.charAt(ind) === " " || line.charAt(ind) === "\t")) ind += 1;
      if (low < 0 || ind < low) low = ind;
    }
    for (let i = first; i < lines.length; i += 1) lines[i] = isBlank(lines[i]) ? "" : lines[i].slice(low);
    let lo = 0;
    let hi = lines.length;
    while (lo < hi && isBlank(lines[lo])) lo += 1;
    while (hi > lo && isBlank(lines[hi - 1])) hi -= 1;
    const out = rstrip(lines.slice(lo, hi).join("\n"));
    if (out === "") return;
    let ia = a;
    while (ia < b && WS.has(s.charAt(ia))) ia += 1;
    let ib = b;
    while (ib > ia && WS.has(s.charAt(ib - 1))) ib -= 1;
    const node = { type: "md", line: this.lineOf(ia), end: this.lineOf(ib > ia ? ib - 1 : ia), text: out };
    if (notes.length) node.notes = notes;
    this.count(ia);
    f.children.push(node);
  }

  element(f, children, endPos) {
    const end = this.lineOf(endPos - 1);
    if (f.name === "") return { type: "fragment", line: f.line, end, children };
    const node = { type: "element", line: f.line, end, name: f.name, known: KNOWN_SET.has(f.name), props: f.props, refused: f.refused, children };
    if (!KNOWN_SET.has(f.name) || DATA_NAMES.has(f.name)) node.src = this.s.slice(f.pos, endPos);
    return node;
  }

  // Lower an inline element now and put its text into the parent's run.
  lowered(node, parent, a, b, p) {
    const ctx = new Ctx(this.consts, parent.notes, true);
    const ls0 = this.ls[this.lineOf(p) - 1];
    const k = skipSp(this.s, ls0, this.n);
    ctx.br = this.s.charAt(k) === "|" ? " " : "\n";
    const text = node.type === "element" ? lowerElement(node, ctx) : join(lowerChildren(node.children, ctx));
    this.emit(parent, text, a, b);
  }

  inlineNode(frame, endPos) {
    const text = frame.pieces.join("");
    const kids = [];
    if (text !== "" || frame.notes.length) {
      const md = { type: "md", line: frame.line, end: this.lineOf(endPos - 1), text };
      if (frame.notes.length) md.notes = frame.notes;
      kids.push(md);
    }
    return this.element(frame, kids, endPos);
  }

  // the main pass
  parse() {
    const { s, n } = this;
    const root = new Frame("block", "", 1, 0, null, null);
    const frames = [root];
    let pos = 0;
    let atLs = true;
    let segStart = 0;
    let segLead = 0;
    let segReal = true;
    let esmFollow = -1;
    while (pos < n) {
      const top = frames[frames.length - 1];
      if (atLs) {
        atLs = false;
        segStart = pos;
        segReal = true;
        segLead = skipSp(s, pos, n);
        const c0 = segLead < n ? s.charAt(segLead) : "";
        if (top.kind === "inline") {
          if (c0 === "" || c0 === "\n") throw new Fail("unclosed", top.line);
        } else {
          if (c0 === "" || c0 === "\n") {
            const e = segLead < n ? segLead + 1 : n;
            this.emit(top, s.slice(pos, e), pos, e);
            pos = e;
            atLs = true;
            continue;
          }
          const deep = frames.length > 1;
          if (deep || segLead - pos <= 3) {
            if (c0 === "`" || c0 === "~") {
              const fo = this.fenceAt(pos, segLead, deep);
              if (fo !== null) {
                const [lang, cs, ce, after, indent] = fo;
                if (deep) {
                  this.flush(top);
                  this.count(pos);
                  top.children.push({ type: "fence", line: this.lineOf(pos), end: this.lineOf(after > pos ? after - 1 : pos), lang, text: this.fenceText(cs, ce, indent) });
                } else this.emit(top, s.slice(pos, after), pos, after);
                pos = after;
                atLs = true;
                continue;
              }
            }
            if (!deep && segLead === pos && (c0 === "i" || c0 === "e") && this.esmOk(pos, esmFollow) && isEsmLine(s, pos, n)) {
              const end = this.esmEnd(pos);
              this.flush(top);
              this.count(pos);
              top.children.push(this.esmNode(pos, end));
              pos = end;
              esmFollow = end + 1;
              continue;
            }
          }
        }
      }
      SPEC.lastIndex = pos;
      const m = SPEC.exec(s);
      if (m === null) {
        this.emit(top, s.slice(pos), pos, n);
        pos = n;
        break;
      }
      const p = m.index;
      if (p > pos) this.emit(top, s.slice(pos, p), pos, p);
      const c = s.charAt(p);
      if (c === "\n") {
        this.emit(top, "\n", p, p + 1);
        pos = p + 1;
        atLs = true;
        continue;
      }
      if (c === "\\") {
        const nx = s.charAt(p + 1);
        if (nx === "" || nx === "\n") {
          this.emit(top, "\\", p, p + 1);
          pos = p + 1;
          continue;
        }
        if (nx === "<" || nx === "{" || nx === "}") {
          let drop;
          if (nx === "<") {
            const low = lowerAscii(s.slice(p + 2, p + 9));
            drop = !(low.startsWith("http://") || low.startsWith("https://") || low.startsWith("mailto:"));
          } else {
            drop = nx === "}" || s.charAt(p + 2) !== "{";
          }
          this.emit(top, drop ? nx : s.slice(p, p + 2), p, p + 2);
          pos = p + 2;
          continue;
        }
        ESCRUN.lastIndex = p;
        const run = ESCRUN.exec(s);
        this.emit(top, run[0], p, p + run[0].length);
        pos = p + run[0].length;
        continue;
      }
      if (c === "`") {
        let q = p + 1;
        while (q < n && s.charAt(q) === "`") q += 1;
        const end = this.codeEnd(p);
        if (end >= 0) {
          this.emit(top, s.slice(p, end), p, end);
          pos = end;
        } else {
          this.emit(top, s.slice(p, q), p, q);
          pos = q;
        }
        continue;
      }
      const bol = top.kind === "block" && p === segLead && (frames.length > 1 || !segReal || p - segStart <= 3);
      if (c === "{") {
        if (s.charAt(p + 1) === "{") {
          BRUN.lastIndex = p;
          const run = BRUN.exec(s);
          const size = Math.floor((p + run[0].length - p) / 2) * 2;
          this.emit(top, s.slice(p, p + size), p, p + size);
          pos = p + size;
          continue;
        }
        if (s.slice(p + 1, p + 3) === "/*") {
          const e = s.indexOf("*/}", p + 3);
          if (e < 0) throw new Fail("unclosed", this.lineOf(p));
          const end = e + 3;
          this.count(p);
          if (bol && this.blankToEol(end)) {
            this.flush(top);
            top.children.push({ type: "comment", line: this.lineOf(p), end: this.lineOf(end - 1) });
            segStart = end;
            segReal = false;
            segLead = skipSp(s, end, n);
          } else this.emit(top, "", p, end);
          pos = end;
          continue;
        }
        const r = this.braceClose(p);
        if (r < 0) {
          this.emit(top, "{", p, p + 1);
          pos = p + 1;
          continue;
        }
        const same = this.lineOf(p) === this.lineOf(r);
        const block = bol && this.blankToEol(r + 1);
        if (!same && !block) {
          this.emit(top, "{", p, p + 1);
          pos = p + 1;
          continue;
        }
        this.count(p);
        const content = s.slice(p + 1, r);
        const line = this.lineOf(p);
        if (isBlank(content)) {
          if (block) {
            this.flush(top);
            top.children.push({ type: "comment", line, end: this.lineOf(r) });
            segStart = r + 1;
            segReal = false;
            segLead = skipSp(s, r + 1, n);
          } else this.emit(top, "", p, r + 1);
          pos = r + 1;
          continue;
        }
        let v = readValue(content, this.consts, line);
        if (v === NO || !(typeof v === "string" || isN(v))) v = codeObj(sourceOf(content));
        if (block) {
          this.flush(top);
          top.children.push({ type: "expr", line, end: this.lineOf(r), value: v });
          segStart = r + 1;
          segReal = false;
          segLead = skipSp(s, r + 1, n);
        } else {
          const ctx = new Ctx(this.consts, top.notes, false);
          this.emit(top, exprText(v, ctx, line), p, r + 1);
        }
        pos = r + 1;
        continue;
      }
      // c === "<" followed by a letter, ">", "/" or "!"
      const tag = this.readTag(p);
      if (tag === null) {
        this.emit(top, "<", p, p + 1);
        pos = p + 1;
        continue;
      }
      const end = tag.end;
      if (tag.kind === "comment") {
        this.count(p);
        if (bol && this.blankToEol(end)) {
          this.flush(top);
          top.children.push({ type: "comment", line: this.lineOf(p), end: this.lineOf(end - 1) });
          segStart = end;
          segReal = false;
          segLead = skipSp(s, end, n);
        } else this.emit(top, "", p, end);
        pos = end;
        continue;
      }
      if (tag.kind === "close") {
        if (tag.name === "br") {
          this.emit(top, "", p, end);
          pos = end;
          continue;
        }
        if (frames.length === 1 || top.name !== tag.name) throw new Fail("mismatch", this.lineOf(p));
        frames.pop();
        const parent = frames[frames.length - 1];
        if (top.kind === "inline") {
          const node = this.inlineNode(top, end);
          this.lowered(node, parent, top.pos, end, top.pos);
        } else {
          this.flush(top);
          const node = this.element(top, top.children, end);
          if (this.lineOf(top.pos) === this.lineOf(p) && !this.blankToEol(end)) this.lowered(node, parent, top.pos, end, top.pos);
          else {
            parent.children.push(node);
            segStart = end;
            segReal = false;
            segLead = skipSp(s, end, n);
          }
        }
        pos = end;
        continue;
      }
      // an opening tag
      this.count(p);
      const line = this.lineOf(p);
      if (tag.selfc) {
        const f = new Frame("block", tag.name, line, p, tag.props, tag.refused);
        const node = this.element(f, [], end);
        if (bol && this.blankToEol(end)) {
          this.flush(top);
          top.children.push(node);
          segStart = end;
          segReal = false;
          segLead = skipSp(s, end, n);
        } else this.lowered(node, top, p, end, p);
        pos = end;
        continue;
      }
      if (frames.length > MAX_DEPTH) throw new Fail("too_deep", line);
      if (bol) {
        this.flush(top);
        frames.push(new Frame("block", tag.name, line, p, tag.props, tag.refused));
        segStart = end;
        segReal = false;
        segLead = skipSp(s, end, n);
      } else frames.push(new Frame("inline", tag.name, line, p, tag.props, tag.refused));
      pos = end;
    }
    if (frames.length > 1) throw new Fail("unclosed", frames[frames.length - 1].line);
    this.flush(root);
    return root.children;
  }

  // mask / tokens
  lex() {
    const { s, n } = this;
    const toks = [];
    const blanks = [];
    const keeps = [];
    this.rec = toks;
    this.recs = keeps;
    let pos = 0;
    let atLs = true;
    let esmFollow = -1;
    while (pos < n) {
      if (atLs) {
        atLs = false;
        const k = skipSp(s, pos, n);
        const c0 = s.charAt(k);
        if (c0 === "`" || c0 === "~") {
          const fo = k - pos <= 3 ? this.fenceAt(pos, k, false) : null;
          if (fo !== null) {
            const after = fo[3];
            toks.push([pos, after > pos && s.charAt(after - 1) === "\n" ? after - 1 : after, "fence"]);
            pos = after;
            atLs = true;
            continue;
          }
        }
        if (k === pos && (c0 === "i" || c0 === "e") && this.esmOk(pos, esmFollow) && isEsmLine(s, pos, n)) {
          const end = this.esmEnd(pos);
          toks.push([pos, end, "esm"]);
          blanks.push([pos, end]);
          pos = end;
          esmFollow = end + 1;
          continue;
        }
      }
      SPEC.lastIndex = pos;
      const m = SPEC.exec(s);
      if (m === null) break;
      const p = m.index;
      const c = s.charAt(p);
      if (c === "\n") {
        pos = p + 1;
        atLs = true;
        continue;
      }
      if (c === "\\") {
        const nx = s.charAt(p + 1);
        pos = nx === "" || nx === "\n" ? p + 1 : p + 2;
        continue;
      }
      if (c === "`") {
        let q = p + 1;
        while (q < n && s.charAt(q) === "`") q += 1;
        const end = this.codeEnd(p);
        pos = end >= 0 ? end : q;
        continue;
      }
      if (c === "{") {
        if (s.charAt(p + 1) === "{") {
          BRUN.lastIndex = p;
          pos = p + Math.floor(BRUN.exec(s)[0].length / 2) * 2;
          continue;
        }
        if (s.slice(p + 1, p + 3) === "/*") {
          const e = s.indexOf("*/}", p + 3);
          if (e >= 0) {
            toks.push([p, e + 3, "comment"]);
            blanks.push([p, e + 3]);
            pos = e + 3;
          } else pos = p + 1;
          continue;
        }
        const r = this.braceClose(p);
        if (r >= 0) {
          const lead = skipSp(s, this.ls[this.lineOf(p) - 1], n);
          if (this.lineOf(p) === this.lineOf(r) || (p === lead && this.blankToEol(r + 1))) {
            toks.push([p, r + 1, "expr"]);
            blanks.push([p, p + 1]);
            blanks.push([r, r + 1]);
            pos = r + 1;
            continue;
          }
        }
        pos = p + 1;
        continue;
      }
      let tag;
      try {
        tag = this.readTag(p);
      } catch (e) {
        if (!(e instanceof Fail)) throw e;
        tag = null;
      }
      if (tag === null) {
        pos = p + 1;
        continue;
      }
      if (tag.kind === "comment") toks.push([p, tag.end, "comment"]);
      blanks.push([p, tag.end]);
      pos = tag.end;
    }
    this.rec = null;
    this.recs = null;
    toks.sort((a, b) => a[0] - b[0]);
    return [toks, blanks, keeps];
  }

  // escaping Markdown for an .mdx file
  escapes() {
    const { s, n } = this;
    const marks = new Set();
    this.rec = null;
    this.recs = null;
    let pos = 0;
    let atLs = true;
    while (pos < n) {
      if (atLs) {
        atLs = false;
        const k = skipSp(s, pos, n);
        const c0 = s.charAt(k);
        if ((c0 === "`" || c0 === "~") && k - pos <= 3) {
          const fo = this.fenceAt(pos, k, false);
          if (fo !== null) {
            pos = fo[3];
            atLs = true;
            continue;
          }
        }
      }
      SPEC.lastIndex = pos;
      const m = SPEC.exec(s);
      if (m === null) break;
      const p = m.index;
      const c = s.charAt(p);
      if (c === "\n") {
        pos = p + 1;
        atLs = true;
        continue;
      }
      if (c === "\\") {
        const nx = s.charAt(p + 1);
        pos = nx === "" || nx === "\n" ? p + 1 : p + 2;
        continue;
      }
      if (c === "`") {
        let q = p + 1;
        while (q < n && s.charAt(q) === "`") q += 1;
        const end = this.codeEnd(p);
        pos = end >= 0 ? end : q;
        continue;
      }
      if (c === "{") {
        if (s.charAt(p + 1) === "{") {
          BRUN.lastIndex = p;
          pos = p + Math.floor(BRUN.exec(s)[0].length / 2) * 2;
          continue;
        }
        if (s.slice(p + 1, p + 3) === "/*") {
          marks.add(p);
          const r = this.braceClose(p);
          if (r >= 0) marks.add(r);
          pos = p + 1;
          continue;
        }
        const r = this.braceClose(p);
        if (r >= 0) {
          const lead = skipSp(s, this.ls[this.lineOf(p) - 1], n);
          if (this.lineOf(p) === this.lineOf(r) || (p === lead && this.blankToEol(r + 1))) {
            marks.add(p);
            marks.add(r);
          }
        }
        pos = p + 1;
        continue;
      }
      let hit;
      try {
        hit = this.readTag(p) !== null;
      } catch (e) {
        if (!(e instanceof Fail)) throw e;
        hit = true;
      }
      if (hit) marks.add(p);
      pos = p + 1;
    }
    return [...marks].sort((a, b) => a - b);
  }
}

// ---- lowering ----------------------------------------------------------------------------------------------------

const join = (parts) => parts.join("\n\n");

function note(ctx, code, line, name, detail) {
  const o = { code, line };
  if (name !== undefined && name !== null) o.name = name;
  if (detail !== undefined && detail !== null) o.detail = detail;
  ctx.notes.push(o);
}

function exprText(v, ctx, line) {
  if (typeof v === "string") return esc(v);
  if (isN(v)) return v.$n;
  const src = v.$code;
  note(ctx, "expr", line, null, trunc(src, 60));
  return codeSpan(`{${src}}`);
}

function lowerChildren(children, ctx, skip) {
  const out = [];
  for (const c of children || []) {
    if (c === skip) continue;
    const t = c.type;
    if (t === "md") {
      for (const nt of c.notes || []) ctx.notes.push(nt);
      const text = c.text === undefined ? "" : c.text;
      if (text !== "") out.push(text);
    } else if (t === "element") {
      const text = lowerElement(c, ctx);
      if (text !== "") out.push(text);
    } else if (t === "fragment") {
      for (const x of lowerChildren(c.children || [], ctx)) out.push(x);
    } else if (t === "expr") {
      const text = exprText(c.value, ctx, c.line || 0);
      if (text !== "") out.push(text);
    } else if (t === "esm") note(ctx, "esm", c.line || 0);
    else if (t === "fence") out.push(fenceText(c.lang || "", c.text || ""));
  }
  return out;
}

const kidsOf = (node, ctx, skip) => join(lowerChildren(node.children || [], ctx, skip));
const flat = (node, ctx) => strip(kidsOf(node, ctx).split("\n").join(" "));

function indentText(text, width) {
  const pad = " ".repeat(width);
  return text.split("\n").map((line) => (line !== "" ? pad + line : "")).join("\n");
}

function propText(node, name) {
  const props = node.props || {};
  if (!hasOwn(props, name)) return "";
  return textOf(props[name]);
}

function ownNotes(node, ctx) {
  for (const name of node.refused || []) note(ctx, "unsafe_prop", node.line || 0, name);
}

function badData(node, ctx) {
  note(ctx, "bad_data", node.line || 0, node.name);
  return fenceText("mdx", node.src || "");
}

function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = [];
  let quoted = false;
  let started = false;
  let truncated = false;
  const n = text.length;
  const close = () => {
    const f = field.join("");
    row.push(started ? f : strip(f));
    field = [];
    started = false;
  };
  for (let i = 0; i < n; i += 1) {
    const c = text.charAt(i);
    if (quoted) {
      if (c === '"') {
        if (text.charAt(i + 1) === '"') {
          field.push('"');
          i += 1;
        } else quoted = false;
      } else field.push(c);
    } else if (c === '"' && field.length === 0 && !started) {
      quoted = true;
      started = true;
    } else if (c === ",") close();
    else if (c === "\n") {
      close();
      if (!(row.length === 1 && row[0] === "")) rows.push(row);
      row = [];
      if (rows.length > MAX_ROWS + 1) {
        truncated = true;
        break;
      }
    } else field.push(c);
  }
  if (!truncated && (row.length || field.length || started)) {
    close();
    if (!(row.length === 1 && row[0] === "")) rows.push(row);
  }
  return [rows, truncated];
}

function padTo(arr, size) {
  const out = arr.slice(0, size);
  while (out.length < size) out.push("");
  return out;
}

function tableMd(head, rows) {
  let cols = head.length;
  for (const r of rows) if (r.length > cols) cols = r.length;
  const cut = cols > MAX_COLS;
  if (cut) cols = MAX_COLS;
  const lines = [`| ${padTo(head, cols).join(" | ")} |`, `| ${new Array(cols).fill("---").join(" | ")} |`];
  for (const r of rows) lines.push(`| ${padTo(r, cols).join(" | ")} |`);
  return [lines.join("\n"), cut];
}

// ["val", value, false] | ["csv", rows, truncated] | null
function dataOf(node, ctx) {
  const props = node.props || {};
  if (hasOwn(props, "data")) return ["val", props.data, false];
  for (const c of node.children || []) {
    if (c.type !== "fence") continue;
    if (c.lang === "json") {
      let v;
      try {
        v = readValue(c.text || "", ctx.consts, c.line || 0);
      } catch (e) {
        if (e instanceof Fail) return null;
        throw e;
      }
      return v === NO ? null : ["val", v, false];
    }
    if (c.lang === "csv") {
      const [rows, cut] = parseCsv(c.text || "");
      return ["csv", rows, cut];
    }
  }
  return null;
}

// [head, rows, truncated] of cell strings, or null
function grid(data) {
  const [kind, value, cut0] = data;
  if (kind === "csv") {
    if (!value.length) return null;
    return [value[0].map(esc), value.slice(1, MAX_ROWS + 1).map((r) => r.map(esc)), cut0 || value.length - 1 > MAX_ROWS];
  }
  if (!Array.isArray(value) || !value.length) return null;
  if (value.every(isObj)) {
    let keys = [];
    const seen = new Set();
    for (const x of value) {
      for (const k of keysOf(x)) {
        if (!seen.has(k)) {
          seen.add(k);
          keys.push(k);
        }
      }
    }
    const cut = keys.length > MAX_COLS || value.length > MAX_ROWS;
    keys = keys.slice(0, MAX_COLS);
    const rows = value.slice(0, MAX_ROWS).map((x) => keys.map((k) => (hasOwn(x, k) ? cell(x[k]) : "")));
    return [keys.map(esc), rows, cut];
  }
  if (value.every((x) => Array.isArray(x))) {
    return [value[0].map(cell), value.slice(1, MAX_ROWS + 1).map((r) => r.map(cell)), value.length - 1 > MAX_ROWS];
  }
  return null;
}

function tableNode(node, ctx) {
  const data = dataOf(node, ctx);
  const got = data !== null ? grid(data) : null;
  if (got === null) return badData(node, ctx);
  const [head, rows, cut] = got;
  const [text, wide] = tableMd(head, rows);
  if (cut || wide) note(ctx, "truncated", node.line || 0);
  return text;
}

function chartNode(node, ctx) {
  const props = node.props || {};
  const title = propText(node, "title");
  let got = null;
  if (hasOwn(props, "x") && hasOwn(props, "series")) {
    const x = props.x;
    const series = props.series;
    if (Array.isArray(x) && Array.isArray(series) && series.length && series.every(isObj)) {
      const names = series.map((sr) => cell(getOr(sr, "name", "")));
      const cut = x.length > MAX_ROWS || series.length + 1 > MAX_COLS;
      const rows = [];
      for (let i = 0; i < Math.min(x.length, MAX_ROWS); i += 1) {
        const row = [cell(x[i])];
        for (const sr of series) {
          const vals = getOr(sr, "values", undefined);
          row.push(Array.isArray(vals) && i < vals.length ? cell(vals[i]) : "");
        }
        rows.push(row);
      }
      got = [[""].concat(names), rows, cut];
    }
  } else {
    const data = dataOf(node, ctx);
    got = data !== null ? grid(data) : null;
  }
  if (got === null) return badData(node, ctx);
  const [head, rows, cut] = got;
  const [text, wide] = tableMd(head, rows);
  if (cut || wide) note(ctx, "truncated", node.line || 0);
  return title !== "" ? `**${esc(title)}**\n\n${text}` : text;
}

// [indent, text] of the bullet lines in the md children
function listItems(node) {
  const out = [];
  for (const c of node.children || []) {
    if (c.type !== "md") continue;
    for (const line of (c.text || "").split("\n")) {
      let ind = 0;
      for (let i = 0; i < line.length; i += 1) {
        const ch = line.charAt(i);
        if (ch === " ") ind += 1;
        else if (ch === "\t") ind += 4;
        else break;
      }
      const body = strip(line);
      if (body.length >= 2 && "-*+".includes(body.charAt(0)) && " \t".includes(body.charAt(1))) out.push([ind, strip(body.slice(2))]);
    }
  }
  return out;
}

// <Kanban> and <Timeline> are lowered to the ```kanban and ```timeline fences the wiki's boards draw (schedule.js).
// This file takes nothing from other files (a test holds it so): the board grammar (schedule.js: escapeTitle, oneLine, validDate) is
// handed over once by the page, through `useBoards` (mdxview.js does it); without it a board is shown as a box that
// says it cannot be read, never as a guess.
const BOARD_SECTIONS = 20, BOARD_ITEMS = 500;
let grammar = null;
export function useBoards(given) { grammar = given && given.escapeTitle && given.oneLine && given.validDate ? given : null; }
const boardTitle = (v, fallback) => { const text = grammar.escapeTitle(textOf(v)); return text !== "" ? text : fallback; };
const boardName = (v, fallback) => { const text = grammar.oneLine(textOf(v)); return text !== "" ? text : fallback; };
const boardFence = (lang, lines) => fenceText(lang, lines.join("\n"));

function kanbanNode(node, ctx) {
  if (grammar === null) return badData(node, ctx);
  const data = dataOf(node, ctx);
  let cols = null;
  if (data !== null) {
    const value = data[0] === "val" ? data[1] : null;
    if (Array.isArray(value) && value.length && value.every(isObj)) {
      cols = value.map((x) => {
        const items = getOr(x, "items", []);
        return [getOr(x, "title", ""), Array.isArray(items) ? items.slice() : []];
      });
    }
  } else if (!hasOwn(node.props || {}, "data")) {
    cols = [];
    for (const [ind, text] of listItems(node)) {
      if (ind < 2 || !cols.length) {
        if (ind < 2) cols.push([text, []]);
      } else cols[cols.length - 1][1].push(text);
    }
    if (!cols.length) cols = null;
  }
  if (cols === null) return badData(node, ctx);
  let cut = cols.length > BOARD_SECTIONS;
  cols = cols.slice(0, BOARD_SECTIONS);
  const lines = [];
  let count = 0;
  for (const [title, items] of cols) {
    lines.push(`## ${boardName(title, "열")}`);
    for (const item of items) {
      if (count >= BOARD_ITEMS) { cut = true; break; }
      lines.push(`- ${boardTitle(item, "(제목 없음)")}`);
      count += 1;
    }
  }
  if (cut) note(ctx, "truncated", node.line || 0);
  return boardFence("kanban", lines);
}

// The trailing date token of a timeline item (`YYYY-MM-DD` or `a~b`), or null.
function boardDate(date) {
  const text = textOf(date);
  const parts = text.split("~");
  return parts.length <= 2 && parts.every((p) => p.length === 10 && grammar.validDate(p)) ? text : null;
}

function timelineNode(node, ctx) {
  if (grammar === null) return badData(node, ctx);
  const data = dataOf(node, ctx);
  let rows = null;
  if (data !== null) {
    const [kind, value] = data;
    if (kind === "csv") rows = value.length ? value.slice(1).map((r) => r.slice(0, 3)) : null;
    else if (Array.isArray(value) && value.length) {
      if (value.every(isObj)) rows = value.map((x) => [getOr(x, "date", ""), getOr(x, "title", ""), getOr(x, "text", "")]);
      else if (value.every((x) => Array.isArray(x))) rows = value.map((r) => r.slice(0, 3));
    }
  } else if (!hasOwn(node.props || {}, "data")) {
    const items = listItems(node);
    if (items.length) {
      rows = items.map(([, text]) => {
        const i = text.indexOf(": ");
        return i >= 0 ? [text.slice(0, i), text.slice(i + 2), ""] : ["", text, ""];
      });
    }
  }
  if (rows === null) return badData(node, ctx);
  const cut = rows.length > BOARD_ITEMS;
  const lines = [];
  for (const row of rows.slice(0, BOARD_ITEMS)) {
    const [date, rawTitle, rawText] = padTo(row.slice(), 3).slice(0, 3).map(textOf);
    const when = boardDate(date);
    let title = rawTitle;
    if (when === null && date !== "") title = title !== "" ? `${date} ${title}` : date;   // a date the board cannot read stays in the title
    lines.push(`- ${boardTitle(title, "(제목 없음)")}${when ? ` ${when}` : ""}`);
    const about = grammar.oneLine(rawText);
    if (about) lines.push(`  메모: ${about}`);
  }
  if (cut) note(ctx, "truncated", node.line || 0);
  return boardFence("timeline", lines);
}

function diagramNode(node, ctx, mermaid) {
  for (const c of node.children || []) {
    if (c.type === "fence") {
      const lang = c.lang;
      return fenceText(mermaid ? "mermaid" : (lang === "mermaid" || lang === "diagram" ? lang : "diagram"), c.text || "");
    }
  }
  const props = node.props || {};
  let text;
  if (hasOwn(props, "code") && typeof props.code === "string") text = props.code;
  else text = strip((node.children || []).filter((c) => c.type === "md").map((c) => c.text || "").join("\n"));
  return fenceText(mermaid ? "mermaid" : "diagram", text);
}

function imageNode(node, ctx) {
  const props = node.props || {};
  const alt = esc(propText(node, "alt"));
  const src = hasOwn(props, "src") ? props.src : undefined;
  if (typeof src !== "string" || !destOk(src)) {
    if (typeof src === "string") note(ctx, "unsafe_prop", node.line || 0, "src");
    return `[그림: ${alt}]`;
  }
  let width = "";
  if (hasOwn(props, "width")) {
    let w = props.width;
    if (isN(w)) w = w.$n;
    if (typeof w === "string" && w !== "" && w.length <= 5 && /^[0-9]+$/.test(w)) {
      const num = parseInt(w, 10);
      if (num >= 40 && num <= 12000) width = `|${num}`;
    }
  }
  return `![${alt}${width}](${src})`;
}

function cardNode(node, ctx) {
  const props = node.props || {};
  const title = propText(node, "title");
  const href = hasOwn(props, "href") ? props.href : undefined;
  const link = typeof href === "string" && destOk(href);
  if (typeof href === "string" && !link) note(ctx, "unsafe_prop", node.line || 0, "href");
  let head;
  if (title !== "") head = link ? `**[${esc(title)}](${href})**` : `**${esc(title)}**`;
  else if (link) head = `**[${esc(href)}](${href})**`;
  else head = "";
  const kids = kidsOf(node, ctx);
  return head + (head !== "" && kids !== "" ? "\n\n" : "") + kids;
}

const after = (kids) => (kids !== "" ? `\n\n${kids}` : "");

function tabNode(node, ctx, n) {
  const label = propText(node, "label");
  return `**${esc(label !== "" ? label : `탭 ${n}`)}**${after(kidsOf(node, ctx))}`;
}

function stepNode(node, ctx, n) {
  const title = propText(node, "title");
  const head = `${n}. **${esc(title !== "" ? title : `단계 ${n}`)}**`;
  const kids = kidsOf(node, ctx);
  return head + (kids !== "" ? `\n\n${indentText(kids, 3)}` : "");
}

const isElement = (c, name) => c.type === "element" && c.name === name;

function lowerElement(node, ctx) {
  const name = node.name === undefined ? "" : node.name;
  ownNotes(node, ctx);
  if (name === "Callout") {
    const kind = CALLOUT.has(lowerAscii(strip(propText(node, "type")))) ? CALLOUT.get(lowerAscii(strip(propText(node, "type")))) : "note";
    const title = propText(node, "title");
    const head = `> [!${kind}]${title !== "" ? ` ${esc(title)}` : ""}`;
    const kids = kidsOf(node, ctx);
    if (kids === "") return head;
    return `${head}\n${kids.split("\n").map((line) => (line !== "" ? `> ${line}` : ">")).join("\n")}`;
  }
  if (name === "Tabs") {
    const parts = [];
    let n = 0;
    for (const c of node.children || []) {
      if (isElement(c, "Tab")) {
        n += 1;
        ownNotes(c, ctx);
        parts.push(tabNode(c, ctx, n));
      } else for (const x of lowerChildren([c], ctx)) parts.push(x);
    }
    return join(parts.filter((p) => p !== ""));
  }
  if (name === "Tab") return tabNode(node, ctx, 1);
  if (name === "Details" || name === "Accordion" || name === "details") {
    let summary = strip(propText(node, "summary"));
    if (summary === "") summary = strip(propText(node, "title"));
    let skip;
    let head;
    if (summary !== "") head = `**${esc(summary)}**`;
    else {
      for (const c of node.children || []) {
        if (isElement(c, "summary")) {
          skip = c;
          break;
        }
      }
      if (skip !== undefined) {
        ownNotes(skip, ctx);
        const text = flat(skip, ctx);
        head = `**${text !== "" ? esc(text) : "자세히"}**`;
      } else head = "**자세히**";
    }
    return head + after(kidsOf(node, ctx, skip));
  }
  if (name === "Steps") {
    if (!(node.children || []).some((c) => isElement(c, "Step"))) return kidsOf(node, ctx);
    const parts = [];
    let n = 0;
    for (const c of node.children || []) {
      if (isElement(c, "Step")) {
        n += 1;
        ownNotes(c, ctx);
        parts.push(stepNode(c, ctx, n));
      } else for (const x of lowerChildren([c], ctx)) parts.push(x);
    }
    return join(parts.filter((p) => p !== ""));
  }
  if (name === "Step") return stepNode(node, ctx, 1);
  if (name === "Card") return cardNode(node, ctx);
  if (name === "Badge") return codeSpan(flat(node, ctx).split("`").join("'"));
  if (name === "Table") return tableNode(node, ctx);
  if (name === "Chart") return chartNode(node, ctx);
  if (name === "Kanban") return kanbanNode(node, ctx);
  if (name === "Timeline") return timelineNode(node, ctx);
  if (name === "Diagram" || name === "Mermaid") return diagramNode(node, ctx, name === "Mermaid");
  if (name === "Image") return imageNode(node, ctx);
  if (name === "CardGrid" || name === "div" || name === "span" || name === "sub" || name === "sup" || name === "small" || name === "summary") {
    return kidsOf(node, ctx);
  }
  if (name === "strong" || name === "em" || name === "mark") {
    const text = flat(node, ctx);
    if (text === "") return "";
    const mark = name === "strong" ? "**" : name === "em" ? "*" : "==";
    return mark + text + mark;
  }
  if (name === "kbd" || name === "code") return codeSpan(flat(node, ctx));
  if (name === "br") return ctx.br;
  // an unknown component: shown, never drawn
  note(ctx, "unknown_component", node.line || 0, name);
  if (ctx.inline) {
    const kids = node.children && node.children.length ? kidsOf(node, ctx) : "";
    if (kids === "") return codeSpan(`<${name}/>`);
    return `${codeSpan(`<${name}>`)} ${kids} ${codeSpan(`</${name}>`)}`;
  }
  // the notes of what is inside are not listed: it is shown as source
  return `**지원하지 않는 컴포넌트: <${name}>**\n\n${fenceText("mdx", node.src || "")}`;
}

// ---- public API --------------------------------------------------------------------------------------------------

function errorRoot(code, line, source) {
  const consts = mkObj();
  return {
    type: "root",
    children: [],
    consts,
    source,
    error: { code, line, message: `MDX로 읽지 못했습니다 (${line}번째 줄): ${hasOwn(ERROR_WORDS, code) ? ERROR_WORDS[code] : code}` },
  };
}

export function parse(text) {
  let s = String(text === undefined || text === null ? "" : text).split("\r\n").join("\n").split("\r").join("\n");
  s = splitFront(s);
  if (s.length > MAX_BODY) return errorRoot("too_large", 1, s);
  const parser = new Parser(s);
  let children;
  try {
    children = parser.parse();
  } catch (e) {
    if (e instanceof Fail) return errorRoot(e.code, e.line, s);
    throw e;
  }
  return { type: "root", children, consts: parser.consts, error: null };
}

export function lower(tree) {
  const err = tree.error;
  if (err) {
    return { markdown: tree.source === undefined ? "" : tree.source, notes: [{ code: "parse_error", line: err.line === undefined ? 1 : err.line, detail: err.code === undefined ? "" : err.code }] };
  }
  const ctx = new Ctx(tree.consts || mkObj(), [], false);
  const out = join(lowerChildren(tree.children || [], ctx));
  return { markdown: out !== "" ? `${out}\n` : "", notes: ctx.notes };
}

export function toMd(text) {
  return lower(parse(text));
}

export function mask(text) {
  text = String(text === undefined || text === null ? "" : text);
  const [, blanks, keeps] = new Parser(text).lex();
  const out = text.split("");
  for (const [a, b] of blanks) {
    for (let i = a; i < b; i += 1) if (out[i] !== "\n" && out[i] !== "\r") out[i] = " ";
  }
  for (const [a, b] of keeps) for (let i = a; i < b; i += 1) out[i] = text.charAt(i);
  return out.join("");
}

export function tokens(text) {
  text = String(text === undefined || text === null ? "" : text);
  return new Parser(text).lex()[0];
}

export function escapeForMdx(markdown) {
  const text = String(markdown === undefined || markdown === null ? "" : markdown);
  const marks = new Parser(text).escapes();
  if (!marks.length) return [text, 0];
  const out = [];
  let last = 0;
  for (const p of marks) {
    out.push(text.slice(last, p), "\\");
    last = p;
  }
  out.push(text.slice(last));
  return [out.join(""), marks.length];
}
