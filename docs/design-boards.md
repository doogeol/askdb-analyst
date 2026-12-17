# Design and work order: schedule blocks in notes — 칸반 보드 · 타임라인 (branch `wiki-boards`, 2026-12-17)

Request: "in new notes or the wiki, also make charts that show schedules as a kanban board and a
timeline, like GitHub Projects." Two fenced blocks, ```` ```kanban ```` and ```` ```timeline ````, hold
one plain-text schedule that is drawn as `보드`, `타임라인` or `표`, edited in the drawn view, written
by the AI, gathered across notes in `일정 모아보기`, and drawn without scripts in share/export/PDF.

House rules hold unchanged: strict CSP (`script-src 'self'; style-src 'self'`), no `innerHTML`, no
`style` attribute (positions only through `style.setProperty("--sc-…")`), DOM through `h()`, tokens
of `look.json` only, Korean UI text exactly as written here, no new dependency or download, the whole
suite green before and after, never push. The word for an employer is never used in UI text.

Two implementers: **P** (Python) and **J** (JavaScript/CSS). §9 is the file split, §10 the contract.

---

## 0. Decisions

| # | Decision |
|---|---|
| D1 | **One model, two fence names.** `kanban` and `timeline` have the same grammar and the same model (`Schedule`: meta, sections, items). The fence name only gives the default view (`kanban` → 보드, `timeline` → 타임라인) and the word for a section (`kanban`: 열, `timeline`: 묶음). |
| D2 | **The view is stored only when the person changes it**, as a `보기: 보드\|타임라인\|표` meta line (zoom as `단위: 일\|주\|월\|분기`). Without the line the fence name decides. In `읽기`, the chat and `일정 모아보기` a switch is local and writes nothing. |
| D3 | **The text is the truth and is never rewritten by reading.** The parser is total (no input fails); every body line is kept as written; `serialise(parse(x)) == x` byte for byte, for any `x`. |
| D4 | **Minimal diff.** An edit made in the view rewrites only the affected line(s) (§2). The only whole-body rewrite is the one-time normalisation of a *foreign* body (task list or table, §1.5) on its first edit in the view. Typing in the Markdown source never normalises anything. |
| D5 | **All writes go through `ed.core.applyDoc`** as one range replacement = one undo record. Dirty flag, draft, autosave, sha/conflict, leave guard work unchanged. No server write path is added. |
| D6 | **`today` is an argument everywhere.** Parsers and renderers never read the clock (§6). |
| D7 | **Never code as the main view.** A block that cannot be drawn in the asked view falls back to `표` with a one-line reason; the source is behind `코드 보기` (app) or a closed `<details>` (export). |
| D8 | New modules only; edits to shared files are a handful of lines each (§9.3), because other agents are changing the wiki screens (dock panels, background AI jobs) at the same time. `askdb/boards.py` (dashboards) is not touched and the name `boards` is not reused. |
| D9 | Editing happens in `편집` (block view) and the `나란히` preview. `읽기`, chat answers and proposals are read-only. |

**Later (not in this pass):** dashboard card kind (§7.4), editing in `읽기`, WIP limits, per-card
colours, assignee names with spaces, dependency drawing in the app's timeline beyond straight
elbows, drag to reorder columns (the menu moves them), drag between two blocks, a saved filter in
`일정 모아보기`, ICS export, recurring items, hours (dates are whole days).

---

## 1. Grammar

A body is lines. Each line is exactly one of: meta, section, item, sub-line, blank, **unknown**.
Unknown lines are kept where they stand and shown nowhere (a count is in the view's menu:
`읽지 못한 줄 N개` → opens the source).

````markdown
```kanban
제목: 3월 출시 준비
## 할 일
- 로그인 화면 시안 [[디자인/로그인 화면]] @김민수 #디자인 2026-03-20 !높음
  - [x] 색 대비 확인
  - [ ] 아이콘 정리
  메모: 시안 2안으로 진행
- 결제 오류 수정 @이서연 #버그 2026-03-10~2026-03-14 40% ^pay
## 진행 중
- 베타 시험 2026-03-15~2026-03-25 <^pay
## 완료
- ◆ 출시 2026-03-31
```
````

### 1.1 Lines

| Line | Form (after ≤3 spaces of indent unless said) | Notes |
|---|---|---|
| meta | `키: 값`, only **before the first section or item**; keys `제목`, `보기`, `단위`, `완료` (also `title`, `view`, `zoom`, `done`) | another key there is unknown (kept). `완료: 열 이름` names the done section; default: a section named `완료`, `끝`, `Done` (case-insensitive). |
| section | `## 이름` (also read: `# 이름`, `### 이름`, `[이름]` alone on a line) | items before the first section belong to the unnamed section (drawn as `미분류` only if it has items). |
| item | `- ` or `* ` then optional `[ ] `/`[x] `, optional `◆ ` (also read: `<> `), then **title**, then **trailing tokens** | indent 0–3. `[x]` = done regardless of section. `◆` = milestone. |
| sub-line | a line indented ≥2 more than its item, directly under it (no blank between) | `- [ ] 글`/`- [x] 글` = checklist row; `메모: 글` = note; `[[노트]]` alone = link; anything else = unknown sub-line (kept, moves with its item). |
| blank | only whitespace | ends an item's sub-lines. |

