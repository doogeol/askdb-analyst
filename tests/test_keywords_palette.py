"""중요 키워드 색 강조: one palette, readable on every surface (light, dark, 낮음, colour-blind, print), and every kind
has a cue that is not colour, so the kinds stay apart when the hues do not."""
import itertools
import re
from pathlib import Path

import pytest

from askdb import keywords as K

STATIC = Path(K.__file__).parent / "static"
KW_CSS = (STATIC / "keywords.css").read_text(encoding="utf-8")
APP_CSS = (STATIC / "app.css").read_text(encoding="utf-8")

NAMES = {"key": "k", "num": "n", "warn": "w", "decision": "d", "name": "t"}
SURFACES = ["--bg", "--bg-subtle", "--bg-sunken", "--bg-press", "--bg-raised", "--warn-soft", "--crit-soft", "--info-soft",
            "--good-soft", "--accent-soft"]
HEX = r"#[0-9A-Fa-f]{6}"


# --- reading the style sheets ----------------------------------------------------------------------------------

def block(css: str, opener: str) -> str:
    """The body of the first `{...}` that follows `opener`, nested braces counted."""
    at = css.index(opener)
    start = at + opener.rindex("{") + 1 if "{" in opener else css.index("{", at) + 1
    depth, i = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        i += 1
    return css[start:i - 1]


def variables(body: str) -> dict:
    return {name: value.strip() for name, value in re.findall(r"(--[\w-]+):([^;}]+)", body)}


def light_palette(css=KW_CSS) -> dict:
    found = dict(re.findall(r"--kw-(\w+):var\(--look-kw-\1,(" + HEX + r")\)", block(css, ":root{")))
    return {NAMES[name]: value.upper() for name, value in found.items()}


def dark_palettes(css=KW_CSS) -> list:
    out = []
    for opener in ("@media screen{:root[data-theme=dark]{", "@media screen and (prefers-color-scheme:dark){:root:not([data-theme]){"):
        found = dict(re.findall(r"--kw-(\w+):var\(--look-kw-\1-dark,(" + HEX + r")\)", block(css, opener)))
        out.append({NAMES[name]: value.upper() for name, value in found.items()})
    return out


LIGHT = light_palette()
DARK = dark_palettes()[0]
APP_LIGHT = variables(block(APP_CSS, ":root{color-scheme:light;"))
APP_DARK = variables(block(APP_CSS, "@media screen{:root[data-theme=dark]{"))
APP_DARK_AUTO = variables(block(APP_CSS, "@media screen and (prefers-color-scheme:dark){:root:not([data-theme]){"))
THEMES = {
    "light": {"ink": APP_LIGHT["--ink"], "surfaces": {s: APP_LIGHT[s] for s in SURFACES}, "palette": LIGHT},
    "dark": {"ink": APP_DARK["--ink"], "surfaces": {s: APP_DARK[s] for s in SURFACES}, "palette": DARK},
}


def rules(css: str) -> dict:
    """selector -> declarations, for the top-level rules (media blocks left out)."""
    flat, depth, i, out = "", 0, 0, {}
    while i < len(css):           # drop @media blocks
        if css.startswith("@media", i):
            body_start = css.index("{", i) + 1
            depth, j = 1, body_start
            while depth:
                depth += {"{": 1, "}": -1}.get(css[j], 0)
                j += 1
            i = j
            continue
        flat += css[i]
        i += 1
    flat = re.sub(r"/\*.*?\*/", "", flat, flags=re.S)
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", flat):
        for one in selector.split(","):
            out.setdefault(one.strip(), "")
            out[one.strip()] += body + ";"
    return out


# --- colour arithmetic -----------------------------------------------------------------------------------------

def rgb(hex_: str) -> tuple:
    hex_ = hex_.lstrip("#")
    return tuple(int(hex_[i:i + 2], 16) / 255 for i in (0, 2, 4))


def linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def gamma(c: float) -> float:
    c = min(1.0, max(0.0, c))
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def luminance(c: tuple) -> float:
    r, g, b = (linear(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: tuple, b: tuple) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(c: tuple, ink: tuple, share: float) -> tuple:
    """color-mix(in srgb, c share, ink): a straight mix of the encoded channels."""
    return tuple(share * x + (1 - share) * y for x, y in zip(c, ink))


# Machado, Oliveira & Fernandes 2009, severity 1.0, applied to linear RGB.
MACHADO = {
    "protanopia": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
    "deuteranopia": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "tritanopia": ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602), (0.004733, 0.691367, 0.303900)),
}


def simulate(c: tuple, kind: str) -> tuple:
    lin = [linear(x) for x in c]
    return tuple(gamma(sum(m * v for m, v in zip(row, lin))) for row in MACHADO[kind])


def lab(c: tuple) -> tuple:
    r, g, b = (linear(x) for x in c)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = [v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116 for v in (x, y, z)]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


def delta_e(a: tuple, b: tuple) -> float:
    return sum((p - q) ** 2 for p, q in zip(lab(a), lab(b))) ** 0.5


WHITE = rgb("#FFFFFF")


def colour_cases():
    """(theme, strength, kind, surface, text colour, surface colour) for every combination the app can show."""
    for theme, spec in THEMES.items():
        ink = rgb(spec["ink"])
        for kind, hex_ in spec["palette"].items():
            for strength in K.STRENGTHS:
                colour = mix(rgb(hex_), ink, 0.70) if strength == "low" else rgb(hex_)
                for surface, value in spec["surfaces"].items():
                    yield theme, strength, kind, surface, colour, rgb(value)


# --- one palette -----------------------------------------------------------------------------------------------

def test_the_palette_is_five_colours_and_the_dark_blocks_agree():
    assert set(LIGHT) == set(DARK) == set(K.KINDS)
    first, second = dark_palettes()
    assert first == second
    for name in SURFACES + ["--ink"]:
        assert APP_DARK[name] == APP_DARK_AUTO[name], name


def test_keywords_py_carries_the_same_palette():
    assert {k: "#" + v for k, v in K.COLOURS.items()} == LIGHT
    assert {k: "#" + v for k, v in K.COLOURS_DARK.items()} == DARK
    css = K.CSS
    base = rules(css)
    for kind in K.KINDS:
        assert re.search(r"color:(" + HEX + ")", base[f".kw-{kind}"]).group(1).upper() == LIGHT[kind]
    dark = dict(re.findall(r"\.kw-(\w)\{color:(" + HEX + r")\}", block(css, "@media (prefers-color-scheme:dark){")))
    assert {k: v.upper() for k, v in dark.items()} == DARK
    printed = dict(re.findall(r"\.kw-(\w)\{color:(" + HEX + r")\}", block(css, "@media print{")))
    assert {k: v.upper() for k, v in printed.items()} == LIGHT


def test_print_uses_the_light_palette_on_white():
    printed = dict(re.findall(r"\.kw-(\w)\{color:(" + HEX + r")\}", block(KW_CSS, "@media print{")))
    assert {k: v.upper() for k, v in printed.items()} == LIGHT
    for kind, hex_ in LIGHT.items():
        assert contrast(rgb(hex_), WHITE) >= 4.5, kind
    assert "--kw-mix:100%" in block(KW_CSS, "@media print{")  # 낮음 never fades a print


# --- contrast --------------------------------------------------------------------------------------------------

def test_every_kind_reads_on_every_surface_in_every_theme_and_strength():
    low = [(case[:4], round(contrast(case[4], case[5]), 2)) for case in colour_cases() if contrast(case[4], case[5]) < 4.5]
    assert not low
    for kind, hex_ in LIGHT.items():  # shared pages and exports sit on white
        assert contrast(rgb(hex_), WHITE) >= 4.5


def test_low_strength_is_the_colour_mixed_toward_the_text_colour():
    assert ":root[data-kw-strength=low]{--kw-mix:70%" in KW_CSS
    assert "color:color-mix(in srgb,var(--kw-c) var(--kw-mix),var(--kw-ink))" in KW_CSS
    assert "--kw-ink:var(--ink," in KW_CSS
    # mixing toward the ink only ever raises the contrast on these surfaces
    for theme, strength, kind, surface, colour, back in colour_cases():
        if strength == "low":
            assert contrast(colour, back) >= contrast(rgb(THEMES[theme]["palette"][kind]), back) - 1e-9


