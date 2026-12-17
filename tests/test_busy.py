"""The mark of work in the side trees (static/busymodel.js, busy.js, busy.css) and what the server gives it.

The model runs here in a JavaScript engine (as test_treefold.py does): the state of a conversation or an AI job,
the counts under a folder, the title prefix, the transitions worth one polite line, and two windows given the same
feed. What the page draws is checked in a browser; here the sources are read for what must (and must not) be there."""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from askdb import research, web, web_research
from test_research_web import API, c, fake, new_chat, project, send  # noqa: F401

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_engine = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

PROBE = r"""
import * as M from "%MODEL%";
const out = {};
const NOW = Date.parse("2026-12-17T10:02:20");
const mark = (m) => [m.state, m.word, m.tip];
const node = (over = {}) => ({ id: "c1", type: "chat", title: "t", count: 2, seen: 2, last: "ok", ...over });

out.elapsed = [0, 45, 59, 60, 80, 3599, 3780, 7200, -5, "x"].map(M.elapsedText);

const started = "2026-12-17T10:01:00";   // 80 seconds before NOW
out.chat = {
  idle: mark(M.chatMark(node(), null, null, NOW)),
  queued: mark(M.chatMark(node(), { phase: "queued", ahead: 2 }, null, NOW)),
  running: mark(M.chatMark(node(), { phase: "answering", started_at: started }, null, NOW)),
  runningNoStart: mark(M.chatMark(node(), { phase: "answering" }, null, NOW)),
  research: mark(M.chatMark(node(), null, [{ chat: "c1", status: "running", started_at: started }], NOW)),
  planning: mark(M.chatMark(node(), null, [{ chat: "c1", status: "planning", started_at: started }], NOW)),
  elsewhere: mark(M.chatMark(node(), null, { chat: "c1", status: "elsewhere", started_at: started }, NOW)),
  clarifying: mark(M.chatMark(node(), null, [{ status: "clarifying" }], NOW)),
  waitingPlan: mark(M.chatMark(node(), null, [{ status: "waiting_plan" }], NOW)),
  failedResearchHidden: mark(M.chatMark(node({ seen: 2 }), null, [{ status: "failed" }, { status: "limit" }, { status: "interrupted" }], NOW)),
  error: mark(M.chatMark(node({ seen: 1, last: "error" }), null, null, NOW)),
  stopped: mark(M.chatMark(node({ seen: 1, last: "stopped" }), null, null, NOW)),
  newAnswer: mark(M.chatMark(node({ seen: 1 }), null, null, NOW)),
  seenError: mark(M.chatMark(node({ seen: 2, last: "error" }), null, null, NOW)),
  folder: mark(M.chatMark({ id: "f", type: "folder" }, null, null, NOW)),
  runBeatsResearch: M.chatMark(node(), { phase: "queued", ahead: 0 }, [{ status: "clarifying" }], NOW).state,
  researchBeatsUnseen: M.chatMark(node({ seen: 1, last: "error" }), null, [{ status: "running" }], NOW).state,
  since: M.chatMark(node(), { started_at: started }, null, NOW).since === Date.parse(started),
};
out.wiki = {
  running: mark(M.wikiMark("running", started, NOW)), runningNoSince: mark(M.wikiMark("running", null, NOW)),
  ready: mark(M.wikiMark("ready", null, NOW)), failed: mark(M.wikiMark("failed", null, NOW)), none: mark(M.wikiMark("", null, NOW)),
};

// a: (a1: c1 running, c2 waiting), (a2: c3 failed), b: c4 idle, c5 queued; x <-> y loop; z under a missing parent
const parentOf = new Map([["a", null], ["a1", "a"], ["a2", "a"], ["b", null], ["c1", "a1"], ["c2", "a1"], ["c3", "a2"], ["c4", "b"], ["c5", "b"],
  ["x", "y"], ["y", "x"], ["cx", "x"], ["z", "gone"], ["cz", "z"]]);
const marks = new Map([["c1", { state: "running" }], ["c2", { state: "waiting" }], ["c3", { state: "failed" }], ["c4", { state: "idle" }],
  ["c5", { state: "queued" }], ["cx", { state: "running" }], ["cz", { state: "stopped" }], ["gone", { state: "running" }]]);
const agg = M.aggregate(parentOf, marks);
out.agg = Object.fromEntries([...agg].sort());
out.folder = {
  all: M.folderMark({ running: 2, waiting: 1, failed: 1 }), waiting: mark(M.folderMark({ running: 0, waiting: 3, failed: 1 })),
  failed: mark(M.folderMark({ failed: 1 })), none: mark(M.folderMark({})), undef: mark(M.folderMark(undefined)),
};
out.title = [M.titleMark([]), M.titleMark([{ state: "idle" }, { state: "running" }]), M.titleMark([{ state: "queued" }]),
  M.titleMark([{ state: "running" }, { state: "waiting" }]), M.titleMark([{ state: "failed" }, { state: "stopped" }]),
  M.titleMark(new Map([["a", { state: "waiting" }]])), M.titleMark(null)];

const t = (a, b) => M.transitions(a === null ? null : new Map(Object.entries(a)), new Map(Object.entries(b)));
out.trans = {
  first: t(null, { a: "waiting", b: "failed" }),
  intoWaiting: t({ a: "running", b: "idle" }, { a: "waiting", b: "failed" }),
  same: t({ a: "waiting" }, { a: "waiting" }),
  quiet: t({ a: "waiting", b: "failed" }, { a: "running", b: "idle" }),
  fresh: t({}, { a: "waiting", b: "running" }),
  once: t({ a: "idle" }, { a: "failed" }).length,
  stopped: t({ a: "running" }, { a: "stopped" }),
};

// two windows read the same feed; one of them is opened (reloaded) in the middle of the run
const nodes = (seen, last) => [{ id: "c1", type: "chat", title: "t", count: 2, seen, last }, { id: "f", type: "folder", title: "f" }];
const feed = [
  { nodes: nodes(2, "ok"), running: [], research: [] },
  { nodes: nodes(2, "ok"), running: [{ chat: "c1", phase: "answering", started_at: started }], research: [] },
  { nodes: nodes(2, "ok"), running: [{ chat: "c1", phase: "answering", started_at: started }], research: [] },
  { nodes: nodes(1, "ok"), running: [], research: [] },
  { nodes: nodes(2, "ok"), running: [], research: [] },
];
const view = (snap) => { const m = M.chatMarks(snap.nodes, snap.running, snap.research, NOW); return [mark(m.get("c1")), M.titleMark(m)]; };
const windowA = [], windowB = [];
feed.forEach((snap, i) => { windowA.push(view(snap)); if (i >= 2) windowB.push(view(snap)); });  // B opens at the third reading
out.sync = { a: windowA, b: windowB, same: JSON.stringify(windowA.slice(2)) === JSON.stringify(windowB) };

(typeof print === "function" ? print : console.log)(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    if ENGINE is None:
        pytest.skip("no JavaScript engine here")
    model = web.STATIC / "busymodel.js"
    path = model.as_uri() if "node" in ENGINE[0] else str(model)
    probe = tmp_path_factory.mktemp("busy") / "probe.mjs"
    probe.write_text(PROBE.replace("%MODEL%", path), encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_elapsed_text(got):
    assert got["elapsed"] == ["0초", "45초", "59초", "1분", "1분 20초", "59분 59초", "1시간 3분", "2시간", "0초", "0초"]


def test_a_conversation_has_one_state(got):
    c = got["chat"]
    assert c["idle"] == ["idle", "", ""]
    assert c["queued"] == ["queued", "대기", "차례 기다리는 중 · 앞에 2개"]
    assert c["running"] == ["running", "답변 중", "답변 생성 중 · 1분 20초"]
    assert c["runningNoStart"] == ["running", "답변 중", "답변 생성 중"]
    assert c["research"] == c["planning"] == c["elsewhere"] == ["running", "조사 중", "조사 중 · 1분 20초"]
    assert c["clarifying"] == ["waiting", "확인 필요", "조사: 범위를 정해 주세요"]
    assert c["waitingPlan"] == ["waiting", "확인 필요", "조사: 계획을 확인해 주세요"]
    assert c["failedResearchHidden"][0] == "idle"  # a research that failed is already said in the conversation
    assert c["error"] == ["failed", "실패", "답변 실패"]
    assert c["stopped"] == ["stopped", "중지됨", "중지됨"]
    assert c["newAnswer"] == ["waiting", "새 답", "새 답변 · 아직 보지 않음"]
    assert c["seenError"][0] == "idle" and c["folder"][0] == "idle"
    assert c["runBeatsResearch"] == "queued" and c["researchBeatsUnseen"] == "running" and c["since"] is True


def test_a_wiki_job_has_one_state(got):
    w = got["wiki"]
    assert w["running"] == ["running", "AI 작성 중", "AI 작성 중 · 1분 20초"]
    assert w["runningNoSince"] == ["running", "AI 작성 중", "AI 작성 중"]
    assert w["ready"] == ["waiting", "검토 대기", "AI 제안 도착 · 검토 대기"]
    assert w["failed"][0] == "failed" and w["failed"][2] == "AI 답을 받지 못함"
    assert w["none"][0] == "idle"


def test_folders_count_everything_below_them(got):
    assert got["agg"] == {"a": {"running": 1, "waiting": 1, "failed": 1}, "a1": {"running": 1, "waiting": 1, "failed": 0},
                          "a2": {"running": 0, "waiting": 0, "failed": 1}, "b": {"running": 1, "waiting": 0, "failed": 0},
                          "x": {"running": 1, "waiting": 0, "failed": 0}, "y": {"running": 1, "waiting": 0, "failed": 0}}
    # a loop and a missing parent never hang; a stopped conversation and an item that is not listed count for nothing


def test_folder_mark_words(got):
    f = got["folder"]
    assert f["all"] == {"state": "running", "word": "진행 중", "tip": "진행 중 2 · 확인 대기 1 · 실패 1", "since": None}
    assert f["waiting"] == ["waiting", "확인 대기", "확인 대기 3 · 실패 1"]
    assert f["failed"] == ["failed", "실패", "실패 1"]
    assert f["none"] == f["undef"] == ["idle", "", ""]


def test_title_prefix(got):
    assert got["title"] == ["", "… ", "… ", "● ", "", "● ", ""]


def test_transitions_are_few_and_once(got):
    t = got["trans"]
    assert t["first"] == []
    assert t["intoWaiting"] == [{"key": "a", "state": "waiting"}, {"key": "b", "state": "failed"}]
    assert t["same"] == [] and t["quiet"] == [] and t["stopped"] == []
    assert t["fresh"] == [{"key": "a", "state": "waiting"}]
    assert t["once"] == 1


def test_two_windows_and_a_reload_say_the_same(got):
    s = got["sync"]
    assert [m[0][0] for m in s["a"]] == ["idle", "running", "running", "waiting", "idle"]
    assert [m[1] for m in s["a"]] == ["", "… ", "… ", "● ", ""]  # spinner while running, then waiting, idle once seen
    assert s["same"] is True  # a window opened in the middle of the run shows what the others show


# --- the sources ------------------------------------------------------------------------------------------------

def sources():
    return {n: (web.STATIC / n).read_text(encoding="utf-8") for n in ("busymodel.js", "busy.js", "busy.css")}


def test_css_motion_rules():
    css = sources()["busy.css"]
    assert "@media (prefers-reduced-motion:reduce)" in css
    reduced = css[css.index("@media (prefers-reduced-motion:reduce)"):]
    assert ".bz-ring{display:none;animation:none}" in reduced and ".bz-dots{display:flex}" in reduced
    assert ".bz-pulse{animation:none}" in reduced  # no pulse, no turning ring for those who ask for less motion
    assert ":root[data-hidden] .bz *{animation-play-state:paused}" in css
    assert "animation:bz-soft 1.6s ease-in-out 3" in css  # the soft pulse stops after three cycles
    assert "@media (forced-colors:active)" in css and "CanvasText" in css and "Highlight" in css
    assert len(re.findall(r"@keyframes", css)) == 2
    for body in re.findall(r"@keyframes [\w-]+\{((?:[^{}]|\{[^{}]*\})*)\}", css):
        props = set(re.findall(r"([\w-]+):", body))
        assert props <= {"transform", "opacity"}, props
    assert "style=" not in css and "!important" not in css.replace("animation-play-state:paused", "")


def test_no_markup_or_inline_style_and_no_banned_words():
    for name, text in sources().items():
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text and "cssText" not in text, name
        assert 'setAttribute("style"' not in text and ".style." not in text and "style:" not in text, name
        assert "회사" not in text, name
        for brand in ("Claude", "GPT", "OpenAI", "Gemini", "Codex"):
            assert brand.lower() not in text.lower(), (name, brand)


def test_the_slot_is_fixed_and_not_restarted():
    js, css = sources()["busy.js"], sources()["busy.css"]
    assert "width:12px;height:12px" in css and "flex:none" in css
    assert "slot.dataset.bz !== state" in js  # the same state touches nothing, so a running ring keeps turning
    assert "export function liveTips" in js and 'addEventListener("mouseover"' in js and 'addEventListener("focusin"' in js
    assert "setInterval" not in js  # the tip is made current when it is read: no timer
    assert "export function watchHidden" in js and "data-hidden" in js


def test_the_page_uses_the_marks():
    read = {n: (web.STATIC / n).read_text(encoding="utf-8") for n in ("app.js", "explorer.js", "tabs.js", "wikitree.js", "wikiai.js", "wiki.js", "index.html")}
    assert '/static/busy.css' in read["index.html"]
    assert "busyOf" in read["app.js"] and "titleMark" in read["app.js"] and "watchHidden()" in read["app.js"]
    assert "before.research" in read["app.js"]  # a research that starts to ask repaints the tree
    assert "bz.setGlyph" in read["explorer.js"] and "aggregate(" in read["explorer.js"] and "aria-busy" in read["explorer.js"]
    assert "bz.glyph" in read["tabs.js"]
    assert "bz.glyph" in read["wikitree.js"] and "wk-aispin" not in read["wikitree.js"]
    assert "assistJob" in read["wikiai.js"] and "aiJob" in read["wiki.js"]


# --- the server -------------------------------------------------------------------------------------------------

def write_state(project, rid, **fields):
    folder = research.folder(project) / rid
    folder.mkdir(parents=True, exist_ok=True)
    state = {"chat": "chat1", "status": "running", "owner": None, "heartbeat": None, "started_at": "2026-12-17T10:00:00"} | fields
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return folder / "state.json"


def marks_of(c):
    return c.app.state.ctx.research_marks


def test_research_marks_follow_the_status(c, project):
    hub = SimpleNamespace(research={"tasks": {}, "reading": 0})
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    write_state(project, "r0000000001", chat="a", status="clarifying")
    write_state(project, "r0000000002", chat="b", status="waiting_plan")
    write_state(project, "r0000000003", chat="c", status="done")
    write_state(project, "r0000000004", chat="d", status="running", owner="other", heartbeat=now)  # someone else's run, alive
    write_state(project, "r0000000005", chat="e", status="running", owner="other", heartbeat="2020-01-01T00:00:00")  # gone stale
    write_state(project, "r0000000006", chat="f", status="failed")
    write_state(project, "r0000000007", chat="g", status="planning", owner="x", heartbeat=now)
    found = {m["chat"]: m["status"] for m in marks_of(c)(project, hub)}
    assert found == {"a": "clarifying", "b": "waiting_plan", "d": "elsewhere", "g": "elsewhere"}
    assert all(set(m) == {"chat", "status", "started_at"} for m in marks_of(c)(project, hub))
    # this process's own live task is running
    class Task:
        def done(self):
            return False
    hub.research["tasks"]["r0000000005"] = Task()
    assert {m["chat"]: m["status"] for m in marks_of(c)(project, hub)}["e"] == "running"


def test_research_marks_read_a_file_again_only_when_it_changed(c, project, monkeypatch):
    hub = SimpleNamespace(research={"tasks": {}, "reading": 0})
    path = write_state(project, "r0000000009", chat="a", status="clarifying")
    reads = []
    real = web_research._read_state
    monkeypatch.setattr(web_research, "_read_state", lambda p: reads.append(p) or real(p))
    assert len(marks_of(c)(project, hub)) == 1 and len(reads) == 1
    for _ in range(3):
        marks_of(c)(project, hub)
    assert len(reads) == 1  # stat only
    state = json.loads(path.read_text(encoding="utf-8"))
    state["status"] = "done"
    path.write_text(json.dumps(state), encoding="utf-8")
    import os
    os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)  # a clock that did not move is no reason to miss a change
    assert marks_of(c)(project, hub) == [] and len(reads) == 2


def test_chats_feed_carries_the_research(c, project):
    chat = new_chat(c)
    assert c.get(f"{API}/chats").json()["research"] == []
    write_state(project, "r0000000010", chat=chat, status="clarifying")
    feed = c.get(f"{API}/chats").json()
    assert [(m["chat"], m["status"]) for m in feed["research"]] == [(chat, "clarifying")]


def test_chats_feed_never_fails_on_the_research(c, project, monkeypatch):
    def broken(project, hub):
        raise RuntimeError("disk")
    monkeypatch.setattr(c.app.state.ctx, "research_marks", broken)
    feed = c.get(f"{API}/chats")
    assert feed.status_code == 200 and feed.json()["research"] == []
