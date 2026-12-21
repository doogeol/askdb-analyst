"""MDX notes: read, never run (docs/design-mdx.md, section 11 for the small rules the design left open).

`parse(text)` reads a note into a plain tree, `lower(tree)` writes that tree as the wiki's Markdown plus a
list of notes, `to_md(text)` is both, `mask(text)` blanks the JSX noise of a source (same length, same line
breaks), `tokens(text)` lists the spans an editor colours, `escape_for_mdx(markdown)` makes Markdown safe to
keep as `.mdx`. Nothing in a note is ever run, imported, fetched or opened: an expression is read by one
literal reader and anything else stays text. Every scanner is one forward pass (no backtracking regular
expression runs over note text); the browser's `mdx.js` follows the same rules, byte for byte.
"""
from __future__ import annotations

import re
from bisect import bisect_right

MAX_BODY = 1_000_000
MAX_DEPTH = 32
MAX_NODES = 20_000
MAX_ATTRS = 32
MAX_ATTR_VALUE = 100_000
MAX_LITERAL = 16
MAX_CONSTS = 200
MAX_EXPANSION = 10_000   # nodes that the references to constants may expand to, in one document
MAX_COLS = 64
MAX_ROWS = 2_000
MAX_ESM_LINES = 200
MAX_FRONT = 8192

KNOWN = ["Accordion", "Badge", "Callout", "Card", "CardGrid", "Chart", "Details", "Diagram", "Image", "Kanban",
         "Mermaid", "Step", "Steps", "Tab", "Table", "Tabs", "Timeline",
         "br", "code", "details", "div", "em", "kbd", "mark", "small", "span", "strong", "sub", "summary", "sup"]
_KNOWN = frozenset(KNOWN)
LOWER_OK = frozenset(["div", "span", "kbd", "sub", "sup", "details", "summary", "br", "mark", "small", "strong", "em",
                      "code"])
DATA_NAMES = frozenset(["Table", "Chart", "Kanban", "Timeline"])

# Placeholders: %name% %line% %detail%.
NOTE_WORDS = {
    "unknown_component": "지원하지 않는 컴포넌트: <%name%>",
    "unsafe_prop": "안전하지 않은 속성 제외: %name%",
    "esm": "import·export 줄: 실행하지 않음",
    "expr": "계산하지 않은 식: {%detail%}",
    "bad_data": "읽을 수 없는 데이터: <%name%>",
    "truncated": "표가 길어 일부만 넣었습니다",
    "parse_error": "MDX로 읽지 못했습니다 (%line%번째 줄)",
}
ERROR_WORDS = {
    "unclosed": "닫히지 않은 태그, 속성, 식 또는 주석이 있습니다",
    "mismatch": "닫는 태그가 열린 태그와 맞지 않습니다",
    "too_deep": "중첩이 너무 깊습니다",
    "too_many": "요소가 너무 많습니다",
    "too_large": "내용이 너무 큽니다",
}

SNIPPETS = {
    "Callout": '<Callout type="info" title="제목">\n  내용을 적습니다.\n</Callout>\n',
    "Tabs": ('<Tabs>\n  <Tab label="첫째">\n    내용\n  </Tab>\n  <Tab label="둘째">\n    내용\n  </Tab>\n</Tabs>\n'),
    "Details": '<Details summary="자세히 보기">\n  내용을 적습니다.\n</Details>\n',
    "Steps": ('<Steps>\n  <Step title="첫 단계">\n    설명\n  </Step>\n  <Step title="둘째 단계">\n    설명\n  </Step>\n'
              '</Steps>\n'),
    "Card": '<Card title="제목" href="https://example.com">\n  설명\n</Card>\n',
    "Table": '<Table>\n```csv\n이름,값\n가,1\n나,2\n```\n</Table>\n',
    "Chart": '<Chart type="bar" title="제목">\n```csv\n월,매출\n1월,10\n2월,20\n```\n</Chart>\n',
    "Timeline": ('<Timeline data={[{ date: "2026-01-01", title: "시작" }, '
                 '{ date: "2026-02-01", title: "다음" }]} />\n'),
    "Kanban": ('<Kanban data={[{ title: "할 일", items: ["가"] }, { title: "진행 중", items: ["나"] }, '
               '{ title: "완료", items: [] }]} />\n'),
    "Mermaid": '<Mermaid>\n```mermaid\ngraph TD\n  A --> B\n```\n</Mermaid>\n',
    "Image": '<Image src="그림.png" alt="설명" width={400} />\n',
}

_WS = frozenset(" \t\n\r\f\v")
_NO = object()
_SPEC = re.compile(r"[\\`{\n]|<[A-Za-z>/!]")
_BRACES = re.compile(r"\\[\s\S]|[{}]")
_BRUN = re.compile(r"\{+")
_ESCRUN = re.compile(r"(?:\\[^<{}\n])+")
_TICKRUN = re.compile(r"\\[\s\S]|`+")
_SIMPLE = {'"': '"', "'": "'", "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_CALLOUT = {"note": "note", "info": "info", "tip": "tip", "warn": "warn", "caution": "caution", "warning": "warn",
            "danger": "caution", "error": "caution", "success": "tip"}
_KEEP_ATTRS = frozenset(["title", "label", "summary", "alt"])
_REFUSED = frozenset(["dangerouslysetinnerhtml", "style", "srcdoc", "innerhtml", "formaction"])
_SILENT = frozenset(["ref", "key", "classname", "id"])


class _Fail(Exception):
    def __init__(self, code, line):
        Exception.__init__(self, code)
        self.code = code
        self.line = line


# ---- small text helpers (ASCII rules, so both languages agree) --------------------------------------------------

def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _lstrip(s):
    i, n = 0, len(s)
    while i < n and s[i] in _WS:
        i += 1
    return s[i:]


def _rstrip(s):
    j = len(s)
    while j > 0 and s[j - 1] in _WS:
        j -= 1
    return s[:j]


def _strip(s):
    return _rstrip(_lstrip(s))


def _blank(s):
    for c in s:
        if c not in _WS:
            return False
    return True


def _alpha(c):
    return ("a" <= c <= "z") or ("A" <= c <= "Z")


def _digit(c):
    return "0" <= c <= "9"


def _idstart(c):
    return _alpha(c) or c == "_" or c == "$"


def _idchar(c):
    return _idstart(c) or _digit(c)


def _junk(code):
    return (code <= 0x20 or 0x7F <= code <= 0xA0 or code == 0x1680 or code == 0x180E or 0x2000 <= code <= 0x200F
            or 0x2028 <= code <= 0x202F or code == 0x205F or code == 0x2060 or code == 0x3000 or code == 0xFEFF)


def _trunc(text, size):
    return text if len(text) <= size else text[:size] + "…"


def _split_front(text):
    """Skip a leading `---` block that looks like front matter (its text is not parsed: key lines, comments, list items)."""
    lines = text.split("\n")
    if len(lines) < 3 or _rstrip(lines[0].lstrip("\ufeff")) != "---":
        return text
    size, keys = 0, 0
    for number in range(1, len(lines)):
        line = lines[number]
        if _rstrip(line) == "---":
            if keys == 0:
                return text
            return "\n".join(lines[number + 1:])
        size += len(line) + 1
        if size > MAX_FRONT:
            return text
        body = _strip(line)
        if body == "" or body[0] == "#" or line[0] in " \t-":
            continue
        colon = line.find(":")
        if colon <= 0 or " " in line[:colon] and line[0] not in "\"'":
            return text
        keys += 1
    return text


# ---- values -----------------------------------------------------------------------------------------------------

def _is_n(v):
    return isinstance(v, dict) and len(v) == 1 and isinstance(v.get("$n"), str)


def _is_code(v):
    return isinstance(v, dict) and len(v) == 1 and isinstance(v.get("$code"), str)


def _is_obj(v):
    return isinstance(v, dict) and not _is_n(v) and not _is_code(v)


def _scalar(v):
    if _is_n(v):
        return v["$n"]
    if _is_code(v):
        return v["$code"]
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return ""
    if isinstance(v, list):
        return "[…]"
    return "{…}"


def _text_of(v):
    return v if isinstance(v, str) else _scalar(v)


def esc(s):
    s = s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    out = []
    for c in s:
        if c in "\\`*_[]<>|~=#!{}":
            out.append("\\")
        out.append(c)
    return "".join(out)


