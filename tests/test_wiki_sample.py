"""The trial build and the retrofit (design wiki guide §4.5, §4.7, §9.1 Sample and Retrofit). No real model:
`backends.complete` is the scripted one of the guided build's tests."""
import asyncio
import contextlib
import json
import time

import pytest
from starlette.testclient import TestClient

from askdb import backends, web, wiki, wiki_build, wiki_guide, wiki_outline, wiki_sample
from test_wiki import READY, CHOICE, files, make_project
from test_wiki_guided_build import (DOCS, ITEMS, SUBJECT, GModel, build, mkguide, put_guide, put_outline, quick,  # noqa: F401
                                    setup, unguided)

PORT, TOKEN = 8765, "tok"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/wiki"
BOTH = ["shop/a.md", "shop/b.md"]
HINTED = [{**ITEMS[0], "hints": BOTH}, {**ITEMS[1], "hints": BOTH}]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    return make_project(tmp_path, DOCS, shop=False)


@pytest.fixture
def scripted(monkeypatch):
    fake = GModel()
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *args: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    return fake


@contextlib.contextmanager
def client(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, method, path, data=None):
    return c.request(method, API + path, json=data if data is not None else {}, headers={"Origin": BASE})


def until(found):
    for _ in range(600):
        value = found()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timeout")


def settled(c):
    return until(lambda: (j := c.get(API + "/guide").json()["jobs"]["sample"]) and not j["running"] and j)


def sampled(project, scripted, items=None):
    """run_sample directly, with the scripted model."""
    guide = wiki_guide.load(project)
    outline = wiki_guide.load_outline(project, guide)

    async def run():
        with wiki_build.empty_project() as root:
            async def call(prompt):
                return await backends.complete(CHOICE, prompt, root)
            return await wiki_sample.run_sample(project, CHOICE, guide, outline, items, lambda *a: None, call)
    return asyncio.run(run())


def written(project):
    return {k: v for k, v in files(project).items() if not k.startswith(".guide/")}


# --- the pick -----------------------------------------------------------------------------------

def item(number, form="rule", must=False, hints=(), doc=None, kind="rule"):
    return {"id": f"o{number:02}", "kind": kind, "form": form, "title": f"항목 {number}", "aliases": [], "about": "",
            "must": must, "hints": list(hints), "page": None, "doc": doc}


DATA = {"documents": {("shop", name): {} for name in ("a.md", "b.md", "c.md", "d.md")}, "tables": []}


def test_pick_is_deterministic_and_follows_the_rules():
    items = [item(1, "rule", hints=["shop/a.md"]), item(2, "definition", hints=["shop/a.md", "shop/b.md", "shop/c.md"], kind="term"),
             item(3, "rule", must=True), item(4, "definition", hints=["shop/a.md"], kind="term"),
             item(5, "plain", hints=["shop/a.md", "shop/gone.md"], kind="topic")]
    outline = {"items": items}
    first = wiki_sample.pick({}, outline, DATA)
    # 꼭 필요 (o03, rule) first; then the most hinted documents (o02, definition); o01 and o04 repeat a form, so the
    # new form 'plain' (o05) comes before them
    assert first == ["o03", "o02", "o05"]
    assert wiki_sample.pick({}, outline, DATA) == first == wiki_sample.pick({}, {"items": list(items)}, DATA)
    assert wiki_sample.pick({}, outline, DATA, 1) == ["o03"]
    assert wiki_sample.pick({}, outline, DATA, 9) == ["o03", "o02", "o05", "o01", "o04"]
    assert wiki_sample.pick({}, None, DATA) == [] and wiki_sample.pick({}, {"items": []}, DATA) == []


def test_pick_ties_go_by_place_then_id_and_group_by_document_counts_its_document():
    same = [item(n, "rule") for n in (7, 3, 5, 1)]
    assert wiki_sample.pick({}, {"items": same}, DATA, 3) == ["o07", "o03", "o05"]  # no better key: the outline's own order
    doc = item(2, "digest", doc={"source": "shop", "path": "a.md"}, kind="topic")
    assert wiki_sample.pick({}, {"items": [item(1, "rule"), doc]}, DATA, 1) == ["o02"]  # its own document is a hint


# --- the sample ---------------------------------------------------------------------------------

