"""Read the merge coordinates missing from openpyxl's streaming rows.

A merged amount is still one amount. Repeat only vertical text labels in the body,
only on occupied rows, and never fill neighbouring blanks outside an explicit range.
"""
from __future__ import annotations

import itertools
import re
from xml.parsers import expat

MAX_MERGES = 50_000
MAX_HEAD = 8
MAX_WIDTH = 16_384
MAX_LABEL = 512


def ranges(book, sheet):
    """Worksheet XML is streamed without building a cell tree. Coordinates are 0-based, inclusive."""
    from openpyxl.utils.cell import range_boundaries

    found = []

    def reject(*args):
        raise ValueError("스프레드시트에 사용할 수 없는 XML 선언이 있습니다.")

    def start(name, attrs):
        if name.rsplit("}", 1)[-1] != "mergeCell":
            return
        ref = attrs.get("ref", "")
        if not re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}:[A-Za-z]{1,3}[1-9]\d{0,6}", ref):
            return
        left, top, right, bottom = range_boundaries(ref)
        if left <= right <= MAX_WIDTH and top <= bottom <= 1_048_576:
            if len(found) >= MAX_MERGES:
                raise ValueError("시트 하나의 병합 범위가 50,000개를 초과합니다.")
            found.append((top - 1, left - 1, bottom - 1, right - 1))

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = reject
    parser.StartElementHandler = start
    with book._archive.open(sheet._worksheet_path) as stream:
        while part := stream.read(128 * 1024):
            parser.Parse(part, False)
    parser.Parse(b"", True)
    return sorted(found)


def label(value):
    """Do not propagate numbers stored as text, formatted amounts, or formula results of numeric type."""
    return (isinstance(value, str) and 0 < len(value.strip()) <= MAX_LABEL
            and any(c.isalpha() for c in value) and not re.fullmatch(r"[-+.,\d\s%₩$€()]+(?:원|개|명|건)?", value.strip()))


def headers(top, spans, width):
    """Flatten only tiers supported by an explicit header merge and child labels."""
    head = [list(row) + [None] * (width - len(row)) for row in top]
    last = 0
    room = MAX_HEAD * width
    textual = [all(x is None or label(x) for x in row) for row in head]
    for r, left, bottom, right in spans:
        if r > last or r >= len(head):
            break
        if left >= width or bottom >= len(head) or right >= width:
            continue
        room -= right - left + 1
        if room < 0:
            raise ValueError("머리글 병합 범위가 너무 많이 겹칩니다.")
        value = head[r][left]
        if value is None or not str(value).strip():
            continue
        if bottom > last and bottom < MAX_HEAD:
            # A vertical header ends on the last tier. Never consume a row of numeric observations.
            if all(textual[last + 1:bottom + 1]):
                last = bottom
        if right > left:
            if bottom + 1 < len(head) and bottom + 1 < MAX_HEAD:
                below = head[bottom + 1]
                children = below[left:right + 1]
                if textual[bottom + 1] and sum(label(x) for x in children) >= 2:
                    last = max(last, bottom + 1)
            if len(str(value)) <= MAX_LABEL:
                for c in range(left + 1, right + 1):
                    if head[r][c] is None:
                        head[r][c] = value
    columns = []
    used = set()
    for c in range(width):
        parts = []
        for row in head[:last + 1]:
            text = str(row[c]).strip() if row[c] is not None else ""
            if text and (not parts or text != parts[-1]):
                parts.append(text)
        base = " / ".join(parts) or f"column_{c + 1}"
        name = base
        suffix = c + 1
        while name.casefold() in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name.casefold())
        columns.append(name)
    return columns, last + 1


def read(sheet, spans):
    rows = sheet.iter_rows(values_only=True)
    top = list(itertools.islice(rows, MAX_HEAD if spans else 1))
    if not top or not top[0]:
        return [], 0, iter(())
    width = max(map(len, top))
    columns, depth = headers(top, spans, width)
    starts = {}
    for first, left, bottom, right in spans:
        if first >= depth and bottom > first and left == right and left < width:
            starts.setdefault(first, []).append((left, bottom))

    def body():
        carried = {}
        for r, values in enumerate(itertools.chain(top[depth:], rows), depth):
            if not any(v is not None for v in values):
                continue
            row = list(values) if carried or r in starts else values
            if carried:
                for c, (end, value) in list(carried.items()):
                    if r > end or c >= len(row) or row[c] is not None:
                        del carried[c]
                    else:
                        row[c] = value
            for c, end in starts.get(r, ()):
                if c < len(row) and label(row[c]):
                    carried[c] = (end, row[c])
            yield r + 1, row

    return columns, depth, body()
