# Work continues during a sync

Owner's report: "During data sync, adding sources, dashboards etc. do not work." A sync can take many
minutes; today it freezes most of the product. This document fixes the rules, the API and the words. Nothing
here is optional.

## 1. What is wrong today (checked in the code)

- `web.py` `idle_for_edit` (1526) answers 409 '동기화 중에는 바꿀 수 없습니다.' to every write while
  `hub.busy == "sync"`; `must_be_free` (1530) also while an answer runs. Callers: `review_join`/`review_metric`
  (web.py 1821/1832), seven places in `web_material.py`, `gated()` in `web_dash.py`/`web_dashapp.py`/
  `web_wiki_tree.py`, `web_wiki.py` 289/307, `web_corrections.py` 52, `web_data.py` 476, `web_diff.py` 212,
  `web_repo.py` 239/343, `web_outlook.py` 60, `web_relpics.py` 209.
- Dashboards: `bring_up_to_date` (`web_dash.py` 285, old board `web_board.py` 38) returns False while
  `hub.sync["running"]`, so no card is computed for the whole sync and `board.js` polls every 3 s over
  spinners. `opened()` runs `dash_fs.migrate` through `gated()`, so even a GET can be a 409.
- None of this is needed for the data: the sync builds `warehouse.duckdb.building` and the old file stays
  whole until `model.swap()` passes `SWAP_GATE` (`swap_wait` -> "go" from `web.open_gate` -> `swapped`).
- What is really at risk: the sync process re-reads `project.yaml` and `overrides.yml` several times
  (`Project.load`, `load_overrides`), `Project.save` is a plain `write_text` (a reader can meet half a
  file), a removed bundle deletes files the sync is reading (`sources.remove` -> `uploads.drop_bundle`,
  `mailbox.forget`), and `wiki.index`/`model.patch` cannot run beside a sync (`model.Busy`).

## 2. The model in three rules

1. **Reads never stop.** Everything that reads data reads the previous warehouse until the swap.
2. **A sync works from a snapshot of the settings** taken when it starts. Edits made later are safe, are kept,
   and are applied by the next sync.
3. **Only what would pull files from under the running sync waits** (a short persisted list, run when the sync
   ends), and a handful of things are refused with one sentence that says why and what to do.

## 3. Reads: one reader registry

`web.py` gains `hub.readers: int` and `reading(hub)`:

```python
@contextlib.asynccontextmanager
async def reading(hub, wait=60.0):
    end = time.monotonic() + wait
    while hub.sync.get("swapping"):            # held, not failed
        if time.monotonic() > end:
            raise ApiError(503, SWAP_BUSY, "swapping", retry_after=5)
        await asyncio.sleep(0.1)
    hub.readers += 1                           # no await since the check: the gate sees it
    try: yield
    finally: hub.readers -= 1
```

- `open_gate.reading()` adds `or hub.readers > 0`. New readers are held as soon as `swapping` is set, so the
  ones already in drain and the swap is never starved. `ask.reading` and `hub.research["reading"]` stay.
- Wrapped in `reading(hub)`: `POST /sql`, dashboard `refresh`/card compute/snapshot (`web_dash.py`,
  `web_dashapp.py` app-card queries), old board refresh, exports that query the warehouse, catalog and
  related-picture queries. Wiki pages are files: no wrapper.
- `bring_up_to_date` no longer returns False for a sync (still False for a backup restore). It computes
  inside `reading(hub)`; `dashboard.refresh_cards` takes `pause=lambda: hub.sync.get("swapping")`, checked
  between cards: when set it stops and the route answers `done: false`, the page asks again after the swap.
- `dashboard.warehouse_key` changes with the swap, so every card recomputes once on the new data. No change.
- Timed-out hold: **503**, `{"error": SWAP_BUSY, "code": "swapping"}`, header `Retry-After: 5`.
  `SWAP_BUSY` = '새 데이터로 바꾸는 중입니다. 잠시 뒤 다시 시도하세요.' The client retries once by itself.

