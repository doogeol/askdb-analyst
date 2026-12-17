"""The layout gate's page half (static/layoutqa.js geometry, static/tableqa.js), run in a bare JavaScript engine
(docs/design-layout-qa.md §4, §5, §8). No DOM: the modules must import without one."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web

STATIC = Path(web.STATIC)
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def js(tmp_path, body: str, **given):
    """Runs `body` with layoutqa.js as L and tableqa.js as T; `out(value)` gives the value back."""
    node = "node" in ENGINE[0]
    path = lambda name: json.dumps((STATIC / name).as_uri() if node else str(STATIC / name))  # noqa: E731
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as L from {path('layoutqa.js')};\nimport * as T from {path('tableqa.js')};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def box(id, l, t, r, b, **more):
    return {"id": id, "l": l, "t": t, "r": r, "b": b, **more}


def route(id, a, b, pts, **more):
    return {"id": id, "a": a, "b": b, "pts": pts, "both": False, **more}


A, B, C = box("A", 20, 20, 120, 60), box("B", 20, 140, 120, 180), box("C", 160, 80, 260, 120)
STAGE = {"w": 300, "h": 200}
DOWN = route("e0", "A", "B", [[70, 60], [70, 140]])


def tag(edge, l, t, r, b):
    return {"edge": edge, "l": l, "t": t, "r": r, "b": b}


# rule -> (a drawing that has it, a neighbour without it)
CASES = {
    "node_overlap": ({"boxes": [A, box("D", 100, 40, 200, 90)]}, {"boxes": [A, box("D", 130, 40, 200, 90)]}),
    "out_of_bounds": ({"boxes": [box("A", 20, -5, 120, 40)], "stage": STAGE}, {"boxes": [box("A", 20, 5, 120, 40)], "stage": STAGE}),
    "text_overflow": ({"boxes": [box("A", 20, 20, 120, 60, text={"l": 10, "t": 25, "r": 130, "b": 40})], "stage": STAGE},
                      {"boxes": [box("A", 20, 20, 120, 60, text={"l": 30, "t": 25, "r": 110, "b": 40})], "stage": STAGE}),
    "endpoint_off": ({"boxes": [A, B], "routes": [route("e0", "A", "B", [[70, 66], [70, 140]])]},
                     {"boxes": [A, B], "routes": [DOWN]}),
    "head_dir": ({"boxes": [A, B], "routes": [route("e0", "A", "B", [[70, 60], [70, 140]], head={"tip": [70, 140], "l": [60, 132], "r": [80, 148]})]},
                 {"boxes": [A, B], "routes": [route("e0", "A", "B", [[70, 60], [70, 140]], head={"tip": [70, 140], "l": [66, 132], "r": [74, 132]})]}),
    "through_node": ({"boxes": [A, B, box("C", 40, 90, 100, 110)], "routes": [DOWN]},
                     {"boxes": [A, B, C], "routes": [DOWN]}),
    "self_loop_same": ({"boxes": [A], "routes": [route("e0", "A", "A", [[120, 30], [140, 30], [140, 50], [120, 50]], self=True),
                                                 route("e1", "A", "A", [[120, 30], [140, 30], [140, 50], [120, 50]], self=True)]},
                       {"boxes": [A], "routes": [route("e0", "A", "A", [[120, 30], [140, 30], [140, 50], [120, 50]], self=True),
                                                 route("e1", "A", "A", [[120, 36], [160, 36], [160, 56], [120, 56]], self=True)]}),
    "tag_on_node": ({"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 90, 40, 130, 70)]},
                    {"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 76, 90, 116, 104)]}),
    "tag_on_tag": ({"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 76, 90, 116, 104), tag("e1", 80, 94, 120, 108)]},
                   {"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 76, 90, 116, 104), tag("e1", 120, 94, 160, 108)]}),
    "tag_on_line": ({"boxes": [A, B, C], "routes": [DOWN, route("e1", "C", "B", [[200, 120], [200, 160], [120, 160]])],
                     "tags": [tag("e0", 190, 130, 230, 144)]},
                    {"boxes": [A, B, C], "routes": [DOWN, route("e1", "C", "B", [[200, 120], [200, 160], [120, 160]])],
                     "tags": [tag("e0", 76, 90, 116, 104)]}),
    "tag_far": ({"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 230, 90, 270, 104)]},
                {"boxes": [A, B], "routes": [DOWN], "tags": [tag("e0", 76, 90, 116, 104)]}),
    "collinear": ({"routes": [route("e0", "A", "B", [[20, 100], [120, 100]]), route("e1", "C", "B", [[40, 106], [140, 106]])]},
                  {"routes": [route("e0", "A", "B", [[20, 100], [120, 100]]), route("e1", "C", "B", [[40, 124], [140, 124]])]}),
    "track_tight": ({"routes": [route("e0", "A", "B", [[20, 100], [120, 100]]), route("e1", "C", "B", [[20, 111], [120, 111]])]},
                    {"routes": [route("e0", "A", "B", [[20, 100], [120, 100]]), route("e1", "C", "B", [[20, 113], [120, 113]])]}),
    "crossing": ({"routes": [route("e0", "A", "B", [[20, 100], [120, 100]]), route("e1", "C", "B", [[70, 60], [70, 140]])]},
                 {"routes": [route("e0", "A", "B", [[20, 100], [60, 100]]), route("e1", "C", "B", [[70, 60], [70, 140]])]}),
    "heads_piled": ({"boxes": [B], "routes": [route("e0", "A", "B", [[60, 100], [60, 140]]), route("e1", "C", "B", [[66, 100], [66, 140]])]},
                    {"boxes": [B], "routes": [route("e0", "A", "B", [[50, 100], [50, 140]]), route("e1", "C", "B", [[80, 100], [80, 140]])]}),
    "along_frame": ({"frames": [{"l": 10, "t": 10, "r": 200, "b": 100}], "routes": [route("e0", "A", "B", [[30, 101], [180, 101]])]},
                    {"frames": [{"l": 10, "t": 10, "r": 200, "b": 100}], "routes": [route("e0", "A", "B", [[30, 112], [180, 112]])]}),
    "aspect": ({"stage": {"w": 900, "h": 100, "view": 680}}, {"stage": {"w": 900, "h": 400, "view": 680}}),
    "small_text": ({"stage": {"w": 300, "h": 200, "minText": 9.5}}, {"stage": {"w": 300, "h": 200, "minText": 12.4}}),
}


@needs_js
def test_every_rule_of_the_page_fires_on_its_fixture_and_not_on_the_clean_neighbour(tmp_path):
    [seen, results] = js(tmp_path, "out([...L.SEEN]); out(Object.fromEntries(Object.entries(CASES).map(([rule, [bad, good]]) => "
                                   "[rule, [L.check(bad).counts[rule] || 0, L.check(good).counts[rule] || 0]])));", CASES=CASES)
    assert set(CASES) == set(seen)   # a rule the page claims to see has its fixture
    assert {rule: pair for rule, pair in results.items() if not (pair[0] >= 1 and pair[1] == 0)} == {}


@needs_js
def test_hard_rules_cost_a_thousand_and_soft_ones_their_weight(tmp_path):
    [hard, soft, clean] = js(tmp_path, "out(L.check(H)); out(L.check(S)); out(L.check(K));",
                            H=CASES["node_overlap"][0], S=CASES["collinear"][0], K=CASES["node_overlap"][1])
    assert hard["hard"] == 1 and hard["score"] == 1000
    assert soft["hard"] == 0 and soft["score"] == 15 and soft["items"][0]["rule"] == "collinear"
    assert clean == {"items": [], "counts": {}, "hard": 0, "score": 0}


@needs_js
def test_the_ids_weights_and_limit_are_those_of_the_python_checker(tmp_path):
    [ids, weights, ok] = js(tmp_path, "out(L.RULES); out(L.WEIGHTS); out(L.OK);")
    assert len(ids) == 21 and len(set(ids)) == 21
    assert set(weights) <= set(ids) and ok == 24 and weights["collinear"] == 15 and weights["small_text"] == 40
    layout_qa = pytest.importorskip("askdb.layout_qa", reason="the Python checker is another change")
    assert list(ids) == list(layout_qa.RULES) and weights == layout_qa.WEIGHTS and ok == layout_qa.OK


@needs_js
def test_the_sentences_are_those_of_the_python_checker(tmp_path):
    layout_qa = pytest.importorskip("askdb.layout_qa", reason="the Python checker is another change")
    [say] = js(tmp_path, "out(L.SAY);")
    for rule, text in layout_qa.FIXED.items():
        assert say[rule] == [text, layout_qa.LEFT.get(rule, "")], rule
    assert say["flip"][0] == layout_qa.STRUCTURE["flip_tb"]
    assert say["ladder"][0] == layout_qa.STRUCTURE["ladder"] and say["wrap"][0] == layout_qa.STRUCTURE["wrap"]


@needs_js
def test_ports_stay_twelve_apart_while_the_side_has_room_and_report_when_it_has_none(tmp_path):
    [spread, crowded, fits, one] = js(tmp_path, "out([2, 3, 5, 8].map((n) => L.spreadPorts(200, n))); out(L.spreadPorts(40, 4)); "
                                              "out([[200, 8], [40, 4], [100, 5], [100, 9]].map(([len, n]) => L.portsFit(len, n))); out(L.spreadPorts(80, 1));")
    for offsets in spread:
        assert all(b - a >= 12 for a, b in zip(offsets, offsets[1:])) and 0 <= offsets[0] and offsets[-1] <= 200
    assert all(0 <= p <= 40 for p in crowded) and crowded == sorted(crowded)
    assert fits == [True, False, True, False] and one == [40]


@needs_js
def test_tracks_keep_runs_apart_in_the_order_that_crosses_least(tmp_path):
    runs = [{"id": "i", "a": 0, "b": 100}, {"id": "j", "a": 50, "b": 150}]
    [two, many, same] = js(tmp_path, "out(Object.fromEntries(L.assignTracks(R, 0, 60))); "
                                    "out(Object.fromEntries(L.assignTracks(M, 0, 80))); out(Object.fromEntries(L.assignTracks(N, 0, 60)));",
                           R=runs, M=[{"id": k, "a": k * 5, "b": 100 + k * 5} for k in range(4)],
                           N=[{"id": "p", "a": 0, "b": 40}, {"id": "q", "a": 60, "b": 100}])
    assert two["j"] < two["i"] and two["i"] - two["j"] >= 12   # j starts left of where i ends and leaves i's end clear
    assert all(6 <= v <= 74 for v in many.values()) and sorted(many.values())[0] + 12 <= sorted(many.values())[1]
    assert same["p"] == same["q"]   # runs that never meet share a track
    # drawn, the two runs do not cross each other
    [made] = js(tmp_path, "const t = L.assignTracks(R, 0, 60); const r = (id, a, b) => ({ id, a: 'x', b: 'y', both: false, pts: [[a, 0], [a, t.get(id)], [b, t.get(id)], [b, 60]] });"
                          "out(L.check({ routes: [r('i', 0, 100), r('j', 50, 150)] }).counts);", R=runs)
    assert made.get("crossing", 0) == 0 and made.get("collinear", 0) == 0


@needs_js
def test_lanes_tags_and_the_direction_rule(tmp_path):
    taken = [{"l": 60, "t": 80, "r": 130, "b": 100}]
    [lane, spot, flips] = js(tmp_path, "out(L.lanes(3, 100, 12)); out(L.placeTag({ id: 'e0', pts: [[20, 100], [220, 100]] }, { w: 40, h: 12 }, TAKEN)); "
                                      "out([[1030, 720], [725, 720], [720, 720], [1118, 1100]].map(([a, b]) => L.needsFlip(a, b)));", TAKEN=taken)
    assert lane == [100, 112, 124]
    assert not (spot["l"] < 130 and spot["r"] > 60 and spot["t"] < 100 and spot["b"] > 80) and spot["anchor"] == "middle"
    assert flips == [True, False, False, True]


@needs_js
def test_the_record_has_the_shared_shape_and_folds_a_long_list(tmp_path):
    [clean, fixed, unfixed, long] = js(tmp_path, """
