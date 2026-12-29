"""The Markdown subset of answers: fences, blocks, inline runs, escaped HTML, plain text.

`fences` is the one server-side implementation of the fence rule; the browser's parser follows the
same rule, so the n-th `html` fence is the same block on both sides. The input is written by a model
from untrusted data: every scanner here is linear, and nothing is ever passed through as HTML.
"""
from __future__ import annotations

import html
import re
import unicodedata
from bisect import bisect_left, bisect_right

from . import codecolor, keywords

# ASCII \w: the same languages as the JavaScript rule.
_FENCE = re.compile(r"( {0,3})(`{3,}|~{3,})[ \t]*([\w+#.-]*)", re.ASCII)
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_ITEM = re.compile(r"([ \t]*)([-*+]|[0-9]{1,9}\.)[ \t]+(.*)$")
_QUOTE = re.compile(r" {0,3}> ?")
_ALIGN = re.compile(r":?-+:?")
_SPECIAL = re.compile(r"[\\`\[\]!<*_~]|\{\{|\}\}|(?<![A-Za-z0-9])https?://")
_ANGLE = re.compile(r"<((?:https?://|mailto:)[^\s<>]*)>", re.IGNORECASE)
_BARE = re.compile(r"https?://[^\s<>\"'`\[\]]+")
_TICKS = re.compile(r"`+")
_URL_STOP = re.compile(r"[\s()]")
_CJK = re.compile("[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff]")
_SCHEMES = ("http://", "https://", "mailto:")
# Only for `inline(images=True)`: a destination with a title or spaces around it, as the browser's parser reads one.
_TITLED = re.compile(r"""\([ \t\n]{0,20}(<[^<>\n]{0,1000}>|[^()<>\s]{1,1000})(?:[ \t\n]{1,20}(?:"[^"\n]{0,500}"|'[^'\n]{0,500}'))?[ \t\n]{0,20}\)""")
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_STYLE = {"**": "bold", "__": "bold", "*": "italic", "_": "italic", "~~": "strike"}
MAX_COLUMNS = 64   # a wider "table" stays text: padding short rows would otherwise be quadratic
MAX_QUOTE = 6
_BLANKS = " \t\r\f\v\n"
MAX_LEVEL = 4


# ---- fences ----------------------------------------------------------------------------------

def _lines(text: str) -> list[str]:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _closes(line: str, mark: str) -> bool:
    body = line.lstrip(" ")
    if len(line) - len(body) > 3:
        return False
    body = body.rstrip(" \t")
    return len(body) >= len(mark) and body == mark[0] * len(body)


def _fence_at(lines: list[str], i: int) -> tuple[str, str, int] | None:
    """(language, body, index of the line after the fence) when a fence opens on line i."""
    opening = _FENCE.match(lines[i])
    if not opening:
        return None
    indent, mark, lang = len(opening[1]), opening[2], opening[3].lower()
    body, j = [], i + 1
    while j < len(lines) and not _closes(lines[j], mark):
        line = lines[j]
        if indent:  # the content loses as much indentation as the opening line had
            line = line[min(indent, len(line) - len(line.lstrip(" "))):]
        body.append(line)
        j += 1
    if j == len(lines) and body and body[-1] == "":  # unclosed: the final newline is not content
        body.pop()
    return lang, "\n".join(body), min(j + 1, len(lines))


def fences(text: str) -> list[tuple[str, str, int]]:
    """Top-level fences in document order: (language in lower case, body, 0-based opening line)."""
    lines, found, i = _lines(text), [], 0
    while i < len(lines):
        fence = _fence_at(lines, i)
        if fence:
            found.append((fence[0], fence[1], i))
            i = fence[2]
        else:
            i += 1
    return found


_CODE_SPAN = re.compile(r"(`+)[^\n]*?(?<!`)\1(?!`)")


