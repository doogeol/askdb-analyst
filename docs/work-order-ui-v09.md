# Work order: askdb UI 0.9 "Hanji+" (from `docs/design-ui-v09.md`, 2026-12-12)

"The design" = `docs/design-ui-v09.md`, `§n` = its sections. Visual bar = the B mockups in
`ui-directions/` (`direction-b-*.png`, `b/*.html`) as amended by design §0. Base: branch `v07`,
clean, full suite green. Roles: Sonnet implements one task, Opus reviews and merges, a fresh
reviewer does the design critique (§5). Implement exactly the design; where neither document
decides, stop and ask the reviewer. Owner decisions Q1–Q6 (design §13.4) are answered before
T1; until then the design's defaults hold.

## 0. Rules for every task

- Touch **only the files the task owns**. A needed change in another task's file is a note to
  the reviewer, not an edit.
- `.venv/bin/python -m pytest -q` stays green, the whole suite, before and after. No test is
  deleted or weakened; `tests/test_static.py` changes only as T0 says.
- **No functional change.** Same routes, same requests, same stored keys (`askdb.mode`,
  `askdb.theme`, `askdb.ui`), same element ids, same `data-key` hooks, same Korean strings that
  tests pin (`"Markdown 복사"`, `"여기까지 복사"`, `"대화 전체 복사"`, `"엑셀로 내보내기"`,
  `"엑셀"`, …). Server files (`askdb/*.py`) are not edited by anyone in this order.
- Strict CSP unchanged. DOM only through `h()`/`createElement`; **no** `innerHTML` family, no
  `setAttribute("style"…)`, no `.cssText`, no `style:` attribute, no `<style>`, no inline
  `style=` (custom properties through `element.style.setProperty` only where one exists today).
- No external request, no web font, no `@import`, no `url(` in CSS, no new `localStorage` use
  outside `app.js`, `iframe` only sandboxed, nothing autoplays.
- No vendor or model logo, brand colour or brand name in UI text, examples, comments or test
  data ("모델 가", "연결 이름").
- No emoji and no text glyph as an icon; icons are symbols of the sprite in `index.html`.
- Colours, sizes, radii, durations and z-index only through tokens of design §2. A literal hex,
  px height of a control, or `ms` in a view style sheet is a review failure (exceptions: `1px`
  lines, `.paper` slide palette, `cqw` slide geometry).
- Every state of design §4 (hover, active, focus-visible, disabled, loading, error) exists for
  every control the task touches, in both themes and both modes.
- Each task ends with: suite result, the screenshots listed for it (§4 names), and a list of
  anything not verified.

## 1. Order

```
T0 split+tokens ─► T1 components ─► ∥ G1 shell   G2 chat   G3 자료   G4 위키·기준·SQL·설정 ─► T5 cross-cutting
      │                                                                                           │
      └─ QA-W1 (company PC, fonts)                      QA-M (matrix) ─► QA-A (accessibility) ─► QA-D (critique) ─► QA-W2 ─► release
```

P1 = T0 + T1 (releasable alone: all screens get the new colour, type and proportion with no
markup change). P2 = G1–G4. P3 = T5.

| Task | Owns (nobody else edits these while it runs) |
|---|---|
| **T0** split and tokens (one person, first) | `askdb/static/app.css`, `index.html` (links only), `tests/test_static.py`; creates `shell.css`, `sources.css`, `views.css` |
| **T1** base components (one person, after T0) | `app.css`, `ui.js`, `index.html` (sprite only), `code.js` |
| **G1** shell | `shell.css`, `index.html`, `app.js`, `explorer.css`, `explorer.js`, `tabs.css`, `tabs.js` |
| **G2** chat | `chat.css`, `cite.css`, `show.css`, `ask.js`, `cite.js`, `show.js`, `markdown.js`, `chart.js`, `slides.js` |
| **G3** 자료 | `sources.css`, `files.css`, `diff.css`, `sources.js`, `upload.js`, `files.js`, `diff.js` |
| **G4** 위키·기준·SQL·설정 | `wiki.css`, `evals.css`, `views.css`, `wiki.js`, `evals.js`, `review.js`, `sql.js`, `settings.js` |
| **T5** cross-cutting (one person, last) | `app.css` (print, forced colours, density blocks), plus single-purpose edits listed in T5 |

G1–G4 have disjoint files and run at the same time. Merge order: G1, G3, G4, G2 (G2 last: it
depends on the model/effort/stop controls that are built separately on `v07`; see G2). After
T1, a change to `app.css` or `ui.js` goes through the T1 owner as a follow-up (`T1b`), never
from inside a group.

