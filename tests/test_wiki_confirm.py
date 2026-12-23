"""초안 모두 확정 and 바로 확정 (wiki_confirm): the build writes new AI pages confirmed, rewrites only what is still
askdb's last write, and many drafts are confirmed (and given back) in one background job."""
import time

import pytest

from askdb import wiki, wiki_confirm

from test_wiki import (API, GLOSSARY, GUIDE, HEADERS, build, change, client, old_excluded_page, page, post, project, scripted,  # noqa: F401
                       text, until)

REAL_AUTO = wiki_confirm.auto_on


@pytest.fixture
def auto(monkeypatch, drafts_as_before):
    """바로 확정 as the person set it: on unless the test turns it off."""
    state = {"on": True}
    monkeypatch.setattr(wiki_confirm, "auto_on", lambda: state["on"])
    return state


def seed(project, count, kind="term", folder=None):
    """`count` small AI drafts, written as the build writes them."""
    where = wiki.folder_for(project, kind) if folder is None else folder
    where.mkdir(parents=True, exist_ok=True)
    made = []
    for number in range(count):
        block = f"# 용어 {number}\n\n설명 {number}\n"
        meta = {"title": f"용어 {number}", "kind": kind, "status": "draft", "aliases": [], "updated": "2026-12-01",
                "built_from": f"k{number}", "auto_sha": wiki.block_sha(block),
                "sources": [{"source": "shop" if number % 2 else "erp", "path": "a.md", "lines": "1-2", "sha256": "0" * 64}]}
        name = f"용어_{number}"
        wiki.write_file(where / f"{name}.md", wiki_confirm.stamped(wiki.new_page_text(meta, block)))
        made.append(f"{where.relative_to(project.wiki).as_posix()}/{name}.md")
    return made


def items(project, wanted=None):
    return [{"path": d["path"], "sha": d["sha"]} for d in wiki_confirm.drafts(project)
            if wanted is None or d["path"] in wanted]


# --- the setting -------------------------------------------------------------------------------

def test_the_setting_is_on_unless_turned_off():
    assert REAL_AUTO() is True and wiki_confirm.settings() == {"auto": True}
    assert wiki_confirm.save_settings({"auto": False}) == {"auto": False} and REAL_AUTO() is False
    assert wiki_confirm.save_settings({"auto": True}) == {"auto": True}
    with pytest.raises(ValueError):
        wiki_confirm.save_settings({"auto": "yes"})


# --- the build ---------------------------------------------------------------------------------

def test_with_it_on_a_build_writes_confirmed_pages_that_say_who_wrote_them(project, scripted, auto):
    build(project)
    built = [p for p in wiki.pages(project) if p.kind in ("term", "rule", "topic", "source")]
    assert built and all(p.status == "reviewed" for p in built)
    for p in built:
        assert p.meta["origin"] == "ai" and wiki_confirm.as_written(p) and p.owned
        assert wiki.summary(p, {})["ai"] and wiki.summary(p, {})["origin"] == "ai"
    assert not wiki_confirm.drafts(project)
    assert "· AI 초안" not in text(project, "index.md") and "· 확정" in text(project, "index.md")


def test_a_rebuild_rewrites_only_what_is_still_askdbs_last_write(project, scripted, auto):
    build(project)
    term, rule, topic = "terms/순매출.md", "rules/환불_제외.md", "topics/환불_처리.md"
    edited = text(project, term).replace("합친 설명이다", "내가 고친 설명이다")   # a person's edit in the block
    (project.wiki / term).write_text(edited, encoding="utf-8")
    memo = text(project, rule).replace("## 메모", "## 내 메모")                   # outside the block
    (project.wiki / rule).write_text(memo, encoding="utf-8")
    assert not wiki_confirm.as_written(page(project, rule))
    untouched = text(project, topic)
    change(project, "glossary.md", GLOSSARY.replace("환불 주문은", "환불한 주문은").replace("뺀 값", "제외한 값"))
    change(project, "guide.md", GUIDE.replace("7일", "14일"))
    result = build(project)
    assert text(project, term) == edited and text(project, rule) == memo        # never overwritten
    assert set(wiki.load_pending(project)) >= {term, rule} and result["pages"]["waiting"] >= 2   # 갱신 대기
    rewritten = page(project, topic)
    assert text(project, topic) != untouched and "14일" in rewritten.block
    assert rewritten.status == "reviewed" and wiki_confirm.as_written(rewritten)


