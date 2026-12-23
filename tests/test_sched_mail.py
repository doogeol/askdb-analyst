"""A 07:00 mail summary through the scheduler, scoped warehouse and web answer hooks."""
import datetime as dt
from email.message import EmailMessage

import pytest

from askdb import agent, apps, backends, mail_report, sched_answer, sched_model, sched_run, sched_when, sources, wiki
from askdb.config import Project
from askdb.db import run_query
from askdb.model import sync
from schedfix import CHOICE
from test_web import client, post
from test_sched_destinations import run as manual_run
from test_web_sched import BASE, S, wait_run


def mail_sources(project):
    result = run_query(project.warehouse, "SELECT source FROM docs.files WHERE ext = '.eml' ORDER BY source")
    return [row[0] for row in result["rows"]]


@pytest.fixture
def mailbox(tmp_path, inline):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    for name, subject in [("inbox", "출하 일정"), ("other", "비공개 이슈")]:
        folder = tmp_path / name
        folder.mkdir()
        msg = EmailMessage()
        msg["From"] = "Sender <sender@example.invalid>"
        msg["To"] = "Reader <reader@example.invalid>"
        msg["Date"] = dt.datetime(2026, 12, 15, 10).astimezone()
        msg["Subject"] = subject
        msg.set_content("일정을 확인해 주세요.")
        (folder / "one.eml").write_bytes(msg.as_bytes())
        sources.add(project, str(folder), name)
    sync(project)
    assert mail_sources(project) == ["inbox", "other"]
    return project


def morning_run(project, monkeypatch, problem=None, *, kind="ask", mode="auto", repeat=False):
    now = dt.datetime(2026, 12, 16, 6, 59)
    monkeypatch.setattr(sched_when, "now", lambda: now)
    monkeypatch.setattr(sched_run, "PASS", 0.02)
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)
    monkeypatch.setattr(sched_model, "resolve", lambda project, job: CHOICE)
    seen, hooks = [], []
    from askdb import web
    original = web.run_hooks

    async def scoped_hooks(project, *args, **kwargs):
        hooks.append(mail_sources(project))
        return await original(project, *args, **kwargs)

    monkeypatch.setattr(web, "run_hooks", scoped_hooks)

    async def ask_cli(project, question, history, choice, *args, extra=None, **kwargs):
        seen.append((apps.current_purpose(), extra, mail_sources(project)))
        if problem == "backend-error":
            raise backends.BackendError("시험용 메일 조회 오류")
        if problem == "no-new-mail":
            old = {"source": "inbox", "path": "one.eml", "content": "Subject: 지지난달 보고서\nFrom: Kim"}
            return agent.Answer(text="해당 기간에 받은 메일이 없습니다.", backend=choice.backend,
                                model="m", evidence=[old])
        result = run_query(project.warehouse,
                           "SELECT 'inbox' AS source, path, date, subject, sender, recipients FROM raw.inbox__mails")
        return agent.Answer(text="회신이 필요합니다.", backend=choice.backend, model="m", result=result)

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    with client(project.root.parent) as c:
        response = post(c, S, {
            "name": "아침 메일", "kind": kind, "instruction": "어제 받은 메일 내용을 요약해 줘.",
            "enabled": True, "when": {"every": "24h", "at": "07:00"}, "mode": mode,
            "target": {"wiki_folder": "수신/보고", "chat_folder": None}, "inputs": {"sources": ["inbox"]},
        })
        assert response.status_code == 201, response.text
        job = response.json()["job"]
        assert job["status"]["next_due"].startswith("2026-12-16T07:00:")
        assert c.get(f"{S}/{job['id']}").json()["runs"] == []
        if problem == "removed-source":
            # An outdated warehouse still contains the mail after the source is unregistered.
            sources.remove(project, "inbox")
            assert "inbox" in mail_sources(project)
        elif problem == "replaced-source":
            sources.remove(project, "inbox")
            replacement = project.root.parent.parent / "new-inbox"
            replacement.mkdir()
            sources.add(project, str(replacement), "inbox")
            assert "inbox" in mail_sources(project)
        elif problem == "no-snapshot":
            project.warehouse.rename(project.root / "unavailable.duckdb")
        now = now.replace(hour=7, minute=0)
        detail = wait_run(c, job["id"])
        [record] = detail["runs"]
        assert record["trigger"] == "schedule"
        assert detail["job"]["status"]["next_due"].startswith("2026-12-17T07:00:")
        if repeat:
            assert record["result"] == "ok", record
            detail = manual_run(c, job)
            latest, previous = detail["runs"]
            assert latest["result"] == "ok" and latest["trigger"] == "manual"
            assert previous["id"] == record["id"]
            key = "proposed" if mode == "suggest" else "created"
            [old] = previous["pages"][key]
            [new] = latest["pages"][key]
            assert old != new and new.startswith("수신/보고/")
            if mode == "suggest":
                assert not (project.wiki / "수신").exists()
                assert len(detail["proposals"]) == 2
                applied = post(c, f"{S}/{job['id']}/proposals/apply-all")
                assert applied.json() == {"applied": 2, "failed": []}
            else:
                assert detail["job"]["status"]["last_run"]["wiki_page"] == new
            for path in (old, new):
                text = wiki.find(project, path).block
                assert "출하 일정" in text and "비공개 이슈" not in text
        assert not c.get(f"{S}/{job['id']}").json()["proposals"]
        assert not c.get(BASE + "/chats").json()["nodes"]
    assert all(visible == ["inbox"] for visible in hooks)
    return record, seen


