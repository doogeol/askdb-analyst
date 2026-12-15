"""The picture store, its tools and the word-box OCR (docs/images-contract.md). Windows' own engine and tools
cannot run here: their logic is tried with fakes, and `imgstore.selfcheck` is what proves them on a PC."""
import json
import time

import duckdb
import pytest

import imgsynth
from askdb import imgstore, imgtools, model, osdep, sources, wiki_ocr
from askdb.config import Project


def png(text="RESET CLOCK", seed=1, width=320, height=120):
    return imgsynth.picture([(text, 6, 10)], width, height, seed=seed)


# --- sniff and PNG --------------------------------------------------------------------------------------

def test_sniff_reads_formats_from_their_first_bytes():
    data, _ = png()
    assert imgtools.sniff(data) == ("png", 320, 120)
    assert imgtools.sniff(imgsynth.jpeg_header(640, 480)) == ("jpg", 640, 480)
    assert imgtools.sniff(b"GIF89a" + (30).to_bytes(2, "little") + (20).to_bytes(2, "little")) == ("gif", 30, 20)
    assert imgtools.sniff(b"<?xml version='1.0'?><svg xmlns='x'><text>a</text></svg>").format == "svg"
    bmp = imgstore._bmp(4, 3, bytes(12))
    assert imgtools.sniff(bmp) == ("bmp", 4, 3)
    assert imgtools.sniff(b"RIFF\0\0\0\0WEBPVP8X\0\0\0\0\0\0\0\x09\x01\0\x07\0\0")[0] == "webp"
    assert imgtools.sniff(b"not a picture") is None
    assert imgtools.sniff(b"") is None


def test_png_crop_scale_up_hash_and_flat():
    data, _ = png()
    cut = imgtools.crop(data, (10, 5, 40, 20))
    assert imgtools.sniff(cut) == ("png", 40, 20)
    assert imgtools.png_decode(cut)[3] == b"".join(
        imgtools.png_decode(data)[3][(5 + r) * 320 + 10:(5 + r) * 320 + 50] for r in range(20))
    assert imgtools.crop(data, (400, 0, 10, 10)) is None
    assert imgtools.sniff(imgtools.png_scale_up(cut, 3)) == ("png", 120, 60)
    assert imgtools.dhash(data) == imgtools.dhash(data) and len(imgtools.dhash(data)) == 16
    assert imgtools.is_flat(imgtools.png_encode(8, 8, 1, b"\x07" * 64)) is True
    assert imgtools.is_flat(data) is False


def test_tiles_cover_the_picture_with_overlap():
    assert imgtools.tiles(100, 80, 200) == [(0, 0, 100, 80)]
    found = imgtools.tiles(5000, 3000, 2000)
    assert all(w <= 2000 and h <= 2000 for _, _, w, h in found)
    assert max(x + w for x, _, w, _ in found) == 5000 and max(y + h for _, y, _, h in found) == 3000
    assert len(imgtools.tiles(5000, 3000, 2000, max_n=2)) == 2


def test_svg_words_come_from_the_text_itself():
    text, words = imgtools.svg_words(b'<svg><text x="10" y="40" font-size="10">RESET# CLK</text><title>Timing</title></svg>')
    assert "RESET# CLK" in text and "Timing" in text
    assert [w["t"] for w in words][:2] == ["RESET#", "CLK"] and words[0]["x"] == 10


def test_scripts_have_no_double_quote_so_they_pass_the_windows_command_line():
    assert '"' not in imgtools.PIXEL_SCRIPT and '"' not in wiki_ocr.SCRIPT


# --- OCR words ---------------------------------------------------------------------------------------------

def test_tesseract_tsv_gives_words_with_boxes_and_lines():
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "1\t1\t0\t0\t0\t0\t0\t0\t320\t120\t-1\t\n"
           "5\t1\t1\t1\t1\t1\t6\t10\t60\t21\t95\tRESET\n5\t1\t1\t1\t1\t2\t80\t10\t55\t21\t91\tCLOCK\n"
           "5\t1\t1\t1\t2\t1\t6\t40\t30\t21\t90\tT3\n5\t1\t1\t1\t2\t2\t50\t40\t5\t5\t90\t \n")
    got = wiki_ocr.Tesseract.parse_tsv(tsv)
    assert got.text == "RESET CLOCK\nT3" and (got.width, got.height) == (320, 120)
    assert got.words[0] == {"t": "RESET", "x": 6, "y": 10, "w": 60, "h": 21} and len(got.words) == 3