## 4. Settings snapshot

- `config.Project.save` and every writer of `overrides.yml` (`review.py`) write `name.tmp-<hex>` in the same
  folder and `osdep.replace` it. `Project.digest()` = sha256 of the bytes of `project.yaml` + `overrides.yml`.
- `Project.pin()` (called once, first thing in `model.sync`): reads both files, keeps the parsed data and
  `pinned_at = time.time_ns()`. After it `load()` and `load_overrides()` return `copy.deepcopy` of the pinned
  data; `save()` on a pinned project raises (the sync process never saves settings; a test proves it).
- The process then emits `{"stage":"pinned","sha":<digest>,"sources":[names]}`; `run_sync` stores
  `hub.sync["config_sha"]` and `hub.sync["pinned"]`. Until that event arrives every source counts as pinned.
- After `swap()` in `_build`: `os.utime(project.warehouse, ns=(pinned_at, pinned_at))` (`_keep` already uses
  `began`; it uses `pinned_at` too). So `warehouse_state` keeps saying `stale` for anything edited mid-sync.
- On success the process writes `local/sync-pin.json` `{"sha","sources","at"}` (atomic). The server uses it
  for '동기화 대기' and for the follow-up decision; it does not trust mtimes for either.

## 5. Every action during a sync

`idle_for_edit` is deleted. Its callers use one of three helpers in `web.py`:
`edit_ok(hub)` (nothing; kept as a named no-op for the audit), `queue_or_run(hub, item, run)`, `refuse_sync(hub, why)`.
Edit gates no longer call `autosync.yield_to_person`: an edit does not stop an automatic sync any more.
Questions, a manual sync, an evaluation and a wiki build still do.

**Allowed, applied by the next sync** (response gains `"applies":"next_sync"` when a sync is running):

| Action | Routes |
|---|---|
| Add a source, chat attachment bundle | `POST /sources`, outlook-live add, `attachments_bundle` |
| Source settings | `PATCH /sources/{name}`, `PUT …/mail-scope`, render, `POST …/outlook-live`, `PUT /sources/paths`, `PUT …/category`, analytics settings without a cache reset |
| Review | joins, metrics (`web.py` 1821/1832), corrections `POST` |
| Dashboards | everything through `gated()` in `web_dash.py`/`web_dashapp.py`, `dash_fs.migrate`, related-picture pin |
| Wiki | page save/act, tree new/rename/move/delete/restore/purge, peer inbox, organize |
| Bundle file upload | `POST /sources/{name}/files` (already temp + replace) |

Wiki and corrections writes skip `wiki.index` while a sync runs and enqueue one `wiki_index` item instead.

**Queued, run when the sync ends** (`queue_or_run`): answer **202** `{"queued": item}`.

| Kind | Route | Label shown |
|---|---|---|
| `remove_source` | `DELETE /sources/{name}` | '‹name› 제거' |
| `delete_file` | `DELETE /sources/{name}/files` | '‹file› 삭제 (‹name›)' |
| `wiki_index` | internal, one per project | '위키 검색 색인 갱신' |

`must_be_free` in `delete_file` becomes `queue_or_run`: an answer running no longer blocks it.
A source that is **not** in `hub.sync["pinned"]` (added after the sync began) is removed at once, 200.
During an **automatic** sync nothing is queued: `make_way` stops it and the action runs at once.

**Refused** (409, `code: "sync"`, text = reason + what to do):

