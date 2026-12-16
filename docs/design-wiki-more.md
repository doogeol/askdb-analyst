# Design: more wiki features (search in pictures and HTML, templates, link graph, review cycle, comments, diagrams)

2026-12-13. Design only, no product code. Read against branch `wiki-blocks` at `64e301a`
(`wiki.py`, `wiki_links.py`, `wiki_assets.py`, `wiki_fs.py`, `wiki_history.py`, `svg.py`, `web.py`,
`web_wiki*.py`, `autosync.py`, `exe/askdb.spec`, `docs/design-wiki-{html,share,editor}.md`).
Marks: **[verified]** = read in the code; **[verify]** = the implementer must confirm before relying on it;
**[memory]** = a figure from memory, not measured (check before it decides anything).

## 0. Decisions in one screen

| # | Decision | Why |
|---|---|---|
| D1 | Text read out of pictures and HTML documents lives in **side files** `local/wiki-text/<asset>.json`, never in the note. | Notes stay the person's Markdown. The text is derived and can be rebuilt. `local/` is already private and backed up. |
| D2 | HTML text first (standard library, no approval). OCR second, behind one small engine interface. | HTML needs nothing new; it also builds everything OCR needs (side files, search group, warehouse). |
| D3 | OCR engine: **Windows built-in OCR**, called through Windows PowerShell as a child process. Nothing installed, nothing bundled, nothing leaves the PC. Tesseract is used only if already on PATH. The model's vision is a later, per-picture, opt-in button. | See §1.2. Must be proven on a company PC before it is called done. |
| D4 | Templates are Markdown files in `local/wiki-templates/`, three built in. Four fixed placeholders, no logic. | No new top-level reserved name inside `wiki/`; never indexed, never a link target. |
| D5 | Link graph: data from Python (`wiki_links.graph`, tested), drawn by own code as SVG DOM (`createElementNS`). No library. | The whole need is ~350 lines; a graph library is 300 KB+ and brings inline styles. |
| D6 | Review cycle is three front-matter keys: `owner`, `review_days`, `checked`. The word is **점검**, not 검토/확정/오래됨. | `status: reviewed` (확정) and `stale` (원본이 바뀜) already mean other things **[verified]**. |
| D7 | Reminders are computed when the wiki is read. No timer, no OS notification. | One user, app open when used. The scheduler stays for sync. |
| D8 | Comments and change requests are side files in `local/`, with an author field that is free text today and an account later. | Useful alone (notes to self, a colleague's returned file, pasted feedback); the records carry over to the server edition unchanged. |
| D9 | Diagrams: **own renderer in Python** (`askdb/diagram.py`) for a subset of the Mermaid flowchart and sequence syntax, output checked by `svg.safe`, shown as `<img src="data:image/svg+xml…">`. | pytest can test it (there is no JS runner); the share file can embed it later; no CSP change; Mermaid itself is ~3 MB and needs `style-src 'unsafe-inline'`. |
| D10 | No new dependency in any step that ships without the owner's word. | Constraint. Steps that need approval are last and marked. |

## 0.1 What exists already

| Thing | State | Where |
|---|---|---|
| Backlinks | Done: up to 50 pages, 3 excerpts each, redacted; pane `백링크 N` | `wiki_links.backlinks`, `wikiview.js:378-410` **[verified]** |
| Link index | Done, in memory per project, keyed by `(mtime_ns, size)`; scan gives links (wiki and relative, images too), tags, headings; resolve by name and by path | `wiki_links._entries`, `scan`, `names`, `_by_name`, `_by_path` **[verified]** |
| Search | Done: substring, NFC + case fold, title → tag → body, one hit per page. **Not** in pictures or HTML (design wiki html D12; upload toast says so) | `wiki_links.search`, `GET {base}/wiki/search` **[verified]** |
| Answers | Pages go to the warehouse as `docs.files/chunks` + `agents.wiki_pages`; `docs.wiki('검색어')` | `wiki.load`, `wiki.change`, `wiki.in_step`, `sql/search.sql:27` **[verified]** |
| Front matter | YAML; known keys `title kind status aliases tags updated body built_from auto_sha sources`; unknown keys are kept on rewrite (`dump_front`); `props` action edits aliases and tags | `wiki.py:55, 411, 987-1030` **[verified]** |
| SVG | Chat only: `svg.safe` allow-list + `svg.page` in a sandboxed frame. The wiki view shows an `svg` fence as code (no `svgPreview` hook passed) | `svg.py`, `web.py:1304`, `wiki.js:1043-1049` **[verified]** |
| Mermaid | Nothing. A `mermaid` fence is a code block | `design-wiki-editor.md:388` **[verified]** |
| Scheduler | One clock: first pass at 120 s, then `autosync.tick` every 60 s. Wiki indexing after a save is its own task (`index_soon`) | `web.py:108, 626`, `web_wiki.py:255` **[verified]** |
| Templates | None. `wiki_fs.new_note(project, folder, title, html=None)` writes front matter + `# 제목` | `wiki_fs.py:321` **[verified]** |
| History, diff | Versions per page with a `why`; a diff view exists | `wiki_history.WHY`, `static/diff.js` **[verified]**; reuse of `diff.js` for a note **[verify]** |
| Vision input | No image path to the model today | `backends.py`, `cli_opencode.py` (no match for image/attach) **[verified]** |

---

## 1. Search inside pictures and HTML documents

### 1.1 Data model

`local/wiki-text/<stored name>.json` (0600, written with `wiki_fs.write_private`), one per file in
`wiki/assets/` (`wiki_assets.STORED`):

```json
{"v": 1, "kind": "html" | "image", "engine": "html" | "winocr" | "tesseract" | "model",
 "lang": "ko", "at": "2026-12-13T10:00:00", "chars": 1234, "state": "ok" | "empty" | "failed" | "skipped",
 "why": "", "text": "…"}
```

- The asset name is its content hash, so the side file never goes stale; a new edit of a picture is a new name.
- `text` is stored **after** `ingest.redact` (secrets in a screenshot do not get a second home) and capped
  at 200 000 characters; control characters out; NFC.
- `state: failed` is retried only when the engine or its version changes (`engine` differs), never in a loop.
- Deleting: `wiki_assets.reap`/trash purge removes the side file with the asset; `sweep` removes orphans.
- Module: `askdb/wiki_text.py` (new): `read(project, name)`, `write(...)`, `html_text(data) -> str`,
  `pending(project) -> [names]`, `run(project, engine, limit, check)`, `for_page(project, page) -> [(name, alt, kind, text)]`.

**HTML text** (`html_text`): `html.parser.HTMLParser` over `wiki_assets.decode_doc` output; drops
`script style template noscript svg head`; block tags become line breaks; `alt` and `title` attributes
of images are kept; white space collapsed. Standard library only. Time-boxed (5 s) in `ctx.blocking`.

### 1.2 OCR engines compared

| | Windows built-in OCR (`Windows.Media.Ocr`) | Tesseract | The company model's vision |
|---|---|---|---|
| Install | None on Windows 10/11. Called from Windows PowerShell 5.1 (in Windows). | A program (UB Mannheim installer, about 50 MB download **[memory]**) or bundled in the exe with its DLLs (+40-100 MB **[memory]**). | None, if the OpenCode CLI and the model accept pictures **[verify]**: no such path exists in askdb today. |
| Korean | Needs the Korean OCR part of Windows (`Language.OCR~~~ko-KR`). Present on Korean Windows; on English Windows adding it needs an administrator. | `kor.traineddata`: about 2 MB (fast) to 12-15 MB (best) **[memory]**. | Best of the three (tables, small type, handwriting). |
| Licence | Part of Windows. | Apache-2.0, data Apache-2.0. | The company's contract. |
| Privacy | On the PC. | On the PC. | **The picture leaves the PC to the model.** Secrets in a screenshot cannot be masked first (masking works on text). |
| Quality on screenshots | Good for clean UI text, weak on tiny or coloured text. | Fair; needs scaling and thresholding to match. | High. |
| Speed and cost | ~0.2-1 s a picture + ~1 s process start (batch 20 per process). Free. | ~1-3 s a picture. Free. | Seconds and tokens per picture. |
| Limits | 10 000 px a side; WebP only if the Windows WebP codec is there. Windows only (macOS/Linux: none). | Any OS. | Size limits of the model. |
| Risks | PowerShell locked down by company policy (Constrained Language Mode blocks WinRT types); antivirus may dislike an exe starting PowerShell. | Approval, patching, a second binary to ship and keep safe. | Consent, cost, the redaction promise. |

**Recommendation: Windows built-in OCR through PowerShell**, with this fallback ladder, each rung a
separate owner decision:

1. **No approval needed to build**: `winocr` engine (PowerShell child) + `tesseract` engine used only
   when a `tesseract` with `kor` is already on PATH (askdb never installs it). On macOS/Linux with
   neither: pictures are `skipped`, the UI says so.
2. **Needs the owner's approval** (a new package inside the exe): if the company PC blocks the
   PowerShell route, bundle the `winrt-*` Python packages (MIT, a few MB **[memory]**) and call the same API in-process.
3. **Needs the owner's approval** (something installed or bundled): Tesseract with Korean data.
4. **Needs the owner's approval and a consent text** (pictures leave the PC): `모델로 글자 읽기`,
   one picture at a time, by hand, never automatic.

Nothing in rung 1 installs anything. It is **unverified on the company PC** until step 9a of §8 is run there.

**The Windows engine.** `askdb/wiki_ocr.py`: `class Engine: name; available() -> (bool, why); read(paths) -> {path: text | Error}`.
`winocr` runs `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -` with a
constant script fed on stdin (no file written, no user text in the script); picture paths go in as JSON
on stdin after the script; the reply is JSON lines on stdout. The script loads
`Windows.Media.Ocr.OcrEngine`, `Windows.Graphics.Imaging.BitmapDecoder`, `Windows.Storage.StorageFile`,
picks `TryCreateFromLanguage("ko")` and falls back to the user profile languages; it reports
`{"no_korean": true}` when Korean is missing. Timeout 60 s per batch, `CREATE_NO_WINDOW`, killed with
its tree (`osdep`). `-ExecutionPolicy Bypass` applies to this one process and changes no setting; if the
owner prefers, drop the flag (a `-Command` string is not a script file, so policy does not apply) **[verify]**.

### 1.3 When it runs

- **HTML**: at upload (`wiki_assets.store_doc`), synchronously after the file is stored (a failure
  never fails the upload).
- **Pictures**: a per-project background task `hub.wiki_text` (same shape as `hub.wiki_index`), started
  after a picture upload and after a page save, 20 pictures a batch, one batch at a time, lowest
  priority: it does not start while a sync or a build runs (`hub.busy`) and yields between batches.
- **Catch-up** for pictures that were there before: `autosync.tick` calls `wiki_text.pending` for an
  idle project, at most one batch a pass. Plus a button (below).
- After a batch that produced text: `index_soon(project, hub)` so answers see it.

### 1.4 Search and answers

**Search** (`wiki_links.search`): a fourth group after body. For each page, `wiki_text.for_page` gives
the text of the assets the page embeds or links (names from `scan()["links"]` matching `STORED`, through
`wikiview.storedName`'s rule). A second cache `{name: (mtime_ns, folded)}`; counted in `MAX_CACHE_TEXT`.
Result row gains `where: "image" | "html"`, `asset: "<name>"`, `line`: the line of the embed in the note.
A page still appears once, with its best (title > tag > body > html > image).

**Answers** (`wiki.load`): the text sent to `loader.store_document` becomes the page text plus, per asset,

```
\n\n[첨부 글자: 그림 "alt"] (자동으로 읽은 글자라 틀릴 수 있음)\n<text, at most 20 000 chars per asset, 60 000 per page>
```

and `[첨부 글자: HTML 문서 "alt"]` for documents. `wiki.in_step` compares `sha(p.raw)` with
`docs.files.sha256` **[verified]**, so both sides must use one function
`wiki.index_sha(project, page) = sha(page.raw + b"\0" + sorted side-file digests)`; `load` passes bytes
with that hash **[verify: what `Loader.store_document` hashes]**. Citations that point past the note's
last line open the note at the embed line **[verify: `cite.py` line clamping]**.
`HOW_TO` gains one clause: `그림·HTML 속 글자는 "첨부 글자"로 표시되며 틀릴 수 있습니다`.

### 1.5 Routes

| Route | Does |
|---|---|
| `GET {base}/wiki/text` | `{engine: {name, available, why}, total, done, pending, failed, skipped, running}` |
| `POST {base}/wiki/text/run` | starts the catch-up task now (409 `busy` while a sync runs) |
| `GET {base}/wiki/assets/{name}/text` | `{state, engine, at, text}` (redacted) for the panel under a picture |
| `POST {base}/wiki/assets/{name}/text` `{engine?}` | read this one again (`engine: "model"` only after rung 4 is approved and consented) |
| `GET {base}/wiki/search` | unchanged shape + `where` values `image`, `html`, and `asset` |

### 1.6 UI

- Search results: a small label before the excerpt: `그림 속 글자` / `HTML 문서`. Opening goes to the embed line.
- Picture menu (existing image tools): `읽은 글자 보기` opens a read-only panel with `복사` and `다시 읽기`.
- Wiki settings row `그림·HTML 속 글자 찾기`: state line `그림 412개 중 380개 읽음 · 5개 실패 · 27개 대기`,
  button `지금 읽기`, engine line `이 PC의 Windows 글자 인식(한국어)`.
- Engine missing: `이 PC에서는 그림 속 글자를 읽을 수 없습니다. HTML 문서의 글자는 찾을 수 있습니다.`
  Korean missing: `Windows에 한국어 글자 인식이 없습니다. 설치는 관리자 권한이 필요할 수 있습니다.`
- The upload toast of design wiki html §11 (`…아직 검색과 AI 답변에 쓰이지 않습니다`) is removed.

### 1.7 Safety

- The child process gets only paths that `wiki_assets` listed and sniffed; no path from a request.
- OCR and HTML text is **data**: it goes to the model inside the existing "data, not instructions"
  frame of wiki chunks; marked `첨부 글자`; never rendered as Markdown or HTML in the panel (`textContent`).
- Redacted before storing and again at every exit (`_excerpt`, `/text`).
- HTML text extraction never fetches anything and never runs the document.
- Caps: 200 k chars a file, 5 000 files (existing `MAX_FILES`), batch timeout, one batch at a time.
- A hostile picture is parsed by Windows, not by askdb; the child is killed on timeout.

### 1.8 Tests (`tests/test_wiki_text.py`, `test_wiki_links.py`, `test_wiki.py`, `test_static.py`)

`html_text` drops script/style, keeps alt, survives broken markup and 20 MB · side file written
redacted, capped, removed with the asset · search finds a word only in an HTML document / only in a
picture (fake engine), label right, page listed once · body beats attachment · `in_step` false after a
side file appears, true after indexing · chunk carries the `첨부 글자` line · failed is not retried ·
engine absent → `skipped`, routes still answer · `winocr` script is a constant (no interpolation),
paths only on stdin · fake `powershell` in `tests/fakes` for the protocol · no vendor name in static text.
**Manual, on a company PC (report done / not done):** Korean screenshot read; PowerShell allowed;
antivirus quiet; packaged exe; 200 pictures catch-up while asking questions.

Size: HTML part ~450 lines + tests, 2 days. OCR part ~350 lines + tests, 2-3 days + the company-PC check.

---

## 2. Templates

### 2.1 Data model

- Built in (constants in `askdb/wiki_templates.py`): `회의록`, `장애 보고`, `업무 인수인계`.
- The person's: `local/wiki-templates/<id>.md`, `id = t[0-9a-f]{10}`, at most 50, 200 KB each.
  Front matter `name` (1-60 chars), `title` (title pattern, optional), `folder` (default folder,
  optional), then the body. Written with `write_private`; read with `wiki.split_front`.
- Placeholders, replaced once when the note is made, in title pattern and body: `{{날짜}}` (2026-12-13),
  `{{시각}}` (14:05), `{{제목}}`, `{{담당자}}` (the name of §4.1, empty if unset). Anything else stays as typed.
  Plain string replace; no expressions, no includes.
- A note made from a template gets no trace of it except `review_days` if the template's front matter
  has one (so `장애 보고` can ask for a check in 30 days).

Built-in bodies (headings only, tables where it helps):
`회의록`: 일시·장소 / 참석자 / 안건 / 논의 내용 / 결정 사항 / 할 일 (`- [ ] 담당 · 기한`) / 다음 회의.
`장애 보고`: 요약 / 영향(기간, 대상, 규모) / 시간순 기록(표: 시각, 일어난 일, 조치) / 원인 / 조치한 것 / 재발 방지(`- [ ]`) / 남은 질문.
`업무 인수인계`: 인계자·인수자·날짜 / 맡은 일 목록(표: 일, 주기, 방법, 문서 링크) / 진행 중인 일 / 계정·권한(이름만, 비밀번호는 쓰지 않습니다) / 연락처 / 주의할 점.

### 2.2 Routes

| Route | Does |
|---|---|
| `GET {base}/wiki/templates` | `[{id, name, builtin, title, folder, preview: first 400 chars}]` |
| `GET {base}/wiki/templates/{id}` | the body (for the preview and the editor) |
| `POST {base}/wiki/templates` `{name, body, title?, folder?}` or `{name, from: "<note path>"}` | make one (from a note: its saved body, front matter dropped, pictures stay as links) |
| `PUT` / `DELETE {base}/wiki/templates/{id}` | change, delete (built-ins: 403 `builtin`) |
| `POST {base}/wiki/tree/note` | existing; new optional `template: id`. `wiki_fs.new_note(..., template=None)` |

### 2.3 UI

- `새 노트` dialog: under the title, `템플릿` choice: `빈 노트`(default) · `회의록` · `장애 보고` ·
  `업무 인수인계` · the person's own, with a read-only preview. The title pattern fills the title field
  if it is empty (`회의록 {{날짜}}`).
- Page ⋯ menu: `템플릿으로 저장…` (name field). Wiki settings: `템플릿 관리` list with `고치기`, `지우기`.
- Slash/insert menu in the editor: `템플릿 넣기` inserts a body at the caret (placeholders filled) **[verify: the insert menu in `wikiedit.js`]**.

### 2.4 Safety, tests, size

- `id` only compared with the listing; name is display text; body is Markdown saved through the same
  `wiki_fs.create` path as any note (size, page count, name rules).
- A template is never a page: not in the tree, search, warehouse, link names, share.
- `{{담당자}}` is the only personal value; it is the name the person typed.
- Tests (`tests/test_wiki_templates.py`): built-ins parse and render through `md.blocks`; placeholders
  replaced once (a `{{날짜}}` in the result of `{{제목}}` is not replaced again); unknown placeholder kept;
  from-note drops front matter and the auto block markers; 51st refused; built-in cannot be changed;
  traversal ids → 404; new note with a template keeps the Windows name rules; static: labels present.
- Size: ~250 lines Python, ~150 JS, 1.5 days.

---

## 3. Link graph

### 3.1 Data

`wiki_links.graph(project, center=None, depth=1) -> {nodes, edges, orphans, cut}` under `wiki.lock`,
from the cached scans:

- node `{id: rel, title (redacted), kind, status, folder, links_out, links_in}`; rejected pages and `index` left out.
- edge `{from, to, count}`: wiki links and relative `.md` links resolved as `backlinks` does; picture and
  HTML embeds are not edges; self links dropped; A→B and B→A are two edges (drawn as one line, two heads).
- With `center`: breadth-first to `depth` (1 or 2) in both directions. Without: the whole wiki.
- Caps: 400 nodes, 2 000 edges; over that, the highest-degree nodes are kept and `cut: true`.
- `orphans`: pages with no link in or out (paths and titles, up to 200).
- Optional `missing=1`: unresolved wiki-link targets as ghost nodes `{id: "?name", missing: true}` (up to 100).

Route: `GET {base}/wiki/graph?path=&depth=&missing=`.

### 3.2 UI (`static/wikigraph.js`, `wikigraphlayout.js`, `wiki.css`)

- Entry points: info pane `백링크` header gets a button `연결 보기`; wiki toolbar `링크 그래프`.
- A dialog (full width): tabs `이 노트 주변` | `전체`; `단계 1 · 2`; filter chips by kind and top folder;
  `없는 노트 보이기`; search-in-graph field that rings matching nodes; `고립된 노트 12` opens a list.
- Drawing: one `<svg>` built with `createElementNS`; nodes are `<circle>` + `<text>`, edges `<line>` +
  a `<polygon>` head; position by attributes (`cx`, `x1`, `transform`), colour by class. No `style` attribute.
- Layout (`wikigraphlayout.js`, pure, no DOM, deterministic): local view is radial (centre, ring 1, ring 2,
  ordered to keep neighbours together); whole view is a force layout with a seeded generator, 200 steps,
  run once (no animation), under 300 ms for 400 nodes.
- Pan by drag, zoom by wheel and `+`/`−` buttons (changes the `viewBox`), `맞춤` resets. Click or Enter on a
  node opens the note; hover or focus dims everything but the node and its neighbours.
- Accessible twin: a `목록으로 보기` toggle shows the same data as a table (노트, 나가는 링크, 들어오는 링크),
  and each node is focusable with `aria-label="매출 정의, 링크 5개"`.
- Empty: `아직 노트 사이에 링크가 없습니다. 글에 [[노트 이름]]을 쓰면 여기에 나타납니다.`
  Cut: `노트가 많아 연결이 많은 400개만 그렸습니다.`

### 3.3 Safety, tests, size

- Titles redacted server-side; labels set with `textContent`; ids are paths compared with the listing on click.
- Nothing new is stored. Built per request from the cache (a few ms at 5 000 pages after the first scan).
- Tests (`tests/test_wiki_links.py`): edges equal what `backlinks` says for every page (one fixture, both
  directions); alias and path links; ambiguous names make no edge; rejected and index absent; depth 1 vs 2;
  caps and `cut`; orphans; ghost nodes only with `missing=1`; secret in a title masked. Static: no
  `innerHTML`, no `style=`/`.style.` in the new modules. **Manual:** layout looks right at 5, 50, 400 nodes;
  keyboard; dark mode (no JS runner: reported done / not done).
- Size: ~120 lines Python, ~450 JS, ~80 CSS, 2.5-3 days.

---

## 4. Review cycle, owner, reminders

### 4.1 Data model (front matter; all optional; kept in `wiki.ORDER` after `updated`)

| Key | Value | Meaning |
|---|---|---|
| `owner` | text, 1-40 chars | 담당자. Free text today. |
| `review_days` | integer 7-1095, or `0` for "never remind" | 점검 주기 |
| `checked` | date | 마지막으로 점검한 날 |

- `due = (checked or updated or file date) + review_days`. A note with no `review_days` uses the project
  default (`project.yaml` `wiki: {review_days: 0}`; `0` = no cycle, the shipped default).
- `Page.owner`, `Page.review_days`, `Page.checked`, `wiki.due(page, default, today) -> date | None`.
- `props` action (`wiki.act`) takes `owner=`, `review_days=`, `checked=` beside aliases and tags; a new
  action `check` sets `checked` to today (one call, no body change, kept in history as `why="props"`
  **[verify: whether `props` writes a history version today]**).
- Editing a note does **not** move `checked`: fixing a typo is not checking that the content still holds.
- `settings.json` `wiki.me`: the person's display name, asked once the first time an owner is needed
  (`내 이름`), used as the default owner and as the author of §5.
- Second, softer list: notes with no cycle whose file has not changed for `old_days` (default 365).

`summary()` (the listing the tree already gets) gains `owner`, `due`, `overdue_days`.

### 4.2 Routes

| Route | Does |
|---|---|
| `GET {base}/wiki/due` | `{today, overdue: [...], soon: [... within 14 days], old: [...], counts, default_days}` each row `{path, title, owner, due, days, checked}` |
| `POST {base}/wiki/pages/{rel}` `{action: "props", owner?, review_days?, checked?}` | existing route, new keys |
| `POST {base}/wiki/pages/{rel}` `{action: "check"}` | `checked = today` |
| `POST {base}/wiki/due/check` `{paths: [...]}` | the same for up to 100 notes (each through `wiki.act`, one answer per path) |
| `PUT {base}/wiki/due/default` `{review_days, old_days}` | project default |

### 4.3 UI

- Info pane `속성`: `담당자` (text, suggestions from owners in use), `점검 주기` (`없음 · 1개월 · 3개월 ·
  6개월 · 1년 · 직접 입력`), `마지막 점검 2026-09-01` with `오늘 점검함`.
- Page header chip when due: `점검 필요 · 32일 지남` (click: `점검했습니다` / `주기 바꾸기` / `나중에(7일)`).
  `나중에` is kept in `local/wiki-snooze.json`, not in the note.
- Wiki toolbar: `점검할 노트 5` badge (overdue only) opening a panel with three groups
  `기한 지남` · `곧 기한(14일)` · `오래 안 고친 노트`; filter `내 담당만`; tick several + `점검했습니다`.
- Tree: a small dot on overdue notes (with `aria-label`), off by a view option.
- Print/share: nothing of this leaves (share takes only `title` and `updated` **[verified in design wiki share §1.1]**).

### 4.4 Safety, tests, size

- Values validated like aliases (`word_list` style): control characters out, length, integer range, real date not in the future.
- A bad hand-written value is ignored when read (the note still opens), never rewritten silently.
- Pages askdb wrote (`owned`): the keys sit in front matter, outside the auto block, so a rebuild keeps
  them **[verify in `wiki.write_pages` that unknown meta keys survive a rewrite of an owned page]**.
- Tests (`tests/test_wiki.py`, `test_wiki_due.py`): due date from each of the three bases; default applies
  only without own cycle; `0` never due; edit does not move `checked`; `check` does; bad values refused
  (400) and ignored on read; snooze hides until its day; bulk check reports per path; keys survive a
  rebuild, a rename and a history restore; clock injected (no `today()` inside the logic).
- Size: ~200 lines Python, ~250 JS, 2 days.

---

## 5. Comments and change requests

### 5.1 What is useful with one user, and what is not

| Now (this design) | Needs the server edition (design wiki share §6, stage E2) |
|---|---|
| Notes to self pinned to a passage: open / done | Other people writing comments on your note |
| Pasting a colleague's feedback (from mail or chat) as a comment with their name typed in | Knowing who wrote it (accounts), mentions, notifications, unread counts |
| A colleague's edited `.md` file opened as a **change request**: diff, accept all or by part | Colleagues submitting requests themselves, review assignment, approval rules, rights |
| Parking your own rewrite as a request instead of saving over the note | Threads between people in real time; comments on a published page |
| The model's proposal kept as a request (same list) **[verify against the existing held-proposal flow in `wiki_ai`/drafts; do not build a second mechanism if that one fits]** | Audit log of who accepted what |

Plainly: **with one user nobody else can comment or request a change inside askdb.** The S1 share file
has no script and cannot send anything back. What is built now is the record, the anchoring, the diff
and accept flow; the server edition adds people, sign-in, rights and delivery on top of the same records.

### 5.2 Comments: data

`local/wiki-comments/<key>.json`, `key = sha256(rel)[:20]`, with `rel` inside; follows rename and move
through the `wiki_fs.follow` hook (as pins and history do), goes to the trash with the note and comes back with it.

```json
{"v": 1, "path": "노트/매출 정의.md", "items": [
  {"id": "c3f9a…", "author": {"name": "홍길동", "id": null}, "created": "…", "edited": null,
   "status": "open" | "done", "body": "plain text, ≤ 4000",
   "anchor": {"quote": "≤ 300 chars", "before": "≤ 60", "after": "≤ 60", "line": 42, "heading": "정의"},
   "replies": [{"id", "author", "created", "body"}]}]}
```

- Anchor = the quoted words with a little context (survives edits above and below). Found again by exact
  `before+quote+after`, then `quote` nearest to `line`, then under `heading`; else the comment is listed
  as `위치를 잃음` at the top of the pane, never dropped.
- `author.id` is null today; the server edition fills it. `author.name` defaults to `wiki.me`.
- Limits: 500 comments a note, 50 replies each. Bodies are plain text (shown with `textContent`), redacted at display.
- Comments are **not** in the note, the warehouse, search (v1), or the share file.

### 5.3 Change requests: data

`local/wiki-requests/<id>.json`, `id = r[0-9a-f]{10}`, at most 50 open per project, body ≤ `MAX_PAGE`:

```json
{"v": 1, "id": "r…", "path": "…", "title": "…", "author": {"name", "id": null}, "from": "file" | "self" | "model",
 "note": "≤ 1000", "created": "…", "base_sha": "<sha of the note when made>", "base_body": "…",
 "body": "<the proposed body>", "status": "open" | "accepted" | "partly" | "rejected", "closed": null}
```

- Shown as a diff of `base_body` → `body`. If the note changed since (`base_sha` differs), the diff is
  made against the current note and a line says so; parts that no longer apply are marked and cannot be ticked.
- Accept all, or tick parts (hunks): the result is built server-side from the current body and the
  ticked hunks (`difflib`), saved through `wiki.save_page` with the page sha the client saw (so a
  concurrent edit gives the normal conflict), history `why="request"` (new entry in `wiki_history.WHY`).
- Opening a returned file: `.md` or `.txt`, ≤ 2 MB, UTF-8 (BOM and CP949 tried as in `decode_doc`);
  front matter in the file is dropped (a request never changes status, owner, sources or the auto block
  markers); `base` is the current note.
- Closed requests are kept 90 days, then swept.

### 5.4 Routes

| Route | Does |
|---|---|
| `GET {base}/wiki/comments/{rel:path}` | items with `at: {line, start, end} | null` resolved against the saved body |
| `POST {base}/wiki/comments/{rel:path}` `{body, anchor, author?}` | add; `{reply_to, body}` replies |
| `PUT {base}/wiki/comments/{rel:path}/{cid}` `{body?, status?}` | edit, done / reopen |
| `DELETE {base}/wiki/comments/{rel:path}/{cid}` | remove |
| `GET {base}/wiki/requests?path=` | list (no bodies) with counts |
| `POST {base}/wiki/requests` `{path, body, note?, author?, from}` | make (file upload: the client reads the file as text and posts it) |
| `GET {base}/wiki/requests/{rid}` | the record + hunks `[{n, old_start, old, new, applies}]` |
| `POST {base}/wiki/requests/{rid}/accept` `{sha, hunks: [n] | "all"}` | apply and save |
| `POST {base}/wiki/requests/{rid}/reject` | close |

### 5.5 UI

- Reading view: select text → small button `댓글` → field in the info pane. Commented passages get a
  soft underline (a wrapping `<mark class="wk-cmt">`, built with DOM ranges); click jumps to the comment.
- Info pane, new section `댓글 3`: threads in page order, `해결` / `다시 열기`, `답글`, `지우기`,
  filter `열린 것만`. Field `작성자` shows `wiki.me`, editable per comment (for pasted feedback).
- Page ⋯ menu: `변경 요청으로 저장…` (from the editor: parks the unsaved text and puts the saved one
  back), `받은 파일을 변경 요청으로 열기…`.
- Page header chip `변경 요청 2` → panel: list, then the diff with tick boxes per part,
  `모두 반영` · `고른 것만 반영` · `반영하지 않음`. After the note changed: `요청 뒤에 노트가 바뀌었습니다. 지금 글과 비교합니다.`
- Wiki toolbar: `열린 댓글 7 · 변경 요청 2` in the same panel as `점검할 노트`.
- One honest line in both panels: `지금은 이 PC에서 본인만 씁니다. 다른 사람이 직접 댓글을 달거나 요청하려면 서버판이 필요합니다.`

### 5.6 Carries over / does not

Carries over: both record shapes (add `author.id`, `assignee`), text-quote anchoring, the hunk accept
logic, history `why="request"`, the panels. Does not: storage in `local/` (becomes server storage with
rights per note), free-text authors, "no notification" (server sends them), one-writer locking.

### 5.7 Safety, tests, size

- Bodies and names are plain text end to end; redacted at display; length caps; ids by listing only.
- A request can change only the body: front matter and auto-block markers are stripped on the way in
  and the save path's own rules apply (`same_body`, `unmasked`, conflict by sha).
- `[REDACTED]` in a returned file must not overwrite the real secret: accept goes through
  `wiki.unmasked` exactly like a normal save **[verified that save does this; verify it fits hunks]**.
- Tests (`tests/test_wiki_comments.py`, `test_wiki_requests.py`): anchor found after edits above, inside
  a moved paragraph, lost when the quote is gone (listed, not dropped); follow on rename, folder move,
  trash and restore; caps; hunks: accept all = body; accept part = exactly those; stale base marks
  non-applying hunks; sha conflict → 409 and the request stays open; front matter in the file ignored;
  masked secret not written back; history shows `request`; CP949 file; 2 MB + 1 refused.
- Size: comments ~300 lines Python + ~350 JS, 3 days. Requests ~300 Python + ~300 JS, 3 days.

---

## 6. Diagrams

### 6.1 Options

| | Own renderer (Python → SVG) | Mermaid, vendored | dagre / elkjs + own drawing | Graphviz |
|---|---|---|---|---|
| Size | ~600 lines, 0 bytes of third-party code | ~2.5-3.3 MB minified **[memory]** | dagre ~0.3 MB (MIT), elkjs ~1.5 MB (EPL-2.0) **[memory]** | a program to install, or wasm ~2 MB **[memory]** |
| Licence | ours | MIT (+ bundled d3, dompurify, others to list) | MIT / EPL-2.0 | EPL |
| CSP | none changed; output is checked SVG in an `<img>` | writes `<style>` and `style=` and uses `innerHTML`: needs `style-src 'unsafe-inline'` or a scripted sandbox frame **[memory]** | drawing is ours; layout only | wasm needs `'wasm-unsafe-eval'`; a program needs approval |
| Tests | pytest | none possible here (no JS runner) | none possible here | pytest via child process |
| Coverage | flowchart + sequence subset | everything | flowchart layout only | everything, other syntax |
| Share/print | the same SVG can be embedded server-side | would need a browser | no | yes |

**Recommendation: own renderer.** It is the only option that needs no approval, no CSP change and can
be tested. The syntax is a **subset of Mermaid**, so the text stays portable and a vendored Mermaid
could replace the drawing later without touching notes (that would be an owner decision: size, CSP).

### 6.2 Syntax (fence ```` ```mermaid ````; anything outside the subset shows the code and one line why)

```
flowchart TD            (TD/TB, LR; "graph" accepted)
  A[주문 접수] --> B{재고 있음?}
  B -- 예 --> C(출고)
  B -- 아니오 --> D[[발주]]
  C --> E((끝))
  subgraph 창고            (one level)
    C
  end

sequenceDiagram
  participant 고객
  고객->>서버: 주문
  서버-->>고객: 확인
  Note over 서버: 재고 확인
```

Flowchart: node shapes `[] () {} (()) [[]]`, edges `-->`, `---`, `-.->`, `==>`, labels `-- 글 -->` and
`-->|글|`, chains `A --> B --> C`, `%%` comments, one level of `subgraph`. Sequence: `participant`/`actor`,
`->>`, `-->>`, `-x`, `Note over/left of/right of`, `loop`/`alt`/`end` as labelled frames.
Limits: 200 nodes, 400 edges, 60 participants, 300 messages, source 20 000 chars, label 200 chars.

### 6.3 Renderer (`askdb/diagram.py`, pure, no I/O)

`render(source, theme="light") -> Drawn(svg: str, width, height) | raises DiagramError(line, message_ko)`

- Flowchart layout: break cycles (depth-first back edges reversed), longest-path layers, dummy nodes for
  long edges, 4 barycentre sweeps, coordinates by layer and order; edges as polylines with rounded
  corners; arrowheads as `<polygon>` (no `<marker>`, to stay inside `svg.ELEMENTS` **[verify the list]**).
- Text width without fonts: Hangul and full-width = 1 em, others 0.56 em, at 14 px; labels wrap at 16 em;
  boxes padded 12 px. The SVG sets `font-family` to the app's system stack as an attribute.
- Output: only elements and attributes of `svg.safe`; all text through `html.escape`; no `style`,
  no `href`, no `foreignObject`, no script; a `<title>` and `role="img"` with the first line as name.
  `assert svg.safe(out)` before returning (fails closed).
- Two fixed palettes (light, dark) as attributes; the client asks for the one in use.

### 6.4 Route and client

`POST {base}/wiki/diagram` `{source, theme}` → `{svg, width, height}` or 422 `{line, message}`.
Stateless, `ctx.blocking`, 2 s time box, answers cached in the client by source text.

`markdown.js` gains an optional hook `diagram(code, n) -> Node | null` (same pattern as `svgPreview`
**[verified pattern]**). The wiki passes one: it returns a figure with an
`<img alt="다이어그램: …" src="data:image/svg+xml;base64,…">` (allowed by the page's `img-src 'self' data:`
**[verified]**; an SVG in `<img>` runs no script and loads nothing) and a `코드 보기` toggle. While loading:
the code block. On error: the code block with `3번째 줄: 화살표 뒤에 이름이 없습니다.`
Zoom: the existing picture zoom (`wikizoom.js`) on click.

### 6.5 UI

- Insert menu and toolbar: `다이어그램` → `순서도` / `시퀀스` inserts a small starter fence.
- Block editing: the code on the left, the drawing live on the right (300 ms after typing stops).
- Help popover with the subset on one screen: `지원하는 문법`.
- Unsupported kind (`gantt`, `classDiagram`…): `이 종류의 다이어그램은 아직 그리지 못합니다. 코드는 그대로 둡니다.`
- Print: the `<img>` prints. Share file, link, report and slides: drawn since 0.8.3, see §6.7.

### 6.6 Safety, tests, size

- The source is data; nothing in it reaches an attribute unescaped; labels are text nodes.
- No recursion on user structure deeper than one `subgraph`; every loop bounded by the caps; time box.
- Tests (`tests/test_diagram.py`): every shape and edge kind parses; chains; Korean labels sized wider than
  ASCII; cycle A→B→A lays out; 200 nodes within the time box; over caps → error with line; hostile labels
  (`<script>`, `"onload=`, `&`, `]]>`) appear only escaped and `svg.safe` holds for a fuzz of 500 random
  sources; no overlap of node boxes (rectangles checked pairwise); layers respect edge direction;
  sequence: order of messages top to bottom; unsupported kinds → `DiagramError("unsupported")`.
  Static: the hook is used by the wiki, no `innerHTML`.
- Size: ~600 lines Python (flowchart ~400, sequence ~200), ~150 JS, 3-4 days. Flowchart ships first; sequence is its own commit.

---


### 6.7 Diagrams that leave the app, and one look everywhere (0.8.3)

The owner's rule: a shared or exported diagram is a drawing, never its Mermaid or ```diagram text.

- `askdb/diagram_svg.py` draws, in pure Python and deterministically, askdb's own ```diagram spec (a line by
  line port of `boxdiagram.js` `parseSpec`/`layersOf`; `tests/test_diagram_svg.py` runs both on the same
  specs and compares the readings) and the Mermaid subset: flowchart, sequenceDiagram, and small subsets of
  stateDiagram(-v2), erDiagram and timeline. Caps: the box spec's 60 boxes / 120 arrows / 12 groups (as the
  JS), the Mermaid flowchart's 200 / 400 (as before), 60 states or entities, 40 timeline periods.
