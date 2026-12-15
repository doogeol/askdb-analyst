"""A synthetic spec with register/sequence relations (docs/design-spec-relations.md §9.1), drawn with
the page writer of specpdf.py (which this file does not change).

Capability 00070h (bit 0 FOO_CAP, 7:1 reserved), revision 00071h, control 00170h (FOO_ENABLE valid
only when FOO_CAP = 1; BAR_ENABLE eDP v1.4 or higher and not with FOO_ENABLE; FOO_MODE 3:2 with
values and Reserved), a register with overlapping bits, a too wide value and an ambiguous sentence,
a range row, and a status table with a separate Bits column and other header words (02070h:
FOO_ACTIVE RO, FOO_ERROR W1C). Procedures "Link Training Sequence" (4 steps) and "FOO Entry"
(8 steps: read the capability, a conditional write, a 200 us wait, a 10 ms poll with an otherwise,
a T3 wait, a write to an RO field, a name no table has), after "after completing Link Training".
"""
from __future__ import annotations

from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import specpdf
from specpdf import BOTTOM, HEADER, LEFT, TOP, Page, prose

DEF, RW = LEFT + 78, LEFT + 330  # columns of the Address | Definition | Read/Write tables
STATUS = (LEFT, LEFT + 58, LEFT + 98, LEFT + 258, LEFT + 308)  # Offset | Bits | Field | Access | Description

FOO_STEPS = [
    "The Source reads FOO_CAP in register 00070h.",
    "If FOO_CAP = 1, the Source writes 1 to FOO_ENABLE.",
    "The Source waits at least 200 us.",
    "The Source polls FOO_ACTIVE until it is 1 within 10 ms, otherwise the Source clears FOO_ENABLE.",
    "The Source writes 01b to FOO_MODE.",
    "The Source waits for T3 before it sends video.",
    "The Source writes 1 to FOO_ACTIVE.",
    "The Source writes 1 to GHOST_ENABLE.",
]
LT_STEPS = ["The Source writes the link rate to LINK_RATE_SET.", "The Source writes 01h to TRAINING_SET.",
            "The Source reads LINK_RATE_SET to confirm the rate.", "The Source writes 00h to TRAINING_SET."]


def registers(cycle: bool, tweak: bool) -> list[tuple]:
    """(caption, [(address, name, access, [definition lines])]) of the two definition-cell tables."""
    cap = ["Bit 0 = FOO_CAP", "0 = FOO not supported", "1 = FOO supported", "Bits 7:1 = RESERVED"]
    if cycle:
        cap.insert(3, "Valid only when BAR_ENABLE = 1.")
    control = [
        ("00170h", "FOO_CONFIGURATION", "Read/Write", [
            "Bit 0 = FOO_ENABLE", "Valid only when FOO_CAP = 1.",
            "Bit 1 = BAR_ENABLE", "Supported in eDP v1.4 or higher.",
            "Shall not be set simultaneously with FOO_ENABLE.",
            "Bits 3:2 = FOO_MODE", "00b = Normal mode", "01b = Fast mode", "All other values = Reserved",
            "Bits 7:4 = RESERVED"]),
        ("00171h", "BAZ_CONTROL", "Read/Write", [
            "Bits 3:0 = BAZ_LEVEL", "Bits 2:1 = BAZ_TRIM",
            "Bits 5:4 = QUX_SEL", "100b = Too wide for two bits",
            "Bit 7 = BAZ_ENABLE", "Shall be ignored when FOO_ENABLE or FOO_CAP is cleared."]),
        ("00700h–0070Fh", "SINK_RESERVED", "Read Only", ["Reserved for the sink."]),
        ("00710h", "LINK_RATE_SET", "Read/Write", ["Bits 7:0 = LINK_RATE"]),
        ("00711h", "TRAINING_SET", "Read/Write", ["Bits 1:0 = TRAINING_PATTERN"]),
    ]
    if tweak:
        control[0][3][1] = "Valid only when FOO_CAP = 1 (see the capability table)."
    return [("Table 2-1: Capability Registers", [
        ("00070h", "FOO_CAPABILITY", "Read Only", cap),
        ("00071h", "EDP_REVISION", "Read Only", ["Bits 7:0 = EDP_DPCD_REV", "03h = eDP v1.4", "04h = eDP v1.5"])]),
        ("Table 2-2: Control Registers", control)]


