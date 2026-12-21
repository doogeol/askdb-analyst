"""Mind map out of the app: SVG, Markdown, PDF, PPT slides, shared files, HTML export (design mindmap §11)."""
import datetime as dt
import io
import re

import pytest

from askdb import appshot, chat_share, chats, diagram_svg, md, mindmap as m, mindmap_ai as ai, mindmap_svg as v, svg, webrender, wiki, wiki_share
from askdb.diagram import DiagramError
from test_mindmap_ai import NOTE, add  # noqa: F401
from test_mindmap_web import B, saved_map  # noqa: F401
from test_wiki import HEADERS, client, post, project, quick  # noqa: F401

SOURCE = "제목: 영업\n- 영업\n  - 목표\n    - 1분기\n    - 2분기\n  - 위험\n    > 환율 위험\n"


def post_export(c, body):
    return post(c, B + "/export", body)


def test_svg(project):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    with client(project.root.parent) as c:
        got = post_export(c, {"path": saved["path"], "n": 0, "format": "svg", "theme": "light", "shown": "all"})
        assert got.status_code == 200 and got.headers["content-type"].startswith("image/svg+xml")
        assert "filename*=UTF-8''" in got.headers["content-disposition"] and ".svg" in got.headers["content-disposition"]
        assert svg.safe(got.text) and got.text.count('<g class="dg-n">') == m.count(tree) and 'aria-label="계획"' in got.text
        dark = post_export(c, {"source": SOURCE, "format": "svg", "theme": "dark"}).text
        assert svg.safe(dark) and dark != post_export(c, {"source": SOURCE, "format": "svg", "theme": "light"}).text
        few = post_export(c, {"source": SOURCE, "format": "svg", "shown": ["r"]}).text   # what is on the screen
        assert few.count('<g class="dg-n">') == 3 and "+2" in few and "+1" not in few.replace("+1분기", "")
        for bad in ({"source": SOURCE, "format": "gif"}, {"source": SOURCE, "format": "svg", "theme": "red"},
                    {"source": SOURCE, "format": "svg", "shown": "some"}, {"source": SOURCE, "format": "svg", "shown": [1]}, {"format": "svg"}):
            assert post_export(c, bad).status_code == 400, bad
        assert post_export(c, {"source": "그냥 글", "format": "svg"}).status_code == 400
        assert post_export(c, {"path": "마인드맵/없음.md", "n": 0, "format": "svg"}).status_code == 404


def test_markdown_round_trips_the_labels(project):
    page = add(project, "영업 계획", NOTE)
    saved, tree = saved_map(project, page)
    with client(project.root.parent) as c:
        got = post_export(c, {"path": saved["path"], "n": 0, "format": "md"})
        text = got.text
        assert got.headers["content-type"].startswith("text/markdown") and text.startswith("# 계획\n\n")
        for label in ("목표", "내가 쓴 것", "지울 것"):
            assert f"- {label}" in text
        assert "[[영업 계획#목표]]" in text
    back = [line.strip()[2:].split(" — ")[0].split(" (")[0] for line in text.split("\n") if line.strip().startswith("- ")]
    assert back == ["목표", "내가 쓴 것", "지울 것"]
    tree = m.parse("- 뿌리\n  - 가 — 아님\n    > 설명 `코드` [[링크]]\n")[0]
    out = m.outline_markdown(tree)
    assert "- 가 — 아님 — 설명 \\`코드\\` \\[\\[링크\\]\\]" in out


def test_pdf(project, monkeypatch):
    printed = []

    class Printer:
        def print_pdf(self, page, title):
            printed.append((page, title))
            return b"%PDF-1.7 fake"

    with client(project.root.parent) as c:
        monkeypatch.setattr(appshot, "RENDERER", Printer())
        got = post_export(c, {"source": SOURCE, "format": "pdf"})
        assert got.status_code == 200 and got.content == b"%PDF-1.7 fake" and got.headers["content-type"] == "application/pdf"
        page, title = printed[0]
        text = page.decode()
        assert title == "영업" and "<svg" in text and "<script" not in text and "@page{size:A4 landscape" in text and "<li>영업" in text and "환율 위험" in text
        monkeypatch.setattr(appshot, "RENDERER", None)
        monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
        refused = post_export(c, {"source": SOURCE, "format": "pdf"})
        assert refused.status_code == 409 and refused.json()["code"] == "no_browser" and refused.json()["error"].startswith("PDF를 만들 Edge 또는 Chrome")


def slides_of(source):
    from pptx import Presentation
    return Presentation(io.BytesIO(source))


def shape_count(shapes) -> int:
    """Every shape of a slide, those inside a group too (a diagram is one group of native shapes)."""
    return sum(1 + (shape_count(shape.shapes) if shape.shape_type == 6 else 0) for shape in shapes)


