"""The gate on every static path (design-layout-qa.md section 7): the page, the download, the deck and the share file
show the checked picture; a repaired picture carries one quiet line; the share sanitizers accept `dg-qa`, `any` and
`scroll wide` and nothing else new; tables are checked from their text; the slide table keeps room for its longest
word; /wiki/diagram answers with the record."""
from __future__ import annotations

import base64
import datetime as dt
import io
import re
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from layoutqa_corpus import CORPUS, lang_of  # noqa: E402

from askdb import chat_share, diagram, diagram_svg as ds, faithful, layout_qa as lq, slides, svg, web, wiki_share  # noqa: E402
from askdb.config import Project  # noqa: E402
from tests.test_wiki_assets import project  # noqa: E402,F401
from tests.test_wiki_share import built  # noqa: E402

FAN = CORPUS["flow_wide_fanout"]   # repaired: the direction is turned
CLEAN = CORPUS["flow_back_edges"]  # passes at once


@pytest.fixture(autouse=True)
def fresh():
    ds.checked_scene.cache_clear()
    yield


# --- one gate: the page, the download and the deck show the same checked picture ----------------------------------------

def test_render_is_the_checked_scene_drawn():
    for lang, source in (("mermaid", FAN), ("mermaid", CLEAN), ("diagram", CORPUS["box_spec_groups"])):
        scene, qa = ds.checked_scene(lang, source)
        picture = ds.render(lang, source, page=True)
        assert picture.svg == ds.to_svg(scene, "auto", None, True)[0] and picture.qa == qa
        assert picture.scene is scene


def test_the_view_reaches_render_and_the_scene_cache_is_keyed_by_it():
    narrow, wide = ds.render("mermaid", CORPUS["flow_lr_long_korean"], view=360), ds.render(
        "mermaid", CORPUS["flow_lr_long_korean"], view=1100)
    assert narrow.svg != wide.svg and narrow.qa["view"] == 360 and wide.qa["view"] == 1100


def test_the_download_is_the_checked_picture_and_a_repaired_one_says_so():
    html, drawn, qa = ds.figure_parts("mermaid", FAN, 3)
    assert drawn and qa["state"] == "fixed"
    data = re.search(r'href="data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)"', html)[1]
    scene = ds.checked_scene("mermaid", FAN)[0]
    assert base64.b64decode(data).decode("utf-8") == ds.to_svg(scene, "auto")[0]
    assert f'<p class="dg-qa">자동으로 고친 항목 {len(qa["fixed"])}개</p>' in html
    assert '<details class="dg-src"><summary>자세히</summary><ul><li>' in html and "회사" not in html
    assert qa["fixed"][0]["text"] in html


def test_a_picture_that_passes_adds_nothing_to_a_file():
    html, drawn, qa = ds.figure_parts("mermaid", CLEAN)
    assert drawn and qa["state"] == "pass" and "dg-qa" not in html and "자세히" not in html
    assert ds.figure_html("mermaid", CLEAN) == (html, True)


def test_a_failed_drawing_still_says_why_and_has_no_record():
    html, drawn, qa = ds.figure_parts("mermaid", "flowchart TD\nA -->")
    assert not drawn and qa == {} and "dg-fail" in html


def test_the_unfixed_and_the_fallback_lines_are_the_states_words():
    base = {"v": 1, "what": "diagram", "fixed": [], "left": [{"rule": "crossing", "n": 3, "hard": False,
                                                              "text": "선이 서로 엇갈리는 곳이 3곳 남아 있습니다"}]}
    assert '<p class="dg-qa">고치지 못한 항목 1개</p>' in ds._qa_html({**base, "state": "unfixed"})
    assert ds._qa_html({**base, "state": "fallback"}).startswith('<p class="dg-qa">자동 배치로 다시 그렸습니다</p>')
    assert ds._qa_html({**base, "state": "pass"}) == "" and ds._qa_html({}) == ""


