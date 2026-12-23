"""MDX notes in the browser (docs/design-mdx.md §2, §6, §7): the source of the wiki scripts is read for what must be
there, and the one pure module that takes the place of every `.md` test (wikipath.js) runs in a JavaScript engine.
What the screen then looks like (tabs by keyboard, colours under a Korean IME, print, a phone, dark) is checked by
hand in a browser: a script that draws needs a document, and none is here."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import static_files

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)

WIKI_SCRIPTS = ("wiki.js", "wikitree.js", "wikiedit.js", "wikiview.js", "wikitext.js", "cite.js", "tablewin.js", "wikishare.js",
                "wikiai.js")

PROBE = r"""
import * as P from "%MODULE%";
const out = {};
out.ext = ["a.md", "a.mdx", "노트/영업/a.mdx", "노트/b.md", "index.md", ".md", ".mdx", "a.MD", "a.mdx.bak", "a", "", null, undefined, "x/.md"].map((p) => P.extOf(p));
out.stem = ["a.md", "a.mdx", "노트/영업/회의.mdx", "노트/b.md", "a.txt", "a", ".mdx", ""].map((p) => P.stemOf(p));
out.page = ["a.md", "a.mdx", "a.txt", "a", "dir/", ".md"].map((p) => P.isPage(p));
out.type = ["a.md", "a.mdx", "a", "dir/b.mdx"].map((p) => P.typeOf(p));
(globalThis.print || console.log)(JSON.stringify(out));
"""


def read(name):
    return static_files()[name]


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_wikipath_answers_what_every_md_test_used_to(tmp_path):
    module = web.STATIC / "wikipath.js"
    path = module.as_uri() if "node" in ENGINE[0] else str(module)
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE.replace("%MODULE%", path), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    got = json.loads(done.stdout.strip().splitlines()[-1])
    assert got["ext"] == [".md", ".mdx", ".mdx", ".md", ".md", "", "", "", "", "", "", "", "", ""]
    assert got["stem"] == ["a", "a", "노트/영업/회의", "노트/b", "a.txt", "a", ".mdx", ""]
    assert got["page"] == [True, True, False, False, False, False]
    assert got["type"] == ["md", "mdx", "md", "mdx"]


def test_the_new_modules_are_served_and_pure():
    files = static_files()
    assert {"wikipath.js", "mdxview.js", "mdx.js"} <= set(files)
    assert not re.search(r"^import\b", files["wikipath.js"], re.M)           # no imports, no document
    assert "document" not in files["wikipath.js"] and "window" not in files["wikipath.js"]
    assert 'from "./wikipath.js"' in files["wiki.js"] and 'from "./mdxview.js"' in files["wiki.js"]


# --- every (a) site of §2 takes `.mdx` too ------------------------------------------------------------

def test_no_wiki_script_tests_for_md_alone():
    """The old tests of a page by its suffix are gone: `.md$`, endsWith(".md"), slice off three characters."""
    for name in WIKI_SCRIPTS:
        text = read(name)
        assert not re.search(r"\\\.md\$/", text) or name == "wikiview.js", name   # `/\.md$/` as a page test
        assert 'endsWith(".md")' not in text, name
        assert ".slice(0, -3)" not in text and "slice(0,-3)" not in text, name
    assert "/\\.md$/" not in read("wikiview.js")
    assert "/\\.mdx?$/i.test(target)" in read("wikiview.js")                    # resolvePage
    assert "\\.mdx?)\\)/g" in read("wikitext.js")                              # PAGE_LINK
    assert "isPage(rel)" in read("tablewin.js") and '".mdx)"' in read("tablewin.js")
    assert "stemOf(item.path)" in read("cite.js")
    assert read("wikiedit.js").count("stemOf(page.path)") >= 3
    assert "stemOf(" in read("wikitree.js") and "isPage(restored.path)" in read("wikitree.js")
    wiki = read("wiki.js")
    assert "isPage(rest.join" in wiki and "stemOf(page.path)" in wiki           # relOf, the empty-page title


def test_resolvePage_tries_the_other_extension():
    text = read("wikiview.js")
    body = text[text.index("export function resolvePage"):text.index("// What a heading says")]
    assert "known.has(path)" in body and 'path.endsWith(".mdx") ? path.slice(0, -1) : `${path}x`' in body


def test_the_tree_marks_an_mdx_note_by_a_word_not_only_a_colour():
    tree, css = read("wikitree.js"), read("wikiedit.css")
    assert 'h("span", { class: "wk-mdxbadge", "aria-hidden": "true" }, "MDX")' in tree
    assert '"MDX 노트"' in tree and 'typeOf(row.p.path) === "mdx"' in tree
    assert ".wk-mdxbadge{" in css


def test_a_new_note_asks_for_its_format_and_the_ai_is_told():
    tree = read("wikitree.js")
    assert '"마크다운" : "MDX"' in tree and 'name: "wt-format"' in tree and 'role: "radiogroup"' in tree
    assert 'format.hidden = !!SYSTEM[where.value]' in tree                      # not offered in a built folder (D3)
    assert "type: chosenFormat()" in tree and 'SYSTEM[where.value] ? "mdx" : "md"' in tree.replace('!SYSTEM', 'SYSTEM') or "!SYSTEM[where.value]" in tree
    assert "type: chosenFormat() }" in tree                                     # also what the AI draft dialog is given
    assert 'type: given.type' in read("wiki.js") and '...(how.type === "mdx" ? { type: "mdx" } : {})' in read("wiki.js")
    ai = read("wikiai.js")
    assert 'opts.type === "mdx" ? { type: "mdx" } : {}' in ai and 'type: job.type === "mdx" ? "mdx" : "md"' in ai


# --- the drawing --------------------------------------------------------------------------------------

def test_the_mdx_drawing_is_text_nodes_and_fixed_tags_only():
    text = read("mdxview.js")
    for banned in ("eval", "Function(", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", 'setAttribute("on',
                   "import(", "dangerouslySetInnerHTML", "srcdoc", ".cssText", 'setAttribute("style"', "localStorage", "window.open"):
        assert banned not in text, banned
    assert "style:" not in text.replace("// ", "") or '"style"' not in text
    # a tag is always a literal; a property name or a prop of the note is never an attribute name
    tags = re.findall(r"\bh\(\s*([^,)\s]+)", text)
    assert tags and all(re.fullmatch(r'"[a-z0-9]+"', tag) for tag in tags), [t for t in tags if not re.fullmatch(r'"[a-z0-9]+"', t)]
    assert not re.search(r"setAttribute\(\s*[^\"\s]", text), "setAttribute with a name that is not a literal"
    assert re.findall(r'setAttribute\(\s*"([^"]+)"', text) == ["aria-pressed", "aria-selected"]
    assert "createElement" not in text and "createElementNS" not in text         # only through h()
    # a note's text reaches the page as a text node (h() child) or through the Markdown drawing, nothing else
    assert "textContent" in text and ".append(" in text and "ctx.runNodes(" in text


def test_the_mdx_drawing_covers_every_component_the_page_can_draw():
    text = read("mdxview.js")
    for name in ("Tabs", "Details", "Accordion", "Steps", "Card", "CardGrid", "Chart"):
        assert f'case "{name}"' in text, name
    assert 'role: "tablist"' in text and 'role: "tab"' in text and 'role: "tabpanel"' in text
    for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
        assert f'"{key}"' in text
    assert "hidden: i !== 0" in text                                            # every panel is in the DOM
    assert "window.drawChart" in text and "```chart" not in text or "chart\\n" in text
    assert 'h("details"' in text and "MDX 알림 ${notes.length}건" in text
    assert "마크다운으로 보기" in text and "원문 보기" in text and '"parse_error"' in text
    assert "wk-mdx-unknown" in text and "mdx.NOTE_WORDS" in text
    assert "mdx.parse(source)" in text and "mdx.lower(" in text


def test_wiki_js_draws_mdx_runs_with_the_pages_own_markdown_drawing():
    text = read("wiki.js")
    assert 'if (typeOf(rel) === "mdx") return renderMdxText(' in text
    run = text[text.index("function renderMdxText"):text.index("function renderParts")]
    assert "markdown.render(blocks, ctxOf(links))" in run and "marked(part.text, rel, knownPages())" in run
    assert "shiftLines(unlink(markdown.parse(source, { wiki: true })), before + part.line)" in run
    assert "partsOf(run)" in run                                                # a long run is drawn in parts
    assert "renderMdx(text, { runNodes, editing: !!extra.live })" in run


def test_an_mdx_note_has_the_same_four_modes_and_component_source_guards():
    wiki = read("wiki.js")
    assert 'const items = [["read", "읽기"], ["block", "편집"], ["edit", "코드편집"], ["split", "나란히편집"]]' in wiki
    assert 'mdx: typeOf(path) === "mdx"' in wiki
    assert 'mdx: !!opts.mdx' in read("wikiedit.js")
    split = wiki[wiki.index("function takeBlocks"):wiki.index("function takeSource")]
    assert '.wk-mdx-opaque' in split and 'edit.ed.gotoLine(' in split
    assert split.index("edit.ed.gotoLine(") < split.index("edit.blocks.open(")


def test_the_editor_colours_the_source_under_a_transparent_text():
    edit, css = read("wikiedit.js"), read("wikiedit.css")
    assert "mdx.tokens(value)" in edit and 'h("pre", { class: "wk-synlayer", "aria-hidden": "true", hidden: true })' in edit
    assert "TOKEN_KINDS = new Set([\"tag\", \"attr\", \"string\", \"expr\", \"comment\", \"esm\", \"fence\"])" in edit
    assert "SYNTAX_MAX = 200_000" in edit and "core.composing()" in edit.split("function drawSyntax")[1].split("}\n  if (syntax)")[0]
    assert 'box.addEventListener("compositionstart", () => { box.removeAttribute("data-syntax")' in edit
    assert ".wk-ed .wk-text[data-syntax]{color:transparent" in css and ".wk-synlayer{" in css
    for kind in ("tag", "attr", "string", "expr", "comment", "esm", "fence"):
        assert f".wk-tok-{kind}{{" in css
    assert "forced-colors:active" in css                                        # a forced palette keeps the text readable


def test_the_toolbar_inserts_the_snippets_of_mdx_js():
    edit = read("wikiedit.js")
    assert 'tool("component", "컴포넌트 넣기"' in edit and "...(opts.mdx ? [" in edit
    assert "mdx.SNIPPETS" in edit and "insertBlock(item.text)" in edit
    more = edit[edit.index("function moreMenu"):edit.index("function fit()")]
    assert "!item.menu" in more and 'button.getAttribute("aria-expanded") !== "true"' in edit
    snippets = read("mdx.js").split("export const SNIPPETS")[1].split("};")[0]
    names = set(re.findall(r'^\s+"?(\w+)"?: ', snippets, re.M))
    assert {"Callout", "Tabs", "Details", "Steps", "Card", "Table", "Chart", "Timeline", "Kanban", "Mermaid", "Image"} <= names


def test_the_convert_actions_ask_the_server_first_and_say_what_changes():
    tree, wiki = read("wikitree.js"), read("wiki.js")
    dialog = tree[tree.index("async function convertDialog"):tree.index("function moveDialog")]
    assert 'dry: true' in dialog and dialog.index("dry: true") < dialog.index("links: linked > 0 ? box.checked : true")
    assert "host.flushUnder" in dialog and "저장하지 못한 글이 있어 형식을 바꾸지 않았습니다." in dialog   # as a rename
    assert "기호 ${num(plan.escaped)}곳 앞에" in dialog and "되돌리려면 이전 버전에서 복원합니다" in dialog
    assert "바뀔 글 보기" in dialog and "item.built" in dialog
    assert 'label: typeOf(p.path) === "mdx" ? "마크다운으로 바꾸기" : "MDX로 바꾸기"' in tree
    assert 'typeOf(page.path) === "mdx" ? "마크다운으로 바꾸기" : "MDX로 바꾸기"' in wiki and "tree.convertPage(" in wiki
    assert "convertPage: (p) => convertDialog(" in tree
    assert 'convert: "형식을 바꾸기 전"' in wiki                                  # the history says why


def test_the_share_dialog_shows_what_the_lowering_said():
    share = read("wikishare.js")
    assert "report.mdx_notes" in share and 'from "./mdx.js"' in share and "NOTE_WORDS" in share


def test_the_css_keeps_every_panel_when_printed_and_a_forced_palette_readable():
    css = read("wikiedit.css")
    assert "@media print{.wk-mdx-notes,.wk-mdx-tablist{display:none}.wk-mdx-panel[hidden]{display:block}" in css
    assert ".wk-mdx-tab[aria-selected=true]" in css and ".wk-mdx-tab:focus-visible" in css
    for banned in ("url(", "@import", "expression("):
        assert banned not in css.split("/* MDX notes")[1]


# --- the drawing, run against a stand-in for the page's DOM -----------------------------------------------------
#
# mdxview.js is copied next to mdx.js with `./ui.js` replaced by a small `h()` that builds plain objects, and every
# Markdown run answered by a marker node: what is drawn natively, what is handed to the Markdown drawing, and what
# text goes where can then be read off the tree it makes.

FAKE_UI = r"""
export class Node {
  constructor(tag, attrs, children) {
    this.tag = tag; this.attrs = attrs || {}; this.children = []; this.hidden = !!this.attrs.hidden; this.listeners = {};
    this.append(...children);
  }
  append(...items) { for (const item of items.flat(9)) if (item !== null && item !== undefined && item !== false) this.children.push(item); }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  focus() { globalThis.focused = this; }
  set textContent(value) { this.children = [String(value)]; }
  set tabIndex(value) { this.attrs.tabindex = String(value); }
}
export const h = (tag, attrs, ...children) => new Node(tag, attrs, children);
"""

DRAW = r"""
import { Node } from "./fakeui.js";
import { renderMdx, noteText } from "./mdxview.js";
import * as mdx from "./mdx.js";
const calls = [];
const ctx = { runNodes: (text, before) => { calls.push([before, text]); return [new Node("md", { before }, [text])]; } };
const ser = (n) => (typeof n === "string" ? n : n.tag === "md" ? `{md@${n.attrs.before}:${n.children[0]}}`
  : `<${n.tag}${Object.entries(n.attrs).filter(([k, v]) => v !== null && v !== undefined && typeof v !== "function" && k !== "class" && !(k === "hidden" && !v)).map(([k, v]) => ` ${k}=${v}`).join("")}>${n.children.map(ser).join("")}</${n.tag}>`);
