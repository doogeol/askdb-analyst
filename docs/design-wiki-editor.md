# Design: the wiki as an editor (askdb 0.10, branch `wiki-v10`, 2026-12-12)

Goal (owner): "위키도 최고 수준으로" — the wiki is edited directly, as in a note app: new folders
and notes, rename/move/delete, images by paste or drop, tables, headings, lists, code,
checklists, `[[links]]` with backlinks, search, outline.

Read with `docs/design-wiki.md` ("wiki §n"), `docs/design-v07.md` §11, `docs/design-ui-v09.md`
("ui §n"). **[verified]** = read in the code on this branch; **[unverified]** = §13.
Nothing here changes the page format, the markers, `auto_sha`, or who may rewrite a page
(wiki §4.3). The model still never writes a file.

Standing rules that bind every section (not repeated below): strict CSP; DOM through `h()` only
(no `innerHTML` family, no inline style; positions through `element.style.setProperty` /
CSSOM as `models.js` does **[verified]**); no dependency, no outside request, no web font;
Korean UI; no vendor or model name; no `window.open`; no remote content; no `localStorage`
outside `app.js` (`tests/test_static.py` **[verified]**); tokens of ui §2 only.

---

## 0. Decisions

| # | Decision | Why |
|---|---|---|
| E1 | **Source editor, not WYSIWYG**: a `<textarea>` holding markdown, a formatting toolbar, shortcuts, and a live preview in three modes `읽기 · 편집 · 나란히`. No `contenteditable`. | Korean IME composition, selection, caret, spell check, phone keyboards and screen readers are the browser's own in a textarea. A hand-written `contenteditable` editor fails exactly there (composition broken by DOM changes, selection mapping, undo) and cannot be made reliable without a library. Block editors have the same problem per block. |
| E2 | **Own undo history** (operations, not snapshots). Every change, typed or made by a button, goes through one function. | A scripted change wipes the native undo stack of a textarea; `execCommand` is deprecated. One path, the same in every engine. |
| E3 | **Explicit save** (`저장`, Ctrl+S). No timed save into the page. Unsaved text is kept (a) in memory across views, (b) as a **server-side draft** in `local/wiki-drafts/` (§6.4), never in browser storage. | A half-typed sentence must not become "확정 지식" for the analyst; a save re-indexes the warehouse (`model.patch` copies it **[verified]**). Browser storage is banned outside `app.js` and would leave page text outside the project. |
| E4 | **Free folders beside the four AI folders.** `terms/ rules/ topics/ sources/` stay fixed and flat; people make their own top-level folders (3 levels deep), with notes of a new kind `note`. | The build's rules (wiki §4.2–4.3) depend on the four flat folders; nothing in them changes. |
| E5 | **`[[제목]]` links resolve by title**, not by path. Moving never breaks them; renaming rewrites them (with a preview). Standard markdown links and images stay relative paths and are rewritten on rename/move. | Titles are what people type; paths stay valid in any markdown reader. |
| E6 | **Links, backlinks, search, rename-rewrite are computed on the server** (`wiki_links.py`, pure functions, pytest). The browser only resolves a typed target against a name map the server sent. | The repo has no JS test runner **[verified]**: rules that must have a test live in Python. |
| E7 | **Delete = move to `wiki/.trash/`**, restorable. AI-built pages are not deleted but set `사용 안 함` (existing `reject`), or the next build would make them again. | Standing rule; wiki §4.3. |
| E8 | **Images**: raster only, sniffed, content-addressed names under `wiki/assets/`, one read-only route. | Standing rule. |
| E9 | Wiki pages do **not** go into the conversation tab strip. | The strip is "열린 대화" with answer states (ui §5.1, `tabs.js`, `test_tabs.py`); pages are routes already, so browser back/forward works. |
| E10 | **Cut from 0.10**: graph view, unlinked mentions, footnotes, slash menu, HTML-table paste, page embeds (`![[…]]`), wiki tabs, EXIF removal. §14. | Each is either low value next to its cost or impossible under the rules (HTML paste needs `DOMParser`/`innerHTML`, both banned). |

---

## 1. What exists and what changes

Today **[verified]**: `wiki.pages()` lists `index.md` and the four folders; `web_wiki.py` has
`GET /wiki`, build routes, `GET|POST /wiki/pages/{kind}/{name}` with actions
`review unreview reject restore accept keep edit`; `edit` replaces the whole body (≤ 60 000
chars) and drops `auto_sha`; every change runs inside `hub.edit` after `ctx.idle_for_edit`,
then `wiki.index` (Busy suppressed). `markdown.js` draws an image as the text `[이미지: alt]`.
`backup.py` walks all of `wiki/` (so `assets/` and `.trash/` are in a backup without a change).

New modules:

| File | Holds | ~lines |
|---|---|---|
| `askdb/wiki_fs.py` | names, locating by listing, tree listing, create/rename/move/duplicate/delete, trash, pins, drafts | 420 |
| `askdb/wiki_links.py` | scan (links, images, tags, headings), name map, resolve, retarget, backlinks, search, cache | 380 |
| `askdb/wiki_assets.py` | sniff, dimensions, store, open for serving, caps, unused list | 220 |
| `askdb/web_wiki_tree.py` | routes of §9 except the three existing page routes | 280 |
| `static/wikitree.js` | tree, menus, drag, dialogs (new/rename/move/delete/trash) | 650 |
| `static/wikiedit.js` | editor: operations, history, toolbar, keys, paste/drop, completion, drafts | 850 |
| `static/wikitable.js` | table grid dialog, TSV ⇄ markdown table | 330 |
| `static/wikiview.js` | wiki render context (links, tags, images, callouts), outline, info panel | 380 |
| `static/wikiedit.css` | editor, toolbar, tree, info panel | 260 |

Changed: `wiki.py` (+90: listing, `kind`, `find`, `newer`, `save`/`props` actions, `target_of`,
`HEADINGS`), `web_wiki.py` (+40: path route, listing fields), `web.py` (body rules, route
list), `markdown.js` (+130, opt-in), `wiki.js` (reader hooks, modes), `wiki.css`,
`index.html` (one `<link>`, icons), `tests/test_static.py` (file lists only).
`wiki_build.py`, `backup.py`, `model.py`: **not edited**.

---

## 2. Files and folders

### 2.1 Layout

```
wiki/
  index.md                    askdb's (unchanged)
  terms/ rules/ topics/ sources/   system folders: fixed names, flat, never renamed/moved/deleted
  <사람 폴더>/…/<노트>.md        people's folders, at most 3 folder levels below wiki/
  assets/<sha20>.<ext>        images (§7); reserved
  .trash/<id>/                deleted things (§2.5); reserved
  .gitignore                  "*" (unchanged)
local/wiki-pins.json          pinned pages          (not `local/wiki.json`: `save_selection` rewrites that whole file [verified])
local/wiki-drafts/<key>.json  unsaved text (§6.4)
```

The wiki root holds no page but `index.md` (a stray `wiki/x.md` is ignored, as today). The
first `새 노트` with no folder chosen makes `wiki/노트/`.

### 2.2 Names (`wiki_fs`)

- A folder or file name is `wiki.file_name(text)` **[existing]**: NFC, runs outside
  `[\w.()-]` → `_` (so a space is `_`), no leading/trailing `. _`, ≤ 60 characters, device names
  prefixed, empty → `문서`. A request's segment is valid only if `segment == file_name(segment)`.
