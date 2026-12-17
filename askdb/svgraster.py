"""A small SVG-subset rasteriser in pure Python (Pillow): an answer's ```svg block or a diagram of diagram_svg.py
turned into a PNG for places that cannot show SVG (old PowerPoint).

Safe by construction: no DTD or entity is accepted, nothing is fetched (only a small data: PNG/JPEG <image> is
drawn), the input, the element count, the path commands and the painted area are capped, and <script>,
<foreignObject>, filters, clip paths, masks and animations are ignored. Styles: presentation attributes, style=""
and <style> sheets with simple selectors (tag, .class, #id, :root, compounds of these, descendant and child
combinators, comma lists); CSS custom properties with var(--x, fallback); only light (default) rules, so an
@media block counts only when it asks for prefers-color-scheme: light.

Not drawn faithfully: clip paths, masks, markers, patterns and filters (ignored), gradients (their first stop
colour), group opacity (multiplied into each shape), rotated or skewed text (drawn upright at its anchor),
letter-spacing, textPath, line caps other than round, line joins, fill-rule nonzero with mixed-direction
overlaps (a heuristic picks union or even-odd).
"""
from __future__ import annotations

import base64
import io
import math
import re

MAX_BYTES = 2 * 1024 * 1024
MAX_ELEMENTS = 20_000
MAX_PATH_COMMANDS = 100_000
MAX_POINTS = 2_000_000
MAX_DRAWN = 50_000              # shapes actually painted, <use> copies included
MAX_PAINT_AREA = 400_000_000    # pixels of all the masks painted together
MAX_IMAGE_BYTES = 1024 * 1024   # an embedded data: picture
MAX_IMAGE_PIXELS = 4096 * 4096
MAX_USE_DEPTH = 6
MAX_CSS_RULES = 5_000


class SvgRasterError(ValueError):
    """The picture cannot be drawn safely; the message is Korean, for a person."""


# --- parsing ---------------------------------------------------------------------------------------------

def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _parse(svg_text: str):
    if not isinstance(svg_text, str) or not svg_text.strip():
        raise SvgRasterError("그림 내용이 비어 있습니다.")
    data = svg_text.encode("utf-8", "replace")
    if len(data) > MAX_BYTES:
        raise SvgRasterError("그림이 너무 커서(2MB 초과) 그리지 않았습니다.")
    head = svg_text.upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in head:
        raise SvgRasterError("DOCTYPE이나 ENTITY가 들어 있는 그림은 안전을 위해 그리지 않습니다.")
    try:
        try:
            from defusedxml import ElementTree as DET   # type: ignore

            root = DET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
        except ImportError:
            from lxml import etree

            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False,
                                     dtd_validation=False, remove_comments=True, remove_pis=True)
            root = etree.fromstring(data, parser)
    except SvgRasterError:
        raise
    except Exception as error:
        raise SvgRasterError(f"그림(SVG)을 읽지 못했습니다: {str(error)[:120]}") from None
    if root is None or _local(root.tag) != "svg":
        raise SvgRasterError("맨 바깥이 <svg>가 아니라서 그리지 않았습니다.")
    count = 0
    for _ in root.iter():
        count += 1
        if count > MAX_ELEMENTS:
            raise SvgRasterError(f"요소가 너무 많아서({MAX_ELEMENTS:,}개 초과) 그리지 않았습니다.")
    return root


# --- CSS -------------------------------------------------------------------------------------------------

_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_COMPOUND = re.compile(r"^(\*|[A-Za-z][\w-]*)?((?:[.#][\w-]+|:root)*)$")


def _blocks(text: str):
    """(prelude, body) pairs at the top level of a sheet, braces matched."""
    i, n = 0, len(text)
    while i < n:
        open_at = text.find("{", i)
        if open_at < 0:
            return
        depth, j = 1, open_at + 1
        while j < n and depth:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
            j += 1
        prelude = text[i:open_at].strip()
        if ";" in prelude and prelude.startswith("@"):   # `@import ...;` before a rule: dropped
            prelude = prelude.rsplit(";", 1)[-1].strip()
        yield prelude, text[open_at + 1:j - 1]
        i = j


def _declarations(body: str) -> list[tuple[str, str, bool]]:
    out = []
    for part in re.split(r";(?=(?:[^\"']|\"[^\"]*\"|'[^']*')*$)", body):
        if ":" not in part:
            continue
        name, value = part.split(":", 1)
        name, value = name.strip().lower() if not name.strip().startswith("--") else name.strip(), value.strip()
        important = False
        if value.lower().endswith("!important"):
            value, important = value[:-10].strip(), True
        if name and value:
            out.append((name, value, important))
    return out


def _compound(text: str):
    found = _COMPOUND.match(text)
    if not found or not text:
        return None
    tag = found[1] if found[1] and found[1] != "*" else None
    ids, classes, root = [], [], False
    for piece in re.findall(r"[.#][\w-]+|:root", found[2] or ""):
        if piece == ":root":
            root = True
        elif piece[0] == "#":
            ids.append(piece[1:])
        else:
            classes.append(piece[1:])
    return tag, tuple(ids), tuple(classes), root


def _selector(text: str):
    """[(combinator, compound), ...] right-most last, or None for anything not supported."""
    text = re.sub(r"\s*>\s*", " > ", text.strip())
    parts, out, combinator = text.split(), [], " "
    for part in parts:
        if part == ">":
            combinator = ">"
            continue
        compound = _compound(part)
        if compound is None:
            return None
        out.append((combinator, compound))
        combinator = " "
    if not out:
        return None
    spec = [0, 0, 0]
    for _, (tag, ids, classes, root) in out:
        spec[0] += len(ids)
        spec[1] += len(classes) + root
        spec[2] += 1 if tag else 0
    return out, tuple(spec)


