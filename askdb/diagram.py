"""Diagrams of the wiki (design wiki more §6): a subset of the Mermaid flowchart and sequence
syntax, read here; `diagram_svg` draws it (and askdb's own ```diagram spec, and a few more Mermaid
kinds) in one editorial look. Pure, no I/O; every loop is bounded by the caps.

The source is data: every label is escaped, and the drawing must pass `svg.safe` or it is refused.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

MAX_SOURCE, MAX_LABEL, MAX_NODES, MAX_EDGES, MAX_PARTICIPANTS, MAX_MESSAGES = 20_000, 200, 200, 400, 60, 300
MAX_DUMMIES = 1500
FONT, LINE, PAD, WRAP = 14, 18, 12, 16 * 14
OTHER_KINDS = {"gantt", "classdiagram", "journey", "pie", "mindmap", "gitgraph", "quadrantchart",
               "requirementdiagram", "c4context", "xychart-beta", "sankey-beta", "block-beta"}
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
    qa: dict = field(default_factory=dict)   # the layout_qa record of the picture (design section 1)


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
    both: bool = False


ID = re.compile(r"[^\s\[\](){}<>|;&\"'=.\-]+(?:[-.](?![-.>=])[^\s\[\](){}<>|;&\"'=.\-]+)*")
# ([ ]) a stadium (a person or role), [( )] a cylinder (data): diagram_svg draws each by its role
SHAPES = (("([", "])", "pill"), ("[(", ")]", "can"), ("[[", "]]", "sub"), ("((", "))", "circle"), ("{{", "}}", "box"), (">", "]", "box"), ("[", "]", "box"), ("(", ")", "round"), ("{", "}", "diamond"))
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
                                      head=found.kind != "---", both=found.kind == "<-->"))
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


def rewrap(nodes: dict, most: int) -> None:
    """A layer with more than `most` boxes is split into rows of `most`: the later chunks go to new layers
    inserted below it, and every later layer moves down by what was inserted (edges keep pointing downward, long
    ones get their stand-ins in `arrange`)."""
    by_layer: dict[int, list] = {}
    for key, node in nodes.items():
        by_layer.setdefault(node.layer, []).append(key)
    shift = 0
    for layer in sorted(by_layer):
        keys = by_layer[layer]
        chunks = [keys[i:i + most] for i in range(0, len(keys), most)]
        for c, chunk in enumerate(chunks):
            for key in chunk:
                nodes[key].layer = layer + shift + c
        shift += len(chunks) - 1


def _inversions(pairs: list) -> int:
    """Crossings between two layers: pairs (position above, position below) of every edge between them."""
    pairs = sorted(pairs)
    tree: dict[int, int] = {}
    size = max((p[1] for p in pairs), default=0) + 2
    tree = [0] * (size + 1)
    seen = 0
    total = 0
    for _, low in pairs:
        i, below = low + 1, 0
        while i > 0:
            below += tree[i]
            i -= i & -i
        total += seen - below
        i = low + 1
        while i <= size:
            tree[i] += 1
            i += i & -i
        seen += 1
    return total


def _crossings(layers: list, up: dict) -> int:
    total = 0
    for i in range(1, len(layers)):
        place = {key: at for at, key in enumerate(layers[i - 1])}
        pairs = [(place[o], at) for at, key in enumerate(layers[i]) for o in up[key] if o in place]
        total += _inversions(pairs)
    return total


def _pair_cross(u: str, v: str, place_up: dict, place_down: dict, up: dict, below: dict) -> int:
    """Crossings between the edges of u and of v (u left of v) towards the layers above and below."""
    total = 0
    for near, place in ((up, place_up), (below, place_down)):
        a = [place[o] for o in near[u] if o in place]
        b = [place[o] for o in near[v] if o in place]
        total += sum(1 for x in a for y in b if x > y)
    return total


def _order_layers(layers: list, every: dict, up: dict, below: dict, plan) -> None:
    """Barycentre (then median) sweeps that keep the best order seen, boxes with no neighbour keep their
    slot, then adjacent swaps while they remove crossings."""
    best = [list(layer) for layer in layers]
    best_cross = _crossings(layers, up)
    for sweep in range(plan.sweeps):
        if not best_cross:
            break
        downward = sweep % 2 == 0
        near = up if downward else below
        use_median = plan.median and sweep >= 4
        for i in range(1, len(layers)) if downward else range(len(layers) - 2, -1, -1):
            beside = layers[i - 1 if downward else i + 1]
            place = {key: at for at, key in enumerate(beside)}
            mean = {}
            for at, key in enumerate(layers[i]):
                found = sorted(place[other] for other in near[key] if other in place)
                if not found:
                    mean[key] = None
                elif use_median:
                    mid = len(found) // 2
                    mean[key] = found[mid] if len(found) % 2 else (found[mid - 1] + found[mid]) / 2
                else:
                    mean[key] = sum(found) / len(found)
            if any(every[k].group is not None for k in layers[i]):   # groups stay together (as in the plain sweep)
                filled = {k: (mean[k] if mean[k] is not None else at) for at, k in enumerate(layers[i])}
                grouped: dict = {}
                for key in layers[i]:
                    grouped.setdefault(every[key].group, []).append(filled[key])
                layers[i].sort(key=lambda k: (sum(grouped[every[k].group]) / len(grouped[every[k].group])
                                              if every[k].group is not None else filled[k],
                                              -1 if every[k].group is None else every[k].group, filled[k]))
            else:
                slots = [at for at, k in enumerate(layers[i]) if mean[k] is not None]
                moved = sorted((k for k in layers[i] if mean[k] is not None),
                               key=lambda k: (mean[k], layers[i].index(k)))
                for at, k in zip(slots, moved):
                    layers[i][at] = k
        cross = _crossings(layers, up)
        if cross < best_cross:
            best, best_cross = [list(layer) for layer in layers], cross
    layers[:] = best
    # transpose: swap neighbours while that removes crossings
    for _ in range(24):
        gained = False
        for i, layer in enumerate(layers):
            if any(every[k].group is not None for k in layer):
                continue
            place_up = {k: at for at, k in enumerate(layers[i - 1])} if i else {}
            place_down = {k: at for at, k in enumerate(layers[i + 1])} if i + 1 < len(layers) else {}
            for at in range(len(layer) - 1):
                u, v = layer[at], layer[at + 1]
                if _pair_cross(v, u, place_up, place_down, up, below) < _pair_cross(u, v, place_up, place_down, up, below):
                    layer[at], layer[at + 1] = v, u
                    gained = True
        if not gained:
            break


def _resolve(wanted: list, gaps: list, weight: list) -> list:
    """Positions nearest to `wanted` (least squares) that keep every neighbour at least its gap apart (pool
    adjacent violators on the positions minus the gaps' running sum)."""
    offset = [0.0]
    for g in gaps:
        offset.append(offset[-1] + g)
    blocks: list = []   # [sum of weight*target, weight, count]
    for k, want in enumerate(wanted):
        blocks.append([weight[k] * (want - offset[k]), weight[k], 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            top = blocks.pop()
            blocks[-1][0] += top[0]
            blocks[-1][1] += top[1]
            blocks[-1][2] += top[2]
    out: list = []
    for total, w, count in blocks:
        out += [total / w] * count
    return [y + o for y, o in zip(out, offset)]


def _centre(every: dict, layers: list, up: dict, below: dict) -> None:
    """x of every box: packed left to right, then two rounds of pulling each layer towards its neighbours
    above (down pass) and below (up pass); a parent ends centred over its children."""
    def gap(a: str, b: str) -> float:
        return every[a].w / 2 + every[b].w / 2 + 32 + getattr(every[a], "pad_r", 0) + getattr(every[b], "pad_l", 0)

    for layer in layers:
        x = 0.0
        for at, key in enumerate(layer):
            if at:
                x += gap(layer[at - 1], key)
            every[key].x = x
    weight = {key: (3.0 if node.shape == "dummy" else 1.0) for key, node in every.items()}

    def pull(i: int, near: dict) -> None:
        layer = layers[i]
        wanted, strength = [], []
        for key in layer:
            found = [every[o].x for o in near[key]]
            wanted.append(sum(found) / len(found) if found else every[key].x)
            strength.append(weight[key] * (1.0 if found else 0.1))   # a box with nothing to follow gives way
        placed = _resolve(wanted, [gap(a, b) for a, b in zip(layer, layer[1:])], strength)
        for key, x in zip(layer, placed):
            every[key].x = x

    for _ in range(2):
        for i in range(1, len(layers)):
            pull(i, up)
        for i in range(len(layers) - 2, -1, -1):
            pull(i, below)


def arrange(nodes: dict, down: list, plan=None):
    """Order the layers (with stand-ins for long edges) and give every one a place across. `plan`
    (layout_qa.Plan) asks for more sweeps, medians, centred parents; None or the default plan is the original."""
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
    better = plan is not None and (plan.sweeps != 4 or plan.median or plan.centre)
    if better:
        _order_layers(layers, every, up, below, plan)
    for sweep in range(0 if better else 4):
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
    if plan is not None and plan.centre:
        _centre(every, layers, up, below)
        return every, layers, chains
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


# --- sequence ------------------------------------------------------------------------------------

# Read by hand, not by one regex: `\s*[+-]?\s*([^:]+?)\s*` took minutes on a line of spaces. ARROW is a flat
# list of literals (no nested repeat, nothing to backtrack into); a longer arrow comes before its prefix.
ARROW = re.compile(r"<<-->>|<<->>|-->>|->>|--x|-x|--\)|-\)|-->|->")
NOTE = re.compile(r"note\s+(over|left of|right of)\s(.*)", re.IGNORECASE | re.DOTALL)


def message_of(text: str) -> tuple[str, str, str, str] | None:
    """(from, arrow, to, words) of `A ->> B: words`, or None; `+`/`-` before `to` is read by `shorthand_of`."""
    found = shorthand_of(text)
    return found[:4] if found else None


def shorthand_of(text: str) -> tuple[str, str, str, str, str] | None:
    """(from, arrow, to, words, sign) of `A ->>+ B: words`; sign "+" activates `to`, "-" ends `from`'s activation."""
    arrow_at = ARROW.search(text, 1)
    if not arrow_at:
        return None
    rest = text[arrow_at.end():]
    target, colon, said = rest.partition(":")
    target = target.strip()
    sign = ""
    if target[:1] in ("+", "-"):
        sign, target = target[0], target[1:].strip()
    if not colon or not target:
        return None
    return text[:arrow_at.start()].strip(), arrow_at[0], target, said.strip(), sign


def note_of(text: str) -> tuple[str, str, str] | None:
    found = NOTE.fullmatch(text)
    if not found:
        return None
    names, colon, said = found[2].partition(":")
    if not colon or not names.strip():
        return None
    return found[1], names.strip(), said.strip()
FRAMES = {"loop": "반복", "alt": "조건", "opt": "선택", "par": "동시", "critical": "필수", "break": "중단", "rect": ""}
DIVIDERS = ("else", "and", "option")


def read_sequence(lines: list):
    """(who, items): who maps a participant to its name; items, in order:
    ("message", from, to, arrow, words, sign) · ("note", where, names, words) · ("open", frame, words) ·
    ("else", "", words) · ("end",) · ("activate", who) · ("deactivate", who) · ("autonumber", start, step) (start
    None: numbering stops) · ("actor", who) (drawn as a person, not a box). `box ... end` is read and not drawn."""
    who: dict[str, str] = {}
    items: list[tuple] = []
    frames: list[str] = []   # the open frames; "box" draws nothing
    drawn = 0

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
        rest = rest.strip()
        low = first.lower()
        if low in ("create", "destroy") and rest.split(" ", 1)[0] in ("participant", "actor"):
            first, _, rest = rest.partition(" ")
            low, rest = first, rest.strip()
        if low in ("participant", "actor"):
            key, _, alias = rest.partition(" as ")
            known = key.strip() in who
            key = one(key, number)
            if alias:
                who[key] = label_of(alias, number)
            if low == "actor" and not known:
                items.append(("actor", key))
            continue
        if low == "autonumber":
            words = rest.split()
            if words[:1] == ["off"]:
                items.append(("autonumber", None, 1))
            else:
                numbers = [int(w) for w in words[:2] if w.isdigit() and len(w) <= 6]
                items.append(("autonumber", numbers[0] if numbers else 1, numbers[1] if len(numbers) > 1 else 1))
            continue
        if low == "box":
            frames.append("box")
            continue
        if text == "end" and frames and frames[-1] == "box":
            frames.pop()
            continue
        if drawn >= MAX_MESSAGES:
            raise DiagramError(number, f"줄은 {MAX_MESSAGES}개까지 그립니다.", "too_big")
        drawn += 1
        if low in ("activate", "deactivate"):
            items.append((low, one(rest, number)))
        elif low in FRAMES:
            frames.append(low)
            items.append(("open", FRAMES[low], "" if low == "rect" else label_of(rest, number)))
        elif low in DIVIDERS:
            if not frames or frames[-1] == "box":
                raise DiagramError(number, f"{first} 는 alt 안에서만 씁니다.")
            items.append(("else", "", label_of(rest, number)))
        elif text == "end":
            if not frames:
                raise DiagramError(number, "짝이 없는 end 입니다.")
            frames.pop()
            items.append(("end",))
        elif note := note_of(text):
            names = [one(part, number) for part in note[1].split(",")[:2]]
            items.append(("note", note[0].lower(), names, label_of(note[2], number)))
        elif message := shorthand_of(text):
            a = one(message[0], number)
            items.append(("message", a, one(message[2], number), message[1], label_of(message[3], number), message[4]))
        else:
            raise DiagramError(number, "이 줄은 지원하지 않는 문법입니다.")
    if frames:
        raise DiagramError(lines[-1][0], "틀을 닫는 end 가 없습니다.")
    if not who:
        raise DiagramError(1, "그릴 것이 없습니다.")
    return who, items


# --- the door -------------------------------------------------------------------------------------

def lines_of(source: str) -> list[tuple[int, str]]:
    """(line number, text) of the lines that say something; `a; b` is two lines where that is safe."""
    if not isinstance(source, str) or len(source) > MAX_SOURCE:
        raise DiagramError(1, f"다이어그램 코드는 {MAX_SOURCE}자까지입니다.", "too_big")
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
    return lines


def render(source: str, theme: str = "light", view: int = 680) -> Drawn:
    """The drawing of `source` for the app (an <img> of the theme's colours on the app's paper), or
    DiagramError with the line and why in Korean. `view`: the width it will be shown in (layout_qa.VIEWS)."""
    from . import diagram_svg   # it reads with the functions above

    theme = theme if theme in ("light", "dark") else "light"
    picture = diagram_svg.render("mermaid", source, theme, diagram_svg.APP_PAPER[theme], view=view)
    return Drawn(picture.svg, picture.width, picture.height, picture.qa)


# --- a diagram asked for in a conversation ------------------------------------------------------

# The same words as `ASKED` of static/boxdiagram.js (tests/test_chat_diagram.py keeps the two equal).
ASKED = re.compile(r"다이어그램|순서도|흐름도|플로우|시퀀스|관계도|구조도|구성도|아키텍처|diagram|flow ?chart|flow|mermaid|architecture",
                   re.IGNORECASE)
# askdb's own box diagram (static/boxdiagram.js draws it in the page): the syntax, and two drawings of it.
SYNTAX = """```diagram 문법(한 줄에 하나):
제목: 그림 제목            (선택)
[묶음 이름]                묶음(층). 아래 상자들이 다음 [묶음]까지 이 묶음에 든다. 색 #파랑 등은 선택
id: 상자 이름 | 짧은 메모 #강조   상자. id 는 영문·숫자·한글, 메모와 색은 선택
a -> b: 화살표 글            화살표. 글은 선택, a -> b -> c 처럼 이어도 되고 <-> 는 양쪽
모양(선택): 상자 줄 끝에 @판단 @데이터 @사람 @외부 @메모. 선: a ~> b 점선, a ..> b 점점선
색은 #강조 #파랑 #초록 #주황 #빨강 #보라 #청록 #회색 만 쓴다. 묶음이 없으면 화살표 순서대로 위에서 아래로 놓인다."""
# How a good drawing is made (the editorial rules askdb draws in; see diagram_svg).
PRINCIPLES = """그리는 원칙: 상자는 9개 이하로 한다(넘으면 개요 그림과 자세한 그림 둘로 나눈다).
빼도 뜻이 통하는 상자·화살표·글은 지운다. 늘 함께 다니는 두 상자는 하나로 합친다.
독자가 먼저 볼 상자 1~2개에만 #강조 를 붙이고 나머지는 색을 쓰지 않는다(무지개처럼 칠하지 않는다)."""
EXAMPLE_STRUCTURE = """```diagram
제목: 주문 시스템 구조
[화면]
web: 웹 화면 | 고객 주문
admin: 관리자 화면
[서버]
api: 주문 API #강조
pay: 결제 모듈 | 외부 PG 연동
[저장소]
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
ok: 바로 환불 #강조
review: 담당자 검토
req -> check
check -> ok: 예
check -> review: 아니오
```"""
RULE = f"""[다이어그램] 사용자가 그림(구조·흐름·관계·순서)을 요청했다. 글자 그림은 절대 그리지 않는다:
│ ─ ┌ ┐ └ ┘ ├ 같은 선 문자, +---+ 상자, 줄 사이의 ↓ ▼ v 화살표를 코드 블록에도 본문에도 쓰지 않는다.
대신 answer 에 ```diagram 블록을 넣는다(구조·구성·관계·흐름). 순서대로 주고받는 메시지(시퀀스)만 ```mermaid 의
sequenceDiagram 으로 쓴다. 블록 앞뒤에 짧은 설명 글을 붙인다.
{SYNTAX}
{PRINCIPLES}
예 1(구조):
{EXAMPLE_STRUCTURE}
예 2(흐름):
{EXAMPLE_FLOW}
상자 이름은 짧게(20자 안팎) 쓴다."""
# The wiki's AI: the same, shorter, for a page that needs a drawing.
WIKI_RULE = ("- 구조·흐름·관계를 그림으로 보여야 하면 선 문자(│ ─ ┌ +---+)로 그리지 말고 ```diagram 블록으로 씁니다"
             "(순서대로 주고받는 메시지만 ```mermaid sequenceDiagram).\n"
             "  ```diagram 문법: `제목: 글`, `[묶음]`, `id: 상자 이름 | 메모 #강조`, `a -> b: 화살표 글` 한 줄에 하나.\n"
             "  모양은 상자 줄 끝에 @판단 @데이터 @사람 @외부 @메모, 선은 `a ~> b` 점선 `a ..> b` 점점선.\n"
             "  상자는 9개 이하, 필요 없는 상자·화살표는 지우고, 가장 중요한 상자 1~2개에만 #강조 를 붙입니다.\n")


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for a diagram, and with no other."""
    return ([RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}