- Title of a note: control characters removed, white space collapsed, 1–120 characters. The
  file name follows the title (`file_name(title) + ".md"`); the title itself lives in the front
  matter. For a page with `built_from` (askdb built it) a rename changes the **title only**: the
  file keeps its name and the old title is appended to `aliases`, because the build finds its
  page by title or alias (`wiki.identities` **[verified]**) and would otherwise make it again.
- Reserved, compared case-folded: top level `terms rules topics sources assets index`; any
  level: names starting with `.`, device names. `RESERVED` → 400 `reserved`.
- Collision = same NFC case-folded name among the parent's listing (also a folder vs a page stem
  is **not** a collision: `a/` and `a.md` may coexist). Create and duplicate and restore add
  `-2`, `-3`, … (as the build does); **rename and move refuse** with 409 `exists` (the person
  chose that name). A case-only rename of the thing itself is allowed.
- Limits: folder depth ≤ 3; `rel` ≤ 120 UTF-16 units; absolute path ≤ 240 (Windows) → 400
  `too_long`; ≤ 200 folders; pages ≤ `MAX_PAGES` 2000 (existing) → 409 `full`.

### 2.3 Locating (`wiki_fs.locate`, the only way a request reaches the disk)

`rel` → segments split on `/`; each must pass §2.2; then walk from `project.wiki`, at each level
taking the entry **from `os.scandir`'s listing** whose NFC name equals the segment — the
request's string is never joined into a path. Every folder on the way must be
`wiki.real_folder` (a directory, not a link or junction, whose resolved parent is the resolved
parent) and the page `wiki.real_file`. A target that does not exist yet = a located parent +
a name askdb built with `file_name`. New files are made with exclusive create (`"xb"`), new
folders with `mkdir` (no `exist_ok`). Anything else: 404 `not_found` (never says why).

### 2.4 Listing

`wiki.pages()` becomes: `index.md`; the four system folders in the old order (so the 2000 cap
keeps them first); then every other top-level real folder not reserved, depth-first, names
sorted, depth ≤ 3. Unchanged for a wiki without people's folders (bytes and order).
`Page.kind`: `index`; else `meta.kind` if one of the four; else the system folder's kind; else
**`note`**. `wiki.newer` looks at every listed page (any depth). `wiki.find` takes a `rel` and
compares it with the listing. `HEADINGS` gains `note: "노트"` last, so `index.md` gets a
`## 노트` section only when notes exist (a second build on an old wiki still changes no byte).
`target_of(origin, rel)` = `"../" × depth(origin) + rel` — the same bytes as today for the two
depths that exist today.

`wiki_fs.tree(project)` → folders (including empty ones) for the screen.

### 2.5 Operations (all under `wiki.lock`, each validated by §2.3)

| Operation | Rule |
|---|---|
| new note | in a person's folder (`kind` absent) or a system folder (`kind: <its kind>`); text = front matter `title`, `status: draft`, `updated`, then `# 제목\n`. No markers. |
| new folder | top level or inside a person's folder; never inside a system folder. |
| rename page | §2.2; page links are rewritten (§5.3); the draft of the old path is removed. |
| rename folder | person's folders only; one `osdep.replace` of the directory; then link rewrite, pins. |
| move page | to a person's folder, or to a system folder (then `kind` is set to it; leaving one removes `kind`). **A page with `built_from` cannot leave its system folder** (400 `system`: "AI가 만든 문서는 제자리에 둡니다. 복사본을 만들어 옮기세요."). |
| move folder | person's folders only; not into itself or a descendant; depth rule on the deepest child. |
| duplicate | a page → `제목 (사본)`, same folder if allowed else `노트/`; the copy has no `built_from`, `auto_sha`, `sources`, markers stay as text, `status: draft`. |
| delete | to trash. Page with `built_from` → refused (400 `system`: "AI가 만든 문서는 지우는 대신 '사용 안 함'으로 바꾸세요."). `index.md`, system folders, `assets`, `.trash` → refused. A folder goes with everything in it, unless it holds a `built_from` page (cannot: they do not leave system folders). |
| restore | back to the recorded `rel`; missing parents are made (validated again — `item.json` is data, not trusted); taken name → `-2` and the reply says where it went. |
| purge | one trash item or all: the only permanent delete, a person's confirmed click (§6.6). |
| pin / unpin | `local/wiki-pins.json`, ≤ 20, paths re-keyed by rename/move, dropped by delete. |

Trash item: `wiki/.trash/<YYYYMMDD-HHMMSS>-<6 hex>/item.json` (`{"version":1,"rel","type",
"title","deleted_at","pages","bytes"}`) + `payload/` holding the moved file or folder (one
`osdep.replace`, same volume). `.trash` and `assets` are never listed as pages, never indexed.

Order of a rename/move: (1) the move itself (atomic), (2) link rewrites, each an atomic
`write_file`, (3) `pending.json` keys, pins, drafts. A rewrite that fails is collected, not
rolled back: the reply's `failed` lists it and the screen says "링크 n곳을 고치지 못했습니다";
such links show as broken (§5.2) and can be fixed by hand. No journal (a local crash between
small atomic writes is rare and its result is visible).

Refused while a build runs (`hub.wiki.running`): rename, move, delete, restore, purge (409
`busy`, "위키를 만드는 중에는 옮기거나 지울 수 없습니다."). New note, save, images, drafts stay
available, as `edit` is today.

---

## 3. The editor (`wikiedit.js`)

### 3.1 Modes

`읽기` (the reader of today) · `편집` (source, full width) · `나란히` (source left, preview
right). Segment in the page head; Ctrl+E toggles 읽기 ⇄ the last editing mode. `나란히` needs
a main pane ≥ 880 px and desktop mode; otherwise the item is disabled with the tip "창이 좁아
나란히 볼 수 없습니다". The mode is remembered per session in memory (not stored).
`index.md` and pages over 200 000 bytes (`big`) have no editing modes (as today).

The textarea shows the body without front matter (as `withoutFront` today); marker lines are
visible because they decide ownership. Title, aliases and tags are edited in `속성` (§4.4), not
as YAML.

### 3.2 One function for every change

`apply(op)` with `op = {at, del, ins, before:[s,e], after:[s,e]}` → `setRangeText`, selection,
history record, dirty flag, preview schedule. Typed input arrives through `input`: the op is
derived by common prefix/suffix of the old and new value.

History: stack of ops, ≤ 500 records and ≤ 2 MB of text; typing merges into the last record
when adjacent, same direction, < 1 s apart and without a line break. Undo/redo: Ctrl+Z,
Ctrl+Shift+Z, Ctrl+Y, and `beforeinput` of type `historyUndo`/`historyRedo` (the context menu)
are all taken over (`preventDefault`) and run the stack. Save does not clear it.

### 3.3 IME rules (mandatory; §13 W-IME)

1. Every `keydown` handler starts with `if (e.isComposing || e.keyCode === 229) return;`
   (the pattern of `ask.js` **[verified]**). Shortcuts test `e.code`, not `e.key` (works with
   the Korean keyboard on, as `app.js` does **[verified]**).
2. Between `compositionstart` and `compositionend` the editor **never writes** to the textarea
   (no `apply`, no completion insert, no list continuation, no placeholder swap). One pending
   action may wait for `compositionend`.
3. `input` events with `isComposing` update the dirty flag, the preview and the completion
   query, but make no history record; the whole composition is one record at `compositionend`.
