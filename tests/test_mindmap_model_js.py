"""The mind map's model in the page (static/mindmapmodel.js, design mindmap §2, §3, §7.1, §8.1), run in a JavaScript engine.

parseOutline is compared with the shared corpus (tests/mindmap_cases.json, written by the server track) when it is there;
the ids are checked against hashlib here, so that the page and askdb/mindmap.py give a branch the same id."""
import base64
import hashlib
import json
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest


JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
CASES = Path(__file__).with_name("mindmap_cases.json")

NOTE = """제목: 영업 계획
만든 곳: 노트 노트/영업_계획.md | 노트/위험_목록.md
- 영업 계획 ^r
  - 목표 ^a7c2k9!
    > 분기별 매출 목표와 담당
    @ 노트/영업_계획.md#목표
    - 1분기 12억 ^m2x81p
  - 위험 ^q0d4ha
    @ 노트/위험_목록.md
    - 환율 ^t5n7bz+
      > 환율이 5% 넘게 움직이면 가격표를 다시 냅니다
  - 일정 ^h8w3ce~
"""

PROBE = r"""
import * as M from "%MODEL%";
const out = {};
const NOTE = %NOTE%;
const CASES = %CASES%;

// ids: the same as hashlib gives
out.ids = [["r", "목표"], ["r", "Goals & Plans"], ["a7c2k9", "1분기 12억"], ["r", "ＡＢＣ"], ["r", "straße"]].map(([p, l]) => [p, l, M.nodeId(p, l, new Set())]);
out.taken = [M.nodeId("r", "목표", new Set()), M.nodeId("r", "목표", new Set([M.nodeId("r", "목표", new Set())]))];
out.sha = M.sha1("abc").map((v) => v.toString(16).padStart(8, "0")).join("");

// the example of the design
const t = M.parseOutline(NOTE);
out.note = t;

// tolerant reading
const read = (text) => M.parseOutline(text);
const labels = (tree) => [...M.walk(tree)].map(([n, , d]) => `${d}:${n.label}`);
out.tab = labels(read("- a\n\t- b\n\t\t- c\n\t- d"));
out.odd = labels(read("- a\n   - b\n      - c\n   - d\n - e"));
out.heads = labels(read("# 제목\n## 가\n### 가1\n## 나\n- 나1\n- 나2"));
out.numbered = labels(read("1. a\n  1. b\n  2) c"));
out.roots = labels(read("제목: T\n- a\n- b\n- c"));
out.rootsNoTitle = labels(read("- a\n- b"));
out.none = [read(""), read("그냥 글\n여러 줄"), read("> 설명만\n@ a.md")];
out.crlf = labels(read("- a\r\n  - b\r\n"));
out.comment = labels(read("%% 주석\n- a\n\n  - b"));
out.endsWithCaret = (() => { const x = read("- r\n  - 보기 ^word ^abc12\n"); return [x.root.children[0].label, x.root.children[0].id]; })();
out.marks = (() => { const x = read("- r\n  - a ^q1~!+\n"); const n = x.root.children[0]; return [n.edited, n.added, n.folded, n.id]; })();
out.summaryJoin = read("- a\n  > 하나\n  > 둘\n").root.summary;
out.refs = read("- a\n  @ 노트/x.md#소제목\n  @ 대화:c0123456789#e12\n  @ 자료:문서/폴더/f.txt:10-20\n  @ 없는.txt\n  @ 노트/y.md\n").root.sources;
out.headers = (() => { const x = read("title: T\nfrom: 폴더 노트/영업\nlayout: both\nremoved: a1 b2\n- 가"); return [x.title, x.from, x.layout, x.removed]; })();
out.fromKinds = ["위키", "대화 c0123456789", "답 c0123456789 e1", "노트 a.md"].map((o) => read(`만든 곳: ${o}\n- x`).from);
out.headerOnly = read("제목: x\n만든 곳: 위키");
out.deep = (() => { let text = ""; for (let i = 0; i < 9; i += 1) text += `${"  ".repeat(i)}- n${i}\n`; const x = read(text); return [M.count(x), labels(x).pop()]; })();
out.wide = (() => { let text = "- r\n"; for (let i = 0; i < 70; i += 1) text += `  - c${i}\n`; return read(text).root.children.length; })();
out.many = (() => { let text = "- r\n"; for (let i = 0; i < 12; i += 1) { text += `  - b${i}\n`; for (let j = 0; j < 59; j += 1) text += `    - l${i}-${j}\n`; } return M.count(read(text)); })();
out.dupes = labels(read("- r\n  - Same\n    - x\n  - same!\n    - y\n  - other"));
out.chainSame = labels(read("- a\n  - a\n    - b"));
out.emptyLabels = labels(read("- r\n  - \u2028\n    - kept\n"));
out.marks2 = labels(read("- **굵게**\n  - `코드`\n  - __밑줄__"));
out.cut = read("- " + "가".repeat(100)).root.label.length;
out.xss = read("- <script>alert(1)</script>\n  > \"><img src=x onerror=alert(1)>\n").root;
out.cleanIds = (() => { const x = read("- r\n  - a\n  - b\n"); const again = read("- r\n  - a\n"); return [x.root.children[0].id === again.root.children[0].id, new Set([...M.walk(x)].map(([n]) => n.id)).size]; })();

// the corpus
out.corpus = CASES ? CASES.map((c) => { const got = M.parseOutline(c.source); return [c.name, JSON.stringify(got) === JSON.stringify(c.tree), got ? JSON.stringify(got).slice(0, 300) : null]; }) : null;

// visible
const mk = (label, kids = [], extra = {}) => ({ id: extra.id || label, label, summary: "", sources: [], edited: false, added: false, folded: false, children: kids, ...extra });
const wrapT = (root) => ({ version: 1, title: "t", from: null, layout: "auto", removed: [], root });
const flat = (n) => wrapT(mk("r", Array.from({ length: n - 1 }, (_, i) => mk(`c${i}`, [], { id: `c${i}` }))));
const deepT = (n) => { // r, 3 branches each with a chain, n nodes in all
  const kids = [mk("b0", [], { id: "b0" }), mk("b1", [], { id: "b1" }), mk("b2", [], { id: "b2" })];
  let left = n - 4, at = 0;
  const tails = kids.map((k) => k);
  while (left > 0) { const k = mk(`x${left}`, [], { id: `x${left}` }); tails[at % 3].children.push(k); tails[at % 3] = k; at += 1; left -= 1; }
  return wrapT(mk("r", kids, { id: "r" }));
};
const ids = (set) => [...set].sort();
out.open60 = ids(M.defaultOpen(deepT(60)));
out.open61 = ids(M.defaultOpen(deepT(61)));
out.openFolded = (() => { const tree = deepT(20); tree.root.children[1].folded = true; return ids(M.defaultOpen(tree)); })();
out.openLeaf = ids(M.defaultOpen(flat(5)));
out.more12 = M.visible(flat(13), new Set(["r"])).children.length;
out.more13 = (() => { const v = M.visible(flat(14), new Set(["r"])); return [v.children.length, v.children[v.children.length - 1]]; })();
out.moreAll = M.visible(flat(14), new Set(["r"]), new Set(["r"])).children.length;
out.closed = (() => { const v = M.visible(flat(14), new Set()); return [v.children.length, v.hidden]; })();

// edits
const base = M.parseOutline("- 영업 ^r\n  - 목표 ^a\n    - 1분기 ^m\n  - 위험 ^b\n    - 환율 ^c!\n  - 일정 ^d\n");
const ed = {};
const r1 = M.rename(base, "a", "새 목표");
ed.rename = [r1.root.children[0].label, r1.root.children[0].edited, r1.root.children[0].id, base.root.children[0].label, base.root.children[0].edited];
ed.renameSame = M.rename(base, "a", "목표") === base;
const r2 = M.describe(base, "a", "설명");
ed.describe = [r2.root.children[0].summary, r2.root.children[0].edited];
const add = M.addChild(base, "d", "하위", "u12345");
ed.addChild = [add.root.children[2].children.map((n) => [n.id, n.label, n.edited])];
ed.addChildId = M.newId(base).startsWith("u") && M.newId(base).length === 6;
const sib = M.addSibling(base, "a", "옆", "u99999");
ed.addSibling = sib.root.children.map((n) => n.id);
ed.addSiblingRoot = M.addSibling(base, "r") === base;
const rm = M.remove(base, "b");
ed.remove = [rm.root.children.map((n) => n.id), rm.removed];   // c is edited: no tombstone for it
ed.removeRoot = M.remove(base, "r") === base;
const rm2 = M.remove(base, "a");
ed.removeTomb = rm2.removed;
const mv = M.move(base, "m", "d");
ed.move = [mv.root.children[2].children.map((n) => [n.id, n.edited]), mv.root.children[0].children.length];
ed.moveIndex = M.move(base, "d", "r", 0).root.children.map((n) => n.id);
ed.moveSelf = M.move(base, "a", "m") === base;
ed.moveSelf2 = M.move(base, "a", "a") === base;
ed.moveRoot = M.move(base, "r", "a") === base;
ed.moveSame = M.move(base, "a", "r", 2).root.children.map((n) => n.id);
const fold = M.setFolded(base, "b", true);
ed.folded = [fold.root.children[1].folded, base.root.children[1].folded, M.setFolded(base, "b", false) === base];
ed.layout = [M.setLayout(base, "both").layout, M.setLayout(base, "auto") === base, M.setLayout(base, "x") === base];
ed.save = JSON.stringify(M.forSave({ ...base, root: { ...base.root, sources: [{ kind: "page", path: "a.md", title: "T", found: true }] } }).root.sources);
out.edits = ed;
out.find = [M.find(base, "목"), M.find(base, "ㅁ"), M.find(base, ""), M.find(M.describe(base, "d", "가격표 개정"), "가격"), M.find(base, "ＭＡ")];

// history: 100 undo steps come back to the first tree
let tree = base, h = new M.History(base);
for (let i = 0; i < 120; i += 1) tree = h.push(M.rename(tree, "a", `이름 ${i}`));
let steps = 0;
while (h.canUndo) { h.undo(); steps += 1; }
out.history = [steps, h.now.root.children[0].label, h.canRedo];
let ups = 0;
while (h.canRedo) { h.redo(); ups += 1; }
out.redo = [ups, h.now.root.children[0].label];
(globalThis.print || console.log)(JSON.stringify(out));
"""


