"""Scheduled jobs: definitions, store, proposals (design-agent §4.1, §4.7)."""
import datetime as dt

import pytest

from askdb import sched, sched_run, sched_when, wiki
from schedfix import definition, project  # noqa: F401


def bad(project, **more):
    with pytest.raises(sched.SchedError) as raised:
        sched.check(project, definition(**more))
    return raised.value.message


def test_a_full_job_with_the_defaults(project):
    job = sched.add(project, {"name": "제품 백과", "kind": "encyclopedia", "instruction": "정리",
                              "inputs": {"sources": ["shop"]}})
    assert sched.JOB_ID.fullmatch(job["id"])
    assert job["mode"] == "suggest" and job["enabled"] is True and job["text_version"] == 1
    assert job["target"] == {"wiki_folder": "백과/제품_백과", "chat_folder": None}
    assert job["budget"] == {"calls_run": 40, "calls_day": 120, "pages_run": 20, "out_tokens_run": 200000}
    assert job["when"]["every"] == "off"
    ask = sched.add(project, {"name": "질문", "kind": "ask", "instruction": "어제 매출?"})
    assert ask["target"] == {"wiki_folder": None, "chat_folder": "예약 작업"}
    assert sched.get(project, ask["id"])["name"] == "질문"
    assert [j["id"] for j in sched.jobs(project)] == [job["id"], ask["id"]]


@pytest.mark.parametrize("more", [
    {"name": " "}, {"name": "가" * 61}, {"kind": "research"}, {"instruction": ""},
    {"instruction": "가" * 4001}, {"inputs": {"sources": ["none"]}}, {"inputs": {"sources": []}},
    {"inputs": {"sources": ["shop"], "subs": ["x"]}}, {"target": {"wiki_folder": "../밖"}},
    {"target": {"wiki_folder": "a/b/c/d"}}, {"target": {"wiki_folder": "terms"}},
    {"target": {"wiki_folder": ".trash"}}, {"mode": "force"}, {"connection": "nope"},
    {"budget": {"calls_run": 0}}, {"budget": {"other": 1}}, {"keep": 0}, {"when": {"every": "daily"}},
    {"when": {"every": "24h"}}, {"when": {"every": "weekly", "at": "07:00"}}, {"extra": 1}])
def test_what_is_refused(project, more):
    assert bad(project, **more)


def test_change_bumps_the_text_and_keeps_the_rest(project):
    job = sched.add(project, definition())
    old, new = sched.change(project, job["id"], {"mode": "suggest"})
    assert new["text_version"] == 1 and old["mode"] == "auto"
    assert sched.change(project, job["id"], {"instruction": "다시"})[1]["text_version"] == 2
    for jid in ("j123", "../x", "j0000000000"):
        with pytest.raises(sched.SchedError) as raised:
            sched.get(project, jid)
        assert raised.value.status == 404


def test_runs_keep_the_last_fifty_and_their_journals(project):
    job = sched.add(project, definition())
    for n in range(52):
        rid = f"r{n:012x}"
        sched.journal_write(project, rid, {"n": 1, "state": "begun", "page": "a.md"})
        sched.save_run(project, {"id": rid, "job": job["id"], "started": f"2026-01-01T00:{n:02d}:00"})
    found = sched.runs(project, job["id"])
    assert len(found) == 50 and found[0]["id"] == f"r{51:012x}"
    assert not sched.journal_path(project, f"r{0:012x}").exists()


def test_a_newer_proposal_replaces_and_old_ones_go(project, monkeypatch):
    job = sched.add(project, definition())
    first = sched.add_proposal(project, {"job": job["id"], "page": "백과/a"})
    second = sched.add_proposal(project, {"job": job["id"], "page": "백과/a"})
    sched.add_proposal(project, {"job": job["id"], "page": "백과/b"})
    assert first != second and len(sched.proposals(project, job["id"])) == 2
    later = sched_when.now() + dt.timedelta(days=31)
    monkeypatch.setattr(sched_when, "now", lambda: later)
    assert sched.prune_proposals(project, job["id"]) == 2


def test_removing_a_job_keeps_the_pages(project):
    job = sched.add(project, definition())
    sched.add_proposal(project, {"job": job["id"], "page": "백과/a"})
    sched.update_state(project, job["id"], fails=1)
    (project.wiki / "백과").mkdir(parents=True)
    wiki.write_file(project.wiki / "백과" / "a.md", "# a\n")
    sched.remove(project, job["id"])
    assert sched.jobs(project) == [] and sched.states(project) == {}
    assert (project.wiki / "백과" / "a.md").is_file()
    assert not (sched.folder(project) / "proposals" / job["id"]).exists()


def test_the_pc_wide_cap(project):
    assert sched.settings() == {"calls_day_all": 400}
    assert sched.save_settings({"calls_day_all": 3}) == {"calls_day_all": 3}
    for value in (0, 5001, "3", None):
        with pytest.raises(sched.SchedError):
            sched.save_settings({"calls_day_all": value})
    sched.count_call_all("2026-01-01")
    sched.count_call_all("2026-01-01")
    assert sched.calls_today_all("2026-01-01") == 2 and sched.calls_today_all("2026-01-02") == 0


def test_both_kinds_are_registered():
    assert {"encyclopedia", "ask"} <= set(sched.KINDS) and sched_run.JOBS_AT_ONCE == 2
