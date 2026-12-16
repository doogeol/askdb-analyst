"""The 작업 panel: what runs in the server, its heartbeat, and how the last jobs ended (web_jobs)."""

import datetime as dt
import json
import shutil
import sys
import time

from askdb import web, web_jobs

from test_web import SHOP, client, new_project, post, wait_idle


def at(seconds):
    return dt.datetime(2026, 12, 15, 9, 0, 0, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=seconds)


def test_heartbeat_moves_only_with_progress_and_the_end_is_kept():
    registry = web_jobs.Registry()
    state = {"done": 1}
    job = lambda fp: {"key": "sync:shop:1", "kind": "sync", "word": "동기화", "fp": fp,
                      "end": lambda: {"result": "done", "text": "", "stats": {"docs": state["done"]}}}
    first = registry.observe([job(1)], at(0))[0]
    assert first["beat_at"] == web_jobs.iso(at(0)) and "fp" not in first and "end" not in first
    assert registry.observe([job(1)], at(50))[0]["beat_at"] == web_jobs.iso(at(0))  # no progress: the beat stays
    assert registry.observe([job(2)], at(60))[0]["beat_at"] == web_jobs.iso(at(60))
    state["done"] = 7
    assert registry.observe([], at(61)) == []
    [ended] = registry.history()
    assert ended["result"] == "done" and ended["stats"] == {"docs": 7} and ended["ended_at"] == web_jobs.iso(at(61))
    assert ended["cancel"] is None


def test_a_beat_the_job_writes_itself_wins_and_ten_are_kept():
    registry = web_jobs.Registry()
    [shown] = registry.observe([{"key": "a", "fp": 1, "beat_at": "2026-12-15T08:00:00+00:00"}], at(0))
    assert shown["beat_at"] == "2026-12-15T08:00:00+00:00"
    for n in range(15):
        registry.observe([{"key": f"k{n}", "fp": 0, "end": None}], at(n))
        registry.observe([], at(n))
    keys = [job["key"] for job in registry.history()]
    assert len(keys) == web_jobs.KEEP and keys[0] == "k14"


def test_an_end_that_breaks_is_still_listed():
    registry = web_jobs.Registry()
    registry.observe([{"key": "x", "fp": 0, "end": lambda: 1 / 0}], at(0))
    registry.observe([], at(1))
    assert registry.history()[0]["result"] == "done"


def test_outcomes_say_what_happened():
    assert web_jobs.sync_outcome({"cancelled": True})["result"] == "cancelled"
    failed = web_jobs.sync_outcome({"error": "first\n\nlast line"})
    assert failed == {"result": "failed", "text": "last line"}
    done = web_jobs.sync_outcome({"result": {"tables": 3, "docs": 9, "skipped": 2, "reused_files": 40, "problems": []}})
    assert done["stats"] == {"tables": 3, "docs": 9, "skipped": 2, "reused_files": 40}
    same = web_jobs.sync_outcome({"result": {"tables": 3, "unchanged": True, "note": "바뀐 것이 없어"}})
    assert same["text"] == "바뀐 것이 없어" and same["stats"]["unchanged"]
    job = web_jobs.sync_job("한글 프로젝트", {"started_at": "2026-12-15T09:00:00", "item": "a.pdf",
                                          "events": [{"stage": "load", "source": "s", "done": 3, "total": 4000}]}, True)
    assert (job["done"], job["total"], job["item"], job["alive"]) == (3, 4000, "a.pdf", True)
    assert job["cancel"] == "/api/projects/%ED%95%9C%EA%B8%80%20%ED%94%84%EB%A1%9C%EC%A0%9D%ED%8A%B8/sync/cancel"
    assert job["started_at"].startswith("2026-12-15T09:00:00") and job["started_at"] != "2026-12-15T09:00:00"
    assert web_jobs.test_outcome({"all": [{"state": "ok"}, {"state": "fail"}]})["text"] == "통과 1 · 실패 1"



def test_counts_keep_the_reading_ints_and_drop_the_rest():
    reading = {"listed": 10, "unchanged": 6, "same_content": 1, "read": 2, "unreadable": 1, "bytes_read": 1234,
               "flag": True, "note": "x", "ratio": 0.5, "nested": {"a": 1}, 3: 4}
    out = web_jobs.counts({"tables": 1, "reading": reading})
    assert out["reading"] == {"listed": 10, "unchanged": 6, "same_content": 1, "read": 2, "unreadable": 1,
                              "bytes_read": 1234}
    same = web_jobs.sync_outcome({"result": {"unchanged": True, "note": "n", "reading": {"listed": 3, "unchanged": 3}}})
    assert same["stats"]["reading"] == {"listed": 3, "unchanged": 3} and same["stats"]["unchanged"]
    assert "reading" not in web_jobs.counts({"tables": 1}) and "reading" not in web_jobs.counts({"reading": "junk"})


