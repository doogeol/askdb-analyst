"""Diagrams drawn as SVG for everything that leaves the app (askdb/diagram_svg.py): every box, arrow and word
is in the picture, hostile words stay words, sizes are bounded, the same source gives the same bytes, and the
share files, the report and the slides carry the picture (with the source under it), never only the text."""
from __future__ import annotations

import base64
import io
import json
import re
import os
import time
from html.parser import HTMLParser

import pytest

from askdb import chart, diagram, diagram_svg as dsvg, md, slides, svg, wiki_share
from askdb.diagram import DiagramError

from test_chat_diagram import STATIC, needs_js

ZW = "​"
FLOW = """flowchart TD
  A[주문 접수] --> B{재고 있음?}
  B -- 예 --> C(출고)
  B -->|아니오| D[[발주]]
  C -.-> E((끝))
  D ==> E
  E --> A
  A --> A
  X[따로 있는 상자] --> Y[또 하나]
  subgraph 창고
    C
    D
  end
  class B 강조
"""
SEQUENCE = """sequenceDiagram
  participant 고객
  participant S as 서버
  고객->>S: 주문
  S-->>고객: 확인
  Note over S: 재고 확인
  loop 매일
    S->>S: 정산
  end
  S-x고객: 취소
"""
STATE = """stateDiagram-v2
  [*] --> 대기
  대기 --> 실행 : start
  실행 --> 대기 : stop
  실행 --> 실패 : error
  실패 --> [*]
  state "아주 긴 이름의 상태" as 긴것
  실행 --> 긴것
"""
ER = """erDiagram
  CUSTOMER ||--o{ ORDER : places
  ORDER ||--|{ LINE_ITEM : contains
  CUSTOMER {
    string id PK
    string name
  }
"""
TIMELINE = """timeline
  title 출시 계획
  section 2025
    Q1 : 기획 : 설계
    Q2 : 개발
  section 2026
    Q1 : 출시
"""
BOX = diagram.EXAMPLE_STRUCTURE.split("```diagram\n")[1].split("```")[0]
BOX_FLOW = diagram.EXAMPLE_FLOW.split("```diagram\n")[1].split("```")[0]


def words(out: str) -> str:
    """The words of the picture, without the zero-width spaces `diagram.esc` puts in."""
    return out.replace(ZW, "")


def texts(out: str) -> list[str]:
    return [t.replace(ZW, "") for t in re.findall(r"<text[^>]*>([^<]*)</text>", out)]


def drawn(lang, source, **kw):
    return dsvg.render(lang, source, **kw)


# --- every box, arrow and word ----------------------------------------------------------------------------

@pytest.mark.parametrize("lang, source, boxes, arrows, said", [
    ("mermaid", FLOW, 7, 8, ["주문 접수", "재고 있음?", "출고", "발주", "끝", "예", "아니오", "창고", "따로 있는 상자"]),
    ("mermaid", SEQUENCE, 2, 4, ["고객", "서버", "주문", "확인", "재고 확인", "정산", "취소", "LOOP", "반복 [매일]"]),
    ("mermaid", STATE, 6, 6, ["대기", "실행", "실패", "start", "stop", "error", "아주 긴 이름의 상태"]),
    ("mermaid", ER, 3, 2, ["CUSTOMER", "ORDER", "LINE_ITEM", "places", "contains", "1", "0..*", "1..*", "# id  string"]),
    ("mermaid", TIMELINE, 3, 0, ["출시 계획", "2025", "2026", "Q1", "Q2", "기획", "설계", "개발", "출시"]),
    ("diagram", BOX, 5, 4, ["주문 시스템 구조", "웹 화면", "고객 주문", "관리자 화면", "주문 API", "결제 모듈", "주문 DB",
                            "화면", "서버", "저장소", "주문 요청", "저장"]),
    ("diagram", BOX_FLOW, 4, 3, ["환불 처리 흐름", "환불 요청", "7일 이내인가?", "바로 환불", "담당자 검토", "예", "아니오"]),
])
def test_every_box_arrow_and_word_is_drawn(lang, source, boxes, arrows, said):
    picture = drawn(lang, source)
    out = picture.svg
    assert svg.safe(out) and out.startswith("<svg") and out.count("<svg") == 1
    assert out.count('<g class="dg-n">') == boxes == picture.scene.nodes
    assert out.count('<g class="dg-e">') == arrows == picture.scene.edges
    found = " | ".join(texts(out))
    for word in said:
        assert word in found, word
    assert 'role="img"' in out and "<title>" in out and "<desc>" in out
    assert out.index("<title>") < out.index("<style>")   # the name comes first
    assert "style=" not in out and "<script" not in out and "href" not in out


