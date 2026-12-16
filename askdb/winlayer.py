"""The window layer: the only module that imports the window toolkit (pywebview: WebView2 on
Windows, WKWebView on macOS) or touches a native window. `shell` uses nothing but what is defined
here without a leading underscore, so that another toolkit can replace this file
(docs/design-desktop-app.md §9a). The pages are askdb's own, served by askdb: nothing here draws.

A page reaches the host through `shim.js`, which is injected here: how that happens is the
toolkit's business."""
from __future__ import annotations

import html
import importlib
import json
import os
import re
import threading
import traceback
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import osdep

SIZE, MIN_SIZE = (1280, 860), (480, 600)  # the inner size of a first window, and the smallest
BACKGROUND = {False: "#FBFAF7", True: "#1B1A18"}  # app.css `--bg`, light and dark: no white flash
NO_TOOLKIT = '데스크톱 앱에는 pywebview 가 필요합니다. pip install "askdb[desktop]"'
NO_RUNTIME = "askdb 창을 띄우려면 Microsoft Edge WebView2 런타임이 필요합니다."
SHIM = Path(__file__).parent / "shim.js"
ANSWER_SECONDS = 2.0  # how long a page has to say whether it holds unsaved text
_PATTERN = re.compile(r"\*\.[A-Za-z0-9]{1,10}|\*")  # a filter pattern a page may give (pick.PATTERN)

_windows: dict[str, "Win"] = {}
_menu: list = []


@dataclass
class MenuItem:
    """A command of the menu bar (macOS). `action(window)` gets the window in front, or None."""
    title: str
    key: str = ""  # with Command; an upper-case letter also needs Shift
    action: object = None


def _toolkit():
    return importlib.import_module("webview")


def available() -> tuple[bool, str]:
    """(whether a window can be shown, why not). Asked before any window: without the WebView2
    runtime pywebview would fall back to Internet Explorer, which askdb never uses."""
    version = ""
    if osdep.WINDOWS:
        version = osdep.webview2_version() or ""
        if not version:
            return False, NO_RUNTIME
    try:
        _toolkit()
        if osdep.WINDOWS:
            importlib.import_module("clr")  # pythonnet
    except Exception as exc:  # pythonnet raises its own types when .NET cannot be started
        return False, f"{NO_TOOLKIT} ({type(exc).__name__})"
    return True, version


def dark() -> bool:
    """Whether the system asks for dark colours, for the colour behind a page not yet painted."""
    try:
        if osdep.WINDOWS:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        if osdep.macos():
            appkit = importlib.import_module("AppKit")
            return appkit.NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark"
    except Exception:
        pass
    return False


def _page(text: str = "") -> str:
    """The page a window shows before (or instead of) askdb's: the background and a plain sentence."""
    colour = dark()
    body = "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines())
    return ('<!doctype html><html lang="ko"><meta charset="utf-8"><title>askdb</title><body style="margin:0;'
            f'padding:32px;font:14px system-ui,sans-serif;background:{BACKGROUND[colour]};'
            f'color:{"#E8E5DD" if colour else "#23211D"}">{body}</body></html>')


def _fitted(webview, size: tuple[int, int]) -> tuple[int, int]:
    """`size`, or as large as the screen allows."""
    try:
        screen = webview.screens[0]
        return (max(MIN_SIZE[0], min(size[0], screen.width)), max(MIN_SIZE[1], min(size[1], screen.height)))
    except Exception:
        return size


def _on_screen(webview, place):
    """A saved place, unless the monitor it was on is gone."""
    if place is None:
        return None
    try:
        for screen in webview.screens:
            left, top = getattr(screen, "x", 0), getattr(screen, "y", 0)
            if left - 100 <= place[0] <= left + screen.width - 100 and top - 10 <= place[1] <= top + screen.height - 100:
                return place
    except Exception:
        return place
    return None


def _origin(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}"


