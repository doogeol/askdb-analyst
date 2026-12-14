# Design: one sidebar (menu on top, the section's content below) + 고급 기능 표시

Status: design only. Read against the worktree `wiki-blocks` at 5907aa3 + uncommitted wiki-share work.
Revised twice by the owner: (1) no expandable top-level tree: a fixed menu, and exactly one section's content
below it; (2) SQL hidden behind a switch "고급 기능 표시", off by default.

## 0. What is there now (facts the build rests on)

- Sidebar = `#rail` (project button + `nav#tabs`, six flat links) / `#panel` (`#panel-body`: **always** the
  conversation explorer, whatever the view) / `#statusbar`. One grid column (`shell.css`), splitter `#split`.
- The "second sidebar" is inside `main`: wiki `.wk-side` (300 px, `wiki.js:116`), files `.fv-side` (280 px,
  `files.js:52`), 자료›등록 `.src-side` (220 px category tree, `sources.js:71`), 설정 `.set-index`
  (200 px, `settings.js:68`), SQL `.schema` (300 px).
- Because of that, `autoRail` (`app.js:774`) folds the sidebar to the 56 px rail on `LIST_VIEWS`
  (files, wiki, sql, diff) below 1280, and on wiki below 1600.
- `wide = (min-width:1024px)` decides desktop/app mode. iPad landscape = desktop mode; iPad portrait and
  phones = app mode (bottom bar = the same `#tabs`, explorer in `dialog#drawer`).
- Routing: `#/{project}/{view}/…`, views `ask sources review sql settings files diff wiki evals`
  (`evals` is written `review/evals`). `RAIL = {files: sources, diff: sources, evals: review}` maps a view
  to the menu item that is marked.
- Wiki and files shortcuts are bound on `document`, not on the view (`wiki.js:132,141,147`, `files.js:64`),
  and wiki lays itself out from the width of `.wk-main` with a ResizeObserver (`wiki.js:162,1902`): moving
  the list out of `main` needs no change there.

## 1. Layout

Desktop, sidebar open (264 px, 232 below 1280, dragged 216–400 as today):

```
┌────────────────────────────┐┌──────────────────────────────────────────────┐
│ [as] 프로젝트 ▾         [◧] ││ main: the view. No list pane of its own.     │
│ ▢ 대화                   ◌ ││                                              │
│ ▢ 자료                     ││ wiki: page (720 column) ......... [정보 pane] │
│ ▢ 위키                   2 ││ files: viewer                                │
│ ▢ 설정                   3 ││ sql: schema | editor (unchanged, tool pane)  │
├────────────────────────────┤│                                              │
│ #panel = the content of    ││                                              │
│ the marked section (§2)    ││                                              │
│                            ││                                              │
├────────────────────────────┤│                                              │
│ ● AI 연결됨   ⟳ 오늘 16:37  ││                                              │
│ ⎇ 저장소 · 준비됨           ││                                              │
│ ◐ 테마            askdb x.y ││                                              │
└────────────────────────────┘└──────────────────────────────────────────────┘
```

Menu order: 대화, [대시보드, later: second place, view id `dash`], 자료, 위키, 설정. The menu never scrolls and
never expands; five rows fit (5 × 32 px). The status foot is unchanged.

