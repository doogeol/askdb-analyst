"""Mind map: every word is data (design mindmap §14). A hostile label, summary, title, path or heading stays inert text
through `clean`, the fence, each export and the shared page."""
import re

import pytest

from askdb import appshot, diagram_svg, md, mindmap as m, mindmap_svg as v, svg, wiki_share
from html.parser import HTMLParser

PAYLOADS = [
    "<script>alert(1)</script>", "\"><img src=x onerror=alert(1)>", "javascript:alert(1)", "</text><foreignObject><body onload=1></foreignObject>",
    "&lt;script&gt; &amp; &#60;", "x onclick=alert(1) onmouseover=x", "background: url(http://evil/x.png)", "@import 'http://evil/x.css'",
    "NUL\x00 bidi ‮⁦ end", "a" * 10_000, "<svg onload=alert(1)>", "data:text/html;base64,PHNjcmlwdD4=", "expression(alert(1))",
    "<style>*{display:none}</style>", "{{7*7}} ${7*7} <%= 7*7 %>", "]]> <![CDATA[ x ]]>", "\\u003cscript\\u003e", "' OR 1=1 --",
]


def tree_with(payload: str) -> dict:
    return m.clean({"title": payload, "from": {"type": "notes", "paths": [payload, "../x.md", "http://evil/x.md", "a\\b.md"]},
                    "root": {"label": payload, "summary": payload, "sources": [
                        {"kind": "page", "path": payload, "heading": payload}, {"kind": "page", "path": "노트/ok.md", "heading": payload},
                        {"kind": "page", "path": "../etc/passwd.md"}, {"kind": "page", "path": "javascript:x.md"}, {"kind": "page", "path": "\\win.md"},
                        {"kind": "doc", "source": payload, "path": "a.md"}, {"kind": "chat", "cid": payload}],
                             "children": [{"label": "하위 " + payload, "summary": payload}]}})[0]


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: p[:18])
def test_clean_keeps_a_payload_as_text_within_the_caps(payload):
    tree = tree_with(payload)
    root = tree["root"]
    assert len(root["label"]) <= 80 and len(root["summary"]) <= 300 and len(tree["title"]) <= 120
    assert all(m.valid_path(s.get("path")) for n, _, _ in m.walk(tree) for s in n["sources"] if s["kind"] == "page")
    assert [s["path"] for s in root["sources"] if s["kind"] == "page"] == ["노트/ok.md"]   # a path that is not a note's name goes
    assert not [s for s in root["sources"] if s.get("path") in ("../etc/passwd.md", "javascript:x.md", "\\win.md")]
    assert tree["from"] is None or all(m.valid_path(p) for p in tree["from"]["paths"]) and "../x.md" not in tree["from"]["paths"]
    assert not any(ord(c) < 32 for c in m.dump(tree).replace("\n", ""))
    assert m.parse(m.dump(tree))[0] == tree   # and the fence text reads back the same


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: p[:18])
def test_every_export_has_no_live_tag_or_handler(payload):
    tree = tree_with(payload)
    picture = diagram_svg.to_svg(v.scene(tree, "all"), "light")[0]
    assert svg.safe(picture)
    page = v.page_html(tree, payload).decode()
    assert "<script" not in page.lower() and page.count("<style") == 1 and not re.search(r"(?i)<\s*(img|iframe|object|embed|foreignobject)\b", page)
    assert not re.search(r"<[^>]*\sonerror\s*=", page)
    text = m.outline_markdown(tree)
    bare = text.replace("\\<", "").replace("\\>", "")
    assert "<script" not in bare and "[[" not in re.sub(r"\\\[", "", text.split("## 근거")[0]) and "`" not in re.sub(r"\\`", "", text)
    html = md.to_html("```mindmap\n" + m.dump(tree) + "```\n")
    assert "<script" not in html.lower() and not re.search(r"(?i)(href|src|action|data)\s*=\s*[\"']?\s*javascript:", html)   # inside the source it is text


class Tags(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.found = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))


def test_a_shared_page_passes_its_own_check_whatever_the_labels():
    for payload in PAYLOADS:
        tree = tree_with(payload)
        figure, drawn = diagram_svg.figure_html("mindmap", m.dump(tree))
        wiki_share.check(figure)
        assert drawn and not [t for t, a in Tags(figure).found if t in ("script", "img", "iframe", "object", "embed", "foreignobject")]
        for tag, attrs in Tags(figure).found:
            assert not any(name.startswith("on") for name in attrs), (tag, attrs)


def test_the_picture_never_holds_what_svg_refuses():
    for payload in PAYLOADS:
        text = diagram_svg.to_svg(v.scene(tree_with(payload), "all"))[0]
        assert not re.search(r"(?i)<\s*(script|foreignobject|iframe|object|embed|image)\b", text)
        assert "&amp;lt;" not in text or "&amp;" in text
        assert svg.safe(text)


def test_references_with_a_path_that_leaves_the_wiki_are_dropped():
    tree = m.parse("- 루트\n  - 가\n    @ ../../etc/passwd.md\n    @ a/../b.md\n    @ http://x/y.md\n    @ file:///x.md\n    @ \\\\srv\\x.md\n"
                   "    @ /abs.md\n    @ 자료:db/../x.md\n    @ 자료:db/ok.md:1-2\n    @ 노트/ok.md#머리\n")[0]
    assert tree["root"]["children"][0]["sources"] == [{"kind": "doc", "source": "db", "path": "ok.md", "lines": "1-2"},
                                                     {"kind": "page", "path": "노트/ok.md", "heading": "머리"}]


def test_markdown_escapes_wikilinks_and_code_spans():
    tree = m.clean({"label": "뿌리", "children": ["[[링크]] 와 `코드` 와 <b>태그</b>"]})[0]
    text = m.outline_markdown(tree)
    assert "\\[\\[링크\\]\\]" in text and "\\`코드\\`" in text and "\\<b\\>" in text
    assert "[[링크]]" not in text and re.search(r"(?<!\\)`", text) is None
    noted = m.outline_markdown(m.clean({"label": "뿌리", "children": [{"label": "가", "sources": [
        {"kind": "page", "path": "노트/x.md", "heading": "머리]]", "title": "제목]] [[ 속임|수"}]}]})[0], "r")
    assert "[[제목 [[ 속임 수#머리]]" not in noted and noted.count("[[") == 1 and noted.count("]]") == 1
