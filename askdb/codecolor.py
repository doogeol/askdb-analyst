"""Syntax colour for the static pages (answer and wiki exports, shares): the same classes as the web screen's
code.js (t-k keyword, t-s string, t-c comment, t-n number, t-f function, t-t type, t-a attribute, t-v variable),
as spans with classes only, so a page needs the embedded CSS below and no script. A smaller set of languages
than code.js has; the rest is left plain. Text that is too long is coloured up to a cut and the rest stays plain."""

from __future__ import annotations

import html
import json
import re

MAX_CHARS = 100_000
MAX_LINES = 3000
NOTE = "처음 {lines:,}줄만 색을 입혔습니다."

# Light and dark, as on the screen (app.css); the dark pair follows the reader's system setting.
CSS = (
    ":root{--t-k:#8A3A8F;--t-s:#2A6B2E;--t-c:#5E594F;--t-n:#8F3F0C;--t-f:#0A6266;--t-t:#28599A;--t-a:#7A5A00;--t-v:#AB291F}"
    "@media screen and (prefers-color-scheme:dark){:root{--t-k:#D9A0DD;--t-s:#9BD49C;--t-c:#A5A093;--t-n:#F0A56E;"
    "--t-f:#6FCBC6;--t-t:#86B6EE;--t-a:#E0C06A;--t-v:#FF9A8E}}"
    ".t-k{color:var(--t-k)}.t-s{color:var(--t-s)}.t-c{color:var(--t-c)}.t-n{color:var(--t-n)}.t-f{color:var(--t-f)}"
    ".t-t{color:var(--t-t)}.t-a{color:var(--t-a)}.t-v{color:var(--t-v)}"
    ".codenote{font-size:.85rem;opacity:.75}"
    "@media print{.t-k,.t-s,.t-c,.t-n,.t-f,.t-t,.t-a,.t-v{print-color-adjust:exact;-webkit-print-color-adjust:exact}}"
)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _call(text: str, end: int) -> bool:
    while end < len(text) and text[end] in " \t":
        end += 1
    return text[end:end + 1] == "("


_NAME = r"[^\W\d]\w*"
_NUMBER = r"(?:0[xXbBoO][\da-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)[a-zA-Z]*"
_DOUBLE = r'"[^"\\\n]*(?:\\[\s\S][^"\\\n]*)*"?'
_SINGLE = r"'[^'\\\n]*(?:\\[\s\S][^'\\\n]*)*'?"
_BLOCK = r"/\*[\s\S]*?(?:\*/|$)"


def _tripled(q: str) -> str:
    return rf"{q}{{3}}[^{q}\\]*(?:(?:\\[\s\S]|{q}(?!{q}{q}))[^{q}\\]*)*(?:{q}{{3}})?"


def _r(source: str, cls=""):
    return re.compile(source), cls


_SPACE = _r(r"\s+")

_SQL_KEYWORDS = _words(
    "add all alter analyze and any as asc begin between by cascade case cast check collate column commit constraint copy "
    "create cross cube current database default delete desc describe distinct do drop else end escape except exclude "
    "exists explain false fetch filter first following for foreign from full function grant group grouping having if "
    "ilike in index inner insert intersect interval into is join key last lateral left like limit materialized merge "
    "natural no not null nulls of offset on only or order outer over partition pivot preceding primary procedure "
    "qualify range recursive references rename replace returning revoke right rollback rollup row rows schema select "
    "set show similar table tablesample temp temporary then to top transaction trigger true truncate unbounded union "
    "unique unpivot update using values view when where window with within")
_SQL_TYPES = _words(
    "array bigint binary bit blob bool boolean bytea char character clob date datetime decimal double float float4 "
    "float8 hugeint int int2 int4 int8 integer json jsonb list map nchar number numeric nvarchar precision real serial "
    "smallint string struct text time timestamp timestamptz tinyint ubigint uinteger usmallint utinyint uuid varbinary "
    "varchar varchar2")


