"""Hostile words are words: escaped, the SVG stays safe and in the share allow-list, the words stay readable."""
from __future__ import annotations

import pytest

from askdb import svg, wave_svg as w

from wave_util import allowed, draw, texts

HOSTILE = [
    "<script>alert(1)</script>", '" onload="alert(1)', "javascript:alert(1)", "data:text/html,<b>x</b>",
    "&#x3c;script&#x3e;", "</svg><svg onload=alert(1)>", "@import url(x)", "a\\b\\u0041", "x\x00y\x1fz\x7f", "on" + "click=1",
    "<img src=x onerror=alert(1)>", "url(http://x/)", "A" * 5000,
]


def readable(out: str) -> str:
    return out.replace("​", "")


@pytest.mark.parametrize("bad", HOSTILE)
def test_title_names_labels_edges_notes(bad):
    safe_bad = bad.replace("\n", " ")
    source = (f"제목: {safe_bad}\n"
              f'"{safe_bad.replace(chr(34), "")}": 0.1. node=a.\n'
              f"d: =.=. node=.b | {safe_bad.replace(',', ' ')}\n"
              f"edge: a~>b {safe_bad}\nmarker: 1 {safe_bad}\nspan: 0-2 {safe_bad}\nnote: {safe_bad}\nhead: {safe_bad}\nfoot: {safe_bad}")
    s, out = draw(source)
    assert svg.safe(out), bad
    assert allowed(out) == []
    assert "<script" not in out and "<img" not in out
    assert out.count("<svg") == 1 and out.count("</svg>") == 1
    flat = readable(out)
    assert "<script>" not in flat and "</svg><svg" not in flat
    for ch in "\x00\x1f\x7f":
        assert ch not in out


@pytest.mark.parametrize("bad", HOSTILE[:8])
def test_the_words_stay_readable(bad):
    s, out = draw(f"제목: {bad}\na: 01")
    said = " ".join(texts(out))
    probe = bad.replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("&#", "&amp;#")
    assert probe[:6] in said or bad[:6].replace("\\", "⧵") in said or bad[:6] in said


def test_json_strings_are_escaped_too():
    source = '{signal:[{name:"<b onclick=1>",wave:"01",data:["javascript:1"]},{name:"d",wave:"=.",data:["</svg>"]}],head:{text:"@import x"}}'
    s, out = draw(source)
    assert svg.safe(out) and allowed(out) == [] and "<b onclick" not in out and "<b " not in out


def test_5000_char_strings_are_cut_not_spilled():
    s, out = draw("제목: " + "가" * 5000 + "\n" + "n" * 5000 + ": 0.1 | " + "L" * 5000 + "\nnote: " + "N" * 5000)
    assert svg.safe(out) and len(out) < 30_000


def test_hostile_wave_characters_become_x():
    m = w.parse("a: 0<script>1")
    assert set(w.lanes_of(m.items)[0].wave) <= set(w.VALID)


def test_the_page_html_escapes_the_source_and_the_error():
    html, ok = w.figure_html("<script>alert(1)</script>\n제목: <b>", 1)
    assert "<script>" not in html and "&lt;script&gt;" in html
    html, ok = w.figure_html("a: 01\ntitle: <img src=x onerror=1>", 2)
    assert "<img" not in html and ok and 'download="wave-2.svg"' in html and 'download="wave-2.json"' in html
