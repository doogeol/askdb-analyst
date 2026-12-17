"""One look for everything askdb draws: diagrams, charts, graphs, dashboard cards, slides.

The values live in static/look.json (the one source). This module reads them for the Python drawers
(diagram_svg, chart pages, slides) and writes the two files the browser reads: static/look.css (custom
properties, light and dark) and static/look.js (the same values for scripts). `python -m askdb.look`
writes both; tests/test_look.py fails when either is out of date, and checks that the JavaScript and
Python token sets are identical, that every text colour reads (>= 4.5:1) on every surface it stands on,
and that the categorical palette passes the dataviz checks.

The look itself is adapted from diagram-design by Cathryn Lavery (MIT; askdb/NOTICE-diagram-design.txt)
and the reference palette of the dataviz method; no code of either is used.
"""
from __future__ import annotations

import math
import json
import re
import unicodedata
from functools import lru_cache
from importlib import resources
from pathlib import Path

STATIC = Path(__file__).parent / "static"
MODES = ("light", "dark")
HEADER = "generated from look.json by askdb/look.py (python -m askdb.look); do not edit"


@lru_cache(maxsize=1)
def _raw() -> str:
    return resources.files("askdb").joinpath("static", "look.json").read_text(encoding="utf-8")


def tokens() -> dict:
    """A fresh copy of every token (callers may change their copy)."""
    return json.loads(_raw())


@lru_cache(maxsize=1)
def _frozen() -> dict:
    return json.loads(_raw())


def colours(mode: str) -> dict[str, str]:
    """The named colours of `mode` ("light" or "dark")."""
    return dict(_frozen()["colour"]["dark" if mode == "dark" else "light"])


def series(mode: str) -> list[str]:
    return list(_frozen()["series"]["dark" if mode == "dark" else "light"])


def font(name: str) -> str:
    return _frozen()["font"][name]


def get(*path):
    """A value by its path, e.g. get("radius", "node")."""
    value = _frozen()
    for key in path:
        value = value[key]
    return json.loads(json.dumps(value)) if isinstance(value, (dict, list)) else value


# --- the custom properties ----------------------------------------------------------------------------

def variables(mode: str) -> dict[str, str]:
    """`--lk-*` name -> value for one mode: the colours, the series, the ramps and the status colours."""
    t = _frozen()
    m = "dark" if mode == "dark" else "light"
    out = {f"--lk-{key}": value for key, value in t["colour"][m].items()}
    out.update({f"--lk-s{i + 1}": value for i, value in enumerate(t["series"][m])})
    out.update({f"--lk-q{i + 1}": value for i, value in enumerate(t["sequential"][m])})
    div = t["diverging"][m]
    out.update({f"--lk-dn{i + 1}": value for i, value in enumerate(div["low"])})
    out["--lk-dmid"] = div["mid"]
    out.update({f"--lk-dp{i + 1}": value for i, value in enumerate(div["high"])})
    out.update({f"--lk-{name}": status["colour"] for name, status in t["status"].items()})
    return out


def constants() -> dict[str, str]:
    """`--lk-*` properties that do not change with the mode: fonts, strokes, radii, dashes, motion."""
    t = _frozen()
    out = {f"--lk-font-{name}": value for name, value in t["font"].items()}
    out.update({f"--lk-sw-{name}": f"{value}px" for name, value in t["stroke"].items()})
    out.update({f"--lk-r-{name}": f"{value}px" for name, value in t["radius"].items()})
    out.update({f"--lk-dash-{name}": value or "none" for name, value in t["dash"].items()})
    out.update({f"--lk-gap-{name}": f"{value}px" for name, value in t["space"].items()})
    out.update({f"--lk-t-{name}": f"{spec['weight']} {spec['size']}px var(--lk-font-{spec['font']})"
                for name, spec in t["text"].items()})
    out["--lk-motion"] = f"{t['motion']['ms']}ms"
    out["--lk-ease"] = t["motion"]["ease"]
    return out


def _block(values: dict[str, str]) -> str:
    return ";".join(f"{key}:{value}" for key, value in values.items())


def css() -> str:
    """static/look.css: light by default; dark on screen where the app says so (data-theme) or, before it
    does and on pages of their own, where the system is dark; `.lk-light` / `.lk-dark` pin a mode (paper
    that is always light, galleries). Reduced motion and forced colours are honoured here once."""
    light, dark = _block(variables("light")), _block(variables("dark"))
    return (f"/* {HEADER} */\n"
            f":root{{color-scheme:light;{_block(constants())};{light}}}\n"
            f"@media screen{{:root[data-theme=dark]{{color-scheme:dark;{dark}}}}}\n"
            f"@media screen and (prefers-color-scheme:dark){{:root:not([data-theme]){{color-scheme:dark;{dark}}}}}\n"
            f".lk-dark{{color-scheme:dark;{dark}}}\n.lk-light{{color-scheme:light;{light}}}\n"
            "@media (prefers-reduced-motion:reduce){:root{--lk-motion:0ms}}\n"
            "@media (forced-colors:active){:root{--lk-acc:Highlight;--lk-ink:CanvasText;--lk-muted:CanvasText;"
            "--lk-soft:CanvasText;--lk-rule:CanvasText;--lk-rule2:CanvasText;--lk-grid:GrayText;--lk-axis:CanvasText}}\n")


