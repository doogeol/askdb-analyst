"""Mind map without a model: titles and links only (design mindmap §6.4)."""
from askdb import mindmap as m, mindmap_ai as ai

NOTE = """# 영업 계획

영업 계획의 머리말입니다. 둘째 문장.

## 목표
분기별 매출 목표를 정합니다. 담당도 정합니다.
관련 [[위험 목록]] [[환율#메모|환율 메모]] [[위험 목록]]

### 1분기
12억을 목표로 합니다.

### 2분기
15억입니다.

## 일정

3월에 시작합니다.

```python
## 코드 안의 제목은 아닙니다
```
"""


def units_of(text, path="노트/영업.md", title="영업 계획"):
    return ai.page_units(path, title, text)


def shape(tree, depth=9):
    def one(node, d):
        return (node["label"], [one(c, d + 1) for c in node["children"]] if d < depth else [])
    return one(tree["root"], 0)


def test_one_note_with_headings():
    tree = m.from_units(units_of(NOTE), "영업 계획", "notes")
    goal = tree["root"]["children"][0]
    assert goal["summary"] == "분기별 매출 목표를 정합니다." and goal["sources"] == [{"kind": "page", "path": "노트/영업.md", "heading": "목표"}]
    assert [c["label"] for c in goal["children"]] == ["1분기", "2분기", "관련: 위험 목록", "관련: 환율"]
    assert tree["root"]["summary"] == "영업 계획의 머리말입니다."
    assert m.clean(tree) == (tree, [])


def test_summaries_are_first_sentences_and_it_is_deterministic():
    assert m.first_sentence("**굵게** 시작. 둘째") == "굵게 시작."
    assert m.first_sentence("\n\n- 목록 항목입니다. 다음\n") == "목록 항목입니다."
    assert m.first_sentence("끝이 다. 뒤에 다른 말") == "끝이 다."
    assert m.first_sentence("가" * 300) == "가" * 120 and m.first_sentence("") == ""
    assert m.first_sentence("[[링크]] 와 [글](http://x) 입니다") == "링크 와 글 입니다"
    assert m.from_units(units_of(NOTE), "영업 계획", "notes") == m.from_units(units_of(NOTE), "영업 계획", "notes")


def test_one_note_with_several_top_headings_and_one_without_level_two():
    tree = m.from_units(units_of("# 가\n글\n# 나\n글\n## 나1\n글\n"), "t", "notes")
    assert shape(tree) == ("t", [("가", []), ("나", [("나1", [])])])
    tree = m.from_units(units_of("# 제목뿐\n### 깊은\n본문\n"), "t", "notes")
    assert shape(tree) == ("t", [("제목뿐", [])])


def test_a_note_with_no_heading():
    tree = m.from_units(units_of("- 하나\n- 둘\n  - 속\n1. 셋\n"), "t", "notes")
    assert [c["label"] for c in tree["root"]["children"]] == ["하나", "둘", "셋"]
    tree = m.from_units(units_of("첫 문단입니다.\n\n둘째 문단입니다.\n\n" + "\n\n".join(f"문단{i}" for i in range(20))), "t", "notes")
    assert len(tree["root"]["children"]) == 8 and tree["root"]["children"][0]["label"] == "첫 문단입니다."
    assert all(len(c["label"]) <= 30 for c in tree["root"]["children"])


def test_several_notes_in_one_folder_and_in_several():
    a = units_of("# 가\n머리\n## 가1\n본문\n### 가2\n더\n", "노트/영업/가.md", "가 문서")
    b = units_of("# 나\n## 나1\n본문\n", "노트/영업/나.md", "나 문서")
    tree = m.from_units(a + b, "영업 외 1개", "notes")
    assert shape(tree) == ("영업 외 1개", [("가 문서", [("가1", [("가2", [])])]), ("나 문서", [("나1", [])])])
    assert tree["root"]["children"][0]["sources"] == [{"kind": "page", "path": "노트/영업/가.md"}]
    c = units_of("# 다\n## 다1\n본문\n### 다2\n", "노트/재무/다.md", "다 문서")
    tree = m.from_units(a + b + c, "전부", "folder")
    assert shape(tree) == ("전부", [("영업", [("가 문서", [("가1", [])]), ("나 문서", [("나1", [])])]), ("재무", [("다 문서", [("다1", [])])])])
    assert shape(m.from_units(a + b + c, "위키", "wiki"))[1] == shape(tree)[1]


def test_a_conversation_and_an_answer():
    units = [{"ref": {"kind": "chat", "cid": "c0123456789", "eid": "e1"}, "label": "질문 1: 환불은?", "level": 0, "head": "",
              "text": "질문 1: 환불은 어떻게 처리하나요?\n답: 환불은 7일 안에 처리합니다. 자세한 건 아래.\n## 절차\n**접수**와 **승인**과 **지급**과 **접수**"},
             {"ref": {"kind": "chat", "cid": "c0123456789", "eid": "e2"}, "label": "질문 2: 배송", "level": 0, "head": "",
              "text": "질문 2: 배송\n답: 2일 걸립니다."}]
    tree = m.from_units(units, "환불 대화", "chat")
    first, second = tree["root"]["children"]
    assert (first["label"], first["summary"]) == ("환불은 어떻게 처리하나요?", "환불은 7일 안에 처리합니다.")
    assert [c["label"] for c in first["children"]] == ["절차"] and first["sources"] == [units[0]["ref"]]
    assert second["label"] == "배송" and second["children"] == []
    units[0]["text"] = units[0]["text"].replace("## 절차\n", "")
    assert [c["label"] for c in m.from_units(units, "t", "chat")["root"]["children"][0]["children"]] == ["접수", "승인", "지급"]
    answer = [{"ref": {"kind": "chat", "cid": "c0123456789", "eid": "e1"}, "label": "개요", "level": 2, "head": "개요", "text": "본문입니다."},
              {"ref": {"kind": "chat", "cid": "c0123456789", "eid": "e1"}, "label": "결과", "level": 2, "head": "결과", "text": "끝입니다."}]
    assert shape(m.from_units(answer, "답", "answer")) == ("답", [("개요", []), ("결과", [])])


def test_nothing_makes_a_map_without_a_label():
    assert m.from_units([{"ref": {"kind": "page", "path": "a.md"}, "label": "x", "text": "", "level": 0, "head": ""}], "비어 있음", "notes")["root"]["children"] == []