def test_a_sample_writes_nothing_under_wiki_and_keeps_three_pages_in_the_cache(project, scripted):
    setup(project, items=HINTED)
    before = files(project)
    result = sampled(project, scripted)
    assert files(project) == before and not (project.wiki / "terms").exists() and not (project.wiki / "rules").exists()
    assert result["pages"] == 2 and result["missing"] == 0 and result["calls"] == len(scripted.prompts) == 2 + 2 * 2
    folders = list((project.artifacts / "wiki" / "sample").iterdir())
    assert len(folders) == 1
    body = json.loads((folders[0] / "sample.json").read_text(encoding="utf-8"))
    guide = wiki_guide.load(project)
    assert body["guide_version"] == guide["version"] and body["hashes"] == wiki_guide.hashes(guide)
    assert body["outline_version"] == 1 and body["calls"] == result["calls"] and body["made_at"]
    assert [p["item"] for p in body["pages"]] == ["o01", "o02"] and body["missing"] == []
    page = body["pages"][0]
    assert page["title"] == "환불 기간" and page["form"] == "rule" and page["flags"] == [] and page["notes"] == 2
    assert page["check"] == {"grounded": True, "guide": "pass"} and page["sentences"] == {} and page["pending"] is False
    assert page["text"].startswith("# 환불 기간\n\n## ") and "## 근거\n" in page["text"] and page["documents"] == ["shop/a.md", "shop/b.md"]
    assert wiki_sample.sample_status(project, guide)["stale"] is False


def test_the_full_build_afterwards_makes_no_call_for_the_sampled_pages(project, scripted):
    setup(project, items=HINTED)
    sampled(project, scripted)
    scripted.prompts.clear()
    result = build(project)
    assert scripted.prompts == [] and result["calls"] == 0 and result["parts"]["cached"] == 2
    titles = {pg.title for pg in wiki.pages(project) if pg.kind in ("term", "rule", "topic")}
    assert titles == {"환불 기간", "교환 절차"}
    assert "에 대한" in next(pg for pg in wiki.pages(project) if pg.title == "환불 기간").path.read_text(encoding="utf-8")


def test_only_the_named_items_are_read_and_at_most_twelve_parts_each(project, scripted):
    setup(project, items=HINTED)
    sampled(project, scripted, ["o02"])
    body = wiki_sample.latest(project)
    assert [p["item"] for p in body["pages"]] == ["o02"] and len(scripted.reads()) == 2  # both documents of the hint
    many = {"documents": {("shop", "a.md"): {"parts": [{"text": f"용어 환불 기간 {n}", "key": str(n)} for n in range(20)]}}}
    taken = wiki_sample.item_parts(item(1, hints=["shop/a.md"]), many, {"documents": {("shop", "a.md"): {}}}, {"shop"})
    assert len(taken) == wiki_sample.MOST_PARTS == 12


def test_an_item_without_notes_is_listed_as_missing(project, scripted):
    setup(project, items=[*HINTED, {"kind": "term", "title": "없는 말", "form": "definition"}])
    sampled(project, scripted, ["o01", "o03"])
    body = wiki_sample.latest(project)
    assert [p["item"] for p in body["pages"]] == ["o01"] and body["missing"] == [{"item": "o03", "title": "없는 말"}]


def test_a_changed_write_facet_makes_the_sample_stale_but_a_name_does_not(project, scripted):
    guide, _ = setup(project, items=HINTED)
    sampled(project, scripted)
    guide = {**guide, "name": "다른 이름"}
    renamed = put_guide(project, guide)
    assert wiki_sample.sample_status(project, renamed)["stale"] is False
    changed = put_guide(project, {**renamed, "character": {**renamed["character"], "tone": "polite"}})
    status = wiki_sample.sample_status(project, changed)
    assert status["stale"] is True and status["guide_version"] == renamed["version"] < changed["version"]
    assert wiki_sample.sample_status(project, None) is None


# --- quick changes ------------------------------------------------------------------------------

def test_quick_changes_move_one_knob_one_step():
    guide = mkguide()
    guide["character"].update(length="normal", tone="plain", evidence="normal", quote_chars=120)
    change = wiki_sample.quick_change
    assert change(guide, "shorter")["character"]["length"] == "short" and guide["character"]["length"] == "normal"
    assert change(change(guide, "longer"), "longer")["character"]["length"] == "long"
    assert change(change(guide, "shorter"), "shorter")["character"]["length"] == "short"
    assert change({**guide, "audience": "staff"}, "easier")["audience"] == "newcomer"
    assert change({**guide, "audience": "staff"}, "expert")["audience"] == "analyst"
    assert change({**guide, "audience": "analyst"}, "expert")["audience"] == "analyst"
    assert change({**guide, "audience": "executive"}, "easier")["audience"] == "newcomer"
    assert change({**guide, "audience": "support"}, "expert")["audience"] == "analyst"
    for tone in ("polite", "plain", "brief"):
        assert change(guide, tone)["character"]["tone"] == tone
    strict = change(guide, "stricter")["character"]
    assert strict["evidence"] == "strict" and strict["quote_chars"] == 180
    assert change({**guide, "character": {**guide["character"], "quote_chars": 290}}, "stricter")["character"]["quote_chars"] == 300
    with pytest.raises(wiki_sample.SampleError):
        change(guide, "louder")


