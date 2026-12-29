"""The desktop app's choices, with a window layer and connections that only record."""
import pytest

import time

from askdb import deskconf, osdep, shell, winlayer
from askdb.link import LinkError


class Window:
    def __init__(self, layer, title, given):
        self.layer, self.title, self.given = layer, title, given
        self.url, self.text, self.closed, self.unsaved, self.shown = None, None, False, False, 0
        self.asked, self.ran, self.told, self.factor = [], [], [], 1.0

    def load(self, url):
        self.url = url

    def message(self, text):
        self.text = text

    def location(self):
        return self.url or ""

    def geometry(self):
        return {"x": 10, "y": 20, "width": 900, "height": 700}

    def set_title(self, title):
        self.title = title

    def show(self):
        self.shown += 1

    def dirty(self):
        return self.unsaved

    def confirm(self, message):
        self.asked.append(message)
        return self.layer.answers.pop(0)

    def run(self, script):
        self.ran.append(script)

    def tell(self, function, *args):
        self.told.append((function, *args))

    def zoom(self, step=None):
        self.factor = winlayer.next_zoom(self.factor, step) if step is not None else self.factor
        return self.factor

    def close(self):
        self.closed = True
        self.given["on_closed"](self)

    def say(self, name, *args):
        return self.given["on_message"](self, name, list(args))


class Layer:
    MenuItem = winlayer.MenuItem

    def __init__(self, ok=True, then=None):
        self.ok, self.then, self.windows, self.answers, self.menu = ok, then, [], [], []

    def available(self):
        return self.ok, "" if self.ok else "런타임이 필요합니다."

    def open(self, title, **given):
        self.windows.append(Window(self, title, given))
        return self.windows[-1]

    def run(self, on_ready, storage, menu):
        self.storage, self.menu = storage, menu
        on_ready()
        if self.then:
            self.then(self)

    def command(self, title):
        return next(item for item in self.menu if item.title == title).action


class Local:
    kind = "local"
    base = "http://127.0.0.1:8765"
    fail = None
    made = []
    working = []

    def __init__(self):
        self.closed = 0
        Local.made.append(self)

    def connect(self):
        if Local.fail:
            raise LinkError("held", Local.fail)

    def ticket_url(self):
        return f"{self.base}/?ticket=t"

    def status(self):
        return {"busy": "sync" if Local.working else None, "text": list(Local.working)}

    def close(self):
        self.closed += 1


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    assert condition()


@pytest.fixture(autouse=True)
def fresh():
    Local.fail, Local.made, Local.working = None, [], []


def remember(folder, *ids):
    """A config that opens `ids` without asking."""
    deskconf.Config(folder).set(open=list(ids), ask_at_start=False)


def running(tmp_path, scenario, **given):
    remember(tmp_path, "local")

    def then(layer):
        until(lambda: layer.windows[0].url or Local.fail)
        scenario(layer, app, browsed)
    layer, browsed = Layer(then=then), []
    app = shell.Shell(layer, Local, tmp_path, browser=browsed.append, **given)
    app.run()
    return layer, app, browsed


def test_the_window_shows_the_local_askdb_and_stops_it(tmp_path):
    layer, _, _ = running(tmp_path, lambda *a: None)
    assert layer.windows[0].url.endswith("?ticket=t") and layer.windows[0].title == "askdb — 이 PC"
    assert Local.made[0].closed == 1 and layer.storage == tmp_path / "webview"


def test_a_connection_that_fails_says_why_in_its_window(tmp_path):
    Local.fail = "이미 실행 중입니다."

    def scenario(layer, app, browsed):
        until(lambda: layer.windows[0].closed and len(layer.windows) == 2)
        launcher = layer.windows[1]
        assert launcher.title == "askdb — 연결 선택" and launcher.url == app.pad.url
        [row] = launcher.say("state")["connections"]
        assert row["error"] == {"code": "held", "message": "이미 실행 중입니다."}
    running(tmp_path, scenario)


