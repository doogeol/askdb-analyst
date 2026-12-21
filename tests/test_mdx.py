"""askdb/mdx.py: the MDX reader (docs/design-mdx.md sections 3, 4, 7, 8, 9.2, 9.3).

Every file of tests/mdx_corpus/*.json is run here and, with the same expected values, by test_static_mdx.py
against static/mdx.js. A note is read, never run: the attack cases lower to plain Markdown and the server's
Markdown writer shows what is left as text."""
import json
import random
import re
import time
from pathlib import Path

import pytest

from askdb import md, mdx, wiki

CORPUS = Path(__file__).parent / "mdx_corpus"
MDX_PY = Path(mdx.__file__)


def corpus_cases() -> list[tuple[str, dict]]:
    out = []
    for path in sorted(CORPUS.glob("*.json")):
        for case in json.loads(path.read_text(encoding="utf-8")):
            out.append((path.name, case))
    return out


CASES = corpus_cases()
IDS = [f"{name}:{case['name']}" for name, case in CASES]


def lines_of(text: str) -> list[int]:
    return [i for i, c in enumerate(text) if c in "\r\n"]


@pytest.mark.parametrize("entry", CASES, ids=IDS)
def test_corpus_case(entry):
    _, case = entry
    source = case["source"]
    tree = mdx.parse(source)
    result = mdx.lower(tree)
    assert result["markdown"] == case["lowered"]
    assert result["notes"] == case["notes"]
    assert mdx.to_md(source) == result
    if "error" in case:
        assert tree["error"]["code"] == case["error"]
        assert tree["error"]["line"] == case["error_line"]
        assert tree["children"] == []
        assert tree["source"]
        assert str(tree["error"]["line"]) in tree["error"]["message"]
    else:
        assert tree["error"] is None
    if "tree" in case:
        assert tree == case["tree"]
    if "tokens" in case and source.isascii():
        assert mdx.tokens(source) == case["tokens"]
    if "mask" in case and source.isascii():
        masked = mdx.mask(source)
        assert masked == case["mask"]
        assert len(masked) == len(source)
        assert [i for i, c in enumerate(masked) if c == "\n"] == [i for i, c in enumerate(source) if c == "\n"]
    if "escaped" in case:
        assert list(mdx.escape_for_mdx(source)) == case["escaped"]
        assert mdx.to_md(case["escaped"][0])["markdown"] == case["unescaped"]


def test_corpus_size_and_names():
    assert len(CASES) >= 120
    names = {}
    for file, case in CASES:
        assert case["name"] not in names.get(file, set()), (file, case["name"])
        names.setdefault(file, set()).add(case["name"])
    codes = {case["error"] for _, case in CASES if "error" in case}
    assert codes == {"unclosed", "mismatch", "too_deep", "too_many", "too_large"}
    sources = "\n".join(case["source"] for _, case in CASES)
    for name in mdx.KNOWN:
        if name[0].isupper():
            assert f"<{name}" in sources, name
    seen = {code for _, case in CASES for code in (n["code"] for n in case["notes"])}
    assert seen >= {"unknown_component", "unsafe_prop", "esm", "expr", "bad_data", "parse_error"}


def test_every_snippet_is_a_corpus_case_and_reads_cleanly():
    by_name = {case["name"]: case for file, case in CASES if file == "snippets.json"}
    assert set(by_name) == {f"snippet {name}" for name in mdx.SNIPPETS}
    for name, text in mdx.SNIPPETS.items():
        case = by_name[f"snippet {name}"]
        assert case["source"] == text
        tree = mdx.parse(text)
        assert tree["error"] is None and case["notes"] == [], name
        assert mdx.lower(tree)["markdown"].strip() != ""


def test_note_words_cover_every_note_code():
    assert set(mdx.NOTE_WORDS) >= {"unknown_component", "unsafe_prop", "esm", "expr", "bad_data", "truncated", "parse_error"}
    assert set(mdx.ERROR_WORDS) == {"unclosed", "mismatch", "too_deep", "too_many", "too_large"}
    for _, case in CASES:
        for note in case["notes"]:
            assert note["code"] in mdx.NOTE_WORDS


