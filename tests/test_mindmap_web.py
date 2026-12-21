"""Mind map routes and jobs (design mindmap §4, §6.1) through the test client; the model is scripted."""
import json
import re

import pytest

from askdb import backends, mindmap as m, mindmap_ai as ai, wiki, wiki_history
from askdb.db import run_query
from test_mindmap_ai import NOTE, add, fake, reply  # noqa: F401
from test_wiki import CHOICE, HEADERS, READY, client, post, project, quick, until  # noqa: F401

B = "/api/projects/shop/mindmap"


def put(c, path, data):
    return c.put(path, json=data, headers=HEADERS)


def done(c, jid, **want):
    state = until(lambda: (d := c.get(f"{B}/jobs/{jid}").json())["running"] is False and d)
    for key, value in want.items():
        assert state[key] == value, (key, state)
    return state


def start(c, body, status=202):
    got = post(c, B + "/jobs", body)
    assert got.status_code == status, got.text
    return got.json()["id"] if status == 202 else got.json()


def note_body(project, rel):
    return wiki.held_body(wiki.find(project, rel))


def test_a_build_ends_with_a_new_draft_note(project, fake):
    page = add(project, "영업 계획", NOTE)
    request = {"kind": "build", "from": {"type": "notes", "paths": [page]}}
    with client(project.root.parent) as c:
        assert c.get(B + "/jobs").json() == {"jobs": []}
        for bad in ({}, {"kind": "x"}, {"kind": "build"}, {"kind": "build", "from": {"type": "notes", "paths": []}}, {**request, "outline": "yes"},
                    {"kind": "rebuild"}, {"kind": "expand", "node": "a1"}):
            assert post(c, B + "/jobs", bad).status_code == 400, bad
        assert post(c, B + "/jobs", {"kind": "expand", "target": {"path": "x", "n": 0, "sha": "s"}, "node": "a1"}).status_code == 404
        assert post(c, B + "/jobs", {"kind": "build", "from": {"type": "notes", "paths": ["노트/없음.md"]}}).status_code == 404
        fake.hold = True
        jid = start(c, request)
        until(lambda: fake.prompts)
        running = c.get(f"{B}/jobs/{jid}").json()
        assert running["running"] and running["kind"] == "build" and running["stage"] in ("read", "map", "queued") and running["saved"] is None
        assert set(running) == {"id", "kind", "running", "stage", "progress", "started_at", "title", "from", "target", "node", "error", "code",
                                "notices", "fallback", "saved", "proposal", "counts"}
        listed = c.get("/api/jobs").json()["running"]
        assert [j for j in listed if j["kind"] == "mindmap"][0]["word"] == "마인드맵 만들기" and listed[0]["cancel"].endswith(f"/mindmap/jobs/{jid}/cancel")
        assert any(a["kind"] == "mindmap" and a["text"] == "마인드맵 만드는 중: shop" for a in c.app.state.activity())
        fake.hold = False
        state = done(c, jid, error=None, proposal=False, fallback=False, stage="done")
        assert state["saved"]["n"] == 0 and state["saved"]["path"].startswith("마인드맵/") and state["title"] == "영업 계획"
        body = note_body(project, state["saved"]["path"])
        assert "> AI가 만든 마인드맵 초안입니다 (" in body and body.count("```mindmap") == 1
        tree = m.parse(m.fences(body)[0][2])[0]
        assert tree["from"] == {"type": "notes", "paths": [page]} and [x["label"] for x in tree["root"]["children"]] == ["영업", "목표", "위험"]
        assert wiki.find(project, state["saved"]["path"]).status == "draft"
        assert [j["id"] for j in c.get(B + "/jobs").json()["jobs"]] == [jid]
        again = c.get("/api/jobs").json()
        ended = [j for j in again["recent"] if j["kind"] == "mindmap"]
        assert ended and ended[0]["result"] == "done" and ended[0]["text"] == "마인드맵을 만들었습니다. 위키에서 여세요."
        assert c.get(f"{B}/jobs/nope").status_code == 404
        assert post(c, f"{B}/jobs/{jid}/apply").status_code == 409   # nothing waits for it


