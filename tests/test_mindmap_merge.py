"""Mind map: 다시 만들기 merges the regenerated map into the saved one, and 이 노드 더 자세히 grafts (design mindmap §8.2, §9.3)."""
import copy
import random

import pytest

from askdb import mindmap as m


def tree(text: str) -> dict:
    return m.parse(text)[0]


def labels(t):
    return [n["label"] for n, _, _ in m.walk(t)]


def by(t, label):
    return next(n for n, _, _ in m.walk(t) if n["label"] == label)


OLD = """제목: 계획
- 계획
  - 목표 ^g1
    - 매출 ^g2
    - 비용 ^g3
  - 위험 ^k1
    - 환율 ^k2
  - 일정 ^s1
"""


def test_an_edited_label_survives_and_an_unedited_one_is_updated():
    old = tree(OLD.replace("- 목표 ^g1", "- 우리 목표 ^g1!").replace("- 위험 ^k1", "- 위험 ^k1"))
    new = tree("""- 계획
  - 목표 ^g1
    > 새 설명
    @ 노트/a.md
  - 위험 요인 ^k1
    - 환율 ^k2
""")
    out, counts = m.merge(old, new)
    assert by(out, "우리 목표")["summary"] == "" and by(out, "우리 목표")["sources"] == [{"kind": "page", "path": "노트/a.md"}]
    assert by(out, "우리 목표")["edited"] is True   # the person's words and mark stay; sources are united
    assert "위험 요인" in labels(out) and "위험" not in labels(out)
    assert counts == {"kept": 1, "updated": 1, "added": 0, "removed": 3}   # 매출, 비용, 일정 go; 환율 is the same
    assert labels(out) == ["계획", "우리 목표", "위험 요인", "환율"]


def test_counts_of_the_basic_case():
    old = tree(OLD)
    new = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^g2\n    - 이익 ^n9\n  - 위험 ^k1\n    - 환율 ^k2\n    - 금리 ^n8\n")
    out, counts = m.merge(old, new)
    assert labels(out) == ["계획", "목표", "매출", "이익", "위험", "환율", "금리"]
    assert counts == {"kept": 0, "updated": 0, "added": 2, "removed": 2}
    assert [n["label"] for n in out["root"]["children"][0]["children"]] == ["매출", "이익"]
    assert m.clean(out)[0] == out


def test_a_branch_moved_by_the_person_is_matched_by_name_and_stays():
    old = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^g2!\n  - 위험 ^k1\n")
    moved = copy.deepcopy(old)
    mover = moved["root"]["children"][0]["children"].pop()
    moved["root"]["children"][1]["children"].append(mover)   # 매출 now under 위험
    new = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^zz9\n  - 위험 ^k1\n")   # the model puts it under 목표 again
    out, counts = m.merge(moved, new)
    assert [c["label"] for c in out["root"]["children"][1]["children"]] == ["매출"]
    assert out["root"]["children"][0]["children"] == [] and counts["added"] == 0 and counts["kept"] == 1
    plain = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^g2\n  - 위험 ^k1\n")
    plain_moved = copy.deepcopy(plain)
    plain_moved["root"]["children"][1]["children"].append(plain_moved["root"]["children"][0]["children"].pop())
    out, counts = m.merge(plain_moved, new)   # rule a: the same id
    assert [c["label"] for c in out["root"]["children"][1]["children"]] == ["매출"] and counts["added"] == 0


def test_a_hand_added_node_stays_and_a_tombstone_does_not_come_back():
    old = tree("""제목: 계획
뺀 것: gone1
- 계획
  - 목표 ^g1
    - 내가 쓴 가지 ^u1!
  - 위험 ^k1
""")
    removed_id = m.node_id("r", "삭제한 것", set())
    old["removed"] = ["gone1", removed_id]
    new = tree("- 계획\n  - 목표 ^g1\n  - 위험 ^k1\n  - 삭제한 것 ^x1\n    - 하위 ^x2\n  - gone ^gone1\n  - 새 가지 ^n1\n")
    out, counts = m.merge(old, new)
    assert by(out, "내가 쓴 가지")["edited"] and "삭제한 것" not in labels(out) and "하위" not in labels(out) and "gone" not in labels(out)
    assert labels(out) == ["계획", "목표", "내가 쓴 가지", "위험", "새 가지"]
    assert counts == {"kept": 1, "updated": 0, "added": 1, "removed": 0} and out["removed"] == old["removed"]
    by_id = tree("- 계획\n  - 목표 ^g1\n")
    by_id["removed"] = ["tomb77"]
    assert "x" not in labels(m.merge(by_id, tree("- 계획\n  - x ^tomb77\n  - 목표 ^g1\n"))[0])


def test_new_branches_land_under_the_right_parent_in_order():
    old = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^g2\n  - 위험 ^k1\n")
    new = tree("- 계획\n  - 목표 ^g1\n    - 매출 ^g2\n    - 이익 ^a1\n      - 영업이익 ^a2\n    - 비용 ^a3\n  - 위험 ^k1\n    - 환율 ^a4\n  - 일정 ^a5\n")
    out, counts = m.merge(old, new)
    assert labels(out) == ["계획", "목표", "매출", "이익", "영업이익", "비용", "위험", "환율", "일정"] and counts["added"] == 5
    ids = [n["id"] for n, _, _ in m.walk(out)]
    assert len(set(ids)) == len(ids)


