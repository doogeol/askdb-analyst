// Syntax colour (design §8.2). tokens(lang, text) -> [cls, text][]: the texts join back to the
// input exactly; cls is "" or one of t-k t-s t-c t-n t-f t-t t-a t-v. One pass with sticky
// expressions. No expression here may scan far and then fail: strings and comments take their
// closing mark optionally, so an unterminated one simply runs on.

const MAX_CHARS = 100000;
const MAX_LINES = 3000;

const words = (list) => new Set(list.split(" "));
const sticky = (source, flags = "") => new RegExp(source, `y${flags}`);

// A rule is [expression, class or function(match, text, start, end, state) -> class].
const rule = (source, cls, flags) => [sticky(source, flags), cls];

const SPACE = rule("\\s+", "");
const DOUBLE = '"[^"\\\\\\n]*(?:\\\\[^][^"\\\\\\n]*)*"?';     // to the end of the line when unterminated
const SINGLE = "'[^'\\\\\\n]*(?:\\\\[^][^'\\\\\\n]*)*'?";
const BLOCK_COMMENT = "\\/\\*[^]*?(?:\\*\\/|$)";
const NUMBER = "(?:0[xXbBoO][\\da-fA-F_]+|\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?|\\.\\d+(?:[eE][+-]?\\d+)?)[a-zA-Z]*";
const tripled = (q) => `${q}{3}[^${q}\\\\]*(?:(?:\\\\[^]|${q}(?!${q}${q}))[^${q}\\\\]*)*(?:${q}{3})?`;

// The next character that is not a space or tab.
function peek(text, at) {
  while (text[at] === " " || text[at] === "\t") at++;
  return text[at];
}

const call = (text, end) => peek(text, end) === "(";

// --- languages ----------------------------------------------------------------------------------

const SQL_KEYWORDS = words("add all alter analyze and any as asc begin between by cascade case cast check collate column commit constraint copy create cross cube current database default delete desc describe distinct do drop else end escape except exclude exists explain false fetch filter first following for foreign from full function grant group grouping having if ilike in index inner insert intersect interval into is join key last lateral left like limit materialized merge natural no not null nulls of offset on only or order outer over partition pivot preceding primary procedure qualify range recursive references rename replace returning revoke right rollback rollup row rows schema select set show similar table tablesample temp temporary then to top transaction trigger true truncate unbounded union unique unpivot update using values view when where window with within");
const SQL_TYPES = words("array bigint binary bit blob bool boolean bytea char character clob date datetime decimal double float float4 float8 hugeint int int2 int4 int8 integer json jsonb list map nchar number numeric nvarchar precision real serial smallint string struct text time timestamp timestamptz tinyint ubigint uinteger usmallint utinyint uuid varbinary varchar varchar2");

const sql = [
  SPACE,
  rule("--[^\\n]*", "t-c"),
  rule(BLOCK_COMMENT, "t-c"),
  rule("'[^']*(?:''[^']*)*'?", "t-s"),
  rule('"[^"\\n]*"?', ""),  // quoted names stay plain
  rule("`[^`\\n]*`?", ""),
  rule("::", ""),
  rule("[:@$][A-Za-z_]\\w*|\\$\\d+", "t-v"),
  rule(NUMBER, "t-n"),
  rule("[\\p{L}_][\\p{L}\\p{N}_$]*", (word, text, start, end) => {
    const low = word.toLowerCase();
    if (SQL_TYPES.has(low)) return "t-t";
    if (SQL_KEYWORDS.has(low)) return (low === "left" || low === "right" || low === "replace") && call(text, end) ? "t-f" : "t-k";
    return call(text, end) ? "t-f" : "";
  }, "u"),
];

const PY_KEYWORDS = words("False None True and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try while with yield");
const PY_TYPES = words("bool bytes dict float frozenset int list object set str tuple type");
const PY_BUILTINS = words("abs all any enumerate filter format getattr hasattr input isinstance iter len map max min next open print range repr reversed round setattr sorted sum super zip");