def _code_span(text):
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if text == "":
        return ""
    longest = run = 0
    for c in text:
        if c == "`":
            run += 1
            if run > longest:
                longest = run
        else:
            run = 0
    ticks = "`" * (longest + 1)
    if text[0] == "`" or text[-1] == "`":
        text = " " + text + " "
    return ticks + text + ticks


def _cell(v):
    if isinstance(v, str):
        return esc(v)
    if _is_code(v):
        return _code_span(v["$code"].replace("|", "\\|"))
    return _scalar(v)


def _fence_text(lang, text):
    longest = run = 0
    for c in text:
        if c == "`":
            run += 1
            if run > longest:
                longest = run
        else:
            run = 0
    ticks = "`" * (longest + 1 if longest + 1 > 3 else 3)
    return ticks + lang + "\n" + (text + "\n" if text != "" else "") + ticks


def _safe_url(v, mailto):
    t = "".join(c for c in v if not _junk(ord(c)))
    if t == "":
        return False
    tl = _lower(t)
    if tl.startswith("http://") or tl.startswith("https://"):
        return True
    if mailto and tl.startswith("mailto:"):
        return True
    for bad in ("&#", "&colon;", "&tab;", "&newline;"):
        if bad in tl:
            return False
    if t[:2] == "//" or t[:2] == "/\\" or t[0] == "\\":
        return False
    i = t.find("/")
    head = t if i < 0 else t[:i]
    return ":" not in head


def _dest_ok(v):
    if not isinstance(v, str) or v == "":
        return False
    for c in v:
        if _junk(ord(c)) or c in "()<>\\":
            return False
    return True


# ---- the literal reader (the only thing that reads an expression) ----------------------------------------------

def _hex4(s, i):
    if i + 4 > len(s):
        return -1
    value = 0
    for k in range(i, i + 4):
        c = s[k]
        if "0" <= c <= "9":
            d = ord(c) - 48
        elif "a" <= c <= "f":
            d = ord(c) - 87
        elif "A" <= c <= "F":
            d = ord(c) - 55
        else:
            return -1
        value = value * 16 + d
    return value


class _Consts(dict):
    """The constants of a document, with what their references have expanded to so far: a constant that holds
    another twice doubles at every step, so the sum is bounded (MAX_EXPANSION), and a reference over it is a
    bad literal."""

    def __init__(self):
        super().__init__()
        self.sizes = {}
        self.spent = 0


class _Reader:
    def __init__(self, src, consts, line):
        self.size = 0
        self.s = src
        self.n = len(src)
        self.i = 0
        self.consts = consts
        self.line = line

    def ws(self):
        s, n, i = self.s, self.n, self.i
        while i < n and s[i] in _WS:
            i += 1
        self.i = i

    def value(self, depth):
        self.ws()
        s, i = self.s, self.i
        if i >= self.n:
            return _NO
        self.size += 1
        c = s[i]
        if c == '"' or c == "'":
            return self.string(c)
        if c == "`":
            return self.template()
        if c == "-" or _digit(c):
            return self.number()
        if c == "[":
            return self.array(depth + 1)
        if c == "{":
            return self.object(depth + 1)
        if _idstart(c):
            word = self.word()
            if word == "true":
                return True
            if word == "false":
                return False
            if word == "null":
                return None
            if word in self.consts:
                size = self.consts.sizes.get(word, 1) if isinstance(self.consts, _Consts) else 1
                if size > 1:
                    self.size += size - 1
                    self.consts.spent += size
                    if self.consts.spent > MAX_EXPANSION:
                        return _NO
                return self.consts[word]
        return _NO

    def word(self):
        s, n, i = self.s, self.n, self.i
        j = i + 1
        while j < n and _idchar(s[j]):
            j += 1
        self.i = j
        return s[i:j]

    def escape(self, i, out, tpl):
        """s[i] is the char after a backslash: append its meaning to out, return the next index or -1."""
        s, n = self.s, self.n
        e = s[i] if i < n else ""
        if e != "" and e in _SIMPLE:
            out.append(_SIMPLE[e])
            return i + 1
        if tpl and (e == "`" or e == "$"):
            out.append(e)
            return i + 1
        if e == "u":
            code = _hex4(s, i + 1)
            if code < 0:
                return -1
            i += 5
            if 0xD800 <= code <= 0xDBFF:
                if s[i:i + 2] == "\\u":
                    low = _hex4(s, i + 2)
                    if 0xDC00 <= low <= 0xDFFF:
                        out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
                        return i + 6
                out.append("\ufffd")
            elif 0xDC00 <= code <= 0xDFFF:
                out.append("\ufffd")
            else:
                out.append(chr(code))
            return i
        return -1

    def string(self, q):
        s, n = self.s, self.n
        i = self.i + 1
        out = []
        while True:
            if i >= n:
                return _NO
            c = s[i]
            if c == q:
                self.i = i + 1
                return "".join(out)
            if c == "\n":
                return _NO
            if c == "\\":
                i = self.escape(i + 1, out, False)
                if i < 0:
                    return _NO
            else:
                out.append(c)
                i += 1

    def template(self):
        s, n = self.s, self.n
        i = self.i + 1
        out = []
        while True:
            if i >= n:
                return _NO
            c = s[i]
            if c == "`":
                self.i = i + 1
                return "".join(out)
            if c == "$" and s[i + 1:i + 2] == "{":
                return _NO
            if c == "\\":
                i = self.escape(i + 1, out, True)
                if i < 0:
                    return _NO
            else:
                out.append(c)
                i += 1

    def number(self):
        s, n, i = self.s, self.n, self.i
        j = i
        if s[j] == "-":
            j += 1
        if j >= n or not _digit(s[j]):
            return _NO
        while j < n and _digit(s[j]):
            j += 1
        if j < n and s[j] == ".":
            j += 1
            if j >= n or not _digit(s[j]):
                return _NO
            while j < n and _digit(s[j]):
                j += 1
        if j < n and (s[j] == "e" or s[j] == "E"):
            j += 1
            if j < n and (s[j] == "+" or s[j] == "-"):
                j += 1
            if j >= n or not _digit(s[j]):
                return _NO
            while j < n and _digit(s[j]):
                j += 1
        if j - i > 40:
            return _NO
        if j < n and (_idchar(s[j]) or s[j] == "."):
            return _NO
        self.i = j
        return {"$n": s[i:j]}

    def array(self, depth):
        if depth > MAX_LITERAL:
            raise _Fail("too_deep", self.line)
        self.i += 1
        out = []
        while True:
            self.ws()
            if self.i >= self.n:
                return _NO
            if self.s[self.i] == "]":
                self.i += 1
                return out
            v = self.value(depth)
            if v is _NO:
                return _NO
            out.append(v)
            self.ws()
            c = self.s[self.i] if self.i < self.n else ""
            if c == ",":
                self.i += 1
            elif c == "]":
                self.i += 1
                return out
            else:
                return _NO

    def object(self, depth):
        if depth > MAX_LITERAL:
            raise _Fail("too_deep", self.line)
        self.i += 1
        out = {}
        while True:
            self.ws()
            if self.i >= self.n:
                return _NO
            c = self.s[self.i]
            if c == "}":
                self.i += 1
                return out
            if c == '"' or c == "'":
                key = self.string(c)
                if key is _NO:
                    return _NO
            elif _idstart(c):
                key = self.word()
            else:
                return _NO
            self.ws()
            if self.i >= self.n or self.s[self.i] != ":":
                return _NO
            self.i += 1
            v = self.value(depth)
            if v is _NO:
                return _NO
            out[key] = v
            self.ws()
            c = self.s[self.i] if self.i < self.n else ""
            if c == ",":
                self.i += 1
            elif c == "}":
                self.i += 1
                return out
            else:
                return _NO


def _read_value(src, consts, line, name=None):
    r = _Reader(src, consts, line)
    v = r.value(0)
    if v is _NO:
        return _NO
    r.ws()
    if r.i != r.n:
        return _NO
    if name is not None and isinstance(consts, _Consts):
        consts.sizes[name] = r.size
    return v


def _source_of(content):
    return _strip(content).replace("\n", " ")


# ---- ESM lines --------------------------------------------------------------------------------------------------

def _word_at(s, i, word):
    return s.startswith(word, i) and not _idchar(s[i + len(word):i + len(word) + 1])


def _skip_sp(s, i, n):
    while i < n and (s[i] == " " or s[i] == "\t"):
        i += 1
    return i


