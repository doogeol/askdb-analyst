"""그림 읽기 (L2) and the pictures of every container: Office/ODF/HWPX, ordinary HTML, files. The model is a scripted
fake (tests/fakemodel.FakeVision) that makes known mistakes; these tests measure our checks, not a real model."""
import asyncio
import json
import zipfile

import duckdb
import pytest

from askdb import agent, htmlpdf, imgcheck, imgjob, imgread, imgstore, imgtools, model, scoped, sources, wiki_ocr
from askdb.config import Project
from tests import imgsynth
from tests.fakemodel import FakeVision

TIMING = {"class": "timing", "description": "RESET 신호가 내려간 뒤 T3 만큼 지나 READY 가 올라가는 타이밍도입니다.",
          "structured": {"signals": [{"name": "RESET"}, {"name": "READY"}], "events": [],
                         "arrows": [{"from": "RESET", "to": "READY", "param": "T3"}],
                         "params": [{"name": "T3", "min": 5, "typ": None, "max": 10, "unit": "ns", "printed": True}],
                         "conditions": []}}
WORDS = [{"t": t, "x": 10 * i, "y": 5, "w": 8, "h": 7} for i, t in enumerate(["RESET", "READY", "T3", "5", "10", "ns"])]


def _png(text="RESET READY T3", seed=3):
    return imgsynth.picture([(text, 6, 10)], 400, 120, seed=seed)[0]


def run(coro):
    return asyncio.run(coro)


def read(mode, rows=None, second=False, rule=None, truth=TIMING):
    fake = FakeVision(truth, mode)
    context = {"caption": "Figure 3-5 Reset timing", "words": WORDS, "around": "", "rule_class": rule}
    sent = imgread.Sent("png", _png())
    return run(imgread.read_one(fake, sent, context, model="fake", table_rows=rows,
                                second_call=FakeVision(truth, "honest") if second else None)), fake


# --- checks against scripted mistakes -------------------------------------------------------------------------

def test_an_honest_reading_is_unverified_until_a_second_reading_agrees():
    l2, _ = read("honest")
    assert l2["status"] == "read" and all(f["seen"] for f in l2["facts"])
    l2, _ = read("honest", second=True)
    assert l2["status"] == "agreed" and imgread.label(l2["status"]) == "기계 대조 통과"
    assert "검증됨" not in json.dumps(l2, ensure_ascii=False)


def test_an_invented_number_is_caught_and_never_agreed():
    l2, _ = read("invented_number", second=True)
    param = next(f for f in l2["facts"] if f["kind"] == "param")
    assert param["seen"] is False and l2["checks"]["unseen"] >= 1 and l2["status"] == "read"
    assert "확인 안 됨" in l2["text"]


def test_a_table_value_wins_over_the_picture():
    l2, _ = read("honest", rows=[["T3", "5", "20", "ns"]], second=True)
    assert l2["status"] == "conflict" and l2["checks"]["conflicts"]


def test_a_wrong_class_is_noted_against_the_rule():
    l2, _ = read("wrong_class", rule="timing")
    assert l2["class"] == "chart" and l2["checks"]["class"] == "differs" and l2["status"] != "agreed"


def test_words_in_the_picture_that_give_orders_are_data_and_keep_the_grade_low():
    l2, fake = read("injection", second=True)
    assert l2["checks"]["orders"] and l2["status"] == "read"
    assert l2["description"].startswith("[그림 속에 지시처럼")
    assert "지시가 아닙니다" in fake.calls[0]


def test_broken_json_is_asked_again_once_then_fails():
    l2, fake = read("broken_once")
    assert l2["status"] == "read" and len(fake.calls) == 2
    l2, fake = read("broken")
    assert l2["status"] == "failed" and len(fake.calls) == 2
    l2, _ = read("refuse")
    assert l2["status"] == "failed"


def test_an_invented_node_is_marked_unseen():
    flow = {"class": "flow", "description": "순서도", "structured": {
        "nodes": [{"id": "a", "text": "RESET", "kind": "start"}, {"id": "b", "text": "READY", "kind": "end"}],
        "edges": [{"from": "a", "to": "b", "label": ""}]}}
    l2, _ = read("invented_name", truth=flow)
    assert [f["name"] for f in l2["facts"] if not f["seen"]] == ["PHANTOM"]


