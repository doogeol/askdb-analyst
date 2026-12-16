"""The desktop app: which windows exist and which connection each one shows. It serves no data:
every connection is an askdb of its own, reached through `link`, shown by `winlayer`
(docs/design-desktop-app.md §1, §8). Knows no window toolkit."""
from __future__ import annotations

import threading
import time
import traceback
import unicodedata
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from . import backends, deskconf, launchpad, link, location, osdep, winlayer
from .link import LinkError, LocalLink, SshLink

LOCAL_LABEL = "이 PC"
LAUNCHER = (720, 640)
POPUP = (1180, 820)  # a window a page opens without saying how large
UNSAVED = "저장하지 않은 내용이 있습니다. 닫을까요?"
UNSAVED_RELOAD = "저장하지 않은 내용이 있습니다. 새로 고칠까요?"
RUNNING = "{what}. 끝내면 중단됩니다. 닫을까요?"
STOP_SERVER = "서버의 askdb를 끕니다. {what} 계속할까요?"
DROPPED = "서버와 연결이 끊겼습니다. 다시 연결하는 중… ({attempt}번째)"
NO_WINDOW = ("{why}\n\nMicrosoft 의 'Edge WebView2 런타임'을 설치하면 askdb 창으로 열립니다. 지금은 브라우저로 엽니다.")
AGAIN = "askdb 를 브라우저로 쓰는 중입니다.\n\n예: 브라우저로 다시 열기\n아니요: askdb 끝내기"
SERVER_ENDED = "이 PC의 askdb가 예기치 않게 끝났습니다. 창을 모두 닫고 다시 여세요."
RESTARTED = "서버의 askdb가 다시 시작되었습니다. 새로 고치면 다시 연결됩니다."


class Conn:
    """One connection and the windows that show it."""

    def __init__(self, ident: str, label: str, link=None, host: str = ""):
        self.id, self.label, self.link, self.host = ident, label, link, host
        self.failed = self.connecting = False
        self.windows: list = []
        self.up = False  # the link is connected and hands out tickets
        self.paths: dict = {}  # window -> where it goes once it is connected and signed in
        self.banner = ""
        self.saved: dict = {}  # window -> the last file it downloaded
        self.titles: dict = {}  # window -> the title its page has

    def title(self, page: str = "") -> str:
        if self.host:  # a window on a server always says where it is
            return f"{page if page and page != 'askdb' else 'askdb'} — {self.label} ({self.host})"
        return f"{page} — {self.label}" if page and page != "askdb" else f"askdb — {self.label}"


def popup_size(features: str) -> tuple[int, int]:
    """The size a page asked for in `window.open`."""
    given = dict(part.strip().partition("=")[::2] for part in str(features).split(","))
    sizes = []
    for name, default in zip(("width", "height"), POPUP):
        value = given.get(name, "")
        sizes.append(max(400, min(4000, int(value))) if value.isdigit() else default)
    return sizes[0], sizes[1]


def _open_ui(url: str, window: str) -> None:
    from .web import open_ui

    open_ui(url, window)


