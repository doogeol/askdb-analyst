# askdb 0.6 design: product-grade workspace (designer, 2026-12-11)

Base: `main` at v0.5.1 (`7d10c8f`). Scope: new visual system and shell for **both** screen modes,
conversation explorer, persisted conversations, concurrent answers, several windows, Markdown /
code / HTML preview / slides + .pptx, progress and expected answer time, standalone app window.
Not in scope: ingestion, review logic, SQL view behaviour, remote git (stays read-only), auth model.

Marks used below: **[verified]** = I ran it on this machine today; **[unverified]** = reasoned,
must be checked in the QA step named next to it. Nothing unmarked depends on an untested assumption
about a browser or OpenCode.

## 0. Findings in the current code that the design must fix

| # | Where | Finding | Fix (section) |
|---|---|---|---|
| F1 | `textmode.read` | **[verified]** A final ```` ```json ```` answer whose `answer` string contains ```` ``` ```` (escaped or raw newlines) is read as `prose`: the non-greedy `FENCE` stops at the inner fence. Markdown answers with code are therefore impossible in text mode today. | §7.2 |
| F2 | `web.Hub` | One `busy/running/task/history/entries` slot per project; `run_ask`'s `finally` clears them for everyone; `cancel_ask` cancels `hub.task`, which sync shares. | §6 |
| F3 | `backends.open_server` + `_servers` | Race with two first runs when the user's OpenCode config has own MCP servers: run B writes its layer, run A then records the others in `_servers`, B lists them, `set(others) <= _servers` is true, B returns `ready=False` and the question fails. | §6.4 |
| F4 | `backends.ask_cli`, `textmode.converse` | `agent.finish`, `textmode.catalog`, `textmode.observe` call `run_query` (up to 30 s) on the event loop. With one question that froze only its own polling; with several it freezes every window. | §6.4 |
| F5 | `backends.ask_cli` text mode | Every turn (up to 6) creates a run folder, starts `opencode serve`, polls `mcp list`, then runs. Start-up cost is paid up to 6 times and the 30 min limit applies per turn (3 h worst case). | §7.3 |
| F6 | `backends.load_settings` | On Windows a read during `osdep.replace` of `settings.json` raises `PermissionError` and is reported as a damaged file (question refused). Rare today, likelier with concurrent asks. | §6.4 |
| F7 | `web.HEADERS` | `default-src 'none'` has no `frame-src`; `X-Frame-Options: DENY` and `frame-ancestors 'none'` go on every response. An HTML preview frame cannot exist. | §8.3 |
| F8 | `chart.write_report` | Shows `answer.text` escaped with `<br>`; Markdown would appear as source. | §8.5 |
| F9 | `desktop.main` / `web.serve` | The long-lived session token is passed to the browser in the URL (history, process list for `--app`). | §10 |

Safe as they are (checked): run folders (`mkdtemp`), `write_report` file names (uuid), DuckDB (one
read-only connection per query; same `LOCKED` config), `record_proof` (no await between load and
save), the connection test (already excluded while any question runs).

## 1. Visual system

Character: a dense, quiet engineering console. Hairlines instead of shadows, 4 px grid, small
radii, one accent, dark activity rail in both themes. System fonts only.

### 1.1 Colour tokens (`app.css :root`, dark under `:root[data-theme=dark]` and the
`prefers-color-scheme` fallback block that exists today)

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#FFFFFF` | `#16181D` | main surface, cards |
| `--bg-subtle` | `#F5F6F8` | `#111318` | explorer, table head, code, status bar |
| `--bg-sunken` | `#ECEEF2` | `#20232A` | hover, selected row, inline code |
| `--bg-raised` | `#FFFFFF` | `#20232A` | menus, dialogs, tooltips |
| `--rail` / `--rail-hover` | `#15181E` / `#2A303B` | `#0C0D10` / `#20232A` | activity rail |
| `--rail-ink` / `--rail-ink-on` | `#A8B0BF` / `#FFFFFF` | `#8A91A0` / `#FFFFFF` | rail icons |
| `--ink` | `#14171C` | `#E7E9EE` | text |
| `--ink2` | `#4A5160` | `#A9B0BD` | secondary text (also on `--bg-sunken`) |
| `--ink3` | `#667085` | `#8A91A0` | meta, placeholders; **never on `--bg-sunken` in light** (4.28:1) |
| `--line` | `#E2E5EA` | `#272B33` | hairlines |
| `--line-strong` | `#8A91A0` | `#6F7685` | control borders (≥3:1) |
| `--accent` | `#1D4ED8` | `#8FB0FF` | links, focus ring, active marks |
| `--accent-fill` / `-hover` | `#1D4ED8` / `#1A3FA8` | `#2F5FE0` / `#4A75EC` | primary button (white text) |
| `--accent-soft` / `--accent-ink` | `#E8EEFC` / `#1A3FA8` | `#1E2A4A` / `#C3D3FF` | selected tree row, chips |
| `--good` / `--good-soft` | `#0B6B2A` / `#E6F4EA` | `#6FD48A` / `#12301C` | |
| `--warn` / `--warn-soft` | `#7A4D00` / `#FFF3D6` | `#F2B84B` / `#3A2C0B` | |
| `--crit` / `--crit-soft` / `--crit-fill` | `#B42318` / `#FDECEA` / `#B42318` | `#FF8F87` / `#3D1917` / `#C9372F` | |
| `--t-k` keyword | `#8A2BB8` | `#C792EA` | syntax (on `--bg-subtle`) |
| `--t-s` string | `#0B6B2A` | `#8FD694` | |
| `--t-c` comment | `#667085` | `#8A91A0` | italic |
| `--t-n` number | `#A8480A` | `#F2A66B` | |
| `--t-f` function/builtin | `#1D4ED8` | `#8FB0FF` | |
| `--t-t` type/tag | `#0E6E7A` | `#5CC8D6` | |
| `--t-a` attribute/property | `#8A5A00` | `#E5C07B` | |
| `--t-v` variable/parameter | `#B42318` | `#FF8F87` | |

Chart series `--s1…--s8`, `--grid`, `--axis` keep today's values; `--bg` keeps feeding `chart.js`.
**[verified]** contrast (WCAG formula, computed): every text pair above ≥ 4.6:1 (lowest: light
`--ink3` on `--bg-subtle` 4.60, light comment 4.60); control borders ≥ 3.16:1; white on
`--accent-fill` 6.70 (light) / 5.48 (dark). Old token names (`--page`, `--surface`, `--raised`,
`--sunken`) are removed; all rules are rewritten on the new names.

### 1.2 Type, space, shape, motion

- Fonts: `--font` and `--mono` stacks unchanged (no downloads).
- Scale (size/line, weight): `--f-cap` 11/16 600 uppercase +.04em (section labels) · `--f-meta`
  12/16 400 · `--f-ui` 13/20 400|500|600 (tree, buttons, tables, menus, forms) · `--f-body` 14/22
  (cards, dialogs, settings) · `--f-chat` 15/24 (answer prose, question) · headings in prose: h1
  20/28 700, h2 17/26 700, h3 15/24 700, h4 14/22 700 · view title 14/20 600 · stat 28/34 700 ·
  code 12.5/19. Numbers: `font-variant-numeric: tabular-nums` in tables, facts, timers.
- Space: 4 px grid: `--sp-1…8` = 4, 8, 12, 16, 20, 24, 32, 40. Card padding 16; dialog 20.
- Control heights: 28 (compact: tree row, small button, search), 32 (button, input, select),
  36 (composer send). App mode: every control ≥ 44, inputs 16 px text (no iOS zoom).