def _is_esm_line(s, k, n):
    """s[k] starts a line at column 0."""
    if s.startswith("import", k):
        i = k + 6
        j = _skip_sp(s, i, n)
        if j == i:
            return False
        c = s[j:j + 1]
        if c != "" and c in "\"'{*":
            return True
        if _idstart(c):
            m = j + 1
            while m < n and _idchar(s[m]):
                m += 1
            m = _skip_sp(s, m, n)
            return s[m:m + 1] == "," or _word_at(s, m, "from")
        return False
    if s.startswith("export", k):
        i = k + 6
        j = _skip_sp(s, i, n)
        if j == i:
            return False
        c = s[j:j + 1]
        if c == "{" or c == "*":
            return True
        for w in ("const", "let", "var", "default", "function", "class"):
            if _word_at(s, j, w):
                return True
    return False


# ---- the parser (also the scanner behind mask, tokens and escape_for_mdx) -----------------------------------------

class _Tag:
    __slots__ = ("kind", "name", "end", "props", "refused", "selfc")

    def __init__(self, kind, name, end, props=None, refused=None, selfc=False):
        self.kind = kind
        self.name = name
        self.end = end
        self.props = props
        self.refused = refused
        self.selfc = selfc


class _Frame:
    def __init__(self, kind, name, line, pos, props=None, refused=None):
        self.kind = kind
        self.name = name
        self.line = line
        self.pos = pos
        self.props = props
        self.refused = refused
        self.children = []
        self.pieces = []
        self.run_a = -1
        self.run_b = -1
        self.notes = []


class _Ctx:
    def __init__(self, consts, notes, inline=False):
        self.consts = consts
        self.notes = notes
        self.inline = inline
        self.br = ""


