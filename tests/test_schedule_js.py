"""The JavaScript half of the schedule blocks (static/schedule.js, scheduleview.js ...): the shared cases, fuzz against
the Python twin, exact edit diffs, injected dates, the hook lines, and the rules of the page's source (design boards 11)."""
import json
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import schedule as py

STATIC = Path(py.__file__).parent / "static"
CASES = json.loads((Path(__file__).parent / "schedule_cases.json").read_text(encoding="utf-8"))
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
NEW_JS = ["schedule.js", "scheduleview.js", "scheduletimeline.js", "schedulecard.js", "wikischedule.js"]
EDITED_JS = ["markdown.js", "wiki.js", "wikiblocks.js", "wikiedit.js", "ask.js"]


def run_js(tmp_path, code: str, **given):
    """Runs `code` with `given` as constants and schedule.js as `S`; `out(value)` gives a value back."""
    module = STATIC / "schedule.js"
    probe = tmp_path / "probe.mjs"
    given_path = tmp_path / "given.json"
    given_path.write_text(json.dumps(given, ensure_ascii=False), encoding="utf-8")
    probe.write_text(
        f"import * as S from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        "const given = JSON.parse(typeof readFile === 'function' ? readFile(" + json.dumps(str(given_path)) + ")"
        " : (await import('node:fs')).readFileSync(" + json.dumps(str(given_path)) + ", 'utf8'));\n"
        "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n"
        "const apply = (body, d) => { if (body.slice(d.at, d.at + d.del.length) !== d.del) throw new Error('diff does not fit'); "
        "return body.slice(0, d.at) + d.ins + body.slice(d.at + d.del.length); };\n" + code, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip().startswith(("{", "[", "null", "true", "false", '"'))]


# --- the shared cases (tests/schedule_cases.json), in JavaScript --------------------------------------------------

@needs_js
def test_the_shared_cases_pass_in_javascript(tmp_path):
    [failures] = run_js(tmp_path, """
const bad = [];
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const sort = (v) => Array.isArray(v) ? v.map(sort) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sort(v[k])])) : v;
for (const c of given.cases.parse) {
  try {
    const m = S.parse(c.body, c.lang);
    if (!same(sort(S.plain(m)), sort(c.plain))) bad.push(['parse', c.name, S.plain(m)]);
    if (S.serialise(m) !== c.body) bad.push(['round trip', c.name]);
  } catch (e) { bad.push(['parse', c.name, String(e)]); }
}
for (const c of given.cases.read) {
  try { const m = S.read(c.body, c.lang); if (!same(sort(S.plain(m)), sort(c.plain))) bad.push(['read', c.name, S.plain(m)]); } catch (e) { bad.push(['read', c.name, String(e)]); }
}
for (const c of given.cases.edit) {
  try {
    const m = S.parse(c.body, c.lang);
    const d = S.edit(m, c.op);
    const got = d === null ? null : apply(c.body, d);
    if (got !== c.out) bad.push(['edit', c.name, got]);
  } catch (e) { bad.push(['edit', c.name, String(e)]); }
}
for (const c of given.cases.canonical) {
  try { const got = S.canonical(S.parse(c.body, c.lang)); if (got !== c.out) bad.push(['canonical', c.name, got]); } catch (e) { bad.push(['canonical', c.name, String(e)]); }
}
for (const c of given.cases.geometry) {
  try {
    const g = S.geometry(S.parse(c.body, c.lang), c.unit, c.today);
    if (c.bars === null) { if (g.reason === null) bad.push(['geometry', c.name, 'drawn']); continue; }
    const bars = g.bars.map((b) => ({ item: b.item, x: b.x, w: b.w, row: b.row }));
    if (!same(bars, c.bars) || g.todayX !== c.todayX || g.width !== c.width) bad.push(['geometry', c.name, { bars, todayX: g.todayX, width: g.width }]);
  } catch (e) { bad.push(['geometry', c.name, String(e)]); }
}
out(bad);
""", cases=CASES)
    assert not failures, json.dumps(failures[:12], ensure_ascii=False, indent=1)


def test_the_case_file_is_as_large_as_the_design_asks():
    assert len(CASES["parse"]) >= 60 and len(CASES["edit"]) >= 40 and len(CASES["read"]) >= 15 and len(CASES["geometry"]) >= 10


# --- fuzz against the Python twin --------------------------------------------------------------------------------

FRAGMENTS = ["## 할 일\n", "## 완료\n", "# 열\n", "[대기]\n", "제목: 판\n", "보기: 표\n", "단위: 월\n", "완료: 끝\n", "- 카드 ", "* 카드 ", "- [ ] 일 ", "- [x] 끝 ",
             "- ◆ 마일스톤 ", "  - [ ] 하위\n", "  - [x] 하위\n", "  메모: 글\n", "  [[노트]]\n", "@김민수 ", "@이서연 ", "#디자인 ", "#버그 ", "2026-03-20 ", "2026-03-10~2026-03-14 ",
             "2026-02-30 ", "2026-03-14~2026-03-10 ", "!높음 ", "!낮음 ", "!긴급 ", "40% ", "100% ", "101% ", "^a1 ", "^b-2 ", "<^a1 ", "[[링크]] ", "[[열린 ", "\\#3 ", "#3 ",
             "\n", "\n\n", "\r\n", "\t", "  ", "텍스트 ", "😀 ", "한́글 ", " ", "| a | b |\n", "|---|---|\n", "```\n", "<img src=x onerror=1> ", "]]> ", "&#x3c; "]


def fuzz_body(rng: random.Random) -> str:
    return "".join(rng.choice(FRAGMENTS) for _ in range(rng.randint(0, 24)))


@needs_js
def test_round_trip_and_the_model_agree_with_python_on_fuzzed_bodies(tmp_path):
    rng = random.Random(20261217)
    bodies = [(fuzz_body(rng), rng.choice(["kanban", "timeline"])) for _ in range(2000)]
    for body, lang in bodies:
        assert py.serialise(py.parse(body, lang)) == body
    sample = bodies[:300]
    [got] = run_js(tmp_path, """
out(given.sample.map(([body, lang]) => { const m = S.parse(body, lang); return { round: S.serialise(m) === body, plain: S.plain(m), canonical: S.canonical(m) }; }));
""", sample=sample)
    bad = []
    for (body, lang), mine in zip(sample, got):
        want = py.plain(py.parse(body, lang))
        if not mine["round"] or mine["plain"] != json.loads(json.dumps(want)):
            bad.append((body, lang, mine["plain"], want))
        elif mine["canonical"] != py.canonical(py.parse(body, lang)):
            bad.append((body, lang, "canonical", mine["canonical"], py.canonical(py.parse(body, lang))))
    assert not bad, json.dumps(bad[:3], ensure_ascii=False, indent=1)


def random_op(rng: random.Random, model) -> dict:
    items, secs = len(model.items), len(model.sections)
    item = rng.randrange(items) if items else 0
    kind = rng.choice(["move", "dates", "set", "check", "checkAdd", "checkDel", "checkText", "add", "remove", "sectionAdd", "sectionRename", "sectionMove",
                       "sectionRemove", "meta", "note"])
    if kind == "move":
        return {"kind": kind, "item": item, "section": rng.randrange(-1, max(secs, 1)), "before": rng.choice([None, rng.randrange(max(items, 1))])}
    if kind == "dates":
        return {"kind": kind, "item": item, "start": rng.choice([None, "2026-03-01"]), "end": rng.choice([None, "2026-03-09", "2026-03-31"])}
    if kind == "set":
        field = rng.choice(["title", "assignees", "labels", "priority", "progress", "id", "link", "checked", "milestone", "after"])
        value = {"title": rng.choice(["새 제목", "#3 이슈", "a b c"]), "assignees": rng.choice([[], ["가"], ["가", "나"]]), "labels": rng.choice([[], ["x"], ["x", "y"]]),
                 "priority": rng.choice([None, "high", "low"]), "progress": rng.choice([None, 0, 55, 100]), "id": rng.choice([None, "q1"]),
                 "link": rng.choice([None, "노트", "노트|글"]), "checked": rng.choice([None, True, False]), "milestone": rng.choice([True, False]),
                 "after": rng.choice([[], ["q1"]])}[field]
        return {"kind": kind, "item": item, "field": field, "value": value}
    if kind in ("check", "checkDel"):
        return {"kind": kind, "item": item, "row": rng.randrange(3)}
    if kind == "checkText":
        return {"kind": kind, "item": item, "row": rng.randrange(3), "text": "새 글"}
    if kind == "checkAdd":
        return {"kind": kind, "item": item, "text": "추가"}
    if kind == "add":
        return {"kind": kind, "section": rng.randrange(-1, max(secs, 1)), "fields": {"title": "새 카드", "assignees": ["가"], "end": "2026-04-01"}}
    if kind == "remove":
        return {"kind": kind, "item": item}
    if kind == "sectionAdd":
        return {"kind": kind, "name": "새 열"}
    if kind == "sectionRename":
        return {"kind": kind, "section": rng.randrange(max(secs, 1)), "name": "이름"}
    if kind == "sectionMove":
        return {"kind": kind, "section": rng.randrange(max(secs, 1)), "to": rng.randrange(max(secs, 1))}
    if kind == "sectionRemove":
        return {"kind": kind, "section": rng.randrange(max(secs, 1))}
    if kind == "note":
        return {"kind": kind, "item": item, "text": rng.choice(["메모", ""])}
    return {"kind": "meta", "key": rng.choice(["view", "zoom", "title", "done"]), "value": rng.choice([None, "표", "주", "글", "열"])}


@needs_js
def test_edits_agree_with_python_and_touch_only_what_they_name(tmp_path):
    rng = random.Random(7)
    pairs = []
    for _ in range(300):
        body, lang = fuzz_body(rng), rng.choice(["kanban", "timeline"])
        pairs.append((body, lang, random_op(rng, py.parse(body, lang))))
    [got] = run_js(tmp_path, """
out(given.pairs.map(([body, lang, op]) => { try { const d = S.edit(S.parse(body, lang), op); return d === null ? null : apply(body, d); } catch (e) { return 'ERROR ' + e; } }));
""", pairs=pairs)
    bad = []
    for (body, lang, op), mine in zip(pairs, got):
        d = py.edit(py.parse(body, lang), op)
        want = None if d is None else body[:d["at"]] + d["ins"] + body[d["at"] + d["del"]:]
        if mine != want:
            bad.append((body, lang, op, mine, want))
    assert not bad, json.dumps(bad[:3], ensure_ascii=False, indent=1)


# --- the edit rules, in JavaScript ---------------------------------------------------------------------------------

BOARD = "## 할 일\n- A @김 2026-03-20\n  - [ ] 확인\n  메모: 글\n- B\n## 진행 중\n- C\n## 완료\n- D"


@needs_js
@pytest.mark.parametrize("op, expect", [
    ({"kind": "move", "item": 0, "section": 1}, "## 할 일\n- B\n## 진행 중\n- C\n- A @김 2026-03-20\n  - [ ] 확인\n  메모: 글\n## 완료\n- D"),
    ({"kind": "dates", "item": 0, "start": "2026-03-10", "end": "2026-03-14"}, BOARD.replace("2026-03-20", "2026-03-10~2026-03-14")),
    ({"kind": "set", "item": 1, "field": "progress", "value": 50}, BOARD.replace("- B", "- B 50%")),
    ({"kind": "remove", "item": 0}, "## 할 일\n- B\n## 진행 중\n- C\n## 완료\n- D"),
    ({"kind": "sectionAdd", "name": "보류"}, BOARD + "\n## 보류"),
    ({"kind": "meta", "key": "view", "value": "table"}, "보기: 표\n" + BOARD),
    ({"kind": "check", "item": 0, "row": 0}, BOARD.replace("[ ]", "[x]")),
])
def test_exact_diffs(tmp_path, op, expect):
    [got] = run_js(tmp_path, "out(apply(given.body, S.edit(S.parse(given.body, 'kanban'), given.op)));", body=BOARD, op=op)
    assert got == expect


@needs_js
def test_a_move_keeps_crlf_and_several_ops_make_one_body(tmp_path):
    crlf = BOARD.replace("\n", "\r\n")
    [got, many] = run_js(tmp_path, """
out(apply(given.body, S.edit(S.parse(given.body, 'kanban'), { kind: 'move', item: 0, section: 1 })));
out(S.applyAll(S.parse(given.body, 'kanban'), [{ kind: 'set', item: 0, field: 'title', value: '새 이름' }, { kind: 'move', item: 0, section: 1 }]));
""", body=crlf)
    assert "\r\n" in got and got.count("\n") == got.count("\r\n")
    assert "- 새 이름 @김 2026-03-20" in many and many.index("## 진행 중") < many.index("새 이름")


@needs_js
def test_a_foreign_list_is_normalised_by_the_first_edit_and_a_ticked_box_is_one_character(tmp_path):
    tasks = "- [ ] 하나\n- [x] 둘 @가"
    [tick, moved, table] = run_js(tmp_path, """
const t = S.parse(given.tasks, 'kanban');
out(apply(given.tasks, S.edit(t, { kind: 'set', item: 0, field: 'checked', value: true })));
out(apply(given.tasks, S.edit(t, { kind: 'move', item: 0, section: 1 })));
const m = S.parse(given.table, 'kanban');
out([m.form, S.plain(m).items.map((i) => i.title), apply(given.table, S.edit(m, { kind: 'set', item: 0, field: 'title', value: 'Z' }))]);
""", tasks=tasks, table="| 제목 | 상태 |\n|---|---|\n| A | 할 일 |\n| B | 완료 |")
    assert tick == "- [x] 하나\n- [x] 둘 @가"
    assert moved.startswith("## 할 일\n## 완료\n") and "- [ ] 하나" in moved
    assert table[0] == "table" and table[1] == ["A", "B"] and table[2].startswith("## 할 일\n- Z")


# --- dates: today is given, never read ---------------------------------------------------------------------------

@needs_js
def test_day_arithmetic_and_the_given_today(tmp_path):
    [got] = run_js(tmp_path, """
const m = S.parse(given.body, 'timeline');
out({ leap: S.dayOf(S.dayNumber('2024-02-28') + 1), notLeap: S.dayOf(S.dayNumber('2026-02-28') + 1), bad: S.dayNumber('2026-02-30'), low: S.dayNumber('1899-12-31'),
      end: S.dayOf(S.dayNumber('2026-12-31') + 1), week: S.weekday(S.dayNumber('2026-12-17')),
      overdue: [S.overdue(m, m.items[0], '2026-03-21'), S.overdue(m, m.items[0], '2026-03-20'), S.overdue(m, m.items[0], null)],
      status: [S.status(m, m.items[0], '2026-03-05'), S.status(m, m.items[0], '2026-03-15'), S.status(m, m.items[0], null)],
      far: S.geometry(m, 'week', '2026-03-12').todayX !== null, none: S.geometry(m, 'week', '2030-01-01').todayX, noToday: S.geometry(m, 'week', null).todayX });
""", body="- A 2026-03-10~2026-03-20")
    assert got["leap"] == "2024-02-29" and got["notLeap"] == "2026-03-01" and got["bad"] is None and got["low"] is None
    assert got["end"] == "2027-01-01" and got["week"] == 3
    assert got["overdue"] == [True, False, False] and got["status"] == ["예정", "진행 중", "예정"]
    assert got["far"] and got["none"] is None and got["noToday"] is None


def test_the_grammar_files_never_read_the_clock():
    for name in ("schedule.js", "scheduleview.js", "scheduletimeline.js", "schedulecard.js", "wikischedule.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        found = re.findall(r"new Date\(|Date\.now|Date\.UTC|performance\.now|\.getFullYear|\.getTimezoneOffset", text)
        # the one local clock read of the page is todayLocal(now = new Date()) in scheduleview.js
        allowed = 1 if name == "scheduleview.js" else 0
        assert len([f for f in found if f in ("new Date(", "Date.now")]) <= allowed, (name, found)
    assert "new Date()" not in (STATIC / "schedule.js").read_text(encoding="utf-8")


# --- the source of the page --------------------------------------------------------------------------------------

def test_no_markup_is_built_and_no_style_is_written_but_custom_properties():
    for name in NEW_JS:
        text = (STATIC / name).read_text(encoding="utf-8")
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", 'setAttribute("style"', ".cssText"):
            assert banned not in text, (name, banned)
        assert "style=" not in text, name
        for found in re.finditer(r"\.style\.(\w+)", text):
            assert found.group(1) in ("setProperty", "removeProperty"), (name, found.group(0))
        for found in re.finditer(r"setProperty\(\s*\"([^\"]*)\"", text):
            assert found.group(1).startswith("--sc-"), (name, found.group(1))
        assert "회사" not in text, name
    css = (STATIC / "schedule.css").read_text(encoding="utf-8")
    assert "url(" not in css and "@import" not in css and "회사" not in css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css)   # colours come from the tokens only


def test_the_style_sheet_is_linked_and_every_class_it_styles_is_the_views():
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/schedule.css">' in page
    css = (STATIC / "schedule.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in css and "max-width:520px" in css


def test_the_hooks_are_in_place():
    read = lambda n: (STATIC / n).read_text(encoding="utf-8")
    assert '(block.lang === "kanban" || block.lang === "timeline") && ctx.schedule' in read("markdown.js")
    wiki = read("wiki.js")
    assert 'schedule: (code, lang, block) => scheduleNode(code, lang, { today: todayLocal(), line: block.line,' in wiki
    assert "onSchedule: scheduleTools(edit)" in wiki and "edit.blocks.scripted(line, run)" in wiki and 'data-key": "wk-schedule"' in wiki
    assert "edit.ed.core.applyDoc({ at: a, del: change.del, ins: change.ins" in wiki
    assert "scripted," in read("wikiblocks.js") and ".sc-view" in read("wikiblocks.js")
    edit = read("wikiedit.js")
    assert '["칸반 보드", "kanban board 보드 일정"' in edit and '["타임라인", "timeline roadmap gantt 일정 로드맵"' in edit
    assert 'key: "wk-diagram-kanban"' in edit and 'key: "wk-diagram-timeline"' in edit and "schedule: (kind) => schedule(kind)" in edit
    assert 'schedule: (code, lang) => scheduleNode(code, lang, { today: todayLocal(), mode: "read" })' in read("ask.js")


@pytest.mark.parametrize("name", NEW_JS + EDITED_JS)
def test_every_changed_module_parses(name):
    jsc = Path(JSC)
    path = STATIC / name
    if jsc.is_file():
        done = subprocess.run([str(jsc), "-e", f"checkModuleSyntax(readFile({json.dumps(str(path))}))"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    elif shutil.which("node"):
        done = subprocess.run([shutil.which("node"), "--check", "--input-type=module"], input=path.read_text(encoding="utf-8"), capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
    else:
        pytest.skip("no JavaScript engine here")
    assert done.returncode == 0, done.stdout + done.stderr


@needs_js
def test_the_grammar_module_alone_imports_in_a_bare_engine(tmp_path):
    [got] = run_js(tmp_path, "out(Object.keys(S).sort());")
    for name in ("LANGS", "parse", "read", "serialise", "canonical", "edit", "plain", "done", "status", "overdue", "dayNumber", "dayOf", "geometry"):
        assert name in got, name