- Radius: `--r-1` 4 (chips, inline code, tree row), `--r-2` 6 (buttons, inputs), `--r-3` 8 (cards,
  menus, code blocks), `--r-4` 12 (dialog, composer). No pill shapes except status dots.
- Elevation: `--e-1` `0 1px 2px rgb(16 24 40/.06)` (composer) · `--e-2` `0 4px 12px rgb(16 24
  40/.12)` + 1 px `--line` border (menu, tooltip) · `--e-3` `0 16px 40px rgb(16 24 40/.22)`
  (dialog, drawer). Dark: alpha .45 / .55 / .65. Cards have a border and no shadow.
- Motion: 120 ms ease-out (hover, press), 180 ms (drawer, panel collapse). `@media
  (prefers-reduced-motion: reduce)`: no transitions, spinner stays.
- Focus: `:focus-visible` 2 px `--accent`, offset 1 px (inside rail: `--rail-ink-on`).
- Icons: the existing `<symbol>` sprite, 24 box, stroke 1.75; drawn 16 px in rows, 18 px in the
  rail and buttons. New symbols: `i-menu i-chat i-folder i-folder-open i-pin i-more i-edit
  i-window i-panel i-slides i-eye i-full i-left i-right i-trash i-move i-sun i-moon i-collapse
  i-export i-queue`.

### 1.3 Components (all in `app.css` unless noted; markup built by `ui.js` helpers)

`btn` (default / `primary` / `danger` / `quiet` / `small` / `iconbtn`), `chip`, `card`, `callout`
(info/warn/crit/good), `field`+`input`, `seg` (segmented radio), `dialog#dlg` (max 520), toast,
`codebox` (§8.2), `tablecard` (sticky head, 13 px, zebra off, row hover `--bg-sunken`, numeric
right), `empty`, `skel`, `progress` — all exist and are restyled on the tokens. New:

| Component | Spec |
|---|---|
| `menu` (`ui.openMenu(anchor, items, {at})`) | `role=menu`, items `role=menuitem` 28 px (app 44), icon 16 + label + shortcut hint right in `--ink3`; separators; `danger` item in `--crit`. Opens below-start of the anchor or at pointer `{x,y}`; flips inside the viewport; positioned through `element.style.left/top` (CSSOM, allowed by the CSP). Keys ↑ ↓ Home End Enter Esc, type-ahead by first letter; closes on outside pointerdown, scroll, resize; focus returns to the anchor. One menu at a time, element `#menu`. |
| `tooltip` | For icon-only controls: `data-tip` text shown in `#tip` after 500 ms hover or on keyboard focus; rail tooltips open to the right. `aria-label` stays the accessible name. |
| `splitter` | `#split`, 5 px hit area, 1 px visible line, `role=separator aria-orientation=vertical aria-valuemin=220 aria-valuemax=480 aria-valuenow`; pointer drag (pointer capture), ←/→ 16 px, Home/End, double-click resets to 280. Writes `--panel-w` on `:root` via `style.setProperty`. |
| `tree` | §4. |
| `steps` (pending answer) | §5.3. |
| `md` | §8.1 (`chat.css`). |
| `deck` | §8.4 (`chat.css`). |
| `preview` | §8.3 (`chat.css`). |

## 2. Desktop mode (`data-mode=desktop`: width ≥ 1024, or forced "데스크톱")

```
┌────┬────────────────────┬─┬───────────────────────────────────────────────────────┐
│ P  │ 대화      ✎ ▣ ⇤ ◧ │ │ shop › 분기 보고 › 월별 매출 추이        ⧉ 새 창  ⤓  ⋯ │ 44 viewhead
│────│ [🔍 대화 검색     ]│ ├───────────────────────────────────────────────────────┤
│ 질 │ 고정               │s│                                                       │
│ 자 │   ▪ 주간 점검      │p│   질문                                                │
│ 기 │ 대화               │l│   ▏지난달 지역별 매출을 표로 보여줘                   │
│ S  │ ▾ 분기 보고        │i│                                                       │
│    │     ▪ 월별 매출… ◌ │t│   ## 요약 …  (Markdown, code, table, chart, slides)   │
│    │     ▪ 환불 원인    │ │   ─ 12행 · 쿼리 3개 · 1분 12초 · OpenCode · corp/llm ─│
│    │ ▸ 실험             │ │                                                       │
│    │   ▪ 재고 회전      │ │  ┌───────────────────────────────────────────────┐    │
│ ◐  │                    │ │  │ 데이터에 대해 물어보세요                    ↑ │    │ composer
│ ⚙  │                    │ │  └───────────────────────────────────────────────┘    │
├────┴────────────────────┴─┴───────────────────────────────────────────────────────┤
│ ● AI 연결됨 · OpenCode · corp/llm-a   ⟳ 오늘 14:02 동기화   ◌ 답변 중 2 · 대기 1   │ 24 status bar
└───────────────────────────────────────────────────────────────────────────────────┘
 48   --panel-w 280 (220–480, 0)        main: minmax(0,1fr)
```

- `body` grid: columns `48px var(--panel-w) minmax(0,1fr)`, rows `minmax(0,1fr) 24px`;
  the status bar spans all columns. Forced desktop on a narrow window keeps `min-width:1100px`.
