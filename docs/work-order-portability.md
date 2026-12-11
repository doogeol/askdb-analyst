# Work order: Windows, macOS and Linux (supervisor, 2026-12-11)

Owner decision: askdb runs on company PCs with **Windows, macOS and Linux**. I audited the whole
code at `ad4aa94` plus the uncommitted Stage A work (`askdb/osdep.py`, `backends.py`,
`cli_opencode.py`, tests) and the designs/work orders for website sources and file formats.
Source was not edited. Implement in the order below. Where this conflicts with another work
order, this one wins on portability; anything in neither is out of scope.

**Rule (already set by Stage A, keep it):** `askdb/osdep.py` is the only module that asks
`os.name`/`sys.platform` or imports `fcntl`/`msvcrt`. Every branch reads `osdep.WINDOWS` at call
time so tests can simulate Windows by patching it (`tests/test_osdep.py::windows` fixture).
Python floor stays 3.11 (`pyproject.toml`), so nothing may need 3.12-only APIs without a fallback.

Order relative to other work:

1. **P0** (hostile-XML fix) right now: it touches only `ingest.py` and fixes a hang that exists
   today on every OS.
2. Stage A of `docs/work-order-ui.md` finishes (it is mostly portable already, section A-W).
3. **P1–P12** of this order, then the website work order, the file-formats work, Stage B. The
   notes in section 14 apply to those later orders.

Budget: about 350 source lines, 350 test lines. Each item leaves the tests green on all three
CI systems.

---

## P0. `office_text`: linear tokenizer (security / availability bug, all OSes)

Finding (`docs/design-files.md` §3.1, measured there): `re.sub(r"<[^>]+>", "", xml)` is
quadratic on `"<" * n`, and `<a:t(?:\s[^>]*)?>([^<]*)</a:t>` is quadratic on repeated
`"<a:t "`. 200 KB took 22.7 s and the limit is 50 MB, so one crafted `.pptx`/`.docx` in a
source folder or repository hangs a sync.

Implement in `askdb/ingest.py` (the file-formats work later **moves** `tags` into
`extract.py` unchanged; it must not write a second tokenizer):

```python
TAG = re.compile(r"(/?)(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)")

def tags(xml: str):
    """(closing, local_name, self_closing, text_after) per tag. Linear: one split, one anchored match per piece."""
    for piece in xml.split("<")[1:]:
        tag, found, text = piece.partition(">")
        if not found:
            return                      # unterminated tag: stop
        m = TAG.match(tag)
        if m:                           # comments, <?xml …?>, <!…> are skipped
            yield m[1] == "/", m[2], tag.endswith("/"), text

def office_lines(xml: str) -> list[str]:
    """Text of w:t / a:t runs; </…:p> ends a line; tab -> \t, br/cr -> \n; entities unescaped."""
    lines, line, inside = [], [], False
    for closing, name, empty, text in tags(xml):
        if name == "t":
            inside = not closing and not empty
        elif not closing and name == "tab":
            line.append("\t")
        elif not closing and name in ("br", "cr"):
            line.append("\n")
        elif closing and name == "p":
            lines.append(html.unescape("".join(line)))
            line = []
        if inside:
            line.append(text)
    if line:
        lines.append(html.unescape("".join(line)))
    return lines
```

`office_text`: docx text = `"\n".join(office_lines(xml))`; pptx per slide =
`"\n".join(["## 슬라이드 N", *(l for l in office_lines(xml) if l)])`. Everything else in
`office_text` (members, `MAX_OFFICE`, `[:MAX_TEXT]`) unchanged. Behaviour change, intended:
text outside `w:t` (field codes `w:instrText`, deleted text `w:delText`) is no longer indexed.

Tests (`tests/test_askdb.py`): `test_docx_and_pptx_text` passes unchanged; new
`test_office_xml_is_linear`: `office_lines` on each of `"<" * 2_000_000`,
`"<a:t " * 400_000`, `"<w:t>" * 400_000`, `"<" + "a" * 2_000_000`,
`"<w:t>" + "&amp;" * 400_000` returns within 2 s each (`time.perf_counter`), and a
`w:tab`/`w:br`/`w:delText` case gives `"a\tb\nc"` without the deleted text.