Panel content per section (one slot each, only the marked section's slot is shown):

```
대화                      자료                       위키                      설정
[검색][새 대화][폴더][접기]  등록 · 파일 · 비교  (links)  [검색 ............]        기준                 3
고정                      ── 등록: [자료 검색]        (전체|확인 필요|확정|최근)   ── 설정
  …                          분류 트리, +분류         [+노트][+폴더][↑HTML]      AI 연결
대화                      ── 파일: [분류 ▾][파일 이름]  (만드는 중 card)            답변
  ▸ 폴더                      원본 › 폴더 › 파일 트리   ▸ 용어 12                  저장 위치
    대화 …                 ── 비교: (nothing more)     ▸ 내 폴더                  백업과 복원
                                                       노트 …                  화면
                                                     🗑 휴지통 3                이 프로젝트
                                                                              OpenCode
                                                                              ── 고급 (switch on only)
                                                                              답변 평가
                                                                              SQL
```

## 2. Behaviour rules

Menu and panel
1. `SECTION = {ask: ask, sources|files|diff: sources, wiki: wiki, settings|review|evals|sql: settings}`
   (the new `RAIL`). The menu item of the section has `aria-current="page"`; `#panel` shows that section's
   slot and nothing else. No expand/collapse state for top-level items, so nothing new to remember.
2. Clicking a menu item goes where it goes today: 대화 → the conversation in use, 자료 → 등록, 위키 → the
   wiki, 설정 → the settings page (always, also from 기준/SQL: it is the hub on a phone).
3. Sub-rows in the panel are links (`<a href>` + `aria-current="page"` on the open one): 자료: 등록/파일/비교;
   설정: 기준, 답변 평가, SQL. The 설정 section rows (AI 연결 …) are buttons: `go("settings")` then
   `settings.jump(id)` (today's `.set-link`; the one being read keeps `aria-current="true"`).
4. Remembered, all existing: sidebar collapsed (`collapsed`), width (`panelW`), conversation folders
   (`expanded`, per project), the wiki tree's folders and files' open folders (as they are today: the
   elements are moved, their state code is not touched). Each slot keeps its own scroll position because
   slots are hidden, not rebuilt.
5. `#split` still sizes the one sidebar. No second splitter.

Rail and widths
6. `LIST_VIEWS = {sql, diff}`, below 1280 only. Wiki and files leave it; the 1600 rule and its
   `matchMedia` listener go. Room for the page gets larger everywhere: wiki main at 1024 = 792 (was 668),
   at 1280 = 1016 (was 924), at 1599 = 1335 (was 1243); `canSplit` (880) and the docked info pane
   (1000 / 1160) are measured on `.wk-main` and need no change.
7. In the rail (by choice, or autoRail on sql/diff) the panel is hidden, as now. New: clicking the menu icon
   of the section that is already open opens the sidebar (`togglePanel()`); so do the wiki shortcuts `/`
   and Ctrl/Cmd+O and the files search shortcut, which then focus their field (today they return when
   `searchInput.offsetParent` is null). The wiki and files empty states get a button "목록 열기" that does
   the same, shown only in the rail. The seg bars in the view heads (자료: 등록·파일·비교, 기준: 정의 검수·답변
   평가) stay: they are the only sub-navigation in the rail and on a phone.
8. iPad landscape (1024–1366, desktop mode): rule 6 applies; one sidebar of 232/264 with the tree. Touch has
   no hover: add `@media (hover:none)` so `.wk-trow .wk-more` and `.ex-more` are always visible in desktop
   mode (today only `data-mode=app` shows them).

App mode (iPad portrait, phone)
9. Bottom bar: 대화, 자료, 위키, 설정 (대시보드 later = five, fits at 320). Drawer: project + conversation
   explorer, unchanged. Wiki and files keep "list, then the page with a way back" inside the view (the list
   element returns to its place in the view, rule 12). 설정 on a phone: the settings page starts with the
   rows of §3 "기준과 도구", which is how 기준 and SQL are reached; back = the 설정 tab.
10. 설정's badge bubbles up: count of undecided 기준 (`undecided()`), else the warn dot when AI is not
    ready. `aria-label`: "설정, 기준 확인 필요 3개" (+ ", AI 연결 필요"). The 기준 row in the panel and in the
    settings page shows the same count.

Accessibility
11. Semantics are **not** `role=tree` for the menu: `nav[aria-label=화면]` with four links stays; `#panel`
    stays an `aside` whose `aria-label` follows the section ("대화 목록", "자료 목록", "문서 목록", "설정 메뉴").
    The sub-rows are a `nav` ("자료 화면", "설정 화면") of links. Real trees keep `role=tree` and their
    own roving tabindex and arrow keys: 대화 (two trees), 분류, 문서 트리, and the files tree. Tab order =
    DOM order: project, menu, panel, foot, main. After a menu click the focus goes to `#main` as today; the
    skip link stays first. A screen reader hears the section change from the document title and
    `aria-current`.

Mounting
12. One helper in app.js: `app.pane(section, element, home)`. Desktop mode: `element` lives in
    `#panel-body > .pn[data-sec=section]`; app mode: back in `home` (first child). Called from each
    module's `init` and from `reshape()` on a mode change (as `placeExplorer` does now; the explorer keeps
    its own drawer logic). Hosts get a class while their list is away, because their grids have a fixed
    first column: `.wk.bare`, `.fv.bare` → `grid-template-columns:minmax(0,1fr)`.

Routes and old addresses
13. No route changes. `#/p/sql`, `#/p/review`, `#/p/review/evals`, `#/p/ask/c…`, files and wiki addresses
    parse as today; only the marked menu item changes. View ids stay (`ask` is still `ask` in the address).
    With 고급 기능 off, `#/p/sql` and `#/p/review/evals` are replaced (`history.replaceState`) by
    `#/p/settings`, the page scrolls to the switch and a toast says "고급 기능이 꺼져 있습니다."

고급 기능 표시 (hides; not a security control)
14. A switch in 설정 › 화면, off by default: "고급 기능 표시", help "SQL 화면, 답의 SQL 문, 답변 평가를 보여
    줍니다. 화면에서 숨길 뿐이며 접근을 막지는 않습니다." Stored as `advanced` in `askdb.ui` (global, this
    browser), read only through `app.advanced()`. In the server edition that one function returns the
    role from the AD SSO groups (`status.me.advanced`), the switch disappears, and the server itself
    withholds `sql`/`queries` and refuses `POST …/sql`.
