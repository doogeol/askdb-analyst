"""A synthetic technical specification as a PDF, written as content streams by hand (no reportlab).

`build(path, ...)` writes it and returns the truth the parser is checked against. Laid out like a
VESA standard: a header and a footer with the page number, a rotated licence watermark, a contents
page, numbered headings four levels deep (larger, bold), a twelve-step procedure that crosses a page
break, a three-column register table of 60 rows that crosses pages and repeats its header row (one
row is a range, one holds a password), a figure drawn with lines and words and a caption, and an
Acronyms section. Variants: without bookmarks, without the contents page, prose only, encrypted.
Standard Helvetica needs no font file.
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from pypdf import PdfWriter
from pypdf.constants import PageLabelStyle
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

WIDTH, HEIGHT = 612, 792
TOP, BOTTOM, LEFT = 724, 66, 72
HEADER = "VESA Embedded DisplayPort (eDP) Standard Version 1.5"
FOOTER = "VESA Confidential"
WATERMARK = "Licensed to ACME Display Corp"
TRAP = "3.3 V supply is required for the panel logic and it is applied before the backlight."
SIZES = {1: 16, 2: 14, 3: 12, 4: 11}
FILLER = ("the source device sink panel receiver link lane rate main stream attribute field "
          "value bit register controller transmitter state when after before shall should may "
          "each frame line pixel clock data symbol timing interval period display port "
          "configuration capability status reports indicates enables defines").split()
for _taken in ("symbol", "lock"):  # the words of step 9 stay its own
    if _taken in FILLER:
        FILLER.remove(_taken)

STEPS = [
    "The source asserts HPD detection and reads the receiver capability field at 00000h.",
    "The source writes the link rate to LINK_BW_SET and the lane count to LANE_COUNT_SET.",
    "The source sets the downspread control and the main link channel coding field.",
    "The source writes training pattern 1 to TRAINING_PATTERN_SET with scrambling disabled.",
    "The source transmits training pattern 1 on every lane at the lowest drive setting.",
    "The sink reports clock recovery done per lane in the LANE0_1_STATUS register field.",
    "The source repeats the drive change up to five times when clock recovery fails.",
    "The source writes training pattern 2 and starts channel equalization on all lanes.",
    "The source adjusts the pre-emphasis level as requested until symbol lock is achieved.",
    "The sink reports interlane alignment done in the LANE_ALIGN_STATUS_UPDATED register.",
    "The source writes 00h to TRAINING_PATTERN_SET to end the training sequence.",
    "The source starts the normal video stream and keeps polling the link status field.",
]


def esc(text: str) -> bytes:
    out = bytearray()
    for byte in text.encode("cp1252"):
        if byte in b"()\\":
            out += b"\\" + bytes([byte])
        elif byte > 126:
            out += b"\\%03o" % byte
        else:
            out.append(byte)
    return bytes(out)


class Page:
    def __init__(self):
        self.ops: list[bytes] = []

    def text(self, x: float, y: float, words: str, size: float = 10, bold: bool = False) -> None:
        font = b"F2" if bold else b"F1"
        self.ops.append(b"BT /%s %g Tf %g %g Td (%s) Tj ET" % (font, size, x, y, esc(words)))

    def rotated(self, x: float, y: float, words: str, size: float, degrees: float) -> None:
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        self.ops.append(b"BT /F1 %g Tf %.4f %.4f %.4f %.4f %g %g Tm (%s) Tj ET"
                        % (size, c, s, -s, c, x, y, esc(words)))

    def box(self, x: float, y: float, w: float, h: float) -> None:
        self.ops.append(b"%g %g %g %g re S" % (x, y, w, h))

    def line(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.ops.append(b"%g %g m %g %g l S" % (x0, y0, x1, y1))


def prose(rng: random.Random, n: int) -> list[str]:
    lines = []
    for _ in range(n):
        words = []
        while len(" ".join(words)) < 78:
            words.append(rng.choice(FILLER))
        lines.append((" ".join(words)).capitalize() + ".")
    return lines


def register_rows() -> list[tuple[str, str, str, list[str]]]:
    """(address, name, description, continuation lines of the description) — 60 rows."""
    rows = [("00000h", "DPCD_REV", "DPCD revision number", []),
            ("00100h", "LINK_BW_SET", "Main link bandwidth setting", []),
            ("00101h", "LANE_COUNT_SET", "Main link lane count", ["Bits 4:0 hold the lane count."]),
            ("00102h", "TRAINING_PATTERN_SET", "Training pattern select", ["Bits 1:0 select the pattern."])]
    names = ["SET_POWER", "EDP_CONFIGURATION_SET", "PANEL_SELF_REFRESH", "BACKLIGHT_MODE_SET",
             "ALPM_CONFIGURATION", "PSR_STATUS", "FRAME_RATE_CONTROL", "PANEL_POWER_STATE"]
    for i in range(len(rows), 58):
        address = f"{0x600 + i - 4:05X}h"
        name = names[i - 4] if i - 4 < len(names) else f"VENDOR_FIELD_{i:02d}"
        description = "Debug access password=hunter2 factory test" if i == 30 else f"Control field number {i} for the sink"
        more = [f"Bits 7:4 of field {i} are reserved and read as zero."] if i % 5 == 0 else []
        rows.append((address, name, description, more))
    rows.append(("00700h–0070Fh", "SINK_RESERVED", "Reserved for the sink", []))
    rows.append(("00710h", "LAST_FIELD", "Last field of the map", []))
    return rows


def outline_spec(chapters: int, filler: int) -> list[tuple]:
    """The flow of the document: ("h", level, number, title) | ("p", text) | ("steps",) |
    ("table",) | ("figure",) | ("acronyms",)."""
    rng = random.Random(7)
    items: list[tuple] = []

    def h(number: str, title: str):
        items.append(("h", number.count(".") + 1, number, title))

    def para(n: int = filler):
        items.extend(("p", line) for line in prose(rng, n))

    h("1", "Introduction"); para()
    h("1.1", "Scope"); para()
    items.append(("p", TRAP))
    para(4)
    h("1.2", "Acronyms"); items.append(("acronyms",))
    h("2", "Overview"); para()
    h("2.1", "Architecture"); para()
    h("2.2", "Power"); para()
    h("3", "Link Layer"); para(4)
    for k, title in enumerate(["Link Rates", "Lane Count", "Scrambling", "Channel Coding"], 1):
        h(f"3.{k}", title); para()
    h("3.5", "Link Training"); para(4)
    h("3.5.1", "Training Overview"); para(4)
    h("3.5.1.1", "Clock Recovery"); para(6)
    items.append(("p", "The complete order of the writes is given in see Section 3.5.1.2 of this standard."))
    para(6)
    h("3.5.1.2", "Link Training Sequence"); items.append(("steps",)); para()
    h("3.5.1.3", "Training Failure"); para()
    h("3.5.2", "Fast Link Training"); para()
    h("4", "DPCD Registers"); para(4)
    h("4.1", "Register Map"); para(3); items.append(("table",)); para(4)
    h("4.2", "Register Access"); para()
    h("5", "Timing"); para(4)
    h("5.1", "Panel Power Sequence"); para(4)
    items.append(("p", "The order of the supply and signal edges is shown in Figure 5-1 below."))
    items.append(("figure",)); para(4)
    h("5.2", "Backlight Timing"); para()
    for c in range(6, chapters + 1):
        h(str(c), f"Extension Chapter {c}"); para(4)
        for s in range(1, 5):
            h(f"{c}.{s}", f"Extension Topic {c} {s}"); para()
            for t in range(1, 4):
                h(f"{c}.{s}.{t}", f"Extension Detail {c} {s} {t}"); para()
    return items


class Layout:
    def __init__(self, structure: bool):
        self.pages: list[Page] = []
        self.y = 0.0
        self.structure = structure
        self.headings: list[dict] = []  # number, title, level, page (0-based body index)
        self.table_header_again = None
        self.new_page()

    def new_page(self) -> None:
        self.pages.append(Page())
        self.y = TOP
        if self.table_header_again:
            self.table_header_again()

    def need(self, height: float) -> None:
        if self.y - height < BOTTOM:
            self.new_page()

    def write(self, text: str, x: float = LEFT, size: float = 10, bold: bool = False, step: float = 14) -> None:
        self.need(step)
        self.pages[-1].text(x, self.y, text, size, bold)
        self.y -= step


def flow(layout: Layout, items: list[tuple]) -> None:
    for item in items:
        kind = item[0]
        if kind == "h":
            _, level, number, title = item
            layout.need(40)
            layout.y -= 6
            text = f"{number} {title}"
            if layout.structure:
                layout.write(text, size=SIZES[level], bold=True, step=SIZES[level] + 8)
            else:
                layout.write(title + ".", step=14)
            layout.headings.append({"number": number, "title": title, "level": level,
                                    "page": len(layout.pages) - 1})
        elif kind == "p":
            layout.write(item[1])
        elif kind == "acronyms":
            for abbr, meaning in [("ALPM", "Advanced Link Power Management"), ("AUX", "Auxiliary Channel"),
                                  ("DPCD", "DisplayPort Configuration Data"), ("HPD", "Hot Plug Detect"),
                                  ("PSR", "Panel Self Refresh")]:
                layout.need(14)
                layout.pages[-1].text(LEFT, layout.y, abbr)
                layout.pages[-1].text(LEFT + 80, layout.y, meaning)
                layout.y -= 14
        elif kind == "steps":
            # start low on the page so that the procedure crosses a page break
            while layout.y > BOTTOM + 14 * 10:
                layout.write(prose(random.Random(int(layout.y)), 1)[0])
            layout.write("The source and the sink perform the following steps in this order:")
            for n, text in enumerate(STEPS, 1):
                head, _, rest = text.partition(" the ")
                layout.write(f"{n}. {head} the" if rest else f"{n}. {text}")
                if rest:
                    layout.write(rest, x=LEFT + 18)
        elif kind == "table":
            columns = (LEFT, LEFT + 78, LEFT + 260)

            def header() -> None:
                for x, word in zip(columns, ("Address", "Name", "Description")):
                    layout.pages[-1].text(x, layout.y, word, bold=True)
                layout.y -= 16

            layout.write("Table 4-1: DPCD Address Map", bold=True)
            header()
            layout.table_header_again = header
            for address, name, description, more in register_rows():
                layout.need(14 * (1 + len(more)))
                for x, word in zip(columns, (address, name, description)):
                    layout.pages[-1].text(x, layout.y, word)
                layout.y -= 14
                for line in more:
                    layout.pages[-1].text(columns[2], layout.y, line)
                    layout.y -= 14
            layout.table_header_again = None
        elif kind == "figure":
            layout.need(150)
            page, top = layout.pages[-1], layout.y
            for k, (label, x) in enumerate([("Panel VDD", 90), ("HPD", 230), ("AUX_CH", 330), ("T3", 450)]):
                page.box(x - 8, top - 60 - 20 * (k % 2), 80, 30)
                page.text(x, top - 48 - 20 * (k % 2), label, size=9)
            page.line(LEFT, top - 110, 520, top - 110)
            page.text(150, top - 125, "T1", size=8)
            page.text(380, top - 125, "T12", size=8)
            layout.y = top - 145
            layout.write("Figure 5-1: Panel Power Sequencing Timing", bold=True)


def build(path: Path, *, outline: bool = True, toc: bool = True, structure: bool = True,
          chapters: int = 5, filler: int = 100, encrypt: str | None = None) -> dict:
    """Write the PDF; return {"sections": [{number, title, level, page (1-based physical),
    label}], "pages": n, "front": n}."""
    layout = Layout(structure)
    flow(layout, outline_spec(chapters, filler))
    if not structure:
        toc = outline = False
    body = layout.pages
    toc_lines = len(layout.headings) if toc else 0
    front_count = 1 + (math.ceil(toc_lines / 44) if toc else 0)
    front = [Page() for _ in range(front_count)]
    front[0].text(LEFT, 600, "Embedded DisplayPort, the standard", size=20, bold=True)
    front[0].text(LEFT, 570, "Version 1.5, synthetic test copy", size=12)
    if toc:
        y, at = TOP, 1
        front[at].text(LEFT, y + 10, "Table of Contents", size=14, bold=True)
        y -= 14
        for item in layout.headings:
            if y < BOTTOM:
                at, y = at + 1, TOP
            indent = 12 * (item["level"] - 1)
            words = f"{item['number']} {item['title']}"
            dots = "." * max(3, int((440 - indent - len(words) * 5) / 2.8))
            front[at].text(LEFT + indent, y, f"{words} {dots} {item['page'] + 1}")
            y -= 14
    writer = PdfWriter()
    fonts = DictionaryObject({
        NameObject("/F1"): writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"), NameObject("/Encoding"): NameObject("/WinAnsiEncoding")})),
        NameObject("/F2"): writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica-Bold"), NameObject("/Encoding"): NameObject("/WinAnsiEncoding")}))})
    resources = writer._add_object(DictionaryObject({NameObject("/Font"): fonts}))
    everything = front + body
    for number, page in enumerate(everything, 1):
        if number > front_count:
            label = str(number - front_count)
            page.text(LEFT, 760, HEADER, size=8)
            page.text(LEFT, 36, FOOTER, size=8)
            page.text(500, 36, f"Page {label}", size=8)
            page.rotated(150, 250, WATERMARK, 34, 40)
        stream = DecodedStreamObject()
        stream.set_data(b"\n".join(page.ops))
        made = writer.add_blank_page(WIDTH, HEIGHT)
        made[NameObject("/Contents")] = writer._add_object(stream)
        made[NameObject("/Resources")] = resources
    writer.set_page_label(0, front_count - 1, style=PageLabelStyle.LOWERCASE_ROMAN)
    writer.set_page_label(front_count, len(everything) - 1, style=PageLabelStyle.DECIMAL, start=1)
    truth = []
    parents: dict[int, object] = {}
    for item in layout.headings:
        physical = item["page"] + front_count + 1
        truth.append({**item, "page": physical, "label": str(item["page"] + 1)})
        if outline:
            mark = writer.add_outline_item(title=f"{item['number']} {item['title']}", page_number=physical - 1,
                                           parent=parents.get(item["level"] - 1))
            parents[item["level"]] = mark
    if encrypt:
        writer.encrypt(encrypt, algorithm="AES-128")
    path = Path(path)
    with path.open("wb") as out:
        writer.write(out)
    return {"sections": truth, "pages": len(everything), "front": front_count}


