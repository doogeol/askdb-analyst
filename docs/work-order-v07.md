# Work order: askdb 0.7 (from `docs/design-v07.md`, 2026-12-11)

"The design" = `docs/design-v07.md`, `§n` = its sections; `files §n` / `wiki §n` = the older
designs it cites. Base: `main` at v0.6.0. Roles: Sonnet implements one task, Opus reviews and
merges. Implement exactly the design; where neither document decides, stop and ask the reviewer.

Rules for every task: touch **only the files the task owns**; leave `.venv/bin/python -m pytest
-q` green; install or download nothing (no Python package, no JS library, font or CDN); no
`innerHTML` family, no inline style, strict CSP untouched; UI text in Korean; no vendor or model
brand in the UI; remote Git is read-only (`sources.READ_ONLY` changes only in A5); never add a
network rule that could block an intranet site; a plain question with no scope, diff or
attachment must reach the model exactly as in 0.6 (pinned by `test_scope.py`).

## 0. Facts and the stdlib check

- Verified by the designer (do not re-test): v0.6 keeps unknown keys of chat nodes; editing
  `project.yaml` marks the warehouse stale; whitespace-only chunks are not stored; `osdep.lock`
  exists and `model.sync` uses it; `run_query` takes no parameters (values go through
  `ingest.lit`); no `node` on the build machine (no JS tests).
- **Repacked executable.** Windows/Linux builds reuse the v0.5.0 PyInstaller executable with
  new `askdb/*.py`. A stdlib module v0.5.0 did not bundle is missing at run time.

  | New import | Where | Status |
  |---|---|---|
  | `difflib` | `askdb/diffs.py` (A5) | **Check.** Probably bundled (`click`, a dependency of `uvicorn`, imports it inside functions) but unverified. Reviewer: list the v0.5.0 archive (`pyi-archive_viewer -l dist/askdb/askdb.exe` → `PYZ-00.pyz`, look for `difflib`). If absent: add `difflib.py` of the same Python version to the repack next to the `askdb` package, and say so in the release notes. |
  | none else | | `zipfile shutil hashlib secrets stat unicodedata tempfile collections urllib.parse` were imported by askdb at v0.5.0 (designer compared the tag). |

  **Any task that needs a stdlib module not imported anywhere in `askdb/` today must name it in
  its report**; the reviewer adds it to this table and checks it before the phase ships.
  Third-party: nothing new. `pypdf`/`olefile` stay optional (`extract.available()`).

## 1. Phases, tasks, owners

Tasks in one row group marked ∥ may run at the same time: their file sets are disjoint. `→`
means "after". Each phase ends with its QA and a company-PC pass before the next phase starts.

```
A0 seams ─► ∥ A1 tabs-server   A2 categories+scope   A3 bundles   A4 files-api   A5 diff-server   A6 shell
            ─► ∥ A7 tabs-ui   A8 자료-ui   A9 files-ui   A10 diff-ui        ─► QA-A
B0 seams ─► ∥ B1 source panel   B2 autosync   B3 backup                      ─► QA-B
C0 seams ─► ∥ C1 evals   C2 quick sync ─► C3 attachments   C4 wiki-core ─► C5 wiki-ui   ─► QA-C ─► R release
```

### Phase A

