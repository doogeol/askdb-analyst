"""The mind map's page files, read as text (design mindmap §12, §13 Track B): what they must never contain, the strings
the release notes and the guide quote, and where the shared files call into them. The behaviour is run in
test_mindmap_model_js.py and test_mindmap_layout_js.py, and in a browser."""
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
MODULES = ("mindmapmodel.js", "mindmaplayout.js", "mindmap.js", "mindmapedit.js", "mindmapjobs.js")
BANNED = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", 'setAttribute("style"', ".cssText",
          "sessionStorage", "DOMParser", "createContextualFragment", "srcdoc", "localStorage", "window.open")


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", MODULES)
def test_a_module_holds_nothing_that_could_inject_markup(name):
    text = read(name)
    for word in BANNED:
        assert word not in text, (name, word)
    assert "style=" not in text and not re.search(r"\bstyle:", text) and not re.search(r"[\"']style[\"']", text), name
    for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", text):
        assert re.fullmatch(r"\./\w+\.js", address) and (STATIC / address[2:]).is_file(), (name, address)
    assert text.count("fetch(") == text.count("fetch(`${app.base()}/"), name   # the one fetch is the export file, from this app's own route
    assert not re.search(r"https?://", text.replace("http://www.w3.org/2000/svg", "")), name


@pytest.mark.parametrize("name", MODULES)
def test_style_is_set_only_by_the_rename_box(name):
    text = read(name)
    uses = re.findall(r"\.style\b[^;\n]*", text)
    if name == "mindmapedit.js":
        assert uses and all(".style.setProperty(\"--mm-" in use for use in uses), uses
    else:
        assert uses == [], (name, uses)


def test_pure_modules_have_no_dom():
    for name in ("mindmapmodel.js", "mindmaplayout.js"):
        text = read(name)
        assert not re.search(r"\b(document|window|navigator|localStorage|Date\.now|Math\.random)\b", text.replace("Math.random() * 36", "")), name
    assert "Math.random()" in read("mindmapmodel.js")      # only the id of a hand-made node, and it is given in by the caller in a test


def test_the_page_says_what_the_design_says():
    text = "\n".join(read(name) for name in MODULES)
    for word in [
        "마인드맵 만들기", "제목만으로 만들기", "AI 없이 소제목과 링크로 바로 만듭니다.", "저장할 폴더", "취소", "만들기",
        "마인드맵을 만드는 중입니다. 다른 일을 해도 됩니다.", "마인드맵을 만들었지만 저장하지 못했습니다", "위키에 저장",
        "마인드맵을 만들었습니다", "마인드맵을 만들지 못했습니다", "열기",
        "모두 펼치기", "모두 접기", "맞춤", "크게 보기", "더 보기", "SVG로 내보내기", "PNG로 내보내기", "PDF로 내보내기", "PPT 슬라이드로 내보내기",
        "개요(Markdown)로 내보내기", "코드 보기", "확대: Ctrl+휠", "마인드맵을 그리지 못했습니다. 코드는 그대로 둡니다.",
        "가지 찾기", "찾는 가지가 없습니다", "배치", "자동", "오른쪽으로", "양쪽으로", "미니맵", "편집", "다시 만들기", "내보내기", "닫기",
        "되돌리기", "다시 실행", "저장", "저장 안 됨", "저장됨", "마인드맵을 저장했습니다",
        "저장하지 않은 변경이 있습니다. 닫을까요?", "계속 편집", "그 사이 문서가 바뀌었습니다.", "다시 불러오기",
        "사람이 고침", "AI가 추가", "근거", "근거가 적혀 있지 않습니다.", "(찾을 수 없음)",
        "이 주제로 질문하기", "이 가지를 노트로", "이 노드 더 자세히", "지우기", "새 가지",
        "같은 자료에서 가지를 다시 뽑습니다. 끝나면 합칠지 바꿀지 고릅니다.", "다시 만든 마인드맵", "합치기", "바꾸기", "버리기",
        "고친 가지", "새 가지", "새 지도를 쓰지 않습니다.", "먼저 저장하세요.",
        "마인드맵 제안을 만들었습니다. 지도에서 확인하세요.", "하위 가지", "제안했습니다",
        "에 대해 자세히 설명해 줘.", "노트를 만들었습니다", "더 보기 (", "하위 접기", "펼치기", "항목",
    ]:
        assert word in text, word
    for forbidden in ("회사", "Claude", "Anthropic", "ChatGPT", "OpenAI", "GPT"):
        assert forbidden not in text, forbidden