| Action | Route | Text |
|---|---|---|
| Second sync | `POST /sync` | '이미 동기화 중입니다. 끝나면 바뀐 자료를 이어서 동기화합니다.' |
| Fetch a remote branch | `POST /sources/{name}/git/fetch` | '동기화가 같은 저장소를 받고 있습니다. 끝난 뒤 다시 누르세요.' |
| Analytics cache reset, settings that need one | `POST` reset and `needs_reset` change in `web_repo.py` | '동기화가 이 캐시를 읽고 있습니다. 끝난 뒤 다시 누르세요.' |
| 다시 시도 of unread files | `retry_skipped` (web.py 1806) | '동기화가 끝난 뒤 다시 시도하세요.' |
| Wiki build, wiki text read, evaluation | `web_wiki.py` 226/344, `web_evals.py` 175 | '동기화가 끝나면 시작할 수 있습니다.' |
| Backup, export, restore | `web_backup.py` | '동기화가 끝나면 백업할 수 있습니다.' |
| Storage move, delete project, settings restore | `web_data.py` `refuse_busy`, project delete, `web_account.py` restore | unchanged `activity` list |

Starting a sync while something else runs stays refused, reworded: '평가가 끝나면 동기화할 수 있습니다. 지금
하려면 평가를 중지하세요.' / '위키 만들기가 끝나면 동기화할 수 있습니다. 지금 하려면 중지하세요.'

## 6. The queue and the follow-up

File `local/after-sync.json` (atomic writes, under `hub.edit`):
`{"follow_up": true, "items": [{"id","kind","label","at","source","path"?,"error"?}]}`. `id` = 12 hex.
The same `remove_source`/`delete_file` twice is one item.

When `run_sync` ends, in this order, as one task holding `hub.edit` with `hub.sync["applying"] = True`:

1. `delete_file` items, oldest first. 2. `remove_source` items. 3. `wiki_index` once.
4. Follow-up: start one normal sync through the body of `start_sync` (same guards) when **all** hold: the
   sync succeeded, `follow_up` is on, and (`Project.digest()` != `local/sync-pin.json` sha **or** step 2
   removed something **or** `warehouse_state` is stale). Its state carries `"follow_up": true`.

Rules:

- Sync failed or was cancelled: steps 1-3 still run (the person asked for them); **no** follow-up. The banner
  offers '다시 동기화'.
- A follow-up that ends starts another only if the digest changed again while it ran. One change, one sync.
- An item that fails keeps `"error"` and stays; it is never retried by itself. The others still run.
- Server restart mid-sync: the list is on disk; it runs when the project is first opened and is idle
  (`hub.busy is None`, edit lock free). No follow-up is started from a restart; `stale` shows as usual.
- `autosync._quiet` also needs `not hub.sync.get("applying")` and an empty item list.
- Add-source at the instant of the swap: safe, the process holds its pinned copy; the save is atomic.
- `DELETE /sources/{name}?stop=1` ('동기화를 멈추고 지우기'): cancel the sync, wait for it (`STOP_WAIT`), remove,
  start a new sync. Answers 200 `{"removed": entry, "restarted": true}`.
- Cancelling a queued item (`DELETE …/after-sync/{id}`) is allowed until step 1 begins; then 409 `applying`.

## 7. API contract (both implementers)

`GET {base}` (project payload) gains, always present:

```json
"sync_work": {"syncing": true, "auto": false, "swapping": false, "applying": false,
              "synced_at": "2026-12-17T09:12:03", "swapped_at": null, "follow_up": true, "needs_sync": true,
              "pending": [{"id": "a1b2c3d4e5f6", "kind": "remove_source", "label": "매출자료 제거",
                           "source": "매출자료", "at": "2026-12-17T09:20:11", "error": null}]}
```

- `synced_at`: of the warehouse being read. `swapped_at`: set when this server saw `swapped`, cleared by the
  next sync start. `needs_sync`: digest != `sync-pin.json` sha. (Named `sync_work` because answer entries
  already carry a different `sync_note`, web.py 1003.)
- Each item of `sources` gains `"pending": "sync" | "remove" | null` (`sync`: not in `sync-pin.json` sources).

