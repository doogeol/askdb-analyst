"""Mind map: the tree, the fence text and the fences of a note (design mindmap §2, §3, §5.2, §10)."""
import base64
import hashlib
import json
import random
from pathlib import Path

import pytest

from askdb import mindmap as m

CASES = json.loads((Path(__file__).parent / "mindmap_cases.json").read_text(encoding="utf-8"))


def trees():
    return [c["tree"] for c in CASES if c["tree"]]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_parse_the_corpus(case):
    found = m.parse(case["source"])
    assert (found[0] if found else None) == case["tree"]


def test_the_corpus_has_what_the_design_lists():
    names = " ".join(c["name"] for c in CASES)
    for word in ("tabs", "odd indents", "bullets", "headings", "several roots", "english", "caret", "marks", "summary",
                 "source form", "bad references", "CRLF", "600 nodes", "depth 9", "text", "scripts"):
        assert word in names, word
    assert any(c["tree"] is None for c in CASES) and len(CASES) >= 30


@pytest.mark.parametrize("tree", trees(), ids=lambda t: t["title"][:20])
def test_parse_dump_round_trip(tree):
    text = m.dump(tree)
    assert m.parse(text)[0] == tree
    assert m.dump(m.parse(text)[0]) == text   # canonical
    assert text.endswith("\n") and not text.endswith("\n\n")


def random_tree(rng: random.Random) -> dict:
    words = ["가", "나다", "Alpha", "beta gamma", "환율", "🙂 웃음", "x ^y", "100%", "a/b", "C#", "p: q", "- 줄", "#태그", "..."]
    made = [0]

    def node(depth: int) -> dict:
        made[0] += 1
        label = f"{rng.choice(words)} {made[0]}"
        out = {"label": label, "children": []}
        if rng.random() < 0.5:
            out["summary"] = f"설명 {rng.choice(words)} {made[0]}"
        if rng.random() < 0.3:
            out["sources"] = [rng.choice([{"kind": "page", "path": "노트/a.md", "heading": "머리 # 둘"},
                                          {"kind": "chat", "cid": "c0123456789", "eid": "e1"},
                                          {"kind": "doc", "source": "db", "path": "x/y.md", "lines": "1-5"}])]
        for flag in ("edited", "added", "folded"):
            if rng.random() < 0.15:
                out[flag] = True
        if depth < rng.randint(1, 5):
            out["children"] = [node(depth + 1) for _ in range(rng.randint(0, 4))]
        return out

    return m.clean({"title": f"제목 {rng.randint(1, 99)}", "layout": rng.choice(["auto", "right", "both"]),
                    "from": rng.choice([None, {"type": "wiki"}, {"type": "notes", "paths": ["노트/a.md", "노트/b.md"]}]),
                    "removed": [f"x{rng.randint(1, 9)}"], "root": {"label": "뿌리", "children": [node(1) for _ in range(3)]}})[0]


def test_round_trip_of_random_trees():
    rng = random.Random(7)
    for _ in range(300):
        tree = random_tree(rng)
        text = m.dump(tree)
        assert m.parse(text)[0] == tree, text
        assert m.dump(m.parse(text)[0]) == text


def test_node_id_is_base32_of_sha1_and_stable():
    for parent, label in (("r", "목표"), ("a7c2k9", "Revenue 2026"), ("r", "🙂")):
        digest = hashlib.sha1(f"{parent}/{m.key(label)}".encode("utf-8")).digest()
        assert m.node_id(parent, label, set()) == base64.b32encode(digest).decode().lower()[:6]
    first = m.node_id("r", "목표", set())
    again = m.node_id("r", "목표", {first})
    assert again != first and again[:5] == first[:5] and again[5] == "2"
    taken = {first} | {first[:5] + c for c in "23456789abcdefghijklmnopqrstuvwxyz"}
    assert m.node_id("r", "목표", taken) not in taken
    assert m.key(" ＡＢＣ-1! ") == "abc1" and m.key("환율 (USD)") == "환율usd"


def test_ids_survive_a_removed_sibling():
    full = m.parse("- 루트\n  - 가\n  - 나\n  - 다\n")[0]
    less = m.parse("- 루트\n  - 가\n  - 다\n")[0]
    ids = {c["label"]: c["id"] for c in full["root"]["children"]}
    assert {c["label"]: c["id"] for c in less["root"]["children"]} == {"가": ids["가"], "다": ids["다"]}
    assert m.parse("- 루트\n  - 가\n  - 나\n  - 다\n")[0] == full


