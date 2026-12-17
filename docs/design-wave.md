# Design: `wave` — waveforms drawn as SVG (branch `wave-svg`)

Owner's request: "wave 파형도 SVG 형태로 잘 그려줘." A first-class fence language ```` ```wave ```` that draws
(1) digital timing diagrams (a WaveDrom-compatible subset), (2) analog / measured waveforms, (3) an audio-like
envelope-bar style. Server-drawn, deterministic, static SVG; the same picture in the chat, the wiki, dashboards,
share files, reports and slides (native shapes in .pptx).

Everything below was checked against the code of this worktree (0.8.9). Where this document deviates from the
lead's brief it says **Deviation** and why.

---

## 0. Decisions in one page

| # | Decision |
|---|---|
| D1 | Three new Python modules, not two. **Deviation:** `askdb/wave_base.py` (leaf: looks, constants, `Canvas` writer; imports only `look` and `diagram.esc`) exists because `diagram_svg` needs the wave class names at import time (`CLASSES`, `page_css`) while `wave_svg` must import `diagram_svg` (`Scene`). A leaf module breaks the cycle. `wave_svg.py` = door + digital; `wave_analog.py` = analog maths + analog layout. Plus `askdb/wave_data.py` (the only I/O: the project resolver using `db.run_query`). |
| D2 | `WaveScene(diagram_svg.Scene)` with `kind="wave"`, empty `items`, own `svg()/bounds()/readout()/pptx()`. Shared files get 1–4 line hooks (§11). |
| D3 | No new SVG tags and no new attributes in the share allow-list. Polylines are `<path d="M… L…">` (already matches `_D = [MLQAZ0-9 .\-]+`), curves use `Q`, hatches are one multi-segment path. No `transform`, no `clipPath`, no `polyline`, no `dominant-baseline`, no `style` attribute. Only additions: class names, download file names, one `data:` media type. |
| D4 | The renderer is tolerant: it mends what it can, draws, and writes what it mended **inside the SVG** (note lines at the bottom), so every export carries the note. It raises `DiagramError` only for "too big" and "nothing to draw". When lanes exist but cannot be drawn as waves it draws a **table** (name \| wave), never the code. |
| D5 | One picture everywhere: wrap into rows is decided by the scene (plot wider than 1040 px), not by the consumer. Narrower containers scroll horizontally (app: fade hint). |
| D6 | Project data (`from: result`, `from: table`) is resolved only where a resolver exists (answer hook, draw endpoint). The answer hook **freezes** the resolved envelope into the fence text of the stored answer, so share/export/PPT draw it with no data access. Unfrozen + no resolver = an honest box "프로젝트 자료가 필요한 파형입니다". No free SQL in a fence. |
| D7 | App: `static/wavediagram.js` shows the server SVG as `<img>` and overlays a cursor layer driven by `readout` JSON. CSS appended to `static/wiki.css` (where `.wk-diagram` lives; no new CSS file, so `index.html` and the `PAGES` set of `tests/test_static.py` do not change). |
| D8 | Signal strokes 1.5 px, hair lines 1 px, **every** coordinate of line geometry is `integer + 0.5`. Tick pitch 32 px (integer, even). Transitions are 6 px wide, centred exactly on the tick x. |
| D9 | Mixed digital + analog in one figure is supported (shared x range and gutter). Time alignment between them only when `tick: <time>` is declared. |
| D10 | Spectrum (FFT) is optional, last in B's order; the release may ship without it. |

---

## 1. Source grammar

A fence body is JSON-ish when its first non-blank character is `{`, otherwise the line DSL. Both produce the same
`Model` (§3). `MAX_SOURCE = 60_000` characters (frozen envelopes need room; `diagram.MAX_SOURCE` is 20 000).

### 1.1 WaveDrom subset (body starts with `{`)

Hand-written tolerant reader `wave_svg.read_json5(text) -> (value, line_of)`; no `eval`, no `json` module for input.

Tokens: `{ } [ ] : ,` · strings `"…"` / `'…'` with escapes `\\ \" \' \n \t \/ \uXXXX` · numbers
(`-?\d+(\.\d+)?([eE][+-]?\d+)?`) · bare words `[A-Za-z_$][\w$]*` (a key, or `true|false|null`) · comments `// …`
and `/* … */` · trailing commas allowed · one trailing `;` allowed. Depth ≤ 8. Anything else:
`DiagramError(line, "… 를 읽지 못했습니다")` → table fallback is impossible here, so this is one of the two raising
cases only when no `signal` could be read at all; otherwise the lanes read so far are drawn with a note.