def test_pptx_one_slide_for_a_small_map_and_one_per_branch_for_a_large_one(project):
    big = "제목: 큰 지도\n- 큰 지도\n" + "".join(f"  - 가지 {b}\n" + "".join(f"    - 잎 {b}-{k}\n" for k in range(19)) for b in range(10))
    with client(project.root.parent) as c:
        small = post_export(c, {"source": SOURCE, "format": "pptx"})
        assert small.status_code == 200 and small.content[:2] == b"PK"
        deck = slides_of(small.content)
        assert len(deck.slides) == 1 and shape_count(deck.slides[0].shapes) > 10
        large = slides_of(post_export(c, {"source": big, "format": "pptx"}).content)
        assert len(large.slides) == 1 + 10
        assert all(shape_count(s.shapes) > 5 for s in large.slides)
    assert [s["title"] for s in v.slides_of(m.parse(big)[0])][:2] == ["큰 지도", "큰 지도: 가지 0"]
    first = v.slides_of(m.parse(big)[0])[0]["blocks"][0]
    assert first["lang"] == "mindmap" and "+19" in first["svg"] and first["text"].count("~") == 10   # the branches with their `+n`


def test_a_fence_in_a_note_is_drawn_by_the_shared_file_and_by_markdown(project):
    rel = add(project, "지도 노트", "# 지도 노트\n\n앞 글.\n\n```mindmap\n" + SOURCE + "```\n\n뒤 글.\n")
    built = wiki_share.build(project, rel)
    text = built.data.decode()
    assert '<svg' in text and 'class="dg-n"' in text and "다이어그램 원본 보기" in text and "- 위험" in text
    # the build checks every tag, attribute and address itself and refuses the file otherwise
    assert "<script" not in text and "javascript:" not in text
    html = md.to_html("```mindmap\n" + SOURCE + "```\n")
    assert "<svg" in html and 'class="dg-n"' in html and "다이어그램 원본 보기" in html
    broken = md.to_html("```mindmap\n그냥 글\n```\n")
    assert "다이어그램을 그리지 못했습니다" in broken and "그냥 글" in broken and "<svg" not in broken.split("<details")[0]


def test_a_fence_in_a_conversation_is_drawn_by_the_shared_chat(project):
    store = chats.ChatStore(project)
    node = store.create("chat", None, "대화")
    store.append(node["id"], {"id": "e1", "question": "지도로", "at": "2026-12-17T10:00:00", "text": "정리했습니다.\n\n```mindmap\n" + SOURCE + "```\n",
                              "assumptions": [], "clarification": None, "error": None, "sql": None, "result": None, "chart": None,
                              "images": [], "backend": "x", "model": "y", "seconds": 1, "evidence": [], "sources": [], "wiki_notes": []})
    built = chat_share.build(project, node["id"], True, 10)
    text = built.data.decode()
    assert 'class="dg-n"' in text and "<svg" in text and "다이어그램 원본 보기" in text and "<script" not in text


def test_the_third_language_of_the_door(project):
    assert "mindmap" in diagram_svg.LANGS
    scene = diagram_svg.scene_of("mindmap", SOURCE)
    assert scene.kind == "mindmap" and scene.title == "영업" and scene.nodes == 5
    for bad in ("", "그냥 글", "%% 주석만\n"):
        with pytest.raises(DiagramError):
            diagram_svg.scene_of("mindmap", bad)
    with pytest.raises(DiagramError) as caught:
        diagram_svg.scene_of("mindmap", "- 가\n" * 70_000)
    assert caught.value.code == "too_big"
    picture = diagram_svg.render("mindmap", SOURCE)
    assert "<svg" in picture.svg and svg.safe(picture.svg)
    fail = diagram_svg.figure_html("mindmap", "그냥 글")
    assert fail[1] is False and "다이어그램을 그리지 못했습니다" in fail[0]


def test_a_large_map_is_folded_in_a_fence_and_whole_in_an_export():
    big = m.clean({"label": "큰", "children": [{"label": f"가지 {b}", "children": [{"label": f"잎 {b}-{k}", "children": ["손자"]} for k in range(4)]}
                                              for b in range(15)]})[0]
    source = m.dump(big)
    shown = diagram_svg.to_svg(v.scene_of_source(source), "light")[0]
    whole = diagram_svg.to_svg(v.scene(big, "all"), "light")[0]
    assert shown.count('class="dg-n"') == 1 + 15 + 60 and whole.count('class="dg-n"') == 1 + 15 + 60 + 60   # the default fold: depth 2
    assert svg.safe(whole)


def test_five_hundred_boxes_of_three_lines_still_fit_the_safe_picture():
    long = "아주 긴 한국어 이름의 가지입니다 줄이 세 줄을 넘도록 계속 이어서 씁니다 정말 길게 이어집니다 끝까지 이어집니다 "
    tree = m.clean({"root": {"label": "루트" + long, "children": [
        {"label": f"가지 {b} " + long, "children": [f"잎 {b}-{k} " + long for k in range(49)]} for b in range(10)]}})[0]
    assert m.count(tree) == 500
    for theme in ("light", "dark"):
        text = diagram_svg.to_svg(v.scene(tree, "all"), theme)[0]
        assert svg.safe(text) and len(text) < svg.MAX and text.count('class="dg-n"') == 500
    assert v.samples_for(v.layout(tree, "all")) < v.SAMPLES and v.samples_for(v.layout(m.parse(SOURCE)[0], "all")) == v.SAMPLES
    assert len(v.curve({"x1": 0, "y1": 0, "x2": 56, "y2": 40, "mx": 28})) == 9
