"""Diagrams of the wiki (design wiki more §6): a subset of the Mermaid flowchart and sequence
syntax, drawn as SVG by own code. Pure, no I/O; every loop is bounded by the caps.

The source is data: every label is escaped, and the drawing must pass `svg.safe` or it is refused.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

from . import svg

MAX_SOURCE, MAX_LABEL, MAX_NODES, MAX_EDGES, MAX_PARTICIPANTS, MAX_MESSAGES = 20_000, 200, 200, 400, 60, 300
MAX_DUMMIES = 1500
FONT, LINE, PAD, WRAP = 14, 18, 12, 16 * 14
FAMILY = "system-ui, -apple-system, Segoe UI, Malgun Gothic, Apple SD Gothic Neo, sans-serif"
PALETTES = {
    "light": {"node": "#ffffff", "edge": "#5f5b55", "text": "#1f1d1a", "border": "#8a857d", "soft": "#f1efea",
              "note": "#fdf3d7"},
    "dark": {"node": "#26241f", "edge": "#b8b3aa", "text": "#eeebe5", "border": "#8f8a82", "soft": "#1d1b18",
             "note": "#3a3320"},
}
OTHER_KINDS = {"gantt", "classdiagram", "statediagram", "statediagram-v2", "erdiagram", "journey", "pie",
               "mindmap", "timeline", "gitgraph", "quadrantchart", "requirementdiagram", "c4context",
               "xychart-beta", "sankey-beta", "block-beta"}
UNSUPPORTED = "이 종류의 다이어그램은 아직 그리지 못합니다. 코드는 그대로 둡니다."


class DiagramError(Exception):
    def __init__(self, line: int, message: str, code: str = "syntax"):
        super().__init__(message)
        self.line, self.message, self.code = line, message, code


@dataclass
class Drawn:
    svg: str
    width: int
    height: int


# --- text ---------------------------------------------------------------------------------------

def width_of(text: str) -> float:
    """Without fonts: Hangul and full-width one em, others 0.56 em."""
    return sum(FONT if unicodedata.east_asian_width(c) in "WF" else FONT * 0.56 for c in text)


def wrap(text: str, most: int = WRAP) -> list[str]:
    out = []
    for part in re.split(r"<br\s*/?>", text):
        line = ""
        for word in re.findall(r"\S+\s*", part) or [""]:
            if line and width_of(line + word.rstrip()) > most:
                out.append(line.rstrip())
                line = ""
            line += word
            while width_of(line.rstrip()) > most and len(line) > 1:  # one word longer than a line
                cut = len(line) - 1
                while cut > 1 and width_of(line[:cut]) > most:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return [line for line in out if line] or [""]


def esc(text: str) -> str:
    """Escaped for text and attributes. A zero-width space keeps a label from reading like an
    event handler, a URL or a style import to `svg.safe`, which refuses those words anywhere."""
    text = "".join(c for c in text if c >= " " and not "\ud800" <= c <= "\udfff" and c not in "\x7f￾￿")
    text = text.replace("\\", "⧵")
    text = re.sub(r"(?=[=:(])", "​", text).replace("@", "@​")
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def n(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def words(lines: list[str], x: float, y: float, fill: str, anchor: str = "middle", bold: bool = False) -> str:
    """Lines of text centred on `y`."""
    top = y - (len(lines) - 1) * LINE / 2 + FONT * 0.36
    weight = ' font-weight="600"' if bold else ""
    return "".join(f'<text x="{n(x)}" y="{n(top + i * LINE)}" fill="{fill}" text-anchor="{anchor}"{weight}>'
                   f"{esc(line)}</text>" for i, line in enumerate(lines))


def arrow(x: float, y: float, fx: float, fy: float, colour: str) -> str:
    """A head at (x, y) of a line coming from (fx, fy)."""
    d = math.hypot(x - fx, y - fy) or 1
    ux, uy = (x - fx) / d, (y - fy) / d
    points = [(x, y), (x - 9 * ux - 4.5 * uy, y - 9 * uy + 4.5 * ux), (x - 9 * ux + 4.5 * uy, y - 9 * uy - 4.5 * ux)]
    return f'<polygon points="{" ".join(f"{n(a)},{n(b)}" for a, b in points)}" fill="{colour}"/>'


def document(parts: list[str], left: float, top: float, right: float, bottom: float, name: str) -> Drawn:
    width, height = math.ceil(right - left + 24), math.ceil(bottom - top + 24)
    out = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="{n(left - 12)} {n(top - 12)} {width} {height}" font-family="{FAMILY}" font-size="{FONT}" '
           f'role="img"><title>{esc(name[:MAX_LABEL])}</title>{"".join(parts)}</svg>')
    if not svg.safe(out):   # fails closed
        raise DiagramError(1, "이 다이어그램은 너무 커서 그리지 못합니다.", "too_big")
    return Drawn(out, width, height)


# --- flowchart: reading -------------------------------------------------------------------------

@dataclass
class Node:
    id: str
    label: str = ""
    shape: str = "box"
    group: int | None = None
    lines: list = field(default_factory=list)
    w: float = 0
    h: float = 0
    x: float = 0
    y: float = 0
    layer: int = 0


@dataclass
class Edge:
    a: str
    b: str
    label: str = ""
    dashed: bool = False
    thick: bool = False
    head: bool = True


ID = re.compile(r"[^\s\[\](){}<>|;&\"'=.\-]+(?:[-.](?![-.>=])[^\s\[\](){}<>|;&\"'=.\-]+)*")
SHAPES = (("[[", "]]", "sub"), ("((", "))", "circle"), ("{{", "}}", "box"), (">", "]", "box"), ("[", "]", "box"), ("(", ")", "round"), ("{", "}", "diamond"))
# No two neighbouring quantifiers may take the same characters: a long run of spaces would make the match
# take minutes (the closing arrow of `A -- words --> B` is found by `link`, not by one regex).
LINK = re.compile(r"\s*(?:(<-->|-->|---|-\.->|==>|--x(?![^\s|])|--o(?![^\s|]))(?:\s*\|([^|]*)\|)?|(--|==|-\.)[ \t]+(?=\S))")
AND = re.compile(r"[ \t]*&[ \t]*")
CLOSE = re.compile(r"(?<![ \t])[ \t]+(-->|---|==>|\.->)")


@dataclass
class Link:
    kind: str
    opening: str
    label: str | None
    end: int


def link(text: str, at: int) -> Link | None:
    found = LINK.match(text, at)
    if not found:
        return None
    if found[1]:
        end = found.end()
        while end < len(text) and text[end].isspace():
            end += 1
        return Link(found[1], found[1], found[2], end)
    closing = CLOSE.search(text, found.end())
    if not closing:
        return None
    end = closing.end()
    while end < len(text) and text[end].isspace():
        end += 1
    return Link(closing[1], found[3], text[found.end():closing.start()], end)


def label_of(text: str, line: int) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    if len(text) > MAX_LABEL:
        raise DiagramError(line, f"글이 {MAX_LABEL}자를 넘습니다.", "too_big")
    return text


def read_node(text: str, at: int, line: int, nodes: dict, group: int | None) -> tuple[str, int]:
    found = ID.match(text, at)
    if not found:
        raise DiagramError(line, "화살표 뒤에 이름이 없습니다." if at else "이름으로 시작해야 합니다.")
    ident, at = found[0], found.end()
    if len(ident) > MAX_LABEL:
        raise DiagramError(line, "이름이 너무 깁니다.", "too_big")
    node = nodes.get(ident)
    if node is None:
        if len(nodes) >= MAX_NODES:
            raise DiagramError(line, f"상자는 {MAX_NODES}개까지 그립니다.", "too_big")
        node = nodes[ident] = Node(ident, ident)
    if group is not None and node.group is None:
        node.group = group
    for opening, closing, shape in SHAPES:
        if text.startswith(opening, at):
            end = at + len(opening)
            quoted = re.compile(r'\s*"[^"]*"\s*').match(text, end)
            close = text.find(closing, quoted.end() if quoted else end)
            if close < 0:
                raise DiagramError(line, f"'{opening}' 를 닫는 '{closing}' 가 없습니다.")
            node.label, node.shape = label_of(text[end:close], line), shape
            return ident, close + len(closing)
    return ident, at


def read_flow(lines: list[tuple[int, str]]):
    nodes: dict[str, Node] = {}
    edges: list[Edge] = []
    groups: list[str] = []
    group: int | None = None
    for number, text in lines:
        first = text.split(None, 1)[0]
        if first == "subgraph":
            if group is not None:
                raise DiagramError(number, "subgraph 는 한 단계만 됩니다.")
            title = text[len(first):].strip()
            named = re.fullmatch(r"[^\[]*\[(.*)\]", title)
            group = len(groups)
            groups.append(label_of(named[1] if named else title, number))
            continue
        if text == "end":
            if group is None:
                raise DiagramError(number, "짝이 없는 end 입니다.")
            group = None
            continue
        if first in ("style", "classDef", "class", "linkStyle", "direction"):
            continue  # colours and such: the drawing has its own
        def together(at: int) -> tuple[list[str], int]:
            """`A & B`: the names that share the arrows on either side."""
            found = []
            while True:
                ident, at = read_node(text, at, number, nodes, group)
                found.append(ident)
                more = AND.match(text, at)
                if not more:
                    return found, at
                at = more.end()

        previous, at = together(0)
        while at < len(text):
            found = link(text, at)
            if not found:
                raise DiagramError(number, "이 줄은 지원하지 않는 문법입니다.")
            current, at = together(found.end)
            label = label_of(found.label or "", number)
            for a in previous:
                for b in current:
                    if len(edges) >= MAX_EDGES:
                        raise DiagramError(number, f"화살표는 {MAX_EDGES}개까지 그립니다.", "too_big")
                    edges.append(Edge(a, b, label, dashed="." in found.opening, thick=found.opening.startswith("="),
                                      head=found.kind != "---"))
            previous = current
    if group is not None:
        raise DiagramError(lines[-1][0], "subgraph 를 닫는 end 가 없습니다.")
    if not nodes:
        raise DiagramError(1, "그릴 것이 없습니다.")
    return nodes, edges, groups


# --- flowchart: layout ---------------------------------------------------------------------------

def size(node: Node) -> None:
    node.lines = wrap(node.label)
    w, h = max(width_of(line) for line in node.lines) + 2 * PAD, len(node.lines) * LINE + 2 * PAD
    if node.shape == "diamond":
        w, h = w * 1.5, h * 1.6
    elif node.shape == "circle":
        w = h = max(w, h)
    elif node.shape == "sub":
        w += 16
    node.w, node.h = max(w, 44), h


def layers_of(nodes: dict, edges: list) -> list[tuple[str, str, int]]:
    """Sets `layer` by longest path once cycles are broken; returns (from, to, edge index) that
    all point downwards (self links left out)."""
    out: dict[str, list] = {key: [] for key in nodes}
    for i, edge in enumerate(edges):
        if edge.a != edge.b:
            out[edge.a].append((edge.b, i))
    state: dict[str, int] = {}
    down, order = [], []
    for root in nodes:   # depth first, without recursion: a back edge is turned round
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(out[root]))]
        while stack:
            here, rest = stack[-1]
            step = next(rest, None)
            if step is None:
                state[here] = 2
                order.append(here)
                stack.pop()
                continue
            there, i = step
            if state.get(there) == 1:
                down.append((there, here, i))
                continue
            down.append((here, there, i))
            if there not in state:
                state[there] = 1
                stack.append((there, iter(out[there])))
    after: dict[str, list] = {key: [] for key in nodes}
    for a, b, _ in down:
        after[a].append(b)
    for here in reversed(order):
        for there in after[here]:
            nodes[there].layer = max(nodes[there].layer, nodes[here].layer + 1)
    return down


def arrange(nodes: dict, down: list):
    """Order the layers (with stand-ins for long edges) and give every one a place across."""
    every = dict(nodes)
    chains: dict[int, list[str]] = {}
    up: dict[str, list] = {key: [] for key in every}
    below: dict[str, list] = {key: [] for key in every}
    dummies = 0
    for a, b, i in down:
        chain = [a]
        span = nodes[b].layer - nodes[a].layer
        if dummies + span - 1 <= MAX_DUMMIES:
            for step in range(1, span):
                key = f"\x00{i}.{step}"
                every[key] = Node(key, shape="dummy", layer=nodes[a].layer + step, w=10, h=0,
                                  group=nodes[a].group if nodes[a].group == nodes[b].group else None)
                up[key], below[key] = [], []
                chain.append(key)
                dummies += 1
        chain.append(b)
        chains[i] = chain
        for x, y in zip(chain, chain[1:]):
            below[x].append(y)
            up[y].append(x)
    layers: list[list[str]] = [[] for _ in range(max(node.layer for node in every.values()) + 1)]
    for key, node in every.items():
        layers[node.layer].append(key)
    for sweep in range(4):
        downward = sweep % 2 == 0
        near = up if downward else below
        for i in range(1, len(layers)) if downward else range(len(layers) - 2, -1, -1):
            beside = layers[i - 1 if downward else i + 1]
            place = {key: at for at, key in enumerate(beside)}
            mean = {}
            for at, key in enumerate(layers[i]):
                found = [place[other] for other in near[key] if other in place]
                mean[key] = sum(found) / len(found) if found else at
            grouped: dict = {}
            for key in layers[i]:
                grouped.setdefault(every[key].group, []).append(mean[key])
            layers[i].sort(key=lambda k: (sum(grouped[every[k].group]) / len(grouped[every[k].group])
                                          if every[k].group is not None else mean[k],
                                          -1 if every[k].group is None else every[k].group, mean[k]))
    for i, layer in enumerate(layers):
        wanted = []
        for key in layer:
            found = [every[o].x for o in up[key]]
            wanted.append(sum(found) / len(found) if found else None)
        edge = None
        for key, want in zip(layer, wanted):
            node = every[key]
            least = -math.inf if edge is None else edge + node.w / 2
            node.x = max(want if want is not None else (0 if edge is None else least), least)
            edge = node.x + node.w / 2 + 32
        shift = [every[k].x - w for k, w in zip(layer, wanted) if w is not None]
        move = sum(shift) / len(shift) if shift else sum(every[k].x for k in layer) / max(len(layer), 1)
        for key in layer:
            every[key].x -= move
    return every, layers, chains


def border(node: Node, tx: float, ty: float) -> tuple[float, float]:
    """Where the line from the node's middle to (tx, ty) leaves its shape."""
    dx, dy = tx - node.x, ty - node.y
    if not dx and not dy:
        return node.x, node.y
    hw, hh = node.w / 2, node.h / 2
    if node.shape == "circle":
        k = hw / math.hypot(dx, dy)
    elif node.shape == "diamond":
        k = 1 / (abs(dx) / hw + abs(dy) / hh)
    else:
        k = min(hw / abs(dx) if dx else math.inf, hh / abs(dy) if dy and hh else math.inf)
    return node.x + dx * k, node.y + dy * k


