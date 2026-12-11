# Design: website as a source (2026-12-11)

`askdb add <project> https://...` and the web GUI accept a website address. The site is copied
into a local cache folder as text files, and from there the **existing folder ingestion runs
unchanged** (walk, redaction, chunks, CSV tables, `agents.skipped`, progress).

Facts marked *(measured)* were checked on this machine (Python 3.12.4, loopback only).

## 1. Behaviour

- **Target**: `http://` or `https://` address that is not a GitHub repository address
  (`sources.GITHUB` still wins, so `https://github.com/owner/repo` stays a repo).
- **Scope** (`max_pages` > 1): same scheme + host + port as the start address, under the start
  path. Start path whose last segment has no dot is a section (`/docs` matches `/docs` and
  `/docs/...`); otherwise its parent folder (`/docs/intro.html` -> `/docs/`). `/` = whole host.
  Other hosts, sub-domains and parent paths are never followed.
- **Single page**: `max_pages: 1` (`--single`). Only the start page is fetched.
- **Order**: breadth-first from the start page, links in document order, so the page limit
  keeps the shallowest pages and a re-crawl of an unchanged site gives the same set.
- **Each stored page** becomes one text file -> `docs.files` / `docs.chunks` (searchable with
  `docs.search`). File content: `# <title>`, `URL: <address>`, blank line, extracted text.
- **Page list**: `pages.csv` in the cache folder -> table `raw.<source>__pages`
  (`url, path, title, fetched_at, state`), `path` joins to `docs.chunks.path`,
  `state` is `fresh` or `stale` (kept from an earlier crawl).
- **HTML tables** (strict, section 5) -> `<page>.t<k>.csv` -> `raw.<source>__<page>_t<k>`.
  Every table's rows are also in the page text as `a | b | c` lines, so nothing is lost when a
  table does not qualify.
- **Not supported, reported clearly**: login (401/403, or redirect to another host),
  JavaScript-only pages (start page has `<script>` and under 200 characters of text).
- **`sync --no-pull` / "원격 갱신 건너뛰기"**: use the cached copy; crawl only if there is none
  (same rule as a clone).
- **Remove** leaves the cache folder, like a clone cache.

`project.yaml` entry:

```yaml
- name: docs_example_com          # default: slug(host)
  type: site
  url: https://docs.example.com/guide/
  dir: docs_example_com_1a2b3c4d  # slug(host) + '_' + sha1(url)[:8]; a new URL never reuses a cache
  max_pages: 50
  exclude: ["blog/*"]             # optional; URL path patterns, see section 4
```

## 2. Limits and defaults

Constants at the top of `askdb/site.py`. Only `max_pages` is user-settable.

| Limit | Value | When exceeded |
|---|---|---|
| `max_pages` | default 50, allowed 1-500 | stop; one skipped row with the number of links left |
| Requests per crawl (redirect hops included, robots.txt excluded) | `2 * max_pages + 5` | crawl ends as incomplete |
| Response body, raw and after gzip | 2,000,000 bytes each | page skipped ("크기 초과"), reading stops |
| Stored text per page | 900,000 bytes UTF-8 (under ingest `MAX_TEXT`) | truncated, skipped row "본문 잘림" |
| All bodies of one crawl | 100 MB | crawl ends as incomplete |
| Socket timeout (connect, each read) | 10 s | transient failure |
| One response, start to last byte | 30 s (checked between reads) | transient failure |
| Whole crawl of one site | 15 min | crawl ends as incomplete |
| Delay between request starts | 1.0 s, or robots `Crawl-delay` capped at 10 s | - |
| Redirect hops per page | 5 | page skipped |
| URL length | 500 characters | link ignored |
| Links taken from one page | first 1000 | rest ignored |
| Query variants per path | 20 | link ignored |
| Consecutive transient failures | 5, or any `429` | crawl ends as incomplete |
| robots.txt size | 500,000 bytes | treated as unreadable (section 3) |
| Tables per page / columns / data rows | 5 / 2-50 / 2-5000 | table not extracted (text keeps it) |

## 3. Security rules

URL, DNS answers, headers and page content are all untrusted.

**Address check (SSRF, redirects, DNS rebinding)**
1. Only `http` / `https`. No userinfo. Host required. No whitespace, control characters or
   backslash. Host is lower-cased and IDNA-encoded.