def test_without_a_window_layer_nothing_is_started(tmp_path, monkeypatch):
    monkeypatch.setattr(osdep, "browser_can_stand_in", lambda: False)  # Windows: test_desktop_install
    with pytest.raises(SystemExit, match="런타임"):
        shell.Shell(Layer(ok=False), Local, tmp_path).run()
    assert not Local.made


def test_a_page_opens_its_own_addresses_in_windows_and_others_in_the_browser(tmp_path):
    def scenario(layer, app, browsed):
        first = layer.windows[0]
        first.say("open", "http://127.0.0.1:8765/#/shop/ask/c1", "popup,width=900,height=700")
        first.say("open", "http://127.0.0.1:8765/?table#shop", "")
        for address in ("https://example.com/a", "mailto:a@example.com", "http://127.0.0.1:9999/", "file:///etc/passwd",
                        "javascript:alert(1)"):
            first.say("open", address, "")
        assert [w.url for w in layer.windows[1:]] == ["http://127.0.0.1:8765/#/shop/ask/c1",
                                                      "http://127.0.0.1:8765/?table#shop"]
        assert layer.windows[1].given["size"] == (900, 700) and layer.windows[2].given["size"] == shell.POPUP
        # another askdb's port is not this connection: the browser, where there is no session for it
        assert browsed == ["https://example.com/a", "mailto:a@example.com", "http://127.0.0.1:9999/"]
        assert len(Local.made) == 1  # every window of a connection shares its link
    running(tmp_path, scenario)


