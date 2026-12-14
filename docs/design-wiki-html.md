# Design: an uploaded HTML file in the wiki, shown as a static page

Status: design only, one implementation pass. Code read at `wiki-blocks` (a458ab6 + working tree).
Scope approved by the user: upload an HTML file, see it rendered; STATIC only (no script, no outside
request), isolated from the app.

Things marked **[verify]** I did not run in a browser; the implementer must confirm them with the
tests in §13 before relying on them.

---

## 0. What the implementation changed (2026-12-13; code wins where this differs from below)

- **E7 failed as designed.** In Chromium, `frame-src 'self'` does refuse the navigation of a link activated by
  keyboard, but the browser still opens a TCP connection to the other host first, and Cmd/Ctrl+click and middle
  click open a new tab there (neither `sandbox` nor `frame-src` covers that). So `defuse` also breaks, with a soft
  hyphen, every `href` that is not `#…` or an inline raster image, every `src`/`poster`/`background`/`data` that is
  not `data:`, and always `srcset`, `imagesrcset`, `srcdoc`, `attributeName`, `ping`, `action`, `formaction`;
  `<base` is defused with `<link` and `<meta` (§4.2, §9). Links therefore look like plain text, and there is no
  blocked page to recover from.
- The download sends `Content-Disposition: attachment` without a file name, so that the link's `download` names the
  file after the note (§4.1).
- CSS `zoom` reaches into the frame in Chromium: the transform fallback of §8 is not built.
- The empty wiki also has "HTML 파일 올리기" (§7.2): without it the first document could not be uploaded.
- A model's proposal also loses any new `<hash>.html` name, in code or out of it (§11).
- Review (2026-12-13): a value is kept as `#…`/`data:` only after HTML's own white space (tab, LF, FF, CR, space).
  With `\s`, `href="　#x"` was kept, and the browser follows it as a path (a same-origin request, refused by
  `Guard`). The kept-value pattern also has a single white-space run on each side of the quote: two adjacent runs
  made one long run of spaces after `src=` quadratic to serve (100 000 spaces: 20 s).

## 1. Decisions in one screen

| # | Decision |
|---|---|
| D1 | The HTML file is a **stored attachment**, kept beside the pictures: `wiki/assets/<sha256[:20]>.html`. It is not a new kind of tree entry. |
| D2 | It is shown by a **note that embeds it**, written with the picture syntax: `![제목](../assets/<name>.html)`. "Upload an HTML file" = store the file + make a note whose body is that one line. |
| D3 | Because of D1+D2, tree, rename, move, duplicate, delete, trash, restore, drafts, backup, export, data-folder move and wikilinks need **no new mechanism**; only the picture store learns a second file kind. Nothing is written to askdb.db or the warehouse for this feature. |
| D4 | Served from the existing route `GET …/wiki/assets/{name}` with its own response headers: `Content-Type: text/html; charset=utf-8`, `nosniff`, and a CSP with `default-src 'none'` + `sandbox`. Framed with `<iframe sandbox="">`. Authorised by the session cookie that is already there; **no token or ticket in any URL**. |
| D5 | **`frame-src` does not change**: it is already `'self'` (the chat HTML preview uses it). `'self'` is in fact the control that stops a click inside the frame from reaching another site (§4.3). |
| D6 | Safety never depends on what the upload check let through. The stored bytes are treated as hostile every time they are served (a restored backup or a hand-copied file gets the same treatment). |
| D7 | Two small serve-time rewrites, for what CSP does not cover: `<link` and `<meta` are defused (DNS prefetch / preconnect; refresh), and a trailer style switches off pointer clicks on links that are not `#fragment`. |
| D8 | Encoding is settled at upload: detected (BOM, declared charset, UTF-8, CP949), **transcoded to UTF-8**, stored as UTF-8. The header says `charset=utf-8`, which outranks any `<meta charset>` left in the file. |
| D9 | Single file only. Pictures, fonts and styles must be inside the file (`data:` / `<style>`). The UI says so, and the upload reply counts what will not show. |
| D10 | Limit 20 MB per file; shares the picture store's quota (500 MB, 5000 files). |
| D11 | Zoom: the frame follows the wiki zoom. Ctrl+wheel over the frame is caught by a shield that is raised while Ctrl/⌘ is held. One case is **not solved** and is stated in the UI: after the person clicks inside the framed page, a Ctrl pressed afterwards is not seen by askdb; the −/+ buttons on the card always work. |
| D12 | Search and AI evidence: **not in this pass.** The note's own text is indexed as today; the HTML's text is not. The UI says so. |
| D13 | No "새 창에서 보기" for a wiki HTML file. The route answers only a frame request (§4.4). A separate "내려받기" gives the stored file back as a download. |

