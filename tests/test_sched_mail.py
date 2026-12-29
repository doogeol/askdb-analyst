"""A 07:00 mail summary through the scheduler, scoped warehouse and web answer hooks."""
import datetime as dt
from email.message import EmailMessage

import pytest

from askdb import agent, apps, backends, sched_answer, sched_model, sched_run, sched_when, sources, wiki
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
        msg.set_content("오늘 오후 세 시까지 검토 후 답장해 주세요." if name == "inbox" else "숨긴 시제품 번호")
        (folder / "one.eml").write_bytes(msg.as_bytes())
        sources.add(project, str(folder), name)
    sync(project)
    assert mail_sources(project) == ["inbox", "other"]
    return project


def morning_run(project, monkeypatch, problem=None, *, kind="ask", mode="auto", repeat=False):
    now = dt.datetime(2026, 12, 19 if problem == "no-new-mail" else 16, 6, 59)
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

    async def summary(project, question, history, choice, *args, notes=None, **kwargs):
        seen.append((apps.current_purpose(), notes, "plain"))
        if problem == "backend-error":
            raise backends.BackendError("시험용 메일 조회 오류")
        sent = "\n".join(notes)
        assert "오늘 오후 세 시까지 검토" in sent and "[M1]" in sent
        assert "비공개 이슈" not in sent and "숨긴 시제품 번호" not in sent
        assert "@example.invalid" not in sent and "one.eml" not in sent
        assert not history
        response = {"uncited": "메일 본문을 읽을 수 없습니다.", "fake-id": "회신하세요. [M3000]"}.get(problem)
        response = response or "## 결정 사항\n\n" + "제품 검토 일정입니다. " * 80 + "\n\n- 세 시까지 회신 [M1]\n- hidden@example.invalid\n- /Users/Fake/private-mail/file.eml"
        return agent.Answer(text=response, backend=choice.backend, model="m")

    async def no_lookup(*args, **kwargs):
        raise AssertionError("A scheduled summary must not search for unrelated or out-of-period messages.")

    monkeypatch.setattr(backends, "ask_cli", no_lookup)
    monkeypatch.setattr(backends, "ask_plain", summary)
    with client(project.root.parent) as c:
        response = post(c, S, {
            "name": "아침 메일", "kind": kind, "instruction": "어제 받은 메일 내용을 요약해 줘.",
            "enabled": True, "when": {"every": "24h", "at": "07:00"}, "mode": mode,
            "target": {"wiki_folder": "수신/보고", "chat_folder": None}, "inputs": {"sources": ["inbox"]},
        })
        assert response.status_code == 201, response.text
        job = response.json()["job"]
        assert job["status"]["next_due"].startswith(f"{now:%Y-%m-%d}T07:00:")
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
        assert detail["job"]["status"]["next_due"].startswith(f"{now+dt.timedelta(days=1):%Y-%m-%d}T07:00:")
        if "mail" in record:
            assert record["mail"] == detail["job"]["status"]["last_run"]["mail"]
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
    [(purpose, notes, route)] = seen
    assert purpose == sched_model.PURPOSE and route == "plain"
    assert record["mail"]["included"] == record["mail"]["total"] == 1
    assert "출하 일정" not in str(record) and "오늘 오후" not in str(record)
    assert "2026-12-16 07:00" in "\n".join(notes)
    [path] = record["pages"]["created"]
    assert path.startswith("수신/보고/") and "2026-12-16" in path
    text = wiki.find(mailbox, path).block
    assert "## 근거 메일" in text and "확인한 메일 1통" in text and "출하 일정" in text
    assert "## 결정 사항" in text and "- 세 시까지 회신 [M1]" in text and len(text) > 800
    assert "비공개 이슈" not in text and "@example.invalid" not in text and "private-mail" not in text


@pytest.mark.parametrize("problem, calls, reason", [
    ("removed-source", 0, "자료"),
    ("replaced-source", 0, "동기화"),
    ("no-snapshot", 0, "동기화"),
    ("uncited", 1, "근거"), ("fake-id", 1, "근거"),
    ("backend-error", 1, "시험용 메일 조회 오류"),
])
def test_failed_scheduled_mail_summary_leaves_no_placeholder(mailbox, monkeypatch, problem, calls, reason):
    record, seen = morning_run(mailbox, monkeypatch, problem)
    assert record["result"] == "failed" and reason in record["error"], record
    assert len(seen) == calls
    assert not record["pages"]["created"] and not list((mailbox.wiki / "수신").rglob("*.md"))


def test_no_recent_mail_does_not_count_old_search_snippets(mailbox, monkeypatch):
    record, seen = morning_run(mailbox, monkeypatch, "no-new-mail")
    assert not seen and record["calls"] == 0
    assert record["mail"]["total"] == 0 and record["mail"]["available"] == 1
    assert record["result"] == "ok"
    [path] = record["pages"]["created"]
    text = wiki.find(mailbox, path).block
    assert "해당 기간에 받은 메일이 없습니다." in text and "지지난달" not in text


@pytest.mark.parametrize("kind,mode", [("ask", "auto"), ("encyclopedia", "auto"), ("encyclopedia", "suggest")])
def test_rerun_same_mail_respects_destination_and_review(mailbox, monkeypatch, kind, mode):
    _, seen = morning_run(mailbox, monkeypatch, kind=kind, mode=mode, repeat=True)
    assert len(seen) == 2
    for purpose, notes, route in seen:
        assert purpose == sched_model.PURPOSE and route == "plain" and "[M1]" in "\n".join(notes)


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


