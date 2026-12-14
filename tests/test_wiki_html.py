"""Uploaded HTML documents of the wiki (design wiki html §13). The file is hostile input: what is tested is that
it is kept like an asset, served only as an inert page, and never lost or gained behind the person's back."""
from __future__ import annotations

import os
import re
import threading
from html.parser import HTMLParser

import pytest

from askdb import backup, move, web, wiki, wiki_ai, wiki_assets as assets, wiki_fs
from askdb.config import Project
from tests.test_wiki_assets import API, BASE, OCTETS, age, client, listing, png, project  # noqa: F401

PAGE = b"<!doctype html><html><body><h1>report</h1></body></html>"
SOFT = "­"
HOSTILE = """<meta http-equiv="refresh" content="0;url=http://t/m"><base href="http://t/">
<LINK rel=dns-prefetch href=//t><link/rel=preconnect href="http://t"><link
rel=prefetch href=http://t>
<a href="http://t/a">a</a><a HREF = http://t/b>b</a><a title="x"href='//t/c'>c</a><a/href=/api/status>d</a>
<a href="&#x68;ttp://t/e">e</a><a href="javascript:x()">f</a><a href="data:text/html,x">g</a><a href=rel.html>h</a>
<a ping="http://t/p" href="#here">i</a><area href="http://t/area">
<svg><a xlink:href="http://t/s"><text>s</text></a><a><set attributeName="href" to="http://t/set"/></a>
<image href="http://t/img"/><use href="http://t/u.svg#a"/></svg><math><mi href="http://t/math">m</mi></math>
<img src="http://t/i" srcset="http://t/2x 2x"><video poster=http://t/po src=v.mp4></video><body background="//t/bg">
<iframe srcdoc="&lt;link rel=preconnect href=http://t&gt;"></iframe><iframe src="data:text/html,x"></iframe>
<object data="http://t/o"></object><form action="http://t/f"><button formaction=http://t/fa>go</button></form>
"""


