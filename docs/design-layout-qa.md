# Layout quality gate (레이아웃 검수) — design

Branch `diagram-qa`. Two engineers, one pass. **A** = Python (gate, repair, exports, Python tests).
**B** = JS/CSS (in-page gate, tables/text, state component, JS and browser tests). File ownership is in §10.

## 0. What is wrong today, and the promise

Reproduced defects (`<시험 폴더>/diagqa/FINDINGS.md`, pictures in `before/`):
D1 tree parents not centred, siblings interleaved (33 crossings) · D2 3176px-wide fan-out shown at 22% ·
D3 parallel runs 8px apart read as one line · D4 self loops coincide · D5 ER cardinality on the border ·
D6 avoidable forward/back crossing · D7 box row wider than its view, no hint · D8 routes above the row clipped at
y<0 · D9 arrowheads piled on one side · D10 edges along band borders, labels far from their line · D11 an edge
over another box · T1 wide table scrolls with no hint · T2 inline code broken into 7-letter pieces · T3 long
URL/id widens the column (`break-word` does not lower min-content) · T4 `th` nowrap forces width · T5 an arrow
glyph alone at a line start.

Promise: nothing with a drawing, a table or arrow text reaches the screen, a share file, a PDF or a deck without
passing the gate. The gate checks, repairs in a fixed order, and says what it did, quietly:

| state | words shown | when |
|---|---|---|
| `pass` | `레이아웃 검사 통과` (drawing) / `표 검수 통과` (table) | no hard item, score under the limit, first layout kept |
| `fixed` | `자동으로 고친 항목 N개 · 자세히` | a repair was applied and no hard item is left |
| `fallback` | `자동 배치로 다시 그렸습니다 · 자세히` | no candidate was clean; the ladder layout (§3.3) is shown |
| `unfixed` | `고치지 못한 항목 M개 · 자세히` | hard or heavy soft items remain after every repair |

`자세히` opens a short list, one Korean sentence per item. Raw failed code is never the main view. The UI words follow the project's word list.

## 1. The shared QA record (the contract between A and B)

JSON-safe, deterministic (no timings, sorted lists). Python `Picture.qa`, the `/wiki/diagram` reply `qa`, and
the JS results all have this shape:

```
{"v": 1, "what": "diagram"|"table"|"text",
 "state": "pass"|"fixed"|"fallback"|"unfixed",
 "plan": "P0".."P5"|"F"|"",          # diagrams only: the candidate kept
 "score": 0,                          # §2.3, of what is shown
 "fixed": [{"rule": "collinear", "n": 6, "text": "겹쳐 보이던 선 6곳을 띄웠습니다"}],
 "left":  [{"rule": "crossing", "n": 3, "hard": false, "text": "선이 서로 엇갈리는 곳이 3곳 남아 있습니다"}],
 "view": 680, "min_text_px": 12.4,    # diagrams: text size once fitted to `view`
 "natural": false}                    # true: show at its own size in a scroll box, never shrink (§4.4)
```

`fixed` and `left` hold at most 12 items each (the rest folded into `{"rule":"more","n":k,"text":"그 밖에 k개"}`).

## 2. Python checker: `askdb/layout_qa.py` (A)

Imports `look as lk` and the standard library only (never `diagram_svg`: it is imported *by* it).

### 2.1 The model, recorded while drawing (no reverse parsing)

`Scene` gets one new field, `model: layout_qa.Model | None = None`. It never reaches `to_svg`, so the SVG gains
no attribute and `attribute_ok` is untouched. `probe.py`'s `boxes_of` stays in the tests only, as a cross-check
that the record and the drawn items agree.

```python
@dataclass
class Box:    key: str; shape: str; x: float; y: float; w: float; h: float   # centre and size, as drawn
              turned: bool = False; cap: float = 0; group: int | None = None; layer: int | None = None
              texts: list = field(default_factory=list)   # (x0, y0, x1, y1, size_px, words)
@dataclass
class Route:  index: int; a: str; b: str; points: list   # tips ON the border (before connector's _back)
              end: str = "head"; start: str = "none"; free: bool = False   # free: ends on no box (sequence)
              head: list | None = None                   # the drawn head polygon [(tip), (l), (r)], if any
@dataclass
class Tag:    edge: int; rect: tuple; kind: str = "label"   # "label" | "card" (ER cardinality) | "group"
@dataclass
class Model:  kind: str; sideways: bool = False
              boxes: list[Box]; routes: list[Route]; tags: list[Tag]; frames: list[tuple]   # group/band rects
```

