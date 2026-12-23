"""Scheduled reads use one published revision and do not stop or wait for the next build."""
import asyncio
import time

import pytest

from askdb import agent, backends, peer, sched, sched_answer, sched_model, sched_wiki, sources, web, wiki, wiki_fs, worksync
from askdb.config import Project
from schedfix import definition, engine, fake, project  # noqa: F401
from test_sched_destinations import create, run
from test_sched_digest import PEER, definition as digest, subscribe
from test_sched_mail import mailbox  # noqa: F401
from test_web import client
from test_web_sched import c, made  # noqa: F401
from test_wiki import make_project


def mark_sync(hub):
    hub.sync.update(running=True, auto=True)
    hub.last_ask = time.monotonic()


def during(engine, job):
    async def go():
        hub = engine.ctx.hub
        mark_sync(hub)
        rid = engine.start("shop", job["id"], "schedule")
        entry = engine.entries["shop", job["id"]]
        assert entry.waiting_for is None
        await asyncio.wait_for(entry.task, 30)
        assert hub.sync["running"] and not hub.sync.get("cancelled")
        return sched.run_of(engine.ctx.project, job["id"], rid)

    return asyncio.run(go())


def test_wiki_plan_and_evidence_keep_their_original_revision_after_a_swap(project, fake, engine, monkeypatch, tmp_path):
    next_warehouse = make_project(tmp_path / "other", documents={"glossary.md": "교체 이후의 용어"}, shop=False)
    calls = []

    async def publish_after_plan(ctx, job, purpose, prompt, **kwargs):
        calls.append((purpose, prompt))
        if purpose == "plan":
            next_warehouse.warehouse.replace(project.warehouse)
        return await fake(ctx, job, purpose, prompt, **kwargs)

    monkeypatch.setattr(sched_model, "run_model", publish_after_plan)
    result = during(engine, sched.add(project, definition()))
    assert result["result"] == "ok", result
    assert len(calls) >= 2 and "순매출" in calls[0][1] and "순매출" in calls[1][1]
    assert all("교체 이후의 용어" not in prompt for _, prompt in calls)
    assert result["pages"]["created"]
    assert [item["kind"] for item in worksync.load(project)["items"]] == ["wiki_index"]
    assert engine.ctx.hub.readers == 0
    assert not list((project.root / "scoped" / "answers").glob("*.duckdb"))


def test_digest_and_wiki_notes_do_not_require_the_first_warehouse(project, fake, engine):
    project.warehouse.unlink()
    peer.save_peer({"id": PEER, "name": "시험", "state": "active"})
    subscribe(project)
    result = during(engine, sched.add(project, digest()))
    assert result["result"] == "ok" and result["pages"]["created"]
    wiki_fs.new_folder(project, "", "참고")
    (project.wiki / "참고" / "노트.md").write_text("참고용 안내문", encoding="utf-8")
    result = during(engine, sched.add(project, definition(inputs={"wiki": ["참고"]})))
    assert result["result"] == "ok" and result["pages"]["created"]
    assert not project.warehouse.is_file()


def test_ask_can_read_selected_notes_during_first_sync(c, monkeypatch):
    project = Project(c.workspace / "shop")
    project.warehouse.unlink()
    wiki_fs.new_folder(project, "", "읽기")
    (project.wiki / "읽기" / "개요.md").write_text("선택한 문서만", encoding="utf-8")
    job = create(c, inputs={"wiki": ["읽기"]}, target={"wiki_folder": "결과"})
    hub = c.app.state.hubs["shop"]
    mark_sync(hub)

    async def answer(project, question, history, choice, *args, notes, **kwargs):
        assert not project.warehouse.is_file() and "선택한 문서만" in "\n".join(notes)
        return agent.Answer(text="요약한 문서", backend=choice.backend, model="m")

    monkeypatch.setattr(backends, "ask_plain", answer)
    try:
        [record] = run(c, job)["runs"]
        assert record["result"] == "ok", record
        assert "요약한 문서" in wiki.find(project, record["pages"]["created"][0]).block
        assert hub.sync["running"] and not hub.sync.get("cancelled")
    finally:
        hub.sync["running"] = False


@pytest.mark.parametrize("new_source", [True, False])
def test_mail_during_sync_uses_the_same_snapshot_for_excerpts_and_hooks(mailbox, fake, monkeypatch, tmp_path, new_source):
    if new_source:
        folder = tmp_path / "new-folder"
        folder.mkdir()
        sources.add(mailbox, str(folder), "future")
    other = make_project(tmp_path / "other", documents={"note.md": "자료 교체"}, shop=False)
    checks = []
    original = web.run_hooks

    async def inspect(project, *args, **kwargs):
        from test_sched_mail import mail_sources

        checks.append(mail_sources(project))
        return await original(project, *args, **kwargs)

    async def answer(project, question, history, choice, *args, notes, **kwargs):
        assert "오후 세 시" in "\n".join(notes) and "숨긴 시제품" not in "\n".join(notes)
        other.warehouse.replace(mailbox.warehouse)
        return agent.Answer(text="세 시까지 답장 [M1]", backend=choice.backend, model="m")

    monkeypatch.setattr(web, "run_hooks", inspect)
    monkeypatch.setattr(backends, "ask_plain", answer)
    with client(mailbox.root.parent) as browser:
        job = create(browser, instruction="받은 메일 정리", inputs={"sources": ["inbox"]})
        hub = browser.app.state.hubs["shop"]
        mark_sync(hub)
        try:
            [record] = run(browser, job)["runs"]
            assert record["result"] == "ok", record
            assert record["chat_id"] and record["mail"]["included"] == 1
            assert checks == [["inbox"]]
            assert hub.sync["running"] and not hub.sync.get("cancelled") and hub.readers == 0
        finally:
            hub.sync["running"] = False