---

## 2. Threat model

The file is untrusted: written by anyone, saved from any site, possibly made to attack this app.
What it must not be able to do:

- T1 run code in the app's origin (`http://127.0.0.1:<port>`) or at all;
- T2 read the session (cookie `askdb_<port>`, the token) or any app data;
- T3 make the app or the browser send a request anywhere outside (tracking, exfiltration, DNS);
- T4 make a request to askdb's own API that changes or reads something;
- T5 take over the window (navigate the top page, open windows, start downloads);
- T6 pass itself off as askdb UI beyond its own box.

Not defended: a file that makes the renderer slow or hang (huge tables, pathological CSS). It is the
person's own upload, loaded lazily, and the app recovers by reload. Stated, not solved.

### 2.1 Vector by vector

| Vector | What stops it |
|---|---|
| `<script>`, `on*=` handlers, `javascript:` URLs | iframe `sandbox=""` (no `allow-scripts`) **and** response CSP `sandbox` + `default-src 'none'` (no `script-src`). Either alone is enough; the response CSP also holds when the URL is opened without our frame. |
| Reading cookie / storage / the parent DOM | Opaque origin (no `allow-same-origin`, in both the attribute and the CSP). Cookie is `HttpOnly`. No script anyway. |
| `<meta http-equiv=refresh>` | Sandbox without `allow-scripts` sets the "automatic features" flag, which blocks meta refresh. Belt: `<meta` is defused at serve time (D7). |
| `<meta http-equiv=Content-Security-Policy>` | Can only add restrictions. Defused anyway. |
| `<form>` | Sandbox without `allow-forms`; CSP `form-action 'none'`. |
| Links, `target=_blank`, `target=_top`, `<base target>` | No `allow-popups`, no `allow-top-navigation`: only the frame itself can navigate. A navigation of the frame is checked against **the app page's** `frame-src 'self'`: another site is refused before a request is made (§4.3) **[verify]**. `<base href>`: `base-uri 'none'`. Mouse clicks on non-fragment links are also switched off by the trailer style (comfort, not the control: a hostile sheet can out-rank it). |
| Link to askdb's own API (`/api/...`) from inside the frame | The request is initiated by an opaque origin: `Sec-Fetch-Site: cross-site` → `Guard` answers 403; and the `SameSite=Strict` cookie is not sent → 401 without it. Only GET is possible (no forms, no script), and the reply cannot be read by the file. |
| CSS `url()`, `@import`, `@font-face`, `image-set()`, `cursor:url()` | `style-src 'unsafe-inline'` allows inline sheets only (`@import` of a URL is a non-inline style load → refused); `img-src data:`; `font-src data:`; everything else falls to `default-src 'none'`. CSS attribute-selector exfiltration needs a fetch, and there is none to make. |
| `<img src=http…>`, `srcset`, `<video poster>`, `<input type=image>`, `background=` | `img-src data:` only. Media: none (`media-src` falls to `'none'`). |
| `<iframe>`, `<frame>`, `<object>`, `<embed>`, `<portal>` | `default-src 'none'` (frame-src, object-src, child-src fall back to it). `data:` frames included. |
| `<a ping>`, beacons, EventSource, fetch | `connect-src` → `'none'`; no script. |
| `<link rel=stylesheet / icon / prefetch / prerender / modulepreload / manifest>` | CSP (`style-src`, `img-src`, `default-src`, `manifest-src` fallback). Defused anyway. |
| `<link rel=dns-prefetch>`, `rel=preconnect` | **Not reliably covered by CSP.** Closed by defusing every `<link` at serve time (D7) and `X-DNS-Prefetch-Control: off` on the response. What could have leaked is only "this file was opened" plus a host name fixed by the author (no data: nothing in the file can compute), but the user's rule is "no external requests", so it is closed. |
| Inline `<svg>` | `<script>`/handlers: sandbox. `<image href>`: `img-src`. `<use href=external>`: `default-src`. `<a>`: a frame navigation (above). `<foreignObject>`: ordinary HTML under the same policy. `<animate>`/`<set>`: harmless without script or fetch. |
| SVG as `data:` image | Images run SVG in the restricted image mode: no script, no fetch. |
| Token in the URL / Referer | The file's URL is `/api/projects/<id>/wiki/assets/<hash>.html`: no token, no ticket (the token is only ever in the first `/?token=` or `?ticket=` address and then in the cookie). `Referrer-Policy: no-referrer` on the file's response and on the app; the frame also carries `referrerpolicy="no-referrer"`. And nothing is requested that could carry a referrer. |
| Typing or pasting the file's URL into the address bar; bookmark; a link from another site | `Guard` already refuses `Sec-Fetch-Site: none` (anything but `GET /`) and cross-site. In addition the route itself answers only `Sec-Fetch-Dest: iframe` (§4.4). If an old browser sends neither header, the file is still served under `sandbox` + `default-src 'none'`: static. |
| Content sniffing / wrong type | Explicit `Content-Type: text/html; charset=utf-8`, `X-Content-Type-Options: nosniff`. UTF-8 is fixed by the header, so no charset trick (UTF-7, a lying `<meta>`) changes how the defused bytes are read. |
| Being framed elsewhere | `frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN`, `Cross-Origin-Resource-Policy: same-origin`. |
| Download / print dialogs / fullscreen / pointer lock / autofocus | Sandbox: no `allow-downloads`, `allow-modals`, `allow-pointer-lock`; autofocus is an automatic feature. |
| Fake askdb UI inside the box (T6) | Cannot be prevented inside its own rectangle; the card around it has a fixed header ("올린 HTML 문서 · 스크립트와 외부 자원은 차단됩니다") drawn by the app, in the full-size view too. The file cannot submit or navigate, so a fake form collects nothing. |
| A tampered file placed in `wiki/assets/` by a restore or by hand | D6: same headers, same serve-time defusing, name must match the listing and `[0-9a-f]{20}\.html`, real file, size cap. |

