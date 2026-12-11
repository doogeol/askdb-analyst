# askdb web GUI: design v1 (designer report)

No source was edited. The only scratch file is `/private/tmp/claude-501/s/394759611800/scratchpad/marks.py` (a PyYAML mark experiment).

## 0. Facts checked in the repo and .venv

- **Server stack:** `.venv` already has `starlette 1.10.0`, `uvicorn 0.56.0` and `sse-starlette 3.7.1` as declared dependencies of `mcp`. `starlette.testclient` imports fine on `httpx2`. Use these; add them to `pyproject.toml` dependencies explicitly (no install needed).
- **YAML:** there is no `ruamel`, so PyYAML cannot round-trip comments. `yaml.compose()` gives exact character offsets (`start_mark.index` / `end_mark.index`) for every node, including flow mappings and `status` scalars. A block collection's `end_mark` sits after trailing comments and blank lines, at the next token.
- **Sync** (`askdb/model.py`): builds `warehouse.duckdb.building` and `os.replace`s it, so readers always see a complete warehouse. It has no progress hook, raises `SystemExit` for user errors, and two concurrent syncs would collide on the fixed `.building` name.
- **Agent** (`askdb/agent.py`): `analyst()` owns MCP startup and history collapsing. `run_loop` is non-streaming and the final answer arrives through the `report` tool. `Answer` has no chart spec; it is computed inside `chart.write_report`. The chart-drawing JS is inline in `chart.PAGE`.
- **Credentials:** `anthropic.AsyncAnthropic()` constructs without credentials, and `client.api_key or client.auth_token or client.credentials` is falsy when nothing is configured (verified, no network). This env has neither a key nor the `ant` CLI.
- **Sources** (`askdb/sources.py`): `add()` treats a bare `owner/repo` as a folder if that relative directory exists in the cwd. There is no `remove`.
- **Review:** `cli.review()` holds the five review queries inline. Metric statuses are only `reviewed|draft`; joins also allow `rejected`.

## 1. Files

New:
- `askdb/web.py` (≤350 lines): app factory, guard, handlers, per-project hub, `serve()`.
- `askdb/review.py` (≤150 lines): `review_data()` and the `overrides.yml` text edits.
- `askdb/static/index.html`, `app.css`, `app.js` (≤550 lines), `chart.js`.
- `tests/test_web.py` (≤350 lines).

Small edits to existing code (reuse, no duplication):
- **`cli.py`**
  - `web [workspace] [--port 8765] [--no-open]`, handled before `Project(args.project)`.
  - `sync --progress` prints one JSON object per line with `flush=True`, ending with `{"stage":"done","stats":{...}}`.
  - `review` prints from `review.review_data()`.
- **`model.py`**
  - `sync(..., progress=None)`.
  - Take `fcntl.flock(LOCK_EX|LOCK_NB)` on `<project>/warehouse.duckdb.lock` (already git-ignored by `warehouse.duckdb*`), else `SystemExit("다른 sync 가 실행 중입니다")`.
  - Metrics accept `status: rejected` in `check_overrides` and are then not inserted into `agents.metrics`.
- **`ingest.load_sources(..., progress=None)`**, emitting:
  - `{"stage":"pull","source","i","n"}` before `resolve`;
  - `{"stage":"load","source","done","total"}` every 25 files and at the end;
  - then from `sync`: `{"stage":"model"}`, `{"stage":"profile"}`, `{"stage":"swap"}`.
- **`sources.remove(project, name)`**: drops the entry. It deletes `repos/<dir>` only if `dir` matches `^[\w.-]+__[\w.-]+$`, its resolved parent is `project.repos`, and no other source uses it.
- **`agent.py`**
  - Extract `mcp_session(project)` (async context manager: the stdio server plus an initialised `ClientSession`) from `analyst`.
  - Extract `ask_once(project, question, client, session, history, on_query=None) -> Answer` (the loop body, including the digest collapse). It must use `except BaseException: del history[mark:]; raise`, so a cancelled question never leaves a dangling `tool_use` in history.
  - `run_loop(on_query=)` replaces the `verbose` print; `analyst` passes a stderr printer.
  - Add `Answer.chart` (spec, set in `finish`) and `Answer.error`.
  - Add `credentials_ready() -> bool`.
- **`chart.py`**: move the drawing IIFE to `static/chart.js` as `drawChart(root, tip, spec)`. `PAGE` inlines that file's text at write time, and `write_report` reads `answer.chart`. This gives one chart implementation for both the report and the app.
- **`pyproject.toml`**: the three dependencies, and package-data `static/*`.
- **`README.md`**: a "웹 화면" section.

