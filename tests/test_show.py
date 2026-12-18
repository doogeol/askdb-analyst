"""The `show` block (design 0.7b §1, §3.1, §6): the gate and its note, parsing, resolving, guessing,
links, and what a plain question sends (the goldens of test_scope.py, imported, never copied)."""
import asyncio
import contextlib
import re
import time
from pathlib import Path
from types import SimpleNamespace as NS

import duckdb
import pytest
from starlette.testclient import TestClient

from askdb import agent, backends, diffs, koguard, md, schema_digest, show, sources, web, web_show
from askdb.config import Project
from askdb.model import sync
from test_diffs import commit, fixture_git, logged, repository, write  # noqa: F401 (logged is a fixture)
from test_scope import CHOICE, HISTORY, QUESTION, TEXT, TOOL

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop"
READ_ONLY = {"for-each-ref", "log", "diff"}  # what a show may run: never fetch, clone, reset, pull, push


# --- the gate -------------------------------------------------------------------------------------

PASS = [
    ("두 파일 diff 해줘", {"diff"}), ("DIFF 보여줘", {"diff"}), ("main 브랜치랑 dev 비교", {"diff"}),
    ("branch 목록", {"diff"}), ("커밋 차이", {"diff"}), ("a.py 와 b.py 차이 알려줘", {"diff"}),
    ("이 코드 바뀐 부분", {"diff"}), ("변경된 파일 목록", {"diff"}), ("commit 이력", {"diff"}),
    ("사진 열어줘", {"open"}), ("스크린샷 보여줘", {"open"}), ("동영상 재생해줘", {"open"}),
    ("https://wiki.corp.example/p 열어줘", {"open"}), ("링크 띄워줘", {"open"}), ("열어줘 사이트", {"open"}),
    ("open the url", {"open"}), ("diff 하고 사진 보여줘", {"diff", "open"})]
NOT = ["지난달과 이번 달 매출 차이", "지역별 매출 비교해 줘", "그림으로 보여줘", "주소별 주문 수",
       "월별 매출 추이 보여줘", "환불 금액은?", "버전별 사용자 수 비교", "", "differential 분석", "subbranch"]


@pytest.mark.parametrize("question, expected", PASS)
def test_the_gate_passes(question, expected):
    assert show.wanted(question) == expected


@pytest.mark.parametrize("question", NOT)
def test_the_gate_does_not_pass(question):
    assert show.wanted(question) == set()


# --- parse ----------------------------------------------------------------------------------------

def test_parse_lines():
    got = show.parse("""
diff: shop/src/a.py -> shop/src/b.py
git: api-server main -> feature/login
git: my repo  main -> feature/login -- src/order/OrderService.java
FILE: shop/docs/architecture.png
link: https://wiki.corp.example/page

""")
    assert [r.kind for r in got] == ["diff", "git", "git", "file", "link"]
    assert (got[0].left, got[0].right) == ("shop/src/a.py", "shop/src/b.py")
    assert (got[2].left, got[2].right) == ("my repo  main", "feature/login -- src/order/OrderService.java")
    assert got[3].left == "shop/docs/architecture.png" and got[4].left == "https://wiki.corp.example/page"
    assert got[1].line == "git: api-server main -> feature/login"


def test_parse_errors_and_the_limit():
    got = show.parse("play: x\nno colon\ndiff: only-one-side\nfile:\ndiff: a -> ")
    assert [r.kind for r in got] == ["error"] * 5 and all(r.message for r in got)
    nine = show.parse("\n".join(f"link: https://h{n}.example/" for n in range(9)))
    assert [r.kind for r in nine] == ["link"] * 8 + ["error"]
    assert nine[8].message == "한 답에 8개까지 보여 줍니다"
    assert show.parse("") == []


# --- a project with files, a repository and a site ------------------------------------------------

def warehouse(project, *statements):
    con = duckdb.connect(str(project.warehouse))
    try:
        for statement in statements:
            con.execute(statement)
    finally:
        con.close()


MEDIA = ("CREATE SCHEMA IF NOT EXISTS docs", "CREATE TABLE IF NOT EXISTS docs.media("
         "source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT)")


