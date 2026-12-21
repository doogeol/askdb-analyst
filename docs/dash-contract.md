# Dashboard tree: storage and API contract (P1, frozen for P2 / P3 / P4)

Base `/api/projects/{p}/dash`. JSON in, JSON out. Errors are `{"error": text, "code": code}` with the status in the tables; a 409 `changed` also carries `"server": <page shape>` (the file as it is now). Every change is one at a time under the project's write gate; a running sync answers 409 `busy`. Design: `docs/design-dashboard-tree.md` (branch dash-tree). Words in `error` are Korean and meant to be shown.

## Files

```
dashboards/<folder>/<name>.dash.json     folders at most 3 levels; names never start with "." and never hold / \ control chars or Windows device names
dashboards/assets/<20 hex>.html|png|jpg|gif|webp
dashboards/.trash/<YYYYMMDD-HHMMSS-6hex>/{item.json,payload/…}
local/dash-drafts/<dashboard id>.json    {"version":1,"id","sha","ops":[…],"saved_at"}
local/dash-proposals/<p>.json            AI proposals, swept after 24 h
boards/dashboard.v1.json                 the old single board, kept after migration, never read again
```

A dashboard file: `{"version":2,"id":"b<10 hex>","title","created","note","cards":[…]}`, `indent=1`, `ensure_ascii=False`, one trailing newline. Card ids `d<10 hex>`. `w` in 3,4,6,8,12; `h` 1..6 (derived on every write for the previous app; the truth is `layout`, below). Limits: 200 dashboards, 24 cards, 6 app cards, file 256 KB, title 120, text card 20,000. `sha` = sha-256 hex of the file bytes.