class Win:
    """One window. Its methods may be called from any thread but the toolkit's own."""

    def __init__(self, window, size=SIZE, place=None, zoom: float = 1.0, on_message=None, on_closing=None,
                 on_closed=None, on_saved=None):
        self.window = window
        self._size, self._place, self._zoom = size, place, zoom
        self._on_message, self._on_closing = on_message, on_closing
        self._on_closed, self._on_saved = on_closed, on_saved
        self._ready = threading.Event()
        self._attached = False
        self._allowed = self._asking = False  # to close; a question about it is open
        self._answers: dict[int, tuple[threading.Event, list]] = {}
        self._turn = 0
        self.url = ""  # what `load` was last given: only pages of its origin are listened to
        self.closed = False
        window.events.loaded += self._loaded
        window.events.closing += self._closing
        window.events.closed += self._gone
        # pywebview's own channel, without its JavaScript API: that one needs eval, which the
        # pages' policy forbids, and so does its way of returning a value.
        window._functions["askdb"] = self._message
        window.evaluate_js = lambda *args, **kwargs: None

    # --- events of the toolkit ----------------------------------------------------------------

    def _loaded(self) -> None:
        if not self._attached:
            self._attached = True
            try:
                _attach(self)
            except Exception:  # the window works without it: keys, downloads' toast and exact size
                traceback.print_exc()
            self._ready.set()
        elif self.url:  # in case the engine did not run it when the document was made (it runs once)
            self.run(SHIM.read_text(encoding="utf-8"))

    def _closing(self):
        if self._allowed or self._on_closing is None:
            self.closed = True  # before the toolkit takes the page away: see `run`
            return None
        if not self._asking:  # the question needs the toolkit's thread, which is here: ask from another
            self._asking = True
            threading.Thread(target=self.ask_to_close, daemon=True).start()
        return False

    def _gone(self) -> None:
        self.closed = True
        self._ready.set()
        _windows.pop(getattr(self.window, "uid", id(self.window)), None)
        if self._on_closed is not None:
            self._on_closed(self)

    def ask_to_close(self) -> None:
        self._asking = True
        try:
            self._on_closing(self)
        finally:
            self._asking = False

    # --- the page -----------------------------------------------------------------------------

    def _message(self, message) -> None:
        try:
            name, args, ident = message["name"], list(message["args"]), message["id"]
            if name == "answer":
                found = self._answers.get(args[0])
                if found:
                    found[1].append(args[1] is True)
                    found[0].set()
                return
            if self._on_message is None or _origin(self.window.get_current_url()) != _origin(self.url):
                return
            value, error = self._on_message(self, name, args), None
        except Exception as exc:
            if not (isinstance(exc, ValueError) or hasattr(exc, "code")):  # else: a sentence for the person
                traceback.print_exc()
            value, error, ident = None, str(exc), message.get("id") if isinstance(message, dict) else None
        if type(ident) is int:
            self.run(f"window.__askdb?.reply({ident}, {json.dumps(value)}, {json.dumps(error)})")

    def run(self, script: str) -> None:
        """Run a script in the page. Nothing comes back: the page posts a message if it has to.

        Never after closing has begun: pywebview would wait for good for an answer from a page
        that is gone, on a thread that then keeps the process from ending."""
        if not self.closed:
            try:
                self.window.run_js(script)
            except Exception:
                traceback.print_exc()

    def tell(self, function: str, *args) -> None:
        self.run(f"window.__askdb?.{function}({', '.join(json.dumps(value) for value in args)})")

    def dirty(self) -> bool:
        """Whether the page would ask before being left. A page that does not answer holds nothing."""
        if self.closed:
            return False
        self._turn += 1
        turn, event, found = self._turn, threading.Event(), []
        self._answers[turn] = (event, found)
        try:
            self.run(f"window.__askdb?.ask({turn})")
            event.wait(ANSWER_SECONDS)
        finally:
            del self._answers[turn]
        return bool(found and found[0])

    def confirm(self, message: str) -> bool:
        return not self.closed and bool(self.window.create_confirmation_dialog("askdb", message))

    def pick(self, kind: str, title: str = "", initial: str = "", filters=(), name: str = "") -> list[str]:
        """The system's file or folder dialog over this window; the chosen paths, [] when cancelled.

        Blocking is fine here: pywebview runs a page's call (`window._functions`, see `_message`) on a
        thread of its own (webview/util.py `js_bridge_call`), never the toolkit's. On macOS pywebview
        moves the panel to the main thread itself (cocoa: `AppHelper.callAfter` and a semaphore with no
        time limit). On Windows its OpenFileDialog/SaveFileDialog would be shown from that calling
        thread, which is not the form's (STA) thread: it is moved there with `Invoke`. pywebview 6.2
        takes no title (`title` is not shown), and a filter's name may hold only letters, digits and
        spaces. **Unverified on Windows.**"""
        if self.closed:
            return []
        webview = _toolkit()
        dialog = {"folder": webview.FileDialog.FOLDER, "save": webview.FileDialog.SAVE}.get(kind, webview.FileDialog.OPEN)
        types = []
        for item in filters or ():
            if not isinstance(item, dict):
                continue
            label = " ".join(re.sub(r"[^\w ]", " ", str(item.get("name") or "")).split()) or "Files"
            patterns = [p for p in item.get("patterns") or () if isinstance(p, str) and _PATTERN.fullmatch(p)]
            if patterns:
                types.append(f"{label} ({';'.join('*.*' if p == '*' else p for p in patterns)})")

        def show(*_):
            return self.window.create_file_dialog(dialog, directory=initial if os.path.isdir(initial or "") else "",
                                                  allow_multiple=kind == "files", save_filename=name or "",
                                                  file_types=tuple(types) if kind != "folder" else ())
        found = _windows_invoke(self, show) if osdep.WINDOWS and _native(self) else show()
        if not found:
            return []
        return [found] if isinstance(found, str) else [str(path) for path in found]

    # --- the window ---------------------------------------------------------------------------

    def load(self, url: str) -> None:
        self._ready.wait(30)
        if not self.closed:
            self.url = url
            self.window.load_url(url)

    def message(self, text: str) -> None:
        """Say something instead of a page: why the connection could not be made."""
        self._ready.wait(30)
        if not self.closed:
            self.url = ""
            self.window.load_html(_page(text))

    def location(self) -> str:
        """The address the window shows now."""
        if self.closed or not self.url:
            return ""
        return str(self.window.get_current_url() or "")

    def set_title(self, title: str) -> None:
        if not self.closed:
            self.window.set_title(title)

    def show(self) -> None:
        if not self.closed:
            self.window.restore()
            self.window.show()

    def close(self) -> None:
        if not self.closed:
            self._allowed = self.closed = True
            self.window.destroy()

    def zoom(self, step: int | None = None) -> float:
        """The zoom factor, after `step` (+1 larger, -1 smaller, 0 back to 100 %; None: only read)."""
        value = _zoom(self, step)
        self._zoom = value or self._zoom
        return self._zoom

    def geometry(self) -> dict | None:
        """{x, y, width, height}: the place, and the inner size, as `open` takes them."""
        return None if self.closed else _geometry(self)


