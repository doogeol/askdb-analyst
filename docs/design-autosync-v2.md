# Automatic sync v2: schedules at the same time, and closing Outlook for a PST

Status: design only. Nothing here is built. Part 2 has never run on a real Windows PC with Outlook.
Rules that hold everywhere: no new dependency, Windows APIs only through `ctypes`/`winreg`/stdlib, COM only through
PowerShell (`outlook_live.command`/`run_process`), strict CSP (no `innerHTML`, no inline style), Korean UI strings as written here.

## 1. Why "the same time" does not work today

- One schedule per project: `every/at/day/hours/window` are single top-level keys (`askdb/autosync.py:59-63`), so a project cannot have 09:00 and 18:00, nor two scopes.
- One automatic sync in the whole workspace: `tick` returns when any hub has `sync.auto` running (`autosync.py:405-406`) and otherwise starts only `min(due)` (`autosync.py:416-418`). Two projects due at 09:00 run one after the other; the second starts at a later pass (`AUTO_EVERY = 60`, `web.py:186`) after the first has ended.
- A repository publish also sets `auto=True` (`repo_watch.py:473`), so a publish in any project blocks every automatic sync for its duration.
- Jitter of 0-15 s per project (`autosync.py:30`, `:219-221`) is added to the due time (`:359`); with a 60 s pass it can push a start a whole minute.
- The pass is not aligned to the minute: first pass 120 s after start, then every 60 s (`web.py:1324-1345`), so "09:00" starts anywhere in 09:00:00-09:00:59 plus jitter.
- Backups: `backup.auto_pass` is awaited per project before any sync is considered (`autosync.py:381-385`). It does not wait for the backup itself (`backup.py:874-889`), only for two short thread calls, but a backup begun in this pass makes `_quiet(hub)` false (`autosync.py:337-341`), so the same project's sync slips to a later pass; and a backup never starts while a sync runs (`backup.py:877-881`). `reports.tick` only creates tasks (`reports.py:398-424`) but runs after `repo_watch.tick` and the wiki catch-up, both awaited (`autosync.py:388-395`).
- The sync subprocess has no way to select sources: `sync_command` (`web.py:611-617`) and the `sync` parser (`cli.py:672-683`) only know `--no-pull/--quick/--full/--publish`.

## 2. Schedule model, file shape, migration

File stays `local/autosync.json` and **stays `"version": 2`**. An older app rejects any other version (`autosync.py:97`) and would show the file as damaged; it keeps unknown keys because `_checked` does `{**default(), **data}` (`:95`) and `write` dumps the whole dict, so `entries` survives an older app's `record()`.

```json
{"version": 2, "every": "24h", "at": "09:00", "day": null, "hours": null, "window": null,
 "catch_up": true, "paused": false, "fails": 0, "yields": 0, "next": "2026-12-18T09:00:00", "history": [],
 "entries": [
  {"id": "e3f9a1c2", "on": true, "kind": "at", "days": ["mon","tue","wed","thu","fri","sat","sun"], "at": "09:00",
   "hours": null, "window": null, "scope": "all", "mode": "normal", "next": "2026-12-18T09:00:00"},
  {"id": "e77b0d41", "on": true, "kind": "at", "days": ["mon","tue","wed","thu","fri"], "at": "09:00",
   "hours": null, "window": null, "scope": {"sources": ["erp-repo"], "categories": ["k1a2b3c4"]}, "mode": "full", "next": "..."},
  {"id": "e0c1d2e3", "on": true, "kind": "every", "days": null, "at": null, "hours": 3,
   "window": {"from": "09:00", "to": "18:00"}, "scope": "changed", "mode": "normal", "next": "..."}]}
```

Entry rules (`sync_plan.check_entry`, ValueError in Korean): `id` = `e` + 8 hex, made by the server; `kind` `at` needs `days` (1-7 distinct of `mon..sun`) and `at` HH:MM; `kind` `every` needs `hours` 1-168 and may have `window` (same rule as today), `days`/`at` are null; `scope` is `"all"`, `"changed"` or `{"sources": [names], "categories": [ids]}` (at least one item, at most 200); `mode` is `normal|full`; at most 24 entries; identical entries are allowed. Presets are UI only: 매일 = 7 days, 평일 = mon-fri, 주말 = sat,sun.

