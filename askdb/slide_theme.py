"""The design system of the PowerPoint export: page, grid, type scale, palettes and the slide layouts.

Everything comes from askdb/static/look.json (the one look of the app's drawings) so a deck, the app's charts and
diagrams share colours. Two templates: 밝은 테마 (light, the default) and 어두운 테마 (dark).

Page 13.333 x 7.5 in (16:9), margins 0.6 in, a 12-column grid with 0.25 in gutters. Title 30 pt (28 when long, two
lines at most), body 18 pt (16 at least), captions and table text 11-14 pt, footer 10 pt. One accent colour, used
sparingly: the short rule under a title, a callout's bar, a KPI's delta; charts take the categorical series.

LAYOUTS are the slide layouts of the file's master (real python-pptx layouts with placeholders, so a person can
restyle the deck in PowerPoint). Each is a dict: label (the Korean name shown in PowerPoint's layout menu), type (the
OOXML layout type) and placeholders: (kind, idx, x, y, w, h) with kind title | ctrTitle | subTitle | body | tbl |
chart | pic, boxes in inches. Every layout also has the footer (ftr) and slide number (sldNum) of the master.
"""
from __future__ import annotations

from . import look

PAGE_W, PAGE_H = 13.333, 7.5
EMU_W, EMU_H = 12192000, 6858000
MARGIN = 0.6
GUTTER = 0.25
COLUMNS = 12
CONTENT_W = PAGE_W - 2 * MARGIN                 # 12.133
COLUMN_W = (CONTENT_W - GUTTER * (COLUMNS - 1)) / COLUMNS

# Vertical rhythm of a content slide.
TITLE_Y, TITLE_H = 0.42, 1.0                    # two lines of 28 pt fit
RULE_Y, RULE_W, RULE_H = 1.5, 0.9, 0.05         # the short accent rule under the title
BODY_Y = 1.75
FOOT_Y, FOOT_H = 6.98, 0.32
BODY_H = FOOT_Y - 0.18 - BODY_Y                 # 5.05: what a body may fill
CANVAS = (0.45, 1.62, PAGE_W - 0.9, FOOT_Y - 0.12 - 1.62)   # the full-bleed area of a diagram slide

FONT_LATIN = "Malgun Gothic"
FONT_EA = "맑은 고딕"                            # East Asian face: set on every run (a:ea) so Hangul never falls back
FONT_CS = "Malgun Gothic"
FONT_MONO = "Consolas"
FALLBACK_NOTE = "맑은 고딕(Malgun Gothic)이 없는 Mac 에서는 PowerPoint 가 Apple SD Gothic Neo 로 바꿔 보여 줍니다."

SIZE = {"cover": 36, "cover_min": 28, "section": 34, "title": 30, "title_min": 28, "body": 18, "body_min": 16,
        "sub": 16, "small": 14, "caption": 12, "foot": 10, "table": 14, "table_min": 11, "code": 14, "code_min": 12,
        "kpi": 40, "kpi_min": 24, "kpi_label": 14, "quote": 28, "diagram_min": 10, "label_min": 10}
MIN_BODY_PT, MIN_NOTE_PT = 12, 10

TEMPLATES = {"light": "밝은 테마", "dark": "어두운 테마"}


def _hex(value: str) -> str:
    return value.lstrip("#").upper()


def palette(template: str = "light") -> dict[str, str]:
    """Colour roles of a template, 'RRGGBB'. Every text/fill pair the writer uses meets 4.5:1 (tests check)."""
    mode = "dark" if template == "dark" else "light"
    c = {k: _hex(v) for k, v in look.colours(mode).items()}
    series = [_hex(v) for v in look.series(mode)]
    if mode == "light":
        extra = {"head_fill": c["ink"], "head_ink": "FFFFFF", "zebra": "F6F6F4", "good": "0F6B4F", "bad": "B42318",
                 "warn_bar": c["acc"], "tip_bar": c["focus"], "note_bar": c["link"], "code_fill": "F5F5F3",
                 "card": c["paper2"], "label_fill": "FFFFFF"}
    else:
        extra = {"head_fill": "2C3038", "head_ink": c["ink"], "zebra": "1C1F23", "good": "5CD6AE", "bad": "FF9B8F",
                 "warn_bar": c["acc"], "tip_bar": c["focus"], "note_bar": c["link"], "code_fill": "1E2126",
                 "card": c["paper2"], "label_fill": c["paper"]}
    out = {"paper": c["paper"], "paper2": c["paper2"], "ink": c["ink"], "muted": c["muted"], "soft": c["soft"],
           "rule": c["rule"], "rule2": c["rule2"], "grid": c["grid"], "axis": c["axis"], "accent": c["acc"],
           "acctint": c["acctint"], "link": c["link"], "focus": c["focus"], "node": c["node"], "onfill": c["onfill"],
           **extra}
    for i, colour in enumerate(series):
        out[f"s{i + 1}"] = colour
    out["mode"] = mode   # not a colour: which look.json mode the diagrams take
    return out