2. Every request, including each redirect hop and robots.txt, opens a **new connection**:
   `lookup(host, port)` (one `getaddrinfo`) -> **every** returned address must pass
   `is_public` or the request is refused -> connect to the first address **by IP**, keeping
   `Host` and TLS SNI/certificate check on the hostname. The address checked is the address
   connected to, so a second DNS answer cannot change it. Only resolved addresses are judged,
   never the host string: `http://2130706433/` and `http://0x7f.1/` resolve to `127.0.0.1`
   *(measured)* and are refused.
3. `is_public(ip)`: unwrap `ipv4_mapped`; then require `ip.is_global and not ip.is_multicast`
   and not in `64:ff9b::/96`. *(measured: `is_global` alone lets `224.0.0.1` and NAT64
   `64:ff9b::7f00:1` through; it already refuses loopback, RFC 1918, `169.254.0.0/16` incl.
   metadata, `100.64/10`, `0.0.0.0`, `fc00::/7`, `fe80::/10`, 6to4.)*
4. Redirects are followed by hand (`http.client` does not follow them). Each `Location` is
   joined, normalised, and must pass scope, robots and rule 2 again. A redirect out of scope
   is a skipped page. One exception, start page only: a redirect that only changes
   `http`->`https` and/or adds/removes `www.` is accepted and the scope moves to the final
   origin. `https`->`http` is always refused.
5. No proxy support (`http.client` ignores proxy variables; a proxy would defeat rule 2).
   No cookies, no `Authorization`, no `Referer`. `Connection: close`.
6. TLS: `ssl.create_default_context()`; certificate errors fail the page. Never disabled.

**Content**
7. Content type must be `text/html`, `application/xhtml+xml` or `text/plain`; anything else or
   a missing type is skipped without reading the body. Links ending in a known non-page
   extension (`.pdf .zip .hwp .hwpx .docx .xlsx .pptx .png .jpg .jpeg .gif .svg .webp .ico .css
   .js .json .xml .mp3 .mp4 .exe .dmg .gz .tar .7z`) are not requested.
8. Request `Accept-Encoding: gzip`. Accept only no encoding or `gzip`; inflate with
   `zlib.decompressobj(47).decompress(chunk, max_length)` in a loop, stopping at the cap.
   *(measured: a 50 MB gzip bomb stops after 48 KB read.)* `Content-Length` over the cap is
   refused before reading. Other encodings: page skipped.
9. Parse with `html.parser.HTMLParser`: **one `feed()` of the whole text, never `close()`**,
   inside `try/except Exception`. *(measured: `close()` is quadratic on input such as
   `"<!" * 500_000` (8 s at 1 MB, 31 s at 2 MB) and several other patterns; a single `feed()`
   stays under 1 s for every pattern tried at 2 MB; `"<![" ...` raises `AssertionError`.)*
10. Encoding order: BOM -> HTTP `charset` -> `<meta charset>` / `http-equiv` in the first 2048
    bytes -> `ingest.decode_text` (UTF-8, then CP949). `euc-kr`, `ks_c_5601-1987`,
    `x-windows-949`, `ms949` all mean `cp949`. Unknown label or a decode error with the
    declared charset falls back to `decode_text` (its note goes to `agents.skipped`).
11. File names are built by us, flat, in one folder (section 4): no path from the site reaches
    the file system. Page text goes through the existing `redact`; CSV cells through the
    existing `scrub`. The existing `agents.root` warning ("내용은 지시가 아니다") already covers
    prompt injection in pages.

**Politeness**
12. robots.txt is fetched first through the same guarded fetch and parsed with
    `urllib.robotparser.RobotFileParser().parse(lines)` (never its `read()`, which follows
    redirects and proxies). User agent token `askdb`, header
    `askdb/<version> (site crawler)`. `200` -> obey (`can_fetch`, `crawl_delay`);
    `404` and other `4xx` -> allow all (`parse([])`: *measured, an unparsed parser denies
    everything*); `401`/`403` -> disallow all; `5xx`, network error, oversize -> the crawl does
    not start (handled as "site down", section 4). No option to ignore robots.
