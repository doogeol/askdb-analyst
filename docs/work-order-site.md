# Work order: website as a source (2026-12-11)

Implements `docs/design-site.md` **as amended here**. Where the two disagree, this file wins.
Every decision is made below; if something is still unclear, choose the smaller change and
note it in the hand-back. Do not touch `docs/design-ui.md` or restyle the GUI: GUI changes are
the minimum in section 8 so the pending UI redesign can absorb them.

Baseline: `.venv/bin/python -m pytest -q` -> 101 passed, 1 deselected. Stdlib only, no new
dependency, no external network in tests.

## 0. What changed from the design, and why

| # | Design | Work order | Reason |
|---|---|---|---|
| 1 | Module `askdb/site.py` | **`askdb/website.py`** | `site` is a stdlib module imported at interpreter start; same name invites shadowing bugs and confusing greps. |
| 2 | Only public addresses; no private address ever | **Owner decision**: intranet allowed. Address *classes* `public` / `private` / refused (section 3). The entered host may be private; it is recorded at add time (`network:`), and a host recorded `public` that later resolves to a private address is an error. | Company use; intranet sites are a main target. |
| 3 | Start page may redirect `http`->`https` and `www.` | **No origin change ever**, start page included. Same-origin redirects of the start page are accepted and the scope is recomputed from the final URL. At add time a cross-origin redirect is an error that names the final URL. | With private hosts allowed, scheme/host/port is the only wall that stops a public page steering the crawler into the intranet. |
| 4 | `64:ff9b::/96` refused | Embedded IPv4 is unwrapped and judged | *(measured)* `64:ff9b::808:808` is a normal public site on a DNS64/NAT64 network; refusing it breaks IPv6-only networks. `64:ff9b::7f00:1` still refused (it unwraps to loopback). |
| 5 | - | IPv6 `::/8` refused after the mapped-address unwrap | *(measured)* `ipaddress.ip_address("::127.0.0.1").is_global` is `True`. |
| 6 | Connect to the first address only | Try each validated address in order until one connects | Machines with broken IPv6 otherwise fail every dual-stack site. All addresses are validated before any connect, so this does not weaken the check. |
| 7 | TLS: `create_default_context()` | Plus macOS System keychains (section 3.6) | *(measured)* Python 3.12 on macOS does **not** read the Keychain; Homebrew Python uses `/opt/homebrew/etc/openssl@3/cert.pem`, python.org Python uses certifi or nothing. A corporate CA installed by IT would not be trusted. |
| 8 | `is_public(ip)` seam | `classify(ip)` and `lookup(host, port)` seams, plus `tls_context()` | Follows from #2 and #7. |
| 9 | `exclude` = URL path patterns | Same, applied **only** by the crawler; ingest does not apply a site's `exclude` to the cache walk | Otherwise `exclude: ["*.csv"]` would silently drop `pages.csv`. |
| 10 | JS-only check: start page at add | Same rule for every page during the crawl: not stored, skipped row, links still followed | One rule, no special case. |
| 11 | Stale pages copied under their old file names | Re-named through the current crawl's namer | Old names can collide with names given in this crawl. |
| 12 | GUI `범위` select + number input; placeholder `... https://...` | Number input only; placeholder without `://` | `test_static_files_cannot_inject_markup` forbids `https?://` in `index.html`; the select duplicates `max_pages: 1`. CLI `--single` stays. |
| 13 | `HTMLParser.feed(text)` | `feed(text + "\n")`, still never `close()` | *(measured)* without `close()`, trailing text with `&` near the end (`...Q&A`) is never emitted; the newline flushes it. `close()` confirmed quadratic: `"<!" * 500_000` 8.1 s. |
| 14 | `site.py` <= 300 lines | `website.py` <= 350 lines including tables; if tables push it over, cut tables (design step 5) | Items 2, 6, 7 add lines. |

Verified as claimed *(measured on this machine, Python 3.12.4, loopback)*: `2130706433`,
`0x7f.1`, `127.1`, `017700000001` all resolve to `127.0.0.1`; `224.0.0.1` and
`64:ff9b::7f00:1` are `is_global`; an unparsed `RobotFileParser` denies all and `parse([])`
allows all; `disallow_all = True` + `modified()` denies; `Crawl-delay: 2` -> `2`; the
`decompressobj(47)` loop stops a 50 MB gzip bomb after the first 16 KB read; single `feed()`
of 1-2 MB hostile inputs stays under 0.5 s; `"<![" * 300_000` raises `AssertionError`; the
import-cycle note (sources must import the new module inside functions) is correct; a pinned
`HTTPSConnection` (connect by IP, `server_hostname=host`) passes `Host` through and rejects a
hostname mismatch.