Recording points in `diagram_svg.py` (each one line, behind `if scene.model is not None`):
`draw_node` → `Box` (+ its text rects, measured exactly as `bounds()` does); `layered()` and `banded()` after
`_simplify` → `Route` (with `head` taken from the polygon `head()` just appended); `Labels._put` → `Tag`;
`_card` → `Tag(kind="card")`; group/band rects → `frames` and their name rects → `Tag(kind="group")`.
`sequence_scene` and `timeline_scene` record boxes, `Route(free=True)` and tags the same way.
`Scene.__post_init__` is not added; `scene_of` sets `scene.model = Model(kind)` right after each `Scene(...)`.

### 2.2 Rules

`check(model, view=680) -> Report`, `Report(items: list[Item], counts: dict, hard: int, score: int, min_text_px, w, h)`,
`Item(rule, hard, n, where)`. Every pair rule goes through one sweep-and-prune helper `_pairs(rects)` (sort by
x0, stop when `next.x0 > cur.x1`): no O(n²) loop anywhere. Tolerances are px.

| rule | hard | test | weight |
|---|---|---|---|
| `node_overlap` | H | two boxes' rects intersect by > 0.5 | — |
| `out_of_bounds` | H | a box, route point or tag outside `bounds()` grown by `PAD`, or any coordinate < 0 after the viewBox shift | — |
| `text_overflow` | H | a text rect leaves its box by > 0.5 (diamond/circle/can: the inscribed rect of the real shape) | — |
| `endpoint_off` | H | `abs(border_distance(box, tip)) > 0.5` for each non-free end, with the real shape | — |
| `head_dir` | H | angle(head axis, last segment) > 0.05 rad; head tip != route tip by > 0.5 | — |
| `through_node` | H | a segment crosses a box that is not its own end (shrunk by 1.5) | — |
| `self_loop_same` | H | two self loops of one box share a segment (within 2) | — |
| `tag_on_node` | H | a label/card rect intersects a box by > 0.5 | — |
| `tag_on_tag` | S | two tag rects intersect by > 0.5 | 30 |
| `tag_on_line` | S | a tag rect covers another edge's segment | 12 |
| `card_on_border` | S | an ER card within 3 of its box border or on its own line end | 20 |
| `collinear` | S | segments of different edges parallel, < 10 apart, overlapping > 4 | 15 |
| `track_tight` | S | parallel runs in one gap 10..12 apart for > 24 | 4 |
| `crossing` | S | proper H×V crossing of different edges (1px inside both) | 6 |
| `heads_piled` | S | two head tips on one box side < 10 apart | 10 |
| `along_frame` | S | a segment within 4 of a frame border for > 16 | 8 |
| `tag_far` | S | a label centre > 28 from its own route | 8 |
| `layer_uneven` | S | rect-shaped boxes of one layer differ > 8 in cross size | 2 |
| `aspect` | S | `w > view` and (`w/h > 3.2` or `h/w > 3.2`) | 40 |
| `small_text` | S | `min_text_px = 13 * min(1, view / w)` < 11 → 40; < 9 → 120 | 40/120 |
| `drift` | S | a parent's centre outside the x-span of its children's centres (trees: in-degree ≤ 1) | 5 |

`border_distance(box, point)` is written here from the shape definitions (rect, rounded, pill, diamond =
|dx|/hw + |dy|/hh = 1, circle, can with `cap`, start/end dots, entity), not by calling `_port_y`/`_port_x`: a
checker that reuses the layout's own function proves nothing.

Kinds without boxes-and-arrows (`sequence`, `timeline`) run: `out_of_bounds`, `text_overflow`, `head_dir`,
`tag_on_tag`, `tag_on_node`, `aspect`, `small_text`.

### 2.3 Score