| Task | Owns |
|---|---|
| **A0** seams (one person, first) | `askdb/web.py`; `askdb/config.py`; creates stubs `askdb/web_chats.py web_cats.py web_material.py web_files.py web_diff.py web_auto.py web_backup.py web_evals.py web_wiki.py` (each `def routes(ctx): return []`) and `askdb/categories.py` (`assign`, `forget` doing nothing); each stub belongs to its task afterwards |
| **A1** tabs, server | `askdb/chats.py`, `askdb/web_chats.py` (the `seen` route), `tests/test_tabs.py` |
| **A2** categories + scope | `askdb/categories.py`, `askdb/web_cats.py`, `askdb/agent.py`, `askdb/backends.py`, `askdb/textmode.py`, `tests/test_categories.py`, `tests/test_scope.py` |
| **A3** bundles | `askdb/uploads.py` (new), `askdb/sources.py` (**only** `add`/`resolve`/`remove` for type `files`), `askdb/web_material.py`, `tests/test_uploads.py` |
| **A4** file API | `askdb/files.py` (new), `askdb/web_files.py`, `tests/test_files.py` (appends) |
| **A5** diff, server | `askdb/diffs.py` (new), `askdb/sources.py` (**only** `READ_ONLY`, `git()` environment, new `git_root refs changed patch remote_branches fetch_branch`), `askdb/web_diff.py`, `tests/test_diffs.py` |
| **A6** shell | `askdb/static/index.html`, `app.js`, `app.css`, `ui.js`, `code.js`, `markdown.js`, `tests/test_static.py`; creates stubs `tabs.js upload.js files.js diff.js evals.js wiki.js` and the six new `.css` files |
| **A7** tabs UI | `askdb/static/tabs.js`, `tabs.css`, `ask.js`, `explorer.js` |
| **A8** 자료 UI | `askdb/static/sources.js`, `upload.js` |
| **A9** files UI | `askdb/static/files.js`, `files.css` |
| **A10** diff UI | `askdb/static/diff.js`, `diff.css`, `tests/make_showcase.py` |

A3 and A5 both edit `sources.py` in disjoint functions: A3 merges first, A5 rebases (the reviewer
sequences the two merges; the work itself is parallel).

**A0 seams.** Refactor without behaviour change: `create_app` builds a `ctx` object
(`open_project open_store hubs api body blocking string boolean ApiError must_be_free
idle_for_edit slots limit workspace`) and extends `routes` with `module.routes(ctx)` of every
`web_*` module, imported statically at the top of `web.py`. `Guard` body rules come from a table
`BODY_RULES = [(method, regex, content_type, max_bytes | callable(headers))]` holding §12.1 (the
routes may not exist yet). `Hub` gains `diffs: OrderedDict`, `auto: dict`, `eval: dict`, `wiki:
dict`, `last_ask: float` (set in `ask`), `backup: dict`. `ask` accepts and validates the optional
keys `diff` and `attachments` and builds `agent.Extra` through one function `ask_extra(project,
hub, node, data) -> (Extra | None, entry_fields)` that A0 writes returning `(None, {})`; later
tasks fill their part in **their own module** through hooks `ctx.extra_hooks.append(fn)` (so
nobody edits `web.py` again in phase A). The `add_source` and `remove_source` handlers move
unchanged into `web_material.py` (A3 then adds type `files`, `category`, and the calls to
`categories.assign` / `forget`). `PATCH /chats/{cid}` passes `scope` through to
`store.update`. `Project` gains `uploads local wiki categories backups`
paths. *Accept:* full suite green with no test edited; `git diff --stat` shows only the owned
files; a request to an unknown `web_*` route is 404.

**A1.** §1.4 and the node defaults of §0. *Accept:* `tests/test_tabs.py` (§13); an index written
by 0.6 is read and, without a mutation, its bytes stay the same.

**A2.** §2 module, routes, and the scope path: `agent.Extra`, `search_docs(only=)`,
`scope_note`, the `extra` keyword on `run_loop`/`ask_once`/`ask_cli` (keyword-only, after the
existing parameters), text mode through `converse(context=…)`; registers its `extra_hooks` entry
(scope) and adds `scope` to the entry. *Accept:* `test_categories.py`, `test_scope.py`; the
golden-prompt test proves `extra=None` is byte-identical to 0.6 in tool and text mode; no
existing assertion in `test_backends.py` changed.

**A3.** §3: `uploads.store`, `unpack`, limits, listing, delete; type `files` in
`sources.add/resolve/remove`; routes in `web_material.py` (with `add_source` / `remove_source` as moved by A0). *Accept:* `test_uploads.py` (every vector of §13); after a normal sync
an uploaded folder's files are in `docs.files`; nothing outside the bundle is created by any
vector (the test lists the temp tree before and after).

**A4.** §4 API. *Accept:* `test_files.py` additions; a 20 000-file source lists a folder in
under 1 s on the build machine (reviewer times it).

