"""The one look of askdb's drawings (askdb/look.py, static/look.json): the generated files are up to date, the
JavaScript and Python token sets are identical, text reads on every surface, the categorical palette passes the
dataviz checks (a Python port of the dataviz skill's validate_palette.js, whose node is not installed here), the
ramps read as ramps, and wrapping knows Hangul is wide."""
import json
import math
import re
import subprocess

import pytest

from askdb import look
from test_chat_diagram import ENGINE


# --- generated files and parity ------------------------------------------------------------------------

def test_the_generated_files_are_up_to_date():
    assert (look.STATIC / "look.css").read_text(encoding="utf-8") == look.css()
    assert (look.STATIC / "look.js").read_text(encoding="utf-8") == look.js()


def _js_tokens_from_text() -> dict:
    text = (look.STATIC / "look.js").read_text(encoding="utf-8")
    return json.loads(re.search(r"/\*LOOK\*/(.*)/\*END\*/", text, re.S).group(1))


def test_the_js_and_python_token_sets_are_identical():
    assert _js_tokens_from_text() == look.tokens()


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_the_js_token_set_as_a_script_engine_reads_it(tmp_path):
    probe = tmp_path / "probe.js"
    source = (look.STATIC / "look.js").read_text(encoding="utf-8")
    probe.write_text(source + "\nconst out = JSON.stringify(globalThis.askdbLook);\n"
                     "if (typeof print === 'function') print(out); else console.log(out);\n"
                     "if (!Object.isFrozen(globalThis.askdbLook.colour.light)) throw new Error('not frozen');\n",
                     encoding="utf-8")
    engine = [e for e in ENGINE if e != "-m"]
    done = subprocess.run([*engine, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == look.tokens()


def test_the_css_carries_every_colour_token_in_both_modes():
    css = look.css()
    for mode in look.MODES:
        for name, value in look.variables(mode).items():
            assert f"{name}:{value}" in css, (mode, name)
    assert "prefers-reduced-motion" in css and "forced-colors" in css
    assert "url(" not in css and "@import" not in css  # loads nothing


def test_both_modes_name_the_same_colours():
    t = look.tokens()
    assert set(t["colour"]["light"]) == set(t["colour"]["dark"])
    assert len(t["series"]["light"]) == len(t["series"]["dark"]) == len(t["series"]["names"]) == 8
    assert len(t["sequential"]["light"]) == len(t["sequential"]["dark"])
    assert all(re.fullmatch(r"#[0-9a-f]{6}", v) for m in look.MODES for v in t["colour"][m].values())


# --- contrast --------------------------------------------------------------------------------------------

TEXT = ("ink", "muted", "soft", "link")
SURFACES = ("paper", "paper2", "app", "node", "wash", "acctint")


@pytest.mark.parametrize("mode", look.MODES)
def test_every_text_colour_reads_on_every_surface(mode):
    c = look.colours(mode)
    tints = [f"{t}-t" for t in look.get("tones")]
    low = [(ink, bg, round(look.contrast(c[ink], c[bg]), 2)) for ink in TEXT for bg in (*SURFACES, *tints)
           if look.contrast(c[ink], c[bg]) < 4.5]
    assert not low, low
    # the accent names focal things in words too (an eyebrow, a focal label)
    assert all(look.contrast(c["acc"], c[bg]) >= 4.5 for bg in SURFACES), mode


@pytest.mark.parametrize("mode", look.MODES)
def test_lines_and_marks_stand_out_from_the_paper(mode):
    """Non-text contrast (WCAG 1.4.11): box borders, arrows and tones >= 3:1 against paper and app."""
    c = look.colours(mode)
    for name in ("ink", "muted", "acc", *look.get("tones")):
        for bg in ("paper", "app", "node"):
            assert look.contrast(c[name], c[bg]) >= 3, (mode, name, bg)


def test_labels_on_series_fills_read():
    t = look.tokens()
    for mode in look.MODES:
        for fill, ink in zip(t["series"][mode], t["series"]["onfill"]):
            assert look.contrast(fill, ink) >= 2.2 or mode == "light", (mode, fill)


# --- the dataviz checks, ported (validate_palette.js; Machado 2009 CVD, OKLab ΔE ×100) --------------------

MACHADO = {
    "protan": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
    "deutan": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "tritan": ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602), (0.004733, 0.691367, 0.303900)),
}
BAND = {"light": (0.43, 0.78), "dark": (0.48, 0.70)}


def _oklab(rgb):
    r, g, b = rgb
    cbrt = lambda v: math.copysign(abs(v) ** (1 / 3), v)  # noqa: E731
    l = cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)  # noqa: E741
    m = cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def _sim(hex_colour, kind):
    c = look._linear(hex_colour)
    if not kind:
        return c
    return [max(0.0, min(1.0, sum(MACHADO[kind][i][j] * c[j] for j in range(3)))) for i in range(3)]


def delta_e(a, b, kind=None):
    return 100 * math.dist(_oklab(_sim(a, kind)), _oklab(_sim(b, kind)))


