"""Work goes on during a sync (docs/design-work-during-sync.md): the snapshot of the settings, the reading registry
and the swap, the allowed / queued / refused actions, the list that waits for the sync's end, and the follow-up."""
import asyncio
import json
import shutil
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import duckdb
import pytest
import yaml

from askdb import basis, model, sources, uploads, web, worksync
from askdb.config import Project
from test_board import answer, seed
from test_web import LEFT, POST, RIGHT, SHOP, client, new_project, post, until, wait_idle

BASE = "/api/projects/shop"
DASH = BASE + "/dash"
REPO = str(Path(__file__).parent.parent)

# A sync process that says what a real one says (pinned, swap_wait, swapped, done) and ends when the test says so:
# `release` holds "ok", "fail" or "swap" (a file is consumed by the run that reads it).
FAKE = '''
import json, pathlib, sys, time
sys.path.insert(0, {repo!r})
from askdb import model
from askdb.config import Project
ctrl = pathlib.Path(sys.argv[1])
project = Project(sys.argv[2])
def say(event):
    print(json.dumps(event), flush=True)
project.pin()
with open(ctrl / "runs", "a") as runs:
    runs.write(project.digest() + "\\n")
say({{"stage": "pinned", "sha": project.digest(), "sources": [s["name"] for s in project.load()["sources"]]}})
(ctrl / "started").write_text("1")
while not (ctrl / "release").exists():
    time.sleep(0.02)
time.sleep(0.05)
mode = (ctrl / "release").read_text().strip()
(ctrl / "release").unlink()
if mode == "fail":
    sys.exit("boom")
if mode == "swap":
    say({{"stage": "swap_wait"}})
    sys.stdin.readline()
    (ctrl / "swapped").write_text("1")
    say({{"stage": "swapped"}})
model.pinned_done(project, {{}})
say({{"stage": "done", "stats": {{"tables": 1, "docs": 0, "skipped": 0, "problems": []}}}})
'''


class Rig:
    """A server over a copy of a project, whose sync is the fake process above."""

    def __init__(self, c, ctrl: Path):
        self.c, self.ctrl = c, ctrl

    @property
    def hub(self):
        if "shop" not in self.c.app.state.hubs:
            self.c.get(BASE)  # opens the project
        return self.c.app.state.hubs["shop"]

    @property
    def project(self) -> Project:
        return Project(self.c.workspace / "shop")

    def runs(self) -> int:
        file = self.ctrl / "runs"
        return len(file.read_text().split()) if file.exists() else 0

    def work(self) -> dict:
        return self.c.get(BASE).json()["sync_work"]

    def start(self, mode: str | None = None) -> None:
        """POST /sync, until the process has pinned its settings."""
        (self.ctrl / "started").unlink(missing_ok=True)
        assert post(self.c, BASE + "/sync").status_code == 202
        until(lambda: (self.ctrl / "started").exists() and self.hub.sync.get("pinned") is not None, "the pin")
        if mode:
            self.release(mode)

    def release(self, mode: str = "ok") -> None:
        (self.ctrl / "release").write_text(mode)

    def settle(self, runs: int | None = None, drain: bool = False) -> dict:
        """Until nothing runs and nothing is applied. `drain`: a follow-up that starts is let go on at once."""
        def quiet():
            work = self.work()
            if drain and work["syncing"] and not (self.ctrl / "release").exists():
                self.release()
            return not work["syncing"] and not work["applying"] and (runs is None or self.runs() == runs) and work
        return until(quiet, "the end of the sync and its list")

    def drain(self, runs: int | None = None) -> dict:
        return self.settle(runs, drain=True)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """One real `askdb sync` of the shop data, copied for each test."""
    base = tmp_path_factory.mktemp("worksync")
    shutil.copytree(SHOP / "data", base / "data")
    project = Project(base / "ws" / "shop")
    project.init()
    sources.add(project, str(base / "data"), "shop")
    model.sync(project)
    return base


@pytest.fixture
def rig(built, tmp_path, monkeypatch):
    shutil.copytree(built / "ws", tmp_path / "ws")  # times kept: the warehouse is as new as its settings
    script, ctrl = tmp_path / "fake.py", tmp_path / "ctrl"
    ctrl.mkdir()
    script.write_text(FAKE.format(repo=REPO), encoding="utf-8")
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: [sys.executable, str(script), str(ctrl), str(root)])
    with client(tmp_path / "ws") as c:
        c.workspace = tmp_path / "ws"
        yield Rig(c, ctrl)
        (ctrl / "release").write_text("ok")  # a test that left a sync running ends it
        for _ in range(100):
            if not c.app.state.hubs.get("shop") or not c.app.state.hubs["shop"].sync["running"]:
                break
            time.sleep(0.05)
        hub = c.app.state.hubs.get("shop")
        if hub and hub.sync["running"]:
            post(c, BASE + "/sync/cancel")


def extra_folder(base: Path, name: str) -> Path:
    folder = base / name
    folder.mkdir(exist_ok=True)
    (folder / "a.md").write_text(f"# {name}\n\nhello\n", encoding="utf-8")
    return folder