**A5.** §5.2 and the server half of §5.4 (its `extra_hooks` entry, `hub.diffs`). Imports
`difflib` (see §0). *Accept:* `test_diffs.py`, in particular the marker-file test (external
diff, textconv, hook) and the "no git call for a bad revision" test; `READ_ONLY` equals exactly
`{clone, fetch, ls-remote, log, reset, diff, for-each-ref}`.

**A6.** §12.4 shell part: markup and sections, routes `files` `diff` `wiki` `review/evals`
(views of unfinished phases stay hidden behind `app.FEATURES = {wiki:false, evals:false,
attach:false, panel:false, auto:false, backup:false}` switched on by later tasks' reviewers in
`app.js` — each a one-line change made by the task that needs it, see B0/C0), per-tab cache
`app.state.tabs`, `UI_KEY.tabs` + broadcast + `storage` listener, hot keys of §1.3, `app.tabs`
API for A7 (`list() open(cid) close(cid) move(cid, i) stateOf(cid)` — state derivation of §1.2
lives here, pure, from nodes + running), `ui.lineBlock`, `code.langOf`, `markdown` `ctx.diff` and
`ctx.fileRef` (falling back to a code block / code span when the callback is absent). Publishes
the `app` function list to A7–A10 on day one. *Accept:* static tests with the new allow-list;
0.6 behaviour unchanged with the stubs in place (showcase conversation renders as before).

**A7.** §1.1–§1.3: strip, states, overflow, menu, drag reorder, app-mode sheet, live line,
`seen` posting, explorer dot on the same rule, composer per tab, scope chip of §2, diff chip of
§5.4 in the composer and the folded diff under a question. *Accept (QA-A1 fixture):* eight
conversations show the five states correctly with a screen reader label each; reload keeps tabs;
two windows stay in step within 1 s; closing a running tab leaves the answer running; three tabs
answer at once and a fourth shows 대기; keyboard-only use of every tab action.

**A8.** §2 view (tree, filter, cards, 분류 바꾸기, add dialog with 분류 and 파일 type), §3 ways in
(`upload.js`: picker, folder, drop, zip, paste; queue of 4; refusal list). *Accept:* every
category action by mouse and by keyboard; an existing project shows all sources under 미분류 with
no file changed until the first category is made; a 300-file folder drop uploads with progress
and reports refusals; 390 px layout.

**A9.** §4 UI. *Accept:* browse, search, page through a 3 000-line file, cited-range
highlight via the route, `비교 A/B` handed to A10 through `app.state.compare`.

