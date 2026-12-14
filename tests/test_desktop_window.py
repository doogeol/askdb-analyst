"""The window layer with a fake toolkit, and that nothing else knows which toolkit it is."""
import re
import sys
import threading
from pathlib import Path

import pytest

from askdb import osdep, winlayer

sys.path.insert(0, str(Path(__file__).parent / "fakes"))
import fake_webview  # noqa: E402

PACKAGE = Path(__file__).resolve().parent.parent / "askdb"


@pytest.fixture
def toolkit(monkeypatch):
    fake = fake_webview.module()
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(winlayer, "dark", lambda: False)
    return fake


def test_only_the_window_layer_names_the_toolkit():
    named = re.compile(r"\b(import\s+(webview|clr)\b|from\s+(webview|clr|AppKit|WebKit|System|Microsoft)\b"
                       r"|import_module\(\"(webview|clr|AppKit|WebKit)|CoreWebView2|WKWebView|WKUserScript)")
    for path in PACKAGE.rglob("*.py"):
        if path.name != "winlayer.py":
            assert not named.search(path.read_text(encoding="utf-8")), path.name


def test_a_window_behaves_as_a_browser_does(toolkit, tmp_path):
    window = winlayer.open("askdb — 이 PC")
    [made] = toolkit.windows
    assert made.given["text_select"] and made.given["zoomable"] and made.given["draggable"]
    assert (made.given["width"], made.given["height"]) == winlayer.SIZE
    assert made.given["min_size"] == winlayer.MIN_SIZE and made.given["background_color"] == "#FBFAF7"
    assert made.url is None and "#FBFAF7" in made.html  # blank in the page's colour until askdb is there
    winlayer.run(lambda: window.load("http://127.0.0.1:1/?ticket=x"), tmp_path / "webview")
    assert made.url == "http://127.0.0.1:1/?ticket=x"
    assert toolkit.started == {"private_mode": False, "storage_path": str(tmp_path / "webview"), "debug": False}
    assert toolkit.settings["ALLOW_DOWNLOADS"] is True and toolkit.settings["REMOTE_DEBUGGING_PORT"] is None
    assert toolkit.settings["ALLOW_FILE_URLS"] is False


def test_a_small_screen_gets_a_smaller_window(toolkit):
    toolkit.screens[0].width, toolkit.screens[0].height = 1024, 700
    winlayer.open("askdb")
    given = toolkit.windows[0].given
    assert (given["width"], given["height"]) == (1024, 700)


def test_a_message_is_escaped(toolkit):
    window = winlayer.open("askdb")
    winlayer.run(lambda: window.message("<img src=x>\n둘째 줄"), "unused")
    assert "&lt;img src=x&gt;" in toolkit.windows[0].html and "<p>둘째 줄</p>" in toolkit.windows[0].html


def test_without_the_runtime_there_is_no_window(toolkit, monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(osdep, "webview2_version", lambda: None)
    assert winlayer.available() == (False, winlayer.NO_RUNTIME)
    monkeypatch.setattr(osdep, "webview2_version", lambda: "131.0.0.0")
    monkeypatch.setitem(sys.modules, "clr", None)  # pythonnet cannot be imported
    ok, why = winlayer.available()
    assert not ok and "pywebview" in why


def test_without_the_toolkit_it_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)
    ok, why = winlayer.available()
    assert not ok and 'askdb[desktop]' in why


def opened(toolkit, **given):
    """A window showing an askdb page, its page's `post`, and what reached the host."""
    heard = []
    window = winlayer.open("askdb", on_message=lambda win, name, args: heard.append((name, args)) or "값", **given)
    made = toolkit.windows[-1]
    winlayer.run(lambda: window.load("http://127.0.0.1:8765/?ticket=x"), "unused")
    return window, made, fake_webview.page(made), heard