def _sql_word(word, text, start, end, state):
    low = word.lower()
    if low in _SQL_TYPES:
        return "t-t"
    if low in _SQL_KEYWORDS:
        return "t-f" if low in ("left", "right", "replace") and _call(text, end) else "t-k"
    return "t-f" if _call(text, end) else ""


_SQL = [
    _SPACE, _r(r"--[^\n]*", "t-c"), _r(_BLOCK, "t-c"), _r(r"'[^']*(?:''[^']*)*'?", "t-s"), _r(r'"[^"\n]*"?'),
    _r(r"`[^`\n]*`?"), _r(r"::"), _r(r"[:@$][A-Za-z_]\w*|\$\d+", "t-v"), _r(_NUMBER, "t-n"), _r(_NAME, _sql_word),
]

_PY_KEYWORDS = _words(
    "False None True and as assert async await break case class continue def del elif else except finally for from "
    "global if import in is lambda match nonlocal not or pass raise return try while with yield")
_PY_TYPES = _words("bool bytes dict float frozenset int list object set str tuple type")
_PY_BUILTINS = _words(
    "abs all any enumerate filter format getattr hasattr input isinstance iter len map max min next open print range "
    "repr reversed round setattr sorted sum super zip")


def _py_word(word, text, start, end, state):
    if word in _PY_KEYWORDS:
        return "t-k"
    if word in _PY_TYPES:
        return "t-t"
    if word in _PY_BUILTINS or _call(text, end):
        return "t-f"
    return "t-v" if word in ("self", "cls") else ""


_PYTHON = [
    _SPACE, _r(r"#[^\n]*", "t-c"),
    _r(rf"[rRbBuUfF]{{0,2}}(?:{_tripled(chr(34))}|{_tripled(chr(39))}|{_DOUBLE}|{_SINGLE})", "t-s"),
    _r(r"@[A-Za-z_][\w.]*", "t-f"), _r(_NUMBER, "t-n"), _r(_NAME, _py_word),
]

_JS_KEYWORDS = _words(
    "abstract as async await break case catch class const continue debugger declare default delete do else enum export "
    "extends false finally for from function get if implements import in instanceof interface keyof let new null of "
    "private protected public readonly return satisfies set static super switch this throw true try type typeof "
    "undefined var void while with yield")
_JS_TYPES = _words("any bigint boolean never number object string symbol unknown")
_JS_VALUE_BEFORE = {"", "(", "=", ",", ":", "[", "!", "&", "|", "?", "{", ";", "+", "-", "*", ">", "<", "}", "return"}
_REGEX = re.compile(r"/(?![*/])[^/\\\n[]*(?:(?:\\.|\[[^\]\\\n[]*(?:\\.[^\]\\\n[]*)*\])[^/\\\n[]*)*/[a-z]*")


def _regex_literal(text, at, state):
    if text[at] != "/" or state["last"] not in _JS_VALUE_BEFORE:
        return None
    found = _REGEX.match(text[at:at + 200])
    return found and found[0]


def _capitalised(word: str) -> bool:
    return word[:1].isupper() and any(c.islower() for c in word[1:])


def _js_word(word, text, start, end, state):
    if text[start - 1:start] != ".":
        if word in _JS_KEYWORDS:
            return "t-k"
        if word in _JS_TYPES:
            return "t-t"
    if _call(text, end):
        return "t-f"
    return "t-t" if _capitalised(word) else ""


_JS = [
    _SPACE, _r(r"//[^\n]*", "t-c"), _r(_BLOCK, "t-c"), (_regex_literal, "t-s"), _r(f"{_DOUBLE}|{_SINGLE}", "t-s"),
    _r(r"`[^`\\]*(?:\\[\s\S][^`\\]*)*`?", "t-s"), _r(_NUMBER, "t-n"), _r(r"[^\W\d][\w$#]*|[$#][\w$]+", _js_word),
]


def _json_key(word, text, start, end, state):
    while end < len(text) and text[end] in " \t":
        end += 1
    return "t-a" if text[end:end + 1] == ":" else "t-s"