class _Sheet:
    def __init__(self):
        self.rules: list = []          # (selector parts, specificity, order, declarations)

    def add(self, text: str) -> None:
        text = _COMMENT.sub("", text or "")
        for prelude, body in _blocks(text):
            if prelude.startswith("@"):
                head = prelude.lower().replace(" ", "")
                if head.startswith("@media") and "prefers-color-scheme:light" in head:
                    self.add(body)
                continue
            declarations = _declarations(body)
            if not declarations:
                continue
            for one in prelude.split(","):
                parsed = _selector(one)
                if parsed is None:
                    continue
                if len(self.rules) >= MAX_CSS_RULES:
                    return
                parts, spec = parsed
                self.rules.append((parts, spec, len(self.rules), declarations))

    def match(self, chain: list) -> list:
        """Declarations of the rules matching the last node of `chain`, in cascade order."""
        hits = []
        for parts, spec, order, declarations in self.rules:
            if _matches(parts, chain):
                hits.append((spec, order, declarations))
        hits.sort(key=lambda hit: (hit[0], hit[1]))
        return hits


def _compound_ok(compound, node) -> bool:
    tag, ids, classes, root = compound
    if tag and tag != node["tag"]:
        return False
    if root and not node["root"]:
        return False
    if ids and any(i != node["id"] for i in ids):
        return False
    return all(c in node["classes"] for c in classes)


def _matches(parts, chain) -> bool:
    if not _compound_ok(parts[-1][1], chain[-1]):
        return False
    index = len(chain) - 2
    for k in range(len(parts) - 2, -1, -1):
        combinator = parts[k + 1][0]
        compound = parts[k][1]
        if combinator == ">":
            if index < 0 or not _compound_ok(compound, chain[index]):
                return False
            index -= 1
        else:
            while index >= 0 and not _compound_ok(compound, chain[index]):
                index -= 1
            if index < 0:
                return False
            index -= 1
    return True


# --- values ----------------------------------------------------------------------------------------------

_INHERITED = {"fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity", "stroke-dasharray",
              "stroke-linecap", "font-size", "font-weight", "font-family", "text-anchor", "color", "visibility",
              "fill-rule", "dominant-baseline"}
_PRESENTATION = _INHERITED | {"opacity", "display", "stop-color", "stop-opacity"}
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _resolve_vars(value: str, props: dict, depth: int = 0) -> str:
    if "var(" not in value or depth > 8:
        return value
    out, i = [], 0
    while True:
        start = value.find("var(", i)
        if start < 0:
            out.append(value[i:])
            break
        out.append(value[i:start])
        depth_p, j = 1, start + 4
        while j < len(value) and depth_p:
            depth_p += {"(": 1, ")": -1}.get(value[j], 0)
            j += 1
        inner = value[start + 4:j - 1]
        name, _, fallback = inner.partition(",")
        got = props.get(name.strip())
        out.append(_resolve_vars(got if got is not None else fallback.strip(), props, depth + 1))
        i = j
    return "".join(out)


def _length(value, font_size: float = 16.0, percent_of: float = 100.0) -> float | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    found = _NUMBER.match(text)
    if not found:
        return None
    number, unit = float(found[0]), text[found.end():].strip()
    factor = {"": 1, "px": 1, "pt": 96 / 72, "pc": 16, "in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4,
              "em": font_size, "rem": 16, "ex": font_size / 2, "%": percent_of / 100}.get(unit)
    if factor is None:
        return None
    result = number * factor
    return result if math.isfinite(result) else None


def _float(value, default: float = 0.0) -> float:
    try:
        result = float(str(value).strip())
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _channel(text: str, alpha: bool = False) -> float:
    text = text.strip()
    if text.endswith("%"):
        v = _float(text[:-1]) / 100
        return max(0.0, min(1.0, v)) if alpha else max(0.0, min(255.0, v * 255))
    v = _float(text)
    return max(0.0, min(1.0, v)) if alpha else max(0.0, min(255.0, v))


def _colour(value, current=(0, 0, 0, 1.0)):
    """(r, g, b, alpha) or None for `none`. Unknown colours are None."""
    if value is None:
        return None
    text = str(value).strip()
    low = text.lower()
    if low in ("none", "transparent", ""):
        return None
    if low == "currentcolor":
        return current
    found = re.match(r"rgba?\(([^)]*)\)\Z", low)
    if found:
        parts = [p for p in re.split(r"[\s,/]+", found[1].strip()) if p]
        if len(parts) < 3:
            return None
        a = _channel(parts[3], True) if len(parts) > 3 else 1.0
        return (round(_channel(parts[0])), round(_channel(parts[1])), round(_channel(parts[2])), a)
    try:
        from PIL import ImageColor

        rgb = ImageColor.getrgb(low)
    except (ValueError, AttributeError):
        return None
    if len(rgb) == 4:
        return rgb[0], rgb[1], rgb[2], rgb[3] / 255
    return rgb[0], rgb[1], rgb[2], 1.0


# --- transforms ------------------------------------------------------------------------------------------

def _mul(m, n):
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2,
            a * e2 + c * f2 + e, b * e2 + d * f2 + f)


IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _transform(text) -> tuple:
    m = IDENTITY
    if not text:
        return m
    for name, args in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", str(text)):
        v = [float(x) for x in _NUMBER.findall(args)]
        name = name.lower()
        if name == "matrix" and len(v) == 6:
            n = tuple(v)
        elif name == "translate" and v:
            n = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale" and v:
            n = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate" and v:
            r = math.radians(v[0])
            n = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
            if len(v) >= 3:
                n = _mul(_mul((1, 0, 0, 1, v[1], v[2]), n), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "skewx" and v:
            n = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewy" and v:
            n = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        if not all(math.isfinite(x) for x in n):
            continue
        m = _mul(m, n)
    return m


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _scale_of(m) -> float:
    return math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 0.0


def _viewport(view_box, width: float, height: float, par: str | None):
    """The matrix that maps a viewBox into a width x height viewport."""
    if not view_box:
        return IDENTITY
    v = [float(x) for x in _NUMBER.findall(str(view_box))]
    if len(v) != 4 or v[2] <= 0 or v[3] <= 0:
        return IDENTITY
    vx, vy, vw, vh = v
    sx, sy = width / vw, height / vh
    words = (par or "xMidYMid meet").split()
    align = words[0] if words else "xMidYMid"
    if align == "none":
        return (sx, 0, 0, sy, -vx * sx, -vy * sy)
    s = max(sx, sy) if len(words) > 1 and words[1] == "slice" else min(sx, sy)
    tx, ty = -vx * s, -vy * s
    if "xMid" in align:
        tx += (width - vw * s) / 2
    elif "xMax" in align:
        tx += width - vw * s
    if "YMid" in align:
        ty += (height - vh * s) / 2
    elif "YMax" in align:
        ty += height - vh * s
    return (s, 0, 0, s, tx, ty)


# --- geometry --------------------------------------------------------------------------------------------

class _Budget:
    def __init__(self):
        self.commands = 0
        self.points = 0
        self.drawn = 0
        self.area = 0

    def add_points(self, n: int) -> None:
        self.points += n
        if self.points > MAX_POINTS:
            raise SvgRasterError("선과 곡선이 너무 많아서 그리지 않았습니다.")


def _steps(length_px: float) -> int:
    return int(max(4, min(64, length_px / 3)))


def _arc(x1, y1, rx, ry, phi, large, sweep, x2, y2, px):
    """Points of an elliptical arc (endpoint form), without the start point."""
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    cp, sp = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = (x1p ** 2) / (rx ** 2) + (y1p ** 2) / (ry ** 2)
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx, cy = cp * cxp - sp * cyp + (x1 + x2) / 2, sp * cxp + cp * cyp + (y1 + y2) / 2

    def angle(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    t1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = _steps(abs(dt) * max(rx, ry) * px)
    out = []
    for i in range(1, n + 1):
        t = t1 + dt * i / n
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        out.append((cp * ex - sp * ey + cx, sp * ex + cp * ey + cy))
    out[-1] = (x2, y2)
    return out


def _cubic(p0, p1, p2, p3, px):
    length = math.dist(p0, p1) + math.dist(p1, p2) + math.dist(p2, p3)
    n = _steps(length * px)
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]))
    return out


def _quad(p0, p1, p2, px):
    n = _steps((math.dist(p0, p1) + math.dist(p1, p2)) * px)
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0], u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))
    return out


class _PathReader:
    def __init__(self, text: str):
        self.s, self.i = text, 0

    def skip(self):
        s = self.s
        while self.i < len(s) and s[self.i] in " \t\r\n,":
            self.i += 1

    def command(self):
        self.skip()
        if self.i < len(self.s) and self.s[self.i].isalpha():
            self.i += 1
            return self.s[self.i - 1]
        return None

    def has_number(self) -> bool:
        self.skip()
        return self.i < len(self.s) and (self.s[self.i].isdigit() or self.s[self.i] in "+-.")

    def number(self) -> float:
        self.skip()
        found = _NUMBER.match(self.s, self.i)
        if not found:
            raise ValueError("number")
        self.i = found.end()
        value = float(found[0])
        if not math.isfinite(value):
            raise ValueError("number")
        return value

    def flag(self) -> int:
        self.skip()
        if self.i < len(self.s) and self.s[self.i] in "01":
            self.i += 1
            return int(self.s[self.i - 1])
        raise ValueError("flag")