## 2. Server structure

- **Startup:** `serve(workspace, port, open_browser)` generates `token = secrets.token_urlsafe(32)` and runs `uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")`. There is no `--host` option. It prints `http://127.0.0.1:<port>/?token=…` and opens it with `webbrowser.open` in lifespan startup. Lifespan shutdown kills any sync process group and cancels ask tasks.
- **Workspace:** a directory, default `./projects`. Projects are its immediate subdirectories containing `project.yaml`.
- **Project id:** the directory name, matching `^[A-Za-z0-9가-힣_-]{1,64}$`, and `(workspace/id).resolve().parent == workspace.resolve()`. The browser never supplies a project path.
- **Hub:** `Hub` per project, in memory: `busy ∈ {None,"sync","ask"}`, sync state (last 50 events, last result or error), `history` (digest list for the agent), `entries` (last 30 answers), and subscriber queues (≤8).
- **Core calls:** every call into core goes through one wrapper that turns `SystemExit` and `QueryError` into a JSON 400. Blocking calls (`run_query`, `sources.add` with `git ls-remote`) run via `anyio.to_thread.run_sync`. One global semaphore allows 2 concurrent `run_query` calls; beyond that return 429.

## 3. Security rules

One guard function runs before every handler.

1. **Bind** 127.0.0.1 only.
2. **Host (DNS rebinding):** the `Host` header must be exactly `127.0.0.1:<port>` or `localhost:<port>`, else 400.
3. **Origin (CSRF):**
   - If `Origin` is present it must be `http://127.0.0.1:<port>` or `http://localhost:<port>`, else 403.
   - If `Sec-Fetch-Site` is present it must be `same-origin`, or `none` only for `GET /`.
   - Non-GET requests additionally require `Origin` to be present and `Content-Type: application/json`, with a body ≤64 KB.
   - No CORS headers are ever sent; `OPTIONS` returns 405.
   - The Origin check is needed because cookies are not port-scoped, so SameSite alone does not stop another local app on a different port.
4. **Session token:**
   - `GET /?token=T` with a constant-time match sets `askdb_<port>=T; HttpOnly; SameSite=Strict; Path=/` and returns 303 to `/`.
   - All `/api/*` requests require the cookie, else 401.
   - `GET /` without the cookie returns a static Korean page: "터미널에 표시된 주소로 여세요".
   - The token is per run and never written to disk.
5. **Response headers on everything:**
   - `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
   - `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`
   - `Cache-Control: no-store` on `/api`.
6. **XSS:**
   - Data is rendered only with `textContent` / `createElement` / `setAttribute` through a tiny `h()` helper.
   - `innerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, inline script or style, markdown rendering and auto-linking are all banned.
   - Answer text uses `white-space: pre-wrap`.
   - `artifacts/*.html` is not served over HTTP (it carries inline script and would be same-origin with the API). Show its path as text.
7. **Paths:**
   - Folder target: after `expanduser` it must be absolute, an existing directory, and is stored resolved.
   - Hard-block (web only, in `web.py`): `/`, the home directory and its ancestors, and anything equal to or inside `~/.ssh ~/.aws ~/.gnupg ~/.config ~/Library /etc /private/etc /System /Library`.
   - Do not block `/private/var`; pytest's `tmp_path` lives there.
   - GitHub target: must match `sources.GITHUB` and is normalised to `https://github.com/owner/repo` (or left as `git@…`) before `sources.add`, so it can never be read as a relative folder.
   - Source names in `DELETE` are matched against `project.yaml` entries only.
8. **Secrets:**
   - The page has no key field and nothing is put in `localStorage` or `sessionStorage`.
   - The sync subprocess and the MCP subprocess get an environment without `ANTHROPIC_*`.
   - The 질문 tab carries a permanent line: "질문과 조회 결과는 Claude API로 전송됩니다."
9. **Limits:** question ≤4000 characters, SQL ≤20000, 500 rows per result sent to the browser.

## 4. Concurrency rules

- **Sync runs as a subprocess:** `sys.executable -m askdb sync <root> --progress [--no-pull]` with `start_new_session=True`. This makes it cancellable, isolates memory, and keeps any write handle out of the server. Cancel is `killpg` SIGTERM, then SIGKILL after 5 s. A stale `.building` file is already removed by the next sync.
- **Mutual exclusion:** per project, sync and ask exclude each other through `busy`, checked and set on the single event loop. The loser gets 409 `{"code":"busy"}`.
- **While `busy=="sync"`:** source add/remove and override edits also return 409. SQL and review reads stay allowed, since the atomic swap means they see the old complete warehouse.
- **Other processes:** a CLI sync or second server running concurrently fails fast on the flock, and the web shows that message.
- **Overrides writes:** atomic (temp file in the same directory, then `os.replace`), so sync never reads a half-written file.

