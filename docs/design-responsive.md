# Responsive layout: controls stay inside their box

Branch `resp-layout`. Scope: the composer control row first, then one shared pattern and a regression
harness for every other screen. Korean UI words are written as they appear on screen.

Marks used below: **[read]** = confirmed by reading the code on this branch; **[estimate]** = computed
from token sizes, not measured in a browser; **[verify]** = the implementer must confirm with the harness
of §7 before changing anything.

## 0. Status after implementation (lead's note)

- Done as specified: `.arow` (§3) with the in-box 더보기 panel, the lines under the box, touch targets, the
  harness (§7.1) and the lint (§7.2). Stage E is at C ≤ 339 (app mode ≤ 399) instead of 319, so a 320 px phone
  gets the one-line closed row.
- Changed after the first harness run: the open row does not scroll itself; the composer becomes the one
  scroller while it is open or the window is short (≤ 600 px high), with `grid-auto-rows:max-content` (an
  auto grid row otherwise shrank below the wrapped row) and the thread kept at 80 px. A tall notice above the
  box scrolls within a quarter of the height.
- Not built: `fit.place` (§4) and `fit.clips` (§5). The harness opened the menus, the model picker, the scope
  dialog and the head menu at 320×600, 390×420 and 1024×420 and found none outside the window; the one silent
  clip it found (`.menu-sub`) is fixed in CSS. They stay a fallback if a later case fails.
- Found by the audit and fixed in `fit.css`: the sidebar on short desktop windows, `.menu-sub`, the 근거 row
  margin. Record: [layout-audit.md](layout-audit.md).

## 1. Problem and root cause

Owner's report: the buttons added under the chat box in 0.8.9 spill out of the box when the window gets
smaller. They must stay inside the box and stack downward; the same care is wanted everywhere else.

Root cause **[read]**:

- `askdb/static/chat.css:342` — `.composer-bar>.mp-row{display:flex;align-items:center;gap:var(--sp-1);…}`
  has no `flex-wrap`, and `chat.css:344` makes every chip `flex:none`. The row cannot shrink or wrap, so
  its children overflow to the right.
- The box is not an element. It is `.composer::before` painted over grid rows 5–9 (`chat.css:310`,
  `grid-row:5 / 10`: chips, tray, shots, `.composer-box`, `.mp-row`). Nothing clips the row, so the
  overflow is drawn outside the painted box.
- The row grew from 4 controls (design-ui-v09 §5.9: attach, 범위, 모델, 추론, 보내기) to up to 13:
  `ask.js:209` prepends 파일 첨부, 사진 붙이기, 외부 도구·스킬, 자료 질문/일반 대화, 범위, @자료, 답, 시각화;
  `ask.js:210` inserts 딥리서치; `models.js:58` owns 모델 and 추론; `ask.js:219` appends the spacer
  `.mp-fill`, 이 질문만 다른 연결로 and 보내기/중지.
- The existing container rules only drop labels (`chat.css:386-396`, `519-522`, `580-583`). With
  labels the row needs about 1000 px **[estimate]**; icon-only it needs about 430 px in desktop mode and
  about 640 px in app mode (`--ctl-sm` is 44 there, `app.css:28`) **[estimate]**. So there is a wide
  band of widths where it cannot fit on one line whatever the labels do.
- `@container composer` measures `.composer`, which is the whole 질문 view (`chat.css:292`), not the box.
  Box width B = min(`--read`, C − 2·gutter); the default `--read` is 9999px (`layout.css`, preset `fit`),
  gutter is `clamp(12px,2vw,40px)`. All breakpoints below are container widths C.
- Secondary findings: `research.css:7` sizes `.rs-toggle` with a viewport `@media`, not the container;
  `.cn-text` and `.cu-text` (the two lines under the box) are `nowrap` + ellipsis with no tooltip, so
  the status/ETA line loses its end silently.

## 2. Decisions

1. **Wrapping is the guarantee, breakpoints only choose density.** The row gets `flex-wrap:wrap`. Whatever
   the label lengths (model names, 범위 values), a control that does not fit goes to the next line inside
   the box. Breakpoints then reduce labels and fold low-priority controls so the box does not get tall.