def page_css(mode: str = "auto") -> str:
    """The custom properties for a page of its own (a report, a share file): `auto` follows the reader's
    system on screen and prints light; "light"/"dark" pin it."""
    light, dark = _block(variables("light")), _block(variables("dark"))
    head = f":root{{{_block(constants())};{dark if mode == 'dark' else light}}}"
    if mode == "auto":
        head += f"@media screen and (prefers-color-scheme:dark){{:root{{{dark}}}}}"
    return head + "@media (prefers-reduced-motion:reduce){:root{--lk-motion:0ms}}"


def js() -> str:
    """static/look.js: a classic script, so that the report pages can inline it before chart.js."""
    data = json.dumps(_frozen(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (f"// {HEADER}\n// The tokens of askdb's drawings, for scripts: globalThis.askdbLook (frozen).\n"
            "(function (root) {\n  const deep = (o) => { Object.values(o).forEach((v) => v && typeof v === \"object\" && deep(v));"
            " return Object.freeze(o); };\n"
            f"  root.askdbLook = deep(/*LOOK*/{data}/*END*/);\n}})(globalThis);\n")


def write(static: Path = STATIC) -> list[Path]:
    paths = []
    for name, text in (("look.css", css()), ("look.js", js())):
        path = static / name
        path.write_text(text, encoding="utf-8", newline="\n")
        paths.append(path)
    return paths


# --- colour arithmetic (WCAG 2) -----------------------------------------------------------------------

def _linear(hex_colour: str) -> list[float]:
    h = hex_colour.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return out


def luminance(hex_colour: str) -> float:
    r, g, b = _linear(hex_colour)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# --- text without fonts: widths and wrapping with East Asian widths -----------------------------------

def char_em(c: str, mono: bool = False, bold: bool = False) -> float:
    """The width of one character in em: wide and full-width characters (Hangul, Han, kana, full-width
    forms) one em, combining marks and format characters nothing, the rest the font's average."""
    if unicodedata.combining(c) or unicodedata.category(c) in ("Mn", "Me", "Cf"):
        return 0.0
    m = _frozen()["measure"]
    if unicodedata.east_asian_width(c) in "WF":
        return m["wide"]
    return m["mono"] if mono else (m["bold"] if bold else m["sans"])


def width(text: str, size: float, mono: bool = False, bold: bool = False, track: float = 0) -> float:
    """A conservative width in px of `text` at `size` px."""
    # math.fsum: the same exactly-rounded sum on every Python (the builtin sum() of 3.12 adds with compensation, 3.11 does
    # not, so a width could land either side of a whole number and `int(width)` differed by one pixel).
    return round(math.fsum(char_em(c, mono, bold) + (track if char_em(c, mono, bold) else 0) for c in str(text)) * size, 9)


def style_width(text: str, style: str) -> float:
    spec = _frozen()["text"][style]
    return width(text, spec["size"], spec["font"] == "mono", spec["weight"] >= 600)


_BREAK_AFTER = set(" \t/·,.;:)]}>-_|")


def _pieces(text: str) -> list[str]:
    """Pieces a line may break between: a word with its trailing space; Korean words (어절) stay whole
    as long as they fit (keep-all), and a run of Han or kana may break between characters."""
    out, cur = [], ""
    for c in text:
        cur += c
        if c in _BREAK_AFTER or (unicodedata.east_asian_width(c) in "WF" and not ("가" <= c <= "힣")):
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def wrap(text: str, most: float, style: str = "name") -> list[str]:
    """Lines of `text` no wider than `most` px in `style`. `<br>` and newlines break; a word longer than
    a line is cut by characters. Never an empty list."""
    measure = lambda s: style_width(s, style)  # noqa: E731
    out: list[str] = []
    for part in re.split(r"<br\s*/?>|\n", str(text or ""), flags=re.IGNORECASE):
        line = ""
        for piece in _pieces(part):
            if line and measure((line + piece).rstrip()) > most:
                out.append(line.rstrip())
                line = piece.lstrip()
            else:
                line += piece
            while measure(line.rstrip()) > most and len(line) > 1:
                cut = len(line) - 1
                while cut > 1 and measure(line[:cut]) > most:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return [line for line in out if line] or [""]


def clamp(lines: list[str], most_lines: int, most: float, style: str = "name") -> tuple[list[str], bool]:
    """At most `most_lines` lines; the last kept line ends in "…" when text was dropped. (lines, cut)."""
    if len(lines) <= most_lines:
        return lines, False
    kept = lines[:most_lines]
    last = kept[-1]
    while last and style_width(last + "…", style) > most:
        last = last[:-1]
    kept[-1] = last.rstrip() + "…"
    return kept, True


def fit_label(text: str, most: float | None = None, lines: int | None = None, style: str = "name") -> tuple[list[str], bool]:
    """Wrapped and clamped: what a box shows, and whether the full text needs a <title> tooltip."""
    w = _frozen()["wrap"]
    most = w["node"] if most is None else most
    return clamp(wrap(text, most, style), w["lines"] if lines is None else lines, most, style)


if __name__ == "__main__":
    for written in write():
        print(written)
