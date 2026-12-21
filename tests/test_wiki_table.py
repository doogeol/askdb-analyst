"""One wiki table in a window of its own: the link under each table, the page it opens (`/?table`), and which table
"number n" is. The window itself is checked in a browser; the numbering runs here where there is a JavaScript engine."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import static_files
from test_web import client

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)


def test_the_table_window_is_served_to_a_signed_in_browser_only(tmp_path):
    with client(tmp_path, signed_in=False) as c:
        page = c.get("/?table").text
        assert "<script" not in page and "tablewin" not in page and 'class="solo"' in page
    with client(tmp_path) as c:
        reply = c.get("/?table")
        assert reply.status_code == 200 and 'src="/static/tablewin.js"' in reply.text
        assert reply.headers["content-security-policy"] == web.HEADERS["Content-Security-Policy"]
        assert reply.headers["cache-control"] == "no-store"
        assert 'src="/static/app.js"' in c.get("/").text  # the app's own address is as before
        # a reload or a saved address of the window is a navigation of the person's own, as to `/`
        assert c.get("/?table", headers={"Sec-Fetch-Site": "none"}).status_code == 200
        assert c.get("/?table", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_the_table_window_loads_little_and_changes_nothing():
    read = static_files()
    page, window = read["table.html"], read["tablewin.js"]
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page)) and not re.search(r"style=|<style|https?://", page)
    for name in ("app.css", "chat.css", "wiki.css", "tablewin.css"):
        assert f'href="/static/{name}"' in page
    # one read of the saved page (and the listing for links): no write, no timer, nothing of the app's machinery
    assert window.count("fetch(") == 1 and "fetch(path)" in window
    for banned in ("POST", "PUT", "DELETE", "method:", "setTimeout", "setInterval", "sendBeacon", "token"):
        assert banned not in window, banned
    assert not re.search(r"from \"\./(app|wiki)\.js\"", window)


def test_a_link_stands_under_the_tables_of_the_reading_and_the_split_view():
    read = static_files()
    wiki, text = read["wiki.js"], read["wikitext.js"]
    assert '"표만 새 창에서 보기"' in text and 'target: "_blank", rel: "noopener"' in text
    assert 'linkTables(reader, page.path);' in wiki
    assert "linkTables(renderEditing(edit, value, true), edit.path," in wiki   # 나란히
    assert '/^##\\s+근거\\s*$/m.test(value) ? value.split("\\n") : null' in wiki   # the lines when 근거 may be there
    assert "renderEditing(edit, unmarked(value))," in wiki                      # not the 편집 blocks
    assert "`/?table#${given}`" in wiki    # project, path and number stay after the `#`
    css = read["wikiedit.css"]
    assert "@media print{.md .wk-tblopen{display:none}}" in css and "min-height:44px" in css
    assert ".wk-tblopen" in read["wikifind.js"]  # 찾기 does not find the link's words


PAGE = """---
title: 표 모음
---
# 표 모음

| 첫째 | 링크 |
|---|---|
| a | [[영업/x\\|보기]] [y](y.md) |

> [!note] 안
> | 둘째 |
> |---|
> | b |

> | 셋째 |
> |---|
> | c |

- 항목
  | 넷째 |
  |---|
  | d |

```
| 코드 |
|---|
```

## 근거

1. 문서 1행

| 근거표 |
|---|
| z |

## 다음

| 다섯째 |
|---|
| e |

## 메모

| 여섯째 |
|---|
| f |
"""


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_table_numbers_count_what_the_reading_view_draws(tmp_path):
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import {{ tablesOf }} from {json.dumps((web.STATIC / 'wikitext.js').as_uri() if 'node' in ENGINE[0] else str(web.STATIC / 'wikitext.js'))};\n"
        f"const found = tablesOf({json.dumps(PAGE)}, '표 모음', 'a.md', new Set(['y.md']));\n"
        "(globalThis.print || console.log)(JSON.stringify(found.map((t) => [t.block.head[0][0].text, t.links.map((l) => l.path),\n"
        "  t.block.rows[0].at(-1).map((n) => n.type)])));\n", encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    tables = json.loads(done.stdout)
    assert [head for head, _, _ in tables] == ["첫째", "둘째", "셋째", "넷째", "다섯째", "여섯째"]
    assert tables[0][1] == ["y.md"] and "wikilink" in tables[0][2] and "code" in tables[0][2]


# Headings that read "근거" but are not the evidence lines `evidenceRange` cuts out: a link under every table after
# them still opened the table it was numbered for (a link under E1 opened B1, and B1, C1, D1, F1, G1 had none).
HEADINGS = """# 표 시험

