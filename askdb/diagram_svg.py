"""Diagrams drawn as one self-contained SVG, for every place a diagram leaves the app: share files and
links, the answer report, slides. Pure Python, no I/O, deterministic: the same source gives the same bytes.

What is drawn: askdb's own ```diagram spec (the grammar of static/boxdiagram.js, ported here line by
line so both sides read a spec alike) and the Mermaid subset askdb reads (askdb/diagram.py: flowchart,
sequenceDiagram), plus stateDiagram, erDiagram and timeline in a small subset.

The look is an editorial design language adapted from diagram-design by Cathryn Lavery (MIT,
https://github.com/cathrynlavery/diagram-design; see askdb/NOTICE-diagram-design.txt): paper and ink,
one accent for one or two focal boxes, thin even strokes, no shadows, rounded right-angle connectors
with their own attach points, masked arrow labels, a 4px grid, sans for names and mono for technical
words. The rules are re-implemented here; no code of that project is used.

Safety: every word is data. It is escaped by `diagram.esc` (which also breaks up words that read like
an event handler, a URL or a style import), nothing here links, loads or runs, and the finished SVG
must pass `svg.safe` or the diagram is refused like any other unreadable one. A source that cannot be
drawn gives an honest "could not be drawn" box with the source under it, never a blank and never the
raw text as the picture.
"""
from __future__ import annotations

import base64
import copy
import functools
import html
import math
import re
import unicodedata
from dataclasses import dataclass, field

from . import diagram, layout_qa as lq, look as lk, svg as svgcheck, wave_base
from .diagram import DiagramError
from .layout_qa import P0, Plan

LANGS = frozenset({"diagram", "mermaid", "wave", "mindmap"})
KINDS = {"mindmap": "마인드맵", "flow": "흐름도", "box": "구조도", "sequence": "시퀀스 다이어그램", "state": "상태 다이어그램",
         "er": "관계도", "timeline": "타임라인", "wave": "파형"}

# --- the spec of static/boxdiagram.js ------------------------------------------------------------------

LIMITS = {"source": 20000, "lines": 400, "nodes": 60, "edges": 120, "groups": 12, "label": 80, "note": 200, "title": 120}
COLOURS = {
    "blue": "blue", "파랑": "blue", "파란색": "blue", "green": "green", "초록": "green", "초록색": "green", "녹색": "green",
    "orange": "orange", "주황": "orange", "주황색": "orange", "red": "red", "빨강": "red", "빨간색": "red",
    "purple": "purple", "보라": "purple", "보라색": "purple", "teal": "teal", "청록": "teal", "청록색": "teal",
    "gray": "gray", "grey": "gray", "회색": "gray", "강조": "accent", "accent": "accent", "focal": "accent",
}
ROLES = {
    "처리": "process", "판단": "decision", "데이터": "data", "사람": "actor", "외부": "external", "메모": "note",
    "process": "process", "decision": "decision", "data": "data", "actor": "actor", "external": "external", "note": "note",
}
_ID = r"[A-Za-z0-9_\uac00-\ud7a3][A-Za-z0-9_.\-\uac00-\ud7a3]{0,39}"
_ARROW = r"<?(?:->|~>|\.\.>)"
_TITLE = re.compile(r"(?:제목|title)\s*:\s*(.*)", re.IGNORECASE)
_GROUP = re.compile(r"\[([^\]\n]+)\]")
_NODE = re.compile(rf"({_ID})\s*:\s*(.+)")
_BARE = re.compile(rf"({_ID})")
_EDGE = re.compile(rf"({_ID})((?:\s*{_ARROW}\s*{_ID})+)\s*(?::\s*(.*))?")
_HOP = re.compile(rf"({_ARROW})\s*({_ID})")
_COLOUR = re.compile(r"\s*#(\S+)\Z")
_ROLE = re.compile(r"(?:^|\s+)@(\S+)\Z")
_MERMAID = re.compile(r"\s*(?:%%[^\n]*\n\s*)*(?:flowchart|graph|sequenceDiagram|stateDiagram(?:-v2)?|erDiagram|timeline)\b")


def _units(text: str) -> int:
    """Length as JavaScript counts it (UTF-16 code units)."""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def _clip(text, most: int) -> str:
    one = re.sub(r"\s+", " ", str(text)).strip()
    if _units(one) <= most:
        return one
    out, used = [], 0
    for c in one:
        used += 2 if ord(c) > 0xFFFF else 1
        if used > most - 1:
            break
        out.append(c)
    return "".join(out) + "…"


def _colour_of(text: str) -> tuple[str, str | None]:
    found = _COLOUR.search(text)
    if found and found[1].lower() in COLOURS:
        return text[:found.start()], COLOURS[found[1].lower()]
    return text, None


def _role_of(text: str) -> tuple[str, str | None]:
    found = _ROLE.search(text)
    if found and found[1].lower() in ROLES:
        return text[:found.start()], ROLES[found[1].lower()]
    return text, None


def _words_of(text: str) -> tuple[str, str | None, str | None]:
    """A box line's colour and role words, at its end in either order (boxdiagram.js wordsOf)."""
    colour = role = None
    for _ in range(2):
        if not colour:
            rest, found = _colour_of(text)
            if found:
                text, colour = rest, found
                continue
        if not role:
            rest, found = _role_of(text)
            if found:
                text, role = rest, found
                continue
        break
    return text, colour, role


def _style_of(arrow: str) -> str:
    return "dashed" if "~" in arrow else "dotted" if ".." in arrow else "solid"


def is_mermaid(source: str) -> bool:
    """A ```diagram fence that holds a Mermaid drawing is drawn as Mermaid (boxdiagram.js isMermaid)."""
    return bool(_MERMAID.match(str(source or "")))


def parse_spec(source: str) -> dict:
    """boxdiagram.js parseSpec: {title, groups, nodes, edges}, or DiagramError naming the line."""
    text = str(source if source is not None else "")
    if _units(text) > LIMITS["source"]:
        raise DiagramError(0, f"다이어그램이 너무 깁니다({LIMITS['source']:,}자까지).", "too_big")
    lines = text.split("\n")
    if len(lines) > LIMITS["lines"]:
        raise DiagramError(0, f"다이어그램은 {LIMITS['lines']}줄까지 그립니다.", "too_big")
    spec: dict = {"title": "", "groups": [], "nodes": [], "edges": []}
    by_id: dict[str, dict] = {}
    group = None

    def node(ident: str, line: int) -> dict:
        found = by_id.get(ident)
        if found is None:
            if len(by_id) >= LIMITS["nodes"]:
                raise DiagramError(line, f"상자는 {LIMITS['nodes']}개까지 그립니다.", "too_big")
            found = {"id": ident, "label": _clip(ident, LIMITS["label"]), "note": "", "colour": None, "group": None,
                     "line": line, "role": "process"}
            by_id[ident] = found
            spec["nodes"].append(found)
        return found

    for index, raw in enumerate(lines):
        number = index + 1
        line = raw.strip()
        if not line or line.startswith("%%") or line.startswith("//"):
            continue
        if re.fullmatch(r"(?:끝|end)", line, re.IGNORECASE):
            group = None
            continue
        found = _TITLE.fullmatch(line)
        if found:
            spec["title"] = _clip(found[1], LIMITS["title"])
            continue
        bare, colour = _colour_of(line)
        found = _GROUP.fullmatch(bare.strip())
        if found:
            if len(spec["groups"]) >= LIMITS["groups"]:
                raise DiagramError(number, f"묶음은 {LIMITS['groups']}개까지 그립니다.", "too_big")
            group = {"name": _clip(found[1], LIMITS["label"]), "colour": colour, "index": len(spec["groups"])}
            spec["groups"].append(group)
            continue
        found = _EDGE.fullmatch(line)
        if found:
            ids, kinds = [found[1]], []
            for hop in _HOP.finditer(found[2]):
                kinds.append(hop[1])
                ids.append(hop[2])
            label = _clip(found[3], LIMITS["label"]) if found[3] else ""
            for i, kind in enumerate(kinds):
                if len(spec["edges"]) >= LIMITS["edges"]:
                    raise DiagramError(number, f"화살표는 {LIMITS['edges']}개까지 그립니다.", "too_big")
                a, b = node(ids[i], number), node(ids[i + 1], number)
                spec["edges"].append({"from": a["id"], "to": b["id"], "both": kind.startswith("<"),
                                      "label": label if i == len(kinds) - 1 else "", "style": _style_of(kind)})
            continue
        said, tone, role = _words_of(line)
        found = _NODE.fullmatch(said.strip()) or _BARE.fullmatch(said.strip())
        if not found and role:   # a role word that is the whole name stays the name (`db: @데이터`), as before
            said, tone, role = bare, colour, None
            found = _NODE.fullmatch(said.strip()) or _BARE.fullmatch(said.strip())
        if found:
            made = node(found[1], number)
            said = found[2] if found.lastindex and found.lastindex >= 2 else found[1]
            label, *rest = re.split(r"\s*\|\s*", said)[:2]
            made["label"] = _clip(label or found[1], LIMITS["label"])
            made["note"] = _clip(rest[0], LIMITS["note"]) if rest and rest[0] else made["note"]
            made["colour"] = tone or made["colour"]
            made["role"] = role or made["role"]
            if group is not None:
                made["group"] = group["index"]
            continue
        raise DiagramError(number, "이 줄을 읽지 못했습니다. `id: 이름`, `[묶음]`, `a -> b` 중 하나로 씁니다.")
    if not spec["nodes"]:
        raise DiagramError(0, "그릴 상자가 없습니다.")
    return spec


def spec_direction(spec: dict, layers: list[dict] | None = None) -> str:
    """boxdiagram.js directionOf: "LR" for a long, narrow flow without groups (more than four layers, none
    wider than two boxes), "TB" otherwise. A spec made by a program may say its own (slides' parts of a big
    drawing: "direction")."""
    if spec.get("direction") in ("LR", "TB"):
        return spec["direction"]
    if spec["groups"]:
        return "TB"
    layers = spec_layers(spec) if layers is None else layers
    return "LR" if len(layers) > 4 and max(len(layer["ids"]) for layer in layers) <= 2 else "TB"


def spec_layers(spec: dict) -> list[dict]:
    """boxdiagram.js layersOf: [{name, colour, ids}], top to bottom."""
    if spec["groups"]:
        layers = [{"name": g["name"], "colour": g["colour"], "ids": []} for g in spec["groups"]]
        loose = {"name": "", "colour": None, "ids": []}
        for n in spec["nodes"]:
            (loose if n["group"] is None else layers[n["group"]])["ids"].append(n["id"])
        return [layer for layer in [*layers, loose] if layer["ids"] or layer["name"]]
    out = {n["id"]: [] for n in spec["nodes"]}
    for e in spec["edges"]:
        if e["from"] != e["to"]:
            out[e["from"]].append(e["to"])
    state: dict[str, int] = {}
    forward = {n["id"]: [] for n in spec["nodes"]}
    for n in spec["nodes"]:
        if n["id"] in state:
            continue
        stack = [[n["id"], 0]]
        state[n["id"]] = 1
        while stack:
            top = stack[-1]
            nexts = out[top[0]]
            if top[1] >= len(nexts):
                state[top[0]] = 2
                stack.pop()
                continue
            there = nexts[top[1]]
            top[1] += 1
            if state.get(there) == 1:
                continue
            forward[top[0]].append(there)
            if there not in state:
                state[there] = 1
                stack.append([there, 0])
    rank = {n["id"]: 0 for n in spec["nodes"]}
    for _ in range(len(spec["nodes"])):
        moved = False
        for a, tos in forward.items():
            for b in tos:
                if rank[b] < rank[a] + 1:
                    rank[b] = rank[a] + 1
                    moved = True
        if not moved:
            break
    layers: list[dict] = []
    for n in spec["nodes"]:
        r = rank[n["id"]]
        while len(layers) <= r:
            layers.append({"name": "", "colour": None, "ids": []})
        layers[r]["ids"].append(n["id"])
    return [layer for layer in layers if layer["ids"]]


# --- tokens: the one look of askdb's drawings (static/look.json, read by askdb/look.py) -----------------

TONES = tuple(lk.get("tones"))
TOKENS = {mode: lk.colours(mode) for mode in lk.MODES}
APP_PAPER = {mode: TOKENS[mode]["app"] for mode in lk.MODES}   # the app's own --bg, for the pictures shown in it
SANS, MONO, SERIF = lk.font("sans"), lk.font("mono"), lk.font("serif")
_SW, _DASH, _TEXT = lk.get("stroke"), lk.get("dash"), lk.get("text")
_R, _SPACE, _ARROWHEAD = lk.get("radius"), lk.get("space"), lk.get("arrow")


def _type(style: str, fill: str = "ink", **extra) -> dict:
    spec = _TEXT[style]
    return {"fill": fill, "font": spec["font"], "size": spec["size"], "weight": spec["weight"], **extra}


_BOXES = {"box": {"fill": "node", "stroke": "ink", "sw": _SW["hair"]},
          "box-acc": {"fill": "acctint", "stroke": "acc", "sw": _SW["focal"]},
          **{f"box-{t}": {"fill": f"{t}-t", "stroke": t, "sw": _SW["hair"]} for t in TONES},
          "note": {"fill": "paper2", "stroke": "rule2", "sw": _SW["hair"]}}
# One class per drawn element; the CSS and the slide shapes are both made from this table.
LOOKS: dict[str, dict] = {
    "bg": {"fill": "paper"},
    **_BOXES,
    **{f"{name}-x": {**spec, "dash": _DASH["dashed"]} for name, spec in _BOXES.items()},   # an external system
    "grp": {"fill": "wash", "stroke": "rule", "sw": _SW["hair"]},
    "grp-acc": {"fill": "wash", "stroke": "acc", "sw": _SW["hair"]},
    **{f"grp-{t}": {"fill": "wash", "stroke": t, "sw": _SW["hair"]} for t in TONES},
    "frame": {"fill": "wash", "stroke": "rule2", "sw": _SW["hair"]},
    "tab": {"fill": "paper", "stroke": "rule2", "sw": _SW["hair"]},
    "mask": {"fill": "paper"},
    "dot": {"fill": "ink"},
    "dot-acc": {"fill": "acc"},
    "ring": {"fill": "none", "stroke": "ink", "sw": _SW["focal"]},
    "ln": {"fill": "none", "stroke": "muted", "sw": _SW["edge"]},
    "ln-dash": {"fill": "none", "stroke": "muted", "sw": _SW["edge"], "dash": _DASH["dashed"]},
    "ln-dot": {"fill": "none", "stroke": "muted", "sw": _SW["focal"], "dash": _DASH["dotted"]},
    "ln-thick": {"fill": "none", "stroke": "ink", "sw": _SW["thick"]},
    "ln-acc": {"fill": "none", "stroke": "acc", "sw": _SW["focal"]},
    "life": {"fill": "none", "stroke": "rule2", "sw": _SW["hair"], "dash": _DASH["dashed"]},
    "div": {"fill": "none", "stroke": "rule2", "sw": _SW["hair"], "dash": _DASH["dashed"]},
    "hair": {"fill": "none", "stroke": "rule2", "sw": _SW["hair"]},
    "base": {"fill": "none", "stroke": "ink", "sw": _SW["hair"]},
    "x": {"fill": "none", "stroke": "muted", "sw": _SW["focal"]},
    "hd": {"fill": "muted"},
    "hd-thick": {"fill": "ink"},
    "hd-acc": {"fill": "acc"},
    "title": _type("title"),
    "name": _type("name"),
    "sub": _type("sub", "soft"),
    "mono": _type("code", "muted"),
    "eye": {**_type("code", "soft"), "size": _TEXT["code"]["size"] - 2, "track": .14},
    "eye-k": _type("label", "soft"),
    "lbl": {**_type("code", "soft"), "size": _TEXT["code"]["size"] - 1, "track": .04},
    "lbl-k": _type("label", "soft"),
    "leg": _type("legend", "soft"),
    "fail": {**_type("sub", "soft"), "size": _TEXT["name"]["size"]},
}
CLASSES = frozenset({"dg-svg", "dg-n", "dg-e", "dg-key", *(f"dg-{name}" for name in LOOKS)}) | wave_base.CLASSES
FAMILIES = {"sans": SANS, "mono": MONO, "serif": SERIF}


