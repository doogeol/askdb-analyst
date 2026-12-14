"""The web routes of the storage location: status, GET/PUT /api/data, the check route, setup mode
and the recovery route (design §2, §4.6, §8)."""
import contextlib
import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import location, model, move, osdep, web
from askdb.config import Project

pytestmark = pytest.mark.usefixtures("long_temp_paths_are_fine")

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
POST = {"Origin": BASE}


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # the default place of a run from source is ./projects


@contextlib.contextmanager
def serving(place, restarts=None):
    """A signed-in client. `restarts` records what `serve` would do on a restart request."""
    app = web.create_app(place, PORT, TOKEN)
    if restarts is not None:
        app.state.restart = lambda: restarts.append(True)
    with TestClient(app, base_url=BASE, follow_redirects=False) as c:  # one loop: call_later fires
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.app = app
        yield c


def call(c, method, path, data=None):
    return c.request(method, path, json={} if data is None else data, headers=POST)


def put(c, data):
    return call(c, "PUT", "/api/data", data)


def restarted(restarts, wait=5.0) -> bool:
    """The restart is scheduled 0.2 s after the answer."""
    end = time.monotonic() + wait
    while not restarts and time.monotonic() < end:
        time.sleep(0.05)
    return bool(restarts)


def default_place() -> location.Place:
    return location.prepare(location.resolve(None, False))


def saved_place(tmp_path: Path, name: str = "saved-data") -> location.Place:
    made = location.prepare(location.Place(tmp_path / name, "saved", "new"))
    location.remember(made.path, made.id)
    place = location.resolve(None, False)
    assert (place.origin, place.state) == ("saved", "ok")
    return place


def project(folder: Path, name: str = "alpha") -> Path:
    (folder / name).mkdir(parents=True, exist_ok=True)
    (folder / name / "project.yaml").write_text("name: x\n", encoding="utf-8")
    return folder / name


def test_status_reports_origin_and_boot(tmp_path):
    with serving(default_place()) as c:
        assert c.get("/api/status").json()["data"]["origin"] == "default"
    with serving(tmp_path / "given") as c:
        first = c.get("/api/status").json()["data"]
        assert first["origin"] == "cli" and first["setup"] is None and first["first_run"] is False
        assert first["moving"] is False
        assert isinstance(first["boot"], str) and len(first["boot"]) == 16
        assert c.get("/api/status").json()["data"]["boot"] == first["boot"]  # one per app, not per request
    with serving(saved_place(tmp_path)) as c:
        second = c.get("/api/status").json()["data"]
        assert second["origin"] == "saved" and second["setup"] is None
        assert second["boot"] != first["boot"]  # a new app: the page reloads when it changes
    # the same facts, in words, on the card's route
    with serving(saved_place(tmp_path, "again")) as c:
        shown = c.get("/api/data").json()
        assert (shown["origin"], shown["how"], shown["pinned"]) == ("saved", "설정에서 지정", False)
        assert shown["workspace"] == str((tmp_path / "again").resolve())
    with serving(tmp_path / "given") as c:
        assert c.get("/api/data").json()["pinned"] is True


def test_get_data_never_lists_files(tmp_path):
    place = saved_place(tmp_path)
    root = place.path
    secret = project(root, "shop")
    names = ["zqfile-report.xlsx", "zqfile-notes.txt", "zqfile-chat.json"]
    (secret / "uploads").mkdir()
    for name in names[:2]:
        (secret / "uploads" / name).write_text("data", encoding="utf-8")
    (root / names[2]).write_text("x", encoding="utf-8")
    (root / "zqdir-stray").mkdir()
    (root / "zqdir-stray" / "zqfile-inner.csv").write_text("a,b\n", encoding="utf-8")
    other = tmp_path / "foreign"
    other.mkdir()
    (other / "zqfile-foreign.docx").write_text("x", encoding="utf-8")
    with serving(place) as c:
        replies = [c.get("/api/data"), c.get("/api/data?usage=1")]
        for target in (str(other), str(root), str(tmp_path / "nothing-here")):
            for purpose in ("use", "scan", "backup"):
                replies.append(call(c, "POST", "/api/data/check", {"path": target, "purpose": purpose}))
        assert all(reply.status_code == 200 for reply in replies)
        assert isinstance(replies[1].json()["bytes"], int) and replies[1].json()["files"] >= 1
        shown = c.get("/api/data").json()
        assert shown["projects"] == 1
        everything = "\n".join(json.dumps(reply.json(), ensure_ascii=False) for reply in replies)
        assert "zqfile" not in everything and "zqdir" not in everything


