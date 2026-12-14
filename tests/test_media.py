"""Photos and videos (design 0.7b §2): what the sync lists, what the route sends, what a bundle takes."""
import contextlib
import io
import os
from pathlib import Path

import duckdb
import pytest
from starlette.testclient import TestClient

from askdb import sources, uploads, web, web_media
from askdb.config import Project
from askdb.db import run_query
from askdb.model import sync

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4  # 1032 bytes
MP4 = b"\0\0\0\x18ftypmp42" + b"\0\0\0\0" + bytes(range(200))
FILES = {
    "photo.png": PNG,
    "사진/여행 1.jpg": b"\xff\xd8\xff\xe0" + b"j" * 100,
    "anim.gif": b"GIF89a" + b"g" * 30,
    "pic.webp": b"RIFF\x10\0\0\0WEBPVP8 " + b"w" * 30,
    "old.bmp": b"BM" + b"b" * 40,
    "clip.mp4": MP4,
    "clip.m4v": MP4,
    "clip.webm": b"\x1a\x45\xdf\xa3" + b"v" * 60,
    "readme.md": b"# hello\n",
}
TYPES = {"photo.png": "image/png", "사진/여행 1.jpg": "image/jpeg", "anim.gif": "image/gif",
         "pic.webp": "image/webp", "old.bmp": "image/bmp", "clip.mp4": "video/mp4",
         "clip.m4v": "video/mp4", "clip.webm": "video/webm"}


def rows(project, sql):
    return run_query(project.warehouse, sql)["rows"]


def make(tmp_path, files: dict, **entry) -> Project:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    for name, content in files.items():
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_bytes(content)
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.save({"sources": [{"name": "s", "type": "folder", "path": str(data), **entry}]})
    return project


@pytest.fixture
def project(tmp_path):
    p = make(tmp_path, FILES)
    sync(p)
    return p


@contextlib.contextmanager
def client(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def get(c, path, source="s", method="GET", **headers):
    return c.request(method, f"{API}/media", params={"source": source, "path": path}, headers=headers)


# --- the sync -----------------------------------------------------------------------------------

def test_sync_lists_media_and_skips_nothing(project):
    listed = rows(project, "SELECT source, path, ext, bytes FROM docs.media ORDER BY path")
    assert {(s, p): (e, b) for s, p, e, b in listed} == {
        ("s", name): (os.path.splitext(name)[1], len(FILES[name])) for name in TYPES}
    assert rows(project, "SELECT count(*) FROM agents.skipped WHERE reason LIKE '지원하지 않는 형식%'") == [[0]]
    assert [p for p, in rows(project, "SELECT path FROM docs.files")] == ["readme.md"]


def test_secret_excluded_linked_and_skipped_dirs_get_no_row(tmp_path):
    p = make(tmp_path, {"ok.png": PNG, ".env.png": PNG, "my_secret.png": PNG, "id_rsa.png": PNG,
                        "private/x.png": PNG, "node_modules/y.png": PNG, ".git/z.png": PNG,
                        "real.png": PNG}, exclude=["private/*"])
    (tmp_path / "data" / "link.png").symlink_to(tmp_path / "data" / "real.png")
    (tmp_path / "data" / "dir").symlink_to(tmp_path, target_is_directory=True)
    sync(p)
    assert [path for path, in rows(p, "SELECT path FROM docs.media ORDER BY path")] == ["ok.png", "real.png"]


# --- the route: bytes, types, ranges ------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(TYPES))
def test_whole_file_with_a_fixed_type(project, name):
    with client(project) as c:
        r = get(c, name)
    assert r.status_code == 200 and r.content == FILES[name]
    assert r.headers["content-type"] == TYPES[name]
    assert r.headers["accept-ranges"] == "bytes" and r.headers["content-length"] == str(len(FILES[name]))
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
    assert "media-src 'self'" in r.headers["content-security-policy"]


def test_disposition_names_the_file_in_utf8(project):
    with client(project) as c:
        r = get(c, "사진/여행 1.jpg")
    assert r.headers["content-disposition"] == "inline; filename*=UTF-8''%EC%97%AC%ED%96%89%201.jpg"


@pytest.mark.parametrize("header, status, first, last", [
    ("bytes=0-99", 206, 0, 99), ("bytes=1000-", 206, 1000, 1031), ("bytes=-5", 206, 1027, 1031),
    ("bytes=1030-5000", 206, 1030, 1031), ("bytes=-5000", 206, 0, 1031), ("bytes=0-0", 206, 0, 0)])
def test_one_range_is_a_206(project, header, status, first, last):
    with client(project) as c:
        r = get(c, "photo.png", Range=header)
    assert r.status_code == status and r.content == PNG[first:last + 1]
    assert r.headers["content-range"] == f"bytes {first}-{last}/{len(PNG)}"
    assert r.headers["content-length"] == str(last - first + 1) and r.headers["content-type"] == "image/png"


@pytest.mark.parametrize("header", ["bytes=1032-", "bytes=5000-6000", "bytes=-0"])
def test_unsatisfiable_range_is_a_416(project, header):
    with client(project) as c:
        r = get(c, "photo.png", Range=header)
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(PNG)}" and r.content == b""