| Key | Accepted | Notes |
|---|---|---|
| `signal` | array of lane `{name, wave, data, node, period, phase}`, group `["name", …]` (depth ≤ 3), spacer `{}` | `data`: array of strings/numbers, or one string split on whitespace. `period` > 0 (default 1), `phase` number (default 0). Unknown lane keys ignored. |
| `edge` | array of strings `"a~>b label"` | §2.4 |
| `head`, `foot` | `{text, tick, tock, every}` | `text` a string; a JsonML array (`['tspan', …]`) is flattened to its text. |
| `config` | `{hscale, skin}` | `hscale` int 1–8. `skin` accepted and ignored (the theme is the page's). |
| `assign`, `reg` | — | "이 종류(논리 회로·레지스터 그림)는 아직 그리지 못합니다" → `DiagramError(..., "unsupported")`. |
| other keys | ignored | one note "알 수 없는 항목을 건너뛰었습니다: key, …". |

### 1.2 Line DSL

One statement per line. Blank lines and lines starting with `#` or `%%` are ignored. Keys are case-insensitive;
Korean and English keys are equal. A lane name that contains `:` or equals a key is written in double quotes.

| Line form | Meaning |
|---|---|
| `제목: 글` / `title: 글` | Title (≤ 120 chars). |
| `이름: WAVE [attr…] [\| 라벨들]` | A digital lane. `WAVE` is the first token (chars of §2.1, plus repeat sugar). Attributes: `period=2` `phase=0.5` `node=..a.b`. Labels after `\|`: split on `,` when a comma is present, otherwise on whitespace (`\| A B` or `\| 헤더, 주소 0x10`). |
| `"D[7:0]": x=.=.x \| A B` | Quoted name. |
| `[그룹 이름]` | Starts a group; ends the previous one (groups do not nest in the DSL; nesting is JSON-only). |
| `[/]` or `[]` | Ends the group. |
| `---` | A spacer lane (WaveDrom `{}`). |
| `edge: a~>b 글` | An arrow between node letters (§2.4). One per line. |
| `marker: 3.5 글` | A vertical dashed line at tick 3.5 (or a time, `35ns`, when `tick:` is set) across all lanes, label on top. |
| `span: 2-5 글` / `span: a-b @clk 글` | A dimension arrow between two ticks or two node letters; in the span band above the lanes, or just above lane `clk` with `@clk`. Use for setup / hold / skew. |
| `head: 글` · `head: tick 0` · `head: tock 1 every 2` | As WaveDrom `head`; parts may be combined: `head: tick 0 every 2 \| 글`. `foot:` the same below. |
| `tick: 10ns` | The time of one tick. Enables time units in markers, spans, the readout, and analog alignment. |
| `config: hscale 2, pitch 32, wrap 24, grid off, lane 32, names 160` | `hscale` 1–8 · `pitch` even 16–64 (px per tick at hscale 1) · `wrap` ticks per row or `off` · `grid on\|off` · `lane` 24–48 px · `names` gutter cap 48–240 px · `skin …` ignored. |
| `note: 글` | A note line under the figure (≤ 200 chars, ≤ 4). |

Repeat sugar (DSL only, expanded before anything else): `c{n}` = `c` followed by `n−1` dots (`p{8}` = `p.......`);
`(abc){n}` = `abc` repeated `n` times. `n` 1–2000. (A bare digit cannot be a repeat count: `3`–`9` are bus colours.)

Analog statements (a figure may hold only these, or mix them with digital lanes):

| Line form | Meaning |
|---|---|
| `analog: [이름]` | Opens an analog lane; following `trace`/`csv`/`from` lines belong to it until the next `analog:` or digital lane. Without it, the first `trace` opens an unnamed lane. Analog settings written before any `analog:` are the figure's defaults; after one, that lane's. |
| `trace 이름: sin freq=1k amp=1.5 offset=0 phase=0 noise=0.1 seed=7` | A generator: `sin square tri saw pulse step decay chirp noise dc`. Parameters §6.1. |
| `trace 이름: 0 0.5 1 0.5 0 dt=1ns` | Inline samples (spaces or commas, optional `[ ]`); `dt=` (default 1) or `t0=`. Pairs `(t,v)` are not supported; use `csv:`. |
| `csv: t=time v=vout,vin` … `end` | A CSV block: the lines up to a line `end` (or the end of the source). First row is the header; delimiter `,` `;` or tab; `t=` default the first column, `v=` default all the others. |
| `from: result t=col v=a,b` | The answer's own result table (`t=` optional: row index). |
| `from: table schema.name t=col v=a,b` | A project table. Identifiers must match `[A-Za-z_가-힣][\w가-힣]*` (each part); `t` must be numeric. |
| `trace 이름: env t=0..0.0052 n=1200000 mean=1.2031 rms=1.331` + lines of `lo/hi` pairs | A **frozen envelope** (written by `freeze`, §6.6; not for hand writing). Continuation lines are the following lines made only of `number/number` tokens. |
| `x: [라벨] 단위` · `y: [라벨] 단위` | Axis label and unit (last token is the unit; `x: 시간 s`, `y: V`). |
| `style: stacked\|overlay\|bars\|spectrum` | Default `stacked` (one lane per trace). |
| `interp: linear\|step` | Default `linear`. |
| `measure: min max pp mean rms period freq duty` | Measurements written under each lane (§6.4). |
| `cursor: 1.2us 3.4us` | One or two cursors A, B with Δ boxes. |
| `range: 0..5us` · `yrange: -1..1` | Zoom (`a-b` is also read when both are non-negative). |
| `height: 160` · `width: 720` | Lane height 60–320 px; plot width 320–1040 px (pure-analog figures; ignored when digital lanes set the width). |

Numbers with SI prefixes everywhere a quantity is read: `f p n u µ m k M G`, then optional unit letters
(`10ns`, `1k`, `1.5V`, `3.3mV`). `m` is milli, `M` mega. A prefix letter alone after a number is a prefix (`5m` = 0.005).

---

## 2. Digital semantics and geometry

### 2.1 Wave characters

Rails of a lane whose top is `T`: `hi = T + 6.5`, `lo = T + 26.5`, `mid = T + 16.5` (signal height 20, lane 32).

| Char | State | Drawn | Edge into it |
|---|---|---|---|
| `p` / `n` | clock | high first half then low (`n`: low then high), per cell | vertical at the cell start and at mid cell |
| `P` / `N` | clock + arrow | same, with an arrowhead on the first (active) edge of every cycle | vertical |
| `h` / `l` | high / low | flat on `hi` / `lo` | vertical |
| `H` / `L` | high / low + arrow | same, arrowhead on the edge when the level changed | vertical |
| `1` / `0` | high / low | flat on `hi` / `lo` | sloped (6 px) |
| `z` | high impedance | flat on `mid`, dashed `4 3`, muted | sloped |
| `u` / `d` | pull-up / pull-down | flat on `hi` / `lo`, dotted `1 3`, muted | sloped |
| `x` | unknown | hexagon cell, `paper2` fill + 45° hatch | sloped (cross) |
| `=` `2` | bus, neutral | hexagon cell, takes the next `data` label | sloped (cross) |
| `3`–`9` | bus, coloured (§5) | hexagon cell, takes the next `data` label | sloped (cross) |
| `.` | extend | the previous state goes on (a clock keeps ticking) | none |
| `\|` | gap | the previous state goes on, with a break glyph at the cell centre | none |

A leading `.` or `|` has nothing to extend: it is read as `x` (note). Every `=`/`2`–`9` character starts a **new**
cell even when the previous one is also a bus (so `==` is two values). `x` after `x` merges.

### 2.2 Coordinates (all testable through `Layout`)

```
P    = pitch * hscale                 # px per tick; pitch default 32, even; P <= 256
X0   = PADL + indent + NAME_W + 10 + 0.5        # the x of tick 0, always integer + 0.5
x(k) = X0 + k * P                     # tick k of the figure (k may be fractional for markers)
xl(i) = sx(X0 + (i * period - phase) * P)       # the start of character i of a lane; sx(v) = floor(v) + 0.5
W    = X0 - 0.5 + ticks * P + PADR    # the SVG width, an integer (PADL 12, PADR 16)
```

`ticks = max over lanes of ceil(len(wave) * period − phase)`, after padding (§7). A lane's geometry is clipped
analytically to `[x(0), x(ticks)]` (all traces are x-monotone polylines: interpolate at the boundary); no clipPath.

**Transition rule (the one the tests check).** A change at character `i` is centred on `xl(i)`:
- sloped family (`0 1 z u d x = 2-9` on both sides): each drawn slope runs from `(xl(i) − 3, rail_from)` to
  `(xl(i) + 3, rail_to)`; its midpoint x is exactly `xl(i)`.
- clock family on either side (`p n P N h l H L`): one vertical segment at `x = xl(i)`.
- a clock's mid-cell edge: vertical at `sx((xl(i) + xl(i+1)) / 2)` (exact when `P·period` is even).

Rails of a state: `0,l,d → {lo}` · `1,h,u → {hi}` · `z → {mid}` · bus/`x` → `{hi, lo}`. For a sloped transition
every rail of the left state is joined to every rail of the right state, except bus→bus, which is the cross
`(x−3,hi)→(x,mid)→(x+3,lo)` and `(x−3,lo)→(x,mid)→(x+3,hi)`.

**Bus cell polygon** between characters `a` and `b` (the cell's own outline carries its stroke):

```
left  = [(xa, mid)]                 if the neighbour on the left is a bus/x      # shared vertex at the tick
        [(xa - 3, rail(prev))]      if it is a single-rail state (then (xa + 3, hi) and (xa + 3, lo) follow)
        open (xa, hi) / (xa, lo)    at the start of the lane, a row break or the clip edge (no closing stroke)
right = mirrored with xb
points = left, (xa + 3, hi), (xb - 3, hi), right, (xb - 3, lo), (xa + 3, lo)
```

Consecutive bus cells therefore meet at exactly `(x(k), mid)`. An open end is drawn as fill polygon (class without
stroke, `wv-f*`) plus two polylines (top and bottom), so no vertical stroke appears at the cut.

**Clock cell** from `xa` to `xb`, `xm` the mid edge: `p`: `(xa,lo)→(xa,hi)→(xm,hi)→(xm,lo)→(xb,lo)`; `n` mirrored.
The lane's level states and clocks are emitted as **one polyline per run of the same line style** (solid, dashed
`z`, dotted `u/d`), which keeps the element count and the .pptx shape count low.

**Arrowhead** of `P N H L` on a rising edge at `x`: filled triangle `(x, mid−5) (x−4, mid+3) (x+4, mid+3)`; falling:
mirrored in y. **Gap glyph** at the cell centre `c`: a paper mask rect `(c−5, T+3, 10, 27)` then two strokes
`(c−5, lo+3)→(c−1, hi−3)` and `(c+1, lo+3)→(c+5, hi−3)` (straight double slash: `_D` has no cubic commands).

**Hatch of `x`**: lines of slope −1 spaced 6 px, anchored to the figure (`c ≡ X0 (mod 6)`) so neighbouring cells
line up: for each `c`, the segment `(c, lo)→(c + 20, hi)` clipped to `x ∈ [xa + 3, xb − 3]`. One
`<path class="wv-hatch">` per `x` run (`M… L… M… L…`).

**Labels in bus cells**: 11 px sans, baseline `mid + 4`, centred at `(xa + xb) / 2`. `avail = (xb − xa) − 12`.
If `measure(label) ≤ avail`: the label. Else the longest prefix `k ≥ 1` with `measure(prefix + "…") ≤ avail`,
and the full label in a `<title>` (`<g class="wv-t"><title>…</title><text …/></g>`). If not even one character
fits: no text, the `<title>` on a `<g>` around the cell polygon. More cells than labels: the rest stay empty;
more labels than cells: dropped with a note (§7).

**Pixel snapping**: every x and y of a stroke is `integer + 0.5`; stroke widths are 1 (hair) or 1.5 (signal).
Rect fills (masks, bars, table cells) use integer coordinates. `fmt()` prints one decimal at most.

### 2.3 period, phase

`period`: each character spans `period` ticks (`0.5` allowed; a clock needs `P·period` even, otherwise the mid
edge is snapped and a note says so). `phase`: the lane is shifted **left** by `phase` ticks (WaveDrom's meaning;
negative shifts right). What leaves the plot is clipped; the uncovered part at an end is empty.

### 2.4 Edges (arrows between nodes)

`node=..a.b`: the letter at index `i` names the point `(xl(i), mid)` of that lane. Letters `A–Z a–z`, each at most
once in a figure (a second use: note, the first wins). The letter itself is never drawn; a used node gets a dot
(r 2.5, `wv-node`).

Edge string: `FROM SHAPE TO [label]`, `SHAPE` = optional `<`, a body, optional `>`.

| Body | Path from `a=(ax,ay)` to `b=(bx,by)` |
|---|---|
| `-` | straight `M a L b` |
| `~` | S curve `M a Q (mx,ay) (mx,my) Q (mx,by) b`, `m` the midpoint |
| `-~` | leaves level, curves in `M a Q (bx,ay) b` |
| `~-` | curves out, arrives level `M a Q (ax,by) b` |
| `-\|` | `M a L (bx,ay) L b` |
| `\|-` | `M a L (ax,by) L b` |
| `-\|-` | `M a L (mx,ay) L (mx,by) L b` |
| `+` | straight with a bar (4 px tick) at both ends: a plain dimension |

Arrowheads (8 long, 7 wide, `wv-ehd`) at `b` for `>`, at `a` for `<`; the line stops 7 px short under a head.
Unknown body: drawn as `-` (with the head if `>` is present), note. Unknown node letter: the edge is dropped, note.

**Edge labels**: a box `measure(label) + 8` wide, 16 high, paper mask under 11 px text, centred on the path's
midpoint. Placement is deterministic: edges in source order; candidate vertical offsets of the box centre
`−10, +12, −26, +28, −42, +44`; the first candidate whose box overlaps no already placed label box, no node dot
and stays inside the SVG wins; otherwise the first candidate. Labels longer than 40 chars are shortened (`<title>`).

---

## 3. Data structures (`wave_svg.py`)

```python
@dataclass(frozen=True)
class Lane:   name: str; wave: str; data: tuple[str, ...] = (); node: str = ""; period: float = 1.0; phase: float = 0.0
@dataclass(frozen=True)
class Group:  name: str; items: tuple            # Lane | Group | None (None = spacer)
@dataclass(frozen=True)
class Edge:   a: str; b: str; shape: str; label: str = ""
@dataclass(frozen=True)
class Mark:   at: float; label: str = ""         # in ticks
@dataclass(frozen=True)
class Span:   a: float | str; b: float | str; lane: str | None = None; label: str = ""
@dataclass(frozen=True)
class Rail:   text: str = ""; tick: int | None = None; tock: int | None = None; every: int = 1
@dataclass(frozen=True)
class Model:
    title: str = ""; items: tuple = (); edges: tuple[Edge, ...] = (); marks: tuple[Mark, ...] = ()
    spans: tuple[Span, ...] = (); head: Rail = Rail(); foot: Rail = Rail()
    config: tuple = ()                           # sorted (key, value) pairs: hscale, pitch, wrap, grid, lane, names
    tick_time: float | None = None
    analog: tuple = ()                           # wave_analog.LaneSpec, in order
    notes: tuple[str, ...] = ()                  # what was mended, in Korean
    def core(self) -> "Model": ...               # title, items, edges, head, foot, hscale only (what WaveDrom holds)

def parse(source: str) -> Model                  # tolerant; DiagramError only: too_big, empty, unsupported
def repair(source: str) -> tuple[str, list[str]] # the source with the text-level mends applied, and the notes
def to_wavedrom(model: Model) -> str             # strict JSON, json.dumps(indent=2, ensure_ascii=False), fixed key order
def scene(source: str, data=None) -> WaveScene   # the door; `data`: a resolver (§6.6) or None
def problem(source: str) -> str | None           # for visuals.check_fences: why it is not a waveform picture, or None
def freeze(source: str, data) -> tuple[str, int] # `from:` lines replaced by frozen data; how many were frozen
def figure_html(source: str, number: int = 1, download: bool = True) -> tuple[str, bool]
def app_reply(source: str, theme: str, data=None) -> dict   # what POST /wiki/diagram answers for lang "wave"
def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]

@dataclass
class Layout:                                    # the geometry the tests read; built by lay_out(model, data)
    width: int; height: int; x0: float; pitch: int; ticks: int; gutter: int   # width == gutter + ticks*pitch + PADR per row
    rows: list        # [RowBox(t0, t1, x0, x1, y0, y1)]  one per wrapped row
    lanes: list       # [LaneBox(name, row, top, hi, lo, mid, cells)]  cells: [(t_start, t_end, state, label, shown)]
    transitions: list # [(lane_index, char_index, x, kind)]  kind "slope" | "edge"
    labels: list      # [Box(x0, y0, x1, y1, words, look)]  every text drawn, for the layout checks
    degraded: str | None                          # "table" when the fallback table was drawn

class WaveScene(diagram_svg.Scene):              # kind "wave"; items stays []
    model: Model; layout: Layout; canvas: wave_base.Canvas
    def svg(self, theme="auto", paper=None, page=False) -> tuple[str, int, int]
    def bounds(self) -> tuple[float, float, float, float]     # (0, 0, width, height)
    def readout(self) -> dict                                 # §9
    def pptx(self, shapes, x_in, y_in, w_in, h_in) -> None    # §10
```

`scene.title` is left empty (we draw the title ourselves; `to_svg`'s own title logic never runs), `scene.desc` is a
Korean description ("신호 5개, 16틱. clk: 클럭. data: 값 0xA5 …", ≤ 1500 chars) that goes to `<desc>`.

---

## 4. Layout

Vertical stack, top to bottom (all integers):

| Band | Height | Content |
|---|---|---|
| pad | 12 | |
| title | 30 if a title | `wv-title` (serif 20), left at `PADL` |
| head text | 20 if `head.text` | centred over the plot |
| span band | 22 × rows | spans without `@lane`, packed greedily into rows by x interval (source order) |
| tick numbers | 16 if `head.tick/tock` | `tick`: number at the tick line; `tock`: at the cell centre; every `every`-th |
| lanes | `lane` (32) each; group header 20; spacer 12; +18 headroom above a lane that owns a `@lane` span | |
| foot numbers / text | 16 / 20 | as head |
| analog lanes | §6.3 | |
| notes | 18 per line + 8 | `wv-note`, wrapped to the SVG width |
| pad | 12 | |

**Name gutter.** `NAME_W = clamp(max(measure(name, 12, weight 500)) + 2, 48, names_cap)` (`names_cap` default 180).
Names are right-aligned at `X0 − 10.5`, baseline `mid + 4`. A longer name is shortened with `…` and carries a
`<title>`. Groups: a header row with the group name (`wv-grp`, start-aligned at `PADL + 10·depth`) and a bracket,
a vertical hair line at `x = PADL + 10·depth + 3.5` from the header's bottom to the last lane's `lo`, with a 4 px foot.
`indent = 10 · max depth`. No rotated text (no `transform` in the allow-list).

**Grid.** A hair line (`wv-grid`) at every tick `x(k)`, from the first lane's top to the last lane's bottom; `grid off`
removes it. Head/foot numbers: 11 px mono, `wv-tick`; a number is skipped when it would overlap the previous one
(`measure + 4 > every·P`: then `every` is doubled until it fits; note-free).

**Markers.** Dashed vertical line `wv-mark` at `x(at)` over all lanes; its label (11 px) above the lanes in the tick
band, centred, bumped right by its width if it overlaps the previous marker label.

**Spans (setup / hold / skew).** Ends are tick numbers or node letters (`x` of the node). Drawn as a dimension:
two extension hair lines (`wv-ext`) from the dimension line down to the lane's `hi − 2` (or to the first lane's top
for band spans), the dimension line (`wv-span`) with a filled head (6 × 5) at each end pointing outward-in; when the
span is narrower than 28 px the heads sit outside pointing inward. The text (11 px) is centred above the line; if it
is wider than the span it is placed to the right of the right head, start-aligned. With `tick:` set and no number in
the label, the measured time is appended: `setup 20 ns`.

**Wrap.** `plot = ticks · P`. If `config wrap N`: rows of `N` ticks. Else if `plot > 1040`: rows of
`chunk = floor(1040 / P)` ticks, rounded down to a multiple of `max(2, head.every)`. Rows are stacked with a 24 px
gap; each row repeats the name gutter, grid and tick numbers; the width is that of a full row. A bus cell cut by a
row break is drawn with open ends on both sides and its label is repeated in each part where it fits. Markers and
spans are drawn in the row that holds them (a span crossing a break is split with open ends). An edge whose two
nodes are in different rows is not drawn: note "줄이 나뉘어 화살표 N개를 그리지 않았습니다." `wrap off` disables
wrapping (limit: `plot ≤ 16 000`).

**Narrow widths.** The SVG keeps its intrinsic width. Pages: `.dg-scroll{overflow-x:auto}` already scrolls; a figure
wider than 1100 px gets `dg-fig dg-wide`. App: `.wv-view` scrolls and shows a right-edge fade while more is to the
right (§9.3). Print/PPT: the wrap rule bounds the width to `gutter + 1040 + 16`, which fits a page/slide at scale ≥ 0.6.

**Minimum text size** 11 px everywhere. Text never leaves its cell (bus labels), the gutter (names) or the SVG.

**Limits** (`wave_base.LIMITS`): source 60 000 · digital lanes 64 · ticks 2 000 · lanes × ticks 16 000 · name 60 ·
label 40 · edges 60 · markers 20 · spans 20 · group depth 3 · analog traces 12 (overlay 6) · inline or CSV samples
20 000 per trace · generator points 20 000 · notes shown 6 ("외 N건"). Over a lane/tick/sample limit:
`DiagramError(line, "신호는 64개까지입니다.", "too_big")` and the like. The final SVG must pass `svg.safe`
(≤ 300 000 chars): §6.5 keeps analog traces inside a byte budget; if the digital part alone exceeds it → `too_big`.

---

## 5. Looks and colours (`wave_base.py`)

`LOOKS: dict[str, dict]` in the shape of `diagram_svg.LOOKS` (`fill`, `stroke`, `sw`, `dash`, `font`, `size`,
`weight`, `track`, plus `opacity` for band fills). Colour roles are look tokens (`--dg-*`), or `s1`…`s6` =
the look's `series` colours, published as `--wv-s1`…`--wv-s6`. The class of an element is `wv-<name>`; one class per
element.

| Name | Spec | Used for |
|---|---|---|
| `bg` | fill paper | background (standalone only) |
| `grid` | stroke grid, 1 | tick grid, analog grid |
| `sig` | stroke ink, 1.5, no fill | levels, clocks, open bus edges |
| `sig-z` | stroke muted, 1.5, dash `4 3` | `z` |
| `sig-pu` | stroke muted, 1.5, dash `1 3` | `u` `d` |
| `b2` | fill node, stroke ink 1.5 | `=` `2` |
| `b3`…`b9` | fill `<tone>-t`, stroke `<tone>` 1.5 | tones in order: orange, blue, teal, purple, red, green, gray |
| `bx` | fill paper2, stroke muted 1.5 | `x` cell |
| `f2`…`f9`, `fx` | the fills of the above, no stroke | cells with an open end |
| `hatch` | stroke muted, 1 | `x` hatch |
| `arw` | fill ink | clock arrowheads |
| `mask` | fill paper | under labels and gap glyphs |
| `gap` | stroke ink, 1.5 | gap strokes |
| `mark` | stroke acc, 1, dash `5 4` | markers |
| `cur` | stroke focus, 1 | static cursors (analog `cursor:`) |
| `span`, `ext` | stroke muted 1 / stroke rule2 1 | dimension line / extension lines |
| `shd` | fill muted | dimension heads |
| `e`, `ehd`, `node` | stroke acc 1.2 no fill / fill acc / fill acc | edges, their heads, node dots |
| `brk` | stroke rule2, 1 | group bracket |
| `axis`, `zero` | stroke axis 1 / stroke rule2 1 dash `2 3` | analog axes / zero line |
| `tr1`…`tr6` | stroke s1…s6, 1.5, no fill; `tr4`–`tr6` dash `6 3` | analog traces |
| `bd1`…`bd6` | fill s1…s6, opacity .28 | frozen envelope bands |
| `fl1`…`fl6` | fill s1…s6 | audio bars |
| `frame`, `tbl`, `tblh` | fill wash stroke rule2 1 dash / fill node stroke rule 1 / fill wash stroke rule 1 | "needs data" box, fallback table |
| `title` | serif 20 ink | title |
| `name` | sans 12 w500 ink | lane names |
| `grp` | sans 11 w600 soft, track .04 | group names |
| `val` | sans 11 ink | bus labels |
| `tick`, `axl`, `meas` | mono 11 soft / soft / muted | tick numbers, axis labels, measurements |
| `lbl` | sans 11 muted | edge, marker, span labels |
| `leg`, `note`, `code` | sans 12 soft / sans 12 soft / mono 12 ink | legend, notes, table cells |

Colour is never the only carrier: a bus cell is identified by its label; tints differ from the neutral cell by fill
**and** outline colour; `x` is hatched; `z` is at mid height and dashed; `u`/`d` dotted; overlay traces 4–6 are dashed
and every trace is named at its right end and in the legend. The bus tone order (orange, blue, teal, purple, red,
green, gray) alternates warm/cool so neighbours `3`,`4`,`5` differ in hue family and lightness.

```python
CLASSES: frozenset[str]            # {"dg-svg wv-svg", "wv-lane", "wv-e", "wv-a", "wv-t", *("wv-" + n for n in LOOKS)}
def rules() -> str                 # ".wv-svg{--wv-s1:…}" + "@media screen and (prefers-color-scheme:dark){.wv-svg{…}}"
                                   # + ".dg-svg .wv-<name>{…}" for every look; for a page that holds diagram_svg.page_css()
def css(theme="auto", paper=None) -> str   # standalone: ".dg-svg{--dg-…;font-family}" (+ dark media when auto) + rules()
```

`css()` builds the `--dg-*` variables itself from `look.colours(mode)` in the same format as `diagram_svg._vars`
(it cannot import `diagram_svg`); a test asserts the two give the same variable text. Dark/light/print therefore
behave exactly as for diagrams: `auto` follows the reader's system, print stays light.

Root element: `<svg xmlns="http://www.w3.org/2000/svg" class="dg-svg wv-svg" width="W" height="H" viewBox="0 0 W H"
role="img" aria-label="…"><title>…</title><desc>…</desc>` then `<style>` + `<rect class="wv-bg">` when not `page`.

### 5.1 `Canvas` — the shared writer (specified here so either implementer can write it; A owns it and lands it first)

```python
class Canvas:
    items: list
    def line(self, x1, y1, x2, y2, look)
    def pl(self, points, look)                    # open polyline -> <path class d="Mx yLx y…">
    def pg(self, points, look)                    # closed -> <polygon class points="x,y x,y …">
    def segs(self, segments, look)                # [(x1, y1, x2, y2)] -> one <path d="Mx yLx yMx yLx y…">
    def curve(self, start, quads, look)           # quads: [(cx, cy, x, y)] -> <path d="Mx yQcx cy x y…">
    def rect(self, x, y, w, h, look, rx=0)
    def dot(self, cx, cy, r, look)                # <circle>
    def text(self, x, y, words, look, anchor="start", tip=None)   # tip: full words -> <g class="wv-t"><title>…
    def open(self, cls, tip=None) ; def close(self)               # <g class="wv-lane|wv-e|wv-a">, optional <title>
    def boxes(self) -> list[tuple]                # (x0, y0, x1, y1, words, look) of every text: measure(), size, anchor
    def svg(self, width, height, name, desc, theme="auto", paper=None, page=False) -> str
    def pptx(self, shapes, x_in, y_in, w_in, h_in, width, height) -> int      # shapes added
def fmt(v) -> str ; def sx(v) -> float ; def measure(words, look) -> float ; def shorten(words, look, most) -> tuple[str, bool]
```

All words go through `diagram.esc` (which also keeps `svg.safe` from reading a label as `on…=`, `data:`, `@import`).
Text `y` is the baseline. Numbers through `fmt` (≤ 1 decimal). Same items → same bytes.

---

## 6. Analog (`wave_analog.py`)

### 6.1 Sources → `Series`

```python
@dataclass(frozen=True)
class Series: name: str; t: tuple | None; v: tuple; t0: float = 0.0; dt: float = 1.0   # t None => uniform t0 + i*dt
              env: tuple | None = None      # frozen: ((lo, hi), …) over [t0, t1]; then v is ()
              n: int = 0; mean: float | None = None; rms: float | None = None; approx: bool = False
@dataclass(frozen=True)
class LaneSpec: name: str; traces: tuple; style: str; interp: str; measure: tuple; cursors: tuple
                xunit: str; xlabel: str; yunit: str; ylabel: str; xrange: tuple | None; yrange: tuple | None; height: int
def parse_quantity(text) -> float                      # "1.5k" "10ns" "3.3mV" "5µ"; ValueError otherwise
def si(value, unit="", digits=4) -> str                # 0.0000012 -> "1.2 µ" + unit; prefixes f p n µ m (none) k M G
def generate(kind, params, t0, t1, n) -> Series        # deterministic; noise: random.Random(seed) gauss
def read_csv(lines, t=None, v=None) -> list[Series]
def from_table(result: dict, t, v) -> list[Series]     # {"columns", "rows"} of a chat answer
```

Generators (all take `amp=1 offset=0 freq=1 phase=0` (phase in degrees) `noise=0 seed=0`): `sin`; `square duty=0.5`;
`tri`; `saw`; `pulse width= delay= period=` ; `step at=`; `decay tau=` (`amp·exp(−t/tau)`, with `freq` a damped sine);
`chirp f0= f1=`; `noise`; `dc`. Points `n = min(20 000, 4 · plot width)` over `range` (default: 5 periods of the
lowest `freq`, else `0..1`).

### 6.2 Axes

`nice(lo, hi, target) -> (start, step, count)`: `raw = (hi − lo)/target`; `step` = the smallest of `{1, 2, 5} · 10^k`
≥ `raw`; ticks are `n · step` for integer `n` covering `[lo, hi]`, each rounded to 12 significant digits. Targets:
x `clamp(plot_w // 90, 2, 10)`, y `clamp(lane_h // 32, 2, 6)`. The y range is the data range widened to tick
multiples (or `yrange`). One SI prefix per axis, chosen from the largest absolute tick; labels are mantissas
(`0 0.5 1 1.5`) and the unit with prefix is written once (`ms`, `mV`) at the axis end: x unit right-aligned under the
plot's right end, y unit at the top of the lane next to the name. No rotated text.

### 6.3 Lane layout

`build(specs, x0, plot_w, top, resolver, tick_time=None, ticks=None) -> AnalogLayout` (the interface the door calls):

```python
@dataclass
class AnalogLayout:
    height: int                         # px used from `top`
    gutter: int                         # the gutter width it needs (name, y tick labels); the door takes the max and calls again
    readout: list[dict]                 # §9, one per trace
    notes: list[str]
    def draw(self, canvas: Canvas) -> None
```

- `stacked`: one lane per trace, `height` (default 120) + 8 gap; `overlay`: one lane (default 220) with a legend row
  (line sample 18 px + name, wrapped) above it; `bars` §6.7; `spectrum` §6.8.
- Each lane: frame-less; y axis line at `x0`, x axis at the lane bottom of the **last** lane only (tick labels below),
  horizontal grid lines at y ticks, a dotted zero line when 0 is inside the range. Name at the gutter left, top of lane;
  y tick labels right-aligned at `x0 − 6`.
- Trace: `linear` → one polyline through the reduced points; `step` → hold the value until the next sample
  (horizontal then vertical). Each trace's name is also written at its right end (`x1 + 4`, at the last value's y,
  bumped apart 12 px when two collide) — this adds `PADR = max(16, widest name + 8)`.