class _Parser:
    def __init__(self, s):
        self.s = s
        self.n = len(s)
        ls = [0]
        i = s.find("\n")
        while i != -1:
            ls.append(i + 1)
            i = s.find("\n", i + 1)
        self.ls = ls
        self.consts = _Consts()
        self.nodes = 0
        self.bt_line = -1
        self.bt_pair = {}
        self.br_ps = 0
        self.br_pe = 0
        self.br_match = {}
        self.rec = None
        self.recs = None

    # -- positions
    def line_of(self, p):
        return bisect_right(self.ls, p)

    def count(self, p):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _Fail("too_many", self.line_of(p))

    def blank_to_eol(self, p):
        s, n = self.s, self.n
        while p < n and s[p] != "\n":
            if s[p] not in _WS:
                return False
            p += 1
        return True

    def blank_range(self, a, b):
        s = self.s
        while a < b:
            if s[a] not in _WS:
                return False
            a += 1
        return True

    # -- code spans: pairs of equal backtick runs on one line
    def line_spans(self, a, e):
        """[(start, end)] of the code spans of the line s[a:e]."""
        runs = [(m.start() + a, len(m.group())) for m in _TICKRUN.finditer(self.s[a:e]) if m.group()[0] == "`"]
        nxt = [-1] * len(runs)
        seen = {}
        for k in range(len(runs) - 1, -1, -1):
            nxt[k] = seen.get(runs[k][1], -1)
            seen[runs[k][1]] = k
        spans = []
        k = 0
        while k < len(runs):
            j = nxt[k]
            if j >= 0:
                spans.append((runs[k][0], runs[j][0] + runs[j][1]))
                k = j + 1
            else:
                k += 1
        return spans

    def code_end(self, p):
        li = self.line_of(p)
        if li != self.bt_line:
            self.bt_line = li
            a = self.ls[li - 1]
            e = self.s.find("\n", a)
            if e < 0:
                e = self.n
            self.bt_pair = dict(self.line_spans(a, e))
        return self.bt_pair.get(p, -1)

    # -- braces: matched by one pass over the paragraph (braces inside code spans do not count)
    def brace_close(self, p):
        if not (self.br_ps <= p < self.br_pe):
            s = self.s
            ps = self.ls[self.line_of(p) - 1]
            pe = ps
            spans = []
            while pe < self.n:
                e = s.find("\n", pe)
                if e < 0:
                    e = self.n
                if pe > ps and (self.blank_range(pe, e) or self.fence_line(pe, e)):
                    break
                if s.find("`", pe, e) >= 0:
                    spans.extend(self.line_spans(pe, e))
                pe = e + 1
            if pe > self.n:
                pe = self.n
            stack = []
            match = {}
            j = 0
            for m in _BRACES.finditer(s[ps:pe]):
                c = m.group()
                if c != "{" and c != "}":
                    continue
                at = m.start() + ps
                while j < len(spans) and spans[j][1] <= at:
                    j += 1
                if j < len(spans) and spans[j][0] <= at:
                    continue
                if c == "{":
                    stack.append(at)
                elif stack:
                    match[stack.pop()] = at
            self.br_ps, self.br_pe, self.br_match = ps, pe, match
        return self.br_match.get(p, -1)

    def fence_line(self, a, e):
        """The line s[a:e] opens a fence (any indentation)."""
        s = self.s
        k = _skip_sp(s, a, e)
        if k >= e or (s[k] != "`" and s[k] != "~"):
            return False
        return s.startswith(s[k] * 3, k)

    def expr_end(self, k):
        s, n = self.s, self.n
        depth = 0
        i = k
        while i < n:
            c = s[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return i
            elif c == '"' or c == "'" or c == "`":
                j = i + 1
                while j < n and s[j] != c:
                    if s[j] == "\\":
                        j += 1
                    j += 1
                i = j
            i += 1
        raise _Fail("unclosed", self.line_of(k))

    # -- fences (md.py rule)
    def fence_at(self, ls0, k, deep):
        s, n = self.s, self.n
        ch = s[k]
        q = k
        while q < n and s[q] == ch:
            q += 1
        mlen = q - k
        if mlen < 3:
            return None
        r = _skip_sp(s, q, n)
        t = r
        while t < n and (_idchar(s[t]) and s[t] != "$" or s[t] in "+#.-"):
            t += 1
        lang = _lower(s[r:t])
        e = s.find("\n", q)
        if e < 0:
            return (lang, n, n, n, k - ls0)
        cs = e + 1
        p = cs
        while p < n:
            le = s.find("\n", p)
            if le < 0:
                le = n
            if self.closes(p, le, ch, mlen, deep):
                after = le + 1 if le + 1 < n else n
                return (lang, cs, p, after, k - ls0)
            p = le + 1
        return (lang, cs, n, n, k - ls0)

    def closes(self, p, le, ch, mlen, deep):
        s = self.s
        i = p
        while i < le and (s[i] == " " or (deep and s[i] == "\t")):
            i += 1
        if not deep and i - p > 3:
            return False
        j = le
        while j > i and (s[j - 1] == " " or s[j - 1] == "\t"):
            j -= 1
        if j - i < mlen:
            return False
        for m in range(i, j):
            if s[m] != ch:
                return False
        return True

    def fence_text(self, cs, ce, indent):
        s = self.s
        text = s[cs:ce]
        if text.endswith("\n"):
            text = text[:-1]
        if indent > 0 and text != "":
            out = []
            for line in text.split("\n"):
                m = 0
                while m < indent and m < len(line) and (line[m] == " " or line[m] == "\t"):
                    m += 1
                out.append(line[m:])
            text = "\n".join(out)
        return text

    # -- ESM
    def esm_end(self, k):
        s, n = self.s, self.n
        depth = 0
        tpl = False
        lines = 0
        p = k
        while True:
            le = s.find("\n", p)
            if le < 0:
                le = n
            i = p
            while i < le:
                c = s[i]
                if tpl:
                    if c == "\\":
                        i += 1
                    elif c == "`":
                        tpl = False
                elif c == '"' or c == "'":
                    j = i + 1
                    while j < le and s[j] != c:
                        if s[j] == "\\":
                            j += 1
                        j += 1
                    i = j
                elif c == "`":
                    tpl = True
                elif c == "(" or c == "[" or c == "{":
                    depth += 1
                elif c == ")" or c == "]" or c == "}":
                    depth -= 1
                elif c == "/" and s[i + 1:i + 2] == "/":
                    break
                i += 1
            lines += 1
            if depth <= 0 and not tpl:
                return le
            if le >= n:
                return n
            if lines >= MAX_ESM_LINES:
                return le
            nx = le + 1
            ne = s.find("\n", nx)
            if ne < 0:
                ne = n
            if self.blank_range(nx, ne):
                return le
            p = nx

    def esm_ok(self, pos, follow):
        if pos == 0 or pos == follow:
            return True
        li = self.line_of(pos)
        return self.blank_range(self.ls[li - 2], pos - 1)

    def esm_node(self, k, end):
        s = self.s
        text = s[k:end]
        kind = "import" if text.startswith("import") else "export"
        name = None
        i = k + 6
        if kind == "export":
            i = _skip_sp(s, i, end)
            for w in ("const", "let", "var", "function", "class"):
                if _word_at(s, i, w):
                    j = _skip_sp(s, i + len(w), end)
                    if s[j:j + 1] != "" and _idstart(s[j]):
                        m = j + 1
                        while m < end and _idchar(s[m]):
                            m += 1
                        name = s[j:m]
                        if w == "const" or w == "let" or w == "var":
                            m = _skip_sp(s, m, end)
                            if s[m:m + 1] == "=":
                                value = _strip(s[m + 1:end])
                                if value.endswith(";"):
                                    value = value[:-1]
                                if len(self.consts) >= MAX_CONSTS and name not in self.consts:
                                    raise _Fail("too_many", self.line_of(k))
                                got = _read_value(value, self.consts, self.line_of(k), name)
                                if got is not _NO:
                                    self.consts[name] = got
                    break
        return {"type": "esm", "line": self.line_of(k), "end": self.line_of(end), "kind": kind, "name": name,
                "text": text}

    # -- tags
    def read_name(self, j):
        s, n = self.s, self.n
        c = s[j:j + 1]
        if "A" <= c <= "Z" and c != "":
            m = j + 1
            while True:
                while m < n and (_alpha(s[m]) or _digit(s[m])):
                    m += 1
                if m + 1 < n and s[m] == "." and _alpha(s[m + 1]):
                    m += 2
                    continue
                break
            return s[j:m], m
        if "a" <= c <= "z" and c != "":
            m = j + 1
            while m < n and (_alpha(s[m]) or _digit(s[m]) or s[m] == "-"):
                m += 1
            name = s[j:m]
            if name in LOWER_OK:
                return name, m
        return None, j

    def skip_ws(self, i):
        s, n = self.s, self.n
        while i < n and s[i] in _WS:
            i += 1
        return i

    def read_tag(self, p):
        """The tag that starts at s[p] == '<', or None (text). Raises `unclosed` for a tag that never ends."""
        s, n = self.s, self.n
        j = p + 1
        rec = [] if self.rec is not None else None
        keeps = []
        if j >= n:
            return None
        c = s[j]
        if c == "!":
            if s.startswith("!--", j):
                e = s.find("-->", j + 3)
                if e < 0:
                    raise _Fail("unclosed", self.line_of(p))
                return _Tag("comment", "", e + 3)
            return None
        if c == ">":
            if rec is not None:
                self.rec.append([p, j + 1, "tag"])
            return _Tag("open", "", j + 1, {}, [])
        if c == "/":
            j += 1
            if s[j:j + 1] == ">":
                if rec is not None:
                    self.rec.append([p, j + 1, "tag"])
                return _Tag("close", "", j + 1)
            name, j2 = self.read_name(j)
            if name is None:
                return None
            k = self.skip_ws(j2)
            if s[k:k + 1] == ">":
                if rec is not None:
                    self.rec.append([p, k + 1, "tag"])
                return _Tag("close", name, k + 1)
            return None
        name, j = self.read_name(j)
        if name is None:
            return None
        d = s[j:j + 1]
        if d == "":
            raise _Fail("unclosed", self.line_of(p))
        if not (d == ">" or d == "/" or d in _WS):
            return None
        if rec is not None:
            rec.append([p, j, "tag"])
        props, refused = {}, []
        count = 0
        k = j
        while True:
            k = self.skip_ws(k)
            if k >= n:
                raise _Fail("unclosed", self.line_of(p))
            c = s[k]
            if c == ">":
                if rec is not None:
                    rec.append([k, k + 1, "tag"])
                    self.commit(rec, keeps)
                return _Tag("open", name, k + 1, props, refused, name == "br")
            if c == "/":
                if s[k + 1:k + 2] == ">":
                    if rec is not None:
                        rec.append([k, k + 2, "tag"])
                        self.commit(rec, keeps)
                    return _Tag("self", name, k + 2, props, refused, True)
                return None
            count += 1
            if count > MAX_ATTRS:
                raise _Fail("too_many", self.line_of(p))
            if c == "{":
                e = self.expr_end(k)
                if rec is not None:
                    rec.append([k, e + 1, "expr"])
                if "..." not in refused:
                    refused.append("...")
                k = e + 1
                continue
            if not (_alpha(c) or c == "_" or c == ":"):
                return None
            m = k + 1
            while m < n and (_alpha(s[m]) or _digit(s[m]) or s[m] in "_:.-"):
                m += 1
            aname = s[k:m]
            if rec is not None:
                rec.append([k, m, "attr"])
            k2 = self.skip_ws(m)
            if s[k2:k2 + 1] == "=":
                k3 = self.skip_ws(k2 + 1)
                if k3 >= n:
                    raise _Fail("unclosed", self.line_of(p))
                q = s[k3]
                lname = _lower(aname)
                if q == '"' or q == "'":
                    e = s.find(q, k3 + 1)
                    if e < 0:
                        raise _Fail("unclosed", self.line_of(p))
                    if e - k3 - 1 > MAX_ATTR_VALUE:
                        raise _Fail("too_large", self.line_of(p))
                    value = s[k3 + 1:e]
                    if rec is not None:
                        rec.append([k3, e + 1, "string"])
                        if lname in _KEEP_ATTRS:
                            keeps.append([k3 + 1, e])
                    k = e + 1
                elif q == "{":
                    e = self.expr_end(k3)
                    if e - k3 - 1 > MAX_ATTR_VALUE:
                        raise _Fail("too_large", self.line_of(p))
                    inner = s[k3 + 1:e]
                    value = _NO
                    if rec is None:
                        value = _read_value(inner, self.consts, self.line_of(k3))
                        if value is _NO:
                            value = {"$code": _source_of(inner)}
                    else:
                        rec.append([k3, e + 1, "expr"])
                    k = e + 1
                else:
                    return None
            else:
                value = True
                k = m
            if rec is not None:
                continue
            self.set_prop(props, refused, aname, value)

    def commit(self, rec, keeps):
        self.rec.extend(rec)
        self.recs.extend(keeps)

    @staticmethod
    def set_prop(props, refused, name, value):
        lname = _lower(name)
        if lname.startswith("on") or lname in _REFUSED:
            if name not in refused:
                refused.append(name)
        elif lname in _SILENT:
            pass
        elif lname == "href" or lname == "src":
            if isinstance(value, str) and _safe_url(value, lname == "href"):
                props[name] = value
            elif name not in refused:
                refused.append(name)
        else:
            props[name] = value

    # -- runs and nodes
    def emit(self, f, text, a, b):
        if not f.pieces:
            f.run_a = a
        f.pieces.append(text)
        f.run_b = b

    def flush(self, f):
        if not f.pieces:
            return
        s = self.s
        text = "".join(f.pieces)
        a, b, notes = f.run_a, f.run_b, f.notes
        f.pieces = []
        f.notes = []
        f.run_a = -1
        mid = a > 0 and s[a - 1] != "\n"
        lines = text.split("\n")
        first = 1 if mid else 0
        if mid:
            lines[0] = _lstrip(lines[0])
        low = -1
        for i in range(first, len(lines)):
            line = lines[i]
            if _blank(line):
                continue
            ind = 0
            while ind < len(line) and (line[ind] == " " or line[ind] == "\t"):
                ind += 1
            if low < 0 or ind < low:
                low = ind
        for i in range(first, len(lines)):
            lines[i] = "" if _blank(lines[i]) else lines[i][low:]
        lo, hi = 0, len(lines)
        while lo < hi and _blank(lines[lo]):
            lo += 1
        while hi > lo and _blank(lines[hi - 1]):
            hi -= 1
        out = _rstrip("\n".join(lines[lo:hi]))
        if out == "":
            return
        ia = a
        while ia < b and s[ia] in _WS:
            ia += 1
        ib = b
        while ib > ia and s[ib - 1] in _WS:
            ib -= 1
        node = {"type": "md", "line": self.line_of(ia), "end": self.line_of(ib - 1 if ib > ia else ia), "text": out}
        if notes:
            node["notes"] = notes
        self.count(ia)
        f.children.append(node)

    def element(self, f, children, end_pos):
        end = self.line_of(end_pos - 1)
        if f.name == "":
            return {"type": "fragment", "line": f.line, "end": end, "children": children}
        node = {"type": "element", "line": f.line, "end": end, "name": f.name, "known": f.name in _KNOWN,
                "props": f.props, "refused": f.refused, "children": children}
        if f.name not in _KNOWN or f.name in DATA_NAMES:
            node["src"] = self.s[f.pos:end_pos]
        return node

    def lowered(self, node, parent, a, b, p):
        """Lower an inline element now and put its text into the parent's run."""
        ctx = _Ctx(self.consts, parent.notes, True)
        s = self.s
        ls0 = self.ls[self.line_of(p) - 1]
        k = _skip_sp(s, ls0, self.n)
        ctx.br = " " if s[k:k + 1] == "|" else "\n"
        text = _lower_element(node, ctx) if node["type"] == "element" else _join(_lower_children(node["children"], ctx))
        self.emit(parent, text, a, b)

    def inline_node(self, frame, parent_text_end, end_pos):
        text = "".join(frame.pieces)
        kids = []
        if text != "" or frame.notes:
            md = {"type": "md", "line": frame.line, "end": self.line_of(end_pos - 1), "text": text}
            if frame.notes:
                md["notes"] = frame.notes
            kids.append(md)
        return self.element(frame, kids, end_pos)

    # -- the main pass
    def parse(self):
        s, n = self.s, self.n
        root = _Frame("block", "", 1, 0)
        frames = [root]
        pos = 0
        at_ls = True
        seg_start = seg_lead = 0
        seg_real = True
        esm_follow = -1
        while pos < n:
            top = frames[-1]
            if at_ls:
                at_ls = False
                seg_start = pos
                seg_real = True
                seg_lead = _skip_sp(s, pos, n)
                c = s[seg_lead] if seg_lead < n else ""
                if top.kind == "inline":
                    if c == "" or c == "\n":
                        raise _Fail("unclosed", top.line)
                else:
                    if c == "" or c == "\n":
                        e = seg_lead + 1 if seg_lead < n else n
                        self.emit(top, s[pos:e], pos, e)
                        pos = e
                        at_ls = True
                        continue
                    deep = len(frames) > 1
                    if deep or seg_lead - pos <= 3:
                        if c == "`" or c == "~":
                            fo = self.fence_at(pos, seg_lead, deep)
                            if fo is not None:
                                lang, cs, ce, after, indent = fo
                                if deep:
                                    self.flush(top)
                                    self.count(pos)
                                    top.children.append({"type": "fence", "line": self.line_of(pos),
                                                         "end": self.line_of(after - 1 if after > pos else pos),
                                                         "lang": lang, "text": self.fence_text(cs, ce, indent)})
                                else:
                                    self.emit(top, s[pos:after], pos, after)
                                pos = after
                                at_ls = True
                                continue
                        if not deep and seg_lead == pos and (c == "i" or c == "e") and self.esm_ok(pos, esm_follow) \
                                and _is_esm_line(s, pos, n):
                            end = self.esm_end(pos)
                            self.flush(top)
                            self.count(pos)
                            top.children.append(self.esm_node(pos, end))
                            pos = end
                            esm_follow = end + 1
                            continue
            m = _SPEC.search(s, pos)
            if m is None:
                self.emit(top, s[pos:], pos, n)
                pos = n
                break
            p = m.start()
            if p > pos:
                self.emit(top, s[pos:p], pos, p)
            c = s[p]
            if c == "\n":
                self.emit(top, "\n", p, p + 1)
                pos = p + 1
                at_ls = True
                continue
            if c == "\\":
                nx = s[p + 1:p + 2]
                if nx == "" or nx == "\n":
                    self.emit(top, "\\", p, p + 1)
                    pos = p + 1
                    continue
                if nx == "<" or nx == "{" or nx == "}":
                    if nx == "<":
                        low = _lower(s[p + 2:p + 9])
                        drop = not (low.startswith("http://") or low.startswith("https://") or low.startswith("mailto:"))
                    else:
                        drop = nx == "}" or s[p + 2:p + 3] != "{"
                    self.emit(top, nx if drop else s[p:p + 2], p, p + 2)
                    pos = p + 2
                    continue
                run = _ESCRUN.match(s, p)
                self.emit(top, run.group(), p, run.end())
                pos = run.end()
                continue
            if c == "`":
                q = p + 1
                while q < n and s[q] == "`":
                    q += 1
                end = self.code_end(p)
                if end >= 0:
                    self.emit(top, s[p:end], p, end)
                    pos = end
                else:
                    self.emit(top, s[p:q], p, q)
                    pos = q
                continue
            bol = (top.kind == "block" and p == seg_lead and (len(frames) > 1 or not seg_real or p - seg_start <= 3))
            if c == "{":
                if s[p + 1:p + 2] == "{":
                    run = _BRUN.match(s, p)
                    size = (run.end() - p) // 2 * 2
                    self.emit(top, s[p:p + size], p, p + size)
                    pos = p + size
                    continue
                if s[p + 1:p + 3] == "/*":
                    e = s.find("*/}", p + 3)
                    if e < 0:
                        raise _Fail("unclosed", self.line_of(p))
                    end = e + 3
                    self.count(p)
                    if bol and self.blank_to_eol(end):
                        self.flush(top)
                        top.children.append({"type": "comment", "line": self.line_of(p), "end": self.line_of(end - 1)})
                        seg_start, seg_real = end, False
                        seg_lead = _skip_sp(s, end, n)
                    else:
                        self.emit(top, "", p, end)
                    pos = end
                    continue
                r = self.brace_close(p)
                if r < 0:
                    self.emit(top, "{", p, p + 1)
                    pos = p + 1
                    continue
                same = self.line_of(p) == self.line_of(r)
                block = bol and self.blank_to_eol(r + 1)
                if not same and not block:
                    self.emit(top, "{", p, p + 1)
                    pos = p + 1
                    continue
                self.count(p)
                content = s[p + 1:r]
                line = self.line_of(p)
                if _blank(content):
                    if block:
                        self.flush(top)
                        top.children.append({"type": "comment", "line": line, "end": self.line_of(r)})
                        seg_start, seg_real = r + 1, False
                        seg_lead = _skip_sp(s, r + 1, n)
                    else:
                        self.emit(top, "", p, r + 1)
                    pos = r + 1
                    continue
                v = _read_value(content, self.consts, line)
                if v is _NO or not (isinstance(v, str) or _is_n(v)):
                    v = {"$code": _source_of(content)}
                if block:
                    self.flush(top)
                    top.children.append({"type": "expr", "line": line, "end": self.line_of(r), "value": v})
                    seg_start, seg_real = r + 1, False
                    seg_lead = _skip_sp(s, r + 1, n)
                else:
                    ctx = _Ctx(self.consts, top.notes)
                    self.emit(top, _expr_text(v, ctx, line), p, r + 1)
                pos = r + 1
                continue
            # c == "<" followed by a letter, ">", "/" or "!"
            tag = self.read_tag(p)
            if tag is None:
                self.emit(top, "<", p, p + 1)
                pos = p + 1
                continue
            end = tag.end
            if tag.kind == "comment":
                self.count(p)
                if bol and self.blank_to_eol(end):
                    self.flush(top)
                    top.children.append({"type": "comment", "line": self.line_of(p), "end": self.line_of(end - 1)})
                    seg_start, seg_real = end, False
                    seg_lead = _skip_sp(s, end, n)
                else:
                    self.emit(top, "", p, end)
                pos = end
                continue
            if tag.kind == "close":
                if tag.name == "br":
                    self.emit(top, "", p, end)
                    pos = end
                    continue
                if len(frames) == 1 or top.name != tag.name:
                    raise _Fail("mismatch", self.line_of(p))
                frames.pop()
                parent = frames[-1]
                if top.kind == "inline":
                    node = self.inline_node(top, p, end)
                    self.lowered(node, parent, top.pos, end, top.pos)
                else:
                    self.flush(top)
                    node = self.element(top, top.children, end)
                    if self.line_of(top.pos) == self.line_of(p) and not self.blank_to_eol(end):
                        self.lowered(node, parent, top.pos, end, top.pos)
                    else:
                        parent.children.append(node)
                        seg_start, seg_real = end, False
                        seg_lead = _skip_sp(s, end, n)
                pos = end
                continue
            # an opening tag
            self.count(p)
            line = self.line_of(p)
            if tag.selfc:
                f = _Frame("block", tag.name, line, p, tag.props, tag.refused)
                node = self.element(f, [], end)
                if bol and self.blank_to_eol(end):
                    self.flush(top)
                    top.children.append(node)
                    seg_start, seg_real = end, False
                    seg_lead = _skip_sp(s, end, n)
                else:
                    self.lowered(node, top, p, end, p)
                pos = end
                continue
            if len(frames) > MAX_DEPTH:
                raise _Fail("too_deep", line)
            if bol:
                self.flush(top)
                frames.append(_Frame("block", tag.name, line, p, tag.props, tag.refused))
                seg_start, seg_real = end, False
                seg_lead = _skip_sp(s, end, n)
            else:
                frames.append(_Frame("inline", tag.name, line, p, tag.props, tag.refused))
            pos = end
        if len(frames) > 1:
            raise _Fail("unclosed", frames[-1].line)
        self.flush(root)
        return root.children

    # -- mask / tokens
    def lex(self):
        s, n = self.s, self.n
        toks, blanks, keeps = [], [], []
        self.rec, self.recs = toks, keeps
        pos = 0
        at_ls = True
        esm_follow = -1
        while pos < n:
            if at_ls:
                at_ls = False
                k = _skip_sp(s, pos, n)
                c = s[k:k + 1]
                if c == "`" or c == "~":
                    fo = self.fence_at(pos, k, False) if k - pos <= 3 else None
                    if fo is not None:
                        after = fo[3]
                        toks.append([pos, after - 1 if after > pos and s[after - 1] == "\n" else after, "fence"])
                        pos = after
                        at_ls = True
                        continue
                if k == pos and (c == "i" or c == "e") and self.esm_ok(pos, esm_follow) and _is_esm_line(s, pos, n):
                    end = self.esm_end(pos)
                    toks.append([pos, end, "esm"])
                    blanks.append([pos, end])
                    pos = end
                    esm_follow = end + 1
                    continue
            m = _SPEC.search(s, pos)
            if m is None:
                break
            p = m.start()
            c = s[p]
            if c == "\n":
                pos = p + 1
                at_ls = True
                continue
            if c == "\\":
                nx = s[p + 1:p + 2]
                pos = p + 1 if nx == "" or nx == "\n" else p + 2
                continue
            if c == "`":
                q = p + 1
                while q < n and s[q] == "`":
                    q += 1
                end = self.code_end(p)
                pos = end if end >= 0 else q
                continue
            if c == "{":
                if s[p + 1:p + 2] == "{":
                    pos = p + (_BRUN.match(s, p).end() - p) // 2 * 2
                    continue
                if s[p + 1:p + 3] == "/*":
                    e = s.find("*/}", p + 3)
                    if e >= 0:
                        toks.append([p, e + 3, "comment"])
                        blanks.append([p, e + 3])
                        pos = e + 3
                    else:
                        pos = p + 1
                    continue
                r = self.brace_close(p)
                if r >= 0:
                    lead = _skip_sp(s, self.ls[self.line_of(p) - 1], n)
                    if self.line_of(p) == self.line_of(r) or (p == lead and self.blank_to_eol(r + 1)):
                        toks.append([p, r + 1, "expr"])
                        blanks.append([p, p + 1])
                        blanks.append([r, r + 1])
                        pos = r + 1
                        continue
                pos = p + 1
                continue
            try:
                tag = self.read_tag(p)
            except _Fail:
                tag = None
            if tag is None:
                pos = p + 1
                continue
            if tag.kind == "comment":
                toks.append([p, tag.end, "comment"])
            blanks.append([p, tag.end])
            pos = tag.end
        self.rec = self.recs = None
        toks.sort(key=lambda t: t[0])
        return toks, blanks, keeps

    # -- escaping Markdown for an .mdx file
    def escapes(self):
        s, n = self.s, self.n
        marks = set()
        self.rec = self.recs = None
        pos = 0
        at_ls = True
        while pos < n:
            if at_ls:
                at_ls = False
                k = _skip_sp(s, pos, n)
                c = s[k:k + 1]
                if (c == "`" or c == "~") and k - pos <= 3:
                    fo = self.fence_at(pos, k, False)
                    if fo is not None:
                        pos = fo[3]
                        at_ls = True
                        continue
            m = _SPEC.search(s, pos)
            if m is None:
                break
            p = m.start()
            c = s[p]
            if c == "\n":
                pos = p + 1
                at_ls = True
                continue
            if c == "\\":
                nx = s[p + 1:p + 2]
                pos = p + 1 if nx == "" or nx == "\n" else p + 2
                continue
            if c == "`":
                q = p + 1
                while q < n and s[q] == "`":
                    q += 1
                end = self.code_end(p)
                pos = end if end >= 0 else q
                continue
            if c == "{":
                if s[p + 1:p + 2] == "{":
                    pos = p + (_BRUN.match(s, p).end() - p) // 2 * 2
                    continue
                if s[p + 1:p + 3] == "/*":
                    marks.add(p)
                    r = self.brace_close(p)
                    if r >= 0:
                        marks.add(r)
                    pos = p + 1
                    continue
                r = self.brace_close(p)
                if r >= 0:
                    lead = _skip_sp(s, self.ls[self.line_of(p) - 1], n)
                    if self.line_of(p) == self.line_of(r) or (p == lead and self.blank_to_eol(r + 1)):
                        marks.add(p)
                        marks.add(r)
                pos = p + 1
                continue
            try:
                tag = self.read_tag(p)
                hit = tag is not None
            except _Fail:
                hit = True
            if hit:
                marks.add(p)
            pos = p + 1
        return sorted(marks)


# ---- lowering ---------------------------------------------------------------------------------------------------

def _join(parts):
    return "\n\n".join(parts)


def _note(ctx, code, line, name=None, detail=None):
    note = {"code": code, "line": line}
    if name is not None:
        note["name"] = name
    if detail is not None:
        note["detail"] = detail
    ctx.notes.append(note)


def _expr_text(v, ctx, line):
    if isinstance(v, str):
        return esc(v)
    if _is_n(v):
        return v["$n"]
    src = v["$code"]
    _note(ctx, "expr", line, None, _trunc(src, 60))
    return _code_span("{" + src + "}")


def _lower_children(children, ctx, skip=None):
    out = []
    for c in children:
        if c is skip:
            continue
        t = c.get("type")
        if t == "md":
            for note in c.get("notes") or []:
                ctx.notes.append(note)
            text = c.get("text", "")
            if text != "":
                out.append(text)
        elif t == "element":
            text = _lower_element(c, ctx)
            if text != "":
                out.append(text)
        elif t == "fragment":
            out.extend(_lower_children(c.get("children", []), ctx))
        elif t == "expr":
            text = _expr_text(c.get("value"), ctx, c.get("line", 0))
            if text != "":
                out.append(text)
        elif t == "esm":
            _note(ctx, "esm", c.get("line", 0))
        elif t == "fence":
            out.append(_fence_text(c.get("lang", ""), c.get("text", "")))
    return out


def _kids(node, ctx, skip=None):
    return _join(_lower_children(node.get("children", []), ctx, skip))


def _flat(node, ctx):
    return _strip(_kids(node, ctx).replace("\n", " "))


def _indent(text, width):
    pad = " " * width
    return "\n".join(pad + line if line != "" else "" for line in text.split("\n"))


def _prop_text(node, name):
    props = node.get("props") or {}
    if name not in props:
        return ""
    return _text_of(props[name])


def _own_notes(node, ctx):
    for name in node.get("refused") or []:
        _note(ctx, "unsafe_prop", node.get("line", 0), name)


def _bad(node, ctx):
    _note(ctx, "bad_data", node.get("line", 0), node.get("name"))
    return _fence_text("mdx", node.get("src", ""))


def _csv(text):
    rows, row, field = [], [], []
    quoted = False
    started = False
    i, n = 0, len(text)
    truncated = False
    while i < n:
        c = text[i]
        if quoted:
            if c == '"':
                if text[i + 1:i + 2] == '"':
                    field.append('"')
                    i += 1
                else:
                    quoted = False
            else:
                field.append(c)
        elif c == '"' and not field and not started:
            quoted = True
            started = True
        elif c == ",":
            row.append("".join(field) if started else _strip("".join(field)))
            field = []
            started = False
        elif c == "\n":
            row.append("".join(field) if started else _strip("".join(field)))
            field = []
            started = False
            if not (len(row) == 1 and row[0] == ""):
                rows.append(row)
            row = []
            if len(rows) > MAX_ROWS + 1:
                truncated = True
                break
        else:
            field.append(c)
        i += 1
    if not truncated and (row or field or started):
        row.append("".join(field) if started else _strip("".join(field)))
        if not (len(row) == 1 and row[0] == ""):
            rows.append(row)
    return rows, truncated


def _table_md(head, rows):
    cols = len(head)
    for r in rows:
        if len(r) > cols:
            cols = len(r)
    cut = cols > MAX_COLS
    if cut:
        cols = MAX_COLS
    head = (head + [""] * cols)[:cols]
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join(["---"] * cols) + " |"]
    for r in rows:
        r = (r + [""] * cols)[:cols]
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines), cut


