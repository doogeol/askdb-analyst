"""Syntax colour everywhere: the tokenizer (code.js, run in JavaScriptCore when this machine has it), its
Python twin for the static pages, the setting and the wiring."""

import json
import subprocess
from pathlib import Path

import pytest

from askdb import chart, codecolor, md, web, wiki_share

STATIC = Path(web.STATIC)
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")

SAMPLES = {
    "sql": "select a, 'it''s' as \"x y\", count(*) from t /* a /* b */ where n > 1.5 -- tail\n",
    "python": "@dec\ndef f(self, x='a\\'b'):\n    s = '''t\\''' u'''\n    return f\"{x}\"  # c\n",
    "bash": "cat <<-'EOF' | grep x\n\t# not a comment 'q\n\tEOF\necho \"$HOME\" # c\nx=a#b\n",
    "javascript": "const r = a / b; /* c */ x = /[/]ab+/g.test(s) // t\nlet t = `a${1}\\``;\n",
    "json": '{"a": [1, 2.5e3, true, null], "b": "x\\"y"}',
    "css": "a.b { color: #fff; margin: 0 !important } /* c */ @media (x) { --v: 1px }",
    "yaml": "# c\nkey: value\nlist:\n  - 'it''s'\n  - true\n",
    "java": "@Override\npublic class A { int x = 0x1F; String s = \"a\\\"b\"; // c\n}",
    "go": "func main() { s := `raw` ; fmt.Println(\"x\", 1) }",
}


def run_js(tmp_path, body: str) -> list:
    if not JSC.exists():
        pytest.skip("no JavaScript engine here")
    code = (STATIC / "code.js").read_text(encoding="utf-8").replace("\nexport ", "\n").removeprefix("export ")
    path = tmp_path / "t.js"
    path.write_text(code + "\n" + body, encoding="utf-8")
    out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


def js_tokens(tmp_path, cases: dict) -> dict:
    body = "".join(f"print(JSON.stringify(tokens({json.dumps(k)}, {json.dumps(v)})));\n" for k, v in cases.items())
    return dict(zip(cases, run_js(tmp_path, body)))


def test_the_pieces_join_back_to_the_text_and_the_two_tokenizers_agree(tmp_path):
    js = js_tokens(tmp_path, SAMPLES)
    for lang, text in SAMPLES.items():
        assert "".join(t for _, t in js[lang]) == text, lang
        assert [list(p) for p in codecolor.tokens(lang, text)] == js[lang], lang


def test_tricky_inputs_in_the_tokenizer(tmp_path):
    cases = {
        "bash": "cat <<-'EOF' | grep x\n\t# no 'q\n\tEOF\necho hi # c\nx <<< word",
        "sql": "select 'it''s' /* a /* b */ from t",
        "python": "x = '''a\\''' b'''",
        "markdown": "# T\n- a `b`",
        "verilog": "assign y = 4'b1010; // c",
        "lua": "local s = [[a\nb]] --[[c\nd]]",
        "toml": "[tool.x]\nname = \"a\" # c",
    }
    got = js_tokens(tmp_path, cases)
    nonplain = {k: [t for c, t in v if c] for k, v in got.items()}
    assert nonplain["bash"][:2] == ["<<-'EOF'", "\n\t# no 'q\n\tEOF"] and "# c" in nonplain["bash"]
    assert "<<<" not in "".join(nonplain["bash"]) and "word" not in "".join(nonplain["bash"])
    assert nonplain["sql"] == ["select", "'it''s'", "/* a /* b */", "from"]   # a comment does not nest
    assert nonplain["python"] == ["'''a\\''' b'''"]
    assert nonplain["markdown"] == ["# T", "-", "`b`"]
    assert "4'b1010" in nonplain["verilog"] and "// c" in nonplain["verilog"]
    assert nonplain["lua"] == ["local", "[[a\nb]]", "--[[c\nd]]"]
    assert nonplain["toml"] == ["[tool.x]", "name", '"a"', "# c"]


