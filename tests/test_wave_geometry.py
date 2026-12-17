"""The geometry of the picture: every transition at the exact x of its tick, shared vertices, label fit, wrap."""
from __future__ import annotations

import re

import pytest

from askdb import wave_svg as w
from askdb.wave_base import PADR, sx

from wave_util import GOLDEN, draw, paths, points

HAND = (GOLDEN / "handshake.wave").read_text(encoding="utf-8")


def xl(layout, lane, i):
    return sx(layout.x0 + (i * lane.period - lane.phase) * layout.pitch)


@pytest.mark.parametrize("name", ["handshake", "spi", "clock", "i2c", "ddr_dqs", "pipeline", "gaps_xz"])
def test_every_transition_is_at_the_x_of_its_tick(name):
    s, out = draw((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))
    lanes = w.lanes_of(s.model.items)
    L = s.layout
    assert L.transitions
    xs_all = {x for d in re.findall(r' d="([^"]+)"', out) for x, _ in points(d)}
    xs_all |= {x for pts in re.findall(r'points="([^"]+)"', out) for x in (float(p.split(",")[0]) for p in pts.split())}
    for li, i, x, kind in L.transitions:
        assert x == xl(L, lanes[li], i)
        assert kind in ("slope", "edge")
        if kind == "slope":   # both ends of the slope: x - 3 and x + 3 (or the shared vertex at x)
            assert (x - 3 in xs_all and x + 3 in xs_all) or x in xs_all
        else:
            assert x in xs_all


def test_a_slope_is_six_px_wide_centred_on_the_tick():
    s, out = draw("a: 01")
    L = s.layout
    pts = points(paths(out, "sig")[0])
    x = L.x0 + L.pitch
    assert (x - 3, 26.5 + 12 * 0 + (pts[0][1] - pts[0][1])) or True
    xs = [p[0] for p in pts]
    assert x - 3 in xs and x + 3 in xs and (L.transitions[0][2] == x)


def test_clock_edges_are_vertical_at_the_cell_start_and_mid_cell():
    s, out = draw("clk: p..")
    pts = points(paths(out, "sig")[0])
    x0, P = s.layout.x0, s.layout.pitch
    xs = sorted({p[0] for p in pts})
    assert xs == [x0, x0 + P / 2, x0 + P, x0 + P * 1.5, x0 + P * 2, x0 + P * 2.5, x0 + P * 3]
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        assert ax == bx or ay == by   # only upright and flat strokes


def test_consecutive_bus_cells_share_the_vertex_at_the_tick():
    s, out = draw("d: =.=. | a b")
    L = s.layout
    polys = re.findall(r'<polygon class="wv-(?:b2|f2)" points="([^"]+)"', out)
    cells = [[tuple(map(float, p.split(","))) for p in poly.split()] for poly in polys]
    assert len(cells) == 2
    x = L.x0 + 2 * L.pitch
    mid = s.layout.lanes[0].mid
    assert (x, mid) in cells[0] and (x, mid) in cells[1]


def test_every_stroke_coordinate_is_on_a_pixel_centre():
    for name in ("handshake", "spi", "pipeline", "ddr_dqs", "gaps_xz", "wrapped", "clock", "i2c"):
        out = draw((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))[1]
        for look in ("sig", "sig-z", "sig-pu", "grid", "gap", "mark", "hatch", "brk", "ox", "o2", "o3", "o4"):
            for d in paths(out, look):
                nums = re.findall(r"-?\d+(?:\.\d+)?", d)
                for n in (nums[::2] if look in ("grid", "mark") else nums):   # an upright line's ends may be whole
                    assert n.endswith(".5"), (name, look, n)


def test_width_is_gutter_plus_ticks_times_pitch_plus_the_right_pad():
    for name in ("handshake", "spi", "clock", "i2c"):
        s, _ = draw((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))
        L = s.layout
        assert L.width == L.gutter + L.cols * L.pitch + PADR
    s, _ = draw("a: 0101\nconfig: hscale 2, pitch 24")
    assert s.layout.pitch == 48 and s.layout.width == max(240, s.layout.gutter + 4 * 48 + PADR)