def test_one_or_two_focal_boxes_take_the_accent_and_nothing_else_is_coloured():
    out = drawn("mermaid", FLOW).svg
    assert out.count('class="dg-box-acc"') == 1   # `class B 강조`
    out = drawn("diagram", BOX).svg
    assert out.count('class="dg-box-acc"') == 1 and 'class="dg-box-blue"' not in out
    out = drawn("diagram", "a: 하나 #파랑\nb: 둘 #강조\na -> b").svg
    assert 'class="dg-box-blue"' in out and 'class="dg-box-acc"' in out


def test_connectors_are_right_angled_with_rounded_bends_and_heads():
    out = drawn("mermaid", "flowchart TD\nA --> B\nA --> C\nA --> D\nB --> E\nC --> E\nD --> E").svg
    for d in re.findall(r'<path class="dg-ln" d="([^"]+)"', out):
        points = [tuple(map(float, p.split())) for p in re.findall(r"[ML]([-\d.]+ [-\d.]+)", d)]
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            assert abs(ax - bx) < .6 or abs(ay - by) < .6 or "Q" in d   # straight runs, bends rounded by Q
    assert out.count('<polygon class="dg-hd"') == 6
    starts = re.findall(r'<path class="dg-ln" d="M([-\d.]+) ([-\d.]+)', out)
    assert len(set(starts)) == len(starts)   # each arrow has its own attach point


def test_the_css_has_a_rule_for_every_class_the_picture_uses():
    rules = dsvg.css("auto")
    for name in dsvg.LOOKS:
        assert f".dg-svg .dg-{name}{{" in rules
    assert "prefers-color-scheme:dark" in rules and "box-shadow" not in rules and "filter" not in rules
    used = set()
    for lang, source in (("mermaid", FLOW), ("mermaid", SEQUENCE), ("mermaid", STATE), ("mermaid", ER),
                         ("mermaid", TIMELINE), ("diagram", BOX)):
        used |= set(re.findall(r'class="([^"]+)"', drawn(lang, source).svg))
    assert used <= dsvg.CLASSES
    light, dark = dsvg.css("light"), dsvg.css("dark")
    assert "#2d3142" in light and "#eceef1" in dark and "prefers-color-scheme" not in light + dark


# --- hostile words ----------------------------------------------------------------------------------------

HOSTILE = ["<script>alert(1)</script>", '" onload="x()', "</svg><script>x</script>", "url(http://evil/x.png)",
           "}</style><style>*{fill:url(http://x)}", "a;fill:url(#x);background:url(//x)", "expression(alert(1))",
           "@import 'x.css'", "javascript:alert(1)", "data:text/html,x", "&#x3c;svg&#x3e;", "<![CDATA[x]]>",
           "\\u003cscript", "onmouseover=alert(1)", "<img src=x onerror=alert(1)>"]


@pytest.mark.parametrize("word", HOSTILE)
def test_hostile_words_stay_words_in_every_grammar(word):
    safe_word = word.replace("|", "/")
    sources = [
        ("diagram", f"제목: {safe_word}\n[{safe_word.replace(']', ')')}]\na: {safe_word} | {safe_word}\na -> b: {safe_word}"),
        ("mermaid", f'flowchart TD\nA["{safe_word.replace(chr(34), chr(39))}"] --> B'),
        ("mermaid", f"sequenceDiagram\nA->>B: {safe_word}\nNote over A: {safe_word}"),
        ("mermaid", f"stateDiagram-v2\n[*] --> A\nA --> B : {safe_word}"),
        ("mermaid", f"erDiagram\nA ||--o{{ B : {safe_word}"),
        ("mermaid", f"timeline\ntitle {safe_word}\n2025 : {safe_word.replace(':', ';')}"),
    ]
    for lang, source in sources:
        try:
            pictures = [drawn(lang, source).svg, drawn(lang, source, page=True).svg]
        except DiagramError:
            continue
        for out in pictures:
            assert svg.safe(out), (lang, word)
            low = out.lower()
            assert "<script" not in low and "onload=" not in low and "onerror=" not in low and "onmouseover=" not in low
            assert low.count("<svg") == 1 and low.count("</svg>") == 1 and low.count("<style") <= 1
            assert "url(" not in low and "@import" not in low and "javascript:" not in low and "expression(" not in low
            assert "<img" not in low and "cdata" not in low.replace("&lt;![cdata", "")


