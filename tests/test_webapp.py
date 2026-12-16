"""A page an answer holds, run in the chat (design chat web app): the page, its policy and its routes."""
from __future__ import annotations

import json
import re

import pytest

import test_web
from askdb import htmlapp, web
from test_web import CHATS, POST, gate, question, synced  # noqa: F401  (fixtures)

CALC = ("<!doctype html><html lang='ko'><head><title>계산기</title></head><body>"
        "<input id=a><script>document.title='ok'</script></body></html>")
SPLIT = ("<!doctype html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head><body><p>x</p>"
         "<script src=\"app.js\"></script></body></html>")


# --- the page ----------------------------------------------------------------------------------

def test_pages_are_found_by_label_or_by_their_look():
    text = ("```HTML\n<p>하나</p>\n```\n```htm\n<p>둘</p>\n```\n```\n<!DOCTYPE html><p>셋</p>\n```\n"
            "```\nplain text\n```\n```html\n<p>넷</p>\n```\n> ```html\n> <p>인용</p>\n> ```\n")
    assert htmlapp.pages(text) == ["<p>하나</p>", "<p>둘</p>", "<!DOCTYPE html><p>셋</p>", "<p>넷</p>"]


def test_a_split_answer_is_put_back_together_only_when_it_is_plain():
    text = f"```html\n{SPLIT}\n```\n```css\np{{color:red}}\n```\n```javascript\nconsole.log('</script>')\n```\n"
    page = htmlapp.source(text, 0)
    assert "<style>\np{color:red}\n</style>" in page and "<link" not in page
    assert "<script>\nconsole.log('<\\/script>')\n</script>" in page and 'src="app.js"' not in page
    # two pages, or two style blocks: left as written
    assert htmlapp.source(text + f"```html\n{SPLIT}\n```\n", 0) == SPLIT
    assert htmlapp.source(text + "```css\nq{}\n```\n", 0).count("<link") == 1
    assert htmlapp.source(text, 1) is None


def test_the_boot_script_comes_first_and_a_refresh_is_taken_out():
    page = htmlapp.run_page("<!DOCTYPE html><meta http-equiv='refresh' content='0;url=http://x'><p>a</p>").decode()
    assert page.startswith("<!DOCTYPE html><meta charset=\"utf-8\"><script>(function(){")
    assert "refresh" not in page and page.endswith("<p>a</p>")
    assert htmlapp.run_page("<html><p>b</p></html>").decode().startswith("<!doctype html><meta charset")
    fragment = htmlapp.run_page("<p>c</p>").decode()
    assert fragment.startswith('<!doctype html><html lang="ko"><head><meta charset') and fragment.endswith("<body><p>c</p>")
    framed = htmlapp.run_page("<IFRAME src=x></iframe><object data=y></object><embed src=z><p>iframe</p>").decode()
    assert "<askdb-blocked-iframe src=x></askdb-blocked-iframe><askdb-blocked-object data=y>" in framed
    assert "<askdb-blocked-embed src=z><p>iframe</p>" in framed
    for needed in ('"submit"', "HTMLFormElement.prototype", "History.prototype", "RTCPeerConnection", '"tick"'):
        assert needed in htmlapp.BOOT


def test_the_rows_are_masked_capped_and_cannot_close_the_script(monkeypatch):
    entry = {"question": "q AKIAIOSFODNN7EXAMPLE", "result": {
        "columns": ["이름", "메모"], "rows": [["</script><script>alert(1)</script>", "password=hunter22"],
                                             ["주민 900101-1234567", 3], ["x", None]], "truncated": False}}
    data = htmlapp.data_of(entry)
    assert data["rows"][0][1] == "password=[REDACTED]" and data["rows"][1] == ["주민 (가린 값)", 3]
    assert "AKIA" not in data["question"] and data["truncated"] is False
    page = htmlapp.run_page("<p>a</p>", data).decode()
    assert "</script><script>alert" not in page and "\\u003c/script>" in page
    monkeypatch.setattr(htmlapp, "MAX_DATA_ROWS", 2)
    assert htmlapp.data_of(entry)["truncated"] is True and len(htmlapp.data_of(entry)["rows"]) == 2
    assert htmlapp.data_of({"result": None}) is None and htmlapp.data_of({}) is None


def test_the_download_keeps_its_own_walls_and_the_wiki_gets_code():
    file = htmlapp.file_page(CALC).decode()
    assert file.startswith("<!doctype html><meta charset=\"utf-8\"><meta http-equiv=\"Content-Security-Policy\"")
    assert "connect" not in htmlapp.FILE_POLICY and "default-src 'none'" in htmlapp.FILE_POLICY and file.endswith(CALC[15:])
    body = htmlapp.wiki_body("a ```` b")
    assert "`````html\na ```` b\n`````" in body


@pytest.mark.parametrize("question,asked", [("할인 계산기 웹앱 만들어줘", True), ("이걸 html로 만들어 실행되게", True),
                                            ("매출 대시보드 만들어줘", True), ("시뮬레이터", True),
                                            ("지난달 매출은?", False), ("쿼리 실행 계획", False)])
