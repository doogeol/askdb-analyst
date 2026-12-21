"""Mind map: reading what a model answers, and `clean` (design mindmap §5.2, §5.3)."""
import json

import pytest

from askdb import mindmap as m

GOOD = {"title": "주문", "root": {"label": "주문 처리", "summary": "흐름", "refs": [1], "children": [
    {"label": "접수", "refs": [2], "children": [{"label": "재고 확인"}, {"label": "결제"}]},
    {"label": "출고", "children": []}]}}
UNITS = [{"ref": {"kind": "page", "path": "노트/a.md", "heading": "가"}}, {"ref": {"kind": "page", "path": "노트/b.md"}}]
LABELS = ["주문 처리", "접수", "재고 확인", "결제", "출고"]


def labels(tree):
    return [n["label"] for n, _, _ in m.walk(tree)]


def read(reply, **more):
    return m.read_reply(reply, UNITS, **more)


JSON = json.dumps(GOOD, ensure_ascii=False)
REPLIES = {
    "clean json": JSON,
    "fenced json": f"```json\n{JSON}\n```",
    "fenced bare": f"```\n{JSON}\n```",
    "prose around": f"다음은 요청하신 지도입니다.\n{JSON}\n더 필요하면 알려 주세요.",
    "prose and an inner bracket first": f"[참고] 아래를 보세요 {{설명}}\n{JSON}",
    "single quotes": JSON.replace('"', "'"),
    "smart quotes": JSON.replace('"label"', "“label”").replace('"주문 처리"', "“주문 처리”"),
    "trailing commas": JSON.replace('"결제"}]', '"결제"},]').replace('"children": []}]}}', '"children": [],},],},}'),
    "python literals": JSON.replace('"children": []', '"children": [], "x": None, "y": True'),
    "unquoted keys": JSON.replace('"label"', "label").replace('"children"', "children").replace('"refs"', "refs"),
    "comments": JSON.replace('"summary"', '// 설명\n"summary"').replace('"출고"', '/* 마지막 */ "출고"'),
    "an ellipsis element": JSON.replace('{"label": "출고", "children": []}', '{"label": "출고", "children": []}, ...'),
    "thoughts first": f"<think>음, 지도를 {{만들어}} 보자 [1]</think>\n{JSON}",
    "thoughts closed by a template": f"생각 중...\n</think>\n{JSON}",
}


@pytest.mark.parametrize("name", REPLIES)
def test_a_reply_in_each_shape(name):
    tree, notes = read(REPLIES[name])
    assert labels(tree) == LABELS, name
    assert tree["title"] == "주문"
    assert [n["code"] for n in notes] == [], name
    assert tree["root"]["sources"] == [UNITS[0]["ref"]] and tree["root"]["children"][0]["sources"] == [UNITS[1]["ref"]]


START = JSON.index('{"label": "결제"')
CUTS = {   # where the reply stops -> the branches that were whole (a string cut in two stays as far as it came)
    "inside a string": (JSON[:JSON.index("재고") + 2], ["주문 처리", "접수", "재고"]),
    "after a key": (JSON[:START] + '{"label":', ["주문 처리", "접수", "재고 확인"]),
    "after a comma": (JSON[:START], ["주문 처리", "접수", "재고 확인"]),
    "inside a number": (JSON[:JSON.index('"refs": [2]') + 10], ["주문 처리", "접수"]),
    "inside a key": (JSON[:JSON.index('{"label": "출고"') + 4], ["주문 처리", "접수", "재고 확인", "결제"]),
    "after a colon": (JSON[:JSON.index('"children": []') + 11], LABELS),
    "after a closed child list": (JSON[:JSON.index('{"label": "출고"') - 2], ["주문 처리", "접수", "재고 확인", "결제"]),
}


@pytest.mark.parametrize("name", CUTS)
def test_a_cut_reply_keeps_every_complete_node(name):
    reply, expected = CUTS[name]
    tree, notes = read(reply)
    assert labels(tree) == expected, name
    assert [(n["code"], n["text"]) for n in notes] == [("cut", "AI의 답이 중간에 끊겨, 받은 데까지로 만들었습니다.")]


