"""Layout quality gate (design-layout-qa.md): the checker of every drawing and table that leaves the app.

A drawing records a `Model` of what it drew (boxes, routes, tags, frames) while it is drawn; `check` reads the
model and finds what a reader would call careless: boxes on boxes, lines through boxes, two lines that read
as one, text out of its box, labels on lines, a picture too wide to read. Each finding is a rule with a
weight; a layout with no hard finding and a score of `OK` or less is good enough. `diagram_svg.checked_scene`
tries a fixed ladder of plans (`PLANS`) and keeps the best, so the same source always gives the same bytes.

Imports `look` and the standard library only (`diagram_svg` imports this module, never the other way).
Pure, no I/O, no clocks: the same model gives the same report.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass, field

from . import look as lk

# --- numbers shared with the in-page checker (static/layoutqa.js keeps the same ids and numbers) -------

OK = 24
VIEWS = (360, 680, 1100)
CAP = 6   # the half height of a cylinder's end (diagram_svg.CAP)
HARD = ("node_overlap", "out_of_bounds", "text_overflow", "endpoint_off", "head_dir", "through_node",
        "self_loop_same", "tag_on_node")
WEIGHTS = {"tag_on_tag": 30, "tag_on_line": 12, "card_on_border": 20, "collinear": 15, "track_tight": 4,
           "crossing": 6, "heads_piled": 10, "along_frame": 8, "tag_far": 8, "layer_uneven": 2,
           "aspect": 40, "small_text": 40, "drift": 5}
SMALL_TEXT_WEIGHTS = (40, 120)   # under 11 px, under 9 px
RULES = (*HARD, *WEIGHTS)
FLAT_KINDS = ("sequence", "timeline")   # drawings without boxes joined by arrows
FLAT_RULES = frozenset({"out_of_bounds", "text_overflow", "head_dir", "tag_on_tag", "tag_on_node", "aspect",
                        "small_text"})
FAR = 20   # tag_far: a label's nearest edge farther than this from its own line (design: the centre, 28)
MORE = 12   # the most items of `fixed` or `left` in a record

TABLE_RULES = ("t_hscroll", "t_cell_overflow", "t_child_out", "t_code_chopped", "t_token_wide", "t_head_forces",
               "t_head_x", "t_num_align", "t_small", "x_arrow_start")


# --- the words (one table; static/layoutqa.js copies it) ------------------------------------------------

FIXED = {
    "node_overlap": "겹쳐 있던 상자 {n}곳을 떼어 놓았습니다",
    "out_of_bounds": "그림 밖으로 나가던 부분 {n}곳을 안으로 넣었습니다",
    "text_overflow": "상자 밖으로 넘치던 글 {n}곳을 맞췄습니다",
    "endpoint_off": "상자에서 떨어져 있던 선 끝 {n}곳을 붙였습니다",
    "head_dir": "방향이 어긋난 화살표 머리 {n}곳을 바로잡았습니다",
    "through_node": "다른 상자를 가로지르던 선 {n}곳을 돌려 놓았습니다",
    "self_loop_same": "겹쳐 그려지던 자기 자신으로 가는 화살표 {n}곳을 나눠 그렸습니다",
    "tag_on_node": "상자를 덮던 글 {n}곳을 옮겼습니다",
    "tag_on_tag": "서로 겹치던 글 {n}곳을 떼어 놓았습니다",
    "tag_on_line": "다른 선을 덮던 글 {n}곳을 옮겼습니다",
    "card_on_border": "상자 테두리에 붙어 있던 관계 표기 {n}곳을 띄웠습니다",
    "collinear": "겹쳐 보이던 선 {n}곳을 띄웠습니다",
    "track_tight": "너무 붙어 있던 나란한 선 {n}곳을 벌렸습니다",
    "crossing": "엇갈리던 선 {n}곳을 줄였습니다",
    "heads_piled": "한곳에 몰려 있던 화살표 머리 {n}곳을 나눴습니다",
    "along_frame": "묶음 테두리를 따라가던 선 {n}곳을 띄웠습니다",
    "tag_far": "선에서 멀리 떨어져 있던 글 {n}곳을 가까이 옮겼습니다",
    "layer_uneven": "들쭉날쭉하던 상자 높이 {n}줄을 맞췄습니다",
    "aspect": "너무 길쭉하던 그림 모양을 고쳤습니다",
    "small_text": "작아서 읽기 어렵던 글을 읽을 수 있게 키웠습니다",
    "drift": "아래 상자들의 가운데에서 벗어나 있던 위 상자 {n}곳을 가운데로 옮겼습니다",
    # tables and text (static/tableqa.js; the static checker of this module uses the last three)
    "t_hscroll": "옆으로 밀어 볼 수 있게 표시했습니다",
    "t_cell_overflow": "칸 밖으로 넘치던 글 {n}곳을 줄바꿈되게 했습니다",
    "t_child_out": "칸 밖으로 나가던 내용 {n}곳을 맞췄습니다",
    "t_code_chopped": "토막 나던 코드 {n}곳을 읽기 좋게 끊었습니다",
    "t_token_wide": "칸을 넓히던 긴 주소나 코드 {n}곳을 줄바꿈되게 했습니다",
    "t_head_forces": "너비를 차지하던 긴 제목 {n}곳을 줄바꿈되게 했습니다",
    "t_head_x": "본문과 어긋나던 제목 {n}곳을 맞췄습니다",
    "t_num_align": "오른쪽으로 맞추지 않았던 숫자 {n}곳을 맞췄습니다",
    "t_small": "너무 작던 글자 {n}곳을 키웠습니다",
    "x_arrow_start": "줄 맨 앞에 오던 화살표 {n}곳을 앞 글자에 붙였습니다",
}
LEFT = {
    "node_overlap": "겹쳐 있는 상자가 {n}곳 남아 있습니다",
    "out_of_bounds": "그림 밖으로 나간 부분이 {n}곳 남아 있습니다",
    "text_overflow": "상자 밖으로 넘치는 글이 {n}곳 남아 있습니다",
    "endpoint_off": "상자에서 떨어진 선 끝이 {n}곳 남아 있습니다",
    "head_dir": "방향이 어긋난 화살표 머리가 {n}곳 남아 있습니다",
    "through_node": "다른 상자를 가로지르는 선이 {n}곳 남아 있습니다",
    "self_loop_same": "겹쳐 그려진 자기 자신으로 가는 화살표가 {n}곳 남아 있습니다",
    "tag_on_node": "상자를 덮은 글이 {n}곳 남아 있습니다",
    "tag_on_tag": "서로 겹친 글이 {n}곳 남아 있습니다",
    "tag_on_line": "다른 선을 덮은 글이 {n}곳 남아 있습니다",
    "card_on_border": "상자 테두리에 붙은 관계 표기가 {n}곳 남아 있습니다",
    "collinear": "선이 겹쳐 보이는 곳이 {n}곳 남아 있습니다",
    "track_tight": "나란한 선이 너무 붙은 곳이 {n}곳 남아 있습니다",
    "crossing": "선이 서로 엇갈리는 곳이 {n}곳 남아 있습니다",
    "heads_piled": "화살표 머리가 한곳에 몰린 곳이 {n}곳 남아 있습니다",
    "along_frame": "묶음 테두리를 따라가는 선이 {n}곳 남아 있습니다",
    "tag_far": "선에서 멀리 떨어진 글이 {n}곳 남아 있습니다",
    "layer_uneven": "높이가 다른 상자 줄이 {n}줄 남아 있습니다",
    "aspect": "그림이 너무 넓거나 길어 옆으로 밀어서 봐야 합니다",
    "small_text": "그림이 넓어서 글자가 작게 보입니다",
    "drift": "아래 상자들의 가운데에서 벗어난 위 상자가 {n}곳 남아 있습니다",
    "t_hscroll": "표가 화면보다 넓어 옆으로 밀어서 봐야 합니다",
    "t_cell_overflow": "칸 밖으로 넘치는 글이 {n}곳 남아 있습니다",
    "t_child_out": "칸 밖으로 나간 내용이 {n}곳 남아 있습니다",
    "t_code_chopped": "토막 나는 코드가 {n}곳 남아 있습니다",
    "t_token_wide": "칸을 넓히는 긴 주소나 코드가 {n}곳 남아 있습니다",
    "t_head_forces": "너비를 차지하는 긴 제목이 {n}곳 남아 있습니다",
    "t_head_x": "본문과 어긋난 제목이 {n}곳 남아 있습니다",
    "t_num_align": "오른쪽으로 맞추지 않은 숫자가 {n}곳 남아 있습니다",
    "t_small": "너무 작은 글자가 {n}곳 남아 있습니다",
    "x_arrow_start": "줄 맨 앞에 오는 화살표가 {n}곳 남아 있습니다",
}
STRUCTURE = {
    "flip_lr": "너무 넓어서 방향을 세로에서 가로로 바꿨습니다",
    "flip_tb": "너무 넓어서 방향을 가로에서 세로로 바꿨습니다",
    "wrap": "한 줄에 많던 상자를 여러 줄로 나눴습니다",
    "ladder": "깔끔하게 그리지 못해 자동 배치로 다시 그렸습니다",
}
STATE_WORDS = {"pass": {"diagram": "레이아웃 검사 통과", "table": "표 검수 통과", "text": "표 검수 통과"},
               "fixed": "자동으로 고친 항목 {n}개", "fallback": "자동 배치로 다시 그렸습니다",
               "unfixed": "고치지 못한 항목 {n}개"}


def say(rule: str, n: int = 1, fixed: bool = False) -> str:
    """The Korean sentence of one item. A rule that is not in the table says nothing wrong."""
    table = FIXED if fixed else LEFT
    if rule in STRUCTURE:
        return STRUCTURE[rule]
    return table.get(rule, "").format(n=n)


# --- the model (recorded while drawing; never reaches the SVG) ----------------------------------------------

@dataclass
class Box:
    key: str
    shape: str
    x: float
    y: float
    w: float
    h: float   # centre and size, as drawn
    turned: bool = False
    cap: float = 0
    group: int | None = None
    layer: int | None = None
    texts: list = field(default_factory=list)   # (x0, y0, x1, y1, size_px, words)


@dataclass
class Route:
    index: int
    a: str
    b: str
    points: list   # tips ON the border (before the connector's _back)
    end: str = "head"
    start: str = "none"
    free: bool = False   # ends on no box (sequence, timeline)
    head: list | None = None   # the drawn head polygon [(tip), (l), (r)], if any
    head_start: list | None = None


@dataclass
class Tag:
    edge: int
    rect: tuple
    kind: str = "label"   # "label" | "card" (ER cardinality) | "group"
    box: str | None = None   # a card: the box it belongs to


@dataclass
class Model:
    kind: str = "flow"
    sideways: bool = False
    boxes: list = field(default_factory=list)
    routes: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    frames: list = field(default_factory=list)   # (x0, y0, x1, y1) of group and band rects
    stage: tuple | None = None   # (x0, y0, x1, y1) nothing may leave (the in-page stage); None: not checked
    size: tuple | None = None   # (width, height) of the picture, set by the drawing


@dataclass(frozen=True)
class Plan:
    """One candidate layout. P0 is today's layout, byte for byte."""
    name: str = "P0"
    sweeps: int = 4              # barycentre sweeps in diagram.arrange
    median: bool = False         # median instead of mean from sweep 4 on, then adjacent transpose until no gain
    centre: bool = False         # parents centred over children, 2 down/up rounds, overlaps pushed apart
    track: int = 8               # px between runs in one gap; ports spread >= track apart
    untangle: bool = False       # order the tracks of one gap so runs that need not cross do not
    loops: bool = False          # k-th self loop of a box: 24 + 12k out, 20 + 8k wide
    cards: bool = False          # ER card 10px off the border along the line, 8px beside it
    relabel: bool = False        # labels: try every segment, both sides, then slide along; never on a box
    even: bool = False           # rect boxes of a layer take the layer's cross size
    flip: bool = False           # the other direction (TB <-> LR)
    wrap: int = 0                # > 0: a layer with more boxes is split into rows of `wrap`
    ladder: bool = False         # the fallback ladder


