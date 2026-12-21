"""Report outline, citations and export. Stored evidence and the model's draft stay unnumbered."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import html
import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field

from . import md

FIGURES = {"diagram", "mermaid", "chart", "wave", "svg", "timeline", "kanban"}
HEAD_NUMBER = re.compile(r"^(?:\d+[.)]|\d+(?:\.\d+)+[.]?)\s+")
SOURCE = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
SOURCE_ROW = re.compile(r"^(\s*\|\s*)S(\d+)(?=\s*\|)")
GROUPS = (("section", "목차"), ("table", "표 목차"), ("figure", "그림 목차"))
MIME = {"md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@dataclass
class Block:
    line: int
    kind: str
    label: str
    anchor: str = ""
    level: int = 0
    data: list = field(default_factory=list)


def references(text, screen):
    # The screen still binds S-numbers to the ledger buttons. A saved reference is a printed number.
    def one(match):
        return "".join("[" + (s if screen else s[1:]) + "]" for s in re.findall(r"S\d+", match[1]))
    line = SOURCE_ROW.sub(lambda m: m[1] + "[S" + m[2] + "]", text)
    segments = re.split(r"(`[^`\n]*`)", line)
    return "".join(s if n % 2 else SOURCE.sub(one, s) for n, s in enumerate(segments))


def blocks(text, numbered=True, screen=False):
    """Scan once by line. A fence is opaque and a skipped heading level does not create a phantom parent."""
    lines = md._lines(text)
    levels, counts, serial = [], [], Counter()
    section, i = "", 0

    def anchor(kind, title):
        serial[kind, title] += 1
        value = f"{kind}:{title}:{serial[kind, title]}".encode()
        return "r" + hashlib.sha256(value).hexdigest()[:16]

    def caption(kind, label):
        serial[kind] += 1
        title = f"{label} {serial[kind]}" + (f" · {section}" if section else "")
        return Block(i, kind, title, anchor(kind, section))

    while i < len(lines):
        line = lines[i]
        if fence := md._fence_at(lines, i):
            lang, body, end = fence
            if lang in FIGURES:
                yield caption("figure", "그림")
            yield Block(i, "code", "\n".join(lines[i:end]), data=[lang, body])
            i = end
            continue
        if heading := md._HEADING.fullmatch(line):
            level = len(heading[1])
            title = (heading[2] or "").strip()
            if level == 1:
                yield Block(i, "title", title, level=1)
            else:
                section = HEAD_NUMBER.sub("", title)
                while levels and levels[-1] >= level:
                    levels.pop()
                depth = len(levels)
                levels.append(level)
                counts = counts[:depth] + [(counts[depth] if depth < len(counts) else 0) + 1]
                prefix = ".".join(map(str, counts)) + ("." if not depth else "")
                label = f"{prefix} {section}" if numbered else section
                yield Block(i, "section", label, anchor("section", section), level)
        elif table := md._table_at(lines, i):
            yield caption("table", "표")
            end = i + 2
            while end < len(lines) and "|" in lines[end] and not md._FENCE.match(lines[end]):
                end += 1
            rows = [references(row, screen) for row in lines[i:end]]
            yield Block(i, "rows", "\n".join(rows), data=rows)
            i = end
            continue
        else:
            yield Block(i, "text", references(line, screen))
        i += 1


def outline(items):
    for kind, name in GROUPS:
        group = [b for b in items if b.kind == kind]
        if group:
            yield name, group


def view(text, numbered=True):
    return {"enabled": numbered, "items": [dict(line=b.line, kind=b.kind, label=b.label, id=b.anchor, level=b.level)
                                          for b in blocks(text, numbered, True) if b.anchor]}


def markdown(text, numbered=True, target="md", prefix=""):
    """Standalone Markdown has stable anchor destinations. Wiki pages use the editor's own heading links."""
    body, links, parents, parent = [], [], {}, None
    for block in blocks(text, numbered):
        if block.anchor:
            links.append(block)
            if block.kind == "section":
                parent = block
            parents[block.anchor] = parent
            if target == "md":
                body.extend([f'<a id="{prefix}{block.anchor}"></a>', ""])
        if block.level:
            body.append("#" * block.level + " " + block.label)
        elif block.kind in ("table", "figure"):
            body.extend(["**" + block.label + "**", ""])
        else:
            body.append(block.label)
    toc = []
    for name, group in outline(links):
        toc.extend(["", f"**{name}**", ""])
        for b in group:
            label = b.label.replace("[", "(").replace("]", ")").replace("|", "·")
            if target == "md":
                item = f"[{label}](#{prefix}{b.anchor})"
            elif target == "wiki":
                match = parents[b.anchor]
                item = f"[[#{match.label}|{label}]]" if match and not re.search(r"[\[\]|#]", match.label) else label
            else:
                item = label
            toc.append("  " * max(0, b.level - 2) + "- " + item)
    if toc:
        at = 1 if body and body[0].startswith("# ") else 0
        while at < len(body) and (not body[at] or body[at].startswith(">")):
            at += 1
        body[at:at] = [*toc, ""]
    return "\n".join(body)


