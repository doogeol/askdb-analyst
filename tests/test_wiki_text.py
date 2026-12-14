"""Words of the documents and pictures a note shows (design wiki more §1)."""
import time

import duckdb
import pytest

from askdb import wiki, wiki_assets, wiki_fs, wiki_links, wiki_text
from askdb.config import Project

SECRET = "sk-abcdefghij0123456789abcdefghij"


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "p")
    project.init()
    return project


def document(project, body="<p>환불은 <b>14일</b> 안에</p>", title="안내"):
    name = wiki_assets.store_doc(project, f"<html><head><title>x</title></head><body>{body}</body></html>".encode())["name"]
    return name, wiki_fs.new_note(project, "", title, name)


def test_html_text_reads_words_only():
    text = wiki_text.html_text(("<html><head><style>.a{}</style></head><body><script>var no=1</script><h1>제목</h1>"
                                "<img alt='흐름도'><table><tr><td>가</td><td>나</td></tr></table>"
                                "<svg><text>그림안</text></svg><p>끝</div></p>").encode())
    assert text.split("\n") == ["제목", "흐름도", "가 나", "끝"]
    # broken and hostile markup is read in a moment (the standard library's parser takes minutes on these)
    start = time.monotonic()
    for hostile in (b"<div " * 400_000, b"<!--" * 400_000, b"<a href='" * 200_000, b"<script>" * 200_000,
                    b"< " * 800_000, b"<p alt=" * 200_000,
                    b"<svg>" * 200_000 + b"</svg>" * 200_000):   # the list of open skipped tags was quadratic
        wiki_text.html_text(hostile)
    assert time.monotonic() - start < 10
    assert wiki_text.html_text("<p>a &amp; b < c</p>".encode()) == "a & b < c"



def test_side_file_is_masked_capped_and_leaves_with_the_asset(project):
    name, _ = document(project, f"<p>key {SECRET}</p>" + "<p>가</p>" * 5)
    record = wiki_text.extract_html(project, name)
    assert SECRET not in record["text"] and record["state"] == "ok" and record["kind"] == "html"
    assert len(wiki_text.write(project, name, "html", "가" * 300_000)["text"]) == wiki_text.MAX_CHARS
    (project.wiki / "assets" / name).unlink()
    wiki_text.sweep(project)
    assert not wiki_text.side(project, name).exists()


def test_search_finds_the_words_and_says_where(project):
    name, rel = document(project)
    hit = wiki_links.search(project, "14일")["results"]
    assert [(r["path"], r["where"], r["asset"]) for r in hit] == [(rel, "html", name)]
    assert hit[0]["line"] >= 1 and "14일" in hit[0]["excerpt"]
    other = wiki_fs.new_note(project, "", "본문")
    (project.wiki / other).write_text("---\ntitle: 본문\n---\n14일 규정\n", encoding="utf-8")
    assert [r["where"] for r in wiki_links.search(project, "14일")["results"]] == ["body", "html"]


def test_a_picture_is_found_by_the_words_read_from_it(project):
    name = "0" * 20 + ".png"
    rel = wiki_fs.new_note(project, "", "화면")
    (project.wiki / rel).write_text(f"---\ntitle: 화면\n---\n![오류 창](../assets/{name})\n", encoding="utf-8")
    assert wiki_links.search(project, "접속 거부")["results"] == []
    wiki_text.write(project, name, "fake", "접속 거부 오류")
    assert [r["where"] for r in wiki_links.search(project, "접속 거부")["results"]] == ["image"]
    assert '[첨부 글자: 그림 "오류 창"]' in wiki_text.attached(project, wiki.read_page(rel, project.wiki / rel))


def test_the_warehouse_holds_the_words_and_in_step_follows(project):
    duckdb.connect(str(project.warehouse)).close()
    name, rel = document(project)
    page = wiki.read_page(rel, project.wiki / rel)
    raw, attached = wiki.indexed(project, page)
    assert raw != page.raw and "첨부 글자: HTML 문서" in attached and "14일" in attached
    plain = wiki_fs.new_note(project, "", "그냥")
    assert wiki.indexed(project, wiki.read_page(plain, project.wiki / plain))[0] == (project.wiki / plain).read_bytes()
    con = duckdb.connect()
    for schema in ("docs", "agents"):
        con.execute(f"CREATE SCHEMA {schema}")
    con.execute("CREATE TABLE docs.files (source TEXT, path TEXT, ext TEXT, bytes BIGINT, lines BIGINT, sha256 TEXT, secret BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source TEXT, path TEXT, start_line INT, end_line INT, content TEXT)")
    con.execute("CREATE TABLE agents.wiki_pages (path TEXT, title TEXT, kind TEXT, status TEXT, origin TEXT, stale BOOLEAN, updated TEXT)")
    con.execute("CREATE TABLE agents.wiki_sources (page TEXT, source TEXT, path TEXT, lines TEXT)")
    wiki.load(con, project, 0)
    held = dict(con.execute("SELECT path, sha256 FROM docs.files").fetchall())
    assert held[rel] == wiki.sha(wiki.indexed(project, page)[0])
    assert "14일" in con.execute("SELECT string_agg(content, ' ') FROM docs.chunks WHERE path = ?", [rel]).fetchone()[0]
    wiki_text.write(project, name, "html", "새 글자")
    assert held[rel] != wiki.sha(wiki.indexed(project, page)[0])   # so `in_step` asks for an index