@pytest.fixture
def world(tmp_path):
    """Source `docs` (files), `repo` (git: main, feature/x, a remote-only ref), `wiki` (a site)."""
    data, repo = tmp_path / "data", tmp_path / "repo"
    write(data, {"a.py": "x = 1\nprint(x)\n", "b.py": "x = 2\nprint(x)\n", "pics/cat.png": b"\x89PNG",
                 "x/util.py": "u = 1\n", "y/util.py": "u = 2\n", "notes.md": "# 환불\n\n메모\n"})
    base = repository(repo, {"app.py": "one\n", ".env": "A=1\n", "keep.txt": "k\n"})
    fixture_git(["checkout", "-qb", "feature/x"], repo)
    commit(repo, {"app.py": "two\n", ".env": "A=2\n", "new.txt": "n\n"})
    fixture_git(["checkout", "-q", "main"], repo)
    fixture_git(["update-ref", "refs/remotes/origin/only", fixture_git(["rev-parse", "feature/x"], repo)], repo)
    ws = tmp_path / "ws"
    project = Project(ws / "shop")
    project.init()
    write(tmp_path / "shopdata", {"orders.csv": "order_id,amount\n1,100\n2,250\n"})  # what the fake CLI queries
    project.save({"sources": [{"name": "docs", "type": "folder", "path": str(data)},
                              {"name": "repo", "type": "folder", "path": str(repo)},
                              {"name": "shop", "type": "folder", "path": str(tmp_path / "shopdata")}]})
    sync(project)
    project.save({"sources": [*project.load()["sources"],
                              {"name": "wiki", "type": "site", "url": "https://wiki.corp.example/", "dir": "w"}]})
    warehouse(project, *MEDIA, "DELETE FROM docs.media WHERE source = 'docs'",  # a real sync may have listed it
              "INSERT INTO docs.media VALUES ('docs', 'pics/cat.png', '.png', 4)",
              "CREATE SCHEMA IF NOT EXISTS raw",
              "CREATE TABLE IF NOT EXISTS raw.wiki__pages(url VARCHAR, path VARCHAR)",
              "INSERT INTO raw.wiki__pages VALUES ('https://wiki.corp.example/space/page?id=1', 'p.md')")
    return NS(project=project, repo=repo, base=base, ws=ws, tmp=tmp_path)


def resolved(world, text: str, question: str = "", attached=()):
    return show.resolve(world.project, None, text, question, list(attached))


def one(world, line: str, question: str = "") -> dict:
    [group] = resolved(world, f"```show\n{line}\n```", question)
    [item] = group["items"]
    return item


# --- resolve: two files ---------------------------------------------------------------------------

def test_two_files_equal_the_unified_diff(world):
    item = one(world, "diff: docs/a.py -> docs/b.py")
    a, b = (diffs.file_text(world.project, "docs", n) for n in ("a.py", "b.py"))
    want = diffs.unified(a, b, "docs/a.py", "docs/b.py", 3)
    assert item["kind"] == "diff" and item["by"] == "files" and item["left"] == 0
    [patch] = item["patches"]
    assert patch["text"] == want["text"] and patch["path"] == "b.py" and patch["lang"] == "py"
    assert patch["truncated"] is False
    assert item["sides"] == {"a": {"kind": "file", "source": "docs", "path": "a.py"},
                             "b": {"kind": "file", "source": "docs", "path": "b.py"}}
    assert item["title"] == "docs/a.py ↔ docs/b.py" and len(item["files"]) == 1


def test_files_that_are_not_there(world):
    for line, message in (("diff: docs/a.py -> docs/none.py", "이 파일은 지금 자료에 없습니다"),
                          ("diff: nothing/a.py -> docs/b.py", "자료 이름/경로 형식이어야 합니다: nothing/a.py")):
        item = one(world, line)
        assert item == {"kind": "error", "line": line, "message": message}


# --- resolve: git ---------------------------------------------------------------------------------

def entry(world):
    return next(s for s in world.project.load()["sources"] if s["name"] == "repo")