ZOOMS = (0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)  # a browser's steps


def next_zoom(current: float, step: int) -> float:
    if step > 0:
        return next((z for z in ZOOMS if z > current + 0.001), ZOOMS[-1])
    if step < 0:
        return next((z for z in reversed(ZOOMS) if z < current - 0.001), ZOOMS[0])
    return 1.0


def open(title: str, *, size: tuple[int, int] = SIZE, place: tuple[int, int] | None = None, zoom: float = 1.0,
         on_message=None, on_closing=None, on_closed=None, on_saved=None) -> Win:
    """A new window, blank until `Win.load`. Before `run` this only prepares the first one; after
    it, the window appears at once (never call it on the toolkit's thread).

    `on_message(win, name, args)` answers the page's shim; `on_closing(win)` decides about closing
    (it calls `win.close()` or leaves the window); `on_saved(win, path)` follows a download."""
    webview = _toolkit()
    width, height = _fitted(webview, size)
    place = _on_screen(webview, place)
    window = webview.create_window(
        title, html=_page(), width=width, height=height, min_size=MIN_SIZE,
        x=place[0] if place else None, y=place[1] if place else None, background_color=BACKGROUND[dark()],
        text_select=True, zoomable=True, draggable=True, confirm_close=False)  # as a browser behaves
    win = Win(window, (width, height), place, zoom, on_message, on_closing, on_closed, on_saved)
    _windows[getattr(window, "uid", id(window))] = win
    return win


