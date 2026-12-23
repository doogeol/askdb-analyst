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
    mail = EmailMessage()
    mail["Subject"] = "요청"
    mail.set_content("일정 회신 요청")
    (folder / "request.eml").write_bytes(mail.as_bytes())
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

    async def summary(project, question, history, choice, *args, extra=None, **kwargs):
        assert "메일" in question and extra.only == ["inbox"]
        return agent.Answer(text="일정 회신을 요청했습니다.", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_cli", summary)
    with opened(project, "agent/jobs") as page:
        field(page, "job-new")
        field(page, "ag-new-name", "아침 보고")
        field(page, "ag-new-start-0")
        field(page, "ag-new-src-inbox")
        field(page, "ag-new-save-" + target)
        field(page, f"ag-new-{target}-picker", "보고서/요약" if target == "wiki" else child)
        field(page, "job-save")
        page.wait("document.querySelector('[data-key=job-next]')?.textContent.includes('07:00')")
        [job] = sched.jobs(project)
        assert not sched.runs(project, job["id"])
        now = now.replace(hour=7, minute=0)
        key = f"job-{job['id']}-result"
        page.wait(f"document.querySelector('[data-key={key}]')?.offsetWidth", seconds=45)
        [record] = sched.runs(project, job["id"])
        assert record["trigger"] == "schedule" and record["result"] == "ok"
        field(page, key)
        page.wait("document.body.innerText.includes('일정 회신을 요청했습니다.')")
        nodes = [n for n in chats.ChatStore(project).tree()[1] if n["type"] == "chat"]
        if target == "wiki":
            assert record["pages"]["created"][0].startswith("보고서/요약/") and not nodes
            assert "/wiki/" in page.evaluate("location.hash")
        else:
            [node] = nodes
            assert node["parent"] == child and node["id"] == record["chat_id"]
            assert "/ask/" + node["id"] in page.evaluate("location.hash")