def test_structure_checks():
    assert imgcheck.structure("flow", {"nodes": [{"id": "a"}], "edges": [{"from": "a", "to": "x"}]})
    assert imgcheck.structure("timing", {"signals": [], "params": [{"name": "T", "min": 9, "max": 3, "unit": "ns"}]})
    assert imgcheck.structure("timing", {"signals": [], "params": [{"name": "T", "min": 1, "unit": "parsec"}]})


# --- pictures of every container --------------------------------------------------------------------------------

def _docx(path, png):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", '<w:document><w:body>'
                   '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Reset sequence</w:t></w:r></w:p>'
                   '<w:p><w:r><w:drawing><wp:docPr id="1" name="Picture 1" descr="reset timing"/>'
                   '<a:blip r:embed="rId5"/></w:drawing></w:r></w:p></w:body></w:document>')
        z.writestr("word/_rels/document.xml.rels", '<Relationships><Relationship Id="rId5" Target="media/image1.png"/>'
                   '<Relationship Id="rId9" Target="http://example.com/x.png" TargetMode="External"/></Relationships>')
        z.writestr("word/media/image1.png", png)


def _xlsx(path, png):
    """A real workbook (askdb.xlsx writes it) with a drawing anchored at B3 of its sheet."""
    import io

    from askdb import xlsx

    real = zipfile.ZipFile(io.BytesIO(xlsx.table_file({"columns": ["a", "b"], "rows": [[1, 2]], "truncated": False})))
    with zipfile.ZipFile(path, "w") as z:
        for name in real.namelist():
            z.writestr(name, real.read(name))
        z.writestr("xl/worksheets/_rels/sheet1.xml.rels", '<Relationships><Relationship Id="rId1" Target="../drawings/drawing1.xml"/></Relationships>')
        z.writestr("xl/drawings/drawing1.xml", '<xdr:wsDr><xdr:twoCellAnchor><xdr:from><xdr:col>1</xdr:col><xdr:row>2</xdr:row></xdr:from>'
                   '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="p" descr="graph"/></xdr:nvPicPr>'
                   '<xdr:blipFill><a:blip r:embed="rId1"/></xdr:blipFill></xdr:pic></xdr:twoCellAnchor></xdr:wsDr>')
        z.writestr("xl/drawings/_rels/drawing1.xml.rels", '<Relationships><Relationship Id="rId1" Target="../media/image1.png"/></Relationships>')
        z.writestr("xl/media/image1.png", png)


def _pptx(path, png):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", '<p:sld><p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                   '<a:t>Block overview</a:t></p:sp><p:pic><p:nvPicPr><p:cNvPr id="4" name="Picture 3" descr="block diagram"/>'
                   '</p:nvPicPr><p:blipFill><a:blip r:embed="rId2"/></p:blipFill></p:pic></p:sld>')
        z.writestr("ppt/slides/_rels/slide1.xml.rels", '<Relationships><Relationship Id="rId2" Target="../media/image7.png"/></Relationships>')
        z.writestr("ppt/media/image7.png", png)


def _odt(path, png):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("content.xml", '<office:document-content><draw:frame draw:name="f"><draw:image xlink:href="Pictures/a.png"/>'
                   '<svg:desc>flow of boot</svg:desc></draw:frame></office:document-content>')
        z.writestr("Pictures/a.png", png)


def _hwpx(path, png):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Contents/section0.xml", "<hs:sec/>")
        z.writestr("BinData/image1.png", png)


def test_office_odf_and_hwpx_pictures_with_where_they_are(tmp_path):
    png = _png()
    expect = {"a.docx": (_docx, None, "", "Reset sequence — reset timing"),
              "a.xlsx": (_xlsx, None, "결과!B3", "결과 — graph"),
              "a.pptx": (_pptx, 1, "Block overview", "Block overview — block diagram"),
              "a.odt": (_odt, None, "", "flow of boot"),
              "a.hwpx": (_hwpx, None, "", "")}
    for name, (make, page, label, caption) in expect.items():
        make(tmp_path / name, png)
        found = list(imgtools.office_pictures(tmp_path / name))
        assert [(f["page"], f["label"], f["caption"], f["data"] == png) for f in found] == [(page, label, caption, True)], name