def test_git_equals_compare_git(world, logged):
    logged.clear()
    item = one(world, "git: repo main -> feature/x")
    want = diffs.compare_git(world.repo, entry(world), "main", "feature/x", None, 3)
    assert item["kind"] == "diff" and item["by"] == "git" and item["files"] == want["files"]
    assert item["title"] == "repo: main → feature/x"
    assert item["sides"]["a"] == {"kind": "git", "source": "repo", "rev": "main"}
    shown = {p["path"]: p for p in item["patches"]}
    assert set(shown) == {"app.py", "new.txt"}  # .env is hidden
    for path, patch in shown.items():
        again = diffs.compare_git(world.repo, entry(world), "main", "feature/x", path, 3)["patch"]
        assert (patch["text"], patch["truncated"], patch["note"]) == (
            again["text"], again["truncated"], again["note"]) and patch["lang"] == Path(path).suffix[1:]
    hidden = next(f for f in item["files"] if f["path"] == ".env")
    assert hidden["hidden"] == "비밀값 파일" and ".env" not in shown
    assert item["left"] == len(item["files"]) - len(item["patches"]) == 1
    assert {call[0] for call in logged} <= READ_ONLY


def test_git_with_a_path(world):
    item = one(world, "git: repo main -> feature/x -- app.py")
    assert [p["path"] for p in item["patches"]] == ["app.py"] and item["left"] == 0
    assert [f["path"] for f in item["files"]] == ["app.py"] and "-one" in item["patches"][0]["text"]
    assert one(world, "git: repo main -> feature/x -- .env")["message"].startswith("비밀값 파일")
    assert one(world, "git: repo main -> feature/x -- keep.txt")["message"] == "이 비교에 없는 파일입니다."


@pytest.mark.parametrize("bad", ["--output=x", "HEAD;rm", "-O", "a b", "main..dev", "main@{1}"])
def test_hostile_revs_never_reach_git(world, logged, bad):
    logged.clear()
    for line in (f"git: repo {bad} -> main", f"git: repo main -> {bad}"):
        item = one(world, line)
        assert item["kind"] == "error" and item["line"] == line
    assert logged == []


def test_an_unknown_branch_lists_the_branches(world):
    item = one(world, "git: repo main -> nope")
    assert item["kind"] == "error"
    assert item["message"] == "브랜치 ‘nope’를 찾지 못했습니다. 있는 브랜치: feature/x, main"
    assert one(world, "git: docs main -> dev")["message"] == "Git 저장소가 아닌 자료입니다."
    assert one(world, "git: none main -> dev")["message"] == "없는 대상입니다."


def test_a_branch_known_as_origin_is_retried(world):
    item = one(world, "git: repo main -> only")
    assert item["kind"] == "diff" and item["sides"]["b"]["rev"] == "origin/only"
    assert item["title"] == "repo: main → origin/only"


def test_a_remote_only_branch_of_a_clone_names_the_way_to_load_it(world):
    clone = world.project.repos / "r"
    clone.parent.mkdir(parents=True, exist_ok=True)
    repository(clone, {"a.txt": "1\n"})
    world.project.save({"sources": [*world.project.load()["sources"],
                                    {"name": "gh", "type": "github", "url": "https://git.example/o/r.git", "dir": "r"}]})
    message = one(world, "git: gh main -> release")["message"]
    assert "‘release’" in message and "있는 브랜치: main" in message
    assert message.endswith("자료 › 비교 › 원격 브랜치 불러오기 로 먼저 받아 두세요")


def test_a_commit_outside_the_clone(world):
    item = one(world, f"git: repo main -> {'0' * 40}")
    assert item["message"] == "이 커밋은 askdb가 받아 둔 범위(최근 2000개)에 없습니다."


def test_the_budgets(world, monkeypatch):
    repo = world.repo
    fixture_git(["checkout", "-q", "feature/x"], repo)
    commit(repo, {f"f{n:02}.txt": f"{n}\n" for n in range(14)})
    fixture_git(["checkout", "-q", "main"], repo)
    item = one(world, "git: repo main -> feature/x")
    assert len(item["patches"]) == 10 and item["left"] == len(item["files"]) - 10 and len(item["files"]) == 17
    monkeypatch.setattr(show, "BUDGET_CHARS", 150)
    small = one(world, "git: repo main -> feature/x")
    assert 0 < len(small["patches"]) < 10 and sum(len(p["text"]) for p in small["patches"]) <= 150
    assert small["patches"][-1]["truncated"] or small["left"] > 0
    monkeypatch.setattr(show, "BUDGET_CHARS", 200_000)
    monkeypatch.setattr(show, "BUDGET_SECONDS", -1)
    late = one(world, "git: repo main -> feature/x")
    assert late["kind"] == "error" and late["message"].startswith("시간 제한(-1초)")


