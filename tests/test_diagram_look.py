"""The diagrams take the one look of every drawing (askdb/look.py, static/look.json): golden pictures that change
only on purpose, no way out of the picture (no script, no link, no load, no motion), hostile words stay words, a long
Korean name never spills out of its box, a long narrow flow runs across, and the colours are the look's own.

ASKDB_UPDATE_GOLDEN=1 rewrites tests/golden/diagrams/*.svg (look at them before committing)."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from askdb import diagram, diagram_svg as dsvg, look, svg

GOLDEN_DIR = Path(__file__).parent / "golden" / "diagrams"
ZW = "​"

SOURCES = {
    "box-groups": ("diagram", diagram.EXAMPLE_STRUCTURE.split("```diagram\n")[1].split("```")[0]),
    "flow-roles": ("diagram", "제목: 환불 처리\ncust: 고객 @사람\nreq: 환불 요청\ncheck: 7일 이내인가? @판단\n"
                              "db: 주문 DB @데이터 #강조\npg: 카드사 @외부\nmemo: 영업일 기준 @메모\n"
                              "cust -> req\nreq -> check\ncheck -> db: 예\ncheck ~> pg: 환불 요청\ndb ..> memo"),
    "long-korean": ("diagram", "a: 고객이 모바일 앱에서 장바구니에 담은 상품을 한꺼번에 결제하기 위해 주문서를 작성하고 배송지와 "
                               "결제 수단을 고르는 단계 | 아주 긴 메모가 붙어 있어서 세 줄을 넘기면 말줄임표로 끝나고 그 뒤로도 "
                               "글이 더 이어집니다\nb: 재고 확인 및 출고 지시서를 물류 센터 관리 시스템으로 전송한 뒤 응답을 기다림 @판단\n"
                               "c: 漢字かなカナ混じりの長いラベルも文字単位で折り返されて三行を超えると省略されます\na -> b\nb -> c"),
    "mermaid-lr": ("mermaid", "flowchart LR\n  subgraph 수집\n    A[로그] --> B[파서]\n  end\n  B --> C[(저장소)]\n"
                              "  C --> D([운영자])\n  C -.-> E{알림?}\n  class C 강조"),
    "sequence": ("mermaid", "sequenceDiagram\n  participant 고객\n  participant S as 주문 서버\n  고객->>S: 주문\n"
                            "  alt 승인\n    S-->>고객: 완료\n  else 거절\n    S-x고객: 실패\n  end\n  loop 매일\n    S->>S: 정산\n  end"),
    "sequence-full": ("mermaid", "sequenceDiagram\n  autonumber\n  actor 고객\n  participant W as 웹 화면\n"
                                 "  participant API as 주문 API\n  participant DB as 주문 DB\n  고객->>W: 장바구니 결제\n"
                                 "  W->>+API: POST /orders\n  activate DB\n"
                                 "  API->>DB: 재고 확인 및 주문 저장을 한 번에 처리하는 트랜잭션 시작\n"
                                 "  DB-->>API: 저장 완료\n  deactivate DB\n  API-)W: 결제 알림 (비동기)\n"
                                 "  API->>API: 주문 번호 발급\n  Note right of API: 주문 번호는 날짜와 일련번호로 만듭니다\n"
                                 "  loop 3초마다\n    W-->>API: 상태 조회\n  end\n  alt 승인\n    API-->>W: 완료\n"
                                 "  else 거절\n    API--xW: 실패\n  end\n  critical 결제 확정\n    API->>DB: 확정 기록\n"
                                 "  option 시간 초과\n    API--)W: 나중에 다시 알림\n  end\n  break 재고 없음\n"
                                 "    API-->>고객: 품절 안내\n  end\n"
                                 "  Note over W,API: 고객이 화면을 닫아도 서버는 주문을 끝까지 처리하고 결과를 알림으로 보냅니다\n"
                                 "  API-->>-W: 주문 접수 응답"),
    "sequence-korean-long": ("mermaid", "sequenceDiagram\n  participant 사용자 as 현장 담당자(모바일 앱 사용자)\n"
                                        "  participant 서버 as 사내 업무 시스템 서버\n"
                                        "  사용자->>서버: 오늘 오전에 접수된 고객 문의 가운데 아직 답변하지 않은 건만 골라서 담당 부서별로 나누어 보여 주세요\n"
                                        "  Note left of 사용자: 화면을 끄지 않고 기다리면 결과가 자동으로 새로 고쳐집니다. 한참 걸릴 수도 있습니다\n"
                                        "  서버-->>사용자: 부서별 미답변 문의 목록과 각 문의의 접수 시각, 고객 등급, 지난 상담 기록 요약"),
    "state": ("mermaid", "stateDiagram-v2\n  [*] --> 대기\n  대기 --> 처리중 : 접수\n  state 처리중 {\n    [*] --> 검증\n"
                         "    검증 --> 승인 : 통과\n  }\n  처리중 --> 완료\n  완료 --> [*]"),
    "er": ("mermaid", "erDiagram\n  CUSTOMER ||--o{ ORDER : places\n  ORDER ||--|{ LINE_ITEM : contains\n"
                      "  CUSTOMER {\n    string id PK\n    string name\n  }"),
    "timeline": ("mermaid", "timeline\n  title 출시 계획\n  section 2025\n    Q1 : 기획 : 설계\n    Q2 : 개발\n"
                            "  section 2026\n    Q1 : 출시"),
}


def drawn(lang, source, theme="light", **kw):
    return dsvg.render(lang, source, theme, **kw).svg


# --- (a) golden pictures ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(SOURCES))
def test_the_golden_pictures_are_drawn_byte_for_byte(name):
    lang, source = SOURCES[name]
    out = drawn(lang, source)
    path = GOLDEN_DIR / f"{name}.svg"
    if os.environ.get("ASKDB_UPDATE_GOLDEN") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8", newline="\n")
    assert path.is_file(), f"missing {path}: run with ASKDB_UPDATE_GOLDEN=1"
    assert out == path.read_text(encoding="utf-8"), f"{name} changed: look at it, then ASKDB_UPDATE_GOLDEN=1"


# --- (b) nothing leaves the picture --------------------------------------------------------------------------

def every_picture():
    for lang, source in SOURCES.values():
        for theme in ("light", "dark", "auto"):
            yield drawn(lang, source, theme)
        yield drawn(lang, source, page=True)


def assert_closed(out: str) -> None:
    assert svg.safe(out)
    low = out.lower()
    assert "<script" not in low and "foreignobject" not in low and "<animate" not in low and "<set" not in low
    assert re.findall(r"https?://[^\"'\s<]*", out) == ["http://www.w3.org/2000/svg"]
    assert all(found.startswith("url(#") for found in re.findall(r"url\([^)]*", low))
    assert not re.search(r"\son[a-z]+\s*=", low) and "href" not in low and "style=" not in low
    assert "transition" not in low and "@keyframes" not in low   # nothing moves, reduced motion or not


def test_no_script_link_load_or_motion_in_any_picture():
    for out in every_picture():
        assert_closed(out)


# --- (c) hostile words stay words ----------------------------------------------------------------------------

HOSTILE = ["</text><script>alert(1)</script>", '" onload="x', "&lt;", "]]>", "javascript:alert(1)", "<![CDATA[", "&amp;#60;"]


@pytest.mark.parametrize("word", HOSTILE)
def test_hostile_words_in_titles_boxes_and_arrows_are_escaped(word):
    clean = word.replace("|", "/")
    long = clean + " 아주 긴 이름이 세 줄을 넘겨서 말줄임표가 붙고 전체 글은 툴팁으로 갑니다 " * 3
    sources = [
        ("diagram", f"제목: {clean}\na: {clean} @판단 | {clean}\nb: {long} @데이터\na ~> b: {clean}\nb ..> c: {clean}"),
        ("mermaid", f'flowchart\nA["{clean.replace(chr(34), chr(39))}"] -.->|{clean.replace("|", "/")}| B'),
        ("mermaid", f"sequenceDiagram\nparticipant {clean.replace(' ', '_')}\nA->>B: {clean}"),
    ]
    for n, (lang, source) in enumerate(sources):
        for page in (False, True):
            try:
                out = drawn(lang, source, page=page)
            except diagram.DiagramError:
                assert n, source   # a Mermaid line may be refused; the ```diagram spec always draws
                continue
            assert_closed(out)
            assert out.count("<svg") == 1 and out.count("</svg>") == 1 and out.count("<style") <= 1
            assert "<script" not in out and "<![" not in out and 'onload="' not in out
            if n == 0:   # the words are in the picture, escaped
                assert diagram.esc(clean) in out


# --- (d) a long Korean name stays in its box ---------------------------------------------------------------------

def node_groups(out: str):
    return re.findall(r'<g class="dg-n">(.*?)</g>', out)


def shape_width(group: str) -> float:
    found = re.search(r'<rect class="dg-[^"]+" x="[-\d.]+" y="[-\d.]+" width="([\d.]+)"', group)
    if found:
        return float(found[1])
    points = re.search(r'<polygon class="dg-[^"]+" points="([^"]+)"', group)
    if points:
        xs = [float(p.split(",")[0]) for p in points[1].split()]
        return max(xs) - min(xs)
    d = re.search(r'<path class="dg-[^"]+" d="M([-\d.]+) [-\d.]+A[-\d.]+ [-\d.]+ 0 0 0 ([-\d.]+)', group)
    return float(d[2]) - float(d[1])


def test_a_long_korean_name_never_spills_out_of_its_box_and_keeps_its_words_in_a_tooltip():
    lang, source = SOURCES["long-korean"]
    out = drawn(lang, source)
    groups = node_groups(out)
    assert len(groups) == 3
    for group in groups:
        width = shape_width(group)
        for cls, words in re.findall(r'<text class="dg-(name|sub)"[^>]*>([^<]*)</text>', group):
            words = words.replace(ZW, "").replace("&amp;", "&")
            assert look.style_width(words, cls) <= width - 16, (words, width)
        rows = re.findall(r'<text class="dg-name"', group)
        assert len(rows) <= look.get("wrap", "lines")
    first = groups[0]
    tip = re.match(r"<title>([^<]*)</title>", first)
    assert tip and "배송지와 결제 수단을 고르는 단계" in tip[1].replace(ZW, "") and "글이 더 이어집니다" in tip[1]
    assert re.findall(r'<text class="dg-name"[^>]*>([^<]*)</text>', first)[-1].endswith("…")
    short = drawn("diagram", "a: 짧은 이름")
    assert "<title>" not in node_groups(short)[0]   # nothing cut, no tooltip


# --- (e) the new grammar --------------------------------------------------------------------------------------

def test_role_and_colour_words_in_either_order_and_three_line_styles():
    spec = dsvg.parse_spec("db: 주문 DB @데이터 #강조\nu: 고객 #파랑 @사람\nx: 외부 @external\nn: 그냥 @없는것\n"
                           "u -> db\nu ~> x: 비동기\nx ..> db\nu <~> n\nn <..> db\nz: @메모")
    nodes = {n["id"]: n for n in spec["nodes"]}
    assert (nodes["db"]["label"], nodes["db"]["role"], nodes["db"]["colour"]) == ("주문 DB", "data", "accent")
    assert (nodes["u"]["label"], nodes["u"]["role"], nodes["u"]["colour"]) == ("고객", "actor", "blue")
    assert nodes["x"]["role"] == "external" and (nodes["n"]["label"], nodes["n"]["role"]) == ("그냥 @없는것", "process")
    assert [(e["style"], e["both"]) for e in spec["edges"]] == [
        ("solid", False), ("dashed", False), ("dotted", False), ("dashed", True), ("dotted", True)]
    assert nodes["z"]["label"] == "@메모"   # a role word that is the whole name stays the name, as before
    old = dsvg.parse_spec(diagram.EXAMPLE_FLOW.split("```diagram\n")[1].split("```")[0])
    assert {n["role"] for n in old["nodes"]} == {"process"} and {e["style"] for e in old["edges"]} == {"solid"}


def test_each_role_has_its_shape_and_each_style_its_line_and_the_key_shows_only_what_is_used():
    lang, source = SOURCES["flow-roles"]
    out = drawn(lang, source)
    assert 'class="dg-box-x"' in out and "<polygon" in out and " 0 0 0 " in out   # dashed box, diamond, cylinder
    assert 'class="dg-note"' in out and 'rx="20"' in out                       # folded note, pill
    assert 'class="dg-ln-dash"' in out and 'class="dg-ln-dot"' in out
    key = re.search(r'<g class="dg-key">(.*?)</g>', out)[1]
    said = [w.replace(ZW, "") for w in re.findall(r'<text class="dg-leg"[^>]*>([^<]*)</text>', key)]
    roles, edges = look.get("roles"), look.get("edges")
    assert said == [roles[r]["label"] for r in roles] + [edges[s]["label"] for s in edges]
    plain = drawn("diagram", "a -> b -> c")
    assert "dg-key" not in plain   # one kind alone needs no key
    two = drawn("diagram", "a: 하나\nb: 둘 @데이터\na -> b")
    key = re.search(r'<g class="dg-key">(.*?)</g>', two)[1]
    assert [w for w in re.findall(r'>([^<]*)</text>', key)] == [roles["process"]["label"], roles["data"]["label"]]
    mermaid = drawn("mermaid", "flowchart TD\nA[가] --> B[(나)]\nA -.-> C([다])")
    assert 'class="dg-ln-dot"' in mermaid and "dg-key" in mermaid


def test_the_text_alternative_reads_the_boxes_and_arrows_in_order():
    lang, source = SOURCES["flow-roles"]
    import html
    desc = html.unescape(re.search(r"<desc>([^<]*)</desc>", drawn(lang, source))[1]).replace(ZW, "")
    assert desc.startswith("구조도 '환불 처리'. 상자 6개, 화살표 5개.")
    assert desc.index("고객(사람·역할)") < desc.index("환불 요청") < desc.index("7일 이내인가?(판단)")
    assert "7일 이내인가? → 카드사 (환불 요청, 점선)" in desc and "주문 DB → 영업일 기준 (점점선)" in desc


# --- (f) the direction ------------------------------------------------------------------------------------------

def spread(picture) -> tuple[float, float]:
    xs = [float(x) for x in re.findall(r'<g class="dg-n">(?:<title>[^<]*</title>)?<rect class="dg-[^"]+" x="([-\d.]+)"', picture)]
    ys = [float(y) for y in re.findall(r'<g class="dg-n">(?:<title>[^<]*</title>)?<rect class="dg-[^"]+" x="[-\d.]+" y="([-\d.]+)"', picture)]
    return max(xs) - min(xs), max(ys) - min(ys)


def first_layout(lang, source, **kw):
    """The layout as it is first made (layout_qa may turn a drawing wider than its view: that is another test)."""
    return dsvg.to_svg(dsvg.scene_of(lang, source), "light")[0]


def test_a_six_step_chain_runs_across_and_a_wide_tree_runs_down():
    drawn = first_layout   # noqa: F811
    chain = "a -> b -> c -> d -> e -> f"
    assert dsvg.spec_direction(dsvg.parse_spec(chain)) == "LR"
    wide, tall = spread(drawn("diagram", chain))
    assert tall == 0 and wide > 0
    tree = "r -> a\nr -> b\nr -> c\na -> d\nb -> e\nc -> f\nd -> g\ne -> h"
    assert dsvg.spec_direction(dsvg.parse_spec(tree)) == "TB"
    wide, tall = spread(drawn("diagram", tree))
    assert tall > 0
    assert dsvg.spec_direction(dsvg.parse_spec("[묶음]\n" + chain)) == "TB"   # groups are always bands
    across = "flowchart\nA-->B\nB-->C\nC-->D\nD-->E\nE-->F"
    assert spread(drawn("mermaid", across))[1] == 0
    assert spread(drawn("mermaid", across.replace("flowchart", "flowchart TD")))[0] == 0   # a written way is kept


# --- (g) the colours are the look's ------------------------------------------------------------------------------

@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_tokens_in_a_picture_are_the_looks(theme):
    out = drawn("diagram", "a -> b", theme)
    found = dict(re.findall(r"--dg-([\w-]+):(#[0-9a-f]{6})", re.search(r"\.dg-svg\{([^}]*)\}", out)[1]))
    assert found == look.colours(theme)
    assert dsvg.TOKENS[theme] == look.colours(theme) and dsvg.APP_PAPER[theme] == look.colours(theme)["app"]
    assert dsvg.SANS == look.font("sans") and look.font("sans") in out
    assert dsvg.LOOKS["ln"]["sw"] == look.get("stroke", "edge") and dsvg.LOOKS["ln-dash"]["dash"] == look.get("dash", "dashed")
    assert dsvg.LOOKS["name"]["size"] == look.get("text", "name", "size")
    app = diagram.render("flowchart TD\nA-->B", theme).svg
    assert f"--dg-paper:{look.colours(theme)['app']}" in app


def test_the_downloaded_picture_carries_its_own_look():
    figure, ok = dsvg.figure_html("diagram", SOURCES["flow-roles"][1])
    import base64
    data = re.search(r'href="data:image/svg\+xml;base64,([^"]+)"', figure)[1]
    alone = base64.b64decode(data).decode("utf-8")
    assert ok and "<style>" in alone and look.colours("light")["acc"] in alone and look.colours("dark")["acc"] in alone
    assert_closed(alone)
