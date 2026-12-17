"""The AI jobs of aijobs.js in the side trees' marks (busymodel.js jobsMark, jobCounts, wikiMark): wiki and dashboard
jobs running, saved or waiting for 검토하기, 'AI 작업 N개', the title prefix, and where the sources are wired."""
import json
import re
import subprocess

import pytest

from askdb import web
from test_busy import ENGINE, needs_engine

PROBE = r"""
import * as M from "%MODEL%";
const NOW = Date.parse("2026-12-17T10:02:20");
const since = "2026-12-17T10:01:00";
const mark = (m) => [m.state, m.word, m.tip];
const out = {};
out.none = mark(M.jobsMark([], NOW));
out.running = mark(M.jobsMark([{ state: "running", since }], NOW));
out.two = mark(M.jobsMark([{ state: "running", since }, { state: "ready" }], NOW));
out.waiting = mark(M.jobsMark([{ state: "ready" }, { state: "ready" }], NOW));
out.failed = mark(M.jobsMark([{ state: "failed" }, { state: "lost" }], NOW));
out.counts = M.jobCounts([{ state: "running" }, { state: "ready" }, { state: "ready" }, { state: "failed" }, { state: "lost" }]);
out.folder = mark(M.folderMark(M.jobCounts([{ state: "ready" }, { state: "running" }])));
out.wiki = ["running", "ready", "failed", "lost", ""].map((s) => mark(M.wikiMark(s, since, NOW)));
out.title = [M.titleMark([M.wikiMark("running", since, NOW)]), M.titleMark([M.wikiMark("ready", since, NOW)]),
  M.titleMark([M.wikiMark("ready", since, NOW), M.wikiMark("running", since, NOW)]), M.titleMark([M.wikiMark("failed", since, NOW)])];
print(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    if ENGINE is None:
        pytest.skip("no JavaScript engine here")
    model = web.STATIC / "busymodel.js"
    path = model.as_uri() if "node" in ENGINE[0] else str(model)
    probe = tmp_path_factory.mktemp("busyjobs") / "probe.mjs"
    probe.write_text(PROBE.replace("%MODEL%", path).replace("print(", "console.log(" if "node" in ENGINE[0] else "print("),
                     encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@needs_engine
def test_a_count_of_ai_jobs_is_one_mark(got):
    assert got["none"][0] == "idle"
    assert got["running"] == ["running", "AI 작업 1개", "AI 작업 1개 · 진행 중 1 · 1분 20초"]
    assert got["two"][:2] == ["running", "AI 작업 2개"] and "검토하기 1" in got["two"][2]  # work wins over waiting
    assert got["waiting"] == ["waiting", "AI 작업 2개", "AI 작업 2개 · 검토하기 2"]
    assert got["failed"][0] == "failed" and got["failed"][1] == "AI 작업 1개"  # a lost job is no mark
    assert got["counts"] == {"running": 1, "waiting": 2, "failed": 1}
    assert got["folder"][0] == "running"  # a folder with both works


@needs_engine
def test_a_note_and_the_tab_title_follow_the_jobs(got):
    assert [m[0] for m in got["wiki"]] == ["running", "waiting", "failed", "idle", "idle"]
    assert got["wiki"][1][1] == "검토 대기"
    assert got["title"] == ["… ", "● ", "● ", ""]  # waiting for the person beats working


def test_the_sources_wire_wiki_and_dashboard_jobs_into_the_marks():
    read = lambda name: (web.STATIC / name).read_text(encoding="utf-8")
    assert "aiJobs: () => assistJobs()" in read("wiki.js") and "host.aiJobs" in read("wikitree.js")
    assert "export function assistJobs" in read("wikiai.js") and "result?.saved?.path" in read("wikiai.js")
    tree = read("dashtree.js")
    assert 'jobList(app?.state.id, "dash")' in tree and "jobsMark" in tree and "jobsGlyph(row.path)" in tree
    assert "onJobs(() => paintAll())" in tree
    app = read("app.js")
    assert "aiMarks()" in app and "onJobs(() => paintTitle())" in app
    assert "export const marks" in read("aijobs.js")


def test_the_title_is_painted_only_after_the_jobs_chip_has_its_app():
    """0.8.10 browser check: a page's AI jobs painted the tab title during the screens' init, before jobs.init(app),
    and jobs.lost() read app.state of an unset app: start() stopped and the app was blank."""
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "askdb" / "static"
    app = (static / "app.js").read_text(encoding="utf-8")
    start = app.index("buildSlots();")
    assert app.index("jobs.init(app);", start) < app.index("onJobs(() => paintTitle())", start)
    jobs = (static / "jobs.js").read_text(encoding="utf-8")
    assert "app?.state?.lost" in jobs
