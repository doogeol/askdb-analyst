# Work order: next iteration (supervisor, 2026-12-11)

Input: docs/design-next.md (designer review). Every defect below was reproduced against the
current code before this order was written (scripts outside the repo). Implement exactly this;
where this order and the design summary differ, this order wins.

## Hard constraints

- No new dependencies, no package installs, no network in the default test run. Stdlib + what
  pyproject already lists. (pdf support is therefore NOT in this iteration; see "Rejected".)
- Still one warehouse, one MCP tool (`run_sql`), no new modules. Edit only: askdb/ingest.py,
  askdb/sources.py, askdb/config.py, askdb/model.py, askdb/db.py, askdb/mcp_server.py,
  askdb/agent.py, askdb/cli.py, askdb/sql/agents_schema.sql (comment only), pyproject.toml,
  README.md, tests/. No new tables in the `agents` schema.
- User-facing messages stay Korean, in the existing tone. Code comments English.
- Names of existing tables/columns do not change when there is no collision (the shop example
  and all current tests keep their table names).
- Run `.venv/bin/python -m pytest -q` after every step; all tests must pass before the next step.
  Existing tests may only be changed where this order says so.
- Prefer the smallest code. Rough budget: the whole change should add well under 500 lines
  including tests. If a step balloons, stop and report rather than inventing design.

## Implementation order

1 secrets -> 2 result/history budget -> 4 isolation + problems list -> 3 naming + override
validation -> 5 encodings -> 6 include / max_tables -> 7 SDK errors + live test -> 8 docx/pptx
-> README. (4 before 3 because 3 reuses the `problems` list introduced in 4.)

---

## 1. Secrets: redact values, scan table cells, precise column names

Files: askdb/ingest.py, askdb/config.py (none), tests.

### 1a. One pattern list usable by both Python `re` and DuckDB (RE2)

Replace `SECRET_TEXT` with `SECRET_PATTERNS: list[tuple[str, str]]` (pattern, replacement).
These exact patterns were verified to give identical output in Python `re.sub` and DuckDB
`regexp_replace(..., 'g')` (no lookbehind, no backreferences inside patterns):

```python
SECRET_PATTERNS = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)",
     "[REDACTED]"),
    (r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}"
     r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,})", "[REDACTED]"),
    (r"(?i)([a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+@", r"\1[REDACTED]@"),
    (r"(?i)(\b[a-z0-9_]*(?:(?:passw(?:or)?d|pwd|secret|api_?key|access_?key|private_?key)"
     r"[a-z0-9_]*|token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{4,}", r"\1[REDACTED]"),
]
```

Required behaviour (all verified with the patterns above):
`DB_PASSWORD="hunter2hunter"` -> `DB_PASSWORD="[REDACTED]"`; `SECRET_KEY='…'`,
`AWS_SECRET_ACCESS_KEY="…"`, `password: hunter2hunter` (unquoted YAML), `{"password": "…"}`,
`access_token=…`, `GITHUB_TOKEN=…` are redacted (key kept, value replaced);
`postgres://admin:s3cretpw@db/app` -> `postgres://admin:[REDACTED]@db/app`; private key blocks
(also an unterminated BEGIN) are replaced whole. NOT redacted: `max_tokens = 16000`,
`token_count: 1234567`, `tokens: 12345`, `password: str`, `if password == "x":`,
`https://example.com/a@b`, `user@example.com`.
Known accepted false positive: `password = os.environ["X"]` -> `password = [REDACTED]"X"]`.

Helper `redact(text) -> tuple[str, list[int]]`: for each pattern, collect 1-based line numbers of
matches in the text *before* that pattern's substitution (`text.count("\n", 0, m.start()) + 1`),
then `re.sub`. Return redacted text and sorted unique line numbers.

### 1b. Documents: redact in place instead of dropping the body

In `Loader.text` (and the shared document path used by step 8): compute `has_private_key` from
the original body as now, insert the `docs.files` row as now (bytes, lines, sha256 of the original
file), then `body, lines = redact(body)` and chunk the redacted body. If `lines`, append to
`skipped`: `{"source", "path": f"{rel}:{','.join(map(str, lines[:20]))}", "reason": f"비밀값 가림 {len(lines)}줄"}`.
Remove the "비밀값 의심: 본문 미적재" branch.

