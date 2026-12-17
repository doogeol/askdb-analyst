"""Helpers shared by the wave tests."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from askdb import diagram_svg as dsvg, wave_base, wave_svg

GOLDEN = Path(__file__).parent / "wave_golden"
CLASSES = dsvg.CLASSES | wave_base.CLASSES


class Walk(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list = []
        self.bad: list = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag not in dsvg.SVG_TAGS and tag != "style":   # a standalone file carries its own <style>
            self.bad.append((tag, None, None))
        for name, value in attrs:
            value = value or ""
            if name == "class":
                ok = value in CLASSES
            else:
                ok = dsvg.attribute_ok(tag, name, value) is True
            if not ok:
                self.bad.append((tag, name, value))


def allowed(svg: str) -> list:
    w = Walk()
    w.feed(svg)
    return w.bad


def draw(source: str, theme: str = "light", data=None):
    s = wave_svg.scene(source, data)
    return s, s.svg(theme)[0]


def paths(svg: str, look: str) -> list[str]:
    return re.findall(rf'<path class="wv-{look}" d="([^"]+)"', svg)


def points(d: str) -> list[tuple[float, float]]:
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d)]
    return list(zip(nums[::2], nums[1::2]))


def texts(svg: str) -> list[str]:
    return [t.replace("​", "") for t in re.findall(r"<text[^>]*>([^<]*)</text>", svg)]