@pytest.mark.parametrize("header", ["bytes=0-1,5-6", "bytes=5-2", "bytes=-", "bytes=a-b", "items=0-5", "bytes", ""])
def test_several_or_malformed_ranges_give_the_whole_file(project, header):
    with client(project) as c:
        r = get(c, "photo.png", Range=header)
    assert r.status_code == 200 and r.content == PNG and "content-range" not in r.headers


def test_head_has_the_headers_and_no_body(project):
    with client(project) as c:
        r = get(c, "photo.png", method="HEAD")
        part = get(c, "photo.png", method="HEAD", Range="bytes=0-9")
    assert r.status_code == 200 and r.content == b"" and r.headers["content-length"] == str(len(PNG))
    assert r.headers["content-type"] == "image/png" and r.headers["accept-ranges"] == "bytes"
    assert part.status_code == 206 and part.headers["content-range"] == f"bytes 0-9/{len(PNG)}" and part.content == b""


def test_big_file_streams_in_blocks(tmp_path):
    big = PNG + os.urandom(web_media.BLOCK * 2 + 123)
    p = make(tmp_path, {"big.png": big})
    sync(p)
    with client(p) as c:
        assert get(c, "big.png").content == big
        assert get(c, "big.png", Range=f"bytes={web_media.BLOCK - 5}-{web_media.BLOCK * 2 + 5}").content == \
            big[web_media.BLOCK - 5:web_media.BLOCK * 2 + 6]


def test_the_file_is_closed_when_the_body_ends_or_is_dropped(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"x" * 1000)
    for take in (None, 1):
        handle = open(path, "rb")
        body = web_media.pieces(handle, 0, 1000)
        if take:
            next(body)
            body.close()
        else:
            assert b"".join(body) == b"x" * 1000
        assert handle.closed


# --- what is refused ----------------------------------------------------------------------------

def test_a_renamed_page_is_a_415_and_svg_is_never_listed(tmp_path):
    p = make(tmp_path, {"evil.png": b"<html><script>alert(1)</script></html>",
                        "vector.png": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                        "logo.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>', "doc.pdf": b"%PDF-1.4",
                        "song.mp3": b"ID3" + bytes(20), "ok.png": PNG, "swapped.jpg": PNG})
    sync(p)
    assert [x for x, in rows(p, "SELECT path FROM docs.media ORDER BY path")] == \
        ["evil.png", "ok.png", "swapped.jpg", "vector.png"]
    with client(p) as c:
        for name in ("evil.png", "vector.png", "swapped.jpg"):
            r = get(c, name)
            assert (r.status_code, r.json()["code"]) == (415, "bad_type")
        for name in ("logo.svg", "doc.pdf", "song.mp3"):
            assert get(c, name).status_code == 404
        assert get(c, "ok.png").status_code == 200


def test_a_path_not_in_the_table_is_a_404_and_the_disk_is_not_asked(project, tmp_path, monkeypatch):
    (tmp_path / "data" / "later.png").write_bytes(PNG)  # a real file the sync never saw
    (tmp_path / "outside.png").write_bytes(PNG)

    def never(*args):
        raise AssertionError("the disk was asked")

    monkeypatch.setattr(sources, "local_root", never)
    with client(project) as c:
        for path in ("../../etc/passwd", "../outside.png", "/etc/passwd", str(tmp_path / "outside.png"),
                     "photo.png\0", "later.png", "./photo.png", "photo.png/", "", "PHOTO.PNG", "x" * 5000):
            r = get(c, path)
            assert (r.status_code, r.json()["code"]) == (404, "not_found"), path
        for source in ("", "nope", "s\0"):
            assert get(c, "photo.png", source=source).status_code == 404
        assert c.get(f"{API}/media").status_code == 404
        assert c.get("/api/projects/nope/media", params={"source": "s", "path": "photo.png"}).status_code == 404


