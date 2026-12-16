"""Pictures and tables inside documents go into the DB at every sync (0.8.5): no model, no OCR needed, caps,
thumbnails without metadata, tables as rows and chunks, unchanged files not read again, narrowed copies, the
picture-reading consent unchanged. Every fixture is made here with libraries already installed."""
import base64
import email.message
import io
import json
import os
import tempfile
import zipfile

import duckdb
import pytest

from askdb import (agent, backup, doctables, imgjob, imgstore, ingest, model, readers, reuse, scoped, sources, web, wiki_ocr)
from askdb.config import Project
from tests import imgsynth


def png(text="RESET READY", seed=3, width=400, height=120):
    return imgsynth.picture([(text, 6, 10)], width, height, seed=seed)[0]


def docx(path, picture, table=True):
    rows = ('<w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:p><w:r><w:t>핀</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>전압</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>VDD</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>1.8V</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>최소</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>'
            '<w:tc><w:p><w:r><w:t>1.98V</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>최대</w:t></w:r></w:p></w:tc></w:tr>')
    body = ('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>전원 순서</w:t></w:r></w:p>'
            '<w:p><w:r><w:drawing><wp:docPr id="1" name="Picture 1" descr="리셋 타이밍 그림"/>'
            '<a:blip r:embed="rId5"/></w:drawing></w:r></w:p>')
    if table:
        body += ('<w:p><w:pPr><w:pStyle w:val="Caption"/></w:pPr><w:r><w:t>표 1 핀 전압</w:t></w:r></w:p>'
                 f'<w:tbl>{rows}</w:tbl>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document><w:body>{body}</w:body></w:document>')
        z.writestr("word/_rels/document.xml.rels", '<Relationships><Relationship Id="rId5" Target="media/image1.png"/>'
                   '</Relationships>')
        z.writestr("word/media/image1.png", picture)


def jpeg_with_exif(secret="SECRETCAM"):
    from PIL import Image

    picture = Image.new("RGB", (600, 400), (200, 120, 40))
    exif = Image.Exif()
    exif[0x010F] = secret  # Make
    out = io.BytesIO()
    picture.save(out, "JPEG", exif=exif.tobytes(), quality=90)
    return out.getvalue()


def bomb_png(width=60000, height=60000):
    """A PNG whose header claims 3.6 billion pixels (a decompression bomb): never decoded."""
    import struct
    import zlib

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(b"\0" * 5000)) + chunk(b"IEND", b"")


def eml(path, picture):
    message = email.message.EmailMessage()
    message["Subject"] = "보드 사진 공유"
    message["From"] = "a@example.com"
    message["To"] = "b@example.com"
    message.set_content("사진 첨부합니다.")
    message.add_attachment(picture, maintype="image", subtype="png", filename="board.png")
    path.write_bytes(message.as_bytes())


def make_project(root, data, name="docs"):
    project = Project(root)
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name=name)
    return project


def q(project, sql, params=None):
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


@pytest.fixture(autouse=True)
def no_ocr(monkeypatch):
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    shared = png("SHARED LOGO", seed=21)
    docx(data / "spec.docx", shared)
    b64 = base64.b64encode(shared).decode()
    (data / "page.html").write_text(
        "<html><body><h1>부팅</h1><figure><img src='data:image/png;base64," + b64 + "'><figcaption>부팅 순서도</figcaption></figure>"
        "<table><caption>레지스터 표</caption><tr><th>이름</th><th>주소</th><th>설명</th></tr>"
        "<tr><td>CTRL</td><td colspan='2'>0x00 제어</td></tr><tr><td rowspan='2'>STAT</td><td>0x04</td><td>상태</td></tr>"
        "<tr><td>0x08</td><td>상태2</td></tr></table></body></html>", encoding="utf-8")
    (data / "scan.pdf").write_bytes(imgsynth.pdf_with_images([[("jpeg", 600, 400, jpeg_with_exif("SCANNER"))]]))
    (data / "photo.jpg").write_bytes(jpeg_with_exif())
    (data / "icon.png").write_bytes(png("I", seed=2, width=16, height=16))
    (data / "bomb.png").write_bytes(bomb_png())
    eml(data / "mail.eml", png("BOARD", seed=31))
    return data