def test_with_it_off_the_draft_flow_is_as_before(project, scripted, auto):
    auto["on"] = False
    build(project)
    built = [p for p in wiki.pages(project) if p.kind in ("term", "rule", "topic", "source")]
    assert built and all(p.status == "draft" and p.meta["origin"] == "ai" for p in built)
    topic = "topics/환불_처리.md"
    wiki.act(project, "topics", "환불_처리", "review", None)
    reviewed = text(project, topic)
    change(project, "guide.md", GUIDE.replace("7일", "14일"))
    build(project)
    assert text(project, topic) == reviewed and topic in wiki.load_pending(project)   # a reviewed page waits


def test_drafts_made_before_stay_drafts_when_it_is_turned_on(project, scripted, auto):
    auto["on"] = False
    build(project)
    auto["on"] = True
    change(project, "guide.md", GUIDE.replace("7일", "14일"))
    build(project)
    topic = page(project, "topics/환불_처리.md")
    assert "14일" in topic.block and topic.status == "draft"   # rewritten, still waiting for the person


# --- choosing ----------------------------------------------------------------------------------

def test_only_ai_drafts_are_listed(project, auto):
    seed(project, 3)
    seed(project, 2, kind="rule")
    old_excluded_page(project, "rules/용어_0.md")
    (project.wiki / "노트").mkdir()
    (project.wiki / "노트" / "내_글.md").write_text("---\ntitle: 내 글\nstatus: draft\n---\n# 내 글\n", encoding="utf-8")
    listed = wiki_confirm.drafts(project)
    assert sorted(d["path"] for d in listed) == ["rules/용어_1.md", "terms/용어_0.md", "terms/용어_1.md", "terms/용어_2.md"]
    first = next(d for d in listed if d["path"] == "terms/용어_1.md")
    assert first["kind"] == "term" and first["folder"] == "terms" and first["source"] == "shop"
    assert first["sha"] == wiki.sha((project.wiki / "terms/용어_1.md").read_bytes()) and first["bytes"] > 0


def test_a_scope_confirms_only_what_was_chosen(project, auto):
    seed(project, 4)
    seed(project, 3, kind="rule")
    chosen = {d["path"] for d in wiki_confirm.drafts(project) if d["kind"] == "rule"}   # 종류: 규칙
    job = wiki_confirm.start(project, items(project, chosen))
    job = wiki_confirm.run(project)
    assert job["state"] == "done" and len(job["confirmed"]) == 3 and not job["skipped"]
    statuses = {p.rel: p.status for p in wiki.pages(project) if p.kind != "index"}
    assert all(statuses[rel] == "reviewed" for rel in chosen)
    assert all(status == "draft" for rel, status in statuses.items() if rel not in chosen)
    assert "· 확정" in text(project, "index.md")


def test_pages_that_changed_meanwhile_are_skipped_and_said(project, auto):
    made = seed(project, 5)
    listed = items(project)
    (project.wiki / made[1]).write_text(text(project, made[1]).replace("설명 1", "사람이 고침"), encoding="utf-8")
    wiki.act(project, "terms", "용어_2", "review", None)                               # confirmed by hand
    (project.wiki / made[3]).unlink()
    job = wiki_confirm.start(project, listed)
    view = wiki_confirm.view(wiki_confirm.run(project))
    assert view["confirmed"] == 2 and view["skipped_count"] == 3
    reasons = {item["path"]: item["reason"] for item in view["skipped"]}
    assert reasons == {made[1]: "changed", made[2]: "changed", made[3]: "gone"}
    assert view["skipped"][0]["word"] and job["id"] == view["id"]
    assert "사람이 고침" in text(project, made[1]) and page(project, made[1]).status == "draft"


