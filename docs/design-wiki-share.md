# Design: sharing one wiki note (file, link from this PC, company server)

2026-12-13. Design only, no product code. Read against branch `wiki-blocks` (web.py `Guard`, `md.py`,
`wiki.py`, `wiki_assets.py`, `wiki_links.py`, `ingest.redact`, `wiki.js` `barOf`).
Three stages: **S1 file** and **S2 link** are specified to be built; **S3 server edition** is an outline.

## 0. Decisions in one screen

| # | Decision | Why |
|---|---|---|
| D1 | One server-side builder, `wiki_share.build()`, makes **one HTML file**. The download (S1), the preview, and the link (S2) all serve **those same bytes**. | What the person previewed is what leaves. One thing to attack-test. The browser never supplies HTML to be served. |
| D2 | The builder reads the **saved** page and masks it with `ingest.redact` before parsing, exactly as `wiki.detail` does for the screen. | Secrets never reach the file; nothing new to trust. |
| D3 | The file carries its own policy (`<meta http-equiv="Content-Security-Policy">`), has no `<script>`, no event attributes, and no address other than `data:image/*`, `https://`, `http://`, `mailto:` in `<a href>`. | It is opened from a mail attachment with no response headers to protect it. |
| D4 | S2 is a **snapshot**, never live. `공유본 갱신` rebuilds, previews again, keeps the link. | A live link would publish every autosave, including a secret pasted a second ago. |
| D5 | S2 is a **second socket and a second ASGI app** (`share_server.py`) that imports nothing from askdb and knows one route. The main app stays on 127.0.0.1 behind `Guard`, unchanged. | "Can reach nothing else" is true by construction and checked by a test on the import list. |
| D6 | S2 is off until the person turns it on in settings (one consent text), and each link is made by hand, with an expiry (no "never"). An environment switch lets a company forbid it. | Opt-in twice: the feature, then each note. |
| D7 | Plain HTTP, said so in the dialog. No self-signed certificate. | A warning page people are told to click through is worse than an honest label. |
| D8 | No new dependencies. S2 uses uvicorn (already there). Addresses come from the standard library. | Constraint. |

Not in S1/S2: sharing a folder, comments, passwords on links, editing by others (that is S3).

## 1. S1: the file

### 1.1 What goes in (`askdb/wiki_share.py`, new, pure except for reading the page and its pictures)

`build(project, rel) -> Built(data: bytes, name: str, report: dict, source_sha: str)`

1. `page = wiki.find(...)` (the path is only compared with the listing, as everywhere).
2. Body = `wiki.held_body(page)` with the two `<!-- askdb:auto:… -->` marker lines removed, then
   `redact(body, keep_lines=True)[0]`. The title is redacted too. Count of masks goes to the report.
3. **Front matter**: only `title` (as `<h1>` and `<title>`) and `updated` (a small line under the title).
   Never `sources` (they are file paths), `aliases`, `tags`, `built_from`, `auto_sha`, `status`.
3a. **근거 section** (source file names and quotes), found as the screen finds it (`wikitext.js evidenceRange`:
   the first line exactly `## 근거`, outside a code fence, up to the next `#`/`##` line): **left out** unless the
   dialog's checkbox `근거(출처 파일 이름·인용) 넣기` (off by default; shown only when the page has one) asks for
   it; each change rebuilds, so the preview follows. The report says which (`evidence`, `evidence_in`).
   A `## 메모` that holds only askdb's hint is left out too.
4. Wiki links `[[대상#제목|표시]]` (positions from `wiki_links.scan`, so code is skipped) become their label
   or target as plain text, Markdown-escaped. Relative `.md` links become their label. Both are counted.