def test_a_figure_escapes_its_source_too():
    figure, ok = dsvg.figure_html("diagram", "a: x\n</code></pre><script>alert(1)</script>\na -> b")
    assert not ok and "<script" not in figure and "&lt;script&gt;" in figure
    figure, ok = dsvg.figure_html("mermaid", "flowchart TD\nA --> B\n%% </pre><script>x</script>")
    assert ok and "<script" not in figure and "&lt;/pre&gt;&lt;script&gt;" in figure


# --- bounds, determinism, measures --------------------------------------------------------------------------

def test_sizes_are_bounded():
    with pytest.raises(DiagramError) as caught:
        dsvg.scene_of("diagram", "\n".join(f"n{i}" for i in range(61)))
    assert caught.value.code == "too_big" and "60개" in caught.value.message
    with pytest.raises(DiagramError) as caught:
        dsvg.scene_of("diagram", "\n".join(f"a -> b{i % 50}" for i in range(121)))
    assert "120개" in caught.value.message
    with pytest.raises(DiagramError):
        dsvg.scene_of("diagram", "a: " + "가" * 20001)
    with pytest.raises(DiagramError):
        dsvg.scene_of("mermaid", "flowchart TD\n" + "\n".join(f"n{i}" for i in range(201)))
    with pytest.raises(DiagramError):
        dsvg.scene_of("mermaid", "stateDiagram-v2\n" + "\n".join(f"s{i} --> s{i + 1}" for i in range(70)))
    with pytest.raises(DiagramError):
        dsvg.scene_of("mermaid", "timeline\n" + "\n".join(f"{i} : x" for i in range(41)))
    with pytest.raises(DiagramError):
        dsvg.scene_of("mermaid", "erDiagram\n" + "\n".join(f"A{i} ||--o{{ B{i} : r" for i in range(31)))


BOUND = 3 if os.environ.get("CI") else 1


def test_sixty_boxes_and_120_arrows_are_drawn_in_under_a_second():
    lines = [f"n{i}: 상자 {i} | 메모 {i}" for i in range(60)]
    lines += [f"n{i} -> n{(i * 7 + 3) % 60}: 글{i}" for i in range(60)] + [f"n{i} -> n{(i + 1) % 60}" for i in range(60)]
    start = time.monotonic()
    picture = drawn("diagram", "\n".join(lines))
    assert time.monotonic() - start < BOUND  # 1 s here; a shared CI runner took 1.18 s once (0.8.10)
    assert picture.scene.nodes == 60 and picture.scene.edges == 120
    grouped = "\n".join(f"[g{g}]\n" + "\n".join(f"n{g}_{i}: 상자" for i in range(5)) for g in range(12))
    grouped += "\n" + "\n".join(f"n{g}_{i} -> n{(g + 3) % 12}_{(i + 2) % 5}" for g in range(12) for i in range(5))
    start = time.monotonic()
    picture = drawn("diagram", grouped)
    assert time.monotonic() - start < BOUND and picture.scene.nodes == 60 and picture.scene.edges == 60


def test_the_same_source_gives_the_same_bytes():
    for lang, source in (("mermaid", FLOW), ("mermaid", SEQUENCE), ("mermaid", STATE), ("mermaid", ER),
                         ("mermaid", TIMELINE), ("diagram", BOX)):
        assert drawn(lang, source).svg == drawn(lang, source).svg
        assert dsvg.figure_html(lang, source, 3) == dsvg.figure_html(lang, source, 3)