Shared seams (decided here so groups do not collide):

- The diff block and numbered lines inside an answer are styled by `diff.css` and `app.css`
  (G3, T1); G2 only places them. The source panel `#srcpanel` belongs to `files.css`/`files.js`
  (G3); the 근거 section and markers to G2. The panel's "이 근거를 쓴 문장" block is built by G3
  from data G2 passes through the existing open call (reviewer wires the one argument).
- `data-view` and `data-density` on the root are set by G1; other groups only read them in CSS.
- The popover/listbox helper of `ui.js` (T1) is the only way to build the scope, model and
  effort pickers.

## 2. Tasks

### T0 — split and tokens

1. **Pure move** (no rule changes, one commit): from `app.css` cut the shell rules (shell, app
   mode shell, drawer, welcome and guide) into `shell.css`; the 자료 rules (sources, categories,
   bundles, upload) into `sources.css`; 기준, SQL, 설정 into `views.css`. `app.css` keeps tokens,
   base, components, dialog/menu/tooltip/toast, the session page (`solo`), the reduced-motion
   and forced-colours lines. Add the three `<link>`s to `index.html` after `app.css` in the
   order `shell`, then the existing ones, then `sources`, `views` (cascade order must equal
   today's source order: check by diffing computed styles, below). `test_static.py`: add the
   three names to `PAGES`; nothing else.
   Acceptance: suite green; computed style of 40 sampled elements (script in the report) is
   identical before and after on 질문, 자료, 설정 in both modes; the signed-out page is unchanged.
2. **Tokens** (second commit): replace the three token blocks with design §2 (light, dark, the
   `prefers-color-scheme` copy; identical dark values in both dark blocks). Keep every existing
   name (design §13.1); remove `--rail*` (replace their uses in `shell.css` by the mapped
   tokens); add the new tokens; keep the exact text
   `--diff-add:var(--good-soft);--diff-del:var(--crit-soft)`. Replace literal `#fff` on filled
   buttons/steps by `var(--on-accent)`, every `outline:… var(--accent)` by `var(--focus)`.
   Do not touch sizes inside rules yet, except: body font, `--f-*` values, `--lh-code` and the
   literal `19px` rows (`.lb-code`, `diff.css` is G3: leave a note), `.t-c` italic removed.
   Acceptance: suite green; a script in `tests/` is **not** added, but the report includes the
   contrast table recomputed from the committed values (design §2.5, all pairs pass); no hex
   outside the token blocks and `.paper`; screenshots `p1-*` of §4 for 질문, 자료, 비교, 설정 in
   both themes at 1440 and 390 show no broken layout (overflow, clipped text, invisible edge).
3. Hand the P1 build to **QA-W1** (§6) before T1 starts sizing work.

### T1 — base components

`app.css` and `ui.js` to design §4 and §2.7–2.8: buttons (incl. `.ink`), inputs, switch,
segment, chips and badges, callout (+ consent block), table, code box, numbered lines, progress,
spinner, skeleton, empty state, menu, popover/listbox helper (new export in `ui.js`: anchor,
items, optional search, single selection, sheet in app mode, ARIA of design §5.9), tooltip,
toast, dialog, sheet, stepper head, height tokens with the app-mode and compact overrides set
**once** on `:root[data-mode=app]` / `:root[data-density=compact]`, motion tokens and the
reduced-motion block, z-index tokens. `index.html`: add the symbols of design §2.7; `details`
chevrons use the symbol. `code.js`: class names only if a token class changes.
Acceptance: a component sheet is reachable by the reviewer through `tests/make_showcase.py`
(not edited; the reviewer runs it) or by the screens themselves; every component shows all six
states in both themes; menu and listbox pass the keyboard list of design §4.7/§5.9; focus ring
visible on every surface; no control changes size between states; suite green.

### G1 — shell (design §3, §5.1, §8 bars)

Grid shell with sidebar/rail, project switcher (avatar, name, meta, `개인` chip slot), nav with
labels and badges, explorer restyle (rows, indent guides, search toggle, states of §2.4),
status foot (`#theme` moved there), collapse/expand and auto rail by view, `data-view`,
`data-density`, splitter limits 216–400, `defaultWidth` 264/232, tab strip (anatomy, stop
button, stopped state, overflow, list menu), running menu with `모두 중지`, app bars (heading
52, tab bar 56, drawer, tab sheet). Explorer shown on every desktop view.
Acceptance: `test_tabs.py`, `test_chats.py`, `test_static.py` green untouched; tree and tablist
keyboard patterns of design §10; no layout shift when switching views (sidebar width constant);
at 1366×768 ≥ 9 conversation rows visible; sidebar width change does not reflow the thread
text more than once (one transition); rail tooltips name every icon; screenshots `shell-*`.

### G2 — chat (design §5, §8 thread)

Turn anatomy (question heading, `data-long`, meta line, rules, footer with model and effort
facts), prose, table without card + foot buttons, chart (caption, markers, end labels), media,
link cards (outside-address warning), preview, deck bar, citation markers and 근거 rows,
`진행` block, queued/failed/stopped rows, empty conversation, composer (tray, textarea, control
row: attach, scope chip moved here, model chip + picker, effort chip + picker, send/stop,
`대기열에 추가`, note line), drop overlay, `content-visibility` on turns, scroll-follow and the
`새 답 ↓` pill, bleed (§3.3).
Dependency: the model picker, effort picker and stop behaviour are **built separately on `v07`
in the current CSS**. G2 starts after that work is merged, **restyles and re-places** those
controls to design §5.9 and changes none of their requests or state logic; if they are not
merged yet, G2 delivers everything else and leaves the control row with attach, scope and send.
Acceptance: `test_cite.py`, `test_show.py`, `test_attach.py`, `test_scope.py`, `test_svg.py`,
`test_static.py` green untouched; pickers pass the keyboard and ARIA lists of §5.9 (listbox,
menuitemradio, typeahead, `Esc`, focus return); `Esc` stops only under the stated conditions and
never during IME composition; the control row keeps its height and item positions when the
model changes (effort chip disables, never disappears); every answer's footer names model and
effort; streaming never moves text above the insertion point; screenshots `chat-*`.

### G3 — 자료 (design §6.2, §6.3, §5.7, §4.6 diff)

등록 (page title block, sync line, category pane, two-line rows, state chips, add dialog as a
kind list, upload zone and job rows, automatic sync card and history), 파일 (tree, viewer),
비교 (summary first, form row, file list, diff drawing with `--lh-code`, `--diff-*-word`
replacing `color-mix`), source panel (docked/over rules, splitter, stale strip, sentences
block), diff block in answers.
Acceptance: `test_files.py`, `test_diffs.py`, `test_uploads.py`, `test_categories.py`,
`test_autosync.py`, `test_media.py` green untouched; a 200-character Windows path and a UNC
path wrap without overflow; split diff panes scroll together; cited range lands at one third of
the panel; panel docks at ≥ 1360 and floats below without covering the composer's send button;
screenshots `src-*`.

### G4 — 위키, 기준, SQL, 설정 (design §6.4–6.7)

위키 (list pane, page, draft strip, evidence rows, foot bar, editor, build dialog and running
card), 정의 검수, 답변 평가 (history rows, patterned bar, matrix cells, running card, detail
dialog), SQL (pane, editor, result), 설정 (sections, in-page index, connection option cards and
test steps, 답변 with the citations switch and default model/effort, automatic sync, backup and
restore list, 화면 incl. 밀도, danger zone), welcome and restore live in `shell.css`/`app.js`
(G1) — G4 does **not** touch them.
Acceptance: `test_wiki.py`, `test_evals.py`, `test_backup.py`, `test_autosync.py`,
`test_backends.py` green untouched; the unsaved-changes bar never covers a field with focus;
evaluation bar readable in forced colours; screenshots `wiki-*`, `eval-*`, `set-*`.

### T5 — cross-cutting (P3)

Print style sheet and `이 답 인쇄` (the one `ask.js` hook: reviewer merges after G2), forced
colours and `prefers-contrast` blocks (design §9.2), compact density values, scrollbar rules,
`prefers-reduced-motion` audit over all sheets, removal of dead rules left by the groups (report
the list), CSS size budget (≤ 90 KB total).
Acceptance: print preview of a 5-turn conversation with table, chart, diff and 근거 on A4:
nothing clipped, heads repeat, markers as `[n]`; Windows High Contrast (two themes): every state
of design §2.4 and diff add/remove distinguishable; compact density changes no layout structure.

## 3. Acceptance, common to every task (reviewer's checklist)

1. Suite green; `git diff --stat` shows only owned files.
2. `grep` over `askdb/static`: no hex outside token blocks and `.paper`; no `innerHTML|outerHTML|
   insertAdjacentHTML|cssText`; no `style=`; no `http://|https://` in CSS or `index.html`; no
   `@import|url(`; no brand name.
3. Visual checklist against the design, per touched screen: left edge single; type sizes from
   the scale only; control heights from tokens; icon ÷ height ratio of §2.7; spacing on the 4 px
   grid; one primary button per view; no card where the design says none; state = glyph + word.
4. Both themes; both modes; widths 1440, 1024, 768, 390; no horizontal page scroll; no clipped
   Korean text at 200 % zoom on the touched screen.
5. Keyboard: Tab order as design §10.5; every control operable; focus ring visible; `Esc`
   order respected.
6. No console error or CSP violation in the browser during the screenshots.
7. Before/after screenshots attached with the names of §4.

## 4. Browser QA matrix (QA-M, after G1–G4 merge; a fresh Sonnet with a browser tool)

Run the app with the showcase data (`tests/make_showcase.py`). Screenshots are named
`{screen}-{state}-{width}-{theme}.png` into the QA folder the reviewer names. Widths: **1440,
1024, 768, 390**. Themes: **light, dark**. Every cell of screens × widths × themes is captured
for the default state; the other states are captured at 1440 light and 390 dark unless marked
"all".

| Screen | States |
|---|---|
| Welcome | first run · backups listed · restore dialog steps · restoring · restored · error (newer format) |
| Shell | sidebar open · rail · auto rail on 위키 at 1024 · drawer (390/768) · project menu · running menu with `모두 중지` · connection lost banner |
| Tabs | idle · queued · answering (with time and bar) · new answer · failed · stopped · 12 tabs (overflow) · drag mark · tab sheet (390) (all widths for the first six) |
| Explorer | tree with folders and pins · search results · rename · empty · drop target · move dialog |
| Chat: turn | short question · long/pasted question folded · multi-turn (5) · single number · Markdown (headings, lists, quote, task list, inline code) · code block (wrapped, expanded) · table (few columns; 12 columns with bleed at 1440 and scroll at 390; foot with 복사/CSV/엑셀) · chart (2, 4, 8 series) · diff block (split, unified, guessed with warning) · photo, video, failed media, zoom dialog · link cards (inside, outside address) · SVG/HTML preview, rejected SVG · deck |
| Chat: evidence | markers in text · 근거 rows (table, code, document, web) · row hit state · unused references fold · citations switched off · source panel docked (1440) / over (1024) / sheet (768) / full (390) · stale source |
| Chat: progress | answering (steps, expected time) · over time · queued · failed with detail · stopped with partial answer · sync blocks sending · AI not connected |
| Chat: composer | empty · typing 8 lines · attachments (uploading, ready, failed) · scope narrowed · diff chip · model picker (open, search, loading, error, single model, unavailable model) · effort menu (open, unsupported model, connection without effort) · stop (idle → stopping → stopped) · queue button · narrow collapse of chip labels (768, 390 all) |
| Chat: menus | turn menu · view menu · copy fallback dialog · toast after copy · print preview |
| 자료 | list with all state chips · empty with guide · sync running · sync failed · add dialog (each kind) · upload (drop, staged, refused, job) · categories (tree, picker dialog, narrow select) · automatic sync card and history · skipped items table |
| 파일 | tree · text file with cited range · table file · empty · too large · 390 list → file |
| 비교 | form empty · result (split, unified) · summary present · no difference · error · 390 stacked |
| 위키 | empty · building · list with drafts · page draft · page confirmed · editing · build dialog · evidence in panel · 390 list → page |
| 기준 | 정의 검수 list · 답변 평가 (history, matrix, running, detail dialog, form dialog) |
| SQL | schema pane · result · error · 390 with table sheet |
| 설정 | each section · connection test running / passed / failed · unsaved bar · backup list · danger confirm |
| Feedback | dialog · confirm (danger) · sheet · menu · tooltip · toast (1 and 3 stacked) · empty · error callout · skeleton |

For each capture the tester records: horizontal overflow (must be none), clipped or overlapping
text, a control under 44 px at 768/390, an element without visible focus when tabbed to, a state
shown by colour only, a console error. Findings go to the reviewer as a table (screen, state,
width, theme, finding, screenshot).

## 5. Audits

**QA-A accessibility** (after QA-M fixes):
1. Keyboard-only pass of five journeys, no pointer: first run → add a source → sync; ask → open
   a citation → compare → close; change model and effort → ask → stop with `Esc`; rename and
   move a conversation, reorder tabs with `Alt+←/→`; change settings and restore a backup.
   Record every place where focus is lost, hidden or trapped.
2. Contrast: recompute design §2.5 from the shipped CSS; sample 30 rendered text/background
   pairs per theme with the browser tool's computed colours (incl. disabled, placeholder, chips
   on hover rows, syntax on diff words). All ≥ 4.5 (text) / 3.0 (edges, focus, graphics).
