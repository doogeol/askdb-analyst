# Work order: askdb 0.7 addendum B (from `docs/design-v07b.md`, 2026-12-12)

"The design" = `docs/design-v07b.md`, `§n` = its sections; `v07 §n` = `docs/design-v07.md`.
Base: branch `v07` (1017 tests green). Roles: Sonnet implements one task, Opus reviews and
merges. Implement exactly the design; where neither document decides, stop and ask the reviewer.

Rules for every task: touch **only the files the task owns**; `.venv/bin/python -m pytest -q`
stays green; install or download nothing; no `innerHTML` family, no inline style; CSP changes
only as S0 says; UI text in Korean; no vendor or model brand in the UI; remote Git read-only
(`sources.READ_ONLY`, `sources.git`, `SAFE_GIT` are **not** edited by anyone); `textmode.py`,
`mcp_server.py`, `cli_opencode.py`, `agent.SYSTEM`/`FORMAT`/`DOCS_RULE`/`SNIPPET_HEAD` are **not**
edited by anyone; a question that passes no gate and brings no snippet reaches the model exactly
as in 0.7.0 (pinned in `test_show.py`, `test_cite.py`).

## 0. Facts and checks

- Verified by the designer (do not re-test): `textmode.read` ignores a `show` fence; text mode
  receives the snippet block through `converse(context=…)`; video is blocked by today's CSP;
  `ingest.walk` already drops secret names, excluded paths, links; the app window uses the
  default browser profile; `Guard` lets same-origin `<img>`/`<video>` GETs through with the
  cookie; hooks of `ask_extra` may read files (the attachment hook does).
- **Repacked executable.** No new stdlib module. Any task that needs one **names it in its
  report** and stops. Reviewer, before release: in the v0.5.0 bundle
  `python -c "from starlette.responses import StreamingResponse"` equivalent (list `PYZ-00.pyz`
  for `starlette.responses`; the class has been in that module since long before 0.5.0).

## 1. Tasks

```
S0 seams ─► ∥ S1 show-server   S2 media   S3 cite-server   S4 show-ui   S5 cite-ui ─► QA-U ─► QA-P ─► release
```