def _data_of(node, ctx):
    """('val', value) | ('csv', rows, truncated) | None."""
    props = node.get("props") or {}
    if "data" in props:
        return ("val", props["data"], False)
    for c in node.get("children", []):
        if c.get("type") != "fence":
            continue
        if c.get("lang") == "json":
            try:
                v = _read_value(c.get("text", ""), ctx.consts, c.get("line", 0))
            except _Fail:
                return None
            return None if v is _NO else ("val", v, False)
        if c.get("lang") == "csv":
            rows, cut = _csv(c.get("text", ""))
            return ("csv", rows, cut)
    return None


def _grid(data):
    """(head, rows, truncated) of cell strings, or None."""
    kind, value, cut = data
    if kind == "csv":
        if not value:
            return None
        head = [esc(x) for x in value[0]]
        rows = [[esc(x) for x in r] for r in value[1:MAX_ROWS + 1]]
        return head, rows, cut or len(value) - 1 > MAX_ROWS
    if not isinstance(value, list) or not value:
        return None
    if all(_is_obj(x) for x in value):
        keys = []
        seen = set()
        for x in value:
            for k in x:
                if k not in seen:
                    seen.add(k)
                    keys.append(k)
        cut = len(keys) > MAX_COLS or len(value) > MAX_ROWS
        keys = keys[:MAX_COLS]
        rows = [[_cell(x[k]) if k in x else "" for k in keys] for x in value[:MAX_ROWS]]
        return [esc(k) for k in keys], rows, cut
    if all(isinstance(x, list) for x in value):
        cut = len(value) - 1 > MAX_ROWS
        head = [_cell(x) for x in value[0]]
        rows = [[_cell(x) for x in r] for r in value[1:MAX_ROWS + 1]]
        return head, rows, cut
    return None


