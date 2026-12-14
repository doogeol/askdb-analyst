# askdb 0.8 design: connectors, skills, askdb as a tool server, tool registry and gateway (designer, 2026-12-12)

Base: branch `v07` once 0.7.0 and addendum B are released. Nothing here changes how a plain
question is sent: a project with no connector, no enabled skill and tools off must produce the 0.7 prompt and the 0.7 OpenCode layer byte for byte (pinned by
`test_scope.py`, `test_backends.py`).

Marks: **[verified]** = read in the code today; **[unverified]** = reasoned, or a remote API
detail written from memory; each is checked in the named QA step against the real system with a
read-only account. Earlier designs are cited as `v07 §n`, `v07b §n`, `site §n`.

Phases, each shippable: **A** connector framework, secrets, Jira, Confluence, signed-in websites ·
**B** GitHub issues/PRs, mail files (personal mailbox) · **C** skills · **D** askdb as a tool
server · **E** tool registry, gateway and the built-in adapter (off) · **F** external tool servers
through the gateway (off, last).

## 0. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | A connector is a **source that syncs into the warehouse**, not a live tool. It writes ordinary files (CSV tables, Markdown texts) into its cache; the existing ingest loads them. | Works in text mode, offline, with SQL, redaction, categories, wiki and citations unchanged; the remote system is touched only during sync. |
| D2 | Remote access is **GET only by construction**: the one HTTP client (`connectors/http.py`) has no method argument. No OAuth flow, no GraphQL, no SOAP (all need POST). | "Strictly read only" must not depend on each connector being careful. |
| D3 | Credentials live only in a per-user **vault** file (0600) or an environment variable; `project.yaml` holds an opaque reference. Each vault item is **bound to one origin** and is never sent elsewhere. | A `project.yaml` from someone else cannot aim a token at another host. |
| D4 | A scope is **mandatory** (projects, spaces, repositories, mail folder + date). There is no "everything". Restricted items are skipped by default. | Permission loss (§1.9). |
| D5 | Connector cache = one SQLite file of normalised records + an exported folder. Not in backups, not committed. | Transactional, resumable, no 50 000 small files on Windows. |
| D6 | Mail starts as **mail files of one person's own mailbox** (`.eml`, `.mbox`, `.msg`). Mailbox REST, shared mailboxes and `.pst` are not built. Outlook COM is rejected. | Owner decision 2026-12-12; §2.2. |
| D7 | A personal-mail source makes the project **개인 프로젝트** (explicit choice), is searched only when scoped, never enters the wiki, and is **left out of backups and exports by default**, always with a visible count. | Most privacy-sensitive source. |
| D8 | Skills are files in `<project>/skills/`, selected by word overlap (no model call), injected as a note. | Works in text mode; costs no latency. |
| D9 | **One tool registry, one gateway.** A CLI template, an HTTP endpoint and an external tool server are all registered tools with a risk label; the model reaches them only through askdb's own tool server. `read` tools run when called; `write`/`dangerous` tools only become a card that a person clicks. | Owner direction 2026-12-12: an in-house tool is plugged in, not special-cased. One approval, audit and log path. |
| D10 | The registry is a file in the user's config folder and ships **absent = off**. The guided form saves **drafts** only; `allowed: true` is set by hand in the file. External servers are never attached to OpenCode: the "other servers off" rule is unchanged. | First feature that changes things. No browser-only path from a web flaw to a new command. |
| D11 | `github.com` can never be the target of anything but a connector GET or a read-only git command; the tool registry refuses it for every method. | Company rule. |
| D12 | System names (Jira, Confluence, GitHub) appear as plain words where the user must choose one, as "GitHub" does in 0.7 **[verified `sources.js` `KINDS`]**. No logos, no brand colours, no model brand. | "No vendor branding". |

Storage map (new):

```
<config>/vault.json             0600, dir 0700. Secrets. Never in a project, backup, log, chat, warehouse.
<config>/tools.yml              0600. Tool registry + master switch (§5). Absent = off.
<config>/audit.jsonl            0600, append-only, hash-chained. Every tool call.
<project>/connectors/.gitignore "*"      connectors/<dir>/state.db · connectors/<dir>/out/…
<project>/skills/<id>/SKILL.md  Git-managed, in backups. Optional ref/*.md|txt
<project>/local/privacy.json    {"version":1,"private":bool}
<project>/local/tools.json      {"use": [tool names]} · local/tools/r<stamp>.log (redacted run logs)
```

`<config>` = `osdep.config_home()` or `ASKDB_CONFIG_DIR`, where `settings.json` already is
**[verified]**. On Windows the 0600 mode does not exist; the file relies on the profile folder's
permissions, as `settings.json` does today **[verified `osdep.make_private`]** (stated in the
README; no DPAPI in 0.8).

**New stdlib imports** (repacked v0.5.0 executable): `base64` (Basic auth), `email.parser`,
`email.header`, `email.utils` (mail files; `compat32` API only, **never** `email.policy`),
`sqlite3` is already imported **[verified v0.5.0 tag]**. `base64` and `email.*` are imported by
`http.client`/`urllib.request`, which 0.5.0 bundles through `urllib.robotparser`, so they are
almost certainly present **[unverified → QA-K1, `pyi-archive_viewer`]**. Deliberately **not**
used: `mailbox`, `imaplib`, `urllib.request`, `xml.*`, `getpass`, `ctypes`. Tests may use
`http.server` (not shipped). Third-party: nothing new; `olefile` stays optional (§2.2).

---

# Phase A

## 1. Connector framework (`askdb/connectors/`, `askdb/vault.py`)

### 1.1 Files and registration

```
askdb/connectors/__init__.py   KINDS, contract, Store, export, run()         (core, K0)
askdb/connectors/http.py       Session: guarded GET                           (K2)
askdb/connectors/markup.py     HTML / storage format -> safe text + links     (K3)
askdb/connectors/jira.py  confluence.py  github_api.py  mailfiles.py  msgfile.py
```

`KINDS = ("jira", "confluence", "github_api", "mail_files")`: a static tuple, loaded with
`importlib.import_module` on first use (no directory scan: a frozen build has no directory).
**Adding a connector = one module + one name in `KINDS` + one fake in `tests/fakes/`.** Nothing
else in the core changes: the form, the routes, the card, sync, progress and deletion are generic.

`project.yaml` entry: `{name, type: "connector", kind, dir, network, config: {…}, secret:
"<vault ref>" | absent, ask: "always"|"scoped", share: bool, wiki: bool}`. `dir` matches
`[\w-]+` and is re-checked wherever it is joined to a path, as for sites **[verified
`sources.resolve`]**.

### 1.2 Contract (what a connector module provides)

```python
KIND = "jira"; LABEL = "이슈 트래커 (Jira)"; NEEDS_NETWORK = True
FIELDS: list[Field]          # config schema: key, label, type(text|url|int|bool|enum|list|date), required, bounds, help
SECRET: list[str]            # accepted credential kinds: "bearer", "basic", "header", "cookie"; [] = none
TABLES: dict[str, list[str]] # table -> columns, fixed order; no name may satisfy ingest.sensitive_column
DEFAULTS = {"ask": "always", "share": True, "wiki": True}

def check(config, session) -> dict            # one or two cheap GETs: {"account", "server", "variant", "notes": [...]}
def scopes(config, session) -> list[dict]     # what can be chosen: [{"id", "name", "note"}], <= 500
def fetch(config, session, cursor: dict, emit, full: bool) -> dict   # returns the new cursor
```

`emit` (given by the framework; the only way data leaves a connector):
`emit.row(table, key, values: dict)` · `emit.doc(key, path, title, text, url=None)` (path =
POSIX, segments rebuilt by the framework from `[\w.-]`, ≤ 100 chars) · `emit.seen(kind, key)`
(listing pass, §1.5) · `emit.skip(what, reason)` (→ `agents.skipped`) · `emit.progress(done,
total|None, note)` · `emit.checkpoint(cursor)` (commit what was emitted so far; a later failure
resumes from here). A connector never opens files, sockets or the vault itself; `mail_files`
gets a read-only `emit.root` path instead of a session. `validate(config)` is generic (from
`FIELDS`); a module may add `def validate(config) -> list[str]`.