15. Off means **not rendered** (not CSS-hidden; the text is not in the DOM):
    - 설정 panel: the 고급 group (SQL, 답변 평가); settings page: the SQL and 답변 평가 rows;
    - 자료: the ⋯ → SQL item of `segHead` goes for good (in both states: SQL lives in 설정 now); files:
      the per-table "SQL에서 열기" buttons, and the clause "데이터 파일의 표는 SQL에서 엽니다.";
    - answers (`ask.js fillHow`, 737, 1117): "최종 SQL" + its code + "SQL 화면에서 열기", "살펴본 쿼리 n개",
      the live and the stopped query lists; 계산 방법 stays when files or tokens remain, else its button is
      not drawn; "평가 문항으로 추가" in the answer menu; SQL left out of "복사" of an answer (builder checks
      `copyMarkdown`). Result tables, charts, citations ("조회 결과" table, documents) stay.
    - 기준: "계산식 보기" (the metric's SQL); name, preview, 실행 and its table stay. The 정의 검수·답변 평가
      seg is not drawn (one view left).
    - Not hidden: SQL the model wrote inside the answer text, error text of a broken 기준, `.sql` files in
      자료. Say so in the README.
16. Switching it repaints the shell and the open view; rendered answers are rebuilt (ask.js: drop the
    cached turn nodes of the open chat and paint).

## 3. Texts

질문 → 대화 where it names the section (everything else keeps 질문: composer, "다시 질문", "질문하러 가기",
the guide step "질문", "질문 범위", messages):
- `index.html:127` label; `app.js:22` `VIEWS.ask`; `app.js:956` "대화, 답변 중"; `ask.js:325` fallback title;
  comment `shell.css:58`; README 296 ("화면은 대화 · 자료 · 위키 · 설정 네 개… 기준과 SQL은 설정 안에"),
  318, 336, 373, 437 ("질문 화면" → "대화 화면"); `docs/design-ask-dashboard.md:64,106`.
Pointing at 기준 / SQL:
- `app.js:959` → "설정, 기준 확인 필요 n개"; `sources.js:26` removed; `files.js:527` (rule 15);
  `ask.js:1001` and `files.js:248` keep their words (advanced only); README 300 "설정 › 기준";
  `viewhead` of sql/review/evals gets `crumbs: ["설정"]` (desktop only, existing `.vh-crumbs`).
- Settings page, new first section `["tools", …]` → id `more`, title "기준과 도구": row 기준 ("AI가 답할 때
  따르는 계산식과 표 연결", chip "확인 필요 n", 열기); advanced: 답변 평가, SQL ("읽어 둔 데이터를 SELECT 문으로
  직접 조회합니다").

## 4. Files

- `index.html`: `#tabs` = four links (ask, sources, wiki, settings); remove review and sql links;
  `#panel-body` holds `<div class="pn" data-sec="ask|sources|wiki|settings" hidden>`; `#panel` aria-label set
  by script.
- `app.js`: `VIEWS.ask`; `RAIL` → sections (rule 1); `LIST_VIEWS`; `autoRail` without 1600 (+ remove the
  listener at 1663); `paintShell`: badge rules for 설정 (rule 10), current-icon click in the rail (rule 7);
  `paintLayout`: show the slot of the section, panel label; `pane()` + call in `reshape()`;
  `placeExplorer` → slot `ask`; build the 자료 and 설정 sub-navs (small, here or in `sources.js` /
  `settings.js`); `advanced()`, `setAdvanced()`, the route guard (rule 13) in `route()`; `openSql` no-op
  when off; expose `pane`, `advanced`, `openSide` on the `app` object.
- `shell.css`: `.pn{flex:1;min-height:0;display:flex;flex-direction:column}`, `.pn[hidden]{display:none}`,
  `.pn-nav` rows (reuse `#tabs a` metrics, indented one step, no icon); remove
  `#tabs a[data-view=sql]{display:none}`; `(hover:none)` rule.
- `wiki.js` / `wiki.css`: `side` through `app.pane("wiki", side, grid)`; `.wk.bare`; `.wk-side` in the
  panel: no border-right, padding `var(--sp-2)`; `:root[data-mode=app]` rules untouched; shortcuts open
  the sidebar (rule 7); print rule already hides `.wk-side` — add `#rail,#panel,#statusbar` if not hidden
  in print. `wikitree.js`: none expected.
- `files.js` / `files.css`: same for `.fv-side` / `.fv.bare`; rule 15.
- `sources.js` / `sources.css`: `segHead` without the menu; `.src-side` (search, 분류 tree, +분류) through
  `app.pane("sources", …)` shown only on 등록; `.src-layout.bare` while it is away; the existing
  `.cat-narrow` select shows in the rail (`:root[data-rail] .cat-narrow{display:flex}`).
- `settings.js` / `views.css`: `index` through `app.pane("settings", …)`; `.set-layout` one column while
  away; export `jump(id)`; section 기준과 도구; the switch in 화면 (`data-choice=advanced`, wired like density).
- `explorer.js` / `explorer.css`: mounts into the `ask` slot; nothing else.
- `ask.js`, `review.js`, `evals.js`, `sql.js`: rule 15 gates; crumbs; `evals.reviewHead` without seg when off.
- `ui.js`: none (`viewhead` already takes crumbs).
- Python: none. `README.md`: §3 texts + "고급 기능 표시" paragraph (hides, does not protect).

## 5. Tests (`tests/test_static.py`, text assertions as the others)

Update: `test_the_shell_of_0_7_is_in_place` if the wiki link line changes. Add:
1. menu: `re.findall(r'<a data-view="(\w+)"', page) == ["ask","sources","wiki","settings"]`; label 대화; no
   `<span class="label">질문`, `>기준<`, `>SQL<` inside `#tabs`.
2. sections: `RAIL` maps files, diff → sources and review, evals, sql → settings; `VIEWS` still has
   `review`, `sql`, `evals` (old addresses parse); `parseHash` text unchanged for those names.
3. no second pane: `"1600px"` not in app.js; `LIST_VIEWS` is `["sql","diff"]`; wiki.js, files.js,
   sources.js, settings.js each call `app.pane(`; `.wk.bare` and `.fv.bare` in the CSS; index.html has the
   four `.pn` slots.
4. advanced: `"고급 기능 표시"` in settings.js; `app.advanced()` in ask.js (before "최종 SQL"), files.js,
   review.js, evals.js; sources.js has no `go("sql"`; app.js guards `sql` and `evals` in `route`; none of
   these files use `display` to hide SQL (grep `adv` classes absent).
5. texts: "대화, 답변 중", "설정, 기준 확인 필요" in app.js; "질문, 답변 중" gone; the kept words still there
   ("다시 질문", "질문하러 가기", `"aria-label": "질문"`).
6. rule kept: no `innerHTML`, no `.style.` beyond the existing `--panel-w` (existing tests cover; run all).
Run: `pytest tests/test_static.py tests/test_static_direct.py tests/test_static_models.py tests/test_tabs.py
tests/test_wiki*.py tests/test_web.py`.

## 6. Browser checks (Playwright or by hand; light and dark)

Widths 1680, 1440, 1280, 1279, 1100, 1024 (iPad landscape, touch), 820 and 768 (iPad portrait), 390.
1. Each section at each desktop width: one sidebar, right panel content, no list pane in main, no
   horizontal scroll; wiki side-by-side editor available from 1100 up with the sidebar open.
2. Wiki: search, filters, +노트/+폴더/HTML, rename (F2), delete, drag into a folder, 휴지통 dialog and focus
   back to its row, build card, `/` and Ctrl+O, info pane docked/overlay; all with the tree in the panel.
3. Files: 분류 filter, search, open file, cited range address; 등록: 분류 tree drag and menu.
4. Collapse → rail: tooltips, badges, current icon opens the sidebar, "목록 열기", seg bars work.
5. Drag `#split` on wiki; reload keeps width; switch sections keeps each slot's scroll.
6. 1023 ↔ 1024 resize with a wiki page open and a rename being typed: the list returns to the view and back,
   nothing lost.
7. Phone/iPad portrait: four tabs, drawer, wiki list → page → back, 설정 → 기준 → 설정 tab.
8. Old addresses: `#/p/sql`, `#/p/review`, `#/p/review/evals`, `#/p/ask/c…`, a files range, a wiki page;
   each with 고급 off and on.
9. 고급 off: search the DOM for "SELECT" on an answer with SQL, on 기준, on 파일: none; toggle on: all back
   without reload; a wiki edit in progress survives the toggle.
10. Keyboard only: Tab order project → menu → panel → foot → main; arrows in each tree; VoiceOver reads
    "화면 내비게이션, 위키, 현재 페이지" and "문서 목록".
11. Print a wiki page: no sidebar. 200 % zoom at 1280 (= app mode): unchanged.

## 7. Size and commits (each passes the tests alone)

About 450–550 changed lines, no server code. In order:
1. **Menu of four + 대화**: index.html, `VIEWS.ask`, `RAIL`, badge bubbling, texts of §3, crumbs, settings
   section "기준과 도구" (기준 row only), remove 자료 ⋯ SQL, phone bar rule. (SQL still reachable from 설정.)
2. **Slots**: `.pn` slots, `app.pane`, explorer into `ask`, panel label, 자료 and 설정 sub-navs, settings
   index into the panel.
3. **Wiki list into the panel** + `LIST_VIEWS`/1600 removal + rail rules (rule 7) + hover:none.
4. **Files list and 분류 tree into the panel.**
5. **고급 기능 표시**: switch, `advanced()`, gates of rule 15, route guard, README.
6. README/design-doc wording, leftovers.
Steps 3, 4, 5 are independent of each other after 2.

## 8. Owner questions (default in bold)

1. Where is "고급 기능 표시" kept: **this browser** (no server work; iPad and PC are set separately) or the
   server's settings (one switch for every device)?
2. Does it also hide 답변 평가 and 기준's "계산식 보기"? **Yes** (both are SQL-facing); 기준 itself stays visible.
3. Order in the 설정 panel: **기준 first, then the settings sections, 고급 (답변 평가, SQL) last**, or SQL and
   기준 first as dictated?
4. Phone and iPad portrait: **keep the bottom bar and "list, then page"**, or the same sidebar as an
   overlay drawer there too (larger change)?
5. 자료 → the 분류 tree of 등록 moves into the sidebar too (**yes**, consistent), or only the files tree?
6. Sidebar default width stays **264 / 232** (the wiki list was 300), drag up to 400?

## Owner decision (2026-12-13)

"고급 기능 표시" is ON by default (the user: "기본은 켜짐"). Turning it off hides SQL as designed. This overrides every "off by default" above.