const find = (n, test, out = []) => { if (typeof n === "string") return out; if (test(n)) out.push(n); n.children.forEach((c) => find(c, test, out)); return out; };
const out = {};
const draw = (src) => renderMdx(src, ctx);

out.callout = ser(draw('<Callout type="tip" title="핵심">\n내용\n</Callout>'));
out.plain = ser(draw("# 제목\n\n본문 문단\n"));

const tabs = draw('<Tabs>\n  <Tab label="가">첫째 내용</Tab>\n  <Tab label="나">둘째 내용</Tab>\n  <Tab>기본</Tab>\n</Tabs>\n');
const buttons = find(tabs, (n) => n.attrs.role === "tab"), panels = find(tabs, (n) => n.attrs.role === "tabpanel");
out.tabs = { labels: buttons.map((b) => b.children[0]), selected: buttons.map((b) => b.attrs["aria-selected"]),
  hidden: panels.map((p) => p.hidden), list: find(tabs, (n) => n.attrs.role === "tablist").length,
  controls: buttons.map((b, i) => b.attrs["aria-controls"] === panels[i].attrs.id && panels[i].attrs["aria-labelledby"] === b.attrs.id) };
buttons[1].attrs.onclick();
out.tabsAfterClick = { selected: buttons.map((b) => b.attrs["aria-selected"]), hidden: panels.map((p) => p.hidden), tab: buttons.map((b) => b.attrs.tabindex) };
let stopped = 0;
buttons[1].attrs.onkeydown({ key: "ArrowRight", preventDefault: () => { stopped += 1; } });
const afterRight = buttons.map((b) => b.attrs["aria-selected"]);
buttons[2].attrs.onkeydown({ key: "Home", preventDefault: () => { stopped += 1; } });
const afterHome = buttons.map((b) => b.attrs["aria-selected"]);
buttons[0].attrs.onkeydown({ key: "ArrowLeft", preventDefault: () => { stopped += 1; } });
buttons[0].attrs.onkeydown({ key: "x", preventDefault: () => { stopped += 100; } });
out.tabsKeys = { afterRight, afterHome, afterLeft: buttons.map((b) => b.attrs["aria-selected"]), stopped };
out.tabsMixed = ser(draw("<Tabs>\n  <Tab label=\"가\">내용</Tab>\n\n  바깥 글\n</Tabs>\n"));