def test_a_cut_before_a_second_node_is_empty():
    with pytest.raises(m.MapError) as caught:
        read(JSON[:JSON.index('"summary"') + 10])
    assert caught.value.code == "empty"


def test_other_shapes_of_the_value():
    assert labels(read(json.dumps({"mindmap": GOOD["root"]}, ensure_ascii=False))[0]) == LABELS
    assert labels(read(json.dumps({"mindmap": GOOD}, ensure_ascii=False))[0]) == LABELS
    assert labels(read(json.dumps(GOOD["root"]["children"], ensure_ascii=False))[0]) == ["마인드맵", *LABELS[1:]]
    assert labels(read('{"title": "T", "root": {"label": "R", "children": ["가", "나", {"label": "다", "children": ["라"]}]}}')[0]) \
        == ["R", "가", "나", "다", "라"]
    assert labels(read('{"주제": "뿌리", "하위": [{"이름": "가", "설명": "나", "근거": []}, {"이름": "다"}]}')[0]) == ["뿌리", "가", "다"]
    tree = read('{"뿌리": [{"가": ["가1", "가2"]}, "나"]}')[0]
    assert labels(tree) == ["뿌리", "가", "가1", "가2", "나"]
    assert read('{"label": "R", "branches": [{"name": "A", "summary": "s"}, {"title": "B", "items": ["B1"]}]}')[0]["root"]["children"][0]["summary"] == "s"
    assert labels(read('{"label": 3, "children": [4, 5.5, null, true, ["x"]]}')[0]) == ["3", "4", "5.5", "x"]


def test_an_outline_instead_of_json():
    tree, notes = read("지도를 만들었습니다.\n\n- 뿌리\n  - 가\n    - 가1\n  - 나\n")
    assert labels(tree) == ["뿌리", "가", "가1", "나"] and [n["code"] for n in notes] == ["outline_reply"]
    assert notes[0]["text"] == "AI가 정한 형식 대신 목록으로 답해, 목록에서 읽었습니다."
    tree, notes = read("```markdown\n# 뿌리\n## 가\n## 나\n```")
    assert labels(tree) == ["뿌리", "가", "나"] and notes[0]["code"] == "outline_reply"


def test_unreadable_and_empty():
    for reply in ("", "죄송합니다. 지도를 만들 수 없습니다.", "<think>생각만</think>", "{ 닫히지 않은", '{"a": 1, "b": 2}', "[1, 2, 3]"):
        with pytest.raises(m.MapError) as caught:
            read(reply)
        assert caught.value.code in ("unreadable", "empty"), reply
    with pytest.raises(m.MapError) as caught:
        read("죄송합니다.")
    assert caught.value.code == "unreadable"
    with pytest.raises(m.MapError) as caught:
        read('{"root": {"label": "혼자"}}')
    assert caught.value.code == "empty"
    assert not [x for x in m.loads_loose("그냥 글 [참고] 끝") if x]
    assert m.loads_loose('앞 {"a": [1, 2,]} 뒤') == ({"a": [1, 2]}, False)
    assert m.loads_loose('{"a": "b')[1] is True and m.loads_loose('{"a": "b')[0] == {"a": "b"}


def test_reference_numbers_are_resolved_and_out_of_range_ones_dropped():
    reply = json.dumps({"root": {"label": "R", "refs": ["S1", "[2]", "3", 9, 0, "x"], "children": [
        {"label": "A", "sources": [2, {"kind": "page", "path": "노트/c.md"}, "노트/d.md#e"]}]}}, ensure_ascii=False)
    tree, notes = read(reply)
    assert tree["root"]["sources"] == [UNITS[0]["ref"], UNITS[1]["ref"]]
    assert tree["root"]["children"][0]["sources"] == [UNITS[1]["ref"], {"kind": "page", "path": "노트/c.md"},
                                                      {"kind": "page", "path": "노트/d.md", "heading": "e"}]
    assert notes == [{"code": "bad_refs", "text": "없는 근거 번호 3개를 뺐습니다."}]


