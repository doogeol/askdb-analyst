"""Mind map layout in Python (design mindmap §7): the quality gate L1-L8 and L10 on hand cases and on random maps."""
import json
import math
import random
import time
from pathlib import Path

import pytest

from askdb import diagram_svg, mindmap as m, mindmap_svg as v, svg

CASES = json.loads((Path(__file__).parent / "mindmap_layout_cases.json").read_text(encoding="utf-8"))


# --- the gate: written against the output and the tree, not against the layout's own steps --------------------

def numbers(value):
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from numbers(item)
    elif isinstance(value, list):
        for item in value:
            yield from numbers(item)


def weights_of(tree):
    out = {}
    for node, _, _ in reversed(list(m.walk(tree))):
        out[node["id"]] = 1 + sum(out[c["id"]] for c in node["children"])
    return out


def check(out: dict, tree: dict) -> None:
    nodes = {n["id"]: n for n in out["nodes"]}
    boxes = out["nodes"]
    mid = {n["id"]: n for n in boxes}
    # L2
    assert all(math.isfinite(x) and x * 2 == int(x * 2) for x in numbers(out)), "finite, multiples of 0.5"
    for n in boxes:
        assert n["x"] >= v.MARGIN - 0.5 and n["y"] >= v.MARGIN - 0.5
        assert n["x"] + n["w"] <= out["width"] - v.MARGIN + 0.5 and n["y"] + n["h"] <= out["height"] - v.MARGIN + 0.5
    # L1
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            apart = (a["x"] - 2 >= b["x"] + b["w"] + 2 or b["x"] - 2 >= a["x"] + a["w"] + 2
                     or a["y"] - 2 >= b["y"] + b["h"] + 2 or b["y"] - 2 >= a["y"] + a["h"] + 2)
            assert apart, (a["id"], b["id"])
    # L3, L4
    for link in out["links"]:
        p, c = mid[link["from"]], mid[link["to"]]
        if c["side"] == "left":
            assert (link["x1"], link["x2"]) == (p["x"], c["x"] + c["w"])
        else:
            assert (link["x1"], link["x2"]) == (p["x"] + p["w"], c["x"])
        assert (link["y1"], link["y2"]) == (p["cy"], c["cy"])
        assert min(link["x1"], link["x2"]) < link["mx"] < max(link["x1"], link["x2"]) and link["mx"] == (link["x1"] + link["x2"]) / 2
        for k in range(16):
            t = k / 15
            a_, b_, c_, d_ = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
            x = (a_ + 0) * link["x1"] + (b_ + c_) * link["mx"] + d_ * link["x2"]
            y = (a_ + b_) * link["y1"] + (c_ + d_) * link["y2"]
            for other in boxes:
                if other["id"] in (link["from"], link["to"]):
                    continue
                inside = other["x"] < x < other["x"] + other["w"] and other["y"] < y < other["y"] + other["h"]
                assert not inside, ("link through a box", link, other["id"])
    # L5
    kids: dict = {}
    for link in out["links"]:
        kids.setdefault(link["from"], []).append(link["to"])
    for parent, children in kids.items():
        for side in ("right", "left"):   # a root with two sides: each side runs from the top in the tree's order
            order = [mid[c]["cy"] for c in children if mid[c]["side"] == side]
            assert order == sorted(order) and len(set(order)) == len(order)
        every = [mid[c]["cy"] for c in children]
        assert min(every) <= mid[parent]["cy"] <= max(every)
    # L6
    labels = {n["id"]: n["label"] for n, _, _ in m.walk(tree)}
    for n in boxes:
        spec = v.ROOT if n["side"] == "root" else v.NODE
        assert 1 <= len(n["lines"]) <= spec["lines"]
        for line in n["lines"]:
            assert 1.06 * v.width(line, spec["size"]) + 2 * spec["pad_x"] <= n["w"]
        label = labels.get(n["id"], n["lines"][0])
        if not n["more"]:
            whole = v.wrap(label, spec["wrap"], spec["size"], 99)[0]
            assert n["truncated"] == (len(whole) > spec["lines"]), n
            if not n["truncated"]:
                assert "".join(n["lines"]).replace(" ", "") == label.replace(" ", "")
            else:
                assert n["lines"][-1].endswith("…")
    # L7
    root = mid["r"]
    right, left = [n for n in boxes if n["side"] == "right"], [n for n in boxes if n["side"] == "left"]
    assert all(n["x"] >= root["x"] + root["w"] + v.H_GAP for n in right)
    assert all(n["x"] + n["w"] <= root["x"] - v.H_GAP for n in left)
    weights = weights_of(tree)
    tops = [mid[c] for c in kids.get("r", [])]
    if left:
        side = lambda s: sum(weights.get(n["id"], 1) for n in tops if n["side"] == s)
        biggest = max(weights.get(n["id"], 1) for n in tops)
        assert abs(side("right") - side("left")) <= biggest
    assert nodes["r"]["depth"] == 0 and all(n["branch"] >= -1 for n in boxes)


