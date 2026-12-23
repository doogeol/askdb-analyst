"""중요 키워드 색 강조, the browser side: where keywords.js and keywords.css are wired in (string checks of the sources,
in the style of test_static.py), and the paste of a copied mark back into a wiki marker (run in a JavaScript engine)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import BANNED, PAGES, SCRIPTS, static_files

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)

# Every file this feature touched in the browser.
TOUCHED = ("app.js", "settings.js", "ask.js", "board.js", "explorer.js", "spectrust.js", "wiki.js", "wikiview.js", "wikiedit.js",
           "wikimd.js", "tablewin.js", "keywords.js")


def body_of(text: str, start: str) -> str:
    """The source of the function that starts with `start` (its leading spaces included), to its closing brace at the
    same indent."""
    at = text.index(start)
    indent = start[:len(start) - len(start.lstrip(" "))]
    end = text.index(f"\n{indent}}}\n", at)
    return text[at:end + len(indent) + 2]


def run_script(tmp_path, modules: dict, body: str):
    node = "node" in ENGINE[0]
    head = "".join(f"import {{ {names} }} from {json.dumps((web.STATIC / name).as_uri() if node else str(web.STATIC / name))};\n"
                   for name, names in modules.items())
    probe = tmp_path / "probe.mjs"
    probe.write_text(head + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


# --- served and linked --------------------------------------------------------------------------------------------

def test_the_sheet_and_the_script_are_served_and_linked():
    read = static_files()
    assert "keywords.css" in PAGES and "keywords.js" in SCRIPTS
    for page in ("index.html", "table.html"):
        sheets = re.findall(r'<link rel="stylesheet" href="/static/([\w.]+)">', read[page])
        assert sheets[-1] == "keywords.css", page  # after the other sheets: its rules win over theirs
    for name in TOUCHED:
        assert name in read, name


def test_the_new_code_draws_no_markup_and_sets_no_style():
    read = static_files()
    for name in TOUCHED + ("keywords.css",):
        for banned in BANNED:
            if banned == "allow-scripts" and name == "ask.js":
                continue
            assert banned not in read[name], (name, banned)
    for name in TOUCHED:
        assert not re.search(r"\bstyle:", read[name]), name
    assert "localStorage" not in read["settings.js"] and "localStorage" not in read["tablewin.js"]


# --- app.js: the choice -------------------------------------------------------------------------------------------

def test_the_app_keeps_the_choice_with_the_other_screen_prefs():
    app = static_files()["app.js"]
    assert 'import * as keywords from "./keywords.js";' in app
    pref = body_of(app, "function pref(name)")
    assert 'if (name === "keywords") return keywords.normalize(value);' in pref
    apply = body_of(app, "function applyKeywords(")
    assert 'pref("keywords")' in apply and "keywords.setPrefs(now)" in apply and "keywords.applyRoot(rootElement, now)" in apply
    assert "render()" in apply  # a change of what is drawn draws the views again
    assert 'setPref("keywords", keywords.normalize(value))' in body_of(app, "function setKeywords(")
    assert "keywords: () => pref(\"keywords\"), setKeywords," in app
    storage = app[app.index('addEventListener("storage"'):]
    storage = storage[:storage.index("});")]
    assert "applyKeywords(true)" in storage and "settings.syncKeywords()" in storage
    start = body_of(app, "async function start(")
    assert "applyKeywords();" in start and start.index("applyKeywords();") < start.index("wire();")
    assert "applyKeywords();" in body_of(app, "function paintLayout(")


def test_the_app_tells_the_marks_the_table_names_it_already_has():
    app = static_files()["app.js"]
    meta = body_of(app, "async function loadMeta(")
    assert meta.count("knownNames()") == 2  # with no warehouse too: the names of another project go
    names = body_of(app, "function knownNames(")
    assert "state.meta.tables" in names and "keywords.setNames(" in names
    assert "query(" not in names and "api(" not in names  # no request of its own


# --- 설정 › 화면 ------------------------------------------------------------------------------------------------

def test_the_screen_settings_offer_the_choice_with_a_live_sample():
    settings = static_files()["settings.js"]
    assert 'const KW_MODES = [["off", "끄기"], ["model", "모델 표시만"], ["auto", "자동 + 모델 표시"]];' in settings
    assert 'const KW_STRENGTHS = [["low", "낮음"], ["normal", "보통"], ["high", "높음"]];' in settings
    row = body_of(settings, "function keywordRow(")
    assert 'segment("kw-mode", "중요 키워드 색 강조", KW_MODES' in row and 'segment("kw-strength", "강조 강도", KW_STRENGTHS' in row
    assert "keywords.TOGGLED.map(" in row and "keywords.KIND_WORDS[kind]" in row  # 수치 경고 결론 이름; 핵심어 has none
    assert '"표 셀에도 자동 표시"' in row and 'class: "kw-sample"' in row and "KW_HELP" in row
    assert "app.setKeywords(next)" in row
    sync = body_of(settings, "export function syncKeywords(")
    assert "keywords.decorate(KW_SAMPLE)" in sync and "replaceChildren(" in sync
    assert "keywordRow()," in body_of(settings, "function buildScreen(")
    # the theme radios' sync leaves the keyword radios alone
    assert "Object.hasOwn(now, radio.name)" in body_of(settings, "function syncChoices(") and "syncKeywords();" in settings
    help_line = re.search(r'const KW_HELP = "([^"]*)";', settings).group(1)
    assert help_line.count(".") == 1 and help_line.endswith("니다.")


def test_the_settings_words_are_as_the_keywords_module_names_them():
    keywords = static_files()["keywords.js"]
    assert 'export const KIND_WORDS = { k: "핵심어", n: "수치", w: "경고", d: "결론", t: "이름" };' in keywords
    assert 'export const TOGGLED = ["n", "w", "d", "t"];' in keywords


# --- 질문 and copy ---------------------------------------------------------------------------------------------

def test_the_question_says_the_mode_and_a_copied_answer_is_plain_text():
    ask = static_files()["ask.js"]
    assert "const body = { question, keywords: app.keywords().mode };" in ask
    assert 'copyText(keywords.strip(relpics.plainText(entry)), null, "답변을 복사했습니다")' in ask
    assert "copyText(entry.text" not in ask
    basis = (Path(__file__).parents[1] / "askdb/static/basis.js").read_text(encoding="utf-8")
    assert "keywords.decorate(entry.clarification)" in basis and "keywords.decorate(a)" in basis
    assert "확인이 필요해요" not in ask


def test_short_texts_outside_markdown_are_marked_and_names_and_tips_are_words_only():
    read = static_files()
    board, cards = read["board.js"], read["dashcards.js"]
    assert "keywords.decorate(card.number.label" in cards
    assert "keywords.strip(cards.nameOf(card))" in board and "title: keywords.strip(card.question" in board
    assert "keywords.decorate(text(claim.text))" in read["spectrust.js"]
    explorer = read["explorer.js"]
    assert "mark(...unmarked(hit.before, hit.match, hit.after))" in explorer
    assert "mark(hit.before" not in explorer and "title: keywords.strip(hit.title)" in explorer
    # a search match keeps its own look: no keyword class is ever put on a <mark>
    for name in TOUCHED:
        assert not re.search(r'h\("mark"[^)]*kw', read[name]), name


def test_the_table_window_follows_the_choice_of_the_window_that_opened_it():
    read = static_files()
    wiki, window = read["wiki.js"], read["tablewin.js"]
    address = body_of(wiki, "function tableAddress(")
    assert 'given.set("k", marks)' in address and "keywordsWord(app.keywords())" in address
    assert '"auto-normal-nwdt-0"' in body_of(wiki, "function keywordsWord(")
    assert 'given.get("k")' in window and "keywords.setPrefs(" in window and "keywords.applyRoot(root)" in window


# --- the wiki editor ----------------------------------------------------------------------------------------------

def test_the_editor_has_a_menu_for_important_words_and_a_shortcut():
    edit = static_files()["wikiedit.js"]
    assert 'import { KIND_WORDS, MAX_MARK_TEXT, strip as unmarked } from "./keywords.js";' in edit
    tool = re.search(r'tool\("keyword", "중요 표시", null, \(e\) => keywordMenu\(e\.currentTarget\), \{ menu: true, text: "A", keys: `\$\{MOD\}\+Shift\+K` \}\)', edit)
    assert tool, "the 중요 표시 tool"
    assert edit.index('tool("keyword"') < edit.index('tool("ul"')  # with the marks of the words, before the line tools
    menu = body_of(edit, "  function keywordMenu(")
    assert '["k", "n", "w", "d", "t"].map(' in menu and '"표시 지우기"' in menu and "clearKeywords" in menu
    assert "KeyK: () => markKeyword(\"k\")" in edit  # Ctrl/Cmd+Shift+K: 핵심어
    assert '"keyword", "link"' in edit  # also in a table cell
    assert 'btn(item.text || "",' in edit  # the menu button shows "A" and its arrow
    # Overflow actions which open a second menu must not move focus back to the editor.
    overflow = body_of(edit, "  function moreMenu(")
    assert "use(item, { currentTarget: anchor })" in overflow
    assert '!item.menu && !["image", "table"].includes(item.key)) focusField();' in overflow
    assert "keyword: markKeyword, unkeyword: clearKeywords," in edit


def test_the_editor_refuses_what_a_mark_cannot_hold_and_clears_with_the_shared_rule():
    edit = static_files()["wikiedit.js"]
    mark = body_of(edit, "  function markKeyword(")
    assert "/[\\n`{}]/.test(words) || words.length > MAX_MARK_TEXT" in mark and "toast(" in mark
    assert "`{{${kind}:${words}}}`" in mark
    assert "setRangeText" not in mark and ".value =" not in mark  # one function for every change (change → core.apply)
    clear = body_of(edit, "  function clearKeywords(")
    assert "unmarked(sel)" in clear and "toast(" in clear


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_a_pasted_mark_goes_back_to_its_marker(tmp_path):
    got = run_script(tmp_path, {"wikimd.js": "htmlToMarkdown"}, """out([
      htmlToMarkdown('<p>매출은 <span class="kw kw-n">12.5%</span> 늘었고 <span class="kw kw-w">근거 확인 필요</span>입니다.</p>', ""),
      htmlToMarkdown('<p><span class="kw kw-n kw-auto">3분기</span> <span class="kw kw-z">z</span> <span class="note">x</span></p>', ""),
      htmlToMarkdown('<p><b>a</b> <span class="kw kw-t"> orders_v2 </span> <span class="kw kw-k">a{b}</span> <span class="kw kw-d">' + "가".repeat(61) + '</span></p>', ""),
      htmlToMarkdown('<p>plain <span class="x">only</span></p>', ""),
      htmlToMarkdown('<h2>제목</h2><p><span class="kw kw-k">핵심</span> <span class="kw kw-d">결론</span></p>', ""),
    ]);""")
    assert got[0] == "매출은 {{n:12.5%}} 늘었고 {{w:근거 확인 필요}}입니다."
    assert got[1] == "3분기 z x"  # an automatic mark is drawn again by itself; an unknown kind is plain words
    assert got[2] == "**a** {{t:orders_v2}} a{b} " + "가" * 61  # the words as they are inside; too long or a brace: words
    assert got[3] is None  # nothing that is markdown: the plain text is pasted, as before
    assert got[4] == "## 제목\n\n{{k:핵심}} {{d:결론}}"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_search_excerpts_show_the_words_of_a_mark(tmp_path):
    got = run_script(tmp_path, {"wikiview.js": "plainExcerpt", "keywords.js": "strip"}, """
      const SEP = "\\u0000";
      out([plainExcerpt("- 매출 {{n:12.5%}} 와 [[a|{{k:b}}]] {{w:주의}}"),
           plainExcerpt("{{k:핵심}} 문장", 9, 11),
           strip(["앞 {{k:핵", "심}} 가", " 뒤"].join(SEP)).split(SEP)]);""")
    assert got[0]["text"] == "매출 12.5% 와 b 주의"
    assert got[1]["text"] == "핵심 문장" and got[1]["text"][got[1]["start"]:got[1]["end"]] == "문장"
    assert got[2] == ["앞 핵", "심 가", " 뒤"]  # explorer.js unmarked(): a mark across the match keeps each piece's words


# --- words --------------------------------------------------------------------------------------------------------

def test_the_new_words_never_say_company():
    read = static_files()
    new = [read["settings.js"][read["settings.js"].index("const KW_MODES"):read["settings.js"].index("// Also here")],
           body_of(read["wikiedit.js"], "  function markKeyword("), body_of(read["wikiedit.js"], "  function clearKeywords("),
           body_of(read["wikiedit.js"], "  function keywordMenu("), read["keywords.js"], read["keywords.css"]]
    for text in new:
        assert "회사" not in text
