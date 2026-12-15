"""Categories of sources: the file, its rules and the routes. Nothing here needs a sync."""
import contextlib
import hashlib
import unicodedata

import pytest
import yaml
from starlette.testclient import TestClient

from askdb import categories, web
from askdb.categories import CategoryError
from askdb.config import Project

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop"


def make(root, *names):
    p = Project(root)
    p.init()
    p.save({"sources": [{"name": n, "type": "folder", "path": str(root)} for n in names]})
    return p


@pytest.fixture
def project(tmp_path):
    return make(tmp_path / "shop", "api", "web", "docs")


def add(project, name, parent=None) -> str:
    return categories.create(project, name, parent)[0]["id"]


def refused(status, code, call, *args, **kwargs):
    with pytest.raises(CategoryError) as caught:
        call(*args, **kwargs)
    assert (caught.value.status, caught.value.code) == (status, code), str(caught.value)


def config_of(project):
    return project.config_path.read_bytes(), project.config_path.stat().st_mtime_ns


def test_without_the_file_nothing_is_written(project):
    before, listed = config_of(project), sorted(project.root.iterdir())
    cats = categories.load(project)
    assert (cats.sha, cats.error, cats.categories, cats.sources) == ("", None, [], {})
    assert categories.assign(project, "api", None) == ""
    categories.forget(project, "api")
    assert categories.sources_in(project, []) == [] == categories.sources_in(project, ["k00000000"])
    assert categories.path(project, "k00000000") == ""
    assert sorted(project.root.iterdir()) == listed and config_of(project) == before


def test_create_rename_move_and_file_format(project):
    before = config_of(project)
    top = add(project, "  제품 ")
    child = add(project, "백엔드", top)
    categories.assign(project, "api", child)
    assert categories.ID.fullmatch(top) and top != child
    assert categories.path(project, child) == "제품 / 백엔드"
    categories.rename(project, child, "서버")
    categories.move(project, child, None)
    assert categories.path(project, child) == "서버"
    data = yaml.safe_load(project.categories.read_text(encoding="utf-8"))
    assert data == {"version": 1, "sources": {"api": child},
                    "categories": [{"id": top, "name": "제품", "parent": None},
                                   {"id": child, "name": "서버", "parent": None}]}
    assert categories.load(project).sha == hashlib.sha256(project.categories.read_bytes()).hexdigest()
    assert config_of(project) == before and list(project.root.glob("*.tmp")) == []


def test_names(project):
    for bad in ("", "  ", "a/b", "a\nb", "a\x00", "‮x", "가" * 31, None, 3):
        refused(400, "bad_name", categories.create, project, bad)
    assert not project.categories.exists()
    top = add(project, "가" * 30)
    decomposed = unicodedata.normalize("NFD", "한글" * 15)  # 30 characters once composed
    composed = add(project, decomposed)
    assert categories.load(project).find(composed)["name"] == "한글" * 15
    add(project, "Docs")
    refused(409, "exists", categories.create, project, "DOCS")
    refused(409, "exists", categories.create, project, unicodedata.normalize("NFD", "한글" * 15))
    add(project, "Docs", top)  # elsewhere the name is free
    refused(409, "exists", categories.rename, project, top, "docs")


def test_depth_cycles_and_unknown_ids(project):
    a = add(project, "a")
    b = add(project, "b", a)
    c = add(project, "c", b)
    refused(409, "too_deep", categories.create, project, "d", c)
    other = add(project, "x")
    add(project, "y", other)
    refused(409, "too_deep", categories.move, project, other, b)  # its child would be fourth
    refused(409, "cycle", categories.move, project, a, a)
    refused(409, "cycle", categories.move, project, a, c)
    for call, args in ((categories.create, ("n", "k00000000")), (categories.move, (a, "k00000000")),
                       (categories.rename, ("k00000000", "n")), (categories.delete, ("k00000000",)),
                       (categories.assign, ("api", "k00000000"))):
        refused(404, "not_found", call, project, *args)


def test_the_limit(project, monkeypatch):
    monkeypatch.setattr(categories, "MAX_CATEGORIES", 2)
    add(project, "a")
    add(project, "b")
    refused(409, "too_many", categories.create, project, "c")