def test_a_page_that_is_no_ai_draft_is_never_confirmed(project, auto):
    (project.wiki / "노트").mkdir(parents=True)
    rel = "노트/내_글.md"
    (project.wiki / rel).write_text("---\ntitle: 내 글\nstatus: draft\n---\n# 내 글\n", encoding="utf-8")
    wiki_confirm.start(project, [{"path": rel, "sha": wiki.sha((project.wiki / rel).read_bytes())}])
    job = wiki_confirm.run(project)
    assert job["skipped"] == [[rel, "not_ai", "내 글"]] and page(project, rel).status == "draft"


def test_one_job_at_a_time_and_bad_items_are_refused(project, auto):
    seed(project, 3)
    with pytest.raises(wiki.WikiError):
        wiki_confirm.start(project, [])
    with pytest.raises(wiki.WikiError):
        wiki_confirm.start(project, [{"path": "terms/x.md", "sha": "short"}])
    wiki_confirm.start(project, items(project))
    with pytest.raises(wiki.Conflict):
        wiki_confirm.start(project, items(project))


# --- a crash, undo ------------------------------------------------------------------------------

def test_a_crash_in_the_middle_goes_on_where_it_stopped(project, auto, monkeypatch):
    made = seed(project, 7)
    wiki_confirm.start(project, items(project))
    real, writes = wiki.write_file, {"n": 0}

    def dies(path, data):
        if path.suffix == ".md":
            writes["n"] += 1
            if writes["n"] == 5:
                raise SystemExit("the app was closed")
        real(path, data)

    monkeypatch.setattr(wiki, "write_file", dies)
    wiki_confirm.step(project, 3)                               # pages 0-2 written, journal says so
    with pytest.raises(SystemExit):
        wiki_confirm.step(project, 3)                           # page 3 written, page 4's write dies
    monkeypatch.setattr(wiki, "write_file", real)
    assert wiki_confirm.load(project)["at"] == 3                # the journal was not told about page 3
    job = wiki_confirm.run(project)
    assert job["state"] == "done" and not job["skipped"]
    assert sorted(rel for rel, _ in job["confirmed"]) == sorted(made)   # each once, page 3 included
    assert all(page(project, rel).status == "reviewed" for rel in made)


def test_undo_gives_the_drafts_back_and_keeps_what_was_changed_since(project, auto):
    made = seed(project, 6)
    before = {rel: (project.wiki / rel).read_bytes() for rel in made}
    wiki_confirm.start(project, items(project))
    job = wiki_confirm.run(project)
    assert wiki_confirm.view(job)["undoable"]
    edited = text(project, made[0]).replace("설명 0", "확정 뒤에 고침")
    (project.wiki / made[0]).write_text(edited, encoding="utf-8")
    with pytest.raises(wiki.Conflict):
        wiki_confirm.start_undo(project, "someone-else")
    wiki_confirm.start_undo(project, job["id"])
    view = wiki_confirm.view(wiki_confirm.run(project))
    assert view["mode"] == "undo" and view["undone"] == 5 and view["skipped"][0]["reason"] == "edited"
    for rel in made[1:]:
        assert (project.wiki / rel).read_bytes() == before[rel]   # byte for byte the draft it was
    assert text(project, made[0]) == edited and page(project, made[0]).status == "reviewed"
    assert not view["undoable"]


def test_an_undo_that_crashed_goes_on_too(project, auto, monkeypatch):
    made = seed(project, 4)
    wiki_confirm.start(project, items(project))
    job = wiki_confirm.run(project)
    wiki_confirm.start_undo(project, job["id"])
    real, writes = wiki.write_file, {"n": 0}

    def dies(path, data):
        if path.suffix == ".md":
            writes["n"] += 1
            if writes["n"] == 2:
                real(path, data)
                raise SystemExit("closed after the write")
        real(path, data)

    monkeypatch.setattr(wiki, "write_file", dies)
    with pytest.raises(SystemExit):
        wiki_confirm.step(project, 4)
    monkeypatch.setattr(wiki, "write_file", real)
    view = wiki_confirm.view(wiki_confirm.run(project))
    assert view["undone"] == 4 and not view["skipped"]
    assert all(page(project, rel).status == "draft" for rel in made)