def test_clean_is_idempotent_and_exact_about_caps():
    for tree in trees():
        assert m.clean(tree) == (tree, [])
    wide = {"label": "r", "children": [{"label": f"c{i}", "children": [f"x{j}" for j in range(3)]} for i in range(70)]}
    tree, notes = m.clean(wide)
    assert len(tree["root"]["children"]) == 60 and [n["code"] for n in notes] == ["too_wide"]
    assert notes[0]["text"] == "한 가지 아래 60개를 넘는 10개를 뺐습니다."
    assert m.count(tree) == 1 + 60 + 180


def test_tests_of_the_design_that_name_the_exact_survivors():
    deep = "- 0\n" + "".join("  " * d + f"- {d}\n" for d in range(1, 10))
    tree, notes = m.parse(deep)
    assert m.count(tree) == 7 and [n["code"] for n in notes] == ["too_deep"]
    assert notes[0]["text"] == "6단계보다 깊은 가지 3개를 뺐습니다."
    lines = ["- 큰"] + [f"  - b{b}\n" + "".join(f"    - l{b}_{k}\n" for k in range(40)).rstrip("\n") for b in range(14)]
    tree, notes = m.parse("\n".join(lines))
    assert m.count(tree) == 500 and [n["code"] for n in notes] == ["too_many"]
    survivors = [c["label"] for c in tree["root"]["children"]]
    assert survivors == [f"b{b}" for b in range(14)]
    assert [len(c["children"]) for c in tree["root"]["children"]] == [40] * 12 + [5, 0]


def test_fences_leave_every_other_byte_alone():
    body = ("# 제목\n\n```mindmap\n제목: 가\n- 가\n  - 나\n```\n\n본문\n\n~~~mindmap\n- 둘\n~~~\n\n"
            "```markdown\n```mindmap\n- 안\n```\n```\n\n- 목록\n  ```mindmap\n  - 목록 안\n  ```\n\n> ```mindmap\n> - 인용 안\n> ```\n\n"
            "````mindmap\n- 네 개\n```\n- 아직 안\n````\n끝\n")
    found = m.fences(body)
    assert [s for _, _, s in found] == ["제목: 가\n- 가\n  - 나\n", "- 둘\n", "- 네 개\n```\n- 아직 안\n"]
    new = m.replace_fence(body, 1, "- 바뀜\n  - 하위\n")
    assert new.replace("- 바뀜\n  - 하위\n", "- 둘\n") == body
    assert m.fences(new)[1][2] == "- 바뀜\n  - 하위\n"
    again = m.replace_fence(body, 0, "- 하나")   # a missing line end is added
    assert again.replace("- 하나\n", "제목: 가\n- 가\n  - 나\n") == body
    for n in (-1, 3, 99):
        with pytest.raises(LookupError):
            m.replace_fence(body, n, "x")
    assert m.fences("```mindmap\n- 열림") == [(11, 15, "- 열림")]
    assert m.fences("a\r\n```mindmap\r\n- x\r\n```\r\n")[0][2] == "- x\r\n"
    assert m.fences("") == [] and m.fences("```python\n- x\n```") == []


def test_has_map():
    assert m.has_map("# a\n\n```mindmap\n- x\n```\n".encode()) and m.has_map("~~~mindmap \r\n- x".encode())
    assert not m.has_map("```mindmaps\n".encode()) and not m.has_map("  ```mindmap\n".encode())
    assert not m.has_map("본문 ```mindmap".encode())


def test_unindexed_leaves_one_line_per_map_and_no_label():
    text = "# 노트\n\n본문 앞\n\n```mindmap\n제목: 영업 계획\n- 비밀 가지\n  - 하위 가지\n```\n\n뒤\n\n```mindmap\n- 둘째 뿌리\n```\n끝\n"
    out = m.unindexed(text)
    assert out == "# 노트\n\n본문 앞\n\n마인드맵: 영업 계획\n\n뒤\n\n마인드맵: 둘째 뿌리\n끝\n"
    assert "비밀" not in out and "하위" not in out
    assert m.unindexed("그냥 글\n") == "그냥 글\n"
    assert m.unindexed("```mindmap\n%%\n```\n") == "마인드맵: 마인드맵\n"
    assert m.unindexed("```python\nmindmap\n```\n") == "```python\nmindmap\n```\n"