const before = L.check(BAD), after = L.check(GOOD);
out(L.summarize(after, after, []));
out(L.summarize(before, after, [{ rule: "flip", n: 1 }]));
out(L.summarize(before, before, []));
out(L.summarize({ counts: {}, items: [] }, { counts: {}, items: [], hard: 0, score: 0 }, Array.from({ length: 15 }, (_, k) => ({ rule: "ports", n: k + 1 }))));
""", BAD=CASES["node_overlap"][0], GOOD=CASES["node_overlap"][1])
    keys = {"v", "what", "state", "plan", "score", "fixed", "left", "view", "min_text_px", "natural"}
    assert all(set(r) == keys and r["v"] == 1 for r in (clean, fixed, unfixed, long))
    assert (clean["state"], clean["fixed"], clean["left"]) == ("pass", [], [])
    assert fixed["state"] == "fixed" and [f["rule"] for f in fixed["fixed"]] == ["flip", "node_overlap"]
    assert all(set(f) == {"rule", "n", "text"} and f["text"] for f in fixed["fixed"])
    assert unfixed["state"] == "unfixed" and unfixed["left"][0]["hard"] is True and "남아" in unfixed["left"][0]["text"]
    assert len(long["fixed"]) == 12 and long["fixed"][-1]["rule"] == "more" and long["fixed"][-1]["n"] == 4


@needs_js
def test_every_sentence_is_korean_and_never_says_the_company(tmp_path):
    [say] = js(tmp_path, "out(L.SAY);")
    assert len(say) >= 21
    for rule, (done, left) in say.items():
        for text in (done, left):
            assert "회사" not in text, rule
            assert not text or re.search(r"[가-힣]", text), rule
    assert say["collinear"] == ["겹쳐 보이던 선 {n}곳을 띄웠습니다", "선이 겹쳐 보이는 곳이 {n}곳 남아 있습니다"]


@needs_js
def test_the_table_module_imports_without_a_page_and_does_nothing_until_asked(tmp_path):
    [names, same] = js(tmp_path, "out(Object.keys(T).sort()); out(T.checkIn(null, { now: true }) === undefined);")
    assert {"checkIn", "checkTable", "inspectTable", "repairTable", "bindArrows", "qaNote"} <= set(names) and same is True


def test_the_new_files_make_no_markup_and_set_no_styles_but_custom_properties():
    for name in ("layoutqa.js", "tableqa.js", "wikidiagram.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text and "eval(" not in text, name
        assert "style=" not in text and "cssText" not in text, name
        for found in re.finditer(r"\.style\b[^\n]{0,24}", text):
            assert found.group(0).startswith('.style.setProperty("--'), (name, found.group(0))
        assert "회사" not in text, name
    assert "회사" not in (STATIC / "layoutqa.css").read_text(encoding="utf-8")