def test_slow_drive_yields_without_losing_the_next_page(project, auto, monkeypatch):
    seed(project, 4)
    wiki_confirm.start(project, items(project))
    monkeypatch.setattr(wiki_confirm, "HOLD_SECONDS", 0)
    for expected in range(1, 5):
        job = wiki_confirm.step(project)
        assert job["at"] == len(job["confirmed"]) == expected
    assert not wiki_confirm.running(job) and not job["skipped"]


def test_five_thousand_pages_in_short_holds(project, auto, monkeypatch):
    monkeypatch.setattr(wiki, "MAX_PAGES", 6000)
    made = seed(project, 5000)
    listed = items(project)
    assert len(listed) == 5000
    wiki_confirm.start(project, listed)
    holds, job = [], None
    while job is None or wiki_confirm.running(job):
        began = time.perf_counter()
        job = wiki_confirm.step(project)
        holds.append(time.perf_counter() - began)
    print(f"holds: chunks {len(holds)}, longest {max(holds):.3f}s, total {sum(holds):.2f}s")
    assert len(job["confirmed"]) == 5000 and not job["skipped"]
    assert max(holds[:-1]) < 3.0, holds          # one chunk under the lock; the last one also writes 목차
    assert page(project, made[-1]).status == "reviewed"


# --- the web routes ------------------------------------------------------------------------------

def test_the_routes_confirm_in_the_background_and_undo(project, auto):
    made = seed(project, 12)
    with client(project.root.parent) as c:
        listed = c.get(API + "/confirm/drafts").json()
        assert len(listed["drafts"]) == 12 and listed["job"] is None
        chosen = [{"path": d["path"], "sha": d["sha"]} for d in listed["drafts"]][:10]
        started = post(c, API + "/confirm", {"items": chosen})
        assert started.status_code == 202, started.text
        done = until(lambda: (j := c.get(API + "/confirm").json()["job"])["state"] == "done" and j)
        assert done["confirmed"] == 10 and done["undoable"]
        shown = c.get(API).json()
        assert shown["counts"]["reviewed"] == 10 and shown["counts"]["draft"] == 2
        assert post(c, API + "/confirm/undo", {"id": done["id"]}).status_code == 202
        back = until(lambda: (j := c.get(API + "/confirm").json()["job"])["state"] == "done" and j)
        assert back["undone"] == 10 and c.get(API).json()["counts"]["draft"] == 12
        assert post(c, API + "/confirm", {"items": []}).status_code == 400
        assert c.get("/api/settings/wiki/confirm").json() == {"auto": True}
        assert c.put("/api/settings/wiki/confirm", json={"auto": False}, headers=HEADERS).json() == {"auto": False}
        assert c.put("/api/settings/wiki/confirm", json={"auto": 1}, headers=HEADERS).status_code == 400
    assert all(page(project, rel).status == "draft" for rel in made)


def test_a_job_left_running_is_taken_up_again(project, auto):
    made = seed(project, 5)
    wiki_confirm.start(project, items(project))
    wiki_confirm.step(project, 2)                                   # then the app was closed
    with client(project.root.parent) as c:
        done = until(lambda: (j := c.get(API + "/confirm").json()["job"])["state"] == "done" and j)
        assert done["confirmed"] == 5
    assert all(page(project, rel).status == "reviewed" for rel in made)


# --- notes of the other AI paths (mind map, .mdx) ------------------------------------------------

def _journaled(project, ident, **more):
    from askdb import aijobs
    record = {"id": ident, "title": f"노트 {ident}", "text": "본문\n", "folder": "노트", **more}
    return aijobs.write_note(project, record)["path"]