### 1.2 Trailing tokens

Tokens are read **from the end of the item line backwards**; the first word that is not a token ends
the scan and everything before it is the title, verbatim (so `#3 이슈 정리 #버그` has title `#3 이슈 정리`).
A word is separated by spaces or tabs; `[[…]]` is one word even with spaces inside.

| Token | Field | Rule |
|---|---|---|
| `@이름` | `assignees[]` | 1–40 chars, no space. |
| `#라벨` | `labels[]` | 1–30 chars, no space. |
| `YYYY-MM-DD` | `end` (마감일) | a real calendar date, years 1900–2199; else it is title text. |
| `YYYY-MM-DD~YYYY-MM-DD` | `start`, `end` | no spaces around `~`. `end < start` is kept as written and flagged `warn: "range"` (drawn as one day at `start`, marked `날짜 확인`). |
| `!높음` `!보통` `!낮음` | `priority` | also read `!high !mid !low !긴급`(=높음). Any other `!…` is title text. |
| `NN%` | `progress` | integer 0–100. |
| `^id` | `id` | `[A-Za-z0-9가-힣_-]{1,24}`. |
| `<^id` | `after[]` | this item follows that one (dependency). An id that names nothing is kept and ignored. |
| `[[노트]]`, `[[노트\|글]]` | `link` | the first one counts. |

A repeated single-value token: the one nearest the end wins; the others are kept as tokens (not
title) and reported as `warn: "repeat"`. A title word that looks like a token is written with a
leading backslash (`\#1`, `\2026-03-01`); the backslash is dropped on display. No short dates
(`3/20`, `03-20`): resolving them needs a clock.

### 1.3 Model (`schedule.plain(model)` — the JSON both languages must produce identically)

```json
{"lang": "kanban", "form": "native", "meta": {"title": "…", "view": "board|timeline|table|null", "zoom": "day|week|month|quarter|null", "done": "…|null"},
 "sections": [{"name": "할 일", "line": 1, "done": false}],
 "items": [{"line": 2, "last": 5, "section": 0, "title": "…", "checked": null, "milestone": false,
            "assignees": [], "labels": [], "start": null, "end": "2026-03-20", "priority": "high|mid|low|null",
            "progress": null, "id": null, "after": [], "link": null,
            "checks": [{"line": 3, "done": true, "text": "…"}], "notes": ["…"], "warn": []}],
 "unknown": [7]}
```

`line`/`last` are 0-based body line indexes (`last` = the item's last sub-line). `section` is an
index, `-1` for the unnamed one. Offsets are never part of `plain` (UTF-16 vs code points differ).
Derived, not stored: `done(item)` = `checked === true` or its section is the done section or
`progress === 100`; `status(item)` = section name for `kanban`; for `timeline`: `완료` / `진행 중`
(progress > 0 or `start ≤ today ≤ end`) / `예정`; `overdue(item, today)` = `end < today` and not done.

### 1.4 Limits

500 items, 20 sections, 20 checklist rows per item, body 200,000 chars. Over a limit the block is
read-only and shown as `표` (first 500 rows) with `항목이 많아 표로만 보여 줍니다.`

### 1.5 Foreign bodies (`form`)

Detected only when the body has **no `##` section and no meta line**:

| `form` | Detection | Reading |
|---|---|---|
| `tasks` | every non-blank top-level line is `- [ ] …` / `- [x] …` | items with `checked`; two virtual sections `할 일` / `완료`. Trailing tokens are read as usual. |
| `table` | the first two non-blank lines are a Markdown table head and rule | one item per row. Head cells map by name: `제목·이름·작업·할 일·항목`→title, `상태·열`→section (in `timeline`: `묶음·그룹·구분`), `담당·담당자`→assignees, `라벨·태그`→labels, `시작·시작일`→start, `끝·종료·마감·마감일·기한`→end, `우선순위`→priority, `진행·진행률`→progress. Other columns become notes `열 이름: 값`. |

Reading a foreign body writes nothing. **The first edit made in the view** replaces the whole body
by `canonical(model-after-the-edit)` in the same single `applyDoc` (one undo restores the original
bytes). The view says so once: a toast `목록을 보드 형식으로 바꿨습니다 · 실행 취소로 되돌릴 수 있습니다`.
Lines of a foreign body that were not understood are kept verbatim at the end of the body.

### 1.6 Canonical form (new lines, normalisation, AI repair)

Meta lines in the order `제목`, `보기`, `단위`, `완료` (only those set); sections as `## 이름` in order,
no blank lines between; an item as
`- ` `[x] `? `◆ `? title ` [[link]]` ` @a…` ` #l…` ` start~end | end` ` !높음|!보통|!낮음` ` NN%` ` ^id` ` <^id…`
with single spaces; checklist rows as `  - [ ] 글`; notes as `  메모: 글`. `\n` line ends, no trailing
newline. Section names and titles are single-line (newlines → space), trimmed.

---

## 2. Edits as text operations

Every edit is `edit(model, op) -> {at, del, ins} | null` over the **body** (offsets in the caller's
own string units); the caller adds the body's document offset. `null` = nothing to change (no
history record). Line ends: a rewritten or inserted line takes the `\r` of the line it replaces or
follows, so a CRLF file stays CRLF.