def test_a_picture_shown_at_its_own_size_scrolls():
    wide = "flowchart TD\nR[중앙 허브]\n" + "\n".join(f"R --> C{i}[하위 시스템 {i} 연동 모듈]" for i in range(14))
    scene, qa = ds.checked_scene("mermaid", wide, 360)
    html = ds.figure_parts("mermaid", wide)[0]
    assert ('dg-fig dg-wide' in html) == bool(ds.checked_scene("mermaid", wide)[1]["natural"] or
                                              ds.render("mermaid", wide).width > 1100)


def test_the_slide_draws_the_checked_picture_and_says_what_could_not_be_made_clean(monkeypatch):
    blocks = slides.diagram_blocks("mermaid", FAN)
    assert blocks and blocks[0]["type"] == "diagram" and blocks[0]["svg"].startswith("<svg")
    left = {"v": 1, "what": "diagram", "state": "unfixed", "plan": "P2", "score": 200, "fixed": [], "left": [
        {"rule": "crossing", "n": 9, "hard": False, "text": "선이 서로 엇갈리는 곳이 9곳 남아 있습니다"}],
        "view": 1164, "min_text_px": 13.0, "natural": False}
    scene = ds.scene_of("mermaid", CLEAN)
    monkeypatch.setattr(ds, "checked_scene", lambda lang, source, view=680: (scene, left))
    assert "고치지 못한 항목 1개" in slides.diagram_blocks("mermaid", CLEAN)[0]["notes"]
    monkeypatch.setattr(ds, "checked_scene", lambda lang, source, view=680: (scene, {**left, "state": "pass"}))
    assert "고치지 못한 항목" not in slides.diagram_blocks("mermaid", CLEAN)[0]["notes"]


# --- the share sanitizers -------------------------------------------------------------------------------------------

def check_page(html: str):
    parser = wiki_share._Allowed()
    parser.feed(html)
    parser.close()


def test_the_share_checkers_accept_the_quiet_line_and_the_new_classes():
    html = ds.figure_parts("mermaid", FAN)[0]
    assert "dg-qa" in html
    check_page(html)
    for tag, name, value in (("p", "class", "dg-qa"), ("details", "class", "dg-src")):
        assert ds.attribute_ok(tag, name, value) is True
    assert {"any", "scroll wide"} <= wiki_share.CLASSES
    assert {"any", "scroll wide", "scroll fx-table wide", "scroll fx-table fx-keep wide"} <= faithful.CLASSES
    assert {"any", "scroll wide"} <= chat_share.CLASSES
    for html_ in ('<div class="scroll wide"><table><tr><td class="any">x</td></tr></table></div>',):
        check_page(html_)


def test_and_nothing_else_new():
    for bad in ('<p class="dg-qa extra">x</p>', '<div class="wide">x</div>', '<td class="any r">x</td>',
                '<p class="dg-qa" style="color:red">x</p>', '<p class="lq-note">x</p>', '<div class="scroll fx-wide">x</div>'):
        with pytest.raises(Exception):
            check_page(bad)
    assert ds.attribute_ok("svg", "data-qa", "1") is False


def test_the_picture_itself_gained_no_attribute_or_class():
    for lang, source in (("mermaid", FAN), ("diagram", CORPUS["box_spec_groups"]), ("mermaid", CORPUS["er"])):
        out = ds.render(lang, source, page=True).svg
        assert svg.safe(out)
        for tag, attrs in re.findall(r"<(\w+)((?: [\w-]+=\"[^\"]*\")*)\s*/?>", out):
            for name, value in re.findall(r' ([\w-]+)="([^"]*)"', attrs):
                assert ds.attribute_ok(tag, name.lower(), value) is True, (tag, name, value)