const python = [
  SPACE,
  rule("#[^\\n]*", "t-c"),
  rule(`[rRbBuUfF]{0,2}(?:${tripled('"')}|${tripled("'")}|${DOUBLE}|${SINGLE})`, "t-s"),
  rule("@[A-Za-z_][\\w.]*", "t-f"),
  rule(NUMBER, "t-n"),
  rule("[\\p{L}_][\\p{L}\\p{N}_]*", (word, text, start, end) => {
    if (PY_KEYWORDS.has(word)) return "t-k";
    if (PY_TYPES.has(word)) return "t-t";
    if (PY_BUILTINS.has(word) || call(text, end)) return "t-f";
    return word === "self" || word === "cls" ? "t-v" : "";
  }, "u"),
];

const JS_KEYWORDS = words("abstract as async await break case catch class const continue debugger declare default delete do else enum export extends false finally for from function get if implements import in instanceof interface keyof let new null of private protected public readonly return satisfies set static super switch this throw true try type typeof undefined var void while with yield");
const JS_TYPES = words("any bigint boolean never number object string symbol unknown");
const JS_OPERAND_NEXT = new Set(["", "(", "=", ",", ":", "[", "!", "&", "|", "?", "{", ";", "+", "-", "*", ">", "<", "}", "return"]);

