"""Mermaid sequence diagrams drawn whole by askdb's own renderer: autonumber, activation bars (activate/deactivate and
the +/- shorthand), async arrows, actors, critical/break/rect frames; Korean words wrap, hostile words stay words,
a long diagram stays quick, the same source gives the same bytes."""
from __future__ import annotations

import html
import re
import time

import pytest

from askdb import diagram, diagram_svg as dsvg, look, svg
from askdb.diagram import DiagramError

ZW = "​"


def items_of(source: str):
    return diagram.read_sequence(diagram.lines_of(source)[1:])


def drawn(source: str, theme: str = "light", **kw) -> str:
    return dsvg.render("mermaid", source, theme, **kw).svg


def texts(out: str, cls: str) -> list[str]:
    return [html.unescape(w).replace(ZW, "") for w in re.findall(rf'<text class="dg-{cls}"[^>]*>([^<]*)</text>', out)]


# --- reading -------------------------------------------------------------------------------------------------

def test_each_new_construct_is_read_into_its_item():
    who, items = items_of("sequenceDiagram\nautonumber\nactor U as 사용자\nparticipant S\nU->>+S: 요청\n"
                          "activate U\nS--)U: 알림\nS-)U: 알림2\nS-->>-U: 응답\ndeactivate U\nautonumber off\n"
                          "critical 결제\nS->>S: 기록\noption 실패\nS-xU: 오류\nend\nbreak 중단\nU->S: x\nend\n"
                          "rect rgb(0, 255, 0)\nU-->S: y\nend\nbox 묶음\nparticipant Z\nend\nZ<<->>S: 양쪽")
    assert who == {"U": "사용자", "S": "S", "Z": "Z"}
    kinds = [item[0] for item in items]
    assert kinds == ["autonumber", "actor", "message", "activate", "message", "message", "message", "deactivate",
                     "autonumber", "open", "message", "else", "message", "end", "open", "message", "end",
                     "open", "message", "end", "message"]
    assert items[0] == ("autonumber", 1, 1) and items[1] == ("actor", "U")
    assert items[2] == ("message", "U", "S", "->>", "요청", "+")
    assert items[4][3] == "--)" and items[5][3] == "-)" and items[6][3:] == ("-->>", "응답", "-")
    assert items[8] == ("autonumber", None, 1)
    assert items[9] == ("open", "필수", "결제") and items[14] == ("open", "중단", "중단") and items[17] == ("open", "", "")
    assert items[-1][3] == "<<->>"
    assert diagram.message_of("A-)B: hi") == ("A", "-)", "B", "hi")   # the old four, signs read apart
    assert items_of("sequenceDiagram\nautonumber 10 5\nA->>B: x")[1][0] == ("autonumber", 10, 5)


def test_the_arrow_reader_stays_quick_on_hostile_lines():
    for line in [" " * 15000, "-" * 15000, "A" + "-)" * 7000, "A" + " -" * 7000 + ":", "A->>" + "+" * 15000 + ":x"]:
        began = time.perf_counter()
        diagram.shorthand_of(line)
        assert time.perf_counter() - began < 1.0, line[:10]  # linear: a quadratic read takes far longer; CI runners are slow


@pytest.mark.parametrize("source, line, said", [
    ("sequenceDiagram\nA->>B: x\nloop 매일\nA->>B: y", 4, "end"),
    ("sequenceDiagram\nA->>B: x\nelse 거절\nA->>B: y", 3, "alt"),
    ("sequenceDiagram\nA->>B: x\noption 거절", 3, "alt"),
    ("sequenceDiagram\nA->>B: x\nend", 3, "짝이 없는"),
    ("sequenceDiagram\nA->>B: x\ncritical\nA->>B: y\nend\nend", 6, "짝이 없는"),
    ("sequenceDiagram\nA->>B: x\nbox 묶음\nelse", 4, "alt"),
    ("sequenceDiagram\nA->>B: x\n아무 말", 3, "지원하지"),
    ("sequenceDiagram\nactivate", 2, "참여자"),
])
def test_mistakes_give_a_korean_error_with_the_line(source, line, said):
    with pytest.raises(DiagramError) as caught:
        dsvg.scene_of("mermaid", source)
    assert caught.value.line == line and said in caught.value.message


# --- drawing -------------------------------------------------------------------------------------------------

def badges(out: str) -> list[str]:
    return re.findall(r'<circle class="dg-ring"[^>]*/><text class="dg-lbl"[^>]*>([^<]*)</text>', out)


def test_autonumber_numbers_the_messages_in_rings_from_where_it_is_written():
    out = drawn("sequenceDiagram\nA->>B: 처음\nautonumber\nA->>B: 하나\nB-->>A: 둘\nA->>A: 셋\nautonumber off\nA->>B: 끝")
    assert badges(out) == ["1", "2", "3"]
    assert out.count('class="dg-ring"') == 3
    desc = html.unescape(re.search(r"<desc>([^<]*)</desc>", out)[1]).replace(ZW, "")
    assert "번호 매김" in desc and "1. A → B: 하나" in desc and "; A → B: 끝" in desc
    out = drawn("sequenceDiagram\nautonumber 10 10\nA->>B: a\nA->>B: b")
    assert badges(out) == ["10", "20"]
    assert 'class="dg-ring"' not in drawn("sequenceDiagram\nA->>B: x")


