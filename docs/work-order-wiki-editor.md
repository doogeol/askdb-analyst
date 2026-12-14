# Work order: the wiki as an editor (from `docs/design-wiki-editor.md`, 2026-12-12)

"The design" = `docs/design-wiki-editor.md`, `§n` = its sections. Base: branch `wiki-v10`
(cut from `ui-v09`), clean, suite green at **1419**. Roles: Sonnet implements one phase, Opus
reviews and merges, a fresh reviewer runs the browser matrix (§4). Implement exactly the
design; where neither document decides, stop and ask the reviewer. Owner questions Q1–Q5
(design §15): the defaults hold until answered. Never push.

## 0. Rules for every phase

- `.venv/bin/python -m pytest -q` green before and after, the whole suite. No existing test is
  deleted or weakened. `tests/test_static.py` changes only by adding the new file names and the
  two new tests of design §10.
- **Unchanged, byte for byte**: the page format, the marker lines, `auto_sha`/`block_sha`,
  `wiki.clean`, `write_pages`, `write_index`'s output for a wiki without notes, the `edit`
  action, the replies of the existing routes for existing requests, `HOW_TO`, the CSP constant.
  `wiki_build.py`, `backup.py`, `model.py` are not edited by anyone in this order.
- Strict CSP. DOM only through `h()`; no `innerHTML` family, `DOMParser`, `execCommand`,
  `contenteditable`, `.cssText`, `style:` attribute, `<style>`; positions through
  `element.style.setProperty` or single CSSOM properties as `models.js` does. No `localStorage`
  or `sessionStorage` in any wiki script. No `window.open`. No request outside `/api` and
  `/static`. Iframes: none.
- No new dependency, nothing installed, nothing vendored. Python: stdlib + what is imported
  today. JS: vanilla ES modules, file names `\w+\.js`.
- Korean UI text exactly as the design writes it; no vendor or model name anywhere (UI, tests,
  comments, sample data).
- Tokens of `docs/design-ui-v09.md` §2 only: no literal hex, control height or `ms` in the
  style sheets (exception: `1px` lines). Icons are sprite symbols; no emoji, no text glyph.
- Every path from a request goes through `wiki_fs.locate` (design §2.3). A new call that joins a
  request string into a path is a review failure, whatever it validates first.
- Every write to a page takes `wiki.lock` and, from the web, the gate of design §6.3.
- Every new rule has a test named in design §10 (or a row of §4 here when it is a browser rule).
- A phase ends with: suite count, `git diff --stat`, the screenshots of §4 it owns, and a list
  of what it could not verify.

## 1. Order

```
W1 tree + API ──► W2 images ──► W3 editor ──► W4 links ──► W5 polish + QA
   (server, then the tree UI)      (needs W1 save, W2 upload)   (needs W3 preview)
```

Each phase is releasable: after W1 the wiki has folders and notes with the old textarea; after
W2 nothing visible changes but the route exists; after W3 the editor; after W4 links.

## 2. Phases

### W1 — folders, notes, trash (design §2, §6.1–6.3, §9)

Files: new `askdb/wiki_fs.py`, `askdb/web_wiki_tree.py`, `askdb/static/wikitree.js`,
`askdb/static/wikiedit.css`, `tests/test_wiki_fs.py`; changed `askdb/wiki.py`,
`askdb/web_wiki.py`, `askdb/web.py` (route list, `BODY_RULES`), `askdb/static/wiki.js`,
`askdb/static/wiki.css`, `askdb/static/index.html` (link, symbols), `askdb/static/app.js`
(wiki route of any depth only), `tests/test_static.py` (names), `tests/test_wiki.py` (the 12
additions of design §10).

Steps, each green on its own:
1. `wiki.py`: listing of any depth, `kind` `note`, `find(rel)`, `newer`, `target_of`,
   `HEADINGS`, actions `save` and `props`. Run the old suite first: nothing may change for a
   wiki with only the four folders (`test_an_old_wiki_lists_as_before`).
2. `wiki_fs.py`: names, `locate`, `tree`, the operations of design §2.5 **without** link
   rewriting (`links` is accepted and ignored until W4; `changed` is `[]`), trash, pins. Drafts
   wait for W3.