def unmarked(text: str) -> str:
    """The Markdown source with every keyword marker `{{k:…}}` taken out (its words stay) outside
    code fences and code spans, which stay byte for byte: copies, exports and the search index."""
    value = str(text or "")
    if "{{" not in value:
        return value
    lines, out, i = _lines(value), [], 0
    prose: list[str] = []

    def flush():
        if prose:
            chunk = "\n".join(prose)
            pieces, last = [], 0
            for span in _CODE_SPAN.finditer(chunk):
                pieces += [keywords.strip(chunk[last:span.start()]), span[0]]
                last = span.end()
            out.append("".join(pieces) + keywords.strip(chunk[last:]))
            prose.clear()

    while i < len(lines):
        fence = _fence_at(lines, i)
        if fence:
            flush()
            out.append("\n".join(lines[i:fence[2]]))
            i = fence[2]
        else:
            prose.append(lines[i])
            i += 1
    flush()
    return "\n".join(out)


# ---- blocks ----------------------------------------------------------------------------------

def _is_rule(line: str) -> bool:
    if len(line) - len(line.lstrip(" ")) > 3:
        return False
    bare = line.replace(" ", "").replace("\t", "")
    return len(bare) >= 3 and bare[0] in "-*_" and bare == bare[0] * len(bare)


def _cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    cells, part, i = [], [], 0
    while True:
        bar = line.find("|", i)
        if bar < 0:
            part.append(line[i:])
            break
        if bar and line[bar - 1] == "\\":
            part.append(line[i:bar - 1] + "|")
        else:
            part.append(line[i:bar])
            cells.append("".join(part).strip())
            part = []
        i = bar + 1
    last = "".join(part).strip()
    if last or not cells:
        cells.append(last)
    return cells


def _table_at(lines: list[str], i: int) -> tuple[list[str], list[str | None]] | None:
    if i + 1 >= len(lines) or "|" not in lines[i]:
        return None
    under = lines[i + 1].strip()
    if not under or under.strip("|:- \t") or "-" not in under:
        return None
    marks = _cells(under)
    if len(marks) > MAX_COLUMNS or not all(_ALIGN.fullmatch(m) for m in marks):
        return None
    head = _cells(lines[i])
    if len(head) != len(marks):
        return None
    align = ["center" if m[0] == m[-1] == ":" else "right" if m[-1] == ":" else
             "left" if m[0] == ":" else None for m in marks]
    return head, align


def _item_at(line: str) -> re.Match | None:
    """A line that can open a list: an item indented at most three spaces."""
    item = _ITEM.match(line)
    return item if item and len(item[1].expandtabs(4)) <= 3 else None


def _starts_block(lines: list[str], i: int) -> bool:
    """Whether line i ends the paragraph before it."""
    line = lines[i]
    item = _item_at(line)
    if item and (not item[2][0].isdigit() or item[2] == "1."):  # "2026. 12월" stays in its sentence
        return True
    return bool(_FENCE.match(line) or _HEADING.match(line) or _QUOTE.match(line) or _is_rule(line)
                or _table_at(lines, i))


def _list_at(lines: list[str], i: int) -> tuple[dict, int]:
    items, parts, indents = [], [], []
    ordered, first = None, None
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and _ITEM.match(lines[j]) and not _is_rule(lines[j]):
                i = j
                continue
            break
        item = None if _is_rule(line) else _ITEM.match(line)
        if item:
            indent = len(item[1].expandtabs(4))
            if not indents:
                indents.append(indent)
            elif indent >= indents[-1] + 2 and len(indents) < MAX_LEVEL:
                indents.append(indent)
            else:
                while len(indents) > 1 and indent < indents[-1]:
                    indents.pop()
            level, numbered = len(indents) - 1, item[2][0].isdigit()
            if level == 0:
                if ordered is None:
                    ordered = numbered
                elif ordered != numbered:
                    break
            if numbered and not items and int(item[2][:-1]) != 1:
                first = int(item[2][:-1])
            body, checked = item[3], None
            if body[:3] in ("[ ]", "[x]", "[X]") and body[3:4] in ("", " ", "\t"):
                body, checked = body[4:], body[1] != " "
            items.append({"level": level, "ordered": numbered, "checked": checked})
            parts.append([body])
        elif not line[:2].strip(" \t") and len(line) > 2 and not _FENCE.match(line) and items:
            parts[-1].append(line.strip())  # a continuation line of the last item
        else:
            break
        i += 1
    for item, part in zip(items, parts):
        item["text"] = "\n".join(part).strip()
    block = {"type": "list", "ordered": bool(ordered), "items": items}
    if ordered and first is not None:
        block["start"] = first
    return block, i


