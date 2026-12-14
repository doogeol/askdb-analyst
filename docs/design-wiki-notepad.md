# Design and work order: Notepad functions and page zoom in the wiki (2026-12-13)

Two owner requirements added to the autosave pass:
1. "Like Notepad (메모장): all editing and view functions and shortcuts."
2. The page is an md file; its read view, preview and editing views zoom with Ctrl + wheel
   (Cmd on a Mac, trackpad pinch) and Ctrl + / - / 0, remembered per browser, scaling the page
   content only, with no inline `style` attributes.

This comes **after** `docs/design-wiki-autosave.md`
in the same implementation pass (it uses that design's `saveNow`, status bar and `⋯` menu).

What I read: `static/wikiedit.js` (`onKey`, `TOOLS`, `createCore`, the mirror), `wikiblocks.js`
(keys, `toLine`), `wiki.js` (`onKeys`, `KEYS_*`, `footOf`, `paintEdit`), `wikitree.js`
(`newNote`, `duplicate`), `app.js` (`tabKey`: Alt+N/W/1-9 are the chat tabs'; Ctrl+B the
sidebar; `UI_KEY` memory), `app.css` (`@media print` is the conversation's; font tokens are in
px), `web.py` (`open_ui`: the app window is Edge/Chrome `--app=`; CSP `style-src 'self'`).
Not verified in a browser: every statement below about what a browser lets a page take is from
knowledge of Chromium/Firefox/Safari, marked **(check)** where the implementer must try it.

---

## 0. Decisions

| # | Decision |
|---|---|
| N1 | One new module `askdb/static/wikifind.js` (find bar, replace, go to line: pure text functions + a small bar). One new module `askdb/static/wikizoom.js`. Wiring in `wiki.js`. `wikiedit.js` gets three small additions (caret report, wrap class, find layer). |
| N2 | Find works in every view on what that view shows. **Replace and go-to-line work on the source**: in 원문 and 나란히 directly; in the block view and 읽기 they switch to 원문 first (said in the bar). |
| N3 | Shortcuts are Notepad's where a web page can have them. Where it cannot (Ctrl+N, Ctrl+W, Ctrl+Shift+N) there is a menu item and another key, and the keys dialog says which. Nothing pretends. |
| N4 | Zoom is the CSS `zoom` property on the page content hosts, driven by one custom property set with `style.setProperty` (CSSOM; allowed by the CSP, unlike a `style` attribute). Text reflows; the app's chrome, the bar, the toolbar and the foot do not scale. |
| N5 | While a wiki page is open, Ctrl + / - / 0 and Ctrl + wheel over the page are the page's. The browser's own zoom stays on its menu and in every other view. This is said in the keys dialog. |
| N6 | No font family or style chooser (Notepad's 글꼴). Size is the zoom. |

---

## 1. Inventory against Windows Notepad

"Has" = in the worktree today. Views: **블록** (block view), **원문** (source), **나란히** (split),
**읽기** (read).

| Notepad | Key (Win) | Today | After | 블록 | 원문 / 나란히 | 읽기 |
|---|---|---|---|---|---|---|
| New | Ctrl+N | `새 노트` button, tree menu | + `Alt+Shift+N`; Ctrl+N taken if the event arrives | same | same | same |
| New window | Ctrl+Shift+N | none | not done (browser's key; a second tab works, autosave design §3) | | | |
| Open | Ctrl+O | tree, `/` search | `Ctrl+O` focuses the search (`/` does the same) | same | same | same |
| Save | Ctrl+S | has | `지금 저장` (autosave design) | yes | yes | n/a |
| Save as | Ctrl+Shift+S | tree menu `복사본 만들기` | + `⋯` → `복사본 만들기`, `Ctrl+Shift+S`: `saveNow`, `POST tree/duplicate`, open the copy | yes | yes | yes |
| Print | Ctrl+P | prints the app screen badly | `@media print` for the page (§5); the key is the browser's own | rendered page | rendered page | rendered page |
| Undo / redo | Ctrl+Z / Ctrl+Y | has (+ Ctrl+Shift+Z) | same | across blocks | yes | n/a |
| Cut / copy / paste / delete | Ctrl+X/C/V, Del | native in the text box | same; block view below | in the open block: native. No block open: Ctrl+C copies the selection of rendered text (native); `Delete` removes the focused block (has) | native | copy only |
| Select all | Ctrl+A | native | block view rule below | open block: the block's text; pressed again, or no block open: the whole rendered page is selected (copy only) | whole text | whole page |
| Find | Ctrl+F | none (browser's find) | find bar (§2) | rendered text; Enter on a hit's block opens it | source text | rendered text |
| Find next / previous | F3 / Shift+F3 | none | same keys; Enter / Shift+Enter in the bar | yes | yes | yes |
| Replace, replace all | Ctrl+H | none | §2.3 | switches to 원문 | yes | switches to 원문 (opens the editor) |
| Go to line | Ctrl+G | none | §3 | the block holding that source line (`blocks.toLine`) | caret to the line (`ed.gotoLine`) | the nearest drawn block |
| Time/date | F5 | none | `F5` in the text box, `Alt+Shift+D` anywhere in an editor, toolbar `⋯` → `날짜와 시간`; inserts `2026-12-13 14:05` | in the open block | yes | n/a |
| Word wrap | Format menu (Alt+Z in editors) | always wraps | `자동 줄 바꿈` toggle, `Alt+Z`, remembered (§4) | n/a (rendered text always wraps) | yes | n/a |
| Font | Format → Font | fixed | not done (N6) | | | |
| Zoom in / out / reset | Ctrl + + / - / 0, Ctrl+wheel | none | §6 | yes | yes (both panes) | yes |
| Status bar | View menu | `1,234자 · 56행` in the editor foot | `줄 12, 열 34 · 1,234자 · 56행 · 100%` (§4) | line/col of the caret in the open block, in document lines | yes | chars · lines · zoom (no caret) |
| Line ending / encoding in the status bar | | none | not shown: files are always UTF-8, and the line ends of the file are kept by `wiki.rewrite` | | | |
| Tabs (Windows 11) | Ctrl+T / Ctrl+W | none | not done (browser's keys) | | | |
| Bing search, right-to-left, Unicode control | | none | not done | | | |

Already beyond Notepad and unchanged: bold/italic/link/list/heading keys, tables, pictures,
block keys, `Ctrl+E` read ⇄ edit, the outline.

Block view and Select all, exactly: in an open block the text box has the keyboard and Ctrl+A
is native. If the selection already is the whole box, or a block (not a box) has the focus,
`wiki.js` selects the stage's contents with `getSelection().selectAllChildren(stage)`: Ctrl+C
then copies the rendered text. Typing or Delete with that selection does nothing (there is no
whole-document box in this view); to replace everything the person uses 원문. The keys dialog
says "블록 보기에서 전체 선택은 복사용입니다."

---

## 2. Find and replace (`wikifind.js`)

### 2.1 The bar

`createFind({host}) → {el, open(mode, seed), close(), isOpen(), refresh(), next(dir)}`; `host`
is given by `wiki.js` per page:
`{view(), source(), stageRoot(), readRoot(), previewRoot(), ed, switchToSource(), toLine(n)}`.

A row under the page's bar (not a dialog, not floating: the text stays readable; on a phone it
is the full width above the text):

```
[ 찾기 ____________ ] 3 / 17  [↑] [↓]  ☐ 대/소문자 구분   [바꾸기 ▾]              [×]
[ 바꾸기 ___________ ] [바꾸기] [모두 바꾸기]                     (only in replace mode)
```

- Opening seeds the field with the selection when it is one line and ≤ 200 characters.
- `Enter` next, `Shift+Enter` previous, `Esc` closes and returns the focus where it was (in a
  source view: the caret on the current hit). Typing searches after 120 ms; an IME composition
  searches only at `compositionend` and its Enter never moves (`e.isComposing || keyCode 229`).
- The count is `n / m`, `없음` (tone warn, `role="status"`), or `1,000+` (the search stops at
  1,000 hits). Past the last hit it wraps and says `처음부터 다시` for 1.5 s in the same status
  node.
- No regular expressions, no whole-word (Notepad's own options are match case and wrap; wrap is
  always on).
- All text typed here is data: it is only ever compared (`indexOf` on a case-folded copy) and
  put into the page through `core.applyDoc`; it is never made into a `RegExp` or into HTML.

### 2.2 Where the hits are, per view

- **원문 / 나란히**: hits are offsets in `ed.value()`. The current hit is selected in the text box
  (`setSelectionRange`, then the editor's `reveal`). Because the keyboard stays in the find
  field and browsers dim or hide the selection of an unfocused text box, the hits are also
  drawn: a `.wk-findlayer` element behind the text (the same font, padding, wrap and scroll
  offset as the existing `.wk-mirror`; text transparent, `<mark>` backgrounds; built with `h()`
  and text nodes; rebuilt on change and on scroll sync through `scrollTop` assignment, no
  style attribute). `wikiedit.js` exposes `findLayer(ranges, current)` for it. In 나란히 the
  preview follows the caret line as it does today.
- **블록 and 읽기 (and the preview on its own)**: hits are in the rendered text. A `TreeWalker`
  over text nodes of the root builds one string with a node/offset map; hits become `Range`s
  shown with the CSS Custom Highlight API (`CSS.highlights.set("wk-find", …)`,
  `"wk-find-now"`; rules `::highlight(wk-find){…}` in `wikiedit.css`). No DOM is changed, so
  the block view's redraws and the CSP are untouched. Without the API (Firefox before 140,
  **(check)**) only the current hit is shown, as the document selection. The current hit is
  scrolled into view (`range.getBoundingClientRect` against the scroller). After a redraw
  (`host.refresh()` is called by `wiki.js` after `paintPage` and the stage's draw) the search
  runs again and keeps the hit nearest to the old one.
  In the block view `Enter` in the field moves; `Ctrl+Enter` (or a click on the hit) opens the
  block that holds it (`blocks` open at its `data-line`). A block that is open as a text box
  is searched as source, in place, and counted with the others.
- What cannot be found in a rendered view: markdown syntax itself (`**`, link addresses). The
  bar's hint when there are no hits in 블록/읽기 and the term is in the source:
  `보이는 글에는 없습니다. 원문에는 {n}곳 있습니다.` · `원문에서 찾기` (switches).

### 2.3 Replace

- `Ctrl+H` (and `바꾸기 ▾`) in 블록/읽기: `host.switchToSource()` (`setView("edit")`; in 읽기 it
  opens the editor as `편집` does, with the draft question if there is one), then the bar in
  replace mode with the same term. One status line: `바꾸기는 원문에서 합니다.`
- `바꾸기`: when the selection is the current hit, `core.applyDoc({at, del: hit, ins: with})`
  (one history record), then next. Otherwise it only moves to the next hit (Notepad's rule).
- `모두 바꾸기`: one `applyDoc` over the span from the first hit to the end of the last one, with
  every hit replaced inside: **one** history record, one `Ctrl+Z`. Toast `{n}곳을 바꿨습니다`
  with `되돌리기` (the form `wikiblocks.js` uses). Not available with 0 hits. askdb's marker
  lines (`<!-- askdb:auto…`) are never matched: hits inside a `MARKER_LINE` are skipped in
  find and in replace, so a replace cannot break the markers. A replace inside the block of a
  built page makes it a person's page, as typing does; the hint says so (autosave design §4.2).
- The result is saved by the autosave timer like any change; over 60,000 characters it is the
  `refused` hold of that design.
- A replace is refused while `ed.uploading()` (the placeholder could be hit).

### 2.4 Keys

Taken in `wiki.js` `onKeys` (capture, document) only while the wiki is visible, a page is open
and no dialog is open:

| Function | Windows / Linux | Mac |
|---|---|---|
| Find | Ctrl+F | Cmd+F |
| Next / previous | F3 / Shift+F3 | Cmd+G / Cmd+Shift+G (F3 too) |
| Replace | Ctrl+H | Cmd+Option+F |
| Go to line | Ctrl+G | Ctrl+G |

`Ctrl+F` pressed while the find field already has the focus is **not** taken: the second press
gives the browser's own find (for the sidebar, or anything the bar does not search).

---

## 3. Go to line

`Ctrl+G` → a one-field popover on the bar: `줄 번호 (1–{lines})`, Enter. Lines are source lines
of the body the editor holds (the same count the foot shows; the front matter is not counted,
as nowhere on screen). 원문/나란히: `ed.gotoLine(n)`. 블록: `edit.blocks.toLine(n)`. 읽기: the
drawn block with the greatest `data-line ≤ n` is scrolled to and focused (the read rendering
must carry `data-line` as the preview does; if it does not **(check `wikiview.js`)**, 읽기 asks
the block view for it by switching: `줄 이동은 편집 보기에서 합니다.`). Out of range → the field
is marked, nothing moves.

---

## 4. Status bar, word wrap, date

**Status bar** (`footOf`/`paintEdit`): `줄 12, 열 34 · 1,234자 · 56행 · 100%`.
- `wikiedit.js` gains `caret() → {line, col}` in document terms (`core.window()?.from` + the
  box's `selectionStart`; `col` counts UTF-16 units + 1, as Notepad) and calls
  `onCaret` on `keyup`, `pointerup`, `focus`, `select` and after every change (it already
  reports the line for the split view).
- No text box with the caret (block view with no block open, 읽기): the `줄, 열` part is left out.
- A selection adds `({n}자 선택)`.
- `100%` is a button: press → 100 % (`data-key="wk-zoom-reset"`, `aria-label="확대 100%로"`).
- 읽기 gets the same foot line without the caret part (today it has only the action buttons).
- The foot is not a live region.

**Word wrap** (`자동 줄 바꿈`, default on): `.wk-ed.nowrap .wk-text, .wk-ed.nowrap .wk-mirror,
.wk-ed.nowrap .wk-findlayer {white-space:pre; overflow-wrap:normal; overflow-x:auto}`.
`ed.setWrap(bool)` toggles the class and re-runs `fit`. Menu: editor `⋯` → `자동 줄 바꿈`
(`menuitemcheckbox`); key `Alt+Z`. Applies to 원문 and the source pane of 나란히. In a block
window the box always wraps (it stands in the reading column). Remembered with the zoom (§6.3).

**Date and time**: `ed.insert(text)` (a `core.apply` at the selection, one record).
`YYYY-MM-DD HH:MM`, local time. `F5` only while the editor's text box has the focus (elsewhere
F5 reloads as ever; Ctrl+R / Cmd+R always reload). Because taking F5 from a browser surprises,
owner question Q1 offers `Alt+Shift+D` only.

---

## 5. Print

`Ctrl+P` is not intercepted. `wiki.css` gets its own print block, active when the wiki view is
the visible one (`:root:has(#view-wiki:not([hidden]))`-style selector on whatever the view's
host is **(check the view host's id)**): the side list, bar, toolbar, foot, info panel, notices
and find bar are `display:none`; `.wk-main`, `.wk-page`, `.wk-scroll` become static blocks with
`overflow:visible` and `zoom:1`; the title prints as the first line.

What is printed is always the rendered page. In 원문 (no rendering on screen) and in the block
view with a block open, a `beforeprint` listener draws the current text once into a
`.wk-printonly` container (`pageText(...)`, the read renderer) and `afterprint` removes it;
`.wk-work` is hidden in print. Printing the raw markdown is not offered (Later).
`⋯` → `인쇄` calls `saveNow` and `window.print()`.

---

## 6. Zoom (`wikizoom.js`)

### 6.1 What scales

`.wk-zoomed{zoom:var(--wk-zoom,1)}` on: the read view's prose container (inside `.wk-scroll`),
the block view's stage, and `.wk-panes` (the source box, its mirror and find layer, the
preview). Not on `.wk-scroll`/`.wk-work` themselves, so scrollbars, the head (title, chips),
the bar, the toolbar, notices, the foot, the side list and the info panel keep their size.
`zoom` reflows: at 200 % the reading column is half as many characters wide, never a
horizontal scroll (a `transform: scale` would not reflow and is not used). Pictures, tables and
code scale with the text, as in a browser's page zoom.

The value: `col.style.setProperty("--wk-zoom", String(z))` on the page column (`col`), the one
place. `test_static` pins that `wikizoom.js` contains `setProperty(` and neither
`setAttribute("style"` nor `.style.zoom`/`cssText`.

Range 50 %–300 %, default 100 %. Keys and the wheel step through
`50 67 80 90 100 110 125 150 175 200 250 300` (the browser's ladder); a pinch is continuous
(1 % grain).

`zoom` is in Chromium and Safari for years and in Firefox from 126. Where
`CSS.supports("zoom", "2")` is false the functions do nothing, the `100%` button is not shown
and the keys are not taken.

### 6.2 Input

- **Wheel**: `col.addEventListener("wheel", …, {passive: false})`. Only with `e.ctrlKey ||
  e.metaKey`: `preventDefault()` (the browser does not zoom the app), then: a mouse wheel
  (`deltaMode !== 0` or `|deltaY| ≥ 50`) → one ladder step per event; a trackpad pinch
  (Chromium, Firefox and Edge send it as a wheel event with `ctrlKey` and small deltas) →
  `z *= exp(-deltaY * 0.01)`. Without the modifier the event is not touched (scrolling stays
  passive in effect: the handler returns first thing).
- **Safari pinch**: `gesturestart`/`gesturechange` (`e.scale`) on `col`, `preventDefault()`,
  `z = z0 * e.scale` **(check; Safari only)**.
- **Keys** (in `onKeys`, wiki visible, page open, no dialog): Ctrl/Cmd + `Equal`, `NumpadAdd`,
  `Minus`, `NumpadSubtract`, `Digit0`, `Numpad0` (by `e.code`; with or without Shift for `+`).
  `preventDefault()`.
- The point under the pointer stays put for a wheel/pinch: before the change take the
  scroller's `scrollTop` and the pointer's offset in it; after, `scrollTop = (scrollTop +
  offset) * (z1 / z0) - offset`. For keys the same with the middle of the scroller.
- A toast-free cue: the foot's `100%` shows the value; on change a `.wk-zoomcue` chip in the
  page's corner shows `125%` for 1 s (`aria-hidden`; the foot button's `aria-label` carries
  the value for assistive technology).

### 6.3 Memory

`localStorage`, through the app's remembered-UI object if `app.js` exports a setter for it
**(check `UI_KEY` helpers)**, else its own key `askdb.wiki.view`:
`{"zoom": 1.25, "wrap": true}`; read once at mount; written 300 ms after the last change;
values outside the range or not numbers → defaults; `storage` events from another tab are not
followed live (each window keeps its zoom until reload). One zoom for all pages and views, per
browser profile, as asked.

### 6.4 What zoom must not break (implementer checks each; the reviewer's matrix has them)

Code that mixes `getBoundingClientRect()` (on-screen pixels) with lengths set inside the
zoomed subtree must divide by the zoom, or use `offset*`/`scroll*`/`client*` throughout.
`wikizoom.js` exports `zoomOf()`. Places (about ten uses in `wikiedit.js`/`wikiblocks.js`):
the `[[` suggestion list (`--wk-sx`, `--wk-sy`, `--wk-sw`), the caret mirror and `reveal`,
`autosize`/`fit` of a block's text box, the picked block's box placement on the stage, the
click-to-caret probe in the block view, the split view's scroll follow, drag-and-drop targets.
Popovers and menus that are positioned on `document.body` are outside the zoom and take
on-screen pixels as they are. The phone rule "16 px text box: no zoom on focus" still holds at
≥ 100 %; below 100 % on a phone iOS zooms the viewport on focus, so on `data-mode=app` the
minimum is 100 %.

---

## 7. Shortcuts: what a page can take, honestly

"Tab" = askdb in a normal browser tab. "App window" = the packaged start (`--app=` Edge or
Chrome window). In an `--app` window the browser's reserved keys behave as in a tab as far as I
know **(check on the company PC: Ctrl+N, Ctrl+T, Ctrl+W, Ctrl+Shift+N in the app window)**.

| Key (Win) | Mac | In a tab | In the app window | What askdb does |
|---|---|---|---|---|
| Ctrl+S | Cmd+S | can be taken | same | save now (has) |
| Ctrl+F | Cmd+F | can be taken | same | find bar |
| F3 / Shift+F3 | Cmd+G / Cmd+Shift+G | can be taken | same | next / previous |
| Ctrl+H | Cmd+Option+F | can be taken (it is the browser's History) | same | replace. Cmd+H on a Mac hides the app: the system's, cannot be taken |
| Ctrl+G | Ctrl+G | can be taken (browser: find next) | same | go to line. Cmd+L (editors' key) is the address bar: left alone |
| Ctrl+O | Cmd+O | can be taken (browser: open file) | same | focus the wiki search |
| Ctrl+P | Cmd+P | not taken on purpose | same | the browser's print, with the page's print style |
| Ctrl+A/X/C/V/Z/Y | Cmd+… (redo Cmd+Shift+Z) | native in text boxes | same | as today |
| Ctrl + + / - / 0, Ctrl+wheel | Cmd + + / - / 0, pinch, Cmd+wheel | can be taken | same | page zoom (N5) |
| F5 | F5 | can be taken (reload) | same | date and time, only in the text box (Q1) |
| Alt+Z | Option+Z (`e.code`) | free | same | word wrap |
| Ctrl+Shift+S | Cmd+Shift+S | Chrome: free. Edge: its screenshot tool, which may win **(check)** | same | 복사본 만들기; always on the `⋯` menu |
| **Ctrl+N** | Cmd+N | **cannot**: the browser opens a new window and the page never sees the key | expected the same **(check)** | `새 노트` is `Alt+Shift+N` (`Option+Shift+N`); a `keydown` for Ctrl+N is also handled in case a browser delivers it. Alt+N stays the chat tabs' "new conversation" |
| **Ctrl+T, Ctrl+W, Ctrl+Shift+N, Ctrl+Tab** | Cmd+T/W | **cannot** | Ctrl+W closes the app window | nothing; closing is safe (autosave design S11) |
| Ctrl+Shift+N (Notepad: new window) | | cannot | cannot | open a second tab by hand |

`KEYS_EDIT` in the `?` dialog gains the rows above and two lines of plain text:
"Ctrl+N, Ctrl+T, Ctrl+W는 브라우저의 키라서 askdb가 쓸 수 없습니다. 새 노트는 Alt+Shift+N입니다."
and "문서가 열려 있는 동안 Ctrl + +/−/0 과 Ctrl + 휠은 문서 글만 키웁니다. 화면 전체는 브라우저
메뉴의 확대/축소로 바꿉니다."

Every key handler here uses `e.code`, skips `e.isComposing || e.keyCode === 229`, and is not
taken while a dialog is open or (except find/zoom) while the focus is in the side list's
search field.

---

## 8. Files

| File | Change |
|---|---|
| `askdb/static/wikifind.js` | new: `findAll(text, term, {caseful, skip})`, `replaceAll`, the rendered-text walker, the bar |
| `askdb/static/wikizoom.js` | new: ladder, `set`, `zoomOf`, wheel/gesture/keys, memory |
| `askdb/static/wikiedit.js` | `caret()`, `insert(text)`, `setWrap(bool)`, `findLayer(ranges, current)`; zoom-safe geometry (6.4) |
| `askdb/static/wikiblocks.js` | zoom-safe geometry only (6.4); `Ctrl+Enter` from the find bar reuses `open` |
| `askdb/static/wiki.js` | keys, menu items (`복사본 만들기`, `인쇄`, `자동 줄 바꿈`, `날짜와 시간`, `찾기`, `바꾸기`, `줄 이동`), foot, `KEYS_*`, `beforeprint` |
| `askdb/static/wiki.css`, `wikiedit.css` | `.wk-zoomed`, `::highlight(wk-find*)`, `.wk-findlayer`, `.wk-findbar`, `.nowrap`, print block |
| `askdb/static/index.html` | nothing (modules are imported by `wiki.js`) |
| `tests/test_static.py` | pins (10.1) |

No server change. `wikiedit.js`/`wikiblocks.js` are being edited by another agent now: these
changes are made after that work is in.

## 9. Work order (after the autosave work order; each step leaves the suite green)

1. `wikizoom.js` + `.wk-zoomed` on the three hosts + foot `100%` + memory. Then 6.4: go through
   each geometry site at 150 % and 67 %.
2. Status bar (`caret()`, selection count), 읽기 foot.
3. `wikifind.js` pure functions with their static pins; the bar; 원문/나란히 (`findLayer`).
4. Rendered views (highlight API + fallback); block view opening a hit.
5. Replace, replace all, marker-line skip; go to line.
6. Word wrap; date and time; `복사본 만들기` and `새 노트` keys; `Ctrl+O`.
7. Print block and `beforeprint`.
8. Keys dialog text; README line for zoom and find.

## 10. Tests

### 10.1 `tests/test_static.py`

- `wikizoom.js`: has `setProperty("--wk-zoom"`; none of `setAttribute("style"`, `cssText`,
  `.style.zoom`; has `passive: false`; `wiki.css` has `zoom:var(--wk-zoom`.
- No `style=` in any string of `wikifind.js`/`wikizoom.js`; no `innerHTML`; no `new RegExp(`
  in `wikifind.js`.
- `wiki.js` `KEYS_EDIT` holds the two honest sentences of §7 exactly.
- If the suite has a way to run a pure ES module (it does not today, per
  `design-wiki-image-edit.md` §8.2): `findAll`/`replaceAll` cases; otherwise they are M-cases.

### 10.2 Manual matrix (reviewer with a browser tool; Edge on Windows is the target; 1440 and 390)

| # | Do | Expect |
|---|---|---|
| Z1 | Ctrl+wheel over 읽기, 블록, 원문, 나란히 | only the page text scales; side list, bar, toolbar, foot, scrollbars do not; the browser's zoom indicator does not appear; text reflows, no horizontal scroll |
| Z2 | Ctrl + +, −, 0; the foot's `125%` button | ladder steps; 0 and the button give 100 % |
| Z3 | Trackpad pinch (Windows precision touchpad; Mac) | smooth zoom, the point under the fingers stays |
| Z4 | Reload; open another page; another browser profile | zoom remembered; same on every page; the other profile is at 100 % |
| Z5 | At 150 % and 67 %: `[[` list, block pick by click (caret lands on the clicked word), table cell editing, split scroll follow, picture drop | all in the right place |
| Z6 | Devtools: Elements during zoom | no `style` attribute other than the custom property on the page column (set through CSSOM); no CSP report in the console |
| Z7 | Ctrl + + in the 질문 view | the browser's own zoom (not taken) |
| F1 | Ctrl+F in each view, type a word that occurs 3 times | `1 / 3`, hits marked, Enter/F3 cycle and wrap with `처음부터 다시`; Esc returns the focus |
| F2 | Korean term typed with the IME | no search on half syllables' Enter; hits after composition |
| F3 | Find `**` in 읽기 | `보이는 글에는 없습니다. 원문에는 n곳…`, the button switches |
| F4 | Ctrl+H in 블록 | switches to 원문 with the term; `바꾸기` replaces one and moves; `모두 바꾸기` → toast with count; one Ctrl+Z restores all; autosaved |
| F5 | Replace-all a word that is also inside `<!-- askdb:auto:start … -->` | the marker line is untouched |
| F6 | Ctrl+F twice | the second press opens the browser's find |
| G1 | Ctrl+G, `40` in each view | caret/block at source line 40; `0` and `99999` refused |
| S1 | Move the caret, select text | `줄, 열` and `(n자 선택)` follow; in a block window the line is the document's |
| W1 | Alt+Z in 원문 with a long line | no wrap, horizontal scroll, caret and find layer aligned; remembered |
| D1 | F5 in the text box; F5 with focus on the page title | date inserted (one undo); reload |
| P1 | Ctrl+P in 읽기, 블록, 원문 | preview shows the rendered page only, title first, 100 % whatever the zoom |
| K1 | Ctrl+N, Ctrl+T, Ctrl+W in a tab and in the app window | record what happens; the keys dialog's sentence is true |
| K2 | Alt+Shift+N, Ctrl+O, Ctrl+Shift+S (Chrome and Edge) | new note dialog; search focused; a copy opened (or, in Edge, record that the browser took it) |
| K3 | Mac: Cmd+F, Cmd+G, Cmd+Option+F, Ctrl+G, Cmd + +/−/0, Option+Z | as the table of §7 |

## 11. Later

- Printing the raw markdown; a font chooser; whole-word and regular-expression search;
  replace inside the block view without leaving it; per-page zoom.

## 12. Owner questions (defaults hold until answered)

- Q1. `F5` inserts the date and time while the caret is in the editor (Notepad's key; default).
  Alternative: only `Alt+Shift+D`, and F5 always reloads.
- Q2. With a page open, Ctrl + +/−/0 zoom the page text, not the browser (default, as asked).
- Q3. Replace switches the block view to 원문 (default). Doing it inside the block view is a
  larger piece of work (hits must be mapped from rendered text back to source).
