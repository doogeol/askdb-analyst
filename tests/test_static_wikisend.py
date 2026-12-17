"""위키에 보내기 saves at once: one shared module (wikisend.js) used by ask.js and research.js, and the
saved state is set only after the server replied."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"


def text(name):
    return (STATIC / name).read_text(encoding="utf-8")


def test_module_is_shared_by_ask_and_research():
    assert (STATIC / "wikisend.js").exists()
    for name in ("ask.js", "research.js"):
        assert re.search(r'import \* as wikisend from "\./wikisend\.js";', text(name)), name
        assert "wikisend.init(" in text(name), name


def test_no_markup_strings_or_inline_styles():
    js = text("wikisend.js")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "style:", ".style.", "setAttribute(\"style\""):
        assert banned not in js, banned


def test_state_is_set_only_after_the_reply():
    js = text("wikisend.js")
    body = js[js.index("export async function send("):js.index("// Saved: opens the note.")]
    wait = body.index("await app.api(")
    assert body.index("settled(entry, made)") > wait
    assert body.count("entry.wiki_sent =") == 1 or body.index("entry.wiki_sent =") > wait
    # nothing marks the entry before the request
    assert "wiki_sent" not in body[:wait]
    settle = js[js.index("function settled("):js.index("// url: the route")]
    assert "entry.wiki_sent = {" in settle
    assert "위키에 저장했습니다 · " in body and "이미 위키에 저장한 답입니다" in body
    assert "뒷부분" in body and "다시 시도" in body
    assert "inflight.has(entry.id)" in body and "inflight.delete(entry.id)" in body


def test_state_words_and_menu():
    js = text("wikisend.js")
    assert '"위키에 저장됨 · 열기"' in js and '"위키 저장 실패 · 다시 시도"' in js
    for words in ("위키에서 열기", "다시 저장 (새 노트)", "위키에 보내기 (폴더 고르기)…"):
        assert words in js, words
    assert 'app.go("wiki", app.state.id, { rest: String(path).split("/") })' in js
    assert "app.wikiChanged" in js
    assert "회사" not in js


def test_callers_no_longer_make_proposals():
    research = text("research.js")
    assert "위키 문서 제안" not in research
    assert "-rs-wiki`" in research
    assert "/wiki`" in research and "wikisend.button(" in research
    ask = text("ask.js")
    assert "async function sendToWiki" not in ask and "wikisend.menuItems(" in ask
    assert "auto_research" in research and "딥리서치가 끝나면 위키에 자동 저장" in research