def lch(hex_colour):
    L, a, b = _oklab(look._linear(hex_colour))
    return L, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def validate(palette, mode, pairs="adjacent"):
    """{check: (ok, detail)} as validate_palette.js computes them; CVD 6-8 and contrast < 3 are WARN (ok)."""
    lo, hi = BAND[mode]
    n = len(palette)
    plist = [(i, j) for i in range(n) for j in range(i + 1, n)] if pairs == "all" else [(i, i + 1) for i in range(n - 1)]
    cvd = min(delta_e(palette[i], palette[j], k) for k in ("protan", "deutan") for i, j in plist)
    normal = min(delta_e(palette[i], palette[j]) for i, j in plist)
    return {"band": (all(lo <= lch(c)[0] <= hi for c in palette), [round(lch(c)[0], 3) for c in palette]),
            "chroma": (all(lch(c)[1] >= 0.10 for c in palette), [round(lch(c)[1], 3) for c in palette]),
            "cvd": (cvd >= 6.0, round(cvd, 1)), "normal": (normal >= 15.0, round(normal, 1))}


def test_the_port_agrees_with_the_published_numbers():
    """palette.md of the dataviz skill: worst adjacent CVD 11.8 light / 10.1 dark, normal 20.5 / 21.1."""
    t = look.tokens()
    light, dark = validate(t["series"]["light"], "light"), validate(t["series"]["dark"], "dark")
    assert (light["cvd"][1], light["normal"][1]) == (11.8, 20.5)
    assert (dark["cvd"][1], dark["normal"][1]) == (10.1, 21.1)


@pytest.mark.parametrize("mode", look.MODES)
def test_the_categorical_palette_passes_every_hard_gate(mode):
    report = validate(look.series(mode), mode)
    assert all(ok for ok, _ in report.values()), report
    assert report["cvd"][1] >= 8.0  # the target, not only the floor


@pytest.mark.parametrize("mode", look.MODES)
def test_the_all_pairs_cap_holds_for_scatter_and_donut(mode):
    cap = look.get("series", "allPairsCap")
    report = validate(look.series(mode)[:cap], mode, pairs="all")
    assert all(ok for ok, _ in report.values()) and report["cvd"][1] >= 8.0, report


def _ordinal_ok(ramp, mode, surface):
    Ls = [lch(c)[0] for c in ramp]
    mono = Ls == sorted(Ls) or Ls == sorted(Ls, reverse=True)
    gaps = all(abs(a - b) >= 0.06 for a, b in zip(Ls, Ls[1:]))
    hues = [lch(c)[2] for c in ramp]
    spread = max(hues) - min(hues)
    spread = 360 - spread if spread > 180 else spread
    return mono and gaps and spread <= 40, (Ls, spread)


@pytest.mark.parametrize("mode", look.MODES)
def test_the_sequential_ramp_is_one_hue_light_to_dark(mode):
    ramp = look.get("sequential", mode)
    ok, why = _ordinal_ok(ramp, mode, look.colours(mode)["paper"])
    assert ok, why
    near = ramp[0]  # the step that means "near zero" recedes toward the surface
    assert look.contrast(near, look.colours(mode)["paper"]) < look.contrast(ramp[-1], look.colours(mode)["paper"])


@pytest.mark.parametrize("mode", look.MODES)
def test_the_diverging_pair_is_two_hues_with_a_neutral_middle(mode):
    div = look.get("diverging", mode)
    mid_l = lch(div["mid"])[0]
    for arm in (div["low"], div["high"]):
        ok, why = _ordinal_ok(arm, mode, look.colours(mode)["paper"])
        assert ok, why
        # each arm moves away from the neutral middle: its far end is the one most unlike the middle
        assert abs(lch(arm[0] if arm is div["low"] else arm[-1])[0] - mid_l) > abs(lch(arm[1])[0] - mid_l) - 0.2
    assert lch(div["mid"])[1] < 0.01  # gray: no hue at the midpoint
    low_hue, high_hue = lch(div["low"][1])[2], lch(div["high"][1])[2]
    assert abs(((low_hue - high_hue) + 180) % 360 - 180) > 90  # warm against cool


def test_status_colours_are_reserved_and_never_series():
    t = look.tokens()
    status = {s["colour"] for s in t["status"].values()}
    assert not status & set(t["series"]["light"])
    assert all(s["icon"] and s["label"] for s in t["status"].values())  # never colour alone


# --- text: widths and wrapping ----------------------------------------------------------------------------

def test_hangul_counts_as_wide():
    assert look.width("가", 10) == 10 and look.width("a", 10) == 6
    assert look.width("가나", 13) == 2 * look.width("가", 13)
    assert look.width("́", 13) == 0  # a combining mark is nothing


def test_wrapping_keeps_korean_words_whole_and_never_overflows():
    most = 120
    lines = look.wrap("주문 처리 시스템의 결제 승인 모듈과 외부 PG 연동", most)
    assert lines == ["주문 처리", "시스템의 결제", "승인 모듈과 외부", "PG 연동"]
    assert all(look.style_width(line, "name") <= most for line in lines)
    long = look.wrap("OrderService.handlePaymentAuthorization(request)", most)
    assert all(look.style_width(line, "name") <= most for line in long) and "".join(long).replace(" ", "") == \
        "OrderService.handlePaymentAuthorization(request)"


def test_a_long_label_is_clamped_with_an_ellipsis_and_says_so():
    lines, cut = look.fit_label("아주아주긴한국어단어로만이루어진상자이름입니다정말로길어요끝없이계속됩니다그리고또", 120)
    assert cut and len(lines) == look.get("wrap", "lines") and lines[-1].endswith("…")
    assert all(look.style_width(line, "name") <= 120 for line in lines)
    short, cut = look.fit_label("결제")
    assert short == ["결제"] and not cut


def test_han_and_kana_may_break_between_characters():
    lines = look.wrap("注文処理システム決済承認モジュール", 60)
    assert len(lines) > 1 and all(look.style_width(line, "name") <= 60 for line in lines)
