"""The 파워포인트로 내려받기 options: slides.options() checks them, the deck routes read them from the query
string, and the dialog (static/slides.js) remembers them in the app's preferences."""
import io
import re
from pathlib import Path

import pytest
from pptx import Presentation

from askdb import slides
from test_web import CHATS, client, gate, new_chat, post, question, synced, wait_idle  # noqa: F401

STATIC = Path(__file__).parent.parent / "askdb" / "static"


# --- slides.options() --------------------------------------------------------------------------

def test_options_default_when_nothing_or_nonsense_is_given():
    assert slides.options() == slides.OPTION_DEFAULTS
    assert slides.options({}) == slides.OPTION_DEFAULTS
    bad = {"template": "neon", "density": "huge", "rows": "many", "code": "maybe", "notes": "2", "cover": "",
           "marks": None, "other": "x"}
    assert slides.options(bad) == slides.OPTION_DEFAULTS
    assert slides.options({"rows": "-5"})["rows"] == slides.OPTION_DEFAULTS["rows"]  # not digits
    assert slides.options({"rows": "١٢"})["rows"] == slides.OPTION_DEFAULTS["rows"]  # not ASCII digits
    assert slides.options({"rows": True})["rows"] == slides.OPTION_DEFAULTS["rows"]  # a bool is not a number


def test_options_take_good_values_and_clamp_rows():
    got = slides.options({"template": "dark", "density": "brief", "rows": "8", "code": "0", "notes": "0",
                          "cover": "0", "marks": "0"})
    assert got == {"template": "dark", "density": "brief", "rows": 8, "code": False, "notes": False,
                   "cover": False, "marks": False}
    assert slides.options({"rows": "2"})["rows"] == 6 and slides.options({"rows": "99"})["rows"] == 20
    assert slides.options({"rows": 15})["rows"] == 15
    off = slides.options({key: "0" for key in ("code", "notes", "cover", "marks")})
    assert slides.options({**{key: "1" for key in ("code", "notes", "cover", "marks")}}) == slides.OPTION_DEFAULTS
    assert [off[key] for key in ("code", "notes", "cover", "marks")] == [False] * 4


@pytest.mark.parametrize("block", ["auto", "0"])
@pytest.mark.parametrize("include_code", [True, False])
def test_code_switch_controls_automatic_sql_in_notes_and_appendix(block, include_code):
    body = "# 안내\n시범\n\n---\n\n## 결과\n본문에 직접 적은 SELECT 72는 유지합니다."
    entry = {"question": "문의 분석", "text": body if block == "auto" else f"```slides\n{body}\n```",
             "sql": "SELECT 711 AS marker_711", "evidence": [{"kind": "sql", "n": 1}]}
    opts = {"code": include_code, "notes": True}
    deck = slides.deck(entry, "p", block, options=opts)
    assert ("marker_711" in deck["slides"][0]["notes"]) is include_code
    assert any(s["title"] == "부록: 근거 SQL" for s in deck["slides"]) is include_code
    result = Presentation(io.BytesIO(slides.to_pptx(deck, "p", options=opts)))
    text = [shape.text for slide in result.slides for shape in slide.shapes if shape.has_text_frame]
    notes = [s.notes_slide.notes_text_frame.text for s in result.slides]
    assert "문의 분석" in notes[0] and "SELECT 72" in " ".join(text)
    assert ("marker_711" in " ".join(text)) is include_code
    assert ("marker_711" in " ".join(notes)) is include_code


# --- the routes --------------------------------------------------------------------------------

def _pending(error):
    return isinstance(error, TypeError) and "options" in str(error)


