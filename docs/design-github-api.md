# Design and work order: GitHub 이슈·PR·프로젝트 (branch `github-issues-projects`, 2026-12-17)

Request: "I want to get the GitHub repo's issues and projects too." A `github` source additionally
reads its issues, pull requests and Projects (v2) over the GitHub API, **read-only**, and turns them
into Markdown documents that the normal ingest reads. House rules unchanged: strict CSP, no
`innerHTML`, no `style` attribute, DOM through `h()`, no new dependency, suite green, never push.
Two implementers: **P** (Python backend) and **W** (web routes + UI). §8 is the file split.

## 0. Decisions

| # | Decision |
|---|---|
| D1 | **Read-only, enforced in one function.** `gh_http.send` is the only code of this feature that opens a socket. It refuses every method but `GET` (no body), except `POST` to exactly `api.graphql` with a body made by `gh_http.graphql` from the frozen `QUERIES` registry. `graphql` refuses any document or query name whose text contains `mutation` or `subscription` (case-insensitive substring, wherever it stands); user text travels only in `variables`. No write endpoint is ever called, not even to probe scopes. A static test asserts no other `gh_*`/`github_sync`/`web_github` module imports `socket`, `http.client`, `urllib.request`, `subprocess`. |
| D2 | **Token only in the vault.** One token per API origin: `ref = "github:<host>"` (host lower-case, with port if any), `origin = api.origin` (`https://api.github.com` or `https://<host>`), `kind="bearer"`, `use="github"`. Never in `project.yaml`, cache files, logs, prompts, model input, backups, export. Screens get `vault.describe(ref)` only. Every error, report row and progress text passes `vault.scrub`. |
| D3 | **Write-scope gate, default refuse.** `X-OAuth-Scopes` of the first response of every run: header absent → `unknown_scopes` (fine-grained; allowed); present → every scope not in `READ_SCOPES` = `{read:org, read:user, user:email, read:project, read:discussion, read:packages, read:public_key, read:gpg_key, read:ssh_signing_key, read:repo_hook, read:enterprise, read:audit_log}` is a write scope (allow-list, so `repo`, `public_repo`, `repo:status`, `write:*`, `admin:*`, `delete_repo`, `workflow`, `gist`, `project`, `user`, `notifications`, `codespace`, … all count). Any write scope → state `write_scopes`, nothing more is fetched. |
| D4 | **The confirmation lives in the vault item's `label`.** `label="github"` normally; `POST confirm-write-token` re-puts the same value with `label="github:write-ok"` (`vault.load()[ref]["label"]`; `vault.py` is not edited). A new token is a new `put` with `label="github"`, so the confirmation dies with the token. No secret-derived value (no hash) is stored anywhere. Cached scope facts in `auth.json` are tied to the token by the vault item's `created_at`. |
| D5 | **Network as the crawler.** Proxy `website.proxy_for("https", host, port)`, `website.Tunneled(host, port, proxy, ctx)`, else `website.Pinned(host, port, host, ctx)` (not `website.addresses`: it refuses loopback and judges intranet), `ctx = website.tls_context()` built once per process. `https` required; `http` only when the host is `127.0.0.1`, `::1` or `localhost` (tests). |
| D6 | **Never hangs, never prompts.** 30 s connect, 30 s per read, 90 s deadline per request, body cap 8 MB (`too_large`). Retries for network errors and 5xx: 2 s, 8 s, 30 s, then `network`. `Retry-After` honoured up to 60 s in place, longer → `rate_limited` with the time. Waits poll the stop flag every 0.5 s. |
| D7 | **Redirects by hand.** Same origin (scheme, host, port) → followed, ≤ 3 hops, `GET` only. Any other origin → `GhError("redirect")`; the `Authorization` header is never sent off-origin. |
| D8 | **Hosts.** `github.com` → `https://api.github.com` + `/graphql`; other host → `https://<host>/api/v3` + `https://<host>/api/graphql`. Feature only when the source URL path is exactly `owner/repo` (`github_sync.target(entry)` else `None` → the section is not drawn). On `github.com` 이슈 defaults ON; on any other host everything defaults OFF and the section says `GitHub Enterprise 서버라면 켤 수 있습니다`. No probe request: the first `GET /repos/{o}/{r}` answering non-JSON or 404 without `X-GitHub-Request-Id` gives state `failed`, `GitHub 서버가 아닌 것 같습니다`. |
| D9 | **Auth lost stops the origin.** 401 → `auth.json {"lost": true}`; no request with that token until the vault item's `created_at` changes. SSO (403 + `X-GitHub-SSO`) the same, state `sso`. |
| D10 | **Output is documents, not tables.** No CSV, no SQL table in this pass. Files under `project.repos/_gh/<dir>/out/`, ingested with rel prefix `github/` (or `github-api/` when the clone has a top-level `github` entry). The source's `include`/`exclude` do not apply (the toggles are the filter). If `_gh/<dir>` holds a `.git`, the feature refuses (`failed`). |
| D11 | **Two runners, one fetcher.** `askdb sync` (subprocess, reads the vault itself) runs a small incremental fetch in the ingest hook: ≤ 100 requests, ≤ 60 s, never raises. `지금 가져오기` runs a server thread: ≤ 4,000 requests, ≤ 5,000 issues, ≤ 20,000 comments per run; one job per server. Both take `_gh/<dir>/lock` (`O_EXCL`, pid + time, stale after 15 min); the loser skips fetching and ingest reads what is there. All files are written temp + `osdep.replace`. |
| D12 | **Incremental by `since`, deletion only after a completed full pass.** Issues listed `sort=updated&direction=asc&since=<cursor − 5 min>`; the cursor is saved after every page, so any stop resumes. Full pass (cursor reset, `seen` set kept): first run, settings change, last full > 7 days. After a **completed** full pass, numbers not seen are checked one by one (`GET /issues/{n}`, no redirect following, ≤ 50 per run): 301 = moved, 404/410 = deleted → file removed. An incomplete run deletes nothing. |
| D13 | **Projects = those linked to the repository** (`repository.projectsV2(first: 20)`), token required. Every item of such a project is rendered (drafts and other repositories' items as plain cards); ≤ 2,000 items per project. Classic projects, org-wide discovery: not done. A project that cannot be read (fine-grained token on a user project, missing `read:project`) → one error row, the rest goes on. |
| D14 | **Rendered text is stable.** No fetch time in any file; sorted by number; a file is written only when its bytes differ. Titles change file names: `state.json` maps number → file and the old file is removed. |
| D15 | **Card links are not `[[…]]`.** Wiki links resolve wiki pages only; these documents are source documents, so a `[[…]]` token would be a dead link in every reader. A card is `- \#123 제목 @a #l dates ^i123` with a sub-line `메모: github/issues/0123-slug.md`, and a table under the block lists number, title, document path, web address. |
| D16 | Everything fetched is **untrusted document text**: never an instruction, redacted by `ingest.redact` like any file, images and links in it are never fetched. |

## 1. Settings and storage

`project.yaml` source entry (no token, no secret-derived value); absent key = defaults:

```yaml
github: {issues: true, pulls: false, projects: true, comments: true, releases: false}
```

Defaults on `github.com`: `issues` true, `comments` true, `pulls` false, `releases` false, `projects`
true **but effective only while a token exists** (`status.effective.projects`). Other hosts: all false
until switched on. `github_sync.normalise(value) -> dict` (bools only, unknown key → `ValueError` in
Korean). If `config.py` rejects unknown source keys, P adds `github` there (P's line).

```
repos/_gh/<dir>/   lock · state.json · auth.json
  raw/issues/<n>.json (issue + its comments) · raw/projects/<n>.json · raw/meta.json (labels, milestones, releases)
  out/README-issues.md · out/milestones.md · out/releases.md
  out/issues/0123-<slug>.md · out/pulls/0045-<slug>.md · out/projects/<safe title>-<n>.md
```

`state.json`: `{"version":1, "repo":{"host","owner","name","id"}, "settings":{…}, "issues":{"since":iso|null,
"full":{"started":iso,"seen":[n…],"done_at":iso|null}, "items":{"123":{"updated":iso,"kind":"issue|pull","file":"issues/0123-x.md"}}},
"comments":{"since":iso|null}, "projects":{"7":{"title","updated","cursor":str|null,"file"}}, "etags":{url:etag},
"rate":{"core":{"remaining","reset"},"graphql":{"remaining","reset"}}, "limited_until":epoch|null,
"last":{"at":iso,"ok":bool,"complete":bool,"error":{"kind","text"}|null}, "counts":{"issues","pulls","projects"}}`.
`auth.json`: `{"token_at": <vault created_at>, "kind":"classic|fine|unknown", "scopes":[…]|null, "write":bool, "lost":bool, "sso":bool}`.

## 2. Modules (P)

**`askdb/gh_http.py`** — the gate.
```python
@dataclass(frozen=True)
class Api: host: str; origin: str; rest: str; graphql: str          # api_for(host, scheme="https") -> Api
@dataclass
class Response: status: int; headers: dict[str, str]; data: object  # header names lower-case; data = parsed JSON or None (304/204)
class GhError(Exception): kind: str; message: str; until: float | None; status: int | None
KINDS = ("auth","sso","forbidden","not_found","gone","rate_limited","network","too_large","redirect","refused","bad_answer")
QUERIES: Mapping[str, str]                                          # MappingProxyType; REPO_PROJECTS, PROJECT_ITEMS
def send(method, url, *, api, token=None, etag=None, body=None, follow=True, stop=None) -> Response
def get(api, path, params=None, *, token=None, etag=None, follow=True, stop=None) -> Response   # path starts with "/"; url = api.rest + path
def graphql(api, name, variables, *, token, stop=None) -> dict      # QUERIES[name] only; returns data; "errors" -> GhError
def ref_of(api) -> str ; def token_of(api) -> str | None            # vault.get(ref, api.origin); VaultError -> None + state auth
```
`send` checks, in order: method/body gate (D1) → `url` starts with `api.rest + "/"` or equals `api.graphql`
→ scheme gate (D5) → request. Headers: `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`,
`User-Agent: askdb`, `Authorization: Bearer …` only when a token is given, `If-None-Match` when `etag`.
Status map: 401 `auth` · 403 + `x-github-sso` `sso` · 403/429 with `retry-after` or `x-ratelimit-remaining: 0`
`rate_limited` (`until`) · other 403 `forbidden` · 404 `not_found` · 410 `gone` · 3xx off-origin `redirect`.
With `follow=False` a 301/302 is returned as a `Response`. Messages are Korean, scrubbed, never carry a URL query.

**`askdb/gh_api.py`** — paging, limits, cache.
```python
class Client:
    def __init__(self, api, token, state: dict, budget: Budget, stop=None)   # Budget(requests, seconds, issues, comments)
    def one(self, path, params=None, cached=False) -> object | None          # cached: ETag from state["etags"]; None on 304
    def pages(self, path, params) -> Iterator[tuple[list, int | None]]       # Link rel="next" (same origin only), per_page=100; 2nd = total guess from rel="last"
    def query(self, name, variables) -> dict                                 # adds rateLimit{cost remaining resetAt} bookkeeping
    scopes: list[str] | None ; rate: dict                                    # from the latest response
class Limited(Exception): until: float      # raised before a request when remaining <= reserve (50 with token, 3 without) or budget is spent
def scope_state(scopes) -> str              # "ok" | "write_scopes" | "unknown_scopes"   (D3)
```

**`askdb/gh_fetch.py`** — `run(client, target, settings, cache: Path, progress=None) -> Result(complete, counts, error)`.
Order: `GET /repos/{o}/{r}` (cached; scopes read here, gate D3/D4) → labels, milestones (cached) →
`GET /repos/{o}/{r}/issues?state=all&sort=updated&direction=asc&since=` (PRs arrive here; kept only when `pulls`)
→ `GET /repos/{o}/{r}/issues/comments?sort=updated&direction=asc&since=` (repo-wide: one request per 100
comments; a comment whose issue is unknown or off is dropped) → releases when on → projects when on and a token
exists: `REPO_PROJECTS(owner, name)`, then per project whose `updatedAt` changed `PROJECT_ITEMS(id, after)`
with `items(first: 100)`, `fieldValues(first: 30)`, fields schema `fields(first: 50)` → deletion check (D12) →
`gh_render` for every changed number/project and the index files. State is saved after every page.
`Limited`/`rate_limited` end the run incomplete with `limited_until`; other `GhError` end it with `last.error`.

**`askdb/gh_render.py`** — pure, no clock, no I/O except `write_if_changed(path, text) -> bool`.
```python
def slug(title) -> str                       # NFC; keep [0-9A-Za-z가-힣_-]; other runs -> "-"; strip "-"; <= 40 chars; may be ""
def issue_file(kind, number, title) -> str   # "issues/0123-slug.md" | "pulls/0045.md"; the number leads, so no reserved or dots-only name
def issue_md(issue, comments) -> str ; def index_md(items) -> str ; def milestones_md(meta) -> str
def project_file(number, title) -> str ; def project_md(project, items, known: dict[int, str]) -> str
```
Issue document: front matter (one line per key, values `json.dumps(…, ensure_ascii=False)`): `github`
(`issue|pull`), `number`, `title`, `state` (+`state_reason`, `merged`, `draft`), `author`, `assignees`, `labels`,
`milestone`, `created`, `updated`, `closed`, `comments`, `reactions` (total count from the issue JSON, no extra request), `url`; PRs also `base`, `head`, `merged_at`; then `# #123 제목`, the body verbatim, `## 댓글 (N)`,
each `### @user · 2026-01-02T03:04:05Z` + text, oldest first. Caps: body 300,000 chars, a comment 60,000,
document 900,000 bytes; beyond: `… 크기 한도로 줄였습니다 (댓글 N개 생략)`. `<img>` and links stay text.
`README-issues.md`: table `번호 | 제목 | 상태 | 담당 | 라벨 | 마일스톤 | 수정일 | 문서` (open first, then number desc).
Project document: `# 제목`, description, `## 보기` (view names and layouts from `views(first: 20)`), `## 필드` table (name, type, options), then a ```` ```kanban ```` block:
sections = options of the single-select field named `Status` (else the first single-select; none → one section
`항목`), cards via `schedule.item_lines({title: schedule.escape-safe "#123 제목", assignees, labels, start, end, priority, id: "i123", notes: [doc path]})`
(dates: first date field or iteration start~end; priority only when a field named `Priority`/`우선순위` maps to
high/mid/low). A ```` ```timeline ```` block when ≥ 1 item has a date (sections = iteration titles or Status).
Limits (boards §1.4): > 500 cards → done-section cards dropped first, then oldest; > 20 sections → 19 largest +
`기타`; whatever is left out is counted in `보드에 싣지 못한 항목 N개`, and **every** item is always in the table
under the blocks. `schedule.parse(block)` of the output must give `unknown == []` (test).

**`askdb/github_sync.py`** — the only module W and `ingest.py` call.
```python
def target(entry) -> Target | None          # Target(host, owner, repo, api, ref); None when not owner/repo-shaped
def settings_of(entry) -> dict ; def normalise(value) -> dict ; def cache_dir(project, entry) -> Path
def status(project, entry) -> dict          # §3 JSON; no network; safe to poll
def set_token(project, entry, token) -> dict  # vault.put(label="github") + one probe GET /repos/{o}/{r}; returns status
def drop_token(project, entry) -> dict ; def confirm_write(project, entry) -> dict      # D4
def start(project, entry, full=False) -> bool  # thread; False when a job runs
def stop(project, entry) -> bool ; def forget(project, entry) -> None    # forget: remove _gh/<dir> (settings turned all off)
def ingest_entries(project, source, pull, progress, report) -> list[tuple[Path, str, None]]
```
Hook, one line in `ingest.load_configured` right after `entries = source_entries(...)`:
`entries += github_sync.ingest_entries(project, source, pull, progress, report)`. It returns `[]` for
non-github sources or all-off settings; with `pull` it runs the small fetch (D11), reporting failures as
`report("(GitHub)", text)`; then lists `out/**/*.md` whose top folder is switched on.

## 3. Web API (W) — `askdb/web_github.py`, `routes(ctx)`, base `ctx.base + "/sources/{name}/github"`

| Route | Body | Answer |
|---|---|---|
| `GET ""` | | status |
| `PUT ""` | `{"github": {…}}` | status (under `hub.edit` + `ctx.idle_for_edit`, as `web_repo.change`) |
| `PUT "/token"` | `{"token": "…"}` | status; 400 `token` when empty or not a single line ≤ 400 chars |
| `DELETE "/token"` | | status |
| `POST "/confirm-write-token"` | `{"confirm": true}` | status |
| `POST "/fetch"` | `{"full": false}` | `{"started": bool}`; 409 `busy`, 409 `write_scopes`, 409 `off` |
| `POST "/stop"` | | `{"stopped": bool}` |

404 `not_github` when `target(entry)` is `None`. Token routes never echo or log the value.

```json
{"available": true, "host": "github.com", "repo": "owner/name", "enterprise": false,
 "settings": {"issues": true, "pulls": false, "projects": true, "comments": true, "releases": false},
 "effective": {"projects": false},
 "token": {"present": true, "last4": "a1b2", "kind": "classic|fine|unknown", "write": false, "write_confirmed": false,
           "scopes": ["read:project"], "shared_with": 2},
 "state": "idle|running|limited|auth|sso|failed|write_scopes",
 "counts": {"issues": 312, "pulls": 0, "projects": 2},
 "last_sync": "2026-12-17T10:02:11", "complete": true, "pending_ingest": true,
 "rate": {"remaining": 4312, "reset": 1797500000}, "limited_until": null,
 "progress": {"phase": "issues|comments|projects|render", "done": 1200, "total": 3000, "eta_s": 95},
 "errors": [{"kind": "not_found", "text": "저장소가 없거나 권한이 없습니다."}]}
```
`progress` is `null` unless running; `total`/`eta_s` may be `null`. `token.kind`: prefix `ghp_` classic,
`github_pat_` fine, else by the scopes header.

## 4. UI (W) — `askdb/static/github.js` + `github.css`, section `GitHub 이슈·PR·프로젝트`

`sources.js`: `import * as github from "./github.js";` and in `sourceCard` one line
`source.type === "github" && githubSection(source)` (same holder pattern as `repoSection`); `github.mount(holder, source)`,
`github.init(app)`. Polls `GET` every 2 s while `running`, else on mount and after each action.

| Element | Copy |
|---|---|
| toggles | `이슈` · `PR` · `프로젝트` · `댓글 포함` · `릴리스`; 프로젝트 without token is disabled with `토큰이 있어야 프로젝트를 읽습니다` |
| token field (`type=password`, `autocomplete=off`, cleared after save) | label `읽기 전용 토큰`; saved: `저장됨 · ····a1b2` + `바꾸기` `지우기`; note `이 서버(github.com)의 저장소 N곳에 함께 쓰입니다` |
| no token | `토큰 없이도 공개 저장소의 이슈는 읽습니다 · 시간당 60회 제한` |
| guidance (fold `토큰 만드는 법`) | `fine-grained token: Repository permissions: Metadata read, Issues read, Pull requests read; Account/Organization permissions: Projects read` · `이 앱은 GitHub에 아무것도 쓰지 않습니다 (읽기 요청만 보냅니다).` |
| `write_scopes` | callout `이 토큰은 쓰기 권한이 있습니다. 읽기 전용 토큰을 쓰세요` + scopes list + buttons `토큰 바꾸기` (primary) · `그래도 이 토큰 사용` (confirm dialog: `이 앱은 읽기만 하지만, 쓰기 권한이 있는 토큰을 PC에 보관하게 됩니다.`) |
| `unknown_scopes` | `권한 범위를 확인할 수 없는 토큰입니다 (fine-grained). 읽기 권한만 주었는지 확인하세요.` |
| status line | `이슈 312 · PR 0 · 프로젝트 2 · 마지막 동기화 12월 17일 10:02`; never fetched: `아직 가져오지 않았습니다` |
| running | `가져오는 중 · 이슈 1,200 / 3,000 · 약 1분 30초 남음` + `중지` |
| limited | `한도 도달 · 14:30에 이어서` |
| after a fetch | `가져온 내용은 다음 동기화부터 질문에 쓰입니다` (while `pending_ingest`) |
| buttons | `지금 가져오기` · `전체 다시 확인` (in a menu; `full: true`) |
| errors | 401 `토큰이 올바르지 않습니다` · 403 `IP/SSO 승인 필요 또는 한도` · SSO `SSO 승인이 필요합니다` · 404 `저장소 없음 또는 권한 없음` · network `GitHub에 연결하지 못했습니다 (프록시·인증서는 설정 › 네트워크)` · redirect `다른 주소로 넘어가 중단했습니다` · project `프로젝트 '<제목>' 을 읽을 권한이 없습니다` |
| deletion note | `지워지거나 옮겨진 이슈는 최대 7일 뒤 전체 확인 때 사라집니다` |

## 5. Security list

1. GET / fixed-query gate (D1), origin gate (D7), https gate (D5) all inside `gh_http.send`.
2. GraphQL: only `QUERIES` texts; owner, repo, ids, cursors go in `variables` (typed in the query), never formatted into a document.
3. REST paths: `owner`/`repo` come from `parse_repo` (segment-checked) and are `urllib.parse.quote(…, safe="")`-d; numbers are `int`.
4. File names: built only from `int` numbers and `slug()`; every write path is checked `is_relative_to(cache/out)`; raw files are `<int>.json`. Nothing from the API is used as a path.
5. Size caps: 8 MB per response, 900,000 bytes per document, counts of D11/D13; JSON parsed in `try`, wrong shapes → `bad_answer`.
6. No fetching of anything named in the data (images, attachments, links, `html_url`, avatar).
7. Logs/progress/report rows: `vault.scrub`; no header dump; URLs logged without query. The token leaves the process only in `Authorization` to `api.origin` (or through the proxy's CONNECT tunnel, inside TLS).
8. Rendered text is untrusted input to the model like any document; kanban titles go through `schedule.escape`/`item_lines`, front matter through `json.dumps`.
9. `repos/` is in `backup.EXPORT_NEVER` and git-ignored: cache, state and `auth.json` (no secret in them anyway) never leave the PC.

## 6. Tests (no network)

P — `tests/fake_github.py` (`http.server` on `127.0.0.1:0`, records every request's method/path/headers) and
`tests/test_gh_http.py`, `test_gh_api.py`, `test_gh_fetch.py`, `test_gh_render.py`, `test_github_sync.py`:
- gate: `POST`/`PUT`/`PATCH`/`DELETE` to REST refused before any connection (fake saw 0 requests); `GET` with a body refused; `POST` to graphql with a hand-made body refused; a query text with `mutation`, `Mutation`, `# mutation`, `subscription` refused; unknown query name refused; `QUERIES` cannot be assigned to.
- static: only `gh_http.py` imports network modules; no `gh_*` module mentions `PATCH|PUT|DELETE` as a method string.
- https gate (`http://example.com` refused, loopback http allowed); off-origin 302 refused and the second server saw no request; same-origin 301 followed, 4th hop refused.
- proxy: `proxy_for` monkeypatched → `Tunneled` chosen; TLS context taken from `website.tls_context`.
- paging over 3,000 issues (30 pages) with comments; resume after a stop at page 7 (no page fetched twice beyond the overlap); 5,000 cap; ETag 304 path; `since` overlap.
- limits: `X-RateLimit-Remaining` at reserve → `limited` with the reset time; 403 secondary + `Retry-After: 2` waits once; `Retry-After: 3600` → `limited`; 5xx thrice then ok; stop flag ends a wait within 1 s.
- 401 → `auth` and no further request until a new token; 403 + `X-GitHub-SSO` → `sso`; 404 → `not_found`; HTML answer → `failed`.
- scopes: `repo` → `write_scopes`, zero further requests, `confirm_write` then proceeds, new token resets; header absent → `unknown_scopes` proceeds; `read:project` only → ok.
- deletion: transferred (301) and deleted (410) issues removed only after a completed full pass; an interrupted full pass removes nothing.
- projects: ProjectV2 items over 3 pages, Status/iteration/date fields, draft items, an unreadable project → one error row.
- render: byte-identical on a second run, zero files rewritten; slug cases (Korean, `../..`, `CON`, dots, 300 chars, empty); title rename moves the file; 2 MB body truncated with the notice; 600 cards / 25 statuses; `schedule.parse` of every block has no unknown line; titles like `#1 2026-03-01 !높음` survive.
- token never in `state.json`, `auth.json`, `out/`, report rows, exception texts (search the cache tree and captured logs for the test token and its `vault.forms`).
- ingest hook: entries carry `github/…`; `github-api/` when the clone has `github/`; a failing fetch reports and still returns the old files; `pull=False` makes no request; lock held → no request.

W — `tests/test_web_github.py` (status shape, settings validation, token never echoed, 409s, `not_github`),
`tests/test_static.py` (`github.js` in `SCRIPTS`, `github.css` in `PAGES`, no `innerHTML`/inline style, import line in
`sources.js`). Browser check: own port, a project with one github source pointed at `fake_github`
(`github_sync.target` patched by a test-only env-free launcher script in the scratch folder), walk: no token →
token with `repo` scope → refuse → confirm → fetch 3,000 → stop → resume → limited → 401; light/dark, 200% zoom,
phone width.

## 7. Not done

Reviews and review comments, PR diffs, Actions runs/logs, attachments and image download, discussions, classic
projects, org/user projects not linked to the repository, issue timeline events (so no linked-PR list), per-emoji reactions, wiki (branch
`git-wiki-sync`), SQL tables/CSV, editing anything on GitHub (never), OAuth/device login, GitHub App tokens,
scheduled background fetch outside `askdb sync`, starting an ingest automatically after `지금 가져오기`.

## 8. File ownership

| Owner | Files |
|---|---|
| **P** | new `askdb/gh_http.py`, `gh_api.py`, `gh_fetch.py`, `gh_render.py`, `github_sync.py`; `askdb/ingest.py` (the one hook line + import); `askdb/config.py` only if the `github` key is rejected; `tests/fake_github.py`, `tests/test_gh_*.py`, `tests/test_github_sync.py` |
| **W** | new `askdb/web_github.py`, `askdb/static/github.js`, `askdb/static/github.css`; `askdb/web.py` (import + module tuple, 2 lines); `askdb/static/sources.js` (import + `githubSection` + one line in `sourceCard`); `askdb/static/index.html` (css link, as `repo.css`); `tests/test_static.py` (allow-lists), `tests/test_web_github.py`; `docs/release-notes-github.md` (table format, plain Korean, honest: untested against real GitHub/GHE and the work network, fine-grained scope behaviour unverified, Projects v2 field types covered, what is not fetched); no version bump |
| nobody | `askdb/sources.py`, `askdb/vault.py`, `askdb/website.py`, `askdb/schedule.py`, `askdb/backup.py` |

Contract between P and W = the `github_sync` signatures of §2 and the JSON of §3. W starts against a stub
`github_sync` (same signatures, canned status) in its tests and swaps to P's module when it lands; P exposes
`tests/fake_github.py` `serve(scenario) -> (server, Api)` for W's browser check.
