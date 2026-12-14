# Design and work order: editing the wiki in place, block by block (branch `wiki-blocks`, 2026-12-13)

Request: "can the wiki be edited like the preview?" Approved: **block-level in-place editing**.
The page looks like the rendered preview; a click on a block turns that block into an editor
where it stands; a table is edited cell by cell. The file stays the same markdown. The source
editor (`편집`, `나란히` of `docs/design-wiki-editor.md`, "the editor design") stays as it is.
No single-editor live preview, no `contenteditable`.

Rules of `docs/work-order-wiki-editor.md` §0 hold unchanged (strict CSP, DOM through `h()`,
positions through `style.setProperty`, tokens only, no dependency, Korean UI text exactly as
written here, the whole suite green before and after, never push). No server change at all.

---

## 0. Decisions

| # | Decision |
|---|---|
| D1 | A fourth view, **the block view**, value `block`. The segment reads `읽기 · 편집 · 마크다운 · 나란히`: `편집` is now the block view (the default editing mode, `lastMode = "block"`, Ctrl+E target, `data-key="wk-edit"`); the source editor keeps its value `edit` and is relabelled `마크다운` (`data-key="wk-mode-edit"`); `나란히` unchanged. `읽기` stays read-only. (Owner question Q1.) |
| D2 | **One textarea, one history.** The block editor is the existing textarea of `createEditor`, *narrowed* to the source range of one block (or one table cell) and moved into the page where the block was drawn. No second text box, no second undo stack, no second IME rule set. |
| D3 | The document is `head + textarea.value + tail`, held by the core. `ed.value()`, `dirty()`, `markSaved`, `reset` speak about the whole document, so save, draft, autosave, conflict, leave guard, ownership hint and counts in `wiki.js` work without change. |
| D4 | A block's range comes from the parser: every block gets `end` (its last source line) next to `line`. No parsing rule changes; `askdb/md.py` is not touched (it has no line numbers; answers never read `line`/`end`). |
| D5 | A change is always a range replacement inside the window, so **bytes outside the open block are never written**. Opening and closing a block without typing makes no change and no history record. Two deliberate exceptions, both one explicit action: removing an emptied block also removes its separating blank lines (§4.3); a changed table cell is rewritten between its two bars (§5). |
| D6 | The page is redrawn only when a window closes (and after a change made with no window open). While typing, nothing but the textarea changes. |
| D7 | Top-level blocks only: a list, quote or callout opens whole (the caret lands on the clicked item or line). Tables open by cell. |
| D8 | New module `askdb/static/wikiblocks.js` (the stage: drawing, picking, keys, table cells). `wikiedit.js` gains the window; `wiki.js` only wires the mode. |

Not in this pass: merging blocks with Backspace, drag to reorder, a `/` menu, per-item windows,
inline marks drawn while typing, adding table rows or columns in place (the `표` dialog does
that), editing inside `읽기`, the evidence cards and the memo box of `읽기` (the block view
draws the page as the `나란히` preview does).

---

## 1. Where it lives (`wiki.js`)

- `modeSeg`: items `[["read","읽기"],["block","편집"],["edit","마크다운"],["split","나란히"]]`
  (`나란히` still not offered in app mode). `data-key`: `block` → `wk-edit`, others
  `wk-mode-<value>`. `lastMode` starts as `"block"`. `setView("split")` without room still falls
  back to `"edit"`.
- `KEYS_EDIT` keeps "읽기 ⇄ 편집"; new table `블록 편집` in `단축키` with the keys of §4.
- `newEdit`: `edit.blocks = createBlocks({ ed: edit.ed, render: (value) => renderEditing(edit,
  unmarked(value)), onTask })`; `onChange: (info) => { changed(edit, info.value);
  edit.blocks.changed(info); }`; `dispose` calls `edit.blocks.destroy()`.
- `workOf(edit, view)`: `block` → `edit.ed.stage(edit.blocks.el)`; otherwise
  `edit.blocks.close(); edit.ed.stage(null)`. `data-view` on `.wk-work` carries the view.
  `paintPage` then calls `edit.blocks.paint()` for `block`; `setView` ends with
  `edit.blocks.focus()` instead of `ed.focus()`.
