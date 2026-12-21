"""The layout of a mind map and what leaves the app as a picture of it (design mindmap §7, §11).

`layout` is pure: no fonts, no clock, no randomness. The page has a twin (`static/mindmaplayout.js`) that must
give the same numbers; the two follow §7.2 and §7.3 line by line, and every number is rounded by `half` (not
`round`: Python and JavaScript round halves differently). `scene` draws the same layout with the looks of
`diagram_svg`, so a share file, a PDF, a slide and a Markdown export show what the page shows.
"""
from __future__ import annotations

import html
import math

from . import diagram, diagram_svg, mindmap
from .diagram import DiagramError

H_GAP, V_GAP, MARGIN = 56, 12, 16
ROOT = {"size": 16, "line": 22, "wrap": 240, "pad_x": 16, "pad_y": 10, "lines": 3}
NODE = {"size": 14, "line": 20, "wrap": 200, "pad_x": 12, "pad_y": 7, "lines": 3}
MIN_WIDTH, SLACK = 48, 1.06
BRANCH_TONES = ("blue", "green", "orange", "purple", "teal", "red")
WIDE = ((0x1100, 0x115F), (0x2E80, 0x303E), (0x3041, 0x33FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA000, 0xA4CF),
        (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFF60), (0xFFE0, 0xFFE6), (0x1F300, 0x1FAFF),
        (0x20000, 0x3FFFD))
ELLIPSIS = "…"
SAMPLES = 9   # points of a drawn link (fewer only when the picture would be too big for `svg.safe`, see `samples_for`)
BUDGET = 270_000   # characters a drawn map may take; `svg.MAX` is 300,000 with its style rules


def half(value: float) -> float:
    """Half pixels: floor(2v + 0.5) / 2."""
    return math.floor(2 * value + 0.5) / 2


def number(value: float):
    """An integer where the value is one, so that the JSON reads as the page's."""
    value = half(value)
    return int(value) if value == int(value) else value


def wide(cp: int) -> bool:
    return any(low <= cp <= high for low, high in WIDE)


def em(cp: int) -> float:
    return 1.0 if wide(cp) else 0.68 if 0x41 <= cp <= 0x5A else 0.56


def width(text: str, size: float) -> float:
    total = 0.0
    for char in text:
        total += em(ord(char))
    return size * total


def wrap(label: str, most: float, size: float, lines: int) -> tuple[list[str], bool]:
    """(the lines, whether the label was cut) (§7.2)."""
    out, current = [], ""
    for word in label.split(" "):
        trial = current + " " + word if current else word
        if width(trial, size) <= most:
            current = trial
            continue
        if current:
            out.append(current)
            current = ""
        while width(word, size) > most:
            take = 1
            while take < len(word) and width(word[:take + 1], size) <= most:
                take += 1
            out.append(word[:take])
            word = word[take:]
        current = word
    if current:
        out.append(current)
    cut = False
    if len(out) > lines:
        last = out[lines - 1]
        out = out[:lines]
        while last and width(last + ELLIPSIS, size) > most:
            last = last[:-1]
        out[lines - 1] = last.rstrip() + ELLIPSIS
        cut = True
    return out, cut


def ceil4(value: float) -> int:
    return 4 * math.ceil(value / 4)


def measure(node: dict, root: bool) -> None:
    spec = ROOT if root else NODE
    node["lines"], node["truncated"] = wrap(node["label"], spec["wrap"], spec["size"], spec["lines"])
    widest = max(width(line, spec["size"]) for line in node["lines"])
    node["w"] = max(MIN_WIDTH, ceil4(SLACK * widest + 2 * spec["pad_x"]))
    node["h"] = len(node["lines"]) * spec["line"] + 2 * spec["pad_y"]


# --- what is visible ---------------------------------------------------------------------------------

def default_open(tree: dict) -> set[str]:
    nodes = list(mindmap.walk(tree))
    if len(nodes) <= mindmap.FOLD_OVER and not any(n["folded"] for n, _, _ in nodes):
        return {n["id"] for n, _, _ in nodes}
    return {n["id"] for n, _, depth in nodes if depth <= 1 and not n["folded"]}