def test_journaled_ai_notes_follow_the_setting_mind_maps_and_mdx_included(project, auto):
    """A note saved through aijobs' journaled save (AI notes, mind-map builds, 위키에 보내기) is written confirmed with
    the setting on and as a draft with it off, `.md` and `.mdx` alike; a draft of either kind is confirmed in bulk."""
    auto["on"] = True
    on = [_journaled(project, "a1"), _journaled(project, "a2", type="mdx")]
    assert [page(project, rel).status for rel in on] == ["reviewed", "reviewed"] and on[1].endswith(".mdx")
    auto["on"] = False
    off = [_journaled(project, "b1"), _journaled(project, "b2", type="mdx")]
    assert [page(project, rel).status for rel in off] == ["draft", "draft"] and off[1].endswith(".mdx")
    listed = wiki_confirm.drafts(project)
    assert sorted(d["path"] for d in listed) == sorted(off)
    wiki_confirm.start(project, items(project))
    view = wiki_confirm.view(wiki_confirm.run(project))
    assert view["confirmed"] == 2 and not view["skipped"]
    assert [page(project, rel).status for rel in off] == ["reviewed", "reviewed"]


def test_poll_while_job_record_is_replaced_waits_for_the_completed_write(project, auto, monkeypatch):
    """A Windows reader can be denied access while another thread replaces confirm.json."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    seed(project, 2)
    job = wiki_confirm.start(project, items(project))
    path = wiki_confirm.journal_path(project)
    real_save = wiki_confirm._save
    real_read = type(path).read_text
    writing, finish, polling = Event(), Event(), Event()

    def hold_save(p, record):
        writing.set()
        try:
            assert finish.wait(5)
            real_save(p, record)
        finally:
            writing.clear()

    def read(file, *args, **kwargs):
        if file == path and writing.is_set():
            raise PermissionError("journal is being replaced")
        return real_read(file, *args, **kwargs)

    def poll():
        polling.set()
        return wiki_confirm.load(project)

    monkeypatch.setattr(type(path), "read_text", read)
    monkeypatch.setattr(wiki_confirm, "_save", hold_save)
    with ThreadPoolExecutor(max_workers=2) as workers:
        writer = workers.submit(wiki_confirm.step, project)
        assert writing.wait(5)
        reader = workers.submit(poll)
        try:
            assert polling.wait(5)
            # It must not return an empty job, even while the replacement is pending.
            assert not reader.done()
        finally:
            finish.set()
        saved = writer.result(timeout=5)
        result = reader.result(timeout=5)
    assert result == saved and result["id"] == job["id"] and result["state"] == "done"


def test_temporary_read_denial_cannot_erase_a_confirmation_job(project, auto, monkeypatch):
    seed(project, 2)
    job = wiki_confirm.start(project, items(project))
    path = wiki_confirm.journal_path(project)
    real_read = type(path).read_text
    attempts = []

    def read(file, *args, **kwargs):
        if file == path and not attempts:
            attempts.append(file)
            raise PermissionError("temporarily unavailable")
        return real_read(file, *args, **kwargs)

    monkeypatch.setattr(type(path), "read_text", read)
    assert wiki_confirm.load(project) == job
    assert attempts == [path]


def test_a_locked_job_is_reported_without_overwriting_it(project, auto, monkeypatch):
    seed(project, 1)
    selected = items(project)
    wiki_confirm.start(project, selected)
    path = wiki_confirm.journal_path(project)
    original = path.read_bytes()
    real_read = type(path).read_text

    def locked(file, *args, **kwargs):
        if file == path:
            raise PermissionError("busy")
        return real_read(file, *args, **kwargs)

    monkeypatch.setattr(type(path), "read_text", locked)
    with client(project.root.parent) as c:
        for response in (c.get(API + "/confirm"), post(c, API + "/confirm", {"items": selected})):
            assert response.status_code == 409
            assert "확정 작업 기록" in response.text
    assert path.read_bytes() == original
