"""Schedule from the agent, let the clock fire, then follow the result link in a real browser."""
import datetime as dt
import json
from email.message import EmailMessage

import pytest

from askdb import agent, backends, chats, sched, sched_model, sched_run, sched_when, sources, wiki_fs
from askdb.config import Project
from askdb.model import sync
from doc_workspace import opened

pytestmark = pytest.mark.browser


def field(page, key, value=None):
    el = f"document.querySelector('[data-key=\"{key}\"]')"
    page.wait(el + "?.offsetWidth")
    if value is None:
        page.evaluate(el + ".click()")
    else:
        page.evaluate(f"{el}.value = {json.dumps(value)}")
        for event in ("input", "change"):
            page.evaluate(f"{el}.dispatchEvent(new Event('{event}', {{bubbles:true}}))")


@pytest.mark.parametrize("target", ["wiki", "chat"])
def test_morning_summary_appears_in_picked_folder(tmp_path, monkeypatch, inline, target):
    project = Project(tmp_path / "ws/p")
    project.init()
    folder = tmp_path / "inbox"
    folder.mkdir()
    received = dt.datetime(2026, 12, 22, 19).astimezone()
    for name, date, body in [
        ("request", received, "일정 회신 기한은 12월 24일 오후 3시입니다. reply@example.invalid /private/inbox/request.eml"),
        ("empty", received, ""),
        ("old", received - dt.timedelta(days=2), "기간 밖 문구"),
        ("unknown", None, "날짜 없는 문구"),
    ]:
        mail = EmailMessage()
        mail["From"] = "sender@example.invalid"
        mail["Subject"] = "일정 요청 lead@example.invalid /private/inbox/request.eml" if name == "request" else name
        if date:
            mail["Date"] = date
        mail.set_content(body)
        (folder / f"{name}.eml").write_bytes(mail.as_bytes())
    sources.add(project, str(folder), "inbox")
    sync(project)
    store = chats.ChatStore(project)
    store.create("folder", None, "요약")
    parent = store.create("folder", None, "보고서")["id"]
    child = store.create("folder", parent, "요약")["id"]
    wiki_fs.new_folder(project, "", "보고서")
    wiki_fs.new_folder(project, "보고서", "요약")
    now = dt.datetime(2026, 12, 23, 6, 59)
    monkeypatch.setattr(sched_when, "now", lambda: now)
    monkeypatch.setattr(sched_run, "PASS", .05)
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)
    monkeypatch.setattr(sched_model, "resolve", lambda *a: backends.Choice("opencode", None, "saved"))

    async def summary(project, question, history, choice, *args, notes=None, **kwargs):
        sent = "\n".join(notes)
        assert "[M1]" in sent and "12월 24일 오후 3시" in sent
        assert "기간 밖 문구" not in sent and "날짜 없는 문구" not in sent
        assert "@example.invalid" not in sent and "request.eml" not in sent
        text = "## 회신 요청\n\n- 일정 회신 기한은 **12월 24일 오후 3시**입니다. [M1]\n- user@example.invalid"
        return agent.Answer(text=text, backend=choice.backend, model="m")

    async def no_lookup(*args, **kwargs):
        raise AssertionError("Scheduled mail should only use the selected mail excerpts.")

    monkeypatch.setattr(backends, "ask_plain", summary)
    monkeypatch.setattr(backends, "ask_cli", no_lookup)
    with opened(project, "agent/jobs") as page:
        field(page, "job-new")
        field(page, "ag-new-name", "아침 보고")
        field(page, "ag-new-start-0")
        help_text = page.evaluate("document.querySelector('.ag-form').innerText")
        assert "메일 자료를 등록" in help_text and "동기화" in help_text and "전날 오전 7시" in help_text
        field(page, "ag-new-src-inbox")
        field(page, "ag-new-save-" + target)
        field(page, f"ag-new-{target}-picker", "보고서/요약" if target == "wiki" else child)
        field(page, "job-save")
        page.wait("document.querySelector('[data-key=job-next]')?.textContent.includes('07:00')")
        [job] = sched.jobs(project)
        assert job["inputs"]["sources"] == ["inbox"]
        assert not sched.runs(project, job["id"])
        now = now.replace(hour=7, minute=0)
        key = f"job-{job['id']}-result"
        page.wait(f"document.querySelector('[data-key={key}]')?.offsetWidth", seconds=45)
        [record] = sched.runs(project, job["id"])
        assert record["trigger"] == "schedule" and record["result"] == "ok"
        if target == "chat":
            page.size(360, 760, touch=True)
        summary_text = page.evaluate("document.querySelector('.ag-status .ag-mail')?.innerText")
        for message in ("24시간", "본문 1통 발췌", "기간 내 2통", "동기화 4통", "기간 밖 1통", "날짜 미상 1통", "본문 없음 또는 읽기 실패 1통"):
            assert message in summary_text
        field(page, f"job-{job['id']}-open")
        page.wait("document.querySelector('.ag-run .ag-mail')?.offsetWidth")
        assert page.evaluate("document.querySelector('.ag-run .ag-mail').innerText") == summary_text
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        field(page, f"run-{record['id']}-result")
        page.wait("document.body.innerText.includes('12월 24일 오후 3시')")
        output = page.evaluate("document.body.innerText")
        assert "일정 요청" in output and "[M1]" in output
        assert "@example.invalid" not in output and "request.eml" not in output
        nodes = [n for n in chats.ChatStore(project).tree()[1] if n["type"] == "chat"]
        if target == "wiki":
            assert record["pages"]["created"][0].startswith("보고서/요약/") and not nodes
            assert "/wiki/" in page.evaluate("location.hash")
        else:
            [node] = nodes
            assert node["parent"] == child and node["id"] == record["chat_id"]
            assert "/ask/" + node["id"] in page.evaluate("location.hash")


