"""Several notes at once: the wiki's own move and delete one after another, and the proposal of folders."""
import json

import pytest

from askdb import backends

from test_wiki import API, CHOICE, READY, client, post, project  # noqa: F401
from test_wiki_ai import Model


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *args: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    return fake


def note(c, folder, title, text=None):
    path = post(c, API + "/tree/note", {"folder": folder, "title": title}).json()["path"]
    if text is not None:
        sha = c.get(f"{API}/pages/{path}").json()["sha"]
        saved = post(c, f"{API}/pages/{path}", {"action": "edit", "sha": sha, "text": text})
        assert saved.status_code == 200, saved.text
    return path


def test_bulk_move_keeps_links_and_reports_what_failed(project):
    with client(project.root.parent) as c:
        post(c, API + "/tree/folder", {"parent": "", "name": "영업"})
        a, b = note(c, "", "가"), note(c, "", "나")
        moved = post(c, API + "/tree/move-many", {"items": [
            {"path": a, "type": "page", "sha": c.get(f"{API}/pages/{a}").json()["sha"]},
            {"path": b, "type": "page", "sha": "0" * 64}, {"path": "없는/폴더", "type": "folder"}], "to": "영업"})
        assert moved.status_code == 200, moved.text
        found = moved.json()
        assert [m["path"] for m in found["moved"]] == ["영업/가.md"]
        assert {f["path"] for f in found["failed"]} >= {"없는/폴더"}
        paths = {p["path"] for p in c.get(API).json()["pages"]}
        assert b in paths  # a wrong sha moves nothing
        # a folder and what is inside it: only the folder is moved
        post(c, API + "/tree/folder", {"parent": "", "name": "보관"})
        again = post(c, API + "/tree/move-many", {"items": [
            {"path": "영업", "type": "folder"}, {"path": "영업/가.md", "type": "page"}], "to": "보관"}).json()
        assert [m["path"] for m in again["moved"]] == ["보관/영업"] and again["failed"] == []
        assert post(c, API + "/tree/move-many", {"items": [], "to": ""}).status_code == 400


def test_bulk_delete_goes_to_the_trash_and_can_be_restored(project):
    with client(project.root.parent) as c:
        a, b = note(c, "", "하나"), note(c, "", "둘")
        sha = c.get(f"{API}/pages/{a}").json()["sha"]
        done = post(c, API + "/tree/delete-many", {"items": [{"path": a, "type": "page", "sha": sha},
                                                              {"path": b, "type": "page", "sha": "1" * 64}]}).json()
        assert len(done["ids"]) == 1 and [f["path"] for f in done["failed"]] == [b]
        assert post(c, f"{API}/trash/{done['ids'][0]}/restore").json()["path"] == a


def test_the_proposal_reads_titles_and_paths_never_bodies_and_nothing_moves_until_applied(project, model):
    with client(project.root.parent) as c:
        a = note(c, "", "분기 매출", "# 분기 매출\n\nSECRET-BODY-TEXT\n")
        b = note(c, "", "회의록")
        model.reply = json.dumps({"folders": [{"name": "영업", "existing": None, "pages": [a, "없는.md", a]},
                                              {"name": "", "pages": [b]}]})
        found = post(c, API + "/organize")
        assert found.status_code == 200, found.text
        got = found.json()
        assert [g["name"] for g in got["folders"]] == ["영업"] and got["dropped"] == 2
        assert "SECRET-BODY-TEXT" not in model.calls[0].prompt and "분기 매출" in model.calls[0].prompt
        assert a in {p["path"] for p in c.get(API).json()["pages"]}  # untouched
        invalid = post(c, API + "/organize/apply", {"folders": [
            {"name": "영업", "chats": [a]}, {"existing": [], "chats": [b]}]})
        assert invalid.status_code == 400 and not (project.wiki / "영업").exists()
        done = post(c, API + "/organize/apply", {"folders": [{"name": "영업", "existing": None, "chats": [a]}]}).json()
        assert done["created"] == ["영업"] and done["moved"][0]["path"] == "영업/분기_매출.md" and done["failed"] == []
        model.reply = "말로만"
        assert post(c, API + "/organize").json()["code"] == "unreadable"


def test_bulk_delete_without_a_sha_checks_nothing_and_a_gone_path_only_fails_itself(project):
    with client(project.root.parent) as c:
        a, b, d = note(c, "", "하나"), note(c, "", "둘"), note(c, "", "셋")
        done = post(c, API + "/tree/delete-many", {"items": [
            {"path": a, "type": "page"}, {"path": "없는.md", "type": "page"},
            {"path": b, "type": "page", "sha": "1" * 64}, {"path": d, "type": "page"}]})
        assert done.status_code == 200, done.text
        got = done.json()
        assert got["removed"] == [a, d] and len(got["ids"]) == 2
        codes = {f["path"]: f["code"] for f in got["failed"]}
        assert codes["없는.md"] == "not_found" and b in codes
        assert post(c, f"{API}/trash/{got['ids'][0]}/restore").json()["path"] == a
        assert post(c, API + "/tree/delete-many", {"items": [{"path": a, "type": "page"}] * 501}).status_code == 400