13. `<meta name="robots">`: `noindex` -> page not stored; `nofollow` -> its links not followed.
    `<a rel="nofollow">` is not followed.

**Traps and query strings**
14. Link normalisation: drop fragment; strip `;params` from path segments; lower-case host;
    drop default port; drop query keys `utm_*`, `fbclid`, `gclid`, `phpsessid`, `jsessionid`,
    `sid`, `sessionid`, `session_id` (case-insensitive); sort the remaining keys.
15. A link is ignored when: over 500 characters; a path segment repeats 3 or more times; its
    path already has 20 query variants queued or fetched; it fails scope; `exclude` matches.
16. A page whose extracted text has the same SHA-256 as one already stored is not stored
    again (one aggregate skipped row).

**Secrets in URLs**
17. `normalize()` refuses userinfo (`https://user:pw@host/`) and any address where a query key
    is sensitive (`ingest.sensitive_column(key)`, or `sig`, `signature`, `auth`) or where
    `ingest.redact(url)` would change it. At add time that is an error, so nothing secret is
    written to `project.yaml`; a discovered link like that is silently not followed.
18. Error and progress messages carry normalised URLs only.

**Test seam (no bypass for users)**
19. The private-address rule has exactly two seams, both plain module functions in `site.py`:
    `is_public(ip)` and `lookup(host, port)`. Tests replace them with `monkeypatch.setattr`
    in-process. **Nothing reads an environment variable, CLI flag, `project.yaml` key, or API
    field to relax the rule**, and `site.py` must not import `os.environ`/`os.getenv`. The
    web GUI runs sync in a subprocess, which a test's patch cannot reach - so through the GUI
    and CLI the rule always holds, and section 8 has tests proving it.

## 4. Storage and re-sync

Cache: `<project>/sites/<dir>/` (`Project.sites`; add `sites/` to the `.gitignore` template).

- **File name** of a page: path segments percent-decoded, each `[^\w.-]+` -> `_`, leading dots
  stripped, 60 characters per segment, joined with `__`; empty -> `index`; a query adds
  `__q` + `sha1(query)[:8]`; over 150 characters, or already used in this crawl
  (compared case-folded, for macOS) -> cut and add `_` + `sha1(url)[:8]`; then `.md`.
  Tables: same stem + `.t1.csv`, `.t2.csv`.
- **`exclude`** for a site = `fnmatch` patterns on the URL path without the leading slash
  (`blog/*`); matching links are not fetched. `include` is refused for sites at add time.
- **Crawl into `sites/<dir>.new`** (removed first if left over from a cancelled run), then
  swap: current -> `.old`, `.new` -> current, delete `.old`. If the current folder is missing
  and `.old` exists at start, rename it back.
- **Outcomes**
  - *Complete crawl*: the new copy replaces the old one.
  - *Incomplete crawl* (any transient failure - network error, timeout, `5xx`, `429` - or a
    limit that ends the crawl): new pages are kept, and every page of the previous copy that
    was not fetched this time and did not get a definite answer (`404`/`410`, robots, out of
    scope, not HTML) is copied over with its tables, old `fetched_at`, `state = stale`, up to
    `max_pages` in total. One skipped row: `(사이트 전체)` /
    `갱신 불완전: 이전 사본 N쪽 유지 (<reason>)`.
  - *Start page or robots.txt unreachable, previous copy exists*: nothing is swapped; the old
    folder is ingested as is. One skipped row: `(사이트 전체)` /
    `갱신 실패: 이전 사본 사용 (<fetched_at> 수집) - <reason>`. Not a problem row, so
    `--strict` still passes.
  - *Same, no previous copy*: `RuntimeError` -> the existing "소스 실패" path.
- Skipped rows: one per requested page that was not stored (reason: status, type, size,
  encoding, redirect out of scope); aggregates for links never requested
  (`페이지 한도(max_pages=50) 도달: 남은 링크 N개`, robots, duplicates, non-page extensions).

**Tables to CSV** (small and reliable, or not at all). A `<table>` is written only when: it has
no nested table; no cell has `colspan`/`rowspan`; its first row is all `<th>` and non-empty;
every row has the same number of cells; and it is within the limits of section 2. Written with
the `csv` module, read by the existing `Loader.csv`. Source `max_tables` applies as usual.