def _parse(lines: list[str], depth: int) -> list[dict]:
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = _fence_at(lines, i)
        if fence:
            out.append({"type": "code", "lang": fence[0], "text": fence[1], "start": i})
            i = fence[2]
            continue
        heading = _HEADING.match(line)
        if heading:
            title = (heading[2] or "").strip()
            closed = title.rstrip("#")
            if closed != title and (not closed or closed[-1] in " \t"):
                title = closed.rstrip()
            out.append({"type": "heading", "level": min(len(heading[1]), 4), "text": title})
            i += 1
            continue
        if _is_rule(line):
            out.append({"type": "rule"})
            i += 1
            continue
        if _QUOTE.match(line) and depth < MAX_QUOTE:
            inner = []
            while i < len(lines) and (quote := _QUOTE.match(lines[i])):
                inner.append(lines[i][quote.end():])
                i += 1
            out.append({"type": "quote", "blocks": _parse(inner, depth + 1)})
            continue
        if _item_at(line):
            block, i = _list_at(lines, i)
            out.append(block)
            continue
        table = _table_at(lines, i)
        if table:
            head, align = table
            rows, i = [], i + 2
            while i < len(lines) and "|" in lines[i] and not _FENCE.match(lines[i]):
                cells = _cells(lines[i])[:len(head)]
                rows.append(cells + [""] * (len(head) - len(cells)))
                i += 1
            out.append({"type": "table", "align": align, "head": head, "rows": rows})
            continue
        part = [line.strip(_BLANKS)]  # a leading U+3000 is the paragraph's indent: kept
        i += 1
        while i < len(lines) and lines[i].strip() and not _starts_block(lines, i):
            part.append(lines[i].strip(_BLANKS))
            i += 1
        out.append({"type": "paragraph", "text": "\n".join(part)})
    return out


def blocks(text: str) -> list[dict]:
    """Block dicts, by `type`: heading(level 1-4, text) · paragraph(text) · list(ordered, items of
    {text, level 0-3, ordered, checked: None|bool}) · table(align, head, rows) ·
    code(lang, text, start) · quote(blocks) · rule. Inline Markdown stays in the texts."""
    return _parse(_lines(text), 0)


# ---- inline ----------------------------------------------------------------------------------

def _url_at(text: str, start: int, stops: list[int]) -> int | None:
    """Index of the ")" that ends a link target beginning at start."""
    depth, k = 0, bisect_left(stops, start)
    for position in stops[k:k + 32]:
        if position - start > 2048:
            return None
        char = text[position]
        if char == "(":
            depth += 1
        elif char != ")":
            return None
        elif depth:
            depth -= 1
        else:
            return position
    return None


def _trim_url(url: str) -> str:
    spare = url.count(")") - url.count("(")
    end = len(url)
    while end:
        char = url[end - 1]
        if char == ")" and spare > 0:
            spare -= 1
        elif char not in ".,;:!?*_~":
            break
        end -= 1
    return url[:end]


def _punctuation(char: str) -> bool:
    return unicodedata.category(char)[0] in "PS"


def _flanking(char: str, length: int, before: str, after: str) -> tuple[bool, bool]:
    """(can open, can close) for a run of * _ or ~, by the same rule as markdown.js."""
    if (char == "~" and length < 2) or (char == "*" and length == 1 and before == "(" and after == ")"):
        return False, False  # COUNT(*)
    left = not after.isspace() and (not _punctuation(after) or before.isspace() or _punctuation(before)
                                    or bool(_CJK.match(before)))
    right = not before.isspace() and (not _punctuation(before) or after.isspace() or _punctuation(after)
                                      or bool(_CJK.match(after)))
    if char == "_":  # not inside words
        return left and not before.isalnum(), right and not after.isalnum()
    return left, right