class Attributes(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.found = [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.found += [(name, (value or "").strip()) for name, value in attrs]


def read(text: str) -> Attributes:
    parser = Attributes()
    parser.feed(text)
    parser.close()
    return parser


# --- encodings ----------------------------------------------------------------------------------

@pytest.mark.parametrize("data,words,encoding", [
    ("<p>한글</p>".encode("utf-8"), "<p>한글</p>", "UTF-8"),
    ("<p>한글</p>".encode("utf-8-sig"), "<p>한글</p>", "UTF-8"),
    ("<p>한글</p>".encode("utf-16"), "<p>한글</p>", "UTF-16"),
    ('<meta charset="euc-kr"><p>한글</p>'.encode("euc-kr"), '<meta charset="euc-kr"><p>한글</p>', "EUC-KR(CP949)"),
    ("<p>똠방각하</p>".encode("cp949"), "<p>똠방각하</p>", "EUC-KR(CP949)"),
    ('<meta charset=utf-8><p>한글</p>'.encode("cp949"), '<meta charset=utf-8><p>한글</p>', "EUC-KR(CP949)"),
    (b'<meta charset=windows-1252><p>caf\xe9</p>', '<meta charset=windows-1252><p>café</p>', "Windows-1252"),
])
def test_decoding(data, words, encoding):
    assert assets.decode_doc(data) == (words, encoding, None)


def test_undecodable_bytes_are_kept_with_a_note():
    text, encoding, note = assets.decode_doc(b"<p>\xff\xff\x80\xff</p>")
    assert encoding == "UTF-8" and note == assets.BROKEN_TEXT and "�" in text


# --- the store ------------------------------------------------------------------------------------

def test_the_same_document_is_stored_once_as_utf8(project):
    first = assets.store_doc(project, '<meta charset=euc-kr><p>한글</p>'.encode("cp949"))
    again = assets.store_doc(project, '<meta charset=euc-kr><p>한글</p>'.encode("utf-8"))
    assert first["name"] == again["name"] and assets.DOC.fullmatch(first["name"])
    assert listing(project) == [first["name"]]
    assert (project.wiki / "assets" / first["name"]).read_bytes() == '<meta charset=euc-kr><p>한글</p>'.encode()


@pytest.mark.parametrize("data", [
    b"", b"just words", b"<p>a\x00b</p>", png(), b"PK\x03\x04<p>zip</p>", b"%PDF-1.4 <p>",
    b"MIME-Version: 1.0\r\nContent-Type: multipart/related\r\n\r\n<p>x</p>",
])
def test_what_is_not_a_web_page_is_refused(project, data):
    with pytest.raises(assets.AssetError) as refused:
        assets.store_doc(project, data)
    assert (refused.value.status, refused.value.code) == (415, "not_html")
    assert not (project.wiki / "assets").exists()


def test_size_and_shared_quota(project, monkeypatch):
    monkeypatch.setattr(assets, "MAX_DOC", 100)
    with pytest.raises(assets.AssetError) as large:
        assets.store_doc(project, b"<p>" + b"a" * 100)
    assert large.value.status == 413
    assets.store(project, png())
    monkeypatch.setattr(assets, "MAX_FILES", 1)
    with pytest.raises(assets.AssetError) as full:
        assets.store_doc(project, b"<p>x</p>")
    assert full.value.code == "full"


def test_outside_references_are_counted(project):
    made = assets.store_doc(project, b'<img src="a.png"><img src=data:x><video poster=b></video>'
                                     b'<link rel="stylesheet" href="s.css"><a href="#x">x</a>')
    assert made["outside"] == 3
    many = assets.store_doc(project, b"<link " * 20000 + b"<p>")   # a bounded scan: no quadratic walk
    assert many["outside"] == 0


def test_only_a_listed_name_is_read(project, tmp_path):
    name = assets.store_doc(project, PAGE)["name"]
    for wrong in ("../project.yaml", "0" * 20 + ".html", name.upper(), name[:-5] + ".png"):
        with pytest.raises(wiki.NotFound):
            assets.opened_doc(project, wrong)
    with pytest.raises(wiki.NotFound):
        assets.opened(project, name)   # not a picture
    secret = tmp_path / "secret.html"
    secret.write_text("<p>secret</p>")
    linked = "1" * 20 + ".html"
    try:
        os.symlink(secret, project.wiki / "assets" / linked)
    except OSError:
        return
    with pytest.raises(wiki.NotFound):
        assets.opened_doc(project, linked)


# --- what is served ---------------------------------------------------------------------------------

def test_nothing_left_in_the_page_names_an_address_or_loads_one():
    page = assets.doc_page(HOSTILE.encode()).decode()
    assert not re.search(r"(?i)<(link|meta|base)[\s/>]", page)
    parsed = read(page)
    for name, value in parsed.found:
        if name in ("href", "xlink:href"):
            assert value.startswith(("#", "data:image/")), (name, value)
        if name in ("src", "poster", "background", "data"):
            assert value.startswith("data:"), (name, value)
        assert name not in ("srcset", "srcdoc", "attributename", "ping", "action", "formaction"), (name, value)


@pytest.mark.parametrize("tag", [
    '<a href="　#x">', '<a href=" #x">', '<a href=　"#x">', '<a href=" data:image/png;base64,AA==">',
    '<img src="　data:image/png;base64,AA==">', '<a href　=　"#x">',
])
def test_white_space_a_browser_keeps_does_not_keep_an_address(tag):
    # U+3000 or U+00A0 before `#` makes a path the frame can be sent to (found in WebKit and Chrome by keyboard)
    assert SOFT in assets.defuse(tag)
    assert assets.defuse('<a href=" \t\n#x">') == '<a href=" \t\n#x">'   # what a browser does drop is still kept


def test_a_long_run_of_spaces_is_served_quickly():
    # the two runs of `\s*["']?\s*` were tried at every split: 100 000 spaces took 20 s, a 1 MB file half an hour
    import time
    started = time.monotonic()
    for page in ("<p src=" + " " * 300_000 + "#>", '<p src="' + " " * 300_000 + "#>", "<a href=" + " " * 300_000 + "x>"):
        assert SOFT in assets.doc_page(page.encode()).decode()
    assert time.monotonic() - started < 5


def test_what_needs_no_change_is_not_changed():
    kept = ('<p>href and src are words, &lt;link and <linker></linker></p><a href="#top">t</a>'
            '<a href=\'#x\'>x</a><img src="data:image/png;base64,AA=="><svg><use xlink:href="#i"/>'
            '<image href="data:image/png;base64,AA=="/></svg><div data-src="http://t" data-href="http://t"></div>')
    assert assets.defuse(kept) == kept
    assert assets.defuse("<pre>href=x</pre>").replace(SOFT, "") == "<pre>href=x</pre>"   # shown the same
    assert "\x00" not in assets.defuse("<a\x00href=x>")


def test_the_page_has_a_doctype_and_the_link_style():
    assert assets.doc_page(b"<p>x</p>").startswith(b"<!doctype html><p>x</p><style>")
    assert assets.doc_page("﻿<html><p>x</p>".encode()).startswith(b"<html>")
    assert assets.doc_page(b"<p>x</p><textarea>").endswith(assets.TRAILER.encode())
    assert assets.doc_page(b"\xff\xfe<p>").count(b"\xff\xfe") == 0   # a tampered file cannot switch the encoding


# --- the routes ---------------------------------------------------------------------------------------

def put(c, data, headers=None):
    return c.post(API + "/html", content=data, headers=headers or OCTETS)


def test_upload_route(project):
    with client(project) as c:
        assert put(c, PAGE, {"Origin": BASE, "Content-Type": "text/html"}).status_code == 415
        assert put(c, PAGE, {"Content-Type": "application/octet-stream"}).status_code == 403
        assert put(c, b"x" * (assets.MAX_DOC + 2)).status_code == 413
        assert put(c, png()).json()["code"] == "not_html"
        reply = put(c, PAGE)
        assert reply.status_code == 201
        assert reply.json() == {"name": reply.json()["name"], "bytes": len(PAGE), "encoding": "UTF-8",
                                "note": None, "outside": 0}
        # the picture route takes no document
        assert c.post(API + "/assets", content=PAGE, headers=OCTETS).json()["code"] == "not_image"


def test_the_document_is_served_inert(project):
    with client(project) as c:
        name = put(c, HOSTILE.encode()).json()["name"]
        reply = c.get(f"{API}/assets/{name}")
        assert reply.status_code == 200 and reply.content == assets.doc_page(HOSTILE.encode())
        expected = {
            "content-type": "text/html; charset=utf-8",
            "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                                       "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox",
            "x-frame-options": "SAMEORIGIN", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
            "x-dns-prefetch-control": "off", "cross-origin-resource-policy": "same-origin",
            "content-disposition": "inline", "cache-control": "no-store"}
        for key, value in expected.items():
            assert reply.headers.get_list(key) == [value], key
        policy = reply.headers["content-security-policy"]
        assert "script-src" not in policy and "connect-src" not in policy and "allow-" not in policy
        missing = c.get(f"{API}/assets/{'0' * 20}.html")
        assert missing.status_code == 404 and missing.headers["x-frame-options"] == "DENY"


def test_who_may_ask_for_the_document(project):
    with client(project) as c:
        name = put(c, PAGE).json()["name"]
        url = f"{API}/assets/{name}"
        assert c.get(url, headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-origin"}).status_code == 200
        for dest in ("document", "empty", "object", "embed", "frame"):
            reply = c.get(url, headers={"Sec-Fetch-Dest": dest})
            assert (reply.status_code, reply.json()["code"]) == (403, "frame_only"), dest
        for site in ("cross-site", "same-site", "none"):   # what the framed page itself would send, too
            assert c.get(url, headers={"Sec-Fetch-Site": site}).status_code == 403
        c.cookies.clear()
        assert c.get(url).status_code == 401
        assert c.get(url + "/file").status_code == 401


def test_the_download_is_a_file_never_a_page(project):
    with client(project) as c:
        name = put(c, HOSTILE.encode()).json()["name"]
        reply = c.get(f"{API}/assets/{name}/file")
        assert reply.status_code == 200 and reply.content == HOSTILE.encode()   # as stored, for the person
        assert reply.headers["content-type"] == "application/octet-stream"
        assert reply.headers["content-disposition"] == "attachment"
        assert reply.headers.get_list("content-security-policy") == ["default-src 'none'; sandbox"]
        assert reply.headers["x-content-type-options"] == "nosniff"
        assert c.get(f"{API}/assets/{'0' * 20}.html/file").status_code == 404


def test_the_apps_own_policy_is_unchanged(project):
    assert web.HEADERS["Content-Security-Policy"] == (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
        "connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    with client(project) as c:
        for path in ("/", API, "/static/wikiview.js"):
            reply = c.get(path)
            assert reply.headers["x-frame-options"] == "DENY"
            assert reply.headers["content-security-policy"] == web.HEADERS["Content-Security-Policy"]


# --- notes, trash, sweep ----------------------------------------------------------------------------------

def test_a_note_that_shows_a_document(project):
    name = assets.store_doc(project, PAGE)["name"]
    with client(project) as c:
        post = lambda body: c.post(API + "/tree/note", json=body, headers={"Origin": BASE})
        made = post({"folder": "", "title": "월간 [보고]|안", "html": name})
        assert made.status_code == 201
        text = (project.wiki / made.json()["path"]).read_text(encoding="utf-8")
        assert text.endswith(f"# 월간 [보고]|안\n\n![월간 보고 안](../assets/{name})\n")
        assert post({"folder": "", "title": "x", "html": "0" * 20 + ".html"}).status_code == 404
        picture = assets.store(project, png())["name"]
        assert post({"folder": "", "title": "x", "html": picture}).status_code == 404
        assert post({"folder": "", "title": "plain"}).status_code == 201
        flags = {p["title"]: p["html"] for p in c.get(API).json()["pages"]}
        assert flags["월간 [보고]|안"] is True and flags["plain"] is False


def test_the_sweep_keeps_what_is_named_and_restores_what_it_took(project):
    used, lost, trashed, drafted = (assets.store_doc(project, b"<p>%d</p>" % n)["name"] for n in range(4))
    keeper = wiki_fs.new_note(project, "", "보는 노트", used)
    gone = wiki_fs.new_note(project, "", "지운 노트", trashed)
    plain = wiki_fs.new_note(project, "", "메모")
    wiki_fs.draft_put(project, plain, "x" * 8, f"![a](../assets/{drafted})")
    wiki_fs.delete(project, gone, "page", wiki.sha((project.wiki / gone).read_bytes()))
    age(project)
    fresh = assets.store_doc(project, b"<p>new</p>")["name"]
    assert assets.unused(project) == [lost]
    assert fresh not in assets.unused(project) and (project.wiki / keeper).is_file()
    swept = wiki_fs.sweep(project)
    assert swept["count"] == 1 and lost not in listing(project)
    titles = {item["id"]: item["title"] for item in wiki_fs.trash(project)["items"]}
    assert titles[swept["id"]] == "쓰지 않는 그림·HTML 1개"
    assert wiki_fs.restore(project, swept["id"]) == "assets"
    assert listing(project) == sorted([used, lost, trashed, drafted, fresh])


def test_delete_and_restore_of_the_note_keep_the_file(project):
    name = assets.store_doc(project, PAGE)["name"]
    note = wiki_fs.new_note(project, "", "문서", name)
    item = wiki_fs.delete(project, note, "page", wiki.sha((project.wiki / note).read_bytes()))
    age(project)
    wiki_fs.sweep(project)
    assert listing(project) == [name]
    assert wiki_fs.restore(project, item) == note
    assert f"../assets/{name}" in (project.wiki / note).read_text(encoding="utf-8")


def test_moving_the_note_rewrites_the_path(project):
    name = assets.store_doc(project, PAGE)["name"]
    note = wiki_fs.new_note(project, "", "문서", name)
    outer = wiki_fs.new_folder(project, "", "가")
    deep = wiki_fs.new_folder(project, outer, "나")
    sha = wiki.sha((project.wiki / note).read_bytes())
    moved = wiki_fs.move(project, note, "page", deep, sha)["path"]
    assert f"](../../assets/{name})" in (project.wiki / moved).read_text(encoding="utf-8")


def test_a_document_is_never_one_of_the_pictures_to_erase(project):
    old, new = assets.store_doc(project, b"<p>1</p>")["name"], assets.store_doc(project, b"<p>2</p>")["name"]
    picture = assets.store(project, png())["name"]
    note = wiki_fs.new_note(project, "", "문서", new)
    for name, by in ((old, new), (old, picture), (picture, new)):
        with pytest.raises(wiki.NotFound):
            assets.retire(project, name, by, note)
        with pytest.raises(wiki.NotFound):
            wiki_fs.swap_picture(project, name, by, note)
    with pytest.raises(wiki.NotFound):
        assets.uses(project, old)
    assert assets.retired(project) == [] and sorted(listing(project)) == sorted([old, new, picture])


# --- the model --------------------------------------------------------------------------------------------

def test_a_model_cannot_add_a_document(project):
    name, other = "a" * 20 + ".html", "b" * 20 + ".html"
    assert wiki.clean(f"앞 ![보고](../assets/{name}) 뒤") == "앞 보고 뒤"
    for reply in (f"![x](../assets/{name})", f"![x](<../assets/{name}>)", f"[x](../assets/{name})",
                  f"`![x](../assets/{name})`", f"```\n![x](../assets/{name})\n```", f"![x][r]\n\n[r]: ../assets/{name}",
                  f"![x](../assets/{'a' * 20}\\.html)", f"![[{name}]]"):
        out, _ = wiki_ai.clean_body(reply, "", "")
        assert not re.search(r"[0-9a-f]{20}\\?\.html", out), (reply, out)
    was = f"![있던](../assets/{name})"
    out, _ = wiki_ai.clean_body(f"{was}\n\n![new](../assets/{other})", was, "")
    assert name in out and other not in out


# --- backup and move ---------------------------------------------------------------------------------------

def test_a_document_survives_backup_restore_and_export(project, tmp_path):
    name = assets.store_doc(project, PAGE)["name"]
    note = wiki_fs.new_note(project, "", "문서", name)
    path = backup.create(project, "manual", False)
    backup.restore(tmp_path / "ws", path.name, "copy")
    copy = Project(tmp_path / "ws" / "copy")
    assert assets.opened_doc(copy, name) == PAGE and (copy.wiki / note).is_file()


def test_a_data_folder_move_keeps_the_document(tmp_path):
    source, target = tmp_path / "src", tmp_path / "dst"
    made = Project(source / "shop")
    made.init()
    name = assets.store_doc(made, PAGE)["name"]
    state = move.new_state()
    move.run(source, target, False, state, threading.Event())
    assert assets.opened_doc(Project(target / "shop"), name) == PAGE