P0 = Plan()
P1 = Plan("P1", sweeps=12, median=True, centre=True, untangle=True)
P2 = Plan("P2", sweeps=12, median=True, centre=True, untangle=True, track=12, loops=True, cards=True, relabel=True,
          even=True)
P3 = Plan("P3", sweeps=12, median=True, centre=True, untangle=True, track=12, loops=True, cards=True, relabel=True,
          even=True, flip=True)
FALLBACK = Plan("F", ladder=True)


def candidates(widest: float, view: int) -> list[Plan]:
    """P0..P5 and F as plans, in the fixed order of the ladder (design §3.2). P4 and P5 need the widest box."""
    wrap = max(3, int((view - 40) // (max(widest, 1) + 32)))
    p4 = Plan("P4", sweeps=12, median=True, centre=True, untangle=True, track=12, loops=True, cards=True,
              relabel=True, even=True, wrap=wrap)
    p5 = Plan("P5", sweeps=12, median=True, centre=True, untangle=True, track=12, loops=True, cards=True,
              relabel=True, even=True, wrap=wrap, flip=True)
    return [P0, P1, P2, P3, p4, p5, FALLBACK]


@dataclass
class Item:
    rule: str
    hard: bool
    n: int
    where: tuple = ()


@dataclass
class Report:
    items: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    hard: int = 0
    score: int = 0
    min_text_px: float = 13.0
    w: float = 0.0
    h: float = 0.0

    def count(self, rule: str) -> int:
        return self.counts.get(rule, 0)


# --- shapes, written from the drawing code (not by calling the layout's own port functions) --------------------

_RECTLIKE_ROUND = ("circle", "start", "end")


def reach_v(b: Box, dx: float):
    """Half height of the drawn shape at `dx` from its centre (None: outside its width)."""
    hw, hh = b.w / 2, b.h / 2
    ax = abs(dx)
    if ax > hw + 1e-9:
        return None
    s = b.shape
    if s == "diamond":
        return hh * (1 - ax / hw) if hw else 0.0
    if s in _RECTLIKE_ROUND:
        return math.sqrt(max(hw * hw - ax * ax, 0))
    if s == "can":
        cap = b.cap or CAP
        return hh - cap + cap * math.sqrt(max(1 - (ax / hw) ** 2, 0)) if hw else hh
    if s == "pill":
        r = min(hw, hh)
        ex = max(ax - (hw - r), 0)
        return (hh - r) + math.sqrt(max(r * r - ex * ex, 0))
    return hh


def reach_h(b: Box, dy: float):
    hw, hh = b.w / 2, b.h / 2
    ay = abs(dy)
    if ay > hh + 1e-9:
        return None
    s = b.shape
    if s == "diamond":
        return hw * (1 - ay / hh) if hh else 0.0
    if s in _RECTLIKE_ROUND:
        return math.sqrt(max(hw * hw - ay * ay, 0))
    if s == "can":
        cap = b.cap or CAP
        flat = hh - cap
        if ay <= flat:
            return hw
        return hw * math.sqrt(max(1 - ((ay - flat) / cap) ** 2, 0))
    if s == "pill":
        r = min(hw, hh)
        ey = max(ay - (hh - r), 0)
        return (hw - r) + math.sqrt(max(r * r - ey * ey, 0))
    return hw


def border_distance(b: Box, point) -> float:
    """How far `point` is from the drawn border of the box, measured along the axes a line comes in on
    (0: on the border). Rect, rounded, pill, diamond, circle, can, start and end dots, entity."""
    dx, dy = point[0] - b.x, point[1] - b.y
    found = []
    rv = reach_v(b, dx)
    if rv is not None:
        found.append(abs(abs(dy) - rv))
    rh = reach_h(b, dy)
    if rh is not None:
        found.append(abs(abs(dx) - rh))
    if found:
        return min(found)
    return math.hypot(max(abs(dx) - b.w / 2, 0), max(abs(dy) - b.h / 2, 0))


def _inside(b: Box, px: float, py: float, tol: float) -> bool:
    """`tol` px of slack (negative: shrunk)."""
    dx, dy = px - b.x, py - b.y
    if b.shape == "can":   # text sits under the top ellipse and above the bottom curve
        cap = b.cap or CAP
        return abs(dx) <= b.w / 2 + tol and -b.h / 2 + 2 * cap - tol <= dy <= b.h / 2 - cap + tol
    rv = reach_v(b, dx if abs(dx) <= b.w / 2 else math.copysign(b.w / 2, dx))
    if abs(dx) > b.w / 2 + tol or rv is None:
        return False
    return abs(dy) <= rv + tol


def _rect(b: Box) -> tuple:
    return (b.x - b.w / 2, b.y - b.h / 2, b.x + b.w / 2, b.y + b.h / 2)


def _hit_shape(b: Box, r: tuple, shrink: float) -> bool:
    """Does the rect `r` touch the drawn shape of `b`, the shape shrunk by `shrink` px? (the nearest point of the
    rect to the centre decides: every shape here is convex and symmetric about its centre)"""
    nx = min(max(b.x, r[0]), r[2])
    ny = min(max(b.y, r[1]), r[3])
    dx, dy = nx - b.x, ny - b.y
    hw, hh = b.w / 2 - shrink, b.h / 2 - shrink
    if hw <= 0 or hh <= 0 or abs(dx) >= hw or abs(dy) >= hh:
        return False
    if b.shape == "diamond":
        return abs(dx) / hw + abs(dy) / hh < 1
    if b.shape in _RECTLIKE_ROUND:
        return math.hypot(dx, dy) < hw
    if b.shape == "pill":
        rr = min(hw, hh)
        return math.hypot(max(abs(dx) - (hw - rr), 0), max(abs(dy) - (hh - rr), 0)) < rr
    return True


# --- sweep and prune: the one place pairs are found ---------------------------------------------------------

def _pairs(rects: list, slack: float = 0.0) -> list:
    """(i, j) with i < j for every two rects that overlap on both axes (by more than -slack). Sorted by x0 and
    swept, so the work follows the number of near neighbours, never n squared."""
    order = sorted(range(len(rects)), key=lambda i: (rects[i][0], i))
    out: list = []
    active: list = []
    for i in order:
        r = rects[i]
        active = [j for j in active if rects[j][2] + slack > r[0]]
        for j in active:
            o = rects[j]
            if o[1] - slack < r[3] and o[3] + slack > r[1]:
                out.append((j, i) if j < i else (i, j))
        active.append(i)
    return out


def _segments(route: Route) -> list:
    return list(zip(route.points, route.points[1:]))


def _seg_dist(p, a, b) -> float:
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    d2 = dx * dx + dy * dy
    t = 0.0 if not d2 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / d2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _poly_dist(p, points) -> float:
    if len(points) == 1:
        return math.hypot(p[0] - points[0][0], p[1] - points[0][1])
    return min(_seg_dist(p, a, b) for a, b in zip(points, points[1:]))


def _rect_gap(r: tuple, points: list) -> float:
    """How far the rect is from a polyline of horizontal and vertical segments (0: they touch)."""
    if len(points) < 2:
        return 0.0
    best = math.inf
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        gx = max(r[0] - max(ax, bx), min(ax, bx) - r[2], 0)
        gy = max(r[1] - max(ay, by), min(ay, by) - r[3], 0)
        best = min(best, math.hypot(gx, gy))
    return best


def _rect_hits(r: tuple, o: tuple, tol: float = 0.5) -> bool:
    return r[0] < o[2] - tol and r[2] > o[0] + tol and r[1] < o[3] - tol and r[3] > o[1] + tol


def _seg_rect(a, b, r: tuple, grow: float = 0.0) -> bool:
    """Does the segment a-b touch the rect r grown by `grow` (Liang-Barsky)."""
    x0, y0, x1, y1 = r[0] - grow, r[1] - grow, r[2] + grow, r[3] + grow
    if x0 >= x1 or y0 >= y1:
        return False
    dx, dy = b[0] - a[0], b[1] - a[1]
    lo, hi = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            lo = max(lo, t)
        else:
            hi = min(hi, t)
        if lo > hi:
            return False
    return True


# --- the rules ----------------------------------------------------------------------------------------------

def _check_nodes(model: Model, found) -> None:
    boxes = model.boxes
    rects = [_rect(b) for b in boxes]
    for i, j in _pairs(rects):
        if _rect_hits(rects[i], rects[j], 0.5):
            if _hit_shape(boxes[i], rects[j], 0.5) and _hit_shape(boxes[j], rects[i], 0.5):
                found("node_overlap", (boxes[i].key, boxes[j].key))


def _check_text(model: Model, found) -> None:
    for b in model.boxes:
        for t in b.texts:
            x0, y0, x1, y1 = t[:4]
            if not all(_inside(b, px, py, 0.5) for px, py in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))):
                found("text_overflow", (b.key, str(t[5])[:24]))