3. Lighthouse accessibility through the browser tool (`lighthouse_audit` where available) on
   질문 (with an answer), 자료, 설정, welcome, in desktop and mobile emulation: target **100**,
   every finding fixed or justified in writing. No tool available → say so; do not invent a score.
4. Roles and names: accessibility-tree snapshot of sidebar, tab strip, explorer, model picker,
   effort menu, dialog, source panel against design §10.6.
5. Reduced motion, 200 % zoom, forced colours (emulated), `pointer: coarse` target sizes.
6. Screen reader (NVDA + Edge) is done on the company PC (§6); mark it **unverified** here.

**QA-D independent design critique** (a fresh reviewer who has not seen the implementation
discussion; input: the design, the B mockups, the QA-M screenshots):
- For 질문 (1440 light/dark, 390), 자료, 비교: place mockup and build side by side; list every
  visible difference; classify each as *design §0 change* (expected), *defect*, or *better than
  the mockup*.
- Score 1–5 with one sentence each: hierarchy, alignment (single left edge), spacing rhythm,
  proportion (control/icon/text ratios), colour discipline (accent only for interaction),
  density at 1366×768, state clarity, Korean typography, dark-theme parity, the screens that
  had no mockup (위키, 평가, 설정, welcome) against the same bar.
- Name the three weakest screens and what to change. Anything scored ≤ 3 returns to its group
  once; the reviewer decides after the second round.