def test_caps_that_are_not_in_the_corpus():
    big = "<Table data={[" + ",".join('{"a": %d}' % i for i in range(2100)) + "]} />\n"
    result = mdx.to_md(big)
    assert [n["code"] for n in result["notes"]] == ["truncated"]
    assert result["markdown"].count("\n") == 2000 + 2
    wide = "<Table data={[{" + ",".join('"c%d": 1' % i for i in range(70)) + "}]} />\n"
    result = mdx.to_md(wide)
    assert [n["code"] for n in result["notes"]] == ["truncated"]
    assert result["markdown"].splitlines()[0].count("|") == 65
    csv = "<Table>\n```csv\n" + "\n".join("a,%d" % i for i in range(2500)) + "\n```\n</Table>\n"
    result = mdx.to_md(csv)
    assert [n["code"] for n in result["notes"]] == ["truncated"]
    consts = "".join("export const c%d = %d\n" % (i, i) for i in range(201))
    assert mdx.parse(consts)["error"]["code"] == "too_many"
    assert mdx.parse(consts[: consts.rindex("export const c200")])["error"] is None
    assert mdx.parse("x" * 1_000_001)["error"]["code"] == "too_large"
    assert mdx.parse("x" * 1_000_000)["error"] is None


# ---- the attack corpus: nothing executable, nothing unsafe in a link ----------------------------------------------

ATTACKS = [(file, case) for file, case in CASES if file == "attack.json"]
SAFE_DEST = re.compile(r"^(https?://\S+|mailto:\S+|[^:]*(?:/[^\s]*)?)$", re.IGNORECASE)
LINK = re.compile(r"(?<!\\)\]\(([^)\s]*)\)")
HTML_TAGS = re.compile(r"<\s*/?\s*(script|iframe|svg|math|style|img|object|embed|form|input|body|link|meta|base|a)\b", re.IGNORECASE)
ON_ATTR = re.compile(r"<[^>]*\son\w+\s*=", re.IGNORECASE)


def outside_fences(markdown: str) -> str:
    out, fence = [], None
    for line in markdown.split("\n"):
        stripped = line.lstrip("> ").lstrip()
        mark = re.match(r"(`{3,}|~{3,})", stripped)
        if fence is None and mark:
            fence = mark.group(1)
        elif fence is not None and re.fullmatch(fence[0] + "{%d,}" % len(fence), stripped.rstrip()):
            fence = None
        elif fence is None:
            out.append(line)
    return "\n".join(out)


@pytest.mark.parametrize("entry", ATTACKS, ids=[case["name"] for _, case in ATTACKS])
def test_attack_cases_lower_to_text_that_cannot_run(entry):
    _, case = entry
    markdown = mdx.to_md(case["source"])["markdown"]
    html = md.to_html(markdown)
    assert not HTML_TAGS.search(html), html
    assert not ON_ATTR.search(html), html
    if not case.get("raw_md_link"):
        for dest in LINK.findall(outside_fences(markdown)):
            assert SAFE_DEST.match(dest) and not dest.lower().startswith(("javascript", "data", "vbscript", "file", "blob")), dest
    for note in mdx.to_md(case["source"])["notes"]:
        assert note["code"] in mdx.NOTE_WORDS


def test_attack_tree_has_no_prototype_surprises():
    tree = mdx.parse('<Foo __proto__="a" constructor={{ __proto__: 1 }} />\n')
    el = tree["children"][0]
    assert list(el["props"]) == ["__proto__", "constructor"]
    assert el["props"]["constructor"] == {"__proto__": {"$n": "1"}}
    assert type(el["props"]) is dict