def test_a_share_file_with_a_repaired_picture_and_a_wide_table_passes_its_own_check(project):
    columns = 6
    head = "| " + " | ".join(f"항목 {i}" for i in range(columns)) + " |\n|" + "---|" * columns + "\n"
    row = "| " + " | ".join(["보고서 제목이 꽤 긴 편입니다 정말로", LONG, *["설명 문장이 길게 이어집니다 매우"] * 4]) + " |\n"
    out = built(project, "```mermaid\n" + FAN + "\n```\n\n" + head + row + "| 접수 ▶ 처리 | 끝 | 가 | 나 | 다 | 라 |\n")
    page = out.data.decode("utf-8")
    assert '<p class="dg-qa">' in page and "<details class=\"dg-src\"><summary>자세히</summary>" in page
    assert '<div class="scroll wide">' in page and '<td class="any">' in page
    assert "접수\u00a0▶ 처리" in page
    assert out.report["diagrams"] == 1 and out.report["diagrams_fixed"] == 1 and out.report["diagrams_unfixed"] == 0
    check_page(page.split("<body>")[1].split("</body>")[0])


def test_the_diagram_count_of_a_report_names_the_repaired_pictures():
    counts = {}
    ds.tally_qa(counts, {"state": "fixed"})
    ds.tally_qa(counts, {"state": "fallback"})
    ds.tally_qa(counts, {"state": "unfixed"})
    ds.tally_qa(counts, {"state": "pass"})
    ds.tally_qa(counts, {})
    assert counts == {"diagrams_fixed": 2, "diagrams_unfixed": 1}
    view = faithful.View()
    view.diagram("mermaid", FAN)
    view.diagram("mermaid", CLEAN)
    view.diagram("mermaid", "flowchart TD\nA -->")
    assert view.counts["diagrams"] == 2 and view.counts["diagrams_failed"] == 1
    assert view.counts["diagrams_fixed"] == 1 and view.counts["diagrams_unfixed"] == 0


# --- static tables ---------------------------------------------------------------------------------------------------

LONG = "https://example.org/" + "reports/2026/quarter-" * 4 + "summary?id=12345&view=full"


def test_a_table_with_a_long_address_is_found_and_repaired_by_rule():
    found = lq.check_table(["이름", "주소"], [["보고서", LONG], ["표", "짧음"]], 680)
    assert found["what"] == "table" and found["state"] == "fixed" and found["plan"] == ""
    assert [x["rule"] for x in found["fixed"]] == ["t_token_wide"] and found["left"] == []
    assert found["fixed"][0]["text"] == "칸을 넓히던 긴 주소나 코드 1곳을 줄바꿈되게 했습니다"
    assert list(found) == ["v", "what", "state", "plan", "score", "fixed", "left", "view", "min_text_px", "natural"]
    clean = lq.check_table(["이름", "값"], [["가", "1"], ["나", "2"]], 680)
    assert clean["state"] == "pass" and clean["fixed"] == [] and lq.headline(clean) == "표 검수 통과"


def test_twelve_columns_scroll_and_say_so():
    columns = [f"항목 이름 {i}" for i in range(12)]
    rows = [[f"값 {r} {c} 입니다" for c in range(12)] for r in range(5)]
    found = lq.check_table(columns, rows, 680)
    assert "t_hscroll" in [x["rule"] for x in found["fixed"]]
    assert lq.table_scan(columns, rows, 680)["wide"] is True
    assert lq.table_scan(columns[:3], rows, 680)["wide"] is False
    assert lq.table_scan(columns[:5], rows, 360)["wide"] is True   # the narrow view asks for more


def test_an_arrow_alone_at_a_line_start_is_always_repaired():
    found = lq.check_table(["단계"], [["접수 ▶ 처리"], ["시작 → 끝"]], 680)
    assert [(x["rule"], x["n"]) for x in found["fixed"]] == [("x_arrow_start", 2)]


