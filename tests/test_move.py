"""Moving the workspace: plan, copy, verify, switch, recovery, deleting the old copy (design §4, T1 T3 T4
T5 T6 T7 T10). Every folder is under tmp_path; the config folder is the fixture's."""
import dataclasses
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import unicodedata
from collections import namedtuple
from pathlib import Path

import duckdb
import pytest

from askdb import backends, location, model, move, osdep
from askdb.config import Project

Usage = namedtuple("Usage", "total used free")
ROOT = Path(__file__).parent.parent
OLD = 1_600_000_000_000_000_000  # ns: an old modification time, to see that it is kept


class Crash(BaseException):
    """A process that died: `run` must not catch it, so that nothing is rolled back."""


class World:
    def __init__(self, base: Path):
        self.base = base
        self.src = base / "src"
        self.dst = base / "dst"
        self.cancel = threading.Event()
        self.state = move.new_state()

    def run(self, skip_derived: bool = False, target: Path | None = None) -> dict:
        self.state = move.new_state()
        move.run(self.src, target or self.dst, skip_derived, self.state, self.cancel)
        return self.state

    def prepare(self, skip_derived: bool = False):
        """plan + begin + copy, the way `run` does, for tests that look between the steps."""
        found = move.plan(self.src, skip_derived)
        move_id = move.begin(self.src, self.dst, found)
        move.copy(found, self.dst, move_id, self.state, self.cancel)
        return found, move_id


def file(path: Path, data: bytes = b"x", mode: int = 0o644, mtime: int = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)
    os.utime(path, ns=(mtime, mtime))
    return path


def warehouse(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE t(a INTEGER)")
    con.execute("INSERT INTO t VALUES (1), (2), (3)")
    con.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    w = World(tmp_path)
    w.src.mkdir(mode=0o700)
    ident = location.write_marker(w.src)
    for name in ("alpha", "베타"):
        file(w.src / name / "project.yaml", f"sources: []\nname: {name}\n".encode())
    alpha = w.src / "alpha"
    file(alpha / "semantic" / "overrides.yml", b"rules: []\n")
    file(alpha / "chats" / "a.json", b'{"q": "hello"}', 0o600)
    file(alpha / "uploads" / "data.csv", b"a,b\n1,2\n" * 50, 0o600)
    file(alpha / "wiki" / "page.md", "# 위키\n".encode())
    (alpha / "local").mkdir()
    warehouse(alpha / "warehouse.duckdb")
    os.utime(alpha / "warehouse.duckdb", ns=(OLD, OLD))
    file(alpha / "repos" / "r" / ".git" / "objects" / "pack" / "p.pack", b"PACK" * 100, 0o444)
    file(alpha / "sites" / "s" / "index.html", b"<p>hi</p>")
    file(w.src / "_backups" / "alpha-manual.zip", b"PK" * 20)
    file(w.src / "베타" / "uploads" / "n.txt", b"n", 0o600)
    location.remember(w.src, ident)
    return w


def servable(folder: Path) -> bool:
    return folder.is_dir() and location.tombstone(folder) is None and location.incoming(folder) is None


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and not p.is_symlink()}


# --- plan ---------------------------------------------------------------------------------------

def test_plan_counts_files_bytes_and_longest_path(world):
    found = move.plan(world.src)
    on_disk = tree(world.src)
    assert {e.rel for e in found.files} == set(on_disk)
    assert found.bytes == sum(len(v) for v in on_disk.values())
    assert found.longest == max(len(rel) for rel in [*on_disk, *found.dirs])
    assert found.largest == max(len(v) for v in on_disk.values())
    assert found.projects == ["alpha", "베타"] and found.warehouses == ["alpha/warehouse.duckdb"]
    assert "alpha/local" in found.dirs and found.dirs == sorted(found.dirs, key=lambda r: r.split("/"))
    assert all(found.dirs.index(rel.rsplit("/", 1)[0]) < found.dirs.index(rel)
               for rel in found.dirs if "/" in rel)  # parents first
    assert found.summary() == {"files": len(on_disk), "bytes": found.bytes, "projects": 2, "skipped": 0, "links": 0}
    assert sorted(os.listdir(world.src)) == sorted(["_backups", "alpha", "베타", location.MARKER])


