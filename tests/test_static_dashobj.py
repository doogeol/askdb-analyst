"""Pinning the objects of an answer (P3b), page side: no unsafe markup, a pin button for every kind of object, the
sandboxed drawing, the picker's words, and the key function (run in JavaScriptCore when this machine has it)."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "askdb" / "static"
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


from askdb.dash_objects import fnv  # the server's function: the page must give the same keys


def test_no_unsafe_markup_and_no_inline_style():
    for name in ("dashobj.js", "dashcards.js", "show.js"):
        source = text(name)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc|\.cssText", source), name
        assert not re.search(r"""setAttribute\(\s*["']style|\bstyle\s*:""", source), name
    assert "회사" not in text("dashobj.js") and "회사" not in text("dashcards.js")


def test_every_kind_of_object_has_a_pin_button_with_words():
    source = text("dashobj.js")
    for words in ("표를 대시보드에 고정", "차트를 대시보드에 고정", "숫자를 대시보드에 고정", "다이어그램을 대시보드에 고정",
                  "코드를 대시보드에 고정", "그림을 대시보드에 고정", "웹 앱을 대시보드에 고정", "답 전체를 대시보드에 고정"):
        assert words in source, words
    assert 'iconButton("pin"' in source and '"data-tip"' in source and '"aria-label"' in source and '"data-key"' in source
    ask, show = text("ask.js"), text("show.js")
    for kind in ('{ kind: "code", text }', '{ kind: "diagram", text: code }', '{ kind: "svg", n: index }', '{ kind: "html", n: index }',
                 '{ kind: "mdtable", n: tables++ }', '{ kind: "chart" }', '{ kind: "number" }', '{ kind: "table" }'):
        assert kind in ask, kind
    assert "markImage(entry, item" in show and 'kind: "image"' in source and 'kind: "answer"' in text("board.js")
    assert "board.pin(cid, entry)" in ask  # the foot button of the whole answer


def test_the_drawing_of_a_card_is_a_sandboxed_frame_without_permissions():
    source = text("dashcards.js")
    frame = source[source.index('h("iframe"'):]
    frame = frame[:frame.index("}),")]
    assert 'sandbox: ""' in frame and "allow-" not in source and 'referrerpolicy: "no-referrer"' in frame
    assert "/cards/${card.id}/svg" in frame and 'loading: "lazy"' in frame


def test_the_picker_words():
    source = text("dashobj.js")
    for words in ("새 대시보드 만들기", "폴더", "(맨 위)", "지금 결과도 카드에 저장", "최대", "200행", "민감한 열은 가림", "needs_keep",
                  "이미 고정한 카드 바꾸기", "새 카드로 하나 더 추가", "여러 개 고르기", "개 고름", "Escape", "aria-live",
                  "고정됨", "대시보드 보기", "비우면 내용으로 정합니다", "대시보드에 고정했습니다", "/dash/pinned?chat=", "/dash/assets"):
        assert words in source, words
    assert "replace: pin.card" in source and "template: \"blank\"" in source
    board = text("board.js")
    assert "결과를 카드에 저장" in board and "/snapshot" in board and "keep: true" in board and "원본 열기 (대화의 답)" in board


def test_the_page_never_names_the_sql_of_a_card():
    for name in ("dashobj.js", "dashcards.js", "board.js"):
        assert not re.search(r"card\.sql|\bsql:\s*card|sql:", text(name).replace("sql: app.advanced()", "")), name


def test_the_new_card_types_are_drawn():
    source = text("dashcards.js")
    for word in ('register("snap"', 'register("svg"', "기준 · 고정한 결과", "행만 저장했습니다", "기준 저장된 결과", "다시 실행",
                 "웹 앱 카드 · 원본은 저장되어 있고 아직 실행하지 않습니다", "앱 실행은 곧 지원됩니다"):
        assert word in source, word


def js_run(body: str) -> list[str]:
    if not JSC.exists():
        pytest.skip("no JavaScript engine here; the source checks above still ran")
    source = text("dashobj.js")
    start = source.index("export function fnv(")
    stop = source.index("\nimport ", start)
    code = source[start:stop].replace("export ", "")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "obj.js"
        path.write_text(code + "\n" + body, encoding="utf-8")
        out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


CASES = ["", "a", "select 1", "SELECT * FROM 주문 WHERE 금액 > 100;\n", "한글 코드 블록", "emoji \U0001F600 \U0001F4A9 end",
         "é ü ñ — “quotes”", "ࠀ￿\u0080߿", "tab\tline\r\n"]


def test_fnv_matches_the_server_function():
    body = "".join(f"print(JSON.stringify(fnv({json.dumps(c)})));\n" for c in CASES)
    assert js_run(body) == [fnv(c) for c in CASES]
    assert fnv("a") == "e40c292c"  # the published FNV-1a 32 of "a"


def test_object_keys():
    objects = [{"kind": "table"}, {"kind": "chart"}, {"kind": "number"}, {"kind": "answer"}, {"kind": "mdtable", "n": 2},
               {"kind": "svg", "n": 0}, {"kind": "html", "n": 1}, {"kind": "image", "n": 3, "asset": "x"},
               {"kind": "code", "text": "select 한글"}, {"kind": "diagram", "text": "A -> B"}]
    body = "".join(f"print(JSON.stringify(objectKey({json.dumps(o, ensure_ascii=False)})));\n" for o in objects)
    want = ["table", "chart", "number", "answer", "mdtable:2", "svg:0", "html:1", "image:3",
            f"code:{fnv('select 한글')}", f"diagram:{fnv('A -> B')}"]
    assert js_run(body) == want