### 1c. Table cells

In `Loader.register`, after column dropping, scan the raw table:
- VARCHAR columns: one `SELECT count(*) FILTER (WHERE regexp_matches(c, p1) OR …)` per column,
  all columns in a single SELECT. For each column with hits:
  `UPDATE raw.t SET c = regexp_replace(regexp_replace(c, p1, r1, 'g'), …) WHERE <any match>`,
  and append skipped `{"path": f"{origin}:{column}", "reason": f"비밀값 가림 {n}칸"}`.
  Build the SQL with `lit()` for patterns and replacements (single quotes doubled).
- STRUCT / LIST / MAP / JSON columns (anything not numeric, boolean, date/time, BLOB, VARCHAR):
  test `regexp_matches(c::VARCHAR, …)`; if any row matches, DROP the column, reason
  `"비밀값 포함 중첩 컬럼 제외"`. (No in-place editing inside nested values.)
- Applies to every raw table, including sqlite, xlsx and git_commits (all go through `register`).

### 1d. Column names by segment

Replace `SECRET_COLUMN` regex with `sensitive_column(name: str) -> bool`:
- Korean: true if the name contains any of `비밀번호`, `주민번호`, `주민등록번호`.
- Segments: `re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()`, split on `[^a-z0-9]+`, drop empties.
- True if any segment in `{password, passwd, pwd, passphrase, secret, ssn, rrn, apikey,
  accesskey, privatekey, jumin}`; or the last segment is `token`; or any adjacent pair is
  `api key`, `access key`, `private key`, `secret key`, `resident registration`.
- Must drop: password_hash, userPassword, api_key, apiKey, ApiKey, access_token, refreshToken,
  client_secret, ssn, 비밀번호. Must keep: token_count, tokens, businessname, president,
  passenger, keyboard, secretary, lesson.

### 1e. Per-source overrides

Source entries in project.yaml may have `keep_columns: [glob]` and `drop_columns: [glob]`.
A pattern matches a column if `fnmatch(column.lower(), p.lower())` or
`fnmatch(f"{raw_table}.{column}".lower(), p.lower())` (raw_table e.g. `shop__users`).
Drop if (sensitive and not kept) or drop-matched; drop wins over keep. Reasons:
`"민감 컬럼 제외"` (automatic) / `"drop_columns 로 제외"`. keep_columns does not disable cell
redaction. `load_sources` hands each source's lists to the Loader (e.g. `loader.rules[name]`).

### Tests (step 1)
- Change `test_secrets_and_symlinks_are_left_out`: leak.py now HAS chunks; assert content contains
  `[REDACTED]` and not `abcdefgh12345678`; agents.skipped has a row with path `leak.py:1`.
- New fixture data in the module fixture: `conf.yml` with the postgres URL and unquoted
  `password:`; a CSV `accounts.csv` with columns `id,token_count,businessname,note` where one
  `note` is `DB_PASSWORD=hunter2hunter`. Assert: all three columns survive, the note cell reads
  `DB_PASSWORD=[REDACTED]`, conf.yml chunks contain neither secret.
- Unit test parametrized over the redact/keep strings of 1a, asserting Python `redact()` and the
  DuckDB SQL expression give the same result (use an in-memory duckdb connection).
- Unit test of `sensitive_column` over the 1d lists.
- keep/drop, one small sync test: folder with one CSV `id,password_hint,email`;
  `keep_columns: [password_hint]`, `drop_columns: [email]` -> columns `id, password_hint`.

---

## 2. Bounded tool results and chat history

Files: askdb/db.py, askdb/mcp_server.py, askdb/agent.py, tests.

Measured: one `run_sql` result can be 20 MB today (5000 rows x 2000-char cells).

- db.py: `run_query(..., max_bytes: int | None = None)`. When set, add rows (after `clean`)
  while the running total of `len(json.dumps(row, ensure_ascii=False))` stays <= max_bytes; on
  stopping early set `truncated=True` and add key `"note": f"결과가 {max_bytes // 1000}KB를 넘어 {n}행만 반환했습니다. 집계하거나 컬럼·행을 줄이세요."`.
  If even the first row is too large return 0 rows with that note. Default None keeps every
  other caller unchanged (evals compare up to 5000 rows; the report re-run in `finish` stays as is).
