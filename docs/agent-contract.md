# 에이전트 menu: contract between server and screens

Source design: `docs/design-agent.md` (sections in brackets). Notes and deviations: `docs/design-agent-notes.md`.
Every path below is under the project base `/api/projects/{id}` unless it starts with `/api/` itself. Errors are the
app's usual `{"error": "<한국어 문장>", "code": "<code>"}` with 400/404/409; the screen shows `error` as given.
Times are ISO-8601 strings with offset; counts are integers. No field ever holds a file system path of the PC.

## Phase 1: 예약 작업 (§2.1, §4)

### Shapes

`Job` (definition, §4.1, exactly as stored in `local/sched/jobs.json`, plus nothing):
```json
{"id": "j3f9a1c20b7", "name": "제품 백과", "kind": "encyclopedia", "enabled": true,
 "instruction": "…", "inputs": {"sources": ["manuals"], "wiki": ["노트/회의"], "subs": []},
 "target": {"wiki_folder": "백과/제품", "chat_folder": null},
 "when": {"every": "24h", "at": "07:00", "day": null, "hours": null, "window": null, "catch_up": true},
 "mode": "suggest", "connection": null, "model": null, "same_chat": false, "keep": 30,
 "budget": {"calls_run": 40, "calls_day": 120, "pages_run": 20, "out_tokens_run": 200000},
 "created": "…", "text_version": 1}
```
- `kind`: `encyclopedia` | `ask` (Phase 1); `digest` (Phase 2). `mode`: `suggest` (default) | `auto`.
- For `ask`, exactly one destination is active. A `wiki_folder` path creates a dated note per answer with `mode=auto`
  and no chat. A `chat_folder` name creates or reuses a top-level folder. A picked `chat_folder_id` resolves the
  existing folder even if renamed or moved, and a deleted id fails closed. `same_chat` collects answers without
  sending the conversation history. Missing targets on legacy questions still use the default chat folder.
- `inputs.sources` and `inputs.wiki` limit each question to the selected synced sources and wiki excerpts.
  An empty selection uses the project. A stale source configuration requires a sync before asking.
- `when`: exactly the schedule shape of `autosync` (merged `sync-schedule`): `every` one of `off 1h 2h 3h 4h 6h 8h
  12h 24h weekdays weekly custom` (`off` = only by hand), `at` "HH:MM" (needed by `24h`/`weekdays`/`weekly`), `day` 0–6
  (Monday 0, `weekly`), `hours` 1–168 (`custom`), `window` null or `{"from": "HH:MM", "to": "HH:MM"}`, `catch_up` bool.
  `sched_when` reuses the pure functions `autosync.next_run/inside/gap` and the same validation rules.
