"""The routes of the 예약 작업 screen (docs/agent-contract.md, Phase 1)."""
import asyncio
import shutil
import time

import pytest

from askdb import agent, backends, chats, sched, sched_model, sched_run, web
from schedfix import CHOICE, DOCS, FOLDER, Fake, definition
from test_web import client, post
from test_wiki import make_project

BASE = "/api/projects/shop"
S = BASE + "/sched"


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    return make_project(tmp_path_factory.mktemp("sched"), documents=dict(DOCS), shop=False)


@pytest.fixture
def fake(monkeypatch):
    model = Fake()
    monkeypatch.setattr(sched_model, "run_model", model)
    monkeypatch.setattr(sched_model, "resolve", lambda project, job: CHOICE)
    monkeypatch.setattr(sched_run, "WAIT_POLL", 0.01)
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)
    return model


@pytest.fixture
def c(made, tmp_path, fake):
    shutil.copytree(made.root.parent, tmp_path / "ws")
    with client(tmp_path / "ws") as found:
        found.workspace = tmp_path / "ws"
        yield found


def wait_run(c, jid):
    for _ in range(600):
        found = c.get(f"{S}/{jid}").json()
        if found["job"]["status"]["running"] is None and found["job"]["status"]["state"] != "waiting" and found["runs"]:
            return found
        time.sleep(0.02)
    raise AssertionError("still running")


def make(c, **more):
    answer = post(c, S, definition(**more))
    assert answer.status_code == 201, answer.text
    return answer.json()["job"]


def test_listing_options_and_settings(c):
    found = c.get(S).json()
    assert found["jobs"] == [] and found["limits"] == {"instruction": 4000} and "켜져 있을 때만" in found["note"]
    assert {k["id"]: k["ready"] for k in found["kinds"]} == {"encyclopedia": True, "ask": True, "digest": True}
    assert found["defaults"]["target_chat"] == "예약 작업"
    options = c.get(S + "/options").json()
    assert options["sources"] == [{"name": "shop", "label": "shop"}] and options["subs"] == []
    assert c.get("/api/sched/settings").json() == {"calls_day_all": 400}
    assert post(c, "/api/sched/settings", {"calls_day_all": 7}, "PUT").json() == {"calls_day_all": 7}
    assert post(c, "/api/sched/settings", {"calls_day_all": 0}, "PUT").status_code == 400


def test_create_change_run_apply_undo(c):
    job = make(c, mode="suggest", when={"every": "24h", "at": "07:00"})
    assert job["status"]["word"] == "대기" and job["status"]["next_due"] and "매일 07:00" in job["status"]["line"]
    assert post(c, S, {"name": ""}).status_code == 400
    answer = post(c, f"{S}/{job['id']}/run")
    assert answer.status_code == 202
    found = wait_run(c, job["id"])
    assert found["runs"][0]["result"] == "ok" and found["job"]["status"]["state"] == "proposals"
    [summary] = found["proposals"]
    assert summary["page"] == f"{FOLDER}/순매출" and summary["stale"] is False
    attention = c.get(BASE + "/agent/attention").json()
    assert attention["count"] == 1 and attention["items"][0]["kind"] == "proposals"
    full = c.get(f"{S}/{job['id']}/proposals/{summary['id']}").json()
    assert full["before"] == "" and "환불" in full["after"] and full["base_sha"] == ""
    applied = post(c, f"{S}/{job['id']}/proposals/{summary['id']}/apply")
    assert applied.json() == {"ok": True, "page": f"{FOLDER}/순매출"}
    rid = found["runs"][0]["id"]
    assert c.get(f"{S}/{job['id']}").json()["proposals"] == []
    # the applied page belongs to the run that proposed it
    sched_runs = c.get(f"{S}/{job['id']}").json()["runs"]
    assert sched_runs[0]["id"] == rid and sched_runs[0]["can_undo"] is True
    patched = post(c, f"{S}/{job['id']}", {"enabled": False, "mode": "auto"}, "PATCH").json()["job"]
    assert patched["status"]["word"] == "꺼짐" and patched["mode"] == "auto"
    assert post(c, f"{S}/{job['id']}", {"name": ""}, "PATCH").status_code == 400
    assert post(c, f"{S}/{job['id']}/reclaim", {"page": "노트/x"}).status_code == 400
    assert post(c, f"{S}/{job['id']}/reclaim", {"page": f"{FOLDER}/순매출"}).json() == {"ok": True}
    assert post(c, f"{S}/{job['id']}", method="DELETE").json() == {"ok": True}
    assert c.get(f"{S}/{job['id']}").status_code == 404
    assert (c.workspace / "shop" / "wiki" / FOLDER / "순매출.md").is_file()