out.details = ser(draw('<Details summary="자세히 보기">\n  본문 글\n</Details>\n'));
out.detailsChild = ser(draw("<details>\n<summary>요약 글</summary>\n\n본문\n\n</details>\n"));
out.detailsDefault = ser(draw("<Accordion>\n  안쪽\n</Accordion>\n"));
out.steps = ser(draw('<Steps>\n  <Step title="하나">\n    설명 하나\n  </Step>\n  <Step title="둘">\n    설명 둘\n  </Step>\n</Steps>\n'));
out.stepsBare = ser(draw("<Steps>\n  그냥 글\n</Steps>\n"));
out.card = ser(draw('<Card title="제목" href="https://example.com">\n  설명\n</Card>\n'));
out.cardUnsafe = ser(draw('<Card title="제목" href="javascript:alert(1)">\n  설명\n</Card>\n'));
out.grid = ser(draw('<CardGrid>\n<Card title="가">\n하나\n</Card>\n<Card title="나">\n둘\n</Card>\n</CardGrid>\n'));
out.unknown = ser(draw('앞\n\n<Mystery foo="bar">\n안쪽 글\n</Mystery>\n\n뒤\n'));
out.esm = ser(draw('import Foo from "./foo"\n\n본문\n'));
out.comment = ser(draw("{/* 감춤 */}\n\n<!-- 이것도 -->\n\n본문\n"));
out.notes = ser(draw('<Mystery />\n\n<Card title="x" onClick={alert(1)} />\n\n{1 + 1}\n')).split("</details>")[0];
out.expr = ser(draw('{"문자열"}\n\n{1 + 1}\n'));
out.table = ser(draw('<Table>\n```csv\n이름,값\n가,1\n```\n</Table>\n'));
out.inline = ser(draw("문장 <Badge>새로움</Badge> 안에\n"));