def simulated_contrast(vision):
    """(theme, strength, kind, surface) -> contrast of the simulated colour on the simulated surface."""
    return {case[:4]: contrast(simulate(case[4], vision), simulate(case[5], vision)) for case in colour_cases()}


@pytest.mark.parametrize("vision", sorted(MACHADO))
def test_colour_blind_readers_still_get_the_contrast(vision):
    # Simulated through the Machado matrices, every kind keeps 4.5:1 on every surface, theme and strength.
    found = simulated_contrast(vision)
    assert min(found.values()) >= 4.5, (vision, sorted((v, k) for k, v in found.items())[:3])


def minimum_delta_e():
    """The smallest simulated colour difference of each pair of kinds (information, not a rule)."""
    out = {}
    for theme, spec in THEMES.items():
        for vision in [None, *sorted(MACHADO)]:
            seen = {k: rgb(v) if vision is None else simulate(rgb(v), vision) for k, v in spec["palette"].items()}
            for a, b in itertools.combinations(K.KINDS, 2):
                out[(theme, vision or "normal", a + b)] = round(delta_e(seen[a], seen[b]), 1)
    return out


def test_the_hue_differences_are_reported():
    table = minimum_delta_e()
    assert len(table) == 2 * 4 * 10 and all(v > 0 for v in table.values())


# --- cues that are not colour ------------------------------------------------------------------------------------

def cues(css: str) -> dict:
    """kind -> (heavier weight, underline style, a warning tint, monospace) from the plain rules of a style sheet."""
    found = rules(css)
    out = {}
    for kind in K.KINDS:
        body = found.get(f".kw-{kind}", "")
        weight = re.search(r"font-weight:([^;]+)", body)
        line = re.search(r"text-decoration:underline (dotted|solid)", body)
        out[kind] = (bool(weight and weight.group(1).strip() not in ("400", "normal", "inherit")),
                     line.group(1) if line else None,
                     "background-color:" in body and "border-left" not in body,
                     "monospace" in body)
    return out


@pytest.mark.parametrize("css", [KW_CSS, K.CSS], ids=["keywords.css", "keywords.py"])
def test_every_kind_has_its_own_cue(css):
    found = cues(css)
    assert found == {"k": (True, None, False, False), "n": (False, "dotted", False, False),
                     "w": (True, None, True, False), "d": (True, "solid", False, False), "t": (False, None, False, True)}
    assert len(set(found.values())) == 5  # pairwise different, whatever the hues do


def test_low_strength_keeps_a_heavier_weight_and_high_makes_the_cues_heavier():
    assert ":root[data-kw-strength=low]{--kw-mix:70%;--kw-weight:500}" in KW_CSS
    assert ":root[data-kw-strength=high]{--kw-weight:700;--kw-line:2px}" in KW_CSS


@pytest.mark.parametrize("css", [KW_CSS, K.CSS], ids=["keywords.css", "keywords.py"])
def test_print_and_forced_colours_keep_the_cues(css):
    for opener in ("@media print{", "@media (forced-colors:active){"):
        body = block(css, opener)
        for removed in ("text-decoration:none", "content:none", "border:0", "border-left:0", "font-weight:", "font-family:", "font:"):
            assert removed not in body, (opener, removed)


SYSTEM_COLOURS = {"canvastext", "canvas", "linktext", "visitedtext", "activetext", "buttonface", "buttontext",
                  "buttonborder", "field", "fieldtext", "highlight", "highlighttext", "selecteditem", "selecteditemtext",
                  "mark", "marktext", "graytext", "accentcolor", "accentcolortext", "currentcolor", "auto", "inherit"}


@pytest.mark.parametrize("css", [KW_CSS, K.CSS], ids=["keywords.css", "keywords.py"])
def test_forced_colours_use_system_colours_only(css):
    body = block(css, "@media (forced-colors:active){")
    assert "#" not in body and "rgb" not in body and "color-mix" not in body and "var(" not in body
    values = re.findall(r"(?:^|[;{])\s*(?:color|background|background-color|text-decoration-color):([^;}]+)", body)
    assert values
    for value in values:
        assert value.strip().lower() in SYSTEM_COLOURS, value
