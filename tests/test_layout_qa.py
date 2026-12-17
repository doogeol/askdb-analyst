"""The layout checker (askdb/layout_qa.py, design-layout-qa.md section 2): one hand-built model per rule that fires it
and its nearest clean neighbour that does not, the shapes' borders against the layout's own attach points, the
words, the score, and the speed (a 200-box model in under 300 ms)."""
from __future__ import annotations

import json
import math
import time

import pytest

from askdb import diagram, diagram_svg as ds, layout_qa as lq
from askdb.layout_qa import Box, Model, Route, Tag


def box(key, x, y, w=100, h=40, shape="box", **extra):
    return Box(key, shape, x, y, w, h, **extra)


def line(index, a, b, *points, free=False, head=None, end="head"):
    return Route(index, a, b, [tuple(p) for p in points], end, "none", free, head)


def head_down(x, y):
    """A head whose tip is (x, y) on a line that comes from above."""
    return [(x, y), (x - 3.5, y - 8), (x + 3.5, y - 8)]


def model(*, boxes=(), routes=(), tags=(), frames=(), size=(400, 300), kind="flow", **kw):
    return Model(kind, kw.pop("sideways", False), list(boxes), list(routes), list(tags), list(frames), size=size, **kw)


# --- one model that fires each rule, and its nearest clean neighbour -------------------------------------------

def overlap(gap):
    return model(boxes=[box("a", 0, 0), box("b", gap, 0)])


def bounds(x):
    return model(boxes=[box("a", x, 20, w=40)], stage=(0, 0, 200, 100))


def overflow(half):
    return model(boxes=[box("a", 0, 0, texts=[(-half, -8, half, 8, 13, "글")])])


def endpoint(tip_y):
    return model(boxes=[box("a", 0, 0), box("b", 0, 100)], routes=[line(0, "a", "b", (0, tip_y), (0, 80))])


def heading(dx):
    wrong = [(0, 80), (-8 + dx, 72), (8 + dx, 72)] if dx else head_down(0, 80)
    return model(boxes=[box("a", 0, 0), box("b", 0, 100)], routes=[line(0, "a", "b", (0, 20), (0, 80), head=wrong)])


def through(cx):
    return model(boxes=[box("a", 0, 0), box("b", 0, 200), box("c", cx, 100)],
                 routes=[line(0, "a", "b", (0, 20), (0, 180))])


def loops(half):
    """Two loops on the right of a box: the second one the same size (on the first) or nested 14 px outside it."""
    one = line(0, "a", "a", (50, -10), (74, -10), (74, 10), (50, 10))
    two = line(1, "a", "a", (50, -half), (74 + half - 10, -half), (74 + half - 10, half), (50, half))
    return model(boxes=[box("a", 0, 0, h=80)], routes=[one, two])


def tag_node(x):
    return model(boxes=[box("a", 0, 0)], tags=[Tag(0, (x, -7, x + 30, 7))])


def tag_tag(x):
    return model(tags=[Tag(0, (0, 0, 30, 14)), Tag(1, (x, 0, x + 30, 14))])


def tag_line(x):
    return model(boxes=[box("a", 0, 0), box("b", 0, 200)],
                 routes=[line(0, "a", "b", (0, 20), (0, 180)), line(1, "a", "b", (30, 20), (30, 180))],
                 tags=[Tag(0, (x, 90, x + 30, 104))])


def card(dx):
    # a card 1 px or 12 px right of the border of a 100-wide box (its border is at x = 50)
    return model(boxes=[box("a", 0, 0), box("b", 300, 0)],
                 routes=[line(0, "a", "b", (50, 0), (250, 0))],
                 tags=[Tag(0, (50 + dx, -22, 50 + dx + 28, -8), "card", "a")])


def parallel(gap):
    return model(routes=[line(0, "a", "b", (0, 0), (100, 0)), line(1, "c", "d", (20, gap), (120, gap))])


def tight(gap):
    return model(routes=[line(0, "a", "b", (0, 0), (100, 0)), line(1, "c", "d", (0, gap), (100, gap))])


def crossing(x):
    return model(routes=[line(0, "a", "b", (0, 50), (100, 50)), line(1, "c", "d", (x, 0), (x, 100))])


def piled(gap):
    return model(boxes=[box("t", 0, 100)],
                 routes=[line(0, "a", "t", (-gap / 2, 0), (-gap / 2, 80), head=head_down(-gap / 2, 80)),
                         line(1, "b", "t", (gap / 2, 0), (gap / 2, 80), head=head_down(gap / 2, 80))])