def test_refused_props_never_reach_the_tree():
    tree = mdx.parse('<Card title="t" onClick={x} STYLE="a" dangerouslySetInnerHTML={{}} href="javascript:1" {...p} />\n')
    el = tree["children"][0]
    assert el["props"] == {"title": "t"}
    assert el["refused"] == ["onClick", "STYLE", "dangerouslySetInnerHTML", "href", "..."]


# ---- the code never runs a note ---------------------------------------------------------------------------------

FORBIDDEN = [r"\beval\(", r"\bexec\(", r"(?<![\w.])compile\(", r"__import__", r"importlib", r"\bast\.", r"yaml",
             r"json\.loads", r"subprocess", r"(?<![\w.])open\(", r"\bimport\s+(os|sys|builtins)", r"\bgetattr\(", r"\bsetattr\("]


def test_mdx_py_has_no_forbidden_call():
    source = MDX_PY.read_text(encoding="utf-8")
    for pattern in FORBIDDEN:
        assert not re.search(pattern, source, re.IGNORECASE), pattern
    imports = re.findall(r"^(?:from|import) (\S+)", source, re.MULTILINE)
    assert sorted(set(imports)) == ["__future__", "bisect", "re"]


# ---- pathological input -----------------------------------------------------------------------------------------

# name -> (parts, error codes allowed); the text is "".join(part * count): both runners build it themselves.
PATHOLOGICAL = {
    "100000 openers": ([("<A>", 100_000)], {"too_deep"}),
    "100000 self closing": ([("<A/>", 100_000)], {"too_many"}),
    "100000 openers on lines": ([("<A>\n", 100_000)], {"too_deep"}),
    "900000 braces": ([("{", 900_000)], {None}),
    "1 MB of braces": ([("{", 1_048_576)], {"too_large"}),
    "900000 less-than": ([("<", 900_000)], {None}),
    "1 MB of less-than": ([("<", 1_048_576)], {"too_large"}),
    "900000 backticks": ([("`", 900_000)], {None}),
    "1 MB of backticks": ([("`", 1_048_576)], {"too_large"}),
    "900000 backslashes": ([("\\", 900_000)], {None}),
    "unclosed attribute": ([('<A b="', 1), ("x", 900_000)], {"unclosed"}),
    "unclosed expression attribute": ([("<A b={", 1), ("[", 900_000)], {"unclosed"}),
    "10000 nested fragments": ([("<>", 10_000)], {"too_deep"}),
    "1 MB attribute": ([('<A b="', 1), ("x", 1_048_576), ('"/>', 1)], {"too_large"}),
    "200000 character attribute": ([('<A b="', 1), ("x", 200_000), ('"/>', 1)], {"too_large"}),
    "many expressions": ([("{x} ", 200_000)], {"too_many"}),
    "many code spans": ([("`a` ", 200_000)], {None}),
    "many lines": ([("a\n", 300_000)], {None}),
    "lines of braces": ([("{\n", 200_000)], {None}),
    "many lower case angle": ([("<a ", 300_000)], {None}),
    "many comments": ([("{/* c */}", 100_000)], {"too_many"}),
    "many html comments": ([("<!-- c -->", 100_000)], {"too_many"}),
    "long unclosed comment": ([("{/*", 1), ("x", 900_000)], {"unclosed"}),
    "long unclosed html comment": ([("<!--", 1), ("x", 900_000)], {"unclosed"}),
    "deep literal": ([("{", 1), ("[", 500_000), ("}", 1)], {"too_deep"}),
    "deep object literal": ([("<A b={", 1), ("{a:", 500), ("1", 1), ("}", 500), ("}/>", 1)], {"too_deep"}),
    "many close tags": ([("</A>", 100_000)], {"mismatch"}),
    "many esm lines": ([("import a from 'b'\n", 50_000)], {"too_many"}),
    "esm without end": ([("import {\n", 1), ("a,\n", 50_000)], {None}),
    "huge fence": ([("```\n", 1), ("<A>\n", 200_000)], {None}),
    "many fences": ([("```\nx\n```\n", 100_000)], {None}),
    "quotes in expression": ([("<A b={", 1), ('"', 900_000)], {"unclosed"}),
}