def b32_id(parent: str, label: str) -> str:
    folded = unicodedata.normalize("NFKC", label).casefold()
    key = "".join(ch for ch in folded if ch.isalnum())
    return base64.b32encode(hashlib.sha1(f"{parent}/{key}".encode()).digest())[:6].decode().lower()


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mmmodel")
    model = STATIC / "mindmapmodel.js"
    path = model.as_uri() if "node" in ENGINE[0] else str(model)
    cases = json.dumps(json.loads(CASES.read_text(encoding="utf-8"))) if CASES.is_file() else "null"
    probe = tmp / "probe.mjs"
    probe.write_text(PROBE.replace("%MODEL%", path).replace("%NOTE%", json.dumps(NOTE)).replace("%CASES%", cases), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_ids_are_the_ones_python_gives(got):
    assert got["sha"] == hashlib.sha1(b"abc").hexdigest()
    for parent, label, found in got["ids"]:
        assert found == b32_id(parent, label), (parent, label)
    first, second = got["taken"]
    assert second != first and second[:5] == first[:5]


def test_the_note_of_the_design_is_read_whole(got):
    tree = got["note"]
    assert tree["title"] == "영업 계획" and tree["from"] == {"type": "notes", "paths": ["노트/영업_계획.md", "노트/위험_목록.md"]}
    root = tree["root"]
    assert root["id"] == "r" and [c["label"] for c in root["children"]] == ["목표", "위험", "일정"]
    goal, risk, plan = root["children"]
    assert goal["id"] == "a7c2k9" and goal["edited"] and goal["summary"] == "분기별 매출 목표와 담당"
    assert goal["sources"] == [{"kind": "page", "path": "노트/영업_계획.md", "heading": "목표"}]
    assert goal["children"][0]["id"] == "m2x81p" and risk["children"][0]["added"] and plan["folded"] and not plan["edited"]
    assert risk["children"][0]["summary"].startswith("환율이 5%")


def test_tolerant_reading(got):
    assert got["tab"] == ["0:a", "1:b", "2:c", "1:d"]
    assert got["odd"] == ["0:a", "1:b", "2:c", "1:d", "1:e"]
    assert got["heads"] == ["0:마인드맵", "1:제목", "2:가", "3:가1", "2:나", "1:나1", "1:나2"]   # a bullet at the left edge is a new top node, as in askdb/mindmap.py
    assert got["numbered"] == ["0:a", "1:b", "1:c"]
    assert got["roots"] == ["0:T", "1:a", "1:b", "1:c"] and got["rootsNoTitle"] == ["0:마인드맵", "1:a", "1:b"]
    assert got["none"] == [None, None, None]
    assert got["crlf"] == ["0:a", "1:b"] and got["comment"] == ["0:a", "1:b"]
    assert got["endsWithCaret"] == ["보기 ^word", "abc12"]
    assert got["marks"] == [True, True, True, "q1"]
    assert got["summaryJoin"] == "하나 둘"
    assert got["refs"] == [{"kind": "page", "path": "노트/x.md", "heading": "소제목"}, {"kind": "chat", "cid": "c0123456789", "eid": "e12"},
                           {"kind": "doc", "source": "문서", "path": "폴더/f.txt", "lines": "10-20"}, {"kind": "page", "path": "노트/y.md"}]
    assert got["headers"] == ["T", {"type": "folder", "path": "노트/영업"}, "both", ["a1", "b2"]]
    assert got["fromKinds"] == [{"type": "wiki"}, {"type": "chat", "cid": "c0123456789"}, {"type": "answer", "cid": "c0123456789", "eid": "e1"},
                                {"type": "notes", "paths": ["a.md"]}]
    assert got["headerOnly"] is None


def test_limits_and_repairs(got):
    assert got["deep"] == [7, "6:n6"]          # nine levels: the root and six below it stay
    assert got["wide"] == 60 and got["many"] == 500
    assert got["dupes"] == ["0:r", "1:Same", "2:x", "2:y", "1:other"]
    assert got["chainSame"] == ["0:a", "1:b"]
    assert got["emptyLabels"] == ["0:r", "1:kept"]
    assert got["marks2"] == ["0:굵게", "1:코드", "1:밑줄"]
    assert got["cut"] == 80
    assert got["xss"]["label"] == "<script>alert(1)</script>" and "onerror" in got["xss"]["summary"]   # only text: the page never reads it as markup
    assert got["cleanIds"] == [True, 3]


def test_the_corpus_of_the_server_track_reads_the_same(got):
    if got["corpus"] is None:
        pytest.skip("tests/mindmap_cases.json is not there yet")
    wrong = [(name, text) for name, same, text in got["corpus"] if not same]
    assert wrong == []


def test_what_is_shown_at_first_and_the_more_node(got):
    assert {"r", "b0", "b1", "b2"} <= set(got["open60"]) and len(got["open60"]) > 40   # 60 nodes: everything with children is open
    assert len(got["open60"]) > len(got["open61"])             # 61: only the first two levels
    assert got["open61"] == ["b0", "b1", "b2", "r"]
    assert got["openFolded"] == ["b0", "b2", "r"]              # a folded node starts folded; the rest of the top is open
    assert got["openLeaf"] == ["r"]
    assert got["more12"] == 12
    assert got["more13"][0] == 12 and got["more13"][1]["more"] and got["more13"][1]["label"] == "더 보기 (2개)"
    assert got["moreAll"] == 13 and got["closed"] == [0, 13]


def test_edits_return_new_trees_and_keep_the_rules(got):
    e = got["edits"]
    assert e["rename"] == ["새 목표", True, "a", "목표", False] and e["renameSame"]
    assert e["describe"] == ["설명", True]
    assert e["addChild"] == [[["u12345", "하위", True]]] and e["addChildId"]
    assert e["addSibling"] == ["a", "u99999", "b", "d"] and e["addSiblingRoot"]
    assert e["remove"] == [["a", "d"], ["b"]] and e["removeRoot"]
    assert e["removeTomb"] == ["m", "a"] or sorted(e["removeTomb"]) == ["a", "m"]
    assert e["move"] == [[["m", True]], 0]
    assert e["moveIndex"] == ["d", "a", "b"]
    assert e["moveSelf"] and e["moveSelf2"] and e["moveRoot"]
    assert e["moveSame"] == ["b", "d", "a"]
    assert e["folded"] == [True, False, True] and e["layout"] == ["both", True, True]
    assert e["save"] == '[{"kind":"page","path":"a.md"}]'


def test_find_and_history(got):
    assert got["find"][0] == ["a"] and got["find"][1] == [] and got["find"][2] == [] and got["find"][3] == ["d"] and got["find"][4] == []
    steps, label, redo = got["history"]
    assert steps == 100 and label == "이름 19" and redo is True   # a hundred steps are kept, the oldest are dropped
    assert got["redo"] == [100, "이름 119"]