| A1 |
|---|

# 근거

| B1 |
|---|

## 근거 ##

| C1 |
|---|

> ## 근거
>
> | D1 |
> |---|

## 근거

1. 문서

| EV |
|---|

## 다음

| E1 |
|---|

## 근거

| F1 |
|---|

## **근거**

| G1 |
|---|
"""


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_the_links_number_the_tables_as_the_window_counts_them(tmp_path):
    # A stand-in for the few DOM calls tableLinks makes. The preview's tables carry the `data-line` of their block,
    # as markdown.render draws them; one table of the 읽기 view stands inside the evidence rows.
    static = web.STATIC
    url = (lambda name: json.dumps((static / name).as_uri() if "node" in ENGINE[0] else str(static / name)))
    probe = tmp_path / "links.mjs"
    probe.write_text(f"""
const made = () => ({{ attrs: {{}}, kids: [], setAttribute(k, v) {{ this.attrs[k] = String(v); }}, addEventListener() {{}},
  append(...k) {{ this.kids.push(...k); }} }});
globalThis.document = {{ createElement: made, createElementNS: made, addEventListener() {{}} }};
globalThis.addEventListener = () => {{}};
const {{ tableLinks, tablesOf }} = await import({url("wikitext.js")});
const markdown = await import({url("markdown.js")});
const text = {json.dumps(HEADINGS)};
const say = globalThis.print || console.log;
function fake(head, line, inside = null) {{
  const node = {{ head, line, links: [], closest: (sel) => (sel.includes(".wk-evidence") ? inside : (line ? node : null)),
    getAttribute: (k) => (k === "data-line" ? String(line) : null), after(a) {{ node.links.push(a.attrs.href); }} }};
  return node;
}}
const walk = (blocks, out) => {{ for (const b of blocks) {{ if (b.type === "table") out.push(fake(b.head[0][0].text, b.line));
  for (const inner of b.blocks || []) walk([inner], out); }} return out; }};
const run = (nodes, lines) => {{
  tableLinks({{ querySelectorAll: () => nodes }}, {{ address: (n) => n, press() {{}}, lines }});
  return nodes.filter((n) => n.links.length).map((n) => [n.head, n.links[0]]);
}};
const preview = run(walk(markdown.parse(text, {{ wiki: true }}), []), text.split("\\n"));
const window = tablesOf(text, "표 시험", "a.md", new Set()).map((t) => t.block.head[0][0].text);
const read = run(window.map((head) => fake(head, 0)).concat([fake("EV", 0, {{}})]), null);
say(JSON.stringify({{ preview, window, read }}));
""", encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    found = json.loads(done.stdout)
    assert found["window"] == ["A1", "B1", "C1", "D1", "E1", "F1", "G1"]
    numbered = [[head, str(n)] for n, head in enumerate(found["window"], 1)]
    assert found["preview"] == numbered    # the evidence table EV, drawn as text there, has no link
    assert found["read"] == numbered       # nor in the 읽기 view, where it stands in the evidence rows


def run_script(tmp_path, modules: dict, body: str):
    """`body` with the named exports of static modules imported; what it prints, as JSON."""
    node = "node" in ENGINE[0]
    head = "".join(f"import {{ {names} }} from {json.dumps((web.STATIC / name).as_uri() if node else str(web.STATIC / name))};\n"
                   for name, names in modules.items())
    probe = tmp_path / "probe.mjs"
    probe.write_text(head + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_rows_and_columns_move_without_touching_the_cells(tmp_path):
    # the second body row has a cell more than the head, and no outer bars stand on the first
    table = "| a | b |\n|:--|---|\nc\\|d | e\n| f | g | extra |"
    found = run_script(tmp_path, {"wikitable.js": "change"}, f"""
