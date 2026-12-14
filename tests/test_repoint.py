"""Pointing the folder sources of a project at other folders (design §7.3): the prefix rule, the view and
the two routes. Every folder is under tmp_path; nothing is read from outside it."""
import os
from pathlib import Path

import pytest

from askdb import osdep, repoint, sources, web
from askdb.config import Project
from test_web import client, post

DOCS = "C:\\Users\\kim\\Documents"  # where a project came from: a Windows PC that this PC is not


def project_of(tmp_path, folders: dict[str, Path | str], extra=()) -> Project:
    """A project whose folder sources are `folders` (name -> path as recorded), then `extra` entries."""
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    p.save({"sources": [{"name": name, "type": "folder", "path": str(path)} for name, path in folders.items()]
            + list(extra)})
    return p


def paths(p) -> dict[str, str]:
    return {s["name"]: s.get("path") for s in p.load()["sources"]}


def put(c, rows):
    return post(c, "/api/projects/shop/sources/paths", {"map": rows}, "PUT")


def test_paths_view_marks_missing(tmp_path):
    here = tmp_path / "data" / "sales"
    here.mkdir(parents=True)
    p = project_of(tmp_path, {"sales": here, "contracts": f"{DOCS}\\contracts"},
                   [{"name": "repo", "type": "github", "url": "https://github.com/a/b", "dir": "b"}])
    with client(tmp_path / "ws") as c:
        found = c.get("/api/projects/shop/sources/paths")
        assert found.status_code == 200
        assert found.json() == {"sources": [{"name": "sales", "path": str(here), "exists": True},
                                            {"name": "contracts", "path": f"{DOCS}\\contracts", "exists": False}],
                                "os": osdep.family()}  # only folder sources, in project order
        assert c.get("/api/projects/none/sources/paths").status_code == 404
    assert paths(p)["sales"] == str(here)  # reading changed nothing


def test_repoint_goes_through_folder_target(tmp_path, monkeypatch):
    new = tmp_path / "data" / "contracts"
    new.mkdir(parents=True)
    plain = tmp_path / "data" / "a-file.txt"
    plain.write_text("x", encoding="utf-8")
    p = project_of(tmp_path, {"contracts": f"{DOCS}\\contracts"})
    asked = []
    original = web.folder_target

    def spy(target):
        asked.append(target)
        return original(target)

    monkeypatch.setattr(web, "folder_target", spy)
    with client(tmp_path / "ws") as c:
        refused = {"relative/folder": 400, str(plain): 400, str(Path.home()): 400, str(tmp_path / "nothing"): 400}
        for bad, status in refused.items():
            reply = put(c, [{"name": "contracts", "path": bad}])
            assert reply.status_code == status, (bad, reply.text)
            assert paths(p) == {"contracts": f"{DOCS}\\contracts"}
        assert "절대 경로" in put(c, [{"name": "contracts", "path": "relative/folder"}]).json()["error"]
        assert "자료로 쓸 수 없는 폴더입니다" in put(c, [{"name": "contracts", "path": str(Path.home())}]).json()["error"]
        reply = put(c, [{"name": "contracts", "path": str(new)}])
        assert reply.status_code == 200, reply.text
        assert reply.json()["changed"] == 1 and reply.json()["sources"][0]["exists"] is True
    assert asked == [*refused, "relative/folder", str(Path.home()), str(new)]  # every path of every request, and nothing else
    assert paths(p) == {"contracts": str(new.resolve())}  # what `folder_target` returned


def test_prefix_windows_to_posix():
    sales = f"{DOCS}\\sales"
    assert repoint.apply_prefix(DOCS, "/Users/kim/work", sales) == "/Users/kim/work/sales"  # the work-order case
    assert repoint.apply_prefix(DOCS, "/Users/kim/work/", "C:/Users/kim/Documents/sales\\2024/q1") == "/Users/kim/work/sales/2024/q1"
    assert repoint.apply_prefix("c:\\users\\KIM\\documents", "/work", "C:\\Users\\kim\\Documents\\Sales") == "/work/Sales"  # a Windows name has no case
    assert repoint.apply_prefix(DOCS + "\\", "/work", DOCS) == "/work"  # the folder itself
    assert repoint.apply_prefix(DOCS, "/work", "C:\\Users\\kim\\Documents2\\sales") is None  # not a whole name
    assert repoint.apply_prefix(DOCS, "/work", "D:\\Users\\kim\\Documents\\sales") is None
    assert repoint.apply_prefix(DOCS, "/work", "/Users/kim/Documents/sales") is None  # another kind of path
    assert repoint.apply_prefix("", "/work", sales) is None and repoint.apply_prefix(DOCS, " ", sales) is None


def test_prefix_posix_to_windows_and_unc():
    assert repoint.apply_prefix("/Users/kim/work", "D:\\work", "/Users/kim/work/sales/x") == "D:\\work\\sales\\x"
    assert repoint.apply_prefix("/Users/kim/work", "D:\\", "/Users/kim/work/sales") == "D:\\sales"
    assert repoint.apply_prefix("/Users/kim/work", "D:\\work", "/Users/kim/work") == "D:\\work"
    assert repoint.apply_prefix("/Users/kim/work", "D:\\work", "/users/kim/work/sales") is None  # POSIX names have case
    assert repoint.apply_prefix("/", "D:\\mnt", "/data/sales") == "D:\\mnt\\data\\sales"
    unc = "\\\\srv\\share\\data"
    assert repoint.apply_prefix(unc, "/mnt/data", "\\\\SRV\\Share\\data\\a\\b") == "/mnt/data/a/b"
    assert repoint.apply_prefix(unc, "\\\\nas\\team", unc + "\\a") == "\\\\nas\\team\\a"
    assert repoint.apply_prefix("//srv/share/data", "/mnt", unc + "\\a") == "/mnt/a"  # both separators are one
    assert repoint.apply_prefix(unc, "/mnt", "\\srv\\share\\data\\a") is None  # one backslash is no UNC name
    assert repoint.apply_prefix("/srv/share", "D:\\x", "//srv/share/data") is None


