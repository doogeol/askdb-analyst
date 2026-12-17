# Design: 대화 세션 유지 (keep one AI CLI session per big unit)

Branch `keep-session`, on askdb 0.8.9 (`a7c4454`). Owner: "대화창 하나, 새 노트 하나 같은 큰 단위에서는 세션을 유지".

## 1. What changes, in one paragraph

Today every model call is a new program run that forgets (`claude -p … --no-session-persistence`, `codex exec
--ephemeral`, a private `opencode serve` per question) and askdb sends the rules, the whole history and every
note again. With the setting on, a **unit** (one chat; one wiki note's AI work; the main thread of one 깊이
조사) keeps ONE CLI session. Its first turn is today's prompt, sent under a session id; later turns resume
that session and send only what is new. Every per-run guard stays exactly where it is. Anything doubtful
falls back to today's one-shot path, in the same question, without losing it.

## 2. Verified facts and what they force

| CLI | Start | Resume | Where the transcript goes | Verified |
|---|---|---|---|---|
| Claude Code 2.1.345 | `-p --session-id <uuid4 we make>` (no `--no-session-persistence`) | `-p --resume <id>` | `~/.claude/projects/<escaped cwd>/<id>.jsonl` (person's home) | flags by `--help`; no model run |
| Codex 0.174 | `exec` without `--ephemeral`; id = `thread_id` of `thread.started` | `exec resume <id> -` | `$CODEX_HOME/sessions/**/rollout-*-<id>.jsonl` (person's home) | flags by `--help`; no model run |
| OpenCode | `run --server <url>` on a kept `serve` | `run --server <url> --session <id>` (else `--continue`) | OpenCode's own data folder (as today) | **미검증** (not installed here) |

- **No config-folder isolation.** `CLAUDE_CONFIG_DIR` / `CODEX_HOME` also hold the sign-in (keychain entry,
  `auth.json`); pointing them elsewhere signs the person out, and copying a credential is out of the question.
  So transcripts of the two apps live in the person's home. The setting text says so, askdb remembers each
  file it caused and deletes exactly those.
- **Claude finds a session by cwd**, so a kept unit needs a stable run folder (today: a temp folder per
  question). It must stay outside any git repository (Claude Code reads git state of its cwd), so not under
  the project root.
- **askdb passes no `--system-prompt`**: the rules are the head of the first user message. The
  `--system-prompt-snapshot` trap does not apply, but the rules text is in the fingerprint (§5) anyway.
- **`codex exec resume` has no `--sandbox` and no `--cd`** (§6.2).

## 3. Files

New (all logic lives here; `backends.py` gets hooks only, because branch `limits-x2` edits its budgets):

- `askdb/keepsession.py` — pure, imports no `backends`: setting check, unit context variable, fingerprint,
  history chain, registry, deletion/expiry/cap, block de-duplication, the words for the 근거 line.
- `askdb/keepsession_run.py` — imports `backends`: `KeptAppSession(OneShotSession)`,
  `KeptCliSession(CliSession)`, `ServerPool`, `open_session(...)` (the factory), `session_for(unit_id, role)`
  (the seam for sub-agents, §6.5), `shutdown()`.

Changed (small hooks): `backends.py` (§9), `cli_claude.py`, `cli_codex.py`, `cli_opencode.py` (§6),
`timing.py` (§8), `web.py`, `wiki_ai.py`/`web_wiki_ai.py`, `research.py` (§7), `chats.py` (delete hook),
`backup.py` + `config.py` (belt and braces, §4), `static/settings.js`, tests and the three fakes.

## 4. Storage and the registry

Area: `account.folder()/sessions/<sha256(resolved project.root)[:16]>/` (0700). Outside the project tree, so
backup, export, share and git never walk it (`backup.TOP_DIRS`/`EXPORT_*` are allow-lists; a test proves it).
Rejected: `<project>/sessions/` (inside a git repo; one slip in an allow-list would ship transcripts).

```
sessions/<proj>/registry.json            0600, written by temp file + os.replace under a threading.RLock
sessions/<proj>/<unit>/run/              0700: mcp.json, models.json, opencode.json, trace.jsonl, work/, pictures/
```
`<unit>` = `sha256(kind + "\0" + unit_id)[:20]`. Registry: `{"version": 1, "units": {<unit>: Entry}}`

```python
Entry = {"kind": "chat"|"wiki"|"research", "unit_id": str, "cli": "claude_code"|"codex"|"opencode"|"direct",
         "session": str,            # our uuid4 (Claude), thread_id (Codex), OpenCode id or "" (--continue)
         "fingerprint": str,        # §5
         "chain": str, "turns": int,   # §5; turns = answered turns in the session
         "sent": [str],             # sha256 of notes/blocks already in the session (most 2000)
         "chars": int,              # characters sent + received so far (size bound)
         "dirty": str | None,       # a reason: the next turn starts fresh
         "created": iso, "last_used": iso,
         "files": [str]}            # absolute transcript paths in the person's home, found by id
```
Functions: `load(project)`, `get(project, key)`, `put(project, key, entry)`, `drop(project, key, reason)`
(deletes transcript files, the unit folder, the pool's server), `drop_unit(project, kind, unit_id)`,
`rekey(project, old, new)`, `sweep(project)`, `clear_all(project=None) -> {"sessions": n, "files": n}`,
`listing() -> {"count", "bytes", "oldest"}`.

Rules:
- **Never across projects or chats**: the key holds both; a transcript path is only ever derived from an id
  askdb made or read from its own run, matched by exact file name (`<id>.jsonl`,
  `rollout-*-<id>.jsonl`) under `adapter.home()`; never a wider glob, never a folder that is not empty of
  other files (the then-empty `projects/<escaped cwd>/` folder is removed with `rmdir` only).
- **Finding the file**: after the first turn `adapter.session_files(home, cwd, session)` (new, per adapter)
  returns the paths that exist; they are `chmod 0600`. Not found: `files=[]`, and 지우기 says how many
  sessions it could not find.
- **Expiry/cap**: `sweep` runs at app start, after each kept turn and hourly: drop entries with `last_used`
  older than `days` (default 7), then the least recently used beyond `sessions` (default 50 per project).
  Orphan unit folders without a registry entry are removed.
- **Deletion**: `ChatStore.delete`/`delete_many` callers in `web_chats*.py` call `drop_unit(project, "chat",
  cid)` for every removed chat (to trash already counts: a restored chat starts fresh); wiki page delete and
  research delete do the same. `trace.jsonl` is truncated and `pictures/` removed at the end of every turn,
  so the unit folder holds no company data between turns.

## 5. Decision rule: resume, start, or one-shot

`keepsession.decide(project, unit, now: Facts) -> Plan(kind, reason, entry)`; `kind` is `"resume"`,
`"start"` (fresh kept session, seeded as today) or `"oneshot"` (today's path, nothing recorded).

`Facts` → fingerprint = sha256 of the canonical JSON of:

| Field | From |
|---|---|
| `app` | `askdb.__version__` + sha256 of the rules text sent first (`agent.SYSTEM_CLI` / `PLAIN_CLI`) |
| `cli` | backend name, `stat_key(det)` (path, size, mtime, version), `direct` address |
| `model` | `choice.model`, `choice.variant`, resolved default (`cached_default`) |
| `consent` | canonical JSON of the app's consent record and `env_consent_of(adapter)`; `apps.current_purpose()` |
| `data` | warehouse `synced_at` + (`st_mtime_ns`, `st_size`) of the warehouse the question reads |
| `scope` | `extra.only` (sorted) or the note/research scope; chat category |
| `tools` | plain flag, sorted `live.ALLOWED`, sorted `ext_runtime.tool_names()`, tool budget; for OpenCode the whole `mcp_command` with the trace path replaced |
| `mode` | answer mode (fast/normal/detailed), text mode, `cite`, `followups`, `visuals`, `settings["length"]` |

History chain (chat): `chain_n = sha256(chain_{n-1} + sha256(question) + sha256(digest))` over the
`history` list handed to `ask_cli` (pairs). Resume needs `entry.turns == len(history)//2` **and**
`entry.chain == chain(history)`. This one check catches: an earlier turn edited or deleted, askdb's
compaction (a summary pair replaces turns), the person's `history_turns` cap cutting, an answer shown from
the cache or by `specfacts` (history grew without the session), and a turn the session saw but that failed.

Order of checks (first hit wins; the Korean text is the reason shown):

1. setting off → `oneshot`, **no reason recorded, nothing new on disk or in argv** (0.8.9 bytes).
2. no unit in context, or kind not served by this entry point → `oneshot` (no reason).
3. text mode (`text_marker`) → `oneshot` "SQL 답변 방식".
4. capability off (§6: flags missing, resume proof failed, disabled for this process after a rejected
   resume) → `oneshot` "이 버전은 이어가기 미지원".
5. no entry → `start` "첫 질문".
6. `entry.dirty` → `start` with that reason ("앞 질문이 끝나지 않음", "답이 끊김", "프로그램이 대화를 줄임").
7. fingerprint differs → `start`; the reason names the first differing field: "자료가 바뀜", "범위가 바뀜",
   "도구가 바뀜", "답 방식이 바뀜", "연결·모델이 바뀜", "동의가 바뀜", "askdb 업데이트", "프로그램 업데이트".
8. chain/turn mismatch → `start` "앞 대화가 바뀜" (or "앞부분을 요약함" when `history` starts with
   `longctx.summarised_already`).
9. size: `entry.chars` estimated over 60 % of the window (`ctxwindow.fits`), or window unknown and
   `turns >= 20` → `start` "대화가 길어짐". This keeps the CLI's own compaction from happening unseen.
10. transcript file recorded but gone → `start` "세션 파일 없음".
11. else → `resume`.

`start` first drops the old entry (files deleted) and then runs today's full prompt under a new id.
After a turn: answered and recorded in `history` → `put` (chain, turns+1, sent, chars, files, last_used).
Any other end (error, 중지, cancel, cut, budget stop, violation, a CLI `compact` event) → `dirty=<reason>`;
a violation drops the entry at once.

**What a resumed turn sends.** Chat (`_ask_cli`, `ask_plain`): `RESUME_HEAD` (two lines: "같은 대화의 다음
질문입니다. 처음에 받은 규칙과 답 제출 방식을 그대로 따르세요.") + context + `질문: …`; no rules, no
`이전 질문/이전 답`. Context = `agent.prepare(...)` with `extra.notes` minus those whose hash is in
`entry.sent` (the schema digest is the big one), plus this question's snippets and picture note, always.
Wiki/research (`complete`): `keepsession.dedupe(prompt, entry.sent)`: blocks (split at blank lines,
merged up to a heading) of ≥ 2,000 characters already sent are replaced by
`(이 자리의 자료는 이 대화에서 이미 보낸 것과 같습니다: "<first 40자>…" 로 시작하는 N자)`; the first block of
a prompt and its last line (the report-tool line `complete` relies on) are never replaced. So a wiki
continuation sends the continue line and the tail, not the page again. Prompt builders and their goldens
(`tests/golden_research`) are untouched.

## 6. Running a kept turn, with the same guards

`keepsession_run.open_session(choice, det, project, *, adapter, model, via, plan)` returns the object
`_ask_cli`/`ask_plain`/`complete*` enter instead of `app_session(...)`/`CliSession(...)`. `plan.kind ==
"oneshot"` returns exactly those 0.8.9 objects. The kept classes override only: where `run_dir` is (stable,
not removed on exit; trace truncated, `work/` checked by `check_files` as today), and the arguments.
`Session.run`, `reader`, `check_init`, `read_trace`, `check_files`, `OneShotSession.run` (account turn,
`app_usage`), `ready_app`, `status_of`, `check_violation`, the budget and `NOT_LISTED` are inherited and run on
every turn. The tool server is named again on every launch; **no tool is added**.

### 6.1 Claude Code
`cli_claude.plan(..., session=None)`: `session=("start", id)` swaps `--no-session-persistence` for
`--session-id id`; `("resume", id)` for `--resume id`. Everything else in argv is identical. `session=None`
is byte-identical to 0.8.9. `KEEP_FLAGS = ("--session-id", "--resume")` is a capability, checked against the
cached `--help` (`backends._helps`), **not** added to `REQUIRED_FLAGS`. `parse_event`: `system/init` also
gives `{"session": session_id}` (must equal ours, else rejected); `system/compact_boundary` gives
`{"compacted": True}`. `session_files(home, cwd, id)`: `home/projects/<escaped cwd>/<id>.jsonl`, else the
exact name under `home/projects/*/`.

### 6.2 Codex — keeping the sandbox equal
`cli_codex.plan(..., session=None)`:
- start: today's argv without `--ephemeral` (still `--sandbox read-only --cd <work>`).
- resume: `exec resume <id> --json --skip-git-repo-check --ignore-user-config --ignore-rules --strict-config
  -c sandbox_mode="read-only"` + **every** `--disable` and `-c` of today (approval, web search, skills,
  agents, the askdb server and its `enabled_tools`, the run's own model catalog, timeouts), `--model`, `-`.
  The process cwd is the same `work/` (`spawn` already sets it), which stands in for `--cd`.
- `REQUIRED_FLAGS` stays as it is (the one-shot path still needs `--sandbox`, `--cd`, `--ephemeral`).
  New `RESUME_FLAGS = ("--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
  "--strict-config", "--disable", "--config", "--model")` and `resume_help_args() = ["exec", "resume",
  "--help"]`; `backends.keep_capable(adapter, det)` reads and caches that help beside `_helps`. Missing → capability off.
- `--strict-config` makes an unknown `sandbox_mode` key an error, not something ignored → fallback.
- A resumed run does not announce its tools (as today, `INIT = False`). Today's equivalent of the first-event
  check is `offered_tools` against the stand-in. It is extended: once per askdb process and `checked_key`,
  before the first resumed run, `resume_proof` runs `exec` then `exec resume` **against the stand-in** (no
  credential, no vendor request), judges the resume request with the unchanged `cli_codex.judge` (tools ⊆
  `ALLOWED`, nothing to read; a stated sandbox other than read-only refuses), then deletes that rollout
  file. Failing → capability off for the process, recorded for `doctor`. The per-item watch of every run is
  unchanged.
- `parse_event`: `thread.started` → `{"session": thread_id}`.

### 6.3 OpenCode / direct (미검증)
`ServerPool` (one per event loop): unit → `{server, run_dir, layer_hash, session, lock, last_used}`.
`KeptCliSession.open` takes the unit's live server when its `mcp_command` hash is equal and
`mcp list` still shows only askdb connected (asked again on **every** turn, as today's `_open_server` does
once); else starts one. `cli_opencode.run_args(..., session=None, cont=False)` adds `--session <id>` /
`--continue`; `parse_event` reads `sessionID`. Capability: `--session` or `--continue` in `run --help`.
Limits (all from the setting, §9): at most `servers` (default 8, 1–20) live; one more closes the least
recently used idle one; idle `idle_min` (default 30; 10/30/60/180 or 0 = 안 함) → closed (a 60 s task).
**Memory guard**: every 60 s and before starting a server, `ServerPool.rss()` sums the RSS of each server's
process tree (`psutil` if importable, else `ps -o rss= -p` on macOS/Linux, `tasklist` on Windows; unknown →
counted as 0 and the listing says "약"); while the total is over `memory_mb` (default 4096) or the PC's
available memory is under 10 % / 1 GB (`psutil.virtual_memory`, else `vm_stat`/`/proc/meminfo`; unknown →
not used), close the least recently used idle server. A running turn's server is never closed. Closing loses
nothing: the entry stays, the next question resumes by `--session` on a new server if capable, else `start`
seeded with the history as today. `ServerPool.view() -> {"count", "mb", "approx"}`; closing is `backends.close_server` (kills the process group). A unit whose
server was closed starts a new server and resumes by `--session` if the capability is there, else `start`.
`keepsession_run.shutdown()` closes all; called from the web app's cleanup, the desktop quit and `atexit`
(sync `osdep.kill_tree` of the recorded pids as the last resort). Memory: only `Tail`s of the running turn.

### 6.5 Seam for sub-agents: `session_for(unit_id, role)`
Another branch (`sub-workers`) lets one chat/note run up to 3 sub-agents, each with its own session.
`keepsession_run.session_for(unit_id: Unit, role: str) -> Handle` with `role` `"main"` or `"sub-1"`..`"sub-3"`
(anything else → `ValueError`). `main` is the unit's kept session (registry key = unit). A `sub-N` key is
`unit + "#" + role`: it gets its own run folder, CLI session and (OpenCode) a pooled server **counted toward
`servers` and the memory guard**, and is short-lived: `Handle.close()` (or leaving `with handle:`) after the
answer drops the entry, its transcript files and its server. `Handle.open(choice, det, project, **kw)` returns
what `open_session` returns for that key; the decision rule (§5) and every guard apply unchanged. `sweep`
removes any `#sub-` entry older than 1 hour (crash leftovers); deleting the unit drops its subs too.

### 6.4 Fallback — no lost question
A resumed run is **rejected** and the same question is asked again on the unchanged one-shot path (once) when:
the resume flags are refused or the id is unknown (nonzero exit before any step, "No conversation found",
"session not found"), no `init`/`listed` arrived, `run.missing`, the init names another session id, or the
init announces a tool, server, plugin or permission mode `check_init` forbids. The run is stopped at that
first event as today, nothing of it is used, the entry and its files are dropped, the reason is shown
("새 세션 (이어가기 실패: …)"), and for a forbidden announcement keep-session is switched off for that
connection in this process. The fresh run carries all of today's checks; if **it** violates, it is the
`Violation` of today (proof withdrawn). A forbidden tool **called**, or a file in `work/`, on any run,
resumed or not, is today's `Violation` at once, with no retry.

One run per session: `keepsession_run.unit_lock(key)` (asyncio, per loop). Chat: a second question waits
(`phase("queued")`). `complete` (wiki/research): a call that finds the lock taken runs one-shot, so parallel
parts never queue behind each other.

## 7. Units: who sets them

`keepsession.UNIT` (ContextVar) = `Unit(project_root, kind, unit_id)`; `with keepsession.unit(...)` /
`keepsession.without()`.
- **Chat**: `web.run_ask` sets `("chat", ask.chat)` around the `ask_with` call only; `summarise` and the
  answer hooks run under `without()` (a summary must not become a turn). `_ask_cli`/`ask_plain` serve kind
  `chat` only. Evaluations, saved questions, dashboards: no unit.
- **Wiki AI**: `wiki_ai.caller(choice)` callers in `web_wiki_ai.py` set `("wiki", page id)`, or the job id
  for a note not saved yet, then `rekey` to the page id when it is saved. `complete` serves `wiki` and
  `research` only.
- **깊이 조사**: `research.Models.run` sets `("research", research id)` for `tools=False` calls and
  `without()` for `tools=True` (each parallel sub-question is its own one-shot session, as today).

## 8. Showing it

`timing.Timeline.session: dict | None`, set by `timing.mark_session(state, reason, turn, saved)`;
`summary()` adds `"session"` only when set; `line()` appends ` · 세션 이어서 (N번째, 보낸 글 −K자)` or
` · 새 세션 (이유)`. With the setting off nothing is set and the line is 0.8.9's. `basis.js` already shows
`timing.line`; one more row in its step list: "세션: …". `backends.timing_lines` (doctor) follows.

## 9. Setting

`settings["keep_session"] = {"on": True, "days": 7, "sessions": 50, "servers": 8, "idle_min": 30,
"memory_mb": 4096}`; `keepsession.check(value)` (bool accepted for `on`; days 1–90, sessions 1–500, servers
1–20, idle_min ∈ {10, 30, 60, 180, 0 = 안 함}, memory_mb 512–65536).
`backends.defaults()` one key, `validate()` one line, `_update_settings` passes it through.
설정 › 답변 › **대화 세션 유지** (switch, default on) with the text: "대화 하나, 노트 하나, 깊이 조사 하나마다
AI 프로그램의 대화를 이어 씁니다. 다음 질문에는 새 내용만 보내 더 빠릅니다. 대화 기록은 AI 프로그램이 자기
폴더(~/.claude, ~/.codex, OpenCode 데이터 폴더)에 저장하며 회사 자료가 들어 있습니다. askdb는 이 기록을 백업·
내보내기·공유에 넣지 않고, 대화를 지우면 함께 지우며, {days}일 뒤 지웁니다." + "저장된 세션 N개 · [지우기]"
(`POST /api/settings/sessions/clear` → `clear_all`; `GET` → `listing`). Turning it off also clears.
Beside it: **켜 둘 세션 서버 수** (number, 8, 1–20), **놀면 종료** (10분 / 30분 / 1시간 / 3시간 / 안 함, default
30분), **메모리 한도** (MB, 4096), and the live line "켜 둔 세션 N개 · 약 N MB" with **모두 종료**
(`POST /api/settings/sessions/stop` → `ServerPool.close_all()`; `GET /api/settings/sessions` adds `pool`).
Text: "세션 서버가 꺼져도 잃는 것은 없습니다. 다음 질문은 지금까지의 대화를 담아 새 세션으로 시작합니다."
(The server limits apply to OpenCode, which keeps a program running per session; Claude Code and Codex start
one short program per question and keep nothing running.)

## 10. Tests (`tests/test_keepsession.py`, `tests/test_keepsession_run.py`; fakes extended)

Fakes: `fake_claude` accepts `--session-id`/`--resume`, keeps `<FAKE_HOME>/projects/<escaped cwd>/<id>.jsonl`,
exits 1 "No conversation found" for an unknown id, `FAKE_MODE=resume-extra-tool|resume-no-init|resume-fails`;
`fake_codex` handles `exec resume --help`, `exec resume <id>`, writes `sessions/…/rollout-…-<id>.jsonl`,
fails on `--sandbox` after `resume`; `fake_opencode` `serve` stays up, `run --session/--continue`, logs pids.

1. Off = 0.8.9: argv, stdin, env names and files of chat, plain, wiki and research runs equal goldens
   **recorded from `a7c4454` before any code change** (`tests/golden_keepsession/*.json`, paths normalised).
2. Reuse: three chat turns → one session id, turn 2/3 argv has resume, stdin has no rules, no `이전 질문`,
   no schema digest; `len(stdin_2) < len(stdin_1) / 2` asserted; 근거 line says `세션 이어서`.
3. Each reason of §5 (7 fingerprint fields, edited turn, deleted turn, compaction, cache-shown answer,
   failed turn, size, missing file, text mode) starts fresh with its own words.
4. Fallback: `resume-fails`, `resume-no-init`, unknown id → the answer still comes, one-shot argv, entry
   dropped. `resume-extra-tool` → rejected, fresh answer, capability off; a forbidden tool **call** on a
   resumed run → `Violation`, proof withdrawn, no retry.
5. Guards on resumed turns: `check_init` called, `ready_app`/consent refusal stops turn 2, file in `work/`
   is a violation, budget stop works, `NOT_LISTED` holds; Codex resume argv has `sandbox_mode="read-only"`,
   every `--disable`, cwd = `work/`; resume proof failing → one-shot.
6. Storage: 0600/0700 modes; chat delete, wiki delete, research delete remove entry + transcript; expiry at
   `days`; cap keeps the newest; `clear_all`; a look-alike file of another id is never touched; two chats
   and two projects never share an id.
7. Backup/export/share: no member path contains `sessions`, with a populated registry.
8. Pool: servers=3 and 4 units → 3 servers, LRU closed; memory guard with a patched `rss()` closes LRU
   idle and never a running one; `session_for(u, "sub-1")` counts toward the limit and `close()` removes
   entry, files and server; bad role refused; idle shutdown with a patched clock; `close_all`; `shutdown()` and app exit
   leave no pid of the fake alive; a second question in one chat queues; parallel `complete` goes one-shot.
9. Wiki continuation and research sections send fewer characters on later calls; sub-questions have no
   session id.

## 11. Open points (say so in the release note)

- OpenCode `--session`/`--continue`/`sessionID` and its session deletion: 미검증, behind the probe.
- Real Claude Code/Codex resume was never run against a model here; only flags are confirmed. The escaped-cwd
  rule and the Codex rollout file name are located by exact id, so a wrong guess means "not found", never
  a wrong file.
- Whether `codex exec resume` honours the new `-c` values over what the rollout recorded is exactly what
  `resume_proof` measures; if it does not pass, Codex stays one-shot.

## 12. Implementation pieces (Sonnet; at most two in parallel)

| Piece | Work | Owns |
|---|---|---|
| **A0** (first, alone, short) | Record the off-goldens from unchanged code | `tests/golden_keepsession/`, `tests/test_keepsession_off.py` |
| **A** (parallel with B) | §4, §5, §9 check, dedupe, words; storage/decision tests (3, 6) with no CLI | `askdb/keepsession.py`, `tests/test_keepsession.py` |
| **B** (parallel with A) | Adapters: `plan(session=)`, `parse_event` session/compact, `session_files`, `RESUME_FLAGS`, `run_args`; fakes with resume | `askdb/cli_claude.py`, `askdb/cli_codex.py`, `askdb/cli_opencode.py`, `tests/fakes/fake_*.py`, `tests/test_keepsession_adapters.py` |
| **C** (after A+B, alone) | Kept sessions, pool, fallback, resume proof, hooks in `_ask_cli`/`ask_plain`/`complete*`, setting key, timing line; tests 2, 4, 5, 8 | `askdb/keepsession_run.py`, `askdb/backends.py`, `askdb/timing.py`, `tests/test_keepsession_run.py` |
| **D** (after C; may overlap C's end, no shared file) | Units for chat/wiki/research, delete hooks, settings screen and API, backup test; tests 7, 9 | `askdb/web.py`, `askdb/web_chats*.py`, `askdb/chats.py`, `askdb/wiki_ai.py`, `askdb/web_wiki_ai.py`, `askdb/research.py`, `askdb/backup.py`, `askdb/config.py`, `askdb/static/settings.js`, `askdb/static/basis.js`, `tests/test_keepsession_units.py` |

C's `backends.py` edits are limited to: `defaults`/`validate` (2 lines), `keep_capable`, the session factory
call in `_ask_cli`, `ask_plain`, `complete`, `complete_app`, `run_cli`, and the reject-and-retry wrapper
around `one_run`. No budget constant is touched.