- **Rail** `#rail` (48 wide, `--rail`): top to bottom: project button (32×32, radius 6, the
  project's first two characters, opens a `menu` of projects + "새 프로젝트"); view links 질문 ·
  자료 · 기준 · SQL (40×40 hit, icon 18, active: 2 px `--accent` bar at the left edge +
  `--rail-ink-on`; badges as today: count / dot / spinner, drawn top-right); spacer; theme toggle
  (cycles 자동 → 밝게 → 어둡게, tooltip names the next state); 설정 link. Every item: `aria-label`
  + tooltip. The old `#side` text menu, brand block and mode switch are removed (mode moves to
  설정 › 화면).
- **Panel** `#panel`: only for 질문; in other views the column is 0 and the view uses the full
  width. Collapsing (button ◧, or `Ctrl/⌘+B`) sets `--panel-w:0`; a 28 px "대화 목록 열기" icon
  button then appears at the left of the viewhead. Default width 280 at ≥ 1280, 240 below.
- **Viewhead** (per view, 44 px, bottom hairline, padding 0 16): 질문: breadcrumb
  `project › folders › title` (folders truncate from the left, title is an `h1` 14/600, double
  click or F2 renames) and actions `새 창` (i-window), `내보내기` (.md), `⋯` (rename, pin, move,
  delete). Other views: `h1` + their existing actions.
- **Thread**: column max 880, centred, padding 24 32. **Composer**: same column, radius 12,
  `--e-1`, focus ring on the box.
- **Status bar** `#statusbar` (12/16 text, `--bg-subtle`, top hairline): buttons, left to right:
  AI state (→ 설정), sync state (→ 자료), running summary `답변 중 n · 대기 m` (menu listing the
  running conversations; choosing one opens it); right end: `askdb {version}`.
- Other views keep their content and logic; cards, tables and forms pick up the tokens; their
  `.scroll` padding becomes 20 24; `.column` max 960.

## 3. App mode (`data-mode=app`: width < 1024, or forced "앱")

```
┌──────────────────────────────┐        drawer (dialog#drawer, modal)
│ ☰  월별 매출 추이        ✎ ⋯ │ 48    ┌────────────────────────┬─────┐
│    shop                      │       │ shop ▾            ✕    │scrim│
├──────────────────────────────┤       │ [🔍 대화 검색        ] │     │
│ 질문                         │       │ ＋ 새 대화   ▣ 새 폴더 │     │
│ ▏지난달 지역별 매출…         │       │ 고정                   │     │
│                              │       │  ▪ 주간 점검         ⋯ │     │
│ ## 요약 …                    │       │ ▾ 분기 보고          ⋯ │     │
│ ┌ 답변 작성 중 ────────────┐ │       │    ▪ 월별 매출…  ◌  ⋯ │     │
│ │ ✓ 준비  ● 모델 응답 대기 │ │       │ ▸ 실험               ⋯ │     │
│ │ 1분 12초 · 보통 1분 20초 │ │       │ ────────────────────── │     │
│ └──────────────────────────┘ │       │ ● AI 연결됨 · corp/llm │     │
│ ┌──────────────────────────┐ │       │ ⟳ 오늘 14:02 동기화    │     │
│ │ 질문을 입력하세요      ↑ │ │       └────────────────────────┴─────┘
│ └──────────────────────────┘ │        width min(86vw, 360), rows 44
├──────────────────────────────┤
│ 질문  자료  기준  SQL  설정  │ 56 + safe area
└──────────────────────────────┘
```

- `body` is a column: viewhead 48 · content · composer · tab bar. No rail, no status bar, no
  splitter. Forced app mode on a wide window keeps the centred 480 px column.
- **Tab bar**: the same five links as the rail (`#tabs` is one element; CSS places it), icon 20 +
  label 11/14, active in `--accent`, 56 px + `env(safe-area-inset-bottom)`. The 질문 tab shows a
  spinner badge while any conversation of the project answers.
- **Viewhead**: ☰ (opens the drawer; in every view), two-line title block (title 15/20 600 one
  line with ellipsis, project 12/16 `--ink3`), then in 질문: ✎ (새 대화) and ⋯ (새 창, 이름 바꾸기,
  고정, 이동, 내보내기, 삭제).
- **Drawer**: a `<dialog id="drawer">` opened with `showModal()` (focus trap, Esc and backdrop
  from the platform); left sheet `min(86vw,360px)`, full height, `--e-3`, slide-in 180 ms. Holds
  the project switcher (a `<select>` 44 px + ＋), then the **same explorer element** that the
  desktop panel shows (`explorer.mount(parent)` moves the one instance when the mode changes),
  then AI and sync state rows. Choosing a conversation closes the drawer. Backdrop click closes.
- Tree rows 44 px, the ⋯ button always visible, no drag and drop (touch has no HTML5 DnD): move
  through ⋯ › 이동. Long press is not used.
- Thread padding 12 16; question and answer full width; tables scroll sideways inside their card;
  code blocks scroll sideways, copy button below the block (as today); deck and preview full
  width; chart height 240.
- Composer: 16 px text, Enter inserts a line, the button sends (today's rule); stop replaces send.
- Dialogs are bottom sheets (today's rule); menus opened from ⋯ are bottom sheets too
  (`#menu.sheet`: full width, 44 px items, safe-area padding).

## 4. Conversation explorer (`explorer.js`, `explorer.css`)

Anatomy (desktop): header 44 (`대화` cap label; buttons 새 대화 ✎, 새 폴더 ▣, 모두 접기 ⇤, 패널
접기 ◧) · search 28 · `고정` group (pinned conversations, flat, hidden when empty) · `대화` tree.

- **Tree model**: folders and conversations; root is `parent: null`. Order inside a parent:
  folders by name (`Intl.Collator("ko")`), then conversations by `updated_at` descending. No
  manual order. Depth ≤ 6 folders. Indent 16 px per level; row = chevron 16 (folders) · icon 16 ·
  title (ellipsis, `title` attribute with the full text) · state at the right: spinner (answering
  / queued), 6 px `--accent` dot (answer arrived while not open in this window), `⋯` on hover/focus.
  Selected row: `--accent-soft` + `--accent-ink`; hover `--bg-sunken`.
- **A11y**: `role=tree`, rows `role=treeitem` with `aria-level`, `aria-expanded` (folders),
  `aria-selected`, roving `tabindex`. Keys: ↑ ↓ Home End move · → expand / first child · ←
  collapse / parent · Enter open (folder: toggle) · F2 rename · Delete delete (confirm) ·
  Shift+F10 or ContextMenu key or right click: menu · `Ctrl/⌘+N` (focus in panel) new conversation.
- **Menus.** Conversation: 열기 · 새 창에서 열기 · 이름 바꾸기 (F2) · 고정 / 고정 해제 · 이동… ·
  Markdown으로 내보내기 · 삭제. Folder: 여기에 새 대화 · 새 폴더 · 이름 바꾸기 · 이동… · 삭제.
  Empty area: 새 대화 · 새 폴더.
- **Rename** inline: the title becomes an input (Enter / blur commits, Esc cancels, 1–80 chars).
- **Move, pointer**: rows are `draggable`; payload type `application/x-askdb-node` (id only).
  Drop targets: folder rows and the tree background (= root). Valid target gets a 1 px `--accent`
  outline; a closed folder under the pointer for 600 ms opens. Invalid: a folder into itself or a
  descendant, depth > 6, a pinned-group row as target. Drop → `PATCH … {parent}`.
- **Move, keyboard/touch**: `이동…` opens a dialog with the folder tree as a radio list (`루트`
  first, invalid targets disabled) and 이동 / 취소.
- **Delete**: confirm dialog. Conversation: "‘{title}’ 대화를 삭제할까요? 질문 n개가 지워집니다."
  Folder: "‘{title}’ 폴더와 안의 대화 n개를 삭제할까요?" Refused (409) while one of them answers.
- **Search**: typing ≥ 2 characters (250 ms debounce) replaces the tree by results from
  `GET …/chats/search`: title hits, then message hits (`title` line + snippet line 12/16 with the
  match in `<mark>`); Enter/click opens the conversation and scrolls to that entry
  (`#/…/ask/{cid}` then `entry.scrollIntoView`). Esc or ✕ clears. No results: "‘{q}’ 가 들어간
  대화가 없습니다."
- **Empty**: "아직 대화가 없습니다" + `새 대화` button.
- Local UI state (expanded folder ids per project, panel width, collapsed, last opened
  conversation per project) lives in one `localStorage` item `UI_KEY = "askdb.ui"` (JSON, ≤ 8 KB,
  written by `app.js` only, tolerant of damage). Nothing else is stored in the browser.

## 5. 질문 view (`ask.js`)

### 5.1 Routes and windows

`#/{project}/{view}` as today, plus `#/{project}/ask/{cid}` and `#/{project}/ask/new` (blank
composer; the conversation is created by the first question: `POST chats` then `POST ask`, then
`history.replaceState` to its id). `#/{project}/ask` opens the last conversation this browser
opened in the project if it still exists, else the most recently updated, else `new`.

**새 창**: `window.open(location.pathname + "#/{project}/ask/{cid}", "_blank",
"popup,width=1180,height=820")`, called only from `app.js` (`app.openWindow(cid)`). The URL has no
token; the session cookie (`SameSite=Strict`, same site) signs the window in. If the call returns
`null` (popup blocked) a toast says "브라우저가 새 창을 막았습니다. 주소창의 팝업 허용을 켜거나
탭을 복제하세요." `document.title` = `{title} · {project} · askdb`; while the window is hidden and
its conversation gets its answer the title is prefixed with `● ` until it is shown again.

**Consistency between windows.** The server holds all state. Each window polls
`GET …/chats?rev={rev}`: every 1 s while the project has running/queued questions or a sync,
else every 5 s while `document.visibilityState === "visible"`, never while hidden (one refresh on
`visibilitychange`). After its own mutation a window posts `{project}` on
`BroadcastChannel("askdb")`; receivers refresh at once (a hint; polling is the guarantee). The
open conversation is refetched when its node's `updated_at` or `count` changes or its running
entry disappears. A conversation deleted elsewhere: the window shows the callout "이 대화는 다른
창에서 삭제됐습니다." with `새 대화`.

### 5.2 Thread

Each exchange is a block, not a chat bubble:

- Question: cap label `질문`, text 15/24 500 `white-space:pre-wrap`, 2 px `--accent` bar at the
  left, `--bg-subtle`, radius 8, padding 10 14; hover/focus shows `다시 질문` and `복사`.
- Answer, in order: single-value `stat` (as today) · `md` (§8.1) · clarification / assumptions /
  error callouts (as today) · chart card · table card · evidence row: facts `{rows}행 · 쿼리 n개 ·
  {seconds as 1분 12초} · HH:MM · backend · model` and buttons `계산 방법` · `표 복사` · `CSV` ·
  `슬라이드` (§8.4, any answer) · `답 복사` (the Markdown source). `계산 방법` panel as today, with
  highlighted SQL.
- Scrolling rules as today (follow when near the bottom; open at the newest answer).

### 5.3 The answer in the making, expected time, stop

Pending card (`steps`), updated from the running item (§6.2), `aria-live=polite` on one summary
line only:

```
답변 작성 중                                                         [중지]
✓ 대기        12초            (only if it was queued; while queued: ● 대기 중 · 앞에 1개)
✓ 준비        4초             OpenCode 를 시작하고 조회 도구를 연결
● 모델 응답 대기 · 3번째 응답 (text mode shows the turn; tool mode omits it)
· 조회 2개 실행               [실행한 쿼리 보기 ▸]
경과 1분 12초 · 보통 1분 20초, 대부분 2분 30초 안 (최근 12건)
▓▓▓▓▓▓▓▓▓▓▓░░░░░░░░                                  (only with ≥ 3 samples)
```

Phase labels: `queued` 대기 · `starting` 준비 · `model` 모델 응답 대기 · `query` 조회 실행 (n번째) ·
`finishing` 표와 차트 만드는 중. Estimate line by sample count `n` (§6.3): `n=0` "이 모델로 답한
기록이 아직 없어 예상 시간을 알 수 없습니다." · `n=1..2` "지난번 {last}" · `n≥3` "보통 {median},
대부분 {p80} 안 (최근 {n}건)". The bar is `elapsed / p80` capped at 100 %; past `p80` the line adds
"평소보다 오래 걸리고 있습니다. 계속 기다리거나 중지할 수 있습니다." and the bar turns `--warn`.
Limit note when elapsed > 25 min: "30분이 되면 자동으로 중지합니다." (the limit comes from the
server: `limit` seconds in the running item). The same estimate sentence is the composer's hint
line before sending ("예상 답변 시간: …"), followed by the destination note.

Composer states: this conversation answering → send becomes `중지`, textarea stays editable
(draft for the next question), hint "이 대화는 답변 중입니다. 다른 대화에서는 바로 질문할 수
있습니다."; sync running, AI not ready, no warehouse → today's callouts; queue full (409
`queue_full`) → composer error callout.

## 6. Server: conversations, concurrency, timing

### 6.1 On disk (`askdb/chats.py`, new)

```
<project>/chats/
  .gitignore            "*"  (existing projects have no chats/ line in their .gitignore)
  index.json            {"version":1,"rev":17,"nodes":[Node…]}
  c0a1b2c3d4e.jsonl     one Entry per line, append-only
  timings.json          {"version":1,"samples":{"opencode|corp/llm-a":[{"s":84.2,"at":"…"},…]}}
  trash/                deleted conversations: <cid>.jsonl + index.jsonl (one Node per line)
```

- `Node` = `{"id","type":"chat"|"folder","title","parent":id|null,"created_at","updated_at"}`
  plus for chats `"pinned":bool,"titled":bool,"count":int`. Ids: `c`/`f` + 10 hex
  (`secrets.token_hex(5)`), matched by `ID = re.compile(r"[cf][0-9a-f]{10}")`. The browser sends
  ids only; file names are derived from validated ids that exist in the index.
- `Entry` = today's entry dict (`id, question, at, text, assumptions, clarification, sql, result,
  chart, queries, tokens, artifact, error, backend, model`) + `"seconds":float` (from start, queue
  time excluded) + `"digest":str|null` (what later questions see; null for failed/stopped/refused).
  `result.rows` stays capped at `MAX_ROWS` (500); a line over 2 MB is rewritten with 100 rows and
  `truncated:true`. `text` is capped at 100 000 characters.
- Limits: 500 conversations and 200 folders per project, depth ≤ 6, titles 1–80 characters (control
  characters removed, NFC), 500 entries per conversation (then 409 "대화가 너무 길어졌습니다. 새
  대화를 시작하세요.").
- Title: created from the first question (first line, 40 chars); a manual rename sets `titled`.
- Writes: `index.json` and `timings.json` through temp file + `osdep.replace`, mode 0600, folder
  0700, `newline="\n"`, UTF-8; entries with one `write` + `flush` + `os.fsync`. Reads skip an
  unparsable last line. A missing or damaged `index.json` is rebuilt from the `c*.jsonl` files
  (titles from first questions, all at root) and the damaged file is kept as `index.json.bad`.
- Delete: files move to `trash/`; nodes are appended to `trash/index.jsonl`; `ChatStore.__init__`
  removes trash older than 30 days. No restore UI in 0.6 (README says where the files are).
- The web server is the only writer. `ChatStore` keeps the index in memory; **every mutating
  method is synchronous and is called on the event loop without an `await` in between**, which
  makes each change atomic with respect to all requests (same rule `start_sync` uses today).
  Read-only heavy work (search, export, deck) runs in `blocking(...)` threads on file contents.
- API of the module (all raise `chats.ChatError(status, message, code)`):
  `ChatStore(project)`, `.tree() -> (rev, nodes)`, `.create(type, parent, title=None) -> Node`,
  `.update(id, title=…, parent=…, pinned=…) -> Node`, `.delete(id, busy_ids) -> list[str]`,
  `.entries(cid) -> list[Entry]`, `.append(cid, entry) -> Node`, `.history(cid) ->
  list[{"role","content"}]` (last 8 exchanges that have a digest; total ≤ 24 000 chars, oldest
  dropped first), `.search(q) -> list[Hit]`, `.export_markdown(cid) -> str`,
  `.record_time(key, seconds)`, `.estimate(key) -> {"n","median","p80","last"} | None`.
- `Project.init` adds `chats/` to the `.gitignore` template (new projects).

### 6.2 API (all under `/api/projects/{id}`; JSON; same guard, token cookie, Origin and 64 KB rules)

The old `GET|POST|DELETE …/chat` and `POST …/chat/cancel` are removed.

| Method, path | Request | Response |
|---|---|---|
| `GET /chats?rev=n` | | `{"rev","nodes":[Node…] \| null (unchanged since n),"running":[Running…],"busy":"sync"\|"ask"\|null,"max_asks":3}` |
| `POST /chats` | `{"type":"chat"\|"folder","parent":id\|null,"title"?:str}` | 201 `{"node":Node,"rev"}` |
| `PATCH /chats/{nid}` | any of `{"title":str,"parent":id\|null,"pinned":bool}` | `{"node":Node,"rev"}`; 409 `cycle`, `too_deep` |
| `DELETE /chats/{nid}` | `{}` | `{"removed":[ids],"rev"}`; 409 `busy` if one answers |
| `GET /chats/search?q=` | q 1–100 chars | `{"hits":[{"chat":cid,"title","entry":eid\|null,"at","before","match","after"}]}` ≤ 50; case-insensitive (`casefold`, NFC) over titles, questions, answer text; snippet ±40 chars |
| `GET /chats/{cid}` | | `{"node":Node,"entries":[Entry…],"running":Running\|null,"estimate":Estimate\|null,"busy"}` |
| `POST /chats/{cid}/ask` | `{"question":1–4000 chars}` | 202 `{"id":eid}`; 409 `busy` (this conversation answers, or sync), `queue_full`, `no_warehouse`, `ai_not_ready`, `too_long` |
| `POST /chats/{cid}/cancel` | `{}` | `{"cancelled":bool}` |
| `GET /chats/{cid}/export.md` | | `text/markdown; charset=utf-8`, `Content-Disposition: attachment; filename*=UTF-8''{title}.md` |
| `GET /chats/{cid}/entries/{eid}/deck?block=n\|auto` | | Deck JSON (§8.4) |
| `GET /chats/{cid}/entries/{eid}/deck.pptx?block=n\|auto` | | `application/vnd.openxmlformats-officedocument.presentationml.presentation`, attachment |
| `GET /chats/{cid}/entries/{eid}/html/{n}` | | sandboxed HTML document (§8.3) |

`Running` = `{"chat":cid,"id":eid,"question","phase","turn":int,"phases":[[name,iso]…] (≤ 40),
"queries":[sql…],"queued_at":iso,"started_at":iso|null,"ahead":int,"limit":seconds,
"estimate":Estimate|null}`. `Estimate` = `{"n","median","p80","last"}` in seconds.
Path ids are checked with `chats.ID` before any lookup; unknown → 404 `not_found`.
`/api/status` project summaries keep `busy`; `GET /api/projects/{id}` keeps `busy` and `sync`.

Export format: `# {title}` · per entry `## 질문` + text, `### 답` + `text`, `**가정**` list,
result as a pipe table (first 50 rows, then "… 외 n행"), ```` ```sql ```` block, a meta line
(`at · backend · model · seconds`). Errors as `> 오류: …`.

### 6.3 Expected time

Key `f"{backend}|{choice.model or 'default'}"`, per project. A sample is recorded only for an
answer without error. Last 50 samples per key are kept. `estimate`: `n` samples; `median`; `p80`
(nearest rank); `last`. No padding, no guess from other models: with no samples the UI says so.

### 6.4 Concurrency model (`web.py`, `backends.py`)

- `Hub`: `sync`, `proc`, `sync_task`, `edit` as today; `asks: dict[cid, Ask]`; `store: ChatStore`;
  `busy` becomes a property: `"sync"` while syncing, `"ask"` while `asks` is non-empty.
  `Ask` (dataclass): `id, chat, question, queries, phase, turn, phases, queued_at, started_at,
  estimate, task`.
- One semaphore for the whole server: `slots = asyncio.Semaphore(max_asks())`, `max_asks()` =
  `ASKDB_MAX_ASKS` (default 3, clamped 1–8); `1` restores the old one-at-a-time behaviour. At most
  `max_asks() + 5` asks exist (running + queued) over all projects; more → 409 `queue_full`
  ("동시에 답변할 수 있는 수를 넘었습니다. 진행 중인 답변이 끝난 뒤 다시 보내세요.").
- One ask per conversation. Sync and asking exclude each other per project in both directions
  (`start_sync` refuses while `hub.asks`; `ask` refuses while `hub.busy == "sync"` or
  `hub.edit.locked()`), with **no await between the checks and the registration**, as today.
- `no_ask_and_no_test()` is unchanged in meaning: any ask anywhere blocks settings changes and
  the connection test; a running test blocks asking.
- `run_ask(project, hub, ask, choice)`: `phase="queued"` → `async with slots:` → `started_at`,
  `phase="starting"` → answer (history from `hub.store.history(cid)`; the list `ask_cli` extends
  is discarded) → in `finally`, **synchronously and in this order**: build the entry (`seconds`,
  `digest`), `hub.store.append`, `hub.store.record_time` (success only), `del hub.asks[cid]`. A
  reader therefore sees the entry exactly when the running item is gone. Cancelling while queued
  works (the task is waiting on the semaphore) and records "중지했습니다.".
- `cancel` cancels that ask's task and waits up to 10 s; lifespan shutdown cancels every ask and
  the sync as today.
- `backends`:
  - `open_server` runs under one lock per event loop (`start_lock()`: a
    `WeakKeyDictionary[loop, asyncio.Lock]`, because tests and `doctor` use several loops), and
    compares `others` with the list **this** layer was written with, not with `_servers` (F3).
    Start-ups are thereby serialised (3 questions = 3 short start-ups in a row, not a stampede).
  - `agent.finish`, `textmode.catalog`, `textmode.observe` are called through
    `asyncio.to_thread` (F4).
  - `load_settings` retries a `PermissionError` read once after 0.1 s on Windows (F6).
  - Phase callback: `ask_cli(…, on_query=None, on_phase=None)`; `on_phase(name, turn=0)` is called
    with `starting` (before `open_server`), `model` (prompt sent; text mode passes the turn),
    `query` (each query), `finishing` (before `agent.finish`). The Claude API path reports
    `model` / `query` / `finishing` from `web.run_ask` around `agent.ask_once`.
- **[unverified]** Several `opencode serve` processes of one user at the same time (shared
  OpenCode data folder, auth file, session store). Each has its own port (`--port 0`), working
  folder and config layer, and start-ups are serialised, but real OpenCode 2.3.2 has only been
  run one at a time. QA step Q3 (work order) runs three questions at once on the company PC; if
  it fails, ship with `ASKDB_MAX_ASKS` default 1 and keep the queue (the UI already shows 대기).

## 7. Model contract

### 7.1 Prompts

`agent.FORMAT` (new constant, appended to `agent.SYSTEM`; `SYSTEM_CLI` inherits it):

```
answer 는 Markdown 으로 쓴다. 제목(##), 목록, 표, **강조**, `코드`를 쓸 수 있고, 코드는 언어를 붙인 ``` 블록에 넣는다
(sql, python, javascript, typescript, json, html, css, bash, java). 조회 결과 표는 answer 에 옮겨 적지 마라.
프로그램이 report.sql 을 실행해 표와 차트를 붙인다.
사용자가 화면·페이지·HTML 을 요청하면 완결된 HTML 을 ```html 블록 하나에 넣는다. 스크립트와 외부 자원(이미지 주소,
폰트, CDN)은 동작하지 않으니 인라인 CSS 만 쓴다.
사용자가 발표 자료·슬라이드·PPT 를 요청하면 ```slides 블록 하나에 넣는다. 각 장은 "# 제목" 으로 시작하고 장 사이는
"---" 한 줄로 나눈다. 본문은 짧은 목록 위주로 장당 6줄 이내로 쓴다. report 의 차트나 표를 넣을 장에는 {{chart}} 또는
{{table}} 만 한 줄로 적는다. 요청이 없으면 html·slides 블록을 만들지 마라.
```

`REPORT_TOOL.answer.description` and the `mcp_server.report` docstring: "사용자에게 보여 줄 한국어
답 (Markdown)". `textmode.RULES` gets the same `FORMAT` text plus: "json 블록의 answer 문자열 안에서는
줄바꿈을 \n, 큰따옴표를 \" 로 적는다. answer 안에 ``` 블록이 들어가도 된다. 최종 답은 반드시 json
블록으로 한다." Its example becomes `{"answer": "## 요약\n- 한국어 요약", "sql": …}`.

`agent.digest` (history for later questions): `text` with ```` ```html ```` / ```` ```slides ````
blocks replaced by "(HTML 생략)" / "(슬라이드 n장 생략)", then cut at 2 000 characters; the rest
as today.

### 7.2 `textmode.read` (F1)

1. Remove `<think>…</think>`.
2. Answer: for every position right after a line that opens a ```` ```json ```` or bare ```` ``` ````
   fence, and for position 0 when the text starts with `{`: skip whitespace and try
   `json.JSONDecoder(strict=False).raw_decode(text, pos)` (`strict=False` accepts raw newlines
   and tabs inside strings). The first dict with an `"answer"` key wins → `("answer", dict)`.
   Whatever follows the object is ignored.
3. SQL request: fenced blocks found by a **line scanner** (rule in §8.1, top-level fences only),
   language `sql` or empty, body starting with `select`/`with` after comments → `("sql", body)`.
4. Otherwise `("prose", text)`.

Cases to pin in tests: the four that fail today (escaped fence in `answer`; raw newlines in
`answer`; prose before the json block; a `slides` block in `answer`), plus the existing ones.

### 7.3 One OpenCode server per question (F5), one deadline per question

`backends.CliSession` (async context manager) owns what `run_cli` creates today: the run folder,
the `Server`, the trace offset. `__aenter__`: `new_run_dir`, optional `prepare`, `open_server`.
`await session.run(prompt, on_query=None, deadline=None, idle=None, keep=KEEP_OUTPUT) -> Run`:
today's loop of `run_cli` for one `opencode run --server URL`; before it, if the server process
has exited, `open_server` once more; after it, `work_files` is checked (a non-dot file is a
violation for that run, as today). `__aexit__`: `close_server`, final `read_trace`, `rmtree`.
`run_cli(...)` keeps its signature and result and becomes `async with CliSession(...) as s:
return await s.run(...)` (the proof and its tests are untouched).

`ask_cli` opens one `CliSession` per question; text mode calls `session.run` once per turn (each
turn is still a fresh OpenCode session with the whole prompt). The deadline is absolute for the
question: `loop.time() + time_limit()`; every turn gets what is left; the message stays
"{n}분 안에 답을 받지 못해 중지했습니다." Saving per question: (turns − 1) × (serve start + MCP
wait + folder set-up). **[unverified]** that real OpenCode accepts several `run --server` calls
on one private server without side effects (it is the normal way its own clients use a server);
checked in Q3. Not in 0.6: continuing one OpenCode session across turns to send only the new
part (needs flags that are not verified).

## 8. Rendering answers

### 8.1 Markdown (`markdown.js`: `parse(text) -> Block[]`, pure; `render(blocks, ctx) -> Node[]`
built with `h()`; no HTML is ever interpreted)

Blocks: ATX headings `#`–`####` (deeper → h4) · paragraphs (a single newline is a line break:
answers were `pre-wrap` until now) · `-`/`*`/`+` and `1.` lists, nested by indentation (2–4
spaces per level, ≤ 4 levels), task items `[ ]`/`[x]` (disabled checkbox) · block quotes `>` ·
`---`/`***` rule · pipe tables with alignment row (rendered as `tablecard` without footer;
numeric-looking columns right-aligned) · fenced code. Fence rule (shared with Python, §8.3):
opens on a line `^ {0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)[^\n]*$`, closes on the next line that is
≤ 3 spaces + at least as many of the same character + optional spaces; unclosed runs to the end.
Inline: `` `code` `` · `**bold**`/`__bold__` · `*em*`/`_em_` (not inside words for `_`) ·
`~~del~~` · `[text](url)` · `<url>` · bare `http(s)://…` · backslash escapes. Raw HTML tags and
entities are shown as typed.

Safety: links only for `http:`, `https:`, `mailto:` (anything else is plain text); rendered as
`<a>` without `href` navigation: a click opens the dialog "외부 주소 열기" that shows the full
decoded URL in mono and `열기` (`window.open(url, "_blank", "noopener,noreferrer")` from
`app.openExternal`) / `취소` — answers are built from untrusted data and a link can carry it away.
Images `![alt](url)` are never loaded: shown as `[이미지: alt]`. Input over 200 000 characters or
a parse error → the whole text in one `pre-wrap` paragraph (never a blank answer).

Fence languages: `html` → preview (§8.3) · `slides` → deck (§8.4) · others → code block (§8.2).
`.md` layout: max 76ch for paragraphs and lists, block gap 12, headings margin-top 20, lists
padding-left 20, quote 3 px `--line` bar, inline code 12.5 px on `--bg-sunken` radius 4.

### 8.2 Code and syntax colour (`code.js`: `tokens(lang, text) -> [cls, text][]`, pure;
`ui.codeBlock(text, {lang, key})` renders spans `class="t-k"` …)

Sticky-regex scanners, one pass, lossless (the token texts concatenate to the input). Languages
and aliases: `sql` · `python|py` · `javascript|js|jsx|typescript|ts|tsx` · `json` · `html|xml|svg`
(tags, attributes, strings, comments; `<script>`/`<style>` bodies as js/css) · `css` ·
`bash|sh|shell|zsh|powershell|ps1` (comments, strings, `$var`, flags) · `java` · fallback
(strings, numbers, `#`/`//`/`--` line comments left plain). Classes: `t-k t-s t-c t-n t-f t-t t-a
t-v` (§1.1). Over 100 000 characters or 3 000 lines: no highlighting. Code block chrome: header
row 28 px (`--bg-subtle`, language label 11/16 cap left, `복사` and, when > 24 lines, `펼치기/접기`
right), body `--bg-subtle`, radius 8, max-height 420 with scroll when collapsed, `tabindex=0`,
`translate=no`. SQL shown in 계산 방법, pending queries and the SQL view's history uses the same
block (`lang: "sql"`).

### 8.3 HTML preview

Card with a segmented switch `미리보기 | 코드`, a `새 창에서 보기` button (opens the same URL) and
the note "스크립트와 외부 자원은 차단됩니다." Preview = `h("iframe", {sandbox: "", src, title:
"HTML 미리보기", loading: "lazy", referrerpolicy: "no-referrer"})`, height 420 (app 320), resizable
by a bottom handle (`resize: vertical` on the wrapper). No `srcdoc`, no `allow-*` token ever.

`src` = `…/chats/{cid}/entries/{eid}/html/{n}`: the server takes the n-th (0-based, document
order) top-level fence of the entry's `text` whose language is `html` (`md.fences`, the rule of
§8.1) and returns it as a document: if it has no `<html` or doctype it is wrapped in
`<!doctype html><meta charset="utf-8"><body>…`; `<style>a,area{pointer-events:none!important}
</style>` is appended (no navigation by click). Block over 300 000 characters → 413.