Old schedules map without rewriting the file (`sync_plan.entries_of(data)`): no `entries` key and `every != "off"` gives one virtual entry: `1h..12h` → `every` with that many hours; `custom` → `every` with `hours`; `24h` → `at`, 7 days; `weekdays` → `at`, mon-fri; `weekly` → `at`, `[day]`; scope `all`, mode `normal`, `next` = top-level `next`. The file is written with `entries` only when the person saves in the new UI. `"24h"` stays a valid `every`.

Mirror on every write (`sync_plan.mirror(entries) -> {every, at, day, hours, window}`, from the first entry that is `on`): 7 days → `24h`; exactly mon-fri → `weekdays`; one day → `weekly`+`day`; any other set → `weekly` with the first chosen day (an older app runs a subset, never more than was asked); `every` with hours in 1,2,3,4,6,8,12 → `"Nh"`, else `custom`+`hours`; no entry on → `off`. Top-level `next` = earliest entry `next`. An older app ignores scope and mode (it syncs everything): accepted, written in section 7.

Coming back from an older app: on read, if `entries` exists and `mirror(entries)` differs from the top-level keys, the person changed the schedule in the older app; `entries` is rebuilt from the top-level keys (one entry) at the next write. Entry `next` values are the only ones the new scheduler trusts; one that is in the past follows the existing `catch_up` rule.

Time: naive local wall-clock, as today. `sync_plan.next_of(entry, moment)`: for `at`, the first date after `moment` whose weekday is in `days` at `at` (date stepping, never "+24 h"); for `every`, `moment + hours`, moved to `opens(window)`. A clock change moves nothing; a skipped 02:30 fires when the wall clock is past it; a repeated hour fires once because `next` is already the next date.

`paused`, `catch_up`, `fails`, `yields` stay per project. History runs gain optional keys: `"scheduled_at"`, `"entries": [ids]`, `"note"`.

## 3. Scheduler

New pure module `askdb/sync_plan.py` (entries, validation, mirror, next times, merge, `upcoming`) and `askdb/sync_queue.py` (admission). `autosync.tick` keeps its role and calls them.

**Merge.** `sync_plan.due(data, moment) -> Run | None`: all `on` entries with `next <= moment` become ONE run: `scheduled_at` = the earliest `next`; scope union (`all` wins; otherwise `{"sources": union, "categories": union, "changed": bool}`); mode `full` if any entry is full; `note` = `예약 {n}건을 합쳐 실행` when n > 1. Every merged entry gets its new `next` when the run is recorded. A run whose resolved scope is empty (deleted sources) is recorded as `cancelled` with reason `대상 자료가 없어 건너뜀`.

**Scope to the subprocess** (smallest addition; none exists): `askdb sync --only NAME` (repeatable) and `--only-changed`. The server resolves categories to source names (`categories.load(project)`, descendants included) and passes names. In `ingest.load_configured` a source outside the set is resolved with `pull=False` when `cached(project, source)` (else pulled as today), and a mail source outside the set whose store exists is loaded from the store without opening the file or Outlook (`Loader.frozen: set[str]`, checked at the top of `Loader.mailbox` and `Loader.outlook_live`). Local folders are still walked: the warehouse is rebuilt whole and the cache replays unchanged files. `--only-changed` narrows the set inside the subprocess before the loop: a `github` source is in when `ls-remote` heads differ from the clone (reuse `sources.py:815`); `site`, PST and `outlook-live` sources are always in (they detect "unchanged" themselves cheaply, e.g. `mailbox.py:822-827`); `folder`/`files` are never pulled anyway. `sync_command(..., only=(), changed=False)`; `hub.sync` gets `only`, `changed`, `scheduled_at`, `note`, `hosts`.

