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
    assert 'linkTables(col.querySelector(".wk-read-body"), page.path);' in wiki
    assert "linkTables(renderEditing(edit, value), edit.path, value.split(\"\\n\"))" in wiki   # 나란히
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
