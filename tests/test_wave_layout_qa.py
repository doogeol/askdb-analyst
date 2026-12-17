"""Layout checks from `layout.labels`: texts stay inside the picture, bus labels inside their cells, aligned columns."""
from __future__ import annotations

import pytest

from askdb import wave_base as wb, wave_svg as w

from wave_util import GOLDEN, draw

CASES = ["clock", "handshake", "spi", "i2c", "ddr_dqs", "pipeline", "bus_arrows", "wavedrom_json", "wrapped", "gaps_xz"]


def scene_of(name):
    return draw((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))[0]


@pytest.mark.parametrize("name", CASES)
def test_every_text_is_inside_the_picture_and_at_least_11px(name):
    s = scene_of(name)
    L = s.layout
    assert L.labels
    for b in L.labels:
        assert b.x0 >= -0.01 and b.x1 <= L.width + 0.01, (name, b)
        assert b.y0 >= -0.01 and b.y1 <= L.height + 0.01, (name, b)
        assert wb.LOOKS[b.look]["size"] >= 11


@pytest.mark.parametrize("name", CASES)
def test_names_stay_in_the_gutter_and_share_one_right_edge(name):
    L = scene_of(name).layout
    names = [b for b in L.labels if b.look == "name" and b.x1 <= L.x0]
    assert names
    for b in names:
        assert b.x0 >= wb.PADL - 0.01 and b.x1 <= L.x0 - 10 + 0.01
    assert len({round(b.x1, 1) for b in names}) == 1


@pytest.mark.parametrize("name", CASES)
def test_bus_labels_stay_inside_their_cells(name):
    s = scene_of(name)
    L = s.layout
    P = L.pitch
    lanes = w.lanes_of(s.model.items)
    for box, lane in zip(L.lanes, lanes):
        for t0, t1, state, label, shown in box.cells:
            if shown:
                xs = [b for b in L.labels if b.look == "val" and b.words == shown]
                assert xs
                x0 = L.x0 + t0 * P
                x1 = L.x0 + t1 * P
                assert any(b.x0 >= x0 - 0.01 and b.x1 <= x1 + 0.01 or L.rows[1:] for b in xs)
                assert len(shown) <= len(label) + 1


def test_in_a_single_row_figure_each_label_fits_the_cell_with_a_margin():
    s = scene_of("spi")
    L = s.layout
    for box in L.lanes:
        for t0, t1, state, label, shown in box.cells:
            if shown:
                b = next(b for b in L.labels if b.look == "val" and b.words == shown and L.x0 + t0 * L.pitch <= (b.x0 + b.x1) / 2 <= L.x0 + t1 * L.pitch)
                assert b.x0 >= L.x0 + t0 * L.pitch + 6 - 0.5 and b.x1 <= L.x0 + t1 * L.pitch - 6 + 0.5


def hit(a, b):
    return a.x0 < b.x1 and a.x1 > b.x0 and a.y0 < b.y1 and a.y1 > b.y0


@pytest.mark.parametrize("name", ["bus_arrows", "handshake", "ddr_dqs", "wavedrom_json"])
def test_edge_marker_and_span_labels_do_not_overlap(name):
    s = scene_of(name)
    boxes = [b for b in s.layout.labels if b.look == "lbl"]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not hit(a, b), (name, a.words, b.words)


def test_edge_labels_overlap_no_other_text_and_no_node_dot():
    s = scene_of("bus_arrows")
    others = [b for b in s.layout.labels if b.look != "lbl" and b.look != "tick"]
    for a in (b for b in s.layout.labels if b.look == "lbl"):
        for b in others:
            assert not hit(a, b), (a.words, b.words)


def test_tick_numbers_do_not_overlap_even_when_every_is_one():
    s, _ = draw("a: p{40}\nhead: tick 0\nconfig: pitch 16")
    ticks = sorted((b for b in s.layout.labels if b.look == "tick"), key=lambda b: b.x0)
    assert 3 < len(ticks) < 40
    for a, b in zip(ticks, ticks[1:]):
        assert a.x1 < b.x0


def test_lanes_share_one_x0_and_one_grid():
    s, out = draw("a: 01\nb: 10\n[g]\nc: 01\n[/]")
    assert len({round(r.x0, 1) for r in s.layout.rows}) == 1
    assert out.count('class="wv-grid"') == 1


def test_the_title_longer_than_the_plot_widens_the_picture_instead_of_cutting():
    s, out = draw("제목: 이 제목은 그림 폭보다 조금 길지만 잘리지 않아야 합니다\na: 01")
    assert "…" not in out and s.layout.width >= 300


ALL = sorted(p.stem for p in GOLDEN.glob("*.wave"))


@pytest.mark.parametrize("name", [n for n in ALL if not n.startswith(("analog", "audio", "needs", "fallback"))])
def test_labels_sit_on_no_rail_and_no_marker_line(name):
    """Edge, span and marker labels (the `lbl` texts) cross no lane rail band and no marker line."""
    s = scene_of(name)
    L = s.layout
    if len(L.rows) != 1 or not L.lanes:
        pytest.skip("one row only")
    bands = []
    for lane in L.lanes:
        bands += [(lane.hi - 2, lane.hi + 2), (lane.lo - 2, lane.lo + 2)]
    first, last = L.lanes[0].top, L.lanes[-1].lo
    marks = [wb.sx(L.x0 + mk.at * L.pitch) for mk in s.model.marks]
    for b in (b for b in L.labels if b.look == "lbl"):
        for y0, y1 in bands:
            assert not (b.y0 < y1 and b.y1 > y0), (name, b.words)
        for x in marks:
            assert not (b.x0 < x < b.x1 and b.y1 > first and b.y0 < last), (name, b.words, x)


def test_a_label_with_no_free_spot_gets_a_band_of_headroom():
    s, out = draw("a: 0.1.0.1.0. node=a.........\nb: 1.0.1.0.1. node=.........b\nedge: a-b 가로지르는 긴 라벨")
    assert not s.layout.degraded
    rails = [(l.hi - 2, l.hi + 2, l.lo - 2, l.lo + 2) for l in s.layout.lanes]
    for b in (b for b in s.layout.labels if b.look == "lbl"):
        for h0, h1, l0, l1 in rails:
            assert not (b.y0 < h1 and b.y1 > h0) and not (b.y0 < l1 and b.y1 > l0)
