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

// A here-document: `<<WORD`, `<<-WORD`, `<<'WORD'`. The lines after the one that opens it, up to and
// with the closing line, are one string.
const HEREDOC = /<<(-?)[ \t]*(?:"([^"\n]+)"|'([^'\n]+)'|(\\?[A-Za-z_]\w*))/y;
const heredocHead = {
  exec(text, at, state) {
    if (!text.startsWith("<<", at) || text.startsWith("<<<", at) || text[at - 1] === "<") return null;
    HEREDOC.lastIndex = at;
    const found = HEREDOC.exec(text);
    if (!found) return null;
    state.heredoc = { word: (found[2] || found[3] || found[4]).replace(/^\\/, ""), dashed: !!found[1] };
    return found[0];
  },
};
const heredocBody = {
  exec(text, at, state) {
    if (!state.heredoc || text[at] !== "\n") return null;
    const { word, dashed } = state.heredoc;
    state.heredoc = null;
    const closing = new RegExp(`\\n${dashed ? "\\t*" : ""}${word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}[ \\t]*(?=\\n|$)`, "g");
    closing.lastIndex = at;
    const found = closing.exec(text);
    return text.slice(at, found ? found.index + found[0].length : text.length);
  },
};

const bash = [
  [heredocBody, "t-s"],
  SPACE,
  [heredocHead, "t-k"],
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
const powershell = [SPACE, rule("<#[^]*?(?:#>|$)", "t-c"), ...bash.slice(3)];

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


// --- more languages (the label of a fence or the extension of a file picks them) -----------------

const csharp = cLike("abstract as async await base break case catch checked class const continue default delegate do else enum event explicit extern false finally fixed for foreach goto if implicit in interface internal is lock namespace new null operator out override params private protected public readonly ref return sealed sizeof static struct switch this throw true try typeof unchecked unsafe using var virtual void volatile while yield",
  "bool byte char decimal double dynamic float int long object sbyte short string uint ulong ushort",
  rule('@"[^"]*(?:""[^"]*)*"', "t-s"), rule("#[ \\t]*[a-z]+", "t-k"));
const scala = cLike("abstract case catch class def do else enum extends false final finally for given if implicit import lazy match new null object override package private protected return sealed super then this throw trait true try type using val var while with yield",
  "Any Boolean Double Float Int List Long Map Nothing Option Seq Set String Unit", rule(tripled('"'), "t-s"));
const swift = cLike("actor as associatedtype async await break case catch class continue default defer deinit do else enum extension fallthrough false fileprivate for func guard if import in init inout internal is let nil open operator private protocol public repeat rethrows return self Self static struct subscript super switch throw throws true try typealias var where while",
  "Any Array Bool Character Dictionary Double Float Int Optional Set String UInt Void",
  rule(tripled('"'), "t-s"), rule("[@#][A-Za-z_]\\w*", "t-f"));
const php = cLike("abstract and array as break case catch class clone const continue declare default do echo else elseif empty extends false final finally fn for foreach function global if implements include instanceof interface isset list match namespace new null or print private protected public readonly require return static switch throw trait true try unset use var while yield",
  "array bool callable float int iterable mixed object string void",
  rule("#[^\\n]*", "t-c"), rule("\\$[A-Za-z_]\\w*", "t-v"), rule(SINGLE, "t-s"));

// Names and numbers with the comments of the language; the words in `keywords` are keywords.
function simple({ comments, strings = [rule(DOUBLE, "t-s"), rule(SINGLE, "t-s")], keywords = "", types = "", fold = false, extra = [] }) {
  const reserved = words(keywords), typed = words(types);
  const key = (word) => (fold ? word.toLowerCase() : word);
  return [SPACE, ...comments, ...extra, ...strings, rule(NUMBER, "t-n"), rule("[\\p{L}_][\\p{L}\\p{N}_$]*", (word, text, start, end) => {
    if (reserved.has(key(word))) return "t-k";
    if (typed.has(key(word))) return "t-t";
    return call(text, end) ? "t-f" : "";
  }, "u")];
}

// A "#" comment after a space or at the start; a quote inside a word is an apostrophe.
const apostrophe = { exec(text, at) {
  if (text[at] !== "'" || (at > 0 && /[\p{L}\p{N}]/u.test(text[at - 1]))) return null;
  QUOTED.lastIndex = at;
  return QUOTED.exec(text)[0];
} };
const hashed = simple({
  comments: [[lineComment((text, at) => (text[at] === "#" || (text[at] === ";" && /^[ \t]*$/.test(text.slice(text.lastIndexOf("\n", at - 1) + 1, at))))
    && (at === 0 || /\s/.test(text[at - 1]))), "t-c"]],
  strings: [rule(DOUBLE, "t-s"), [apostrophe, "t-s"], rule("[@$:]{1,2}[A-Za-z_]\\w*", "t-v")],
  keywords: "alias and begin break case class def defined do else elsif end ensure false for foreach function if in include loop module next nil not or our package rescue require return self sub then true unless until use when while yield TRUE FALSE NULL NA repeat ifeq ifdef ifndef endif define set project",
});
// TOML, INI and properties: [section] lines and the key before "=".
const ini = simple({
  comments: [[lineComment((text, at) => (text[at] === "#" && (at === 0 || /\s/.test(text[at - 1])))
    || (text[at] === ";" && /^[ \t]*$/.test(text.slice(text.lastIndexOf("\n", at - 1) + 1, at)))), "t-c"]],
  strings: [rule(DOUBLE, "t-s"), [apostrophe, "t-s"], rule("^[ \\t]*\\[+[\\w. -]+\\]+", "t-t", "m"), rule("^[ \\t]*[\\w.-]+(?=[ \\t]*[=:])", "t-a", "m")],
  keywords: "true false",
});
const lua = simple({
  comments: [rule("--\\[\\[[^]*?(?:\\]\\]|$)", "t-c"), rule("--[^\\n]*", "t-c")],
  strings: [rule("\\[\\[[^]*?(?:\\]\\]|$)", "t-s"), rule(DOUBLE, "t-s"), rule(SINGLE, "t-s")],
  keywords: "and break do else elseif end false for function goto if in local nil not or repeat return then true until while",
});
const bat = simple({
  comments: [rule("(?:@?rem(?![\\w])|::)[^\\n]*", "t-c", "i")],
  strings: [rule('"[^"\\n]*"?', "t-s")], fold: true,
  extra: [rule("%[~\\w]+%?|%%\\w", "t-v"), rule(":[A-Za-z_]\\w*", "t-f")],
  keywords: "call copy del dir do echo else endlocal equ exist exit for geq goto gtr if in leq lss md move neq not pause rd set setlocal shift start",
});
const verilog = simple({
  comments: [rule("\\/\\/[^\\n]*", "t-c"), rule(BLOCK_COMMENT, "t-c")],
  strings: [rule(DOUBLE, "t-s")],
  extra: [rule("\\d*'[sS]?[bBoOdDhH][\\da-fA-FxXzZ_?]+", "t-n"), rule("`[A-Za-z_]\\w*", "t-k"), rule("\\$[A-Za-z_]\\w*", "t-f")],
  keywords: "always always_comb always_ff always_latch and assign begin case casex casez class default else end endcase endclass endfunction endgenerate endinterface endmodule endpackage endtask enum for function generate genvar if import initial inout input interface localparam module negedge not or output package parameter posedge struct task typedef union while",
  types: "bit byte int integer logic real reg signed time unsigned wire",
});
const vhdl = simple({
  comments: [rule("--[^\\n]*", "t-c")], strings: [rule(DOUBLE, "t-s"), rule("'.'", "t-s")], fold: true,
  extra: [rule('[xXbBoO]"[\\da-fA-F_]*"', "t-n")],
  keywords: "after and architecture assert begin block body case component constant downto else elsif end entity for function generate if in inout is library loop map nand nor not of or others out package port procedure process report return select signal subtype then to type until use variable wait when while with xor",
  types: "bit bit_vector boolean integer natural positive real signed std_logic std_logic_vector std_ulogic string time unsigned",
});
const asm = simple({
  comments: [rule(";[^\\n]*", "t-c"), rule("\\/\\/[^\\n]*", "t-c"), rule(BLOCK_COMMENT, "t-c"),
    [lineComment((text, at) => text[at] === "#" && /^[ \t]*$/.test(text.slice(text.lastIndexOf("\n", at - 1) + 1, at))), "t-c"]],
  strings: [rule(DOUBLE, "t-s"), rule(SINGLE, "t-s")], fold: true,
  extra: [rule("^[A-Za-z_.][\\w.$]*:(?=\\s|$)", "t-f", "m"), rule("\\.[A-Za-z_]\\w*", "t-k"), rule("%[A-Za-z]\\w*", "t-v")],
  keywords: "adc add adds and b bl bx beq bne bge blt call cbnz cbz cmp dec div idiv imul inc int jg jge jl jle jmp je jne jnz jz ldp ldr lea lsl lsr mov movs mul neg nop not or orr pop push ret shl shr str stp sub subs syscall test xor eor",
  types: "al ah ax bl bp bx cl cx dl dx eax ebp ebx ecx edi edx esi esp lr pc rax rbp rbx rcx rdi rdx rsi rsp sp xzr",
});
const markdown = [
  rule("^#{1,6}[ \\t].*", "t-k", "m"), rule("^[ \\t]*(?:```|~~~)[^\\n]*", "t-c", "m"), rule("`[^`\\n]+`", "t-s"),
  rule("\\[[^\\]\\n]*\\]\\([^)\\n]*\\)", "t-f"), rule("^[ \\t]*(?:[-*+]|\\d+\\.)(?=[ \\t])", "t-a", "m"), rule("^>.*", "t-c", "m"),
  rule("[\\p{L}\\p{N}_]+", "", "u"), SPACE,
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
  const state = { last: "", braces: 0, value: false, heredoc: null };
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
  csharp: java, cs: java, scala: java, groovy: java, swift: java, php: java,
  toml: yaml, ini: yaml, properties: yaml, bat: bash, cmd: bash, dockerfile: bash, makefile: bash,
}));