def curve(points: list) -> str:
    out = [f"M{n(points[0][0])} {n(points[0][1])}"]
    for (ax, ay), (bx, by), (cx, cy) in zip(points, points[1:], points[2:]):
        first, second = math.hypot(bx - ax, by - ay) or 1, math.hypot(cx - bx, cy - by) or 1
        r, s = min(14, first / 2) / first, min(14, second / 2) / second
        out.append(f"L{n(bx - (bx - ax) * r)} {n(by - (by - ay) * r)} Q{n(bx)} {n(by)} "
                   f"{n(bx + (cx - bx) * s)} {n(by + (cy - by) * s)}")
    out.append(f"L{n(points[-1][0])} {n(points[-1][1])}")
    return " ".join(out)


def shape_of(node: Node, c: dict) -> str:
    x, y, w, h = node.x, node.y, node.w, node.h
    look = f'fill="{c["node"]}" stroke="{c["border"]}" stroke-width="1.5"'
    if node.shape == "diamond":
        points = f"{n(x)},{n(y - h / 2)} {n(x + w / 2)},{n(y)} {n(x)},{n(y + h / 2)} {n(x - w / 2)},{n(y)}"
        return f'<polygon points="{points}" {look}/>'
    if node.shape == "circle":
        return f'<circle cx="{n(x)}" cy="{n(y)}" r="{n(w / 2)}" {look}/>'
    radius = h / 2 if node.shape == "round" else 4
    out = (f'<rect x="{n(x - w / 2)}" y="{n(y - h / 2)}" width="{n(w)}" height="{n(h)}" rx="{n(radius)}" '
           f"{look}/>")
    if node.shape == "sub":
        for edge in (x - w / 2 + 7, x + w / 2 - 7):
            out += (f'<line x1="{n(edge)}" y1="{n(y - h / 2)}" x2="{n(edge)}" y2="{n(y + h / 2)}" '
                    f'stroke="{c["border"]}"/>')
    return out