def test_plan_skips_tmp_building_lock_and_restore_leftovers(world):
    alpha = world.src / "alpha"
    for name in ("x.tmp", "warehouse.duckdb.building", "warehouse.duckdb.building.wal", "warehouse.duckdb.lock",
                 "warehouse.duckdb.wal", "f.askdb-part"):
        file(alpha / name, b"" if name.endswith(".wal") else b"junk")
    file(alpha / ".tmp" / "inner.txt")
    file(alpha / ".restore-1" / "f")
    file(world.src / ".askdb.lock")
    file(world.src / ".askdb-probe-ab" / "p")
    file(world.src / ".DS_Store")
    found = move.plan(world.src)
    skipped = {item["rel"]: item["why"] for item in found.skipped}
    assert {"alpha/x.tmp", "alpha/.tmp", "alpha/.restore-1", ".askdb.lock", ".askdb-probe-ab", ".DS_Store",
            "alpha/warehouse.duckdb.building", "alpha/warehouse.duckdb.building.wal",
            "alpha/warehouse.duckdb.lock", "alpha/warehouse.duckdb.wal", "alpha/f.askdb-part"} <= set(skipped)
    assert set(skipped.values()) == {"leftover"}
    rels = {e.rel for e in found.files}
    assert not any(part in rel for rel in rels for part in (".tmp", ".restore-", "building", ".lock", ".askdb-probe"))


def test_plan_refuses_case_collisions_on_insensitive_target(world, monkeypatch):
    nfc, nfd = "한글", unicodedata.normalize("NFD", "한글")
    assert move._collisions(["Report.txt", "report.txt", "other", nfc, nfd]) == ["Report.txt", "report.txt", nfc, nfd]
    assert move._collisions(["a", "b"]) == []
    found = dataclasses.replace(move.plan(world.src), collisions=["alpha/Report.txt", "alpha/report.txt"])
    monkeypatch.setattr(location, "probe", lambda folder, purpose, big=False: {"case_insensitive": True})
    with pytest.raises(move.MoveError) as caught:
        move.begin(world.src, world.dst, found)
    assert caught.value.code == "collision" and "Report" in caught.value.message
    assert not world.dst.exists() and location.read()[0]["move"] is None
    monkeypatch.setattr(location, "probe", lambda folder, purpose, big=False: {"case_insensitive": False})
    move.rollback(world.dst, move.begin(world.src, world.dst, found))  # a case-sensitive target is fine
    assert not world.dst.exists()


def test_plan_reports_links_and_does_not_follow_them(world, tmp_path):
    outside = tmp_path / "outside"
    file(outside / "secret.txt", b"secret")
    alpha = world.src / "alpha"
    os.symlink(outside, alpha / "uploads" / "dirlink")
    os.symlink(outside / "secret.txt", alpha / "uploads" / "filelink")
    found = move.plan(world.src)
    assert {"alpha/uploads/dirlink", "alpha/uploads/filelink"} <= {i["rel"] for i in found.skipped if i["why"] == "link"}
    assert found.summary()["links"] == 2
    assert not any("secret" in e.rel or "dirlink" in e.rel for e in found.files) and not any("dirlink" in d for d in found.dirs)
    assert world.run()["phase"] == "done"
    assert not os.path.lexists(world.dst / "alpha" / "uploads" / "dirlink") and not list(world.dst.rglob("secret*"))
    assert (outside / "secret.txt").read_bytes() == b"secret"


# --- copy ---------------------------------------------------------------------------------------

def test_copy_preserves_bytes_mode_and_mtime(world, tmp_path):
    cfg = backends.settings_path().parent
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "vault.json").write_text('{"key": "sk-planted-secret-123"}', encoding="utf-8")
    found, _ = world.prepare()
    assert not osdep.has_modes() or (world.dst.stat().st_mode & 0o777) == 0o700
    for entry in found.files:
        s, d = world.src / entry.rel, world.dst / entry.rel
        assert d.read_bytes() == s.read_bytes()
        assert stat.S_IMODE(d.stat().st_mode) == stat.S_IMODE(s.stat().st_mode)
        assert d.stat().st_mtime_ns == s.stat().st_mtime_ns == entry.mtime_ns
    assert not osdep.has_modes() or (world.dst / "alpha" / "chats" / "a.json").stat().st_mode & 0o777 == 0o600
    assert (world.dst / "alpha" / "local").is_dir()
    # T10: the config folder is outside the workspace, so keys and location.json never arrive.
    assert not any(p.name in ("location.json", "vault.json") for p in world.dst.rglob("*"))
    assert all(b"sk-planted-secret-123" not in data for data in tree(world.dst).values())
    assert world.state["files_done"] == len(found.files) and world.state["bytes_done"] == found.bytes
    assert world.state["current"] in ("alpha", "베타", None)


