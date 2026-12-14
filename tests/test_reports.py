"""예약 보고서 (design-ask-dashboard §B7): the schedule, the files, the notice."""
import asyncio
import datetime as dt
import json
import os
import stat
from types import SimpleNamespace

import pytest

from askdb import autosync, boards, dashboard, reports
from test_board import answer, load, project, refused, seed  # noqa: F401
from test_web import client, post

REPORTS = "/api/projects/shop/reports"
MONDAY = dt.datetime(2026, 12, 14, 9, 0)  # a Monday


def spec(**more):
    return {"title": "주간 매출", "every": "daily", "at": "09:00", "cards": "all",
            "formats": ["html", "xlsx", "pptx"], **more}


@pytest.fixture
def clock(monkeypatch):
    box = [MONDAY - dt.timedelta(hours=1)]
    monkeypatch.setattr(reports, "now", lambda: box[0])
    return box


@pytest.fixture
def card(project):
    return dashboard.add_card(project, answer(), "c1", "chart")


def test_next_and_last_due():
    daily = {"every": "daily", "at": "09:00"}
    assert reports.next_due(daily, MONDAY - dt.timedelta(minutes=1)) == MONDAY
    assert reports.next_due(daily, MONDAY) == MONDAY + dt.timedelta(days=1)
    night = {"every": "daily", "at": "00:00"}
    assert reports.next_due(night, dt.datetime(2026, 12, 31, 23, 59)) == dt.datetime(2027, 1, 1)
    weekly = {"every": "weekly", "weekday": 0, "at": "09:00"}
    assert reports.next_due(weekly, MONDAY) == MONDAY + dt.timedelta(days=7)
    assert reports.next_due({**weekly, "weekday": 4}, MONDAY) == MONDAY + dt.timedelta(days=4)
    assert reports.last_due(weekly, MONDAY + dt.timedelta(days=20)) == MONDAY + dt.timedelta(days=14)
    assert reports.last_due(daily, MONDAY) == MONDAY


def test_what_is_refused(project, card, clock, monkeypatch):
    for bad in ({"title": " "}, {"every": "hourly"}, {"at": "9:00"}, {"every": "weekly"}, {"cards": []},
                {"cards": ["d0000000000"]}, {"formats": []}, {"formats": ["pdf"]}, {"paused": 1}):
        refused(400, "bad_request", reports.add, project, spec(**bad))
    monkeypatch.setattr(reports, "MAX_REPORTS", 1)
    reports.add(project, spec())
    refused(409, "full", reports.add, project, spec())


class Ctx:
    async def blocking(self, function, *args):
        return function(*args)


def hub(**more):
    return SimpleNamespace(sync={"running": False}, backup={}, **more)


def passes(project, found):
    async def go():
        reports.tick(Ctx(), [(project, found)])
        while found.__dict__.get("report_tasks"):
            await asyncio.sleep(0)
    asyncio.run(go())


def history(project):
    return reports.show(project)[0]["history"]


def test_a_due_report_is_made_once_and_the_missed_ones_only_once(project, card, clock):
    item = reports.add(project, spec())
    box = hub()
    passes(project, box)
    assert history(project) == []  # not yet due
    clock[0] = MONDAY + dt.timedelta(days=3, hours=4)  # off for three days
    passes(project, box)
    passes(project, box)
    (run,) = history(project)
    assert run["late"] and run["due"] == "2026-12-17T09:00:00" and run["result"] == "ok"
    assert run["files"] == ["report.html", "report.xlsx", "report.pptx"]
    assert reports.show(project)[0]["next"] == "2026-12-18T09:00:00"
    path = reports.file_path(project, item["id"], run["stamp"], "report.html")
    page = path.read_text(encoding="utf-8")
    assert "예정 2026-12-17 09:00, 실제 2026-12-17 13:00" in page and "SELECT" not in page.split("<script>")[0]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert reports.summary(project)["reports"] == {"unseen": 1, "last": {
        "id": f"{item['id']}/{run['stamp']}", "at": run["at"], "title": "주간 매출", "result": "ok"}}
    reports.seen(project, item["id"])
    assert reports.summary(project)["reports"] == {"unseen": 0, "last": None}


def test_old_data_is_said_and_a_report_on_time_is_not_late(project, card, clock):
    (project.local / "data-time.json").write_text(json.dumps({"at": "2026-12-01T09:00:00"}))
    item = reports.add(project, spec())
    clock[0] = MONDAY
    passes(project, hub())
    (run,) = history(project)
    assert not run["late"] and run["synced_at"] == "2026-12-01T09:00:00"
    assert "자료가 13일 전 것입니다" in reports.file_path(project, item["id"], run["stamp"],
                                                  "report.html").read_text(encoding="utf-8")


def test_a_sync_or_a_pause_puts_it_off(project, card, clock):
    item = reports.add(project, spec())
    clock[0] = MONDAY
    busy = hub()
    busy.sync["running"] = True
    passes(project, busy)
    assert history(project) == []
    reports.change(project, item["id"], {"paused": True})
    passes(project, hub())
    assert history(project) == [] and reports.show(project)[0]["next"] is None
    clock[0] = MONDAY + dt.timedelta(days=2, hours=1)
    reports.change(project, item["id"], {"paused": False})
    passes(project, hub())
    assert history(project) == []  # resumed: nothing of the pause is made up for