def test_a_message_of_the_page_reaches_the_host_and_is_answered_without_eval(toolkit):
    window, made, post, heard = opened(toolkit)
    post("open", "http://127.0.0.1:8765/#/a", "")
    post("list", ident=3)
    assert heard == [("open", ["http://127.0.0.1:8765/#/a", ""]), ("list", [])]
    assert made.scripts == ['window.__askdb?.reply(3, "\\uac12", null)']
    made.evaluate_js("this would need eval")  # pywebview's own return path is switched off
    assert made.scripts == ['window.__askdb?.reply(3, "\\uac12", null)']


def test_another_page_in_the_window_is_not_listened_to(toolkit):
    window, made, post, heard = opened(toolkit)
    fake_webview.page(made, "https://example.com/")
    post("open", "https://example.com/", "")
    assert heard == []


def test_closing_asks_the_host_on_another_thread(toolkit):
    asked, decided = threading.Event(), []

    def on_closing(win):
        decided.append(win)
        asked.set()
    window, made, _, _ = opened(toolkit, on_closing=on_closing)
    assert made.events.closing.set() is True  # refused for now: the question cannot be asked on this thread
    assert asked.wait(5) and decided == [window] and not window.closed
    window.close()
    assert window.closed and made.events.closing.set() is False  # allowed once the host has decided


def test_nothing_is_run_in_a_window_once_it_is_closing(toolkit):
    """pywebview would wait for ever for a page that is gone, and the app could not end."""
    window, made, post, _ = opened(toolkit, on_closing=lambda win: win.close())
    window.close()
    post("list", ident=4)
    window.tell("banner", "x")
    assert made.scripts == [] and window.dirty() is False


def test_the_page_says_whether_it_holds_unsaved_text(toolkit, monkeypatch):
    window, made, post, _ = opened(toolkit)
    monkeypatch.setattr(winlayer, "ANSWER_SECONDS", 0.2)
    assert window.dirty() is False  # no answer: nothing to lose

    def answer(win, script):
        found = re.fullmatch(r"window\.__askdb\?\.ask\((\d+)\)", script)
        if found:
            threading.Thread(target=post, args=("answer", int(found[1]), True)).start()
    toolkit.on_script = answer
    assert window.dirty() is True


def test_zoom_steps_are_a_browsers():
    assert winlayer.next_zoom(1.0, 1) == 1.1 and winlayer.next_zoom(1.0, -1) == 0.9
    assert winlayer.next_zoom(3.0, 1) == 3.0 and winlayer.next_zoom(0.5, -1) == 0.5
    assert winlayer.next_zoom(1.5, 0) == 1.0


def test_the_shim_needs_no_eval_draws_nothing_and_stays_out_of_previews():
    text = winlayer.SHIM.read_text(encoding="utf-8")
    for banned in ("eval(", "new Function", "innerHTML", ".cssText", 'setAttribute("style"', "pywebview"):
        assert banned not in text.replace("pywebview opened", "")
    assert 'window.top !== window || window.origin !== location.origin' in text  # frames and sandboxes
    assert 'location.hostname !== "127.0.0.1"' in text
    assert winlayer.SHIM.parent == PACKAGE  # not under static/: a browser is never served it


def test_what_the_toolkit_opens_by_itself_is_only_a_web_or_mail_address(toolkit, tmp_path, monkeypatch):
    """pywebview passes a new window it was not stopped from opening to `webbrowser.open`, any scheme."""
    import webbrowser

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *args, **kwargs: opened.append(url) or True)
    tried = {}

    def during():
        for url in ("https://example.com/", "mailto:a@example.com", "file:///Applications/Calculator.app",
                    "ms-msdt:/id PCWDiagnostic", "search-ms:query=x", "javascript:alert(1)",
                    " file:///etc/passwd", "\thttps://example.com/", "C:\\Windows\\System32\\calc.exe"):
            tried[url] = webbrowser.open(url)
    winlayer.run(during, tmp_path / "webview")
    assert opened == ["https://example.com/", "mailto:a@example.com"]
    assert [url for url, ok in tried.items() if ok] == opened
    assert webbrowser.open("file:///x") is True  # put back once the windows are gone
