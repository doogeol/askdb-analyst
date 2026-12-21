"""static/mdx.js in a JavaScript engine (the same way as test_treefold.py): the same reader as askdb/mdx.py.

Every corpus case of tests/mdx_corpus/*.json is read here and must give the expected text, notes, tree, tokens, mask
and escaping; the pathological inputs finish in time; a seeded fuzz gives byte-identical Markdown in both languages;
and nothing a note says ever reaches the engine (alert, fetch, require, eval are traps that must stay at zero)."""
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from askdb import mdx
from test_mdx import CASES, PATHOLOGICAL, fuzz_inputs, pathological_text

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

MDX_JS = Path(__file__).resolve().parent.parent / "askdb" / "static" / "mdx.js"

PROBE = r"""
import * as M from "./mdx.mjs";
import * as S from "./schedule.mjs";
M.useBoards(S);   // the page does this (mdxview.js): <Kanban> and <Timeline> become the boards' fences
const input = %INPUT%;
const hits = { alert: 0, fetch: 0, require: 0, eval: 0, Function: 0, setTimeout: 0, XMLHttpRequest: 0 };
for (const name of Object.keys(hits)) {
  globalThis[name] = function () { hits[name] += 1; throw new Error("trap " + name); };
}
const out = { kind: input.kind };
const guard = (fn) => { try { return fn(); } catch (e) { return { threw: String(e && e.stack || e) }; } };

const convert = (text) => {
  const tree = M.parse(text);
  const r = M.lower(tree);
  return { lowered: r.markdown, notes: r.notes, tree };
};

if (input.kind === "corpus") {
  out.results = input.cases.map((c) => guard(() => {
    const r = convert(c.source);
    const res = { lowered: r.lowered, notes: r.notes, tree: r.tree, tokens: M.tokens(c.source), mask: M.mask(c.source), toMd: M.toMd(c.source) };
    const esc = M.escapeForMdx(c.source);
    res.escaped = esc;
    res.unescaped = M.toMd(esc[0]).markdown;
    res.fromJson = M.lower(JSON.parse(JSON.stringify(r.tree)));
    return res;
  }));
  out.polluted = [({}).polluted, Object.keys(Object.prototype).length, ({}).constructor === Object, [].constructor === Array];
} else if (input.kind === "texts") {
  out.results = input.texts.map((t) => guard(() => {
    const r = convert(t);
    return { lowered: r.lowered, notes: r.notes, tree: r.tree, tokens: M.tokens(t), mask: M.mask(t), escaped: M.escapeForMdx(t) };
  }));
} else if (input.kind === "pathological") {
  out.results = input.cases.map((c) => {
    const text = c.parts.map(([part, count]) => part.repeat(count)).join("");
    const started = Date.now();
    const res = guard(() => {
      const tree = M.parse(text);
      const r = M.lower(tree);
      M.mask(text); // linear too
      return { code: tree.error ? tree.error.code : null, line: tree.error ? tree.error.line : null, message: tree.error ? tree.error.message : null,
        note: r.notes.length ? r.notes[0].code : null, size: r.markdown.length };
    });
    res.ms = Date.now() - started;
    return res;
  });
} else if (input.kind === "scanners") {
  out.results = input.cases.map((c) => {
    const text = c.parts.map(([part, count]) => part.repeat(count)).join("");
    const started = Date.now();
    M.tokens(text); M.mask(text); M.escapeForMdx(text);
    return { ms: Date.now() - started };
  });
} else if (input.kind === "api") {
  const props = M.parse('<Foo __proto__="a" constructor={{ __proto__: 1, prototype: 2, "5": 3, "1": 4 }} data={[1]} />\n').children[0].props;
  out.proto = { keys: Object.keys(props), json: JSON.stringify(props), proto: Object.getPrototypeOf(props) === null,
    inner: JSON.stringify(props.constructor), own: Object.prototype.hasOwnProperty.call(props, "__proto__"),
    polluted: ({}).a === undefined && ({}).prototype === undefined };
  out.exports = { names: Object.keys(M).sort(), snippets: M.SNIPPETS, known: M.KNOWN, words: M.NOTE_WORDS, errors: M.ERROR_WORDS };
  out.misc = { nothing: M.toMd(undefined), nul: M.toMd(null), num: M.parse(12).type, tokens: M.tokens(""), mask: M.mask(""), esc: M.escapeForMdx("") };
}
out.hits = hits;
(globalThis.print || console.log)(JSON.stringify(out));
"""


