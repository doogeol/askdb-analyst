# askdb 0.7 addendum B: diff, media and links in the chat; numbered evidence (designer, 2026-12-12)

Base: branch `v07` (0.7.0 implemented, unreleased, 1017 tests). `v07 §n` = `docs/design-v07.md`.
Where this document differs from it, this document wins. Marks as there: **[verified]** = read in
the code today, **[unverified]** = reasoned, checked in the named QA step.

Request (owner, 2026-12-12): in the chat (A) "diff 해줘" shows the real diff, (B) "사진·동영상·링크·
웹사이트 열어줘" shows them, (C) evidence is marked NotebookLM-style: small numbers at the words
they support, the actual content at the end of the answer.

## 0. Decisions

| # | Decision | Why |
|---|---|---|
| E1 | The model never carries content. It **points** with a ```` ```show ```` block in its answer (one line per thing); the server resolves each line with the existing modules and stores the result in the entry; the browser draws it with the existing components. | Exact content (`diffs`, files on disk), identical in tool and text mode (it is answer text: no new tool, `textmode.py`, `mcp_server.py`, `cli_opencode.py` untouched **[verified: `textmode.read` only acts on `json`/`sql`/bare fences]**). |
| E2 | The sentence that teaches `show` is a note (`Extra.notes`) added **only** when the question passes a keyword gate. A question that does not pass is sent byte-identical to 0.7.0. | Company-verified path. |
| E3 | If the gate passed and the answer has no `show` block, the server tries a deterministic **guess** from the question (two attachments, two file names, two branch names, typed URLs). | A model that ignores the note (text mode) still gives the diff. |
| E4 | Images and videos are the first **originals** the server sends to the browser (reverses v07 D6 for an allow-list of types). Only files listed by the sync in a new table `docs.media` can be asked for; the path joined to the disk is the table's, never the request's. | Media are not in the warehouse and cannot be redacted; a photo is only useful as itself. Same machine, same user, same session cookie. |
| E5 | A link is a card. Nothing opens without a click. One click when the server knows the address (typed in the question, or a page of a registered website); otherwise the existing confirmation dialog. No fetch, no preview, no host list: intranet hosts work as any other. | "A document must not be able to open anything"; exfiltration warning of 0.6 kept for unknown addresses. |
| E6 | Evidence numbers are **the server's**: snippet `n` = 1…k in the order supplied; `k+1` = the result of the final SQL; references written the `DOCS_RULE` way get the next numbers when the server finds the file. The entry stores the list with the text; the browser draws a marker only for a number in that list. | Verifiable; never a made-up number. |
| E7 | The only prompt change of C is inside the snippet block (an `"n"` key per line and one sentence in its head). No snippets → no change. `DOCS_RULE`, `SYSTEM`, `FORMAT`, `RULES` are not edited. Switch `cite` (설정, default on; `ASKDB_CITE=0`) restores 0.7.0 bytes. | Minimal; reversible on the company PC. |
| E8 | CSP gains exactly `media-src 'self'` (video falls under `default-src 'none'` today **[verified `web.HEADERS`]**). Nothing else changes; no host is added. | Needed for `<video>`. |

New stdlib imports: **none** (`re json os pathlib secrets urllib.parse` are in use at v0.5.0).
New third-party: none. `starlette.responses.StreamingResponse` is a class of a module askdb imports
since 0.5.0; work order §0 has the one-line check in the repacked executable.

Entry keys added (all optional; 0.7.0 and 0.6 keep unknown keys and show a `show` fence as a code
block): `shows`, `evidence`. Settings key added: `cite: bool`. Warehouse table added: `docs.media`.

### 0.1 Reviewer resolutions (2026-12-12, binding; they win over the text below)

- **R-a Who decides `cite`.** `cite` is a keyword argument with default **False** on
  `ask_cli`, `ask_once`, `run_loop`, `find_snippets`/`snippet_block` and `web.answer`. Only the
  chat question (`web.run_ask`) passes `cite=agent.citing(settings)`. `ask_cli` does **not** read
  the setting itself (this replaces "ask_cli reads it from the settings it already loads").
  Consequences, all behaviour, not only test lines: evaluations (`web_evals` → `web.answer`
  without `cite`) and `askdb ask` always send the 0.7.0 bytes and bind no evidence; the answer
  hook `cite.hook` returns `{}` when `answer.cite` is False and no `ref` item is found.
- **R-b One set of goldens.** The 0.7.0 bytes live only in `tests/test_scope.py` (`TOOL`,
  `TEXT`); `test_cite.py` and `test_show.py` import them, never copy them. `test_scope.py` stays
  unedited (it calls `ask_cli` without `cite`, so it is already the 0.7.0 pin); the fixture line
  of §6 is dropped. `test_cite.py` pins: `cite=False` → `TOOL`/`TEXT` byte for byte; `cite=True`
  → the golden with `"n": 1, ` after `{` of the snippet line and the sentence appended to the
  head line (derived from `TOOL`/`TEXT` by those two replacements, plus one literal assertion
  of the sentence); a chat question through `run_ask` with `ASKDB_CITE=0` or `cite: false` in
  the settings → `TOOL`/`TEXT`. `test_show.py`'s goldens run through `run_ask` with
  `ASKDB_CITE=0`, so they pin only the note.
- **R-c Media originals** (E4) accepted: the user's own files on their own local server. The
  route is read-only, takes only paths listed in `docs.media`, never serves SVG (nor HTML, PDF,
  audio), has no directory listing, and the README says so next to the secrets rule. Text
  redaction is unchanged everywhere.

---

## 1. `show`: the one way an answer shows something (`show.py`, `web_show.py`)

### 1.1 The block

A top-level fence with the language `show`; each non-empty line is one request:

```
diff: shop/src/a.py -> shop/src/b.py
git: api-server main -> feature/login
git: api-server main -> feature/login -- src/order/OrderService.java
file: shop/docs/architecture.png
link: https://wiki.corp.example/page
```

Parsing (`show.parse(body) -> list[Request]`, pure): key before the first `:` (case-insensitive,
`diff git file link`; anything else → error item); sides split at the first ` -> `; for `git` the
left part is `{source} {rev}` split at its **last** white space (a source name may hold spaces, a
rev cannot), the right part is `{rev}` or `{rev} -- {path}`. A file is named `{source}/{path}`
where `{source}` is the longest configured source name followed by `/`. At most **8** lines per
answer are resolved; the rest become error items "한 답에 8개까지 보여 줍니다".

### 1.2 The note and its gate (the only prompt change of A and B)

`show.wanted(question) -> set[str]` (`"diff"`, `"open"`), regular expressions, verbatim:

```
DIFF = (?i)(?<![A-Za-z])diff(?![A-Za-z])|디프|브랜치|(?<![A-Za-z])branch|커밋|(?<![A-Za-z])commit
       |(?:파일|코드|소스|[\w-]+\.[A-Za-z]{1,5}(?![A-Za-z])).{0,40}(?:비교|차이|바뀐|달라진|변경)
       |(?:비교|차이|바뀐|달라진|변경).{0,40}(?:파일|코드|소스)
OPEN = (?i)(?:사진|이미지|스크린샷|동영상|영상|비디오|링크|사이트|홈페이지|웹페이지|url|https?://\S+)
       .{0,30}(?:열어|띄워|보여|틀어|재생|open)   (and the same with the two halves swapped)
```

Must **not** pass (pinned by a test table): "지난달과 이번 달 매출 차이", "지역별 매출 비교해 줘",
"그림으로 보여줘", "주소별 주문 수", "월별 매출 추이 보여줘", "환불 금액은?", "버전별 사용자 수 비교".

When the set is not empty, the extra hook of `web_show` returns one note (`SHOW_NOTE`, fixed text;
then one line per fact the server has at hand without running git):

```
[보여 주기] 사용자가 diff·사진·동영상·파일·링크를 보여 달라고 하면 answer 에 ```show 블록을 넣는다. 한 줄에 하나:
diff: 자료/경로 -> 자료/경로 · git: 자료 브랜치 -> 브랜치 · file: 자료/경로 · link: https://주소
내용은 프로그램이 채워 화면에 그린다. diff 내용이나 파일 내용을 직접 옮겨 적지 마라. 사진·동영상 목록은 docs.media (source, path) 에 있다.
Git 자료: api-server, web-app            ← only when "diff" passed and such sources exist (≤ 10)
첨부한 파일: attachments/a.py, attachments/b.py   ← only when the question has attachments
```

Kill switch: environment `ASKDB_SHOW_NOTE=0` (no note; the guess of §1.4 still works). The hook is
web-only: `askdb ask` and evaluations never get the note (stated).

### 1.3 Resolving (`show.resolve(project, hub, text, question, attachments) -> list[Group]`)

Runs in a worker thread through a new seam `ctx.answer_hooks` (work order S0) after the answer
arrived and before the entry is written; a failure is logged and yields no group (an answer is
never lost to it). Budget 30 s in all, 200 000 characters of patch text per answer.

`entry.shows = [Group]`; `Group = {"guessed": bool, "items": [Item]}`; group `i` belongs to the
`i`-th top-level `show` fence in `md.fences` order (the rule the `html` index already follows);
a guessed group has no fence and is last.

| Line | Checks, in order | Item |
|---|---|---|
| `diff:` | both files in the warehouse → `diffs.file_text` → `diffs.unified(…, 3)` (redacted, limits of v07 §5.2) | `{"kind":"diff","by":"files","title","files":[1],"patches":[Patch],"left":0,"sides":{"a":Side,"b":Side}}` |
| `git:` | source git-backed (`sources.git_root`); revs through `diffs.compare_git` **only** (so `check_rev`, `commit_of`, 40-hex, hidden files, `--no-ext-diff …` all apply unchanged); a name not in `refs` is retried once as `origin/{name}`; without `-- path`: the file list, then patches of the first files that are not hidden, not binary and ≤ 20 000 changed lines, until 10 files, the character budget or the time budget; `left` = files without a patch | same with `"by":"git"`, `files` = the whole list (≤ 300, then `"more": n`) |
| `file:` | row in `docs.media` → `{"kind":"image"\|"video","source","path","bytes"}`; else row in `docs.files` → `{"kind":"file","source","path","lines"}` (a card that opens the source panel) | |
| `link:` | §3.1 | `{"kind":"link","url","host","known":"question"\|"source"\|null}` |
| anything that fails | | `{"kind":"error","line": ≤ 200 chars,"message"}` |

`Patch = {"path","lang","text","truncated","note"}` as v07 §5.2. `Side` as the `POST …/diff` body,
so "비교 화면에서 열기" can prefill 자료 › 비교. Messages (Korean, shown as an info callout with the
line): "이 파일은 지금 자료에 없습니다" · "Git 저장소가 아닌 자료입니다" · "브랜치 ‘x’를 찾지 못했습니다.
있는 브랜치: main, dev, … (최대 20개)" · "이 커밋은 askdb가 받아 둔 범위(최근 2000개)에 없습니다" ·
"동기화하면 사진과 동영상을 볼 수 있습니다" (no `docs.media`) · "http, https 주소만 엽니다".

Git stays read-only: `resolve` calls only `diffs.compare_git` and `sources.refs` (`for-each-ref`,
`log`, `diff`); it never fetches. A branch that exists only on the remote is an error item naming
"자료 › 비교 › 원격 브랜치 불러오기". `READ_ONLY` is not edited.

`web_diff.py`: `text_result`, `git_result`, `repository`, `entry_of`, `lang`, `label` move to module
level with `(project, …)` signatures and raise `diffs.DiffError` (no behaviour change;
`tests/test_diffs.py` passes unedited). `show.py` calls them.

### 1.4 Guess (E3)

Only when `wanted(question)` is not empty **and** the answer has no top-level `show` fence.
`show.guess(project, question, attachments) -> list[str]` returns show lines, resolved as §1.3
into one group with `guessed: true`; nothing certain → no group.

1. `"diff"` and exactly two attachments → `diff: attachments/{0} -> attachments/{1}`.
2. `"diff"`: tokens `[\w./@-]{3,200}` of the question that name **exactly one** `docs.files` row
   each (full `source/path`, else unique base name); exactly two such → `diff:` in question order.
3. `"diff"`: tokens that are a ref name (or `origin/{token}`) of **exactly one** git-backed source,
   two of them, same source → `git: {source} {a} -> {b}`.
4. `"open"`: each `https?://` address typed in the question (≤ 4) → `link:`; tokens that name
   exactly one `docs.media` row → `file:`.

### 1.5 Provenance on screen

- Resolved diff: header chip "askdb가 계산한 diff"; guessed group: line "질문에서 찾은 대상으로 askdb가
  보여 드립니다." above it.
- A ```` ```diff ```` fence the model typed (v07 §5.3, kept): chip "모델이 적은 diff · 원본과 다를 수
  있습니다". So a retyped copy can never pass as the real one.

---

## 2. Media (`ingest.py`, `uploads.py`, `web_media.py`)

### 2.1 What the sync records

`MEDIA_EXT = {.png .jpg .jpeg .gif .webp .bmp .mp4 .m4v .webm}` (constant in `ingest.py`).
`Loader.file`: such a file is written to `docs.media(source VARCHAR, path VARCHAR, ext VARCHAR,
bytes BIGINT)` instead of the `agents.skipped` row "지원하지 않는 형식 또는 크기". The walk is
today's, so secret names, `exclude`, `include`, `SKIP_DIRS`, links and online-only files never get
a row **[verified `ingest.walk`]**. The table is created with `docs.files`; the quick sync creates
it when missing (`CREATE TABLE IF NOT EXISTS`). `agents.root` is **not** edited (text mode puts it
into every prompt **[verified `textmode.CATALOG`]**). Website sources have no media (the crawler
keeps pages only).

Bundles: `uploads.ACCEPTED |= MEDIA_EXT`, with the signature of §2.2 checked at upload (wrong
signature → "지원하지 않는 형식"); the 50 MB per-file limit stays (a longer video belongs in a
folder source). `uploads.listing`: a path in `docs.media` is `ready`. The attachment note
(`web_material`) says for such a path: "사진·동영상. 내용은 읽을 수 없다. 보여 달라고 하면 show 블록의
file: 로." (a note that only exists when something is attached).

### 2.2 The route

`GET /api/projects/{id}/media?source=&path=` (read-only; session cookie and the `Guard` rules of
every `/api/` GET; `<img>`/`<video>` are same-origin requests).

1. `source`, `path` usable (`files.usable`), source configured, type not `site`.
2. The row `(source, path)` exists in `docs.media` (values through `ingest.lit`) → its `path`
   string is used from here on. No row → 404 `not_found` "이 파일은 지금 자료에 없습니다".
3. `ext` in `MEDIA_EXT`; `diffs.hidden(path, entry)` is None (rules may have changed since sync).
4. Root without network or writing: new `sources.local_root(project, entry) -> Path | None`
   (folder → its path; `files` → `uploads.bundle_dir`; `github` → `repos/<dir>` with `resolve`'s
   name check, **no** clone, fetch or reset). Target = root + the row's segments (each non-empty,
   not `.`/`..`, no `\`, no `:`); no component is a link (`osdep.is_link`); `target.resolve()
   .is_relative_to(root.resolve())`; a regular file.
5. Size: image ≤ 30 MB, video ≤ 2 GB → else 413 "너무 커서 여기서 보여 줄 수 없습니다".
6. Signature of the first 16 bytes matches the extension's family: PNG `\x89PNG\r\n\x1a\n` · JPEG
   `\xff\xd8\xff` · GIF `GIF87a`/`GIF89a` · WebP `RIFF????WEBP` · BMP `BM` · MP4/M4V `ftyp` at
   offset 4 · WebM `\x1a\x45\xdf\xa3`. Mismatch → 415. **SVG, HTML, PDF and audio are never served.**

Response: `Content-Type` from a fixed table (`image/png image/jpeg image/gif image/webp image/bmp
video/mp4 video/webm`; never `mimetypes`, never sniffed: `nosniff` is global), `Content-Disposition:
inline; filename*=UTF-8''…`, `Accept-Ranges: bytes`, the global headers (so the strict CSP also
covers a direct visit), `Cache-Control: no-store` (global for `/api/`). `Range`: one range
(`bytes=a-b`, `a-`, `-n`) → 206 + `Content-Range`; unsatisfiable → 416 with `Content-Range: bytes
*/size`; several ranges or a malformed header → 200 whole. Body = `StreamingResponse` over a
generator reading 256 KB blocks from an open file (closed in `finally`); `HEAD` supported. Written
by hand because the repacked executable carries the Starlette of 0.5.0, whose `FileResponse` may
not know `Range`.

### 2.3 On screen (`show.js`)

- Image: card with `<img src=route loading=lazy decoding=async alt={path}>` (max-height 480 px,
  `object-fit: contain`), caption `{source}/{path} · {size}`, `크게 보기` (a `<dialog>` in the app,
  Esc closes; no new window). Load error → "사진을 불러오지 못했습니다. 동기화한 뒤 파일이 바뀌었을 수
  있습니다."
- Video: `<video controls preload="metadata" src=route>`; **never** `autoplay`; caption as above.
- File (text): card `{source}/{path} · {lines}행` + `열기` → source panel (v07 §6).

---

## 3. Links and websites (`show.py`, `show.js`, `app.js`)

### 3.1 Server check (`show.link(project, question, url)`)

`urllib.parse.urlsplit`: scheme `http`/`https`; a host; ≤ 2 000 characters; no white space, control
or bidi characters; **no user-info** (`user@host` refused: "주소에 계정 정보가 있어 열지 않습니다").
No DNS, no request, no allow/deny list (single-label intranet names, IP addresses and ports are
fine). `known` = `"question"` when the exact address occurs in the question; `"source"` when it is
a `url` of a registered website's `raw.<source>__pages`; else `null` (the model or a document
wrote it).

### 3.2 Card

```
┌ 🔗 wiki.corp.example                                   [새 창에서 열기] [주소 복사] ┐
│   https://wiki.corp.example/space/page?id=12                                        │
│   질문에 적은 주소 │ 등록한 웹사이트의 페이지 │ ⚠ askdb 밖의 주소 · 열기 전에 확인합니다 │
```

Host = `new URL(url).hostname` (punycode for IDN), address shown as `openExternal` shows it today
(decoded only when free of hiding characters). The button is a `<button>`, not an `<a href>`.
`known` → one click: `app.openExternal(url, {direct: true})` = `window.open(url, "_blank",
"noopener,noreferrer")`. `known: null` → today's "외부 주소 열기" dialog. Markdown links in the answer
text keep today's behaviour (dialog).

**No auto-opening, by construction**: `window.open` exists only in `app.js` (static test), and
`openExternal` is reached only from `click`/`keydown` handlers; `show.js` and `cite.js` are added
to the "no `window.open`, no `localStorage`" test. No `<a href>` to an external address, no
`<meta refresh>`, no frame (CSP `frame-src 'self'`), no prefetch. Rendering a card requests
nothing from the address.

### 3.3 The desktop "app" window

askdb's window is Edge/Chrome started with `--app=` and the user's default profile **[verified
`web.open_window`: no `--user-data-dir`]**. `window.open(…, "_blank", "noopener,noreferrer")` from
it opens the address in an **ordinary browser window (a tab with the address bar) of the same
browser and profile**, so intranet single sign-on of that profile applies; askdb's window stays.
**[unverified]** on the company PC's Edge build (QA-P3). `주소 복사` is always on the card, which is
the fallback if policy blocks new windows. Not built unless QA-P3 fails: a server route that calls
`webbrowser.open` (it would let any page script of askdb open addresses without the browser's
user-gesture rule).

---

## 4. Numbered evidence (`agent.py`, `backends.py`, `cite.py`, `cite.js`)

### 4.1 Prompt (the whole change)

`agent.find_snippets(project, question, only) -> list[dict]` (`{"n","source","path","lines",
"content"}`; today's search and windowing) and `agent.snippet_block(found, cite, sql_n) -> str`;
`search_docs` stays as a wrapper with today's signature and output (`cite=False`).

With `cite` on **and** at least one snippet, the block differs from 0.7.0 in exactly two ways:

- every JSON line starts with `"n": 1`, `"n": 2`, …;
- the head gets one more sentence (k = number of snippets):
  `조각을 근거로 쓴 문장 끝에는 그 조각의 n 을 [1] 처럼 붙이고, 최종 SQL 결과가 근거인 문장 끝에는 [{k+1}] 을 붙이세요.`

No snippet (most data questions) or `cite` off → byte-identical to 0.7.0. Text mode gets the same
block through `converse(context=…)` **[verified]**; nothing else in `textmode.py` changes.
`agent.citing(settings) -> bool`: `ASKDB_CITE` in `0`/`off` → False; else `settings.get("cite",
CITE_DEFAULT)` (`agent.CITE_DEFAULT = True`, the one constant QA-P1 may flip). `ask_cli` reads it from the settings it already loads; `run_loop` gets `cite=` from its
callers. `Answer` gains `evidence: list[dict]` (the snippets with `n` and text) and `cite: bool`.

`agent.digest_text` removes `[n]`/`[n, m]` markers when the answer had evidence, so the next
question's history carries no stale number (a change only to a conversation that already used
citations).

### 4.2 Binding (`cite.bind(project, answer) -> list[Evidence]`, answer hook, worker thread)

`entry.evidence = [Evidence]`, `Evidence = {"n", "kind": "doc"|"sql"|"ref", "source", "path",
"lines", "text"}` (`sql` has only `n` and `kind`: its content is the entry's `sql` and `result`).

1. `doc`: the supplied snippets, `n` = 1…k, `text` = what the model was given (redacted, ≤ 1 200).
2. `sql`: `n = k+1`, present when the answer has a final SQL **and** snippets were numbered.
3. `ref`: inline code spans of the answer (outside fences) of the form `{known source}/{path}`
   `[:a[-b]]` (the `DOCS_RULE` format, `ask.js` `REFERENCE`), in order of first appearance, ≤ 10,
   deduplicated. A reference whose file and lines overlap a `doc` item maps to it (no new item).
   Otherwise `files.read` gives the lines (≤ 40 lines from `a`, the first 12 without lines, ≤ 1 200
   characters) and the item gets the next number; a file the warehouse does not hold gives no
   item (the button of v07 §6 stays as it is).

`cite.markers(text) -> list[int]` and `cite.strip(text)` share one pattern with the browser:
`\[(\d{1,2}(?:\s*,\s*\d{1,2}){0,4})\]`, not preceded by an ASCII letter, digit, `_` or `)` (so
`a[1]`, `f(x)[2]` are text), not followed by `(` (a Markdown link), never inside code.
`chats.export_markdown` appends "근거" lines (`[n] source/path:lines`) to an answer that has
evidence; `slides.deck` builds from `cite.strip` of the text minus `show` fences.

### 4.3 On screen

Marker: `<button class="cite" data-key aria-label="근거 1: shop/policy.md 12–15행">1</button>`,
a 16 px superscript chip (`--accent-soft`, tabular digits, 24 px hit area) right after the words
it follows; `title` = the first 120 characters of the evidence. Click → the item in this answer's
근거 section is opened, scrolled into view and focused. `[1, 3]` draws two chips. `markdown.js`
asks `ctx.cite(n) -> Node | null` for each number found in a text node (pattern above); `null`
draws **nothing** and the number is counted as dropped. Without `ctx.cite` (wiki reader, slides,
old entries) the text stays as typed. A `ref` item: the file button of v07 §6 stays and its chip
follows it.

근거 section: last thing in the answer body, above the facts row; it replaces the "참고한 자료" row
for entries that have `evidence` (older entries keep the row).

```
근거 3
 1  shop/policy.md · 12–15행                                         [원문 열기]
    │ 환불은 구매 후 7일 이내에만 … (6 lines, then "더 보기")
 2  위키 · 환불 정책                                                 [위키에서 열기]
    │ …
 4  조회 결과 · 12행 중 5행                                          [계산 방법]
    │ month │ revenue │ … (first 5 rows × 6 columns of entry.result)
▸ 인용하지 않은 참고 자료 2개          (details; same rows, "–" in place of a number)
ⓘ 답에 있던 근거 번호 [7] 은 제공된 자료에 없어 표시하지 않았습니다.
```

| Case | What is shown |
|---|---|
| valid `[n]` | chip + numbered item (items in number order) |
| number not in `entry.evidence`, or `[k+1]` without a final SQL | no chip; the ⓘ line lists the dropped numbers |
| snippets supplied, `cite` on, no marker at all | title "참고한 자료 k"; line "모델이 근거 번호를 표시하지 않았습니다. 질문과 함께 제공된 자료입니다."; items unnumbered, first 3 open |
| `cite` off | same without that line; `ref` items still get chips (they need no prompt) |
| data-only answer (no snippet, no ref) | one unnumbered row "조회 결과 · n행 · [계산 방법]"; no excerpt (the table is right above) |
| item from source `wiki` | label "위키 · {page}", button opens the wiki page; the page's own 근거 lines (v07 §11) are unchanged and remain the way from a wiki statement to the raw file |
| warehouse synced after the answer | the stored `text` is shown (what the model saw); 원문 열기 carries the v07 §6 note |

`원문 열기` = `files.openPanel` at the lines; `계산 방법` opens the existing panel of the entry.
설정 › AI 연결: checkbox "근거 번호 요청 (문서 조각에 번호를 붙여 보내고 답에 [1] 표시를 요청)" bound to
`cite`; help: "끄면 질문에 붙는 문구가 0.7.0과 같아집니다. 근거 목록은 계속 보입니다."

---

## 5. Cross-cutting

**Security.** (1) Remote Git: no new command; `show` only reaches `diffs.compare_git`/`sources.refs`.
(2) The media route joins only a path string read from `docs.media`, re-checked after `resolve()`;
type allow-list + signature; no SVG/HTML; range reads bounded by file size. (3) Model and document
text reach the DOM as text nodes; `show` lines are data for a resolver, never markup; no
`innerHTML`, no inline style. (4) Links: http/https, no user-info, click only, `noopener,
noreferrer`; unknown addresses keep the confirmation. (5) CSP: `+ media-src 'self'` only.
(6) Patches pass `ingest.redact` as in v07; images and videos are **not** redactable (E4, stated in
the README next to the secrets rule). (7) No vendor or model name in any new text.

**Request rules / concurrency.** No new body route. The media route reads while anything runs
(a file that changes mid-read just ends short). Answer hooks run inside the question's slot.

**Front end.** New `show.js show.css cite.js cite.css`. Changed: `markdown.js` (`ctx.show(text, n)`
for top-level `show` fences, counted from 0; `ctx.cite(n)`), `ask.js` (context, trailing guessed
group, 근거 section in place of `sourcesRow`), `app.js` (`FEATURES.show/cite`, `openExternal(url,
{direct})`), `diff.js` (provenance chip option; `open({a, b})` to prefill 비교), `settings.js`
(checkbox), `index.html` (two style links). `localStorage`/`window.open` invariants extended.

## 6. Tests (new files)

- `test_show.py`: `parse` vectors (spaces in source names, ` -- path`, unknown key, 9 lines);
  gate table (pass / must-not-pass lists of §1.2); **golden**: a non-gated question's prompt equals
  the 0.7.0 golden in tool and text mode with the hook installed, a gated one differs by exactly
  `SHOW_NOTE` before `질문:`; `ASKDB_SHOW_NOTE=0`; resolve: two files (text equals
  `diffs.unified`), git (equals `diffs.compare_git`; `diff.external`/textconv/hook markers of
  `test_diffs` never fire; rev `--output=x`, `HEAD;rm` → error item and the fake git log shows no
  call; unknown branch lists branches; `origin/` retry; hidden `.env` listed without patch; budgets);
  no `fetch` is ever run; group index = fence index with a quoted and an indented `show` fence;
  guess rules 1–4 and "ambiguous → nothing"; link vectors (`javascript:`, `file:`, `//host`,
  `http://user@host`, bidi, 2 001 chars, intranet `http://wiki/`, `http://10.0.0.5:8080/x` allowed;
  `known`); a hook that raises leaves the answer intact.
- `test_media.py`: sync writes `docs.media` and no skipped row; `.env.png`-style secret names,
  excluded paths, links, `SKIP_DIRS` get no row; route: 200/206/416 and `Content-Range` arithmetic,
  suffix range, multi-range → 200, `HEAD`; fixed content types; `evil.png` holding HTML or SVG →
  415; `.svg` never; path not in the table (`../../etc/passwd`, absolute, NUL, a real file outside
  the table) → 404 without touching the disk; a table row whose file became a link → 404; size
  caps; `site` source → 404; no session → 401; cross-site → 403; upload of media into a bundle
  (signature mismatch refused), `listing` state; quick sync on a pre-0.7b warehouse creates the
  table; `local_root` never calls git (fake git log empty).
- `test_cite.py`: **golden** prompts: `cite` off = the 0.7.0 goldens of `test_scope.py` byte for
  byte (tool, text); on without snippets = the same; on with snippets = new goldens differing only
  by `"n": i, ` and the sentence; `ASKDB_CITE=0`; settings round trip (`cite` kept, default true,
  a 0.7.0 file reads as true); `bind`: doc/sql/ref numbering, overlap mapping, missing file, ≤ 10
  refs; `markers`/`strip` vectors (`a[1]`, `[1](http://x)`, `` `x[1]` ``, `[1, 3]`, `[100]`);
  digest carries no marker; export lists 근거; deck text has no marker and no `show` fence.
- `test_scope.py`: unchanged assertions; its fixture sets `ASKDB_CITE=0` (the 0.7.0 pin).
- `test_static.py`: allow-list + invariants for the four new files; CSP string with `media-src
  'self'`; `autoplay` appears in no static file.
- No JS runner: marker parsing, the 근거 cases of §4.3, cards, range seeking and the diff chips are
  checked in the scripted browser QA with fixtures added to `tests/make_showcase.py`.

## 7. Not in this addendum, and risks

- Not built: a second model turn that explains the diff it asked for (use "이 diff 설명 요청" on the
  shown diff); fetching remote branches from the chat; diff of a commit against the working tree;
  `.mov`, audio, PDF and SVG viewing; images of website sources; inline rendering of Markdown
  `![…](…)` (stays "[이미지: …]"); link previews/unfurling; hover preview cards for markers (the
  `title` only); automatic markers on figures the server finds in the SQL result (candidate for
  later: needs number normalisation); `show` and citations in `askdb ask` (terminal) output;
  evidence in evaluation runs.
- Risks: (R1) the citation sentence and `"n"` keys change the snippet block the company model was
  verified with → QA-P1, switch, default can be flipped by one constant; (R2) the company model
  may ignore the `show` note → guess (E3), QA-P2; or misuse it on gated questions → kill switch;
  (R3) new-window behaviour of the app window (QA-P3); (R4) the repacked 0.5.0 Starlette streaming
  path and `Range` seeking in Edge (QA-P4); (R5) originals of media leave the redaction rule (E4):
  a screenshot may show a secret — same user, same PC, stated; (R6) the gate is a keyword list:
  a request phrased outside it gets no note and no guess — the user sees an ordinary answer, and
  the lists are one-line constants.