Card types: `query` (`title view sql chart? column? from question saved`), `text` (`text`), `link` (`title url`), `image` (`asset alt`), `wiki` (`path`), `app` (`title current data versions`), `slot` (`want hint`), `diagram` (`title source lang`; added by P2: the drawing's source text, <= 12,000 chars, `lang` `diagram`|`mermaid`, default 12x4 (P3), drawn by the in-app renderer, never SQL; op `diagram` `id?, title?, source, lang?, w?, h?`). An unknown `type` is kept untouched and shown by the page as "이 버전에서 볼 수 없는 카드입니다". **No response of this API holds a card's `sql`, and no request can carry one** (D4).

Migration (automatic, first `/dash` request, also repaired by running again): `boards/dashboard.json` becomes `dashboards/대시보드.dash.json` with the same card ids and order (`w` 2 -> 12, 1 -> 6; `h` by view), `boards/reports.json` items get `"dashboard": "<id>"`, the old file is renamed `boards/dashboard.v1.json`. A damaged old file changes nothing and `GET /dash` answers `"notice"`. From then on `/board` routes answer 410 `moved`.

## Tree

| Route | Body | Answer |
|---|---|---|
| `GET /dash` | | `{folders:[{path,name,depth,count}], dashboards:[{id,path,folder,name,title,cards,sha,damaged,updated}], trash:n, max:200, templates:[{id,title,cards}], notice:null\|text}` ; a damaged file has `id:null, sha:null, damaged:true` |
| `POST /dash/new` | `{folder:"" \| "a/b", title, template:"blank"}` | 201 `{id,path,sha}`; a missing folder is made (3 levels) |
| `POST /dash/folders` | `{parent:"", name}` | 201 `{path}` |
| `POST /dash/rename` | `{type:"dashboard"\|"folder", id\|path, title\|name, sha?, dry?}` | `{path,id?,sha?}`; dry on a folder: `{dashboards:n}` |
| `POST /dash/move` | `{type, id\|path, to:"folder path or ''", sha?, dry?}` | `{path,id?,sha?}` |
| `POST /dash/duplicate` | `{id}` | 201 `{id,path,sha}` (new card ids) |
| `POST /dash/delete` | `{type, id\|path, sha?, dry?}` | `{trash:"<trash id>"}`; dry: `{dashboards:n, cards:n}` |
| `POST /dash/delete-many` | `{items:[{type, id\|path, sha?}]}` (1~500; 안에 든 것은 폴더와 함께) | `{removed:[{type, id?, path, trash}], failed:[{type, id?, path?, error, code}]}` (항목마다; 없는 것은 `not_found`) |
| `GET /dash/trash` | | `{items:[{id,type,title,rel,deleted_at,dashboards}], unused:[{asset,bytes}]}` |
| `POST /dash/trash/{id}/restore` | | `{path,id?}` (taken name: " (복원)") |
| `DELETE /dash/trash` / `DELETE /dash/trash/{id}` | | `{}`; id is a trash id or an unused asset name; the first empties items and unused assets |
| `GET /dash/search?q=` | | `{hits:[{id,path,title,kind:"dashboard"\|"card"\|"text",card?,snippet}]}` (titles, card titles, text cards; never SQL or app source) |

A dashboard operation carries the `sha` the person saw; a mismatch is 409 `changed`. Errors: 400 `bad_name`/`reserved`/`too_deep`/`too_long`, 404 `not_found`, 409 `exists`/`full`/`busy`/`draft` (a dashboard with an unsaved draft is not renamed, moved or deleted; nor a folder holding one)/`target` (folder into itself)/`damaged`.

## One dashboard

`GET /dash/b/{id}` -> page shape
`{id,path,folder,title,note,created,sha,max:24,warehouse:bool,synced_at,busy:false,draft:bool,cards:[card]}`.
A query card: `{id,type:"query",title,view,w,h,from,question,state:"pending"|"ok"|"error",result?,chart?,number?,ran_at?,synced_at?,message?}`. Other types are as stored (`text`, `url`, `asset`, `path`, `alt`, `want`, `hint`; an app without source: `{id,type,title,w,h,current,data,versions}`).

`PATCH /dash/b/{id}` `{sha, ops:[…]}` -> `{sha, dashboard: page shape, made:[{op, id}]}` (`made`: for each op index of the request, the card ids that op made); all or nothing; 409 `changed` with `server`.

| op | fields |
|---|---|
| `title` | `title` |
| `note` | `note` (<= 2000) |
| `order` | `order:[all card ids]` |
| `size` | `id, w, h` (legacy size: `w` 3,4,6,8,12, `h` 1..6; kept for old drafts and old clients) |
| `layout` | `items:{<every card id>:[x,y,w,h]}, compact?` (see Layout) |
| `remove` | `id` |
| `card` | `id, title` (rename a card) |
| `text` | `id?` (edit) else new: `text, w?, h?` |
| `link` | `id?, title, url` (https://, http://, `#/wiki/…`) |
| `image` | `id?, asset, alt?` (asset from `POST /dash/assets`) |
| `wiki` | `id?, path` |
| `slot` | `want, hint?` (new slot) |
| `fill` | `id` (a slot), `chat, entry, view, title?` (SQL comes from the stored answer on the server) |
| `diagram` | `id?, title?, source, w?, h?` |
| `app.*` | registered by P4 in `dash_fs.OPS` |

`POST /dash/b/{id}/cards` `{sha?, chat, entry, view, title?}` -> 201 `{id, title, sha}` pins a stored answer as a query card at the end.
`POST /dash/b/{id}/cards/{card}/move` `{sha, to:<dashboard id>, to_sha?}` -> `{sha, to_sha, to}`; the card (SQL, cache) goes to the end of the other dashboard, both files or neither; 409 `changed` (either sha; `server` is the source), `draft` (either holds an unsaved draft), `full`, `unsupported` (app card).
`POST /dash/b/{id}/refresh` `{force?, card?}` -> page shape with `busy` (true while a sync or restore runs; nothing computed then). Only stale query cards compute unless `force`.
`PUT /dash/b/{id}/draft` `{sha, ops}` -> `{saved_at}`; `GET` -> `{sha, ops, saved_at, stale}` or 404; `DELETE` -> `{}`.
`GET /dash/b/{id}/export.html|xlsx|pptx` -> the file (computed first). No SQL, path or address in it; an app card is its title and a note.
`POST /dash/assets` raw bytes, `Content-Type` image/png|jpeg|gif|webp or text/html -> 201 `{asset}`; `GET /dash/assets/{asset}` serves a picture.

## Layout (dash-grid, design `docs/design-dash-grid.md`)

The file version stays `2`; the layout has its own `layout.version = 1`. A dashboard file also holds
`"layout": {"version":1,"cols":12,"compact":bool,"order":[ids],"items":{"<card id>":[x,y,w,h]}}`: 12 columns, row 40 px, gap 16 px, `h` rows are `56h - 16` px tall. `items` is the truth (integers, 0-based `x`, `y`); `order` is written (reading order: sorted by `(y, x, id)`) and never read; `doc.cards` is stored in reading order and each card's legacy `w`, `h` are derived (`w`: 2,3 -> 3; 4 -> 4; 5,6 -> 6; 7,8,9 -> 8; 10,11,12 -> 12; `h` = `min(6, max(1, (h+1)//2))`) so the previous release shows a sane flow. Hard limits for every kind: `2 <= w <= 12`, `2 <= h <= 24`, `x >= 0`, `x + w <= 12`, `y >= 0`, `y + h <= 1000`. A card with no rect takes `(w, 2h)` of its legacy size (else 6x6) at the first free cell.

Every write (and `apply`, and a read, in memory only) runs `settle` (`askdb/dash_layout.py`, twin `static/dashlayout.js`): no block (a legacy file) becomes the CSS Grid flow of the legacy sizes with `compact:false` (a file is not rewritten by a read); rects of removed cards are dropped; a card the previous app resized, reordered or added is reconciled; overlaps are swept down. A block that is not usable (not an object, `version` not 1, `cols` not 12) is treated as absent and overwritten by the next write; it never makes a file damaged.

Op `layout`: `items` must hold exactly the ids of the cards at that point of the op list (409 `changed` otherwise); each value 4 integers inside the hard limits (400 `bad_request`), no two overlapping (400), `compact` a boolean when given (else the document's present value). The rects are stored as sent. Drafts keep the op opaque (it may name `tmp` ids). The `order` and `size` ops still work; their effect is read back as a layout.

Page shape adds `layout: {cols:12, row:40, gap:16, compact, items:{id:[x,y,w,h]}}` (cards in reading order, `w`, `h` legacy).

Export (HTML, PDF): `<div class="dg">` with `<section class="dg-N">` (`N` = index in the exported list, 0..23) placed by one rule each in the page's own `<style>`: `.dg-N{grid-column:X/span W;grid-row:Y/span H}`; under 700 px and in print the sections stack. PPTX and XLSX follow the card order. Reports keep the old stack.

App frame: `GET {a}/run?v=&data=1&fit=<16..64 alphanumerics>` adds the measuring script for that frame id; any other `fit` is ignored.

## Objects of an answer (P3b: pin each table, chart, number, diagram, code block, picture, app)

The page names an object of a stored answer; the server reads the object from the stored entry (never from the request) and makes the card. An object `key` is how a card remembers where it came from (`from: {chat, entry, object: key}`):

| kind | request object | key | card made |
|---|---|---|---|
| `answer` | `{kind, view?}` | `answer` | SQL result: a `query` card of `view` (chart/table/number, default the best); no SQL: a `text` card of the answer text |
| `table` | `{kind}` | `table` | `query` card, view table (the SQL of the answer) |
| `chart` | `{kind}` | `chart` | `query` card, view chart; when the chart cannot be re-made from its SQL: 409 `needs_keep` unless `keep`, then a static `snap` chart |
| `number` | `{kind}` | `number` | `query` card, view number (a result of one row with a number) |
| `mdtable` | `{kind, n}` | `mdtable:n` | `snap` table; `n` counts the Markdown tables of the answer text in document order (quotes included), from 0 |
| `code` | `{kind, text}` | `code:<fnv>` | `text` card holding the fenced block (language kept); `text` must equal a code block of the answer |
| `diagram` | `{kind, text}` | `diagram:<fnv>` | `diagram` card (`lang`: diagram or mermaid) |
| `svg` | `{kind, n}` | `svg:n` | `svg` card; `n` is the index of the top-level svg fence (the chat's `/svg/{n}`); only a block the server finds safe |
| `html` | `{kind, n}` | `html:n` | `app` card (source stored as an asset, never run here: P4) |
| `image` | `{kind, n, asset}` | `image:n` | `image` card; `n` counts the picture items of `entry.shows` in stored order; `asset` from `POST /dash/assets` (the page uploads the bytes it showed) |

`<fnv>` is FNV-1a 32-bit over the UTF-8 bytes of the block text, 8 lower-case hex digits (same function in `dash_objects.fnv` and the page).

Every card made from an answer has `from {chat, entry, object}`, `question`, `as_of` (when the answer was made) and `data_at` (the data time it read, when known). Masking: every word of a snapshot, a code block, an answer text and an app page goes through `ingest.redact` (and the resident-number rule); a column whose name is sensitive keeps its name and shows `(가린 값)` in every row (as a shared chat does).

New card types: `snap` (`title view:"table"|"chart"|"number" columns rows truncated chart? number? as_of data_at? from question`; static, no SQL; rows <= 200, a cell <= 300 characters, the rows together <= 40,000 bytes, more is cut and `truncated` set; default 12x4, chart 6x3, number 3x1) and `svg` (`title source as_of from`; source <= 60,000 characters and passes `svg.safe` when stored and when served; default 6x3).

A `query` card may carry `snapshot` `{columns, rows, truncated, at, data_at}`: the result as it was when the person agreed to keep data in the card (`keep: true`), masked and capped as `snap`. The page shows it while the card is not computed (state pending/error) with "<at> 기준 저장된 결과".

| Route | Body | Answer |
|---|---|---|
| `POST /dash/b/{id}/objects` | `{sha?, chat, entry, objects:[{kind, …, title?}] (1..24), keep?:false, replace?:<card id>}` | 201 `{sha, cards:[{id, type, title, object}]}`; all in one write or none. `replace` (one object only): the card keeps its id, place and size and takes the new content. Errors: 404 `not_found` (no such answer or object), 409 `needs_keep`, `full`, `changed` (with `server`), `damaged`; 400 `too_long`, `bad_request` |
| `GET /dash/pinned?chat=<cid>` | | `{pins:[{entry, object, dashboard, dashboard_title, card, title}]}`: cards of every dashboard made from that conversation (an old query card without `object` counts as its `view`) |
| `GET /dash/b/{id}/cards/{card}/svg` | | the drawing in the strict preview page (sandbox, no script, no fetch) |
| `POST /dash/b/{id}/cards/{card}/snapshot` | `{sha, keep:true}` | `{sha, dashboard}`: the computed result of a query card goes into its `snapshot` (masked, capped); 400 without `keep:true`; 409 `pending` when the card has no fresh result |

Exports: a `snap` card is a table (or its chart, or its number) with "<as_of> 기준"; an `svg` card is a note in a workbook or deck and the drawing in the HTML page; an app card stays its title, a note and its source as text.

## AI

`POST /dash/ai/propose` `{ask, folder?}` -> `{proposal, title, cards:[{index,kind:"query"|"text"|"slot",title,view?,sql?,why?,text?,want?,hint?}], dropped:[text]}`; writes nothing but the proposal file. 409 `ai_not_ready`.
`POST /dash/ai/create` `{proposal, keep:[indexes], titles?:{index:title}, title?, folder?}` -> 201 `{id,path}`; only kept cards, SQL from the stored proposal.

Templates (`template` ids): `blank`, `metrics`, `overview`, `weekly`, `apps`.

## Web app cards (P4, `askdb/dash_apps.py`, `askdb/web_dashapp.py`, `static/dashapp.js`)

A stored app card: `{id, type:"app", w, h, title, description, current:"<20 hex>.html", versions:[{asset, at, by:"chat"|"person"|"ai"|"copy", note, bytes}], data:[query card ids], from:{chat, entry, n}|null, created}`. `versions` is oldest first, at most 20 (the oldest drops off; its asset becomes unused), and its last item is `current`. A source is one HTML document of at most 512 KB (`htmlapp.MAX_APP`) stored once as `dashboards/assets/<sha-256 prefix>.html` (same bytes, same name). At most 6 app cards per dashboard. The page shape adds nothing: the source is read by the routes below.

Ops of `PATCH /dash/b/{id}` (also in drafts):

| op | fields |
|---|---|
| `app.new` | `asset, title, description?, w?, h?` (asset from `POST /dash/app-assets`); version `by: "person"` |
| `app.version` | `id, asset, note?`; the same asset as `current` changes nothing |
| `app.restore` | `id, asset` (one on the card's list) appended as the newest |
| `app.info` | `id, title?, description?` (title <= 80, description <= 300) |
| `app.data` | `id, data:[query card ids of this dashboard]` (<= 6; `[]` unbinds) |
| `app.copy` | `id`: a new card after it with the same versions, title + " (복제)" (no agreement travels) |

Routes (`{a}` = `/dash/b/{id}/cards/{card}/app`):

| Route | Body | Answer |
|---|---|---|
| `POST /dash/b/{id}/apps` | `{sha?, chat, entry, n, title?}` | 201 `{id, title, sha}`: the chat answer's page block `n` (server reads it with `htmlapp.source`), version `by:"chat"` |
| `POST /dash/app-assets` | raw bytes (octet-stream, <= 512 KB, UTF-8 or CP949) | 201 `{asset, bytes, scan}` |
| `GET /dash/app-assets/{asset}` | | `{asset, bytes, source, scan}` |
| `GET /dash/app-assets/{asset}/preview` | | the dead preview (sandbox, no script) |
| `GET {a}?source=1&v=<asset>` | | `{id, title, description, current, v, bytes, versions, data:[{id,title,columns,state}], from, consent:{run, data}, scan, source?}`; `v` defaults to current and must be on the list |
| `GET {a}/preview?v=` | | dead preview of a version |
| `GET {a}/run?v=<current>&data=1` | | the running page: `htmlapp.RUN_HEADERS`, `BOOT` first; 403 unless `Sec-Fetch-Dest: iframe`; 409 `consent` unless this PC agreed to run exactly `v` and `v` is current; rows only with `data=1` and a data agreement for this version and these bound cards |
| `POST {a}/consent` | `{v, data:bool}` | `{run:true, data}`; `v` must be current; `data:true` needs bound cards |
| `DELETE {a}/consent` | | `{}` |
| `GET {a}/file` | | the current source as a download with `htmlapp.FILE_POLICY` (no rows) |
| `POST {a}/ai` | `{ask}` | `{proposal, source, bytes, scan, base}`: nothing is stored on the card |
| `GET {a}/ai/{proposal}/preview` | | dead preview of the proposal |
| `POST {a}/ai/{proposal}/accept` | `{sha}` | `{sha, dashboard}`: a new version `by:"ai"` (not run until agreed) |

`scan` = `{bytes, too_big:bool, warnings:[{code, text, count}]}`: words for the person, never a block (the run policy blocks).
Agreements are per PC in `local/dash-consent.json` `{version:1, cards:{<card id>:{run:<asset>, data:{asset, cards:[ids]}|null, at}}}`; never in an export (it is under `local/`), dropped with the card.
`window.ASKDB_DATA` (only with a data agreement) = `{version:1, cards:{<id>:{title, columns, rows, synced_at, truncated}}, question, columns, rows, truncated}` (the top-level `columns/rows` are the first bound card's, as in the chat), masked as exports are, `htmlapp.MAX_DATA` bytes and `MAX_DATA_ROWS` rows in total. No message goes into the frame; messages out are `{askdbApp:1, kind, text}` only.
Exports (html, pptx, xlsx, print) and shares never run an app: title, description, "앱은 askdb에서만 실행됩니다", and (html) the source escaped in a closed `<details>`.