**Queue.** In memory on `ctx.autoq = {"waiting": {project_id: {"due", "since", "skipped", "why", "note"}}, "wake": asyncio.Event}`; rebuilt from the files after a restart (due runs are simply due again). One pass, with no await between the checks and `create_task` (as today):
1. candidates = projects with a due run and `_quiet(hub)` and the existing holds; a project that is due but not quiet stays in `waiting` with `why` (`질문 직후라 대기`, `백업이 끝나면 시작`, `다른 동기화 중`).
2. order: starved first (`skipped >= 3`), then `scheduled_at` ascending, then `since` ascending, then `crc32(project.root)` (the old jitter, now only a tie-break; `JITTER` is removed from the due test, so the minute shown is the minute it starts), then name.
3. cap = `autosync_concurrency` (1-4, default 2). Slots in use = running automatic syncs whose `kind != "publish"`; publishes no longer block syncs of other projects.
4. memory: `await asyncio.to_thread(keepsession_run.low_memory)` once per pass, before step 1. When low: start nothing if at least one automatic sync runs, else at most one (`why`: `메모리가 부족해 대기`).
5. per host: `sync_queue.hosts_of(project, only) -> frozenset[str]` = lower-case hostnames of in-scope `github` (`url`, also `git@host:path`) and `site` (`url`) sources. A run is admitted only if every host is used by fewer than 2 running syncs (automatic or manual; `start_sync` also stores `hosts`). Otherwise `skipped += 1`, `why` = `같은 서버({host})에 이미 2건이 동기화 중`. A starved run that is refused reserves its hosts: no later candidate sharing one is admitted in this pass.
6. admitted runs start in order; `waiting` entries of started projects are removed; `skipped` resets on start.

**Clock.** `run_scheduler` sleeps to the next minute boundary plus 1 s instead of a flat 60 s, and wakes early on `ctx.autoq["wake"]` (set in `_finished` and when a backup ends; at most one early pass per 5 s), so a freed slot is filled at once.

**Backups and reports are not delayed by syncs.** Pass order becomes: `reports.tick` (no await) → `backup.auto_pass` per project → sync admission → `repo_watch.tick` → wiki catch-up → pictures. A waiting sync never holds a backup: queued runs own nothing. For one project due for both in the same minute the backup goes first and the sync waits with `백업이 끝나면 시작` (both touch the warehouse; `backup.py:877-881` keeps them apart). A backup that comes due while that project's sync runs still waits for it; that rule is unchanged and is the one remaining delay.

## 4. API and settings keys

- `GET {base}/autosync` adds `entries` (virtual ones for old files, flagged `"legacy": true`), `upcoming` (5 items `{"at": iso, "entries": [ids], "merged": n}`), `waiting` (the queue item or null). Old keys stay.
- `PUT {base}/autosync` accepts the old body unchanged, or `{"entries": [...], "paused": bool, "catch_up": bool}` (entries without `id` get one; `next` is ignored and computed). `autosync.change_entries(project, entries, paused, catch_up)`.
- `GET /api/autosync` (workspace): `{"concurrency": 2, "memory_low": false, "running": [{"project", "name", "started_at", "scheduled_at", "note"}], "waiting": [{"project", "name", "due", "since", "skipped", "why"}], "projects": [{"project", "name", "paused", "entries", "upcoming", "last"}]}`.
- `POST /api/autosync/copy` `{"from": id, "to": [ids], "entries": [entry ids] | null, "replace": bool}` → per target `{"project", "ok", "error"}`; scopes naming sources or categories the target lacks become `all` only after the UI said so (`"widen": true`), else that entry is refused.
- `web_jobs` `auto` lines gain `summary` (`sync_plan.words`, e.g. `매일 09:00 외 2건`), `waiting`, `note`.
- `settings.json` (`backends.load_settings`/`_update_settings`): `autosync_concurrency` int 1-4 default 2 (`check_autosync_concurrency`); `outlook_close` `{"allow": false, "idle_minutes": 10, "window": null | {"from","to"}, "reopen": "minimized" | "previous" | "tray"}` (`check_outlook_close`; `here_only` on change, like `live_ceiling`).
- Part 2: `GET {base}/outlook-close` (probe) and `POST {base}/sync` body key `"outlook_close": true` (section 6).

## 5. UI

Two new entries in `SECTIONS` of `settings.js`: `["sync", "동기화", "여러 프로젝트를 언제, 무엇을, 몇 개씩 함께 동기화할지 정합니다."]` and `["mail", "메일", "Outlook 데이터 파일을 읽는 방법입니다."]` (the second is hidden off Windows). The cards live in a new file `static/set_sync.js` (and `static/set_mail.js` in Part 2) so `settings.js` only mounts them.

