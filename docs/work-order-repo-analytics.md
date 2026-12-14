# Work order: repository analytics (from `docs/design-repo-analytics.md`, 2026-12-12)

"The design" = `docs/design-repo-analytics.md`, `§n` = its sections; `v08 …` = `docs/design-v08.md`
/ `docs/work-order-v08.md`. Base: the branch that holds 0.7 + the wiki editor once that work is
merged (today `wiki-v10`); **no task starts on a checkout another team is editing** — each task
gets its own worktree. Roles: Sonnet implements one task, Opus reviews and merges. Implement
exactly the design; where neither document decides, stop and ask the reviewer.

Rules for every task (those of `work-order-v08.md` apply; the ones that matter most here):

- Touch only the files the task owns; `.venv/bin/python -m pytest -q` stays green; nothing is
  installed or downloaded; no `innerHTML` family, no inline style, CSP untouched; UI text Korean.
- **Remote systems are read only.** `sources.READ_ONLY` grows by exactly `ls-tree` and `cat-file`
  (task R2a) and by nothing else, ever, without the owner's word; `NO_PUSH` stays; connector code
  calls nothing but `Session.get`/`head`; nothing targets `github.com` except a connector
  GET/HEAD or read-only git. Never add a rule that could block an intranet host.
- `fetch`, `reset`, `--prune` and deletion happen only inside `project.repos/<dir>` and
  `project.repodata/<dir>`, behind the folder-name check. A registered folder is only read.
- A source **without** `analytics:` must behave byte for byte as today; a project without one
  must send the 0.7 prompt (`test_scope.py`, `test_backends.py`).
- No secret, URL with credentials or raw git error text in a log, `status.json`, API response or
  exception; no company name, host or address in code, tests, fixtures, docs or reports
  (`example.internal`).
- Every git behaviour marked **[unverified]** in the design is proved by its named test **before**
  code depends on it. If git behaves differently, stop and report; do not improvise a command.
- A new stdlib import that was not in the v0.5.0 executable is named in the task report
  (expected: none).

## 0. Facts (verified by the designer in the code; do not re-test)

`sources.git` gates on the sub-command only and runs with `SAFE_GIT` and the environment listed
in design §0 · the clone is shallow (2 000) and therefore single-branch · `sources.commits`
sums numstat per commit; there is no per-file table · `model.patch_locked` = copy, change, swap,
and `append` is the model for changing a copy (profile `only=`, `describe`, `index_chunks(con,
after)`) · `autosync.tick` is the 60 s scheduler pass; `yield_to_person` cancels a sync whose
state has `auto=True` · `db.run_query` opens the warehouse read-only with
`enable_external_access=false` (do not touch it) · `backup.TOP_DIRS` is a whitelist, so a new top
folder is not backed up · `cite.bind` numbers the final SQL as evidence · `ask.js suggestions()`
builds the starters · `askdb/connectors/` does not exist; `vault.py` exists with
`put(ref, kind, origin, value)`.

## 1. Order, and how `work-order-v08.md` is reordered

```
R1a git plumbing ─► R1b store+job ─► R1c build integration                         ─► QA-R1
R2a trees+blobs ∥ R2b publish (after R1c)                                           ─► QA-R2
R3a watch ∥ R3b api ─► R3c ui                                                       ─► QA-R3
[0.8: K0 seams → K1 vault ∥ K2 session+httpfake]  ─► R4a github (= 0.8 B1, amended) ∥ R4b unified views+poll  ─► QA-R4
[0.8: K4 jira] ─► R5a jira additions ∥ R5b links                                    ─► QA-R5
R6a notes+starters+basis ∥ R6b README/release notes ─► QA-R6 (scripted browser pass + company PC)
```

- **R1–R3 need nothing from 0.8** and go first: they are the owner's main request (complete
  history, all branches, keeping up).
- From 0.8, only **K0, K1, K2** are pulled forward as prerequisites of R4, and **B1 moves from
  phase B to directly after K2**, ahead of K3–K8 (Confluence, signed-in sites, connector UI
  polish stay where they are; R4 needs the generic connector dialog of K7/K8 only for the token
  form — if K7/K8 are not done, R4 ships with CLI registration `askdb add --connector github_api`
  and the UI row hidden). **K4 (Jira)** is the prerequisite of R5. Mail, skills, the tool server
  and tools (0.8 phases B2–B4, C, D, E, F) are untouched and come after.