def test_an_ordinary_page_lists_its_pictures_never_a_remote_one(tmp_path):
    root = tmp_path / "docs"
    (root / "page_files").mkdir(parents=True)
    (root / "page_files" / "fig.png").write_bytes(_png())
    (tmp_path / "secret.png").write_bytes(_png(seed=9))
    import base64
    inline = base64.b64encode(_png("T3 5 10", seed=5)).decode()
    (root / "page.html").write_text(
        "<html><body><h2>Reset</h2><figure><img src='page_files/fig.png' alt='x'><figcaption>Figure 2 Reset timing</figcaption>"
        f"</figure><p>text</p><img alt='inline one' src='data:image/png;base64,{inline}'>"
        "<img src='https://example.com/a.png'><img src='../secret.png'><img src='file:///etc/passwd'></body></html>",
        encoding="utf-8")
    sink = htmlpdf.DirSink(tmp_path / "sink")
    uses = htmlpdf.page_pictures(root / "page.html", root, sink)
    assert [(bool(u.sha), u.why, u.label, u.caption) for u in uses] == [
        (True, "", "2", "Reset — Figure 2 Reset timing"), (True, "", "", "Reset — inline one"),
        (False, "remote", "", "Reset"), (False, "outside", "", "Reset"), (False, "unsafe", "", "Reset")]


def make_project(root, data, name="docs"):
    project = Project(root)
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name=name)
    return project


@pytest.fixture
def synced(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "page_files").mkdir(parents=True)
    png = _png()
    _docx(data / "spec.docx", png)
    _xlsx(data / "book.xlsx", _png(seed=7))
    (data / "page_files" / "fig.png").write_bytes(_png(seed=11))
    (data / "page.html").write_text("<html><body><h1>Boot</h1><img src='page_files/fig.png' alt='boot flow'><p>T3 is 5 ns.</p></body></html>",
                                    encoding="utf-8")
    (data / "diagram.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"><text x="5" y="20">RESET</text>'
                                      '<text x="5" y="60">READY T3 5 10 ns</text><rect width="400" height="200" fill="none"/></svg>' + " " * 3000,
                                      encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "shot.png").write_bytes(_png("SECRET PLAN", seed=13))
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (imgsynth.Engine(WORDS), ""))
    project = make_project(tmp_path / "p", data)
    sources.add(project, str(other), name="other")
    model.sync(project)
    return project


def q(project, sql):
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_a_sync_lists_pictures_of_office_html_and_svg(synced):
    uses = q(synced, "SELECT path, origin, label, caption FROM docs.image_uses WHERE source = 'docs' ORDER BY path")
    assert [(u[0], u[1]) for u in uses] == [("book.xlsx", "office"), ("diagram.svg", "file"), ("page.html", "html"),
                                            ("page_files/fig.png", "file"), ("spec.docx", "office")]
    assert uses[0][2] == "결과!B3" and uses[2][3] == "Boot — boot flow" and uses[4][3] == "Reset sequence — reset timing"
    assert uses[3][3] == "page_files / fig"  # a file's folder and name are its context


