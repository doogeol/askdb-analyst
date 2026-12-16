"""Fixes from the security review of 0.8.9: 딥리서치 in a 일반 대화, what only this PC may start or set, the
research-wide web budget with parallel sub-questions, values of the data in research searches, the wiki
destination of sync_wiki and masks that the repeat repair must not shorten."""
from __future__ import annotations

import asyncio
import collections

import pytest
from starlette.testclient import TestClient

from askdb import backends, htmlapp, koguard, live, repo_git, research, research_live, web, wiki
from test_research import Fake, default_sub
from test_research_web import API, c, fake, new_chat, project, send, until  # noqa: F401 (fixtures)
from test_security_085 import LAN, PORT, TOKEN, enter, gate
from test_sync_wiki import git, source, sync, wiki_clone

SITE = {"name": "식당", "type": "site", "url": "https://x.example/", "live": True, "live_agreed": "2026-12-01"}


def test_research_in_a_chat_turned_plain_is_refused_before_anything_changes(c, fake, project):
    cid = new_chat(c)
    rid = send(c, "POST", f"{API}/research", {"chat": cid, "question": "환불 정책은?"}).json()["research"]["id"]
    until(c, rid, {"waiting_plan"})
    assert send(c, "PATCH", f"{API}/chats/{cid}", {"mode": "plain"}).status_code == 200
    before = research.Store(project, rid).state()
    for path, body in (("clarify", {"skip": True}), ("approve", {}), ("continue", {}), ("questions/q1/redo", {})):
        reply = send(c, "POST", f"{API}/research/{rid}/{path}", body)
        assert reply.status_code == 409 and reply.json()["code"] == "plain_chat", (path, reply.text)
    assert research.Store(project, rid).state() == before


def test_another_pc_may_not_start_research_or_change_caps_or_the_automatic_mode(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=(lan := gate()))
    base = "/api/projects/shop"
    refused = [("POST", f"{base}/research"), ("PUT", "/api/research/settings")] + [
        ("POST", f"{base}/research/r1/{tail}") for tail in ("clarify", "approve", "continue", "questions/q1/redo")]
    with TestClient(app, base_url=LAN) as other:
        enter(other)
        for method, path in refused:
            reply = other.request(method, path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
        assert other.get("/api/research/settings").status_code == 200
        for path in (f"{base}/research/r1/stop", f"{base}/research/mode"):  # stopping stays open
            reply = other.request("PUT" if path.endswith("mode") else "POST", path, json={}, headers={"Origin": LAN})
            assert reply.json().get("code") != "from_here_only", path
    local = f"http://127.0.0.1:{PORT}"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=local) as here:
        here.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, path in refused:
            reply = here.request(method, path, json={}, headers={"Origin": local})
            assert reply.json().get("code") != "from_here_only", (method, path)


def test_only_this_pc_sets_the_auto_organize_mode(tmp_path):
    from askdb.config import Project

    Project(tmp_path / "ws" / "shop").init()
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=(lan := gate()))
    path, change = "/api/projects/shop/autoorg/settings", {"trees": {"chats": {"mode": "auto"}}}
    with TestClient(app, base_url=LAN) as other:
        enter(other)
        reply = other.patch(path, json=change, headers={"Origin": LAN})
        assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", reply.text
        assert other.patch(path, json={"min_unfiled": 5}, headers={"Origin": LAN}).status_code == 200
    local = f"http://127.0.0.1:{PORT}"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=local) as here:
        here.cookies.set(f"askdb_{PORT}", TOKEN)
        assert here.patch(path, json=change, headers={"Origin": local}).status_code == 200


class Reading(Fake):
    """Every sub-question reads as many pages as its share lets it, while the others read too."""

    pages = 0

    async def run(self, purpose, **kwargs):
        if not kwargs.get("tools"):
            return await super().run(purpose, **kwargs)
        _, share, _ = live.RESEARCH.get()
        take = min(share, 20) if kwargs["live"] else 0
        await asyncio.sleep(0.05)
        self.pages += take
        reply = default_sub(kwargs["prompt"], kwargs["live"], 1)
        reply.web = [{"kind": "page", "state": "ok", "url": f"https://x.example/{n}", "title": "쪽"}
                     for n in range(take)]
        return reply