EXTERNAL = ("http", "https", "mailto")


def external(url) -> bool:
    """Whether an address may go to the default browser: a web or mail address, written plainly.
    Never a file, a program's own scheme (ms-msdt:, search-ms:, x-apple...:) or `javascript:`, which
    the system would hand to whatever is registered for it."""
    url = str(url)
    if url != url.strip() or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    return urlsplit(url).scheme.lower() in EXTERNAL


def _guarded(open_url):
    def opened(url, *args, **kwargs) -> bool:
        if not external(url):
            print(f"askdb: not opened in the browser: {str(url)[:80]!r}", flush=True)
            return False
        return open_url(url, *args, **kwargs)
    return opened


# Every page of an askdb window is on 127.0.0.1. A chat app could still leak through a name lookup or a
# bare connection (`<link rel=preconnect>`: Chromium opens those whatever the page policy says), so
# WebView2 is told that no other name or address exists. Its own arguments (pywebview's) may be replaced
# by the variable, hence pywebview's one argument again. WKWebView (macOS) takes no such arguments.
WEBVIEW2_ARGUMENTS = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
NO_OTHER_HOSTS = '--host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1, EXCLUDE [::1]"'


def webview2_arguments(environ) -> None:
    """Add `NO_OTHER_HOSTS` to WebView2's extra arguments, unless the person set resolver rules of their own."""
    current = environ.get(WEBVIEW2_ARGUMENTS, "").strip()
    if "--host-resolver-rules" not in current:
        environ[WEBVIEW2_ARGUMENTS] = f"{current or '--disable-features=ElasticOverscroll'} {NO_OTHER_HOSTS}"


def run(on_ready, storage, menu: list[MenuItem] | None = None) -> None:
    """Show the windows and block, on the main thread, until the last one is closed. `on_ready`
    runs on a thread of its own. `storage` keeps what the pages keep (not private mode, which would
    forget the theme and, on each new window, the session)."""
    webview = _toolkit()
    webview.settings["ALLOW_DOWNLOADS"] = True  # by default a download is silently cancelled
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["REMOTE_DEBUGGING_PORT"] = None  # never in a release: it opens the pages to any program
    if osdep.WINDOWS:
        webview2_arguments(os.environ)
    _menu[:] = menu or []

    def started() -> None:
        try:
            _prepare_application()
        except Exception:
            traceback.print_exc()
        on_ready()
    # The toolkit hands a new window it was not stopped from opening (a link the shim did not catch,
    # the context menu's "open in new window") to `webbrowser.open` whatever its scheme: on Windows
    # that is `os.startfile`, on macOS `open`, which would run a file or a registered program.
    plain = webbrowser.open
    webbrowser.open = _guarded(plain)
    try:
        webview.start(started, private_mode=False, storage_path=str(storage), debug=False)
    finally:
        webbrowser.open = plain


# --- native: WKWebView (macOS) -----------------------------------------------------------------

_classes: dict = {}


def _mac_view(win):
    return importlib.import_module("webview.platforms.cocoa").BrowserView.instances.get(win.window.uid)


