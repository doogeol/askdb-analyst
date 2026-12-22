"""Small native WordprocessingML writer for answer documents. No remote relationships, macros or HTML."""
from __future__ import annotations

import html
import io
import re
import unicodedata
import zipfile

from . import md

NS = "http://schemas.openxmlformats.org/"
W = NS + "wordprocessingml/2006/main"
REL = NS + "officeDocument/2006/relationships/"
TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml."
INK, MUTED = "192B3B", "485E70"
BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
PAGE = 11906  # A4 in twips
ROLES = {"risk": ("884807", "FFF4E4"), "decision": ("145441", "EAF6F0")}


def esc(value):
    return html.escape(BAD.sub("", str(value)))


def fonts(face="맑은 고딕", latin="Malgun Gothic"):
    return f'<w:rFonts w:ascii="{latin}" w:hAnsi="{latin}" w:eastAsia="{face}" w:cs="{latin}"/>'


def styles(fmt):
    """Include real paragraph styles, so headings work in the outline and can be changed in Word."""
    base = fonts("바탕", "Georgia") if fmt.key == "paper" else fonts()
    xml = [f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr>{base}'
           '<w:sz w:val="22"/><w:lang w:val="en-US" w:eastAsia="ko-KR"/></w:rPr></w:rPrDefault>'
           '<w:pPrDefault><w:pPr><w:widowControl/></w:pPr></w:pPrDefault></w:docDefaults>',
           '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>']
    for name, label in [("Title", "Title"), *[(f"Heading{i}", f"heading {i}") for i in range(1, 7)],
                        ("Caption", "Caption"), ("Quote", "Quote"), ("Lead", "Lead"), ("Code", "Code"),
                        ("ListParagraph", "List Paragraph"), ("TOC1", "toc 1")]:
        xml.append(f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{label}"/>'
                   '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/></w:style>')
    return "".join(xml) + "</w:styles>"


def numbering(lists, fmt):
    """Independent sequences, hanging indents and native nested bullets. No numbering leaks across sections."""
    xml = [f'<w:numbering xmlns:w="{W}">']
    for ordered in (False, True):
        xml.append(f'<w:abstractNum w:abstractNumId="{int(ordered)}"><w:multiLevelType w:val="multilevel"/>')
        for level in range(md.MAX_LEVEL + 1):
            symbol = (("%" + str(level + 1) + ".") if ordered else
                      (("○" if fmt.key == "business" else "•") if not level else "–"))
            kind = "decimal" if ordered else "bullet"
            left = 400 * (level + 1)
            xml.append(f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{kind}"/>'
                       f'<w:lvlText w:val="{symbol}"/><w:lvlJc w:val="left"/>'
                       f'<w:pPr><w:tabs><w:tab w:val="num" w:pos="{left}"/></w:tabs>'
                       f'<w:ind w:left="{left}" w:hanging="360"/></w:pPr>'
                       f'<w:rPr>{fonts()}<w:b/><w:color w:val="{fmt.accent}"/></w:rPr></w:lvl>')
        xml.append("</w:abstractNum>")
    for ident, ordered in enumerate(lists, 1):
        xml.append(f'<w:num w:numId="{ident}"><w:abstractNumId w:val="{int(ordered)}"/>'
                   '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>')
    return "".join(xml) + "</w:numbering>"


def run(value, size, color, bold=False, *, italic=False, strike=False, code=False, paper=False):
    face = fonts("맑은 고딕", "Consolas") if code else fonts("바탕", "Georgia") if paper else fonts()
    props = face + ("<w:b/>" if bold else "") + ("<w:i/>" if italic else "") + ("<w:strike/>" if strike else "")
    props += f'<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    if code:
        props += '<w:shd w:val="clear" w:fill="EFF2F5"/>'
    text = esc(value).replace("\n", '</w:t><w:br/><w:t xml:space="preserve">')
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def border(edge, color, width=10, gap=5):
    return (f'<w:pBdr><w:{edge} w:val="single" w:sz="{width}" w:space="{gap}" '
            f'w:color="{color}"/></w:pBdr>')


def shade(color):
    return f'<w:shd w:val="clear" w:fill="{color}"/>'