def test_a_thousand_rows_cost_as_little_as_ninety():
    rows = [[f"행 {i}", f"https://example.org/{i}", str(i)] for i in range(1000)]
    started = time.perf_counter()
    for _ in range(5):
        lq.check_table(["이름", "주소", "값"], rows, 680)
    assert (time.perf_counter() - started) / 5 < 0.03
    small = lq.table_scan(["a", "b", "c"], rows[:90], 680)
    assert lq.table_scan(["a", "b", "c"], rows, 680)["fired"] == small["fired"]


def test_the_extreme_cell_far_down_is_the_one_thing_the_sample_may_miss():
    rows = [[f"행 {i}", "x"] for i in range(1000)]
    rows[999][1] = LONG   # the last row is far below the 30 first rows and the sampled ones
    assert lq.table_scan(["a", "b"], rows, 680)["tokens"] in ([], [1])   # documented: caught only when it scrolls into view


def test_bind_arrows_and_soften():
    nb, zw = "\u00a0", "\u200b"
    assert lq.bind_arrows("접수 → 처리 ▶ 끝") == f"접수{nb}→ 처리{nb}▶ 끝"
    assert lq.bind_arrows("가→나") == "가→나" and lq.bind_arrows("") == "" and lq.bind_arrows("그냥 글") == "그냥 글"
    assert lq.bind_arrows("a  → b") == f"a{nb}→ b"
    assert lq.soften("짧은 글 a/b") == "짧은 글 a/b"
    out = lq.soften(LONG)
    assert out != LONG and out.replace(zw, "") == LONG and out.count(zw) >= 8
    assert not out.endswith(zw) and zw * 2 not in out
    assert lq.soften("a" * 60) == "a" * 60   # nothing to break at: left whole


# --- the deck ---------------------------------------------------------------------------------------------------------

def test_a_deck_with_a_repaired_picture_and_a_long_address_builds_to_a_file():
    from pptx import Presentation

    text = ("## 검수\n\n```mermaid\n" + FAN + "\n```\n\n| 이름 | 주소 |\n|---|---|\n| 보고서 | " + LONG + " |\n"
            "| 접수 ▶ 처리 | 끝 |\n")
    deck = slides.deck({"id": "e1", "question": "검수", "at": "2026-12-17T09:00:00", "text": text, "assumptions": [],
                        "result": None, "chart": None}, "sample", "auto")
    assert [b for s in deck["slides"] for b in s["blocks"] if b["type"] == "diagram"]
    prs = Presentation(io.BytesIO(slides.to_pptx(deck, "sample")))
    cells = [c.text for s in prs.slides for sh in s.shapes if sh.has_table for r in sh.table.rows for c in r.cells]
    assert "".join(cells).replace("\u200b", "").count("https://example.org/") == 1


# --- the route ---------------------------------------------------------------------------------------------------------

def test_the_route_answers_with_the_record_and_takes_a_view(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        send = lambda data: c.post("/api/projects/shop/wiki/diagram", json=data, headers={"Origin": "http://127.0.0.1:8765"})
        found = send({"source": FAN, "theme": "light"}).json()
        assert list(found) == ["svg", "width", "height", "qa"]
        qa = found["qa"]
        assert list(qa) == ["v", "what", "state", "plan", "score", "fixed", "left", "view", "min_text_px", "natural"]
        assert qa["state"] == "fixed" and qa["view"] == 680 and qa["plan"] == "P3"
        narrow = send({"source": FAN, "view": 300}).json()["qa"]   # the nearest of 360 / 680 / 1100
        assert narrow["view"] == 360
        assert send({"source": FAN, "view": 5000}).json()["qa"]["view"] == 1100
        assert send({"source": FAN, "view": "wide"}).json()["qa"]["view"] == 680   # not a number: the default
        assert send({"source": CLEAN}).json()["qa"]["state"] == "pass"
        assert send({"source": "flowchart TD\nA -->"}).status_code == 422   # a syntax error is still refused


def test_diagram_render_returns_the_record():
    drawn = diagram.render(FAN, "dark", 1100)
    assert drawn.qa["view"] == 1100 and drawn.svg.startswith("<svg") and drawn.width > 0