`score = 1000 * hard + Σ weight × n`. `OK = 24`: a layout with `hard == 0 and score <= OK` is good enough.
Lower is better; ties go to the earlier candidate. Constants live at the top of `layout_qa.py` as `WEIGHTS`,
`OK`, `VIEWS = (360, 680, 1100)`.

### 2.4 Words

`layout_qa.say(rule, n, fixed: bool) -> str` holds every Korean sentence (one table, `FIXED[rule]`, `LEFT[rule]`),
e.g. `collinear`: `겹쳐 보이던 선 {n}곳을 띄웠습니다` / `선이 겹쳐 보이는 곳이 {n}곳 남아 있습니다`;
`aspect`+plan switch: `너무 넓어서 방향을 세로에서 가로로 바꿨습니다`; wrap: `한 줄에 많던 상자를 여러 줄로 나눴습니다`;
fallback: `깔끔하게 그리지 못해 자동 배치로 다시 그렸습니다`. B copies the same table into `layoutqa.js` (`SAY`);
a test in each side pins the rule ids (§8).

## 3. Repair loop (A): `diagram_svg.py`, `diagram.py`

### 3.1 The plan

```python
@dataclass(frozen=True)
class Plan:                      # layout_qa.Plan; P0 is today's layout, byte for byte
    name: str = "P0"
    sweeps: int = 4              # barycentre sweeps in diagram.arrange
    median: bool = False         # median instead of mean from sweep 4 on, then adjacent transpose until no gain
    centre: bool = False         # parents centred over children, 2 down/up rounds, overlaps pushed apart
    track: int = 8               # px between runs in one gap; ports spread >= track apart
    untangle: bool = False       # order the tracks of one gap so runs that need not cross do not
    loops: bool = False          # k-th self loop of a box: 24 + 12k out, 20 + 8k wide, next free side
    cards: bool = False          # ER card 10px off the border along the line, 8px beside it
    relabel: bool = False        # labels: try every segment, both sides, then slide along; never on a box
    even: bool = False           # rect boxes of a layer take the layer's cross size
    flip: bool = False           # the other direction (TB <-> LR)
    wrap: int = 0                # > 0: a layer with more boxes is split into rows of `wrap`
    ladder: bool = False         # §3.3
```

Signatures that change (all default to `P0`, so every existing caller and golden test is unchanged):
`scene_of(lang, source, plan=P0)`, `flow_scene(..., plan)`, `state_scene`, `er_scene`, `box_scene(spec, plan)`,
`layered(scene, nodes, edges, groups, sideways, plan=P0)`, `banded(scene, spec, nodes, edges, plan=P0)`,
`diagram.arrange(nodes, down, plan=None)`, new `diagram.rewrap(nodes, down, most)` (moves every `most`-th..
box of an over-full layer to a new layer inserted below and shifts the layers after it; long edges then get
their stand-ins as usual). The plan is passed as an argument, never a module global (`ctx.blocking` runs threads).

### 3.2 The ladder of candidates (fixed order, cumulative)

| | adds | aimed at |
|---|---|---|
| P0 | nothing (today) | — |
| P1 | `sweeps=12, median, centre, untangle` | D1, D6 |
| P2 | `track=12, loops, cards, relabel, even` | D3, D4, D5, D9, D10 |
| P3 | P2 + `flip` — tried only if P2 still has `aspect` or `small_text` | D2 |
| P4 | P2 + `wrap = max(3, floor((view - 40) / (widest box + 32)))` — same condition | D2 |
| P5 | P4 + `flip` — same condition | D2 |
| F | `ladder` | anything hard that is left |

```python
def checked_scene(lang: str, source: str, view: int = 680) -> tuple[Scene, dict]:
```
1. `scene_of(lang, source, P0)`; `check`. `hard == 0 and score <= OK` → `state="pass"`, done (the common case:
   one layout, one check).
2. Otherwise walk P1..P5 in order (skipping by the conditions above), keep the best `(hard, score, index)`.
   Stop early at the first candidate with `hard == 0 and score <= OK`.
3. Best has `hard > 0` → try F. F is kept when its `hard` is lower.
4. `qa["fixed"]` = for every rule whose count fell from P0 to the kept one, `say(rule, drop, True)`, plus one
   line per structural change (`flip`, `wrap`, `ladder`). `qa["left"]` = what `check` still reports with weight
   ≥ 8 or hard. State: `fallback` if F kept; `unfixed` if `hard > 0` or `score > 4 * OK`; else `fixed`.