2. **`더보기` is an in-box panel, not a floating popover, and it is pure CSS plus a 30-line toggle.**
   No ResizeObserver, no moving of nodes. Reasons:
   - Each chip opens its own `#menu` or `.pop`, and those are singletons: `openMenu` starts with
     `closeMenu(); closePopover(false)` (`ui.js:721-723`). A chip hosted inside a ui popover would close
     its host when pressed and its menu would lose the anchor.
   - `models.js` positions its picker from the chip's rectangle (`models.js:308-321`) and repaints the
     chips in place; `ask.js` keeps references and toggles `.hidden` on them (`ask.js:2401-2408`).
     Moving nodes into another container fights all of that and the dock-panels refactor.
   - In app mode menus and popovers are bottom sheets (`app.css:393`); a sheet opened from a sheet is
     not acceptable on a phone.
   - Which controls fold is decided by container width alone, so nothing is measured while typing and
     there is no layout shift or observer loop.
   - The owner asked for "a stack or a panel inside the chat box"; this is that.
3. **One new stylesheet `askdb/static/fit.css` and one new module `askdb/static/fit.js`** hold the
   pattern, the utilities and the placement helper. Existing files get one-line hooks only.
4. **Unnamed container queries** (`@container (max-width:…)`) in `fit.css`: they resolve to the nearest
   size container, which is `.composer` for the control row and each screen's own container elsewhere.

## 3. The action row pattern (`.arow`)

### 3.1 Markup contract

```
<div class="mp-row arow" [data-open]>            row; position:relative already (models.css:6)
  <button data-pri="1">…</button>                primary: never folds
  <button data-pri="2">…</button>                secondary: folds only in stage E
  <button data-pri="3">…</button>                tertiary: folds from stage D
  <span class="mp-fill" aria-hidden="true">      the spacer (alias .arow-fill); no data-pri
  <button class="arow-more" aria-expanded="false" data-pri="1">   더보기 / 접기
  <button data-pri="1">보내기</button>            the last primary stays last in the DOM
</div>
```

- DOM order is the focus order and the visual order. `order` is never used.
- Every item keeps an accessible name when its words are hidden: `aria-label` and `data-tip`. All
  composer chips already set both (`ask.js:577-578`, `601-602`, `693-694`, `821-822`, `864-865`;
  `research.js:48`; `models.js:43`) **[read]**.
- An item in a non-default state never folds: `.narrowed`, `.plain`, `.gone`, `[aria-pressed=true]`,
  `[aria-expanded=true]`. It stays visible as an icon chip in its accent colour, so no badge is needed
  on `더보기`.

Composer priorities:

| pri | controls |
|---|---|
| 1 | 파일 첨부, 사진 붙이기, 더보기, 보내기/중지 |
| 2 | 자료 질문/일반 대화 (`.kind-pick`), 범위 (`.scope-pick`), @자료 (`.pick-src`), 모델 (`.mp-model`, both the button and `.mp-plain`) |
| 3 | 외부 도구·스킬 (`.ext-pick`), 딥리서치 (`.rs-toggle`), 답 (`.mode-pick`), 시각화 (`.vis-pick`), 추론 (`.mp-effort`), 이 질문만 다른 연결로 |

### 3.2 Stages

C = width of the nearest size container (for the composer: the 질문 view).

| stage | condition | behaviour |
|---|---|---|
| A | C ≥ 560 | Full labels. One row when it fits, else the row wraps to more lines inside the box. `row-gap` = `column-gap` = `--sp-1`. 보내기 is the last item of the last line, pushed right by the spacer. |
| B | 440–559 | Existing rule: the word before the value goes (`.cb-lbl`, `.mp-lbl`), 보내기 is an icon. Wraps. |
| C | 360–439 | Existing rule: icon-only chips (모델 keeps its name, max 112 px). Tooltip and `aria-label` carry the words. Wraps (2 lines at most in desktop mode **[estimate]**). |
| D | C ≤ 359, **or** app mode and C ≤ 479, **or** viewport height ≤ 480 and C ≤ 719 | Tertiary items fold. Closed row: primary + secondary + `더보기` + 보내기. |
| E | C ≤ 319 | Secondary items fold too. Closed row: 파일 첨부, 사진 붙이기, spacer, `더보기`, 보내기 on one line. |

`더보기` open (stages D and E only): every `data-pri` 2 and 3 item becomes a full-width line with its
label and value shown again, in DOM order, between the attach line and the last line:

```
┌──────────────────────────────┐
│ 질문…                         │
│ [📎] [🖼]                      │
│ [◇ 자료 질문            ⌄]    │   full width, left aligned, min-height var(--ctl)
│ [▤ 범위: 전체           ⌄]    │
│ [▣ 딥리서치]                  │
│ [◔ 답: 보통             ⌄]    │
│ …                            │
│              [접기] [  ↑  ]   │
└──────────────────────────────┘
```

The open row is capped at `min(60dvh, 420px)` and scrolls inside itself (`overflow-y:auto`,
`overscroll-behavior:contain`). Icon-only buttons show their `data-tip` as text in the open panel
(`::after{content:attr(data-tip)}`), so no line is a bare icon.

### 3.3 Rules that always hold

- Nothing in the row is drawn outside the box; the page never scrolls horizontally.
- Text that is cut has a tooltip (`data-tip`) or a `title`; otherwise it wraps.
- Under `(pointer:coarse)` every button of the row is at least 40×40 px (app mode is already 44).
- Typing never changes the row: the stage depends on container width and viewport height only. The
  textarea keeps `min-height:28px` and `max-height:calc(8 * 28px)` with its own scroll (`chat.css:338`,
  `.composer textarea`); on short viewports the cap becomes `min(calc(8 * 28px), max(56px, 30dvh))`.
- The lines under the box wrap from stage B down: `.cn-text` and `.cu-text` get `white-space:normal;
  overflow-wrap:anywhere`. `.composer-hint` already wraps.
- `더보기` is a real `<button>`: Tab reaches it, Enter/Space toggle it, `aria-expanded` says its state.
  On open, focus moves to the first revealed item. `Esc` inside the open row closes it and returns
  focus to `더보기`; the handler calls `stopPropagation()` because `ask.js:226` listens for `Esc` on
  `document` to stop an answer. The panel does **not** close on focus-out (a chip's menu takes the
  focus). It closes on the button, on `Esc`, and on a press of the last primary item (보내기).

### 3.4 CSS (goes in `fit.css`; sketch, tokens from `app.css`)

```css
.arow{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sp-1);min-width:0}
.arow>*{min-width:0;max-width:100%}
.arow>:is(.arow-fill,.mp-fill){flex:1 1 0}
.arow>.arow-more{display:none}
@media (pointer:coarse){.arow>:is(button,.btn){min-width:var(--fit-touch);min-height:var(--fit-touch)}}

/* FOLD block: written three times with identical bodies, once per condition of stage D:
   @container (max-width:359px){…}
   @container (max-width:479px){ every selector prefixed with :root[data-mode=app] }
   @media (max-height:480px){@container (max-width:719px){…}}                                  */
  .arow:not([data-open])>[data-pri="3"]:not(.narrowed,.plain,.gone,[aria-pressed=true],[aria-expanded=true]){display:none}
  .arow:has(>[data-pri="3"]:not([hidden]))>.arow-more{display:inline-flex}
  .arow[data-open]{max-height:min(60vh,420px);max-height:min(60dvh,420px);overflow-y:auto;overscroll-behavior:contain}
  .arow[data-open]>:is([data-pri="2"],[data-pri="3"]):not(.arow-more){flex:1 1 100%;max-width:none;width:auto;min-height:var(--ctl);justify-content:flex-start;padding-inline:var(--sp-3)}
  .arow[data-open]>[data-pri] :is(.cb-lbl,.cb-val,.mp-lbl,.mp-val){display:inline}
  .arow[data-open]>[data-pri]>.chev{display:block;margin-left:auto}
  .arow[data-open]>.iconbtn:is([data-pri="2"],[data-pri="3"])[data-tip]::after{content:attr(data-tip)}

/* Stage E adds, inside @container (max-width:319px): */
  .arow:not([data-open])>[data-pri="2"]:not(.narrowed,.plain,.gone,[aria-pressed=true],[aria-expanded=true]){display:none}
  .arow:has(>[data-pri="2"]:not([hidden]))>.arow-more{display:inline-flex}
```

Notes for the implementer:

- `.arow` sets `flex-wrap`, which `chat.css:342` does not set, so **no edit to `chat.css` is needed**
  for the core fix. The open-panel selectors (specificity ≥ 0,3,0) beat the label-hiding rules of
  `chat.css:386-396`; `fit.css` is also linked after `chat.css`, `research.css` and `models.css`.