def test_without_a_connection_the_titles_only_map_still_works(project, fake, monkeypatch):
    page = add(project, "영업 계획", NOTE)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, {"ready": False, "reason": "AI 연결이 없습니다."}))
    request = {"kind": "build", "from": {"type": "notes", "paths": [page]}}
    with client(project.root.parent) as c:
        refused = post(c, B + "/jobs", request)
        assert refused.status_code == 409 and refused.json()["code"] == "ai_not_ready" and refused.json()["error"] == "AI 연결이 없습니다."
        jid = start(c, {**request, "outline": True})
        state = done(c, jid, error=None, fallback=True)
        assert fake.prompts == [] and [n["code"] for n in state["notices"]] == ["fallback"]
        assert "제목과 링크로 만든 마인드맵입니다" in note_body(project, state["saved"]["path"])


def test_three_running_jobs_are_the_most_and_one_can_be_stopped(project, fake):
    page = add(project, "영업 계획", NOTE)
    request = {"kind": "build", "from": {"type": "notes", "paths": [page]}}
    with client(project.root.parent) as c:
        fake.hold = True
        first = start(c, request)
        ids = [first, start(c, request), start(c, request)]
        assert len([j for j in c.get("/api/jobs").json()["running"] if j["kind"] == "mindmap"]) == 3
        busy = post(c, B + "/jobs", request)
        assert busy.status_code == 409 and busy.json()["code"] == "busy"
        assert post(c, f"{B}/jobs/{ids[1]}/cancel").json() == {"cancelled": True}
        state = c.get(f"{B}/jobs/{ids[1]}").json()
        assert state["running"] is False and state["code"] == "stopped" and state["error"] == "중지했습니다." and state["saved"] is None
        assert post(c, f"{B}/jobs/{ids[1]}/cancel").json() == {"cancelled": False}
        start(c, request)   # a place is free again
        fake.hold = False
        for jid in (ids[0], ids[2]):
            done(c, jid, error=None)
        assert len(c.get(B + "/jobs").json()["jobs"]) == 4
        results = sorted(j["result"] for j in c.get("/api/jobs").json()["recent"] if j["kind"] == "mindmap")
        assert results.count("cancelled") == 1 and results.count("done") >= 2


def test_a_job_that_cannot_be_saved_keeps_its_map(project, fake, monkeypatch):
    page = add(project, "영업 계획", NOTE)
    request = {"kind": "build", "from": {"type": "notes", "paths": [page]}, "title": "내 지도"}
    monkeypatch.setattr(ai, "save_new", lambda *a, **k: (_ for _ in ()).throw(wiki.WikiError("저장 자리가 없습니다.")))
    with client(project.root.parent) as c:
        state = done(c, start(c, request), proposal=True, saved=None, error="저장 자리가 없습니다.")
        jid = state["id"]
        assert c.get(f"{B}/jobs/{jid}").json()["tree"]["title"] == "내 지도"
        monkeypatch.undo()
        applied = post(c, f"{B}/jobs/{jid}/apply", {"title": "저장한 제목", "folder": "내 지도 폴더"})
        assert applied.status_code == 200 and applied.json()["path"].startswith("내_지도_폴더/") and applied.json()["n"] == 0
        assert c.get(f"{B}/jobs/{jid}").json()["proposal"] is False and post(c, f"{B}/jobs/{jid}/apply").status_code == 409


def saved_map(project, page, fake_reply=None):
    tree = m.clean({"title": "계획", "from": {"type": "notes", "paths": [page]}, "root": {"label": "계획", "children": [
        {"label": "목표", "edited": True, "sources": [{"kind": "page", "path": page, "heading": "목표"}]},
        {"label": "내가 쓴 것", "edited": True}, {"label": "지울 것"}]}})[0]
    return ai.save_new(project, "계획", "", tree), tree


