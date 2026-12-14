"""The wiki's diagrams (design wiki more §6)."""
import random
import re
import time

import pytest
from starlette.testclient import TestClient

from askdb import diagram, svg, web
from askdb.config import Project

FLOW = """flowchart TD
  A[주문 접수] --> B{재고 있음?}
  %% 설명
  B -- 예 --> C(출고)
  B -->|아니오| D[[발주]]
  C -.-> E((끝))
  D ==> E
  subgraph 창고
    C
    D
  end
"""
SEQUENCE = """sequenceDiagram
  participant 고객
  participant S as 서버
  고객->>S: 주문
  S-->>고객: 확인
  Note over S: 재고 확인
  alt 있음
    S->>S: 출고
  else 없음
    S-x고객: 취소
  end
"""


def read(source):
    lines = [(i, line.strip()) for i, line in enumerate(source.split("\n"), 1)]
    return [(i, line) for i, line in lines if line and not line.startswith("%%")][1:]


def refused(source, code="syntax"):
    with pytest.raises(diagram.DiagramError) as caught:
        diagram.render(source)
    assert caught.value.code == code, caught.value.message
    return caught.value


def test_flowchart_shapes_links_and_groups():
    nodes, edges, groups = diagram.read_flow(read(FLOW))
    assert [(n.id, n.shape, n.label) for n in nodes.values()] == [
        ("A", "box", "주문 접수"), ("B", "diamond", "재고 있음?"), ("C", "round", "출고"), ("D", "sub", "발주"),
        ("E", "circle", "끝")]
    assert [(e.a, e.b, e.label, e.dashed, e.thick, e.head) for e in edges] == [
        ("A", "B", "", False, False, True), ("B", "C", "예", False, False, True), ("B", "D", "아니오", False, False, True),
        ("C", "E", "", True, False, True), ("D", "E", "", False, True, True)]
    assert groups == ["창고"] and nodes["C"].group == nodes["D"].group == 0 and nodes["A"].group is None
    drawn = diagram.render(FLOW)
    assert svg.safe(drawn.svg) and "주문 접수" in drawn.svg and "창고" in drawn.svg and drawn.width > 100
    chain = diagram.read_flow(read("graph LR\nA --> B --- C"))[1]
    assert [(e.a, e.b, e.head) for e in chain] == [("A", "B", True), ("B", "C", False)]
    assert diagram.render(FLOW, "dark").svg != drawn.svg


def test_layers_follow_the_arrows_and_boxes_do_not_overlap():
    random.seed(7)
    edges = "\n".join(f"n{random.randrange(30)} --> n{random.randrange(30)}" for _ in range(60))
    nodes, found, _ = diagram.read_flow(read("flowchart TD\n" + edges))
    for node in nodes.values():
        diagram.size(node)
    down = diagram.layers_of(nodes, found)
    assert all(nodes[b].layer > nodes[a].layer for a, b, _ in down)
    every = diagram.arrange(nodes, down)[0]
    rows = {}
    for node in every.values():
        rows.setdefault(node.layer, []).append(node)
    for row in rows.values():
        row.sort(key=lambda node: node.x)
        assert all(b.x - a.x >= (a.w + b.w) / 2 for a, b in zip(row, row[1:]))


def test_wide_letters_cycles_and_self_links():
    assert diagram.width_of("가나다") > diagram.width_of("abc")
    assert len(diagram.wrap("가" * 40)) == 3
    assert svg.safe(diagram.render("flowchart TD\nA --> B\nB --> A\nA --> A").svg)


def test_200_nodes_are_drawn_in_time():
    source = "flowchart TD\n" + "\n".join(f"n{i} --> n{i + 1}\nn{i} --> n{(i * 7) % 199}" for i in range(199))
    start = time.monotonic()
    diagram.render(source)
    assert time.monotonic() - start < 2


def test_long_runs_of_spaces_are_refused_at_once():
    # each took minutes to hours: neighbouring regex quantifiers over the same spaces backtracked
    spaces = " " * 19_000
    start = time.monotonic()
    for source in (f"sequenceDiagram\nA->{spaces}B", f"sequenceDiagram\nnote over{spaces}B",
                   f"flowchart TD\nA -- {spaces}x", "sequenceDiagram\nA" + "->" * 9_000):
        refused(source)
    assert time.monotonic() - start < 1
    drawn = diagram.render("sequenceDiagram\nA->>+B: 가\nB-->>-A: 나\nnote right of A: 다\nA-xB: 라").svg
    assert all(word in drawn for word in "가나다라")
    drawn = diagram.render("flowchart LR\nA -- 예 --> B\nB == 큰 ==> C\nC -. 글쎄 .-> D\nD --- E").svg
    assert all(word in drawn for word in ("예", "큰", "글쎄"))


def test_sequence_messages_go_down_in_order():
    drawn = diagram.render(SEQUENCE)
    assert svg.safe(drawn.svg) and "서버" in drawn.svg and "조건 [있음]" in drawn.svg
    ys = [float(re.search(rf'y="([\d.]+)"[^>]*>{word}<', drawn.svg)[1]) for word in ("주문", "확인", "출고", "취소")]
    assert ys == sorted(ys)


def test_refusals_say_the_line():
    assert refused("flowchart TD\nA -->").line == 2
    refused("flowchart TD\nA[열림 --> B")
    refused("flowchart TD\nsubgraph x\nA\n")
    refused("sequenceDiagram\nend")
    refused("flowchart RL\nA-->B")
    refused("gantt\ntitle x", "unsupported")
    refused("그냥 글", "unsupported")
    refused("flowchart TD\n" + "\n".join(f"n{i}" for i in range(201)), "too_big")
    refused("flowchart TD\nA" + "x" * 20_001, "too_big")


HOSTILE = ["<script>alert(1)</script>", "\" onload=\"x", "&#x3c;", "]]>", "url(http://x)", "javascript:alert(1)",
           "@import x", "<!DOCTYPE", "<?xml", "a\\b", "href=http://x", "<svg>", "</svg>", "data:x", "'><a>"]


def test_hostile_words_appear_only_escaped():
    random.seed(1)
    pieces = HOSTILE + ["A", "-->", "---", "[", "]", "{", "}", "(", ")", "|", " ", "\n", '"', ":", "->>", "end",
                        "subgraph ", "note over ", "alt ", "가"]
    drawn = 0
    for round_ in range(600):
        head = ("flowchart TD\n", "sequenceDiagram\n")[round_ % 2]
        if round_ < 2 * len(HOSTILE):
            word = HOSTILE[round_ // 2].replace("]", "").replace('"', "'")
            source = head + (f'A["{word}"]' if round_ % 2 == 0 else f"A->>B: {word}")
        else:
            source = head + "".join(random.choice(pieces) for _ in range(random.randrange(1, 40)))
        try:
            out = diagram.render(source).svg
        except diagram.DiagramError:
            continue
        drawn += 1
        assert svg.safe(out) and "<script" not in out and "onload=" not in out
    assert drawn > 40


def test_the_route(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        send = lambda data: c.post("/api/projects/shop/wiki/diagram", json=data, headers={"Origin": "http://127.0.0.1:8765"})
        found = send({"source": FLOW, "theme": "dark"})
        assert found.status_code == 200 and found.json()["svg"].startswith("<svg") and found.json()["width"] > 0
        bad = send({"source": "flowchart TD\nA -->"})
        assert bad.status_code == 422 and bad.json()["error"].startswith("2번째 줄: ")
        assert bad.json()["code"] == "diagram"
        assert send({"source": "gantt"}).json()["error"] == diagram.UNSUPPORTED
