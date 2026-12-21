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
        assert filed.status_code == 200 and set(filed.json()) == {"sha", "applies"}  # a sync runs: the next reads it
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
        assert gone.status_code == 200 and set(gone.json()) == {"sha", "applies"}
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


def every_kind(root):
    """A project with a source of every kind: documents, a git working copy, a GitHub repository, two websites (one
    hand-written without max_pages), an Outlook data file and a bundle of uploads."""
    import subprocess

    docs, code, mail = root / "docs", root / "code", root / "mail"
    for folder in (docs, code, mail):
        folder.mkdir(parents=True)
    (docs / "규정.md").write_text("# 규정\n", encoding="utf-8")
    (code / "main.py").write_text("print(1)\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(code)], check=True)
    (mail / "box.pst").write_bytes(b"!BDN" + b"\0" * 600)
    p = Project(root / "shop")
    p.init()
    p.save({"sources": [
        {"name": "docs", "type": "folder", "path": str(docs)},
        {"name": "code", "type": "folder", "path": str(code)},
        {"name": "repo", "type": "github", "url": "https://github.com/example/repo.git", "dir": "example__repo"},
        {"name": "site", "type": "site", "url": "https://docs.example.com/", "dir": "docs_example_com_1a2b3c4d",
         "network": "public", "max_pages": 20},
        {"name": "bare_site", "type": "site", "url": "https://wiki.example.com/", "dir": "wiki_example_com_1a2b3c4e",
         "network": "private"},
        {"name": "mail", "type": "folder", "path": str(mail), "file": "box.pst"},
        {"name": "uploads", "type": "files", "dir": "uploads"},
    ]})
    return p


def numbers_missing(value, where="") -> list[str]:
    """Paths of the null counts in a reply (a count the client would format)."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("count", "max_pages", "files", "bytes") and not isinstance(item, int):
                found.append(f"{where}.{key}")
            found += numbers_missing(item, f"{where}.{key}")
    elif isinstance(value, list):
        for n, item in enumerate(value):
            found += numbers_missing(item, f"{where}[{n}]")
    return found


def test_categories_with_every_kind_of_source_have_every_number(tmp_path):
    project = every_kind(tmp_path)
    with client(tmp_path) as c:
        shown = c.get(API).json()["sources"]
        # a website entry written by hand without max_pages: the crawl uses 50, and so does what is shown
        assert {s["name"]: s.get("max_pages") for s in shown if s["type"] == "site"} == {"site": 20, "bare_site": 50}
        assert [s for s in shown if s["type"] == "files"][0]["files"] == 0
        assert numbers_missing(shown) == []
        sha, ids = "", {}
        for name in ("git저장소", "Git 저장소 2", "웹사이트", "문서 (규정·보고서)", "a" * 30, "회의 메일"):
            made = send(c, "POST", "/categories", {"name": name, "parent": None, "sha": sha})
            assert made.status_code == 201, made.text
            node, sha = made.json()["category"], made.json()["sha"]
            assert node["count"] == 0 and node["path"] == name  # an empty category is shown with 0 sources
            ids[name] = node["id"]
        failed(send(c, "POST", "/categories", {"name": "git/저장소", "parent": None, "sha": sha}), 400, "bad_name")
        failed(send(c, "POST", "/categories", {"name": "a" * 31, "parent": None, "sha": sha}), 400, "bad_name")
        failed(send(c, "POST", "/categories", {"name": "GIT저장소", "parent": None, "sha": sha}), 409, "exists")
        failed(send(c, "POST", "/categories", {"name": "  ", "parent": None, "sha": sha}), 400, "bad_request")
        for name, cid in (("code", "git저장소"), ("repo", "git저장소"), ("site", "웹사이트"), ("bare_site", "웹사이트"),
                          ("mail", "회의 메일"), ("docs", "문서 (규정·보고서)")):
            sha = send(c, "PUT", f"/sources/{name}/category", {"category": ids[cid], "sha": sha}).json()["sha"]
        listed = c.get(f"{API}/categories").json()
        assert numbers_missing(listed) == []
        assert {n["name"]: n["count"] for n in listed["categories"]} == {
            "git저장소": 2, "Git 저장소 2": 0, "웹사이트": 2, "문서 (규정·보고서)": 1, "a" * 30: 0, "회의 메일": 1}
        renamed = send(c, "PATCH", f"/categories/{ids['git저장소']}", {"name": "Git 저장소", "sha": sha}).json()
        assert renamed["category"]["count"] == 2 and renamed["category"]["name"] == "Git 저장소"
        sha = renamed["sha"]
        sha = send(c, "DELETE", f"/categories/{ids['웹사이트']}", {"sha": sha}).json()["sha"]
        listed = c.get(f"{API}/categories").json()
        assert "site" not in listed["sources"] and numbers_missing(listed) == []
        assert numbers_missing(c.get(API).json()["sources"]) == []