5. `qa["natural"] = min_text_px < 11`.

Bounds: at most 7 layouts. Above 150 boxes+edges only P0, P2, F are tried (a size rule, not a clock:
timing must never change the bytes). `sequence` and `timeline` have no candidates: they are checked, and what
is found is listed. `checked_scene` is wrapped in `functools.lru_cache(maxsize=64)` keyed by
`(lang, source, view)`; callers treat the scene as read-only (`to_svg` already does).

`render(lang, source, theme, paper, page, view=680) -> Picture` calls `checked_scene`; `Picture` gains
`qa: dict`. `DiagramError` behaves as before (syntax is not a layout matter).

### 3.3 The fallback: a ladder of the same graph (`layout_qa`-agnostic, in `diagram_svg.ladder()`)

Clean by construction, for any graph: boxes in one column in topological order (members of a group kept
together, the group rect around them); an edge to the next box goes straight down the centre line; every other
edge leaves and enters by the side — forward edges in a corridor on the right, back edges on the left, each in
its own lane 12px apart beyond the widest box/frame; side ports spread ≥ 12 apart; self loops on the right
between box and first lane; labels beside their own lane, stepped down until free. No segment can cross a box,
no two lanes coincide. Tall, but readable and honest. If F still reports a hard item (it should not; the
fuzz test hunts for it), F is shown anyway with `state="unfixed"`.

## 4. JS geometry: `static/layoutqa.js` (B)

No DOM, no imports: runs under `jsc -m` in tests.

```js
// rect: {l, t, r, b}   route: {id, a, b, pts: [[x, y], ...], both}   tag: {edge, l, t, r, b}
export const RULES, WEIGHTS, OK, SAY;                 // same ids and numbers as §2.2/§2.3
export function check({ boxes, routes, tags, frames, stage }) // -> {items, counts, hard, score}
export function spreadPorts(side, count, min = 12)    // -> offsets; grows the usable span before crowding
export function assignTracks(runs, lo, hi, min = 12)  // -> Map(run -> y); ordered so needless crossings vanish
export function lanes(count, from, step = 12)         // corridor x (or y) for the k-th detour
export function placeTag(route, size, taken)          // -> {x, y, anchor} beside its own longest free segment
export function needsFlip(stageWidth, viewWidth)      // LR row wider than its view by > 8
export function summarize(before, after, changes)     // -> the §1 record
```

### 4.1 Repairs inside `wire()` (`wikidiagram.js`), in this order

1. **Direction**: before wiring, if `across` and `needsFlip(stage.scrollWidth, view.clientWidth)`, drop `bx-lr`
   (the CSS column layout takes over) and wire as TB; record `방향을 세로로 바꿨습니다` (D7).
2. **Ports**: `spreadPorts` ≥ 12 apart; a box side with more heads than fit gets the class `bx-wide`
   (`min-width` up one step) and one more frame (D9).
3. **Detours stay inside the stage**: the "over the row" corridor uses `lanes()` above the row; the stage gets
   `--bx-top` (CSSOM `style.setProperty` of a custom property only; `.bx-stage{padding-top:var(--bx-top,…)}`)
   so no y is negative (D8). Side corridors likewise set `--bx-side`.
4. **Tracks**: mid-runs of one gap through `assignTracks`; a track never lies within 6 of a `.bx-layer.bx-named`
   border (D3, D10).
5. **Tags**: `placeTag` with the boxes, layer-name rects and placed tags as `taken` (D10).
6. `check()` on the result; if a hard item is left (`through_node`, `out_of_bounds`), route that edge by the
   side corridor; check again once. `figure.qa = summarize(...)`, then `qaNote(figure, figure.qa)` (§6).
7. **Still too wide** (TB, or a single box wider than the view): `.bx-view` gets `lq-scroll` (§5.3 fade and hint).

`wire()` already runs in `requestAnimationFrame` from a `ResizeObserver`; steps 1–2 may change layout, so a
guard allows at most 2 re-wires per resize.

### 4.2 Server pictures in the page

