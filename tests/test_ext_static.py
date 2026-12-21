"""설정 › 외부 도구 in the browser (extensions.js), read as text, and the server's ext texts.
The behaviour is checked in the browser; these keep the safety wiring from being lost."""
import ast
import re
from pathlib import Path

from test_static import BANNED, SCRIPTS, static_files

ROOT = Path(__file__).resolve().parent.parent
BRANDS = re.compile(r"Claude|Anthropic|OpenAI|GPT|Codex|Gemini|Copilot|OpenCode")
SERVER_FILES = ("ext_registry.py", "ext_runtime.py", "web_ext.py", "ext_skills.py", "ext_text.py", "ext_mcp.py")
# Labels are by function everywhere. The one place a program's name appears is a folder or file name in the
# paths `import_candidates` looks at (the places those programs keep their config); never a shown label.
NAMED_AFTER_PROGRAMS = {"import_candidates"}


def js(name: str) -> str:
    return static_files()[name]


def function_text(text: str, name: str) -> str:
    start = text.index(f"function {name}(")
    following = re.search(r"\n  (?:async )?function |\n  const \w+ = |\n  return \{", text[start + 10:])
    return text[start:start + 10 + following.start()] if following else text[start:]


def test_the_script_is_served_checked_and_imported_only_where_it_belongs():
    assert "extensions.js" in SCRIPTS
    importers = {name for name, text in static_files().items()
                 if name.endswith(".js") and re.search(r"from \"\./extensions\.js\"", text)}
    assert importers == {"settings.js", "ask.js", "basis.js"}


def test_no_markup_no_style_and_no_markdown_of_outside_text():
    text = js("extensions.js")
    for banned in (*BANNED, "innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function"):
        assert banned not in text, banned
    assert not re.search(r"[\"']style[\"']?\s*:|\bstyle:|\.style\b", text)
    assert "markdown.js" not in text and "renderText" not in text  # descriptions and skill text are never rendered
    assert 'h("p", { class: "ext-desc" }, tool.description' in text
    assert 'plain(found.body || ""' in text  # the full SKILL.md as one text node
    assert "item.args ||" in text and "call.args)" in text  # arguments as text in a <pre>


def test_the_ui_text_names_no_ai_brand_and_never_says_company():
    text = js("extensions.js")
    assert not BRANDS.search(text), BRANDS.search(text)
    assert "회사" not in text
    assert "외부 도구 (MCP)" in text and "스킬" in text


def _strings(tree: ast.AST, skip: set[str]):
    """String constants that are not docstrings, outside the functions named in `skip`."""
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))

    def walk(node, inside):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in skip:
            inside = True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.value, inside
        for child in ast.iter_child_nodes(node):
            yield from walk(child, inside)

    yield from walk(tree, False)


def test_the_server_texts_name_no_brand_and_never_say_company():
    for name in SERVER_FILES:
        source = (ROOT / "askdb" / name).read_text(encoding="utf-8")
        for value, inside in _strings(ast.parse(source), NAMED_AFTER_PROGRAMS):
            assert "회사" not in value, (name, value)
            if BRANDS.search(value):
                assert inside and re.fullmatch(r"[\w.-]+", value), (name, value)  # a path segment, not a label


def test_the_consent_and_notice_texts_are_honest_and_plain():
    registry = (ROOT / "askdb" / "ext_registry.py").read_text(encoding="utf-8")
    flow = registry[registry.index("def data_flow("):registry.index("# --- secrets")]
    assert "이 PC" in flow and "가립니다" in flow and "회사" not in flow
    text = js("extensions.js")
    assert "askdb는 스킬 안의 스크립트를 실행하지 않습니다" in text and "실행하지 않음" in text
    assert "인자와 결과 내용은 기록하지 않습니다." in text
    assert "비밀 값과 허용은 들어가지 않습니다" in text


def test_the_composer_sends_the_picks_of_its_chat():
    text, ask = js("extensions.js"), js("ask.js")
    assert "out.ext_tools = tools" in text and "out.skills = skills" in text
    assert "const picks = new Map()" in text  # in memory, per chat: nothing is stored
    send = ask[ask.index("async function submit("):ask.index("// Esc stops the question")]
    assert send.index("Object.assign(body, extButton.body(from))") < send.index("/chats/${cid}/ask`, \"POST\", body)")
    assert "extPending.watch(true)" in send
    assert "modelBar.row.prepend(clip, photo, extButton.node, kindButton, scopeButton" in ask


def test_running_a_program_and_auto_calls_need_a_second_yes():
    text = js("extensions.js")
    fetch = function_text(text, "fetchTools")
    assert fetch.index("confirmDialog(") < fetch.index("{ confirm: true }") and "/fetch`" in fetch
    assert "if (!ok) return;" in fetch
    assert "이 PC에서 이 프로그램을 실행합니다: " in fetch and "믿을 수 있는 프로그램인지 확인하세요." in fetch
    mode = function_text(text, "setMode")
    assert mode.index("confirmDialog(") < mode.index("confirm_auto: true")
    assert re.search(r'mode === "auto" \? \{ tool: tool\.name, mode, confirm_auto: true \}', mode)
    assert "tool.auto_ok" in text  # 자동 실행 is offered only where the server says it may be
    assert "/ack`, \"POST\", { confirm: true }" in text


def test_the_basis_panel_shows_external_calls_and_skills():
    basis = js("basis.js")
    assert 'import { basisSections } from "./extensions.js";' in basis
    assert "entry.ext_calls?.length || entry.skills_applied?.length" in basis and "basisSections(entry)" in basis
    text = js("extensions.js")
    for word in ("도구가 오류를 돌려줌", "실행 안 함", "비밀 값은 가린 뒤 보냄", "직접 고름", "@로 부름", "기본으로 켬",
                 "질문과 관련", "설명만", "앞부분만", "폴더가 바뀌어 쓰지 않음"):
        assert word in text, word