def test_clean_notices_and_survivors():
    tree, notes = m.clean({"label": "R", "children": ["가", "가", "나", "  가  ", {"label": "가", "children": ["x"]}]})
    assert labels(tree) == ["R", "가", "x", "나"] and notes == [{"code": "deduped", "text": "이름이 같은 가지 3개를 하나로 합쳤습니다."}]
    tree, _ = m.clean({"label": "R", "children": [{"label": "", "children": ["a", "b"]}, {"label": "   ", "children": []}, "c"]})
    assert labels(tree) == ["R", "a", "b", "c"]
    tree, _ = m.clean({"label": "R", "children": [{"label": "A\x00\x07B\n C", "summary": "A B C"}]})
    assert tree["root"]["children"][0]["label"] == "A B C" and tree["root"]["children"][0]["summary"] == ""
    tree, _ = m.clean({"label": "R", "children": ["# 제목표", "- 줄표", "1. 번호", "**굵게**", "`코드`", "__밑줄__", "* 별", "-5도"]})
    assert [c["label"] for c in tree["root"]["children"]] == ["제목표", "줄표", "번호", "굵게", "코드", "밑줄", "별", "-5도"]
    tree, _ = m.clean({"label": "R", "children": [{"label": "비밀 sk-abcdefghijklmnopqrstuvwxyz123456", "summary": "토큰 sk-abcdefghijklmnopqrstuvwxyz123456"}]},
                      lambda s: s.replace("sk-abcdefghijklmnopqrstuvwxyz123456", "[REDACTED]"))
    assert tree["root"]["children"][0]["label"] == "비밀 [REDACTED]" and "sk-" not in json.dumps(tree)
    tree, _ = m.clean({"label": "R", "children": ["가" * 200]})
    assert tree["root"]["children"][0]["label"] == "가" * 79 + "…"
    tree, _ = m.clean({"label": "R", "summary": "나" * 400, "removed": ["A", "ok1", "ok1", "../x", 5] + [f"t{i}" for i in range(250)]})
    assert len(tree["root"]["summary"]) == 300 and len(tree["removed"]) == 200 and tree["removed"][-1] == "t249" and "ok1" not in tree["removed"]
    assert m.clean({"label": "R", "layout": "weird", "from": {"type": "notes", "paths": ["../x.md"]}})[0]["layout"] == "auto"
    assert m.clean({"label": "R", "from": {"type": "notes", "paths": ["../x.md"]}})[0]["from"] is None
    with pytest.raises(m.MapError):
        m.clean({"label": "", "children": []})
    with pytest.raises(m.MapError):
        m.clean(None)


def test_clean_ids_are_stable_and_unique():
    given = {"label": "R", "children": [{"label": "가", "id": "dup"}, {"label": "나", "id": "dup"}, {"label": "다", "id": "r"},
                                         {"label": "라", "id": "BAD ID"}, {"label": "마", "id": "free1"}]}
    first = m.clean(given)[0]
    assert m.clean(given)[0] == first
    ids = [n["id"] for n, _, _ in m.walk(first)]
    assert len(set(ids)) == len(ids) == 6 and ids[0] == "r" and first["root"]["children"][0]["id"] == "dup" \
        and first["root"]["children"][4]["id"] == "free1"
    assert all(m.ID.fullmatch(i) for i in ids)
    deep = m.clean({"label": "R", "children": [{"label": "A", "children": [{"label": "A", "children": [{"label": "B"}]}]}]})[0]
    assert labels(deep) == ["R", "A", "B"]


def test_unwrapping_stops_after_a_few_levels_and_deep_input_is_cut():
    value = {"label": "x"}
    for _ in range(60):
        value = {"label": "x", "children": [value, "y"]}
    tree, notes = m.clean(value)
    assert m.count(tree) <= m.MAX_NODES and [n["code"] for n in notes] == ["too_deep"]
    assert max(depth for _, _, depth in m.walk(tree)) == m.MAX_DEPTH
    for hostile in ("[" * 5000 + "]" * 5000, '{"a":' * 3000, "[" * 100_000):
        m.loads_loose(hostile)   # never raises