def test_put_data_sets_and_asks_for_restart(tmp_path):
    place = saved_place(tmp_path)
    wanted = tmp_path / "vault"  # does not exist yet: the one missing level is made
    restarts: list = []
    with serving(place, restarts) as c:
        reply = put(c, {"path": str(wanted)})
        assert (reply.status_code, reply.json()) == (200, {"restart": True})
        assert wanted.is_dir() and location.marker(wanted)
        saved, error = location.read()
        assert error is None
        assert saved["workspace"] == str(wanted.resolve()) and saved["workspace_id"] == location.marker(wanted)["id"]
        assert saved["recent"][0] == str(wanted.resolve())
        assert restarted(restarts)
        # from here on the old app answers nothing but the status
        gone = c.get("/api/settings")
        assert (gone.status_code, gone.json()["code"]) == (503, "restarting")
        assert c.get("/api/data").status_code == 200  # stays readable until the new app answers
        assert c.get("/api/status").status_code == 200
    # to the default place again: the one left stays in `recent`
    restarts.clear()
    with serving(location.resolve(None, False), restarts) as c:
        assert c.get("/api/data").json()["workspace"] == str(wanted.resolve())
        reply = put(c, {"path": None})
        assert (reply.status_code, reply.json()) == (200, {"restart": True})
        assert restarted(restarts)
    saved, _ = location.read()
    assert saved["workspace"] is None and saved["workspace_id"] is None
    assert saved["recent"][0] == str(wanted.resolve())
    assert location.resolve(None, False).origin == "default"


def test_put_data_refused_when_pinned(tmp_path):
    restarts: list = []
    target = tmp_path / "elsewhere"
    with serving(tmp_path / "given", restarts) as c:  # a plain path is a command-line choice
        reply = put(c, {"path": str(target)})
        assert (reply.status_code, reply.json()["code"]) == (409, "pinned")
        assert put(c, {"path": None}).json()["code"] == "pinned"
        assert c.get("/api/data").status_code == 200  # nothing was closed
    env = location.Place((tmp_path / "from-env").resolve(), "env", "new")
    with serving(location.prepare(env), restarts) as c:
        assert put(c, {"path": str(target)}).json()["code"] == "pinned"
    assert not target.exists() and not location.path().exists() and not restarts


def test_put_data_refused_while_anything_runs(tmp_path):
    place = saved_place(tmp_path)
    target = tmp_path / "vault"
    restarts: list = []
    with serving(place, restarts) as c:
        hubs = c.app.state.hubs
        hubs["shop"] = web.Hub()
        hubs["shop"].sync["running"] = True
        reply = put(c, {"path": str(target)})
        assert (reply.status_code, reply.json()["code"]) == (409, "busy")
        assert [item["kind"] for item in reply.json()["activity"]] == ["sync"]
        hubs["shop"].sync["running"] = False
        hubs["shop"].asks["chat1"] = object()  # a question being answered
        reply = put(c, {"path": None})
        assert reply.json()["code"] == "busy" and reply.json()["activity"][0]["kind"] == "ask"
        assert put(c, {"path": str(target)}).json()["code"] == "busy"
        assert not target.exists() and not restarts
        assert c.get("/api/data").status_code == 200  # a refusal does not start closing
        hubs["shop"].asks.clear()
        assert put(c, {"path": str(target)}).json() == {"restart": True}
        assert restarted(restarts)


def test_put_data_needs_accepted_warnings(tmp_path, monkeypatch):
    place = saved_place(tmp_path)
    target = tmp_path / "usb-disk"
    monkeypatch.setattr(osdep, "volume_kind", lambda path: "removable")
    restarts: list = []
    with serving(place, restarts) as c:
        reply = put(c, {"path": str(target)})
        body = reply.json()
        assert (reply.status_code, body["code"]) == (409, "needs_accept")
        assert "removable" in body["needs"] and body["report"]["warnings"]
        assert not target.exists() and not restarts  # nothing is created before the answer is yes
        assert put(c, {"path": str(target), "accept": ["cloud"]}).json()["code"] == "needs_accept"
        assert put(c, {"path": str(target), "accept": "removable"}).json()["code"] == "bad_accept"
        assert put(c, {"path": str(target), "accept": [3]}).json()["code"] == "bad_accept"
        assert c.get("/api/data").status_code == 200
        ok = put(c, {"path": str(target), "accept": body["needs"]})
        assert (ok.status_code, ok.json()) == (200, {"restart": True})
        assert restarted(restarts) and target.is_dir()
    # a problem is not a warning: it cannot be accepted
    with serving(saved_place(tmp_path, "other-saved")) as c:
        bad = put(c, {"path": "relative/folder", "accept": ["removable"]})
        assert (bad.status_code, bad.json()["code"]) == (400, "problems")
        assert bad.json()["report"]["problems"][0]["code"] == "relative"