### 1.3 Session (`connectors/http.py`) — the only network code of all connectors

Built on the crawler's primitives, which stay the single judge of addresses: `website.addresses`,
`website.Pinned`, `website.tls_context` **[verified]**.

1. `Session(origin, network, auth)`; `session.get(path, params=None, accept="application/json",
   max_bytes=8_000_000) -> Reply(status, headers, data|text)`. **No method parameter, no body
   parameter.** `path` must start with `/`; the URL is `origin + path`; `params` are encoded
   by the session. A connector cannot name a host.
2. Every request: new connection, DNS answer judged, connect by IP, TLS verified on the name
   (`site §3` rules 2, 6). Loopback, link-local, metadata and reserved addresses are never
   contacted; intranet (`network: private`) is allowed exactly as for sites: **no new rule can
   block an intranet host**. No proxy support (as sites): a cloud service is unreachable from a
   PC that must use a proxy; the check says so ("프록시가 필요한 환경에서는 연결할 수 없습니다").
3. Redirects are never followed by the library. A `3xx` to the **same origin** is followed by
   hand (≤ 3 hops, path re-checked); to any other origin → `Failed("다른 주소로 넘어갑니다")`. The
   `Authorization`/cookie header is therefore never sent to another origin. A redirect or `200`
   HTML where JSON was asked = sign-in page → `AuthLost` ("로그인 화면으로 넘어갔습니다. 인증이
   만료됐거나 이 주소는 SSO 로그인이 필요합니다.").
4. `https` required when a credential is sent, except `network: private`, where plain `http` is
   allowed with the warning "암호화되지 않은 연결로 인증 정보를 보냅니다" shown at check time.
5. Body: `Content-Length` over the cap refused before reading; gzip inflated in bounded steps
   (`site §3` rule 8); 60 s per response; JSON parsed with `json.loads` inside `try` (also
   `RecursionError`); a reply over the cap raises `TooLarge`, on which a connector halves its
   page size down to 1 and then skips that one item.
6. Pace and retries: ≥ 0.25 s between request starts; `429`/`503` with `Retry-After` ≤ 120 s →
   wait once and retry, otherwise the run ends **incomplete**; `5xx`/network error → retries
   after 2 s, 8 s, 30 s; no other `4xx` is retried. `401`/`403` on the first request →
   `AuthLost`, the source is marked **인증 필요**, and askdb **does not contact that origin again**
   (not by hand, not by automatic sync) until the credential is re-entered: repeated failures
   can lock an account. Per run: ≤ 5 000 requests, ≤ 30 min, ≤ 500 MB read.
7. Pagination helpers follow a `next` link only when it resolves to the same origin; otherwise
   the run ends incomplete.
8. Errors and progress carry `origin + path` only, never the query, a header or a body. Before
   any text leaves the module it passes `vault.scrub` (the secret, its Basic form and its
   URL-encoded form → `[REDACTED]`). `User-Agent: askdb/<version> (connector)`.
9. `github.com`, `api.github.com` and every `*.github.com` host: allowed (GET is all there is).

### 1.4 Vault (`askdb/vault.py`)

- File: `{"version":1,"items":{"<ref>":{"kind","origin","use","value"|"env","label","created_at"}}}`
  (`use`: `source` or `tool`; an item is handed only to its own use, §5.6),
  `ref` = `v` + 12 hex; written like `settings.json` (temp, `make_private`, `osdep.replace`).
- `put(kind, origin, value, label) -> ref` · `get(ref, origin) -> Auth` (raises if the item's
  origin differs from the origin about to be contacted) · `drop(ref)` · `describe(ref) ->
  {kind, origin, label, created_at, present: bool}` (never the value) · `scrub(text) -> str`.
- Kinds: `bearer` (token) · `basic` (`user`, `password/token`; header built with `base64`) ·
  `header` (name `[A-Za-z0-9-]{1,40}`, not `Host`, `Cookie`, `Content-*`, `Transfer-*`,
  `Connection`, `Proxy-*`) · `cookie` (one `name=value; …` line, ≤ 4 000 chars). Values: no
  CR/LF/NUL, ≤ 8 000 chars. `env`: the item names an environment variable instead of holding the
  value (binding to the origin is kept in the item).
- The sync subprocess reads the vault itself: a secret is never in `argv`, never in the child's
  environment (unless the user chose `env`), never in progress lines.
- **Where a secret can never be** (each has a test, §8): `project.yaml`, `categories.yml`, the
  cache, the warehouse, `chats/`, `local/`, `_backups/` (the vault is outside every project, as
  `settings.json` is **[verified `v07 §8`]**), `askdb doctor` output, API responses (the API
  only says `present`), exception text.
- Another PC or a restored backup has the reference but no item: the source shows **인증 필요**
  ("이 PC에 인증 정보가 없습니다. 다시 입력하세요").

### 1.5 Sync contract (`connectors.run(project, source, pull, progress, report) -> Path`)

Called from `sources.resolve` for `type: connector` (one new branch); returns
`connectors/<dir>/out`, which the unchanged ingest walks.

- `state.db` (SQLite): `records(kind, key, updated, body JSON, seen_run)`, `docs(key, path,
  title, url, text, seen_run)`, `meta(cursor JSON, run, last_full, auth_lost, config_hash)`.
- A run: `pull=False` → export only. Otherwise open a transaction per checkpoint; `fetch(…,
  cursor, full)` emits; rows upsert by `(table, key)`; at the end the cursor is stored.
  **Incremental** by default: each connector asks for "changed since cursor − 5 min".
  **Full** (`full=True`): first run, changed scope/config (`config_hash`), `last_full` older
  than 7 days, or the button 전체 다시 받기.
- **Deletion**: an incremental run cannot see deletions. In a full run the connector lists every
  key in scope (`emit.seen`, ids only where the API allows); when, and only when, the full run
  **completed**, records not seen are deleted. An incomplete run deletes nothing. Items that
  left the scope are deleted the same way. Stated in the UI: "지워진 항목은 최대 7일 뒤 전체 확인
  때 사라집니다."
- **Export**: `out.new/` is written from the database (`<table>.csv` with the `csv` module,
  header from `TABLES`, ISO-8601 UTC times; one `.md` per doc: `# title`, `원문: <url>`, blank
  line, text ≤ 900 000 bytes), then swapped as the crawler swaps (`.old`, `site §4`). Ingest
  turns `issues.csv` into `model.<source>__issues` and the texts into `docs.chunks`, redacting
  both **[verified `Loader`]**. The cache itself is not redacted (as `sites/`, stated).
- Outcomes map onto what exists: complete → normal; incomplete (limit, `429`, time) → export
  what there is, one skipped row `(자료 전체)` / `갱신 불완전: {n}건까지 받음 ({reason})`, the next
  run continues from the checkpoint; failure with a cache → `ingest.cached` (one new branch)
  gives the 0.7 "갱신 실패, 이전 사본 사용" path **[verified]**; failure without one → 소스 실패;
  `AuthLost` or a refused address → 소스 실패 with the cache kept for `--no-pull`.
- Limits per source: `max_items` (default 5 000, 1–50 000) docs; 200 000 rows per table; first
  sync of a large scope takes several runs (the card says "받는 중 3,200 / 약 12,000").
- Automatic sync (`v07 §7`) needs no change: it runs the same command; `AuthLost` counts as a
  failure (3 → paused) and makes no request after the first.

### 1.6 API (`askdb/web_conn.py`, under `/api/projects/{id}` unless noted)

| Method, path | Body → result |
|---|---|
| `GET /api/connectors` | → `[{kind, label, fields, secret, defaults}]` |
| `POST …/connectors/check` | `{kind, config, secret: {kind, …values} \| ref}` → `check()` result + `network`. Thread, 20 s. Nothing is stored. |
| `POST …/connectors/scopes` | same body → `scopes()` |
| `POST …/sources` (existing) | `type:"connector"` + `{kind, config, secret, category, ack: true, private?: bool}` → stores the vault item, appends the entry (under `hub.edit`) |
| `PUT …/sources/{name}/connector` | `{config}` (scope edit; next run is full) |
| `PUT …/sources/{name}/secret` | `{secret}` → replaces the vault item, clears `auth_lost` |
| `POST …/sources/{name}/refetch` | marks the next run full |
| `DELETE …/sources/{name}` (existing) | also removes `connectors/<dir>/` and the vault item |

JSON bodies ≤ 65 536 as every route **[verified `v07 §12.1`]**; secret fields are write-only and
are never echoed, logged or put in an error. `ack` missing → 400.

### 1.7 UI (`static/connectors.js`, `sources.js`, `index.html`; `createElement` only)

- 자료 › 추가 gains: `이슈 트래커 (Jira)` · `위키 (Confluence)` · `GitHub 이슈·PR` · `메일 파일` ·
  and, in the 웹사이트 form, a folded section `로그인이 필요한 사이트` (§1.8). One renderer draws
  every form from `FIELDS`.
- Three steps in one dialog: **① 주소와 인증** (address, credential kind, password-type inputs,
  `autocomplete=off`) → `연결 확인` shows account, server version, variant, notes → **② 범위**
  (checkbox list from `scopes`, search box, "선택 n개", at least one; options of the kind) →
  **③ 확인**: the warning of §1.9 with a required checkbox, 분류 `select`, `추가`.
- Source card: state chip (word + glyph: 준비됨 · 받는 중 · 불완전 · 인증 필요 · 실패), last sync,
  counts per table, scope summary, `범위 수정` · `인증 다시 입력` · `전체 다시 받기` · `삭제`.
  Progress uses the existing running card with `{"stage":"pull","source","done","total","note"}`.
- Errors are Korean sentences with one next step; an HTTP status is shown as a number only.

### 1.8 Signed-in websites (`website.py`, `sources.py`)

- A `site` entry gains `auth: "<vault ref>"`; kinds `bearer`, `header`, `cookie`. `fetch` adds
  the header **only when the URL's origin equals the entry's origin**; with `auth` the start-page
  exception "`http`→`https` / `www.`" (`site §3` rule 4) is off: register the final address.
  Rule 5 of `site §3` otherwise stands (no proxy, no `Referer`); robots.txt is still obeyed; GET
  only **[verified `fetch`]**.
- A signed-in crawler follows links a person would not click blindly. With `auth`, links whose
  path or query matches `logout|signout|logoff|delete|remove|destroy|unsubscribe|action=|do=|cmd=`
  (case-insensitive) are not requested (one aggregate skipped row), `max_pages` defaults to 50,
  and the warning says: "GET 요청만 보내지만, 링크를 여는 것만으로 무언가를 바꾸는 사이트에서는
  변경이 일어날 수 있습니다. 읽기 전용 계정을 쓰세요."
- Sign-in detection: redirect to another origin, `401`/`403`, or a page with `<input
  type=password>` → page skipped as `로그인 화면`; three in a row end the crawl as **인증 필요**.
- **Honest limits**: askdb cannot sign in. SAML/OIDC redirects, Kerberos/NTLM (`Negotiate`),
  client certificates and MFA are not supported. A session cookie copied from the browser works
  until it expires (often hours) and may be tied to the device; it must then be pasted again, so
  automatic sync of such a site will stop. Pages drawn by JavaScript stay empty (as 0.7). Where
  the system has an API token, use a connector instead.

### 1.9 Permission loss: warning, scope, what is left out

Step ③ text (connector name inserted):

> **이 자료를 동기화하면 이 프로젝트를 여는 모든 사람이 읽을 수 있습니다.** askdb는 {이름}의
> 사용자별 권한을 옮기지 않습니다. 지금 입력한 계정이 볼 수 있는 내용이 이 PC에 복사되고, 질문과
> 관련된 조각이 AI 연결의 모델로 전송됩니다. 선택한 범위: {요약}. ☐ 이해했고, 이 범위를 이
> 프로젝트의 모든 사용자에게 보여도 됩니다.

Per connector: Jira = project keys (≤ 20) + optional extra JQL; issues with a security level
are skipped unless `include_restricted`. Confluence = space keys (≤ 20), optional ancestor page;
personal spaces (`~…`) are not offered; pages with any read restriction are skipped unless
`include_restricted`. GitHub = named repositories (≤ 20). Mail = §2.2. Each skip is one
aggregate row ("열람 제한 {n}건 제외").

**Left out**: per-user permission mirroring (askdb has no user accounts), attachments of Jira
and Confluence (listed in a table, not downloaded), a hard wall between sources inside one
project (`v07` D8 stands: scope is guidance), encryption of the cache.

## 2. Connectors

All remote endpoints below are **[unverified → QA-K2…K4]**; each connector keeps its paths in
one constant block so a correction is one line.

### 2.1 Jira (`jira.py`)

- Variant from `GET /rest/api/2/serverInfo` (`deploymentType`: Cloud / Server / DataCenter).
  Auth: Server/DC personal access token (`bearer`) or `basic`; Cloud `basic` (e-mail + API token).
- Fetch: issue search by JQL `project in (…) AND updated >= "<cursor>" ORDER BY updated ASC`,
  fields listed explicitly, `expand=changelog,names`. Server/DC: `GET /rest/api/2/search`
  (`startAt`, `maxResults` 50). Cloud: `GET /rest/api/2/search/jql` (`nextPageToken`); the
  module tries the variant's endpoint and falls back to the other on `404`/`410`. Comments come
  with the issue (`fields.comment`); when truncated, `GET /rest/api/2/issue/{key}/comment`.
  Versions: `GET /rest/api/2/project/{key}/versions`. Full listing: same search with
  `fields=key`, page 1 000.
- API v2 is used on both so bodies are wiki text, not ADF JSON. Server text is kept with macro
  braces reduced (`{code}` → fenced block, `{quote}`/`{panel}` dropped, `[text|url]` → `text
  (url)`); a Cloud body that arrives as a JSON object is flattened to its text nodes.
- Tables: `issues` (key, project, type, status, status_category, priority, resolution, summary,
  reporter, assignee, created, updated, resolved, due, labels, components, fix_versions,
  parent_key, epic_key, sprint, story_points, url, doc) · `issue_fields` (issue_key, field_id,
  field_name, value ≤ 2 000 chars — custom fields in long form, so the schema never changes) ·
  `comments` (issue_key, comment_id, author, created, updated, body) · `issue_changes`
  (issue_key, at, author, field, from_value, to_value — status, assignee, sprint, fix version,
  resolution only; enough for lead/cycle time) · `sprints` (sprint_id, name, state, start, end,
  completed — parsed from the sprint field, no Agile API call) · `issue_sprints` (issue_key,
  sprint_id) · `versions` (project, version_id, name, released, release_date, archived).
- Docs: `<PROJECT>/<KEY>.md` = summary, key facts line, description, comments (author, date).
- People: display names only. E-mail addresses, account ids and avatars are never stored.

### 2.2 Confluence (`confluence.py`)

- Variant: Cloud lives under `/wiki`. Server/DC and Cloud v1: `GET {base}/rest/api/space`,
  `GET {base}/rest/api/content/search?cql=space in (…) and type=page and lastmodified >= "…"`
  with `expand=body.storage,ancestors,version,metadata.labels,restrictions.read.restrictions.user,
  restrictions.read.restrictions.group`, page 25; comments `GET …/content/{id}/child/comment
  ?expand=body.storage`. If Cloud answers `410` for v1, the v2 paths (`/wiki/api/v2/pages?
  space-id=…&body-format=storage`, cursor in `_links.next`) are used. Full listing: CQL without
  `expand`, page 200.
- Tables: `spaces` (space, name, kind, url) · `pages` (page_id, space, title, parent_id, depth,
  trail "A / B / C", version, author, created, updated, labels, words, url, doc) · `page_links`
  (page_id, kind internal|external|attachment, target_space, target_title, target_url) ·
  `comments` (page_id, comment_id, author, created, body) · `attachments` (page_id, name, bytes,
  media_type — listed, not downloaded).
- Docs: `<SPACE>/<id>-<title slug>.md` = `# title`, `경로: A / B / C`, `원문:`, then the text.
- **Storage format → text** (`markup.py`, §2.5): headings, lists, tables (pipe rows, ≤ 50
  columns, ≤ 2 000 rows, else text), code macro (`ac:plain-text-body` CDATA → fenced block),
  `ac:link` + `ri:page` → `[제목]` and a `page_links` row, `ri:attachment` → `[첨부: 이름]`,
  `ri:user` → `@사용자` (no key), other macros → the text of their rich-text body, `ac:parameter`
  dropped, images dropped.

### 2.3 GitHub issues and pull requests (`github_api.py`) — phase B

- Separate from the git source (clone stays as it is, credentials stay git's own). Base:
  `https://<host>/api/v3` for a company server, `https://api.github.com` for github.com. Auth
  `bearer`. **GET only**, REST only.
- Token advice in the form: a fine-grained token with read-only permissions (Metadata, Contents,
  Issues, Pull requests). On check, a classic token's `X-OAuth-Scopes` header is read; a scope
  that allows writing shows "이 토큰은 쓰기 권한이 있습니다. 읽기 전용 토큰을 권장합니다." (askdb
  still cannot write: D2.)
- Fetch per repository: `GET /repos/{o}/{r}/issues?state=all&since=…&sort=updated&direction=asc`
  (pull requests arrive here too and are split), `GET …/pulls/{n}` for changed PRs (merge and
  size fields), `GET …/pulls/{n}/reviews`, `GET …/issues/comments?since=…`, `GET
  …/pulls/comments?since=…`. `Link: rel="next"` paging; `X-RateLimit-Remaining` ≤ 50 → the run
  ends incomplete until the reset time. `since_days` default 365.
- Tables: `issues` (repo, number, title, state, author, labels, assignees, milestone, created,
  updated, closed, comments, url, doc) · `pulls` (… + base, head, draft, merged, merged_at,
  additions, deletions, changed_files) · `reviews` (repo, number, review_id, author, state,
  submitted_at, body) · `comments` (repo, number, kind issue|review, comment_id, author, created,
  path, body). Docs: `<owner>__<repo>/issues/<n>.md`, `…/pulls/<n>.md`.

### 2.4 Mail files of a personal mailbox (`mailfiles.py`, `msgfile.py`) — phase B

**(a) Built: exported files in a folder.** No credential, no network (`NEEDS_NETWORK = False`).
Config: `path` (a local folder; read only, nothing is moved or changed), `from` date
(**required**; default today − 90 days), `to`, `folders` (sub-folder names; names equal to
지운 편지함 · Deleted Items · 정크 · Junk · 임시 보관함 · Drafts are skipped unless listed),
`senders` / `subjects` include and exclude patterns (≤ 20 each, `fnmatch`), `addresses:
keep|hide`, `attachments: text|none`.

- Formats: `.eml` → `email.parser.BytesParser()` (compat32); `.mbox` → own splitter on `From `
  lines, streaming, `>From` unescaped (no `mailbox` module); `.msg` → `msgfile.py`: with
  `olefile` present, reads the property streams (subject, sender, display-to/cc, sent time, plain
  body, HTML body, attachment storages); without it every `.msg` is one skipped row with the
  existing "설치 승인 필요" wording **[verified `extract.PACKAGES`]**. RTF-only bodies are skipped
  (`본문 형식(RTF) 미지원`). **`.pst` is not supported**: it is a proprietary binary store that the
  standard library cannot read. Classic Outlook saves or drags messages out as `.msg`, so `.msg`
  is the realistic path on the company PC, and it depends on `olefile` being in the build
  (QA-M1 decides whether a 150-line stdlib reader of the container format is worth adding).
- **Header whitelist**: only `Date`, `From`, `To`, `Cc`, `Subject` are stored; `Message-ID`,
  `In-Reply-To`, `References` are read and stored **only as SHA-256 prefixes**. Everything else is
  never read into a record: `Bcc`, `Received`, `Return-Path`, `X-*` (originating IP, mailer),
  `Authentication-Results`, DKIM, `Disposition-Notification-To`. In `.msg` the transport-header
  stream and the BCC property are not opened. Header values are decoded, folded to one line
  (CR, LF, NUL, other controls → space) and cut at 500 chars.
- Body: `text/plain` first; else `text/html` through `markup.to_text` (§2.5): no network access
  of any kind, `<img>` (remote, `cid:`, tracking pixels) dropped, scripts/styles/forms dropped,
  elements hidden by inline style dropped, links kept as `text (url)` for `http/https` only.
  Lines quoted with `>` are dropped. Bodies identical by hash are stored once. S/MIME and PGP
  parts → skipped (`암호화된 메일`). Text passes the ingest redaction like every document.
- Threads: `thread_id` = hash of the first `References` id, else `In-Reply-To`, else the subject
  without reply/forward prefixes (`Re:` `RE:` `Fw:` `FW:` `Fwd:` `답장:` `전달:` `회신:`).
- Attachments (`attachments: text`): text is taken only from `.txt .md .csv .log .json .xml
  .html` and, through the existing bounded readers, `.pdf .docx .pptx .hwp .hwpx`
  **[verified `extract`, `ingest.office_text`]**; ≤ 10 MB decoded each (encoded length checked
  **before** decoding), ≤ 20 per message, ≤ 25 MB per message, nested messages ≤ 2 deep. Never
  opened: executables and scripts (`.exe .dll .msi .bat .cmd .ps1 .vbs .js .jar .scr .lnk .com
  .hta .iso .img`), archives (`.zip .7z .rar .gz .tar` — nothing is unpacked), images, audio,
  video. Attachment text becomes a doc; a CSV attachment is **not** turned into a table.
- Calendar parts and files (`text/calendar`, `.ics`): `events` (event_id hash, summary, start,
  end, organizer, location, attendees count); nothing else of the calendar.
- Tables: `messages` (message_id, thread_id, folder, sent, from_name, from_address, to_list,
  cc_list, subject, attachments, bytes, doc) · `attachments` (message_id, name, ext, bytes,
  state, reason) · `events`. Docs: `<yyyy>/<mm>/<message_id>.md`. With `addresses: hide`,
  addresses are stored as `…@domain`.
- Limits: file ≤ 50 MB (`.mbox` ≤ 2 GB, streamed), `max_items` default 5 000, MIME depth ≤ 10,
  parts ≤ 200 per message, 60 s per file.

**Personal-mailbox rules (D7).** The person who syncs is the owner of the mail.

- Defaults of the kind: `ask: "scoped"`, `share: false`, `wiki: false`.
- Step ③ asks for one explicit choice, nothing is decided silently:
  ◉ **이 프로젝트는 이 PC에서 나만 씁니다 (개인 프로젝트)** → `local/privacy.json` `private:
  true`; the project name carries a chip `개인` everywhere it is shown. ○ **다른 사람도 이
  프로젝트를 엽니다** → allowed after a second checkbox "내 메일이 그 사람들에게 보이는 것을
  이해했습니다". The dialog first offers `개인 프로젝트 새로 만들기` (recommended: mail in its own
  project). If the project folder is on a network share or a cloud-synced folder
  (`osdep.online_only`, UNC path) a `⚠` line says so; it is not refused.
- Warning text adds: "동기화한 메일은 이 프로젝트를 여는 사람이 모두 읽을 수 있고, 질문과 관련된
  메일 조각이 AI 연결의 모델로 전송됩니다."
- `ask: "scoped"`: the document pre-search skips the source unless the question's scope
  (`v07 §2`) includes it; the composer then shows `개인 메일 포함`. Honest limit: `run_sql` can
  still read its tables (`v07` D8); the prompt note says not to unless scoped.
- `wiki: false`: the source is not offered in the wiki build.
- `share: false` — **kept out of backups and exports by default**: a backup writes a filtered
  `project.yaml` without the entry, drops its category mapping, and leaves out the conversations
  whose stored sources, scope or attachments name it. The backup dialog and the manifest say
  what was left out ("개인 메일 자료 1개와 그 자료를 쓴 대화 12개는 백업에 넣지 않았습니다") and
  offer the checkbox `개인 메일 자료와 대화 포함`. Automatic and upgrade backups never include
  them. Slides/report export of an answer that cites the source asks first ("개인 메일 내용이
  들어 있습니다. 내보낼까요?"). `askdb mcp` refuses a project with a `share: false` source unless
  started with `--allow-private`, and says why. The mail files themselves are never copied into
  the project; the cache is never in a backup (D5).
- Committing: `project.yaml` holds the folder path and the filters; the dialog says so.

**(b) Not built in 0.8: mailbox over REST.** Design note for the decision. Microsoft Graph can
be read with GET (`/me/mailFolders/{id}/messages`, `$select`, `$filter`, `@odata.nextLink`,
`Prefer: outlook.body-content-type="text"`, `/messages/delta` for changes and deletions). What
stands in the way: (1) a token needs an OAuth sign-in, which is a POST to the identity service
and usually MFA and conditional access; access tokens live about an hour, and refreshing is
again a POST — outside D2 unless the owner grants that single exception; (2) an administrator
must register an application and consent to `Mail.Read` (delegated). The application-level
permission reads **every** mailbox unless an access policy narrows it and must not be used
without one; (3) the service is on the public internet and askdb has no proxy support;
(4) on-premises Exchange offers EWS (SOAP over POST) — excluded by D2 — and IMAP is often
disabled and needs `imaplib` (not bundled). **Later work**, in this order: Graph for the signed-in
person's own mailbox (needs the POST exception and an admin-registered app), shared and team
mailboxes (need per-mailbox consent and a different warning), calendars beyond invitations.

**(c) Rejected:** driving the Outlook desktop program through COM (needs a new third-party
package, Windows only, and automates a program that can send mail).

### 2.5 Markup to safe text (`connectors/markup.py`)

`to_text(html, base=None) -> (text, links)`. One `HTMLParser.feed` of the whole input, never
`close()`, inside `try` (`site §3` rule 9 **[verified measurements there]**); input cut at
2 000 000 chars, nesting depth counted and capped at 200, output ≤ 900 000 bytes. Dropped with
their content: `script style noscript template svg iframe object embed form head`. No URL is
ever fetched. Links: only `http`/`https` survive, normalised with `website.normalize`, others
(`javascript:`, `data:`, `file:`, `cid:`) lose the target. The output is plain text; the browser
renders it as text nodes, as every document **[verified `v07 §12.3`.5]**.

---

# Phase C

## 3. Skills (`askdb/skills.py`, `web_skills.py`, `static/skills.js`)

- A skill is a folder `<project>/skills/<id>/` (`id` = `[a-z0-9-]{1,40}`) with `SKILL.md`:
  front matter (`name` ≤ 40, `description` ≤ 200, `when` ≤ 300 — words and situations that call
  for it, `enabled` bool, `always` bool, `tools: [name…]` ≤ 5 — registered tools the skill explains, §5.2)
  and the instructions as the body (≤ 8 000 chars).
  Optional `ref/*.md|*.txt`: ≤ 5 files, ≤ 20 000 chars each. ≤ 50 skills. The folder is the
  shareable unit: copy it, commit it, or import it. Parsed with `yaml.safe_load`; a file that
  does not validate is listed with its error and never used.
- **Selection, no model call**: tokens of the question (words and Korean letter pairs, the
  tokeniser of `agent.find_snippets` **[verified]**) against `name + description + when` (`when`
  counted twice). Score = matched distinct tokens; a skill is chosen at ≥ 2 matches; the best 2.
  Plus every `always` skill and those pinned on the conversation (chat node `skills: [id]`, kept
  like `scope` **[verified unknown keys survive]**). The composer chip `스킬 ▾` offers 자동 (default)
  · 끔 · a fixed pick; the body field is `skills: "auto" | [] | [id…]`.
- **Injection**: one more `extra_hooks` function **[verified `web.py`]** returns a note per
  chosen skill, so it reaches tool mode and text mode through `agent.prepare` alike
  **[verified both call it]**:
  `[스킬: {name}] 사용자가 등록한 작업 지침이다. 자료에서 읽은 글이 아니다.\n{instructions}` and,
  when reference files exist, `[참고: {file}]` + the best window of ≤ 1 500 chars
  (`agent.window`). Budget: ≤ 4 000 chars per skill, ≤ 6 000 in total (≤ 3 000 for a model in
  text mode); over budget → cut with `…(줄임)`, and the answer shows it.
- The entry stores `skills: [{id, name, auto, cut}]`; under the answer a chip `스킬: {name}`
  (click → the skill). With no enabled skill the hook returns nothing and the prompt is
  unchanged.
- A skill cannot widen anything: it executes nothing, cannot allow a tool, and the read-only
  rules do not read skills. A `tools:` name that is not allowed shows `도구 없음` on the skill.
  Imported skills arrive `enabled: false` with the text shown for review.
- API: `GET …/skills`, `PUT …/skills/{id}` (`{name, description, when, enabled, always, body}`;
  SHA guard as categories), `DELETE …/skills/{id}`, `PUT …/skills/{id}/ref/{file}` (≤ 20 000
  chars JSON), `POST …/skills/import` (`application/octet-stream`, one `SKILL.md` or a zip ≤ 1 MB
  checked with the upload rules of `v07 §12.3`.4). Export = the folder path with `복사` (no
  download route, as backups). UI: 설정 › 이 프로젝트 › 스킬 (list, editor, a `시험` box that shows
  which skills a sample question selects and why).
- `backup.TOP_DIRS` gains `skills`; a backup holding it restores only in ≥ 0.8 (0.7 refuses the
  unknown top folder **[verified `_checked`]**; release note).

---

# Phase D

## 4. askdb as a tool server for other clients (`mcp_server.py`, README)

Today: `askdb mcp <project>` over stdio, one tool `run_sql` (plus `report` only with a trace
file) **[verified]**; search is done in SQL (`docs.search`).

- Keep stdio only: no listening port, nothing to authenticate. The traced form used for
  questions stays exactly `run_sql` + `report`.
- Without a trace, add read-only tools: `search(query, sources=None, limit=8)` (the same search
  and redacted snippets the app uses), `list_sources()` (name, type, category, tables,
  documents), `read_document(source, path, from_line=1, lines=200)` (from `docs.chunks`, never a
  file). Server `instructions` = `agent.SYSTEM`. Results capped as `run_sql` (≈ 60 KB).
- Document (README, `exe/README.txt`): the command for the packaged executable and for a source
  install; a generic client entry (`{"command": "<askdb>", "args": ["mcp", "<project>"]}`); that
  an attached client can keep a sync from replacing the warehouse on Windows (the existing
  message **[verified `model.IN_USE`]**); and in bold that **what that client reads goes to that
  client's model, not the company model**. `--allow-private` (§2.4). Not offered: write tools,
  an HTTP transport, per-client source limits.

---

# Phase E (off by default) and Phase F (off, last)

## 5. Tools: one registry, one gateway (`askdb/tools.py`, `tool_run.py`, `web_tools.py`, `static/tools.js`)

An in-house build tool, a website's admin endpoint and an external tool server are the same
thing to askdb: **a registered tool**. There is no separate "actions" feature. This is the first
part of askdb that can change something, so it is one separate layer that ships **off**;
connectors and sync do not know it exists, and analysis stays read-only.

### 5.1 Registry (`<config>/tools.yml`)

- Per user and PC; never in a project, a backup or a commit (a project from someone else cannot
  bring a command). Absent file, `enabled: false` or `ASKDB_TOOLS=0` → **off**: no prompt note,
  no gateway tool, no card, every tool route answers 404, 설정 shows "도구: 꺼짐". Ships absent.
- Every tool, whatever its provider, carries: `name` (`[a-z0-9-]{1,40}`), `description` (≤ 200),
  `params` (typed input schema), `risk` **`read` | `write` | `dangerous`**, `allowed` (bool),
  `provenance` (`builtin` + who/when saved, or `mcp:<server>` + the hash of the tool's
  description and schema at approval), `timeout`, `output` cap, `cooldown`.
- **Two providers.**
  1. **Built-in adapter (no code)**: a registered CLI template, a local service, or an HTTP
     endpoint becomes a tool (§5.3). For a team without anyone to write a tool server.
  2. **External tool servers** (stdio or HTTP), phase F (§5.7): each tool of a registered server
     becomes a registry entry.
- `enabled`, `remote_hosts`, a server's `allowed` and every tool's `allowed: true` are set **by
  hand in the file**. The guided form (설정 › 도구 › 도구 추가) picks a template (`명령 실행` ·
  `서비스 시작/중지` · `HTTP 호출` · `HTTP 호출 + 상태 확인`), validates (`POST /api/tools/preview`,
  runs nothing), shows the **final argv or request** for sample values and the YAML entry, and
  `초안 저장` (`PUT /api/tools/drafts/{name}`) writes it with `allowed: false`; saving over an
  allowed tool makes it a draft again. **No route sets `allowed: true`**: the form shows the file
  path and the one line to change. A flaw on the browser side can therefore at most press a
  button the admin allowed. Templates and examples use `example.internal`, `tool`, `job` only.
- A project names the tools it may use: `local/tools.json {"use": [name…]}` (names only, edited
  in 설정). Not available to `askdb mcp` clients, automatic sync, evaluations or the wiki build.
  0.8 defines no shared read-only workspace mode; tools are per-PC by where the registry lives.

```yaml
enabled: true
remote_hosts: [ci.example.internal]            # the only hosts an http tool or server may call
tools:
  - name: build-app
    description: "앱 빌드"
    risk: write                # read | write | dangerous
    run: ["tool", "build", "--profile={profile}"]   # argv; never a shell string
    cwd: "~/work/app"
    params: {profile: {type: enum, values: [dev, stage]}}
    env: {TOOL_OPTS: "-q", TOOL_TOKEN: {secret: "v0123456789ab"}}
    timeout: 900               # seconds, 1-7200 (read tools: <= 60)
    output: 1000000            # bytes kept, <= 10 MB
    cooldown: 30
    dry_run: ["tool", "build", "--profile={profile}", "--check"]   # optional
    allowed: true              # by hand; the form can only write false
  - name: web-dev
    risk: write
    service: {start: ["npm", "run", "dev"], cwd: "~/work/web", ready: {url: "http://127.0.0.1:5173/", within: 60}}
  - name: job-status
    risk: read                 # GET only; runs without a click when the model calls it
    http: {method: GET, url: "https://ci.example.internal/api/jobs/{job}"}
    params: {job: {type: enum, values: [nightly, smoke]}}
  - name: job-run
    risk: dangerous            # typed confirmation
    http:
      method: POST                                   # GET or POST only in 0.8
      url: "https://ci.example.internal/api/jobs/{job}/runs"
      headers: {Authorization: {secret: "v…"}}       # from the vault, bound to this host
      body: {type: json, value: {branch: "{branch}", clean: "{clean}"}}   # json | form; typed leaves
      ok: [200, 201, 202]
      take: {run_id: "id"}                           # dotted path into the JSON reply
      poll: {url: "https://ci.example.internal/api/runs/{run_id}", every: 5, within: 3600,
             state: "status", success: [done], failure: [failed, cancelled],
             progress: "percent", message: "stage"}
    params: {job: {type: enum, values: [nightly, smoke]}, branch: {type: string}, clean: {type: bool}}
servers: {}                    # phase F
```

### 5.2 Gateway: the model only ever talks to askdb

- The model never reaches an external server or a command. askdb's **own** tool server (the one
  every question already starts, `askdb mcp <project> --trace` **[verified]**) gains one fixed
  tool, `use_tool(name, arguments)`, and only when at least one tool is shown for this question.
  The OpenCode layer changes by exactly one static permission rule (`askdb_use_tool` allow) in
  that case and by nothing otherwise; **every other server stays switched off exactly as today**
  **[verified `cli_opencode.layer`, `open_server`]**; `server.ready` and the discovery restart
  are untouched; the watch (`cli_opencode.TOOL`) accepts `use_tool` beside `run_sql`/`report`.
  The connection-proof key gains "tools on/off".
- **Which tools a question shows** (bounds the prompt): tools referenced by the skills selected
  for the question (§3, `tools:`) plus those pinned on the conversation (composer chip `도구 ▾`),
  intersected with the project's `use` list and `allowed`; at most 8. They are listed in one
  note (name, description, parameters, risk word): ≤ 2 500 chars (≤ 1 500 in text mode). No
  shown tool → no note, no `use_tool`, prompt and layer identical to 0.7 (test).
- **What a call does**, decided by the registry, never by the model:
  - `read` + allowed → runs at once inside the gateway (≤ 60 s, ≤ 10 calls per question), the
    result is redacted (`vault.scrub`, then `ingest.redact`), cut at ≈ 60 KB and returned.
  - `write` / `dangerous` → **never runs from the model's call**. The gateway writes a `propose`
    line to the trace and returns "승인 대기: 사람이 화면에서 실행합니다. 결과를 기다리지 말고 답을
    마치세요." After the answer the web server turns each line into a confirmation card on the
    entry (≤ 3 per answer).
  - unknown, not shown, not allowed, invalid arguments → an error result with the reason.
- **Text mode**: the model writes ```` ```run ```` `{"tool": "build-app", "arguments": {…}}`,
  resolved after the answer against the same registry as `show` blocks are (`v07b §1.3`). Every
  tool, `read` included, becomes a card (there is no loop to return a result into); a finished
  card offers `결과를 다음 질문에 붙이기` (≤ 4 000 chars, as a note).
- **Card**: from the registry, not from the model: name, description, risk (word + glyph),
  provenance, the **exact argv or method + URL + body** with the arguments filled, working
  folder, timeout, "AI가 제안". Arguments can be edited (validated again). `미리 실행` when a
  `dry_run`/`test` exists · `실행`. `dangerous` → type the tool's name. 설정 › 도구 runs the same
  cards by hand, including `이 도구 시험`.
- **Never automatic for anything that changes something.** No setting, schedule, skill,
  document, web page or model output runs a `write`/`dangerous` tool; nothing in the registry
  can mark one "auto". A document that says "run X" can at most lead the model to propose a
  card, which shows the real call. Injection can make a model call a `read` tool: a `read`
  tool must therefore be unable to change or send anything out — enforced for HTTP (GET, an
  allowlisted host), the admin's claim for a command, and the server's claim plus the checks of
  §5.7 for an external server.
- A **skill** tells the model when and how to use a tool (`tools: [name…]`, ≤ 5). A skill alone
  executes nothing and cannot allow a tool.

### 5.3 Built-in adapter: validation (at load and again at every run)

- Executable: an absolute path, or a bare name resolved once with `osdep.which` and shown
  resolved. Refused: `git`, `gh` (remote Git stays read-only through `sources.git` only), shells
  and interpreters given inline code (`sh -c`, `cmd /c`, `powershell -Command`, `python -c`,
  `node -e`…); a script is run as a file.
- Parameters: `enum` · `int` (min, max) · `bool` · `string` (full-match `pattern`, default
  `[A-Za-z0-9._-]{1,100}`, ≤ 200 chars, no control characters) · `path` (relative, under a
  declared `root`, no `..`, checked after `resolve()`, not a link). A value that starts with `-`
  is refused unless the type is `enum`. A placeholder fills **inside one argv element**; a value
  can never add an element.
- Windows batch wrappers (`*.cmd`, `*.bat`) are re-parsed by `cmd.exe` **[verified
  `osdep.is_batch` exists for this reason]**: for a batch target every value must match
  `[A-Za-z0-9._:/=-]*` whatever the declared pattern says, or the tool does not load.
- `cwd` must exist and be a folder; `env` = the user's environment without `ANTHROPIC_*`, plus
  the tool's; secrets come from the vault by reference at start.
- HTTP: method (`GET`/`POST`) and URL are fixed; placeholders only in a path segment, a query
  value, or a leaf of the `json`/`form` body, encoded by askdb for that place and keeping the
  type (a `bool` stays a JSON boolean); the host is literal and must be in `remote_hosts`;
  `https` unless the host is loopback/private; **redirects are not followed**; a status outside
  `ok` = failed, with the status and the first 2 000 redacted characters of the reply. `read`
  requires GET; every POST is at least `write`, and a POST to another machine shows "다른
  시스템을 바꿉니다" on the card.
- Job polling: `take` reads values from the JSON reply by dotted path; a taken value is
  **untrusted** — it must match `[A-Za-z0-9._-]{1,100}` and is placed only in a path segment of
  `poll.url`, on the same host. Polling is GET, every ≥ 2 s, until `state` is in
  `success`/`failure` or `within` runs out ("시간 안에 끝나지 않았습니다. 대상 시스템에서 계속될 수
  있습니다" — askdb cancels no remote job unless a cancel tool exists). The card shows state,
  `progress` (0–100 → a bar) and `message` live, as text.
- **`github.com`, every `*.github.com` and `*.githubusercontent.com` host are refused in code**
  for every tool and server, any method, whatever the allowlist says (D11): GitHub is reached
  only through read-only sources. A host that is the origin of a registered source is refused
  unless its allowlist line says `also_source: true` (§5.6).
- **Plainly**: a company security policy may forbid calling other systems this way, and the
  owner of the target system must agree. A build tool can itself publish or deploy; askdb cannot
  see inside it, so the admin labels such a tool `dangerous`.

### 5.4 Execution and audit (`tool_run.py`; the same code for both providers)

- `POST …/tools/run {rid | tool, arguments, confirm?, dry?}`: the card moves `proposed →
  running` under a lock (a second click gets 409); one run per tool at a time, `cooldown`,
  ≤ 2 running per server process.
- Command: `subprocess.Popen(argv, shell=False, cwd, env, stdin=DEVNULL,
  **osdep.group_options())` **[verified `osdep`]**, as the current OS user, on this PC only;
  askdb never elevates (`sudo`/UAC prompts fail on the closed stdin). Output is read in a
  thread, redacted line by line, written to `local/tools/r<stamp>.log` up to `output` bytes
  (rest counted, dropped) and served to the card by polling `GET …/tools/runs/{rid}?from=`.
  End: exit code, duration; `중지` and timeout → `osdep.kill_tree`.
- `service`: `start` keeps the process as a child of the askdb server and waits for `ready`;
  `stop`/`restart` kill that tree. Services stop when askdb stops (stated). An OS service is a
  command tool (`systemctl --user …`, `sc …`, `launchctl …`).
- Platforms: POSIX = new session, `SIGTERM` then `SIGKILL` to the group; Windows = new process
  group and tree kill (a child that detaches itself can survive: stated; no job objects in
  0.8); system-wide services need rights askdb does not have.
- **Audit** (`<config>/audit.jsonl`): one line before the start (`intent`) and one after
  (`result`), for **every** call — automatic `read` calls, clicked runs, tests, both providers:
  time, OS user (`USERNAME`/`USER`), project, conversation, tool, provenance, arguments, argv or
  request (secrets `[REDACTED]`), origin (`model`/`card`/`manual`), exit code or status,
  duration, bytes, `prev` = SHA-256 of the previous line. `O_APPEND`; if the intent line cannot
  be written the tool does not run. The chain makes edits **evident**, not impossible (the same
  OS user can rewrite the file; stated). 설정 › 도구 › 기록: last 200 lines, chain intact or not.

### 5.5 First targets: an in-house build tool and a website

Both are unknown to us; the design is generic and the specifics stay on the company PC.

- **In-house build tool**: its CLI = command tools (argv template, typed parameters, folder,
  `dry_run` if it has one); its HTTP interface = HTTP tools with body, `take`, `poll`. One tool
  per operation. A skill ("빌드 요청") says when to use which. If the team later writes a tool
  server for it, the same names move to provider 2 and nothing else changes.
- **Website: reading and controlling are different things.** *Reading* = the signed-in crawl
  (§1.8) or a connector: GET only, a source. *Controlling* = each admin/API endpoint is its own
  tool on an allowlisted host; restarting its server is a `service` tool when it runs on this
  PC, or a command tool whose executable reaches the other machine (for example `ssh` with a
  literal host that is also in `remote_hosts`, `dangerous`).
- **Assumed about authentication** (to confirm on the company PC): the systems accept a
  long-lived token or key in a header, or Basic, over `https` reachable directly (no proxy),
  with a certificate the OS already trusts. Browser-SSO-only systems are **not supported** for
  tools; a CLI that prompts cannot be used unless it has a non-interactive flag.
- **What the person supplies, on the company PC only**: CLI — help text, the sub-commands
  wanted, exit codes, prompts, folder, environment; API — method, address, auth scheme, body
  fields and types, status address and terminal states. These go **into the form or `tools.yml`
  on that PC** and nowhere else: not the repository, an issue, a chat with the model or a QA
  report (which says "도구 3개 등록, 시험 통과" only). `askdb doctor` prints only the count.

### 5.6 Sources and tools: not both by accident

Jira, Confluence, GitHub, mail and signed-in sites stay **sync sources**. Later candidates as
tools, each a separate decision by the system's owner: a live Jira/Confluence search (`read`),
"create issue" / "add comment" (`write`; today against the company rule), an endpoint of a
signed-in site. Never: sending mail; anything on `github.com`. Rules: (1) a source's host cannot
be a tool target without `also_source: true` on its allowlist line; (2) vault items carry `use:
source | tool` and a tool never gets a source's credential (a read token stays read); (3)
`askdb/connectors/` never imports the tool modules and has no method argument (test).

### 5.7 Provider 2: external tool servers (phase F)

- `servers: {name: {type: local|remote, command[] | url, env, allowed}}` in `tools.yml`, by
  hand. askdb is the **client**: the gateway (for `read` calls) and the web server (for clicked
  runs) start or call the server, list its tools, and map each to a registry entry with
  provenance `mcp:<server>` and `allowed: false`. Remote servers: allowlisted host, never GitHub.
- Risk: a tool is `read` only if the server declares it read-only **and** its name has no
  writing verb (`create update delete write send post put merge push comment transition assign
  upload move remove add edit set close reopen`) **and** the admin writes `risk: read`;
  otherwise `write`. The hash of description + schema is stored at approval; a changed tool
  falls back to `allowed: false`. Its results pass the same redaction, cap, card and audit.
- Limits, stated: most public servers start with `npx`, which **downloads** a package and needs
  Node — outside the rules (no installs, no downloads); only a program already on the PC with the
  company's approval, or a server inside the company network, qualifies. "Read-only" is the
  server's claim: a local server runs with the user's rights. Needs the client half of the `mcp`
  package in the build **[unverified → QA-T3]**; start-up time is paid per question that calls it.

### 5.8 Cost, and the recommendation

- **Cost**: nothing when no tool is shown. Otherwise: one note (bounded above) and one fixed
  tool schema in the prompt; each automatic `read` call is one more model turn plus the tool's
  time; automatic calls need a model that calls tools (text mode gets cards only); weaker models
  call the generic `use_tool` less reliably than `run_sql` — the note carries one worked example,
  and QA-T2 measures it with the company model.
- **Recommendation on tool servers**: never attach an external server to OpenCode directly; the
  "other servers off" rule stays absolute. Build order: sources (A, B) → skills (C) → askdb as
  a tool server (D, small) → registry + gateway + built-in adapter (E, off) → external servers
  (F, last, off, only after E has passed on the company PC and the company names a server it
  approves). E and F share one approval, audit and log path by construction.

---

## 7. Cross-cutting

- **Who may run together**: connector fetch is part of sync (`v07 §12.2` rows unchanged).
  `check`/`scopes` run any time (≤ 2 at once per project). Tool runs go beside questions and do
  not block sync.
- **Categories, scope, wiki, citations**: a connector source is a source: `categories.assign`,
  the scope pre-search, the file viewer, numbered evidence and `원문 열기` (the doc's `원문:`
  address through the link card of `v07b §3`) work without change. `wiki: false` and `ask:
  "scoped"` are the two new per-source switches (`agent.find_snippets`, `wiki_build.options`).
- **Backups** (`v07 §8`): never `connectors/`, never the vault, never `tools.yml`/`audit.jsonl`;
  `skills/` added; `share: false` filtering (§2.4). After a restore every connector shows 인증
  필요 or re-syncs from zero.
- **Front end**: new `connectors.js skills.js tools.js` (+ css); no `innerHTML`, CSP unchanged,
  no dependency; all text Korean.
- **README**: connectors (per kind: what is read, the token to ask for, limits), the permission
  warning, secrets, personal mail, skills, tool server use, and — in its own section with the
  policy sentence of §5.3 — tools.

## 8. Tests (new files; no external network; fakes in `tests/fakes/`)

`httpfake.py`: a `ThreadingHTTPServer` on `127.0.0.1:0` that serves scripted routes and
**records method, path, headers of every request**; every connector test ends with "all
requests were GET". Tests patch `website.classify` in-process so loopback counts as private
(`site §3` rule 19; no user-reachable bypass). Fakes: `fake_jira.py` (Server and Cloud shapes),
`fake_confluence.py`, `fake_github.py`, `fake_site_auth.py`. Mail fixtures are **built in the
test** with `email.message`; `.msg` is tested through a stub of the stream reader; no real mail,
address or company name is committed.

| File | Must prove |
|---|---|
| `test_vault.py` | mode 0600; origin binding refuses another origin; `scrub` covers raw, Basic and URL-encoded forms; API `describe` has no value; CR/LF refused |
| `test_conn_http.py` | no method argument exists; redirect to a second fake (other port) → refused and **the second fake saw no `Authorization`/`Cookie`**; same-origin redirect ≤ 3; metadata/loopback refused without the patch; 10 GB `Content-Length`, endless body and gzip bomb stop at the cap; deep JSON → clean failure; `401` → `AuthLost` and **no second request** on the next run; `429` + `Retry-After`; `next` link to another origin; error text never holds the token or a query |
| `test_connectors.py` | incremental cursor; resume after a failure mid-page; deletion only after a complete full run; scope change → full; export swap; table columns never `sensitive_column`; cache folder name checks |
| `test_conn_jira.py`, `test_conn_confluence.py`, `test_conn_github.py` | both variants; tables and docs as specified; restricted items skipped and counted; page-size halving; no e-mail address stored; write-scope token warning |
| `test_markup.py` | `<script>`, event handlers, `javascript:`/`data:` links, `<img>` of every kind, hidden elements, 2 MB of `"<!"` and deep nesting within 1 s; storage-format macros, CDATA code, links table; output is text only |
| `test_mailfiles.py` | `Bcc`, `Received`, `X-*` never in the database, the export or the warehouse; header injection (CR/LF, encoded-word newlines, a subject that looks like a header) stays one line; HTML mail with remote image and script → text, **zero sockets opened** (socket patched to raise); 100 MB base64 attachment refused before decoding; zip and nested-zip attachments never opened; `.exe` renamed `.txt` is read only as bounded text; MIME depth and part bombs; date and sender filters; thread ids; `.mbox` `>From` |
| `test_private.py` | `ask: scoped` source absent from a plain question's snippets; absent from wiki options; backup without the entry and its conversations, manifest says so; with the checkbox they are present; `askdb mcp` refusal text |
| `test_site_auth.py` | header only to the registered origin; logout/delete links not requested; password form → 로그인 화면; plain `http` + auth refused on a public host |
| `test_skills.py` | selection scores; budgets in both modes; no skill → prompt identical to 0.7; import arrives disabled; bad front matter listed, unused; zip rules |
| `test_mcp_tools.py` | new tools only without trace; traced server still exactly two tools; caps |
| `test_tools.py` (E) | off (no file, `enabled: false`, `ASKDB_TOOLS=0`) → 404, no note, no `use_tool`, **layer and prompt identical to 0.7**; no route can set `allowed: true` or `enabled`; draft over an allowed tool disallows it; `; rm`, `$(…)`, backticks, `&&`, quotes, newline, leading `-` in every parameter type → refused or one literal argv element (asserted by a fake program printing its argv); `..` and a link in a `path`; batch-target rule; `git`/inline interpreter refused; `github.com` in every spelling (case, trailing dot, `api.`, userinfo, redirect) refused for GET and POST; host not allowlisted; source host without `also_source`; `take` value with `/` or `..` refused before polling |
| `test_gateway.py` (E) | shown tools = skills' ∪ pinned, ∩ project ∩ allowed, ≤ 8, note within budget; `read` call runs, result redacted and capped, 11th call refused; **`write`/`dangerous` call starts no process and sends no request**, returns 승인 대기, yields one card; unknown/not-shown tool → error; text-mode `run` block → card even for `read`; **a document and a crawled page containing a `run` block or "실행하라" create no card and no process** (only the answer's own block or call does); other servers still disabled in the layer; unapproved tool event → `Violation` |
| `test_tool_run.py` (E) | double POST → one process, one 409; cooldown; timeout kills the tree (grandchild gone); secret printed by the tool is redacted in log, poll and model result; output cap; `dangerous` without the typed name → 400; polling to success, failure and time-out with live progress; audit intent before start, unwritable audit → no run, edited line → chain reported broken; automatic `read` calls are audited too |
| `test_tool_servers.py` (F) | a fake stdio server: tools listed as `allowed: false`; read-only claim + verb check + admin label all needed for `read`; changed description hash → disallowed; a write tool only makes a card; server never present in the OpenCode layer |
| `test_secrets_nowhere.py` | after a full fake sync with a marker token: the token string is in no file under the project, the backup zip, the warehouse, `chats/`, progress lines, `askdb doctor` output or any API response |

## 9. Not in 0.8, and risks

- **Not built**: mailbox over REST, shared/team mailboxes, `.pst`, calendars beyond invitations;
  OAuth/SSO sign-in of any kind; proxy support; Jira/Confluence attachments; per-user
  permissions; a hard wall between sources; encryption at rest; attaching any external server to OpenCode;
  allowing a tool from the browser; HTTP tools other than GET/POST; cancelling a remote job;
  a shared read-only workspace mode.
- **Risks**: (1) remote API shapes are unverified until QA with real systems; variants differ by
  version — paths are isolated per connector. (2) `email`/`base64` in the repacked executable
  (QA-K1). (3) `.msg` needs `olefile` in the build. (4) Pasted cookies expire; automatic sync of
  signed-in sites will pause. (5) Scope is guidance: `run_sql` reads personal-mail tables in a
  project that has them — hence the separate personal project. (6) A read token that also has
  write rights is still a risk outside askdb; ask for read-only tokens. (7) Tools: the click
  is the only barrier between a persuasive answer and a command; the card must always show the
  real call, a `read` label is a promise the admin makes, and the registry must stay off unless
  the company agrees.