def test_settings_explain_automatic_run_blockers_without_changing_the_draft(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    job = sched.add(project, {"name": "아침 보고", "kind": "ask", "instruction": "메일 요약", "when": {"every": "off"}})
    jid = job["id"]
    sched.update_state(project, jid, paused="3번 연속 실패해 멈췄습니다.", fails=3)
    with opened(project, "agent/jobs") as page:
        page.size(360, 760, touch=True)
        field(page, f"job-{jid}-edit")
        field(page, "ag-edit-text", "지난 24시간 메일 요약")
        hint = "document.querySelector('[data-key=ag-edit-schedule-hint]')?.innerText"
        assert "‘저장 후 지금 실행’에 성공하면" in page.evaluate(hint)
        assert "직접 실행할 때만" in page.evaluate(hint)
        field(page, "ag-edit-every", "24h")
        assert "직접 실행할 때만" not in page.evaluate(hint)
        field(page, "jobpage-on")
        page.wait(hint + "?.includes('예약이 꺼져 있습니다')")
        field(page, "jobpage-on")
        page.wait("!document.querySelector('[data-key=ag-edit-schedule-hint]')?.offsetHeight")
        assert page.evaluate("document.querySelector('[data-key=ag-edit-text]').value") == "지난 24시간 메일 요약"
        assert page.evaluate("document.querySelector('[data-key=ag-edit-every]').value") == "24h"
        assert sched.get(project, jid) == job and not sched.runs(project, jid)


def test_empty_mail_period_and_read_limits_are_distinct_in_run_history(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    job = sched.add(project, {"name": "아침 보고", "kind": "ask", "instruction": "메일 요약", "when": {"every": "off"}})
    for day, period, total, included in [(22, "전체 기간", 85, 80), (23, "어제", 0, 0)]:
        now = sched_when.stamp(dt.datetime(2026, 12, day, 7))
        sched.save_run(project, {
            "id": f"r{day:012d}", "job": job["id"], "trigger": "manual", "started": now, "ended": now,
            "result": "ok", "word": sched_run.WORDS["ok"], "calls": int(bool(included)),
            "pages": {"created": [], "updated": [], "proposed": [], "skipped": []},
            "error": None, "undone": False, "can_undo": False,
            "mail": {"available": 95 if included else 85, "period": period, "total": total, "included": included,
                     **({"excluded_folders": 10} if included else {}),
                     "truncated": total > included, "undated": 0, "unreadable": 0},
        })
    with opened(project, "agent/jobs") as page:
        field(page, f"job-{job['id']}-open")
        page.wait("document.querySelectorAll('.ag-run .ag-mail').length === 2")
        empty, limited = page.evaluate("Array.from(document.querySelectorAll('.ag-run .ag-mail'), e => e.innerText)")
        assert "기간 밖 85통" in empty and "해당 기간에 받은 메일이 없습니다" in empty and "분량 제한" not in empty
        assert "전체 기간" in limited and "본문 80통 발췌" in limited and "분량 제한 5통" in limited
        assert "보낸 편지함 등 10통" in limited and "보낸 편지함" not in empty
        assert "기간 밖" not in limited and "날짜 미상" not in limited