---

## P1. Sync lock (`model.py` imports `fcntl`: askdb cannot even import `model` on Windows)

`osdep.lock(file)`: takes an open file object (opened `"a+"`), exclusive and non-blocking;
raises `BlockingIOError` when held elsewhere. POSIX: `fcntl.flock(file, LOCK_EX | LOCK_NB)`.
Windows: `file.seek(0)`, `msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)`; map
`OSError` with `errno in (EACCES, EDEADLOCK)` to `BlockingIOError`. Both are released when the
file is closed (Windows: unlock explicitly with `LK_UNLCK` before close, in a `finally`).
Imports of `fcntl`/`msvcrt` inside the branch.

`model.sync`: `open(..., "a+")`, `osdep.lock(lock)`; drop `import fcntl`.

Tests: replace the direct `fcntl` use at `tests/test_askdb.py:548` (and the module-level
`import fcntl`, which breaks collection on Windows) with `osdep.lock` on a second handle; add a
test that two handles in one process contend (true for `flock` and for `msvcrt.locking`).
Simulated Windows branch: patch `WINDOWS=True` and inject a fake `msvcrt` module into
`sys.modules` recording `locking` calls and raising `OSError(EACCES)` on the second; assert
`BlockingIOError`.

## P2. Replacing files that others hold open (warehouse swap, settings, overrides)

On Windows `os.replace` fails with `PermissionError` (WinError 5/32) while any process holds the
destination open: a `/sql` query, an `askdb mcp` attached to the user's own AI tool, an
antivirus or indexer. POSIX never needs a retry.

- `osdep.replace(src, dst, wait: float = 2.0)`: POSIX `os.replace`. Windows: retry on
  `PermissionError` with sleeps 0.05, 0.1, 0.2, then 0.5 s until `wait` seconds have passed,
  then re-raise.