// a chart: drawn by chart.js when it is there, else the table of the lowered Markdown
const chartSource = '<Chart type="line" title="월별">\n```csv\n월,매출\n1월,10\n2월,20\n```\n</Chart>\n';
const dataChart = '<Chart type="bar" title="막대" data={[{ "월": "1월", "매출": 10, "비용": 4 }, { "월": "2월", "매출": 20, "비용": 6 }]} />\n';
const xs = '<Chart x={["a", "b"]} series={[{ name: "s", values: [1, 2] }]} />\n';
globalThis.window = {};
out.chartWithout = ser(draw(dataChart)).slice(0, 80);
globalThis.window = { drawChart() {} };
const fenced = (src) => { calls.length = 0; draw(src); return calls.map(([b, t]) => t); };
out.chartDraws = fenced(dataChart).map((t) => t.split("\n")[0]);
const spec = JSON.parse(fenced(dataChart)[0].split("\n")[1]);
out.chartSpec = spec;
out.chartX = JSON.parse(fenced(xs)[0].split("\n")[1]);
out.chartCsv = fenced(chartSource)[0].split("\n")[0];   // not readable data here: the table of the lowered text
out.chartTick = fenced('<Chart x={["a`` ```"]} series={[{ name: "s", values: [1] }]} />\n')[0].split("\n")[0];