def test_prefix_only_fills_missing(tmp_path):
    here = tmp_path / "data" / "sales"
    here.mkdir(parents=True)
    recorded = {"sales": here, "contracts": f"{DOCS}\\contracts", "code": "D:\\src\\shop", "old": f"{DOCS}\\old"}
    p = project_of(tmp_path, recorded)
    before = p.config_path.read_bytes()
    with client(tmp_path / "ws") as c:
        reply = post(c, "/api/projects/shop/sources/paths/fill", {"old": DOCS, "new": str(tmp_path / "data")})
        assert reply.status_code == 200, reply.text
        local = str(tmp_path / "data")
        assert reply.json() == {"fill": [{"name": "contracts", "path": f"{local}{os.sep}contracts", "exists": False},
                                         {"name": "old", "path": f"{local}{os.sep}old", "exists": False}]}  # not `sales` (here), not `code` (other prefix)
        (tmp_path / "data" / "contracts").mkdir()
        again = post(c, "/api/projects/shop/sources/paths/fill", {"old": DOCS, "new": local}).json()["fill"]
        assert [row["exists"] for row in again] == [True, False]  # the folder check the PUT uses, per row
        typed = post(c, "/api/projects/shop/sources/paths/check", {"map": [
            {"name": "a", "path": local}, {"name": "b", "path": "relative"}, {"name": "c", "path": str(tmp_path / "no")}]})
        assert typed.json() == {"map": [{"name": "a", "exists": True}, {"name": "b", "exists": False}, {"name": "c", "exists": False}]}
        here_too = post(c, "/api/projects/shop/sources/paths/fill", {"old": str(tmp_path / "data"), "new": "/elsewhere"})
        assert here_too.json() == {"fill": []}  # the folder is there: nothing to fill
        assert post(c, "/api/projects/shop/sources/paths/fill", {"old": DOCS}).status_code == 400
    assert p.config_path.read_bytes() == before  # the box saves nothing


def test_repoint_refused_during_sync(tmp_path):
    new = tmp_path / "data"
    new.mkdir()
    p = project_of(tmp_path, {"contracts": f"{DOCS}\\contracts"})
    before = p.config_path.read_bytes()
    with client(tmp_path / "ws") as c:
        c.get("/api/projects/shop")
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        reply = put(c, [{"name": "contracts", "path": str(new)}])
        assert (reply.status_code, reply.json()["code"]) == (409, "busy")
        assert p.config_path.read_bytes() == before
        hub.sync["running"] = False
        assert put(c, [{"name": "contracts", "path": str(new)}]).status_code == 200


def test_repoint_keeps_other_source_fields(tmp_path, monkeypatch):
    old, new = tmp_path / "old-place", tmp_path / "new-place"
    old.mkdir(), new.mkdir()
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    kept = sources.add(p, str(old), "docs", exclude=["*.tmp"], include=["*.csv"])
    other = sources.add(p, "", "files", kind="files")
    github = {"name": "repo", "type": "github", "url": "https://github.com/a/b", "dir": "b"}
    config = p.load()
    config["sources"].append(github)
    p.save(config)
    saves = []
    original = Project.save
    monkeypatch.setattr(Project, "save", lambda self, data: (saves.append(1), original(self, data))[1])
    with client(tmp_path / "ws") as c:
        assert put(c, [{"name": "docs", "path": str(new)}]).status_code == 200
    assert len(saves) == 1  # project.yaml is written once
    after = {s["name"]: s for s in p.load()["sources"]}
    assert after["docs"] == {**kept, "path": str(new.resolve())}  # name, type, include and exclude stay
    assert after["files"] == other and after["repo"] == github
    assert list(after) == ["docs", "files", "repo"]


def test_repoint_is_all_or_nothing(tmp_path):
    first, second = tmp_path / "data" / "a", tmp_path / "data" / "b"
    first.mkdir(parents=True), second.mkdir()
    p = project_of(tmp_path, {"a": f"{DOCS}\\a", "b": f"{DOCS}\\b"},
                   [{"name": "repo", "type": "github", "url": "https://github.com/a/b", "dir": "b"}])
    before = p.config_path.read_bytes()
    good = {"name": "a", "path": str(first)}
    with client(tmp_path / "ws") as c:
        for rows in ([good, {"name": "b", "path": str(tmp_path / "nothing")}],  # the second folder is not there
                     [good, {"name": "b", "path": str(Path.home())}],  # a blocked one
                     [good, {"name": "c", "path": str(second)}],  # no such source
                     [good, {"name": "repo", "path": str(second)}],  # not a folder source
                     [good, {"name": "a", "path": str(second)}],  # one source twice
                     [good, {"name": "b"}], [good, {"name": "b", "path": " "}], [good, "b"], [], "a"):
            reply = put(c, rows)
            assert reply.status_code == 400, (rows, reply.text)
            assert p.config_path.read_bytes() == before, rows
        assert post(c, "/api/projects/shop/sources/paths", {}, "PUT").status_code == 400
        done = put(c, [good, {"name": "b", "path": str(second)}])
        assert done.status_code == 200 and done.json()["changed"] == 2
    assert paths(p) == {"a": str(first.resolve()), "b": str(second.resolve()), "repo": None}
