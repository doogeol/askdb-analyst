"""Guided review and bounded parallel work, with an offline scripted connection."""
import asyncio
import collections

import pytest

from askdb import backends, connections, subwork, wiki, wiki_build, wiki_guide, wiki_outline
from askdb import wiki_guide_check as checks
from test_wiki import API, CHOICE, READY, client, make_project, post, until
from test_wiki_guided_build import DOCS, build, project, quick, scripted, setup  # noqa: F401

CHECK = API + "/guide/check"


def job(c):
    result = until(lambda: (view := c.get(CHECK + "?progress=1").json()).get("job")
                   and not view["job"]["running"] and view)
    assert not result["job"]["error"], result["job"]
    return result


def connect(monkeypatch):
    monkeypatch.setattr(connections, "current_for", lambda role: ({}, CHOICE, READY))


def test_parallel_same_files_one_budget_no_session(tmp_path, scripted, monkeypatch):
    first = make_project(tmp_path / "single", DOCS, shop=False)
    second = make_project(tmp_path / "parallel", DOCS, shop=False)
    setup(first)
    setup(second)
    monkeypatch.setattr(subwork, "workers", lambda **kw: 1)
    serial = build(first)
    live, peak = collections.Counter(), collections.Counter()

    async def held(choice, prompt, root):
        stage = "read" if "[자료 " in prompt else "write"
        live[stage] += 1
        peak[stage] = max(live[stage], peak[stage])
        await asyncio.sleep(0.01)
        live[stage] -= 1
        return await scripted(choice, prompt, root)

    monkeypatch.setattr(subwork, "workers", lambda **kw: 2)
    monkeypatch.setattr(subwork, "session_for", lambda *args: pytest.fail("build reused a session"))
    monkeypatch.setattr(backends, "complete", held)
    limited = make_project(tmp_path / "limited", DOCS, shop=False)
    setup(limited)
    stopped = build(limited, max_calls=1)
    assert stopped["calls"] == 1 and stopped["stopped"] == "calls"
    finished = build(second)
    assert serial["calls"] == finished["calls"]
    assert peak["read"] == peak["write"] == 2 and not any(live.values())
    assert {p.rel: p.raw for p in wiki.pages(first)} == {p.rel: p.raw for p in wiki.pages(second)}


def test_check_during_sync_allows_review_but_protects_original_pages(project, scripted, monkeypatch):
    setup(project)
    build(project)
    connect(monkeypatch)
    scripted.review = ["근거: 통과\n가이드: 문제\n- R2: 어려운 말"]
    path = "rules/환불_기간.md"
    with client(project.root.parent) as c:
        c.get(CHECK)
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        try:
            assert post(c, CHECK, {"model": True, "pages": [path]}).status_code == 202
            checked = job(c)
            assert checked["job"]["result"]["calls"] == 1 and hub.sync["running"]
            item = next(r for r in checked["rows"] if r["path"] == path)
            reply = post(c, API + "/pages/" + path, {"sha": item["sha"], "action": "exempt"})
            assert reply.status_code == 409 and reply.json()["code"] == "sync"
        finally:
            hub.sync["running"] = False


def test_check_versions_budget_and_cached_model(project, scripted, monkeypatch):
    setup(project)
    build(project)
    connect(monkeypatch)
    before = {p.rel: p.raw for p in wiki.pages(project)}
    path = "rules/환불_기간.md"
    scripted.prompts.clear()
    scripted.review = ["근거: 통과\n가이드: 문제\n- R2: 어려운 말"]
    with client(project.root.parent) as c:
        local = c.get(CHECK).json()
        assert local["counts"]["pages"] >= 2
        assert post(c, CHECK, {"model": False}).status_code == 202
        job(c)
        assert not scripted.prompts
        request = {"model": True, "pages": [path], "max_calls": 1}
        assert post(c, CHECK, request).status_code == 202
        checked = job(c)
        item = next(r for r in checked["rows"] if r["path"] == path)
        assert "R2" in item["flags"] and item["sentences"]["R2"] == "어려운 말"
        assert post(c, CHECK, request).status_code == 202
        assert job(c)["job"]["result"]["calls"] == 0 and len(scripted.prompts) == 1
        assert post(c, CHECK, {"model": True, "max_calls": 101}).status_code == 400
        assert post(c, CHECK, {"pages": ["../x.md"]}).status_code == 400
        url = API + "/pages/" + path
        assert post(c, url, {"sha": "0" * 64, "action": "exempt"}).status_code == 409
        assert post(c, url, {"sha": item["sha"], "action": "exempt"}).status_code == 200
        exempt = next(r for r in c.get(CHECK).json()["rows"] if r["path"] == path)
        assert exempt["exempt"] and not exempt["flags"]
        assert post(c, url, {"sha": item["sha"], "action": "include"}).status_code == 200
        assert post(c, url, {"sha": item["sha"], "action": "remove_outline"}).status_code == 200
        assert not any(i["title"] == item["title"] for i in wiki_guide.load_outline(project)["items"])
    assert before == {p.rel: p.raw for p in wiki.pages(project)}


@pytest.mark.parametrize("state", ["draft", "reviewed", "edited"])
def test_conform_edited_or_approved_waits(project, state, scripted, monkeypatch):
    setup(project)
    build(project)
    connect(monkeypatch)
    path = "rules/환불_기간.md"
    if state == "reviewed":
        wiki.act(project, path, None, "review", None)
    elif state == "edited":
        file = project.wiki / path
        file.write_text(file.read_text(encoding="utf-8") + "\n직접 쓴 메모\n", encoding="utf-8")
    old = wiki.find(project, path)
    scripted.writer = lambda title, names, count, prompt: "\n".join(f"## {n}\n바꾼 설명입니다 [1]." for n in names)
    with client(project.root.parent) as c:
        answer = post(c, API + "/pages/" + path, {"sha": wiki.sha(old.raw), "action": "conform"})
        assert answer.status_code == 202, answer.text
        done = job(c)["job"]["result"]
        assert done["proposed"] == (state != "draft")
    if state != "draft":
        assert wiki.find(project, path).raw == old.raw
        assert "바꾼 설명" in wiki.load_pending(project)[path]["block"]
    else:
        assert "바꾼 설명" in wiki.find(project, path).block


def test_drift_strictly_over_thirty_percent(project):
    guide, outline = setup(project)
    data = wiki_build.gather(project)
    wiki_outline.store_basis(project, data, guide)
    for unmatched in (3, 4):
        wiki.write_json(wiki_outline.guide_folder(project) / "coverage.json", {
            "guide": guide["version"], "outline": outline["version"], "unmatched": unmatched, "total": 10})
        drift = wiki_outline.drift(project, data, guide, outline)
        assert drift["warn"] == (unmatched > 3)


def test_cancel_ignores_another_job_id(project, scripted, monkeypatch):
    setup(project)
    build(project)
    connect(monkeypatch)
    calls = []

    async def held(*args):
        calls.append(True)
        await asyncio.sleep(8)

    monkeypatch.setattr(backends, "complete", held)
    with client(project.root.parent) as c:
        reply = post(c, CHECK, {"model": True})
        assert reply.status_code == 202
        until(lambda: calls)
        assert post(c, CHECK, {"model": True}).status_code == 409
        assert not post(c, CHECK + "/cancel", {"id": "unrelated"}).json()["cancelled"]
        assert post(c, CHECK + "/cancel", reply.json()).json()["cancelled"]
        assert not c.get(CHECK).json()["job"]["running"]
        assert len(calls) == 1