def _vars(theme: str, paper: str | None) -> str:
    tokens = dict(TOKENS[theme])
    if paper:
        tokens["paper"] = paper
    return ";".join(f"--dg-{key}:{value}" for key, value in tokens.items())


def css(theme: str = "auto", paper: str | None = None, page: bool = False) -> str:
    """The rules of the classes. `theme`: "auto" (light, and dark where the reader's system is dark;
    print stays light), "light" or "dark". `page`: for a page that sets `--bg`, whose paper is the
    diagram's; labels are masked with it."""
    light = paper or ("var(--bg,#ffffff)" if page else None)
    dark = paper or ("var(--bg,#16181b)" if page else None)
    out = [f".dg-svg{{{_vars('dark' if theme == 'dark' else 'light', dark if theme == 'dark' else light)};"
           f"font-family:{SANS}}}"]
    if theme == "auto":
        out.append(f"@media screen and (prefers-color-scheme:dark){{.dg-svg{{{_vars('dark', dark)}}}}}")
    for name, look in LOOKS.items():
        rule = []
        if "fill" in look:
            rule.append("fill:none" if look["fill"] == "none" else f"fill:var(--dg-{look['fill']})")
        if "stroke" in look:
            rule.append(f"stroke:var(--dg-{look['stroke']});stroke-width:{look['sw']}")
        if "dash" in look:
            rule.append(f"stroke-dasharray:{look['dash']}")
        if "font" in look:
            rule.append(f"font-family:{FAMILIES[look['font']]};font-size:{look['size']}px")
            if look.get("weight", 400) != 400:
                rule.append(f"font-weight:{look['weight']}")
            if look.get("track"):
                rule.append(f"letter-spacing:{look['track']}em")
        out.append(f".dg-svg .dg-{name}{{{';'.join(rule)}}}")
    return "".join(out)


# Under each picture in a page: the source, and the picture to take away.
PAGE_CSS = (".dg-fig{margin:0 0 1em}.dg-scroll{overflow-x:auto;padding:.2em 0}"
            ".dg-fig svg{display:block;max-width:100%;height:auto}.dg-fig.dg-wide svg{max-width:none}"
            ".dg-src{margin:.3em 0 0}.dg-src summary{cursor:pointer;font-size:.85rem;color:var(--soft,var(--ink2,#5a6580))}"
            ".dg-src pre{margin:.4em 0 0}.dg-tools{margin:.2em 0 0;font-size:.85rem}"
            ".dg-fail{border:1px dashed var(--line,#b4b9c4);border-radius:6px;padding:.6rem .8rem;margin:0 0 1em}"
            ".dg-fail p{margin:0 0 .4em}"
            ".dg-qa{margin:.3em 0 0;font-size:.85rem;color:var(--soft,var(--ink2,#5a6580))}"
            ".dg-src ul{margin:.3em 0 0;padding-left:1.2em;font-size:.85rem}"
            "@media print{.dg-tools,.dg-fig .dg-src{display:none}.dg-scroll{overflow:visible}.dg-fig svg{max-width:100%}"
            ".dg-fig,.dg-fail{break-inside:avoid}}")


def page_css() -> str:
    """What a page with diagrams in it adds to its style sheet."""
    return css("auto", page=True) + wave_base.rules() + PAGE_CSS


# --- text ---------------------------------------------------------------------------------------------

def measure(text: str, size: float, mono: bool = False, weight: int = 400, track: float = 0) -> float:
    """A conservative width without fonts (lk.width): wide and full-width characters one em, marks
    nothing, the rest 0.62 em (mono) or 0.6 em (sans; 0.64 bold), plus letter spacing."""
    return lk.width(text, size, mono, weight >= 600, track)


def _look_width(text: str, name: str) -> float:
    spec = LOOKS[name]
    return measure(text, spec["size"], spec["font"] == "mono", spec.get("weight", 400), spec.get("track", 0))


def wrap(text: str, name: str, most: float) -> list[str]:
    """Lines no wider than `most` in the look `name`; `<br>` breaks a line; Korean words stay whole while
    they fit, Han and kana may break between characters (lk.wrap), a word longer than a line is cut."""
    measure_ = lambda s: _look_width(s, name)  # noqa: E731
    out: list[str] = []
    for part in re.split(r"<br\s*/?>|\n", str(text or ""), flags=re.IGNORECASE):
        line = ""
        for piece in lk._pieces(part):
            if line and measure_((line + piece).rstrip()) > most:
                out.append(line.rstrip())
                line = piece.lstrip()
            else:
                line += piece
            while measure_(line.rstrip()) > most and len(line) > 1:
                cut = len(line) - 1
                while cut > 1 and measure_(line[:cut]) > most:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return [line for line in out if line] or [""]


def _latin(text: str) -> bool:
    return all(ord(c) < 0x2E80 for c in text)


def label_look(text: str) -> str:
    """Arrow labels: mono for Latin words, 12px sans for Hangul (no mono face carries it)."""
    return "lbl" if _latin(text) else "lbl-k"


def up4(value: float) -> float:
    return math.ceil(value / 4 - 1e-9) * 4


def fmt(value: float) -> str:
    text = f"{value:.1f}".removesuffix(".0")
    return "0" if text == "-0" else text


# --- the scene ----------------------------------------------------------------------------------------

@dataclass
class Scene:
    """What is drawn, in px, in painting order. Items:
    ("rect", x, y, w, h, rx, look) · ("circle", cx, cy, r, look) · ("poly", points, look) ·
    ("path", points, look) (an open polyline, corners rounded) · ("line", x1, y1, x2, y2, look) ·
    ("text", x, y, words, look, anchor) · ("shape", "can"|"fold", x, y, w, h, look) (a cylinder, a note with a
    folded corner) · ("tip", words) (the full words of a shortened box: a <title> in its group) ·
    ("g", "n"|"e"|"key") · ("/g",)

    `model`: the same drawing by meaning, for a writer that draws native shapes (slides.py): "nodes" {key:
    {shape, x, y, w, h (top-left box), look, name_lines, note_lines, fields, label, role}}, "edges" [{a, b,
    points, look, end, start, label}], "groups" [{name, x, y, w, h, look}], "labels" [{edge, x, y, w, h, rows,
    look}], "legend" [(what, name, words)]; sequences: layout_sequence's geometry under "sequence"."""
    kind: str
    title: str = ""
    desc: str = ""
    items: list = field(default_factory=list)
    nodes: int = 0
    edges: int = 0
    model: dict = field(default_factory=dict)
    qa: lq.Model | None = None   # what was drawn, for layout_qa.check (never reaches to_svg)

    def rect(self, x, y, w, h, look, rx=0.0):
        self.items.append(("rect", x, y, w, h, rx, look))

    def circle(self, cx, cy, r, look):
        self.items.append(("circle", cx, cy, r, look))

    def poly(self, points, look):
        self.items.append(("poly", [tuple(p) for p in points], look))

    def path(self, points, look):
        self.items.append(("path", [tuple(p) for p in points], look))

    def line(self, x1, y1, x2, y2, look):
        self.items.append(("line", x1, y1, x2, y2, look))

    def shape(self, name, x, y, w, h, look):
        self.items.append(("shape", name, x, y, w, h, look))

    def tip(self, words):
        if words:
            self.items.append(("tip", words))

    def text(self, x, y, words, look, anchor="middle"):
        if words:
            self.items.append(("text", x, y, words, look, anchor))

    def lines(self, x, top, rows, look, step, anchor="middle"):
        """Rows of text whose first line box starts at `top`."""
        size = LOOKS[look]["size"]
        for i, row in enumerate(rows):
            self.text(x, top + i * step + (step + size * .7) / 2, row, look, anchor)

    def open(self, what):
        self.items.append(("g", what))
        if what == "n":
            self.nodes += 1
        elif what == "e":
            self.edges += 1

    def close(self):
        self.items.append(("/g",))


def bounds(scene: Scene) -> tuple[float, float, float, float]:
    if hasattr(scene, "bounds"):
        return scene.bounds()
    xs, ys = [], []
    for item in scene.items:
        kind = item[0]
        if kind == "rect":
            _, x, y, w, h, _, _ = item
            xs += [x, x + w]
            ys += [y, y + h]
        elif kind == "shape":
            _, _, x, y, w, h, _ = item
            xs += [x, x + w]
            ys += [y, y + h]
        elif kind == "circle":
            _, cx, cy, r, _ = item
            xs += [cx - r, cx + r]
            ys += [cy - r, cy + r]
        elif kind in ("poly", "path"):
            xs += [p[0] for p in item[1]]
            ys += [p[1] for p in item[1]]
        elif kind == "line":
            xs += [item[1], item[3]]
            ys += [item[2], item[4]]
        elif kind == "text":
            _, x, y, words, look, anchor = item
            w = _look_width(words, look)
            left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
            xs += [left, left + w]
            ys += [y - LOOKS[look]["size"], y + LOOKS[look]["size"] * .35]
    if not xs:
        return 0.0, 0.0, 1.0, 1.0
    return min(xs), min(ys), max(xs), max(ys)


def text_rect(item: tuple) -> tuple:
    """(x0, y0, x1, y1, size_px, words) of a ("text", ...) item, measured as `bounds` does."""
    _, x, y, words, look, anchor = item
    w = _look_width(words, look)
    left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
    size = LOOKS[look]["size"]
    return (left, y - size, left + w, y + size * .35, size, words)


def _texts_since(scene: Scene, start: int) -> list:
    return [text_rect(item) for item in scene.items[start:] if item[0] == "text"]


def _rounded(points: list, radius: float = 8) -> str:
    out = [f"M{fmt(points[0][0])} {fmt(points[0][1])}"]
    for (ax, ay), (bx, by), (cx, cy) in zip(points, points[1:], points[2:]):
        first, second = math.hypot(bx - ax, by - ay) or 1, math.hypot(cx - bx, cy - by) or 1
        r = min(radius, first / 2, second / 2)
        out.append(f"L{fmt(bx - (bx - ax) / first * r)} {fmt(by - (by - ay) / first * r)}"
                   f"Q{fmt(bx)} {fmt(by)} {fmt(bx + (cx - bx) / second * r)} {fmt(by + (cy - by) / second * r)}")
    out.append(f"L{fmt(points[-1][0])} {fmt(points[-1][1])}")
    return "".join(out)


PAD = _SPACE["pad"]
FOLD, CAP = 10, 6   # the folded corner of a note, the half height of a cylinder's end


def _shape_svg(name: str, x: float, y: float, w: float, h: float, look: str) -> str:
    if name == "can":   # one path: the whole top ellipse, then the sides and the front of the bottom
        rx, ry = w / 2, CAP
        d = (f"M{fmt(x)} {fmt(y + ry)}A{fmt(rx)} {fmt(ry)} 0 0 0 {fmt(x + w)} {fmt(y + ry)}"
             f"A{fmt(rx)} {fmt(ry)} 0 0 0 {fmt(x)} {fmt(y + ry)}Z"
             f"M{fmt(x)} {fmt(y + ry)}L{fmt(x)} {fmt(y + h - ry)}A{fmt(rx)} {fmt(ry)} 0 0 0 {fmt(x + w)} {fmt(y + h - ry)}"
             f"L{fmt(x + w)} {fmt(y + ry)}")
        return f'<path class="dg-{look}" d="{d}"/>'
    corner = min(FOLD, w / 4, h / 3)
    page = " ".join(f"{fmt(a)},{fmt(b)}" for a, b in
                    ((x, y), (x + w - corner, y), (x + w, y + corner), (x + w, y + h), (x, y + h)))
    flap = " ".join(f"{fmt(a)},{fmt(b)}" for a, b in
                    ((x + w - corner, y), (x + w - corner, y + corner), (x + w, y + corner)))
    return f'<polygon class="dg-{look}" points="{page}"/><polygon class="dg-{look}" points="{flap}"/>'


def _extent(scene: Scene) -> tuple[float, float, int, int]:
    """(left, top, width, height) of the picture: the bounds of what is drawn, a title row, and the padding."""
    left, top, right, bottom = bounds(scene)
    head = 0
    if scene.title:
        head = 40
        right = max(right, left + _look_width(scene.title, "title"))
    left, top = left - PAD, top - PAD - head
    return left, top, math.ceil(right + PAD - left), math.ceil(bottom + PAD - top)


def to_svg(scene: Scene, theme: str = "auto", paper: str | None = None, page: bool = False) -> tuple[str, int, int]:
    """(svg, width, height). `page`: the classes only, for a page that holds `page_css()`; otherwise
    the rules travel inside the picture (its own <style>) with a paper background."""
    if hasattr(scene, "svg"):
        return scene.svg(theme, paper, page)
    left, top, width, height = _extent(scene)
    esc = diagram.esc
    name = scene.title or KINDS.get(scene.kind, "다이어그램")
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" class="dg-svg" width="{width}" height="{height}" '
           f'viewBox="{fmt(left)} {fmt(top)} {width} {height}" role="img" aria-label="{esc(name[:200])}">'
           f"<title>{esc(name[:200])}</title><desc>{esc(scene.desc[:1500])}</desc>"]
    if not page:
        out.append(f"<style>{css(theme, paper)}</style>")
        out.append(f'<rect class="dg-bg" x="{fmt(left)}" y="{fmt(top)}" width="{width}" height="{height}"/>')
    if scene.title:
        out.append(f'<text class="dg-title" x="{fmt(left + PAD)}" y="{fmt(top + PAD + 18)}">{esc(scene.title)}</text>')
    for item in scene.items:
        kind = item[0]
        if kind == "rect":
            _, x, y, w, h, rx, look = item
            corner = f' rx="{fmt(rx)}"' if rx else ""
            out.append(f'<rect class="dg-{look}" x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}"{corner}/>')
        elif kind == "circle":
            _, cx, cy, r, look = item
            out.append(f'<circle class="dg-{look}" cx="{fmt(cx)}" cy="{fmt(cy)}" r="{fmt(r)}"/>')
        elif kind == "poly":
            points = " ".join(f"{fmt(x)},{fmt(y)}" for x, y in item[1])
            out.append(f'<polygon class="dg-{item[2]}" points="{points}"/>')
        elif kind == "path":
            out.append(f'<path class="dg-{item[2]}" d="{_rounded(item[1])}"/>')
        elif kind == "line":
            _, x1, y1, x2, y2, look = item
            out.append(f'<line class="dg-{look}" x1="{fmt(x1)}" y1="{fmt(y1)}" x2="{fmt(x2)}" y2="{fmt(y2)}"/>')
        elif kind == "text":
            _, x, y, words, look, anchor = item
            out.append(f'<text class="dg-{look}" x="{fmt(x)}" y="{fmt(y)}" text-anchor="{anchor}">{esc(words)}</text>')
        elif kind == "shape":
            out.append(_shape_svg(*item[1:]))
        elif kind == "tip":
            out.append(f"<title>{esc(item[1][:400])}</title>")
        elif kind == "g":
            out.append(f'<g class="dg-{item[1]}">')
        else:
            out.append("</g>")
    out.append("</svg>")
    return "".join(out), width, height


# --- shared drawing -----------------------------------------------------------------------------------

NAME_STEP, NOTE_STEP, WRAP_W = 18, 16, 176


def head(scene: Scene, tip: tuple, came: tuple, look: str = "hd") -> None:
    """A filled arrowhead (look arrow: 8 long, 7 wide) whose tip is `tip`, on a line coming from `came`."""
    dx, dy = tip[0] - came[0], tip[1] - came[1]
    d = math.hypot(dx, dy) or 1
    ux, uy = dx / d, dy / d
    length, half = _ARROWHEAD["length"], _ARROWHEAD["width"] / 2
    bx, by = tip[0] - length * ux, tip[1] - length * uy
    scene.poly([tip, (bx - half * uy, by + half * ux), (bx + half * uy, by - half * ux)], look)


def _back(point: tuple, toward: tuple, by: float) -> tuple:
    dx, dy = toward[0] - point[0], toward[1] - point[1]
    d = math.hypot(dx, dy) or 1
    return point[0] + dx / d * min(by, d / 2), point[1] + dy / d * min(by, d / 2)