5. Parse with `md.blocks`; inline with `md.inline(text, images=True)` (the one change to `md.py`: a
   keyword that makes an image a run `{"image": {"src", "alt"}}` instead of text; default off, so slides
   and xlsx are untouched). Own small emitter (not `md.to_html`, which writes links as "text (url)"):
   - links: `<a href rel="noreferrer noopener">` only when the URL matches `^(https?://|mailto:)`; else text.
   - pictures: `src` resolved from the page's folder by the rule of `wikiview.storedName`
     (exactly `assets/<20 hex>.<png|jpg|gif|webp>`); bytes from `wiki_assets.opened` (sniffed, ≤ 10 MB);
     written as `data:<type>;base64,…`; `alt|300` gives `width="300"`. Any other image address (http, a
     path, an SVG) is **not fetched**: it becomes the text `[그림: alt]` and is counted.
   - a picture listed in `local/wiki-retired.json` (asked to be erased) is never embedded: `[가려서 뺀 그림]`.
   - an uploaded HTML document (`assets/<20 hex>.html`, embedded or linked) is left out in v1: one line
     `첨부 HTML 문서는 공유 파일에 들어 있지 않습니다.` and counted (question Q2).
   - `> [!note] …` callouts as `<div class="callout note">` with the Korean word; `==표시==` as `<mark>`;
     task boxes as ☑/☐; every fence (html, slides, mermaid…) as `<pre><code>`; tags stay text.
   - tables inside `<div class="scroll">` (sideways scroll on a phone).
6. Shell: `<!doctype html><html lang="ko">`, charset, viewport, the CSP of D3
   (`default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'`),
   `<meta name="referrer" content="no-referrer">`, `<meta name="robots" content="noindex">`, one `<style>`
   (system fonts, `max-width: 46rem`, `img{max-width:100%;height:auto}`, light/dark by
   `prefers-color-scheme`, print rules), a footer `askdb에서 내보낸 노트 · 2026-12-13`.
   No project name, no file path, no user name, no version string.
7. Output tags are an allow-list: `h1–h6 p br strong em del code pre blockquote ul ol li hr table thead
   tbody tr th td div span mark a img` with attributes `class href rel src alt width` only. All text goes
   through `html.escape`. A final assert in the builder checks the allow-list (it fails closed: error, no file).

**Report** (shown in the dialog): bytes; pictures embedded (count, bytes); masks; wiki links turned to
text; things left out (HTML documents, outside pictures, retired pictures, pictures not found);
JPEGs that carry EXIF (presence of an `Exif` APP1 segment; not removed, see Q3); `source_sha`; sha256 of the file.

**Limits**: file ≤ 30 MB (refused above, with the largest pictures named); a note above 10 MB says
`메일 첨부 한도를 넘을 수 있습니다`. Build runs in `ctx.blocking`.

**Unsaved text / hidden pictures.** The file is made from the saved page. A picture hidden in the editor
replaces the original only when the page is saved (design wiki image edit §4). So `공유…` first calls
`saveNow(edit)`; if that fails, the dialog does not open: `저장하지 못한 글이 있어 공유할 수 없습니다.`
The original of an edited picture is never in the file because only names in the saved text are embedded.

**File name**: `wiki.file_name(title) + ".html"` (NFC, Windows-safe, Korean kept), sent with the existing
`web.attachment` (`filename*=UTF-8''…`).

### 1.2 Routes (main app, under `Guard`, all `/api/`)

| Route | Does |
|---|---|
| `POST {base}/wiki/share/build` `{path}` | builds; keeps the result in `hub.share["builds"]` (the newest 2, 10 minutes); returns `{build, name, report}` |
| `GET {base}/wiki/share/builds/{bid}` | the bytes, `text/html`, with `wiki_assets.DOC_HEADERS` (framed by the dialog in `<iframe sandbox>`) |
| `GET {base}/wiki/share/builds/{bid}/file` | the same bytes as an attachment with `DOWNLOAD_HEADERS` |

`bid` is `b[0-9a-f]{10}`. `web.py`: two patterns beside `DOC`/`DOC_FILE` so `Guard` keeps these headers.

### 1.3 UI (`wiki.js` ⋯ menu, new `wikishare.js`)

⋯ menu, after `인쇄`: **`공유…`** (icon `share`, key `wk-menu-share`), for every page.

Dialog `노트 공유`, two tabs: `파일로 내보내기` | `링크로 공유` (S2; hidden until S2 ships).

```
파일로 내보내기
[ 미리보기 (실제로 나가는 파일) ......................... ]
들어가는 것   글 · 그림 3개(1.2 MB) · 표
바뀌는 것     가린 비밀 2곳 · 위키 링크 4개는 글자로
빠지는 것     첨부 HTML 문서 1개 · 외부 그림 1개
주의          사진 1장에 촬영 정보(EXIF)가 남아 있을 수 있습니다. 그림 편집에서 한 번 적용하면 지워집니다.
              알려진 형태의 비밀번호·키만 자동으로 가립니다. 보내기 전에 미리보기를 확인하세요.
파일  매출_정의.html · 1.7 MB                                   [취소] [파일 내려받기]
```

