# Work order: askdb 0.6 (from `docs/design-v06.md`, 2026-12-11)

"The design" = `docs/design-v06.md`; `§n` = its sections. Base: `main` at v0.5.1 (`7d10c8f`).
Implement exactly the design. Where something is in neither document, stop and ask the supervisor
instead of inventing it. Every chunk leaves `.venv/bin/python -m pytest -q` green and touches
**only the files it owns**. Nothing is downloaded or installed (python-pptx 1.0.2 is already in
`.venv`); no JS library, font or CDN; no `innerHTML` family; UI text in Korean; no vendor or
model brand names added to the UI.

## 0. Verified facts (do not re-test)

- `textmode.read` returns `prose` for a json answer that contains a code fence (design F1).
- Chromium 158: a `sandbox=""` iframe whose `src` is a same-origin route receives the
  `SameSite=Strict` cookie with `Sec-Fetch-Site: same-origin`; under the response CSP of §8.3
  inline styles render and scripts, external images/stylesheets and meta refresh do not run.
- `.venv`: python-pptx 1.0.2 (needs Pillow, XlsxWriter, lxml, typing-extensions: all present).
- No `node` on the build machine: there are no JS unit tests; do not add a JS test runner.
- The palette of §1.1 meets the contrast figures stated there; do not change hex values.

## 1. Chunks, owners, order

```
B1 chats ─────────┐
B2 md + slides ───┼──► B4 web ──► F1 shell ──► F2 explorer ─┐
B3 model/backends ┘                    │                    ├──► R1 release + QA
                       F0 markdown/code ┴──► F3 ask + decks ─┘
                                        F1 ──► F4 other views
```

B1, B2, B3 and F0 have no dependencies and run in parallel. F1 needs only the API contract of
§6.2 (it can start with B4). F2, F3, F4 start when F1 is merged; they are parallel to each other.