def _check_bounds(model: Model, found) -> None:
    stage = model.stage

    def bad(x, y) -> bool:
        if not (math.isfinite(x) and math.isfinite(y)):
            return True
        return stage is not None and (x < stage[0] - 0.5 or x > stage[2] + 0.5 or y < stage[1] - 0.5 or y > stage[3] + 0.5)

    for b in model.boxes:
        r = _rect(b)
        if bad(r[0], r[1]) or bad(r[2], r[3]):
            found("out_of_bounds", (b.key,))
    for route in model.routes:
        if any(bad(x, y) for x, y in route.points):
            found("out_of_bounds", (f"{route.a}>{route.b}",))
    for tag in model.tags:
        if bad(tag.rect[0], tag.rect[1]) or bad(tag.rect[2], tag.rect[3]):
            found("out_of_bounds", (f"tag {tag.edge}",))


def _angle_off(head: list, a, b) -> float:
    tip = head[0]
    mx, my = (head[1][0] + head[2][0]) / 2, (head[1][1] + head[2][1]) / 2
    axis = math.atan2(tip[1] - my, tip[0] - mx)
    seg = math.atan2(b[1] - a[1], b[0] - a[0])
    return abs((axis - seg + math.pi) % (2 * math.pi) - math.pi)


def _check_heads(model: Model, found) -> None:
    for route in model.routes:
        pts = route.points
        if len(pts) < 2:
            continue
        if route.head:
            if (math.hypot(route.head[0][0] - pts[-1][0], route.head[0][1] - pts[-1][1]) > 0.5
                    or _angle_off(route.head, pts[-2], pts[-1]) > 0.05):
                found("head_dir", (f"{route.a}>{route.b}",))
        if route.head_start:
            if (math.hypot(route.head_start[0][0] - pts[0][0], route.head_start[0][1] - pts[0][1]) > 0.5
                    or _angle_off(route.head_start, pts[1], pts[0]) > 0.05):
                found("head_dir", (f"{route.b}>{route.a}",))