## 5. HTTP API

JSON throughout. Errors are `{"error": "<한국어>", "code": "..."}`.

| Method and path | Request | Response |
|---|---|---|
| `GET /` | | `index.html`, or the token exchange |
| `GET /static/*` | | assets |
| `GET /api/status` | | `{workspace, ai:{ready, model}, projects:[{id, sources, synced_at, stale, busy}]}` |
| `POST /api/projects` | `{name}` | 201 `{id}`, via `Project.init()` |
| `GET /api/projects/{id}` | | `{id, root, overrides_path, mcp_hint, sources:[{name,type,path\|url,include,exclude}], warehouse:{exists, synced_at, stale}, busy, last_sync}` |
| `POST /api/projects/{id}/sources` | `{type:"folder"\|"github", target, name?, include?:[], exclude?:[], verify?:true}` | 201 `{source}` |
| `DELETE /api/projects/{id}/sources/{name}` | | `{removed}` |
| `POST /api/projects/{id}/sync` | `{pull:true}` | 202 |
| `POST /api/projects/{id}/sync/cancel` | | 200 |
| `GET /api/projects/{id}/events` | | SSE (section 6) |
| `GET /api/projects/{id}/review` | | see below |
| `POST /api/projects/{id}/review/joins` | `{left, right, status:"reviewed"\|"rejected", overrides_sha}` | `{overrides_sha, change:"appended"\|"updated"}` |
| `POST /api/projects/{id}/review/metrics` | `{name, status:"reviewed"\|"rejected"\|"draft", overrides_sha}` | `{overrides_sha}` |
| `POST /api/projects/{id}/sql` | `{sql}` | `{columns, rows, truncated}` (max_rows 500), or 400 |
| `GET /api/projects/{id}/chat` | | `{entries:[entry], running:{id,question,queries}\|null}` |
| `POST /api/projects/{id}/chat` | `{question}` | 202 `{id}`; 409 `no_credentials` / `busy` / `no_warehouse` |
| `POST /api/projects/{id}/chat/cancel` | | 200 |
| `DELETE /api/projects/{id}/chat` | | clears history and entries ("새 대화") |

- `stale` means `project.yaml` or `overrides.yml` has a newer mtime than the warehouse.
- `entry` = `{id, question, at, text, assumptions, clarification, sql, result:{columns, rows≤500, truncated}, chart: spec|null, queries:[sql], tokens:{in,out}, artifact: path, error}`.

Review response:
```
{warehouse: bool,
 overrides: {path, sha, editable: bool, error: str|null},
 problems: [str],
 joins: [{left, right, relationship, match_ratio, warehouse_status, decision}],
 metrics: [{name, description, sql, file_status, warehouse_status, error}],
 tables: [{table, grain, status}],
 skipped: {rows: [{source, path, reason}], truncated}}
```
- `joins` is `agents.joins` where status is `inferred`, unioned with the entries in `overrides.yml`.
- `metrics` come from `overrides.yml`, joined with `agents.metrics` for `broken` and its error.
- `tables` and `skipped` are capped at 200 and 1000 rows.
- The client shows a "다음 동기화에 반영" badge when the file decision differs from the warehouse.

## 6. Progress and long answers

One `EventSource` per open project (`sse_starlette.EventSourceResponse`, 15 s ping), authenticated by cookie, Host and Origin.

- **`snapshot`** is sent first on every connect or reconnect: `{busy, sync:{running, events, result|error}, ask:{id, question, queries}|null}`. A reload mid-job therefore restores the state.
- **`sync`** carries the progress objects from the subprocess's stdout. Non-JSON lines are forwarded as `{stage:"log", message}`.
- **`sync_done`** is `{ok, stats?, error?, cancelled?}`. On failure `error` is the stderr tail, for example the `SystemExit` message.
- **`ask_step`** is `{id, n, sql}`, one per `run_sql`, emitted from `on_query`.
- **`ask_done`** is `{entry}`.

Other points:
- There is no token streaming. The model call stays as it is and the user watches the exploration queries tick by.
- The ask task runs as `async with mcp_session(project): await ask_once(...)`. A fresh MCP subprocess per question keeps the single read-only route to the data.
- Cancel is `task.cancel()`.
- After `sync_done` the client refetches `/review` and the project.

## 7. Safe editing of overrides.yml

In `askdb/review.py`. The file is never re-dumped; only one splice is made per action.

