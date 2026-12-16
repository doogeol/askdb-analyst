"""A conversation shared as it is shown (design: the faithful share): web apps run in a shared file and link
under the page's own policy, the listener sends exactly that policy, the options gate what goes in, and the
chat's PDF is the same page with each app as a picture."""
from __future__ import annotations

import asyncio
import html
import json
import re

import pytest

from askdb import appshot, chat_share, faithful, share, share_server, web, webrender
from tests import faithful_fixture as fx
from tests.test_chat_share import CHATS
from tests.test_share_link import API, client, get, only_here, path_of, switch_on, project  # noqa: F401

NO_APPS = faithful.View().header_policy()
DATA = 'Object.defineProperty(window,"ASKDB_DATA"'  # what puts the rows in (the fixture's own code only reads them)


def policies_of(page: str) -> list[str]:
    return [html.unescape(m) for m in re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">',
                                                 page.split("<body>", 1)[0])]


def running_policy() -> str:
    view = faithful.View()
    view.app(fx.COUNTER)
    return view.header_policy()


# --- the policy the listener may send ---------------------------------------------------------------

def test_the_listener_takes_the_pages_own_policy_only_when_it_is_one_of_the_expected_words():
    assert share_server.policy_ok(NO_APPS) and share_server.policy_ok(running_policy())
    good = running_policy()
    for bad in (None, "", 5, good + "\r\nx: y", good.replace("'none'; sandbox", "'self'; sandbox"),
                good.replace("sandbox allow-scripts allow-forms", "sandbox allow-scripts allow-same-origin"),
                good.replace("frame-ancestors 'none'", "frame-ancestors *"),
                good.replace("; sandbox allow-scripts allow-forms", ""), good.replace("connect-src 'none'", "connect-src data:"),
                good.replace("script-src ", "script-src https://cdn.example.com "), good + "; report-uri /x",
                good.replace("default-src 'none'", "default-src *"), ", ".join([good] * 5),
                good.replace("img-src data: blob:", "img-src data: blob: http:"), "default-src 'none'; frame-ancestors 'none'"):
        assert not share_server.policy_ok(bad), bad
        assert share_server.headers_of(bad) == share_server.SAFE
    sent = dict(share_server.headers_of(good))
    assert sent[b"content-security-policy"] == good.encode() and sent[b"referrer-policy"] == b"no-referrer"
    assert share.policy_of(good) == good and share.policy_of("default-src *") is None


def answer(app, path: str) -> tuple[int, dict, bytes]:
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "raw_path": path.encode(), "query_string": b"", "client": ("1.2.3.4", 1)}
    asyncio.run(app(scope, receive, send))
    head = sent[0]
    return head["status"], {k.decode(): v.decode() for k, v in head["headers"]}, b"".join(m.get("body", b"") for m in sent[1:])


def test_a_stored_policy_of_other_words_falls_back_to_the_safe_header(tmp_path):
    page = tmp_path / "s.html"
    page.write_bytes(b"<p>x</p>")
    table, token = share_server.Table(), "A" * 43
    app = share_server.App(table)
    good = running_policy()
    for policy, wanted in ((good, good), ("default-src *; sandbox allow-same-origin", None),
                           (None, None)):
        table.set({share_server.token_sha(token): share_server.Entry("s0123456789", str(page), 1e12, policy)})
        status, headers, body = answer(app, f"/s/{token}")
        assert status == 200 and body == b"<p>x</p>"
        assert headers["content-security-policy"] == (wanted or dict(share_server.SAFE)[b"content-security-policy"].decode())


# --- the file and the link --------------------------------------------------------------------------------

def test_a_link_runs_the_apps_under_the_pages_own_policy(project):
    cid = fx.make(project)
    with client(project) as c:
        port = switch_on(c)
        built = c.post(f"{CHATS}/{cid}/share/build", json={}).json()
        report = built["report"]
        assert report["apps_running"] == 3 and report["apps_on"] and not report["data_on"] and report["photos_in"] == 1
        preview = c.get(f"{API}/share/builds/{built['build']}")
        # the preview in the dialog: a policy of its own, no script, framed by askdb only
        held = preview.headers["content-security-policy"]
        assert "sandbox" in held and "allow-scripts" not in held and "frame-ancestors 'self'" in held
        made = c.post(API + "/shares", json={"build": built["build"], "expires": "1d"}).json()
        token = made["url"].rsplit("/", 1)[1]
        status, headers, body = get(port, path_of(made["url"]))
    page = body.decode()
    assert status == 200 and body == preview.content
    metas = policies_of(page)
    assert len(metas) == 2 and headers["content-security-policy"] == report["policy"].lower()  # `get` lowers it
    assert report["policy"] == ", ".join(
        p + f"; frame-ancestors 'none'; sandbox {faithful.SANDBOX}" for p in metas)
    assert "allow-same-origin" not in page and "allow-same-origin" not in report["policy"]
    assert headers["referrer-policy"] == "no-referrer" and '<meta name="referrer" content="no-referrer">' in page
    assert token not in page and token not in json.dumps(share.rows(project)) and page.count("<iframe") == 3
    assert f'sandbox="{faithful.SANDBOX}"' in page and DATA not in html.unescape(page)
    assert "data:image/png;base64," in page  # the photo sent with the question