def _on_main(function, *args):
    """Run on the toolkit's thread and wait for what it returns (macOS)."""
    helper = importlib.import_module("PyObjCTools.AppHelper")
    done, found = threading.Event(), []

    def call() -> None:
        try:
            found.append(function(*args))
        except Exception:
            traceback.print_exc()
        finally:
            done.set()
    if threading.current_thread() is threading.main_thread():
        call()
    else:
        helper.callAfter(call)
        done.wait(10)
    return found[0] if found else None


def _prepare_application() -> None:
    """Once, when the toolkit runs: the menu bar and the downloads' delegate (macOS)."""
    if osdep.macos():
        _on_main(_mac_application)


def _mac_application() -> None:
    appkit = importlib.import_module("AppKit")
    foundation = importlib.import_module("Foundation")
    cocoa = importlib.import_module("webview.platforms.cocoa")
    if not _classes:
        base = cocoa.BrowserView.DownloadDelegate

        class AskdbDownloads(base):
            def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
                    self, download, response, name, completion):
                panel = appkit.NSSavePanel.savePanel()
                folders = foundation.NSSearchPathForDirectoriesInDomains(
                    foundation.NSDownloadsDirectory, foundation.NSUserDomainMask, True)
                panel.setDirectoryURL_(foundation.NSURL.fileURLWithPath_(folders[0]))
                panel.setNameFieldStringValue_(name)
                if panel.runModal() != appkit.NSFileHandlingPanelOKButton:
                    completion(None)
                    return
                self.askdb_path, self.askdb_view = str(panel.filename()), download.webView()
                completion(foundation.NSURL.fileURLWithPath_(self.askdb_path))

            def downloadDidFinish_(self, download):
                view = getattr(self, "askdb_view", None)
                for win in list(_windows.values()):
                    found = _mac_view(win)
                    if found is not None and found.webview == view and win._on_saved is not None:
                        threading.Thread(target=win._on_saved, args=(win, self.askdb_path), daemon=True).start()

        class AskdbMenu(foundation.NSObject):
            def fire_(self, item):
                entry = _menu[item.tag()]
                key = appkit.NSApplication.sharedApplication().keyWindow()
                front = None
                for win in list(_windows.values()):
                    view = _mac_view(win)
                    if view is not None and view.window == key:
                        front = win
                if entry.action is not None:
                    threading.Thread(target=entry.action, args=(front,), daemon=True).start()

        _classes.update(downloads=AskdbDownloads, menu=AskdbMenu.alloc().init())
    cocoa.BrowserView.DownloadDelegate = _classes["downloads"]

    main = appkit.NSApplication.sharedApplication().mainMenu()
    if main is None:
        return
    quitting = next((i for i, entry in enumerate(_menu) if entry.key == "q"), None)
    first = main.itemAtIndex_(0).submenu()
    for item in list(first.itemArray()):
        if str(item.action() or "") == "terminate:" and quitting is not None:
            item.setTarget_(_classes["menu"])  # quitting asks about unsaved text first
            item.setAction_("fire:")
            item.setTag_(quitting)
    for index in range(main.numberOfItems()):
        submenu = main.itemAtIndex_(index).submenu()
        actions = {str(item.action() or "") for item in submenu.itemArray()}
        if "copy:" in actions and "undo:" not in actions:
            for title, action, key in (("다시 실행", "redo:", "Z"), ("실행 취소", "undo:", "z")):
                submenu.insertItem_atIndex_(
                    appkit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key), 0)
    holder = appkit.NSMenuItem.alloc().init()
    menu = appkit.NSMenu.alloc().initWithTitle_("창")
    for index, entry in enumerate(_menu):
        if entry.key == "q":
            continue
        item = appkit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(entry.title, "fire:", entry.key)
        item.setTarget_(_classes["menu"])
        item.setTag_(index)
        menu.addItem_(item)
    holder.setSubmenu_(menu)
    main.addItem_(holder)


