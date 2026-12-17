"""The web deck viewer (static/slides.js) knows every slide kind and block type of the deck model (slides.py),
draws deck data only as text nodes, and writes KPI numbers as slide_plan.kpi_value does. No JS engine here:
the checks read the source."""
import inspect
import re

import pytest

from askdb import slide_plan, web

JS = (web.STATIC / "slides.js").read_text(encoding="utf-8")
CSS = (web.STATIC / "chat.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("block", ["bullets", "para", "note", "quote", "code", "table", "chart", "diagram", "image",
                                   "kpi", "callout", "app"])
def test_every_block_type_has_a_case(block):
    assert f'case "{block}":' in JS


@pytest.mark.parametrize("kind", ["title", "section", "quote", "two_column", "summary", "appendix"])
def test_slide_kinds_are_drawn(kind):
    assert f'"{kind}"' in JS or f"{kind}:" in JS


def test_lead_and_new_fields_are_shown():
    assert "slide.lead &&" in JS and ".slide-lead{" in CSS
    assert "block.more > 0" in JS and "줄은 부록과 노트에" in JS            # code cut short
    assert "summary &&" in JS and "String(summary)" in JS                    # table summary and note
    assert "block.caption &&" in JS and "block.alt" in JS                    # diagram caption and alt
    assert "AI가 만든 앱" in JS and "움직이는 앱은 askdb에서 답변을 열어 실행하세요." in JS
    for cls in (".slide-kpi{", ".kpi-delta.good{", ".kpi-delta.bad{", ".slide-callout.warn{", ".slide-callout.tip{",
                ".slide-app{", ".slide-quote-text{", ".slide-section>.slide-title{", ".slide-cols{"):
        assert cls in CSS, cls


def test_no_markup_from_deck_data():
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "DOMParser", "createContextualFragment", "srcdoc"):
        assert banned not in JS, banned
    # an app block is a card of its title and words: its HTML is never put in the page
    start = JS.index("function appNode")
    app = JS[start:JS.index("\n}\n", start)]
    assert "block.html" not in app and "<" not in app.replace("=>", "")
    # an SVG picture is an <img> of a data: address, never inline markup
    image = JS[JS.index("function svgImageNode"):JS.index("function diagramNode")]
    assert 'h("img", { src, alt })' in image and "slide-missing" in image
    assert "data:image/svg+xml;base64," in JS and "btoa(binary)" in JS and "catch" in JS[JS.index("function svgSource"):]


CASES = [
    ((1234567890, "원"), "12.3억원"),
    ((48213, ""), "4.8만"),
    ((2.4, "%"), "2.4%"),
    ((12500, ""), "1.2만"),            # an exact tie rounds half to even
    ((3e12, "원"), "3조원"),
    ((1234, "건"), "1,234건"),
    ((98.5, ""), "98.5"),
    ((-52000, "명"), "-5.2만명"),
    ((1500000, "USD"), "1,500,000 USD"),   # a long unit takes a space and no Korean unit
    ((7, "$"), "7$"),
    (("N/A", "원"), "N/A원"),
    ((0.125, ""), "0.12"),
]


@pytest.mark.parametrize("given,want", CASES)
def test_kpi_value(given, want):
    assert slide_plan.kpi_value(*given) == want


def test_js_port_has_the_same_tables():
    py = inspect.getsource(slide_plan.kpi_value)
    assert '((1e12, "조"), (1e8, "억"), (1e4, "만"))' in py
    assert 'const KPI_UNITS = [[1e12, "조"], [1e8, "억"], [1e4, "만"]];' in JS
    scaled = re.search(r'unit in (\("원"[^)]*\)) *:', py)[1]
    stick = re.search(r'unit in (\("원", "%"[^)]*\))', py)[1]
    js_list = lambda name: re.search(rf"const {name} = \[([^\]]*)\];", JS)[1]
    assert scaled.strip("()").replace(" ", "") == js_list("KPI_SCALED").replace(" ", "")
    assert stick.strip("()").replace(" ", "") == js_list("KPI_STICK").replace(" ", "")
    assert "export function kpiValue(value, unit" in JS and "kpiValue(item.value" in JS
    assert "fixed(value / size, 1)" in JS and "fixed(value, 2)" in JS and "% 2" in JS   # .1f / .2f, half to even