def test_a_rebuild_keeps_a_proposal_until_it_is_applied(project, fake):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    target = {"path": saved["path"], "n": 0, "sha": saved["sha"]}
    with client(project.root.parent) as c:
        state = done(c, start(c, {"kind": "rebuild", "target": target}), proposal=True, error=None)
        assert state["target"] == {"path": saved["path"], "n": 0} and state["saved"] is None
        counts = state["counts"]
        assert counts["kept"] == 2 and counts["removed"] == 1 and counts["added"] == 2   # 목표 and 내가 쓴 것 are the person's; 지울 것 is not
        full = c.get(f"{B}/jobs/{state['id']}").json()
        assert full["tree"]["from"] == {"type": "notes", "paths": [page]} and "tree" not in c.get(B + "/jobs").json()["jobs"][0]
        assert post(c, f"{B}/jobs/{state['id']}/apply", {"mode": "merge", "sha": "0" * 64}).status_code == 409
        merged = post(c, f"{B}/jobs/{state['id']}/apply", {"mode": "merge", "sha": saved["sha"]})
        assert merged.status_code == 200, merged.text
        assert merged.json()["counts"] == counts and merged.json()["path"] == saved["path"] and merged.json()["n"] == 0
        after = m.parse(m.fences(note_body(project, saved["path"]))[0][2])[0]
        labels = [n["label"] for n, _, _ in m.walk(after)]
        assert "내가 쓴 것" in labels and "지울 것" not in labels and "목표" in labels
        assert wiki_history.versions(wiki_history.folder_of(project, saved["path"]))   # the page before is kept
        assert post(c, f"{B}/jobs/{state['id']}/apply", {"mode": "merge", "sha": merged.json()["sha"]}).status_code == 409   # done once


def test_replace_and_discard(project, fake):
    page = add(project, "영업 계획", NOTE)
    saved, _ = saved_map(project, page)
    target = {"path": saved["path"], "n": 0, "sha": saved["sha"]}
    with client(project.root.parent) as c:
        first = done(c, start(c, {"kind": "rebuild", "target": target}))["id"]
        assert post(c, f"{B}/jobs/{first}/discard").status_code == 200 and c.get(f"{B}/jobs/{first}").json()["proposal"] is False
        assert post(c, f"{B}/jobs/{first}/apply", {"mode": "replace", "sha": saved["sha"]}).status_code == 409
        second = done(c, start(c, {"kind": "rebuild", "target": target}))["id"]
        assert post(c, f"{B}/jobs/{second}/apply", {"mode": "x", "sha": saved["sha"]}).status_code == 400
        out = post(c, f"{B}/jobs/{second}/apply", {"mode": "replace", "sha": saved["sha"]}).json()
        after = m.parse(m.fences(note_body(project, saved["path"]))[0][2])[0]
        assert "내가 쓴 것" not in [n["label"] for n, _, _ in m.walk(after)] and after["removed"] == [] and out["counts"]["removed"] == 4
        third = done(c, start(c, {"kind": "rebuild", "target": {**target, "sha": out["sha"]}}))["id"]
        wiki.save_page(project, saved["path"], out["sha"], note_body(project, saved["path"]) + "\n끝\n")   # the page moves on
        assert post(c, f"{B}/jobs/{third}/apply", {"mode": "merge", "sha": out["sha"]}).json()["code"] == "conflict"
        fresh = wiki.sha(wiki.find(project, saved["path"]).raw)
        project_note = project.wiki / saved["path"]
        project_note.unlink()
        gone = post(c, f"{B}/jobs/{third}/apply", {"mode": "merge", "sha": fresh})
        assert gone.status_code == 409 and gone.json()["code"] == "gone"


