"""Agent questions must save their answer in the exact chosen location."""
import datetime as dt
import time

import pytest

from askdb import agent, backends, sched_when, wiki, wiki_fs
from askdb.config import Project
from test_web_sched import BASE, S, c, fake, made, post, wait_run  # noqa: F401


@pytest.fixture
def reply(monkeypatch):
    seen = []

    async def ask_cli(project, question, history, choice, *args, **kwargs):
        seen.append((question, history, kwargs))
        return agent.Answer(text=f"조회 결과 {len(seen)}", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    return seen


def create(c, **fields):
    r = post(c, S, {"kind": "ask", "name": "아침 요약", "instruction": "어제의 작업을 요약", **fields})
    assert r.status_code == 201, r.text
    return r.json()["job"]


def run(c, job):
    jid = job["id"]
    r = post(c, f"{S}/{jid}/run")
    assert r.status_code == 202, r.text
    rid = r.json()["run"]
    for _ in range(450):
        d = c.get(f"{S}/{jid}").json()
        if d["runs"] and d["runs"][0]["id"] == rid:
            return wait_run(c, jid)
        time.sleep(.02)
    raise AssertionError("run did not finish")


def test_wiki_answer_is_a_new_note_and_undo_only_touches_that_run(c, reply, monkeypatch):
    now = dt.datetime(2026, 12, 23, 7)
    monkeypatch.setattr(sched_when, "now", lambda: now)
    project = Project(c.workspace / "shop")
    job = create(c, target={"wiki_folder": "보고서/메일"}, name="긴" * 60)
    assert job["target"] == {"wiki_folder": "보고서/메일", "chat_folder": None}
    assert job["mode"] == "auto"
    old = run(c, job)["runs"][0]
    assert old["result"] == "ok", old
    [path] = old["pages"]["created"]
    assert path.startswith("보고서/메일/") and "2026-12-23" in path
    page = wiki.find(project, path)
    assert "조회 결과 1" in page.block
    latest = run(c, job)
    new = latest["runs"][0]
    [other] = new["pages"]["created"]
    assert other != path and latest["job"]["status"]["last_run"]["wiki_page"] == other
    assert "조회 결과 2" in wiki.find(project, other).block
    assert not c.get(BASE + "/chats").json()["nodes"] and not latest["proposals"]
    undone = post(c, S + "/" + job["id"] + "/runs/" + new["id"] + "/undo").json()
    assert undone["restored"] == [other]
    assert wiki.find(project, path).raw == page.raw
    assert not c.get(S + "/" + job["id"]).json()["job"]["status"]["last_run"].get("wiki_page")


def test_nested_destination_by_identity_survives_rename_but_never_falls_back_on_removal(c, reply):
    c.get(BASE + "/chats")
    store = c.app.state.hubs["shop"].store
    store.create("folder", None, "요약")
    parent = store.create("folder", None, "자료")["id"]
    child = store.create("folder", parent, "요약")["id"]
    folders = c.get(S + "/options").json()["chat_folders"]
    selected = next(f for f in folders if f["id"] == child)
    assert selected["title"] == "요약" and "자료" in selected["path"]
    job = create(c, target={"chat_folder": "요약", "chat_folder_id": child}, same_chat=True)
    store.update(child, title="읽을 것")
    detail = run(c, job)
    assert "읽을 것" in detail["job"]["status"]["chat_path"]
    cid = detail["runs"][0]["chat_id"]
    assert detail["job"]["status"]["last_run"]["chat_id"] == cid
    assert next(n for n in store.tree()[1] if n["id"] == cid)["parent"] == child
    assert run(c, job)["runs"][0]["chat_id"] == cid and len(store.entries(cid)) == 2
    store.delete(child, set())
    failed = run(c, job)["runs"][0]
    assert failed["result"] == "failed" and "폴더" in failed["error"] and len(reply) == 2
    assert failed["calls"] == 0
    assert not any(n["type"] == "chat" for n in store.tree()[1])
    assert post(c, S + "/" + job["id"], {"enabled": False}, "PATCH").status_code == 200


def test_failure_never_writes_empty_wiki_or_discards_previous_success(c, reply, monkeypatch):
    job = create(c, keep=1)
    cid = run(c, job)["runs"][0]["chat_id"]

    async def bad(*args, **kwargs):
        return agent.Answer(text="", backend="opencode", model="m")
    monkeypatch.setattr(backends, "ask_cli", bad)
    assert run(c, job)["runs"][0]["result"] == "failed"
    assert c.get(BASE + "/chats/" + cid).json()["entries"][0]["text"] == "조회 결과 1"
    assert [n["id"] for n in c.get(BASE + "/chats").json()["nodes"] if n["type"] == "chat"] == [cid]
    other = create(c, target={"wiki_folder": "결과"})
    failed = run(c, other)["runs"][0]
    assert failed["result"] == "failed" and failed["error"] and not failed["pages"]["created"]
    assert not (c.workspace / "shop" / "wiki" / "결과").exists()


def test_selected_wiki_subfolder_is_the_only_note_passed_to_an_ask(c, reply, monkeypatch):
    project = Project(c.workspace / "shop")
    for folder, text in [("읽기", "chosen_body"), ("다른곳", "not_for_this_job")]:
        wiki_fs.new_folder(project, "", folder)
        (project.wiki / folder / "안내.md").write_text(text, encoding="utf-8")
    job = create(c, inputs={"wiki": ["읽기"]})
    from askdb import web
    seen = []
    original = web.answered

    async def checked(*args, **kwargs):
        seen.append(kwargs["extra"])
        return await original(*args, **kwargs)
    monkeypatch.setattr(web, "answered", checked)
    result = run(c, job)["runs"][0]
    assert result["result"] == "ok", result
    assert seen[0].only == []
    notes = "\n".join(seen[0].notes)
    assert "chosen_body" in notes and "not_for_this_job" not in notes


@pytest.mark.parametrize("target", [{"wiki_folder":"../밖"}, {"wiki_folder":"보고", "chat_folder":"기록"},
                                    {"chat_folder_id":"f0000000000"}, {"chat_folder_id":"../bad"}])
def test_invalid_or_ambiguous_targets_do_not_silently_save_elsewhere(c, target):
    assert post(c, S, {"name": "요약", "kind":"ask", "instruction":"내용 요약", "target":target}).status_code == 400


def test_same_chat_collects_results_without_sending_unrelated_conversation(c, reply):
    job = create(c, inputs={"sources": ["shop"]}, same_chat=True)
    first = run(c, job)["runs"][0]
    cid = first["chat_id"]
    store = c.app.state.hubs["shop"].store
    store.append(cid, {"id": "manual", "text": "다른 자료", "question": "미공개", "digest": "private"})
    assert store.history(cid)
    second = run(c, job)["runs"][0]
    assert second["chat_id"] == cid and len(store.entries(cid)) == 3
    assert not reply[-1][1]


def test_background_answer_does_not_open_repositories_or_send_text_for_rewriting(c, monkeypatch):
    from askdb import show, web_koguard

    sent, resolved = [], []

    async def ask_cli(project, question, history, choice, *args, **kwargs):
        return agent.Answer(text="이번 달 매출에 대한 상세 보고입니다. 便利です 그리고 요약을 확인하세요.",
                            backend=choice.backend, model="m")

    async def rewrite(*args, **kwargs):
        sent.append(True)

    def resolve(*args, **kwargs):
        resolved.append(True)
        return []

    original = web_koguard.guard_answer
    repairs = []

    def guard(found, context, choice=None, run_async=None):
        repairs.append(run_async is not None)
        return original(found, context, choice, run_async)

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    monkeypatch.setattr(backends, "complete", rewrite)
    monkeypatch.setattr(show, "resolve", resolve)
    monkeypatch.setattr(web_koguard, "guard_answer", guard)
    record = run(c, create(c, inputs={"sources": ["shop"]}))["runs"][0]
    assert record["result"] == "ok" and repairs == [False]
    assert not sent and not resolved
