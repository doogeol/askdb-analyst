"""The limits of building a wiki (askdb/wiki_build_limits.py, docs/wiki-build-limits.md): the list holds what the code
holds (no copied numbers), the check of the sources finds what a build cannot read, the routes and the screen."""
import contextlib
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import extract, ingest, mail, web, wiki, wiki_build, wiki_build_limits as bl, wiki_guide, wiki_limits, wiki_outline
from test_wiki import BASE, PORT, TOKEN, make_project

API = "/api/projects/shop/wiki/limits"
STATIC = web.STATIC
DOC = Path(__file__).parent.parent / "docs" / "wiki-build-limits.md"
BAN = ("회사", "사내")


def by_id():
    return {entry["id"]: entry for entry in bl.limits()}


# --- the list ---------------------------------------------------------------------------------------------------

def test_every_value_is_the_live_constant():
    found = by_id()
    live = {
        "sync.extensions": len(wiki_build.EXTENSIONS), "sync.sources_chosen": 500, "sync.text_bytes": ingest.MAX_TEXT, "sync.office_bytes": ingest.MAX_OFFICE,
        "sync.pdf_chars": extract.MAX_CHARS, "sync.pdf_pages": extract.MAX_PAGES, "sync.file_seconds": extract.TIMEOUT,
        "sync.chunk": ingest.CHUNK_CHARS, "sync.mail_chars": mail.MAX_CHARS,
        "sync.code_ext": len(ingest.TEXT_EXT - set(wiki_build.EXTENSIONS)),
        "read.part_chars": wiki_build.PART_CHARS, "read.part_chars_min": 1000, "read.part_chars_max": 8000,
        "read.parts_normal": wiki_build.MAX_PARTS, "read.parts_light": wiki_build.LIGHT_PARTS,
        "read.parts_deep": wiki_build.DEEP_PARTS, "read.depth_auto": wiki_build.AUTO_CALLS,
        "read.prompt": wiki_build.MAX_PROMPT, "read.titles": wiki_build.MAX_TITLES,
        "notes.items": 8, "notes.text": 800, "notes.quote": 300, "notes.summary": 300, "notes.reply": 200_000, "notes.cite": 4,
        "write.body": 1500, "write.length_short": wiki_guide.LENGTH_CHARS["short"], "write.length_normal": wiki_guide.LENGTH_CHARS["normal"],
        "write.length_long": wiki_guide.LENGTH_CHARS["long"], "write.notes_room": wiki_build.PART_CHARS, "write.min_notes": 2,
        "pages.max": wiki.PAGE_SIZE, "pages.page_cap": 2000, "pages.folder_depth": wiki.MAX_DEPTH, "pages.front": wiki.MAX_FRONT,
        "pages.file_name": 60, "pages.owner": wiki.MAX_OWNER, "pages.note_ceiling": wiki_limits.CEILING,
        "pages.note_limit_min": wiki_limits.MIN_LIMIT, "pages.list_head": wiki_limits.LIST_HEAD,
        "cost.calls_auto": wiki_build.BUDGET_MARGIN, "cost.calls_api": 1_000_000, "cost.large_calls": wiki_build.LARGE_CALLS,
        "cost.large_minutes": wiki_build.LARGE_MINUTES, "cost.seconds_default": wiki_build.DEFAULT_SECONDS, "cost.workers": 1,
        "cost.pause": 1.0, "cost.tries": 2, "cost.failures": wiki_build.FAILURES, "cost.listed": wiki_build.LISTED_ROWS,
        "guide.file": wiki_guide.MAX_FILE, "guide.versions": wiki_guide.KEEP, "guide.subject": 200, "guide.include": 30,
        "guide.exclude": 30, "guide.terms_use": 50, "guide.terms_forbid": 30, "guide.sources": 100, "guide.quote": 300,
        "guide.outline_titles": wiki_outline.MOST_PROMPTS, "guide.outline_scan": wiki_outline.SCAN_CHARS,
        "guide.outline_large": wiki_outline.LARGE_CALLS,
        **{f"guide.block_{step}": cap for step, cap in wiki_guide.CAPS.items()},
        **{f"trust.links_{key}": count for key, count in wiki_guide.LINKS_COUNT.items()},
    }
    for ident, entry in found.items():
        if entry["number"] is not None:
            assert ident in live, f"{ident}: a number without a live constant in this test"
            assert entry["number"] == live[ident], ident
            shown = int(entry["number"]) if float(entry["number"]).is_integer() else entry["number"]
            assert (f"{shown:,}" if isinstance(shown, int) else str(shown)) in entry["value"], ident
    for ident in live:
        assert ident in found and found[ident]["number"] is not None, ident
    assert found["notes.name"]["value"] == "2~40자"
    assert wiki_build.DEPTH_PARTS == {"light": live["read.parts_light"], "normal": live["read.parts_normal"], "deep": live["read.parts_deep"]}