def _check_ends(model: Model, found) -> None:
    by = {b.key: b for b in model.boxes}
    for route in model.routes:
        if route.free or len(route.points) < 2:
            continue
        for key, point in ((route.a, route.points[0]), (route.b, route.points[-1])):
            box = by.get(key)
            if box is not None and border_distance(box, point) > 0.5:
                found("endpoint_off", (f"{route.a}>{route.b}",))


def _check_through(model: Model, found) -> None:
    boxes = model.boxes
    rects = [_rect(b) for b in boxes]
    segs = []   # (route, a, b)
    for route in model.routes:
        if route.free:
            continue
        for a, b in _segments(route):
            segs.append((route, a, b))
    n = len(boxes)
    items = [(r[0] + 1.5, r[1] + 1.5, r[2] - 1.5, r[3] - 1.5) for r in rects]
    items += [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for _, a, b in segs]
    hit: set = set()
    for i, j in _pairs(items):
        if i < n <= j:
            box, (route, a, b) = boxes[i], segs[j - n]
        else:
            continue
        if box.key in (route.a, route.b):
            continue
        r = items[i]
        if r[0] >= r[2] or r[1] >= r[3] or not _seg_rect(a, b, items[i]):
            continue
        if box.shape not in ("diamond", "circle", "pill", "can", "start", "end"):
            hit.add((route.index, box.key))
            continue
        horizontal = abs(a[1] - b[1]) < 0.5
        vertical = abs(a[0] - b[0]) < 0.5
        if not (horizontal or vertical):
            hit.add((route.index, box.key))
            continue
        if horizontal:
            reach = reach_h(box, a[1] - box.y)
            span = (min(a[0], b[0]), max(a[0], b[0]))
            centre = box.x
        else:
            reach = reach_v(box, a[0] - box.x)
            span = (min(a[1], b[1]), max(a[1], b[1]))
            centre = box.y
        if reach is not None and span[0] < centre + reach - 1.5 and span[1] > centre - reach + 1.5 and reach > 1.5:
            hit.add((route.index, box.key))
    for index, key in sorted(hit):
        found("through_node", (index, key))