def test_expand_proposes_children_and_apply_takes_the_ones_kept(project, fake):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    goal = tree["root"]["children"][0]["id"]
    target = {"path": saved["path"], "n": 0, "sha": saved["sha"]}
    with client(project.root.parent) as c:
        assert post(c, B + "/jobs", {"kind": "expand", "target": target, "node": "nope"}).status_code == 404
        state = done(c, start(c, {"kind": "expand", "target": target, "node": goal}), proposal=True, error=None)
        assert state["node"] == goal and state["counts"]["added"] == 5   # 매출 is new here
        proposal = c.get(f"{B}/jobs/{state['id']}").json()["tree"]
        added = [n for n, _, _ in m.walk(proposal) if n["added"]]
        assert [n["label"] for n in added] == ["매출", "새 가지", "지운 것", "또 새 가지", "손자"]
        keep = [n["id"] for n in proposal["root"]["children"][0]["children"] if n["label"] == "또 새 가지"]
        applied = post(c, f"{B}/jobs/{state['id']}/apply", {"sha": saved["sha"], "keep": keep})
        assert applied.status_code == 200 and applied.json()["counts"]["added"] == 2
        after = m.parse(m.fences(note_body(project, saved["path"]))[0][2])[0]
        assert [c_["label"] for c_ in after["root"]["children"][0]["children"]] == ["또 새 가지"] and after["root"]["children"][0]["children"][0]["added"]


def test_read_write_create_and_outline(project, fake):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    with client(project.root.parent) as c:
        got = c.get(B + "/note", params={"path": saved["path"], "n": 0}).json()
        assert set(got) == {"path", "n", "sha", "tree", "notices"} and got["sha"] == saved["sha"] and got["notices"] == []
        goal = got["tree"]["root"]["children"][0]
        assert goal["sources"][0]["title"] == "영업 계획" and goal["sources"][0]["found"] is True
        assert c.get(B + "/note", params={"path": saved["path"], "n": 1}).json()["error"] == "이 노트에서 마인드맵을 찾을 수 없습니다."
        for params in ({"path": "마인드맵/없음.md", "n": 0}, {"path": saved["path"], "n": "x"}, {"path": "index.md", "n": 0}, {"path": saved["path"], "n": 99}):
            assert c.get(B + "/note", params=params).status_code == 404, params
        edited = json.loads(json.dumps(got["tree"]))
        edited["root"]["children"][1]["label"] = "고친 이름"
        edited["root"]["children"][1]["edited"] = True
        out = put(c, B + "/note", {"path": saved["path"], "n": 0, "sha": got["sha"], "tree": edited})
        assert out.status_code == 200 and out.json()["tree"]["root"]["children"][1]["label"] == "고친 이름" and out.json()["sha"] != got["sha"]
        assert "found" not in json.dumps(out.json()["tree"]) and "고친 이름" in note_body(project, saved["path"])
        stale = put(c, B + "/note", {"path": saved["path"], "n": 0, "sha": got["sha"], "tree": edited})
        assert stale.status_code == 409 and stale.json()["code"] == "conflict" and stale.json()["error"] == "그 사이 문서가 바뀌었습니다. 다시 불러오세요."
        for bad in ({"path": saved["path"], "n": 0, "sha": out.json()["sha"]}, {"path": saved["path"], "n": 0, "sha": out.json()["sha"], "tree": {"root": {}}},
                    {"path": saved["path"], "n": 5, "sha": out.json()["sha"], "tree": edited}):
            assert put(c, B + "/note", bad).status_code in (400, 404), bad
        assert wiki_history.versions(wiki_history.folder_of(project, saved["path"]))   # the version before is kept
        made = post(c, B + "/note", {"title": "답에서", "tree": edited})
        assert made.status_code == 201 and made.json()["path"].startswith("마인드맵/") and made.json()["title"] == "답에서 마인드맵"
        from_text = post(c, B + "/note", {"title": "글에서", "folder": "다른 곳", "source": "- 하나\n  - 둘\n"})
        assert from_text.status_code == 201 and from_text.json()["path"].startswith("다른_곳/")
        assert "AI가 만든" not in note_body(project, from_text.json()["path"])
        assert post(c, B + "/note", {"title": "x", "source": "그냥 글"}).status_code == 400
        goal_id = edited["root"]["children"][0]["id"]
        note = post(c, B + "/outline", {"path": saved["path"], "n": 0, "node": goal_id})
        assert note.status_code == 201 and note.json()["title"] == "목표" and note.json()["path"].startswith("마인드맵/")
        text = note_body(project, note.json()["path"])
        assert "## 근거\n\n- [[영업 계획#목표]]" in text
        clash = post(c, B + "/outline", {"path": saved["path"], "n": 0, "node": goal_id})
        assert clash.status_code == 409 and clash.json()["code"] == "exists" and clash.json()["path"] == note.json()["path"]
        assert post(c, B + "/outline", {"source": "- 가\n  - 나\n", "node": "zzz"}).status_code == 404
        by_source = post(c, B + "/outline", {"source": "- 뿌리\n  - 가지 ^a1\n    - 잎\n", "node": "a1", "title": "가지 노트"})
        assert by_source.status_code == 201 and by_source.json()["title"] == "가지 노트"