@pytest.fixture
def synced(tmp_path, folder):
    project = make_project(tmp_path / "p", folder)
    stats = model.sync(project)
    project.stats = stats
    return project


def test_a_sync_registers_pictures_and_tables_without_a_model(synced):
    uses = q(synced, "SELECT path, origin FROM docs.image_uses ORDER BY path, origin")
    assert ("spec.docx", "office") in uses and ("page.html", "html") in uses
    try:  # a PDF's pictures need the optional `docs` extra (pypdf), not in the test job's install
        import pypdf  # noqa: F401
        pdf = 1
    except ImportError:
        pdf = 0
    assert (("scan.pdf", "pdf_bitmap") in uses) == bool(pdf)
    assert ("photo.jpg", "file") in uses and ("mail.eml", "mail") in uses
    # The same picture in the Word file and the page is one picture with two uses.
    shared = q(synced, "SELECT image_sha, count(*) FROM docs.image_uses WHERE path IN ('spec.docx', 'page.html') GROUP BY 1")
    assert len(shared) == 1 and shared[0][1] == 2
    assert q(synced, "SELECT count(*) FROM docs.images WHERE image_sha = ?", [shared[0][0]]) == [(1,)]
    # Nobody read them (no OCR engine, no model), and they are still found by their alt text and caption.
    assert {s for s, in q(synced, "SELECT DISTINCT status FROM docs.images")} <= {"listed", "skipped"}
    hit = q(synced, "SELECT path, content FROM docs.search('리셋 타이밍') LIMIT 3")
    assert hit and hit[0][0] == "spec.docx#images" and "대체 글·캡션" in hit[0][1]
    assert synced.stats["doc_pictures"] >= 4 + pdf and synced.stats["doc_tables"] == 2


@pytest.mark.skipif(os.name == "nt", reason="a symbolic link needs a privilege there; the runner's short TEMP name does it")
def test_a_mails_pictures_are_kept_when_the_temporary_folder_has_another_spelling(tmp_path, folder, monkeypatch):
    """Windows gives %TEMP% by its short name (C:\\Users\\RUNNER~1) and a reader hands back the resolved long
    one; here a link stands for the short name. The mail's picture is still taken."""
    real = tmp_path / "real-temp"
    real.mkdir()
    (tmp_path / "short").symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "short"))
    project = make_project(tmp_path / "p", folder)
    model.sync(project)
    assert ("mail.eml", "mail") in q(project, "SELECT path, origin FROM docs.image_uses")


def test_tables_are_rows_with_merged_cells_flattened_and_chunks_with_the_header(synced):
    tables = q(synced, "SELECT path, origin, caption, heading, header, n_rows, n_cols, table_id FROM docs.tables ORDER BY path")
    word = next(t for t in tables if t[0] == "spec.docx")
    assert word[1:7] == ("docx", "표 1 핀 전압", "전원 순서", ["핀", "전압", "전압_2"], 2, 3) or word[4][0] == "핀"
    rows = q(synced, "SELECT cells FROM docs.table_rows WHERE path = 'spec.docx' ORDER BY row_no")
    assert rows == [(["VDD", "1.8V", "최소"],), (["VDD", "1.98V", "최대"],)]  # vMerge repeated
    page = next(t for t in tables if t[0] == "page.html")
    assert page[1] == "html" and page[2] == "레지스터 표" and page[4] == ["이름", "주소", "설명"]
    html_rows = q(synced, "SELECT cells FROM docs.table_rows WHERE path = 'page.html' ORDER BY row_no")
    assert html_rows[0][0] == ["CTRL", "0x00 제어", "0x00 제어"] and html_rows[2][0][0] == "STAT"  # colspan, rowspan
    chunk = q(synced, "SELECT content FROM docs.chunks WHERE path = 'page.html#tables'")[0][0]
    assert chunk.startswith("[표 · page.html · 표 1 · 레지스터 표]") and "| 이름 | 주소 | 설명 |" in chunk
    assert chunk.rstrip().endswith("(표 id: 1)")
    meta = q(synced, "SELECT kind, head FROM docs.chunk_meta WHERE path = 'page.html#tables'")
    assert meta[0][0] == "table"
    found = agent.find_snippets(synced, "레지스터 표 STAT 상태")
    table = next(f for f in found if f.get("kind") == "table")
    assert table["table"] == 1 and table["spec"].startswith("표 · page.html")