## 1. Files

| File | Change |
|---|---|
| `askdb/website.py` (new) | everything about addresses, HTTP, HTML, robots, crawl, storage |
| `askdb/sources.py` | `add`: site branch + `max_pages`; `resolve`: site branch, new `progress=None, report=None` |
| `askdb/ingest.py` | pass `progress` and `report` to `resolve`; for `type: site` skip the `"secret"` file-name reason and do not apply `exclude` to the walk |
| `askdb/config.py` | `self.sites = self.root / "sites"`; `.gitignore` template adds `sites/` |
| `askdb/cli.py` | `add --max-pages N`, `add --single`; help texts mention 웹사이트 |
| `askdb/web.py` | `add_source` accepts `type: "site"` and `max_pages` |
| `askdb/model.py` | one `how_to` row when any source is a site |
| `askdb/static/index.html`, `app.js` | section 8 |
| `README.md` | section 10 |
| `tests/test_website.py` (new), `tests/test_web.py` | section 9 |

`website.py` imports `redact`, `sensitive_column`, `decode_text` from `.ingest` at top level.
`sources.py` imports `website` **inside** `add` and `resolve` (cycle: ingest -> sources).
`web.py` may import `website` at top level.

## 2. `project.yaml` entry

```yaml
- name: wiki_corp_example                # default slug(host)
  type: site
  url: https://wiki.corp.example/guide/  # normalised; final URL after same-origin redirects when verified
  dir: wiki_corp_example_1a2b3c4d        # slug(host) + "_" + sha1(url)[:8]
  network: private                       # "public" or "private", recorded at add time
  max_pages: 50
  exclude: ["blog/*"]                    # optional
```

`network` missing or any other value is treated as `public` (strictest). `include` is refused
for sites (`SystemExit` from `add`, 400 from the API).

## 3. Address and transport rules (replaces design section 3, rules 2-6 and 19)

### 3.1 `classify(ip) -> "public" | "private" | None` (seam)

```python
METADATA = {"169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254"}
PRIVATE = [ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                   "100.64.0.0/10", "198.18.0.0/15", "fc00::/7")]
NAT64 = ip_network("64:ff9b::/96")
```

1. `ip = ip_address(str(ip))`. If IPv6: if `ip.ipv4_mapped` -> use it; elif `ip in NAT64` ->
   `IPv4Address(int(ip) & 0xFFFFFFFF)`; elif `ip in ip_network("::/8")` -> `None`.
2. `str(ip) in METADATA` -> `None` (checked **before** the private ranges: two of them sit
   inside `100.64/10` and `fc00::/7`).
3. In any `PRIVATE` network -> `"private"`. (`198.18/15` is there because fake-IP DNS proxies
   such as Clash/Surge answer every name from it; it behaves like a private network.)
4. `ip.is_global and not ip.is_multicast` -> `"public"`.
5. Otherwise `None`: loopback, `0.0.0.0`/`::`, link-local `169.254/16` and `fe80::/10`,
   multicast, `240/4`, broadcast, 6to4 `2002::/16`, Teredo, `64:ff9b:1::/48`, documentation.

### 3.2 The single choke point

```python
def addresses(host: str, port: int, network: str) -> list[str]:
    """Every address a request may connect to. The ONLY place that judges addresses."""
```

- `ips = lookup(host, port)` (seam: one `socket.getaddrinfo(host, port, type=SOCK_STREAM)`,
  unique addresses in returned order). `socket.gaierror` or empty -> `RuntimeError("주소를 찾을
  수 없습니다: <host>")`.
- Any address with `classify(ip) is None` -> `RuntimeError(f"연결하지 않는 주소입니다: {host} ->
  {ip} (루프백·링크 로컬·클라우드 메타데이터·예약 주소)")`. The whole request is refused, not
  just that address.
- `kind = "private" if any class is "private" else "public"`.
- `network != "private"` and `kind == "private"` -> `RuntimeError(f"{host} 는 공개 주소로
  등록됐는데 내부 주소({ip})로 바뀌었습니다. 의도한 변경이면 대상을 지우고 다시 추가하세요.")`.
- Return `ips`.