- `connection`: a connection id or null (= the `sched` feature's choice in settings, else the default).

`JobView` = `Job` + `{"status": {...}}`:
```json
{"state": "idle|waiting|running|proposals|paused|blocked|failed", "word": "대기|실행 중|제안 있음|멈춤|연결 불가|실패|꺼짐",
 "line": "매일 07:00 · 마지막 07:02 성공 · 다음 내일 07:00", "reason": null | "문장",
 "next_due": "…" | null, "last_run": null | {"id", "at", "result", "word", "chat_id", "wiki_page", "reused"},
 "catching": false, "chat_path": "보고서 / 아침" | null, "proposals": 3, "running": null | {"run": "r…", "step": "plan|write|…", "done": 4, "total": 12}}
```

`Run` (record, §4.7): `{"id", "job", "started", "ended", "trigger": "schedule|catch_up|manual", "result":
"ok|nothing|partial|failed|stopped|limit|interrupted|missed|blocked", "word": "성공|읽을 자료 없음|일부 완료|실패|중지됨|한도에 닿아 멈춤|중단됨|건너뜀|연결 불가",
"calls": 7, "tokens": {"in": 0, "out": 0} | null, "pages": {"created": [], "updated": [], "proposed": [], "skipped": [{"page", "reason"}]},
"error": null | "문장", "reused"?: true | false, "undone": false, "can_undo": true, "chat_id"?: "c…"}` (pages are wiki page paths inside the wiki, e.g. `백과/제품/모델 A`).

Both scheduled and manual runs of encyclopedia and digest jobs use eligible existing inputs when no
changed inputs are available. `reused` identifies this fallback. The result `nothing` indicates no readable
input and `error` gives the reason. Earlier records retain their original wording. Explicit mail summaries
in encyclopedia jobs use the scoped answer path, keeping the selected wiki folder and suggest/auto mode.

`Proposal` summary: `{"id": "p…", "job", "run", "page", "title", "op": "create|update", "why", "created", "stale": false}`;
full: + `{"before": "<current text or ''>", "after": "<proposed full page text>", "base_sha": "…"}`.

### Routes

| Method, path | Body | Answer |
|---|---|---|
| `GET /sched` | | `{"jobs": [JobView], "note": "askdb가 켜져 있을 때만 실행됩니다. 실행 시각은 askdb를 실행한 PC 기준입니다. 놓친 실행은 작업별 설정에 따라 한 번 보충하거나 건너뜁니다.", "kinds": [{"id", "label", "ready": bool, "reason"}], "defaults": {"budget": {...}, "target_wiki": "백과", "target_chat": "예약 작업"}, "limits": {"instruction": 4000}}` |
| `GET /sched/options` | | `{"sources": [{"name", "label"}], "wiki_folders": ["…"], "chat_folders": [{"id", "title", "path"}], "default_connection": null \| {"name", "ready", "reason", …}, "connections": [{"id", "name", "ready", "app": bool, "reason"}], "subs": []}` |
| `POST /sched` | `Job` without `id`, `created`, `text_version` | `{"job": JobView}` (400 with a sentence on any invalid field) |
| `GET /sched/{jid}` | | `{"job": JobView, "runs": [Run] (newest first, ≤ 50), "proposals": [Proposal summary]}` |
| `PATCH /sched/{jid}` | any subset of the editable fields | `{"job": JobView}`; `enabled: true` also clears 멈춤 |
| `DELETE /sched/{jid}` | | `{"ok": true}`; pages it wrote stay; its proposals, state and runs go |
| `POST /sched/{jid}/run` | | `{"run": "r…"}`; 409 `running` when it runs |
| `POST /sched/{jid}/stop` | | `{"ok": true}` |
| `POST /sched/{jid}/reclaim` | `{"page"}` | 다시 맡기기: the job may write that page again; `{"ok": true}` |
| `GET /sched/{jid}/proposals/{pid}` | | full `Proposal` |
| `POST /sched/{jid}/proposals/{pid}/apply` | `{"text"?: edited text}` | `{"ok": true, "page"}`; 409 `changed` when the page changed since (the proposal is then refreshed: `before` is the current text) |
| `POST /sched/{jid}/proposals/{pid}/discard` | | `{"ok": true}` |
| `POST /sched/{jid}/proposals/apply-all` | | `{"applied": n, "failed": [{"id", "page", "reason"}]}` |
| `POST /sched/{jid}/runs/{rid}/undo` | | `{"restored": ["page"], "skipped": [{"page", "reason": "그 뒤에 고쳐져 되돌리지 않았습니다"}]}` |
| `GET /api/sched/settings` | | `{"calls_day_all": 400}` (account file `sched.json`) |
| `PUT /api/sched/settings` | `{"calls_day_all": 1..5000}` | same |
| `GET /agent/attention` | | `{"count": n, "items": [{"kind": "proposals|failed|paused|pairing|inbox|outbox", "text": "문장", "tab": "jobs|subs|share", "ref": "id"|null}]}` (Phase 1 fills `proposals`, `failed`, `paused`; later phases add the rest) |

Ids: job `j` + 10 hex, run `r` + 12 hex, proposal `p` + 12 hex; every route checks the pattern first, then looks the
id up in a listing (never joined into a path unchecked).

### Screens (static)
- `static/agent.js` (view `agent`: tabs 예약 작업 / 내 구독 / 내 작업 공유, strip 확인할 것 from `/agent/attention`),
  `static/agentjobs.js` (list, 새 예약 작업 dialog, job page with 실행 기록 / 제안 / 설정), `static/agent.css`.
- Nav order: 대화 · 대시보드 · 자료 · 에이전트 · 위키 · 설정; badge = `attention.count`.
- Phase 1: tabs 내 구독 and 내 작업 공유 say "다음 버전에서 쓸 수 있습니다." (replaced in Phase 2).

## Phase 2: pairing, 보기/구독, P2P (§2.2, §2.3, §3, §5, §6, §7.1, §8)

### Modules and their seams (server)
- `peer_wire` (done, commander): codes `PC1-`/`PA1-`/`PH1-`, `sign_request/check_request/sign_answer/check_answer`,
  `NonceBook`, `transcript/proof/proof_ok/confirm_digits/key_digits`, limits. `peer_tls` (done): `new_identity`,
  `sign_key/box_key/public_key/box_public/cert_sha256`, `server_context/client_context`, `PinnedConnection`, `probe`, `CertChanged`.
- `peer` (account level): identity (`peer/identity.json`, 0600, plus `peer/tls-cert.pem`/`peer/tls-key.pem` 0600
  materialised for `ssl`), `peer.json`, `peers.json`, `peer/invites.json` (keeps the invite **secret** itself, 0600:
  the HMAC needs it, a hash would be an equal key), pending pairings (≤ 10, in `peer/pending.json`), `peer-audit.jsonl`
  (5 MB × 3). `account.FILES` gains the settings files; `prefsbackup` carries `peer.json`/`peers.json` and clears them
  on another machine; `peer/` is never in a backup or export.
- `peer_shares` (project): `local/peer/shares.json` (묶음, grants, item table `i`+16 hex ↔ path), effective level.
- `peer_port.PeerPort`: one method per §6.5 row; takes the verified peer id and opaque ids only; returns plain data.
- `peer_server` (imports: stdlib, `starlette`, `peer_wire` only): the `/p1/` Starlette app on its own TLS socket,
  limits of §6.5, uniform `401 {"code":"unauthorized"}` / `404 {"code":"not_found"}` / `403 {"code":"revoked"}`.
- `peer_transport.Transport` (`async send(peer, Envelope) -> Envelope`, `async reachable(peer) -> Reason`),
  `DirectTls`, and a `Router` (direct first; hubs in Phase 4).
- `peer_sync` (project): `local/peer/subs.json`, pull (§7.1), backoff (§6.8), quotas, outbox (Phase 3 sends).

### Local routes (never from another PC: every method of `/api/peer…` and `/api/projects/{id}/peer/…` is refused
for a remote session with 403 `from_here_only`, by a prefix rule in `web.refusal`)