def test_nothing_is_ever_fetched(world, logged):
    logged.clear()
    text = "```show\ngit: repo main -> feature/x\ngit: repo main -> only\ngit: repo main -> zzz\n```"
    resolved(world, text, "diff 해줘")
    assert logged and {call[0] for call in logged} <= READ_ONLY


# --- resolve: file and link -----------------------------------------------------------------------

def test_file_items(world):
    assert one(world, "file: docs/pics/cat.png") == {"kind": "image", "source": "docs", "path": "pics/cat.png",
                                                    "bytes": 4}
    warehouse(world.project, "INSERT INTO docs.media VALUES ('docs', 'v/clip.webm', '.webm', 9)")
    assert one(world, "file: docs/v/clip.webm")["kind"] == "video"
    card = one(world, "file: docs/notes.md")
    assert card == {"kind": "file", "source": "docs", "path": "notes.md", "lines": 3}
    assert one(world, "file: docs/none.md")["message"] == "이 파일은 지금 자료에 없습니다"


def test_without_a_media_table(world):
    warehouse(world.project, "DROP TABLE docs.media")
    assert one(world, "file: docs/pics/cat.png")["message"] == "동기화하면 사진과 동영상을 볼 수 있습니다"
    assert one(world, "file: docs/notes.md")["kind"] == "file"


def test_link_items_through_resolve(world):
    question = "https://typed.example/a 열어줘"
    assert one(world, "link: https://typed.example/a", question) == {
        "kind": "link", "url": "https://typed.example/a", "host": "typed.example", "known": "question"}
    assert one(world, "link: https://wiki.corp.example/space/page?id=1")["known"] == "source"
    assert one(world, "link: https://elsewhere.example/")["known"] is None
    assert one(world, "link: javascript:alert(1)")["message"] == "http, https 주소만 엽니다"


# --- links ----------------------------------------------------------------------------------------

BAD_LINKS = [
    ("javascript:alert(1)", "http, https 주소만 엽니다"), ("file:///etc/passwd", "http, https 주소만 엽니다"),
    ("//host/x", "http, https 주소만 엽니다"), ("ftp://h/x", "http, https 주소만 엽니다"),
    ("http://user@host/x", "주소에 계정 정보가 있어 열지 않습니다"),
    ("http://user:pw@host/x", "주소에 계정 정보가 있어 열지 않습니다"),
    ("http://", "주소에 호스트가 없습니다"), ("https:///x", "주소에 호스트가 없습니다"),
    ("http://ho st/", None), ("http://host/‮x", None), ("http://host/​x", None),
    ("http://host/\x00", None), ("http://[::1/", "주소 형식이 올바르지 않습니다"),
    ("http://host:99999/", "주소 형식이 올바르지 않습니다"), ("http://h/" + "a" * 1993, None)]


@pytest.mark.parametrize("url, message", BAD_LINKS)
def test_refused_links(world, url, message):
    got = show.link(world.project, "", url)
    assert got["kind"] == "error"
    if message:
        assert got["message"] == message


def test_the_length_limit(world):
    assert len("http://h/" + "a" * 1991) == 2000
    assert show.link(world.project, "", "http://h/" + "a" * 1991)["kind"] == "link"
    assert show.link(world.project, "", "http://h/" + "a" * 1992)["kind"] == "error"


@pytest.mark.parametrize("url, host", [
    ("http://wiki/", "wiki"), ("http://10.0.0.5:8080/x", "10.0.0.5"), ("https://[::1]:8443/a", "::1"),
    ("HTTPS://Wiki.Corp.Example/Page", "wiki.corp.example"), ("http://localhost:3000", "localhost")])
def test_allowed_links(world, url, host):
    got = show.link(world.project, "", url)
    assert got["kind"] == "link" and got["url"] == url and got["host"] == host and got["known"] is None