def test_a_removed_card_does_not_stop_pausing_and_a_damaged_time_is_replaced(project, card, clock):
    other = dashboard.add_card(project, answer(), "c1", "table")
    item = reports.add(project, spec(cards=[other["id"]]))
    dashboard.remove_card(project, other["id"])
    assert reports.change(project, item["id"], {"paused": True})["cards"] == [other["id"]]
    reports.change(project, item["id"], {"paused": False})
    reports.write_state(project, {item["id"]: {"next": "x"}})
    passes(project, hub())
    assert reports.read_state(project)[item["id"]]["next"] == "2026-12-14T09:00:00"
    clock[0] = MONDAY
    passes(project, hub())
    assert history(project)[0]["reason"] == "보고서에 담을 카드가 없습니다."


def test_a_clock_put_right_a_zoned_time_and_a_damaged_history_do_not_stop_it(project, card, clock):
    item = reports.add(project, spec())
    # set when the clock was a year ahead: kept, nothing would come for a year
    reports.write_state(project, {item["id"]: {"next": "2027-12-14T09:00:00", "history": [1, "x"]}})
    passes(project, hub())
    assert reports.read_state(project)[item["id"]]["next"] == "2026-12-14T09:00:00"
    assert reports.show(project)[0]["history"] == []
    reports.write_state(project, {item["id"]: {"next": "2026-12-14T09:00:00+09:00"}})
    passes(project, hub())
    assert reports.read_state(project)[item["id"]]["next"] == "2026-12-14T09:00:00"


def test_a_run_that_cannot_be_recorded_is_not_made_again_at_every_tick(project, card, clock, monkeypatch):
    reports.add(project, spec())
    clock[0] = MONDAY
    made = []
    monkeypatch.setattr(reports, "build", lambda *args: made.append(1) or {})
    monkeypatch.setattr(reports, "record", lambda *args: 1 / 0)
    passes(project, hub())
    passes(project, hub())
    assert len(made) == 1


def test_a_failure_is_recorded_without_numbers(project, card, clock):
    reports.add(project, spec())
    load(project, "ALTER TABLE sales RENAME COLUMN amount TO won")
    clock[0] = MONDAY
    passes(project, hub())
    (run,) = history(project)
    assert (run["result"], run["files"], run["reason"]) == ("failed", [], "어느 카드도 계산하지 못했습니다.")
    assert reports.summary(project)["reports"]["last"]["result"] == "failed"
    assert not (project.artifacts / "reports").exists()


def test_only_the_latest_runs_are_kept(project, card, clock, monkeypatch):
    monkeypatch.setattr(reports, "HISTORY", 2)
    item = reports.add(project, spec(formats=["html"]))
    for day in range(3):
        clock[0] = MONDAY + dt.timedelta(days=day)
        passes(project, hub())
    kept = sorted(p.name for p in (project.artifacts / "reports" / item["id"]).iterdir())
    assert kept == sorted(r["stamp"] for r in history(project)) and len(kept) == 2
    reports.remove(project, item["id"])
    assert not (project.artifacts / "reports" / item["id"]).exists() and reports.load(project) == []


def test_the_scheduler_of_the_server_makes_it(project, card, clock, monkeypatch):
    seen = []
    monkeypatch.setattr(reports, "tick", lambda ctx, found: seen.append([p.root.name for p, _ in found]))
    with client(project.root.parent) as c:
        c.portal.call(autosync.tick, c.app.state.ctx)
    assert seen == [["shop"]]


def test_the_routes(project, card, clock):
    with client(project.root.parent) as c:
        made = post(c, REPORTS, spec(formats=["html", "xlsx"]))
        assert made.status_code == 201
        rid = made.json()["id"]
        run = post(c, f"{REPORTS}/{rid}/run").json()["run"]
        assert run["result"] == "ok" and run["due"] is None
        found = c.get(REPORTS).json()
        assert found["items"][0]["unseen"] == 0 and found["items"][0]["next"] == "2026-12-14T09:00:00"
        base = f"{REPORTS}/{rid}/runs/{run['stamp']}"
        page = c.get(f"{base}/report.html")
        assert page.status_code == 200 and page.headers["content-disposition"].startswith("attachment")
        assert page.headers["content-type"].startswith("application/octet-stream")
        for bad in (f"{base}/report.pptx", f"{base}/..%2F..%2Fx", f"{REPORTS}/{rid}/runs/..%2F../report.html",
                    f"{REPORTS}/{rid}/runs/20000101-000000/report.html", f"{REPORTS}/r0000000000/runs/x/report.html"):
            assert c.get(bad).status_code == 404, bad
        assert post(c, f"{REPORTS}/{rid}", {"title": "새 이름"}, method="PATCH").status_code == 200
        assert post(c, f"{REPORTS}/{rid}/seen").status_code == 200
        line = next(p for p in c.get("/api/status").json()["projects"] if p["id"] == "shop")
        assert line["reports"] == {"unseen": 0, "last": None}
        assert post(c, f"{REPORTS}/{rid}", method="DELETE").status_code == 200
        assert c.get(REPORTS).json()["items"] == []