`파일 내려받기` is an `<a download>` to the `/file` route. Toast: `파일을 내려받았습니다. 받은 사람은 askdb 없이 열 수 있습니다.`

## 2. S2: a link served by this PC

### 2.1 Pieces

| File | Role |
|---|---|
| `askdb/share_server.py` (new) | A raw ASGI callable, standard library only. `Table` (token hash → `Entry(path, expires_at, id)`), rate limiter, the one route. No import from `askdb`. |
| `askdb/share.py` (new) | The book: `local/shares.json` + `local/shares/<id>.html` per project; create, refresh, revoke, sweep; candidate addresses; starts and stops the listener; log writer. |
| `askdb/web_share.py` (new) | Main-app routes (§2.5), `routes(ctx)` like the other `web_*` modules. |

### 2.2 The listener

- Started only when the setting is on **and** at least one live link exists; closed when the last link
  ends, when the setting goes off, and in the main app's lifespan shutdown (also on the data-folder
  restart of `serve`). It is a second `uvicorn.Server` as a task on the same loop:
  `Config(app, access_log=False, server_header=False, lifespan="off", limit_concurrency=32,
  timeout_keep_alive=5, h11_max_incomplete_event_size=8192)`, signal handlers not installed
  (implementer: confirm with the pinned uvicorn that a second server does not take Ctrl+C; if it does,
  subclass and no-op `capture_signals`).
- **Bound to one address the person chose**, never `0.0.0.0`, never a public address (refused).
  Port fixed, default **8780** (setting); if taken, an error naming the port, not another port: a moved
  port would silently break every link sent.
- The app answers exactly `GET|HEAD /s/<token>` where token is 43 URL-safe characters
  (`secrets.token_urlsafe(32)`), looked up as `sha256(token)` in `Table`. Query string present, any
  other path, method, expired, revoked, unknown: **the same** 404 body (`링크가 없거나 기간이 끝났습니다.`);
  other methods 405. No redirects, no cookies, no CORS headers, no `OPTIONS`, no directory, no favicon.
- The file is streamed from `local/shares/<id>.html` in 64 KB chunks; the path comes from `Table`, never
  from the request. Expiry is checked on every request against the wall clock.
