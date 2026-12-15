"""Converted-HTML reader (docs/design-spec-images.md §1): synthetic fixtures in the style of each converter."""
import hashlib
import os

import pytest

import conv_html as fx
from askdb import htmlpdf, specparse, website


@pytest.fixture
def sink(tmp_path):
    return htmlpdf.DirSink(tmp_path / "img")


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return p


def test_detect_each_converter():
    assert htmlpdf.detect(fx.pdf2htmlex(3)[:5000]) == "pdf2htmlex"
    assert htmlpdf.detect(fx.poppler(1)) == "poppler"
    assert htmlpdf.detect(fx.acrobat()) == "acrobat"
    assert htmlpdf.detect(fx.word("x.png")) == "word"
    assert htmlpdf.detect('<meta name="generator" content="LibreOffice 7"><body>') == "libreoffice"
    assert htmlpdf.detect(fx.viewer(1)) == "viewer"
    assert htmlpdf.detect("<html><body><p>hi</p></body></html>") == "generic"


def test_pdf2htmlex_pages_lines_sections_table_steps_figure(tmp_path, sink):
    path = write(tmp_path, "dp21.html", fx.pdf2htmlex())
    res = htmlpdf.read(path, tmp_path, sink=sink)
    assert res.converter == "pdf2htmlex" and res.pages == 12 and res.verdict is None
    assert "pdf2htmlex 형식 · 12쪽 · 좌표 복원" == res.info
    parsed = res.parsed
    assert [s.number for s in parsed.sections] == ["1", "1.1", "2", "2.1", "3", "3.1"]
    assert parsed.origin == "outline"
    assert parsed.sections[0].page_from == 2          # a PDF page per section; page 1 is the cover
    # header and footer bands are gone
    assert not any("VESA Confidential" in ln for ln in parsed.lines)
    assert "## 2쪽" in parsed.lines
    # spacer spans became spaces
    assert any(ln.startswith("The source device") or "source" in ln for ln in parsed.lines)
    # steps, table, figure
    assert any(b.kind == "steps" and b.page == 4 for b in parsed.blocks)
    table = parsed.tables[0]
    assert table.label == "3-1" and table.columns == ["Address", "Name", "Use"] and len(table.rows) == 5
    assert table.rows[1]["cells"][1] == "LANE_COUNT_SET" and table.page_from == 6
    fig = parsed.figures[0]
    assert fig.label == "2-1" and fig.page == 8 and "Source" in fig.labels
    # the figure region of the background picture is a crop in picture pixels, words are separate
    use = next(u for u in res.uses if u.label == "2-1")
    assert use.shape == "page_background" and use.labels_separate and use.sha
    x0, y0, x1, y1 = use.crop
    assert 0 <= x0 < x1 <= 60 and 0 <= y0 < y1 <= 80
    # one picture per page, each a hash-named file; nothing base64 reached the parser
    assert len([u for u in res.uses if u.shape == "page_background"]) == 12
    assert all((sink.folder / f"{u.sha}.png").is_file() for u in res.uses if u.sha)
    assert res.fingerprint


def test_pdf2htmlex_media_print_and_font_dropped(tmp_path, sink):
    path = write(tmp_path, "a.html", fx.pdf2htmlex(3))
    stripped = htmlpdf.strip(path, sink)
    assert stripped.fonts == 1 and b"base64" not in stripped.data and b"wOFF" not in stripped.data
    style = htmlpdf.Style("@media print{.x0{left:50pt}} .x0{left:67px}")
    assert style.rules[".x0"]["left"] == "67px"