`ask(source)` sends `{source, theme, view}` with `view` = the nearest of 360/680/1100 below the container width
(part of the cache key). `show()` passes `reply.qa` to `qaNote`. When `qa.natural`, the `<img>` gets class
`lq-natural` (`max-width:none`) inside `.wk-diagram-view.lq-scroll`: readable text and a scroll hint instead of
a 22% thumbnail (D2 remainder). When the reply is an error and `figure.failed` is absent (the wiki), the reason
is the main view with the code folded under `코드 보기`, not the code itself.

## 5. Tables and text: `static/tableqa.js` (B)

### 5.1 Entry points (the one-line adoption for dashgrid, kanban, mdx, …)

```js
import { checkIn } from "./tableqa.js";
checkIn(root);                       // after the nodes are in the document; returns at once
```
`checkIn(root, { now = false, note = true })` queues `root` and, in `requestIdleCallback` (fallback
`setTimeout 60`), handles ≤ 8ms slices: every `.tablecard table` → `checkTable`; every `.md` paragraph, list
item and cell with an arrow glyph → `bindArrows`; nothing is read and written in the same slice twice (all reads
first, then class changes). A `ResizeObserver` on each `.tablewrap` re-checks on width change (debounced 150ms).
`now: true` runs synchronously (tests, print). Idempotent: a checked table carries `data-qa="1"` and the width
it was checked at.

```js
export function inspectTable(table, wrap)   // -> {items, counts}   reads only
export function repairTable(table, wrap, found) // -> changes[]     classes only
export function checkTable(card)            // inspect → repair → inspect → qaNote(card, record)
export function bindArrows(root)            // T5
export function qaNote(host, record)        // §6
```

### 5.2 What `inspectTable` reads

Rows read: those intersecting the wrap's viewport, plus the first 30, plus every `ceil(n/30)`-th (≤ 90 rows
whatever the size; a 1,000-row table costs the same as a 90-row one). Columns: all.

| rule | hard | test |
|---|---|---|
| `t_hscroll` | S | `wrap.scrollWidth > wrap.clientWidth + 1` |
| `t_cell_overflow` | H | `cell.scrollWidth > cell.clientWidth + 1` |
| `t_child_out` | H | a child's rect leaves its cell's rect by > 1 |
| `t_code_chopped` | S | a `code` in a cell wraps into pieces shorter than 12 characters (line boxes via `getClientRects().length` vs text length) |
| `t_token_wide` | S | a cell's longest unbroken run (no space, > 24 chars) and its column > 45% of the wrap |
| `t_head_forces` | S | a `th` whose text is > 1.6× its column's widest sampled body cell and the table scrolls |
| `t_head_x` | H | `th` left/right differ from the first body cell's by > 1 |
| `t_num_align` | S | a cell matching `^[-+]?[\d,.]+%?$` not right aligned |
| `t_small` | S | computed font size < 11px |
| `x_arrow_start` | S | an arrow glyph (`[→⇒↔←▶▷➜➔⟶]`) is the first glyph of a line box |

### 5.3 Ordered repairs (classes in `static/layoutqa.css`; stop as soon as nothing is left)

1. `tq-any` on cells with a wide token: `overflow-wrap:anywhere;white-space:normal;min-width:12ch` (T3; replaces
   the `td.wrap` `break-word`, which stays for old callers but `markdownTable` stops adding `min-width:220px`
   cells under 480px).
2. `tq-code` on cells with code: `code{overflow-wrap:normal;word-break:keep-all}` and `min-width:min(16ch,60vw)`;
   a code token longer than that may break only at `_ . / -` (zero-width `<wbr>` elements inserted after them,
   never inside a 12-character run) (T2).
3. `tq-headwrap` on the table: `th{white-space:normal;word-break:keep-all;vertical-align:bottom}` (T4).
4. Column floors: `tq-min-s|m|l` on `th` (6ch / 10ch / 16ch) from the column's median sampled width, numbers
   keep `white-space:nowrap` and right alignment (`n` class added when `t_num_align` fired).
5. `bindArrows`: the arrow and the end of the word before it (≤ 6 characters) are wrapped in
   `<span class="tq-nb">` (`white-space:nowrap`); text content is unchanged, so copy and search are unaffected (T5).