- Headers: `Content-Type: text/html; charset=utf-8`, CSP `default-src 'none'; img-src data:; style-src
  'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; sandbox`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`,
  `X-Robots-Tag: noindex, nofollow`, `Cross-Origin-Resource-Policy: same-origin`.
- No Host allow-list, on purpose: the listener has no cookie and no state to change, the token in the
  path is the only credential, so DNS rebinding gains nothing; and a host name or a Tailscale name must work.
- **Rate limits** (in memory): 60 requests/minute per client address, 600/minute in all; 20 misses in
  10 minutes from one address → 429 for 10 minutes. (256-bit tokens cannot be guessed; this is for noise.)

### 2.3 The book (`local/shares.json`, 0600)

`{"version":1,"items":[{"id","path","title","token_sha","created","expires","source_sha","file_sha",
"bytes","opens","last_open","addresses":n}]}`. At most 20 live links per project, 200 MB of snapshots.

- **The token is not stored**, only its hash. The link is shown when made and stays copyable while this
  askdb run lasts (memory). After a restart the row says `주소는 저장하지 않습니다` with `새 링크로 바꾸기` (Q6).
- Expiry choices: `1시간 · 1일 · 7일(기본) · 30일`. A sweeper (every 60 s and at start) deletes expired
  snapshots and rows.
- Revoke: out of `Table` first, then the snapshot file is deleted, then the row. Immediate.
- `공유본 갱신`: a new build (§1.2) replaces the snapshot atomically (`osdep.replace`); link and expiry stay.
- Note renamed or moved: the row follows (`wiki_fs.follow` hook, as pins do). Note deleted to the trash:
  its links are revoked, and the delete confirmation says so.
- After askdb starts, links are **멈춤** until the person presses `다시 켜기` (Q7): nothing listens on the
  network because of something done last week.
- Backups carry `local/`: they hold hashes and snapshots of notes they already hold in full. A restore
  never starts a listener.

### 2.4 Network reality, said in the UI

- **Addresses** (`share.addresses()`): `getaddrinfo(gethostname())`, the UDP-connect trick (no packet
  sent) for the main address, and `tailscale ip -4` only if that program is on PATH. Labels:
  `100.64.0.0/10` → `Tailscale (암호화됨)`, RFC 1918 → `사내·같은 네트워크`, loopback and `169.254/16`
  dropped, anything public shown disabled with `공인 주소로는 공유하지 않습니다`. Default: Tailscale if
  present, else the main private address. Every 30 s the bound address is checked; if it left
  (Wi-Fi changed, VPN off) the listener stops: `주소가 바뀌어 공유가 멈췄습니다.`
- **Windows firewall**: the first bind outside loopback makes Windows ask to allow askdb. askdb does not
  add a firewall rule and cannot see from inside whether one blocks it. The dialog says:
  `다른 PC에서 열리지 않으면 Windows 방화벽이나 회사 네트워크가 막고 있는 것입니다. 허용은 관리자 권한이 필요할 수 있습니다.`
  and shows `열림 0회` so the person sees whether anyone got through.
- **HTTP**: `이 링크는 암호화되지 않습니다(HTTP). 같은 네트워크의 통신을 볼 수 있는 사람은 내용도 볼 수 있습니다. Tailscale 주소는 Tailscale이 암호화합니다.`
- **When it stops**: `이 PC가 켜져 있고 askdb가 열려 있는 동안만 열립니다. 절전, 종료, 네트워크 변경 시 링크는 열리지 않습니다.`
- **Who can open it**: `링크를 아는 사람은 로그인 없이 누구나 봅니다. 링크를 보낸 메신저·메일에도 주소가 남습니다.`

### 2.5 Main-app routes (under `Guard`)

| Route | Does |
|---|---|
| `GET /api/share` | `{allowed, enabled, running, address, port, addresses:[{ip,label,kind,usable}], problem}` |
| `PUT /api/share` `{enabled, address, port, consent}` | saves to `settings.json` `share`; first `enabled:true` needs `consent:true`; starts/stops |
| `GET {base}/wiki/shares` | the rows (no token, no hash), `stale: source_sha != page sha`, `url` only for links made this run |
| `POST {base}/wiki/shares` `{build, expires}` | makes a link from a kept build → `{id, url}` |
| `POST {base}/wiki/shares/{sid}/refresh` `{build}` | new snapshot, same link |
| `POST {base}/wiki/shares/{sid}/rotate` | new token, old one dead → `{url}` |
| `DELETE {base}/wiki/shares/{sid}` | revoke |
| `POST /api/share/stop` | revoke nothing, close the listener (`모두 멈추기`) |

`allowed` is false when `ASKDB_SHARE=off` (or `share.allowed: false` in a settings file an admin
ships): the tab then reads `이 PC에서는 링크 공유가 꺼져 있습니다(관리자 설정).` and no route starts a listener.

### 2.6 Log (`local/share-log.jsonl`, 0600, 1 MB then one older file)

One line per answer: time, share `id`, client address, status, bytes. Never the path, the token, the
query, headers or the user agent. A miss is logged as `{"miss": true, address}` without the path.
uvicorn's access log is off. The token appears in no toast, no `/api/status`, no error text, no log.

### 2.7 UI

Settings › `공유`: switch `링크로 공유 허용` (off). Turning it on opens the consent text (the four
sentences of §2.4) with `이해했습니다, 켜기`. Below: address choice, port, list of live links of every
project with `끄기`, and `모두 멈추기`.

Dialog tab `링크로 공유`:

```
(설정이 꺼져 있을 때)  링크 공유가 꺼져 있습니다.  [설정에서 켜기]
미리보기 · 보고서 (파일 탭과 같은 것)
주소   ◉ 100.101.12.7  Tailscale (암호화됨)   ○ 10.20.3.44  사내·같은 네트워크
기간   [7일 ▾]
⚠ 이 링크는 암호화되지 않습니다(HTTP) … / 이 PC가 켜져 있고 askdb가 열려 있는 동안만 …
                                                          [링크 만들기]
(만든 뒤)  http://100.101.12.7:8780/s/…  [복사]   6일 23시간 남음 · 열림 0회
          노트가 공유한 뒤 바뀌었습니다. [공유본 갱신]      [새 링크로 바꾸기] [공유 끄기]