def bars(out: str) -> list[tuple[float, float, float, float]]:
    return [tuple(map(float, found)) for found in re.findall(
        r'<rect class="dg-box" x="([-\d.]+)" y="([-\d.]+)" width="(10)" height="([\d.]+)" rx="1"/>', out)]


def test_activation_bars_sit_on_the_lifelines_nest_and_run_to_the_bottom_when_left_open():
    out = drawn("sequenceDiagram\nA->>+B: 요청\nB->>+B: 안쪽\nB-->>-B: 안쪽 끝\nB-->>-A: 응답\nactivate A\nA->>B: 열린 채")
    found = bars(out)
    assert len(found) == 3
    life = {float(x) for x in re.findall(r'<line class="dg-life" x1="([-\d.]+)"', out)}
    bottom = max(float(y) for y in re.findall(r'<line class="dg-life" [^>]*y2="([-\d.]+)"', out))
    xs = sorted({x + 5 for x, _, _, _ in found})
    assert xs[0] in life and xs[1] - xs[0] > 0   # A's and B's bar on their lines
    b_bars = sorted((b for b in found if b[0] + 5 != min(life)), key=lambda b: b[0])
    outer, inner = b_bars[0], b_bars[-1]
    assert inner[0] - outer[0] == dsvg.NEST   # the nested one steps right
    assert outer[1] < inner[1] and inner[1] + inner[3] <= outer[1] + outer[3]
    a_bar = [b for b in found if b[0] + 5 == min(life)][0]
    assert abs(a_bar[1] + a_bar[3] - bottom) < .01   # never deactivated: down to the end
    desc = html.unescape(re.search(r"<desc>([^<]*)</desc>", out)[1]).replace(ZW, "")
    assert "활성 구간 3개" in desc
    # a message to an active participant meets the side of its bar, not the lifeline
    arrow = re.search(r'<path class="dg-ln" d="M([-\d.]+) [-\d.]+L([-\d.]+)', out)
    assert float(arrow[2]) < xs[1]


def test_deactivating_what_is_not_active_and_deep_nesting_are_harmless():
    out = drawn("sequenceDiagram\ndeactivate A\nA->>B: x\n" + "activate B\n" * 20 + "B->>A: y")
    assert 1 <= len(bars(out)) <= 8


def test_an_async_arrow_has_an_open_head_and_the_others_keep_theirs():
    out = drawn("sequenceDiagram\nA-)B: 비동기")
    edge = re.search(r'<g class="dg-e">(.*?)</g>', out)[1]
    assert edge.count('<line class="dg-x"') == 2 and "dg-hd" not in edge
    dashed = re.search(r'<g class="dg-e">(.*?)</g>', drawn("sequenceDiagram\nA--)B: 비동기"))[1]
    assert 'class="dg-ln-dash"' in dashed and dashed.count('<line class="dg-x"') == 2
    sync = re.search(r'<g class="dg-e">(.*?)</g>', drawn("sequenceDiagram\nA->>B: 동기"))[1]
    assert '<polygon class="dg-hd"' in sync and "dg-x" not in sync
    both = re.search(r'<g class="dg-e">(.*?)</g>', drawn("sequenceDiagram\nA<<->>B: 양쪽"))[1]
    assert both.count('<polygon class="dg-hd"') == 2


def test_an_actor_is_a_pill_and_a_participant_a_box():
    out = drawn("sequenceDiagram\nactor 고객\nparticipant 서버\n고객->>서버: 주문")
    heads = re.findall(r'<g class="dg-n">(?:<title>[^<]*</title>)?<rect class="dg-box" x="[-\d.]+" y="0" '
                       r'width="([\d.]+)" height="([\d.]+)" rx="([\d.]+)"/>', out)
    assert len(heads) == 2
    (_, tall, rx_actor), (_, _, rx_box) = heads
    assert float(rx_actor) == float(tall) / 2 and float(rx_box) == look.get("radius", "node")


def test_critical_break_and_rect_draw_zones_with_their_names():
    out = drawn("sequenceDiagram\ncritical 결제 확정\nA->>B: x\noption 실패\nA->>B: y\nend\n"
                "break 재고 없음\nB-->>A: z\nend\nrect rgb(200, 0, 0)\nA->>B: w\nend")
    assert out.count('class="dg-frame"') == 3 and out.count('class="dg-tab"') == 2
    assert texts(out, "eye") == ["CRITICAL", "BREAK"]
    assert "필수 [결제 확정]" in texts(out, "lbl-k") and "중단 [재고 없음]" in texts(out, "lbl-k")
    assert "[실패]" in texts(out, "lbl-k") and 'class="dg-div"' in out
    assert "rgb" not in out