def test_check_route_takes_path_only_in_body(tmp_path):
    place = saved_place(tmp_path)
    target = tmp_path / "somewhere"
    with serving(place) as c:
        # no route has a path parameter: a folder cannot be part of a URL
        listed = [route.path for route in c.app.routes if route.path.startswith("/api/data")]
        assert "/api/data/check" in listed and all("{" not in text for text in listed)
        ok = call(c, "POST", "/api/data/check", {"path": str(target), "purpose": "use"})
        assert ok.status_code == 200 and ok.json()["path"] == str(target.resolve())
        assert not target.exists()  # `create` was not given
        # the same folder in the query string is not read
        query = c.request("POST", f"/api/data/check?path={target}&purpose=use", json={"purpose": "use"}, headers=POST)
        assert (query.status_code, query.json()["code"]) == (400, "bad_path")
        assert c.get(f"/api/data?path={target}&usage=0").json()["workspace"] == str(place.path)
        assert call(c, "GET", f"/api/data/check/{target.name}").status_code in (404, 405)
        assert call(c, "GET", "/api/data/check").status_code == 405
        assert call(c, "POST", "/api/data/check", {"path": str(target), "purpose": "elsewhere"}).json()["code"] == "bad_purpose"
        assert call(c, "POST", "/api/data/check", {"path": 5, "purpose": "use"}).json()["code"] == "bad_path"
        assert call(c, "POST", "/api/data/check", {"path": str(target), "purpose": "use", "create": "yes"}).status_code == 400
        assert not target.exists()


def test_check_is_repeated_at_start(tmp_path, monkeypatch):
    place = saved_place(tmp_path)
    target = tmp_path / "vault"
    calls: list = []
    real = location.check

    def spy(path, purpose, current, create=False, *rest, **more):
        calls.append((path, purpose, create))
        return real(path, purpose, current, create, *rest, **more)

    monkeypatch.setattr(location, "check", spy)
    restarts: list = []
    with serving(place, restarts) as c:
        assert put(c, {"path": str(target)}).json() == {"restart": True}
        assert restarted(restarts)
    mine = [item for item in calls if item[0] == str(target)]
    assert [(purpose, create) for _, purpose, create in mine] == [("use", False), ("use", True)]
    # Someone is faster between the two looks: the second one sees it and nothing is saved.
    rival = tmp_path / "rival"
    saved_before = location.read()[0]

    def rushed(path, purpose, current, create=False, *rest, **more):
        found = real(path, purpose, current, create, *rest, **more)
        if path == str(rival) and not create:
            rival.mkdir()
            (rival / "somebody-elses.txt").write_text("x", encoding="utf-8")
        return found

    monkeypatch.setattr(location, "check", rushed)
    again: list = []
    with serving(location.resolve(None, False), again) as c:
        reply = put(c, {"path": str(rival)})
        assert (reply.status_code, reply.json()["code"]) == (400, "problems")
        assert reply.json()["report"]["problems"][0]["code"] == "not_empty"
        assert c.get("/api/data").status_code == 200 and not again
    assert location.read()[0]["workspace"] == saved_before["workspace"]
    assert not (rival / location.MARKER).exists()


def test_setup_mode_serves_only_data_routes(tmp_path):
    gone = (tmp_path / "disk" / "askdb-data").resolve()
    made = location.prepare(location.Place(gone, "saved", "new"))
    location.remember(made.path, made.id)
    (gone / location.MARKER).unlink()
    gone.rmdir()
    gone.parent.rmdir()
    place = location.resolve(None, False)
    assert (place.state, place.usable) == ("missing", False)
    with serving(place) as c:
        status = c.get("/api/status")
        assert status.status_code == 200
        setup = status.json()["data"]["setup"]
        assert setup["state"] == "missing" and setup["path"] == str(gone)
        assert status.json()["projects"] == []
        for method, path in (("GET", "/api/projects"), ("POST", "/api/projects"), ("GET", "/api/projects/shop"),
                             ("GET", "/api/backups"), ("PUT", "/api/settings")):
            reply = call(c, method, path, {"name": "shop"})
            assert (reply.status_code, reply.json()["code"]) == (503, "no_workspace"), path
        assert c.app.state.hubs == {}
        shown = c.get("/api/data")
        assert shown.status_code == 200 and shown.json()["projects"] == 0 and shown.json()["warnings"] == []
        checked = call(c, "POST", "/api/data/check", {"path": str(tmp_path / "x"), "purpose": "use"})
        assert checked.status_code == 200
        assert call(c, "POST", "/api/data/recover", {"action": "unknown"}).json()["code"] == "not_applicable"
    assert not gone.exists() and not gone.parent.exists()  # nothing was created anywhere
    # outside setup mode the recovery route has nothing to do
    with serving(saved_place(tmp_path)) as c:
        assert call(c, "POST", "/api/data/recover", {"action": "retry"}).json()["code"] == "not_applicable"