6. Still scrolling → `lq-scroll` on the wrap: right-edge fade (a `::after` gradient, gone at the scroll end via
   `lq-end`, toggled by one passive scroll listener) and, under the table, the hint `옆으로 밀어 더 보기`
   (`.lq-hint`, also `aria-describedby` of the wrap) (T1).
7. Wrap narrower than 480px and ≥ 5 columns or `scrollWidth > 2 × clientWidth`: the card gets `tq-cards` —
   each row a block, each cell a line `header: value` (`data-th` set once from the header text, shown by
   `td::before{content:attr(data-th)}`); a `표로 보기` / `카드로 보기` toggle sits in the note. Sorting, copy and
   the DOM order are untouched.
8. A cell still clipped (`max-width:360px` nowrap cells): `tq-clip` (ellipsis), `title` = full text, and
   Enter/click expands that cell (`tq-open`).

After repair `inspectTable` runs once more; what remains goes to `left`. `t_hscroll` with `lq-scroll` applied
counts as fixed (`옆으로 밀어 볼 수 있게 표시했습니다`), not as left.

## 6. The quiet state (one component, B)

`qaNote(host, record)` → one element, placed after the figure/table inside its card:

```
<p class="lq-note lq-pass|lq-fixed|lq-fallback|lq-unfixed" role="status">
  <span class="lq-word">자동으로 고친 항목 3개</span>
  <button class="btn quiet small" aria-expanded="false">자세히</button>
</p>
<ul class="lq-list" hidden> <li>겹쳐 보이던 선 6곳을 띄웠습니다</li> … </ul>
```
`pass`: `--f-meta`, `--ink3`, a check glyph, no button — present but silent. `fixed`: `--ink2`. `fallback` and
`unfixed`: `--warn` ink with a text label, never colour alone. Built with `h()`; no `innerHTML`, no style
attribute. Calling again replaces the previous note. Hidden in print except `fallback`/`unfixed` (one line).
Dashboard cards (`.dc-diagram`, `dashcards.js`) show only the glyph with the words as `title`/`aria-label`,
and the list in the existing `pop`.

## 7. Export, share, PDF, PPT (A)

One gate, inside `render()`, so every static path is covered without new call sites:

| path | change |
|---|---|
| `md.py` ~701, `faithful.py` `diagram()` → `figure_html` | uses `render()` (checked). Download link stays `to_svg(picture.scene, "auto")` — the checked scene. For `fixed`/`fallback`/`unfixed` a line `<p class="dg-qa">자동으로 고친 항목 N개</p>` (+ a closed `<details class="dg-src">` list for `left`) follows the picture; `pass` adds nothing to a file. `PAGE_CLASSES += {"dg-qa"}`; `PAGE_CSS` gets its rule. `qa.natural` → `dg-fig dg-wide` (already scrolls). |
| `faithful.py` counts | `diagrams_fixed`, `diagrams_unfixed` beside `diagrams_failed`; the export report sentence names them. |
| `slides.py` `_scene` / `_diagram_block` | `checked_scene(lang, text, view=int(BODY_W * 96))`; the block carries `qa`; `unfixed`/`fallback` adds the note line under the picture (14pt note style). |
| `visuals.check_fences` | unchanged (syntax only; layout is always shown, in some form). |
| `web_wiki_more.py` `draw` | body may hold `view` (int, snapped to `VIEWS`); `diagram.render(source, theme, view)`; `Drawn` gains `qa`; reply `{"svg","width","height","qa"}`. |
| PDF | printing goes through the same pages; `app.css` print rules gain `.lq-scroll::after,.lq-hint{display:none}` and `.tq-cards` falls back to the table (B). |