def test_hangul_is_measured_full_width_and_every_character_counts():
    assert dsvg.measure("가나다", 12) == 36
    assert dsvg.measure("abc", 10, mono=True) == pytest.approx(18.6)
    assert dsvg.measure("주문 v2.1", 12) == pytest.approx(2 * 12 + 5 * 12 * .6)   # 2.1 is not dropped
    assert dsvg.measure("é", 10) == pytest.approx(6)   # a combining mark costs nothing
    lines = dsvg.wrap("가" * 40, "name", 176)
    assert len(lines) == 4 and all(dsvg._look_width(line, "name") <= 176 for line in lines)
    node = drawn("diagram", "a: 아주아주아주아주아주아주아주아주 긴 한글 이름의 상자입니다").svg
    rect = re.search(r'<rect class="dg-box" x="[-\d.]+" y="[-\d.]+" width="([\d.]+)"', node)
    assert float(rect[1]) <= 176 + 32 and len(re.findall(r'class="dg-name"', node)) >= 2


def test_cycles_self_loops_and_loose_parts_are_drawn():
    out = drawn("mermaid", "flowchart LR\nA --> B\nB --> C\nC --> A\nA --> A\nD --> E\nF").svg
    assert out.count('<g class="dg-n">') == 6 and out.count('<g class="dg-e">') == 5
    out = drawn("diagram", "a -> b -> a\nb -> b\nc").svg
    assert out.count('<g class="dg-n">') == 3 and out.count('<g class="dg-e">') == 3


@pytest.mark.parametrize("lang, source", [
    ("diagram", ""), ("diagram", "%% 아무것도"), ("diagram", "<script>"), ("mermaid", ""), ("mermaid", "flowchart TD"),
    ("mermaid", "gantt\ntitle x"), ("mermaid", "pie\n\"a\": 1"), ("mermaid", "flowchart RL\nA-->B"),
    ("mermaid", "sequenceDiagram\nend"), ("mermaid", "stateDiagram-v2\nstate x {\n[*] --> a"), ("mermaid", "erDiagram\nA ||--o{ B"),
    ("mermaid", "그냥 글"),
])
def test_what_cannot_be_drawn_says_so_and_keeps_its_source(lang, source):
    with pytest.raises(DiagramError):
        dsvg.scene_of(lang, source)
    figure, ok = dsvg.figure_html(lang, source)
    assert not ok and "<svg" not in figure and "다이어그램을 그리지 못했습니다" in figure
    assert '<details class="dg-src" open>' in figure and "<pre><code>" in figure
    scene = dsvg.fail_scene(DiagramError(2, "이유"))
    out = dsvg.to_svg(scene)[0]
    assert svg.safe(out) and "그리지 못했습니다" in out and "2번째 줄: 이유" in words(out)


def test_a_drawn_figure_keeps_its_source_and_a_picture_to_take_away():
    figure, ok = dsvg.figure_html("diagram", BOX, 2)
    assert ok and figure.startswith('<figure class="dg-fig">') and '<details class="dg-src">' in figure
    assert "<summary>다이어그램 원본 보기</summary>" in figure and "web -&gt; api: 주문 요청" in figure
    page_svg = re.search(r"<svg.*?</svg>", figure)[0]
    assert "<style>" not in page_svg and "dg-bg" not in page_svg   # the page's own sheet colours it
    data = re.search(r'download="diagram-2.svg" href="data:image/svg\+xml;base64,([^"]+)"', figure)[1]
    alone = base64.b64decode(data).decode("utf-8")
    assert svg.safe(alone) and "<style>" in alone and "prefers-color-scheme:dark" in alone and 'class="dg-bg"' in alone


# --- the in-app picture (POST /wiki/diagram) has the same look ---------------------------------------------

def test_the_app_picture_is_the_same_drawing_on_the_apps_paper():
    light, dark = diagram.render(FLOW, "light").svg, diagram.render(FLOW, "dark").svg
    assert dsvg.APP_PAPER["light"] in light and dsvg.APP_PAPER["dark"] in dark and "prefers-color-scheme" not in light
    assert texts(light) == texts(dark) == texts(drawn("mermaid", FLOW).svg)
    assert "<svg" in diagram.render("stateDiagram-v2\n[*] --> A").svg   # newly drawn kinds, in the app too


