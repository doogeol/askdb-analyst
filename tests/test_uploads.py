"""File bundles: storing, unpacking, the routes, and what a sync makes of them. Everything is
made here."""
import contextlib
import io
import os
import stat
import time
import tracemalloc
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
from starlette.testclient import TestClient

from askdb import categories, sources, uploads, web
from askdb.config import Project
from askdb.db import run_query

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
POST = {"Origin": BASE}
OLE = uploads.OLE
JAVA = 'class OrderService {\n    private String password = "hunter22";\n}\n'


def tree(root: Path) -> set[str]:
    """Everything under `root`, links not followed."""
    found = set()
    for folder, dirs, files in os.walk(root, followlinks=False):
        found |= {(Path(folder) / name).relative_to(root).as_posix() for name in [*dirs, *files]}
    return found


@pytest.fixture
def bundle(tmp_path):
    """(project, source, folder). The project sits deep, so that a slip would land in tmp_path."""
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    source = sources.add(project, "", "모음", kind="files")
    return project, source, uploads.bundle_dir(project, source)


@contextlib.contextmanager
def only_inside(tmp_path, folder):
    """Nothing is created outside the bundle by what runs here, and no temp file stays."""
    before = tree(tmp_path)
    yield
    inside = folder.relative_to(tmp_path).as_posix() + "/"
    outside = {path for path in tree(tmp_path) - before if not path.startswith(inside)}
    assert outside <= {"ws/shop/uploads/.tmp"}, outside
    assert not list((folder.parent / ".tmp").glob("*"))


def put(project, source, rel, data=b"x = 1\n"):
    return uploads.store(project, source, rel, io.BytesIO(data), len(data))


def archive(members, compression=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as z:
        for name, data in members:
            z.writestr(name, data)
    return out.getvalue()


def unzip(project, source, data: bytes):
    path = project.root.parent.parent / "in.zip"
    path.write_bytes(data)
    try:
        return uploads.unpack(project, source, path)
    finally:
        path.unlink()


# --- sources of type files --------------------------------------------------------------------

def test_a_bundle_is_a_source_with_its_own_folder(bundle):
    project, source, folder = bundle
    assert source == {"name": "모음", "type": "files", "dir": "모음"}
    assert folder == project.root / "uploads" / "모음" and folder.is_dir()
    assert (project.uploads / ".gitignore").read_text() == "*\n"
    assert sources.resolve(project, source) == folder
    second = sources.add(project, "", "모음", kind="files")
    assert (second["name"], second["dir"]) == ("모음_2", "모음_2")
    (project.uploads / "left").mkdir()
    assert sources.add(project, "", "left", kind="files")["dir"] == "left_2"
    long = sources.add(project, "", "a" * 60, kind="files")
    assert long["dir"] == "a" * 40
    assert sources.add(project, "", "con", kind="files")["dir"] == "_con"
    assert sources.add(project, "", None, kind="files")["name"] == "files"


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "", ".tmp", "a.b"])
def test_a_bundle_folder_name_from_project_yaml_is_checked(bundle, name):
    project, _, _ = bundle
    with pytest.raises(RuntimeError):
        sources.resolve(project, {"name": "x", "type": "files", "dir": name})


def test_removing_a_bundle_deletes_its_files_only(bundle):
    project, source, folder = bundle
    other = sources.add(project, "", "other", kind="files")
    put(project, source, "a/b.py")
    put(project, other, "c.py")
    sources.remove(project, source["name"])
    assert not folder.exists() and (project.uploads / "other" / "c.py").is_file()
    config = project.load()
    config["sources"].append({"name": "twin", "type": "files", "dir": "other"})
    project.save(config)
    sources.remove(project, "twin")  # another entry still uses the folder
    assert (project.uploads / "other" / "c.py").is_file()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege")