def _table(node, ctx):
    data = _data_of(node, ctx)
    got = _grid(data) if data is not None else None
    if got is None:
        return _bad(node, ctx)
    head, rows, cut = got
    text, wide = _table_md(head, rows)
    if cut or wide:
        _note(ctx, "truncated", node.get("line", 0))
    return text


def _chart(node, ctx):
    props = node.get("props") or {}
    title = _prop_text(node, "title")
    got = None
    if "x" in props and "series" in props:
        x, series = props["x"], props["series"]
        if isinstance(x, list) and isinstance(series, list) and series and all(_is_obj(sr) for sr in series):
            names = [_cell(sr.get("name", "")) for sr in series]
            cut = len(x) > MAX_ROWS or len(series) + 1 > MAX_COLS
            rows = []
            for i in range(min(len(x), MAX_ROWS)):
                row = [_cell(x[i])]
                for sr in series:
                    vals = sr.get("values")
                    row.append(_cell(vals[i]) if isinstance(vals, list) and i < len(vals) else "")
                rows.append(row)
            got = ([""] + names, rows, cut)
    else:
        data = _data_of(node, ctx)
        got = _grid(data) if data is not None else None
    if got is None:
        return _bad(node, ctx)
    head, rows, cut = got
    text, wide = _table_md(head, rows)
    if cut or wide:
        _note(ctx, "truncated", node.get("line", 0))
    return ("**" + esc(title) + "**\n\n" + text) if title != "" else text


