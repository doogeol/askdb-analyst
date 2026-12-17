"""The dashboard grid engine (design-dash-grid §2): 12 columns of rects `[x, y, w, h]`, pure and kind-free.

`items` is a map id -> [x, y, w, h]. No function changes its input; each returns new maps with new lists.
Every loop over ids runs over an explicitly sorted list. `askdb/static/dashlayout.js` is the twin: the
same inputs give the same JSON (compare with sorted keys: only the key order of a returned map may differ).

Readings of the design:
- `settle` step 2 runs when no stored entry is left, also with no card at all (then `changed` is true).
- `settle` step 7 compacts whenever `changed` is true at that point and `compact` is on (the step-4 re-flow too).
- "Integer" means `type(v) is int`; a legacy `w` counts as valid only as an int too (a JSON 3.0 does not).
- `resize_from` and `move_to` read the rect of `id` from `items`; `fit_rows` takes an integer `px >= 0`.
- `flow_pack` with a `w` above 12 cuts it to 12; `sweep` and `compact` assume integer rects.
"""
from __future__ import annotations

COLS, ROW, GAP = 12, 40, 16
MIN_W, MIN_H, MAX_H, MAX_Y = 2, 2, 24, 1000
WIDTHS = (3, 4, 6, 8, 12)
LEGACY_W = {2: 3, 3: 3, 4: 4, 5: 6, 6: 6, 7: 8, 8: 8, 9: 8, 10: 12, 11: 12, 12: 12}
DEFAULT = (6, 6)


def overlaps(a, b) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def reading_order(items: dict) -> list[str]:
    return sorted(items, key=lambda i: (items[i][1], items[i][0], i))


def valid(items: dict) -> bool:
    for x, y, w, h in items.values():
        if not (MIN_W <= w <= COLS and MIN_H <= h <= MAX_H and x >= 0 and x + w <= COLS and y >= 0 and y + h <= MAX_Y):
            return False
    ids = sorted(items)
    return not any(overlaps(items[a], items[b]) for n, a in enumerate(ids) for b in ids[n + 1:])


def legacy_w(w: int) -> int:
    return LEGACY_W[min(COLS, max(MIN_W, w))]