const t = {json.dumps(table)};
const at = (s) => t.indexOf(s);
const kinds = ["rowAbove", "rowBelow", "rowDelete", "rowUp", "rowDown", "colLeft", "colRight", "colDelete",
  "colMoveLeft", "colMoveRight", "center"];
const out = Object.fromEntries(kinds.map((k) => [k, change(t, at("e"), k)?.text ?? null]));
out.none = change("그냥 글", 0, "rowBelow");
(globalThis.print || console.log)(JSON.stringify(out));
""")
    assert found["rowAbove"] == "| a | b |\n|:--|---|\n|  |  |\nc\\|d | e\n| f | g | extra |"
    assert found["rowBelow"] == "| a | b |\n|:--|---|\nc\\|d | e\n|  |  |\n| f | g | extra |"
    assert found["rowDelete"] == "| a | b |\n|:--|---|\n| f | g | extra |"
    assert found["rowUp"].startswith("c\\|d | e\n|:--|---|\n| a | b |")
    assert found["colLeft"] == "| a |  | b |\n|:--| --- |---|\nc\\|d |  | e\n| f |  | g | extra |"
    assert found["colDelete"] == "| a |\n|:--|\n|c\\|d |\n| f | extra |"
    assert found["colMoveLeft"] == "| b | a |\n|---|:--|\n e|c\\|d \n| g | f | extra |"
    assert found["colMoveRight"] is None and found["none"] is None
    assert found["center"] == "| a | b |\n|:--| :---: |\nc\\|d | e\n| f | g | extra |"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_pasted_html_becomes_markdown_or_nothing(tmp_path):
    web_page = ("<html><head><style>p{}</style></head><body><h2>제목</h2><p>첫 <b>굵은</b> 글과 <a href='https://a.example/x'>링크</a></p>"
                "<ul><li>하나<ul><li><em>둘</em></li></ul></li></ul><ol><li>셋</li></ol>"
                "<table><tr><th>이름</th><th>값</th></tr><tr><td>a|b</td><td>1</td></tr></table>"
                "<pre>x = 1\n  y</pre><script>alert(1)</script><p>&lt;b&gt; [1] * 2</p></body></html>")
    word = ('<p class=MsoListParagraph style="mso-list:l0 level1 lfo1"><![if !supportLists]><span>·&nbsp; </span><![endif]>항목</p>'
            '<p class=MsoListParagraph style="mso-list:l0 level2 lfo1"><![if !supportLists]><span>1.</span><![endif]>아래 <b>글</b></p>')
    cases = {"web": [web_page, "제목 첫 굵은 글과 링크 하나 둘 셋 이름 값 a|b 1 x = 1 y <b> [1] * 2"],
             "word": [word, "·\t항목\n1.\t아래 글"],
             "lost": ["<p><b>one</b></p>", "one two"], "bare": ["<div><span>x</span></div>", "x"],
             "sheet": ['<meta name="google-sheets-html-origin"><table><tr><td>1</td></tr></table>', "1"],
             "docs": ['<b style="font-weight:normal"><p><span style="font-weight:700">굵</span> 보통</p></b>', "굵 보통"],
             "script": ["<p><b>a</b><a href='javascript:x()'>b</a><img src='data:x' alt='c'></p>", "a b"]}
    found = run_script(tmp_path, {"wikimd.js": "htmlToMarkdown"}, f"""
const cases = {json.dumps(cases)};
const out = Object.fromEntries(Object.entries(cases).map(([k, [html, plain]]) => [k, htmlToMarkdown(html, plain)]));
(globalThis.print || console.log)(JSON.stringify(out));
""")
    assert found["web"] == ("## 제목\n\n첫 **굵은** 글과 [링크](https://a.example/x)\n\n- 하나\n  - *둘*\n\n1. 셋\n\n"
                            "| 이름 | 값 |\n| --- | --- |\n| a\\|b | 1 |\n\n```\nx = 1\n  y\n```\n\n<b> \\[1\\] \\* 2")
    assert found["word"] == "- 항목\n  1. 아래 **글**"
    assert found["lost"] is None and found["bare"] is None and found["sheet"] is None
    assert found["docs"] == "**굵** 보통"
    assert found["script"] == "**a**bc"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_pasted_html_with_many_open_tags_and_stray_closes_is_read_at_once(tmp_path):
    # Thousands of open tags followed by thousands of closes (or implied closes) of tags that are not open walked
    # the whole stack each time: a paste of ~1 MB froze the tab for half a minute.
    found = run_script(tmp_path, {"wikimd.js": "htmlToMarkdown"}, """