@pytest.mark.parametrize("event", ["delete_file", "remove_source", "replace", "exclude"])
def test_a_source_cannot_be_read_through_a_superseded_selection(project, fake, engine, tmp_path, event):
    job = sched.add(project, definition())
    if event == "replace":
        folder = tmp_path / "replacement"
        folder.mkdir()
        sources.remove(project, "shop")
        sources.add(project, str(folder), "shop")
    elif event == "exclude":
        config = project.load()
        config["sources"][0]["exclude"] = ["glossary.md"]
        project.save(config)
    else:
        worksync.enqueue(project, event, "제거", "shop", "glossary.md")
    result = during(engine, job)
    assert result["result"] == "failed" and not result["calls"] and not fake.calls
    assert not result["pages"]["created"]


def test_question_keeps_the_checked_sources_even_when_a_swap_precedes_the_call(c, monkeypatch, tmp_path):
    project = Project(c.workspace / "shop")
    other = make_project(tmp_path / "other", documents={"later.md": "다음 동기화"}, shop=False)
    job = create(c, inputs={"sources": ["shop"]})
    hub = c.app.state.hubs["shop"]
    mark_sync(hub)
    original = sched_answer.context
    seen = []

    def swap_after_check(*args):
        context = original(*args)
        other.warehouse.replace(project.warehouse)
        return context

    async def answer(project, question, history, choice, *args, **kwargs):
        with sched_wiki.warehouse(project) as con:
            seen.extend(row[0] for row in con.execute("SELECT path FROM docs.files ORDER BY path").fetchall())
        return agent.Answer(text="확인한 요약", backend=choice.backend, model="m")

    monkeypatch.setattr(sched_answer, "context", swap_after_check)
    monkeypatch.setattr(backends, "ask_cli", answer)
    try:
        [record] = run(c, job)["runs"]
        assert record["result"] == "ok" and record["chat_id"], record
        assert seen == ["glossary.md", "guide.md"]
        assert hub.sync["running"] and hub.readers == 0
    finally:
        hub.sync["running"] = False


@pytest.mark.parametrize("stop", [True, False])
def test_a_brief_swap_wait_allows_cancellation_or_a_new_revision(project, fake, engine, stop):
    job = sched.add(project, definition())
    hub = engine.ctx.hub
    mark_sync(hub)
    hub.sync["swapping"] = True

    async def go():
        rid = engine.start("shop", job["id"], "manual")
        entry = engine.entries["shop", job["id"]]
        await asyncio.sleep(.05)
        assert entry.waiting_for and not entry.executing and not fake.calls
        assert not hub.readers
        if stop:
            await engine.stop("shop", job["id"])
        else:
            hub.sync["swapping"] = False
            await asyncio.wait_for(entry.task, 30)
        return sched.run_of(project, job["id"], rid)

    result = asyncio.run(go())
    assert result["result"] == ("stopped" if stop else "ok")
    assert bool(fake.calls) != stop
    assert hub.sync["running"] and not hub.readers


def test_fallback_reader_can_finish_while_publication_waits_for_it(c, monkeypatch):
    from askdb import read_snapshot

    job = create(c, inputs={"sources": ["shop"]})
    hub = c.app.state.hubs["shop"]
    mark_sync(hub)
    original = sched_answer.context

    def no_link(project):
        raise OSError("test volume cannot link or copy")

    def request_swap(*args):
        result = original(*args)
        assert hub.readers == 1
        hub.sync["swapping"] = True
        return result

    async def answer(project, question, history, choice, *args, **kwargs):
        assert hub.sync["swapping"] and hub.readers == 1
        return agent.Answer(text="확인한 요약", backend=choice.backend, model="m")

    monkeypatch.setattr(read_snapshot, "_retain", no_link)
    monkeypatch.setattr(sched_answer, "context", request_swap)
    monkeypatch.setattr(backends, "ask_cli", answer)
    try:
        [record] = run(c, job)["runs"]
        assert record["result"] == "ok" and record["chat_id"], record
        assert hub.sync["swapping"] and hub.readers == 0
    finally:
        hub.sync.update(running=False, swapping=False)


def test_publishing_new_permissions_cannot_authorize_an_old_copy(project, fake, engine, monkeypatch, tmp_path):
    from contextlib import asynccontextmanager
    from askdb import model, read_snapshot

    job = sched.add(project, definition())
    other = make_project(tmp_path / "other", documents={"later.md": "새 폴더"}, shop=False)
    sources.remove(project, "shop")
    sources.add(project, str(tmp_path / "other" / "data"), "shop")
    original = read_snapshot.use

    @asynccontextmanager
    async def publish_after_copy(project, hub):
        async with original(project, hub) as pinned:
            other.warehouse.replace(project.warehouse)
            model.pinned_done(project, {})
            yield pinned

    monkeypatch.setattr(read_snapshot, "use", publish_after_copy)
    result = during(engine, job)
    assert result["result"] == "failed" and not fake.calls