# --- the JavaScript reading and the Python reading of a ```diagram spec agree --------------------------------

GOLDEN = [
    BOX, BOX_FLOW,
    "제목: 흐름\na -> b -> c: 끝\nc -> a\nx <-> y\nb: 둘째 단계 #노랑\nc: C# 서버 #red\nd\nend",
    "[화면] #파랑\nweb: 웹 | 메모\n[서버]\napi: API #강조\n끝\nloose: 묶음 밖\nweb -> api\napi -> loose: 저장",
    "a: 하나 | 둘 | 셋\nb: 비 #accent\nb2: #accent 앞\nc:  공백   많은   이름  \na -> b\nb -> a\na -> a\nc",
    "%% 주석\n// 주석\ntitle: 영어 제목\n한글id: 한글 이름\n한글id -> other.id-2: 화살표",
    "a: " + "길" * 100 + " | " + "메" * 250,
    "\n".join(f"n{i} -> n{(i * 3) % 9}" for i in range(9)),
    "[a]\n[b]\nx\n[c]\ny\nx -> y",
    # roles and line styles: a role word and a colour word at the end of a box line, in either order
    "db: 주문 DB @데이터 #강조\nu: 고객 #파랑 @사람\nx: 외부 PG @external\nm: 메모 @메모\nq: 재고 있음? @판단\n"
    "u -> q\nq ~> x: 결제\nq ..> db\nx <~> m\nm <..> db\nu <-> db: 양쪽",
    "db: @데이터\nmail: 보내기 user@host\nz: 처리 @처리 @판단\nw: 이름 @없는역할 #강조\nv: 둘 @DATA\na..>b\na~>b\na->b\nb: @메모 | 메모",
    "a -> b -> c -> d -> e -> f",
    "a -> b\na -> c\nb -> d\nc -> d\nd -> e\ne -> f",
    "a -> b\na -> c\na -> d\nb -> e\nc -> e\nd -> e\ne -> f\nf -> g",
    "[묶음]\na -> b -> c -> d -> e -> f",
]


@needs_js
def test_the_two_readings_of_a_spec_agree(tmp_path):
    from test_chat_diagram import js
    found = js(tmp_path, "for (const s of S) { const p = B.parseSpec(s); out([p, B.layersOf(p), B.directionOf(p)]); }", S=GOLDEN)
    for source, (spec, layers, way) in zip(GOLDEN, found):
        mine = dsvg.parse_spec(source)
        assert json.loads(json.dumps(mine, ensure_ascii=False)) == spec, source
        assert dsvg.spec_layers(mine) == layers, source
        assert dsvg.spec_direction(mine) == way, source
        picture = drawn("diagram", source)   # and the picture holds what the reading holds
        assert picture.scene.nodes == len(spec["nodes"]) and picture.scene.edges == len(spec["edges"])
        said = " | ".join(texts(picture.svg))
        for node in spec["nodes"]:
            assert node["label"].split()[0][:8] in said, node["label"]
        for edge in spec["edges"]:
            if edge["label"]:
                assert edge["label"].split()[0][:8] in said, edge["label"]


@needs_js
def test_the_two_readings_refuse_alike(tmp_path):
    from test_chat_diagram import HOSTILE as BAD, js
    found = dict(js(tmp_path, "for (const k of Object.keys(H)) out([k, tryParse(H[k])]);", H=BAD))
    for name, source in BAD.items():
        with pytest.raises(DiagramError) as caught:
            dsvg.parse_spec(source)
        assert caught.value.message == found[name]["error"] and caught.value.line == found[name]["line"], name


@needs_js
def test_both_sides_send_the_same_fences_to_mermaid(tmp_path):
    from test_chat_diagram import js
    sources = ["flowchart TD\nA-->B", "%% x\nsequenceDiagram\nA->>B: hi", "stateDiagram-v2\n[*] --> A", "erDiagram\nA ||--o{ B : r",
               "timeline\n2025 : x", "[flowchart]\na", "a -> b", "graph LR\nA-->B", "gantt\nx"]
    [found] = js(tmp_path, "out(S.map((s) => B.isMermaid(s)));", S=sources)
    assert found == [dsvg.is_mermaid(s) for s in sources] == [True, True, True, True, True, False, False, True, False]