def flowchart(lines: list, sideways: bool, c: dict, name: str) -> Drawn:
    nodes, edges, groups = read_flow(lines)
    for node in nodes.values():
        size(node)
        if sideways:   # laid out downwards, then turned
            node.w, node.h = node.h, node.w
    down = layers_of(nodes, edges)
    every, layers, chains = arrange(nodes, down)
    labelled = 24 if any(e.label for e in edges) else 0
    widest = max((width_of(e.label) for e in edges if e.label), default=0) if sideways else 0
    gap = 48 + max(labelled, min(widest, WRAP)) + (28 if groups else 0)
    top = 0.0
    for layer in layers:
        tall = max(every[key].h for key in layer) if layer else 0
        for key in layer:
            every[key].y = top + tall / 2
        top += tall + gap
    if sideways:
        for node in every.values():
            node.x, node.y, node.w, node.h = node.y, node.x, node.h, node.w
    boxes, lines_out, shapes, labels = [], [], [], []
    xs = [v for node in every.values() for v in (node.x - node.w / 2, node.x + node.w / 2)]
    ys = [v for node in every.values() for v in (node.y - node.h / 2, node.y + node.h / 2)]
    for i, title in enumerate(groups):
        members = [node for node in nodes.values() if node.group == i]
        if not members:
            continue
        left = min(m.x - m.w / 2 for m in members) - 14
        right = max(m.x + m.w / 2 for m in members) + 14
        upper = min(m.y - m.h / 2 for m in members) - 28
        lower = max(m.y + m.h / 2 for m in members) + 14
        right = max(right, left + width_of(title) + 2 * PAD)
        boxes.append(f'<rect x="{n(left)}" y="{n(upper)}" width="{n(right - left)}" height="{n(lower - upper)}" '
                     f'rx="8" fill="{c["soft"]}" stroke="{c["border"]}" stroke-dasharray="4 4"/>'
                     + words([title], left + PAD, upper + 14, c["text"], "start", True))
        xs += [left, right]
        ys += [upper, lower]
    pairs = {(e.a, e.b) for e in edges}
    turned = {i for a, b, i in down if a != edges[i].a}
    for i, edge in enumerate(edges):
        look = f'fill="none" stroke="{c["edge"]}" stroke-width="{3 if edge.thick else 1.5}"'
        look += ' stroke-dasharray="5 4"' if edge.dashed else ""
        if edge.a == edge.b:
            node = nodes[edge.a]
            x, y = node.x + node.w / 2, node.y
            points = [(x - 4, y - 8), (x + 26, y - 14), (x + 26, y + 14), (x - 4, y + 8)]
            xs.append(x + 30 + width_of(edge.label))
        else:
            chain = chains[i][::-1] if i in turned else chains[i]
            middle = [(every[k].x, every[k].y) for k in chain[1:-1]]
            a, b = nodes[edge.a], nodes[edge.b]
            points = [(a.x, a.y), *middle, (b.x, b.y)]
            if (edge.b, edge.a) in pairs:   # two ways between the same two: side by side
                dx, dy = b.x - a.x, b.y - a.y
                d = math.hypot(dx, dy) or 1
                points = [(x - dy / d * 8, y + dx / d * 8) for x, y in points]
            points[0] = border(a, *points[1])
            points[-1] = border(b, *points[-2])
        lines_out.append(f'<path d="{curve(points)}" {look}/>')
        if edge.head:
            lines_out.append(arrow(*points[-1], *points[-2], c["edge"]))
        if edge.label:
            half = len(points) // 2
            (ax, ay), (bx, by) = points[half - 1], points[half]
            x, y = (ax + bx) / 2, (ay + by) / 2
            if edge.a == edge.b:
                x, y = points[1][0] + width_of(edge.label) / 2 + 4, nodes[edge.a].y
            parts = wrap(edge.label)
            w, h = max(width_of(p) for p in parts) + 8, len(parts) * LINE
            labels.append(f'<rect x="{n(x - w / 2)}" y="{n(y - h / 2)}" width="{n(w)}" height="{n(h)}" rx="3" '
                          f'fill="{c["node"]}"/>' + words(parts, x, y, c["text"]))
            xs += [x - w / 2, x + w / 2]
    for node in nodes.values():
        shapes.append(shape_of(node, c) + words(node.lines, node.x, node.y, c["text"]))
    return document([*boxes, *lines_out, *shapes, *labels], min(xs), min(ys), max(xs), max(ys), name)