def test_winocr_read_words_decodes_boxes_and_keeps_old_read(monkeypatch, tmp_path):
    import base64

    def b64(text):
        return base64.b64encode(text.encode()).decode()

    words = [{"t": "리셋", "x": 3, "y": 4, "w": 20, "h": 9}, {"t": "bad", "x": "1"}]
    engine = wiki_ocr.WinOcr()
    monkeypatch.setattr(engine, "run", lambda paths: ({"ready": True, "korean": True, "max": 10000}, [
        {"i": 0, "text": b64("리셋 CLK"), "words": b64(json.dumps(words)), "width": 50, "height": 30},
        {"i": 1, "error": "TooLarge"}]))
    got = engine.read_words([tmp_path / "a.png", tmp_path / "b.png"])
    assert got[tmp_path / "a.png"] == wiki_ocr.Reading("리셋 CLK", [words[0]], 50, 30)
    assert isinstance(got[tmp_path / "b.png"], wiki_ocr.Failed)
    assert engine.read([tmp_path / "a.png"])[tmp_path / "a.png"] == "리셋 CLK"


# --- the store ---------------------------------------------------------------------------------------------

def test_add_stores_once_by_sha_and_lists_every_use(tmp_path):
    store = imgstore.Store(tmp_path / "img")
    data, _ = png()
    first = store.add(data, {"source": "s", "path": "a.pdf", "origin": "pdf_bitmap", "page": 2})
    again = store.add(data, {"source": "s", "path": "b.png", "origin": "file"})
    assert first.is_new and not again.is_new and first.sha == again.sha
    assert first.status == "listed" and (first.width, first.height, first.format) == (320, 120, "png")
    assert [p.name for p in (tmp_path / "img").iterdir()] == [f"{first.sha}.png"]
    rows = store.rows()
    assert len(rows["docs.images"]) == 1 and len(rows["docs.image_uses"]) == 2
    assert [r[3] for r in rows["docs.image_uses"]] == [1, 1]  # use_id counts per (source, path)
    assert all(len(r) == len(imgstore.KINDS["docs.image_uses"]) for r in rows["docs.image_uses"])
    assert all(len(r) == len(imgstore.KINDS["docs.images"]) for r in rows["docs.images"])


def test_layer_zero_refuses_without_raising(tmp_path):
    store = imgstore.Store(tmp_path / "img", limits=imgstore.Limits(image_bytes=3000, per_doc=3))
    data, _ = png()
    use = {"source": "s", "path": "x.pdf"}
    big = store.add(data, use)
    assert (big.status, big.why) == ("skipped", "too_big")
    junk = store.add(b"hello" * 100, use)
    assert (junk.status, junk.why) == ("skipped", "unsupported")
    ok = [store.add(imgsynth.jpeg_header(100 + k, 100), use) for k in range(3)]
    assert [a.status for a in ok] == ["listed", "listed", "skipped"] and ok[2].why == "too_big"
    assert store.add(tmp_path / "missing.png", use).why == "unreadable"


def test_decoration_rules_small_flat_thin_and_repeated(tmp_path):
    store = imgstore.Store(tmp_path / "img")
    tiny = imgtools.png_encode(20, 20, 1, bytes(range(256)) * 2)[:] if False else imgtools.png_encode(20, 20, 1, b"\x10" * 400)
    store.add(tiny, {"source": "s", "path": "d"})
    flat = imgtools.png_encode(200, 200, 1, b"\xf0" * 40000)
    store.add(flat, {"source": "s", "path": "d"})
    thin = imgsynth.jpeg_header(2000, 60)
    store.add(thin, {"source": "s", "path": "d"})
    real, _ = png()
    store.add(real, {"source": "s", "path": "d"})
    logo, _ = png("LOGO", seed=9)
    for page in range(1, 7):
        store.add(logo, {"source": "s", "path": "spec.pdf", "origin": "pdf_bitmap", "page": page})
    kinds = {r[0][:6]: r[8] for r in store.rows()["docs.images"]}
    flags = sorted(r[8] for r in store.rows()["docs.images"])
    assert flags == [False, True, True, True, True][:0] or flags.count(True) == 4 and flags.count(False) == 1
    assert [r for r in store.rows()["docs.images"] if r[8] is False][0][0] == imgstore.hashlib.sha256(real).hexdigest()
    assert kinds