def test_a_quick_change_asks_for_writing_and_checking_only(project, scripted):
    guide, _ = setup(project, items=HINTED)
    sampled(project, scripted)
    scripted.prompts.clear()
    saved = put_guide(project, wiki_sample.quick_change(guide, "polite"))
    assert saved["version"] == guide["version"] + 1
    sampled(project, scripted, wiki_sample.latest(project)["items"])
    assert scripted.reads() == [] and len(scripted.composes()) == 2 and len(scripted.verifies()) == 2
    assert all("존댓말" in p for p in scripted.composes())
    assert not (project.wiki / "rules").exists()


# --- the routes ---------------------------------------------------------------------------------

def test_the_sample_job_and_its_refusals(project, scripted, monkeypatch):
    with client(project) as c:
        assert send(c, "POST", "/sample").json()["code"] == "guide_required"
        setup(project, type_="onboarding", items=None)
        assert send(c, "POST", "/sample").json()["code"] == "outline_required"
        guide = wiki_guide.load(project)
        wiki_guide.save(project, {**guide, "type": "rules"}, guide["version"])
        assert send(c, "POST", "/sample").json()["code"] == "no_outline"
        saved = wiki_guide.load(project)
        put_outline(project, saved, HINTED)
        assert send(c, "POST", "/sample", {"items": "o01"}).status_code == 400
        assert send(c, "POST", "/sample", {"items": ["o99"]}).json()["code"] == "bad_item"
        monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, {"ready": False, "reason": "AI 연결이 없습니다."}))
        down = send(c, "POST", "/sample")
        assert down.status_code == 409 and down.json()["code"] == "ai_not_ready" and scripted.prompts == []
        monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
        assert c.get(API + "/guide").json()["sample"] is None and c.get(API + "/guide").json()["jobs"]["sample"] is None
        before = files(project)
        started = send(c, "POST", "/sample", {"items": ["o01"]})
        assert started.status_code == 202
        job = settled(c)
        assert job["id"] == started.json()["id"] and job["error"] is None and job["title"] == "시험 빌드"
        assert job["target"] == "guide:sample" and job["kind"] == "wiki_guide" and job["result"]["pages"] == 1
        shown = c.get(API + "/guide").json()
        assert [p["item"] for p in shown["sample"]["pages"]] == ["o01"] and shown["sample"]["stale"] is False
        assert shown["jobs"]["sample"]["id"] == started.json()["id"]
        assert {k: v for k, v in files(project).items() if not k.startswith(".guide/")} == {
            k: v for k, v in before.items() if not k.startswith(".guide/")}


def test_sample_during_sync_never_changes_the_guide_or_pages(project, scripted):
    setup(project, items=HINTED)
    before = files(project)
    with client(project) as c:
        c.get(API + "/guide")
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        try:
            assert send(c, "POST", "/sample", {"items": ["o01"]}).status_code == 202
            assert settled(c)["result"]["pages"] == 1
            assert send(c, "POST", "/sample/quick", {"change": "shorter", "base_version": 1}).status_code == 409
            assert files(project) == before and hub.sync["running"]
        finally:
            hub.sync["running"] = False


def test_a_second_sample_while_one_runs_is_refused(project, scripted, monkeypatch):
    setup(project, items=HINTED)
    gate = {"open": False}
    inner = scripted

    async def held(choice, prompt, root):
        while not gate["open"]:
            await asyncio.sleep(0.01)
        return await inner(choice, prompt, root)
    monkeypatch.setattr(backends, "complete", held)
    with client(project) as c:
        first = send(c, "POST", "/sample")
        assert first.status_code == 202
        second = send(c, "POST", "/sample")
        assert second.status_code == 409 and second.json()["code"] == "busy" and second.json()["job"] == first.json()["id"]
        gate["open"] = True
        settled(c)
        assert send(c, "POST", "/sample").status_code == 202
        settled(c)