설정 › 동기화:
- `동시에 동기화할 프로젝트 수` select 1-4 (`data-key="as-concurrency"`), help `같은 서버에는 한 번에 2건까지만 접속합니다. 메모리가 부족하면 하나씩 실행합니다.`
- queue line (`data-key="as-queue"`, `role="status"`): `실행 중 1 · 대기 2 · 09:00에 예약됨`; each waiting project with its `why`.
- `자동 동기화`: one block per project (`data-key="as-project-{id}"`) with 일시 중지 switch (`as-pause-{id}`), rows (`as-row-{id}-{eid}`): 요일 (preset select 매일/평일/주말/직접 선택 `as-days-…`, seven day toggles `as-day-…-mon`), 종류 (`정해진 시각`/`시간 간격` `as-kind-…`), 시각 (`as-at-…`) or 시간 (`as-hours-…`) with 실행 시간대 (`as-from-…`, `as-to-…`), 범위 (`전체`/`바뀐 것만`/`자료 선택` `as-scope-…`, picker `as-scope-pick-…` listing sources and categories), 방식 (`보통`/`전체 다시 만들기` `as-mode-…`), 삭제 (`as-del-…`).
- `+ 시각 추가` (`as-add-{id}`), `다른 프로젝트에 복사` (`as-copy-{id}`, a dialog with project checkboxes, `바꾸기`/`더하기`), `저장` (`as-save-{id}`, the only primary while dirty).
- `다음 실행 5번` list (`as-upcoming-{id}`), computed by the server; a merged slot reads `12-18 09:00 · 2건`.
- information, not an error (`callout("info")`, `as-merge-note-{id}`): `같은 시각 2건은 하나로 합쳐 실행됩니다`; with `전체 다시 만들기` among them: `합쳐진 실행은 전체 다시 만들기로 실행됩니다`.
- `바뀐 것만` help: `저장소는 바뀐 것만 받아 옵니다. 웹사이트와 메일은 스스로 바뀐 부분만 읽습니다. PC의 폴더는 언제나 읽습니다.`

작업 panel (`jobs.js` `autoSection`): per project `{summary} · 다음 {when}` and, when waiting, `대기 · {why}`; a head line `대기 2 · 09:00에 예약됨`. 자료 screen card (`sources.js`): keeps 일시 중지, the status line and the history; with one legacy-shaped entry the old form still edits it (old PUT body); with more it shows the summary and a link `설정 › 동기화에서 바꾸기` (`data-key="auto-open-settings"`). History lines show `note` (`예약 2건을 합쳐 실행`) and the scope.

## 6. Closing Outlook for a PST (Windows only, opt-in)

Offered second. When Outlook and COM work, the source form recommends `Outlook 앱에서 읽기` (`outlook_live`), which closes nothing. Never for `.ost`, never for an `outlook-live` source.

**Settings.** Global kill switch 설정 › 메일 › `Outlook 자동 종료 허용` (`outlook_close.allow`, default off), `자동 동기화는 PC를 쓰지 않은 지 N분 뒤에만` (`idle_minutes`, 1-240, default 10), `허용 시간대` (`window`), `다시 열 때 Outlook 창` = `최소화(기본)` / `이전 상태 그대로` / `작업 표시줄 알림 영역(보이지 않게)`. Per PST source in `project.yaml`: `outlook_close: {"on": true, "consent_at": iso, "always": false, "reopen": null}`; label `동기화할 때 Outlook을 잠깐 닫기`, default off; turning it on opens the consent dialog; without `consent_at` it reads as off (as `outlook_live.consented`).

Consent text: `Outlook을 잠깐 닫았다가 다시 엽니다. 닫혀 있는 동안: 저장하지 않은 메일 초안은 Outlook이 저장할지 묻고, 답하지 않으면 닫지 않고 건너뜁니다 · 다른 추가 기능(Add-in)이 함께 꺼졌다 켜집니다 · 미리 알림이 울리지 않습니다 · 새 메일을 받지 않습니다 · IT 관리 정책이 프로그램 자동 종료를 금지할 수 있습니다. 강제로 끝내지는 않습니다.` Checkbox `이 자료는 물어보지 않고 진행` (`always`).