4. Toolbar buttons keep focus in the textarea (`pointerdown` → `preventDefault`); a click
   during composition is the pending action of rule 2.
5. Enter that ends a composition is never also "continue the list" or "accept the suggestion".

### 3.4 Toolbar and keys

Toolbar (one row, `--ctl-sm` icon buttons with labels as tooltips and `aria-label`; scrolls
sideways on a phone; `role="toolbar"`, roving tabindex, ←/→):
`제목 ▾ (1·2·3·본문)` · `굵게` · `기울임` · `취소선` · `코드` · `|` · `글머리 목록` · `번호 목록` ·
`체크 목록` · `인용` · `|` · `링크` · `그림` · `표` · `코드 블록` · `구분선` · `|` · `실행 취소` ·
`다시 실행`. New sprite symbols: `i-bold i-italic i-strike i-list i-list-ol i-list-check i-quote
i-link i-image i-heading i-undo i-redo i-rule i-outline i-backlink`.

| Key (Ctrl = ⌘ on a Mac) | Does |
|---|---|
| Ctrl+S | 저장 |
| Ctrl+B / Ctrl+I | `**…**` / `*…*` around the selection, or removes them; with no selection the pair is inserted and the caret sits inside. Stops propagation, so the sidebar toggle of `app.js` (Ctrl+B on `document` **[verified]**) does not also run. |
| Ctrl+K | `[[선택]]` and opens the completion (§5.1) |
| Ctrl+E | 읽기 ⇄ 편집 |
| Ctrl+Shift+7 / 8 / 9 | 번호 / 글머리 / 체크 목록 on the selected lines (toggle) |
| Ctrl+Alt+1 / 2 / 3 / 0 | 제목 1–3 / 본문 |
| Enter | in a list item: next item (`- `, `n+1. `, `- [ ] `), on an empty item: ends the list; in a quote: `> ` |
| Tab / Shift+Tab | **only** when the caret is on a list line or the selection spans lines: indent / outdent by two spaces. Otherwise Tab moves focus (no keyboard trap; after Esc, Tab always moves focus) |
| Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y | undo / redo |
| Esc | closes completion, then nothing else |

Outside the editor: `/` focuses the wiki search, `?` opens `단축키`, tree keys in §4.2.

### 3.5 Paste and drop

- An image file in the clipboard or dropped on the editor (first 10 per action) → upload (§7):
  a placeholder `![올리는 중…](askdb-upload:<id>)` is inserted at once, replaced by
  `![붙여넣은 그림](../assets/<name>)` (relative to the page; alt text selected so typing
  replaces it; a dropped file's alt is its name without extension), or removed with a toast on
  failure. Each swap is one history record. A non-image file → toast "그림 파일(PNG, JPG, GIF,
  WebP)만 넣을 수 있습니다."
- Plain text that is a grid (≥ 2 lines, every line the same number ≥ 1 of tabs; quoted cells as
  spreadsheets write them) → pasted as a markdown table; Ctrl+Z gives back the plain text
  (two records). `|` in a cell → `\|`, a line break in a cell → a space.
- Anything else: the browser's plain-text paste. `text/html` is never read.

### 3.6 Tables (`wikitable.js`)

`표` inserts a 3×2 table, or — with the caret inside a table — opens the grid dialog on it: a
real `<table>` of inputs (`aria-label` "2행 3열"), ≤ 50 rows × 12 columns, buttons `행 추가`
`행 삭제` `열 추가` `열 삭제` `위로` `아래로`, a `정렬` select per column (기본·왼쪽·가운데·
오른쪽), Tab/Shift+Tab between cells, Enter to the cell below, paste of a grid fills from the
focused cell. `적용` replaces the table's lines with one history record. Larger tables are edited
as text (the dialog says so).

### 3.7 Preview

Rendered by `markdown.render` with the wiki context (§4.5), 150 ms after the last change
(400 ms over 20 000 characters), never during a pointer drag. Blocks carry their source line
(§4.5): the block holding the caret gets a 2 px `--accent` mark and is scrolled into view
(`nearest`; instant under reduced motion); a click on a preview block puts the caret on its
line. Scrolling the source without moving the caret scrolls the preview proportionally.
A task box in the preview is live in `편집`/`나란히` (it flips `[ ]`/`[x]` on its line through
`apply`); in `읽기` it stays disabled as today.

### 3.8 Ownership hint

Under the editor, one live line (`role="status"`), for a page whose block askdb owns:
"표시 밖만 고쳤습니다. AI 초안은 계속 갱신됩니다." or, once the text between the marker lines
differs, "AI가 쓴 부분을 고쳤습니다. 저장하면 askdb는 이 문서를 덮어쓰지 않습니다."
The server decides (§6.2); the line is a forecast.

---

## 4. The screen

### 4.1 Layout

Tree pane 300 (as ui §6.4), main pane, info pane 280 (`목차 · 백링크 · 속성`). The info pane is
docked when the main pane is ≥ 1000 px (≥ 1160 in `나란히`); otherwise the head's `정보` button
opens it over the right edge (`--e-3`, Esc closes, focus returns). Below 1280 the app sidebar
is already a rail on this view (`LIST_VIEWS` **[verified]**).

1440 × 900, sidebar as rail, `나란히`:

```
┌──┬────────────────────┬──────────────────────────────────────────────────────────────┬───────────────────┐
│질│ [검색            ]  │ 위키 / 노트 / 영업                                             │ 목차              │
│자│ 전체|확인 필요|확정|최근│ 3분기 영업 회의  [노트] [작성 중]     [읽기|편집|나란히] ● 저장 안 됨 │  3분기 영업 회의  │
│위│ [+ 노트] [+ 폴더] [⋯]│                                              [저장] [정보] [⋯] │   결정            │
│기│ ─ 고정 ─            ├──────────────────────────────────────────────────────────────┤   할 일           │
│S │  ◆ 순매출   확정     │ H▾ B I S <> │ • 1. ☑ ❝ │ 링크 그림 표 {} ─ │ ↶ ↷                  │ ───────────────── │
│설│ ▾ 용어         12   ├──────────────────────────────┬───────────────────────────────┤ 백링크 2          │
│  │    순매출    확정    │ # 3분기 영업 회의             │ 3분기 영업 회의               │  주간 점검        │
│  │    반품률    AI 초안 │                              │                               │   "…[[3분기 영업  │
│  │ ▸ 규칙          4   │ ## 결정                       │ 결정                          │    회의]]에서…"   │
│  │ ▸ 주제          7   │ - [[순매출]] 기준은 환불 제외 │ • 순매출 기준은 환불 제외     │  영업/목표        │
│  │ ▸ 자료 개요      3   │ - 지표는 [[반품률|반품]] 추가 │ • 지표는 반품 추가            │ ───────────────── │
│  │ ▾ 노트              │                              │                               │ 속성              │
│  │   ▾ 영업            │ ## 할 일                      │ 할 일                         │  다른 이름 [    ] │
│  │      3분기 영업 회의 │ - [ ] 표 갱신                 │ ☐ 표 갱신                     │  태그 #영업 #회의 │
│  │      목표           │ ![매출 추이](../assets/ab…png)│ [그림: 매출 추이]             │  갱신 2026-12-12  │
│  │ 휴지통 3            │                              │                               │  wiki/노트/영업/… │
│  │                    ├──────────────────────────────┴───────────────────────────────┤                   │
│  │                    │ 표시 밖만 고쳤습니다. …            1,204자 · 42행   [확정]       │                   │
└──┴────────────────────┴──────────────────────────────────────────────────────────────┴───────────────────┘
```

