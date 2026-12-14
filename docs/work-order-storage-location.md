# Work order: storage location, move, backup destination, project bundles (from `docs/design-storage-location.md`, 2026-12-12)

**S1 step 0 spike result (2026-12-12, macOS, uvicorn 0.x in `.venv`, Python 3):** three consecutive
`uvicorn.Server(config).run(sockets=[sock.dup()])` in one process on one listening socket, each
answering a request; `should_exit = True` set from a request handler ends a run and the next starts
on the same port; SIGINT during the third run ends that run and the loop exits with code 0. The
in-process restart (D8) holds on macOS. **Not run on Windows or in the packaged exe (U7 stays
open).** The `restart_needed` fallback is therefore not built.

**Cuts and deviations recorded (2026-12-12, storage-v08):**
- Cut (design §13 #2): same-volume rename fast path — always copy. Tests `test_same_volume_rename_fast_path`,
  `test_fast_path_falls_back_to_copy` not written.
- Cut (design §13 #5): resume of an interrupted copy — recovery offers only `취소하고 원래대로`; no
  `--resume`. Test `test_resume_skips_files_in_manifest` not written.
- Spool carry-over moves only backups made locally *because* the folder was away
  (`<workspace>/.askdb-spooled.json`); backups already in `_backups/` when the folder is changed stay,
  as the §6.1 dialog says.
- Added beyond the design after two critique rounds: delete of the previous copy needs the new copy live
  with the moved id; revive refused while the moved-to folder is live; recovery refuses to offer a
  rollback while another askdb holds the source's lock; Ctrl+C cancels a running move; extra routes
  `POST /api/backups/carry`, `POST /api/backups/target`, `POST {base}/sources/paths/fill|check`.
- `askdb web <folder>` does not print the `프로젝트 저장 위치` line on its first start (the folder was typed;
  an existing test forbids the word "ticket" in the output, which a test path contains).

"The design" = `docs/design-storage-location.md`, `§n` = its sections. Roles: Sonnet implements
one phase, Opus reviews and merges and does the steps marked **Opus**. Implement exactly the
design; where neither document decides, stop and ask the reviewer. Owner questions Q1–Q11
(design §14): the defaults hold until answered. Never push.

Base: the branch that holds 0.7 + the wiki editor when S1 starts (today `wiki-v10`). Both
documents were committed on a worktree branch cut from `main` (0.6.0): cherry-pick them first.
Record the suite count of the base before S1; every phase reports base + its new tests
(S1 +55, S2 +51, S3 +19, S4 +21 = +146).

## 0. Rules for every phase

- `.venv/bin/python -m pytest -q` green before and after, the whole suite. No existing test is
  deleted or weakened. `tests/test_static.py` changes only by adding the new file names and the
  tests design §11 names.
- **Unchanged for anyone who never opens the new screens**: `askdb web <folder>`, the default
  locations, the backup file format and names, the replies of existing routes for existing
  requests (new keys may be added), `settings.json`, `vault.json`, the CSP constant.
- **One gate**: a folder named by a request, a CLI argument, an environment variable or
  `location.json` reaches the file system only through `location.check` / `location.resolve`
  (design §1.2, §1.4). A new `Path(request_string)` anywhere else is a review failure, whatever
  it validates first.
- A path never appears in a URL, query string, location hash, log line or exception text sent
  to the browser beyond the messages the design writes.
- askdb never deletes a folder it did not create in the same operation, never follows a link
  while copying or deleting, never overwrites an existing file in a move target, never loosens
  a file mode, never edits a Windows ACL.
- Nothing from the config folder (`settings.json`, `vault.json`, `location.json`) is copied into
  a workspace, a backup or a bundle. The key-search test (design §11 S4) stays green from the
  phase that introduces it.
- Strict CSP. DOM only through `h()`; no `innerHTML` family, no inline style, no
  `localStorage`/`sessionStorage`, no `window.open`, no request outside `/api` and `/static`.
  Tokens of `docs/design-ui-v09.md` §2 only; icons are sprite symbols; no emoji.
- No new dependency. Python: stdlib + what is imported today (`ctypes` is stdlib and allowed
  only inside `osdep.py`). JS: vanilla ES modules.
- Korean UI text exactly as the design writes it (§1.4, §2, §4.7, §9); no vendor or model name.
- OS differences go into `osdep.py` (drive types, drive list, `O_NOFOLLOW`, directory fsync);
  `location.py` and `move.py` do not test `os.name`.
- Blocking work (walks, hashing, probes, copies) runs through `ctx.blocking` or a thread, never
  on the event loop.
- A phase ends with: suite count, `git diff --stat`, the screenshots it owns (§4), and its list
  of what it could not verify (added to design §12 if new).
- Other work in flight (wiki editor, repository analytics) owns `wiki*.py`, `web_wiki*.py`,
  `wiki*.js` and the sync/ingest path: this order edits none of them. Shared files
  (`web.py`, `cli.py`, `app.js`, `settings.js`, `index.html`, `test_static.py`) are touched by
  small, separate commits to keep merges easy.

## 1. Order

```
S1 setting + check + setup mode + restart ──► S2 move (+ browser) ──► S3 backup destination ──► S4 bundle + re-point
        (needs nothing)                          (needs S1)             (needs S1 only)          (needs S3 `place`)
```

S3 does not need S2: if the move is delayed, S3 and S4 can ship after S1.
Each phase is releasable: after S1 a user can choose and change the location (data moved by
hand with askdb closed, then `이 위치 사용`); after S2 the app moves it; after S3 backups go to
another disk; after S4 a project travels to another PC with guidance.

## 2. Phases

### S1 — the setting, validation, first run, setup mode (design §1, §2, §4.6, §8 CLI `show`/`set`)

Files: new `askdb/location.py`, `askdb/web_data.py`, `askdb/static/data.js`,
`askdb/static/data.css`, `tests/test_location.py`, `tests/test_web_data.py`,
`tests/test_data_cli.py`; changed `askdb/osdep.py` (drive type, mount type, `system_roots`
helpers), `askdb/cli.py` (`web` positional default `None`; `data show|set`), `askdb/desktop.py`
(passes `None`, prints the resolved place), `askdb/web.py` (`serve` loop, `create_app(place)`,
`Guard` `no_workspace`, `status.data`, `activity()`, route list), `askdb/static/app.js`
(first-run block, setup screen, `boot` reload), `askdb/static/settings.js` (mount the card),
`askdb/static/index.html` (link, script), `tests/test_static.py`, `README.md`, `exe/README.txt`.

Steps, each green on its own:

0. **Opus — spike** (design §4.6, U7): a 40-line script, not committed to `askdb/`: two
   consecutive `uvicorn.Server.run(sockets=[sock.dup()])` in one process, a request answered by
   each, Ctrl+C ends the process after the second; run on macOS and, if a Windows machine is at
   hand, there. Result recorded at the top of this file. Fails → D8 fallback (`restart_needed`
   screen); steps 5–6 then implement that instead, and nothing else changes.
1. `location.py`: file read/write (§1.1), `resolve` (§1.2), markers and `hold`/`release`
   (§1.3). Tests: the first 13 and the last 4 of `test_location.py`.
2. `osdep.py` helpers + `location.check` cheap rules + warnings (§1.4). Tests: the `test_check_*`.
3. `location.probe` (§1.5) with its timeout. Tests: `test_probe_*`.
4. CLI: `web` resolution, `data show`, `data set` (+ `--default`, `--yes`). `test_data_cli.py`.
   `askdb web projects` and `askdb web` in a folder with `./projects` behave as before
   (`test_web_without_argument_uses_resolution` covers both).
5. `web.py`: `create_app(place)`; `serve` loop; instance lock; setup mode in `Guard`;
   `activity()` (uploads counter added through `ctx`, not by editing `web_material` logic);
   `web_data.py` routes `GET /api/data`, `POST /api/data/check`, `PUT /api/data`,
   `POST /api/data/recover` (actions `retry`, `default` only). `test_web_data.py`.
6. Front end: the card (§2.4) without `옮기기` and without `폴더 찾기…`; the `다른 위치 사용…`
   dialog; the first-run block (§2.2 block 1); the setup screen (§2.3); the `boot` wait and
   reload. Static tests.
7. README "저장 위치" section, `exe/README.txt` lines, `ASKDB_DATA_DIR`.

Acceptance:
- A profile with projects in the default place and no `location.json` starts exactly as before
  and shows no picker; the marker file appears; 설정 shows `기본 위치`.
- A fresh profile shows the picker; one click on `이 위치 사용` continues; a typed
  `…/업무 자료/askdb 데이터` works and survives a restart of the process.
- Saved location on a removed folder → setup screen, nothing created anywhere; `다시 확인` after
  putting the folder back opens the projects.
- `askdb web <folder>` and `ASKDB_DATA_DIR` win, and the card says so and offers no change.
- A second `askdb web` on the same workspace exits with the design's sentence.
- `PUT /api/data` while a question runs → 409 with the activity list.
- No route returns a file name; `location.json` is 0600 in a 0700 folder (POSIX).

Who: steps 1, 4, 6, 7 **Sonnet from the spec**. Steps 2–3 Sonnet, **Opus reviews every rule of
§1.4 against its test** (this is the gate everything else trusts). Steps 0 and 5 (`serve` loop,
`Guard`): **Opus writes or pairs**; the restart and the lock order are the risk.

### S2 — the move (design §3, §4, §5, §8 CLI `move`/`recover`)

Files: new `askdb/move.py`, `tests/test_move.py`; changed `askdb/web_data.py` (move routes,
`browse`, `previous/delete`, `recover` actions `resume`/`rollback`/`revive`), `askdb/web.py`
(`Guard` `moving`; scheduler stop/restart hooks; nothing else), `askdb/location.py` (`previous`,
`move` fields), `askdb/osdep.py` (`open_nofollow`, `fsync_dir`, `list_roots`), `askdb/cli.py`
(`data move`, `data recover`, tombstone check after `Project(args.project)`),
`askdb/static/data.js` + `data.css` (wizard, moving screen, browser dialog, previous-copy row),
`askdb/static/app.js` (503 `moving` → moving screen), tests as design §11 S2.

Steps:

1. `move.plan` + the re-check that no warehouse is open in this process (design §4.4). Tests
   `test_plan_*`.
2. `move.copy`, manifest, resume. Tests `test_copy_*`, `test_source_changed_*`, `test_resume_*`,
   `test_korean_nfd_*`, `test_readonly_pack_*`.
3. `move.verify`, warehouse open check. Tests `test_verify_*`, `test_wal_*`, `test_warehouse_*`,
   `test_broken_warehouse_*`, `test_skip_derived_*`.
4. **Opus** — `move.switch`, `move.recover`, `move.rollback`, the `_step` seam and the
   parametrised crash test; the recovery table of design §4.5 row by row.
5. Server: idle refusal through `activity()`, `moving` in `Guard`, scheduler stop, project
   locks, thread + state, cancel, restart at the end, restart of the scheduler after a failure.
   Tests `test_move_*`, `test_guard_*`, `test_status_and_data_*`, `test_failed_move_*`.
6. CLI `data move`, `data recover`, the tombstone refusal. Tests.
7. Front end: wizard (§4.7), moving screen from any tab, failure body, recovery buttons on the
   setup screen, `이전 위치` row and the delete dialog (§4.8) with `move.delete_previous`.
8. Folder browser (§5): `osdep.list_roots`, route, dialog. **Cut first** (design §13.1).
9. Optional: same-volume fast path (§4.1). **Cut second.**

Acceptance:
- A workspace with 3 projects (one with a clone, one with uploads and chats, one with a Korean
  name), moved to another folder: every file identical by hash, modes and times kept, the app
  reloads on the new folder, questions work without a sync, the old folder is intact except for
  the tombstone, and neither `askdb web <old>` nor `askdb sync <old>/<project>` runs.
- Killing the process (`kill -9`) during copy, during verify, and at each switch step, then
  starting again, ends in exactly one usable workspace and never an empty one (the parametrised
  test plus one manual run per phase boundary, noted in the report).
- Start refused, with the list, while a question, a sync, a backup, a restore, an evaluation, a
  wiki build, an upload or a connection test runs; during the move every other route answers
  503 `moving`; a second browser tab shows the moving screen.
- Cancel before `전환` leaves the source as it was and removes only what the move wrote.
- `이전 사본 삭제` removes the manifest's files, leaves a file created afterwards, and reports it.
- The key-search assertion holds for the moved workspace.

Who: steps 1–3, 6, 7, 8 **Sonnet from the spec** (the copy loop is specified call by call in
§4.3; no deviation). Steps 4, 5, 9 and `move.delete_previous` **Opus writes or reviews line by
line**. A fresh reviewer runs the kill matrix by hand.

### S3 — backup destination (design §6)

Files: changed `askdb/backup.py` (`place`, spool, `verify`, `keep` from `location`, `scan`,
`find(place)`), `askdb/web_backup.py` (`scan`, `check`, `restore` + `place`, listing fields),
`askdb/web_data.py` (`PUT /api/data/backup`), `askdb/location.py` (`backup` object),
`askdb/cli.py` (`data set --backup-folder|--backup-default|--keep`), `askdb/static/settings.js`
(backup-folder block, `검사`, scan field, `where` in the list), `askdb/static/app.js` (the
first screen's restore block gets the folder field), `tests/test_backup.py`,
`tests/test_static.py`, README.

Steps:

1. `backup.place` and every use of `project.backups` / `workspace / FOLDER` through it; default
   behaviour byte-identical (the existing 21 backup tests unchanged and green).
2. `keep` setting; `verify` after writing.
3. `scan` + place registry + restore/check/delete with `place`. **Opus reviews** that a file is
   still only found through the listing of its place and that no request string is joined.
4. Spool: fallback, banner state, carry-over in `auto_pass`, `due`/`_prune` over both places.
   **Cut third** (plain error + existing retry).
5. Front end and CLI.

Acceptance:
- With no setting, nothing changes (file names, folder, retention 5).
- With `E:\backup` set: manual and automatic backups land there; `keep` 3 leaves 3 `auto` files;
  unplugged → the backup is made locally and shown as such; plugged back → it is carried over
  after a hash comparison and the local copy removed.
- A zip copied into any folder can be listed, checked and restored as a new project from the
  설정 screen and from the no-project first screen, without the browser sending a file.
- A damaged zip is reported by `검사` and refused by restore with the existing messages.

Who: steps 1, 2, 5 **Sonnet from the spec**; 3 Sonnet + **Opus review**; 4 Sonnet, **Opus
reviews the delete-after-copy order**.

### S4 — project bundle, import guidance, re-pointing folders (design §7)

Files: changed `askdb/backup.py` (kind `export`, options, manifest fields, `FILE_NAME`),
`askdb/web_backup.py` (`POST {base}/export`), new `askdb/repoint.py`, `askdb/web_data.py`
(`sources/paths` routes), `askdb/cli.py` (`export`, `import`), `askdb/static/settings.js`
(export dialog), `askdb/static/data.js` (path-mapping dialog), `askdb/static/sources.js` (entry
next to "폴더가 없습니다"), `askdb/static/app.js` (five-step guidance, import callout), new
`tests/test_bundle.py`, `tests/test_repoint.py`, `tests/test_static.py`, README, `exe/README.txt`.

Steps:

1. `backup.create(…, "export", options, target)`; manifest additions; `FILE_NAME` + listing;
   the old-reader test (`test_bundle_is_format_1_and_restores_with_the_old_rules` restores with
   the allow-lists as they are on the base branch).
2. `test_moved_workspace_backup_and_bundle_hold_no_key` (plants a key through `vault.put`, then
   searches every byte of: a moved workspace (if S2 is in), a backup, a bundle, for the key and
   every `vault.forms` of it).
3. `repoint.py` (pure functions first), routes, dialog, the entry points.
4. Export dialog, import callout, first-screen guidance, CLI `export`/`import`.
5. README: "다른 PC로 옮기기" rewritten to the five steps; "저장 위치"; the UNVERIFIED list of
   design §12 as "아직 확인되지 않은 것".

Acceptance:
- Export on PC A (or profile A), copy the zip, import on a fresh profile B with another
  workspace: project opens with wiki, categories, evaluation questions and (by default) chats
  and uploads; no schedule, no key, no connection; the callout leads to the mapping dialog; after
  mapping and one sync, a question is answered.
- A bundle renamed to `-manual.zip` restores on the base branch's askdb.
- The mapping dialog refuses a blocked folder with the existing sentence, writes nothing when
  one row is invalid, and the prefix box turns `C:\Users\kim\Documents\sales` into
  `/Users/kim/work/sales` given `C:\Users\kim\Documents` → `/Users/kim/work`.

Who: all **Sonnet from the spec**; **Opus reviews** step 1's member list (what is left out) and
step 2.

## 3. Cut order

As design §13: browser → fast path → spool → in-app delete of the previous copy → resume →
prefix box → `검사` button → `export`/`import` CLI. A cut is recorded here with its date and
removes its tests from the phase's count; the "never cut" list of design §13 is not negotiable
without the owner.

## 4. Screenshots and manual checks per phase (light and dark, 1366×768 unless noted)

| Phase | Screens |
|---|---|
| S1 | first run (default selected; typed path with a warning; a problem); 설정 › 저장 위치 (default, saved with a 200-character Korean path, pinned); `다른 위치 사용…` dialog; setup mode for `missing`, `mismatch`, `moved`; 1024 wide; keyboard-only pass; forced colours |
| S2 | wizard steps 1–4; busy list; moving screen in a second tab; failure; recovery buttons; `이전 사본 삭제…` dialog; folder browser (roots, a deep folder, 500+ entries) |
| S3 | 백업 폴더 block: connected, unavailable with spool banner; list with `이 컴퓨터` rows; scan result; `검사` results |
| S4 | export dialog; import callout; mapping dialog with prefix box; first-screen guidance |

Manual, not automatable here (each recorded as done / not done, never assumed):
Windows 10/11 with the packaged exe for every phase's acceptance list; a USB stick (exFAT) as
move target and as backup destination; a network share if one is available; OneDrive folder as
a *refused-by-choice* warning path. Whatever is not done stays in design §12 and in the README's
"아직 확인되지 않은 것".

## 5. Risks to watch in review

1. `serve` loop: a restart while a daemon backup thread writes → must be impossible (idle
   refusal precedes every restart). Check the no-`await` window.
2. Lock order in the move: `.askdb.lock` (held since start) → `moving` flag → scheduler stopped
   → project locks, released in reverse; a failure at any point releases all.
3. Windows: `os.rename` of a `.askdb-part` to its final name while an antivirus holds it —
   use `osdep.replace`'s retry only where the target is known not to exist; never turn it into
   an overwrite.
4. `location.check` being bypassed "just for tests" or "just for the CLI".
5. Existing tests call `create_app(Path)`: that signature keeps working.
6. `backup.py` is also read by the upgrade path (`on_open`): `place` must not make `upgrade`
   backups depend on an unplugged disk — they spool like `auto`.
7. Text: every refusal reaches the user as one of the design's sentences, with the path whole.
