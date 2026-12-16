"""The dashboard page as shipped (P3): no unsafe markup, the card registry, the grid keyboard words, print, sizes by class."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "askdb" / "static"
FILES = ("board.js", "dashcards.js", "dashgrid.js", "dashpick.js", "dashobj.js")


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_no_unsafe_markup_and_no_inline_style():
    for name in FILES:
        source = text(name)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc|\.cssText", source), name
        assert not re.search(r"""setAttribute\(\s*["']style|style\s*:\s*["'{]""", source), name
    assert "style=" not in text("board.css")


def test_the_page_never_names_sql_of_a_card():
    for name in FILES:
        assert not re.search(r"card\.sql|\bsql:\s*card", text(name)), name
    assert '"/refresh"' in text("board.js") and "force" in text("board.js")


def test_every_card_type_of_the_contract_is_drawn():
    source = text("dashcards.js")
    for kind in ("query", "text", "link", "image", "wiki", "diagram", "app", "slot", "snap", "svg"):
        assert f'register("{kind}"' in source, kind
    assert "이 버전에서 볼 수 없는 카드입니다" in source and "앱 실행은 곧 지원됩니다" in source
    assert "원본 보기" in source and "diagramNode" in source


def test_the_grid_keyboard_and_its_announcements():
    source = text("dashgrid.js")
    for word in ("번째로 옮겼습니다", "카드를 집었습니다", "원래 자리와 크기로 되돌렸습니다", "Escape", "shiftKey"):
        assert word in source, word
    assert "aria-roledescription" in text("board.js") and "옮길 수 있는 카드" in text("board.js")
    assert 'aria-live": "polite"' in text("board.js")


def test_sizes_are_classes_and_the_page_has_print_and_phone_rules():
    css = text("board.css")
    assert "grid-template-columns:repeat(12" in css and ".dc-card.w12{grid-column:span 12}" in css and ".dc-card.h6{grid-row:span 6}" in css
    assert "@media print" in css and "@container (max-width:559px)" in css
    assert "dc-handle,.dc-sizer{display:none}" in css  # a phone has the menu only


def test_save_sends_the_sha_and_keeps_a_draft():
    source = text("board.js")
    assert "sha: data.sha" in source and '"/draft"' in source and "changed" in source and "내 변경 다시 적용" in source
    assert "export function open" in source and "export function close" in source and "export const dirty" in source