def test_delete_moves_to_the_parent(project):
    top = add(project, "top")
    mid = add(project, "mid", top)
    low = add(project, "low", mid)
    categories.assign(project, "api", mid)
    categories.assign(project, "web", low)
    categories.delete(project, mid)
    cats = categories.load(project)
    assert cats.find(low)["parent"] == top and cats.sources == {"api": top, "web": low}
    categories.delete(project, low)
    categories.delete(project, top)
    assert categories.load(project).categories == [] and categories.load(project).sources == {}


def test_delete_that_would_make_two_of_one_name_is_refused(project):
    a = add(project, "a")
    b = add(project, "b", a)
    add(project, "x", a)
    add(project, "x", b)  # would meet the other "x" under "a"
    before = project.categories.read_bytes()
    refused(409, "exists", categories.delete, project, b)
    assert project.categories.read_bytes() == before


def test_sources_in_takes_descendants_and_drops_the_unknown(project):
    top = add(project, "top")
    low = add(project, "low", top)
    other = add(project, "other")
    categories.assign(project, "docs", low)
    categories.assign(project, "api", top)
    categories.assign(project, "web", other)
    categories.assign(project, "removed", top)  # not in project.yaml
    assert categories.sources_in(project, [top]) == ["api", "docs"]  # in the order of project.yaml
    assert categories.sources_in(project, [low, other, "k00000000"]) == ["web", "docs"]
    categories.forget(project, "docs")
    categories.forget(project, "removed")
    assert categories.load(project).sources == {"api": top, "web": other}
    categories.assign(project, "api", None)
    assert categories.load(project).sources == {"web": other}


def test_the_sha_guard(project):
    top = add(project, "a")
    sha = categories.load(project).sha
    project.categories.write_bytes(project.categories.read_bytes() + b"# by hand\n")
    before = project.categories.read_bytes()
    for call, args in ((categories.create, ("b", None)), (categories.update, (top,)),
                       (categories.delete, (top,)), (categories.assign, ("api", top))):
        refused(409, "stale", call, project, *args, sha=sha)
    refused(409, "stale", categories.create, project, "b", sha="")
    refused(409, "stale", categories.save, project, categories.Cats(sha=sha))
    assert project.categories.read_bytes() == before


@pytest.mark.parametrize("text", [
    "categories: [", "- a\n", "version: 2\n", "other: 1\n", "categories: {}\n",
    "categories:\n- {id: x, name: a}\n",
    "categories:\n- {id: k00000001, name: a, parent: k00000002}\n",
    "categories:\n- {id: k00000001, name: a, parent: k00000001}\n",
    "categories:\n- {id: k00000001, name: a}\n- {id: k00000002, name: A}\n",
    "sources: {api: k00000001}\n", b"\xff\xfe\x00",
])
def test_a_damaged_file_is_reported_and_not_overwritten(project, text):
    raw = text if isinstance(text, bytes) else text.encode()
    project.categories.write_bytes(raw)
    cats = categories.load(project)
    assert cats.error.startswith("categories.yml 형식 오류") and cats.categories == [] and cats.sources == {}
    assert cats.sha == hashlib.sha256(raw).hexdigest()
    refused(409, "damaged", categories.create, project, "a")
    refused(409, "damaged", categories.assign, project, "api", "k00000001")
    refused(409, "damaged", categories.save, project, cats)
    categories.forget(project, "api")  # removing a source must still work
    assert categories.sources_in(project, ["k00000001"]) == []
    assert project.categories.read_bytes() == raw
    refused(409, "stale", categories.reset, project, "0" * 64)
    assert categories.reset(project, cats.sha) == categories.load(project).sha
    assert categories.load(project).error is None
    refused(409, "not_damaged", categories.reset, project)


# --- the routes ---------------------------------------------------------------------------------

@contextlib.contextmanager
def client(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, method, path, data):
    return c.request(method, API + path, json=data, headers={"Origin": BASE})


def failed(reply, status, code):
    assert (reply.status_code, reply.json()["code"]) == (status, code), reply.text