# --- sequence ------------------------------------------------------------------------------------

# Read by hand, not by one regex: `\s*[+-]?\s*([^:]+?)\s*` took minutes on a line of spaces.
ARROW = re.compile(r"-->>|->>|--x|-x|-->|->")
NOTE = re.compile(r"note\s+(over|left of|right of)\s(.*)", re.IGNORECASE | re.DOTALL)


def message_of(text: str) -> tuple[str, str, str, str] | None:
    """(from, arrow, to, words) of `A ->> B: words`, or None."""
    arrow_at = ARROW.search(text, 1)
    if not arrow_at:
        return None
    rest = text[arrow_at.end():]
    target, colon, said = rest.partition(":")
    target = target.strip()
    if target[:1] in ("+", "-"):
        target = target[1:].strip()
    if not colon or not target:
        return None
    return text[:arrow_at.start()].strip(), arrow_at[0], target, said.strip()


def note_of(text: str) -> tuple[str, str, str] | None:
    found = NOTE.fullmatch(text)
    if not found:
        return None
    names, colon, said = found[2].partition(":")
    if not colon or not names.strip():
        return None
    return found[1], names.strip(), said.strip()
FRAMES = {"loop": "반복", "alt": "조건", "opt": "선택", "par": "동시"}


def read_sequence(lines: list):
    who: dict[str, str] = {}
    items: list[tuple] = []
    open_frames = 0

    def one(text: str, line: int) -> str:
        text = label_of(text, line)
        if not text:
            raise DiagramError(line, "참여자 이름이 없습니다.")
        if text not in who:
            if len(who) >= MAX_PARTICIPANTS:
                raise DiagramError(line, f"참여자는 {MAX_PARTICIPANTS}명까지 그립니다.", "too_big")
            who[text] = text
        return text

    for number, text in lines:
        first, _, rest = text.partition(" ")
        if first in ("participant", "actor"):
            key, _, alias = rest.partition(" as ")
            key = one(key, number)
            if alias:
                who[key] = label_of(alias, number)
            continue
        if first in ("autonumber", "activate", "deactivate"):
            continue
        if len(items) >= MAX_MESSAGES:
            raise DiagramError(number, f"줄은 {MAX_MESSAGES}개까지 그립니다.", "too_big")
        if first.lower() in FRAMES:
            open_frames += 1
            items.append(("open", FRAMES[first.lower()], label_of(rest, number)))
        elif first in ("else", "and"):
            if not open_frames:
                raise DiagramError(number, f"{first} 는 alt 안에서만 씁니다.")
            items.append(("else", "", label_of(rest, number)))
        elif text == "end":
            if not open_frames:
                raise DiagramError(number, "짝이 없는 end 입니다.")
            open_frames -= 1
            items.append(("end",))
        elif note := note_of(text):
            names = [one(part, number) for part in note[1].split(",")[:2]]
            items.append(("note", note[0].lower(), names, label_of(note[2], number)))
        elif message := message_of(text):
            a = one(message[0], number)
            items.append(("message", a, one(message[2], number), message[1], label_of(message[3], number)))
        else:
            raise DiagramError(number, "이 줄은 지원하지 않는 문법입니다.")
    if open_frames:
        raise DiagramError(lines[-1][0], "틀을 닫는 end 가 없습니다.")
    if not who:
        raise DiagramError(1, "그릴 것이 없습니다.")
    return who, items