- Wherever the code says `view === "edit"` for the outline timer (`changed`), `block` is added.
  `outlineItems.go`, `applyHeading` and `redrawLinks` use `edit.blocks.toLine(line)` /
  `edit.blocks.paint()` in the block view. `renderEditing` passes
  `onTask: (line) => (edit.view === "block" ? edit.blocks.task(line) : edit.ed.toggleTask(line))`.
- `retitleText` uses `core.applyDoc` (§2.1) and document offsets, not `box` offsets.
- Switching `편집 ⇄ 마크다운 ⇄ 나란히` keeps the edit, its history and the caret: leaving the
  block view widens (the caret keeps its document offset, `reveal(true)`); entering it never
  opens a block by itself (no keyboard pops up on a phone): the block holding the source caret is
  scrolled into view and gets the roving focus.
- What the block view draws is `renderEditing`: front matter is not in the text at all (as in
  `편집`; title, aliases, tags stay in `정보 › 속성`), the leading `# title` line and askdb's
  marker lines are blanked (line numbers hold), so they cannot be opened. A block between the
  marker lines is editable; the foot's ownership hint says what that means, as today.
- A text the parser gives up on (`pre` fallback, over 200 000 characters): `편집` opens
  `마크다운` instead, with the toast "문서가 커서 마크다운으로 엽니다."

---

## 2. One text, one window (`wikiedit.js`)

### 2.1 Core

New state `head = ""`, `tail = ""` (`off = head.length`). All history records are in
**document offsets**.

| Member | Does |
|---|---|
| `value()` | `head + box.value + tail` |
| `window()` | `null`, or `{from: off, to: off + box.value.length}` |
| `narrow(from, to)` | `box.value = value().slice(from, to)`, head/tail set, `mirror = box.value`, selection `[0,0]`. No record, no `changed`. |
| `widen()` | `box.value = value()`, head/tail cleared, `mirror` set, selection shifted by `off`. No record, no `changed`. |
| `apply(op)` | as today (box offsets); recorded with `at`, `before`, `after` shifted by `off`. |
| `applyDoc(op)` | document offsets. Fits the window (`at >= off && at + del.length <= off + box.value.length`) or there is none → applied shifted. Otherwise `widen()` first and `changed({..., widened: true})`. |
| `commit` (typed input) | the diff is box-relative: recorded shifted by `off`. |
| `undo` / `redo` | a record that does not fit the window widens first; then as today (selection clamped to the box). `changed({..., step: true, widened})`. |
| `dirty()` | `value() !== baseline` |
| `reset(text)` | clears head/tail first; `changed({..., widened: hadWindow})`. |

`narrow`, `widen`, `applyDoc` write to the textarea: like `apply`, they are never run during a
composition (callers go through `core.later`; `applyDoc` queues itself). Editor design §3.3
rules 1–5 are inherited, not re-implemented.

### 2.2 Editor

- `value: () => core.value()`; `onChange({value: core.value(), composing, step, widened})`.
- `el` becomes `[toolbar, dock, field | stage, picker]`: `field` is today's `.wk-editor`
  (textarea, mirror, link list, live count); `dock` is a zero-height `position:relative` row.
- `stage(node | null)`: `node` → `el` gets class `staged`, shows `node` in the field's place
  (the field is parked, hidden, widened); `null` → `shut()`, the field back, class removed.
- `open({from, to}, {anchor, scope, mono, label, caret})` (staged only): `narrow`, the field
  replaces `anchor` in the page, `aria-label` = `label`, `data-scope` = `block|cell`,
  `data-mono` when asked, autosize, focus, caret at `caret` (window offset).
- `shut()` → `{from, to, was, now}` (document range, the text at opening and at closing) or
  `null`: `widen`, park the field. `windowed()` = `core.window()`.
- Autosize when staged: after every change `height:auto` then `height: scrollHeight px`
  (`setProperty`); the box never scrolls; `reveal` scrolls the stage instead (nearest, 16 px).
