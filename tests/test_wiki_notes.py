"""Comments and change requests (design wiki more §5)."""
import datetime as dt

import pytest
from starlette.testclient import TestClient

from askdb import web, wiki, wiki_fs, wiki_history, wiki_notes
from askdb.config import Project

SECRET = "sk-abcdefghij0123456789abcdefghij"


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return project


def note(project, name, body):
    rel = wiki_fs.new_note(project, "", name)
    wiki.write_file(project.wiki / rel, f"---\ntitle: {name}\nstatus: draft\n---\n{body}")
    return rel


def refused(code, function, *args, **kwargs):
    with pytest.raises(wiki.WikiError) as caught:
        function(*args, **kwargs)
    assert caught.value.code == code


def test_a_comment_stays_with_its_words(project):
    rel = note(project, "a", "# a\n\n첫 줄\n\n매출은 **결제 금액** 에서 환불을 뺍니다.\n")
    ident = wiki_notes.add(project, rel, "정의 확인", {"quote": "결제 금액 에서", "before": "매출은", "line": 5}, "김")
    wiki_notes.add(project, rel, "확인했습니다", reply_to=ident)
    wiki_notes.add(project, rel, "노트 전체에 대한 말")
    found = wiki_notes.comments(project, rel)
    assert [(c["at"], c["lost"]) for c in found] == [(None, False), (5, False)]
    assert found[1]["replies"][0]["body"] == "확인했습니다" and found[1]["author"] == {"name": "김", "id": None}
    path = project.wiki / rel
    path.write_text(path.read_text(encoding="utf-8").replace("첫 줄", "첫 줄\n\n새 줄"), encoding="utf-8")
    assert wiki_notes.comments(project, rel)[1]["at"] == 7
    path.write_text(path.read_text(encoding="utf-8").replace("결제 금액", "주문 금액"), encoding="utf-8")
    first = wiki_notes.comments(project, rel)[0]
    assert first["lost"] and first["body"] == "정의 확인"   # listed first, never dropped


def test_edit_done_delete_limits_and_secrets(project, monkeypatch):
    rel = note(project, "a", "본문\n")
    ident = wiki_notes.add(project, rel, f"키 {SECRET}")
    assert SECRET not in wiki_notes.comments(project, rel)[0]["body"]
    wiki_notes.change(project, rel, ident, body="고침", status="done")
    item = wiki_notes.comments(project, rel)[0]
    assert (item["body"], item["status"], bool(item["edited"])) == ("고침", "done", True)
    refused("bad_request", wiki_notes.change, project, rel, ident, status="x")
    refused("bad_request", wiki_notes.add, project, rel, "  ")
    refused("bad_request", wiki_notes.add, project, rel, "가" * 4001)
    refused("not_found", wiki_notes.add, project, rel, "x", reply_to="000000000000")
    refused("not_found", wiki_notes.add, project, "../x.md", "x")
    monkeypatch.setattr(wiki_notes, "MAX_COMMENTS", 1)
    refused("full", wiki_notes.add, project, rel, "둘")
    wiki_notes.delete(project, rel, ident)
    assert wiki_notes.comments(project, rel) == [] and not wiki_notes.path_of(project, rel).exists()


def test_comments_follow_rename_trash_and_restore(project):
    rel = note(project, "a", "본문\n")
    wiki_notes.add(project, rel, "남는 말")
    sha = lambda r: wiki.sha((project.wiki / r).read_bytes())
    moved = wiki_fs.rename(project, rel, "page", "b", sha=sha(rel))["path"]
    assert [c["body"] for c in wiki_notes.comments(project, moved)] == ["남는 말"] and not wiki_notes.load(project, rel)
    item = wiki_fs.delete(project, moved, "page", sha(moved))
    assert not wiki_notes.load(project, moved)
    assert wiki_notes.comments(project, note(project, "b", "새 노트\n")) == []   # a new note of the name has none
    back = wiki_fs.restore(project, item)
    assert back != moved and [c["body"] for c in wiki_notes.comments(project, back)] == ["남는 말"]