def _tokens(text: str, images: bool = False) -> list[tuple]:
    """("text", s) · ("code", s) · ("link", label, url) · ("kw", kind, s) · ["delim", mark, can_open, can_close, role].
    With `images`: also ("image", alt, url) and ("local", label, url, as typed)."""
    out: list = []
    brackets: list[tuple[int, int, bool]] = []  # (token index, text position, image)
    ticks: dict[int, list[int]] = {}
    for run in _TICKS.finditer(text):
        ticks.setdefault(len(run[0]), []).append(run.start())
    stops: list[int] | None = None
    made = orphans = 0  # model marks made; stray "}}" still to drop after a nested "{{"
    i, size = 0, len(text)
    while i < size:
        found = _SPECIAL.search(text, i)
        if not found:
            out.append(("text", text[i:]))
            break
        if found.start() > i:
            out.append(("text", text[i:found.start()]))
        i = found.start()
        char = text[i]
        if char == "\\":
            if i + 1 < size and text[i + 1] in _PUNCT:
                out.append(("text", text[i + 1]))
                i += 2
            else:
                out.append(("text", char))
                i += 1
            continue
        if char == "{":  # a model mark `{{k:…}}` (keywords.mark_at), as markdown.js parseInline reads one
            mark = keywords.mark_at(text, i)
            if not mark:
                out.append(("text", char))
                i += 1
                continue
            if mark.get("nested"):
                orphans += 1
            if mark["kind"] and made < keywords.MAX_MARKS:
                made += 1
                out.append(("kw", mark["kind"], mark["text"]))
            elif mark["text"]:
                out.append(("text", mark["text"]))
            i = mark["end"]
            continue
        if char == "}":  # "}}": dropped once for each nested "{{" before it, else as typed
            if orphans:
                orphans -= 1
                i += 2
            else:
                out.append(("text", char))
                i += 1
            continue
        if char == "h":
            raw = _BARE.match(text, i)
            url = _trim_url(raw[0]) if raw else ""
            if url.lower() not in ("", "http://", "https://"):
                out.append(("link", url, url))
                i += len(url)
            else:
                out.append(("text", found[0]))
                i = found.end()
            continue
        if char == "`":
            j = i + 1
            while j < size and text[j] == "`":
                j += 1
            starts = ticks.get(j - i, [])
            k = bisect_right(starts, i)
            if k < len(starts):
                code = text[j:starts[k]].replace("\n", " ")
                if code[:1] == code[-1:] == " " and code.strip():
                    code = code[1:-1]
                out.append(("code", code))
                i = starts[k] + (j - i)
            else:
                out.append(("text", text[i:j]))
                i = j
            continue
        if char == "!" and text[i + 1:i + 2] == "[":
            brackets.append((len(out), i + 1, True))
            out.append(("text", "!["))
            i += 2
            continue
        if char == "[":
            brackets.append((len(out), i, False))
            out.append(("text", char))
            i += 1
            continue
        if char == "]":
            if brackets:
                index, position, image = brackets.pop()
                if text[i + 1:i + 2] == "(":
                    if stops is None:
                        stops = [m.start() for m in _URL_STOP.finditer(text)]
                    end = _url_at(text, i + 2, stops)
                    url = None if end is None else text[i + 2:end]
                    if images:
                        if url is None and (titled := _TITLED.match(text, i + 1)):
                            url, end = titled[1], titled.end() - 1
                        if url is not None:
                            url = _ESCAPED.sub(r"\1", url[1:-1] if url[:1] + url[-1:] == "<>" else url)
                    if end is not None:
                        label = text[position + 1:i]
                        if image and images:
                            del out[index:]
                            out.append(("image", label, url))
                            i = end + 1
                            continue
                        if image:
                            del out[index:]
                            out.append(("text", f"[이미지: {label}]"))
                            i = end + 1
                            continue
                        if url.lower().startswith(_SCHEMES):
                            del out[index:]
                            brackets.clear()  # links do not nest
                            out.append(("link", label, url))
                        elif images:
                            del out[index:]
                            brackets.clear()
                            out.append(("local", label, url, text[position:end + 1]))
                        else:  # shown exactly as typed, with nothing in it turned into a link
                            del out[index:]
                            out.append(("text", text[position:end + 1]))
                        i = end + 1
                        continue
            out.append(("text", char))
            i += 1
            continue
        if char == "<":
            angle = _ANGLE.match(text, i)
            if angle:
                out.append(("link", angle[1], angle[1]))
                i = angle.end()
            else:
                out.append(("text", char))
                i += 1
            continue
        if char == "!":
            out.append(("text", char))
            i += 1
            continue
        j = i + 1  # a run of * _ or ~
        while j < size and text[j] == char:
            j += 1
        n = j - i
        before = text[i - 1] if i else " "
        after = text[j] if j < size else " "
        can_open, can_close = _flanking(char, n, before, after)
        if char == "~":
            marks = ["~~"] if n == 2 else []
        else:
            marks = {1: [char], 2: [char * 2], 3: [char * 2, char]}.get(n, [])
            if n == 3 and can_close and not can_open:
                marks.reverse()
        if marks:
            out.extend(["delim", mark, can_open, can_close, None] for mark in marks)
        else:
            out.append(("text", text[i:j]))
        i = j
    return out