- `scope`: `doc` (not staged) · `none` (staged, nothing open) · `block` · `cell`. Tools not
  allowed in a scope get `aria-disabled="true"` (not `disabled`: focus rules of the toolbar stay)
  and do nothing. `none`: only 실행 취소 · 다시 실행. `cell`: 굵게 기울임 취소선 코드 링크 그림 표
  실행 취소 다시 실행 (no line tools); in `cell` a pasted grid is not made a table and a pasted
  image gets no line breaks around it.
- New tool, shown only when staged: `아래에 블록 추가` (`plus`, `${MOD}+Enter`), first in the row.
- `keys` (settable): `onKey` calls `ed.keys?.(e)` right after its IME guard; `true` = handled.
  `tool` (settable): a tool press goes to `ed.tool?.(key)` first; `true` = handled.
- `swap` (image placeholder) searches `core.value()` and uses `applyDoc`: an upload that ends
  after its block was closed still lands (today it would leave `askdb-upload:` behind).
- `tableAt(offset)`: the dialog branch of `table()` for the table at a document offset (run
  widened). `takeFiles` is exposed. `offsetOfLine`, `lineEnd`, `linesBefore` are exported.
- Link list: staged and (`cell` or app mode) → the list is put in `dock` with class `docked`
  (a table's scroll box would clip it); otherwise it stays in the field, whose overflow is
  visible when staged.

`마크다운` and `나란히` must behave exactly as before this change (`head`/`tail` empty): the
first acceptance check of the work order.

---

## 3. Block ranges (`markdown.js`, `wikiview.js`)

- `parseBlocks`: `put` writes `end: base + Math.min(i, lines.length)` and every branch calls it
  **after** it has finished moving `i` (heading, rule and list call it too early today: swap the
  two lines; the fence, quote, table and paragraph branches already do). `end` is the 1-based
  last line of the block: the closing fence, the last list line (blank lines after a list are
  not part of it), the last `>` line. Header comment updated. Nothing else in the file changes.
- `wikiview.hooks.block`: also `data-end`. The stage reads only `.md > [data-line][data-end]`
  (top-level). Nested `[data-line]` (list items, blocks in a quote) only say which line was hit.
- Range of a block in the text `v`: `from = offsetOfLine(v, line)`,
  `to = lineEnd(v, offsetOfLine(v, end))`.

---

## 4. The stage (`wikiblocks.js`)

`createBlocks({ed, render, onTask}) → {el, paint(), changed(info), open(line, opts), close(),
task(line), toLine(line), focus(), destroy()}`.

`el`: `div.wk-stage.wk-prose` (`role="region"`, `aria-label="문서 편집"`, `aria-describedby` → a
`.sr` line "블록을 누르거나 Enter를 누르면 그 자리에서 고칩니다. 위아래 화살표로 블록을
옮깁니다."), holding the drawn `.md` and, last, `btn("블록 추가", …, {glyph: "plus", kind:
"quiet"})` (`data-key="wk-block-add"`). An empty text draws "아직 쓴 내용이 없습니다." and the
button.

### 4.1 Opening and closing

Every entry point runs inside `ed.core.later(...)`.

`open(target)`:
1. `closeNow()` (§4.3) → the old window's first line and `delta` = lines of the document after
   closing − lines when it was opened. A target below the old window: `line += delta`.
2. `paint()` (parse + draw from `ed.value()`, scroll position kept, the roving block kept).
3. Find the top-level block holding `line`; none → stop.
4. `ed.open(range, {anchor: node, scope: "block", mono: code fence, label, caret})`.

Labels: `제목 편집` `문단 편집` `목록 편집` `인용 편집` `콜아웃 편집` `코드 편집` `구분선 편집`,
`표 칸 편집 (r행 c열)`.

Pointer: a click in the stage on a top-level block opens it, unless text is selected
(`getSelection()` not empty) or the target is a live task box or a table button. Links, tags and
page links are **inert** in the stage: `tabindex="-1"` after drawing, and a capture-phase click
on them opens the block instead of following them (`읽기` is for following). A click on the
stage's own background closes the open block. Losing focus does **not** close (menus, the
toolbar, `저장`, the info pane keep the window).

Caret: taken at click time from `caretPositionFromPoint` / `caretRangeFromPoint`: the up to 12
characters before the hit, searched in the block's source from the clicked line on; found → the
caret after them; else the end of the clicked source line (innermost `[data-line]`).

`changed(info)`: a window is open and `!info.widened` → nothing (the editor resized itself).
Otherwise `paint()` on the next frame; with `info.step` (undo/redo) the block holding the
restored caret is then opened with that caret, so undo walks back across blocks.

`paint()` with a window open keeps it open (same range start), for `paintPage`.

### 4.2 Keys

On a focused block (roving `tabindex`, one stop for the whole stage; every handler starts with
the IME guard):

| Key | Does |
|---|---|
| ↑ ↓ Home End | previous / next / first / last block |
| Enter, F2 | open (a table: its first head cell) |
| Ctrl+Enter | new block under it |
| Delete, Backspace | remove the block (§4.3) |
| Ctrl+Z · Ctrl+Shift+Z / Ctrl+Y | undo · redo, then the block at the caret opens |

In an open block (`ed.keys`; everything else is the editor's own: lists continue, Ctrl+B, `[[`…):

| Key | Does |
|---|---|
| Esc (the link list closes first) | close; focus on the block as drawn again |
| Ctrl+Enter | close, new block under this one |
| ↑ with the caret at 0, ↓ with it at the end (no selection, no Shift) | the previous / next block opens, caret at its end / start (tables and rules are stepped over) |
| Tab | the editor's rule (indents a list line, else moves focus; the window stays open) |

A blank line typed inside a window simply makes two blocks at the next draw.

### 4.3 Adding and removing

- New block under a block ending at `to`: `applyDoc({at: to, del: "", ins: "\n\n"})`, window
  `[to + 2, to + 2)`, scope `block`. `블록 추가`: the same at the end of the text (on an empty text:
  window `[0, 0)`). Toolbar `아래에 블록 추가` = Ctrl+Enter.
- `closeNow()`: `ed.shut()`; if `now.trim() === ""` and the window was a block: one
  `applyDoc` removes `[from, b)` where `b` runs over the blank lines after it up to the start of
  the next non-blank line; at the end of the text it removes `[a, to)` instead, `a` being the end
  of the last non-blank line before (what follows `to` is left). So `A⏎⏎B⏎⏎C` without `B` is
  `A⏎⏎C`, and an added block left empty leaves the text as it was.
- Delete/Backspace on a focused block: the same removal, then toast "블록을 지웠습니다" with the
  action `되돌리기` (`core.undo()`); focus goes to the next block.
- Dropping image files on the stage: a new block under the block dropped on (else at the end),
  then `ed.takeFiles(files, true)`.

---

## 5. Tables, tasks, images, links

**Cells.** A table never opens as source in the block view. Row `r` of the body is source line
`line + 2 + r`, the head is `line`; column `c` is the `c`-th cell of that line. New
`wikitable.spans(lineText) → [{from, to, raw: [a, b]}]` splits a line exactly as `cellsOf` does
(optional leading bar, `\|`, a backslash skips one character): `from..to` is the trimmed cell
text, `raw` everything between its two bars.
- Click on a `th`/`td` → window = that cell's `from..to`, scope `cell`, the field inside the
  cell (`rows=1`, `min-width: 6ch`). A line with fewer cells than columns is first completed
  with ` |` per missing cell (one record).
- Keys (`ed.keys`): Enter → close, the cell below opens (last row: just close); Tab / Shift+Tab
  → next / previous cell, row by row; Tab in the last cell and Shift+Tab in the first close and
  let focus move on (no trap); Esc → close, focus on the table.
- Closing a cell whose text changed: one `applyDoc` replaces `raw` by
  ` ${cellText(now.replaceAll("\\|", "|"))} ` (`cellText` exported: line breaks → a space,
  `|` → `\|`). Unchanged → no op. Other cells and lines keep their bytes (column padding of the
  changed cell is not kept; `표 › 적용` re-aligns the whole table).
- Each table gets two small buttons at its top right (shown on hover and focus-within; always in
  app mode): `표 편집` (`table`; `closeNow()` then `ed.tableAt(from)`: rows, columns, alignment
  in the existing dialog) and `표 지우기` (`trash`; removal of §4.3 with the undo toast). The
  toolbar's `표` in scope `cell` does the same as `표 편집` (`ed.tool`).

**Task boxes** are live: `task(line)` = `closeNow()`, `ed.toggleTask(line + delta)`, redraw. One
record, undoable.

**Images.** An image is part of its paragraph: the block opens as `![alt|300](../assets/…)`.
Paste, drop and the `그림` tool work in an open block as in the editor. Nothing new draws a
picture (`h("img"` stays in `wikiview.js` only).

**Links.** `[[` completion, Ctrl+K and `새 노트 만들기` work in an open block unchanged. Drawn links
are inert in the stage (§4.1).

---

## 6. Look, phone, accessibility (`wikiedit.css`)

- `.wk-ed.staged`: page background (`--bg`), the toolbar stays on top (it does not scroll), the
  stage scrolls (`overflow:auto`, padding of `.wk-preview`).
- A block: `cursor:text`; `@media (hover:hover)` hover → `--bg-subtle` with `--r-2` (drawn with
  a negative-margin pseudo-element so text does not move); `:focus-visible` → the app's focus
  ring. The open field: `1px solid var(--line-strong)`, `--r-2`, `--bg`, the same negative
  margins; its textarea and mirror use the prose font (`--f-chat`), `--f-code` with `data-mono`;
  a heading keeps the prose size (the source shows `## `).
- App mode: textarea `1rem` (no zoom on focus); after opening, the field is scrolled into view
  (`nearest`); the toolbar scrolls sideways as today; `블록 추가` and the table buttons are
  `--ctl` high; tap outside closes (there is no Esc). No hover-only affordance is needed to do
  anything.
- Accessibility: blocks keep their native roles (heading, list, table); roving focus as §4.2; the
  textarea's label names the block; a removed block is said by the toast; reduced motion → no
  smooth scroll; forced colours → block focus and the open field outlined with `CanvasText` /
  `Highlight`. `마크다운` remains the one-textbox route for a screen reader.
- Long pages: one textarea at any time; a draw only on close (parse + render of ≤ 60 000
  characters, what `나란히` does every 150 ms).

---

## 7. Tests

### 7.1 `tests/test_static.py` (pytest; record the suite count before and after)

- `wikiblocks.js` added to `SCRIPTS` and `WIKI_SCRIPTS` (so the existing markup, storage,
  window, image and `contenteditable` tests cover it).
- `test_the_wiki_has_one_text_box`: `h("textarea"` occurs once in the wiki scripts, in
  `wikiedit.js`; `setRangeText`, `narrow(` and `widen(` occur only in `wikiedit.js`;
  `wikiblocks.js` has no `h("input"` and no assignment to `.value`.
- `test_blocks_carry_their_last_line`: in `markdown.js` the one `blocks.push(` of `parseBlocks`
  writes both `line:` and `end:`; `wikiview.js` sets `"data-end"`.
- `test_the_block_view_is_the_default_editing_mode`: `wiki.js` has the four modes in the order
  and words of D1 and `let lastMode = "block"`.
- `test_block_keys_wait_for_the_ime`: every `"keydown"` listener body in `wikiblocks.js` starts
  with `e.isComposing || e.keyCode === 229`, and the module calls `ed.core.later(`.

No existing test is weakened. No Python module changes, so no other test file changes.

### 7.2 Browser matrix (reviewer with a browser tool; light and dark; fixture below)

Fixture note: h2, a three-line paragraph with `**굵게**`, `[[링크]]` and an image; a nested
bullet list; a task list; a quote; a `> [!warn]` callout; a fenced code block with a blank line;
a 3×3 table with `\|` in a cell and one short row; a rule; a last paragraph without a final
newline. Also an AI draft with marker lines.

| # | Do | Pass means |
|---|---|---|
| B1 | `마크다운` and `나란히`: rows E1–E14 of the editor work order | exactly as before |
| B2 | `편집`: open every block and cell with a click, press Esc, nothing typed | state stays `저장됨`; 실행 취소 has nothing; `마크다운` shows the identical text |
| B3 | Change one word in the paragraph, save, compare the file with its copy | only that word differs (`diff` of the two files) |
| B4 | Type Korean fast in a paragraph, a list and a cell; Backspace mid-syllable | no lost, doubled or split syllable |
| B5 | While composing a syllable: click another block; press Esc; press Ctrl+S; click 굵게 | the syllable is whole in the text each time; then the action happens |
| B6 | Enter that commits the last syllable of `- 항목`, Enter again; Enter in a cell while composing | first commits only; second makes `- `; the cell does not close on the committing Enter |
| B7 | Edit block A, then C, then a cell; Ctrl+Z until nothing is left; Ctrl+Y back | each step undone in order, the block it belongs to opens with the caret there |
| B8 | Add lines in block A, then click block C below it | C opens (not its neighbour) |
| B9 | Ctrl+Enter; type; Esc. Ctrl+Enter; Esc at once. `블록 추가` on an empty note | new block drawn; nothing left behind (text identical); the first block is made |
| B10 | Empty a block and click away; Delete on a focused block; `되돌리기` | block and its blank lines gone, one blank line between neighbours; back again |
| B11 | Cell: type `a | b`, Tab through the row, Enter down a column, the short row's missing cell | `a \| b` in one cell; focus order by rows; the row is completed; untouched lines byte-identical |
| B12 | `표 편집` → add a row and a column → 적용; `표 지우기` → `되돌리기` | one undo step each; table back |
| B13 | Tick a task box with another block open | the open block closes with its text kept, the box flips, undoable |
| B14 | Paste a screenshot in a paragraph, close the block before the upload ends | the picture is in the text; no `askdb-upload:` left |
| B15 | `[[` in a block and in a cell; Ctrl+K | the list is not clipped (docked in a cell), accept works |
| B16 | AI draft: edit under `## 메모`; edit between the markers | the two hints of editor design §3.8, markers untouched in the file |
| B17 | Edit in `편집`, wait 6 s, kill the tab, reopen; two windows saving the same page | the draft dialog; the conflict bar with the text kept |
| B18 | `편집` → `마크다운` → `나란히` → `편집` with unsaved text | text, history and caret place kept |
| B19 | Keyboard only: reach a block, open, edit, close, move, delete, undo | all of §4.2; Tab never trapped; focus always visible |
| B20 | 390 wide (app mode): open, type, tap away, cell edit, `블록 추가`, save | no sideways page scroll; the caret line is not under the keyboard; targets ≥ `--ctl` |
| B21 | A 60 000-character page | opening and closing a block shows no visible lag on the reviewer's machine |
| B22 | Reduced motion; forced colours; 200 % zoom | no smooth scroll; focus and the open field visible; nothing clipped |

Unverified until a company PC and a real phone say so: Korean IME order of `compositionend`
and `click` on Windows (B5), the on-screen keyboard and the caret line on iOS and Android
(B20), `caretRangeFromPoint` in Safari (the fallback is the end of the line).

---

## 8. Work order (one implementer, in this order; each step leaves the suite green)

1. **Ranges.** `markdown.js` `end`, `wikiview.js` `data-end`, the static test. Check: answers
   and `읽기` draw exactly as before.
2. **Window.** Core `value/window/narrow/widen/applyDoc`, document offsets in the history;
   editor `value()`, `swap`, exports. Check: B1 before anything else is built.
3. **Staging.** Editor `stage/open/shut`, autosize, `scope`, `keys`, `tool`, the dock, the new
   tool; CSS.
4. **Stage.** `wikiblocks.js` §4 (draw, open/close, caret, keys, add/remove, undo across
   blocks); `wiki.js` §1; the remaining static tests.
5. **Tables, tasks, drop.** §5.
6. **Phone, accessibility, 단축키 text, matrix B1–B22** with screenshots (1440 and 390, light and
   dark) and a list of what could not be verified.

Stop and ask rather than widen the scope: anything that needs a second text box, a write to the
textarea during a composition, or a change to `md.py` or the server is outside this design.

## 9. Owner questions (defaults hold until answered)

- Q1. Tab words: default `읽기 · 편집 · 마크다운 · 나란히` (the block view takes the word `편집`
  because it is what "편집" now means first). Alternative: keep `편집` for the source and call
  the block view `바로 편집`.
- Q2. Delete/Backspace on a focused block removes it at once with an undo toast (default), or
  asks first.