Headers for exactly this route (`Guard` chooses by a path regex; every other response keeps the
strict set): `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src
data:; font-src data:; form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox` ·
`X-Frame-Options: SAMEORIGIN` · `Cache-Control: no-store` · nosniff, no-referrer, CORP as usual.
The app's CSP gains `frame-src 'self'` and nothing else.

**[verified]** in Chromium 158 with a scratch server using these exact policies: the sandboxed
frame's request carries the `SameSite=Strict; HttpOnly` cookie with `Sec-Fetch-Site: same-origin`
and `Sec-Fetch-Dest: iframe` (so the guard admits it); inline `<style>` and `style=""` render;
`<script>` is refused; `<img src>` and `<link rel=stylesheet>` to the server are blocked by the
frame's CSP; `<meta http-equiv=refresh>` is refused. **[unverified]**: Firefox and Safari (same
standards; check in Q2), and a link click inside the frame (blocked three ways: pointer-events,
no `allow-popups`/top-navigation, parent `frame-src 'self'`).

### 8.4 Slides and .pptx (`askdb/md.py`, `askdb/slides.py`, `slides.js`)

One deck model serves the viewer and the file, so the preview is what downloads:

```
Deck  = {"title": str, "source": "block"|"auto", "slides": [Slide…]}          ≤ 40 slides
Slide = {"title": str, "kind": "title"|"content", "subtitle"?: str, "blocks": [Block…]}
Block = {"type":"bullets","items":[{"text","level":0..2}]} | {"type":"para","text"}
      | {"type":"code","lang","text"} | {"type":"table","columns","rows","note"}
      | {"type":"chart","spec": <entry.chart>} | {"type":"note","text"}
```