def _check_loops(model: Model, found) -> None:
    loops: dict = {}
    for route in model.routes:
        if route.a == route.b and not route.free:
            loops.setdefault(route.a, []).append(route)
    for key in sorted(loops):
        group = loops[key]
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                if _share(group[i], group[j]):
                    found("self_loop_same", (key,))


def _share(r1: Route, r2: Route) -> bool:
    for a, b in _segments(r1):
        for c, d in _segments(r2):
            if abs(a[1] - b[1]) < .5 and abs(c[1] - d[1]) < .5 and abs(a[1] - c[1]) <= 2:
                lo, hi = max(min(a[0], b[0]), min(c[0], d[0])), min(max(a[0], b[0]), max(c[0], d[0]))
                if hi - lo > 2:
                    return True
            if abs(a[0] - b[0]) < .5 and abs(c[0] - d[0]) < .5 and abs(a[0] - c[0]) <= 2:
                lo, hi = max(min(a[1], b[1]), min(c[1], d[1])), min(max(a[1], b[1]), max(c[1], d[1]))
                if hi - lo > 2:
                    return True
    return False


def _check_tags(model: Model, found) -> None:
    tags = model.tags
    rects = [t.rect for t in tags]
    for i, j in _pairs(rects):
        if _rect_hits(rects[i], rects[j], 0.5):
            found("tag_on_tag", (tags[i].edge, tags[j].edge))
    boxes = model.boxes
    brects = [_rect(b) for b in boxes]
    for i, j in _pairs(rects + brects):
        if i < len(tags) <= j and tags[i].kind != "group":
            box = boxes[j - len(tags)]
            if _rect_hits(rects[i], brects[j - len(tags)], 0.5) and _hit_shape(box, rects[i], 0.5):
                found("tag_on_node", (tags[i].edge, box.key))
    # a tag over another edge's line
    segs = [(route, a, b) for route in model.routes if not route.free for a, b in _segments(route)]
    n = len(tags)
    sb = [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for _, a, b in segs]
    hit: set = set()
    for i, j in _pairs(rects + sb):
        if i < n <= j:
            route, a, b = segs[j - n]
            if route.index == tags[i].edge:
                continue
            if _seg_rect(a, b, rects[i], -0.5):
                hit.add((tags[i].edge, route.index, i))
    for edge, other, _ in sorted(hit):
        found("tag_on_line", (edge, other))
    own = {r.index: r for r in model.routes}
    for tag in tags:
        if tag.kind == "label" and tag.edge in own:
            if _rect_gap(tag.rect, own[tag.edge].points) > FAR:
                found("tag_far", (tag.edge,))
        if tag.kind == "card":
            box = next((b for b in boxes if b.key == tag.box), None)
            near = [box] if box is not None else boxes
            for b in near:
                r = _rect(b)
                gx = max(r[0] - tag.rect[2], tag.rect[0] - r[2], 0)
                gy = max(r[1] - tag.rect[3], tag.rect[1] - r[3], 0)
                if math.hypot(gx, gy) < 3:
                    found("card_on_border", (tag.edge, b.key))
                    break
            else:
                route = own.get(tag.edge)
                if route is not None:
                    for tip in (route.points[0], route.points[-1]):
                        gx = max(tag.rect[0] - tip[0], tip[0] - tag.rect[2], 0)
                        gy = max(tag.rect[1] - tip[1], tip[1] - tag.rect[3], 0)
                        if math.hypot(gx, gy) < 3:
                            found("card_on_border", (tag.edge, "end"))
                            break