def test_scheduled_mail_summary_uses_only_selected_source_and_saves_wiki(mailbox, monkeypatch):
    record, seen = morning_run(mailbox, monkeypatch)
    assert record["result"] == "ok", record
    [(purpose, extra, visible)] = seen
    assert purpose == sched_model.PURPOSE and extra.only == visible == ["inbox"]
    assert mail_report.RULE in extra.notes
    assert "2026-12-16 07:00" in "\n".join(extra.notes)
    [path] = record["pages"]["created"]
    assert path.startswith("수신/보고/") and "2026-12-16" in path
    text = wiki.find(mailbox, path).block
    assert "## 핵심 요약" in text and "확인한 메일 1통" in text and "출하 일정" in text
    assert "비공개 이슈" not in text and "@example.invalid" not in text


@pytest.mark.parametrize("problem, calls, reason", [
    ("removed-source", 0, "자료"),
    ("replaced-source", 0, "동기화"),
    ("no-snapshot", 0, "동기화"),
    ("backend-error", 1, "시험용 메일 조회 오류"),
])
def test_failed_scheduled_mail_summary_leaves_no_placeholder(mailbox, monkeypatch, problem, calls, reason):
    record, seen = morning_run(mailbox, monkeypatch, problem)
    assert record["result"] == "failed" and reason in record["error"], record
    assert len(seen) == calls
    assert not record["pages"]["created"] and not list((mailbox.wiki / "수신").rglob("*.md"))


def test_no_recent_mail_does_not_count_old_search_snippets(mailbox, monkeypatch):
    record, _ = morning_run(mailbox, monkeypatch, "no-new-mail")
    assert record["result"] == "ok"
    [path] = record["pages"]["created"]
    text = wiki.find(mailbox, path).block
    assert "해당 기간에 받은 메일이 없습니다." in text and "지지난달" not in text


@pytest.mark.parametrize("kind,mode", [("ask", "auto"), ("encyclopedia", "auto"), ("encyclopedia", "suggest")])
def test_rerun_same_mail_respects_destination_and_review(mailbox, monkeypatch, kind, mode):
    _, seen = morning_run(mailbox, monkeypatch, kind=kind, mode=mode, repeat=True)
    assert len(seen) == 2
    for purpose, extra, visible in seen:
        assert purpose == sched_model.PURPOSE and extra.only == visible == ["inbox"]


@pytest.mark.parametrize("instruction, expected", [
    ("받은 메일 내용 요약해줘", True),
    ("아웃룩 브리핑", True),
    ("Summarize my emails", True),
    ("RTOS 스레드 상태를 분석해 줘", False),
    ("제품 문서의 용어를 정리해 줘", False),
])
def test_mail_detection_is_limited_to_explicit_source_reports(instruction, expected):
    job = {"kind": "encyclopedia", "instruction": instruction, "inputs": {"sources": ["inbox"]}}
    assert sched_answer.mail_summary(job) is expected
    assert not sched_answer.mail_summary({**job, "inputs": {"sources": [], "wiki": ["기술"]}})