---

## 3. Storage

- Folder: `wiki/assets/` (already reserved, already hidden from the tree, already in backups).
- Name: `<first 20 hex of sha256(stored bytes)>.html`. Stored bytes = the upload transcoded to
  UTF-8 (§6), otherwise untouched. Same content → same name → stored once.
- `wiki_assets.py` gets a second kind next to pictures:
  - `DOC = re.compile(r"[0-9a-f]{20}\.html")`, `MAX_DOC = 20_000_000`.
  - A shared `STORED` test (`NAME` or `DOC`) used by `_entries`, `usage`, `unused`,
    `unused_summary`, and by `wiki_fs.sweep` / `restore_images`. `NAME` itself stays pictures-only
    (callers that mean "a picture" keep meaning it).
  - `store_doc(project, data) -> {"name","bytes","encoding","note","outside"}` and
    `opened_doc(project, name) -> bytes` (name compared with the listing only, real file,
    `<= MAX_DOC * 2` on disk since CP949 → UTF-8 can grow; decoded `utf-8, "replace"` on the way out).
  - Quota: the same `MAX_TOTAL` / `MAX_FILES`. Messages that say "그림" where both kinds are meant
    become "그림·HTML" (`FULL`, the sweep item's title "쓰지 않는 그림·HTML N개", the trash dialog's
    unused line).
