"""The web routes of the file dialog (askdb/web_pick.py): who may ask, the remote fallback, one
dialog at a time, cancel, the check, the browser and reveal. The dialog itself is a fake runner."""
import contextlib
import threading
import time

import pytest
from starlette.testclient import TestClient

from askdb import control, osdep, pick, shell, web, web_pick
from askdb.config import Project

PORT, TOKEN = 8766, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
POST = {"Origin": BASE}


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


@contextlib.contextmanager
def serving(tmp_path, runner=None, client=("127.0.0.1", 50000), daemon=None, signed=True):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, daemon)
    picker = app.state.ctx.picker
    picker.runner, picker.os_kind = runner or (lambda *a: (0, b"", b"")), "mac"
    with TestClient(app, base_url=BASE, follow_redirects=False, client=client) as c:
        if signed:
            c.cookies.set(web.cookie_name(PORT, daemon), TOKEN)
        c.picker = picker
        yield c


def post(c, path, data=None, headers=POST):
    return c.post(path, json={} if data is None else data, headers=headers)


def test_status_tells_the_system(tmp_path):
    with serving(tmp_path) as c:
        found = c.get("/api/status").json()["os"]
    assert found == {"kind": osdep.os_kind(), "sep": web.os.sep, "home": str(web.Path.home())}


def test_a_picked_folder_comes_back_in_the_systems_form(tmp_path):
    seen = []

    def runner(argv, env, timeout=None, handle=None):
        seen.append(argv)
        return 0, f"OK\t{tmp_path}/\n".encode(), b""
    with serving(tmp_path, runner) as c:
        found = post(c, "/api/pick", {"kind": "folder", "title": "자료 폴더"})
    assert found.status_code == 200
    assert found.json() == {"status": "picked", "paths": [str(tmp_path)], "display": [str(tmp_path)]}
    assert seen[0][:3] == ["/usr/bin/osascript", "-e", pick.OSASCRIPT] and seen[0][4] == "자료 폴더"


def test_refuses_without_session_origin_or_loopback(tmp_path):
    with serving(tmp_path, signed=False) as c:
        assert post(c, "/api/pick", {"kind": "folder"}).json()["code"] == "no_session"
    with serving(tmp_path) as c:
        assert c.post("/api/pick", json={"kind": "folder"}).json()["code"] == "bad_origin"
        assert post(c, "/api/pick", {"kind": "folder"}, {"Origin": "http://evil.example"}).json()["code"] == "bad_origin"
    with serving(tmp_path, client=("10.0.0.5", 1234)) as c:
        for path in ("/api/pick", "/api/pick/cancel", "/api/pick/check", "/api/pick/list", "/api/pick/reveal"):
            answer = post(c, path, {"kind": "folder", "path": str(tmp_path)})
            assert (answer.status_code, answer.json()["code"]) == (403, "not_local"), path
        assert c.get("/api/pick").status_code == 403


def test_a_server_for_another_pc_answers_fallback(tmp_path, monkeypatch):
    runner = pytest.fail  # never called
    for daemon in (control.Control(remote="server-1"), control.Control(socket_path="/unused")):
        daemon.front.add(PORT)
        with serving(tmp_path, runner, daemon=daemon) as c:
            assert post(c, "/api/pick", {"kind": "folder"}).json() == {"status": "fallback", "reason": "remote"}
            answer = post(c, "/api/pick/reveal", {"path": str(tmp_path)})
            assert (answer.status_code, answer.json()["code"]) == (403, "remote")
            assert post(c, "/api/pick/list", {"path": str(tmp_path)}).status_code == 200  # that machine's folders


def test_bad_requests(tmp_path):
    with serving(tmp_path) as c:
        assert post(c, "/api/pick", {"kind": "drive"}).json()["code"] == "bad_kind"
        assert post(c, "/api/pick", {"kind": "file", "filters": [{"name": "x", "patterns": ["*.ex e"]}]}
                    ).json()["code"] == "bad_filters"
        assert post(c, "/api/pick/check", {"path": 5}).json()["code"] == "bad_path"
        assert post(c, "/api/pick/check", {"path": str(tmp_path), "want": "x"}).json()["code"] == "bad_want"
        assert post(c, "/api/pick/list", {"query": 1}).json()["code"] == "bad_query"
        assert post(c, "/api/pick/list", {"offset": -1}).json()["code"] == "bad_offset"


def test_one_at_a_time_and_cancel(tmp_path):
    started = threading.Event()

    def runner(argv, env, timeout=None, handle=None):
        started.set()
        while not handle.cancelled:
            time.sleep(0.01)
        return None, b"", b""
    with serving(tmp_path, runner) as c:
        box = []
        thread = threading.Thread(target=lambda: box.append(post(c, "/api/pick", {"kind": "files"})))
        thread.start()
        assert started.wait(5)
        assert c.get("/api/pick").json()["open"] is True
        second = post(c, "/api/pick", {"kind": "folder"})
        assert (second.status_code, second.json()["code"]) == (409, "busy")
        assert post(c, "/api/pick/cancel").json() == {"cancelled": True}
        thread.join(10)
        assert box[0].json() == {"status": "cancelled"}
        assert c.get("/api/pick").json() == {"open": False, "kind": None, "since": None}
        assert post(c, "/api/pick/cancel").json() == {"cancelled": False}


def test_a_failing_dialog_falls_back_to_the_page(tmp_path):
    with serving(tmp_path, lambda *a: (1, b"", b"execution error: Not authorized (-1743)")) as c:
        found = post(c, "/api/pick", {"kind": "folder"}).json()
    assert found["status"] == "fallback" and found["reason"] == "failed" and "-1743" in found["detail"]


