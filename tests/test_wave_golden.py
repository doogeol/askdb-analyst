"""The golden corpus of ```wave pictures: bytes equal the snapshot, drawn twice the same, safe, in the share allow-list."""
from __future__ import annotations

import os

import pytest

from askdb import svg, wave_svg

from wave_util import GOLDEN, allowed, draw

NAMES = sorted(p.stem for p in GOLDEN.glob("*.wave"))


def source(name: str) -> str:
    return (GOLDEN / f"{name}.wave").read_text(encoding="utf-8")


def drawn(name: str, theme: str = "light", monkeypatch=None):
    if name == "fallback_table":   # a layout that fails: the lanes come as a table
        def boom(*a, **k):
            raise RuntimeError("시험용 오류")
        monkeypatch.setattr(wave_svg, "lay_out", boom)
    return draw(source(name), theme)


def test_the_corpus_is_there():
    for need in ("clock", "handshake", "spi", "i2c", "ddr_dqs", "pipeline", "bus_arrows", "wavedrom_json", "wrapped",
                 "gaps_xz", "fallback_table"):
        assert need in NAMES


@pytest.mark.parametrize("name", NAMES)
def test_bytes_equal_the_snapshot(name, monkeypatch):
    _, out = drawn(name, monkeypatch=monkeypatch)
    path = GOLDEN / f"{name}.svg"
    if os.environ.get("ASKDB_WAVE_GOLDEN"):
        path.write_text(out, encoding="utf-8", newline="\n")
    assert path.exists(), f"missing snapshot (ASKDB_WAVE_GOLDEN=1): {name}"
    assert out == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", NAMES)
def test_same_bytes_twice_safe_and_in_the_allow_list(name, monkeypatch):
    s, out = drawn(name, monkeypatch=monkeypatch)
    assert drawn(name, monkeypatch=monkeypatch)[1] == out
    assert svg.safe(out) and out.startswith("<svg") and "style=" not in out and "href" not in out
    assert allowed(out) == []
    for theme in ("dark", "auto"):
        other = drawn(name, theme, monkeypatch)[1]
        assert svg.safe(other) and allowed(other) == []
    page = s.svg(page=True)[0]
    assert "<style>" not in page and svg.safe(page)
    assert not s.layout.degraded or name == "fallback_table"
    if name != "fallback_table":
        assert s.layout.degraded is None


def test_the_fallback_is_a_table_not_the_code(monkeypatch):
    s, out = drawn("fallback_table", monkeypatch=monkeypatch)
    assert s.layout.degraded == "table" and "표로 보여" in out
    flat = out.replace("\u200b", "")
    assert "<pre" not in flat and "data" in flat and "x.=..x.." in flat


@pytest.mark.parametrize("name", ["handshake", "spi", "clock"])
def test_the_rule_examples_draw_without_notes(name):
    s, _ = draw(source(name))
    assert not s.layout.notes and s.layout.degraded is None


def test_the_slide_gets_native_shapes_with_the_lane_names_as_text():
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.util import Inches

    s, _ = draw(source("pipeline"))
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.33), Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    s.pptx(slide.shapes, .6, 1.0, 12.1, 5.5)
    kinds = {sh.shape_type for sh in slide.shapes}
    assert MSO_SHAPE_TYPE.FREEFORM in kinds and MSO_SHAPE_TYPE.TEXT_BOX in kinds and len(slide.shapes) <= 1500
    said = {sh.text_frame.text for sh in slide.shapes if sh.has_text_frame}
    assert {"clk", "IF", "ID", "EX", "MEM", "WB", "I1"} <= said


def test_a_figure_over_the_shape_budget_becomes_one_note_box():
    from pptx import Presentation
    from pptx.util import Inches

    s, _ = draw("\n".join(f"s{i}: " + "01" * 40 for i in range(40)))
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    s.pptx(slide.shapes, .5, .5, 9, 6)
    assert len(slide.shapes) <= 1500