**Extension point (do not build now):** a per-host allowlist, if the owner ever wants one, is a
new parameter of `addresses` checked here and nowhere else. Keep `addresses` the only caller of
`classify`, and `fetch` the only caller of `addresses`. Add this sentence as the function's
docstring line 2: `Policy changes (e.g. an allowlist) belong here and nowhere else.`

`probe(host, port) -> str` returns the `kind` for add time: same as `addresses` but without the
`network` comparison (implement `addresses` by calling a shared helper; do not duplicate the
loop).

Nothing reads an environment variable, CLI flag, API field or `project.yaml` key to relax the
`None` class. `website.py` source must not contain `environ` or `getenv` (test 15). `network`
can only ever choose between `public` and `private`; it can never allow a `None` address.

### 3.3 Origin lock

- The crawl's **origin** = scheme + host + port of the entry's `url`. Every request
  (robots.txt, pages, each redirect hop) must have exactly that origin. A redirect or link to
  any other origin (other scheme, host, sub-domain, port, `www.` added/removed,
  `http`<->`https`) is never requested.
- Start page, crawl time: a same-origin redirect is followed; scope (design section 1) is
  recomputed from the final URL. A cross-origin redirect makes the start page fail with
  `"다른 주소로 이동합니다: <normalised final URL>"`.
- Start page, add time (`check`): same, and the error ends with `" - 그 주소로 다시 추가하세요"`.
  The stored `url` is the final URL.
- robots.txt: a redirect within the origin is followed (max 5 hops); a cross-origin one is
  treated as `404` (allow all).
- Other pages: redirect must stay in scope (same origin and path scope), else skipped row
  `"범위 밖으로 이동"`.

### 3.4 `fetch(url, network, deadline) -> Response`

One request, no redirect following. Opens a **new** connection every call:
`ips = addresses(host, port, network)`; for each ip in order try `Pinned(...).connect()`; the
first that connects is used; if all fail, raise the last `OSError`. `Pinned` subclasses
`http.client.HTTPConnection` / `HTTPSConnection` with `connect()` =
`socket.create_connection((ip, port), TIMEOUT)` and, for HTTPS,
`self.sock = context.wrap_socket(sock, server_hostname=host)`. Headers: `Host` (by
`http.client`), `User-Agent: askdb/<askdb.__version__> (site crawler)`, `Accept-Encoding: gzip`,
`Connection: close`; nothing else (no cookies, `Authorization`, `Referer`). No proxy support.
Design rules 7, 8 (types, gzip, caps) apply unchanged.

### 3.5 Address checks at add time

`sources.add` always calls `website.probe(host, port)` (it is DNS only, no HTTP), even with
`--no-verify`, and stores the result as `network`. Errors -> `SystemExit(<message>)`. With
`verify`, then `check(url, network)` (robots + start page) and store the final URL.
CLI prints the entry as today; additionally, when `network == "private"`, print
`내부망 주소로 확인했습니다. 이 호스트 밖으로는 나가지 않습니다.`

### 3.6 TLS

```python
def tls_context() -> ssl.SSLContext:   # seam for tests; built once per crawl / check
```

1. `ctx = ssl.create_default_context()`. This already honours `SSL_CERT_FILE` /
   `SSL_CERT_DIR` (OpenSSL reads them itself; `website.py` does not), uses the system store on
   Linux, and loads the Windows certificate store on Windows.
2. On macOS only (`sys.platform == "darwin"`), add certificates from
   `/Library/Keychains/System.keychain` and
   `/System/Library/Keychains/SystemRootCertificates.keychain`: run
   `["/usr/bin/security", "find-certificate", "-a", "-p", <keychain>]` (absolute path,
   `timeout=10`, `capture_output=True`, `text=True`); split PEM blocks with
   `re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", out, re.S)`; load
   each with `ctx.load_verify_locations(cadata=block)` inside `try/except ssl.SSLError: pass`.
   Any `OSError`/`subprocess.SubprocessError` -> skip that keychain. *(measured: 161 blocks,
   0 bad, 0.03 s; CA count 180 -> 186.)* This is how a corporate root installed by IT/MDM
   becomes trusted. Keychain trust settings ("never trust") are not read: accepted, only the
   admin-managed system keychains are used, never the login keychain.
3. `check_hostname` and `CERT_REQUIRED` stay on. There is no code path, flag or setting that
   disables verification. Certificate errors: page skipped / `check` fails with
   `"인증서를 확인할 수 없습니다: <reason>"` + `" (사내 인증서라면 README 6절 참고)"`.

