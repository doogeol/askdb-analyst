"""A model's ```svg block, drawn: which ones are safe to draw, and the page that draws one.

Only a standalone, static SVG document qualifies. Anything that could fetch, run or link is
refused (when in doubt, refused); the page is served from the strict preview route, whose
policy is the second wall. Pure functions over text.
"""
from __future__ import annotations

import re

MAX = 300_000  # characters of one block (web.MAX_HTML is the same limit)
NO_CLICKS = "<style>a,area{pointer-events:none!important}</style>"
HEAD = ('<!doctype html><meta charset="utf-8"><style>html,body{margin:0;background:#fff}'
        'svg{display:block;max-width:100%;height:auto;margin:auto}</style>')

PROLOG = re.compile(r"<\?xml\b[^>]*\?>\s*", re.IGNORECASE)
START = re.compile(r"<svg(?=[\s>])", re.IGNORECASE)
TAG = re.compile(r"<\s*/?\s*([a-z][\w:.-]*)", re.IGNORECASE)
HREF = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
URL = re.compile(r"""url\(\s*["']?\s*([^)]*)""", re.IGNORECASE)
# Each is refused wherever it appears, text and comments included.
FORBIDDEN = re.compile(
    r"<\s*(?:script|foreignobject|iframe|object|embed|set|a|image|audio|video|link|meta|base)(?![\w:.-])"
    r"|(?<![\w-])on[a-z]+\s*="                       # event handlers
    r"|<!(?!--)|<\?|&(?!(?:amp|lt|gt|quot|apos);)|\\"  # doctype, entity, CDATA, escapes
    r"|@import|javascript:|data:|vbscript:|image-set\(|expression\(|attributename\s*=\s*[\"']?[^\"'>\s]*href",
    re.IGNORECASE)
# Elements a drawing needs; fe* (filter primitives) are matched by prefix.
ELEMENTS = {"svg", "g", "defs", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text",
            "tspan", "textpath", "title", "desc", "style", "lineargradient", "radialgradient", "stop", "clippath",
            "mask", "pattern", "marker", "symbol", "use", "filter", "animate", "animatetransform", "animatemotion",
            "switch", "metadata"}


def body(text: str) -> str | None:
    """The `<svg>…</svg>` part of a standalone document, or None."""
    text = PROLOG.sub("", text.strip(), count=1).strip()
    if not (text[:4].lower() == "<svg" and text[-6:].lower() == "</svg>" and START.match(text)):
        return None
    return text if len(START.findall(text)) == 1 else None


def safe(text: str) -> bool:
    if not isinstance(text, str) or len(text) > MAX:
        return False
    svg = body(text)
    if svg is None or FORBIDDEN.search(svg):
        return False
    for name in TAG.findall(svg):
        name = name.lower()
        if name not in ELEMENTS and not name.startswith("fe"):
            return False
    for match in HREF.finditer(svg):
        if not next(g for g in match.groups() if g is not None).strip().startswith("#"):
            return False
    return all(m.group(1).strip().startswith("#") for m in URL.finditer(svg))


def page(text: str) -> bytes:
    """The document the preview frame loads; `text` has passed `safe`."""
    return (HEAD + (body(text) or "") + NO_CLICKS).encode("utf-8", "replace")


def hook(project, hub, ask, answer) -> dict:
    """Answer hook: the indices (among the top-level svg fences) that may be drawn."""
    from . import md
    found = [text for lang, text, _ in md.fences(str(answer.text or "")) if lang == "svg"]
    drawn = [i for i, text in enumerate(found) if safe(text)]
    return {"svgs": drawn} if drawn else {}