def laid(case):
    return v.layout(case["tree"], case["open"], case["all"], case["mode"])


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_hand_cases(case):
    out = laid(case)
    check(out, case["tree"])
    assert out == case["layout"], "the corpus holds what Python gives"
    assert json.dumps(laid(case)) == json.dumps(out)   # L8


def test_numbers_worked_out_by_hand():
    one = v.layout(m.clean({"label": "마인드맵"})[0])
    assert one == {"width": 132, "height": 74, "links": [], "nodes": [
        {"id": "r", "x": 16, "y": 16, "w": 100, "h": 42, "cy": 37, "lines": ["마인드맵"], "truncated": False, "side": "root",
         "depth": 0, "branch": -1, "more": False, "hidden": 0}]}
    two = v.layout(m.clean({"label": "A", "children": ["B"]})[0])
    root, child = two["nodes"]
    assert (two["width"], two["height"]) == (184, 74)
    assert (root["x"], root["y"], root["w"], root["h"], root["cy"]) == (16, 16, 48, 42, 37)
    assert (child["x"], child["y"], child["w"], child["h"], child["cy"]) == (120, 20, 48, 34, 37)
    assert two["links"] == [{"from": "r", "to": child["id"], "x1": 64, "y1": 37, "x2": 120, "y2": 37, "mx": 92}]


def test_measure_and_wrap():
    assert v.width("가나", 14) == 28 and v.width("AB", 10) == 10 * 1.36 and v.width("ab 가", 10) == 10 * (0.56 * 3 + 1)
    for cp, wide in ((0xAC00, True), (0xD7A3, True), (0xD7A4, False), (0x4E00, True), (0x1F600, True), (0x41, False), (0x2026, False)):
        assert v.wide(cp) is wide, hex(cp)
    assert v.em(0x41) == 0.68 and v.em(0x61) == 0.56 and v.em(0xAC00) == 1.0 and v.em(0x5A) == 0.68
    assert v.wrap("hello world", 200, 14, 3) == (["hello world"], False)
    assert v.wrap("가나다라", 24, 14, 3) == (["가", "나", "다…"], True)
    assert v.wrap("aaa bbb ccc", 30, 10, 3) == (["aaa", "bbb", "ccc"], False)
    assert v.wrap("x" * 40, 30, 10, 3) == (["xxxxx", "xxxxx", "xxxx…"], True)   # a word longer than a line is broken
    assert v.wrap("가 나 다 라 마", 30, 14, 2) == (["가", "나…"], True)
    assert v.wrap("가 나 다", 14, 14, 3) == (["가", "나", "다"], False)
    assert v.half(0.25) == 0.5 and v.half(0.75) == 1.0 and v.half(2.5) == 2.5 and v.half(-0.25) == 0 and v.half(-1.25) == -1.0
    assert v.ceil4(0) == 0 and v.ceil4(0.1) == 4 and v.ceil4(8) == 8 and v.ceil4(8.01) == 12


def test_visible_rules():
    def tree(n_children, folded=False):
        return m.clean({"label": "R", "children": [{"label": f"c{i}", "folded": folded and i == 0,
                                                    "children": [f"g{i}"]} for i in range(n_children)]})[0]
    t = tree(12)
    assert [c["label"] for c in v.visible(t)["children"]] == [f"c{i}" for i in range(12)]   # 12 are shown
    t = tree(13)
    shown = v.visible(t, {n["id"] for n, _, _ in m.walk(t)})["children"]
    assert len(shown) == 12 and shown[-1] == {"id": "r:more", "label": "더 보기 (2개)", "more": True, "hidden": 0, "weight": 1,
                                              "depth": 1, "children": []}
    assert len(v.visible(t, {"r"}, {"r"})["children"]) == 13 and len(v.visible(t, "all")["children"]) == 13
    # the default open rule: 60 nodes all open, 61 only to depth 2, a folded mark closes
    sixty = m.clean({"label": "R", "children": [{"label": f"c{i}", "children": ["x", "y"]} for i in range(19)] + ["z", "w"]})[0]
    assert m.count(sixty) == 60 and all(not n["hidden"] for n in flat(v.visible(sixty)))
    over = m.clean({"label": "R", "children": [{"label": f"c{i}", "children": [{"label": "x", "children": ["y"]}]} for i in range(21)]})[0]
    assert m.count(over) == 64
    deep = [n for n in flat(v.visible(over, None, {"r"})) if n["label"] == "x"]
    assert len(deep) == 21 and all(n["hidden"] == 1 and not n["children"] for n in deep)
    folded = tree(3, folded=True)
    first = v.visible(folded)["children"][0]
    assert first["hidden"] == 1 and first["children"] == []
    assert v.visible(folded, set())["hidden"] == 3 and v.visible(folded, set())["children"] == []