def test_poppler_top_left_pages(tmp_path, sink):
    res = htmlpdf.read(write(tmp_path, "p.html", fx.poppler(12)), tmp_path, sink=sink)
    assert res.converter == "poppler" and res.pages == 12
    assert res.parsed is None or res.parsed.sections  # no outline, headings < 20: no structure, said so
    pages = htmlpdf._coordinate_pages(htmlpdf.parse_tree(fx.poppler(2)), htmlpdf.Style(""), "poppler")
    assert len(pages) == 2 and pages[0].lines[0].text.startswith("1.0 Overview")
    assert pages[0].lines[0].y > pages[0].lines[1].y            # top of the page first
    assert pages[0].images and pages[0].images[0].w == 918


def test_flow_acrobat_real_table_and_figure(tmp_path, sink):
    res = htmlpdf.read(write(tmp_path, "g.html", fx.acrobat()), tmp_path, sink=sink)
    assert res.flow and res.pages == 0
    parsed = res.parsed
    assert [s.number for s in parsed.sections] == ["1", "1.1", "2", "3"]
    assert not any(m.startswith("## ") for m in parsed.lines)  # no pages in a flow document
    assert all(s.page_from == 0 for s in parsed.sections)
    table = parsed.tables[0]
    assert table.method == "html" and table.label == "2-1"
    assert table.columns == ["Address", "Name and use", "Name and use"]  # colspan repeated
    assert table.rows[0]["cells"][:2] == ["00100h", "LINK_BW_SET"]
    assert any(b.kind == "steps" for b in parsed.blocks)
    fig = parsed.figures[0]
    assert fig.label == "2-1" and fig.image_sha and fig.form == "raster"
    assert res.uses[0].label == "2-1" and res.uses[0].caption == "Link diagram"


def test_word_flow_has_no_pages(tmp_path, sink):
    (tmp_path / "doc.files").mkdir()
    (tmp_path / "doc.files" / "image001.png").write_bytes(fx.png())
    res = htmlpdf.read(write(tmp_path, "doc.htm", fx.word("doc.files/image001.png")), tmp_path, sink=sink)
    assert res.converter == "word" and res.flow
    assert res.uses[0].sha and res.uses[0].page is None and res.uses[0].label == "1-1"


def test_viewer_hidden_layer_and_picture_only(tmp_path, sink):
    res = htmlpdf.read(write(tmp_path, "v.html", fx.viewer(12)), tmp_path, sink=sink)
    assert res.verdict.kind == "hidden_layer" and "틀릴 수 있음" in res.verdict.message
    assert all(u.shape == "page_raster" or u.shape == "page_background" for u in res.uses)
    res = htmlpdf.read(write(tmp_path, "w.html", fx.viewer(12, layer=False)), tmp_path, sink=sink)
    assert res.verdict.kind == "text_is_image" and res.parsed is None
    assert "글자가 그림" in res.verdict.message and "PDF" in res.verdict.message
    assert len(res.uses) == 12 and all(u.shape == "page_raster" for u in res.uses)   # for the OCR to take


def test_glyph_mapped_font_is_said_not_indexed(tmp_path, sink):
    res = htmlpdf.read(write(tmp_path, "g.html", fx.pdf2htmlex_glyphs()), tmp_path, sink=sink)
    assert res.verdict.kind == "glyph_mapped" and res.parsed is None
    assert "글꼴 속 암호" in res.verdict.message and res.verdict.message in res.notes


def test_garbled_words_are_flagged():
    junk = [["%$#@!", "~~^^&&", "x1*2"] for _ in range(80)]
    tokens = [t for row in junk for t in row]
    page = htmlpdf.RawPage(1, 1, 1, 1, chars=900)
    assert htmlpdf.judge([page], set(), tokens).kind == "garbled"
    assert htmlpdf.judge([page], set(), ["normal", "words", "here"] * 100) is None


def test_ordinary_page_is_none(tmp_path, sink):
    assert htmlpdf.read(write(tmp_path, "o.html", "<html><body><p>hello world</p></body></html>"), tmp_path, sink=sink) is None
    assert website.converted(write(tmp_path, "o2.html", "<html><body><p>hi</p></body></html>"), tmp_path, sink=sink) is None