- db.py `LOCKED`: add `"max_temp_directory_size": "2GB"` (verified accepted by duckdb 2.0.1 as a
  connect config).
- mcp_server.py: `MAX_TOOL_ROWS = 1000`, `MAX_TOOL_BYTES = 60_000`; call
  `run_query(warehouse, sql, min(max_rows, MAX_TOOL_ROWS), max_bytes=MAX_TOOL_BYTES)`. Docstring:
  mention max_rows <= 1000 and the size cap.
- agent.py `analyst`: after each successful `run_loop`, replace `history[mark:]` with exactly
  `[{"role": "user", "content": question}, {"role": "assistant", "content": digest}]`, where
  digest = answer text + (`\n가정: …` if any) + (`\n확인 요청: …` if clarification) +
  (`\nSQL:\n{answer.sql}` if any). Never empty: fall back to `"(답 없음)"`. Tool calls and tool
  results of earlier questions are not carried. Error path unchanged (`del history[mark:]`).
  With `keep_history=False` nothing changes.

### Tests (step 2)
- `run_query(..., "SELECT repeat('x', 1500) AS a FROM range(1000)", max_rows=1000, max_bytes=60_000)`:
  `truncated` is True, `note` present, `len(json.dumps(result)) < 62_000`.
- Same query without max_bytes returns 1000 rows (unchanged behaviour).
- `current_setting('max_temp_directory_size')` via run_query is not the default (starts with `1.8`).
- Extend the scripted-model test (or add one) with two questions: the first `messages` sent for
  question 2 has length 3 (q1, digest, q2), the digest is a string containing the SQL, and no
  `tool_result` appears in it.

---

## 4. One bad object must not abort sync (+ the problems list)

Files: askdb/ingest.py, askdb/model.py, askdb/sources.py, askdb/cli.py, schema comment, tests.

Reproduced: a missing folder source, a user view that fails at runtime
(`CREATE VIEW model.bad AS SELECT 'abc'::INTEGER AS x` -> ConversionException in `profile`), and
`add data/sales` silently registered `https://github.com/data/sales.git`.