def test_only_a_plain_text_is_sniffed(tmp_path):
    cases = {"SELECT a FROM t": "sql", "def f():\n  pass\nimport os": "python", "git status\ngit diff": "bash",
             "a: 1\nb: 2\nc: 3": "yaml", '{"a":1}': "json", "#!/bin/bash\nls": "bash", "hello world": "",
             "With the new version we ship.": "", "Select the best option from the list": "", "Note: see below": "",
             "x = 1": ""}
    out = run_js(tmp_path, "".join(f"print(JSON.stringify(sniff({json.dumps(k)})));\n" for k in cases))
    assert out == list(cases.values())
    assert [codecolor.sniff(k) for k in cases] == list(cases.values())


def test_a_long_text_is_coloured_to_a_cut_and_the_rest_stays_plain(tmp_path):
    text = "x = 1\n" * 5000
    out = run_js(tmp_path, f"""const o = tokens("python", {json.dumps(text)});
print(JSON.stringify([o.partial, o.map((p) => p[1]).join("") === {json.dumps(text)}, cutAt({json.dumps(text)}), o[o.length - 1][0]]));""")
    assert out == [[3000, True, len(("x = 1\n" * 3000).rstrip("\n")), ""]]
    assert codecolor.cut(text) == len(("x = 1\n" * 3000).rstrip("\n"))
    assert codecolor.note(text) == "처음 3,000줄만 색을 입혔습니다."
    assert codecolor.cut("a" * 150_000) == codecolor.MAX_CHARS
    assert codecolor.note("x = 1") == ""


def test_off_means_plain(tmp_path):
    out = run_js(tmp_path, 'setColouring(false); print(JSON.stringify(tokens("sql", "select 1"))); setColouring(true); print(JSON.stringify(tokens("sql", "select 1")));')
    assert out == [[["", "select 1"]], [["t-k", "select"], ["", " "], ["t-n", "1"]]]
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert ":root[data-syntax=off] :is(.t-k" in css
    app, settings = (STATIC / "app.js").read_text(encoding="utf-8"), (STATIC / "settings.js").read_text(encoding="utf-8")
    assert 'name === "syntax") return value !== false' in app and "setSyntax" in app and 'label: "코드 문법 색"' in settings
    ui = (STATIC / "ui.js").read_text(encoding="utf-8")
    assert "isColouring()" in ui and "pre.append(source)" in ui    # copy takes the source text, never the spans


def test_every_fence_of_a_chat_answer_or_page_is_labelled_or_sniffed():
    mark = (STATIC / "markdown.js").read_text(encoding="utf-8")
    assert mark.count("lang: block.lang || sniff(block.text)") == 3 and "{ lang: block.lang })" not in mark


def test_exports_carry_classed_spans_and_the_css_but_no_script():
    page = md.to_html("```python\ndef f(x):\n    return 'a<b'\n```\n```\nSELECT 1 FROM dual\n```\n```text\nnot code\n```")
    assert '<span class="t-k">def</span>' in page and "&lt;" in page and "<b" not in page.replace("<b>", "")
    assert '<span class="t-k">SELECT</span>' in page            # an unlabelled fence that is plainly SQL
    assert "not code</code>" in page and "style=" not in page and "<script" not in page
    for color in ("--t-k:#8A3A8F", "--t-k:#D9A0DD", ".t-k{color:var(--t-k)}"):
        assert color in codecolor.CSS


def test_a_wiki_share_page_stays_inside_its_allowed_classes():
    assert {f"t-{c}" for c in "kscnftav"} <= wiki_share.CLASSES
    wiki_share.check('<pre><code><span class="t-k">select</span> 1</code></pre><p class="codenote">x</p>')
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check('<span class="t-evil">x</span>')
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check('<span style="color:red">x</span>')


def test_the_answer_report_colours_its_sql():
    assert "__CODECSS__" in chart.PAGE and '<pre><code>__SQL__</code></pre>' in chart.PAGE
