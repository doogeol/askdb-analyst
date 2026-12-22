"""위키 가이드 screen (askdb/static/wikiguide.js, wikiguide.css): string checks of the sources, no browser. The module
parses, draws no markup and sets no style, uses only routes the server has, and keeps the accessibility the design
(docs/design-wiki-guide.md 7.4) asks for."""
import re
import subprocess
from pathlib import Path

import pytest

from askdb import web

STATIC = web.STATIC
ROOT = Path(__file__).resolve().parent.parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


JS, CSS = read("wikiguide.js"), read("wikiguide.css")


def test_the_module_parses():
    if not Path(JSC).is_file():
        pytest.skip("no JavaScript engine here")
    done = subprocess.run([JSC, "-m", str(STATIC / "wikiguide.js")], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "SyntaxError" not in done.stdout + done.stderr, done.stdout + done.stderr


def test_no_markup_strings_no_inline_style_no_eval():
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", ".style",
                   "style:", 'setAttribute("style"', ".cssText", "localStorage", "sessionStorage", "window.open"):
        assert banned not in JS, banned
    assert "@import" not in CSS and "url(" not in CSS


def test_the_words_of_the_company_are_not_used():
    for text in (JS, CSS):
        assert "회사" not in text and "사내" not in text


# --- the server routes it calls -----------------------------------------------------------------------------------

def routes() -> set[str]:
    found = set()
    for name in ("web_wiki_guide.py", "web_wiki_limits.py", "web_wiki.py", "aijobs.py"):
        text = (ROOT / "askdb" / name).read_text(encoding="utf-8")
        for root in re.findall(r'base = (?:ctx\.base \+ )?"(/[\w/]*)"', text):
            found.add(root)
            found |= {root + tail for tail in re.findall(r'base \+ "(/[^"]*)"', text)}
    return {re.sub(r"\{[^}/]*\}", "{}", route) for route in found}


def test_every_path_it_calls_is_a_route_of_the_server():
    calls = {re.sub(r"\$\{[^}]*\}", "{}", tail) for tail in re.findall(r'api\(\s*[`"](/[^`"]+)[`"]', JS)}
    assert calls, "no api calls found"
    have = routes()
    for call in calls:
        assert call in have, call
    # the ones this module is built around
    for wanted in ("/wiki/guide", "/wiki/guide/draft", "/wiki/outline", "/wiki/outline/propose", "/wiki/outline/from-documents",
                   "/wiki/build", "/wiki/limits/check", "/ai/jobs/{}/cancel", "/wiki/sample", "/wiki/sample/quick",
                   "/wiki/guide/card", "/wiki/outline/from-pages", "/wiki/cache", "/wiki/cache/clean"):
        assert wanted in calls, wanted


def test_the_build_request_carries_the_versions():
    body = JS[JS.index('api("/wiki/build"'):]
    body = body[:body.index(");")]
    assert "guide_version" in body and "outline_version" in body and "sources" in body and "minutes" in body
    for code in ("guide_changed", "outline_required", "guide_required"):
        assert code in JS


# --- accessibility (design 7.4) -----------------------------------------------------------------------------------

def test_the_type_cards_are_one_radio_group_with_arrow_keys():
    assert 'role: "radiogroup"' in JS and 'role: "radio"' in JS and '"aria-checked"' in JS
    for key in ("ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"):
        assert key in JS
    assert "tabindex" in JS and '" "' in JS  # roving tab stop; Space picks


def test_the_step_line_is_an_ordered_list_with_aria_current_step():
    line = JS[JS.index("function stepLine"):JS.index("function go(")]
    assert 'h("ol"' in line and '"aria-current": here ? "step" : null' in line
    assert "wg-stepbtn" in line  # visited steps are buttons
    assert 'class: "wg-of"' in line  # "2/4 자료" on a narrow screen
    assert '.wg-heading' in JS and 'tabindex: "-1"' in JS  # focus goes to the heading on every change


def test_the_outline_can_be_reordered_without_a_mouse():
    assert "event.altKey" in JS and "ArrowUp" in JS
    assert "번째로 옮김" in JS and '"aria-live": "polite"' in JS
    assert 'openMenu(' in JS and "더 보기" in JS  # the actions behind a menu on a narrow screen
    assert "합치기" in JS