### 4a. Sources
`load_sources`: wrap only `sources.resolve(...)` per source in `try/except Exception`. On failure
append skipped `{"source": name, "path": "(소스 전체)", "reason": f"소스 실패: {exc}"[:250]}` and
record the name in `loader.failed_sources`; continue. If every configured source failed, raise
`SystemExit("모든 소스 적재에 실패했습니다: " + "; ".join(...))` (the old warehouse is kept because
sync's existing cleanup deletes the building file).

### 4b. Model objects
`profile`: wrap each table in try/except `duckdb.Error`; on failure record
`f"{table}: {first line of error}"[:300]`, run `DROP VIEW IF EXISTS` on it (ignore errors), and
leave it out of the result. Return the failures alongside the profiles (e.g. `profile(con) ->
tuple[dict, list[str]]`).

### 4c. Problems list
In `model.py` collect one list `problems: list[str]` = user model errors (`run_user_models`) +
profile failures + failed sources (`"소스 실패: <name>"`) + override problems (step 3). Write each
as an `agents.root` row with section `problem` (replacing the current "모델 실행 실패" warnings;
the "적재하지 않은 항목 N건" warning stays). Update the section comment in agents_schema.sql to
`overview | how_to | rule | warning | problem`. Add one `how_to`/`warning` line telling the agent
that `problem` rows name definitions that are broken and must not be used.
`sync` returns `stats["problems"]` (list) and keeps `stats["model_errors"]`.

### 4d. `sync --strict`
`sync(project, pull=True, strict=False)`. With strict and non-empty problems: do not replace the
existing warehouse (delete the building file) and `raise SystemExit` listing the problems.
CLI: `askdb sync --strict`. Without strict, behaviour is the same as now plus the problem rows.

### 4e. `review`
Add a first section `"정의 문제"`: `SELECT content FROM agents.root WHERE section='problem' ORDER BY ord`.

### 4f. `add` target validation (sources.py, cli.py)
`add(project, target, name=None, exclude=None, include=None, verify=True)`:
- If `Path(target).expanduser()` exists but is not a directory -> SystemExit "폴더가 아닙니다".
- If not a directory and the target is not an explicit GitHub URL (`https://github.com/…` or
  `git@github.com:…`): if it starts with `/`, `.`, `~`, or its first path component is an
  existing local directory (`Path(target.split("/")[0]).is_dir()`), raise SystemExit
  `f"폴더가 없습니다: {target}  (GitHub 저장소라면 https://github.com/owner/repo 형식으로 적으세요)"`.
- For GitHub targets, when `verify`: `git(["ls-remote", "--exit-code", "--", url, "HEAD"], timeout=30)`;
  on RuntimeError raise SystemExit `"저장소에 접근할 수 없습니다: … (확인 없이 추가하려면 --no-verify)"`.
  Add a `timeout` parameter to `sources.git` (default stays 600).
- CLI `add`: `--no-verify` (and `--include`, see step 6).

### Tests (step 4)
- Project with the shop folder plus a folder source pointing to a nonexistent path: sync succeeds,
  shop tables exist, agents.skipped has the `(소스 전체)` row, agents.root has a `problem` row.
- Only the nonexistent source: sync raises SystemExit; a previously synced warehouse file is unchanged.
- `semantic/models/bad.sql` with the failing view above: sync succeeds, `model.bad` absent from
  agents.tables and from information_schema, `stats["model_errors"]` or problems names it.
  (Use a separate small project; the module fixture must keep zero problems.)
- `--strict`: with the bad view, `sync(p, strict=True)` raises SystemExit and the old warehouse
  still answers queries.
- add: in a tmp cwd (`monkeypatch.chdir`) with an existing `data/` dir, `sources.add(p, "data/sales")`
  raises SystemExit and project.yaml is unchanged. With `monkeypatch.setattr(sources, "git", failing)`,
  `add(p, "owner/repo")` raises SystemExit; with `verify=False` it registers and `git` is not called.

---

## 3. Reviewed definitions must not silently re-point

Files: askdb/ingest.py, askdb/config.py, askdb/model.py, tests.

Reproduced: with `orders.json` only, `model.s__orders` is the JSON; after adding `orders.csv` the
same name is the CSV. Typo keys in overrides are ignored; a join to `model.nope` is inserted as
reviewed; a metric without `sql` aborts sync with KeyError.

### 3a. Names that do not depend on walk order
In `load_sources`, materialize `entries = list(walk(root, exclude))` per source. Among entries
without a skip reason whose extension is a data extension (CSV, JSON, SQLite, `.parquet`,
`.xlsx`), count `slug(rel.rsplit(".", 1)[0])`. Every stem with count > 1 is ambiguous: ALL its
members use the full relative path including the extension as the name base
(`orders.csv` -> `s__orders_csv`, `orders.json` -> `s__orders_json`; for sqlite/xlsx the same
base is the prefix before `__<table>`). Pass the ambiguous set to `Loader.file` (argument or
per-source attribute). Non-colliding names are unchanged. The numeric counter in `Loader.name`
stays only as a last-resort fallback for slug clashes (e.g. `a-1.csv` vs `a_1.csv`); leave it.
Note: a JSON that later turns out to be a document still counts toward ambiguity; accepted.

### 3b. Override validation
`config.load_overrides`: unknown top-level keys and wrong container types (e.g. `tables` not a
mapping, `joins` not a list) become entries of a returned `"problems"` list and the bad section
is treated as empty. Invalid YAML -> `SystemExit(f"overrides.yml 형식 오류: {exc}")`.

In model.py, a function `check_overrides(overrides, profiles) -> list[str]` plus the merge/insert
code use it as follows (messages short, Korean, each prefixed with the YAML location, e.g.
`"tables.model.s__ordrs: 없는 테이블"`):
- tables: key must be in profiles; allowed fields `description, grain, refresh, status`;
  status in `reviewed, draft`.
- columns: key `model.t.c` -> table in profiles and column in its columns; fields
  `description, allowed_values, status`; same statuses.
- joins: item must be a mapping with `left` and `right` of the form `<schema>.<table>.<column>`
  that exist in profiles; `relationship` in `many_to_one, one_to_one, one_to_many, many_to_many`;
  status in `reviewed, draft, rejected`. Invalid items are reported and NOT merged (a rejected
  join that names a missing table is reported and ignored).
- metrics: missing `name` -> report, skip. Duplicate name -> report, skip the later one (today it
  would violate the primary key and abort). Missing/empty `sql` -> inserted with `sql=''`,
  status `broken`, error `"sql 없음"` (counts in broken_metrics). Fields
  `name, description, sql, status`; status in `reviewed, draft`.
- rules: list of strings; anything else reported and skipped.
Unknown fields and bad statuses are reported; the entry is still used with unknown fields ignored
and a bad status treated as `draft` (never as reviewed).
All these messages go into the problems list of step 4c.

### Tests (step 3)
- Folder with `orders.json`: `model.s__orders` exists. Add `orders.csv`, sync: `model.s__orders`
  no longer exists, `model.s__orders_csv` and `model.s__orders_json` hold the right rows, and an
  override `tables: {model.s__orders: {status: reviewed}}` shows up as a `problem` row.
- One overrides file containing: typo table key, unknown field (`staus`), join to `model.nope.id`,
  metric without sql, duplicate metric name, unknown top-level key. Sync succeeds; each yields a
  problem row; agents.joins has no `model.nope` row; the metric without sql has status `broken`.
- Module fixture (shop): `stats["problems"] == []` (add to the fixture's assertion).

---

## 5. Encodings: CP949 and UTF-16

Files: askdb/ingest.py, tests. Verified with duckdb 2.0.1: UTF-8 BOM CSV already loads; CP949 and
UTF-16 CSV fail with "CSV Error on Line: 1"; CP949 text becomes U+FFFD mojibake today.

- `decode_text(raw: bytes) -> tuple[str, str | None]` (text, note): UTF-8 BOM -> `utf-8-sig`;
  `FF FE`/`FE FF` BOM -> `utf-16`; else strict `utf-8`; else strict `cp949`; else
  `utf-8` with `errors="replace"` and note `"인코딩 불명: 일부 문자 깨짐"` (loaded, note recorded in
  skipped). In `Loader.text` the BOM check happens BEFORE the NUL-byte binary check (UTF-16 has NULs).
- CSV: first try `read_csv` as today. On `duckdb.Error`: if the file starts with a UTF-16 BOM or
  is not valid UTF-8 (check with an incremental decoder over 1 MB chunks; no full read into
  memory), stream-transcode to `self.tmp / "transcoded.csv"` with `codecs`/`open(encoding=…)`
  (`utf-16` for BOM files, otherwise strict `cp949`) and retry once via `from_query`. If the file
  is valid UTF-8, or the transcode raises UnicodeDecodeError, record the ORIGINAL DuckDB error as
  today. Only CSV/TSV get this path.

### Tests (step 5)
- Fixture additions: `k.csv` = `"이름,금액\n김철수,100\n"` in cp949, `u16.csv` same in `utf-16`,
  `메모.txt` in cp949 containing `환불 규정`. Assert both tables load with column `이름` and value
  `김철수`; `docs.search('환불 규정')` or a `LIKE` on docs.chunks finds the cp949 document text
  correctly. Keep `test_korean_document_search` passing (adjust only if the new file outranks
  policy.md; prefer naming the new text so it does not).

---

## 6. Many files per source: include globs and max_tables

Files: askdb/ingest.py, askdb/sources.py, askdb/cli.py, askdb/model.py, tests.

- Source key `include: [glob]` (same matching as `exclude`: against rel path or file name). If
  set, files matching no include pattern are not loaded and not listed individually; one skipped
  row per source: `{"path": "(include)", "reason": f"include 에 맞지 않아 제외: {n}개"}`. Exclude
  and secret-file rules still apply to included files. CLI `add --include` (repeatable).
- Source key `max_tables` (default 200). Count tables created per source. In `from_query` and at
  the top of `from_rows` (before writing the ndjson), if the source already has `max_tables`
  tables, skip with reason `f"테이블 수 제한 초과(max_tables={n})"`. Documents are not limited.
- agents.root: if any table is reviewed, add an `overview` row
  `"검수된 테이블: a, b, …"` (first 50 names). Add a `how_to` row: tables are many -> search with
  `SELECT table_name, description FROM agents.tables WHERE table_name ILIKE '%키워드%'`; and note
  `run_sql` returns at most 1000 rows.

### Tests (step 6)
- Folder with 5 small JSON-array files and `max_tables: 3` -> 3 tables, 2 skipped rows with the
  limit reason. Folder with `a.csv`, `b.csv`, `notes.md` and `include: ["a.*"]` -> only `a` loaded,
  one `(include)` row with count 2.
- Shop fixture: agents.root contains the reviewed-tables row listing `model.shop__orders`.

---

## 7. Typed SDK errors and an opt-in live test

Files: askdb/agent.py, pyproject.toml, tests/test_live.py.

Verified: anthropic 2.20.0 accepts `output_config`, `cache_control`, `betas`, `fallbacks` on
`beta.messages.create`; missing credentials raise `TypeError("Could not resolve authentication
method…")`, not an `anthropic` error class.

- agent.py `analyst`: replace the string-matching hint with typed handling, in this order:
  `anthropic.AuthenticationError`/`PermissionDeniedError` or `TypeError` whose message contains
  `"authentication method"` -> existing auth hint; `anthropic.RateLimitError` -> "요청 한도 초과,
  잠시 후 다시 시도하세요"; `anthropic.APIConnectionError` (includes timeout) -> "API 에 연결할 수
  없습니다"; `anthropic.APIStatusError` -> include `status_code`; any other Exception -> as today.
  All still produce an `Answer` and keep the loop alive. Import anthropic inside the function as now.
- pyproject: `[tool.pytest.ini_options]` with `markers = ["live: calls the real Claude API"]` and
  `addopts = "-m 'not live'"` so a plain run never calls the API (later `-m live` overrides it).
- tests/test_live.py, marked `live`: skip unless `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is
  set. Build the shop project (same as the main fixture, minimal), ask one question
  ("2026년 11월 매출은?"), assert no `실행 오류` in the text, `answer.sql` set, and `155000` appears
  in `answer.result["rows"]`. Do not run it yourself (no network); just make sure
  `pytest -m live` collects it and skips without credentials.

---

## 8. docx / pptx text (stdlib only)

Files: askdb/ingest.py, tests.

- Extensions `.docx`, `.pptx`, file size <= 50 MB. Open with `zipfile`. Members read: docx
  `word/document.xml`; pptx `ppt/slides/slide<N>.xml` sorted by N numerically. Zip-bomb guard:
  sum of `ZipInfo.file_size` of the members read must be <= 50 MB, else skip with reason
  `"압축 해제 크기 초과"`; `BadZipFile` -> normal per-file failure.
- Text: regex only (no XML parser): docx -> insert `\n` at `</w:p>`, strip tags, `html.unescape`;
  pptx -> per slide `## 슬라이드 N` then the `<a:t>` texts, newline at `</a:p>`. Cap at `MAX_TEXT`
  characters.
- Feed into the same document path as `text()` (docs.files with the real ext/size/sha, redaction,
  chunks). Refactor `text()` into "read+decode" and a shared "store document" helper; do not
  duplicate the chunker.

### Tests (step 8)
- Build a minimal docx and pptx in the test with `zipfile` (just the needed XML members) containing
  Korean text and one `password: hunter2hunter`; assert searchable text and redaction. A zip whose
  declared member size exceeds the cap is skipped with the reason.

---

## README

Update the source/config and safety sections briefly: `include`, `exclude`, `max_tables`,
`keep_columns`, `drop_columns` keys; redaction instead of dropping documents (still pattern-based,
not complete); `sync --strict`; `add --no-verify`; `pytest -m live`. No new docs files.

## Not in this iteration

pdf (needs pypdf, cannot be installed or tested here: next iteration as an optional extra),
embeddings, dbt, incremental sync, .gitignore handling, auto-union of partitions, web UI/Slack.

## Definition of done

All existing tests (as amended above) and the new tests pass with `.venv/bin/python -m pytest -q`;
`.venv/bin/python -m pytest -q -m live` collects the live test and skips it without credentials;
`askdb sync projects/shop` (if that project is set up) reports `problems: []`. Report back the
diff size per file and anything in this order you could not follow.