// Names the fence labels and extensions use for the languages above.
for (const [names, rules] of [
  [["postgres", "postgresql", "pgsql", "mysql", "tsql", "sqlite", "plsql"], sql],
  [["mjs", "cjs", "mts", "cts", "node"], javascript], [["jsonc", "json5", "jsonl", "ndjson"], json],
  [["htm", "vue", "svelte", "xhtml", "xsd"], markup], [["scss", "less", "sass"], css],
  [["console", "shellscript", "dockerfile", "makefile", "make", "mk"], bash], [["bat", "cmd", "batch"], bat],
  [["h", "cc", "cxx", "hpp", "hh", "c++", "objc", "objective-c", "m", "mm", "cuda", "cu"], cpp],
  [["kt", "kts"], kotlin], [["rs"], rust], [["golang"], go], [["cs", "csharp", "c#"], csharp], [["scala", "sc"], scala],
  [["groovy", "gradle"], java], [["swift"], swift], [["php"], php],
  [["rb", "ruby", "perl", "pl", "r", "cmake", "hcl", "tf", "proto", "graphql"], hashed],
  [["toml", "ini", "cfg", "conf", "properties"], ini],
  [["lua"], lua], [["verilog", "v", "sv", "svh", "systemverilog"], verilog], [["vhdl", "vhd"], vhdl],
  [["asm", "s", "nasm", "gas", "masm", "assembly"], asm], [["md", "markdown"], markdown],
]) for (const name of names) LANGUAGES.set(name, rules);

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
for (const [ext, name] of Object.entries({ scss: "scss", sass: "scss", v: "verilog", sv: "verilog", svh: "verilog", vhd: "vhdl",
  vhdl: "vhdl", asm: "asm", s: "asm", mk: "make", cmake: "cmake", md: "markdown", markdown: "markdown", lua: "lua", pm: "perl", rake: "ruby",
  gemspec: "ruby", jsonc: "json", json5: "json", cu: "cpp", cxx: "cpp", hh: "cpp", mm: "cpp", hxx: "cpp", ipp: "cpp", php: "php", rb: "ruby",
  pl: "perl", r: "r", scala: "scala", swift: "swift", cs: "csharp", toml: "toml", ini: "ini", cfg: "ini", conf: "ini",
  properties: "properties", bat: "bat", cmd: "bat", m: "cpp" })) EXTENSIONS.set(ext, name);