class Book:
    def __init__(self):
        self.pages = [Page()]
        self.y = TOP
        self.marks: list[tuple[str, int, int]] = []  # title, page index, level

    def need(self, height: float) -> None:
        if self.y - height < BOTTOM:
            self.pages.append(Page())
            self.y = TOP

    def put(self, spans, step: float = 14) -> None:
        self.need(step)
        for x, text, size, bold in spans:
            self.pages[-1].text(x, self.y, text, size, bold)
        self.y -= step

    def heading(self, number: str, title: str) -> None:
        level = number.count(".") + 1
        self.need(40)
        self.y -= 6
        self.marks.append((f"{number} {title}", len(self.pages) - 1, level))
        self.put([(LEFT, f"{number} {title}", {1: 16, 2: 14, 3: 12}[level], True)], step=22)

    def text(self, line: str, x: float = LEFT) -> None:
        self.put([(x, line, 10, False)])


def build(path: Path, *, cycle: bool = False, tweak: bool = False) -> dict:
    book = Book()
    book.heading("1", "Introduction")
    for line in prose(__import__("random").Random(3), 12):
        book.text(line)
    book.heading("2", "Registers")
    for k, (caption, rows) in enumerate(registers(cycle, tweak), 1):
        book.heading(f"2.{k}", caption.split(": ")[1])
        book.text("The fields of these registers are defined below.")
        book.put([(LEFT, caption, 10, True)])
        book.put([(LEFT, "Address", 10, True), (DEF, "Definition", 10, True), (RW, "Read/Write", 10, True)], 16)
        for address, name, access, lines in rows:
            book.need(14 * (1 + len(lines)))
            book.put([(LEFT, address, 10, False), (DEF, name, 10, False), (RW, access, 10, False)])
            for line in lines:
                book.text(line, DEF)
        book.text("Registers not listed here are reserved for future use by this standard.")
    book.heading("2.3", "Status Registers")
    book.text("The status fields report the state of the features.")
    book.put([(LEFT, "Table 2-3: Status Registers", 10, True)])
    book.put([(x, word, 10, True) for x, word in zip(STATUS, ("Offset", "Bits", "Field", "Access", "Description"))], 16)
    for row in (("02070h", "0", "FOO_ACTIVE", "RO", "Indicates the status of FOO_ENABLE."),
                ("02070h", "1", "FOO_ERROR", "W1C", "Set when FOO fails. Write 1 to clear.")):
        book.put([(x, word, 10, False) for x, word in zip(STATUS, row)])
    book.text("Writing to a read-only field has no effect on the sink device.")
    book.heading("3", "Link Layer")
    book.heading("3.1", "Link Training Sequence")
    book.text("The Source and the Sink train the link in this order:")
    for n, step in enumerate(LT_STEPS, 1):
        book.text(f"{n}. {step}")
    book.text("The link is trained when the last step is complete.")
    book.heading("4", "FOO Feature")
    book.heading("4.1", "FOO Entry")
    book.text("The FOO Entry sequence shall start after completing Link Training (Section 3.1).")
    book.text("The steps are:")
    for n, step in enumerate(FOO_STEPS, 1):
        book.text(f"{n}. {step}")
    book.text("The sequence ends when FOO is active.")
    for line in prose(__import__("random").Random(4), 8):
        book.text(line)

    writer = PdfWriter()
    font = {name: writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject(base), NameObject("/Encoding"): NameObject("/WinAnsiEncoding")}))
        for name, base in (("/F1", "/Helvetica"), ("/F2", "/Helvetica-Bold"))}
    resources = writer._add_object(DictionaryObject({NameObject("/Font"): DictionaryObject(
        {NameObject(k): v for k, v in font.items()})}))
    for number, page in enumerate(book.pages, 1):
        page.text(LEFT, 760, HEADER, size=8)
        page.text(500, 36, f"Page {number}", size=8)
        stream = DecodedStreamObject()
        stream.set_data(b"\n".join(page.ops))
        made = writer.add_blank_page(specpdf.WIDTH, specpdf.HEIGHT)
        made[NameObject("/Contents")] = writer._add_object(stream)
        made[NameObject("/Resources")] = resources
    parents: dict[int, object] = {}
    for title, page, level in book.marks:
        parents[level] = writer.add_outline_item(title=title, page_number=page, parent=parents.get(level - 1))
    with Path(path).open("wb") as out:
        writer.write(out)
    return {"pages": len(book.pages)}