def _pair(tokens: list) -> None:
    stack: list[int] = []
    waiting = dict.fromkeys(_STYLE, 0)
    for index, token in enumerate(tokens):
        if token[0] != "delim":
            continue
        _, mark, can_open, can_close, _role = token
        if can_close and waiting[mark]:
            while True:
                other = stack.pop()
                waiting[tokens[other][1]] -= 1
                if tokens[other][1] == mark:
                    break
            if other != index - 1:  # nothing in between stays as typed
                tokens[other][4], token[4] = "open", "close"
        elif can_open:
            stack.append(index)
            waiting[mark] += 1


def inline(text: str, images: bool = False) -> list[dict]:
    """Runs of {text, bold, italic, code, strike, href: str|None}; adjacent equal styles are merged.

    A model mark `{{k:…}}` is a run of its own with "kw": its kind letter (k n w d t); other runs
    have no "kw" key. Marks are never in code spans or links (a link's label loses its markers), at
    most `keywords.MAX_MARKS` a call; a broken or unknown marker loses its markers and keeps its words.

    With `images`, a picture is a run of its own with "image": {src, alt} and an empty text, and a
    link that is no web or mail address is a run with "local": {url, raw} (its text is the label)."""
    tokens = _tokens(str(text or ""), images)
    _pair(tokens)
    runs: list[dict] = []
    parts: list[list[str]] = []
    depth = {"bold": 0, "italic": 0, "strike": 0}

    def add(piece: str, code: bool = False, href: str | None = None) -> None:
        if not piece:
            return
        style = {"bold": depth["bold"] > 0, "italic": depth["italic"] > 0, "code": code,
                 "strike": depth["strike"] > 0, "href": href}
        if runs and len(runs[-1]) == len(style) and all(runs[-1][k] == v for k, v in style.items()):
            parts[-1].append(piece)
        else:
            runs.append(style)
            parts.append([piece])

    def add_own(piece: str, href: str | None, **extra) -> None:
        runs.append({"bold": depth["bold"] > 0, "italic": depth["italic"] > 0, "code": False,
                     "strike": depth["strike"] > 0, "href": href, **extra})
        parts.append([piece])

    def add_label(label: str, href: str | None, **extra) -> None:
        """A link's label that holds a picture: its runs, each under the link. Links do not nest,
        so the label has no link with a label of its own and this goes one level deep."""
        for run in inline(label, True):
            own = {key: run[key] for key in ("image", "local") if key in run}
            add_own(run["text"], run["href"] or href, **own, **extra)
            runs[-1].update({key: run[key] or runs[-1][key] for key in ("bold", "italic", "code", "strike")})

    for token in tokens:
        if token[0] == "text":
            add(token[1])
        elif token[0] == "image":
            add_own("", None, image={"src": token[2], "alt": plain(token[1])})
        elif token[0] == "local":
            _, label, url, raw = token
            local = {"url": url, "raw": raw}
            if "![" in label:
                add_label(label, None, local=local)
            else:
                add_own(plain(label), None, local=local)
        elif token[0] == "code":
            add(token[1], code=True)
        elif token[0] == "kw":
            add_own(token[2], None, kw=token[1])
        elif token[0] == "link":
            _, label, url = token
            if images and label != url and "![" in label:
                add_label(label, url)
            else:
                add(label if label == url else plain(label) or url, href=url)
        elif token[4] == "open":
            depth[_STYLE[token[1]]] += 1
        elif token[4] == "close":
            depth[_STYLE[token[1]]] -= 1
        else:
            add(token[1])
    return [{"text": "".join(part), **run} for run, part in zip(runs, parts)]