@pytest.mark.parametrize("which", ["bundle", "uploads"])
def test_a_linked_folder_is_refused(tmp_path, bundle, which):
    project, source, folder = bundle
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    link = folder if which == "bundle" else project.uploads
    link.rename(tmp_path / "moved")
    link.symlink_to(outside, target_is_directory=True)
    before = tree(tmp_path)
    with pytest.raises(RuntimeError):
        sources.resolve(project, source)
    with pytest.raises(RuntimeError):
        put(project, source, "a.py")
    assert tree(tmp_path) - before <= {"ws/shop/uploads/.tmp"}
    before = tree(tmp_path)
    sources.remove(project, source["name"])  # the entry goes, what the link points at stays
    assert tree(tmp_path) == before and (outside / "keep.txt").is_file()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege")
def test_links_inside_a_bundle_are_not_followed(tmp_path, bundle):
    project, source, folder = bundle
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (folder / "sub").symlink_to(outside, target_is_directory=True)
    (folder / "file.py").symlink_to(outside / "keep.txt")
    before = tree(tmp_path)
    for rel in ("sub/new.py", "file.py"):
        with pytest.raises(uploads.Refused):
            put(project, source, rel)
    assert tree(tmp_path) - before <= {"ws/shop/uploads/.tmp"}
    assert uploads.listing(project, source)["files"] == []
    assert not uploads.delete(project, source, "sub/keep.txt")
    assert (outside / "keep.txt").read_text() == "keep"


# --- names ------------------------------------------------------------------------------------

@pytest.mark.parametrize("rel", [
    "../../x", "a/../../x.py", "C:\\a\\b.py", "/etc/passwd", "\\\\server\\share\\a.py", "a//b.py", "a/",
    "./a.py", "", "a\x00.py", "a\nb.py", "a\x7f.py", ".env", "conf/.env", ".env.local", "a.env",
    "secret.json", "id_rsa", "kubeconfig", ".netrc", ".git/config", "a/.github/x.yml", ".gitignore",
    "node_modules/x.js", "a/NODE_MODULES/x.js", "build/x.py", ".ssh/known", "/".join("abcdefgh") + "/i.py",
    "a" * 297 + ".py", "x.exe", "x.zip", "x.db", "key.pem",
])
def test_refused_paths_create_nothing(tmp_path, bundle, rel):
    project, source, folder = bundle
    before = tree(tmp_path)
    with pytest.raises(uploads.Refused):
        put(project, source, rel)
    assert tree(tmp_path) == before


@pytest.mark.parametrize("rel, stored", [
    ("a\\b\\C.java", "a/b/C.java"),
    (unicodedata.normalize("NFD", "문서/보고서.md"), "문서/보고서.md"),
    ("CON.txt", "_CON.txt"), ("aux/lpt1.py", "_aux/_lpt1.py"),
    ("__init__.py", "__init__.py"), ("..hidden/ a?b*.py ", "hidden/a_b_.py"),
    ("ab:c|d.md", "ab_c_d.md"), ("x/???", "x/_"), ("x/ . . /y.py", "x/파일/y.py"),
    ("Dockerfile", "Dockerfile"), ("a" * 100 + ".java", "a" * 75 + ".java"),
    ("a/b/c/d/e/f/g/h.py", "a/b/c/d/e/f/g/h.py"),
])
def test_cleaned_paths_stay_inside(tmp_path, bundle, rel, stored):
    project, source, folder = bundle
    with only_inside(tmp_path, folder):
        assert put(project, source, rel)["path"] == stored
    assert (folder / stored).read_bytes() == b"x = 1\n"
    if os.name != "nt":
        assert stat.S_IMODE((folder / stored).stat().st_mode) == 0o600


# --- content, size, duplicates ----------------------------------------------------------------