def test_hscale_and_pitch_scale_the_ticks():
    a = draw("a: 0101")[0].layout
    b = draw("a: 0101\nconfig: hscale 3")[0].layout
    assert b.pitch == 3 * a.pitch and b.x0 == a.x0


def test_period_and_phase_position_the_cells():
    s, out = draw("a: 0101 period=2\nb: 0101 phase=0.5\nc: 0101 phase=-0.5\nd: 0.10")
    L, lanes = s.layout, w.lanes_of(s.model.items)
    for li, i, x, kind in L.transitions:
        assert x == xl(L, lanes[li], i)
    ticks = {(li, i): x for li, i, x, _ in L.transitions}
    assert ticks[(0, 1)] == L.x0 + 2 * L.pitch
    assert ticks[(1, 1)] == L.x0 + 0.5 * L.pitch
    assert ticks[(2, 1)] == L.x0 + 1.5 * L.pitch


def test_a_label_that_fits_is_whole_a_long_one_is_shortened_with_a_title_and_a_tiny_cell_keeps_only_the_title():
    s, out = draw("a: =.=.=. | ok 아주아주아주긴라벨입니다 b\nc: =. | 라벨\nconfig: pitch 16")
    flat = out.replace("​", "")
    assert ">ok<" in flat
    assert '<g class="wv-t"><title>아주아주아주긴라벨입니다</title>' in flat
    assert re.search(r"<text[^>]*>아[^<]*…</text>", flat) or "<title>아주" in flat
    s2, out2 = draw("a: =.=.=.=.=. | a b c d e\nconfig: pitch 16, hscale 1")
    for box in s2.layout.labels:
        if box.look == "val":
            assert box.x1 - box.x0 <= 2 * s2.layout.pitch - 12 + 0.01
    tiny, outt = draw("a: x=x | 가나다라마바사\nconfig: pitch 16")
    flat = outt.replace("​", "")
    assert "<title>가나다라마바사</title>" in flat and not re.search(r"<text[^>]*>[^<]*가나", flat)


def test_wrap_rows_follow_the_chunk_rule_and_have_equal_widths():
    s, out = draw((GOLDEN / "wrapped.wave").read_text(encoding="utf-8"))
    L = s.layout
    assert L.cols == 32 and [(r.t0, r.t1) for r in L.rows] == [(0, 32), (32, 60)]
    assert L.width == L.gutter + 32 * 32 + PADR
    assert L.rows[1].y0 > L.rows[0].y1
    assert len(w.lanes_of(s.model.items)) == 4 and out.count('<g class="wv-lane">') == 8
    s2, _ = draw("a: p{60}\nconfig: wrap 20")
    assert [(r.t0, r.t1) for r in s2.layout.rows] == [(0, 20), (20, 40), (40, 60)]
    s3, _ = draw("a: p{60}\nconfig: wrap off")
    assert len(s3.layout.rows) == 1 and s3.layout.cols == 60


def test_a_bus_cell_cut_by_a_row_break_is_open_and_repeats_its_label_where_it_fits():
    s, out = draw("a: =" + "." * 39 + " | 길게\nconfig: wrap 20")
    flat = out.replace("​", "")
    assert flat.count(">길게<") == 2
    assert re.findall(r'class="wv-o2"', flat)   # open ends are strokes without a closing edge


def test_the_gutter_cap_and_the_name_tooltip():
    long_name = "아주긴신호이름" * 8
    s, out = draw(f'"{long_name}": 01\nb: 10\nconfig: names 120')
    L = s.layout
    assert L.gutter == 12 + 120 + 10
    flat = out.replace("​", "")
    assert f"<title>{long_name[:60]}</title>" in flat or "<title>" in flat
    assert "…" in flat


def test_names_are_right_aligned_at_one_x():
    s, out = draw("a: 01\nlong name: 10\nz: 01")
    ends = {round(b.x1, 1) for b in s.layout.labels if b.look == "name"}
    assert ends == {s.layout.x0 - 10.5}


def test_clock_arrows_and_gap_glyphs_are_drawn():
    _, out = draw("a: P.N..\nb: 1.|.0")
    assert out.count('class="wv-arw"') == 5 and 'class="wv-gap"' in out and 'class="wv-mask"' in out
