"""A dashboard leaves the app as it is seen (docs/release-notes-0.8.8.md): the exported page draws every card
(charts as SVG, tables, number tiles, diagrams, SVG drawings, pictures, wiki pages and text as Markdown drawn) and runs
a web app in the chat's sandbox with its code behind 코드 보기; the PDF is the same page with a picture of each app."""
import html
import re
from html.parser import HTMLParser

import duckdb
import pytest

import faithful_fixture as fx
from askdb import appshot, basis, boardfiles, chats, dash_apps, dash_fs, dash_objects, faithful
from askdb.config import Project
from test_board import SQL, answer
from test_web import client

DASH = "/api/projects/shop/dash"
WIKI = "# 회의\n\n결정을 **적었습니다**.\n\n```mermaid\nflowchart LR\n  가 --> 나\n```\n"


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    con = duckdb.connect(str(p.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(p)
    return p


def board(project) -> str:
    """A dashboard of every card kind: chart, table, number, diagram (both languages), SVG, picture, wiki, text of
    the answer, a pinned code block and a web app."""
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "모든 카드")["id"]
    first = answer(text=fx.TEXT, svgs=[0], at="2026-12-16T10:00:00")
    total = answer("e2", "SELECT sum(amount) AS total FROM sales", {"columns": ["total"], "rows": [[7]], "truncated": False},
                   chart=False, text="합계입니다.")
    store.append(cid, first)
    store.append(cid, total)
    made = dash_fs.create(project, "", "모든 카드", "blank")
    sha = made["sha"]
    blocks = {b["lang"]: b["text"] for b in dash_objects.codes(fx.TEXT)}
    objects = [{"kind": "chart"}, {"kind": "table"}, {"kind": "diagram", "text": blocks["diagram"]},
               {"kind": "diagram", "text": blocks["mermaid"]}, {"kind": "svg", "n": 0}, {"kind": "html", "n": 0},
               {"kind": "code", "text": blocks["python"]}]
    _, found = dash_objects.pin(project, made["id"], sha, first, cid, objects)
    _, found = dash_objects.pin(project, made["id"], found["sha"], total, cid, [{"kind": "number"}])
    (project.wiki / "노트").mkdir(parents=True, exist_ok=True)
    (project.wiki / "노트" / "회의.md").write_text(WIKI, encoding="utf-8")
    picture = dash_fs.put_asset(project, fx.png())
    done = dash_fs.patch(project, made["id"], found["sha"], [
        {"op": "image", "asset": picture, "alt": "로고"}, {"op": "wiki", "path": "노트/회의.md"},
        {"op": "text", "text": "## 요약\n\n```svg\n" + fx.SVG + "\n```\n"}])
    assert done["sha"]
    app = next(c for c in dash_fs.find(project, made["id"])["_doc"]["cards"] if c["type"] == "app")
    dash_apps.agree(project, made["id"], app["id"], app["current"], False)
    return made["id"]


class Visible(HTMLParser):
    """The words a reader sees without opening anything: outside <details>, <script>, <style> and frames."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden, self.words, self.frames, self.code_blocks = [], [], [], 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "iframe":
            self.frames.append(attrs)
        if tag in ("details", "script", "style", "title"):
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.words.append(data)


def read(text: str) -> Visible:
    found = Visible()
    found.feed(text)
    return found


def exported(project, bid, **kw):
    page = dash_fs.page(project, dash_fs.find(project, bid))
    cards = dash_fs.export_cards(project, page["cards"])
    computed = boardfiles.computed(project, [c for c in cards if c.get("type", "query") == "query"])
    by_id = {c["id"]: c for c in computed}
    return [by_id.get(c["id"], c) for c in cards]


def test_the_exported_page_shows_every_card_as_the_dashboard_does(project):
    bid = board(project)
    with client(project.root.parent) as c:
        got = c.get(f"{DASH}/b/{bid}/export.html")
    assert got.status_code == 200 and got.headers["content-type"].startswith("text/html")
    text = got.text
    seen = read(text)
    visible = " ".join(seen.words)
    for raw in fx.RAW + ("[A] ->", "flowchart", "가 --> 나", "def total", "<svg", "<!doctype"):
        assert raw not in visible, raw
    assert "```" not in text
    # drawn: the chart as SVG, the number tile, diagrams, the SVG drawing, the picture, the wiki page as Markdown
    assert 'class="fx-chart-svg"' in text and "drawChart" not in text and '"series"' not in text
    assert 'class="fx-kpi"' in text and "<strong>7</strong>" in text
    assert text.count('class="dg-fig') >= 3  # two diagram cards and the wiki page's mermaid
    assert text.count('class="fx-user-svg"') == 2  # the SVG card and the text card's fence
    assert 'class="fx-pic"' in text and "data:image/png;base64," in text
    assert "<strong>적었습니다</strong>" in text
    # the pinned code block is code, the app runs, its code is behind 코드 보기 only
    assert '<span class="t-k">def</span> <span class="t-f">total</span>' in text and "<pre><code>" in text
    assert len(seen.frames) == 1 and seen.frames[0]["sandbox"] == "allow-scripts allow-forms"
    assert "allow-same-origin" not in text and faithful.BANNER in text and faithful.CODE_VIEW in text
    outside = re.sub(r'<details class="fx-code">.*?</details>', "", text, flags=re.S)
    outside = re.sub(r'srcdoc="[^"]*"', "", outside)
    assert 'addEventListener(&quot;click&quot;' not in outside and "addEventListener(\"click\"" not in outside
    # the walls: a policy meta, no address but plain text, no data in the app
    assert '<meta http-equiv="Content-Security-Policy"' in text and "connect-src 'none'" in html.unescape(text)
    assert not re.search(r'(?:src|href)="https?:', text)
    assert "ASKDB_DATA = {" not in text and faithful.DATA_NOTE not in text
    assert SQL not in text and "회의.md" not in text
    assert text.count("<script") - text.count("<script nonce=") == 0  # every script carries the page's nonce


def test_apps_can_be_left_out_and_the_file_holds_no_script_then(project):
    bid = board(project)
    with client(project.root.parent) as c:
        text = c.get(f"{DASH}/b/{bid}/export.html?apps=0").text
    assert "<iframe" not in text and faithful.NOT_INCLUDED in text and "script-src 'none'" in html.unescape(text)


def test_the_pdf_is_the_page_with_a_picture_of_each_app(project, monkeypatch):
    bid = board(project)
    asked, printed = [], []
    shot = fx.png(4, 3)

    def shots(pages, width=760):
        asked.append(list(pages))
        return {page: shot for page in pages}

    def print_pdf(page, title=""):
        printed.append(page.decode("utf-8"))
        return b"%PDF-1.7 fake"

    monkeypatch.setattr(appshot, "shots", shots)
    monkeypatch.setattr(appshot, "print_pdf", print_pdf)
    with client(project.root.parent) as c:
        got = c.get(f"{DASH}/b/{bid}/export.pdf")
    assert got.status_code == 200 and got.headers["content-type"] == "application/pdf" and got.content == b"%PDF-1.7 fake"
    assert len(asked) == 1 and len(asked[0]) == 1 and "클릭 카운터" in asked[0][0]
    page = printed[0]
    assert "<iframe" not in page and "<script" not in page and "script-src 'none'" in html.unescape(page)
    assert 'class="fx-app fx-shot"' in page and faithful.SHOT_CAPTION in page and 'class="fx-chart-svg"' in page


def test_without_a_browser_the_pdf_route_says_so(project, monkeypatch):
    bid = board(project)

    def no_browser(page, title=""):
        raise appshot.NoBrowser("없음")

    monkeypatch.setattr(appshot, "print_pdf", no_browser)
    with client(project.root.parent) as c:
        got = c.get(f"{DASH}/b/{bid}/export.pdf")
    assert got.status_code == 409 and got.json()["code"] == "no_browser" and "Edge" in got.json()["error"]


def test_a_diagram_card_keeps_its_source_and_language_for_the_page(project):
    bid = board(project)
    cards = exported(project, bid)
    diagrams = [c for c in cards if c.get("type") == "diagram"]
    assert [d["lang"] for d in diagrams] == ["diagram", "mermaid"] and diagrams[0]["source"].startswith("제목")
    text = boardfiles.to_html(cards, "모든 카드", project=project)
    assert "flowchart LR" not in " ".join(read(text).words)
    assert "다이어그램" in boardfiles._other(diagrams[0]) and "웹 앱 · 내보낸 HTML에서는" in boardfiles.APP_NOTE