def test_known_links(world):
    typed, page = "https://typed.example/a?x=1", "https://wiki.corp.example/space/page?id=1"
    assert show.link(world.project, f"열어줘 {typed}", typed)["known"] == "question"
    assert show.link(world.project, "", page)["known"] == "source"
    assert show.link(world.project, "", page + "&x")["known"] is None
    assert show.link(world.project, f"{page} 열어줘", page)["known"] == "question"


# --- the answer: groups ---------------------------------------------------------------------------

def test_a_group_belongs_to_its_fence(world):
    text = ("먼저\n\n```show\nlink: https://one.example/\n```\n\n> ```show\n> link: https://quoted.example/\n> ```\n\n"
            "   ```show\n   link: https://indented.example/\n   ```\n\n"
            "    ```show\n    link: https://code.example/\n    ```\n\n```python\nprint(1)\n```\n\n"
            "```show\n```\n\n~~~show\nlink: https://tilde.example/\n~~~\n")
    fences = [body for lang, body, _ in md.fences(text) if lang == "show"]
    assert len(fences) == 4
    groups = resolved(world, text)
    assert len(groups) == 4 and not any(g["guessed"] for g in groups)
    urls = [[i.get("url") for i in g["items"]] for g in groups]
    assert urls == [["https://one.example/"], ["https://indented.example/"], [], ["https://tilde.example/"]]


def test_eight_requests_in_all(world):
    text = "```show\n" + "\n".join(f"link: https://a{n}.example/" for n in range(5)) + "\n```\n```show\n" + \
           "\n".join(f"link: https://b{n}.example/" for n in range(5)) + "\n```"
    groups = resolved(world, text)
    kinds = [[i["kind"] for i in g["items"]] for g in groups]
    assert kinds == [["link"] * 5, ["link"] * 3 + ["error"] * 2]
    assert groups[1]["items"][3]["message"] == "한 답에 8개까지 보여 줍니다"


def test_an_error_item_keeps_a_short_line(world):
    item = one(world, "play: " + "x" * 500)
    assert item["kind"] == "error" and len(item["line"]) == 200


def test_no_group_without_a_fence_or_a_question(world):
    assert resolved(world, "그냥 답입니다. `diff: a -> b`", "환불 금액은?") == []
    assert resolved(world, "```diff\n-a\n+b\n```") == []
    assert resolved(world, "", "") == []


# --- guess ----------------------------------------------------------------------------------------

def test_guess_one_two_attachments(world):
    assert show.guess(world.project, "첨부한 두 파일 diff 해줘", ["a.py", "b.py"]) == [
        "diff: attachments/a.py -> attachments/b.py"]
    assert show.guess(world.project, "첨부한 파일 diff 해줘", ["a.py"]) == []
    assert show.guess(world.project, "첨부한 세 파일 diff 해줘", ["a.py", "b.py", "c.py"]) == []
    assert show.guess(world.project, "첨부한 두 파일 보여줘", ["a.py", "b.py"]) == []  # not a diff question


def test_guess_two_files_in_question_order(world):
    assert show.guess(world.project, "docs/b.py 와 docs/a.py diff", []) == ["diff: docs/b.py -> docs/a.py"]
    assert show.guess(world.project, "a.py 랑 b.py 차이 보여줘", []) == ["diff: docs/a.py -> docs/b.py"]
    assert show.guess(world.project, "a.py b.py a.py 비교", []) == ["diff: docs/a.py -> docs/b.py"]
    # a base name two files share names nothing; one file is not two
    assert show.guess(world.project, "util.py 와 a.py diff", []) == []
    assert show.guess(world.project, "docs/x/util.py 와 docs/y/util.py diff", []) == [
        "diff: docs/x/util.py -> docs/y/util.py"]
    assert show.guess(world.project, "a.py diff", []) == []
    assert show.guess(world.project, "a.py b.py notes.md diff", []) == []


def test_guess_two_branches_of_one_source(world):
    assert show.guess(world.project, "repo 의 main 이랑 feature/x 브랜치 차이", []) == [
        "git: repo main -> feature/x"]
    assert show.guess(world.project, "feature/x 와 only 브랜치 비교", []) == ["git: repo feature/x -> only"]
    assert show.guess(world.project, "main 브랜치 비교", []) == []
    assert show.guess(world.project, "main feature/x only 브랜치", []) == []