- Amendments to 0.8 made by this design (the 0.8 documents are not edited; the implementer of the
  0.8 task reads both): `v08 §2.3` fetch order, `since_days` default, added PR columns and
  `reviews_fetched` (design §5.2) · `Session.get(..., etag=None)` and `Session.head` (§5.1, §5.2)
  · `connectors.run` may be started by the watch pass (§5.5, amends `v08 §1.5` and D1's "only
  during sync") · `test_secrets_nowhere.py` also searches `repodata/` · K1 reconciles the vault
  signature with the existing `vault.py`.

## 2. Tasks

Who can do it: **S** = Sonnet from the spec · **S+O** = Sonnet implements, Opus reviews the named
risk before merge · **O** = Opus writes or pairs (concurrency, deletion or security core).

### R1 — all branches, full history, per-commit files (ships: tables filled by a full sync)

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R1a** git plumbing | S+O (argument shaping, stdin rule) | `askdb/repo_git.py`, `askdb/sources.py` (`git(input=)`, `git_stream`, `GIT_LFS_SKIP_SMUDGE`, `--no-recurse-submodules`/`--no-tags` on fetch), `tests/gitfix.py`, `tests/test_repo_git.py` | §2.1, §2.2 runner, §2.4 rules, §3.2 steps 1–5 as pure functions: `remote_heads`, `fetch_all`, `classify`, `new_hashes`, `read_commits` (stream parser), `LANGUAGES` | 16 tests of §8.1; `READ_ONLY` unchanged in this task; existing `test_diffs.py`, `test_askdb.py` green |
| **R1b** store + job | **O** reviews design of transactions; S implements | `askdb/repo_store.py`, `askdb/repo_sync.py`, `askdb/sql/repo_store.sql`, `askdb/config.py` (`Project.repodata`, `analytics` validation), `askdb/cli.py` (`askdb repo`), `tests/test_repo_store.py` (R1 part: 9 tests) | §3.1, §3.2 steps 1–7, 9, 10; `status.json`; salt; e-mail modes; caps | resume and idempotence tests; force push / deleted branch; kill at random points (acceptance 4) |
| **R1c** build integration | S+O (never-regress path) | `askdb/repo_publish.py` (`load`, compat view, fixed `agents.tables/columns/joins` rows), `askdb/model.py` (one call before `enable_external_access=false`), `askdb/ingest.py` (`resolve` hand-off, skip the old `commits` table when a snapshot exists), `tests/test_repo_publish.py` (build part: 5 tests) | §3.3 "Full build", inline job with the 10-minute budget, `tree.lock` | acceptance 1, 6; `--keep-if-source-fails` test; queries 1, 2, 3, 5 of §1.5 |

**QA-R1** (company PC, a small real repository): switch on 전체 via `project.yaml`, `askdb sync`;
counts equal `git rev-list --count --all` run by hand outside askdb; the remote is untouched.

### R2 — branch trees by blob hash, incremental publish

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R2a** trees + blobs | S | `repo_git.py` (`tree`, `blobs`), `sources.py` (`READ_ONLY += ls-tree, cat-file`, comment updated), `repo_store.py` (`git_files`, `git_blobs`), README sentence listing the commands, tests in `test_repo_git.py`/`test_repo_store.py` (+3) | §1.2 `git_files`/`git_blobs`, §3.2 step 8 | difference encoding = full listing; blobs shared; query 4; the exact-set assertion in `tests/test_diffs.py` (line pinning `READ_ONLY`) is updated to the nine commands in this task and nowhere else; `test_show.py`'s own set (what a show may run) does not change; a new test checks the README command list equals `READ_ONLY` |
| **R2b** publish | **O** (deletion from `docs.*`, swap, yielding) | `repo_publish.py` (`publish`, `refresh_paths`, `refresh_source`), `model.py` (`sync(publish=True)`), `cli.py` (`--publish`), `sql/agents_schema.sql` (`agents.repo_state`), `tests/test_repo_publish.py` (+7) | §3.3 "Publish" steps 1, 2, 4 (step 3 arrives in R4b) | publish = full build for git tables and documents; cancelled publish leaves the warehouse byte-identical; `needs_full` path; acceptance 2 without the scheduler |

**QA-R2**: the largest repository the owner allows: record fetch/extract/publish times, disk,
memory against design §8.4; decide whether the fallback of §9 risk (2) is needed.

### R3 — watching and the status UI

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R3a** watch | S+O (matrix of §3.3, no await between check and start) | `askdb/repo_watch.py`, `askdb/autosync.py` (call in `tick`; `_finished` skips `kind="publish"`; publish quiet time 20 s), `askdb/web.py` (`hub.repo` slot, job subprocess, shutdown kills it), `tests/test_repo_watch.py` | §4, §3.3 table | 8 tests; `test_autosync.py` unchanged and green; acceptance 2, 3 |
| **R3b** API | S | `askdb/web_repo.py`, `web.py` route registration, `tests/test_web_repo.py` | §6.2 | 8 tests |
| **R3c** UI | S | `static/repo.js`, `repo.css`, `sources.js` (mount point), `app.js` (status bar item, toast), `index.html`, `tests/test_static.py` | §6.1, §6.3, §6.5, §4 strings | static invariants; scripted pass QA-R3 |

**QA-R3** (scripted browser, light and dark, desktop and app mode, against a `file://` fixture
remote): the cost dialog; 받는 중 with a question answered meanwhile; 중지 → 이어서 받기; push a
commit to the fixture → within one interval "새 커밋 1개 반영" and the new count in an answer;
force push → `↻ 다시 씀`; auth failure simulated → 인증 필요, no further poll. Company PC: one
night with a 10-minute interval; no request storm (count `ls-remote` in the job log).

### R4 — GitHub issues and PRs (after 0.8 K0, K1, K2)

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R4a** connector | S+O (GET-only proof) | `connectors/github_api.py`, `connectors/http.py` (`etag`, `head`), `tests/fakes/fake_github.py`, `tests/test_conn_github.py` | `v08 §2.3` as amended by §5.1, §5.2 | 0.8 B1 acceptance + 6 tests; `test_only_get_head`; `test_github_com_never_written` |
| **R4b** unified views + poll | S | `repo_publish.py` (views `issues`, `pulls`, `pull_reviews`, `issue_comments`, `issue_labels`, `issue_changes`; `refresh_source`; publish step 3), `repo_watch.py` (tracker poll), `repo.js` (row "이슈·PR"), tests | §1.2 unified views, §5.5 | queries 6, 7; a new issue in the fake appears after poll → publish; only GET/HEAD recorded |

**QA-R4** (company GitHub, one repository, read-only token): counts equal the web UI; second run
incremental; ETag behaviour and rate-limit headers noted; the server's audit log, if the admin
can look, shows only reads.

### R5 — Jira and links (after 0.8 K4)

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R5a** Jira additions | S | `connectors/jira.py` (poll request), `repo_publish.py` (Jira arm of the views, `state_category` map), `tests/test_conn_jira.py` (+3) | §5.3, §1.2 | mapping test; watermark test |
| **R5b** links | S | `askdb/repo_links.py`, `repo_sync.py` (call at extract), `repo_publish.py` (`target` resolution, pairing), `tests/test_repo_links.py` | §5.4 | 9 tests; query 8 |

**QA-R5** (company Jira, one small project): counts; a status change appears after the next
poll; ten real commit messages checked by hand for link precision (report counts only).

### R6 — analyst notes, starters, citations, documents, QA

| Task | Who | Owns | Do | Accept |
|---|---|---|---|---|
| **R6a** | S+O (prompt identity) | `repo_publish.py` (`NOTES`, `overview`, `basis`, `agents.source_categories`), `sql/agents_schema.sql`, `agent.py` (hook registration only), `cite.py` (basis line), `static/ask.js` (starters, basis chip, hash links), `tests/test_scope.py` additions, `tests/make_showcase.py` (a small fixture repository) | §1.3, §6.4, §6.6 | no analytics → prompt byte-identical; with it → the note; `test_injection_is_data`; starters shown only when `meta.repo` |
| **R6b** | S | `README.md`, `exe/README.txt`, release notes | what is fetched and that askdb only reads (command list), disk and time, the limit, watching only while open, e-mail default, what is not built (§9), the UNVERIFIED list of §8.3 as "확인 필요" until its QA passed | reviewer reads against §8.3: nothing unverified is stated as working |

**QA-R6**: evaluation set of 12 repository questions (the eight of §1.5 in Korean + four
free-form) on the company model in tool mode and text mode: the answer's number must equal the
SQL result, and the answer must name the data basis line. Record pass counts only.

## 3. Cut order if over budget (first cut first; each leaves the rest shippable)

1. `git_tags` (never started unless asked) · 2. `git_blobs.lines` via `cat-file` (then
`READ_ONLY` grows by `ls-tree` only and query 4 counts files and bytes, not lines) · 3. the
`%(ahead-behind)` fast path (keep the per-branch fallback) · 4. tracker polling (trackers then
refresh with the scheduled sync only) · 5. PR details and reviews backfill beyond the newest 500
· 6. `git_branch_events` · 7. R5 entirely (links to GitHub issues stay, built in R4b from
`#N`) · 8. document refresh at publish (`needs_full` for any changed file; git tables still
current). **Never cut**: the read-only tests, resume/idempotence, the no-analytics identity,
`test_user_repo_untouched`.

## 4. What the reviewer (Opus) must look at, by risk

- **R1a**: every argument list; that no remote-controlled string reaches a command line except
  the validated forms; the stream parser against hostile paths and messages.
- **R1b**: watermarks move only in the final transaction; deletion runs only after a complete
  reachable-set listing; nothing outside `repos/<dir>` and `repodata/<dir>` is ever removed.
- **R1c / R2b**: the build never needs the network for git tables; a failure at any line leaves
  the old warehouse; `db.py` is untouched; deletes from `docs.*` name the source in every
  statement.
- **R3a**: no path by which a question waits on a job; no path by which two writers hold the
  warehouse; the scheduler cannot start two jobs or two polls; shutdown leaves no git process.
- **R4a**: the AST test, the fake's method log, and by hand: `grep -n "request(" askdb/connectors/`.

## 5. Reports

Each task report: what was built, test names and counts, anything of §8.3 that the task could or
could not confirm (say which), measured numbers for §8.4 if any, and every deviation from the
design with the reason. Reports from the company PC carry counts and pass/fail only.