def test_the_rule_goes_only_with_a_question_for_an_app(question, asked):
    notes, only, fields = htmlapp.extra_hook(None, None, None, {"question": question})
    assert (notes == [htmlapp.RULE]) is asked and only is None and fields == {}
    assert "window.ASKDB_DATA" in htmlapp.RULE and "```html" in htmlapp.RULE


# --- the routes --------------------------------------------------------------------------------

POLICY = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
          "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
          "form-action 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; manifest-src 'none'; "
          "object-src 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox allow-scripts allow-forms")
FRAME = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "iframe"}


@pytest.fixture
def app_entry(synced, gate, monkeypatch):  # noqa: F811
    gate.opened = True
    monkeypatch.setattr(test_web, "ANSWER", f"앱입니다.\n```\n{CALC}\n```\n끝\n```html\n<p>둘째</p>\n```\n")
    cid = test_web.new_chat(synced)
    entry = question(synced, "계산기 앱", cid)
    return f"{CHATS}/{cid}/entries/{entry['id']}/html"


def test_the_run_route_serves_the_page_under_its_policy(synced, app_entry):  # noqa: F811
    page = synced.get(f"{app_entry}/0/run", headers=FRAME)
    assert page.status_code == 200 and page.headers["content-type"] == "text/html; charset=utf-8"
    assert page.text.startswith("<!doctype html><meta charset") and "document.title='ok'" in page.text
    assert "ASKDB_DATA" not in page.text
    expected = {"content-security-policy": POLICY, "x-frame-options": "SAMEORIGIN", "cache-control": "no-store",
                "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
                "cross-origin-resource-policy": "same-origin", "cross-origin-opener-policy": "same-origin",
                "x-dns-prefetch-control": "off"}
    assert {name: page.headers.get(name) for name in expected} == expected
    assert "camera=()" in page.headers["permissions-policy"] and "set-cookie" not in page.headers
    assert synced.get(f"{app_entry}/1/run", headers=FRAME).text.endswith("<body><p>둘째</p>")
    # the preview counts the unlabelled page too, and stays dead
    dead = synced.get(f"{app_entry}/0", headers=FRAME)
    assert dead.status_code == 200 and dead.headers["content-security-policy"].endswith("; sandbox")


def test_the_run_route_is_for_askdbs_own_frame_only(synced, app_entry):  # noqa: F811
    assert synced.get(f"{app_entry}/0/run", headers={**FRAME, "Sec-Fetch-Dest": "document"}).status_code == 403
    refused = synced.get(f"{app_entry}/0/run", headers={**FRAME, "Sec-Fetch-Site": "cross-site"})
    assert refused.status_code == 403 and refused.headers["x-frame-options"] == "DENY"
    for number in ("2", "-1", "x", "0000000"):
        missing = synced.get(f"{app_entry}/{number}/run", headers=FRAME)
        assert missing.status_code == 404 and "sandbox" not in missing.headers["content-security-policy"], number
    other = app_entry.replace("/entries/", "/entries/zz").rsplit("/html", 1)[0] + "/html"
    assert synced.get(f"{other}/0/run", headers=FRAME).status_code == 404
    synced.cookies.clear()
    try:
        assert synced.get(f"{app_entry}/0/run", headers=FRAME).status_code == 401
    finally:
        synced.cookies.set(f"askdb_{test_web.PORT}", test_web.TOKEN)


def test_rows_go_in_only_when_asked_and_masked(synced, app_entry):  # noqa: F811
    page = synced.get(f"{app_entry}/0/run?data=1", headers=FRAME).text
    found = re.search(r'Object\.defineProperty\(window,"ASKDB_DATA".*?\}\)\((\{.*?\})\)\}\);</script>', page)
    data = json.loads(found[1])
    assert data["columns"] == ["지역", "매출"] and data["rows"] == [["서울", 3], ["부산", 2]]
    assert data["chart"]["type"] == "bar" and page.index("ASKDB_DATA") > page.index("\"tick\"")


def test_the_frame_id_puts_the_measuring_script_in_once_and_a_bad_one_none(synced, app_entry):  # noqa: F811
    fid = "a1b2c3d4e5f60718293a4b5c"
    page = synced.get(f"{app_entry}/0/run?fit={fid}&data=1", headers=FRAME)
    assert page.status_code == 200 and page.headers["content-security-policy"] == POLICY
    assert page.text.count('kind:"fit"') == 1 and f'var I="{fid}"' in page.text
    assert page.text.index('"tick"') < page.text.index('kind:"fit"') < page.text.index("ASKDB_DATA")
    for bad in ("x", "%3C/script%3E" + "a" * 20, fid + "%22", fid * 3):
        assert 'kind:"fit"' not in synced.get(f"{app_entry}/0/run?fit={bad}", headers=FRAME).text, bad