# --- where the pictures go ------------------------------------------------------------------------------------

class Tags(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.attrs = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v) for k, v in attrs]


def test_md_to_html_draws_diagrams_and_still_shows_other_code():
    page = md.to_html("글\n\n```mermaid\nflowchart TD\nA[가] --> B[나]\n```\n\n```diagram\na -> b\n```\n\n```sql\nselect 1\n```")
    assert page.count('<figure class="dg-fig">') == 2 and page.count("<svg") == 2
    assert "<pre><code>" in page and "select" in page
    assert 'download="diagram-1.svg"' in page and 'download="diagram-2.svg"' in page
    quoted = md.to_html("> ```diagram\n> a -> b\n> ```")
    assert "<svg" in quoted


def test_a_shared_note_carries_the_pictures(tmp_path):
    from askdb.config import Project
    project = Project(tmp_path / "ws" / "p")
    project.init()
    body = ("# 구조\n\n" + diagram.EXAMPLE_STRUCTURE + "\n\n```mermaid\nsequenceDiagram\nA->>B: 요청 password=hunter2hunter2\n```\n\n"
            "```mermaid\ngantt\ntitle x\n```\n\n> ```diagram\n> a -> b\n> ```\n")
    path = project.wiki / "노트" / "구조.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ntitle: 구조\n---\n" + body, encoding="utf-8")
    built = wiki_share.build(project, "노트/구조.md")
    text = built.data.decode("utf-8")
    assert text.count("<svg") == 3 and text.count('<details class="dg-src">') == 3 and "dg-fail" in text
    assert built.report["diagrams"] == 3 and built.report["diagrams_failed"] == 1
    assert "hunter2hunter2" not in text   # masked before it is drawn, and in the file to take away
    for data in re.findall(r'href="data:image/svg\+xml;base64,([^"]+)"', text):
        assert "hunter2hunter2" not in base64.b64decode(data).decode("utf-8")
    assert "<script" not in text.lower() and "style=" not in text
    assert "default-src &#x27;none&#x27;; script-src &#x27;none&#x27;" in text  # no app: the page runs nothing
    assert ".dg-svg .dg-box{" in text   # the page's sheet colours the pictures, light and dark
    found = Tags(text)
    assert set(found.tags) <= wiki_share.TAGS | {"html", "head", "meta", "title", "style", "body"}
    with pytest.raises(wiki_share.ShareError):   # the check still refuses what a diagram never makes
        wiki_share.check('<svg class="dg-svg" onload="x"></svg>')
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check('<a href="data:text/html;base64,eA==" download="diagram-1.svg">x</a>')
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check('<rect class="dg-box" x="url(#x)"/>')
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check('<path class="evil" d="M0 0"/>')


def test_the_answer_report_carries_the_pictures(tmp_path):
    from askdb.agent import Answer
    from askdb.config import Project
    project = Project(tmp_path / "p")
    project.init()
    answer = Answer(text="## 흐름\n\n" + diagram.EXAMPLE_FLOW, sql="SELECT 1",
                    result={"columns": ["a"], "rows": [[1]], "truncated": False})
    page = chart.write_report(project, "질문", answer).read_text(encoding="utf-8")
    assert "<svg" in page and ".dg-svg .dg-box{" in page and "환불 요청" in page.replace(ZW, "")
    assert '<details class="dg-src">' in page