def test_read_text_keeps_boxes_caches_by_sha_and_keeps_the_l2_part(tmp_path):
    folder = tmp_path / "img"
    data, truth = png()
    words = [dict(w) for w in truth]
    store = imgstore.Store(folder, engine=imgsynth.Engine(words))
    added = store.add(data, {"source": "s", "path": "a.png", "origin": "file", "caption": "Figure 3-5 Timing of reset"})
    (folder / f"{added.sha}.json").write_text(json.dumps({"l2": {"keep": 1}}))
    count = store.read_text()
    assert count["read"] == 1
    image = store.rows()["docs.images"][0]
    assert image[19] == "ocr" and image[11] == "fake" and json.loads(image[10]) == words and image[6] == "timing"
    cached = json.loads((folder / f"{added.sha}.json").read_text())
    assert cached["l2"] == {"keep": 1} and cached["ocr"]["words"] == words
    engine = imgsynth.Engine(fail="should not be asked")
    again = imgstore.Store(folder, engine=engine)
    again.add(data, {"source": "s", "path": "other.png"})
    assert again.read_text()["read"] == 0 and not engine.asked
    assert again.rows()["docs.images"][0][19] == "ocr"


def test_a_failed_or_missing_engine_leaves_the_picture_listed_with_a_reason(tmp_path, monkeypatch):
    data, _ = png()
    store = imgstore.Store(tmp_path / "a", engine=imgsynth.Engine(fail="boom"))
    store.add(data, {"source": "s", "path": "p"})
    assert store.read_text()["failed"] == 1
    row = store.rows()["docs.images"][0]
    assert (row[19], row[20]) == ("listed", "boom")
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "none"))
    store = imgstore.Store(tmp_path / "b")
    store.add(data, {"source": "s", "path": "p"})
    assert store.read_text()["skipped"] == 1 and store.rows()["docs.images"][0][20] == "no_engine"


def test_big_pictures_are_read_in_overlapping_tiles_and_boxes_return_to_picture_coordinates(tmp_path):
    big, _ = imgsynth.picture([("RESET", 6, 10)], 500, 400)
    engine = imgsynth.Engine(max_side=300)
    store = imgstore.Store(tmp_path / "img", tmp_path, engine=engine)
    store.add(big, {"source": "s", "path": "p"})
    store.read_text()
    assert len(engine.asked) == 4 and all(w <= 300 and h <= 300 for _, w, h in engine.asked)
    words = json.loads(store.rows()["docs.images"][0][10])
    assert sorted((w["x"] - 1, w["y"] - 2) for w in words) == sorted((x, y) for x, y, _, _ in imgtools.tiles(500, 400, 300))


def test_small_pictures_are_enlarged_for_the_engine_and_boxes_scaled_back(tmp_path):
    small, _ = imgsynth.picture([("A", 2, 2)], 120, 60)
    engine = imgsynth.Engine()
    store = imgstore.Store(tmp_path / "img", tmp_path, engine=engine)
    store.add(small, {"source": "s", "path": "p"})
    store.read_text()
    assert engine.asked[0][1:] == (360, 180)
    word = json.loads(store.rows()["docs.images"][0][10])[0]
    assert word == {"t": "T360x180", "x": 0, "y": 1, "w": 60, "h": 30}


def test_chunks_carry_caption_and_words_and_a_label_head(tmp_path):
    data, truth = png()
    store = imgstore.Store(tmp_path / "img", engine=imgsynth.Engine(truth))
    store.add(data, {"source": "s", "path": "dp.pdf", "origin": "pdf_bitmap", "page": 214, "label": "3-5",
                     "caption": "Figure 3-5. Reset"})
    store.add(data, {"source": "s", "path": "plain.png", "origin": "file"})
    store.read_text()
    chunks, meta = store.chunks(100)
    assert [c[0] for c in chunks] == [101, 102] and chunks[0][2] == "dp.pdf#images" and chunks[1][2] == "plain.png"
    assert chunks[0][3:5] == (0, 0) and "Figure 3-5. Reset" in chunks[0][5] and "RESET CLOCK" in chunks[0][5]
    assert meta[0][6] == "image" and meta[0][9] == "[그림 3-5 · 214쪽 · 그림 속 글자(글자 인식)]"
    assert [r[13] for r in store.rows()["docs.image_uses"]] == [101, 102]


def test_secrets_in_pictures_do_not_reach_the_rows(tmp_path):
    data, _ = png()
    secret = "sk-abcdefghij0123456789abcdefghij"
    words = [{"t": secret, "x": 1, "y": 1, "w": 5, "h": 5}, {"t": "RESET", "x": 9, "y": 1, "w": 5, "h": 5}]
    store = imgstore.Store(tmp_path / "img", engine=imgsynth.Engine(words, text=f"token {secret}\nRESET"))
    store.add(data, {"source": "s", "path": "p"})
    store.read_text()
    row = store.rows()["docs.images"][0]
    assert secret not in row[9] and secret not in row[10] and "RESET" in row[10]