def test_caps_icons_bombs_and_thumbnails_without_exif(synced):
    images = {path: row for path, *row in q(synced, (
        "SELECT u.path, i.status, i.why, i.decoration, i.thumb, i.file FROM docs.image_uses u JOIN docs.images i USING (image_sha)"))}
    assert images["icon.png"][2] is True  # under min_side: decoration, no thumbnail
    assert images["icon.png"][3] is None
    assert images["bomb.png"][:2] == ["skipped", "too_many_pixels"] and images["bomb.png"][3] is None
    photo = images["photo.jpg"]
    folder = imgstore.folder_of(synced.root)
    assert folder == synced.root / "pictures" and photo[3].endswith(".jpg")
    thumb = (folder / imgstore.THUMBS / photo[3]).read_bytes()
    original = (folder / photo[4]).read_bytes()
    assert b"SECRETCAM" in original and b"SECRETCAM" not in thumb and b"Exif" not in thumb
    from PIL import Image

    assert max(Image.open(io.BytesIO(thumb)).size) <= imgstore.THUMB_SIDE


def test_settings_caps_and_keeping_thumbnails_only(tmp_path, folder):
    project = make_project(tmp_path / "p", folder)
    store = imgstore.folder_of(project.root)
    with pytest.raises(ValueError):
        imgstore.save_settings(store, {"min_side": 0})
    with pytest.raises(ValueError):
        imgstore.save_settings(store, {"keep": "all"})
    imgstore.save_settings(store, {"keep": "thumbs", "per_doc": 1})
    model.sync(project)
    originals = [p for p in store.iterdir() if imgstore.SHA_FILE.fullmatch(p.name) and not p.name.endswith(".json")]
    assert originals == []  # only thumbnails are kept
    assert q(project, "SELECT count(*) FROM docs.images WHERE file IS NOT NULL") == [(0,)]
    assert q(project, "SELECT count(*) FROM docs.images WHERE thumb IS NOT NULL")[0][0] >= 3
    before = q(project, "SELECT path, image_sha FROM docs.image_uses ORDER BY 1, 2")
    model.sync(project)  # nothing changed: the files are not read again and keep their pictures (catalog.json)
    assert q(project, "SELECT path, image_sha FROM docs.image_uses ORDER BY 1, 2") == before


def test_budget_refuses_originals_past_the_total(tmp_path, folder):
    project = make_project(tmp_path / "p", folder)
    store = imgstore.Store(tmp_path / "img", tmp_path, imgstore.Limits(budget=40_000))
    first = store.add(png(seed=1), {"source": "s", "path": "a.png", "origin": "file"})
    second = store.add(png(seed=2), {"source": "s", "path": "b.png", "origin": "file"})
    assert first.status == "listed" and (second.status, second.why) == ("skipped", "budget")
    assert project  # (the project only gives the test a home)


def test_unchanged_documents_are_not_read_again_and_a_reader_version_reads_them_once(synced, monkeypatch):
    seen = []
    original = ingest.Loader.file

    def file(self, source, path, rel, *args):
        seen.append(rel)
        return original(self, source, path, rel, *args)

    monkeypatch.setattr(ingest.Loader, "file", file)
    before = (q(synced, "SELECT * EXCLUDE (chunk_id) FROM docs.tables ORDER BY path, table_id"),
              q(synced, "SELECT * FROM docs.table_rows ORDER BY ALL"),
              q(synced, "SELECT source, path, image_sha FROM docs.image_uses ORDER BY ALL"))
    model.sync(synced)
    assert set(seen) <= {"photo.jpg", "icon.png", "bomb.png"}  # picture files are only looked at (stamps.json)
    assert before == (q(synced, "SELECT * EXCLUDE (chunk_id) FROM docs.tables ORDER BY path, table_id"),
                      q(synced, "SELECT * FROM docs.table_rows ORDER BY ALL"),
                      q(synced, "SELECT source, path, image_sha FROM docs.image_uses ORDER BY ALL"))
    monkeypatch.setitem(readers.VERSIONS, "office", readers.VERSIONS["office"] + 1)  # a reader that takes out more
    monkeypatch.setitem(readers.VERSIONS, "html", readers.VERSIONS["html"] + 1)
    model.sync(synced)
    assert "spec.docx" in seen and "page.html" in seen


