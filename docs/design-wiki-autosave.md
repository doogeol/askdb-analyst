# Design and work order: wiki autosave (2026-12-13)

Goal: a wiki page is written to its file while the person types, as in Obsidian. No `저장`
step, no "save?" dialog in the normal case, and never a silent overwrite of somebody else's
change, a silent change of `확정`, or a text that exists nowhere.

What I read: `askdb/web_wiki.py` (`change_page`), `wiki.py` (`act`, `write_index`, `index`,
`in_step`, `write_pages`, `Page.owned`), `wiki_fs.py` (drafts, `rename`, `follow`), `model.py`
(`patch`, `swap`), `autosync.py` (`_quiet`, `yield_to_person`), `static/wiki.js` (`newEdit`,
`changed`, `doSave`, `afterSave`, `putDraft`, `guardLeave`, `onHash`, `reset`, `followRoute`,
`loadPage`, `send`, `moved`), `static/wikiedit.js` (`createCore`: `baseline`, `markSaved`,
`later`, `narrow`/`widen`), `static/wikiblocks.js` (`settle`, `settled`), `static/app.js` (`api`),
and the two designs next to this file (`design-wiki-ai.md`, `design-wiki-image-edit.md`).
Not run: nothing here was executed; timings in section 6 are read from the code, not measured.

The Notepad functions and the page zoom the owner added later are in
`docs/design-wiki-notepad.md`; its work order
comes after this one (it uses the status bar and the flush of this design).

---

## 0. Decisions