def _html(items):
    from . import diagram_svg, faithful, schedule_svg
    esc = html.escape
    out = ['<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
           '<title>조사 보고서</title><style>body{margin:auto;padding:1rem;max-width:56rem;line-height:1.7;overflow-wrap:anywhere}'
           'nav{display:grid}div{overflow:auto}table{border-collapse:collapse}td,th{border:1px solid #bcc7d4;padding:.4rem}'
           'th{background:#eaf2fa}pre{white-space:pre-wrap}a{color:#195396}', faithful.css(), diagram_svg.page_css(),
           '</style><body>']
    for block in items:
        if block.kind == "title":
            out.append(f"<h1>{esc(block.label)}</h1>")
    out.append("<nav>")
    for name, group in outline(items):
        out.append(f"<h2>{name}</h2>")
        out.extend(f'<a href="#{b.anchor}">{esc(b.label)}</a>' for b in group)
    out.append("</nav>")
    for b in items:
        if b.kind == "title":
            continue
        if b.anchor:
            tag = f"h{b.level}" if b.level else "strong"
            out.append(f'<{tag} id="{b.anchor}">{esc(b.label)}</{tag}>')
        elif b.kind == "rows":
            out.append("<div><table>")
            for n, line in enumerate(b.data):
                if n != 1:
                    tag = "th" if not n else "td"
                    out.append("<tr>" + "".join(f"<{tag}>{esc(c)}</{tag}>" for c in md._cells(line)) + "</tr>")
            out.append("</table></div>")
        elif b.kind == "code":
            lang, source = b.data
            figure = ""
            if lang in diagram_svg.LANGS:
                figure = diagram_svg.figure_html(lang, source, download=False)[0]
            elif lang in ("timeline", "kanban"):
                figure = schedule_svg.figure_html(lang, source, dt.date.today())[0]
            elif lang == "chart":
                try:
                    figure = faithful.chart(json.loads(source))
                except (ValueError, TypeError, RecursionError):
                    pass
            out.append(figure or f"<pre>{esc(source)}</pre>")
        elif b.label:
            out.append(f"<p>{esc(b.label)}</p>")
    return "".join(out) + "</body></html>"


def _docx(items):
    """Native headings, tables, bookmarks and internal links. No external relationships or embedded apps."""
    ns = "http://schemas.openxmlformats.org/"
    word = ns + "wordprocessingml/2006/main"
    body = []

    def paragraph(value, level=0, bookmark="", link="", bold=False):
        clean = html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value))
        props = f'<w:b/><w:sz w:val="{max(24, 40 - level * 4)}"/>' if level or bold else ""
        inner = f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{clean}</w:t></w:r>'
        if link:
            inner = f'<w:hyperlink w:anchor="{link}">{inner}</w:hyperlink>'
        if bookmark:
            n = len(body)
            inner = f'<w:bookmarkStart w:id="{n}" w:name="{bookmark}"/>{inner}<w:bookmarkEnd w:id="{n}"/>'
        props = f'<w:keepNext/><w:outlineLvl w:val="{level-1}"/>' if level else ""
        return f"<w:p><w:pPr>{props}</w:pPr>{inner}</w:p>"

    for b in items:
        if b.kind == "title":
            body.append(paragraph(b.label, 1))
    for name, group in outline(items):
        body.append(paragraph(name, bold=True))
        body.extend(paragraph(b.label, link=b.anchor) for b in group)
    for b in items:
        if b.kind == "title":
            continue
        if b.kind == "rows":
            borders = "".join(f'<w:{k} w:val="single" w:sz="4" w:color="BEC9D6"/>' for k in
                              ("top", "left", "bottom", "right", "insideH", "insideV"))
            body.append(f"<w:tbl><w:tblPr><w:tblBorders>{borders}</w:tblBorders></w:tblPr>")
            body.append("<w:tblGrid>" + "<w:gridCol/>" * len(md._cells(b.data[0])) + "</w:tblGrid>")
            for n, line in enumerate(b.data):
                if n != 1:
                    cells = "".join("<w:tc>" + paragraph(c, bold=not n) + "</w:tc>" for c in md._cells(line))
                    body.append("<w:tr>" + cells + "</w:tr>")
            body.append("</w:tbl>")
        elif b.kind == "code":
            body.extend(paragraph(line) for line in b.data[1].splitlines())
        elif b.label:
            body.append(paragraph(b.label, b.level, b.anchor, bold=bool(b.anchor)))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", f'<Types xmlns="{ns}package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        package.writestr("_rels/.rels", f'<Relationships xmlns="{ns}package/2006/relationships"><Relationship Id="rId1" '
                         f'Type="{ns}officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        package.writestr("word/document.xml", f'<w:document xmlns:w="{word}"><w:body>{"".join(body)}</w:body></w:document>')
    return out.getvalue()


def export(text, numbered=True, fmt="md"):
    if fmt == "md":
        return markdown(text, numbered).encode()
    items = list(blocks(text, numbered))
    return _docx(items) if fmt == "docx" else _html(items).encode()
