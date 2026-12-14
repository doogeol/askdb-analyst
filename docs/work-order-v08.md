# Work order: askdb 0.8 (from `docs/design-v08.md`, 2026-12-12)

"The design" = `docs/design-v08.md`, `§n` = its sections. Base: branch `v07` **after** 0.7.0 and
addendum B are released and tagged; no 0.8 task starts on a checkout another team is editing.
Roles: Sonnet implements one task, Opus reviews and merges. Implement exactly the design; where
neither document decides, stop and ask the reviewer.

Rules for every task: touch **only the files the task owns**; leave `.venv/bin/python -m pytest
-q` green; install or download nothing (no Python package, JS library, font, CDN); no `innerHTML`
family, no inline style, CSP untouched; UI text Korean; no logo or model brand; **remote systems
are read only**: connector code may call nothing but `Session.get`, `sources.READ_ONLY` and
`NO_PUSH` do not change, nothing ever targets `github.com` except a connector GET or read-only
git; never add a network rule that could block an intranet host; a secret appears in no file but
the vault, no log line, no exception text, no API response; no company name, host or address in
code, tests, fixtures, docs or reports (use `example.internal`); a plain question with no
connector, skill or tool must reach the model exactly as in 0.7 (`test_scope.py`,
`test_backends.py` pin prompt and layer).

## 0. Facts and checks

- Verified by the designer (do not re-test): sync runs in a subprocess (`web.sync_command`);
  `sources.resolve` is the one place a source becomes a folder; `ingest.cached` decides the
  "이전 사본 사용" path; `extra_hooks` adds notes that both tool mode and text mode receive
  through `agent.prepare`; `website.addresses` is the only judge of addresses and refuses
  loopback (tests patch `website.classify` in-process); `settings.json` is written 0600 with
  `osdep.make_private`; `backup.TOP_DIRS` lists what a backup holds and `_checked` refuses
  unknown top folders; the OpenCode layer denies `*` and allows `askdb_run_sql`, `askdb_report`;
  `askdb mcp` without a trace has one tool; `exe/make_zip.py` packs sub-folders of `askdb/`.
- **Repacked executable** (Windows/Linux reuse the v0.5.0 PyInstaller executable):

  | New import | Where | Status |
  |---|---|---|
  | `base64` | `vault.py` | **Check** (QA-K1). Pulled in by `urllib.request`, which `urllib.robotparser` imports. |
  | `email.parser`, `email.header`, `email.utils` | `connectors/mailfiles.py` | **Check** (QA-K1). Pulled in by `http.client`. `email.policy` is forbidden (may be missing). |
  | client half of `mcp` | `tools.py` (F1 only) | **Check** (QA-T3) before F starts. |
  | none else | | `sqlite3 json csv hashlib html.parser http.client ssl zlib fnmatch subprocess threading` were imported at v0.5.0. Forbidden: `mailbox imaplib urllib.request xml getpass ctypes`. |

  Reviewer: `pyi-archive_viewer -l` on the v0.5.0 archive for `base64`, `email.parser`,
  `email.header`, `email.utils`. If one is absent, add that stdlib file to the repack and say so
  in the release notes. **A task that needs any other new stdlib module names it in its report.**
- Remote API paths in §2 are unverified. Implement them as written, keep them in one constant
  block per connector, and build the fake to the same shape. Corrections come from QA-K2…K4.

## 1. Phases and tasks

∥ = may run at the same time (disjoint files). `→` = after. Each phase ends with its QA and a
company-PC pass before the next starts. Phase C may run beside A and B (after K0).

```
K0 seams ─► ∥ K1 vault   K2 session+httpfake   K3 markup
          ─► ∥ K4 jira   K5 confluence   K6 site-auth   K7 api   K8 ui            ─► QA-A
          ─► ∥ B1 github   B2 mail-eml/mbox   B3 mail-msg   B4 private+scoped      ─► QA-B
K0 ─► ∥ C1 skills-server   C2 skills-ui                                            ─► QA-C
D1 tool-server tools + README                                                      ─► QA-D
E0 seams ─► ∥ E1 registry   E2 runner+audit ─► ∥ E3 gateway   E4 api   E5 ui       ─► QA-E
F1 external servers (only after QA-E and QA-T3)                                    ─► QA-F
R1 README, exe/README.txt, release notes (last of each phase)
```