def add_source(r: Rig, name: str):
    return post(r.c, BASE + "/sources", {"type": "folder", "target": str(extra_folder(r.c.workspace.parent, name)), "name": name})


# --- the snapshot of the settings ---------------------------------------------------------------

def test_a_pinned_project_keeps_its_settings_and_refuses_to_save(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    sources.add(project, str(extra_folder(tmp_path, "one")), "one")
    project.overrides.write_text("rules:\n  - first\n", encoding="utf-8")
    pinned = Project(project.root)
    pinned.pin()
    before = pinned.digest()
    assert pinned.pinned_at and before == project.digest()
    sources.add(project, str(extra_folder(tmp_path, "two")), "two")  # edited after the pin
    project.overrides.write_text("rules:\n  - second\n", encoding="utf-8")
    assert [s["name"] for s in pinned.load()["sources"]] == ["one"] and pinned.load_overrides()["rules"] == ["first"]
    assert pinned.digest() == before != project.digest()
    pinned.load()["sources"].clear()  # a mutation of what load() gave does not leak into the next one
    pinned.load_overrides()["rules"].append("x")
    assert [s["name"] for s in pinned.load()["sources"]] == ["one"] and pinned.load_overrides()["rules"] == ["first"]
    with pytest.raises(RuntimeError):
        pinned.save({"sources": []})
    assert [s["name"] for s in project.load()["sources"]] == ["one", "two"]  # and the next sync sees the edits
    again = Project(project.root)
    again.pin()
    assert [s["name"] for s in again.load()["sources"]] == ["one", "two"] and again.load_overrides()["rules"] == ["second"]


def test_windows_config_reader_retries_sharing_conflicts_without_inventing_empty_settings(tmp_path, monkeypatch):
    from askdb import osdep

    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [{"name": "one"}]})
    raw = Path.read_bytes
    attempts = []

    def busy(path):
        if path == project.config_path:
            attempts.append(path)
            if len(attempts) <= 2 or len(attempts) > 3:
                raise PermissionError("locked")
        return raw(path)

    with monkeypatch.context() as patch:
        patch.setattr(osdep, "WINDOWS", True)
        patch.setattr(Path, "read_bytes", busy)
        assert project.load()["sources"] == [{"name": "one"}]
        assert len(attempts) == 3
        with pytest.raises(PermissionError):
            project.pin()
        assert project.pinned is None and 3 < len(attempts) <= 12


