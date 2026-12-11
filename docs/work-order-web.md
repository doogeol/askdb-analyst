# Work order: askdb web GUI v1 (supervisor, 2026-12-11)

Input: docs/design-web.md (designer). I checked it against the code and the installed `.venv`,
and reproduced the doubtful parts with scratch scripts (outside the repo). Implement exactly this
order. Where it differs from the design, this order wins. Anything that is in neither is out of
scope. If a step grows well past its budget, stop and report back instead of making up design.

## 0. What was verified (do not re-litigate)

- `.venv` has starlette 1.10.0, uvicorn 0.56.0 (h11, no uvloop/httptools), anyio 4.16, httpx2 2.18
  (used by `starlette.testclient`), PyYAML 6.0.4, anthropic 2.20, mcp 2.3, Python 3.12.4.
- `with TestClient(app, base_url="http://127.0.0.1:8765") as c:` sends `Host: 127.0.0.1:8765`.
  It stores an `HttpOnly; SameSite=strict` cookie for the IP host and follows the 303.
  **Background `asyncio` tasks survive between requests only inside the `with` block.** Without
  it, every request gets a new event loop, so every web test must use the context-manager form.
- `asyncio.create_subprocess_exec(..., start_new_session=True)` works inside the TestClient
  thread. Reading stdout line by line works.
- `SystemExit` raised in `anyio.to_thread.run_sync` propagates to the awaiting handler.
- Running `agent.analyst` with a scripted client and the real MCP subprocess inside a
  TestClient-started task works. `task.cancel()` while the model call is pending returns in about
  50 ms and leaves no `askdb mcp` process behind.
- `uvicorn.Server(Config(app, ...)).run(sockets=[sock])` serves on a socket we bound ourselves.
- With no `ANTHROPIC_*` variables, `anthropic.AsyncAnthropic()` constructs, and
  `api_key`, `auth_token` and `credentials` are all falsy. With `ANTHROPIC_API_KEY` set,
  `api_key` is truthy.
- `yaml.compose` marks are raw character indices into the str (CRLF and a leading BOM included).
  The splice algorithm in section 6 was prototyped and verified on the template, the shop file,
  null/`[]`/missing/flow/block sections, block scalars, trailing comments and CRLF. In every case
  `safe_load(new)` equals the expected data and the diff is only the intended line(s).

## 1. Decisions against the design

| Design | Decision | Why |
|---|---|---|
| SSE (`sse-starlette`) + hub subscriber queues + snapshot | **Replaced by polling.** Use `GET /api/projects/{id}` (sync) and `GET .../chat` (ask) every 1 s while `busy`. | It does the same job for one local user. Reloading the page restores state for free, it is trivially testable with TestClient (no infinite streams), and it drops a dependency and about 100 lines. |
| `sources.remove` deletes `repos/<dir>` | **Remove only the `project.yaml` entry.** The clone cache stays. | A web handler should not delete directories. A leftover cache is harmless, and re-adding the repo reuses it. |
| Global semaphore, 429 for SQL | **Cut.** | One local user; the 30 s timeout already bounds every query. |
| `cli review` rewritten on `review_data()` | **Cut.** `cli.py` review stays as it is. | Not needed for the GUI, and it would churn CLI output. |
| `Answer.error` | **Cut.** The web sets `entry.error` itself. | Nothing else would read it. |
| Progress stage `profile` | **Folded into `model`.** | Fewer events, same information. |
| Splice "insert at line start of `end_mark`" | **Changed.** Insert after the last content line instead (section 6). | `end_mark` sits after trailing comments and blank lines, so the new line would land under the *next* section's comment. It would be valid YAML but misleading. |
| `safe_dump` for appended joins | Add `sort_keys=False`. | Keeps `left, right, relationship, status` order. |
| Removing `[]` | Also remove the spaces just before it. | Otherwise `joins: ` keeps a trailing space. |
| Port | Bind the socket ourselves. If the port is taken, try the next 10, then fail with a Korean message. | One command must just work. |
| Ask during sync and sync during ask | Kept mutually exclusive. | Simple, and it avoids a warehouse swap in the middle of a question. |
| Single responsive layout | **New owner requirement: app mode and desktop mode with a toggle** (section 8). | Owner. `localStorage` is allowed for that one key only. |
| Asynchronous `finish()` | **Known limitation, accepted.** `finish()` runs `run_query`/`write_report` on the event loop, so other requests stall for that SQL (normally under 1 s). | Fixing it means restructuring the agent loop. Not for v1. |

Everything else in the design stands as amended below: the security model, the token cookie,
`flock`, sync as a subprocess, `mcp_session`/`ask_once`, `chart.js` extraction, metric
`rejected`, review splicing, and the screens.

## 2. Hard constraints

- No installs, no network in tests, nothing written outside the repo except under
  `/private/tmp/claude-501/s/394759611800/scratchpad` (use it for every manual run).
- New dependencies in `pyproject.toml` are only the already-installed `starlette>=1.0` and
  `uvicorn>=0.30`. **No `sse-starlette`.** No JS libraries, no CDN, no external fonts.
- The server binds **127.0.0.1 only**. There is no `--host` option, no `0.0.0.0`, no LAN mode,
  and none may be added for the phone-style mode: app mode is a layout, not network exposure.
- New files only: `askdb/web.py` (≤380 lines), `askdb/review.py` (≤170),
  `askdb/static/index.html`, `app.css`, `app.js` (≤600), `chart.js`, and `tests/test_web.py`
  (≤380). Edits: `agent.py`, `chart.py`, `model.py`, `ingest.py`, `sources.py`, `cli.py`,
  `pyproject.toml`, `README.md`. Do not touch `db.py`, `mcp_server.py` or `config.py`.