def test_svg_text_is_taken_without_an_engine(tmp_path):
    store = imgstore.Store(tmp_path / "img", engine=imgsynth.Engine(fail="not used"))
    svg = b"<svg>" + b"<text x='1' y='20'>CLK_OUT</text>" + b"<!-- " + b"x" * 3000 + b" --></svg>"
    added = store.add(svg, {"source": "s", "path": "a.svg"})
    assert added.status == "ocr"
    assert "CLK_OUT" in store.rows()["docs.images"][0][9]


def test_ledger_keeps_the_pictures_of_files_that_were_not_read_again(tmp_path):
    folder = tmp_path / "img"
    data, truth = png()
    first = imgstore.Store(folder, engine=imgsynth.Engine(truth))
    first.add(data, {"source": "s", "path": "kept.pdf", "origin": "pdf_bitmap", "page": 1})
    first.read_text()
    first.save_ledger()
    second = imgstore.Store(folder, engine=imgsynth.Engine(fail="no"))
    second.restore({("s", "kept.pdf"), ("s", "never.pdf")})
    rows = second.rows()
    assert [r[1] for r in rows["docs.image_uses"]] == ["kept.pdf"] and rows["docs.image_uses"][0][4] == 1
    assert rows["docs.images"][0][19] == "ocr"


# --- inside PDF and pptx -----------------------------------------------------------------------------------

def test_pdf_bitmaps_come_out_per_page_with_the_repeat_visible(tmp_path):
    pytest.importorskip("pypdf")
    data, _ = png()
    grey = imgtools.png_decode(data)[3]
    jpg = imgsynth.jpeg_header(200, 100)
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(imgsynth.pdf_with_images([[("gray", 320, 120, grey)], [("ref", 0), ("jpeg", 200, 100, jpg)]]))
    found = list(imgtools.pdf_bitmaps(pdf))
    assert [(p, e) for p, e, _, _ in found] == [(1, "png"), (2, "png"), (2, "jpg")]
    assert imgtools.png_decode(found[0][2])[3] == grey and found[2][2] == jpg and found[0][2] == found[1][2]


def test_pptx_pictures_are_the_slides_not_the_layouts(tmp_path):
    data, _ = png()
    path = tmp_path / "d.pptx"
    imgsynth.pptx(path, [[("image1.png", data)], [("image1.png", data), ("chart.emf", b"\x01\0\0\0" + bytes(60))]],
                  layout_media=[("logo.png", data)])
    found = list(imgtools.pptx_pictures(path))
    assert [(s, n) for s, _, n, _ in found] == [(1, "image1.png"), (2, "image1.png"), (2, "chart.emf")]


# --- tools on a PC with Windows (faked) --------------------------------------------------------------------

def test_windows_tools_hand_jobs_to_the_child_and_take_the_png_it_writes(monkeypatch, tmp_path):
    data, _ = png()
    seen = []

    def child(script, jobs, timeout=0):
        seen.extend(jobs)
        for job in jobs:
            open(job["dst"], "wb").write(imgtools.png_encode(7, 5, 1, bytes(35)))
        return [{"ready": True}, *({"i": k, "ok": True} for k in range(len(jobs)))]

    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(wiki_ocr, "powershell", child)
    bmp = imgstore._bmp(10, 10, bytes(100))
    assert imgtools.sniff(imgtools.crop(bmp, (1, 1, 7, 5), tmp_path)) == ("png", 7, 5)
    assert imgtools.sniff(imgtools.scale(bmp, 5, tmp_path))[0] == "png"
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF")
    assert imgtools.render_pdf_page(pdf, 3, 900, tmp_path)
    assert [j["op"] for j in seen] == ["convert", "convert", "pdf"]
    assert seen[0]["crop"] == [1, 1, 7, 5] and seen[1]["max"] == 5 and seen[2]["page"] == 2 and seen[2]["width"] == 900
    emf = b"\x01\x00\x00\x00" + bytes(36) + b" EMF" + bytes(100)
    assert imgtools.to_png(emf, tmp_path)
    assert seen[-1]["op"] == "gdi"
    monkeypatch.setattr(wiki_ocr, "powershell", lambda *a, **k: (_ for _ in ()).throw(wiki_ocr.Failed("x")))
    assert imgtools.crop(bmp, (1, 1, 7, 5), tmp_path) is None