- Layout: ranks by the arrows with cycles turned (`diagram.layers_of`), barycentre ordering with stand-ins
  for long arrows (`diagram.arrange`), each arrow its own attach point (spread in the order of the other
  end, 12 px or more apart; a box grows to make room) and its own track in each gap, right-angled with
  rounded bends; groups of the box spec are bands, an arrow that skips a band takes a corridor at the side.
  Labels sit beside their own line on a paper mask, clear of boxes and of other lines.
- Look (adapted from diagram-design by Cathryn Lavery, MIT; `askdb/NOTICE-diagram-design.txt`): paper and
  ink, quiet tones for the colour words, `#강조` (accent) for the one or two focal boxes, 1 px strokes, no
  shadows, sans for names, mono for Latin technical labels (12 px sans for Hangul), a serif title.
  One table of looks (`LOOKS`) makes both the CSS classes and the slide shapes.
- Where: share files and links of notes and conversations (`wiki_share._Draw`), the answer report
  (`md.to_html` → `chart.write_report`), slides (`slides.py`: the viewer shows the SVG as a picture, the
  .pptx draws the same scene as native shapes and connectors). Under each picture a `<details>` holds the
  source, and an `SVG로 내려받기` link carries a standalone copy (its own `<style>`, light and dark).
  What cannot be drawn is a short box saying why, with the source open under it.