def test_estimates_are_live_regions_and_errors_name_the_field():
    assert JS.count('"aria-live": "polite"') >= 3
    assert 'role: "alert"' in JS
    assert "무엇에 관한 위키인지 한 문장으로 적어 주세요." in JS
    assert "닫힌 개요에는 문서가 하나 이상 있어야 합니다." in JS
    assert "가이드를 저장하지 않고 닫을까요?" in JS


def test_the_foot_uses_the_fit_action_row_and_a_sheet_when_narrow():
    assert 'import { actionRow } from "./fit.js";' in JS and "actionRow(S.foot" in JS
    assert "@media (max-width:719px)" in CSS and ":root[data-mode=app] dialog#dlg:is(.wg-dialog,.wg-summary)" in CSS
    assert "@container wg" in CSS and "container:wg / inline-size" in CSS
    assert "env(safe-area-inset-bottom)" in CSS


def test_the_sheet_is_linked_after_the_limits_sheet():
    sheets = re.findall(r'<link rel="stylesheet" href="/static/([\w.]+)">', read("index.html"))
    assert sheets.count("wikiguide.css") == 1
    assert sheets.index("wikilimits.css") < sheets.index("wikiguide.css") < sheets.index("fit.css")


# --- the copy and the wiring --------------------------------------------------------------------------------------

def test_the_copy_of_the_design_is_there():
    for words in ("AI가 가이드 초안 만들기", "모델 호출 1회 · 문서 제목과 앞부분만 보냅니다", "개요 제안 받기", "개요 확정",
                  "자동 깊이로 계속", "범위 좁히기", "나눠서 만들기", "개요 다시 제안받기", "가이드 고치기",
                  "가릴 것은 모델에 주는 지시입니다", "자세히", "AI 제안", "되돌리기", "개요 없이 시작"):
        assert words in JS, words
    assert "읽을 부분 ${num(" in JS and "새로 읽을 것" in JS and "모델 호출 약" in JS
    assert "가이드와 관련 있는 부분 약" in JS and "문서마다 한 문서" in JS and "자료에서 나온 이름" in JS
    assert "이 밖의 문서도 자료에서 나오면 만듭니다" in JS and "닫힌 개요 · " in JS


def test_the_result_card_says_what_the_build_did_not_do():
    for words in ("가이드에 맞지 않는 문서", "근거가 없는 개요 항목", "이번 빌드가 하지 못한 것",
                  "가이드와 관련 없어 읽지 않음", "문서당 한도를 넘어 읽지 않음", "읽지 못함", "아직 읽지 않음"):
        assert words in JS, words
    wiki = read("wiki.js")
    assert "resultLines(result)" in wiki and "지금까지 모은 것으로 만들기" in wiki and "/wiki/build/finish" in wiki


def test_wiki_js_has_only_the_entry_points():
    wiki = read("wiki.js")
    assert 'from "./wikiguide.js"' in wiki
    assert "data.has_guide" in wiki and "guideEnter()" in wiki and "paintWhy(why, found)" in wiki
    assert "makeGuide(" not in wiki and "wk-guide-make" not in wiki and "가이드 없이 만듭니다" not in wiki
    assert 'registerKind("wiki_guide"' in JS
    assert 'S.fresh && btn("AI가 가이드 초안 만들기"' in JS


def test_there_is_no_auto_confirm_of_drafts():
    for text in (JS, read("wiki.js")):
        assert "초안 모두 확정" not in text


def test_a_dialog_class_is_one_token():
    """openDialog adds `cls` with classList.add: a space in it throws and the dialog never opens (seen in a browser)."""
    for found in re.findall(r'cls:\s*"([^"]*)"', JS):
        assert " " not in found, found


# --- slice 2: the trial build, the retrofit card, batches, the cache ---------------------------------------------

def test_the_trial_build_is_one_tablist_with_arrow_keys_and_plain_text():
    five = JS[JS.index("function docPane"):JS.index("function footFive")]
    assert 'role: "tablist"' in five and 'role: "tab"' in five and 'role: "tabpanel"' in five
    assert '"aria-selected"' in five and '"aria-controls"' in five and 'tabindex: selected ? "0" : "-1"' in five
    for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
        assert key in five
    assert five.count('role: "tablist"') == 1  # one tab list, the guide tab joins it under 720 px
    assert 'h("pre"' in five and "String(page.text" in five  # the page as plain text, never converted to markup
    assert "matchMedia(NARROW)" in JS and 'const NARROW = "(max-width:719px)"' in JS