**Where it runs.** Inside the sync subprocess, so reading and reopening share one `finally`. `sync_command(..., outlook_close="auto"|"manual"|None)` → `--outlook-close auto|manual`. The server passes `auto` for automatic runs when `allow` is on, and `manual` only when `POST {base}/sync` carried `"outlook_close": true`. The subprocess checks everything again itself (platform, `allow`, per-source consent, path).

Manual flow: 동기화 press → `GET {base}/outlook-close` → `{"available": bool, "needed": [{"source", "file"}], "outlook": "running"|"none", "blockers": ["inspectors"|"outbox"|"no_com"], "always": bool}` (read-only: shared-open test of each consenting PST, `com_state`). `needed` non-empty and no blocker → dialog `Outlook을 닫고 동기화할까요?` with `닫고 동기화` / `닫지 않고 동기화` / `취소`; after `닫고 동기화` (or at once when every needed source is `always`) a 5 s countdown `5초 뒤 Outlook을 닫습니다` with `취소`, then the POST with the flag. Automatic runs show nothing outside askdb; no toast in v2 (a Windows toast needs a message window or WinRT, too much for stdlib; left out on purpose).

**Batching in ingest.** `ingest.load_configured` calls `outlook_close.batch(loader, project, configured, mode)` before its loop. It lists consenting PST sources in scope whose shared open raises `pst_open.Locked` (not `Denied`), and if any: closes once, calls `mailbox.sync` for each of them (stores only), waits 2 s, reopens once. Results go to `loader.preread[(source, rel)]`; `Loader.mailbox` (`ingest.py:983`) uses a preread result instead of calling `mailbox.sync` again (the reopened Outlook has locked the file again). Source order and table names are unchanged.

**State machine** (`outlook_close.run(win, sources, mode, settings, report) -> Outcome`):
`PROBE` (pids of this session; none → read normally) → `GUARD` → `RECORD` (foreground hwnd, window state, image path, command line; write marker) → `QUIT` (`com_quit`; if it fails, `post_close(main_window)`) → `WAIT_EXIT` (poll `alive` up to 60 s) → `WAIT_RELEASE` (poll `can_open` up to 10 s) → `READ` → `SETTLE` (2 s) → `REOPEN` → `MINIMISE` → `FOCUS_GUARD` → `DONE` (delete marker).
GUARD refuses, each with its own note and no close: kill switch off; no consent; `mode == "auto"` and (`idle_seconds < idle_minutes*60` or outside `window`); `com_state` is None (cannot verify) → `Outlook 상태를 확인할 수 없어 닫지 않았습니다`; `inspectors > 0` → `Outlook에서 작성 중인 창이 있어 건너뜀`; `outbox > 0` → `보낼 편지함에 메일이 남아 있어 미룸`; image path not the registry path.
WAIT_EXIT timeout → give up: `Outlook이 닫히지 않아 건너뜀: 저장하지 않은 항목이 있을 수 있습니다`; no kill of any kind (`TerminateProcess`, `taskkill`, `osdep.kill_tree` are never called on Outlook). The marker stays with `"state": "asked"`; at the end of the sync (`finally`) Outlook is reopened only if it has exited meanwhile.
REOPEN (always in `finally`, at most once per marker): exe from `HKLM` then `HKCU` `Software\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE`, must be an existing absolute `.exe` path equal to the recorded image path (case-insensitive); args = only `/profile <name>` and `/recycle` copied from the recorded command line, never `/safe`, nothing else; `subprocess.Popen([exe, *args], startupinfo=STARTUPINFO(dwFlags=STARTF_USESHOWWINDOW, wShowWindow=7), shell=False)`, no elevation.
MINIMISE: poll up to 30 s with `EnumWindows` for a top-level window of the new pid with class `rctrl_renwnd32`, then `ShowWindow(hwnd, SW_SHOWMINNOACTIVE)`. Windows of class `#32770` or `MsoSplash` are left alone. `previous`: normal → `SW_SHOWNOACTIVATE`; maximised → stays minimised with `WPF_RESTORETOMAXIMIZED` (showing it maximised would activate it). `tray`: only when the recorded state was `hidden`; askdb minimises and Outlook's own "hide when minimised" option hides it; askdb never calls `SW_HIDE`. Window never appears → `Outlook을 다시 열었지만 창을 확인하지 못했습니다`, no retry.
FOCUS_GUARD: if `foreground()` now belongs to the new Outlook pid and differs from the recorded one, `set_foreground(recorded)` once; refused → log only. `SetForegroundWindow` is never called with an Outlook window and `AttachThreadInput` is never used.