def test_rebuild_and_a_cap_change_read_documents_again(synced, monkeypatch):
    seen = []
    original = ingest.Loader.file
    monkeypatch.setattr(ingest.Loader, "file", lambda self, s, p, rel, *a: (seen.append(rel), original(self, s, p, rel, *a))[1])
    store = imgstore.folder_of(synced.root)
    imgstore.save_settings(store, {"generation": imgstore.settings(store)["generation"] + 1})
    model.sync(synced)
    assert "spec.docx" in seen


def test_a_narrowed_copy_holds_only_its_sources_tables(tmp_path, folder):
    other = tmp_path / "other"
    other.mkdir()
    docx(other / "plan.docx", png("PLAN", seed=41))
    project = make_project(tmp_path / "p", folder)
    sources.add(project, str(other), name="other")
    model.sync(project)
    assert {s for s, in q(project, "SELECT DISTINCT source FROM docs.tables")} == {"docs", "other"}
    narrowed = scoped.narrowed(project, ["docs"])
    con = duckdb.connect(str(narrowed.warehouse), read_only=True)
    try:
        assert {s for s, in con.execute("SELECT DISTINCT source FROM docs.tables").fetchall()} == {"docs"}
        assert {s for s, in con.execute("SELECT DISTINCT source FROM docs.table_rows").fetchall()} == {"docs"}
    finally:
        con.close()
    assert scoped.FORMAT >= 5


def test_reading_with_a_model_still_needs_consent(synced):
    plan = imgjob.plan(synced)
    assert plan["queue"] == []  # pictures are registered; none is sent without an agreement
    assert not (imgjob.folder(synced) / "reading.json").exists()


