# Design: MDX notes in the wiki (`.mdx` beside `.md`, never executed)

2026-12-17. Design only, no product code. Read against branch `mdx-support` (`wiki.py`, `wiki_fs.py`,
`wiki_links.py`, `wiki_assets.py`, `wiki_share.py`, `md.py`, `static/markdown.js`, `wiki.js`, `wikiedit.js`,
`wikiview.js`, `wikitree.js`, `chart.js`). Two implementers: **S** (server) and **C** (client); §9 is their contract.

## 0. Decisions in one screen

| # | Decision | Why |
|---|---|---|
| D1 | A page is a file whose name ends in `.md` or `.mdx` (lower case, as today). One helper on each side answers it (`wiki.page_ext`, `wikipath.js extOf`); no site tests the suffix itself any more. | 40-odd sites assume `.md`; one rule to test. |
| D2 | `x.md` and `x.mdx` in one folder are **the same name** (stem, NFC, casefold). Create, rename, move, restore, duplicate and convert refuse or number the second one. A pair that arrives from outside (git pull) is listed, both open, `.md` wins a link by stem, the `.mdx` row says `이름 겹침`. | Wikilinks and addresses go by stem; two pages for one stem cannot both be reached. |
| D3 | `.mdx` lives in people's folders only. `index.md` and the four built folders (`terms rules topics sources`) stay `.md`: creating, moving or converting an `.mdx` there is refused (`MDX 노트는 이 폴더에 둘 수 없습니다.`). | `wiki_build` matches and writes those pages by `name.md` and owns an auto block in them. |
| D4 | The type never changes on a save. Rename and move keep the extension. Only `tree/convert` changes it. | Owner's rule. |
| D5 | **Lowering** (lead's choice). `parse(text) -> tree`, `lower(tree) -> {markdown, notes}`. The server only lowers: index/RAG, share HTML, PDF/HTML/PPT, peer copies, `.mdx → .md` all read the lowered wiki Markdown through today's renderers. No new HTML path on the server. | One thing to attack-test per side. |
| D6 | The browser view draws the tree: Markdown runs through `markdown.render` with today's ctx, allow-listed components through DOM builders (`h()`, text nodes only). Anything else is drawn from its lowered Markdown. | Tabs are tabs, details are `<details>`. |
| D7 | Inline JSX (inside a paragraph) is **always lowered**, on both sides, before the Markdown reader sees the text. `markdown.js` and `md.py` are not changed. | No hook exists for inline nodes; two files nobody has to share. |
| D8 | Expressions are **read, never evaluated**: one literal reader (§3.4). Numbers stay their source text. No `eval`, `Function`, `json.loads`, `ast`, `yaml` on note text in `mdx.py`/`mdx.js`. | "Never execute" checked by a grep test. |
| D9 | A parse error never hides the page and never blocks a save: the page is shown and lowered **as plain Markdown** (JSX stays visible as typed text) with the error line. | The Markdown readers already treat tags as text. |
| D10 | `.mdx` is edited as **source only** (the textarea + live preview). The block view is off for `.mdx` in v1. | The textarea writes what was typed; no re-serialiser exists and none is added. |
| D11 | Search and backlinks scan the **source** through `mdx.mask` (same length, same lines, JSX noise blanked); the index takes the **lowered** text. | Excerpts, jumps and link rewriting need source positions; RAG needs clean words. |
| D12 | No new dependency, CSP unchanged, no `innerHTML`, no inline style, no attribute taken from a note. | Constraint. |

**Not supported, said plainly in the guide:** arbitrary or imported components, `import`/`export` semantics
(kept, shown, never run), JavaScript expressions (calls, operators, property access, `${}`), props spreading,
MDX v2 ESM, JSX in table cells beyond the inline list, `layout`/`components` conventions, HTML attributes.

## 1. Names, listing, collisions (S)

- `wiki.PAGE_EXTS = (".md", ".mdx")`; `wiki.page_ext(name) -> ".md" | ".mdx" | None` (hidden names are none);
  `wiki.stem(rel_or_name)`; `wiki.page_type(rel) -> "md" | "mdx"`. `wiki_fs.stems_in(folder)`: the casefolded NFC
  stems of pages plus the names of everything else; every "is this name free" test uses it (D2).
- `MAX_PAGES` counts both kinds together. `Page` gains nothing; `summary()` and `detail()` gain `type`.
- `wiki.find`: a `rel` with an extension is compared as it is; one without tries `.md`, then `.mdx` (old addresses
  and the command line keep working).
- Trash: the payload keeps its real name; restore accepts either extension and numbers `stem-2.mdx`.
- Drafts, history, comments, pins: keyed by `rel` with its extension; `wiki_fs.follow` carries them on convert.
- Front matter is askdb's, as today: the editor holds the **body**; `save_page` rewrites the head (`updated`).
  `saved_body` rules apply unchanged to `.mdx` (LF line ends, control characters removed, one final newline, a
  leading `---` block refused). "Byte for byte" therefore means: the body the person typed, after exactly the
  normalisation `.md` already gets. Nothing MDX-specific touches the text on save.

## 2. Every `.md` site

`grep -rnE "\.md\b" askdb --include='*.py'` (148 hits) and over `askdb/static/*.js` (57). Verdicts:
**(a)** must take `.mdx` too, **(b)** stays `.md` on purpose, **(c)** not the wiki. Hits not listed are (c):
doc-comment references to `docs/*.md`, `research.py` report files, `website.py` crawl files, `ext_skills.py`
`SKILL.md`, `chart.py`/CSS `.md` class selectors, chat `export.md`, `from .md import`.

| Site | Verdict | Note |
|---|---|---|
| `wiki.py:179` `safe_target` | b | built pages (D3) |
| `wiki.py:266`, `419-420`, `636`, `840`, `843`, `864` (`index.md`) | b | the index is Markdown |
| `wiki.py:401` `_pages_in` | **a** | `page_ext(name)`; D3: skip `.mdx` when the prefix is a built folder |
| `wiki.py:561`, `565` `write_pages` | b | built pages; `taken` must use stems so a stray `x.mdx` is respected |
| `wiki.py:720` `store_document(…, ".md", …)` | b | doc type stays `.md`; the **text** is `mdx.lower(...)` for `.mdx` (§5) |
| `wiki.py:839-843` `find` | **a** | §1 |
| `wiki_fs.py:144-145` | b | `wiki/` holds no page but `index.md` |
| `wiki_fs.py:157`, `164` `locate` | **a** | `page_ext`, `stem` |
| `wiki_fs.py:122` `names_in` (no `.md` text) | **a** | D2: `stems_in` |
| `wiki_fs.py:326` `create` | **a** | new `ext` argument; `new_note`, `new_page`, `duplicate` (keeps the source's) pass it |
| `wiki_fs.py:459` `survey` | **a** | page count of a folder |
| `wiki_fs.py:493` `rename` | **a** | `f"{file_name(title)}{ext of the old file}"` (D4) |
| `wiki_fs.py:621` `move_page` | **a** | keeps the name; refuses D3 |
| `wiki_fs.py:675-676` `draft_rel` | **a** | as `find`; the draft sweep (`sweep_drafts`) compares with listed rels |
| `wiki_fs.py:1010`, `1046` `restore` | **a** | either extension; suffix from the payload |
| `wiki_links.py:177` scan `kind "md"` | **a** | relative links to `.md` **or** `.mdx`; kind name stays `"md"` |
| `wiki_links.py:196`, `215`, `236`, `240`, `251`, `253-254`, `261`, `300` | **a** | every `[:-3]` becomes `wiki.stem`; `_by_path` tries the written extension, then the other |
| `wiki_links.py:459` `_body`, `463` `_entries` (no `.md` text) | **a** | `.mdx`: scan `mdx.mask(body)` (D11) |
| `wiki_assets.py:433`, `594` | **a, critical** | pictures in use are found by scanning page files; an `.mdx` left out would have its `<Image>`/`![]()` pictures swept as unused |
| `wiki_templates.py:125`, `170`, `203` | b | template files are Markdown; a template may start an `.mdx` note (its text is Markdown) |
| `wiki_share.py:502` `_body` (no `.md` text) | **a** | lowered body for `.mdx` (§5) |
| `wiki_ai.py:203`, `837`; `web_wiki_organize.py:29`; `autoorg_adapters.py:101` | b | `!= "index.md"` |
| `wiki_ai.py` prompts (no `.md` text) | **a** | §6.4 |
| `wiki_build.py:3`, `505` | b | builds Markdown |
| `web.py:557` `newer_page` | **a** | globs `*.md`, `*/*.md`: add `.mdx`, and note it already misses deeper folders (existing gap, not widened) |
| `web_cats.py:16` `has_wiki` | **a** | `*/*.mdx` too |
| `cli.py:55` | **a** | `wiki.stem`/extension kept; `cli.py:720` help text mentions `.mdx` |
| `wiki_build.py:32`, `ingest.py:69`, `outlook_live.py:105/841`, `repo_git.py:47` | c | source documents, not wiki pages. Optional later: `.mdx` as a text source |
| `static/wiki.js:716-717` `relOf` | **a** | keeps `.md`/`.mdx`; no extension → `.md` (the server falls back, §1) |
| `static/wiki.js:1419` | **a** | `stemOf` |
| `static/wiki.js:426`, `710`, `711`; `cite.js:222`; `tablewin.js:69`, `100`; `wikicomments.js:153` | b | `index.md` |
| `static/wikitree.js:1028`, `1069` | **a** | page-or-folder by `isPage(path)`; label by `stemOf` |
| `static/wikiedit.js:992`, `999`, `1011` | **a** | link completion: `stemOf` (a wikilink never carries the extension) |
| `static/wikiview.js:134` `resolvePage` | **a** | `/\.mdx?$/i`; `:541` excerpt comment and its pattern likewise |
| `static/wikitext.js:9` `PAGE_LINK` | **a** | `\.mdx?` |
| `static/cite.js:88` | **a** | `stemOf` |
| `static/tablewin.js:97`, `106` | **a** | `isPage(rel)`; `.md)` or `.mdx)` |
| `static/dashcards.js:339` | b | placeholder text; S checks the wiki card's server path check takes `.mdx` |
| `static/wikirequests.js:20`, `26` | b | a request file is Markdown or plain text; `.mdx` files are not offered in v1 |
| `static/wikiblocks.js`, `wikiimage.js`, `wikicomments.js:30-55`, `wiki.js:215-2157` (`.md` class) | c | CSS class |
| `static/wikishare.js:205`, `app.js:589`, `research.js:603`, `extensions.js` | c | chat export, reports, skills |

New module `askdb/static/wikipath.js` (C, pure): `extOf`, `stemOf`, `isPage`, `typeOf`.

## 3. Grammar (`askdb/mdx.py`, `askdb/static/mdx.js`: pure, no imports, same rules)

Input is the **body** (front matter is already split off by `wiki.split_front`; given a whole file, a leading
`---` block is skipped the same way). Lines are split on `\n`. Every scanner is one forward pass over characters
with an explicit stack; no backtracking regular expression runs over note text.

### 3.1 Opaque regions (read first)
- **Fences**: `md.py _FENCE` rule (up to 3 spaces, 3+ `` ` `` or `~`, closed by the same character at least as long).
  Nothing inside is JSX, an expression or ESM. An unclosed fence runs to the end.
- **Code spans**: a backtick run closed by an equal run **on the same line**.
- **Escapes**: `\<`, `\{`, `\}` are literal text.
- `{{` is never an expression start in text (askdb keyword marks `{{k:…}}` stay as they are).
- `<!-- … -->` is a comment node (real MDX refuses it; converted notes have them).

### 3.2 ESM lines
Only at nesting depth 0, at column 0, when the line before is blank, the start, or ESM:
`^import\s+(["'{*]|[A-Za-z_$][\w$]*\s*(,|from\b))` or `^export\s+(const|let|var|default|function|class|\{|\*)`.
The statement runs to the first line where `()[]{}` outside strings are balanced, or a blank line (cap 200 lines).
`export const NAME = <literal>` (optional `;`) whose value the literal reader accepts defines a constant.
Any other sentence that begins with the word import/export is prose.

### 3.3 Elements
- **Block element**: a line (up to 3 spaces) that starts with `<Name`, `<>` or an allowed lower-case tag. It ends at
  its matching close tag (or `/>`). Text after `>` on the same line and before the close tag is child content.
  Children are parsed with the same rules; their Markdown runs are dedented by the common indent of their
  non-blank lines.
- **Inline element**: the same tags anywhere else in a paragraph; must close in the same paragraph.
- Names: `[A-Z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*` are components. Lower-case names are elements **only** if in
  the list `div span kbd sub sup details summary br mark small strong em code`; any other `<lower…` (`<table>`,
  `<https://…>`, `a < b`) is plain text, never an element and never an error.
- Attributes: `name="…"`, `name='…'` (no escapes; may span lines), `name={expression}`, bare `name` (true),
  `{...x}` (refused, §4.3). Names `[A-Za-z_:][A-Za-z0-9_:.-]*`.
- `{/* … */}` comment; `{expression}` in text when the braces balance on the same line (block-level when alone on
  its line, where it may span lines). An unbalanced `{` is text.
- **Errors** (whole page, D9): `unclosed` (tag, attribute, expression, comment), `mismatch` (close tag),
  `too_deep`, `too_many`, `too_large`. Each carries the 1-based line.

### 3.4 Literal reader (the only thing that reads an expression)
Accepts: `"…"`/`'…'` strings with JSON escapes; template literals without `${`; numbers
`-?digits(.digits)?([eE][+-]?digits)?` (at most 40 characters); `true false null`; arrays; objects with quoted or
identifier keys; trailing commas; a bare identifier that names a constant of this file. Anything else
(calls, operators, member access, `${}`, regex, `new`, arrow functions, JSX in an expression) is **not read**: the
value is `{"$code": "<source>"}` and is shown as code. The same reader reads a ```` ```json ```` fence child.
Numbers are kept as `{"$n": "<source text>"}` so both languages print them identically.

### 3.5 Caps (exceeding one is an error with a visible message, never a hang)
Body 1,000,000 characters · depth 32 · 20,000 nodes · 32 attributes per element · attribute value 100,000
characters · literal nesting 16 · 200 constants · data: 64 columns, 2,000 rows (more: cut, note `truncated`).

## 4. Components

### 4.1 Lowering rules (both sides must produce these exact strings)
Blocks are joined by one blank line; the result ends with one `\n`; Markdown runs are emitted as they are (leading
and trailing blank lines trimmed). `esc(s)`: line breaks → a space, then `\` before each of
``\ ` * _ [ ] < > | ~ = # ! { }``. `cell(v)`: string → `esc`; `$n` → its text; `true`/`false`; `null` → empty;
array/object → `[…]`/`{…}`; `$code` → `` `source` ``. A fence is written with a tick run one longer than the longest
in its content (minimum 3). `kids` = the lowered children.

| Component (props read; all others ignored) | Lowered Markdown | Browser (C) |
|---|---|---|
| `Callout` `type`=note\|info\|tip\|warn\|caution (warning→warn, danger/error→caution, success→tip, else note), `title` | `> [!type] esc(title)` then `kids` with `> ` before each line (`>` for a blank one) | today's `ctx.callout` |
| `Tabs` > `Tab` `label` (default `탭 n`) | per Tab: `**esc(label)**`, blank line, `kids`. Other children in place | real tabs (`role=tablist`, arrow keys), all panels in the DOM, printed all open |
| `Details`, `Accordion`, `details` — `summary` or `title` prop, or a `summary` child (default `자세히`) | `**esc(summary)**`, blank line, `kids` | `<details><summary>` |
| `Steps` > `Step` `title` | `n. **esc(title)**` then `kids` indented 3 spaces. No `Step` child: `kids` as they are | ordered list with step numbers |
| `Card` `title`, `href`; `CardGrid` | `**esc(title)**` or `**[esc(title)](href)**` (safe href, §4.3), blank line, `kids`. `CardGrid`: its children in order | cards in a grid; link through `ctx.openExternal` / page route |
| `Badge` (inline) | `` `text` `` (a backtick in the text becomes `'`) | `<span class="wk-badge">` is **not** drawn natively in v1 (D7) |
| `Table` `data` \| ```` ```json ```` \| ```` ```csv ```` child | Markdown table. Array of objects: columns = keys in first-seen order. Array of arrays or csv: first row is the head | `ctx.table` |
| `Chart` `type`=bar\|line\|area\|stacked\|donut\|scatter, `title`; rows as `Table` (first column labels, the rest series) or `x` + `series=[{name, values}]` | `**esc(title)**` (if any), blank line, the table | `window.drawChart(box, tip, {kind, title, x, series})` from `chart.js` (already safe SVG, already has 표로 보기); not loaded or bad data → the table |
| `Kanban` `data=[{title, items:[…]}]` \| json fence \| a two-level list child (`- column` / `  - card`) | table: one column per kanban column, one row per card index, short columns padded | the same table (no kanban module on this branch) |
| `Timeline` `data=[{date, title, text?}]` \| json/csv fence \| list child (`- date: title`, split at the first `: `) | table `\| 날짜 \| 내용 \|` (third column `설명` if any `text`) | the same table |
| `Diagram`, `Mermaid` — a fence child, else `code` prop, else the raw child text | `Mermaid`: a `mermaid` fence. `Diagram`: the child fence's own language if `mermaid`/`diagram`, else `diagram` | `ctx.diagram` |
| `Image` `src`, `alt`, `width` (40–1200, else dropped) | `![esc(alt)\|width](src)`; an unsafe `src` or one with spaces or `()<>`: `[그림: esc(alt)]` + note | `ctx.image`/`ctx.embed`: the stored-picture rules of Markdown images |
| `div`, `span`, `sub`, `sup`, `small`, fragment `<>` | `kids` | the same |
| `strong` / `em` / `mark` / `kbd`, `code` / `br` | `**x**` / `*x*` / `==x==` / `` `x` `` / hard break (a space in a table cell) | the same, through Markdown |
| **Unknown component**, block | `**지원하지 않는 컴포넌트: <Name>**`, blank line, a ```` ```mdx ```` fence holding its source lines; note `unknown_component` | a box with that heading and the source as text |
| Unknown component, inline | `` `<Name …>` `` children `` `</Name>` ``; note | — |
| `import`/`export` | nothing; note `esm` | one collapsed `<details>`: `import: 실행하지 않음` (`export: 실행하지 않음` for an export), the lines as text |
| comment | nothing | nothing |
| `{expr}`: string → `esc(text)`; `$n` → its text; anything else → `` `{source}` `` + note `expr` | as written here | — |
| Unreadable `data` (not a literal, wrong shape) | the element's source in a ```` ```mdx ```` fence; note `bad_data` | the same |

HTML attributes on lower-case tags are **all dropped** (no `class`, `id`, `open`); no allow-list to maintain.

### 4.2 Notes
`notes = [{code, line, name?, detail?}]` in document order. Codes and the words each side shows:
`unknown_component` `지원하지 않는 컴포넌트: <Name>` · `unsafe_prop` `안전하지 않은 속성 제외: name` · `esm`
`import·export 줄: 실행하지 않음` · `expr` `계산하지 않은 식: {…}` · `bad_data` `읽을 수 없는 데이터: <Name>` · `truncated`
`표가 길어 일부만 넣었습니다` · `parse_error` `MDX로 읽지 못했습니다 (N번째 줄)`.

### 4.3 Refused props (dropped at parse time; listed in `element.refused`; one `unsafe_prop` note each)
- any name matching `^on` (case-insensitive), `dangerouslySetInnerHTML`, `style`, `srcdoc`, `innerHTML`,
  `formaction`, and a spread `{...x}` (name `...`). `ref`, `key`, `className`, `id` are ignored silently.
- `href`/`src`: control characters and white space are removed first; kept only if `^https?://`, `^mailto:` (href
  only), or a relative path (no `:` before the first `/`, not starting with `//` or `\`). `javascript:`, `data:`,
  `vbscript:`, `file:`, `blob:` and every other scheme are refused.
- The builders never use a prop name as a DOM attribute name and never pass a prop to `setAttribute` except
  through `h()` for the fixed names they write themselves.

## 5. Server (S)

- `mdx.parse(text) -> dict`, `mdx.lower(tree) -> {"markdown": str, "notes": list}`, `mdx.mask(text) -> str`
  (same length and line breaks; tags, attribute syntax, comments, ESM lines and expression braces become spaces;
  string values of `title label summary alt` and all child text stay in place), `mdx.to_md(text)` = lower∘parse.
- `wiki.reading_body(page) -> (markdown, notes)`: `held_body(page)` for `.md`; lowered for `.mdx`. Consumers:
  `wiki.index` (`wiki.py:720`: the hash stays the raw file's, the text is the lowered one, doc type `.md`),
  `wiki_share._body` (so share HTML, PDF, HTML and PPT export and peer/hub copies need no other change; the share
  report gains `mdx_notes`: the count by code, shown in the share dialog), `wiki_ai` context reads, `tablewin`.
- `wiki_links`: links, tags, headings, backlinks, graph and search scan `mask(body)` for `.mdx`. Positions are
  source positions, so `retarget` on rename/move rewrites `.mdx` sources exactly as it does `.md`. Links written
  as **props** (`<Card href="../a.md">`) are not tracked or rewritten in v1 (said in the guide).
- `wiki_assets`: both page scans take `.mdx` (§2). They scan bytes for stored names, so `<Image src>` counts.
- Citation line numbers of an `.mdx` page refer to the lowered text (open question Q1).
- **Routes** (`web_wiki_tree.py`, style of `tree/rename`: `gated`, `dry`, `sha`):
  - `POST {base}/wiki/tree/note` gains optional `type: "md" | "mdx"` (default `md`). Body of a new `.mdx` is the
    same `# title` text. Reply `{path}` 201.
  - `POST {base}/wiki/tree/convert` `{path, to: "md" | "mdx", sha, dry?: bool, links?: bool}` →
    `{path, notes, escaped, links, text?}`. `dry: true` writes nothing and returns `text` (the body that would be
    written) for the confirm dialog. Errors: 409 `stale`, 409 `exists` (D2), 400 `reserved` (D3), 400 `same`
    (already that type), the usual 404. The old text is kept as a version (`wiki_history.keep`, why `convert`);
    drafts, comments, pins follow (`wiki_fs.follow`); relative links to the page are retargeted as on a rename;
    `web_wiki_ai.retarget` is called.
    - **`md → mdx`**: rename, plus a `\` before every `<` that would open an element, every `{` that would open an
      expression or comment (outside fences and code spans), so the page reads the same afterwards.
      `escaped` is the count. A line that would become ESM gets no escape (there is none in Markdown): it is
      listed in `notes` (`esm`) for the dialog. Test: `to_md(converted) ` renders as the original.
    - **`mdx → md`**: the body becomes `lower(parse(body)).markdown`; `notes` go to the dialog. A parse error
      converts as plain Markdown (D9) and says so.
- `wiki_fs.new_page(..., ext=".md")`; `web_wiki_ai` start payload gains optional `type`. AI prompts (`wiki_ai.py`):
  when the page is `.mdx`, one added paragraph: keep JSX tags, `import`/`export` lines and `{…}` as they are; the
  usable components are the list of §4.1; never add a component outside it. A new note is `.mdx` only when asked.
- Nothing in `mdx.py` or its callers evaluates, imports, fetches or opens anything named in a note.

## 6. Browser (C)

1. **Tree** (`wikitree.js`): same glyph as a note plus a text badge `MDX` (class, not colour alone);
   `aria-label` gains `MDX 노트`. Type from the listing's `type`.
2. **New note** dialog: a `형식` choice `마크다운` / `MDX` (radio, default 마크다운; hidden when the folder is a built
   one). The quick-create paths (`wiki.js:879`, upload-HTML note) stay Markdown.
3. **View** (`static/mdxview.js`, new; imports `mdx.js`, `markdown.js`, `ui.js`): `renderMdx(text, ctx) -> Node`
   used by `wiki.js renderText` when the page is `.mdx` (the read view and the editor's preview). Markdown runs:
   `markdown.parse(run.text, {wiki: true})`, `shiftLines` by the run's line, `markdown.render(…, ctx)`. A run
   longer than `WHOLE` goes through `partsOf`. Above the page: one quiet line when there are notes
   (`MDX 알림 3건`, opens the list). On an error: a notice with the line, the page drawn as plain Markdown, and the
   button `마크다운으로 보기` toggles between that and the raw source in a code box.
4. **Editor**: source only (D10); the block-view switch is hidden for `.mdx` with the tip
   `MDX 노트는 원문으로 편집합니다`. Highlighting: the textarea has none today; for `.mdx` a backdrop layer
   (`<pre aria-hidden>` under a transparent textarea, same font and wrap, scroll kept in step) coloured from
   `mdx.tokens(text) -> [{from, to, kind}]` with kinds `tag attr string expr comment esm fence` as classes.
   Off above 200,000 characters and while an IME composition is open. Front matter is not in the editor (it is the
   정보 panel), so there is nothing to colour there; said in the guide.
5. **Toolbar** `컴포넌트 넣기` (`.mdx` only; it falls into `도구 더 보기` when the row is full): a menu inserting
   snippets through the editor's `apply(op)` — Callout, Tabs, Details, Steps, Card, Table(csv), Chart(csv),
   Timeline, Kanban, Mermaid, Image. Snippets live in `mdx.js` (`SNIPPETS`) and are corpus cases.
6. **Convert**: in the page menu `MDX로 바꾸기` / `마크다운으로 바꾸기`. Always a dry run first, then a dialog:
   md→mdx `기호 N곳 앞에 \ 를 붙입니다`; mdx→md the note list and `MDX 컴포넌트는 일반 마크다운으로 바뀌며 되돌리려면
   이전 버전에서 복원합니다`. Refused while the page has unsaved text (as rename).
7. Every (a) row of §2 in `static/`; addresses carry the extension.

## 7. Security

- Server: lowers only. Share/export HTML still passes `wiki_share._Allowed` and carries its CSP; a test builds the
  share file of every XSS corpus case and asserts no `<script`, no `on*=` attribute, no `javascript:`.
- Browser: `mdx.js` is pure; `mdxview.js` creates elements only with `h()` and fixed tag names; text is text
  nodes; no prop becomes an attribute name; URLs pass §4.3 **and** the existing `SAFE_URL`/`resolvePage` checks.
- Grep tests: `mdx.py` has none of `eval(`, `exec(`, `compile(`, `__import__`, `importlib`, `ast.`, `yaml`,
  `json.loads`, `subprocess`, `open(`; `mdx.js`/`mdxview.js` none of `eval`, `Function(`, `innerHTML`,
  `outerHTML`, `insertAdjacentHTML`, `document.write`, `setAttribute("on`, `import(`.
- Sanitising happens on both sides independently (the browser never trusts a server tree; there is no tree on
  the wire at all).
- Docs: there is no `SECURITY.md`; the security pages are `docs/guide/보안과-개인정보.md` and
  `docs/wiki/보안과-개인정보.md`. S adds a section `MDX 노트` to both (never executed, imports not loaded, what is
  refused, what a shared file contains) and a paragraph to `docs/guide/위키.md` listing the components and the
  "not supported" list of §0.

## 8. Tests

- **Corpus** (`tests/mdx_corpus/*.json`, §9.3), run by `tests/test_mdx.py` (Python) and
  `tests/test_static_mdx.py` (jsc `-m`, as `tests/test_treefold.py`: the cases are embedded in the probe).
  Categories: docs-style pages (Docusaurus/Nextra-like), nested JSX, fragments, self-closing, attribute
  expressions and constants, comments (both kinds), fences and code spans holding JSX, tables, footnotes, wiki
  links/tags/callouts inside children, Korean and other Unicode (NFC/NFD, emoji, full-width `＜`), CRLF input,
  every component of §4.1 with every data form, every snippet of the toolbar, every error code.
- **XSS / execution corpus** (`s_attack.json`): `<script>`, `<img onerror>`, `onClick={…}`, `javascript:` with
  tabs/newlines/entities/mixed case, `data:text/html`, `dangerouslySetInnerHTML`, `{alert(1)}`,
  `{constructor.constructor("…")()}`, `{require("fs")}`, `{process.env}`, `export const x = fetch(…)`, `import`
  of a URL, template `${}`, prototype keys (`__proto__`, `constructor`) as object keys and constant names, spread.
  Expected: text or code, a note, nothing run. The JS probe sets traps (`globalThis.alert`, `fetch`, `require`
  throw and count) and asserts zero calls.
- **Pathological**: 100,000 `<A>` openers, 1 MB of `{`, of `<`, of backticks, an unclosed attribute, 10,000
  nested fragments, a 1 MB attribute; each finishes under 2 s on both sides with an error or a result. Random
  fuzz (seeded, 2,000 inputs from a JSX-ish alphabet): never throws, `lower` output parses as Markdown, Python
  and JS agree on `lowered`.
- **Round trip**: save → read gives the same body for every corpus source (through `saved_body`); rename, move,
  duplicate, trash → restore keep bytes and extension; `md → mdx → md` of each Markdown fixture renders the same.
- **Each (a) site** of §2 has a test with an `.mdx` page (listing, find with and without extension, D2 collisions
  in create/rename/move/restore/convert, D3 refusals, backlinks, retarget, search excerpt positions, unused-picture
  sweep keeps an `<Image>` picture, draft sweep, index text has no tag noise, share/PDF build).
- **Browser check** (by hand, listed in the PR): tree badge, new MDX note, each component, tabs by keyboard,
  parse-error page, highlight with Korean IME, convert both ways, print, phone width, dark.

## 9. Contract between S and C

### 9.1 Files (no file is edited by both)
- **S**: `askdb/mdx.py` (new), every `.py` of §2, `web_wiki_tree.py`, `wiki_share.py`, `wiki_ai.py`,
  `tests/test_mdx.py` and the other Python tests, `tests/mdx_corpus/s_*.json`, the docs of §7.
- **C**: `askdb/static/mdx.js`, `mdxview.js`, `wikipath.js` (new), every `.js` of §2, CSS,
  `tests/test_static_mdx.py`, `tests/mdx_corpus/c_*.json`.
- Both runners run **all** corpus files. A disagreement is settled by this document (then by the lead), never by
  editing the other side's file.

### 9.2 Tree (what `parse` returns; plain JSON)
```
root     {type:"root", children:[Node], consts:{NAME: Value}, error: null | {code, line, message}}
md       {type:"md", line, end, text}            Markdown lines, inline JSX already lowered (D7), dedented
element  {type:"element", line, end, name, known: bool, props:{name: Value}, refused:[name], children:[Node]}
fragment {type:"fragment", line, end, children}
expr     {type:"expr", line, end, value: Value}   a block-level {…}
comment  {type:"comment", line, end}
esm      {type:"esm", line, end, kind:"import"|"export", name: string|null, text}
fence    {type:"fence", line, end, lang, text}    only as a direct child of an element (data, diagram source);
                                                  elsewhere a fence is part of an md run
Value    string | true | false | null | [Value] | {key: Value} | {"$n": "source"} | {"$code": "source"}
```
`line`/`end` are 1-based lines of the body. With `error` set, `children` is `[]`. `lower` of such a tree returns
the body unchanged as `markdown` and one `parse_error` note, so `parse` keeps the body in `root.source` only then.
Object keys keep source order; a repeated key keeps the last value; keys `__proto__`, `constructor`, `prototype`
are ordinary data on the Python side and are stored in a `Map`-backed/null-prototype object on the JS side.

### 9.3 Corpus file
A JSON array of cases: `{"name": str, "source": str, "lowered": str, "notes": [{code, line, name?}],
"tree"?: root, "error"?: code, "tokens"?: [[from, to, kind]], "why"?: str}`. `lowered` and `notes` are compared
exactly; `tree` when present (deep equality after JSON parsing); `error` instead of `tree` for failures;
`tokens` only by the JS runner. Sources hold `\n` only unless the case is about CRLF.

### 9.4 Wire
- Listing rows (`GET {base}/wiki` pages) and `GET …/wiki/pages/{rel}`: add `type: "md" | "mdx"`. Trash rows: `type`.
- `rel` in every address and payload carries the real extension. A `rel` without one means `.md`, then `.mdx`.
- `POST …/wiki/tree/note` `{folder, title, template?, type?}`; `POST …/wiki/tree/convert` as §5.
- `GET …/wiki/pages/{rel}` of an `.mdx` returns the **source** body as today's `text`; no tree and no lowered
  text travel. Share preview/report: `mdx_notes: {code: count}`.
- Error codes new to the client: `reserved` (D3 text), `same`.

### 9.5 Order of work
1. Both: `parse`/`lower` against a first corpus of 30 cases that S writes from §3–§4 on day one.
2. S: §1–§2 Python sites, routes, share/index. C: `wikipath.js`, §2 JS sites, tree badge, new-note choice (needs
   only `type` on the wire; C may stub it from the extension until S lands).
3. C: view, editor backdrop, toolbar, convert dialogs. S: attack and pathological suites, docs.

## 10. Open questions for the lead

- **Q1** Citation lines of `.mdx` pages point into the lowered text, not the file. Acceptable for v1, or should
  the index take `mask()` (line-faithful, slightly noisier, loses `data` props)? Recommended: keep lowered.
- **Q2** D3 keeps `.mdx` out of the four built folders. Lifting it means `wiki_build` must match by stem.
- **Q3** D10: the block view is off for `.mdx`. A later step can add "a JSX element is one opaque block".
- **Q4** `Badge` and other inline components are never drawn natively (D7). Changing that needs an inline hook
  in `markdown.js`.

## 11. Implementation notes (P)

Both `askdb/mdx.py` and `askdb/static/mdx.js` follow these; the corpus pins them.

- **Front matter** (no YAML reader): a leading `---` block is skipped when a later `---` line closes it and every line between is blank, a `#` comment, an indented or `- ` line, or `key: value` with a key without spaces (at least one key). Lines are counted in the body after it.
- **Input**: `\r\n` and lone `\r` become `\n` before parsing (`mask` and `tokens` work on the text as given and treat `\r` as white space). Tokens are indices of the language's own string (JS: UTF-16); `mask` keeps each language's own length.
- **`parse` result extras**: `md` nodes may carry `notes` (the notes raised by inline JSX and `{expr}` inside that run, in order); `element` nodes of an unknown component and of `Table Chart Kanban Timeline` carry `src` (their source text, for the `mdx` fence of `bad_data`/unknown). A block whose open and close tags stand on one line and are followed by text on that line (`<Badge>New</Badge> feature`) is lowered inline (D7) and is not in the tree.
- **Constants** are visible after their `export const NAME = <literal>` line only. A statement ends at the first line where brackets balance, a blank line or 200 lines. `export default/function/class NAME` and `import` give no constant. Only `import|export` followed by the shapes of 3.2 and a word boundary start an ESM line.
- **Blocks**: a block element needs the tag first on its line (up to 3 spaces at the root; any indentation inside an element); the same position right after an open/close tag counts. Fences inside an element become `fence` nodes; at the root they stay in the Markdown run. Runs are dedented by their common indent (a run that starts after `>` on the open line is lstripped and left out of that count).
- **Expressions**: braces are matched in one pass over the paragraph (up to a blank line or a fence line), ignoring `\{ \}` and braces inside code spans. `{{` runs are text (pairs from the left). An inline `{…}` must close on its line; a block one (alone on its line) may span lines. Empty `{}` and `{/* */}` are comments. A value that is not a string or number becomes `{"$code": source}` already in `expr` nodes and notes.
- **Tags**: `<Name` at the very end of the text is `unclosed`. A malformed attribute (`<Foo "x">`, `a=b`) makes the `<` plain text. `<br>` is void; `</br>` is dropped. A spread or `{x}` attribute is refused as `...`. Lower-case names outside the list are text.
- **URLs**: `href`/`src` also refuse `&#`, `&colon;`, `&tab;`, `&newline;`, a start of `//`, `/\`, `\`, and a non-string value. A kept URL that holds white space, a control character or `()<>\` is not written as a link (`unsafe_prop` note; `Image` becomes `[그림: alt]`).
- **Lowering details**: `Details` takes the text of a `summary` child through `esc`; `Step` without a title is `단계 n`; `Chart` rows of `x`/`series` have an empty first head cell; csv in `Timeline` skips its head row and reads columns by position; an unknown inline component is `` `<Name>` `` + kids + `` `</Name>` ``, or `` `<Name/>` `` without kids. `\<` `\{` `\}` in prose are written back as `<` `{` `}` (kept as `\<` before `http://`, `https://`, `mailto:`, and `\{` before another `{`), so `escape_for_mdx` followed by `to_md` returns the original Markdown.
- **`escape_for_mdx`** marks `<` where a tag, closing tag, fragment or `<!--` would be read, `{/*` and every `{` that would open an expression, plus the `}` it pairs with (so the remaining braces match as before). Fences and code spans are left alone. A line that would read as ESM cannot be escaped; the dialog lists it from `to_md(escaped).notes`.
- **`NOTE_WORDS`** use the placeholders `%name%`, `%line%`, `%detail%`. The `expr` detail is the source cut at 60 characters; `parse_error` notes carry `detail` = the error code. `unsafe_prop` notes carry the refused prop as `name`.
- **`SNIPPETS`** keys: `Callout Tabs Details Steps Card Table Chart Timeline Kanban Mermaid Image` (`Table` and `Chart` are the csv forms). `ERROR_WORDS` (error code to Korean text) is exported beside `NOTE_WORDS`.
- **Check in tests**: `mdx.py` may use `re.compile` (the grep test forbids the built-in `compile(` only) and imports only `re` and `bisect`.

## 12. Lead's changes after review

- A parse error shows the **source first** with the line; `마크다운으로 보기` switches to plain Markdown (owner's rule).
- The view keeps the editor's line numbers for `.mdx`: the dropped title heading becomes blank lines (`wiki.js pageText`).
- The share dialog counts notes by code and leaves out the per-note parts (`%name%`, `{%detail%}`, the line).
- `dash_fs._wiki_text` (dashboard wiki card) shows the lowered text of an `.mdx` page.
- Q1–Q4: index takes lowered text; built-folder ban kept; opaque-block editing and native inline components are later work.