def visible(tree: dict, open=None, all=None) -> dict:
    """The part of the tree that is shown (§7.1): `open` = ids whose children are shown (None: the default
    rule; "all": every node, and every child); `all` = ids whose every child is shown, however many. Each
    view node: id, label, more, hidden (children not shown), weight (1 + descendants in the whole tree),
    depth, children."""
    ids = {n["id"] for n, _, _ in mindmap.walk(tree)}
    if open == "all":
        open, all = set(ids), set(ids) if all is None else all
    open = default_open(tree) if open is None else set(open)
    all = set() if all is None else set(all)
    weights: dict[str, int] = {}
    order = list(mindmap.walk(tree))
    for node, _, _ in reversed(order):
        weights[node["id"]] = 1 + sum(weights[c["id"]] for c in node["children"])

    def view(node: dict, depth: int) -> dict:
        out = {"id": node["id"], "label": node["label"], "more": False, "hidden": 0, "weight": weights[node["id"]],
               "depth": depth, "children": []}
        kids = node["children"]
        if not kids:
            return out
        if node["id"] not in open:
            out["hidden"] = len(kids)
            return out
        shown = kids if len(kids) <= mindmap.SHOW_CHILDREN or node["id"] in all else kids[:mindmap.SHOW_CHILDREN - 1]
        out["children"] = [view(c, depth + 1) for c in shown]
        if len(shown) < len(kids):
            rest = len(kids) - len(shown)
            out["children"].append({"id": node["id"] + ":more", "label": f"더 보기 ({rest}개)", "more": True, "hidden": 0,
                                    "weight": 1, "depth": depth + 1, "children": []})
        return out

    return view(tree["root"], 0)


# --- the layout (§7.3) ---------------------------------------------------------------------------------

def extent(node: dict) -> float:
    kids = node["children"]
    for kid in kids:
        extent(kid)
    stack = sum(k["extent"] for k in kids) + V_GAP * (len(kids) - 1) if kids else 0
    node["extent"] = max(node["h"], stack)
    return node["extent"]


def place(node: dict, x: float, top: float, side: str, branch: int) -> None:
    node["x"], node["cy"], node["side"], node["branch"] = x, top + node["extent"] / 2, side, branch
    node["y"] = node["cy"] - node["h"] / 2
    kids = node["children"]
    if not kids:
        return
    cursor = node["cy"] - (sum(k["extent"] for k in kids) + V_GAP * (len(kids) - 1)) / 2
    for kid in kids:
        place(kid, node["x"] + node["w"] + H_GAP, cursor, side, branch)
        cursor += kid["extent"] + V_GAP


def mirror(node: dict) -> None:
    node["x"] = -node["x"] - node["w"]
    for kid in node["children"]:
        mirror(kid)


def split(weights: list[int]) -> int:
    """How many of the first branches go right: the smallest `s` in 1..k-1 that makes the sides most equal."""
    total, best, size, running = sum(weights), None, 1, 0
    for s in range(1, len(weights)):
        running += weights[s - 1]
        gap = abs(running - (total - running))
        if best is None or gap < best:
            best, size = gap, s
    return size


