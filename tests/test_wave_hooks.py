"""```wave in every place a diagram goes (docs/design-wave.md 11): the hooks into the shared files."""
import base64
import io
import re
from types import SimpleNamespace as NS

import pytest
from starlette.testclient import TestClient

from askdb import (boardfiles, chat_share, dash_fs, diagram_svg as dsvg, faithful, md, slides, svg, visuals, wave_data,
                   wave_svg, web, wiki_share)
from askdb.config import Project
from test_board import answer, seed
from test_dash_objects import DASH, full_entry, new, pin, project, stored  # noqa: F401
from test_web import client

DIGITAL = "제목: 핸드셰이크\nclk: p{6}\nvalid: 0.1...0\ndata: x.=..x | 0xA5\nhead: tick 0\n"
ANALOG = "x: 시간 s\ny: V\nrange: 0..5m\ntrace vout: sin freq=1k amp=1.5\nmeasure: min max rms freq\n"
ORIGIN = {"Origin": "http://127.0.0.1:8765"}


def fence(body, lang="wave"):
    return f"```{lang}\n{body}```"


def test_the_language_is_known_everywhere_diagrams_are():
    assert "wave" in dsvg.LANGS and dsvg.KINDS["wave"] == "파형"
    assert dsvg.scene_of("wave", DIGITAL).kind == "wave"
    assert dsvg.CLASSES >= {"wv-sig", "wv-lane", "wv-tr1"} and ".wv-sig{" in dsvg.page_css().replace(" ", "")


def test_mermaid_and_diagram_are_untouched_by_the_hooks():
    for lang, text in (("diagram", "a -> b"), ("mermaid", "flowchart TD\nA --> B")):
        one = dsvg.render(lang, text).svg
        assert one == dsvg.render(lang, text).svg and "wv-" not in one and "<svg" in one


def test_the_figure_of_a_page_has_the_picture_the_source_and_both_downloads():
    html, drawn = dsvg.figure_html("wave", DIGITAL, 3)
    assert drawn and html.count("<svg") == 1 and 'download="wave-3.svg"' in html and 'download="wave-3.json"' in html
    assert '<details class="dg-src">' in html and "0xA5" in html
    page = md.to_html("글\n\n" + fence(DIGITAL))
    assert 'download="wave-1.svg"' in page and 'download="wave-1.json"' in page
    html, drawn = dsvg.figure_html("wave", ANALOG, 1)   # no digital lane: no WaveDrom JSON
    assert drawn and ".json" not in html and 'download="wave-1.svg"' in html
    broken, drawn = dsvg.figure_html("wave", "", 1)
    assert not drawn and "파형을 그리지 못했습니다" in broken and "<pre>" in broken


def test_a_json_download_passes_the_share_lists_and_hostile_ones_do_not():
    # the risk of design 15: faithful is asked first and must say "not mine" (None), never False
    assert faithful.attribute_ok("a", "download", "wave-1.json") is None
    assert faithful.attribute_ok("a", "href", "data:application/json;base64,e30=") is None
    assert dsvg.attribute_ok("a", "download", "wave-1.json") is True
    assert dsvg.attribute_ok("a", "href", "data:application/json;base64,e30=") is True
    page = md.to_html(fence(DIGITAL))
    for check in (wiki_share.check, chat_share.check, boardfiles.check):
        check(page)
        for bad in ('<a href="data:text/html;base64,eA==" download="wave-1.json">x</a>',
                    '<a href="data:application/json;base64,eA==" download="evil.json">x</a>',
                    '<a href="data:application/javascript;base64,eA==" download="wave-1.json">x</a>',
                    '<a href="javascript:alert(1)" download="wave-1.svg">x</a>',
                    '<path class="wv-nope" d="M0 0"/>', '<path class="wv-sig" d="M0 0" onclick="x"/>'):
            with pytest.raises(wiki_share.ShareError):
                check(bad)
    for data in re.findall(r'href="data:application/json;base64,([^"]+)"', page):
        assert base64.b64decode(data).decode("utf-8").startswith("{")


def test_a_shared_note_and_a_dashboard_page_carry_the_wave(tmp_path):
    project = Project(tmp_path / "ws" / "p")
    project.init()
    path = project.wiki / "노트" / "파형.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ntitle: 파형\n---\n# 파형\n\n" + fence(DIGITAL) + "\n\n" + fence(ANALOG), encoding="utf-8")
    built = wiki_share.build(project, "노트/파형.md")
    text = built.data.decode("utf-8")
    assert text.count("<svg") == 2 and "wave-1.json" in text and ".wv-sig{" in text.replace(" ", "")
    assert "<script" not in text.lower() and "style=" not in text
    assert built.report["diagrams"] == 2 and built.report["diagrams_failed"] == 0
    card = {"id": "d0123456789", "type": "diagram", "w": 6, "h": 4, "title": "파형", "source": DIGITAL, "lang": "wave"}
    page = boardfiles.to_html([card], "보드", project=project)
    assert "<svg" in page and "wv-" in page
    boardfiles.check(re.search(r"<figure class=\"dg-fig.*?</figure>", page, re.S)[0])


