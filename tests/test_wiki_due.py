"""Owner, review cycle and reminders (design wiki more §4)."""
import datetime as dt

import pytest
from starlette.testclient import TestClient

from askdb import web, wiki, wiki_due, wiki_fs, wiki_history
from askdb.config import Project

PORT, TOKEN = 8765, "tok"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/wiki"
TODAY = dt.date.today()


@pytest.fixture(autouse=True)
def today_now():
    """The date of each test's own start: a run that crosses midnight (a CI runner in UTC) keeps them equal."""
    global TODAY
    TODAY = dt.date.today()


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return project


def ago(days):
    return (TODAY - dt.timedelta(days=days)).isoformat()


def note(project, name, **meta):
    rel = wiki_fs.new_note(project, "", name)
    page = wiki.read_page(rel, project.wiki / rel)
    wiki.write_file(page.path, wiki.rewrite(page, {**page.meta, **meta}))
    return rel


def read(project, rel):
    return wiki.read_page(rel, project.wiki / rel)


def test_due_dates_from_each_base(project):
    checked = note(project, "a", review_days=30, checked=ago(10), updated=ago(100))
    updated = note(project, "b", review_days=30, updated=ago(100))
    plain = note(project, "c", updated=ago(100))
    never = note(project, "d", review_days=0, updated=ago(100))
    assert wiki_due.due(read(project, checked)) == TODAY + dt.timedelta(days=20)
    assert wiki_due.due(read(project, updated)) == TODAY - dt.timedelta(days=70)
    assert wiki_due.due(read(project, plain)) is None
    assert wiki_due.due(read(project, plain), 30) == TODAY - dt.timedelta(days=70)
    assert wiki_due.due(read(project, never), 30) is None
    page = read(project, plain)
    wiki.write_file(page.path, wiki.rewrite(page, {k: v for k, v in page.meta.items() if k != "updated"}))
    assert wiki_due.due(read(project, plain), 30) == TODAY + dt.timedelta(days=30)  # the file's own date


def test_bad_values_are_ignored_on_read_and_refused_when_given(project):
    rel = note(project, "a", owner=["x"], review_days=3, checked="2999-01-01")
    page = read(project, rel)
    assert (page.owner, page.review_days, page.checked) == ("", None, "")
    for bad in ({"review_days": 6}, {"review_days": "30"}, {"checked": "2999-01-01"}, {"checked": "어제"},
                {"owner": "가" * 41}, {"owner": 3}):
        with pytest.raises(wiki.WikiError):
            wiki.act(project, rel, None, "props", wiki.sha(page.path.read_bytes()), review=bad)


def test_an_edit_does_not_move_checked_and_check_does(project):
    rel = note(project, "a", checked=ago(50), review_days=30)
    wiki.save_page(project, rel, wiki.sha((project.wiki / rel).read_bytes()), "# a\n\n고침\n")
    assert read(project, rel).checked == ago(50)
    wiki.act(project, rel, None, "check", None)
    assert read(project, rel).checked == TODAY.isoformat()


def test_lists_snooze_and_bulk_check(project):
    late = note(project, "late", review_days=7, updated=ago(30), owner="홍길동")
    soon = note(project, "soon", review_days=14, updated=ago(3))
    old = note(project, "old", updated=ago(400))
    found = wiki_due.rows(project, TODAY)
    assert [r["path"] for r in found["overdue"]] == [late] and found["overdue"][0]["days"] == 23
    assert [r["path"] for r in found["soon"]] == [soon]
    assert [r["path"] for r in found["old"]] == [old]
    wiki_due.snooze(project, late, TODAY)
    assert not wiki_due.rows(project, TODAY)["overdue"]
    assert wiki_due.rows(project, TODAY + dt.timedelta(days=7))["overdue"]
    moved = wiki_fs.rename(project, late, "page", "new name", sha=wiki.sha((project.wiki / late).read_bytes()))["path"]
    assert moved in wiki_due.snoozed(project) and late not in wiki_due.snoozed(project)
    results = wiki_due.check(project, [moved, soon, "노트/없음.md"])
    assert [r["ok"] for r in results] == [True, True, False]
    assert wiki_due.rows(project, TODAY)["soon"][0]["days"] == 14