def test_a_listed_file_that_became_a_link_is_a_404(project, tmp_path):
    other = tmp_path / "other.png"
    other.write_bytes(PNG)
    (tmp_path / "data" / "photo.png").unlink()
    (tmp_path / "data" / "photo.png").symlink_to(other)
    with client(project) as c:
        assert get(c, "photo.png").status_code == 404
        # a folder on the way that became a link
        (tmp_path / "elsewhere").mkdir()
        (tmp_path / "elsewhere" / "여행 1.jpg").write_bytes(FILES["사진/여행 1.jpg"])
        for child in (tmp_path / "data" / "사진").iterdir():
            child.unlink()
        (tmp_path / "data" / "사진").rmdir()
        (tmp_path / "data" / "사진").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
        assert get(c, "사진/여행 1.jpg").status_code == 404
        assert get(c, "clip.mp4").status_code == 200


def test_a_listed_file_that_is_gone_or_became_a_folder_is_a_404(project, tmp_path):
    (tmp_path / "data" / "anim.gif").unlink()
    (tmp_path / "data" / "old.bmp").unlink()
    (tmp_path / "data" / "old.bmp").mkdir()
    with client(project) as c:
        assert get(c, "anim.gif").status_code == 404 and get(c, "old.bmp").status_code == 404


def test_rules_changed_since_the_sync_hide_the_file(project):
    project.save({"sources": [{**project.load()["sources"][0], "exclude": ["photo.png"]}]})
    with client(project) as c:
        assert get(c, "photo.png").status_code == 404 and get(c, "clip.mp4").status_code == 200


def test_size_caps(project, monkeypatch):
    monkeypatch.setattr(web_media, "MAX_IMAGE", len(PNG) - 1)
    monkeypatch.setattr(web_media, "MAX_VIDEO", len(MP4))
    with client(project) as c:
        assert (get(c, "photo.png").status_code, get(c, "photo.png").json()["code"]) == (413, "too_large")
        assert get(c, "clip.mp4").status_code == 200
        monkeypatch.setattr(web_media, "MAX_VIDEO", len(MP4) - 1)
        assert get(c, "clip.webm").status_code == 200 and get(c, "clip.mp4").status_code == 413


def test_a_website_source_has_no_media(project, tmp_path):
    project.save({"sources": [*project.load()["sources"], {"name": "web", "type": "site",
                                                           "url": "https://docs.example.test/", "dir": "web"}]})
    run = duckdb.connect(str(project.warehouse))
    run.execute("INSERT INTO docs.media VALUES ('web', 'photo.png', '.png', 1032)")
    run.close()
    with client(project) as c:
        assert get(c, "photo.png", source="web").status_code == 404
        assert get(c, "photo.png").status_code == 200


def test_before_any_sync_there_is_nothing(tmp_path):
    p = make(tmp_path, FILES)
    with client(p) as c:
        assert get(c, "photo.png").status_code == 404