def test_mhtml_part_images_and_locations(tmp_path, sink):
    html = fx.acrobat('image001.png').replace("<h1>2 Registers</h1>", "<h1>2 Registers</h1>")
    res = htmlpdf.read(write(tmp_path, "d.mht", fx.mhtml(html, fx.png(33, 22))), tmp_path, sink=sink)
    assert res and res.flow and res.uses[0].sha == hashlib.sha256(fx.png(33, 22)).hexdigest()
    assert htmlpdf.dims(sink.head(res.uses[0].sha)) == (33, 22)


# --- the scanner ---------------------------------------------------------------------------------

def test_scanner_across_tiny_blocks_and_limits(tmp_path, sink):
    big = fx.png(300, 300, (1, 2, 3))
    html = (f'<p>a</p><img src="{fx.uri(big)}"><div style="background:url({fx.uri(fx.png())})">x</div>'
            f"<style>@font-face{{src:url({fx.uri(b'f' * 900, 'font/woff2')})}}</style>"
            "<p>data: not a uri, data:image/png;base64 without comma</p>"
            f'<img src="{fx.uri(fx.png(), "image/png")}"><img src="data:image/svg+xml;utf8,<svg/>">')
    path = write(tmp_path, "s.html", html)
    for block in (1, 7, 64, 1 << 20):
        s = htmlpdf.strip(path, htmlpdf.DirSink(tmp_path / f"i{block}"), htmlpdf.Limits(block=block))
        assert len(s.pictures) == 2 and s.fonts == 1 and b"base64," not in s.data
        assert s.data.count(b"askdb-img:") == 3 and b"data: not a uri" in s.data and b"svg+xml;utf8" in s.data
    # per-picture and per-file caps
    s = htmlpdf.strip(path, htmlpdf.DirSink(tmp_path / "c"), htmlpdf.Limits(picture=50))
    assert ("too_big", "image/png") in s.skipped and not s.pictures and b"askdb-skip:too_big" in s.data and not any(
        f.name.startswith(".tmp") for f in (tmp_path / "c").iterdir())
    s = htmlpdf.strip(path, htmlpdf.DirSink(tmp_path / "n"), htmlpdf.Limits(pictures=1))
    assert len(s.pictures) == 1 and b"askdb-skip:too_many" in s.data
    s = htmlpdf.strip(path, htmlpdf.DirSink(tmp_path / "f"), htmlpdf.Limits(file=200, block=100))
    assert "1GB" in s.notes[0]


def test_scanner_streams_a_large_file_in_small_memory(tmp_path):
    resource = pytest.importorskip("resource")  # not on Windows

    path = tmp_path / "huge.html"
    with open(path, "wb") as f:
        f.write(b"<html><body>")
        for k in range(4):  # about 48 MB of base64 in 4 pictures of the same bytes padded by a unique comment
            f.write(b'<img src="data:image/png;base64,')
            body = (fx.png(40, 40, (k, 0, 0)) + os.urandom(0)).ljust(12 << 20, b"\0")
            import base64
            f.write(base64.b64encode(body))
            f.write(b'">')
        f.write(b"<p>end</p></body></html>")
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    s = htmlpdf.strip(path, htmlpdf.DirSink(tmp_path / "i"), htmlpdf.Limits(picture=20 << 20))
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert len(s.pictures) == 4 and len(s.data) < 1000 and b"<p>end</p>" in s.data
    unit = 1 if os.uname().sysname == "Darwin" else 1024  # ru_maxrss: bytes on macOS, KB on Linux
    assert (after - before) * unit < 120 * (1 << 20)


# --- sibling pictures: safe resolution ---------------------------------------------------------------

