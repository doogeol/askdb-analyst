"""Pictures of the wiki (design wiki editor §7, §10): sniffing, header sizes, names, caps, serving."""
import contextlib
import os
import struct
import zlib

import pytest
from starlette.testclient import TestClient

from askdb import backup, wiki, wiki_assets as assets, wiki_fs, web
from askdb.config import Project


def png(width=3, height=2, extra=b""):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + b"\x10\x20\x30" * min(width, 4)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(row * min(height, 4))) + chunk(b"IEND", b"") + extra)


def jpg(width=5, height=4):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return (b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            + b"\xff\xff" + sof + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd9")


def gif(width=7, height=6):
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00;"


def webp_lossy(width=9, height=8):
    body = b"\x10\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00" * 4
    chunk = b"VP8 " + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def webp_lossless(width=11, height=10):
    bits = (width - 1) | ((height - 1) << 14)
    body = b"\x2f" + struct.pack("<I", bits) + b"\x00" * 4
    chunk = b"VP8L" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def webp_extended(width=13, height=12):
    body = b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


SAMPLES = [("png", png(), (3, 2)), ("jpg", jpg(), (5, 4)), ("gif", gif(), (7, 6)),
           ("webp", webp_lossy(), (9, 8)), ("webp", webp_lossless(), (11, 10)),
           ("webp", webp_extended(), (13, 12))]


@pytest.fixture
def project(tmp_path):
    made = Project(tmp_path / "ws" / "shop")
    made.init()
    return made


def age(project, days=2):
    """Pictures older than the 24 hours `unused` spares."""
    for e in (project.wiki / "assets").iterdir():
        os.utime(e, (e.stat().st_atime, e.stat().st_mtime - days * 86400))


def listing(project):
    return sorted(os.listdir(project.wiki / "assets"))


@pytest.mark.parametrize("ext,data", [("png", png()), ("jpg", jpg()), ("gif", gif()), ("webp", webp_lossy())])
def test_sniff_accepts_the_four_kinds(ext, data):
    assert assets.sniff(data[:16]) == ext


@pytest.mark.parametrize("data", [
    b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<?xml version='1.0'?><svg/>", b"<!DOCTYPE html><html>",
    b"just text", b"", b"BM" + b"\x00" * 20, b"RIFF\x00\x00\x00\x00WAVE", b"\x89PNG", b"GIF87"])
def test_svg_html_and_text_are_refused(project, data):
    assert assets.sniff(data) is None
    with pytest.raises(wiki.WikiError) as caught:
        assets.store(project, data)
    assert (caught.value.status, caught.value.code) == (415, "not_image")
    assert str(caught.value) == "그림 파일(PNG, JPG, GIF, WebP)만 넣을 수 있습니다."
    assert not (project.wiki / "assets").exists()


def test_the_extension_and_client_type_are_ignored(project):
    # store() takes the bytes only: a PNG stays a PNG whatever it was called, text stays refused.
    made = assets.store(project, png())
    assert made["name"].endswith(".png") and made["type"] == "image/png"
    made = assets.store(project, jpg())
    assert made["name"].endswith(".jpg") and made["type"] == "image/jpeg"
    with pytest.raises(wiki.WikiError):
        assets.store(project, b"<svg/>" + png())


@pytest.mark.parametrize("ext,data,size", SAMPLES)
def test_dimensions(ext, data, size):
    assert assets.dimensions(data, ext) == size
    for cut in range(0, 41):  # a header cut at every length is unreadable, never an exception
        got = assets.dimensions(data[:cut], ext)
        assert got is None or got == size
        if cut < 10:
            assert got is None


@pytest.mark.parametrize("ext,data", [(e, d) for e, d, _ in SAMPLES])
def test_dimensions_of_damaged_input_is_none(ext, data):
    assert assets.dimensions(b"", ext) is None
    assert assets.dimensions(b"\x00" * 64, ext) is None
    assert assets.dimensions(b"\xff" * 5000, ext) is None
    assert assets.dimensions(data, "svg") is None
    if ext != "gif":  # a GIF's size sits in its first ten bytes
        assert assets.dimensions(data[:12] + b"\xff" * 40, ext) is None


def test_zero_sizes_are_none():
    assert assets.dimensions(png(0, 5), "png") is None
    assert assets.dimensions(gif(4, 0), "gif") is None
    assert assets.dimensions(jpg(0, 3), "jpg") is None
    assert assets.dimensions(webp_lossy(0, 3), "webp") is None


def test_jpeg_walks_markers_safely():
    pad = b"\xff\xe1" + struct.pack(">H", 6) + b"abcd"
    assert assets.dimensions(b"\xff\xd8" + b"\xff\xd0\xff\x01" + pad + jpg()[2:], "jpg") == (5, 4)
    assert assets.dimensions(b"\xff\xd8" + b"\xff\xe1\x00\x01" + jpg()[2:], "jpg") is None  # length < 2
    assert assets.dimensions(b"\xff\xd8" + b"\xff\xd0" * 20000, "jpg") is None  # marker cap
    assert assets.dimensions(b"\xff\xd8\xff\xda\x00\x02", "jpg") is None  # scan before any frame


def test_a_bomb_is_refused_by_its_header(project):
    bomb = png(100000, 100000)
    assert len(bomb) < 200
    with pytest.raises(wiki.WikiError) as caught:
        assets.store(project, bomb)
    assert (caught.value.status, caught.value.code) == (413, "too_large")
    assert str(caught.value) == "그림이 너무 큽니다 (10 MB까지)."
    with pytest.raises(wiki.WikiError) as caught:  # 8000 x 8000 = 64 megapixels
        assets.store(project, png(8000, 8000))
    assert caught.value.code == "too_large"
    with pytest.raises(wiki.WikiError) as caught:  # unreadable size
        assets.store(project, png(0, 0))
    assert (caught.value.status, caught.value.code) == (400, "bad_image")
    assert str(caught.value) == "그림 파일을 읽을 수 없습니다."
    assert not (project.wiki / "assets").exists() or listing(project) == []


def test_names_are_content_addressed(project):
    first = assets.store(project, png())
    again = assets.store(project, png())
    other = assets.store(project, png(4, 4))
    assert first == again and first["name"] != other["name"]
    assert assets.NAME.fullmatch(first["name"])
    assert (first["width"], first["height"], first["bytes"]) == (3, 2, len(png()))
    path = project.wiki / "assets" / first["name"]
    stamp = path.stat().st_mtime_ns
    assets.store(project, png())
    assert path.stat().st_mtime_ns == stamp  # one file, not rewritten
    assert len(listing(project)) == 2  # no temporary left behind
    assert assets.usage(project) == {"count": 2, "bytes": len(png()) + len(png(4, 4))}
    assert assets.opened(project, first["name"]) == (png(), "image/png")


def test_caps_one_and_total(project, monkeypatch):
    monkeypatch.setattr(assets, "MAX_IMAGE", len(png()) - 1)
    with pytest.raises(wiki.WikiError) as caught:
        assets.store(project, png())
    assert (caught.value.status, caught.value.code) == (413, "too_large")
    monkeypatch.setattr(assets, "MAX_IMAGE", 10_000_000)
    monkeypatch.setattr(assets, "MAX_FILES", 2)
    assets.store(project, png(1, 1))
    assets.store(project, png(2, 2))
    assets.store(project, png(2, 2))  # already there: no new file, so no refusal
    with pytest.raises(wiki.WikiError) as caught:
        assets.store(project, png(3, 3))
    assert (caught.value.status, caught.value.code) == (409, "full")
    assert str(caught.value) == "그림·HTML 저장 공간(500 MB)이 가득 찼습니다. 휴지통에서 쓰지 않는 그림·HTML을 정리하세요."
    assert len(listing(project)) == 2
    monkeypatch.setattr(assets, "MAX_FILES", 5000)
    monkeypatch.setattr(assets, "MAX_TOTAL", assets.usage(project)["bytes"] + 10)
    with pytest.raises(wiki.WikiError) as caught:
        assets.store(project, png(5, 5))
    assert caught.value.code == "full"


def test_refuses_a_linked_assets_folder(project, tmp_path):
    wiki.folder_for(project, "index")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        os.symlink(elsewhere, project.wiki / "assets", target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(wiki.WikiError):
        assets.store(project, png())
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("bad", [
    "../../project.yaml", "..%2f..%2fx.png", "a/../b.png", "0123456789abcdef0123.svg",
    "0123456789abcdef0123.PNG", "0123456789ABCDEF0123.png", "0123456789abcdef012.png",
    "0123456789abcdef01234.png", "0123456789abcdef0123.png/", "0123456789abcdef0123.png\n", "", "link"])
def test_serve_refuses_unlisted_names(project, bad, tmp_path):
    made = assets.store(project, png())
    folder = project.wiki / "assets"
    secret = tmp_path / "secret.png"
    secret.write_bytes(png(9, 9))
    try:
        os.symlink(secret, folder / "link")
        os.symlink(secret, folder / ("0123456789abcdef0123.png"))
    except OSError:
        pass
    with pytest.raises(wiki.NotFound) as caught:
        assets.opened(project, bad)
    assert str(caught.value) == "그림을 찾을 수 없습니다."
    assert assets.opened(project, made["name"])[1] == "image/png"
    assert assets.usage(project)["count"] == 1  # a link is not a stored picture


def test_a_listed_name_that_is_a_link_is_not_served(project, tmp_path):
    wiki.folder_for(project, "index")
    (project.wiki / "assets").mkdir()
    secret = tmp_path / "secret.png"
    secret.write_bytes(png(9, 9))
    name = "0123456789abcdef0123.png"
    try:
        os.symlink(secret, project.wiki / "assets" / name)
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(wiki.NotFound):
        assets.opened(project, name)


def test_a_swapped_file_is_not_served(project):
    made = assets.store(project, png())
    (project.wiki / "assets" / made["name"]).write_bytes(b"<svg onload=alert(1)/>")
    with pytest.raises(wiki.NotFound):
        assets.opened(project, made["name"])
    big = assets.store(project, jpg())
    (project.wiki / "assets" / big["name"]).write_bytes(png())  # a PNG under a .jpg name
    with pytest.raises(wiki.NotFound):
        assets.opened(project, big["name"])


def test_assets_are_not_indexed(project):
    made = assets.store(project, png())
    assert all(made["name"] not in page.rel for page in wiki.pages(project))
    assert wiki.pages(project) == []
    assert not any(p.suffix == ".md" for p in (project.wiki / "assets").iterdir())


def test_unused_names_only_what_nothing_mentions(project):
    used, lost, kept = (assets.store(project, png(n, n))["name"] for n in (1, 2, 3))
    wiki.folder_for(project, "index")
    (project.wiki / "index.md").write_text(f"# x\n![a](assets/{used})\n", encoding="utf-8")
    trash = project.wiki / ".trash" / "2026" / "one"
    trash.mkdir(parents=True)
    (trash / "old.md").write_text(f"![b](assets/{kept})", encoding="utf-8")
    age(project)
    assert assets.unused(project) == [lost]


def test_unused_images_keep_draft_and_recent_ones(project):
    draft, recent, lost = (assets.store(project, png(n, n))["name"] for n in (1, 2, 3))
    age(project)
    fresh = assets.store(project, png(4, 4))["name"]  # just stored: spared for a day
    note = wiki_fs.new_note(project, "", "메모")
    wiki_fs.draft_put(project, note, "x" * 8, f"![a](assets/{draft})")
    assert assets.unused(project) == sorted([recent, lost])
    assert fresh not in assets.unused(project)
    assert assets.unused_summary(project)["count"] == 2


# --- the routes ---------------------------------------------------------------------------------

PORT, TOKEN = 8765, "tok"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/wiki"
OCTETS = {"Origin": BASE, "Content-Type": "application/octet-stream"}


@contextlib.contextmanager
def client(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.get(API)
        yield c


def upload(c, data, headers=None):
    return c.post(API + "/assets", content=data, headers=headers or OCTETS)


def test_serve_headers(project):
    with client(project) as c:
        made = upload(c, png()).json()
        reply = c.get(f"{API}/assets/{made['name']}", headers={"Range": "bytes=0-3"})
        assert reply.status_code == 200 and reply.content == png()
        assert reply.headers["content-type"] == "image/png"
        assert reply.headers["x-content-type-options"] == "nosniff"
        assert reply.headers["content-security-policy"] == "default-src 'none'; sandbox; frame-ancestors 'none'"
        assert reply.headers["content-disposition"] == "inline"
        assert reply.headers["cross-origin-resource-policy"] == "same-origin"
        assert reply.headers["cache-control"] == "private, max-age=86400, immutable"
        names = [k.lower() for k, _ in reply.headers.multi_items()]
        assert names.count("content-security-policy") == 1 and names.count("cache-control") == 1
        assert "content-range" not in names and "accept-ranges" not in names
        missing = c.get(f"{API}/assets/{'0' * 20}.png")  # an error keeps the page's own headers
        assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
        assert c.get(f"{API}/assets/..%2fproject.yaml").status_code == 404
        assert c.get(f"{API}/assets/{made['name'].upper()}").status_code == 404


def test_upload_refusals_over_the_route(project):
    with client(project) as c:
        reply = upload(c, b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        assert (reply.status_code, reply.json()["code"]) == (415, "not_image")
        assert upload(c, png(), {"Origin": BASE, "Content-Type": "image/png"}).status_code == 415
        assert upload(c, png(), {"Origin": BASE, "Content-Type": "application/json"}).status_code == 415
        reply = upload(c, b"\x89PNG\r\n\x1a\n" + b"\x00" * assets.MAX_IMAGE)
        assert (reply.status_code, reply.json()["code"]) == (413, "too_large")
        assert upload(c, png(100000, 100000)).status_code == 413
        assert upload(c, png(0, 0)).status_code == 400
        assert not (project.wiki / "assets").exists()
        reply = upload(c, png())
        assert reply.status_code == 201
        assert reply.json() == {"name": reply.json()["name"], "type": "image/png", "width": 3, "height": 2,
                                "bytes": len(png())}


def test_upload_works_during_a_sync(project):
    with client(project) as c:
        c.app.state.hubs["shop"].sync["running"] = True
        try:
            assert upload(c, png()).status_code == 201
            assert upload(c, png()).status_code == 201
        finally:
            c.app.state.hubs["shop"].sync["running"] = False
        assert len(listing(project)) == 1


def test_unused_images_go_to_trash_not_away(project):
    used = assets.store(project, png(1, 1))["name"]
    gone = [assets.store(project, png(n, n))["name"] for n in (2, 3)]
    wiki.folder_for(project, "index")
    (project.wiki / "index.md").write_text(f"![a](assets/{used})", encoding="utf-8")
    age(project)
    with client(project) as c:
        assert c.get(API + "/trash").json()["unused"] == {"count": 2, "bytes": len(png(2, 2)) + len(png(3, 3))}
        reply = c.post(API + "/trash/unused", json={}, headers={"Origin": BASE})
        body = reply.json()
        assert reply.status_code == 200 and body["count"] == 2 and body["id"]
        assert listing(project) == [used]
        shown = c.get(API + "/trash").json()
        assert shown["unused"] == {"count": 0, "bytes": 0}
        item = shown["items"][0]
        assert (item["type"], item["title"], item["id"]) == ("images", "쓰지 않는 그림·HTML 2개", body["id"])
        assert sorted(os.listdir(project.wiki / ".trash" / body["id"] / "payload")) == sorted(gone)
        assert c.post(API + "/trash/unused", json={}, headers={"Origin": BASE}).json()["count"] == 0
        # a stored picture of the same name is left alone; a stray entry in the payload is not restored
        payload = project.wiki / ".trash" / body["id"] / "payload"
        (payload / "notes.txt").write_text("x", encoding="utf-8")
        (project.wiki / "assets" / gone[0]).write_bytes(png(2, 2))
        reply = c.post(f"{API}/trash/{body['id']}/restore", json={}, headers={"Origin": BASE})
        assert reply.status_code == 200 and reply.json() == {"path": "assets"}
        assert listing(project) == sorted([used, *gone])
        assert not (project.wiki / ".trash" / body["id"]).exists()
        assert assets.opened(project, gone[1])[0] == png(3, 3)


def test_the_sweep_is_refused_while_a_build_runs(project):
    assets.store(project, png())
    with client(project) as c:
        c.app.state.hubs["shop"].wiki = {"running": True}
        reply = c.post(API + "/trash/unused", json={}, headers={"Origin": BASE})
        assert reply.status_code == 409 and listing(project) != []


def test_assets_survive_backup_and_restore(project, tmp_path):
    made = assets.store(project, png())
    kept_swept = assets.store(project, jpg())
    age(project)
    wiki_fs.sweep(project)  # both unused: they sit in the trash, with the rest of wiki/
    again = assets.store(project, png())
    path = backup.create(project, "manual", False)
    backup.restore(tmp_path / "ws", path.name, "copy")
    copy = Project(tmp_path / "ws" / "copy")
    assert assets.opened(copy, made["name"]) == (png(), "image/png")
    assert again["name"] == made["name"]
    assert (copy.wiki / ".trash").is_dir() and kept_swept["name"] not in listing(copy)
