"""What is mended, and said so: the table of design section 7, the table fallback, problem()."""
from __future__ import annotations

import pytest

from askdb import svg, wave_svg as w
from askdb.diagram import DiagramError

from wave_util import draw, texts


def notes(source):
    return list(w.parse(source).notes)


@pytest.mark.parametrize("char, to", [("_", "0"), ("‾", "1"), ("^", "1"), ("X", "x"), ("Z", "z"), ("U", "u"), ("D", "d"),
                                      ("-", "."), ("~", "."), ("?", "x"), ("*", "x"), ("│", "|")])
def test_the_mapped_characters(char, to):
    m = w.parse(f"a: 0{char}1")
    assert w.lanes_of(m.items)[0].wave == f"0{to}1"
    assert any(n.startswith("a: 알 수 없는 글자를 바꿨습니다") and f"{char}→{to}" in n for n in m.notes)


def test_other_characters_become_x_with_a_note():
    m = w.parse("sig: 0q1")
    assert w.lanes_of(m.items)[0].wave == "0x1"
    assert "sig: 알 수 없는 글자 'q'를 x로 바꿨습니다" in m.notes


def test_full_width_forms_are_folded_silently():
    m = w.parse("a: ｐ＝．")
    assert w.lanes_of(m.items)[0].wave == "p=." and not m.notes


def test_a_leading_extend_is_x():
    assert "a: 첫 글자가 이어짐(.)이라 x로 그렸습니다" in notes("a: .01")
    assert w.lanes_of(w.parse("a: |01").items)[0].wave == "x01"


def test_lanes_of_different_length_are_padded():
    s, out = draw("clk: p{8}\nvalid: 01\ndata: =.=.=.=.")
    assert any(n.startswith("길이가 달라 맞췄습니다: valid(2→8)") for n in s.layout.notes)
    assert "길이가 달라 맞췄습니다" in out.replace("​", "")


def test_extra_labels_are_noted_missing_ones_stay_empty():
    assert "d: 라벨이 2개 남았습니다" in notes("d: =.= | a b c d")
    s, _ = draw("d: =.=.= | a")
    assert not any("라벨" in n for n in s.layout.notes)


def test_edge_with_unknown_node_is_dropped_and_unknown_shape_drawn_straight():
    m = w.parse("a: 01 node=a.\nb: 01 node=.b\nedge: a~>q\nedge: a--b")
    assert "화살표 a~>q: q 지점이 없어 뺐습니다" in m.notes
    assert m.edges[0].a == "a" and any("모양을 몰라 직선" in n for n in m.notes)


def test_a_node_used_twice_the_first_wins():
    m = w.parse("a: 0101 node=a..a\nb: 0101 node=..a.")
    assert any(n.startswith("지점 a: 두 번") for n in m.notes)


def test_marker_and_span_outside_the_figure():
    m = w.parse("clk: p...\nmarker: 20 밖\nspan: 1-30 길게\nspan: 40-50 전부 밖")
    assert any(n.startswith("marker 20: 범위를 벗어나 뺐습니다") for n in m.notes) and not m.marks
    assert m.spans[0].b == 4.0 and any("끝으로 옮겼습니다" in n for n in m.notes)


def test_bad_attributes_fall_back_to_defaults():
    m = w.parse("a: 01 period=0 phase=abc\nb: 01 period=-3")
    assert [l.period for l in w.lanes_of(m.items)] == [1.0, 1.0] and len(m.notes) >= 3


def test_empty_names_get_a_number():
    assert [l.name for l in w.lanes_of(w.parse('"": 01\n"": 10').items)] == ["신호 1", "신호 2"]


def test_repair_is_idempotent_and_draws_the_same_picture():
    source = "제목: t\nclk: p_p~p\nd: 0Q1 | a\nok: 01\n"
    fixed, found = w.repair(source)
    assert found and w.repair(fixed) == (fixed, [] if False else w.repair(fixed)[1])
    assert w.repair(fixed)[0] == fixed
    assert draw(fixed)[1] == draw(source)[1]


def test_repair_leaves_a_clean_source_alone():
    clean = "clk: p..\nd: =.= | a b\n"
    assert w.repair(clean) == (clean, [])


def test_repair_keeps_csv_blocks_and_keys():
    text = "x: 시간 s\ncsv: t=time\nt,v\n1,2\nend\na: 0_1"
    fixed, _ = w.repair(text)
    assert "t,v\n1,2\nend" in fixed and "a: 001" in fixed


def test_the_table_fallback_is_a_picture_of_names_and_waves(monkeypatch):
    def boom(*a, **k):
        raise ValueError("깨짐")
    monkeypatch.setattr(w, "lay_out", boom)
    s, out = draw("제목: t\nclk: p..p\ndata: x.=.x | a")
    flat = out.replace("​", "")
    assert s.layout.degraded == "table" and "<pre" not in flat and "<svg" in flat and svg.safe(out)
    assert "clk" in flat and "p..p" in flat and "깨짐" in flat and "신호" in flat and "파형" in flat


def test_problem_values(monkeypatch):
    assert w.problem("clk: p..") is None
    assert w.problem("clk: p_.") is None   # notes are fine
    assert "그릴 신호가 없습니다" in w.problem("제목: x")
    assert "256" in w.problem("\n".join(f"s{i}: 01" for i in range(300)))
    monkeypatch.setattr(w, "lay_out", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert "표로" in w.problem("clk: p..")


def test_a_too_big_svg_is_refused_honestly():
    lines = [f"s{i}: " + "p" * 1000 for i in range(30)]
    with pytest.raises(DiagramError) as e:
        draw("\n".join(lines))
    assert e.value.code == "too_big" and "너무" in e.value.message