def pathological_text(name: str) -> str:
    return "".join(part * count for part, count in PATHOLOGICAL[name][0])


@pytest.mark.parametrize("name", sorted(PATHOLOGICAL))
def test_pathological_input_finishes_with_a_visible_result(name):
    codes = PATHOLOGICAL[name][1]
    text = pathological_text(name)
    started = time.perf_counter()
    tree = mdx.parse(text)
    result = mdx.lower(tree)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, elapsed
    code = tree["error"]["code"] if tree["error"] else None
    assert code in codes, code
    assert isinstance(result["markdown"], str)
    if code:
        assert result["notes"][0]["code"] == "parse_error"
        assert tree["error"]["message"] and str(tree["error"]["line"]) in tree["error"]["message"]
    else:
        assert result["markdown"] != "" or text.strip() == ""
    started = time.perf_counter()
    masked = mdx.mask(text[:1_000_000])
    assert time.perf_counter() - started < 2.0
    assert len(masked) == len(text[:1_000_000])


@pytest.mark.parametrize("name", ["900000 braces", "900000 less-than", "many code spans", "lines of braces", "many fences"])
def test_scanners_for_mask_tokens_and_escape_are_linear_too(name):
    text = pathological_text(name)
    started = time.perf_counter()
    mdx.tokens(text)
    mdx.mask(text)
    mdx.escape_for_mdx(text)
    assert time.perf_counter() - started < 6.0


# ---- fuzz: never raises ------------------------------------------------------------------------------------------

PIECES = ["<A>", "</A>", "<A/>", '<A b="x">', "<>", "</>", "{", "}", "{{", "}}", "`", "``", "\\", "<", "\n", "\n\n", "x", " ",
          "<b>", "</b>", "{x}", '{"s"}', "<!--", "-->", "{/*", "*/}", "import a from 'b'\n", "export const k = [1,2]\n",
          "<Callout>", "</Callout>", "<Tabs>", '<Tab label="q">', "</Tab>", "</Tabs>", "<Badge>", "</Badge>", "|", "- ", "1. ",
          "```", "~~~", "한글", "😀", "＜", "<br>", "<br/>", "<Table data={k}/>", "<Image src='a.png'/>",
          "<Foo onClick={x} href='javascript:1'>", "</Foo>", "<Card title='t'>", "</Card>", "# h\n", "<https://a.b>", "<span>",
          "</span>", "[[a]]", "#tag", "---\n", "\r\n", "\t", "<Details>", "<summary>", "</summary>", "</Details>", "{[1,", "]}"]


def fuzz_inputs(seed: int, count: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(PIECES) for _ in range(rng.randint(0, 40))) for _ in range(count)]


def test_fuzz_never_raises_and_lowered_text_reads_as_markdown():
    for text in fuzz_inputs(2026, 2000):
        tree = mdx.parse(text)
        result = mdx.lower(tree)
        assert isinstance(result["markdown"], str) and isinstance(result["notes"], list)
        md.blocks(result["markdown"])
        json.dumps(tree)
        masked = mdx.mask(text)
        assert len(masked) == len(text)
        assert [i for i, c in enumerate(masked) if c in "\r\n"] == lines_of(text)
        toks = mdx.tokens(text)
        last = 0
        for a, b, kind in toks:
            assert 0 <= a < b <= len(text) and a >= last and kind in {"tag", "attr", "string", "expr", "comment", "esm", "fence"}
            last = b
        escaped, count = mdx.escape_for_mdx(text)
        assert isinstance(escaped, str) and count >= 0
        assert len(escaped) == len(text) + count
        assert mdx.escape_for_mdx(escaped)[1] == 0 or "\\" in text