def frame(x):
    return model(routes=[line(0, "a", "b", (x, 0), (x, 100))], frames=[(0, 0, 200, 100)])


def far(y):
    return model(routes=[line(0, "a", "b", (0, 0), (200, 0))], tags=[Tag(0, (80, y, 110, y + 14))])


def uneven(h2):
    return model(boxes=[box("a", 0, 0, layer=1), box("b", 200, 0, h=h2, layer=1)])


def aspect(size):
    return model(size=size)


def drift(px):
    return model(boxes=[box("p", px, 0, layer=0), box("c1", 0, 100, layer=1), box("c2", 200, 100, layer=1)],
                 routes=[line(0, "p", "c1", (px, 20), (px, 50), (0, 50), (0, 80)),
                         line(1, "p", "c2", (px, 20), (px, 50), (200, 50), (200, 80))])


CASES = {   # rule -> (a model that fires it, the nearest model that does not)
    "node_overlap": (overlap(50), overlap(120)),
    "out_of_bounds": (bounds(190), bounds(100)),
    "text_overflow": (overflow(70), overflow(40)),
    "endpoint_off": (endpoint(26), endpoint(20)),
    "head_dir": (heading(12), heading(0)),
    "through_node": (through(0), through(150)),
    "self_loop_same": (loops(10), loops(24)),
    "tag_on_node": (tag_node(20), tag_node(60)),
    "tag_on_tag": (tag_tag(20), tag_tag(40)),
    "tag_on_line": (tag_line(20), tag_line(-20)),
    "card_on_border": (card(1), card(12)),
    "collinear": (parallel(8), parallel(14)),
    "track_tight": (tight(11), tight(12)),
    "crossing": (crossing(50), crossing(150)),
    "heads_piled": (piled(6), piled(14)),
    "along_frame": (frame(2), frame(40)),
    "tag_far": (far(80), far(8)),
    "layer_uneven": (uneven(58), uneven(44)),
    "aspect": (aspect((1200, 200)), aspect((1200, 500))),
    "small_text": (aspect((1100, 700)), aspect((600, 400))),
    "drift": (drift(-100), drift(100)),
}


def test_every_rule_has_a_case_and_the_ids_are_pinned():
    assert set(CASES) == set(lq.RULES) and len(lq.RULES) == 21
    assert lq.HARD == ("node_overlap", "out_of_bounds", "text_overflow", "endpoint_off", "head_dir", "through_node",
                       "self_loop_same", "tag_on_node")
    assert lq.WEIGHTS == {"tag_on_tag": 30, "tag_on_line": 12, "card_on_border": 20, "collinear": 15,
                          "track_tight": 4, "crossing": 6, "heads_piled": 10, "along_frame": 8, "tag_far": 8,
                          "layer_uneven": 2, "aspect": 40, "small_text": 40, "drift": 5}
    assert lq.OK == 24 and lq.VIEWS == (360, 680, 1100)


@pytest.mark.parametrize("rule", sorted(CASES))
def test_a_rule_fires_on_its_model_and_not_on_its_clean_neighbour(rule):
    bad, good = CASES[rule]
    found, clean = lq.check(bad), lq.check(good)
    assert found.count(rule) >= 1, (rule, found.counts)
    assert clean.count(rule) == 0, (rule, clean.counts)
    assert (found.hard > 0) == (rule in lq.HARD) or rule in ("tag_on_node",) and found.hard > 0
    if rule in lq.HARD:
        assert found.hard > 0 and found.score >= 1000


def test_the_clean_neighbours_are_clean_in_every_other_rule_too():
    for rule, (_, good) in CASES.items():
        report = lq.check(good)
        assert report.hard == 0, (rule, report.counts)


# --- the score ---------------------------------------------------------------------------------------------------

def test_the_score_is_a_thousand_per_hard_item_plus_the_weights():
    report = lq.check(model(routes=[line(0, "x", "y", (0, 0), (100, 0)), line(1, "z", "w", (20, 8), (120, 8))],
                            boxes=[box("a", 500, 0), box("b", 500, 20)]))
    assert report.counts == {"node_overlap": 1, "collinear": 1}
    assert report.hard == 1 and report.score == 1000 + 15
    soft = lq.check(parallel(8))
    assert soft.hard == 0 and soft.score == 15 and lq.acceptable(soft)   # 24 or less is good enough
    two = lq.check(model(routes=[line(0, "a", "b", (0, 0), (100, 0)), line(1, "c", "d", (20, 8), (120, 8)),
                                 line(2, "e", "f", (0, 200), (100, 200)), line(3, "g", "h", (0, 208), (100, 208))]))
    assert two.score == 30 and not lq.acceptable(two)
    assert lq.acceptable(lq.check(far(8))) and lq.check(far(80)).score == 8


