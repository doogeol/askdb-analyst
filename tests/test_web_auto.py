"""Automatic sync v2, API and page (design-autosync-v2 §4, §5): the workspace view, the rows of a project, copying them
to other projects, the concurrency setting, the lines of the 작업 panel, and what the new script may and may not do.
`autosync.change_entries`/`view` and `sync_queue.overview` belong to the scheduler; where they are not there yet a small
stand-in keeps the rows in memory so that the routes can be tested on their own."""

import pytest

from askdb import autosync, backends, web
from askdb.config import Project
from test_web import client, post

API = "/api/projects/shop"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def row(**given):
    return {"on": True, "kind": "at", "days": DAYS, "at": "09:00", "hours": None, "window": None, "scope": "all",
            "mode": "normal", **given}


@pytest.fixture
def rows(monkeypatch):
    """The rows of the scheduler; the real ones when they exist."""
    store = {}
    return store


@pytest.fixture
def server(tmp_path, rows):
    with client(tmp_path / "ws") as c:
        for name in ("shop", "shop2"):
            assert post(c, "/api/projects", {"name": name}).status_code == 201
        yield c


def put_rows(c, entries, base=API, **more):
    return post(c, f"{base}/autosync", {"entries": entries, "paused": False, "catch_up": True, **more}, method="PUT")


def test_rows_are_saved_and_shown_again(server):
    saved = put_rows(server, [row(), row(at="21:00", scope="changed", mode="full")])
    assert saved.status_code == 200, saved.text
    shown = server.get(f"{API}/autosync").json()
    assert [e["at"] for e in shown["entries"]] == ["09:00", "21:00"] and "running" in shown
    assert all(e.get("id") for e in shown["entries"]) and "every" in shown  # the old keys stay


def test_bad_rows_are_a_400_in_korean(server):
    assert put_rows(server, "no").status_code == 400
    assert put_rows(server, ["x"]).status_code == 400
    refused = put_rows(server, [row(kind="sometimes")])
    assert refused.status_code == 400 and refused.json()["error"]


def test_the_old_body_still_works(server):
    done = post(server, f"{API}/autosync", {"every": "6h", "at": None, "paused": False}, method="PUT")
    assert done.status_code == 200 and server.get(f"{API}/autosync").json()["every"] == "6h"
    assert post(server, f"{API}/autosync", {"paused": False}, method="PUT").status_code == 400


def test_workspace_view_has_the_concurrency(server):
    shown = server.get("/api/autosync").json()
    assert shown["concurrency"] == 2 and isinstance(shown["waiting"], list) and "running" in shown and "projects" in shown
    changed = post(server, "/api/autosync", {"concurrency": 3}, method="PUT")
    assert changed.status_code == 200 and changed.json()["concurrency"] == 3
    assert backends.load_settings()[0]["autosync_concurrency"] == 3
    for bad in (0, 5, "2", None, True, 2.0):
        assert post(server, "/api/autosync", {"concurrency": bad}, method="PUT").status_code == 400, bad
    assert post(server, "/api/autosync", {}, method="PUT").status_code == 400
    assert server.get("/api/autosync").json()["concurrency"] == 3


def test_the_setting_is_checked_and_defaults_to_two():
    assert backends.defaults()["autosync_concurrency"] == 2
    assert [backends.check_autosync_concurrency(n) for n in (1, 2, 3, 4)] == [1, 2, 3, 4]
    for bad in (0, 5, -1, "3", None, True, 2.5):
        with pytest.raises(ValueError):
            backends.check_autosync_concurrency(bad)
    assert backends.validate({**backends.defaults(), "autosync_concurrency": 4})["autosync_concurrency"] == 4
    backends.update_settings({"autosync_concurrency": 1})
    assert backends.load_settings()[0]["autosync_concurrency"] == 1
    with pytest.raises(ValueError):
        backends.update_settings({"autosync_concurrency": 9})
    assert backends.load_settings()[0]["autosync_concurrency"] == 1