Text fields keep inline Markdown (bold, italic, code, links as text).

- `slides.from_block(text, entry)`: split at lines that are exactly `---`; in each part the first
  heading is the title (none → first line); lists → `bullets`, paragraphs → `para`, fences →
  `code`, pipe tables → `table`; a line `{{chart}}` / `{{table}}` → the entry's chart / result
  (absent → `note` "넣을 차트가 없습니다." / "넣을 표가 없습니다."). The first part becomes a
  `title` slide when it has only a heading (+ one paragraph as subtitle).
- `slides.from_entry(entry, project_id)` (`block=auto`, any answer): 1) title slide: question
  (≤ 120 chars), subtitle `{date} · {project}`; 2) the answer text as slides: split at `##`
  headings (heading = slide title; text before the first heading → "요약"), paragraphs become
  level-0 bullets (cut at 300 chars), `html`/`slides` fences dropped; 3) "차트" slide if
  `entry.chart`; 4) "표" slides if `entry.result`; 5) "가정" slide if any; 6) "근거 SQL" slide.
- Fitting (both builders): more than 7 bullets or 12 table rows continue on a next slide titled
  "{title} (계속)"; tables: ≤ 8 columns (rest dropped with a note), ≤ 3 slides, then note
  "전체 n행 중 36행"; code ≤ 18 lines then "…"; chart with > 50 categories → table instead.
