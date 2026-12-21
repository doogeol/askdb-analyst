"""Mind map: the page's layout and reader give what the server's give (design mindmap §7, §14 L9).

Skipped without `askdb/static/mindmaplayout.js` or a JavaScript engine (`jsc -m` on macOS, else `node`). Then
`test_mindmap_layout.py` still checks the Python side, and the corpus files are what the two sides share."""
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import mindmap as m, mindmap_svg as v, web

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
LAYOUT, MODEL = web.STATIC / "mindmaplayout.js", web.STATIC / "mindmapmodel.js"
pytestmark = pytest.mark.skipif(ENGINE is None or not LAYOUT.is_file() or not MODEL.is_file(),
                                reason="no JavaScript engine here, or the page's layout is not in this build")
HERE = Path(__file__).parent

PROBE = r"""
import { layout } from "%LAYOUT%";
import { parseOutline } from "%MODEL%";
const data = %DATA%;
const out = { layouts: [], parsed: [] };
for (const c of data.layouts) {
  out.layouts.push(layout(c.tree, { open: c.open ? new Set(c.open) : undefined, all: c.all ? new Set(c.all) : undefined, mode: c.mode }));
}
for (const source of data.sources) out.parsed.push(parseOutline(source));
(globalThis.print || console.log)(JSON.stringify(out));
"""


def uri(path: Path) -> str:
    return path.as_uri() if "node" in ENGINE[0] else str(path)


def random_cases(count: int) -> list[dict]:
    rng = random.Random(404)
    out = []
    for k in range(count):
        size = rng.choice([1, 2, 5, 12, 30, 80, 200])
        nodes = [{"label": "뿌리 " + "가" * rng.randint(0, 30), "children": []}]
        for i in range(size - 1):
            parent = rng.choice(nodes[-rng.randint(1, min(len(nodes), 8)):])
            nodes.append({"label": rng.choice(["가", "긴 이름의 가지 하나", "WIDE LETTERS", "x" * 40, "한국어 English 혼합 아주 길게 이어지는 가지 이름입니다", "🙂 웃음", "ab cd"]) + f" {i}",
                          "children": []})
            parent["children"].append(nodes[-1])
        tree = m.clean({"title": "t", "root": nodes[0]})[0]
        ids = [n["id"] for n, _, _ in m.walk(tree)]
        out.append({"name": f"random {k}", "tree": tree, "mode": rng.choice(["auto", "right", "both"]),
                    "open": None if rng.random() < 0.4 else [i for i in ids if rng.random() < 0.75],
                    "all": None if rng.random() < 0.8 else [i for i in ids if rng.random() < 0.3]})
    return out


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    hand = json.loads((HERE / "mindmap_layout_cases.json").read_text(encoding="utf-8"))
    corpus = json.loads((HERE / "mindmap_cases.json").read_text(encoding="utf-8"))
    cases = [*hand, *random_cases(100)]
    data = {"layouts": [{k: c[k] for k in ("tree", "open", "all", "mode")} for c in cases], "sources": [c["source"] for c in corpus]}
    probe = tmp_path_factory.mktemp("mirror") / "probe.mjs"
    probe.write_text(PROBE.replace("%LAYOUT%", uri(LAYOUT)).replace("%MODEL%", uri(MODEL)).replace("%DATA%", json.dumps(data)),
                     encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    return cases, corpus, json.loads(done.stdout.strip().splitlines()[-1])


def test_the_layouts_agree_to_the_last_digit(run):
    cases, _, got = run
    assert len(got["layouts"]) == len(cases)
    for case, js in zip(cases, got["layouts"]):
        assert js == v.layout(case["tree"], case["open"], case["all"], case["mode"]), case["name"]


def test_the_page_reads_the_corpus_as_the_server_does(run):
    _, corpus, got = run
    for case, js in zip(corpus, got["parsed"]):
        assert js == case["tree"], case["name"]