def _axis_segments(model: Model):
    """(route index, fixed coordinate, lo, hi) of every horizontal and vertical segment of an edge."""
    hs, vs = [], []
    for route in model.routes:
        if route.free:
            continue
        for a, b in _segments(route):
            if abs(a[1] - b[1]) < .5 and abs(a[0] - b[0]) >= .5:
                hs.append((a[1], min(a[0], b[0]), max(a[0], b[0]), route.index))
            elif abs(a[0] - b[0]) < .5 and abs(a[1] - b[1]) >= .5:
                vs.append((a[0], min(a[1], b[1]), max(a[1], b[1]), route.index))
    return hs, vs


def _check_parallel(model: Model, found, hs, vs) -> None:
    for runs in (hs, vs):
        ordered = sorted(runs)
        for i, (c, lo, hi, owner) in enumerate(ordered):
            for k in range(i + 1, len(ordered)):
                c2, lo2, hi2, owner2 = ordered[k]
                if c2 - c >= 12:
                    break
                if owner == owner2:
                    continue
                overlap = min(hi, hi2) - max(lo, lo2)
                gap = c2 - c
                if gap < 10 and overlap > 4:
                    found("collinear", (owner, owner2))
                elif gap < 11.9 and overlap > 24:
                    found("track_tight", (owner, owner2))


def _check_crossing(model: Model, found, hs, vs) -> None:
    """Proper horizontal-by-vertical crossings of different edges, 1 px inside both: a sweep over x with the
    y of the live horizontals kept sorted (n log n, not n squared)."""
    events = []
    for c, lo, hi, owner in hs:
        if hi - lo > 2:
            events.append((lo + 1, 0, c, owner))
            events.append((hi - 1, 2, c, owner))
    for c, lo, hi, owner in vs:
        if hi - lo > 2:
            events.append((c, 1, (lo + 1, hi - 1), owner))
    events.sort(key=lambda e: (e[0], e[1], e[2] if e[1] != 1 else e[2][0], e[3]))
    live: list = []
    own: dict = {}   # edge -> its live horizontals (to take off its own)
    for x, kind, data, owner in events:
        if kind == 0:
            insort(live, data)
            own.setdefault(owner, []).append(data)
        elif kind == 2:
            live.pop(bisect_left(live, data))
            own[owner].remove(data)
        else:
            lo, hi = data
            n = bisect_left(live, hi) - bisect_right(live, lo)
            if n > 0:
                n -= sum(1 for y in own.get(owner, ()) if lo < y < hi)
            for _ in range(max(n, 0)):
                found("crossing", (owner,))


def _tip_side(route: Route, end: bool):
    """(box key, side, position along the side) of a head's tip."""
    pts = route.points
    tip, came = (pts[-1], pts[-2]) if end else (pts[0], pts[1])
    if abs(tip[0] - came[0]) >= abs(tip[1] - came[1]):
        return (route.b if end else route.a), ("left" if came[0] < tip[0] else "right"), tip[1]
    return (route.b if end else route.a), ("top" if came[1] < tip[1] else "bottom"), tip[0]


def _check_piled(model: Model, found) -> None:
    sides: dict = {}
    for route in model.routes:
        if route.free or len(route.points) < 2:
            continue
        if route.head and route.a != route.b:
            key, side, at = _tip_side(route, True)
            sides.setdefault((key, side), []).append(at)
        if route.head_start and route.a != route.b:
            key, side, at = _tip_side(route, False)
            sides.setdefault((key, side), []).append(at)
    for key in sorted(sides):
        spots = sorted(sides[key])
        for a, b in zip(spots, spots[1:]):
            if b - a < 10:
                found("heads_piled", key)


def _check_frames(model: Model, found, hs, vs) -> None:
    for x0, y0, x1, y1 in model.frames:
        for runs, edges, lo, hi in ((hs, (y0, y1), x0, x1), (vs, (x0, x1), y0, y1)):
            for c, a, b, owner in runs:
                if min(abs(c - edges[0]), abs(c - edges[1])) < 4 and min(b, hi) - max(a, lo) > 16:
                    found("along_frame", (owner,))


