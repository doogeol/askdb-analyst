# askdb design: storage location, moving, backup destination, project bundles (designer, 2026-12-12)

Owner request: "askdb가 데이터를 어디에 두는지 고를 수 있어야 한다. 다른 PC로 옮기거나 백업할 때
폴더를 고르게 해 달라."

Code read for this design: the main checkout as of 2026-12-12 (branch `wiki-v10`, 0.7.0 line).
**[verified]** = read in that code. This document was written in a worktree cut from `main`
(0.6.0), which lacks `backup.py`, `vault.py` etc.; cherry-pick the commit onto the working branch.
Nothing here was run: every behaviour of the new code is a specification, and §12 lists what
cannot be known before it is tried on real machines.

Words: **workspace** = the folder that holds the project folders and `_backups/` (UI: "저장 위치").
**config folder** = the per-user folder of `settings.json` and `vault.json`.

---

## 0. Today, and the decisions

### 0.1 Today **[verified]**

| Fact | Where |
|---|---|
| Packaged app (double-click) uses `osdep.data_home() / "projects"`: `%LOCALAPPDATA%\askdb`, `~/Library/Application Support/askdb`, `$XDG_DATA_HOME` or `~/.local/share/askdb` | `osdep.py` `data_home`, `desktop.py` `main` |
| `askdb web [workspace]` — positional, default the relative `projects` of the current directory; nothing is remembered | `cli.py` |
| The workspace is fixed for the life of the app: `create_app(workspace, …)` closes over it, `ctx.workspace` hands it to every `web_*` module | `web.py` |
| A project is a folder with `project.yaml` whose resolved parent is the workspace | `web.py` `is_project` |
| Backups: zip files in `<workspace>/_backups/`, fixed (`Project.backups`, `backup.FOLDER`); `auto` and `upgrade` keep 5; no bytes of a backup pass through the browser | `config.py`, `backup.py`, `web_backup.py` |
| A backup holds `project.yaml categories.yml evals.yml .gitignore semantic/ chats/ uploads/ wiki/ local/` (+ `artifacts/` when asked); never `warehouse.duckdb*`, `repos/`, `sites/`, links, `.tmp`, `.git` | `backup.py` `TOP_FILES`, `TOP_DIRS`, `_members` |
| Restore reads only from `<workspace>/_backups/`; always makes a new project | `backup.py` `find`, `restore` |
| AI settings: `<config>/settings.json`; key vault: `<config>/vault.json` (0700/0600, bound to the origin). Config = `%APPDATA%\askdb` or `~/.config/askdb`, or `ASKDB_CONFIG_DIR` | `backends.py` `settings_path`, `vault.py` `path` |
| `backends.validate` rebuilds `settings.json` from known keys: an unknown key is dropped at the next save | `backends.py` |
| A folder source stores the absolute path of the original (`{"type":"folder","path":…}`); clones are in `<project>/repos/`, website copies in `<project>/sites/` | `sources.py` |
| One writer of a warehouse across processes: `<project>/warehouse.duckdb.lock` (`model.locked`); building file `warehouse.duckdb.building` | `model.py` |
| "Stale" is decided by file times (`warehouse.duckdb` against `project.yaml`, `overrides.yml`, wiki pages) | `web.py` `warehouse_state` |
| Nothing stops a second `askdb web` on the same workspace (the port moves up to +10) | `web.py` `listen` |
| The first screen without projects offers "백업에서 복원" from `_backups/` | `app.js` |
| The MCP command shown in 설정 embeds the absolute project path | `web.py` `show_project` |

### 0.2 Decisions

| # | Decision | Why |
|---|---|---|
| D1 | The choice is saved in **`<config>/location.json`**, a file of its own. | Not in the workspace (it says where the workspace is). Not in `settings.json`: an older askdb that saves settings would silently drop the key (`validate`, above). |
| D2 | Precedence: **CLI argument > `ASKDB_DATA_DIR` > saved setting > default**. Default: `data_home()/projects` when packaged, `./projects` from source (both as today). | Nothing changes for anyone who never opens the new card. |
| D3 | A saved or pinned location that is **missing is never created and never replaced by the default**. The app starts in *setup mode* and asks. | An unplugged disk must not produce an empty second workspace that then diverges. |
| D4 | Every workspace gets a marker `.askdb-workspace.json` with an id; the id is also in `location.json`. | Recognises existing data, and notices another disk at the same drive letter. |
| D5 | Picker: **typed path + recent paths + "기본 위치" (S1), plus a server-side folder browser of existing directories (S2, first thing cut)**. | No native dialog under the strict web UI. Typing `D:\업무\분석 자료` is error-prone, so a browser is worth having; but it is a new read capability (§10 T9), so it is limited to directory names and ships after the typed path, which is sufficient on its own. |
| D6 | Changing the location is two different actions: **이 위치 사용** (point at a folder: empty, or already an askdb workspace) and **옮기기** (copy → verify → switch). | "My data is already on the disk I plugged in" and "move what I have" must not be confused. |
| D7 | Move = copy into the new folder, verify every file by SHA-256, then switch by one atomic write of `location.json`; the original is **never deleted automatically**. It is tombstoned, so at no time can two copies be opened. | Owner request; a failed move must cost nothing. |
| D8 | The app applies a new location by **restarting the web application inside the same process** (same port, same token, the page reloads). Fallback if the spike of §4.6 fails: a "askdb를 다시 시작하세요" screen. | `workspace` is closed over in 25+ places and in every `web_*` module; making it mutable is a wide, error-prone change. A fresh `create_app` is the existing, tested start path. |
| D9 | A web server holds `<workspace>/.askdb.lock` for its life; a second one on the same workspace is refused. | The chat store assumes one writer; the move needs it. |
| D10 | **The vault and the AI settings stay** in the config folder. Moving the vault is not offered. Keys never enter a backup, a bundle or the moved data. | §3.3. |
| D11 | Backup destination is a setting (one folder for all projects, in `location.json`); default `<workspace>/_backups`. Unavailable destination → the backup is made locally and carried over later. | An external disk is not always there; a skipped backup is worse than a late one. |
| D12 | A project bundle is a backup zip of kind `export`, format 1, written to a folder the user names. No download through the browser, no upload. | Keeps the rule "no bytes of a backup through the browser"; a 0.7 askdb can restore it once renamed (§7.1). |
| D13 | Folder sources are re-pointed in a path-mapping screen; every new path passes the existing `folder_target` check. | Folder sources are originals elsewhere and do not travel. |

---

## 1. The setting (`askdb/location.py`, new)

### 1.1 File

`<config>/location.json`, folder 0700, file 0600, written exactly like `settings.json`
(temp + `osdep.make_private` + `osdep.replace`). `location.path()` =
`backends.settings_path().parent / "location.json"`, so `ASKDB_CONFIG_DIR` applies and tests
never touch the real profile.

```json
{"version": 1,
 "workspace": "D:\\askdb-data",            // absolute; null = default
 "workspace_id": "9f2c…",                  // of the marker, 32 hex
 "set_at": "2026-12-12T10:00:00",
 "recent": ["D:\\askdb-data", "C:\\Users\\kim\\AppData\\Local\\askdb\\projects"],   // ≤ 5, newest first
 "previous": {"path": "…", "id": "…", "move": "a1b2…", "at": "…", "files": 1234, "bytes": 5678},  // or null
 "move": {"id": "a1b2…", "from": "…", "to": "…", "started_at": "…"},                 // or null: a move in flight
 "backup": {"folder": null, "keep": 5}}    // folder null = <workspace>/_backups
```

Reading: missing file → defaults. Damaged file, wrong types, a relative path → that field's
default; the file is left alone and `GET /api/data` carries
`"error": "저장 위치 설정 파일을 읽을 수 없어 기본 위치를 씁니다: {path}"`. Exception: when the file
is damaged *and* the default workspace has no project, setup mode is entered (D3 spirit: do not
quietly start empty). Unknown keys are kept on rewrite (read–modify–write of the parsed object),
so a later version's fields survive this one.

### 1.2 Resolution

`location.resolve(argument: Path | None, frozen: bool) -> Place`

```
Place(path, origin, state, id, detail)
origin: "cli" | "env" | "saved" | "default"
state : "ok" | "new" | "missing" | "mismatch" | "moved" | "incoming" | "unusable"
```

1. `argument` given → origin `cli`. Else `ASKDB_DATA_DIR` set and not blank → `env`. Else
   `workspace` in the file → `saved`. Else `default`.
2. The path is made absolute (`expanduser`, then `resolve()`); `env` and `saved` must already be
   absolute, else `unusable`.