def _mac_attach(win: Win) -> None:
    appkit = importlib.import_module("AppKit")
    webkit = importlib.import_module("WebKit")
    view = _mac_view(win)
    script = webkit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
        SHIM.read_text(encoding="utf-8"), webkit.WKUserScriptInjectionTimeAtDocumentStart, True)
    view.webview.configuration().userContentController().addUserScript_(script)
    view.window.setContentSize_(appkit.NSMakeSize(*win._size))  # the toolkit counted the title bar in
    if win._place is None:
        view.window.center()
    else:
        view.move(*win._place)
    view.webview.setPageZoom_(win._zoom)


# --- native: WebView2 (Windows) ----------------------------------------------------------------

def _windows_invoke(win: Win, function):
    system = importlib.import_module("System")
    form, found = win.window.native, []
    form.Invoke(system.Func[system.Type](lambda: found.append(function(form))))
    return found[0] if found else None


def _windows_attach(win: Win) -> None:
    """Not verified on a real Windows PC yet (docs/design-desktop-app.md §12)."""
    drawing = importlib.import_module("System.Drawing")

    def attach(form):
        core = form.webview.CoreWebView2
        core.AddScriptToExecuteOnDocumentCreatedAsync(SHIM.read_text(encoding="utf-8"))
        core.Settings.AreBrowserAcceleratorKeysEnabled = True  # find, print and zoom, as in Edge
        core.Settings.AreDefaultContextMenusEnabled = True
        scale = form.DeviceDpi / 96
        form.ClientSize = drawing.Size(int(win._size[0] * scale), int(win._size[1] * scale))
        form.webview.ZoomFactor = win._zoom

        def downloading(sender, args):  # after the toolkit's own handler has asked where to save
            if args.Cancel or win._on_saved is None:
                return
            operation = args.DownloadOperation

            def changed(*_):
                if str(operation.State) == "Completed":
                    threading.Thread(target=win._on_saved, args=(win, str(operation.ResultFilePath)),
                                     daemon=True).start()
            operation.StateChanged += changed
        core.DownloadStarting += downloading
    _windows_invoke(win, attach)


# --- which of the two --------------------------------------------------------------------------

def _native(win: Win) -> bool:
    return win.window.native is not None


def _attach(win: Win) -> None:
    if not _native(win):
        return
    if osdep.macos():
        _on_main(_mac_attach, win)
    elif osdep.WINDOWS:
        _windows_attach(win)


def _zoom(win: Win, step: int | None) -> float | None:
    if win.closed or not _native(win):
        return None
    if osdep.macos():
        def change():
            view = _mac_view(win).webview
            if step is not None:
                view.setPageZoom_(next_zoom(view.pageZoom(), step))
            return float(view.pageZoom())
        return _on_main(change)
    if osdep.WINDOWS:
        def change(form):
            if step is not None:
                form.webview.ZoomFactor = next_zoom(form.webview.ZoomFactor, step)
            return float(form.webview.ZoomFactor)
        return _windows_invoke(win, change)
    return None


def _geometry(win: Win) -> dict | None:
    if not _native(win):
        return None
    try:
        if osdep.macos():
            def read():
                window = _mac_view(win).window
                inner, outer = window.contentView().frame().size, window.frame()
                screen = window.screen().frame()
                return {"x": int(outer.origin.x - screen.origin.x),
                        "y": int(screen.size.height - (outer.origin.y - screen.origin.y) - outer.size.height),
                        "width": int(inner.width), "height": int(inner.height)}
            return _on_main(read)
        if osdep.WINDOWS:
            def read(form):
                scale = form.DeviceDpi / 96
                return {"x": int(form.Location.X / scale), "y": int(form.Location.Y / scale),
                        "width": int(form.ClientSize.Width / scale), "height": int(form.ClientSize.Height / scale)}
            return _windows_invoke(win, read)
    except Exception:
        traceback.print_exc()
    return None