3. `web_wiki_tree.py` + the path route in `web_wiki.py`.
4. `wikitree.js`: the tree (design §4.2) with menus, the dialogs, drag, the `휴지통` dialog
   without `쓰지 않는 그림` (W2); `wiki.js`: breadcrumb, `작성 중` chip, `최근`, `고정`, empty
   states. The textarea of today stays as the editor, now sending `save`.

Acceptance:
- All of design §10 `test_wiki_fs.py` except `test_drafts_…`; the 12 `test_wiki.py` additions;
  `test_web_tree_routes`, `test_web_tree_refusals`,
  `test_web_deep_page_paths_and_old_two_segment_paths`, `test_two_tabs_do_not_clobber`.
- Old page URLs (`#/…/wiki/terms/순매출`, `index/index`) still open.
- A build before and after creating, renaming and deleting notes changes no note and no byte
  of the four folders beyond what it would have changed anyway.
- Keyboard only: create a folder and a note, rename with F2, move with `옮기기…`, delete, undo
  from the toast, restore from `휴지통`.

Sonnet from the spec alone: steps 2–4. **Needs Opus review line by line**: step 1 (it touches
the listing every build and sync uses), `locate`, restore/purge, the gate order in the routes.

### W2 — images (design §7, §6.5–6.6)

Files: new `askdb/wiki_assets.py`, `tests/test_wiki_assets.py`; changed
`askdb/web_wiki_tree.py`, `askdb/web.py` (one body rule; per-response headers of design §7.4 —
look at how `Guard` adds `HEADERS` and how `PREVIEW_HEADERS` replaces them), `wikitree.js`
(`쓰지 않는 그림 n개 정리`).

Acceptance: all 14 tests of `test_wiki_assets.py`; a `curl` of an asset shows every header of
§7.4 and no second CSP header; `backup.py` untouched and the round-trip test green.

Sonnet from the spec alone: store, caps, sweep, routes. **Needs review**: the four header
parsers (sizes from untrusted bytes: bounds on every read, no loop without a limit), the
serving path, the header merge, the decision that upload is outside `hub.edit`.

### W3 — the editor (design §3, §4.1, §4.3, §4.5 minus links/tags, §6.4)

Files: new `askdb/static/wikiedit.js`, `askdb/static/wikitable.js`,
`askdb/static/wikiview.js` (render context: images, callouts, `==mark==`, block lines, outline;
the info pane with `목차` and `속성`); changed `askdb/static/markdown.js` (opt-in dialect:
`line`, image `src`/`width`, callout, `mark`; **no** wikilink or tag yet), `wiki.js` (modes,
head, foot, guards), `wikiedit.css`, `wiki.css`, `wiki_fs.py` + `web_wiki_tree.py` (drafts),
`tests/test_static.py` (the two new tests), `tests/test_wiki_fs.py` (`test_drafts_…`),
`tests/test_wiki.py` (`test_web_drafts`).

Build in this order and stop after each for a look in the browser:
1. `apply(op)` + history + the IME rules of design §3.3 (nothing else until QA rows E1–E6 pass).
2. Toolbar and keys (§3.4). 3. Modes and preview with the caret mark (§3.7).
4. Paste and drop of images (W2 route) and grids (§3.5). 5. Table dialog (§3.6).
6. Save, conflict, sync wait, unsaved guard, server drafts (§6.2–6.4, §4.6). 7. Info pane.

Acceptance: QA rows E1–E24 of §4; answers render exactly as before (screenshots A1–A4 of §4
identical before/after); `test_the_wiki_draws_images_in_one_place`,
`test_the_wiki_editor_has_no_editable_markup`, `test_drafts_are_kept_swept_and_private`,
`test_web_drafts`.

Sonnet from the spec alone: toolbar, table dialog, modes, info pane, drafts, styles.
**Needs review**: step 1 (the reviewer types Korean in it before anything is built on top),
every edit to `markdown.js` (shared with answers; the diff must add branches behind the option
or the hooks only), the unsaved guard, the conflict flow (`내 글로 덮어쓰기` re-reads the sha and
asks once).

### W4 — links, backlinks, search (design §5, §4.4 backlinks, §4.5 links and tags, §8)