| Chunk | Owns (nobody else edits these) |
|---|---|
| B1 | `askdb/chats.py`, `askdb/config.py`, `tests/test_chats.py` |
| B2 | `askdb/md.py`, `askdb/slides.py`, `askdb/chart.py`, `tests/test_slides.py`, `pyproject.toml` (dependency line only), `exe/askdb.spec`, `exe/smoke_test.py` |
| B3 | `askdb/backends.py`, `askdb/textmode.py`, `askdb/agent.py`, `askdb/mcp_server.py`, `tests/test_backends.py`, `tests/fakes/fake_opencode.py` |
| B4 | `askdb/web.py`, `askdb/osdep.py`, `askdb/cli.py`, `askdb/desktop.py`, `tests/test_web.py`, `tests/test_osdep.py`, `tests/test_static.py` (creates it by moving two tests, then hands it to F1) |
| F0 | `askdb/static/markdown.js`, `askdb/static/code.js` |
| F1 | `askdb/static/index.html`, `app.css`, `app.js`, `ui.js`, `tests/test_static.py` (after B4's move) |
| F2 | `askdb/static/explorer.js`, `explorer.css` |
| F3 | `askdb/static/ask.js`, `slides.js`, `chat.css`, `tests/make_showcase.py` |
| F4 | `askdb/static/sources.js`, `review.js`, `sql.js`, `settings.js` |
| R1 | `README.md`, `exe/README.txt`, `askdb/__init__.py`, `pyproject.toml` (version line), fixes found in QA (routed back to the owning chunk) |

`chart.js` is not changed by anyone.

## 2. Chunk details and acceptance

### B1 conversations store (§6.1, §6.3)
Build `ChatStore` with the listed methods and `ChatError`. Mutating methods are plain synchronous
functions (the caller guarantees one at a time). `Project` gets `self.chats = self.root /
"chats"`; `.gitignore` template gains `chats/`. Done when `tests/test_chats.py` covers every item
of §12 for this file and the repo-wide line-ending test still passes.

### B2 Markdown (Python), decks, pptx (§8.3 fence rule, §8.4, §8.5)
`md.fences(text) -> list[(lang, body, start_line)]` is the single implementation of the fence
rule on the server; `md.blocks` covers what slides and the report need (headings, paragraphs,
lists with levels, pipe tables, fences, rules); `md.to_html` escapes everything. `slides.py`:
`from_block`, `from_entry`, `to_pptx` with the exact geometry, fonts and colours of §8.4. Add the
dependency and the PyInstaller entries; extend the smoke test. Done when `tests/test_slides.py`
passes (including reopening the bytes with `pptx.Presentation` and finding the native chart) and
a generated deck opens without a repair prompt in PowerPoint or Keynote (supervisor checks one).

### B3 model contract and backends (§7, §6.4 `backends` items, F1 F3 F4 F5 F6)
Order inside the chunk: (1) `textmode.read` + cases; (2) `agent.FORMAT`, prompts, digest;
(3) `CliSession` with `run_cli` as a thin wrapper — the existing proof tests must pass unchanged;
(4) text mode on one session, per-question deadline; (5) `start_lock`, the `others` comparison,
`to_thread` calls, settings read retry; (6) `on_phase`. Keep `ask_cli`'s existing positional
parameters. Done when the new tests of §12 pass and no existing test in `test_backends.py` was
weakened (changed assertions need a one-line reason in the commit message).

### B4 web API, concurrency, preview route, window (§6.2, §6.4, §8.3 headers, §10)
First commit: move `test_static_files_cannot_inject_markup` and
`test_the_screens_and_the_session_page_are_served` unchanged into `tests/test_static.py`.
Then: `Hub`/`Ask`, routes, `run_ask` ordering rule (entry appended before the running item is
removed, no await between), semaphore and queue, per-route headers chosen in `Guard` by path
regex, tickets, `open_ui`, `serve(window=)`, `osdep.app_browser`, `--window`. Remove the old
`/chat` routes and `KEEP_ENTRIES`. Uses B1–B3 through their documented functions only.
Done when `tests/test_web.py` (§12) passes on macOS and the supervisor has run it on Windows.

### F0 Markdown and code scanners (§8.1, §8.2)
`markdown.js` exports `parse(text)` (pure, returns plain objects: `{type:"heading",level,inline}`,
`paragraph`, `list{ordered,items[{inline,checked,children}]}`, `quote{blocks}`, `rule`,
`table{align,head,rows}`, `code{lang,text,index}` where `index` counts `html` fences in document
order for §8.3, and inline nodes `text|code|strong|em|del|link{href}|image{alt}|br`) and
`render(blocks, ctx)` where `ctx = {codeBlock, htmlPreview, deck, table, openExternal}` are
callbacks supplied by `ask.js` (so this file imports only `./ui.js`). `code.js` exports
`tokens(lang, text)` and `known(lang)`. Both must be lossless and linear on hostile input (no
nested quantifiers; a 200 KB line of backticks or `*` must return in under 100 ms — the
supervisor times it in the browser console).

### F1 shell: tokens, both modes, routing, polling (§1, §2, §3, §5.1, §9)
Rewrite `app.css` on the new tokens (old token names must not remain: `grep -c "var(--page)\|
var(--surface)\|var(--sunken)\|var(--raised)" askdb/static/*.css` = 0) with every existing class
used by the four untouched views still defined. Build rail, tab bar, status bar, drawer, viewhead
styles for both modes, menu/tooltip/splitter in `ui.js`, the state, routes, poll loop,
`BroadcastChannel`, `UI_KEY`, `openWindow`, `openExternal`. Mount points for F2/F3:
`explorer.init(app)`, `explorer.mount(parent)`, `explorer.paint()`; `ask` keeps `init/reset/
enter/leave/paint`. `app.js` imports `explorer.js` and the old `ask.js` stops working once B4
removes the `/chat` routes, so **F1–F4 land on one integration branch (`v06-ui`) and the
supervisor merges it to main as a whole**; F1 does not write stubs of files it does not own, and
"tests green" for F1–F3 is judged on that branch after F2 and F3 are in. F1 publishes its `app`
object's function list (names and arguments) to F2/F3 on its first day. Update
`tests/test_static.py` to §9's invariants. Done when both modes match the sketches at 1440, 1024, 768 and 375 px in light
and dark, keyboard-only navigation reaches every control, and the static tests pass.

### F2 explorer (§4)
One instance, mountable in `#panel` or `#drawer`. Tree, pinned group, inline rename, menus,
drag and drop, move dialog, delete confirm, search results, empty state, unread dots, spinners.
All requests through `app.mutateChats`. Done when every action works by mouse, by keyboard alone
and (app mode) by touch emulation, and a second window reflects each change within 1 s (visible)
without reload.

### F3 질문 view, decks, preview (§5.2, §5.3, §8.3 card, §8.4 viewer)
Rewrite `ask.js` on `state.chat`; answers through `markdown.render`; pending `steps` card with
estimate rules and stop; composer states; `slides.js` deck viewer; HTML preview card; evidence
buttons. Write `tests/make_showcase.py` (uses `ChatStore` to seed a project given on the command
line). Done when the showcase conversation renders with no console error in both modes and
themes, the deck preview equals the downloaded file slide for slide, and the preview frame shows
the styled page while its script, external image and refresh do nothing.

### F4 other views (§2 last bullet, §3)
Adapt 자료 · 기준 · SQL · 설정 to the viewhead and tokens; SQL view and query history use
`ui.codeBlock(…, {lang:"sql"})`; 설정 › 화면 holds the mode and theme controls and shows "동시
답변 {max_asks}개 (ASKDB_MAX_ASKS)" read-only. No behaviour change. Done when each view is
checked in both modes and themes against its previous behaviour.

### R1 release and QA
Version 0.6.0, README (design §11 row), `exe/README.txt`. Then the QA steps; each failure goes
back to the owning chunk.

- **Q1 browser pass** (Chromium, scripted): showcase conversation; ask three questions in three
  conversations with the fake CLI (`FAKE_DELAY`), a fourth queued, stop one queued and one
  running; open 새 창 twice, rename/move/delete in one and watch the others; restart the server
  and find everything again; export .md; download .pptx and open it.
- **Q2 other browsers**: Firefox and Safari: preview frame loads (cookie reaches the route) and
  stays inert; drag and drop; full screen deck; `BroadcastChannel`. A failing preview on a
  browser → report to the designer (fallback design: one-time preview tickets), do not weaken
  the sandbox.
- **Q3 real OpenCode on the company PC**: connection test; one text-mode question (count `serve`
  processes: one per question); three questions at once in three conversations. If concurrent
  runs fail in any way, set the default of `ASKDB_MAX_ASKS` to 1 and note it in the README.
- **Q4 packaged build on Windows**: PyInstaller build, smoke test, double-click opens the Edge
  app window signed in; the address is not shown and the launch command line holds only a spent
  ticket; 새 창 opens a second app window; `ASKDB_WINDOW=browser` opens the default browser;
  machine without Edge/Chrome falls back.
- **Q5 time**: answer three questions with one model and confirm the estimate sentence changes
  from "기록이 아직 없어" to "지난번" to "보통 … (최근 3건)"; a stopped or failed answer does not
  change it.

## 3. Reporting

Each implementer ends with: files changed, tests added (names), anything in the design that could
not be done as written (with the reason), and anything left unverified — stated as unverified,
not as done.