def test_sibling_pictures_stay_inside_the_registered_folder(tmp_path, sink):
    root = tmp_path / "docs"
    (root / "a" / "files").mkdir(parents=True)
    (root / "a" / "files" / "ok.png").write_bytes(fx.png())
    (root / "a" / "files" / "text.png").write_bytes(b"not an image at all")
    outside = tmp_path / "secret.png"
    outside.write_bytes(fx.png(9, 9))
    (root / "link.png").symlink_to(outside)
    st = htmlpdf.Stripped(b"")
    res = htmlpdf.Resolver(root, root / "a", sink, st, {"a/files/ok.png", "a/files/text.png", "link.png"}, htmlpdf.Limits())
    assert res("files/ok.png")[0]
    assert res("files/ok%2Epng")[0]
    for bad, why in [("http://x/y.png", "remote"), ("//cdn/y.png", "remote"), ("../../secret.png", "outside"),
                     ("..%2F..%2Fsecret.png", "outside"), ("../../link.png", "outside"), ("file:///etc/passwd", "unsafe"),
                     ("/etc/passwd", "unsafe"), ("C:\\x\\y.png", "unsafe"), ("\\\\srv\\share\\y.png", "unsafe"),
                     ("a\0b.png", "unsafe"), ("files/text.png", "not_image"), ("files/none.png", "missing"),
                     ("javascript:alert(1)", "unsafe")]:
        got = res(bad)
        assert got == (None, why), (bad, got)
    unlisted = htmlpdf.Resolver(root, root / "a", sink, st, set(), htmlpdf.Limits())
    assert unlisted("files/ok.png") == (None, "unlisted")


# --- pairing -------------------------------------------------------------------------------------------

def test_pairing_by_name_and_content(tmp_path, sink):
    pdfs = {"x/dp21.pdf": {"pages": 12, "fingerprint": None}, "x/other.pdf": {"pages": 12, "fingerprint": None},
            "y/same.pdf": {"pages": 5, "fingerprint": htmlpdf._fingerprint([["alpha beta gamma delta epsilon zeta eta theta"]])}}
    htmls = {"x/dp21.html": {"pages": 12}, "x/dp21/index.html": {"pages": 12}, "z/renamed.html": {"pages": 5, "fingerprint": pdfs["y/same.pdf"]["fingerprint"]},
             "x/other.html": {"pages": 99}}
    pairs = htmlpdf.pair_up(pdfs, htmls)
    got = {(p.pdf, p.html, p.how) for p in pairs}
    assert ("x/dp21.pdf", "x/dp21.html", "name") in got
    assert ("y/same.pdf", "z/renamed.html", "content") in got
    assert not any(p.html == "x/other.html" for p in pairs)      # page counts differ: not a pair
    assert not any(p.html == "x/dp21/index.html" for p in pairs)  # a PDF takes one HTML
    assert "dp21.pdf" in htmlpdf.skip_note(pairs[0])


def test_pairing_real_parse_and_attach(tmp_path, sink):
    res = htmlpdf.read(write(tmp_path, "dp21.html", fx.pdf2htmlex()), tmp_path, sink=sink, indexed=False)
    fp = htmlpdf.fingerprint_of_parsed(res.parsed)
    assert htmlpdf.jaccard(fp, res.fingerprint) > 0.8
    attached = htmlpdf.attach_figures(res.parsed, [u for u in res.uses if u.label == "2-1"])
    assert attached and attached[0][1] == 0 and res.indexed is False


def test_only_the_scanners_own_placeholders_count(tmp_path, sink):
    st = htmlpdf.Stripped(b"")
    st.pictures["a" * 64] = htmlpdf.Picture("a" * 64, "png", 10, "image/png")
    res = htmlpdf.Resolver(tmp_path, tmp_path, sink, st, set(), htmlpdf.Limits())
    assert res("askdb-img:" + "a" * 64) == ("a" * 64, "")
    assert res("askdb-skip:too_big") == (None, "too_big")
    assert res("askdb-img:" + "b" * 64)[0] is None and res("askdb-skip:made-up") != (None, "made-up")
