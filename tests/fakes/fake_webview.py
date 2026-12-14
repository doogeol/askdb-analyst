"""A stand-in for pywebview: windows that record what was asked of them."""
import threading
from types import ModuleType, SimpleNamespace


class Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def set(self, *args):
        """Like pywebview: True when a handler answered False."""
        return any([handler(*args) is False for handler in self.handlers])


class Window:
    def __init__(self, module, title, html=None, **given):
        self.module, self.title, self.html, self.given = module, title, html, given
        self.url, self.scripts, self.destroyed, self.shown = None, [], False, 0
        self.confirms, self.answers = [], []
        self.events = SimpleNamespace(loaded=Event(), closing=Event(), closed=Event(), moved=Event(), resized=Event())
        self.native = None
        self._functions = {}
        self.loaded = threading.Event()

    def load_url(self, url):
        self.url = url
        self.loaded.set()

    def load_html(self, html):
        self.url, self.html = None, html
        self.loaded.set()

    def set_title(self, title):
        self.title = title

    def run_js(self, script):
        self.scripts.append(script)
        if self.module.on_script:
            self.module.on_script(self, script)

    def create_confirmation_dialog(self, title, message):
        self.confirms.append(message)
        return self.answers.pop(0) if self.answers else True

    def show(self):
        self.shown += 1

    def restore(self):
        pass

    def destroy(self):
        self.destroyed = True
        self.module.close(self)


def module() -> ModuleType:
    """A fresh fake to put in `sys.modules["webview"]`."""
    fake = ModuleType("webview")
    fake.settings, fake.windows, fake.started, fake.on_script = {}, [], None, None
    fake.screens = [SimpleNamespace(width=1920, height=1080)]

    def create_window(title, url=None, **given):
        window = Window(fake, title, **given)
        fake.windows.append(window)
        if fake.started is not None:
            threading.Thread(target=window.events.loaded.set, daemon=True).start()
        return window

    def start(func=None, **given):
        fake.started = given
        for window in list(fake.windows):
            window.events.loaded.set()
        if func:
            func()

    def close(window):
        if window in fake.windows:
            fake.windows.remove(window)
            window.events.closed.set()

    fake.create_window, fake.start, fake.close = create_window, start, close
    return fake


def page(window, url=None):
    """What the fake page of `window` says it is, and how it posts a message as shim.js does."""
    window.get_current_url = lambda: url or window.url

    def post(name, *args, ident=None):
        window._functions["askdb"]({"name": name, "args": list(args), "id": ident})
    return post