def _path(d: str, px: float, budget: _Budget) -> list:
    """Subpaths [(points, closed)] of a path's d, curves flattened. A bad command ends the path (as browsers)."""
    reader = _PathReader(d or "")
    subpaths, points = [], []
    x = y = sx = sy = 0.0
    last_c = last_q = None
    command = None

    def flush(closed: bool):
        nonlocal points
        if len(points) > 1:
            subpaths.append((points, closed))
            budget.add_points(len(points))
        points = []

    try:
        while True:
            found = reader.command()
            if found is None:
                if command is None or not reader.has_number():
                    break
            else:
                command = found
            budget.commands += 1
            if budget.commands > MAX_PATH_COMMANDS:
                raise SvgRasterError("경로 명령이 너무 많아서 그리지 않았습니다.")
            rel = command.islower()
            c = command.upper()
            ox, oy = (x, y) if rel else (0.0, 0.0)
            if c == "M":
                flush(False)
                x, y = reader.number() + ox, reader.number() + oy
                sx, sy = x, y
                points = [(x, y)]
                command = "l" if rel else "L"
                last_c = last_q = None
                continue
            if c == "Z":
                if points:
                    points.append((sx, sy))
                flush(True)
                x, y = sx, sy
                points = [(x, y)]
                last_c = last_q = None
                command = None
                continue
            if not points:
                points = [(x, y)]
            if c == "L":
                x, y = reader.number() + ox, reader.number() + oy
                points.append((x, y))
                last_c = last_q = None
            elif c == "H":
                x = reader.number() + ox
                points.append((x, y))
                last_c = last_q = None
            elif c == "V":
                y = reader.number() + oy
                points.append((x, y))
                last_c = last_q = None
            elif c in "CS":
                if c == "C":
                    p1 = (reader.number() + ox, reader.number() + oy)
                else:
                    p1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
                p2 = (reader.number() + ox, reader.number() + oy)
                p3 = (reader.number() + ox, reader.number() + oy)
                points.extend(_cubic((x, y), p1, p2, p3, px))
                last_c, last_q = p2, None
                x, y = p3
            elif c in "QT":
                if c == "Q":
                    p1 = (reader.number() + ox, reader.number() + oy)
                else:
                    p1 = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
                p2 = (reader.number() + ox, reader.number() + oy)
                points.extend(_quad((x, y), p1, p2, px))
                last_q, last_c = p1, None
                x, y = p2
            elif c == "A":
                rx, ry, phi = reader.number(), reader.number(), reader.number()
                large, sweep = reader.flag(), reader.flag()
                ex, ey = reader.number() + ox, reader.number() + oy
                points.extend(_arc(x, y, rx, ry, phi, large, sweep, ex, ey, px))
                x, y = ex, ey
                last_c = last_q = None
            else:
                break
            if len(points) > MAX_POINTS:
                raise SvgRasterError("선과 곡선이 너무 많아서 그리지 않았습니다.")
    except ValueError as error:
        if isinstance(error, SvgRasterError):
            raise
    flush(False)
    return subpaths