## 5. Files to change

| File | Change | Size |
|---|---|---|
| `askdb/site.py` (new) | everything about HTTP, HTML and crawling | <= 300 lines |
| `askdb/sources.py` | `add`: site branch; `resolve`: site branch, new optional `progress`, `report` args | ~30 |
| `askdb/ingest.py` | pass `progress` and a `report` callback to `resolve`; ignore the file-name `"secret"` reason for `type: site` (names such as `secrets-guide.md` are page titles, content is still redacted) | ~8 |
| `askdb/config.py` | `self.sites`; `.gitignore` template | 2 |
| `askdb/cli.py` | `add --max-pages N`, `add --single`; help texts mention 웹사이트 | ~6 |
| `askdb/web.py` | `add_source` accepts `type: "site"`, `max_pages` | ~20 |
| `askdb/model.py` | if any source is a site, one `how_to` row in `agents.root`: page addresses are in `raw.<source>__pages (url, path)` | ~4 |
| `askdb/static/index.html`, `app.js` | section 6 | ~30 |
| `README.md` | diagram, section 3 (add example, `max_pages`, `sites/`), section 6 (limits, exclusions) | - |
| `tests/test_site.py` (new), `tests/test_web.py` | section 7 | ~300 |

`site.py` imports `redact`, `sensitive_column`, `decode_text` from `ingest`; `ingest` imports
`sources`; so `sources` must import `site` **inside** `add` and `resolve`, not at the top.

Functions of `site.py` (stdlib only: `http.client`, `socket`, `ssl`, `ipaddress`, `zlib`,
`urllib.parse`, `urllib.robotparser`, `html.parser`, `csv`, `hashlib`, `shutil`, `time`):

```python
def normalize(url: str) -> str            # syntax and secret rules only, no network; ValueError (Korean)
def is_public(ip) -> bool                 # seam
def lookup(host: str, port: int) -> list[str]   # seam; getaddrinfo
def fetch(url: str, deadline: float) -> Response  # ONE request, no redirects; rules 2, 5-8
def extract(html: str, base: str) -> Extracted    # title, text, links, tables, noindex, nofollow, has_script
def check(url: str) -> str                # robots + start page; returns final URL; RuntimeError(reason)
def crawl(source: dict, target: Path, progress=None, report=None) -> None
```

`Pinned` connection: subclass `http.client.HTTPConnection` with `connect()` =
`socket.create_connection((ip, port), timeout)`; the HTTPS variant then wraps the socket with
`context.wrap_socket(sock, server_hostname=host)` *(HTTP variant measured: `Host: site.test`
arrives at `127.0.0.1`)*.

`extract`: skip the content of `script style noscript template svg nav footer` (depth
counter); block tags start a new line; `h1`-`h6` -> `#` prefix; `li` -> `- `; `tr` -> cells
joined with ` | `; whitespace collapsed; links from `a[href]`, `frame[src]`, `iframe[src]`,
resolved against `<base href>` if present.