class Shell:
    def __init__(self, layer=winlayer, local=LocalLink, folder: Path | None = None, browser=webbrowser.open,
                 ssh=SshLink, open_ui=None):
        self.layer, self.local, self.ssh, self.browser = layer, local, ssh, browser
        self.open_ui = open_ui or _open_ui
        self.folder = Path(folder) if folder else backends.settings_path().parent
        self.conns: dict[str, Conn] = {}
        self.lock = threading.RLock()
        self.config = deskconf.Config(self.folder)
        self.instance = deskconf.Instance(self.folder)
        self.errors: dict[str, dict] = {}  # connection -> why it could not be opened, for the launcher
        self.launcher = self.pad = None
        self.at_login = False
        self.wait = time.sleep

    def run(self, login: bool = False) -> None:
        """Until the last window is closed. A second start of the app tells the first to show 연결 선택."""
        ok, why = self.layer.available()
        if not ok:
            if not osdep.browser_can_stand_in():  # macOS always has its web view; from source, say what is missing
                raise SystemExit(why)
            self.in_the_browser(why)
            return
        if not self.instance.acquire(self.on_show):
            if not self.instance.hand_over():
                raise SystemExit("askdb 앱이 이미 실행 중이지만 응답하지 않습니다. 그 창을 닫고 다시 실행하세요.")
            return
        try:
            self.start(login)
        finally:
            self.shutdown()

    def in_the_browser(self, why: str) -> None:
        """No window can be made (WebView2 is missing): the same askdb through the same links, shown by
        the browser, with a system message box to open it again or to end it. Never Internet Explorer."""
        def show(link) -> None:
            self.open_ui(link.ticket_url(), "app")

        def again(what: str = "") -> None:
            for link in links:
                show(link)
        if not self.instance.acquire(again):
            self.instance.hand_over()
            return
        links = []
        try:
            for ident in self.config.remembered() or [deskconf.LOCAL_ID]:
                entry = self.config.get(ident)
                one = self.local() if entry["kind"] == "local" else self.ssh(
                    dict(entry), save=self.save_entry, taken=self.taken_ports)
                try:
                    one.connect()
                except LinkError as exc:
                    osdep.ask_box(exc.message, question=False)
                    continue
                links.append(one)
            if links:
                osdep.ask_box(NO_WINDOW.format(why=why), question=False)
                again()
                while osdep.ask_box(AGAIN):
                    again()
        finally:
            for one in links:
                one.close()
            self.instance.release()

    def keep_login_start(self) -> None:
        """An upgrade puts the program in another folder: the sign-in entry follows it."""
        if self.config.login_start and osdep.login_start_possible():
            try:
                if osdep.login_start_stored() != osdep.executable():
                    osdep.set_login_start(True, osdep.executable())
            except OSError:
                traceback.print_exc()

    def start(self, login: bool) -> None:
        self.at_login = login
        self.keep_login_start()
        wanted = self.config.remembered()
        if login and not wanted:
            return
        asking = not login and (self.config.first_run or self.config.ask_at_start or not wanted)
        conns = []
        if asking:
            self.make_launcher()
        else:
            for ident in wanted:
                conns.append(self.connection(ident, self.config.get(ident)))
                self.open_window(conns[-1])

        def ready() -> None:
            if asking:
                self.launcher.load(self.pad.url)
            for conn in conns:
                threading.Thread(target=self.connect, args=(conn,), daemon=True).start()
        self.layer.run(ready, self.folder / "webview", self.menu())

    def shutdown(self) -> None:
        with self.lock:
            conns, self.conns = list(self.conns.values()), {}
        for conn in conns:
            conn.link.close()
        if self.pad is not None:
            self.pad.stop()
            self.pad = None
        self.instance.release()

    def on_show(self, what: str) -> None:
        if what == "launcher":
            self.show_launcher()

    # --- connections ----------------------------------------------------------------------------

    def connection(self, ident: str, entry: dict | None = None) -> Conn:
        """The running connection, or a new one: a second window joins it (design §8). `entry` is
        a saved server connection; without one, this PC."""
        with self.lock:
            conn = self.conns.get(ident)
            if conn is None:
                if entry is None or entry.get("kind") == "local":
                    conn = Conn(ident, LOCAL_LABEL, self.local())
                    conn.link.on_lost = lambda link, conn=conn: self.lost(conn, SERVER_ENDED)
                else:
                    conn = Conn(ident, str(entry.get("label") or entry["host"]), host=entry["host"])
                    conn.link = self.ssh(dict(entry), on_event=lambda name, **given: self.event(conn, name, **given),
                                         save=self.save_entry, taken=self.taken_ports)
                self.conns[ident] = conn
            return conn

    def open_connection(self, ident: str) -> None:
        """From 연결 선택: the window that is there, or a new one and its link."""
        entry = self.config.get(ident)
        if entry is None:
            raise ValueError("없는 연결입니다.")
        with self.lock:
            conn = self.conns.get(ident)
        if conn is not None and conn.windows:
            conn.windows[0].show()
            return
        self.errors.pop(ident, None)
        conn = self.connection(ident, entry)
        self.open_window(conn)
        threading.Thread(target=self.connect, args=(conn,), daemon=True).start()

    def save_entry(self, entry: dict) -> None:
        """A server connection learnt its local port or socket."""
        self.config.update(entry["id"], local_port=entry.get("local_port"), socket=entry.get("socket"))

    def taken_ports(self) -> set[int]:
        with self.lock:
            running = {conn.link.port for conn in self.conns.values() if conn.link and conn.link.port}
        return running | {entry.get("local_port") for entry in self.config.servers()}

    def open_window(self, conn: Conn, path: str = "/", size=None):
        saved = self.config.place(conn.id)
        with self.lock:
            first = not conn.windows
        given = dict(saved) if first else {key: saved[key] for key in ("zoom",) if key in saved}
        if size:
            given["size"] = size
        window = self.layer.open(
            conn.title(), on_message=lambda win, name, args: self.message(conn, win, name, args),
            on_closing=lambda win: self.close_window(conn, win), on_closed=lambda win: self.gone(conn, win),
            on_saved=lambda win, path: self.saved(conn, win, path), **given)
        with self.lock:
            conn.windows.append(window)
            conn.paths[window] = path
            up = conn.up
        if up:  # its cookie is already in the windows' common store
            window.load(conn.link.base + conn.paths.pop(window))
        return window

    def connect(self, conn: Conn) -> bool:
        """Bring the link up and load what its windows are waiting for. Blocks: never on the toolkit's thread."""
        attempt, conn.connecting = 0, True
        try:
            while True:
                try:
                    hello = conn.link.connect()
                    break
                except LinkError as exc:
                    # At sign-in the network or the VPN may not be up yet: keep the window and try on.
                    if not (self.at_login and getattr(exc, "retry", False) and self.alive(conn)):
                        self.not_opened(conn, exc)
                        return False
                    attempt += 1
                    for window in list(conn.windows):
                        window.message(f"{exc.message}\n다시 시도하는 중… ({attempt}번째)")
                    self.wait(link.RETRY_SECONDS[min(attempt, len(link.RETRY_SECONDS)) - 1])
                    if not self.alive(conn):
                        return False
            if not self.alive(conn):  # its windows were closed while connecting
                conn.link.close()
                return False
            if conn.host and hello:
                self.config.update(conn.id, version=hello.get("version"))
            self.errors.pop(conn.id, None)
            self.sign_in(conn)
            return True
        except LinkError as exc:
            self.not_opened(conn, exc)
            return False
        finally:
            conn.connecting = False

    def alive(self, conn: Conn) -> bool:
        with self.lock:
            return self.conns.get(conn.id) is conn and bool(conn.windows)

    def not_opened(self, conn: Conn, exc: LinkError) -> None:
        """A connection that could not be made: 연결 선택 says why, beside the way to try again."""
        if not self.alive(conn):
            return
        self.errors[conn.id] = {"code": exc.code, "message": exc.message}
        self.show_launcher()  # before the windows go: closing the last one would end the app
        for window in list(conn.windows):
            window.close()

    def sign_in(self, conn: Conn) -> None:
        """Every window gets a ticket of its own: at first, and when the server's askdb is a new one."""
        with self.lock:
            conn.up = True
            windows = list(conn.windows)
        for window in windows:
            path = conn.paths.get(window, "/")
            if path.startswith("/#") or path == "/":
                conn.paths.pop(window, None)
                window.load(conn.link.ticket_url() + path[1:])
            else:  # the ticket's redirect would drop `?table`: go there once signed in
                window.load(conn.link.ticket_url())

    def lost(self, conn: Conn, message: str) -> None:
        """A connection that was up and will not come back by itself: the pages stay."""
        conn.failed, conn.banner = True, message
        for window in list(conn.windows):
            window.tell("banner", message)

    def retry(self, conn: Conn) -> None:
        """[지금 다시 연결]"""
        if conn.link.kind != "ssh":
            return
        if not conn.failed:
            conn.link.retry_now()
        elif not conn.connecting:
            conn.connecting = True
            threading.Thread(target=self.reconnect, args=(conn,), daemon=True).start()

    def reconnect(self, conn: Conn) -> None:
        before = conn.link.instance
        try:
            conn.link.connect()
        except LinkError as exc:
            self.lost(conn, exc.message)
        else:
            conn.failed = False
            self.event(conn, "restored", changed=conn.link.instance != before)
        finally:
            conn.connecting = False

    def event(self, conn: Conn, name: str, **given) -> None:
        """What a server connection reports, from its own thread."""
        if name == "dropped":
            conn.banner = f"{DROPPED.format(attempt=given['attempt'])} {given['message']}"
            for window in list(conn.windows):
                window.tell("banner", conn.banner)
        elif name == "restored":
            conn.banner = ""
            if given["changed"]:  # the daemon was restarted: the old cookie is no longer good
                self.restarted(conn)
            else:  # the page was never left, so unsaved text is still there
                for window in list(conn.windows):
                    window.tell("banner", None)
        elif name == "failed":
            self.lost(conn, given["message"])
        elif name == "notice":
            for window in list(conn.windows):
                window.tell("say", given["message"])

    def restarted(self, conn: Conn) -> None:
        for window in list(conn.windows):
            where = urlsplit(window.location())
            path = (where.path or "/") + (f"?{where.query}" if where.query == "table" else "") \
                + (f"#{where.fragment}" if where.fragment else "")
            if window.dirty() and not window.confirm(UNSAVED_RELOAD):
                conn.banner = RESTARTED
                window.tell("banner", RESTARTED)
                continue
            conn.paths[window] = path
            if path.startswith("/#") or path == "/":
                conn.paths.pop(window)
                window.load(conn.link.ticket_url() + path[1:])
            else:
                window.load(conn.link.ticket_url())

    def loaded(self, conn: Conn, window) -> None:
        """A page is up: tell it where it is, and take it where it was going."""
        if conn.host:
            window.tell("server", conn.host)
        if conn.banner:
            window.tell("banner", conn.banner)
        if conn.up and window in conn.paths:
            window.load(conn.link.base + conn.paths.pop(window))

    def new_window(self, conn: Conn, path: str = "/", size=None):
        return self.open_window(conn, path, size)

    def gone(self, conn: Conn, window) -> None:
        """A window has closed; the last one of a connection ends its link."""
        with self.lock:
            if window in conn.windows:
                conn.windows.remove(window)
            for kept in (conn.saved, conn.titles, conn.paths):
                kept.pop(window, None)
            last = not conn.windows and self.conns.get(conn.id) is conn
            if last:
                del self.conns[conn.id]
        if last:
            conn.link.close()

    def stop_server(self, conn: Conn, window) -> None:
        """서버의 askdb 끄기: asked first when it is working."""
        if conn.link.kind != "ssh":
            return
        try:
            what = ", ".join(conn.link.status().get("text", []))
            if what and not window.confirm(STOP_SERVER.format(what=f"{what}.")):
                return
            conn.link.closing = True  # its end is wanted: no reconnecting
            conn.link.stop(force=True)
        except LinkError as exc:
            window.tell("say", exc.message)
            return
        for other in list(conn.windows):
            other.close()

    # --- closing --------------------------------------------------------------------------------

    def busy(self, conn: Conn) -> str | None:
        """What the local askdb of `conn` is doing and would lose; a server's askdb goes on."""
        if conn.link.kind != "local":
            return None
        try:
            found = conn.link.status()
        except LinkError:
            return None
        return ", ".join(found.get("text", [])) or None

    def may_close(self, conn: Conn, window) -> bool:
        if window.dirty() and not window.confirm(UNSAVED):
            return False
        if len(conn.windows) == 1:
            what = self.busy(conn)
            if what and not window.confirm(RUNNING.format(what=what)):
                return False
        return True

    def close_window(self, conn: Conn, window) -> None:
        if self.may_close(conn, window):
            if len(conn.windows) == 1:
                self.keep_place(conn, window)
            window.close()

    def quit(self, *_) -> None:
        """Every window's question first; one "no" keeps the app open."""
        with self.lock:
            open_now = [(conn, list(conn.windows)) for conn in self.conns.values()]
        for conn, windows in open_now:
            for window in windows:
                if window.dirty():
                    window.show()
                    if not window.confirm(UNSAVED):
                        return
            what = self.busy(conn)
            if what and windows and not windows[0].confirm(RUNNING.format(what=what)):
                return
        for conn, windows in open_now:
            if windows:
                self.keep_place(conn, windows[0])
            for window in windows:
                window.close()
        if self.launcher is not None:
            self.launcher.close()

    # --- what a page asks of the host -------------------------------------------------------------

    def message(self, conn: Conn, window, name: str, args: list):
        if name == "open":
            self.open_url(conn, str(args[0]), str(args[1]) if len(args) > 1 else "")
        elif name == "title":
            conn.titles[window] = str(args[0])[:200]
            window.set_title(conn.title(conn.titles[window]))
        elif name == "close":
            self.close_window(conn, window)
        elif name == "new_window":
            self.new_window(conn)
        elif name == "reload":
            self.reload(window)
        elif name == "quit":
            self.quit()
        elif name == "reveal":
            path = conn.saved.get(window)  # only what this window saved: the page names no path
            if path:
                osdep.reveal(path)
        elif name == "loaded":
            self.loaded(conn, window)
        elif name == "retry":
            self.retry(conn)
        elif name == "launcher":
            self.show_launcher()
        elif name == "pick":
            return self.pick(conn, window, args[0] if args else None)
        else:
            raise ValueError(f"unknown: {name}")

    def pick(self, conn: Conn, window, given) -> dict:
        """The system's file or folder dialog over this window. Only for this PC's askdb: a server's
        page names paths of the server, which a dialog here cannot show."""
        if conn.host:
            raise ValueError("다른 PC의 askdb 에서는 이 PC의 선택 창을 쓸 수 없습니다.")
        given = given if isinstance(given, dict) else {}
        kind = given.get("kind")
        if kind not in ("folder", "file", "files", "save"):
            raise ValueError("kind 는 folder, file, files, save 중 하나입니다.")
        title, initial = given.get("title"), given.get("initial")
        filters = given.get("filters") if isinstance(given.get("filters"), list) else []
        name = given.get("name")
        found = window.pick(kind, str(title)[:100] if isinstance(title, str) else "",
                            str(initial)[:1000] if isinstance(initial, str) else "", filters[:10],
                            str(name)[:255] if isinstance(name, str) else "")
        if not found:
            return {"status": "cancelled"}
        return {"status": "picked", "paths": [unicodedata.normalize("NFC", str(path)) for path in found]}

    def open_url(self, conn: Conn, url: str, features: str = "") -> None:
        """A page's `window.open`: askdb's own addresses in a window, others in the browser."""
        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" == conn.link.base:
            path = url[len(conn.link.base):] or "/"
            self.new_window(conn, path, popup_size(features))
        elif winlayer.external(url):
            self.browser(url)

    def saved(self, conn: Conn, window, path: str) -> None:
        conn.saved[window] = path
        window.tell("saved", Path(path).name)

    def reload(self, window) -> None:
        if not window.dirty() or window.confirm(UNSAVED_RELOAD):
            window.run("location.reload()")

    def open_in_browser(self, conn: Conn) -> None:
        try:
            self.browser(conn.link.ticket_url())
        except LinkError:
            traceback.print_exc()

    # --- the menu bar (macOS; elsewhere the shim sends the keys) ----------------------------------

    def of(self, window) -> Conn | None:
        with self.lock:
            return next((conn for conn in self.conns.values() if window in conn.windows), None)

    def menu(self) -> list:
        def on(action):
            def run(window):
                conn = self.of(window)
                if conn is not None:
                    action(conn, window)
            return run

        def zoom(step):
            def change(conn, window):
                window.zoom(step)
                self.keep_place(conn, window)
            return on(change)

        def close(window):
            if window is not None and window is self.launcher:
                window.close()
            else:
                on(self.close_window)(window)

        item = self.layer.MenuItem
        return [
            item("새 창", "n", on(lambda conn, window: self.new_window(conn))),
            item("연결 선택", "N", lambda window: self.show_launcher()),
            item("창 닫기", "w", close),
            item("새로 고침", "r", on(lambda conn, window: self.reload(window))),
            item("인쇄", "p", on(lambda conn, window: window.run("window.print()"))),
            item("뒤로", "[", on(lambda conn, window: window.run("history.back()"))),
            item("앞으로", "]", on(lambda conn, window: window.run("history.forward()"))),
            item("확대", "=", zoom(1)),
            item("축소", "-", zoom(-1)),
            item("실제 크기", "0", zoom(0)),
            item("브라우저에서 열기", "", on(lambda conn, window: self.open_in_browser(conn))),
            item("서버의 askdb 끄기", "", on(self.stop_server)),
            item("askdb 끝내기", "q", self.quit),
        ]


    def keep_place(self, conn: Conn, window) -> None:
        try:
            self.config.keep_place(conn.id, window.geometry(), window.zoom())
        except OSError:
            traceback.print_exc()

    # --- 연결 선택 -------------------------------------------------------------------------------

    def make_launcher(self):
        with self.lock:
            if self.launcher is None:
                if self.pad is None:
                    self.pad = launchpad.Server().start()
                self.launcher = self.layer.open(
                    "askdb — 연결 선택", size=LAUNCHER, on_message=self.launcher_message,
                    on_closing=lambda win: win.close(), on_closed=self.launcher_gone)
            return self.launcher

    def show_launcher(self) -> None:
        with self.lock:
            there = self.launcher
            window = self.make_launcher()
        if there is None:
            window.load(self.pad.url)
        else:
            window.show()
            window.run("window.dispatchEvent(new CustomEvent('askdb:state'))")

    def launcher_gone(self, window) -> None:
        with self.lock:
            if self.launcher is window:
                self.launcher = None

    def state(self) -> dict:
        """What 연결 선택 shows."""
        rows = []
        place = location.resolve(None, osdep.frozen())
        for entry in self.config.connections():
            error = self.errors.get(entry["id"])
            if entry["kind"] == "local":
                rows.append({"id": entry["id"], "kind": "local", "label": LOCAL_LABEL, "sub": str(place.path),
                             "error": error})
                continue
            version = entry.get("version")
            sub = f"{entry['host']} · " + ("연결 안 됨" if error else f"서버 {version}" if version else "아직 연결하지 않음")
            rows.append({**{key: entry.get(key) for key in ("id", "label", "host", "port", "askdb", "keep_running")},
                         "kind": "ssh", "sub": sub, "error": error})
        remembered = self.config.remembered()
        return {"connections": rows, "picked": remembered or [deskconf.LOCAL_ID],
                "remember": self.config.first_run or not self.config.ask_at_start,
                "settings": {"ask_at_start": self.config.ask_at_start, "login_start": self.config.login_start,
                             "login_available": osdep.login_start_possible()},
                "data_path": str(place.path)}

    def launcher_message(self, window, name: str, args: list):
        """The functions of 연결 선택; no other window can ask them."""
        if name in ("title", "loaded"):
            return None
        if name == "state":
            return self.state()
        if name in ("open", "open_one"):
            wanted = [str(ident) for ident in (args[0] if name == "open" else [args[0]])]
            if name == "open":
                self.config.set(open=wanted, ask_at_start=args[1] is not True)
            for ident in wanted:
                self.open_connection(ident)
            if wanted:
                window.close()
            return None
        if name == "save":
            self.config.put(dict(args[0]))
            return self.state()
        if name == "remove":
            ident = str(args[0])
            with self.lock:
                conn = self.conns.get(ident)
            for other in list(conn.windows if conn else []):
                other.close()
            self.config.remove(ident)
            self.errors.pop(ident, None)
            return self.state()
        if name == "settings":
            return self.change_settings(dict(args[0]))
        if name == "test":
            return self.test(dict(args[0]))
        if name == "browser":
            with self.lock:
                conn = self.conns.get(str(args[0]))
            if conn is None or not conn.up:
                raise ValueError("먼저 ‘열기’로 연 뒤에 브라우저로 열 수 있습니다.")
            self.open_in_browser(conn)
            return None
        if name == "stop_server":
            return self.stop_from_launcher(window, str(args[0]))
        if name == "terminal":
            return self.terminal(self.config.get(str(args[0])) or {})
        if name == "terminal_host":
            return self.terminal(dict(args[0]))
        if name == "close":
            window.close()
            return None
        if name in ("quit", "launcher", "new_window", "reload", "retry"):
            if name == "quit":
                self.quit()
            return None
        raise ValueError(f"unknown: {name}")

    def change_settings(self, values: dict) -> dict:
        if "ask_at_start" in values:
            self.config.set(ask_at_start=values["ask_at_start"] is True)
        if "login_start" in values and osdep.login_start_possible():
            wanted = values["login_start"] is True
            try:
                osdep.set_login_start(wanted, osdep.executable())
            except OSError as exc:
                raise ValueError(f"로그인할 때 시작을 바꾸지 못했습니다 ({exc.strerror or type(exc).__name__}).") from None
            self.config.set(login_start=wanted)
        return self.state()

    def test(self, given: dict) -> dict:
        """연결 테스트: the first step of a connection, told row by row."""
        entry = deskconf.check({**given, "label": given.get("label") or "test"})
        passed = ["ssh 있음", "서버 지문 확인됨", "로그인됨"]
        try:
            hello = self.ssh(entry).probe()
        except LinkError as exc:
            done = {"no_ssh": 0, "host": 0, "config": 0, "path": 0, "unreachable": 1, "hostkey_unknown": 1,
                    "hostkey_changed": 1, "auth": 2}.get(exc.code, 3)
            rows = [{"ok": True, "text": text} for text in passed[:done]]
            return {"rows": [*rows, {"ok": False, "text": exc.message}],
                    "terminal": entry if exc.code == "hostkey_unknown" else None}
        if given.get("id"):
            self.config.update(str(given["id"]), version=hello.get("version"))
        rows = [*passed, f"askdb {hello.get('version', '?')}", f"저장 위치 {hello.get('data', '?')}"]
        return {"rows": [{"ok": True, "text": text} for text in rows], "terminal": None}

    def stop_from_launcher(self, window, ident: str) -> str:
        entry = self.config.get(ident)
        if entry is None or entry["kind"] != "ssh":
            raise ValueError("없는 연결입니다.")
        with self.lock:
            running = self.conns.get(ident)
        if running is not None and running.up:
            self.stop_server(running, window)
            return "서버의 askdb를 껐습니다." if not running.windows else "끄지 않았습니다."
        server = self.ssh(entry)
        found = server.stop_remote(False)
        if not found.get("stopped"):
            what = ", ".join(found.get("text", []))
            if not window.confirm(STOP_SERVER.format(what=f"{what}.")):
                return "끄지 않았습니다."
            server.stop_remote(True)
        return "서버의 askdb를 껐습니다."

    def terminal(self, entry: dict) -> None:
        """A terminal running `ssh host`, so that the person sees the fingerprint and answers ssh."""
        ssh = osdep.ssh_path()
        host, port = str(entry.get("host", "")), entry.get("port")
        link.check_host(host, port, ssh)
        command = [ssh, *(["-p", str(int(port))] if port else []), "--", host]
        if not osdep.open_terminal(command, self.folder):
            raise ValueError(f"터미널을 열지 못했습니다. 터미널에서 ssh {host} 를 실행하세요.")


def main(login: bool = False) -> None:
    Shell().run(login)