def test_titles_reload_zoom_and_downloads(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(osdep, "reveal", shown.append)

    def scenario(layer, app, browsed):
        window = layer.windows[0]
        window.say("title", "표 1 · 매출")
        assert window.title == "표 1 · 매출 — 이 PC"
        window.say("title", "askdb")
        assert window.title == "askdb — 이 PC"
        window.say("reload")
        window.unsaved, layer.answers = True, [False, True]
        window.say("reload")
        window.say("reload")
        assert window.ran == ["location.reload()"] * 2 and window.asked == [shell.UNSAVED_RELOAD] * 2
        layer.command("확대")(window)
        assert window.factor == 1.1
        layer.command("인쇄")(window)
        assert window.ran[-1] == "window.print()"
        window.say("reveal", "/etc/passwd")
        assert shown == []  # nothing saved yet, and the page's own words are not a path
        window.given["on_saved"](window, "/Users/a/Downloads/답변.xlsx")
        window.say("reveal", "/etc/passwd")
        assert window.told == [("saved", "답변.xlsx")] and shown == ["/Users/a/Downloads/답변.xlsx"]
        with pytest.raises(ValueError):
            window.say("run", "rm")
    running(tmp_path, scenario)


def test_closing_asks_about_unsaved_text_and_a_running_job(tmp_path):
    def scenario(layer, app, browsed):
        first = layer.windows[0]
        first.say("new_window")
        second = layer.windows[1]
        second.unsaved, layer.answers = True, [False]
        second.given["on_closing"](second)
        assert not second.closed and second.asked == [shell.UNSAVED]
        Local.working, layer.answers = ["동기화 중: shop"], [True]
        second.say("close")
        assert second.closed and second.asked == [shell.UNSAVED] * 2  # not the last window: no job question
        assert Local.made[0].closed == 0
        layer.answers = [False, True]
        first.given["on_closing"](first)
        assert not first.closed and first.asked == ["동기화 중: shop. 끝내면 중단됩니다. 닫을까요?"]
        first.given["on_closing"](first)
        assert first.closed and Local.made[0].closed == 1
    running(tmp_path, scenario)


def test_quitting_asks_every_window_and_one_no_keeps_the_app(tmp_path):
    def scenario(layer, app, browsed):
        first = layer.windows[0]
        first.say("new_window")
        second = layer.windows[1]
        second.unsaved, layer.answers = True, [False]
        layer.command("askdb 끝내기")(None)
        assert not first.closed and not second.closed and second.shown == 1
        layer.answers = [True]
        second.say("quit")
        assert first.closed and second.closed and Local.made[0].closed == 1
    running(tmp_path, scenario)


# --- 연결 선택, the remembered choice, server connections -----------------------------------------

class Server:
    """An ssh connection that only records."""

    kind = "ssh"
    fail: list = []
    made: list = []

    def __init__(self, entry, on_event=None, save=None, taken=None):
        self.entry, self.on_event, self.save = entry, on_event, save
        self.port, self.instance, self.closed, self.retried, self.up = 18765, "a", 0, 0, False
        self.base = "http://127.0.0.1:18765"
        self.closing = False
        Server.made.append(self)

    def connect(self):
        if Server.fail:
            error = LinkError(*Server.fail.pop(0))
            error.retry = error.code == "unreachable"
            raise error
        self.up = True
        return {"version": "0.8.1", "instance": self.instance}

    def probe(self):
        if Server.fail:
            raise LinkError(*Server.fail.pop(0))
        return {"version": "0.8.1", "data": "/data/me/askdb"}

    def ticket_url(self):
        return f"{self.base}/?ticket={self.instance}"

    def status(self):
        return {"busy": "sync", "text": ["동기화 중: shop"]}

    def stop(self, force=False):
        return {"stopped": True}

    def stop_remote(self, force):
        return {"stopped": True} if force else {"busy": "sync", "text": ["동기화 중: shop"]}

    def retry_now(self):
        self.retried += 1

    def close(self):
        self.closed += 1


@pytest.fixture
def servers():
    Server.fail, Server.made = [], []


def launched(tmp_path, scenario, answers=(), **given):
    """The app with whatever `desktop.json` holds, and `scenario(layer, app)` while it runs."""
    layer = Layer(then=lambda layer: scenario(layer, app))
    layer.answers = list(answers)
    app = shell.Shell(layer, Local, tmp_path, ssh=Server)
    app.run(**given)
    return layer, app


def test_the_first_start_shows_the_launcher(tmp_path, servers):
    def scenario(layer, app):
        [launcher] = layer.windows
        assert launcher.url == app.pad.url and not Local.made
        found = launcher.say("state")
        assert found["picked"] == ["local"] and found["remember"] is True
        assert found["settings"] == {"ask_at_start": True, "login_start": False, "login_available": False}
        launcher.say("open", ["local"], True)
        until(lambda: len(layer.windows) == 2 and layer.windows[1].url)
        assert launcher.closed and layer.windows[1].url.endswith("ticket=t")
    launched(tmp_path, scenario)
    saved = deskconf.Config(tmp_path)
    assert saved.remembered() == ["local"] and not saved.ask_at_start


def test_a_remembered_choice_opens_without_asking_in_the_same_place(tmp_path, servers):
    config = deskconf.Config(tmp_path)
    entry = config.put({"label": "분석서버", "host": "analysis01"})
    config.set(open=[entry["id"], "local"], ask_at_start=False)
    config.keep_place(entry["id"], {"x": 5, "y": 6, "width": 1000, "height": 700}, 1.25)

    def scenario(layer, app):
        until(lambda: all(w.url for w in layer.windows))
        server, local = layer.windows
        assert server.title == "askdb — 분석서버 (analysis01)" and server.url == "http://127.0.0.1:18765/?ticket=a"
        assert server.given["place"] == (5, 6) and server.given["size"] == (1000, 700) and server.given["zoom"] == 1.25
        assert local.title == "askdb — 이 PC"
        server.say("loaded")
        assert server.told == [("server", "analysis01")]
        server.say("new_window")
        second = layer.windows[2]
        assert second.url == "http://127.0.0.1:18765/" and "place" not in second.given
        assert len(Server.made) == 1
    launched(tmp_path, scenario)
    assert Server.made[0].closed == 1 and deskconf.Config(tmp_path).get(entry["id"])["version"] == "0.8.1"


def test_at_sign_in_nothing_remembered_means_no_window(tmp_path, servers):
    layer, app = launched(tmp_path, lambda *a: None, login=True)
    assert layer.windows == [] and not Local.made


def test_at_sign_in_a_server_that_is_not_there_yet_is_tried_again(tmp_path, servers):
    config = deskconf.Config(tmp_path)
    entry = config.put({"label": "분석서버", "host": "analysis01"})
    config.set(open=[entry["id"]])
    Server.fail = [("unreachable", "닿지 않습니다"), ("unreachable", "닿지 않습니다")]
    waits = []
    layer = Layer()
    app = shell.Shell(layer, Local, tmp_path, ssh=Server)
    app.wait = waits.append
    layer.then = lambda layer: until(lambda: layer.windows[0].url)
    app.run(login=True)
    assert waits == [1, 2] and "(2번째)" in layer.windows[0].text and len(layer.windows) == 1


def test_a_server_window_shows_a_drop_and_comes_back(tmp_path, servers):
    config = deskconf.Config(tmp_path)
    entry = config.put({"label": "분석서버", "host": "analysis01"})
    config.set(open=[entry["id"]], ask_at_start=False)

    def scenario(layer, app):
        window = layer.windows[0]
        until(lambda: window.url)
        link = Server.made[0]
        link.on_event("dropped", attempt=2, message="서버에 닿지 않습니다 (analysis01).")
        assert window.told[-1] == ("banner", "서버와 연결이 끊겼습니다. 다시 연결하는 중… (2번째) 서버에 닿지 않습니다 (analysis01).")
        window.say("retry")
        assert link.retried == 1
        window.url = "http://127.0.0.1:18765/#/shop/wiki/a"
        link.on_event("restored", changed=False)
        assert window.told[-1] == ("banner", None) and window.url.endswith("#/shop/wiki/a")
        link.instance = "b"
        link.on_event("restored", changed=True)  # a new daemon: a new ticket, the same page
        assert window.url == "http://127.0.0.1:18765/?ticket=b#/shop/wiki/a"
        window.url, window.unsaved, layer.answers = "http://127.0.0.1:18765/#/x", True, [False]
        link.on_event("restored", changed=True)
        assert window.url == "http://127.0.0.1:18765/#/x" and window.told[-1] == ("banner", shell.RESTARTED)
        window.unsaved = False
        window.url = "http://127.0.0.1:18765/?table#shop"
        link.on_event("restored", changed=True)
        assert window.url == "http://127.0.0.1:18765/?ticket=b"
        window.say("loaded")
        assert window.url == "http://127.0.0.1:18765/?table#shop"
        link.on_event("notice", message="전달 거부")
        assert window.told[-1] == ("say", "전달 거부")
        link.on_event("failed", code="hostkey_changed", message="지문이 다릅니다")
        assert window.told[-1] == ("banner", "지문이 다릅니다")
        link.instance = "b"
        window.say("retry")
        until(lambda: window.told[-1] == ("banner", None) or window.url.endswith("ticket=b"))
    launched(tmp_path, scenario)


def test_the_launcher_adds_tests_stops_and_removes_a_server(tmp_path, servers, monkeypatch):
    opened = []
    monkeypatch.setattr(osdep, "ssh_path", lambda: "/usr/bin/ssh")
    monkeypatch.setattr(osdep, "open_terminal", lambda argv, folder: opened.append(argv) or True)
    monkeypatch.setattr(shell.link, "check_host", lambda *a: None)

    def scenario(layer, app):
        launcher = layer.windows[0]
        with pytest.raises(ValueError, match="서버 이름"):
            launcher.say("save", {"label": "x", "host": "-oProxyCommand=calc"})
        state = launcher.say("save", {"label": "분석서버", "host": "analysis01", "port": "2222"})
        [_, row] = state["connections"]
        assert row["sub"] == "analysis01 · 아직 연결하지 않음" and row["port"] == 2222
        good = launcher.say("test", row)
        assert [r["ok"] for r in good["rows"]] == [True] * 5 and "저장 위치 /data/me/askdb" == good["rows"][-1]["text"]
        assert launcher.say("state")["connections"][1]["sub"] == "analysis01 · 서버 0.8.1"
        Server.fail = [("hostkey_unknown", "처음 접속하는 서버입니다.")]
        found = launcher.say("test", row)
        assert [r["ok"] for r in found["rows"]] == [True, False] and found["terminal"]["host"] == "analysis01"
        launcher.say("terminal_host", found["terminal"])
        launcher.say("terminal", row["id"])
        assert opened == [["/usr/bin/ssh", "-p", "2222", "--", "analysis01"]] * 2
        layer.answers = [False]
        assert launcher.say("stop_server", row["id"]) == "끄지 않았습니다."
        layer.answers = [True]
        assert launcher.say("stop_server", row["id"]) == "서버의 askdb를 껐습니다."
        assert launcher.say("settings", {"ask_at_start": False})["settings"]["ask_at_start"] is False
        launcher.say("open_one", row["id"])
        until(lambda: len(layer.windows) == 2 and layer.windows[1].url)
        assert launcher.closed
        app.show_launcher()
        again = layer.windows[2]
        again.say("remove", row["id"])
        assert layer.windows[1].closed and [c["id"] for c in again.say("state")["connections"]] == ["local"]
    launched(tmp_path, scenario)


def test_the_browser_gets_in_through_the_running_connection(tmp_path):
    def scenario(layer, app, browsed):
        layer.windows[0].say("launcher")
        launcher = layer.windows[1]
        launcher.say("browser", "local")
        assert browsed == ["http://127.0.0.1:8765/?ticket=t"]
        with pytest.raises(ValueError, match="열기"):
            launcher.say("browser", "nothing")
    running(tmp_path, scenario)


def test_only_the_launcher_has_the_launchers_functions(tmp_path):
    def scenario(layer, app, browsed):
        for name in ("state", "save", "remove", "test", "settings", "terminal_host"):
            with pytest.raises(ValueError):
                layer.windows[0].say(name, {})
    running(tmp_path, scenario)


def test_the_local_server_ending_by_itself_is_said(tmp_path):
    def scenario(layer, app, browsed):
        link = Local.made[0]
        link.on_lost(link)
        assert layer.windows[0].told[-1] == ("banner", shell.SERVER_ENDED)
        layer.windows[0].say("retry")  # nothing to retry on this PC
    running(tmp_path, scenario)


def test_close_in_the_menu_closes_the_launcher_too(tmp_path, servers):
    def scenario(layer, app):
        layer.command("창 닫기")(layer.windows[0])
        assert layer.windows[0].closed
    launched(tmp_path, scenario)


def test_a_second_start_shows_the_launcher_of_the_first(tmp_path):
    def scenario(layer, app, browsed):
        second = Layer()
        shell.Shell(second, Local, tmp_path).run()
        assert second.windows == []  # it only told the first and left
        until(lambda: len(layer.windows) == 2 and layer.windows[1].url == app.pad.url)
        app.show_launcher()
        assert len(layer.windows) == 2 and layer.windows[1].shown == 1
    running(tmp_path, scenario)


def test_webview2_is_told_that_no_host_but_this_pc_exists():
    from askdb import winlayer
    env = {}
    winlayer.webview2_arguments(env)
    value = env[winlayer.WEBVIEW2_ARGUMENTS]
    assert value.startswith("--disable-features=ElasticOverscroll ")
    assert '--host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1, EXCLUDE [::1]"' in value
    env = {winlayer.WEBVIEW2_ARGUMENTS: "--lang=ko"}
    winlayer.webview2_arguments(env)
    assert env[winlayer.WEBVIEW2_ARGUMENTS].startswith("--lang=ko --host-resolver-rules=")
    own = {winlayer.WEBVIEW2_ARGUMENTS: "--host-resolver-rules=\"MAP x y\""}
    winlayer.webview2_arguments(own)
    assert own[winlayer.WEBVIEW2_ARGUMENTS] == "--host-resolver-rules=\"MAP x y\""


def test_storage_action_opens_only_local_and_leaves_existing_window_alone(tmp_path, servers):
    def scenario(layer, app):
        [launcher] = layer.windows
        launcher.say("storage")
        until(lambda: len(layer.windows) == 2 and layer.windows[1].url)
        first = layer.windows[1]
        assert first.url.endswith("ticket=t#change-storage")
        assert launcher.closed
        app.show_launcher()
        layer.windows[-1].say("storage")
        assert len(Local.made) == 1 and not first.closed
        assert layer.windows[-1].url == Local.base + "/#change-storage"
    launched(tmp_path, scenario)
    assert not deskconf.Config(tmp_path).remembered()
