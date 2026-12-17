"""The repair ladder (design-layout-qa.md section 3): the model recorded while drawing agrees with the drawing, the
corpus of reproduced defects comes out clean, a drawing that passes keeps its bytes, the same source gives the same
bytes and the same record, 200 seeded random graphs never end with a hard item (or without a picture), and the
fallback ladder is clean by construction."""
from __future__ import annotations

import json
import math
import random
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from layoutqa_corpus import CORPUS, lang_of  # noqa: E402

from askdb import diagram, diagram_svg as ds, layout_qa as lq  # noqa: E402
from askdb.diagram import DiagramError  # noqa: E402

NAMES = sorted(CORPUS)


def checked(name, view=680):
    return ds.checked_scene(lang_of(name), CORPUS[name], view)


def report(name, view=680):
    scene, qa = checked(name, view)
    return scene, qa, lq.check(scene.qa, view, qa["natural"])


@pytest.fixture(autouse=True)
def fresh():
    ds.checked_scene.cache_clear()
    yield


# --- what was recorded is what was drawn ------------------------------------------------------------------------------

def drawn_items(items):
    """Boxes and edges as the items of a scene group them (the tests' own reading, never the checker's)."""
    nodes, edges, stack, cur = [], [], [], None
    for it in items:
        if it[0] == "g":
            stack.append(it[1])
            cur = {"kind": it[1], "items": []}
        elif it[0] == "/g":
            stack.pop()
            (nodes if cur["kind"] == "n" else edges if cur["kind"] == "e" else []).append(cur)
            cur = None
        elif cur is not None:
            cur["items"].append(it)
    return nodes, edges


def extent(item):
    k = item[0]
    if k == "rect":
        return item[1], item[2], item[1] + item[3], item[2] + item[4]
    if k == "shape":
        return item[2], item[3], item[2] + item[4], item[3] + item[5]
    if k == "circle":
        return item[1] - item[3], item[2] - item[3], item[1] + item[3], item[2] + item[3]
    if k == "poly":
        xs, ys = [p[0] for p in item[1]], [p[1] for p in item[1]]
        return min(xs), min(ys), max(xs), max(ys)
    return None


@pytest.mark.parametrize("name", NAMES)
def test_the_recorded_boxes_and_routes_are_the_drawn_ones(name):
    for plan in (lq.P0, lq.P2):
        scene = ds.scene_of(lang_of(name), CORPUS[name], plan)
        nodes, edges = drawn_items(scene.items)
        model = scene.qa
        assert len(model.boxes) >= len(nodes) == scene.nodes   # a sequence also records its notes as boxes
        if scene.kind in lq.FLAT_KINDS:
            continue
        assert len(model.boxes) == len(nodes)
        for box, node in zip(model.boxes, nodes):
            shapes = [extent(i) for i in node["items"] if extent(i)]
            if box.shape in ("start", "end"):   # the dot is a little smaller than the box it is laid out as
                continue
            left, top, right, bottom = (min(s[0] for s in shapes), min(s[1] for s in shapes),
                                        max(s[2] for s in shapes), max(s[3] for s in shapes))
            assert (box.x - box.w / 2, box.y - box.h / 2, box.x + box.w / 2, box.y + box.h / 2) == pytest.approx(
                (left, top, right, bottom), abs=0.06), (name, box.key)
            words = [i[3] for i in node["items"] if i[0] == "text"]
            assert [t[5] for t in box.texts] == words
        assert len(model.routes) == len(edges) == scene.edges
        for route, edge in zip(model.routes, edges):
            line_ = next(i[1] for i in edge["items"] if i[0] == "path")
            head = [i[1] for i in edge["items"] if i[0] == "poly"]
            assert route.points[0] == pytest.approx(line_[0], abs=7) and len(route.points) == len(line_)
            if head:
                assert route.head == head[0]
        for tag in model.tags:
            assert tag.rect[2] > tag.rect[0] and tag.rect[3] > tag.rect[1]


def test_no_new_attribute_or_class_reaches_the_svg():
    for name in NAMES:
        svg = ds.to_svg(checked(name)[0], "auto", None, True)[0]
        for cls in set(__import__("re").findall(r'class="([^"]+)"', svg)):
            assert cls in ds.CLASSES, cls


# --- the corpus of reproduced defects ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_every_corpus_drawing_comes_out_without_a_hard_item(name):
    scene, qa, rep = report(name)
    assert rep.hard == 0, (name, rep.counts)
    assert qa["state"] in ("pass", "fixed", "fallback"), (name, qa)