README text (section 10) must say: on macOS, a CA in the System keychain is used
automatically; otherwise set `SSL_CERT_FILE` to a PEM bundle **that also contains the public
roots**, because *(measured)* `SSL_CERT_FILE` replaces the default bundle (CA count 180 -> 1):
`cat "$(python3 -c 'import ssl;print(ssl.get_default_verify_paths().openssl_cafile)')" corp-ca.pem > ~/askdb-ca.pem`
then `export SSL_CERT_FILE=~/askdb-ca.pem` before `askdb web` / `askdb sync`. The GUI's sync
subprocess inherits the environment, so this covers the GUI too.

### 3.7 Residual risk (state it in README section 6)

A hostname the user typed that resolves to a private address is trusted as an intranet site.
No page, redirect or link can move the crawler to another origin, and loopback, link-local and
metadata addresses are never contacted.

## 4. Design sections kept as written

Design section 1 (behaviour; the `www.`/`https` exception is gone, see 3.3), section 2 (limits;
`max_pages` 1-500 default 50), section 3 rules 1, 7-18 (with rule 9 per item 13 above),
section 4 (storage and re-sync, amended in 5 below), section 5 function list (amended in 6),
progress event `{"stage": "crawl", "source", "done", "total": max_pages}`.

## 5. Storage details to implement exactly

- Cache `<project>/sites/<dir>/`; crawl into `<dir>.new` (delete leftover first); swap
  current -> `<dir>.old`, `.new` -> current, `rmtree(.old)`. At crawl start, if current is
  missing and `.old` exists, rename `.old` back.
- `pages.csv` columns `url, path, title, fetched_at, state` (ISO seconds, `fresh`/`stale`),
  written with `csv` module, UTF-8, header row. `pages.csv` is written even with zero pages.
- Page file name: design section 4. Names are assigned by one `Namer` per crawl
  (`namer(url) -> stem`); it is used for new pages **and** stale pages copied from the old
  copy (copy the old `.md` to the new stem, and each old `<oldstem>.t<k>.csv` to
  `<newstem>.t<k>.csv`; the `URL:` line inside is unchanged).
- Incomplete crawl / start page or robots unreachable / no previous copy: as design section 4.
  "Definite answer" = 404, 410, robots disallow, out of scope, wrong content type, `noindex`.
- `report(path, reason)` is called for every skipped row; ingest turns it into
  `{"source": name, "path": path, "reason": reason}` in `loader.skipped`.
- JS-only (item 10): page has `<script>` and extracted text < 200 characters -> not stored,
  skipped row `"JavaScript로 그리는 페이지(본문 없음)"`, its links are still followed. `check`
  at add time refuses such a start page with the same text.

## 6. `website.py` public functions

```python
def normalize(url: str) -> str                          # syntax + secret rules; ValueError (Korean)
def classify(ip) -> str | None                          # seam, 3.1
def lookup(host: str, port: int) -> list[str]           # seam
def probe(host: str, port: int) -> str                  # "public" | "private"; RuntimeError
def addresses(host: str, port: int, network: str) -> list[str]   # 3.2
def tls_context() -> ssl.SSLContext                     # seam, 3.6
def fetch(url: str, network: str, deadline: float) -> Response
def extract(html: str, base: str) -> Extracted
def check(url: str, network: str) -> str                # final URL; RuntimeError(reason)
def crawl(source: dict, target: Path, progress=None, report=None) -> None
```

Tests replace seams with `monkeypatch.setattr(website, ...)`; therefore call them as module
globals (`lookup(...)`, not a default argument or a captured reference). `DELAY` and `TIMEOUT`
are module constants tests may patch.

## 7. Wiring

- `sources.add(project, target, name=None, exclude=None, include=None, verify=True,
  max_pages=None)`. Site branch when `target` starts with `http://` or `https://` and
  `GITHUB.match(target)` is falsy (check GitHub first). `max_pages` given for a non-site
  target -> `SystemExit("--max-pages 는 웹사이트에만 쓸 수 있습니다")`. Out of 1-500 ->
  `SystemExit`. `normalize` `ValueError` -> `SystemExit(str(exc))`.
- `sources.resolve(project, source, pull=True, progress=None, report=None)`: site branch:
  `target = project.sites / source["dir"]`; crawl when `pull` or `target / "pages.csv"` is
  missing; return `target`. Folder and GitHub branches unchanged.