def test_long_korean_messages_and_notes_wrap_within_their_columns():
    long = "오늘 오전에 접수된 고객 문의 가운데 아직 답변하지 않은 건만 골라서 담당 부서별로 나누어 보여 주세요"
    note = "화면을 끄지 않고 기다리면 결과가 자동으로 새로 고쳐집니다. 한참 걸릴 수도 있습니다"
    out = drawn(f"sequenceDiagram\nA->>B: {long}\nNote right of B: {note}\nB->>A: {long}")
    rows = texts(out, "lbl-k")
    assert len(rows) >= 4 and "".join(rows).replace(" ", "") == (long * 2).replace(" ", "")
    assert all(look.style_width(row, "label") <= 220 for row in rows)
    width = float(re.search(r'<rect class="dg-note" x="[-\d.]+" y="[-\d.]+" width="([\d.]+)"', out)[1])
    subs = texts(out, "sub")
    assert len(subs) >= 2 and "".join(subs).replace(" ", "") == note.replace(" ", "")
    assert all(look.style_width(row, "sub") <= width - 16 for row in subs)


# --- safety, speed, sameness -----------------------------------------------------------------------------------

HOSTILE = ["<script>alert(1)</script>", '" onload="x()', "</svg><script>x</script>", "url(http://evil/x.png)",
           "}</style><style>*{fill:url(http://x)}", "javascript:alert(1)", "<![CDATA[x]]>", "&#x3c;svg&#x3e;",
           "<img src=x onerror=alert(1)>"]


@pytest.mark.parametrize("word", HOSTILE)
def test_hostile_words_stay_words_in_every_new_construct(word):
    bare = re.sub(r"[;:,]", " ", word)   # a line with no colon is split at `;`, so keyword lines take it plain
    sources = [f"sequenceDiagram\nautonumber\nactor U as {bare}\nU->>+B: {word}\nB--)-U: {word}\n"
               f"critical {bare}\nB->>B: {word}\noption {bare}\nNote over U,B: {word}\nend\nbreak {bare}\n"
               f"U-xB: {word}\nend\nrect {bare}\nactivate B\nU-)B: {word}\nend"]
    for source in sources:
        for out in (drawn(source), drawn(source, "dark"), drawn(source, page=True)):
            assert svg.safe(out)
            low = out.lower()
            assert "<script" not in low and "onload=" not in low and "onerror=" not in low
            assert low.count("<svg") == 1 and low.count("</svg>") == 1 and low.count("<style") <= 1
            assert "url(http" not in low.split("</style>")[-1].split(">", 1)[0]   # never in an attribute
            assert "<img" not in low and "<![cdata" not in low
            for tag, attrs in re.findall(r"<([a-z]+)((?:\s+[a-z-]+=\"[^\"]*\")*)\s*/?>", out):
                for name, value in re.findall(r'([a-z-]+)="([^"]*)"', attrs):
                    if tag in dsvg.SVG_TAGS:
                        assert dsvg.attribute_ok(tag, name.lower(), html.unescape(value)), (tag, name, value)


def test_three_hundred_messages_draw_in_under_a_second_and_scale():
    source = "sequenceDiagram\nautonumber\n" + "\n".join(
        f"P{i % 6}->>{'+' if i % 10 == 0 else ''}P{(i + 1) % 6}: 메시지 {i}" for i in range(300))
    began = time.perf_counter()
    out = drawn(source)
    assert time.perf_counter() - began < 1.0
    head = re.match(r'<svg [^>]*>', out)[0]
    assert re.search(r'width="\d+"', head) and re.search(r'height="\d+"', head) and 'viewBox="' in head
    assert "<title>" in out and "<desc>" in out and svg.safe(out)
    assert len(badges(out)) == 300 and badges(out)[-1] == "300"
    with pytest.raises(DiagramError) as caught:
        drawn(source + "\nP0->>P1: 하나 더")
    assert caught.value.code == "too_big"


def test_the_same_source_gives_the_same_bytes():
    source = ("sequenceDiagram\nautonumber\nactor A\nA->>+B: x\nB-)A: y\ncritical z\nB-->>-A: w\nend\n"
              "Note over A,B: 끝")
    assert drawn(source) == drawn(source) and drawn(source, "dark") == drawn(source, "dark")
    assert drawn(source) != drawn(source, "dark")


def test_every_class_the_new_constructs_use_has_a_rule():
    out = drawn("sequenceDiagram\nautonumber\nactor A\nA->>+B: x\nB--)A: y\ncritical z\nB-->>-A: w\nend\n"
                "break q\nA-xB: v\nend\nrect rgb(1,2,3)\nA->>A: s\nend")
    used = set(re.findall(r'class="([^"]+)"', out))
    assert used <= dsvg.CLASSES
    rules = dsvg.css("auto")
    for name in used - {"dg-svg", "dg-n", "dg-e", "dg-key"}:
        assert f".dg-svg .{name}{{" in rules