- The critique judges the product a buyer sees: "would this screenshot go into a sales deck
  unchanged?" is asked of every default-state capture.

## 6. To verify on the company PC (QA-W1 after T0, QA-W2 before release)

| # | Check | Pass means |
|---|---|---|
| W1 | **Fonts on Windows 10 and 11** without Pretendard: Segoe UI + 맑은 고딕 at 12, 13, 14, 16, 20, 24 px; weights 400/600/700 in one label (Latin + Hangul) | no mismatched weight inside a label (else set `--w-med: 700`); 12 px captions legible (else `--f-cap` 13) |
| W2 | Code font: Cascadia Mono / Consolas with Hangul in code, diff and numbered lines | columns (number, sign, code) aligned; Hangul fallback acceptable |
| W3 | Paper tint on the office monitors (and a projector) | reads as warm white, not yellow; else swap to the fallback neutrals (design §13.3) |
| W4 | **Edge app window** (`--app` style window): title bar, window minimum size, `100dvh`, tab bar and composer positions, drawer, print dialog, clipboard without HTTPS (copy fallback dialog) | no clipped foot; print works or the menu item hides |
| W5 | **High-DPI**: 100 %, 125 %, 150 %, 200 % display scaling; 1366×768 and 1920×1080 | 1 px lines crisp, 18 px markers and 14 px glyphs not blurred, ≥ 9 conversations at 1366×768 |
| W6 | ClearType vs greyscale text rendering on `--bg` and `--bg-subtle`, both themes | no colour fringing that hurts 13 px meta text |
| W7 | Native controls in dark: `select` list, checkbox, scrollbars, date/number inputs | follow the theme; scrollbar gutter does not shift content |
| W8 | Windows High Contrast (two built-in themes) | every state distinguishable (design §9.2) |
| W9 | NVDA + Edge on the three journeys of QA-A.1 | names, roles and live messages as design §10.6 |
| W10 | Long real data: a 300-turn conversation, a 10 000-row result, a 5 MB diff, 500 sources | scroll stays smooth; no layout shift on load |
| W11 | Korean IME (Microsoft 한글 입력기): Enter during composition, `Esc` during composition, typeahead in lists | never sends or stops mid-composition |
| W12 | The repacked executable serves the three new style sheets (`shell.css`, `sources.css`, `views.css`) | all load, 200, `text/css` |
| W13 | Real model list of the company connection in the model picker (long names, > 8 models, models without effort) | names fit or ellipsise with a tooltip; search appears; effort chip states correct |

Results are recorded as verified/failed per row; anything not run stays marked **unverified** in
the release note.