| Task | Owns |
|---|---|
| **S0** seams (one person, first) | `askdb/web.py`, `askdb/static/markdown.js`, `ask.js`, `app.js`, `index.html`, `tests/test_static.py`, `tests/make_showcase.py`; creates stubs `askdb/show.py`, `cite.py`, `web_show.py`, `web_media.py`, `static/show.js`, `show.css`, `cite.js`, `cite.css` (each belongs to its task afterwards) |
| **S1** show, server | `askdb/show.py`, `askdb/web_show.py`, `askdb/web_diff.py`, `tests/test_show.py` |
| **S2** media | `askdb/ingest.py` (**only** `MEDIA_EXT`, the table, the `Loader.file` branch), `askdb/model.py` (**only** the quick sync's `CREATE TABLE IF NOT EXISTS`), `askdb/uploads.py`, `askdb/sources.py` (**only** new `local_root`), `askdb/web_material.py` (**only** the note line for media), `askdb/web_media.py`, `tests/test_media.py`, `README.md` (the E4 sentence) |
| **S3** cite, server | `askdb/agent.py`, `askdb/backends.py`, `askdb/cite.py`, `askdb/chats.py` (**only** `export_markdown`), `askdb/slides.py` (**only** the text a deck is built from), `tests/test_cite.py`, `tests/test_scope.py` (**only** the fixture line) |
| **S4** show, UI | `askdb/static/show.js`, `show.css`, `diff.js`, `diff.css` |
| **S5** cite, UI | `askdb/static/cite.js`, `cite.css`, `settings.js` |

S1–S5 have disjoint files and run at the same time. Merge order: S2, S3, S1, S4, S5 (S1's `file:`
test against a real synced `docs.media` is enabled by the reviewer after S2 is in; until then it
fakes the row lookup).

**S0 seams.** No visible behaviour change.
- `web.py`: `ctx.answer_hooks: list` — in `run_ask`, after `answer(...)` returned a non-None
  answer and inside the slot, `for hook in answer_hooks: ask.entry.update(await blocking(hook,
  project, hub, ask, found))`, each call in its own `try` (log, continue). `Ask` exposes the
  request's `attachments`. `HEADERS` CSP gains `media-src 'self'` (and nothing else). Imports
  `web_show`, `web_media` into the route list. `put_settings`/`show_settings` pass `cite` through
  (`backends.update_settings` learns the key in S3; until then it is ignored). S0 adds nothing
  to `agent.py`/`backends.py`: the reviewer wires `cite=agent.citing(settings)` into `run_ask`
  and registers `cite.hook` in `answer_hooks` (two lines) when merging S3.
- `markdown.js`: `ctx.show(text, n)` for top-level `show` fences (own counter, as `slides`;
  absent → `codeBlock`); in `inlineNodes` a text node is split by the marker pattern of §4.2 when
  `ctx.cite` exists, each number replaced by `ctx.cite(n)` or by nothing when that returns null;
  header comment updated. Nothing else in the parser changes.
- `ask.js`: `context()` gains `show: (text, n) => showView.group(cid, entry, n)` and
  `cite: (n) => citeView.marker(entry, n)` (only when `entry.evidence`); after the Markdown,
  `showView.rest(cid, entry)` (the guessed group); `citeView.section(entry) ?? sourcesRow(entry)`
  where the row is today. Stubs return `null` so the page is unchanged.
- `app.js`: `FEATURES.show`, `FEATURES.cite` (false in S0; the reviewer flips them at QA-U);
  `openExternal(url, {direct = false} = {})`: `direct` skips the dialog, same scheme check.
- `test_static.py`: allow-list; `show.js`, `cite.js` join the "no `window.open`, no
  `localStorage`" list; CSP assertion; "no static file contains `autoplay`".
- `make_showcase.py`: one conversation per fixture of QA-U (entry shapes of §1.3, §4.2 written
  directly; a small PNG and a 2 s WebM made from bytes in the script, no download).
- *Accept:* suite green; the only edited existing assertions are the CSP string and the static
  allow-list; `git diff --stat` shows only owned files; the showcase renders as before.

**S1 show, server.** §1, §3.1. `show.py`: `wanted`, `SHOW_NOTE`, `parse`, `resolve`, `guess`,
`link`; pure where the design says pure. `web_diff.py`: lift the helpers to module level (§1.3).
`web_show.py`: extra hook (note + facts lines; `ASKDB_SHOW_NOTE`), answer hook (`{"shows": …}` or
`{}`). *Accept:* `tests/test_show.py` (§6); `tests/test_diffs.py` and `test_scope.py` pass
unedited; `grep -n "fetch\|clone\|reset" askdb/show.py askdb/web_show.py` is empty.

**S2 media.** §2.1, §2.2. *Accept:* `tests/test_media.py` (§6); existing sync tests that counted
a skipped image are the only edited assertions (list them in the report); `curl -H "Range:
bytes=0-99"` on the showcase returns 206 with 100 bytes; `web_media.py` imports neither
`mimetypes` nor `FileResponse`.

**S3 cite, server.** §4.1, §4.2. `agent.py`: `find_snippets`, `snippet_block`, `citing`,
`Answer.evidence/cite`, `digest_text`; `search_docs` kept as wrapper. `backends.py`: `defaults`/
`validate`/`update_settings` know `cite`; `ask_cli` uses the new functions. `cite.py`: `bind`,
`markers`, `strip`, and `hook(project, hub, ask, answer) -> {"evidence": …}` (registered by the
reviewer at merge, see S0). *Accept:* `tests/test_cite.py` (§6); `test_scope.py` passes with only
the fixture line added; `test_evals.py` output unchanged (evaluations pass `cite=False`).

**S4 show, UI.** §1.5, §2.3, §3.2. `show.js` exports `group(cid, entry, n) -> Node | null`,
`rest(cid, entry) -> Node | null`; diff items use `diff.js` `view` (default 한 줄로, the file list
when several, `left`/`more` line + "비교 화면에서 열기" → `diffView.open(sides)`, `이 diff 설명 요청`
= `POST …/diff` with `sides` again, then the v07 §5.4 flow); `diff.js`: provenance chip option,
`open({a, b})`. Every interactive node has a `data-key`. *Accept:* QA-U 1–12.

**S5 cite, UI.** §4.3. `cite.js` exports `marker(entry, n) -> Node | null`, `section(entry) ->
Node | null`, and counts dropped numbers per entry render. `settings.js`: the checkbox.
*Accept:* QA-U 13–22.

## 2. QA-U: scripted browser pass (showcase project, light and dark, desktop and app mode)

1. Entry with `diff:` of two files: the diff view appears in the answer with the chip "askdb가
   계산한 diff"; 나란히/한 줄로 toggle; `복사` gives the patch text.
2. `git:` entry with 14 files: list of 14, patches of 10, line "나머지 4개 파일" + 비교 화면에서 열기
   opens 자료 › 비교 with both sides filled.
3. Hidden `.env` in that list shows "비밀값 파일", no patch.
4. Error item (unknown branch): info callout with the line and the branch list; the rest of the
   answer is intact.
5. A model-typed ```` ```diff ```` fence shows "모델이 적은 diff · 원본과 다를 수 있습니다".
6. Guessed group: the "질문에서 찾은 대상으로…" line above the diff.
7. Image card: loads, `크게 보기` dialog opens and closes with Esc, focus returns.
8. Video card: does not play by itself; plays on click; **seeking to the middle works** (network
   panel shows 206 responses); no console CSP error.
9. Old entry (no `shows`) with a `show` fence: a plain code block; no error.
10. Link card, `known: question`: one click opens a new tab; the askdb page did not navigate.
11. Link card, `known: null`: the confirmation dialog first; 취소 opens nothing.
12. With the page loaded and untouched for 30 s on an entry holding 4 link cards and a video:
    **no** new window, no navigation, no request to any other origin (network panel).
13. Markers: `[1]` and `[1, 3]` are chips after the right words; click scrolls to and focuses
    the item; keyboard: Tab reaches a chip, Enter activates.
14. Dropped number: no chip where `[7]` was; the ⓘ line names 7.
15. `a[1]` in prose and `` `x[1]` `` in code stay text.
16. No marker at all: title "참고한 자료 k" + the "번호를 표시하지 않았습니다" line.
17. SQL item: 5 × 6 excerpt; `계산 방법` opens the panel.
18. `ref` item: file button + chip; `원문 열기` opens the source panel at the lines.
19. Wiki item: `위키에서 열기` navigates to the page; the wiki reader itself shows `[1]` as text.
20. Data-only entry: one unnumbered "조회 결과" row; entry from 0.7.0 (no `evidence`): the old
    "참고한 자료" row.
21. 설정 checkbox saves and survives reload; 내보내기 (Markdown) of a cited answer ends with the
    근거 list; the auto deck shows no `[1]` and no `show` block.
22. Screen reader labels: chip "근거 1: …", section `aria-label="근거"`; 200 % zoom and 360 px
    width: cards and the section do not overflow.

## 3. QA-P: company PC (the model and mode verified for 0.6; owner runs, reviewer reads the result)

- **QA-P1 citations (R1).** The verified question set (≥ 3 document questions, ≥ 3 data
  questions), each asked twice: 설정 › "근거 번호 요청" off, then on. Pass: no answer is worse with
  it on (same figures, no format failure, no "report 실패"); markers valid in ≥ 2 of the 3 document
  answers. Fail → set `agent.CITE_DEFAULT = False` and ship (the 근거 list still works); note it
  in the release notes.
- **QA-P2 show (R2).** "첨부한 두 파일 diff 해줘" (two pasted code files), "{repo} main이랑 {branch}
  차이 보여줘", "{image path} 사진 보여줘", "https://{intranet page} 열어줘". Pass: each shows the
  diff / photo / card (by the model's `show` block or by the guess; note which). Then three plain
  data questions from the verified set: answers as before. A model that misuses the block →
  `ASKDB_SHOW_NOTE=0` in the start script and re-run.
- **QA-P3 app window (R3).** In the double-click app window: the intranet link card opens the
  page in an ordinary Edge window, signed in as usual; askdb's window is unchanged; `주소 복사`
  works. Record what Edge did. Fail → reviewer decides on the contingency of §3.3.
- **QA-P4 executable (R4).** In the repacked Windows executable: a 100 MB `.mp4` in a folder
  source plays and seeks; a `.png` shows; memory of the askdb process does not grow by the file
  size while playing.

## 4. Release notes must say

New: diff, photos, videos and link cards in answers; numbered evidence. Photos and videos are
shown as the original file (not redacted). Citation request can be turned off in 설정. A new sync
is needed before photos and videos can be shown. No new package; no new stdlib module.

## 5. Status (reviewer, 2026-12-12)

Implemented on `v07` (local commits, nothing pushed, no tag, no package): S0–S5, plus the
owner-approved SVG drawing (a standalone static ```` ```svg ```` block is drawn in the sandboxed
preview frame from `…/entries/{eid}/svg/{n}`; scripts, event attributes, `foreignObject`,
external `href`/`url()`, `data:` and unknown elements are refused and the block stays code;
`askdb/svg.py`, `tests/test_svg.py`). No new stdlib module in `askdb/`; `tests/make_showcase.py`
imports `struct` and `zlib`.