def sequence(lines: list, c: dict, name: str) -> Drawn:
    who, items = read_sequence(lines)
    keys = list(who)
    column = {key: i for i, key in enumerate(keys)}
    heads = {key: wrap(who[key], 10 * FONT) for key in keys}
    box = max(90.0, *(max(width_of(t) for t in heads[k]) + 2 * PAD for k in keys))
    tall = max(len(heads[k]) for k in keys) * LINE + 2 * PAD
    step = box + 40
    for item in items:   # columns far enough apart for the words between them
        if item[0] == "message" and item[1] != item[2]:
            span = abs(column[item[1]] - column[item[2]])
            step = max(step, (min(width_of(item[4]), WRAP) + 30) / span)
    xs = {key: i * step for key, i in column.items()}
    body, frames, stack = [], [], []
    left, right = -box / 2, (len(keys) - 1) * step + box / 2
    y = tall + 16
    for item in items:
        if item[0] == "message":
            _, a, b, kind, text = item
            parts = wrap(text)
            y += len(parts) * LINE + 8
            dash = ' stroke-dasharray="5 4"' if kind.startswith("--") else ""
            look = f'fill="none" stroke="{c["edge"]}" stroke-width="1.5"{dash}'
            x1, x2 = xs[a], xs[b]
            if a == b:
                body.append(words(parts, x1 + 10, y - len(parts) * LINE / 2 - 2, c["text"], "start"))
                body.append(f'<path d="M{n(x1)} {n(y)} L{n(x1 + 36)} {n(y)} L{n(x1 + 36)} {n(y + 16)} '
                            f'L{n(x1)} {n(y + 16)}" {look}/>')
                end, came, at = (x1, y + 16), (x1 + 36, y + 16), y + 16
                right = max(right, x1 + 14 + max(width_of(p) for p in parts))
                y += 22
            else:
                body.append(words(parts, (x1 + x2) / 2, y - len(parts) * LINE / 2 - 2, c["text"]))
                body.append(f'<line x1="{n(x1)}" y1="{n(y)}" x2="{n(x2)}" y2="{n(y)}" {look}/>')
                end, came, at = (x2, y), (x1, y), y
            if kind.endswith("x"):
                body.append(words(["✕"], end[0] + (8 if came[0] > end[0] else -8), at, c["edge"]))
            elif kind.endswith(">>") or kind in ("->", "-->"):
                if kind.endswith(">>"):
                    body.append(arrow(*end, *came, c["edge"]))
            y += 8
        elif item[0] == "note":
            _, where, names, text = item
            parts = wrap(text)
            w, h = max(width_of(p) for p in parts) + 2 * PAD, len(parts) * LINE + 12
            first, last = sorted(xs[k] for k in (names[0], names[-1]))
            if where == "over":
                w = max(w, last - first + 60)
                x = (first + last) / 2 - w / 2
            else:
                x = first - w - 10 if where == "left of" else first + 10
            y += 8
            body.append(f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="3" fill="{c["note"]}" '
                        f'stroke="{c["border"]}"/>' + words(parts, x + w / 2, y + h / 2, c["text"]))
            left, right = min(left, x), max(right, x + w)
            y += h + 8
        elif item[0] == "open":
            y += 10
            stack.append((item[1], item[2], y))
            y += 26
        elif item[0] == "else":
            y += 10
            body.append(f'<line x1="{n(-box / 2)}" y1="{n(y)}" x2="{n((len(keys) - 1) * step + box / 2)}" y2="{n(y)}" '
                        f'stroke="{c["border"]}" stroke-dasharray="3 3"/>')
            if item[2]:
                body.append(words([f"[{item[2]}]"], -box / 2 + 8, y + 13, c["text"], "start"))
            y += 20
        else:
            kind, text, began = stack.pop()
            y += 8
            inset = len(stack) * 6
            title = f"{kind} [{text}]" if text else kind
            end = max((len(keys) - 1) * step + box / 2 - inset, -box / 2 + inset + width_of(title) + 16)
            frames.append(f'<rect x="{n(-box / 2 + inset)}" y="{n(began)}" width="{n(end + box / 2 - inset)}" '
                          f'height="{n(y - began)}" rx="4" fill="none" stroke="{c["border"]}"/>'
                          + words([title], -box / 2 + inset + 8, began + 13, c["text"], "start", True))
            right = max(right, end)
    y += 20
    fixed = []
    for key in keys:
        x = xs[key]
        fixed.append(f'<line x1="{n(x)}" y1="{n(tall)}" x2="{n(x)}" y2="{n(y)}" stroke="{c["border"]}" '
                     f'stroke-dasharray="4 4"/>'
                     f'<rect x="{n(x - box / 2)}" y="0" width="{n(box)}" height="{n(tall)}" rx="4" '
                     f'fill="{c["node"]}" stroke="{c["border"]}" stroke-width="1.5"/>'
                     + words(heads[key], x, tall / 2, c["text"]))
    return document([*fixed, *frames, *body], left, 0, right, y, name)


