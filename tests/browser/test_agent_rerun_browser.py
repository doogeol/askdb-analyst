"""Manual runs use the explicit settings action and keep a legacy wiki job's destination."""
import pytest

from askdb import agent, backends, sched, sched_model, sched_run, sched_when, sources, wiki_fs
from askdb.config import Project
from askdb.model import sync
from doc_workspace import opened
from test_sched_browser import field

pytestmark = pytest.mark.browser


def create_job(project):
    return sched.add(project, {
        "name": "아침 요약", "instruction": "이전 지시", "kind": "encyclopedia", "enabled": False,
        "when": {"every": "24h", "at": "07:00"}, "inputs": {"sources": ["inbox"]},
        "target": {"wiki_folder": "보고서/아침"},
    })


@pytest.mark.parametrize("button", ["jobpage-run", "settings-run"])
def test_explicit_save_and_run_uses_new_instruction_and_preserves_scope(tmp_path, monkeypatch, button):
    project = Project(tmp_path / "ws/p")
    project.init()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "업무.txt").write_text("수요일 검토", encoding="utf-8")
    sources.add(project, str(inbox), "inbox")
    sync(project, pull=False, quick=True)
    wiki_fs.new_folder(project, "", "보고서")
    wiki_fs.new_folder(project, "보고서", "아침")
    job = create_job(project)
    jid = job["id"]
    calls = []
    monkeypatch.setattr(sched_model, "resolve", lambda *a: backends.Choice("opencode", None, "saved"))
    monkeypatch.setattr(sched_run, "MIN_FREE", 0)

    async def answer(project, question, history, choice, *args, extra=None, **kwargs):
        calls.append((question, extra.only))
        return agent.Answer(text="수요일에 검토합니다.", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_cli", answer)
    with opened(project, "agent/jobs") as page:
        if button == "settings-run":
            page.size(360, 760, touch=True)
        field(page, f"job-{jid}-edit")
        field(page, "ag-edit-kind-ask")
        assert page.evaluate("document.querySelector('[data-key=ag-edit-save-wiki]').checked")
        assert page.evaluate("document.querySelector('[data-key=ag-edit-wiki-picker]').value") == "보고서/아침"
        assert page.evaluate("document.querySelector('[data-key=jobpage-run]').innerText") == "저장 후 지금 실행"
        field(page, "ag-edit-text", "")
        field(page, button)
        page.wait("document.querySelector('[data-key=settings-error]')?.innerText.includes('지시:')")
        assert sched.get(project, jid) == job
        assert not sched.runs(project, jid) and not calls
        field(page, "ag-edit-text", "이번 주 일정을 요약해 줘")
        assert sched.get(project, jid) == job
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        field(page, button)
        page.wait(f"document.querySelector('[data-key=job-{jid}-result]')?.offsetWidth", seconds=25)
        latest = sched.get(project, jid)
        assert latest["kind"] == "ask" and not latest["enabled"]
        assert latest["when"] == job["when"] and latest["inputs"] == job["inputs"]
        assert latest["target"] == job["target"]
        assert len(calls) == 1 and "이번 주 일정을" in calls[0][0] and calls[0][1] == ["inbox"]
        [record] = sched.runs(project, jid)
        assert record["trigger"] == "manual" and record["result"] == "ok"
        assert record["pages"]["created"][0].startswith("보고서/아침/")


@pytest.mark.parametrize(("result", "reason", "message"), [
    ("ok", None, "기존 자료로 다시 실행"),
    ("nothing", "자료를 동기화해 주세요.", "자료를 동기화해 주세요."),
    ("nothing", None, "다시 실행하면 기존 자료도 확인"),
], ids=["reused", "empty", "legacy"])
def test_previous_run_explains_reused_and_empty_material_in_list_and_log(tmp_path, result, reason, message):
    project = Project(tmp_path / "ws/p")
    project.init()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    sources.add(project, str(inbox), "inbox")
    job = create_job(project)
    now = sched_when.stamp(sched_when.now())
    sched.save_run(project, {"id": "r123456789abc", "job": job["id"], "trigger": "manual", "started": now, "ended": now,
                            "result": result, "word": sched_run.WORDS[result], "calls": int(result == "ok"),
                            "reused": result == "ok",
                            "pages": {"created": [], "updated": [], "proposed": [], "skipped": []},
                            "error": reason, "undone": False, "can_undo": False})
    with opened(project, "agent/jobs") as page:
        page.wait(f"document.querySelector('.ag-status')?.innerText.includes('{message}')", seconds=5)
        field(page, f"job-{job['id']}-open")
        page.wait(f"document.querySelector('.ag-run')?.innerText.includes('{message}')", seconds=5)