def _list_items(node):
    """(indent, text) of the bullet lines in the md children."""
    out = []
    for c in node.get("children", []):
        if c.get("type") != "md":
            continue
        for line in c.get("text", "").split("\n"):
            ind = 0
            for ch in line:
                if ch == " ":
                    ind += 1
                elif ch == "\t":
                    ind += 4
                else:
                    break
            body = _strip(line)
            if len(body) >= 2 and body[0] in "-*+" and body[1] in " \t":
                out.append((ind, _strip(body[2:])))
    return out


# <Kanban> and <Timeline> are drawn by the wiki's own boards (askdb/schedule.py, the ```kanban and ```timeline fences):
# the components are lowered to those fences, so that a board in an MDX note is the board of a Markdown note.
BOARD_SECTIONS, BOARD_ITEMS = 20, 500


def _board_title(v, fallback):
    from . import schedule
    text = schedule.escape(_text_of(v))
    return text if text != "" else fallback


def _board_name(v, fallback):
    from . import schedule
    text = schedule.one_line(_text_of(v))
    return text if text != "" else fallback


def _one_line(text):
    from . import schedule
    return schedule.one_line(text)


def _board_fence(lang, lines):
    return _fence_text(lang, "\n".join(lines))


def _kanban(node, ctx):
    data = _data_of(node, ctx)
    cols = None
    if data is not None:
        value = data[1] if data[0] == "val" else None
        if isinstance(value, list) and value and all(_is_obj(x) for x in value):
            cols = []
            for x in value:
                items = x.get("items", [])
                cols.append((x.get("title", ""), list(items) if isinstance(items, list) else []))
    elif "data" not in (node.get("props") or {}):
        cols = []
        for ind, text in _list_items(node):
            if ind < 2 or not cols:
                if ind < 2:
                    cols.append((text, []))
            else:
                cols[-1][1].append(text)
        if not cols:
            cols = None
    if cols is None:
        return _bad(node, ctx)
    cut = len(cols) > BOARD_SECTIONS
    cols = cols[:BOARD_SECTIONS]
    lines, count = [], 0
    for title, items in cols:
        lines.append("## " + _board_name(title, "열"))
        for item in items:
            if count >= BOARD_ITEMS:
                cut = True
                break
            lines.append("- " + _board_title(item, "(제목 없음)"))
            count += 1
    if cut:
        _note(ctx, "truncated", node.get("line", 0))
    return _board_fence("kanban", lines)


def _board_date(date):
    """The trailing date token of a timeline item (`YYYY-MM-DD`, or `a~b`), or None."""
    from . import schedule
    text = _text_of(date)
    parts = text.split("~")
    if len(parts) <= 2 and all(len(p) == 10 and schedule.valid_date(p) for p in parts):
        return text
    return None


def _timeline(node, ctx):
    data = _data_of(node, ctx)
    rows = None
    if data is not None:
        kind, value, cut = data
        if kind == "csv":
            rows = [[c for c in r[:3]] for r in value[1:]] if value else None
        elif isinstance(value, list) and value:
            if all(_is_obj(x) for x in value):
                rows = [[x.get("date", ""), x.get("title", ""), x.get("text", "")] for x in value]
            elif all(isinstance(x, list) for x in value):
                rows = [list(r[:3]) for r in value]
    elif "data" not in (node.get("props") or {}):
        items = _list_items(node)
        if items:
            rows = []
            for _, text in items:
                i = text.find(": ")
                rows.append([text[:i], text[i + 2:], ""] if i >= 0 else ["", text, ""])
    if rows is None:
        return _bad(node, ctx)
    cut = len(rows) > BOARD_ITEMS
    lines = []
    for row in rows[:BOARD_ITEMS]:
        row = (row + ["", "", ""])[:3]
        date, title, text = (_text_of(c) for c in row)
        when = _board_date(date)
        if when is None and date != "":   # a date the board cannot read stays in the title
            title = date + " " + title if title != "" else date
        line = "- " + _board_title(title, "(제목 없음)") + (" " + when if when else "")
        lines.append(line)
        about = _one_line(text)
        if about:
            lines.append("  메모: " + about)
    if cut:
        _note(ctx, "truncated", node.get("line", 0))
    return _board_fence("timeline", lines)