def _ellipse(cx, cy, rx, ry, px):
    n = _steps(2 * math.pi * max(rx, ry) * px)
    n = max(n, 16)
    return [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _rect(x, y, w, h, rx, ry, px):
    if rx <= 0 and ry <= 0:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    rx, ry = min(rx or ry, w / 2), min(ry or rx, h / 2)
    n = max(3, _steps(math.pi / 2 * max(rx, ry) * px) // 2)
    out = []
    for cx, cy, start in ((x + w - rx, y + ry, -90), (x + w - rx, y + h - ry, 0),
                          (x + rx, y + h - ry, 90), (x + rx, y + ry, 180)):
        for i in range(n + 1):
            t = math.radians(start + 90 * i / n)
            out.append((cx + rx * math.cos(t), cy + ry * math.sin(t)))
    return out


def _points_attr(text) -> list:
    v = [float(n) for n in _NUMBER.findall(str(text or ""))]
    return [(v[i], v[i + 1]) for i in range(0, len(v) - 1, 2)]


# --- the renderer ----------------------------------------------------------------------------------------

_SKIP = {"defs", "symbol", "marker", "clippath", "mask", "pattern", "lineargradient", "radialgradient", "filter",
         "script", "foreignobject", "style", "title", "desc", "metadata", "animate", "animatetransform",
         "animatemotion", "set", "switch", "cursor", "font", "font-face"}


class _Renderer:
    def __init__(self, root, sheet: _Sheet, ss_matrix, size, budget: _Budget):
        from PIL import Image

        self.root = root
        self.sheet = sheet
        self.budget = budget
        self.size = size
        self.canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        self.ids = {}
        for el in root.iter():
            ident = el.get("id") if isinstance(el.tag, str) else None
            if ident and ident not in self.ids:
                self.ids[ident] = el
        self.base = ss_matrix

    # styles
    def _node(self, el, is_root: bool) -> dict:
        return {"tag": _local(el.tag), "id": el.get("id") or "", "classes": set((el.get("class") or "").split()),
                "root": is_root}

    def _style(self, el, chain, parent: dict) -> dict:
        own: dict = {}
        for name in _PRESENTATION:
            value = el.get(name)
            if value is not None:
                own[name] = value.strip()
        important: dict = {}
        for _, _, declarations in self.sheet.match(chain):
            for name, value, imp in declarations:
                (important if imp else own)[name] = value
        for name, value, imp in _declarations(el.get("style") or ""):
            (important if imp else own)[name] = value
        own.update(important)
        style = {k: v for k, v in parent.items() if k in _INHERITED or k.startswith("--")}
        style["_opacity"] = parent.get("_opacity", 1.0)
        for name, value in own.items():
            if value.lower() == "inherit":
                if name in parent:
                    style[name] = parent[name]
                continue
            style[name] = value
        # custom properties first, then the rest with var() resolved
        for name in list(style):
            if name.startswith("--"):
                style[name] = _resolve_vars(style[name], style)
        for name in list(style):
            if not name.startswith("--") and name != "_opacity" and isinstance(style[name], str):
                style[name] = _resolve_vars(style[name], style)
        parent_fs = parent.get("_fs", 16.0)
        fs = _length(style.get("font-size"), parent_fs, parent_fs) if "font-size" in own else None
        if style.get("font-size") and fs is None and "font-size" in own:
            fs = {"small": 13.0, "medium": 16.0, "large": 18.0, "x-large": 24.0, "smaller": parent_fs / 1.2,
                  "larger": parent_fs * 1.2}.get(style["font-size"].lower())
        style["_fs"] = max(0.0, min(fs, 10_000.0)) if fs is not None else parent_fs
        if "opacity" in own:
            style["_opacity"] = style["_opacity"] * max(0.0, min(1.0, _float(own["opacity"], 1.0)))
        style.pop("opacity", None)
        return style

    def _paint(self, style, which: str):
        value = style.get(which, "black" if which == "fill" else "none")
        current = _colour(style.get("color", "black")) or (0, 0, 0, 1.0)
        value = value.strip()
        if value.lower().startswith("url("):
            found = re.match(r"url\(\s*['\"]?#([^'\")\s]+)['\"]?\s*\)\s*(.*)\Z", value, re.S)
            if not found:
                return None
            target = self.ids.get(found[1])
            got = self._first_stop(target) if target is not None else None
            if got is None and found[2]:
                got = _colour(found[2], current)
            colour = got
        else:
            colour = _colour(value, current)
        if colour is None:
            return None
        alpha = colour[3] * max(0.0, min(1.0, _float(style.get(f"{which}-opacity", 1), 1.0))) * style["_opacity"]
        if alpha <= 0:
            return None
        return colour[0], colour[1], colour[2], alpha

    def _first_stop(self, gradient, depth: int = 0):
        if gradient is None or depth > 4:
            return None
        for stop in gradient:
            if _local(stop.tag) == "stop":
                values = {"stop-color": stop.get("stop-color"), "stop-opacity": stop.get("stop-opacity")}
                for name, value, _ in _declarations(stop.get("style") or ""):
                    values[name] = value
                for _, _, declarations in self.sheet.match([self._node(stop, False)]):
                    for name, value, _ in declarations:
                        if name in values and stop.get(name) is None:
                            values[name] = value
                colour = _colour(values["stop-color"] or "black")
                if colour is None:
                    return None
                return colour[0], colour[1], colour[2], colour[3] * _float(values["stop-opacity"] or 1, 1.0)
        href = gradient.get("href") or gradient.get("{http://www.w3.org/1999/xlink}href")
        if href and href.startswith("#"):
            return self._first_stop(self.ids.get(href[1:]), depth + 1)
        return None

    # painting
    def _composite(self, mask, box, rgba) -> None:
        from PIL import Image

        x0, y0 = box
        self.budget.area += mask.size[0] * mask.size[1]
        if self.budget.area > MAX_PAINT_AREA:
            raise SvgRasterError("칠할 면적이 너무 커서 그리지 않았습니다.")
        alpha = rgba[3]
        if alpha < 0.999:
            table = [round(v * alpha) for v in range(256)]
            mask = mask.point(table)
        layer = Image.new("RGBA", mask.size, (rgba[0], rgba[1], rgba[2], 0))
        layer.putalpha(mask)
        self.canvas.alpha_composite(layer, dest=(x0, y0))

    def _box(self, pts, pad: float):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0 = max(0, int(math.floor(min(xs) - pad)) - 1)
        y0 = max(0, int(math.floor(min(ys) - pad)) - 1)
        x1 = min(self.size[0], int(math.ceil(max(xs) + pad)) + 2)
        y1 = min(self.size[1], int(math.ceil(max(ys) + pad)) + 2)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1, y1

    def _fill(self, subpaths, rgba, evenodd: bool) -> None:
        from PIL import Image, ImageChops, ImageDraw

        shapes = [pts for pts, _ in subpaths if len(pts) >= 3]
        if not shapes:
            return
        box = self._box([p for pts in shapes for p in pts], 0)
        if not box:
            return
        x0, y0, x1, y1 = box
        mask = Image.new("L", (x1 - x0, y1 - y0), 0)
        if len(shapes) == 1:
            ImageDraw.Draw(mask).polygon([(x - x0, y - y0) for x, y in shapes[0]], fill=255)
        else:
            signs = {_signed_area(pts) > 0 for pts in shapes}
            union = not evenodd and len(signs) == 1
            draw = ImageDraw.Draw(mask)
            for pts in shapes:
                shifted = [(x - x0, y - y0) for x, y in pts]
                if union:
                    draw.polygon(shifted, fill=255)
                else:
                    one = Image.new("L", mask.size, 0)
                    ImageDraw.Draw(one).polygon(shifted, fill=255)
                    mask = ImageChops.difference(mask, one)
                    draw = ImageDraw.Draw(mask)
        self._composite(mask, (x0, y0), rgba)

    def _stroke(self, subpaths, rgba, width: float, dashes, cap: str) -> None:
        from PIL import Image, ImageDraw

        lines = []
        for pts, closed in subpaths:
            if closed and pts and pts[0] != pts[-1]:
                pts = pts + [pts[0]]
            lines.extend(_dash(pts, dashes) if dashes else [pts])
        lines = [ln for ln in lines if len(ln) >= 2]
        if not lines:
            return
        w = max(1, int(round(width)))
        box = self._box([p for ln in lines for p in ln], w / 2 + 1)
        if not box:
            return
        x0, y0, x1, y1 = box
        mask = Image.new("L", (x1 - x0, y1 - y0), 0)
        draw = ImageDraw.Draw(mask)
        r = w / 2
        for ln in lines:
            shifted = [(x - x0, y - y0) for x, y in ln]
            draw.line(shifted, fill=255, width=w, joint="curve" if w > 2 else None)
            if cap == "round" and w > 2:
                for px, py in (shifted[0], shifted[-1]):
                    draw.ellipse((px - r, py - r, px + r, py + r), fill=255)
        self._composite(mask, (x0, y0), rgba)

    def _shape(self, subpaths_user, style, m) -> None:
        self.budget.drawn += 1
        if self.budget.drawn > MAX_DRAWN:
            raise SvgRasterError("그릴 도형이 너무 많아서 그리지 않았습니다.")
        subpaths = [([_apply(m, x, y) for x, y in pts], closed) for pts, closed in subpaths_user]
        fill = self._paint(style, "fill")
        if fill:
            self._fill(subpaths, fill, style.get("fill-rule", "nonzero").strip().lower() == "evenodd")
        stroke = self._paint(style, "stroke")
        if stroke:
            k = _scale_of(m)
            sw = _length(style.get("stroke-width", "1"), style["_fs"]) or 0.0
            if sw <= 0:
                return
            dashes = None
            raw = style.get("stroke-dasharray", "none").strip().lower()
            if raw not in ("none", ""):
                values = [(_length(v, style["_fs"]) or 0.0) * k for v in re.split(r"[\s,]+", raw) if v]
                if values and sum(values) > 0.5 and all(v >= 0 for v in values):
                    dashes = values * (2 if len(values) % 2 else 1)
            self._stroke(subpaths, stroke, sw * k, dashes, style.get("stroke-linecap", "butt").strip().lower())

    # text
    def _font(self, style, size_px: float, text: str):
        from PIL import ImageFont

        from . import slide_measure

        weight = str(style.get("font-weight", "normal")).strip().lower()
        bold = weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600)
        family = str(style.get("font-family", "")).split(",")[0].strip(" '\"").lower()
        mono = (any(w in family for w in ("mono", "courier", "consol", "menlo")) or family == "monospace") \
            and text.isascii()
        size = max(1, min(2000, int(round(size_px))))
        font = slide_measure.pil_font(size, bold, mono) or slide_measure.pil_font(size, bold, False)
        if font is None:
            try:
                font = ImageFont.load_default(size)
            except Exception:
                font = ImageFont.load_default()
        return font

    def _text(self, el, chain, style, m) -> None:
        """A <text> with its <tspan>s: runs laid out left to right, anchored per line (a new x starts a line)."""
        lines: list = []   # [anchor x, y, anchor, [(text, style, dx, dy)]]
        pen = [_length(_first(el.get("x")), style["_fs"]) or 0.0, _length(_first(el.get("y")), style["_fs"]) or 0.0]

        def start_line(x, y, st):
            lines.append([x, y, st.get("text-anchor", "start").strip().lower(), []])

        start_line(pen[0], pen[1], style)
        dx0 = _length(_first(el.get("dx")), style["_fs"]) or 0.0
        dy0 = _length(_first(el.get("dy")), style["_fs"]) or 0.0
        lines[-1][0] += dx0
        lines[-1][1] += dy0

        def add(text, st):
            if text:
                text = re.sub(r"\s+", " ", text)
                if text.strip() or lines[-1][3]:
                    lines[-1][3].append((text, st))

        def walk(node, st, depth):
            add(node.text, st)
            for child in node:
                name = _local(child.tag)
                if name == "tspan" and depth < 8:
                    sub_chain = chain + [self._node(child, False)]
                    cst = self._style(child, sub_chain, st)
                    if str(cst.get("display", "")).strip() == "none":
                        add(child.tail, st)
                        continue
                    nx, ny = child.get("x"), child.get("y")
                    ddx = _length(_first(child.get("dx")), cst["_fs"]) or 0.0
                    ddy = _length(_first(child.get("dy")), cst["_fs"]) or 0.0
                    if nx is not None or ny is not None:
                        x = _length(_first(nx), cst["_fs"]) if nx is not None else lines[-1][0]
                        y = _length(_first(ny), cst["_fs"]) if ny is not None else lines[-1][1]
                        start_line((x or 0.0) + ddx, (y or 0.0) + ddy, cst)
                    elif ddx or ddy:
                        if lines[-1][3]:
                            lines[-1][3].append(("", {"_move": (ddx, ddy)}))
                        else:
                            lines[-1][0] += ddx
                            lines[-1][1] += ddy
                    walk(child, cst, depth + 1)
                add(child.tail, st)

        walk(el, style, 0)
        k = _scale_of(m)
        for x, y, anchor, runs in lines:
            if not runs:
                continue
            runs[0] = (runs[0][0].lstrip(), runs[0][1]) if runs[0][0] else runs[0]
            runs[-1] = (runs[-1][0].rstrip(), runs[-1][1]) if runs[-1][0] else runs[-1]
            laid, total, off_y = [], 0.0, 0.0
            for text, st in runs:
                if "_move" in st:
                    total += st["_move"][0] * k
                    off_y += st["_move"][1] * k
                    continue
                if not text:
                    continue
                font = self._font(st, st["_fs"] * k, text)
                width = font.getlength(text) if hasattr(font, "getlength") else len(text) * st["_fs"] * k * 0.6
                laid.append((text, st, font, total, off_y))
                total += width
            if not laid:
                continue
            ax, ay = _apply(m, x, y)
            shift = {"middle": total / 2, "end": total}.get(anchor, 0.0)
            for text, st, font, off, oy in laid:
                fill = self._paint(st, "fill")
                if not fill:
                    continue
                self.budget.drawn += 1
                if self.budget.drawn > MAX_DRAWN:
                    raise SvgRasterError("그릴 도형이 너무 많아서 그리지 않았습니다.")
                base = str(st.get("dominant-baseline", "")).strip().lower()
                v = {"middle": "m", "central": "m", "hanging": "t", "text-before-edge": "t"}.get(base, "s")
                self._draw_text(text, font, ax - shift + off, ay + oy, v, fill)

    def _draw_text(self, text, font, x, y, v, fill) -> None:
        from PIL import Image, ImageDraw

        anchor = "l" + v
        try:
            left, top, right, bottom = font.getbbox(text, anchor=anchor)
        except (TypeError, ValueError):   # a bitmap font without anchors
            anchor = None
            left, top, right, bottom = font.getbbox(text)
            top, bottom = top - (bottom - top), bottom - (bottom - top)
        x0, y0 = int(math.floor(x + left)) - 1, int(math.floor(y + top)) - 1
        w, h = int(math.ceil(right - left)) + 3, int(math.ceil(bottom - top)) + 3
        if w <= 0 or h <= 0 or x0 >= self.size[0] or y0 >= self.size[1] or x0 + w <= 0 or y0 + h <= 0:
            return
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).text((x - x0, y - y0), text, font=font, fill=255, anchor=anchor)
        cx0, cy0 = max(0, -x0), max(0, -y0)
        cx1, cy1 = min(w, self.size[0] - x0), min(h, self.size[1] - y0)
        mask = mask.crop((cx0, cy0, cx1, cy1))
        self._composite(mask, (x0 + cx0, y0 + cy0), fill)

    # images
    def _image(self, el, m) -> None:
        from PIL import Image

        href = (el.get("href") or el.get("{http://www.w3.org/1999/xlink}href") or "").strip()
        found = re.match(r"data:image/(png|jpe?g);base64,(.*)\Z", href, re.S | re.I)
        if not found or len(found[2]) > MAX_IMAGE_BYTES * 4 // 3 + 4:
            return   # never fetched: only a small embedded picture is drawn
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", found[2]), validate=False)
            picture = Image.open(io.BytesIO(raw), formats=["PNG", "JPEG"])
            if picture.size[0] * picture.size[1] > MAX_IMAGE_PIXELS:
                return
            picture = picture.convert("RGBA")
        except Exception:
            return
        x, y = _length(el.get("x")) or 0.0, _length(el.get("y")) or 0.0
        w = _length(el.get("width")) or picture.size[0]
        h = _length(el.get("height")) or picture.size[1]
        corners = [_apply(m, x, y), _apply(m, x + w, y + h)]
        x0, y0 = min(c[0] for c in corners), min(c[1] for c in corners)
        x1, y1 = max(c[0] for c in corners), max(c[1] for c in corners)
        pw, ph = int(round(x1 - x0)), int(round(y1 - y0))
        if pw <= 0 or ph <= 0 or pw * ph > 64_000_000:
            return
        picture = picture.resize((pw, ph), Image.LANCZOS)
        layer = Image.new("RGBA", self.size, (0, 0, 0, 0))
        layer.paste(picture, (int(round(x0)), int(round(y0))))
        self.budget.area += self.size[0] * self.size[1]
        self.canvas.alpha_composite(layer)

    # the walk
    def draw(self, el, chain, parent_style, m, depth: int = 0, use_depth: int = 0) -> None:
        name = _local(el.tag).lower()
        if not name or name in _SKIP:
            return
        node = self._node(el, not chain)
        chain = chain + [node]
        style = self._style(el, chain, parent_style)
        if str(style.get("display", "")).strip().lower() == "none":
            return
        if depth > 200:
            raise SvgRasterError("그림이 너무 깊게 겹쳐 있어서 그리지 않았습니다.")
        hidden = str(style.get("visibility", "visible")).strip().lower() in ("hidden", "collapse")
        if name != "svg" or chain[:-1]:
            m = _mul(m, _transform(el.get("transform")))
        fs = style["_fs"]
        if name == "svg":
            if len(chain) > 1:   # a nested viewport
                x, y = _length(el.get("x"), fs) or 0.0, _length(el.get("y"), fs) or 0.0
                w, h = _length(el.get("width"), fs), _length(el.get("height"), fs)
                vb = el.get("viewBox")
                if w is None or h is None:
                    v = [float(n) for n in _NUMBER.findall(vb or "")]
                    w = w if w is not None else (v[2] if len(v) == 4 else 100.0)
                    h = h if h is not None else (v[3] if len(v) == 4 else 100.0)
                m = _mul(_mul(m, (1, 0, 0, 1, x, y)), _viewport(vb, w, h, el.get("preserveAspectRatio")))
            for child in el:
                self.draw(child, chain, style, m, depth + 1, use_depth)
            return
        if name in ("g", "a"):
            for child in el:
                self.draw(child, chain, style, m, depth + 1, use_depth)
            return
        if name == "use":
            href = (el.get("href") or el.get("{http://www.w3.org/1999/xlink}href") or "").strip()
            target = self.ids.get(href[1:]) if href.startswith("#") else None
            if target is None or use_depth >= MAX_USE_DEPTH or target is el:
                return
            m2 = _mul(m, (1, 0, 0, 1, _length(el.get("x"), fs) or 0.0, _length(el.get("y"), fs) or 0.0))
            if _local(target.tag).lower() == "symbol":
                for child in target:
                    self.draw(child, chain, style, m2, depth + 1, use_depth + 1)
            else:
                self.draw(target, chain, style, m2, depth + 1, use_depth + 1)
            return
        if hidden:
            return
        px = _scale_of(m)
        if name == "text":
            self._text(el, chain, style, m)
            return
        if name == "image":
            self._image(el, m)
            return
        subpaths = None
        if name == "rect":
            w, h = _length(el.get("width"), fs) or 0.0, _length(el.get("height"), fs) or 0.0
            if w > 0 and h > 0:
                rx_raw, ry_raw = _length(el.get("rx"), fs), _length(el.get("ry"), fs)
                rx = rx_raw if rx_raw is not None else (ry_raw or 0.0)
                ry = ry_raw if ry_raw is not None else rx
                subpaths = [(_rect(_length(el.get("x"), fs) or 0.0, _length(el.get("y"), fs) or 0.0, w, h,
                                   max(0.0, rx), max(0.0, ry), px), True)]
        elif name in ("circle", "ellipse"):
            if name == "circle":
                rx = ry = _length(el.get("r"), fs) or 0.0
            else:
                rx, ry = _length(el.get("rx"), fs) or 0.0, _length(el.get("ry"), fs) or 0.0
            if rx > 0 and ry > 0:
                subpaths = [(_ellipse(_length(el.get("cx"), fs) or 0.0, _length(el.get("cy"), fs) or 0.0, rx, ry, px),
                             True)]
        elif name == "line":
            subpaths = [([(_length(el.get("x1"), fs) or 0.0, _length(el.get("y1"), fs) or 0.0),
                          (_length(el.get("x2"), fs) or 0.0, _length(el.get("y2"), fs) or 0.0)], False)]
            style = dict(style, fill="none")
        elif name in ("polyline", "polygon"):
            pts = _points_attr(el.get("points"))
            self.budget.add_points(len(pts))
            if len(pts) >= 2:
                subpaths = [(pts, name == "polygon")]
        elif name == "path":
            subpaths = _path(el.get("d") or "", px, self.budget)
        if subpaths:
            self._shape(subpaths, style, m)