def test_a_huge_app_is_not_run(synced, app_entry, monkeypatch):  # noqa: F811
    monkeypatch.setattr(htmlapp, "MAX_APP", len(CALC) - 1)
    assert synced.get(f"{app_entry}/0/run", headers=FRAME).status_code == 413
    assert synced.get(f"{app_entry}/1/run", headers=FRAME).status_code == 200


def test_the_download_and_the_wiki_note(synced, app_entry):  # noqa: F811
    file = synced.get(f"{app_entry}/0/file")
    assert file.status_code == 200 and file.headers["content-type"] == "application/octet-stream"
    assert "attachment;" in file.headers["content-disposition"] and ".html" in file.headers["content-disposition"]
    assert "Content-Security-Policy" in file.text and CALC[15:] in file.text
    made = synced.post(f"{app_entry}/0/wiki", json={}, headers=POST)
    assert made.status_code == 200, made.text
    again = synced.post(f"{app_entry}/0/wiki", json={}, headers=POST).json()
    assert made.json()["title"] == "계산기 앱" and again["title"] == "계산기 앱 2"
    assert synced.post(f"{app_entry}/0/wiki", json={}).status_code == 403  # no Origin
    assert web.RUN.fullmatch(app_entry.split("?")[0] + "/0/run")


def test_later_questions_are_told_of_a_page_not_given_it():
    from askdb import agent
    text = "a\n```\n<!doctype html><p>x</p>\n```\nb\n```htm\n<p>y</p>\n```\n```\nplain\n```"
    assert agent.digest_text(text) == "a\n(HTML 생략)\nb\n(HTML 생략)\n```\nplain\n```"


def test_markdown_js_counts_pages_as_the_server_does():
    text = (web.STATIC / "markdown.js").read_text(encoding="utf-8")
    assert 'const PAGE_LANGS = ["html", "htm", "xhtml"];' in text and list(htmlapp.LANGS) == ["html", "htm", "xhtml"]
    assert "const BARE_PAGE = /^\\s*(?:<!doctype\\s+html|<html[\\s>])/i;" in text
    assert htmlapp.BARE.pattern == r"\s*(?:<!doctype\s+html|<html[\s>])"


# --- links, base and frames: nothing that opens a connection before the policy is asked (0.8.2) ------

def test_links_base_and_http_equiv_are_renamed_or_taken_out_in_the_run_and_the_preview():
    page = ("<!doctype html><head><LINK rel=preconnect href=http://x.example><link\nrel=dns-prefetch href=//y.example>"
            "<base href=http://z.example/><meta http-equiv='x-dns-prefetch-control' content='on'>"
            "<meta name=viewport content='width=device-width'></head><body><p>link</p><linked></linked>"
            "<script>const s = '<link rel=preconnect href=//w.example>';</script></body>")
    for out in (htmlapp.run_page(page).decode(), htmlapp.defused(page)):
        assert not re.search(r"<link[\s/>]", out, re.IGNORECASE) and "<base" not in out and "http-equiv" not in out
        assert "<askdb-blocked-link rel=preconnect" in out and "<askdb-blocked-link\nrel=dns-prefetch" in out
        assert "<askdb-blocked-base href" in out and "<linked></linked>" in out and "name=viewport" in out
    # a split answer's CSS is put inline before the renaming: its style survives
    assert "<style>" in htmlapp.run_page(htmlapp.source(f"```html\n{SPLIT}\n```\n```css\np{{}}\n```\n", 0)).decode()


def test_the_boot_script_keeps_a_script_from_making_links_or_frames():
    boot = htmlapp.BOOT
    for needed in ('"link,base,iframe,frame,frameset,object,embed,portal,fencedframe"', "createElement", "createElementNS",
                   '"innerHTML"', '"outerHTML"', '"insertAdjacentHTML"', '"write"', '"createContextualFragment"',
                   '"parseFromString"', '"setHTMLUnsafe"', '"execCommand"', "appendChild insertBefore replaceChild",
                   "HTMLLinkElement.prototype", '"setAttribute"', '"contentWindow"', "MutationObserver",
                   "CustomElementRegistry", "askdb-blocked-"):
        assert needed in boot, needed
    assert boot.index("askdb-blocked-") > boot.index('"tick"') and "configurable=false" in boot


def test_a_sensitive_column_goes_in_hidden_whole():
    entry = {"question": "q", "result": {"columns": ["이름", "password", "주민번호"], "rows": [["a", "x1y2z3", "123"]]},
             "chart": {"type": "bar", "x": ["a"], "series": [{"name": "password", "values": ["x1y2z3"]}]}}
    data = htmlapp.data_of(entry)
    assert data["rows"] == [["a", htmlapp.HIDDEN, htmlapp.HIDDEN]] and "chart" not in data


def test_the_run_response_names_no_link_header(synced, app_entry):  # noqa: F811
    page = synced.get(f"{app_entry}/0/run", headers=FRAME)
    assert "link" not in {name.lower() for name in page.headers}