_JSON = [
    _SPACE, _r(_DOUBLE, _json_key), _r(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", "t-n"),
    _r(r"[A-Za-z_]\w*", lambda w, *_: "t-k" if w in ("true", "false", "null") else ""),
]


def _css_color(word, text, start, end, state):
    return "t-n" if state["value"] and re.fullmatch(r"#[\da-fA-F]{3,8}", word) else "t-t"


def _css_word(word, text, start, end, state):
    if word.startswith("--"):
        return "t-v"
    if _call(text, end):
        return "t-f"
    rest = text[end:end + 40].lstrip(" \t")
    if state["braces"] > 0 and state["last"] in ("{", ";") and rest[:1] == ":":
        return "t-a"
    return ""


_CSS = [
    _SPACE, _r(_BLOCK, "t-c"), _r(f"{_DOUBLE}|{_SINGLE}", "t-s"), _r(r"@[A-Za-z-]+", "t-k"),
    _r(r"![ \t]*important", "t-k"), _r(r"#[\w-]+", _css_color),
    _r(r"-?(?:\d+(?:\.\d+)?|\.\d+)(?:%|[A-Za-z]+)?", "t-n"), _r(r"\.[A-Za-z_-][\w-]*", "t-t"),
    _r(r"-?-?[A-Za-z_][\w-]*", _css_word),
]

_SHELL_KEYWORDS = _words(
    "alias break case cd continue declare do done echo elif else esac eval exec exit export fi for foreach function if "
    "in local param read readonly return select set shift source then trap unset until while")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:\"([^\"\n]+)\"|'([^'\n]+)'|(\\?[A-Za-z_]\w*))")


def _hash_comment(text, at, state):
    if text[at] != "#" or (at and not re.match(r"[\s;|&(]", text[at - 1])):
        return None
    end = text.find("\n", at)
    return text[at:] if end < 0 else text[at:end]


def _heredoc_head(text, at, state):
    if not text.startswith("<<", at) or text.startswith("<<<", at) or text[at - 1:at] == "<":
        return None
    found = _HEREDOC.match(text, at)
    if not found:
        return None
    word = (found[2] or found[3] or found[4]).lstrip("\\")
    state["heredoc"] = (word, bool(found[1]))
    return found[0]


def _heredoc_body(text, at, state):
    """The lines after the one that opened a here-document, up to and with its closing line."""
    if not state.get("heredoc") or text[at] != "\n":
        return None
    word, dashed = state["heredoc"]
    state["heredoc"] = None
    closing = re.compile(rf"\n{chr(9) + '*' if dashed else ''}{re.escape(word)}[ \t]*(?=\n|$)")
    found = closing.search(text, at)
    return text[at:found.end()] if found else text[at:]


_BASH = [
    (_heredoc_body, "t-s"), _SPACE, (_hash_comment, "t-c"), (_heredoc_head, "t-k"),
    _r(r'"[^"\\]*(?:\\[\s\S][^"\\]*)*"?', "t-s"), _r(r"'[^']*'?", "t-s"),
    _r(r"\$(?:\{[^}\n]*\}?|[A-Za-z_][\w:]*|[0-9@#?$!*_-])", "t-v"),
    (lambda text, at, state: (m[0] if (m := re.compile(r"--?[A-Za-z][\w-]*").match(text, at))
                              and (at == 0 or text[at - 1].isspace()) else None), "t-a"),
    _r(r"\d+(?:\.\d+)?(?![\w.-])", "t-n"),
    _r(r"[A-Za-z_][\w.-]*", lambda w, *_: "t-k" if w.lower() in _SHELL_KEYWORDS else ""), _r(r"\\[\s\S]"),
]


def _c_like(keywords: str, types: str, *first):
    reserved, typed = _words(keywords), _words(types)

    def word(w, text, start, end, state):
        if w in reserved:
            return "t-k"
        if w in typed:
            return "t-t"
        if _call(text, end):
            return "t-f"
        return "t-t" if _capitalised(w) else ""

    return [_SPACE, _r(r"//[^\n]*", "t-c"), _r(_BLOCK, "t-c"), *first, _r(_DOUBLE, "t-s"),
            _r(r"'(?:\\[^\n'][^\n']{0,8}|[^'\\\n])'", "t-s"), _r(_NUMBER, "t-n"), _r(_NAME, word)]


