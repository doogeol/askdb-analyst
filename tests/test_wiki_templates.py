"""Note templates (design wiki more §2)."""
import contextlib
import datetime as dt

import pytest
from starlette.testclient import TestClient

from askdb import md, web, wiki, wiki_fs, wiki_templates
from askdb.config import Project

PORT, TOKEN = 8765, "tok"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/wiki"


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return project


def refused(code, function, *args):
    with pytest.raises(wiki.WikiError) as caught:
        function(*args)
    assert caught.value.code == code


def text_of(project, rel):
    return (project.wiki / rel).read_text(encoding="utf-8")


def test_built_ins_parse_and_fill_once(project):
    assert [t["name"] for t in wiki_templates.listing(project)] == ["회의록", "장애 보고", "업무 인수인계", "단일 기능 상세 명세서"]
    for given in wiki_templates.BUILTINS:
        assert md.blocks(wiki_templates.fill(given["body"], "제목", "홍길동"))
    now = dt.datetime(2026, 12, 13, 14, 5)
    # a placeholder that arrives inside a value is not filled again; an unknown one stays
    assert wiki_templates.fill("{{제목}} {{시각}} {{누구}}", "{{날짜}}", now=now) == "{{날짜}} 14:05 {{누구}}"


def test_a_note_from_a_template(project):
    rel = wiki_fs.new_note(project, "", "장애 보고 {{날짜}}", template="incident")
    today = dt.date.today().isoformat()
    text = text_of(project, rel)
    assert rel == f"노트/장애_보고_{today}.md"
    assert f"# 장애 보고 {today}" in text and "## 시간순 기록" in text and "review_days: 30" in text
    assert wiki.read_page(rel, project.wiki / rel).review_days == 30
    refused("not_found", wiki_fs.new_note, project, "", "x", None, "../x")


def test_from_a_note_and_the_picture_links(project):
    rel = wiki_fs.new_note(project, "", "원본")
    path = project.wiki / rel
    path.write_text(f"---\ntitle: 원본\nstatus: reviewed\n---\n# 원본\n\n{wiki.START}\n본문 {{{{날짜}}}}\n{wiki.END}\n"
                    "![그림](../assets/a.png)\n", encoding="utf-8")
    ident = wiki_templates.from_note(project, "내 것", rel)
    body = wiki_templates.read(project, ident)["body"]
    assert body == "본문 {{날짜}}\n![그림](assets/a.png)\n"
    wiki_fs.new_folder(project, "", "가")
    wiki_fs.new_folder(project, "가", "나")
    made = text_of(project, wiki_fs.new_note(project, "가/나", "깊은", template=ident))
    assert "![그림](../../assets/a.png)" in made and "status: draft" in made


def test_a_template_never_holds_a_secret(project):
    # the editor shows a note's secret masked; its template was served and listed with the secret in clear
    secret = "sk-abcdefghij0123456789abcdefghij"
    rel = wiki_fs.new_note(project, "", "키")
    (project.wiki / rel).write_text(f"---\ntitle: 키\n---\n# 키\n\nkey = {secret}\n", encoding="utf-8")
    ident = wiki_templates.from_note(project, "키 템플릿", rel)
    typed = wiki_templates.create(project, "직접", f"token {secret}\n")
    for one in (ident, typed):
        assert secret not in wiki_templates.read(project, one)["body"]
        assert secret not in (wiki_templates.folder_of(project) / f"{one}.md").read_text(encoding="utf-8")
    assert all(secret not in t["preview"] for t in wiki_templates.listing(project))


def test_change_delete_and_limits(project, monkeypatch):
    refused("builtin", wiki_templates.delete, project, "meeting")
    refused("builtin", wiki_templates.update, project, "meeting", "n", "b")
    refused("not_found", wiki_templates.delete, project, "t0000000000")
    refused("bad_name", wiki_templates.create, project, "  ", "b")
    monkeypatch.setattr(wiki_templates, "MAX_TEMPLATES", 1)
    ident = wiki_templates.create(project, "하나", "글", "제목 {{날짜}}", "노트")
    refused("full", wiki_templates.create, project, "둘", "글")
    wiki_templates.update(project, ident, "고침", "새 글")
    assert wiki_templates.read(project, ident)["body"] == "새 글"
    wiki_templates.delete(project, ident)
    assert len(wiki_templates.listing(project)) == len(wiki_templates.BUILTINS)


def test_routes(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        send = lambda method, path, data=None: c.request(method, API + path, json=data or {}, headers={"Origin": BASE})
        made = send("POST", "/templates", {"name": "큰 것", "body": "가" * 60_000})
        assert made.status_code == 201
        ident = made.json()["id"]
        assert c.get(f"{API}/templates/{ident}").json()["body"].startswith("가")
        assert send("PUT", f"/templates/{ident}", {"name": "작은 것", "body": "b"}).status_code == 200
        assert send("DELETE", "/templates/meeting").status_code == 403
        note = send("POST", "/tree/note", {"folder": "", "title": "첫 회의", "template": "meeting"}).json()["path"]
        assert "## 참석자" in text_of(project, note)
        assert send("POST", "/templates", {"name": "노트에서", "from": note}).status_code == 201
        assert send("DELETE", f"/templates/{ident}").status_code == 200
        names = [t["name"] for t in c.get(API + "/templates").json()["templates"]]
        assert names[-1] == "노트에서" and "작은 것" not in names