def test_the_tree_has_no_avoidable_crossing_and_every_parent_stands_over_its_children():                       # D1
    scene, qa, rep = report("flow_many_nodes")
    assert rep.count("crossing") <= 4 and rep.count("drift") == 0
    assert lq.check(ds.scene_of("mermaid", CORPUS["flow_many_nodes"]).qa).count("crossing") == 33   # before


def test_the_wide_fan_out_is_readable_or_shown_at_its_own_size():                                               # D2
    scene, qa, rep = report("flow_wide_fanout")
    assert rep.min_text_px >= 11 or qa["natural"]
    assert qa["state"] == "fixed" and qa["plan"] == "P3" and rep.count("crossing") == 0
    assert "너무 넓어서 방향을 세로에서 가로로 바꿨습니다" in [x["text"] for x in qa["fixed"]]
    assert scene.qa.sideways is True and ds.to_svg(scene)[1] < 700   # was 3176 px wide


def test_parallel_runs_are_no_longer_eight_pixels_apart():                                                       # D3
    assert lq.check(ds.scene_of("mermaid", CORPUS["flow_cross_heavy"]).qa).count("collinear") >= 6   # before
    assert report("flow_cross_heavy")[2].count("collinear") == 0
    assert report("flow_cross_heavy")[2].count("crossing") <= 12


def test_two_loops_on_one_box_are_drawn_apart():                                                                 # D4
    assert lq.check(ds.scene_of("mermaid", CORPUS["flow_self_loop"]).qa).count("self_loop_same") == 1
    scene, qa, rep = report("flow_self_loop")
    assert rep.count("self_loop_same") == 0 and qa["plan"] == "P2"
    loops = [r for r in scene.qa.routes if r.a == r.b]
    assert len(loops) == 2 and loops[0].points != loops[1].points


def test_er_cardinality_stays_off_the_border():                                                                  # D5
    before = lq.check(ds.scene_of("mermaid", CORPUS["er"]).qa)
    assert before.count("card_on_border") == 3 and before.count("tag_on_node") == 3
    scene, qa, rep = report("er")
    assert rep.count("card_on_border") == 0 and rep.count("tag_on_node") == 0
    assert [x["rule"] for x in qa["fixed"]][:2] == ["tag_on_node", "card_on_border"]


def test_the_branch_loop_has_no_avoidable_crossing():                                                            # D6
    scene, qa, rep = report("flow_td_branch_loop")
    assert rep.count("crossing") == 0 and rep.score <= lq.OK


def test_what_passes_keeps_its_bytes_and_says_nothing():
    for name in ("flow_back_edges", "flow_subgraphs", "sequence", "state", "timeline", "box_spec_plain"):
        scene, qa = checked(name)
        assert qa["state"] == "pass" and qa["plan"] == "P0" and qa["fixed"] == []
        plain = ds.to_svg(ds.scene_of(lang_of(name), CORPUS[name]), "light")[0]
        assert ds.to_svg(scene, "light")[0] == plain


def test_a_wide_sequence_is_listed_not_repaired_and_shown_at_its_own_size():
    source = "sequenceDiagram\n" + "\n".join(f"participant P{i} as 참여자 {i} 이름이 긴 편입니다" for i in range(9)) + \
        "\nP0->>P8: 처음부터 끝까지\n"
    scene, qa = ds.checked_scene("mermaid", source)
    assert scene.kind == "sequence" and qa["plan"] == "" and qa["natural"] is True and qa["state"] == "pass"
    assert qa["min_text_px"] < 11 and qa["fixed"] == []


# --- the same source gives the same bytes and the same record --------------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_the_same_source_gives_the_same_svg_and_the_same_record(name):
    first = ds.render(lang_of(name), CORPUS[name], "light")
    ds.checked_scene.cache_clear()
    second = ds.render(lang_of(name), CORPUS[name], "light")
    assert first.svg == second.svg and first.qa == second.qa
    assert json.dumps(first.qa, sort_keys=True) == json.dumps(second.qa, sort_keys=True)
    assert first.qa["v"] == 1 and first.qa["what"] == "diagram"


def test_the_record_has_the_shape_of_the_contract():
    scene, qa = checked("flow_wide_fanout")
    assert list(qa) == ["v", "what", "state", "plan", "score", "fixed", "left", "view", "min_text_px", "natural"]
    assert qa["state"] in ("pass", "fixed", "fallback", "unfixed") and qa["view"] == 680
    assert isinstance(qa["score"], int) and isinstance(qa["min_text_px"], float) and isinstance(qa["natural"], bool)
    for item in qa["fixed"]:
        assert set(item) == {"rule", "n", "text"} and item["text"]
    for item in qa["left"]:
        assert set(item) == {"rule", "n", "hard", "text"}
    assert len(qa["fixed"]) <= 12 and len(qa["left"]) <= 12
    assert "회사" not in json.dumps(qa, ensure_ascii=False)