def test_setup_mode_retry_finds_returned_folder(tmp_path):
    folder = tmp_path / "usb" / "askdb-data"
    folder.parent.mkdir()
    made = location.prepare(location.Place(folder, "saved", "new"))
    location.remember(made.path, made.id)
    away = tmp_path / "usb-unplugged"
    folder.parent.rename(away)  # the disk is pulled out
    place = web.start_place(None)
    assert (place.state, place.origin, place.usable) == ("missing", "saved", False)
    assert not folder.parent.exists()  # `start_place` does not recreate what is saved
    restarts: list = []
    with serving(place, restarts) as c:
        assert c.get("/api/status").json()["data"]["setup"]["state"] == "missing"
        away.rename(folder.parent)  # plugged in again
        reply = call(c, "POST", "/api/data/recover", {"action": "retry"})
        assert (reply.status_code, reply.json()) == (200, {"restart": True})
        assert restarted(restarts)
        assert call(c, "POST", "/api/data/check", {"path": "/x", "purpose": "use"}).json()["code"] == "restarting"
    again = web.start_place(None)  # what `serve` does next
    assert (again.state, again.usable, again.id) == ("ok", True, made.id)
    with serving(again) as c:
        assert c.get("/api/status").json()["data"]["setup"] is None
        assert c.get("/api/status").json()["projects"] == []
        assert call(c, "POST", "/api/projects", {"name": "shop"}).status_code == 201
    # the other way out: start on the default, keeping the old place in `recent`
    folder.parent.rename(away)
    restarts.clear()
    with serving(web.start_place(None), restarts) as c:
        reply = call(c, "POST", "/api/data/recover", {"action": "default"})
        assert (reply.status_code, reply.json()) == (200, {"restart": True})
        assert restarted(restarts)
    saved, _ = location.read()
    assert saved["workspace"] is None and saved["recent"][0] == str(folder)
    assert web.start_place(None).origin == "default"
    assert away.exists()  # the data on the removed disk was not touched


def test_first_run_only_without_projects_and_setting(tmp_path):
    def first_run(place) -> bool:
        with serving(place) as c:
            return c.get("/api/status").json()["data"]["first_run"]

    assert first_run(default_place()) is True  # nothing chosen, nothing there
    # An installation that already has projects is adopted silently: no picker, a marker appears.
    project(tmp_path / "projects")
    (tmp_path / "projects" / location.MARKER).unlink()
    place = web.start_place(None)
    assert location.marker(place.path) is not None
    assert first_run(place) is False
    (tmp_path / "projects" / "alpha" / "project.yaml").unlink()
    (tmp_path / "projects" / "alpha").rmdir()
    assert first_run(place) is True
    # One click on "이 위치 사용" with the default keeps it and records that, so no picker again.
    with serving(place) as c:
        assert c.get("/api/status").json()["data"]["first_run"] is True
        assert put(c, {"path": None}).json() == {"restart": False}
        assert location.path().is_file() and location.read()[0]["workspace"] is None
        assert c.get("/api/status").json()["data"]["first_run"] is False
        assert c.get("/api/data").status_code == 200  # nothing closed
    assert first_run(place) is False
    location.path().unlink()
    assert first_run(place) is True
    # Creating a project without touching the picker also takes the default.
    with serving(place) as c:
        assert call(c, "POST", "/api/projects", {"name": "shop"}).status_code == 201
        assert location.path().is_file()
        assert c.get("/api/status").json()["data"]["first_run"] is False
    # Not for a place that somebody chose.
    assert first_run(saved_place(tmp_path)) is False
    assert first_run(tmp_path / "given") is False


@pytest.mark.skipif(not osdep.has_modes(), reason="POSIX modes only")
def test_new_workspace_root_is_0700(tmp_path):
    old = os.umask(0)  # with a loose umask only an explicit mode keeps the folder private
    try:
        place = saved_place(tmp_path)
        wanted = tmp_path / "fresh"
        restarts: list = []
        with serving(place, restarts) as c:
            assert put(c, {"path": str(wanted)}).json() == {"restart": True}
            assert restarted(restarts)
        assert stat.S_IMODE(wanted.stat().st_mode) == 0o700
        assert stat.S_IMODE((wanted / location.MARKER).stat().st_mode) == 0o600
        started = web.start_place(tmp_path / "from" / "command-line")  # missing parents too
        assert started.usable and started.origin == "cli"
        assert stat.S_IMODE(started.path.stat().st_mode) == 0o700
        made = web.start_place(None)  # the saved one, already there
        assert stat.S_IMODE(made.path.stat().st_mode) == 0o700
        location.update(workspace=None, workspace_id=None)
        default = web.start_place(None)  # a new default place
        assert default.origin == "default" and stat.S_IMODE(default.path.stat().st_mode) == 0o700
    finally:
        os.umask(old)