- `.ext-pick>.ext-count` is absolutely placed (`views.css:286`); in the open panel make it
  `position:static;margin-left:auto`.
- `:has()` is already relied on (`chat.css:311`); Chrome and WebView2 have it. Without `:has()` the
  `더보기` button would stay hidden while items fold, so add
  `@supports not selector(:has(*))` → show `.arow-more` whenever a FOLD block applies.
- Accepted edge case: when the chips fill a line exactly, 보내기 sits alone on the last line. It is
  still inside the box. Do not fix it with absolute positioning (the 보내기/중지 width changes).

### 3.5 JS hook (`fit.js`, no imports, so `ui.js` may import it without a cycle)

```js
// Marks the children of `row` and wires the 더보기 button. Returns { close }.
export function actionRow(row, { primary = "", secondary = "", more, closeOn } = {})
```

- Adds class `arow`. For each element child without `aria-hidden`: `data-pri` = 1 if it matches
  `primary`, 2 if `secondary`, else 3. Inserts `more` (class `arow-more`, `data-pri="1"`) before
  `closeOn`.
- `more` click: toggle `data-open` on the row, `aria-expanded`, swap the visible word 더보기/접기 and
  the `aria-label` (`옵션 더보기` / `옵션 접기`); on open focus the first visible `[data-pri="2"],[data-pri="3"]`.
- `keydown` on the row: `Escape` while open → close, focus `more`, `stopPropagation()`.
- `closeOn` click → close.

`ask.js` change, directly after line 219 (`models.row.append(…, onceButton, send)`), plus the import:

```js
moreButton = h("button", { type: "button", class: "btn quiet small cbtn", "data-key": "composer-more",
  "aria-expanded": "false", "aria-label": "옵션 더보기", "data-tip": "옵션 더보기" }, icon("more"), h("span", { class: "cb-lbl" }, "더보기"));
fit.actionRow(models.row, { primary: "[data-key=attach],[data-key=photo],[data-key=send]",
  secondary: ".kind-pick,.scope-pick,.pick-src,.mp-model", more: moreButton, closeOn: send });
```

That is the whole composer change in JS. `models.js` and `research.js` are not edited for the row.
`ask.js` hides chips with `.hidden` (`ask.js:2401-2408`); `[hidden]` keeps winning because the fold
rules only ever add `display:none`, and the open-panel rules must end with `:not([hidden])` where they
set `display` (the `.arow-more` and `::after` rules above do not set `display` on chips).

## 4. Popover and menu placement

Rule: a floating surface never leaves the viewport. It flips above/below its anchor, shifts
horizontally, and when neither side has room it shrinks (`max-height`, inner scroll) and, as a last
step, overlaps the anchor rather than the window edge.

What exists **[read]**:

| surface | code | flips | shifts x | clamps height |
|---|---|---|---|---|
| `#menu` | `place()` `ui.js:812-822`; CSS `app.css:369` | yes | yes | CSS `max-height:calc(100vh - 16px)`, top clamped to ≥ 8 |
| `.pop` | `placePop()` `ui.js:1018-1035`; re-placed on update `ui.js:1012` | yes | yes | `Math.max(160, Math.min(440, space))` |
| model/추론 picker | `place()` `models.js:308-321` (a copy of `placePop`, prefers above) | yes | yes | same floor of 160 |
| `#tip` | `tooltips()` `ui.js:1054-1068` | yes | yes | none; `y` only clamped at the top |
| app mode | `.sheet` `app.css:393` | — | — | `max-height:70dvh` |

Gap: the 160 px floor in `placePop` and `models.js place()` is not limited by the room there is. With a
viewport 420 px high and an anchor near the middle, both sides have less than 160 px and the popover
runs past the edge by the difference **[read; not reproduced in a browser — the harness case
"every popover at 320×420" must show it first]**.

Fix: one helper in `fit.js`, called by both copies (each body becomes one line).

```js
// Fixed-position `box` next to `anchor`, always inside the viewport.
export function place(box, anchor, { prefer = "auto", gap = 6, edge = 8, min = 160, max = 440 } = {})
```