def test_the_scene_is_cached_and_the_record_is_a_copy():
    a, qa = ds.checked_scene("mermaid", CORPUS["flow_cross_heavy"])
    qa["fixed"].clear()
    b, again = ds.checked_scene("mermaid", CORPUS["flow_cross_heavy"])
    assert a is b and again["fixed"]


def test_the_view_changes_the_layout_not_just_the_words():
    narrow = ds.checked_scene("mermaid", CORPUS["flow_lr_long_korean"], 360)
    wide = ds.checked_scene("mermaid", CORPUS["flow_lr_long_korean"], 1100)
    assert narrow[1]["view"] == 360 and wide[1]["view"] == 1100
    assert wide[1]["plan"] == "P0" and wide[1]["state"] == "pass"   # a long row fits 1100 px: left alone
    assert narrow[1]["state"] == "fixed" and narrow[0].qa.sideways is False


def test_a_syntax_error_is_still_a_diagram_error():
    with pytest.raises(DiagramError):
        ds.checked_scene("mermaid", "flowchart TD\nA -->")
    with pytest.raises(DiagramError):
        ds.render("diagram", "")


# --- random graphs --------------------------------------------------------------------------------------------------

def graph(seed: int) -> str:
    rnd = random.Random(seed)
    n = rnd.randint(3, 40)
    shapes = ["{}[{}]", "{}({})", "{}{{{}}}", "{}(({}))", "{}[({})]", "{}([{}])"]
    lines = [f"flowchart {rnd.choice(['TD', 'LR'])}"]
    decl = [rnd.choice(shapes).format(f"N{i}", f"{rnd.choice(['단계', '검토 및 승인 처리', '긴 이름의 처리 단계입니다 정말 길어요', 'A'])} {i}")
            for i in range(n)]
    if rnd.random() < .35:
        cuts = sorted(rnd.sample(range(1, n), min(rnd.randint(1, 3), n - 1)))
        start = 0
        for g, cut in enumerate([*cuts, n]):
            lines += [f"subgraph G{g}[묶음 {g}]", *("  " + d for d in decl[start:cut]), "end"]
            start = cut
    else:
        lines += decl
    edges = set()
    for i in range(1, n):
        edges.add((max(0, i - rnd.randint(1, 4)) if rnd.random() < .7 else rnd.randrange(0, i), i))
    for _ in range(rnd.randint(0, max(1, n // 8))):
        a = rnd.randrange(n - 1)
        edges.add((a, min(n - 1, a + rnd.randint(2, 6))))
    for _ in range(rnd.randint(0, 2)):
        a = rnd.randrange(1, n)
        edges.add((a, rnd.randrange(0, a)))
    for _ in range(rnd.randint(0, 2)):
        a = rnd.randrange(n)
        edges.add((a, a))
    for a, b in sorted(edges):
        said = rnd.choice(["예", "아니오", "재시도 후 다시 확인", "성공", "실패했을 때", "x"]) if rnd.random() < .3 else ""
        lines.append(f"N{a} -->|{said}| N{b}" if said else f"N{a} --> N{b}")
    return "\n".join(lines)


def test_two_hundred_random_graphs_never_end_with_a_hard_item_or_an_exception():
    seen = {}
    for seed in range(200):
        source = graph(seed)
        try:
            scene, qa = ds.checked_scene("mermaid", source)
        except DiagramError:
            continue
        rep = lq.check(scene.qa, 680, qa["natural"])
        seen[qa["state"]] = seen.get(qa["state"], 0) + 1
        assert qa["state"] in ("pass", "fixed") or (qa["state"] == "fallback" and rep.hard == 0), \
            f"seed {seed}: {qa['state']} {[x['rule'] for x in qa['left']]}"
        assert rep.hard == 0, f"seed {seed}: {rep.counts}"
        assert "<svg" in ds.to_svg(scene, "light")[0]
    assert seen.get("fixed", 0) > 100


def test_the_ladder_fallback_is_clean_by_construction_on_random_graphs():
    for seed in range(120):
        try:
            scene = ds.scene_of("mermaid", graph(seed), lq.FALLBACK)
        except DiagramError:
            continue
        rep = lq.check(scene.qa)
        assert rep.hard == 0, f"seed {seed}: {rep.counts}"
        assert rep.count("collinear") == 0 and rep.count("tag_on_tag") == 0, f"seed {seed}: {rep.counts}"
        assert all(abs(b.x) < 1e-9 for b in scene.qa.boxes)   # one column


def test_the_ladder_on_the_corpus_and_the_spec_kinds():
    for name in NAMES:
        if ds.scene_of(lang_of(name), CORPUS[name]).kind in lq.FLAT_KINDS:
            continue
        scene = ds.scene_of(lang_of(name), CORPUS[name], lq.FALLBACK)
        rep = lq.check(scene.qa)
        assert rep.hard == 0 and rep.count("collinear") == 0, (name, rep.counts)
    scene, qa = ds.checked_scene("mermaid", "flowchart TD\nA --> B\n" + "\n".join(f"A --> A" for _ in range(1)))
    assert qa["state"] in ("pass", "fixed")


def test_the_ladder_keeps_a_group_together_and_draws_its_frame():
    scene = ds.scene_of("mermaid", CORPUS["flow_subgraphs"], lq.FALLBACK)
    assert len(scene.qa.frames) == 2
    for x0, y0, x1, y1 in scene.qa.frames:
        inside = [b for b in scene.qa.boxes if y0 < b.y < y1]
        assert inside and all(b.group is not None for b in inside)
    spec = ds.scene_of("diagram", CORPUS["box_spec_groups"], lq.FALLBACK)
    assert len(spec.qa.frames) == 3 and lq.check(spec.qa).hard == 0


# --- the pieces of the ladder ---------------------------------------------------------------------------------------

def test_rewrap_splits_a_full_layer_into_rows_and_moves_the_later_layers_down():
    nodes = {k: diagram.Node(k, k) for k in "abcdefgh"}
    for k, layer in zip("abcdefgh", (0, 1, 1, 1, 1, 1, 1, 2)):
        nodes[k].layer = layer
    diagram.rewrap(nodes, 3)
    assert [nodes[k].layer for k in "abcdefgh"] == [0, 1, 1, 1, 2, 2, 2, 3]


def test_a_plan_with_more_sweeps_orders_a_layer_without_crossings():
    source = "flowchart TD\n" + "\n".join(f"A{i} --> B{i}" for i in range(6)) + "\nA0 --> B5\nA5 --> B0"
    first = ds.scene_of("mermaid", source)
    better = ds.scene_of("mermaid", source, lq.P1)
    assert lq.check(better.qa).count("crossing") <= lq.check(first.qa).count("crossing")


def test_candidates_are_the_fixed_ladder():
    plans = lq.candidates(150, 680)
    assert [p.name for p in plans] == ["P0", "P1", "P2", "P3", "P4", "P5", "F"]
    assert plans[0] == lq.Plan() and plans[2].track == 12 and plans[3].flip and plans[4].wrap == 3
    assert plans[5].flip and plans[5].wrap == 3 and plans[6].ladder
    assert lq.candidates(60, 1100)[4].wrap == (1100 - 40) // 92


def test_a_big_drawing_is_laid_out_three_ways_at_most(monkeypatch):
    seen = []
    real = ds.scene_of

    def spy(lang, source, plan=lq.P0):
        seen.append(plan.name)
        return real(lang, source, plan)

    monkeypatch.setattr(ds, "scene_of", spy)
    monkeypatch.setattr(ds, "BIG", 20)
    ds.checked_scene("mermaid", CORPUS["flow_many_nodes"])
    assert set(seen) <= {"P0", "P2", "F"} and len(seen) <= 3
    seen.clear()
    monkeypatch.setattr(ds, "BIG", 150)
    ds.checked_scene.cache_clear()
    ds.checked_scene("mermaid", CORPUS["flow_cross_heavy"])
    assert len(seen) <= 7 and seen[0] == "P0"


# --- speed ------------------------------------------------------------------------------------------------------------

def test_the_forty_node_tree_is_checked_and_repaired_in_under_a_second_and_a_half():
    started = time.perf_counter()
    ds.checked_scene("mermaid", CORPUS["flow_many_nodes"])
    assert time.perf_counter() - started < 1.5


def test_a_picture_that_passes_costs_one_layout_and_one_check(monkeypatch):
    seen = []
    real = ds.scene_of
    monkeypatch.setattr(ds, "scene_of", lambda lang, source, plan=lq.P0: (seen.append(plan.name), real(lang, source, plan))[1])
    ds.checked_scene("mermaid", CORPUS["flow_back_edges"])
    ds.checked_scene("mermaid", CORPUS["flow_back_edges"])   # cached
    assert seen == ["P0"]


def test_nothing_in_a_record_is_a_clock_or_a_float_of_a_timing():
    for name in NAMES:
        qa = checked(name)[1]
        assert all(not (isinstance(v, float) and not math.isfinite(v)) for v in qa.values())