def plain(text: str) -> str:
    """Inline markers removed; links are their text, images "[이미지: alt]". Newlines stay."""
    return "".join(run["text"] for run in inline(text))


# ---- HTML ------------------------------------------------------------------------------------

# Where a run of inline text stands decides which keyword marks it may carry (markdown.js zones):
#   "prose"  model marks and auto marks (paragraphs, list items)
#   "model"  model marks only (quotes, table body cells)
#   "plain"  none: the markers go and the words stay (headings, table header cells; links always)
PROSE, MODEL, PLAIN = "prose", "model", "plain"
_UNBROKEN = re.compile(r"\S{300}")  # no auto marks in words like this: data or a URL, never prose


def auto_plan(runs: list[dict], names=frozenset(), prefs: dict | None = None) -> dict[int, list[dict]]:
    """The auto marks of one block, chosen together so the caps hold for the whole block:
    {run index: [{start, end, kind}, ...]}. Only plain words get one: never code, a link, a model
    mark or a picture."""
    found = []
    for index, run in enumerate(runs):
        if run.get("code") or run.get("href") or run.get("kw") or run.get("color") or "image" in run or "local" in run:
            continue
        if _UNBROKEN.search(run["text"]):  # keywords' guard pattern is quadratic on one long unbroken word
            continue
        for one in keywords.candidates(run["text"], names, prose=True):
            found.append({**one, "index": index, "term": run["text"][one["start"]:one["end"]]})
    if not found:
        return {}
    plan: dict[int, list[dict]] = {}
    words = keywords.word_count("".join(run["text"] for run in runs))
    for one in keywords.choose_prose(found, words, any(run.get("kw") for run in runs), prefs):
        plan.setdefault(one["index"], []).append(one)
    return plan


def painted(text: str, ranges: list[dict] | None, escape=None) -> str:
    """`text` escaped, with each range of `ranges` drawn as <span class="kw kw-X">."""
    escape = escape or html.escape
    if not ranges:
        return escape(text)
    out, last = [], 0
    for one in ranges:
        out.append(escape(text[last:one["start"]]))
        out.append(f'<span class="kw kw-{one["kind"]}">{escape(text[one["start"]:one["end"]])}</span>')
        last = one["end"]
    out.append(escape(text[last:]))
    return "".join(out)


def kw_span(run: dict, zone: str, prefs: dict | None = None, escape=None) -> str | None:
    """The span of a model mark run where its zone and the setting draw one, else None."""
    kind = run.get("kw")
    if not kind or zone == PLAIN or keywords.normalize(prefs)["mode"] == "off" or not keywords.kind_on(kind, prefs):
        return None
    return f'<span class="kw kw-{kind}">{(escape or html.escape)(run["text"])}</span>'


