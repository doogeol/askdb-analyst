"""Reading ```wave fences: every line form of the DSL, relaxed JSON, repeat sugar, quoted names, errors."""
from __future__ import annotations

import pytest

from askdb import wave_svg as w
from askdb.diagram import DiagramError


def lanes(source):
    return w.lanes_of(w.parse(source).items)


def test_every_line_form_of_the_dsl():
    m = w.parse("""# a comment
%% another
제목: 전체 예
title: ignored later? no, the last one wins
tick: 10ns
config: hscale 2, pitch 40, wrap 24, grid off, lane 36, names 160, skin x
note: 첫 메모
clk: p{4}
"D[7:0]": x.=.x | A, B C
[묶음]
a: 0.1. period=2 phase=0.5 node=.a
---
b: 01
[/]
c: 10
edge: a-b
marker: 2 표시
span: 1-3 셋업
head: tick 1 every 2 | 머리글
foot: tock 0
""")
    assert m.title == "ignored later? no, the last one wins"
    assert m.tick_time == pytest.approx(1e-8)
    assert dict(m.config) == {"hscale": 2, "pitch": 40, "wrap": 24, "grid": 0, "lane": 36, "names": 160}
    assert m.user_notes == ("첫 메모",)
    items = m.items
    assert items[0].name == "clk" and items[0].wave == "p..."
    assert items[1].name == "D[7:0]" and items[1].data == ("A", "B C")
    group = items[2]
    assert isinstance(group, w.Group) and group.name == "묶음" and group.items[1] is None
    assert group.items[0].period == 2.0 and group.items[0].phase == 0.5 and group.items[0].node == ".a"
    assert items[3].name == "c"
    assert m.head == w.Rail("머리글", 1, None, 2) and m.foot == w.Rail("", None, 0, 1)
    assert m.marks == (w.Mark(2.0, "표시"),) and m.spans[0] == w.Span(1.0, 3.0, None, "셋업")
    assert m.edges == () and any("지점이 없어" in n for n in m.notes)


def test_korean_and_english_keys_are_equal():
    a = w.parse("제목: x\n틱: 5ns\n마커: 1 가\nclk: p..")
    b = w.parse("title: x\ntick: 5ns\nmarker: 1 가\nclk: p..")
    assert a == b


def test_repeat_sugar():
    assert w.expand_repeats("p{8}") == "p......."
    assert w.expand_repeats("(abc){2}x{3}") == "abcabcx.."
    assert lanes("a: 0{3}1{2}")[0].wave == "0..1."
    assert lanes("a: (01){3}")[0].wave == "010101"
    assert w.expand_repeats("p{3000}").count(".") == 1999   # clipped to 2000


def test_label_splitting():
    assert lanes("a: ====  | A B C D")[0].data == ("A", "B", "C", "D")
    assert lanes("a: == | 헤더, 주소 0x10")[0].data == ("헤더", "주소 0x10")
    assert lanes('a: =. | "x"')[0].data == ('"x"',)


def test_quoted_names_may_hold_colons_and_keys():
    ls = lanes('"a:b": 01\n"title": 10\n"x": 01')
    assert [l.name for l in ls] == ["a:b", "title", "x"]


def test_json5_leniency():
    m = w.parse("""// leading comment
    { signal: [ { name: 'clk', wave: "p..", }, /* block */ { name: "d", wave: 'x=x', data: ['a'], }, ], head: { text: 'h', tick: 0, }, };""")
    assert [l.name for l in w.lanes_of(m.items)] == ["clk", "d"]
    assert m.head.text == "h" and m.head.tick == 0
    assert w.lanes_of(m.items)[1].data == ("a",)


def test_json_groups_spacers_edges_and_config():
    m = w.parse('{"signal":[["g",{"name":"a","wave":"01","node":"a."},{},["in",{"name":"b","wave":"10","node":".b"}]]],'
                '"edge":["a~>b 라벨"],"config":{"hscale":3}}')
    g = m.items[0]
    assert isinstance(g, w.Group) and g.items[1] is None and isinstance(g.items[2], w.Group)
    assert m.edges == (w.Edge("a", "b", "~>", "라벨"),) and m.setting("hscale") == 3


def test_json_data_as_a_string_and_jsonml_head():
    m = w.parse("{signal:[{name:'d',wave:'=.=',data:'a b'}],head:{text:['tspan',{class:'x'},'제목',['tspan','!']]}}")
    assert w.lanes_of(m.items)[0].data == ("a", "b") and m.head.text == "제목!"


def test_a_top_level_array_of_lanes_is_the_signal():
    assert [l.name for l in lanes("[{name:'a',wave:'01'}]")] == ["a"]


def test_partial_json_draws_what_was_read():
    m = w.parse("{signal:[{name:'a',wave:'01'},{name:'b',wave:'1@0'}")
    assert [l.name for l in w.lanes_of(m.items)][0] == "a"
    assert any("줄을 읽지 못해" in n for n in m.notes)


@pytest.mark.parametrize("source, line", [("{signal: [ {name: 'a', wave: 'x' }", None), ("{ oops }", 1)])
def test_json_that_cannot_be_read(source, line):
    try:
        m = w.parse(source)
    except DiagramError as exc:
        assert exc.line >= 1
    else:
        assert lanes(source) or m.notes


def test_assign_and_reg_are_unsupported():
    for body in ('{assign:[["out","a"]]}', '{reg:[{name:"a",bits:8}]}'):
        with pytest.raises(DiagramError) as e:
            w.parse(body)
        assert e.value.code == "unsupported"


def test_empty_and_too_big():
    for text in ("", "# only a comment", "제목: 제목만"):
        with pytest.raises(DiagramError) as e:
            w.parse(text)
        assert e.value.code == "empty"
    with pytest.raises(DiagramError) as e:
        w.parse("a: 0\n" * 20000)
    assert e.value.code == "too_big"
    with pytest.raises(DiagramError) as e:
        w.parse("\n".join(f"s{i}: 01" for i in range(257)))
    assert e.value.code == "too_big" and "256" in e.value.message
    with pytest.raises(DiagramError) as e:
        w.parse("a: " + "0" * 2001)
    assert e.value.code == "too_big"
    with pytest.raises(DiagramError) as e:
        w.parse("\n".join(f"s{i}: 0{{1000}}" for i in range(41)))
    assert e.value.code == "too_big"


def test_unreadable_lines_are_skipped_with_their_line_number():
    m = w.parse("clk: p..\n이상한 줄\nb: 01.")
    assert any("2번째 줄" in n for n in m.notes) and len(w.lanes_of(m.items)) == 2


def test_quantities():
    assert w.quantity("10ns") == pytest.approx(1e-8)
    assert w.quantity("1k") == 1000 and w.quantity("5m") == pytest.approx(5e-3) and w.quantity("2M") == 2e6
    assert w.quantity("3.5") == 3.5 and w.quantity("abc") is None and w.quantity("5µs") == pytest.approx(5e-6)


def test_markers_and_spans_in_time_units():
    m = w.parse("tick: 10ns\nclk: p....\nmarker: 20ns 두 칸\nspan: 10ns-30ns 폭")
    assert m.marks[0].at == pytest.approx(2.0) and m.spans[0].a == pytest.approx(1.0) and m.spans[0].b == pytest.approx(3.0)


def test_analog_lines_are_collected_even_without_digital_lanes():
    m = w.parse("trace v: sin freq=1k\nx: 시간 s")
    assert m.analog and not w.lanes_of(m.items)