```

Page header: chip `공유 중 · 6일 남음` (or `공유 멈춤`) opening the dialog. Tree: a small link icon on shared notes.

## 3. Files

| File | Change |
|---|---|
| `askdb/wiki_share.py` | new: builder, report, allow-list check |
| `askdb/md.py` | `inline(text, images=False)` keyword only |
| `askdb/share_server.py`, `askdb/share.py`, `askdb/web_share.py` | new (S2); S1's three routes also live in `web_share.py` |
| `askdb/web.py` | import `web_share`; two header patterns in `Guard`; `Hub.share`; lifespan closes the listener |
| `askdb/web_wiki_tree.py` | delete → revoke; rename/move → follow |
| `askdb/backends.py` (settings) | `share: {enabled, address, port}` read/written with the rest |
| `askdb/static/wikishare.js`, `wiki.js`, `wikitree.js`, `settings.js`, `wiki.css` | dialog, menu item, chip, icon, settings section |
| `tests/test_wiki_share.py`, `tests/test_share_server.py`, `tests/test_web_share.py`, `tests/test_static.py` | §4 |
| `README.md`, `docs/design-wiki-share.md` | the honest list of §2.4 |

## 4. Attack list and tests

| # | Attack / failure | Defence | Test |
|---|---|---|---|
| A1 | Secret in the note leaves in the file | redact before parse; title too | fixture with every `SECRET_PATTERNS` kind in body, table cell, code fence, link URL, alt, title → none in bytes; mask count right |
| A2 | Script in the file (`<script>`, `onerror=`, `javascript:` link, raw HTML in Markdown, html fence) | escape everything; allow-list; URL scheme rule; meta CSP | parse output with `html.parser`: tags/attributes ⊆ allow-list; no `href` outside the three schemes; hostile fixture |
| A3 | File calls out (tracking pixel, remote image, font, CSS `url()`) | only `data:image` embedded; no user CSS; CSP | no `http` in any `src`; style block is constant; outside image becomes text |
| A4 | Other notes leak (wiki link targets resolve, backlinks, tree, front-matter paths) | links → text; only title/updated from front matter | second note's body and `sources` paths absent |
| A5 | Path tricks in picture address (`../../local/…`, absolute, `%2e`, a `.html` asset, symlink) | `storedName` rule + `wiki_assets.opened` (listing compare, sniff) | each becomes `[그림: …]`; nothing read outside `wiki/assets` |
| A6 | Original of a hidden picture leaves | save first; only names in saved text; retired names never embedded | edited page: old name's bytes absent; retired name refused |
| A7 | Uploaded hostile HTML leaves | left out in v1 | bytes of the document absent; line present |
| A8 | Huge note or pictures (memory, mail) | 30 MB cap; 2 builds kept, 10 minutes | over cap → 413 with names; third build evicts the first |
| A9 | Share listener reaches askdb (`/api/…`, `/static/…`, `/`, other project) | separate app, one route | `share_server.py` AST imports ⊆ standard library; every main-app route path and `/static/app.js` → the 404 body; main app's cookie ignored |
| A10 | Guessing or enumerating links | 256-bit token, hash lookup, same 404 for all, limiter | unknown/expired/revoked/wrong-length/with query → identical bytes and headers; 21st miss → 429 |
| A11 | Token leaks (logs, Referer, history, cache, status API) | §2.6; `no-referrer`; `no-store`; hash on disk | grep log, `shares.json`, `/api/status`, all replies except create/rotate for the token; headers asserted |
| A12 | Link outlives intent | expiry on every request; sweeper; revoke deletes file; trash revokes; restart = 멈춤 | clock moved past expiry → 404 and file gone; revoke → 404 at once; delete note → 404 |
| A13 | Listener on the wrong network | one chosen address; public refused; never `0.0.0.0`; stop when the address leaves | bind refusal for a public address; socket's `getsockname` is the chosen one |
| A14 | Main `Guard` weakened | untouched: still 127.0.0.1, token cookie | existing `test_web.py` unchanged and green; share port answers nothing of the main app and vice versa |
| A15 | Another site makes the person's browser create a link (CSRF) | management routes are `/api/` behind `Guard` (Origin, cookie, JSON) | cross-origin `POST …/shares` → 403 |
| A16 | Slow or many connections tie up askdb | `limit_concurrency`, header size cap, keep-alive 5 s, streamed file | 33rd concurrent → 503; 9 KB header → 400 |
| A17 | Method/path smuggling (`//s/…`, `/s/x/..`, encoded slash, `POST`, absolute-form) | exact match on the raw path | table of paths → 404/405 |
| A18 | Admin forbids sharing | `ASKDB_SHARE=off` | no listener can start; UI text |