| `op.kind` | Text effect (nothing else changes) |
|---|---|
| `move` `{item, section, before}` | the item's lines `line..last` are cut and put before item `before` of the target section (or after its last item / right after the `##` line). One replacement over the smallest line range covering both places; the lines between are re-emitted byte for byte. Moving into or out of the done section does not touch `[x]`. |
| `dates` `{item, start, end}` | only the date token's characters change. No token yet: ` start~end` (or ` end`) is appended after the last non-space character. `start: null` keeps a single date. |
| `set` `{item, field, value}` | `title`: the title span only. A token field: that token's characters; a new token is appended at the line's end; a removed token goes with the one space before it. `checked`: the `[ ]`/`[x]` character (added as `[x] ` after the bullet if absent). `milestone`: `◆ ` added/removed. |
| `check` `{item, row}` / `checkAdd` / `checkDel` / `checkText` | one sub-line: the box character, an inserted line after `last`, a removed line, or its text. |
| `add` `{section, fields}` | one canonical line inserted after the section's last item (or its `##` line; for the unnamed section, after the last meta line). |
| `remove` `{item}` | lines `line..last` and their line ends. |
| `sectionAdd` `{name}` / `sectionRename` / `sectionMove` `{section, to}` / `sectionRemove` | one `## 이름` line appended at the end / the name span / the section's whole line range moved / the `##` line removed (only when the section is empty; the UI refuses otherwise: `카드가 있는 열은 지울 수 없습니다.`). |
| `meta` `{key, value}` | that meta line's value; a new line goes at its canonical place among the meta lines; `value: null` removes the line. |

On a foreign body every op returns the whole-body replacement of §1.5. A `tasks` body with a
virtual section and op `set checked` is **not** foreign for that op: ticking a box changes one
character, as `ed.toggleTask` does.

---

## 3. The view in a note (J)

### 3.1 Hooks (exact places)

| Where | Change |
|---|---|
| `markdown.js` `blockNode`, default case, next to the `ctx.diagram` line (~923) | `if (top && (block.lang === "kanban" \|\| block.lang === "timeline") && ctx.schedule) return ctx.schedule(block.text, block.lang, block);` and the `ctx` comment at the top. Without the hook it stays a code block. |
| `wiki.js` `renderText` → `ctxOf` (after `diagram:` ~1175) | `schedule: (code, lang, block) => scheduleNode(code, lang, { today: todayLocal(), line: block.line, edit: extra.onSchedule, open: (target) => go(target), mode: extra.live ? "edit" : "read" })`. |
| `wiki.js` `renderEditing` (~2116) | pass `onSchedule: (line, make) => scheduleChange(edit, line, make)` beside `onTask`. `scheduleChange` (new, ~15 lines, in `wiki.js` next to `renderEditing`): in the block view calls `edit.blocks.scripted(line, run)`, else runs at once. |
| `wikiblocks.js` `createBlocks` | new `scripted(line, run)`, a copy of `task(line)` (~411) with `run(line)` in place of `onTask(line)`: closes the open window, shifts `line` by `was.delta`, runs, draws, focuses. And in the click handler (~697) add `.sc-view` to the `closest("button, input, …")` test so a click inside the view never opens the block as text. |
| `wikiedit.js` | `SCHEDULES = {kanban: …, timeline: …}` samples beside `DIAGRAMS`; `schedule(kind)` beside `diagram(kind)` (same body, fence name = kind); two `SLASH` rows after `순서 다이어그램`: `["칸반 보드", "kanban board 보드 일정", inPlace(() => schedule("kanban"))]`, `["타임라인", "timeline roadmap gantt 일정 로드맵", inPlace(() => schedule("timeline"))]`; in `diagramMenu` two items after `구조도`: `칸반 보드` (`wk-diagram-kanban`), `타임라인` (`wk-diagram-timeline`); `cmd.schedule`. No new toolbar button (the one-row toolbar is full). |
| `ask.js` answer `ctx` (beside `diagram:` ~1239) | `schedule: (code, lang) => scheduleNode(code, lang, { today: todayLocal(), mode: "read" })`. |
| `index.html` | `<link rel="stylesheet" href="/static/schedule.css">`. |

The samples (dates are written by `schedule(kind)` from `opts.today?.() ?? todayLocal()` — the
editor's one clock read, outside parser and renderer): kanban = `## 할 일` with one card `새 카드`,
`## 진행 중`, `## 완료`; timeline = `단위: 주`, `## 1단계` with `- 작업 1 <today>~<today+6>` and
`- ◆ 마일스톤 <today+13>`.

### 3.2 How a write happens

`scheduleNode` never trusts the `code` it drew from. On an edit it calls
`opts.edit(line, make)`; `scheduleChange` then, inside `ed.core.later`: reads `ed.value()`, finds the
fence that opens at document line `line` (must be ```` ```kanban ````/```` ```timeline ````, else toast
`글이 바뀌어 다시 그렸습니다.` and redraw), takes its body and offset, calls `make(body)` → `{at, del, ins,
focus}` (parse + `edit`), and runs
`edit.ed.core.applyDoc({ at: bodyAt + at, del, ins, before: [a, a], after: [a, a] })` with `a` = the
changed line's start. A `false` return (composition pending is queued by the core; a mismatch is
refused) → the same toast. The redraw is the ordinary one (`changed` → preview / block draw).
After the redraw the view restores focus from a module-level `{line, item, part}` set by `focus`.