const cases = {
  stray: "<b>a</b>" + "<span>".repeat(150000) + "</q>".repeat(100000),
  implied: "<b>a</b><li><ul>" + "<span>".repeat(150000) + "<li/>".repeat(100000),
  voids: "<b>a</b>" + "<span>".repeat(150000) + "<td/>".repeat(100000) + "<hr>".repeat(100000),
};
const out = {};
for (const [k, html] of Object.entries(cases)) {
  const t = Date.now();
  out[k] = [htmlToMarkdown(html, "a"), Date.now() - t];
}
out.normal = htmlToMarkdown("<ul><li>one<li>two<ul><li>in</ul><li>three</ul><p>p1<p>p2", "one two in three p1 p2");
(globalThis.print || console.log)(JSON.stringify(out));
""")
    for k in ("stray", "implied", "voids"):
        assert found[k][1] < 3000, (k, found[k][1])
    assert found["normal"] == "- one\n- two\n  - in\n- three\n\np1\n\np2"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_a_block_is_turned_and_moved_without_losing_words(tmp_path):
    found = run_script(tmp_path, {"wikimd.js": "turnInto, reorder"}, """
const text = "# 제목\\n\\n하나\\n\\n둘\\n\\n<!-- m -->\\n\\n셋";
const at = (w) => [text.indexOf(w), text.indexOf(w) + w.length];
const ranges = [at("하나"), at("둘"), at("셋")];
const run = (i, j) => { const n = reorder(text, ranges, i, j); return n && text.slice(0, n.at) + n.ins + text.slice(n.at + n.del.length); };
(globalThis.print || console.log)(JSON.stringify({
  swap: run(1, 0), stuck: run(2, 1), same: run(0, 0),
  task: turnInto("- [x] a\\n- b", "task"), ol: turnInto("## a\\nb", "ol"), p: turnInto("- a\\n- b", "p"),
  h: turnInto("> [!note] 알림\\n> 내용", "h2"), code: turnInto("a ``` b", "code"), back: turnInto("```py\\nx\\n```", "p"),
  callout: turnInto("a\\nb", "callout"), quote: turnInto("> a", "p"),
}));
""")
    assert found["swap"] == "# 제목\n\n둘\n\n하나\n\n<!-- m -->\n\n셋"
    assert found["stuck"] is None and found["same"] is None
    assert found["task"] == "- [x] a\n- [ ] b" and found["ol"] == "1. a\n2. b" and found["p"] == "a\n\nb"
    assert found["h"] == "## 알림\n내용" and found["quote"] == "a" and found["callout"] == "> [!note]\n> a\n> b"
    assert found["code"] == "````\na ``` b\n````" and found["back"] == "x"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_the_screen_keeps_a_paragraphs_indent(tmp_path):
    text = "　　첫 문단\n　둘째 줄\n\n- 목록\n\n　　뒤의 문단\n"
    found = run_script(tmp_path, {"markdown.js": "parse", "wikimd.js": "isProse, indented, turnInto"}, f"""
const blocks = parse({json.dumps(text)}, {{ wiki: true }});
(globalThis.print || console.log)(JSON.stringify({{
  drawn: blocks.map((b) => [b.type, (b.inline || []).map((n) => n.text || (n.type === "br" ? "\\n" : "")).join("")]),
  prose: ["글", "- 글", "# 글", "> 글", "| 글 |", "```", "1. 글", ""].map(isProse),
  level: [indented("글", false), indented("\\u3000글", true), indented("글", true)], p: turnInto("\\u3000글", "p"),
}}));
""")
    assert found["drawn"][0] == ["paragraph", "　　첫 문단\n　둘째 줄"]
    assert [kind for kind, _ in found["drawn"]] == ["paragraph", "list", "paragraph"]
    assert found["drawn"][2][1] == "　　뒤의 문단"
    assert found["prose"] == [True] + [False] * 7
    assert found["level"] == ["　글", "글", "글"] and found["p"] == "　글"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_the_table_dialog_keeps_cells_beyond_the_heads_columns(tmp_path):
    """A row with more cells than the head lost them when the grid was applied."""
    table = "| a | b |\n|:--|---|\n| c | d | 남는 칸 | 또 |\n| e |\n| f | g |  |"
    found = run_script(tmp_path, {"wikitable.js": "find, format"}, f"""
