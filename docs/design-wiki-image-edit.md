# Design and work order: editing pictures in the wiki (2026-12-13)

Approved: basic editing of pictures pasted into wiki pages. (1) resize by dragging, with a
keyboard and preset alternative; (2) crop and rotate; (3) arrows, boxes, text; (4) hiding
sensitive areas; plus alt text and remove. Canvas in the browser, no library.

Builds on `docs/design-wiki-blocks.md` ("blocks"), to be implemented **after** that branch
lands. Rules of `docs/work-order-wiki-editor.md` §0 hold (strict CSP, DOM through `h()`,
positions through `style.setProperty`, tokens only, no dependency, Korean UI text exactly as
written here, suite green before and after, never push). "AI proposes wiki edits" is a separate
design and is not touched.

What I read: `askdb/wiki_assets.py`, `wiki_fs.py` (trash, sweep, purge, drafts), `backup.py`
(`TOP_DIRS` holds `wiki`), `web.py` (CSP), `web_wiki_tree.py` (routes), `wikiview.js`,
`wikiedit.js`, `wikiblocks.js`, `markdown.js`, `ui.js`, `tests/test_static.py`. Not run: nothing
here was tried in a browser; the browser facts in §3 are from knowledge, marked where they
need a check.

---

## 0. Decisions

| # | Decision |
|---|---|
| I1 | **A picture is never changed in place.** Files are named by content (`sha256[:20].ext`), so an edit is: draw → `canvas.toBlob` → the existing `POST …/wiki/assets` → a new name → the one `![…](…)` in the text is rewritten through `core.applyDoc` (one history record). The page text stays the only truth; the page's own undo, draft, save and conflict handling work without change. |
| I2 | **No CSP change.** The picture is loaded with an `Image` element from its own asset address (`img-src 'self'`, same origin, so the canvas is not tainted); the result leaves as a `Blob` in a `fetch` body (`connect-src 'self'`). No `blob:` address, no `data:` address, no `URL.createObjectURL`, no worker. The canvas is its own preview. |
| I3 | Two surfaces. **The picture card** (light: size, alt text, remove, and the door to the editor) and **the picture editor** (a dialog with a canvas: crop, rotate, mark, hide). Size, alt and remove never touch the file. |
| I4 | New module `askdb/static/wikiimage.js`. `wikiblocks.js` is not edited (capture-phase listeners on the stage, §2.1). `wikiedit.js`: one branch in the `그림` tool. `wiki.js`: wiring and the call after a save. `ui.js`: `openDialog` gains `cls`. |
| I5 | **Hiding is real only when the original is gone**, so the original gets a real, permanent delete, asked for by a tick in the editor and done by the server only once nothing refers to it (§5). This is the second permanent delete of the wiki (after `purge`), and the only one that skips the trash: a trash copy would be the unhidden original. |
| I6 | The server keeps the list of originals waiting to be erased (`local/wiki-retired.json`), not the browser: a reload, a draft or another tab cannot lose it. |
| I7 | Other pages that show the same original are rewritten to the new picture by the server when the person ticks it (default on); trashed pages and other people's drafts are never rewritten, they *hold* the original and the screen says so. |
| I8 | Marks are flattened into the pixels when applied. Nothing is kept in layers, so an applied picture cannot be "un-hidden"; it also cannot be re-edited mark by mark. The new file carries no metadata (EXIF, GPS, text chunks): it is a fresh encode. |
| I9 | `칠해서 가리기` (solid black) is the default hiding tool. `모자이크` is offered but coarse by rule and carries a warning: a mosaic of text is not safe. |
| I10 | A moving GIF or WebP is not edited as moving. Size, alt and remove work; the editor offers to make a still of the first frame. |
| I11 | Undo inside the editor is a stack of small states (not pixels). `취소` uploads nothing and changes nothing. |

Not in this pass: free-hand pen, blur, ellipse, resizing a mark by corner handles on touch
(move and delete only; keyboard can resize), pinch zoom, editing in `읽기`, pictures at other
addresses (they are not drawn at all today), deleting from old backups, layers kept for later.

---

## 1. Finding the picture in the text (`wikiimage.js`, pure)

The parser's image node has no offsets, and `markdown.js` is not changed. Instead:

- `scan(text, from, to)` → every image in the range, in order:
  `{from, to, alt, width, dest, name}` by one regex over the source,
  `/!\[((?:[^\]\\\n]|\\.)*)\]\(([^()\s]+)\)/g`; `alt`/`width` split by the parser's own rule
  (`/\|(\d{1,5})$/` on the alt, then `trimEnd`); `name` = `assetName(rel, dest)` or `null`.
- A drawn picture is `img.wk-img` or `span.md-img` inside a top-level block
  `.md > [data-line][data-end]`. Its ordinal `k` among those two selectors in that block is
  matched to `scan(text, blockFrom, blockTo)[k]` (block range as in blocks §3).
- **Guard:** if the count of drawn pictures in the block differs from the count scanned (image
  syntax inside inline code or a nested fence), or the scanned `name` differs from the drawn
  one, the picture is "not found": the card shows only
  "이 그림은 여기서 고칠 수 없습니다. 마크다운에서 고치세요." Never a guess.
- `at(text, offset)` → the scanned image whose range holds the caret (for the textarea).
- `rewrite(found, {alt, width, name})` → the new source of that one image:
  `![alt|width](dest)`; `alt` cleaned as `altOf` does (`[ ] | \` and line breaks to spaces);
  `|width` only when 40–1200 (`MIN_WIDTH`/`MAX_WIDTH` of `wikiview.js`, to be exported);
  `dest` keeps its folder part, only the file name changes.
- `swapAll(text, old, new)` → every scanned image of the whole text whose `name` is `old`.

All changes go through `ed.core.applyDoc` inside `ed.core.later(...)` (IME rule).

---

## 2. Entry points and the picture card

| Where | How the card opens |
|---|---|
| `편집` (block view), block not open | click or tap on the picture; keyboard: on a focused block, **Shift+Enter** picks its first picture (again: the next one) |
| `나란히`, the preview | click on the picture |
| `마크다운`, `나란히` source, an open block or cell | the toolbar's `그림` tool while the caret is inside an image's syntax (its `title` then reads `그림 고치기`); otherwise it opens the file picker as today |
| `읽기` | none (read only) |

### 2.1 Without editing `wikiblocks.js`

`createImages({ed, base, rel, api, toast}) → {attach(root), fromCaret(), saved(), destroy()}`.
`attach(root)` (the stage `el` and the preview) adds, in the **capture** phase:
`click` on `img.wk-img` → `preventDefault`, `stopPropagation`, select it (the stage's `pick`
never sees it, so the block does not open); `keydown` Shift+Enter on a top-level block.
A picture inside a link is left to the stage (the block opens). A `MutationObserver` on `root`
notices the redraw after a change and selects the same picture again by (block line, `k`); if it
is gone the card closes.

### 2.2 The selected picture

A frame `div.wk-imgsel` is put in `root` (which is `position:relative`) over the picture, placed
with `setProperty`; it holds:

- **The handle**: `button.wk-imghandle` at the right edge, middle; `role="slider"`,
  `aria-label="그림 너비"`, `aria-valuemin="40"`, `aria-valuemax` = min(1200, natural width),
  `aria-valuenow`, `aria-valuetext="320픽셀"`. Drawn 12 px, hit area 44 px, `touch-action:none`
  (only on the handle: the page still scrolls under a finger elsewhere).
  Pointer events with `setPointerCapture`; while dragging only the `width` **attribute** of the
  `img` changes and a small label shows `320 px`; `pointerup` commits once (`rewrite` with the
  width, rounded to 10; Shift held: exact). `pointercancel` or Esc restores.
  Keys: ← → by 20, Shift by 100, Home 40, End max; each key commits after 400 ms of quiet, as one
  record.
- **The card** (`openPopover`, anchored under the picture; in the textarea case anchored to the
  `그림` tool, no frame and no handle):
  - `너비`: presets `작게`(240) `보통`(480) `크게`(720) `원래 크기` (removes `|n`), and a number
    field `px` (40–1200). A preset wider than the natural width is disabled.
  - `대체 글`: a text field, committed on Enter or blur; empty is allowed and shows
    "대체 글이 없으면 화면 낭독기가 그림을 설명하지 못합니다."
  - `그림 고치기` (opens §3; disabled with a reason when §3.1 says so).
  - `지우기`: removes the image's source (and its line if that leaves it empty). No question:
    the page's own undo brings it back. Toast "그림을 지웠습니다". The file is left to the
    existing unused-picture sweep.
  - Esc closes the card and returns focus to the block (or the textarea).
- Selecting does not change the text; nothing is recorded until a commit.

---

## 3. The picture editor

`openDialog({title: "그림 고치기", wide: true, cls: "imgedit", …})`. `cls` (new option, one
class added on open, removed on close). In app mode (phone) `.imgedit` fills the screen.

```
[이동][자르기] | [화살표][상자][글자] | [칠해서 가리기][모자이크] | [↺][↻] | 색 ● ● ● ● | [실행 취소][다시 실행] | [맞춤][2배]
┌──────────────────────────── canvas ────────────────────────────┐
└─────────────────────────────────────────────────────────────────┘
표시: (가림 1) (화살표 2) (글자 3)                    1,280 × 720 px
[status, aria-live]
☐ 원본 그림 지우기 …(§5.2)
                                                     [취소] [적용]
```

### 3.1 Loading

1. `img = new Image(); img.src = assetUrl(base, name); await img.decode()`. Failure →
   the dialog shows "이 그림은 여기서 고칠 수 없습니다." and only `닫기`.
   Drawing an `Image` applies the EXIF orientation (the browsers' default,
   `image-orientation: from-image`); the result has upright pixels and no EXIF. **Check on the
   company browser with a rotated phone photo** (manual test M4).
2. Working size: at most 16,000,000 pixels and 8,192 on a side (iOS canvas limit). A larger
   picture is drawn once, scaled down, into the base canvas, and the dialog says before any
   tool is used: "큰 그림이라 {w} × {h} px로 줄여서 고칩니다." A base canvas that cannot be made
   (`getContext` null, or a 1×1 read-back probe fails) → the message of step 1.
3. `.gif`, `.webp`: the bytes are fetched once (`fetch`, `arrayBuffer`) and looked at:
   GIF with more than one image descriptor reached by walking the blocks (bounded loop), WebP
   with the animation bit (`VP8X`, byte 20 & 0x02). Moving → the dialog first shows
   "움직이는 그림입니다. 고치면 첫 장면만 남는 멈춘 그림이 됩니다." `[취소]` `[멈춘 그림으로 고치기]`.
4. In parallel `GET …/wiki/assets/{name}/uses` (§5.3) for the lines of §5.2.

### 3.2 State and undo

```
state = { rot: 0|90|180|270, crop: {x,y,w,h}, marks: [mark…] }      // all in base pixels
mark  = { id, kind: "arrow"|"box"|"text"|"solid"|"mosaic", x1,y1,x2,y2, color, text?, turn? }
```

Everything is stored in **base** (unrotated) coordinates; `toView(p, state)` / `toBase(p,
state)` are the only two functions that know about rotation and crop (pure, exported). A text
mark keeps `turn` = the rotation when it was made, so it is upright as written and turns with
the picture afterwards.

History: an array of states and an index (states are tiny; cap 100). A pointer gesture or a run
of arrow keys is one step. Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y are handled in the dialog and
stopped there (the page's history must not move). `실행 취소` `다시 실행` buttons mirror them.

### 3.3 Drawing (one function for screen and file)

`paint(ctx, state, scale)`:
1. transform for `rot` and `crop`; draw the base;
2. marks in the order made. `solid`: opaque black rectangle. `mosaic`: the rectangle **of the
   base** (never of other marks) drawn down to `ceil(w/b) × ceil(h/b)` with smoothing, then up
   with `imageSmoothingEnabled = false`; `b = max(16, ceil(min(w, h) / 6))`, so the short side
   never has more than 6 cells. `arrow`: line + filled head. `box`: stroked rectangle.
   `text`: filled, with a 1-step outline in the contrasting colour.
3. Sizes follow the picture, not the screen: stroke `max(3, round(long / 250))`, text
   `max(16, round(long / 40))` px, the app's sans family (`getComputedStyle(body).fontFamily`).
4. Colours are baked into the file, so they are constants, not theme tokens:
   `빨강 #E5484D` (default) `노랑 #FFC53D` `파랑 #3E63DD` `검정 #111111`. Swatches are a
   `radiogroup` with names.

Screen: a canvas the size of the viewport × `min(devicePixelRatio, 2)`, repainted on
`requestAnimationFrame` only when the state or a drag preview changed. Crop mode shows the
whole rotated picture with the outside dimmed; other modes show the cropped picture.
File: an offscreen canvas of the cropped, rotated size, `paint(…, 1)`.

### 3.4 Tools

| Tool | Pointer | Keyboard (canvas focused) |
|---|---|---|
| `이동` | press a mark to select, drag to move; on touch with `2배`, the canvas gets `touch-action:auto` so a finger pans the viewport | Tab/Shift+Tab through marks is the `표시` row |
| `자르기` | drag a rectangle; drag inside to move; 8 handles (44 px hit) | arrows move, Alt+arrows resize; Enter keeps, Esc drops |
| `화살표` `상자` `칠해서 가리기` `모자이크` | drag from corner to corner (tail to head) | Enter on the tool puts a mark of 1/4 of the view in the middle, selected |
| `글자` | click: a real `<input>` appears at the point (placed with `setProperty`; IME works; Enter keeps, Esc drops, blur keeps) | Enter on the tool: the input in the middle |
| `↺` `↻` | 90° turns (`왼쪽으로 돌리기`, `오른쪽으로 돌리기`) | same buttons |

A selected mark: arrows move by 1 (Shift 10) base-scaled screen pixels, Alt+arrows resize
(the second corner / the arrow's head), Delete or Backspace removes, Esc deselects.
The `표시` row lists every mark as a chip button (`가림 1`, `화살표 2`, `글자 3 "…"`):
pressing one selects it. That row is the keyboard and screen-reader path to a mark, and the
touch path to a small one. The status line (`aria-live="polite"`) says what happened:
"가림 1: 가로 320, 세로 48, 왼쪽 112, 위 640".
The toolbar is one tab stop (roving, `role="toolbar"`, tools are `aria-pressed` toggles).
The canvas is `tabindex="0"`, `role="img"`,
`aria-label="그림 편집 영역. 도구를 고른 뒤 화살표 키로 옮기고 Alt와 화살표 키로 크기를 바꿉니다."`

Touch: all drawing is pointer events on a canvas with `touch-action:none`; minimum mark 8 base
pixels (a tap makes nothing). `맞춤` fits the picture; `2배` shows it at twice the fit inside a
scrolling viewport for small targets.

### 3.5 Cancel

`취소`, the `×`, and Esc (after: an open text input closes; a selected mark deselects). With
history not empty the footer turns into "고친 내용을 버릴까요?" `[계속 고치기]` `[버리기]` (the
app has one dialog element: no second dialog). The dialog's `cancel` event is prevented while
that question is pending. Nothing was uploaded, retired or written: cancel leaves no trace.

### 3.6 Apply

1. No change (empty history, or back at the first state) → close.
2. Encode: source `.jpg` and no transparency made → `image/jpeg` 0.9; otherwise `image/png`.
   Over 10 MB → JPEG 0.85 on white; still over → scale by 0.75 and repeat (at most 4 times),
   then say "그림이 커서 {w} × {h} px로 줄여 저장했습니다."
3. `upload(blob)` (the editor's existing `opts.upload`). A refusal (`full`, `too_large`, …)
   is shown with `setError`; the dialog and its state stay.
4. Text: `rewrite` of this image with the new name; a `|width` larger than the new natural
   width is lowered to it. With `원본 그림 지우기` ticked: `swapAll` on this page instead (every
   use of the original on this page). One `applyDoc`, one history record.
5. With `원본 그림 지우기`: `POST …/assets/{old}/retire` `{by: new, path: rel, others: bool}`
   (§5.3). Its failure does not undo step 4; the toast says
   "그림은 바꿨지만 원본을 지우도록 표시하지 못했습니다." and the tick can be tried again from the
   trash dialog's unused sweep (the original is then simply an unused picture).
6. Close; toast "그림을 바꿨습니다" or, with the tick, "그림을 바꿨습니다. 저장하면 원본을 지웁니다."

---

## 4. What stays where: the honest list

An edit makes a second file. Where the first one (the original) can still be:

| Place | What happens | Said to the person |
|---|---|---|
| `wiki/assets/` | stays as an unused picture unless `원본 그림 지우기` is ticked; then erased for good after the save (§5) | the tick and its text |
| This page, saved file | shows the original until the page is saved | "저장하면 원본을 지웁니다" |
| This page, other uses | all rewritten when the tick is on | "이 문서의 같은 그림 {n}곳을 모두 바꿉니다." |
| Other pages | rewritten at once by the server when `다른 문서도 바꾸기` is on; otherwise they hold the original | named in the dialog |
| Trashed pages | never rewritten; they hold the original until the trash is emptied | after the save |
| Drafts (this page) | replaced by the next draft write, dropped by the save | nothing needed |
| Drafts (other pages) | hold the original until saved or dropped | after the save |
| The page's undo history | Ctrl+Z brings the old reference back; before the save the original shows again; after the erase it is a broken picture (its alt text) | in the tick's text |
| Backups and exports (`_backups`, the backup folder, zips already downloaded) | **not touched** | fixed line |
| Browser cache (`max-age=86400, immutable`), anyone who already saw or copied it | not reachable; after the erase the client refetches the old address with `cache: "reload"` (best effort) | fixed line |
| The picture's own metadata | gone in the new file (fresh encode) | not said (nothing to do) |

Crop is the same story as hiding (the cut-away part survives in the original), so the tick is
offered for every edit; it is **on by default when a `가림` mark exists**, off otherwise.

---

## 5. Erasing the original (server)

### 5.1 Rule

An original is erased only when **no page, no trashed page and no draft** mentions its name
(the test `unused` already makes, without the 24-hour grace). Until then it is *held*, and the
server remembers it.

### 5.2 Text in the editor (above the footer)

```
☑ 원본 그림 지우기
   문서를 저장하면 가리기 전 그림 파일을 휴지통을 거치지 않고 바로 지웁니다. 되돌릴 수 없습니다.
   이 문서의 같은 그림 2곳을 모두 바꿉니다.                         (only when more than one)
   ☑ 다른 문서도 바꾸기 — 이 그림을 쓰는 문서 2곳: 온보딩, 장애 대응  (only when there are any)
   휴지통의 문서 1개, 저장하지 않은 초안 1개가 이 그림을 쓰고 있어, 그것들이 없어질 때까지 원본이 남습니다.
   지워지지 않는 것: 이미 만든 백업과 내보내기 파일, 다른 곳에 복사한 그림, 이미 본 사람의 브라우저 사본(하루까지).
```

- A `가림` mark exists and the tick is off:
  callout (warn) "원본을 지우지 않으면 가리기 전 그림이 그대로 남습니다."
- A `모자이크` mark exists: callout (warn)
  "모자이크는 글자를 완전히 숨기지 못할 수 있습니다. 비밀번호나 주민등록번호는 '칠해서 가리기'를 쓰세요."
- After applying, Ctrl+Z in the page is described once in the toast of §3.6 only by its
  consequence ("저장하면 원본을 지웁니다"); the page's foot shows, while anything of this page is
  retired and unsaved: "저장하면 원본 그림 {n}개를 지웁니다."

### 5.3 `wiki_assets.py`, `wiki_fs.py`, routes

`local/wiki-retired.json`: `{"version": 1, "items": [{"name", "by", "at"}]}`, at most 500,
written with `write_private`, read as untrusted (names must match `NAME`).

| Function | Does |
|---|---|
| `wiki_assets.uses(project, name)` | `{"pages": [rel…] (≤ 50), "more": n, "trash": n, "drafts": n}`; pages over `MAX_READ` count as using it (cannot be read whole) |
| `wiki_assets.retire(project, name, by)` | both names must be stored pictures and differ; adds the item (same name: replaced) |
| `wiki_assets.reap(project)` | under `wiki.lock`: empty list → `{"erased": 0, "held": []}` at once. For each item: `uses`; none → `unlink` the file in `assets/` (and in any trash item of type `images` that holds it), drop the item; else held. Returns `{"erased": n, "held": [{"name", "pages", "trash", "drafts"}]}`. An item whose file is already gone everywhere is dropped. |
| `wiki_assets.store` | a stored name that is retired is taken off the list (it was pasted again: it is wanted) |
| `wiki_fs.swap_picture(project, old, new, skip)` | under the lock, every page except `skip` (not the trash, not drafts): the bytes `old` → `new` only inside `assets/<old>` occurrences; written with `wiki.write_file` inside `writing()`; returns the changed rels. Modelled on `wiki_links.apply_retarget` (same refusal while a build runs). |
| `wiki_fs.sweep`, `wiki_fs.purge` | call `reap` (before the sweep; after the purge) |

Routes (`web_wiki_tree.py`; JSON, gated as `rename` is):

- `GET  …/wiki/assets/{name}/uses`
- `POST …/wiki/assets/{name}/retire` `{by, path, others}` → `swap_picture` when `others`, then
  `retire`; `{"changed": [rel…]}`
- `POST …/wiki/assets/reap` → the result of `reap`

`web.ASSET` (the serve-header match) must keep matching only the bare picture address.

### 5.4 After a save (`wiki.js`)

After every successful page save: `POST …/reap` (returns at once when nothing is retired).

- `erased > 0`, nothing held → toast "원본 그림 {n}개를 지웠습니다. 이미 만든 백업에는 남아 있습니다."
  then `fetch(assetUrl(old), {cache: "reload"})` for the names this session retired (ignored).
- held → a callout in the page's info area, kept until dismissed:
  "원본 그림 {n}개를 아직 지우지 못했습니다." and per picture where it is held:
  page links (open them: the card of that picture offers nothing special; edit or remove it
  there), "휴지통의 문서 {n}개 — 휴지통을 비우면 지워집니다", "저장하지 않은 초안 {n}개".
- The trash dialog's `쓰지 않는 그림` count is unchanged in meaning; a line is added when the
  list is not empty: "지우기를 기다리는 원본 그림 {n}개".

---

## 6. Files

| File | Change |
|---|---|
| `askdb/static/wikiimage.js` (new) | §1 pure functions; `createImages`; frame, handle, card; the editor (`openEditor`) |
| `askdb/static/wikiedit.css` | `.wk-imgsel`, `.wk-imghandle`, `.imgedit *` (tokens only; the canvas takes its size from `width`/`height` attributes) |
| `askdb/static/wikiedit.js` | `그림` tool: `opts.imageAt?.()` true → handled; title switches with the caret |
| `askdb/static/wikiview.js` | export `MIN_WIDTH`, `MAX_WIDTH` |
| `askdb/static/wiki.js` | `edit.images = createImages(…)`; `attach` the stage and the preview; `destroy`; §5.4 |
| `askdb/static/ui.js` | `openDialog({cls})` |
| `askdb/wiki_assets.py`, `wiki_fs.py`, `web_wiki_tree.py` | §5.3 |
| `tests/test_static.py`, `test_wiki_assets.py`, `test_wiki_fs.py` | §8 |
| `docs/design-wiki-image-edit.md` | this file, moved in by the implementer |

---

## 7. Work order (each step leaves the suite green)

1. **Server.** §5.3 with its tests. No UI yet.
2. **Pure text functions** (§1) and `wikiview` exports; `test_static` learns `wikiimage.js`.
3. **Card: alt, presets, number, remove**, opened from the `그림` tool in `마크다운`. First
   acceptance check: with no picture under the caret the tool behaves exactly as before.
4. **Selection in the stage and the preview**: frame, handle (pointer, touch, keys), the
   reselect after a redraw. Check: a click on text in the same block still opens the block.
5. **Editor shell**: load (§3.1, including the refusals), state, `toView`/`toBase`, `paint`,
   history, cancel. Rotate and crop.
6. **Marks**: arrow, box, text; the `표시` row and keyboard moves.
7. **Hiding**: solid, mosaic, the callouts.
8. **Apply** (§3.6) without the tick; then the tick, `uses`, `retire`, and §5.4.
9. Phone pass (app mode): full-screen dialog, 44 px targets, `2배` + `이동`.
10. Manual list M1–M12; move this document into `docs/`.

Stop and ask if: `Image.decode` of an asset address fails under the app's headers (then §3.1
needs `fetch` + `createImageBitmap`, still no CSP change); or the stage's capture listener
cannot keep the block from opening without editing `wikiblocks.js`.

---

## 8. Tests

### 8.1 Automatic (pytest)

`test_wiki_assets.py` / `test_wiki_fs.py`:
- `uses` names pages, counts trash and drafts; a name in no place → all empty.
- `retire` refuses a bad name, an unknown name, `by == name`; a second retire replaces.
- `reap`: unreferenced → the file is gone from `assets/`, **not in the trash**, item dropped;
  referenced by a page / a trashed page / a draft → held with the right reason, file intact;
  a file younger than 24 h is still erased (no grace); empty list touches nothing.
- `reap` after `purge` of the holding trashed page erases; `sweep` never moves a retired file
  into the trash (it is erased or held first).
- `store` of the same bytes again takes the name off the list.
- `swap_picture`: other pages at depth 0 and 2 (`../../assets/`) rewritten, `skip` untouched,
  trash untouched, a name that only appears outside `assets/…` untouched; refused while a
  build runs.
- Routes: the three answer; `GET …/assets/<name>` still carries `SERVE_HEADERS`; `/uses` does
  not; a backup made before the erase still holds the original (states the limit as a test).
- `retired.json` damaged or with foreign names → read as empty, nothing deleted.

`test_static.py`:
- `wikiimage.js` in `SCRIPTS`; the banned list holds; additionally the file has no
  `createObjectURL`, no `blob:`, no `toDataURL`, no `.style.` assignment other than
  `setProperty`.
- The CSP string of `web.HEADERS` is unchanged by this work (`img-src 'self' data:` exactly).
- Every Korean string of §2–§5 appears exactly once in the static files.
- `role="slider"` with the four `aria-value*` attributes on the handle; the canvas has
  `tabindex` and `aria-label`.

### 8.2 Manual (no JS runner in the suite; report each as done / not done)

- M1 Drag the handle in `편집` and in `나란히`: the text gets `|n`, one Ctrl+Z removes it.
- M2 Handle by keys (← → Shift Home End); presets; `원래 크기` removes `|n`.
- M3 Alt text with `]`, `|` and a Korean composition in progress; remove and undo.
- M4 A phone JPEG with EXIF orientation 6: upright in the editor, upright after apply.
- M5 A moving GIF: the question, then a still PNG; `취소` leaves the GIF.
- M6 A 12,000 × 4,000 PNG: the "줄여서" line; apply works; a result over 10 MB is stepped down.
- M7 Crop + rotate + arrow + text, undo back to nothing, redo, apply; the page's Ctrl+Z after
  apply restores the old picture.
- M8 Solid hide with the tick: save → the old address answers 404, the file is not in the
  trash; the toast names backups.
- M9 The same original on a second page: with `다른 문서도 바꾸기` that page changes at once;
  without it the held callout names it after the save.
- M10 Cancel with changes: the question in the footer; `버리기` leaves no new file in
  `assets/` (usage count unchanged).
- M11 Keyboard only: open the card (Shift+Enter), open the editor, place and move a `가림`,
  apply. Screen reader reads the status line.
- M12 Phone (app mode): tap a picture, drag the handle, draw a `가림` at `2배`.
- Also: `마크다운` and `나란히` behave as before when no picture is involved; the browser
  console shows no CSP report during M1–M12.

---

## 9. As built (2026-12-13): where this differs from the above

- The design predates autosave. 적용 with the tick waits for a save under way, changes the text, tells the server, saves
  at once and then erases. With a save held (AI proposal, conflict, refusal, offline, sync) the tick is off with the
  reason, and nothing is saved for it; without the tick the picture change is just typing on the held text.
- The server erases only after the page it was taken from has been **saved** with the new picture and without the old
  (`armed` in `wiki-retired.json`). A save that brings the old picture back takes the wish back. A change never saved is
  forgotten after 30 days. Without this, an edit that was undone or discarded would later erase a picture for good.
- What names a picture: every `.md` below `wiki/` (listed or not, trash included) and every draft; what cannot be read
  whole counts as naming it. Version history holds text only and does not keep a picture.
- Extra route `POST …/assets/{name}/keep` ("지우지 않고 남기기"). A page rewritten by `다른 문서도 바꾸기` keeps its
  text as an earlier version first ("그림 바꾸기 전"); pictures written in code are not changed.
- Solid is painted after every mosaic (not in the order made), so a later mosaic cannot bring back what a solid covers.
- The canvas editor is its own module, `wikipaint.js`. The card is its own element, not `openPopover`.
  `wikiblocks.js` gained one method (`history`): an undo asked from a picture does not open a block.
- APNG is detected as moving, like GIF and WebP.
- Review (2026-12-13): a picture is "named" by the 20 letters of its hash, not the whole file name, because markdown shows
  `![a](../assets/<hash>\.png)` as the picture (a backslash may escape the dot, never a letter or digit). Before the
  text changes, 적용 with the tick is refused while another page open in the window holds the picture in a text that
  is not saved (held, a proposal, a conflict). Pages being typed in are saved before the server is told, with or
  without `다른 문서도 바꾸기`. 적용 without the tick sends `keep`, so an earlier wish whose change was never saved
  cannot be armed later by a save of the same picture. When the marks change no pixel, a toast says nothing changed.