def flat(view):
    yield view
    for child in view["children"]:
        yield from flat(child)


def random_tree(rng: random.Random, size: int, depth: int) -> dict:
    nodes = [{"label": "뿌리", "children": []}]
    levels = [[nodes[0]]]
    pools = ["가", "나 다", "긴 이름의 가지", "Alpha beta", "WIDE WORD", "x" * 30, "한국어와 English 섞음 아주 길게 늘어서", "🙂"]
    for k in range(size - 1):
        d = rng.randint(1, depth)
        while d > 1 and not levels[d - 1:d]:
            d -= 1
        parent = rng.choice(levels[d - 1]) if len(levels) >= d else rng.choice(levels[-1])
        node = {"label": f"{rng.choice(pools)} {k}", "children": []}
        parent["children"].append(node)
        if len(levels) <= d:
            levels.append([])
        levels[d].append(node)
    return m.clean({"title": "t", "root": nodes[0]})[0]


def test_five_hundred_random_trees():
    rng = random.Random(2026)
    for case in range(500):
        tree = random_tree(rng, rng.choice([1, 2, 3, 5, 8, 15, 30, 60, 120, 500]) if case % 7 == 0 else rng.randint(1, 60), rng.randint(1, 6))
        ids = [n["id"] for n, _, _ in m.walk(tree)]
        open_ = None if rng.random() < 0.3 else {i for i in ids if rng.random() < 0.7}
        all_ = None if rng.random() < 0.7 else {i for i in ids if rng.random() < 0.3}
        mode = rng.choice(["auto", "right", "both"])
        out = v.layout(tree, open_, all_, mode)
        check(out, tree)
        assert json.dumps(v.layout(tree, open_, all_, mode)) == json.dumps(out)


def test_folding_never_changes_the_side_of_a_branch():
    rng = random.Random(5)
    for _ in range(40):
        tree = random_tree(rng, rng.randint(20, 120), 4)
        everything = {n["id"] for n, _, _ in m.walk(tree)}
        sides = {n["id"]: n["side"] for n in v.layout(tree, everything, None, "both")["nodes"] if n["depth"] == 1 and not n["more"]}
        victim = rng.choice([n["id"] for n, _, d in m.walk(tree) if d >= 1])
        for open_ in (everything - {victim}, {"r"} | {c["id"] for c in tree["root"]["children"]}):
            again = {n["id"]: n["side"] for n in v.layout(tree, open_, None, "both")["nodes"] if n["depth"] == 1 and not n["more"]}
            assert again == {k: sides[k] for k in again}


def test_five_hundred_nodes_in_under_a_second():
    tree = random_tree(random.Random(1), 600, 6)
    assert m.count(tree) == 500
    start = time.perf_counter()
    out = v.layout(tree, "all")
    assert time.perf_counter() - start < 1.0 and len(out["nodes"]) == 500
    check(out, tree)


def test_the_picture_is_safe_in_both_themes_and_has_a_group_per_node():
    for case in CASES[:12] + CASES[-6:]:
        drawn = v.scene(case["tree"], "all")
        out = laid({**case, "open": "all", "all": None})
        for theme in ("light", "dark"):
            text, w, h = diagram_svg.to_svg(drawn, theme)
            assert svg.safe(text) and w > 0 and h > 0
            assert text.count('<g class="dg-n">') == len(out["nodes"]) and text.count('<g class="dg-e">') == len(out["links"])
        assert drawn.kind == "mindmap" and drawn.desc.startswith("마인드맵: ")
    named = v.scene(m.clean({"title": "영업 계획", "label": "영업 계획", "children": ["가"]})[0])
    assert 'aria-label="영업 계획"' in diagram_svg.to_svg(named)[0]
    assert diagram_svg.KINDS["mindmap"] == "마인드맵"
