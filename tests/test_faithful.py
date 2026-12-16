"""The faithful view (askdb/faithful.py) and the parity of the outlets that use it: what the chat shows comes
out drawn, never as its code, and an app runs only inside the chat's sandbox under the page's own policy."""
from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

from askdb import chat_share, faithful, htmlapp, wiki_share
from askdb.config import Project
from tests import faithful_fixture as F

HIDDEN_PARTS = ("details", "script", "style", "template")


class Page(HTMLParser):
    """Visible text (outside code toggles, scripts and styles), tags and attributes of a page."""

    def __init__(self, data: str):
        super().__init__(convert_charrefs=True)
        self.skip, self.text, self.tags, self.attrs = 0, [], [], []
        self.feed(data)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, n, v or "") for n, v in attrs]
        if tag in HIDDEN_PARTS:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in HIDDEN_PARTS and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)

    @property
    def visible(self) -> str:
        return "".join(self.text)


@pytest.fixture
def project(tmp_path):
    made = Project(tmp_path / "ws" / "shop")
    made.init()
    return made


def assert_faithful(data: str):
    page = Page(data)
    for raw in F.RAW:
        assert raw not in page.visible, raw
    assert "<svg" in data and page.tags.count("table") >= 2
    frames = [a for a in page.attrs if a[0] == "iframe" and a[1] == "sandbox"]
    assert frames and all(v == "allow-scripts allow-forms" for _, _, v in frames)
    assert "allow-same-origin" not in data and "allow-top-navigation" not in data and "allow-popups" not in data
    # offline: no address the page could load (plain text and the diagram's own namespace aside)
    for tag, name, value in page.attrs:
        if name in ("src", "href", "action", "poster", "data"):
            assert not re.match(r"\s*(https?:|//)", value), (tag, name, value)
    return page


def test_every_block_kind_of_the_chat_is_drawn_in_the_shared_file(project):
    cid = F.make(project)
    built = chat_share.build(project, cid)
    data = built.data.decode()
    page = assert_faithful(data)
    report = built.report
    assert report["apps_running"] == 3 and report["charts"] == 3 and report["diagrams"] == 2
    assert report["svgs"] == 1 and report["kpis"] == 1 and report["photos_in"] == 1
    assert page.tags.count("iframe") == 3 and "fx-kpi" in data and "data:image/png;base64," in data
    assert "AI가 만든 앱입니다 · 격리된 상태로 실행됩니다" in page.visible and "코드 보기" in data
    assert "모든 블록 &lt;시험&gt;" in data and "<시험>" not in page.visible.replace("모든 블록 <시험>", "")


def test_the_page_policies_allow_only_its_own_scripts(project):
    built = chat_share.build(project, F.make(project))
    data = built.data.decode()
    metas = re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', data)
    assert len(metas) == 2
    first, second = (m.replace("&#x27;", "'") for m in metas)
    nonce = re.search(r"'nonce-([\w-]+)'", first)[1]
    assert "connect-src 'none'" in first and "form-action 'none'" in first and "frame-src 'none'" in first
    assert "script-src 'unsafe-inline' 'unsafe-eval';" in second and "nonce" not in second and "http" not in second
    # every <script> of the page and of every app carries the nonce; nothing else would run
    scripts = re.findall(r"<script\b([^>]*)>", data)
    assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)
    for frame in re.findall(r'srcdoc="([^"]*)"', data):
        inner = frame.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&amp;", "&")
        assert all(f'nonce="{nonce}"' in s for s in re.findall(r"<script\b([^>]*)>", inner))
    assert built.report["policy"].count("frame-ancestors 'none'; sandbox allow-scripts allow-forms") == 2


def test_apps_off_and_data_on_are_what_the_person_chose(project):
    cid = F.make(project)
    off = chat_share.build(project, cid, apps=False).data.decode()
    assert "<iframe" not in off and "<script" not in off and "script-src 'none'" in off.replace("&#x27;", "'")
    assert faithful.NOT_INCLUDED in off
    plain = chat_share.build(project, cid).data.decode()
    assert "ASKDB_DATA&quot;,{" not in plain and faithful.DATA_NOTE not in plain
    given = chat_share.build(project, cid, data=True)
    assert "ASKDB_DATA" in given.data.decode() and given.report["apps_data"] == 3
    assert "Object.freeze" in given.data.decode()


def test_a_pdf_page_has_pictures_or_boxes_never_running_apps(project):
    cid = F.make(project)
    shot = F.png(20, 10)
    built = chat_share.build(project, cid, shots={F.COUNTER: shot})
    data = built.data.decode()
    assert "<iframe" not in data and "<script" not in data
    assert built.report["apps_shot"] == 1 and built.report["apps_boxed"] == 2
    assert faithful.SHOT_CAPTION in data and faithful.NO_SHOT in data
    assert_free = Page(data)
    assert 'addEventListener("click"' not in assert_free.visible