_CPP = _c_like(
    "alignas auto break case catch class const constexpr continue default delete do else enum explicit export extern "
    "false final for friend goto if inline mutable namespace new noexcept nullptr NULL operator override private "
    "protected public register return sizeof static static_assert struct switch template this throw true try typedef "
    "typename union using virtual volatile while",
    "bool char char16_t char32_t double float int long short signed unsigned void wchar_t size_t ssize_t int8_t "
    "int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t", _r(r"#[ \t]*[a-z]+", "t-k"))
_JAVA = _c_like(
    "abstract assert break case catch class const continue default do else enum extends false final finally for goto "
    "if implements import instanceof interface native new null package permits private protected public record return "
    "sealed static strictfp super switch synchronized this throw throws transient true try var volatile while yield",
    "boolean byte char double float int long short void", _r(_tripled('"'), "t-s"), _r(r"@[A-Za-z_][\w.]*", "t-f"))
_CSHARP = _c_like(
    "abstract as async await base break case catch checked class const continue default delegate do else enum event "
    "explicit extern false finally fixed for foreach goto if implicit in interface internal is lock namespace new null "
    "operator out override params private protected public readonly ref return sealed sizeof static struct switch "
    "this throw true try typeof unchecked unsafe using var virtual void volatile while yield",
    "bool byte char decimal double dynamic float int long object sbyte short string uint ulong ushort",
    _r(r'@"[^"]*(?:""[^"]*)*"', "t-s"), _r(r"#[ \t]*[a-z]+", "t-k"))
_GO = _c_like(
    "break case chan const continue default defer else fallthrough false for func go goto if import interface iota map "
    "nil package range return select struct switch true type var",
    "any bool byte comparable complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string uint "
    "uint8 uint16 uint32 uint64 uintptr", _r(r"`[^`]*`?", "t-s"))
_RUST = _c_like(
    "as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move "
    "mut pub ref return self Self static struct super trait true type unsafe use where while",
    "bool char f32 f64 i8 i16 i32 i64 i128 isize str u8 u16 u32 u64 u128 usize",
    _r(r'b?r#"[\s\S]*?(?:"#|$)', "t-s"), _r(r"#!?\[[^\]\n]*\]?", "t-f"), _r(r"'[A-Za-z_]\w*(?!')", "t-v"))
_KOTLIN = _c_like(
    "abstract as break by catch class companion const constructor continue data do else enum false final finally for "
    "fun if import in inline interface internal is lateinit null object open operator override package private "
    "protected public return sealed super suspend this throw true try typealias val var vararg when where while",
    "Any Array Boolean Byte Char Double Float Int List Long Map Nothing Set Short String Unit",
    _r(_tripled('"'), "t-s"), _r(r"@[A-Za-z_][\w.:]*", "t-f"))

_QUOTED = re.compile(_SINGLE)


def _apostrophe_safe(text, at, state):
    if text[at] != "'" or (at and text[at - 1].isalnum()):
        return None
    return _QUOTED.match(text, at)[0]


def _yaml_plain(word, text, start, end, state):
    if text[end:end + 1] == ":" and (end + 1 >= len(text) or text[end + 1].isspace()):
        return "t-a"
    if re.fullmatch(r"(?i)true|false|null|yes|no|on|off", word):
        return "t-k"
    return "t-n" if re.fullmatch(r"\d+(?:\.\d+)?", word) else ""


def _yaml_quoted(word, text, start, end, state):
    rest = text[end:end + 40].lstrip(" \t")
    return "t-a" if rest[:1] == ":" else "t-s"


_YAML = [
    _SPACE,
    (lambda text, at, state: _hash_comment(text, at, state) if at == 0 or text[at - 1].isspace() else None, "t-c"),
    _r(r'"[^"\\\n]*(?:\\[\s\S][^"\\\n]*)*"?', _yaml_quoted), (_apostrophe_safe, "t-s"), _r(r"[&*][\w-]+", "t-v"),
    _r(r"[\w][\w./-]*", _yaml_plain),
]