| # | Decision |
|---|---|
| S1 | **Autosave is the existing `save` action, sent by a timer.** Same route, same sha check, same refusals. Two new request fields: `auto: true` (sent by the timer) and `settle: true` (index the warehouse now). No second write path. |
| S2 | **Debounce 2 s after the last change, at most 15 s of continuous typing between saves.** One save in flight per page; what was typed meanwhile is sent when the reply is in. |
| S3 | **A save never touches the text box.** It sends `edit.blocks.settled()` (the text as it will be, computed) and never calls `settle()`. So it may run during an IME composition and while a block or cell window is open. Only `Ctrl+S` and a flush that leaves the page call `settle()` first, through `core.later`. |
| S4 | **A conflict stops autosave for that page until the person chooses.** 409 `stale` → the existing bar (`내 글 복사` · `최신 내용 불러오기` · `내 글로 덮어쓰기`), no retry. One exception, not a choice: when the server's text is exactly what this window sent last (a reply that was lost), the sha is adopted and the save goes on. |
| S5 | **Drafts stay, as the net for every state in which the save cannot land** (conflict, sync running, server unreachable, a refusal, a held AI proposal). In the normal path no draft is written any more. The word on screen changes from `초안 보관됨` to `임시 보관` (it collided with `AI 초안`). |
| S6 | **`확정` is not changed by autosave** (as today's `저장`: `test_save_keeps_reviewed` stays). What changes is that it is said: a line under the bar while a `확정` page is being edited, and the version history marks the text as it was when editing began. Owner question Q1 has the alternative. |
| S7 | **Ownership of a built page becomes reversible.** `save` no longer removes `auto_sha`; `Page.owned` already is "the block is byte-equal to what askdb wrote". A keystroke inside the block makes the page a person's (as today); undoing it makes it askdb's again. Without this, autosave would turn a stray keystroke into a one-way door within 2 s. |
| S8 | **The warehouse is not rebuilt at every save.** A save writes the file (and `index.md` only if the title, kind, status or origin changed). The warehouse copy-and-swap (`wiki.index`) runs once the page has been quiet for 20 s, at most 2 min behind, and at once on `settle`. |
| S9 | **A small version history, server side**: at most 20 versions a page, 30 days, 30 MB a project, in `local/wiki-history/`. A version is the file as it was *before* a save, taken when the newest version is older than 10 min (and always before an overwrite, an AI save and a restore). Restoring puts the old body into the editor as one change. This replaces `변경 취소`/`저장 안 함`. |
| S10 | **`저장` leaves the bar; `Ctrl+S` stays** ("save now", and the answer to muscle memory). The save state stands where the button was. |
| S11 | **Closing the tab**: the pending save is sent with `fetch(..., {keepalive: true})` when it fits (≤ 60,000 bytes of JSON); the browser's "leave?" prompt appears only when something typed could not be made safe. |
| S12 | **An automatic save never stops an automatic sync** (today every page change calls `autosync.yield_to_person`). It waits for the sync, as a save does today for a manual sync. And an automatic sync does not start within 2 min of a page save. |

---

## 1. The states of an edit (`wiki.js`)

`edit` gains: `sent` (the text of the last successful save, or the text read), `sending` (text in
flight or null), `timers.save`, `first` (when the oldest unsaved change was made), `hold`
(null | `"conflict"` | `"sync"` | `"offline"` | `"refused"` | `"ai"`), `holdText` (the text a
refusal was given for), `tries`, `savedAt`, `opened` (the body when the edit began).
`edit.saving`, `edit.wait`, `edit.conflict` become views of these (`saving = sending !== null`,
`wait = hold === "sync"`, `conflict = hold === "conflict"`) so the notices keep their code.

`unsaved(edit) = edit.blocks.settled() !== edit.sent`. Every `edit.ed.dirty()` in `wiki.js`
becomes `unsaved(edit)` (the leave guard, `parked`, `followRoute`, `loadPage`, `send`, `moved`,
`dirtyUnder`). `core.markSaved(text)` is still called with `ed.value()` after a save so the
core's own `dirty()` stays roughly true; nothing in `wiki.js` reads it after this pass.

```
            change                    timer (2 s quiet, or 15 s since `first`)
  saved ───────────▶ pending ─────────────────────────────▶ saving ──ok──▶ saved | pending
    ▲                   ▲                                     │
    │                   └── text changed again ◀── hold ◀─────┘ (stale | busy | network | 4xx)
    └── person's choice (conflict bar, 다시 시도, AI 저장/되돌리기)
```

`changed(edit)`: `paintEdit`; if `!unsaved(edit)` → clear `timers.save`, drop a kept draft, done.
Else set `first ||= now` and arm `timers.save` at `min(SAVE_AFTER, first + SAVE_MOST - now)`
(`SAVE_AFTER = 2000`, `SAVE_MOST = 15000`). In a hold the save timer is not armed (except
`refused`, where a changed text may try again) and the draft timer (`DRAFT_AFTER`, 5 s) is.

`autosave(edit)` (the timer): returns when `sending`, `hold` in (conflict, ai, sync, offline),
`edit.ed.uploading()` (re-armed at 1 s: the text holds a placeholder), or `!unsaved`. Then
`doSave(edit, { auto: true })`.

`doSave(edit, { auto, settle })`:
1. `text = edit.blocks.settled()`. Client checks, each a `refused` hold with `holdText = text`
   and no request: `text.length > MAX_CHARS`; `!text.trim()`; a front-matter start (the regex of
   `withoutFront`). The same text is never sent twice after a 400.
2. `sending = text`; `POST pages/{rel}` `{action: "save", sha: edit.sha, text, auto, settle}`
   (`ai: true` too when `edit.ai`, see 9.1).
3. Reply: `edit.sha = reply.sha; sent = text; sending = null; hold = null; tries = 0;
   savedAt = new Date(); first = null`; `core.markSaved(ed.value())` only if
   `edit.blocks.settled() === text`; drop the draft flag (the server deleted it). If
   `unsaved(edit)` → `first = now`, timer at 500 ms. `afterSave(edit)` is called when
   `reply.listed` is true (the title, status or origin changed) or after a `settle` save, not at
   every autosave: `load()` plus a page GET every 2 s is not wanted.
4. No toast for `auto`. `Ctrl+S` toasts `저장했습니다` once, as today.

Errors: `stale` → section 3. `busy` → `hold = "sync"`, retry every `SYNC_RETRY` (3 s) while the
edit lives (today it stops when the page is left; a parked edit now keeps trying). No `code`
(the `LOST` error of `app.api`) or 5xx → `hold = "offline"`, retries at 3, 6, 12, 30, 60 s and at
once on `online`, on `visibilitychange → visible` and on the next change. 400 → `refused`,
`holdText = text`, the server's sentence shown. 404 (the page was deleted or renamed elsewhere)
→ `refused` with "문서가 없어졌습니다. 내 글을 복사해 새 노트에 붙이세요." and `내 글 복사`.
413/other → `refused`.

`Ctrl+S` (and `saveNow(edit)` used by the flushes): `core.later(() => { blocks.settle();
doSave(edit, { settle: true }) })`; in `sync`/`offline` it retries at once; in `conflict` it
focuses the bar; in `ai` it is the bar's `저장`. It resolves `true` when nothing is unsaved.
If a save is in flight it waits for it and then sends the rest.

---

## 2. Flush points

`flush(edit, { leaving })`: `saveNow` with `settle: leaving`. All of them are fire-and-continue
unless said otherwise.

| When | What |
|---|---|
| Another page, the list, a link in the page (`guarded`, `onHash`) | `await flush({leaving: true})` for each unsaved edit (they are few: usually one). Saved → go, no dialog. Not saved (a hold) → the dialog of 2.1. A 1 s budget: a save still in flight after that does not block the move; the edit stays in `edits`/`parked` and finishes on its own. |
| Another view of the app (`leave()`), another project (`reset()`) | `flush({leaving: true})`, not awaited. `reset` parks what is still unsaved, as today; a parked edit finishes its save (its `project` is in the edit). |
| `읽기` (`setView("read")`), `Ctrl+E` | `flush`, so the reader shows what is in the file. |
| Window `blur` | `flush` (cheap; the other window may be the second tab). |
| `visibilitychange → hidden`, `pagehide` | `flushOut(edit)`: no `settle()` (the page may be frozen next), `doSave` with `keepalive: true` when `new Blob([json]).size <= 60000`, else a normal fetch. |
| `beforeunload` | `flushOut` for every unsaved edit. `e.preventDefault()` (the browser's prompt) only if for some edit: a hold other than `sync` is set, or the save did not fit keepalive, or an upload runs. With everything saved or safely in flight there is no prompt. |
| Before `확정`·`확정 취소`·`사용 안 함`·`새 초안으로 바꾸기`·`그대로 두기` (`send`) | `await saveNow`; not saved → toast "저장하지 못한 글이 있어 할 수 없습니다." (replaces `먼저 저장하세요`). The action then uses `edit.sha`. The `data-tip` "먼저 저장하세요" on `확정` goes. |
| Before rename, move, duplicate, 속성 (`setProps`), print, `이전 버전` | `await saveNow`. Rename and move go on even if it failed: the existing `moved` → `retitleText` → `keepDraft` path carries unsaved text. Duplicate and print wait for the save or say why not. |
| Delete | no flush; `dropUnder` as today. |

`app.api(path, method, body, { keepalive })`: a fourth argument passed to `fetch`.
The app window (`--app=`) is the same: the server lives in the console window and takes the
keepalive request after the window is gone.

### 2.1 Leaving with a hold (the only dialog left)

Title `저장하지 못한 글이 있습니다`, body `'{title}': {reason}` (the hold's sentence of section 5).
Buttons: `계속 편집` (autofocus) · `그대로 두고 이동` (the edit stays in memory and as a draft; the
tree row of the page shows the unsaved dot) · `버리기` (danger; `discard`). `guardLeave` keeps its
shape; `저장`/`저장 안 함` are gone.

---

## 3. Conflicts: another tab, a build, a sync, a rename

The server rule is unchanged: `given != sha(page.raw)` → 409 `stale`, nothing written.

On `stale`: GET the page once.
- `withoutFront(found.text) === edit.sent` or `=== edit.sending` → it was this window's own save
  whose reply was lost: `edit.sha = found.sha`, go on (S4).
- `withoutFront(found.text) === withoutFront(edit base text)` and only the front matter differs
  (properties saved in another tab, `확정` pressed there, a build that only stamped
  `built_from`): adopt `found.sha`, `Object.assign(page.data, found)`, `refreshHead()`, save
  again. The body the person saw is the body that is there, so nothing is overwritten. For this
  `edit.base` (the body at `edit.sha`) is kept: it is `edit.sent`.
- otherwise `hold = "conflict"`, the draft is put at once (not after 5 s), the bar is shown and
  focused. The bar gains `차이 보기` (`diff.js` `view`, theirs against mine, read only) before
  the three existing buttons. `내 글로 덮어쓰기` asks as today and saves with `settle`; the
  server takes a history version of the text it replaces (section 7), so even that is not final.
  `최신 내용 불러오기` first stores my text as a history version (`POST history` with the text,
  7.3), then resets.

Seeing it before typing on: `visibilitychange → visible` and window `focus` call `loadPage()`
for the open page; the list poll already calls it when the entry's signature changes. In
`loadPage`: a clean edit with another sha takes the new text (today's rule), but **not while
`edit.sending`** and through `core.later` (a composition is never cut). An edit with unsaved
text and a body that differs goes to `conflict` at once, before any request.

Two tabs on one page therefore behave: the idle tab follows the writing tab at its next focus;
two tabs typing at once put the second saver into `conflict` with both texts intact.

A wiki build rewrites only pages that are `owned` and `draft`. A person typing outside the
markers of such a page while a build rewrites its block gets `conflict`. That is right (the
block they see is not the block that is there) and rare; no merge in this pass (Later).

A sync refuses the save (`busy`), it does not change pages: `hold = "sync"`, section 1.

Rename/move in this window: `saveNow` first (section 2), then the existing `moved` path. In
another window: the save gets 404 → the `refused` hold above; the draft of the old path was
dropped by the server, so the text lives in this window only: the bar says so and offers
`내 글 복사`.

---

## 4. `확정` pages, built pages

### 4.1 `확정` (S6)

Autosave keeps the status. While an edit of a `reviewed` page has ever been unsaved in this
session, a line stands under the bar (in `paintNotes`, tone info, not focus-stealing):

`확정 문서를 고치고 있습니다. 고친 글은 확정 상태로 바로 저장됩니다.` · `확정 취소` (the existing
`act("unreview")`) · `고치기 전으로` (applies `edit.opened` as one change, 7.4).

The first save of an editing session on a `reviewed` page always takes a history version, with
`mark: "reviewed"` (section 7), whatever the 10 min rule says: the approved text can be read
and brought back. `index.md` and the warehouse row keep `확정`.

AI text is the exception that already exists in `design-wiki-ai.md` (D7): a save with `ai: true`
turns `reviewed` into `draft`. With S13 below that save is still a person's press.

### 4.2 Built pages (origin `ai`) and the hint (S7)

`wiki.act`, `save` branch: delete the two lines that pop `auto_sha`. Nothing else: `owned`
compares the block with `auto_sha` on every read, `write_pages` and `write_index` ask `owned`.
`edit` (the command line's whole-body replace) still pops it.

Hints (`paintEdit`), now about what *is*, since "저장하면" has no moment any more:
- block untouched: `표시 밖만 고쳤습니다. AI 초안은 계속 갱신됩니다.` (unchanged)
- block touched: `AI가 쓴 부분을 고쳤습니다. 이제 askdb는 이 문서를 덮어쓰지 않습니다. 되돌리면(${MOD}+Z) 다시 갱신됩니다.`

`ownership(edit, found)` keeps `block0` from the first read of the session (not from each
`afterSave`), so the hint can go back. The chip in the head (`AI 초안` → `직접 쓴 문서` wording
of the list) follows through `reply.listed` → `afterSave`.

A page that went human and back while a build ran may carry a `pending` offer; it is shown as
`원본 바뀜` with `새 초안으로 바꾸기`, as for any page. No new case.

---

## 5. The words (the bar's state, `stateOf`)

| State | Text | Tone |
|---|---|---|
| nothing unsaved | `저장됨` (`title`: `14:32에 저장`) | saved |
| unsaved, timer armed | `고치는 중…` | pending |
| in flight for more than 400 ms | `저장 중…` | saving |
| `sync` | `동기화가 끝나면 저장합니다` | wait |
| `offline` | `저장하지 못했습니다 · 다시 시도 중` | error |
| `conflict` | `저장 멈춤 · 다른 곳에서 바뀌었습니다` | error |
| `refused` | `저장 멈춤 · 60,000자를 넘었습니다` / `· 빈 문서` / `· 문서 정보(---)로 시작합니다` / the server's sentence | error |
| `ai` | `AI 제안 확인 중 · 저장 전` | wait |

In a hold with a draft kept: ` · 임시 보관 14:32` is appended. In `offline` the draft cannot be
kept either; the text then ends ` · 이 창에만 있습니다`.

The notices (`paintNotes`): `sync` as today (`지금은 그만` is removed: there is nothing to give
up, the text is saved when the sync ends); `offline`: `서버에 닿지 않아 저장하지 못했습니다. 입력한
글은 이 창에 그대로 있습니다.` · `다시 시도` · `내 글 복사`; `refused`: the sentence, `내 글 복사`;
over 60,000: `60,000자까지 저장할 수 있습니다. 문서를 나누세요. 넘는 글은 임시 보관만 됩니다.`

Screen readers: the visible state node loses `role=status` (it would speak every 2 s). A
`.sr-only` `role="status"` node says a sentence only when a hold begins and when it ends
(`다시 저장됩니다`). The counts stay silent as today.

The primary button rule ("저장 is the only primary while there is something to save") goes with
the button; `확정` is primary whenever it is shown.

---

## 6. Server

### 6.1 `wiki.act` (`save`)

Signature: `act(project, folder, name, action, given, text=None, aliases=None, tags=None, *,
auto=False, ai=False, note=None) -> tuple[str, bool]` is too wide a change for its callers; keep
the return and add a module-level result instead: `act` returns the sha; a new
`wiki.save_page(project, rel, given, text, auto, ai) -> {"sha", "listed", "changed"}` holds the
`save` branch and `act("save")` calls it (the command line and the tests keep working).

In `save_page`, under `lock`:
1. find, index page refusal, sha check, `big` refusal, text checks: as today.
2. `body` equal to the page's body now (`page.before + open + block + close + after`,
   normalised) and no `ai` status change → nothing is written, `{"sha": sha(page.raw),
   "listed": False, "changed": False}`. (No mtime churn, no `updated` bump, idempotent retry.)
3. `auto_sha` is kept (S7). `meta["updated"] = today`.
4. `wiki_history.keep(project, page, why)` before the write (section 7.2).
5. `write_file`. `listed = (title, kind, status, origin) differ before/after` (parse the written
   text once with `parse_page`); `write_index(project)` only then. Today it runs at every save
   and reads every page (up to 2,000 files).

### 6.2 The route (`web_wiki.change_page`)

```
auto, settle, ai = data.get("auto") is True, data.get("settle") is True, data.get("ai") is True
if not (action == "save" and auto):
    await autosync.yield_to_person(hub)          # S12: the timer never stops an automatic sync
async with hub.edit:
    ctx.idle_for_edit(hub)                       # 409 busy while a sync runs: the client waits
    if action == "save":
        result = await ctx.blocking(refused, wiki.save_page, project, rel, sha, text, auto, ai)
        hub.wiki_saved = time.monotonic()
        if result["changed"]:
            index_soon(project, hub, now=settle)
    else: ... as today (act, then wiki.index at once)
if action == "save": draft_delete; return {"sha", "listed"}
```

`index_soon(project, hub, now)`: one task per hub (`hub.wiki_index`): `first ||= monotonic()`;
`due = now ? 0 : min(last_save + INDEX_QUIET, first + INDEX_MOST)` (`20 s`, `120 s`). The task
sleeps until due (re-reading `due` after each sleep), then `async with hub.edit:` and, unless
`hub.busy == "sync"` (a sync reads the pages itself and `in_step` makes a later call cheap),
`with suppress(model.Busy): await ctx.blocking(wiki.index, project)`; on `Busy` it tries again
in 30 s, three times. `settle` with a task already waiting just makes it due. Every other
writer that calls `wiki.index` (tree routes, review actions, the build's end) is unchanged and
also satisfies a waiting task (`wiki.index` is a no-op when `in_step`).

Server start: when a hub is first opened and `wiki.newer(project.wiki, warehouse mtime)`, call
`index_soon(now=False)` once, so a save whose index was lost to a restart is caught up.

What this costs and buys. Today each save = read all pages (index.md) + copy the whole
`warehouse.duckdb`, reload every wiki page into it, re-index the chunks, swap (which can wait up
to a query's time limit on Windows). At a 2 s rhythm that would be constant disk traffic and
saves queueing behind each other in `hub.edit`. After: a save is one file read, one history
stat, one atomic file write. The price: a question or the warehouse search sees a page edit up
to 20 s (while typing goes on: 2 min) late. The wiki's own search and backlinks read the files
and are current. `model.plan_append` already falls back to a full build while pages are newer
than the warehouse; the 20 s window is the same case that exists today between a hand edit of
a file and the next index.

### 6.3 `autosync._quiet`

`and time.monotonic() - getattr(hub, "wiki_saved", -1e9) >= WIKI_QUIET` (`120`). `draft_keep`
sets `hub.wiki_saved` too (a person held by a conflict is still writing).

### 6.4 Drafts (`wiki_fs.draft_put`)

- Text limit `2 * wiki.MAX_EDIT` (today `MAX_EDIT`: the over-long text that cannot be saved
  could not be kept either).
- Optional `hold` field, only the value `"ai"` is accepted and stored; `draft_get` returns it
  (9.1). `version` stays 1; a missing field is "no hold".
- Resuming is as today (`이어서 쓰기` / `버리기`, wording `저장하지 않은 글` → `저장하지 못한 글`).
  A resumed draft whose `base` is the page's sha is saved by the timer 2 s later (the person
  chose it); one with another base goes to `conflict` at once, without a request.

---

## 7. Version history (S9)

Autosave removes "don't save" and `변경 취소`. Undo (`Ctrl+Z`) already survives saves:
`markSaved` keeps the history (500 records, 2 MB), so within a session nothing is new. After
the page is left or the tab closed the history is gone; this is what the versions are for.

### 7.1 Store

`local/wiki-history/<sha256(rel)[:32]>/<UTC yyyymmddTHHMMSS>-<sha[:8]>.json`, written with
`wiki_fs.write_private`: `{"version": 1, "rel", "at", "sha", "why", "status", "origin",
"text"}` where `text` is the whole file as it was (front matter included, for the record) and
`why` is one of `edit` (the 10 min rule) · `session` (first save on a `확정` page, mark
`reviewed`) · `overwrite` · `ai` · `restore` · `mine` (my text given up at
`최신 내용 불러오기`).

Limits (constants in `wiki_history.py`): `PER_PAGE = 20`, `DAYS = 30`, `TOTAL = 30_000_000`
bytes a project, `GAP = 600` s. Over a limit the oldest go; of one page first, then of the
project. A page over `MAX_PAGE` has no versions (it cannot be edited here anyway).

### 7.2 `wiki_history.py` (new; no route logic)

- `keep(project, page, why) -> bool`: for `why == "edit"` only if the newest version of the page
  is older than `GAP` or there is none; never two versions with the same `sha` in a row. Then
  prune the page. Called inside `wiki.lock` by `save_page` (step 4): `why` is `ai` when `ai`,
  `overwrite` when the route says `force: true` (sent by `내 글로 덮어쓰기`), `session` when the
  page is `reviewed` and the client sent `first: true` (first save of this edit), else `edit`.
- `keep_text(project, rel, body, why="mine")`: a body without a file version (the person's text).
- `listing(project, rel) -> [{"id", "at", "why", "status", "chars"}]` newest first.
- `read(project, rel, id) -> {"id", "at", "why", "text" (body, front matter off, redacted as
  `wiki.detail` does)}`; `id` is matched against the folder listing (`TRASH_ID`-style regex),
  never joined into a path.
- `follow(project, old, new, folder)`: called where `wiki_fs.follow` is (rename, move): the
  folder of the old rel is renamed to the new hash and `rel` rewritten inside; best effort.
- `sweep(project)`: age and total; called from `listing()` of `web_wiki` next to `sweep_drafts`.
  A deleted page's versions age out (a restore from the trash within 30 days finds them again).

Routes (`web_wiki_tree.py`, read only, no `hub.edit`): `GET wiki/history/{rel}`,
`GET wiki/history/{rel}?id=…`, `POST wiki/history/{rel}` `{text}` (keep my text; ≤ `2*MAX_EDIT`).

Backups and moves: the folder is in `local/` like the drafts and follows whatever they follow
(the implementer checks `backup.py` and says in the report whether `local/` is included; if it
is not, versions are simply not in backups, which is acceptable and must be stated).

### 7.3 Screen

`⋯` menu of the page and the 정보 panel: `이전 버전` → `openDialog({wide: true})`, title
`이전 버전`: a list (`12월 13일 14:02 · 고치기 전` / `· 확정이던 글` / `· AI 적용 전` /
`· 덮어쓰기 전` / `· 되돌리기 전` / `· 내 글`, and the size), the chosen one shown as a diff
against the text now (`diff.js`), and `이 글로 되돌리기`. Empty: `아직 이전 버전이 없습니다. 고친
지 10분이 지난 뒤의 저장부터 남습니다.` Footer line: `문서마다 20개, 30일까지 남습니다.`

### 7.4 Restoring is editing

`이 글로 되돌리기` (and `고치기 전으로` of 4.1 with `edit.opened`): an edit is opened if there is
none (`setView(lastMode)`), then `core.applyDoc({at: 0, del: value(), ins: body, …})`: one
history record, so `Ctrl+Z` takes the restore back; the timer saves it with `force`-less
`save`; the server keeps a version with `why: "restore"` first (the route passes
`restore: true`). No route writes a page from a version. Status and properties are not
restored (4.1: the approval is never changed by a side door).

`변경 취소` (`cancelEdit`) is replaced by `고치기 전으로` in the `⋯` menu of the editor
("이번에 고치기 시작한 때의 글로 되돌립니다"), enabled while `value() !== edit.opened`.

---

## 8. Block editor windows, IME, uploads

- A window (`core.narrow`) holds one block or cell in the text box; `value()` is always the
  whole document and `settled()` the document with an open cell written as it will be. The
  timer save uses only these (S3), so it never closes, redraws or moves a window, and the caret
  and focus are untouched. `test_static` pins that `doSave` reaches `settle(` only through the
  `saveNow` path.
- An open cell with an unescaped bar: `settled()` differs from `value()`; `sent = settled()`
  and `unsaved` compares `settled()`, so there is no save loop. When the cell closes the text
  becomes what was sent: nothing to save.
- IME: Korean keeps a syllable "composing" until the next key, so waiting for
  `compositionend` would hold the save for as long as the person pauses. The timer save reads
  the box (allowed during a composition) and writes nothing to it. The composing syllable is in
  what is sent; if the IME then changes it, that is a change like any other. `markSaved` during
  a composition only sets the baseline (it already passes `composing` on). `Ctrl+S` keeps its
  `core.later` (it settles).
- Uploads: while `ed.uploading()` the text holds a placeholder; the timer re-arms itself, the
  15 s cap does not apply. `beforeunload` prompts while an upload runs.
- A page too big to draw opens in 원문 as today; nothing here depends on the view.
- The edit of a page that is left with nothing unsaved is disposed as today (its undo history
  goes; the versions remain).

---

## 9. What changes for the two designs that follow

### 9.1 `design-wiki-ai.md` (S13: an applied proposal is held, not autosaved)

Its D1/D2 ("nothing reaches a page file except through the person's own `저장`") would be false
2 s after `적용`. Kept true this way: `onApply` sets `edit.ai = true` **and `edit.hold = "ai"`**.
In that hold the timer does not save; the draft is put at once with `hold: "ai"`; the bar shows
`AI 제안이 들어 있습니다. 확인한 뒤 저장하세요.` · `저장` (primary, `data-key="wk-save"`) · `되돌리기`
(undo to the record before the apply; if nothing else is unsaved the hold ends). `Ctrl+S` is
that `저장`. It sends `ai: true`; the server keeps a version `why: "ai"` and, for a `reviewed`
page, turns it `draft` (their D7, unchanged). After the save the hold ends and autosave goes on.

Edits to make in that document when it is implemented after this one:
- D2, §4.4 step 5, §5 rows "A person editing", "Undo", "Crash": `저장` is the bar's button;
  typing on while the proposal is held stays unsaved with it (the bar is sticky and says so).
- §4.4 "`stateOf` is unchanged" → the `ai` row of section 5 here.
- The known limit "a resumed draft has lost `edit.ai`" is closed by the draft's `hold` field:
  `resume` restores `edit.ai` and the hold.
- §8.4-6 web test and §8.5 A2/A3/A11 stand; add: "after `적용`, wait 5 s: the file is
  byte-identical" (the timer did not save).
- Q1 ("`적용` could save at once") stays an owner question; Q3 (history) is answered by
  section 7: the dialog may add `적용 전 글은 '이전 버전'에 남습니다.`
- Their invariant test 8.1 (no write path in `wiki_ai.py`/`wikiai.js`) is unaffected.

### 9.2 `design-wiki-image-edit.md`

- I1 holds: an edit of a picture is one `applyDoc`; the timer saves it like typing.
- §3.6-6, §5.2: every "저장하면 원본을 지웁니다" becomes "곧 자동 저장되며, 그때 원본을 지웁니다";
  the tick's text: `적용하면 문서가 자동 저장되고, 가리기 전 그림 파일을 휴지통을 거치지 않고 바로
  지웁니다. 되돌릴 수 없습니다.` With the tick, `적용` calls `saveNow(edit)` itself and then
  `reap`, so the erase happens at a moment the person caused, not 2 s later by a timer; if the
  save is held (conflict, sync, AI hold) the toast says `문서가 저장되면 원본을 지웁니다` and the
  reap runs after the save that ends the hold.
- §5.4 "after every successful page save: `POST reap`" → only after a save of an edit whose
  `edit.retired` is set (set by a ticked apply, and by `resume` when the server says the page
  has retired items), not at every timer save.
- §4 honest list gains a row: `이전 버전 (local/wiki-history)`: holds the old *reference* as
  text, never the picture file; a restored version shows the alt text where the erased picture
  was. `wiki_assets.uses` does **not** count versions (a 30-day hold would defeat the hiding).
  The unused-picture sweep does not count them either.
- "Drafts (this page): dropped by the save" stays true; drafts of other pages become rare, so
  the `저장하지 않은 초안 n개` hold is rare, wording → `저장하지 못한 글 n개`.
- Undo after the erase shows a broken picture, as that design already says; autosave then
  saves the broken reference. Unchanged in kind, sooner in time; the tick's text covers it.

---

## 10. Files

| File | Change |
|---|---|
| `askdb/wiki.py` | `save_page` (no-op on equal body, `auto_sha` kept, `listed`, history hook); `act("save")` delegates |
| `askdb/wiki_history.py` | new (7.2) |
| `askdb/wiki_fs.py` | `draft_put` limit and `hold`; `rename`/`move` call `wiki_history.follow` |
| `askdb/web_wiki.py` | `change_page` (6.2), `index_soon`, sweep call |
| `askdb/web_wiki_tree.py` | history routes; `draft_keep` passes `hold`, sets `hub.wiki_saved` |
| `askdb/web.py` | `Hub`: `wiki_saved`, `wiki_index`; first-open catch-up; cancel the index task at shutdown |
| `askdb/autosync.py` | `_quiet` (6.3) |
| `askdb/static/app.js` | `api(..., { keepalive })` |
| `askdb/static/wiki.js` | sections 1-5, 7.3, 7.4 |
| `askdb/static/wikiedit.css` | state tones (`pending`, `error`), the `확정` line, the history dialog |
| `tests/…` | section 12 |

`wikiedit.js` and `wikiblocks.js` are not changed by this design (another agent is in them).

---

## 11. Work order (one pass; each step leaves the suite green)

1. `wiki.save_page`: split out of `act`; equal-body no-op; keep `auto_sha`; `listed`; skip
   `write_index` when not `listed`. Update `tests/test_wiki.py` lines that assert
   `"auto_sha" not in after.meta` after a save to `not after.owned` (+ the new round trip test).
2. `wiki_history.py` + its tests; hook in `save_page`; `follow` in rename/move; sweep.
3. `web_wiki.change_page`: `auto`/`settle`/`force`/`restore`/`first`/`ai` fields (each must be
   `True` exactly, else ignored); no yield on `auto`; `index_soon`; `Hub` fields; catch-up.
4. `autosync._quiet`; `draft_put` limit and `hold`; history routes.
5. `app.api` keepalive.
6. `wiki.js` state machine (section 1): `unsaved`, `changed`, `autosave`, `doSave`, holds,
   retries; replace every `ed.dirty()`; remove the `저장` button and the leave dialog's save
   choices; `stateOf` and notices (section 5).
7. Flush points (section 2) and `beforeunload`/`pagehide`/`visibilitychange`.
8. Conflict handling (section 3): lost-reply and front-matter-only adoption, `차이 보기`,
   `loadPage` guard, focus/visible reload.
9. `확정` line, hints (section 4).
10. `이전 버전` dialog, `고치기 전으로`, `최신 내용 불러오기` keeps my text.
11. `test_static.py` pins; the browser matrix (12.3) by the reviewer.
12. Update `KEYS_EDIT` (`저장` → `지금 저장`), README/docs lines that say "저장을 누르면".

---

## 12. Tests

### 12.1 pytest, server (`tests/test_wiki.py`, `test_wiki_fs.py`, new `test_wiki_history.py`, `test_web.py`, `test_autosync.py`)

1. `save_page` with the body the file has: file bytes and mtime unchanged, same sha,
   `changed False`.
2. Stale sha → `Conflict`, file byte-identical (with `auto=True` too).
3. Ownership round trip: built page; save with the block changed → `origin human`, `auto_sha`
   still in meta; save with the original block → `owned`, `origin ai`; `write_pages` then
   rewrites it. Markers removed and put back: same.
4. `test_save_keeps_reviewed` unchanged; with `auto=True` also `reviewed`; with `ai=True` →
   `draft` (when the AI pass lands; here only the flag's plumbing).
5. `write_index` not called for a body-only save (monkeypatch counter); called when the first
   save of a page without front matter gives it a title, and when origin flips.
6. History: first save keeps a version; a second within `GAP` does not; after `GAP` (clock
   patched) it does; `force`, `ai`, `restore`, `first` on a reviewed page always do; never two
   equal shas in a row; 21st version drops the oldest; `DAYS` and `TOTAL` prune; `read` refuses
   an id not in the listing (`../x`, another page's id) with 404; text is redacted; rename and
   move carry the versions; a page over `MAX_PAGE` keeps none.
7. Route: `auto: true` during a running automatic sync → 409 `busy` and the sync is **not**
   cancelled; without `auto` it is (today's behaviour). `auto: "yes"` is not `auto`.
8. Route: a save does not call `wiki.index` (counter) and returns before it; after
   `INDEX_QUIET` (patched to 0.05 s) the warehouse holds the new text; three saves in a row →
   one index; `settle: true` → indexed before 0.05 s; index skipped while `hub.busy == "sync"`;
   `model.Busy` → retried; hub opened with pages newer than the warehouse → one index.
9. `_quiet` false within `WIKI_QUIET` of a save or a draft put.
10. Draft: 100,000 characters kept; over `2*MAX_EDIT` refused; `hold: "ai"` round trip;
    `hold: "x"` ignored; a save deletes the draft (unchanged).
11. Two saves with the same base sha (two tabs): first 200, second 409, the file is the first.
12. 60,001 characters, empty text, text starting with a front-matter block: 400 each, file
    unchanged, with `auto=True` as well.

### 12.2 `tests/test_static.py` (string pins, as the file does today)

- `wiki.js` has no `"저장 안 함"`, no `wk-leave-save`, no `"먼저 저장하세요"`; has `keepalive`,
  `visibilitychange`, `pagehide`, `SAVE_AFTER = 2000`.
- In `wiki.js` the function `autosave` and `flushOut` do not contain `settle(` (only
  `settled(`); `saveNow` does.
- The words of section 5 are in the file exactly; `초안 보관됨` is not.
- `app.js` `api` passes `keepalive`.

### 12.3 Browser matrix (reviewer with a browser tool; 1440 and 390; Chromium and one other)

| # | Do | Expect |
|---|---|---|
| B1 | Type, stop | `고치는 중…` → `저장됨` within ~2.5 s; the file on disk has the text; no toast |
| B2 | Type without pause 40 s | at least two saves (15 s cap); typing never stutters, caret never moves |
| B3 | Korean: type `한`, stop with the syllable still composing | saved with `한`; go on typing `글`: no lost or doubled jamo; Ctrl+Z steps unchanged |
| B4 | Block view: open a table cell, type `a|b`, wait | saved file has `a\|b`; the cell stays open, caret in place |
| B5 | Type, click another page at once | no dialog; the first page's file has the text |
| B6 | Type, switch to 질문 view; type, switch project | saved; coming back shows `저장됨` |
| B7 | Type, close the tab within 1 s | no prompt; reopen: the text is in the file |
| B8 | Paste 40,000 Korean characters, close the tab at once | the browser's prompt (does not fit keepalive); stay → `저장됨` |
| B9 | Two tabs, same page: type in A | B on focus shows A's text; then type in both within 2 s → the later one shows the conflict bar, `차이 보기` shows both, both texts recoverable (`내 글 복사`, `이전 버전` after overwrite) |
| B10 | Tab A edits properties (별칭), tab B types | B saves without a conflict (front-matter-only adoption) |
| B11 | Start a sync, type | `동기화가 끝나면 저장합니다`, `임시 보관 HH:MM`; saved by itself when the sync ends; an automatic sync is not cancelled by typing |
| B12 | Stop the server, type, start it | `저장하지 못했습니다 · 다시 시도 중`, close → prompt; after start saved without a press |
| B13 | Drop the reply of one save (devtools offline right after send) | next save adopts the sha; no conflict bar |
| B14 | Go over 60,000 characters | `저장 멈춤 · 60,000자를 넘었습니다`; the draft is kept; delete below → saves |
| B15 | Type `---\ntitle: x\n---` at the top | `저장 멈춤`, sentence shown, nothing written; remove → saves |
| B16 | `확정` page: fix a typo | the `확정` line appears; chip still `확정`; `이전 버전` has `확정이던 글`; `고치기 전으로` restores and saves |
| B17 | Built page: type a letter inside the block, wait, Ctrl+Z, wait | hint flips to "덮어쓰지 않습니다" and back; list word `AI 초안` again; a build afterwards updates the page |
| B18 | Rename the page while `고치는 중…` | saved first, then renamed; typing goes on under the new name |
| B19 | `확정` pressed while `고치는 중…` | the save lands first, then `확정`; no "먼저 저장하세요" |
| B20 | Edit, wait 11 min (or patched gap), edit, `이전 버전` | two versions; restore one; Ctrl+Z undoes the restore; reload: the restore itself has a `되돌리기 전` version |
| B21 | Ask a question about a word just typed, 30 s later | the answer's wiki search finds it |
| B22 | Screen reader (or the live node's text) during B1 and B12 | silent in B1; one sentence at the hold, one at recovery |
| B23 | Upload a picture and type during the upload | no save until the upload ends; then one save with the picture's path |

---

## 13. Later (not in this pass)

- Merging a build's new block into a page the person is typing outside of (three-way, by the
  marker lines) instead of the conflict bar.
- Letting page saves through while a sync runs (`in_step` compares shas and would catch up;
  today every project file change is refused during a sync and this pass does not widen that).
- A copy of unsaved text in `sessionStorage` for the `offline` hold.
- A dot in the tree for pages with a kept draft from another session.

## 14. Owner questions (defaults hold until answered)

- Q1. A `확정` page that is edited stays `확정` and says so (default, S6). Alternative: `확정`
  pages do not autosave; edits are held (`임시 보관`) until `저장` is pressed, like an AI
  proposal. Safer for the approval, but two behaviours to learn.
- Q2. History size 20 versions / 30 days / 30 MB (default).
- Q3. Search and answers see an edit up to 20 s late (2 min while typing goes on). Shorter
  costs a whole-warehouse copy per interval.
- Q4. `저장` button removed, `Ctrl+S` kept (default). Alternative: keep a quiet `지금 저장`.