def test_check_marks_a_source_already_added(tmp_path):
    folder = tmp_path / "자료"
    folder.mkdir()
    with serving(tmp_path) as c:
        assert post(c, "/api/projects", {"name": "alpha"}).status_code in (200, 201)
        project = Project(tmp_path / "ws" / "alpha")
        config = project.load()
        config["sources"] = [{"type": "folder", "path": str(folder.resolve())},
                             {"type": "folder", "path": str(tmp_path), "file": "mail.pst"}]
        project.save(config)
        found = post(c, "/api/pick/check", {"path": f"{folder}/", "want": "folder", "project": "alpha"}).json()
        assert found["duplicate"] is True and found["kind"] == "folder" and found["problems"] == []
        found = post(c, "/api/pick/check", {"path": str(tmp_path / "mail.pst"), "project": "alpha"}).json()
        assert found["duplicate"] is True and found["problems"][0]["code"] == "missing_file"
        assert post(c, "/api/pick/check", {"path": str(tmp_path), "project": "alpha"}).json()["duplicate"] is False
        assert post(c, "/api/pick/check", {"path": str(tmp_path), "project": "nope"}).status_code == 404


def test_list_gives_roots_folders_and_files(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "x.pem").write_bytes(b"")
    (tmp_path / "y.txt").write_bytes(b"")
    with serving(tmp_path) as c:
        assert post(c, "/api/pick/list", {"path": None}).json()["roots"]
        found = post(c, "/api/pick/list", {"path": str(tmp_path), "files": True,
                                           "filters": [{"name": "인증서", "patterns": ["*.pem"]}]}).json()
        assert {"name": "a", "enter": True} in found["dirs"] and found["files"] == [{"name": "x.pem", "size": 0}]
        missing = post(c, "/api/pick/list", {"path": str(tmp_path / "none")})
        assert (missing.status_code, missing.json()["code"]) == (400, "problems")


def test_reveal_starts_the_file_manager_with_an_argument_list(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(web_pick, "popen", started.append)
    (tmp_path / "a b.xlsx").write_bytes(b"")
    with serving(tmp_path) as c:
        assert post(c, "/api/pick/reveal", {"path": str(tmp_path / "a b.xlsx"), "select": False}).json()["revealed"]
        assert post(c, "/api/pick/reveal", {"path": str(tmp_path), "select": False}).status_code == 200
        missing = post(c, "/api/pick/reveal", {"path": str(tmp_path / "none.xlsx")})
        assert (missing.status_code, missing.json()["code"]) == (400, "problems")
    file = str((tmp_path / "a b.xlsx").resolve())
    assert started == [osdep.reveal_argv(file, select=True), osdep.reveal_argv(str(tmp_path.resolve()), select=False)]
    assert all(isinstance(argv, list) for argv in started)


# --- the desktop app's "pick" message ----------------------------------------------------------

class PickWindow:
    def __init__(self, found):
        self.found, self.asked = found, []

    def pick(self, *args):
        self.asked.append(args)
        return self.found


def test_shell_pick_on_this_pc(tmp_path):
    app = shell.Shell(layer=None, folder=tmp_path)
    window = PickWindow(["/Users/kim/" + "한"])  # 한, decomposed
    given = {"kind": "files", "title": "고르기", "initial": "/Users/kim",
             "filters": [{"name": "Outlook", "patterns": ["*.pst"]}]}
    found = app.message(shell.Conn("local", "이 PC"), window, "pick", [given])
    assert found == {"status": "picked", "paths": ["/Users/kim/한"]}
    assert window.asked == [("files", "고르기", "/Users/kim", given["filters"], "")]
    assert app.message(shell.Conn("local", "이 PC"), PickWindow([]), "pick", [{"kind": "folder"}]) == {"status": "cancelled"}
    with pytest.raises(ValueError):
        app.message(shell.Conn("local", "이 PC"), window, "pick", [{"kind": "drive"}])


def test_shell_pick_refused_for_a_server(tmp_path):
    app = shell.Shell(layer=None, folder=tmp_path)
    window = PickWindow(["/x"])
    with pytest.raises(ValueError, match="다른 PC"):
        app.message(shell.Conn("srv", "서버", host="server-1"), window, "pick", [{"kind": "folder"}])
    assert window.asked == []


def test_window_pick_asks_pywebview(tmp_path, monkeypatch):
    from askdb import winlayer

    class Dialog:
        OPEN, FOLDER, SAVE = 10, 20, 30

    class Toolkit:
        FileDialog = Dialog

    class Native:
        native = None

        def __init__(self, found):
            self.found, self.asked = found, []

        def create_file_dialog(self, dialog, **given):
            self.asked.append((dialog, given))
            return self.found
    monkeypatch.setattr(winlayer, "_toolkit", lambda: Toolkit)
    win = object.__new__(winlayer.Win)
    win.closed, win.window = False, Native(("/a/b.pst", "/a/c.pst"))
    filters = [{"name": "Outlook (데이터)|x", "patterns": ["*.pst", "*.ost", "bad"]}, {"name": "모두", "patterns": ["*"]}]
    assert win.pick("files", "제목", str(tmp_path), filters, "") == ["/a/b.pst", "/a/c.pst"]
    assert win.window.asked == [(10, {"directory": str(tmp_path), "allow_multiple": True, "save_filename": "",
                                      "file_types": ("Outlook 데이터 x (*.pst;*.ost)", "모두 (*.*)")})]
    win.window = Native(None)
    assert win.pick("folder", "", str(tmp_path / "none"), filters, "") == []
    assert win.window.asked[0] == (20, {"directory": "", "allow_multiple": False, "save_filename": "", "file_types": ()})
    win.window = Native("/a/new.xlsx")
    assert win.pick("save", "", "", [], "new.xlsx") == ["/a/new.xlsx"]
    win.closed = True
    assert win.pick("folder") == []