def layout(tree: dict, open=None, all=None, mode: str | None = None) -> dict:
    """The boxes and links of a map (§7.3): {"width", "height", "nodes", "links"}."""
    mode = mode if mode in mindmap.LAYOUTS else tree.get("layout", "auto")
    root = visible(tree, open, all)
    order: list[dict] = []

    def prepare(node: dict, parent: dict | None) -> None:
        node["parent"] = parent
        measure(node, parent is None)
        order.append(node)
        for kid in node["children"]:
            prepare(kid, node)

    prepare(root, None)
    kids = root["children"]
    extent(root)
    both = mode == "both" or (mode == "auto" and len(kids) >= 5)
    right_count = split([k["weight"] for k in kids]) if both and len(kids) >= 2 else len(kids)
    right, left = kids[:right_count], kids[right_count:]
    root["x"], root["cy"], root["side"], root["branch"] = -root["w"] / 2, 0, "root", -1
    root["y"] = -root["h"] / 2
    for group, lefty in ((right, False), (left, True)):
        if not group:
            continue
        cursor = -(sum(k["extent"] for k in group) + V_GAP * (len(group) - 1)) / 2
        for kid in group:
            at = next(i for i, k in enumerate(kids) if k is kid)
            place(kid, root["x"] + root["w"] + H_GAP, cursor, "left" if lefty else "right", at)
            if lefty:
                mirror(kid)
            cursor += kid["extent"] + V_GAP
    low_x = min(n["x"] for n in order)
    low_y = min(n["y"] for n in order)
    dx, dy = MARGIN - low_x, MARGIN - low_y
    for node in order:
        node["x"] += dx
        node["y"] += dy
        node["cy"] += dy
    out_nodes = [{"id": n["id"], "x": number(n["x"]), "y": number(n["y"]), "w": number(n["w"]), "h": number(n["h"]),
                  "cy": number(n["cy"]), "lines": n["lines"], "truncated": n["truncated"], "side": n["side"],
                  "depth": n["depth"], "branch": n["branch"], "more": n["more"], "hidden": n["hidden"]} for n in order]
    links = []
    for node in order:
        parent = node["parent"]
        if parent is None:
            continue
        if node["side"] == "left":
            x1, x2 = parent["x"], node["x"] + node["w"]
        else:
            x1, x2 = parent["x"] + parent["w"], node["x"]
        y1, y2 = parent["cy"], node["cy"]
        links.append({"from": parent["id"], "to": node["id"], "x1": number(x1), "y1": number(y1), "x2": number(x2),
                      "y2": number(y2), "mx": number((x1 + x2) / 2)})
    return {"width": number(max(n["x"] + n["w"] for n in order) + MARGIN),
            "height": number(max(n["y"] + n["h"] for n in order) + MARGIN), "nodes": out_nodes, "links": links}


# --- the picture (§11) ----------------------------------------------------------------------------------

def samples_for(drawn: dict) -> int:
    """How many points a link is drawn with: nine; fewer for a map so large that its picture would be refused
    (a straight line at the least). Estimated from the boxes and their lines, so it is deterministic."""
    boxes = sum(300 + 110 * len(n["lines"]) + (60 if n["hidden"] else 0) for n in drawn["nodes"])
    for count in (SAMPLES, 5, 3, 2):
        if boxes + len(drawn["links"]) * (60 + 33 * count) <= BUDGET:
            return count
    return 2


def curve(link: dict, samples: int = SAMPLES) -> list[tuple[float, float]]:
    """The link as the cubic of §7.3 step 7, sampled at t = 0, 1/8 … 1."""
    x1, y1, x2, y2, mx = (link[k] for k in ("x1", "y1", "x2", "y2", "mx"))
    points = []
    for step in range(samples):
        t = step / (samples - 1)
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
        points.append((a * x1 + b * mx + c * mx + d * x2, a * y1 + b * y1 + c * y2 + d * y2))
    return points


def scene(tree: dict, shown="all") -> diagram_svg.Scene:
    """The map as a `diagram_svg` scene. `shown`: "all" (an export hides nothing), None (what a saved map shows
    on opening, its default fold, without 더 보기) or the ids of the opened nodes (as the screen shows them)."""
    if shown == "all":
        drawn = layout(tree, "all")
    elif shown is None:   # as a saved map opens, but a picture has no 더 보기 to press: every child of an opened node
        drawn = layout(tree, None, {n["id"] for n, _, _ in mindmap.walk(tree)})
    else:
        drawn = layout(tree, set(shown))
    total = mindmap.count(tree)
    branches = len(tree["root"]["children"])
    out = diagram_svg.Scene("mindmap", tree["title"], f"마인드맵: {tree['title']}. 가지 {branches}개, 항목 {total}개.")
    samples = samples_for(drawn)
    for link in drawn["links"]:
        out.open("e")
        out.path(curve(link, samples), "ln")
        out.close()
    for node in drawn["nodes"]:
        root = node["side"] == "root"
        spec = ROOT if root else NODE
        look = ("box-acc" if root else "box-gray-x" if node["more"]
                else f"box-{BRANCH_TONES[node['branch'] % len(BRANCH_TONES)]}")
        out.open("n")
        out.rect(node["x"], node["y"], node["w"], node["h"], look, 8)
        out.lines(node["x"] + node["w"] / 2, node["y"] + spec["pad_y"], node["lines"], "name", spec["line"])
        if node["truncated"]:
            out.tip(next(n["label"] for n, _, _ in mindmap.walk(tree) if n["id"] == node["id"]))
        if node["hidden"]:
            left = node["side"] == "left"
            out.text(node["x"] - 6 if left else node["x"] + node["w"] + 6, node["cy"] + 4, f"+{node['hidden']}", "sub",
                     "end" if left else "start")
        out.close()
    return out