| Route | Answer |
|---|---|
| `GET {base}/after-sync` | 200 `{"follow_up": bool, "items": [...]}` |
| `DELETE {base}/after-sync/{id}` | 200 `{"cancelled": id}`; 404 `not_found`; 409 `applying` |
| `POST {base}/after-sync/{id}/retry` | 200 `{"done": id}` or 200 `{"item": {...,"error": "..."}}`; 409 `sync` while a sync runs |
| `PUT {base}/after-sync/settings` `{"follow_up": bool}` | 200 `{"follow_up": bool}` |
| `DELETE {base}/sources/{name}` | idle or not pinned: 200 `{"removed": entry}`; pinned: 202 `{"queued": item}`; `?stop=1`: 200 as above |
| `DELETE {base}/sources/{name}/files` | idle: 200 `{"deleted": path}`; syncing: 202 `{"queued": item}` |
| any allowed write during a sync | its usual body + `"applies": "next_sync"` |
| held read that timed out | 503 `{"error": SWAP_BUSY, "code": "swapping"}`, `Retry-After: 5` |
| refused | 409 `{"error": text of §5, "code": "sync"}` |

## 8. Words on screen

| Where | Text |
|---|---|
| Banner on data views (board, dashboards, SQL, answers) | '동기화 중 · 이전 데이터로 보여 줍니다 (마지막 동기화 ‹time›)' |
| While `swapping` | '새 데이터로 바꾸는 중 · 잠시만 기다리세요' |
| After the swap (`swapped_at` newer than the page's data) | '새 데이터 적용됨 · 다시 불러오기' (button) |
| 자료 list, new source | chip '동기화 대기' |
| 자료 list, queued removal | chip '동기화 끝난 뒤 삭제' + '취소' |
| 제거 during a sync (dialog) | '동기화 끝난 뒤 삭제' (primary) · '동기화를 멈추고 지우기' · '취소' |
| After an allowed edit | toast '저장했습니다 · 다음 동기화에 반영됩니다' |
| 작업 panel, sync row | '동기화 중에도 질문, 대시보드, 자료 추가를 계속할 수 있습니다.' |
| Status bar | '동기화 중 · 동기화 후 적용 ‹N›건' (the count opens the list; hidden when 0) |
| Failed item | '적용하지 못했습니다: ‹reason›' + '다시 시도' · '취소' |
| Setting (자료 화면, per project, default on) | '동기화 끝나면 새 자료 자동 동기화' |
| Follow-up running | '바뀐 자료를 이어서 동기화하는 중' |

`sources.js` 1213 enables 제거 (opens the dialog above); `review.js` 87/125 drops its sync lock;
`board.js` 289 uses the banner row.

## 9. Tests

Server
- Each route of the Allowed table answers 2xx with `applies` while `hub.sync["running"]`; each Refused route
  answers 409 `sync` with its text; no source file still names `idle_for_edit`.
- `Project.save`: a reader looping on `load()` beside a writer looping on `save()` never fails to parse.
- Pinned project: `load()` returns the old data after the file changes; a mutation of the result does not
  leak; warehouse mtime after a build equals `pinned_at`; an edit made mid-sync leaves `stale` true.
- Queue: persisted, de-duplicated, order 1-2-3-4, cancel, failing item keeps `error` and others run,
  restart runs the list once idle, follow-up only on success and only when the digest differs.
- Remove: pinned source -> 202; source added after `pinned` -> 200; `?stop=1` -> cancelled, removed, new sync
  running; automatic sync -> stopped, 200.

Race
- `reading`: a reader inside delays "go"; readers arriving during `swapping` are held and proceed after
  `swapped`; hold past the bound -> 503 with `Retry-After`; the gate opens with a steady stream of readers.
- Dashboard refresh during a sync computes cards from the old file; `pause` stops between cards at
  `swap_wait`; after the swap the keys change and cards recompute.
- Add-source save exactly between `swap_wait` and `swapped` with a real sync subprocess (fake slow source).

JS
- Banner states (syncing, swapping, swapped + reload) from `sync_work`; 503 `swapping` is retried once.
- 자료: '동기화 대기' chip, removal dialog with both choices, queued chip with 취소, count in the status bar.
- Review and dashboard editing are enabled during a sync and show the '다음 동기화에 반영됩니다' toast.