def test_delete_many_accepts_a_full_selection_of_long_korean_paths(project):
    """A 500-page selection exceeds the default JSON limit even with no body text."""
    with client(project.root.parent) as c:
        kept = note(c, "", "다른 문서")
        target = note(c, "", "선택한 문서")
        # Other pages were removed in another tab. Report each one and still delete the selected note.
        items = [{"path": f"terms/{'가나다라' * 9}{i}.md", "type": "page"} for i in range(499)]
        items.append({"path": target, "type": "page"})
        url = API + "/tree/delete-many"
        response = post(c, url, {"items": items})
        assert len(response.request.content) > 65536
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["removed"] == [target] and len(result["failed"]) == 499
        assert (project.wiki / kept).exists() and not (project.wiki / target).exists()
        assert post(c, url, {"items": items, "padding": "x" * (1024 * 1024)}).status_code == 413


def test_a_delete_that_was_made_is_not_reported_as_failed_when_the_search_index_fails(project, monkeypatch):
    """The owner's stale tree: the folder went to the trash, then the warehouse refused the index refresh and the reply
    was a 500, so the window kept showing the folder. The change is what the reply says."""
    from askdb import wiki

    with client(project.root.parent) as c:
        post(c, API + "/tree/folder", {"parent": "", "name": "지울것"})
        note(c, "지울것", "안의 노트")

        def broken(*args, **kwargs):
            raise RuntimeError("Catalog Error: Schema with name agents does not exist!")

        monkeypatch.setattr(wiki, "index", broken)
        done = post(c, API + "/tree/delete", {"path": "지울것", "type": "folder"})
        assert done.status_code == 200, done.text
        many = post(c, API + "/tree/delete-many", {"items": [{"path": note(c, "", "또 하나"), "type": "page"}]})
        assert many.status_code == 200 and many.json()["failed"] == []
        listed = c.get(API).json()
        assert not any(p["path"].startswith("지울것/") for p in listed["pages"])
        assert "지울것" not in {f["path"] for f in listed.get("folders", [])}


def test_build_guards_only_its_own_items_and_undo_preserves_other_work(project):
    with client(project.root.parent) as c:
        a = note(c, "", "사람의 글")
        b = note(c, "terms", "용어")
        post(c, API + "/tree/folder", {"name": "보관"})
        c.app.state.hubs["shop"].wiki = {"running": True}
        items = [{"path": p, "type": "page"} for p in [a, b]]
        result = post(c, API + "/tree/move-many", {"items": items, "to": "보관"}).json()
        assert [m["from"] for m in result["moved"]] == [a]
        assert [(f["path"], f["code"]) for f in result["failed"]] == [(b, "busy")]
        moved = result["moved"][0]["path"]
        items[0]["path"] = moved
        deleted = post(c, API + "/tree/delete-many", {"items": items}).json()
        assert deleted["removed"] == [moved] and deleted["failed"][0]["code"] == "busy"
        added = note(c, "보관", "동시에 추가한 노트")
        undo = post(c, API + "/tree/delete-many", {"items": [{"path": "보관", "type": "folder"}], "empty_only": True})
        assert undo.json()["failed"][0]["code"] == "not_empty"
        assert (project.wiki / added).is_file() and (project.wiki / b).is_file()
        (project.wiki / added).write_text("---\nkind: topic\n---\n# 제목\n", encoding="utf-8")
        result = post(c, API + "/tree/delete", {"path": "보관", "type": "folder"})
        assert result.status_code == 409 and result.json()["code"] == "busy"


@pytest.mark.parametrize("kind,metadata", [
    ("page", "kind: topic"),
    ("page", "built_from: document"),
    ("folder", "kind: topic"),
    ("folder", "built_from: document"),
])
def test_build_guards_generated_pages_in_ordinary_trash(project, kind, metadata):
    with client(project.root.parent) as c:
        post(c, API + "/tree/folder", {"name": "보관"})
        post(c, API + "/tree/folder", {"parent": "보관", "name": "이전"})
        page = note(c, "보관/이전", "생성 문서")
        (project.wiki / page).write_text(f"---\n{metadata}\n---\n# 내용\n", encoding="utf-8")
        path = page if kind == "page" else "보관"
        data = {"path": path, "type": kind}
        if kind == "page":
            data["sha"] = c.get(f"{API}/pages/{path}").json()["sha"]
        item = post(c, API + "/tree/delete", data).json()["id"]
        c.app.state.hubs["shop"].wiki = {"running": True}
        url = f"{API}/trash/{item}/restore"
        denied = post(c, url)
        assert denied.status_code == 409 and denied.json()["code"] == "busy"
        assert not (project.wiki / page).exists()
        c.app.state.hubs["shop"].wiki = {"running": False}
        assert post(c, url).json()["path"] == path
        assert metadata in (project.wiki / page).read_text(encoding="utf-8")