def _check_layers(model: Model, found) -> None:
    rect = {"box", "round", "sub", "ext", "state", "fold"}
    layers: dict = {}
    for b in model.boxes:
        if b.layer is not None and b.shape in rect:
            layers.setdefault(b.layer, []).append(b.w if model.sideways else b.h)
    for layer in sorted(layers):
        sizes = layers[layer]
        if len(sizes) > 1 and max(sizes) - min(sizes) > 8:
            found("layer_uneven", (layer,))


def _check_drift(model: Model, found) -> None:
    by = {b.key: b for b in model.boxes}
    into: dict = {}
    kids: dict = {}
    for route in model.routes:
        if route.free or route.a == route.b:
            continue
        into[route.b] = into.get(route.b, 0) + 1
        kids.setdefault(route.a, []).append(route.b)
    for key in sorted(kids):
        parent = by.get(key)
        if parent is None or parent.layer is None:
            continue
        near = [by[k] for k in kids[key] if k in by and into.get(k, 0) == 1 and by[k].layer == parent.layer + 1]
        if len(near) < 2 or len(near) != len(kids[key]):
            continue
        cross = (lambda b: b.y) if model.sideways else (lambda b: b.x)
        lo, hi = min(cross(b) for b in near), max(cross(b) for b in near)
        if not lo - 0.5 <= cross(parent) <= hi + 0.5:
            found("drift", (key,))


def check(model: Model, view: int = 680, natural: bool = False) -> Report:
    """Every rule over one model. `natural`: the picture is shown at its own size in a scroll box, so neither a
    small scale factor nor a long thin shape is a defect."""
    flat = model.kind in FLAT_KINDS
    counts: dict = {}
    where: dict = {}

    def found(rule: str, spot=()) -> None:
        if flat and rule not in FLAT_RULES:
            return
        counts[rule] = counts.get(rule, 0) + 1
        if len(where.setdefault(rule, [])) < 3:
            where[rule].append(spot)

    _check_nodes(model, found) if not flat else None
    _check_text(model, found)
    _check_bounds(model, found)
    _check_heads(model, found)
    if not flat:
        _check_ends(model, found)
        _check_through(model, found)
        _check_loops(model, found)
    _check_tags(model, found)
    if not flat:
        hs, vs = _axis_segments(model)
        _check_parallel(model, found, hs, vs)
        _check_crossing(model, found, hs, vs)
        _check_piled(model, found)
        _check_frames(model, found, hs, vs)
        _check_layers(model, found)
        _check_drift(model, found)
    w, h = model.size or _extent(model)
    smallest = 13.0 * min(1.0, view / w) if w else 13.0
    if not natural and w > view and (w / max(h, 1) > 3.2 or h / w > 3.2):
        found("aspect", (round(w), round(h)))
    if not natural and smallest < 11:
        counts["small_text"] = 1
        where["small_text"] = [(round(smallest, 1),)]
    weight = {**WEIGHTS}
    score = 0
    hard = 0
    items = []
    for rule in RULES:
        n = counts.get(rule, 0)
        if not n:
            continue
        is_hard = rule in HARD
        items.append(Item(rule, is_hard, n, tuple(where.get(rule, ()))))
        if is_hard:
            hard += n
        elif rule == "small_text":
            score += SMALL_TEXT_WEIGHTS[1] if smallest < 9 else SMALL_TEXT_WEIGHTS[0]
        else:
            score += weight[rule] * n
    return Report(items, counts, hard, score + 1000 * hard, round(smallest, 1), w, h)


def _extent(model: Model) -> tuple:
    xs, ys = [], []
    for b in model.boxes:
        r = _rect(b)
        xs += [r[0], r[2]]
        ys += [r[1], r[3]]
    for route in model.routes:
        xs += [p[0] for p in route.points]
        ys += [p[1] for p in route.points]
    for tag in model.tags:
        xs += [tag.rect[0], tag.rect[2]]
        ys += [tag.rect[1], tag.rect[3]]
    if not xs:
        return 0.0, 0.0
    return max(xs) - min(xs) + 40, max(ys) - min(ys) + 40


def rank(report: Report) -> int:
    """The score a layout is ranked by: a picture too wide to read is shown at its own size anyway, so among the
    layouts that are too wide the cliff between "small" and "tiny" text does not decide (both count as small)."""
    if not report.count("small_text"):
        return report.score
    own = SMALL_TEXT_WEIGHTS[1] if report.min_text_px < 9 else SMALL_TEXT_WEIGHTS[0]
    return report.score - own + SMALL_TEXT_WEIGHTS[0]


def acceptable(report: Report) -> bool:
    return report.hard == 0 and report.score <= OK


# --- the record (design §1) ---------------------------------------------------------------------------------

def _fold(items: list) -> list:
    if len(items) <= MORE:
        return items
    rest = items[MORE - 1:]
    return [*items[:MORE - 1], {"rule": "more", "n": len(rest), "text": f"그 밖에 {len(rest)}개"}]