@pytest.mark.parametrize("options, iframes, data, photo", [
    ({"apps": False}, 0, False, True), ({"data": True}, 3, True, True), ({"photos": False}, 3, False, False),
    ({"apps": False, "data": True}, 0, False, True)])
def test_the_options_gate_what_goes_in(project, options, iframes, data, photo):
    cid = fx.make(project)
    with client(project) as c:
        built = c.post(f"{CHATS}/{cid}/share/build", json=options).json()
        page = c.get(f"{API}/share/builds/{built['build']}").text
    report = built["report"]
    assert page.count("<iframe") == iframes == report["apps_running"]
    assert (DATA in html.unescape(page)) is data and (report["apps_data"] > 0) is data
    if data:  # frozen, a read-only copy
        assert "Object.freeze" in html.unescape(page) and report["apps_data"] == 3
    assert ("data:image/png;base64," in page) is photo
    if not iframes:
        assert report["policy"] == NO_APPS and "<script" not in page and faithful.NOT_INCLUDED in page
        assert "sandbox allow-scripts" not in report["policy"]


# --- the chat's PDF --------------------------------------------------------------------------------------

class Fake:
    def __init__(self):
        self.asked, self.printed = [], []

    def shots(self, pages, width):
        self.asked.append(list(pages))
        return {page: fx.png() for page in pages if "할인 계산기" not in page}

    def print_pdf(self, page, title):
        self.printed.append((page, title))
        return b"%PDF-1.7 fake"


def test_the_pdf_route(project, monkeypatch):
    fake = Fake()
    monkeypatch.setattr(appshot, "RENDERER", fake)
    cid = fx.make(project)
    with client(project) as c:
        got = c.get(f"{CHATS}/{cid}/export.pdf")
        assert got.status_code == 200 and got.content == b"%PDF-1.7 fake", got.text
        assert got.headers["content-type"] == "application/pdf" and got.headers["x-askdb-apps"] == "shot=2;boxed=1"
        assert "attachment" in got.headers["content-disposition"] and ".pdf" in got.headers["content-disposition"]
        assert sorted(fake.asked[0]) == sorted([fx.COUNTER, fx.CALCULATOR, fx.DATA_APP])
        page = fake.printed[0][0].decode()
        assert "<iframe" not in page and "<script" not in page and page.count(faithful.SHOT_CAPTION) == 2
        assert faithful.NO_SHOT in page and "select 지역" in page
        # one answer, without SQL: no app in it, nobody asked for a picture
        got = c.get(f"{CHATS}/{cid}/export.pdf?turn=2&sql=0")
        assert got.status_code == 200 and got.headers["x-askdb-apps"] == "shot=0;boxed=0" and len(fake.asked) == 1
        page = fake.printed[-1][0].decode()
        assert "월별 추이" in page and "지역별 매출을" not in page and "select" not in page
        upto = c.get(f"{CHATS}/{cid}/export.pdf?turn=2&upto=1")
        assert upto.status_code == 200 and "지역별 매출을" in fake.printed[-1][0].decode()
        for bad in ("99", "0", "x", "-1"):
            assert c.get(f"{CHATS}/{cid}/export.pdf?turn={bad}").status_code == 404, bad
        assert c.get(f"{CHATS}/c0123456789/export.pdf").status_code == 404


def test_the_pdf_route_without_a_browser(project, monkeypatch):
    monkeypatch.setattr(appshot, "RENDERER", None)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
    cid = fx.make(project)
    with client(project) as c:
        got = c.get(f"{CHATS}/{cid}/export.pdf")
    assert got.status_code == 409 and got.json()["code"] == "no_browser" and "PDF로 저장" in got.json()["error"]


# --- the screens -----------------------------------------------------------------------------------------

def test_the_screens():
    static = web.STATIC
    dialog = (static / "wikishare.js").read_text(encoding="utf-8")
    ask = (static / "ask.js").read_text(encoding="utf-8")
    for words in ("앱을 동작하는 상태로 포함", "답의 표를 앱에 넣기", "질문과 함께 보낸 사진 포함",
                  "받는 사람의 브라우저에서 AI가 만든 앱이 격리된 칸 안에서 실행됩니다. 네트워크·저장소는 막혀 있습니다.",
                  "미리보기에서는 앱이 실행되지 않습니다. 공유한 파일과 링크에서는 실행됩니다."):
        assert words in dialog, words
    warn = re.search(r'export const APP_DATA_WARN = ("[^"]+");', ask)[1]
    assert re.search(r'export const APP_DATA_WARN = ("[^"]+");', dialog)[1] == warn
    assert 'checked: true, "data-key": "chat-share-apps"' in dialog and 'checked: true, "data-key": "chat-share-photos"' in dialog
    assert 'h("input", { type: "checkbox", "data-key": "chat-share-data" })' in dialog  # off until ticked
    assert 'sandbox: "", src: address()' in dialog  # apps never run in the preview
    assert "회사" not in dialog
    menu = ask[ask.index("function exportButton"):ask.index("function turnMenuButton")]
    assert "/export.pdf?turn=" in menu and "response.status === 409" in menu and "X-Askdb-Apps" in menu
    assert '"PDF로 저장 (인쇄 창)"' in menu and "printTurn(entry)" in menu