def scene_of_source(source: str) -> diagram_svg.Scene:
    """The scene of a ```mindmap fence (the third language of `diagram_svg.scene_of`): drawn as a saved map
    opens, with the branches its text marks folded and a large map folded below its second level."""
    if len(source) > mindmap.MAX_SOURCE:
        raise DiagramError(1, f"마인드맵 글은 {mindmap.MAX_SOURCE:,}자까지입니다.", "too_big")
    found = mindmap.parse(source)
    if found is None:
        raise DiagramError(1, "읽을 수 있는 항목이 없습니다.", "empty")
    return scene(found[0], None)


def slide_block(tree: dict, source: str, shown=None) -> dict:
    """A `diagram` block as `slides._diagram_block` makes one, for a map the slide shows."""
    from . import slide_theme

    drawn = scene(tree, shown)
    svg, w, h = diagram_svg.to_svg(drawn, "light")
    scale = min(slide_theme.CONTENT_W * 96 / w, slide_theme.BODY_H * 96 / h, 1.25)
    return {"type": "diagram", "lang": "mindmap", "text": source, "svg": svg, "width": w, "height": h,
            "h": round(h * scale / 96, 3), "caption": "", "alt": drawn.desc[:1000], "notes": f"마인드맵 원본:\n{source[:4000]}"}


def slides_of(tree: dict) -> list[dict]:
    """Slides of a map for `slides.to_pptx`: one with the whole map when it is drawn at half its size or more;
    else one with the root and its main branches (each with its `+n`), then one per main branch as its own map."""
    whole = slide_block(tree, mindmap.dump(tree), None)
    title = tree["title"]
    if whole["h"] * 96 / whole["height"] >= 0.5 or not tree["root"]["children"]:
        return [{"title": title, "kind": "diagram", "blocks": [whole]}]
    top = mindmap.clone(tree)
    for kid in top["root"]["children"]:
        kid["folded"] = True
    slides_ = [{"title": title, "kind": "diagram", "blocks": [slide_block(top, mindmap.dump(top), None)]}]
    for kid in tree["root"]["children"]:
        part = mindmap.clean({"title": kid["label"], "root": mindmap.clone(kid)})[0]
        slides_.append({"title": f"{title}: {kid['label']}"[:60], "kind": "diagram",
                        "blocks": [slide_block(part, mindmap.dump(part), None)]})
    return slides_


def page_html(tree: dict, title: str) -> bytes:
    """A self-contained page for `appshot.print_pdf`: the map scaled to the width of a landscape page, then the
    outline as text on the pages after it. No script, no address."""
    drawn_scene = scene(tree, "all")
    drawn_scene.title = ""  # the page's own heading says it; the picture's title would repeat it in another font
    drawn = diagram_svg.to_svg(drawn_scene, "light", page=True)[0]
    safe = html.escape(title or tree["title"])
    lines = ["<!doctype html><meta charset=\"utf-8\">", f"<title>{safe}</title>",
             "<style>@page{size:A4 landscape;margin:12mm}", "html{font-family:sans-serif;color:#111}",
             "figure{margin:0;break-after:page}", "svg{width:100%;height:auto;max-height:180mm}",
             "h1{font-size:18pt;margin:0 0 6mm}", "ul{margin:0;padding-left:6mm}", "li{margin:1mm 0}",
             "li span{color:#555}", diagram_svg.page_css(), "</style>", f"<h1>{safe}</h1>",
             f"<figure>{drawn}</figure>", "<h1>개요</h1>"]

    def item(node: dict) -> str:
        text = html.escape(node["label"]) + (f" <span>— {html.escape(node['summary'])}</span>" if node["summary"] else "")
        kids = "".join(item(c) for c in node["children"])
        return f"<li>{text}" + (f"<ul>{kids}</ul>" if kids else "") + "</li>"

    lines.append(f"<ul>{item(tree['root'])}</ul>")
    return "\n".join(lines).encode("utf-8")