# --- the door -------------------------------------------------------------------------------------

def render(source: str, theme: str = "light") -> Drawn:
    """The drawing of `source`, or DiagramError with the line and why in Korean."""
    if not isinstance(source, str) or len(source) > MAX_SOURCE:
        raise DiagramError(1, f"다이어그램 코드는 {MAX_SOURCE}자까지입니다.", "too_big")
    colours = PALETTES.get(theme, PALETTES["light"])
    lines = []
    for number, raw in enumerate(source.split("\n"), 1):
        text = raw.strip()
        if not text or text.startswith("%%"):
            continue
        for part in text.split(";") if '"' not in text and ":" not in text and "[" not in text else [text]:
            if part.strip():
                lines.append((number, part.strip().removesuffix(";").rstrip()))
    if not lines:
        raise DiagramError(1, "그릴 것이 없습니다.")
    number, head = lines[0]
    words_of = head.split()
    kind = words_of[0]
    if kind in ("flowchart", "graph"):
        way = words_of[1] if len(words_of) > 1 else "TD"
        if way not in ("TD", "TB", "LR") or len(words_of) > 2:
            raise DiagramError(number, "방향은 TD, TB, LR 중 하나입니다.")
        if len(lines) < 2:
            raise DiagramError(number, "그릴 것이 없습니다.")
        return flowchart(lines[1:], way == "LR", colours, lines[1][1])
    if kind == "sequenceDiagram" and len(words_of) == 1:
        if len(lines) < 2:
            raise DiagramError(number, "그릴 것이 없습니다.")
        return sequence(lines[1:], colours, lines[1][1])
    if kind.lower() in OTHER_KINDS:
        raise DiagramError(number, UNSUPPORTED, "unsupported")
    raise DiagramError(number, "첫 줄은 flowchart TD 또는 sequenceDiagram 처럼 종류를 적습니다.", "unsupported")