Files: new `askdb/wiki_links.py`, `tests/test_wiki_links.py`; changed `wiki_fs.py` (rename/move
now call `retarget`; `dry`), `web_wiki_tree.py` (`search`; `names` in the listing; `backlinks`
in the detail), `web_wiki.py`, `markdown.js` (wikilink in `parseInline`, tag post-pass),
`wikiview.js` (`ctx.wikilink`, `ctx.tag`, backlinks), `wikiedit.js` (completion, Ctrl+K),
`wikitree.js` (rename/move preview dialog, body-search rows), `wiki.js` (relative `.md` links of
any depth replace `PAGE_LINK`).

Acceptance: all 21 tests of `test_wiki_links.py`; `test_web_search_and_backlinks`; QA rows
L1–L12; renaming a page that an AI-owned page links to leaves that page `AI 초안` and the next
build reports it `unchanged` (covered by `test_retarget_keeps_ownership_of_an_owned_block` plus
one build in the test).

Sonnet from the spec alone: search, backlinks, completion UI, dialogs. **Needs review**:
`retarget` (pure function — review its test table before its code), the `auto_sha`
recomputation (the only place outside `write_pages`/`act` that writes it), the regexes
(bounded), the `parseInline` change.

### W5 — polish, accessibility, QA matrix (design §4.6, §12, §13)

Files: `wikiedit.css`, `wiki.css`, the four wiki scripts (fixes only), `README.md` (one
section "위키 편집": folders, images, links, trash, limits, what is and is not sent to a model).
No server change except fixes found by QA, each with a test.

Acceptance: the whole matrix of §4 in both themes, both modes, widths 1440/1024/768/390;
Lighthouse accessibility 100 on tree + reader, editor, trash dialog; reduced motion and forced
colours rows; 200 % zoom at 390; the security checklist of design §11 signed by the reviewer
item by item; the unverified table of design §13 copied into the release note with a result or
"unverified" per row.

## 3. If over budget, cut in this order (first to go first)

1. `쓰지 않는 그림 정리` and `휴지통 비우기` (keep trash, restore, single purge).
2. Table grid dialog (keep `표` template and grid paste).
3. Proportional scroll sync (keep the caret mark).
4. `#태그`, `==강조==`, callouts.
5. Drag in the tree (keep `옮기기…`).
6. `고정` and `최근`.
7. Server drafts (keep in-memory text and the leave guard).
8. Body search (keep the title filter).
9. `나란히` (keep `읽기`/`편집`).

Never cut: `locate` and its tests, sha checks, trash instead of delete, image sniffing and the
serving headers, the IME rules, the keyboard paths, link rewrite on rename (without it W4's
rename breaks links: ship W4 whole or not at all), the build-never-touches-notes tests.

## 4. Browser QA matrix (reviewer with a browser tool; a row passes in light and dark)