def test_the_list_is_well_formed_and_plain():
    entries = bl.limits()
    assert len({e["id"] for e in entries}) == len(entries) >= 90
    assert [e["group"] for e in entries] == sorted((e["group"] for e in entries), key=bl.GROUPS.index)
    assert {e["group"] for e in entries} == set(bl.GROUPS)
    for entry in entries:
        assert set(entry) == {"id", "group", "what", "value", "number", "over", "avoid", "basis"}
        assert entry["basis"] in bl.BASES and entry["group"] in bl.GROUP_WORDS
        for key in ("what", "value", "over", "avoid"):
            assert entry[key].strip() and not any(word in entry[key] for word in BAN), (entry["id"], key)
        assert entry["number"] is None or isinstance(entry["number"], (int, float))
        assert not re.search(r"백엔드|서버 측|API", entry["what"] + entry["over"] + entry["avoid"]), entry["id"]
    assert all(not any(word in text for word in BAN) for text in [*bl.GROUP_WORDS.values(), *bl.REASONS.values()])


def test_what_the_owner_asked_to_know_is_listed():
    found = by_id()
    for ident in ("read.parts_normal", "read.parts_deep", "read.parts_light", "notes.items", "notes.name", "notes.quote", "read.titles",
                  "pages.max", "pages.page_cap", "read.prompt", "read.part_chars", "sync.extensions", "pages.note_ceiling",
                  "pages.list_head", "cost.minutes", "cost.calls_auto", "cost.workers", "cost.tries", "cost.failures", "pages.folder_depth",
                  "sync.hidden", "sync.office_parts", "trust.check", "trust.cite_found", "trust.links", "trust.duplicates",
                  "pages.title_name", "change.edited", "change.deleted", "run.sync", "guide.file", "trust.pictures", "trust.language"):
        assert ident in found, ident
    assert "docs.chunks" not in "".join(e["what"] for e in found.values())
    assert found["cost.minutes"]["value"] == "없음(기본)" and "5~600분" in found["cost.minutes"]["over"]
    assert found["cost.workers"]["number"] == 1


def test_the_doc_has_every_limit_and_a_measured_note():
    text = DOC.read_text(encoding="utf-8")
    for entry in bl.limits():
        assert entry["what"] in text and entry["value"] in text, entry["id"]
    assert bl.markdown() in text  # the tables are the list, made again
    assert "합성 자료로 측정 (실제 문서 아님, 업무 PC 아님)" in text and bl.MEASURED["date"] in text and bl.MEASURED["machine"] in text
    assert all(f"{row['parts']:,}" in text for row in bl.MEASURED["scales"])
    assert not any(word in text for word in BAN)
    for name in bl.GROUP_WORDS.values():
        assert f"### {name}" in text


# --- the check of the sources ---------------------------------------------------------------------------------------

DOCUMENTS = {
    "plain.md": "# 환불\n용어 환불 기간: 주문 후 7일 안에 환불한다. 환불 규칙은 아래와 같다.\n" * 4,
    "copy.md": "# 환불\n용어 환불 기간: 주문 후 7일 안에 환불한다. 환불 규칙은 아래와 같다.\n" * 4,
    "empty.md": "",
    "tool.py": "def refund():\n    return 1\n" * 10,
    "long.md": "".join(f"용어 항목{i}: 이 줄은 아주 긴 문서를 만들기 위한 설명이고 번호는 {i} 이다.\n" for i in range(3000)),
    "english.md": "The refund period is seven days after the order. Customers may ask for an exchange within fourteen days. " * 8,
    "blob.bin": "",
}


@pytest.fixture
def small(tmp_path):
    project = make_project(tmp_path, DOCUMENTS, shop=False)
    return project


def check(project, **kwargs):
    return bl.check_sources(project, wiki_build.gather(project, every=True), **kwargs)


def row(report, path):
    return next((d for d in report["documents"] if d["path"] == path), None)