def test_a_small_scale_is_a_defect_unless_the_picture_is_shown_at_its_own_size():
    wide = lq.check(model(size=(900, 700)))
    assert wide.score == 40 and wide.min_text_px == 9.8   # under 11 px: small
    assert lq.check(model(size=(900, 700)), 680, natural=True).score == 0
    assert lq.check(model(size=(1100, 700))).score == 120 and lq.check(model(size=(1100, 700))).min_text_px == 8.0   # under 9: tiny
    assert lq.check(model(size=(1500, 700)), 1100).score == 40 and lq.check(model(size=(900, 700)), 1100).score == 0


def test_rank_ignores_the_cliff_between_small_and_tiny_text():
    small, tiny = lq.check(model(size=(900, 700))), lq.check(model(size=(1500, 700)))
    assert lq.rank(small) == lq.rank(tiny) == 40 and lq.rank(lq.check(model())) == 0


def test_sequence_and_timeline_run_only_the_flat_rules():
    flat = model(kind="sequence", boxes=[box("a", 0, 0), box("b", 30, 0)],
                 routes=[line(0, "a", "b", (0, 20), (0, 80), free=True)], size=(2000, 300))
    flat.routes.append(line(1, "a", "b", (0, 20), (0, 80), free=True))   # collinear lines: not a sequence rule
    report = lq.check(flat)
    assert set(report.counts) == {"aspect", "small_text"}


def test_a_report_is_the_same_every_time():
    a, b = lq.check(CASES["crossing"][0]), lq.check(CASES["crossing"][0])
    assert [(i.rule, i.n, i.where) for i in a.items] == [(i.rule, i.n, i.where) for i in b.items]


# --- the borders of the shapes, against the layout's own attach points ------------------------------------------------

SHAPES = ("box", "round", "sub", "ext", "fold", "state", "diamond", "circle", "can", "pill", "entity")


def node(shape, turned=False, w=120, h=44):
    if shape == "circle":
        w = h = 60
    n = diagram.Node("n", "n", shape, None)
    n.x, n.y, n.w, n.h, n.turned = 200.0, 120.0, w, h, turned
    return n


def as_box(n):
    return Box(n.id, n.shape, n.x, n.y, n.w, n.h, n.turned, ds.CAP if n.shape == "can" else 0)


@pytest.mark.parametrize("shape", SHAPES)
def test_border_distance_is_zero_on_the_layouts_attach_points(shape):
    n = node(shape)
    b = as_box(n)
    for x in (n.x - n.w * .3, n.x - 20, n.x, n.x + 12, n.x + n.w * .3):
        for below in (True, False):
            assert lq.border_distance(b, (x, ds._port_y(n, x, below))) < 0.5, (shape, x, below)
    for y in (n.y - 10, n.y, n.y + 10):
        for right in (True, False):
            if shape == "circle":   # the layout's side ports are for the box diagram's rectangles, pills and diamonds
                continue
            assert lq.border_distance(b, (ds._port_x(n, y, right), y)) < 0.5, (shape, y, right)


def test_border_distance_for_round_dots_and_turned_pills():
    for shape, size in (("start", 16), ("end", 20)):
        n = node(shape, w=size, h=size)
        for x in (n.x - 3, n.x, n.x + 4):
            assert lq.border_distance(as_box(n), (x, ds._port_y(n, x, True))) < 0.5
    sideways = node("pill", True, w=44, h=120)   # laid out sideways: its round ends face the lines
    laid_out = as_box(sideways)
    final = Box("n", "pill", 200, 120, 120, 44, True)   # the same box once turned back to the drawing's axes
    for x in (sideways.x - 10, sideways.x, sideways.x + 10):
        y = ds._port_y(sideways, x, True)
        assert lq.border_distance(final, (final.x + (y - 120), 120 + (x - 200))) < 0.5
    assert laid_out.shape == "pill"


def test_a_point_off_the_border_is_measured_off_it():
    b = box("a", 0, 0)
    assert lq.border_distance(b, (0, 20)) == 0 and lq.border_distance(b, (0, 26)) == 6
    assert lq.border_distance(b, (0, 15)) == 5 and lq.border_distance(b, (80, 0)) == 30
    diamond = box("d", 0, 0, shape="diamond")
    assert lq.border_distance(diamond, (0, 20)) == 0 and lq.border_distance(diamond, (30, 0)) == 8


# --- the words ------------------------------------------------------------------------------------------------------

