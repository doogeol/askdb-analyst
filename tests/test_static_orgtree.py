"""static/orgtree.js: the folder-structure preview. Its pure functions run in a bare JavaScript engine; static checks keep
server text out of markup and the strict CSP rules (no innerHTML, no inline style)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
SRC = (STATIC / "orgtree.js").read_text(encoding="utf-8")


def js(tmp_path, body: str, **given):
    module = STATIC / "orgtree.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as O from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def item(i, move=True, hand=False, title=None, frm="미분류"):
    return {"id": f"i{i}", "title": title or f"항목 {i}", "from": frm, "move": move, "hand": hand,
            "reason": "", "op": f"o{i}" if move else ""}


def node(key, name, items=(), children=(), new=True, path=None):
    items = list(items)
    kids = list(children)
    return {"key": key, "name": name, "path": path or name, "existing": not new, "new": new, "reason": "",
            "count": len(items), "total": len(items) + sum(k["total"] for k in kids), "children": kids,
            "items": items, "more": 0}


# a: new folder with 2 moves and 1 hand item; b: new folder with a child c (1 move); keep: existing, 1 stays
AFTER = [
    node("@a", "매출", [item(1), item(2), item(3, hand=True)]),
    node("@b", "운영", [item(4)], [node("@c", "장애", [item(5)], path="운영 / 장애")]),
    node("f9", "보관", [item(6, move=False, frm="보관")], new=False),
    node("__inbox__", "미분류", [item(7, move=False)], new=False),
]


@needs_js
def test_summary_counts_moves_new_folders_unchanged_and_held(tmp_path):
    [plain, unticked, hand_in, skipped] = js(tmp_path, """
out(O.summaryOf(A, O.newEdits()));
out(O.summaryOf(A, { ticks: { i1: false, i4: false } }));
out(O.summaryOf(A, { ticks: { i3: true } }));
out(O.summaryOf(A, { off: { "@a": true } }));
""", A=AFTER)
    assert plain == {"moves": 4, "new_folders": 3, "unchanged": 2, "held": 1}
    assert unticked == {"moves": 2, "new_folders": 3, "unchanged": 4, "held": 1}
    assert hand_in == {"moves": 5, "new_folders": 3, "unchanged": 2, "held": 0}
    # @a unticked: its own 2 moves are skipped (they stay), the folder is not created; the hand item is still held
    assert skipped == {"moves": 2, "new_folders": 2, "unchanged": 4, "held": 1}


@needs_js
def test_summary_text_and_has_work(tmp_path):
    [a, b, work, none] = js(tmp_path, """
out(O.summaryText({ moves: 1234, new_folders: 2, unchanged: 0, held: 0 }));
out(O.summaryText({ moves: 1, new_folders: 0, unchanged: 5, held: 3 }));
out(O.hasWork(A, O.newEdits()));
out(O.hasWork(A, { ticks: Object.fromEntries(["i1","i2","i4","i5"].map((k) => [k, false])) }));
""", A=AFTER)
    assert a == "이동 1,234 · 새 폴더 2 · 변경 없음 0"
    assert b == "이동 1 · 새 폴더 0 · 변경 없음 5 · 직접 둔 항목 3개는 그대로"
    assert work is True and none is False


@needs_js
def test_apply_body_is_exact(tmp_path):
    [plain, edited] = js(tmp_path, """
out(O.applyBody("s1", A, O.newEdits()));
out(O.applyBody("s1", A, { ticks: { i2: false, i3: true }, off: { "@b": true, f9: true },
  rename: { "@a": "매출 자료", "@c": "장애 대응" }, merge: { "@c": "@a", "@b": "@c" } }));
""", A=AFTER)
    assert plain == {"id": "s1", "skip": [], "skip_folders": [], "rename": {}, "merge": {}, "include_hand": []}
    assert edited == {
        "id": "s1",
        "skip": ["o2"],                       # unticked ordinary move; the hand item is never listed in skip
        "skip_folders": ["@b"],               # f9 is existing: never skipped
        "rename": {"@a": "매출 자료", "@c": "장애 대응"},
        "merge": {"@c": "@a"},                # @b is skipped: its merge is dropped
        "include_hand": ["i3"],
    }


@needs_js
def test_a_merge_loop_is_ignored(tmp_path):
    [body, view] = js(tmp_path, """
