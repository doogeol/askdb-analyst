"""The dock's files, read as text (docs/design-dock.md §7 and §9)."""
import re

from askdb import account
from test_static import static_files

FILES = ("dock.js", "dock.css", "dockmodel.js")

# §9, in the order of the design. "화면 {n}" style lines are written as dock.js builds them.
STRINGS = [
    "오른쪽으로 나누기", "아래로 나누기", "다른 화면으로 옮기기", "다른 탭 닫기", "탭 닫기",
    "화면 메뉴", "화면 크게 보기", "원래 크기로", "화면 크기 똑같이", "화면 닫기", "배치", "1분할", "2분할", "3분할", "격자", "화면으로 이동",
    "(Alt+Shift+",
    "옆에 열기", "편집", "새로 고침", "읽기 전용으로 보는 중입니다. 편집은 한 번에 한 노트에서 합니다.", "노트를 찾을 수 없습니다",
    "왼쪽에 나누기", "오른쪽에 나누기", "위에 나누기", "아래에 나누기", "이 화면으로 옮기기", "여기에 열기",
    "화면은 6개까지 나눌 수 있습니다. 하나를 닫고 다시 나누세요.", "노트 탭은 8개까지 열 수 있습니다. 하나를 닫고 다시 여세요.",
    "창이 좁아 더 나눌 수 없습니다", "탭이 하나뿐인 화면은 나눌 수 없습니다", "창을 넓히면 나눈 화면이 다시 보입니다",
    "탭을 20개까지 열 수 있습니다. 하나를 닫고 다시 여세요.",
    "`화면 ${n} / ${total}`", "화면 크기 조절", "화면을 오른쪽으로 나눴습니다", "화면을 아래로 나눴습니다", "`탭을 화면 ${n}에 놓았습니다`",
    "`화면 ${n}`", "화면을 크게 봅니다", "원래 크기로 돌아왔습니다", "화면을 닫았습니다",
    "Ctrl+\\\\", "Alt+Shift+1…6", "Alt+Shift+M", "Alt+W", "Alt+, / Alt+.", "이전 탭 / 다음 탭", "Ctrl+W, Ctrl+Tab, Ctrl+1…6 은 앱 창에서만 동작합니다",
]


def test_no_banned_word():
    read = static_files()
    for name in FILES:
        assert "회사" not in read[name], name


def test_the_strings_of_the_design_are_there():
    text = static_files()["dock.js"]
    assert [s for s in STRINGS if s not in text] == []


def test_the_model_needs_nothing_from_the_page():
    model = static_files()["dockmodel.js"]
    assert not re.search(r"^\s*import\b", model, re.M)
    for word in (r"\bdocument\b", r"\bwindow\b", r"\bDate\b", r"Math\.random"):
        assert not re.search(word, model), word


def test_no_markup_and_no_style_but_the_placement_properties():
    read = static_files()
    for name in ("dock.js", "dock.css"):
        assert "innerHTML" not in read[name] and not re.search(r"\bstyle=", read[name]), name
    text = read["dock.js"]
    assert 'setAttribute("style"' not in text
    for found in re.finditer(r"\.style\b", text):
        rest = text[found.end():found.end() + 40]
        assert rest.startswith(".setProperty(`--dk-") or rest.startswith(".removeProperty(`--dk-"), rest


def test_the_page_links_the_sheet_and_the_strip_has_its_class():
    read = static_files()
    assert 'href="/static/dock.css"' in read["index.html"]
    assert '<div id="tabstrip" class="tabstrip"></div>' in read["index.html"]
    assert not re.search(r"#tabstrip", read["tabs.css"] + read["app.css"])


def test_the_server_keeps_a_dock_preference():
    value = {"v": 1, "f": 1, "m": -1, "r": ["r", [500, 500], [["c0000000001"], 0], [["n:topics/환불"], 0]]}
    kept = account.check_ui({"askdb.ui": {"dock": {"p1": value}}})
    assert kept["askdb.ui"]["dock"]["p1"] == value