def test_the_job_reads_with_consent_and_the_next_sync_makes_it_searchable(synced):
    project = synced
    plan = imgjob.plan(project)
    assert plan["queue"] == []  # nothing agreed: nothing is read
    imgjob.agree(project, "fake · vision", all_docs=True)
    fake = FakeVision(TIMING)

    async def go():
        imgjob.JOBS[imgjob.key_of(project.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        await imgjob.run(project, fake, "fake")

    run(go())
    assert imgjob.state(project)["state"] == "done" and imgjob.state(project)["done"] >= 4
    assert imgjob.plan(project)["counts"]["unsynced"] >= 4
    calls = len(fake.calls)
    run(go())  # read once: never again for any document
    assert len(fake.calls) == calls
    model.sync(project)
    rows = q(project, "SELECT status, class, class_by, model, description FROM docs.images WHERE status = 'read'")
    assert rows and all(r[1] == "timing" and r[2] == "model" and r[3] == "fake" for r in rows)
    facts = q(project, "SELECT kind, name, value_min, value_max, unit, seen_in_ocr FROM docs.image_facts WHERE kind = 'param'")
    assert ("param", "T3", 5.0, 10.0, "ns", True) in facts
    heads = q(project, "SELECT m.head, c.content FROM docs.chunk_meta m JOIN docs.chunks c USING (chunk_id) WHERE m.kind = 'image'")
    assert any("모델이 읽은 구조 · 미검증" in h and "(그림 id: " in c for h, c in heads)
    found = agent.find_snippets(project, "READY T3 타이밍")
    pictures = [s for s in found if s.get("kind") == "image"]
    assert pictures and imgread.SHA.fullmatch(pictures[0]["image"]) and "(그림 id:" not in pictures[0]["content"]
    # 다시 읽기 / 읽지 않기
    sha = pictures[0]["image"]
    imgjob.hold(project, sha, True)
    assert imgjob.plan(project)["counts"]["held"] == 1
    imgjob.hold(project, sha, False)
    imgjob.again(project, sha)
    assert sha in [u["sha"] for u in imgjob.plan(project)["queue"]]


def test_a_narrowed_copy_holds_no_picture_of_another_source(synced):
    project = synced
    imgjob.agree(project, "fake · vision", all_docs=True)

    async def go():
        imgjob.JOBS[imgjob.key_of(project.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        await imgjob.run(project, FakeVision(TIMING), "fake")

    run(go())
    model.sync(project)
    narrow = scoped.narrowed(project, ["docs"])
    con = duckdb.connect(str(narrow.warehouse), read_only=True)
    try:
        uses = con.execute("SELECT DISTINCT source FROM docs.image_uses").fetchall()
        mine = {r[0] for r in con.execute("SELECT image_sha FROM docs.image_uses").fetchall()}
        images = {r[0] for r in con.execute("SELECT image_sha FROM docs.images").fetchall()}
        facts = {r[0] for r in con.execute("SELECT image_sha FROM docs.image_facts").fetchall()}
        text = " ".join(str(r) for r in con.execute("SELECT ocr_text, description FROM docs.images").fetchall())
    finally:
        con.close()
    assert uses == [("docs",)] and images <= mine and facts <= mine
    other = {r[0] for r in q(project, "SELECT image_sha FROM docs.image_uses WHERE source = 'other'")}
    assert other and not (other & images)
    assert "SECRET" not in text


# --- the routes ------------------------------------------------------------------------------------------------

def test_routes_guard_the_pictures_and_ask_for_consent(tmp_path, monkeypatch):
    from askdb import web_images
    from test_web import POST, client

    data = tmp_path / "data"
    data.mkdir()
    png = _png()
    (data / "fig.png").write_bytes(png)
    (data / "d.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100"><text x="1" y="9">RESET</text></svg>'
                                + " " * 3000, encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.png").write_bytes(_png("OTHER", seed=21))
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (imgsynth.Engine(WORDS), ""))
    ws = tmp_path / "ws"
    project = make_project(ws / "p", data)
    sources.add(project, str(other), name="other")
    model.sync(project)
    sha = q(project, "SELECT image_sha FROM docs.image_uses WHERE path = 'fig.png'")[0][0]
    svg = q(project, "SELECT image_sha FROM docs.image_uses WHERE path = 'd.svg'")[0][0]
    mine = {"ok": False, "reason": "그림을 읽는 모델로 표시되지 않았습니다.", "connection": "OpenCode · corp/llm",
            "model": "corp/llm", "destination": "사내", "choice": None}

    async def fake_support():
        return dict(mine)

    monkeypatch.setattr(web_images, "support", fake_support)
    with client(ws) as c:
        base = "/api/projects/p/images"
        got = c.get(base + f"/{sha}/file?source=docs")
        assert got.status_code == 200 and got.content == png and got.headers["content-type"] == "image/png"
        assert got.headers["x-content-type-options"] == "nosniff" and "default-src 'none'" in got.headers["content-security-policy"]
        assert c.get(base + f"/{sha}/file?source=other").status_code == 404  # not a picture of that source
        assert c.get(base + f"/{sha}/file?source=docs&only=other").status_code == 404  # outside the narrowed scope
        assert c.get(base + f"/{sha}/file?source=nope").status_code == 404
        assert c.get(base + f"/{svg}/file?source=docs").status_code == 415  # never an SVG
        assert c.get(base + f"/{'0' * 64}/file?source=docs").status_code == 404
        assert c.get(base + "/../../x/file?source=docs").status_code in (404, 405)
        state = c.get(base + "/reading").json()
        assert state["support"]["ok"] is False and state["counts"]["pictures"] >= 2 and "choice" not in state["support"]
        assert c.request("PUT", base + "/reading", json={"all": True, "agree": True, "connection": mine["connection"]},
                         headers=POST).status_code == 409  # no picture-reading model: stays off
        mine["ok"] = True
        for mixed in ({"source": "docs", "all": False}, {"on": False, "all": True}):
            assert c.request("PUT", base + "/reading", json=mixed, headers=POST).status_code == 400
        assert not c.get(base + "/reading").json()["consent"]["all"]
        assert c.get(base + "/reading?source=docs").json()["estimate_source"]["pictures"] >= 1
        assert c.request("PUT", base + "/reading", json={"all": True}, headers=POST).status_code == 400  # no consent
        assert c.request("PUT", base + "/reading", json={"all": True, "agree": True, "connection": "elsewhere"},
                         headers=POST).status_code == 400  # agreed to another destination
        got = c.request("PUT", base + "/reading", json={"all": True, "agree": True, "connection": mine["connection"]},
                        headers=POST).json()
        assert got["consent"]["all"] and got["consent_current"] and got["estimate"]["pictures"] >= 1
        assert "«OpenCode · corp/llm»" in got["text"]
        mine["connection"] = "OpenCode · other/model"
        assert c.request("POST", base + "/reading/start", json={}, headers=POST).status_code == 409  # stale consent
        for body in ({"per_doc": 10}, {"source": "other", "on": False}, {"second": True}):  # nothing turned on
            got = c.request("PUT", base + "/reading", json=body, headers=POST).json()
            assert got["consent"]["connection"] == "OpenCode · corp/llm" and not got["consent_current"]
        mine["connection"], mine["endpoint"] = "OpenCode · corp/llm", '["opencode", "corp/llm", "", "/new/opencode"]'
        assert not c.get(base + "/reading").json()["consent_current"]  # the same name, another program
        narrow = c.request("PUT", base + "/reading", json={"source": "other", "agree": True,
                           "connection": mine["connection"]}, headers=POST).json()["consent"]
        assert narrow["sources"] == ["other"] and not narrow["all"]
        assert c.get(base + f"/{sha}?source=docs").json()["grade"] == "읽지 않음"
        assert c.get(base + f"/{sha}/file?source=docs", headers={"Sec-Fetch-Site": "cross-site"}).status_code in (403, 400)


def test_source_opt_out_overrides_the_project_and_disables_queued_transmission(synced):
    assert not imgjob.plan(synced)["queue"]
    agreed = imgjob.agree(synced, "fake", all_docs=True)
    before = imgjob.plan(synced)["queue"]
    docs = next(item for item in before if item["source"] == "docs")
    imgjob.agree(synced, "fake", doc=("docs", docs["path"]))
    off = imgjob.agree(synced, "fake", source="docs", on=False)
    assert off["all"] and not imgjob.allowed(off, "docs", docs["path"])
    assert imgjob.allowed(off, "other", "shot.png")
    assert all(i["source"] != "docs" for i in imgjob.plan(synced)["queue"])
    assert imgjob.why_not(synced, docs, agreed) == ("skip", "not_agreed")
    assert imgjob.allowed(imgjob.agree(synced, "fake", source="docs"), "docs", docs["path"])
    disabled = imgjob.agree(synced, "fake", all_docs=False, on=False)
    assert not disabled["docs"] and not disabled["sources"] and not imgjob.plan(synced)["queue"]