`AI 제안` marks, the 60,000-char parts (`partsOf`), `blankTitle` and `[[` link marking do not change
line numbers, and `block.line` is the document line; a test pins this with a note longer than
`WHOLE`.

### 3.3 Frame (all views)

```
[제목]                      [보드|타임라인|표]  [단위 ▾]*  [＋ 카드]  [⋯]
```
Segment `aria-label="보기"`; `단위` only in 타임라인 (`일 · 주 · 월 · 분기`); `⋯` menu: `열 추가`(kanban) /
`묶음 추가`(timeline), `마크다운으로 편집` (block view: opens the block's text window; else moves the
caret to the fence), `읽지 못한 줄 N개`, `지원하는 문법` (dialog, `pre.wt-preview`, the §1 summary).
Read mode shows only the segment and `단위`. Root: `div.sc-view[data-lang][data-view]`,
`role="group"`, `aria-label="일정: <제목>"`. One `div.sr[role=status][aria-live=polite]` per view
announces every edit (`'결제 오류 수정'을 진행 중 열로 옮겼습니다`, `마감일 2026-03-16`).

### 3.4 보드

- Columns side by side (`min-width: 240px`, horizontal scroll with the existing scroll fade),
  head `이름 N`, a `⋯` (`이름 바꾸기`, `왼쪽으로`, `오른쪽으로`, `열 지우기`), foot `＋ 카드 추가`
  (an inline one-line input; Enter adds and keeps the input open, Esc closes).