def test_keys_survive_a_rewrite_of_a_built_page_and_a_restore(project):
    spec = dict(rel="terms/a.md", kind="term", name="a")
    folder = wiki.folder_for(project, "term")
    block = "본문\n"
    meta = {"title": "a", "kind": "term", "status": "draft", "auto_sha": wiki.block_sha(block)}
    (folder / "a.md").write_text(wiki.new_page_text(meta, block), encoding="utf-8")
    wiki.act(project, spec["rel"], None, "props", wiki.sha((folder / "a.md").read_bytes()),
             review={"owner": "홍길동", "review_days": 90})
    page = read(project, "terms/a.md")
    assert page.owned
    rewritten = wiki.parse_page(page.rel, page.path, wiki.rewrite(page, dict(page.meta), "새 본문\n").encode())
    assert (rewritten.owner, rewritten.review_days) == ("홍길동", 90)
    wiki_history.keep_text(project, page.rel, "x\n")
    assert read(project, page.rel).owner == "홍길동"


def test_the_project_default(project):
    with pytest.raises(wiki.WikiError):
        wiki_due.set_options(project, 3, 365)
    wiki_due.set_options(project, 180, 365)
    assert wiki_due.options(project) == {"review_days": 180, "old_days": 365}
    assert project.load()["sources"] == []


def test_routes(project, tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        send = lambda method, path, data=None: c.request(method, API + path, json=data or {}, headers={"Origin": BASE})
        assert send("PUT", "/me", {"name": " 홍길동 "}).json() == {"name": "홍길동"}
        assert send("PUT", "/me", {"name": "가" * 41}).status_code == 400
        rel = send("POST", "/tree/note", {"folder": "", "title": "인계", "template": "handover"}).json()["path"]
        assert "인계자: 홍길동" in (project.wiki / rel).read_text(encoding="utf-8")
        shown = c.get(f"{API}/pages/{rel}").json()
        reply = send("POST", f"/pages/{rel}", {"action": "props", "sha": shown["sha"], "owner": "김", "review_days": 7,
                                                "checked": ago(8)})
        assert reply.status_code == 200
        shown = c.get(f"{API}/pages/{rel}").json()
        assert (shown["owner"], shown["review_days"], shown["due"]) == ("김", 7, ago(1))
        assert c.get(API).json()["pages"][-1]["snoozed"] is False
        assert c.get(API + "/due").json()["counts"]["overdue"] == 1
        assert send("POST", "/due/snooze", {"path": rel}).status_code == 200
        assert c.get(API + "/due").json()["counts"]["overdue"] == 0
        assert send("PUT", "/due/default", {"review_days": 30, "old_days": 100}).status_code == 200
        assert send("POST", "/due/check", {"paths": [rel]}).json()["results"] == [{"path": rel, "ok": True}]
        assert send("POST", "/due/check", {"paths": "x"}).status_code == 400
        cleared = c.get(f"{API}/pages/{rel}").json()
        send("POST", f"/pages/{rel}", {"action": "props", "sha": cleared["sha"], "owner": "", "review_days": None})
        assert "owner:" not in (project.wiki / rel).read_text(encoding="utf-8")


def test_batch_snooze_validates_before_write_and_includes_last_day(project):
    paths = [note(project, name, updated=ago(90), review_days=90) for name in ("first", "second")]
    assert wiki_due.rows(project, TODAY)["counts"]["overdue"] == 2
    with pytest.raises(wiki.WikiError):
        wiki_due.defer(project, [paths[0], "missing.md"], TODAY)
    assert not wiki_due.snoozed(project)
    assert wiki_due.defer(project, paths, TODAY) == (TODAY + dt.timedelta(days=7)).isoformat()
    assert not wiki_due.rows(project, TODAY + dt.timedelta(days=6))["overdue"]
    assert len(wiki_due.rows(project, TODAY + dt.timedelta(days=7))["overdue"]) == 2
    with pytest.raises(wiki.WikiError):
        wiki_due.defer(project, paths * 51, TODAY)


def test_relation_note_rows_are_literal(project, tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        uri = API + "/graph/note"
        body = {"title": "연결 관계", "rows": [["위키|\n줄", "인용함", "[[노트]]<img>"]]}
        assert c.post(uri, json=body, headers={"Origin": "http://fixture.invalid"}).status_code == 403
        reply = c.post(uri, json=body, headers={"Origin": BASE})
        assert reply.status_code == 201, reply.text
        text = (project.wiki / reply.json()["path"]).read_text("utf-8")
        assert "위키｜ 줄" in text and "[[" not in text and "<img>" not in text
        body["rows"] *= 501
        assert c.post(uri, json=body, headers={"Origin": BASE}).status_code == 400