def test_undo_over_http_and_apply_all(c, fake):
    job = make(c)
    post(c, f"{S}/{job['id']}/run")
    rid = wait_run(c, job["id"])["runs"][0]["id"]
    result = post(c, f"{S}/{job['id']}/runs/{rid}/undo").json()
    assert result == {"restored": [f"{FOLDER}/순매출"], "skipped": []}
    assert post(c, f"{S}/{job['id']}/runs/{rid}/undo").status_code == 409
    fake.ops = [{"op": "create", "page": n, "title": n, "from": ["d1"]} for n in ("a", "b")]
    post(c, f"{S}/{job['id']}", {"mode": "suggest", "instruction": "다시"}, "PATCH")
    post(c, f"{S}/{job['id']}/run")
    for _ in range(300):
        if len(c.get(f"{S}/{job['id']}").json()["proposals"]) == 2:
            break
        time.sleep(0.02)
    wait_run(c, job["id"])
    assert post(c, f"{S}/{job['id']}/proposals/apply-all").json() == {"applied": 2, "failed": []}


def test_bad_ids_are_404_and_a_second_run_is_409(c, fake, monkeypatch):
    for path in ("j123", "j0000000000", "..%2Fx"):
        assert c.get(f"{S}/{path}").status_code == 404
    job = make(c)
    base = f"{S}/{job['id']}"
    assert c.get(base + "/proposals/p000000000000").status_code == 404
    assert c.get(base + "/proposals/../x").status_code == 404
    assert post(c, base + "/runs/r000000000000/undo").status_code == 404

    async def slow(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(sched_model, "run_model", slow)
    assert post(c, base + "/run").status_code == 202
    again = post(c, base + "/run")
    assert again.status_code == 409 and again.json()["code"] == "running"
    jobs = c.get("/api/jobs").json()["running"]
    assert [j["word"] for j in jobs if j["kind"] == "sched"] == ["예약 작업"]
    assert post(c, base + "/stop").json() == {"ok": True}
    assert c.get(base).json()["runs"][0]["result"] == "stopped"


def test_ask_job_makes_a_chat_through_the_answer_path(c, monkeypatch):
    seen = []

    async def ask_cli(project, question, history, choice, *args, **kwargs):
        from askdb import apps

        seen.append((question, apps.current_purpose()))
        return agent.Answer(text="매출은 100입니다.", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    answer = post(c, S, {"name": "매일 질문", "kind": "ask", "instruction": "어제 매출?", "keep": 1})
    job = answer.json()["job"]
    post(c, f"{S}/{job['id']}/run")
    found = wait_run(c, job["id"])
    assert found["runs"][0]["result"] == "ok" and found["runs"][0]["calls"] == 1, found["runs"][0]
    assert seen == [("어제 매출?", "sched")]
    nodes = c.get(BASE + "/chats").json()["nodes"]
    folder = next(n for n in nodes if n["type"] == "folder" and n["title"] == "예약 작업")
    [chat] = [n for n in nodes if n["type"] == "chat" and n["parent"] == folder["id"]]
    entries = c.get(f"{BASE}/chats/{chat['id']}").json()["entries"]
    assert entries[0]["text"] == "매출은 100입니다." and entries[0]["job"] == job["id"]
    post(c, f"{S}/{job['id']}/run")
    for _ in range(300):
        if len(c.get(f"{S}/{job['id']}").json()["runs"]) == 2:
            break
        time.sleep(0.02)
    wait_run(c, job["id"])
    nodes = c.get(BASE + "/chats").json()["nodes"]
    left = [n for n in nodes if n["type"] == "chat" and n["parent"] == folder["id"]]
    assert len(left) == 1 and left[0]["id"] != chat["id"]


def test_edit_all_fields_during_sync_and_try_now(c, fake, monkeypatch):
    job = make(c, when={"every": "1h"})
    base = f"{S}/{job['id']}"
    hub = c.app.state.hubs["shop"]
    hub.sync["running"] = True
    project = c.workspace / "shop"
    folder = project / "wiki" / "자료"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "자료.md").write_text("읽을 문서", encoding="utf-8")

    async def summary(project, question, history, choice, *args, extra=None, **kwargs):
        assert hub.sync["running"] and extra.only == ["shop"]
        assert "읽을 문서" in "\n".join(extra.notes)
        return agent.Answer(text="적용 전 자료", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_cli", summary)
    try:
        values = {"kind": "ask", "name": "질문", "enabled": False, "instruction": "최근 변화",
                  "inputs": {"sources": ["shop"], "wiki": ["자료"], "subs": []},
                  "target": {"chat_folder": "보관", "wiki_folder": None},
                  "when": {"every": "weekly", "day": 2, "at": "00:15", "hours": None,
                           "window": None, "catch_up": False},
                  "mode": "suggest", "same_chat": True, "connection": "opencode", "model": "test/one",
                  "keep": 7, "budget": {"calls_run": 2, "calls_day": 3, "pages_run": 4, "out_tokens_run": 5000}}
        assert set(values) == set(sched.EDITABLE)
        reply = post(c, base, values, "PATCH")
        assert reply.status_code == 200, reply.text
        saved = c.get(base).json()["job"]
        assert {key: saved[key] for key in values} == values
        assert saved["status"]["next_due"] is None and saved["status"]["word"] == "꺼짐"
        assert post(c, base, {"enabled": True}, "PATCH").json()["job"]["status"]["next_due"]
        assert post(c, base + "/run").status_code == 202
        [record] = wait_run(c, job["id"])["runs"]
        assert record["result"] == "ok" and record["chat_id"] and hub.sync["running"]
        [saved] = c.get(f"{BASE}/chats/{record['chat_id']}").json()["entries"]
        assert saved["text"] == "적용 전 자료"
        assert saved["sync_note"]["syncing"]
    finally:
        hub.sync["running"] = False

    def refused(project, job):
        raise sched_model.Refused("연결 확인 필요")

    monkeypatch.setattr(sched_model, "resolve", refused)
    assert post(c, base + "/run").status_code == 409
    report = c.get(base).json()
    assert report["runs"][0]["error"] == "연결 확인 필요"
    assert report["job"]["status"]["next_due"]
    assert report["job"]["status"]["last_run"]["result"] == "blocked"


def test_resaving_an_enabled_job_does_not_skip_the_current_slot(c, monkeypatch):
    import datetime as dt
    from askdb import sched_when

    now = [dt.datetime(2026, 12, 16, 6, 59)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    job = make(c, when={"every": "24h", "at": "07:00"})
    now[0] += dt.timedelta(seconds=65)
    reply = post(c, f"{S}/{job['id']}", {"enabled": True, "name": "메일 요약"}, "PATCH")
    assert reply.json()["job"]["status"]["next_due"] == job["status"]["next_due"]


@pytest.mark.parametrize("catch_up,minute,result,trigger", [
    (False, 0, "ok", "schedule"), (True, 0, "ok", "schedule"),
    (False, 20, "missed", "schedule"), (True, 20, "ok", "catch_up"),
])
def test_restart_for_the_seven_oclock_job(made, tmp_path, fake, monkeypatch, catch_up, minute, result, trigger):
    import datetime as dt
    from askdb import sched_when

    now = [dt.datetime(2026, 12, 16, 6, 59)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    monkeypatch.setattr(sched_run, "PASS", 0.02)
    workspace = tmp_path / "ws"
    shutil.copytree(made.root.parent, workspace)

    from email.message import EmailMessage
    from askdb import sources, model
    from askdb.config import Project

    msg = EmailMessage()
    msg["Subject"] = "공지"
    msg.set_content("오후 두 시 회의를 확정합니다.")
    folder = tmp_path / "inbox"
    folder.mkdir()
    (folder / "one.eml").write_bytes(msg.as_bytes())
    project = Project(workspace / "shop")
    sources.add(project, str(folder), "inbox")
    model.sync(project)

    async def answer(project, question, history, choice, *args, notes=None, **kwargs):
        assert "오후 두 시 회의" in "\n".join(notes)
        return agent.Answer(text="오전 메일 요약 [M1]", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_plain", answer)
    with client(workspace) as c:
        job = make(c, kind="ask", instruction="메일 요약", inputs={"sources": ["inbox"]}, target={"chat_folder": "아침"},
                   when={"every": "24h", "at": "07:00", "catch_up": catch_up})
    now[0] = dt.datetime(2026, 12, 16, 7, minute, 12)
    with client(workspace) as c:
        if trigger == "catch_up":
            pending = c.get(f"{S}/{job['id']}").json()
            assert pending["job"]["status"]["catching"] and not pending["runs"]
            assert pending["job"]["status"]["next_due"].startswith("2026-12-16T07:22:12")
            now[0] += dt.timedelta(minutes=2)
        status = wait_run(c, job["id"])
        assert [(r["result"], r["trigger"]) for r in status["runs"]] == [(result, trigger)]
        assert status["job"]["status"]["next_due"].startswith("2026-12-17T07:00:")
        nodes = c.get(BASE + "/chats").json()["nodes"]
        if result == "missed":
            assert not any(n["type"] == "chat" for n in nodes)
        else:
            [folder] = [n for n in nodes if n["type"] == "folder" and n["title"] == "아침"]
            [chat] = [n for n in nodes if n["parent"] == folder["id"] and n["type"] == "chat"]
            assert "오전 메일 요약 [M1]" in c.get(f"{BASE}/chats/{chat['id']}").json()["entries"][0]["text"]
    with client(workspace) as c:
        assert len(c.get(f"{S}/{job['id']}").json()["runs"]) == 1