def test_slides_draw_the_wave_as_a_picture_with_its_source_in_the_notes():
    # 0.8.10: the PowerPoint writer draws diagrams from a plan of native elements; a waveform goes in as the
    # picture of its own renderer (native waveform shapes are a later step).
    deck = slides.from_entry({"question": "질문", "text": "## 타이밍\n\n" + fence(DIGITAL)}, "p")
    blocks = [b for s in deck["slides"] for b in s.get("blocks", []) if b["type"] == "image" and "svg" in b]
    assert len(blocks) == 1 and svg.safe(blocks[0]["svg"])
    assert any("wave" in str(sl.get("notes", "")) for sl in deck["slides"])
    from pptx import Presentation
    prs = Presentation(io.BytesIO(slides.to_pptx(deck, "p")))
    assert any(sh.shape_type == 13 for s in prs.slides for sh in s.shapes)   # a picture
    for s in prs.slides:
        for shape in s.shapes:
            assert 0 <= shape.left and shape.left + shape.width <= prs.slide_width + 1
            assert 0 <= shape.top and shape.top + shape.height <= prs.slide_height + 1


def test_the_route_answers_with_picture_readout_and_the_wavedrom_json(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        send = lambda data: c.post("/api/projects/shop/wiki/diagram", json=data, headers=ORIGIN)  # noqa: E731
        got = send({"source": DIGITAL, "theme": "dark", "lang": "wave"})
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["svg"].startswith("<svg") and body["width"] > 0 and body["readout"]["v"] == 1
        assert body["degraded"] is None and body["wavedrom"].lstrip().startswith("{") and "frozen" in body
        analog = send({"source": ANALOG, "lang": "wave"}).json()
        assert analog["readout"]["analog"][0]["name"] == "vout" and analog["wavedrom"] is None
        big = send({"source": "x" * (wave_svg.MAX_SOURCE + 1), "lang": "wave"})
        assert big.status_code == 400 or big.status_code == 422
        many = send({"source": "".join(f"s{i}: p{{4}}\n" for i in range(wave_svg.LIMITS["lanes"] + 5)), "lang": "wave"})
        assert many.status_code == 422 and many.json()["code"] == "diagram"
        assert send({"source": '{"assign": [["out", ["~&", "a", "b"]]]}', "lang": "wave"}).status_code == 422
        old = send({"source": "flowchart TD\nA --> B"}).json()   # mermaid replies are unchanged
        assert set(old) == {"svg", "width", "height", "qa"}
        unfrozen = send({"source": "from: table nothing.here t=ts v=a\n", "lang": "wave"})
        assert unfrozen.status_code == 200 and "자료" in unfrozen.text


def test_the_fence_aliases_are_renamed_and_a_broken_wave_is_reported():
    text = "앞\n\n```wavedrom\n" + DIGITAL + "```\n\n```timing\nclk: p{4}\n```\n\n```waveform\nq: pp\n```\n"
    fixed, count = visuals.repair_fences(text)
    assert count == 3 and fixed.count("```wave\n") == 3 and "```wavedrom" not in fixed and "```timing" not in fixed
    assert visuals.repair_fences(fixed)[1] == 0   # idempotent
    assert visuals.check_fences(fixed) == []
    bad = visuals.check_fences("```wave\n\n```\n\n```mermaid\nflowchart TD\nA --> B\n```\n\n```wave\n제목: 비었음\n```")
    assert [f["lang"] for f in bad] == ["wave", "wave"] and [f["n"] for f in bad] == [0, 2] and all(f["why"] for f in bad)
    got = visuals.answer_hook(None, None, None, NS(text="```wavedrom\n" + DIGITAL + "```", result=None))
    assert got["visual_check"]["fixed"] == 1 and got["visual_check"]["failed"] == []


def test_the_answer_hook_freezes_from_result_so_the_stored_answer_needs_no_data():
    result = {"columns": ["t", "v"], "rows": [[i * 0.001, (i % 7) * 0.5] for i in range(40)], "truncated": False}
    found = NS(text="값입니다.\n\n```wave\nx: 시간 s\ny: V\nfrom: result t=t v=v\n```\n", result=result)
    got = visuals.answer_hook(None, None, NS(plain=False), found)
    assert got["visual_check"]["fixed"] == 1 and got["visual_check"]["failed"] == []
    assert "from: result" not in found.text.replace("# from:", "") and "csv:" in found.text
    assert not wave_svg.scene(re.search(r"```wave\n(.*?)```", found.text, re.S)[1]).layout.notes  # drawn with no data at all
    again = NS(text=found.text, result=None)
    assert visuals.answer_hook(None, None, NS(plain=False), again) == {} and again.text == found.text   # nothing left to freeze
    nothing = NS(text="```wave\nfrom: result t=t v=v\n```", result=None)   # no result: stays honest, never invented
    visuals.answer_hook(None, None, NS(plain=False), nothing)
    assert "from: result" in nothing.text
    plain = NS(text="```wave\nfrom: table a.b t=t v=v\n```", result=None)   # a plain conversation reads no tables
    visuals.answer_hook(None, None, NS(plain=True), plain)
    assert "from: table" in plain.text


def test_a_dashboard_diagram_card_takes_wave_from_an_op_and_from_an_answer(project):
    cid, eid = seed(project, answer(text="앞\n\n" + fence(DIGITAL) + "\n", at="2026-12-01T10:00:00"))
    with client(project.root.parent) as c:
        a = new(c)
        shown = c.get(f"{DASH}/b/{a['id']}").json()
        done = c.request("PATCH", f"{DASH}/b/{a['id']}", json={"sha": shown["sha"], "ops": [
            {"op": "diagram", "title": "타이밍", "source": ANALOG, "lang": "wave"}]}, headers={"Origin": "http://127.0.0.1:8765"})
        assert done.status_code == 200, done.text
        assert done.json()["dashboard"]["cards"][0]["lang"] == "wave"
        bad = c.request("PATCH", f"{DASH}/b/{a['id']}", json={"sha": done.json()["dashboard"]["sha"], "ops": [
            {"op": "diagram", "source": "a", "lang": "gantt"}]}, headers={"Origin": "http://127.0.0.1:8765"})
        assert bad.status_code == 400 and "wave" in bad.json()["error"]
        pinned = pin(c, a["id"], cid, eid, [{"kind": "diagram", "text": DIGITAL.rstrip("\n")}])
        assert pinned.status_code == 201, pinned.text
        card = stored(project, a["id"])["cards"][-1]
        assert card["type"] == "diagram" and card["lang"] == "wave" and card["source"].startswith("제목")
    assert "wave" in dash_fs.DIAGRAM_LANGS


def test_the_ai_notes_and_triggers():
    out, only, fields = wave_svg.extra_hook(None, None, {}, {"question": "SPI 타이밍 파형 그려줘"})
    assert out and "```wave" in out[0] and only is None
    for yes in ("I2C 신호를 그려 줘", "클럭과 데이터의 셋업 홀드 타이밍 다이어그램", "waveform of a UART frame", "오실로 파형 보여줘"):
        assert wave_svg.extra_hook(None, None, {}, {"question": yes})[0], yes
    for no in ("신호등 일정 알려줘", "타이밍이 언제야", "지난달 매출 알려줘"):
        assert wave_svg.extra_hook(None, None, {}, {"question": no})[0] == [], no
    from askdb import wiki_ai
    assert "```wave" in wave_svg.WIKI_RULE and wiki_ai.wave_svg is wave_svg


def test_the_resolver_is_what_the_endpoint_hands_the_drawing(tmp_path):
    seen = []
    real = wave_data.resolver

    def spy(project, result=None, tables=True):
        seen.append(project)
        return real(project, result, tables)

    project = Project(tmp_path / "ws" / "shop")
    project.init()
    import askdb.web_wiki_more as more
    more.wave_data.resolver = spy
    try:
        with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
            c.cookies.set("askdb_8765", "tok")
            c.post("/api/projects/shop/wiki/diagram", json={"source": DIGITAL, "lang": "wave"}, headers=ORIGIN)
    finally:
        more.wave_data.resolver = real
    assert len(seen) == 1 and seen[0].root.name == "shop"


def test_the_endpoint_offers_the_frozen_copy_of_a_live_table_wave(tmp_path):
    import duckdb
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    con = duckdb.connect(str(project.warehouse))
    con.execute("CREATE TABLE sig AS SELECT i * 0.001 AS ts, sin(i * 0.05) AS v FROM range(3000) t(i)")
    con.close()
    src = "x: 시간 s\ny: V\nfrom: table sig t=ts v=v\nmeasure: min max rms\n"
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        got = c.post("/api/projects/shop/wiki/diagram", json={"source": src, "lang": "wave"}, headers=ORIGIN).json()
        assert got["readout"]["analog"][0]["name"] == "v" and got["frozen"] and "trace v: env" in got["frozen"]
        assert "from: table" not in got["frozen"].replace("# from:", "")
        plain = c.post("/api/projects/shop/wiki/diagram", json={"source": ANALOG, "lang": "wave"}, headers=ORIGIN).json()
        assert plain["frozen"] is None
    again = wave_svg.scene(got["frozen"])   # pasted over the fence: draws with no data access
    assert not again.layout.notes and again.readout()["analog"][0]["name"] == "v"