@pytest.mark.parametrize("bad", [
    '<svg><script>alert(1)</script><rect width="1"/></svg>',
    '<svg onload="alert(1)"><rect width="1"/></svg>',
    '<svg><rect width="1" onclick="x()"/></svg>',
    '<svg><foreignObject><body><img src=x onerror=alert(1)></body></foreignObject><rect width="1"/></svg>',
    '<svg><a href="javascript:alert(1)"><rect width="1"/></a></svg>',
    '<svg><use href="http://example.com/x.svg#a"/><use xlink:href="//example.com/x#a"/></svg>',
    '<svg><rect fill="url(http://example.com/x)" width="1"/><rect style="fill:url(//e/x)"/></svg>',
    '<svg><style>@import url(http://example.com/x.css)</style><rect width="1"/></svg>',
    '<svg><image href="http://example.com/a.png"/><animate attributeName="href" to="javascript:x"/></svg>',
    '<svg><set attributeName="onclick" to="alert(1)"/><rect width="1"/></svg>',
    '<svg><rect width="1"/></svg><script>alert(1)</script>',
    '<svg><text>&lt;script&gt;alert(1)&lt;/script&gt;</text></svg>',
])
def test_the_svg_sanitiser_keeps_nothing_that_runs_loads_or_links(bad):
    clean, _ = faithful.clean_svg(bad)
    assert clean is not None and clean.startswith('<svg class="fx-user-svg"')
    low = clean.lower()
    for word in ("<script", "onload", "onclick", "onerror", "foreignobject", "javascript:", "http:", "//e",
                 "@import", "<image", "<animate", "<set", "<style", "<a "):
        assert word not in low, (word, clean)
    wiki_share.check(clean)  # what the share checker accepts


def test_svg_ids_are_kept_apart_and_local_references_survive():
    clean, _ = faithful.clean_svg('<svg><defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs>'
                                  '<rect fill="url(#g)" width="2"/><use href="#g"/></svg>', "u7-")
    assert 'id="u7-g"' in clean and 'fill="url(#u7-g)"' in clean and 'href="#u7-g"' in clean
    assert faithful.clean_svg("<div>no</div>")[0] is None and faithful.clean_svg("x" * 400_000)[0] is None


def test_scripts_of_an_app_get_the_nonce_and_handlers_are_hashed():
    page, handlers = faithful.with_nonce('<b onclick="go()">x</b><script>var s = "<script>";</script>'
                                         "<SCRIPT type=module>1</SCRIPT>", "N1")
    assert page.count('nonce="N1"') == 2 and 'var s = "<script>"' in page
    assert handlers == [faithful._hash("go()")]


def test_the_frame_tag_cannot_be_broken_out_of_by_its_page():
    view = faithful.View()
    evil = '<p>"></iframe><script>alert(1)</script><iframe sandbox="allow-same-origin" srcdoc="x</p>'
    out = view.app(evil, title='"><img src=x onerror=alert(1)>')
    page = Page(out)
    assert page.tags.count("iframe") == 1 and "script" not in page.tags and "img" not in page.tags
    assert [v for t, n, v in page.attrs if n == "sandbox"] == ["allow-scripts allow-forms"]


def test_charts_of_every_kind_are_svg_with_their_numbers_behind_a_toggle():
    for spec in (F.BAR, F.LINE, F.DONUT, {**F.LINE, "type": "area"}, {**F.LINE, "type": "stacked"},
                 {"type": "scatter", "x": ["1", "2"], "xv": [1, 2], "series": [{"name": "a", "values": [3, 4]}]}):
        out = faithful.chart(spec)
        assert out.startswith('<figure class="fx-chart">') and "<svg" in out and '"series"' not in out
        wiki_share.check(out)
    assert faithful.chart({"x": [], "series": []}) == "" and faithful.chart("no") == ""
    assert "&lt;b&gt;" in faithful.chart({**F.BAR, "title": "<b>"})


def test_a_too_big_app_is_said_and_shown_as_code_only():
    view = faithful.View()
    out = view.app("<p>" + "x" * (htmlapp.MAX_APP + 10) + "</p>")
    assert "<iframe" not in out and faithful.TOO_BIG_APP in out and view.counts["apps_boxed"] == 1


def test_a_picture_over_the_cap_is_left_out_with_words():
    view = faithful.View()
    assert "<img" not in view.picture(b"x" * (faithful.MAX_PICTURE + 1), "image/png", "큰 그림")
    assert "<img" not in view.picture(b"x", "image/svg+xml", "svg")