@pytest.mark.parametrize("name, data", [
    ("a.pdf", b"PK\x03\x04zip"), ("a.docx", OLE + b"x"), ("a.xlsx", b"hello"), ("a.hwp", b"PK\x03\x04"),
    ("a.hwp", b"HWP Document File V3.00"), ("a.parquet", b"nope"), ("a.txt", b"\x7fELF...."),
    ("a.py", b"MZ\x90"), ("a.md", b"PK\x03\x04"), ("a.csv", OLE), ("a.json", b"%PDF-1.7"),
    ("a.java", b"a\0b"), ("notes", b"\xff\xfe\xfd"), ("notes", b"a" * 5000 + b"\0"), ("Makefile", b"\0"),
])
def test_content_must_match_the_name(tmp_path, bundle, name, data):
    project, source, folder = bundle
    with only_inside(tmp_path, folder), pytest.raises(uploads.Refused):
        put(project, source, name, data)
    assert not list(folder.iterdir())


@pytest.mark.parametrize("name, data", [
    ("a.pdf", b"%PDF-1.7\n"), ("a.docx", b"PK\x03\x04"), ("a.hwpx", b"PK\x03\x04"), ("a.hwp", OLE),
    ("a.parquet", b"PAR1"), ("a.txt", "﻿가".encode("utf-16")), ("a.csv", "가,나".encode("cp949")),
    ("notes", "메모".encode()), ("empty.py", b""),
])
def test_accepted_content(bundle, name, data):
    project, source, folder = bundle
    assert put(project, source, name, data)["bytes"] == len(data)


def test_size_over_the_limit_leaves_nothing(tmp_path, bundle, monkeypatch):
    project, source, folder = bundle
    monkeypatch.setattr(uploads, "MAX_FILE", 10)
    with only_inside(tmp_path, folder), pytest.raises(uploads.Refused, match="큽니다"):
        put(project, source, "sub/a.py", b"x" * 11)
    assert not list(folder.iterdir())
    with only_inside(tmp_path, folder), pytest.raises(uploads.Refused):  # a stream shorter than announced
        uploads.store(project, source, "a.py", io.BytesIO(b"x"), 5)
    assert not list(folder.iterdir())


def test_duplicate_and_replace(bundle):
    project, source, folder = bundle
    first = put(project, source, "a.py", b"one")
    assert (first["duplicate"], first["replaced"]) == (False, False)
    when = (folder / "a.py").stat().st_mtime_ns
    again = put(project, source, "a.py", b"one")
    assert (again["duplicate"], again["replaced"]) == (True, False)
    assert (folder / "a.py").stat().st_mtime_ns == when
    changed = put(project, source, "a.py", b"two")
    assert (changed["duplicate"], changed["replaced"]) == (False, True)
    assert (folder / "a.py").read_bytes() == b"two"


def test_a_file_and_a_folder_of_one_name(bundle):
    project, source, folder = bundle
    put(project, source, "a")
    put(project, source, "d/x.py")
    for rel in ("a/b.py", "d"):
        with pytest.raises(uploads.Refused):
            put(project, source, rel)


def test_bundle_limits_and_free_disk(tmp_path, bundle, monkeypatch):
    project, source, folder = bundle
    put(project, source, "a.py", b"12345")
    monkeypatch.setattr(uploads, "MAX_BUNDLE_FILES", 1)
    with only_inside(tmp_path, folder), pytest.raises(uploads.Refused, match="1개"):
        put(project, source, "new/b.py")
    assert put(project, source, "a.py", b"123456")["replaced"]
    monkeypatch.setattr(uploads, "MAX_BUNDLE_BYTES", 8)
    with pytest.raises(uploads.Refused, match="GB"):
        put(project, source, "a.py", b"123456789")
    monkeypatch.setattr(uploads, "MIN_FREE", 10**18)
    with only_inside(tmp_path, folder), pytest.raises(uploads.NoSpace):
        put(project, source, "c.py")
    assert (folder / "a.py").read_bytes() == b"123456"


# --- zip --------------------------------------------------------------------------------------

def reasons(refused):
    return {item["path"]: item["reason"] for item in refused}