def test_slides_draw_the_diagram_as_shapes():
    text = "## 구조\n\n" + diagram.EXAMPLE_STRUCTURE + "\n\n```mermaid\ngantt\ntitle x\n```"
    deck = slides.from_entry({"question": "질문", "text": text}, "p")
    blocks = [b for s in deck["slides"] for b in s.get("blocks", []) if b["type"] == "diagram"]
    assert len(blocks) == 1 and svg.safe(blocks[0]["svg"]) and "주문 API" in words(blocks[0]["svg"])
    failed = [(b, s) for s in deck["slides"] for b in s.get("blocks", []) if b.get("failed")]
    assert len(failed) == 1 and "그리지 못했습니다" in failed[0][0]["text"] and "gantt" in failed[0][1]["notes"]
    from pptx import Presentation
    prs = Presentation(io.BytesIO(slides.to_pptx(deck, "p")))

    def all_shapes(shapes):
        for shape in shapes:
            yield shape
            if shape.shape_type == 6:
                yield from all_shapes(shape.shapes)
    said = " ".join(sh.text_frame.text for s in prs.slides for sh in all_shapes(s.shapes) if sh.has_text_frame)
    for word in ("주문 API", "결제 모듈", "주문 요청", "그리지 못했습니다"):
        assert word in said, word
    xml = "".join(s._element.xml for s in prs.slides)
    assert xml.count("<a:tailEnd") >= 4 and xml.count("<a:stCxn") >= 4   # arrows with heads, glued to the boxes
    for s in prs.slides:
        for shape in s.shapes:
            assert 0 <= shape.left and shape.left + shape.width <= prs.slide_width + 1
            assert 0 <= shape.top and shape.top + shape.height <= prs.slide_height + 1


# --- the in-app look and the prompt ---------------------------------------------------------------------------

def test_the_app_drawing_takes_the_same_look():
    view, spec = (STATIC / "wikidiagram.js").read_text(encoding="utf-8"), (STATIC / "boxdiagram.js").read_text(encoding="utf-8")
    assert "function elbow(pts)" in view and "C${" not in view   # right angles with rounded bends, no curves
    assert "const behind = (pts, own)" in view   # a line that would pass behind another box goes round
    assert '강조: "accent"' in spec and "stateDiagram" in spec
    css = (STATIC / "wiki.css").read_text(encoding="utf-8")
    assert "--dg-" not in css   # no tokens of its own: the one look (look.css) colours it, light and dark
    block = css[css.index("/* the box diagram"):css.index("@media print{.bx-view")]
    assert re.findall(r"box-shadow:[^;}]*", block) == ["box-shadow:none"]
    assert ".bx-node.bx-c-accent{" in block and "--bx-line:var(--lk-ink)" in block
    assert "border:var(--lk-sw-hair) solid var(--bx-line)" in block
    for role in ("decision", "data", "actor", "external", "note"):   # a shape for every role, classes only
        assert f".bx-node.bx-r-{role}" in block, role
    assert "stroke-dasharray:var(--lk-dash-dashed)" in block and "stroke-dasharray:var(--lk-dash-dotted)" in block
    assert "-webkit-line-clamp:3" in block and ".bx-stage.bx-lr{" in block
    assert "transition:" not in block.replace("transition:none", "")   # nothing moves
    assert 'box.setAttribute("title", box.full)' in view and "directionOf(spec, order)" in view
    assert "bx-line-${way}" in view
    assert ".slide-diagram>img" in (STATIC / "chat.css").read_text(encoding="utf-8")
    assert 'case "diagram": return diagramNode(block);' in (STATIC / "slides.js").read_text(encoding="utf-8")


def test_the_rule_keeps_the_box_diagram_first_and_teaches_the_principles():
    rule = diagram.RULE
    assert rule.index("```diagram") < rule.index("```mermaid")
    assert "9개 이하" in rule and "#강조" in rule and "1~2개" in rule and "지운다" in rule
    assert "#강조" in diagram.WIKI_RULE and "9개 이하" in diagram.WIKI_RULE
    for example in (diagram.EXAMPLE_STRUCTURE, diagram.EXAMPLE_FLOW):
        body = example.split("```diagram\n")[1].split("```")[0]
        spec = dsvg.parse_spec(body)
        assert len(spec["nodes"]) <= 9 and [n["colour"] for n in spec["nodes"] if n["colour"]] == ["accent"]


def test_credit_is_given():
    from pathlib import Path
    root = Path(dsvg.__file__).parent
    notice = (root / "NOTICE-diagram-design.txt").read_text(encoding="utf-8")
    assert "Cathryn Lavery" in notice and "MIT License" in notice and "github.com/cathrynlavery/diagram-design" in notice
    assert "diagram-design" in (root.parent / "NOTICE").read_text(encoding="utf-8")
    assert "Cathryn Lavery" in (dsvg.__doc__ or "")