### Phase A — framework, Jira, Confluence, signed-in sites

| Task | Owns | Do | Accept |
|---|---|---|---|
| **K0** seams (one person, first) | `askdb/connectors/__init__.py`, `config.py`, `sources.py`, `ingest.py`, `backup.py`, `web.py`, `cli.py`, stubs `web_conn.py` `web_skills.py` `skills.py`, `tests/test_connectors.py` | §1.1, §1.2, §1.5: `KINDS`, `Field`, `Emit`, `Store` (SQLite), export + swap, `run()`; `Project.connectors/.skills`; `connectors/.gitignore`; `type: connector` in `sources.add/remove/resolve/local_root` and `ingest.cached`; `TOP_DIRS += skills`; register the route modules and the skills hook slot; a test-only connector `tests/fakes/conn_demo.py` | `test_connectors.py` (design §8 row) green with the demo connector; a project without connectors syncs byte-identically (existing tests); `cached` gives the old-copy path |
| **K1** vault | `askdb/vault.py`, `tests/test_vault.py` | §1.4 | design §8 row |
| **K2** session | `askdb/connectors/http.py`, `tests/fakes/httpfake.py`, `tests/test_conn_http.py` | §1.3 on `website.addresses/Pinned/tls_context`; no method parameter anywhere | design §8 row; `grep -n "request(" askdb/connectors/` shows one call, with the literal `"GET"` |
| **K3** markup | `askdb/connectors/markup.py`, `tests/test_markup.py` | §2.5, storage-format rules of §2.2 | design §8 row; every case under 1 s |
| **K4** Jira | `connectors/jira.py`, `tests/fakes/fake_jira.py`, `tests/test_conn_jira.py` | §2.1 | Server and Cloud fakes: tables, docs, incremental, full listing + deletion, restricted skipped and counted, endpoint fallback; fake recorded only GET |
| **K5** Confluence | `connectors/confluence.py`, `tests/fakes/fake_confluence.py`, `tests/test_conn_confluence.py` | §2.2 | as K4; trail and `page_links` right for a three-level tree; restricted and personal-space pages absent |
| **K6** signed-in sites | `website.py`, `tests/fakes/fake_site_auth.py`, `tests/test_site_auth.py` | §1.8 (`auth` on a site entry; `sources._site` change is in K7's API call path: K6 owns only `website.py`) | design §8 row; `test_website.py` unchanged and green |
| **K7** API | `web_conn.py`, `tests/test_web_conn.py`, `tests/test_secrets_nowhere.py` | §1.6; site `auth` at add; delete removes cache and vault item | every route; secret never echoed; `ack` required; `test_secrets_nowhere.py` (design §8) with a marker token through a full fake sync, backup and doctor |
| **K8** UI | `static/connectors.js`, `connectors.css`, `sources.js`, `index.html` | §1.7, §1.9 dialog; form renderer from `FIELDS` | `test_static.py` invariants extended to the new files (no `innerHTML`, no inline style); QA-U-A |

### Phase B — GitHub issues/PRs, personal mail files

| Task | Owns | Do | Accept |
|---|---|---|---|
| **B1** GitHub | `connectors/github_api.py`, `tests/fakes/fake_github.py`, `tests/test_conn_github.py` | §2.3 | tables/docs; `Link` paging; rate-limit stop; write-scope warning; only GET recorded |
| **B2** mail files | `connectors/mailfiles.py`, `tests/test_mailfiles.py` | §2.4 (a): `.eml`, `.mbox`, header whitelist, body, threads, attachments, `.ics` | design §8 row; fixtures built in the test; socket patched to raise during the whole run |
| **B3** `.msg` | `connectors/msgfile.py`, `tests/test_msgfile.py` | §2.4 `.msg` through `olefile` when present; reader interface `streams(path) -> dict` stubbed in tests; no BCC/transport stream opened | with the stub: fields, body, attachments; without `olefile`: one skipped row with the install wording |
| **B4** private + scoped | `agent.py` (`find_snippets`), `wiki_build.py` (`options`), `backup.py`, `web_backup.py`, `mcp_server.py`/`cli.py` (`--allow-private`), `settings.js`, `tests/test_private.py` | §2.4 personal-mailbox rules: `ask: scoped`, `wiki: false`, `share: false` filtering with the counts, `local/privacy.json`, `개인` chip data in `/api/status` | design §8 row; with no flagged source every prompt, wiki option list and backup is identical to 0.7 |

### Phase C — skills

| Task | Owns | Do | Accept |
|---|---|---|---|
| **C1** server | `skills.py`, `web_skills.py`, `tests/test_skills.py` | §3: files, validation, selection, hook, budgets, import | design §8 row; text-mode prompt carries the note (fake OpenCode in text mode) |
| **C2** UI | `static/skills.js`, `skills.css`, `ask.js` (chip), `settings.js`, `index.html` | §3 UI, `시험` box, answer chip | QA-U-C |

### Phase D — askdb as a tool server

| Task | Owns | Do | Accept |
|---|---|---|---|
| **D1** | `mcp_server.py`, `tests/test_mcp_tools.py`, README section | §4 | design §8 row; traced server still exactly `run_sql` + `report` |

### Phase E — tool registry, gateway, built-in adapter (ships off)

| Task | Owns | Do | Accept |
|---|---|---|---|
| **E0** seams | `cli_opencode.py` (`layer(…, tools: bool)`, `TOOL`), `backends.py` (pass the flag, proof key), `mcp_server.py` (`use_tool` slot, `propose` trace line), `web.py` (answer hook slot, route registration), `tests/test_backends.py` additions | §5.2 layer change only | tools off → layer text and prompt byte-identical to 0.7; on → exactly one extra allow rule; other servers still disabled |
| **E1** registry | `tools.py`, `tests/test_tools.py` | §5.1, §5.3: load, validate, drafts, preview, `github.com` and host rules | design §8 row |
| **E2** runner + audit | `tool_run.py`, `tests/test_tool_run.py`, `tests/fakes/fake_tool.py` (prints its argv, sleeps, spawns a grandchild, prints a marker secret), `tests/fakes/fake_jobs.py` (HTTP job + status) | §5.4, polling of §5.3 | design §8 row on macOS and Linux; Windows cases in QA-T1 |
| **E3** gateway | `mcp_server.py` (`use_tool`), `web_tools.py` (cards from trace and from `run` blocks), `agent.py` (note), `tests/test_gateway.py` | §5.2 | design §8 row |
| **E4** API | `web_tools.py` routes, `tests/test_web_tools.py` | preview, drafts, run, runs poll, audit view; no route writes `allowed`/`enabled`/`remote_hosts` | route tests; 404 for all when off |
| **E5** UI | `static/tools.js`, `tools.css`, `ask.js` (card, chip), `settings.js`, `index.html` | card, guided form, 기록, `도구 ▾` | off → no tool element in the DOM; QA-U-E |

E3 and E4 both touch `web_tools.py`: E3 owns card creation (top half), E4 the routes; merge E3
first.

### Phase F — external tool servers (only after QA-E and QA-T3)

| Task | Owns | Do | Accept |
|---|---|---|---|
| **F1** | `tools.py` (provider 2), `tool_run.py` (call path), `tests/fakes/fake_tool_server.py`, `tests/test_tool_servers.py` | §5.7 | design §8 row; no external server ever appears in the OpenCode layer |

### R1 — documents (after each phase's QA)

README sections per design §7; `exe/README.txt`; release notes must say: what each connector
reads and that askdb only reads; the permission warning; where secrets are and that Windows
relies on the profile folder; that backups never hold secrets or connector caches and leave
personal mail out by default; `.pst`, mailbox REST, shared mailboxes, SSO sign-in and proxies
are not supported; a backup with `skills/` restores only in ≥ 0.8; tools ship off, how to turn
them on and off, and the policy sentence of §5.3.

## 2. Testing without the real systems

- `tests/fakes/httpfake.py` (K2) is the base of every fake: scripted routes, a request log
  (method, path, headers), helpers `assert_only_get()`, `saw_header(name)`. A second instance on
  another port plays "another host" in redirect tests.
- `fake_jira.py`, `fake_confluence.py`, `fake_github.py`: in-memory data sets (3 projects /
  spaces / repositories, ~40 items, one restricted, one deleted between runs, one oversized
  reply, both variants), paging and `429` switches. Names are invented (`DEMO`, `OPS`).
- Mail: messages are built in the test; no `.eml`/`.msg` file is committed.
- Tools: `fake_tool.py` and `fake_jobs.py`; the gateway is driven through the existing
  `tests/fakes/fake_opencode.py`, extended (E0) to emit a `use_tool` call and, in text mode, a
  `run` block.
- No test opens a socket to anything but `127.0.0.1`; the suite stays offline.

## 3. QA-U: scripted browser pass (showcase project + fakes, light and dark, desktop and app mode)

- **QA-U-A**: add Jira against the fake: check → scopes → warning checkbox blocks `추가` until
  ticked → sync → card counts → ask "상태별 이슈 수" (SQL over `model.<source>__issues`) and a
  text question that cites an issue doc → `원문 열기`. Expire the token in the fake → card 인증
  필요, next sync sends no request. `범위 수정` → next run full. Delete → cache and vault item gone.
- **QA-U-B**: mail folder: the 개인 프로젝트 choice; plain question has no mail snippet; scoped
  question has; backup dialog shows what is left out; wiki build does not offer the source.
- **QA-U-C**: skill created, `시험` shows the match, answer chip appears, 끔 removes it.
- **QA-U-E**: tools off → nothing visible. Hand-enable a draft → card from a model proposal →
  `미리 실행` → `실행` with live log → `중지` → 기록. A `dangerous` tool needs the typed name.

## 4. QA-P: company PC (owner runs; reports carry no host, name, token or company detail)

Use read-only accounts and the smallest scope. Reports give counts and pass/fail only.

- **QA-K1** repacked build starts; `askdb doctor` lists `base64`, `email.parser`, `sqlite3`
  importable; a mail-file sync of three test messages works (proves `email`).
- **QA-K2** Jira (the company's version): check shows the variant; one small project syncs;
  counts match the Jira screen; second sync is incremental (seconds); a comment added in Jira
  appears after the next sync. Ask the Jira owner, if possible, to confirm from the access log
  that only GET requests arrived.
- **QA-K3** Confluence: one small space; a page tree, a table, a code block and a link read
  correctly; a restricted page is absent and counted.
- **QA-K4** company GitHub: one repository's issues and PRs; token advice shown for a classic
  token; the remote is untouched.
- **QA-K5** secret hygiene: search the project folder, the newest backup zip, `chats/` and the
  doctor output for the first 8 characters of each token: no hit.
- **QA-K6** signed-in intranet site with a pasted cookie or header: pages read; a logout link is
  not followed; after the cookie expires the card says 인증 필요.
- **QA-K7** automatic sync over a night with one connector: history rows ok; no request storm.
- **QA-M1** 10 real `.msg` and `.eml` files in a throw-away 개인 프로젝트: bodies readable,
  no BCC, attachments as text; the chip when `olefile` is missing. Delete the project after.
  The result decides whether a stdlib reader for `.msg` is ordered.
- **QA-S1** one skill with the model verified for 0.6, in tool mode and in text mode: the
  answer follows it; a plain question without skills behaves as in 0.7 (timing and answer).
- **QA-D1** attach `askdb mcp` to the approved client, if any: `search` and `run_sql` answer.
- **QA-T1** (phase E, **only with the security owner's agreement**): the registry stays absent
  until then. One `read` HTTP tool and one `write` command tool of the in-house build tool,
  entered on the PC from its help text (nothing copied out): `이 도구 시험`, a model proposal →
  card → click, `중지` kills the tree on Windows (also with a `.cmd` wrapper), audit chain
  intact, and `enabled: false` removes every trace from the UI.
- **QA-T2** the company model calls `use_tool` for a `read` tool in 5 of 5 tries with a skill
  that names it; record the added time per question.
- **QA-T3** whether the client half of `mcp` is in the repacked build, and whether the company
  approves a tool server at all. Phase F starts only on two yeses.