// a parse error: the source with the line, plain Markdown on demand
const failed = draw("앞 글\n\n<Callout>\n닫지 않음\n");
const toggle = find(failed, (n) => n.tag === "button")[0];
out.failed = { start: ser(failed).slice(0, 200), button: toggle.children[0] };
toggle.listeners.click();
out.failedRaw = { button: toggle.children[0], pressed: toggle.attrs["aria-pressed"], pre: find(failed, (n) => n.tag === "pre").length };
toggle.listeners.click();
out.failedBack = { button: toggle.children[0], pre: find(failed, (n) => n.tag === "pre").length };

// attack text: nothing becomes an element the note named
const attack = draw('<script>alert(1)</script>\n\n<Tabs>\n<Tab label="<img src=x onerror=alert(1)>">x</Tab>\n</Tabs>\n\n<Card title="<b>t</b>" onClick={x} style={{a:1}} />\n');
out.attackTags = [...new Set(find(attack, () => true).map((n) => n.tag))].sort();
out.attackLabel = find(attack, (n) => n.attrs.role === "tab").map((n) => n.children[0]);
out.attackAttrs = [...new Set(find(attack, () => true).flatMap((n) => Object.keys(n.attrs)))].sort();
out.word = [noteText({ code: "unknown_component", name: "Foo", line: 3 }), noteText({ code: "unsafe_prop", name: "onClick", line: 2 }),
  noteText({ code: "expr", detail: "1 + 1", line: 5 }), noteText({ code: "esm", line: 1 }), noteText({ code: "parse_error", line: 7 }), noteText({ code: "weird", line: 4 })];