def test_zip_slip_absolute_and_link_members(tmp_path, bundle):
    project, source, folder = bundle
    link = zipfile.ZipInfo("link.py")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    names = ["../evil.py", "a/../../evil.py", "..\\evil.py", "/abs.py", "C:\\abs.py", "\\\\srv\\a.py",
             ".git/config", "x/node_modules/y.js", ".env", "inner.zip", "__MACOSX/._ok.py", ".DS_Store"]
    data = archive([*((name, b"bad") for name in names), (link, b"/etc/passwd"), ("ok.py", b"ok")])
    with only_inside(tmp_path, folder):
        stored, refused = unzip(project, source, data)
    assert [item["path"] for item in stored] == ["ok.py"] and tree(folder) == {"ok.py"}
    assert len(refused) == len(names) + 1
    assert reasons(refused)["inner.zip"] == uploads.UNSUPPORTED
    assert "링크" in reasons(refused)["link.py"]


@pytest.mark.parametrize("names, stored", [
    (["top/a.py", "top/sub/b.py", "__MACOSX/top/._a.py"], {"a.py", "sub", "sub/b.py"}),
    (["one/a.py", "two/b.py"], {"one", "one/a.py", "two", "two/b.py"}),
    (["top/a.py", "b.py"], {"top", "top/a.py", "b.py"}),
    ([".git/config", ".git/HEAD"], set()),  # stripping must not get a refused folder in
    (["node_modules/x.js"], set()),
])
def test_zip_single_top_folder_is_stripped(tmp_path, bundle, names, stored):
    project, source, folder = bundle
    with only_inside(tmp_path, folder):
        unzip(project, source, archive([(name, b"x") for name in names]))
    assert tree(folder) == stored


def test_zip_names_without_the_utf8_flag(bundle):
    project, source, folder = bundle
    for encoding, word in (("cp949", "보고"), ("utf-8", "회의")):
        raw = word.encode(encoding)
        data = archive([("Q" * len(raw) + ".txt", b"x")]).replace(b"Q" * len(raw), raw)
        stored, _ = unzip(project, source, data)
        assert stored[0]["path"] == f"{word}.txt"


def test_zip_refused_as_a_whole(tmp_path, bundle, monkeypatch):
    project, source, folder = bundle
    encrypted = bytearray(archive([("a.py", b"x")]))
    encrypted[6] |= 1  # the flag bits of the local header and of the directory entry
    encrypted[encrypted.index(b"PK\x01\x02") + 8] |= 1
    many = archive([(f"{n}.py", b"") for n in range(5001)], zipfile.ZIP_STORED)
    with only_inside(tmp_path, folder):
        for data, word in ((bytes(encrypted), "암호"), (many, "5000"), (b"not a zip", "읽을 수 없습니다")):
            with pytest.raises(uploads.Refused, match=word):
                unzip(project, source, data)
        monkeypatch.setattr(uploads, "MAX_UNPACKED", 3)
        with pytest.raises(uploads.Refused, match="넘습니다"):
            unzip(project, source, archive([("a.py", b"12"), ("b.py", b"34")]))
    assert not list(folder.iterdir())