(Toolbar glyphs above stand for sprite icons; no text glyph or emoji is drawn.)

390 × 844 (app mode): the tree, then the page over it (as today), `편집` full screen.

```
┌───────────────────────────┐  ┌───────────────────────────┐  ┌───────────────────────────┐
│ 위키            [만들기][⋯] │  │ ‹ 목록          [정보][⋯] │  │ ‹ 목록   ● 저장 안 됨 [저장]│
│ [검색                   ] │  │ 3분기 영업 회의           │  │ [읽기|편집]                │
│ 전체|확인 필요|확정|최근   │  │ [노트] [작성 중]          │  │ H▾ B I S <> • 1. ☑ ❝ 링크 →│
│ [+ 노트] [+ 폴더]         │  │ [읽기|편집]               │  │ # 3분기 영업 회의          │
│ ▾ 용어                12  │  │                           │  │                           │
│    순매출          확정 ⋯ │  │ 결정                      │  │ ## 결정                    │
│    반품률       AI 초안 ⋯ │  │ • 순매출 기준은 환불 제외 │  │ - [[순매출]] 기준은 …      │
│ ▸ 규칙                 4  │  │ • 지표는 반품 추가        │  │ - 지표는 [[반품           │
│ ▾ 노트                    │  │                           │  │  ┌─────────────────────┐  │
│   ▾ 영업                  │  │ 할 일                     │  │  │ 반품률        용어  │  │
│      3분기 영업 회의    ⋯ │  │ ☐ 표 갱신                 │  │  │ 반품 정책     규칙  │  │
│ 휴지통 3                  │  │ [그림: 매출 추이]         │  │  └─────────────────────┘  │
│                           │  │ ───────────────────────── │  │ ## 할 일                   │
│                           │  │ [사용 안 함]     [확정]   │  │ 1,204자 · 42행             │
└───────────────────────────┘  └───────────────────────────┘  └───────────────────────────┘
```

On a phone: no `나란히`, no drag; every row has `⋯` (44 px); `정보` is a bottom sheet; the
completion list is docked under the toolbar instead of at the caret; the foot bar keeps
`사용 안 함 · 확정` in `읽기` only.

768 and 1024: desktop mode from 1024 (tree 300 + main; `나란히` only if the main pane ≥ 880,
i.e. not at 1024 with the rail: 1024 − 56 − 300 = 668 → disabled); 768 is app mode (ui §8).

### 4.2 Tree (`wikitree.js`)

`role="tree"`, rows `--row`, one tab stop (roving), `aria-level/expanded/selected`. Order: `고정`
group (if any) · the four system folders with their Korean names (`용어 규칙 주제 자료 개요`,
folder glyph `i-book`) · people's folders (name order, `ko`) · `휴지통 n`. Inside a folder:
folders, then pages by title. A row = glyph, title, state chip (§6.1), on hover/focus `⋯`.
Counts on folder rows. With a search term or a filter other than `전체`, the tree is replaced by
the flat list of today (`최근` = 30 pages by change time, newest first).

Keys: ↑/↓ move, → open or first child, ← close or parent, Home/End, type-ahead, Enter open,
F2 rename, Delete → trash (dialog), Shift+F10 / menu key → the row's menu, `*` nothing.

Row menu (also `⋯`): `열기` · `이름 바꾸기` · `옮기기…` · `복사본 만들기` · `고정`/`고정 해제` ·
`삭제` (or `사용 안 함` for an AI-built page; nothing but `열기` for `index.md`). Folder: `새 노트`
· `새 폴더` · `이름 바꾸기` · `옮기기…` · `삭제`. System folder: `새 노트` only.

Drag (desktop pointer only, the pattern of `explorer.js`): a page or a person's folder onto a
folder row; valid targets get `--accent-soft` and a 2 px `--accent` edge, 800 ms hover opens a
closed folder, invalid targets show nothing and refuse the drop. A move by drag with link
changes still shows the preview dialog (§5.3). After a move: toast "〈제목〉을(를) 〈폴더〉로
옮겼습니다" with `되돌리기`. `옮기기…` (a dialog with the folder list as radio rows) is the
keyboard and phone path and does the same.

### 4.3 Page head and foot

Breadcrumb (`위키 / 폴더 / …`, each a button filtering the tree), title `h2` (as today; in
editing modes a pencil button = rename), kind chip, state chips, segment, save state
(`저장됨` / `● 저장 안 됨` / `저장 중` / `초안 보관됨 14:03`), `저장` (primary only when dirty),
`정보`, `⋯`. Foot bar: in `읽기` as today minus `고치기` (`사용 안 함` · `확정`/`확정 취소`); in
editing modes the hint line (§3.8), counts, and `확정`. Kept hooks: `wk-edit` (the `편집` item),
`wk-save`, `wk-text` (the textarea), `wk-cancel-edit` (`⋯` → `변경 취소`), `wk-title`,
`wk-back`, `wk-review`, `wk-reject`, `wk-restore`.

### 4.4 Info pane (`wikiview.js`)

- `목차`: headings of the current text (live in editing), indented by level, click = scroll the
  preview/reader to it and, in editing, put the caret on its line. Empty: "제목이 없습니다."
- `백링크 n`: pages that link here (§5.4): title button + up to 3 excerpts per page with the
  link marked (`mark`). Empty: "이 문서를 가리키는 문서가 없습니다."
- `속성`: `다른 이름` (chips + input, ≤ 10 × 60 chars), `태그` (chips + input, ≤ 20 × 50),
  read-only `종류`, `상태`, `갱신`, path (mono), `근거 n`. Saved at once (`props`, with the sha).

### 4.5 Markdown dialect (`markdown.js`, opt-in)

`parse(text, {wiki: true})` and new optional context hooks. **Without the option and the hooks
the output for answers is exactly today's**; the only unconditional additions are fields that
nothing reads yet: `line` on every block (1-based source line) and `src` on image nodes.

| Syntax | Node | Drawn as |
|---|---|---|
| headings, lists, task lists, quotes, rules, tables with alignment, fences, inline code, bold/italic/strike | as today | as today (ui §5.3); headings 5–6 as level 4 |
| `[[target]]`, `[[target\|label]]`, `[[target#제목]]`, `[[#제목]]` | inline `wikilink {target, heading, label}` — parsed in `parseInline` before the bracket logic; inside a table the bar is written `\|` | `ctx.wikilink(node)` → `button.wk-link` (resolved), `.wk-link.broken` (not found: dashed underline, `--ink2`, title "없는 문서", click offers `이 이름으로 새 노트 만들기`), or as typed if the hook is absent |
| `![alt](src)`, `![alt\|300](src)` | `image {alt, src, width}` | `ctx.image(node)` → `<img>` **only** for a wiki asset (§7.4); everything else stays the text `[이미지: alt]` |
| `#태그` (after start or white space; a letter first; `[\p{L}\p{N}_/-]`, ≤ 50) | `tag {name}` (post-pass over text nodes, wiki only) | `ctx.tag` → chip button that searches `#태그` |
| `==강조==` | `mark` (same post-pass) | `<mark>` |
| `> [!note] 제목` + quote lines; kinds `note info tip warn caution` | block `callout {kind, title, blocks}` | the `.callout` of ui §4.4 (`info info good warn crit`), glyph + word |
| `http(s)://…`, `[x](https://…)` | `link` | **text**: its words and, if different, the address — not a link (the `unlink` of `wiki.js` today **[verified]**). No address is ever a click target in the wiki. |
| raw HTML, entities, `<script>`, `<img>` | text | as typed (nothing is ever read as HTML) |
| footnotes `[^1]`, `![[embed]]`, math, mermaid | text | as typed (cut) |

