"""Text widths for slides without Office: how wide a line is, how a paragraph wraps, how tall it stands.

The deck is laid out once (askdb/slide_plan.py) and the .pptx writer, the PIL preview and the geometry checks all
use these numbers, so what is checked is what is written. A Korean-capable font found on this machine (맑은 고딕 on
Windows, Apple SD Gothic Neo on a Mac) is measured with Pillow; the East Asian width table of look.py is the floor:
the larger of the two counts, so an estimate errs on the wide side (PowerPoint on another PC may take a wider face).

Units: points for sizes and widths, inches for boxes (72 pt to the inch).
"""
from __future__ import annotations

import functools
import math
import os
import re
import unicodedata

from . import look

PT = 72.0
LINE = 1.2            # line height as a multiple of the size (PowerPoint's single spacing for these faces)

# Fonts with Hangul, regular and bold, then a monospace one: Windows first, then a Mac, then Linux.
_SANS = (
    ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
    ("/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc"),
    ("/System/Library/Fonts/Supplemental/AppleGothic.ttf", "/System/Library/Fonts/Supplemental/AppleGothic.ttf"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
)
_MONO = ("C:/Windows/Fonts/consola.ttf", "/System/Library/Fonts/Menlo.ttc",
         "/System/Library/Fonts/Supplemental/Courier New.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
_BOLD_INDEX = {"AppleSDGothicNeo.ttc": 6}   # the face index of the bold weight inside a collection


def font_path(bold: bool = False, mono: bool = False) -> tuple[str, int] | None:
    """(path, face index) of a font on this machine, or None."""
    if mono:
        for path in _MONO:
            if os.path.isfile(path):
                return path, 0
        return None
    for regular, heavy in _SANS:
        path = heavy if bold else regular
        if os.path.isfile(path):
            return path, (_BOLD_INDEX.get(os.path.basename(path), 0) if bold else 0)
    return None


@functools.lru_cache(maxsize=64)
def pil_font(size_px: int, bold: bool = False, mono: bool = False):
    """A Pillow font of `size_px` pixels, or None when Pillow or a font is missing."""
    found = font_path(bold, mono)
    if not found:
        return None
    try:
        from PIL import ImageFont

        return ImageFont.truetype(found[0], max(1, int(size_px)), index=found[1])
    except Exception:   # a font Pillow cannot open: the width table is used
        return None


def table_width(text: str, size: float, bold: bool = False, mono: bool = False) -> float:
    """Points, from the East Asian width table (look.json measure): wide characters one em."""
    return look.width(text, size, mono=mono, bold=bold)


@functools.lru_cache(maxsize=20000)
def width(text: str, size: float, bold: bool = False, mono: bool = False) -> float:
    """Points: the wider of the font's own advance (when a font is here) and the table estimate."""
    text = str(text)
    if not text:
        return 0.0
    estimate = table_width(text, size, bold, mono)
    font = pil_font(100, bold, mono)
    if font is None:
        return estimate
    try:
        measured = font.getlength(text) * size / 100
    except Exception:
        return estimate
    # Malgun Gothic's Latin is a little wider than Apple SD Gothic Neo's: 4 % more for the face we may not have.
    return max(estimate * .92, measured * 1.04)


_BREAK_AFTER = set(" \t/·,.;:)]}>-_|、，。")


def _pieces(text: str) -> list[str]:
    """Pieces a line may break between: a word with its trailing space; a Korean word (어절) stays whole while it
    fits (keep-all); Han and kana may break between characters."""
    out, cur = [], ""
    for c in text:
        cur += c
        if c in _BREAK_AFTER or (unicodedata.east_asian_width(c) in "WF" and not ("가" <= c <= "힣")):
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def wrap(text: str, most_pt: float, size: float, bold: bool = False, mono: bool = False) -> list[str]:
    """Lines no wider than `most_pt` points. Newlines break; a word longer than a line is cut by characters
    (a Korean long word too, as PowerPoint does). Never an empty list."""
    most_pt = max(most_pt, size)
    out: list[str] = []
    for part in str(text or "").split("\n"):
        line = ""
        for piece in _pieces(part):
            if line and width((line + piece).rstrip(), size, bold, mono) > most_pt:
                out.append(line.rstrip())
                line = piece.lstrip()
            else:
                line += piece
            while width(line.rstrip(), size, bold, mono) > most_pt and len(line) > 1:
                cut = len(line) - 1
                while cut > 1 and width(line[:cut], size, bold, mono) > most_pt:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return out or [""]


def lines_of(text: str, box_w_in: float, size: float, bold: bool = False, mono: bool = False, inset_in: float = 0) -> int:
    return len(wrap(text, (box_w_in - 2 * inset_in) * PT, size, bold, mono))


def height_in(lines: int, size: float, spacing: float = LINE, after_pt: float = 0) -> float:
    """Inches of `lines` lines at `size` points."""
    return (lines * size * spacing + after_pt) / PT


def fit_size(text: str, box_w_in: float, box_h_in: float, sizes, bold: bool = False, mono: bool = False,
             inset_in: float = 0) -> tuple[float, int]:
    """(size, lines): the largest of `sizes` at which `text` fits the box; the smallest when none does."""
    sizes = list(sizes)
    for size in sizes:
        count = lines_of(text, box_w_in, size, bold, mono, inset_in)
        if height_in(count, size) <= box_h_in - 2 * inset_in + 1e-6:
            return size, count
    return sizes[-1], lines_of(text, box_w_in, sizes[-1], bold, mono, inset_in)


def cut_to(text: str, most_pt: float, size: float, bold: bool = False) -> str:
    """One line no wider than `most_pt`, ending in "…" when cut."""
    text = " ".join(str(text).split())
    if width(text, size, bold) <= most_pt:
        return text
    while text and width(text + "…", size, bold) > most_pt:
        text = text[:-1]
    return text.rstrip() + "…"


_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


def is_number_text(text: str) -> bool:
    return bool(_NUMBER.fullmatch(str(text).strip()))


def contrast(a: str, b: str) -> float:
    """WCAG contrast of two 'RRGGBB' colours (look.contrast with or without '#')."""
    return look.contrast("#" + a.lstrip("#"), "#" + b.lstrip("#"))


def ceil_to(value: float, step: float) -> float:
    return math.ceil(value / step - 1e-9) * step