def record(what: str, state: str, plan: str, report: Report, before: Report | None, changes: list, view: int,
           natural: bool = False) -> dict:
    """The §1 record of a drawing. `before`: the first layout's report (what the repairs fixed); `changes`:
    structural sentences (flip, wrap, ladder) added to `fixed`."""
    fixed = []
    if before is not None:
        for rule in RULES:
            drop = before.count(rule) - report.count(rule)
            if drop > 0 and rule != "small_text":
                fixed.append({"rule": rule, "n": drop, "text": say(rule, drop, True)})
        if before.count("small_text") and not report.count("small_text") and not natural:
            fixed.append({"rule": "small_text", "n": 1, "text": say("small_text", 1, True)})
    for key in changes:
        fixed.append({"rule": key, "n": 1, "text": STRUCTURE[key]})
    left = []
    for item in report.items:
        weight = SMALL_TEXT_WEIGHTS[0] if item.rule == "small_text" else WEIGHTS.get(item.rule, 0)
        if item.hard or weight >= 8:
            left.append({"rule": item.rule, "n": item.n, "hard": item.hard, "text": say(item.rule, item.n)})
    if natural and report.min_text_px < 11:
        left.append({"rule": "small_text", "n": 1, "hard": False,
                     "text": "그림이 넓어서 원래 크기로 두고 옆으로 밀어 보게 했습니다"})
    return {"v": 1, "what": what, "state": state, "plan": plan, "score": report.score, "fixed": _fold(fixed),
            "left": _fold(left), "view": view, "min_text_px": report.min_text_px, "natural": natural}


def pass_record(what: str, plan: str, report: Report, view: int) -> dict:
    return {"v": 1, "what": what, "state": "pass", "plan": plan, "score": report.score, "fixed": [], "left": [],
            "view": view, "min_text_px": report.min_text_px, "natural": False}


def headline(rec: dict) -> str:
    """The one quiet line of a record (the words of qaNote)."""
    state = rec.get("state", "pass")
    if state == "pass":
        return STATE_WORDS["pass"].get(rec.get("what", "diagram"), STATE_WORDS["pass"]["diagram"])
    if state == "fallback":
        return STATE_WORDS["fallback"]
    count = len(rec.get("fixed", ())) if state == "fixed" else len(rec.get("left", ()))
    return STATE_WORDS[state].format(n=count)


# --- static tables (share files, PDF, deck): no layout to measure, so the checker works from the text -----------

_ARROWS = "→⇒↔←▶▷➜➔⟶"
_ARROW_AT = re.compile(rf"[ \t]+(?=[{_ARROWS}])")
_RUN = re.compile(r"\S{25,}")
_BREAK_AFTER = "/_.-?&="
ZWSP = "\u200b"
NBSP = "\u00a0"


def bind_arrows(text: str) -> str:
    """The space before an arrow glyph becomes a no-break space, so the arrow never starts a line."""
    return _ARROW_AT.sub(NBSP, str(text))


def soften(text: str, run: int = 24) -> str:
    """A zero-width space after `/ _ . - ? & =` inside an unbroken run longer than `run`, so a long address or
    identifier may break there (and nowhere else)."""
    def one(found) -> str:
        word = found.group(0)
        if len(word) <= run:
            return word
        return "".join(c + ZWSP if c in _BREAK_AFTER and i < len(word) - 1 else c for i, c in enumerate(word))

    return re.sub(r"\S+", one, str(text))


def _longest_run(text: str) -> str:
    parts = re.split(rf"[\s{ZWSP}]+", str(text))
    return max(parts, key=len) if parts else ""


def table_scan(columns: list, rows: list, view: int = 680, size: float = 13) -> dict:
    """What the static checker finds in a table: {"fired": {rule: n}, "wide": bool, "tokens": [column index],
    "floors": [px of the longest unbroken run of each column], "natural": [px of the widest cell]}.
    Rows are sampled as the in-page check does: the first 30 and every k-th, never more than 90."""
    started = len(rows)
    if started > 30:
        step = max(1, math.ceil((started - 30) / 60))
        sample = rows[:30] + [r for i, r in enumerate(rows[30:], 30) if (i - 30) % step == 0]
    else:
        sample = list(rows)
    sample = sample[:90]
    natural, token, tokens = [], [], []
    arrows = 0
    for i, name in enumerate(columns):
        texts = [str(name)] + [str(r[i]) if i < len(r) and r[i] is not None else "" for r in sample]
        natural.append(max(lk.width(t, size) for t in texts))
        runs = [_longest_run(t) for t in texts]
        token.append(max(lk.width(r, size) for r in runs))
        if max(lk.width(r, size) for r in runs) > .45 * view and any(len(r) > 24 for r in runs):
            tokens.append(i)
        arrows += sum(len(_ARROW_AT.findall(t)) for t in texts)
    spread = sum(min(w, 360) + 20 for w in natural)
    fired = {}
    if tokens:
        fired["t_token_wide"] = len(tokens)
    if spread > view:
        fired["t_hscroll"] = 1
    if arrows:
        fired["x_arrow_start"] = arrows
    return {"fired": fired, "wide": spread > view, "tokens": tokens, "floors": token, "natural": natural}


def check_table(columns: list, rows: list, view: int = 680, size: float = 13) -> dict:
    """The section 1 record of a table (`what="table"`) from its text. A rule that fires is repaired by rule by
    the caller (wrapping classes, break points, column floors): static files cannot measure after layout, so
    `fixed` says what the repair is, and `left` is empty."""
    fired = table_scan(columns, rows, view, size)["fired"]
    fixed = [{"rule": rule, "n": n, "text": say(rule, n, True)} for rule, n in fired.items()]
    return {"v": 1, "what": "table", "state": "fixed" if fixed else "pass", "plan": "", "score": 0, "fixed": fixed,
            "left": [], "view": view, "min_text_px": float(size), "natural": False}