def test_the_quick_changes_are_the_servers():
    from askdb import wiki_sample
    keys = re.findall(r'\["(\w+)", "[^"]+"\]', JS[JS.index("const QUICK"):JS.index("const STATE_WORDS")])
    assert tuple(keys) == wiki_sample.QUICK
    for word in ("더 짧게", "더 길게", "더 쉽게", "더 전문적으로", "존댓말", "평서형", "개조식", "근거 더 엄격히"):
        assert word in JS
    assert 'api("/wiki/sample/quick", "POST", { change, base_version: S.version })' in JS
    assert f"const SAMPLE_ITEMS = {wiki_sample.SAMPLE_ITEMS}, SAMPLE_PARTS = {wiki_sample.MOST_PARTS};" in JS


def test_step_five_copy_and_the_foot():
    for words in ("시험 빌드 시작", "이 정도면 될까요?", "가이드 점검: 통과", "가이드 점검: 확인 못 함", "자료에서 근거를 찾지 못해 쓰지 않았습니다.",
                  "가이드가 바뀌어 다시 써 봐야 합니다", "건너뛰기", "이대로 전체 만들기", "시험 빌드에서 쓴 것은 다시 부르지 않습니다",
                  "쓴 메모 ${num(page.notes"):
        assert words in JS, words
    assert 'const STEP_TEST = "시험"' in JS and "`/${names.length}`" in JS
    foot = JS[JS.index("function footFive"):JS.index("async function toSummary")]
    assert "toSummary(S)" in foot and "wiki/build" not in foot  # the build starts only at 시작 of the summary
    assert "초안 모두 확정" not in JS


def test_the_retrofit_card_and_its_prefill():
    for words in ("이 위키에는 가이드가 없습니다", "가이드 만들기", "나중에", "가이드를 저장해도 지금 있는 문서는 바뀌지 않습니다.",
                  "개요를 채웠습니다. 필요 없는 항목을 빼세요."):
        assert words in JS, words
    assert 'api("/wiki/guide/card", "POST", { dismiss: true })' in JS and 'api("/wiki/outline/from-pages", "POST", {})' in JS
    assert "from_pages: true" in JS
    wiki = read("wiki.js")
    assert "retrofitCard(" not in wiki and "retrofitOf()" not in wiki


def test_the_summary_has_batches_reuse_and_the_cache():
    for words in ("지금 있는 메모로 다시 쓰기 (다시 읽지 않음)", "예전에 읽은 메모를 그대로 씁니다. 가이드에 맞춰 새로 읽으려면 이 칸을 끄세요.",
                  "한 문서가 커서 한도를 넘습니다", "한 묶음이 끝날 때마다 문서를 저장하므로 중간에 멈춰도 만든 문서는 남습니다.",
                  "새로 읽을 부분", "캐시 파일", "1,000부분마다 약", "캐시 정리", "위키 문서는 지우지 않습니다"):
        assert words in JS, words
    body = JS[JS.index('api("/wiki/build"'):]
    body = body[:body.index(");")]
    assert "reuse_notes: true" in body and "batches:" in body
    clean = JS[JS.index("async function cleanCache"):JS.index("// --- the wizard: state")]
    assert clean.index("dry: true") < clean.index("confirmDialog") < clean.index('"/wiki/cache/clean", "POST", {}')


def test_the_running_and_result_cards_know_batches():
    wiki = read("wiki.js")
    assert "batchWords(event)" in wiki and "남은 부분 이어서 읽기" in wiki and "leftover(result)" in wiki
    assert "묶음 ${num(" in JS and "끝남" in JS and "멈춤" in JS and "건너뜀" in JS
    from askdb import wiki_build
    src = (ROOT / "askdb" / "wiki_build.py").read_text(encoding="utf-8")
    assert '"skipped"' in src and '"stopped"' in src and wiki_build


def test_the_new_dialogs_class_is_one_token_and_no_style_in_the_card():
    assert 'cls: "wg-summary"' in JS and 'cls: "wg-dialog"' in JS