Static tables: `layout_qa.check_table(columns, rows, view, size=13) -> dict` (the §1 record, `what="table"`):
samples rows as §5.2 (first 30 + every k-th), per column `natural = max lk.width(cell)`,
`token = max lk.width(longest unbroken run)`; rules `t_token_wide` (token > 45% of view), `t_hscroll`
(Σ min(natural, 360) + padding > view), `x_arrow_start` (cannot be seen statically: always repaired).
Helpers: `bind_arrows(text)` replaces the space before an arrow glyph with U+00A0;
`soften(text, run=24)` inserts U+200B after `/ _ . - ? & =` inside runs longer than `run`.
- `wiki_share.table`, `chat_share._table`, `faithful.table` and `_chart_table`: cell text through `bind_arrows`;
  cells with a wide token get `class="any"` and the wrapper `class="scroll wide"` when `t_hscroll`
  (`wiki_share.CLASSES`/`faithful.CLASSES` += `"any"`, `"scroll wide"`, `"scroll fx-table wide"`,
  `"scroll fx-table fx-keep wide"`; page CSS: `.any{overflow-wrap:anywhere;min-width:12ch}`,
  `th{white-space:normal;word-break:keep-all}`, `.wide` shows `옆으로 밀어 더 보기` via `::after` on screen only).
- `slides.py`: `_column_widths` gains a floor per column from `token` (capped at 35% of `BODY_W`), cells go
  through `soften` + `bind_arrows`, and when Σ floors > `BODY_W` the font steps 12 → 10 → 9pt
  (`_row_height`/`_line_count` take the size). Still not fitting → the block carries
  `qa.left = [넓은 표: 열 N개 중 일부가 좁게 보입니다]`, shown as the table's note line.

## 8. Tests

A — `tests/test_layout_qa.py`, `tests/test_layout_qa_repair.py`, `tests/test_layout_qa_export.py`:
- one hand-built `Model` per rule that fires it, and its nearest clean neighbour that does not (21 rules);
  `border_distance` for every shape against points on `_port_y`/`_port_x`.
- record vs drawing: for the corpus, `Model` boxes/routes equal what `probe.boxes_of(scene.items)` finds.
- golden corpus: the 14 sources of `probe.py` copied into `tests/layoutqa_corpus.py`; after `checked_scene`:
  `hard == 0` for all; `flow_many_nodes` crossings ≤ 4 and `drift == 0`; `flow_wide_fanout` `min_text_px ≥ 11`
  or `natural`; `flow_cross_heavy` `collinear == 0`; `flow_self_loop` `self_loop_same == 0`; `er`
  `card_on_border == 0`; every clean P0 source renders the same bytes as before the change (existing goldens).
- determinism: `render` twice (fresh cache) → equal `svg` and equal `json.dumps(qa, sort_keys=True)`.
- seeded fuzz: `random.Random(seed)` for 200 seeds: 3–40 nodes, DAG + back edges + self loops + labels,
  TD/LR, with and without subgraphs; assert `state in {"pass","fixed"}` or (`fallback` with `hard == 0`);
  never an exception; `unfixed` fails the test and prints the seed.
- perf: a 200-box, 300-edge `Model` built directly (the parser caps at 60): `check` < 300ms (best of 3);
  `checked_scene` of the 40-node tree < 1.5s.
- export: `render(l, s, page=True).svg == to_svg(checked_scene(l, s)[0], "auto", None, True)[0]`; the download
  data URL decodes to `to_svg(checked_scene(...)[0], "auto")[0]`; `slides._diagram_block` svg likewise;
  share-page sanitizers accept `dg-qa`, `any`, `scroll wide` and nothing else new.
- tables: `check_table` on a long-URL table, a 12-column table, a 1,000-row table (< 30ms); `bind_arrows`,
  `soften` unit cases; PPT widths sum to `BODY_W` and no floor is below its token up to the cap.
- `/wiki/diagram` returns `qa` with the §1 keys.

B — `tests/test_layoutqa_js.py`, `tests/test_layoutqa_browser.py`, edits to `tests/test_static.py`:
- parse + run under the existing engine (`tests/test_chat_diagram.py`: `jsc -m`, else `node`, else skip):
  both modules import; `check()` on fixtures for each JS rule; `spreadPorts`, `assignTracks` (no avoidable
  crossing, ≥ 12 apart), `placeTag`, `needsFlip`, `summarize` shape; `RULES`/`WEIGHTS` ids equal the Python
  ones (the test imports `askdb.layout_qa`). `tableqa.js` must import under jsc without a DOM (no top-level
  `document` use).