# Ruby, Perl, R, TOML, INI, Makefile, CMake and the like: a "#" (or ";") comment, strings, numbers, a few words.
_HASHED = [
    _SPACE, (lambda text, at, state: _hash_comment(text, at, state) if at == 0 or text[at - 1].isspace() else None, "t-c"),
    _r(_DOUBLE, "t-s"), (_apostrophe_safe, "t-s"), _r(r"[\[]\w[\w. -]*[\]]", "t-t"), _r(_NUMBER, "t-n"),
    _r(r"[@$:]{1,2}[A-Za-z_]\w*", "t-v"), _r(_NAME, ""),
]

_FALLBACK = [
    _SPACE,
    (lambda text, at, state: (text[at:(text.find("\n", at) if "\n" in text[at:] else len(text))]
                              if (at == 0 or text[at - 1].isspace())
                              and (text[at] == "#" or text.startswith("//", at) or text.startswith("--", at)) else None), ""),
    _r(_DOUBLE, "t-s"), (_apostrophe_safe, "t-s"), _r(r"\d+(?:\.\d+)?", "t-n"), _r(_NAME),
]

_LANGUAGES = {
    "sql": _SQL, "postgres": _SQL, "postgresql": _SQL, "pgsql": _SQL, "mysql": _SQL, "tsql": _SQL, "sqlite": _SQL,
    "python": _PYTHON, "py": _PYTHON,
    "javascript": _JS, "js": _JS, "jsx": _JS, "typescript": _JS, "ts": _JS, "tsx": _JS, "mjs": _JS,
    "json": _JSON, "jsonc": _JSON, "css": _CSS, "scss": _CSS,
    "bash": _BASH, "sh": _BASH, "shell": _BASH, "zsh": _BASH, "console": _BASH, "dockerfile": _BASH,
    "c": _CPP, "h": _CPP, "cpp": _CPP, "c++": _CPP, "hpp": _CPP, "cc": _CPP,
    "java": _JAVA, "scala": _JAVA, "groovy": _JAVA, "cs": _CSHARP, "c#": _CSHARP, "csharp": _CSHARP, "go": _GO, "golang": _GO,
    "rust": _RUST, "rs": _RUST, "kotlin": _KOTLIN, "kt": _KOTLIN,
    "yaml": _YAML, "yml": _YAML,
    "ruby": _HASHED, "rb": _HASHED, "perl": _HASHED, "r": _HASHED, "toml": _HASHED, "ini": _HASHED,
    "makefile": _HASHED, "make": _HASHED, "cmake": _HASHED,
}
_MARKUP = {"html", "xml", "svg", "htm"}

_TAG = re.compile(r"</?[A-Za-z][\w:.-]*")
_ATTR = re.compile(r"[^\s\"'<>/=`]+")
_VALUE = re.compile(r"\"[^\"]*\"?|'[^']*'?")


def known(lang: str) -> bool:
    low = (lang or "").lower()
    return low in _LANGUAGES or low in _MARKUP


def cut(text: str) -> int:
    """Where the coloured part ends: len(text) when it all is."""
    end = len(text)
    if end > MAX_CHARS:
        end = text.rfind("\n", 0, MAX_CHARS)
        end = MAX_CHARS if end < 0 else end
    at = -1
    for _ in range(MAX_LINES):
        at = text.find("\n", at + 1, end)
        if at < 0:
            return end
    return at


def _put(out: list, cls: str, text: str) -> None:
    if text:
        if out and out[-1][0] == cls:
            out[-1][1] += text
        else:
            out.append([cls, text])