// "/" opens a regular expression only where a value may start. Its search is capped, so that
// a line of unclosed ones stays linear.
const REGEX = /\/(?![*/])[^/\\\n[]*(?:(?:\\.|\[[^\]\\\n[]*(?:\\.[^\]\\\n[]*)*\])[^/\\\n[]*)*\/[a-z]*/y;
const regexLiteral = {
  exec(text, at, state) {
    if (text[at] !== "/" || !JS_OPERAND_NEXT.has(state.last)) return null;
    REGEX.lastIndex = 0;
    const found = REGEX.exec(text.slice(at, at + 200));
    return found && found[0];
  },
};

const javascript = [
  SPACE,
  rule("\\/\\/[^\\n]*", "t-c"),
  rule(BLOCK_COMMENT, "t-c"),
  [regexLiteral, "t-s"],
  rule(`${DOUBLE}|${SINGLE}`, "t-s"),
  rule("`[^`\\\\]*(?:\\\\[^][^`\\\\]*)*`?", "t-s"),
  rule(NUMBER, "t-n"),
  rule("[\\p{L}_$#][\\p{L}\\p{N}_$]*", (word, text, start, end) => {
    if (text[start - 1] !== ".") {
      if (JS_KEYWORDS.has(word)) return "t-k";
      if (JS_TYPES.has(word)) return "t-t";
    }
    if (call(text, end)) return "t-f";
    return /^\p{Lu}.*\p{Ll}/u.test(word) ? "t-t" : "";
  }, "u"),
];

const json = [
  SPACE,
  rule(DOUBLE, (word, text, start, end) => (peek(text, end) === ":" ? "t-a" : "t-s")),
  rule("-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?", "t-n"),
  rule("[A-Za-z_]\\w*", (word) => (word === "true" || word === "false" || word === "null" ? "t-k" : "")),
];

const css = [
  SPACE,
  rule(BLOCK_COMMENT, "t-c"),
  rule(`${DOUBLE}|${SINGLE}`, "t-s"),
  rule("@[A-Za-z-]+", "t-k"),
  rule("![ \\t]*important", "t-k"),
  rule("#[\\w-]+", (word, text, start, end, state) =>
    (state.value && /^#[\da-fA-F]{3,8}$/.test(word) ? "t-n" : "t-t")),
  rule("-?(?:\\d+(?:\\.\\d+)?|\\.\\d+)(?:%|[A-Za-z]+)?", "t-n"),
  rule("\\.[A-Za-z_-][\\w-]*", "t-t"),
  rule("-?-?[A-Za-z_][\\w-]*", (word, text, start, end, state) => {
    if (word.startsWith("--")) return "t-v";
    if (call(text, end)) return "t-f";
    if (state.braces > 0 && (state.last === "{" || state.last === ";") && peek(text, end) === ":") return "t-a";
    return "";
  }),
];

const SHELL_KEYWORDS = words("alias break case cd continue declare do done echo elif else esac eval exec exit export fi for foreach function if in local param read readonly return select set shift source then trap unset until while");

// The rest of the line, when `opens` says that a line comment starts here.
const lineComment = (opens) => ({
  exec(text, at) {
    if (!opens(text, at)) return null;
    const end = text.indexOf("\n", at);
    return text.slice(at, end < 0 ? text.length : end);
  },
});

const bash = [
  SPACE,
  // "#" inside a word is an ordinary character in a shell.
  [lineComment((text, at) => text[at] === "#" && (at === 0 || /[\s;|&(]/.test(text[at - 1]))), "t-c"],
  rule('"[^"\\\\]*(?:\\\\[^][^"\\\\]*)*"?', "t-s"),
  rule("'[^']*'?", "t-s"),
  rule("\\$(?:\\{[^}\\n]*\\}?|[A-Za-z_][\\w:]*|[0-9@#?$!*_-])", "t-v"),
  rule("--?[A-Za-z][\\w-]*", (word, text, start) => (start === 0 || /\s/.test(text[start - 1]) ? "t-a" : "")),
  rule("\\d+(?:\\.\\d+)?(?![\\w.-])", "t-n"),
  rule("[A-Za-z_][\\w.-]*", (word) => (SHELL_KEYWORDS.has(word.toLowerCase()) ? "t-k" : "")),
  rule("\\\\[^]", ""),
];
const powershell = [SPACE, rule("<#[^]*?(?:#>|$)", "t-c"), ...bash.slice(1)];

const JAVA_KEYWORDS = words("abstract assert break case catch class const continue default do else enum extends false final finally for goto if implements import instanceof interface native new null package permits private protected public record return sealed static strictfp super switch synchronized this throw throws transient true try var volatile while yield");
const JAVA_TYPES = words("boolean byte char double float int long short void");

const java = [
  SPACE,
  rule("\\/\\/[^\\n]*", "t-c"),
  rule(BLOCK_COMMENT, "t-c"),
  rule(`${tripled('"')}|${DOUBLE}|${SINGLE}`, "t-s"),
  rule("@[A-Za-z_][\\w.]*", "t-f"),
  rule(NUMBER, "t-n"),
  rule("[\\p{L}_$][\\p{L}\\p{N}_$]*", (word, text, start, end) => {
    if (JAVA_KEYWORDS.has(word)) return "t-k";
    if (JAVA_TYPES.has(word)) return "t-t";
    if (call(text, end)) return "t-f";
    return /^\p{Lu}.*\p{Ll}/u.test(word) ? "t-t" : "";
  }, "u"),
];

// C and its relatives: comments, strings and keywords; a call and a capitalised name as in Java.
// A character literal is short, so that a lone quote (a Rust lifetime) takes nothing with it.
const CHAR = "'(?:\\\\[^\\n'][^\\n']{0,8}|[^'\\\\\\n])'";

function cLike(keywords, types, ...first) {
  const reserved = words(keywords), typed = words(types);
  return [
    SPACE,
    rule("\\/\\/[^\\n]*", "t-c"),
    rule(BLOCK_COMMENT, "t-c"),
    ...first,
    rule(DOUBLE, "t-s"),
    rule(CHAR, "t-s"),
    rule(NUMBER, "t-n"),
    rule("[\\p{L}_][\\p{L}\\p{N}_]*", (word, text, start, end) => {
      if (reserved.has(word)) return "t-k";
      if (typed.has(word)) return "t-t";
      if (call(text, end)) return "t-f";
      return /^\p{Lu}.*\p{Ll}/u.test(word) ? "t-t" : "";
    }, "u"),
  ];
}

const cpp = cLike("alignas auto break case catch class const constexpr continue default delete do else enum explicit export extern false final for friend goto if inline mutable namespace new noexcept nullptr NULL operator override private protected public register return sizeof static static_assert struct switch template this throw true try typedef typename union using virtual volatile while",
  "bool char char16_t char32_t double float int long short signed unsigned void wchar_t size_t ssize_t int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t",
  rule("#[ \\t]*[a-z]+", "t-k"));
const kotlin = cLike("abstract actual annotation as break by catch class companion const constructor continue crossinline data do else enum expect external false final finally for fun if import in infix init inline inner interface internal is lateinit noinline null object open operator out override package private protected public reified return sealed super suspend tailrec this throw true try typealias val var vararg when where while",
  "Any Array Boolean Byte Char Double Float Int List Long Map Nothing Set Short String Unit",
  rule(tripled('"'), "t-s"), rule("@[A-Za-z_][\\w.:]*", "t-f"));
const go = cLike("break case chan const continue default defer else fallthrough false for func go goto if import interface iota map nil package range return select struct switch true type var",
  "any bool byte comparable complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string uint uint8 uint16 uint32 uint64 uintptr",
  rule("`[^`]*`?", "t-s"));
const rust = cLike("as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use where while",
  "bool char f32 f64 i8 i16 i32 i64 i128 isize str u8 u16 u32 u64 u128 usize",
  rule('b?r#"[^]*?(?:"#|$)', "t-s"), rule("#!?\\[[^\\]\\n]*\\]?", "t-f"), rule("'[A-Za-z_]\\w*(?!')", "t-v"));

const yaml = [
  SPACE,
  [lineComment((text, at) => text[at] === "#" && (at === 0 || /\s/.test(text[at - 1]))), "t-c"],
  rule('"[^"\\\\\\n]*(?:\\\\[^][^"\\\\\\n]*)*"?', (word, text, start, end) => (peek(text, end) === ":" ? "t-a" : "t-s")),
  [{ exec(text, at) {  // a quote inside a plain word is an apostrophe
    if (text[at] !== "'" || (at > 0 && /[\p{L}\p{N}]/u.test(text[at - 1]))) return null;
    QUOTED.lastIndex = at;
    return QUOTED.exec(text)[0];
  } }, "t-s"],
  rule("[&*][\\w-]+", "t-v"),
  rule("[\\p{L}\\p{N}_][\\p{L}\\p{N}_./-]*", (word, text, start, end) => {
    if (text[end] === ":" && (end + 1 >= text.length || /\s/.test(text[end + 1]))) return "t-a";
    if (/^(?:true|false|null|yes|no|on|off)$/i.test(word)) return "t-k";
    return /^\d+(?:\.\d+)?$/.test(word) ? "t-n" : "";
  }, "u"),
];

const QUOTED = sticky(SINGLE);

// Anything else: strings and numbers; line comments are left plain (their quotes are no strings).
// A single quote after a letter is an apostrophe.
const fallback = [
  SPACE,
  [lineComment((text, at) => (at === 0 || /\s/.test(text[at - 1]))
    && (text[at] === "#" || text.startsWith("//", at) || text.startsWith("--", at))), ""],
  rule(DOUBLE, "t-s"),
  [{ exec(text, at) {
    if (text[at] !== "'" || (at > 0 && /[\p{L}\p{N}]/u.test(text[at - 1]))) return null;
    QUOTED.lastIndex = at;
    return QUOTED.exec(text)[0];
  } }, "t-s"],
  rule("\\d+(?:\\.\\d+)?", "t-n"),
  rule("[\\p{L}_][\\p{L}\\p{N}_]*", "", "u"),
];

// --- scanning -----------------------------------------------------------------------------------

function put(out, cls, text) {
  if (!text) return;
  const last = out[out.length - 1];
  if (last && last[0] === cls) last[1] += text;
  else out.push([cls, text]);
}

function scan(rules, text, out) {
  // last: the previous token that is neither space nor comment, for the few rules that need it.
  const state = { last: "", braces: 0, value: false };
  let at = 0;
  while (at < text.length) {
    let found = null, cls = "";
    for (const [pattern, kind] of rules) {
      if (pattern instanceof RegExp) {
        pattern.lastIndex = at;
        const match = pattern.exec(text);
        found = match && match[0];
      } else found = pattern.exec(text, at, state);
      if (!found) continue;
      cls = typeof kind === "function" ? kind(found, text, at, at + found.length, state) : kind;
      break;
    }
    if (!found) found = String.fromCodePoint(text.codePointAt(at));
    put(out, cls, found);
    at += found.length;
    if (cls !== "t-c" && !/^\s/.test(found)) {
      state.last = found.length > 6 ? "x" : found;
      if (found === "{") state.braces++;
      else if (found === "}") { state.braces = Math.max(0, state.braces - 1); state.value = false; }
      else if (found === ";") state.value = false;
      else if (found === ":" && state.braces > 0) state.value = true;
    }
  }
}

const TAG_OPEN = /<\/?[A-Za-z][\w:.-]*/y;
const COMMENT = /<!--[^]*?(?:-->|$)/y;
const DECLARATION = /<[!?][^<>]*>?/y;
const ATTRIBUTE = /[^\s"'<>/=`]+/y;
const VALUE = /"[^"]*"?|'[^']*'?/y;
const BARE_VALUE = /[^\s"'<>=`]+/y;
const BLANK = /\s+/y;
const TEXT = /[^<]+/y;

function markup(text, out) {
  let at = 0;
  const take = (pattern, cls) => {
    pattern.lastIndex = at;
    const match = pattern.exec(text);
    if (!match) return null;
    put(out, cls, match[0]);
    at += match[0].length;
    return match[0];
  };
  while (at < text.length) {
    if (take(TEXT, "") || take(COMMENT, "t-c") || take(DECLARATION, "t-k")) continue;
    const tag = take(TAG_OPEN, "t-t");
    if (!tag) {
      put(out, "", text[at++]);
      continue;
    }
    let equals = false, closed = false;
    while (at < text.length && text[at] !== "<") {
      if (take(BLANK, "")) continue;
      if (text[at] === ">" || text.startsWith("/>", at)) {
        closed = text[at] === ">";
        const mark = closed ? ">" : "/>";
        put(out, "t-t", mark);
        at += mark.length;
        break;
      }
      if (take(VALUE, "t-s") || (equals && take(BARE_VALUE, "t-s"))) equals = false;
      else if (take(ATTRIBUTE, "t-a")) equals = false;
      else {
        equals = text[at] === "=";
        put(out, "", text[at++]);
      }
    }
    const name = tag.slice(1).toLowerCase();
    if (closed && (name === "script" || name === "style")) {
      const end = new RegExp(`</${name}(?![\\w-])`, "gi");
      end.lastIndex = at;
      const found = end.exec(text);
      const stop = found ? found.index : text.length;
      scan(name === "script" ? javascript : css, text.slice(at, stop), out);
      at = stop;
    }
  }
}

const LANGUAGES = new Map(Object.entries({
  sql, python, py: python,
  javascript, js: javascript, jsx: javascript, typescript: javascript, ts: javascript, tsx: javascript,
  json, html: markup, xml: markup, svg: markup, css,
  bash, sh: bash, shell: bash, zsh: bash, powershell, ps1: powershell,
  java, c: cpp, cpp, kotlin, go, rust, yaml, yml: yaml,
}));

const named = (lang) => LANGUAGES.get(String(lang || "").toLowerCase());

export const known = (lang) => named(lang) !== undefined;

// Extension -> language name. Names without rules of their own get the plain colouring (strings and
// numbers); prose and data without strings are left out and stay uncoloured.
const EXTENSIONS = new Map(Object.entries({
  sql: "sql", py: "python", pyw: "python", js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "jsx",
  ts: "typescript", mts: "typescript", cts: "typescript", tsx: "tsx", vue: "html", svelte: "html",
  json: "json", jsonl: "json", ndjson: "json", html: "html", htm: "html", xml: "xml", svg: "svg",
  xsd: "xml", css: "css", scss: "css", less: "css", sh: "bash", bash: "bash", zsh: "bash", ps1: "powershell",
  psm1: "powershell", java: "java", kt: "kotlin", kts: "kotlin", scala: "scala", groovy: "groovy",
  gradle: "groovy", go: "go", rs: "rust", c: "c", h: "c", cc: "cpp", cpp: "cpp", hpp: "cpp", cs: "csharp",
  rb: "ruby", php: "php", swift: "swift", m: "objc", r: "r", lua: "lua", pl: "perl", yml: "yaml",
  yaml: "yaml", toml: "toml", ini: "ini", cfg: "ini", conf: "ini", properties: "properties", bat: "bat",
  cmd: "bat", tf: "hcl", proto: "protobuf", graphql: "graphql", dockerfile: "bash",
}));

// "" when the name says nothing about the language.
export function langOf(path) {
  const name = String(path ?? "").split("/").pop().toLowerCase();
  if (name === "dockerfile" || name === "makefile") return "bash";
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : EXTENSIONS.get(name.slice(dot + 1)) || "";
}

function tooLong(text) {
  if (text.length > MAX_CHARS) return true;
  let lines = 1;
  for (let at = text.indexOf("\n"); at >= 0 && lines <= MAX_LINES; at = text.indexOf("\n", at + 1)) {
    if (at + 1 < text.length) lines++;
  }
  return lines > MAX_LINES;
}

export function tokens(lang, text) {
  const source = String(text ?? "");
  if (!source) return [];
  if (tooLong(source)) return [["", source]];
  const language = named(lang) || fallback;
  const out = [];
  if (language === markup) markup(source, out);
  else scan(language, source, out);
  return out;
}