def series(template: str = "light") -> list[str]:
    p = palette(template)
    return [p[f"s{i}"] for i in range(1, 9)]


def diagram_colours(template: str = "light") -> dict[str, str]:
    """look.json colours of the template's mode, 'RRGGBB', for the diagrams' roles and tones."""
    return {k: _hex(v) for k, v in look.colours("dark" if template == "dark" else "light").items()}


def theme_colours(template: str = "light") -> dict[str, str]:
    """The theme XML's colour scheme. Dark keeps dark-on-light names (dk1 is the dark paper) and the master maps
    bg1 to dk1, so a person's own text in PowerPoint is light on dark."""
    p = palette(template)
    s = series(template)
    if template == "dark":
        base = {"dk1": p["paper"], "lt1": p["ink"], "dk2": p["paper2"], "lt2": p["muted"]}
    else:
        base = {"dk1": p["ink"], "lt1": p["paper"], "dk2": p["muted"], "lt2": p["paper2"]}
    return {**base, "accent1": s[0], "accent2": s[1], "accent3": s[2], "accent4": s[3], "accent5": s[4],
            "accent6": s[5], "hlink": p["link"], "folHlink": p["muted"]}


# --- layouts ----------------------------------------------------------------------------------------------------

_TITLE = ("title", 0, MARGIN, TITLE_Y, CONTENT_W, TITLE_H)
_BODY = ("body", 1, MARGIN, BODY_Y, CONTENT_W, BODY_H)
_HALF = (CONTENT_W - GUTTER * 2) / 2

LAYOUTS: dict[str, dict] = {
    "title": {"label": "제목", "type": "title", "placeholders": [
        ("ctrTitle", 0, MARGIN, 2.2, CONTENT_W, 1.75), ("subTitle", 1, MARGIN, 4.2, CONTENT_W, 0.9)]},
    "section": {"label": "구역 제목", "type": "secHead", "placeholders": [
        ("title", 0, MARGIN, 2.75, CONTENT_W, 1.3), ("body", 1, MARGIN, 4.2, CONTENT_W, 0.8)]},
    "content": {"label": "제목 및 내용", "type": "obj", "placeholders": [_TITLE, _BODY]},
    "two_column": {"label": "두 단", "type": "twoObj", "placeholders": [
        _TITLE, ("body", 1, MARGIN, BODY_Y, _HALF, BODY_H),
        ("body", 2, MARGIN + _HALF + GUTTER * 2, BODY_Y, _HALF, BODY_H)]},
    "table": {"label": "제목 및 표", "type": "tbl", "placeholders": [
        _TITLE, ("tbl", 13, MARGIN, BODY_Y, CONTENT_W, BODY_H - 0.45),
        ("body", 14, MARGIN, BODY_Y + BODY_H - 0.38, CONTENT_W, 0.38)]},
    "chart": {"label": "제목 및 차트", "type": "chart", "placeholders": [
        _TITLE, ("chart", 13, MARGIN, BODY_Y, CONTENT_W, BODY_H - 0.45),
        ("body", 14, MARGIN, BODY_Y + BODY_H - 0.38, CONTENT_W, 0.38)]},
    "diagram": {"label": "제목 및 다이어그램(전체 캔버스)", "type": "cust", "placeholders": [_TITLE]},
    "kpi": {"label": "핵심 지표(KPI)", "type": "cust", "placeholders": [
        _TITLE, ("body", 1, MARGIN, BODY_Y + BODY_H - 1.2, CONTENT_W, 1.2)]},
    "quote": {"label": "인용·강조", "type": "cust", "placeholders": [
        ("body", 1, MARGIN + 1.0, 2.0, CONTENT_W - 2.0, 2.8), ("body", 2, MARGIN + 1.0, 5.0, CONTENT_W - 2.0, 0.6)]},
    "image": {"label": "그림 및 설명", "type": "picTx", "placeholders": [
        _TITLE, ("pic", 13, MARGIN, BODY_Y, CONTENT_W, BODY_H - 0.5),
        ("body", 14, MARGIN, BODY_Y + BODY_H - 0.42, CONTENT_W, 0.42)]},
    "appendix": {"label": "부록·출처", "type": "obj", "placeholders": [
        _TITLE, ("body", 1, MARGIN, BODY_Y, CONTENT_W, BODY_H)]},
}
FOOTER = {"ftr": (MARGIN, FOOT_Y, 9.6, FOOT_H), "sldNum": (PAGE_W - MARGIN - 1.2, FOOT_Y, 1.2, FOOT_H)}


def placeholder(layout: str, kind: str, idx: int | None = None) -> tuple[float, float, float, float]:
    """(x, y, w, h) of a layout's placeholder."""
    for k, i, x, y, w, h in LAYOUTS[layout]["placeholders"]:
        if k == kind and (idx is None or i == idx):
            return x, y, w, h
    raise KeyError(f"{layout} has no {kind} {idx}")