def test_a_save_is_never_seen_half_written(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    stop, failures = threading.Event(), []

    def read():
        reader = Project(project.root)
        while not stop.is_set():
            try:
                assert isinstance(reader.load()["sources"], list)
            except Exception as exc:  # a half file would not parse, or would be empty
                failures.append(repr(exc))

    thread = threading.Thread(target=read)
    thread.start()
    try:
        for n in range(300):
            project.save({"sources": [{"name": f"s{n}-" + "x" * 3000, "type": "folder", "path": "/tmp"}] * 5})
    finally:
        stop.set()
        thread.join()
    assert failures == [] and not [p for p in project.root.iterdir() if ".tmp-" in p.name]


def test_the_warehouse_is_as_new_as_the_pin_so_a_mid_sync_edit_stays_stale(built, tmp_path, monkeypatch):
    shutil.copytree(built / "ws", tmp_path / "ws")
    shutil.copytree(built / "data", tmp_path / "data")
    project = Project(tmp_path / "ws" / "shop")
    config = project.load()
    config["sources"][0]["path"] = str(tmp_path / "data")
    project.save(config)
    real, edited = model.load_sources, []

    def edit_while_loading(p, *args, **kwargs):
        if not edited:  # another process changes project.yaml and overrides.yml after the pin
            other = Project(project.root)
            changed = other.load()
            changed["sources"].append({"name": "late", "type": "folder", "path": str(extra_folder(tmp_path, "late"))})
            other.save(changed)
            other.overrides.write_text("rules:\n  - late\n", encoding="utf-8")
            edited.append(1)
        return real(p, *args, **kwargs)

    monkeypatch.setattr(model, "load_sources", edit_while_loading)
    events = []
    model.sync(project, progress=events.append, full=True)
    assert edited and project.warehouse.stat().st_mtime_ns == project.pinned_at
    assert events[0]["stage"] == "pinned" and events[0]["sources"] == ["shop"]
    assert events[0]["sha"] != Project(project.root).digest()  # the files are not what was pinned
    assert [row[0] for row in duckdb.connect(str(project.warehouse), read_only=True).execute(
        "SELECT DISTINCT source FROM docs.files").fetchall()] == ["shop"]  # "late" was not read
    assert web.warehouse_state(Project(project.root))["stale"] is True
    found = worksync.pin_record(Project(project.root))
    assert found["sources"] == ["shop"] and found["sha"] == events[0]["sha"] != Project(project.root).digest()
    assert worksync.needs_sync(Project(project.root))


# --- the project payload ------------------------------------------------------------------------

def test_the_payload_says_what_a_sync_does_to_the_screen(rig):
    idle = rig.c.get(BASE).json()
    assert idle["sync_work"] == {"syncing": False, "auto": False, "swapping": False, "applying": False,
                                 "synced_at": idle["warehouse"]["synced_at"], "swapped_at": None, "follow_up": True,
                                 "needs_sync": False, "pending": []}
    assert idle["sources"][0]["pending"] is None
    rig.start()
    assert rig.work()["syncing"] is True
    added = add_source(rig, "late")
    assert added.status_code == 201 and added.json()["applies"] == "next_sync"
    shown = {s["name"]: s["pending"] for s in rig.c.get(BASE).json()["sources"]}
    assert shown == {"shop": None, "late": "sync"} and rig.work()["needs_sync"] is True
    jobs = rig.c.get("/api/jobs").json()["running"]
    assert jobs[0]["meanwhile"] == "동기화 중에도 질문, 대시보드, 자료 추가를 계속할 수 있습니다."
    rig.release()
    rig.drain(2)  # the follow-up for "late"
    assert rig.work()["needs_sync"] is False


def test_project_poll_never_reports_idle_between_sync_and_applying_its_list(rig, monkeypatch):
    hub, project = rig.hub, rig.project
    state = hub.sync
    state["running"] = True
    item = worksync.enqueue(project, "remove_source", "shop 제거", "shop")
    payload = worksync.payload

    def during_finish(*args):
        # The worker reads the queue just as run_sync clears running, before hold sets applying.
        state["running"] = False
        try:
            return payload(*args)
        finally:
            worksync.hold(project, hub, state)

    monkeypatch.setattr(worksync, "payload", during_finish)
    reply = rig.c.get(BASE).json()
    assert state["applying"] and reply["sync_work"]["pending"] == [item]
    assert reply["sync_work"]["syncing"] and reply["sync"]["running"] and reply["busy"] == "sync"
    assert not reply["sync_work"]["applying"] and not reply["sync"].get("applying")


def test_a_source_added_during_the_first_sync_of_this_version_waits_too(rig):
    """No `sync-pin.json` yet (a project last synced by an older version): the running sync's own list decides."""
    (rig.project.local / worksync.PIN).unlink(missing_ok=True)
    rig.start()
    assert add_source(rig, "late").status_code == 201
    shown = {s["name"]: s["pending"] for s in rig.c.get(BASE).json()["sources"]}
    assert shown == {"shop": None, "late": "sync"}
    rig.release()
    rig.drain(2)


def test_the_swap_stays_news_when_a_follow_up_starts_at_once(rig):
    """A follow-up begins right after the swap: the pages still hear of the swap (their 다시 불러오기)."""
    rig.start()
    assert add_source(rig, "late").status_code == 201
    rig.hub.sync["swapped_at"] = "2026-12-17T10:00:00"  # what the "swapped" event of this sync left
    rig.release()
    until(lambda: rig.runs() == 2, "the follow-up")
    assert rig.work()["swapped_at"] == "2026-12-17T10:00:00"
    rig.release()
    rig.settle(2)


# --- allowed during a sync -------------------------------------------------------------------------

def test_what_is_allowed_during_a_sync_answers_with_applies(rig):
    c = rig.c
    rig.project.overrides.write_text(
        "joins: []\nmetrics:\n  - {name: m1, sql: SELECT 1, status: draft}\n", encoding="utf-8")
    rig.start()
    seen = {}

    def ok(label, reply, status=(200, 201)):
        assert reply.status_code in status, (label, reply.text)
        seen[label] = reply.json()
        assert reply.json()["applies"] == "next_sync", (label, reply.json())
        return reply.json()

    ok("add source", add_source(rig, "late"))
    ok("category", post(c, BASE + "/sources/late/category", {"category": None}, method="PUT"))
    ok("paths", post(c, BASE + "/sources/paths", {"map": [{"name": "late", "path": str(rig.c.workspace.parent / "late")}]}, method="PUT"))
    ok("bundle", post(c, BASE + "/sources", {"type": "files", "name": "docs"}))
    sent = c.post(BASE + "/sources/docs/files", content=b"hello", headers={
        **POST, "Content-Type": "application/octet-stream", "X-Askdb-Path": quote("a.md")})
    ok("upload", sent)
    sha = c.get(BASE + "/review").json()["overrides"]["sha"]
    ok("metric", post(c, BASE + "/review/metrics", {"name": "m1", "status": "rejected", "sha": sha}))
    sha = c.get(BASE + "/review").json()["overrides"]["sha"]
    ok("join", post(c, BASE + "/review/joins", {"left": LEFT, "right": RIGHT, "status": "reviewed", "sha": sha}))
    made = ok("dashboard", post(c, DASH + "/new", {"title": "대시보드"}))
    ok("dashboard folder", post(c, DASH + "/folders", {"parent": "", "name": "폴더"}))
    ok("dashboard rename", post(c, DASH + "/rename", {"type": "dashboard", "id": made["id"], "title": "둘", "sha": made["sha"]}))
    note = ok("wiki note", post(c, BASE + "/wiki/tree/note", {"folder": "", "title": "메모"}))["path"]
    ok("wiki folder", post(c, BASE + "/wiki/tree/folder", {"parent": "", "name": "묶음"}))
    page = c.get(BASE + "/wiki/pages/" + quote(note))
    assert page.status_code == 200, page.text
    ok("wiki save", post(c, BASE + "/wiki/pages/" + quote(note), {"action": "save", "sha": page.json()["sha"], "text": "# 메모\n\n본문\n"}))
    assert "sources" in c.get(BASE).json()
    # a wiki write while a sync runs asks for one index after it, not now
    assert [i["kind"] for i in c.get(BASE + "/after-sync").json()["items"]] == ["wiki_index"]
    rig.release()
    rig.drain()
    assert [s["name"] for s in c.get(BASE).json()["sources"]] == ["shop", "late", "docs"]
    assert (rig.project.root / "uploads" / "docs" / "a.md").read_bytes() == b"hello"


def test_a_site_source_setting_is_allowed_too(rig):
    project = rig.project
    config = project.load()
    config["sources"].append({"name": "site", "type": "site", "url": "http://x.test/", "dir": "site"})
    project.save(config)
    rig.start()
    reply = post(rig.c, BASE + "/sources/site", {"render": None}, method="PATCH")
    assert reply.status_code == 200 and reply.json()["applies"] == "next_sync"
    rig.release()
    rig.drain()


def test_what_is_refused_says_why_and_what_to_do(rig, monkeypatch):
    c = rig.c
    config = rig.project.load()
    config["sources"].append({"name": "gh", "type": "github", "url": "https://github.com/o/r", "dir": "o__r", "analytics": {}})
    rig.project.save(config)
    rig.start()
    again = post(c, BASE + "/sync")
    assert (again.status_code, again.json()) == (409, {"error": "이미 동기화 중입니다. 끝나면 바뀐 자료를 이어서 동기화합니다.", "code": "sync"})
    wanted = {
        "fetch": (post(c, BASE + "/sources/shop/git/fetch", {"branch": "main"}), "동기화가 같은 저장소를 받고 있습니다. 끝난 뒤 다시 누르세요."),
        "reset": (post(c, BASE + "/sources/gh/repo/reset", {"confirm": True}), "동기화가 이 캐시를 읽고 있습니다. 끝난 뒤 다시 누르세요."),
        "retry": (post(c, BASE + "/skipped/retry", {}), "동기화가 끝난 뒤 다시 시도하세요."),
        "build": (post(c, BASE + "/wiki/build", {"sources": ["shop"]}), "동기화가 끝나면 시작할 수 있습니다."),
        "text": (post(c, BASE + "/wiki/text/run"), "동기화가 끝나면 시작할 수 있습니다."),
        "backup": (post(c, BASE + "/backup"), "동기화가 끝나면 백업할 수 있습니다."),
        "export": (post(c, BASE + "/export"), "동기화가 끝나면 백업할 수 있습니다."),
    }
    for label, (reply, text) in wanted.items():
        assert (reply.status_code, reply.json()["code"], reply.json()["error"]) == (409, "sync", text), (label, reply.text)
    # a sentence each: no second one, no "회사"
    for reply, text in wanted.values():
        assert "회사" not in reply.text
    rig.release()
    rig.settle()


def test_an_evaluation_is_refused_until_the_sync_ends_and_a_sync_waits_for_it(rig):
    rig.hub.eval = {"running": True}
    refused = post(rig.c, BASE + "/sync")
    assert (refused.status_code, refused.json()["error"]) == (409, "평가가 끝나면 동기화할 수 있습니다. 지금 하려면 평가를 중지하세요.")
    rig.hub.eval = {}
    rig.hub.wiki = {"running": True}
    refused = post(rig.c, BASE + "/sync")
    assert refused.json()["error"] == "위키 만들기가 끝나면 동기화할 수 있습니다. 지금 하려면 중지하세요."
    rig.hub.wiki = {}
    rig.start()
    started = post(rig.c, BASE + "/evals/runs", {})
    assert started.status_code == 409 and started.json()["code"] == "sync" and started.json()["error"] == "동기화가 끝나면 시작할 수 있습니다."
    rig.release()
    rig.settle()


# --- queued until the sync ends --------------------------------------------------------------------

def two_sources(rig):
    assert add_source(rig, "one").status_code == 201
    assert add_source(rig, "two").status_code == 201
    # the pin record of the last sync says that they were read
    pin = rig.project.local / "sync-pin.json"
    pin.write_text(json.dumps({"sha": "0" * 64, "sources": ["shop", "one", "two"], "at": "x"}))


def test_a_pinned_source_is_removed_after_the_sync_and_a_follow_up_reads_the_rest(rig):
    two_sources(rig)
    rig.start()
    queued = post(rig.c, BASE + "/sources/one", method="DELETE")
    assert queued.status_code == 202 and set(queued.json()) == {"queued"}
    item = queued.json()["queued"]
    assert item["kind"] == "remove_source" and item["label"] == "one 제거" and item["source"] == "one" and item["error"] is None
    assert len(item["id"]) == 12 and "applies" not in queued.json()
    assert post(rig.c, BASE + "/sources/one", method="DELETE").json()["queued"]["id"] == item["id"]  # once
    listed = rig.c.get(BASE + "/after-sync").json()
    assert listed["follow_up"] is True and [i["id"] for i in listed["items"]] == [item["id"]]
    assert {s["name"]: s["pending"] for s in rig.c.get(BASE).json()["sources"]}["one"] == "remove"
    assert rig.work()["pending"][0]["id"] == item["id"]
    assert "one" in [s["name"] for s in rig.project.load()["sources"]]  # not yet
    rig.release()
    work = rig.drain(2)  # the sync, then the follow-up for the removal
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop", "two"] and work["pending"] == []
    assert rig.hub.sync["follow_up"] is True


def test_a_cancelled_item_is_not_applied(rig):
    two_sources(rig)
    rig.start()
    item = post(rig.c, BASE + "/sources/one", method="DELETE").json()["queued"]
    assert post(rig.c, f"{BASE}/after-sync/{item['id']}", method="DELETE").json() == {"cancelled": item["id"]}
    assert post(rig.c, f"{BASE}/after-sync/{item['id']}", method="DELETE").status_code == 404
    assert post(rig.c, f"{BASE}/after-sync/nothing", method="DELETE").status_code == 404
    rig.release()
    rig.settle()
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop", "one", "two"] and rig.runs() == 1


def test_a_failed_or_cancelled_sync_still_applies_the_list_and_starts_no_follow_up(rig):
    two_sources(rig)
    rig.start()
    post(rig.c, BASE + "/sources/one", method="DELETE")
    rig.release("fail")
    work = rig.settle()
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop", "two"] and rig.runs() == 1
    assert "boom" in rig.hub.sync["error"] and work["pending"] == []
    rig.start()
    post(rig.c, BASE + "/sources/two", method="DELETE")
    assert post(rig.c, BASE + "/sync/cancel").json() == {"cancelled": True}
    rig.settle()
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop"] and rig.runs() == 2


def test_stale_pin_on_disk_does_not_restart_an_unchanged_sync(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    project.local.mkdir(exist_ok=True)
    (project.local / worksync.PIN).write_text(json.dumps({"sha": "0" * 64}), encoding="utf-8")
    assert worksync.needs_sync(project)  # the last saved record is stale
    done = {"cancelled": False, "result": {}}
    assert not worksync.hold(project, None, dict(done))
    state = dict(done, config_sha=project.digest())
    assert not worksync.hold(project, None, state)
    project.overrides.write_text("rules: []", encoding="utf-8")
    assert worksync.hold(project, None, state)


def test_the_follow_up_runs_once_per_change_and_only_after_success(rig):
    rig.start()
    assert add_source(rig, "one").status_code == 201  # a change during the sync
    rig.release()
    until(lambda: rig.runs() == 2, "the follow-up")
    assert rig.hub.sync["follow_up"] is True and rig.work()["syncing"]
    assert add_source(rig, "two").status_code == 201  # and another during the follow-up
    rig.release()
    until(lambda: rig.runs() == 3, "the follow-up of the follow-up")
    rig.release()  # nothing changed meanwhile: it is the last
    rig.settle(3)
    time.sleep(0.3)
    assert rig.runs() == 3 and rig.work()["needs_sync"] is False


def test_no_follow_up_without_a_change_or_when_it_is_off(rig):
    rig.start("ok")
    rig.settle(1)
    time.sleep(0.2)
    assert rig.runs() == 1
    assert post(rig.c, BASE + "/after-sync/settings", {"follow_up": False}, method="PUT").json() == {"follow_up": False}
    assert rig.c.get(BASE + "/after-sync").json()["follow_up"] is False and rig.work()["follow_up"] is False
    rig.start()
    add_source(rig, "late")
    rig.release()
    rig.settle(2)
    time.sleep(0.2)
    assert rig.runs() == 2 and rig.work()["needs_sync"] is True


def test_a_source_added_after_the_pin_is_removed_at_once(rig):
    rig.start()
    assert add_source(rig, "late").status_code == 201
    gone = post(rig.c, BASE + "/sources/late", method="DELETE")
    assert gone.status_code == 200 and gone.json()["removed"]["name"] == "late"
    rig.release()
    rig.settle()


def test_stopping_the_sync_removes_the_source_and_starts_a_new_sync(rig):
    two_sources(rig)
    rig.start()
    first = post(rig.c, BASE + "/sources/two", method="DELETE").json()["queued"]  # another item waits
    gone = post(rig.c, BASE + "/sources/one?stop=1", method="DELETE")
    assert gone.status_code == 200 and gone.json()["removed"]["name"] == "one" and gone.json()["restarted"] is True
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop"]  # the other item went too
    assert rig.c.get(BASE + "/after-sync").json()["items"] == [] and first
    until(lambda: rig.runs() == 2, "the new sync")
    assert rig.work()["syncing"]
    rig.release()
    rig.drain()


def test_an_automatic_sync_gives_way_instead_of_queueing(rig):
    two_sources(rig)
    rig.start()
    rig.hub.sync["auto"] = True
    gone = post(rig.c, BASE + "/sources/one", method="DELETE")
    assert gone.status_code == 200 and gone.json()["removed"]["name"] == "one"
    assert not rig.work()["syncing"] and rig.runs() == 1


def test_a_file_of_a_bundle_is_deleted_after_the_sync_and_before_the_bundle_goes(rig, monkeypatch):
    assert post(rig.c, BASE + "/sources", {"type": "files", "name": "docs"}).status_code == 201
    for name in ("a.md", "b.md"):
        rig.c.post(BASE + "/sources/docs/files", content=b"x", headers={
            **POST, "Content-Type": "application/octet-stream", "X-Askdb-Path": name})
    pin = rig.project.local / "sync-pin.json"
    pin.write_text(json.dumps({"sha": "0" * 64, "sources": ["shop", "docs"], "at": "x"}))
    rig.start()
    deleted = post(rig.c, BASE + "/sources/docs/files", {"path": "a.md"}, method="DELETE")
    assert deleted.status_code == 202 and deleted.json()["queued"]["kind"] == "delete_file"
    assert deleted.json()["queued"]["label"] == "a.md 삭제 (docs)" and deleted.json()["queued"]["path"] == "a.md"
    post(rig.c, BASE + "/sources/docs", method="DELETE")
    order = []
    real_delete, real_remove = uploads.delete, sources.remove
    monkeypatch.setattr(uploads, "delete", lambda *a: (order.append("delete_file"), real_delete(*a))[1])
    monkeypatch.setattr(sources, "remove", lambda *a: (order.append("remove_source"), real_remove(*a))[1])
    assert (rig.project.root / "uploads" / "docs" / "a.md").exists()
    rig.release()
    rig.drain(2)
    assert order == ["delete_file", "remove_source"]
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop"]


def test_a_file_is_deleted_at_once_when_nothing_syncs_and_an_answer_no_longer_blocks_it(rig):
    assert post(rig.c, BASE + "/sources", {"type": "files", "name": "docs"}).status_code == 201
    rig.c.post(BASE + "/sources/docs/files", content=b"x", headers={
        **POST, "Content-Type": "application/octet-stream", "X-Askdb-Path": "a.md"})
    rig.hub.asks["c"] = object()  # an answer runs
    try:
        gone = post(rig.c, BASE + "/sources/docs/files", {"path": "a.md"}, method="DELETE")
    finally:
        rig.hub.asks.clear()
    assert gone.status_code == 200 and gone.json() == {"deleted": "a.md"}


def test_an_item_that_fails_keeps_its_error_and_the_others_still_run(rig, monkeypatch):
    two_sources(rig)
    rig.start()
    one = post(rig.c, BASE + "/sources/one", method="DELETE").json()["queued"]
    post(rig.c, BASE + "/sources/two", method="DELETE")
    real = sources.remove

    def remove(project, name):
        if name == "one":
            raise SystemExit("파일이 열려 있습니다.")
        return real(project, name)

    monkeypatch.setattr(sources, "remove", remove)
    rig.release()
    work = rig.drain(2)
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop", "one"]
    [left] = work["pending"]
    assert left["id"] == one["id"] and left["error"] == "파일이 열려 있습니다."
    assert post(rig.c, f"{BASE}/after-sync/{one['id']}/retry").json()["item"]["error"] == "파일이 열려 있습니다."
    monkeypatch.setattr(sources, "remove", real)
    assert post(rig.c, f"{BASE}/after-sync/{one['id']}/retry").json() == {"done": one["id"]}
    assert [s["name"] for s in rig.project.load()["sources"]] == ["shop"]


def test_a_retry_while_a_sync_runs_is_refused_and_the_list_is_not_retried_by_itself(rig, monkeypatch):
    two_sources(rig)
    worksync.enqueue(rig.project, "remove_source", "one 제거", "one")
    data = worksync.load(rig.project)
    data["items"][0]["error"] = "x"
    worksync.save(rig.project, data)
    rig.start()
    refused = post(rig.c, f"{BASE}/after-sync/{data['items'][0]['id']}/retry")
    assert (refused.status_code, refused.json()["code"]) == (409, "sync")
    rig.release()
    rig.settle()
    assert [i["id"] for i in worksync.load(rig.project)["items"]] == [data["items"][0]["id"]]  # kept, error and all


def test_a_cancel_is_refused_while_the_list_is_applied(rig):
    two_sources(rig)
    item = worksync.enqueue(rig.project, "remove_source", "one 제거", "one")
    rig.c.get(BASE)
    rig.hub.sync["applying"] = True
    refused = post(rig.c, f"{BASE}/after-sync/{item['id']}", method="DELETE")
    assert (refused.status_code, refused.json()["code"]) == (409, "applying")
    rig.hub.sync.pop("applying")


def test_a_list_left_by_a_restart_runs_once_when_the_project_is_opened(rig, tmp_path):
    sources.add(rig.project, str(extra_folder(tmp_path, "one")), "one")  # written by the server that stopped
    worksync.enqueue(rig.project, "remove_source", "one 제거", "one")
    assert "one" in [s["name"] for s in rig.project.load()["sources"]]
    # the server of this test has not opened the project yet: the first opening applies the list, no follow-up
    until(lambda: rig.c.get(BASE).status_code == 200 and "one" not in [s["name"] for s in rig.project.load()["sources"]],
          "the list of the earlier run")
    rig.settle()
    time.sleep(0.2)
    assert rig.runs() == 0 and rig.work()["pending"] == []


def test_the_automatic_sync_waits_while_the_list_is_applied(rig):
    from askdb import autosync

    rig.c.get(BASE)
    hub, project = rig.hub, rig.project
    assert autosync._quiet(hub, project)
    hub.sync["applying"] = True
    assert not autosync._quiet(hub, project)
    hub.sync.pop("applying")
    worksync.enqueue(project, "remove_source", "x 제거", "x")
    assert not autosync._quiet(hub, project)


# --- reads and the swap ------------------------------------------------------------------------

def test_a_read_is_held_while_the_swap_waits_for_the_one_inside(rig, monkeypatch):
    hold, inside = threading.Event(), threading.Event()
    real = web.run_query

    def query(path, text, **kwargs):
        if "hold" in text:
            inside.set()
            assert hold.wait(20)
        return real(path, text, **kwargs)

    monkeypatch.setattr(web, "run_query", query)
    c, results = rig.c, {}
    first = threading.Thread(target=lambda: results.update(first=post(c, BASE + "/sql", {"sql": "SELECT 1 AS hold"})))
    first.start()
    assert inside.wait(10) and rig.hub.readers == 1
    rig.start("swap")
    until(lambda: rig.hub.sync.get("swapping"), "swap_wait")
    time.sleep(0.5)
    assert not (rig.ctrl / "swapped").exists()  # the reader inside delays "go"
    second = threading.Thread(target=lambda: results.update(second=post(c, BASE + "/sql", {"sql": "SELECT 2"})))
    second.start()
    time.sleep(0.5)
    assert "second" not in results  # held, not failed
    hold.set()
    first.join(20)
    until(lambda: (rig.ctrl / "swapped").exists(), "go")
    second.join(20)
    assert results["first"].status_code == 200 and results["second"].status_code == 200
    assert results["second"].json()["rows"] == [[2]] and rig.hub.readers == 0
    rig.settle()
    assert rig.hub.sync["swapped_at"] and rig.work()["swapped_at"]


def test_a_read_held_past_the_bound_is_answered_503_with_retry_after(rig, monkeypatch):
    monkeypatch.setattr(web, "HOLD_SECONDS", 0.3)
    rig.c.get(BASE)
    rig.hub.sync["swapping"] = True
    reply = post(rig.c, BASE + "/sql", {"sql": "SELECT 1"})
    assert reply.status_code == 503 and reply.headers["retry-after"] == "5"
    assert reply.json() == {"error": web.SWAP_BUSY, "code": "swapping"} and rig.hub.readers == 0
    rig.hub.sync.pop("swapping")
    assert post(rig.c, BASE + "/sql", {"sql": "SELECT 1"}).status_code == 200


def test_the_gate_waits_for_a_reader_and_opens_with_a_steady_stream_of_them():
    class Stdin:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(data)

        async def drain(self):
            pass

    class Proc:
        def __init__(self):
            self.stdin = Stdin()
            self.checked = asyncio.Event()

        @property
        def returncode(self):
            self.checked.set()
            return None

    async def scenario():
        hub, proc = web.Hub(), Proc()
        hub.readers = 1
        gate = asyncio.create_task(web.open_gate(hub, proc))
        await asyncio.wait_for(proc.checked.wait(), 5)
        done, _ = await asyncio.wait([gate], timeout=0.5)
        assert not done and proc.stdin.written == []  # a reader is inside
        hub.readers = 0
        await asyncio.wait_for(gate, 5)
        assert proc.stdin.written == [b"go\n"]
        # Hold all five first reads inside until the swap starts. Sampling on a timer could
        # catch every reader between exit and re-entry, particularly with coarse timers.
        hub, proc = web.Hub(), Proc()
        count = 5
        inside, drain, retrying, resumed = (asyncio.Event() for _ in range(4))
        stop, entered, waiting, back = False, [], set(), set()

        async def stream(index):
            while not stop:
                if drain.is_set():
                    waiting.add(index)
                    if len(waiting) == count:
                        retrying.set()
                async with web.reading(hub, wait=5):
                    entered.append(index)
                    if not drain.is_set():
                        if len(entered) == count:
                            inside.set()
                        await drain.wait()
                    else:
                        back.add(index)
                        if len(back) == count:
                            resumed.set()
                        await asyncio.sleep(0.05)
                await asyncio.sleep(0)

        streams = [asyncio.create_task(stream(i)) for i in range(count)]
        await asyncio.wait_for(inside.wait(), 5)
        assert hub.readers == count
        hub.sync["swapping"] = True
        gate = asyncio.create_task(web.open_gate(hub, proc))
        await asyncio.wait_for(proc.checked.wait(), 5)
        assert not gate.done() and proc.stdin.written == []
        drain.set()
        await asyncio.wait_for(retrying.wait(), 5)
        await asyncio.wait_for(gate, 5)
        assert proc.stdin.written == [b"go\n"] and hub.readers == 0
        done, _ = await asyncio.wait(streams, timeout=0.3, return_when=asyncio.FIRST_COMPLETED)
        assert not done and len(entered) == count  # no reader returned, timed out or re-entered during the swap
        hub.sync.pop("swapping")
        await asyncio.wait_for(resumed.wait(), 5)
        stop = True
        await asyncio.gather(*streams)
        assert len(entered) >= count * 2 and hub.readers == 0

    asyncio.run(scenario())


def test_a_source_added_exactly_between_swap_wait_and_swapped_is_kept_for_the_next_sync(rig, monkeypatch):
    hold, inside = threading.Event(), threading.Event()
    real = web.run_query

    def query(path, text, **kwargs):
        if "hold" in text:
            inside.set()
            assert hold.wait(20)
        return real(path, text, **kwargs)

    monkeypatch.setattr(web, "run_query", query)
    c = rig.c
    reader = threading.Thread(target=lambda: post(c, BASE + "/sql", {"sql": "SELECT 1 AS hold"}))
    reader.start()
    assert inside.wait(10)
    rig.start("swap")
    until(lambda: rig.hub.sync.get("swapping"), "swap_wait")
    assert not (rig.ctrl / "swapped").exists()
    assert add_source(rig, "between").status_code == 201  # the process waits for "go": its copy is pinned
    hold.set()
    reader.join(20)
    until(lambda: rig.runs() == 2, "the follow-up")  # the add is read by the next sync
    assert "between" in [s["name"] for s in rig.project.load()["sources"]]
    assert worksync.pin_record(rig.project)["sources"] == ["shop"]  # the first sync did not read it
    rig.release()
    rig.settle(2)
    assert worksync.pin_record(rig.project)["sources"] == ["shop", "between"] and rig.work()["needs_sync"] is False


# --- the dashboards (the owner's report) ------------------------------------------------------

@pytest.fixture
def dashes(tmp_path, monkeypatch):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    sources.add(project, str(extra_folder(tmp_path, "data")), "shop")
    con = duckdb.connect(str(project.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(project)
    script, ctrl = tmp_path / "fake.py", tmp_path / "ctrl"
    ctrl.mkdir()
    script.write_text(FAKE.format(repo=REPO), encoding="utf-8")
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: [sys.executable, str(script), str(ctrl), str(root)])
    with client(tmp_path / "ws") as c:
        c.workspace = tmp_path / "ws"
        yield project, Rig(c, ctrl)
        (ctrl / "release").write_text("ok")
        until(lambda: not c.app.state.hubs["shop"].sync["running"], "the end")


def test_cards_are_computed_from_the_previous_warehouse_during_a_sync(dashes):
    project, r = dashes
    c = r.c
    cid, eid = seed(project, answer())
    made = post(c, DASH + "/new", {"title": "주간"}).json()
    cards = [post(c, f"{DASH}/b/{made['id']}/cards", {"chat": cid, "entry": eid, "view": view}).json()["id"]
             for view in ("table", "chart")]
    assert [x["state"] for x in c.get(f"{DASH}/b/{made['id']}").json()["cards"]] == ["pending", "pending"]
    r.start()
    assert r.work()["syncing"]
    found = post(c, f"{DASH}/b/{made['id']}/refresh").json()
    assert found["busy"] is False and [x["state"] for x in found["cards"]] == ["ok", "ok"], found  # not "pending" for the whole sync
    assert all(x["result"]["rows"] for x in found["cards"] if x["id"] == cards[0])
    # and everything a person does to a dashboard goes on
    page = c.get(f"{DASH}/b/{made['id']}").json()
    patched = post(c, f"{DASH}/b/{made['id']}", {"sha": page["sha"], "ops": [{"op": "note", "note": "메모"}]}, method="PATCH")
    assert patched.status_code == 200 and patched.json()["applies"] == "next_sync", patched.text
    again = post(c, DASH + "/new", {"title": "둘째"})
    assert again.status_code == 201 and again.json()["applies"] == "next_sync"
    pinned = post(c, f"{DASH}/b/{again.json()['id']}/cards", {"chat": cid, "entry": eid, "view": "table"})
    assert pinned.status_code == 201 and pinned.json()["applies"] == "next_sync"
    old = post(c, BASE + "/dash/new", {"title": "셋째"})
    assert old.status_code == 201
    r.release()
    r.drain()


def test_no_source_file_still_names_the_old_gates():
    names = ("idle_for_edit", "must_be_free")
    found = [p.name for p in (Path(REPO) / "askdb").glob("*.py") if any(n in p.read_text(encoding="utf-8") for n in names)]
    assert found == []