**Marker** `outlook-closed-by-askdb.json` beside `settings.json` (`backends.settings_path().parent`): `{"version": 1, "state": "asked"|"closed", "closed_at": iso, "pid": int, "sync_pid": int, "project": str, "exe": str, "args": [..], "window": "normal"|"maximized"|"minimized"|"hidden", "reopen": "minimized"|"previous"|"tray", "restart_tried": false}`. `outlook_close.recover(win)` runs once at server start: marker present, `sync_pid` dead, Outlook not running, `closed_at` within 24 h, `restart_tried` false → write `restart_tried: true` first, start minimised, delete the marker. Any other case: delete the marker. So a crash never leaves Outlook closed and never loops.

**`WinLayer`** (`outlook_close.py`; real one = ctypes + winreg + PowerShell, fakes in tests). Exactly:
`outlook_pids() -> list[int]` · `image_path(pid) -> str|None` (QueryFullProcessImageNameW) · `command_line(pid) -> list[str]|None` (PowerShell `Get-CimInstance Win32_Process`) · `alive(pid) -> bool` · `main_window(pid) -> int|None` · `window_class(hwnd) -> str` · `window_state(hwnd) -> str` (IsIconic/IsZoomed/IsWindowVisible) · `window_pid(hwnd) -> int` · `foreground() -> int` · `set_foreground(hwnd) -> bool` · `show(hwnd, how) -> None` (`how` in `minimized`, `normal`, `minimized_max`) · `idle_seconds() -> float` (GetLastInputInfo) · `com_state() -> dict|None` (`{"inspectors": int, "outbox": int}`) · `com_quit() -> bool` · `post_close(hwnd) -> bool` (WM_CLOSE) · `can_open(path) -> bool` (`pst_open.open_read`) · `registry_exe() -> str|None` · `start(exe, args) -> int|None` · `sleep(seconds)` · `monotonic() -> float`.

Progress events (`{"stage": "item", "name": ...}`): `메일: Outlook을 잠깐 닫는 중` → `메일: 읽는 중` → `메일: Outlook을 다시 여는 중`. History/skip notes: `Outlook을 잠깐 닫고 읽었습니다 (PST 2개)`, the refusals above, `Outlook을 다시 열지 못했습니다. 직접 열어 주세요`.

## 7. Risks, stated plainly

- Part 2 is unverified on real Windows and real Outlook. Outlook may flash on screen or take focus for a moment despite `SW_SHOWMINNOACTIVE`; Office is known to ignore start hints, and the splash cannot be suppressed.
- Profiles: with "prompt for a profile" Outlook shows a dialog at restart that askdb leaves alone; the command line may be unreadable (then a plain start, default profile).
- Click-to-Run, Store and App-V installs may register `App Paths` differently or not at all; then askdb refuses to close (it cannot promise to reopen).
- `Application.Quit()` can be refused or prompt for unsaved items; add-ins can hold the process past 60 s; PowerShell or COM may be blocked by policy (then GUARD refuses, by design). IT policy may forbid all of this: default off, twice.
- While closed: no reminders, no new mail, rules do not run. An exit later than 60 s is covered only until the sync ends, afterwards by `recover` at the next askdb start.
- Part 1: an older app runs every entry-less mirror as "sync everything" and ignores scope/mode; unusual day sets run on a subset of days there. `changed` saves network work only; local folders are always read. Concurrency raises peak memory and disk use: cap 4, default 2, one when memory is low. The host limit counts hosts by name, not by IP or proxy.
- A backup still waits for a running sync of the same project.

## 8. Test plan