def test_scheduled_mail_has_a_bounded_attachment_prompt_on_api_and_cli(mailbox, fake_cli, monkeypatch):
    """Exercise both provider transports, including the real CLI process boundary with a local stand-in."""
    import asyncio
    from test_plain_chat import recorder

    monkeypatch.setattr(sched_when, "now", lambda: dt.datetime(2026, 12, 16, 7))
    job = {"id": "j" + "a" * 10, "kind": "ask", "instruction": "어제 받은 메일을 정리해 주세요.",
           "inputs": {"sources": ["inbox"], "wiki": []}}
    notes = sched_answer.context(mailbox, job)[0].notes
    api, seen = recorder()
    asyncio.run(agent.plain_once(job["instruction"], api, [], "m", notes=notes))
    [req] = seen
    assert "tools" not in req and "메일 본문" in req["system"] and "자료 질문" not in req["system"]
    assert len(req["messages"]) == 1 and "세 시까지 검토" in req["messages"][0]["content"]
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    reply = asyncio.run(backends.ask_plain(mailbox, job["instruction"], [], CHOICE, notes=notes))
    sent = fake_cli.runs()[-1]["prompt"]
    assert "세 시까지 검토" in sent and "숨긴 시제품" not in sent and "자료 질문" not in sent
    assert [row["plain_tools"] for row in fake_cli.calls() if "plain_tools" in row][-1] == []
    assert "세 시까지 회신 [M1]" in reply.text


@pytest.mark.parametrize("reason,word", [("empty", "등록"), ("undated", "날짜"), ("header", "본문")])
def test_sync_problems_stop_before_ai_and_distinguish_the_cause(mailbox, monkeypatch, reason, word):
    folder = mailbox.root.parent.parent / "inbox"
    msg = EmailMessage()
    msg["Subject"] = "공지"
    if reason != "undated":
        msg["Date"] = dt.datetime(2026, 12, 15, 19).astimezone()
    msg.set_content("확인" if reason != "header" else "")
    if reason == "empty":
        (folder / "one.eml").unlink()
        (folder / "note.md").write_text("제목: 등록 문서\n\n메일 아님", encoding="utf-8")
    else:
        (folder / "one.eml").write_bytes(msg.as_bytes())
    sync(mailbox)
    record, seen = morning_run(mailbox, monkeypatch)
    assert not seen and record["result"] == "failed" and word in record["error"], record
    assert not record["calls"] and record["mail"]["included"] == 0
    assert not record["pages"]["created"]


def test_references_remain_attached_to_the_right_subjects():
    data = {"headers": [{"date": "", "subject": "공지", "ref": "M1"}, {"date": "", "subject": "계약", "ref": "M2"}],
            "total": 2, "included": 2, "undated": 0, "unreadable": 0, "truncated": True, "period": "오늘"}
    result = sched_answer.mail_text(data, "우선 처리 [M2, m1] 후 회신")
    assert "일부만" in result and "[M2] [M1]" in result and "## 핵심 요약" in result
    assert result.index("· 계약") < result.index("· 공지")
    from askdb.sched import SchedError
    for malformed in ("답 [M1, M90]", "[M1]", "요약할 수 없습니다."):
        with pytest.raises(SchedError):
            sched_answer.mail_text(data, malformed)


@pytest.mark.parametrize("instruction, expected", [
    ("매일 아침 7시에 전자 우편 요약해 줘", True),
    ("받은 메일 주요 내용을 알려 줘", True),
    ("어제 받은 메일의 핵심과 회신 기한을 알려줘", True),
    ("메일 내용 분석해서 보고해줘", True),
    ("아웃룩 메일 내용 보고해 줘", True),
    ("받은 메일 수 통계 분석", False),
    ("이메일 발신자별 건수 집계", False),
    ("메일 서버 오류 분석", False),
    ("메일 서버 오류의 핵심 원인을 알려줘", False),
    ("이메일 시스템 매뉴얼의 주요 내용을 알려줘", False),
    ("어제 받은 메일을 분석해 줘", True),
    ("업무 내용을 보고해 줘", False),
    ("이번 주 판매 보고서 분석", False),
])
def test_summary_intent_does_not_take_over_statistics_or_wiki(instruction, expected):
    job = {"kind": "ask", "instruction": instruction, "inputs": {"wiki": [], "sources": ["inbox"]}}
    assert sched_answer.wants_bodies(job) is expected
    assert not sched_answer.wants_bodies({**job, "inputs": {"wiki": ["일정"], "sources": []}})


@pytest.mark.parametrize("answer", [
    "조회된 메일이 없습니다. [M1]", "메일 본문을 읽을 수 없습니다. [M1]", "네. [M1]",
    "## 핵심 요약\n\n- 해당 기간에 받은 메일이 없습니다. [M1]",
])
def test_citation_alone_cannot_turn_a_denial_into_a_success(answer):
    from askdb.sched import SchedError
    data = {"headers": [{"date": "", "subject": "검토", "ref": "M1"}], "total": 1, "included": 1,
            "undated": 0, "unreadable": 0, "truncated": False, "period": "오늘"}
    with pytest.raises(SchedError, match="본문"):
        sched_answer.mail_text(data, answer)
    assert "회신할 일은 없습니다" in sched_answer.mail_text(data, "출하가 승인됐으며 회신할 일은 없습니다. [M1]")