def test_two_sources_with_the_same_branch_names_are_ambiguous(world):
    second = world.tmp / "repo2"
    repository(second, {"z.txt": "1\n"})
    fixture_git(["branch", "feature/x"], second)
    world.project.save({"sources": [*world.project.load()["sources"],
                                    {"name": "repo2", "type": "folder", "path": str(second)}]})
    assert show.guess(world.project, "main 이랑 feature/x 브랜치 차이", []) == []
    assert show.guess(world.project, "main 이랑 only 브랜치 차이", []) == []  # `only` is of repo, `main` of both


def test_guess_addresses_and_media(world):
    question = "https://wiki.corp.example/space/page?id=1 이랑 http://10.0.0.5:8080/x. 열어줘"
    assert show.guess(world.project, question, []) == [
        "link: https://wiki.corp.example/space/page?id=1", "link: http://10.0.0.5:8080/x"]
    assert show.guess(world.project, "cat.png 사진 보여줘", []) == ["file: docs/pics/cat.png"]
    assert show.guess(world.project, "docs/pics/cat.png 사진 보여줘", []) == ["file: docs/pics/cat.png"]
    assert show.guess(world.project, "사진 보여줘", []) == []
    many = " ".join(f"http://h{n}.example/" for n in range(6)) + " 열어줘"
    assert len(show.guess(world.project, many, [])) == 4
    assert show.guess(world.project, "https://a.example/ 를 설명해줘", []) == []


def test_a_guess_is_resolved_into_a_guessed_group_last(world):
    [group] = resolved(world, "여기 두 파일의 차이입니다.", "a.py 와 b.py diff 해줘")
    assert group["guessed"] is True and [i["kind"] for i in group["items"]] == ["diff"]
    # a model that wrote its own block gets no guess
    groups = resolved(world, "```show\nlink: https://x.example/\n```", "a.py 와 b.py diff 해줘")
    assert [g["guessed"] for g in groups] == [False]
    # nothing certain: nothing
    assert resolved(world, "답", "사진 보여줘") == []


# --- the hooks ------------------------------------------------------------------------------------

def hooks():
    ctx = NS(extra_hooks=[], answer_hooks=[])
    assert web_show.routes(ctx) == []
    [note], [shows] = ctx.extra_hooks, ctx.answer_hooks
    return note, shows


def test_the_note_hook(world, monkeypatch):
    note, _ = hooks()
    node = {}
    assert note(world.project, None, node, {"question": "환불 금액은?"}) == ([], None, {})
    assert note(world.project, None, node, {}) == ([], None, {})
    [text], only, fields = note(world.project, None, node, {"question": "사진 보여줘"})
    assert text == show.SHOW_NOTE and only is None and fields == {}  # no git line for "open"
    [text], _, _ = note(world.project, None, node, {"question": "두 파일 diff", "attachments": ["a.py", "b.py"]})
    assert text == f"{show.SHOW_NOTE}\nGit 자료: repo\n첨부한 파일: attachments/a.py, attachments/b.py"
    monkeypatch.setenv("ASKDB_SHOW_NOTE", "0")
    assert note(world.project, None, node, {"question": "두 파일 diff"}) == ([], None, {})


def test_the_answer_hook(world, monkeypatch):
    _, shows = hooks()
    ask = NS(question="환불 금액은?", attachments=[])
    assert shows(world.project, None, ask, NS(text="그냥 답")) == {}
    got = shows(world.project, None, ask, NS(text="```show\nlink: https://x.example/\n```"))
    assert list(got) == ["shows"] and got["shows"][0]["items"][0]["host"] == "x.example"
    ask = NS(question="a.py 와 b.py diff", attachments=[])
    assert shows(world.project, None, ask, NS(text="없음"))["shows"][0]["guessed"] is True
    monkeypatch.setenv("ASKDB_SHOW_NOTE", "0")  # the guess still works
    assert shows(world.project, None, ask, NS(text="없음"))["shows"][0]["guessed"] is True

    def boom(*args):
        raise RuntimeError("x")

    monkeypatch.setattr(show, "resolve", boom)
    assert shows(world.project, None, ask, NS(text="```show\nlink: https://x.example/\n```")) == {}