| Method, path | Body | Answer |
|---|---|---|
| `GET /api/peer` | | `{"available": bool, "reason": null|"문장", "consent": {"current": bool, "version": n, "text": ["문장"…]}, "me": {"id", "name"}, "listener": {"on": bool, "running": bool, "address": str|null, "port": n, "candidates": [{"address", "label"}], "error": null|"문장", "firewall": "문장 (명령은 보여 주기만)"}, "peers": [Peer], "pending": [Pending], "invites": [{"id", "expires", "used": bool}], "attention": n}` |
| `PUT /api/peer` | any of `{"on", "address", "port", "name", "consent": version}` | same as GET; turning `on` without a current consent → 400 `consent` |
| `POST /api/peer/invites` | `{"hours": 1|24|168}` | `{"id", "code", "expires"}` |
| `DELETE /api/peer/invites/{iid}` | | `{"ok": true}` |
| `POST /api/peer/pending/{rid}/approve` | `{"project", "grants": [{"share", "level": 1..4, "expires": null|epoch}]}` | `{"ok": true, "peer": Peer}` |
| `POST /api/peer/pending/{rid}/refuse` | | `{"ok": true}` |
| `PATCH /api/peer/peers/{pid}` | `{"name"}` | `{"peer": Peer}` |
| `DELETE /api/peer/peers/{pid}` | | 연결 끊기: grants of every project revoked, `bye` queued; `{"ok": true}` |
| `POST /api/peer/address-code` | | `{"code"}` (`PA1-…`) |
| `POST /api/peer/join` | `{"code", "name"?}` | `{"join": "q…", "peer_name", "addresses": ["…"], "digits": "123456", "state": "waiting"}`; 400 with the stage sentence (이름 찾기 / 연결 / 인증서 / 서명) |
| `GET /api/peer/joins` | | `{"joins": [{"join", "peer", "peer_name", "state": "waiting|approved|refused|failed", "digits", "shares": [GrantView]}]}` |
| `DELETE /api/peer/joins/{qid}` | | `{"ok": true}` |
| `GET {base}/peer/shares` | | `{"shares": [Share], "grants": [Grant], "peers": [{"id", "name"}], "pick": {"wiki_folders": [...], "wiki_notes": [...], "reports": [{"ref", "title"}], "dashboards": [] , "dash_folders": []}, "levels": [{"n": 0..4, "word"}], "expiry": [{"id", "label"}]}` |
| `POST {base}/peer/shares` | `{"name", "items": [{"kind", "ref"}], "ai": "allow|deny", "hide_sources": bool}` | `{"share": Share}` |
| `PATCH`/`DELETE {base}/peer/shares/{sid}` | same fields | `{"share": Share}` / `{"ok": true}` |
| `GET {base}/peer/shares/{sid}/preview` | | `{"items": [{"title", "kind", "size"}], "sample": {"title", "text"}}` (§8.1: the exact masked bytes of one item) |
| `PUT {base}/peer/grants` | `{"peer", "share", "level": 0..4, "expires": "1d|7d|30d|90d|none"}` | `{"grants": [Grant]}` (level 0 = 권한 거두기) |
| `GET {base}/peer/audit` | `?peer=` | `{"lines": [{"at", "peer", "name", "action", "share", "title", "bytes", "code"}]}` |
| `GET {base}/peer/subs` | | `{"subs": [Sub], "joins": [...approved joins not yet taken]}` |
| `POST {base}/peer/subs` | `{"join"|"peer", "share", "when", "in_search": false, "to_ai": false}` | `{"sub": Sub}` |
| `GET {base}/peer/subs/{sid}` | | `{"sub": Sub, "items": [{"id", "kind", "title", "path", "size", "changed"}], "outbox": [...]}` |
| `GET {base}/peer/subs/{sid}/items/{iid}` | | `{"title", "kind", "text"}` (markdown, rendered by the app's sanitised markdown path; level 1 fetches on view) |
| `POST {base}/peer/subs/{sid}/pull` | | `{"ok": true}` (a 작업 panel entry, kind `pull`) |
| `PATCH {base}/peer/subs/{sid}` | `{"when", "in_search", "to_ai", "consent": version}` | `{"sub": Sub}` |
| `DELETE {base}/peer/subs/{sid}` | `?keep=1` keeps the copy | `{"ok": true}` |
| `POST {base}/peer/subs/{sid}/address` | `{"code"}` | `{"sub": Sub}` |
| `POST {base}/peer/subs/{sid}/test` | | `{"ok": bool, "stage": "이름 찾기|연결|인증서|서명|권한", "text"}` |

Shapes: `Peer` `{"id", "name", "host", "addresses", "port", "paired_at", "last_seen", "state", "digits"}`; `Pending`
`{"id": "w…", "name", "address", "digits", "at"}`; `Share` `{"id": "h…", "name", "items": [{"kind", "ref", "title", "ok": bool}], "ai", "hide_sources", "raw": []}`;
`Grant` `{"peer", "share", "level", "word", "expires", "at"}`; `Sub` `{"id": "s…", "peer", "peer_name", "share", "share_name",
"level", "word", "last_ok", "state", "state_word", "next_try", "items", "bytes", "in_search", "to_ai", "ai_allowed", "when"}`.
Levels: 0 없음, 1 보기, 2 구독, 3 제안, 4 편집. Expiry choices: `share.CHOICES` + `none` (무기한).

### Wire (`/p1/`), as the publisher serves it (`peer_server`, `peer_port`)

Headers: §6.4. Every answer is signed (`peer_wire.sign_answer`); its `request_nonce` is the request's
`X-Peer-Nonce` header or `""`, so unsigned requests (`hello`, `pair`) send that header too.
`X-Peer-Addresses` is `peer_wire.pack_addresses` (host name first, then IPs). Errors are `{"code"}`:
401 `unauthorized` | `clock`, 403 `revoked`, 404 `not_found`, 429 `rate` | `busy` (ten requests wait),
413 `too_large`, 400 `bad_request`.

| Method, path | Body / query | Answer |
|---|---|---|
| `GET /p1/hello` | unsigned | `{"proto": [1], "features": [...], "id", "public_key", "box_key"}` (b64). The keys are needed for the pairing transcript; the caller checks `id == peer_id(public_key)` |
| `POST /p1/pair` | unsigned: `{"invite", "name", "public_key", "box_key", "cert_sha256", "nonce", "proof", "return"?: {"host", "ips", "port"}}` | `{"state": "waiting", "digits", "id", "name", "public_key", "box_key", "cert_sha256", "addresses", "port"}` (the caller computes its own digits, never shows these) |
| `GET /p1/pair/{invite}` | signed with the new key | `{"state": "waiting|approved|refused", "shares"?: [...]}` |
| `GET /p1/shares` | signed | `{"shares": [{"id", "name", "level", "ai", "expires"}]}` |
| `GET /p1/shares/{sid}/manifest` | `?after=<cursor>` | `{"share": {"name", "level", "ai"}, "items": [{"id", "kind": "note|picture|report", "title", "path", "sha", "size", "changed"}], "removed": [ids, first page only], "more", "cursor"}`: the whole list every pull, by item id; what is not listed is gone |
| `GET /p1/shares/{sid}/items/{iid}` | `If-None-Match: <sha>` | the bytes, `X-Peer-Sha`; 304 when unchanged. A note is markdown with front matter `title`, `status`, `updated`; its pictures are `assets/<name>` (from the share's root); a report is `{"title", "kind": "report", "at", "sheets": [{"name", "rows"}]}` |
| `POST /p1/addresses` | `{"host", "ips", "port"}` | `{"ok": true}` |
| `POST /p1/bye` | `{"share"?: id}` | `{"ok": true}` |
| proposals, `PUT` item | | 404 until Phase 3 |

### Subscriber side, as built (`peer_transport`, `peer_join`, `peer_sync`, `peer_copy`, `web_peersubs`)

Modules: `peer_transport` (`Envelope` = method, path, query, headers, body, status, via; `DirectTls`, `Router`,
`Client`, which signs and checks above the transport), `peer_join` (account `peer/joins.json`), `peer_sync`
(subs, pulls, clock, the routes' actions), `peer_outbox` (project `local/peer/outbox/`, account `peer/outbox/`),
`peer_copy` (read side: what jobs and chats may use). `signature` also covers an unreadable answer.

Added to the route table above (all refused to another PC):

| Method, path | Body | Answer |
|---|---|---|
| `POST {base}/peer/subs/{sid}/stop` | | `{"ok": true}` (stops a running pull; the 작업 panel's 중지) |

Shapes as built:
- `POST /api/peer/join` errors: 400 `code` | `expired`, 409 `used` | `own`, or 400 with `"<단계>: 문장"` and code
  `name|connect|cert|signature|permission|clock`.
- `JoinView` (`GET /api/peer/joins`, and `joins` of `GET {base}/peer/subs`): `{"join", "peer", "peer_name",
  "state": "waiting|approved|refused|failed", "digits", "addresses": [...], "shares": [GrantView]}`.
- `GrantView`: `{"id", "share" (= id), "name", "level", "word", "ai": "allow|deny", "ai_allowed", "expires": str|null}`.
- `POST {base}/peer/subs` answers 201 `{"sub"}` and starts the first pull; `in_search`/`to_ai` true there need
  `consent`; 409 `exists` for a 묶음 already subscribed.
- `PATCH`: turning a switch on needs `consent` = `GET /api/peer`'s `consent.version` (400 `consent`); 409
  `ai_denied` while the share says `deny`; 409 `level` at level 1 (보기 feeds no search or job).
- `Sub` also has `"state": "new|ok|waiting|ended|unpaired|address|cert|clock|disk|error"`. `state_word` is the
  sentence shown ("" when there is nothing to say); `next_try` only while a failed pull waits.
- `GET {base}/peer/subs/{sid}` `items`: notes and reports (pictures are not listed). `outbox` entry:
  `{"id", "sid", "title", "kind": "bye|addresses|proposal|edit", "action", "state": "waiting|failed",
  "state_word", "next_try"}`: this subscription's sends and the account's (`sid` null); 다시 보내기/버리기 are on the
  보낸 제안 list, whose `oid` is this `id`.
- `GET .../items/{iid}`: a report comes as markdown tables. 409 `ended|unreachable|changed` for a level-1 view.
- `POST .../test`: `{"ok", "stage": "이름 찾기|연결|인증서|서명|권한", "text"}`.
- `POST /p1/addresses` and `POST /p1/bye` bodies carry `"key"` (32 hex): the publisher remembers keys for 30
  days (account `peer/keys.json`) and answers a repeat with `{"ok": true}`.

예약 작업 `digest` (구독 요약):
- `inputs` = `{"sources": [], "wiki": [], "subs": ["s…"]}` (a digest reads subscriptions only; other kinds take
  none). Each needs a level ≥ 2 copy with 내 AI로 보내기 on. `target` is a wiki folder (default) or a chat folder.
- `GET {base}/sched/options` `subs`: `[{"id", "name": "<PC> › <묶음>", "ai_ok": bool}]`.
- `POST {base}/wiki/ai` answers 422 `from_peer` when a picked reference note or conversation holds another PC's
  content (§8.2); such notes are also left out of its evidence search.
- Its note's front matter has `from_peer: [peer ids]` (chat entries too); share links refuse both, 내 작업 공유
  refuses the note.

## Phase 4: the optional hub (§13) and 중계 서버 mode (owner requirements of 2026-12-16)

### Owner requirements (binding, beyond §13)
- 설정 has a switch **중계 서버 모드** (off by default). Turning it on asks the hub password, explains what a hub is,
  and confirms. On: a main-menu item **중계 서버** (`data-view="hub"`) appears next to 대화/자료/에이전트. Off: the hub
  listener stops, the menu item hides, the data stays (deleting it is a separate, explicit action).
- The menu manages the hub: start/stop and status; listen address/port with the OS firewall command **shown, never run**;
  허브 코드 creation and revocation; pending enrolments approve/reject (approval is always required); members (name,
  host, last seen, remove/block); mailbox usage (count, bytes, quotas, expiry, 지금 정리; never contents); log (no
  contents); backup/restore of hub data; settings (quotas, retention). The screen says the hub works only while askdb
  runs on this PC (the app registers no login item or service).
- `askdb hub serve --data <dir> [--port] [--address]` runs the same hub without a screen; both use the same data
  directory format. Default data dir for the app: `<account folder>/hub/`.
- **Password gate, server side, on every entry path.** The default password is a constant in code used only until
  changed (never printed in README, notes, UI or logs). Stored: a salted `hashlib.scrypt` hash in `<data>/admin.json`
  (0600) together with the on-state (`on`), `changed`, and the wrong-try counter. The password is needed for: turning
  the mode on; opening the menu in a new admin session; deleting hub data; restoring a hub backup; `askdb hub serve`
  (prompt, or `--password-stdin`). Admin session: a separate in-memory token (cookie `hubadmin-<port>`), from a
  password check, cleared on restart and after 30 minutes idle, and by 잠그기. Wrong tries: 5 free, then a growing
  delay (2^(n-5) s, at most 1 h), persisted in `admin.json`. Constant-time compare. While the default is in use: banner
  "기본 비밀번호를 쓰고 있습니다. 바꿔 주세요", and the hub refuses to listen on any non-loopback address until changed.
  비밀번호 변경 needs the current one; new ≥ 4 characters (8+ recommended). Restoring a settings backup or editing
  `settings.json`/LAN files can never turn the mode on: only `admin.json`, written after a password check, holds `on`.
  Hub data present but `admin.json` missing or unreadable → refuse with how to reset (delete the hub data folder);
  never fall back to the default silently. Honest note: someone with full access to this PC's files can still remove
  the hub data.
- Management routes are local only: every method of `/api/hub…` is refused for a remote session (403 `from_here_only`,
  the `PEER_PATHS` rule of `web.refusal`), and the hub's own `/h1/` listener serves no management route.

### Local routes (`/api/hub…`; all but the first three need the admin session, else 401 `hub_locked`)

| Method, path | Body | Answer |
|---|---|---|
| `GET /api/hub/mode` | | `{"on": bool, "unlocked": bool, "default_password": bool, "problem": null|"문장", "wait": 0 (seconds before the next try)}` |
| `POST /api/hub/mode` | `{"on": true, "password"}` / `{"on": false}` (session) | same as GET; `on` also unlocks |
| `POST /api/hub/unlock` | `{"password"}` | same as GET mode; 401 `bad_password` with `wait` |
| `POST /api/hub/lock` | | `{"ok": true}` |
| `POST /api/hub/password` | `{"current", "new"}` | `{"ok": true}`; 400 `too_short` |
| `GET /api/hub` | | `{"running", "address", "port", "candidates": [{"address", "label"}], "firewall": {"os", "command", "note"}, "members": n, "pending": n, "settings": HubSettings, "default_password": bool, "note": "askdb가 켜져 있는 동안에만 중계 서버가 동작합니다. 앱은 로그인 항목이나 서비스를 등록하지 않습니다.", "error": null|"문장"}` |
| `POST /api/hub/start` | `{"address", "port"}` | as GET; 409 `default_password` for a non-loopback address |
| `POST /api/hub/stop` | | as GET |
| `GET /api/hub/invites` | | `{"invites": [{"id", "expires", "used"}]}` |
| `POST /api/hub/invites` | `{"hours": 1|24|168}` | `{"id", "code", "expires"}` (`PH1-…`) |
| `DELETE /api/hub/invites/{id}` | | `{"ok": true}` |
| `GET /api/hub/members` | | `{"members": [{"id", "name", "host", "addresses", "last_seen", "state": "active|pending|blocked", "digits", "bytes"}]}` |
| `POST /api/hub/members/{id}/{approve|reject|block|unblock|remove}` | | `{"ok": true}` |
| `GET /api/hub/usage` | | `{"packages": n, "package_bytes": n, "boxed": n, "boxed_bytes": n, "per_member": [{"id", "name", "bytes", "boxed"}], "free_bytes": n, "settings": HubSettings, "last_cleanup"}` |
| `POST /api/hub/cleanup` | | `{"removed": {"packages": n, "boxed": n, "bytes": n}}` |
| `GET /api/hub/log` | `?after=` | `{"lines": [{"at", "member", "action", "bytes", "code"}], "next"}` |
| `GET /api/hub/backup` | | a file `hub-backup-<date>.zip` (sqlite backup API copy + identity.json + admin.json; blobs left out) |
| `POST /api/hub/restore` | multipart file + `password` | `{"ok": true}` (hub stopped first) |
| `PUT /api/hub/settings` | HubSettings subset | `{"settings": HubSettings}` |
| `DELETE /api/hub/data` | `{"password", "confirm": "삭제"}` | `{"ok": true}` (mode off, data folder removed) |

`HubSettings`: `{"member_mb": 1024, "package_mb": 200, "box_kb": 64, "box_waiting": 500, "per_minute": 120,
"free_floor_mb": 1024, "keep_days": 30, "unseen_days": 180, "directory": "open|closed", "mailbox": true,
"approve": "manual"}` (`approve` is fixed to `manual` in the app: approval is always required).

### Wire (`/h1/`), as built (`hub_server`, `hub`; the member side builds on this)

TLS pinned to the fingerprint in the `PH1-` code; headers, signing and signed answers as §6.4
(`peer_wire.sign_request` / `check_answer`, the hub's certificate hash and the hub's key). Errors `{"code"}`:
401 `unauthorized`|`clock`, 403 `pending`|`blocked`|`closed`, 404 `not_found`|`no_mailbox`, 409 `conflict`,
413 `too_large`|`quota`, 400 `bad_request`|`unknown_recipient`, 429 `rate`|`busy`, 507 `full`.

| Method, path (query as signed) | Body | Answer |
|---|---|---|
| `GET /h1/hello?invite=<id>` | unsigned | `{"proto": [1], "features": ["directory", "mailbox"?]}`, plus `"id", "public_key"` for an open invite |
| `POST /h1/enrol` | unsigned: `{"invite", "nonce" (32 hex, also `X-Peer-Nonce`), "name", "public_key", "box_key", "cert_sha256", "keys_sig", "proof", "host", "ips", "port"}` | `{"state": "pending"` (or the known state)`, "digits", "id", "public_key", "cert_sha256"}` |
| `GET /h1/me` (any state), `PUT /h1/me` `{"name"?, "host"?, "ips"?, "port"?}` | | `{"id", "name", "state", "features"}` / `{"ok": true}` |
| `GET /h1/members` (`?id=` alone when the directory is closed) | | `{"members": [{"id", "name", "public_key", "box_key", "cert_sha256", "keys_sig", "host", "addresses", "port", "last_seen"}]}` |
| `PUT /h1/packages/<h+10 hex>/<seq>?to=<id,id>&full=0|1` | the sealed bytes | `{"seq", "bytes"}`; a seq is used once (same bytes again are fine) |
| `GET /h1/packages?after=<cursor>` | | `{"packages": [{"id", "from", "share", "seq", "full", "size", "sha", "at"}], "more", "cursor"}` |
| `GET /h1/packages/<share>/<seq>?from=<sender id>` | | the bytes |
| `DELETE /h1/packages/<share>[/<seq>]` (own only) | | `{"removed": n}` |
| `POST /h1/box/<recipient>` | one sealed envelope | `{"id"}` |
| `GET /h1/box?after=` , `DELETE /h1/box/<id>` | | `{"items": [{"id", "from", "at", "size", "data" (b64)}], "more", "cursor"}` / `{"ok": true}` |
| `POST /h1/leave` | | `{"ok": true}` |

`keys_sig` = `peer_box.sign_keys(sign key, box public, cert_sha256)`. **A member checks `keys_ok` on every
directory entry** before it encrypts to `box_key` or pins `cert_sha256`, and `peer_wire.peer_id(public_key)
== id`. Sealing: `peer_box.seal / open_package / seal_envelope / open_envelope / check_sequence`.

### Member side, as built (`peer_hubs`, `peer_mailbox`, `peer_packages`, `web_peerhub`)

`peer.json` `hubs`: `[{id, host, addresses, port, cert, public_key, state: pending|active|refused, digits, last_ok,
error, told}]`. Local routes (under `/api/peer`, so refused to every other PC):

| Method, path | Body | Answer |
|---|---|---|
| `GET /api/peer/hubs` | | `{"hubs": [{"id", "host", "port", "state": "pending|active|refused|error", "last_ok", "error", "digits"}]}` |
| `POST /api/peer/hubs` | `{"code": "PH1-…"}` | 201 `{"hub"}`; 400 `code` `expired`, 409 `used`, or `"<단계>: 문장"` |
| `DELETE /api/peer/hubs/{id}` | | `{"ok": true}` (`POST /h1/leave`, removed here even when the hub is away) |
| `GET /api/peer/hubs/{id}/members` | | `{"members": [{"id", "name", "last_seen", "paired"}]}`: only entries whose `keys_sig` and id hold; 409 `pending` unless active |
| `POST /api/peer/hubs/{id}/pair` | `{"member": id}` | `{"join", "peer_name", "digits", "state": "waiting"}` (a `JoinView` also in `GET /api/peer/joins`) |

Boxed envelope (inside `peer_box.seal_envelope`, JSON): `{"t": "req", "m", "p", "q", "h", "b"}` (the signed §6.5
request; rows `addresses`, `bye`, proposals, `PUT` item only) | `{"t": "res", "n": request nonce, "s", "h", "b"}`
(signed answer) | `{"t": "pair", "name", "public_key", "box_key", "cert_sha256", "keys_sig", "return"}` |
`{"t": "paired", "state": "approved|refused", "shares"}`. The envelope sequence grows per sender. A boxed request's
signature is checked at its own `X-Peer-Time` (at most 30 days old); the sequence stops repeats. The sender waits up
to 40 s only for a PC the hub saw in the last 150 s; else the outbox keeps the send. A late answer settles it by
the same function as a direct one (`Outbox.settle`, matched by the idempotency key and the peer): 200, and
400/403/404/409/413 with a code; 401, 429 and 5xx leave it to be sent again. A boxed refusal carries the same
status, code and extra keys (`sha`) as a direct one. An envelope holds about 60 KB: larger sends go direct only.

Package plaintext (inside `peer_box.seal`, id = share id): `u32 header length · header JSON · item bytes`, header
`{"v": 1, "share", "name", "level", "ai", "at" (publisher clock), "prev", "full", "items": [manifest lines, all],
"blobs": [{"id", "size"}]}`. The subscriber takes `seq > hub_seq` only, refuses an inner id or sequence that differs
from the listing, and skips a package whose `at` is older than its last direct pull (`pub_at`). Publisher state:
`local/peer/packages.json`. With 공유 off, or a recipient gone, the publisher deletes its packages on the hub.

## Phase 3: 제안 (level 3) and 편집 (level 4) (§2.3 받은 제안/기록, §2.4, §7.2, §7.3)

Wire (`/p1/`, rows of §6.5): `POST /p1/shares/<sid>/proposals` `{"item"?: iid, "title"?, "base_sha", "text", "message",
"key"}` → `{"id": "p…", "state": "waiting"}` (≥ 3; a new note only inside a granted `wiki_folder`; text ≤
`min(wiki_limits.limit(), 2 MB)`; 50 waiting and 20 MB per peer; the key makes a repeat answer the first result);
`GET /p1/proposals/<pid>` → `{"state": "waiting|applied|declined", "reason"}` (own only); `PUT /p1/shares/<sid>/items/<iid>`
`{"base_sha", "text", "key"}` → `{"sha"}` | 409 `{"code": "changed", "sha"}` | 409 `{"code": "busy"}` (open draft or
unsaved text) | 429 `{"code": "rate"}` above 30 writes/hour/peer (the subscriber then sends it as a proposal).
Publisher files: `local/peer/inbox/<pid>.json`; writes keep `wiki_history.keep(why="peer")`, an audit line, and the
page's front matter `peer_edit: {peer, at, sha}` so the page shows "‹이름›이 고침 · 되돌리기".

### Local routes (publisher)
| Method, path | Body | Answer |
|---|---|---|
| `GET {base}/peer/inbox` | | `{"proposals": [{"id", "peer", "name", "share", "item"?, "page"?, "title", "message", "at", "state", "stale": bool}]}` |
| `GET {base}/peer/inbox/{pid}` | | + `{"current": "<text now or ''>", "proposed": "<text>", "base_sha", "current_sha"}` |
| `POST {base}/peer/inbox/{pid}/apply` | `{"text"?: edited}` | `{"ok": true, "page"}`; 409 `changed` when the page moved since it was shown |
| `POST {base}/peer/inbox/{pid}/decline` | `{"reason"}` (≤ 500) | `{"ok": true}` |
| `GET {base}/peer/edits` | `?peer=` | `{"edits": [{"page", "peer", "name", "at", "sha", "can_undo": bool}]}` (level-4 writes, newest first) |
| `POST {base}/peer/edits/undo` | `{"page", "sha"}` | `{"ok": true}` or 409 `{"code": "changed"}` (then the history opens) |

### Local routes (subscriber)
| Method, path | Body | Answer |
|---|---|---|
| `POST {base}/peer/subs/{sid}/proposals` | `{"item"?: iid, "title"?, "text", "message"}` | `{"sent": bool, "outbox": oid}` (queued when the other PC is off) |
| `GET {base}/peer/subs/{sid}/proposals` | | `{"proposals": [{"id", "oid", "item"?, "title", "message", "at", "state": "queued|waiting|applied|declined|failed", "state_word", "reason"}]}` |
| `PUT {base}/peer/subs/{sid}/items/{iid}` | `{"text", "base_sha"}` | `{"state": "saved|queued|conflict|busy|rate", "sha"?, "theirs"?: {"text", "sha"}}` (level 4; conflict shows both, nothing merged) |
| `POST {base}/peer/subs/{sid}/outbox/{oid}/retry` · `DELETE …/outbox/{oid}` | | `{"ok": true}` (다시 보내기 / 버리기 of a failed send) |
| `GET {base}/peer/bound` | | `{"subs": [{"id", "name", "level", "items": [{"id", "title", "path", "kind"}]}]}` (the 구독 › section of the wiki tree, §2.4) |

### As built (server; additions to the tables above)

- `POST …/proposals` (wire and local) also takes `"folder"`: the folder of a new note as the manifest shows it
  (first part = the granted folder's own name, e.g. `제품/부속`); without it, the 묶음's first `wiki_folder`.
- Wire texts are note bodies (no front matter), as the item is shared: `base_sha` is the item's `sha`. The
  publisher lays the peer's changes on the page's own lines, so links, pictures, hidden secrets and 근거 stay.
- Wire refusals added: 409 `changed` (+`sha`), 409 `busy` (open draft, sync or build), 409 `full` (50 waiting /
  20 MB), 400 `front_matter`, 400 `secrets` (a line with a hidden secret changed or removed, or a new line with
  `[REDACTED]`), 413 `too_large`. Below level 3 / 4: 404 `not_found`.
- Publisher: a proposal also has `share_name`, `reason`, `folder` (new note); `page` is the note's path. `GET
  …/inbox/{pid}` may add `note` (why `proposed` could not be laid on the page; then it is the peer's text and
  적용 needs `text`). `apply` takes `"title"` for a new note; 409 `changed` also when it was never opened, 409
  `busy` with a draft, 409 `decided`. Front matter `peer_edit.sha` is the sha of the text before the write (the
  version 되돌리기 restores); `edits[].sha` is the page's sha after it (what `undo` sends back). 확인할 것 has
  `inbox` (tab `share`, ref = proposal id) and `outbox` (tab `subs`, ref = sub id).
- Subscriber: `GET …/subs/{sid}/items/{iid}` of a note adds `sha` (= `base_sha`), `body` (without front matter)
  and, while my edit waits, `pending: {"oid", "text", "at", "state", "state_word", "base_sha"}` (the editor goes on
  from that text and base, so a newer copy shows as a conflict instead of being overwritten). `text` may be sent with
  the copy's own front matter; it is taken off. `GET …/proposals` entries also have `kind`
  (`proposal|edit`); `id` is null until the other PC answered. `PUT` answers `{"state": "rate", "sent",
  "outbox"}` (it went as a proposal) and `{"state": "queued", "outbox"}`. A queued edit that meets a newer page
  is `failed` with the reason; its text is kept.

## Phase 3b: 원본 자료 (§7.5)

Off by default. A raw entry is added to one 묶음 after the list of what would be copied was confirmed.

`Share.raw` (screen): `[{"id": "r…", "kind": "source_docs|table_snapshot", "ref": "<source|table>", "at", "bytes",
"ok", "reason", "count"}]`; `table_snapshot` also `"rows"`, `"rows_cut"` (`count` = number of files). `ok: false`
means it is not sent now (the source became masked, mail, a repository…; a column is masked since the freeze).

| Route | Body / query | Answer |
|---|---|---|
| `GET {base}/peer/shares/{sid}/raw/options` | | `{"sources": [{"ref", "ok", "reason", "documents"}], "tables": [{"ref", "source", "rows", "ok", "reason"}]}` |
| `GET {base}/peer/shares/{sid}/raw/preview` | `?kind&ref` | `{"kind", "ref", "files": [{"name", "size"}], "bytes", "confirm"}`; documents also `"documents"`; a table also `"columns"`, `"left_out"`, `"rows"`, `"rows_cut"` |
| `POST {base}/peer/shares/{sid}/raw` | `{"kind", "ref", "confirm"}` | `{"ok", "id"}`; 400 `confirm` without it, 409 `stale` when the list changed, `not_offered`, `too_large`, `exists`, `full` |
| `DELETE {base}/peer/shares/{sid}/raw/{rid}` | | `{"ok", "id"}` |
| `POST {base}/peer/shares/{sid}/raw/{rid}/refresh` | | `{"ok", "id"}` (tables only: 다시 만들기) |

Offered: sources of type `folder`, `files`, `site`, and the warehouse tables of those (`raw.<name>`). Never:
`github` or any folder that is or holds a git repository, mail (pst/ost/msg/eml), a source with `masked: true` or
`secret: true` in `project.yaml`, folders under `local/` or another PC's `subscribed/`, documents with a private key,
git commit tables, models written by hand.

- `source_docs` sends the documents that were listed at confirmation, with their current text (masked again with
  `ingest.redact`). Files added to the source later are not sent; removed ones leave the 묶음. At most 2,000.
- `table_snapshot` is frozen as CSV (UTF-8, header row) at add and at 다시 만들기: at most 100,000 rows, 200 columns,
  2,000 characters a cell; text that starts like a spreadsheet formula gets a leading `'`. Columns the sync would
  drop (sensitive names, `drop_columns`) are left out. Kept in `local/peer/raw/<sid>/<rid>-<n>.csv`.
- At most 10 entries a 묶음, 200 MB an entry. With `hide_sources`, names on the wire are `자료 n` / `표 n`.

Manifest and item: kinds `source_doc` (`text/plain`) and `table` (`text/csv`), ids `i…` as for other items,
`path` `원본/…` (display only). Each item is at most 20 MB; a larger document or table is several items. An older
subscriber counts them as newer and skips them. Read-only at every level: no proposal and no write (level used: at
most 2). Hub packages carry them like other items.

Subscriber: `subscribed/<sub>/raw/<iid>.txt|.csv`. `GET {base}/peer/subs/{sid}/items/{iid}` answers `kind`
`source_doc` (plain text, first 400,000 characters) or `table` (markdown table of the first 200 rows). Search and
digest jobs read them only under the same `in_search` / `to_ai` consent as notes, and the same cut.

Audit actions: `raw.add`, `raw.remove`, `raw.refresh`.