- `slides.to_pptx(deck, project_id) -> bytes` (python-pptx 1.0.2): 13.333 × 7.5 in; blank layout;
  own shapes. Content slide: title box x .6 y .45 w 12.13 h .9, 28 pt bold `14171C`; accent rule
  x .6 y 1.42 w 1.2 h .05 `1D4ED8`; body box x .6 y 1.7 w 12.13 h 5.1; bullets 20 pt (≤ 6 lines) /
  18 pt (7), level indent .35 in, level-1/2 16 pt `4A5160`; para 18 pt; code 12 pt Consolas on
  `F5F6F8` box; table: header fill `F5F6F8` bold 12 pt, body 12 pt, numbers right-aligned with
  thousands separators, hairline `E2E5EA`; footer y 7.0: left "askdb · {project}" 10 pt `667085`,
  right page number. Title slide: title 40 pt bold at y 2.6, subtitle 18 pt `667085`, accent rule
  above the title. Fonts: "맑은 고딕" set as Latin **and** East Asian typeface (`a:ea` added
  through lxml), so Korean does not fall back per machine. Chart: native chart
  (`CategoryChartData`; `COLUMN_CLUSTERED` for bar, `LINE_MARKERS` for line) x .6 y 1.7 w 12.13
  h 5.0, series colours `257DE0 F47230 00B894 F2A600 EE7FAC 008A17 6A4CE2 EC4647`, legend at the
  bottom when > 1 series, data labels when 1 series and ≤ 12 points, number format `#,##0.##`,
  `None` values left empty. Two charts/tables on one slide: stacked halves. Inline bold/italic →
  runs; inline code → Consolas run.