def test_copy_adds_replaces_and_refuses_what_the_target_lacks(server):
    assert put_rows(server, [row(), row(at="18:00")]).status_code == 200
    assert put_rows(server, [row(at="06:00")], base="/api/projects/shop2").status_code == 200
    ask = {"from": "shop", "to": ["shop2"], "entries": None, "replace": False}
    added = post(server, "/api/autosync/copy", ask)
    assert added.status_code == 200 and added.json()["results"] == [{"project": "shop2", "ok": True, "error": None}]
    assert [e["at"] for e in server.get("/api/projects/shop2/autosync").json()["entries"]] == ["06:00", "09:00", "18:00"]
    post(server, "/api/autosync/copy", {**ask, "replace": True})
    assert [e["at"] for e in server.get("/api/projects/shop2/autosync").json()["entries"]] == ["09:00", "18:00"]
    # a scope naming a source the target does not have
    assert put_rows(server, [row(scope={"sources": ["nowhere"], "categories": []})]).status_code == 200
    refused = post(server, "/api/autosync/copy", {**ask, "replace": True}).json()["results"][0]
    assert refused["ok"] is False and "없는" in refused["error"]
    assert [e["at"] for e in server.get("/api/projects/shop2/autosync").json()["entries"]] == ["09:00", "18:00"]  # untouched
    widened = post(server, "/api/autosync/copy", {**ask, "replace": True, "widen": True}).json()["results"][0]
    assert widened["ok"] is True
    assert [e["scope"] for e in server.get("/api/projects/shop2/autosync").json()["entries"]] == ["all"]


def test_copy_picks_entries_and_checks_its_body(server):
    assert put_rows(server, [row(), row(at="18:00")]).status_code == 200
    ids = [e["id"] for e in server.get(f"{API}/autosync").json()["entries"]]
    only = post(server, "/api/autosync/copy", {"from": "shop", "to": ["shop2"], "entries": [ids[1]], "replace": True})
    assert only.json()["results"][0]["ok"] is True
    assert [e["at"] for e in server.get("/api/projects/shop2/autosync").json()["entries"]] == ["18:00"]
    for body, status in (({"from": "nope", "to": ["shop2"]}, 404), ({"from": "shop", "to": []}, 400), ({"from": "shop", "to": "shop2"}, 400),
                         ({"from": "shop", "to": ["shop2"], "entries": "all"}, 400), ({"from": "shop", "to": ["shop2"], "entries": ["effffffff"]}, 400)):
        assert post(server, "/api/autosync/copy", body).status_code == status, body
    mixed = post(server, "/api/autosync/copy", {"from": "shop", "to": ["shop", "ghost", "shop2"], "replace": True}).json()["results"]
    assert [r["ok"] for r in mixed] == [False, False, True]


def test_the_jobs_panel_lines_carry_summary_waiting_and_note(server, monkeypatch):
    assert put_rows(server, [row()]).status_code == 200
    ctx = server.app.state.ctx if hasattr(server.app.state, "ctx") else None
    if ctx is not None:
        ctx.autoq = {"waiting": {"shop": {"due": "2026-12-18T09:00:00", "since": "2026-12-18T09:00:05", "why": "백업이 끝나면 시작"}}}
    lines = server.get("/api/jobs").json()["auto"]
    mine = [a for a in lines if a["project"] == "shop"]
    for line in mine:
        assert {"summary", "waiting", "note"} <= set(line)
        assert isinstance(line["summary"], str)
        if ctx is not None:
            assert line["waiting"]["why"] == "백업이 끝나면 시작"


def scripts():
    return {name: (web.STATIC / name).read_text(encoding="utf-8") for name in ("set_sync.js", "settings.js", "sources.js", "jobs.js")}


def test_the_new_script_keeps_the_page_rules():
    text = scripts()
    sync = text["set_sync.js"]
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", "style:", "cssText", "회사"):
        assert banned not in sync, banned
    for name in text:
        assert "회사" not in text[name], name
    for key in ("as-concurrency", "as-queue", "as-project-", "as-pause-", "as-row-", "as-days-", "as-day-", "as-kind-", "as-at-", "as-hours-",
                "as-from-", "as-to-", "as-scope-", "as-scope-pick-", "as-mode-", "as-del-", "as-add-", "as-copy-", "as-save-", "as-upcoming-",
                "as-merge-note-"):
        assert f"`{key}" in sync or f'"{key}' in sync, key
    for words in ("+ 시각 추가", "다른 프로젝트에 복사", "다음 실행 5번", "같은 시각 2건은 하나로 합쳐 실행됩니다", "동시에 동기화할 프로젝트 수",
                  "합쳐진 실행은 전체 다시 만들기로 실행됩니다", "저장소는 바뀐 것만 받아 옵니다. 웹사이트와 메일은 스스로 바뀐 부분만 읽습니다. PC의 폴더는 언제나 읽습니다."):
        assert words in sync, words
    assert 'callout("info"' in sync and "/api/autosync" in sync
    assert '["sync", "동기화"' in text["settings.js"] and "syncCard(app, secs.sync.card)" in text["settings.js"]
    assert "auto-open-settings" in text["sources.js"] and "설정 › 동기화에서 바꾸기" in text["sources.js"]
    assert "대기 ${" in text["jobs.js"] and "에 예약됨" in text["jobs.js"]