(globalThis.print || console.log)(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def drawn(tmp_path_factory):
    if ENGINE is None:
        pytest.skip("no JavaScript engine here")
    folder = tmp_path_factory.mktemp("mdxview")
    (folder / "fakeui.js").write_text(FAKE_UI, encoding="utf-8")
    (folder / "schedule.js").write_text((web.STATIC / "schedule.js").read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "mdx.js").write_text((web.STATIC / "mdx.js").read_text(encoding="utf-8"), encoding="utf-8")
    view = (web.STATIC / "mdxview.js").read_text(encoding="utf-8")
    assert 'from "./ui.js"' in view
    (folder / "mdxview.js").write_text(view.replace('from "./ui.js"', 'from "./fakeui.js"'), encoding="utf-8")
    (folder / "probe.mjs").write_text(DRAW, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(folder / "probe.mjs")], capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=folder)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_markdown_runs_and_callouts_go_to_the_markdown_drawing(drawn):
    assert drawn["plain"] == "<div>{md@0:# 제목\n\n본문 문단}</div>"
    assert drawn["callout"].startswith("<div>{md@0:> [!tip] 핵심") and "내용" in drawn["callout"]
    assert "<script" not in drawn["callout"]


def test_tabs_are_real_tabs(drawn):
    tabs = drawn["tabs"]
    assert tabs["labels"] == ["가", "나", "탭 3"] and tabs["selected"] == ["true", "false", "false"]
    assert tabs["hidden"] == [False, True, True] and tabs["list"] == 1 and tabs["controls"] == [True, True, True]
    assert drawn["tabsAfterClick"] == {"selected": ["false", "true", "false"], "hidden": [True, False, True], "tab": ["-1", "0", "-1"]}
    keys = drawn["tabsKeys"]
    assert keys["afterRight"] == ["false", "false", "true"] and keys["afterHome"] == ["true", "false", "false"]
    assert keys["afterLeft"] == ["false", "false", "true"] and keys["stopped"] == 3     # an unrelated key is left alone
    assert "tablist" not in drawn["tabsMixed"]                                          # a Tabs with other children: its lowering


def test_details_steps_and_cards_are_built_natively(drawn):
    assert drawn["details"].startswith("<div><details><summary>자세히 보기</summary>{md@") and "본문 글" in drawn["details"]
    assert drawn["detailsChild"].startswith("<div><details><summary>요약 글</summary>") and "본문" in drawn["detailsChild"]
    assert drawn["detailsDefault"].startswith("<div><details><summary>자세히</summary>")
    assert drawn["steps"].startswith("<div><ol><li><strong>하나</strong>") and "<strong>둘</strong>" in drawn["steps"]
    assert "<ol>" not in drawn["stepsBare"] and "그냥 글" in drawn["stepsBare"]
    assert "[제목](https://example.com)" in drawn["card"] and "설명" in drawn["card"]
    assert "javascript:" not in drawn["cardUnsafe"] and "**제목**" in drawn["cardUnsafe"]   # an unsafe address is no link
    assert drawn["grid"].startswith("<div><div>") and "**가**" in drawn["grid"] and "**나**" in drawn["grid"]