- Existing tests must not change, except as stated in step 1d. Run
  `.venv/bin/python -m pytest -q` after every step; it must be green before the next one starts.
- UI text and error messages are Korean, matching the existing tone. Code comments are in English.
- Total new and changed code is roughly ≤1500 lines including tests and static files.

## 3. Build order

1. Core hooks (step 1). Existing 63 tests stay green.
2. `review.py` and its unit tests.
3. `web.py`: guard, token, read endpoints, sources, SQL. Then the tests for those.
4. Sync job (subprocess, progress, cancel). Then its tests.
5. Chat. Then its tests.
6. Static UI, including both modes.
7. README section.
8. Definition of done: the real server, curl and browser checks (section 10).

---

## Step 1: Core hooks

### 1a. `model.sync(project, pull=True, strict=False, progress=None)`
- First thing after `project.load()`: open `project.root / "warehouse.duckdb.lock"` (create it,
  mode `a`), then `fcntl.flock(fd, LOCK_EX | LOCK_NB)`. On `BlockingIOError`, close it and raise
  `SystemExit("다른 sync 가 실행 중입니다.")`. Hold the lock until `sync` returns or raises
  (use `try/finally`; closing the file releases it). Never delete the lock file.
- `progress` is `Callable[[dict], None] | None`. Pass it into `load_sources`. Then call
  `progress({"stage": "model"})` before `create_model_views` and
  `progress({"stage": "swap"})` just before `os.replace`. Guard every call with `if progress:`.

### 1b. `ingest.load_sources(project, con, pull=True, progress=None)`
- `{"stage": "pull", "source": name, "i": k, "n": len(configured)}` before `sources.resolve`
  (k is 1-based).
- `{"stage": "load", "source": name, "done": d, "total": len(entries)}`. Send it after the include
  filter with `done=0`, then after every 25 files, then once at the end. `entries` is the list
  after the include filter.

### 1c. Metric `rejected`
In `check_overrides`, metrics accept the statuses `("reviewed", "draft", "rejected")`. A metric
with status `rejected` keeps its name for duplicate detection but is left out of the returned
`overrides["metrics"]`. It is therefore not inserted into `agents.metrics`, not counted in
`stats["metrics"]`, and not reported as a problem. The `sql 없음` check does not apply to it.
Update the `agents_schema.sql` comment only if you want to; there is no schema change.

### 1d. `sources.remove(project, name) -> dict`
Load the config. Find the entry whose `name == name`, or raise `SystemExit("없는 대상입니다: …")`.
Remove it, save, and return the removed entry. Do not delete files.

### 1e. `agent.py`
- `@asynccontextmanager async def mcp_session(project)` yields an initialised `ClientSession`.
  Move the code out of `analyst`, including the environment without `ANTHROPIC_*`.
- `async def ask_once(project, question, client, session, history, on_query=None) -> Answer`:
  ```
  mark = len(history)
  try:
      answer = await run_loop(project, question, client, session, history, on_query)
  except BaseException:
      del history[mark:]
      raise
  if len(history) > mark:
      history[mark:] = [user question, assistant digest(answer)]
  return answer
  ```
- `run_loop(..., on_query=None)` replaces `verbose`. Call `on_query(sql)` where it now prints.
  `analyst(project, questions, on_answer, verbose=False, keep_history=True)` keeps its
  signature. It passes `on_query` as a stderr printer when `verbose`, uses
  `async with mcp_session(project) as session`, and wraps `ask_once` in
  `except Exception as exc: answer = Answer(text=f"실행 오류: {describe_error(exc)}")`.
  CLI behaviour is unchanged.
- `Answer.chart: dict | None = None`. In `finish`, after `run_query`, set
  `answer.chart = chart_spec(answer.result, args.get("chart"))`, then call `write_report`.
  This stays inside the same `try`, because `chart_spec` raises `ValueError`.
- `def credentials_ready() -> bool`: construct `anthropic.AsyncAnthropic()` inside `try`
  (any exception means `False`) and return
  `bool(getattr(c, "api_key", None) or getattr(c, "auth_token", None) or getattr(c, "credentials", None))`.
  It makes no network call.

### 1f. `chart.py` / `askdb/static/chart.js`
- Move the drawing IIFE into `static/chart.js` as a top-level
  `function drawChart(root, tip, spec) { … }` with no other globals. The Python `"\\n"` becomes
  `"\n"` in the JS file. It must not contain `</script` or `__`.
- `write_report(project, question, answer)` drops the `chart` parameter and uses `answer.chart`.
  Update the single call in `finish`.
- `PAGE`'s script becomes
  `<script>__CHARTJS__\ndrawChart(document.getElementById("chart"), document.getElementById("tip"), __SPEC__);</script>`.
  `__CHARTJS__` is the file text, read with `resources.files("askdb").joinpath("static", "chart.js")`.
  It goes through the existing single-pass `re.sub`, so its contents are never re-scanned.
  `drawChart` returns immediately when `spec` is null.
- `pyproject.toml`: `package-data askdb = ["sql/*.sql", "static/*"]`.

### 1g. `cli.py`
- `sync --progress`: when set, call `sync(..., progress=emit)`, where `emit` prints
  `json.dumps(event, ensure_ascii=False)` with `flush=True`. At the end, print
  `{"stage": "done", "stats": stats}` as one line instead of the indented JSON.