SLOW = """
import json, sys, time
def say(event):
    print(json.dumps(event), flush=True)
say({"stage": "load", "source": "shop", "done": 0, "total": 3})
for n in range(3):
    say({"stage": "item", "name": f"file{n}.csv"})
    time.sleep(0.4)
    say({"stage": "load", "source": "shop", "done": n + 1, "total": 3})
time.sleep(float(sys.argv[1]))
say({"stage": "done", "stats": {"tables": 2, "docs": 5, "skipped": 1, "problems": []}})
"""


def test_a_sync_is_listed_while_it_runs_and_its_end_is_kept(tmp_path, monkeypatch):
    shutil.copytree(SHOP / "data", tmp_path / "data")
    script = tmp_path / "slow.py"
    script.write_text(SLOW, encoding="utf-8")
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: [sys.executable, str(script), "0.2"])
    with client(tmp_path / "ws") as c:
        assert c.get("/api/jobs").json()["running"] == []
        new_project(c, tmp_path / "data")
        assert post(c, "/api/projects/shop/sync").status_code == 202
        seen = None
        for _ in range(100):
            data = c.get("/api/jobs").json()
            if data["running"] and data["running"][0].get("done"):
                seen = data
                break
            time.sleep(0.05)
        assert seen is not None and seen["stall"] == web_jobs.STALL and seen["boot"]
        job = seen["running"][0]
        assert (job["kind"], job["project"], job["word"], job["total"]) == ("sync", "shop", "동기화", 3)
        assert job["cancel"] == "/api/projects/shop/sync/cancel" and job["beat_at"] and job["alive"] is True
        assert job["stage"] == "파일 읽는 중"
        wait_idle(c)
        for _ in range(50):
            recent = c.get("/api/jobs").json()["recent"]
            if recent:
                break
            time.sleep(0.1)
        assert recent[0]["result"] == "done" and recent[0]["stats"] == {"tables": 2, "docs": 5, "skipped": 1}
        assert recent[0]["ended_at"] and c.get("/api/jobs").json()["running"] == []


def test_a_job_ends_in_the_history_with_no_page_open(tmp_path, monkeypatch):
    """The watcher of the server keeps the end of a job nobody looked at, a cancel included."""
    shutil.copytree(SHOP / "data", tmp_path / "data")
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: sleeper)
    monkeypatch.setattr(web_jobs, "EVERY", 0.05)
    with client(tmp_path / "ws") as c:
        new_project(c, tmp_path / "data")
        assert post(c, "/api/projects/shop/sync").status_code == 202
        time.sleep(0.3)
        assert post(c, "/api/projects/shop/sync/cancel").json() == {"cancelled": True}
        wait_idle(c)
        time.sleep(0.3)
        app_ctx = c.app.state.ctx
        assert app_ctx.jobs.history()[0]["result"] == "cancelled"
        assert json.dumps(c.get("/api/jobs").json())  # the reply is plain JSON


def test_autosync_line_is_listed(tmp_path):
    shutil.copytree(SHOP / "data", tmp_path / "data")
    with client(tmp_path / "ws") as c:
        new_project(c, tmp_path / "data")
        assert c.get("/api/jobs").json()["auto"] == []
        assert post(c, "/api/projects/shop/autosync", {"every": "1h", "at": None, "paused": False}, "PUT").status_code == 200
        [line] = c.get("/api/jobs").json()["auto"]
        assert line["project"] == "shop" and line["every"] == "1h" and line["next"] and line["last"] is None


def test_the_cli_waits_at_the_swap_gate_and_goes_on_when_told(tmp_path):
    """`askdb sync --swap-gate`: swap_wait, then nothing is replaced until a line (or the end of input) comes."""
    import subprocess
    from askdb import osdep, sources
    from askdb.config import Project
    project = Project(tmp_path / "p")
    project.init()
    sources.add(project, str(SHOP / "data"), "shop")
    command = [*osdep.self_command(), "sync", str(project.root), "--progress", "--no-pull", "--swap-gate"]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    stages = []
    for line in proc.stdout:
        stage = json.loads(line).get("stage") if line.startswith("{") else None
        stages.append(stage)
        if stage == "swap_wait":
            time.sleep(0.3)
            assert not project.warehouse.exists()  # held at the gate
            proc.stdin.write("go\n")
            proc.stdin.flush()
    assert proc.wait(timeout=120) == 0 and project.warehouse.is_file()
    assert stages.index("swap") < stages.index("swap_wait") < stages.index("swapped") < stages.index("done")


def test_an_error_is_shown_masked():
    from askdb import vault
    vault.remember("S3cretValue!")
    assert web_jobs.short("Traceback\nfailed: password=hunter22 and S3cretValue!") == "failed: password=[REDACTED] and <redacted>"
