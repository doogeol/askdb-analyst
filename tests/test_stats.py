"""Local period and privacy boundaries, tree movement, API and large-log performance probes."""
import datetime as dt
import json
import time
from collections import defaultdict

import pytest

from askdb import chats, statlog, stats, wiki, wiki_fs
from askdb.config import Project
from test_web import client, post


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "p")
    p.init()
    return p


def test_folders_filters_paging_and_rename(project):
    store = chats.ChatStore(project)
    f = store.create("folder", None)["id"]
    sub = store.create("folder", f)["id"]
    c = store.create("chat", sub)["id"]
    for i in range(110):
        statlog.emit(project, "ask.done", o=c, p=[f, sub], d=1000 + i, a="auto")
    params = {"scope": f, "actor": "auto"}
    first = stats.read(project, "timeline", params)
    assert first["total"] == 110 and len(first["items"]) == 100
    second = stats.read(project, "timeline", {**params, "offset": "100"})
    assert second["items"][0]["d"] == 1009
    assert not stats.read(project, "timeline", {**params, "nested": "0"})["total"]
    store.delete(c, [])
    assert stats.read(project, "timeline", params)["items"][0]["target"] is None
    name = wiki_fs.new_note(project, "", "이전")
    new = wiki_fs.rename(project, name, "page", "새 이름", wiki.sha(wiki.find(project, name).raw))["path"]
    key = statlog.digest(statlog.salt(project), new)
    assert stats.read(project, "timeline", {"scope": key})["total"] == 2


def test_period_and_quantiles(project):
    today = dt.date.today()
    midnight = int(dt.datetime.combine(today, dt.time()).timestamp())
    for t in range(-1, 5):
        statlog.emit(project, "ask.done", t=midnight + t, d=500 + t, r="ok", ph={"lang": 50})
    summary = stats.read(project, "summary", {"days": "1"})
    assert summary["now"]["questions"] == 5 and summary["previous"]["questions"] == 1
    assert summary["now"]["p90"] == 504 and summary["now"]["median"] == 502
    assert summary["previous"]["p90"] is None and summary["now"]["phases"] == {"lang": 250}
    assert summary["hours"][today.weekday()][0] == 5
    assert stats.read(project, "usage", {})["groups"][0]["questions"] == 6


def test_web_stats_and_safe_export(project):
    uri = "/api/projects/p/stats"
    statlog.emit(project, "ask.done", model="secret-model", connection="sensitive", d=50)
    with client(project.root.parent) as c:
        for path in ("summary", "sources", "usage", "speed", "timeline", "wiki"):
            reply = c.get(f"{uri}/{path}")
            assert reply.status_code == 200 and "secret-model" not in reply.text and "sensitive" not in reply.text
        for query in ("from=2026-07-06&to=2026-07-01", "days=-1", "scope=../test", "kind=bad", "offset=-1"):
            assert c.get(uri + "/timeline?" + query).status_code == 400
        saved = post(c, uri + "/note", {"days": "30"})
        assert saved.status_code == 201
        text = wiki.find(project, saved.json()["path"]).raw
        assert b"secret-model" not in text and "질문 | 1".encode() in text


def test_synthetic_activity(project):
    """100k events across thirteen months. Durations are informational, not platform pass criteria."""
    statlog.configure(project, backfilled=True)
    today = dt.datetime.now().replace(hour=0, minute=0, second=0)
    groups = defaultdict(list)
    for day in range(400):
        when = today - dt.timedelta(days=day)
        stamp = int(when.timestamp())
        for i in range(250):
            event = {"k": "ask.done", "t": stamp + i, "d": 1500, "a": "me", "r": "ok", "ph": {"model": 900}}
            groups[when.strftime("events-%Y-%m.jsonl")].append(json.dumps(event))
    for name, rows in groups.items():
        (statlog.folder(project) / name).write_text("\n".join(rows) + "\n", encoding="utf-8")
    for tab, days in (("summary", 30), ("timeline", 30), ("speed", 90), ("summary", 400), ("summary", 30)):
        start = time.perf_counter()
        result = stats.read(project, tab, {"days": str(days)})
        print(tab, days, round((time.perf_counter() - start) * 1000), "ms")
        if tab == "timeline":
            assert result["total"] == 7500 and len(result["items"]) == 100
        else:
            assert result["now"]["questions"] == 250 * days
            assert result["now"]["phases"]["model"] == 250 * days * 900


def test_moved_note_uses_current_folder_and_filters(project):
    source = wiki_fs.new_folder(project, "", "원래")
    target = wiki_fs.new_folder(project, "", "옮긴 곳")
    name = wiki_fs.new_note(project, source, "메모")
    statlog.emit(project, "wiki.save", name=name, a="job")
    statlog.emit(project, "wiki.status", name=name, w="review")
    wiki_fs.move(project, name, "page", target, wiki.sha(wiki.find(project, name).raw))
    sid = statlog.digest(statlog.salt(project), source)
    tid = statlog.digest(statlog.salt(project), target)
    assert stats.read(project, "timeline", {"scope": sid})["total"] == 0
    assert stats.read(project, "timeline", {"scope": tid})["total"] == 4
    for kind in ("review", "draft"):
        filtered = stats.read(project, "timeline", {"scope": tid, "kind": kind})
        assert filtered["total"] == 1


def test_only_successful_completed_questions_contribute_to_stage_times(project):
    for i in range(9):
        statlog.emit(project, "ask.done", d=100 + i, ph={"first": 5}, r="ok" if i < 4 else "error")
    result = stats.read(project, "speed", {})
    assert result["now"]["samples"] == 4 and result["now"]["failures"] == 5
    assert result["now"]["median"] is result["now"]["p90"] is None
    assert result["now"]["phases"] == {"first": 20}