1. `vw = documentElement.clientWidth`; `vh = visualViewport?.height ?? innerHeight`.
2. `above = rect.top − gap − edge`, `below = vh − rect.bottom − gap − edge`.
3. Side: `prefer` unless it has less than `Math.min(boxHeight, min)` and the other side has more.
4. `height = Math.min(max, Math.max(space, Math.min(min, vh − 2*edge)))`; set `max-height`.
5. `top` = beside the anchor, then clamped to `[edge, vh − edge − Math.min(boxHeight, height)]`.
   Use `top` only (drop the `bottom:` branch) so the clamp is one expression.
6. `left = rect.left`; if it passes the right edge use `rect.right − width`; clamp to
   `[edge, vw − width − edge]`. Width is already capped in CSS (`min(320px, calc(100vw − 16px))`).
7. Same call on `resize` and `visualViewport` `resize` while open **[verify]** whether `ui.js` and
   `models.js` already re-place on resize; add the listener to their existing `AbortController`s if not.

CSS in `fit.css`: `#tip{max-width:min(320px,calc(100vw - 8px));white-space:normal;overflow-wrap:anywhere}`
**[verify]** against the current `#tip` rule before adding.

## 5. Shared utilities (`fit.css`, linked once)

Link: one line in `askdb/static/index.html`, immediately **before** `layout.css` (which documents that
it must stay last). **[verify]** whether `launcher.html`, `table.html`, a bundle list or a static-file
test (`tests/test_static*.py`, `tests/test_bundle.py`) enumerate static files; add `fit.css` and
`fit.js` there too.

| name | rule | use |
|---|---|---|
| `--fit-edge` | `8px` | distance a floating surface keeps from the window |
| `--fit-touch` | `40px` | minimum target under `(pointer:coarse)` |
| `--vh-full` | `100vh`, and `100dvh` under `@supports (height:100dvh)` | full-height math with a fallback |
| `.arow` | §3 | a row of controls with priorities and `더보기` |
| `.fit-row` | `display:flex;flex-wrap:wrap;align-items:center;gap:var(--sp-2);min-width:0` + `>*{min-width:0;max-width:100%}` | any plain button row that may simply wrap (`.row` of `app.css:160` already is one) |
| `.clip-1` | `min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap` | one line; must have `data-tip` or `title` (see `fit.clips()` below) |
| `.clip-2` | 2-line `-webkit-line-clamp` with `overflow-wrap:anywhere` | titles that may take a second line |
| `.fit-scroll-x` | `max-width:100%;overflow-x:auto;overscroll-behavior-x:contain` | a wide table or code block scrolls in its own box (`.tablewrap`, `app.css:245`, already does) |
| dialog | `dialog#dlg{max-width:calc(100vw - 16px)}`; `@media (max-height:480px){dialog#dlg{max-height:calc(var(--vh-full) - 16px)}}`; `#dlg footer{flex-wrap:wrap}` | `app.css:330` uses `86vh`; the footer (`app.css:347`) cannot wrap today |
| floating | `#menu,.pop{max-width:calc(100vw - 2 * var(--fit-edge))}` | belt and braces for §4 |
| toast | `.toast{max-width:100%;min-width:0}` and its text `overflow-wrap:anywhere` | `.toast` (`app.css:439`) is a flex row with no wrap **[verify]** |

`fit.clips()` (in `fit.js`, called once from `app.js` start-up): one capture-phase `pointerover` and
`focusin` listener on `document`. For a target matching `.clip-1,.cb-text,.mp-text,.cn-text,.cu-text`
with `scrollWidth > clientWidth` and no `data-tip`, it sets `data-tip` to the text and marks it
`data-fit-tip`; when no longer clipped it removes what it set. The existing `tooltips()` of `ui.js`
then shows it. No other JS is needed for the utilities.

### Adoption with minimal edits

Other branches edit `chat.css`, `wikiedit.css`, `ui.js`, `ask.js` at the same time. Therefore:

- Per-screen rows adopt `.fit-row` through **one selector list inside `fit.css`**, not by editing each
  stylesheet and not by adding classes in JS:
  `:is(#dlg footer, .dc-foot-actions, .dap-version-acts, …){flex-wrap:wrap;min-width:0}`.
  A row is added to this list only after the harness shows it overflowing.
- An existing file is edited only when an override cannot work (a fixed `height`, `overflow:hidden`
  that cuts a control). Each such edit is one declaration and is listed in the PR description.
- No renames, no reformatting, no moved rules.

## 6. App-wide audit list