def test_the_check_finds_what_a_build_cannot_read(small):
    report = check(small)
    summary = report["summary"]
    assert summary["cap"] == wiki_build.MAX_PARTS and summary["depth"] == "normal" and report["more"] == 0
    assert row(report, "tool.py")["state"] == "not_read" and row(report, "tool.py")["reasons"] == ["code_type"]
    assert row(report, "empty.md")["state"] == "not_read" and row(report, "empty.md")["reasons"] == ["no_text"]
    long = row(report, "long.md")
    assert long["state"] == "partly" and "over_cap" in long["reasons"]
    assert long["parts_total"] > wiki_build.MAX_PARTS and long["parts"] == wiki_build.MAX_PARTS
    copy = row(report, "plain.md")  # the later of two equal files (by path) is the copy
    assert copy["state"] == "at_risk" and copy["reasons"] == ["duplicate"] and copy["same_as"] == "shop/copy.md"
    assert row(report, "copy.md") is None  # read: never listed
    english = row(report, "english.md")
    assert english["state"] == "at_risk" and english["reasons"] == ["lang_other"]
    assert summary["read"] >= 1 and summary["documents"] == sum(summary[s] for s in bl.STATES)
    assert summary["by_reason"]["code_type"] == 1 and set(report["reasons"]) == set(summary["by_reason"])
    states = [d["state"] for d in report["documents"]]
    assert states == sorted(states, key=bl.STATES.index)  # the serious ones first


def test_the_guide_changes_the_cap_and_the_documents_it_leaves(small):
    deep = {"character": {"depth": "deep", "language": "ko"}, "sources": {}}
    assert row(check(small, guide=deep), "long.md") is None or "over_cap" not in row(check(small, guide=deep), "long.md")["reasons"]
    light = {"character": {"depth": "light"}}
    found = check(small, guide=light)
    assert found["summary"]["cap"] == wiki_build.LIGHT_PARTS and "over_cap" in row(found, "long.md")["reasons"]
    skipping = {"character": {"depth": "normal"}, "sources": {"shop": {"role": "background", "skip": ["copy.md"]}}}
    assert row(check(small, guide=skipping), "copy.md")["reasons"] == ["guide_skip"]
    assert row(check(small, guide=skipping), "plain.md") is None  # no longer a copy of a document that is read
    ignoring = {"character": {"depth": "normal"}, "sources": {"shop": {"role": "ignore"}}}
    assert row(check(small, guide=ignoring), "plain.md")["state"] == "not_read"


def test_the_check_is_bounded_and_takes_a_chosen_source(small):
    one = check(small, sources=["shop"])
    assert one["summary"]["sources"] == ["shop"]
    assert check(small, sources=["nope"])["summary"]["documents"] == 0
    assert bl.LIST_ROWS == 200


def test_the_list_is_cut_at_its_rows_and_counted(small, monkeypatch):
    monkeypatch.setattr(bl, "LIST_ROWS", 2)
    report = check(small)
    assert len(report["documents"]) == 2 and report["more"] == report["summary"]["not_read"] + report["summary"]["partly"] \
        + report["summary"]["at_risk"] - 2 and report["summary"]["listed"] == 2


def test_my_numbers_are_a_few_plain_lines(small):
    data = wiki_build.gather(small, every=True)
    mine = bl.mine(small, data, None, None)
    assert mine["sentence"].startswith(f"고른 문서 {mine['documents']:,}개 중 1개가 문서당 한도({wiki_build.MAX_PARTS}부분)를 넘습니다")
    assert mine["over_cap"] == 1 and mine["pages_cap"] == wiki.MAX_PAGES and mine["parts_uncached"] == mine["parts"] > 0
    assert mine["lines"][0] == mine["sentence"] and not any(word in line for line in mine["lines"] for word in BAN)


def test_language_of():
    assert bl.language_of("환불 기간은 주문 후 칠 일입니다. " * 10) == "ko"
    assert bl.language_of("The refund period is seven days. " * 10) == "en"
    assert bl.language_of("환불 기간 규칙 주문 처리 refund period rule " * 10) == "mixed"
    assert bl.language_of("짧다") is None