const got = find({json.dumps(table)}, 0);
(globalThis.print || console.log)(JSON.stringify({{ rows: got.rows, align: got.align, text: format(got.rows, got.align),
  big: find("|a|\\n|---|\\n" + "|x".repeat(13) + "|", 0).big }}));
""")
    assert found["rows"] == [["a", "b"], ["c", "d", "남는 칸", "또"], ["e", ""], ["f", "g"]] and found["big"]
    assert found["align"] == ["left", ""]
    assert found["text"] == ("| a | b |  |  |\n| :--- | --- | --- | --- |\n| c | d | 남는 칸 | 또 |\n"
                             "| e |  |  |  |\n| f | g |  |  |")
    # what the grid starts from is every one of those columns
    source = (web.STATIC / "wikitable.js").read_text(encoding="utf-8")
    assert "Math.max(aligned.length, ...given.map((row) => row.length))" in source


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_arrows_step_through_the_cells_and_past_the_edges(tmp_path):
    found = run_script(tmp_path, {"wikitable.js": "arrowStep"}, """
const at = (key, row, col, start = 0, end = start, more = {}) =>
  arrowStep(key, { row, col, rows: 2, cols: 3, start, end, length: 4, ...more });
(globalThis.print || console.log)(JSON.stringify([
  at("ArrowDown", 0, 1, 2), at("ArrowUp", 1, 1, 2), at("ArrowRight", 0, 2, 4), at("ArrowLeft", 1, 0),
  at("ArrowUp", 0, 1), at("ArrowDown", 1, 1), at("ArrowLeft", 0, 0), at("ArrowRight", 1, 2, 4),
  at("ArrowRight", 0, 0, 2), at("ArrowLeft", 0, 1, 0, 4), at("ArrowUp", 1, 1, 2, 2, { top: false }),
  at("ArrowDown", 0, 1, 2, 2, { bottom: false }), at("Home", 0, 0),
]));
""")
    cell = lambda row, col, caret: {"row": row, "col": col, "caret": caret}
    assert found[:4] == [cell(1, 1, "start"), cell(0, 1, "end"), cell(1, 0, "start"), cell(0, 2, "end")]
    up, down = {"leave": "up", "caret": "end"}, {"leave": "down", "caret": "start"}
    assert found[4:8] == [up, down, up, down]
    assert found[8:] == [None] * 5


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_merged_spreadsheet_paste_keeps_column_positions_and_ordinary_blanks(tmp_path):
    html = ('<html xmlns:x="urn:schemas-microsoft-com:office:excel"><table>'
            '<tr><td rowspan=2>부서</td><td colspan="2">상반기</td><td rowspan="2">비고</td></tr>'
            '<tr><td>1월</td><td>2월</td></tr><tr><td rowspan=2>기획</td><td>0</td><td>20</td><td></td></tr>'
            '<tr><td>11</td><td>21</td><td>진행|중</td></tr><tr><td></td><td>12</td><td></td><td>완료</td></tr>'
            '</table></html>')
    plain = "부서\t상반기\t\t비고\r\n\t1월\t2월\t\r\n기획\t0\t20\t\r\n\t11\t21\t진행|중\r\n\t12\t\t완료\r\n"
    found = run_script(tmp_path, {"wikimd.js": "htmlToMarkdown"}, f"""
const html = {json.dumps(html)}, text = {json.dumps(plain)};
const run = (s) => htmlToMarkdown(s, text);
(globalThis.print || console.log)(JSON.stringify([run(html), run(html.replace('rowspan=2', 'rowspan=99999999')),
  run(html.replace('11', '99')), run(html.replace('urn:schemas-microsoft-com:office:excel',''))]));
""")
    expected = ("| 부서 | 상반기 / 1월 | 상반기 / 2월 | 비고 |\n| --- | --- | --- | --- |\n"
                "| 기획 | 0 | 20 |  |\n| 기획 | 11 | 21 | 진행\\|중 |\n|  | 12 |  | 완료 |")
    assert found == [expected, None, None, expected]


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_wiki_picture_edges_corners_zoom_and_original_size(tmp_path):
    result = run_script(tmp_path, {"wikiimage.js": "scan, rewrite, dragWidth"}, """