- `web [workspace] [--port 8765] [--no-open]`: `workspace` uses `nargs="?"` with default
  `"projects"`. Add this subparser without the `project` positional, and dispatch it **before**
  `project = Project(args.project)` by calling `web.serve(Path(workspace), port, open_browser)`.

### Tests for step 1 (append to `tests/test_web.py` or `tests/test_askdb.py`)
- The progress callback receives `pull`, `load` (last one with `done == total`), `model` and
  `swap` in order, for a small folder project.
- While the test holds `flock` on `warehouse.duckdb.lock`, `sync` raises `SystemExit` and the
  existing warehouse bytes are unchanged.
- A metric with `status: rejected` is absent from `agents.metrics`, and `stats["problems"] == []`.
- `sources.remove` round-trips: add, then remove, gives the same `project.yaml` data.
- The report page contains `function drawChart` and the spec, and contains `</script>` exactly once.
- The existing tests pass unchanged, including the ones that call `analyst` and inspect `artifact`.

---

## Step 2: `askdb/review.py`

### 2a. `review_data(project) -> dict`
```
{warehouse: bool,
 overrides: {path, sha, editable, error},     # sha = sha256 hex of the file bytes ("" if missing)
 problems: [str],                             # agents.root section='problem'
 joins:   [{left, right, relationship, match_ratio, warehouse_status, file_status}],
 metrics: [{name, description, sql, file_status, warehouse_status, error}],
 tables:  [{table, grain, status, rows}],     # agents.tables status<>'reviewed', max 200
 skipped: {rows: [{source, path, reason}], truncated}}   # max 1000
```
- `left` and `right` are `"table.column"` strings.
- Every warehouse read uses `db.run_query` with an explicit `max_rows`. When the warehouse does
  not exist, the warehouse lists are empty and `warehouse` is false.
- `joins` holds every `agents.joins` row (inferred and reviewed). Then add each well-formed file
  entry (a dict with string `left`/`right` containing a `.`) whose unordered pair is not in the
  warehouse. That is typically `rejected`, or something added since the last sync. Those get
  `warehouse_status: null` and `relationship` from the file (default `many_to_one`).
  `file_status` is the matching file entry's `status` (default `reviewed` when the key is absent,
  as in `merge_joins`). It is `null` when the file has no entry. Match by
  `frozenset({left, right})`.
- `metrics`: when the file is parseable, list one item per file entry that has a string name,
  joined by name with `agents.metrics` for `warehouse_status` and `error`. When it is not
  parseable, use the warehouse rows with `file_status: null`.
- If the file does not parse, the top level is not a mapping, or `joins`/`metrics` is neither
  a list nor null, set `editable: false` and give `error` a Korean message.

### 2b. Edits
Two public functions, each returning the new sha. They raise `ReviewError(message, code, snippet=None)`,
which the web layer maps to HTTP 409 (`code` in `stale | not_editable | not_found | duplicate |
broken | verify_failed`):

- `set_join(project, left, right, status, sha)`. `status ∈ {reviewed, rejected}`.
- `set_metric(project, name, status, sha)`. `status ∈ {reviewed, rejected, draft}`.

Procedure for both:
1. Read the file with `open(path, encoding="utf-8", newline="")`, so CRLF is preserved. Compute
   sha256 over the raw bytes. If it differs from `sha`, fail with `stale`:
   "파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요." A missing file is `not_editable`.
2. Parse it with `safe_load` and `compose`. Check the editable conditions from 2a.
3. **Join:** collect the file items that are dicts with `left`/`right` whose unordered pair
   matches. More than one match fails with `duplicate` ("같은 조인이 여러 번 있습니다. 직접 편집하세요").
   One match means set its status. No match: the pair must exist in `agents.joins` (any status),
   otherwise `not_found`. Append
   `{"left": L, "right": R, "relationship": <from that warehouse row>, "status": status}`,
   with L/R in the warehouse row's orientation. Never trust a client-supplied relationship.
4. **Metric:** exactly one file item with `name == name`. Zero gives `not_found`; more than one
   gives `duplicate`. If `status == "reviewed"` and the warehouse row's status is `broken`, fail
   with `broken`: "오류가 있는 지표는 승인할 수 없습니다. SQL을 고친 뒤 동기화하세요."
5. Build `expected` as a deep copy of the parsed data with exactly that one change. For an
   append, a null or missing section becomes `[item]`. Splice the text (2c). If
   `safe_load(new) != expected`, fail with `verify_failed` and attach `snippet`: the one-line flow
   item or the `status: X` line for the user to paste. **Write nothing.**
6. Write atomically: `tempfile.mkstemp(dir=path.parent)`, write with `newline=""`, `os.chmod` to
   the original mode, then `os.replace`. Return the new sha.

### 2c. Splice algorithm (verified; implement exactly)
Helpers: `nl` is `"\r\n"` if the text contains it, else `"\n"`. `line_end(i)` is the index of the
line break at or after `i`, not counting a preceding `\r`, or `len(text)`. `section(root, key)`
returns the `(key_node, value_node)` of a top-level key.

`tail(node) -> (index, at_line_start)` gives the point just after a node's visible content:
- a scalar with style `|` or `>`: `(node.end_mark.index, True)`. Block scalars end at a line start.
- a non-empty block mapping: `tail(last value node)`.
- a non-empty block sequence: `tail(last item)`.
- otherwise: `(line_end(node.end_mark.index), False)`. This places the insertion after any
  same-line comment.

`insert_line(node, line)`: if `at_line_start`, insert `line + nl` at the index. Otherwise insert
`nl + line`.