- `osdep.rmtree(path)`: `shutil.rmtree` with an `onexc`/`onerror` handler that clears the
  read-only bit (`os.chmod(p, stat.S_IWRITE)`, git pack files are read-only on Windows) and
  retries; on Windows the whole call is retried for up to 2 s on `PermissionError`. Never raises
  for a missing path. Use 3.11-compatible `onerror` (3.12's `onexc` only when available).
- `model.build_warehouse`: `osdep.replace(building, project.warehouse, wait=db.TIMEOUT_SECONDS + 5)`
  (a running query ends within its 30 s timeout). On final failure: `building.unlink(missing_ok=True)`
  and `SystemExit("웨어하우스를 다른 프로그램이 쓰고 있어 바꾸지 못했습니다. askdb mcp 로 연결한 AI 도구나 다른 askdb 창을 닫고 다시 동기화하세요. 이전 데이터는 그대로입니다.")`.
- `db.run_query`: if `duckdb.connect` raises `duckdb.IOException` (swap in progress on Windows),
  sleep 0.2 s and try once more before the existing error path.
- `review.commit`, `backends.save_settings`: `osdep.replace(...)` (default wait).
- `backends.py`: the three `shutil.rmtree(..., ignore_errors=True)` become `osdep.rmtree(...)`;
  the leftover check of the fake-CLI tests then also holds on Windows.
- `ingest.load_sources`: `tempfile.TemporaryDirectory(ignore_cleanup_errors=True)` (on Windows a
  cleanup error would otherwise fail a finished sync).

Tests: simulated Windows with `os.replace` patched to raise `PermissionError` twice then
succeed → succeeds; always raising → raises after `wait` (use `wait=0.3`); sync swap failure →
the Korean `SystemExit`, no `.building` left, old warehouse intact. `osdep.rmtree` removes a tree
containing a read-only file (real, works on POSIX too).

## P3. Console and child-process text encoding

Korean Windows uses cp949 for redirected/piped streams and for `text=True` subprocess output;
the GitHub Windows runner uses cp1252 (stricter: no Hangul at all), which is good for testing.

- `osdep.utf8_output()` (exists, called by `cli.main`): keep. Add `askdb doctor --output FILE`:
  writes the report as UTF-8 (`newline="\n"`) and prints only `"진단 결과를 저장했습니다: <path>"`.
  Reason: PowerShell 5's `>` re-decodes a child's output with the console code page, so
  `askdb doctor > a.txt` is mojibake there whatever askdb does. README tells Windows users
  to use `--output`.
- `sources.git`: `encoding="utf-8", errors="replace"` instead of `text=True` (commit subjects and
  authors are UTF-8; cp949 decoding garbles them).
- Rule for all code: every `subprocess` call that reads output decodes UTF-8 with
  `errors="replace"` (Stage A already does for OpenCode).
- The web's sync child keeps `PYTHONIOENCODING=utf-8`. The MCP server already rewraps stdio as
  UTF-8 (`mcp/server/stdio.py`), nothing to do.

Tests (run everywhere, no Windows needed): run `[sys.executable, "-m", "askdb", "settings"]`
with `PYTHONIOENCODING=cp949` and `PYTHONIOENCODING=cp1252` env, patched so the output contains
a character outside cp949 (e.g. a project root path containing `"—✓"` via `ASKDB_CONFIG_DIR`):
exit 0, no `UnicodeEncodeError` in stderr. `doctor --no-model --output f` writes a UTF-8 file.
`sources.git(["log", …])` on a repo whose commit subject is `"첫 커밋 ✓"` returns it intact
(existing repo fixture at `tests/test_askdb.py:520`).

## P4. Line endings of files askdb writes

`Path.write_text` without `newline=` writes CRLF on Windows. `project.yaml`, `overrides.yml`,
`semantic/*` and `evals.yml` are meant for Git and shared across OSes.

- Every `write_text`/`open(..., "w")` of text in `askdb/` passes `newline="\n"` (config.py
  `save`/`init` template and `.gitignore`, model.py `generated.yml`, chart.py report, evals.py
  artifact, backends.py settings and layer files, the trace file). `review.py` keeps
  `newline=""` (it preserves the file's own endings; CRLF is already tested).
- New repo file `.gitattributes`: `* text=auto eol=lf` and `*.xlsx *.parquet *.duckdb *.db *.sqlite *.png binary`.
  Without it the Windows runner (and the owner's Windows checkout, `core.autocrlf=true`)
  turns `examples/` into CRLF.

Test: a source test that every `write_text(` / `open(` with a write mode in `askdb/*.py` has a
`newline=` argument (regex over the file text, allow-list `review.py`), and a real test that
`Project.save` output has no `b"\r"`.

## P5. Folder walking: symlinks, junctions, cloud placeholders, case

`os.walk(followlinks=False)` does **not** stop at Windows junctions (it only checks
`is_symlink()`; verified in the 3.12 `os.py`, lines 408–414, and 3.11 is the same), so a junction inside a source folder pointing at `C:\Users\<me>\AppData` would be
ingested, and a junction to a parent loops until the path is too long. OneDrive placeholders
are reparse points too and must **not** be skipped as links (company documents often live in
OneDrive).

- `osdep.is_link(path_or_direntry)`: POSIX `os.path.islink`. Windows: `os.lstat(p).st_reparse_tag`
  in `{0xA000000C (symlink), 0xA0000003 (mount point/junction)}`; any `OSError` → `True`
  (unknown is treated as a link, i.e. skipped).
- `osdep.online_only(path)`: Windows only: `st_file_attributes & 0x00400000`
  (`FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`) or `& 0x00040000` (`RECALL_ON_OPEN`); POSIX `False`.
- `ingest.walk`: prune `dirs` where `osdep.is_link(Path(folder) / d)`; for files replace
  `path.is_symlink()` with `osdep.is_link(path)`; `osdep.online_only(path)` → yield reason
  `"온라인 전용 파일(OneDrive 등): '항상 이 장치에 유지'로 바꾸면 가져옵니다"` (no download
  storm through a sync). `os.walk(..., onerror=…)` collects unreadable folders and the loader
  records `{"path": <rel>/, "reason": "폴더를 읽을 수 없음: <strerror>"}` (today they vanish
  silently).
- Case: `SKIP_DIRS` compared with `d.lower()` (set stored lower-case; add `"$recycle.bin"`,
  `"system volume information"`); `.git` prefix check on `d.lower()`. `matches()` and the
  include/exclude filters use `fnmatch.fnmatchcase(x.lower(), p.lower())` on every OS (today
  Windows' `fnmatch` is case-insensitive and POSIX is not; one behaviour everywhere, stated in
  the README). `SECRET_FILES` already lower-cases the name.
- `SECRET_FILES` additions (all OSes): `_netrc`, `.git-credentials`, `*.ppk`, `*.kdbx`,
  `*.ovpn`, `*.jks`, `*.keystore`, `*.p8`, `.pgpass`, `pgpass.conf`.

Tests: real on POSIX: a symlinked directory and a symlink loop are not walked (existing
symlink test stays). Simulated Windows: patch `os.lstat` in `osdep` to return objects with
`st_reparse_tag`/`st_file_attributes` → junction pruned, OneDrive placeholder kept as a file but
skipped with the online-only reason, plain reparse-free file kept. Case: `Node_Modules/` and
`.GIT/` are skipped; `--exclude 'Backups/*'` excludes `backups/x.csv`.

## P6. Path checks in the web (`web.folder_target`, project ids)

- `osdep.blocked_roots() -> list[Path]` (existing ones only), replacing `web.BLOCKED`:
  - all OSes: `~/.ssh ~/.aws ~/.gnupg ~/.config ~/.azure ~/.kube ~/.docker`
  - POSIX: `~/Library /etc /System /Library /private/etc` (as today)
  - Windows: `~/AppData`, and the values of `APPDATA LOCALAPPDATA PROGRAMDATA SystemRoot ProgramFiles ProgramFiles(x86)` when set.
- Root check: `path == Path(path.anchor)` instead of `path == Path("/")` (covers `C:\` and
  `\\server\share\`).
- `osdep.same(a, b)`: if both `os.stat` have non-zero `st_ino` and `st_dev` →
  `os.path.samestat`; else `os.path.normcase(os.path.realpath(a)) == …(b)`. Use it for every
  `samefile` in `folder_target` (some network shares and FAT drives report `st_ino == 0`, and
  `samefile` would then call every folder "the home folder").
- Project ids (bug today on macOS too, case-insensitive APFS): `/api/projects/SHOP` opens a
  second `Hub` for `shop`, so a sync and a question can run on the same project at once.
  `open_project` accepts a name only if it equals an entry of `os.listdir(workspace)` after
  `unicodedata.normalize("NFC", …)` on both sides (macOS may list Hangul in NFD). Same NFC rule in
  `is_project`. `create_project` refuses (`bad_name`, `"Windows에서 쓸 수 없는 이름입니다."`)
  `CON PRN AUX NUL COM1–COM9 LPT1–LPT9` case-insensitively, on every OS (a project folder must
  move between machines).
- `sources.add`: a target matching `^[A-Za-z]:[\\/]` or `^\\\\` is a local path (today a
  mistyped `C:\data` falls through to the GitHub parser with a confusing message).

Tests: simulated Windows `blocked_roots()` with fake env values (pure path list); `anchor` rule
with `PureWindowsPath("C:\\")`; `same()` with a patched `os.stat` returning `st_ino=0`;
`/api/projects/SHOP` → 404 while `shop` exists (real on macOS; on Linux the test asserts 404
because the folder does not exist, same expectation); `CON` → 400; `sources.add(p, "C:\\nope")`
says "폴더가 없습니다" when simulated Windows.

## P7. SQLite URIs (`ingest.Loader.sqlite`)

`path.as_uri()` gives `file://server/share/x.db` for a UNC path, which SQLite refuses (URI
authority must be empty). Network shares are common on company PCs.

`osdep.sqlite_uri(path) -> str`: `p = path.as_posix()`; Windows with a drive:
`"file:///" + path.drive + quote(p[len(path.drive):], safe="/")`; UNC (`p.startswith("//")`) and
POSIX: `"file://" + quote(p, safe="/")` (UNC → `file:////server/share/…`). Append
`"?mode=ro&immutable=1"`. `immutable=1` (new): SQLite then creates no `-wal`/`-shm`/journal
next to the user's file (source folders are read-only by promise and may be read-only shares
where `mode=ro` on a WAL database fails). Trade-off: a database being written during the sync
may read inconsistently; errors are already caught per file.

Tests: real on every OS: databases named `a b#c?d%e 한글.db` open and load. Pure (simulated
Windows, `PureWindowsPath` input): `C:\자료\a b.db` → `file:///C:/%EC%9E%90…/a%20b.db?mode=ro&immutable=1`;
`\\srv\share\x.db` → `file:////srv/share/x.db?…`.

## P8. git (`sources.py`)

- `SAFE_GIT`: `core.hooksPath=` + `os.devnull` (`nul` on Windows; `/dev/null` is not a path
  there), add `-c core.longpaths=true` (Windows clone of deep repos), `-c core.autocrlf=false`
  (the clone keeps the committed bytes; otherwise Windows converts text and doc hashes differ by
  OS).
- The executable: `osdep.which("git")` once (absolute PATH folders only, as for OpenCode), so a
  `git.exe` in the current folder is never run. Not found or `FileNotFoundError`:
  `RuntimeError("git을 찾지 못했습니다. Windows는 Git for Windows를 설치하세요.")`. Today
  `FileNotFoundError` escapes, and `commits()` (outside the per-source `try`) would abort the whole
  sync for a plain folder that happens to contain `.git`.
- env adds `GCM_INTERACTIVE=never` (Git Credential Manager on Windows would otherwise open a
  sign-in window from a background sync; stored credentials keep working).

Tests: the argument list contains `os.devnull`; git missing (patched `which` → `None`) → the
Korean `RuntimeError`, and a sync of a folder with a `.git` dir still succeeds with a skipped row
(today: crash).

## P9. Long paths (Windows 260-character limit)

No `\\?\` prefixing (too invasive). Instead:

- Per-file errors are already caught in `load_sources`; add `osdep.describe(exc, path)`: on
  Windows with `len(str(path)) >= 260`, reason `"경로가 너무 깁니다 (Windows 260자 제한). README의 '긴 경로' 설정을 참고하세요."`,
  otherwise today's text.
- Clones use `core.longpaths=true` (P8). Run directories live under `%TEMP%` (short).
- README: how to enable `LongPathsEnabled` (needs administrator; may be blocked by company
  policy) and the alternative of keeping sources in a short folder such as `C:\data`.

Test: simulated Windows `describe(FileNotFoundError(), Path("C:/" + "a/" * 140))` gives the long-path sentence.

## P10. Web server on Windows (`web.py`)

- **JavaScript MIME type**: Starlette's `StaticFiles` uses `mimetypes`, which on Windows reads
  the registry; machines where `.js` is registered as `text/plain` serve `app.js` as text, and
  with our `X-Content-Type-Options: nosniff` the browser refuses it: blank page. In `create_app`:
  `mimetypes.add_type("text/javascript", ".js")`, `mimetypes.add_type("text/css", ".css")`.
- `run_sync`: replace `start_new_session=True` with `**osdep.group_options()` and the
  `os.killpg(proc.pid, signal.SIGKILL)` in `finally` with
  `osdep.kill_tree(proc.pid, proc.returncode is None)`; drop `import signal`. (Stage A already
  routes `terminate` through `osdep`; this is the remaining POSIX-only line.)
- `listen()`: on Windows set `socket.SO_EXCLUSIVEADDRUSE` before `bind` (otherwise another local
  program may bind the same port with `SO_REUSEADDR` and receive requests carrying the session
  cookie).
- Event loop: uvicorn 0.56 picks `ProactorEventLoop` on Windows when `reload` and `workers` are
  off (`uvicorn/loops/asyncio.py`, `Config.use_subprocess`), which supports subprocesses. Keep
  `serve()` as it is; add a code comment so nobody adds `reload=True`.

Tests: `mimetypes` patched to map `.js` → `text/plain` before `create_app` → `GET /static/app.js`
has `content-type` starting with `text/javascript`. `run_sync` cancel test (exists) runs on all
three CI systems. `listen` with `WINDOWS=True` simulated and a fake socket records
`SO_EXCLUSIVEADDRUSE` (skip if the constant is absent: patch it in).

## P11. Stage A on Windows (what must be true; most is already in `osdep`)

| Item | Windows behaviour | Status |
|---|---|---|
| Finding OpenCode | `osdep.which`: absolute PATH folders only, `.exe .com .cmd .bat`; `ASKDB_OPENCODE_BIN` must be one of those | done |
| npm's `opencode.cmd` | Free text never goes to cmd.exe: the prompt goes on **stdin** (`is_batch`). If OpenCode's `run` does not read stdin (unverified), the proof fails at P3; doctor must then add the hint `"opencode.cmd 대신 opencode.exe 의 경로를 ASKDB_OPENCODE_BIN 에 지정하세요 (where opencode 로 위치 확인)."` whenever the executable is a `.cmd`/`.bat` | **add the hint** |
| Model argument through `.cmd` | Safe: model ids match `^[A-Za-z0-9._:/@-]{1,200}$`, no cmd.exe metacharacters | done (keep the regex) |
| Command line length | 32,767 characters; `winerror 206` → "대화가 길어 …" | done |
| Process tree | `CREATE_NEW_PROCESS_GROUP`, `taskkill /T /F /PID` by full path; venv `python.exe` launcher children included by `/T` | done |
| Settings | `%APPDATA%\askdb\settings.json`; no chmod (profile ACL); save through `osdep.replace` | **P2** |
| Run directory cleanup | `osdep.rmtree` with retries; leftover check holds | **P2** |
| Doctor output | `--output FILE` | **P3** |
| Redaction | Windows home in every spelling | done |
| Paste-able MCP commands | `osdep.quote` | done |
| Ctrl+C in `askdb ask/chat` | child is in its own group, so it is killed by the runner's `finally` after `KeyboardInterrupt` cancels `asyncio.run`; test with the fake `hang` | **test on Windows CI** |

Fake CLI on Windows: `tests/conftest.py` already writes `opencode.cmd` (`chcp 65001`, `%*`)
and checks liveness with `tasklist`. Keep.

## P12. README: installation per OS

Replace "2. 설치와 샘플 실행" with three short blocks (commands only, Korean text as today):

- **macOS**: Python 3.11+ (python.org installer or `brew install python@3.12`), Git
  (`xcode-select --install`); `python3 -m venv .venv && .venv/bin/pip install -e .`; run
  `.venv/bin/askdb …`.
- **Linux**: `sudo apt install python3 python3-venv git` (or the distribution's equivalent);
  same commands as macOS.
- **Windows** (PowerShell): Python 3.11+ from python.org with "Add python.exe to PATH", Git for
  Windows; `py -3.12 -m venv .venv`, `.venv\Scripts\pip install -e .`, run
  `.venv\Scripts\askdb …` (no `Activate.ps1`, so the execution policy does not matter); paths as
  `C:\Users\이름\Documents\매출`; `askdb doctor --output doctor.txt`; `where opencode` and
  `$env:ASKDB_OPENCODE_BIN`; the long-path note (P9); include/exclude patterns are
  case-insensitive on every OS.
- Company mirror note: `pip install --index-url <사내 미러> -e .` if PyPI is blocked.

Every other command block in the README gets the Windows form once (or a sentence "Windows에서는
`.venv/bin/` 대신 `.venv\Scripts\`").

---

## 13. CI (`.github/workflows/test.yml`, already approved and on `main`)

Do not add another workflow. Changes it needs:

1. Matrix `python: ["3.11", "3.12"]` (the declared floor is 3.11 and company PCs may have it;
   e.g. `shutil.rmtree(onexc=)` is 3.12-only, P2). Six jobs.
2. Nothing for line endings in the workflow: the `.gitattributes` of P4 makes the Windows
   checkout LF. Until P4 lands, Windows test failures in `examples/`-based tests are expected.
3. Optional speed-up: `cache: pip` on `actions/setup-python`.
4. Keep "no PYTHONUTF8". Note the Windows runner's ANSI code page is 1252, not 949; P3's tests
   force cp949 through `PYTHONIOENCODING` so the Korean case is covered on every runner.

Tests that are POSIX-only by nature are marked `@pytest.mark.skipif(osdep.WINDOWS, reason=…)`
with a reason, never silently: mode bits (`0o600`/`0o700` asserts in `test_backends.py`), the
`#!/bin/sh` fake executables in `test_backends.py:120`. Symlink tests: try `symlink_to` and
`pytest.skip` on `OSError` (Windows without Developer Mode; GitHub's runner allows it). Tests
that use `"/tmp"` as a real folder (`tests/test_web.py:319`) switch to `tmp_path`.

First Windows CI run: expect failures; fix only through `osdep` or the items above, and report
any failure that does not fit an item.

## 14. Notes for the other work orders (apply when they are implemented)

- **Website sources** (`work-order-site.md` §5): the `<dir>.new`/`.old` swaps use
  `osdep.replace` for directories (Windows refuses to rename a folder while a file inside is
  open) and `osdep.rmtree`. Page file names from `Namer` must be unique **case-insensitively**
  (`/Guide` and `/guide` collide on Windows and macOS), must not be a reserved name (`con.md`,
  `aux.t1.csv`: prefix `_`), must not end in a dot or space, and the stem is capped at 100
  characters (long-path budget).
- **File formats** (`design-files.md`): `time_limit` must not use `SIGALRM`/`setitimer` (absent on
  Windows, and only the main thread may use them). Use a cooperative deadline checked between
  pages/sections/streams, the same on every OS. `tags()` comes from P0.
- **Stage B**: nothing OS-specific beyond P10's MIME fix; the folder-path help text in §10.3 of
  the UI design already covers Windows; strip surrounding quotes client-side (Windows "경로로
  복사" adds them).

## 15. What must be confirmed on a company Windows PC

1. `askdb doctor --output doctor.txt` result (covers the OpenCode items of `work-order-ui.md` §7
   and whether `opencode` resolves to `.exe` or `.cmd`).
2. Whether `LongPathsEnabled` is on, and whether the user may install Python/Git or must use
   company-packaged versions (and which Python version).
3. Whether sources live on OneDrive/SharePoint sync folders or UNC shares (P5, P7 behaviour).
4. Whether antivirus/DLP blocks running `python.exe` children from `%TEMP%` or flags the proof
   prompt (OpenCode reading/writing files is denied by design, but the attempt is logged by some
   EDR tools).
5. Browser for the GUI (Edge version).

## Definition of done

- CI green on ubuntu, windows, macos × 3.11, 3.12.
- No `fcntl`, `msvcrt`, `os.killpg`, `signal.SIGKILL`, `start_new_session`, `os.name`, or
  `sys.platform` outside `osdep.py` (a source test asserts it; `site.py`'s macOS keychain step
  calls `osdep` for the platform check).
- Report back: items done, CI links/results, anything that needed a decision not covered here.
