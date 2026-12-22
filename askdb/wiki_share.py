"""One wiki note as one HTML file that opens without askdb (design wiki share §1).

The file is what leaves this PC, so the builder refuses rather than guesses. The text is the saved
page with its secrets masked; of the front matter only the title and the date go; other pages are
never read; the only things embedded are the wiki's own pictures, and a picture that waits to be
erased is not one of them. Every word is escaped here, and the finished markup is read again
against a short list of tags and attributes before it is given out.

A secret of no known shape, and whatever a picture shows, cannot be found: the screen says so and
shows these very bytes first.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import os
import re
import struct
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote

from . import codecolor, diagram_svg, faithful, keywords, layout_qa, md, wiki, wiki_assets, wiki_limits, wiki_links
from .config import Project
from .ingest import redact

MAX_PICTURES, LARGE_FILE = 30_000_000, 10_000_000  # pictures put into one file as data; a file said to be large
# The whole file: a note may be as long as the safety ceiling, and its text grows when written as HTML.
MAX_FILE = 3 * wiki_limits.CEILING + MAX_PICTURES
MIN_WIDTH, MAX_WIDTH = 40, 12_000  # as the screen draws `![alt|300]` (wikiview.js)

CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
DOC_LINE = "첨부 HTML 문서는 공유 파일에 들어 있지 않습니다."
RETIRED_WORDS = "[가려서 뺀 그림]"
CALLOUTS = {"note": "노트", "info": "정보", "tip": "도움말", "warn": "주의", "caution": "경고"}

FRONT_UNREAD = ("문서 맨 앞의 문서 정보(---)를 읽을 수 없어 공유 파일을 만들지 않았습니다. "
                "맨 앞의 --- 블록을 고치거나 지운 뒤 다시 하세요.")
TOO_BIG_PAGE = "문서가 너무 커서 공유 파일을 만들 수 없습니다."
BAD_RETIRED = "지우기를 기다리는 그림 목록을 읽을 수 없어 공유 파일을 만들지 않았습니다 (local/wiki-retired.json)."
UNEXPECTED = "예상하지 못한 내용이 있어 공유 파일을 만들지 않았습니다."

# What the body of the file may hold, and nothing else.
TAGS = frozenset("h1 h2 h3 h4 h5 h6 p br strong em del code pre blockquote ul ol li hr table thead tbody tr th td "
                 "div span mark a img".split()) | diagram_svg.SVG_TAGS | diagram_svg.HTML_TAGS  # and a drawn diagram
ATTRIBUTES = {"a": {"href", "rel"}, "img": {"src", "alt", "width"}, "ol": {"start"}}  # and `class`, anywhere
CLASSES = frozenset({"meta", "foot", "scroll", "scroll wide", "any", "head", "left", "gone", "r", "c",
                     *(f"t-{c}" for c in "kscnftav"), "codenote",
                     *(f"callout {kind}" for kind in CALLOUTS),
                     *(f"kw kw-{kind}" for kind in keywords.KINDS)})
ADDRESS = re.compile(r"(?:https?://|mailto:)", re.IGNORECASE)
PICTURE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]*={0,2}")

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:|^[/\\]|\\|%|\?|#")  # wikiview.js SCHEME
_PATHLIKE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:|^[#~.]|[/\\]|\.[A-Za-z0-9]{1,8}(?:[?#].*)?$")
_SIZED = re.compile(r"(.*?)\\?\|(\d{1,5})", re.S)
_MARKED = re.compile(r"==(?=\S)([^=\n]{1,500}?)(?<=\S)==")
_CALLOUT = re.compile(r"\[!(note|info|tip|warn|caution)\][ \t]*(.*)", re.IGNORECASE)
_AUTO = re.compile(r"\s*<!--\s*askdb:auto\b.*-->\s*")
_FRONT = re.compile(r"\s*---[ \t]*\n(?:[A-Za-z_]+:|\{)")
_NUMBER = re.compile(r"[-+−]?[$₩€¥]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?: ?(?:%|%p|원|건|개|명|억|만|천))?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# The 근거 section as the wiki screen finds it (wikitext.js evidenceRange): the first line that is exactly
# "## 근거", up to the next `#` or `##` line. JavaScript's \s also takes U+FEFF.
_EVIDENCE = re.compile(r"##[\s\ufeff]+근거[\s\ufeff]*")
_SECTION = re.compile(r"#{1,2}[\s\ufeff]")
_FENCE = re.compile(r" {0,3}(?:```|~~~)")
_MEMO = re.compile(r"##[\s\ufeff]+메모[\s\ufeff]*")

STYLE = """
:root{color-scheme:light;--ink:#1c1e21;--soft:#5f6670;--line:#d9dde2;--bg:#fff;--sub:#f4f5f7;--link:#1457b8;--mark:#fff1a8}
@media screen and (prefers-color-scheme:dark){:root{color-scheme:dark;--ink:#e6e8eb;--soft:#a0a7b1;--line:#3a3f46;--bg:#16181b;--sub:#22252a;--link:#8ab4f8;--mark:#6b5d12}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{max-width:min(100%,1400px);margin:0 auto;padding:1.5rem clamp(12px,2vw,40px) 3rem;background:var(--bg);color:var(--ink);font:1rem/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;word-break:keep-all;overflow-wrap:anywhere}
h1,h2,h3,h4{line-height:1.35;margin:1.6em 0 .6em}
h1{font-size:1.6rem;margin-top:0}
h2{font-size:1.3rem}
h3{font-size:1.1rem}
h4{font-size:1rem}
p,ul,ol,pre,blockquote,.scroll,.callout{margin:0 0 1em}
li>ul,li>ol{margin:0}
a{color:var(--link)}
img{max-width:100%;height:auto;vertical-align:middle}
code{font:.9em/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,"D2Coding",monospace;background:var(--sub);border-radius:4px;padding:.1em .3em}
pre{background:var(--sub);border-radius:8px;padding:.8rem 1rem;overflow-x:auto}
pre code{background:none;padding:0;white-space:pre;word-break:normal;overflow-wrap:normal}
blockquote{border-left:3px solid var(--line);padding:0 0 0 1rem;color:var(--soft)}
blockquote>:last-child,.callout>:last-child{margin-bottom:0}
.callout{border:1px solid var(--line);border-left:4px solid var(--link);border-radius:8px;padding:.7rem 1rem;background:var(--sub)}
.callout.tip{border-left-color:#1a7f4b}
.callout.warn{border-left-color:#b7791f}
.callout.caution{border-left-color:#c0392b}
.head{font-weight:600;margin-bottom:.3em}
.scroll{overflow-x:auto}
table{border-collapse:collapse;min-width:100%}
th,td{border:1px solid var(--line);padding:.35rem .6rem;text-align:left;vertical-align:top;min-width:4.5em;overflow-wrap:break-word}
th{background:var(--sub);white-space:normal;word-break:keep-all}
.any{overflow-wrap:anywhere;min-width:12ch}
.wide::after{content:"옆으로 밀어 더 보기";display:block;position:sticky;left:0;font-size:.85rem;color:var(--soft)}
.r{text-align:right}
.c{text-align:center}
mark{background:var(--mark);color:inherit}
hr{border:0;border-top:1px solid var(--line);margin:1.5em 0}
.meta,.foot,.gone,.left{color:var(--soft);font-size:.9rem}
.meta{margin-top:-.4em}
.foot{border-top:1px solid var(--line);padding-top:.8rem;margin-top:2.5rem}
@media print{body{max-width:none;padding:0}.wide::after{display:none}.scroll,pre{overflow:visible}pre code{white-space:pre-wrap;overflow-wrap:anywhere}tr,img{break-inside:avoid}}
""" + codecolor.CSS + keywords.CSS + diagram_svg.page_css() + "\n"


class ShareError(wiki.WikiError):
    """A refusal to make the file."""

    def __init__(self, text: str, status: int = 409, code: str = "share_refused"):
        super().__init__(text)
        self.status, self.code = status, code


@dataclass
class Built:
    data: bytes
    name: str
    report: dict
    source_sha: str


def _size_words(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB"


def _too_big(pictures: list[tuple[int, str]]) -> ShareError:
    largest = ", ".join(f"{alt or name} ({_size_words(size)})" for size, name, alt in
                        sorted(pictures, reverse=True)[:3])
    return ShareError(f"넣을 그림이 합쳐서 {_size_words(MAX_PICTURES)}를 넘어 만들지 않았습니다."
                      + (f" 큰 그림: {largest}" if largest else ""), 413, "too_large")


# --- what a picture carries with it -------------------------------------------------------------

def has_metadata(data: bytes, ext: str) -> bool:
    """Whether a photo still holds what the camera wrote (Exif, XMP): place, time, device. Only
    looked for, never removed: stripping it by hand can turn a photo."""
    at, size = (2, len(data)) if ext == "jpg" else (8, len(data)) if ext == "png" else (12, len(data))
    for _ in range(10_000):
        if ext == "jpg":
            if at + 4 > size or data[at] != 0xFF:
                return False
            marker = data[at + 1]
            if marker == 0xFF:
                at += 1
                continue
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                at += 2
                continue
            if marker in (0xD9, 0xDA):
                return False
            length = struct.unpack(">H", data[at + 2:at + 4])[0]
            if marker == 0xE1 and (data[at + 4:at + 10] == b"Exif\0\0"
                                   or data[at + 4:at + 33] == b"http://ns.adobe.com/xap/1.0/\0"):
                return True
            at += 2 + max(length, 2)
        elif ext == "png":
            if at + 8 > size:
                return False
            length, kind = struct.unpack(">I4s", data[at:at + 8])
            if kind == b"eXIf" or (kind == b"iTXt" and data[at + 8:at + 25] == b"XML:com.adobe.xmp"):
                return True
            at += 12 + length
        elif ext == "webp":
            if at + 8 > size:
                return False
            kind, length = struct.unpack("<4sI", data[at:at + 8])
            if kind in (b"EXIF", b"XMP "):
                return True
            at += 8 + length + (length & 1)
        else:
            return False
    return False


# --- the drawing ----------------------------------------------------------------------------------

def _escape(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


def _stored(rel: str, src: str, pattern: re.Pattern) -> str | None:
    """The file name when `src`, read from the folder of the page `rel`, is exactly `assets/<name>`
    at the top of the wiki (the rule of wikiview.js storedName)."""
    if not src or _SCHEME.search(src):
        return None
    parts = rel.split("/")[:-1]
    for part in src.split("/"):
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part not in (".", ""):
            parts.append(part)
    return parts[1] if len(parts) == 2 and parts[0] == "assets" and pattern.fullmatch(parts[1]) else None


class _Draw:
    def __init__(self, project: Project, rel: str, retired: set[str], prefs: dict | None = None,
                 view: faithful.View | None = None):
        self.project, self.rel, self.retired = project, rel, retired
        self.prefs = keywords.normalize(prefs)  # 설정 › 화면 › 중요 키워드 색: what the marks of the file follow
        self.zone = md.PLAIN  # where the words being drawn stand (`zoned`)
        self.view, self.depth = view, 0  # `view`: draw apps, charts, SVG and KPI blocks as the chat does
        self.pictures: dict[str, str] = {}  # name -> data address
        self.sizes: list[tuple[int, str, str]] = []  # (bytes, name, alt)
        self.embedded = 0  # characters of picture data written, every appearance counted
        self.counts = dict.fromkeys(("masks", "tables", "page_links", "documents", "outside", "retired",
                                     "missing", "exif", "diagrams", "diagrams_failed", "diagrams_fixed", "diagrams_unfixed"), 0)

    def masked(self, text: str) -> str:
        """The text once more through `redact`, now that the Markdown marks are gone: a secret
        that a backslash or bold letters broke up in the page is whole here."""
        new = redact(text)[0]
        self.counts["masks"] += max(0, new.count(wiki.MASK) - text.count(wiki.MASK))
        return new

    def document(self) -> str:
        self.counts["documents"] += 1
        return f'<span class="left">{DOC_LINE}</span>'

    def picture(self, src: str, alt: str) -> str:
        width = None
        if sized := _SIZED.fullmatch(alt):
            alt, width = sized[1], int(sized[2])
        alt = self.masked(alt)
        if _stored(self.rel, src, wiki_assets.DOC):
            return self.document()
        name = _stored(self.rel, src, wiki_assets.NAME)
        gone = f'<span class="gone">[그림: {_escape(alt)}]</span>'
        if name is None:
            self.counts["outside"] += 1  # another address is never fetched
            return gone
        if name in self.retired:
            self.counts["retired"] += 1
            return f'<span class="gone">{RETIRED_WORDS}</span>'
        address = self.pictures.get(name)
        if address is None:
            try:
                data, kind = wiki_assets.opened(self.project, name)
            except wiki.NotFound:
                self.counts["missing"] += 1
                return gone
            address = self.pictures[name] = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
            self.sizes.append((len(data), name, alt))
            self.counts["exif"] += has_metadata(data, name.rsplit(".", 1)[1])
        self.embedded += len(address)
        if self.embedded > MAX_PICTURES:  # before the memory is spent: one picture may stand many times
            raise _too_big(self.sizes)
        wide = f' width="{width}"' if width and MIN_WIDTH <= width <= MAX_WIDTH else ""
        return f'<img src="{address}" alt="{html.escape(alt)}"{wide}>'

    def link(self, href: str | None) -> str | None:
        """The address a link may keep."""
        if not href or not ADDRESS.match(href) or wiki.MASK in href:
            return None
        if any(redact(form)[0] != form for form in (href, unquote(href))):
            self.counts["masks"] += 1
            return None
        return href

    def zoned(self, zone: str, text: str) -> str:
        """`inline` with `zone` (md.PROSE / MODEL / PLAIN): which keyword marks the words carry, as on the screen."""
        before, self.zone = self.zone, zone
        try:
            return self.inline(text)
        finally:
            self.zone = before

    def inline(self, text: str) -> str:
        zone = self.zone
        runs = []
        for run in md.inline(text, images=True):
            words, local = run["text"], run.get("local")
            if local and "image" not in run:
                if _stored(self.rel, local["url"], wiki_assets.DOC):
                    runs.append((run, None))
                    continue
                if _PATHLIKE.search(local["url"]):  # a path never leaves: the label alone
                    self.counts["page_links"] += 1
                else:  # "f[i](x)" in a sentence is not a link
                    words = local["raw"]
            runs.append((run, words))
        said = "".join(words if run["code"] else _MARKED.sub(r"\1", words) for run, words in runs if words)
        if redact(said)[0] != said:  # found only across the marks: the words, masked, without them
            return _escape(self.masked(said))
        plan = {}
        if zone == md.PROSE and self.prefs["mode"] == "auto":  # words with a ==mark== keep it and get no auto mark
            plan = md.auto_plan([{**run, "text": words or ""} if words is not None and not _MARKED.search(words)
                                 else {**run, "text": "", "code": True} for run, words in runs], prefs=self.prefs)
        out = []
        for index, (run, words) in enumerate(runs):
            if "image" in run:
                piece = self.picture(run["image"]["src"], run["image"]["alt"])
            elif words is None:
                out.append(self.document())
                continue
            elif run["code"]:
                piece = _escape(words)
            elif span := md.kw_span(run, zone, self.prefs, _escape):
                piece = span
            elif index in plan:
                piece = md.painted(words, plan[index], _escape)
            else:
                parts = _MARKED.split(words)  # [text, marked, text, marked, ...]
                piece = "".join(f"<mark>{_escape(part)}</mark>" if n % 2 else _escape(part)
                                for n, part in enumerate(parts))
            for style, tag in (("code", "code"), ("strike", "del"), ("italic", "em"), ("bold", "strong")):
                if run[style]:
                    piece = f"<{tag}>{piece}</{tag}>"
            if href := self.link(run["href"]):
                piece = f'<a href="{html.escape(href)}" rel="noreferrer noopener">{piece}</a>'
            out.append(piece)
        return "".join(out)

    def items(self, block: dict, zone: str = md.PROSE) -> str:
        out, open_tags = [], []
        for item in block["items"]:
            tag = "ol" if item["ordered"] else "ul"
            depth = item["level"] + 1
            while len(open_tags) > depth:
                out.append(f"</li></{open_tags.pop()}>")
            if len(open_tags) == depth:
                out.append("</li>")
                if open_tags[-1] != tag:
                    out.append(f"</{open_tags.pop()}>")
            while len(open_tags) < depth:
                start = f' start="{int(block["start"])}"' if tag == "ol" and not out and "start" in block else ""
                open_tags.append(tag)
                out.append(f"<{tag}{start}>")
            box = "" if item["checked"] is None else "☑ " if item["checked"] else "☐ "
            out.append(f"<li>{box}{self.zoned(zone, item['text'])}")
        while open_tags:
            out.append(f"</li></{open_tags.pop()}>")
        return "".join(out)

    def table(self, block: dict, zone: str = md.PROSE) -> str:
        self.counts["tables"] += 1
        classes = []
        for column, align in enumerate(block["align"]):
            if align is None:  # a column of numbers stands right, as on the screen
                values = [md.plain(row[column]).strip() for row in block["rows"]]
                values = [v for v in values if v and v not in ("-", "–")]
                if values and all(_NUMBER.fullmatch(v) for v in values):
                    align = "right"
            classes.append({"right": ' class="r"', "center": ' class="c"'}.get(align, ""))

        cell = md.PLAIN if zone == md.PLAIN else md.MODEL
        found = layout_qa.table_scan([md.plain(c) for c in block["head"]],
                                     [[md.plain(c) for c in cells] for cells in block["rows"]])
        for column in found["tokens"]:   # a long address or code in a column: it may break anywhere
            if column < len(classes) and not classes[column]:
                classes[column] = ' class="any"'

        def row(tag: str, cells: list[str], where: str) -> str:
            return "<tr>" + "".join(f"<{tag}{classes[n]}>{layout_qa.bind_arrows(self.zoned(where, c))}</{tag}>"
                                    for n, c in enumerate(cells)) + "</tr>"

        wide = " wide" if found["wide"] else ""
        return (f'<div class="scroll{wide}"><table><thead>' + row("th", block["head"], md.PLAIN) + "</thead><tbody>"
                + "".join(row("td", cells, cell) for cells in block["rows"]) + "</tbody></table></div>")

    def quote(self, block: dict, zone: str = md.PROSE) -> str:
        inner = block["blocks"]
        first = inner[0] if inner and inner[0]["type"] == "paragraph" else None
        line, _, rest = first["text"].partition("\n") if first else ("", "", "")
        found = _CALLOUT.fullmatch(line)
        self.depth += 1
        try:
            return self._quote(inner, first, rest, found, zone)
        finally:
            self.depth -= 1

    def _quote(self, inner, first, rest, found, zone: str = md.PROSE) -> str:
        if not found:
            return f"<blockquote>{self.blocks(inner, md.MODEL)}</blockquote>"
        kind, title = found[1].lower(), self.masked(md.plain(found[2].strip()))
        head = f"{CALLOUTS[kind]} · {title}" if title else CALLOUTS[kind]
        body = ([{"type": "paragraph", "text": rest}] if rest else []) + inner[1:]
        return f'<div class="callout {kind}"><p class="head">{_escape(head)}</p>{self.blocks(body, zone)}</div>'

    def blocks(self, found: list[dict], zone: str = md.PROSE) -> str:
        out = []
        for block in found:
            kind = block["type"]
            if kind == "heading":
                out.append(f"<h{block['level']}>{self.zoned(md.PLAIN, block['text'])}</h{block['level']}>")
            elif kind == "paragraph":
                out.append(f"<p>{self.zoned(zone, block['text'])}</p>")
            elif kind == "list":
                out.append(self.items(block, zone))
            elif kind == "table":
                out.append(self.table(block, zone))
            elif kind == "code" and self.view is not None and not self.depth and (
                    drawn := self.view.fence(block.get("lang", ""), self.masked(block["text"]))) is not None:
                out.append(drawn)  # a web app, a chart, a diagram, an SVG or a KPI, as the chat shows it
            elif kind == "code" and block.get("lang") in diagram_svg.LANGS:  # drawn, its source under it
                figure, drawn, qa = diagram_svg.figure_parts(
                    block["lang"], self.masked(block["text"]), self.counts["diagrams"] + self.counts["diagrams_failed"] + 1)
                self.counts["diagrams" if drawn else "diagrams_failed"] += 1
                diagram_svg.tally_qa(self.counts, qa)
                out.append(figure)
            elif kind == "code":  # every other fence, html and slides too, is shown as its text
                text = self.masked(block["text"])
                extra = "\n" if text.startswith("\n") else ""  # a parser drops the first one after <pre>
                out.append(f"<pre><code>{extra}{codecolor.render(block.get('lang', ''), text)}</code></pre>"
                           + (f'<p class="codenote">{html.escape(codecolor.note(text))}</p>' if codecolor.note(text) else ""))
            elif kind == "quote":
                out.append(self.quote(block, zone))
            elif kind == "rule":
                out.append("<hr>")
            else:
                raise ShareError(UNEXPECTED)
        return "".join(out)


# --- the check of what was drawn --------------------------------------------------------------------

class _Allowed(HTMLParser):
    """The tags and attributes of the list, plus what `faithful` draws: inside a model's SVG (rebuilt by
    `faithful.clean_svg`) only its allow-list; an app frame only with the chat's exact sandbox."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.user = 0  # depth inside a model's SVG

    def handle_starttag(self, tag, attrs):
        if self.user or (tag == "svg" and ("class", "fx-user-svg") in attrs):
            if tag not in faithful.SVG_ELEMENTS or not all(
                    faithful.attribute_ok(tag, name, value or "", True) for name, value in attrs):
                raise ShareError(UNEXPECTED)
            self.user += 1
            return
        self.start(tag, attrs)

    def handle_endtag(self, tag):
        if self.user:
            self.user -= 1
            return
        self.end(tag)

    def start(self, tag, attrs):
        if tag not in TAGS and tag not in faithful.TAGS:
            raise ShareError(UNEXPECTED)
        if tag == "iframe" and dict(attrs).get("sandbox") != faithful.SANDBOX:
            raise ShareError(UNEXPECTED)
        for name, value in attrs:
            value = value or ""
            judged = faithful.attribute_ok(tag, name, value)
            if judged is None:
                judged = diagram_svg.attribute_ok(tag, name, value)   # a drawn diagram's own short list
            if judged is not None:
                ok = judged
            elif name == "class":
                ok = value in CLASSES
            elif name not in ATTRIBUTES.get(tag, ()):
                ok = False
            elif name == "href":
                ok = bool(ADDRESS.match(value))
            elif name == "src":
                ok = bool(PICTURE.fullmatch(value))
            elif name == "rel":
                ok = value == "noreferrer noopener"
            elif name in ("width", "start"):
                ok = value.isdigit()
            else:
                ok = name == "alt"
            if not ok:
                raise ShareError(UNEXPECTED)

    def end(self, tag):
        if tag not in TAGS and tag not in faithful.TAGS:
            raise ShareError(UNEXPECTED)

    def handle_comment(self, data):
        raise ShareError(UNEXPECTED)

    handle_decl = handle_pi = unknown_decl = handle_comment


def check(body: str) -> None:
    """Fails closed: a tag, attribute or address outside the list means there is no file."""
    parser = _Allowed()
    parser.feed(body)
    parser.close()


FROM_PEER = ("다른 PC에서 구독한 내용을 담은 문서라 공유 링크를 만들 수 없습니다. 문서 앞부분의 from_peer 표시를 "
             "지우면 만들 수 있습니다.")


# --- the file -------------------------------------------------------------------------------------

def _retired(project: Project) -> set[str]:
    """The pictures that wait to be erased. A list that cannot be read whole stops the export."""
    path = project.local / wiki_assets.RETIRED
    if not os.path.lexists(path):
        return set()
    data = wiki.read_json(path)
    items = wiki_assets.retired(project)
    if data.get("version") != 1 or not isinstance(data.get("items"), list) or len(items) != len(data["items"]):
        raise ShareError(BAD_RETIRED)
    return {item["name"] for item in items}


def _body(page: wiki.Page) -> str:
    return _read(page)[0]


def _read(page: wiki.Page) -> tuple[str, list]:
    """(the text a reader takes from the page, the notes of lowering). An `.mdx` page is lowered to wiki
    Markdown (`mdx.lower`): the file, the PDF and the slides draw that text, never the JSX."""
    text = _saved(page)
    if page.rel.endswith(".mdx"):
        from . import mdx
        done = mdx.lower(mdx.parse(text))
        return done["markdown"], done["notes"]
    return text, []


def _saved(page: wiki.Page) -> str:
    """The saved body without the marker lines, as `wiki.held_body` normalizes it."""
    text = page.before + (page.block or "") + page.after
    text = wiki.CONTROL.sub("", text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n"))
    # Front matter that could not be read is still in the body, with its sources and tags.
    if not page.head and _FRONT.match(text):
        raise ShareError(FRONT_UNREAD)
    return "\n".join(line for line in text.split("\n") if not _AUTO.fullmatch(line)).rstrip("\n") + "\n"


def _without_links(body: str) -> tuple[str, int]:
    """`[[target|label]]` as the words the screen shows for it, escaped. Code is left as typed."""
    found = [link for link in wiki_links.scan(body)["links"] if link["kind"] == "wiki"]
    pieces, last = [], 0
    for link in found:
        target, heading = link["target"], link["heading"]
        words = link["label"] or (f"{target} > {heading}" if target and heading else target or heading)
        words = "".join("\\" + c if c in md._PUNCT else c for c in words.replace("\\", ""))
        pieces += [body[last:link["start"]], words]
        last = link["end"]
    pieces.append(body[last:])
    return "".join(pieces), len(found)


def evidence_range(lines: list[str]) -> tuple[int, int] | None:
    """[start, end) of the 근거 section, found as the screen finds it; a "## 근거" inside a code fence
    is someone's text, not the section."""
    fence = False
    for start, line in enumerate(lines):
        if _FENCE.match(line):
            fence = not fence
        elif not fence and _EVIDENCE.fullmatch(line):
            end = next((i for i in range(start + 1, len(lines)) if _SECTION.match(lines[i])), len(lines))
            return start, end
    return None


def _without_hint(lines: list[str]) -> list[str]:
    """A 메모 section that holds only askdb's hint is askdb's, not the note's (wiki.js withMemo)."""
    at = next((i for i, line in enumerate(lines) if _MEMO.fullmatch(line)), None)
    if at is not None and "\n".join(lines[at + 1:]).strip() == wiki.MEMO.split("\n", 1)[1].strip():
        return lines[:at]
    return lines


def _key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


APPS_BANNER = ('<div class="callout warn"><p class="head">이 파일에는 AI가 만든 앱이 들어 있습니다</p>'
               "<p>앱은 이 페이지 안의 격리된 칸에서 실행됩니다. 네트워크·저장소·새 창·페이지 이동은 막혀 있습니다. "
               "각 앱 아래 코드 보기로 코드를 볼 수 있습니다.</p></div>")


def build(project: Project, rel: str, today: dt.date | None = None, evidence: bool = False, apps: bool = True,
          shots: dict | None = None, keywords_mode: str = "auto") -> Built:
    """The file of the saved page `rel` (a path of the listing; `wiki.NotFound` otherwise). The 근거
    section (source file names and quotes) goes only when `evidence` asks for it. Blocks are drawn as the wiki
    shows them (`faithful.View`): charts, diagrams, SVG and KPI blocks as drawings, a web app running in the
    chat's sandbox (`apps`; never with rows) or, for a PDF, as the picture `shots` holds for it.
    `keywords_mode` ("off" | "model" | "auto", keywords.MODES): which keyword marks the file draws, as the screen does."""
    view = faithful.View(apps=bool(apps), shots=shots)
    if today:
        view.today = today  # a schedule's 오늘 line is the export's date
    with wiki.lock(project):  # no save and no erase while the page and its pictures are read
        page = wiki.find(project, rel)
        if page.big:
            raise ShareError(TOO_BIG_PAGE, 413, "too_large")
        if page.meta.get("from_peer"):  # another PC's content does not flow on (design agent §8.2)
            raise ShareError(FROM_PEER)
        draw = _Draw(project, page.rel, _retired(project), {"mode": keywords_mode}, view)
        written, mdx_notes = _read(page)
        body = redact(written, keep_lines=True)[0]
        title = redact(keywords.strip(page.title))[0]
        if redact(md.plain(title))[0] != md.plain(title):  # a title from a heading, its secret split by marks
            title = redact(md.plain(title))[0]
        lines, typed = body.split("\n"), written.split("\n")
        cut = evidence_range(lines)
        if cut and not evidence:  # left out, and so are its masks in the count
            lines = lines[:cut[0]] + [""] + lines[cut[1]:]
            typed = typed[:cut[0]] + typed[cut[1]:] if len(typed) == len(body.split("\n")) else typed
        body = "\n".join(_without_hint(lines))
        draw.counts["masks"] += max(0, body.count(wiki.MASK) - "\n".join(typed).count(wiki.MASK)) + max(
            0, title.count(wiki.MASK) - page.title.count(wiki.MASK))
        body, wiki_count = _without_links(body)
        found = md.blocks(body)
        if found and found[0]["type"] == "heading" and found[0]["level"] == 1 \
                and _key(md.plain(found[0]["text"])) == _key(title):
            del found[0]  # the title is said once
        date = _DATE.match(page.updated)
        day = (today or dt.date.today()).isoformat()
        drawn = draw.blocks(found)
        inner = (f"<h1>{_escape(title)}</h1>"
                 + (f'<p class="meta">고친 날 {date[0]}</p>' if date else "")
                 + (APPS_BANNER if view.counts["apps_running"] else "")
                 + drawn
                 + f'<p class="foot">askdb에서 내보낸 노트 · {day}</p>')
        source_sha = wiki.sha(page.raw)
    check(inner)
    data = ('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
            f"{view.metas()}"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="no-referrer">\n<meta name="robots" content="noindex">\n'
            f"<title>{html.escape(title)}</title>\n<style>{STYLE}{faithful.css(title, day)}</style>\n</head>\n<body>\n"
            f"{inner}\n{view.script()}</body>\n</html>\n").encode("utf-8", "replace")
    if len(data) > MAX_FILE:
        raise ShareError(f"파일이 {_size_words(MAX_FILE)}를 넘어 만들지 않았습니다. 노트를 나누세요.", 413, "too_large")
    counts = view.counts
    report = {**draw.counts, "wiki_links": wiki_count, "pictures": len(draw.sizes),
              "picture_bytes": sum(size for size, _, _ in draw.sizes), "evidence": bool(cut),
              "evidence_in": bool(cut) and evidence, "title": title,
              "diagrams": draw.counts["diagrams"] + counts["diagrams"],
              "diagrams_failed": draw.counts["diagrams_failed"] + counts["diagrams_failed"],
              "diagrams_fixed": draw.counts["diagrams_fixed"] + counts["diagrams_fixed"],
              "diagrams_unfixed": draw.counts["diagrams_unfixed"] + counts["diagrams_unfixed"],
              "charts": counts["charts"], "svgs": counts["svgs"], "svgs_failed": counts["svgs_failed"],
              "kpis": counts["kpis"], "apps": counts["apps"], "apps_running": counts["apps_running"],
              "apps_shot": counts["apps_shot"], "apps_boxed": counts["apps_boxed"], "apps_on": bool(apps),
              "policy": view.header_policy(),
              "bytes": len(data), "large": len(data) > LARGE_FILE, "sha256": hashlib.sha256(data).hexdigest()}
    if page.rel.endswith(".mdx"):   # how many things of the note were shown as text or left out, by code
        report["mdx_notes"] = {code: sum(1 for note in mdx_notes if note["code"] == code)
                               for code in dict.fromkeys(note["code"] for note in mdx_notes)}
    return Built(data, wiki.file_name(title) + ".html", report, source_sha)
