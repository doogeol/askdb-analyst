# Dashboard grid: free placement, resize by edges and corners, fit to content (branch dash-grid)

Owner's request: "make the card sizes fit automatically, or let me resize by the edges or corner points, and make
positions movable too." This file is the CONTRACT for two implementers working in parallel (Python, JS). Where it
says "exactly", both sides must match to the bit. Base contract: `docs/dash-contract.md`.

## 0. Decisions in one table

| Topic | Decision |
|---|---|
| File version | Stays `"version": 2` (the previous app's `check_doc` calls any other value damaged). The new format's own version is `layout.version = 1`. Honest wording for release notes: "the file version could not change". |
| Units | 12 columns, row 40 px, gap 16 px. `h` rows are `56h - 16` px tall. Legacy `h = n` is exactly `2n` rows. |
| Truth | `doc["layout"]["items"]` is the truth. Card `w`/`h` (legacy) and the order of `doc["cards"]` are DERIVED on every write so the previous app shows a sane flow. |
| Hard limits (server, settle) | The same for every kind: `2 <= w <= 12`, `2 <= h <= 24`, `0 <= x`, `x + w <= 12`, `0 <= y`, `y + h <= 1000`. REFINES lead decision 4: per-kind limits cannot be hard, because every legacy size (any kind at 3 wide, 1 high) must stay valid and a slot changes kind when filled. |
| Per-kind limits | Client only: the floor and cap of the drag handles, the menu sizes, the fit (section 6). |
| `layout.order` | Written (reading order), NEVER read. Readers use the reading order of `items`. REFINES decision 1: one source of truth. |
| Old-app resize | Judged per dimension (only the changed one is taken). REFINES decision 3. |
| `compact` | A layout derived from a legacy file has `compact: false` and is never compacted by derivation (old dashboards look identical). A dashboard made by this app starts `true`. A valid block without the key: `true`. |
| New ids after save | PATCH answers `made: [{op: <index in the request>, id}]`. Cards are stored in reading order, so "the new ones are last" no longer holds. |
| Python engine | Knows no kinds. A card with no item takes `(card.w, 2 * card.h)` (set at creation from `dash_fs.SIZES`, unchanged), else 6x6. |

## 1. Stored shape

```
{"version": 2, "id", "title", "created", "note", "cards": [... in reading order, each with legacy w, h ...],
 "layout": {"version": 1, "cols": 12, "compact": true, "order": ["d…", …], "items": {"d…": [x, y, w, h], …}}}
```

- `items` keys are written in reading order (stable bytes). `[x, y, w, h]`: integers, 0-based `x`, `y`.
- Reading order = ids sorted by `(y, x, id)` ascending. Ids are ASCII; compare by code unit (Python `<`, JS `<`).
- Legacy values written on each card: `w = LEGACY_W[item.w]`, `h = min(6, max(1, (item.h + 1) // 2))`.

| item w | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `LEGACY_W` (nearest of 3,4,6,8,12; a tie takes the larger) | 3 | 3 | 4 | 6 | 6 | 8 | 8 | 8 | 12 | 12 | 12 |

- A card of an unknown `type`: its item is kept like any other; legacy `w`/`h` are written on it only when it already has a valid legacy pair (else the card is untouched).
- "Valid legacy pair": `w` in (3,4,6,8,12) and `h` an integer 1..6 (Python: `type(v) is int`).
- A legacy file (no block) is NOT rewritten on read. Any write (PATCH, pin, rename, move, duplicate, restore) writes the block.

## 2. The engine: `askdb/static/dashlayout.js` and `askdb/dash_layout.py`

Pure, no DOM, no I/O, no kinds. `items` is a map id -> `[x, y, w, h]`. No function mutates its input; each returns a
new map with new arrays. Every loop over ids runs over an explicitly sorted list (never dict/object order).

Constants (same names in both, upper case): `COLS = 12`, `ROW = 40`, `GAP = 16`, `MIN_W = 2`, `MIN_H = 2`, `MAX_H = 24`, `MAX_Y = 1000`, `WIDTHS = [3,4,6,8,12]`, `LEGACY_W` (table above), `DEFAULT = [6, 6]`.

| JS | Python | Meaning |
|---|---|---|
| `overlaps(a, b)` | `overlaps` | `a.x < b.x+b.w and b.x < a.x+a.w and a.y < b.y+b.h and b.y < a.y+a.h` |
| `readingOrder(items)` | `reading_order` | ids sorted by `(y, x, id)` |
| `valid(items)` | `valid` | every rect inside the hard limits and no two overlap |
| `legacyW(w)`, `legacyH(h)` | `legacy_w`, `legacy_h` | section 1 |
| `flowPack(order, sizes)` | `flow_pack` | 2.1 |
| `firstFree(items, w, h)` | `first_free` | 2.2 |
| `sweep(items, first, pin)` | `sweep` | 2.3 |
| `compact(items)` | `compact` | 2.4 |
| `moveTo(items, id, x, y, compact)` | `move_to` | 2.5 |
| `resizeFrom(items, id, handle, dx, dy, limits, compact)` | `resize_from` | 2.6 |
| `autoArrange(items, order, sizes, compact)` | `auto_arrange` | 2.7 |
| `fitRows(px)` | `fit_rows` | `max(1, ceil((px + 16) / 56))` (integer arithmetic: `(px + 16 + 55) // 56`, `px` an integer >= 0) |
| `settle(cards, block, trust)` | `settle` | 2.8 |
| `nudge(items, id, dx, dy, compact)` | (JS only) | 2.9 |

### 2.1 flowPack(order, sizes) -> items
Emulates CSS Grid sparse `grid-auto-flow: row` in 12 columns. `order`: ids; `sizes`: id -> `[w, h]` (`w` is cut to 12).

```
cx = 0; cy = 0; out = {}
for id in order:
    w, h = sizes[id]
    loop:
        while cx + w <= 12 and (cx, cy, w, h) overlaps any rect in out: cx += 1
        if cx + w <= 12: break
        cy += 1; cx = 0
    out[id] = [cx, cy, w, h]        # the cursor stays where the item was put; it never goes back
```
Legacy derivation calls it with LEGACY units (`h` 1..6) and then doubles every `y` and `h`.

### 2.2 firstFree(items, w, h) -> [x, y]
`for y = 0, 1, 2, …: for x = 0 … 12 - w:` the first `(x, y, w, h)` that overlaps no item. Always ends at the bottom.

### 2.3 sweep(items, first, pin) -> items
One pass that leaves no overlap; items only ever move DOWN.

```
if first is not null and pin:  order = [first] + (ids without first, sorted by (y, x, id))
elif first is not null:        order = ids sorted by (y, 0 if id == first else 1, x, id)
else:                          order = ids sorted by (y, x, id)
placed = []
for id in order:
    r = copy of items[id]
    loop:
        hits = [c for c in placed if overlaps(c, r)]
        if hits is empty: break
        r.y = max(c.y + c.h for c in hits)
    placed.append(r); out[id] = r
```
Consequences (wanted): with `pin`, `first` never moves. Without `pin`, `first` wins a tie at the same `y`; dropped on a card whose top is ABOVE its own top it lands under that card; dropped at or above a card's top it pushes that card down.

### 2.4 compact(items) -> items
Input has no overlap. `for id in readingOrder(items)`: `y = max(0, max(c.y + c.h for c in placed if c.x < r.x + r.w and r.x < c.x + c.w))` (0 when none); append to `placed`. Vertical only; never changes `x`, `w`, `h`.

### 2.5 moveTo(items, id, x, y, compact) -> items
`x = clamp(x, 0, 12 - w)`, `y = clamp(y, 0, MAX_Y - h)`; set the rect; `sweep(…, id, pin=false)`; then `compact` when the flag is true (the moved card compacts too). The caller always passes the layout as it was when the drag began (never the last preview).

### 2.6 resizeFrom(items, id, handle, dx, dy, limits, compact) -> items
`handle` in `n s e w ne nw se sw`; `dx`, `dy` in cells from the drag's start; `limits = {minW, minH, maxW, maxH}` (the caller has already widened them to the hard limits and to the card's start size). `r0` = the start rect. A handle with `e`/`w` changes the width, with `n`/`s` the height:

| part | rule |
|---|---|
| `e` | `w = clamp(r0.w + dx, minW, min(maxW, 12 - r0.x))` |
| `w` | `R = r0.x + r0.w`; `w = clamp(r0.w - dx, minW, min(maxW, R))`; `x = R - w` |
| `s` | `h = clamp(r0.h + dy, minH, min(maxH, MAX_Y - r0.y))` |
| `n` | `B = r0.y + r0.h`; `h = clamp(r0.h - dy, minH, min(maxH, B))`; `y = B - h` |

`clamp(v, lo, hi) = max(lo, min(hi, v))`. Then `sweep(…, id, pin=true)`, then `compact` when the flag is true.

### 2.7 autoArrange(items, order, sizes, compact) -> items
`flowPack(order, sizes)`, then `compact` when the flag is true. The caller builds `order` and `sizes` (section 5.5).

### 2.8 settle(cards, block, trust=false) -> {compact, order, items, legacy, changed}
`cards`: list of `{id, w, h}` in FILE order (`w`, `h` = the card's raw legacy values, any JSON value or absent). `block`: the raw `layout` value or null. `legacy`: id -> `[w, h]` to write. Never raises.

Size of a card without an item: `[card.w, 2 * card.h]` for a valid legacy pair, else `DEFAULT`.

```
0. PARSE. The block is usable iff it is an object with version == 1 (integer), cols == 12 and `items` an object.
   Not usable -> compact = false, stored = {}.
   Usable -> compact = block.compact if it is a boolean else true;
             stored = the entries of block.items whose value is a list of exactly 4 integers (no booleans) with
             x >= 0, w >= 1, x + w <= 12, y >= 0, h >= 1, y + h <= MAX_Y. Any other entry is dropped silently.
1. KEEP. items = stored entries whose id is a card. changed = (some stored id is not a card).
2. NONE. If items is empty: items = flowPack(file order, legacy units [w, h] or [6, 3]) with y and h doubled;
   changed = true; go to 8.  (No compaction here, ever.)
3. RESIZED BY THE OLD APP (skip when trust). For each card with an item and a valid legacy pair:
      if card.w != legacyW(item.w): item.w = card.w; item.x = min(item.x, 12 - item.w); changed = true
      if card.h != legacyH(item.h): item.h = 2 * card.h; changed = true
4. REORDERED BY THE OLD APP (skip when trust). have = file order filtered to cards with an item;
   want = readingOrder of the STORED rects of those cards (before step 3).
   If have != want: items = flowPack(file order of ALL cards, sizes = item [w, h] or the no-item size);
   changed = true; go to 6.
5. NEW CARDS. For each card without an item, in file order: [w, h] = the no-item size;
   [x, y] = firstFree(items, w, h); add; changed = true.
6. CLAMP. For each id in sorted id order: w = clamp(w, 2, 12); h = clamp(h, 2, 24); x = min(x, 12 - w);
   y = min(y, MAX_Y - h). Any change -> changed = true.
7. COLLISIONS. If any two overlap: items = sweep(items, null, false); changed = true.
   Then, if changed and compact: items = compact(items).
8. OUT. order = readingOrder(items); legacy[id] = [legacyW(w), legacyH(h)].
```
Properties (tested): `settle` of its own output with the same cards changes nothing (`changed == false`, same items); a valid layout the client sent is stored verbatim. `trust` is used by the JS side only (5.1).

### 2.9 nudge(items, id, dx, dy, compact) -> items | null (JS only)
One keyboard step; exactly one of `dx`, `dy` is +-1. `for k = 1, 2, …`: target `(x0 + dx*k, y0 + dy*k)`; out of range (`x < 0`, `x + w > 12`, `y < 0`, `y > max bottom of all items`) -> return null; `r = moveTo(items, id, target, compact)`; if `r` differs from `items` return `r`. (With 자동 정렬 on, one row down often springs back; the loop goes on until something changes.)

### 2.10 Invariants (fuzz, both engines)
After `settle`, `sweep`, `moveTo`, `resizeFrom`, `autoArrange`, `compact` on a valid input: no overlap; `0 <= x`, `x + w <= 12`, `y >= 0`; sizes inside the given limits; exactly one item per card; no id lost or invented; input unchanged.

## 3. Server (Python implementer)

### 3.1 `dash_fs.py`
| Where | Change |
|---|---|
| `settle_doc(doc)` (new) | In place, idempotent: `dash_layout.settle([{id, w, h} for cards], doc.get("layout"))`; `doc["layout"] = {"version":1,"cols":12,"compact":…,"order":…,"items":{id: rect in reading order}}`; `doc["cards"]` sorted by `order`; legacy `w`/`h` written per section 1. |
| `write_entry` | Calls `settle_doc(doc)` before `dump` (covers new, duplicate, rename, move, restore, pin, objects, apps, `move_card`: every writer). |
| `apply` | After the ops loop: `settle_doc(work)`, then `check_doc`. Records `work["_made"] = [{"op": i, "id": id}]`: after each op `i`, every card id that was not there before that op (no change to `_add`). `patch` pops it and the route answers `made`. |
| `new_doc` | Adds `"layout": {"version":1,"cols":12,"compact":true,"order":[],"items":{}}` (templates and AI: flow, flag true). |
| `_op_layout` (new, in `OPS`) | 3.2 |
| `_op_order`, `_op_size` | Unchanged (old clients and old drafts); `settle_doc` at the end turns them into a layout (steps 3, 4). |
| `duplicate` | Remaps the keys of `layout.items` (and `order`) with the same `renamed` map before writing. |
| `move_card`, `pin`, objects, apps, slot, new cards | No code of their own: the card arrives without an item and step 5 places it. A moved card keeps its legacy size. In `move_card` the source's item is dropped by step 1. |
| `page` | `view = settle(...)` of the file as read (in memory). Emits cards in `view.order` with `w`/`h` = `view.legacy` (unknown type without a pair: as stored) and top-level `"layout": {"cols":12,"row":40,"gap":16,"compact":…,"items":…}`. `sha` stays the sha of the file bytes. |
| `check_doc` | Unchanged. A bad `layout` value never makes a file damaged (settle ignores it). |

### 3.2 Op `layout` (PATCH and drafts)
`{"op":"layout","items":{"<card id>":[x,y,w,h],…},"compact":true|false}`

| Check | Failure |
|---|---|
| `items` is an object whose keys are exactly the ids of the document's cards at that point of the op list | 409 `changed` "카드 목록이 바뀌었습니다. 새로 고친 뒤 다시 하세요." (as `order`) |
| each value: list of 4, `type is int`, inside the hard limits of section 0 | 400 `bad_request` "카드의 자리나 크기가 올바르지 않습니다." |
| no two rects overlap | 400 `bad_request` "카드가 서로 겹칩니다." |
| `compact`, when given, is a boolean | 400 `bad_request` |

Effect: `doc["layout"] = {version 1, cols 12, compact (given, else the settled value of the document), items}`, cards re-sorted and legacy `w`/`h` set at once (so that the closing `settle_doc` sees a consistent document and stores the rects verbatim). Sha, conflict and draft rules are unchanged. Drafts stay opaque (`ops` may hold a `layout` op with `tmp` ids).

`PATCH` answer: `{sha, dashboard, made:[{op, id}]}`. Page shape: section 3.1 `page`.

### 3.3 Exports (`boardfiles.py`)
- `page(cards, …, layout=None)`: `layout` = the page shape's `items`. Without it (reports, old callers) the old stack.
- With it: sections go inside `<div class="dg">`, each `<section class="dg-N">` (`N` = 0-based index in the exported list, 0..23). Cards left out of an export (slots) leave their cell empty.
- Rules generated into the page's own `<style>` (no `style` attribute anywhere), one per section, `X = x + 1`, `Y = y + 1`:
  `.dg-N{grid-column:X/span W;grid-row:Y/span H}`
- Fixed rules added to `PAGE_STYLE`:
```
.dg{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));grid-auto-rows:minmax(40px,auto);gap:16px;margin:0 0 2rem}
.dg>section{margin:0;min-width:0;overflow:visible}
@media (max-width:699px){.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible}}
@media print{.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible;break-inside:avoid}}
```
  Changed after the browser check: rows are `minmax(40px,auto)` and sections never scroll, so a number tile or a long table is never hidden in a file (positions and spans are kept; a tall content only makes its rows taller).
  And `body{max-width:80rem}` for a grid page (60rem stays for the stack).
- `_Allowed.start` accepts, besides the bare `<section>`: `div` whose attributes are exactly `[("class","dg")]`, and `section` whose attributes are exactly one `class` matching `dg-(?:[0-9]|1[0-9]|2[0-3])` in full. Nothing else new. (`div` is already in `wiki_share.TAGS`, so its end tag goes to `super`.)
- PDF (print media), PPTX and XLSX follow the card order, which is the reading order. No change there.

### 3.4 App frame fit (`web_dashapp.py`)
The run route reads `fit = request.query_params.get("fit")` and calls `htmlapp.run_page(text, data, fit)` (`fit_script` already refuses an id that is not `FIT_ID`). Nothing else.

### 3.5 `docs/dash-contract.md`
Add a section "Layout (dash-grid)": the block, the `layout` op row, `made`, page `layout`, the export classes, `?fit=`. Note beside `w`/`h`: "derived, for the previous app".

## 4. Compatibility both ways (must be tested)

| Case | Result |
|---|---|
| Old file, new app | Step 2: the same placement CSS Grid gave (`w`, `2h`), `compact: false`; pixel heights equal (`n*96 + (n-1)*16 = 2n*40 + (2n-1)*16`). Not rewritten until a write. |
| New file, old app | `check_doc` passes (version 2, `w` in 3,4,6,8,12, `h` 1..6, unknown key kept). Cards flow in reading order at the nearest legacy size. |
| Old app resized a card | Step 3 (per dimension), then 7. |
| Old app reordered | Step 4: everything re-packed by flow in the file's order, sizes kept. |
| Old app added / pinned / copied a card | Step 5: its legacy size at the first free cell. |
| Old app removed a card | Step 1 (and compaction when the flag is on). |
| Old app duplicated a dashboard (ids change, block copied with old ids) | Step 2: flow. Degraded, sane. |
| Garbage block, `version` not 1, `cols` not 12 | Treated as absent (step 2); overwritten at the next write. |

## 5. Page (JS implementer)

### 5.1 `dashgrid.js`: the ops list and the layout it means
Kept: `tmpId`, `isTmp`, `record`, `simulate` (still honours `order` and `size` ops of an old draft), `sizeWords`. Removed: `WIDTHS`, `MAX_ROWS`, `DEFAULTS`, `stepWidth`, `nearestWidth`, `clampH`, `moved`, `natural`, `withOrder` (a draft is the ops list as it is). `simulate` takes a new card's legacy size from `KINDS` (section 6): `[default w, default h / 2]`; `app.new` 12x5 as today.

| Export | Contract |
|---|---|
| `record(ops, {op:"layout", items, compact})` | At most one `layout` op, always last; a new one replaces it. Its `items` may hold `tmp` ids. |
| `layoutOf(page, ops)` -> `{cards, items, compact}` | `cards0 = simulate(page.cards, ops without layout)`. With a `layout` op: `settle(cards0, {version:1, cols:12, compact: op.compact, items: op.items}, trust=true)`. Without: `settle(cards0, {version:1, cols:12, compact: page.layout.compact, items: page.layout.items})` (what the server will do, so the preview equals the saved result). `cards` = `cards0` in `order`. |
| `plan(page, ops)` -> `{first, then(made)}` | `content` = ops without `layout`, `tmp` taken off. No `layout` op: `first = content`, `then` gives null. With one, `L = layoutOf(page, ops)`: no op carries `tmp` -> `first = [...content, {op:"layout", items: L.items, compact: L.compact}]`, `then` null; else `first = content` and `then(made)` returns the `layout` op with each `tmp` id replaced by the `made` id whose `op` index is that op's index in `first`. |
| `attach(gridEl, hooks)` | Pointer and keyboard (5.3, 5.4). Hooks: `free()` (wide layout and editing), `cardOf(el)`, `layout()` -> `{items, compact}`, `kindOf(id)`, `nameOf(id)`, `preview(items, id)` (live, nothing recorded), `commit(items, words)` (records the `layout` op, announces), `cancel()`, `say(text)`. |

`board.js` save: `first` PATCH; `second = todo.then(done.made)`; a failing second request toasts "변경은 저장했지만 배치는 저장하지 못했습니다. 다시 배치해 보세요."

### 5.2 Drawing (`board.js`, `board.css`)
- `cardNode`: classes `card dc-card g t-<type>` plus `short` when item `h <= 2`, `low` when `h <= 4`; no `w*`/`h*` class. Position by CSSOM only: `el.style.setProperty("--gx", String(x + 1))`, `--gy`, `--gw`, `--gh`. No `style` attribute, no `innerHTML`, no `.cssText`.
- The card cache key no longer holds the rect: a move re-sets the four properties on the kept element (no re-draw of charts). DOM order is always the reading order.
- CSS:
```
.dc-grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));grid-auto-rows:40px;gap:var(--sp-4);--dc-free:1}
.dc-card.g{grid-column:var(--gx)/span var(--gw);grid-row:var(--gy)/span var(--gh)}
@container (max-width:699px){
  .dc-grid{grid-template-columns:minmax(0,1fr);grid-auto-rows:auto;--dc-free:0}
  .dc-card.g{grid-column:auto;grid-row:auto}
  /* keep today's 559px body rules here: overflow visible, tablewrap 320px, app 420px */
  .dc-handle,.dc-rz,.dc-ghost{display:none}
}
```
  The 759 px (6 columns) and 559 px blocks go. `.dc-card.h1` rules become `.dc-card.short`; `dashapp.css` `.t-app.h1,.t-app.h2` becomes `.t-app.low`. Print: `.dc-grid{display:block}` as today, plus `.dc-rz,.dc-ghost{display:none!important}`.
- `free()` = editing and `getComputedStyle(gridEl).getPropertyValue("--dc-free").trim() === "1"` (the CSS decides, one source). Under 700 px: one column in reading order, the stored layout untouched, no drag, no handles; the card menu and the toolbar still work.
- App mode (`:root[data-mode=app]`): handles hidden as today.

### 5.3 Pointer
Cell size: `stepX = (gridEl.clientWidth - 11*16) / 12 + 16`, `stepY = 56`.

| | Move | Resize |
|---|---|---|
| Starts on | mouse/pen: the card `header` (not on `button, a, input` other than `.dc-handle`) or `.dc-handle`; touch: `.dc-handle` only | one of 8 `span.dc-rz.rz-{n,s,e,w,ne,nw,se,sw}` (`aria-hidden`, edit mode only) |
| Threshold | 4 px before it is a drag (a click stays a click) | none |
| Cells | `dx = round((clientX - startX) / stepX)`, `dy = round((clientY - startY + scrollTop - startScrollTop) / stepY)` | the same |
| Engine | `moveTo(start, id, x0 + dx, y0 + dy, compact)` | `resizeFrom(start, id, handle, dx, dy, limits, compact)` |
| Live | the card keeps its start cell and follows the pointer by `transform: translate(var(--dx), var(--dy))` (px, class `dragging`, above the others, no pointer events); `div.dc-ghost.g` shows its resolved rect; the other cards take their resolved rects | the card takes its rect at once (class `sizing`); `.dc-size-note` shows `sizeWords`; the others take theirs |
| End | `pointerup`: `commit` once (nothing when the rect did not change). `pointercancel` or Esc: `cancel()` | the same |

- `start` is the layout at pointer down, for the whole drag. Engine calls only when `(dx, dy)` changes.
- `limits` = the kind's handle floor and cap (section 6), widened to the hard limits and to the start size: `minW = max(2, min(kind.minW, r0.w))`, `maxW = min(12, max(kind.maxW, r0.w))`, the same for `h` with 2 and 24.
- Near the top or bottom 48 px of the scroller the page scrolls 12 px per frame while dragging.
- Hit areas: edges 8 px, corners 14 px; under `(pointer:coarse)` 20 px and 28 px. Cursors `ns-resize` (n, s), `ew-resize` (e, w), `nesw-resize` (ne, sw), `nwse-resize` (nw, se). `touch-action:none` on handles and `.dc-handle`. The old `.dc-sizer` goes.

### 5.4 Keyboard (focus on `.dc-handle`; no pick-up step)
| Key | Action |
|---|---|
| Arrow | `nudge` one cell; null -> "맨 왼쪽입니다" / "맨 오른쪽입니다" / "맨 위입니다" / "더 내릴 수 없습니다" |
| Shift+Arrow | `resizeFrom(…, "se", ±1 or 0, 0 or ±1, limits, compact)`; no change -> "더 줄일 수 없습니다 · …" / "더 늘릴 수 없습니다 · …" |
| Esc | back to the layout as it was when the handle took focus: "원래 자리와 크기로 되돌렸습니다." (only if it changed since) |
| Ctrl/Cmd+Z, Ctrl/Cmd+Shift+Z, Ctrl+Y | undo / redo (5.6), anywhere in edit mode except inside `input, textarea, select, [contenteditable]` or an open dialog |

The handle: `aria-label` "<이름> 옮기기", `title` "끌어서 옮기기 (또는 화살표, 크기는 Shift+화살표)", no `aria-pressed`. Focus stays on the handle after each step.

### 5.5 Menu and toolbar (edit mode)
Card menu (replaces 앞으로/뒤로/넓게/좁게/높게/낮게): `크기: 작게`, `크기: 보통`, `크기: 크게`, `크기: 전체 폭`, `내용에 맞추기`. A preset sets `w`, `h` from section 6 (`x = min(x, 12 - w)`); 전체 폭 sets `w = 12`, `x = 0`, `h` unchanged; then `sweep(…, id, pin=true)` and `compact` when on. The item equal to the present size is disabled.

Toolbar, in this order: `카드 추가` · `실행 취소` · `다시 실행` (icon buttons with those labels, disabled when empty) · `내용에 맞추기` (all cards) · `자동 배치` (menu: `순서대로`, `종류별로`) · `자동 정렬: 켜기` / `자동 정렬: 끄기` (one button, `aria-pressed`) · hint "카드 머리를 끌어 옮기고, 가장자리나 모서리를 끌어 크기를 바꿉니다. 손잡이에서 화살표로 옮기고 Shift+화살표로 크기를 바꿉니다."

| Action | Exactly |
|---|---|
| 자동 배치 · 순서대로 | `autoArrange(items, readingOrder(items), present sizes, compact)` |
| 자동 배치 · 종류별로 | `order` = reading order, stable-sorted by rank; sizes: rank 0 (`number`, `link`) -> `[보통 w, present h]` (keeps a fitted height; changed after the browser check); rank 1 (`chart`, `image`, `svg`, `pictures`, `wiki`, `diagram`, `other`) -> `[6, present h]`; rank 2 (`table`, `app`, `text`) -> `[12, present h]`; a slot ranks as its `want`. Then `autoArrange`. |
| 자동 정렬 toggle | records a `layout` op with the new flag; turning it on applies `compact(items)` at once |
| New card (`카드 추가`) | no layout op is needed: `layoutOf` (step 5) shows it at the first free cell, where the server will put it |

Every one of these is one `layout` op and one undo step.

### 5.6 Undo and redo (`board.js`)
`past`, `future`: arrays of ops-list snapshots (lists are never mutated in place). Every change of `ops` goes through one function `commitOps(next)`: `past.push(ops)` (cap 100, drop the oldest), `future = []`, `ops = next`, `changed()`. Undo: `future.push(ops); ops = past.pop()`; redo the reverse; both call `changed()` (the draft follows). Consecutive keyboard steps on the same card while it keeps focus are ONE entry. Both stacks are emptied on entering and leaving edit mode, after a save and after 내 변경 다시 적용.

### 5.7 Fit to content (내용에 맞추기), `board.js` + `dashgrid.js`
Changes `h` only, at the card's present width. `px` = wanted outer height = `chrome + content`, `chrome = card.offsetHeight - body.clientHeight`; `h = clamp(fitRows(px), 2, min(kind.maxH, FIT_CAP = 16))`.

| kind | content px |
|---|---|
| `number`, `link` | natural height like text (changed after the browser check: a KPI with its label does not fit 2 rows under a 36 px header) |
| `table` (query or snap) | `thead.offsetHeight + min(rows, 12) * (first body row's offsetHeight or 32)`; more rows scroll |
| `chart` | `max(natural height, clamp(round(body.clientWidth * 0.45), 180, 420))` (natural added after the browser check: legend and 표로 보기 were cut) |
| `image` | `round(body.clientWidth * naturalHeight / naturalWidth)` (unloaded: skip) |
| `text`, `wiki`, `diagram`, `pictures`, `slot`, `other` | natural height: put class `measuring` on the card (`.dc-card.measuring .dc-body{flex:none;height:auto;overflow:visible}`), read `body.offsetHeight`, take the class off. For 전체: add to all, read all, remove from all (one reflow). |
| `svg` | drawn in a closed frame: not measured, skip |
| `app` | `dashapp.fitHeight(card.id)` when the frame has reported, else skip |

One card: `resizeFrom(items, id, "s", 0, h - h0, hard limits, compact)`. All: set every new `h`, `sweep(items, null, false)`, `compact` when on; one op. Under 700 px the action is disabled (there is no width to measure at).

App frames (`dashapp.js`, small): add `&fit=<appfit.fitId()>` to the run query; in the window `message` listener, before `accept`, a message whose `source` is a registered frame's window and whose `origin` is `"null"` is offered to that frame's `appfit.fitReader(id)`; a reading is kept as `fitHeights.set(card.id, height)`; export `fitHeight(cardId)`. The frame's own size stays the card's (no auto-growing frame).

### 5.8 Announcements (the existing `aria-live` line; exact strings)
| When | Text |
|---|---|
| moved (drop or key) | `‘<이름>’ 카드를 <x+1>열 <y+1>행으로 옮겼습니다` |
| resized (drop or key), preset | `너비 <w>칸 · 높이 <h>줄` (`sizeWords`) |
| limits | `더 줄일 수 없습니다 · <sizeWords>`, `더 늘릴 수 없습니다 · <sizeWords>` |
| edges | `맨 왼쪽입니다`, `맨 오른쪽입니다`, `맨 위입니다`, `더 내릴 수 없습니다` |
| Esc | `원래 자리와 크기로 되돌렸습니다.` |
| undo / redo | `실행 취소했습니다`, `다시 실행했습니다`, `되돌릴 것이 없습니다`, `다시 실행할 것이 없습니다` |
| fit | `내용에 맞췄습니다 · 높이 <h>줄`, `카드 <n>장을 내용에 맞췄습니다`, `이미 내용에 맞습니다` |
| 자동 배치 | `순서대로 다시 배치했습니다`, `종류별로 다시 배치했습니다` |
| 자동 정렬 | `자동 정렬을 켰습니다. 빈 줄을 위로 채웁니다.`, `자동 정렬을 껐습니다. 카드를 빈 곳에 둘 수 있습니다.` |
| new card | `<종류> 카드를 빈 자리에 넣었습니다. 저장하면 만들어집니다.` |

## 6. Per-kind table (`KINDS` in `dashlayout.js`, data only; `kindOf(card)` in `dashgrid.js`)
`kindOf`: `query` and `snap` -> their `view` (`number`, `chart`, `table`); `slot` -> its `want`; a known other type -> the type; anything else -> `other`. Sizes are `w x h` in columns x rows. 보통 = default. 전체 폭 = `12 x (present h)` for every kind. Default must equal `dash_fs.SIZES` with `h` doubled (tested).

| kind | default (보통) | handle min | handle max | 작게 | 크게 |
|---|---|---|---|---|---|
| `number` | 3x2 | 2x2 | 6x6 | 2x2 | 4x4 |
| `chart` | 6x6 | 3x4 | 12x16 | 4x5 | 8x8 |
| `table` | 12x8 | 4x4 | 12x24 | 6x6 | 12x12 |
| `text` | 12x2 | 3x2 | 12x24 | 6x2 | 12x6 |
| `link` | 3x2 | 2x2 | 12x4 | 2x2 | 6x2 |
| `image` | 6x6 | 2x2 | 12x24 | 3x4 | 8x10 |
| `wiki` | 6x8 | 3x4 | 12x24 | 4x6 | 12x12 |
| `diagram` | 12x8 | 4x4 | 12x24 | 6x6 | 12x12 |
| `svg` | 6x6 | 3x4 | 12x24 | 4x4 | 8x10 |
| `pictures` | 12x6 | 4x4 | 12x24 | 6x4 | 12x10 |
| `app` | 12x10 | 4x6 | 12x24 | 6x8 | 12x16 |
| `other` (unknown type) | 6x6 | 2x2 | 12x24 | 4x4 | 8x8 |

`snap`: the row of its view. `slot`: the row of its `want` (`number`, `chart`, `table`, `app`).

## 7. Who owns what

| Python implementer | JS implementer |
|---|---|
| `askdb/dash_layout.py` (new) | `askdb/static/dashlayout.js` (new) |
| `askdb/dash_fs.py` | `askdb/static/dashgrid.js` (rewrite) |
| `askdb/web_dash.py` (`made` in the PATCH answer; `layout` to the export) | `askdb/static/board.js` |
| `askdb/boardfiles.py` | `askdb/static/board.css`, one selector in `askdb/static/dashapp.css` |
| `askdb/web_dashapp.py` (`fit` param) | `askdb/static/dashapp.js` (fit wiring) |
| `docs/dash-contract.md` (section) | `tests/test_static.py`: add `"dashlayout.js"` to `SCRIPTS` |
| `tests/test_dash_layout.py` (new) | `tests/test_dashlayout_js.py` (new, `jsc -m` as `tests/test_treefold.py`) |
| additions to `tests/test_dash_fs.py`, `test_dash_api.py`, `test_board_files.py`, `test_dash_app.py` | `tests/test_static_dashpage.py`, `tests/test_static_dashapp.py` updates |

Neither edits the other's files. The JS side may read `dash_fs.SIZES` and `dash_layout` in its tests (`pytest.importorskip("askdb.dash_layout")`).

## 8. Test plan

| Kind | What |
|---|---|
| Unit (each engine) | `flowPack` against hand-made CSS Grid cases (a tall card beside short ones, a 12 after a 3, widths that wrap); `firstFree` into a hole; `sweep` three modes; `compact`; each of the 8 handles at both clamps; `legacyW` table; `fitRows` (0, 40, 41, 96, 208); `settle` steps 0..8 one by one. |
| Fuzz (each engine, seeded) | 2,000 random layouts of 1..24 cards and random `moveTo` / `resizeFrom` / `settle` (random garbage blocks included): the invariants of 2.10; `settle` twice equals once. |
| Parity (`tests/test_dashlayout_js.py`) | 500 seeded cases made in Python, run through both engines (`flowPack`, `sweep`, `compact`, `moveTo`, `resizeFrom`, `autoArrange`, `settle`), JSON outputs equal. |
| Migration old -> new | A legacy file with every `w` and `h`: the page shape's items equal `flowPack` in legacy units doubled, `compact` false, file bytes untouched by GET. |
| Migration new -> old | After any PATCH: `version == 2`, every `w` in (3,4,6,8,12), `h` 1..6, cards in reading order; a copy of the PREVIOUS release's `check_doc` (pasted into the test) passes. |
| Old-app edits of a new file | Simulated by editing the dict as the old ops did (size, order, add, remove, duplicate with old item ids): the rows of section 4. |
| Server op | `layout`: missing or extra id 409; overlap, bounds, bool-as-int, float 400; stored verbatim; `made` indexes; two-step save with a new card; old `order` / `size` ops still accepted and turned into a layout; `duplicate` remaps; `move_card` and pin land at the first free cell. |
| Export | The grid page passes `check`; `class="dg-24"`, `class="dg x"`, a `style` attribute, `div class="dg"` with a second attribute are refused; one rule per section; print and under 700 px rules present. |
| Static (JS) | No `innerHTML` / `style` attribute / `.cssText` in the dashboard scripts; `setProperty("--gx"` present; the strings of 5.8; the 699 px container rule; 8 handle classes and their cursors; `(pointer:coarse)`. |
| Perf (jsc) | 100 cards: 200 `moveTo` calls with compaction in under 1 s in total (a step far below one frame). |
| By hand (browser) | drag, 8 handles, keyboard, undo/redo, fit, narrow column, print, an old dashboard before and after. |

## 9. Left out (on purpose)
- Multi-select and group move. Animated (FLIP) movement of the other cards. Horizontal compaction.
- A standing "auto" flag per card that refits when the data changes; fit is an action, not a mode.
- Separate layouts per width; drag between dashboards; 앞으로/뒤로 in the menu (under 700 px a card cannot be moved, only sized).
- Measuring an `svg` card (closed frame) and an app that has not reported its height.
- Server-side per-kind limits (see section 0).