def test_the_routes(project):
    before = config_of(project)
    with client(project.root.parent) as c:
        empty = {"sha": "", "error": None, "categories": [], "sources": {},
                 "names": ["api", "web", "docs"], "wiki": False}
        assert c.get(f"{API}/categories").json() == empty
        assert not project.categories.exists()
        # Neither a sync nor an answer is in the way: the warehouse is not involved.
        hub = c.app.state.hubs["shop"]
        hub.sync["running"], hub.asks["c0000000000"] = True, object()

        made = send(c, "POST", "/categories", {"name": "제품", "parent": None, "sha": ""})
        assert made.status_code == 201
        top, sha = made.json()["category"], made.json()["sha"]
        assert top == {"id": top["id"], "name": "제품", "parent": None, "path": "제품", "count": 0}
        failed(send(c, "POST", "/categories", {"name": "b", "parent": None, "sha": ""}), 409, "stale")
        failed(send(c, "POST", "/categories", {"name": "b", "parent": 3, "sha": sha}), 400, "bad_request")
        made = send(c, "POST", "/categories", {"name": "백엔드", "parent": top["id"], "sha": sha}).json()
        low, sha = made["category"]["id"], made["sha"]

        filed = send(c, "PUT", "/sources/api/category", {"category": low, "sha": sha})
        assert filed.status_code == 200 and set(filed.json()) == {"sha"}
        sha = filed.json()["sha"]
        failed(send(c, "PUT", "/sources/none/category", {"category": low, "sha": sha}), 404, "not_found")
        failed(send(c, "PUT", "/sources/api/category", {"sha": sha}), 400, "bad_request")
        failed(send(c, "PUT", "/sources/api/category", {"category": "k00000000", "sha": sha}), 404, "not_found")

        listed = c.get(f"{API}/categories").json()
        assert listed["sha"] == sha and listed["sources"] == {"api": low}
        assert [(n["path"], n["count"]) for n in listed["categories"]] == [("제품", 1), ("제품 / 백엔드", 1)]

        failed(send(c, "PATCH", f"/categories/{top['id']}", {"parent": low, "sha": sha}), 409, "cycle")
        changed = send(c, "PATCH", f"/categories/{low}", {"name": "서버", "parent": None, "sha": sha}).json()
        assert (changed["category"]["path"], changed["category"]["count"]) == ("서버", 1)
        sha = changed["sha"]
        failed(send(c, "PATCH", f"/categories/{low}", {"name": "제품", "sha": sha}), 409, "exists")
        failed(send(c, "PATCH", "/categories/k00000000", {"name": "n", "sha": sha}), 404, "not_found")

        gone = send(c, "DELETE", f"/categories/{low}", {"sha": sha})
        assert gone.status_code == 200 and set(gone.json()) == {"sha"}
        assert c.get(f"{API}/categories").json()["sources"] == {}
        hub.sync["running"] = False
        hub.asks.clear()
    assert config_of(project) == before


def test_a_new_start_through_the_route(project):
    project.categories.write_text("categories: [", encoding="utf-8")
    with client(project.root.parent) as c:
        listed = c.get(f"{API}/categories").json()
        assert listed["error"] and listed["categories"] == [] and listed["sources"] == {}
        sha = listed["sha"]
        failed(send(c, "POST", "/categories", {"name": "a", "parent": None, "sha": sha}), 409, "damaged")
        failed(send(c, "PUT", "/sources/api/category", {"category": None, "sha": sha}), 409, "damaged")
        failed(send(c, "POST", "/categories", {"reset": True, "sha": ""}), 409, "stale")
        again = send(c, "POST", "/categories", {"reset": True, "sha": sha})
        assert again.status_code == 200 and c.get(f"{API}/categories").json()["sha"] == again.json()["sha"]
        assert c.get(f"{API}/categories").json()["error"] is None


def test_adding_a_source_files_it_and_removing_it_forgets(project, tmp_path):
    top = add(project, "제품")
    (tmp_path / "more").mkdir()
    with client(project.root.parent) as c:
        wanted = {"type": "folder", "target": str(tmp_path / "more"), "name": "more", "category": "k00000000"}
        failed(send(c, "POST", "/sources", wanted), 404, "not_found")
        assert categories.names(project) == ["api", "web", "docs"]  # refused before anything is added
        assert send(c, "POST", "/sources", {**wanted, "category": top}).status_code == 201
        assert categories.load(project).sources == {"more": top}
        assert send(c, "DELETE", "/sources/more", {}).status_code == 200
        assert categories.load(project).sources == {}