1. **Read** the bytes with newlines preserved, and compute the sha256. If the request's `overrides_sha` differs, return 409 "파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요."
2. **Parse** with `yaml.safe_load` (the expected data) and `yaml.compose` (the offsets). If the file does not parse, the top level is not a mapping, or the section has the wrong type, set `editable: false`. The UI then disables the buttons and shows the error. Nothing is written.
3. **Set status** on an existing `joins[i]` / `metrics[i]`:
   - a `status` scalar exists: replace exactly its slice;
   - no `status`, flow mapping: insert `, status: X` before the `}`;
   - no `status`, block mapping: insert the line `<indent of first key>status: X\n` at the line start of the item's `end_mark`.
4. **Append a join** when the pair is not in the file. The item is one flow line from `yaml.safe_dump(item, default_flow_style=True, allow_unicode=True, width=10**9)`:
   - key missing: append `\njoins:\n  - {…}\n` at EOF;
   - value null or `[]`: remove that slice and insert `\n  - {…}` at the end of the key's line (after any comment);
   - non-empty flow sequence: insert `, {…}` before the `]`;
   - block sequence: insert `<dash indent>- {…}\n` at the line start of the sequence's `end_mark`, adding a `\n` first if the file lacks a final newline.
5. **Verify before writing:** `yaml.safe_load(new_text)` must equal the expected data with exactly that one change applied. Otherwise write nothing and return 409 with the snippet for the user to paste by hand.
6. **Write** atomically, keeping the file mode.

Server-side validation:
- **Join:** the pair must exist in the current `agents.joins` or in the file. `relationship` is taken from the warehouse row, never from the client. An existing entry is matched by unordered pair, the same key as `merge_joins`.
- **Metric:** the name must occur exactly once. Approving a `broken` metric is refused.
- **Reject:** for both kinds this is `status: rejected`, so content is kept and it can be flipped back.

## 8. Screens (Korean, single page)

```
┌ askdb │ 프로젝트 ▾ │ + 새 프로젝트 │ 대상 · 질문 · 검수 · SQL │ AI: 연결됨/인증 필요 · 마지막 동기화 … ┐
│ [노란 띠] 대상/정의가 바뀌었습니다. 동기화하면 반영됩니다. [동기화]                                      │
├ 대상:  소스 목록(이름·종류·경로·패턴·[제거]) │ 추가 폼(폴더|GitHub, 경로, 이름, 포함/제외 패턴)          │
│        동기화 [시작][중지] ☐원격 갱신 건너뛰기 │ 단계 목록+진행 막대(소스 i/n, 파일 done/total)         │
│        결과: 테이블·문서·조인·지표·문제·제외 수 │ 문제 목록 │ 제외 항목 표(소스/사유 필터)               │
├ 질문:  왼쪽=대화(질문, 답, 가정, 확인 요청, "쿼리 n개 실행 중" 펼침) + 입력창[보내기][중지][새 대화]    │
│        오른쪽=선택한 답의 차트 → 표 → SQL[복사][SQL 탭에서 열기] → 탐색 쿼리 → 토큰 수                  │
├ 검수:  정의 문제 │ 추정 조인(왼→오, 관계, 일치율, 상태, [승인][반려])                                  │
│        지표(이름, 설명, SQL, 오류, [실행해 보기][승인][반려]) │ 검수 안 된 테이블(읽기 전용)             │
│        overrides.yml 경로                                                                             │
├ SQL:   입력창 [실행] │ 결과 표 / 오류 │ 예: SELECT * FROM agents.root ORDER BY ord                    │
```

Flows:
- **First run:** no projects shows a name field and 만들기. That lands on 대상 with an empty state; after adding, 동기화 is highlighted. On completion, show "질문하러 가기", or if AI is not ready, "검수·SQL은 지금 사용할 수 있습니다".
- **질문 input:** Enter sends and Shift+Enter adds a newline. Ignore Enter while `event.isComposing` (Korean IME). The input is disabled, with a reason, when there is no warehouse, a sync is running, or credentials are missing.
- **AI not ready:** the pill opens a panel reading: "이 화면은 키를 입력받지 않습니다. 터미널에서 `ant auth login`, 또는 `ANTHROPIC_API_KEY`를 설정한 셸에서 `askdb web`을 다시 시작하세요. 인증 없이도 대상 추가·동기화·검수·SQL은 사용할 수 있습니다." It also shows `mcp_hint` (the `claude mcp add …` line) and a [다시 확인] button that refetches `/api/status`.
- **실행해 보기:** posts the metric SQL to `/sql` and shows the table inline.
- **Visual:** system font stack (`-apple-system, "Apple SD Gothic Neo", sans-serif`), the colour tokens from `chart.py` (`--bg --ink --ink2 --grid --s1..8`) for light and dark, 14–15 px base, tabular numerals, sticky table headers inside a scroll box, two columns on 질문 at ≥1100 px and stacked below, visible focus rings, buttons disabled while a request is in flight.