def test_copy_writes_part_files_then_renames(world, monkeypatch):
    seen = []
    real = os.rename

    def spy(src, dst, *args, **kwargs):
        seen.append((str(src), str(dst), os.path.exists(src), os.path.lexists(dst)))
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(move.os, "rename", spy)
    found, _ = world.prepare()
    assert len(seen) == len(found.files)
    assert all(src == dst + move.PART and existed and not clash for src, dst, existed, clash in seen)
    assert not list(world.dst.rglob("*" + move.PART))


def test_copy_never_overwrites_existing_target_file(world, monkeypatch):
    real = osdep.create_exclusive

    def plant(path, mode):
        fd = real(path, mode)
        if Path(path).as_posix().endswith("alpha/project.yaml" + move.PART):
            Path(str(path)[:-len(move.PART)]).write_bytes(b"mine")  # someone else was faster
        return fd

    monkeypatch.setattr(osdep, "create_exclusive", plant)
    found = move.plan(world.src)
    move_id = move.begin(world.src, world.dst, found)
    with pytest.raises(move.MoveError) as caught:
        move.copy(found, world.dst, move_id, world.state, world.cancel)
    assert caught.value.code == "exists"
    assert (world.dst / "alpha" / "project.yaml").read_bytes() == b"mine"


def test_copy_never_leaves_target(world, tmp_path):
    if os.name != "nt":  # there a backslash cannot be part of a name
        file(world.src / "alpha" / "uploads" / "a\\b.txt")
        with pytest.raises(move.MoveError) as caught:
            move.plan(world.src)
        assert caught.value.code == "bad_name"
        os.unlink(world.src / "alpha" / "uploads" / "a\\b.txt")
    found = move.plan(world.src)
    evil = dataclasses.replace(found, files=[move.Entry("../evil.txt", 1, 1, 0o644)], dirs=["../x"])
    move_id = move.begin(world.src, world.dst, evil)
    with pytest.raises(move.MoveError):
        move.copy(evil, world.dst, move_id, world.state, world.cancel)
    evil = dataclasses.replace(found, dirs=[], files=[move.Entry("../evil.txt", 1, 1, 0o644)])
    with pytest.raises(move.MoveError):
        move.copy(evil, world.dst, move_id, world.state, world.cancel)
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "x").exists()


