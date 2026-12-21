# Design: dock (several chats and notes side by side)

Branch `dock-panels` (base 0.8.9, `80dbf6f`). Line numbers are of that base.
Owner's request: beside the sidebar, open several chat and note windows in the main body and arrange them
like VS Code panels.

## 0. Decisions in one page

1. **A view instance per GROUP, not per tab.** A group has a tab bar and one body. `ask.js` already switches
   conversations inside one view (`switchTo`, ask.js:443; per-conversation cache `app.tabs.cache(cid)`), so a
   group's chat body is one ask instance that switches as today. One group = today's code path, which is how
   the single-panel experience stays identical. Memory is bounded by the group cap (6), not by open tabs (20).
2. **ask.js becomes a factory (lead's idea: accepted, amended).** Amendments: wrap WITHOUT re-indenting the
   body (diff of ~40 lines, merges with other branches); instances are pooled and never destroyed (no teardown
   code, no listener leaks); four helper singletons must be converted too (models, research, saved, correct);
   app.js gets "slots" so `loadChat`/`syncChat` work for every shown conversation.
3. **wiki.js is NOT made a factory this round (lead's idea: rejected for wiki).** Reasons in 4.4. Instead: the
   one wiki view moves into the dock as the **live note**; every other shown note is a **read-only reader**
   with a 편집 button that makes it the live one. Many notes are open and readable side by side; one is edited
   at a time. Chat beside an editable note (the owner's main case) works fully.
4. **tabs.js becomes the group tab bar** (factory, same trick). `#tabstrip` is group 1's bar; no second
   tab-bar implementation.
5. **Flat DOM.** Groups and splitters are direct children of one root, placed with CSS custom properties from
   pure rectangle maths. Splitting never re-parents a group, so threads keep their scroll and app frames do
   not reload.
6. **Two presentations of one layout.** *Plain* (one group shown, wrappers are `display:contents`, DOM and
   CSS as today) and *docked* (desktop mode, main area 900px or wider, and the layout has more than one group
   or a note tab). Narrow windows and app mode always use plain; the layout is kept for when the window widens.
7. **The focused group's active tab owns the address.** Focus changes use `history.replaceState`; opening
   something is a normal navigation as today.
8. **Tab kinds this round: chat and note only.**

Rejected alternative, for the record: each panel as an iframe of the app. It isolates for free, but the page
is served with `frame-ancestors 'none'` (web.py:130) and tests/test_static.py `test_frames_are_always_sandboxed`
forbids an unsandboxed frame. Loosening two security controls for a layout feature is not acceptable.

## 1. Layout model: `askdb/static/dockmodel.js`

Named like `treefoldmodel.js`. No imports, no DOM, no `Date`, no randomness. Every function returns a new
layout and never mutates; an operation that cannot be done returns the SAME object (the controller compares
by identity and says why).

### 1.1 Shape

```js
layout = { root: node, focus: "g2", max: null | "g2", seq: 3 }      // seq: next group number
node   = { t: "g", id: "g1", tabs: ["c0a1b2c3d4e", "n:topics/환불"], active: 0 }
       | { t: "s", dir: "row" | "col", kids: [node, node, ...], sizes: [600, 400] }   // permille
```

Tab id: a chat is its cid (`c` + 10 hex, or `new`); a note is `n:` + the address segments joined with `/`
(what `argOf(path).rest` gives, wiki.js:711). `kindOf(id)` is `"note"` for `n:` else `"chat"`.

### 1.2 Invariants (`check(layout)` returns the first broken one or null; the fuzz asserts null after every op)

- I1 a split has 2 or more kids, none of them a split of the same `dir` (flattened); nesting depth 3 at most.
- I2 `sizes.length === kids.length`, integers, each 150 or more, sum exactly 1000.
- I3 1 to `MAX_GROUPS` (6) groups; ids unique; every group has 1 or more tabs; `0 <= active < tabs.length`.
- I4 a tab id is in the layout at most once (so `new` is too). Chats at most 20 (app.js `TAB_LIMIT`), notes at
  most `MAX_NOTES` (8).
- I5 `focus` names a group; `max` is null or names a group.

### 1.3 API

```
initial(chatIds)                      one group; [] gives ["new"]
normalize(value, chatIds)             anything (a stored pref) -> a valid layout; never throws
reconcile(layout, chatIds)            chats not in chatIds leave; missing ones join the focused group;
                                      order inside groups kept; empty groups collapse; none left -> initial
groups(layout) -> [group]             leaf order (left to right, top to bottom) = DOM and Ctrl+n order
find(layout, tab) -> {group, index} | null
front(layout) -> tab                  the focused group's active tab
chats(layout) -> [cid]                flattened in leaf order (written back to the "tabs" pref)
open(layout, tab, {group, index}?)    open elsewhere already -> activate + focus it; else insert + activate
activate(layout, tab)   focusGroup(layout, gid)   focusNth(layout, n)   cycle(layout, +1 | -1)
close(layout, tab)                    neighbour rule of app.js `neighbour` (right, else left)
closeOthers(layout, tab)   closeGroup(layout, gid)
move(layout, tab, {group, index})     centre drop and reorder
split(layout, tab, gid, side)         side: left | right | top | bottom; a new group beside gid holding tab
                                      (taken from where it was). Same object when 6 groups, or when tab is
                                      the only tab of gid.
replace(layout, from, to)             `new` -> its cid; a note renamed or navigated in place
resize(layout, path, index, delta)    seam between kids[index] and kids[index+1] of the split at path
equalize(layout, path)   toggleMax(layout, gid)
preset(layout, "1" | "2" | "3" | "grid")
rects(layout) -> [{id, x, y, w, h}]   permille of the root; with `max` set: that group 0,0,1000,1000 only
seams(layout) -> [{path, index, dir, x, y, len, now, min, max}]
zoneAt(w, h, px, py) -> "left" | "right" | "top" | "bottom" | "center"
                                      edge band = 25% of the side, clamped to 32..120 px
serialize(layout) -> plain value      parse(value, chatIds) = normalize(expand(value), chatIds)
```

`preset`: groups are kept in leaf order and merged or spread over the slots (1: one group; 2 and 3: a row;
grid: a column of two rows, 2 x 2). A slot with nothing to hold takes the last non-active tab of the fullest
group; when no group can give one, a single `new` chat fills one slot and the rest are left out.

### 1.4 Serialisation and size

Stored under a new per-project pref `dock` (app.js `PER_PROJECT`; insert after `"expanded"`, so it is dropped
for other projects before `last` and `tabs`). No server change: `askdb.ui` is a free dict (account.py
`check_ui`), `UI_MAX` 64 KB, the page's own limit 8192 bytes with `shrink()`.

```json
{"v":1,"f":1,"m":-1,"r":["r",[600,400],[["c0a1b2c3d4e","new"],0],[["n:topics/환불"],0]]}
```

group = `[tabs, active]`; split = `["r" | "c", sizes, ...kids]`; `f` and `m` are leaf indexes (`m` -1 = none).
Group ids are not stored (renumbered `g1..gn` on parse).

- Budget: **1024 bytes** of UTF-8 per project. Over it, `serialize` drops note tabs (last of the fullest
  group first), then falls back to one group. A note whose id is longer than 200 characters is not stored
  (it lives until reload).
- **Plain and untouched layout stores `null`** (one group, chats only): people who never split pay nothing,
  and the existing `tabs` pref alone restores them, as today.
- The `tabs` pref stays the canonical set of open conversations, shared by every window (app.js:602). `dock`
  only arranges them: `parse` reconciles against `tabs`. Another window changing the set (`tabsElsewhere`,
  app.js:733) reconciles the layout; the arrangement itself is last-writer-wins and is not followed live by
  other windows.
- **Not in prefs:** drafts and scroll positions. Unsent chat text stays where it is today, in memory
  (`state.tabs` cache, `draft` and `tray`); add `top` (scroll offset, null = at the last line) to the same
  cache entry, saved in `switchTo` and restored after the first `paintEntries`. `sessionStorage` is banned by
  the static tests and 8 KB cannot hold drafts. Note drafts are already kept by the server (wiki.js `putDraft`).
  Consequence, stated honestly: unsent chat text survives tab and layout changes, not a reload (as today).

## 2. DOM, ARIA, CSS

```
section#v-ask.view
  div.dk-root [data-plain | data-docked] [data-dragging]
    div.dk-group #dk-g1 role=group aria-label="화면 1 / 3" [data-front] [hidden]
      div.tabstrip (#tabstrip on g1)        tabs.js instance: role=tablist, role=tab, 화면 메뉴 button
      div.dk-body role=tabpanel aria-labelledby=<active tab id> tabindex=-1
        (chat: header.viewhead, .thread, .composer | note: #v-wiki moved here, or .nv reader)
    div.dk-seam role=separator aria-orientation=vertical|horizontal tabindex=0
        aria-valuemin/max/now (percent of the first side) aria-label="화면 크기 조절"
    div.dk-drop aria-hidden=true            the one drop indicator; holds its word ("오른쪽에 나누기")
    p.sr aria-live=polite                   "화면을 오른쪽으로 나눴습니다", "탭을 화면 2에 놓았습니다"
```

- **Plain:** `.dk-root, .dk-group, .dk-body { display: contents }`, seams and the drop box hidden. The
  children lay out as direct children of `#v-ask` exactly as now (`.view` is the flex column, shell.css:57).
  The six `#tabstrip` selectors (app.css:295-296, 437, 492; tabs.css:5-6) become `.tabstrip` (g1 keeps the id
  for tests and the toast offset rule).
- **Docked:** `.dk-root { position: relative; flex: 1; min-height: 0 }`; group and seam are
  `position: absolute` with `left: calc(var(--dk-x) * 0.1%)` and likewise `--dk-y`, `--dk-w`, `--dk-h`, set by
  `el.style.setProperty` from `rects()` / `seams()` (CSSOM custom properties only, as chart.js and appfit.js
  do). No style attribute, no innerHTML. Group is a flex column with `container: dkgroup / inline-size`.
- **Container queries.** chat.css sizes its gutters by VIEWPORT (`@media (max-width:1023px)` and `599px`,
  chat.css:12-13). A 420px group in a wide window would keep wide gutters. `dock.css` repeats those rules as
  `@container dkgroup (max-width: ...)` for docked groups. The implementer sweeps `@media (max-width` in
  chat.css, tabs.css, cite.css, research.css and mirrors what concerns the thread or composer. Risk: medium.
- **Seam:** 6px hit area with a 1px line, `touch-action: none`. Pointer events with capture (mouse and touch);
  arrows move 2%, Home/End to the limits, Enter or double-click equalises. `data-resizing` on the root while
  dragging (existing convention). ui.js `splitter` writes `--panel-w` on the root and is not reused or edited.
- **Minimum:** a group is 320 x 200 px at least. A split or resize that would break it is refused with a toast.
- **Drop indicator:** `.dk-drop` is placed over the half (edge zones) or the whole (centre) of the target
  group, with a 2px accent outline, a tint and its word, so colour is not the only sign. While dragging,
  `[data-dragging] .dk-body::after` shields the bodies so frames do not swallow pointer events.
- **Focus:** `pointerdown` (capture) or `focusin` inside a group makes it the front group. Commands that move
  focus put the keyboard on the composer (chat) or on `.dk-body` (note). Closing a tab focuses its neighbour's
  tab; closing a group focuses the group that took its space. The front group has a 2px top accent on its
  active tab; other groups' active tabs are neutral.

## 3. Controller: `dock.js` (+ `dock.css`, `noteview.js`)

`dock.js` owns the layout value, the DOM of section 2, focus, drag, keys, menus, persistence, the pool of ask
instances and the placement of the wiki. It imports `dockmodel.js`, `ask.js`, `tabs.js`, `wiki.js`,
`noteview.js`, `ui.js`. If it passes about 700 lines, drag goes to `dockdrag.js`.

```
dock.init(app)                 builds .dk-root in #v-ask, group 1 on the existing #tabstrip
dock.reset()                   project changed: every instance reset, layout = parse(pref("dock"), tabs)
dock.docked() / dock.plain()   the presentation now
dock.reveal(tab, {entry})      route(): focus it where it is, else open it in the front group
dock.syncTabs(list)            from writeTabs(): reconcile
dock.replace(from, to)         chatCreated, a note moved
dock.showing(cid)              a shown, active chat tab (replaces `isOpen`, app.js:339)
dock.slots()                   the slots of shown chat instances (loadChats syncs each)
dock.paint() / enter() / leave()    stands in the `modules` table for ask and wiki while docked
dock.command(name, arg)        every action below; menus, keys and drag all end here
```

### 3.1 Routing and the address

- `front(layout)` owns the hash: chat `#/p/<id>/ask/<cid>`, note `#/p/<id>/wiki/<segments>`. So `state.view`
  is the KIND of the front tab, and the sidebar section follows it through the existing `SECTION[state.view]`
  (app.js:957): focus a chat and the sidebar shows the chat list, focus a note and it shows the wiki tree.
- Focus changes (click, Ctrl+n, tab activation inside a group) call `history.replaceState` then
  `app.paintShell()`. No history entry and no `hashchange`, so wiki's `onHash` guard never fires for them.
- Opening from the sidebar, a link or the browser's Back is a normal `route()` (app.js:1325). In its ask
  branch and a new wiki branch it ends with `dock.reveal(tab)`. On load the hash wins over the stored focus.
- **A note address while docked:** already open, focus it. Else if the front tab is a note, it is replaced in
  place (`replace`, today's "navigate" behaviour; the wiki's own `go()` guard has already run). Else a new
  note tab in the front group. `옆에 열기` and a drop always make a new tab.
- **Bare `#/p/<id>/wiki`** (the rail's 위키) while docked: `state.view = "wiki"` (sidebar shows the tree), the
  dock stays on screen; the most recently focused note tab is focused if there is one.
- **Screen rule in app.js:** `screenOf(view)` is `"ask"` for `wiki` while `dock.docked()`, else `view`.
  `render()` (app.js:1195) hides sections by screen; `enter()` (1382) calls `leave`/`enter` only when the
  screen changes. In plain presentation `screenOf` is the identity: 위키 is the exclusive view it is today.
- `closeTab`, `ensureTab`, `moveTab` (app.js:669-730) stay the API for chats and end in
  `writeTabs(list)` -> `dock.syncTabs(list)`. The dock writes order back with `writeTabs(chats(layout))`.

### 3.2 Commands, keys, menus (nothing is drag-only)

| Command | Key | Menu |
|---|---|---|
| split right / below | Ctrl/Cmd+\\ (right) | tab menu, 화면 메뉴 |
| focus group n | Ctrl/Cmd+1..6, and Alt+Shift+1..6 | 화면 메뉴 |
| next / previous tab of the front group | Ctrl+Tab / Ctrl+Shift+Tab, and existing Alt+. / Alt+, | 열린 탭 모두 보기 |
| close tab | Ctrl/Cmd+W, and existing Alt+W | tab menu |
| close others, move to 화면 n | | tab menu |
| maximise / restore | Alt+Shift+M, double-click on the bar's empty part | 화면 메뉴 |
| presets, equalise, close group | | 화면 메뉴 |

Keys use `e.code` (Korean keyboard), skip while `#dlg` is open or the IME is composing, and act on the FRONT
group. **Honest limit:** in an ordinary browser tab Ctrl+W, Ctrl+Tab and Ctrl+1..8 belong to the browser and
never reach the page. They are bound for the desktop window (unverified there until the browser check runs
in it); the Alt variants are the ones that always work, and the keys dialog lists both. The existing Alt+1..9
(app.js `tabKey`, 762) now counts tabs of the front group.

Drag sources: (1) a tab: tabs.js keeps its pointer drag; once the pointer leaves the bar vertically by more
than 24px the drag is handed to the dock (zones), back inside any bar it reorders or moves there. (2) sidebar
rows: explorer.js and wikitree.js already use HTML5 drag with their own MIME `TYPE`; each exports it (one
word), and `.dk-root` listens to `dragover`/`drop` for those types. In plain presentation a chat row dragged
over the thread shows the four edge zones (centre = open, as a click). Both sources end in
`dock.command("drop", {tab, group, zone})`. No tab drag for touch pointers (tabs.js already skips touch).

## 4. Multi-instance refactor

### 4.1 The factory, without re-indenting

```js
// ask.js: imports and constants stay (lines 1-81). New, module level:
const working = new Set(); const estimates = new Map(); let serial = 0;   // shared on purpose
const made = [];                                                          // every instance
export function create(app, host) {       // <- inserted before line 83; the body below is NOT indented
let root, head, thread, ...               //    lines 83-3222 unchanged, minus the word `export`
...
return { paint, enter, reset, advanced, renameDialog, runFrame, webProgress, aiFix, stopChat, stopAll, root };
}
const any = () => made.find((i) => i.front()) || made[0];
export const runFrame = (...a) => any().runFrame(...a);   // same for renameDialog, webProgress, aiFix,
                                                          // stopChat, stopAll; APP_DATA_WARN, REDRAW move up
```

`export` inside a function is a syntax error (checked with the JavaScriptCore shell), so the 9 inner
`export function` lose the word and are returned instead. Git sees about 40 changed lines, so sub-workers'
composer edits and anything else in flight on ask.js merge normally. The same trick for tabs.js, saved.js,
research.js.

**Facade** (made by dock.js, one per instance): `Object.create(app)` with
- `state`: a Proxy over `app.state`. `cid`, `chat`, `deleted`, `scrollTo`, `newParent` read and write the
  instance's **slot**; `view` reads `"ask"` while the instance is shown (else the real view, so the 10
  `app.state.view !== "ask"` guards keep meaning "not on screen"); everything else forwards.
- `loadChat: () => app.loadChat(slot)`, `chatCreated: (cid) => app.chatCreated(cid, slot)`,
  `tabs`: the group's view of `app.tabs` (list = this group's chat tabs).
- `front()`: this instance's group is the front group.
Helpers that receive `app` (research.js reads `state.cid` 10 times, extensions.js gets a getter) are isolated
by the facade without edits to their logic.

**Pool:** instances are created on demand up to 6 and never destroyed; a closed group's instance is `reset()`
and its host detached, then reused. So document listeners and observers are added at most 6 times and no
teardown code is written. One instance always exists, which keeps `runFrame` (used by dashapp.js and
wikiapps.js) working when no chat group is shown.

**Throttle:** `paint()` of an instance whose host is hidden (another group is maximised, plain presentation
shows another group, another screen is up) only marks it dirty; showing it paints once. Server polling is
unchanged: one `/chats` poll for the window; only shown conversations are fetched.

### 4.2 Ordered steps (each ends green: static tests + the browser smoke of section 7)

**Track A (instances), implementer 1**

- A1 `tabs.js` -> `create(app, {root, group})`; module `init` makes one on `#tabstrip`. Tab element ids get
  the group in them. Verify: strip looks and behaves as before (drag reorder, Alt keys, app-mode sheet).
- A2 helpers. `saved.js` and `research.js`: factory (zero-indent). `correct.js`: `items/project/loading` stay
  shared, `redraw` becomes a Set of callbacks (`init` adds one). `models.js` is the hard one: `bar`, `row`,
  buttons, `notice`, `open`, `trial`, `polling`, `hooks` per instance; `catalog`, `loadedAt`, `loading`,
  `loadError`, `catalogFor`, `connectionsAt` and `stale()` (called 11 times by settings.js) stay module level;
  `export let bar/row` (models.js:25-26) become instance fields; `isOpen()` = any instance open. Verify with
  ONE instance: the model picker, effort, once-menu, connection test all as before.
- A3 `ask.js` factory with one instance on `#v-ask`. Spots to handle by hand:
  - 83-105: all `let` become per instance EXCEPT `working` (cid-keyed, the tab bar of another group stops a
    chat through it) and `estimates` (cache), which move above `create`. `keys` (line 96, feeds element ids,
    see `panel.id` at 1732) is replaced by the module counter `serial`.
  - 109 `getElementById("v-ask")` -> `host`. 157 `id: "question"` -> `question-${n}` (nothing else refers to
    it). 2187-2188 `suggest-repo-label` -> suffixed.
  - 191 `models.init`, 203 `saved.init`, 210 `research.init`, 227 `correct.init` -> the A2 factories.
  - 223 paste and 226 Esc (`paste` 2844, `escape` 3145): add `|| !app.front()`. Esc's "focus nowhere in
    particular" case (`spot.id === "main"`) would otherwise stop the wrong chat. 225 `seen`: every SHOWN
    instance (no front guard). 228-229 print: fine as they are. 1464 conditional `keydown`: check its owner.
  - 125 pin observer already tests `root.hidden`. 1102, 1126, 1926 observers become per instance (correct:
    `widths.disconnect()` in `clearThread` no longer touches another group).
  - `unread` (104, the stored-files sync prompt) is per instance after the wrap: two groups could each ask
    for a sync once. Accepted; note it in the PR.
  - files.js:624 `#v-ask:not([hidden]) .composer` -> `.dk-group[data-front] .composer, #v-ask .composer`.
  Verify: everything identical with one instance. **This is the checkpoint: mergeable on its own.**
- A4 app.js slots. `state.cid/chat/deleted/scrollTo/newParent` become accessors onto the FRONT slot
  (`Object.defineProperties`; `resetProject`'s `Object.assign` keeps working). `syncChat(slot)` (393) and
  `loadChat(slot)` (409) take a slot (default front; `chatAsked` becomes `slot.asked`). `loadChats` (341)
  syncs `dock.slots()`, computes `gone` per slot, and uses `dock.showing(id)` for the unread mark.
  `lostChat(slot)` (440). `chatCreated(cid, slot)` (507) calls `dock.replace("new", cid)` and touches the
  address only for the front slot. `selectChat` (480) fills a given slot. `paintAsk` (923) -> `dock.paint()`.
  Verify: one instance, identical.
- A5 second instance behind a debug command (`dock.command("split")` from the console): isolation checks of
  section 7. Then wire to Track B's B3.
- A6 `top` scroll memory in `switchTo` (443) / first paint.

**Track B (dock), implementer 2**

- B1 `dockmodel.js` + `tests/test_dockmodel.py` (unit + fuzz). No UI.
- B2 `dock.css`, `dock.js` skeleton: `.dk-root` and group 1 as `display:contents` wrappers; `#tabstrip`
  selectors to `.tabstrip`; whitelist and `<link>`. Verify: pixel-identical screenshots (section 7).
- B3 docked presentation: rects, seams (pointer + keyboard), focus, 화면 메뉴, tab-menu items, presets,
  maximise, caps and their toasts, live region. Uses a stub body until A5.
- B4 routing (3.1), `screenOf`, keys (3.2), persistence (`dock` pref, write debounced 300 ms, `null` when plain).
- B5 drag: tab hand-over and sidebar rows; drop indicator; shield.
- B6 notes (4.3). B7 narrow and app mode (section 5), container-query sweep.

A1-A4 and B1-B2 touch disjoint files except `app.js` (A4: chat functions 334-530; B2/B4: `render`, `enter`,
`route`, `tabKey`, `PER_PROJECT`) and `tabs.js`/css (A1 the script, B2 the selectors). If time runs out, the
order of sacrifice is B5 drag from the wiki tree, then B6 readers (notes stay the exclusive view), never A or B1-B4.

### 4.3 Notes: one live wiki, read-only readers

- Docked and a note tab is shown: the `#v-wiki` SECTION ELEMENT itself is moved into that group's `.dk-body`
  (its id, the print rules `:root:has(#v-wiki:not([hidden]))` wiki.css:151-155, and views.css:74 keep
  working). The move saves and restores descendant scroll offsets and focus like `placePanes` (app.js:864).
  Its list is already in the sidebar in desktop mode (`app.pane("wiki", side, grid)`, wiki.js:165).
  Back to plain: the section returns to `#main`.
- **Live note** = the shown note tab that holds the wiki view. A note becomes live when it is shown and no
  live note is on screen, or when its 편집 button is pressed (after `wiki.leaveThen`, the existing `guarded`:
  flush, and the 저장하지 못한 글이 있습니다 dialog only when the save cannot land). When the live tab is
  closed or covered, the most recently focused shown note is promoted.
- **Reader** (`noteview.js`, about 150 lines): title, path, the page drawn by a new export
  `wiki.renderNote(rel, text)` (the `renderText(..., {rel, proposal: true})` call wiki.js already gives to
  `initAssist`, wiki.js:93: links work, apps and frames do not run), buttons 편집 and 새로 고침, scroll kept in
  memory, re-read when activated and on `app.wikiChanged`. 404: 노트를 찾을 수 없습니다 + 탭 닫기.
- wiki.js edits, all small and listed so the merge with `wiki-v10` is trivial:
  1. `init`: receives the dock's facade. Its `state.route` is the LIVE note's route (not the hash), and its
     `go("wiki", id, arg)` asks the dock while docked. Lines 132, 713, 714, 989, 3153 need no edit.
  2. `onHash` (3141): `location.hash` -> `app.wikiHash()` (plain: the real hash; docked: the live note's
     address while the dock is on screen, so focusing a chat is not "leaving the page").
  3. Key handlers at 175, 184 and `onKeys` (3156): `if (!visible || !app.wikiFront()) return;`.
  4. `moved()` (3240): one call `app.noteMoved?.(from, to)` -> `dock.replace`.
  5. New exports: `renderNote`, `leaveThen` (= `guarded`), `flushAll` (= `allEdits().forEach(flush)`).
  `enter()`/`leave()` are called by the dock: enter when a live note is shown or `state.view === "wiki"`;
  leave when the dock's screen is left or no note is shown and the view is not wiki.
- Ids `wk-split-help`, `wk-edit-help`, `wk-minutes`, `wk-why` stay unique because there is one wiki view.
  wiki's own 나란히 보기 depends on the width of `main` through its ResizeObserver (wiki.js:205) and so
  adapts to the group's width; `SPLIT_TIP` is then about the group, which reads correctly.

### 4.4 Why wiki.js is not a factory this round

- Its state is not "per page" in a mechanical sense. `edits` and `parked` (wiki.js:69-70) are keyed by path
  and consulted by tree operations (`dirtyUnder`, `dropUnder`, `moved`, `resync`, 3231-3254): they must be
  shared, yet every edit carries DOM and is painted through instance variables (`col`, `page`, `finder`,
  `zoomer`; `allEdits().forEach(paintEdit)` at 97-104). Each use needs a human decision about ownership;
  a wrong one loses typed text.
- The list, search, build card, polling and `initAssist` hooks (90-165) are one-per-window and are created
  in the same `init` as the page; a wrap would make N trees and N polls or need a real shell/page split.
- Leaving is guarded through the window's address (`guarded`, `onHash`, `onUnload`, 3115-3155, 2511).
- The `wiki-v10` branch (the main checkout, five critique rounds) is rewriting exactly these rules (rename,
  move, unsaved text, sha). Converting the 0.8.9 text now would be converting the wrong text.
Next round, after `wiki-v10` lands: split wiki.js into `wikishell.js` (list, search, build, polling, shared
`edits`) and a `wikipage.js` factory.

### 4.5 Other things the lead asked about

- **`#srcpanel`** (files.js, one evidence panel at the right of everything): stays one, outside the dock. It
  shows what was last opened from any group (the click focused that group anyway) and is not closed by a
  focus change. Only files.js:624 changes.
- **Dialogs, `#menu`, `#tip`, toasts:** one each, modal or transient; unchanged. An instance that opens a
  dialog is the front one by construction.
- **Run queue, stop buttons:** the tab bar's stop goes through the shared `working` set and `stopChat(cid)`;
  each composer's send/stop paints from its own slot. `#sb-run` and 모두 중지 are project-wide as today.
- **App frames in hidden groups** keep running, exactly as they do today when another view is open. A group
  that switches conversation drops its frames (`clearThread`), as today. Unmounting frames of merely hidden
  groups is not done this round.

## 5. Narrow windows, app mode

- Docked needs `data-mode=desktop` AND a main area of 900px or more (a ResizeObserver on `.dk-root`'s
  parent; hysteresis 880/900). Otherwise plain: the front group is the one shown; its bar lists the chat tabs
  of ALL groups in leaf order (choosing one from another group brings that group to the front); note tabs are
  not shown and 위키 is the exclusive view. Nothing is removed from the layout; widening restores it.
- App mode (`data-mode=app`, automatic below 1024px or forced): always plain; the strip is the existing
  `▣ n` button and sheet. No docking commands, no zones. The drawer, the sidebar and `#srcpanel` behave as
  today because the DOM is today's.
- Desktop mode between 900 and about 1100px with the sidebar open: the main area can be under 900, then it is
  plain; collapsing the sidebar (Ctrl+B) can bring the dock back. 화면 메뉴 says so in plain presentation with
  a multi-group layout: 창을 넓히면 나눈 화면이 다시 보입니다.

## 6. Out of scope this round

- Editing two notes at once; a wiki factory (4.4).
- Tab kinds other than chat and note: dashboard, source/file view, report, settings stay exclusive views.
- Dragging a whole group; floating or detached panels; moving a tab to another window by drag (새 창에서 열기
  stays).
- Live following of another window's arrangement; per-window layouts.
- Chat drafts and scroll positions across a reload.
- Unmounting frames of hidden groups; virtualising long threads.
- Tab drag on touch; docking in app mode.
- Server changes (none are needed).

## 7. Tests the lead delivers

- `tests/test_dockmodel.py`, modelled on `tests/test_treefold.py` (`ENGINE = [jsc, "-m"]`, else node, else
  skip; a probe module imports `dockmodel.js` and prints JSON). Unit cases for every function of 1.3; **fuzz**:
  a seeded LCG in the probe runs 300 sequences of 200 random operations (open, close, split, move, resize,
  preset, toggleMax, replace, reconcile with a random chat set), asserting after each step `check() === null`,
  `parse(serialize(x))` equals `x` up to group ids, serialised size <= 1024 bytes, and that a refused
  operation returned the same object. Also: `normalize` of garbage (wrong types, duplicate tabs, 40 groups,
  sizes summing to 3) never throws and yields a valid layout. No Python mirror: a second implementation
  would need its own tests; where there is no engine the suite skips as the other model tests do.
- **Syntax parse of every script:** one test feeds each `askdb/static/*.js` to JavaScriptCore's
  `checkModuleSyntax(read(path))` (verified to work here on ask.js, wiki.js, app.js; `look.js` and `layout.js`
  parse too); with node, `node --check` on a `.mjs` copy. Skips without an engine.
- **Static:** add `dock.js`, `dockmodel.js`, `noteview.js` to `SCRIPTS` and `dock.css` to `PAGES` in
  tests/test_static.py; the banned-words loop covers them. New `tests/test_static_dock.py`: no `회사`; every
  Korean string of section 8 present; `dockmodel.js` has no `import`, `document`, `window`, `Date`, `Math.random`;
  ask.js has no `getElementById("v-ask")`, no literal `id: "question"`, no column-0 `let ` below the `create(`
  line except the listed shared ones, and each `document.addEventListener` in ask.js is in the audited list;
  account `check_ui` accepts a `dock` entry (tests/test_account.py).
- **Isolation, in a real browser** (pattern of tests/test_scope_dialog_browser.py; fakemodel answers):
  two chat groups; type in A, send in B: A's box and thread unchanged, B's answer never appears in A; stop in
  B stops only B; Esc twice with focus in A does not stop B; paste a picture goes to the front group only;
  `document.querySelectorAll("[id]")` has no duplicate; close B: its instance resets, A untouched; reload:
  layout, focus and active tabs restored; a note typed in the live note beside a chat is saved after focus
  moves to the chat, with no dialog.
- **Identical single panel:** screenshots before/after at 1440, 1100, 800 and 390 px, both modes, light and
  dark, of: empty chat, a long thread, an answering chat, the wiki reading and editing. Zero differing pixels
  outside the clock text is the bar for B2 and A3.

## 8. Shared files and other branches

| File | Edit | Who else |
|---|---|---|
| ask.js | wrap lines + about 15 hand edits, not re-indented | sub-workers (composer near 191-219): merges, since those lines are not touched |
| wiki.js | 5 small edits (4.3) | wiki-v10: `onHash`, `moved` are being changed there; re-apply by hand after it lands |
| app.js | slots (334-530), `render`/`enter`/`route`, `tabKey`, `PER_PROJECT`, facade entries | everyone: keep each hunk small and separate |
| tabs.js, tabs.css, app.css | factory wrap; `#tabstrip` -> `.tabstrip` (6 selectors) | none known |
| models.js | instance/shared split | settings.js callers unchanged (`stale`, `savedToast`, `effortLabel`) |
| index.html | one `<link rel="stylesheet" href="dock.css">` | limits-x2 edits `#statusbar`: no overlap; the dock adds nothing to the status bar |
| explorer.js, wikitree.js | export `TYPE`; one menu item each (옆에 열기) | wiki-v10 touches wikitree row names: one-line conflicts at most |
| files.js | line 624 selector | none known |
| tests/test_static.py | whitelist lines | every branch appends there: expect a trivial conflict |

keep-session and limits-x2 both point at one commit (`a7c4454`) with nothing committed on top, so their
edits could not be compared; the rule for now is "the dock adds nothing to `#statusbar` or the composer row". The planned rename to damoa (pref keys `askdb.*`, file names) should
land AFTER this branch or be re-run over the three new files.

## 9. Korean strings

Tab menu (added to the existing items): `오른쪽으로 나누기` · `아래로 나누기` · `다른 화면으로 옮기기` (submenu
`화면 1` … `화면 6`) · `다른 탭 닫기`. Existing: `탭 닫기`.

화면 메뉴 (button `aria-label="화면 메뉴"`, at the right of each bar): `화면 크게 보기` / `원래 크기로` ·
`화면 크기 똑같이` · `화면 닫기` · heading `배치` with `1분할` `2분할` `3분할` `격자` · heading `화면으로 이동` with
`화면 1 (Alt+Shift+1)` ….

Sidebar row menus: `옆에 열기` (chat row and note row). Reader: `편집` · `새로 고침` · line
`읽기 전용으로 보는 중입니다. 편집은 한 번에 한 노트에서 합니다.` · `노트를 찾을 수 없습니다` · `탭 닫기`.

Drop indicator words: `왼쪽에 나누기` `오른쪽에 나누기` `위에 나누기` `아래에 나누기` `이 화면으로 옮기기` `여기에 열기`.

Toasts: `화면은 6개까지 나눌 수 있습니다. 하나를 닫고 다시 나누세요.` · `노트 탭은 8개까지 열 수 있습니다. 하나를 닫고 다시 여세요.` ·
`창이 좁아 더 나눌 수 없습니다` · `탭이 하나뿐인 화면은 나눌 수 없습니다` · `창을 넓히면 나눈 화면이 다시 보입니다`
(existing, unchanged: `탭을 20개까지 열 수 있습니다. 하나를 닫고 다시 여세요.`).

Labels and live lines: group `화면 {n} / {total}` · seam `화면 크기 조절` · `화면을 오른쪽으로 나눴습니다` ·
`화면을 아래로 나눴습니다` · `탭을 화면 {n}에 놓았습니다` · `화면 {n}` (on focus by key) · `화면을 크게 봅니다` ·
`원래 크기로 돌아왔습니다` · `화면을 닫았습니다`.

Keys dialog rows: `Ctrl+\` 오른쪽으로 나누기 · `Alt+Shift+1…6` 화면으로 이동 · `Alt+Shift+M` 화면 크게 보기 ·
`Alt+W` 탭 닫기 · `Alt+, / Alt+.` 이전 탭 / 다음 탭 · note `Ctrl+W, Ctrl+Tab, Ctrl+1…6 은 앱 창에서만 동작합니다`.