def test_the_routes(project, tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    rel = note(project, "a", "본문 글\n")
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        url = f"/api/projects/shop/wiki/comments/{rel}"
        send = lambda method, path, data=None: c.request(method, path, json=data or {},
                                                         headers={"Origin": "http://127.0.0.1:8765"})
        made = send("POST", url, {"body": "말", "anchor": {"quote": "본문"}, "author": "박"})
        assert made.status_code == 201
        ident = made.json()["id"]
        assert send("PUT", f"{url}/{ident}", {"status": "done"}).status_code == 200
        item = c.get(url).json()["items"][0]
        assert (item["status"], item["at"], item["author"]["name"]) == ("done", 1, "박")
        assert send("DELETE", f"{url}/{ident}").status_code == 200 and c.get(url).json()["items"] == []


# --- change requests ----------------------------------------------------------------------------

BASE_BODY = "# a\n\n하나\n\n둘\n\n셋\n"


def body_of(project, rel):
    return wiki.held_body(wiki.read_page(rel, project.wiki / rel))


def sha_of(project, rel):
    return wiki.sha((project.wiki / rel).read_bytes())


def test_a_request_is_a_diff_that_is_taken_whole_or_in_parts(project):
    rel = note(project, "a", BASE_BODY)
    returned = "---\nstatus: reviewed\nowner: 남\n---\n" + BASE_BODY.replace("하나", "첫째").replace("셋", "셋째")
    ident = wiki_notes.request_add(project, rel, returned, note="메일로 받음", name="김")
    view = wiki_notes.request_view(project, ident)
    assert not view["changed"] and [(h["old"], h["new"], h["applies"]) for h in view["hunks"]] == [
        (["하나"], ["첫째"], True), (["셋"], ["셋째"], True)]
    assert wiki_notes.request_accept(project, ident, view["sha"], [1]) == "partly"
    assert body_of(project, rel) == BASE_BODY.replace("셋", "셋째")
    text = (project.wiki / rel).read_text()
    assert "status: draft" in text and "owner" not in text
    assert [v["why"] for v in wiki_history.listing(project, rel)] == ["request"]
    refused("closed", wiki_notes.request_accept, project, ident, sha_of(project, rel))
    assert wiki_notes.requests(project)[0]["status"] == "partly"


def test_parts_that_changed_since_cannot_be_taken(project):
    rel = note(project, "a", BASE_BODY)
    ident = wiki_notes.request_add(project, rel, BASE_BODY.replace("하나", "첫째").replace("셋", "셋째"))
    old = sha_of(project, rel)
    path = project.wiki / rel
    path.write_text(path.read_text(encoding="utf-8").replace("하나", "1").replace("둘", "둘\n\n사이"), encoding="utf-8")
    view = wiki_notes.request_view(project, ident)
    assert view["changed"] and [h["applies"] for h in view["hunks"]] == [False, True]
    with pytest.raises(wiki.Conflict):
        wiki_notes.request_accept(project, ident, old)
    assert wiki_notes.request_accept(project, ident, view["sha"]) == "partly"
    assert body_of(project, rel) == "# a\n\n1\n\n둘\n\n사이\n\n셋째\n"


def test_a_quote_of_a_common_word_is_placed_in_time():
    # every place was looked up line by line from the end: 0.26 s a comment, 500 comments a note
    import time
    text = wiki_notes.Text("\n".join("가나다 의 라마" for _ in range(8000)))
    start = time.monotonic()
    for _ in range(100):
        assert wiki_notes.locate(text, {"quote": "의", "before": "", "after": "", "line": 1500}) == 1500
    assert time.monotonic() - start < 2
    assert [wiki_notes.Text("a\n\n# b\nc **d**\n").line(i) for i in (0, 2, 4, 6)] == [1, 3, 4, 4]


def test_a_long_note_with_many_changes_is_compared_in_time():
    # autojunk=False took 45 s for 5,000 lines with blank lines between them and 500 changes
    import time
    base = "\n".join("" if i % 2 else f"줄 {i}" for i in range(5000)) + "\n"
    body = "\n".join("" if i % 2 else f"줄 {i}" + ("!" if i % 10 == 0 else "") for i in range(5000)) + "\n"
    start = time.monotonic()
    found = wiki_notes.hunks(base, body, base)
    assert time.monotonic() - start < 3
    assert len(found) == 500 and all(h["at"] is not None and h["new"] == [h["old"][0] + "!"] for h in found)


def test_the_block_markers_stay_and_refusals(project, monkeypatch):
    rel = note(project, "a", f"{wiki.START}\n하나\n{wiki.END}\n메모\n")
    returned = "하나!\n메모\n"
    ident = wiki_notes.request_add(project, rel, returned)
    wiki_notes.request_accept(project, ident, sha_of(project, rel))
    assert body_of(project, rel) == f"{wiki.START}\n하나!\n{wiki.END}\n메모\n"
    refused("bad_request", wiki_notes.request_add, project, rel, "하나!\n메모\n")   # nothing differs
    refused("bad_request", wiki_notes.request_add, project, rel, "---\na: 1\n---\n")
    monkeypatch.setattr(wiki_notes, "MAX_OPEN", 1)
    one = wiki_notes.request_add(project, rel, "둘\n")
    refused("full", wiki_notes.request_add, project, rel, "셋\n")
    wiki_notes.request_reject(project, one)
    later = dt.date.today() + dt.timedelta(days=91)
    assert wiki_notes.requests(project, later) == []


def test_request_routes(project):
    rel = note(project, "a", BASE_BODY)
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        url = "/api/projects/shop/wiki/requests"
        send = lambda path, data: c.post(path, json=data, headers={"Origin": "http://127.0.0.1:8765"})
        made = send(url, {"path": rel, "body": BASE_BODY + "넷\n", "note": "추가"})
        assert made.status_code == 201
        ident = made.json()["id"]
        assert c.get(url).json()["requests"][0]["id"] == ident
        shown = c.get(f"{url}/{ident}").json()
        assert send(f"{url}/{ident}", {"action": "accept", "sha": "0" * 64}).status_code == 409
        assert send(f"{url}/{ident}", {"action": "accept", "sha": shown["sha"]}).json() == {"status": "accepted"}
        assert body_of(project, rel).endswith("넷\n")