Relative `.md` links (`[x](../terms/y.md)`, any depth) resolve against the page's folder and
become page links (generalises `PAGE_LINK`); one that leaves `wiki/` or names no page is text.
`[n]` evidence pills, the `근거` rows and the `메모` box work as today.

### 4.6 Empty states and copy

| Where | Text |
|---|---|
| no page chosen | 제목 "왼쪽에서 문서를 고르거나 새 노트를 만드세요" · 본문 "노트는 사람이 쓰는 문서입니다. AI가 정리한 문서와 서로 링크할 수 있습니다." · `새 노트` |
| empty wiki | today's text + second button `새 노트` |
| empty folder | "비어 있습니다. 새 노트를 만들거나 문서를 여기로 옮기세요." |
| empty note (읽기) | "아직 쓴 내용이 없습니다." · `편집` |
| search, none | "'〈검색어〉'에 맞는 문서가 없습니다." · `이 이름으로 새 노트 만들기` |
| trash, empty | "휴지통이 비어 있습니다." |
| dialogs | `새 노트` (제목, 위치) · `새 폴더` (이름, 위치) · `이름 바꾸기` · `옮기기` · `삭제` "'〈제목〉'을(를) 휴지통으로 옮길까요? 휴지통에서 되살릴 수 있습니다." · folder: "… 안의 문서 n개도 함께 옮깁니다." · `완전히 지우기` "되살릴 수 없습니다." · `휴지통 비우기` |
| toasts | "만들었습니다" · "이름을 바꿨습니다" · "휴지통으로 옮겼습니다 · 되돌리기" · "되살렸습니다" · "저장했습니다" · "그림을 넣었습니다" |
| leaving with changes | 제목 "저장하지 않은 변경이 있습니다" · `저장` · `저장 안 함` · `계속 편집` |
| draft found | "저장하지 않은 글이 있습니다 (12월 12일 14:03)." · `이어서 쓰기` · `버리기` |
| conflict | "그 사이 문서가 바뀌어 저장하지 않았습니다. 입력한 글은 그대로 있습니다." · `내 글로 덮어쓰기` · `최신 내용 불러오기` · `내 글 복사` |
| sync running | "동기화 중이라 저장을 기다립니다. 끝나면 저장합니다." (retries every 3 s while the page is open; `지금은 그만` stops) |

Particles use the `objectParticle` helper of `wiki.js` **[verified]**.

---

## 5. Links

### 5.1 Completion

Typing `[[` (or Ctrl+K) opens a `role="listbox"` at the caret (measured with a hidden mirror of
the textarea; docked under the toolbar in app mode or if measuring fails). The query is the
text after `[[`; candidates are pages by title, alias and file name (not rejected), ranked:
prefix match, then substring, then recently changed; 8 rows (title, kind word, folder). ↑/↓,
Enter or Tab accepts, Esc closes, typing `]]` closes. Accept inserts `제목]]`, or
`폴더/파일이름|제목]]` when the title is not unique (§5.2), with `\|` inside a table row; after
`#` it lists the target's headings; after `|` it closes. Last row: `'〈입력〉' 새 노트 만들기`
(makes the note in the current page's folder, or `노트/` from a system folder, without leaving
the editor). `aria-activedescendant` on the textarea, `aria-expanded`, a polite live count.
IME: §3.3.

### 5.2 Resolution (`wiki_links.names`, one map for server and browser)

`link_key(text)` = NFC, white space removed, lower case. The map `key → rel` is filled in this
order, first writer wins, pages in `rel` order, rejected pages left out:
(1) `folder/…/stem` of every page (always unique), (2) titles, (3) aliases, (4) file stems.
A target with `/` is looked up as (1) only. `GET /wiki` sends the map and the list of keys that
more than one page wanted (`ambiguous`); the browser does `names[link_key(target)]` and nothing
else. No match → broken. A link to a rejected or deleted page is broken.

### 5.3 Rename and move rewrite (`wiki_links.retarget`, pure)

Input: every page's text, the map old `rel` → new `rel`, and for a rename old title → new title.
Outside front matter, fences and code spans it rewrites
(a) `[[old]]`, `[[old|x]]`, `[[old#h]]` whose target **resolved to the renamed page before**
(by title, alias, stem or path) → the new title or path form, label and heading kept; a bare
`[[old]]` whose new title differs keeps reading well because the target simply becomes the new
title;
(b) relative markdown links and images **in other pages** that point at a moved page;
(c) every relative link and image **inside a moved page** (its own folder changed).
Aliases never need (a): they still resolve.

A page whose block askdb owned before the rewrite and whose block changed gets its `auto_sha`
recomputed: askdb wrote those bytes, the page stays `AI 초안`/owned. A `확정` page stays
`확정`. This is a person's rename carried out by askdb, not AI text; no model is involved.

The UI calls the route with `dry: true` first and shows: "이 문서들의 링크도 함께 고칩니다"
+ the list (title, count), a checkbox `링크도 함께 고치기` (on), `바꾸기`. With zero affected
pages the dialog is skipped for rename-by-F2 and drag.

### 5.4 Backlinks, outline, search (`wiki_links`)

A per-project in-memory cache keyed by `(rel, mtime_ns, size)` holds each page's scan: links,
images, tags, headings, and its lower-cased text (dropped from the cache above 64 MB in total,
then read from disk when searched). Under `wiki.lock`.

- Backlinks of a page: every page with a wikilink or relative link resolving to it; up to 50
  pages × 3 excerpts (the line, ≤ 160 chars, redacted).
- Search `q` (2–100 chars, NFC, case-insensitive substring; `#tag` = tag equality): title
  matches, then tag, then body; ≤ 50 results `{path, title, where, line, excerpt}` and `more`.
  Not through the warehouse: it may be busy or a step behind, and people expect substring
  search in Korean.
- Outline: in the browser, from the parsed headings.

Cut: graph view, unlinked mentions (§14).

---

## 6. Safety and trust

### 6.1 States

| Page | Chip (glyph + word) | Analyst sees (`agents.wiki_pages`) |
|---|---|---|
| AI-owned, `draft` | `AI 초안` (info) | `draft`, `ai` → used as an assumption (unchanged) |
| person's or edited, `draft`, in a system folder | `직접 쓴 문서` (unchanged) | `draft`, `human` |
| note, `draft` | **`작성 중`** (plain chip) | `draft`, `human`, kind `note` → assumption |
| any, `reviewed` | `확정` (good) | `reviewed` → confirmed knowledge |
| any, `rejected` | `사용 안 함` | not indexed |
| stale | `원본 바뀜` (warn), as today | `stale` |

A person's note is trusted by the analyst only after `확정` — one click, the same gate as for AI
pages (owner question Q2). Editing a `확정` page keeps it `확정`: the person saving is the
reviewer. `HOW_TO` is not changed (its text is matched to delete the old row **[verified]**).
The `확인 필요` badge still counts only AI drafts and stale pages.

### 6.2 Saving (`wiki.act`, new action `save`; `edit` stays exactly as it is for the CLI and its test)