3. State:
   - has `.askdb-moved.json` → `moved` (detail: where to).
   - has `.askdb-incoming.json` → `incoming` (a move's unfinished target).
   - does not exist: `default` and `cli` → `new` (created at start, as today); `env` and
     `saved` → `missing`.
   - exists, `saved`, and the marker id differs from `workspace_id` (or there is no marker but
     the folder is not empty and holds no project) → `mismatch`.
   - not a directory, or `project.yaml` directly inside (today's `serve` check) → `unusable`.
   - otherwise `ok`.
4. `ok`/`new` → the server starts normally; a missing marker is written (adoption of an existing
   workspace). Every other state → **setup mode** (§2.3). For origin `cli` the CLI prints the
   reason and exits 1 instead (a script must not hang on a question nobody sees); the
   double-click start always opens the window.

`cli.py`: the `web` positional loses its default (`nargs="?"`, `default=None`). `desktop.py`
passes `None`. `serve(argument, …)` calls `resolve`. The console line and `STARTING` print
`프로젝트 저장 위치: {path} ({how})` with how = `명령줄에서 지정` / `환경 변수 ASKDB_DATA_DIR` /
`설정에서 지정` / `기본 위치`.

Pinned = origin `cli` or `env`: the card shows the location but `이 위치 사용` and `옮기기` are
refused (409 `pinned`), because the next start would point at the old folder again.

### 1.3 Marker, tombstone, instance lock

All three are dot-files at the workspace root; `PROJECT_ID` cannot match them, so no listing
changes. Each is created with `O_CREAT|O_EXCL`, 0600, temp + replace for rewrites.

- `.askdb-workspace.json` `{"format":1,"id":"<32 hex>","created_at":…}` — written when a
  workspace is first served or chosen. Never rewritten; copied by a move (the id travels).
- `.askdb-moved.json` `{"format":1,"to":…,"move":…,"at":…}` — the tombstone. A folder with it is
  never served and never accepted as a location. Beside it `이 폴더는 옮겨졌습니다.txt` (one
  Korean sentence with the new path, for someone who finds the folder in Explorer).
- `.askdb-incoming.json` — §4.3.
- `.askdb.lock` — opened and `osdep.lock`ed by `serve` before `create_app`, released at exit;
  holds `{"pid","port"}` as text for the message. Held → exit:
  `이 저장 위치는 이미 실행 중인 askdb가 쓰고 있습니다 (포트 {port}). 그 창을 쓰거나 끈 뒤 다시 실행하세요.`
  `sync`, `mcp`, `ask` and the other one-project commands do not take it (they have
  `model.locked`).

### 1.4 Validation: `location.check(path, purpose, current) -> Report`

`purpose`: `"use"` (point at), `"move"` (target of a move), `"backup"` (backup destination),
`"export"` (bundle target), `"scan"` (folder to read backups from). One function, one list of
rules, called by every route and CLI command; nothing else accepts a location.

`Report = {path, exists, kind, suggestion, problems[], warnings[], free, need}`;
`kind`: `"missing" | "empty" | "workspace" | "other"`. A problem refuses; a warning must be
accepted by code in the request (`"accept": ["cloud", …]`), else 409 `needs_accept`.

**Problems** (code — Korean text; ✔ = applies to the purposes listed)

| Code | Rule | Text | Purposes |
|---|---|---|---|
| `relative` | not absolute after `expanduser`; contains NUL or a control character; longer than 1000 | 전체 경로를 입력하세요. 예: D:\askdb-data | all |
| `not_dir` | exists and is not a directory | 폴더가 아닙니다. | all |
| `no_parent` | does not exist and its parent does not exist either (only one level is created) | 상위 폴더가 없습니다: {parent} | use move backup export |
| `missing` | does not exist | 폴더가 없습니다. | scan |
| `root` | a drive or file-system root, or the home folder itself, or a parent of home | 드라이브나 홈 폴더 자체는 쓸 수 없습니다. 그 안에 폴더를 만들어 지정하세요. | use move backup |
| `system` | inside (or equal to, or containing) `location.system_roots()`: Windows `SystemRoot`, `ProgramFiles`, `ProgramFiles(x86)`, `ProgramData`; POSIX `/etc /bin /sbin /usr /System /Library /private/etc /private/var /dev /proc /sys /boot`; plus the secret folders of `osdep.blocked_roots()` that are not app-data (`~/.ssh ~/.aws ~/.gnupg ~/.azure ~/.kube ~/.docker`) | 시스템 폴더에는 둘 수 없습니다. | all |
| `own` | equal to, inside, or containing the config folder; inside the packaged app's own folder (`Path(sys.executable).parent` when frozen: it is replaced at every upgrade) | askdb의 설정 폴더나 프로그램 폴더에는 둘 수 없습니다. | all |
| `in_project` | the folder or any parent holds `project.yaml` | 프로젝트 폴더 안에는 둘 수 없습니다. | use move backup export |
| `in_workspace` | inside the current workspace (other than, for `backup`/`export`, exactly `_backups`), or a parent of it | 지금 저장 위치의 안이나 바깥 폴더는 고를 수 없습니다. | move backup export |
| `same` | `osdep.same` as the current workspace | 지금 쓰는 위치입니다. | use move |
| `moved` / `incoming` | has a tombstone / an incoming marker | 다른 곳으로 옮긴 폴더입니다. / 옮기다 만 폴더입니다. | use move |
| `not_empty` | `kind == "other"`: holds anything except `.DS_Store desktop.ini Thumbs.db` and is not a workspace → `suggestion` = `<path>/askdb-data` | 비어 있지 않은 폴더입니다. 이 안에 askdb-data 폴더를 만들어 쓸까요? | use move |
| `exists` | `kind == "workspace"` | 이미 askdb 데이터가 있는 폴더입니다. 옮기려면 빈 폴더를 고르세요. | move |
| `no_write` | the probe (§1.5) could not create, write, rename or delete | 이 폴더에 쓸 수 없습니다 ({reason}). | use move backup export |
| `no_lock` | the probe could not lock a file, or the DuckDB probe failed | 이 위치에서는 파일 잠금이 되지 않아 분석 DB를 안전하게 쓸 수 없습니다. | use move |
| `too_long` | Windows: `len(path) + longest relative path in the data + 1 ≥ 260` (for `use` on an empty folder: `len(path) > 120`) | 경로가 너무 깁니다 (Windows 260자 제한). 더 짧은 위치를 고르세요. | use move |
| `no_space` | `free < need`; need = bytes to copy + max(500 MB, 5 %) for `move`, 500 MB for `use`, the size of the newest backup × 2 for `backup` | 여유 공간이 부족합니다. 필요 {need}, 남은 공간 {free}. | use move backup export |
| `collision` | `move` onto a case-insensitive target (probe): two names in one folder equal after NFC + casefold (list, first 20) | 대소문자만 다른 이름이 있어 이 디스크로 옮길 수 없습니다: {names} | move |
| `big_file` | `move`: a file ≥ 4 GiB and the probe could not extend a file past 4 GiB (FAT32) | 4GB가 넘는 파일이 있어 이 디스크로 옮길 수 없습니다. | move |

**Warnings**

| Code | Rule | Text |
|---|---|---|
| `cloud` | a path part (casefold) starts with `onedrive`, `dropbox`, `google drive`, `googledrive`, `icloud`, `box`, `naver mybox`, `synology`; or the path is under `%OneDrive%`, `%OneDriveCommercial%`, `~/Library/CloudStorage`, `~/Library/Mobile Documents`; or `osdep.online_only(path)` | 동기화 폴더(OneDrive 등)로 보입니다. 분석 DB가 동기화 도중 깨지거나 잠길 수 있습니다. 백업 폴더로는 좋지만 저장 위치로는 권하지 않습니다. |
| `network` | Windows: starts with `\\`, or `GetDriveTypeW` says `DRIVE_REMOTE`; Linux: the longest matching mount in `/proc/mounts` has type `nfs* cifs smb* fuse.sshfs 9p`; macOS: under `/Volumes` and `statvfs` `f_flag` lacks `ST_LOCAL` when the constant exists, else not decided | 네트워크 폴더입니다. 연결이 끊기면 askdb가 멈추거나 자료가 깨질 수 있습니다. |
| `removable` | Windows `DRIVE_REMOVABLE`; macOS/Linux: under `/Volumes`, `/media`, `/run/media`, `/mnt` | 뺄 수 있는 디스크입니다. 연결되어 있지 않으면 askdb가 시작할 때 위치를 다시 묻습니다. |
| `shared` | POSIX: the folder exists and group or others can read it; Windows: not under the user's profile | 이 PC의 다른 사용자가 읽을 수 있는 위치일 수 있습니다. 대화와 올린 파일은 암호화되지 않습니다. |
| `no_modes` | the probe set 0600 and read back something else (exFAT, SMB) | 이 디스크는 파일 권한을 지원하지 않습니다. 디스크를 가진 사람은 누구나 읽을 수 있습니다. |
| `link` | the typed path differs from `resolve()` because a part is a symlink or junction (`osdep.is_link` on each part) — shown with the real path, which is what is saved | 바로 가기(링크)를 거친 경로입니다. 실제 위치로 저장합니다: {real} |
| `long` | Windows, `60 < len(path) ≤ 120` | 경로가 깁니다. 저장소나 올린 파일의 긴 이름이 260자 제한에 걸릴 수 있습니다. |
| `workspace_here` | `use`, `kind == "workspace"`: lists its projects (names, count) | 이 폴더의 askdb 데이터를 엽니다. 프로젝트 {n}개: {names} |

For `backup` only `cloud` is not a warning (it is fine there). `network`, `removable`,
`shared`, `no_modes` still show for `backup` and `export`, as information without `accept`.

Korean, spaces, and other Unicode in the path are **allowed**; the path is kept as typed after
NFC normalisation and compared through `osdep.same`. Tests cover `D:\업무 자료\askdb 데이터`.

### 1.5 The probe (`location.probe(folder) -> dict`)

Runs only after the cheap rules pass, inside the target (creating the one missing level first
for `use`/`move` only when the request says `"create": true`; `check` alone never creates).
Works in `<folder>/.askdb-probe-<16 hex>/`, removed in `finally`:

1. `mkdir` 0700, create a file `O_EXCL` 0600, write 4 KiB, `fsync`, read back, `osdep.replace`
   it over a second file, `osdep.lock`/`unlock` it → `no_write`, `no_lock`.
2. Create `Aa.probe`; `os.path.lexists("aA.probe")` → `case_insensitive`.
3. Create a file named `한글 이름.probe`; list the folder; the name must match after NFC.
4. `os.stat` mode of the 0600 file → `no_modes`.
5. Only for `use`/`move`: `duckdb.connect` a file there, one `CREATE TABLE`/`INSERT`, close,
   reopen `read_only=True`, `SELECT`, close → `no_lock` with the engine's message. Skipped with
   a recorded note when `duckdb` cannot be imported.
6. Only when the plan has a file ≥ 4 GiB: `truncate(2**32 + 1)` on an empty file → `big_file`.
7. `shutil.disk_usage` → `free`. Whole probe capped at 10 s (thread + timeout): a hanging
   network share yields `no_write` with reason `응답 없음`.

---

## 2. First run and the 설정 card

### 2.1 When the picker shows

`GET /api/status` gains `"data": {"origin", "first_run", "setup", "boot"}`.

- `first_run` is true when origin is `default`, there is no `location.json`, and the default
  workspace has no project. **An existing installation never sees the picker**: its projects
  are in the default place, which is adopted (marker written) silently.
- The picker is the first block of the existing no-project screen, above "새 프로젝트" and
  "백업에서 복원". The default is preselected; one click on `이 위치 사용` continues. It does not
  block: creating a project without touching it keeps the default (and writes `location.json`
  with `workspace: null`, so the picker is not shown again).

### 2.2 First-run wireframe (Hanji+: tokens of `docs/design-ui-v09.md` §2 only; 680 px column, one primary button, no icon without a label)

```
askdb 시작하기

1  데이터를 어디에 둘까요?
   프로젝트, 대화, 올린 파일, 위키, 백업이 이 폴더에 저장됩니다.
   AI 연결 설정과 API 키는 여기에 들어가지 않고 이 컴퓨터에만 남습니다.

   (•) 기본 위치   C:\Users\kim\AppData\Local\askdb\projects
   ( ) 다른 폴더   [ D:\askdb-data                                  ] [폴더 찾기…]
                   최근: D:\askdb-data · E:\backup\askdb            (S2부터)
       ┌ 확인 결과 ───────────────────────────────────────────────┐
       │ 새로 만듭니다 · 남은 공간 212 GB                          │
       │ ! 뺄 수 있는 디스크입니다. 연결되어 있지 않으면 …         │
       │   [ ] 알고 있습니다                                       │
       └──────────────────────────────────────────────────────────┘
   [이 위치 사용]                                  나중에 설정에서 바꿀 수 있습니다.

2  새 프로젝트  …(지금 화면 그대로)
3  다른 PC에서 가져오기 — 백업·내보낸 파일(zip)이 있는 폴더: [            ] [찾기]   (S3/S4)
```

- The path field: `label` "폴더 경로", `autocomplete="off"`, `spellcheck="false"`; check runs
  on blur and on `확인` (never per keystroke: each check touches the disk). Result region is
  `role="status"`; problems `role="alert"`. A problem disables the primary button and says why
  in text, never by colour alone.
- Choosing an existing askdb workspace shows `workspace_here` and the button reads
  `이 데이터 열기`.

### 2.3 Setup mode (the location cannot be used)

The server runs without a workspace: `Guard` answers every `/api` route except
`GET /api/status` and `/api/data*` with 503 `{"code": "no_workspace"}`; no scheduler, no hub.
The page shows only:

```
저장 위치를 열 수 없습니다

E:\askdb-data  (설정에서 지정)
폴더가 없습니다. 디스크가 연결되어 있는지 확인하세요.          ← per state, below

[다시 확인]   [다른 위치 선택…]   [기본 위치로 시작]

기본 위치로 시작해도 E:\askdb-data 의 데이터는 그대로 있습니다. 다시 연결한 뒤 설정에서 돌아갈 수 있습니다.
```

| State | Sentence | Extra action |
|---|---|---|
| `missing` | 폴더가 없습니다. 디스크가 연결되어 있는지 확인하세요. | |
| `mismatch` | 같은 경로에 다른 폴더가 있습니다. 다른 디스크가 연결된 것일 수 있습니다. | `이 폴더를 그대로 사용` (runs `check` as `use`) |
| `moved` | 이 폴더는 {to} 로 옮겨졌습니다. | `옮긴 위치 열기` |
| `incoming` | 옮기다가 끝나지 않은 폴더입니다. | §4.5 recovery buttons |
| `unusable` | {problem text of §1.4} | |

`기본 위치로 시작` writes `workspace: null` and keeps the old path as first entry of `recent`.
`다시 확인` re-runs `resolve`. Each success restarts the app (§4.6).

### 2.4 The card: 설정 › 저장 위치 (new section before "백업과 복원", in the "이 컴퓨터" group)

```
저장 위치
프로젝트, 대화, 올린 파일, 위키가 저장되는 폴더입니다.

  D:\askdb-data                                   [복사]
  설정에서 지정 · 프로젝트 4개 · 3.2 GB 사용 · 남은 공간 212 GB
  ! 뺄 수 있는 디스크입니다. …                                   ← current warnings, as text

  [다른 위치로 옮기기…]   [다른 위치 사용…]   [기본 위치로]

  여기에 들어가지 않는 것
  · AI 연결 설정, API 키: 이 컴퓨터의 C:\Users\kim\AppData\Roaming\askdb (옮기지 않습니다)
  · 폴더 자료의 원본: 등록한 경로를 그대로 읽습니다  [자료 폴더 다시 연결]
  ─────────────────────────────────────────────────────────────
  이전 위치  C:\Users\kim\AppData\Local\askdb\projects · 3.2 GB · 2026-12-12 옮김
  새 위치에서 문제가 없는지 확인한 뒤 지우세요.   [복사]   [이전 사본 삭제…]
```

- Pinned: the three buttons are replaced by
  `명령줄(또는 환경 변수 ASKDB_DATA_DIR)로 지정되어 여기서 바꿀 수 없습니다.`
- Usage (`3.2 GB`) is computed in a thread on request (`GET /api/data?usage=1`), capped at 20 s,
  shown as `계산 중…` then the number or `계산하지 못했습니다`.
- `다른 위치 사용…` opens a dialog with the same field and result region as §2.2, and the
  sentence `지금 데이터는 옮기지 않습니다. 고른 폴더의 데이터(없으면 빈 상태)로 바뀝니다.`
- `기본 위치로` is `다른 위치 사용` with the default path.

---

## 3. What moves, what stays

### 3.1 Inside the workspace — moves

| Item | Moved | Note |
|---|---|---|
| every project folder (`is_project`): `project.yaml`, `categories.yml`, `evals.yml`, `.gitignore`, `semantic/`, `chats/` (with `trash/`), `uploads/`, `wiki/` (pages, assets, trash), `local/`, `artifacts/` | yes | user content: fsynced, hashed |
| `warehouse.duckdb` (+ a non-empty `warehouse.duckdb.wal` beside it) | yes, unless "다시 받기" | derived; §4.4 |
| `repos/` (clones), `sites/` (website copies) | yes, unless "다시 받기" | derived; hashed, not fsynced |
| `_backups/` | yes | the zips are the user's history |
| `.askdb-workspace.json` | yes | the id travels |
| anything else at the workspace root or in a project that askdb does not know | yes | "everything in the folder" is the only rule a user can predict |
| `*.tmp`, `.tmp/` folders, `warehouse.duckdb.building`, `warehouse.duckdb.lock`, `.restore-*`, `.askdb.lock`, `.askdb-probe-*` | no | leftovers and locks; recreated |
| symlinks, junctions, sockets, devices | no | never followed, never copied; listed in the report. A link inside `repos/` is put back by the next sync's checkout (**unverified**, §12) |

Option on the wizard's first step, off by default:
`[ ] 받아 온 사본(저장소·웹사이트)과 분석 DB는 옮기지 않고, 새 위치에서 다시 동기화합니다 (더 빠름)`.
Default is to move them: re-cloning needs the network and credentials that may not be at hand,
and the user expects to ask a question right after the move.

### 3.2 Outside the workspace — stays

| Item | Stays in | Shown as |
|---|---|---|
| `settings.json` (connection type, model, direct address, consent, test records, 근거 번호) | config folder | card line "여기에 들어가지 않는 것" |
| `vault.json` (API key) | config folder | same line |
| `location.json` | config folder | — |
| text-mode records, run folders (`askdb-run-*` in the temp folder) | config / temp | — |
| originals of folder sources | wherever they are | `자료 폴더 다시 연결` |

### 3.3 Why the vault does not move, and keys never travel

1. The key's protection **is** its place: the user profile's permissions (0700/0600; the Windows
   profile ACL). A workspace may be an external disk, a company share or a sync folder, where
   none of that holds.
2. A workspace, a backup or a bundle is made to be copied and handed over; a key inside would
   leave with every copy, unencrypted (askdb encrypts nothing), to people who should use their
   own key.
3. A lost disk would mean a key to revoke, and nobody would know it was on the disk.
4. Typing a key again costs a minute; the vault already binds a key to one origin and asks again
   when the address changes — the same rule, applied to "another PC".
5. Consent ("데이터 전송 동의") is given by a person on a machine; carrying it to another
   person's PC would send their data without their consent.

Therefore: no option to move or export the vault; `ASKDB_CONFIG_DIR` remains the (documented,
expert) way to place the config folder elsewhere. A test plants a known key and searches every
byte of a moved workspace, a backup and a bundle for it and its `vault.forms` (§11).

After a move the app says what the user must redo elsewhere — nothing; on another PC: connect
the AI and type the key (§7.4).

---

## 4. The move (`askdb/move.py`, new; `web_data.py`; `Guard`)

### 4.1 Phases

```
preflight → stopping → copying → verifying → switching → done
                 └────────────┴──────────┴──→ failed (rolled back; source untouched)
```

| Phase | What happens | Cancel |
|---|---|---|
| preflight | `location.check(path, "move")`; `move.plan`: walk the workspace (no links followed), per file `(rel, size, mtime_ns, mode)`, totals, longest relative path, largest file, collisions, skipped list. Nothing is written. The wizard shows the numbers. | n/a |
| stopping | Refuse unless idle (§4.2). Set `moving` (Guard, §4.2). Stop the scheduler. Take `model.locked` of every project. Write `location.json.move`. | yes |
| copying | Create the target (0700) and `.askdb-incoming.json` first, then copy (§4.3). | yes |
| verifying | Re-read every copied file and compare SHA-256 with the hash taken from the source stream; re-stat every source file (size, `mtime_ns` unchanged); compare the file sets; open each moved warehouse read-only (§4.4). | yes |
| switching | §4.3 commit steps 1–5. | **no** |
| done | Release locks; restart the app on the new workspace; report. | — |

Same-volume fast path (optional step, §13): when source and target are on one volume
(`st_dev` equal and a probe rename between them succeeds) and the target does not exist or is
empty, the whole move is `os.rename(workspace, target)` after `stopping`; recovery knows the
state from which of the two paths exists. No previous copy remains, and the wizard says so
before starting: `같은 디스크라 복사하지 않고 바로 옮깁니다. 이전 폴더는 남지 않습니다.` If the
rename fails (Windows: a file held open) the normal copy path runs.

### 4.2 What is stopped and refused

Start is refused with 409 `busy` and a list while any of these is true — nothing is cancelled
on the user's behalf:

| Running | Sentence in the list | Offered |
|---|---|---|
| a question (`hub.asks`) in any project | 답변 중인 대화 {n}개 | `모두 중지` (existing cancel-all per project) |
| a sync (`hub.sync.running`), manual or automatic | 동기화 중: {project} | `중지` (existing cancel) |
| a backup thread, a restore | 백업/복원 중: {project} | wait (cannot be cancelled) |
| an evaluation, a wiki build | 평가/위키 만드는 중: {project} | existing cancel |
| an upload in flight, a connection test | 파일 올리는 중 / 연결 테스트 중 | wait / cancel |
| another process holds a project's `warehouse.duckdb.lock` (a CLI `sync`) | 다른 창에서 동기화 중: {project} | wait |

`web.py` gets one function `activity() -> list[dict]` that reads these (the pieces exist:
`hub.busy`, `hub.backup`, `hub.eval`, `hub.wiki`, `test["running"]`, the restore state of
`web_backup`, an uploads counter to add in `web_material`). The check and the setting of
`moving` happen with no `await` between them.

While `moving` is set (stopping … switching, and during recovery):

- `Guard` answers every `/api` request except `GET /api/status`, `GET|POST /api/data/move*`
  and `GET /api/data` with 503 `{"error": "저장 위치를 옮기는 중입니다.", "code": "moving"}`. This is
  one check in `Guard.refusal`, before routing, so no handler needs to know.
- The scheduler loop (`run_scheduler`: automatic sync, automatic backup) is cancelled and
  awaited before the first byte is copied; it is not restarted (the app restarts).
- `app.js`: any 503 `moving` (from any tab or window) replaces the page with the progress
  screen of §4.7 and polls `GET /api/data/move` every 2 s.
- Other processes: `model.locked` of every project is held for the whole move, so a CLI
  `askdb sync` gets "다른 sync 가 실행 중입니다." An `askdb mcp` server started by an outside
  OpenCode only reads; it cannot be detected or stopped. It keeps reading the old folder
  (harmless) until the tombstone makes its next start fail (§4.8).

### 4.3 Copy, verify, switch — and why two live copies cannot exist

Target marker, written before anything else, rewritten at state changes (temp + replace):

```json
{"format": 1, "move": "a1b2…", "from": "C:\\…\\projects", "from_id": "9f2c…",
 "state": "copying" | "verified", "started_at": "…", "skip_derived": false}
```

A folder with `.askdb-incoming.json` is never served (§1.2) and never accepted as a location.

**Copy** (`move.copy`), one file at a time, directories first in sorted order:

- Open the source with `O_RDONLY | O_NOFOLLOW` (POSIX); `fstat` must be a regular file with the
  planned size and `mtime_ns`, else the move fails with
  `옮기는 동안 바뀐 파일이 있습니다: {rel}` (something outside askdb is writing).
- Create each directory with `mkdir` (mode of the source `& 0o700` at least 0700 on POSIX), then
  `lstat` it: it must be a real directory (`not osdep.is_link`) — a link put there meanwhile
  refuses the move (T3).
- Write to `<dir>/<name>.askdb-part` opened `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, mode = source
  mode `& 0o777` (so `chats/`, `uploads/`, `local/` stay 0600), in 1 MiB chunks while feeding
  SHA-256; `fsync` for everything outside `repos/` and `sites/`; `os.utime(ns=)` to the source
  times (staleness is decided by file times, §0.1); then `os.rename` to the final name, which
  must not exist (`O_EXCL` on the part file plus `os.link`-free check `not lexists(final)`;
  on failure: refuse, never overwrite).
- Append `{"rel","size","mtime_ns","sha256"}` to `<target>/.askdb-incoming.jsonl` (flushed every
  200 files and at the end). **Resume**: a file listed there whose final name exists with that
  size is skipped; a `.askdb-part` file is deleted and copied again.
- Progress: `files_done/files`, `bytes_done/bytes`, `current` (project name only, never a file
  name of the user's in a log).

**Verify** (`move.verify`): every manifest line → hash the target file again from disk and
compare; `lstat` the source again; then the set of target files must equal the manifest (no
extra file besides the two marker files). Marker → `"state": "verified"` (fsync, and on POSIX
fsync of the target directory).

**Switch** (`move.switch`), each step idempotent:

1. Write the tombstone `.askdb-moved.json` into the source. *From here the source is dead.*
2. `location.json`: `workspace = target`, `workspace_id`, `previous = {source…}`, `move = null`,
   `recent` — one atomic replace. *From here the target is the saved location.*
3. Delete `.askdb-incoming.json` in the target (the manifest `.askdb-incoming.jsonl` is moved to
   `<config>/moves/<move id>.jsonl`: `이전 사본 삭제` needs it). *From here the target is live.*
4. Release the project locks and `.askdb.lock` of the source; take `.askdb.lock` of the target.
5. Restart the app (§4.6).

Liveness: the source is live until step 1; the target is live from step 3. Between 1 and 3
**neither** is — never both. A crash there is repaired forward (§4.5).

### 4.4 DuckDB files

- Nothing in this process has a warehouse open during the copy: questions and SQL are refused by
  the Guard, the sync cannot run (lock held), and `db.run_query` connects read-only per call
  **[verified]**. The implementer re-checks that it closes on every path and that no MCP child
  process of a finished question is still alive (S2 step 1).
- `warehouse.duckdb` is copied like any file, under the lock. A non-empty `.wal` beside it
  (a writer died) is copied in the same pass, right after, so the pair is consistent; an empty
  one is skipped.
- After verifying, each copied warehouse is opened `read_only=True` and `SELECT 1` is run. A
  failure does **not** fail the move (the file is derived): the copy is removed from the target
  and the report says `{project}: 분석 DB를 옮기지 못했습니다. 동기화하면 다시 만듭니다.`
- `warehouse.duckdb.building` is never copied. With "다시 받기" none of this applies.

### 4.5 Crash, recovery, cancel

Ground truth is the markers; `location.json.move` only says where to look. `move.recover()`
runs in `serve` before `resolve`, and for `askdb data recover`:

| Found | Meaning | Action |
|---|---|---|
| `move` set; target has marker `copying`; source has no tombstone | died while copying or verifying | **Ask** (setup screen / CLI): `이어서 옮기기` (resume: preflight again, then copy with the manifest) or `취소하고 원래대로`. Until answered the source is served normally? **No**: the app starts in setup mode with these two buttons, because a resumed copy needs the source unchanged. |
| target marker `verified`; source has no tombstone | died before step 1 | same question; `이어서` goes straight to verify → switch |
| source has tombstone; `location.json` still points at the source | died between 1 and 2 | roll forward: steps 2–5, no question |
| `location.json` points at target; target still has the marker `verified` | died between 2 and 3 | roll forward: step 3–5 |
| target missing or unreadable, marker cannot be read, source has tombstone | disk gone after step 1 | setup mode: `옮긴 위치를 찾을 수 없습니다.` + `이전 위치로 되돌리기` (deletes the tombstone, restores `location.json`) |
| `move` set but neither marker exists | the target was deleted by hand | clear `move`; start normally |

`취소하고 원래대로` and `POST /api/data/move/cancel` (before switching): stop the copy thread at
the next chunk, then `move.rollback`: delete the target **only if** it holds
`.askdb-incoming.json` with this move's id, and only the entries of the manifest plus part files
and then-empty directories (never `rmtree` of a path taken from a file); clear `move`; lift
`moving`; restart the scheduler (same app continues). A failed move does exactly the same and
keeps `error` and the report for the wizard.

`이전 위치로 되돌리기` exists only in the recovery row above and as
`askdb data recover --revive <folder>`; the normal card has no undo (moving back is another
move, with the same guarantees).

### 4.6 Applying a new location: the in-process restart

`serve()` becomes a loop:

```python
sock = listen(port); token = …                      # once: the port and the session survive
while True:
    place = location.resolve(argument, osdep.frozen())      # after move.recover()
    held = location.hold(place) if place.usable else None   # .askdb.lock
    app = create_app(place, port, token)                    # place.path may be unusable: setup mode
    server = uvicorn.Server(config(app))
    app.state.restart = lambda: (setattr(app.state, "again", True), setattr(server, "should_exit", True))
    server.run(sockets=[sock.dup()])                        # uvicorn closes what it is given
    location.release(held)
    if not getattr(app.state, "again", False):
        break
```

- `create_app(place, …)` keeps accepting a plain `Path` (the tests call it that way in 13 places):
  a `Path` means origin `cli`, state `ok`.
- `GET /api/status` → `data.boot`: a random id per `create_app`. After a request that answers
  `{"restart": true}` the page waits for `boot` to change (poll 500 ms, up to 30 s), then
  `location.reload()`. The cookie is the same token, so no new sign-in.
- The lifespan shutdown already stops questions, syncs, evaluations, wiki builds and the
  scheduler **[verified]**; backup threads are daemon threads, hence the idle check before any
  restart (`PUT /api/data` uses the same `activity()` refusal as the move).
- **Spike first (S1 step 0, Opus)**: two consecutive `Server.run` in one process with a
  duplicated listening socket, on macOS and Windows, with Ctrl+C still ending the process.
  If it does not hold: the restart is replaced by a 503 `restart_needed` state and the screen
  `저장 위치를 바꿨습니다. askdb를 끄고 다시 실행하세요.` Everything else in this design is the same.

### 4.7 Wizard wireframes (a dialog of four steps; step names in a numbered list at the top, the current one `aria-current="step"`)

```
1 위치 고르기 ─ 2 확인 ─ 3 옮기는 중 ─ 4 완료

[1] 어디로 옮길까요?
    지금: C:\Users\kim\AppData\Local\askdb\projects   프로젝트 4개 · 파일 18,204개 · 3.2 GB
    새 위치  [ D:\askdb-data                              ] [폴더 찾기…]
             확인 결과 (§2.2와 같은 영역)
    [ ] 받아 온 사본(저장소·웹사이트)과 분석 DB는 옮기지 않고, 새 위치에서 다시 동기화합니다 (더 빠름)
                                                              [취소]  [다음]

[2] 옮기기 전에 확인하세요
    C:\Users\kim\AppData\Local\askdb\projects  →  D:\askdb-data
    · 파일 18,204개, 3.2 GB를 복사하고 하나씩 대조합니다. 예상 시간은 디스크에 따라 다릅니다.
    · 옮기는 동안 질문, 동기화, 백업을 할 수 없습니다.
    · 원래 폴더는 지우지 않습니다. 끝난 뒤 직접 지울 수 있습니다.
    · AI 연결 설정과 API 키는 옮기지 않습니다. 이 컴퓨터에서는 그대로 쓸 수 있습니다.
    · 옮기지 않는 것: 링크 3개 (목록 보기)
    ! 지금 실행 중인 작업이 있습니다: 동기화 중: 영업분석 [중지]            ← only when busy
                                                       [이전]  [옮기기 시작]

[3] 옮기는 중입니다. 이 창과 askdb를 닫지 마세요.
    복사 12,431 / 18,204개 · 2.1 / 3.2 GB        [████████████░░░░░░]  (progress, aria-valuenow)
    지금: 영업분석
    단계: 복사 → 대조 → 전환
                                                              [취소]      ← gone at "전환"

[4] 옮겼습니다
    새 위치: D:\askdb-data
    · 파일 18,204개를 대조했습니다.
    · 옮기지 않은 것: 링크 3개 (보기)
    · 이전 폴더는 그대로 있습니다: C:\…\projects  — 새 위치에서 확인한 뒤 설정에서 지울 수 있습니다.
    · OpenCode에 이 프로젝트를 직접 연결해 두었다면 다시 연결하세요 (설정 › OpenCode에서 직접 쓰기).
    · 바로가기나 스크립트에 폴더를 적어 두었다면 새 위치로 바꾸세요.
                                                              [확인]
```

Failure replaces step 3's body: `옮기지 못했습니다. 원래 위치 그대로입니다.` + the reason +
`새 위치에 복사하던 파일은 지웠습니다.` (or `지우지 못한 파일이 있습니다: {path}`) + `[닫기]`.
Focus moves to the step heading at each step; `Esc` closes steps 1, 2, 4 and asks
`옮기기를 취소할까요?` in step 3.

### 4.8 After the move

- `이전 사본 삭제…` (card, §2.4): dialog `이전 폴더의 askdb 데이터를 지웁니다. 되돌릴 수 없습니다.`
  + the path + `확인하려면 폴더 이름 "{name}" 을 입력하세요`. `move.delete_previous()` requires:
  `previous` in `location.json`; the folder's tombstone carries the same move id; the folder is
  not the current workspace (`osdep.same`); then deletes exactly the files of
  `<config>/moves/<id>.jsonl` whose size still matches, the files skipped as derived when
  "다시 받기" was chosen are **not** deleted unless the dialog's second checkbox
  `옮기지 않은 사본(저장소·웹사이트·분석 DB)도 지우기` is ticked, then empty directories, the
  tombstone and its `.txt` last. Whatever else is found stays, and is listed:
  `남긴 파일 {n}개 (옮긴 뒤 새로 생긴 파일)`. Links are unlinked, never followed.
- CLI commands on a project whose workspace is tombstoned (`sync`, `ask`, `mcp`, …) exit with
  `이 폴더는 {to} 로 옮겨졌습니다. 새 위치의 프로젝트를 지정하세요.` — one check in `cli.main`
  after `Project(args.project)`.
- Backups: with the default destination, `_backups/` moved with the data. A custom destination
  is unchanged.

---

## 5. Folder browser (`POST /api/data/browse`; S2, cut first)

`{"path": null | "<absolute>"}` → `{"path", "parent", "roots": [{"path","label"}],
"dirs": [{"name", "enter": bool}], "truncated": bool}`.

- `null` → the roots: home, the default workspace's parent, each `recent`, and the drives
  (Windows: `os.listdrives()` when it exists (3.12), else `GetLogicalDrives` through `ctypes`;
  POSIX: `/`, and the entries of `/Volumes`, `/media/<user>`, `/run/media/<user>`, `/mnt`).
- Directories only. No files, sizes, dates or counts. Names beginning with `.` or `$`, Windows
  hidden/system attributes, and everything under `location.system_roots()` and
  `osdep.blocked_roots()` are left out. Links are listed with `"enter": false`. At most 500
  names, sorted with `casefold`, `truncated` beyond that. `os.scandir` with a 5 s cap.
- The path comes back only through `location.check` when the user presses `이 폴더 선택`; the
  browser itself decides nothing.
- UI: a dialog with a breadcrumb (each part a button), a `listbox` of folders (`Enter` enters,
  `Backspace` goes up), `새 폴더 이름 [        ]` (appended to the path as the one level that
  `check` may create), `이 폴더 선택`.

Why not typed-only: the people this is for do not know their own paths. Why not browser-only:
it is cut-able, UNC paths cannot be reached by browsing, and a path pasted from Explorer is the
fastest input for those who can.

---

## 6. Backup destination (`backup.py`, `web_backup.py`, `location.py`)

### 6.1 Setting and resolution

`location.json` `"backup": {"folder": null | "<absolute>", "keep": 5}`; `keep` 1–30, for `auto`
only (`upgrade` stays 5, `manual` and `export` stay until deleted).

`backup.place(workspace) -> Places(main, spool)`: `main` = the configured folder, else
`<workspace>/_backups`; `spool` = `<workspace>/_backups` (equal to `main` by default). Every
use of `project.backups` and `workspace / FOLDER` in `backup.py` and `web_backup.py` goes
through it. `Project.backups` stays as the spool path.

Card (설정 › 백업과 복원, new top block; this part is per computer, the rest per project as today):

```
백업 폴더
  E:\askdb-backup                                   [복사]   [바꾸기…]   [기본으로]
  연결됨 · 남은 공간 48 GB
  자동 백업은 최근 [ 5 ▾ ]개를 남깁니다.
  ! 백업 폴더에 연결할 수 없어 이 컴퓨터에 2개를 만들어 두었습니다. 연결되면 옮깁니다.  [지금 옮기기]

다른 폴더의 백업에서 복원
  [ F:\받은 파일                                    ] [찾기]
```

`바꾸기…`: the field and result region of §2.2 with `purpose: "backup"`, plus
`지금 있는 백업 {n}개는 옮기지 않습니다. 이전 폴더에 그대로 있습니다: {old}` (existing backups are
not moved: they are the safety net and may be on a disk that is not there; the list keeps
showing both places while the old one is the spool).

### 6.2 Making a backup

- `main` usable (exists or its one missing level can be made, a 4 KiB write test passes, free
  space ≥ 2 × the project's last backup or 500 MB) → write there, as today (temp + replace).
- Otherwise → write to `spool`, set `hub.backup["spooled"] = True`; the listing marks the file
  `"where": "local"`. Not an error; the banner of the wireframe says it.
- After writing (both cases): reopen the zip, `testzip()`, member count against the manifest
  (`backup.verify(path) -> None | BackupError`). A failure deletes the file and is the backup's
  error (`백업 파일을 확인하지 못해 지웠습니다. 다시 시도하세요.`).
- Scheduler pass (the existing `auto_pass`, once per idle project): if `spool != main` and
  `main` is usable and the spool has files → for each, copy to `main` as temp, compare SHA-256
  of both, replace into place, then delete the local one. A name that exists in `main` with the
  same hash is just deleted locally; with another hash it stays local and is reported.
- `due()` and `_prune` look at the union of both places (so an unplugged disk does not cause a
  backup at every pass, and retention counts once).
- Destination full or failing mid-write: the temp file is removed (existing `finally`), the
  backup falls back to the spool once; if that fails too it is today's error with today's retry
  (`RETRY_SECONDS`).

### 6.3 Integrity check and restore from any folder

- `POST /api/backups/check {"file", "place"}` → 202; result in the listing
  (`"checked": {"ok": bool, "at", "error"}` kept in memory per file key). Does `_checked`'s
  structural rules plus `testzip()`. Says what it is:
  `파일이 깨지지 않았는지만 확인합니다. 누가 내용을 바꿨는지는 알 수 없고, 백업은 암호화되지 않습니다.`
- `POST /api/backups/scan {"folder"}` → `location.check(folder, "scan")` → `{"place": "<16 hex>",
  "folder", "backups": [...]}`: the zips in that folder (not recursive, at most 500) whose names
  match `FILE_NAME` (extended with `export`). The server remembers `place → resolved folder`
  (at most 8, for this run). The browser sends `place` back; **no route joins a folder string
  from a request into a path except through `check`**, and a file is still only ever looked up
  in the listing of its place (`backup.find`).
- `POST /api/backups/restore {"file", "name", "place"?}`: reads from that place, writes the new
  project into the workspace exactly as today (`_checked`, `.restore-<hex>`, one rename). The
  free-space rule and all zip rules are unchanged.
- The no-project first screen's "백업에서 복원" gains the same folder field (wireframe §2.2,
  block 3).

---

## 7. Project bundle and moving to another PC

### 7.1 Export (`backup.create(project, "export", options, target)`)

A bundle is a backup zip, **format 1**, file name `<project>-<stamp>-export.zip`
(`FILE_NAME` gains `export`; never pruned; deletable like `manual`).

| Content | Default | Option text |
|---|---|---|
| `project.yaml`, `categories.yml`, `evals.yml`, `.gitignore`, `semantic/` | always | |
| `wiki/` (pages, images) | on | 위키 |
| `chats/` (without `trash/`) | on | 대화 (질문, 답, 조회 결과가 암호화 없이 들어갑니다) |
| `uploads/` | on | 올린 파일 (원본 그대로) |
| `artifacts/` | off | 리포트 파일 |
| `local/` | **never**, except `local/version.json` | this PC's schedule, backup setting, evaluation run history, wiki build cache |
| `warehouse.duckdb*`, `repos/`, `sites/` | **never** | remade by 동기화 on the new PC |
| vault, `settings.json`, `location.json` | **never** | §3.3 |

- Clone caches are not offered even as an option: `.git` is refused by the restore rules
  (`backup._bad`), a clone's config can carry a credential in its remote address, and a clone is
  one sync away. Website copies likewise (kept out so the format stays 1 and a 0.7 askdb can
  read the bundle by renaming `-export.zip` to `-manual.zip`; said in the README).
- Manifest additions (ignored by the old reader **[verified: `_checked` reads only `format` and
  `project`]**): `"kind": "export"`, `"os": "windows" | "macos" | "linux"`,
  `"left_out": ["local", "chats", …]`, `"sources": [{"name","type","path"?}]` — `path` only for
  folder sources, so the importer can show the mapping before anything is written.
- Target: `{"place"}` from a `scan`/`check` of purpose `export`, default the backup folder.
- UI (설정 › 이 프로젝트 › 백업과 복원, below `지금 백업`): `다른 PC로 내보내기…` → dialog with
  the checkboxes, the folder field, and
  `API 키와 AI 연결 설정은 들어가지 않습니다. 새 PC에서 다시 연결하세요.`
  `폴더 자료는 원본이 들어가지 않습니다. 새 PC에서 폴더를 다시 연결합니다.` Result:
  `내보냈습니다: {folder}\{file} ({size})` + `[폴더 경로 복사]`.

### 7.2 Import

Import is restore: `scan` the folder the zip was copied to (USB, share, Downloads), pick, name,
`새 프로젝트로 복원`. Then, if the manifest lists folder sources, the result callout reads
`가져왔습니다. 폴더 자료 {n}개를 이 PC의 폴더에 연결하세요.` `[자료 폴더 연결]` → §7.3; else
today's `복원했습니다. 동기화하면 질문할 수 있습니다.`

### 7.3 Re-pointing folder sources (`askdb/repoint.py`, new; routes in `web_data.py`)

`GET {base}/sources/paths` → `{"sources": [{"name", "path", "exists": bool}], "os": …}` (folder
sources only). `PUT {base}/sources/paths {"map": [{"name", "path"}]}` → every new path through
the existing `ctx.folder_target` (absolute, a directory, not blocked); all valid or nothing
written; under `hub.edit`, refused during a sync (`idle_for_edit`); `project.yaml` written once.

```
자료 폴더 다시 연결   (자료 화면의 "폴더가 없습니다" 옆, 설정 › 저장 위치, 가져온 뒤의 안내에서 엽니다)

앞부분 한꺼번에 바꾸기   [ C:\Users\kim\Documents ] → [ D:\work             ]  [적용]
                          (없는 폴더에만 적용합니다. \ 와 / 는 알아서 맞춥니다.)

자료        등록된 경로                           상태          새 경로
매출원장    C:\Users\kim\Documents\sales          폴더 없음     [ D:\work\sales          ] 있음
계약서      C:\Users\kim\Documents\contracts      폴더 없음     [                        ]
코드        D:\src\shop                           있음          (그대로)
                                                         [취소]  [저장]
저장한 뒤 동기화해야 새 폴더의 내용으로 바뀝니다.
```

`repoint.apply_prefix(old, new, path)`: compares after normalising separators and, when the
recorded path looks like Windows (`X:\` or `\\`), case-insensitively; the remainder's separators
are rewritten to the local ones. Pure function, tested with Windows→macOS, macOS→Windows and
UNC inputs. The prefix box fills the fields; nothing is saved before `저장`.

### 7.4 Guidance on the first screen (no project) and in the README

```
다른 PC에서 쓰던 askdb를 옮기려면
1. 이전 PC: 설정 › 백업과 복원 › 다른 PC로 내보내기 (프로젝트마다)
2. 만들어진 zip 파일을 이 PC로 복사
3. 아래에 그 폴더를 적고 [찾기] → 가져올 파일 선택
4. 설정 › AI 연결에서 다시 연결 (API 키는 옮겨지지 않습니다)
5. 폴더 자료가 있으면 [자료 폴더 연결], 그다음 [지금 동기화]
```

README "백업과 복원" and `exe/README.txt` get the same five steps, the storage-location
section, and the sentence that a whole-disk move on the *same* PC is `설정 › 저장 위치 › 옮기기`.

---

## 8. API (all in `askdb/web_data.py` unless noted; JSON; **a path is only ever in a request body**)

| Route | Body → reply | Refusals |
|---|---|---|
| `GET /api/status` (changed) | + `"data": {"origin","first_run","setup": null \| {"state","path","to"?}, "boot"}` | works in setup mode and while moving |
| `GET /api/data` | `{"workspace","origin","pinned","default","id","projects": n,"free","warnings":[…],"config_folder","recent":[…existing only],"previous": null\|{…},"backup":{"folder","custom","available","keep","spooled": n},"move": null\|state,"error"?}`; `?usage=1` adds `"bytes"` | never lists a file |
| `POST /api/data/check` | `{"path","purpose","create"?: false}` → Report (§1.4) | 400 `bad_purpose` |
| `POST /api/data/browse` | §5 | 400 for a path that fails the cheap rules |
| `PUT /api/data` | `{"path": str\|null, "accept": […]}` → `{"restart": true}` | 409 `pinned`, `busy` (+ `activity`), `needs_accept`; 400 + problems |
| `POST /api/data/move` | `{"path","accept","skip_derived": false}` → 202 | same as `PUT`, plus 409 `moving` |
| `GET /api/data/move` | `{"phase","files","files_done","bytes","bytes_done","current","error","report": {"copied","skipped":[{"rel","why"}],"warehouses":[…]}, "fast": bool}` | |
| `POST /api/data/move/cancel` | → 202 | 409 `too_late` in `switching`/`done` |
| `POST /api/data/recover` | `{"action": "resume"\|"rollback"\|"revive"\|"default"\|"retry"}` → `{"restart": true}` or 202 | only in setup mode; 409 `not_applicable` |
| `POST /api/data/previous/delete` | `{"confirm": "<folder name>", "derived": false}` → 202; state in `GET /api/data` (`previous.deleting`, `previous.left`) | 409 `busy`; 400 `bad_confirm` |
| `PUT /api/data/backup` | `{"folder": str\|null, "keep": 1..30, "accept"}` → the `backup` object | 400 + problems; 409 `needs_accept` |
| `POST /api/backups/scan` (`web_backup`) | `{"folder"}` → `{"place","folder","backups":[…]}` | 400 + problems |
| `POST /api/backups/check` (`web_backup`) | `{"file","place"?}` → 202 | 404 |
| `POST /api/backups/restore` (changed) | + optional `"place"` | 404 `no_place` |
| `GET /api/backups` (changed) | each backup + `"where": "folder"\|"local"`, `"checked"`; `+ "spool"` | |
| `POST {base}/export` (`web_backup`) | `{"place"?, "with": {"wiki","chats","uploads","reports"}}` → 202; state in `GET {base}/backup` | 409 as `make_backup` |
| `GET/PUT {base}/sources/paths` | §7.3 | 409 `busy` during sync |

Body sizes: the default 65 536 for all. No new content type, no new header, CSP unchanged.
`Guard`: two new early refusals (`no_workspace`, `moving`), both by path prefix list.

### CLI (`cli.py`; `askdb data …`)

```
askdb data show                       위치, 어떻게 정해졌는지, 기본 위치, 백업 폴더, 이전 위치, 끝나지 않은 이동
askdb data set <폴더> [--yes]          옮기지 않고 위치만 바꿉니다 (--default 로 기본 위치)
askdb data set --backup-folder <폴더>|--backup-default  [--keep N]
askdb data move <폴더> [--skip-derived] [--yes]     복사 → 대조 → 전환. 진행 상황을 한 줄씩 출력
askdb data recover [--resume|--rollback|--revive <폴더>]
askdb export <프로젝트> <폴더> [--no-chats] [--no-uploads] [--no-wiki] [--reports]
askdb import <zip 파일> --name <새 이름> [작업 공간]
```

- `set`, `move`, `recover` take `.askdb.lock` of the current workspace themselves; held →
  `askdb가 실행 중입니다. 끄고 다시 실행하세요.` (exit 1). Warnings are printed and need `--yes`
  (or a typed `y` on a terminal); problems exit 1.
- `show` prints paths with `backends.tilde`; `--json` for scripts.
- `askdb web <폴더>` keeps working and pins; `ASKDB_DATA_DIR` documented beside
  `ASKDB_CONFIG_DIR`.

---

## 9. Korean copy (collected; exact strings)

Section and buttons: `저장 위치` · `다른 위치로 옮기기…` · `다른 위치 사용…` · `기본 위치로` ·
`이 위치 사용` · `이 데이터 열기` · `폴더 찾기…` · `이 폴더 선택` · `확인` · `다시 확인` ·
`다른 위치 선택…` · `기본 위치로 시작` · `옮기기 시작` · `이어서 옮기기` · `취소하고 원래대로` ·
`이전 위치로 되돌리기` · `이전 사본 삭제…` · `백업 폴더` · `바꾸기…` · `기본으로` · `지금 옮기기` ·
`다른 폴더의 백업에서 복원` · `찾기` · `검사` · `다른 PC로 내보내기…` · `자료 폴더 다시 연결` ·
`자료 폴더 연결` · `적용` · `저장`.

Origin words: `기본 위치` · `설정에서 지정` · `명령줄에서 지정` · `환경 변수 ASKDB_DATA_DIR`.

Results: `새로 만듭니다` · `빈 폴더입니다` · `남은 공간 {n}` · `연결됨` · `연결할 수 없음` ·
`위치를 바꿨습니다. 화면을 다시 엽니다.` · `옮겼습니다` · `옮기지 못했습니다. 원래 위치 그대로입니다.` ·
`이전 사본을 지웠습니다.` · `남긴 파일 {n}개 (옮긴 뒤 새로 생긴 파일)` · `백업 폴더를 바꿨습니다.` ·
`검사했습니다: 이상 없음` · `검사했습니다: 파일이 깨졌습니다` · `이 폴더에 askdb 백업 파일이 없습니다.` ·
`내보냈습니다: {path} ({size})` · `자료 폴더를 바꿨습니다. 동기화하면 반영됩니다.`

Busy list heading: `먼저 끝내거나 중지해야 하는 작업이 있습니다.`
Rules for all copy: 합니다체, no vendor or model name, no emoji, a path is always shown whole
(wrapping, never ellipsised in the middle) with a `복사` button, sizes through the existing
byte formatter.

Front end: new `static/data.js` (card, dialogs, wizard, browser, setup screen), `static/data.css`;
`settings.js` mounts the card and the backup-folder block; `app.js` handles `setup`, `first_run`,
503 `moving`, and the `boot` reload; `sources.js` gets the `자료 폴더 다시 연결` entry. DOM through
`h()` only; no `innerHTML`, no inline style, no storage API, no path in a URL or in the hash.

---

## 10. Security

Trust: one local user, loopback only, the existing `Guard` (token cookie, `Origin`,
`Sec-Fetch-Site`, JSON-only bodies). New here: the browser can name a folder that askdb will
**write into** and **read zips from**. Every such name goes through `location.check`.

| # | Threat | Mitigation | Test |
|---|---|---|---|
| T1 | Path traversal / writing outside: a request names `..`, a relative path, a device name, a root | `check`: absolute only, `resolve()` first and the resolved path is what is used and saved; roots, home, system, config and program folders refused; only one missing level created; every later path is built by `joinpath` of names taken from a directory walk of the *source*, each checked with `backup._bad`-style rules on a Windows target, and `resolve().is_relative_to(target)` before the first write into a directory | `test_check_refuses_*`, `test_copy_never_leaves_target` |
| T2 | A symlink or junction in the chosen path redirects the data | The saved path is the resolved one; `link` warning shows it; at start the marker id must match (D4) | `test_check_link_in_path_is_resolved_and_reported`, `test_saved_path_with_other_marker_id_is_mismatch` |
| T3 | Symlink swap during the copy (a directory in the target replaced by a link to elsewhere; a source file replaced by a link to a secret) | Source: `O_NOFOLLOW` + `fstat` regular file + planned size/mtime; links never followed or copied. Target: created 0700 by askdb in a folder that was empty or absent; each directory `lstat`ed after `mkdir`; files `O_EXCL|O_NOFOLLOW`, never overwritten; the final set must equal the manifest. On Windows `O_NOFOLLOW` does not exist: `osdep.is_link` before open and `fstat`/`lstat` identity after (**unverified**) | `test_copy_into_folder_swapped_for_link_is_refused`, `test_plan_reports_links_and_does_not_follow_them` |
| T4 | TOCTOU between `check` and use | `check` is repeated inside the action, under the same no-`await` section that sets `moving`; the probe result is not cached; creation is `O_EXCL`/`mkdir` (fails if someone was faster); the marker is written first and its absence at any later step aborts | `test_check_is_repeated_at_start`, `test_copy_writes_part_files_then_renames` |
| T5 | Two live copies (a crash, a second server, an old shortcut) | Tombstone before the setting is switched; incoming marker until after; both refuse to be served or chosen; `.askdb.lock`; CLI refuses tombstoned workspaces; recovery table §4.5 | `test_crash_between_every_step_never_leaves_two_live`, `test_tombstoned_workspace_is_not_served`, `test_instance_lock_refuses_second_holder` |
| T6 | Deleting the wrong folder (`이전 사본 삭제`, rollback) | Deletion only of manifest entries, only in a folder carrying this move's id in its marker/tombstone, never the current workspace, never `rmtree` of a stored path, typed folder name, links unlinked not followed | `test_delete_previous_*`, `test_rollback_deletes_only_marked_incoming_folder` |
| T7 | Permissions widen: chats (0600) land world-readable; a new workspace on a shared disk | Modes copied; new workspace root 0700 on POSIX; `shared` and `no_modes` warnings must be accepted; askdb never loosens a mode. Windows: files inherit the target folder's ACL — outside the profile that usually includes other local users; askdb does **not** edit ACLs (Q4), it warns (`shared`) | `test_copy_preserves_bytes_mode_and_mtime`, `test_new_workspace_root_is_0700` |
| T8 | Tampering with `location.json` (another program of the same user redirects askdb to a prepared folder with a hostile `project.yaml`, or to a share that collects the chats) | Same exposure as `settings.json` today (same folder, 0700/0600): not a new boundary, and said so. Limits: `resolve` re-runs the cheap rules of `check` on a saved path at every start (system/config/program folders, roots → `unusable`); marker id must match → `mismatch` asks the user; the window title bar area and 설정 always show the full path and its origin; project files were already untrusted input (YAML `safe_load`) | `test_saved_path_failing_rules_is_unusable`, `test_saved_path_with_other_marker_id_is_mismatch` |
| T9 | The folder browser as a disk-enumeration oracle (through a session hijack or a future XSS) | Directory names only; hidden, system and blocked folders left out; 500-name cap; POST with JSON body under the existing Guard; nothing persisted; no file names ever. Cut-able without loss of function | `test_browse_lists_directories_only`, `test_browse_hides_blocked_and_dot_folders_and_caps` |
| T10 | Secrets leaving with the data | Vault, settings, `location.json` never copied (they are outside the workspace; `own` refuses a workspace that contains the config folder); bundles leave out `local/`; byte search for a planted key and its `vault.forms` | `test_moved_workspace_backup_and_bundle_hold_no_key` |
| T11 | Hostile zip in a scanned folder | Unchanged, already hardened restore path (`_checked`, bounded reads, no links, no encryption, `O_EXCL`, re-checked targets); `scan` reads only manifests, with the existing size caps, of at most 500 files | existing `test_backup.py` + `test_scan_lists_only_valid_backup_names` |
| T12 | Privacy of paths (user names in paths) | Paths never in URLs, query strings, the hash or logs; `recent` only in the 0600 file; `GET /api/data` returns `recent` only for existing folders | `test_data_js_has_no_path_in_urls`, `test_check_route_takes_path_only_in_body` |
| T13 | Denial by a hanging share | Probe 10 s, browse 5 s, usage 20 s caps, all in threads; `GET /api/status` never touches the backup destination | `test_probe_timeout_is_a_problem_not_a_hang` |
| T14 | A backup destination that silently stops receiving | Spool + banner + `spooled` count in `GET /api/data`; `verify` after every write | `test_unavailable_folder_spools_locally`, `test_backup_verified_after_write` |

Not defended, stated in the README: another program running as the same user (it can read the
workspace wherever it is); an administrator; a lost unencrypted disk (askdb encrypts nothing —
use the OS's disk encryption for a portable disk).

---

## 11. Tests (pytest, `tmp_path`, `ASKDB_CONFIG_DIR` set by the fixture; no test touches the real profile)

Counts are new tests; the base suite count is whatever the working branch has when the phase
starts (1419 on `wiki-v10` per its work order — not re-run by the designer).

**S1 — 55**

`tests/test_location.py` (37): `test_default_is_data_home_projects_when_frozen`,
`test_default_is_cwd_projects_from_source`, `test_cli_argument_wins_over_env_saved_default`,
`test_env_wins_over_saved`, `test_saved_wins_over_default`, `test_blank_env_is_ignored`,
`test_location_file_is_0600_in_0700_folder`, `test_damaged_location_file_means_default_and_is_left_alone`,
`test_unknown_keys_survive_a_rewrite`, `test_relative_saved_path_is_unusable`,
`test_saved_path_failing_rules_is_unusable`, `test_saving_settings_json_does_not_touch_location`,
`test_recent_keeps_five_newest_without_duplicates`, `test_check_refuses_relative_path`,
`test_check_refuses_drive_root_and_home`, `test_check_refuses_system_folders`,
`test_check_refuses_config_folder_and_program_folder`, `test_check_refuses_inside_a_project`,
`test_check_refuses_a_file`, `test_check_nonempty_foreign_folder_suggests_subfolder`,
`test_check_accepts_empty_and_missing_with_existing_parent`, `test_check_creates_nothing_without_create`,
`test_check_recognises_workspace_by_marker_and_by_projects`,
`test_check_refuses_tombstoned_and_incoming_folders`, `test_check_link_in_path_is_resolved_and_reported`,
`test_check_korean_and_space_path`, `test_check_windows_length_budget`,
`test_check_cloud_and_network_names_warn`, `test_check_free_space_shortfall`,
`test_probe_detects_case_insensitive_disk`, `test_probe_cleans_up_after_itself_also_on_failure`,
`test_probe_reports_unwritable_folder`, `test_probe_timeout_is_a_problem_not_a_hang`,
`test_marker_written_once_and_id_kept`, `test_saved_path_missing_is_missing_not_created`,
`test_saved_path_with_other_marker_id_is_mismatch`, `test_instance_lock_refuses_second_holder`.

`tests/test_web_data.py` (12): `test_status_reports_origin_and_boot`,
`test_get_data_never_lists_files`, `test_put_data_sets_and_asks_for_restart`,
`test_put_data_refused_when_pinned`, `test_put_data_refused_while_anything_runs`,
`test_put_data_needs_accepted_warnings`, `test_check_route_takes_path_only_in_body`,
`test_check_is_repeated_at_start`, `test_setup_mode_serves_only_data_routes`,
`test_setup_mode_retry_finds_returned_folder`, `test_first_run_only_without_projects_and_setting`,
`test_new_workspace_root_is_0700`.

`tests/test_data_cli.py` (4): `test_data_show_prints_origin`, `test_data_set_saves_and_refuses_bad`,
`test_data_set_refused_while_server_holds_lock`, `test_web_without_argument_uses_resolution`.

`tests/test_static.py` (+2, and the new file names): `test_data_js_has_no_path_in_urls`,
`test_first_run_copy_present`.

**S2 — 51**

`tests/test_move.py` (35): `test_plan_counts_files_bytes_and_longest_path`,
`test_plan_skips_tmp_building_lock_and_restore_leftovers`,
`test_plan_refuses_case_collisions_on_insensitive_target`,
`test_plan_reports_links_and_does_not_follow_them`, `test_copy_preserves_bytes_mode_and_mtime`,
`test_copy_writes_part_files_then_renames`, `test_copy_never_overwrites_existing_target_file`,
`test_copy_never_leaves_target`, `test_copy_into_folder_swapped_for_link_is_refused`,
`test_source_changed_during_copy_fails_the_move`, `test_verify_catches_flipped_byte`,
`test_verify_catches_missing_and_extra_file`, `test_switch_order_tombstone_then_setting_then_marker`,
`test_crash_before_verified_asks_and_keeps_source`, `test_crash_after_tombstone_rolls_forward`,
`test_crash_between_every_step_never_leaves_two_live` (parametrised over every step boundary),
`test_resume_skips_files_in_manifest`, `test_rollback_deletes_only_marked_incoming_folder`,
`test_cancel_before_switch_restores_everything`, `test_cancel_refused_after_switch`,
`test_locks_of_every_project_are_held`, `test_project_locked_by_another_process_refuses`,
`test_wal_file_travels_with_warehouse`, `test_warehouse_opens_read_only_after_move`,
`test_broken_warehouse_is_dropped_not_fatal`, `test_skip_derived_leaves_repos_sites_warehouse`,
`test_same_volume_rename_fast_path`, `test_fast_path_falls_back_to_copy`,
`test_free_space_checked_before_first_byte`, `test_delete_previous_removes_only_manifest_files`,
`test_delete_previous_needs_tombstone_with_same_id`, `test_delete_previous_keeps_files_added_later`,
`test_tombstoned_workspace_is_not_served`, `test_korean_nfd_names_arrive_equal_after_nfc`,
`test_readonly_pack_files_are_copied_and_deletable`.

`tests/test_web_data.py` (+12): `test_move_refused_while_work_runs` (parametrised: question,
sync, backup, restore, evaluation, wiki build, upload, connection test),
`test_move_stops_scheduler_first`, `test_guard_refuses_other_routes_while_moving`,
`test_status_and_data_routes_answer_while_moving`, `test_move_state_progress_shape`,
`test_move_ends_with_restart_on_new_workspace`, `test_failed_move_lifts_maintenance_and_restarts_scheduler`,
`test_move_refused_when_pinned`, `test_browse_lists_directories_only`,
`test_browse_hides_blocked_and_dot_folders_and_caps`, `test_browse_does_not_enter_links`,
`test_delete_previous_needs_typed_name`.

`tests/test_data_cli.py` (+3): `test_data_move_end_to_end`, `test_data_recover_rolls_back`,
`test_cli_refuses_project_of_moved_workspace`. `tests/test_static.py` (+1):
`test_move_screen_copy_present`.

**S3 — 19**

`tests/test_backup.py` (+18): `test_backups_go_to_configured_folder`,
`test_default_folder_follows_workspace`, `test_backup_folder_inside_a_project_refused`,
`test_keep_count_setting_prunes_auto_only`, `test_keep_count_bounds`,
`test_unavailable_folder_spools_locally`, `test_spooled_backups_move_when_folder_returns`,
`test_spool_copy_verified_before_local_delete`, `test_integrity_check_passes_and_catches_damage`,
`test_backup_verified_after_write`, `test_scan_lists_only_valid_backup_names`,
`test_scan_place_is_a_server_side_token`, `test_restore_from_scanned_place`,
`test_restore_unknown_place_404`, `test_listing_merges_folder_and_spool_with_where`,
`test_delete_manual_in_configured_folder`, `test_due_and_prune_look_at_both_places`,
`test_put_backup_settings_validates_and_saves`. `tests/test_static.py` (+1):
`test_backup_folder_copy_present`.

**S4 — 21**

`tests/test_bundle.py` (11): `test_export_writes_kind_export_never_pruned`,
`test_export_leaves_out_local_repos_sites_warehouse`, `test_export_options_drop_chats_uploads_wiki`,
`test_moved_workspace_backup_and_bundle_hold_no_key`,
`test_export_manifest_records_folder_sources_and_os`, `test_export_to_other_folder_via_place`,
`test_bundle_is_format_1_and_restores_with_the_old_rules`, `test_import_restores_as_new_project`,
`test_import_reports_folder_sources_to_connect`, `test_export_name_is_listed`,
`test_cli_export_and_import`.

`tests/test_repoint.py` (8): `test_paths_view_marks_missing`,
`test_repoint_goes_through_folder_target`, `test_prefix_windows_to_posix`,
`test_prefix_posix_to_windows_and_unc`, `test_prefix_only_fills_missing`,
`test_repoint_refused_during_sync`, `test_repoint_keeps_other_source_fields`,
`test_repoint_is_all_or_nothing`. `tests/test_static.py` (+2): `test_export_copy_present`,
`test_repoint_copy_present`.

**Total: 146 new tests** (55 + 51 + 19 + 21). Crash tests inject failure through one seam,
`move._step(name)`, called at every boundary of §4.3; the parametrised test raises there, runs
`recover()` in a "new process" (fresh module state), and asserts: exactly one of the two folders
is servable, or neither and recovery then makes exactly one.

Browser checks (manual, per phase, screenshots): first run at 1366×768 and 1024 wide; the card
with a 200-character Korean path; wizard steps with keyboard only; the moving screen in a second
tab; setup mode; forced colours; `compact` density.

---

## 12. UNVERIFIED — cannot be known before real machines

Every item ships behind the wording "확인되지 않았습니다" in README/`exe/README.txt` until someone
ticks it on a company PC.

| # | What | Why it matters | How it will be checked |
|---|---|---|---|
| U1 | Windows junctions and symlinks in a typed path and inside `repos/` (`st_reparse_tag`, no `O_NOFOLLOW`) | T2, T3 | Windows VM: junction to another drive as target; a repo with links |
| U2 | UNC paths (`\\server\share\…`): `resolve()`, `disk_usage`, `osdep.lock`, DuckDB locking, the 260 limit with `\\?\` | `network` warning vs `no_lock` problem | company share |
| U3 | OneDrive / other sync folders: placeholder files, files locked mid-copy, conflict copies of `warehouse.duckdb` | the `cloud` warning text is the whole defence | OneDrive-backed folder, 1 GB project, a week |
| U4 | Network drives dropping mid-move and mid-backup | rollback and spool paths | pull the cable |
| U5 | Antivirus / indexer holding files: `os.rename` of part files, the fast-path directory rename, `delete previous` | Windows `PermissionError` retries (`osdep.replace` waits 2 s) | company PC with its agent |
| U6 | Very large projects: 200 000 files of clones, 20 GB warehouses, exFAT USB at 20 MB/s; progress accuracy; time for double hashing | might need "skip derived" as the default | synthetic workspace |
| U7 | `uvicorn.Server.run` twice in one process on a duplicated socket (macOS, Windows, packaged exe); Ctrl+C after a restart | D8 | S1 spike |
| U8 | `os.fsync` cost on Windows for 20 000 small files | move duration | measure; fall back to fsync per directory batch |
| U9 | Drive-type detection (`GetDriveTypeW`, `/proc/mounts`, `/Volumes`) and `os.listdrives` in the packaged Python | warnings may be missing or wrong | each OS |
| U10 | exFAT/FAT32: mode bits, 4 GiB probe, names with trailing dots, NFD names on macOS-formatted disks | `no_modes`, `big_file`, `collision` | USB sticks of each format |
| U11 | A link inside `repos/` skipped by the move is restored by the next sync | report wording | repo with a symlink, sync after move |
| U12 | Windows ACL inheritance in `D:\…` on company images; whether other local accounts can read | `shared` warning wording; Q4 | `icacls` on a company PC |
| U13 | An outside OpenCode's `askdb mcp` reading during a move | assumed harmless | manual |
| U14 | Windows long-path policy (`LongPathsEnabled`) with the packaged exe | `too_long` is a refusal with no override | registry on/off |
| U15 | Moving between a case-sensitive and a case-insensitive volume on macOS | `collision` | APFS (case-sensitive) image |

---

## 13. Cut order (first cut first)

1. Folder browser (§5) — typed path + recent remain.
2. Same-volume rename fast path (§4.1) — always copy.
3. Spool for an unavailable backup destination (§6.2) — plain error + the existing hourly retry.
4. `이전 사본 삭제` in the app (§4.8) — the card shows the path and says to delete it in Explorer.
5. Resume of an interrupted copy (§4.3) — recovery offers only `취소하고 원래대로`.
6. Prefix mapping box (§7.3) — per-source fields only.
7. Integrity `검사` button (§6.3) — the automatic verify after writing stays.
8. `askdb export` / `askdb import` CLI.

Never cut: D3 (no silent fallback), the tombstone and incoming markers, SHA-256 verification,
the idle refusal, `location.check` as the only gate, "no key in anything that travels".

---

## 14. Open owner questions (the default holds until answered)

| # | Question | Default |
|---|---|---|
| Q1 | A second `askdb web` on the same workspace is refused from now on (D9). Acceptable? | Yes, refuse. |
| Q2 | Should the picker be shown to **existing** users once after the upgrade? | No. Only new installations; others find it in 설정. |
| Q3 | Move the clones, website copies and the analysis DB by default? | Yes (checkbox to skip). |
| Q4 | On Windows outside the profile: should askdb offer `나만 사용` (rewrite the folder's ACL through `icacls`)? | No: warn only. Company agents (backup, DLP) may lose access; needs a company PC to judge (U12). |
| Q5 | A workspace in a sync folder (OneDrive): warning with a checkbox, or refusal? | Warning + checkbox. Backup destination there is fine. |
| Q6 | Offer an export of the AI connection settings (address, model; never the key, never consent)? | No. Five fields to retype; avoids a second file format. |
| Q7 | Automatic backups kept: default and range? | 5, selectable 1–30. Manual and exported ones stay until deleted. |
| Q8 | Encrypt backups/bundles with a password? | Not in this work (stdlib has no authenticated cipher for zip; a home-made one is worse than saying "not encrypted"). README recommends an encrypted disk. |
| Q9 | Portable mode (everything, including settings and key, on one USB stick)? | No (§3.3). `ASKDB_CONFIG_DIR` + `ASKDB_DATA_DIR` let an expert build it knowingly. |
| Q10 | When the saved location is missing at a double-click start: wait on the setup screen, or offer the default first? | Setup screen with three equal buttons; nothing is created until one is pressed. |
| Q11 | Environment variable name `ASKDB_DATA_DIR`? | Yes (pairs with `ASKDB_CONFIG_DIR`). |