## 9. Tests (`tests/test_web.py`, no network)

Use `TestClient(app, base_url="http://127.0.0.1:<port>")`.

- **Guard:**
  - wrong Host is 400;
  - a foreign `Origin` or `Sec-Fetch-Site: cross-site` is 403;
  - POST without Origin or with non-JSON is rejected;
  - no cookie is 401;
  - the token exchange sets an HttpOnly Strict cookie and a wrong token is 403;
  - CSP and nosniff headers are present;
  - `OPTIONS` gets no CORS headers.
- **Paths:**
  - project ids `..`, `a/b` and a symlinked directory are rejected;
  - relative, missing, home and `~/.ssh` folders are rejected;
  - `owner/repo` is stored as a github URL even when a same-named directory exists in the cwd;
  - add then remove round-trips `project.yaml`.
- **Sync:**
  - a real subprocess on `examples/shop`, polled through `GET /projects/{id}` until done, with stats present;
  - a second sync returns 409;
  - cancel leaves the old warehouse intact;
  - the flock makes a concurrent `model.sync` fail;
  - progress events are emitted, by unit-testing the callback.
- **SQL:** SELECT works, `DROP` is 400, and it works with no credentials.
- **Review edits** (unit, on the shop file and the template):
  - each case in section 7;
  - every original line survives in order (`difflib` shows only the one changed or inserted line);
  - comments are kept;
  - sha mismatch gives 409;
  - an unparseable file is left byte-identical;
  - verify-failure writes nothing;
  - a rejected metric is absent from `agents.metrics` after sync.
- **Ask:**
  - scripted `anthropic.AsyncAnthropic` with a real MCP subprocess (the existing pattern) yields an entry with result, chart spec and SQL;
  - missing credentials give 409 `no_credentials`;
  - ask during sync gives 409;
  - history is clean after a cancel;
  - `<script>` in an answer comes back as a plain JSON string.
- **Static checks:** `app.js` has no `innerHTML|insertAdjacentHTML|document.write|eval(`. `index.html` has no inline script or style and no `http(s)://` URL.
- **Regression:** existing tests still pass; the report HTML still draws its chart, with `chart.js` inlined.

## 10. Acceptance criteria

1. `askdb web` opens the browser on 127.0.0.1. Create a project, add `examples/shop/data`, sync with live progress, then see counts, problems and skipped items. All of this works with no credentials.
2. With credentials, a question shows the answer, chart, table and SQL on one screen, with exploration queries appearing live. A reload mid-answer restores state, and 중지 works.
3. Approving or rejecting a join or metric changes only the intended line or lines of `overrides.yml`. Every comment and all other bytes are intact, and the change takes effect after the next sync.
4. The page makes zero external requests and passes with the CSP above (no console violations).
5. `curl` with a wrong Host, a foreign Origin, or no cookie gets no data and changes nothing.
6. No key field exists anywhere. The missing-credential panel explains setup, and SQL and 검수 still work.
7. `pytest -q` passes offline. Net new code is roughly ≤1500 lines including tests, with no new installs.

## 11. Deliberately left out of v1

- Remote or multi-user access, HTTPS, and a `--host` option.
- Token streaming and markdown rendering.
- A folder picker or directory browser (the path is typed or pasted).
- Editing tables, columns, rules or metric SQL in the GUI; these are hand-edited as before.
- Deleting override entries or undoing a decision (flip the status instead); `.bak` backups (Git is the history).
- Editing a source's options after adding it (remove and re-add); `keep_columns` / `drop_columns` / `max_tables` in the UI.
- Project rename or delete.
- `--strict`, scheduling, and an eval UI.
- Charts in the SQL tab.
- Serving saved report HTML.
- Persistent or multiple conversations (one in-memory conversation per project, lost on restart).
- i18n.
- Preserving comments in `project.yaml`: the existing `Project.save` re-dumps it, unchanged.

## Suggested build order for the work order

1. Core hooks, with existing tests kept green: progress and flock, `sources.remove`, the agent refactor, the `chart.js` extraction, metric `rejected`.
2. `review.py` and its unit tests.
3. `web.py` guard and read endpoints.
4. Sync job and SSE.
5. Chat.
6. Static UI.
7. README.