- Viewer (`slides.js`, `deck` component): stage `aspect-ratio: 16/9`, `container-type:
  inline-size`, sizes in `cqw` (title 3.3, body 2.2, code 1.5) so it scales without inline
  styles; always light "paper" (`.paper` redefines `--bg`, ink and `--s*` to the light values:
  the file is white); border `--line`, radius 8. Bar under it: ◀ `n / N` ▶ · `전체 화면`
  (`requestFullscreen` on the stage wrapper) · `PPTX 받기` (plain `<a href=…/deck.pptx download>`).
  Keys on the focused stage: ← → PageUp PageDown Home End; in full screen also Space, Esc. A
  ```` ```slides ```` block shows the viewer in place (deck fetched when first visible; while
  loading, a 16:9 skeleton; on error the block falls back to a code block with the message). The
  evidence button `슬라이드` toggles the same viewer for `block=auto` under the answer.
- Packaging: `pyproject` dependency `python-pptx>=1.0.2`; `exe/askdb.spec`: `submodules("pptx")`,
  `submodules("xlsxwriter")` (chart workbooks), `"lxml._elementpath"`, `collect_data_files("pptx")`
  (its default template), `copy_metadata("python-pptx")`; `exe/smoke_test.py` downloads one
  `deck.pptx` from the frozen build and opens it with `pptx.Presentation`.

### 8.5 Saved report file

`chart.write_report` uses `md.to_html(text)` (escaped output of the same block parser: headings,
lists, tables, code as `<pre>`, links as text + URL) instead of `<br>` substitution; `html` and
`slides` fences appear as code.

## 9. Front-end structure

Static files (the test's allow-list): `index.html`, `app.css` (tokens, components, both shells,
existing views), `chat.css` (thread, md, code, preview, deck, steps), `explorer.css`, and scripts
`app.js ui.js explorer.js ask.js markdown.js code.js slides.js chart.js sources.js review.js
sql.js settings.js`. Import rule unchanged (`./name.js` only).

- `index.html`: `#rail` (project button, `nav#tabs`, theme toggle, settings link), `aside#panel`
  + `#split`, `main#main` (banner, the six sections), `footer#statusbar`, `dialog#drawer`,
  `dialog#dlg`, `#menu`, `#toasts`, `#tip`; three stylesheet links; no inline style or script.
- `app.js`: state (`chats: {rev, nodes, running}`, `cid`, `chat`), routing (§5.1), polling and
  `BroadcastChannel`, `UI_KEY` preferences, mode/theme, shell painting (rail, status bar, drawer),
  `app.openWindow`, `app.openExternal`, `app.loadChats`, `app.loadChat`, `app.mutateChats(fn)`
  (runs a request, reloads the tree, broadcasts).
- `ui.js`: existing helpers + `openMenu`, `tooltip` wiring, `splitter`, `codeBlock` with
  highlighting, `mark(before, match, after)`, `seconds(n)` ("1분 12초").