def _scan(rules, text: str, out: list) -> None:
    state = {"last": "", "braces": 0, "value": False, "heredoc": None}
    at, size = 0, len(text)
    while at < size:
        found, cls = None, ""
        for pattern, kind in rules:
            if isinstance(pattern, re.Pattern):
                match = pattern.match(text, at)
                found = match[0] if match else None
            else:
                found = pattern(text, at, state)
            if not found:
                continue
            cls = kind(found, text, at, at + len(found), state) if callable(kind) else kind
            break
        if not found:
            found = text[at]
        _put(out, cls, found)
        at += len(found)
        if cls != "t-c" and not found[0].isspace():
            state["last"] = "x" if len(found) > 6 else found
            if found == "{":
                state["braces"] += 1
            elif found == "}":
                state["braces"] = max(0, state["braces"] - 1)
                state["value"] = False
            elif found == ";":
                state["value"] = False
            elif found == ":" and state["braces"] > 0:
                state["value"] = True


def _markup(text: str, out: list) -> None:
    at = 0
    while at < len(text):
        if text[at] != "<":
            end = text.find("<", at)
            end = len(text) if end < 0 else end
            _put(out, "", text[at:end])
            at = end
            continue
        if text.startswith("<!--", at):
            end = text.find("-->", at)
            end = len(text) if end < 0 else end + 3
            _put(out, "t-c", text[at:end])
            at = end
            continue
        if text.startswith(("<!", "<?"), at):
            end = text.find(">", at)
            end = len(text) if end < 0 else end + 1
            _put(out, "t-k", text[at:end])
            at = end
            continue
        tag = _TAG.match(text, at)
        if not tag:
            _put(out, "", text[at])
            at += 1
            continue
        _put(out, "t-t", tag[0])
        at = tag.end()
        closed = False
        while at < len(text) and text[at] != "<":
            if text[at].isspace():
                _put(out, "", text[at])
                at += 1
            elif text[at] == ">" or text.startswith("/>", at):
                closed = text[at] == ">"
                mark = ">" if closed else "/>"
                _put(out, "t-t", mark)
                at += len(mark)
                break
            elif (value := _VALUE.match(text, at)):
                _put(out, "t-s", value[0])
                at = value.end()
            elif (attr := _ATTR.match(text, at)):
                _put(out, "t-a", attr[0])
                at = attr.end()
            else:
                _put(out, "", text[at])
                at += 1
        name = tag[0][1:].lower()
        if closed and name in ("script", "style"):
            found = re.compile(rf"</{name}(?![\w-])", re.I).search(text, at)
            stop = found.start() if found else len(text)
            _scan(_JS if name == "script" else _CSS, text[at:stop], out)
            at = stop


def tokens(lang: str, text: str) -> list[list[str]]:
    """[class, text] pieces that join back to `text`; a class is "" or one of the t-* names."""
    text = str(text or "")
    head = cut(text)
    out: list = []
    low = (lang or "").lower()
    if low in _MARKUP:
        _markup(text[:head], out)
    else:
        _scan(_LANGUAGES.get(low) or _FALLBACK, text[:head], out)
    _put(out, "", text[head:])
    return out


def render(lang: str, text: str) -> str:
    """The escaped text with classed spans. A language that is not known (and not sniffed) comes back plain."""
    text = str(text or "")
    lang = (lang or "").lower() or sniff(text)
    if not known(lang):
        return html.escape(text)
    return "".join(f'<span class="{c}">{html.escape(t)}</span>' if c else html.escape(t) for c, t in tokens(lang, text))


def note(text: str) -> str:
    """A sentence for text that was only partly coloured, "" otherwise."""
    head = cut(str(text or ""))
    return NOTE.format(lines=str(text[:head]).count("\n") + 1) if head < len(text) else ""


# --- an unlabelled fence ------------------------------------------------------------------------

_SQL_START = re.compile(
    r"\s*(?:--[^\n]*\n\s*)*(?:select\s+(?:distinct\s+)?(?:[\w.\"`*]+(?:\([^)]*\))?(?:\s+as\s+\w+)?)(?:\s*,\s*(?:[\w.\"`*]+(?:\([^)]*\))?(?:\s+as\s+\w+)?))*\s+from\s+[\w\"`.\[\]]+|select\s+[\d'\"*][^\n]*|"
    r"with\s+\w+(?:\s*\([^)]*\))?\s+as\s*\(|insert\s+into\s+\S+|update\s+\S+\s+set\s|delete\s+from\s+\S+|"
    r"create\s+(?:or\s+replace\s+)?(?:temp\w*\s+)?(?:table|view|index)\s+\S+|alter\s+table\s+\S+|drop\s+table\s+\S+)",
    re.I)
