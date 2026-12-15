"""The synthetic spec of docs/design-spec-trust.md §11: specpdf_rel.build (not changed) plus an
abbreviations section, a body line that disagrees with the table (FOO_ENABLE at bit 1), the older
v1.4 edition (FOO_ERROR is RO there) and a similar name (FOO_ENABLED). The additions are made by
patching what specpdf_rel.build reads (its register list and page writer) for the length of one call."""
from __future__ import annotations

from pathlib import Path

import specpdf_rel

LAST = "The sequence ends when FOO is active."


def build(path: Path, *, version: str = "1.5", extras: bool = True) -> dict:
    registers, book_class = specpdf_rel.registers, specpdf_rel.Book

    class Book(book_class):
        def text(self, line, x=specpdf_rel.LEFT):
            super().text(line, x)
            if extras and line == LAST:
                self.heading("5", "Abbreviations")
                for note in ("PSR: Panel Self Refresh", "FOO: Frame Output Offload",
                             "Panel Self Refresh (PSR) lets the panel keep the last frame."):
                    super().text(note)
                self.heading("5.1", "Notes")
                super().text("FOO_ENABLE is located at bit 1 of register 00170h.")
                super().text("The Source should poll FOO_ACTIVE before it sends video.")

        def put(self, spans, step=14):
            if version == "1.4":
                spans = [(x, "RO" if t == "W1C" else t, s, b) for x, t, s, b in spans]
            super().put(spans, step)

    def with_alias(cycle, tweak):
        tables = registers(cycle, tweak)
        if extras:
            caption, rows = tables[1]
            tables[1] = (caption, rows + [("00172h", "FOO_ALT_CONTROL", "Read/Write", ["Bit 0 = FOO_ENABLED"])])
        return tables

    specpdf_rel.registers, specpdf_rel.Book = with_alias, Book
    try:
        return specpdf_rel.build(path)
    finally:
        specpdf_rel.registers, specpdf_rel.Book = registers, book_class