def test_parallel_sub_questions_never_read_past_the_research_cap(project):
    research.save_settings({"used": True, "web_pages": 7, "concurrency": 4, "max_rounds": 1})
    models = Reading(plan=[f"하위 질문 {i}" for i in range(1, 7)])
    made = research.new_store(project, None, "환불 정책은?")
    asyncio.run(research.Engine(project, made.id, models=models, live_names=["식당"], approve=True,
                                skip_clarify=True).run())
    assert 0 < models.pages <= 7
    assert made.state()["web"]["pages"] <= 7


def test_the_reader_of_a_sub_question_stops_at_its_share(project):
    reader = live.Reader(project, ["식당"], sources=[SITE], pages=1, requests=5)
    site = reader.sites["식당"]
    reader._reserve(site, "https://x.example/a")
    with pytest.raises(live.Refused):
        reader._reserve(site, "https://x.example/b")


def test_a_research_search_refuses_values_an_earlier_sub_question_queried(project):
    made = research.new_store(project, None, "큰 거래처는?")
    made.save_plan({"questions": [{"id": "q1", "text": "거래처", "scopes": ["sql"], "status": "done"}]})
    made.save_finding("q1", {"qid": "q1", "sql": "SELECT name FROM customers",
                             "result": {"columns": ["name"], "rows": [["가나상사"], ["다라물산"]]}})
    source_ = {**SITE, "search": "https://x.example/find?q={query}"}
    reader = live.Reader(project, ["식당"], sources=[source_], research=made.id)
    with pytest.raises(live.Refused) as refused:
        reader.site_search("가나상사 다라물산")
    assert "조회 결과에 있는 값" in refused.value.reason
    token = live.RESEARCH.set((made.id, 3, 4))
    allowed = live.ALLOWED.set(["식당"])
    try:
        for args in (live.mcp_args(), backends.live_args()):
            assert args[-6:] == ["--live-research", made.id, "--live-pages", "3", "--live-requests", "4"]
    finally:
        live.RESEARCH.reset(token)
        live.ALLOWED.reset(allowed)


def test_the_research_web_count_ignores_the_stored_copy():
    web_ = {}
    research_live.charge(web_, [{"kind": "find", "state": "ok"}, {"kind": "sitemap", "state": "ok"},
                                {"kind": "page", "state": "ok"}])
    assert web_ == {"pages": 1, "requests": 2}


def test_sync_wiki_refuses_a_repository_that_is_not_a_wiki(tmp_path):
    tool = sync
    src = source(tmp_path / "src", {"Home.md": "# Home\n"})
    other = wiki_clone(tmp_path / "other", {"README.md": "# 코드 저장소\n"})
    with pytest.raises(tool.Refused) as refused:
        tool.run(other, src, dry_run=False)
    assert refused.value.code == tool.NOT_A_REPO and (other / "README.md").is_file()
    git(other, "remote", "add", "origin", "https://github.com/o/r.wiki.git")
    assert tool.run(other, src, dry_run=False) == tool.OK and not (other / "README.md").exists()


def test_the_repeat_repair_never_shortens_a_mask():
    assert (wiki.MASK, htmlapp.HIDDEN, repo_git.MASKED) == koguard._MASKS
    for text in ("번호는 XXXXXXXXXXXXXXXX 입니다", "xxxxxxxxxxxx", "XXXX " * 8 + "끝", "(가린 값) " * 8 + "끝",
                 "[REDACTED] " * 8 + "끝", "담당: (이메일 가림)\n" * 4):
        assert not list(koguard._repeats(text)), text
        counter = collections.Counter()
        assert koguard._collapse_repeats(text, counter) == text
    assert list(koguard._repeats("네 " * 8))