def test_markdown_routes_the_fence_and_falls_back_to_the_code_block():
    text = read("markdown.js")
    route = 'if (top && block.lang === "mindmap" && ctx.mindmap) return ctx.mindmap(block.text);'
    assert route in text
    assert text.index(route) < text.index('block.lang === "mermaid"')
    assert text.index(route) < text.index("return ctx.codeBlock(block.text, { lang: block.lang || sniff(block.text) });", text.index(route))
    assert "mindmap(code) -> Node" in text.split("\nimport")[0]


def test_the_shared_files_call_into_the_mind_map():
    wiki, ask, dash, tree, explorer = (read(n) for n in ("wiki.js", "ask.js", "dashcards.js", "wikitree.js", "explorer.js"))
    assert "mindmap: (code) => mindmapNode(app, code," in wiki and "let maps = 0;" in wiki and "n: maps++" in wiki
    assert "mindmapjobs.init(app" in wiki and 'label: "마인드맵 만들기"' in wiki and "host.mindmap" not in wiki and "mindmap: (origin, defaults)" in wiki
    assert "mindmap: (code) => mindmapNode(app, code, { chat: { cid, eid: entry.id } })," in ask
    assert "mindmap: (code) => mindmapNode(app, code," in dash
    assert 'label: "마인드맵 만들기"' in ask and 'label: "이 답으로 마인드맵 만들기"' in ask and "function prefill(question, extra = {})" in ask and "export function prefill(...args)" in ask
    assert ask.count("body.mindmap = tab.mindmap; delete tab.mindmap;") == 1 and ask.count("body.mindmap") == 1
    assert "mindmap_check" in ask
    for label in ("마인드맵 만들기", "고른 노트로 마인드맵 만들기", "이 폴더로 마인드맵 만들기", "위키 전체로 마인드맵 만들기"):
        assert f'"{label}"' in tree, label
    assert "row.p.mindmap ? \"mindmap\"" in tree and "마인드맵 노트" in tree
    assert 'label: "마인드맵 만들기"' in explorer and 'from "./mindmapjobs.js"' in explorer


def test_the_page_and_the_style_sheet_are_wired():
    page, css = read("index.html"), read("mindmap.css")
    assert '<link rel="stylesheet" href="/static/mindmap.css">' in page and 'id="i-mindmap"' in page
    assert "url(" not in css and "@import" not in css and "prefers-reduced-motion" in css
    assert not re.search(r"https?://", css)
    for name in ("mm-fig", "mm-stage", "mm-node", "mm-link", "mm-knob", "mm-hit", "mm-hit-now", "is-finding", "mm-enter", "mm-mini", "mm-mini-view", "mm-dialog",
                 "mm-drawer", "mm-ghost", "mm-drop", "mm-nodrop", "mm-proposed", "mm-t-acc", "mm-t-gray", "mm-rename"):
        assert f".{name}" in css or f"#dlg.{name}" in css, name
    for tone in ("blue", "green", "orange", "purple", "teal", "red"):
        assert f".mm-t-{tone}" in css, tone


def test_the_svg_is_built_with_attributes_and_classes_only():
    text = read("mindmap.js")
    assert 'role: "tree"' in text and 'role: "treeitem"' in text and "viewBox" in text and "translate(" in text
    assert text.count("textContent") <= 6          # labels go in as text nodes (tspans, h()); the few textContent are words and counts of this file
    assert "tspan" in text and '"title"' in text
    assert "aria-expanded" in text and "aria-level" in text and "tabindex" in text