- Safety: classes only, no `style` attribute, no link, no script; `svg.safe` must pass; the share pages'
  tag check knows each element and attribute a diagram makes (`diagram_svg.attribute_ok`) and nothing more.
  Secrets are masked in the source before it is drawn.
- In the app: the server picture (`POST /wiki/diagram`) is the same drawing on the app's paper; the
  ```diagram view keeps its focusable HTML boxes and is restyled with the same tokens (`--dg-*` in
  `wiki.css`), arrows at right angles with their own attach points.

## 7. Files touched (summary)

New: `askdb/wiki_text.py`, `wiki_ocr.py`, `wiki_templates.py`, `wiki_notes.py` (comments + requests),
`diagram.py`, `web_wiki_more.py` (routes of §1-§6, `routes(ctx)` like the others);
`static/wikigraph.js`, `wikigraphlayout.js`, `wikidue.js`, `wikicomments.js`, `wikirequests.js`, `wikitemplates.js`.
Changed: `wiki.py` (Page properties, `act`, `load`, `in_step`, `index_sha`, `ORDER`), `wiki_links.py`
(`graph`, search group), `wiki_fs.py` (`new_note(template=)`, `follow`, trash hooks), `wiki_assets.py`
(side file with the asset), `wiki_history.py` (`WHY += "request"`), `autosync.py` (catch-up call),
`web.py` (import, `Hub.wiki_text`), `static/markdown.js` (hook), `wiki.js`, `wikiview.js`, `wikitree.js`,
`wikiedit.js`, `wikifind.js`, `wiki.css`. `exe/askdb.spec`: nothing (static is taken as a folder, `askdb`
submodules are collected **[verified]**).

## 8. Implementation order (each step is one commit that leaves the suite green)

No approval needed:

1. **Templates**: `wiki_templates.py`, routes, `new_note(template=)`, dialog, `템플릿으로 저장`. (1.5 d)
2. **Review cycle**: Page properties + `props`/`check` + tests. 2b. `/wiki/due`, pane fields, chip, panel, tree dot. (2 d)
3. **Link graph**: `wiki_links.graph` + route + tests. 3b. `wikigraph.js` local view. 3c. whole view, filters, list twin. (2.5-3 d)
4. **HTML text**: `wiki_text.py` side files + `html_text` + lifecycle with the asset. 4b. search group + label.
   4c. `index_sha`, `load`, `in_step`, `HOW_TO`; remove the old toast. (2 d)
5. **Diagrams**: `diagram.py` flowchart + tests. 5b. route + `markdown.js` hook + wiki view. 5c. editor live
   preview, insert menu, help. 5d. sequence diagrams. (3-4 d)
6. **Comments**: store + anchors + follow/trash + tests. 6b. routes. 6c. pane, selection button, underline. (3 d)
7. **Change requests**: store + hunks + accept through `save_page` + tests. 7b. routes. 7c. panel, file open, chips. (3 d)
8. **OCR, engine-neutral part**: `wiki_ocr.Engine`, fake engine, background task, catch-up, status routes, UI,
   `tesseract`-if-present engine. Ships with pictures `skipped` where no engine is found. (1.5 d)

Needs the owner or a company PC:

9. **Windows OCR engine** (`winocr` through PowerShell). 9a. **Run on a company PC** (Korean read,
   PowerShell policy, antivirus, packaged exe). Until 9a is done this is reported as *built, not verified*. (1.5 d + the visit)
10. *Only if 9a fails, with approval:* bundle `winrt-*` packages, or Tesseract with Korean data.
11. *With approval and consent text:* `모델로 글자 읽기` for one picture; first confirm the OpenCode CLI
    and the company model take a picture at all.

Total without 10-11: about 19-22 working days. Steps 1-3 and 5 touch different files and can be built in parallel.

## 9. Questions for the owner (the default holds until answered)

| # | Question | Recommended default |
|---|---|---|
| Q1 | OCR engine: Windows built-in OCR through PowerShell (nothing installed, nothing leaves the PC)? | Yes. Tesseract only if it is already on the PC. |
| Q2 | If the company PC blocks that route: approve bundling the `winrt-*` Python packages in the exe (a new dependency), or installing/bundling Tesseract with Korean data (~50-100 MB)? | `winrt-*` first (small, same Windows engine). Decide only after step 9a. |
| Q3 | May pictures be sent to the company model for reading (better quality; the picture leaves the PC and secrets in it cannot be masked)? | Not automatically. Later, one picture at a time by button, with a consent text, off by default. |
| Q4 | Read old pictures automatically in the background, or only on `지금 읽기`? | Automatically, one small batch a minute when idle; button for the impatient. |
| Q5 | Should answers use text read from pictures (it can be wrong)? | Yes, marked `첨부 글자 … 틀릴 수 있음`. HTML text: yes. |
| Q6 | Store the read text masked (a secret in a screenshot cannot be found by search)? | Yes, masked. |
| Q7 | The word for templates: `템플릿` (the toolbar already uses `서식` for formatting)? | `템플릿`. |
| Q8 | User templates in `local/wiki-templates/` (private, in backups, not inside `wiki/`)? | Yes. A visible folder inside `wiki/` would need a new reserved name and could clash with a person's folder. |
| Q9 | Default review cycle for notes without their own? | None (`0`). Offer 6 months in the settings. The `오래 안 고친 노트` list (1 year) is shown regardless, without a badge. |
| Q10 | Does editing a note count as checking it? | No. Only `점검했습니다` moves the date. |
| Q11 | The words `담당자` / `점검 주기` / `점검 필요` (to stay clear of `확정` and `원본이 바뀜`)? | Yes. |
| Q12 | Ask for the person's name once (`내 이름`) for owner and comment author? | Yes, kept in `settings.json` on this PC only. |
| Q13 | Comments outside the note file (not shared, not given to the model, not in search)? | Yes in v1. Search in comments later if asked. |
| Q14 | Change requests from a returned `.md` file, from your own parked edit, and from the model's proposals in one list? | File and own now. The model's only if the existing held-proposal flow can be folded in without a second mechanism. |
| Q15 | Diagrams: own renderer with a Mermaid subset (flowchart, sequence) instead of vendoring Mermaid (~3 MB, needs a looser style policy)? | Own renderer. Revisit only if people ask for gantt/class/state diagrams. |
| Q16 | Graph: cap at 400 notes in the whole view, local view as the default? | Yes. |
| Q17 | Show links to notes that do not exist yet as ghost nodes? | Off by default, one tick to show. |
| Q18 | Reminders only inside askdb (badge and panel), no Windows notification, no mail? | Yes. Mail and notifications belong to the server edition. |