def run_probe(payload: dict, timeout: int = 240) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.mjs"
        # Relative ESM imports work on Windows drives, paths with spaces and JavaScriptCore.
        shutil.copyfile(MDX_JS, probe.with_name("mdx.mjs"))
        shutil.copyfile(MDX_JS.with_name("schedule.js"), probe.with_name("schedule.mjs"))
        code = PROBE.replace("%INPUT%", json.dumps(payload))
        probe.write_text(code, encoding="utf-8")
        done = subprocess.run([*ENGINE, probe.name], cwd=tmp, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    assert done.returncode == 0, done.stderr[-2000:] + done.stdout[-500:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def u16_tokens(text: str, tokens: list) -> list:
    """Python tokens (code point indices) as JavaScript's (UTF-16 indices)."""
    if all(ord(c) <= 0xFFFF for c in text):
        return [list(t) for t in tokens]
    shift, extra = [], 0
    for c in text:
        shift.append(extra)
        extra += ord(c) > 0xFFFF
    shift.append(extra)
    return [[a + shift[a], b + shift[b], kind] for a, b, kind in tokens]


def bmp(text: str) -> bool:
    return all(ord(c) <= 0xFFFF for c in text)


@pytest.fixture(scope="module")
def corpus_run():
    return run_probe({"kind": "corpus", "cases": [{"source": case["source"]} for _, case in CASES]})


def test_the_engine_ran_every_case_without_touching_the_engine(corpus_run):
    assert len(corpus_run["results"]) == len(CASES)
    assert all("threw" not in r for r in corpus_run["results"]), [r for r in corpus_run["results"] if "threw" in r][:1]
    assert corpus_run["hits"] == {"alert": 0, "fetch": 0, "require": 0, "eval": 0, "Function": 0, "setTimeout": 0, "XMLHttpRequest": 0}
    assert corpus_run["polluted"] == [None, 0, True, True]


def test_every_corpus_case_matches_in_javascript(corpus_run):
    failures = []
    for (file, case), got in zip(CASES, corpus_run["results"]):
        where = f"{file}:{case['name']}"
        source = case["source"]
        if got["lowered"] != case["lowered"]:
            failures.append((where, "lowered", got["lowered"][:300], case["lowered"][:300]))
        elif got["notes"] != case["notes"]:
            failures.append((where, "notes", got["notes"], case["notes"]))
        elif got["toMd"] != {"markdown": case["lowered"], "notes": case["notes"]}:
            failures.append((where, "toMd"))
        # a tree that went through JSON.parse loses the order of keys such as "1" and "2" (an engine rule), so those are skipped
        elif "numeric keys" not in case["name"] and got["fromJson"] != {"markdown": case["lowered"], "notes": case["notes"]}:
            failures.append((where, "lower of a tree that came through JSON", got["fromJson"]["markdown"][:200]))
        elif "error" in case:
            error = got["tree"]["error"]
            if error["code"] != case["error"] or error["line"] != case["error_line"] or got["tree"]["children"] != []:
                failures.append((where, "error", error))
        elif got["tree"]["error"] is not None:
            failures.append((where, "unexpected error", got["tree"]["error"]))
        elif "tree" in case and got["tree"] != case["tree"]:
            failures.append((where, "tree", json.dumps(got["tree"])[:300], json.dumps(case["tree"])[:300]))
        elif "tokens" in case and got["tokens"] != u16_tokens(source, case["tokens"]):
            failures.append((where, "tokens", got["tokens"], case["tokens"]))
        elif "mask" in case and bmp(source) and got["mask"] != case["mask"]:
            failures.append((where, "mask", got["mask"], case["mask"]))
        elif "escaped" in case and (got["escaped"] != case["escaped"] or got["unescaped"] != case["unescaped"]):
            failures.append((where, "escaped", got["escaped"], case["escaped"]))
    assert not failures, failures[:3]


def test_tokens_and_mask_agree_with_python_for_every_case(corpus_run):
    for (file, case), got in zip(CASES, corpus_run["results"]):
        source = case["source"]
        assert got["tokens"] == u16_tokens(source, mdx.tokens(source)), (file, case["name"])
        if bmp(source):
            assert got["mask"] == mdx.mask(source), (file, case["name"])


def test_javascript_trees_have_no_prototype_surprises():
    out = run_probe({"kind": "api"})
    assert out["proto"]["proto"] is True and out["proto"]["own"] is True and out["proto"]["polluted"] is True
    assert out["proto"]["keys"][:2] == ["__proto__", "constructor"]
    assert json.loads(out["proto"]["json"])["constructor"]["prototype"] == {"$n": "2"}
    assert out["hits"]["eval"] == 0
    assert out["misc"]["nothing"] == {"markdown": "", "notes": []} and out["misc"]["nul"] == {"markdown": "", "notes": []}
    assert out["misc"]["num"] == "root" and out["misc"]["tokens"] == [] and out["misc"]["mask"] == "" and out["misc"]["esc"] == ["", 0]


def test_exports_equal_the_python_module():
    out = run_probe({"kind": "api"})["exports"]
    assert out["names"] == sorted(["parse", "lower", "toMd", "mask", "tokens", "escapeForMdx", "SNIPPETS", "KNOWN", "NOTE_WORDS", "ERROR_WORDS", "useBoards"])
    assert out["snippets"] == mdx.SNIPPETS
    assert out["known"] == mdx.KNOWN
    assert out["words"] == mdx.NOTE_WORDS
    assert out["errors"] == mdx.ERROR_WORDS


# ---- pathological input ------------------------------------------------------------------------------------------

def test_pathological_input_finishes_in_javascript():
    names = sorted(PATHOLOGICAL)
    payload = {"kind": "pathological", "cases": [{"parts": PATHOLOGICAL[name][0]} for name in names]}
    started = time.perf_counter()
    out = run_probe(payload)
    assert out["hits"]["eval"] == 0
    for name, got in zip(names, out["results"]):
        assert "threw" not in got, (name, got)
        assert got["ms"] < 2000, (name, got["ms"])
        assert got["code"] in PATHOLOGICAL[name][1], (name, got["code"])
        if got["code"]:
            assert got["note"] == "parse_error" and str(got["line"]) in got["message"], name
        # the same answer as Python's
        tree = mdx.parse(pathological_text(name))
        assert (tree["error"] or {}).get("code") == got["code"] and (tree["error"] or {}).get("line") == got["line"], name
    assert time.perf_counter() - started < 120


def test_scanners_are_linear_in_javascript():
    names = ["900000 braces", "900000 less-than", "many code spans", "lines of braces", "many fences"]
    out = run_probe({"kind": "scanners", "cases": [{"parts": PATHOLOGICAL[name][0]} for name in names]})
    for name, got in zip(names, out["results"]):
        assert got["ms"] < 6000, (name, got)


# ---- fuzz: the same Markdown in both languages ---------------------------------------------------------------------

def test_fuzz_gives_identical_output_in_both_languages():
    texts = fuzz_inputs(2026, 2000)
    out = run_probe({"kind": "texts", "texts": texts})
    assert out["hits"]["eval"] == 0
    for text, got in zip(texts, out["results"]):
        assert "threw" not in got, (text, got)
        tree = mdx.parse(text)
        result = mdx.lower(tree)
        assert got["lowered"] == result["markdown"], text
        assert got["notes"] == result["notes"], text
        assert got["tree"] == tree, text
        assert got["tokens"] == u16_tokens(text, mdx.tokens(text)), text
        assert got["escaped"] == list(mdx.escape_for_mdx(text)), text
        if bmp(text):
            assert got["mask"] == mdx.mask(text), text


def test_fuzz_with_other_seeds_and_attack_payloads_also_agree():
    texts = fuzz_inputs(17, 1500) + [case["source"] for file, case in CASES if file == "attack.json"]
    out = run_probe({"kind": "texts", "texts": texts})
    assert out["hits"] == {"alert": 0, "fetch": 0, "require": 0, "eval": 0, "Function": 0, "setTimeout": 0, "XMLHttpRequest": 0}
    for text, got in zip(texts, out["results"]):
        assert "threw" not in got
        assert got["lowered"] == mdx.to_md(text)["markdown"], text


# ---- the source of mdx.js ----------------------------------------------------------------------------------------

FORBIDDEN = ["eval", "Function(", "new Function", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", 'setAttribute("on',
             "import(", "require(", "fetch(", "XMLHttpRequest", "localStorage", "document.", "window.", "globalThis", "setTimeout",
             "WebSocket", "postMessage", ".constructor"]


def test_mdx_js_source_has_no_forbidden_token_and_no_import():
    source = MDX_JS.read_text(encoding="utf-8")
    for token in FORBIDDEN:
        assert token not in source, token
    assert not re.search(r"^\s*import\b", source, re.MULTILINE)
    assert not re.search(r"\bimport\s*\(", source)
    assert "export " in source


def test_doubling_constants_end_the_same_way_in_javascript():
    from test_mdx import doubling_note
    texts = [doubling_note(), doubling_note(14), doubling_note(40) + doubling_note(40)]
    started = time.time()
    out = run_probe({"kind": "texts", "texts": texts})
    assert time.time() - started < 30
    for text, got in zip(texts, out["results"]):
        assert "threw" not in got, got
        tree = mdx.parse(text)
        assert got["tree"] == tree and got["lowered"] == mdx.lower(tree)["markdown"]
        assert list(got["tree"]["consts"]) == list(tree["consts"])


def test_the_chart_labels_of_a_shared_constant_are_never_stringified():
    view = (MDX_JS.with_name("mdxview.js")).read_text(encoding="utf-8")
    assert 'x.map((v) => text(v) || (typeof v === "object" ? "" : String(v)))' in view
    assert "v === null ? \"\" : String(v)" not in view