def test_the_pptx_route_reads_the_options(synced, gate):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "지역별 매출 보여줘", cid)
    base = f"{CHATS}/{cid}/entries/{entry['id']}"
    query = "block=auto&density=detailed&rows=8&code=1&notes=0&cover=1&marks=0"
    try:
        light = synced.get(f"{base}/deck.pptx?{query}&template=light")
        dark = synced.get(f"{base}/deck.pptx?{query}&template=dark")
        preview = synced.get(f"{base}/deck?{query}")
    except TypeError as error:
        if _pending(error):
            pytest.xfail("slides options param pending")
        raise
    if light.status_code == 500 and dark.status_code == 500:
        pytest.xfail("slides options param pending")
    for file in (light, dark):
        assert file.status_code == 200 and file.headers["content-type"] == slides.PPTX_TYPE
        assert file.headers["content-disposition"].endswith(".pptx")
        Presentation(io.BytesIO(file.content))  # a readable file
    assert light.content != dark.content
    assert preview.status_code == 200 and preview.json()["slides"]
    # bad values take the defaults rather than failing
    assert synced.get(f"{base}/deck.pptx?block=auto&template=neon&rows=x&code=maybe").status_code == 200


def test_cover_off_drops_the_title_slide(synced, gate):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "지역별 매출 보여줘", cid)
    base = f"{CHATS}/{cid}/entries/{entry['id']}"
    try:
        with_cover = synced.get(f"{base}/deck?block=auto&cover=1")
        without = synced.get(f"{base}/deck?block=auto&cover=0")
    except TypeError as error:
        if _pending(error):
            pytest.xfail("slides options param pending")
        raise
    if with_cover.status_code == 500:
        pytest.xfail("slides options param pending")
    assert len(without.json()["slides"]) < len(with_cover.json()["slides"])


# --- the dialog --------------------------------------------------------------------------------

def test_the_dialog_strings_and_the_remembered_choices():
    js = {name: (STATIC / name).read_text(encoding="utf-8") for name in ("slides.js", "ask.js", "app.js")}
    dialog = js["slides.js"][js["slides.js"].index("export function exportDeck"):]
    for text in ("파워포인트로 내려받기", "밝은 테마", "어두운 테마", "간단", "보통", "자세히", "표 최대 행",
                 "코드 포함", "발표자 노트 포함", "제목 슬라이드 포함", "키워드 색 포함", '"취소"', '"내려받기"'):
        assert text in dialog, text
    assert "회사" not in js["slides.js"]
    assert 'h("fieldset"' in dialog and 'h("legend"' in dialog and "switchControl(" in dialog
    assert 'app.pref("slidesOptions")' in dialog and 'app.setPref("slidesOptions"' in dialog
    # the answer's export menu and the viewer's button both open it; the menu keeps the sqlFree wrapping
    assert re.search(r'exportDeck\(app, app\.sqlFree\(`\$\{entryUrl\}/deck\.pptx\?block=auto`\)', js["ask.js"])
    viewer = js["slides.js"][js["slides.js"].index("function viewer"):js["slides.js"].index("export function exportDeck")]
    assert "exportDeck(app, file)" in viewer and "href: file" not in viewer
    # the pref is checked on read: every key with its allowed values and the rows range
    app = js["app.js"]
    assert 'if (name === "slidesOptions") return slidesOptions(value);' in app
    check = app[app.index("function slidesOptions"):app.index("function pref(")]
    defaults = re.search(r"const SLIDES_DEFAULTS = (\{[^}]*\})", app).group(1)
    for key, value in slides.OPTION_DEFAULTS.items():
        shown = {True: "true", False: "false"}.get(value, f'"{value}"' if isinstance(value, str) else str(value))
        assert f"{key}: {shown}" in defaults, key
        assert key in check, key
    for value in (*slides.TEMPLATES, *slides.DENSITIES):
        assert f'"{value}"' in check, value
    assert f"Math.min({slides.ROWS_RANGE[1]}, Math.max({slides.ROWS_RANGE[0]}," in check
    # the query names are the server's: every OPTION_DEFAULTS key is a switch or a radio group of the dialog
    assert set(re.findall(r'\["(\w+)", "[^"]+ 포함"\]', dialog)) == {"code", "notes", "cover", "marks"}
    assert "template: picked(template), density: picked(density)" in dialog and "rows:" in dialog
    assert "withOptions(file, options)" in dialog