class Document:
    def __init__(self, fmt):
        self.fmt = fmt
        self.body = []
        self.lists = []
        self.bookmark = 0
        self.margin = 1020 if fmt.compact else 1120 if fmt.key == "paper" else 1060
        self.width = PAGE - 2 * self.margin

    def rich(self, value, size, color, bold=False, *, fixed=False, paper=False):
        if fixed:
            return run(value, size, color, bold, code=True)
        parts = []
        for token in md.inline(value):
            marked = bool(token.get("kw"))
            parts.append(run(token["text"], size, self.fmt.accent if marked and color == INK else color,
                             bold or token["bold"] or marked, italic=token["italic"], strike=token["strike"],
                             code=token["code"], paper=paper))
            if token["href"] and token["href"] != token["text"]:
                parts.append(run(f' ({token["href"]})', max(17, size - 2), color))
        return "".join(parts)

    def paragraph(self, value="", *, style="Normal", level=0, mark="", size=22, color=INK, bold=False, before=0,
                  after=105, spacing=340, keep=False, prop="", align="", indent=0, inner="", page=False):
        props = f'<w:pStyle w:val="{style}"/>'
        if keep:
            props += "<w:keepNext/><w:keepLines/>"
        if page:
            props += "<w:pageBreakBefore/>"
        props += f'<w:widowControl/>{prop}<w:spacing w:before="{before}" w:after="{after}" w:line="{spacing}" w:lineRule="auto"/>'
        if indent:
            props += f'<w:ind w:left="{indent}"/>'
        if align:
            props += f'<w:jc w:val="{align}"/>'
        if level:
            props += f'<w:outlineLvl w:val="{level - 1}"/>'
        if not inner:
            inner = self.rich(value, size, color, bold, fixed=style == "Code", paper=self.fmt.key == "paper")
        if mark:
            self.bookmark += 1
            inner = (f'<w:bookmarkStart w:id="{self.bookmark}" w:name="{mark}"/>{inner}'
                     f'<w:bookmarkEnd w:id="{self.bookmark}"/>')
        return f"<w:p><w:pPr>{props}</w:pPr>{inner}</w:p>"

    def title(self, label):
        fmt = self.fmt
        align = "center" if fmt.key == "paper" else ""
        if fmt.key != "general" and label != fmt.name:
            self.body.append(self.paragraph(fmt.name, size=19, color=fmt.accent, bold=True, keep=True,
                                            spacing=265, after=55, align=align))
        self.body.append(self.paragraph(label, style="Title", size=40 if fmt.compact else 43, bold=True,
                                        keep=True, spacing=285, after=200, align=align,
                                        prop=border("bottom", fmt.accent, 15, 8)))

    def outline(self, groups):
        for name, group in groups:
            for i in range(0, len(group), 8):
                links = []
                for block in group[i:i + 8]:
                    inner = run(md.plain(block.label), 19, self.fmt.accent)
                    links.append(f'<w:hyperlink w:anchor="{block.anchor}">{inner}</w:hyperlink>')
                label = run(name + "   ", 19, INK, bold=True) if not i else ""
                self.body.append(self.paragraph(style="TOC1", spacing=280, after=65,
                                                inner=label + run("  ·  ", 18, MUTED).join(links)))

    def heading(self, b, page):
        fmt = self.fmt
        main = b.level == 2
        size = (26 if fmt.compact else 29) if main else (23 if b.level > 3 else 24)
        color = ROLES.get(b.part, (fmt.accent, ""))[0] if main else INK
        prop = ""
        if main and fmt.key == "paper":
            color = INK
        elif main and b.part in ("risk", "decision", "abstract", "example", "action"):
            prop = shade(ROLES.get(b.part, ("", fmt.wash))[1])
        elif main and fmt.key in ("meeting", "technical", "mail", "experiment", "business"):
            prop = border("bottom", "CCD9E3", 6, 3)
        elif b.part == "qa" and not main:
            color = fmt.accent
        if fmt.key == "slides" and main:
            size = 34
        self.body.append(self.paragraph(b.label, style="Heading" + str(max(1, b.level - 1)), level=b.level - 1,
                                        size=size, color=color, bold=True, mark=b.anchor, keep=True,
                                        before=155 if main else 85, after=62 if main else 40, spacing=282,
                                        prop=prop, page=page))

    def text(self, b):
        fmt = self.fmt
        lead = b.first and b.part in ("lead", "question")
        size = (28 if fmt.key in ("executive", "slides") else 24) if lead else 22
        prop, indent = "", 0
        if b.part in ("abstract", "example", "risk", "decision") and fmt.key != "paper":
            prop = border("left", ROLES.get(b.part, (fmt.accent, ""))[0], 13, 7)
            indent = 180
        elif b.part == "qa":
            indent = 260
        elif fmt.key == "paper" and not b.first:
            prop = '<w:ind w:firstLine="220"/>'
        self.body.append(self.paragraph(b.label, style="Lead" if lead else "Normal", size=size, bold=lead, prop=prop,
                                        indent=indent, before=45 if self.body and self.body[-1] == "</w:tbl>" else 0,
                                        after=85 if fmt.compact else 75, spacing=326 if fmt.key == "paper" else 305))

    def prose(self, found, quoted=False):
        for b in found:
            kind = b["type"]
            if kind == "quote":
                self.prose(b["blocks"], True)
            elif kind == "list":
                sequences = {}
                for item in b["items"]:
                    level, ordered = item["level"], item["ordered"]
                    if ordered not in sequences:
                        self.lists.append(ordered)
                        sequences[ordered] = len(self.lists)
                    prop = (f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{sequences[ordered]}"/></w:numPr>')
                    box = "" if item["checked"] is None else "☑ " if item["checked"] else "☐ "
                    self.body.append(self.paragraph(box + item["text"], style="ListParagraph", prop="" if box else prop,
                                                    indent=level * 400 if box else 0, size=21 if level else 22,
                                                    before=20, after=55, spacing=300))
            elif kind == "rule":
                self.body.append(self.paragraph(prop=border("bottom", "CDD6E1"), spacing=120, after=70))
            elif kind == "table":
                self.table(b, "detail")
            elif kind == "code":
                self.code(b["text"])
            elif quoted:
                self.body.append(self.paragraph(b["text"], style="Quote", color=MUTED, indent=260,
                                                prop=border("left", self.fmt.accent, 14, 8), before=60))
            else:
                self.body.append(self.paragraph(b.get("text", "")))

    def code(self, source):
        for line in source.splitlines():
            self.body.append(self.paragraph(line.expandtabs(4), style="Code", size=18, after=0,
                                            spacing=270, prop=shade("EFF2F5")))

    def table(self, data, role, *, split=False):
        # A wide table cannot fit on portrait A4 without shrinking its values below reading size.
        # Keep the original row key and column alignment on each group.
        if len(data["head"]) > 7:
            for start in range(1, len(data["head"]), 6):
                def group(row):
                    return [row[0], *row[start:start + 6]]
                if start > 1:
                    self.body.append(self.paragraph("표 계속", style="Caption", size=18, color=MUTED, keep=True))
                self.table({"head": group(data["head"]), "align": group(data["align"]),
                            "rows": [group(row) for row in data["rows"]]}, role, split=True)
            return
        header = data["head"]
        rows = data["rows"]
        fmt = self.fmt
        # A two-column continuation is still part of its original table.
        metric = (not split and role == "metrics" and len(header) == 2 and 1 <= len(rows) <= 5 and
                  all(v and len(v) <= 22 for row in rows for v in row))
        if metric:
            self.body.append(self.paragraph(" / ".join(header), style="Caption", size=18, color=MUTED, keep=True, after=35))
            header, values = zip(*rows)
            rows = [values]
        count = len(header)
        if not count:
            return

        def units(text):
            return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)

        weights = [1] * count if metric else [max(8, min(36, max(units(v) for v in column))) for column in zip(header, *rows[:100])]
        widths = [int(self.width * w / sum(weights)) for w in weights]
        # Leave room for four Korean characters at 10 pt plus both cell margins.
        # Only redistribute widths when a neighbouring long column crowds out a label.
        floor = min(1040, self.width // count)
        if min(widths) < floor:
            spare = self.width - floor * count
            excess = [max(0, w - floor) for w in widths]
            weight = sum(excess) or 1
            widths = [floor + spare * w // weight for w in excess]
        widths[-1] += self.width - sum(widths)
        together = len(rows) <= 4 and all(len(v) <= 46 for row in rows for v in row)
        pad = 60 if fmt.compact or together else 85
        margins = "".join(f'<w:{side} w:w="{pad}" w:type="dxa"/>' for side in ("top", "left", "bottom", "right"))
        borders = "".join(f'<w:{edge} w:val="single" w:sz="5" w:color="CBD6DF"/>' for edge in ("top", "bottom", "insideH", "insideV"))
        self.body.append(f'<w:tbl><w:tblPr><w:tblW w:w="{self.width}" w:type="dxa"/>'
                         f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
                         f'<w:tblCellMar>{margins}</w:tblCellMar></w:tblPr><w:tblGrid>'
                         + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>")
        for i, row in enumerate([header, *rows]):
            repeat = "<w:tblHeader/>" if not i else ""
            self.body.append(f"<w:tr><w:trPr><w:cantSplit/>{repeat}</w:trPr>")
            for j, cell in enumerate(row):
                fill = fmt.accent if not i else ("F3F7FA" if i % 2 == 0 else "FFFFFF")
                color = INK if i else "FFFFFF"
                size = 19 if count > 5 else 20
                bold = not i or (j == 0 and role in ("matrix", "people", "action"))
                align = "center" if metric else data["align"][j] or "left"
                if metric:
                    fill, color, size, bold = fmt.wash, fmt.accent, 27 if i else 19, True
                elif fmt.key == "paper":
                    fill, color = "FFFFFF", INK
                elif i and role == "metrics" and j == count - 1:
                    color, bold = fmt.accent, True
                self.body.append(f'<w:tc><w:tcPr><w:tcW w:w="{widths[j]}" w:type="dxa"/>{shade(fill)}'
                                 '<w:vAlign w:val="center"/></w:tcPr>')
                self.body.append(self.paragraph(cell, size=size, color=color, bold=bold, align=align, spacing=280,
                                                before=15, after=15, keep=not i or (together and i < len(rows))))
                self.body.append("</w:tc>")
            self.body.append("</w:tr>")
        self.body.append("</w:tbl>")

    def render(self, items, links):
        first = bool(items and items[0].kind == "title")
        if first or self.fmt.key != "general":
            self.title(items[0].label if first else self.fmt.name)
        self.outline(links)
        sections = 0
        for b in items[int(first):]:
            if b.kind == "title":
                self.title(b.label)
            elif b.kind == "section":
                if b.level == 2:
                    sections += 1
                self.heading(b, self.fmt.key == "slides" and sections > 1 and b.level == 2)
            elif b.kind == "rows":
                self.table(md.blocks(b.label)[0], b.part)
            elif b.kind == "code":
                self.code(b.data[1])
            elif b.kind == "paragraph":
                self.text(b)
            elif b.kind == "prose":
                self.prose(b.data)
            elif b.anchor:
                self.body.append(self.paragraph(b.label, style="Caption", mark=b.anchor, size=19, color=self.fmt.accent,
                                                keep=True, before=100, after=55, spacing=275))
        m = self.margin
        self.body.append(f'<w:sectPr><w:pgSz w:w="{PAGE}" w:h="16838"/><w:pgMar w:top="{m}" w:bottom="{m}" '
                         f'w:left="{m}" w:right="{m}" w:header="580" w:footer="580" w:gutter="0"/></w:sectPr>')
        return f'<w:document xmlns:w="{W}"><w:body>' + "".join(self.body) + "</w:body></w:document>"


def build(items, links, fmt):
    doc = Document(fmt)
    content = doc.render(items, links)
    types = {"document": "document.main", "styles": "styles", "numbering": "numbering"}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", f'<Types xmlns="{NS}package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         + "".join(f'<Override PartName="/word/{name}.xml" ContentType="{TYPE}{typ}+xml"/>'
                                   for name, typ in types.items()) + "</Types>")
        package.writestr("_rels/.rels", f'<Relationships xmlns="{NS}package/2006/relationships"><Relationship Id="rId1" '
                         f'Type="{REL}officeDocument" Target="word/document.xml"/></Relationships>')
        package.writestr("word/_rels/document.xml.rels", f'<Relationships xmlns="{NS}package/2006/relationships">'
                         + "".join(f'<Relationship Id="rId{i}" Type="{REL}{name}" Target="{name}.xml"/>'
                                   for i, name in enumerate(("styles", "numbering"), 1)) + "</Relationships>")
        package.writestr("word/document.xml", content)
        package.writestr("word/styles.xml", styles(fmt))
        package.writestr("word/numbering.xml", numbering(doc.lists, fmt))
    return out.getvalue()
