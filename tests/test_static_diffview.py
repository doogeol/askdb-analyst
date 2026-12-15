"""The diff views as shipped: no unsafe markup, the 나란히 default, the big window, the labels."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "askdb" / "static"


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_no_unsafe_markup_in_the_diff_views():
    for name in ("diff.js", "gitview.js"):
        source = text(name)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(", source), name
        assert not re.search(r"""setAttribute\(\s*["']style|style\s*:\s*["'{]""", source), name
    assert "style=" not in text("diff.css")


def test_side_by_side_is_the_default_and_remembered():
    source = text("diff.js")
    assert re.search(r'pref\?\.\("diffMode"\) === "unified" \? "unified" : "split"', source)
    assert 'setPref?.("diffMode"' in source and "localStorage" not in source
    assert "wanted = \"unified\"" not in source and "splitBlocks" not in source
    assert "좁은 화면에서는 한 줄로" in source  # the narrow fallback is explained


def test_big_window_keys_and_bounds():
    source = text("diff.js")
    assert "export function openBig" in source and "BIG_CHUNK" in source
    assert 'e.code === "KeyJ"' in source and 'e.code === "KeyK"' in source
    assert "ArrowDown" in source and "cls: \"dv-big\"" in source
    css = text("diff.css")
    assert "dialog#dlg.dv-big" in css and "100dvh" in css


def test_results_are_kept_across_clicks():
    source = text("diff.js")
    assert "export function patchOf" in source and "KEEP_FETCHED" in source and "KEEP_VIEWS" in source
    assert "requestIdleCallback" in source  # the neighbours are fetched while idle


def test_state_is_said_in_words_signs_and_tint():
    source, css = text("diff.js"), text("diff.css")
    for word in ("추가됨", "삭제됨", "수정됨", "이름 바뀜", "바뀐 것 없음", "없음 · 새 파일", "없음 · 삭제된 파일", "+ 추가", "− 삭제"):
        assert word in source, word
    assert 'SIGN = { "+": "+", "-": "−"' in source
    assert ".dv-line.add{box-shadow" in css and ".dv-banner.add" in css
    assert "변경 표시 없음" in text("gitview.js")


def test_a_diff_takes_the_whole_chat_width():
    chat = text("chat.css")
    assert "100cqw" in chat and ".diffblock" in chat
    assert ".diffblock" not in re.search(r'const WIDE = "([^"]*)"', text("ask.js"))[1]


def test_syntax_colour_covers_the_usual_languages():
    source = text("code.js")
    for name in ("csharp", "toml", "ini", "bat", "dockerfile", "kotlin", "rust", "go", "sql", "powershell"):
        assert re.search(rf"\b{name}\b", source), name