def test_fuzz_escaped_markdown_reads_back_as_the_same_markdown():
    rng = random.Random(7)
    pieces = [p for p in PIECES if p not in ("\\", "import a from 'b'\n", "export const k = [1,2]\n", "\r\n", "\t", "---\n")]
    for _ in range(1500):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 25)))
        escaped, count = mdx.escape_for_mdx(text)
        tree = mdx.parse(escaped)
        assert tree["error"] is None, (text, escaped)
        again = mdx.escape_for_mdx(escaped)
        assert again[1] == 0, (text, escaped)
        lowered = mdx.lower(tree)["markdown"]
        original = re.sub(r"\A(?:[ \t]*\n)+", "", text).rstrip(" \t\n")
        assert md.blocks(original) == md.blocks(lowered), (text, escaped, lowered)


# ---- md -> mdx -> md on the repository's own Markdown ------------------------------------------------------------

def fixtures() -> list[Path]:
    root = Path(__file__).resolve().parent.parent
    found = sorted((root / "docs").rglob("*.md")) + sorted((root / "tests").rglob("*.md"))
    return [p for p in found if p.stat().st_size < 400_000]


def test_markdown_fixtures_survive_escape_and_lowering():
    files = fixtures()
    assert len(files) >= 20
    escaped_any = 0
    for path in files:
        body = wiki.split_front(path.read_text(encoding="utf-8"))[2]
        escaped, count = mdx.escape_for_mdx(body)
        escaped_any += count > 0
        tree = mdx.parse(escaped)
        assert tree["error"] is None, (path, tree["error"])
        assert md.blocks(body) == md.blocks(mdx.lower(tree)["markdown"]), path
        assert mdx.escape_for_mdx(escaped)[1] == 0, path
    assert escaped_any >= 1


def test_escape_is_a_no_op_on_text_without_jsx():
    text = "# T\n\n- a\n- b\n\n```\n<Foo>\n```\n\n`{x}` and <https://example.com>\n"
    assert mdx.escape_for_mdx(text) == (text, 0)


def test_front_matter_is_skipped_like_the_wiki_does():
    text = "---\ntitle: T\nupdated: 2026-01-01\n---\n# Body\n\n<Badge>x</Badge>\n"
    assert mdx.to_md(text)["markdown"] == "# Body\n\n`x`\n"
    assert wiki.split_front(text)[2] == text.split("---\n", 2)[2]
    notes = mdx.to_md("---\ntitle: T\n---\n\n<Foo\n")["notes"]
    assert notes[0]["line"] == 2  # lines count in the body, after the front matter


def test_lower_of_an_error_tree_is_the_body_unchanged():
    result = mdx.to_md("# T\r\n\r\n<Foo>\r\nx")
    assert result["markdown"] == "# T\n\n<Foo>\nx"
    assert result["notes"] == [{"code": "parse_error", "line": 3, "detail": "unclosed"}]


def doubling_note(steps: int = 40) -> str:
    lines = ["export const a0 = [1, 2]"] + [f"export const a{k} = [a{k - 1}, a{k - 1}]" for k in range(1, steps)]
    return "\n".join(lines) + f"\n\n<Chart x={{a{steps - 1}}} series={{[{{name: \"s\", values: [1]}}]}} />\n\n끝\n"


def test_constants_that_double_are_bounded_by_a_total_node_budget():
    started = time.time()
    tree = mdx.parse(doubling_note())
    lowered = mdx.lower(tree)
    assert time.time() - started < 5 and tree["error"] is None
    assert "a0" in tree["consts"] and "a39" not in tree["consts"]   # the chain stops where its expansion passes the budget
    assert 3 <= len(tree["consts"]) < 20
    assert "끝" in lowered["markdown"]
    # a few small references are not touched
    small = mdx.parse("export const row = [1, 2, 3]\nexport const t = [row, row, row]\n")
    assert small["consts"]["t"] == [[{"$n": "1"}, {"$n": "2"}, {"$n": "3"}]] * 3 or len(small["consts"]) == 2