def _diagram(node, ctx, mermaid):
    for c in node.get("children", []):
        if c.get("type") == "fence":
            lang = c.get("lang")
            return _fence_text("mermaid" if mermaid else (lang if lang in ("mermaid", "diagram") else "diagram"),
                               c.get("text", ""))
    props = node.get("props") or {}
    if "code" in props and isinstance(props["code"], str):
        text = props["code"]
    else:
        text = _strip("\n".join(c.get("text", "") for c in node.get("children", []) if c.get("type") == "md"))
    return _fence_text("mermaid" if mermaid else "diagram", text)


def _image(node, ctx):
    props = node.get("props") or {}
    alt = esc(_prop_text(node, "alt"))
    src = props.get("src")
    if not isinstance(src, str) or not _dest_ok(src):
        if isinstance(src, str):
            _note(ctx, "unsafe_prop", node.get("line", 0), "src")
        return "[그림: " + alt + "]"
    width = ""
    if "width" in props:
        w = props["width"]
        w = w["$n"] if _is_n(w) else w
        if isinstance(w, str) and w != "" and all(_digit(c) for c in w) and len(w) <= 5 and 40 <= int(w) <= 12_000:
            width = "|" + str(int(w))
    return "![" + alt + width + "](" + src + ")"


def _card(node, ctx):
    props = node.get("props") or {}
    title = _prop_text(node, "title")
    href = props.get("href")
    link = isinstance(href, str) and _dest_ok(href)
    if isinstance(href, str) and not link:
        _note(ctx, "unsafe_prop", node.get("line", 0), "href")
    if title != "":
        head = "**[" + esc(title) + "](" + href + ")**" if link else "**" + esc(title) + "**"
    elif link:
        head = "**[" + esc(href) + "](" + href + ")**"
    else:
        head = ""
    kids = _kids(node, ctx)
    return head + ("\n\n" if head != "" and kids != "" else "") + kids


def _tab(node, ctx, n):
    label = _prop_text(node, "label")
    return "**" + esc(label if label != "" else "탭 " + str(n)) + "**" + _after(_kids(node, ctx))


def _after(kids):
    return "\n\n" + kids if kids != "" else ""


def _step(node, ctx, n):
    title = _prop_text(node, "title")
    head = str(n) + ". **" + esc(title if title != "" else "단계 " + str(n)) + "**"
    kids = _kids(node, ctx)
    return head + ("\n\n" + _indent(kids, 3) if kids != "" else "")


def _lower_element(node, ctx):
    name = node.get("name", "")
    _own_notes(node, ctx)
    kids_node = node
    if name == "Callout":
        props = node.get("props") or {}
        kind = _CALLOUT.get(_lower(_strip(_prop_text(node, "type"))), "note")
        title = _prop_text(node, "title")
        head = "> [!" + kind + "]" + (" " + esc(title) if title != "" else "")
        kids = _kids(kids_node, ctx)
        if kids == "":
            return head
        body = "\n".join(("> " + line) if line != "" else ">" for line in kids.split("\n"))
        return head + "\n" + body
    if name == "Tabs":
        parts = []
        n = 0
        for c in node.get("children", []):
            if c.get("type") == "element" and c.get("name") == "Tab":
                n += 1
                _own_notes(c, ctx)
                parts.append(_tab(c, ctx, n))
            else:
                parts.extend(_lower_children([c], ctx))
        return _join([p for p in parts if p != ""])
    if name == "Tab":
        return _tab(node, ctx, 1)
    if name == "Details" or name == "Accordion" or name == "details":
        summary = _strip(_prop_text(node, "summary"))
        if summary == "":
            summary = _strip(_prop_text(node, "title"))
        skip = None
        if summary != "":
            head = "**" + esc(summary) + "**"
        else:
            for c in node.get("children", []):
                if c.get("type") == "element" and c.get("name") == "summary":
                    skip = c
                    break
            if skip is not None:
                _own_notes(skip, ctx)
                text = _flat(skip, ctx)
                head = "**" + (esc(text) if text != "" else "자세히") + "**"
            else:
                head = "**자세히**"
        return head + _after(_kids(node, ctx, skip))
    if name == "Steps":
        if not any(c.get("type") == "element" and c.get("name") == "Step" for c in node.get("children", [])):
            return _kids(node, ctx)
        parts = []
        n = 0
        for c in node.get("children", []):
            if c.get("type") == "element" and c.get("name") == "Step":
                n += 1
                _own_notes(c, ctx)
                parts.append(_step(c, ctx, n))
            else:
                parts.extend(_lower_children([c], ctx))
        return _join([p for p in parts if p != ""])
    if name == "Step":
        return _step(node, ctx, 1)
    if name == "Card":
        return _card(node, ctx)
    if name == "Badge":
        text = _flat(node, ctx).replace("`", "'")
        return _code_span(text)
    if name == "Table":
        return _table(node, ctx)
    if name == "Chart":
        return _chart(node, ctx)
    if name == "Kanban":
        return _kanban(node, ctx)
    if name == "Timeline":
        return _timeline(node, ctx)
    if name == "Diagram" or name == "Mermaid":
        return _diagram(node, ctx, name == "Mermaid")
    if name == "Image":
        return _image(node, ctx)
    if name in ("CardGrid", "div", "span", "sub", "sup", "small", "summary"):
        return _kids(node, ctx)
    if name == "strong" or name == "em" or name == "mark":
        text = _flat(node, ctx)
        if text == "":
            return ""
        mark = {"strong": "**", "em": "*", "mark": "=="}[name]
        return mark + text + mark
    if name == "kbd" or name == "code":
        return _code_span(_flat(node, ctx))
    if name == "br":
        return ctx.br
    # an unknown component: shown, never drawn
    _note(ctx, "unknown_component", node.get("line", 0), name)
    if ctx.inline:
        kids = _kids(node, ctx) if node.get("children") else ""
        if kids == "":
            return _code_span("<" + name + "/>")
        return _code_span("<" + name + ">") + " " + kids + " " + _code_span("</" + name + ">")
    # the notes of what is inside are not listed: it is shown as source
    return "**지원하지 않는 컴포넌트: <" + name + ">**\n\n" + _fence_text("mdx", node.get("src", ""))


# ---- public API -------------------------------------------------------------------------------------------------

def _error(code, line, source):
    return {"type": "root", "children": [], "consts": {}, "source": source,
            "error": {"code": code, "line": line, "message": "MDX로 읽지 못했습니다 (" + str(line) + "번째 줄): "
                      + ERROR_WORDS.get(code, code)}}


def parse(text):
    """The tree of a note (plain JSON-able dicts). On error `error` is set, `children` is [] and `source` is kept."""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = _split_front(s)
    if len(s) > MAX_BODY:
        return _error("too_large", 1, s)
    parser = _Parser(s)
    try:
        children = parser.parse()
    except _Fail as fail:
        return _error(fail.code, fail.line, s)
    return {"type": "root", "children": children, "consts": parser.consts, "error": None}


def lower(tree):
    """{"markdown": str, "notes": [...]} of a tree from `parse`."""
    err = tree.get("error")
    if err:
        return {"markdown": tree.get("source", ""),
                "notes": [{"code": "parse_error", "line": err.get("line", 1), "detail": err.get("code", "")}]}
    ctx = _Ctx(tree.get("consts") or {}, [])
    out = _join(_lower_children(tree.get("children", []), ctx))
    return {"markdown": out + "\n" if out != "" else "", "notes": ctx.notes}


def to_md(text):
    return lower(parse(text))


def mask(text):
    """The source with tags, attribute syntax, comments, ESM lines and expression braces blanked."""
    text = str(text or "")
    toks, blanks, keeps = _Parser(text).lex()
    out = list(text)
    for a, b in blanks:
        for i in range(a, b):
            if out[i] != "\n" and out[i] != "\r":
                out[i] = " "
    for a, b in keeps:
        for i in range(a, b):
            out[i] = text[i]
    return "".join(out)


def tokens(text):
    """[[from, to, kind]] sorted: tag attr string expr comment esm fence (indices of this language's strings)."""
    text = str(text or "")
    toks, _, _ = _Parser(text).lex()
    return toks


def escape_for_mdx(markdown):
    """(text, count): a backslash before each `<` and `{` (and the `}` that closes it) that would read as JSX."""
    text = str(markdown or "")
    marks = _Parser(text).escapes()
    if not marks:
        return text, 0
    out, last = [], 0
    for p in marks:
        out.append(text[last:p])
        out.append("\\")
        last = p
    out.append(text[last:])
    return "".join(out), len(marks)