def legacy_h(h: int) -> int:
    return min(6, max(1, (h + 1) // 2))


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def fit_rows(px: int) -> int:
    return max(1, (px + GAP + 55) // 56)


def _copy(items: dict) -> dict:
    return {i: list(r) for i, r in items.items()}


def flow_pack(order: list, sizes: dict) -> dict:
    """CSS Grid sparse `grid-auto-flow: row` in 12 columns; the cursor never goes back."""
    cx, cy, out = 0, 0, {}
    for i in order:
        w, h = min(COLS, sizes[i][0]), sizes[i][1]
        while True:
            while cx + w <= COLS and any(overlaps([cx, cy, w, h], r) for r in out.values()):
                cx += 1
            if cx + w <= COLS:
                break
            cy, cx = cy + 1, 0
        out[i] = [cx, cy, w, h]
    return out


def first_free(items: dict, w: int, h: int) -> list[int]:
    rects = [items[i] for i in sorted(items)]
    bottom = max((r[1] + r[3] for r in rects), default=0)
    for y in range(bottom + 1):
        for x in range(COLS - w + 1):
            if not any(overlaps([x, y, w, h], r) for r in rects):
                return [x, y]
    return [0, bottom]


def sweep(items: dict, first, pin: bool) -> dict:
    """One pass that leaves no overlap; items only move down. `first` wins a tie (or never moves with `pin`)."""
    ids = sorted(items, key=lambda i: (items[i][1], items[i][0], i))
    if first is not None and pin:
        ids = [first] + [i for i in ids if i != first]
    elif first is not None:
        ids = sorted(items, key=lambda i: (items[i][1], 0 if i == first else 1, items[i][0], i))
    placed, out = [], {}
    for i in ids:
        r = list(items[i])
        while True:
            hits = [c for c in placed if overlaps(c, r)]
            if not hits:
                break
            r[1] = max(c[1] + c[3] for c in hits)
        placed.append(r)
        out[i] = r
    return out


def compact(items: dict) -> dict:
    """Every card up as far as the ones above it allow. Vertical only; `items` has no overlap."""
    placed, out = [], {}
    for i in reading_order(items):
        r = list(items[i])
        r[1] = max([0] + [c[1] + c[3] for c in placed if c[0] < r[0] + r[2] and r[0] < c[0] + c[2]])
        placed.append(r)
        out[i] = r
    return out


def _tidy(items: dict, flag: bool) -> dict:
    return compact(items) if flag else items


def move_to(items: dict, id: str, x: int, y: int, compact: bool) -> dict:
    out = _copy(items)
    r = out[id]
    r[0], r[1] = clamp(x, 0, COLS - r[2]), clamp(y, 0, MAX_Y - r[3])
    return _tidy(sweep(out, id, False), compact)


def resize_from(items: dict, id: str, handle: str, dx: int, dy: int, limits: dict, compact: bool) -> dict:
    out = _copy(items)
    x0, y0, w0, h0 = items[id]
    r = out[id]
    if "e" in handle:
        r[2] = clamp(w0 + dx, limits["minW"], min(limits["maxW"], COLS - x0))
    if "w" in handle:
        right = x0 + w0
        r[2] = clamp(w0 - dx, limits["minW"], min(limits["maxW"], right))
        r[0] = right - r[2]
    if "s" in handle:
        r[3] = clamp(h0 + dy, limits["minH"], min(limits["maxH"], MAX_Y - y0))
    if "n" in handle:
        bottom = y0 + h0
        r[3] = clamp(h0 - dy, limits["minH"], min(limits["maxH"], bottom))
        r[1] = bottom - r[3]
    return _tidy(sweep(out, id, True), compact)


def auto_arrange(items: dict, order: list, sizes: dict, compact: bool) -> dict:
    return _tidy(flow_pack(order, sizes), compact)


# --- settle: any file, whatever an older app or a hand left in it, becomes a layout ----------------------

def _int(value) -> bool:
    return type(value) is int


def legacy_pair(card: dict) -> bool:
    """A legacy size as the previous release keeps it: w in 3, 4, 6, 8, 12 and h 1..6."""
    return _int(card.get("w")) and card["w"] in WIDTHS and _int(card.get("h")) and 1 <= card["h"] <= 6


def _stored(block) -> tuple[bool, dict]:
    """(compact, the usable entries of a stored block); a block that is not usable is `(False, {})`."""
    if not (isinstance(block, dict) and block.get("version") == 1 and _int(block["version"])
            and block.get("cols") == 12 and _int(block["cols"]) and isinstance(block.get("items"), dict)):
        return False, {}
    flag = block.get("compact")
    out = {}
    for i, r in block["items"].items():
        if (isinstance(r, list) and len(r) == 4 and all(_int(n) for n in r) and r[0] >= 0 and r[2] >= 1
                and r[0] + r[2] <= COLS and r[1] >= 0 and r[3] >= 1 and r[1] + r[3] <= MAX_Y):
            out[i] = list(r)
    return (flag if isinstance(flag, bool) else True), out


def settle(cards: list, block, trust: bool = False) -> dict:
    """`{compact, order, items, legacy, changed}`: `cards` in file order as `{id, w, h}` (raw values), `block` the
    raw `layout` value or None. Never raises. `legacy`: id -> [w, h] for the previous app to read."""
    flag, stored = _stored(block)
    ids = [c["id"] for c in cards]
    cards = {c["id"]: c for c in cards}
    items = {i: list(stored[i]) for i in ids if i in stored}
    changed = any(i not in cards for i in stored)
    size = {i: [c["w"], 2 * c["h"]] if legacy_pair(c) else list(DEFAULT) for i, c in cards.items()}

    def done(found: dict) -> dict:
        order = reading_order(found)
        return {"compact": flag, "order": order, "items": {i: found[i] for i in order}, "changed": changed,
                "legacy": {i: [legacy_w(found[i][2]), legacy_h(found[i][3])] for i in order}}

    if not items:  # 2. no layout yet: what CSS Grid made of the legacy sizes, in doubled rows
        legacy = {i: [c["w"], c["h"]] if legacy_pair(c) else [6, 3] for i, c in cards.items()}
        packed = flow_pack(ids, legacy)
        changed = True
        return done({i: [r[0], 2 * r[1], r[2], 2 * r[3]] for i, r in packed.items()})
    have = [i for i in ids if i in items]
    want = reading_order(items)
    if not trust:
        for i in have:  # 3. the previous app resized a card: only the dimension that moved is taken
            c, r = cards[i], items[i]
            if not legacy_pair(c):
                continue
            if c["w"] != legacy_w(r[2]):
                r[2] = c["w"]
                r[0] = min(r[0], COLS - r[2])
                changed = True
            if c["h"] != legacy_h(r[3]):
                r[3] = 2 * c["h"]
                changed = True
    if not trust and have != want:  # 4. the previous app reordered: everything flows again in the file's order
        items = flow_pack(ids, {i: items[i][2:] if i in items else size[i] for i in ids})
        changed = True
    else:
        for i in ids:  # 5. new cards go to the first free cell, at their legacy size
            if i not in items:
                items[i] = first_free(items, *size[i]) + size[i]
                changed = True
    for i in sorted(items):  # 6. clamp into the hard limits
        x, y, w, h = items[i]
        fixed = [min(x, COLS - clamp(w, MIN_W, COLS)), min(y, MAX_Y - clamp(h, MIN_H, MAX_H)),
                 clamp(w, MIN_W, COLS), clamp(h, MIN_H, MAX_H)]
        if fixed != items[i]:
            items[i], changed = fixed, True
    ordered = sorted(items)
    if any(overlaps(items[a], items[b]) for n, a in enumerate(ordered) for b in ordered[n + 1:]):  # 7. collisions
        items = sweep(items, None, False)
        changed = True
    return done(_tidy(items, changed and flag))