`save {sha, text}`: sha check (409 `stale`), 1–60 000 chars (existing `MAX_EDIT`, body cap
`MAX_WIKI` 256 kB), control characters removed, `updated` = today, body replaced.
**`auto_sha` is kept iff the page was owned and the text still has both marker lines around a
block with the same `block_sha`**; otherwise it is dropped (the page is the person's from now
on — the rule the marker line states). Status never changes by a save.
`props {sha, aliases, tags}`: front matter only.

The AI and people's folders: `write_pages` matches pages by `(kind, title)`; `note` is never a
build kind and notes have no `built_from`, so a build neither rewrites, offers a draft for, nor
removes a note **[follows from the verified code; pinned by a test]**. A page a person wrote
*inside a system folder* keeps today's rule: the build offers its draft as `원본 바뀜` and waits.

### 6.3 Two tabs, automatic sync, builds

Every page operation carries the sha the person saw; a mismatch is 409 `stale` and nothing is
written. Folder operations carry no sha: they fail cleanly (404 if the source is gone, 409 if
the target exists). All mutations: `await autosync.yield_to_person(hub)`, then
`async with hub.edit: ctx.idle_for_edit(hub)` (409 `busy` during a sync), the operation in a
thread, then `wiki.index` with `model.Busy` suppressed — the existing sequence. The list is
re-read after every mutation and on focus of the view; a page open in the reader follows its
line in the list (existing `followEntry`), never while it has unsaved text.

### 6.4 Unsaved text

- In memory per page (`edits` map of today), survives switching views and pages.
- **Server draft**: 5 s after the last change, `PUT /wiki/drafts/{rel}` `{sha, text}` →
  `local/wiki-drafts/<sha256(rel)[:32]>.json` (`{"version":1,"rel","base","text","at"}`, mode
  0600, atomic). Not a page: not listed, not indexed, no status or ownership change, no
  `hub.edit` (it touches neither the wiki nor the warehouse, so it works during a sync). Removed
  by a save, by `버리기`, by rename/move/delete of the page; drafts whose page is gone or that
  are older than 30 days are swept when the wiki is listed. ≤ 200 drafts.
- Guard: leaving the page, the view or the project with changes opens the three-button dialog
  (§4.6); `beforeunload` is set while any page is dirty.
- After delete: the toast's `되돌리기` restores; later, `휴지통`.

### 6.5 Limits

| What | Limit | Reply |
|---|---|---|
| page text by the editor | 60 000 chars (existing) | 400 |
| page file read | 200 000 bytes (existing `big`: shown, not edited) | — |
| pages | 2000 (existing) | 409 `full` "문서가 2,000개여서 더 만들 수 없습니다." |
| one image | 10 MB; ≤ 12 000 px a side; ≤ 50 megapixels | 413 `too_large` |
| all images | 500 MB and 5000 files | 409 `full` "그림 저장 공간(500 MB)이 가득 찼습니다. 휴지통에서 쓰지 않는 그림을 정리하세요." |
| trash | no cap; its size is shown; deleting never fails for space | — |

### 6.6 Purge and unused images

`휴지통` dialog: items (name, where it was, when, size), `되살리기`, `완전히 지우기`, `휴지통
비우기`, and `쓰지 않는 그림 n개 정리` (images no page and no trashed page refers to → moved to
the trash as one item). Permanent deletion happens only here, after a confirm dialog
(owner question Q1). Nothing is purged automatically.

### 6.7 Secrets

`wiki.detail` returns redacted text **[verified]**, so a saved page holds the redacted form
(existing behaviour of `고치기`). Excerpts of search and backlinks are redacted the same way.

---

## 7. Images (`wiki_assets.py`)

1. **Upload** `POST /wiki/assets`, body = the bytes (`application/octet-stream`, body rule
   10 MB + 1). The type comes from the content only: PNG (`\x89PNG\r\n\x1a\n`), JPEG
   (`\xff\xd8\xff`), GIF (`GIF87a|GIF89a`), WebP (`RIFF….WEBP`) — the same signatures as
   `uploads.media_matches` **[verified]**. Anything else, SVG included: 415 `not_image`
   "그림 파일(PNG, JPG, GIF, WebP)만 넣을 수 있습니다." The client's file name and type are
   ignored.