def connector(scene: Scene, points: list, look: str = "ln", end: str = "head", start: str = "none") -> None:
    """A routed line; the stroke stops under each head so it never pokes through the tip. Returns the
    polygons of the end head and the start head (None where there is none), for the layout record."""
    heads = {"ln": "hd", "ln-dash": "hd", "ln-dot": "hd", "ln-thick": "hd-thick", "ln-acc": "hd-acc"}
    drawn = list(points)
    if end == "head":
        drawn[-1] = _back(points[-1], points[-2], 6)
    if start == "head":
        drawn[0] = _back(points[0], points[1], 6)
    scene.path(drawn, look)
    made = [None, None]
    if end == "head":
        head(scene, points[-1], points[-2], heads.get(look, "hd"))
        made[0] = scene.items[-1][1]
    elif end == "open":   # an open head (Mermaid's async `-)`): two strokes, no fill
        tip, came = points[-1], points[-2]
        dx, dy = tip[0] - came[0], tip[1] - came[1]
        d = math.hypot(dx, dy) or 1
        ux, uy = dx / d, dy / d
        length, half = _ARROWHEAD["length"] + 1, _ARROWHEAD["width"] / 2 + 1
        bx, by = tip[0] - length * ux, tip[1] - length * uy
        scene.line(bx - half * uy, by + half * ux, tip[0], tip[1], "x")
        scene.line(bx + half * uy, by - half * ux, tip[0], tip[1], "x")
    elif end == "cross":
        x, y = _back(points[-1], points[-2], 7)
        scene.line(x - 4, y - 4, x + 4, y + 4, "x")
        scene.line(x - 4, y + 4, x + 4, y - 4, "x")
    if start == "head":
        head(scene, points[0], points[1], heads.get(look, "hd"))
        made[1] = scene.items[-1][1]
    return made


def _simplify(points: list) -> list:
    out: list = []
    for p in points:
        p = (round(p[0], 1), round(p[1], 1))
        if out and abs(out[-1][0] - p[0]) < .05 and abs(out[-1][1] - p[1]) < .05:
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (abs(a[0] - b[0]) < .05 and abs(b[0] - p[0]) < .05) or (abs(a[1] - b[1]) < .05 and abs(b[1] - p[1]) < .05):
                out[-1] = p
                continue
        out.append(p)
    return out