- source checks in the style of `test_static.py`: no `innerHTML`, no `style=`/`.style.` except
  `style.setProperty("--`; the new files are listed in `PAGES`/`SCRIPTS`; `layoutqa.css` linked from
  `index.html`; `ask.js`, `wiki.js`, `dashcards.js`, `ui.js` table builders each call `checkIn(`.
- real browser: `webrender.find()` (skip when none) → `[path, "--headless=new", "--dump-dom",
  "--virtual-time-budget=6000", "--window-size=W,900", url]` against a loopback `http.server` serving
  `askdb/static` plus `tests/layoutqa_harness.html|.js` (the scratch `site/harness.js` moved in, calling
  `checkIn(out, {now: true})` and writing the records as JSON into `<pre id="qa">`). For `tables` and `boxes`
  at W = 360, 720, 1100: no hard item; every scrolling wrap has `lq-scroll`; no `x_arrow_start`; no code piece
  under 12 characters; every route point inside the stage; a `.lq-note` per table and figure.

## 9. Release notes outline (`docs/release-notes-<next>.md`, A drafts, B adds screens)

1. 그림과 표를 보여 주기 전에 검사하고 자동으로 고칩니다 (what the four states mean, where `자세히` is).
2. 그림: 가운데 맞춤, 선 간격, 자기 자신으로 가는 화살표, 관계 표기 위치, 넓은 그림의 방향 전환·줄 나눔, 자동 배치.
3. 표와 글: 긴 주소·코드·제목 줄바꿈, `옆으로 밀어 더 보기`, 좁은 화면의 카드 보기, 화살표가 줄 맨 앞에 오지 않음.
4. 공유·내보내기·PDF·발표 자료도 같은 검사를 거친 그림을 씁니다.
5. 아직 완전하지 않은 것 (§11, in plain words).

## 10. Who touches what (no file is shared)

| A (Python) | B (JS/CSS) |
|---|---|
| `askdb/layout_qa.py` (new) | `askdb/static/layoutqa.js`, `tableqa.js`, `layoutqa.css` (new) |
| `askdb/diagram_svg.py`, `askdb/diagram.py` | `askdb/static/wikidiagram.js` |
| `askdb/slides.py`, `faithful.py`, `wiki_share.py`, `chat_share.py`, `md.py` | `askdb/static/ask.js` (`markdownTable`), `ui.js`, `wiki.js`, `dashcards.js` (one `checkIn(` each) |
| `askdb/web_wiki_more.py` | `askdb/static/app.css`, `wiki.css`, `chat.css`, `index.html` |
| `tests/test_layout_qa*.py`, `tests/layoutqa_corpus.py` | `tests/test_layoutqa_js.py`, `tests/test_layoutqa_browser.py`, `tests/layoutqa_harness.*`, `tests/test_static.py` |
| `docs/release-notes-*` | — |

The only coupling is §1 (the record), §2.2/§2.3 (ids, weights) and the reply key `qa`. B must tolerate a
reply without `qa` (older server: no note); A must not depend on any JS.

## 11. What stays imperfect (say so in the notes)

- Crossings are reduced, not minimised (the problem is NP-hard); dense bipartite graphs keep some. They are
  listed under `자세히` as soft items, not hidden.
- The ladder fallback is tall and plain; a 60-box graph becomes a long column.
- Sequence diagrams and timelines are checked but have no alternative layouts yet: defects there are reported
  (`고치지 못한 항목`), not repaired.
- Python text widths are `look` estimates (conservative averages), not the reader's real font: a fallback
  font can still be a few px off. The in-page box view measures real boxes; the server picture cannot.
- Static files (share, PDF, PPT) cannot measure: tables there are repaired by rule (wrapping classes, break
  points, column floors), not verified after layout. PowerPoint's own line breaking can still differ.
- The table gate reads visible rows and a sample; a single extreme cell far down a 1,000-row table is caught
  only when it scrolls into view (the resize/scroll re-check then repairs it, with a visible reflow).
- The card view on phones changes how a table looks; it can be switched back, and is never used in print.
- One picture is laid out for one `view` bucket (360/680/1100); a pane resized between buckets shows the
  nearest one until the next render.
- Other branches (dashgrid, kanban, mdx) are covered only once they add the `checkIn(root)` line.