Set status on item `i` of section `key`:
- The item has a `status` key: replace `text[v.start_mark.index:v.end_mark.index]` with the status.
- It is a flow mapping: insert `", status: X"` (just `"status: X"` if it is empty) at
  `item.end_mark.index - 1`, before the `}`.
- It is a block mapping: `insert_line(item, " " * first_key.start_mark.column + "status: X")`.
- Anything else (a scalar item, for example) fails with `verify_failed` and a snippet.

Append a join, `flow = safe_dump(item, default_flow_style=True, allow_unicode=True, width=10**9, sort_keys=False).strip()`:
- No `joins` key: append `nl` (only if the text is non-empty and does not end with a newline),
  then `"joins:" + nl + "  - " + flow + nl`.
- The value is null or an empty flow sequence: delete the value slice and the spaces just before
  it. Then insert `nl + "  - " + flow` at `line_end(key_node.end_mark.index)`, computed on the
  shortened text.
- A non-empty flow sequence: insert `", " + flow` at `seq.end_mark.index - 1`.
- A block sequence: `dash` is the indentation of the line holding `seq.value[0]`. Then call
  `insert_line(seq, " " * dash + "- " + flow)`.

### Tests for step 2 (unit, on `OVERRIDES_TEMPLATE`, `examples/shop/overrides.yml`, and inline strings)
- Every append case and every set-status case above. Each asserts `safe_load` equality and that
  `difflib.ndiff` shows exactly one changed line (set on an existing scalar or flow mapping) or
  exactly one added line (everything else). Every comment line survives.
- The status of the shop `metrics[0]` and the last metric (block mapping with a trailing comment
  and a block scalar). A block item without `status` and with a `sql: |` last value.
- The shop file converted to CRLF: the result still uses only CRLF.
- A sha mismatch gives `stale`. An unparseable file and a `joins: {}` file give `not_editable`,
  and the file is byte-identical afterwards. A forced verify failure (monkeypatch the splice to
  return garbage) writes nothing and carries a snippet.
- A join pair that is neither in the warehouse nor in the file gives `not_found`. Approving a
  broken metric gives `broken`.
- End to end with `sync`: after `set_metric(..., "rejected")` and a re-sync, the metric is gone
  from `agents.metrics`. After `set_join(..., "rejected")` on an inferred join and a re-sync,
  that join is gone from `agents.joins`.

---

## Step 3: `askdb/web.py`: app, guard, read endpoints

### 3a. `create_app(workspace: Path, port: int, token: str) -> Starlette`
The tests build the app with this. `serve()` wraps it.
- `workspace` is resolved and created with `mkdir(parents=True, exist_ok=True)` the first time a
  project is created, not at startup. If `workspace/project.yaml` exists, `serve` exits with
  "프로젝트 폴더가 아니라 그 상위 폴더(작업 공간)를 지정하세요."
- **Projects** are the immediate subdirectories that contain `project.yaml` and whose name
  matches `^[A-Za-z0-9가-힣_-]{1,64}$`. A project id from the URL is valid only if it matches
  the regex, `(ws / id).resolve().parent == ws.resolve()` (this rejects symlinks that point out),
  and `project.yaml` exists. Otherwise the response is 404. The browser never sends paths.
- **Hub** per project id, in memory: `busy: None | "sync" | "ask"`,
  `sync: {running, started_at, events (last 50), result, error, cancelled}`, `proc`,
  `history: list`, `entries: list` (last 30), `running: {id, question, queries} | None`, `task`.

### 3b. Guard (pure ASGI middleware wrapping the whole app, static files included)
Checks run in this order. Every failure is a JSON body `{"error", "code"}`.
1. `OPTIONS` gives 405, with no CORS headers. No CORS header is ever sent on any response.
2. `Host` must be exactly `127.0.0.1:<port>` or `localhost:<port>`, else 400 `bad_host`.
3. If `Origin` is present, it must be `http://127.0.0.1:<port>` or `http://localhost:<port>`,
   else 403 `bad_origin`.
4. If `Sec-Fetch-Site` is present, it must be `same-origin`. `none` is allowed only for `GET /`.
   Anything else gives 403 `cross_site`.
5. For any method other than GET/HEAD: `Origin` must be present (else 403), the media type must
   be `application/json` (else 415), and `Content-Length` must be present and ≤ 65536 (else 413).
   The client always sends a JSON body, `{}` for DELETE and cancel too.
6. `/api/*` requires the cookie `askdb_<port>`, compared with `hmac.compare_digest` against the
   token, else 401 `no_session`.