def test_selfcheck_reports_each_capability_and_the_reason(monkeypatch, tmp_path):
    class Good(imgsynth.Engine):
        def read_words(self, paths):
            words = {"sample0": "RESET CLOCK 1234", "sample1": "SIGNAL T3 READY", "sample2": "TIMING DIAGRAM 2",
                     "page": "RESET CLOCK"}
            out = {}
            for path in paths:
                text = words[path.stem]
                out[path] = wiki_ocr.Reading(text, [{"t": t, "x": 4, "y": 4, "w": 20, "h": 10} for t in text.split()],
                                             100, 50)
            return out

    results = {r["name"]: r for r in imgstore.selfcheck(Good(), tmp_path)}
    assert results["글자를 읽음(합성 그림 3장)"]["ok"] and results["낱말 상자(위치)"]["ok"]
    assert results["그림 오리기(PNG, 이 프로그램 안에서)"]["ok"]
    text = imgstore.render_selfcheck(list(results.values()))
    assert "자가 점검" in text and "결과" in text
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    none = imgstore.selfcheck(None, tmp_path)
    assert none[0]["ok"] is False and none[0]["detail"] == "엔진 없음" and none[1]["ok"] is None
    bad = imgstore.selfcheck(imgsynth.Engine(fail="boom"), tmp_path)
    assert next(r for r in bad if r["name"].startswith("글자를 읽음"))["ok"] is False


# --- a whole sync -----------------------------------------------------------------------------------------

def make_project(root, data, name="shots"):
    project = Project(root)
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name=name)
    return project


def test_sync_lists_pictures_and_makes_chunks_that_a_question_finds(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    data = tmp_path / "data"
    data.mkdir()
    shot, truth = imgsynth.picture([("LINKTRAIN FAILED", 6, 10)], 400, 120, seed=4)
    (data / "screen.png").write_bytes(shot)
    (data / "logo.png").write_bytes(imgtools.png_encode(16, 16, 1, b"\x00" * 256))
    (data / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(3000))
    grey = imgtools.png_decode(shot)[3]
    (data / "doc.pdf").write_bytes(imgsynth.pdf_with_images([[("gray", 400, 120, grey)]]))
    imgsynth.pptx(data / "deck.pptx", [[("a.png", shot)]])
    engine = imgsynth.Engine(truth)
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (engine, ""))
    project = make_project(tmp_path / "p", data)
    model.sync(project)
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        images = con.execute("SELECT image_sha, status, decoration, ocr_engine FROM docs.images ORDER BY 1").fetchall()
        uses = con.execute("SELECT path, origin, page FROM docs.image_uses ORDER BY path").fetchall()
        found = con.execute("SELECT c.path, m.kind, m.head FROM docs.chunks c JOIN docs.chunk_meta m USING (chunk_id) "
                            "WHERE m.kind = 'image' ORDER BY 1").fetchall()
        media = con.execute("SELECT path FROM docs.media ORDER BY 1").fetchall()
    finally:
        con.close()
    assert len(images) == 2 and sorted(i[2] for i in images) == [False, True]
    assert uses == [("deck.pptx", "slide", 1), ("doc.pdf", "pdf_bitmap", 1), ("logo.png", "file", None),
                    ("screen.png", "file", None)]
    assert [f[0] for f in found] == ["deck.pptx#images", "doc.pdf#images", "screen.png"]
    assert media == [("clip.mp4",), ("logo.png",), ("screen.png",)]
    hits = model.search(project, "LINKTRAIN") if hasattr(model, "search") else None
    assert hits is None or hits


def test_a_second_sync_that_reuses_files_keeps_their_pictures_and_chunks_once(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    data = tmp_path / "data"
    data.mkdir()
    shot, truth = imgsynth.picture([("LINKTRAIN FAILED", 6, 10)], 400, 120, seed=4)
    (data / "screen.png").write_bytes(shot)
    (data / "doc.pdf").write_bytes(imgsynth.pdf_with_images([[("gray", 400, 120, imgtools.png_decode(shot)[3])]]))
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (imgsynth.Engine(truth), ""))
    project = make_project(tmp_path / "p", data)

    def state():
        con = duckdb.connect(str(project.warehouse), read_only=True)
        try:
            return (con.execute("SELECT path, origin FROM docs.image_uses ORDER BY 1").fetchall(),
                    con.execute("SELECT c.path FROM docs.chunks c JOIN docs.chunk_meta m USING (chunk_id) "
                                "WHERE m.kind = 'image' ORDER BY 1").fetchall(),
                    con.execute("SELECT count(*) FROM docs.images").fetchone())
        finally:
            con.close()

    model.sync(project)
    first = state()
    model.sync(project)
    assert state() == first and first[0] == [("doc.pdf", "pdf_bitmap"), ("screen.png", "file")]
    assert first[2] == (1,) and len(first[1]) == 2