**A10.** §5.1, §5.3, the button of §5.4; showcase gains a ```` ```diff ```` answer. *Accept:* the
three comparison kinds; side by side and unified; word marks; `n`/`p`; a 5 000-line diff stays
responsive (first paint < 1 s, reviewer times it); hidden files show their reason and no text.

**QA-A** (reviewer, scripted browser + company PC):
- QA-A1 tabs fixture as in A7, in both modes and themes, 1440 / 1024 / 768 / 390 px.
- QA-A2 company PC, Edge app window: hot keys of §1.3 (note which the browser takes; fix the
  README list, do not fight the browser).
- QA-A3 company PC, real model: one known question unscoped (answer as before), the same scoped
  to its category, and scoped to an unrelated category (model says so or answers from scope);
  tool mode and text mode.
- QA-A4 diff of two branches of a company repository; `git remote -v` and the server's reflog
  untouched (nothing pushed); a repository with an external diff tool configured.
- QA-A5 repacked Windows build starts, compares two files (proves `difflib`).

### Phase B

| Task | Owns |
|---|---|
| **B0** seams | `askdb/web.py` (scheduler task in `lifespan`, "automatic sync yields" call at the top of `ask`, `--keep-if-source-fails` passed by `sync_command(auto=True)`), `askdb/cli.py` (the flag), `askdb/static/app.js` (feature switches `panel auto backup`, status-bar text, banner for newer format) |
| **B1** source panel | `askdb/agent.py` (the `DOCS_RULE` sentence), `askdb/static/ask.js`, `files.js`, `files.css` |
| **B2** automatic sync | `askdb/autosync.py` (new), `askdb/web_auto.py`, `askdb/ingest.py`, `askdb/model.py`, `askdb/static/sources.js`, `tests/test_autosync.py` |
| **B3** backup and version | `askdb/backup.py` (new), `askdb/web_backup.py`, `askdb/static/settings.js`, `tests/test_backup.py` |

**B0.** Calls only functions the B tasks will provide behind stable names (`autosync.tick(ctx)`,
`autosync.yield_to_person(hub)`, `backup.on_open(project)`), written as no-op stubs by B0 inside
the modules B2/B3 then own. *Accept:* suite green; behaviour unchanged.

**B1.** §6. *Accept:* source buttons and inline references open the panel at the lines (desktop
slide-over, app sheet, Esc, focus return); the stale-sync note; a missing file message; prompt
test updated for the one sentence only.

**B2.** §7 (scheduler rules, yield, cached fallback, `--keep-if-source-fails`, settings file,
routes, card, status bar). *Accept:* `test_autosync.py`; with a 1 h schedule and a patched clock
in the browser QA, a question asked during the automatic sync is answered and the history shows
"미룸".

**B3.** §8. *Accept:* `test_backup.py`; restore of a real backup into a new name opens with
conversations, tabs' conversations, categories and bundles intact and asks for a sync.

**QA-B:** QA-B1 company PC: the verified question set of 0.6 again (the `DOCS_RULE` sentence);
if quality drops, remove the sentence and note it. QA-B2 leave askdb open overnight with a 6 h
schedule against the company GitHub and an intranet site; history shows runs, the remote shows
no write. QA-B3 unplug the network during an automatic sync: warehouse unchanged, failure
listed. QA-B4 the version move on Windows with the repacked build: 0.6 folder → backup → 0.7 in
a new folder → data present → 0.6 folder still opens the project.

### Phase C

| Task | Owns |
|---|---|
| **C0** seams | `askdb/web.py` (evaluation/wiki in the §12.2 checks, `quick` in `start_sync`, `lifespan` cancels both), `askdb/static/app.js` (switches `evals attach wiki`, 위키 nav item), `askdb/static/index.html` |
| **C1** evaluation | `askdb/evals.py`, `askdb/web_evals.py`, `askdb/cli.py` (`eval` only), `askdb/static/evals.js`, `evals.css`, `review.js`, `tests/test_evals.py` |
| **C2** quick sync | `askdb/model.py`, `askdb/ingest.py`, `askdb/sql/agents_schema.sql`, `askdb/sql/search.sql`, `tests/test_quick.py` |
| **C3** attachments (→ C2) | `askdb/web_material.py`, `askdb/static/ask.js`, `upload.js`, `sources.js` |
| **C4** wiki core (→ C2 for `model.patch`) | `askdb/wiki.py`, `askdb/wiki_build.py` (new), `askdb/backends.py` (`complete`), `askdb/web_wiki.py`, `askdb/cli.py` (`wiki` only; after C1's merge), `tests/test_wiki.py`, `tests/fakes/fake_opencode.py` |
| **C5** wiki UI (→ C4 API) | `askdb/static/wiki.js`, `wiki.css` |

C1 ∥ C2 start together; C3 and C4 start when C2 is merged (C4 steps `wiki §11` 2–4 need no
warehouse and may begin earlier); C5 starts from the API contract of `wiki §7.2`.

**C1.** §9. *Accept:* `test_evals.py`; `askdb eval examples/shop --gold-only` prints what it
prints today; in the browser: add a case from an answer, run, see the score row and the matrix,
judge a manual case, second run flags "나빠짐" when a passing case is made to fail.

**C2.** §10 quick sync and `model.patch`; `agents.uploads` in the full build; shared term/idf
statements. *Accept:* `test_quick.py`; quick and full builds of the same bundle give equal
`agents.tables`, `agents.columns`, `docs.chunks` and `docs.search` results.

**C3.** §10 composer, flow, `attachments` extra hook, chips; §3 callers switch to `quick`.
*Accept:* `files §6` criteria 1–4 with a bundle instead of `uploads`; trays are per tab.

**C4.** `wiki §11` steps 1–6 with the §11 changes. *Accept:* `test_wiki.py` (16 groups, Git
items replaced), text-mode `complete` test.

**C5.** `wiki §7.3` on the 0.6 shell with the §11 changes. *Accept:* `wiki §10` item 10; 근거
lines open the source panel.

**QA-C:** QA-C1 company PC: the user enters real cases in the UI (nothing copied into the
repo), runs twice, scores listed. QA-C2 attach a real PDF/HWP/XLSX and ask (optional packages
may be absent in the repacked build: the chip must say which). QA-C3 wiki build on 20 real
documents in tool mode and text mode; questions answered during the build.

### R release

Version 0.7.0, `README.md` (tabs and hot keys, categories and scope wording of D8, bundles and
limits, diff and its read-only git list, source panel, automatic sync rules, backup/restore and
the version-move steps of §8, evaluation, attachments, wiki and what a build sends),
`exe/README.txt`, the stdlib table of §0 with its results, and the list of what stayed
unverified.

## 2. Reporting

Each implementer ends with: files changed; tests added (names); every stdlib module newly
imported; anything in the design that could not be done as written, with the reason; anything
left unverified, stated as unverified and not as done.

## 3. R results (reviewer, 2026-12-12)

**Stdlib check (§0).** Top-level imports of `askdb/*.py` at HEAD compared by AST: new since v0.6.0 =
`difflib` only (`diffs.py`). New since v0.5.0 = `bisect` (`md.py`), `difflib`, `io` (`slides.py`),
`weakref` (`backends.py`) — the last three came with 0.6. **Unverified:** whether the v0.5.0
PyInstaller archive bundles them (`pyi-archive_viewer`, QA-A5); also how the repack supplies
`python-pptx` (0.6). Phase C added no stdlib or third-party module.

**Unverified (needs the company PC, a real model, or Windows/Linux):**
- QA-A2 hot keys in the Edge app window; QA-A3 scoped questions with the company model; QA-A4 diff
  against a company repository (remote untouched); QA-A5 repacked Windows build (`difflib`).
- QA-B1 the `DOCS_RULE` sentence against the verified 0.6 question set; QA-B2 overnight automatic
  sync (GitHub + intranet site); QA-B3 network loss during an automatic sync; QA-B4 the version move
  on Windows and opening a 0.7 project again in 0.6.
- QA-C1 real evaluation cases, two runs; evaluation runs in text mode end to end (the web run skips
  the "queried agents.*" rule in text mode; `askdb eval` on the CLI does not); the `claude_api`
  backend through a run.
- QA-C2 real PDF/HWP/XLSX attachments and the missing-package chip in the repacked build.
- QA-C3 wiki build on ~20 real documents in tool and text mode, questions during the build; an
  answer using `docs.wiki` and calling a draft an assumption (wiki §10.2); "at most one call past
  the time limit" with slow real calls.
- Windows/Linux for everything of 0.7 (only macOS ran the suite and the browser QA).
- Browser QA with the fake model covered: first-run screen and restore from it, attachments
  (pick → 준비됨 → ask → chips → source panel), wiki build/list/reader/근거 panel, evaluation run and
  matrix, dark pass over 자료/설정 backup/파일; 1440 and 390 px, light and dark. Not clicked: folder
  drop and file paste into the composer, wiki "그대로 두기", the failed-quick-sync "다시 읽기" path.

**Known gaps accepted for 0.7:** the bundle of attachments shows its internal name `attachments` in
the file view, the source panel and the empty-state suggestions (the 자료 card says 첨부); a data
attachment chip opens the source panel, which has no text for tables; a wiki build whose parts all
fail says "읽지 못한 부분 n" without the reason; pre-search snippets from AI draft wiki pages carry no
status label (only the `agents.root` row says drafts are unreviewed); saving an edit of a
hand-written wiki page that held a secret writes `[REDACTED]` (the page text is served redacted);
`wiki.py`/`wiki_build.py` are about twice the designed size; the welcome screen does not notice a
project created from another window until reload (as in 0.6).
