"""The pictures of an ordinary HTML page: what is refused, what is never fetched, inline <svg>."""
import base64
import socket
import urllib.request

from askdb import htmlpdf

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (16).to_bytes(4, "big") * 2 + bytes(200)


def page(tmp_path, body):
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    (root / "page.html").write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
    return root, htmlpdf.DirSink(tmp_path / "sink")


def test_a_relative_address_outside_the_folder_is_refused(tmp_path):
    (tmp_path / "outside.png").write_bytes(PNG)
    root, sink = page(tmp_path, "<img src='../outside.png'><img src='..%2Foutside.png'>"
                                "<img src='sub/../../outside.png'>")
    uses = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert [(u.sha, u.why) for u in uses] == [(None, "outside")] * 3
    assert not list(sink.folder.glob("*.png"))


def test_a_data_picture_over_the_limit_is_refused(tmp_path):
    big = base64.b64encode(PNG + bytes(5000)).decode()
    small = base64.b64encode(PNG).decode()
    root, sink = page(tmp_path, f"<img src='data:image/png;base64,{big}'><img src='data:image/png;base64,{small}'>")
    uses = htmlpdf.page_pictures(root / "page.html", root, sink, htmlpdf.Limits(picture=1000))
    assert [(bool(u.sha), u.why) for u in uses] == [(False, "too_big"), (True, "")]


def test_a_remote_picture_is_never_fetched(tmp_path, monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("network")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    root, sink = page(tmp_path, "<img src='https://example.com/a.png'><img src='http://example.com/b.png'>"
                                "<img src='//example.com/c.png'><img data-src='HTTPS://example.com/d.png'>")
    uses = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert [(u.sha, u.why) for u in uses] == [(None, "remote")] * 4


def test_figure_caption_in_korean(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.png").write_bytes(PNG)
    root, sink = page(tmp_path, "<h2>설비 점검</h2><figure><img src='a.png' alt='대체 글'>"
                                "<figcaption>그림 3-1 냉각수 배관 계통도</figcaption></figure>")
    (use,) = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert use.sha and use.label == "3-1" and use.caption == "설비 점검 — 그림 3-1 냉각수 배관 계통도"


def test_inline_svg_is_listed_as_safe_text_with_its_caption(tmp_path):
    root, sink = page(tmp_path, """
        <h3>구성도</h3>
        <figure><svg viewBox="0 0 10 10" onload="alert(1)"><title>안쪽 제목</title>
          <script>alert(2)</script><foreignObject><div>html</div></foreignObject>
          <a href="javascript:alert(3)"><rect width="5" height="5" onclick="x()"/></a>
          <linearGradient id="g"><stop offset="0"/></linearGradient>
          <text x="1">A &amp; B &lt;</text><svg><circle r="1"/></svg></svg>
          <figcaption>그림 2 서버 구성</figcaption></figure>
        <svg aria-label="흐름 화살표"><title>흐름 제목</title><path d="M0 0"/></svg>
        <svg aria-label="라벨만"><path d="M0 0"/></svg>""")
    uses = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert [(u.label, u.caption) for u in uses] == [
        ("2", "구성도 — 그림 2 서버 구성"), ("", "구성도 — 흐름 제목"), ("", "구성도 — 라벨만")]
    assert all(u.sha and sink.ext[u.sha] == "svg" for u in uses)
    text = (sink.folder / f"{uses[0].sha}.svg").read_text(encoding="utf-8")
    assert text.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">')
    for bad in ("alert", "onload", "onclick", "script", "foreignObject", "<div"):
        assert bad not in text
    assert "<linearGradient" in text and "A &amp; B &lt;" in text and "<circle" in text  # nested svg kept inside


def test_inline_svg_counts_against_most_and_has_a_size_cap(tmp_path, monkeypatch):
    root, sink = page(tmp_path, "<svg><path d='M0 0'/></svg>" * 5)
    assert len(htmlpdf.page_pictures(root / "page.html", root, sink, most=3)) == 3
    monkeypatch.setattr(htmlpdf, "MAX_SVG", 50)
    root, sink = page(tmp_path, "<svg aria-label='큰 그림'><path d='" + "M0 0 " * 100 + "'/></svg>")
    (use,) = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert (use.sha, use.why, use.caption) == (None, "too_big", "큰 그림")
