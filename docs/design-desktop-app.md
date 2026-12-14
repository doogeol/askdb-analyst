# askdb desktop app (design)

Date 2026-12-13. Design only, no product code. Read against the `wiki-blocks` worktree at d556d72
(`askdb/web.py`, `desktop.py`, `location.py`, `osdep.py`, `cli.py`, `exe/askdb.spec`) and pywebview 6.2.1 as
installed. Items marked **[verify]** were read or reasoned, not run.

## 0. Verdict

- The desktop app is a **shell**: a pywebview window (WebView2 on Windows, WKWebView on macOS) that shows the
  **same web UI, served by the same askdb server, from the same static files**. No desktop skin, no second UI.
- The shell never serves data. Per connection it runs one helper process and shows its address:
  - **이 PC**: a child `askdb web` (the code path of today, unchanged in what it serves).
  - **서버 (SSH)**: the system `ssh` with one local forward to an askdb the person runs under their own account.
- SSH tunnelling with the system OpenSSH client is the recommendation. Nothing better was found: it adds no
  listening port reachable from the network, no password or key handled by askdb, no new crypto, and intranet
  hosts work as the person's `~/.ssh/config` already makes them work.
- One new idea beyond the brief: on the server askdb listens on a **Unix socket in a 0700 folder, not a TCP
  port**. On a Linux server `127.0.0.1:port` is reachable by every account on that machine; a socket is not.
  It also removes remote port collisions. It depends on one thing to prove on a real Windows PC on day 1
  (section 13, spike S1); the fallback is written down (3.6).
- Browser access keeps working in both cases (section 6).

## 1. Processes

```
askdb-app (shell, no console)                       one per OS user
 ├─ window "이 PC"      ── child: askdb web --control-stdio      (data folder on this PC)
 ├─ window "분석서버"   ── child: ssh -L 127.0.0.1:L:<socket> host -- askdb remote attach
 │                                   └─ on the server: askdb daemon (survives the ssh)
 └─ window 연결 선택 (launcher)
```

- pywebview owns the main thread. Each connection has a **link** object on a worker thread that owns the
  helper process and speaks the control protocol (section 2) over the helper's stdin/stdout.