# --- the move (design §4), the folder browser (§5) and the old copy (§4.8) ------------------------

def filled(tmp_path: Path, name: str = "from-here") -> location.Place:
    """A saved place with two projects (one Korean) holding a few files."""
    place = saved_place(tmp_path, name)
    for item in ("alpha", "베타"):
        folder = project(place.path, item)
        (folder / "project.yaml").write_text("sources: []\n", encoding="utf-8")
        (folder / "chats").mkdir()
        (folder / "chats" / "c1.json").write_text('{"q": "안녕"}', encoding="utf-8")
        (folder / "notes.txt").write_bytes(b"hello " * 200)
    return place


def tree(folder: Path) -> dict[str, bytes]:
    """The files of a workspace, without the markers and notes of a move, the locks, local/ (written
    when a project is opened) and the backups."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and not p.name.startswith(".askdb") and not p.name.startswith("이 폴더는")
            and not p.name.endswith(".lock") and not {"_backups", "local"} & set(p.relative_to(folder).parts)}


def wait_for(check, wait=15.0) -> bool:
    end = time.monotonic() + wait
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    return bool(check())


def phase_of(c) -> str:
    return c.get("/api/data/move").json().get("phase")


def start_move(c, target, **more):
    return call(c, "POST", "/api/data/move", {"path": str(target), **more})


def connection_test(ctx) -> dict:
    """The one connection test of the server (a closure of `activity`)."""
    cells = dict(zip(ctx.activity.__code__.co_freevars, (cell.cell_contents for cell in ctx.activity.__closure__)))
    return cells["test"]


def make_running(ctx, kind: str) -> None:
    hub = ctx.hubs.setdefault("shop", web.Hub())
    if kind == "question":
        hub.asks["chat1"] = object()
    elif kind == "sync":
        hub.sync["running"] = True
    elif kind == "backup":
        hub.backup["running"] = True
    elif kind == "restore":
        ctx.activity_hooks.append(lambda: [{"kind": "restore", "project": "shop", "text": "백업/복원 중: shop"}])
    elif kind == "evaluation":
        hub.eval["running"] = True
    elif kind == "wiki":
        hub.wiki["running"] = True
    elif kind == "upload":
        ctx.maintenance["uploads"] = 1
    elif kind == "repository job":
        hub.repo["job"] = {"source": "repo", "proc": None, "task": None, "stopping": False}
    else:
        connection_test(ctx)["running"] = True


@pytest.mark.parametrize("kind,shown", [("question", "ask"), ("sync", "sync"), ("backup", "backup"),
                                        ("restore", "restore"), ("evaluation", "eval"), ("wiki", "wiki"),
                                        ("upload", "upload"), ("connection test", "test"),
                                        ("repository job", "repo")])
def test_move_refused_while_work_runs(tmp_path, kind, shown):
    place = filled(tmp_path)
    target = tmp_path / "there"
    with serving(place) as c:
        ctx = c.app.state.ctx
        make_running(ctx, kind)
        try:
            reply = start_move(c, target)
            assert (reply.status_code, reply.json()["code"]) == (409, "busy")
            assert [item["kind"] for item in reply.json()["activity"]] == [shown]
            assert not target.exists() and ctx.maintenance["moving"] is False
            assert not any(task.done() for task in ctx.scheduler_task)  # nothing was stopped
            assert c.get("/api/data").json()["move"] is None and location.read()[0]["move"] is None
            assert c.get("/api/projects/alpha").status_code == 200  # a refusal does not start moving
        finally:  # leave everything as found: the shutdown of the app must not meet a made-up job
            hub = ctx.hubs["shop"]
            hub.asks.clear()
            hub.repo.pop("job", None)
            for state in (hub.sync, hub.backup, hub.eval, hub.wiki, connection_test(ctx)):
                state["running"] = False
            ctx.maintenance["uploads"] = 0


def test_move_stops_scheduler_first(tmp_path, monkeypatch):
    place = filled(tmp_path)
    target = tmp_path / "there"
    seen: dict = {}
    holder: list = []

    def watch(workspace, there, skip_derived, state, cancel, on_locked=None):
        ctx = holder[0]
        seen["scheduler_done"] = all(task.done() for task in ctx.scheduler_task)
        seen["moving"] = ctx.maintenance["moving"]
        busy = []
        for name in ("alpha", "베타"):  # the locks of every project are held by now
            try:
                with model.locked(Project(workspace / name)):
                    pass
            except model.Busy:
                busy.append(name)
        seen["locked"] = busy
        state.update(phase="failed", error="stopped on purpose")

    monkeypatch.setattr(move, "run", watch)
    with serving(place) as c:
        ctx = c.app.state.ctx
        holder.append(ctx)
        first = ctx.scheduler_task[0]
        assert start_move(c, target).status_code == 202
        assert wait_for(lambda: ctx.maintenance["moving"] is False and phase_of(c) == "failed")
        assert seen == {"scheduler_done": True, "moving": True, "locked": ["alpha", "베타"]}
        assert first.done()
        for name in ("alpha", "베타"):  # the failure gave the locks back
            with model.locked(Project(place.path / name)):
                pass


def test_guard_refuses_other_routes_while_moving(tmp_path):
    with serving(filled(tmp_path)) as c:
        c.app.state.ctx.maintenance["moving"] = True
        for method, path in (("GET", "/api/projects"), ("POST", "/api/projects"), ("GET", "/api/projects/alpha"),
                             ("GET", "/api/backups"), ("PUT", "/api/settings"), ("PUT", "/api/data"),
                             ("POST", "/api/data/check"), ("POST", "/api/data/browse"), ("POST", "/api/data/recover"),
                             ("POST", "/api/data/previous/delete")):
            reply = call(c, method, path, {"name": "shop", "path": str(tmp_path)})
            assert (reply.status_code, reply.json()["code"]) == (503, "moving"), (method, path)
            assert reply.json()["error"] == "저장 위치를 옮기는 중입니다."


def test_status_and_data_routes_answer_while_moving(tmp_path, monkeypatch):
    place = filled(tmp_path)
    target = tmp_path / "there"

    def hold_on(workspace, there, skip_derived, state, cancel, on_locked=None):
        state.update(phase="copying", files=5, files_done=2)
        cancel.wait(20)
        state.update(phase="cancelled", error="옮기기를 취소했습니다.")

    monkeypatch.setattr(move, "run", hold_on)
    with serving(place) as c:
        assert start_move(c, target).status_code == 202
        assert wait_for(lambda: phase_of(c) == "copying")
        status = c.get("/api/status")
        assert status.status_code == 200 and status.json()["data"]["moving"] is True
        shown = c.get("/api/data")
        assert shown.status_code == 200 and shown.json()["move"]["phase"] == "copying"
        assert c.get("/api/projects/alpha").json()["code"] == "moving"
        again = start_move(c, tmp_path / "second")
        assert (again.status_code, again.json()["code"]) == (409, "moving")
        assert call(c, "POST", "/api/data/move/cancel").status_code == 202
        assert wait_for(lambda: phase_of(c) == "cancelled")
        assert wait_for(lambda: c.get("/api/projects/alpha").status_code == 200)  # lifted: the app goes on
        assert call(c, "POST", "/api/data/move/cancel").json()["code"] == "not_moving"


def test_move_state_progress_shape(tmp_path, monkeypatch):
    place = filled(tmp_path)
    target = tmp_path / "there"
    release = threading.Event()

    def progress(workspace, there, skip_derived, state, cancel, on_locked=None):
        state.update(phase="copying", files=10, files_done=4, bytes=1000, bytes_done=400, current="alpha")
        release.wait(20)
        state.update(phase="failed", error="done with it")

    monkeypatch.setattr(move, "run", progress)
    with serving(place) as c:
        reply = start_move(c, target, skip_derived=True)
        assert reply.status_code == 202
        started = reply.json()["move"]
        assert started["phase"] == "stopping" and started["from"] == str(place.path)
        assert started["to"] == str(target.resolve()) and started["bytes"] > 0 and started["files"] >= 4
        assert wait_for(lambda: phase_of(c) == "copying")
        state = c.get("/api/data/move").json()
        assert set(state) == set(move.new_state())
        assert (state["files"], state["files_done"], state["bytes"], state["bytes_done"], state["current"]) \
            == (10, 4, 1000, 400, "alpha")
        assert set(state["report"]) == {"copied", "skipped", "warehouses"} and state["fast"] is False
        assert state["error"] is None and state["cleanup"] is None and state["from"] == str(place.path)
        release.set()
        assert wait_for(lambda: phase_of(c) == "failed")
        assert c.get("/api/data/move").json()["error"] == "done with it"
        assert call(c, "POST", "/api/data/move/cancel").json()["code"] == "not_moving"


def test_move_ends_with_restart_on_new_workspace(tmp_path):
    place = filled(tmp_path)
    (place.path / "alpha" / "uploads").mkdir()
    (place.path / "alpha" / "uploads" / "data.csv").write_bytes(b"a,b\n1,2\n" * 100)
    before = tree(place.path)
    target = tmp_path / "new-home"
    restarts: list = []
    with serving(place, restarts) as c:
        reply = start_move(c, target)
        assert (reply.status_code, reply.json()["move"]["phase"]) == (202, "stopping")
        seen = set()  # from the restart on, every route but the status answers 503
        assert wait_for(lambda: seen.add(phase_of(c)) or bool(restarts) or "failed" in seen)
        assert restarted(restarts) and "failed" not in seen
        assert c.get("/api/projects/alpha").json()["code"] == "moving"  # until the page sees the new boot id
        assert c.get("/api/data/move").json()["phase"] == "done"  # the end stays readable while restarting
        assert c.get("/api/status").status_code == 200
    saved, error = location.read()
    assert error is None and saved["workspace"] == str(target.resolve()) and saved["move"] is None
    assert saved["workspace_id"] == location.marker(target)["id"]
    assert saved["previous"]["path"] == str(place.path) and saved["recent"][0] == str(target.resolve())
    assert location.tombstone(place.path)["to"] == str(target.resolve())
    assert tree(target) == before and tree(place.path) == before  # identical; the old folder is kept
    assert not (target / location.INCOMING).exists()
    resolved = location.resolve(None, False)
    assert (resolved.path, resolved.state) == (target.resolve(), "ok")
    with serving(resolved) as c:  # the app that follows
        assert c.get("/api/data").json()["previous"]["path"] == str(place.path)
        assert sorted(item["id"] for item in c.get("/api/status").json()["projects"]) == ["alpha", "베타"]


def test_failed_move_lifts_maintenance_and_restarts_scheduler(tmp_path, monkeypatch):
    place = filled(tmp_path)
    target = tmp_path / "there"
    real = move.verify

    def broken(*args, **kwargs):
        raise move.MoveError("대조에 실패했습니다.", "verify")

    monkeypatch.setattr(move, "verify", broken)
    restarts: list = []
    with serving(place, restarts) as c:
        ctx = c.app.state.ctx
        first = ctx.scheduler_task[0]
        before = tree(place.path)
        assert start_move(c, target).status_code == 202
        assert wait_for(lambda: phase_of(c) == "failed" and ctx.maintenance["moving"] is False)
        state = c.get("/api/data/move").json()
        assert state["error"] == "대조에 실패했습니다." and state["cleanup"] == {"ok": True, "left": []}
        assert first.done() and len(ctx.scheduler_task) == 2 and not ctx.scheduler_task[-1].done()
        assert c.get("/api/projects/alpha").status_code == 200 and c.get("/api/data").json()["move"]["phase"] == "failed"
        assert not restarts and ctx.maintenance["closing"] is False
        assert tree(place.path) == before and location.tombstone(place.path) is None  # the source is as it was
        assert location.read()[0]["move"] is None and location.read()[0]["workspace"] == str(place.path)
        assert not target.exists() or os.listdir(target) == []  # no copied file, no marker
        monkeypatch.setattr(move, "verify", real)  # the same app can move again
        assert start_move(c, target).status_code == 202
        assert restarted(restarts)  # it went through, and the app asks for a restart now
    assert tree(target) == before


def test_move_refused_when_pinned(tmp_path):
    target = tmp_path / "elsewhere"
    with serving(tmp_path / "given") as c:  # a plain path is a command-line choice
        reply = start_move(c, target)
        assert (reply.status_code, reply.json()["code"]) == (409, "pinned")
        assert c.app.state.ctx.maintenance["moving"] is False
    env = location.Place((tmp_path / "from-env").resolve(), "env", "new")
    with serving(location.prepare(env)) as c:
        assert start_move(c, target).json()["code"] == "pinned"
        assert c.get("/api/data/move").json()["phase"] == "idle"
    assert not target.exists() and location.read()[0]["move"] is None


def test_browse_lists_directories_only(tmp_path):
    root = tmp_path / "browse-me"
    for name in ("b-folder", "A-folder", "한글 폴더"):
        (root / name).mkdir(parents=True)
    (root / "report.xlsx").write_text("x", encoding="utf-8")
    (root / "A-folder" / "inner.csv").write_text("x", encoding="utf-8")
    with serving(saved_place(tmp_path)) as c:
        reply = call(c, "POST", "/api/data/browse", {"path": str(root)})
        assert reply.status_code == 200
        shown = reply.json()
        assert shown["path"] == str(root.resolve()) and shown["parent"] == str(root.resolve().parent)
        assert shown["dirs"] == [{"name": "A-folder", "enter": True}, {"name": "b-folder", "enter": True},
                                 {"name": "한글 폴더", "enter": True}] and shown["truncated"] is False
        assert "report.xlsx" not in json.dumps(shown) and "inner.csv" not in json.dumps(shown)
        assert shown["roots"] and all(set(item) == {"path", "label"} for item in shown["roots"])
        top = call(c, "POST", "/api/data/browse", {"path": None}).json()
        assert top["path"] is None and top["parent"] is None and top["dirs"] == []
        paths = [item["path"] for item in top["roots"]]
        assert str(Path.home()) in paths and str((tmp_path / "saved-data").resolve()) in paths  # home, a recent place
        # everything else goes through the gate of `check`
        for bad, code in (("relative/folder", "relative"), (str(tmp_path / "nothing-here"), "missing"),
                          (str(root / "report.xlsx"), "not_dir")):
            refused = call(c, "POST", "/api/data/browse", {"path": bad})
            assert (refused.status_code, refused.json()["code"]) == (400, "problems")
            assert refused.json()["report"]["problems"][0]["code"] == code
        assert call(c, "POST", "/api/data/browse", {"path": 5}).json()["code"] == "bad_path"
        assert call(c, "GET", "/api/data/browse").status_code == 405
    assert not (tmp_path / "nothing-here").exists()


def test_browse_hides_blocked_and_dot_folders_and_caps(tmp_path, monkeypatch):
    root = tmp_path / "mixed"
    for name in (".hidden", "$Recycle.Bin", "visible", "sys-folder", "blocked-folder", "winhidden"):
        (root / name).mkdir(parents=True)
    monkeypatch.setattr(location, "system_roots", lambda: [(root / "sys-folder").resolve()])
    monkeypatch.setattr(osdep, "blocked_roots", lambda: [(root / "blocked-folder").resolve()])
    monkeypatch.setattr(osdep, "hidden", lambda entry: entry.name == "winhidden")
    with serving(saved_place(tmp_path)) as c:
        shown = call(c, "POST", "/api/data/browse", {"path": str(root)}).json()
        assert [item["name"] for item in shown["dirs"]] == ["visible"]
        entered = call(c, "POST", "/api/data/browse", {"path": str(root / "sys-folder")})
        assert (entered.status_code, entered.json()["report"]["problems"][0]["code"]) == (400, "system")
        many = tmp_path / "many"
        for index in range(510):
            (many / f"d{index:03d}").mkdir(parents=True)
        (many / "D000-upper").mkdir()
        capped = call(c, "POST", "/api/data/browse", {"path": str(many)}).json()
        names = [item["name"] for item in capped["dirs"]]
        assert len(names) == 500 and capped["truncated"] is True
        assert names == sorted(names, key=str.casefold) and names[:3] == ["d000", "D000-upper", "d001"]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
def test_browse_does_not_enter_links(tmp_path):
    root = tmp_path / "with-links"
    (root / "real").mkdir(parents=True)
    (root / "file.txt").write_text("x", encoding="utf-8")
    (root / "link").symlink_to(root / "real", target_is_directory=True)
    (root / "filelink").symlink_to(root / "file.txt")
    with serving(saved_place(tmp_path)) as c:
        shown = call(c, "POST", "/api/data/browse", {"path": str(root)}).json()
        assert shown["dirs"] == [{"name": "link", "enter": False}, {"name": "real", "enter": True}]  # no file, no file link
        # asked for by name, a link answers with the folder it really is (what `check` saves too)
        through = call(c, "POST", "/api/data/browse", {"path": str(root / "link")}).json()
        assert through["path"] == str((root / "real").resolve())


def test_delete_previous_needs_typed_name(tmp_path):
    place = filled(tmp_path, "old-home")
    target = tmp_path / "new-home"
    with serving(place) as c:
        assert call(c, "POST", "/api/data/previous/delete", {"confirm": "old-home"}).json()["code"] == "no_previous"
    state = move.new_state()
    move.run(place.path, target, False, state, threading.Event())
    assert state["phase"] == "done"
    before = tree(place.path)
    assert before
    with serving(location.resolve(None, False)) as c:
        assert c.get("/api/data").json()["previous"]["path"] == str(place.path)
        for given in ({}, {"confirm": 5}, {"confirm": ""}, {"confirm": "new-home"}, {"confirm": "OLD-HOME"},
                      {"confirm": str(place.path)}):
            reply = call(c, "POST", "/api/data/previous/delete", given)
            assert (reply.status_code, reply.json()["code"]) == (400, "bad_confirm"), given
        assert call(c, "POST", "/api/data/previous/delete", {"confirm": "old-home", "derived": "yes"}).status_code == 400
        assert tree(place.path) == before  # nothing was deleted by a wrong name
        assert call(c, "POST", "/api/data/previous/delete", {"confirm": " old-home "}).status_code == 202

        def finished() -> bool:
            previous = c.get("/api/data").json()["previous"]
            return previous is None or (previous["deleting"] is False and previous["result"] is not None)

        assert wait_for(finished)
        assert tree(place.path) == {}  # the files the move listed are gone
    assert tree(target) == before  # the new place is untouched
