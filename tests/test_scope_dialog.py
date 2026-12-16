"""The 질문 범위 dialog: the rules of its layout are in tabs.css and it is opened with its own class (static checks)."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
CSS = (STATIC / "tabs.css").read_text(encoding="utf-8")
ASK = (STATIC / "ask.js").read_text(encoding="utf-8")


def rule(selector):
    found = re.findall(re.escape(selector) + r"\{([^}]*)\}", CSS)
    assert found, selector
    return ";".join(found)


def test_the_dialog_has_its_own_class_and_the_wide_width():
    assert 'cls: "scope-dlg"' in ASK and "wide: true" in ASK


def test_the_list_is_the_one_scroller_and_does_not_chain():
    assert "overscroll-behavior:contain" in rule(".scope-list")
    body = rule("#dlg.scope-dlg .dlg-body")
    assert "overflow:hidden" in body
    lst = rule("#dlg.scope-dlg .scope-list")
    assert "flex:1 1 auto" in lst and "max-height:none" in lst and "min-height:calc(3 * var(--row))" in lst
    # the old cap (46vh) stays only for the same list in other places (the wiki's pick), never in the dialog
    assert "min(46vh,360px)" in rule(".scope-list")


def test_the_all_row_is_sticky_and_rows_are_44px_on_touch():
    assert "position:sticky" in rule("#dlg.scope-dlg .scope-list>.check:first-child")
    assert "@media (pointer:coarse),(max-width:600px){#dlg.scope-dlg .scope-list .check" in CSS
    assert "min-height:44px" in CSS


def test_names_are_clamped_and_have_a_tooltip():
    assert "-webkit-line-clamp:2" in rule("#dlg.scope-dlg .scope-list .check>span")
    assert 'title: name' in (STATIC / "ui.js").read_text(encoding="utf-8")


def test_count_in_the_footer_and_keys():
    assert "scope-count" in ASK and "선택 ${ids.length}개" in ASK
    assert 'e.key === "Enter"' in ASK and "ArrowDown" in ASK and "requestSubmit" in ASK


def test_other_pickers_are_not_squeezed():
    assert "flex:0 0 auto" in rule("#dlg .dlg-body>:is(.ex-picker,.cat-picker)")


def test_no_inline_style_for_the_dialog():
    assert ".style." not in ASK[ASK.index("async function scopeDialog"):ASK.index("function download")]