State on this branch **[read]** and the expected action. Everything marked **[verify]** is changed only
if the harness fails there.

| screen | what exists | action |
|---|---|---|
| 질문: composer row | §1 | §3 (the reported bug) |
| 질문: lines under the box | `.cn-text`, `.cu-text` nowrap + ellipsis | wrap from stage B; `fit.clips()` |
| 질문: `.pick-bar`, `.composer-plain`, `.wn-foot`, `.composer-chips` | already `flex-wrap:wrap` | none |
| 질문: `.evidence-acts`, `.q-acts`, `.tablefoot-actions` | not read | **[verify]** |
| view head | `.viewhead` fixed `height:var(--head)`, `.actions` `flex:none` (`shell.css:60`, `76`); title shrinks with ellipsis | **[verify]** at 320–480. If actions overflow: fold into the existing `menu` of `ui.viewhead()` (`ui.js:618`); do not let the head wrap (toasts and sticky offsets read `--head`) |
| tab strip | `.tb-list` scrolls horizontally with fades (`tabs.css:8-12`) | none; allowlisted horizontal scroller |
| sidebar, status bar | `#statusbar` is a container (`shell.css:122-123`); drawer below phone width | **[verify]** `.sb-line`, `.sw` at the narrowest rail |
| 위키 toolbar | `.wk-toolbar` `nowrap` + `overflow-x:auto` + fade mask (`wikiedit.css:134`, `153`; `wikiedit.js:1377`) | none here. The `도구 더 보기` menu exists only on `wiki-v10` (commit de71d7b), not on this branch; that branch owns the toolbar. Allowlisted scroller |
| 위키 bars | `.wk-bar` wraps (`wikiedit.css:102`); `.wk-tools` does not (`wikiedit.css:531`) | **[verify]** `.wk-tools` at the 220 px tree width |
| 대시보드 | grid is container-driven (`board.css:14-21`); `.dc-card>header`, `.dc-foot-bar`, `.dc-foot-actions` (`board.css:28`, `80`, `82`), `.dt-adds` (`dashtree.css:14`), `.dap-version-acts` (`dashapp.css:43`) do not wrap | **[verify]**; adopt via the `fit.css` list |
| 설정 | `.set-layout` container rules (`views.css:152-156`), `.pagehead` wraps (`views.css:12-16`); `.item>.acts` no wrap (`views.css:47`) | **[verify]** `.item` rows and `.seg` (`views.css:173` already caps it) |
| dialogs | `min(520px,100% - 32px)`, `max-height:min(86vh,760px)`, body scrolls (`app.css:330`, `344`); footer no wrap (`app.css:347`); app mode is a sheet (`app.css:360`) | §5 dialog rules |
| menus, popovers, tooltips | §4 | §4 |
| toasts | `#toasts` `max-width:calc(100% - 32px)` (`app.css:433`) | §5 toast rule **[verify]** |
| tables | `.tablewrap{overflow:auto}` (`app.css:245`) | none; allowlisted scroller |
| `100vh` | `body` already has the `100dvh` pair (`app.css:444`); `#menu` uses `100vh` only (`app.css:369`) | use `--vh-full` in new rules; leave old ones unless a test fails |

## 7. Regression harness

### 7.1 Browser test — `tests/browser/test_fit_browser.py` (+ `tests/browser/cdp.py`)

Playwright is not installed and nothing may be installed. Drive the PC's Chrome over CDP with the
classes of `askdb/webrender.py`:

- `browser = webrender.find()`; skip the module when it is `None`.
- `run = webrender.Run(browser, flags, webrender._transport())`,
  `channel = webrender._session_channel(run, deadline)` (a `PipeChannel` on macOS/Linux, the socket on
  Windows). Own flag list: `--headless=new --no-first-run --disable-gpu --hide-scrollbars
  --no-proxy-server --window-size=1280,800`. Do **not** use `webrender.Session`, `plan()` or `flags()`:
  they are the crawler's request gate and host rules.
- `cdp.py`: a ~60-line wrapper with `call(method, params, session)` (send, then wait for the reply with
  that id — copy the loop of `Session.call`, `webrender.py:829`) and `evaluate(js)` =
  `Runtime.evaluate` with `returnByValue` and `awaitPromise`.