# --- the routes ---------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def client(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def test_the_routes(small):
    with client(small) as c:
        shown = c.get(API)
        assert shown.status_code == 200
        body = shown.json()
        assert set(body) == {"limits", "groups", "reasons", "mine", "measured"}
        assert [e["id"] for e in body["limits"]] == [e["id"] for e in bl.limits()]
        assert body["groups"][0] == {"id": "sync", "name": bl.GROUP_WORDS["sync"]}
        assert body["mine"]["over_cap"] == 1 and body["mine"]["lines"]
        found = c.post(API + "/check", json={}, headers={"Origin": BASE})
        assert found.status_code == 200
        report = found.json()
        assert set(report) == {"summary", "documents", "more", "reasons"} and report["summary"]["not_read"] >= 2
        assert {"source", "path", "state", "reasons", "parts", "parts_total"} <= set(report["documents"][0])
        picked = c.post(API + "/check", json={"sources": ["nope"]}, headers={"Origin": BASE}).json()
        assert picked["summary"]["documents"] == 0 and picked["documents"] == []
        bad = c.post(API + "/check", json={"sources": "shop"}, headers={"Origin": BASE})
        assert bad.status_code == 400 and "sources" in bad.json()["error"]


def test_the_routes_without_a_warehouse(tmp_path):
    from askdb import sources
    from askdb.config import Project
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    with client(project) as c:
        body = c.get(API).json()
        assert body["mine"] is None and len(body["limits"]) >= 90
        refused = c.post(API + "/check", json={}, headers={"Origin": BASE})
        assert refused.status_code == 409 and refused.json()["code"] == "no_warehouse"


def test_a_get_changes_nothing(small):
    before = {p: p.stat().st_mtime_ns for p in small.root.rglob("*") if p.is_file()}
    with client(small) as c:
        c.get(API)
        c.post(API + "/check", json={}, headers={"Origin": BASE})
    after = {p: p.stat().st_mtime_ns for p in small.root.rglob("*") if p.is_file() and p.name != "warehouse.duckdb.wal"}
    assert {p: t for p, t in before.items() if p in after} == {p: after[p] for p in before if p in after}
    assert not (small.wiki / ".guide").exists()


# --- the screen ---------------------------------------------------------------------------------------------------

def test_the_screen_module_follows_the_rules_of_the_static_files():
    js, css = (STATIC / "wikilimits.js").read_text(encoding="utf-8"), (STATIC / "wikilimits.css").read_text(encoding="utf-8")
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", 'setAttribute("style"',
                   ".cssText", "sessionStorage", "DOMParser", "srcdoc", "createContextualFragment"):
        assert banned not in js, banned
    assert "style=" not in js and ".style" not in js and not any(word in js + css for word in BAN)
    assert not re.search(r"https?://", js + css) and not re.search(r"#[0-9A-Fa-f]{3,8}\b", css) and "rgb(" not in css
    assert "export function openLimits(app, { sources } = {})" in js
    assert "export function sourceCheck(app, report, { onExclude, onAuthoritative } = {})" in js
    assert 'title: "위키 만들기 한계"' in js and "빼기" in js and "기준 자료로" in js and "자세히" in js
    assert 'import { h, fill, btn, busy, openDialog, callout, errorCallout, skeleton, toast, num, summary } from "./ui.js";' in js
    assert '<link rel="stylesheet" href="/static/wikilimits.css">' in index
    classes = set(re.findall(r"class: `?\"?([\w -]+)", js))
    assert all(c.startswith("wl-") or c.split()[0] in {"chip", "stack", "help", "btn"} for c in classes), classes
    assert set(re.findall(r"\.(wl-[\w-]+)", css)) >= {"wl-table", "wl-check", "wl-docs", "wl-count"}


def test_what_the_sync_skipped_is_told_too(small):
    from askdb.model import sync
    data = small.root.parent.parent / "data"
    (data / "blob.dat").write_bytes(bytes(range(256)) * 8)
    (data / "mail.pst").write_bytes(b"!BDN" + bytes(100))
    (data / "report.pdf").write_bytes(b"%PDF-1.4 not really")
    sync(small)
    report = check(small)
    found = {d["path"]: d for d in report["documents"]}
    assert found["blob.dat"]["state"] == "not_read" and found["blob.dat"]["reasons"] == ["unsupported"]
    assert found["mail.pst"]["reasons"] == ["archive"] and found["mail.pst"]["parts_total"] == 0
    assert found["report.pdf"]["state"] == "not_read" and found["report.pdf"]["reasons"][0] in bl.REASONS
    assert report["summary"]["by_reason"]["archive"] == 1