| # | Do | Pass means |
|---|---|---|
| T1 | New folder `영업 자료`, note `3분기 회의` in it | `wiki/영업_자료/3분기_회의.md`, tree shows the titles as typed |
| T2 | Same title again in the same folder | 409 text shown in the dialog, nothing made |
| T3 | F2 on a note, on a person's folder, on `용어` | first two rename; `용어` has no rename |
| T4 | Drag a note onto a folder; onto itself; a built page out of `용어` | moved with toast + `되돌리기`; refused silently; refused with the text of §2.5 |
| T5 | Delete a folder with three notes; `되돌리기`; delete again; restore from `휴지통` | all three back both times, same paths |
| T6 | Two windows: rename in one, save an edit of the same page in the other | the save gets the conflict bar, the typed text is still there |
| T7 | Start a sync, then create a note | "동기화 중에는 바꿀 수 없습니다." and nothing made |
| T8 | Start a build, then rename/delete; then create a note | refused with the build text; the note is made |
| T9 | Tree with the keyboard only (design §4.2 keys), and with a screen reader's tree commands | every row reachable, level and state announced |
| T10 | 390: every tree action through `⋯` | no drag needed, targets ≥ 44 |
| E1 | Type Korean fast, with Backspace mid-syllable, in `편집` and `나란히` | no lost, doubled or split syllable |
| E2 | Ctrl+B in the middle of composing a syllable | the syllable is committed whole, then bold applies (or nothing) — never a broken jamo |
| E3 | Enter at the end of `- 항목` while composing the last syllable; then Enter again | first Enter commits, second makes `- ` |
| E4 | Type a paragraph, bold a word by button, paste a line, then Ctrl+Z ×n and Ctrl+Y ×n | every step undone and redone in order; caret where it was |
| E5 | Context menu → 실행 취소 | same as Ctrl+Z |
| E6 | Toolbar button clicked during composition | applied after the syllable commits; focus never leaves the textarea |
| E7 | Each toolbar button with and without a selection; each key of design §3.4 | as the table says; Ctrl+B does not toggle the sidebar while in the editor, and does outside |
| E8 | Tab in a paragraph; Tab on a list line; Esc then Tab | focus moves; indent; focus moves |
| E9 | Empty list item + Enter; numbered list continues 9 → 10 | list ends; `10. ` |
| E10 | Paste a screenshot; drop two PNGs; drop a `.svg` and a `.pdf` | placeholders then images; toast for the refused two; undo removes one image per step |
| E11 | Paste a 3×4 range from a spreadsheet; Ctrl+Z | table; plain text |
| E12 | `표` in an empty line; again inside that table; add a row and a column, set 오른쪽, 적용 | 3×2 template; grid opens with the cells; the lines are replaced, one undo step |
| E13 | `나란히`: move the caret through a long page; click preview blocks | the block is marked and in view; the caret jumps to the line |
| E14 | Tick a task box in the preview | `[ ]` ⇄ `[x]` in the source, undoable |
| E15 | AI draft: type only under `## 메모`, save | chip stays `AI 초안`; hint said so |
| E16 | AI draft: change a word between the markers, save | chip `직접 쓴 문서`; hint said so before saving |
| E17 | Edit, switch to 질문 and back; edit, click another page | text still there; the three-button dialog |
| E18 | Edit, wait 6 s, kill the tab, reopen | "저장하지 않은 글이 있습니다" with both buttons working |
| E19 | Save during a sync | the wait line; saved by itself when the sync ends |
| E20 | `![x](https://example.invalid/a.png)`, `<img src=…>`, `<script>` in a note | text only; the network tab shows no request |
| E21 | A 60 000-character page in `나란히` | typing stays responsive (no visible lag on the reviewer's machine; company PC: W-PERF) |
| E22 | 1024 with the rail; 1440; 1920 | `나란히` disabled with its tip; split; split + docked info |
| E23 | 390: edit, toolbar scroll, save, `정보` sheet | no horizontal page scroll, keyboard does not hide the caret line |
| E24 | Reduced motion; forced colours; 200 % zoom | no smooth scroll; selection, drop target, broken link visible; nothing clipped |
| L1 | Type `[[순` | list at the caret, ↑/↓/Enter/Tab/Esc work, accepted text ends with `]]` |
| L2 | `[[` while composing Korean | the list follows the syllables; Enter that commits does not accept |
| L3 | Two pages with the same title | completion inserts the path form with the title as label |
| L4 | `[[없는 문서]]` | broken style; click offers `새 노트 만들기` |
| L5 | Rename a page three others link to | preview lists the three with counts; after: all links work, the AI one is still `AI 초안` |
| L6 | Move a note with an image and a relative link to a deeper folder | image shows, link works |
| L7 | Uncheck `링크도 함께 고치기`, rename | links broken and shown as broken |
| L8 | Backlinks of a page; click one | list with excerpts; opens the source page |
| L9 | Search a word that is only in a body; a `#태그`; Korean typed on a Mac (NFD) | `본문에서 찾음` rows; tag rows; found |
| L10 | Outline with headings 1–4, live while typing | follows; click scrolls and moves the caret |
| L11 | `[[a\|b]]` inside a table | one cell, link drawn |
| L12 | Browser back/forward across five pages, one of them in a three-level folder | each returns; the tree selection follows |
| A1–A4 | 질문: an answer with a table, code, a list with task items, an image line and evidence numbers — before W3 and after W4 | pixel-identical |

Screenshots, named `wiki10-<row>-<width>-<theme>.png`: T1, T5, E10, E12, E13, E16, E22, E23,
L1, L5, L8 at 1440 and 390 (where the row exists), both themes.

## 5. Company PC (after W5; results go into the release note)

The rows of design §13 (W-IME, W-FS, W-CLIP, W-KEY, W-EXE, W-A11Y, W-PERF, W-DPI, W-MODEL).
W-IME and W-FS decide the release: a failure in either holds 0.10. A row not run stays
**unverified** in the note; nothing unverified is described as working.