def test_the_quick_route_saves_a_version_and_runs_the_sample_again(project, scripted):
    guide, _ = setup(project, items=HINTED)
    with client(project) as c:
        send(c, "POST", "/sample")
        settled(c)
        scripted.prompts.clear()
        assert send(c, "POST", "/sample/quick", {"change": "louder", "base_version": guide["version"]}).status_code == 400
        assert send(c, "POST", "/sample/quick", {"change": "polite"}).status_code == 400
        stale = send(c, "POST", "/sample/quick", {"change": "polite", "base_version": guide["version"] + 5})
        assert stale.status_code == 409 and stale.json()["code"] == "stale" and scripted.prompts == []
        shown = c.get(API + "/guide").json()["sample"]
        done = send(c, "POST", "/sample/quick", {"change": "polite", "base_version": guide["version"]})
        assert done.status_code == 200 and done.json()["version"] == guide["version"] + 1
        assert done.json()["guide"]["character"]["tone"] == "polite" and done.json()["id"]
        job = settled(c)
        assert job["id"] == done.json()["id"] and job["error"] is None
        assert scripted.reads() == [] and len(scripted.composes()) == 2 and len(scripted.verifies()) == 2  # no reading call
        now = c.get(API + "/guide").json()
        assert now["version"] == guide["version"] + 1 and now["sample"]["stale"] is False
        assert now["sample"]["guide_version"] == guide["version"] + 1 and now["sample"]["made_at"] >= shown["made_at"]
        assert "존댓말" in now["sample"]["pages"][0]["text"]


# --- the retrofit -------------------------------------------------------------------------------

def test_the_card_for_a_wiki_without_a_guide(project, scripted):
    with client(project) as c:
        assert c.get(API + "/guide").json()["retrofit"] == {"card": False, "pages": 0}
        unguided(project)
        assert c.get(API + "/guide").json()["retrofit"] == {"card": True, "pages": 2}
        sent = send(c, "POST", "/guide/card", {"dismiss": True})
        assert sent.status_code == 200 and sent.json()["retrofit"] == {"card": False, "pages": 2}
        assert c.get(API + "/guide").json()["retrofit"] == {"card": False, "pages": 2}
        assert (project.local / "wiki-guide.json").is_file()
        assert send(c, "POST", "/guide/card", {}).status_code == 400
        assert send(c, "POST", "/guide/card", {"dismiss": False}).status_code == 400


def test_the_card_is_not_shown_when_there_is_a_guide(project, scripted):
    unguided(project)
    with client(project) as c:
        assert c.get(API + "/guide").json()["retrofit"]["card"] is True
        put_guide(project, mkguide())
        assert c.get(API + "/guide").json()["retrofit"] == {"card": False, "pages": 2}


def test_saving_a_guide_and_an_outline_from_pages_rewrites_no_page(project, scripted):
    unguided(project)
    before = written(project)
    stamps = {p: p.stat().st_mtime_ns for p in project.wiki.rglob("*") if p.is_file() and ".guide" not in p.parts}
    with client(project) as c:
        guide = mkguide()
        put = send(c, "PUT", "/guide", {"guide": guide, "base_version": 0})
        assert put.status_code == 200
        made = send(c, "POST", "/outline/from-pages").json()["outline"]
        assert [i["title"] for i in made["items"]] == ["교환 절차", "환불 기간"] and all(i["page"] for i in made["items"])
        assert send(c, "PUT", "/outline", {"outline": made, "base_version": 0}).status_code == 200
        again = send(c, "PUT", "/guide", {"guide": {**put.json()["guide"], "name": "이름"}, "base_version": put.json()["version"]})
        assert again.status_code == 200
    assert written(project) == before
    assert {p: p.stat().st_mtime_ns for p in project.wiki.rglob("*") if p.is_file() and ".guide" not in p.parts} == stamps


def test_adopted_notes_let_the_first_guided_build_read_nothing(project, scripted):
    unguided(project)  # a 0.8.9 wiki: notes cached under the unguided keys
    notes = project.artifacts / "wiki" / "notes"
    old = {p.name: p.read_bytes() for p in notes.iterdir()}
    assert len(old) == 2
    guide = put_guide(project, mkguide())
    outline = put_outline(project, guide, wiki_outline.outline_from_pages(project, guide))
    data = wiki_build.gather(project, True)
    done = wiki_sample.adopt_notes(project, data, guide)
    assert done == {"copied": 2, "skipped": 0}
    assert len(list(notes.iterdir())) == 4 and set(old.values()) <= {p.read_bytes() for p in notes.iterdir()}
    assert wiki_sample.adopt_notes(project, data, guide) == {"copied": 0, "skipped": 0}  # nothing twice
    assert {p.name: p.read_bytes() for p in notes.iterdir() if p.name in old} == old  # the old files stay as they were
    scripted.prompts.clear()
    result = build(project)
    assert scripted.reads() == [] and result["parts"] == {"done": 0, "cached": 2, "failed": 0, "left": 0}
    assert result["stopped"] == "done"


def test_notes_that_do_not_exist_are_skipped_and_nothing_is_copied_for_them(project, scripted):
    guide = put_guide(project, mkguide())
    outline = put_outline(project, guide, HINTED)
    assert wiki_sample.adopt_notes(project, wiki_build.gather(project, True), guide) == {"copied": 0, "skipped": 2}
    assert not (project.artifacts / "wiki" / "notes").exists()