# --- a diagram asked for in a conversation ------------------------------------------------------

# The same words as `ASKED` of static/boxdiagram.js (tests/test_chat_diagram.py keeps the two equal).
ASKED = re.compile(r"다이어그램|순서도|흐름도|플로우|시퀀스|관계도|구조도|구성도|아키텍처|diagram|flow ?chart|flow|mermaid|architecture",
                   re.IGNORECASE)
# askdb's own box diagram (static/boxdiagram.js draws it in the page): the syntax, and two drawings of it.
SYNTAX = """```diagram 문법(한 줄에 하나):
제목: 그림 제목            (선택)
[묶음 이름] #파랑           묶음(층). 아래 상자들이 다음 [묶음]까지 이 묶음에 든다. 색은 선택
id: 상자 이름 | 짧은 메모 #초록   상자. id 는 영문·숫자·한글, 메모와 색은 선택
a -> b: 화살표 글            화살표. 글은 선택, a -> b -> c 처럼 이어도 되고 <-> 는 양쪽
색은 #파랑 #초록 #주황 #빨강 #보라 #청록 #회색 만 쓴다. 묶음이 없으면 화살표 순서대로 위에서 아래로 놓인다."""
EXAMPLE_STRUCTURE = """```diagram
제목: 주문 시스템 구조
[화면] #파랑
web: 웹 화면 | 고객 주문
admin: 관리자 화면
[서버] #초록
api: 주문 API
pay: 결제 모듈 | 외부 PG 연동
[저장소] #회색
db: 주문 DB
web -> api: 주문 요청
admin -> api
api -> pay
api -> db: 저장
```"""
EXAMPLE_FLOW = """```diagram
제목: 환불 처리 흐름
req: 환불 요청
check: 7일 이내인가?
ok: 바로 환불 #초록
review: 담당자 검토 #주황
req -> check
check -> ok: 예
check -> review: 아니오
```"""
RULE = f"""[다이어그램] 사용자가 그림(구조·흐름·관계·순서)을 요청했다. 글자 그림은 절대 그리지 않는다:
│ ─ ┌ ┐ └ ┘ ├ 같은 선 문자, +---+ 상자, 줄 사이의 ↓ ▼ v 화살표를 코드 블록에도 본문에도 쓰지 않는다.
대신 answer 에 ```diagram 블록을 넣는다(구조·구성·관계·흐름). 순서대로 주고받는 메시지(시퀀스)만 ```mermaid 의
sequenceDiagram 으로 쓴다. 블록 앞뒤에 짧은 설명 글을 붙인다.
{SYNTAX}
예 1(구조):
{EXAMPLE_STRUCTURE}
예 2(흐름):
{EXAMPLE_FLOW}
상자 이름은 짧게(20자 안팎), 상자는 30개 이내로 쓴다."""
# The wiki's AI: the same, shorter, for a page that needs a drawing.
WIKI_RULE = ("- 구조·흐름·관계를 그림으로 보여야 하면 선 문자(│ ─ ┌ +---+)로 그리지 말고 ```diagram 블록으로 씁니다"
             "(순서대로 주고받는 메시지만 ```mermaid sequenceDiagram).\n"
             "  ```diagram 문법: `제목: 글`, `[묶음] #파랑`, `id: 상자 이름 | 메모 #초록`, `a -> b: 화살표 글` 한 줄에 하나.\n")


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for a diagram, and with no other."""
    return ([RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}