- Start-up: `Target.createTarget` (about:blank) → `Target.attachToTarget` (`flatten`) → `Page.enable`,
  `Runtime.enable` → `Page.navigate`. Sizes: `Emulation.setDeviceMetricsOverride`
  (`deviceScaleFactor:1`), without reloading between sizes.
- Server fixture: the one of `tests/browser/test_scope_dialog_browser.py:19-52` (own port, throw-away
  project). Copy it into a `conftest.py` fixture with a new name; leave the old test alone.
- Marker `browser` (already deselected by default in `pyproject.toml`). One Chrome, one page, tests run
  serially (the Mac Studio memory rule: no parallel headless browsers); `run.close()` in a finaliser.

Matrix: widths 1600, 1280, 1024, 900, 768, 600, 480, 390, 320 × heights 800, 600, 420. Browser zoom
needs no extra run: zoom z at window width W is the same layout as CSS width W/z (1280 at 150 % = 853,
at 200 % = 640; 1024 at 200 % = 512), and the matrix brackets those; add 853, 640 and 512 at height 600
as explicit cases so the claim is tested. Modes: desktop, and app mode with touch emulation
(`mobile:true`, `Emulation.setTouchEmulationEnabled`) at 480, 390, 320; find how `data-mode=app` is
chosen in `app.js` and use that path.

Screens: 질문 (`#/p/ask`), 위키, 대시보드, 설정, 자료, plus one open dialog (범위), one open `#menu`
(답), one open `.pop` (모델) and a toast. Take the routes from the router in `app.js`.

One probe function is evaluated in the page and returns a list of failures (selector path, rect,
boundary rect). Tolerance 1 px. Definitions:

- **Visible**: not `display:none`, not `visibility:hidden`, non-zero rect, no `[hidden]` ancestor.
- **Interactive**: `button, a[href], input, select, textarea, summary, [role=button], [role=tab],
  [role=switch], [role=menuitem], [role=option]`.
- **Boundary of an element**: the nearest ancestor whose computed `overflow-x` or `overflow-y` is
  `hidden`, `clip`, `auto` or `scroll`, or that matches the declared list `dialog, #menu, .pop, #tip,
  .toast, .dc-card, [data-fit-bound]`; else the viewport.
- **Composer box**: the union of the rects of the visible ones among `.composer-chips, .composer-tray,
  .composer-shots, .composer-box, .mp-row` (exactly what `.composer::before` paints).
- **Allowed horizontal scrollers**: `.tablewrap, .tb-list, .wk-toolbar, pre, .codebox, .fit-scroll-x`
  and their descendants. The list lives in the test with one reason per entry.

Assertions, for every screen × size:

1. No page scroll: `documentElement.scrollWidth <= innerWidth` and the same for `body`.
2. No hidden overflow: every element with `overflow-x` ≠ `visible` has `scrollWidth <= clientWidth + 1`
   unless it is an allowed scroller, or it is a one-line ellipsis (`text-overflow:ellipsis`), in which
   case it must have `title`, `data-tip` or `aria-label` on itself or its closest interactive ancestor
   (after a synthetic `pointerover`, so `fit.clips()` has run).
3. Containment: every visible interactive element lies horizontally inside its boundary and inside
   `[0, innerWidth]`, unless it is inside an allowed scroller. Vertically it lies inside a boundary
   whose overflow is `hidden` or `clip`.
4. Composer: every visible child of `.mp-row` lies inside the composer box on all four sides;
   `.mp-row.scrollWidth <= clientWidth`; `.composer` bottom ≤ `innerHeight`; `.composer-note` and
   `.composer-usage` lie inside the column horizontally.
5. Reachability: every child of `.arow` with `data-pri` and without `[hidden]` is either visible inside
   the box and the viewport, or `.arow-more` is visible; then click `.arow-more` and assert that the
   child is visible inside the box and the viewport, that `aria-expanded` is `true`, that `Escape`
   closes it and `document.activeElement` is `.arow-more`.
6. Stress: remove `hidden` from every child of `.mp-row` and set the model name to 40 characters
   (through `Runtime.evaluate`), then repeat 1, 3, 4, 5. This covers connection states the fixture
   cannot produce.
7. Typing: record the rects of the row's children, put 3000 characters into `#question` and dispatch
   `input`; every `x` and `width` is unchanged, the textarea height ≤ its computed `max-height`,
   assertion 4 still holds.