def test_a_gone_branch_goes_unless_a_person_edited_it_or_something_below_it():
    old = tree("- 계획\n  - 일정 ^s1\n    - 3월 ^s2!\n  - 비용 ^c1\n    - 인건비 ^c2\n  - 목표 ^g1\n  - 내 노트 ^u1!\n")
    out, counts = m.merge(old, tree("- 계획\n  - 목표 ^g1\n"))
    assert labels(out) == ["계획", "일정", "3월", "목표", "내 노트"]
    assert counts == {"kept": 2, "updated": 0, "added": 0, "removed": 2}


def test_replace_semantics_are_the_new_map_with_no_tombstones():
    new = tree("- 계획\n  - 새 ^n1\n")
    assert new["removed"] == []
    out, _ = m.merge(tree("- 계획\n  - 옛 ^o1!\n"), new)
    assert labels(out) == ["계획", "옛", "새"]   # the person's order wins, what the model made comes after; `replace` is the caller's `new` itself


def test_title_layout_and_from_are_the_old_ones():
    old = tree("제목: 옛 제목\n배치: 양쪽\n- 계획\n  - 가\n")
    new = tree("제목: 새 제목\n만든 곳: 위키\n배치: 오른쪽\n- 계획\n  - 가\n")
    out, _ = m.merge(old, new)
    assert (out["title"], out["layout"], out["from"]) == ("옛 제목", "both", {"type": "wiki"})
    old["from"] = {"type": "folder", "path": "노트"}
    assert m.merge(old, new)[0]["from"] == {"type": "folder", "path": "노트"}


def test_merging_a_map_with_itself_changes_nothing():
    for text in (OLD, OLD.replace("^g2", "^g2!+"), "- 하나\n"):
        t = tree(text)
        out, counts = m.merge(t, copy.deepcopy(t))
        assert out == t
        assert counts == {"kept": sum(n["edited"] for n, _, _ in m.walk(t)), "updated": 0, "added": 0, "removed": 0}


def random_map(rng: random.Random, names: list[str]) -> dict:
    pool = list(names)
    rng.shuffle(pool)

    def node(depth: int) -> dict:
        out = {"label": pool.pop() if pool else f"n{rng.random()}", "children": [], "edited": rng.random() < 0.2}
        if rng.random() < 0.4:
            out["summary"] = "설명 " + str(rng.randint(0, 9))
        if depth < 3:
            out["children"] = [node(depth + 1) for _ in range(rng.randint(0, 4)) if pool]
        return out

    return m.clean({"title": "t", "removed": [], "root": {"label": "뿌리", "children": [node(1) for _ in range(rng.randint(1, 4))]}})[0]


def test_random_pairs_keep_unique_ids_and_pass_clean_unchanged():
    rng = random.Random(11)
    names = [f"이름{i}" for i in range(40)]
    for _ in range(200):
        old, new = random_map(rng, names), random_map(rng, names)
        if rng.random() < 0.3:
            old["removed"] = [n["id"] for n, _, _ in m.walk(new)][:3]
        out, counts = m.merge(old, new)
        ids = [n["id"] for n, _, _ in m.walk(out)]
        assert len(set(ids)) == len(ids) and m.clean(out) == (out, [])
        assert all(v >= 0 for v in counts.values())
        edited = {n["label"] for n, _, _ in m.walk(old) if n["edited"]}
        assert edited <= set(labels(out)), "an edited branch stayed"


def test_graft_adds_marked_children_and_skips_what_exists_or_was_removed():
    old = tree("제목: 계획\n뺀 것: " + m.node_id("g1", "지운 것", set()) + "\n- 계획\n  - 목표 ^g1\n    - 매출 ^g2\n  - 위험 ^k1\n")
    kids = m.clean({"label": "목표", "children": [{"label": "매출", "children": ["중복"]}, "이익", {"label": "지운 것"},
                                                  {"label": "비용", "children": ["인건비", "재료비"]}]})[0]["root"]["children"]
    out, added = m.graft(old, "g1", kids)
    assert added == 4 and labels(out) == ["계획", "목표", "매출", "이익", "비용", "인건비", "재료비", "위험"]
    new = [n for n, _, _ in m.walk(out) if n["added"]]
    assert [n["label"] for n in new] == ["이익", "비용", "인건비", "재료비"] and not any(n["edited"] for n in new)
    ids = [n["id"] for n, _, _ in m.walk(out)]
    assert len(set(ids)) == len(ids) and by(out, "매출")["id"] == "g2"
    assert m.graft(old, "g1", [])[1] == 0
    with pytest.raises(LookupError):
        m.graft(old, "none", kids)
    assert old["root"]["children"][0]["children"] and len(old["root"]["children"][0]["children"]) == 1   # `old` is not changed