class Labels:
    """Arrow labels placed beside a segment of their own line, clear of boxes and of each other."""

    def __init__(self, boxes: list, routes: dict | None = None):
        self.boxes = list(boxes)   # (x0, y0, x1, y1)
        self.placed: list = []
        self.routes = routes or {}
        self.own = None
        self.found: list = []   # {edge, x, y, w, h, rows, look} of each placed label, for the model
        self.relabel = False   # plan.relabel: every segment, both sides, slid along it, then rings around it

    def _free(self, r) -> bool:
        for b in self.boxes:
            if r[0] < b[2] + 2 and r[2] > b[0] - 2 and r[1] < b[3] + 2 and r[3] > b[1] - 2:
                return False
        for key, points in self.routes.items():   # nor on another arrow's line
            if key == self.own:
                continue
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                if min(ax, bx) - 3 < r[2] and max(ax, bx) + 3 > r[0] and min(ay, by) - 3 < r[3] and max(ay, by) + 3 > r[1]:
                    return False
        return all(not (r[0] < o[2] + 2 and r[2] > o[0] - 2 and r[1] < o[3] + 2 and r[3] > o[1] - 2)
                   for o in self.placed)

    def place(self, scene: Scene, points: list, words: str, near_start: bool = False, own=None) -> None:
        self.own = own
        look = label_look(words)
        step = 16 if look == "lbl-k" else 14
        rows = wrap(words, look, 160)
        w = up4(max(_look_width(r, look) for r in rows) + 8)
        h = len(rows) * step + 2
        segments = list(zip(points, points[1:]))
        middle = (len(segments) - 1) / 2
        order = sorted(range(len(segments)), key=lambda i: (i if near_start else abs(i - middle), i))
        if self.relabel:
            return self._place_free(scene, segments, order, rows, look, step, w, h)
        tried = []
        for i in order:
            (ax, ay), (bx, by) = segments[i]
            length = math.hypot(bx - ax, by - ay)
            mx, my = (ax + bx) / 2, (ay + by) / 2
            if abs(ay - by) < .5 and length >= w + 12:     # horizontal: above, then below
                tried += [(mx - w / 2, ay - 6 - h), (mx - w / 2, ay + 6)]
            elif abs(ax - bx) < .5 and length >= h + 12:   # vertical: beside
                tried += [(ax + 6, my - h / 2), (ax - 6 - w, my - h / 2)]
        for x, y in tried:
            r = (x, y, x + w, y + h)
            if self._free(r):
                return self._put(scene, r, rows, look, step)
        (ax, ay), (bx, by) = max(segments, key=lambda s: math.hypot(s[1][0] - s[0][0], s[1][1] - s[0][1]))
        x, y = (ax + bx) / 2 - w / 2, (ay + by) / 2 - h / 2
        for shift in range(0, 400, 8):   # nothing free beside the line: on it, the mask keeps it readable
            for dy in ((shift, -shift) if shift else (0,)):
                r = (x, y + dy, x + w, y + dy + h)
                if self._free(r):
                    return self._put(scene, r, rows, look, step)
        self._put(scene, (x, y, x + w, y + h), rows, look, step)

    def _place_free(self, scene, segments, order, rows, look, step, w, h):
        """Every segment of the line, both sides, slid along it; then rings around the longest one. Never on a box."""
        def slides(lo: float, hi: float, size: float) -> list:
            centre = (lo + hi) / 2 - size / 2
            if hi - lo < size:
                return [centre]
            room = (hi - lo - size) / 2
            out = [centre]
            for k in range(1, int(room // 8) + 1):
                out += [centre - 8 * k, centre + 8 * k]
            return out

        for need_room in (True, False):
            for i in order:
                (ax, ay), (bx, by) = segments[i]
                length = math.hypot(bx - ax, by - ay)
                if abs(ay - by) < .5:
                    if need_room and length < w + 12:
                        continue
                    for x in slides(min(ax, bx), max(ax, bx), w):
                        for y in (ay - 6 - h, ay + 6):
                            if self._free((x, y, x + w, y + h)):
                                return self._put(scene, (x, y, x + w, y + h), rows, look, step)
                elif abs(ax - bx) < .5:
                    if need_room and length < h + 12:
                        continue
                    for y in slides(min(ay, by), max(ay, by), h):
                        for x in (ax + 6, ax - 6 - w):
                            if self._free((x, y, x + w, y + h)):
                                return self._put(scene, (x, y, x + w, y + h), rows, look, step)
        (ax, ay), (bx, by) = max(segments, key=lambda s: math.hypot(s[1][0] - s[0][0], s[1][1] - s[0][1]))
        cx, cy = (ax + bx) / 2, (ay + by) / 2
        for d in range(8, 160, 8):
            for ox, oy in ((0, -d), (0, d), (-d, 0), (d, 0), (-d, -d), (d, -d), (-d, d), (d, d)):
                r = (cx + ox - w / 2, cy + oy - h / 2, cx + ox + w / 2, cy + oy + h / 2)
                if self._free(r):
                    return self._put(scene, r, rows, look, step)
        r = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        self._put(scene, r, rows, look, step)

    def _put(self, scene, r, rows, look, step):
        self.placed.append(r)
        self.found.append({"edge": self.own, "x": r[0], "y": r[1], "w": r[2] - r[0], "h": r[3] - r[1],
                           "rows": list(rows), "look": look})
        if scene.qa is not None:
            scene.qa.tags.append(lq.Tag(-1 if self.own is None else self.own, tuple(r)))
        scene.rect(r[0], r[1], r[2] - r[0], r[3] - r[1], "mask", 2)
        scene.lines((r[0] + r[2]) / 2, r[1] + 1, rows, look, step)


# --- layered graphs (flowchart, box diagram without groups, state, ER) ----------------------------------

ROUND_SHAPES = ("diamond", "circle", "start", "end")
_WRAP = lk.get("wrap")
LINES = _WRAP["lines"]
ROLE_INFO = lk.get("roles")
EDGE_INFO = lk.get("edges")
# Box shapes by role (look roles); Mermaid's shapes map onto them, the round box and the subroutine are processes.
ROLE_SHAPE = {"process": "box", "decision": "diamond", "data": "can", "actor": "pill", "external": "ext", "note": "fold"}
SHAPE_ROLE = {"box": "process", "round": "process", "sub": "process", "diamond": "decision", "can": "data",
              "pill": "actor", "ext": "external", "fold": "note"}
LINE_STYLE = {"solid": "ln", "dashed": "ln-dash", "dotted": "ln-dot"}
STYLE_OF_LINE = {"ln": "solid", "ln-thick": "solid", "ln-acc": "solid", "ln-dash": "dashed", "ln-dot": "dotted"}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<br\s*/?>", " ", str(text or ""), flags=re.IGNORECASE)).strip()


def fit(node) -> None:
    """Width and height of a box from its words (real orientation). A name is wrapped to look wrap.node
    and kept to look wrap.lines lines (the note too); what is cut ends in "…" and the box carries the full
    words as a tooltip (`node.tip`). Each role has its least size (look roles)."""
    node.name_lines, cut = lk.fit_label(node.label, WRAP_W, LINES, "name") if node.label else ([""], False)
    note = getattr(node, "note", "")
    node.note_lines, cut_note = lk.fit_label(note, WRAP_W, LINES, "sub") if note else ([], False)
    node.tip = " — ".join(w for w in (_plain(node.label), _plain(note)) if w) if cut or cut_note else ""
    fields = getattr(node, "fields", None)
    widths = [_look_width(t, "name") for t in node.name_lines] + [_look_width(t, "sub") for t in node.note_lines]
    tall = len(node.name_lines) * NAME_STEP + (4 + len(node.note_lines) * NOTE_STEP if node.note_lines else 0)
    shape = node.shape
    least = ROLE_INFO[SHAPE_ROLE[shape]] if shape in SHAPE_ROLE else {"width": 96, "height": 40}
    if shape == "start":
        node.w = node.h = 16
    elif shape == "end":
        node.w = node.h = 20
    elif shape == "entity":
        widths += [_look_width(t, "mono") for t in fields]
        node.w = up4(max(max(widths) + 24, 120))
        node.h = up4(32 + max(len(fields), 1) * 16 + 8)
    elif shape == "diamond":
        node.w, node.h = up4(max(max(widths) * 1.5 + 36, least["width"])), up4(max(tall * 1.7 + 24, least["height"]))
    elif shape == "circle":
        node.w = node.h = up4(max(max(widths) + 28, tall + 28, 56))
    else:
        extra = {"sub": 12, "pill": 12, "fold": FOLD}.get(shape, 0)
        node.w = up4(max(max(widths) + 32 + extra, least["width"]))
        node.h = up4(max(tall + 20 + (2 * CAP if shape == "can" else 0), least["height"]))


def draw_node(scene: Scene, node) -> None:
    x, y, w, h = node.x - node.w / 2, node.y - node.h / 2, node.w, node.h
    look_ = getattr(node, "look", "box")
    first = len(scene.items)
    scene.open("n")
    if scene.qa is not None:
        scene.qa.boxes.append(lq.Box(node.id, node.shape, node.x, node.y, node.w, node.h,
                                        bool(getattr(node, "turned", False)), CAP if node.shape == "can" else 0,
                                        getattr(node, "group", None), getattr(node, "layer", None)))
    scene.tip(getattr(node, "tip", ""))
    middle = node.y
    if node.shape == "start":
        scene.circle(node.x, node.y, 7, "dot")
    elif node.shape == "end":
        scene.circle(node.x, node.y, 9, "ring")
        scene.circle(node.x, node.y, 5, "dot")
    elif node.shape == "diamond":
        scene.poly([(node.x, y), (x + w, node.y), (node.x, y + h), (x, node.y)], look_)
    elif node.shape == "circle":
        scene.circle(node.x, node.y, w / 2, look_)
    elif node.shape == "can":
        scene.shape("can", x, y, w, h, look_)
        middle = node.y + CAP / 2
    elif node.shape == "fold":
        scene.shape("fold", x, y, w, h, "note" if look_ == "box" else look_)
    elif node.shape == "entity":
        scene.rect(x, y, w, h, look_, _R["node"])
        scene.text(x + 12, y + 20, node.label, "name", "start")
        scene.line(x, y + 30, x + w, y + 30, "hair")
        for i, row in enumerate(node.fields):
            scene.text(x + 12, y + 30 + 16 + i * 16, row, "mono", "start")
        scene.close()
        if scene.qa is not None:
            scene.qa.boxes[-1].texts = _texts_since(scene, first)
        return
    else:
        rx = (min(h / 2, 20) if node.shape == "round" else min(w, h) / 2 if node.shape == "pill"
              else _R["group"] if node.shape == "state" else _R["node"])
        scene.rect(x, y, w, h, f"{look_}-x" if node.shape == "ext" else look_, rx)
        if node.shape == "sub":
            scene.line(x + 7, y, x + 7, y + h, "hair")
            scene.line(x + w - 7, y, x + w - 7, y + h, "hair")
    if node.shape not in ("start", "end"):
        tall = len(node.name_lines) * NAME_STEP + (4 + len(node.note_lines) * NOTE_STEP if node.note_lines else 0)
        top = middle - tall / 2
        scene.lines(node.x, top, node.name_lines, "name", NAME_STEP)
        scene.lines(node.x, top + len(node.name_lines) * NAME_STEP + 4, node.note_lines, "sub", NOTE_STEP)
    scene.close()
    if scene.qa is not None:
        scene.qa.boxes[-1].texts = _texts_since(scene, first)


def _port_y(node, x: float, below: bool) -> float:
    """Where a vertical line at `x` meets the node's border (laid-out orientation)."""
    hw, hh = node.w / 2, node.h / 2
    dx = abs(x - node.x)
    if node.shape == "diamond":
        reach = hh * max(0.0, 1 - dx / hw)
    elif node.shape in ("circle", "start", "end"):
        r = hw
        reach = math.sqrt(max(r * r - dx * dx, 0))
    elif node.shape == "can" and not getattr(node, "turned", False):   # the curve of the ends
        reach = hh - CAP + CAP * math.sqrt(max(1 - (dx / hw) ** 2, 0))
    elif node.shape == "pill" and getattr(node, "turned", False):     # laid sideways: the round ends face the lines
        reach = hh - hw + math.sqrt(max(hw * hw - dx * dx, 0))
    else:
        reach = hh
    return node.y + reach if below else node.y - reach


def _port_x(node, y: float, right: bool) -> float:
    """Where a level line at `y` meets the node's border (the box diagram's bands)."""
    hw, hh = node.w / 2, node.h / 2
    dy = min(abs(y - node.y), hh)
    if node.shape == "diamond":
        reach = hw * max(0.0, 1 - dy / hh)
    elif node.shape == "pill":
        r = min(hw, hh)
        reach = hw - r + math.sqrt(max(r * r - dy * dy, 0))
    else:
        reach = hw
    return node.x + reach if right else node.x - reach


def _spread(node, count: int, half: bool = False) -> list[float]:
    """The x of `count` attach points across a box's side. `half`: a half step to the right, so the points of the
    side that lines arrive on do not stand under those of the box above (plan.track > 8, two or more)."""
    if node.shape in ROUND_SHAPES:
        usable, left = node.w * .7, node.x - node.w * .35
    else:
        margin = min(max(8, 20 if node.shape in ("round", "pill", "can") else 8), node.w / 4)
        usable, left = node.w - 2 * margin, node.x - node.w / 2 + margin
    if node.shape in ("start", "end"):
        return [node.x] * count
    shift = usable / (count + 1) / 2 if half and count > 1 else 0
    return [left + usable * (k + 1) / (count + 1) + shift for k in range(count)]


def _lq_box(node) -> lq.Box:
    return lq.Box(node.id, node.shape, node.x, node.y, node.w, node.h, cap=CAP if node.shape == "can" else 0)


def _loop_route(node, k: int, sideways: bool, first: int = 0) -> list:
    """The k-th arrow of a box to itself: loops take the free sides in turn (right, left; across drawings:
    top, bottom), each further one on a side nested outside the one before, its two ends on the real border."""
    side, ring = (k + first) % 2, k // 2
    half = min(10 + 4 * ring, node.h / 2 - 3 if not sideways else node.w / 2 - 3)
    out = 24 + 12 * ring
    box = _lq_box(node)
    sign = 1 if side == 0 else -1
    if sideways:
        sign = -1 if side == 0 else 1    # top first
        edge = node.y + sign * node.h / 2
        ends = [node.y + sign * lq.reach_v(box, dx) for dx in (-half, half)]
        return [(node.x - half, ends[0]), (node.x - half, edge + sign * out), (node.x + half, edge + sign * out),
                (node.x + half, ends[1])]
    edge = node.x + sign * node.w / 2
    ends = [node.x + sign * lq.reach_h(box, dy) for dy in (-half, half)]
    return [(ends[0], node.y - half), (edge + sign * out, node.y - half), (edge + sign * out, node.y + half),
            (ends[1], node.y + half)]


def _loop_pads(nodes: dict, edges: list, sideways: bool) -> None:
    """Room beside a box for its loops, so a neighbour never stands in them (arrange reads pad_l, pad_r)."""
    count: dict = {}
    for edge in edges:
        if edge.a == edge.b:
            count[edge.a] = count.get(edge.a, 0) + 1
    for key, n in count.items():
        node = nodes[key]
        for side, mine in ((0, "pad_r" if not sideways else "pad_l"), (1, "pad_l" if not sideways else "pad_r")):
            rings = len(range(side, n, 2))
            if rings:
                setattr(node, mine, max(0, 24 + 12 * (rings - 1) - 16))


def _order_tracks(runs: list) -> list:
    """The runs of one gap from the top track down, so that runs that need not cross do not. A run is
    (key, lo, hi, tops, bottoms): its span, and the x of the legs that hang from above the gap and rise from below
    it. Run A above B crosses where a leg of A below its track stands inside B's span, and where a leg of B above
    its track stands inside A's span. Exact for up to 9 runs, otherwise neighbours are swapped while that helps."""
    n = len(runs)

    def cost(a: int, b: int) -> int:   # a above b
        _, alo, ahi, atops, abottoms = runs[a]
        _, blo, bhi, btops, bbottoms = runs[b]
        return (sum(1 for x in abottoms if blo + .5 < x < bhi - .5) + sum(1 for x in btops if alo + .5 < x < ahi - .5)
                + sum(1 for x in abottoms for y in btops if abs(x - y) < 10))   # one line over the other's leg

    if n <= 9:
        full = 1 << n
        best = [None] * full
        pick = [0] * full
        best[0] = 0
        for mask in range(full):
            if best[mask] is None:
                continue
            for j in range(n):
                if mask & (1 << j):
                    continue
                total = best[mask] + sum(cost(i, j) for i in range(n) if mask & (1 << i))
                nxt = mask | (1 << j)
                if best[nxt] is None or total < best[nxt]:
                    best[nxt], pick[nxt] = total, j
        order, mask = [], full - 1
        while mask:
            order.append(pick[mask])
            mask ^= 1 << pick[mask]
        order.reverse()
    else:
        table = [[cost(a, b) if a != b else 0 for b in range(n)] for a in range(n)]

        def total(order: list) -> int:
            return sum(table[a][b] for at, a in enumerate(order) for b in order[at + 1:])

        starts = [sorted(range(n), key=key) for key in (
            lambda i: (runs[i][1], runs[i][2]), lambda i: (-runs[i][2], -runs[i][1]),
            lambda i: (runs[i][3][0] if runs[i][3] else runs[i][1], i),
            lambda i: (-(runs[i][3][0] if runs[i][3] else runs[i][1]), i))]
        order, best_total = starts[0], None
        for start in starts:
            current = list(start)
            for _ in range(8):   # move each run to its cheapest place until nothing improves
                moved = False
                for item in list(current):
                    rest = [x for x in current if x != item]
                    before = [0]
                    for x in rest:
                        before.append(before[-1] + table[x][item])
                    after = [0]
                    for x in reversed(rest):
                        after.append(after[-1] + table[item][x])
                    after.reverse()
                    spots = [before[p] + after[p] for p in range(len(rest) + 1)]
                    here = current.index(item)
                    best_spot = min(range(len(spots)), key=lambda p: (spots[p], abs(p - here)))
                    if spots[best_spot] < spots[here] and best_spot != here:
                        rest.insert(best_spot, item)
                        current, moved = rest, True
                if not moved:
                    break
            cost_now = total(current)
            if best_total is None or cost_now < best_total:
                order, best_total = current, cost_now
    return [runs[i][0] for i in order]


def _even(nodes: dict) -> None:
    """Boxes of a layer that are rectangles take the layer's greatest size across it (laid-out height)."""
    tall: dict = {}
    plain = ("box", "round", "sub", "ext", "state", "fold")
    for node in nodes.values():
        if node.shape in plain:
            tall[node.layer] = max(tall.get(node.layer, 0), node.h)
    for node in nodes.values():
        if node.shape in plain:
            node.h = tall[node.layer]


LADDER_PORT = 12


def ladder(scene: Scene, nodes: dict, edges: list, groups: list, plan: Plan) -> None:
    """The fallback layout, clean by construction for any graph: the boxes in one column in topological order
    (the members of a group together, the group's frame around them); an arrow to the next box goes straight down the
    centre line; every other arrow leaves and enters by the side, forward ones in a corridor on the right and
    backward ones in a corridor on the left, each in its own lane 12px beyond the one before, the shorter
    ones nearest the boxes; the ports of a side are 12px apart; a box's arrows to itself sit between the box and
    the first lane; a label stands beside its own lane. Tall, but no line can cross a box or lie on another."""
    qa = scene.qa
    for node in nodes.values():
        node.turned = False
    diagram.layers_of(nodes, edges)
    first = sorted(range(len(nodes)), key=lambda i: (nodes[list(nodes)[i]].layer, i))
    keys = list(nodes)
    seq: list = []
    for i in first:
        key = keys[i]
        if key in seq:
            continue
        group = nodes[key].group
        seq += [key] if group is None else [k for j in first for k in [keys[j]]
                                            if nodes[k].group == group and k not in seq]
    at = {key: i for i, key in enumerate(seq)}
    for key in seq:
        nodes[key].layer = at[key]
        nodes[key].x = 0.0
    # which arrow goes where
    where: dict = {}   # edge index -> "loop" | "centre" | "right" | "left"
    taken: set = set()
    for i, edge in enumerate(edges):
        a, b = at[edge.a], at[edge.b]
        if a == b:
            where[i] = "loop"
        elif abs(a - b) == 1 and (min(a, b)) not in taken:
            taken.add(min(a, b))
            where[i] = "centre"
        else:
            where[i] = "right" if a < b else "left"
    side_edges: dict = {}   # (key, side) -> [edge index]
    for i, edge in enumerate(edges):
        if where[i] in ("right", "left"):
            for key in (edge.a, edge.b):
                side_edges.setdefault((key, where[i]), []).append(i)
    loops: dict = {}
    for i, edge in enumerate(edges):
        if where[i] == "loop":
            loops[edge.a] = loops.get(edge.a, 0) + 1
    cards = any(getattr(e, "cards", None) for e in edges)
    for (key, _), found in side_edges.items():   # room for the ports
        nodes[key].h = up4(max(nodes[key].h, LADDER_PORT * (len(found) + 1) + 8))
        if nodes[key].shape == "circle":
            nodes[key].w = nodes[key].h = max(nodes[key].w, nodes[key].h)
    # down the column
    heights: dict = {}
    for i, edge in enumerate(edges):
        if where[i] == "centre" and edge.label:
            look = label_look(edge.label)
            rows = wrap(edge.label, look, 160)
            heights[min(at[edge.a], at[edge.b])] = len(rows) * (16 if look == "lbl-k" else 14) + 20
    y = 0.0
    previous = None
    for index, key in enumerate(seq):
        node = nodes[key]
        if previous is not None:
            gap = max(40, heights.get(index - 1, 0), 56 if cards else 0)
            if node.group != previous.group:
                gap += (40 if node.group is not None else 0) + (24 if previous.group is not None else 0)
            y += gap
        node.y = y + node.h / 2
        y += node.h
        previous = node
    box_of = {key: _lq_box(nodes[key]) for key in seq}
    # attach points on the sides: 12px apart, in the order of where the other end is
    port: dict = {}
    for (key, side), found in side_edges.items():
        node = nodes[key]
        ordered = sorted(found, key=lambda i: (at[edges[i].b if edges[i].a == key else edges[i].a], i))
        for k, i in enumerate(ordered):
            dy = (k - (len(ordered) - 1) / 2) * LADDER_PORT
            reach = lq.reach_h(box_of[key], dy) or node.w / 2
            port[(i, key)] = (node.x + (reach if side == "right" else -reach), node.y + dy)
    # lanes: the shorter the span, the nearer the boxes
    wide = max(n.w for n in nodes.values())
    framed = 16 if groups else 0
    spare = (24 + 12 * ((max(loops.values()) + 1) // 2 - 1) if loops else 0)
    lane_x: dict = {}
    for side, sign in (("right", 1), ("left", -1)):
        mine = [i for i in range(len(edges)) if where[i] == side]
        mine.sort(key=lambda i: (abs(port[(i, edges[i].a)][1] - port[(i, edges[i].b)][1]), i))
        x = wide / 2 + framed + spare + 24
        for i in mine:
            lane_x[i] = sign * x
            roomy = 0
            if edges[i].label:
                look = label_look(edges[i].label)
                roomy = up4(max(_look_width(t, look) for t in wrap(edges[i].label, look, 160)) + 8) + 12
            x += max(LADDER_PORT, roomy)
    routes: dict = {}
    seen_loops: dict = {}
    for i, edge in enumerate(edges):
        a, b = nodes[edge.a], nodes[edge.b]
        if where[i] == "loop":
            k = seen_loops.get(edge.a, 0)
            seen_loops[edge.a] = k + 1
            first = 0 if len(side_edges.get((edge.a, "right"), ())) <= len(side_edges.get((edge.a, "left"), ())) else 1
            routes[i] = _simplify(_loop_route(a, k, False, first))   # on the side with the fewer lines
        elif where[i] == "centre":
            down = at[edge.a] < at[edge.b]
            routes[i] = [(0.0, a.y + (1 if down else -1) * lq.reach_v(box_of[edge.a], 0)),
                         (0.0, b.y - (1 if down else -1) * lq.reach_v(box_of[edge.b], 0))]
        else:
            start, end, lane = port[(i, edge.a)], port[(i, edge.b)], lane_x[i]
            routes[i] = _simplify([start, (lane, start[1]), (lane, end[1]), end])
    # frames, arrows, boxes, words
    heads = []
    for index, (name, tone) in enumerate(groups):
        members = [n for n in nodes.values() if n.group == index]
        if not members:
            continue
        top_ = min(n.y - n.h / 2 for n in members) - 16 - 24
        bottom = max(n.y + n.h / 2 for n in members) + 16
        half = max(n.w for n in members) / 2 + 16
        look = label_look(name).replace("lbl", "eye")
        half = max(half, _look_width(name, look) / 2 + 12)
        scene.rect(-half, top_, 2 * half, bottom - top_, f"grp-{tone}" if tone else "grp", 8)
        scene.text(-half + 12, top_ + 17, name, look, "start")
        heads.append((-half + 8, top_ + 4, -half + 16 + _look_width(name, look), top_ + 22))
        if qa is not None:
            qa.frames.append((-half, top_, half, bottom))
    for i, edge in enumerate(edges):
        scene.open("e")
        made = connector(scene, routes[i], edge.look, edge.end, edge.start)
        scene.close()
        if qa is not None:
            qa.routes.append(lq.Route(i, edge.a, edge.b, list(routes[i]), edge.end, edge.start, False, *made))
    for node in nodes.values():
        draw_node(scene, node)
    if qa is not None:
        qa.tags.extend(lq.Tag(-1, h, "group") for h in heads)
    labels = Labels([(n.x - n.w / 2, n.y - n.h / 2, n.x + n.w / 2, n.y + n.h / 2) for n in nodes.values()] + heads,
                    routes)
    labels.relabel = True
    for i, edge in enumerate(edges):
        cards_ = getattr(edge, "cards", None)
        if cards_:
            points = routes[i]
            labels.own = i
            for words, (p, q), end in zip(cards_, ((points[0], points[1]), (points[-1], points[-2])), (edge.a, edge.b)):
                if words:
                    _card(scene, labels, p, q, words, i, end, True)
    for i, edge in enumerate(edges):
        if edge.label:
            labels.place(scene, routes[i], edge.label, own=i)


def layered(scene: Scene, nodes: dict, edges: list, groups: list, sideways: bool, plan: Plan = P0) -> None:
    """Rank by the arrows (cycles broken), order the ranks (diagram.arrange: stand-ins for long arrows,
    barycentre sweeps), give every arrow its own attach point and its own track in each gap, route it
    at right angles, then draw groups, arrows, boxes and labels in that order.

    `edges`: diagram.Edge with extra attributes look, end, start, cards (ER) set by the caller. `plan`
    (layout_qa.Plan): P0 is the layout as it always was; the others repair what layout_qa.check finds."""
    qa = scene.qa
    if qa is not None:
        qa.sideways = sideways and not plan.ladder
    if plan.ladder:
        return ladder(scene, nodes, edges, groups, plan)
    for node in nodes.values():
        node.turned = sideways
        if sideways:
            node.w, node.h = node.h, node.w
    down = diagram.layers_of(nodes, edges)
    if plan.wrap:
        diagram.rewrap(nodes, plan.wrap)
    if plan.even:
        _even(nodes)
    if plan.loops:
        _loop_pads(nodes, edges, sideways)
    spacing = 24 if any(getattr(e, "cards", None) for e in edges) else 24 if plan.track > 8 else 14
    leaving: dict[str, int] = {}
    entering: dict[str, int] = {}
    for a, b, _ in down:
        leaving[a] = leaving.get(a, 0) + 1
        entering[b] = entering.get(b, 0) + 1
    for key, node in nodes.items():   # room for every attach point, 12px or more apart
        count = max(leaving.get(key, 0), entering.get(key, 0))
        if count > 1 and node.shape not in ("start", "end"):
            need = spacing * (count + 1) / (.7 if node.shape in ROUND_SHAPES else 1) + (0 if node.shape in ROUND_SHAPES else 16)
            node.w = up4(max(node.w, need))
            if node.shape == "circle":
                node.h = node.w
    every, layers, chains = diagram.arrange(nodes, down, plan)
    # attach points across each box, in the order of where the other end goes
    bottoms: dict[str, list] = {}
    tops: dict[str, list] = {}
    for i, edge in enumerate(edges):
        if edge.a == edge.b:
            continue
        chain = chains[i]
        bottoms.setdefault(chain[0], []).append((every[chain[1]].x, i))
        tops.setdefault(chain[-1], []).append((every[chain[-2]].x, i))
    leave: dict[int, float] = {}
    arrive: dict[int, float] = {}
    for found, where in ((bottoms, leave), (tops, arrive)):
        for key, wanted in found.items():
            wanted.sort()
            for x, (_, i) in zip(_spread(nodes[key], len(wanted), plan.track > 8 and where is arrive), wanted):
                where[i] = x
    # the horizontal runs in each gap, each on its own track
    runs: dict[int, list] = {}
    xs_of: dict[int, list] = {}
    for i, edge in enumerate(edges):
        if edge.a == edge.b:
            continue
        chain = chains[i]
        xs = [leave[i], *(every[k].x for k in chain[1:-1]), arrive[i]]
        xs_of[i] = xs
        for k in range(len(chain) - 1):
            gap = every[chain[k + 1]].layer - 1
            runs.setdefault(gap, []).append((min(xs[k], xs[k + 1]), i, k, abs(xs[k] - xs[k + 1]) > .5))
    words: dict[int, float] = {}   # per gap, the widest label of an arrow that crosses it
    for i, edge in enumerate(edges):
        if edge.label and edge.a != edge.b:
            wide = min(_look_width(edge.label, label_look(edge.label)), 160)
            for gap in range(every[chains[i][0]].layer, every[chains[i][-1]].layer):
                words[gap] = max(words.get(gap, 0), wide)
    extra = (28 if groups else 0) + (24 if any(getattr(e, "cards", None) for e in edges) else 0)

    def base(gap: int) -> float:
        if gap not in words:
            return _SPACE["rank"] + extra
        return (max(56, words[gap] + 44) if sideways else 72) + extra

    step = plan.track
    top = 0.0
    spans = []
    for index, layer in enumerate(layers):
        tall = max((every[k].h for k in layer), default=0)
        for key in layer:
            every[key].y = top + tall / 2
        spans.append((top, top + tall))
        bent = sum(1 for run in runs.get(index, []) if run[3])
        top += tall + max(base(index), 28 + step * bent)
    track: dict[tuple, float] = {}
    for gap, found in runs.items():
        middle = (spans[gap][1] + spans[gap + 1][0]) / 2 if gap + 1 < len(spans) else spans[gap][1] + 24
        bent = sorted(run for run in found if run[3])
        if plan.untangle and len(bent) > 1:
            by_key = {(r[1], r[2]): r for r in bent}
            bent = [by_key[key] for key in _order_tracks(
                [((r[1], r[2]), r[0], max(xs_of[r[1]][r[2]], xs_of[r[1]][r[2] + 1]), [xs_of[r[1]][r[2]]],
                  [xs_of[r[1]][r[2] + 1]]) for r in bent])]
        for j, (_, i, k, _) in enumerate(bent):
            track[(i, k)] = middle + (j - (len(bent) - 1) / 2) * step
        for _, i, k, turned in found:
            if not turned:
                track[(i, k)] = middle
    # routes, laid-out orientation
    routes: dict[int, list] = {}
    for i, edge in enumerate(edges):
        if edge.a == edge.b:
            continue
        chain, xs = chains[i], xs_of[i]
        points = [(xs[0], _port_y(every[chain[0]], xs[0], True))]
        for k in range(len(chain) - 1):
            y = track[(i, k)]
            points += [(xs[k], y), (xs[k + 1], y)]
        points.append((xs[-1], _port_y(every[chain[-1]], xs[-1], False)))
        if chain[0] != edge.a:   # an arrow that goes back up
            points.reverse()
        routes[i] = points
    if sideways:
        for node in every.values():
            node.x, node.y, node.w, node.h = node.y, node.x, node.h, node.w
        routes = {i: [(y, x) for x, y in points] for i, points in routes.items()}
    seen_loops: dict[str, int] = {}
    for i, edge in enumerate(edges):   # a box's arrow to itself: a small loop on its free side
        if edge.a == edge.b:
            node = nodes[edge.a]
            if plan.loops:
                k = seen_loops.get(edge.a, 0)
                seen_loops[edge.a] = k + 1
                routes[i] = _loop_route(node, k, sideways)
            elif sideways:
                x0, y0 = node.x, node.y - node.h / 2
                routes[i] = [(x0 - 10, y0), (x0 - 10, y0 - 24), (x0 + 10, y0 - 24), (x0 + 10, y0)]
            else:
                x0, y0 = node.x + node.w / 2, node.y
                routes[i] = [(x0, y0 - 10), (x0 + 24, y0 - 10), (x0 + 24, y0 + 10), (x0, y0 + 10)]
    for i in routes:
        routes[i] = _simplify(routes[i])
    # groups
    heads = []
    drawn_groups = []
    for index, (name, tone) in enumerate(groups):
        members = [n for n in nodes.values() if n.group == index]
        if not members:
            continue
        x0 = min(n.x - n.w / 2 for n in members) - 16
        x1 = max(n.x + n.w / 2 for n in members) + 16
        y0 = min(n.y - n.h / 2 for n in members) - 16 - 24
        y1 = max(n.y + n.h / 2 for n in members) + 16
        look = label_look(name).replace("lbl", "eye")
        x1 = max(x1, x0 + _look_width(name, look) + 24)
        scene.rect(x0, y0, x1 - x0, y1 - y0, f"grp-{tone}" if tone else "grp", 8)
        scene.text(x0 + 12, y0 + 17, name, look, "start")
        drawn_groups.append({"name": name, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0,
                             "look": f"grp-{tone}" if tone else "grp", "eye": look,
                             "ids": [k for k, n in nodes.items() if n.group == index]})
        heads.append((x0 + 8, y0 + 4, x0 + 16 + _look_width(name, look), y0 + 22))
        if qa is not None:
            qa.frames.append((x0, y0, x1, y1))
    # arrows, then boxes, then the words on the arrows
    for i, edge in enumerate(edges):
        scene.open("e")
        made = connector(scene, routes[i], edge.look, edge.end, edge.start)
        scene.close()
        if qa is not None:
            qa.routes.append(lq.Route(i, edge.a, edge.b, list(routes[i]), edge.end, edge.start, False, *made))
    for node in nodes.values():
        draw_node(scene, node)
    boxes = [(n.x - n.w / 2, n.y - n.h / 2, n.x + n.w / 2, n.y + n.h / 2) for n in nodes.values()] + heads
    labels = Labels(boxes, routes)
    labels.relabel = plan.relabel
    if qa is not None:
        qa.tags.extend(lq.Tag(-1, h, "group") for h in heads)
    for i, edge in enumerate(edges):
        cards = getattr(edge, "cards", None)
        if cards:
            points = routes[i]
            labels.own = i
            for words, (p, q), end in zip(cards, ((points[0], points[1]), (points[-1], points[-2])), (edge.a, edge.b)):
                if words:
                    _card(scene, labels, p, q, words, i, end, plan.cards)
    for i, edge in enumerate(edges):
        if edge.label:
            labels.place(scene, routes[i], edge.label, near_start=nodes[edge.a].shape == "diamond", own=i)
    _record(scene, nodes, edges, routes, drawn_groups, labels)


def _record(scene: Scene, nodes: dict, edges: list, routes: dict, groups: list, labels: Labels) -> None:
    """The model of a laid-out graph (see Scene): what slides.py draws as native shapes and glued connectors."""
    scene.model["nodes"] = {
        key: {"shape": n.shape, "x": n.x - n.w / 2, "y": n.y - n.h / 2, "w": n.w, "h": n.h,
              "look": getattr(n, "look", "box"), "name_lines": list(getattr(n, "name_lines", [])),
              "note_lines": list(getattr(n, "note_lines", [])), "fields": list(getattr(n, "fields", None) or []),
              "label": _plain(n.label), "role": SHAPE_ROLE.get(n.shape, "process"), "group": getattr(n, "group", None)}
        for key, n in nodes.items()}
    scene.model["edges"] = [{"a": e.a, "b": e.b, "points": [tuple(p) for p in routes[i]], "look": e.look, "end": e.end,
                             "start": e.start, "label": e.label, "cards": getattr(e, "cards", None)}
                            for i, e in enumerate(edges)]
    scene.model["groups"] = groups
    scene.model["labels"] = labels.found


def _card(scene: Scene, labels: Labels, p: tuple, q: tuple, words: str, edge: int = -1, box: str | None = None,
          off: bool = False) -> None:
    """A cardinality ("1", "0..*") just off the box, beside the line. `off`: 10px along the line from the
    border and 8px beside it (never on the border or on a neighbour), else 12px along and 6px beside."""
    w, h = up4(_look_width(words, "lbl") + 6), 14
    if off:
        dx, dy = q[0] - p[0], q[1] - p[1]
        horizontal = abs(dy) < .5
        tries = []
        for along in (10, 20, 30, 40):
            if horizontal:
                x = p[0] + along if dx > 0 else p[0] - along - w
                tries += [(x, p[1] - 8 - h), (x, p[1] + 8)]
            else:
                y = p[1] + along if dy > 0 else p[1] - along - h
                tries += [(p[0] + 8, y), (p[0] - 8 - w, y)]
        r = next(((x, y) for x, y in tries if labels._free((x, y, x + w, y + h))), tries[0])
    elif abs(p[1] - q[1]) < .5:   # horizontal line: above it
        x, y = _back(p, q, 12)
        r = (x - w / 2, y - 6 - h)
    else:
        x, y = _back(p, q, 12)
        r = (x + 6, y - h / 2)
    labels.placed.append((r[0], r[1], r[0] + w, r[1] + h))
    labels.found.append({"edge": None, "x": r[0], "y": r[1], "w": w, "h": h, "rows": [words], "look": "lbl"})
    if scene.qa is not None:
        scene.qa.tags.append(lq.Tag(edge, (r[0], r[1], r[0] + w, r[1] + h), "card", box))
    scene.rect(r[0], r[1], w, h, "mask", 2)
    scene.text(r[0] + w / 2, r[1] + 10.5, words, "lbl")


def _edge(a: str, b: str, label: str = "", look: str = "ln", end: str = "head", start: str = "none", cards=None):
    edge = diagram.Edge(a, b, label)
    edge.look, edge.end, edge.start, edge.cards = look, end, start, cards
    return edge


STYLE_WORDS = {"dashed": "점선", "dotted": "점점선"}


def _desc(nodes: dict, edges: list, kind: str, title: str = "", across: bool = False) -> str:
    """The text alternative, in Korean, after the layout: the boxes in reading order (top to bottom and
    left to right; left to right first when the drawing runs across), then every arrow in that order."""
    names = {key: _plain(n.label) or {"start": "시작", "end": "끝"}.get(n.shape, key) for key, n in nodes.items()}
    place = {key: ((round(n.x), round(n.y)) if across else (round(n.y), round(n.x))) for key, n in nodes.items()}
    order = sorted(nodes, key=lambda k: place[k])
    rank = {key: i for i, key in enumerate(order)}

    def said(key: str) -> str:
        role = SHAPE_ROLE.get(nodes[key].shape, "process")
        return names[key] + (f"({ROLE_INFO[role]['label']})" if role != "process" else "")

    links = []
    for e in sorted(edges, key=lambda e: (rank[e.a], rank[e.b])):
        extra = [w for w in (e.label, STYLE_WORDS.get(STYLE_OF_LINE.get(e.look, "solid"), "")) if w]
        arrow = "↔" if e.start == "head" and e.end != "none" else "→" if e.end != "none" else "—"
        links.append(f"{names[e.a]} {arrow} {names[e.b]}" + (f" ({', '.join(extra)})" if extra else ""))
    head = f"{KINDS[kind]}" + (f" '{title}'" if title else "") + f". 상자 {len(nodes)}개, 화살표 {len(edges)}개."
    out = head + " 상자: " + ", ".join(said(k) for k in order[:60]) + "."
    if links:
        out += " 연결: " + "; ".join(links[:60]) + "."
    return out


def legend(scene: Scene, roles: list, styles: list) -> None:
    """A small key under the drawing, only for what it uses: the box shapes when there is more than one
    role, the line styles when there is more than one style. One kind alone needs no key."""
    roles = [r for r in ROLE_INFO if r in set(roles)] if len(set(roles)) > 1 else []
    styles = [s for s in EDGE_INFO if s in set(styles)] if len(set(styles)) > 1 else []
    entries = [("role", r, ROLE_INFO[r]["label"]) for r in roles] + [("line", s, EDGE_INFO[s]["label"]) for s in styles]
    scene.model["legend"] = entries
    if not entries:
        return
    left, _, right, bottom = bounds(scene)
    most = max(right - left, 360)
    x, cy = left, up4(bottom + 28)
    scene.open("key")
    for what, name, words in entries:
        w = 24 + 8 + _look_width(words, "leg")
        if x > left and x + w > left + most:
            x, cy = left, cy + 24
        if what == "line":
            scene.line(x, cy, x + 24, cy, LINE_STYLE[name])
        elif name == "decision":
            scene.poly([(x + 12, cy - 8), (x + 24, cy), (x + 12, cy + 8), (x, cy)], "box")
        elif name == "data":
            scene.shape("can", x + 2, cy - 8, 20, 16, "box")
        elif name == "note":
            scene.shape("fold", x, cy - 7, 24, 14, "note")
        else:
            scene.rect(x, cy - 7, 24, 14, "box-x" if name == "external" else "box", 7 if name == "actor" else 3)
        scene.text(x + 32, cy + 4, words, "leg", "start")
        x += up4(w + 20)
    scene.close()


def _long_and_narrow(keys, pairs) -> bool:
    """The auto direction of a flow (boxdiagram.js directionOf): across when more than four layers and no
    layer wider than two boxes."""
    copies = {key: diagram.Node(key) for key in keys}
    diagram.layers_of(copies, [diagram.Edge(a, b) for a, b in pairs])
    counts: dict[int, int] = {}
    for node in copies.values():
        counts[node.layer] = counts.get(node.layer, 0) + 1
    return len(counts) > 4 and max(counts.values()) <= 2


# --- the box diagram ------------------------------------------------------------------------------------

def _tone_look(prefix: str, colour: str | None) -> str:
    if colour == "accent":
        return f"{prefix}-acc"
    return f"{prefix}-{colour}" if colour else prefix


def box_scene(spec: dict, plan: Plan = P0) -> Scene:
    scene = Scene("box", spec["title"])
    scene.qa = lq.Model("box")
    nodes = {}
    for item in spec["nodes"]:
        node = diagram.Node(item["id"], item["label"], ROLE_SHAPE.get(item.get("role") or "process", "box"))
        node.note, node.look = item["note"], _tone_look("box", item["colour"])
        node.group = item["group"]
        fit(node)
        nodes[item["id"]] = node
    edges = [_edge(e["from"], e["to"], e["label"], LINE_STYLE.get(e.get("style") or "solid", "ln"),
                   start="head" if e["both"] else "none") for e in spec["edges"]]
    across = False
    if not spec["groups"]:
        for node in nodes.values():
            node.group = None
        across = (spec_direction(spec) == "LR") != plan.flip
        layered(scene, nodes, edges, [], across, plan)
    else:
        banded(scene, spec, nodes, edges, plan)
    scene.desc = _desc(nodes, edges, "box", spec["title"], across)
    legend(scene, [item.get("role") or "process" for item in spec["nodes"]],
           [e.get("style") or "solid" for e in spec["edges"]])
    return scene


ROW_MAX, NODE_GAP = 880, _SPACE["node"]


def banded(scene: Scene, spec: dict, nodes: dict, edges: list, choice: Plan = P0, grow: float = 0) -> None:
    """Groups as bands top to bottom (the in-app view's layers); a band too wide wraps into rows.
    Arrows to the next row go straight down; across rows or upwards they take a corridor at the side."""
    if choice.ladder:
        return ladder(scene, nodes, edges, [(g["name"], g["colour"]) for g in spec["groups"]], choice)
    labelled = any(e.label for e in edges)
    said = {}
    for e in edges:   # neighbours joined by a labelled arrow stand far enough apart for its words
        if e.label and e.a != e.b:
            said[frozenset((e.a, e.b))] = max(said.get(frozenset((e.a, e.b)), 0),
                                              min(_look_width(e.label, label_look(e.label)), 160) + 24)

    if choice.loops:
        _loop_pads(nodes, edges, False)

    def gap(a: str, b: str) -> float:
        return up4(max(NODE_GAP, said.get(frozenset((a, b)), 0))) + getattr(nodes[a], "pad_r", 0) + getattr(nodes[b], "pad_l", 0)

    rows: list[dict] = []
    bands = []
    for layer in spec_layers(spec):
        band = {"name": layer["name"], "colour": layer["colour"], "rows": []}
        row: list[str] = []
        width = 0.0
        for key in layer["ids"]:
            w = nodes[key].w
            if row and width + gap(row[-1], key) + w > ROW_MAX:
                band["rows"].append(row)
                row, width = [], 0.0
            width += (gap(row[-1], key) if row else 0) + w
            row.append(key)
        if row:
            band["rows"].append(row)
        bands.append(band)

    def row_width(r: list) -> float:
        return sum(nodes[k].w for k in r) + sum(gap(a, b) for a, b in zip(r, r[1:]))

    span = max([row_width(r) for b in bands for r in b["rows"]] + [_look_width(b["name"], "eye-k") + 24 for b in bands])
    gap_in, gap_out = (64 if labelled else 48), (56 if labelled else 40)
    if choice.track > 8:   # room for runs 12 apart
        gap_in, gap_out = gap_in + 16 + grow, gap_out + 16 + grow
    y = 0.0
    rects = []
    for b_index, band in enumerate(bands):
        band_top = y
        y += 36 if band["name"] else 16
        for r_index, row in enumerate(band["rows"]):
            tall = max(nodes[k].h for k in row)
            x = (span - row_width(row)) / 2
            for n_index, key in enumerate(row):
                node = nodes[key]
                node.x, node.y, node.row = x + node.w / 2, y + tall / 2, len(rows)
                node.layer = node.row
                x += node.w + (gap(key, row[n_index + 1]) if n_index + 1 < len(row) else 0)
            rows.append({"top": y, "bottom": y + tall, "band": b_index, "ids": row})
            y += tall + (gap_in if r_index < len(band["rows"]) - 1 else 0)
        y += 16
        rects.append((-16, band_top, span + 32, y - band_top))
        y += gap_out
    for r_index, row in enumerate(rows):
        row["index"] = r_index
    order = {key: i for row in rows for i, key in enumerate(row["ids"])}

    def region(gap: int) -> tuple[float, float]:
        """Where tracks may run below row `gap` (between it and the next)."""
        here = rows[gap]
        if gap + 1 >= len(rows):
            return here["bottom"] + 24, here["bottom"] + 72
        there = rows[gap + 1]
        if here["band"] == there["band"]:
            return here["bottom"] + 8, there["top"] - 8
        a, b = rects[here["band"]], rects[there["band"]]
        return a[1] + a[3] + 6, b[1] - 6

    plans = {}
    sides: dict[tuple, list] = {}
    lanes = {"right": 0, "left": 0}
    for i, edge in enumerate(edges):
        if edge.a == edge.b:
            continue
        a, b = nodes[edge.a], nodes[edge.b]
        if b.row == a.row and abs(order[edge.a] - order[edge.b]) == 1:
            right = b.x > a.x
            plan = {"kind": "side", "out": "right" if right else "left", "in": "left" if right else "right"}
        elif b.row == a.row:
            plan = {"kind": "gaps", "out": "bottom", "in": "bottom", "gaps": [a.row], "via": []}
        elif b.row == a.row + 1:
            plan = {"kind": "gaps", "out": "bottom", "in": "top", "gaps": [a.row], "via": []}
        elif b.row == a.row - 1:
            plan = {"kind": "gaps", "out": "top", "in": "bottom", "gaps": [b.row], "via": []}
        elif b.row > a.row:
            lanes["right"] += 1
            plan = {"kind": "gaps", "out": "bottom", "in": "top", "gaps": [a.row, b.row - 1],
                    "via": [span + 16 + 20 + 12 * (lanes["right"] - 1)]}
        else:
            lanes["left"] += 1
            plan = {"kind": "gaps", "out": "top", "in": "bottom", "gaps": [a.row - 1, b.row],
                    "via": [-16 - 20 - 12 * (lanes["left"] - 1)]}
        plans[i] = plan
        first = plan["via"][0] if plan.get("via") else b.x
        last = plan["via"][-1] if plan.get("via") else a.x
        sides.setdefault((edge.a, plan["out"]), []).append((first if plan["out"] in ("top", "bottom") else b.y, i, "a"))
        sides.setdefault((edge.b, plan["in"]), []).append((last if plan["in"] in ("top", "bottom") else a.y, i, "b"))
    port: dict[tuple, tuple] = {}
    for (key, side), wanted in sides.items():
        node = nodes[key]
        wanted.sort()
        if side in ("top", "bottom"):
            for x, (_, i, end) in zip(_spread(node, len(wanted)), wanted):
                port[(i, end)] = (x, _port_y(node, x, side == "bottom"))
        else:
            count = len(wanted)
            for k, (_, i, end) in enumerate(wanted):
                y = node.y - node.h / 2 + 8 + (node.h - 16) * (k + 1) / (count + 1)
                port[(i, end)] = (_port_x(node, y, side == "right"), y)
    runs: dict[int, list] = {}
    for i, plan in plans.items():
        if plan["kind"] != "gaps":
            continue
        xs = [port[(i, "a")][0], *plan["via"], port[(i, "b")][0]]
        plan["xs"] = xs
        for k, gap in enumerate(plan["gaps"]):
            runs.setdefault(gap, []).append((min(xs[k], xs[k + 1]), i, k))
    if choice.track > 8 and grow < 240:   # a gap with more runs than it has room for: start again with wider gaps
        short = max(((len(found) + 1) * choice.track - (region(g)[1] - region(g)[0]) for g, found in runs.items()),
                    default=0)
        if short > 0:
            return banded(scene, spec, nodes, edges, choice, grow + up4(short))
    track = {}
    for gap, found in runs.items():
        low, high = region(gap)
        found.sort()
        if choice.untangle and len(found) > 1:
            by_key = {(i, k): run for run in found for _, i, k in [run]}

            def legs(i: int, k: int) -> tuple:
                xs, going_down = plans[i]["xs"], plans[i]["out"] == "bottom"
                a_x, b_x = xs[k], xs[k + 1]
                if plans[i]["in"] == "bottom" and plans[i]["out"] == "bottom":   # a U: both legs hang from above
                    return [a_x, b_x], []
                return ([a_x], [b_x]) if going_down else ([b_x], [a_x])

            found = [by_key[key] for key in _order_tracks(
                [((i, k), min(plans[i]["xs"][k], plans[i]["xs"][k + 1]), max(plans[i]["xs"][k], plans[i]["xs"][k + 1]),
                  *legs(i, k)) for _, i, k in found])]
        step = min(choice.track, (high - low) / (len(found) + 1))
        middle = (low + high) / 2
        for j, (_, i, k) in enumerate(found):
            track[(i, k)] = middle + (j - (len(found) - 1) / 2) * step
    routes = {}
    seen_loops: dict[str, int] = {}
    for i, edge in enumerate(edges):
        if edge.a == edge.b:
            node = nodes[edge.a]
            if choice.loops:
                k = seen_loops.get(edge.a, 0)
                seen_loops[edge.a] = k + 1
                routes[i] = _simplify(_loop_route(node, k, False))
                continue
            x0, y0 = node.x + node.w / 2, node.y
            routes[i] = [(x0, y0 - 10), (x0 + 24, y0 - 10), (x0 + 24, y0 + 10), (x0, y0 + 10)]
            continue
        plan = plans[i]
        start, end = port[(i, "a")], port[(i, "b")]
        if plan["kind"] == "side":
            middle = (start[0] + end[0]) / 2
            points = [start, (middle, start[1]), (middle, end[1]), end]
        else:
            xs = plan["xs"]
            points = [start]
            for k in range(len(plan["gaps"])):
                points += [(xs[k], track[(i, k)]), (xs[k + 1], track[(i, k)])]
            points.append(end)
        routes[i] = _simplify(points)
    heads = []
    drawn_groups = []
    qa = scene.qa
    for band, (x, y0, w, h) in zip(bands, rects):
        scene.rect(x, y0, w, h, _tone_look("grp", band["colour"]), 8)
        look = label_look(band["name"]).replace("lbl", "eye") if band["name"] else "eye"
        drawn_groups.append({"name": band["name"], "x": x, "y": y0, "w": w, "h": h,
                             "look": _tone_look("grp", band["colour"]), "eye": look, "band": True,
                             "ids": [k for row in band["rows"] for k in row]})
        if qa is not None:
            qa.frames.append((x, y0, x + w, y0 + h))
        if band["name"]:
            scene.text(x + 12, y0 + 20, band["name"], look, "start")
            heads.append((x + 8, y0 + 6, x + 16 + _look_width(band["name"], look), y0 + 26))
    for i, edge in enumerate(edges):
        scene.open("e")
        made = connector(scene, routes[i], edge.look, edge.end, edge.start)
        scene.close()
        if qa is not None:
            qa.routes.append(lq.Route(i, edge.a, edge.b, list(routes[i]), edge.end, edge.start, False, *made))
    for node in nodes.values():
        draw_node(scene, node)
    if qa is not None:
        qa.tags.extend(lq.Tag(-1, h, "group") for h in heads)
    labels = Labels([(n.x - n.w / 2, n.y - n.h / 2, n.x + n.w / 2, n.y + n.h / 2) for n in nodes.values()] + heads,
                    routes)
    labels.relabel = choice.relabel
    for i, edge in enumerate(edges):
        if edge.label:
            labels.place(scene, routes[i], edge.label, own=i)
    _record(scene, nodes, edges, routes, drawn_groups, labels)


# --- Mermaid ------------------------------------------------------------------------------------------

FOCAL = {"accent", "focal", "강조", "highlight"}
_CLASS = re.compile(r"class\s+([^\s]+)\s+(\S+)")


def _focal(lines: list) -> set[str]:
    """`class A,B 강조` (or accent, focal): the one or two boxes the reader should notice."""
    out = set()
    for _, text in lines:
        found = _CLASS.fullmatch(text)
        if found and found[2].lower() in FOCAL:
            out.update(part.strip() for part in found[1].split(","))
    return out


def flow_scene(lines: list, sideways: bool | None, title: str, plan: Plan = P0) -> Scene:
    """A Mermaid flowchart. `sideways` None: no direction was written, so a long narrow flow runs across."""
    nodes, read, groups = diagram.read_flow(lines)
    focal = _focal(lines)
    for node in nodes.values():
        node.note = ""
        node.look = "box-acc" if node.id in focal else "box"
        fit(node)
    edges = [_edge(e.a, e.b, e.label, "ln-thick" if e.thick else "ln-dot" if e.dashed else "ln",
                   "head" if e.head else "none", "head" if getattr(e, "both", False) else "none") for e in read]
    if sideways is None:
        sideways = not groups and _long_and_narrow(nodes, [(e.a, e.b) for e in edges])
    scene = Scene("flow", title)
    scene.qa = lq.Model("flow")
    layered(scene, nodes, edges, [(name, None) for name in groups], sideways != plan.flip, plan)
    scene.desc = _desc(nodes, edges, "flow", title, sideways != plan.flip)
    legend(scene, [SHAPE_ROLE[n.shape] for n in nodes.values() if n.shape in SHAPE_ROLE],
           [STYLE_OF_LINE[e.look] for e in edges])
    return scene


SEQ_KIND = {"반복": "LOOP", "조건": "ALT", "선택": "OPT", "동시": "PAR", "필수": "CRITICAL", "중단": "BREAK"}
BAR, NEST = 10, 5   # an activation bar's width, and how far a nested one steps right


def _sequence_desc(who: dict, keys: list, said: list, title: str, bars: int, numbered: bool) -> str:
    out = (f"{KINDS['sequence']}" + (f" '{title}'" if title else "") + f". 참여자 {len(keys)}명("
           + ", ".join(who[k] for k in keys) + f"), 메시지 {len(said)}개")
    if bars:
        out += f", 활성 구간 {bars}개"
    if numbered:
        out += ", 번호 매김"
    return out + ". 순서대로: " + "; ".join(said[:60]) + "."


def sequence_spec(lines: list, title: str = "") -> dict:
    """What a sequence diagram says, before any geometry: {"title", "who" {key: label}, "items"
    (diagram.read_sequence: messages with their +/- activation sign, activate/deactivate, autonumber, actor, notes,
    frames), "actors" (keys drawn as rounded people)}."""
    who, items = diagram.read_sequence(lines)
    return {"title": title, "who": who, "items": items,
            "actors": sorted({item[1] for item in items if item[0] == "actor"})}


def _frame_tab(operator: str) -> float:
    return up4(_look_width(operator, "eye") + 16 + max(0, len(operator) - 5) * 2)


def layout_sequence(spec: dict) -> dict:
    """The geometry of a sequence diagram (px, the SVG's space): participants and their lifelines, messages (with
    open/cross/two-way heads and autonumber tags), notes, frames, dividers and nested activation bars. One algorithm
    for the SVG (sequence_scene paints it) and the .pptx (slide_plan draws it as native shapes).

    Keys: title, keys, who, heads, cut, actors, xs, box, tall, left, right, bottom, frames [(x, y, w, h, name, text)],
    body [("message", i) | ("note", x, y, w, h, rows) | ("divider", y, text)], messages [{a, b, points, look, end,
    start, y, words, tag}], bars [{key, depth, x, y, w, h}], said (the messages in words), numbered."""
    who, items = spec["who"], spec["items"]
    keys = list(who)
    actors = set(spec.get("actors") or ())
    fitted = {key: lk.fit_label(who[key], 150, LINES, "name") for key in keys}
    heads = {key: rows for key, (rows, _) in fitted.items()}
    box = up4(max([96] + [max(_look_width(t, "name") for t in heads[k]) + 32 for k in keys]))
    tall = up4(max(len(heads[k]) for k in keys) * NAME_STEP + 20)
    column = {key: i for i, key in enumerate(keys)}
    numbered_any = any(item[0] == "autonumber" and item[1] is not None for item in items)
    roomy = any(item[0] in ("activate", "deactivate") or (item[0] == "message" and item[5]) for item in items)
    pad = 40 + (16 if numbered_any else 0) + (2 * BAR if roomy else 0)
    step = box + 48
    for item in items:
        if item[0] == "message" and item[1] != item[2]:
            span = abs(column[item[1]] - column[item[2]])
            wide = max(_look_width(t, label_look(item[4])) for t in wrap(item[4], label_look(item[4]), 220))
            step = max(step, (wide + pad) / span)
    step = up4(step)
    xs = {key: column[key] * step for key in keys}
    left, right = -box / 2 - 16, (len(keys) - 1) * step + box / 2 + 16
    said, messages = [], []
    frames, body, stack, bars = [], [], [], []
    active: dict[str, list[float]] = {key: [] for key in keys}   # the open bars of each, by where they began
    number, count = None, 1   # autonumber: the next number (None: off) and the step
    mark = None   # the y of the last message, where a following activate/deactivate takes effect
    last = None   # (index in messages, from, to) of that message

    def edge(key: str, toward: float) -> float:
        """Where a message meets `key`: its lifeline, or the side of its innermost bar."""
        depth = len(active[key])
        if not depth:
            return xs[key]
        middle = xs[key] + (depth - 1) * NEST
        return middle + BAR / 2 if toward > middle else middle - BAR / 2

    def begin(key: str, at: float) -> None:
        if len(active[key]) < 8:   # deeper nesting draws no more bars
            active[key].append(at)

    def finish(key: str, at: float) -> None:
        if active[key]:
            began = active[key].pop()
            bars.append((key, len(active[key]), began, max(at, began + 12)))

    y = tall + 28.0
    for item in items:
        kind = item[0]
        if kind == "message":
            _, a, b, arrow, text, sign = item
            tag = ""
            if number is not None:
                tag = str(number)
                number += count
            said.append((f"{tag}. " if tag else "") + f"{who[a]} → {who[b]}" + (f": {text}" if text else ""))
            look = label_look(text)
            lstep = 16 if look == "lbl-k" else 14
            rows = wrap(text, look, 220) if text else []
            y += len(rows) * lstep + 10
            core = arrow.lstrip("<")
            line = "ln-dash" if core.startswith("--") else "ln"
            end = ("cross" if core.endswith("x") else "open" if core.endswith(")")
                   else "head" if core.endswith(">>") else "none")
            start = "head" if arrow.startswith("<<") else "none"
            if sign == "+" and b != a:
                begin(b, y)
            x1 = edge(a, xs[b] if a != b else xs[a] + 1)
            x2 = edge(b, xs[a]) if a != b else x1
            if a == b:
                points = [(x1, y), (x1 + 36, y), (x1 + 36, y + 20), (x1, y + 20)]
                words = ("rows", x1 + 8, y - 6 - len(rows) * lstep, rows, look, lstep, "start")
                right = max(right, x1 + 12 + max((_look_width(t, look) for t in rows), default=0), x1 + 52)
            else:
                points = [(x1, y), (x2, y)]
                words = ("rows", (xs[a] + xs[b]) / 2, y - 6 - len(rows) * lstep, rows, look, lstep, "middle")
            messages.append({"a": a, "b": b, "points": points, "look": line, "end": end, "start": start, "y": y,
                             "words": words, "tag": tag})
            body.append(("message", len(messages) - 1))
            last = (len(messages) - 1, a, b)
            if sign == "-":
                finish(a, y)
            if sign == "+" and b == a:
                begin(a, y + 20)
            mark = y + (20 if a == b else 0)
            y += 20 if a == b else 0
            y += 18
        elif kind == "activate":   # at the message just sent to or from it, else where the next one goes
            near = mark is not None and item[1] in last[1:]
            begin(item[1], mark if near else y)
            if near and last[2] == item[1] != last[1]:   # the message just sent ends at the bar
                points = messages[last[0]]["points"]
                points[-1] = (edge(item[1], points[0][0]), points[-1][1])
        elif kind == "deactivate":
            finish(item[1], mark if mark is not None and item[1] in last[1:] else y)
        elif kind == "autonumber":
            number, count = item[1], item[2]
        elif kind == "actor":
            continue
        elif kind == "note":
            _, where, names, text = item
            rows = wrap(text, "sub", 200)
            w = up4(max(_look_width(t, "sub") for t in rows) + 24)
            h = up4(len(rows) * NOTE_STEP + 14)
            first, last_x = sorted(xs[k] for k in (names[0], names[-1]))
            if where == "over":
                w = max(w, last_x - first + 48)
                x = (first + last_x) / 2 - w / 2
            else:
                x = first - w - 12 if where == "left of" else first + 12
            y += 4
            body.append(("note", x, y, w, h, rows))
            left, right = min(left, x - 8), max(right, x + w + 8)
            y += h + 16
            mark = None
        elif kind == "open":
            y += 4
            stack.append((item[1], item[2], y))
            y += 44 if item[1] else 16
            mark = None
        elif kind == "else":
            y += 6
            body.append(("divider", y, item[2]))
            y += 30
            mark = None
        else:
            name, text, began = stack.pop()
            y += 4
            inset = len(stack) * 8
            frames.append((left + 4 + inset, began, right - left - 8 - 2 * inset, y - began, name, text))
            y += 16
            mark = None
    bottom = y + 12
    for key in keys:   # what was never closed ends at the bottom
        while active[key]:
            finish(key, bottom)
    bars.sort(key=lambda bar: (bar[1], bar[2], column[bar[0]]))
    return {"title": spec.get("title", ""), "keys": keys, "who": who, "heads": heads,
            "cut": {key: fitted[key][1] for key in keys}, "actors": sorted(actors), "xs": xs, "box": box,
            "tall": tall, "left": left, "right": right, "bottom": bottom, "frames": frames, "body": body,
            "messages": messages, "said": said, "numbered": numbered_any,
            "bars": [{"key": k, "depth": d, "x": xs[k] + d * NEST - BAR / 2, "y": top, "w": BAR, "h": low - top}
                     for k, d, top, low in bars]}


def sequence_scene(lines: list, title: str) -> Scene:
    spec = sequence_spec(lines, title)
    lay = layout_sequence(spec)
    who, keys, xs, box, tall = lay["who"], lay["keys"], lay["xs"], lay["box"], lay["tall"]
    left, right, bottom = lay["left"], lay["right"], lay["bottom"]
    actors = set(lay["actors"])
    scene = Scene("sequence", title)
    scene.qa = lq.Model("sequence")
    scene.model["sequence"] = lay
    scene.desc = _sequence_desc(who, keys, lay["said"], title, len(lay["bars"]), lay["numbered"])
    for x, top, w, h, name, text in lay["frames"]:   # zones first
        scene.rect(x, top, w, h, "frame", 4)
        if not name:   # `rect`: a plain zone
            continue
        operator = SEQ_KIND.get(name, name.upper())
        tab = _frame_tab(operator)
        scene.rect(x, top, tab, 18, "tab", 2)
        scene.text(x + tab / 2, top + 12.5, operator, "eye")
        scene.text(x + tab + 8, top + 13, f"{name} [{text}]" if text else name, "lbl-k", "start")
    for key in keys:
        scene.line(xs[key], tall, xs[key], bottom, "life")
    for bar in lay["bars"]:
        scene.rect(bar["x"], bar["y"], bar["w"], bar["h"], "box", 1)
    qa = scene.qa
    for key in keys:
        first = len(scene.items)
        scene.open("n")
        scene.tip(_plain(who[key]) if lay["cut"][key] else "")
        scene.rect(xs[key] - box / 2, 0, box, tall, "box", tall / 2 if key in actors else _R["node"])
        scene.lines(xs[key], tall / 2 - len(lay["heads"][key]) * NAME_STEP / 2, lay["heads"][key], "name", NAME_STEP)
        scene.close()
        qa.boxes.append(lq.Box(key, "pill" if key in actors else "box", xs[key], tall / 2, box, tall,
                               texts=_texts_since(scene, first)))
    sent = -1
    for entry in lay["body"]:
        what = entry[0]
        if what == "message":
            message = lay["messages"][entry[1]]
            scene.open("e")
            sent += 1
            made = connector(scene, message["points"], message["look"], message["end"], message["start"])
            qa.routes.append(lq.Route(sent, message["a"], message["b"], list(message["points"]), message["end"],
                                      message["start"], True, *made))
            _, x, top, rows, look, lstep, anchor = message["words"]
            if rows:
                w = max(_look_width(t, look) for t in rows) + 8
                mx = x - w / 2 if anchor == "middle" else x - 4
                scene.rect(mx, top, w, len(rows) * lstep + 2, "mask", 2)
                scene.lines(x, top + 1, rows, look, lstep, anchor)
                qa.tags.append(lq.Tag(sent, (mx, top, mx + w, top + len(rows) * lstep + 2)))
            if message["tag"]:   # autonumber: the number in a ring where the message leaves
                at_x, at_y = message["points"][0]
                r = max(8, up4(_look_width(message["tag"], "lbl") + 6) / 2)
                scene.circle(at_x, at_y, r, "mask")
                scene.circle(at_x, at_y, r, "ring")
                scene.text(at_x, at_y + 3.5, message["tag"], "lbl")
            scene.close()
        elif what == "note":
            _, x, top, w, h, rows = entry
            first = len(scene.items)
            scene.rect(x, top, w, h, "note", 4)
            scene.lines(x + w / 2, top + 7, rows, "sub", NOTE_STEP)
            qa.boxes.append(lq.Box(f"note{len(qa.boxes)}", "note", x + w / 2, top + h / 2, w, h,
                                      texts=_texts_since(scene, first)))
        elif what == "divider":
            _, at, text = entry
            scene.line(left + 12, at, right - 12, at, "div")
            if text:
                scene.text(left + 16, at + 17, f"[{text}]", label_look(text), "start")
    return scene


# --- state diagrams ---------------------------------------------------------------------------------

_STATE_ID = r"[^\s:\[\]{}\"<>-][^\s:\[\]{}\"<>]*"
_TRANSITION = re.compile(rf"(\[\*\]|{_STATE_ID})\s*-->\s*(\[\*\]|{_STATE_ID})\s*(?::\s*(.*))?")
_ALIAS = re.compile(r'state\s+"([^"]*)"\s+as\s+(' + _STATE_ID + r")")
_COMPOSITE = re.compile(rf'state\s+(?:"([^"]*)"\s+as\s+)?({_STATE_ID})\s*\{{')
_SPECIAL = re.compile(rf"state\s+({_STATE_ID})\s+<<(choice|fork|join)>>")
_DESCRIBE = re.compile(rf"({_STATE_ID})\s*:\s*(.+)")


def state_scene(lines: list, title: str, plan: Plan = P0) -> Scene:
    nodes: dict[str, diagram.Node] = {}
    edges = []
    groups: list[tuple[str, str | None]] = []
    group = None
    sideways = False
    in_note = False

    def node(key: str, number: int, label: str | None = None) -> str:
        found = nodes.get(key)
        if found is None:
            if len(nodes) >= LIMITS["nodes"]:
                raise DiagramError(number, f"상태는 {LIMITS['nodes']}개까지 그립니다.", "too_big")
            found = nodes[key] = diagram.Node(key, key, "state", group)
        if label is not None:
            found.label = diagram.label_of(label, number)
        return key

    def ends(number: int, start: bool) -> str:
        key = f"\x00{'start' if start else 'end'}{'' if group is None else group}"
        if key not in nodes:
            nodes[key] = diagram.Node(key, "", "start" if start else "end", group)
        return key

    for number, text in lines:
        if in_note:
            in_note = not re.fullmatch(r"end\s+note", text, re.IGNORECASE)
            continue
        low = text.lower()
        if low.startswith("note "):
            in_note = ":" not in text
            continue
        if low.startswith("direction "):
            sideways = low.split()[1] in ("lr", "rl")
            continue
        if low.startswith(("classdef ", "style ", "class ")) or text in ("--", "||"):
            continue
        if found := _COMPOSITE.fullmatch(text):
            if group is not None:
                raise DiagramError(number, "묶은 상태 안에 또 묶은 상태는 그리지 않습니다.")
            if len(groups) >= LIMITS["groups"]:
                raise DiagramError(number, f"묶음은 {LIMITS['groups']}개까지 그립니다.", "too_big")
            group = len(groups)
            groups.append((diagram.label_of(found[1] or found[2], number), None))
            continue
        if text == "}":
            if group is None:
                raise DiagramError(number, "짝이 없는 } 입니다.")
            group = None
            continue
        if found := _SPECIAL.fullmatch(text):
            key = node(found[1], number)
            nodes[key].shape = "diamond" if found[2] == "choice" else "state"
            if found[2] != "choice":
                nodes[key].label = ""
            continue
        if found := _ALIAS.fullmatch(text):
            node(found[2], number, found[1])
            continue
        if found := _TRANSITION.fullmatch(text):
            a = ends(number, True) if found[1] == "[*]" else node(found[1], number)
            b = ends(number, False) if found[2] == "[*]" else node(found[2], number)
            if len(edges) >= LIMITS["edges"]:
                raise DiagramError(number, f"화살표는 {LIMITS['edges']}개까지 그립니다.", "too_big")
            edges.append(_edge(a, b, diagram.label_of(found[3] or "", number)))
            continue
        if found := _DESCRIBE.fullmatch(text):
            node(found[1], number, found[2])
            continue
        if re.fullmatch(_STATE_ID, text):
            node(text, number)
            continue
        raise DiagramError(number, "이 줄은 지원하지 않는 문법입니다.")
    if group is not None:
        raise DiagramError(lines[-1][0], "묶은 상태를 닫는 } 가 없습니다.")
    if not nodes:
        raise DiagramError(1, "그릴 것이 없습니다.")
    focal = _focal(lines)
    for node_ in nodes.values():
        node_.note = ""
        node_.look = "box-acc" if node_.id in focal else "box"
        fit(node_)
    scene = Scene("state", title)
    scene.qa = lq.Model("state")
    layered(scene, nodes, edges, groups, sideways != plan.flip, plan)
    scene.desc = _desc(nodes, edges, "state", title, sideways != plan.flip)
    return scene


# --- ER -------------------------------------------------------------------------------------------------

_ENTITY = r"[A-Za-z0-9_\uac00-\ud7a3][A-Za-z0-9_\-\uac00-\ud7a3]{0,59}"
_RELATION = re.compile(rf'({_ENTITY})\s*(\|\||\|o|o\||\}}\||\}}o)(--|\.\.)(\|\||o\||\|o|\|\{{|o\{{)\s*({_ENTITY})\s*:\s*(.*)')
_BLOCK = re.compile(rf"({_ENTITY})\s*\{{")
_FIELD = re.compile(r'([^\s"]+)\s+([^\s"]+)((?:\s+(?:PK|FK|UK)(?:\s*,\s*(?:PK|FK|UK))*)?)(?:\s+"([^"]*)")?')
CARDS = {"||": "1", "|o": "0..1", "o|": "0..1", "}|": "1..*", "|{": "1..*", "}o": "0..*", "o{": "0..*"}
MAX_FIELDS = 12


def er_scene(lines: list, title: str, plan: Plan = P0) -> Scene:
    entities: dict[str, list[str]] = {}
    edges = []
    inside = None
    for number, text in lines:
        if inside is not None:
            if text == "}":
                inside = None
                continue
            found = _FIELD.fullmatch(text)
            if not found:
                raise DiagramError(number, "필드는 `타입 이름 PK` 처럼 씁니다.")
            keys = found[3].upper()
            mark = "# " if "PK" in keys else "→ " if "FK" in keys else ""
            entities[inside].append(diagram.label_of(f"{mark}{found[2]}  {found[1]}", number))
            continue
        if found := _BLOCK.fullmatch(text):
            inside = found[1]
            if inside not in entities and len(entities) >= LIMITS["nodes"]:
                raise DiagramError(number, f"개체는 {LIMITS['nodes']}개까지 그립니다.", "too_big")
            entities.setdefault(inside, [])
            continue
        if found := _RELATION.fullmatch(text):
            a, left_card, line, right_card, b, label = found.groups()
            for name in (a, b):
                if name not in entities:
                    if len(entities) >= LIMITS["nodes"]:
                        raise DiagramError(number, f"개체는 {LIMITS['nodes']}개까지 그립니다.", "too_big")
                    entities[name] = []
            if len(edges) >= LIMITS["edges"]:
                raise DiagramError(number, f"관계는 {LIMITS['edges']}개까지 그립니다.", "too_big")
            edges.append(_edge(a, b, diagram.label_of(label.strip().strip('"'), number), "ln-dash" if line == ".." else "ln",
                               "none", "none", (CARDS[left_card], CARDS[right_card])))
            continue
        if re.fullmatch(_ENTITY, text):
            entities.setdefault(text, [])
            continue
        raise DiagramError(number, "이 줄은 지원하지 않는 문법입니다.")
    if inside is not None:
        raise DiagramError(lines[-1][0], "개체를 닫는 } 가 없습니다.")
    if not entities:
        raise DiagramError(1, "그릴 것이 없습니다.")
    nodes = {}
    for name, fields in entities.items():
        node = diagram.Node(name, name, "entity")
        shown = fields[:MAX_FIELDS] + ([f"… 외 {len(fields) - MAX_FIELDS}개"] if len(fields) > MAX_FIELDS else [])
        node.fields, node.note, node.look = shown, "", "box"
        fit(node)
        nodes[name] = node
    scene = Scene("er", title)
    scene.qa = lq.Model("er")
    layered(scene, nodes, edges, [], not plan.flip, plan)
    scene.desc = _desc(nodes, edges, "er", title, not plan.flip)
    return scene


# --- timeline -------------------------------------------------------------------------------------------

MAX_PERIODS, MAX_EVENTS = 40, 160


def timeline_scene(lines: list, title: str) -> Scene:
    heading = ""
    periods: list[dict] = []
    sections: list[str] = []
    section = None
    events = 0
    for number, text in lines:
        low = text.lower()
        if low.startswith("title ") or low == "title":
            heading = diagram.label_of(text[5:], number)
            continue
        if low.startswith("section ") or low == "section":
            sections.append(diagram.label_of(text[7:], number))
            section = len(sections) - 1
            continue
        parts = [p.strip() for p in text.split(":")]
        if text.startswith(":"):
            if not periods:
                raise DiagramError(number, "앞에 시기가 없습니다.")
            said = [p for p in parts[1:] if p]
            periods[-1]["events"] += [diagram.label_of(p, number) for p in said]
        else:
            if len(periods) >= MAX_PERIODS:
                raise DiagramError(number, f"시기는 {MAX_PERIODS}개까지 그립니다.", "too_big")
            said = [p for p in parts[1:] if p]
            periods.append({"name": diagram.label_of(parts[0], number), "events": [diagram.label_of(p, number) for p in said],
                            "section": section})
        events += len(said)
        if events > MAX_EVENTS:
            raise DiagramError(number, f"사건은 {MAX_EVENTS}개까지 그립니다.", "too_big")
    if not periods:
        raise DiagramError(1, "그릴 것이 없습니다.")
    scene = Scene("timeline", title or heading)
    scene.qa = lq.Model("timeline")
    scene.desc = f"{KINDS['timeline']}: " + "; ".join(f"{p['name']}: {', '.join(p['events'])}" for p in periods)[:500]
    cells = []
    for period in periods:
        rows = [wrap(e, "sub", 150) for e in period["events"]]
        widths = [_look_width(period["name"], "mono" if _latin(period["name"]) else "name")]
        widths += [_look_width(t, "sub") for r in rows for t in r]
        cells.append((up4(max(max(widths) + 24, 120)), rows))
    stack = max(sum(len(r) * NOTE_STEP + 8 for r in rows) for _, rows in cells)
    base = up4((28 if sections else 0) + stack + 24)
    x = 0.0
    centres = []
    for (w, _), period in zip(cells, periods):
        centres.append(x + w / 2)
        x += w
    scene.line(-8, base, x + 8, base, "base")
    if sections:   # a bracket over each run of one section
        start = 0
        for i in range(1, len(periods) + 1):
            if i == len(periods) or periods[i]["section"] != periods[start]["section"]:
                if periods[start]["section"] is not None:
                    x0 = centres[start] - cells[start][0] / 2 + 6
                    x1 = centres[i - 1] + cells[i - 1][0] / 2 - 6
                    name = sections[periods[start]["section"]]
                    look = label_look(name).replace("lbl", "eye")
                    scene.line(x0, 18, x1, 18, "hair")
                    scene.line(x0, 18, x0, 24, "hair")
                    scene.line(x1, 18, x1, 24, "hair")
                    scene.text(x0, 12, name, look, "start")
                start = i
    for (w, rows), period, cx in zip(cells, periods, centres):
        first = len(scene.items)
        scene.open("n")
        height = sum(len(r) * NOTE_STEP + 8 for r in rows)
        top = base - 16 - height
        if rows:
            scene.line(cx, top + height, cx, base - 6, "hair")
        y = top
        for r in rows:
            scene.lines(cx, y, r, "sub", NOTE_STEP)
            y += len(r) * NOTE_STEP + 8
        scene.circle(cx, base, 4, "dot")
        look = "mono" if _latin(period["name"]) else "name"
        scene.text(cx, base + 22, period["name"], look)
        scene.close()
        scene.qa.boxes.append(lq.Box(period["name"], "box", cx, (top + base + 30) / 2, w, base + 30 - top,
                                        texts=_texts_since(scene, first)))
    return scene


# --- the door -------------------------------------------------------------------------------------------

def scene_of(lang: str, source: str, plan: Plan = P0) -> Scene:
    """The scene of a ```diagram or ```mermaid fence, or DiagramError (line, Korean reason, code). `plan`
    (layout_qa.Plan): P0 is the layout as it always was; `checked_scene` tries the others."""
    scene = _scene_of(lang, source, plan)
    if getattr(scene, "qa", None) is not None:
        scene.qa.size = _extent(scene)[2:]
    return scene


def _scene_of(lang: str, source: str, plan: Plan) -> Scene:
    source = str(source or "")
    if lang == "wave":
        from . import wave_svg
        return wave_svg.scene(source)
    if lang == "mindmap":   # design mindmap §11: the third language, drawn by its own layout
        from . import mindmap_svg
        return mindmap_svg.scene_of_source(source)
    if lang == "diagram" and not is_mermaid(source):
        return box_scene(parse_spec(source), plan)
    if len(source) > diagram.MAX_SOURCE:
        raise DiagramError(1, f"다이어그램 코드는 {diagram.MAX_SOURCE}자까지입니다.", "too_big")
    lines = diagram.lines_of(source)
    number, head_line = lines[0]
    words = head_line.split()
    kind = words[0]
    rest = lines[1:]
    title = ""
    if kind in ("flowchart", "graph"):
        way = words[1] if len(words) > 1 else None   # none written: chosen by the shape of the flow
        if way not in (None, "TD", "TB", "LR") or len(words) > 2:
            raise DiagramError(number, "방향은 TD, TB, LR 중 하나입니다.")
        if not rest:
            raise DiagramError(number, "그릴 것이 없습니다.")
        return flow_scene(rest, None if way is None else way == "LR", title, plan)
    if not rest and kind in ("sequenceDiagram", "stateDiagram", "stateDiagram-v2", "erDiagram", "timeline"):
        raise DiagramError(number, "그릴 것이 없습니다.")
    if kind == "sequenceDiagram" and len(words) == 1:
        return sequence_scene(rest, title)
    if kind in ("stateDiagram", "stateDiagram-v2") and len(words) == 1:
        return state_scene(rest, title, plan)
    if kind == "erDiagram" and len(words) == 1:
        return er_scene(rest, title, plan)
    if kind == "timeline" and len(words) == 1:
        return timeline_scene(rest, title)
    if kind.lower() in diagram.OTHER_KINDS:
        raise DiagramError(number, diagram.UNSUPPORTED, "unsupported")
    raise DiagramError(number, "첫 줄은 flowchart TD 또는 sequenceDiagram 처럼 종류를 적습니다.", "unsupported")


@dataclass
class Picture:
    svg: str
    width: int
    height: int
    scene: Scene
    qa: dict = field(default_factory=dict)   # the layout_qa record (design section 1) of what is shown


BIG = 150   # boxes and arrows above which only P0, P2 and F are tried (a size rule, never a clock)


def _widest(scene: Scene) -> float:
    return max((b.w for b in scene.qa.boxes), default=100.0) if scene.qa else 100.0


def _flip_words(first: Scene, kept: Scene) -> list[str]:
    out = []
    if first.qa.sideways != kept.qa.sideways:
        out.append("flip_lr" if kept.qa.sideways else "flip_tb")
    return out


@functools.lru_cache(maxsize=64)
def _checked(lang: str, source: str, view: int):
    first = scene_of(lang, source, P0)
    if lang in ("wave", "mindmap"):   # a waveform is drawn as written; a mind map by its own radial layout (mindmap_svg:
        return first, {}              # folds, zoom and its own layout tests): the gate's other layouts mean nothing for either
    qa = first.qa
    report = lq.check(qa, view)
    what = "diagram"
    if lq.acceptable(report):
        return first, lq.pass_record(what, "P0", report, view)
    if first.kind in lq.FLAT_KINDS:   # checked, with no other layout to try: what is found is listed
        natural = report.min_text_px < 11   # too wide for the view: shown at its own size, so not a defect
        if natural:
            report = lq.check(qa, view, True)
        record = lq.record(what, "pass", "", report, None, [], view, natural)
        record["state"] = "pass" if lq.acceptable(report) else "unfixed"
        return first, record
    plans = lq.candidates(_widest(first), view)
    best = (report.hard, lq.rank(report), 0)
    kept = (first, report, plans[0])
    big = first.nodes + first.edges > BIG
    good = False
    reports = {"P0": report}

    def consider(index: int, plan: Plan) -> bool:
        nonlocal best, kept
        scene = scene_of(lang, source, plan)
        rep = lq.check(scene.qa, view)
        reports[plan.name] = rep
        if (rep.hard, lq.rank(rep), index) < best:
            best, kept = (rep.hard, lq.rank(rep), index), (scene, rep, plan)
        return lq.acceptable(rep)

    for index in ((2,) if big else (1, 2)):
        if consider(index, plans[index]):
            good = True
            break
    if not good and not big:
        last = reports[plans[2].name]
        if last.count("aspect") or last.count("small_text"):
            for index in (3, 4, 5):
                if consider(index, plans[index]):
                    good = True
                    break
    if not good and best[0] > 0:
        before = kept[1].hard
        scene = scene_of(lang, source, plans[6])
        rep = lq.check(scene.qa, view)
        if rep.hard < before:
            best, kept = (rep.hard, lq.rank(rep), 6), (scene, rep, plans[6])
    scene, rep, plan = kept
    natural = rep.min_text_px < 11
    if natural:
        rep = lq.check(scene.qa, view, True)
    changes = _flip_words(first, scene)
    if plan.wrap:
        changes.append("wrap")
    if plan.ladder:
        changes.append("ladder")
    record = lq.record(what, "fixed", plan.name, rep, report, changes, view, natural)
    if plan.ladder:
        state = "fallback" if rep.hard == 0 else "unfixed"
    elif rep.hard or rep.score > 4 * lq.OK:
        state = "unfixed"
    else:
        state = "fixed" if record["fixed"] else "pass"
    record["state"] = state
    return scene, record


def checked_scene(lang: str, source: str, view: int = 680) -> tuple[Scene, dict]:
    """The scene to show and its layout_qa record (design section 3): the first layout when it passes the checks,
    otherwise the best of a fixed ladder of other layouts (`layout_qa.candidates`), or the plain ladder drawing.
    Cached; read-only for callers. DiagramError as `scene_of`."""
    scene, record = _checked(str(lang), str(source or ""), int(view))
    return scene, copy.deepcopy(record)


checked_scene.cache_clear = _checked.cache_clear


def render(lang: str, source: str, theme: str = "auto", paper: str | None = None, page: bool = False,
           view: int = 680) -> Picture:
    """The drawing, or DiagramError. A drawing that `svg.safe` would refuse is refused too."""
    scene, qa = checked_scene(lang, source, view)
    out, width, height = to_svg(scene, theme, paper, page)
    if not svgcheck.safe(out):   # fails closed
        raise DiagramError(1, "이 다이어그램은 너무 커서 그리지 못합니다.", "too_big")
    return Picture(out, width, height, scene, qa)


def why(error: DiagramError) -> str:
    return f"{error.line}번째 줄: {error.message}" if error.line else error.message


def fail_scene(error: DiagramError) -> Scene:
    """For a slide: an honest box that says it could not be drawn, and why."""
    scene = Scene("box", "", "다이어그램을 그리지 못했습니다.")
    rows = wrap(why(error), "fail", 420)
    h = up4(28 + len(rows) * 18 + 12)
    scene.rect(0, 0, 460, h, "note", 6)
    scene.text(16, 22, "다이어그램을 그리지 못했습니다", "name", "start")
    for i, row in enumerate(rows):
        scene.text(16, 44 + i * 18, row, "fail", "start")
    return scene


MAX_DOWNLOAD = 300_000


def _qa_html(qa: dict) -> str:
    """Under a picture that was repaired: the one quiet line, and what it is made of in a closed <details>.
    A picture that passed adds nothing to a file."""
    if not qa or qa.get("state") not in ("fixed", "fallback", "unfixed"):
        return ""
    lines = [item["text"] for key in ("fixed", "left") for item in qa.get(key, ())]
    out = f'<p class="dg-qa">{html.escape(lq.headline(qa))}</p>'
    if lines:
        out += ('<details class="dg-src"><summary>자세히</summary><ul>'
                + "".join(f"<li>{html.escape(line)}</li>" for line in lines) + "</ul></details>")
    return out


def tally_qa(counts: dict, qa: dict | None) -> None:
    """Count what the gate did to a picture in a page's report (`diagrams_fixed`, `diagrams_unfixed`)."""
    state = (qa or {}).get("state")
    if state in ("fixed", "fallback"):
        counts["diagrams_fixed"] = counts.get("diagrams_fixed", 0) + 1
    elif state == "unfixed":
        counts["diagrams_unfixed"] = counts.get("diagrams_unfixed", 0) + 1


def figure_parts(lang: str, source: str, number: int = 1, download: bool = True) -> tuple[str, bool, dict]:
    """(HTML, drawn, qa) for a page: the picture (classes only: the page holds `page_css()`), its quiet layout
    line when it was repaired, the source under it in a <details>, and the picture to take away as an .svg
    file (the checked picture). When it cannot be drawn: a short box that says why, with the source open
    under it, and qa {}."""
    if lang == "wave":
        from . import wave_svg
        html_, drawn = wave_svg.figure_html(source, number, download)
        return html_, drawn, {}
    code = html.escape(str(source or ""))
    try:
        picture = render(lang, source, page=True)
    except DiagramError as exc:
        return (f'<div class="dg-fail" role="note"><p><strong>다이어그램을 그리지 못했습니다.</strong> '
                f"{html.escape(why(exc))}</p><details class=\"dg-src\" open><summary>다이어그램 원본</summary>"
                f"<pre><code>{code}</code></pre></details></div>"), False, {}
    wide = " dg-wide" if picture.width > 1100 or picture.qa.get("natural") else ""
    tools = ""
    if download:
        alone = to_svg(picture.scene, "auto")[0]
        if svgcheck.safe(alone) and len(alone) <= MAX_DOWNLOAD:
            data = base64.b64encode(alone.encode("utf-8")).decode("ascii")
            tools = (f'<p class="dg-tools"><a class="dg-dl" download="diagram-{int(number)}.svg" '
                     f'href="data:image/svg+xml;base64,{data}">SVG로 내려받기</a></p>')
    return (f'<figure class="dg-fig{wide}"><div class="dg-scroll">{picture.svg}</div>{_qa_html(picture.qa)}'
            f'<details class="dg-src"><summary>다이어그램 원본 보기</summary><pre><code>{code}</code></pre></details>'
            f"{tools}</figure>"), True, picture.qa


def figure_html(lang: str, source: str, number: int = 1, download: bool = True) -> tuple[str, bool]:
    """(HTML, drawn) of `figure_parts`."""
    return figure_parts(lang, source, number, download)[:2]


# --- what a share page may hold of it (wiki_share and chat_share check every tag) ----------------------

_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_POINTS = re.compile(r"(?:-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)(?: -?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)*")
_D = re.compile(r"[MLQAZ0-9 .\-]+")
_BOX = re.compile(r"-?\d+(?:\.\d+)? -?\d+(?:\.\d+)? \d+ \d+")
_DATA = re.compile(r"data:(?:image/svg\+xml|application/json);base64,[A-Za-z0-9+/]*={0,2}")
_FILE = re.compile(r"(?:diagram|wave)-\d{1,4}\.svg|wave-\d{1,4}\.json")
SVG_TAGS = frozenset({"svg", "g", "rect", "circle", "polygon", "path", "line", "text", "title", "desc"})
HTML_TAGS = frozenset({"figure", "details", "summary"})
_ATTRS = {
    "svg": {"xmlns", "class", "width", "height", "viewbox", "role", "aria-label"},
    "g": {"class"}, "rect": {"class", "x", "y", "width", "height", "rx"}, "circle": {"class", "cx", "cy", "r"},
    "polygon": {"class", "points"}, "path": {"class", "d"}, "line": {"class", "x1", "y1", "x2", "y2"},
    "text": {"class", "x", "y", "text-anchor"}, "title": set(), "desc": set(),
}
PAGE_CLASSES = frozenset({"dg-fig", "dg-fig dg-wide", "dg-scroll", "dg-src", "dg-tools", "dg-dl", "dg-fail", "dg-qa"})


def attribute_ok(tag: str, name: str, value: str) -> bool | None:
    """True or False for what a diagram puts in a page; None when it is not a diagram's to judge."""
    if tag in SVG_TAGS:
        if name not in _ATTRS[tag]:
            return False
        if name == "class":
            return value in CLASSES
        if name == "xmlns":
            return value == "http://www.w3.org/2000/svg"
        if name == "role":
            return value == "img"
        if name == "aria-label":
            return True
        if name == "viewbox":
            return bool(_BOX.fullmatch(value))
        if name == "points":
            return bool(_POINTS.fullmatch(value))
        if name == "d":
            return bool(_D.fullmatch(value))
        if name == "text-anchor":
            return value in ("start", "middle", "end")
        return bool(_NUM.fullmatch(value))
    if tag in HTML_TAGS:
        return (name == "class" and value in PAGE_CLASSES) or (tag == "details" and name == "open" and not value)
    if tag == "a" and name == "download":
        return bool(_FILE.fullmatch(value))
    if tag == "a" and name == "href" and value.startswith("data:"):
        return bool(_DATA.fullmatch(value))
    if name == "class" and value in PAGE_CLASSES:
        return True
    if tag == "div" and name == "role":
        return value == "note"
    return None