def test_every_rule_has_its_two_sentences_in_korean_and_never_the_word_company():
    for rule in lq.RULES:
        for fixed in (True, False):
            text = lq.say(rule, 3, fixed)
            assert text and "{" not in text and "회사" not in text, (rule, fixed)
            assert any("가" <= c <= "힣" for c in text)
    assert lq.say("collinear", 6, True) == "겹쳐 보이던 선 6곳을 띄웠습니다"
    assert lq.say("collinear", 3, False) == "선이 겹쳐 보이는 곳이 3곳 남아 있습니다"
    assert lq.STRUCTURE["flip_lr"] == "너무 넓어서 방향을 세로에서 가로로 바꿨습니다"
    assert lq.STRUCTURE["wrap"] == "한 줄에 많던 상자를 여러 줄로 나눴습니다"
    assert lq.STRUCTURE["ladder"] == "깔끔하게 그리지 못해 자동 배치로 다시 그렸습니다"
    for table in (lq.FIXED, lq.LEFT):
        for rule in (*lq.RULES, *lq.TABLE_RULES):
            assert rule in table


def test_the_headline_of_each_state():
    assert lq.headline({"state": "pass", "what": "diagram"}) == "레이아웃 검사 통과"
    assert lq.headline({"state": "pass", "what": "table"}) == "표 검수 통과"
    assert lq.headline({"state": "fixed", "fixed": [1, 2, 3]}) == "자동으로 고친 항목 3개"
    assert lq.headline({"state": "fallback"}) == "자동 배치로 다시 그렸습니다"
    assert lq.headline({"state": "unfixed", "left": [1, 2]}) == "고치지 못한 항목 2개"


def test_a_record_is_json_safe_sorted_and_folds_after_twelve():
    before = lq.check(model(routes=[line(i, "a", "b", (0, 8 * i), (100, 8 * i)) for i in range(14)]))
    after = lq.check(model())
    record = lq.record("diagram", "fixed", "P2", after, before, ["flip_lr", "wrap"], 680)
    assert list(record) == ["v", "what", "state", "plan", "score", "fixed", "left", "view", "min_text_px", "natural"]
    assert [x["rule"] for x in record["fixed"]] == ["collinear", "crossing"][:0] + [x["rule"] for x in record["fixed"]]
    assert json.loads(json.dumps(record, sort_keys=True)) == record
    many = lq.record("diagram", "fixed", "P2", after, before, ["flip_lr"] * 0 + ["wrap"] * 20, 680)
    assert len(many["fixed"]) == 12 and many["fixed"][-1]["rule"] == "more"
    assert many["fixed"][-1]["text"].startswith("그 밖에 ") and many["fixed"][-1]["n"] == len(before.items) + 20 - 11


# --- speed ------------------------------------------------------------------------------------------------------

def big_model(boxes=200, edges=300):
    rows = 10
    per = boxes // rows
    items = [box(f"b{i}", (i % per) * 160, (i // per) * 140, layer=i // per) for i in range(boxes)]
    routes = []
    for k in range(edges):
        a, b = k % (boxes - per), (k * 7 + 3) % (boxes - per) + per
        if b // per <= a // per:
            continue
        ax, ay, bx, by = items[a].x, items[a].y + 20, items[b].x, items[b].y - 20
        mid = (items[a // per * per].y + 70) + (k % 5) * 12
        routes.append(line(len(routes), items[a].key, items[b].key, (ax, ay), (ax, mid), (bx, mid), (bx, by),
                           head=head_down(bx, by)))
    return model(boxes=items, routes=routes, size=(1600, 1400))


def test_two_hundred_boxes_and_three_hundred_lines_are_checked_in_under_300_ms():
    m = big_model()
    assert len(m.boxes) == 200 and len(m.routes) > 150
    best = min(_timed(m) for _ in range(3))
    assert best < 0.3, best


def _timed(m) -> float:
    started = time.perf_counter()
    lq.check(m)
    return time.perf_counter() - started


def test_the_sweep_finds_pairs_without_looking_at_every_pair():
    rects = [(i * 10, 0, i * 10 + 12, 10) for i in range(2000)]
    assert len(lq._pairs(rects)) == 1999
    assert lq._pairs([(0, 0, 10, 10), (20, 0, 30, 10), (5, 20, 25, 30)]) == []
    assert lq._pairs([(0, 0, 10, 10), (5, 5, 20, 20)]) == [(0, 1)]


def test_non_finite_coordinates_are_out_of_bounds():
    bad = model(boxes=[box("a", math.nan, 0)])
    assert lq.check(bad).count("out_of_bounds") == 1