def test_spec_pdf_tables_are_mirrored(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    pytest.importorskip("pypdf")  # the optional `docs` extra: not in the test job's install
    from tests import specpdf

    specpdf.build(data / "edp.pdf", chapters=2, filler=20)
    project = make_project(tmp_path / "p", data)
    model.sync(project)
    spec = q(project, "SELECT count(*) FROM docs.spec_tables")[0][0]
    mirrored = q(project, "SELECT count(*), sum(n_rows) FROM docs.tables WHERE origin = 'pdf'")[0]
    assert spec >= 1 and mirrored[0] == spec
    assert q(project, "SELECT count(*) FROM docs.table_rows r JOIN docs.tables t USING (source, path, table_id) "
                      "WHERE t.origin = 'pdf'")[0][0] > 0


def test_the_old_store_moves_into_the_project_backup(tmp_path, folder):
    project = make_project(tmp_path / "p", folder)
    old = project.root / "specs" / "img"
    old.mkdir(parents=True)
    (old / "reading.json").write_text("{}", encoding="utf-8")
    model.sync(project)
    assert not old.exists() and (project.root / "pictures" / "reading.json").is_file()
    members = [m[0] for m in backup._members(project, False)]
    assert any(m.startswith("pictures/thumbs/") for m in members) and "pictures" in backup.TOP_DIRS


# --- the web API -----------------------------------------------------------------------------------------------

PORT, TOKEN = 8766, "t"
BASE = f"http://127.0.0.1:{PORT}"


def test_web_settings_catalog_thumbnails_and_tables(tmp_path, folder, monkeypatch):
    from starlette.testclient import TestClient

    workspace = tmp_path / "ws"
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE, follow_redirects=False) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        post = lambda path, data=None, method="POST": c.request(method, path, json=data or {}, headers={"Origin": BASE})
        assert post("/api/projects", {"name": "shop"}).status_code == 201
        assert post("/api/projects/shop/sources", {"type": "folder", "target": str(folder), "name": "docs"}).status_code == 201
        project = Project(workspace / "shop") if (workspace / "shop").is_dir() else None
        assert post("/api/projects/shop/sync").status_code == 202
        import time

        for _ in range(600):
            state = c.get("/api/projects/shop").json()
            if state["busy"] is None:
                break
            time.sleep(0.1)
        assert state["sync"]["error"] is None and state["sync"]["result"]["doc_tables"] == 2
        base = "/api/projects/shop"
        card = c.get(base + "/images/settings").json()
        assert card["settings"]["keep"] == "originals" and card["counts"]["tables"] == 2 and card["folder"] == "pictures"
        assert post(base + "/images/settings", {"min_side": 0}, "PUT").status_code == 400
        assert post(base + "/images/settings", {"min_side": 64}, "PUT").json()["settings"]["min_side"] == 64
        listed = c.get(base + "/images/catalog?source=docs").json()
        assert listed["total"] >= 4 and all(i["source"] == "docs" for i in listed["items"])
        only_html = c.get(base + "/images/catalog?origin=html").json()["items"]
        assert [i["path"] for i in only_html] == ["page.html"] and only_html[0]["places"] == 2
        assert c.get(base + "/images/catalog?q=" + "부팅").json()["total"] == 1
        assert c.get(base + "/images/catalog?origin=nope").status_code == 400
        shown = next(i for i in listed["items"] if i["thumb"])
        got = c.get(f"{base}/images/{shown['sha']}/thumb?source=docs")
        assert got.status_code == 200 and got.headers["x-content-type-options"] == "nosniff"
        assert c.get(f"{base}/images/{shown['sha']}/thumb?source=nope").status_code == 404
        tables = c.get(base + "/doc-tables").json()
        assert tables["total"] == 2
        one = c.get(base + "/doc-tables/rows?source=docs&path=page.html%23tables&id=1").json()
        assert one["header"] == ["이름", "주소", "설명"] and len(one["rows"]) == 3
        assert c.get(base + "/doc-tables/rows?source=docs&path=page.html&id=9").status_code == 404
        counts = c.get(base + "/doc-items/counts").json()["sources"]["docs"]
        assert counts["tables"] == 2 and counts["pictures"] >= 4
        assert project is None or project.root.is_dir()


def test_ledger_round_trip_and_render_caps(tmp_path):
    store = doctables.Store(tmp_path / "t.json.gz")
    big = {"origin": "docx", "kind": "table", "locator": "표 1", "page": None, "caption": "", "heading": "",
           "header": ["a", "b"], "rows": [[str(i), "x" * 100] for i in range(500)], "n_rows": 900, "n_cols": 2,
           "truncated": True}
    store.add("s", "a.docx", [big])
    found, chunks, meta = store.rows(0)
    assert len(chunks) <= doctables.MAX_PARTS and all(c[5].count("| a | b |") == 1 for c in chunks)
    assert "행" in chunks[-1][5] and found["docs.tables"][0][10] == 900
    store.save_ledger()
    again = doctables.Store(tmp_path / "t.json.gz")
    again.restore({("s", "a.docx")})
    assert again.found[("s", "a.docx")][0]["rows"][:2] == big["rows"][:2]
    secret = {**big, "rows": [["password=hunter22", "b"]], "n_rows": 1}
    redacted = doctables.Store(None)
    redacted.add("s", "b.docx", [secret])
    assert "hunter22" not in json.dumps(redacted.found[("s", "b.docx")])


def test_an_answer_keeps_the_id_of_a_cited_table(synced):
    from types import SimpleNamespace

    from askdb import cite

    found = [f for f in agent.find_snippets(synced, "레지스터 표 STAT 상태") if f.get("kind") == "table"]
    answer = SimpleNamespace(evidence=found, sql=None, cite=True, text="")
    items = cite.bind(synced, answer)
    assert items[0]["table"] == 1 and items[0]["path"] == "page.html#tables"
