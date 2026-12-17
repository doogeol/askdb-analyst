"""What an answer brings to the wiki stays what it was (design: the faithful share): sent to the wiki its
diagrams, charts, tables, pictures and web apps stay blocks the wiki draws; the wiki viewer runs an app only on
a press and only the version this PC agreed to; a wiki share runs it in the chat's sandbox; a saved note keeps
its fences."""
from __future__ import annotations

import datetime as dt
import html
import json
import re

import pytest

from askdb import chats, htmlapp, md, web, web_wiki_apps, wiki, wiki_apps, wiki_fs, wiki_share, faithful
from tests import faithful_fixture as fx
from tests.test_wiki_assets import API, BASE, client, project  # noqa: F401

POST = {"Origin": BASE}
FRAME = {"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-origin"}
CHATS = "/api/projects/shop/chats"
DAY = dt.date(2026, 12, 16)


def note_text(project, path: str) -> str:
    return wiki.find(project, path).raw.decode("utf-8")


# --- sending to the wiki ---------------------------------------------------------------------------------------

def test_the_app_card_note_keeps_the_block_and_says_it_runs():
    body = htmlapp.wiki_body(fx.COUNTER)
    assert "코드로만" not in body and "위키에서 실행하려면 실행을 누르세요" in body
    assert htmlapp.pages(body) == [fx.COUNTER]


def test_a_whole_answer_goes_to_the_wiki_with_its_blocks(project):
    cid = fx.make(project)
    with client(project) as c:
        made = c.post(f"{CHATS}/{cid}/entries/e1/wiki-note", json={}, headers=POST)
        assert made.status_code == 200, made.text
        path = made.json()["path"]
        text = note_text(project, path)
        kpi = c.post(f"{CHATS}/{cid}/entries/e4/wiki-note", json={}, headers=POST).json()
        assert c.post(f"{CHATS}/{cid}/entries/e1/wiki-note", json={}).status_code == 403  # no Origin
        assert c.post(f"{CHATS}/{cid}/entries/zz/wiki-note", json={}, headers=POST).status_code == 404
    assert "코드로만" not in text and "**질문:** 지역별 매출을 보여 주고 앱도 만들어 줘" in text
    langs = [lang for lang, _, _ in md.fences(text)]
    assert langs.count("html") == 3 and {"diagram", "mermaid", "svg", "python", "chart"} <= set(langs)
    assert htmlapp.pages(text) == [fx.COUNTER, fx.CALCULATOR, fx.DATA_APP]  # byte for byte: the same versions
    chart = next(json.loads(body) for lang, body, _ in md.fences(text) if lang == "chart")
    assert chart == fx.BAR
    assert "| 지역 | 매출 |" in text and "| 서울 | 1,200 |" in text  # the result as a Markdown table
    assert path.startswith("노트/대화/")  # the default folder of a sent answer: the picture is two levels up
    assert re.search(r"!\[질문과 함께 보낸 사진\]\(\.\./\.\./assets/[0-9a-f]{20}\.png\)", text)
    name = re.search(r"assets/([0-9a-f]{20}\.png)", text)[1]
    assert (project.wiki / "assets" / name).read_bytes() == fx.png()
    one = note_text(project, kpi["path"])
    assert [json.loads(body) for lang, body, _ in md.fences(one) if lang == "kpi"] == [{"label": "총 매출", "value": 2650}]


def test_a_sent_answer_is_masked_capped_and_hides_secret_columns(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "비밀")["id"]
    rows = [[f"고객{n}", f"9001011234{n:03d}", n] for n in range(80)]
    store.append(cid, {"id": "e1", "question": "고객 목록 password = hunter2hunter2", "text": "주민번호 900101-1234567 입니다.",
                       "result": {"columns": ["이름", "주민번호", "금액"], "rows": rows},
                       "chart": {"type": "bar", "x": ["a"], "series": [{"name": "s", "values": [1]}]}})
    body = wiki_apps.answer_body(project, store, cid, store.entries(cid)[0], pictures=False)
    assert "hunter2hunter2" not in body and "1234567" not in body
    assert body.count("| 고객") == wiki_apps.MAX_ROWS and "외 30행은" in body
    assert "```chart" not in body and "차트는 넣지 않았습니다" in body
    assert wiki.MASK in body


# --- the viewer ------------------------------------------------------------------------------------------------