- Pure-analog figure: `plot_w` default 720. Mixed figure: `plot_w = ticks·P` of the digital part (first row only; a
  mixed figure never wraps: if the digital part would wrap, analog lanes are drawn at 1040 and a note says the time
  axes are separate). With `tick:` the analog x range defaults to `[0, ticks·tick_time]`, so lanes align.
- Measurements (§6.4) under each lane: one `wv-meas` line per trace, `vout  min −1.62 V · max 1.71 V · rms 1.07 V ·
  f 1 kHz`, wrapped to the plot width. A value from reduced data is written with `≈`.
- Cursors: vertical `wv-cur` lines across all analog lanes, tags `A 1 ms` / `B 2 ms` above the first lane, a box
  between them `Δt 1 ms · 1/Δt 1 kHz`; in the measurement line of each trace `A 0.12 V · B −0.33 V · Δ −0.45 V`
  (values linearly interpolated; from an envelope: the bucket's mid with `≈`).

### 6.4 Measurements

Over the samples inside `range` (time-weighted, trapezoid; for uniform samples this is the plain formula):
`min`, `max`, `pp = max − min`, `mean = ∫v dt / T`, `rms = sqrt(∫v² dt / T)`. Crossing-based, with
`mid = (max + min)/2` and hysteresis `h = 0.05 · pp`: the detector is armed when `v < mid − h` and fires a rising
crossing when `v ≥ mid` (time linearly interpolated between the two samples); falling crossings symmetrically.
`period` = mean spacing of consecutive rising crossings (needs ≥ 2, else `—`); `freq = 1/period`; `duty` = time with
`v ≥ mid` between the first and last rising crossing, divided by that duration. A frozen envelope uses its stored
`n/mean/rms`, takes `min/max` from the buckets, and runs the crossing detector on bucket mids (`≈`).

### 6.5 Reduction (the envelope)

```python
def reduce(series: Series, t0: float, t1: float, columns: int) -> list[tuple[float, float]]
```

Bucket of a sample: `b = min(columns − 1, floor((t − t0) / (t1 − t0) · columns))`. In one pass, in time order, each
bucket keeps the indices of its **first, min, max, last** sample; the output is, bucket after bucket, those (up to
four) samples in index order without repeats. `columns = plot_w` (one bucket per pixel column).

Why peaks are kept: the min and the max sample of every bucket are emitted unchanged, so the global extremes (each of
which is the extreme of its own bucket) are emitted; inside one pixel column the drawn polyline spans exactly
`[min, max]` of that column, as the full polyline would; between columns the drawn segment joins the last sample of
one bucket to the first of the next, which are truly adjacent samples, so no segment is invented. The picture differs
from the full polyline only inside a column, below one pixel. A series with `n ≤ 4 · columns` is not reduced.

Byte budget: the traces of a figure may use 180 000 characters of path data. If the estimate (`points × 12`) is over,
`columns` is halved (2 px buckets, …, not below 180) until it fits; the note "점이 많아 구간별 최소·최대로 줄여
그렸습니다(원본 N점)" is added whenever a series was reduced. Speed: one loop, no per-sample allocation, the uniform
case computes the bucket with one multiply; 1 000 000 samples in under 3 s on the test machine.

### 6.6 Project data: the resolver, SQL, freezing

```python
# wave_analog (pure)
@dataclass(frozen=True)
class DataRef: kind: str; name: str; t: str | None; v: tuple[str, ...]; lo: float | None; hi: float | None; line: int
def envelope_sql(ref: DataRef, columns: int) -> str        # identifiers validated and double-quoted; numbers as literals
def series_of_envelope(rows: list, ref: DataRef) -> list[Series]
# wave_data (I/O, B)
def resolver(project, result: dict | None = None)          # -> callable(ref: DataRef, columns: int) -> list[Series] | str
```

A resolver returns the series, or a Korean reason (`"표를 찾지 못했습니다: sensors.adc"`). `result` → `from_table`
on the answer's rows (already ≤ 5 000). `table` → one query through `db.run_query(project.warehouse, sql, max_rows=5000)`:

```sql
WITH s AS (SELECT CAST("t" AS DOUBLE) AS t, CAST("a" AS DOUBLE) AS v0, … FROM "schema"."name"
           WHERE "t" IS NOT NULL [AND "t" BETWEEN lo AND hi]),
     r AS (SELECT min(t) AS t0, max(t) AS t1 FROM s)
SELECT CAST(least(floor((t - t0) / nullif(t1 - t0, 0) * C), C - 1) AS INTEGER) AS b, count(*) AS n,
       min(t) AS ta, max(t) AS tb, min(v0), max(v0), sum(v0), sum(v0 * v0), … FROM s, r GROUP BY b ORDER BY b
```

`C ≤ 1040`, so at most 1 040 rows return whatever the table's size; `mean`/`rms` are exact over all rows
(`sum`, `sum of squares`, `count`). The series is an **envelope** (min/max per bucket), drawn as a band (`wv-bd*`,
upper edge forward, lower edge back) with its outline; when every bucket holds one row it is an ordinary trace.

**Freezing.** `wave_svg.freeze(source, data)` replaces each `from:` line by a comment `# from: …` and, per value
column, `trace NAME: env t=T0..T1 n=N mean=M rms=R` followed by lines of `lo/hi` pairs (4 significant digits, 12 pairs
per line). Buckets `= min(360, 10 000 // (14 · traces))`, so the frozen text stays under ~10 000 characters (it still
fits a dashboard card's 12 000). Sparse data (one row per bucket) is frozen as a `csv:` block instead (exact).
`visuals.answer_hook` freezes the wave fences of a new answer (it already rewrites `found.text` for mended fences), so
what is stored, shared, exported and put on a slide needs no data access and says honestly how it was reduced. A
hand-written `from:` in a wiki page is drawn live in the app (the endpoint has a resolver; the reply carries `frozen`,
and the figure offers **자료 고정본 복사** — the person pastes it over the fence to make the page exportable).
Anywhere without a resolver an unfrozen `from:` lane is a dashed box: "프로젝트 자료가 필요한 파형입니다" and, under
it, the `from:` line in mono.

### 6.7 Audio bars (`style: bars`)

Buckets 4 px wide (bar 3 px, gap 1 px): `peak = max |v − offset|` in the bucket (`offset` = the lane's mean when
`|mean| > 0.05·pp`, else 0); a bar is the rect `(x, mid − peak·k, 3, 2·peak·k)`, `rx 1`, minimum height 1, `k` scaling
the largest peak to half the lane height − 4. One lane per trace (default height 72). No y ticks; the x axis as usual;
under the lane: "막대는 구간별 최대 진폭입니다" once per figure in the notes.

### 6.8 Spectrum (`style: spectrum`) — optional

Per trace: resample uniformly (linear) to `N` = the largest power of two ≤ `min(n, 4096)`, subtract the mean, Hann
window, iterative radix-2 FFT in pure Python (`fft(re, im)` in place), magnitude `20·log10(|X_k| / max|X|)` floored at
−100 dB, x linear `0 … fs/2` (unit Hz with prefix), y dB. Drawn as a line. Unsupported inputs (envelopes, fewer than
16 samples): the lane is drawn in the time domain with a note.

---

## 7. Validation, repair, fallback

`repair(source)` is text-level and idempotent; `parse` calls the same routines, so a mended source and its original
draw the same picture and the same notes.

| Problem | Mend | Note (Korean, in the SVG) |
|---|---|---|
| Full-width forms, NBSP, zero-width chars in a wave | NFKC-folded / removed | — |
| `_`→`0` · `‾ ¯ ^`→`1` · `X`→`x` · `Z`→`z` · `U`→`u` · `D`→`d` · `- ~ · 。`→`.` · `…`→`...` · `? *`→`x` · `│ ¦`→`\|` | mapped | "신호 이름: 알 수 없는 글자를 바꿨습니다(_→0)" |
| Any other character in a wave | `x` | "신호 이름: 알 수 없는 글자 'q'를 x로 바꿨습니다" |
| Leading `.` or `\|` | `x` | "신호 이름: 첫 글자가 이어짐(.)이라 x로 그렸습니다" |
| Lanes of different length (`len·period − phase`) | shorter lanes padded with `.` to the longest | "길이가 달라 맞췄습니다: valid(6→8), data(7→8)" |
| More labels than bus cells / fewer | extra dropped / cells left empty | "data: 라벨이 2개 남았습니다" (only for extra) |
| Edge with an unknown node, a node used twice, an unknown shape | dropped / first wins / drawn straight | "화살표 a~>q: q 지점이 없어 뺐습니다" |
| Marker or span outside `0…ticks` | clamped; dropped when wholly outside | "marker 20: 범위를 벗어나 뺐습니다" |
| Unreadable DSL line | skipped | "3번째 줄을 읽지 못해 건너뛰었습니다" |
| `period ≤ 0`, non-numeric attributes | default | note |
| Empty name | "신호 N" | — |
| JSON: `signal` missing but a top-level array of lanes | taken as `signal` | — |
| Fence alias ```` ```wavedrom ````, ```` ```timing ````, ```` ```waveform ```` | `visuals.repair_fences` renames to `wave` | counted in `visual_check.fixed` |

**Fallback table.** When lanes were read but the wave layout cannot be made (an internal error in `lay_out`, or every
lane's wave is empty after mending), `scene()` draws a table instead: header row `신호 | 파형`, one row per lane
(name, the wave text in mono, shortened to 60 chars with a `<title>`), under the note "파형으로 그리지 못해 표로 보여
드립니다: 이유". `layout.degraded = "table"`. `scene()` wraps `lay_out` in `try/except Exception` for exactly this.
The raw code is never the picture. `DiagramError` remains for: source over the limit or a limit of §4 (`too_big`),
nothing to draw (`"그릴 신호가 없습니다."`), `assign`/`reg` (`unsupported`).

`problem(source)`: `None` when a waveform was drawn (notes are fine); the reason when it raised or degraded to a table.
`visuals.check_fences` adds `{"n", "lang": "wave", "why"}` for it, so the chat shows its note and **다시 그리기**
through the existing `visual_check` path.

---

## 8. WaveDrom round trip and downloads

`to_wavedrom(model)` writes `model.core()`: `{"signal": […], "edge": […], "head": {…}, "foot": {…}, "config":
{"hscale": n}}`, omitting empty parts; lanes as `{"name", "wave", "data", "node", "period", "phase"}` omitting
defaults; groups as `["name", …]`; spacers `{}`; waves already expanded and mended. Markers, spans, `tick:`, pitch
and analog lanes are **not** WaveDrom and are not exported (the JSON button's title says "디지털 신호만"; with no
digital lane there is no JSON).

Property: for every model `m` read from the DSL or JSON, `parse(to_wavedrom(m)).core() == m.core()`.

- App: a button **WaveDrom JSON 복사** (`navigator.clipboard.writeText(reply.wavedrom)`; hidden when `wavedrom` is null).
- Pages (`figure_html`): `<p class="dg-tools"><a class="dg-dl" download="wave-N.svg" href="data:image/svg+xml;base64,…">
  SVG로 내려받기</a> <a class="dg-dl" download="wave-N.json" href="data:application/json;base64,…">WaveDrom JSON</a></p>`
  (each only when ≤ `MAX_DOWNLOAD`). The figure is `<figure class="dg-fig[ dg-wide]"><div class="dg-scroll">SVG</div>
  <details class="dg-src"><summary>파형 원본 보기</summary><pre><code>…</code></pre></details>…</figure>`; a
  `DiagramError` gives the existing `dg-fail` box with "파형을 그리지 못했습니다." No new page classes.

---

## 9. App: readout and interaction

### 9.1 `POST /wiki/diagram` with `lang: "wave"` → `app_reply`

`{"svg", "width", "height", "readout", "notes": […], "degraded": null | "table", "wavedrom": str | null,
"frozen": str | null}`; the SVG is standalone in the asked theme on `diagram_svg.APP_PAPER[theme]`. `DiagramError`
→ `ApiError(422, why, "diagram")` as today.

### 9.2 `readout` (JSON, ≤ 200 000 characters)

```json
{"v": 1, "w": 700, "h": 260,
 "tick": {"time": 1e-8, "unit": "s"},
 "rows": [{"x0": 130.5, "x1": 642.5, "y0": 46, "y1": 206, "t0": 0, "t1": 16}],
 "lanes": [{"name": "data", "row": 0, "y0": 110, "y1": 142, "cells": [[0, 2, "x", ""], [2, 5, "=", "0xA5"]]}],
 "analog": [{"name": "vout", "y0": 220, "y1": 340, "x0": 130.5, "x1": 850.5, "t0": 0, "t1": 0.005, "xunit": "s",
             "v0": -2, "v1": 2, "yunit": "V", "lo": [ … ], "hi": [ … ], "approx": false}],
 "cursors": [0.001, 0.002]}
```

`tick` is null without `tick:`. `cells` are runs `[start tick, end tick, state, label]` (state one of
`0 1 z u d x = p n`; clocks one run per lane with `period`/`phase` fields added). `lo`/`hi` hold at most 360 columns
per trace, 4 significant digits. Over the cap: analog columns are halved, then `cells` dropped lane by lane from the
end; a lane without `cells` reads as its name only. With `degraded` the readout is `{"v": 1, "none": true}`.

### 9.3 `static/wavediagram.js`

`export function waveNode(app, source, live = false, { failed } = {})` → `<figure class="wk-diagram wv">`. It keeps its
own cache (`Map`, 60 replies, key `theme\nsource`) and re-asks on `data-theme` change, like `wikidiagram.js`. A failed
draw: `failed(why)` when given (chat), else the code block with the reason (wiki), as for mermaid.

```
figure.wk-diagram.wv        tabindex=0 role=group aria-label="파형: 제목. 화살표 키로 커서를 옮깁니다."
  div.wk-diagram-view.wv-view[.wv-more]        the scroller; wv-more while scrollLeft + clientWidth < scrollWidth − 1
    div.wv-stage                               position:relative; size from --wv-w / --wv-h (CSSOM setProperty)
      img (src data:image/svg+xml;base64, width, height, alt="파형: …")
      div.wv-layer                             absolute, inset 0; receives pointer events
        div.wv-cur.wv-hover   div.wv-cur.wv-a   div.wv-cur.wv-b     each positioned by --wv-x, --wv-y0, --wv-y1
  p.wv-read   aria-live=polite                 the readout line (textContent only)
  ul.wv-notes                                  reply.notes (also inside the SVG)
  div.row     코드 보기 · WaveDrom JSON 복사 · 자료 고정본 복사 (when reply.frozen)
```

- **Mapping.** `scale = img.getBoundingClientRect().width / readout.w` (the image is shown at its own size;
  `.wv-view img{max-width:none}`), `px = (clientX − left) / scale`. The row is the one whose `y0…y1` holds the pointer
  (else the nearest); `t = t0 + (px − x0)/(x1 − x0)·(t1 − t0)`, clamped. Analog lanes map with their own `x0,x1,t0,t1`.
- **Pointer.** `pointermove` on the layer moves `wv-hover` and writes the readout; `pointerleave` hides it (pinned
  cursors stay). A click pins A, the next click pins B, a third click clears both and pins A.
- **Readout text.** `t = 3.50틱 (35 ns) · clk 1 · valid 1 · data 0xA5 · vout 1.23 V`; an analog value is the column's
  `lo` when `lo == hi`, else `0.90~1.42 V`. With A and B: a second sentence `Δt 2틱 (20 ns, 50 MHz)` and, per analog
  trace, `Δ vout −0.45 V`. Numbers through a small JS `si()` that mirrors `wave_analog.si` (a test compares the two on
  a table of values).
- **Keyboard** (on the figure): `←/→` move the active cursor (the last pinned, else the hover cursor, created at the
  plot's start) by one tick in a figure with digital lanes, else by one column; `Shift` × 10; `Home/End` to the ends;
  `Enter`/`Space` pins; `Escape` clears the pins; the view scrolls to keep the cursor visible. Focus ring from the
  app's `:focus-visible`.
- **CSP.** DOM by `h()` only; `textContent`, `classList`, `setAttribute` for `aria-*`, `style.setProperty("--wv-…")`
  for positions. No `innerHTML`, no `setAttribute("style")`, no `.cssText` (the `BANNED` list of `tests/test_static.py`).
- **CSS** (appended to `static/wiki.css`, ~30 lines): `.wk-diagram.wv{align-items:stretch}` ·
  `.wv-view{position:relative}` · `.wv-view img{max-width:none}` · `.wv-stage{position:relative;width:var(--wv-w);
  height:var(--wv-h)}` · `.wv-layer{position:absolute;inset:0;cursor:crosshair;touch-action:pan-x}` ·
  `.wv-cur{position:absolute;left:var(--wv-x);top:var(--wv-y0);height:calc(var(--wv-y1) - var(--wv-y0));width:1px;
  background:var(--focus-ring,currentColor);pointer-events:none}` · `.wv-cur.wv-hover{opacity:.55}` · `.wv-cur.wv-b`
  dashed (a `border-left` instead of a background) · `.wv-more` a right-edge fade via `mask-image` on the scroller ·
  `.wv-read{font:var(--mono-font…);min-height:1.4em}` using the app's existing tokens · print: the layer, readout and
  buttons hidden. `prefers-reduced-motion`: no transitions are used at all.

`wikidiagram.diagramNode` delegates: `if (lang === "wave") return waveNode(app, source, live, { failed });`.

---

## 10. Slides (.pptx) — `Canvas.pptx`

`scale = min(w_in·96 / width, h_in·96 / height, 1.25) / 96` inches per px, centred horizontally in the box; light
colours (`look.colours("light")`, `look.series("light")`). Item mapping: `line` → straight connector · `pl` → open
freeform (`shapes.build_freeform(x, y, scale=1)`, `add_line_segments(points, close=False)`, `convert_to_shape()`), no
fill · `pg` → closed freeform with the look's fill and line · `curve` → each quad flattened to 8 segments, open
freeform; arrowheads are the `pg` triangles · `rect` → rectangle (rounded when `rx`) · `dot` → oval · `text` → a text
box, with the maths of `slides._diagram_text` (width `measure + 8`, font `size·0.75·scale·96` pt, min 5 pt) · `segs`
(hatch) → **not drawn**; the `x` cell keeps its `paper2` fill and outline. Line widths `max(0.5, sw·0.75·scale·96)` pt,
dashes as `MSO_LINE.DASH` / `ROUND_DOT`. Shape budget 1 500: over it the grid lines are left out, then the tick
numbers; still over → one note box "슬라이드에 넣기엔 큰 파형입니다. 보고서 내보내기를 쓰세요." (the viewer still
shows the SVG). Words stay editable text; a lane's level line is one shape.

---

## 11. Hooks into shared files — the conflict surface

Exact, minimal diffs. `diagram_svg.py`, `slides.py`, `markdown.js` are also edited by branches diagram-qa, mindmap,
ppt-port: keep each hook on its own line(s), at the top of the function, to make rebases trivial.

| File | Diff |
|---|---|
| `askdb/diagram_svg.py` | import: `from . import diagram, look as lk, svg as svgcheck, wave_base` · `LANGS = frozenset({"diagram", "mermaid", "wave"})` · `KINDS[...]` add `"wave": "파형"` · `CLASSES = frozenset({…}) \| wave_base.CLASSES` · `page_css()`: `return css("auto", page=True) + wave_base.rules() + PAGE_CSS` · `bounds()` first line: `if hasattr(scene, "bounds"): return scene.bounds()` · `to_svg()` first line: `if hasattr(scene, "svg"): return scene.svg(theme, paper, page)` · `scene_of()` after `source = str(source or "")`: `if lang == "wave": from . import wave_svg; return wave_svg.scene(source)` · `figure_html()` first line: `if lang == "wave": from . import wave_svg; return wave_svg.figure_html(source, number, download)` · `_FILE = re.compile(r"(?:diagram\|wave)-\d{1,4}\.svg\|wave-\d{1,4}\.json")` · `_DATA = re.compile(r"data:(?:image/svg\+xml\|application/json);base64,[A-Za-z0-9+/]*={0,2}")`. `SVG_TAGS` and `_ATTRS` unchanged. |
| `askdb/slides.py` | `_diagram()` after `scene = _scene(block)`: `if hasattr(scene, "pptx"): scene.pptx(shapes, BODY_X, y, BODY_W, height); return`. (`_diagram_block` already goes through `to_svg`.) |
| `askdb/web_wiki_more.py` | `draw`: read `lang = ctx.string(data, "lang", 10, optional=True) or "mermaid"`; when `"wave"`: `_, project, _ = ctx.open_project(request)`, `source = ctx.string(data, "source", wave_svg.MAX_SOURCE)`, `return await ctx.blocking(guarded, wave_svg.app_reply, source, theme or "light", wave_data.resolver(project))` where `guarded` maps `DiagramError` to the same 422. The mermaid path is untouched. |
| `askdb/web.py` | `extra_hooks`: add `wave_svg.extra_hook` right after `diagram.extra_hook` (+ import). |
| `askdb/visuals.py` | `FENCE_ALIASES`-style: `WAVE_ALIASES = {"wavedrom", "timing", "waveform"}` renamed to `wave` in `repair_fences` · `check_fences`: accept `"wave"`, and for it `why = wave_svg.problem(body)` · `answer_hook`: after `repair_fences`, `text, frozen = freeze_fences(text, wave_data.resolver(project, getattr(found, "result", None)))` (a new 12-line helper walking `FENCE`), counted into `fixed`. |
| `askdb/dash_fs.py` | `DIAGRAM_LANGS = ("diagram", "mermaid", "wave")`; line ~962 message "lang 은 diagram, mermaid 또는 wave 입니다."; line ~1180 use `DIAGRAM_LANGS`. |
| `askdb/dash_objects.py` | line ~243: `b["lang"] in dash_fs.DIAGRAM_LANGS`. |
| `askdb/wiki_ai.py` | the template's `diagram=` gets `diagram.WIKI_RULE + wave_svg.WIKI_RULE`. |
| `askdb/static/markdown.js` | line ~923: `(block.lang === "mermaid" \|\| block.lang === "diagram" \|\| block.lang === "wave")`. |
| `askdb/static/wikidiagram.js` | `import { waveNode } from "./wavediagram.js";` and the first line of `diagramNode` (§9.3). |
| `askdb/static/dashcards.js` | lines ~351/358: `const langOf = (card) => (card.lang === "mermaid" \|\| card.lang === "wave" ? card.lang : "diagram");` used in both places; the help text gains "또는 wave". |
| `askdb/static/ask.js` | `diagramFailed`: code block language keeps `wave`; headline "파형을 그리지 못했습니다 (형식 오류)" when `lang === "wave"`. |
| `askdb/static/wiki.css` | the block of §9.3 appended. |
| `tests/test_static.py` | `SCRIPTS` gains `"wavediagram.js"`. |

Untouched because they read `diagram_svg.LANGS` / `figure_html` / `attribute_ok`: `md.py`, `faithful.py`,
`wiki_share.py`, `chat_share.py`, `boardfiles.py`, `static/slides.js`. Before finishing, B greps for other readers of
`Scene.items`, `("diagram", "mermaid")` and `"mermaid"` and lists what was found in the PR text.

---

## 12. AI authoring note (`wave_svg.py`)

```python
ASKED = re.compile(
    r"파형|웨이브폼|타이밍\s*(?:다이어그램|도|차트|그림)|waveform|wave\s?form|timing\s?(?:diagram|chart)|wavedrom|오실로"
    r"|(?:클럭|클록|clock|신호|signal|타이밍|timing|SPI|I2C|I²C|UART|핸드셰이크|handshake|셋업|홀드|setup|hold)"
    r"[^\n]{0,40}(?:그려|그림|그리|도식|보여|draw|plot|diagram)", re.IGNORECASE)
```

Strong words always trigger; weak words (클럭, 신호, SPI …) only near a drawing verb. `extra_hook` returns `[RULE]`
when it matches the question, as `diagram.extra_hook` does. It is registered after the diagram hook; because "타이밍
다이어그램" also triggers the diagram rule, the first sentence of `RULE` states the precedence.

````text
[파형] 사용자가 신호 파형·타이밍 다이어그램·측정 파형을 요청했다. 이런 그림은 ```diagram 이나 ```mermaid 가 아니라
```wave 블록으로 쓴다(다른 다이어그램 규칙보다 이 규칙이 먼저다). 글자(_|‾, ASCII)로 파형을 그리지 않는다.
블록 앞뒤에 짧은 설명 글을 붙인다.
```wave 문법(한 줄에 하나):
제목: 그림 제목                    (선택)
이름: 파형글자 | 라벨, 라벨          신호 한 줄. 글자 하나가 한 칸(틱)이다
  글자: p n 클럭(P N 은 화살표), 0 1 낮음·높음, x 모름, z 하이임피던스, = 버스 값(라벨을 순서대로 씀),
        3~9 색 있는 버스 값, . 앞 상태 유지, | 생략 표시. p{8} 은 p 를 8칸, (01){4} 는 01 을 4번
  옵션: period=2 (한 글자가 2칸), phase=0.5 (반 칸 앞당김), node=..a.b (화살표를 붙일 지점 이름)
[그룹 이름] … [/]                   신호 묶음
edge: a~>b 글                       지점 a 에서 b 로 가는 화살표 (-> 직선, ~> 곡선, <-> 양쪽)
marker: 4 글                        세로 표시선.  span: 2-5 글  구간 치수(셋업·홀드 등)
head: tick 0                        칸 번호.  tick: 10ns  한 칸의 시간
아날로그: trace 이름: sin freq=1k amp=1.5 noise=0.1 (sin square tri saw pulse step decay chirp noise),
  trace 이름: 0 0.5 1 0.5 dt=1ns (직접 값), from: result t=열 v=열1,열2 (이 답의 조회 결과),
  x: s / y: V 단위, range: 0..5m, style: stacked|overlay|bars, measure: min max rms freq duty, cursor: 1m 2m
모든 신호의 길이(칸 수)를 같게 쓴다. 신호 이름과 라벨은 짧게 쓴다. 실제 측정값이 조회 결과에 있으면 지어내지 말고
from: result 를 쓴다.
예 1(핸드셰이크):
```wave
제목: valid/ready 핸드셰이크
tick: 10ns
clk:   p{8}
valid: 0.1..0.. node=..a
ready: 0..1.0.. node=...b
data:  x.=..x.. | 0xA5
edge: a~>b 준비될 때까지 유지
marker: 4 전송
```
예 2(SPI):
```wave
제목: SPI 모드 0, 1바이트 전송
[SPI]
CS_n: 10.........1
SCLK: 0.p{8}0.
MOSI: x.========x. phase=0.5 | b7, b6, b5, b4, b3, b2, b1, b0
MISO: z.========z. phase=0.5 | r7, r6, r5, r4, r3, r2, r1, r0
[/]
head: tick 0
```
예 3(아날로그):
```wave
제목: 1 kHz 사인과 기준 구형파
x: 시간 s
y: V
range: 0..5m
trace vout: sin freq=1k amp=1.5 noise=0.1 seed=7
trace ref: square freq=1k amp=1 duty=0.5
measure: min max rms freq
cursor: 1m 2m
```
````

`WIKI_RULE` (one bullet appended to the wiki AI's rules):

````text
- 신호 파형·타이밍 그림은 ```wave 블록으로 씁니다: `이름: 파형글자 | 라벨` 한 줄에 신호 하나(p n 클럭, 0 1, x, z,
  = 버스 값, . 유지), `edge: a~>b 글`, `marker: 4 글`, 아날로그는 `trace 이름: sin freq=1k amp=1`.
````

A test draws the three examples (they are also golden cases) and asserts no notes and no degradation.

---

## 13. Tests

Golden corpus in `tests/wave_golden/NAME.wave` with `NAME.svg` (standalone, theme `light`); regenerated with
`ASKDB_WAVE_GOLDEN=1 pytest tests/test_wave_golden.py`. Cases: `clock`, `handshake` (rule example 1), `spi` (example
2), `i2c` (start/stop, ack, `z`), `ddr_dqs` (period 0.5, phase, DQS preamble, coloured bursts), `pipeline` (groups,
`3`–`9`), `bus_arrows` (every edge shape with labels, spans, markers), `wavedrom_json` (the JSON form with relaxed
syntax), `wrapped` (60 ticks), `gaps_xz`, `analog_sine` (example 3), `analog_square_overlay`, `analog_decay_step`,
`analog_csv`, `audio_bars`, `mixed`, `needs_data`, `fallback_table`.

| File | Owner | What it proves |
|---|---|---|
| `tests/test_wave_golden.py` | A (digital cases), B adds analog | bytes equal the snapshot; drawn twice gives the same bytes; `svg.safe` passes; every tag/attribute passes `diagram_svg.attribute_ok` (a small `HTMLParser` walk); light and dark both render. |
| `tests/test_wave_parse.py` | A | every line form of §1.2; JSON5 leniency (unquoted keys, single quotes, trailing commas, comments); repeat sugar; quoted names; label splitting; error cases and their lines. |
| `tests/test_wave_geometry.py` | A | every `layout.transitions` x equals `xl(i)` and every slope's two ends are `x ∓ 3`; verticals at `x`; `width == gutter + ticks·pitch + PADR`; all stroke coordinates are `n + 0.5` (regex over the path data); consecutive bus cells share `(x, mid)`; label fit (full / shortened with `<title>` / none) against `avail`; period and phase positions; wrap rows (chunk rule, equal widths); gutter cap and name tooltip. |
| `tests/test_wave_layout_qa.py` | A, B adds analog | from `layout.labels`: every text box inside the SVG; bus labels inside their cells; names inside the gutter; no two label boxes of edges/markers/spans overlap; edge labels overlap no node dot; all font sizes ≥ 11; tick numbers do not overlap; names share one right edge and lanes one `x0` (aligned columns). |
| `tests/test_wave_property.py` | A | seeded `random.Random(20261217)`: 500 random lane sets over the alphabet plus junk characters, random periods/phases/labels/edges: no exception other than `DiagramError(too_big)`, width formula holds, `svg.safe` passes, notes are strings; `repair` is idempotent and `scene(repair(s)[0])` equals `scene(s)` byte for byte. |
| `tests/test_wave_wavedrom.py` | A | `parse(to_wavedrom(m)).core() == m.core()` for the corpus and for the random models; the output is strict JSON (`json.loads`); a real WaveDrom tutorial sample (hand-copied, relaxed syntax) parses. |
| `tests/test_wave_repair.py` | A | each row of §7's table: the mend and the exact note; the table fallback (forced by monkeypatching `lay_out` to raise) is an SVG with the names and waves, never a `<pre>`; `problem()` values. |
| `tests/test_wave_xss.py` | A | `<script>`, `" onload="`, `javascript:`, `data:text/html`, `&#x…;`, `</svg>`, `@import`, `\`, control characters, 5 000-char strings in title / names / labels / edge labels / notes / CSV headers / trace names: escaped, `svg.safe` true, share allow-list true, the words still readable in the text content. |
| `tests/test_wave_analog.py` | B | `parse_quantity`/`si` tables (µ, k, M, negative, zero); `nice` ticks (1-2-5, covers the range, float-exact labels); each generator's known values and seeded noise determinism; CSV (delimiters, header, bad cells); measurements on exact signals (sine rms = amp/√2 within 0.5 %, square duty, frequency within 0.5 %, `—` when fewer than two crossings); step vs linear paths; cursor values; bars; (spectrum: a 1 kHz sine peaks in the right bin). |
| `tests/test_wave_reduce.py` | B | for random walks and spikes: global min/max kept; per-bucket min/max equal a brute-force computation; first/last kept; order increasing in time; ≤ 4 points per bucket; `n ≤ 4·columns` untouched; 1 000 000 samples under 3 s; 2 000 000 complete (marked slow); the byte budget holds for 12 traces. |
| `tests/test_wave_data.py` | B | a temp DuckDB warehouse with 200 000 rows: `envelope_sql` runs through `db.run_query`, ≤ 1 040 rows return, mean/rms match a direct query; identifiers with quotes/semicolons are refused before any SQL; `freeze` output parses back to the same picture as the live one at the same bucket count; frozen text ≤ 10 000 chars; `from:` without a resolver draws the "needs data" box. |
| `tests/test_wave_hooks.py` | B | `diagram_svg.LANGS`; `md` report HTML, `faithful` export, `wiki_share.build` + `wiki_share.check`, `chat_share`, `boardfiles` each carry the wave SVG and pass their own sanitiser, with both download links; a hostile `download`/`href` is still refused; `slides.to_pptx` opens with python-pptx and holds freeforms and the lane names as text; `POST /wiki/diagram` with `lang: "wave"` returns svg + readout, and 422 for a too-big source; mermaid replies unchanged; `visuals.check_fences`/`answer_hook` (alias renamed, `from: result` frozen from `found.result`, degraded reported); dashboard `diagram` op accepts `lang: "wave"`; `extra_hook` trigger table (fires / does not fire: "신호등 일정 알려줘", "타이밍이 언제야"). |
| `tests/test_wave_static.py` | B | `wavediagram.js` has none of `BANNED`; it parses (already covered by `test_every_module_of_the_page_parses`); under `needs_js` (jsc/node, as `tests/test_chat_diagram.py`): the pure helpers exported for the test (`timeAt`, `readText`, `si`) agree with Python on a table; `wiki.css` holds the `wv-` rules; `markdown.js` sends `wave` to `ctx.diagram`. |

Existing suites that must stay green untouched: `test_diagram_svg.py`, `test_diagram_look.py`, `test_static.py`
(only the `SCRIPTS` line changes), `test_slides.py`, `test_visuals.py`.

**Real-browser check (the lead, mandatory before release).** Light and dark, at 1440 and 390 px wide: (1) a chat
answer with rule examples 1–3 (hover, pin A/B, keyboard, scroll fade on the phone width, JSON copy); (2) a wiki page
with a `wave` fence being typed (live preview, a typo → note in the picture, a wrecked source → reason under the code);
(3) a `from: table` wave in the wiki (live draw, 자료 고정본 복사, paste, share); (4) the shared wiki file and the shared
chat file opened from disk (pictures, downloads work, print preview); (5) the report HTML and the faithful export;
(6) a dashboard `diagram` card with `lang: wave` and its exported file; (7) a deck: the viewer and the .pptx opened in
PowerPoint/Keynote (shapes editable, text not clipped); (8) 200 % zoom and Windows WebView2 (the desktop app).

---

## 14. Work split

| | Implementer A | Implementer B |
|---|---|---|
| Owns | `askdb/wave_base.py`, `askdb/wave_svg.py`, `tests/wave_golden/` (digital), tests marked A | `askdb/wave_analog.py`, `askdb/wave_data.py`, `askdb/static/wavediagram.js`, every hook of §11, tests marked B, `docs/release-notes-0.8.10.md` |
| Never edits | shared files of §11, B's files | `wave_base.py`, `wave_svg.py` (asks A for changes) |

Interface between them (frozen by this document):
- `wave_base`: `LOOKS`, `CLASSES`, `LIMITS`, `rules()`, `css()`, `Canvas` (§5.1), `fmt`, `sx`, `measure`, `shorten`.
- A calls B: `wave_analog.parse_lines(statements) -> (tuple[LaneSpec, …], notes)` (A's DSL reader hands over the
  analog statements it recognised by key, as `(line_number, key, rest, block_lines)`), `wave_analog.build(...)
  -> AnalogLayout` (§6.3), `wave_analog.freeze_lines(specs, resolver) -> list[str]`.
- B calls A: `wave_svg.scene`, `figure_html`, `app_reply`, `problem`, `freeze`, `extra_hook`, `WIKI_RULE`, `MAX_SOURCE`.

Order:
1. **A (first ~2 h, pushed alone):** `wave_base.py` complete with `Canvas.svg` (and `Canvas.pptx` as a stub that
   raises `NotImplementedError`), plus `wave_svg.py` skeleton: dataclasses, `scene()` returning a title-only scene,
   `figure_html`, `app_reply`. **B meanwhile:** the pure maths of `wave_analog` (quantities, `si`, `nice`, generators,
   CSV, `reduce`, measurements) and their tests — none of it needs `Canvas`.
2. **A:** DSL + JSON5 readers, repair, digital layout and drawing, goldens. **B:** the §11 hooks (with A's skeleton
   the whole chain already runs end to end), endpoint, `wavediagram.js` + CSS against a hand-made readout.
3. **A:** edges, spans, markers, wrap, fallback table, `to_wavedrom`, `readout()`, `Canvas.pptx`. **B:** `build`/
   `AnalogLayout.draw` on the real `Canvas`, `wave_data`, freeze, answer hook, bars.
4. **A:** AI rule + `extra_hook`, property and XSS tests. **B:** hook tests, static tests, spectrum (optional),
   release notes.
5. Together: mixed figures, the full suite, then the lead's browser check.

---

## 15. Risks and push-back

- **Third leaf module** (D1) is required by the import cycle; a bottom-of-file import in `diagram_svg` would work only
  for one import order.
- **`page_css()` grows** by the wave rules (~3 KB) on every page that holds diagrams; any test that pins the exact page
  CSS bytes changes. Diagram SVGs themselves are byte-identical (their inline `css()` is untouched).
- **Two rules on "타이밍 다이어그램".** `diagram.ASKED` also matches; we do not edit `diagram.RULE`, the wave rule
  states its precedence. If the model still answers with ```` ```diagram ````, the smallest fix is one clause in
  `diagram.extra_hook` (skip when `wave_svg.ASKED` matches) — left to the lead.
- **`faithful.attribute_ok` is asked before `diagram_svg.attribute_ok`** in both share checkers: B must confirm it
  returns `None` (not `False`) for `a[download="wave-1.json"]` and the `data:application/json` href; if not, the JSON
  download is dropped from share pages (kept in the app) rather than widening `faithful`.
- **1.5 px strokes are not pixel-exact** (only 1 and 2 px can be); on `.5` centres they render one solid pixel with soft
  edges at 1× — the lead's chosen compromise. If it looks soft in the browser check, switch `sig` to 2 px on integer
  coordinates: one constant (`HALF = 0.5 → 0`) and regenerated goldens.
- **No clipPath/transform** means analytic clipping and no rotated axis labels: accepted for a zero-growth allow-list.
- **Lane cap is 64, not 200**: 200 lanes × 32 px is a 6 400 px picture nobody reads, and it would not pass the 300 000
  character limit with labels. Raise only with a real case.
- **Hover readout is absent outside the app** (share files, exports, slides are static) and absent in slides' viewer.
- **`esc()` inserts zero-width spaces** before `= : (` and after `@` in labels (existing behaviour); `measure()` counts
  them as zero width, so fit is unaffected, but text copied from the SVG carries them.
- **Performance of pure-Python reduce** at 2 M samples is seconds, not milliseconds; inline sources are capped at
  20 000 samples and big data arrives pre-reduced from SQL, so this path is for future file imports.

## 16. Honest limits (for `docs/release-notes-0.8.10.md`)

Not in this release: eye diagrams; persistence/heat-map displays; FFT beyond one windowed magnitude spectrum (no
phase, no spectrogram, no averaging) — and the spectrum itself may be absent; WaveDrom `assign` (logic circuits) and
`reg` (bit fields), skins, JsonML styling in names/labels, and WaveDrom's curved gap glyph and exact arc shapes (ours
are quadratic or right-angled); piecewise-linear `pw` sources, `(t, v)` pairs inline, expressions/math between traces;
timestamps as the time column of a table (numeric time only); free SQL in a fence; logarithmic axes; two y axes;
zoom/pan in the app (use `range:`); cursors in exported files; markers, spans, `tick:` and analog lanes in the
WaveDrom JSON export; nested groups in the line DSL (JSON only); hatch lines in .pptx; edges across wrapped rows.
Measured values from reduced data (frozen envelopes, more than four samples per pixel) are approximate and marked `≈`;
`mean` and `rms` of table data are exact.