export function langOf(path) {
  const name = String(path ?? "").split("/").pop().toLowerCase();
  if (name === "dockerfile" || name.startsWith("dockerfile.") || name === "makefile" || name === "gnumakefile") return "bash";
  if (name === "cmakelists.txt") return "cmake";
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : EXTENSIONS.get(name.slice(dot + 1)) || "";
}

// Where the coloured part ends: the whole text, or the end of the 3000th line, or the last line that
// ends within 100,000 characters.
export function cutAt(text) {
  let end = text.length;
  if (end > MAX_CHARS) {
    end = text.lastIndexOf("\n", MAX_CHARS);
    if (end < 0) end = MAX_CHARS;
  }
  let at = -1;
  for (let n = 0; n < MAX_LINES; n++) {
    at = text.indexOf("\n", at + 1);
    if (at < 0 || at >= end) return end;
  }
  return at;
}

// The display setting 코드 문법 색: off, every text comes back as one plain piece.
let colouring = true;
export const setColouring = (on) => { colouring = on !== false; };
export const isColouring = () => colouring;

// The pieces (as `tokens`); `.partial` says that the text was longer than what is coloured.
export function tokens(lang, text) {
  const source = String(text ?? "");
  if (!source) return [];
  if (!colouring) return [["", source]];
  const head = cutAt(source);
  const language = named(lang) || fallback;
  const out = [];
  if (language === markup) markup(source.slice(0, head), out);
  else scan(language, source.slice(0, head), out);
  if (head < source.length) {
    put(out, "", source.slice(head));
    out.partial = source.slice(0, head).split("\n").length;
  }
  return out;
}