def test_zip_large_member_is_not_expanded(tmp_path, bundle):
    project, source, folder = bundle
    data = archive([("zeros.txt", b"\0" * 100_000_000), ("ok.py", b"ok")])
    tracemalloc.start()
    try:
        with only_inside(tmp_path, folder):
            stored, refused = unzip(project, source, data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert reasons(refused) == {"zeros.txt": uploads.TOO_LARGE} and len(stored) == 1
    assert peak < 20_000_000


def test_zip_member_is_read_with_a_bound(bundle, monkeypatch):
    project, source, folder = bundle
    budgets = []

    def member(opened, info, budget):
        budgets.append(budget)
        return b"x" * (budget + 1)

    monkeypatch.setattr(uploads, "MAX_FILE", 100)
    monkeypatch.setattr(uploads.extract, "zip_member", member)
    stored, refused = unzip(project, source, archive([("a.py", b"x")]))
    assert budgets == [100] and not stored and reasons(refused) == {"a.py": uploads.TOO_LARGE}


def test_zip_broken_member_and_time_budget(tmp_path, bundle, monkeypatch):
    project, source, folder = bundle
    data = archive([("a.py", b"AAAA"), ("b.py", b"BBBB")], zipfile.ZIP_STORED).replace(b"AAAA", b"AAAX", 1)
    with only_inside(tmp_path, folder):
        stored, refused = unzip(project, source, data)
    assert [i["path"] for i in stored] == ["b.py"] and list(reasons(refused)) == ["a.py"]
    monkeypatch.setattr(uploads, "UNZIP_SECONDS", -1)
    stored, refused = unzip(project, source, archive([("c.py", b"x"), ("d.py", b"x")]))
    assert not stored and set(reasons(refused).values()) == {"압축 풀기 시간 초과"}
    assert tree(folder) == {"b.py"}


# --- the web server ---------------------------------------------------------------------------

@contextlib.contextmanager
def client(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE, follow_redirects=False) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def post(c, url, data=None, method="POST"):
    return c.request(method, url, json=data or {}, headers=POST)


def new_bundle(c, name="docs", **more):
    assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
    made = post(c, "/api/projects/shop/sources", {"type": "files", "name": name, **more})
    assert made.status_code == 201, made.text
    return made.json()["source"]


URL = "/api/projects/shop/sources/docs/files"


def send(c, path, data, url=URL, **headers):
    return c.post(url, content=data, headers={**POST, "Content-Type": "application/octet-stream",
                                              "X-Askdb-Path": quote(path), **headers})


def test_upload_list_delete_and_remove(tmp_path):
    with client(tmp_path / "ws") as c:
        assert new_bundle(c) == {"name": "docs", "type": "files", "dir": "docs"}
        root = tmp_path / "ws" / "shop" / "uploads"
        with only_inside(tmp_path, root / "docs"):
            made = send(c, "src/주문.java", JAVA.encode())
            assert made.status_code == 201
            assert made.json() == {"stored": [{"path": "src/주문.java", "bytes": len(JAVA.encode()),
                                               "duplicate": False, "replaced": False}], "refused": []}
            assert send(c, "src/주문.java", JAVA.encode()).json()["stored"][0]["duplicate"]
            for path in ("../../x", ".env", "x.exe"):
                refused = send(c, path, b"x").json()
                assert not refused["stored"] and refused["refused"][0]["path"] == path
            zipped = send(c, "아카이브.zip", archive([("top/a.py", b"a"), ("../b.py", b"b")]),
                          **{"X-Askdb-Unpack": "zip"})
            assert zipped.status_code == 201
            assert [i["path"] for i in zipped.json()["stored"]] == ["a.py"] and zipped.json()["refused"]
            bad = send(c, "bad.zip", b"nope", **{"X-Askdb-Unpack": "zip"}).json()
            assert bad["refused"][0]["path"] == "bad.zip"
        found = c.get(URL).json()
        assert [(f["path"], f["state"]) for f in found["files"]] == [("a.py", "pending"),
                                                                     ("src/주문.java", "pending")]
        assert found["limits"]["file"] == 50_000_000 and found["limits"]["zip"] == 200_000_000

        for path in ("../../project.yaml", "../docs/a.py", "src", "nope", str(root / "docs" / "a.py")):
            assert post(c, URL, {"path": path}, "DELETE").status_code == 404, path
        assert (tmp_path / "ws" / "shop" / "project.yaml").is_file()
        assert post(c, URL, {"path": "src/주문.java"}, "DELETE").status_code == 200
        assert tree(root / "docs") == {"a.py"}
        assert post(c, "/api/projects/shop/sources/docs", method="DELETE").status_code == 200
        assert not (root / "docs").exists()
        assert c.get(URL).status_code == 404


def test_routes_refuse_what_is_not_a_bundle(tmp_path):
    (tmp_path / "data").mkdir()
    with client(tmp_path / "ws") as c:
        new_bundle(c)
        added = post(c, "/api/projects/shop/sources",
                     {"type": "folder", "target": str(tmp_path / "data"), "name": "plain"})
        assert added.status_code == 201
        url = "/api/projects/shop/sources/plain/files"
        assert send(c, "a.py", b"x", url).status_code == 400
        assert c.get(url).status_code == 400
        assert post(c, url, {"path": "a"}, "DELETE").status_code == 400
        assert send(c, "a.py", b"x", "/api/projects/shop/sources/none/files").status_code == 404
        assert send(c, "a.py", b"x", **{"X-Askdb-Unpack": "tar"}).status_code == 400
        for header in ("", "%ff%fe"):
            made = c.post(URL, content=b"x", headers={**POST, "Content-Type": "application/octet-stream",
                                                      "X-Askdb-Path": header})
            assert made.status_code == 400
        assert not list((tmp_path / "data").iterdir())


def test_upload_guard(tmp_path):
    with client(tmp_path / "ws") as c:
        new_bundle(c)
        before = tree(tmp_path)
        octets = {**POST, "Content-Type": "application/octet-stream", "X-Askdb-Path": "a.py"}
        for headers, status in [
                ({**octets, "Content-Type": "application/json"}, 415),
                ({**octets, "Content-Type": "multipart/form-data; boundary=x"}, 415),
                ({**octets, "Content-Type": "application/octet-stream; x=1"}, 415),
                ({k: v for k, v in octets.items() if k != "Origin"}, 403),
                ({**octets, "Origin": "http://evil.test"}, 403),
                ({**octets, "Sec-Fetch-Site": "cross-site"}, 403),
                ({**octets, "Content-Length": "50000001"}, 413),
                ({**octets, "X-Askdb-Unpack": "zip", "Content-Length": "200000001"}, 413),
                ({**octets, "Content-Length": ""}, 413),
                ({**octets, "Transfer-Encoding": "chunked"}, 413)]:
            assert c.post(URL, content=b"x", headers=headers).status_code == status, headers
        for url in ("/api/projects/shop/sources", "/api/projects", "/api/projects/shop/sql"):
            assert c.post(url, content=b"x", headers=octets).status_code == 415, url
        assert c.post("/api/projects/shop/sql", content=b"x" * 100_000,
                      headers={**POST, "Content-Type": "application/json"}).status_code == 413
        assert c.request("OPTIONS", URL, headers=octets).status_code == 405
        c.cookies.clear()
        assert c.post(URL, content=b"x", headers=octets).status_code == 401
        assert tree(tmp_path) == before


def test_no_route_returns_upload_bytes(tmp_path):
    with client(tmp_path / "ws") as c:
        new_bundle(c)
        assert send(c, "page.html", b"<script>MARKER-1234</script>").status_code == 201
        for url in (URL, URL + "/page.html", "/api/projects/shop", "/api/projects/shop/uploads/docs/page.html",
                    "/uploads/docs/page.html", "/static/../uploads/docs/page.html",
                    "/static/%2e%2e/%2e%2e/uploads/docs/page.html", "/api/projects/shop/sources/docs"):
            assert "MARKER-1234" not in c.get(url).text, url


def test_files_source_with_a_category_and_while_busy(tmp_path):
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        project = Project(tmp_path / "ws" / "shop")
        node, _ = categories.create(project, "제품")
        url = "/api/projects/shop/sources"
        assert post(c, url, {"type": "files", "name": "x", "category": "k00000000"}).status_code == 404
        assert post(c, url, {"type": "files", "name": "x", "category": 3}).status_code == 400
        assert project.load()["sources"] == [] and not project.uploads.exists()
        assert post(c, url, {"type": "files", "name": "docs", "category": node["id"]}).status_code == 201
        assert categories.load(project).sources == {"docs": node["id"]}

        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        try:  # an upload only stores; deleting and removing are written down for the end of the sync
            assert send(c, "a.py", b"x").status_code == 201
            waiting = [post(c, URL, {"path": "a.py"}, "DELETE"), post(c, url + "/docs", method="DELETE")]
            assert [w.status_code for w in waiting] == [202, 202]
            for w in waiting:  # not wanted after all
                assert post(c, f"/api/projects/shop/after-sync/{w.json()['queued']['id']}", method="DELETE").status_code == 200
        finally:
            hub.sync["running"] = False
        hub.asks["c"] = object()
        try:  # an answer being made does not matter any more
            assert send(c, "b.py", b"x").status_code == 201
            assert post(c, URL, {"path": "a.py"}, "DELETE").status_code == 200
        finally:
            hub.asks.clear()
        assert post(c, url + "/docs", method="DELETE").status_code == 200
        assert categories.load(project).sources == {}


def test_no_space_is_507(tmp_path, monkeypatch):
    with client(tmp_path / "ws") as c:
        new_bundle(c)
        monkeypatch.setattr(uploads, "MIN_FREE", 10**18)
        refused = send(c, "a.py", b"x")
        assert refused.status_code == 507 and refused.json()["code"] == "no_space"


def test_after_a_sync_the_files_are_read_and_secrets_redacted(tmp_path):
    with client(tmp_path / "ws") as c:
        new_bundle(c)
        send(c, "src/OrderService.java", JAVA.encode())  # pasted code is sent as a file
        send(c, "data/sales.csv", b"day,amount\n2026-01-01,5\n")
        send(c, "broken.docx", b"PK\x03\x04 not a document")
        assert post(c, "/api/projects/shop/sync", {"pull": False}).status_code == 202
        for _ in range(600):
            found = c.get("/api/projects/shop").json()
            if found["busy"] is None:
                break
            time.sleep(0.1)
        assert found["sync"]["error"] is None, found["sync"]
        warehouse = tmp_path / "ws" / "shop" / "warehouse.duckdb"
        assert run_query(warehouse, "SELECT path FROM docs.files WHERE source = 'docs'")["rows"] == [
            ["src/OrderService.java"]]
        [[text]] = run_query(warehouse, "SELECT content FROM docs.chunks")["rows"]
        assert "[REDACTED]" in text and "hunter22" not in text
        send(c, "later.py", b"x = 1\n")
        files = {f["path"]: f for f in c.get(URL).json()["files"]}
        assert {path: f["state"] for path, f in files.items()} == {
            "src/OrderService.java": "ready", "data/sales.csv": "ready", "broken.docx": "failed",
            "later.py": "pending"}
        assert any("비밀값" in note for note in files["src/OrderService.java"]["notes"])
        assert files["broken.docx"]["notes"]
        time.sleep(0.05)
        send(c, "src/OrderService.java", b"class OrderService {}\n")  # replaced: not read yet
        files = {f["path"]: f for f in c.get(URL).json()["files"]}
        assert files["src/OrderService.java"]["state"] == "pending"


def test_upload_ledger_preserves_nanoseconds_and_ignores_missing_stamps(bundle, monkeypatch):
    project, source, folder = bundle
    put(project, source, "a.py")
    info = (folder / "a.py").stat()
    project.warehouse.touch()
    record = {"path": "a.py", "bytes": info.st_size, "mtime_ns": str(info.st_mtime_ns)}

    def column(project, name, select, table):
        return {"docs.files": ["a.py"], "agents.uploads": [record]}.get(table, [])

    monkeypatch.setattr(uploads, "_column", column)
    assert uploads.listing(project, source)["files"][0]["state"] == "ready"
    record["mtime_ns"] = str(info.st_mtime_ns - 1)
    assert uploads.listing(project, source)["files"][0]["state"] == "pending"
    record["mtime_ns"] = None
    assert uploads.listing(project, source)["files"][0]["state"] == "pending"