def _escape_br(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


class _Marks:
    """What `to_html` draws: the zone rules and, when `auto`, the auto marks of prose blocks."""

    def __init__(self, names=frozenset(), auto: bool = True, prefs: dict | None = None):
        self.names, self.prefs = keywords.known_names(names) if names else frozenset(), prefs
        self.auto = auto and keywords.normalize(prefs)["mode"] == "auto"
        self.drawn = 0  # diagrams drawn so far: their numbers in the page

    def inline(self, text: str, zone: str = PLAIN) -> str:
        runs = inline(text)
        plan = auto_plan(runs, self.names, self.prefs) if zone == PROSE and self.auto else {}
        out = []
        for index, run in enumerate(runs):
            piece = kw_span(run, zone, self.prefs) or painted(run["text"], plan.get(index), _escape_br)
            if run["href"] and run["href"] != run["text"]:
                piece += f" ({html.escape(run['href'])})"
            for style, tag in (("code", "code"), ("strike", "del"), ("italic", "em"), ("bold", "strong")):
                if run[style]:
                    piece = f"<{tag}>{piece}</{tag}>"
            out.append(piece)
        return "".join(out)

    def items(self, items: list[dict], zone: str) -> str:
        out, open_tags = [], []
        for item in items:
            tag = "ol" if item["ordered"] else "ul"
            depth = item["level"] + 1
            while len(open_tags) > depth:
                out.append(f"</li></{open_tags.pop()}>")
            if len(open_tags) == depth:
                out.append("</li>")
                if open_tags[-1] != tag:
                    out.append(f"</{open_tags.pop()}>")
            while len(open_tags) < depth:
                open_tags.append(tag)
                out.append(f"<{tag}>")
            box = "" if item["checked"] is None else "☑ " if item["checked"] else "☐ "
            out.append(f"<li>{box}{self.inline(item['text'], zone)}")
        while open_tags:
            out.append(f"</li></{open_tags.pop()}>")
        return "".join(out)

    def blocks(self, found: list[dict], zone: str = PROSE, *, field_labels=False) -> str:
        from . import diagram_svg, schedule_svg  # they import diagram and schedule, which need nothing of this module

        out = []
        for block in found:
            kind = block["type"]
            if kind == "code" and block.get("lang") in diagram_svg.LANGS:
                self.drawn += 1
                out.append(diagram_svg.figure_html(block["lang"], block["text"], self.drawn)[0])
                continue
            if kind == "code" and block.get("lang") in schedule_svg.LANGS:  # no clock here: no 오늘 line
                out.append(schedule_svg.figure_html(block["lang"], block["text"], None)[0])
                continue
            if kind == "heading":
                out.append(f"<h{block['level']}>{self.inline(block['text'], PLAIN)}</h{block['level']}>")
            elif kind == "paragraph":
                out.append(f"<p>{self.inline(block['text'], zone)}</p>")
            elif kind == "list":
                out.append(self.items(block["items"], zone))
            elif kind == "code":
                out.append(f"<pre><code>{codecolor.render(block.get('lang', ''), block['text'])}</code></pre>")
            elif kind == "quote":
                out.append(f"<blockquote>{self.blocks(block['blocks'], MODEL)}</blockquote>")
            elif kind == "rule":
                out.append("<hr>")
            else:
                classes = [{"right": ' class="n"', "center": ' class="c"'}.get(a, "") for a in block["align"]]
                cell = PLAIN if zone == PLAIN else MODEL

                th_attrs = td_attrs = classes
                if field_labels:
                    # Compute once and bound the repeated label when showing tables as rows on phones.
                    th_attrs = [c + ' scope="col"' for c in classes]
                    td_attrs = [f'{c} data-field="{html.escape(plain(label)[:80])}"'
                                for label, c in zip(block["head"], classes)]

                def row(cells, tag, where):
                    attrs = th_attrs if tag == "th" else td_attrs
                    return "<tr>" + "".join(f"<{tag}{c}>{self.inline(v, where)}</{tag}>"
                                            for v, c in zip(cells, attrs)) + "</tr>"

                body = "".join(row(r, "td", cell) for r in block["rows"])
                out.append(f'<div class="scroll"><table><thead>{row(block["head"], "th", PLAIN)}</thead>'
                           f"<tbody>{body}</tbody></table></div>")
        return "\n".join(out)


def to_html(text: str, names=None, keywords: bool | dict = False) -> str:
    """Escaped HTML of `blocks(text)`. Links are "text (url)"; every fence, html and slides
    included, is shown as code.

    Keyword marks (the page needs `keywords.CSS`): model marks `{{k:…}}` are <span class="kw kw-X">
    in paragraphs, list items, quotes and table body cells, plain words in headings and table header
    cells; auto marks (numbers, dates, warning words, acronyms, quoted terms, the table and column
    `names`) only in paragraphs and list items, and only when the caller asks with `keywords=True`
    (the default False keeps the words as they were: model marks only); a dict is a 설정 › 화면 choice
    (keywords.normalize: mode "auto" adds auto marks, "off" draws no mark at all).

    A ```diagram or ```mermaid fence is drawn (`diagram_svg.figure_html`: the page needs
    `diagram_svg.page_css()`); every other fence, html and slides included, is shown as code."""
    prefs = keywords if isinstance(keywords, dict) else None
    return _Marks(names or (), keywords is True or prefs is not None, prefs).blocks(blocks(text))