def test_what_the_page_cannot_draw_is_said_not_hidden(drawn):
    assert "지원하지 않는 컴포넌트: <Mystery>" in drawn["unknown"] and "안쪽 글" in drawn["unknown"] and "<pre><code>" in drawn["unknown"]
    assert drawn["unknown"].index("{md@0:앞}") < drawn["unknown"].index("wk-mdx-unknown") < drawn["unknown"].index("{md@6:뒤}")
    assert "<details><summary>import: 실행하지 않음</summary><pre><code>import Foo from" in drawn["esm"] and "본문" in drawn["esm"]
    assert "감춤" not in drawn["comment"] and "이것도" not in drawn["comment"] and "본문" in drawn["comment"]
    assert drawn["notes"].startswith("<div><details data-key=wk-mdx-notes><summary>MDX 알림 3건</summary>")
    assert "지원하지 않는 컴포넌트: <Mystery>" in drawn["notes"] and "안전하지 않은 속성 제외: onClick" in drawn["notes"]
    assert "계산하지 않은 식: {1 + 1}" in drawn["notes"]
    assert "`{1 + 1}`" in drawn["expr"] and "문자열" in drawn["expr"]


def test_a_table_and_an_inline_component_go_through_the_lowered_markdown(drawn):
    assert drawn["table"].startswith("<div>{md@0:| 이름 | 값 |") and "| 가 | 1 |" in drawn["table"]
    assert drawn["inline"] == "<div>{md@0:문장 `새로움` 안에}</div>"      # an inline component is drawn as code (design D7)


def test_a_chart_is_drawn_by_chartjs_when_there_is_one_else_a_table(drawn):
    assert "| 월 | 매출 | 비용 |" in drawn["chartWithout"]                            # no chart.js: the table of the lowered text
    assert drawn["chartDraws"] == ["```chart"]
    assert drawn["chartSpec"] == {"type": "bar", "title": "막대", "x": ["1월", "2월"],
                                  "series": [{"name": "매출", "values": [10, 20]}, {"name": "비용", "values": [4, 6]}]}
    assert drawn["chartX"] == {"type": "bar", "title": "", "x": ["a", "b"], "series": [{"name": "s", "values": [1, 2]}]}
    assert drawn["chartCsv"] == "**월별**"                                                # csv data: the lowered title and table
    assert drawn["chartTick"] == "````chart"                                              # longer than any run inside the data


def test_a_page_that_cannot_be_read_is_still_shown(drawn):
    assert "MDX로 읽지 못했습니다 (3번째 줄)" in drawn["failed"]["start"] and "닫지 않음" in drawn["failed"]["start"]
    assert drawn["failed"]["button"] == "마크다운으로 보기"   # the source first, with the line (owner's rule)
    assert drawn["failedRaw"] == {"button": "원문 보기", "pressed": "false", "pre": 0}
    assert drawn["failedBack"] == {"button": "마크다운으로 보기", "pre": 1}


def test_nothing_a_note_says_becomes_an_element_or_an_attribute(drawn):
    assert set(drawn["attackTags"]) <= {"button", "div", "md", "details", "summary", "ul", "li", "strong", "ol", "pre", "code"}
    assert not {"script", "img", "b", "a", "style", "iframe"} & set(drawn["attackTags"])
    assert drawn["attackLabel"] == ["<img src=x onerror=alert(1)>"]                       # text, as typed
    assert not [a for a in drawn["attackAttrs"] if a.startswith("on") and a not in ("onclick", "onkeydown")]
    assert "style" not in drawn["attackAttrs"]


def test_the_words_of_the_notes(drawn):
    assert drawn["word"] == ["지원하지 않는 컴포넌트: <Foo> · 3번째 줄", "안전하지 않은 속성 제외: onClick · 2번째 줄",
                             "계산하지 않은 식: {1 + 1} · 5번째 줄", "import·export 줄: 실행하지 않음 · 1번째 줄",
                             "MDX로 읽지 못했습니다 (7번째 줄)", "weird · 4번째 줄"]


def test_share_counts_and_error_lines_read_well():
    """The share dialog counts notes by code, so a note's per-note parts (%name%, {%detail%}, the line) are left out;
    an `.mdx` page keeps its line numbers when the title heading is not drawn, so a parse error names the editor's line."""
    share = (Path(web.__file__).parent / "static" / "wikishare.js").read_text(encoding="utf-8")
    assert "const noteWord = " in share and "${noteWord(code)}" in share and "NOTE_WORDS?.[code] ?? code} " not in share
    page = (Path(web.__file__).parent / "static" / "wiki.js").read_text(encoding="utf-8")
    assert 'typeOf(page?.path ?? "") === "mdx" && lines.length < raw.length' in page