- Card: title (link glyph when `link`), then one meta row: label chips, `@담당`, date (`3월 20일`,
  with the year when not `today`'s year; `기한 지남` word + danger token when overdue), priority word
  (`높음`/`낮음`; `보통` not shown), `2/5` checklist count, `40%`. Colour never alone: every state has
  its word. A label's colour is `sc-l1…8` by FNV-1a 32 of the label mod 8 (same function both sides).
- Pointer: press-and-move 6px starts a drag (Pointer Events, `setPointerCapture`; the card follows
  through `--sc-dx/--sc-dy`; a drop line shows the place); release writes one `move`; Esc cancels.
  Touch: after a 350ms hold.
- Keys on a card (roving tabindex; arrows move focus between cards and columns):
  `Enter` opens the card; `Alt+←/→` moves it to the neighbouring column (same index or last);
  `Alt+↑/↓` reorders; `Space` ticks its `[ ]` if it has one; `Delete` removes it (toast `카드를
  지웠습니다` with `실행 취소`). The card's `⋯` → `옮기기` lists every column: the full non-drag path.

### 3.5 Card dialog (`openDialog`, title `카드`)

Fields: `제목`, `열` or `묶음` (select), `담당자` (comma-separated, datalist of the block's names),
`라벨`, `시작일`, `마감일` (`<input type="date">`), `우선순위` (`없음·높음·보통·낮음`), `진행률` (0–100),
`마일스톤` (checkbox; hides `시작일`), `연결 노트` (text with the `[[` page list), `앞선 항목` (select of
items with or given an `^id`; an id is made as `a1`, `a2`… when needed), `체크리스트` (rows with
box, text, `지우기`; `＋ 항목`), `메모`. Footer: `지우기`, `닫기`, `저장`. `저장` applies the changed fields
as **one** `applyDoc` (ops composed on the model in order, one replacement over the touched line
range) → one undo. Validation in place: `마감일이 시작일보다 빠릅니다.`

### 3.6 타임라인

- Grid: left column of names (sticky), right a scrolling day axis. Day width by `단위`: 일 32px,
  주 12px, 월 4px, 분기 1.5px. Range: the earliest start (or end) to the latest end, widened to whole
  units, plus one unit each side, always containing `today` if it is within 60 days of the range.
  Header: two rows (`2026년 3월` / day numbers, `N주` Monday-first ISO weeks, months, `1분기`).
  Weekend shading only at 일/주. The `오늘` line with its word on top.
- Rows by section (`묶음` head rows, collapsible, state local), one item per row in text order. A
  bar from `start` to `end` inclusive; `progress` fills its left part; a single date = a one-day
  bar; `◆` = a diamond at `end`; an item with no date gets a row with `날짜 없음` and a `날짜 넣기`
  button (edit mode). `after` = an elbow line from the predecessor's end to this start; drawn in
  danger colour with `순서 확인` in the row when this starts before that ends.
- Pointer: drag the bar = move both dates; drag an 8px end handle = `start` or `end`; snaps to days;
  a tooltip chip shows `3월 10일 ~ 3월 14일 (5일)`; release writes one `dates`; Esc cancels.
- Keys on a bar (a `button`, label `결제 오류 수정, 3월 10일부터 3월 14일까지, 40%`): `←/→` move by a
  day (`Shift` = 7 days); `Alt+←/→` change `start`; `Alt+Shift+←/→` change `end`; `Enter` opens
  the card; `↑/↓` next row. Each press is one write, announced.
- Not drawable (no dated item, or a span over 1,100 days at any unit): `표` is shown with
  `날짜가 있는 항목이 없어 표로 보여 줍니다.` / `기간이 너무 길어 표로 보여 줍니다.`

### 3.7 표

`simpleTable`-styled table: `제목 · 열(묶음) · 담당자 · 라벨 · 시작일 · 마감일 · 우선순위 · 진행률`; empty
columns are left out; in edit mode a row's title is a button that opens the card. Sorting: later.

### 3.8 Empty and failed

No items: `카드가 없습니다.` + `＋ 카드` (edit) in 보드; `항목이 없습니다.` otherwise. The parser cannot
fail; a view that throws is caught by `scheduleNode`, which shows `표`, and if that throws too,
`일정을 그리지 못했습니다.` + `코드 보기` (`codeBlock`).

---

## 4. AI (P)

| Piece | Design |
|---|---|
| Chat rule | `schedule.RULE` ("[일정 보드] …": when to use which fence, the §1 grammar in 8 lines, one kanban and one timeline example, "날짜는 YYYY-MM-DD 로만, 모르는 날짜는 지어내지 않고 비워 둔다", "표나 글머리 목록으로 흉내 내지 않는다") goes with a question matching `schedule.ASKED` = `칸반\|간트\|타임라인\|로드맵\|일정표\|일정 ?보드\|보드로\|kanban\|gantt\|timeline\|roadmap`. `schedule.extra_hook(project, hub, node, data)` as `diagram.extra_hook`. Registered by the new `web_wiki_schedule.register` with `ctx.extra_hooks.append` and `ctx.plain_hooks.append` + `plainchat.mark` — the lists in `web.py` are not edited. |
| Wiki rule | `schedule.wiki_rule(ask) -> str`: a 4-line `WIKI_RULE` when `ASKED` matches the request, else `""`. One edit in `wiki_ai.prompt_for`: `diagram=diagram.WIKI_RULE + schedule.wiki_rule(ask)`. `EDIT`/`NEW`/`OUTLINE`/`SECTION`, `SYSTEM` and `FORMAT` are not edited. |
| Repair (wiki) | `schedule.repair_text(markdown) -> (text, changed)` on the body `wiki_ai.parse` returns: for each top-level `kanban`/`timeline` fence (`md.fences`), `repair(body, lang)` = read leniently and, **only if a repair rule fired**, write `canonical`. Rules: a JSON body (`{"columns":[{"name","cards":[…]}]}` or a list of objects with title/status/start/end keys) → model; `tasks`/`table` forms → model; dates `2026/3/5`, `2026.03.05`, `2026년 3월 5일` → ISO (only with a year); `start - end`, `start → end`, `start ~ end` with spaces → `start~end`; `(담당: 이름)` → `@이름`; full-width `：`→`:` in meta. A fence with no items after repair is replaced by nothing but its unknown lines as a paragraph. A valid body is left byte for byte. |
| Repair (chat) | An answer's text is not rewritten (answer hooks cannot, and the stored answer must stay what the model said). The same lenient rules run in `read()` on both sides, so the chat and the share file draw the repaired model; `위키에 보내기` keeps the fence and the note's first view edit normalises it. |
| Fallback | Per D7: 표, never code. |

`read(body, lang)` = `parse` + the lenient rules (never used for writing minimal diffs);
`parse` is the strict §1 reader the editor uses. Views call `read` in read mode and `parse` in edit
mode; when they differ in edit mode the view offers `형식 정리` (one `applyDoc` with `canonical(read(body))`).

---

## 5. `일정 모아보기` (P endpoint, J screen)

**Endpoint** `GET {base}/wiki/schedule?today=YYYY-MM-DD&folder=<path>` (read-only, in
`web_wiki_schedule.py`, through `ctx.blocking(refused, schedule.gather, project, today, folder)`):

```json
{"today": "2026-12-17", "truncated": false,
 "items": [{"path": "계획/3월 출시.md", "note": "3월 출시", "block": 1, "line": 14, "item": 3, "lang": "kanban",
            "board": "3월 출시 준비", "title": "…", "status": "진행 중", "done": false, "overdue": true,
            "start": null, "end": "2026-03-20", "assignees": ["김민수"], "labels": ["디자인"],
            "priority": "high", "progress": 40, "milestone": false}],
 "facets": {"folders": ["계획"], "assignees": ["김민수"], "labels": ["디자인"], "statuses": ["할 일", "진행 중", "완료"]}}
```

Only items with a date. Skipped: `index` pages, rejected pages, anything `wiki.pages` does not
list. Titles, names and labels pass `wiki.redact`. `line` is the fence's opening line as the
editor numbers it (a test with front matter pins it), `item` the index in the block. Cap 2,000
items (`truncated`). `today`: the browser's local date; the server takes it only if it is within
one day of `dt.date.today()`, else uses its own (askdb runs on the person's own PC, so both are
the person's calendar). Sorted by `end`, then path, then line. No cache in this pass (a few
hundred notes parse in milliseconds; measure in the test with 300 notes < 1s).

**Screen** `wikischedule.js` `openSchedule(app, { open })`, a wide dialog like `openDue`, title
`일정 모아보기`. Entry: a quiet small button `일정 모아보기` (`data-key="wk-schedule"`, glyph `history`)
in `.wk-sidetools` after `점검할 노트` (`wiki.js` ~150) — one line plus the `showSchedule` const.
Bar: `폴더` select, `담당자` select, `라벨` select, `상태` select (each with `전체`), `끝난 항목 숨기기`
(checked), view segment `목록 · 타임라인`. Filters run in the browser on the one reply.
`목록`: groups `기한 지남 N`, `이번 주`, `다음 주`, `그 뒤`, `끝남` (weeks from the injected `today`,
Monday-first); a row = title button (closes the dialog, `open(path)`, then scrolls to
`[data-line="<line>"]` and flashes card `item`), `노트 · 보드`, `@담당`, date. `타임라인`: the §3.6
drawing in read mode with notes as 묶음 (`scheduleview.timelineNode(model, {today, mode: "read"})`
from a model built of the rows). Empty: `날짜가 있는 카드나 항목이 없습니다.` Read-only throughout.

---

## 6. Dates and `today`

| Side | Rule |
|---|---|
| Both | Dates are `YYYY-MM-DD` strings in the model; arithmetic on day numbers only (`date.toordinal()` / `Date.UTC(y, m-1, d) / 864e5`), never local-time `Date` math, so no DST or zone drift. Weeks are ISO (Monday first). |
| Python | `schedule.parse/read/edit/canonical` take no date. `schedule.gather(project, today: dt.date, …)`, `schedule_svg.figure_html(lang, body, today: dt.date \| None, number)`. Callers read the clock: the route (browser `today`, checked as in §5), and `faithful.View.__init__` (`self.today = dt.date.today()` once per export — the export's date). `md.to_html` passes `None`. With `None` there is no `오늘` line and no `기한 지남`. |
| JS | `schedule.js` and the drawing functions of `scheduleview.js` take `today` as an argument. `export const todayLocal = (now = new Date()) => …` (local calendar date, as `wikidue.js` `localDay`) is called only at the hook sites (`wiki.js` `ctxOf`, `ask.js`, `openSchedule`, the sample insert). Tests call the functions with a fixed string. |
| Export | The figure's caption prints `기준일 2026-12-17`, because a file is frozen and its `오늘` line is that day's. |

---

## 7. Static render (P)

### 7.1 `schedule_svg.figure_html(lang, body, today, number=1) -> (html, drawn)`

`<figure class="sc-fig">` + `<figcaption class="sc-cap">제목 · 기준일 …</figcaption>` + one
`<svg class="sc-svg" xmlns=… viewBox="0 0 W H" role="img" aria-label="…">` + `<details
class="sc-data"><summary>표로 보기</summary>` the 표 as an HTML table (through the caller's table
style) `</details>`. No script, no `style` attribute, no `foreignObject`, no link, no image; only
`g rect line path circle text title` with numeric geometry attributes, `text-anchor` and `class`.
Text is measured and wrapped with `look.wrap` / `look.fit_label` / `look.width` (as
`diagram_svg` does); every string through the module's one escaper. Colours only by class
(`sc-col`, `sc-card`, `sc-bar`, `sc-fill`, `sc-ms`, `sc-today`, `sc-grid`, `sc-dep`, `sc-late`,
`sc-t`, `sc-t2`, `sc-l1`…`sc-l8`), with `schedule_svg.page_css()` built from `look.colours(mode)`.

- 보드: columns of 220 wide, cards stacked (title ≤3 lines, one meta line), at most 6 columns
  across; more columns or more than 60 cards → `drawn = False` and the table is the main view.
- 타임라인: the §3.6 geometry at the block's `단위` (default: the smallest unit whose drawing is
  ≤ 1,000 wide), same fallbacks → table.
- `보기: 표` or a fallback: the `<details>` is replaced by the table itself (no SVG).

### 7.2 Wiring

| File | Edit |
|---|---|
| `faithful.py` `View.fence` | after the `diagram_svg.LANGS` test: `if lang in schedule.LANGS: return self.schedule(lang, text)`; `View.schedule` (5 lines, counts `schedules`/`schedules_table`) ; `self.today` in `__init__`; `TAGS`/`CLASSES` `\|= schedule_svg.TAGS/CLASSES` (figcaption, details, summary are already there); `attribute_ok`: one early line `judged = schedule_svg.attribute_ok(tag, name, value)` for `sc-` classes and the SVG's `aria-label`/`viewBox`; `css()` appends `schedule_svg.page_css()`. |
| `md.py` `Renderer.blocks` | beside the `diagram_svg.LANGS` branch: the same for `schedule.LANGS` with `today=None`. |
| `wiki_share.py`, `chat_share.py` | nothing if their checkers defer to `faithful.attribute_ok` and `faithful.TAGS/CLASSES` for unknown names (P verifies first; if a checker has its own list, add `schedule_svg` beside `diagram_svg` there — `wiki_share.py` line ~48 and ~110, `chat_share.py` ~69). |
| PDF (`htmlpdf.py`) | nothing: it prints the same HTML; `.sc-fig{break-inside:avoid}` is in `page_css()`. |

### 7.3 Chat

Live answers use §3 in read mode (`ask.js` hook); the view segment works locally. Share, export
and PDF use §7.1.

### 7.4 Dashboard cards — **later**

Not cheap: a pin kind needs `dash_objects` (kinds, sizes), `dashobj.js`/`dashcards.js` drawing, the
dashboard share checker and tests. In this pass a pinned answer text that contains a fence shows
it as its dashboard code block does today; no pin button is put on the view.

---

## 8. Security

- Card text reaches the DOM only as text nodes through `h()`; SVG text only through the escaper.
- A `[[link]]` is opened through the wiki's own `go(path)` after the usual lookup; no `href` is
  built from card text. Labels, names and ids never become class names, ids or attribute names
  (colour class = hash index; DOM ids are counters).
- Lengths are capped before drawing (title 200 chars shown, rest `…` with the full text in the
  dialog); limits of §1.4 bound the work; date parsing uses anchored patterns with fixed widths
  (no backtracking on a long line; lines over 2,000 chars are unknown lines).
- The endpoint is GET, reads only `wiki.pages`, redacts, and takes no path outside the project.

---

## 9. Files

### 9.1 P owns (new unless marked)

| File | Content |
|---|---|
| `askdb/schedule.py` | grammar: `LANGS`, `parse`, `read`, `serialise`, `canonical`, `edit`, `plain`, `repair`, `repair_text`, `to_rows`, `to_markdown_table`; derived `done/status/overdue`; `gather`; `ASKED`, `RULE`, `WIKI_RULE`, `wiki_rule`, `extra_hook`. No clock, no I/O except `gather`. |
| `askdb/schedule_svg.py` | `figure_html`, geometry, `TAGS`, `CLASSES`, `attribute_ok`, `page_css`. |
| `askdb/web_wiki_schedule.py` | `register(ctx)`: the GET route, the hook registration. |
| `tests/schedule_cases.json` | the shared fixture (§11) — P writes it, J adds cases through P's generator only by agreement. |
| `tests/test_schedule.py`, `tests/test_schedule_svg.py`, `tests/test_schedule_web.py` | §11. |
| edits | `faithful.py`, `md.py`, `wiki_ai.py` (2 lines), `web.py` (import + one name in the `web_*` tuple ~2605), share checkers only if needed. |

### 9.2 J owns (new unless marked)

| File | Content |
|---|---|
| `askdb/static/schedule.js` | the mirror of `schedule.py`'s grammar part: `LANGS, parse, read, serialise, canonical, edit, plain, done, status, overdue, dayNumber, dayOf`. No DOM, no clock: runs in `jsc`. |
| `askdb/static/scheduleview.js` | `scheduleNode`, `boardNode`, `timelineNode`, `tableNode`, the card dialog, drag and keys, `todayLocal`, `geometry(model, unit, today)` (pure, exported, tested in `jsc` — keep DOM imports out of the module's top level path that `geometry` needs, or put `geometry` in `schedule.js`). |
| `askdb/static/schedule.css` | `sc-*` only; tokens only; `prefers-reduced-motion` respected; works at 200% zoom and 360px width (columns scroll, timeline names column 120px). |
| `askdb/static/wikischedule.js` | `openSchedule`. |
| `tests/test_schedule_js.py` | §11 (the JS half; reads `tests/schedule_cases.json`). |
| edits | `markdown.js`, `wiki.js`, `wikiblocks.js`, `wikiedit.js`, `ask.js`, `index.html`. |

### 9.3 Expected conflict surface (shared files, keep each edit this small)

| File | Lines | Who |
|---|---|---|
| `markdown.js` | 1 + 1 comment | J |
| `wiki.js` | 2 imports, 1 `ctxOf` line, 1 `renderEditing` argument, `scheduleChange` (~15, one new function), 1 button + 1 const | J |
| `wikiblocks.js` | `scripted` (~10), 1 selector | J |
| `wikiedit.js` | samples (~12), `schedule()` (~8), 2 `SLASH` rows, 2 menu items, 1 `cmd` entry | J |
| `ask.js` | 1 import, 1 hook line | J |
| `index.html` | 1 link | J |
| `web.py` | 1 import name, 1 tuple name | P |
| `faithful.py` | ~12 | P |
| `md.py` | ~4 | P |
| `wiki_ai.py` | 2 | P |
| `wiki.css` | none (all styles in `schedule.css`) | — |

Add at the end of lists and next to the `diagram` precedent; do not reorder or reformat
neighbouring lines. Rebase before the final test run.

---

## 10. Contract between P and J

1. **Grammar**: §1 and §2 are the contract. Any doubt is settled by adding a case to
   `tests/schedule_cases.json`, never by a private rule on one side.
2. **Fixture shape** (UTF-8 JSON, `\n` and `\r` written as escapes):
   `{"parse": [{"name", "lang", "body", "plain"}], "read": [{"name", "lang", "body", "plain"}],
   "edit": [{"name", "lang", "body", "op", "out"}]` (`out`: the body after the edit, or `null`),
   `"canonical": [{"name", "lang", "body", "out"}], "geometry": [{"name", "lang", "body", "unit", "today", "bars": [{"item", "x", "w", "row"}], "todayX", "width"}]}`.
   Both sides must pass every case; `plain` is compared as parsed JSON (key order free).
   P delivers the first fixture (≥ 60 parse, ≥ 40 edit, ≥ 15 read, ≥ 10 geometry cases) **before**
   writing `schedule_svg.py`, so J can start from it.
3. **Geometry**: `x = (dayNumber(start) - dayNumber(rangeStart)) * dayWidth`, `w = (days) * dayWidth`,
   range and unit rules of §3.6; numbers rounded to 1 decimal. Python and JS agree through the
   `geometry` cases (the static SVG and the live view then match).
4. **Label colour index**: `fnv1a32(utf8(label)) % 8 + 1` (`dashobj.js` has the JS function,
   `dash_objects.fnv` the Python one).
5. **Endpoint**: §5 JSON exactly. **CSS class names** of the static figure (`sc-fig`, `sc-svg`,
   `sc-cap`, `sc-data`, and the SVG classes of §7.1) are P's; `schedule.css` styles the same SVG
   class names for the live timeline so both look alike, with colours from `look.css` variables.
6. **Strings**: every Korean UI string in this document is final; a new one is added to the doc.

Order of work: P fixture + `schedule.py` ‖ J `schedule.js` against the fixture → J views and hooks
‖ P svg, faithful, AI, endpoint → J `wikischedule.js` → both: browser check.

---

## 11. Tests

| # | Test | Where |
|---|---|---|
| T1 | Fixture: every `parse`/`read`/`edit`/`canonical`/`geometry` case, Python | `test_schedule.py` |
| T2 | The same cases in JS, run with JavaScriptCore (`jsc -m`, else `node`, else skip) exactly as `tests/test_chat_diagram.py` does (`ENGINE`, `needs_js`); a small runner script imports `schedule.js`, reads the cases from a file path argument and prints failures as JSON | `test_schedule_js.py` |
| T3 | Round-trip fuzz: 2,000 seeded bodies from an alphabet of grammar fragments, junk, CRLF, tabs, emoji, combining Hangul, ` `, unclosed `[[`; `serialise(parse(x)) == x` in Python; 300 of them sent to JS, where the same must hold **and** `plain` must equal Python's | both |
| T4 | Edit fuzz: random ops on random bodies; the result re-parses, the op's intent holds, and every line not named by §2 is byte-identical (a line diff is checked); Python and JS outputs are equal for 300 seeded (body, op) pairs | both |
| T5 | Exact diffs: for move (within, across, to an empty column, with sub-lines, across unknown lines), resize, move-bar, title, each token add/change/remove, checklist, add/remove, section ops, meta — the full expected text is written in the fixture | T1/T2 |
| T6 | Foreign: task list and table read without change; the first edit gives the canonical body; ticking a task-list box changes one character | T1/T2 |
| T7 | Dates: leap days, month/year ends, `end < start`, ISO week 53, a today outside the range, `today=None` export; a test greps `schedule.py`, `schedule_svg.py`, `schedule.js` for `date.today`, `datetime.now`, `time.time`, `new Date(`, `Date.now` and expects none (`scheduleview.js`: only inside `todayLocal`) | both |
| T8 | XSS: titles, labels, names, section names, notes and meta holding `<img src=x onerror=…>`, `"><script>`, `javascript:` links, `]]>`, `&#x3c;`, very long words: static HTML has them only escaped and passes the checkers; JS source test: no `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `style=`, `.style.` other than `style.setProperty("--sc-`/`removeProperty` in the four new JS files | `test_schedule_svg.py`, `test_schedule_js.py` |
| T9 | Export: a note and a chat answer with both blocks through `wiki_share` and `chat_share` — the faithful checkers accept the page, it holds `<svg class="sc-svg"`, no `<script`, no `style="`, and the table in `<details>`; fallbacks give a table; `md.to_html` draws them; counts are right | `test_schedule_svg.py` |
| T10 | AI: `extra_hook` adds `RULE` only for matching questions (parametrised like `test_chat_diagram.py`), `wiki_rule`, `prompt_for` carries it, `SYSTEM`/`FORMAT`/templates unchanged (hash of the constants pinned before the change), each repair rule, a valid body untouched | `test_schedule.py` |
| T11 | Endpoint: gathering over a fixture wiki (front matter, rejected page, index, secret in a title, 300 notes under 1s), `today` acceptance rule, line numbers, cap | `test_schedule_web.py` |
| T12 | JS modules parse (`jsc -m` syntax check of the four new files and the edited ones, as the existing module-parse test does); hook lines present in `markdown.js`, `wiki.js`, `ask.js`, `wikiedit.js` (string asserts as in `test_chat_diagram.py`) | `test_schedule_js.py` |
| T13 | Real browser (playwright MCP), own server: copy `<시험 폴더>/treefold/serve.py` to `<시험 폴더>/kanban/serve.py`, **port 8981** (never 8893), workspace `<시험 폴더>/kanban/ws-1` built by a `fixture.py` there (dates written around the real today). Check and screenshot to `<시험 폴더>/kanban/`: insert both blocks from `/` and the 다이어그램 menu; add, edit, delete a card; drag a card across columns and with `Alt+→`; resize a bar by pointer and by keys; after each, the 마크다운 view shows exactly the expected text, `Ctrl+Z` restores it, the draft/dirty state shows; save and reload; view switch writes `보기:`; 읽기 is read-only; `일정 모아보기` filters and jumps to the note; share a note as HTML and open it (no console CSP error anywhere); light and dark; 360px wide; 200% zoom; keyboard only pass | manual, J leads |

The full suite is run once by each agent at the end (not by the designer).

---

## 12. Open points for the owner (defaults taken; nothing blocks the work)

1. `[x]` and the done column are independent (moving a card to `완료` does not tick it). Default: yes.
2. `일정 모아보기` lists only dated items. Undated cards are not gathered. Default: yes.
3. Dashboard cards and editing in `읽기` are left for a later pass.