def _first(value):
    if value is None:
        return None
    found = re.split(r"[\s,]+", str(value).strip())
    return found[0] if found and found[0] else None


def _signed_area(pts) -> float:
    return sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
               for i in range(len(pts))) / 2


def _dash(pts, pattern) -> list:
    """A polyline cut into dashes (device pixels)."""
    out, current = [], []
    index, left, on = 0, pattern[0], True
    count = 0
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        seg = math.hypot(bx - ax, by - ay)
        pos = 0.0
        if on and not current:
            current = [(ax, ay)]
        while seg - pos > left:
            pos += left
            t = pos / seg
            point = (ax + (bx - ax) * t, ay + (by - ay) * t)
            if on:
                current.append(point)
                out.append(current)
                current = []
            else:
                current = [point]
            on = not on
            index = (index + 1) % len(pattern)
            left = pattern[index]
            count += 1
            if count > MAX_POINTS:
                raise SvgRasterError("점선이 너무 촘촘해서 그리지 않았습니다.")
        left -= seg - pos
        if on:
            current.append((bx, by))
    if on and len(current) >= 2:
        out.append(current)
    return out


def _size(root) -> tuple[float, float]:
    vb = [float(n) for n in _NUMBER.findall(root.get("viewBox") or "")]
    has_vb = len(vb) == 4 and vb[2] > 0 and vb[3] > 0
    w = root.get("width")
    h = root.get("height")
    w = None if w is None or w.strip().endswith("%") else _length(w)
    h = None if h is None or h.strip().endswith("%") else _length(h)
    if w is None and h is None:
        w, h = (vb[2], vb[3]) if has_vb else (300.0, 150.0)
    elif w is None:
        w = h * vb[2] / vb[3] if has_vb else 300.0
    elif h is None:
        h = w * vb[3] / vb[2] if has_vb else 150.0
    if not (w and h and w > 0 and h > 0 and math.isfinite(w) and math.isfinite(h)):
        raise SvgRasterError("그림의 크기(width/height/viewBox)를 알 수 없습니다.")
    return w, h