def test_a_request_that_fails_inside_is_an_error_item(world, monkeypatch):
    def boom(*args):
        raise ValueError("deep")

    monkeypatch.setattr(show, "resolve_file", boom)
    assert one(world, "file: docs/notes.md") == {"kind": "error", "line": "file: docs/notes.md",
                                                 "message": "보여 주지 못했습니다"}


# --- through the server: the prompt ---------------------------------------------------------------

@contextlib.contextmanager
def client(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def send(c, path, data, method="POST"):
    return c.request(method, path, json=data, headers={"Origin": BASE})


@pytest.fixture
def scope_project(tmp_path):
    """The project of test_scope's goldens."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "orders.csv").write_text("order_id,amount\n1,100\n2,250\n", encoding="utf-8")
    (tmp_path / "data" / "notes.md").write_text("# 환불 정책\n\n환불 금액은 매출에서 뺍니다.\n", encoding="utf-8")
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    sources.add(p, str(tmp_path / "data"), "shop")
    sync(p)
    return p


def asked(c, fake_cli, body: dict, wait: bool = True) -> tuple[dict, str]:
    cid = send(c, f"{API}/chats", {"type": "chat", "parent": None}).json()["node"]["id"]
    chat = f"{API}/chats/{cid}"
    before = len(fake_cli.runs())
    body = {"keywords": "off", **body}  # the keyword note (test_keywords_server) is off: these goldens are its "off"
    assert send(c, f"{chat}/ask", body).status_code == 202
    for _ in range(600):
        shown = c.get(chat).json()
        if shown["running"] is None:
            prompt = fake_cli.runs()[before]["prompt"]
            return shown["entries"][-1], re.sub(r"마지막 sync \d{4}-\d\d-\d\d", "마지막 sync DATE", prompt)
        time.sleep(0.1)
    raise AssertionError("no answer")


def fresh(golden: str, question: str = QUESTION) -> str:
    """The golden as a conversation without history asks the question."""
    out = golden.replace("이전 질문: 이전\n이전 답: 답\n\n", "")
    assert out != golden
    return out.replace(f"질문: {QUESTION}", f"질문: {question}")


MODES = [("ok", TOOL), ("text-only", TEXT)]


@pytest.mark.parametrize("mode, golden", MODES)
def test_a_plain_question_sends_the_0_7_0_bytes(fake_cli, scope_project, tmp_path, monkeypatch, mode, golden):
    monkeypatch.setenv("ASKDB_CITE", "0")
    backends.update_settings({"followups": False, "visuals": "off"})  # like cite: its sentence (and the 시각화 note) off too
    koguard.save_settings({"language": "any"})  # and the language rule (제한 없음)
    fake_cli.mode(mode)
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with client(tmp_path / "ws") as c:
        monkeypatch.setenv("ASKDB_SCHEMA_NOTE", "0")  # without the data's map: the 0.7.0 bytes
        entry, prompt = asked(c, fake_cli, {"question": QUESTION})
        assert entry["error"] is None and "shows" not in entry
        assert prompt == fresh(golden)
        monkeypatch.delenv("ASKDB_SCHEMA_NOTE")  # with it (the default since the speed work): that note alone is added
        _, prompt = asked(c, fake_cli, {"question": QUESTION})
        assert prompt == with_map(fresh(golden), scope_project)


def with_map(golden: str, project) -> str:
    """The golden with the data's map (schema_digest) before the question, its sync day as `asked` shows it."""
    note = re.sub(r"마지막 sync \d{4}-\d\d-\d\d", "마지막 sync DATE", schema_digest.note(project))
    return golden.replace("\n\n질문:", f"\n\n{note}\n\n질문:", 1)


@pytest.mark.parametrize("mode, golden", MODES)
def test_the_language_rule_is_the_only_difference_by_default(fake_cli, scope_project, tmp_path, monkeypatch, mode,
                                                             golden):
    """언어 점검: with the default 답변 언어 (한국어) the pinned note stands before the question, nothing else changes."""
    monkeypatch.setenv("ASKDB_CITE", "0")
    monkeypatch.setenv("ASKDB_SCHEMA_NOTE", "0")
    backends.update_settings({"followups": False, "visuals": "off"})
    fake_cli.mode(mode)
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    assert "qwen" not in str(CHOICE.model).lower()  # a Qwen model would also get the rule at the end
    with client(tmp_path / "ws") as c:
        entry, prompt = asked(c, fake_cli, {"question": QUESTION})
    assert entry["error"] is None
    assert prompt == fresh(golden).replace("\n\n질문:", f"\n\n{koguard.LANGUAGE_NOTE}\n\n질문:")


@pytest.mark.parametrize("mode, golden", MODES)
def test_a_gated_question_differs_by_the_note_alone(fake_cli, scope_project, tmp_path, monkeypatch, mode, golden):
    monkeypatch.setenv("ASKDB_CITE", "0")
    backends.update_settings({"followups": False, "visuals": "off"})  # like cite: its sentence (and the 시각화 note) off too
    koguard.save_settings({"language": "any"})  # and the language rule (제한 없음)
    fake_cli.mode(mode)
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    question = f"{QUESTION} diff 해줘"
    monkeypatch.setenv("ASKDB_SCHEMA_NOTE", "0")  # the 0.7.0 bytes; the map's own test is the one above
    with client(tmp_path / "ws") as c:
        entry, prompt = asked(c, fake_cli, {"question": question})
        assert entry["error"] is None
        want = fresh(golden, question).replace("\n\n질문:", f"\n\n{show.SHOW_NOTE}\n\n질문:")
        assert prompt == want
        monkeypatch.setenv("ASKDB_SHOW_NOTE", "0")
        _, prompt = asked(c, fake_cli, {"question": question})
        assert prompt == fresh(golden, question) and "[보여 주기]" not in prompt


def test_facts_follow_the_note(fake_cli, world, monkeypatch):
    monkeypatch.setenv("ASKDB_CITE", "0")
    fake_cli.mode("ok")
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with client(world.ws) as c:
        entry, prompt = asked(c, fake_cli, {"question": "main 브랜치 diff 보여줘"})
    assert f"\n\n{show.SHOW_NOTE}\nGit 자료: repo\n\n질문: main 브랜치 diff 보여줘" in prompt
    assert entry["error"] is None


def test_a_guessed_group_reaches_the_entry(fake_cli, world, monkeypatch):
    monkeypatch.setenv("ASKDB_CITE", "0")
    fake_cli.mode("ok")
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with client(world.ws) as c:
        entry, _ = asked(c, fake_cli, {"question": "a.py 와 b.py diff 보여줘"})
    assert entry["error"] is None and entry["text"]
    [group] = entry["shows"]
    assert group["guessed"] is True and group["items"][0]["kind"] == "diff"
    assert "-x = 1" in group["items"][0]["patches"][0]["text"]


def test_a_raising_resolve_leaves_the_answer(fake_cli, world, monkeypatch):
    monkeypatch.setenv("ASKDB_CITE", "0")
    fake_cli.mode("ok")
    assert asyncio.run(backends.prove(CHOICE))["ok"]

    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(show, "resolve", boom)
    with client(world.ws) as c:
        entry, _ = asked(c, fake_cli, {"question": "a.py 와 b.py diff 보여줘"})
    assert entry["error"] is None and entry["text"] and "shows" not in entry


def test_the_source_of_show_never_fetches():
    for name in ("show.py", "web_show.py"):
        text = (Path(show.__file__).parent / name).read_text(encoding="utf-8")
        assert not re.search(r"fetch|clone|reset", text), name


def test_a_busy_warehouse_is_asked_again_for_a_named_file(monkeypatch):
    """0.8.10.5: the Linux build's smoke test once found no file while the index job held the warehouse."""
    from askdb import show
    from askdb.db import QueryError
    calls = []

    def rows(project, sql, most=2):
        calls.append(sql)
        if len(calls) < 3:
            raise QueryError("IO Error: Could not set lock on file: Conflicting lock is held")
        return [["shop", "a.py"]]

    monkeypatch.setattr(show, "rows", rows)
    monkeypatch.setattr(show.time, "sleep", lambda s: None)
    assert show.named_once(None, "files", "a.py") == ("shop", "a.py") and len(calls) == 3