- No row anywhere else. No file name is kept (the note's title carries it).

### 3.1 What the upload accepts

After decoding (§6): no NUL characters; not a picture/zip/PDF by magic (`uploads.media_matches`
and friends); contains at least one `<` followed by a letter or `!` in the first 64 KB. Otherwise
`415 not_html` "HTML 파일(.html, .htm)만 올릴 수 있습니다." Over the limit: `413 too_large`
"HTML 파일이 너무 큽니다 (20 MB까지)." These checks are for the person's benefit (a clear message),
not for safety (D6).

`outside` in the reply: a rough count of references that will not show, by regex over the text:
`(?:src|poster|background)\s*=\s*["']?(?!data:|#|["'])` and `<link[^>]*stylesheet`, capped at 999.

---

## 4. Serving and authorisation

### 4.1 Routes

| Method | Path | Body | Reply |
|---|---|---|---|
| POST | `{base}/wiki/html` | octets (`application/octet-stream`, exactly, as for pictures), ≤ `MAX_DOC + 1` (new `BODY_RULES` line, placed before the `wiki/assets` line if that pattern is a prefix match) | 201 `{"name","bytes","encoding","note","outside"}`. Lock only, outside `hub.edit`, like a picture. |
| GET | `{base}/wiki/assets/{name}` | – | existing route; when `name` matches `DOC`, the HTML answer below. Pictures unchanged. |
| GET | `{base}/wiki/assets/{name}/file` | – | the stored bytes as a download: `Content-Type: application/octet-stream`, `Content-Disposition: attachment; filename="<name>"`, `nosniff`, CSP `default-src 'none'; sandbox`. The client link carries `download="<title>.html"`. |
| POST | `{base}/wiki/tree/note` | existing JSON + optional `"html": "<name>"` | The new note's body is `# <title>\n\n![<title>](<relative path>)\n`. `name` must be a stored doc (else 404). |

### 4.2 The HTML answer

Body = `defuse(stored text)` + trailer, encoded UTF-8.

- `defuse`: `re.sub(r"(?i)<(link|meta)(?=[\s/>])", r"<x-\1", text)`. It is a blunt textual rule on
  purpose: an element named `link` or `meta` can only come from the literal characters `<link` /
  `<meta` (tag names are not entity-decoded, the encoding is fixed), so after the rule none can
  exist, whatever state a parser is in. Cost: the rare page that shows a raw `<link` inside
  `<textarea>`/`<xmp>` text gets `<x-link` there. Accepted.
- Trailer: `<style>a:not([href^="#"]),area{pointer-events:none!important;cursor:default!important}</style>`
  (in-page anchors keep working; a table of contents is the common case).
- If the text has no `<html` / `<!doctype`, prefix `<!doctype html>` (as `preview_page` does).

Headers (a new `DOC` pattern and `DOC_HEADERS` in `web.py`, applied in `Guard.send_with_headers`
on status 200 exactly as `PREVIEW_HEADERS` is):

```
Content-Type: text/html; charset=utf-8
Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:;
                         form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox
X-Frame-Options: SAMEORIGIN
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
X-DNS-Prefetch-Control: off
Cross-Origin-Resource-Policy: same-origin
Content-Disposition: inline
Cache-Control: no-store
```

`no-store` (the `/api/` default), not the pictures' `immutable`: the body depends on the serve-time
rules, which may be tightened by a later version. A local read of ≤ 20 MB is cheap.

Note that `wiki_assets.SERVE_HEADERS` (pictures) must **not** be applied to a doc: the `ASSET`
pattern in `web.py` stays pictures-only and `picture()` must choose its headers by kind.

### 4.3 Authorisation, and why `frame-src 'self'` is the right setting

- The frame's `src` is same-origin with the app page, and the app page starts the navigation, so
  the browser sends the `SameSite=Strict` session cookie and `Sec-Fetch-Site: same-origin`.
  `Guard` passes it as it passes the chat preview today (`ask.js` `previewCard`). Nothing new is
  needed, and nothing secret is in the URL.
- The framed document has an opaque origin. Anything *it* starts (a link the person activates) is
  cross-site to the app: no cookie, `Sec-Fetch-Site: cross-site`, 403 from `Guard`.
- The app page's CSP keeps `frame-src 'self'`. `frame-src` is evaluated by the **embedding** page
  for every navigation of the nested frame, also those begun inside it. So a link to
  `https://other.example/` activated by keyboard (the trailer style only stops the mouse) is refused
  by the browser before any request leaves; the frame shows the browser's blocked page and the
  card's "다시 불러오기" brings the document back. **[verify, test E7]** If a browser is found that
  does not apply `frame-src` to child-initiated navigation, the fallback is to tighten `defuse` to
  also rewrite `href=` on `<a>`/`<area>` that is not `#…`; do not ship without one of the two.
- Why `'self'` is safe to keep: every same-origin response carries `X-Frame-Options: DENY` and
  `frame-ancestors 'none'` except the two families that replace them (`PREVIEW`, `DOC`), and both
  of those are `sandbox` + `default-src 'none'`. So the only things the app can frame are inert
  documents. `test_frames_are_always_sandboxed` already forces `sandbox: ""` on every frame the
  scripts make.

### 4.4 Direct navigation

`picture()` for a doc name: if `Sec-Fetch-Dest` is present and is not `iframe`, answer
`403 {"code":"frame_only","error":"위키 화면 안에서만 볼 수 있습니다."}`. (The `/file` download route
accepts `empty`/`document`.) With the header absent the document is served; it is static by its own
CSP wherever it is shown. This is why there is no "새 창에서 보기": in a top-level tab there is no
parent `frame-src`, and a clicked link would leave for another site.

---

## 5. Relative assets

Not supported, on purpose: one file. What shows: text, tables, inline `<style>` and `style=`,
`data:` images (PNG/JPG/GIF/WebP/SVG), `data:` fonts, inline SVG. What does not: scripts, anything
fetched (http(s), relative paths such as a browser's "웹페이지, 전체" `_files` folder), audio/video,
frames, forms' submission.

UI copy:
- Under the file picker / in the upload toast when `outside > 0`:
  "따로 저장된 그림·글꼴·스타일 {n}개는 보이지 않습니다. 파일 하나에 모두 들어 있는 HTML만 그대로 보입니다."
- Card header, always: "올린 HTML 문서 · 스크립트와 외부 자원은 차단됩니다".
- `.mht/.mhtml` are refused with the ordinary `not_html` message plus
  " (MHT 파일은 지원하지 않습니다.)".

---

## 6. Encodings

In `wiki_assets.decode_doc(data) -> (text, encoding, note)`:

1. BOM: UTF-8, UTF-16 LE/BE → that codec.
2. Declared: `charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]{1,40})` in the first 4096 bytes (covers
   `<meta charset>` and `http-equiv` forms). Allowed labels → Python codec:
   `utf-8/utf8` → utf-8; `euc-kr, cp949, ms949, windows-949, x-windows-949, ks_c_5601-1987,
   ks_c_5601-1989, ksc5601, ksc_5601, korean, iso-ir-149` → **cp949** (the superset; EUC-KR files
   decode the same); `windows-1252, iso-8859-1, latin1, us-ascii` → cp1252; `shift_jis, euc-jp,
   gbk, gb2312, gb18030, big5` → the same-named codecs. Strict decode; on failure go on.
3. `utf-8` strict. 4. `cp949` strict (the rule `ingest.py` already uses for text).
5. `utf-8` with replacement, `note = "인코딩을 알 수 없어 일부 글자가 깨질 수 있습니다"`.

Result is stored as UTF-8 without BOM (U+0000 refused, other characters untouched, line ends
untouched). The reply's `encoding`/`note` let the client toast "EUC-KR(CP949) 파일을 UTF-8로 바꿔
저장했습니다" once, or the note. The leftover `<meta charset=euc-kr>` is harmless twice over: the
HTTP header wins, and `<meta` is defused.

---

## 7. Where it appears

### 7.1 Tree
The embedding note is an ordinary note (kind `note`), so it lists, sorts, pins, filters and links
as any note. `wiki.summary` gains `"html": bool` (the raw page matches
`rb"\]\((?:\.\./){0,4}assets/[0-9a-f]{20}\.html\)"`); the tree draws a different glyph and the
tooltip "HTML 문서가 들어 있는 노트". No other tree change.

### 7.2 Upload entry points
1. Tree header, beside 노트 / 폴더: button "HTML" (glyph upload, `data-key="wk-new-html"`,
   aria-label "HTML 파일 올리기"). Folder context menu: "HTML 파일 올리기". Both open a file picker
   (`accept=".html,.htm,text/html"`, multiple, at most 10). For each file: `POST wiki/html`, then
   `POST tree/note {folder, title: <file name without extension>, html: name}`. The last one made
   is opened. Folder rules are those of a new note (default folder 노트; system kind folders as
   `new_note` already decides).
2. Editor: the existing drop / paste-of-files / picker path (`takeFiles` in `wikiedit.js`) accepts
   `.html/.htm` as well; it uploads to `wiki/html` and inserts `![파일 이름](<path>)` on a line of
   its own, with the same placeholder-then-swap mechanics as a picture. `NOT_IMAGE` there becomes
   "그림(PNG, JPG, GIF, WebP)이나 HTML 파일만 넣을 수 있습니다." Pasted HTML *text* from the clipboard
   is unchanged (plain text / grid as today).
3. Not in this pass: dropping an OS file onto a tree row; the empty-state of a folder gets no extra
   button.

If step 2 of entry point 1 fails after step 1 succeeded, the stored file is simply unused and the
sweep ("쓰지 않는 그림·HTML") offers it after 24 h, as with a picture.

### 7.3 Link and embed from a note
- Embed: `![제목](../assets/<name>.html)`; the alt text is the frame's `title`. A `|300` width is
  ignored for a document.
- Link: `[[노트 제목]]` to the note that holds it, as to any page. A plain `[x](../assets/….html)`
  stays text (the wiki makes links to `.md` pages only); unchanged.

### 7.4 Drawing (wikiview.js `hooks.image`)
`assetName` learns the doc pattern and returns `{name, kind}`; for `kind === "html"` the hook
returns the card instead of `<img>`:

```
div.card.wk-html
  div.wk-html-bar   icon + alt text · "올린 HTML 문서 · 스크립트와 외부 자원은 차단됩니다"
                    [−] 100% [+]   [다시 불러오기] [크게 보기] [내려받기]
  div.wk-html-view  (overflow hidden, resize: vertical)
    iframe  sandbox=""  src=assetUrl(base,name)  title=alt  loading="lazy"  referrerpolicy="no-referrer"
    div.wk-html-shield  (hidden; §8)
```

- Height: 480 px by default, vertical resize (the `.preview-frame` pattern of `chat.css`). When the
  page is nothing but its title and one embed ("HTML 노트"), the view takes the height of the page
  column (`.wk-html.solo`), so the note reads as the web page.
- `iframe{background:#fff;color-scheme:light}`: a document without its own colours stays dark on
  white in the dark theme.
- "크게 보기": a `<dialog>` as `show.js` `zoom()` does, holding the same card (bar kept: T6).
- "내려받기": `<a download="제목.html" href="…/file">`.
- "다시 불러오기": sets the frame's `src` again (after a blocked link or a blocked in-frame page).
- The same card in the editor's live preview and in the block view; the block edits as its
  Markdown line. The markdown renderer puts an image inside a paragraph: when a paragraph holds only
  this embed, draw the card as the block (no `<div>` inside `<p>`); inside a table cell or mid-text
  it falls back to the text "[HTML 문서: 제목]".
- `test_frames_are_always_sandboxed` requires the literal `sandbox: ""`; wiki scripts may not call
  `window.open` (hence `<a download>`, not a window).

---

## 8. Zoom

Fact: wheel, key and pointer events over a cross-origin sandboxed frame are delivered to the frame's
document; the app page never sees them, and the frame has no script to pass them on.

What is done:

1. **The frame follows the wiki zoom.** The Ctrl+wheel zoom for wiki content is being written by
   someone else; read what lands first.
   - If it scales with CSS `zoom` or a transform on an ancestor of the page content: the frame is
     scaled with it; nothing to add **[verify in the desktop window and in Chrome/Edge]**.
   - If it scales type (a font-size / rem variable): the frame does not follow by itself. Then the
     card sets `--wk-z` on `.wk-html-view` through `element.style.setProperty` (CSSOM is allowed by
     the CSP; `app.js` does it for `--panel-w`; no `style:` attribute, per `test_static`), and the
     sheet does `iframe{width:calc(100%/var(--wk-z));height:calc(100%/var(--wk-z));
     transform:scale(var(--wk-z));transform-origin:0 0}`.
   - The card's own − / + / "100%" buttons call the same wiki zoom (one zoom, not two), so they are
     the always-working control.
2. **Ctrl+wheel over the frame: the shield.** `.wk-html-shield` is a transparent box over the
   frame, normally `hidden`. It is shown while Ctrl or ⌘ is down:
   - `keydown` Control/Meta on the app document → show every shield; `keyup`, window `blur`,
     `visibilitychange` → hide;
   - `pointerenter` on `.wk-html-view` with `e.ctrlKey || e.metaKey` → show (covers Ctrl pressed
     before the pointer arrived, and a missed keydown);
   - a `wheel` on the shield without Ctrl/⌘, or any `pointerdown` on it → hide (a stuck shield
     never blocks scrolling or clicking for more than one event).
   The shield is inside the wiki content, so the wheel event bubbles to the wiki zoom listener like
   any other; no second zoom code path.
3. **Not solved, and said:** once the person has clicked inside the framed page (to select or to
   scroll with keys), keyboard focus is in the frame; a Ctrl pressed after that never reaches askdb,
   so Ctrl+wheel does nothing there (in a browser tab, the browser's own page zoom may act
   instead). Trackpad pinch (a synthetic Ctrl+wheel with no key event) over the frame is the same
   case. Tooltip on the zoom buttons: "HTML 문서 안을 클릭한 뒤에는 Ctrl+휠이 듣지 않습니다. 이 버튼을
   쓰거나 문서 밖을 한 번 클릭하세요." Clicking anywhere outside the frame restores it.

Ordinary scrolling, selection and Ctrl+C inside the frame are the browser's and keep working
(that is why the shield is not permanent and the frame is not `inert`).

---

## 9. External links

Inside the frame: mouse clicks on anything but `#fragment` links do nothing (trailer style);
keyboard activation is refused by `frame-src 'self'` and shows the browser's blocked page until
"다시 불러오기". The link's address is not shown or opened by askdb in this pass (askdb cannot read
the framed document, and parsing it server-side to list links is the text-extraction work of §11).
Card footer hint, shown once per card: "문서 안의 링크는 열리지 않습니다."

---

## 10. Rename, move, duplicate, delete, trash, restore

All act on the note; the stored file never moves.

- Rename (title/file): the embed line does not change. Move to another depth: the relative
  `../assets/…` prefix is rewritten by `wiki_links` as for pictures. **[verify]** that
  `wiki_links` collects image sources by "relative path", not by picture extension; if by extension,
  add `.html`. Test W5.
- Duplicate: two notes, one stored file.
- Delete: the note goes to `wiki/.trash/<id>/`; the file stays and is still "mentioned" by the
  trashed page (`_mentions` reads trashed `.md`), so the sweep leaves it. Restore: the note comes
  back and shows the file again.
- Purge of the note, or removing the embed line: the file becomes unused; after 24 h the trash
  dialog's "쓰지 않는 그림·HTML" sweep moves it into the trash as an `images` item; restoring that
  item puts it back (`restore_images` accepts `STORED` names); purging it is the only permanent
  delete.
- Drafts: an unsaved draft that names the file keeps it (existing `_drafts`).

---

## 11. Backups, export, data-folder move, search, AI

- Backup / restore / export: `wiki` is in `backup.TOP_DIRS` and an export option; `wiki/assets/*.html`
  travels as a file. **[verify]** there is no extension allow-list for `wiki/assets` in
  `backup.py`; test B1. A restored file is served under §4 whatever it contains (D6).
- Data-folder move (`move.py`, the folder that holds `askdb.db`): the wiki moves as a tree; this
  feature stores no absolute path and no database row, so nothing else follows. Test B2.
- Repository publish / anything else that copies `wiki/`: the file is copied as it is; no change.
- Search and AI evidence: **not in this pass.** The warehouse (`wiki.load`) indexes the note's
  Markdown, so the title and whatever the person writes around the embed are found; the HTML's
  text is not searched and is not given to the model. Said in the upload toast:
  "HTML 문서의 내용은 아직 검색과 AI 답변에 쓰이지 않습니다. 찾을 말은 노트에 적어 두세요."
  Later pass: extract text with the `HTMLParser` already in `website.py` at upload, keep it beside
  the file (`<name>.txt`), and load it as a second document of source `wiki`; it needs its own
  citation design (line numbers of what?), which is why it is not squeezed in here.
- AI-written pages: `wiki.clean` strips images from model text, so a build can never embed a file.
  Unchanged; test W7 pins it.

---

## 12. Work order (one pass)

Server
1. `wiki_assets.py`: `DOC`, `MAX_DOC`, `STORED`, `decode_doc`, `store_doc`, `opened_doc`, `defuse`,
   `doc_page(text) -> bytes`, `DOC_HEADERS`, `DOWNLOAD_HEADERS`; `_entries`/`usage`/`unused*` over
   `STORED`; wording of `FULL`.
2. `wiki_fs.py`: `sweep` title and name test, `restore_images` name test → `STORED`;
   `new_note(project, folder, title, html=None)`.
3. `wiki.py`: `summary["html"]`.
4. `web_wiki_tree.py`: `POST /wiki/html`; `picture()` branches on kind (headers, `Sec-Fetch-Dest`
   rule); `GET /wiki/assets/{name}/file`; `new_note` passes `html`.
5. `web.py`: `BODY_RULES` line for `/wiki/html`; `DOC` pattern + header replacement in
   `Guard.send_with_headers`; `HEADERS["Content-Security-Policy"]` untouched.
6. `wiki_links.py`: only if **[verify]** in §10 fails.

Client
7. `wikiview.js`: `assetName` kinds; `htmlCard`; shield + zoom wiring; block-level drawing.
8. `wikiedit.js`: `takeFiles` accepts HTML; messages; picker `accept`.
9. `wiki.js` / `wikitree.js`: header button, folder menu item, upload-then-note flow, toasts
   (encoding, outside count, search notice), tree glyph for `html`.
10. `wiki.css`: `.wk-html*` (no `url()`, no `@import`).

Docs
11. Add this design to `docs/` as `design-wiki-html.md`; one paragraph in the README's wiki part.

Do not: add `allow-*` to any sandbox; add a `window.open`; put the token, a ticket or a path in a
URL; change `frame-src`; serve a doc with the pictures' `SERVE_HEADERS`.

---

## 13. Tests

Unit (`tests/test_wiki_assets.py`, `test_wiki_fs.py`)
- A1 `decode_doc`: UTF-8, UTF-8 BOM, UTF-16 LE BOM, EUC-KR with `<meta charset=euc-kr>`, CP949-only
  syllables (e.g. "똠") with no declaration, declared utf-8 but CP949 bytes, undecodable → note.
- A2 `store_doc`: same bytes → same name once; NUL refused; PNG/zip/PDF magic refused; no tag
  refused; 20 MB + 1 refused; quota shared with pictures; `outside` count.
- A3 `defuse`: `<link rel=dns-prefetch>`, `<LINK`, `<meta http-equiv=refresh>`, `<link/>` all gone;
  `<linker>` and `&lt;link` untouched; after `doc_page` no match of `(?i)<(link|meta)[\s/>]`
  (property test over a few hostile samples).
- A4 trailer present; `<!doctype` prefixed when missing.
- A5 `opened_doc`: name not in listing, symlink, oversize, wrong pattern → `NotFound`.
- W1 `new_note(..., html=name)` body; unknown name → 404.
- W2 unused/sweep/restore/purge with an `.html` (recent spared; mentioned by a trashed note kept;
  swept item restores).
- W3 delete note → file stays; restore → embed resolves.
- W5 move note across depths → `../` prefix rewritten for the `.html` source.
- W6 `summary["html"]`. W7 `wiki.clean` removes an `.html` embed from model text.

Web (`tests/test_web.py`)
- E1 `POST /wiki/html`: content type must be octets exactly; size rule; 201 shape.
- E2 `GET` doc: status 200, every header of §4.2 exactly; CSP has `sandbox`, `default-src 'none'`,
  no `script-src`, no `connect-src`, no `allow-`; `X-Frame-Options: SAMEORIGIN`; not the pictures'
  headers; `Cache-Control: no-store`.
- E3 picture responses unchanged (regression).
- E4 no cookie → 401; `Sec-Fetch-Site: cross-site` → 403; `Sec-Fetch-Site: none` → 403;
  `Sec-Fetch-Dest: document` → 403 `frame_only`; `iframe` → 200; absent → 200.
- E5 `/file`: attachment, octet-stream, sandbox CSP.
- E6 the app page's CSP string is byte-for-byte what it was (frame-src `'self'`), and every other
  200 response still has `X-Frame-Options: DENY`.

Static (`tests/test_static.py`)
- S1 existing: frames sandboxed, no `window.open` in wiki scripts, no `style:`; CSS without
  `url(`/`@import`.
- S2 the HTML frame has `referrerpolicy: "no-referrer"` and no `target: "_blank"` link to an asset.
- S3 copy present: the single-file notice, the blocked notice, the zoom tooltip, the search notice.

Backup / move
- B1 backup → restore keeps `wiki/assets/<name>.html` byte-identical; export with wiki ticked holds it.
- B2 data-folder move keeps it and the note still resolves.

Browser, by hand or Playwright, with one hostile fixture (script, `onload`, meta refresh, form,
`<img src=http://127.0.0.1:<trap>/i>`, CSS `@import` and `url()` to the trap, `<link rel=dns-prefetch>`
and `preconnect` to the trap host, `<iframe>`, `<a ping>`, external link, `target=_top` link, link
to `/api/status`, inline SVG with `<image href>` and `<script>`):
- E7 the trap server receives **zero** requests on load; the app's own log shows no request from
  the frame except the document. Tab to the external link + Enter: no request to the trap, frame
  shows a blocked page, "다시 불러오기" restores. (This is the **[verify]** of §4.3.)
- E8 link to `/api/status` from inside: 403/401 in the frame; top page never navigates.
- E9 an EUC-KR sample (Korean table, `data:` image, inline style) reads correctly.
- E10 zoom: Ctrl+wheel over the frame with focus outside zooms the wiki and the frame together;
  buttons work after clicking inside; the shield never stays up after Ctrl is released.
- E11 dark theme: an unstyled document is dark text on white.