_SIGNS = {
    "python": [r"^[ \t]*def \w+\(.*\)[^\n]*:[ \t]*$", r"^[ \t]*class \w+[^\n]*:[ \t]*$", r"^(?:import \w[\w.]*|from [\w.]+ import \w)",
               r"^if __name__ ?== ?[\"']__main__[\"']", r"\bprint\(", r"^[ \t]*(?:elif|else|try|finally)[^\n]*:[ \t]*$",
               r"\bself\.\w+"],
    "javascript": [r"^[ \t]*(?:const|let|var) \w+ ?=", r"^[ \t]*(?:async )?function \w*\(", r"=> ?[{(\w]", r"\bconsole\.\w+\(",
                   r"^import [\w{}*, ]+ from ['\"]", r"^export (?:default|const|function|class)\b", r"===?"],
    "java": [r"^(?:public |private |protected )?(?:static )?class \w+", r"^import java\.", r"\bSystem\.out\.print",
             r"^package [\w.]+;"],
    "cpp": [r"^#include ?[<\"]", r"^(?:int|void) main\(", r"\bstd::\w+"],
    "go": [r"^package \w+$", r"^func (?:\(\w+ \*?\w+\) )?\w+\(", r"\bfmt\.\w+\("],
    "rust": [r"^fn \w+[(<]", r"^use \w+::", r"^let mut \w+", r"\bprintln!\("],
}
_SIGN_NEED = {"python": 2, "javascript": 2, "java": 2, "cpp": 1, "go": 2, "rust": 2}
_SHELL_START = re.compile(
    r"(?:\$ )?(?:sudo |git |npm |npx |pip3? |python3? |cd |ls |curl |wget |echo |export |mkdir |rm |cp |mv |cat |grep |"
    r"docker |apt(?:-get)? |brew |make |chmod |source |uv |cargo |go )")
_MARK = re.compile(r"\s*<(?:!doctype html|html|svg|\?xml)", re.I)
_YAML_LINE = re.compile(r"[ \t]*(?:- )?[\w.-]+:(?: [^\n]*)?$")


def sniff(text: str) -> str:
    """The language of text with no label, or "" unless it is plain: no colour is better than a wrong one."""
    text = str(text or "")[:20000].strip("\n")
    body = text.strip()
    if len(body) < 3:
        return ""
    if body[0] in "{[" and body[-1] in "}]":
        try:
            json.loads(body)
            return "json"
        except ValueError:
            pass
    head = body.split("\n", 1)[0]
    if head.startswith("#!"):
        return "bash" if re.search(r"\b(?:ba|z)?sh\b", head) else "python" if "python" in head else "javascript" if "node" in head else ""
    if _MARK.match(body):
        return "html"
    if body[0] == "<" and body[-1] == ">" and re.search(r"</\w[\w:.-]*>", body):
        return "html"
    if _SQL_START.match(body):
        return "sql"
    lines = [line for line in body.split("\n") if line.strip()]
    for lang, signs in _SIGNS.items():
        if sum(bool(re.search(sign, text, re.M)) for sign in signs) >= _SIGN_NEED[lang]:
            return lang
    if all(_SHELL_START.match(line) or line.lstrip().startswith("#") or line.startswith((" ", "\t", "|", "&&"))
           for line in lines) and _SHELL_START.match(lines[0]):
        return "bash"
    if len(lines) >= 3 and sum(bool(_YAML_LINE.match(line)) or line.lstrip().startswith("#") for line in lines) == len(lines) \
            and sum(bool(_YAML_LINE.match(line)) for line in lines) >= 3 and "{" not in body and ";" not in body:
        return "yaml"
    if re.match(r"[\w.#:\[\]>~ *,-]+\s*\{\s*[\w-]+\s*:[^{}]*;", body):
        return "css"
    return ""