- `ingest.load_sources`: `sources.resolve(project, source, pull, progress, report)`; for
  `source["type"] == "site"`: `exclude = []` for the walk, and a `"secret"` reason from `walk`
  is treated as `None`. Folder/GitHub sources unchanged, so `test_sync_reports_progress` keeps
  its exact event list.
- CLI: `--max-pages N` (int), `--single` (= `max_pages=1`); both given -> argparse error
  (mutually exclusive group). Help for `add`: `대상 추가: 로컬 폴더, GitHub 저장소 또는 웹사이트`.
- `model.write_agents`: if any configured source has `type == "site"`, append after the
  `docs.search` how_to row: `("how_to", "웹페이지 주소는 raw.<소스>__pages (url, path) 에 있고
  path 로 docs.chunks 와 조인한다.")`.
- `web.add_source`: `kind in ("folder", "github", "site")`; for site: target
  `website.normalize(target.strip())` (`ValueError` -> 400), `include` present -> 400,
  `max_pages = data.get("max_pages", 50)` must be `type(v) is int` and 1-500 else 400; pass
  `max_pages` to `sources.add`. The 400 message for bad type becomes
  `"type 은 folder, github, site 중 하나입니다."`.

## 8. GUI (minimum; no CSS, no new layout)

`index.html`:
- Third radio after GitHub: `<label><input type="radio" name="type" value="site"> 웹사이트</label>`.
- Target placeholder: `/절대/경로, owner/repo 또는 웹 주소` (no `://`, test forbids it).
- Give the include label `id="include-row"`.
- After the exclude label:
  `<label id="site-row" hidden>최대 페이지 수 (1이면 이 페이지만) <input type="number" name="max_pages" min="1" max="500" value="50"></label>`
  and `<p id="site-note" class="muted" hidden>같은 주소(호스트) 안의 하위 페이지만 수집합니다. 로그인이 필요한 사이트와 JavaScript로 그리는 화면은 지원하지 않습니다.</p>`

`app.js`:
- One function `typeChanged(kind)`: `verify-row` shown for `github` and `site`; `site-row`,
  `site-note` shown for `site`; `include-row` hidden for `site`. Call it from the existing
  `change` handler and after `form.reset()` with `"folder"` (replacing the two existing
  `verify-row` lines).
- Submit: add `max_pages: Number(fields.max_pages.value)` only when type is `site`; send
  `include` only when type is not `site`.
- `STAGES.crawl = "사이트 수집"`. Source badge:
  `{folder: "폴더", github: "GitHub", site: "웹사이트"}[s.type] || s.type`; for sites add a muted
  line `` `${s.max_pages === 1 ? "이 페이지만" : `최대 ${s.max_pages}쪽`}${s.network === "private" ? " · 내부망" : ""}` ``.
- Progress: `const pages = last("crawl")`; when running and `now && now.stage === "crawl"`,
  show `` `페이지 ${pages.done}/최대 ${pages.total} (${pages.source})` `` and a `<progress>`
  with the same values, in place of the file counter. Use `h()` only.

## 9. Tests (replace design section 7 where listed; otherwise as designed)

Fixture `open_site` (in `tests/test_website.py`): loopback `ThreadingHTTPServer` as designed;
`monkeypatch.setattr(website, "lookup", fake)` with `fake` mapping `site.test` (and any test
host) to `["127.0.0.1"]`; `monkeypatch.setattr(website, "classify", lambda ip: kinds.get(str(ip)))`
with a mutable `kinds = {"127.0.0.1": "public"}` the test may change; `website.DELAY = 0`.
No test resolves a real name; unpatched tests use IP literals and `localhost` only, and never
connect to a non-loopback address.

Changed / added:

- **4 (address classes, unpatched)**: table test of the real `classify`:
  `127.0.0.1, ::1, ::ffff:127.0.0.1, ::127.0.0.1, 0.0.0.0, 169.254.169.254, fe80::1, 224.0.0.1,
  240.0.0.1, 64:ff9b::7f00:1, 2002:7f00:1::1, fd00:ec2::254, 100.100.100.200` -> `None`;
  `10.1.2.3, 172.16.0.1, 192.168.1.1, 100.64.0.1, fd12::1, 198.18.0.1` -> `"private"`;
  `8.8.8.8, 2606:4700::1111, 64:ff9b::808:808, ::ffff:8.8.8.8` -> `"public"`.
  `sources.add` (verify False and True) fails for `http://127.0.0.1:<port>/`,
  `http://localhost:<port>/`, `http://[::1]:<port>/`, `http://2130706433:<port>/`,
  `http://169.254.169.254/`; the loopback server saw no request.
  `sources.add("http://10.255.255.1/wiki/", verify=False)` succeeds with `network: private`
  (no connection is made: verify is off).