Reviewer decisions and fixes beyond the task texts: design §0.1 (R-a who decides `cite`, R-b one
set of goldens, R-c media originals); `known: "question"` only for an address typed whole in the
question (not a prefix of one); the `sql` number only when snippets were numbered; numbers in the
text are bound to chips only when the entry asked for them (`entry.cite`), so with the request off
a stray `[1]` stays text and a `ref` item shows in the list without a chip (the "chip after the
file button" of §4.3 is not built); the composer accepts the media types; the attached-question
diff carries askdb's chip; in app mode the diff card's buttons stay last.

QA-U run here (fake OpenCode, tool mode and text mode, 1440 and 390 px, light and dark; shots
`p-*` in the session scratchpad): 1–3 (two-file diff, git diff with file list, prefilled 비교),
4 (unknown branch lists branches), 6 (guessed group), 7 (photo, 크게 보기, Esc, focus back),
8 (video does not autoplay, seek → 206, no CSP error), 10–11 (one click for a typed address,
dialog and 취소 for an outside one), 12 (30 s idle on an answer that copies a hostile document:
no navigation, no new window, no request to another origin; `<img>`, `<meta refresh>`,
`<script>` stay text), 13–16 (chips, `[1, 3]`, dropped `[9]` with the ⓘ line, `a[1]` and
`` `x[1]` `` stay text, chip click focuses the item), 21 (설정 checkbox saves and survives
reload; with it off the prompt has no `"n"` keys and no sentence). SVG: sine and square wave
drawn at both widths and themes; a hostile svg stays a code block.
Not run in a browser here: QA-U 5, 9, 17–20, 22 (covered by unit tests and the showcase
fixtures only); the in-app browser pane blocks subframes, so the preview frames were checked
in a separate local Chromium.

**Unverified (owner, company PC):** QA-P1 citations with the company model (R1; flip
`agent.CITE_DEFAULT` if it fails), QA-P2 show with the company model (R2), QA-P3 link cards in
the Edge app window and intranet single sign-on (R3), QA-P4 the repacked Windows executable:
100 MB `.mp4` playing and seeking, memory flat (R4). Before release: list `PYZ-00.pyz` of the
v0.5.0-based bundle for `starlette.responses` and `starlette.background` (§0), and run
`exe/smoke_test.py --zip` (its new steps have not been run against a built executable).