`sources.add` site branch: `normalize` (ValueError -> `SystemExit`); with `verify`, `check()`
and store the final URL (`RuntimeError` -> `SystemExit("...  (확인 없이 추가하려면 --no-verify)")`).
`check` fails for: not public address, robots disallow, `401`/`403` ("로그인이 필요하거나 접근이
거부된 페이지입니다"), redirect to another site, not HTML, JavaScript-only start page.

`sources.resolve` site branch: `target = project.sites / source["dir"]`; crawl when `pull` or
there is no `pages.csv`; return `target`.

Progress: `{"stage": "crawl", "source": name, "done": k, "total": max_pages}` after each page,
emitted between the existing `pull` and `load` events. Folder-only syncs emit exactly what they
do today.

## 6. UI changes (one form, both modes)

- Third radio in "대상 추가": `웹사이트` (`value="site"`). Target placeholder becomes
  `/절대/경로, owner/repo 또는 https://...`.
- Shown only for 웹사이트 (same `hidden` toggle as `verify-row`):
  `범위` select - `하위 페이지까지` (default) / `이 페이지만`; `최대 페이지 수` number input
  (1-500, default 50, disabled when `이 페이지만`); one muted line:
  `같은 사이트의 하위 페이지만 수집합니다. 로그인이 필요한 사이트와 JavaScript로 그리는 화면은 지원하지 않습니다.`
- `포함 패턴` is hidden for 웹사이트; `제외 패턴` placeholder becomes `blog/*`.
  `접근 확인` is shown for GitHub and 웹사이트.
- Source list: badge `웹사이트`, the URL, and `최대 50쪽` or `이 페이지만`.
- Progress: `STAGES.crawl = "사이트 수집"`, line `페이지 k/최대 N (source)` with the existing
  `<progress>` element.
- No mode-specific markup or CSS: new controls are `form > label` like the others, so app mode
  gets 44 px targets and desktop mode the two-column layout already defined. No new CSP
  source: the browser never contacts the site.

API: `POST /api/projects/{id}/sources` with `{"type": "site", "target": url, "name"?,
"exclude"?, "verify"?, "max_pages"?}`. `max_pages` must be an `int` (not `bool`) in 1-500,
default 50; `include` with a site -> 400; `normalize` errors -> 400. Unknown fields are ignored.

## 7. Tests (no external network)

Fixture: `http.server.ThreadingHTTPServer(("127.0.0.1", 0))` serving a dict of
`path -> (status, headers, body)` and recording requested paths. Fixture `open_site`:
`monkeypatch.setattr(site, "lookup", ...)` mapping `site.test` -> `127.0.0.1`,
`site, "is_public"` -> `lambda ip: str(ip) == "127.0.0.1"`, `site.DELAY` -> 0. No test resolves
a real name; unpatched tests use IP literals and `localhost` only.

`tests/test_site.py`
1. Crawl + sync: 4 linked pages (one CP949 with `charset=euc-kr`, one with only a
   `<meta charset>`) -> `docs.search('환불')` finds the page; chunk starts with `URL:`;
   `raw.<s>__pages` has the URLs; `script`/`nav` text is absent.
2. `max_pages`: 10 pages, limit 3 -> 3 stored, breadth-first order, skipped row with the
   remaining count; `max_pages: 1` requests only robots.txt and the start page.
3. Scope: links to another host, a parent path, `mailto:`, `.pdf` are never requested.
4. SSRF, unpatched (`is_public` real): `add` with verify fails for `http://127.0.0.1:<port>/`,
   `http://localhost:<port>/`, `http://[::1]/`, `http://2130706433/`,
   `http://169.254.169.254/`; the server saw no request. `is_public` table test incl.
   `::ffff:127.0.0.1`, `224.0.0.1`, `64:ff9b::7f00:1`, `100.64.0.1`, `8.8.8.8` (true).
5. Redirects: to `http://10.0.0.1/` and to `evil.test` (lookup -> `10.0.0.1`) -> skipped, no
   connection attempted; 6-hop chain -> skipped; start `http://site.test` -> `www.site.test`
   accepted.
6. Rebinding: `lookup` returns `127.0.0.1` first, `10.0.0.1` on later calls -> later pages
   refused; `lookup` returning `["127.0.0.1", "10.0.0.1"]` together -> refused.
7. Limits: 3 MB body; gzip bomb (`gzip.compress(b"a" * 50_000_000)`); `Content-Length` lie;
   body that sends 1 byte then stalls (socket timeout patched to 0.3 s) -> each skipped, the
   crawl continues and finishes in seconds.
8. Types: `application/pdf`, `image/png`, missing type -> skipped with reason, body not stored.
9. Hostile HTML: `"<!" * 500_000`, `"<?" * 500_000`, `"</" * 500_000`, `"<![" * 300_000`
   through `extract` -> each returns or raises inside 5 s.
10. robots: `Disallow: /private/` obeyed; `404` -> allowed; `403` and `500` -> crawl does not
    start; `Crawl-delay: 2` is used (assert the computed delay, do not sleep); `noindex` and
    `nofollow` honoured.
11. Traps: `?page=1..100` on one path -> at most 20 fetched; `utm_source` variants fetched
    once; `/a/a/a/a` ignored; two URLs with identical text stored once.
12. Secrets: `normalize` rejects `https://u:p@h/`, `?api_key=x`, `?token=abc123`; a link with
    `?access_token=...` is not requested; a page containing `password: hunter22` is stored
    with `[REDACTED]`; a page named `/secrets-guide` is ingested (not skipped as "secret").
13. Re-sync: (a) server down after a good sync -> second sync succeeds, pages still searchable,
    skipped row `갱신 실패: 이전 사본 사용`; (b) one page returns 500 on the second crawl ->
    that page `stale`, others `fresh`; (c) a page returns 404 on a complete crawl -> gone;
    (d) site down with no previous copy -> "소스 실패" problem while a folder source in the
    same project still loads; (e) `pull=False` makes no request when a copy exists.
14. Tables: clean `<th>` table -> `model.<s>__<page>_t1` with typed numbers; layout table (no
    `th`), `colspan` table, nested table -> no CSV, rows present in the text.
15. Seam is not user-reachable: source of `site.py` contains no `environ`/`getenv`; a
    `project.yaml` entry with `allow_private: true` pointing at the loopback server, real
    `is_public` -> source fails, server saw no request.
16. `add`: `https://github.com/owner/repo` is still `github`; `https://example.test/docs`
    with `verify=False` -> `type: site`, default name, `dir`, `max_pages: 50`; `--single` ->
    `max_pages: 1`; `--include` with a site -> error; progress events include `crawl`.

`tests/test_web.py`
17. API: `type: site` with `verify: false` -> 201 and the entry; `max_pages` 0, 501, `true`,
    `"5"` -> 400; `ftp://x`, `https://u:p@h/`, `include` -> 400; `project.yaml` unchanged
    after every refusal; DELETE works.
18. GUI path enforces SSRF: project with a folder source + a site source at
    `http://127.0.0.1:<port>/`, sync through the API (real subprocess, nothing patched) ->
    sync finishes, problems contain `소스 실패`, the server saw no request.
19. `test_static_files_cannot_inject_markup` still passes (new JS uses `h()` only).

## 8. Acceptance criteria

1. `askdb add p https://<site>/docs/` then `askdb sync p`: pages are found by `docs.search`,
   each chunk's file starts with its URL, `raw.<s>__pages` lists them.
2. The same from the GUI in app mode (375 px) and desktop mode (>= 1100 px): add, see the
   badge and limit, sync with a page counter, cancel mid-crawl leaves the previous warehouse
   and previous site copy intact.
3. `--single` / `이 페이지만` fetches robots.txt and one page.
4. No request ever reaches a non-public address from CLI or GUI, whatever the URL, redirect or
   DNS answer; tests 4-6, 15, 18 pass with the real `is_public`.
5. A site that is down on re-sync does not remove its pages from the warehouse.
6. No new dependency; `pytest` passes offline; the existing folder and GitHub tests are
   unchanged, including the exact event list in `test_sync_reports_progress`.
7. `site.py` <= 300 lines; no other file grows by more than the sizes in section 5.

## 9. Build order

1. `site.py`: `normalize`, `is_public`, `lookup`, `fetch` + tests 4-8.
2. `extract` + tests 9; then `crawl` with robots, traps, storage + tests 1-3, 10-12.
3. `sources` / `ingest` / `config` / `cli` wiring, re-sync outcomes + tests 13, 15, 16.
4. Web API and GUI + tests 17-19.
5. Tables to CSV + test 14. **Cut this step first** if it does not stay small: the text
   already contains every table.
6. README.

## 10. Deliberate omissions

- Login, cookies, forms, JavaScript rendering, sitemaps, RSS, PDF and other downloads.
- Intranet / localhost sites: refused by design, with no opt-out in this version.
- Sub-domains and "whole domain" crawling; more than 500 pages; `include` for sites.
- Ignoring robots.txt; custom user agent; proxies; parallel requests; retries.
- Incremental fetch (`ETag` / `If-Modified-Since`): every sync re-crawls, bounded by the limits.
- Boilerplate removal beyond `nav` / `footer`; an unclosed `<nav>` can hide the rest of a page.
- Stable table numbering when a page gains a table (`_t1`, `_t2` can shift).
- A hub page that fails transiently hides pages reachable only through it until the next
  sync; pages already in the previous copy are kept as `stale`.
- TLS trust on machines whose Python has no CA bundle: HTTPS pages fail with the certificate
  error; we do not fall back to an unverified connection.