const source = "![캡처|3840](../assets/00000000000000000000.png)";
const pic = scan(source, "노트/설명.md")[0];
const width = (edge, dx, dy) => dragWidth(edge, 400, 200, dx, dy);
(globalThis.print || console.log)(JSON.stringify([
  rewrite(pic, {width: 12000}), rewrite(pic, {width: null}),
  ["e","w","n","s","nw","ne","sw","se"].map(k =>
    width(k, k.includes("w") ? -60 : 60, k.includes("n") ? -30 : 30)),
  width("s",0,-40), width("e",-500,0), width("se",50000,25000)
]));
""")
    assert "캡처|12000]" in result[0] and "캡처]" in result[1]
    assert result[2:] == [[460] * 8, 320, 40, 12000]


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_chat_clipboard_uses_cells_without_inserting_markup_or_the_excel_picture(tmp_path):
    got = run_script(tmp_path, {"pictures.js": "pasted, split"}, r"""
const copy = (text, html, files = []) => {
  const data = { files, getData: (kind) => kind === "text/plain" ? text : html };
  const found = pasted(data);
  return found.table ? split(found.table).tables[0].rows : found;
};
const image = [{type:"image/png"}];
const excel = '<table><tr><th rowspan="2">분류</th><th colspan="2">실적</th></tr>'
  + '<tr><th>수량</th><th>금액</th></tr><tr><td rowspan="2">서울</td><td>0</td><td></td></tr>'
  + '<tr><td>3</td><td>1,000</td></tr></table>';
const page = '<table><tr><th>도시</th><th>값</th></tr><tr><td><b>가|나</b></td>'
  + '<td><img src="skip"><script>skip()</script>0</td></tr></table>';
(globalThis.print || console.log)(JSON.stringify([
  copy("분류\t실적\t\r\n\t수량\t금액\r\n서울\t0\t\r\n\t3\t1,000", excel, image),
  copy("도시 값\n가|나 0", page), copy("", page, image),
  copy("제목\t금액\n\"두\n줄\"\t0", ""), copy("\t코드\n\t다음", ""),
  copy("문장\n도시 값\n가|나 0", page), copy("", "<p>문장</p>" + page),
  copy("", '<img src="shot">', image), copy("a\tb", "<table><tr><td>a<td>b</tr></table>"),
  copy("단어", "<table><tr><td>단어</td></tr></table>"),
  copy("항목\n하나", "<table><tr><th>항목</th></tr><tr><td>하나</td></tr></table>"),
  copy("가\t나\n1\t2", page)
]));
""")
    assert got[0] == [["분류", "실적 / 수량", "실적 / 금액"], ["서울", "0", ""], ["서울", "3", "1,000"]]
    assert got[1] == got[2] == [["도시", "값"], ["가|나", "0"]]
    assert got[3] == [["제목", "금액"], ["두 줄", "0"]]
    assert got[4:7] == [{}, {}, {}]
    assert got[7] == {"files": [{"type": "image/png"}]}
    assert got[8:] == [[["a", "b"]], {}, [["항목"], ["하나"]], [["가", "나"], ["1", "2"]]]


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_chat_paste_respects_the_selection_and_does_not_truncate_an_overlong_table(tmp_path):
    got = run_script(tmp_path, {"pictures.js": "insert, split"}, r"""
globalThis.Event = class {};
const box = {value:"질문교체", selectionStart:2, selectionEnd:4, getAttribute:()=>100,
  setRangeText(s, a, b) { this.value = this.value.slice(0,a) + s + this.value.slice(b); }, dispatchEvent(){}};
const table = "| 수량 |\n| --- |\n| 0 |";
const tooLong = insert(box, "a".repeat(100), true), original = box.value;
const ok = insert(box, table, true);
const out = split(box.value + "설명해 줘");
(globalThis.print || console.log)(JSON.stringify([tooLong, original, ok, out.text, out.tables[0].rows]));
""")
    assert got == [False, "질문교체", True, "질문\n[표 1]\n설명해 줘", [["수량"], ["0"]]]