Manual (no JS runner; report done / not done): file opens from mail on iPhone and Android, Korean name
intact on Windows/macOS download, wide table scrolls, dark mode, print; link opens from a second PC on
the LAN and over Tailscale; Windows firewall prompt appears and the text matches; laptop sleep and Wi-Fi change.

## 5. Implementation order (each step leaves the suite green)

1. `md.inline(images=)` + tests. 2. `wiki_share.build` + A1–A8. 3. Build/preview/file routes + `Guard`
patterns. 4. Dialog, menu item, file tab → **S1 ships** (about 3 days).
5. `share_server.py` alone with A9, A10, A16, A17. 6. `share.py` book, sweeper, addresses. 7. Listener
start/stop in lifespan + settings + `ASKDB_SHARE`. 8. Routes, log. 9. Link tab, chip, settings section,
delete/rename hooks. 10. Manual network matrix on a company PC → **S2 ships** (about 5–6 days;
unverified on the company network until step 10 is done there, and to be reported as such).

## 5a. S2 as built (2026-12-14)

The server edition (S3) is dropped by the owner. S2 follows §2 with these differences:

- The switch, address and port are in `share.json` beside `settings.json` (not inside it), so that the
  AI settings route can never turn sharing on. `"allowed": false` there is the administrator's switch.
- The log is one `share-log.jsonl` in the same folder (a miss belongs to no project).
- `다시 켜기` is per link; 설정 > 공유 also has `모두 다시 켜기`.
- Tailscale's address is found by the same UDP trick (toward 100.100.100.100); no program is run.
- A revoke deletes the snapshot first; the listener reads the file in pieces and holds no handle, so no
  delete hook is needed in the routes (`wiki_fs.follow` calls `share.follow`).
- The listener caps open connections at 64, cuts one that sends no whole request in 10 s, and any after 10 min.
- Where it is refused: only a server that is not this PC's own (`control.local_child` is false: the daemon for another
  PC, `control.remote`, or a tunnel's Unix socket, `control.socket_path`). `askdb web` and the desktop app's own child
  (`--control-stdio`, a loopback TCP port) are this PC's server and share like `askdb web`; the same rule gates
  `다른 PC에서 열기` (`web.lan_socket`, `web_access`). (0.8.9 refused every `Control`, which shut the app out.)
- Not built: the link icon in the tree. Not done: the manual network matrix (step 10); hiding part of a
  picture does not reach a snapshot already made (the note is marked changed; 갱신 or 끄기).