8. Floating surfaces: with each of the dialog, `#menu`, `.pop` (and the model picker) open, its rect
   lies inside `[0, innerWidth] × [0, innerHeight]`. `#tip` after a focus on a clipped chip likewise.
9. Touch: when `matchMedia("(pointer:coarse)").matches`, every visible button of `.arow` is ≥ 40×40.
10. Short viewport (height 420, default composer state): `.thread.clientHeight >= 80`.

The test is written first and must fail on assertion 4 at 768 px and below before `fit.css` exists
(record the failing sizes in the PR; that is the proof of the bug).

### 7.2 Static lint — `tests/test_static_fit.py` (default pytest run, no browser)

1. `index.html` links `/static/fit.css` exactly once, before `layout.css`.
2. `ask.js` imports `fit.js` and calls `fit.actionRow(models.row`; the string `arow` appears in no JS
   file other than `fit.js` as a class being built.
3. Action rows: over all `askdb/static/*.css`, every rule with `display:flex` whose last compound
   selector matches `(row|bar|acts|actions|tools|foot|footer)$` has `flex-wrap:wrap`, or
   `flex-direction:column`, or an `overflow-x` value, or its selector is in the adoption list of
   `fit.css`, or it is in an `ALLOW` dict in the test with a written reason. `.mp-row` must not be in
   `ALLOW`.
4. The three FOLD blocks of `fit.css` have identical bodies after removing the
   `:root[data-mode=app] ` prefix.
5. No `@media (max-width…)` or `(min-width…)` rule in any stylesheet mentions `.cbtn`, `.arow`,
   `.mp-row`, `.mp-btn` (composer density is container-driven). `research.css:7` is the one known hit:
   either move it into `@container` (one-line edit) or allow it with a reason.
6. In `fit.css` every `100vh` or `Nvh` value has a `dvh` twin in the same rule or uses `--vh-full`.
7. `fit.js` has no `import`, no `innerHTML`, no `setAttribute("style"`; it writes positions through
   CSSOM properties only (CSP).

## 8. Order of work

1. Harness (§7.1) and lint (§7.2); see them fail.
2. `fit.css` tokens + `.arow`, `fit.js actionRow`, the two lines in `ask.js`, the link in `index.html`.
3. Lines under the box, textarea cap, touch targets.
4. `fit.place` and its two call sites (`ui.js placePop`, `models.js place`).
5. Utilities and the adoption list, one harness failure at a time.

## 9. Non-goals and risks

Non-goals:

- No redesign of the composer, no new or removed control, no change of wording other than `더보기`/`접기`.
- No change to the 위키 toolbar (owned by `wiki-v10`), the tab strip, or the dashboard grid logic.
- No refactor of `ask.js`, `models.js` or `ui.js`; no new dependency; Playwright stays optional.
- Print styles and the launcher/table windows are out of scope unless the lint test trips on them.

Risks:

- **dock-panels** turns `ask.js` into factories and may create several composers. The hook is one call
  on a row node and holds no module state, so it can be called per composer; the CSS is class-based.
  If that branch lands first, re-apply the two `ask.js` lines where the row is assembled.
- **Docked panels** make the 질문 view narrower than the window. That is why every rule is a container
  query; the harness should add one case with the source panel open (`#srcpanel`, `files.css:74`) at
  1280 once that layout exists.
- **Unnamed container queries** bind to the nearest size container. A future wrapper with
  `container-type` between `.composer` and `.mp-row` would change the measured width; the lint test
  can pin this by asserting that `.composer-bar` and `.mp-row` declare no `container`.
- **Phone keyboards**: `dvh` does not shrink for the on-screen keyboard on every platform. The open
  panel is also capped at 420 px and scrolls, and `ask.js` already keeps the thread pinned on resize;
  real-device behaviour is **not verified** by the headless harness.
- **Estimates** in §1 and §3.2 (row widths, line counts) are computed, not measured. The stage
  breakpoints may move by ±40 px after the first harness run; wrapping keeps the layout correct either
  way.
- **Taller composer**: at 560–1000 px the row now takes two lines (about +32 px). This is the intended
  "align downward" behaviour; the thread stays pinned to its last line by the existing ResizeObserver
  (`ask.js`, `pin`).
- **Shared files**: `index.html` (+1 line), `ask.js` (+~6 lines), `ui.js` and `models.js` (placement
  body → one call each) are the only existing files that must change. Everything else is new files.