- Invariants kept and tested: no `innerHTML`/`srcdoc`/`DOMParser`/… (today's ban list), `h()`
  never sets `style`, positions only through CSSOM properties; additionally banned strings
  `allow-scripts`, `allow-same-origin`, `allow-top-navigation`, `allow-popups`; `window.open`
  only in `app.js`; `localStorage` only in `app.js` with `MODE_KEY`, `THEME_KEY`, `UI_KEY`;
  every `h("iframe"` call carries `sandbox: ""`; CSS files have no `@import`/`url(`.
- No JS runtime exists on the build machine (`node` absent **[verified]**), so the scripts have
  no unit tests; they are covered by the static checks, by the server tests of every route they
  call, and by the scripted browser QA with the showcase conversation (work order Q1).

## 10. Standalone window and the session token (F9)

- `osdep.app_browser() -> str | None`: Windows: `msedge.exe` then `chrome.exe` under
  `%ProgramFiles(x86)%`, `%ProgramFiles%`, `%LocalAppData%` (`Microsoft\Edge\Application`,
  `Google\Chrome\Application`); macOS: `/Applications` and `~/Applications` `Microsoft Edge.app`,
  `Google Chrome.app` (`Contents/MacOS/<name>`); Linux: `which` `microsoft-edge`,
  `google-chrome`, `chromium`, `chromium-browser`.
- `web.open_ui(url, window)`: `window == "app"` and a browser found → `subprocess.Popen([exe,
  f"--app={url}", "--window-size=1280,860"], …detached, no pipes)`; on `OSError` or no browser →
  `webbrowser.open(url)`. The user's normal browser profile is used (no `--user-data-dir`), so
  the cookie is shared with windows opened by 새 창 and company policies stay in force.
- Choice: `serve(workspace, port, open_browser, window="browser")`; `desktop.main` passes
  `"app"`; `askdb web --window app|browser`; `ASKDB_WINDOW=app|browser` overrides both.
- **Token**: the launched URL carries a **one-time ticket**, not the session token:
  `/?ticket=<token_urlsafe(32)>`, valid 60 s and for one use; `index` exchanges it for the session
  cookie and redirects to `/` (so the window, its history and the `--app` command line never
  hold the session token). `/?token=` keeps working and the terminal still prints that address
  for reopening by hand. A used or expired ticket shows the 세션 page (its text gains "askdb 창에
  표시된 주소로 다시 여세요." for the packaged build).
- **새 창** inside the app window: the same `window.open(…, "popup,…")`; Chromium opens another
  chrome-less window of the same profile, signed in by the cookie. In the fallback browser it is
  a popup window.
- The page does not depend on the window kind; the app window simply shows desktop or app mode
  by its width. `desktop.STARTING` says "잠시 후 askdb 창이 열립니다."
- **[unverified]**: `--app` on the company Windows PC (Edge policy may disable it; a failed
  hand-off cannot be detected after `Popen`), and Edge already running. Checked in Q4;
  `ASKDB_WINDOW=browser` is the documented way back.

## 11. File-by-file change list

| File | Change |
|---|---|
| `askdb/chats.py` (new) | §6.1, §6.3, export, search |
| `askdb/md.py` (new) | `fences(text)`, `blocks(text)`, `inline(text)`, `to_html(text)`, `plain(text)` |
| `askdb/slides.py` (new) | deck builders, `to_pptx` |
| `askdb/config.py` | `.gitignore` template + `chats/`; `Project.chats` path |
| `askdb/chart.py` | `write_report` uses `md.to_html`; CSS for headings/lists/tables in `PAGE` |
| `askdb/agent.py` | `FORMAT`, `SYSTEM`, `REPORT_TOOL` description, `digest` |
| `askdb/mcp_server.py` | `report` docstring |
| `askdb/textmode.py` | `RULES`, `read` (§7.2), `converse(…, on_phase)`, thread calls |
| `askdb/backends.py` | `CliSession`, `run_cli` on top of it, `start_lock`, F3, F4, F6, `ask_cli(on_phase)`, per-question deadline |
| `askdb/osdep.py` | `app_browser()` |
| `askdb/web.py` | `Hub`/`Ask`, §6.2 routes, `run_ask`, per-route headers, `frame-src 'self'`, tickets, `open_ui`, `serve(window=)`, removal of the old chat routes |
| `askdb/cli.py`, `askdb/desktop.py` | `--window`; `"app"`; text |
| `askdb/static/*` | §9 (new: `chat.css explorer.css explorer.js markdown.js code.js slides.js`; rewritten: `index.html app.css app.js ask.js`; extended: `ui.js`; adapted: `sources.js review.js sql.js settings.js`) |
| `pyproject.toml`, `askdb/__init__.py` | 0.6.0, `python-pptx` |
| `exe/askdb.spec`, `exe/smoke_test.py`, `exe/README.txt` | §8.4 packaging, app window text |
| `README.md` | 웹 화면 (conversations kept on disk, windows, `ASKDB_MAX_ASKS`, `ASKDB_WINDOW`, formats, where chats are stored and what they contain) |
| `tests/` | below |

## 12. Tests

- `tests/test_chats.py`: create/rename/move/pin/delete; cycle, depth and limit refusals; ids that
  are not ids; order of nodes; append + reload from disk (restart); damaged last line; damaged
  index rebuilt; trash and its purge; history window and digest rules; search (Korean NFC/NFD,
  case, snippet bounds, 50 cap); export text; estimates for 0/1/3/50+ samples; file modes (POSIX);
  every written file names its line ending (the existing repo-wide test must keep passing).
- `tests/test_slides.py`: `md.fences` vectors (nested longer fence, `~~~`, unclosed, indented 4 =
  not a fence, `html` index order); `md.blocks`/`inline`; `to_html` escapes `<script>`; deck from
  a block (title slide, `{{chart}}`, `{{table}}`, missing ones, continuation, 40-slide cap); auto
  deck; `to_pptx` opens with `pptx.Presentation`, slide count, 16:9 size, native chart present
  with the series values, table cells, `a:ea` typeface set, Korean text round-trips.
- `tests/test_backends.py`: `textmode.read` cases (§7.2); text mode with two turns starts **one**
  `serve` (fake log) and runs twice; server died between turns → reopened once; per-question
  deadline; phases reported in order for tool mode and text mode; two `ask_cli` at once with a
  fake that lists `other_srv` both succeed (F3); the loop stays responsive while `finish` runs a
  slow query (F4, with a patched `run_query` that sleeps in the thread); prompts contain `FORMAT`.
  Fake CLI: `FAKE_DELAY` seconds before answering; text mode answers with a fenced Markdown
  `answer`.
- `tests/test_web.py`: the chat tests rewritten on the new routes; persistence across two
  `create_app` instances on one workspace; three conversations answering at once, the fourth
  queued (`phase: queued`, `ahead`), cancel while queued, `queue_full`; second ask in one
  conversation → 409; sync refused while asking and the reverse; delete refused while answering;
  `rev` and `nodes: null`; search/export/deck/pptx routes (status, types, disposition); preview
  route: headers exactly as §8.3, other routes still `frame-ancestors 'none'` + `DENY`, wrong
  `n` → 404, wrap of a fragment; guard still refuses cross-site, no cookie, wrong ids; tickets
  (one use, expiry, token still works); `open_ui` picks app/browser/fallback (patched `Popen`,
  `app_browser`); timing recorded only for successes; lifespan cancels all asks.
- `tests/test_static.py` (moved from `test_web.py` and extended): §9 invariants.
- `tests/test_osdep.py`: `app_browser` per platform with patched environment and file system.
- `tests/make_showcase.py` (helper, not collected): writes a conversation exercising every
  Markdown construct, each highlighted language, an `html` block (with a script, an external
  image and a meta refresh that must not work), a `slides` block with `{{chart}}`/`{{table}}`,
  a long table, an error entry and a stopped entry — the fixture for the browser QA.
