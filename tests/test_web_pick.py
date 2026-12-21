"""The web routes of askdb's own file browser (askdb/web_pick.py): who may ask (this PC only, as before), the
listing with paging, filter and hidden items, the check and reveal.
There are no system dialogs and no routes for them."""
import contextlib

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
def serving(tmp_path, client=("127.0.0.1", 50000), daemon=None, signed=True):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, daemon)
    with TestClient(app, base_url=BASE, follow_redirects=False, client=client) as c:
        if signed:
            c.cookies.set(web.cookie_name(PORT, daemon), TOKEN)
        yield c


def post(c, path, data=None, headers=POST):
    return c.post(path, json={} if data is None else data, headers=headers)


def test_status_tells_the_system(tmp_path):
    with serving(tmp_path) as c:
        found = c.get("/api/status").json()["os"]
    assert found == {"kind": osdep.os_kind(), "sep": web.os.sep, "home": str(web.Path.home())}


def test_refuses_without_session_origin_or_loopback(tmp_path):
    with serving(tmp_path, signed=False) as c:
        assert post(c, "/api/pick/list", {"path": None}).json()["code"] == "no_session"
    with serving(tmp_path) as c:
        assert c.post("/api/pick/list", json={"path": None}).json()["code"] == "bad_origin"
        assert post(c, "/api/pick/list", {"path": None}, {"Origin": "http://evil.example"}).json()["code"] == "bad_origin"
    with serving(tmp_path, client=("10.0.0.5", 1234)) as c:  # another PC: the listing, the check, reveal
        for path in ("/api/pick/check", "/api/pick/list", "/api/pick/reveal"):
            answer = post(c, path, {"kind": "save", "path": str(tmp_path), "name": "x"})
            assert (answer.status_code, answer.json()["code"]) == (403, "not_local"), path
        assert not (tmp_path / "x").exists()


def test_no_route_opens_a_system_dialog_any_more(tmp_path):
    with serving(tmp_path) as c:
        for method, path in (("get", "/api/pick"), ("post", "/api/pick/cancel"), ("post", "/api/pick")):
            answer = getattr(c, method)(path, **({"json": {"kind": "folder"}, "headers": POST} if method == "post" else {}))
            assert answer.status_code in (404, 405), path
    assert not hasattr(pick, "Picker")


def test_a_server_for_another_pc_lists_its_own_folders_but_cannot_reveal(tmp_path):
    for daemon in (control.Control(remote="server-1"), control.Control(socket_path="/unused")):
        daemon.front.add(PORT)
        with serving(tmp_path, daemon=daemon) as c:
            answer = post(c, "/api/pick/reveal", {"path": str(tmp_path)})
            assert (answer.status_code, answer.json()["code"]) == (403, "remote")
            assert post(c, "/api/pick/list", {"path": str(tmp_path)}).status_code == 200  # that machine's folders


def test_desktop_cannot_open_a_native_dialog(tmp_path):
    app = shell.Shell(layer=None, folder=tmp_path)
    with pytest.raises(ValueError, match="unknown"):
        app.message(shell.Conn("local", "이 PC"), object(), "pick", [{"kind": "folder"}])


def test_bad_requests(tmp_path):
    with serving(tmp_path) as c:
        assert post(c, "/api/pick/list", {"filters": [{"name": "x", "patterns": ["*.ex e"]}]}).json()["code"] == "bad_filters"
        assert post(c, "/api/pick/check", {"path": 5}).json()["code"] == "bad_path"
        assert post(c, "/api/pick/check", {"path": str(tmp_path), "want": "x"}).json()["code"] == "bad_want"
        assert post(c, "/api/pick/list", {"query": 1}).json()["code"] == "bad_query"
        assert post(c, "/api/pick/list", {"offset": -1}).json()["code"] == "bad_offset"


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