2. **Dimensions** are read from the header (PNG IHDR; GIF logical screen; JPEG first SOF
   segment; WebP VP8/VP8L/VP8X) — a file whose size cannot be read is refused ("그림 파일을 읽을
   수 없습니다."), as is one over the pixel limits.
3. **Name** = `sha256(bytes)[:20] + ext` (`png jpg gif webp`): the same picture pasted twice is
   one file; a name never comes from the request. Written with the temp-and-replace of
   `wiki.write_file`, in `wiki/assets/` (a `real_folder`, made on first use). Reply
   `201 {name, type, width, height, bytes}`.
4. **Serve** `GET /wiki/assets/{name}`: `name` must fully match
   `[0-9a-f]{20}\.(png|jpg|gif|webp)` **and** equal an entry of the folder's listing that is a
   `real_file` ≤ 10 MB whose first bytes still match its extension; else 404. Read-only, no
   Range, no directory listing. Headers: `Content-Type` from the fixed table,
   `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox;
   frame-ancestors 'none'`, `Content-Disposition: inline`, `Cross-Origin-Resource-Policy:
   same-origin`, `Cache-Control: private, max-age=86400, immutable`. The page's own CSP
   (`img-src 'self' data:` **[verified]**) already allows it; the CSP constant is not touched.
5. **Draw** (`ctx.image`): `src` is resolved against the page's folder; only a result equal to
   `assets/<name>` with a name of the pattern becomes
   `<img src="{api}/wiki/assets/{name}" alt width height loading="lazy" decoding="async">`
   (`width` attribute from `|300`, 40–1200; CSS `max-width:100%; height:auto`). `http:`,
   `https:`, `data:`, `//…`, a path outside `assets/` → the text `[이미지: alt]`. `<img>` is
   created in exactly one place of the wiki scripts (pinned by `test_static`).
6. The upload is serialised by `wiki.lock` but is **outside `hub.edit`**: images are not read by
   a sync or the warehouse, so pasting works during a sync (reviewer to confirm).
7. Not indexed, not sent to any model, not part of a build. In backups with the rest of
   `wiki/` (test). EXIF is kept (owner question Q3).

---

## 8. Search and navigation

- The tree's search box: titles filter at once in the browser; from 2 characters the server
  search runs after 250 ms and adds `본문에서 찾음` rows (title + excerpt with `mark`); Enter
  opens the first row; Esc clears. `/` focuses it. `#태그` searches the tag.
- `최근`: by file change time, from the listing; nothing is stored.
- `고정`: §2.5.
- Breadcrumbs in the page head; browser back/forward walk the pages (routes
  `#/…/wiki/<seg>/…`, any depth; `index/index` kept).
- No wiki tabs (E9).
- `단축키` dialog (`?`, and in `⋯`): the tables of §3.4 and §4.2.

---

## 9. API

All under `/api/projects/{id}/wiki`, JSON unless said, the existing Guard, errors
`{"error": <Korean>, "code"}`. "gate" = §6.3. `rel` paths use `/`, end in `.md` for pages.

| Route | Body → reply | Maps to | Gate |
|---|---|---|---|
| `GET ` | → today's fields; each page adds `folder`, `aliases`, `tags`, `built`, `changed`; plus `folders:[{path, system}]`, `names`, `ambiguous`, `pinned`, `trash:{count, bytes}`, `limits` | `wiki.pages`, `wiki_fs.tree`, `wiki_links.names` | — |
| `GET /pages/{rel:path}` | → today's fields + `backlinks`, `draft:{at, base}\|null` (the two-segment form of today is the same route; `index/index` kept) | `wiki.detail`, `wiki_links.backlinks` | — |
| `POST /pages/{rel:path}` | `{action, sha, text?, aliases?, tags?}` → `{sha}`; actions of today + `save`, `props` | `wiki.act` | gate |
| `POST /tree/note` | `{folder, title}` → 201 `{path}` | `wiki_fs.new_note` | gate |
| `POST /tree/folder` | `{parent, name}` → 201 `{path}` | `wiki_fs.new_folder` | gate |
| `POST /tree/rename` | `{path, type, title\|name, sha?, links, dry}` → `{path, changed:[{path, title, count}], failed:[]}` | `wiki_fs.rename` + `wiki_links.retarget` | gate, no build |
| `POST /tree/move` | `{path, type, to, sha?, links, dry}` → same | `wiki_fs.move` | gate, no build |
| `POST /tree/duplicate` | `{path}` → 201 `{path}` | `wiki_fs.duplicate` | gate |
| `POST /tree/delete` | `{path, type, sha?}` → `{id}` | `wiki_fs.delete` | gate, no build |
| `POST /pin` | `{path, pinned}` → `{pinned:[…]}` | `wiki_fs.pin` | — |
| `GET /trash` | → `{items:[{id, path, type, title, deleted_at, pages, bytes}], unused:{count, bytes}}` | `wiki_fs.trash` | — |
| `POST /trash/{id}/restore` | → `{path}` | `wiki_fs.restore` | gate, no build |
| `POST /trash/{id}/purge`, `POST /trash/purge`, `POST /trash/unused` | → `{}` | `wiki_fs.purge`, `wiki_assets.sweep` | gate, no build |
| `GET /search?q=&limit=` | → `{results, more}` | `wiki_links.search` | — |
| `GET\|PUT\|DELETE /drafts/{rel:path}` | PUT `{sha, text}`; GET → `{text, base, at}` | `wiki_fs.draft_*` | — |
| `POST /assets` | bytes → 201 `{name, type, width, height, bytes}` | `wiki_assets.store` | lock only |
| `GET /assets/{name}` | → the image | `wiki_assets.opened` | — |

`dry: true` computes `changed` and writes nothing. `{id}` of a trash item must fully match
`\d{8}-\d{6}-[0-9a-f]{6}` and be in the listing.

Errors (status, code, text):

| | | |
|---|---|---|
| 400 | `bad_name` | "이름에 쓸 수 없는 글자가 있거나 비어 있습니다." |
| 400 | `reserved` | "이 이름은 askdb가 씁니다. 다른 이름을 쓰세요." |
| 400 | `too_deep` | "폴더는 세 단계까지 만들 수 있습니다." |
| 400 | `too_long` | "경로가 너무 깁니다. 이름을 줄이세요." |
| 400 | `system` | the two texts of §2.5; "이 폴더는 askdb가 관리합니다." for system folders |
| 404 | `not_found` | "문서를 찾을 수 없습니다." / "폴더를 찾을 수 없습니다." / "그림을 찾을 수 없습니다." |
| 409 | `stale` | "그 사이 문서가 바뀌었습니다. 다시 불러오세요." (existing) |
| 409 | `exists` | "같은 이름의 문서(폴더)가 이미 있습니다." |
| 409 | `busy` | "동기화 중에는 바꿀 수 없습니다." (existing) / the build text of §2.5 |
| 409 | `full` | §6.5 |
| 409 | `locked` | "다른 프로그램이 파일을 쓰고 있어 바꾸지 못했습니다. 잠시 뒤 다시 하세요." (`PermissionError` on Windows) |
| 413 | `too_large` | "그림이 너무 큽니다 (10 MB까지)." |
| 415 | `not_image` | §7 |

Body rules (`web.BODY_RULES`): `POST …/wiki/pages/.+` JSON 256 kB (pattern widened),
`PUT …/wiki/drafts/.+` JSON 256 kB, `POST …/wiki/assets` octets 10 000 001. Everything else the
default 64 kB.

Backup: no code change; `wiki/assets`, `wiki/.trash`, `local/wiki-pins.json`,
`local/wiki-drafts` are inside `TOP_DIRS` **[verified]**; a test pins the round trip.

---

## 10. Tests (pytest; no model, no network)

90 new test functions (about 115 collected cases with the parametrised ones): the suite goes
from 1419 to at least 1509. Each phase records the exact count it leaves.

`tests/test_wiki_fs.py` (35)
names: `test_names_follow_file_name` (param ×6) · `test_reserved_names_are_refused` ·
`test_depth_and_length_limits` · `test_collisions_fold_case_and_nfc` ·
`test_a_case_only_rename_is_allowed`
locating: `test_a_request_cannot_leave_the_wiki` (param ×8: `..`, `%2e%2e`, absolute, drive,
backslash, NUL, `assets/x`, `.trash/x`) · `test_links_and_junctions_are_not_followed` ·
`test_a_linked_folder_on_the_way_is_refused` · `test_only_listed_entries_are_reached`
listing: `test_people_folders_are_listed_after_the_four` ·
`test_an_old_wiki_lists_as_before` · `test_notes_have_kind_note` ·
`test_empty_folders_are_in_the_tree` · `test_newer_sees_a_deep_page`
operations: `test_new_note_and_folder` · `test_new_note_in_a_system_folder_takes_its_kind` ·
`test_no_folder_inside_a_system_folder` · `test_rename_page_keeps_content_and_sets_title` ·
`test_rename_of_a_built_page_keeps_the_file_and_adds_an_alias` ·
`test_rename_refuses_a_taken_name` · `test_move_page_and_folder` ·
`test_a_folder_cannot_move_into_itself` · `test_a_built_page_cannot_leave_its_folder` ·
`test_moving_into_a_system_folder_sets_kind` · `test_duplicate_drops_ownership` ·
`test_system_folders_and_index_cannot_be_changed`
trash: `test_delete_moves_to_trash_and_restore_brings_back` ·
`test_restore_to_a_taken_name_adds_a_suffix` · `test_a_built_page_is_not_deleted` ·
`test_a_tampered_trash_item_cannot_write_outside` · `test_purge_removes_only_the_item` ·
`test_trash_and_assets_are_never_pages`
state: `test_pins_follow_rename_and_delete` · `test_drafts_are_kept_swept_and_private` ·
`test_stale_sha_changes_nothing` (param over rename, move, delete)

`tests/test_wiki_links.py` (21)
`test_scan_finds_links_tags_headings` · `test_scan_skips_code_and_front_matter` ·
`test_scan_is_linear_on_hostile_text` (100 kB of `[[`, time-boxed) ·
`test_names_precedence_path_title_alias_stem` · `test_ambiguous_titles_are_reported` ·
`test_rejected_pages_do_not_resolve` · `test_link_key_folds_space_case_nfc` ·
`test_retarget_wikilinks_on_rename` (param ×4: bare, label, heading, path form) ·
`test_retarget_relative_links_on_move` · `test_retarget_recomputes_a_moved_pages_own_links` ·
`test_retarget_keeps_images_pointing_at_assets` · `test_retarget_leaves_code_alone` ·
`test_retarget_keeps_ownership_of_an_owned_block` · `test_retarget_keeps_reviewed` ·
`test_a_failed_rewrite_is_reported_not_hidden` · `test_backlinks` ·
`test_backlink_excerpts_are_redacted` · `test_search_title_tag_body_order` ·
`test_search_korean_substring_and_nfd_input` · `test_cache_follows_file_changes` ·
`test_dry_run_writes_nothing`

`tests/test_wiki_assets.py` (14)
`test_sniff_accepts_the_four_kinds` (param ×4) · `test_svg_html_and_text_are_refused` ·
`test_the_extension_and_client_type_are_ignored` · `test_dimensions` (param ×4) ·
`test_a_bomb_is_refused_by_its_header` · `test_names_are_content_addressed` ·
`test_caps_one_and_total` · `test_serve_headers` · `test_serve_refuses_unlisted_names` (param:
traversal, other extension, upper case, link) · `test_a_swapped_file_is_not_served` ·
`test_assets_survive_backup_and_restore` · `test_unused_images_go_to_trash_not_away` ·
`test_upload_works_during_a_sync` · `test_assets_are_not_indexed`

`tests/test_wiki.py` additions (12)
`test_save_keeps_ownership_when_only_the_memo_changed` ·
`test_save_inside_the_block_makes_it_a_persons_page` · `test_save_without_markers_drops_ownership`
· `test_save_keeps_reviewed` · `test_edit_action_is_unchanged` · `test_props_change_front_matter_only`
· `test_a_build_never_touches_notes` · `test_a_build_does_not_remove_or_offer_for_notes` ·
`test_notes_are_indexed_as_note_draft_human` · `test_index_md_lists_notes_only_when_there_are_some`
· `test_a_second_build_still_changes_nothing_with_notes` · `test_deleting_a_note_reindexes`

`tests/test_web.py` / `test_wiki.py` web (6)
`test_web_tree_routes` · `test_web_tree_refusals` (sync, build, bad json, sizes) ·
`test_web_deep_page_paths_and_old_two_segment_paths` · `test_web_search_and_backlinks` ·
`test_web_drafts` · `test_two_tabs_do_not_clobber`

`tests/test_static.py` (2 new + lists): the five new files in `SCRIPTS`/`PAGES` and in
`test_the_viewers_open_no_window_and_store_nothing` · `test_the_wiki_draws_images_in_one_place`
(one `h("img"` in the wiki scripts, its `src` from the asset helper) ·
`test_the_wiki_editor_has_no_editable_markup` (no `contenteditable`, no `execCommand`, no
`clipboardData.getData("text/html")`).

Browser rules (IME, history, keys, paste, drag, modes) have no pytest: QA matrix of the work
order §4, run by the reviewer with a browser tool.

---

## 11. Security checklist (reviewer)

1. No request string is joined into a path: `grep` for `/ name`, `joinpath(`, `Path(` in the
   four new Python files; every hit is a listing entry or a `file_name` result.
2. Links, junctions, `..`, absolute, drive, backslash, NUL, device names, trailing dot/space:
   refused at every level, for create, rename, move, delete, restore, serve.
3. Restore validates `item.json`; purge deletes only below `wiki/.trash/<id>` (resolved,
   `is_relative_to`), never follows links.
4. Images: content decides; SVG impossible; pixel bomb refused by header; name from the hash;
   serve re-checks; headers of §7.4; no Range; `<img>` only for the asset pattern.
5. Nothing remote: no link is clickable, no remote image, no `window.open`, no fetch outside
   `/api`.
6. sha on every page mutation; lock on every write; gate order as today.
7. The model: no new path by which model text reaches a file; `clean()` untouched; notes are
   never build input (the wiki is not its own input **[existing test]**).
8. Regexes bounded (no nested unbounded repeats), inputs capped before scanning.
9. Drafts and pins in `local/` (0600 like the rest), never in browser storage; excerpts redacted.
10. CSP constant unchanged; `test_static` green; no inline style, no markup injection.

## 12. Accessibility checklist

Tree: roles, roving tab stop, all keys of §4.2, state said by chip word (not colour), counts in
the accessible name. Toolbar: `role="toolbar"`, labels, pressed state (`aria-pressed`) where a
format is on. Textarea: label = "〈제목〉 문서 내용", described by the hint line; Tab never
traps (§3.4). Completion: listbox pattern with `aria-activedescendant`. Dialogs: the existing
`openDialog` (focus trap, Esc, return focus). Drag has a non-drag path (`옮기기…`). Live
regions: save state, moves, upload result (`polite`); conflicts and errors as callouts with
focus moved to them. Images: `alt` from the text; an empty alt is flagged in `편집` ("대체 글이
없는 그림 n개"). Targets ≥ 44 in app mode, 24 minimum on desktop. Contrast from tokens (ui
§2.5); `.wk-link.broken` and the caret-block mark ≥ 3:1. Reduced motion: no smooth scroll, no
transitions. Forced colours: selection, drop target and broken link by outline/underline
style, not fill. 200 % zoom at 390: no horizontal page scroll. Lighthouse a11y 100 on
tree + reader, editor, trash dialog, in both themes.

## 13. Unverified (a company PC decides)

| # | Check |
|---|---|
| W-IME | Microsoft 한글 입력기 in the Edge app window: list continuation, Ctrl+B/I mid-word, undo across a composition, `[[` completion while composing, toolbar click during composition |
| W-FS | Windows: rename/move/delete while the file is open in another program or scanned by antivirus (`locked`), in a OneDrive/network folder, with junctions; case-only rename on NTFS; path length near 240 |
| W-CLIP | Screenshot paste (Win+Shift+S), image copy from a browser and from an Office app; grid paste from Excel/한셀 (tabs, quoted cells); drop from Explorer |
| W-KEY | Ctrl+E, Ctrl+K, Ctrl+S, Ctrl+Shift+7/8/9, Ctrl+Alt+1–3 not eaten by Edge, the IME or a company tool |
| W-EXE | The repacked executable serves the five new static files (`static/*` is packaged **[verified `pyproject.toml`]**, the exe build is not) |
| W-A11Y | NVDA + Edge: tree, toolbar, completion, dialogs; Windows High Contrast |
| W-PERF | 2000 pages / 500 MB of images on the office disk: listing < 300 ms warm, search < 500 ms, typing latency in a 60 000-char page with `나란히` |
| W-DPI | Images and the caret-anchored list at 125–200 % scaling |
| W-MODEL | The analyst's use of `note` pages (draft as assumption, 확정 as fact) with the company model |

## 14. Later (not in 0.10)

Graph view · unlinked mentions · footnotes · slash menu · `![[embeds]]` · wiki pages as tabs ·
HTML-table paste · clickable external links (with the confirm of answers) · EXIF removal ·
page history/versions · templates · merge view for conflicts (today: overwrite or reload).

## 15. Owner questions (defaults hold until answered)

- **Q1** Permanent delete exists only as `완전히 지우기` / `휴지통 비우기` after a confirm.
  Default: yes. (No: the trash only grows; the buttons are dropped.)
- **Q2** A new note is `작성 중` and the analyst treats it as an assumption until `확정`.
  Default: yes. (Alternative: notes are `확정` when saved.)
- **Q3** EXIF (which may hold a place) stays in pasted photos; they never leave the project
  except in a backup. Default: keep.
- **Q4** Web addresses in wiki pages stay plain text. Default: yes.
- **Q5** Limits: 10 MB an image, 500 MB of images. Default: as written.
