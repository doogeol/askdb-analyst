"""Real code of a git source in answers and on screen: recognised on the server, no model needed."""
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from askdb import diffs, gitview, show, web, web_show
from askdb.config import Project
from askdb.model import sync
from test_diffs import commit, fixture_git, repository  # noqa: F401

PORT, TOKEN = 8765, "test-token"


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("g")
    repo = tmp / "code"
    repository(repo, {"src/a.py": "def a():\n    return 1\n", "old_name.py": "x = 1\n" * 30,
                                     ".env": "PASSWORD=hunter2\n", "skip/z.py": "z = 1\n",
                                     "big.py": "".join(f"v{n} = {n}\n" for n in range(120_000)),
                                     "blob.bin": "a\0b"})
    fixture_git(["checkout", "-q", "-b", "feature/x"], repo)
    commit(repo, {"src/a.py": "def a():\n    return 2\n"}, "change a")
    fixture_git(["mv", "old_name.py", "new_name.py"], repo)
    commit(repo, {}, "rename")
    fixture_git(["checkout", "-q", "main"], repo)
    project = Project(tmp / "proj")
    project.init()
    config = project.load()
    config["sources"].append({"name": "shop", "type": "folder", "path": str(repo), "exclude": ["skip/*"]})
    project.save(config)
    sync(project)
    return project


def views(project, question, text=""):
    groups = show.resolve(project, None, text, question, [])
    return [item for group in groups for item in group["items"]]


@pytest.mark.parametrize("question", ["main 이랑 feature/x 브랜치 diff 보여줘", "feature/x 랑 main 차이 코드",
                                      "main..feature/x diff"])
def test_branches(project, question):
    [item] = views(project, question)
    assert item["kind"] == "diff" and item["sides"]["b"]["rev"] == "feature/x"
    assert "+    return 2" in "".join(p["text"] for p in item["patches"])


def test_commit_changes(project):
    [item] = views(project, "마지막 커밋에서 뭐 바꿨는지 보여줘")
    assert item["kind"] == "diff" and item["patches"] and "첫 커밋" in item["note"]
    [item] = views(project, "feature/x 마지막 커밋 코드 보여줘")
    assert {f["path"] for f in item["files"]} == {"old_name.py", "new_name.py"}
    sha = gitview.log(project, "shop", "feature/x")["commits"][1]["sha"]
    [item] = views(project, f"{sha[:8]} 커밋 diff")
    assert "+    return 2" in item["patches"][0]["text"]


def test_history_of_a_file_follows_a_rename(project):
    [item] = views(project, "feature/x 브랜치의 new_name.py 히스토리 보여줘")
    assert item["kind"] == "log" and [c["subject"] for c in item["commits"]][0] == "rename"
    assert item["commits"][-1]["path"] == "old_name.py"
    [item] = views(project, "src/a.py 파일 이력")
    assert item["kind"] == "log" and len(item["commits"]) == 1


def test_whole_file_paged_even_when_not_indexed(project):
    [item] = views(project, "big.py 코드 보여줘")
    assert item["kind"] == "code" and (item["from"], item["to"], item["total"]) == (1, 500, 120_000)
    assert gitview.code(project, "shop", "big.py", "", 119_900)["text"].endswith("v119999 = 119999")
    [item] = views(project, "a.py 내용", "```show\nfile: shop/big.py\n```")[-1:]
    assert item["kind"] == "code"


def test_never_secret_excluded_or_binary(project):
    for path in (".env", "skip/z.py", "blob.bin"):
        with pytest.raises(diffs.DiffError) as exc:
            gitview.code(project, "shop", path)
        assert exc.value.code in ("hidden", "binary")
    with pytest.raises(diffs.DiffError):
        gitview.log(project, "shop", "", ".env")


def test_model_block_and_data_questions(project):
    [item] = views(project, "보여줘", "```show\ncommit: shop feature/x~1\n```")
    assert item["kind"] == "diff" and item["files"][0]["path"] == "src/a.py"
    for question in ("지난달 주문 이력 보여줘", "환불 내역", "월별 매출 차이 비교", "main 지표 알려줘"):
        assert gitview.recognise(project, question) == []


def test_routes(project):
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as client:
        client.cookies.set(f"askdb_{PORT}", TOKEN)
        base = "/api/projects/proj/sources/shop/git"
        assert client.get(f"{base}/log?rev=feature/x").json()["commits"][0]["subject"] == "rename"
        assert client.get(f"{base}/file?path=src/a.py").json()["text"].startswith("def a")
        assert client.get(f"{base}/commit?rev=feature/x").json()["kind"] == "diff"
        assert ".env" not in client.get(f"{base}/paths").json()["paths"]
        assert client.get(f"{base}/file?path=.env").status_code == 403


def test_shown_even_when_the_model_gives_no_answer(project):
    ctx = SimpleNamespace(extra_hooks=[], answer_hooks=[])
    web_show.routes(ctx)
    [shows] = ctx.answer_hooks
    ask = SimpleNamespace(question="main 이랑 feature/x 브랜치 diff 보여줘", attachments=[])
    assert shows.without_answer and shows(project, None, ask, None)["shows"][0]["items"][0]["kind"] == "diff"


def test_an_existing_short_commit_can_be_all_letters(project, monkeypatch):
    # A real prefix may have no decimal digits. Resolve it against the repository
    # before treating it as a commit, just as for a mixed prefix.
    resolve = gitview.resolve_rev

    def with_fixture(root, rev, known=None):
        if rev == "abcdeffa":
            raise diffs.DiffError(404, "없는 커밋", "not_in_clone")
        if rev == "abcdefab":
            return resolve(root, "feature/x~1", known)
        return resolve(root, rev, known)

    monkeypatch.setattr(gitview, "resolve_rev", with_fixture)
    [item] = views(project, "abcdefab 커밋 diff")
    assert item["kind"] == "diff"
    assert "+    return 2" in item["patches"][0]["text"]
    assert not any(x["kind"] == "diff" for x in views(project, "abcdeffa 커밋 diff"))