const edits = { merge: { "@a": "@b", "@b": "@a" } };
out(O.applyBody("s", A, edits).merge);
out(O.visibleTree(A, edits).map((n) => n.key));
""", A=AFTER)
    assert body == {}
    assert view == ["@a", "@b", "f9", "__inbox__"]


@needs_js
def test_visible_tree_renames_folds_merges_and_lifts_skipped(tmp_path):
    [renamed, merged, into_parent, lifted, kept] = js(tmp_path, """
const sh = (list) => list.map((n) => ({ k: n.key, n: n.name, p: n.path, c: n.count, t: n.total, i: n.items.map((x) => x.id), ch: sh(n.children), m: n.merged }));
out(sh(O.visibleTree(A, { rename: { "@c": "대응" } })));
out(sh(O.visibleTree(A, { merge: { "@b": "@a" } })));
out(sh(O.visibleTree(A, { merge: { "@c": "@b" } })));
out(sh(O.visibleTree(A, { off: { "@b": true } })));
out(O.visibleTree(A, { off: { "@b": true } }, { keepSkipped: true }).map((n) => [n.key, n.skipped, n.total]));
""", A=AFTER)
    assert renamed[1]["ch"][0]["n"] == "대응" and renamed[1]["ch"][0]["p"] == "운영 / 대응"
    # @b folded into @a: items and children move under @a, @b is gone, totals follow
    assert [x["k"] for x in merged] == ["@a", "f9", "__inbox__"]
    assert merged[0]["i"] == ["i1", "i2", "i3", "i4"] and merged[0]["c"] == 4 and merged[0]["t"] == 5
    assert merged[0]["m"] == ["운영"] and [c["k"] for c in merged[0]["ch"]] == ["@c"]
    assert merged[0]["ch"][0]["p"] == "매출 / 장애"
    # a child merged into its parent
    assert into_parent[1]["ch"] == [] and into_parent[1]["i"] == ["i4", "i5"]
    # @b unticked: its own item disappears, its child moves up one level
    assert [x["k"] for x in lifted] == ["@a", "@c", "f9", "__inbox__"]
    assert lifted[1]["p"] == "장애" and lifted[1]["t"] == 1
    assert kept == [["@a", False, 3], ["@b", True, 2], ["f9", False, 1], ["__inbox__", False, 1]]


@needs_js
def test_check_name(tmp_path):
    [got] = js(tmp_path, """out(["", "   ", "a/b", "가".repeat(31), "가".repeat(30), "  매출  ", null].map((t) => { const r = O.checkName(t); return [r.ok, r.name, r.error]; }));""")
    assert [g[0] for g in got] == [False, False, False, False, True, True, False]
    assert got[4][1] == "가" * 30 and got[5][1] == "매출"
    assert "/" in got[2][2] and "30" in got[3][2] and got[0][2]


@needs_js
def test_an_xss_looking_title_is_only_data(tmp_path):
    bad = '<img src=x onerror=alert(1)>'
    tree = [node("@a", bad, [item(1, title=bad)])]
    [sum_, body] = js(tmp_path, 'out(O.summaryOf(A, O.newEdits()));\nout(O.applyBody("s", A, O.newEdits()));', A=tree)
    assert sum_["moves"] == 1 and body["skip"] == []
    # the page only ever receives it through h(), which sets text nodes
    assert not re.search(r"inner(HTML)|outer(HTML)|insertAdjacentHTML|document\.write|\beval\(|new Function", SRC)


def test_no_markup_inline_style_or_company_word_in_the_module():
    assert not re.search(r"\.innerHTML|\.outerHTML|\.style\b|setAttribute\(\s*[\"']style|[\"']style[\"']\s*:", SRC)
    assert "회사" not in SRC
    assert not re.search(r"toLocaleString", SRC)  # numbers go through num()


def test_autoorg_wires_the_preview_in():
    auto = (STATIC / "autoorg.js").read_text(encoding="utf-8")
    assert 'from "./orgtree.js"' in auto
    assert "폴더 구조 다시 짜기…" in auto and "여러 단계 폴더로 다시 나눕니다" in auto
    assert "AI가 폴더 구조부터 만들기…" in auto
    assert "openRun(tree, { bootstrap: true })" not in auto
    assert "applied: (done) => applied(tree, done)" in auto
    assert "회사" not in auto
    css = (STATIC / "autoorg.css").read_text(encoding="utf-8")
    assert "ot-dialog" in css and ".ot-d3" in css


def test_the_roles_of_the_tree_are_there():
    for needle in ('role: "tree"', 'role: "treeitem"', '"aria-level"', '"aria-expanded"', '"ArrowLeft"', '"F2"', 'type: "range"'):
        assert needle in SRC, needle