def test_copy_into_folder_swapped_for_link_is_refused(world, tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    real = osdep.open_nofollow

    def swap(path):
        if Path(path).as_posix().endswith("alpha/chats/a.json"):
            folder = world.dst / "alpha" / "chats"
            os.rmdir(folder)
            os.symlink(outside, folder)
        return real(path)

    monkeypatch.setattr(osdep, "open_nofollow", swap)
    found = move.plan(world.src)
    move_id = move.begin(world.src, world.dst, found)
    with pytest.raises(move.MoveError) as caught:
        move.copy(found, world.dst, move_id, world.state, world.cancel)
    assert caught.value.code == "outside"
    assert list(outside.iterdir()) == []


def test_source_changed_during_copy_fails_the_move(world, monkeypatch):
    stale = move.plan(world.src)
    victim = world.src / "alpha" / "uploads" / "data.csv"
    os.utime(victim, ns=(OLD + 10**9, OLD + 10**9))  # NTFS keeps 100 ns steps  # someone outside askdb touched it after the survey
    move_id = move.begin(world.src, world.dst, stale)
    with pytest.raises(move.MoveError) as caught:
        move.copy(stale, world.dst, move_id, world.state, world.cancel)
    assert caught.value.message == "옮기는 동안 바뀐 파일이 있습니다: alpha/uploads/data.csv"
    move.rollback(world.dst, move_id)
    monkeypatch.setattr(move, "plan", lambda *args, **kwargs: stale)  # `run` too: failed, rolled back
    before = tree(world.src)
    state = world.run()
    assert state["phase"] == "failed" and "옮기는 동안 바뀐 파일이 있습니다" in state["error"]
    assert state["cleanup"] == {"ok": True, "left": []} and not world.dst.exists()
    assert tree(world.src) == before and location.tombstone(world.src) is None


# --- verify -------------------------------------------------------------------------------------

def test_verify_catches_flipped_byte(world):
    found, move_id = world.prepare()
    victim = world.dst / "alpha" / "uploads" / "data.csv"
    data = bytearray(victim.read_bytes())
    data[0] ^= 1
    victim.write_bytes(bytes(data))
    with pytest.raises(move.MoveError) as caught:
        move.verify(found, world.dst, move_id, world.state, world.cancel)
    assert caught.value.message == "대조하지 못했습니다: alpha/uploads/data.csv"
    assert location.incoming(world.dst)["state"] == "copying"


def test_verify_catches_missing_and_extra_file(world):
    found, move_id = world.prepare()
    extra = file(world.dst / "alpha" / "extra.txt")
    with pytest.raises(move.MoveError) as caught:
        move.verify(found, world.dst, move_id, world.state, world.cancel)
    assert "alpha/extra.txt" in caught.value.message
    extra.unlink()
    (world.dst / "베타" / "uploads" / "n.txt").unlink()
    with pytest.raises(move.MoveError) as caught:
        move.verify(found, world.dst, move_id, world.state, world.cancel)
    assert caught.value.message == "대조하지 못했습니다: 베타/uploads/n.txt"
    file(world.dst / "베타" / "uploads" / "n.txt", b"n", 0o600)
    assert move.verify(found, world.dst, move_id, world.state, world.cancel) == []
    assert location.incoming(world.dst)["state"] == "verified"


# --- switch and recovery ------------------------------------------------------------------------

def test_switch_order_tombstone_then_setting_then_marker(world, monkeypatch):
    seen = []

    def watch(name):
        data = location.read()[0]
        seen.append((name, location.tombstone(world.src) is not None,
                     bool(data["workspace"]) and Path(data["workspace"]) == world.dst,
                     location.incoming(world.dst) is not None))

    monkeypatch.setattr(move, "_step", watch)
    assert world.run()["phase"] == "done"
    switching = [item for item in seen if item[0] not in ("copying", "verifying")]
    assert switching == [("before_tombstone", False, False, True), ("after_tombstone", True, False, True),
                         ("after_setting", True, True, True), ("after_marker", True, True, False)]
    data = location.read()[0]
    assert data["previous"]["path"] == str(world.src) and data["previous"]["move"] == world.state["id"]
    assert data["previous"]["files"] == world.state["files"] and data["move"] is None
    assert data["recent"][:2] == [str(world.dst), str(world.src)]
    assert (location.path().parent / "moves" / f"{world.state['id']}.jsonl").is_file()
    assert not (world.dst / move.MANIFEST).exists()
    assert (world.src / move.TOMBSTONE_NOTE).read_text(encoding="utf-8").count(str(world.dst)) == 1
    assert location.tombstone(world.src)["to"] == str(world.dst)


def test_crash_before_verified_asks_and_keeps_source(world, monkeypatch):
    def crash(name):
        if name == "verifying":
            raise Crash

    monkeypatch.setattr(move, "_step", crash)
    with pytest.raises(Crash):
        world.run()
    monkeypatch.setattr(move, "_step", lambda name: None)
    found = move.recover()
    assert found["state"] == "incoming" and found["path"] == str(world.src) and found["move"]["to"] == str(world.dst)
    assert servable(world.src) and not servable(world.dst)
    assert location.resolve(None, False).state == "ok"
    before = tree(world.src)
    assert move.rollback(world.dst, found["move"]["id"]) == {"ok": True, "left": []}
    assert not world.dst.exists() and tree(world.src) == before and location.read()[0]["move"] is None
    assert move.recover() is None


def test_crash_after_tombstone_rolls_forward(world, monkeypatch):
    def crash(name):
        if name == "after_tombstone":
            raise Crash

    monkeypatch.setattr(move, "_step", crash)
    with pytest.raises(Crash):
        world.run()
    monkeypatch.setattr(move, "_step", lambda name: None)
    assert location.tombstone(world.src) is not None and location.read()[0]["workspace"] == str(world.src)
    assert move.recover() is None
    data = location.read()[0]
    assert data["workspace"] == str(world.dst) and data["previous"]["path"] == str(world.src) and data["move"] is None
    place = location.resolve(None, False)
    assert place.state == "ok" and place.path == world.dst.resolve()
    assert (location.path().parent / "moves" / f"{data['previous']['move']}.jsonl").is_file()
    assert data["previous"]["files"] > 0


@pytest.mark.parametrize("step,lost", [("copying", False), ("verifying", False), ("before_tombstone", False),
                                       ("after_tombstone", False), ("after_setting", False),
                                       ("after_marker", False), ("after_tombstone", True)])
def test_crash_between_every_step_never_leaves_two_live(world, monkeypatch, step, lost):
    def crash(name):
        if name == step:
            raise Crash

    monkeypatch.setattr(move, "_step", crash)
    with pytest.raises(Crash):
        world.run()
    monkeypatch.setattr(move, "_step", lambda name: None)  # a new process
    if lost:
        osdep.rmtree(world.dst)  # the disk is gone
    found = move.recover()
    live = [servable(world.src), servable(world.dst)]
    assert live.count(True) <= 1
    if found is None:
        assert live.count(True) == 1
        place = location.resolve(None, False)
        assert place.state == "ok" and place.path == (world.src if live[0] else world.dst).resolve()
    elif found["state"] == "incoming":
        assert live == [True, False]
        assert move.rollback(world.dst, found["move"]["id"])["ok"]
    else:
        assert found["state"] == "lost" and live == [False, False]
        move.revive(world.src)
    if found is not None:
        assert [servable(world.src), servable(world.dst)] == [True, False]
        place = location.resolve(None, False)
        assert place.state == "ok" and place.path == world.src.resolve()
        assert location.read()[0]["move"] is None and not location.tombstone(world.src)
    assert move.recover() is None


def test_rollback_deletes_only_marked_incoming_folder(world, tmp_path):
    world.dst.mkdir()
    found, move_id = world.prepare()  # a folder that was there already (empty): it stays
    mine = file(world.dst / "alpha" / "mine.txt", b"user's own")
    foreign = tmp_path / "foreign"
    file(foreign / "keep.txt", b"keep")
    assert move.rollback(foreign, "0" * 32)["ok"] is False and (foreign / "keep.txt").read_bytes() == b"keep"
    other = move.rollback(world.dst, "f" * 32)  # wrong move id: nothing is touched
    assert other["ok"] is False and (world.dst / "alpha" / "project.yaml").exists()
    result = move.rollback(world.dst, move_id)
    assert result == {"ok": False, "left": ["alpha", "alpha/mine.txt"]} and mine.read_bytes() == b"user's own"
    assert not (world.dst / "alpha" / "project.yaml").exists() and not (world.dst / "베타").exists()
    assert (world.dst / location.INCOMING).exists()  # kept: something is left
    mine.unlink()
    assert move.rollback(world.dst, move_id)["ok"]
    assert world.dst.is_dir() and os.listdir(world.dst) == []  # not created by the move: kept
    assert tree(world.src)["alpha/project.yaml"]  # the source never changed


def test_cancel_before_switch_restores_everything(world, monkeypatch):
    before = tree(world.src)
    real = move._step

    def trigger(name):
        if name == "verifying":
            world.cancel.set()

    monkeypatch.setattr(move, "_step", trigger)
    state = world.run()
    assert state["phase"] == "cancelled" and state["error"] == "옮기기를 취소했습니다."
    assert state["cleanup"] == {"ok": True, "left": []}
    assert not world.dst.exists() and tree(world.src) == before
    assert location.tombstone(world.src) is None and location.read()[0]["move"] is None
    assert location.read()[0]["workspace"] == str(world.src)
    world.cancel.clear()
    monkeypatch.setattr(move, "_step", lambda name: world.cancel.set() if name == "copying" else None)
    assert world.run()["phase"] == "cancelled" and not world.dst.exists()
    monkeypatch.setattr(move, "_step", real)


def test_cancel_refused_after_switch(world, monkeypatch):
    monkeypatch.setattr(move, "_step", lambda name: world.cancel.set() if name == "after_tombstone" else None)
    state = world.run()
    assert state["phase"] == "done" and state["error"] is None
    assert location.read()[0]["workspace"] == str(world.dst) and servable(world.dst) and not servable(world.src)


# --- locks --------------------------------------------------------------------------------------

def test_locks_of_every_project_are_held(world):
    with move.hold_projects(world.src):
        for name in ("alpha", "베타"):
            with pytest.raises(model.Busy):
                with model.locked(Project(world.src / name)):
                    pass
    for name in ("alpha", "베타"):  # released with the stack
        with model.locked(Project(world.src / name)):
            pass


def test_project_locked_by_another_process_refuses(world):
    code = ("import sys\nfrom pathlib import Path\nfrom askdb import model\nfrom askdb.config import Project\n"
            "with model.locked(Project(Path(sys.argv[1]))):\n    print('ready', flush=True)\n    sys.stdin.readline()\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(world.src / "베타")], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, encoding="utf-8", cwd=ROOT)
    try:
        assert proc.stdout.readline().strip() == "ready"
        with pytest.raises(move.MoveError) as caught:
            move.hold_projects(world.src)
        assert caught.value.code == "busy" and caught.value.message == "다른 창에서 동기화 중: 베타"
        with model.locked(Project(world.src / "alpha")):  # the lock taken first was given back
            pass
    finally:
        proc.stdin.close()
        proc.wait(10)


# --- warehouses ---------------------------------------------------------------------------------

def test_wal_file_travels_with_warehouse(world):
    alpha = world.src / "alpha"
    file(alpha / "warehouse.duckdb.wal", b"W" * 10)
    file(world.src / "베타" / "warehouse.duckdb.wal", b"")  # empty: left behind
    found, _ = world.prepare()
    rels = [e.rel for e in found.files]
    assert rels.index("alpha/warehouse.duckdb.wal") == rels.index("alpha/warehouse.duckdb") + 1
    assert (world.dst / "alpha" / "warehouse.duckdb.wal").read_bytes() == b"W" * 10
    assert not (world.dst / "베타" / "warehouse.duckdb.wal").exists()
    assert {"rel": "베타/warehouse.duckdb.wal", "why": "leftover"} in found.skipped


def test_warehouse_opens_read_only_after_move(world):
    state = world.run()
    assert state["phase"] == "done" and state["report"]["warehouses"] == ["alpha/warehouse.duckdb"]
    con = duckdb.connect(str(world.dst / "alpha" / "warehouse.duckdb"), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM t").fetchone() == (3,)
    finally:
        con.close()
    assert state["report"]["warnings"] == [] and state["report"]["copied"] == state["files"]


def test_broken_warehouse_is_dropped_not_fatal(world):
    (world.src / "alpha" / "warehouse.duckdb").write_bytes(b"this is not a database" * 10)
    state = world.run()
    assert state["phase"] == "done" and state["error"] is None
    assert state["report"]["warnings"] == ["alpha: 분석 DB를 옮기지 못했습니다. 동기화하면 다시 만듭니다."]
    assert not (world.dst / "alpha" / "warehouse.duckdb").exists()
    assert state["report"]["warehouses"] == []
    lines = (location.path().parent / "moves" / f"{state['id']}.jsonl").read_text(encoding="utf-8").splitlines()
    assert not any("warehouse.duckdb" in json.loads(line)["rel"] for line in lines)
    assert (world.dst / "alpha" / "project.yaml").exists()


def test_skip_derived_leaves_repos_sites_warehouse(world):
    file(world.src / "alpha" / "warehouse.duckdb.wal", b"W")
    state = world.run(skip_derived=True)
    assert state["phase"] == "done"
    alpha = world.dst / "alpha"
    assert not (alpha / "repos").exists() and not (alpha / "sites").exists()
    assert not (alpha / "warehouse.duckdb").exists() and not (alpha / "warehouse.duckdb.wal").exists()
    assert (alpha / "project.yaml").exists() and (alpha / "chats" / "a.json").exists()
    why = {item["rel"]: item["why"] for item in state["report"]["skipped"]}
    assert why["alpha/repos"] == why["alpha/sites"] == why["alpha/warehouse.duckdb"] == "derived"
    assert state["report"]["warehouses"] == []
    assert (world.src / "alpha" / "repos" / "r" / ".git" / "objects" / "pack" / "p.pack").exists()


def test_free_space_checked_before_first_byte(world, monkeypatch):
    found = move.plan(world.src)
    monkeypatch.setattr(move.shutil, "disk_usage", lambda path: Usage(100, 100, 10))
    with pytest.raises(move.MoveError) as caught:
        move.begin(world.src, world.dst, found)
    assert caught.value.code == "no_space" and "여유 공간이 부족합니다" in caught.value.message
    assert not world.dst.exists() and location.read()[0]["move"] is None
    state = world.run()
    assert state["phase"] == "failed" and "여유 공간" in state["error"] and not world.dst.exists()
    assert state["files_done"] == 0


# --- deleting the old copy ----------------------------------------------------------------------

def test_delete_previous_removes_only_manifest_files(world):
    original = tree(world.src)
    state = world.run()
    moved = tree(world.dst)
    assert state["phase"] == "done"
    result = move.delete_previous(False)
    assert result == {"deleted": state["files"], "left": 0}
    assert not world.src.exists() and location.read()[0]["previous"] is None
    assert tree(world.dst) == moved and set(moved) == set(original)
    # The derived copies skipped at move time stay unless asked for.
    other = world.base / "second"
    shutil.copytree(world.dst, world.src)  # a new "old" folder to move again, from dst to second
    location.remember(world.dst, location.marker(world.dst)["id"])
    w2 = World(world.base)
    w2.src, w2.dst = world.dst, other
    w2.run(skip_derived=True)
    assert not (other / "alpha" / "repos").exists()
    first = move.delete_previous(False)
    assert first["left"] > 0 and (world.dst / "alpha" / "repos").exists()
    assert location.tombstone(world.dst) is not None and location.read()[0]["previous"]["left"] == first["left"]
    assert (world.dst / "alpha" / "repos" / "r" / ".git" / "objects" / "pack" / "p.pack").exists()
    second = move.delete_previous(True)
    assert second["left"] == 0 and not world.dst.exists() and location.read()[0]["previous"] is None
    assert tree(other)["alpha/project.yaml"]


def test_delete_previous_needs_tombstone_with_same_id(world):
    with pytest.raises(move.MoveError) as caught:
        move.delete_previous(False)
    assert caught.value.code == "no_previous"
    state = world.run()
    tomb = world.src / location.TOMBSTONE
    good = tomb.read_text(encoding="utf-8")
    tomb.write_text(json.dumps({"format": 1, "to": str(world.dst), "move": "e" * 32, "at": "x"}), encoding="utf-8")
    before = tree(world.src)
    with pytest.raises(move.MoveError) as caught:
        move.delete_previous(True)
    assert caught.value.code == "not_previous" and tree(world.src) == before
    tomb.write_text(good, encoding="utf-8")
    before = tree(world.src)
    saved = location.read()[0]
    location.update(workspace=str(world.src))  # the folder is the current workspace: refused
    with pytest.raises(move.MoveError) as caught:
        move.delete_previous(False)
    assert caught.value.code == "current" and tree(world.src) == before
    location.update(workspace=saved["workspace"])
    (location.path().parent / "moves" / f"{state['id']}.jsonl").unlink()  # no list: nothing to go by
    with pytest.raises(move.MoveError) as caught:
        move.delete_previous(False)
    assert caught.value.code == "no_manifest" and tree(world.src) == before


def test_delete_previous_keeps_files_added_later(world, tmp_path):
    state = world.run()
    added = file(world.src / "alpha" / "added-later.txt", b"new")
    changed = world.src / "alpha" / "uploads" / "data.csv"
    changed.write_bytes(changed.read_bytes() + b"more")  # size no longer matches the list
    outside = tmp_path / "outside"
    file(outside / "x.txt")
    os.symlink(outside, world.src / "alpha" / "wiki" / "sneaky")
    result = move.delete_previous(False)
    assert result["left"] == 3
    assert added.read_bytes() == b"new" and changed.exists() and (outside / "x.txt").exists()
    assert os.path.islink(world.src / "alpha" / "wiki" / "sneaky")
    assert not (world.src / "alpha" / "project.yaml").exists() and not (world.src / "베타").exists()
    assert location.tombstone(world.src) is not None
    assert location.read()[0]["previous"]["left"] == 3 and state["phase"] == "done"
    info = move.new_state()
    move.delete_previous(False, info)
    assert info["cleanup"]["ok"] is False and len(info["cleanup"]["left"]) == 3


def test_tombstoned_workspace_is_not_served(world):
    world.run()
    old = location.resolve(world.src, False)
    assert old.state == "moved" and old.detail["to"] == str(world.dst)
    assert location.resolve(None, False).state == "ok" and location.resolve(None, False).path == world.dst.resolve()
    assert location.check(str(world.src), "use", None)["problems"][0]["code"] == "moved"


def test_korean_nfd_names_arrive_equal_after_nfc(world):
    nfd = unicodedata.normalize("NFD", "한글 파일.csv")
    file(world.src / "alpha" / "uploads" / nfd, "가,나\n".encode(), 0o600)
    names = [n for n in os.listdir(world.src / "alpha" / "uploads") if unicodedata.normalize("NFC", n) == "한글 파일.csv"]
    assert len(names) == 1
    found = move.plan(world.src)
    entry = next(e for e in found.files if unicodedata.normalize("NFC", e.rel).endswith("한글 파일.csv"))
    assert entry.rel.split("/")[-1] == names[0]  # the on-disk spelling is kept, not normalised
    state = world.run()
    assert state["phase"] == "done", state["error"]
    arrived = [n for n in os.listdir(world.dst / "alpha" / "uploads")]
    assert any(unicodedata.normalize("NFC", n) == "한글 파일.csv" for n in arrived)
    lines = (location.path().parent / "moves" / f"{state['id']}.jsonl").read_text(encoding="utf-8").splitlines()
    assert any(unicodedata.normalize("NFC", json.loads(line)["rel"]).endswith("한글 파일.csv") for line in lines)


def test_readonly_pack_files_are_copied_and_deletable(world):
    pack = "alpha/repos/r/.git/objects/pack/p.pack"
    found, move_id = world.prepare()  # a half-done move is rolled back: read-only files go too
    assert stat.S_IMODE((world.dst / pack).stat().st_mode) == 0o444  # Windows too: its read-only flag
    assert (world.dst / pack).read_bytes() == b"PACK" * 100
    assert move.rollback(world.dst, move_id) == {"ok": True, "left": []} and not world.dst.exists()
    assert (world.src / pack).exists() and location.read()[0]["move"] is None
    state = world.run()  # the old copy of a finished move is deleted, the pack file included
    assert state["phase"] == "done" and stat.S_IMODE((world.dst / pack).stat().st_mode) == 0o444
    assert stat.S_IMODE(os.lstat(world.src / pack).st_mode) == 0o444
    assert move.delete_previous(False)["left"] == 0 and not world.src.exists()
    assert (world.dst / pack).read_bytes() == b"PACK" * 100


# --- critique round 1: the new copy must exist before the old one goes; no second live copy -------

def test_delete_previous_refused_while_the_new_copy_is_missing(world):
    assert world.run()["phase"] == "done"
    world.dst.rename(world.base / "unplugged")  # the disk of the new place is gone
    with pytest.raises(move.MoveError) as caught:
        move.delete_previous(False)
    assert caught.value.code == "no_target" and (world.src / "alpha" / "project.yaml").is_file()


def test_revive_refused_while_the_moved_to_folder_is_live(world):
    assert world.run()["phase"] == "done"
    location.update(workspace=str(world.src))  # as if the setting had gone back to the old folder
    with pytest.raises(move.MoveError) as caught:
        move.revive(world.src)
    assert caught.value.code == "in_use" and location.tombstone(world.src) is not None


def test_recover_rolls_the_setting_forward_when_it_was_lost_after_the_marker(world):
    before = location.read()[0]
    assert world.run()["phase"] == "done"
    # A power cut took the setting back to before step 2, after step 3 had removed the marker.
    location.update(workspace=before["workspace"], previous=None,
                    move={"id": world.state["id"], "from": str(world.src), "to": str(world.dst), "started_at": "x"})
    assert move.recover() is None
    saved = location.read()[0]
    assert osdep.same(saved["workspace"], world.dst) and saved["move"] is None
    assert saved["previous"]["move"] == world.state["id"]


def test_switch_failing_before_the_tombstone_rolls_back(world, monkeypatch):
    def refuse(*args):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(move, "_tombstone", refuse)
    state = world.run()
    assert state["phase"] == "failed" and "옮기지 못했습니다" in state["error"]
    assert not world.dst.exists() and location.read()[0]["move"] is None
    assert location.tombstone(world.src) is None


def test_file_added_to_the_source_after_the_plan_fails_the_move(world, monkeypatch):
    real = move.copy

    def copy_then_write(*args):
        real(*args)
        file(world.src / "alpha" / "chats" / "late.json", b"{}")
    monkeypatch.setattr(move, "copy", copy_then_write)
    state = world.run()
    assert state["phase"] == "failed" and "late.json" in state["error"]
    assert location.tombstone(world.src) is None and not world.dst.exists()


# --- critique round 2 ---------------------------------------------------------------------------

def test_a_move_running_in_another_askdb_is_not_offered_a_rollback(world, monkeypatch):
    def crash(name):
        if name == "verifying":
            raise Crash
    monkeypatch.setattr(move, "_step", crash)
    with pytest.raises(Crash):
        world.run()
    monkeypatch.setattr(move, "_step", lambda name: None)
    running = location.hold(world.src)  # the askdb doing the move holds the source's lock
    try:
        with pytest.raises(location.Held):
            move.recover()
        assert location.incoming(world.dst) is not None  # nothing was touched
    finally:
        location.release(running)
    assert move.recover()["state"] == "incoming"


def test_switch_refuses_a_target_whose_marker_is_not_verified(world):
    found, move_id = world.prepare()  # copied, not verified
    with pytest.raises(move.MoveError) as caught:
        move.switch(world.src, world.dst, move_id, {"files": 1, "bytes": 1})
    assert caught.value.code == "marker" and location.tombstone(world.src) is None


def test_delete_previous_also_removes_askdbs_own_lock_files(world):
    assert world.run()["phase"] == "done"
    file(world.src / ".askdb.lock", b"\n{}")  # what the server and the project locks leave behind
    file(world.src / "alpha" / "warehouse.duckdb.lock", b"")
    assert move.delete_previous(False)["left"] == 0
    assert not world.src.exists() and location.read()[0]["previous"] is None