Part 1 (`tests/test_sync_plan.py`, `tests/test_sync_queue.py`, additions to `tests/test_autosync.py`; `Clock` and `Syncs` as today, `Syncs.command` takes `**kwargs`): entry validation and Korean errors; old file → virtual entries, file bytes untouched until saved; saved file is version 2, mirrors correctly (each `every`, odd day sets), and passes the OLD `_checked` (keep a frozen copy of the old function in the test); old-app edit detected by mirror mismatch; `24h` alias; next times: same time twice a day (09:00 and 21:00), two entries at the same minute, 00:00, 23:59, month ends (01-31 → 02-01, 02-28/29, 12-31 → 01-01), weekday sets across a week, interval with a window over midnight, a 1 h clock jump both ways; merge: union of scopes, `all` wins, `full` wins, note `예약 2건을 합쳐 실행`, all merged entries advance; two projects at 09:00 with cap 2 both start in one pass with `scheduled_at` 09:00; cap 1 queues the second with `why`; cap change applies at the next pass; low memory → one; host limit: three projects on one host → two start, third waits and counts `skipped`; starved project goes first and reserves its host; publish no longer blocks; order is stable across runs; report and backup start in the same pass as the syncs and before them; backup+sync of one project: backup first, sync at the wake; catch_up off drops a long-overdue entry; `--only`/`--only-changed` in `ingest` (out-of-scope source not pulled, frozen mail store loaded, uncached source still pulled); API shapes and copy.

Part 2 (`tests/test_outlook_close.py`, `FakeOutlook` implementing `WinLayer` with a fake clock and a call log): not running; running and released; inspectors open; outbox non-empty; COM unreadable; idle too short; outside window; no consent; kill switch; automatic vs manual; quit success; quit refused then WM_CLOSE; exit timeout (no kill call in the log, marker `asked`, reopened later if it exits); handle released late; restart success/failure; start flag `wShowWindow == 7`; minimise only after the `rctrl_renwnd32` window appears; splash windows untouched; window never appears; no `set_foreground` on an Outlook hwnd ever; foreground restored / refused; previous state normal/maximised/hidden; `tray` only when hidden before; `/profile` and `/recycle` replayed, other switches dropped; registry path missing or different → refuse; `.ost` refused; batching: three PSTs, one close, one reopen, preread used by `Loader.mailbox`; crash → marker → `recover` restarts once, minimised, never twice; history and progress strings.

## 9. Work split

- **Implementer A — Part 1 backend + tests.** New `askdb/sync_plan.py`, `askdb/sync_queue.py`; edits `askdb/autosync.py`, `askdb/web.py` (only `sync_command`, `run_sync` kinds, `run_scheduler`, `hosts` in `start_sync`), `askdb/cli.py` (`--only`, `--only-changed`), `askdb/ingest.py` (`load_configured`, `Loader.frozen`), `askdb/backup.py` (wake only); tests `test_sync_plan.py`, `test_sync_queue.py`, `test_autosync.py`. Exposes: `autosync.change_entries`, `autosync.view` (with `entries`, `upcoming`, `waiting`), `sync_queue.overview(ctx)`, `sync_plan.words`.
- **Implementer B — Part 1 API + UI.** `askdb/web_auto.py` (routes of section 4), `askdb/backends.py` (`autosync_concurrency`), `askdb/web_jobs.py` (`auto` lines); new `askdb/static/set_sync.js`; edits `askdb/static/settings.js` (SECTIONS + mount), `sources.js` (auto card), `jobs.js`, CSS; tests `test_web_auto.py`. B codes against A's four functions above; until A lands, B stubs them in tests only.
- **Part 2 (after Part 1 is merged), implementer C — Windows layer.** New `askdb/outlook_close.py` (`WinLayer`, real layer, `run`, `batch`, `recover`, marker), `tests/test_outlook_close.py`; edits `askdb/ingest.py` (`batch` call, `Loader.preread`), `askdb/cli.py` (`--outlook-close`).
- **Part 2, implementer D — settings, routes, UI.** `askdb/backends.py` (`outlook_close`), `askdb/web.py` (`start_sync` flag, `sync_command` argument, `recover` at start), a probe route in new `askdb/web_mail.py`, source option in the source form, new `askdb/static/set_mail.js`, dialog and countdown in `sources.js`.
- Shared files are split by function as listed; A and C are the only ones in `ingest.py`/`cli.py` and work one after the other.