def rasterise(svg_text: str, max_side: int = 2000, scale: float = 2.0,
              background: str | None = "#ffffff") -> tuple[bytes, int, int]:
    """PNG bytes and the pixel size of an SVG picture (the subset this module knows), or SvgRasterError."""
    from PIL import Image

    root = _parse(svg_text)
    sheet = _Sheet()
    for el in root.iter():
        if _local(el.tag) == "style":
            sheet.add("".join(el.itertext()))
    w, h = _size(root)
    scale = scale if scale and scale > 0 and math.isfinite(scale) else 1.0
    max_side = max(16, int(max_side or 2000))
    k = scale
    if max(w, h) * k > max_side:
        k = max_side / max(w, h)
    out_w, out_h = max(1, int(round(w * k))), max(1, int(round(h * k)))
    ss = 2 if out_w * out_h <= 2_500_000 else 1
    size = (out_w * ss, out_h * ss)
    matrix = _mul((k * ss, 0, 0, k * ss, 0, 0), _viewport(root.get("viewBox"), w, h, root.get("preserveAspectRatio")))
    renderer = _Renderer(root, sheet, matrix, size, _Budget())
    renderer.draw(root, [], {"_fs": 16.0, "_opacity": 1.0}, matrix)
    image = renderer.canvas
    if ss != 1:
        image = image.resize((out_w, out_h), Image.LANCZOS)
    if background is not None:
        colour = _colour(background) or (255, 255, 255, 1.0)
        paper = Image.new("RGBA", image.size, (colour[0], colour[1], colour[2], round(colour[3] * 255)))
        paper.alpha_composite(image)
        image = paper.convert("RGB") if colour[3] >= 1 else paper
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False, compress_level=6)
    return buffer.getvalue(), out_w, out_h


def can_rasterise(svg_text: str) -> bool:
    """True when the picture parses within the limits and a small trial drawing succeeds."""
    try:
        rasterise(svg_text, max_side=200, scale=1.0)
        return True
    except SvgRasterError:
        return False
    except Exception:
        return False
