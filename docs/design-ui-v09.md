# askdb UI 0.9 design: "Hanji+" — colour, proportion, layout, every screen (designer, 2026-12-12)

Base: branch `v07` (0.7.0, unreleased). Reference mockups: `ui-directions/` (A Graphite, B Hanji,
C Workbench; README and 30 PNGs). Current screens: `shots07/`. This document is the spec; the
mockups of B are the visual bar where this document does not say otherwise. The work order is
`docs/work-order-ui-v09.md`.

Marks: **[verified]** = read in the code or measured by script; **[unverified]** = decided on
paper, must be checked in a browser or on the company PC (listed in §13).

Contents: 0 decisions · 1 principles · 2 tokens · 3 layout grid · 4 components · 5 chat ·
6 other screens · 7 states · 8 app layout (390) · 9 themes, forced colours, print ·
10 accessibility · 11 performance · 12 0.8 provisions · 13 migration, risks, unverified.

---

## 0. Decisions

Base is **B · Hanji**: the answer is a report on warm paper, one teal accent, a labelled sidebar,
a 680 px reading column, the cited source docked beside the text. Changes to B, and what is
borrowed, with the reason:

| # | Decision | From | Why |
|---|---|---|---|
| H1 | Keep: paper neutrals, teal accent, question as heading, no cards around tables/charts, labelled nav, status in the sidebar foot, summary-first compare view. | B | It is the screen a buyer sees; it reads as a document, and a screenshot is a report. |
| H2 | **Token names stay**; values change, new tokens are added (§13.1). B's `--s1/--s2` surface names are **not** used: `--s1…--s8` are chart series in `chart.js` **[verified]**. | fix | Ten style sheets and `chart.js` keep working; phase 1 is a value swap. |
| H3 | **Three border tokens**, not two: hairline `--line`, decorative button edge `--line-btn`, input edge `--line-strong` (≥ 3:1). B drew every button with the 3.5:1 line; the screens looked wired. | fix | Inputs need a 3:1 boundary (WCAG 1.4.11); labelled buttons do not. |
| H4 | **Tabs keep the editor anatomy** (state glyph, title, state word or time, close, stop) at 40 px on the sidebar surface; B's bare text tabs had no close target and no separators. | A | Many tabs, four states, drag order: needs real targets. |
| H5 | **Sidebar collapses to a 56 px icon rail** (A's rail, in paper colours). Automatic below 1280 on screens that have their own list pane (파일, 위키, SQL, 비교). | A | B at 1024 left 500 px for a wiki page. |
| H6 | **Density**: desktop defaults sit between A and B (row 32, control 36, table row 36, tab 40). `data-density="compact"` gives A's numbers (28/32/32/36). B's 36/44/40 showed 15–20 % less. | A | 1366×768 company laptops: 13 conversations must be visible. |
| H7 | **Wide blocks bleed right**: prose stays 680; a table, diff, code block or preview that needs more grows to the right up to 920 when the window has the room (CSS only, §3.3). Left edge never moves. | C | C's point (results need width) without splitting the answer renderer. |
| H8 | **Source panel is wider and resizable** (default `clamp(380px, 28vw, 520px)`, drag 360–720): 360 cannot show a 60-column code line. Docked from 1360, over the text below. | fix | Cited lines must be readable without horizontal scroll. |
| H9 | **Every turn is a section**: first question 24/34, follow-ups 20/30, long or multi-line questions fall back to 16/26 with a fold. B mocked one turn only. | fix | Real conversations have 10 turns and pasted questions. |
| H10 | **The composer carries what the next question uses**: attachments, scope, **model**, **reasoning effort**, send/stop (owner request 2026-12-12, §5.9). The scope chip moves from the heading to the composer. | new | One place for "what will this question run with". |
| H11 | Citation markers get a 1 px accent edge and a 20 px minimum hit box; B's were pale discs that vanished on paper. | fix | The product's claim is "answers with evidence". |
| H12 | Code and diff surfaces are white in light, darker-than-page in dark (`--bg-code`); never the paper colour. | B | Syntax colours were measured on these. |
| H13 | No web font. System stacks per OS (§2.5). Pretendard is used only if installed. Bundling a font file is an owner decision (§13.4 Q3). | rule | `test_static.py` forbids `url(` and outside requests **[verified]**. |

Not taken: C's two-pane answer (renderer split; revisit after 0.9 as a wide-screen view), C's
2 px corners and ink rules (too hard for a report), A's dark rail (reads as a developer tool).

Phases (each releasable): **P1** tokens and base components (all screens change colour and
proportion; no markup change) → **P2** shell (sidebar, tabs), chat (turn anatomy, composer),
자료/위키/평가/설정 → **P3** docked source panel + bleed, compact density, print, forced colours.

---

## 1. Principles and personality

Personality: **a calm analyst's report desk.** Warm paper, black ink, one teal pen. Quiet until
something needs a decision; then plain words and one clear button.

1. **The answer is the product.** Chrome (sidebar, tabs, bars) uses the sidebar surface and
   small type; the page surface is only for content. Nothing but content is on white-ish paper.
2. **One left edge.** Question, prose, table, chart, evidence and composer share the left edge
   of the reading column. Indent only for lists and quoted lines.
3. **Evidence is one click, beside the claim.** A number marker opens the source next to the
   sentence; it never navigates away.
4. **Ratio before decoration.** Every size is a token on the 4 px grid; icon = ½ control height,
   radius ≈ 0.22 × control height, body line = 1.75 × size. No gradient, no glass, no shadow on
   anything that does not float.
5. **Colour means something.** Teal = interactive or selected. Green/amber/red/blue = state,
   always with a glyph and a word. Everything else is neutral.
6. **Honest states.** Waiting shows elapsed and expected time; unsupported controls say why;
   stopped, queued, failed and stale are different shapes and words (§7).
7. **Korean first.** `word-break: keep-all`; paths, URLs and code break anywhere; weights 400
   and 700 (600 only for control labels, §2.5); no italics; numbers tabular.
8. **Nothing moves under the pointer.** Hover reveals by opacity, never by layout; state changes
   keep row height; streaming text grows downward only.
9. **Same thing, same place.** Search is top of a list pane; primary action is top right of a
   view (bottom, full width, in app mode); destructive actions are last in a menu, in red, and
   ask once.
10. **No brand but ours.** No vendor or model logo or brand colour; a model is a plain name the
    connection reports.

---

## 2. Tokens

All in `app.css` `:root` (light), `:root[data-theme=dark]`, and the
`@media (prefers-color-scheme:dark){:root:not([data-theme])}` copy (three blocks, as today
**[verified]**). Names in **bold** are new; the rest exist and change value. Hex only; no
`color-mix` in tokens (it is used once in `diff.css` and is replaced by `--diff-*-word`).

### 2.1 Neutrals and surfaces

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#FBFAF7` | `#1B1A18` | page (content) |
| `--bg-subtle` | `#F4F2EC` | `#151413` | sidebar, tab strip, list panes, table head, panel foot |
| `--bg-sunken` | `#EBE8E0` | `#262422` | hover on any surface, pressed segment track, inline code, skeleton |
| **`--bg-press`** | `#E1DDD3` | `#34312D` | active (pressed) rows and quiet buttons |
| `--bg-raised` | `#FFFFFF` | `#2A2826` | menu, popover, dialog, tooltip, composer, inputs, selected segment |
| **`--bg-code`** | `#FFFFFF` | `#151413` | code, diff, numbered lines, SQL editor |
| `--line` | `#E3DFD5` | `#34312D` | hairlines, card edges, table rules |
| **`--line-btn`** | `#C9C4B7` | `#4A4640` | edge of secondary buttons, chips with an edge, table head rule |
| `--line-strong` | `#8C8678` | `#7D776C` | edge of inputs, selects, checkboxes, composer; chart axis labels' ticks |
| `--ink` | `#1E1C18` | `#ECE9E2` | text |
| `--ink2` | `#524E46` | `#B6B1A6` | secondary text, icons at rest |
| `--ink3` | `#696459` | `#969084` | meta, placeholder, line numbers, disabled icon |
| **`--scrim`** | `rgb(30 28 24/.40)` | `rgb(0 0 0/.55)` | dialog, drawer, sheet backdrop |
| **`--toast`** / **`--toast-ink`** | `#26231E` / `#FBFAF7` | `#ECE9E2` / `#1B1A18` | toast |

The sidebar uses `--bg-subtle`; the old `--rail*` tokens are removed (their four values become
`--bg-subtle`, `--bg-sunken`, `--ink2`, `--ink`). Surface ladder (elevation without shadow):
light = sidebar is darker than the page, floating is white; dark = sidebar darker, page, floating
lighter. An input (`--bg-raised`) never sits on `--bg-sunken` (edge contrast there is 2.96).

### 2.2 Accent, semantic, focus

| Token | Light | Dark | Use |
|---|---|---|---|
| `--accent` | `#0A6266` | `#6FCBC6` | links, selected glyphs, focus ring, chart series 1 |
| `--accent-fill` | `#0A6266` | `#0E7A7E` | primary button, checked box, progress value |
| `--accent-fill-hover` | `#084D50` | `#0B6569` | primary hover |
| `--accent-soft` | `#DCEDEB` | `#163230` | selected row, citation marker, cited lines, current step |
| `--accent-ink` | `#084D50` | `#A9E3DF` | text on `--accent-soft` |
| **`--on-accent`** | `#FFFFFF` | `#FFFFFF` | text on `--accent-fill` and `--crit-fill` (replaces literal `#fff`) |
| **`--focus`** | `#0A6266` | `#6FCBC6` | focus ring (2 px, offset 2 px; inside lists offset −2 px) |
| `--good` / `--good-soft` | `#2A6B2E` / `#E4F0E2` | `#84CC86` / `#18301A` | success, 최신, 통과, added |
| `--warn` / `--warn-soft` | `#855000` / `#FAEDCF` | `#EDB652` / `#382B0E` | caution, 변경 있음, 확인 대기, over time, `mark` |
| `--crit` / `--crit-soft` | `#AB291F` / `#F9E7E3` | `#FF9A8E` / `#3A1A16` | error, 실패, removed, danger text |
| `--crit-fill` | `#AB291F` | `#B93A2F` | danger button |
| **`--info`** / **`--info-soft`** | `#28599A` / `#E3ECF7` | `#86B6EE` / `#172A40` | neutral notice, AI 초안, 개인, queued |

Rule: a semantic colour never appears alone. Chip = glyph + word; table cell = word (and sign);
bar = pattern (평가, §6.5); tab = glyph shape + word (§2.4).

### 2.3 Data-viz, diff, syntax

Series (order fixed; `chart.js` reads `--s1…--s8` **[verified]**). Markers by series: ● ■ ▲ ◆ ▼
○ □ △ (work for `chart.js`: marker shape by index; today all are circles). Lines 2 px, markers
r = 3.5 with a 2 px `--bg` ring, direct end labels when ≤ 4 series, else legend.

| | `--s1` | `--s2` | `--s3` | `--s4` | `--s5` | `--s6` | `--s7` | `--s8` | `--grid` | `--axis` |
|---|---|---|---|---|---|---|---|---|---|---|
| Light | `#0A6266` | `#BF5418` | `#5559C4` | `#86691A` | `#B03868` | `#4A7A28` | `#7B4FA3` | `#5F6B73` | `#EBE8E0` | `#B9B3A6` |
| Dark | `#58C2BD` | `#EE8E52` | `#9EA2F5` | `#D4B04C` | `#EE82AD` | `#94C76A` | `#C29BE8` | `#A9B4BC` | `#2B2926` | `#55504A` |

Highlighting one series: the others drop to `--ink3` at 1.5 px. Negative values in tables use
`--crit` text with the `−` sign; a highlighted cell uses `--crit-soft`/`--good-soft` fill + bold.
`.paper` (slide preview) keeps its own white palette and series: it must match the exported file
(`slides.py`) **[verified `chat.css`]**. Not changed.

Diff (`--diff-add:var(--good-soft);--diff-del:var(--crit-soft)` stays verbatim: pinned by
`test_static.py` **[verified]**):

| Token | Light | Dark | Use |
|---|---|---|---|
| `--diff-add` | = `--good-soft` | = `--good-soft` | added line |
| **`--diff-add-word`** | `#CBE6C8` | `#224B25` | changed words in an added line (+ underline) |
| `--diff-del` | = `--crit-soft` | = `--crit-soft` | removed line |
| **`--diff-del-word`** | `#F5D2CB` | `#632822` | changed words in a removed line (+ underline) |
| **`--diff-hunk`** | = `--bg-sunken` | = `--bg-sunken` | `@@` row, absent side of a split row |

The `+`/`−` column, line numbers and the A/M/D letter carry the meaning without colour.

Syntax (on `--bg-code`; `.t-c` loses its italic: Korean has no italic):

| `--t-k` keyword | `--t-s` string | `--t-c` comment | `--t-n` number | `--t-f` function | `--t-t` type | `--t-a` attribute | `--t-v` variable/tag |
|---|---|---|---|---|---|---|---|
| `#8A3A8F` | `#2A6B2E` | `#696459` | `#8F3F0C` | `#0A6266` | `#28599A` | `#7A5A00` | `#AB291F` |
| `#D9A0DD` | `#9BD49C` | `#A19B8F` | `#F0A56E` | `#6FCBC6` | `#86B6EE` | `#E0C06A` | `#FF9A8E` |

### 2.4 Tab and conversation state (strip, sheet, explorer, sidebar foot)

| State | Glyph (14 px) | Word | Colour (reinforces only) |
|---|---|---|---|
| idle (read) | hollow ring `i-ring` | — | `--ink3` |
| queued | `i-queue` | `대기 n` | `--info` |
| answering | rotating arc | elapsed `0:42` (tabular) + 2 px progress under the tab | `--accent` |
| done, unread | filled dot 8 px | `새 답`, title 700 | `--accent` / `--accent-ink` |
| failed | `i-warn` triangle | `실패` | `--crit` |
| **stopped, unread** | filled square `i-stop` 10 px | `중지됨` | `--ink2` |

Selected tab: `--bg` surface (joins the page), 2 px `--accent` top edge, `--ink` text. Forced
colours: dot and square use `CanvasText`, selected edge `Highlight` (§9.2).

### 2.5 Measured contrast (WCAG 2.1 relative luminance; script over the token values **[verified]**)

Required: text 4.5, large text/graphics/control edges/focus 3.0. All pairs pass.

| Pair | Light | Dark | Pair | Light | Dark |
|---|---|---|---|---|---|
| `ink` on `bg` | 16.3 | 14.3 | `accent` on `bg` | 6.8 | 9.1 |
| `ink` on `bg-subtle` | 15.2 | 15.2 | `accent` on `bg-subtle` | 6.4 | 9.7 |
| `ink` on `bg-sunken` | 13.9 | 12.8 | `accent-ink` on `accent-soft` | 7.9 | 9.6 |
| `ink` on `bg-raised` | 17.0 | 12.1 | `on-accent` on `accent-fill` | 7.1 | 5.1 |
| `ink2` on `bg` | 7.9 | 8.1 | `on-accent` on `accent-fill-hover` | 9.6 | 6.8 |
| `ink2` on `bg-sunken` | 6.8 | 7.2 | `on-accent` on `crit-fill` | 6.8 | 5.7 |
| `ink2` on `bg-press` | 6.1 | 6.1 | `good` on `bg` / on `good-soft` | 6.2 / 5.5 | 9.1 / 7.4 |
| `ink3` on `bg` | 5.6 | 5.5 | `warn` on `bg` / on `warn-soft` | 6.4 / 5.8 | 9.5 / 7.5 |
| `ink3` on `bg-subtle` | 5.3 | 5.8 | `crit` on `bg` / on `crit-soft` | 6.6 / 5.7 | 8.5 / 7.7 |
| `ink3` on `bg-sunken` | 4.8 | 4.9 | `info` on `bg` / on `info-soft` | 6.7 / 5.9 | 8.2 / 6.9 |
| `ink3` on `bg-raised` | 5.9 | 4.6 | `ink` on `warn-soft` / `crit-soft` | 14.7 / 14.2 | 11.4 / 12.9 |
| `line-strong` on `bg` | 3.5 | 3.9 | `ink` on `diff-add-word` / `diff-del-word` | 12.7 / 12.1 | 8.2 / 9.3 |
| `line-strong` on `bg-subtle` | 3.2 | 4.1 | `good` on `diff-add`, `crit` on `diff-del` | 5.5 / 5.7 | 7.4 / 7.7 |
| `line-strong` on `bg-raised` | 3.6 | 3.3 | comment on `diff-add` / `diff-del` | 5.0 / 4.9 | 5.2 / 5.7 |
| focus on `bg` / `bg-subtle` | 6.8 / 6.4 | 9.1 / 9.7 | tightest syntax: attr on `diff-add-word` (L), kw on `diff-add-word` (D) | 4.77 | 4.77 |
| series, weakest on `bg` | 4.5 (`s2`) | 7.0 (`s5`) | toast text | 15.0 | 14.3 |

Not text, by design below 3:1: `--line` (1.27/1.34) and `--line-btn` (1.67/1.86) are decorative;
`--axis` (2.0/2.2) is accompanied by tick labels in `--ink2`. **[unverified]** colour-vision
separation of series (covered by marker shapes and end labels), contrast over translucent scrim.

### 2.6 Type

Stacks (no file is loaded; the first installed family wins):

```
--font: "Pretendard Variable", Pretendard, -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo",
        "Segoe UI", "Malgun Gothic", "맑은 고딕", "Noto Sans KR", "Noto Sans CJK KR", NanumGothic,
        system-ui, sans-serif;
--mono: ui-monospace, "SF Mono", "Cascadia Mono", Consolas, "D2Coding", "Noto Sans Mono CJK KR",
        NanumGothicCoding, Menlo, "DejaVu Sans Mono", "Liberation Mono", monospace;
```

| OS | UI: Latin/digits · Hangul | Code: Latin · Hangul |
|---|---|---|
| macOS | SF (system) · Apple SD Gothic Neo | SF Mono/Menlo · Apple SD Gothic Neo (not fixed width) |
| Windows 10/11 | Segoe UI · Malgun Gothic | Cascadia Mono (11) or Consolas (10) · D2Coding if installed, else Malgun Gothic (not fixed width) |
| Linux | Noto Sans KR / CJK KR | DejaVu/Liberation Mono · Noto Sans Mono CJK KR if installed |

Hangul in code is not fixed width unless D2Coding or a CJK mono is installed: diff columns stay
aligned because alignment comes from the grid (number, sign, code columns), not from glyph width.

Scale (ratio ≈ 1.2; every line height on the 4 px grid, except code 20):

| Token (`font` shorthand) | Size / line | Weight | Use |
|---|---|---|---|
| `--f-cap` | 12 / 16 | 700 | section captions, table head, chips (no uppercase, no letter-spacing: Hangul) |
| `--f-meta` | 13 / 20 | 400 | meta lines, help, footers, tab state words |
| `--f-ui` | 14 / 22 | 400 | controls, rows, menus, tables |
| `--f-body` | 14 / 22 | 400 | default body of settings and forms |
| `--f-chat` | 16 / 28 | 400 | answer prose, wiki page, summaries (line = 1.75) |
| `--f-title` | 15 / 22 | 700 | view title, dialog title, card title |
| `--f-h4` | 15 / 24 | 700 | prose h4 |
| `--f-h3` | 17 / 26 | 700 | prose h3, section titles of a view |
| `--f-h2` | 20 / 30 | 700 | prose h2, follow-up question, page titles (자료, 위키 page) |
| `--f-h1` | 24 / 34 | 700 | first question, prose h1, welcome |
| `--f-stat` | 28 / 36 | 700 | single-number answer |
| `--f-code` | 13 / 20 | 400 | code, diff, paths (`--lh-code: 20px` replaces every literal 19 px) |

**`--w-med: 600`** for control labels, selected rows and tab titles; everything else 400 or 700.
Malgun Gothic has no 600 (renders 700) while Segoe UI has: if Latin and Hangul look mismatched
on the company PC, set `--w-med: 700` (one token; §13.5). Letter-spacing 0 everywhere (h1 only:
−0.01em). `font-variant-numeric: tabular-nums` on tables, times, counts, line numbers, chart
text. `text-wrap: balance` on question headings, `pretty` on prose paragraphs (ignored where
unsupported). Measure: **`--measure: 42em`** (= 672 px at 16) for `p, li, blockquote, h*`.
App mode: inputs 16 px (no zoom on focus), prose stays 16/28, question 20/30.

### 2.7 Space, radius, heights, icons

Spacing (`--sp-n`, 4 px unit): `1`=4 `2`=8 `3`=12 `4`=16 `5`=20 `6`=24 `7`=32 `8`=40
**`9`=48 `10`=64**. Inside a group 4–8; between groups 12–16; between blocks of an answer 24;
before a prose heading 32, after it 12; between turns 56 (40 in app mode); page gutter 32
(desktop), 24 (768), 16 (390).

Radius: `--r-1` 6 (chips, rows, inline code, menu items) · `--r-2` 8 (controls) · `--r-3` 12
(cards, composer, menus, popovers, callouts) · `--r-4` 16 (dialogs, sheets' top corners).
Nested radius = outer − padding. Full round only for citation markers, avatars, dots, switches.

Heights and their ratios (new tokens in bold; app mode overrides every pointer target to ≥ 44):

| Token | Desktop | Compact | App | Icon | Icon ÷ h | Text ÷ h | Radius ÷ h |
|---|---|---|---|---|---|---|---|
| **`--ctl`** button, input, select | 36 | 32 | 44 | 18 | 0.50 | 0.39 | 0.22 |
| **`--ctl-sm`** small button, composer chips, segment item | 28 | 28 | 44 | 16 | 0.57 | 0.46 | 0.21 (r 6) |
| **`--ctl-lg`** welcome start, sheet primary | 44 | 44 | 48 | 20 | 0.45 | 0.34 | 0.18 |
| **`--row`** tree, list, menu row | 32 | 28 | 44 | 16 | 0.50 | 0.44 | 0.19 |
| **`--nav`** sidebar nav row | 32 | 28 | — | 18 | 0.56 | 0.44 | 0.25 |
| **`--cell`** table row | 36 | 32 | 40 | — | — | 0.39 | — |
| **`--tab`** tab strip | 40 | 36 | — | 14 | 0.35 | 0.35 | — |
| **`--head`** view heading | 48 | 44 | 52 | 18 | 0.38 | 0.31 | — |
| **`--composer`** composer min height | 92 | 84 | 104 | 18 | — | — | 0.13 (r 12) |
| app tab bar | — | — | 56 + safe area | 22 | 0.39 | 0.20 | — |
| chip | 22 | 20 | 24 | 12 | 0.55 | 0.55 | 0.27 |
| citation marker | 18 (hit 26) | 18 | 20 (hit 44) | — | — | 0.61 | round |

Horizontal padding = ⅓–⅖ of height: button 14, small 10, input 12, chip 8, menu row 10.
Icon-to-label gap 8 (6 in small). Icon-only buttons are square.

Icons: one inline SVG symbol set, 24 grid, stroke only, round caps and joins, `currentColor`.
Sizes **`--ico`** 18 (controls, nav), 16 (rows, menus, small buttons), 14 (tab glyph, chevrons),
12 (chips), 22 (app tab bar), 24 (empty state). Stroke 1.75 at ≥ 16, 2 at 14, 2.25 at 12
(optical weight). No emoji, no text glyph as icon: the `▸`/`▾` of `details` in app mode become
the chevron symbol. New symbols (§13.2): `i-cpu` (model), `i-gauge` (effort), `i-lock` (개인,
restricted), `i-shield` (approval), `i-plug` (connector), `i-wand` (skill), `i-tool`, `i-mail`,
`i-info`, `i-sidebar` (collapse), `i-print`, `i-expand-right` (wide view).

### 2.8 Elevation, motion, z-index

Elevation: 0 = surface colour only (everything in flow). `--e-1` `0 1px 2px rgb(40 32 16/.06)`
(composer, selected segment) · `--e-2` `0 8px 24px -6px rgb(40 32 16/.14)` (menu, popover,
tooltip, toast) · `--e-3` `0 24px 56px -16px rgb(40 32 16/.24)` (dialog, drawer, sheet, source
panel when over the text). Dark: `rgb(0 0 0/.5 | .6 | .7)`, and floating surfaces also keep a
1 px `--line` edge (shadow alone is invisible on dark).

Motion tokens: **`--t-1: 120ms`** (colour, opacity) · **`--t-2: 180ms`** (menu, popover,
tooltip, chevron, dialog in) · **`--t-3: 260ms`** (sidebar width, source panel, drawer, sheet) ·
**`--ease: cubic-bezier(.2,.8,.2,1)`** (enter, move) · **`--ease-in: cubic-bezier(.4,0,1,1)`**
(leave, at 0.7 × the duration). Enter = fade + 8 px translate (menus 4 px, from the anchor
side); the source panel and drawer slide on their own axis. Nothing bounces, nothing loops
except the spinner, skeleton pulse and indeterminate bar. Only `opacity`, `translate`, `rotate`
and `grid-template-columns` (sidebar) are animated.

Reduced motion (`prefers-reduced-motion: reduce`): every transition 0 ms; enter animations,
skeleton pulse, indeterminate bar, deck skeleton and the citation highlight flash off; the
spinner keeps turning (it is the only cue of work, 14 px, and always sits next to elapsed time
text); scroll-into-view is instant (`cite.js` already checks **[verified]**).

z-index (tokens, values as today **[verified]**): `--z-sticky` 2 (table head, labels) ·
`--z-split` 6 · `--z-pop` 8 (in-flow popover) · `--z-panel` 20 (source panel) · `--z-menu` 30 ·
`--z-tip` 40 · `--z-toast` 45 · `--z-skip` 50. `dialog` elements use the top layer; the menu
and toast must be re-parented or shown as popovers when a dialog is open (today's behaviour is
kept; do not add z-index hacks).

---

## 3. Layout grid

### 3.1 Shell (desktop mode, ≥ 1024; `data-mode` logic is unchanged **[verified `app.js`]**)

```
┌ sidebar --side-w ┬ main ─────────────────────────────────────┬ source panel (docked) ┐
│ project switcher │ tab strip (질문 only)                 40  │ head                  │
│ nav (6 rows)     │ view heading                          48  │ cited lines           │
│ ── 대화 ───────  │ ┌ reading column 680 ┐→ bleed to 920      │ …                     │
│ explorer tree    │ │ content            │                    │ foot (sync time)      │
│ ── status ─────  │ └────────────────────┘                    │                       │
│ foot             │ composer (질문 only)                      │                       │
└──────────────────┴───────────────────────────────────────────┴───────────────────────┘
```

CSS grid on `body`: columns `var(--side-w) minmax(0,1fr)`, rows `auto minmax(0,1fr) auto`.
`#rail` (project + nav) = row 1, `#panel` (explorer) = row 2, `#statusbar` = row 3, all in
column 1; `main` spans the three rows in column 2; `#split` on the right edge of column 1.
The elements and ids of `index.html` stay; only `#theme` moves into `#statusbar` (§13.2).
`--side-w` = `var(--panel-w)` (the splitter keeps writing `--panel-w` **[verified]**) or 56 px
when collapsed. The 24 px bottom status bar is gone: +24 px of content height.

| Window | Mode | Sidebar | Main | Reading column | Source panel |
|---|---|---|---|---|---|
| ≥ 1680 | desktop | 280 (drag 216–400) | rest | 680, bleed to 920 | docked `clamp(380px,28vw,520px)` |
| 1440 | desktop | 264 | 1176; 773 with panel | 680 | docked 403 |
| 1360–1439 | desktop | 264 | ≥ 715 with panel | ≥ 651 (`100% − 64`) | docked 381–403 |
| 1280 / 1366 | desktop | 264 | 1016 / 1102 | 680, bleed to 920 | **over** the text, 440, `--e-3`, no scrim |
| 1024–1279 | desktop | 232; **auto rail 56** on 파일·위키·SQL·비교 | 792 (968 with rail) | 680 | over, `min(440px,60vw)` |
| 768 (600–1023) | app | drawer 320 | 768 | 680 centred, gutter 24 | sheet from the right 480 + scrim |
| 390 (< 600) | app | drawer `min(86vw,360px)` | 390 | 358, gutter 16 | full screen |

Collapse rules, in order of loss: (1) source panel undocks < 1360; (2) sidebar becomes a rail on
list views < 1280 (the user can expand it; not remembered); (3) second panes of a view (category
list of 자료, file list of 비교) stack above the content < 900 of **main** width (use container
queries on `main`, not viewport, so a docked panel or wide sidebar triggers the same rule);
(4) < 1024 app mode: sidebar → drawer, nav → bottom bar, dialogs → bottom sheets, tabs → the
`▣ n` sheet. Forced desktop (`data-forced`) keeps `min-width:1100px` and scrolls sideways;
forced app on a wide window stays one 480 px column, as today **[verified]**.

Vertical budget at 1366×768 (browser window ≈ 660 px tall, app window ≈ 730): sidebar fixed
parts = 52 + 6×32 + 12 + 36 + 28 + 36 = 356 → ≥ 9 conversations (13 in the app window, 16
compact). Main: 40 + 48 + composer 92 + note 20 = 200 → ≥ 460 px of answer.

### 3.2 Sidebar

```
┌──────────────────────────────┐
│ [SH] shop  [개인]       ⌄  ⟨ │ 52  project switcher (menu) + collapse
│ ▢ 질문                       │ 32  nav: icon 18, label 14/22, badge right
│ ▢ 자료                       │      current = --bg-sunken fill, --ink, 600
│ ▢ 위키                    3  │      badge: count chip (warn-soft) / dot / spinner
│ ▢ 기준                    1  │
│ ▢ SQL                        │
│ ▢ 설정                       │
│ ─────────────────────────────│ 1 px --line, 6 px above and below
│ 대화            ⌕  ✎  ▣  ⇅  │ 36  caption 12/700 --ink3 + 28 px icon buttons
│ (search field 32 when ⌕)     │
│ 고정 / tree rows 32 …        │ flex 1, scrolls; indent 16 per level, guides --line
│ ─────────────────────────────│
│ ● AI 연결됨 · 14:02 동기화   │ 28  two buttons side by side, each truncates
│ ◔ 답변 중 2 · 대기 1     ■   │ 28  only while something runs; ■ = 모두 중지 menu
│ ◐ 테마            askdb 0.9  │ 36  theme button, version (--ink3, 12)
└──────────────────────────────┘
```

Rail (56 px): avatar 32, six 40 px icon buttons with tooltips (labels become `.sr`), status
dots (AI dot, sync icon, spinner with count), theme, expand. Width change animates
`grid-template-columns` over `--t-3` (only when `data-animate`, as today). The explorer is
shown on every view in desktop mode (today only on 질문 **[verified `paintLayout`]**): the shell
no longer changes shape between views.

Project switcher: avatar (28, `--accent-fill` on `--on-accent`, initials, r 8) + name 14/700 +
meta 12 `--ink3` ("자료 9 · 대화 12") + chevron; opens the project menu (existing). A project
marked 개인 (0.8) shows the `개인` chip after the name, everywhere the name appears.

### 3.3 Reading column and bleed

`.thread` and `.composer` are size containers. Children: `width: min(var(--read), 100% - 2 *
var(--gutter))`, centred; **`--read: 680px`**. Wide blocks (`.tablecard`, `.codebox`,
`.diffblock`, `.preview`, `.deck`, `.show-media`) get
`max-width: calc(100% + var(--bleed))`, `width: max-content; min-width: 100%`, where
**`--bleed: clamp(0px, (100cqw - var(--read)) / 2 - var(--gutter), 240px)`**: they grow to the
right only when their content needs it and the window has room, up to 920. Charts, prose,
callouts, evidence and the composer never bleed. Below that, tables scroll inside themselves
with a fade on the clipped edge and a sticky first column when there are ≥ 6 columns.

Other views: `.column` 960 (lists, 자료, 평가), `.column.narrow` 720 (설정, forms), wiki page
720 with `--measure`, files/diff/SQL fill the main area.

---

## 4. Components

States are listed once here; a component names only what differs. Common: **hover**
`--bg-sunken` fill (or one step darker fill for filled buttons); **active** `--bg-press`, no
movement (the 1 px `translate` of today is removed: rows must not move); **focus-visible** 2 px
`--focus` ring, offset 2 px (−2 px inside scrolling lists and tabs), never removed, never only a
colour change; **disabled** `opacity:.45`, `cursor:default`, no hover; a control that is
unavailable for a reason the user can fix stays focusable with `aria-disabled=true` and a
tooltip saying why; **loading** label stays, a 14 px spinner replaces the icon, width does not
change, `aria-busy=true`; **error** `--crit` edge + message line under the control with
`aria-describedby`, `aria-invalid=true`.

### 4.1 Buttons (`.btn`)

| Variant | Rest | Hover | Use |
|---|---|---|---|
| secondary (default) | `--bg-raised`, 1 px `--line-btn`, `--ink`, 600 | `--bg-sunken` | most actions |
| `.primary` | `--accent-fill`, `--on-accent` | `--accent-fill-hover` | one per view or dialog |
| `.danger` | `--crit-fill`, `--on-accent` | 8 % darker (token, not `filter`) | confirm of a destructive dialog only |
| `.quiet` | transparent, `--ink2` | `--bg-sunken`, `--ink` | toolbars, row actions, icon buttons |
| **`.ink`** | `--ink` fill, `--bg` text | `--ink2` fill | **중지** in the composer (§5.9): prominent, not a colour of danger |
| `.small` | height `--ctl-sm`, 13 px, padding 10 | | inside cards, code heads, footers |
| `.iconbtn` | square, icon 18 (16 small) | | needs `aria-label` + tooltip |

Height `--ctl`, padding 0 14, radius `--r-2`, gap 8, `white-space:nowrap`. A button that opens a
menu has a 14 px chevron and `aria-haspopup`. Split actions are not used.

### 4.2 Inputs

Text input, select, textarea, search box: height `--ctl`, `--bg-raised`, 1 px `--line-strong`,
radius `--r-2`, padding 0 12, placeholder `--ink3`. Focus: ring replaces nothing (edge stays).
Search box: 16 px icon left, clear button (28) right when not empty, `Esc` clears then blurs.
Checkbox/radio 16 px (`accent-color: var(--accent-fill)`), hit row `--row`. **Switch** (new, for
on/off settings such as 근거 번호, 자동 동기화 pause): 36×20 track, 16 thumb, `role=switch`,
label left, state word right ("켜짐"/"꺼짐") so it is not colour only. Field = label 12/700
`--ink2` above, help 13 `--ink2` below, error replaces help. Native `<select>` stays native
(Windows/Edge draws its own list; **[unverified]** look in dark).

Segmented control (`.seg`, `.srcseg`): track `--bg-sunken`, padding 2, items `--ctl-sm`,
selected = `--bg-raised` + 1 px `--line-btn` + `--e-1` + 700. Radios or links with
`aria-current`, arrow keys move.

### 4.3 Chips, badges, markers

Chip: height 22, padding 0 8, radius `--r-1`, 12/700, optional 12 px glyph; kinds neutral
(`--bg-sunken`, `--ink2`), `good`, `warn`, `crit`, `info`, `accent`; removable chip adds a 20 px
`×` (44 in app). Count badge: 18 px pill, tabular. State dot 8 px always with text beside it.

### 4.4 Callout

Radius `--r-3`, padding 12 16, 16 px glyph, head 14/700 in the kind's colour, body `--ink`.
`info` = `--bg-subtle` + `--line`; `good|warn|crit` = soft fill, no edge (forced colours: 1 px
edge). Action button right (below, full width, in app). Long messages scroll at 240 px.
**Consent block** (new, 0.8): a `warn` callout whose last line is a required checkbox; the
primary button of the dialog stays `aria-disabled` until checked, with the tooltip "위 내용을
확인해 주세요".

### 4.5 Table (`.tablecard`, `dataTable`)

In an answer: **no card**. Caption above (13/700: "표 1. …"), head row 12/700 `--ink2` with a
1 px `--line-btn` rule below, rows `--cell` with 1 px `--line` rules, no vertical lines, no
zebra; numbers right-aligned tabular; total row 700 with a `--line-btn` rule above; hover row
`--bg-sunken`; `null` in `--ink3`. Foot (13 `--ink2`): row count left; right: `복사` · `CSV` ·
`엑셀` (quiet small buttons with icons; 엑셀 only when the server offers it **[verified]**).
Max height 420 with sticky head (`--bg`), keyboard-scrollable region (`tabindex=0`,
`role=region`, labelled). Elsewhere (SQL result, 평가, settings) the same table sits in a
`.card` (`--bg-raised`, `--line`, `--r-3`). Sortable heads (0.8 lists): `aria-sort`, arrow glyph.

### 4.6 Code, numbered lines, diff

Code box: `--bg-code`, 1 px `--line`, `--r-3`; head 32 px (language 12/700 `--ink3`, right:
`줄바꿈` toggle, `복사`); body 13/20, padding 12 16, max 420 then `펼치기`. Inline code:
`--bg-sunken`, r 4, padding 1 5, 0.875em mono. Numbered lines (`lineBlock`): number column
`--ink3` right-aligned, cited lines `--accent-soft` with a 3 px `--accent` inset bar and a label
row "인용 41–44행" (`--accent-ink`, 12/700). Diff block: head (file path mono 13/700, `+6 −3`
in `--good`/`--crit` with signs, `나란히|한 줄로` segment, `복사`), `@@` row `--diff-hunk`
`--ink2`, lines 20 px: number(s) · sign · code; word changes `--diff-*-word` + underline;
split view from 900 px of its own width, two panes scroll together. Truncated diff: a foot row
"나머지 n줄" + `더 보기`.

### 4.7 Menu, popover, tooltip, toast, dialog, sheet

- **Menu** (`#menu`, `role=menu`): `--bg-raised`, `--line`, `--r-3`, `--e-2`, padding 4, rows
  `--row` (r 8), icon 16, label, hint right (`--ink3` 12), separators, danger rows `--crit`
  (hover `--crit-soft`), checked rows `menuitemradio`/`menuitemcheckbox` with a tick column.
  Min 200, max 320. Opens below-start of its anchor, flips; first item focused; arrows wrap,
  Home/End, typeahead, `Esc` closes and returns focus, Tab closes.
- **Popover** (new shared part, used by the model picker and scope): same surface, `--r-3`,
  width 320 (max `calc(100vw - 16px)`), optional head (title 13/700 + search), list, foot note
  (12 `--ink3`). In app mode it is a bottom sheet.
- **Tooltip** (`#tip`): `--toast` fill, `--toast-ink`, 12/16, padding 4 8, r 6, after 500 ms
  hover or at once on keyboard focus; never the only place of information except icon-button
  names (which are also `aria-label`).
- **Toast**: `--toast`, `--toast-ink`, 14/22, padding 10 16, `--r-3`, `--e-2`, bottom centre
  24 px above the composer edge (above the tab bar in app), max 3, 4 s (8 s with an action,
  stays while hovered or focused), `role=status`; errors that need action are callouts, never
  toasts.
- **Dialog** (`#dlg`): width 520 (`760` for 평가·connector steps), `--bg-raised`, `--r-4`,
  `--e-3`, scrim; header 20 24 8 (title 17/700, close 32), body gap 16 padding 8 24 24, footer
  right-aligned (secondary then primary), 1 px `--line` above only when the body scrolls. Focus
  goes to the first field (or the safest button in a confirmation); `Esc` and the scrim close
  unless work would be lost (then they ask). Destructive confirm: says what is deleted and that
  it cannot be undone; the danger button names the act ("대화 3개 삭제").
- **Sheet** (app): from the bottom, top corners `--r-4`, a 36×4 grabber, max 90 dvh, footer
  buttons stacked full width (primary on top), safe-area padding.
- **Stepper dialog** (new, 0.8 connectors and restore): a 3-step head ("① 주소와 인증 ─ ② 범위 ─
  ③ 확인", current `--accent-ink` 700 with `aria-current=step`, done with a tick), `이전` left,
  `다음`/final action right.

### 4.8 Progress, skeleton, empty

Progress bar 4 px, r 2, track `--bg-sunken`, value `--accent-fill`; over the expected time
the value turns `--warn` **and** the text says "평소보다 오래 걸리고 있습니다". Spinner 14 px,
2 px stroke. Skeleton: lines of the final line height (no shift when content arrives), pulse
1.2 s. Empty state: 48 px tile icon, title 17/700, one sentence `--ink2`, one primary action,
max 440, top third of the area (not vertically centred below 600 px height).

### 4.9 View heading (`viewhead`)

Height `--head`, padding 0 32 (0 8 app), **no bottom rule** on document views (질문, 위키 page);
1 px `--line` on tool views (파일, SQL, 비교). Parts: [drawer button app] [expand-sidebar button
when collapsed] crumbs (13 `--ink3`, loses its left end first) › title (15/700, editable on
double-click/F2/Enter) · `.sub` · actions right (quiet small) · `⋯`. Page-style views (자료,
기준, 설정) instead use a **page title block** inside the scroll area: h1 20/30, one sentence
13 `--ink2`, actions right; the 48 px bar then holds only the segment (`등록|파일|비교`).

---

## 5. 질문 (chat)

### 5.1 Tab strip

```
│‹│ ○ 3분기 지역별 매출 × │ ◔ 재고 회전 분석 0:42 ■ × │ ● 주간 점검  새 답 × │ ⚠ 환불 원인  실패 × │ + │ ⌄ │
```

Height `--tab`, surface `--bg-subtle`, 1 px `--line` below. Tab: min 120, max 220, padding
0 6 0 12, gap 6: glyph 14 · title (ellipsis; tooltip with the full title and folder) · word or
time (13, tabular) · **stop** (20, only while answering or queued; `aria-label` "이 답변 중지")
· close (20; visible on hover, focus and on the selected tab; always on touch). Separator
1 px `--line` between unselected tabs. Selected: `--bg`, 2 px `--accent` top. Answering: 2 px
progress along the bottom edge (expected time known) or indeterminate. Drag to reorder (drop
mark = 2 px `--accent` bar). Overflow: scroll with `‹ ›` buttons and the `⌄` list menu.
`role=tablist`/`tab`, roving tabindex, ←/→, Home/End, Delete or middle click closes, `Ctrl+W`
is not taken (browser).

### 5.2 A turn (`.entry`)

```
(56 px; 1 px --line above every turn but the first)
질문 heading  24/34 first · 20/30 later · balance            [다시 질문] [복사]  ← on hover/focus
◷ 오늘 14:01 · ▤ 범위: 재무 외 1 · 📎 배송규정.md · ± diff 1          13 --ink3; chips open what they name
────────────────────────────────────────────────────────── 1 px --line, 16 above, 24 below
answer blocks, gap 24 …
근거 (§5.6)
────────────────────────────────────────────────────────── 
쿼리 3개 · 26초 · 14:02 · 연결 이름 · 모델 이름 · 추론 높음      [계산 방법] [슬라이드로] [답 복사] [⋯]
```

- The `질문` label of today becomes `.sr`; the blue-edged box is removed. A question longer than
  120 characters or with a line break is `16/26`, 600, clamped to 6 lines with `펼치기`.
  Attached diff stays a folded `details` under the meta line.
- Footer: facts 13 `--ink3` tabular, wrap; actions quiet small. `⋯` (turn menu): `Markdown
  복사` · `여기까지 복사` · `대화 전체 복사` · `이 답 인쇄` (P3) ‖ 엑셀로 내보내기 lives in the
  view's `⋯` as today. After a copy: toast "…복사했습니다"; without clipboard access the text is
  shown selected in a dialog (kept **[verified]**).
- Model and effort appear in the facts of **every** answer ("모델 이름 · 추론 높음"; effort
  omitted when the model has none; "추론 자동"). When they differ from the previous turn they
  are `--ink2` 700 so a change is noticed.

### 5.3 Prose (`.md`)

16/28 `--ink`; paragraphs gap 16; `h1` 24/34, `h2` 20/30, `h3` 17/26, `h4` 15/24, margin 32
above / 12 below; lists indent 24, numbered "cause" lists use a 20 px round number in
`--bg-sunken`; `strong` 700; links `--accent` underlined (offset 3 px), external links get the
link card treatment (§5.5), never open by themselves; blockquote = 3 px `--line-btn` bar,
`--ink2`; `hr` 1 px `--line`, 32 margin; task list boxes read-only; `mark` `--warn-soft`.
Single-value answer (`.stat`): label 13 `--ink2`, value 28/36 700.

### 5.4 Chart (`.figure`)

No card. Caption above (13/700 "그림 1. …" with the unit), plot 680×296 (2.3:1; 1.4:1 at 390),
grid `--grid`, zero line `--axis`, tick text 12 `--ink2` tabular, direct labels 13/700 `--ink`
at line ends, an annotation is a dashed `--ink3` line with a 12 px label. Legend (when > 4
series) above the plot, markers as §2.3. Tooltip = `#tip` with all series at that x. The plot
has `role=img` and an `aria-label` summary; the data is always also reachable as the table of
the same answer or `계산 방법`.

### 5.5 Diff blocks, media, link cards, HTML/SVG preview, decks

- **Diff of an answer** (`.dv-answer`): provenance line first (13 `--ink2`: which two sides,
  "askdb가 계산"), file list as compact rows (letter · path · `+n −n`), then the diff block of
  §4.6; guessed diffs carry a `warn` callout "추정한 비교입니다".
- **Photo/video** (`.show-media`): frame `--bg-sunken`, r 8, max height 480, caption row (name
  mono 13 `--ink2`, `크게 보기`, `원본 열기`); video has native controls, never plays by itself
  **[verified test]**; failure = neutral tile with the reason. Zoom = dialog up to 1200 wide.
- **Link card**: one row card (`--bg-raised`, `--line`, `--r-3`, padding 12 16): globe 16 ·
  host 14/700 · `열기`/`복사`; URL mono 13 `--ink2` breaking anywhere; origin line 13: inside =
  `--ink3`, **outside the registered sources = `--warn` 700 with the warn glyph and the word
  "외부 주소"**.
- **HTML/SVG preview** (`.preview`): bar (segment `미리 보기|코드`, note right 13 `--ink2`),
  frame 420 (320 app) resizable, always white inside (the document's own page), sandboxed
  **[verified]**. A rejected SVG is shown as a code block with an `info` line saying why.
- **Deck**: 16:9 stage with 1 px `--line`, `.paper` palette unchanged, bar: `‹ 3 / 12 ›`,
  `전체 화면`, `내려받기`.

### 5.6 Citations and 근거

Marker (`.cite`): 18 px round pill, min-width 18, 11/700 tabular, `--accent-soft` fill, 1 px
`--accent` at 35 % mixed to a solid token **`--accent-edge`** (`#9CCBC8` / `#2B5F5C`),
`--accent-ink`; hover/focus = `--accent-fill` + `--on-accent`; pressed (its source is open) =
the same filled look + `aria-expanded=true`. Raised 0.3em, hit area 26 px (44 in app, by
`::after`). `aria-label` "근거 2 열기". Adjacent markers have a 2 px gap.

`근거` section (`.cite-sec`): h3 17/700 "근거", then rows (no boxes; 1 px `--line` between;
padding 12 0):

```
(1)  ▤ 표     model.orders  쿼리 1                                   78,837행
              지역·월별 결제 완료 주문 합계                           [원문 열기]
(4)  ▯ 문서   규정/환불_정책_v3.md  41–44행                오늘 14:02 동기화
              "배송 지연에 따른 환불은 수수료를 부과하지 않는다."
```

Number marker · kind (glyph + word: 표, 코드, 문서, 웹, 파일) · name (mono 13/700, `--accent`
underline; opens the source panel) · locator (13 `--ink2`) · right: row count or sync time
(13 `--ink3`); second line: quoted text (≤ 6 lines mono or prose, `더 보기`) or a 5×6 result
preview table. The row whose marker was clicked gets `--accent-soft` (class `hit`), scrolls into
view and takes focus. Foot: `인용하지 않은 참고 자료 n개` (details) and notes ("답에 있던 근거
번호 [9]는 제공한 자료에 없어 표시하지 않았습니다", `info` glyph). With 근거 번호 switched off
(설정) the section is absent and markers are plain text; nothing else moves.

### 5.7 Source panel (`#srcpanel`)

```
┌ 규정 / 환불_정책_v3.md                         × ┐ head: path 15/700 (mono for code), close
│ 근거 4 · MD · 62행 · 3.1KB                        │ meta 13 --ink3
│ [복사] [전체 화면으로] [± 비교]                   │ small buttons
├───────────────────────────────────────────────────┤
│ 39  ## 4. 환불 수수료                             │ numbered lines; cited range highlighted,
│ ▌인용 41–44행                                     │ label row, scrolled to 1/3 from the top
│ 41  환불 금액의 3%를 수수료로 부과한다.           │
├───────────────────────────────────────────────────┤
│ 이 근거를 쓴 문장                                 │ 12/700 caption + the sentence(s), click →
│ "규정은 배송 지연으로 인한 환불에 …"              │ scroll the answer to it
├───────────────────────────────────────────────────┤
│ ⓘ 오늘 14:02 동기화 기준입니다. …                 │ foot 13 --ink3; stale = warn strip
└───────────────────────────────────────────────────┘
```

Docked (≥ 1360): `--bg-subtle` surface, 1 px `--line` left, no shadow; main gives way (the
thread column re-centres over `--t-3`). Over (1024–1359): `--bg-raised`, `--e-3`, no scrim,
closes on `Esc` or a click on its close button (not on outside click: the user is comparing).
Left edge is a splitter (`role=separator`, ←/→ 16 px, Home/End) 360–720, width remembered.
`role=complementary`, labelled; opening moves focus to its heading, closing returns it to the
marker. Table source: the result table (sticky head) instead of lines. Stale source (changed
after the answer): `warn` strip "이 답 이후 자료가 바뀌었습니다" + `지금 내용 보기`.

### 5.8 Answer in the making, queued, failed, stopped

- **Answering**: under the question, a `진행` block: no card, 2 px `--accent` bar on the left,
  padding-left 16. Head: spinner · "답을 만들고 있습니다" 14/700 · elapsed `0:42` · right:
  `중지` (small secondary). Steps: tick (done, `--good`) / arc (now, label 700) / ring (to
  come), each with its duration; queries fold open to SQL. Progress bar with the time line
  "예상 26초 · 지금 42초" (13 `--ink2`); over time → bar `--warn` + sentence; a limit shows
  "10분이 되면 자동으로 중지합니다". Streaming prose appears below the block; the block folds
  to one line ("단계 4개 · 26초", details) when the answer completes: height changes only at
  that moment.
- **Queued**: one row: `i-queue` · "대기 중 · 앞에 1개" · `대기 취소` (small quiet). The
  question heading is already in place.
- **Failed**: `crit` callout: head "답을 만들지 못했습니다", one Korean sentence with the next
  step, `다시 시도` (primary small), details fold with the technical message (mono, scroll).
- **Stopped**: the partial answer stays; below it an `info` row with the square glyph: "■
  중지했습니다 · 0:42" + `다시 질문`. Facts line shows "중지됨" instead of a duration. A stopped
  turn is never styled as an error.
- **Sync running / AI not connected**: the composer's `why` line (callout above the box) says
  what blocks sending and offers the one action (`설정 열기`, `동기화 보기`).

### 5.9 Composer: attachments, scope, **model**, **effort**, send and stop

```
┌───────────────────────────────────────────────────────────────────────────┐ --bg-raised, 1 px
│ [▯ 배송규정.md · 준비됨 ×] [± order_repo main↔feature ×] [개인 메일 포함 ×] │ --line-strong, r 12,
│ 데이터에 대해 물어보세요                                                   │ --e-1; focus-within:
│                                                                           │ 2 px --focus ring
│ [📎] [▤ 범위: 전체 ⌄] [◇ 모델 이름 ⌄] [◔ 추론: 보통 ⌄]            [  ↑  ] │
└───────────────────────────────────────────────────────────────────────────┘
  예상 답변 시간: 보통 26초 · 질문과 조회 결과는 연결된 모델로 전송됩니다.      12/16 --ink3, one line
```

Box: padding 12 12 8 16; tray (chips, only when not empty) · textarea 16/28, 1–8 lines then
scroll, `Enter` sends, `Shift+Enter` new line (IME composition never sends **[verified
pattern]**) · control row height `--ctl-sm` (28; 44 app), gap 4. Left group, in this order:

1. **Attach** (icon button `i-clip`, "파일 첨부"). Drop target = the whole 질문 view (dashed
   2 px `--accent` inset overlay, `--accent-soft` at 60 %, "여기에 놓아 첨부").
   Attachment chip states: `올리는 중 42%` (spinner) · `준비됨 · 표 1개` (`good`) · `실패`
   (`crit`, tooltip reason, `다시`). First use shows the one-time note about where attachments
   are stored, dismissible.
2. **Scope chip** "범위: 전체" (`i-src`; `accent` kind when narrowed: "범위: 재무 외 1") → popover
   with the category/source checkbox tree, search, "선택 n개", `전체로 되돌리기`.
3. **Model chip** (`i-cpu` + name, max 200 px, ellipsis, chevron).
4. **Effort chip** (`i-gauge` + "추론: 보통", chevron).

Right: **send** (36×36, primary, `i-up`, `aria-label` "보내기"; `aria-disabled` when empty or
blocked, tooltip says why). Chips are `.btn.quiet.small` with 1 px `--line-btn`; at < 560 px of
composer width the chip labels drop to icons + value only ("보통"), then to icons with tooltips.

**Model picker** (popover, 320 wide, anchored above the chip):

```
┌ 모델 ───────────────────────────────┐ head 13/700; search field when > 8 models
│ [⌕ 모델 검색]                        │   (role=combobox, aria-controls → listbox)
│ 연결: 사내 게이트웨이                │ group caption 12/700 --ink3 (one group per connection)
│ ✓ 모델 가  [기본]             추론 ◔ │ option 36: tick column 16 · name 14 · chips ·
│   모델 나                     추론 ◔ │   right: effort glyph if the model supports it
│   모델 다                            │ current = tick + 600; active (keyboard) = --bg-sunken
│ ─────────────────────────────────── │
│ 이 대화에만 적용됩니다. 기본값은     │ foot 12 --ink3 + link "설정 › AI 연결"
│ 설정 › AI 연결에서 바꿉니다.         │
└──────────────────────────────────────┘
```

- Trigger: `button` with `aria-haspopup="listbox"`, `aria-expanded`, label "모델: {이름}".
  List `role=listbox` (`aria-activedescendant`), options `role=option` + `aria-selected`.
  Keys: ↓/↑ move (open from the trigger with ↓, Enter or Space), Home/End, typeahead by name
  (or the search field when present: focus stays in the field, arrows move the active option),
  Enter selects and closes, `Esc` closes without change, Tab closes; focus returns to the chip.
- States: **loading** (three skeleton rows, "모델 목록을 불러오는 중"); **error** ("모델 목록을
  가져오지 못했습니다" + `다시 시도`; the current model stays usable); **single model** (chip is
  plain text with no chevron, not a button); **model no longer offered** (chip `warn` kind with
  the warn glyph: "모델 가 · 사용할 수 없음"; send is blocked with the reason until another is
  chosen); **not connected** (chip `aria-disabled`, tooltip "AI 연결이 필요합니다").
- The choice is per conversation and remembered with it; a new conversation starts from the
  default. Changing the model while this tab answers applies to the next question (the chip
  shows it; a 13 px hint in the popover says "다음 질문부터 적용됩니다").
- Names are whatever the connection reports, in plain text. No logo, no brand colour, no
  marketing tag; the only chips are `기본` and what the server states as a capability.

**Effort picker** (menu, 240 wide): `role=menu` with `menuitemradio` rows of 44 px (two lines):

| Row | Second line (13 `--ink2`) |
|---|---|
| 자동 | 질문에 맞게 정합니다 |
| 낮음 | 가장 빠름 · 간단한 조회 |
| 보통 | 대부분의 질문 |
| 높음 | 여러 단계 분석 · 더 느림 |
| 최대 | 가장 꼼꼼함 · 가장 느리고 비용이 큼 |

Only the levels the model offers are listed. Keys as §4.7 menu. Chip label "추론: {단계}".
**Model without effort**: the chip stays in place (no layout jump when switching models),
`aria-disabled=true`, label "추론: 없음", tooltip "이 모델은 추론 강도를 고를 수 없습니다".
**Connection without the concept at all**: the chip is not rendered. The expected-time line
below reflects the chosen level when the server knows it ("예상 답변 시간: 높음 기준 보통 1분
40초").

**Stop.** While this tab answers, the send slot becomes **중지**: `.btn.ink`, 36 high, square
icon + label "중지" (icon only < 560 px), `aria-label` "답변 중지 (Esc)". If the textarea holds
text meanwhile, a second button `대기열에 추가` (secondary, `i-queue`) appears to its left and
`Enter` queues. After a click the button shows a spinner and "중지하는 중" until the server
confirms; then the stopped state of §5.8.

| Where | Control |
|---|---|
| Composer | `중지` in the send slot; **`Esc`** when focus is in the composer or the thread, nothing floating is open, and no IME composition is active |
| `진행` block | `중지` (small) |
| Tab strip | stop button on the answering/queued tab; sheet row in app mode |
| Queued question | `대기 취소` on its row and on its tab |
| Sidebar foot "답변 중 n · 대기 n" | menu: one row per running answer (title, elapsed, `중지`), last row **`모두 중지`** (danger text); asks once when n ≥ 2: "답변 3개를 중지할까요? 지금까지의 답은 남습니다." |

`Esc` stops at once (no confirmation: stopping keeps the partial answer and `다시 질문` is one
click); the toast "답변을 중지했습니다" confirms. Announced through the live region.

### 5.10 Empty conversation

Centred in the top third of the thread: tile icon, "무엇이 궁금하세요?" 20/30, meta line
(project · 표 5개 · 문서 2개 · 오늘 01:18 동기화), up to 4 suggestions as left-aligned rows
(`--bg-raised`, `--line-btn`, r 8, 44 high, full column width ≤ 480, arrow glyph right; today's
centred pills of uneven width are replaced). No sources yet: the three-step guide with the
current step highlighted and the one action.

---

## 6. Other screens

### 6.1 Welcome (first run) and restore

```
                 askdb                                   wordmark 17/700, --ink
     자료에 대해 우리말로 물어보세요                      24/34
     폴더, 저장소, 웹사이트를 등록하면 …                  16/28 --ink2, measure 30em
     ① 자료 추가   ② 동기화   ③ 질문                      three rows, number disc 24, title 14/700 + line 13
     프로젝트 이름 [내자료              ]                 field (--ctl-lg 44)
     [            시작하기             ]                 primary, --ctl-lg, full width
     ──────────────────────────────────
     백업에서 복원 ⌄                                      folded details; open when backups exist
       백업 폴더 경로 (mono, 복사)
       오늘 01:23 · shop · 수동 · 8 KB   [새 프로젝트로 복원…]
```

One 480 px column on the page surface (no card; a card on an empty page is decoration), top at
16 vh. No sidebar. Restore: list rows 44 with the button right; choosing one opens the stepper
dialog (이름 → 확인 → 복원 중 with progress → done row with `열기`). Restored state: `good`
callout "복원했습니다" + primary `프로젝트 열기`. Errors (newer format, damaged zip): `crit`
callout with the reason and what to do. 390: same column, gutter 16.

### 6.2 자료 — 등록

Page title block (자료 · sentence · `자료 추가` secondary · `지금 동기화` primary). Then the
sync line: glyph + "오늘 14:02에 동기화했습니다." 14/700 + counts 13 `--ink2` + right:
`자동 동기화 30분마다 ⌄`. Running sync replaces the line with the running card (stage, item,
`n / m`, progress, `중지`). Then two panes: categories 220 (search, tree rows `--row` with
counts, `＋ 분류`, drag a source onto a row) and the list:

```
규정  자료 2개                                               group head 13/700 + count, --line-btn rule
▯ 환불_정책  파일 묶음                    문서 6      [✓ 최신]  ⋯    row 56: icon 18 · name 15/700 + kind 13 --ink2
  파일 6개 · 1.2MB                        오늘 14:02                         second line mono 13 --ink2 (path breaks anywhere)
```

Right block: counts (13 tabular) over sync time (13 `--ink3`), state chip (최신 `good` · 변경
n건 `warn` · 동기화 실패 `crit` · 받는 중 `info` + spinner · 인증 필요 `warn` + lock), `⋯` menu
(파일 보기, 분류 이동, 다시 동기화, 범위 수정, 삭제). Rows have no card; hover `--bg-sunken`
over the full row width. An upload bundle row expands in place (file list, `파일 추가`, drop
zone). Compact density: one line per row (name · path · counts · chip), as A. Below:
`가져오지 못한 항목` (details with a filterable table). Automatic sync (when opened from the
sync line): a card with `주기` select, next run, pause switch, the honest note ("askdb가 켜져
있을 때만 동작합니다 …"), and history rows (time · result chip · counts).

Add dialog: kind chooser as a list of rows (icon · 폴더 / GitHub 저장소 / 웹사이트 / 파일 올리기,
one line each; 0.8 kinds join the same list), then the form of the kind. Upload: drop zone
(dashed `--line-strong`, r 12, 120 high, "파일이나 폴더를 끌어다 놓거나 [파일 선택]"), staged
list (name · size · `×`), refused list with reasons (`warn`), job rows with progress.

### 6.3 자료 — 파일, and 비교

파일: three parts in a row: tree pane 280 (`--bg-subtle`, source select, search, tree rows
`--row`, `role=tree`), viewer (head: path 15/700 mono, meta, actions `복사` · `비교에 추가` ·
`줄바꿈`; body: numbered lines or the table view; foot: notes and pager). Empty viewer: "왼쪽에서
파일을 고르세요".

비교 (B's order: summary before text):

```
비교                                              [등록|파일|비교]
order_repo의 main과 feature/refund를 비교했습니다. 파일 3개, 추가 26줄, 삭제 5줄.
왼쪽 [order_repo ⌄][main ⌄]  ⇄  오른쪽 [order_repo ⌄][feature/refund ⌄]   문맥 [3줄 ⌄]  [비교]
─────────────────────────────────────────────────────────────────────────────────────
바뀐 파일            │ ▢ 이 변경의 요약 (when asked: prose 16/28 with citation markers)   [이 변경 설명 요청]
M src/fees.py +6 −3  │ ┌ src/fees.py  +6 −3            [나란히|한 줄로] [복사] ┐
A tests/…    +18 −0  │ │ @@ −10,8 +10,11 @@                                    │
```

Form in one row from 1100 px of main width (stacked below); side kinds (자료 파일 / 붙여 넣은
글 / 원격 가지) as a segment per side. File list 240 (rows 36: letter in `--good`/`--crit`/
`--ink2` + path + counts), stacks above < 900. `이 변경 설명 요청` puts a diff chip into the
composer of a conversation (existing flow).

### 6.4 위키

List pane 300 (`--bg-subtle`): search, segment `전체|확인 필요|확정`, build card while running
(stage, item, progress, `중지`), groups (caption + count), rows `--row` (name + chip `AI 초안`
`info` / `확정` `good` / none), rejected rows `--ink2` with `되살리기`. Page: head (title 20/30,
kind chip, state chip; meta mono 13: path · 갱신일), `info` strip for a draft ("AI가 자료에서
정리한 초안입니다. 근거를 확인한 뒤 확정하세요."), body = prose rules of §5.3 at 720, `근거`
list (rows as §5.6, opening the source panel), `메모` (human part, dashed `--line-btn` box when
empty), foot bar: `사용 안 함` (quiet) · `고치기` · `확정` (primary). Editing: mono textarea
fills the page, foot `취소` · `저장`. Build dialog: scope checklist with counts, plan line
("문서 86개 · 예상 4분"), honest note on what is sent. Empty: explain + `위키 만들기`.

### 6.5 기준: 정의 검수 and 답변 평가

정의 검수: groups (h3 + help), items as rows in a card: name 15/700 + technical name mono 13
`--ink2`, confidence meter (80×4 with the number beside it), text, actions right (`확정`
primary small, `고치기`, `⋯`).

답변 평가: page title block (`문항 추가` · `정답 SQL 확인` · `평가 실행` primary). **점수 기록**:
legend + rows (time · connection/model plain text · "통과 2 · 실패 1 · 확인 대기 0 / 3" ·
120×8 bar). Bar parts differ by pattern as well as colour (solid = 통과, 45° hatch = 실패,
vertical ticks = 확인 대기) **[verified today; kept]**. **문항 × 실행** matrix: first column the
question (2-line clamp, link style on hover, tags as chips), then one column per run (latest
first, tabular date head); cells are 64×28 buttons: `✓ 통과` (`good`), `✕ 실패` (`crit`), `?
확인` (`warn`), `–` none. Running: `info` card with spinner, "3 / 12 · 지금: {질문}", progress,
`중지`. Detail dialog (760): question, expected vs got side by side (tables or text), verdict
with reasons, `통과로 판정`/`실패로 판정` for human-judged cases.

### 6.6 SQL

Left pane 260 (`--bg-subtle`): 표 search, tree (group → table with row count → columns with
type chips), `SELECT 넣기`. Right: editor (`--bg-code`, mono 13/20, min 96, resizable),
`실행` primary (`Ctrl+Enter`) + limit note, result table in a card filling the rest (sticky
head), error callout with the message in a code box. App: the pane opens as a sheet.

### 6.7 설정

One 720 column of sections with a sticky in-page index on the left from 1200 px of main width
(AI 연결 · 답변 · 자동 동기화 · 백업과 복원 · 화면 · 이 프로젝트 · [0.8] 연결·스킬·도구). Each
section: h2 17/700, one sentence, a card.

- **AI 연결**: option rows (radio cards: name 15/700, one line, capability chips right;
  selected = 1 px `--accent` + `--accent-soft`), model field (text or select from the reported
  list), `연결 확인` → step list P1–P4 (ring → spinner → tick/`✕` with a Korean sentence and a
  detail fold). Unsaved changes: sticky foot bar in the card (`되돌리기` · `저장`).
- **답변**: switch `근거 번호 표시` with what it changes; default model and default effort
  (the same pickers as §5.9, as selects).
- **자동 동기화**: as §6.2. **백업과 복원**: `지금 백업` (secondary), backup folder path (mono,
  `복사`), list rows (time · kind chip 수동/자동/업그레이드 · size · `새 프로젝트로 복원…`),
  note on what a backup leaves out; newer-format warning as a `warn` callout.
- **화면**: theme (시스템/밝게/어둡게), mode (자동/데스크톱/앱), **밀도** (보통/촘촘하게), as
  segments.
- Danger zone last: `프로젝트 삭제` in a card with a `crit` edge, confirm by typing the name.

---

## 7. States, by screen

| Thing | Loading | Empty | Error | Other |
|---|---|---|---|---|
| App start | wordmark + 3 skeleton lines in main; sidebar skeleton rows | welcome | `solo` page with reason | signed out: `solo` card |
| Explorer | 6 skeleton rows | "아직 대화가 없습니다" + `새 대화` | banner callout + `다시` | search: results with marked matches; "결과 없음" |
| Thread | skeleton of heading + 3 lines | §5.10 | callout in place | found-in-search turn: 2 px `--accent` outline for 2 s |
| 자료 list | skeleton rows 56 | guide (3 steps) + `자료 추가` | callout | sync running / failed per row |
| 파일 viewer | skeleton lines | "파일을 고르세요" | callout ("읽을 수 없는 형식입니다") | too large: first n lines + pager |
| 비교 | spinner in the button + skeleton result | "두 쪽을 고르고 비교하세요" | callout | "차이가 없습니다" (`good`) |
| 위키 | list skeleton | build prompt | callout | building, draft, confirmed, rejected |
| 평가 | skeleton | "문항을 추가하세요" | callout | running, waiting for a human verdict |
| 설정 | skeleton card | — | field errors + callout | unsaved bar, test running |
| Banner (`#banner`) | — | — | connection lost: `crit` strip "서버와 연결이 끊겼습니다. 다시 연결하는 중…" | newer project format: `warn` |

Offline or server gone: the composer and every primary action are `aria-disabled` with the
reason; nothing silently fails.

---

## 8. App layout (390; applies to < 1024, with the 600–1023 differences of §3.1)

```
┌───────────────────────────────┐
│ ☰  3분기 지역별 매출   ▣5⚠  ⋯ │ 52  drawer · title (15/700) + project line (12) · tabs count · more
├───────────────────────────────┤
│ 질문 heading 20/30            │ gutter 16; turns 40 apart
│ meta (wraps)                  │
│ prose 16/28 · table scrolls   │ tables: horizontal scroll with edge fade, "열 2개 숨김 · 모두 보기"
│ chart 358×250 · 근거 rows     │ evidence rows stack: number + kind / name / quote / meta
├───────────────────────────────┤
│ [chips…]                      │ composer: textarea 16 px, min 44
│ 데이터에 대해 물어보세요      │
│ [📎][▤][◇ 모델][◔]       [↑] │ controls 44; labels collapse to icons except the model name
├───────────────────────────────┤
│ 질문  자료  위키  기준  설정  │ 56 + safe area; icon 22 + label 11/700; current = --accent + 700 + 2 px top bar
└───────────────────────────────┘
```

- Every target ≥ 44×44 with ≥ 8 px between adjacent targets; hover-only affordances are always
  visible (row `⋯`, tab close, question actions).
- **Sheets**: tab list (`열린 대화`: rows 48 with state glyph, title, word/time, `중지` or `×`;
  `새 대화` full width at the bottom), every menu, the scope picker, the **model picker**
  (search field on top, option rows 48, current ticked, sheet height up to 70 dvh), the
  **effort picker** (five rows of 56 with their second line), dialogs. One sheet at a time; a
  picker opened from a sheet replaces its content with a back row.
- Stop: the send slot becomes a 44 px `중지` (icon + label); the `진행` block and the tab sheet
  rows carry `중지`; `모두 중지` is the last row of the tab sheet when ≥ 2 run.
- Source panel: full screen with a back row; 600–1023: a 480 px sheet from the right.
- Drawer: project select 44, explorer rows 44, foot with AI and sync rows.
- SQL is reached from 자료 `⋯` on a phone (five tabs fit; six do not): **[decision §13.4 Q5]**;
  until decided the bar keeps today's items.
- The on-screen keyboard: the composer stays above it (`dvh`), the tab bar hides while a text
  field has focus.

---

## 9. Themes, forced colours, print

### 9.1 Light and dark

Both are first-class; every token has both values (§2). Dark is not an inversion: the sidebar is
the darkest surface, floating surfaces are the lightest and keep a 1 px edge, soft fills are
deep tints with light text, primary fill is a darker teal with white text (5.1:1). Images,
previews and slides keep their own colours; an `iframe` preview is white with a 1 px `--line`
frame in dark. `color-scheme` is set so native controls and scrollbars follow. Scrollbars:
`scrollbar-width: thin; scrollbar-color: var(--line-btn) transparent` (Windows shows them
always: lists reserve the gutter with `scrollbar-gutter: stable` so content does not jump).

### 9.2 Forced colours (Windows High Contrast) and `prefers-contrast: more`

`@media (forced-colors: active)`: backgrounds collapse, so every state drawn by fill gets a
shape: selected row/tab/segment = 2 px `Highlight` outline or edge + `aria-selected`; chips,
callouts, cards, composer, citation markers = 1 px `CanvasText`/`ButtonText` edge; diff added/
removed = the sign column plus a 3 px left edge (solid for added, dotted for removed); cited
lines = 3 px left edge; progress, meters, evaluation bars, state dots, chart series =
`forced-color-adjust: none` with system colours where possible, patterns kept; focus =
2 px `Highlight`; disabled = `GrayText`. Icons use `currentColor` (already). No information may
live in `box-shadow`. `prefers-contrast: more`: `--line` → `--line-btn`, `--line-btn` →
`--line-strong`, `--ink3` → `--ink2`.

### 9.3 Print of an answer

`@media print` (in `app.css`): hide sidebar, tabs, heading actions, composer, source panel,
toasts, menus; `main` and `.thread` become `overflow: visible; height: auto`; light tokens are
forced (`color-scheme: light` + the light values on `:root`), page background white, text
black; column 100 % with `@page { margin: 18mm 16mm }`; `--f-chat` 11pt/1.7. Each turn starts
with its question heading; `break-inside: avoid` on figures, callouts, table rows, evidence
rows; table `max-height: none`, head repeats (`thead {display: table-header-group}`), wide
tables shrink to fit (`font-size: 9pt`, wrap allowed); code and diff wrap
(`white-space: pre-wrap`), diff signs and line numbers print; folded evidence and `details`
print open; citation markers print as `[2]`; link cards print the URL as text; charts print
with series markers (shapes carry the series when colour is lost); video prints its name. Foot
of the last page: project · conversation title · printed time · "askdb". `이 답 인쇄` prints one
turn: `ask.js` marks the turn (`data-print`), calls `print()`, removes the mark; without it the
whole conversation prints.

---

## 10. Accessibility rules

1. **Contrast**: §2.5 is the contract; a new colour pair is measured before it ships. Text over
   an image or a chart area is not allowed.
2. **Never colour only**: state = glyph + word (§2.4, chips), diff = sign, chart = marker +
   label, evaluation = pattern + word, required field = "(필수)" text, links underlined in prose.
3. **Targets**: ≥ 44×44 in app mode and on any `pointer: coarse` device; desktop ≥ 28×28 with
   the row as the real target (WCAG 2.5.8: 24 minimum is met everywhere). Inline citation
   markers extend their hit area by `::after`.
4. **Keyboard**: everything reachable; visible focus always; no trap except modal dialogs;
   `Esc` closes the topmost floating thing first (tooltip → menu/popover → source panel over
   text → dialog), and only then stops an answer (§5.9).
5. **Focus order** (desktop): skip link → sidebar (project, nav, explorer actions, tree, foot)
   → tab strip → heading → thread (turn by turn: heading, blocks, markers, footer) → composer
   (textarea, attach, scope, model, effort, send) → source panel when open. Opening a dialog,
   sheet, popover or the panel moves focus in; closing returns it to the opener. After sending,
   focus stays in the textarea; a finished answer does not steal focus.
6. **Roles**

| Part | Pattern |
|---|---|
| Sidebar nav | `nav[aria-label=화면]`, links with `aria-current=page` |
| Explorer, file tree, category tree | `role=tree` / `treeitem` with `aria-level`, `aria-expanded`, `aria-selected`; ↑↓ move, →/← open/close/parent, Home/End, typeahead, F2 rename, Delete asks |
| Tab strip | `tablist` / `tab` (`aria-selected`, roving tabindex) / `tabpanel` = the thread, labelled by the tab |
| Menu | `menu` / `menuitem` / `menuitemradio` / `menuitemcheckbox`, opener `aria-haspopup=menu` + `aria-expanded` |
| Model picker | opener `aria-haspopup=listbox`; `listbox`/`option`; with search: `combobox` + `aria-controls` + `aria-activedescendant` |
| Dialog, sheet, drawer | `<dialog>` modal, `aria-labelledby`; focus trapped; scrim |
| Source panel | `complementary` + label; splitter `separator` with `aria-valuenow/min/max` |
| Segments | radios in a `radiogroup` or links with `aria-current` |
| Switch | `role=switch`, `aria-checked` |
| Toasts, progress, stop | `role=status` polite region; elapsed time is **not** announced every second: start, each step, over-time, done, stopped, failed are |
| Tables | real `table`, `th scope`, caption; scroll region focusable and labelled |
| Charts | `role=img` + label; data available as a table |
| Diff | panes are labelled regions; each line's sign is text, with `.sr` "추가"/"삭제" on changed lines |

7. **Text**: `lang=ko`; UI in plain Korean sentences ending the same way (합니다체); errors say
   what happened and the next step; no jargon in primary text (technical detail folds). Zoom to
   200 % and text spacing overrides must not clip (no fixed heights on text containers except
   single-line rows with ellipsis + tooltip).
8. **Motion and time**: §2.8; nothing flashes; automatic stops are announced beforehand; no
   time limit on reading.
9. **Drag and drop always has a menu alternative** (이동…, 분류 이동, 파일 선택, tab reorder
   with `Alt+←/→`).

---

## 11. Performance rules

1. **No layout shift.** Reserve space: skeletons use final line heights; images and videos get
   `aspect-ratio` from their metadata or a 16:9 box; charts have a fixed aspect box before
   drawing; hover controls keep their room at `opacity:0`; state changes of a row or tab keep
   width (the time/word slot has a `min-width` of 4ch); scrollbar gutters are stable; the
   composer's control row is always present (the effort chip disables rather than disappears).
2. **Streaming**: append only; never re-render finished blocks; keep the scroll position
   unless the user is within 80 px of the bottom (then follow); a `새 답 ↓` pill appears when
   content arrives off-screen.
3. **Long conversations**: every `.entry` gets `content-visibility: auto;
   contain-intrinsic-size: auto 600px` (browser skips off-screen layout and paint; find-in-page
   and anchors still work). If a conversation passes 200 turns or 5 000 table rows in the DOM,
   older turns collapse to their question headings with `펼치기` (no JS virtualiser in 0.9).
   Result tables render 50 rows then `더 보기` in steps; lists over 500 rows (files, explorer
   search) render in chunks on scroll.
4. **Style cost**: animate only `opacity`, `translate`, `rotate` (and the one sidebar grid
   transition); no `filter`, no `backdrop-filter`, no `box-shadow` animation; `:has()` only on
   small subtrees (as today); container queries only on `main`, `.thread`, `.composer`,
   diff/deck; one `ResizeObserver` per chart.
5. **Load**: no new request types; style sheets stay plain files loaded in `index.html`
   (≤ 14 files, each cached); no font file; icons stay one inline sprite. Budget: CSS total
   ≤ 90 KB unminified, first paint of the shell before any API reply (skeleton).
6. **Theme and mode** are applied before first paint (attribute set by the first script; the
   `prefers-color-scheme` block covers the gap) so there is no flash.

---

## 12. Provisions for 0.8 screens (designed in `design-v08.md`, not built)

They use the parts above; these are the additional specs so they fit without new tokens.

**12.1 Connector sources.** Kinds in the add list as plain words (`이슈 트래커 (Jira)`, `위키
(Confluence)`, `GitHub 이슈·PR`, `메일 파일`), generic `i-plug`/`i-mail` glyphs, no logos.
Stepper dialog (760): ① 주소와 인증 — fields, password-type inputs (`autocomplete=off`), `연결
확인` → result rows (계정, 서버 버전, 메모) with tick/warn glyphs; plain-`http` warning as a
`warn` line at check time. ② 범위 — **scope picker**: search, checkbox list (rows `--row`: key
mono + name + count), "선택 n개 / 최대 20", at least one (the `다음` button says why when
none), kind options below (restricted items switch with its consequence). ③ 확인 — the
**consent block** (§4.4) with the permission-loss text, the scope summary as chips, 분류
select, `추가`. Source row gains state chips `받는 중 3,200 / 약 12,000` (`info` + spinner),
`불완전` (`warn`), `인증 필요` (`warn` + lock), and the aggregate skip line ("열람 제한 12건
제외", 13 `--ink2` with the lock glyph).

**12.2 Signed-in website.** A folded section in the 웹사이트 form; the read-only-account
warning is a `warn` callout inside it; cookie expiry is stated in help text; state chip `인증
필요` when the crawl ends on a sign-in page.

**12.3 Personal mailbox (메일 파일; includes Outlook `.msg`/exports).** Step ③ is a **choice
block**: two radio cards (◉ 이 프로젝트는 이 PC에서 나만 씁니다 (개인 프로젝트) · ○ 다른 사람도
이 프로젝트를 엽니다 → reveals a second required checkbox), above them a secondary action `개인
프로젝트 새로 만들기 (권장)`; the **privacy warning** is a `warn` callout that cannot be
dismissed, with the lock glyph and the two sentences of `v08 §2.4`; a network/cloud-folder
location adds a `warn` line. Afterwards: the `개인` chip (`info` kind + `i-lock`) sits after the
project name in the sidebar, the app heading, the drawer, exports and the backup dialog; the
composer shows the removable chip `개인 메일 포함` only when the scope includes it; the backup
dialog states what is left out with a count and offers the opt-in checkbox; exporting or
printing an answer that cites mail asks first (confirm dialog, default `취소`).

**12.4 Skills (설정 › 이 프로젝트 › 스킬).** List rows 56 (name 15/700, when-line 13 `--ink2`,
chips: `항상`, `도구 없음` `warn`; switch right; `⋯`). Editor: fields (이름, 설명, 언제 쓰나),
body as a mono textarea with a Markdown preview segment, reference files as rows. **시험 box**:
an input for a sample question + result rows "선택됨 ✓ {스킬} — 겹친 낱말: 환불, 수수료" /
"선택 안 됨". Imported skills arrive off with an `info` strip "가져온 스킬입니다. 내용을 확인한
뒤 켜세요".

**12.5 Tool registry (설정 › 도구) and approval cards.** Off state: one line "도구: 꺼짐" and
what turning it on requires (a file edited by hand); no switch in the browser. List: rows with
name, description, **risk chip** — `읽기` (neutral + eye) · `변경` (`warn` + edit glyph) ·
`위험` (`crit` + warn glyph) — provenance, `허용됨`/`초안` chip, `이 도구 시험`.

**Approval card** (in an answer, ≤ 3; `.card` with a 1 px `--line-btn` edge and a 3 px left bar
in the risk colour; it is the only card in an answer, on purpose):

```
┌▌ ⛨ 승인 필요 · AI가 제안                                   [변경] ┐ head: shield, 14/700, risk chip
│ build-app — 사내 빌드 도구로 앱을 빌드합니다                       │ name mono 14/700 + description
│ 실행할 내용                                                        │ caption 12/700
│ ┌ $ buildtool run --target app --branch main                    ┐ │ exact argv or METHOD URL + body,
│ └ 작업 폴더 D:\build · 제한 시간 600초                          ┘ │ code box, never truncated
│ 인자  branch [main        ]   target [app ⌄]                      │ editable, validated again
│ ⚠ 다른 시스템을 바꿉니다.                                          │ consequence line (write/dangerous)
│                                   [미리 실행]  [실행]              │ 위험: type the tool name to enable 실행
└────────────────────────────────────────────────────────────────────┘
```

States: `제안됨` → `실행 중` (spinner, live state/progress/message text, log tail in a code box
that follows, `중지`) → `끝남` (exit code or status, duration, `good`/`crit` chip, `로그 보기`,
`결과를 다음 질문에 붙이기`) · `거절함` (collapsed to one line) · `만료됨`. `실행` is never the
default focus; `Enter` in an argument field does not run. A `read` tool's finished call is one
quiet line in the answer ("도구 build-status 실행됨 · 0.8초", details → request and result).
Nothing on the card comes from the model except "AI가 제안"; a card that the registry cannot
resolve is shown as an `info` line, not as a button.

---

## 13. Migration, risks, unverified

### 13.1 Tokens: what replaces what (names kept unless noted)

| Today | 0.9 |
|---|---|
| `--bg #FFFFFF`, `--bg-subtle #F5F6F8`, `--bg-sunken #ECEEF2`, `--bg-raised #FFFFFF` | same names, paper values (§2.1); **new** `--bg-press`, `--bg-code` |
| `--rail`, `--rail-hover`, `--rail-ink`, `--rail-ink-on` | removed → `--bg-subtle`, `--bg-sunken`, `--ink2`, `--ink` |
| `--line`, `--line-strong` | same names, new values; **new** `--line-btn`. Buttons/chips/cards move from `--line-strong` to `--line-btn`; inputs keep `--line-strong` |
| `--accent*` (cobalt) | same names, teal; **new** `--accent-edge`, `--on-accent` (replaces 4 literal `#fff`), `--focus` (replaces `--accent` in every `outline`) |
| `--good/--warn/--crit` + `-soft`, `--crit-fill` | same names, new values; **new** `--info`, `--info-soft` |
| `--t-k … --t-v` | same names, new values; `.t-c` loses `font-style:italic` |
| `--s1 … --s8`, `--grid`, `--axis` | same names, new values |
| `--diff-add`, `--diff-del` | unchanged text (pinned by test); **new** `--diff-add-word`, `--diff-del-word`, `--diff-hunk` replace `color-mix(...)` and literal fills in `diff.css` |
| `--e-1…3` | same names, warm shadows |
| `--f-*` | same names, new sizes (§2.6); `--f-code` 12.5/19 → 13/20 and **`--lh-code`**; literal `19px` in `diff.css`, `app.css` (`.lb-code`) → `var(--lh-code)`; literal font sizes in `chat.css`, `cite.css` → `--f-*` |
| `--sp-1…8`, `--r-1…4` | same names; `--sp-9/10` added; radius 4/6/8/12 → 6/8/12/16 |
| literal heights (28, 32, 36, 44) | → `--ctl`, `--ctl-sm`, `--ctl-lg`, `--row`, `--nav`, `--cell`, `--tab`, `--head`; app-mode overrides set the tokens once instead of ~60 per-rule overrides |
| `--panel-w` | kept (written by `app.js`/`ui.js`); `--side-w` derives from it; defaults 264 / 232 in `app.js` `defaultWidth` |
| transitions `.12s/.18s ease-out` | → `--t-1/2/3`, `--ease` |
| z-index literals | → `--z-*` (same numbers) |

### 13.2 Markup and script changes

Stays: every element id of `index.html`, the `data-mode`/`data-theme`/`data-forced`/
`data-collapsed`/`data-srcpanel`/`data-welcome` attributes, the two-mode logic at 1024, `h()`
DOM building, the sprite, all `data-key` hooks, all Korean strings pinned by tests.

Changes (each small; owner in the work order):

- `index.html`: `#theme` moves from `#tabs` into `#statusbar`; a collapse button in `#rail`;
  new symbols (§2.7); new style sheet links after the split (below). The 설정 link stays in
  `#tabs` (app tab bar needs it).
- `app.js`: project button renders avatar + name + meta; sidebar shown on every desktop view;
  rail state (`data-collapsed` on every view, auto rail by view below 1280); `data-view` and
  `data-density` on the root; `defaultWidth`; running menu gains `모두 중지`.
- `ui.js`: shared popover/listbox helper; `viewhead` variants; tooltip style; `details`
  chevrons.
- `ask.js`: question as heading (label → `.sr`), `data-long` fold, meta line, footer order,
  scope chip into the composer row, composer control row (model, effort, stop are built
  separately on `v07`; 0.9 restyles and re-places them), `진행` block fold, print mark.
- `tabs.js`: stop button on a tab, stopped state, list menu.
- `chart.js`: marker shapes, end labels, caption above.
- `cite.js`: row layout of 근거, "이 근거를 쓴 문장" in the panel. `files.js`: panel splitter.
- `sources.js`: two-line rows, page title block, sync line. Others: class changes only.
- **Style sheet split** (pure move, first task): `app.css` keeps tokens, base, components,
  dialog/menu/toast, session page (`solo` must stay: the signed-out page loads only `app.css`
  **[verified test]**), print, forced colours; new `shell.css` (sidebar, main, heading, drawer,
  welcome), `sources.css` (자료, categories, upload — there is no `upload.css` today), `views.css`
  (기준, SQL, 설정). `test_static.py` `PAGES` and `index.html` gain the three names.

### 13.3 Risks

| Risk | Mitigation |
|---|---|
| Windows rendering (Malgun Gothic 12–13 px, mixed Segoe/Malgun weights, ClearType on warm grey) decides whether this looks top-tier; never seen | P1 ends with a company-PC check (work order §6); `--w-med` and `--f-cap` size are single tokens to adjust |
| Paper tint on poor office LCDs may read as "yellowed" | `--bg` chroma is low (ΔE to white ≈ 3); fallback values `#FAFAF8`/`#F3F3F0` prepared as a one-block swap; decide on the company PC |
| Teal accent near the green of success | states always carry glyph + word; accent never used for state |
| Sidebar on every view + explorer always painted | explorer already paints independent of view **[verified `paintChats`]**; rail fallback below 1280 |
| Heading sizes with long or pasted questions | `data-long` rule (§5.2) |
| Bleed (`cqw`, `max-content`) on huge tables | cap 920 and inner scroll; needs Chromium ≥ 105 (app window uses the default browser profile) |
| Token swap changes ~60 app-mode overrides at once | P1 is values only; height tokens land in P2 per file with screenshots before/after |
| Composer row crowded at 600–800 px | defined collapse order (§5.9); test at 768 and with long model names |
| `Esc` stops by accident | only with focus in composer/thread, nothing floating, no IME composition; partial answer kept; Q4 |
| Dark-mode native `select` and scrollbars in Edge | `color-scheme` set; listed in QA |
| Print through `window.print()` in the app window | uses the browser's dialog; verify in the Edge app window |
| 0.8 cards built later drift from this spec | §12 is normative for 0.8's UI tasks |

### 13.4 Needs the owner's decision

- **Q1** Hanji+ as specified (B base with H2–H13) — or plain B / A.
- **Q2** Default density: 보통 (this spec) or 촘촘하게 as the default for desktop.
- **Q3** Bundle a Korean font file (e.g. an open-licence Pretendard subset, ≈ 1–2 MB, served
  locally)? It would make Windows match the mockups exactly, but needs `font-src 'self'` in the
  CSP, a `url(` exception in `test_static.py` and a licence file. Default: **no** (system fonts).
- **Q4** `Esc` stops immediately (this spec) or needs a second press within 2 s.
- **Q5** Phone tab bar: five items with SQL moved under 자료 `⋯`, or keep six.
- **Q6** Scope chip moves from the heading into the composer (this spec) or stays.

### 13.5 Unverified (must be checked; none blocks P1)

Windows and Linux font rendering and weights; Edge app window (title bar height, `dvh`, print);
125 %/150 %/200 % display scaling (hairlines, 18 px markers, icon strokes); High Contrast
themes; native `select` in dark; 1024 and 768 layouts (no mockup exists); every screen of §6
other than 질문/자료/비교 (no mockup: wiki, 평가, 설정, welcome are specified from tokens and
parts only); colour-vision simulation of the series; screen-reader pass (NVDA + Edge); the
model/effort/stop controls against the functional build's real markup; performance of
`content-visibility` with very long answers.