- A picture erased for good (the edited picture's original, `wiki_assets.reap`) ends every link whose
  snapshot embeds it. A kept-alive connection has the same 10 s for each next request as a new one.

### 5b. Modes, codes, QR (share-ip2)

- `share.json` `mode`: `personal` (default; one adapter of this PC), `tailscale` (only the Tailscale IPv4, found by the
  read-only `tailnet.status`; never installed, started or configured by askdb), `open` (0.0.0.0, only after the person
  confirmed in this run: `Sharing.open_confirmed`, memory only, `POST /api/share/open-confirm`, this PC only).
- A link may carry an access code: a salted scrypt (or PBKDF2) hash in its row, a form page and a per-run signed cookie in
  `share_server` (still stdlib only). The code is never kept or logged.
- `Table.hosts`: the listener answers only a Host it was given (bound address, typed host, Tailscale address and name,
  in open mode every address of this PC); else 421 (DNS rebinding).
- A link whose address changed keeps its key: `address_auto` follows the PC's recommended address, a Tailscale address is
  followed, `POST .../readdress` rewrites the row's host (needs the key of this run).
- QR codes are made by `askdb/qr.py` (byte mode, level M, versions 1-10) and drawn by `static/qrcode.js`.
- Dashboards: `dash:<id>` paths, built from the HTML export page; the links end when the dashboard goes to the trash.

## 6. S3: company server edition (outline only)

**Dropped by the owner (2026-12-14). Kept for the record.**

**Stages, in order of effort**

| Stage | What | Rough size |
|---|---|---|
| E0 | Owner decisions below; threat model; pick the pilot team | 1–2 weeks, mostly not code |
| E1 | **Publish server**: a small company-hosted service that stores S1 files pushed from askdb (`회사 서버에 올리기`, third tab) and shows them to signed-in colleagues. Read-only. The PC need not stay on. | 2–3 weeks |
| E2 | **Shared wiki**: accounts, folders with viewer/editor rights, notes stored on the server, save conflicts and history as today | 2–3 months |
| E3 | **Shared askdb**: questions against shared sources, per-user or per-team keys and database rights, audit log, quotas | longer; gated by the security review |
| E4 | Operations: backup/restore, upgrades, monitoring, retention, admin screen, licence | alongside E2–E3 |

**The owner must decide**

1. Sign-in against what: company SSO (OIDC/SAML), AD/LDAP, or accounts kept by askdb. Who may sign in at all.
2. Model keys: one company key or one per user (cost, consent, whose usage it is). Still no vendor names in the UI.
3. Database credentials: each user's own (the database enforces rights) or one service account (askdb must).
4. Permissions: unit (project, folder, note), roles, who can share outside a team, default visibility.
5. Where it runs: on-premises VM or container, or a cloud tenant; OS; TLS certificate from the company PKI; behind which proxy; data residency.
6. Security review: who does it, what must pass before a pilot (penetration test, code review, dependency audit), who owns incidents.
7. Storage: files as today, or a database; how much simultaneous editing is needed (conflict notice vs. live co-editing).
8. Commercial: licence, support, update channel, whether the desktop edition stays free-standing.

**Carries over from S1/S2**: the builder and its allow-list (the published form), secret masking and the
report/preview, the share book (id, expiry, revoke, opens), the isolated read-only serving app (it
becomes the viewer, with sign-in in front), the headers, the attack tests, the dialog (a third tab).

**Does not carry over**: `Guard` (one token, loopback, one user) → sessions, CSRF tokens, a rights check
on every route; the one-writer assumptions (`hub.edit`, `location.hold`); local paths in settings;
"the PC is the server". None of S3 writes to github.com.

## 7. Open questions for the owner (default holds until answered)

| # | Question | Recommended default |
|---|---|---|
| Q1 | The file is drawn by a server-side renderer, so it can differ slightly from the screen (tags as text, every fence as code). Acceptable? | Yes; the preview shows the real file. |
| Q2 | Uploaded HTML documents inside a note: include in the file? | No in v1: one line says they are left out. Including them (sandboxed `srcdoc`) is a later tick. |
| Q3 | Photos may carry EXIF (place, device). Strip, or warn? | Warn in the report and point to the picture editor (applying an edit re-encodes without metadata). Stripping by hand risks turned photos. |
| Q4 | Size: refuse above 30 MB, warn above 10 MB? | Yes. |
| Q5 | Link expiry choices 1시간/1일/7일/30일, default 7일, no "never"? | Yes. |
| Q6 | Store only the hash of a link, so it cannot be copied again after a restart (a new link is made instead)? | Yes: backups and the disk never hold a working link. |
| Q7 | After askdb restarts, links stay 멈춤 until `다시 켜기`? | Yes. Auto-resume is a setting later if it annoys. |
| Q8 | Fixed port 8780, error if taken? | Yes. |
| Q9 | Offer the plain company-LAN address at all, or Tailscale only? | Offer both, Tailscale first, public addresses refused. |
| Q10 | HTTPS: plain HTTP with the honest label; later let a company give its own certificate and key in settings? | Yes; no self-signed certificate. |
| Q11 | Keep client addresses in the local log (who opened)? | Yes, on this PC only, 1 MB cap; shown as counts. |
| Q12 | Kill switch `ASKDB_SHARE=off` for company IT, and is link sharing in the sold build at all or a licence option? | Switch yes; in the build, off by default. |
| Q13 | Listener in the same process (separate app and socket) or a child process? | Same process: simpler on Windows and in the packaged exe; isolation is tested by imports and routes. |
| Q14 | A note moved to the trash revokes its links? | Yes, and the confirmation says so. |
| Q15 | S3: start with E1 (publish server) once sign-in (item 1) and hosting (item 5) are decided? | Yes; it reuses S1 whole and is the smallest thing a security review can pass. |