def test_the_summary_and_the_index(project, fake):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    found = wiki.find(project, saved["path"])
    assert wiki.summary(found, {})["mindmap"] is True and wiki.summary(wiki.find(project, page), {})["mindmap"] is False
    wiki.index(project)
    rows = run_query(project.warehouse, f"SELECT content FROM docs.chunks WHERE source = 'wiki' AND path = '{saved['path']}'", max_rows=50)["rows"]
    joined = "\n".join(r[0] for r in rows)
    assert "마인드맵: 계획" in joined and "내가 쓴 것" not in joined and "지울 것" not in joined and "mindmap" not in joined
    assert "내가 쓴 것" in (project.wiki / saved["path"]).read_text(encoding="utf-8")   # the file keeps it


AI = "/api/projects/shop/ai"


def test_a_map_build_is_in_the_list_of_ai_jobs_and_is_saved_the_way_an_ai_note_is(project, fake, monkeypatch):
    """One list for the status bar and the busy marks (aijobs), one save for every new AI note (journal first)."""
    from askdb import aijobs
    page = add(project, "영업 계획", NOTE)
    order = []
    real_put, real_write = aijobs.journal_put, aijobs.write_note
    monkeypatch.setattr(aijobs, "journal_put", lambda *a, **k: (order.append("journal"), real_put(*a, **k))[1])
    monkeypatch.setattr(aijobs, "write_note", lambda *a, **k: (order.append("page"), real_write(*a, **k))[1])
    with client(project.root.parent) as c:
        fake.hold = True
        jid = start(c, {"kind": "build", "from": {"type": "notes", "paths": [page]}, "autopilot": True})
        until(lambda: fake.prompts)
        job = next(j for j in c.get(AI + "/jobs").json()["jobs"] if j["id"] == jid)
        assert job["kind"] == "mindmap" and job["running"] is True and job["autopilot"] is True
        assert [j for j in c.get("/api/jobs").json()["running"] if j["kind"] == "mindmap"].__len__() == 1   # listed once
        fake.hold = False
        state = done(c, jid, error=None)
        job = next(j for j in c.get(AI + "/jobs").json()["jobs"] if j["id"] == jid)
        assert job["running"] is False and job["result"]["saved"]["path"] == state["saved"]["path"]
        assert any("알아서" in line or "새 문서" in line for line in job["result"]["log"]) and job["result"]["made"]["path"] == state["saved"]["path"]
        assert order[:2] == ["journal", "page"]
        assert wiki.find(project, state["saved"]["path"]).meta.get("ai_created") == jid
        assert not aijobs.journal_all(project)   # the record goes once the page is there
        assert post(c, f"{AI}/jobs/{jid}/cancel").json() == {"cancelled": False}   # seen: the job leaves the list
        assert all(j["id"] != jid for j in c.get(AI + "/jobs").json()["jobs"])
