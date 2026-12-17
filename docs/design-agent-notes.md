# 에이전트 menu: implementation notes (decisions, deviations, escalations)

Companion of `docs/design-agent.md`. Every place where the build differs from the design, every default chosen for
an open question, and every escalation is recorded here.

## Defaults for the open questions (owner: "stop asking", 2026-12-16)

| Question (design §14) | Decision used |
|---|---|
| 1. Peer listener in the desktop app | Allowed: a socket of its own, explicit opt-in, off by default. |
| 2. Level 1 보기 | Kept. |
| 3. Raw sources (3b) | Built last, off by default, behind a second confirmation. |
| 4. Default 적용 방식 | 제안만. |
| 5. Port | Configurable; `ports.PEER = 8790` is the first try and the next free one is picked. |
| 6. Hub enrolment | 허브 코드 **plus** per-person approval by the hub administrator (`--approve manual` is the default). |

## Merges before Phase 1

- `sync-schedule` and `wiki-size` merged into `agent-menu` before any Phase 1 code (designer's recommendation), so
  `sched_when` can follow the schedule grammar of `sync-schedule` and long pages can use `wiki_longgen`.
  Conflicts were import lines and one list in `tests/test_static.py`; both sides kept.

## Deviations

| Where | Design says | Built | Why |
|---|---|---|---|
| §4.1 `when` | `{every: daily, days, …}` | the merged `autosync` v2 shape (`every: 24h|weekdays|weekly|custom|1h…`, `day`, `hours`) and its pure `next_run` | one grammar, as §1 intends |
| §4.7 PC-wide daily call cap | lives in 설정 › AI 연결 | lives in the 예약 작업 tab (account file `sched.json`) | design's own merge-risk table: "put settings in the 에이전트 view itself" |
| §4.4 page front matter | `built_from: [...]` | `job_from: [...]` | `wiki_build` owns `built_from`: it would delete such a page and the trash refuses it |
| §4.3 `UNATTENDED` | `+= sched` | not added; `sched_model.check_app` asks the 더 넓게 쓰기 switch and caps | `UNATTENDED` refuses app connections outright |
| §4.2 quiet time | no run within `ASK_QUIET` of a question | scheduled and catch-up runs only; 지금 실행 does not wait | a person's press would sit for 5 minutes |
| §4.4 step 4 | `koguard.process` when present | not called (the module is not on this branch) | wire in when `ko-guard` is merged |
| §4.7 tokens | counted | `tokens: null`; the output budget is estimated from characters | `backends.complete` returns text only |

## Phase 2, subscriber side

| Where | Design says | Built | Why |
|---|---|---|---|
| §2.4 | 구독 › <이름> section in the wiki and dashboard trees | not built (optional for this piece); the copy is read on the 구독 page | left for a later piece |
| §4.6, §9.4 | a job may mix sources and a subscription | `digest` reads subscriptions only | one path for peer text |
| §8.2 | every page copied from the copy is marked | there is no copy action; digest notes, chat entries, notes and HTML apps made from an answer, and encyclopedia pages resting on marked pages are marked | |
| §8.3 | consent with its own text version | the version is `peer.CONSENT_VERSION` | the screen sends the version of `GET /api/peer` |
| §8.3 `in_search` | the copy as a source of chats | excerpts found by word match (≤ 300 files, 5 MB) added to the question as fenced notes; not in the warehouse, so no `[n]` citations. **Fixed:** an answer that got such excerpts is marked `from_peer` like one that cites a marked note (`peer_copy.extra_hook` puts it in the entry), so every refusal of marked content applies (share link, wiki AI references, notes and apps made from it, publish); the entry also keeps `peer_used` (subscription and page names, no text) and 근거 shows them under 구독한 자료. Tests: `tests/test_peer_answer_mark.py` | no change to sync or search tables |
| §6.8 | 다시 보내기 / 버리기 for a failed send | shown only | Phase 3 (proposals) needs them |
| §6.7 | | only publisher → return address is announced | the brief of this piece |

## Phase 3, server

| Where | Design says | Built | Why |
|---|---|---|---|
| §7.3 write under `hub.edit` | | `PeerPort(edit=…)`: the web layer's callback runs the write on the app's loop under `hub.edit` | the listener calls PeerPort in worker threads and `peer_server` may not import the app |
| §7.3 "secrets changes as a browser save" | | stricter: a changed or removed secret line, or a new `[REDACTED]`, is refused | a peer could otherwise steer a masked secret into text that leaves unmasked |
| §7.2 peer text on a page | | not marked `from_peer` | it would drop the page from the very 묶음 the peer reads |
| §8.2 wiki AI | | marked notes and conversations (an answer marked `from_peer`, or one that cites a marked note) are refused as wiki-AI references (`from_peer`), and marked notes are left out of its evidence search | the editor saves the AI's proposal as the person's own text, so the mark could not be carried server-side; refusing does not rest on the client |
| §6.8 "busy" for a queued write | | waits with backoff | the draft may be saved later |
| §2.4, §8.2 copy into my wiki | | unchanged from Phase 2 | |

## Phase 4, member side

| Where | Design says | Built | Why |
|---|---|---|---|
| §13.3 | built after a change settles or on a schedule | checked every 5 min, packed after 10 min without change; new recipients at once | one rule |
| §13.3 | proposals and level-4 writes through the box | yes up to about 60 KB (the envelope limit); larger wait for a direct link | `peer_box.ENVELOPE_PLAIN` |
| §13.3 | (not said) | 공유 켜기 off deletes this PC's packages from the hubs | off should mean nothing is served |
| §13.3 | (not said) | a package over 32 MB of items is split into several packages (same list, part of the bytes each) | the hub's package limit and memory |
| §13.2 | | pending enrolments of this PC's own hub are not in the 확인할 것 strip | that needs the hub admin session |

## Phase 3b, raw sources

| Where | Design says | Built | Why |
|---|---|---|---|
| §7.5 `source_docs` | one source's documents | the documents listed at confirmation; files added to the source later are not sent | the confirmation names the files |
| §7.5 `table_snapshot` | frozen file | CSV with header; formula-like text gets a leading `'`; also capped at 200 columns, 2,000 characters a cell, 200 MB | opens anywhere, safe to open |
| §7.5 "marked masked or secret" | (no such mark existed) | `masked: true` or `secret: true` on a source in `project.yaml`; no screen sets it | nothing else marks a whole source |
| §7.5 repositories | | also a local folder that is a repository or holds one with documents in it | the same content |
| §7.5 table list | warehouse tables | the raw tables of a source; hand-written models and commit tables are never offered | a hand model may join anything |

## Escalations

(none yet)

## Owner requirements added during the build (2026-12-16/17)

- 중계 서버 모드 (operator side of §13) in 설정 and its own main-menu item, managed from the app; `askdb hub serve`
  stays the headless way; same data folder format. Management routes are local only.
- A password gate on every entry path (mode on, menu in a new admin session, data delete, backup restore,
  `askdb hub serve` and every `askdb hub` command), stored only as a salted scrypt hash next to the on-state in the
  hub data folder; the initial value is a constant in code that must be changed before the hub listens on a
  non-loopback address. Settings backups and settings files can never turn the mode on. Someone with full access to
  this PC's files can still delete the hub data (stated in the docs).
- Up to four workers in parallel once the owner asked "동시에 가능한 건 모두 진행해".

## Escalations and commander decisions

| What | Decision |
|---|---|
| Crypto core (codes, signatures, pinning, pairing proof) judged subtle | written by the commander (`peer_wire`, `peer_tls`), workers built on it |
| §6.3 "hash of the secret" vs HMAC proof | the invite store keeps the secret itself (0600): a hash would be an equally usable key |
| `hello` disclosed the PC's id and keys to anyone (worker choice) | keys only to a caller naming an open invite; plain `hello` says protocol and features only |
| Phase 1 clock opened every project at start (backup version record, broke two existing tests) | the clock opens only projects that have `local/sched/jobs.json` |
| Hub late answers settled only `bye`/addresses (proposals via hub resent forever) | one completion path for direct and late answers (`Outbox.settle`) |
| Wiki-AI reference chats could carry peer text into a shareable page unmarked | such chats and marked notes are refused as wiki-AI references (server side) |

No Fable escalation was needed: no design point turned out unclear or wrong; deviations are listed above.