- The server is never run inside the shell process. Reasons: `web.serve` needs the main thread's Ctrl+C
  handling and starts child processes (uvicorn's loop rule on Windows, comment at web.py:1683); a crashed
  webview must not take a running sync with it; and both kinds of connection then look the same to the shell.
- New-window requests of the page (a chat in its own window, the table view `/?table#…`) become more pywebview
  windows of the same connection (section 7).

## 2. Control protocol (one for both kinds)

JSON, one object per line, over the helper's stdio. Locally the pipe is the child's own stdio; remotely it is
the ssh channel, relayed by `askdb remote attach` to the daemon's control socket. Secrets travel only here,
never in an argument or an environment variable.

| direction | line | meaning |
|---|---|---|
| server → shell | `{"hello":1,"protocol":1,"version":"0.8.0","instance":"<16 hex>","data":"<path>","started":true,"socket":"<path>"}` | first line; `instance` changes when the server process changes |
| shell → server | `{"op":"front","port":L}` | accept `Host`/`Origin` `127.0.0.1:L` and `localhost:L` (remote only) |
| shell → server | `{"op":"ticket"}` → `{"ticket":"…"}` | a one-use, 60 s sign-in ticket (`new_ticket`, web.py:781) |
| shell → server | `{"op":"status"}` → `{"busy":"sync"|null,"clients":n}` | for the close question and the launcher |
| shell → server | `{"op":"stop","force":false}` → `{"stopped":true}` or `{"busy":"…"}` | orderly stop |
| server → shell | `{"error":"<code>","message":"<Korean>"}` | e.g. `held`, `unusable_place`, `protocol` |

The session token itself never leaves the server process: the shell only ever holds tickets, and a ticket is
used once to load `http://127.0.0.1:L/?ticket=…`, which sets the HttpOnly cookie and redirects to `/`.

In `--control-stdio` and daemon mode `serve` must **not print** the `?token=` address (web.py:1680 prints it
today; there it is meant for a person at a terminal).

## 3. Remote: askdb on the person's own Linux account

### 3.1 The ssh command

```
<ssh> -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes
      -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ForwardAgent=no -o ForwardX11=no
      -o PermitLocalCommand=no -o GatewayPorts=no -o RequestTTY=no
      [-p PORT] -L 127.0.0.1:L:<socket> -- <host> <askdb-path> remote attach --protocol 1
```

- `<ssh>`: Windows `%SystemRoot%\System32\OpenSSH\ssh.exe` by full path (as `taskkill` in osdep), else
  `osdep.which("ssh")`; macOS `/usr/bin/ssh`. Started with no console window, stdin/stdout piped, stderr read
  for the error table (3.5). Missing on Windows: say so with the Windows setting to add it
  ("설정 › 앱 › 선택적 기능 › OpenSSH 클라이언트").
- `<host>`: what the person would type after `ssh`: an alias from their `~/.ssh/config` or `user@host`. Accepted
  only if it matches `[A-Za-z0-9][A-Za-z0-9._@-]{0,252}` (no leading `-`, no spaces) and it follows `--`.
  User, key, port, jump host belong in the person's ssh config; the form offers only an optional port.
- `<askdb-path>`: default `.local/bin/askdb` (relative to the home folder, where ssh starts; a non-interactive
  ssh does not read the profile, so `PATH` cannot be relied on). Pattern `[A-Za-z0-9_./~-]+`, no quoting needed.
- `<socket>` is not known before the first hello, so a connection is two steps the first time: run the command
  **without** `-L` once to read `hello.socket` (and to learn that the host, key and askdb all work), then run
  it with `-L`. The socket path is saved in the connection, so later starts are one step; if the hello then
  names a different socket, reconnect once with the new one.
- **Never a target**: `github.com` and `*.github.com` are refused, checked on the typed name and on the
  `hostname` line of `ssh -G <host>` (catches an alias). This is the only host rule. No allow-list, no blocking
  of private ranges, of single-label names or of `.local`/`.corp` names: intranet hosts must work.

### 3.2 Host key and sign-in: all OpenSSH, nothing askdb

- `StrictHostKeyChecking=yes` and `BatchMode=yes`: ssh never asks and askdb never answers. askdb never passes
  `accept-new`, never edits `known_hosts`, never offers to remove a changed key.
- Unknown host: the window says "처음 접속하는 서버입니다. 터미널에서 한 번 접속해 서버 지문을 확인해 주세요."
  with [터미널 열기], which opens the OS terminal running `ssh <host>` (the person sees the fingerprint and
  answers ssh's own question), then [다시 연결].
- Changed host key: "서버의 지문이 저장된 것과 다릅니다. 연결하지 않았습니다. 서버 관리자에게 확인하세요."
  No retry button that could skip the check.
- Key with a passphrase and no agent, or password-only server: "키 암호나 비밀번호를 묻는 서버입니다. ssh-agent에
  키를 올린 뒤 다시 연결하세요." plus the two commands per OS. askdb shows no password box in v1 (owner
  question 4). Consequence: askdb stores no password and never sees one.

### 3.3 Starting, finding, stopping the remote askdb

- Run folder: `~/.local/state/askdb/run/` (0700). In it `http.sock`, `ctl.sock` (both 0600) and `remote.log`
  (0600, 1 MB, rotated once; never a token or ticket). If the home is a file system that refuses sockets, or
  the path is longer than 100 bytes: `/tmp/askdb-<uid>/`, created 0700 and used only if `lstat` shows a real
  folder owned by the uid with mode 0700.
- `askdb remote attach`:
  1. connects to `ctl.sock`. Refused or absent: removes the stale sockets and starts the daemon
     (`setsid`, double fork, stdio to `remote.log`), waits up to 20 s for `ctl.sock`.
  2. relays lines between its stdio and `ctl.sock`; the daemon's hello is the first line.
  3. stdin closed (ssh gone): exits; the daemon stays.
- The daemon is `web.serve` with a Unix socket instead of `listen(port)`, the control server, and no window.
  One per account: the data folder comes from the same rule as today (`location.resolve`; ASKDB_DATA_DIR or the
  saved setting on the server), and `.askdb.lock` still guards it. A first run with no place chosen shows the
  web setup screen as today; the paths in it are **the server's**.
- Stopping:
  - window closed: the daemon stays if a job runs or "창을 닫아도 서버에서 계속 실행" is on for the connection
    (default off); otherwise it stops itself after 10 min with no control client and no job (`--idle-exit 10`).
  - menu [서버의 askdb 끄기]: `stop`; if busy, the usual question first.
  - from a terminal on the server: `askdb remote stop`, `askdb remote status`.
- systemd may kill user processes at logout (`KillUserProcesses=yes`). Then the daemon dies with the ssh
  session; the app reconnects and starts it again, a running sync is lost. README names
  `loginctl enable-linger <user>` as the cure. **[verify on a real server]**

### 3.4 Ports, origin, cookie

- The server has no port. The local port `L` is per connection, chosen once from 18765 upward and saved, so the
  origin (and with it the page's `localStorage`: theme, widths, drafts) stays the same across runs.
- `Guard` (web.py:238) today derives hosts, origins and the cookie name from the port. In socket mode: hosts
  and origins come from the `front` set, the cookie is named `askdb_<instance>`.
- `L` busy: ssh exits with "Address already in use" (ExitOnForwardFailure); the link tries `L+1 … L+20`, saves
  the one that worked and says once "이 PC의 포트가 바뀌어 화면 설정 일부가 초기화되었습니다."
- Local askdb: `web.listen` already walks 8765–8775 and `claim_port` forbids sharing.
- Residual: ssh.exe binds `L` without `SO_EXCLUSIVEADDRUSE`. Windows refuses another account's bind of the
  same specific address by default **[verify]**; the ticket and the cookie are the protection either way.

### 3.5 Dropped connections

ssh ending is the signal (keep-alive makes a dead network end it within 45 s; sleep and Wi-Fi changes too).

| ssh stderr / state | shown in the window (the app's `#banner`) | action |
|---|---|---|
| exit while connected | "서버와 연결이 끊겼습니다. 다시 연결하는 중… (n번째)" | retry after 1, 2, 5, 10, then every 30 s, while the window is open; [지금 다시 연결] |
| `Host key verification failed` | 3.2 | none |
| `Permission denied` | 3.2 | none |
| `Could not resolve` / `timed out` / `refused` | "서버에 닿지 않습니다 (<host>). 네트워크나 VPN을 확인하세요." | retry as above |
| `command not found` / exit 127 | "서버에 askdb가 없습니다. 설치 방법 보기" (section 4) | none |
| `administratively prohibited` / `open failed` | "서버가 연결 전달을 허용하지 않습니다. 관리자에게 AllowStreamLocalForwarding 설정을 문의하세요." | none |
| argparse error / no hello in 20 s | "서버의 askdb가 너무 오래되었습니다. 0.8 이상으로 올려 주세요." | none |

The page stays loaded during a drop, so unsaved text in an editor is not lost. After reconnect: same `instance`
→ send `front`, hide the banner, the page goes on (its cookie is still good). Different `instance` (the daemon
restarted) → new ticket, reload.

### 3.6 Fallback if S1 fails (Windows ssh cannot forward to a Unix socket)

The daemon listens on `127.0.0.1:R` on the server (walks from 18765, reports `R` in the hello) and the forward
is `-L 127.0.0.1:L:127.0.0.1:R`. Everything else is unchanged. Cost: other accounts on the server can reach the
port (token-protected, as on a PC today), and that must then be said in the README.

### 3.7 Versions

- The UI always comes from the server it talks to, so UI and server cannot mismatch.
- Shell and server must agree on `protocol` only. Equal: connect, whatever the versions; the launcher row shows
  "서버 0.8.1 · 이 PC 0.8.0". Different: refuse and name the side to upgrade
  ("서버의 askdb(0.8)가 이 앱(0.9)보다 오래되었습니다. 서버를 올려 주세요." or the reverse).
- Project format differences are the server's own business (it already refuses newer projects).

## 4. Linux server install (README section "서버에서 쓰기")

For a person, under their own account, no root. Also for servers with no internet: the file is copied by the
person.

```
# on the PC
scp askdb-0.8.0-linux-x86_64.tar.gz  myserver:
# on the server
mkdir -p ~/.local/opt ~/.local/bin
tar -xzf askdb-0.8.0-linux-x86_64.tar.gz -C ~/.local/opt        # makes ~/.local/opt/askdb/
ln -sfn ~/.local/opt/askdb/askdb ~/.local/bin/askdb
~/.local/bin/askdb --version
# optional: where the data lives (default ~/.local/share/askdb/projects)
~/.local/bin/askdb remote set-data /data/$USER/askdb
# on the PC: once, so that the fingerprint is checked and the key works without a question
ssh myserver true
```

- `remote set-data` writes the same setting the web UI's 저장 위치 screen writes. `ASKDB_DATA_DIR` in
  `~/.profile` would not work: a non-interactive ssh does not read the profile.
- Upgrade: stop (`askdb remote stop`), unpack over, start by connecting.
- The Linux build must run on the oldest glibc customers have (build on a RHEL 8 class image, glibc 2.28)
  **[verify]**. `aarch64` only on request.
- Not in v1: the app uploading and installing askdb on the server by itself (owner question 5).

## 5. What lives where (there is no sync)

| | 이 PC connection | 서버 connection |
|---|---|---|
| projects, DuckDB, wiki, chats, uploads, backups | PC data folder | server data folder |
| AI settings, API keys (vault) | PC config folder | server config folder |
| folder sources, "저장 위치" paths typed in the UI | PC paths | **server paths** |
| files chosen in a file picker, pasted images | read on the PC | read on the PC, uploaded through the tunnel |
| downloads (엑셀, 파워포인트, PDF, md) | PC | PC (save dialog) |
| `desktop.json`: connections (label, host alias, port, askdb path, local port, socket, window place), start choices | PC config folder, 0600 | same file |
| webview profile (cookies, localStorage, cache) | PC config folder `webview/` | same |
| AI calls leave from | the PC | **the server** (its network, its proxy) |

- Two connections are two separate askdb installations. Moving a project between them is the existing
  내보내기 / 복원 (zip), nothing new.
- A remote window always shows where it is: the window title is "askdb — <연결 이름> (<host>)", and the
  folder-source and 저장 위치 forms get one extra help line "이 경로는 서버(<host>)의 경로입니다." (the server
  knows it is a daemon and says so in `/api/status`; the same line shows in a browser).
- `desktop.json` holds no secret. Removing a connection removes only its entry; the server is untouched.

## 6. Two ways in

- Desktop app: sections 1–3.
- Browser, this PC: `askdb web` and the packaged console `askdb.exe` work as today, untouched.
- Browser while the app runs: menu [브라우저에서 열기] asks for a ticket and opens the default browser at
  `http://127.0.0.1:L/?ticket=…` (same as `open_ui` today). Works for remote connections too, through the
  app's tunnel.
- Browser to the server without the app: README gives the two commands
  (`ssh -N -L 18765:<socket> myserver` and `ssh myserver .local/bin/askdb remote ticket --front 18765`, which
  prints the address with a ticket).
- App and `askdb web` on the same data folder: the second one gets today's `.askdb.lock` message with the
  port. The app adds a button [그 askdb를 브라우저로 열기] only if that askdb is its own child. Attaching to an
  askdb started from a terminal is not in v1.

## 7. Inside the webview

pywebview defaults that must be changed, and what the page does today:

| topic | today in a browser | in pywebview 6.2.1 by default | design |
|---|---|---|---|
| text selection | on | **off** (`text_select=False` injects `user-select:none`) | `text_select=True` |
| downloads (`Content-Disposition`, blob links) | browser's download bar | **cancelled** (`ALLOW_DOWNLOADS=False`) | `ALLOW_DOWNLOADS=True`: a save dialog starting in 다운로드. After saving, a toast "저장했습니다: <파일>" with [폴더 열기]. Blob downloads on macOS **[verify]** |
| `window.open(same origin)`: chat window (app.js:494), `openLater` (app.js:500), table view links `target=_blank` (wikitext.js:107, tablewin.js:65) | new tab / popup | handler marks it handled and **opens the default browser**, where there is no session | shim (below) → a new pywebview window of the same connection, size from the `features` string or 1180×820, same profile so the cookie is already there **[verify cookie sharing; else one ticket per window and `sign_in` keeps `?table`]** |
| `window.open(other site)` after the app's own "외부 주소 열기" dialog (app.js:518, 537) | new tab | default browser | shim → `webbrowser.open`, only `http:`, `https:`, `mailto:` |
| `<input type=file>`, drag-and-drop, paste of files | native | native picker on both; drop **[verify on both]** | nothing to build; the picker shows the PC |
| clipboard write (ui.js:179, 203) | allowed on 127.0.0.1 | same (loopback is a secure context); ui.js already falls back to showing the text | nothing; read permission prompt denied by default is fine (paste events need none) |
| `window.print()` (ask.js:1044, wiki.js:256) | print dialog | WebView2: dialog. WKWebView: **[verify]** | if it does nothing on macOS, the shim calls the native print |
| context menu | browser's | **off** unless debug | on: WebView2 `AreDefaultContextMenusEnabled=True` through `window.native` after load; macOS has it |
| devtools, status bar | available | off | stay off in release |
| `BroadcastChannel` between windows (app.js:477) | works | same profile, same origin: works **[verify]** | nothing |
| `beforeunload` (wiki.js:154, wikipaint.js:775) | browser asks | not shown on window close | the shell's `closing` event asks the page (`evaluate_js` of a flag the shim keeps) and shows the app's own dialog text "저장하지 않은 내용이 있습니다. 닫을까요?" |
| page title | tab title | not followed | shim reports `document.title`; window title = "<title> — <연결 이름>" |

**The shim**: ~60 lines of JS the shell injects on every load of an askdb origin (pywebview `before_load`, else
`loaded`). It is not part of `askdb/static`, so the files a browser gets stay byte-identical. It replaces
`window.open` (returning a small object with `closed`, `document.title/body`, `location.replace` so that
`openLater` works), catches clicks on `a[target=_blank]`, tracks `beforeunload` listeners and the title, and
calls the bridge.

**The bridge** (`js_api`) has exactly: `open(url, features)`, `title(text)`, and for the launcher only the
connection functions (section 8). `open` accepts a same-origin address (new window) or http/https/mailto
(default browser); nothing takes a path or code. A sandboxed preview frame (uploaded HTML, exported notes) must
not reach it: they have no script permission today; a test keeps it so.

### 7.1 Keyboard

pywebview turns WebView2's browser accelerator keys off, so several keys people know do nothing, and the keys a
browser used to take for itself are now free.

| key | browser | desktop app |
|---|---|---|
| Ctrl+C/X/V/A/Z, Ctrl+S, Ctrl+H, Ctrl+G, Ctrl+Alt+F (the wiki's own) | page | page, unchanged |
| F5, Ctrl+R (Cmd+R) | reload | shell menu 새로 고침: reload after the unsaved question |
| Ctrl+F (Cmd+F) outside the wiki | find bar | WebView2: turn accelerator keys back on (`AreBrowserAcceleratorKeysEnabled=True`), which restores find, print, zoom keys exactly as in Edge. macOS: no find bar in WKWebView → not in v1, said in README |
| Ctrl+P | print | as above; macOS through the menu |
| Ctrl + / − / 0, Ctrl+wheel | zoom | same; zoom kept per connection (7.2) |
| Ctrl+W (Cmd+W) | close tab | closes this window (with the unsaved question) |
| Ctrl+N (Cmd+N) | new browser window | new window of this connection |
| Ctrl+Shift+N | | 연결 선택 (launcher) |
| Ctrl+T, Ctrl+L, Ctrl+Tab, Ctrl+J, Ctrl+D, F6 | browser | nothing; Ctrl+J and Ctrl+U are swallowed so that Edge's downloads/source panes never open |
| Alt+← / → | history | same (the app is hash-routed) with accelerators on; macOS Cmd+[ / ] through the menu |
| F12, Ctrl+Shift+I | devtools | nothing (devtools disabled) |
| Ctrl+Q (Cmd+Q) | | quit the app: every window's unsaved question, then the local askdb stops |

The menu (macOS menu bar; Windows: no visible menu bar, the same commands as accelerators and in the window's
system menu) is the only desktop-only control, and it is native, not drawn.

### 7.2 The picture must be the same as in the browser

Same server, same HTML, CSS, JS, icons (all from `/static`), same system fonts (`--font` names fonts installed
on the machine; askdb ships none). What can still differ, and what holds it equal:

| risk | where | how it is kept the same |
|---|---|---|
| engine version | WebView2 is the evergreen runtime, normally the same Chromium as Edge; a fixed or outdated runtime differs | require runtime ≥ the version Edge had when askdb was released; never ship a fixed runtime; the side-by-side run records both versions |
| macOS engine | WKWebView is Safari's engine, not Chrome's | the reference on macOS is **Safari on the same macOS**, not Chrome. `scrollbar-width/color` (app.css:65) needs Safari 18.2; older macOS shows system scrollbars in both |
| DPI scaling | a DPI-unaware host process is bitmap-stretched by Windows: blurry text and wrong breakpoints | the exe manifest declares `PerMonitorV2`; check `devicePixelRatio` and `innerWidth` equal Edge's at 100/125/150 % and after moving the window to another monitor |
| window size and breakpoints (600, 1024, 1280 px; `data-mode`) | a smaller default window shows the rail layout | first window: **inner** size 1280×860 (today's `--window-size`), min 480×600; place and size remembered per connection; if the screen is smaller, as large as fits |
| zoom | a browser remembers zoom per site; WebView2 starts at 100 % | start at 100 %; keep the factor per connection in `desktop.json` and set it before the first paint |
| dark mode | the CSS follows `prefers-color-scheme` unless the person chose a theme | no override: the webview follows the OS as Edge/Safari do. `background_color` is set from the OS theme to the page's `--bg` value, and the window is shown after the first load, so there is no white flash |
| scrollbars | Edge may run overlay "fluent" scrollbars by experiment; pywebview passes `--disable-features=ElasticOverscroll` | the CSS sets width and colour itself; compare the thread, a wide table and the wiki tree in the side-by-side run; if Edge differs, the browser is the odd one and it is noted, not chased |
| fonts | same machine, same fonts; but pywebview's `user-select` and any injected CSS could change text | `text_select=True`; the shim injects no CSS; computed `font-family` is part of the probe |
| locale | WebView2 takes the OS display language, Edge its own setting | the app formats with `"ko-KR"` explicitly (ui.js:411, show.js:55); probe `navigator.language` and one `Intl` date |
| native frame | title bar colour and height | not part of the page; the inner size is what is fixed |
| spellcheck underlines, autofill popups | profile settings | WebView2 defaults (spellcheck on, password save off); listed for the eye check |
| platform sniffing | `navigator.platform` decides Cmd/Ctrl words (wiki.js:822, wikiedit.js:242) | no user-agent override, so it answers as the browser does |

Desktop-only screens (연결 선택, connection errors) are pages too: `askdb/static/launcher.html` links the app's
`app.css` and `shell.css`, uses `ui.js` (`icon`, `iconButton`, `openDialog`, `toast`) and existing classes
(`btn`, `btn primary`, `help`, `mono`, `#banner`). No new colours, sizes or icons; if a needed icon is missing
it is added to the app's icon set, where the web UI can use it too. The connection banner of 3.5 is the app's
`#banner` element filled by the shim.

**Side-by-side checks**

1. *Probe* (both OSes, automatic): a script evaluated in the browser and in the app on 14 fixed screens
   (대화 with a table and a chart, 위키 read and edit, 자료, 설정, a dialog, the table window, 연결 선택; each
   light and dark) returns `innerWidth/Height`, `devicePixelRatio`, `navigator.language`, and for ~50 selectors
   the bounding box and computed `font-family`, `font-size`, `line-height`, `color`, `background-color`.
   The two JSON files must be equal.
2. *Pixels* (Windows, automatic on a real PC): a test-only start flag sets `REMOTE_DEBUGGING_PORT`; Playwright
   attaches over CDP to Edge (`--app`, same inner size) and to the app, takes the 14 screenshots each at
   100/125/150 % scaling, and compares them; expected difference zero outside text carets. A unit test asserts
   that the release build cannot set the debugging port.
3. *Eye* (macOS, manual): the same 14 screens next to Safari, window screenshots overlaid at 50 %.

## 8. Start, launcher, windows, login start

**Start**: `askdb-app` (new windowed exe, same bundle) or `askdb app` from source.

- First ever start, or "시작할 때 물어보기" on: the launcher. Otherwise the remembered connections open, each in
  its remembered place.
- A second start of the app does not start a second shell: it tells the first (below) to show the launcher.

**연결 선택** (the launcher, Korean labels):

```
askdb                                                     [설정 ⚙]
 무엇을 열까요?
 ┌──────────────────────────────────────────────────────────────┐
 │ ☑ 이 PC            C:\Users\…\askdb\projects        [열기]   │
 │ ☑ 분석서버          analysis01 · 서버 0.8.1           [열기] ⋯ │
 │ ☐ 테스트서버        dev-db · 연결 안 됨               [열기] ⋯ │
 └──────────────────────────────────────────────────────────────┘
 [+ 서버 연결 추가]
 ☑ 다음에도 선택한 것을 바로 열기        [선택한 것 열기]
```

- ⋯ : 이름 바꾸기, 연결 고치기, 연결 테스트, 서버의 askdb 끄기, 연결 지우기.
- 서버 연결 추가 (dialog): 이름 / 서버 (`ssh` 뒤에 쓰는 이름, 예: `analysis01` 또는 `me@10.0.3.7`) / 포트 (비워 두면
  ssh 설정대로) / 서버의 askdb 위치 (기본 `.local/bin/askdb`) / ☐ 창을 닫아도 서버에서 계속 실행 /
  [연결 테스트] [저장]. Help line: "비밀번호와 키는 askdb에 저장되지 않습니다. 이 PC의 ssh 설정을 그대로 씁니다."
  연결 테스트 runs the step-one command of 3.1 and shows the rows: ssh 있음 · 서버 지문 확인됨 · 로그인됨 ·
  askdb 0.8.1 · 저장 위치 `/data/me/askdb`.
- 설정: ☐ 시작할 때 물어보기 / ☐ 로그인할 때 askdb 시작 (기본 꺼짐) / 이 PC의 저장 위치 (opens the local window's
  existing screen).

**Windows**: any number; several per connection (Ctrl+N, chat pop-outs, table view). Closing the last window of
a connection ends its link (local: `stop` after the busy question "동기화가 진행 중입니다. 끝내면 중단됩니다.";
remote: 3.3). Closing the last window of all ends the app. No tray icon in v1 (owner question 2).

**One shell per OS user**: `desktop.lock` in the config folder (`osdep.lock`), holding a loopback port and a
nonce (file 0600). A second start sends `{"nonce":…,"show":"launcher"}` and exits. **One askdb per data
folder** is unchanged: `.askdb.lock` on the PC and on the server; a second window on the same connection joins
the running link instead of starting another.

**로그인할 때 시작** (off by default; only in the packaged app):

- Windows: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, value `askdb` = `"<…>\askdb-app.exe" --login`.
- macOS: `~/Library/LaunchAgents/com.askdb.app.plist` (`RunAtLoad`, `ProgramArguments` = [exe, `--login`]).
- `--login`: open the remembered connections; if none is remembered, exit without a window; a remote that
  cannot be reached yet (VPN not up) shows the 3.5 banner and keeps retrying.
- The program folder changes at an upgrade: at each start, if the option is on and the stored path is not this
  exe, rewrite it. Turning it off deletes the value / the plist. Nothing is written elsewhere.

**WebView2 missing** (Windows 10 without the runtime; pywebview would silently fall back to MSHTML/IE):
detect before any window (registry `pv` of the Evergreen runtime, as pywebview's `_is_chromium`), never use
MSHTML. Fallback: a small native message box "askdb 창을 띄우려면 Microsoft Edge WebView2 런타임이 필요합니다.
지금은 브라우저로 엽니다." and the connection opens in Edge `--app` or the default browser through the same
link and ticket (today's `open_ui`); the link stays alive in a console-less shell with a tiny native window
[브라우저로 다시 열기] [끝내기]. The README names the Microsoft installer; askdb does not download it (owner
question 6). macOS always has WKWebView.

## 9. Personal AI CLIs (design-cli-backends §12) on a server

§12 allows the Claude Code / Codex connections only as "the person's own account, on the person's own PC",
refuses them when there is no interactive desktop (`osdep.has_desktop()`), and says a server edition must not
register them at all.

What that means here: an askdb daemon on a Linux server has no desktop, so those connections are already
refused there; and they should be. The CLI would run on the server with the person's subscription login stored
on a machine that administrators and backups can read, started from a process nobody sits at, which is the
"server" case the vendors' terms were read against, not the "own PC" case.

Proposal:

1. **Remote connection: the app connections are absent**, by the rule §12.2(4) already gives. The daemon starts
   with them unregistered (as `ASKDB_EXTERNAL_APPS=off`), the settings API does not list them, a saved choice is
   ignored with "서버에서 실행 중인 askdb에서는 앱 연결을 쓸 수 없습니다. 이 PC의 askdb에서 쓰거나, 직접 연결·
   OpenCode를 쓰세요." Remote askdb uses 직접 연결 (API key in the server's vault) or OpenCode on the server.
2. **Local connection in the desktop app: unchanged**, they work; the pywebview window is an interactive desktop.
   `has_desktop()` must be true for the local child started by the shell on Windows and macOS (it is: same
   session).
3. Not proposed now: running the CLI on the PC against the server's data through a reverse tunnel. It would keep
   "own PC, own account" but sends the server's query results through the PC to the vendor and doubles the
   moving parts. Owner question 7.

Tests: a daemon never spawns `claude`/`codex` (fake CLI log stays empty); the settings list of a daemon has no
app connections; the local child of the shell still offers them.

## 9a. The window layer is thin and replaceable (WebView2 first, Qt only if it fails)

Owner decision: build on pywebview/WebView2 now; move to Qt later only if this does not work out. So:

- **Every `import webview` and every `window.native` touch is in one module, `askdb/winlayer.py`.** A test greps
  the package: no other file names `webview`, `clr`, `WebView2` or `AppKit`.
- Its whole surface, which `shell.py` and nothing else uses:

  ```
  available() -> (ok, reason)                 # WebView2 runtime present, version
  run(on_ready, storage: Path, menu: list[MenuItem])        # blocks on the main thread
  open(url, title, size, place, zoom, background, on_open_request, on_title, on_closing, on_closed) -> Win
  Win.load(url) / .eval(js) / .set_title(t) / .show() / .close() / .zoom / .geometry
  quit()
  ```

  `on_open_request(url, features)` and `on_title` are what the shim's bridge calls arrive as; the shim and the
  bridge wiring live inside `winlayer` too, because how a page reaches the host is the backend's business.
- Everything else (links, ssh, daemon, launcher page, `desktop.json`, login start, tickets) knows nothing about
  the window toolkit and would not change.

**What a Qt WebEngine backend would take** (not built now; a second `winlayer_qt.py` with the same surface):

- Binding: **PySide6 (LGPL-3.0)**, not PyQt6 (GPL or a paid licence), in a sold product. LGPL duties: ship the
  licence texts and the Qt/Chromium third-party notices, say that Qt is used, and leave the Qt libraries
  replaceable (PyInstaller one-folder with the Qt DLLs as separate files does that; never one-file, never
  static). A new install and licence approval is needed, as it was for pywebview and pythonnet.
- Size: Qt WebEngine bundles its own Chromium: about +150–200 MB unpacked on Windows, against ~10 MB for
  pywebview + pythonnet. No WebView2 runtime needed any more (the missing-runtime fallback goes away).
- Work, about 4–5 days: `QWebEngineView` per window with one shared `QWebEngineProfile` (persistent cookies and
  storage path); `createWindow` override replaces the `window.open` half of the shim (Qt gives real popups, so
  `openLater` needs no fake object); `downloadRequested` → save dialog; `QWebChannel` or `runJavaScript` for
  title and unsaved flag; `QAction` shortcuts for 7.1; printing through `QWebEnginePage.printToPdf`/`print`;
  PyInstaller hooks for `QtWebEngineProcess` and resources; macOS signing of the helper app.
- Rendering: it is Chromium on both OSes, so macOS would match **Chrome**, no longer Safari; its Chromium is
  months behind Edge, so 7.2's "same engine as the browser" becomes "close", and the probe/pixel runs must be
  redone. Proprietary codecs are absent (askdb plays none).
- Reasons that would justify the move: pythonnet or WebView2 not startable on company PCs (policy, antivirus),
  WebView2 runtime not installable there, or WKWebView gaps on macOS (find, print, blob downloads) that matter.

## 10. Files

| file | change | about |
|---|---|---|
| `askdb/winlayer.py` (new) | the only module that imports pywebview: windows, menu, shim injection, bridge, native WebView2 settings, runtime check (section 9a) | 260 lines |
| `askdb/shell.py` (new) | which windows exist, per-connection links, close questions, launcher actions, WebView2-missing fallback; toolkit-free | 220 |
| `askdb/link.py` (new) | `LocalLink`, `SshLink`: helper process, control protocol, retry, stderr → message table, host rule | 330 |
| `askdb/remote.py` (new) | daemon start, `ctl.sock` server, `attach` relay, `status`/`stop`/`ticket`/`set-data`, idle exit, run folder | 260 |
| `askdb/deskconf.py` (new) | `desktop.json` read/write (atomic, 0600), `desktop.lock`, second-start message | 140 |
| `askdb/static/launcher.html`, `launcher.js` (new) | 연결 선택, dialogs, with the app's CSS and `ui.js` | 240 |
| `askdb/shim.js` (new, package data, not under `static`) | section 7 | 70 |
| `askdb/web.py` | `serve(..., control=, uds=)`: no token print, Unix socket, `Guard` front set and cookie name, `/api/status` says `remote: host` | +70 |
| `askdb/osdep.py` | `ssh_path()`, `no_window_options()`, `login_start(on, exe)`, `webview2_version()`, `open_terminal(command)` | +110 |
| `askdb/cli.py` | `app`, `remote attach|status|stop|ticket|set-data`, `web --control-stdio` | +50 |
| `askdb/backends.py` | app connections unregistered in a daemon (section 9) | +10 |
| `exe/askdb.spec`, `exe/entry.py` | second EXE `askdb-app` (`console=False`, icon, DPI manifest), pywebview + pythonnet + `clr_loader` hidden imports and the WebView2 loader DLLs; macOS `.app` bundle | +40 |
| `pyproject.toml` | extra `desktop = ["pywebview>=6.2,<7"]` (not a core dependency: the Linux server build leaves it out) | +1 |
| `README.md`, `exe/README.txt` | 데스크톱 앱, 서버에서 쓰기, 아직 확인되지 않은 것 | |

`desktop.py` (the console double-click path) stays as it is: it is the fallback way in.

## 11. Tests

Automatic, no network, on the three CI OSes where they apply:

- **Fake ssh**: a script named `ssh` on `PATH` that records its arguments and runs `askdb remote attach` locally
  against a temp home. With it: first connect (two steps), reconnect with same and with new `instance`, each
  stderr line of 3.5 → its message, port busy → next port, kill the fake → retries with the stated delays (clock
  injected).
- **Arguments**: the recorded command line and environment never contain a ticket or token; `BatchMode`,
  `StrictHostKeyChecking=yes` always present; no `accept-new` anywhere in the package (grep test).
- **Host rule**: `github.com`, `GitHub.com.`, `gist.github.com`, an alias whose `ssh -G` says github.com → refused;
  `10.0.3.7`, `db01`, `me@host.corp.local` → accepted; `-oProxyCommand=…`, a name with a space → refused.
- **Daemon** (POSIX): sockets and log are 0600 in a 0700 folder; `/tmp` fallback refuses a symlink or a folder
  of another mode; stale socket replaced; second `attach` joins; `stop` refuses while busy; idle exit; nothing
  printed or logged contains the token (search the log and stdout for it); `Guard` refuses a `Host` not in the
  front set; no app connections (section 9).
- **Local link**: `web --control-stdio` hello, ticket works once, no `?token=` line on stdout, `.askdb.lock`
  held message passes through.
- **deskconf**: atomic write, 0600, unknown keys kept, second start hands over, login-start on/off writes and
  removes exactly one registry value / one plist (registry and `launchctl` faked through `osdep`).
- **Shim** (Playwright against the real UI with a fake `pywebview.api`): chat pop-out, `openLater`, table link,
  external address after the dialog, title, unsaved flag; sandboxed previews cannot call the bridge.
- **Layer boundary**: only `winlayer.py` imports or names the toolkit (grep test); `shell.py` is tested with a
  fake `winlayer`.
- **winlayer** with a fake `webview` module: settings passed (`text_select`, `ALLOW_DOWNLOADS`, storage path, not
  private, no debug, no debugging port in release), window sizes, close flow, WebView2 missing → fallback path.
- **Probe** of 7.2 run browser-vs-browser in CI to keep the script itself honest.

## 12. Only a real Windows PC and a real Linux server can verify

Windows PC (company PC, Windows 10 and 11):

1. S1: `ssh.exe -L 127.0.0.1:L:/home/me/.local/state/askdb/run/http.sock` works with the in-box OpenSSH.
2. pythonnet + WebView2 start from the PyInstaller bundle; antivirus/SmartScreen behaviour of `askdb-app.exe`.
3. Cookie shared between windows; `BroadcastChannel`; downloads incl. blob; file picker; drag-and-drop; clipboard;
   print; context menu; accelerator keys of 7.1; Korean IME in every editor.
4. DPI 100/125/150 % and two monitors; the pixel and probe runs of 7.2 against Edge.
5. WebView2 missing fallback (a Windows 10 image without the runtime); MSHTML never used.
6. HKCU Run start after a real sign-out/sign-in; path rewrite after an upgrade.
7. ssh-agent service with a passphrase key; first-contact and changed-host-key messages (real stderr text, in
   Korean Windows too: match on exit status and stable English fragments, confirm they are not localised).
8. Sleep/resume, VPN drop, Wi-Fi change → banner and automatic return; a second local account cannot take `L`.

Linux server (a company-like one: RHEL 8/9 or Ubuntu 22.04, home on NFS if customers have that):

1. The PyInstaller Linux build starts (glibc), DuckDB works on the server's file system.
2. Unix sockets in the home folder (NFS) or the `/tmp` fallback; `.askdb.lock` on that file system.
3. Daemon survives logout; `KillUserProcesses`; `AllowStreamLocalForwarding` off → the stated message.
4. Outbound AI calls from the server (proxy, firewall); OpenCode on the server.
5. A sync that takes an hour while the PC sleeps; two PCs attaching to the same daemon in turn.

macOS (can be done on the development Mac): WKWebView downloads, print, popups, cookie sharing, Cmd keys,
LaunchAgent, the eye check against Safari.

Until done, the README lists each under "아직 확인되지 않은 것", per the quality bar.

## 13. Order and size

About 1,750 lines of product code and 900 of tests; roughly 9 working days plus the real-machine passes.

| step | content | days | gate |
|---|---|---|---|
| S1 | spike on a real Windows PC + Linux box: socket forward, pywebview in the frozen exe, DPI manifest | 0.5 | decides 3.4 vs 3.6 |
| 1 | `web.py` control mode + `link.LocalLink` + `winlayer.py` + `shell.py` one local window (settings of section 7 table) | 2 | local app usable; browser path untouched (full test suite green) |
| 2 | shim + bridge: popups, table window, downloads, title, close question, keys and menu | 1.5 | every row of the section 7 table on macOS |
| 3 | `remote.py` daemon + `SshLink` + error table + reconnect | 2 | fake-ssh tests; a real server by hand |
| 4 | launcher, `desktop.json`, single shell, several windows, remembered choice | 1.5 | |
| 5 | login start, WebView2 fallback, packaging (`askdb-app`, Linux tarball), READMEs | 1 | |
| 6 | side-by-side probe and pixel runs; real Windows and server lists of section 12 | 1 + waits | release note says what is still 미검증 |

Steps 1–2 are shippable alone (local desktop app); 3–4 add the server.

## 14. Owner questions, with defaults

1. **Server side listens on a Unix socket, not a port** (other accounts on the server cannot even connect).
   Default: yes, with the 3.6 fallback only if the Windows spike fails.
2. **Tray icon / keep running with no window?** Default: no in v1. Closing the last window ends the app; the
   local askdb stops; scheduled sync on the PC runs only while a window is open. (A tray needs one more
   dependency.) With login start on, the remembered windows simply open.
3. **Remote askdb after the window closes.** Default: stops after 10 idle minutes; stays while a job runs; a
   per-connection switch keeps it running always.
4. **Password or passphrase box inside askdb** (through `SSH_ASKPASS`, typed each time, never stored)?
   Default: no; ssh-agent or a terminal, so askdb never sees a secret.
5. **App installs/upgrades askdb on the server by itself** (scp of the Linux build)? Default: no in v1; the
   README's four commands.
6. **WebView2 missing: download the runtime for the person?** Default: no; say what to install and open in the
   browser meanwhile.
7. **Personal AI CLI with server data** (CLI on the PC, data on the server)? Default: not offered; remote uses
   직접 연결 or OpenCode. Include the question in the written questions to the vendors if it matters commercially.
8. **Attach the app to an askdb started from a terminal on the same PC?** Default: no; the lock message names
   the port.
9. **macOS find-in-page (Cmd+F) outside the wiki** is missing in WKWebView. Default: accept and document; build
   an in-page find later if asked.
10. **Zoom kept per connection.** Default: yes.
11. **Qt fallback** (section 9a): not built. If needed later: PySide6 (LGPL) only, +150–200 MB, a new install
    approval. Default: decide after the real-Windows pass of section 12.