// --- an unlabelled fence ----------------------------------------------------------------------

const SQL_START = /^\s*(?:--[^\n]*\n\s*)*(?:select\s+(?:distinct\s+)?(?:[\w."`*]+(?:\([^)]*\))?(?:\s+as\s+\w+)?)(?:\s*,\s*(?:[\w."`*]+(?:\([^)]*\))?(?:\s+as\s+\w+)?))*\s+from\s+[\w"`.[\]]+|select\s+[\d'"*][^\n]*|with\s+\w+(?:\s*\([^)]*\))?\s+as\s*\(|insert\s+into\s+\S+|update\s+\S+\s+set\s|delete\s+from\s+\S+|create\s+(?:or\s+replace\s+)?(?:temp\w*\s+)?(?:table|view|index)\s+\S+|alter\s+table\s+\S+|drop\s+table\s+\S+)/i;
const SIGNS = {
  python: [2, /^[ \t]*def \w+\(.*\)[^\n]*:[ \t]*$/m, /^[ \t]*class \w+[^\n]*:[ \t]*$/m, /^(?:import \w[\w.]*|from [\w.]+ import \w)/m,
    /^if __name__ ?== ?["']__main__["']/m, /\bprint\(/, /^[ \t]*(?:elif|else|try|finally)[^\n]*:[ \t]*$/m, /\bself\.\w+/],
  javascript: [2, /^[ \t]*(?:const|let|var) \w+ ?=/m, /^[ \t]*(?:async )?function \w*\(/m, /=> ?[{(\w]/, /\bconsole\.\w+\(/,
    /^import [\w{}*, ]+ from ['"]/m, /^export (?:default|const|function|class)\b/m, /===?/],
  java: [2, /^(?:public |private |protected )?(?:static )?class \w+/m, /^import java\./m, /\bSystem\.out\.print/, /^package [\w.]+;/m],
  cpp: [1, /^#include ?[<"]/m, /^(?:int|void) main\(/m, /\bstd::\w+/],
  go: [2, /^package \w+$/m, /^func (?:\(\w+ \*?\w+\) )?\w+\(/m, /\bfmt\.\w+\(/],
  rust: [2, /^fn \w+[(<]/m, /^use \w+::/m, /^let mut \w+/m, /\bprintln!\(/],
};
const SHELL_START = /^(?:\$ )?(?:sudo |git |npm |npx |pip3? |python3? |cd |ls |curl |wget |echo |export |mkdir |rm |cp |mv |cat |grep |docker |apt(?:-get)? |brew |make |chmod |source |uv |cargo |go )/;
const YAML_LINE = /^[ \t]*(?:- )?[\w.-]+:(?: [^\n]*)?$/;

// The language of a text that has no label, or "" unless it is plain: no colour is better than a wrong
// one. Only the first 20,000 characters are read.
export function sniff(text) {
  const source = String(text ?? "").slice(0, 20000).replace(/^\n+|\n+$/g, "");
  const body = source.trim();
  if (body.length < 3) return "";
  if ("{[".includes(body[0]) && "}]".includes(body[body.length - 1])) {
    try { JSON.parse(body); return "json"; } catch { /* not JSON */ }
  }
  const head = body.split("\n", 1)[0];
  if (head.startsWith("#!")) return /\b(?:ba|z)?sh\b/.test(head) ? "bash" : head.includes("python") ? "python" : head.includes("node") ? "javascript" : "";
  if (/^\s*<(?:!doctype html|html|svg|\?xml)/i.test(body)) return "html";
  if (body[0] === "<" && body.endsWith(">") && /<\/\w[\w:.-]*>/.test(body)) return "html";
  if (SQL_START.test(body)) return "sql";
  for (const [lang, [need, ...signs]] of Object.entries(SIGNS)) {
    if (signs.filter((sign) => sign.test(source)).length >= need) return lang;
  }
  const lines = body.split("\n").filter((line) => line.trim());
  if (SHELL_START.test(lines[0]) && lines.every((line) => SHELL_START.test(line) || line.trimStart().startsWith("#") || /^[ \t|&]/.test(line))) return "bash";
  const keys = lines.filter((line) => YAML_LINE.test(line)).length;
  if (lines.length >= 3 && keys >= 3 && lines.every((line) => YAML_LINE.test(line) || line.trimStart().startsWith("#")) && !/[{;]/.test(body)) return "yaml";
  if (/^[\w.#:[\]>~ *,-]+\s*\{\s*[\w-]+\s*:[^{}]*;/.test(body)) return "css";
  return "";
}