def static(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


def test_the_viewer_draws_blocks_as_the_chat_does():
    view, apps, notes = static("wiki.js"), static("wikiapps.js"), static("wikinotes.js")
    assert 'import { runFrame } from "./ask.js";' in apps  # the one running frame, reused
    assert "htmlPreview: (code) => codeBlock(code" not in view and "htmlPreview: (text) => code(text" not in notes
    assert 'from "./wikiapps.js"' in view and 'from "./wikiapps.js"' in notes
    assert "window.drawChart(" in apps and '"chart"' in apps  # the chat's chart.js, not a copy
    assert 'class: "stat wk-kpi"' in apps and 'class: "label"' in apps and 'class: "value"' in apps
    assert "/wiki/apps/run" not in apps and "`${app.base()}/wiki/apps`" in apps  # runFrame adds /run
    assert "이 앱은 AI가 만든 코드입니다. 이 PC에서 격리된 상태로 실행합니다." in apps and "코드 보기" in apps
    assert 'mode: extra.live ? "edit"' in view  # the editor's drawing never runs
    assert "PDF로 저장" in view and "/wiki/export.pdf" in apps
    assert "회사" not in apps


# --- the agreement and the run route ----------------------------------------------------------------------------

def saved(project, body: str, title: str = "앱 노트") -> str:
    return wiki_fs.new_page(project, "", title, body)


def test_the_run_route_runs_only_the_version_this_pc_agreed_to(project):
    rel = saved(project, htmlapp.wiki_body(fx.COUNTER))
    version = wiki_apps.version_of(fx.COUNTER)
    run = f"{API}/apps/run?" + "&".join(f"{k}={v}" for k, v in {"page": rel, "n": "0", "v": version}.items())
    with client(project) as c:
        assert c.get(run, headers=FRAME).status_code == 409  # not agreed yet
        state = c.get(f"{API}/apps/state", params={"page": rel, "v": version}).json()
        assert state["agreed"] is False and state["n"] == 0
        agreed = c.post(f"{API}/apps/consent", json={"page": rel, "v": version}, headers=POST)
        assert agreed.status_code == 200 and agreed.json()["n"] == 0
        page = c.get(run + "&fit=a1b2c3d4e5f60718293a4b5c", headers=FRAME)
        assert page.status_code == 200 and "누른 횟수" in page.text and 'kind:"fit"' in page.text
        assert page.headers["content-security-policy"] == htmlapp.RUN_POLICY
        assert page.headers["x-frame-options"] == "SAMEORIGIN"
        assert c.get(run, headers={**FRAME, "Sec-Fetch-Dest": "document"}).status_code == 403
        assert c.get(run, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 403
        # the store: the dashboard's shape
        data = json.loads((project.local / wiki_apps.CONSENT).read_text(encoding="utf-8"))
        held = data["notes"][f"{wiki.find(project, rel).rel}#0"]
        assert data["version"] == 1 and held["run"] == version and held["data"] is None and held["at"]
        # the content changes: a new version, asked about again
        page_now = wiki.find(project, rel)
        changed = note_text(project, rel).replace("누른 횟수", "누른 수")
        (page_now.path).write_text(changed, encoding="utf-8")
        assert c.get(run, headers=FRAME).status_code == 409
        new = wiki_apps.version_of(fx.COUNTER.replace("누른 횟수", "누른 수"))
        assert c.get(run.replace(version, new), headers=FRAME).status_code == 409
        assert c.get(f"{API}/apps/state", params={"page": rel, "v": version}).status_code == 404
        assert c.post(f"{API}/apps/consent", json={"page": rel, "v": new}, headers=POST).status_code == 200
        assert c.get(run.replace(version, new), headers=FRAME).status_code == 200
        # a block that is not in the saved note is never agreed to
        assert c.post(f"{API}/apps/consent", json={"page": rel, "v": "0" * 20}, headers=POST).status_code == 404
    assert web.RUN.fullmatch(f"/api/projects/shop/wiki/apps/run")


def test_an_svg_is_drawn_from_the_allow_list_only(project):
    hostile = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><rect width="5" height="5" onclick="x()"/></svg>'
    with client(project) as c:
        got = c.post(f"{API}/svg", json={"text": hostile}, headers=POST).json()["svg"]
        assert "<rect" in got and "script" not in got and "onclick" not in got
        assert c.post(f"{API}/svg", json={"text": "not svg"}, headers=POST).json()["svg"] is None


# --- the round trip of the editor's save --------------------------------------------------------------------------

def test_a_saved_note_keeps_its_fences(project):
    rel = saved(project, "처음")
    chart = json.dumps(fx.BAR, ensure_ascii=False)
    body = (f"# 앱 노트\n\n```diagram\n{fx.DIAGRAM}\n```\n\n```chart\n{chart}\n```\n\n```kpi\n"
            '{"label": "총 매출", "value": 2650}\n```\n\n'
            f"```html\n{fx.COUNTER}\n```\n\n```svg\n{fx.SVG}\n```\n")
    page = wiki.find(project, rel)
    with client(project) as c:
        reply = c.post(f"{API}/pages/{rel}", json={"action": "save", "sha": wiki.sha(page.raw), "text": body}, headers=POST)
        assert reply.status_code == 200, reply.text
        shown = c.get(f"{API}/pages/{rel}").json()["text"]
    fences = {lang: text for lang, text, _ in md.fences(shown)}
    assert fences["diagram"] == fx.DIAGRAM and json.loads(fences["chart"]) == fx.BAR
    assert fences["html"] == fx.COUNTER and fences["svg"] == fx.SVG and json.loads(fences["kpi"])["value"] == 2650
    # the block the screen shows is the one that runs: the same version
    assert wiki_apps.locate(project, rel, wiki_apps.version_of(fx.COUNTER))[1] == 0


# --- the share file ----------------------------------------------------------------------------------------------

def test_a_wiki_share_runs_apps_in_the_chat_sandbox_and_shows_no_raw_fence(project):
    chart = json.dumps(fx.BAR, ensure_ascii=False)
    title = "앱 <b>&노트</b>"
    rel = "노트/앱.md"
    (project.wiki / "노트").mkdir(parents=True, exist_ok=True)
    (project.wiki / rel).write_text(
        f"---\ntitle: '{title}'\nstatus: draft\n---\n# 앱\n\n```html\n{fx.COUNTER}\n```\n\n```chart\n{chart}\n```\n\n"
        '```kpi\n{"label": "총 매출", "value": 2650}\n```\n\n'
        f"```diagram\n{fx.DIAGRAM}\n```\n\n```svg\n{fx.SVG}\n```\n", encoding="utf-8")
    made = wiki_share.build(project, rel, DAY)
    text = made.data.decode()
    assert f'sandbox="{faithful.SANDBOX}"' in text and "allow-same-origin" not in text
    assert text.count("<iframe ") == 1 and "srcdoc=" in text and "AI가 만든 앱" in text
    assert "<title>앱 &lt;b&gt;&amp;노트&lt;/b&gt;</title>" in text and "<b>&" not in text
    report = made.report
    assert report["apps"] == report["apps_running"] == 1 and report["charts"] == 1 and report["kpis"] == 1
    assert report["svgs"] == 1 and report["diagrams"] >= 1 and "sandbox allow-scripts allow-forms" in report["policy"]
    # what a reader sees outside the 코드 보기 toggles and srcdoc holds no fence or source text
    seen = re.sub(r"<details.*?</details>", "", text, flags=re.S)
    seen = re.sub(r'srcdoc="[^"]*"', "", seen)
    seen = re.sub(r"<(style|script)[^>]*>.*?</\1>", "", seen, flags=re.S)
    words = html.unescape(re.sub(r"<[^>]+>", " ", seen.split("<body>")[1]))
    for raw in ("```", '"series"', 'addEventListener("click"', "<circle cx", '"label"'):
        assert raw not in words, raw
    off = wiki_share.build(project, rel, DAY, apps=False)
    assert "<iframe" not in off.data.decode() and off.report["apps_boxed"] == 1


def test_the_pdf_route_uses_shots_and_says_when_there_is_no_browser(project, monkeypatch):
    rel = saved(project, htmlapp.wiki_body(fx.COUNTER))
    def none(*args, **kwargs):
        raise web_wiki_apps.appshot.NoBrowser("없음")

    monkeypatch.setattr(web_wiki_apps.appshot, "shots", lambda pages, width=760: {p: None for p in pages})
    monkeypatch.setattr(web_wiki_apps.appshot, "print_pdf", none)
    with client(project) as c:
        refused = c.get(f"{API}/export.pdf", params={"path": rel})
        assert refused.status_code == 409 and refused.json()["code"] == "no_browser"
        seen = {}
        monkeypatch.setattr(web_wiki_apps.appshot, "shots", lambda pages, width=760: seen.setdefault("pages", pages) and
                            {p: fx.png() for p in pages})
        monkeypatch.setattr(web_wiki_apps.appshot, "print_pdf", lambda page, title="": seen.setdefault("page", page) and b"%PDF-1.7")
        got = c.get(f"{API}/export.pdf", params={"path": rel})
        assert got.status_code == 200 and got.content == b"%PDF-1.7" and got.headers["content-type"] == "application/pdf"
        assert len(seen["pages"]) == 1 and "누른 횟수" in seen["pages"][0]
        assert b"fx-shot" in seen["page"] and b"<iframe" not in seen["page"]
