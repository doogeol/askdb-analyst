"""The dashboard page as shipped (P3, and design-dash-grid §5): no unsafe markup, the card registry, the grid keyboard words,
print, the free grid placed by custom properties, the handles, the narrow column."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "askdb" / "static"
FILES = ("board.js", "dashcards.js", "dashgrid.js", "dashlayout.js", "dashpick.js", "dashobj.js")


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
    grid, board = text("dashgrid.js"), text("board.js")
    for word in ("원래 자리와 크기로 되돌렸습니다", "Escape", "shiftKey", "맨 왼쪽입니다", "맨 오른쪽입니다", "맨 위입니다", "더 내릴 수 없습니다",
                 "카드를 ", "열 ", "행으로 옮겼습니다", "더 ${dir[0] + dir[1] < 0 ? \"줄일\" : \"늘릴\"} 수 없습니다", "너비 ${w}칸 · 높이 ${h}줄"):
        assert word in grid, word
    assert "카드를 집었습니다" not in grid and "aria-pressed" not in grid  # no pick-up step any more
    for word in ("실행 취소했습니다", "다시 실행했습니다", "되돌릴 것이 없습니다", "다시 실행할 것이 없습니다", "내용에 맞췄습니다 · 높이 ${last}줄",
                 "카드 ${count}장을 내용에 맞췄습니다", "이미 내용에 맞습니다", "순서대로 다시 배치했습니다", "종류별로 다시 배치했습니다",
                 "자동 정렬을 켰습니다. 빈 줄을 위로 채웁니다.", "자동 정렬을 껐습니다. 카드를 빈 곳에 둘 수 있습니다.",
                 "카드를 빈 자리에 넣었습니다. 저장하면 만들어집니다."):
        assert word in board, word
    assert "aria-roledescription" in board and "옮길 수 있는 카드" in board and 'aria-live": "polite"' in board
    assert "끌어서 옮기기 (또는 화살표, 크기는 Shift+화살표)" in board and "` 옮기기`" not in board
    assert "카드 머리를 끌어 옮기고, 가장자리나 모서리를 끌어 크기를 바꿉니다. 손잡이에서 화살표로 옮기고 Shift+화살표로 크기를 바꿉니다." in board
    for word in ("크기: 작게", "크기: 보통", "크기: 크게", "크기: 전체 폭", "내용에 맞추기", "자동 배치", "순서대로", "종류별로", "자동 정렬: 켜기", "자동 정렬: 끄기",
                 "실행 취소", "다시 실행", "카드 추가"):
        assert word in board, word
    for old in ("앞으로", "뒤로", "넓게", "좁게", "높게", "낮게"):
        assert f'label: "{old}"' not in board, old


def test_cards_are_placed_by_custom_properties_never_by_style_or_size_classes():
    grid, board = text("dashgrid.js"), text("board.js")
    for name in ("--gx", "--gy", "--gw", "--gh"):
        assert f'setProperty("{name}"' in grid, name
    assert 'setProperty("--dx"' in grid and 'setProperty("--dy"' in grid
    assert "card dc-card g " in board and "w${card.w}" not in board and "h${card.h}" not in board
    assert 'toggle("short"' in grid and 'toggle("low"' in grid
    for old in ("WIDTHS", "MAX_ROWS", "stepWidth", "nearestWidth", "clampH", "withOrder", "natural"):
        assert old not in grid, old
    assert "dashlayout.js" in grid and "dashlayout.js" in board


def test_eight_handles_with_their_cursors_and_a_ghost():
    css, board, grid = text("board.css"), text("board.js"), text("dashgrid.js")
    for where in ("n", "s", "e", "w", "ne", "nw", "se", "sw"):
        assert f".rz-{where}" in css, where
    assert '"n", "s", "e", "w", "ne", "nw", "se", "sw"' in board and "dc-rz rz-" in board and '"aria-hidden": "true"' in board
    assert "ns-resize" in css and "ew-resize" in css and "nesw-resize" in css and "nwse-resize" in css
    assert "(pointer:coarse)" in css and "touch-action:none" in css
    assert ".dc-ghost" in css and "dc-ghost g" in grid and ".dc-card.dragging" in css and "translate(var(--dx" in css
    assert ".dc-sizer" not in css and "dc-sizer" not in board and "drop-before" not in css


def test_the_free_grid_has_print_and_a_narrow_column():
    css = text("board.css")
    assert "grid-template-columns:repeat(12" in css and "grid-auto-rows:40px" in css and "--dc-free:1" in css
    assert ".dc-card.g{grid-column:var(--gx)/span var(--gw);grid-row:var(--gy)/span var(--gh)}" in css
    assert "@container (max-width:699px)" in css and "--dc-free:0" in css and "@container (max-width:759px)" not in css
    assert "@container (max-width:559px)" not in css
    narrow = css[css.index("@container (max-width:699px)"):]
    narrow = narrow[:narrow.index("\n}\n")]
    assert "grid-template-columns:minmax(0,1fr)" in narrow and ".dc-handle,.dc-rz,.dc-ghost{display:none}" in narrow
    assert ".dc-card.g{grid-column:auto;grid-row:auto}" in narrow
    assert "@media print" in css and ".dc-rz,.dc-ghost" in css and ".dc-card.measuring .dc-body" in css
    assert ".dc-card.short" in css and ".dc-card.h1" not in css and ".w12" not in css
    assert '--dc-free").trim() === "1"' in text("board.js")
    assert ".t-app.low" in text("dashapp.css") and ".t-app.h1" not in text("dashapp.css")


def test_save_sends_the_sha_and_keeps_a_draft():
    source = text("board.js")
    assert "sha: data.sha" in source and '"/draft"' in source and "changed" in source and "내 변경 다시 적용" in source
    assert "todo.then(done.made)" in source and "변경은 저장했지만 배치는 저장하지 못했습니다. 다시 배치해 보세요." in source
    assert "function commitOps" in source and "past.length > 100" in source and "forgetHistory" in source
    assert "export function open" in source and "export function close" in source and "export const dirty" in source