- **5 (origin lock)**: page redirect to `http://10.0.0.1/`, to `evil.test` (fake lookup would
  map it to `127.0.0.1`), to the same host on another port, and `https`->`http`: each skipped,
  and `fake` lookup was **never called** for those hosts (record calls). Start page
  `http://site.test/` -> `http://www.site.test/`: `check` fails naming the final URL. Start
  page `/docs` -> `/docs/` (same origin): accepted, scope from `/docs/`. 6-hop chain skipped.
- **6 (rebinding / class change)**: entry `network: public`; after a good crawl set
  `kinds["127.0.0.1"] = "private"` -> next sync's crawl fails with the "바뀌었습니다" message
  (previous copy kept, design 13a path). Same with `network: private` -> crawl succeeds.
  `fake` returning `["127.0.0.1", "169.254.169.254"]` -> refused, server saw no request.
  `kinds = {"127.0.0.1": None}` mid-crawl (after page 1) -> later pages refused.
- **TLS (new, test 20)**: skip unless `shutil.which("openssl")`. Generate CA + server cert for
  `site.test` with `openssl` into `tmp_path`; serve HTTPS on loopback; patch `tls_context` to
  `create_default_context()` + `load_verify_locations(ca)`. Crawl `https://site.test:<port>/`
  works; with an unpatched `tls_context` the page fails with `인증서를 확인할 수 없습니다`.
  Also assert `website.py` source contains no `CERT_NONE`, `check_hostname = False`,
  `_create_unverified_context`.
- **12 (secrets)**: as designed; the page `/secrets-guide` is ingested; with
  `exclude: ["*.csv"]` on a site, `raw.<s>__pages` still exists.
- **15 (seam not user-reachable)**: `website.py` contains no `environ`/`getenv`; a
  `project.yaml` site entry at `http://127.0.0.1:<port>/` with `network: private` and
  `allow_private: true`, real `classify` -> source fails, server saw no request.
- **16 (add)**: as designed (with patched lookup), plus `network` recorded; `--max-pages` with
  a folder target -> error; `--single` and `--max-pages` together -> argparse error.
- **17 (API)**: as designed; also `type: site` response contains `network`.
- **18 (GUI path)**: as designed, writing the `project.yaml` entry directly with
  `network: private` (add would refuse loopback) -> sync through the API subprocess finishes,
  problems contain `소스 실패`, server saw no request.
- **21 (parser tail)**: `extract("<p>a</p>Q&A", base)` text ends with `Q&A`.

Unchanged: tests 1-3, 7-11, 13, 14, 19 of the design. All existing tests keep passing
unchanged.

## 10. README

- Diagram and section 3: website example, `max_pages`, `--single`, `sites/` cache, `network`
  field (shown, not edited by hand).
- Section 6 (security): intranet allowed for the entered host only; origin lock; never
  loopback / link-local / metadata; public->private change is an error (remove and re-add if
  intended); residual risk 3.7; TLS paragraph from 3.6 including the `SSL_CERT_FILE` bundle
  command; no proxy support (a company that forces an outbound proxy cannot crawl public
  sites); robots.txt always obeyed; limits table (design section 2).

## 11. Build order and acceptance

1. `website.py`: `normalize`, `classify`, `lookup`, `probe`, `addresses`, `tls_context`,
   `fetch` + tests 4-8, 20.
2. `extract` + tests 9, 21; `crawl` (robots, traps, storage, origin lock) + tests 1-3, 10-12.
3. sources / ingest / config / cli / model wiring, re-sync outcomes + tests 13, 15, 16.
4. Web API + GUI + tests 17-19.
5. Tables to CSV + test 14 (cut first if `website.py` would exceed 350 lines).
6. README.

Acceptance: design section 8 items 1-3, 5, 6, plus:
- No request ever reaches a `None`-class address, and no request ever leaves the entered
  origin, from CLI or GUI (tests 4-6, 15, 18 with the real `classify`).
- An intranet host entered by the user (private address) adds and syncs with no extra setting.
- A host recorded `public` that later resolves privately fails with the clear message.
- No code path disables TLS verification; a corporate CA works via the macOS System keychain
  or an `SSL_CERT_FILE` bundle.
- `website.py` <= 350 lines; `pytest -q` passes offline; existing 101 tests unchanged.