Response headers on every response (wrap `send`):
- `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- `Cross-Origin-Resource-Policy: same-origin`
- `X-Frame-Options: DENY`
- `Cache-Control: no-store` on `/api/*` and `/`

### 3c. Token
`serve()` creates `secrets.token_urlsafe(32)`. It is never written to disk or logged except in the
URL printed once.
- `GET /?token=T`: when T matches, set the cookie
  `askdb_<port>=T; HttpOnly; SameSite=Strict; Path=/` and return 303 to `/`. A wrong token gets
  403 with the plain Korean page.
- `GET /` with a valid cookie serves `static/index.html`. Without one it serves a tiny static
  HTML page, "터미널에 표시된 주소(토큰 포함)로 여세요.", with no script.
- `/static/*` uses `StaticFiles(directory=Path(__file__).parent / "static")`. It needs no cookie,
  because the files contain no data.

### 3d. Core-call wrapper
Every handler that calls core code goes through one helper. Blocking calls (`run_query`,
`sources.add`, `review_data`, `set_*`, `Project.init`) run via `anyio.to_thread.run_sync`. The
helper maps errors as follows:
- `SystemExit`, `QueryError`, `RuntimeError` give 400 `{error: str(exc)}`. **`SystemExit` must
  never reach uvicorn.**
- `ReviewError` gives 409 with `code` and `snippet`.
- A bad JSON body or a wrong field type gives 400 `bad_request`.
- Any other exception gives 500 `{error: "내부 오류: <type>"}`, with the traceback only on stderr.

### 3e. Endpoints (JSON; errors are `{"error": "<한국어>", "code": "..."}`)

| Method and path | Body | Result |
|---|---|---|
| `GET /api/status` | | `{workspace, ai: {ready: credentials_ready(), model: agent.MODEL}, projects: [{id, sources: n, synced_at, stale, busy}]}` |
| `POST /api/projects` | `{name}` | 201 `{id}`; 400 for a bad name; 409 `exists` |
| `GET /api/projects/{id}` | | `{id, root, overrides_path, mcp_hint, sources: [entry as in project.yaml], warehouse: {exists, synced_at, stale}, busy, sync}` |
| `POST /api/projects/{id}/sources` | `{type: "folder"\|"github", target, name?, include?: [str], exclude?: [str], verify?: bool}` | 201 `{source}` |
| `DELETE /api/projects/{id}/sources/{name}` | `{}` | `{removed}` |
| `POST /api/projects/{id}/sync` | `{pull: bool}` | 202; 409 `busy`; 400 when there are no sources ("대상을 먼저 추가하세요") |
| `POST /api/projects/{id}/sync/cancel` | `{}` | `{cancelled: bool}` |
| `GET /api/projects/{id}/review` | | `review_data` |
| `POST /api/projects/{id}/review/joins` | `{left, right, status, sha}` | `{sha}` |
| `POST /api/projects/{id}/review/metrics` | `{name, status, sha}` | `{sha}` |
| `POST /api/projects/{id}/sql` | `{sql}` | `{columns, rows, truncated}` (max_rows 500) |
| `GET /api/projects/{id}/chat` | | `{entries, running: {id, question, queries} \| null, busy}` |
| `POST /api/projects/{id}/chat` | `{question}` | 202 `{id}`; 409 `busy` / `no_warehouse` / `no_credentials` |
| `POST /api/projects/{id}/chat/cancel` | `{}` | `{cancelled: bool}` |
| `DELETE /api/projects/{id}/chat` | `{}` | `{}`; 409 while an ask is running |

- `synced_at` is the warehouse mtime as ISO local time, or null.
- `stale` is true when the warehouse exists and `project.yaml` or `overrides.yml` has a newer
  mtime.
- `mcp_hint` is `f"claude mcp add askdb -- {shlex.quote(sys.executable)} -m askdb mcp {shlex.quote(str(root))}"`.
- While `busy == "sync"`, adding or removing a source and both review edits return 409 `busy`.
  SQL, review reads and chat reads stay allowed.
- Limits: question 1..4000 characters after `strip()`, SQL 1..20000, include/exclude ≤ 50
  patterns of ≤ 200 characters each, name ≤ 64.

### 3f. Source targets (validated in `web.py` before calling `sources.add`)
- **Folder:** `p = Path(target).expanduser()`. It must be absolute (else "절대 경로를 입력하세요"),
  then `p = p.resolve()`, and it must be an existing directory. It is blocked when `p` is `/`,
  `p` is home or an ancestor of home, or `p` equals or is inside any of
  `~/.ssh ~/.aws ~/.gnupg ~/.config ~/Library /etc /System /Library /private/etc`. Resolve each
  blocked root before comparing (`/etc` resolves to `/private/etc` on macOS). Do **not** block
  `/private/var` or `/private/tmp`. Pass `str(p)`.
- **GitHub:** the target must match `sources.GITHUB`. Normalise it to
  `https://github.com/<owner>/<repo>`, or keep the `git@github.com:` form, before calling
  `sources.add`, so a bare `owner/repo` can never be read as a cwd-relative folder. The default
  for `verify` is true (`git ls-remote`, 30 s, run in a thread). Tests always send
  `verify: false`.

---

## Step 4: Sync job

- `POST /sync`: if busy, return 409. Otherwise set `busy = "sync"` and reset the `sync` state
  **synchronously in the handler, before any await**, then start a task.
- The task runs `asyncio.create_subprocess_exec(sys.executable, "-m", "askdb", "sync", str(root), "--progress", *(["--no-pull"] if not pull else []), stdout=PIPE, stderr=PIPE, start_new_session=True, env=<os.environ without ANTHROPIC_*>, limit=2**24)`.
  The large `limit` matters: the final stats line can exceed asyncio's 64 KB default line limit.
- It reads stdout line by line. A line that parses as a JSON object with `stage` is an event.
  `done` sets `result = stats`. Any other line becomes `{stage: "log", message: line[:500]}`.
  Keep the last 50 events. Drain stderr concurrently and keep only the last 4000 characters.
- On exit: `cancelled` wins. Otherwise return code 0 with a result means success. Anything else
  sets `error` to the last non-empty stderr lines (≤ 1500 characters), or
  "동기화가 실패했습니다 (코드 N)". The `finally` block sets `busy = None` and `proc = None`.
- **Cancel:** set `cancelled = True`, `os.killpg(proc.pid, SIGTERM)`, wait up to 5 s, then
  `SIGKILL`. Ignore `ProcessLookupError`. The old warehouse stays intact; the next sync removes
  any `.building` file.
- **Lifespan shutdown:** kill every running sync process group and cancel every ask task.

### Tests for step 4
Copy `examples/shop/data` into `tmp_path`. Create a project through `POST /api/projects`, add the
folder through the API, then:
- `POST /sync` gives 202. Poll `GET /api/projects/{id}` (0.1 s steps, ≤ 60 s) until `busy` is
  null. `sync.result.tables > 0`, the events include `load` and `swap`, and `warehouse.exists`
  is true.
- A second `POST /sync` while the first is running gives 409. Start one and immediately post
  again; the busy flag is set before the first handler returns.
- Cancel: start a sync with a monkeypatched command that sleeps (for example by patching the
  argv builder to `[sys.executable, "-c", "import time; time.sleep(30)"]`), cancel it, and assert
  `cancelled`, `busy` null, and the warehouse file unchanged (same bytes as before).
- A failing sync (no sources is checked earlier, so use a source folder deleted after adding)
  sets `error` containing the Korean `SystemExit` text.

---

## Step 5: Chat

- `POST /chat` checks, in order: the length, `busy` (409 `busy`), the warehouse exists (409
  `no_warehouse`), and `agent.credentials_ready()` called **through the module attribute** so
  tests can monkeypatch it (409 `no_credentials`, "Claude API 인증이 없습니다…"). Then it sets
  `busy = "ask"` and `running = {id: uuid4().hex[:8], question, queries: []}` before any await,
  and starts the task.
- The task builds `client = anthropic.AsyncAnthropic()` per question, looked up at call time so
  the existing monkeypatch pattern works. Then
  `async with agent.mcp_session(project) as s: answer = await agent.ask_once(project, q, client, s, hub.history, on_query=running["queries"].append)`.
- `entry = {id, question, at, text, assumptions, clarification, sql, result, chart, queries,
  tokens: {in, out}, artifact, error}`. `result` is cut to 500 rows (set `truncated` when cut).
  `artifact` is the path string; it is never served.
- `CancelledError` records an entry with `error: "중지했습니다."` and re-raises. Any other
  `Exception` records `error: describe_error(exc)`. The `finally` block clears `busy` and
  `running`. Keep 30 entries.
- `POST /chat/cancel` calls `task.cancel()` and awaits it for up to 10 s. `DELETE /chat` clears
  `history` and `entries`.

### Tests for step 5
- With `monkeypatch.setattr(agent, "credentials_ready", lambda: True)` and a scripted
  `anthropic.AsyncAnthropic` (copy the pattern from `test_agent_loop_over_real_mcp_server`): the
  entry has rows, a chart spec, the SQL and `queries` with 1 item. An answer text of
  `"<script>alert(1)</script>"` comes back as that exact JSON string.
- Without the patch and with `ANTHROPIC_*` deleted from the environment (monkeypatch), the ask
  gives 409 `no_credentials`. SQL still works in the same state.
- An ask during a sync gives 409 `busy`. Set `hub.busy` directly or use the sleeping-sync patch.
- Cancel while the scripted model sleeps: the entry error is `중지했습니다.`, `hub.history == []`
  afterwards, and a following ask works.

### Guard, path and SQL tests (step 3)
- Wrong `Host` gives 400. `Origin: http://evil.test` gives 403. `Origin: http://127.0.0.1:9999`
  (another port) gives 403. `Sec-Fetch-Site: cross-site` gives 403. A POST without `Origin`
  gives 403. A POST with `text/plain` gives 415. A body over 64 KB gives 413. No cookie on
  `/api/status` gives 401.
- A wrong token gives 403. The right token gives a 303 with `HttpOnly`, `SameSite=strict` and
  `Path=/`. The CSP, `nosniff` and `X-Frame-Options` headers are on `/`, `/static/app.js` and
  `/api/status`. `OPTIONS` gives 405 with no `Access-Control-*` header.
- The project ids `..`, `%2e%2e`, `a%2Fb`, a symlink inside the workspace pointing outside, and a
  directory without `project.yaml` all give 404 (or 400 for creation).
- Folder targets that are relative, missing, `~`, `/`, `~/.ssh` and `/etc` are rejected. A
  `tmp_path` folder is accepted.
- `owner/repo` is stored as `https://github.com/owner/repo.git` even when `./owner/repo` exists
  in the cwd (`monkeypatch.chdir`).
- Add then `DELETE` round-trips `project.yaml`.
- SQL: `SELECT 42` works. `DROP TABLE agents.root` gives 400 with "읽기 전용". 600 generated
  rows come back as 500 with `truncated`.
- **Static checks:**
  - `app.js` and `chart.js` contain none of `innerHTML`, `outerHTML`, `insertAdjacentHTML`,
    `document.write`, `eval(`, `new Function`, `setAttribute("style"`, `.cssText` or
    `sessionStorage`.
  - Every `localStorage` occurrence in `app.js` uses the single key `askdb.mode`.
  - `index.html` has no `<script>` without `src`, no `style=` attribute, no `<style>` and no
    `http://`/`https://`.
  - `app.css` has no `@import` and no `url(http`.

---

## Step 6: Static UI (`index.html`, `app.css`, `app.js`, `chart.js`)

Plain ES2020, no build step. `index.html` loads `/static/app.css`, `/static/chart.js` and
`/static/app.js` (deferred).

### Rendering rules (security)
- DOM is built only with a tiny `h(tag, attrs, ...children)` helper. It uses `createElement`,
  `textContent` and `setAttribute` (never for `style` or `on*`), and `addEventListener`.
- Answer text gets `white-space: pre-wrap`. No markdown and no auto-linking.
- Artifact paths are shown as text.
- Every fetch goes to a relative `/api/...` URL with
  `{headers: {"Content-Type": "application/json"}, body: JSON.stringify(x || {})}` for non-GET
  requests.
- A 401 shows a full-page message: "세션이 끝났습니다. 터미널에 표시된 주소로 다시 여세요."
- `localStorage` stores only `askdb.mode` (section 8). There is no key field anywhere, and
  nothing else is stored.

### Screens (one page; the four views are 대상 · 질문 · 검수 · SQL)
- **Header / sidebar:**
  - project picker, + 새 프로젝트, the four views;
  - the AI pill ("AI 연결됨" / "AI 인증 필요"), which opens a panel with the design's
    missing-credential text, `mcp_hint` in a copyable `<code>` block, and [다시 확인] to
    refetch status;
  - last sync time;
  - the mode toggle.
- **Stale banner:** "대상/정의가 바뀌었습니다. 동기화하면 반영됩니다. [동기화]".
- **대상:**
  - the source list (name, type, path or url, include/exclude, [제거] with `confirm()`);
  - the add form (폴더 | GitHub radio, target, name, include and exclude as comma-separated
    text, and for GitHub a "접근 확인" checkbox, on by default);
  - 동기화 [시작][중지] and "원격 갱신 건너뛰기";
  - progress: current stage, "소스 i/n", "파일 done/total" with a `<progress>` bar, and the
    last log lines;
  - result counts (테이블·문서·조인·지표·문제·제외), the problem list, and the skipped table
    (first 200 rows plus the total).
- **질문:**
  - the permanent line "질문과 조회 결과는 Claude API로 전송됩니다.";
  - the conversation (question, answer, 가정, 확인 요청), and while running, "쿼리 n개 실행 중"
    with a list that opens;
  - the input: Enter sends, Shift+Enter adds a newline, Enter is ignored while
    `event.isComposing`; [보내기][중지][새 대화];
  - the input is disabled, with the reason shown, when there is no warehouse, a sync is running,
    or AI is not ready;
  - the result panel for the selected answer: chart (`drawChart`), table, SQL with [복사] and
    [SQL 탭에서 열기], exploration queries, token counts, error.
- **검수:**
  - 정의 문제;
  - 추정 조인 (왼→오, 관계, 일치율, 웨어하우스 상태, 파일 결정, [승인][반려]);
  - 지표 (이름, 설명, SQL, 오류, [실행해 보기] → inline table, [승인][반려][초안]);
  - 검수 안 된 테이블 (read only);
  - the `overrides.yml` path.
  - A "다음 동기화에 반영" badge shows when `file_status` differs from `warehouse_status`.
  - Buttons are disabled with the error shown when `editable` is false. A 409 shows the
    message, plus the snippet in a `<pre>` when there is one.
  - Every edit sends the last `sha` and refetches review afterwards.
- **SQL:** a textarea, [실행] (Ctrl/Cmd+Enter), the result table or error, and the placeholder
  `SELECT * FROM agents.root ORDER BY ord`.
- **First run:** with no projects, show a name field and [만들기]. After a sync completes, show
  "질문하러 가기", or when AI is not ready, "검수·SQL은 지금 사용할 수 있습니다".
- **Polling:** every 1 s while `busy` (the project for sync, chat for ask). Stop when it goes
  idle, then refetch the project and review (after a sync) or chat (after an ask).
- **Requests:** a button is disabled while its own request is in flight.

### Visual
- System font stack `-apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif`.
- The `chart.py` colour tokens (`--bg --ink --ink2 --grid --s1..8`), light and dark via
  `prefers-color-scheme`.
- 15 px base, `font-variant-numeric: tabular-nums` in tables.
- Tables sit in scroll boxes with sticky headers.
- Focus rings are visible (`:focus-visible`).
- `#tip` and `.legend` styles are copied from the report so `drawChart` renders identically.

---

## Section 8: App mode and desktop mode (owner requirement)

One page and one codebase. The mode is an attribute: `<html data-mode="app|desktop">`. **All
mode-specific CSS is keyed on `[data-mode=…]`, not on media queries**, so a forced mode works at
any width. Media queries may still be used inside a mode for minor tweaks.

- **Choosing the mode:** `localStorage["askdb.mode"]` is `"app"`, `"desktop"`, or absent
  (automatic). In automatic mode the mode is `desktop` when
  `matchMedia("(min-width: 1024px)")` matches, else `app`, and it follows that query's `change`
  event. A forced mode ignores the width. Wrap `localStorage` access in `try` (it can throw);
  if it fails, treat the mode as automatic.
- **Toggle:** a visible three-way control "자동 · 앱 · 데스크톱" (radio buttons with labels,
  keyboard operable, `aria-pressed` or a checked state). In app mode it sits in the top bar; in
  desktop mode it sits at the bottom of the sidebar. Choosing 자동 removes the key.
- **App mode** (phone style):
  - one column, full width;
  - a fixed bottom tab bar with the four views (icon-free text labels are fine), with
    `padding-bottom: env(safe-area-inset-bottom)` and content padded so the bar never covers it;
  - a compact top bar (project picker, AI pill, mode toggle);
  - every interactive target is at least 44×44 px, and inputs are ≥16 px font (prevents iOS
    zoom);
  - under each answer, chart → table → SQL are stacked inline in the conversation. There is no
    side panel; tapping an answer expands or collapses its details;
  - review tables become stacked cards (one card per join or metric, with the buttons full
    width);
  - wide tables scroll horizontally inside their box, and the page itself never scrolls
    sideways.
- **Desktop mode:**
  - a left sidebar (≈220 px) with the project picker, the four views, the AI pill, last sync and
    the mode toggle;
  - the main area uses the width: on 질문, the conversation sits beside the result panel for the
    selected answer (about 2:3);
  - on 검수, the joins and metrics sit side by side when the main area is ≥1200 px, and stack
    otherwise;
  - on 대상, the source list sits beside the add form;
  - when desktop mode is forced on a narrow screen, `body` gets `min-width: 1100px` and the page
    scrolls horizontally. That is intended and better than a broken layout.
- The same DOM serves both modes. Do not build two renderers; CSS and one `mode` variable in
  `app.js` decide whether answer details render inline (app) or in the result panel (desktop).
  Switching modes re-renders the current view without refetching.
- `<meta name="viewport" content="width=device-width, initial-scale=1">` goes in `index.html`.
- **This is not network exposure.** The phone-style mode is for narrow windows on this machine.
  The server stays bound to 127.0.0.1, and the Host and Origin rules are unchanged.

---

## Step 7: README

Add a "웹 화면" section:
- `.venv/bin/askdb web` (workspace `projects/` by default, `--port`, `--no-open`);
- the browser opens at `127.0.0.1` with a one-time token, and it is local only;
- the 앱/데스크톱 toggle;
- no key is entered in the page;
- questions and results go to the Claude API;
- 검수 buttons edit `overrides.yml` lines in place and take effect after the next sync.

Keep it to 10–15 lines.

---

## 9. `serve(workspace, port=8765, open_browser=True)`
1. Validate the workspace (3a).
2. Bind a `socket.socket(AF_INET)` to `("127.0.0.1", p)` for `p` in `port..port+10`, taking the
   first one that binds, and call `listen(128)`. If none binds, exit with
   "포트 {port}~{port+10} 이 모두 사용 중입니다. --port 로 지정하세요."
3. Create the token and the app.
4. Print `askdb 웹: http://127.0.0.1:<p>/?token=<T>` and "종료: Ctrl+C".
5. If `open_browser` is set, call `webbrowser.open(url)`. The socket is already listening, so the
   request queues.
6. Run `uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on")).run(sockets=[sock])`.

---

## 10. Definition of done

1. `.venv/bin/python -m pytest -q` passes offline: the 63 existing tests plus the new ones, with
   no network. `-m live` is still deselected by default.
2. **Real server.** All files go under the scratchpad. Start
   `.venv/bin/askdb web /private/tmp/claude-501/s/394759611800/scratchpad/web-ws --port 8799 --no-open`
   in the background, with stdout going to a log file and `ANTHROPIC_*` unset. Read the token
   from the log, then run a curl script that checks:
   - `GET /` with no cookie returns the Korean "터미널에 표시된 주소" page. `GET /?token=<T>`
     gives 303 and `Set-Cookie`. A wrong token gives 403.
   - With the cookie: `Host: evil.test` gives 400. A POST with `Origin: http://evil.test` gives
     403. A POST without `Origin` gives 403. `/api/status` without the cookie gives 401.
   - Create project `shop`. Add the folder `<repo>/examples/shop/data`.
     Start a sync and poll `GET /api/projects/shop` until idle. `sync.result.tables >= 4` and
     there are no errors.
   - `GET review` returns joins and metrics. Approve or reject one inferred join and one metric.
     `diff` of `overrides.yml` before and after shows only the intended lines. Sync again; the
     project is no longer `stale` and the rejected join is gone.
   - `POST sql` with `SELECT count(*) FROM model.shop__orders` works.
     `POST chat` gives 409 `no_credentials`.
   - `/static/app.js` has the CSP header. `lsof -iTCP:8799 -sTCP:LISTEN` (or `netstat`) shows the
     listener on `127.0.0.1` only.
   - Stop the server with SIGINT; it exits cleanly with no orphan `askdb sync`/`mcp` process.
3. **Browser, both modes.** Use whatever browser tool the session offers (no installs). Open the
   tokenised URL, then check:
   - At **1440×900**, automatic mode is desktop: the left sidebar shows, and 질문 shows the
     conversation and the result panel side by side. Force **앱**: a single column and the
     bottom tab bar, with no horizontal page scroll. Reload: 앱 persists.
   - At **390×844**, automatic mode is app: the bottom tab bar is present, tap targets are
     ≥44 px (check one button's `getBoundingClientRect`), `document.documentElement.scrollWidth`
     is at most 390, and answer details render inline. Force **데스크톱**: the sidebar layout
     appears, with horizontal scrolling allowed. Choose **자동**: back to app, and
     `localStorage` has no `askdb.mode` key.
   - In both modes the 대상 list, sync progress and 검수 buttons work on the shop project.
   - The console has **no CSP violations and no errors**, and the network log shows only
     `127.0.0.1:8799` requests.
   - `Object.keys(localStorage)` is either empty or exactly `["askdb.mode"]`.
   - Take a screenshot at each of the four states (390 auto, 390 forced desktop, 1440 auto,
     1440 forced app) and keep them in the scratchpad.
   - If no browser tool is available, say so explicitly in the report. Do not claim this step.
4. A chat with real credentials is **not** required (none here). The scripted-model tests cover
   it.
5. **Report back:**
   - lines changed per file;
   - the curl transcript summary;
   - the screenshot paths;
   - anything in this order you could not follow, and why.