def test_no_session_and_cross_site(project):
    with client(project) as c:
        assert get(c, "photo.png", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert get(c, "photo.png", **{"Sec-Fetch-Site": "same-origin"}).status_code == 200
        assert get(c, "photo.png", Origin="http://evil.example").status_code == 403
        c.cookies.clear()
        r = get(c, "photo.png")
        assert (r.status_code, r.json()["code"]) == (401, "no_session")
        assert get(c, "photo.png", method="HEAD").status_code == 401


def test_the_route_has_no_listing_and_takes_no_other_method(project):
    with client(project) as c:
        assert c.get(f"{API}/media/").status_code in (404, 405)
        r = c.post(f"{API}/media", params={"source": "s", "path": "photo.png"}, headers={"Origin": BASE}, json={})
        assert r.status_code == 405


def test_the_module_uses_neither_mimetypes_nor_fileresponse():
    text = Path(web_media.__file__).read_text(encoding="utf-8")
    assert "mime" + "types" not in text and "File" + "Response" not in text


# --- a repository clone and git ----------------------------------------------------------------

def test_local_root_never_calls_git_and_reads_a_clone_as_it_is(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sources, "git", lambda *a, **k: calls.append(a))
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    entry = {"name": "api", "type": "github", "url": "https://git.example.test/o/api", "dir": "o-api"}
    p.save({"sources": [entry]})
    assert sources.local_root(p, entry) == p.repos / "o-api" and not (p.repos / "o-api").exists()
    assert sources.local_root(p, {**entry, "dir": "../x"}) is None
    assert sources.local_root(p, {"type": "site", "dir": "x"}) is None
    assert sources.local_root(p, {"type": "folder", "path": str(tmp_path)}) == tmp_path
    clone = p.repos / "o-api" / "docs"
    clone.mkdir(parents=True)
    (clone / "a.png").write_bytes(PNG)
    sync_rows = duckdb.connect(str(p.warehouse))
    sync_rows.execute("CREATE SCHEMA docs; CREATE TABLE docs.media (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT)")
    sync_rows.execute("INSERT INTO docs.media VALUES ('api', 'docs/a.png', '.png', ?)", [len(PNG)])
    sync_rows.close()
    with client(p) as c:
        r = get(c, "docs/a.png", source="api")
        assert r.status_code == 200 and r.content == PNG
        assert get(c, "docs/a.png", source="api", method="HEAD").status_code == 200
    assert calls == []
    (p.repos / "o-api").rename(tmp_path / "gone")
    with client(p) as c:
        assert get(c, "docs/a.png", source="api").status_code == 404
    assert calls == []


# --- bundles ------------------------------------------------------------------------------------

@pytest.fixture
def bundle(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p, sources.add(p, "", "모음", kind="files")


def put(project, source, rel, data):
    return uploads.store(project, source, rel, io.BytesIO(data), len(data))


def test_a_bundle_takes_media_with_the_right_signature(bundle):
    project, source = bundle
    for name, data in FILES.items():
        if name in TYPES:
            assert put(project, source, os.path.basename(name), data)["bytes"] == len(data)
    assert uploads.ACCEPTED >= web_media.MEDIA_EXT
    for name, data in {"a.png": MP4, "b.jpg": PNG, "c.mp4": b"RIFF....WEBP", "d.webm": b"\x1a\x45",
                       "e.webp": b"RIFF\0\0\0\0WAVE" + bytes(10), "f.gif": b"GIF90a" + bytes(9),
                       "g.png": b"<svg/>"}.items():
        with pytest.raises(uploads.Refused, match=uploads.UNSUPPORTED):
            put(project, source, name, data)
    with pytest.raises(uploads.Refused, match=uploads.UNSUPPORTED):
        put(project, source, "vector.svg", b"<svg/>")
    assert not any(p.name.startswith(("a.", "b.", "g.")) for p in uploads.bundle_dir(project, source).iterdir())


def test_the_listing_marks_synced_media_ready(bundle):
    project, source = bundle
    put(project, source, "photo.png", PNG)
    put(project, source, "notes.md", b"hello\n")
    assert {f["path"]: f["state"] for f in uploads.listing(project, source)["files"]} == \
        {"photo.png": "pending", "notes.md": "pending"}
    stats = sync(project)
    assert {f["path"]: f["state"] for f in uploads.listing(project, source)["files"]} == \
        {"photo.png": "ready", "notes.md": "ready"}
    assert rows(project, "SELECT source, path FROM docs.media") == [["모음", "photo.png"]]
    assert stats["skipped"] == 0
    with client(project) as c:
        assert get(c, "photo.png", source="모음").content == PNG


def test_a_quick_sync_lists_new_media_and_makes_the_table_on_an_old_warehouse(bundle):
    project, source = bundle
    put(project, source, "notes.md", b"hello\n")
    sync(project)
    old = duckdb.connect(str(project.warehouse))
    old.execute("DROP TABLE docs.media")  # as built before 0.7b
    old.close()
    assert uploads.listing(project, source)["files"][0]["state"] == "ready"
    put(project, source, "new.png", PNG)
    stats = sync(project, quick=True)
    assert stats["quick"] is True
    assert rows(project, "SELECT path FROM docs.media") == [["new.png"]]
    assert {f["path"]: f["state"] for f in stats["files"]} == {"new.png": "ready"}
    assert rows(project, "SELECT count(*) FROM agents.skipped WHERE path = 'new.png'") == [[0]]
