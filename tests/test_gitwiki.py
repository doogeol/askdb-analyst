"""A repository's wiki (gitwiki.py) read with the repository: local bare repositories only.

`https://example.test/o/` is mapped to the temporary folder by git's own `url.<base>.insteadOf`
(given in the environment), so the product's addresses stay https and no server is contacted."""
import json
import os

import duckdb
import pytest

from askdb import gitwiki, ingest, model, sources
from askdb.config import Project
from gitfix import Remote, run

URL = "https://example.test/o/shop.git"


@pytest.fixture
def mapped(tmp_path, monkeypatch):
    """The developer's git settings shut out, example.test mapped to tmp_path, file URLs allowed."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.file://{tmp_path.as_posix()}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://example.test/o/")
    monkeypatch.setattr(gitwiki, "ALLOW_FILE", True)
    return tmp_path


def remote(tmp_path, name="shop", files=None):
    found = Remote(tmp_path, name)
    found.commit(files or {"README.md": "# 상점\n\n코드 설명\n"})
    found.push()
    return found


def project_of(tmp_path, extra: str = "") -> Project:
    project = Project(tmp_path / "proj")
    project.root.mkdir()
    project.config_path.write_text(
        f"name: proj\nsources:\n- {{name: shop, type: github, url: '{URL}', dir: o__shop{extra}}}\n", encoding="utf-8")
    project.load_overrides()
    return project


def files_of(project) -> dict:
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        rows = con.execute("SELECT source, path FROM docs.files ORDER BY 2").fetchall()
        media = con.execute("SELECT source, path FROM docs.media ORDER BY 2").fetchall()
        text = con.execute("SELECT path, content FROM docs.chunks ORDER BY 1").fetchall()
    finally:
        con.close()
    return {"files": rows, "media": media, "text": dict(text)}


def counting(monkeypatch) -> list:
    """The git commands gitwiki runs, by name."""
    seen, real = [], gitwiki._git

    def spy(args, cwd=None, timeout=gitwiki.CLONE_SECONDS):
        seen.append(args[0])
        return real(args, cwd=cwd, timeout=timeout)

    monkeypatch.setattr(gitwiki, "_git", spy)
    return seen


# --- addresses --------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, wiki", [
    ("https://github.com/o/r.git", "https://github.com/o/r.wiki.git"),
    ("git@github.com:o/r.git", "git@github.com:o/r.wiki.git"),
    ("https://ghe.example.test/team/svc.git", "https://ghe.example.test/team/svc.wiki.git"),
    ("ssh://git@ghe.example.test:2222/team/svc.git", "ssh://git@ghe.example.test:2222/team/svc.wiki.git"),
    ("https://gitlab.com/group/sub/proj.git", "https://gitlab.com/group/sub/proj.wiki.git"),
    ("https://gitlab.example.test:8443/g/p.git", "https://gitlab.example.test:8443/g/p.wiki.git"),
    ("https://gitea.example.test/o/r.git", "https://gitea.example.test/o/r.wiki.git"),
    ("https://codeberg.org/o/r.git", "https://codeberg.org/o/r.wiki.git"),
    ("https://bitbucket.org/o/r.git", "https://bitbucket.org/o/r.git/wiki"),
    ("git@bitbucket.org:o/r.git", "git@bitbucket.org:o/r.git/wiki"),
    ("https://unknown.example.test/a/b.git", "https://unknown.example.test/a/b.wiki.git"),
    ("https://dev.azure.com/org/proj.git", None),
    ("https://org.visualstudio.com/p/r.git", None),
    ("https://github.com/o/r.wiki.git", None),  # a wiki has no wiki
    ("file:///tmp/r.git", None),
    ("/tmp/r.git", None),
    ("-uhttps://github.com/o/r.git", None),
    ("--upload-pack=touch /tmp/x", None),
    ("https://github.com/o/../r.git", None),
    ("https://github.com/o/r.git x", None),
    ("ext::sh -c touch% /tmp/x", None),
    ("https://github.com/only.git", None),
    ("git@github.com/o/r.git", None),
])
def test_wiki_address_of_each_host(url, wiki):
    assert gitwiki.wiki_url_for(url) == wiki


@pytest.mark.parametrize("pasted, url", [
    ("https://github.com/o/r/wiki", "https://github.com/o/r.git"),
    ("https://github.com/o/r/wiki/Getting-Started", "https://github.com/o/r.git"),
    ("https://github.com/o/r.wiki.git", "https://github.com/o/r.git"),
    ("git clone https://github.com/o/r.wiki.git", "https://github.com/o/r.git"),
    ("git@github.com:o/r.wiki.git", "git@github.com:o/r.git"),
    ("o/r.wiki", "https://github.com/o/r.git"),
    ("https://ghe.example.test/team/svc/wiki/Home", "https://ghe.example.test/team/svc.git"),
    ("https://gitlab.com/g/p/-/wikis/home", "https://gitlab.com/g/p.git"),
    ("https://gitlab.example.test/g/sub/p/-/wikis/Setup", "https://gitlab.example.test/g/sub/p.git"),
    ("https://bitbucket.org/o/r/wiki/Home", "https://bitbucket.org/o/r.git"),
    ("https://bitbucket.org/o/r.git/wiki", "https://bitbucket.org/o/r.git"),
])
def test_a_pasted_wiki_address_is_its_repository(pasted, url):
    assert sources.parse_repo(pasted)[0] == url


@pytest.mark.parametrize("address, repo", [
    ("https://github.com/o/r/wiki/Page", True),
    ("https://gitlab.com/g/p/-/wikis/home", True),
    ("https://gitlab.example.test/g/p/-/wikis/home", True),
    ("https://bitbucket.org/o/r/wiki/Home", True),
    ("https://codeberg.org/o/r/wiki/Home", True),
    ("https://ghe.example.test/o/r.wiki.git", True),
    # an ordinary site whose path says wiki stays a site to crawl
    ("https://wiki.example.test/team/proj/wiki/Main", False),
    ("https://docs.example.test/display/X/wiki", False),
    ("https://example.test/wiki/Main_Page", False),
])
def test_a_wiki_page_address_is_not_a_site_to_crawl(address, repo):
    assert sources.looks_like_repo(address) is repo


def test_a_wiki_address_registers_the_repository(tmp_path):
    project = Project(tmp_path / "p")
    project.root.mkdir()
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    entry = sources.add(project, "https://github.com/o/r/wiki/Home", verify=False)
    assert entry["type"] == "github" and entry["url"] == "https://github.com/o/r.git" and entry["name"] == "r"


@pytest.mark.parametrize("message, status", [
    ("git ls-remote 실패: remote: Repository not found. fatal: repository 'https://h/o/r.wiki.git/' not found", "none"),
    ("git ls-remote 실패: fatal: 'o/r.wiki.git' does not appear to be a git repository", "none"),
    ("git ls-remote 실패: fatal: unable to access 'https://h/o/r.wiki.git/': The requested URL returned error: 404", "none"),
    ("git ls-remote 실패: fatal: Authentication failed for 'https://h/o/r.wiki.git/'", "denied"),
    ("git ls-remote 실패: fatal: could not read Username for 'https://h': terminal prompts disabled", "denied"),
    ("git ls-remote 실패: git@h: Permission denied (publickey).", "denied"),
    ("git ls-remote 실패: remote: HTTP Basic: Access denied", "denied"),
    ("git ls-remote 실패: The requested URL returned error: 403", "denied"),
    ("git ls-remote 실패: fatal: unable to access 'https://user@h/o/r.wiki.git/': Could not resolve host: h", "error"),
    ("git ls-remote 시간 초과(20초)", "error"),
])
def test_why_a_wiki_could_not_be_read(message, status):
    found, reason = gitwiki.classify(message)
    assert found == status
    assert "user@" not in reason  # an address with a user name is not kept


# --- safety -----------------------------------------------------------------------------------------

def test_only_read_commands_with_the_address_after_double_dash(mapped, monkeypatch):
    remote(mapped)
    wiki = remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    assert wiki.bare.name == "shop.wiki.git"
    project = project_of(mapped)
    commands = []
    real = sources.git

    def spy(args, cwd=None, timeout=600, input=None, options=None):
        commands.append((list(args), list(options or [])))
        return real(args, cwd=cwd, timeout=timeout, input=input, options=options)

    monkeypatch.setattr(sources, "git", spy)
    monkeypatch.setattr(gitwiki, "ALLOW_FILE", False)  # as in the product: the mapped file URL is refused
    source = project.load()["sources"][0]
    assert gitwiki.sync(project, source) is None
    assert gitwiki.load_state(project, source)["status"] == "error"
    assert all(args[0] in sources.READ_ONLY for args, _ in commands)
    for args, options in commands:
        assert options == ["-c", "protocol.file.allow=never"]
        if args[0] in ("ls-remote", "clone"):
            at = args.index("--")
            assert args[at + 1] == "https://example.test/o/shop.wiki.git"


def test_git_options_are_only_settings(monkeypatch):
    monkeypatch.setattr(sources.osdep, "which", lambda name: "/usr/bin/git")
    assert sources._git_command(["ls-remote", "--", "u"], ["-c", "protocol.file.allow=never"])[-5:-3] == \
        ["-c", "protocol.file.allow=never"]
    for bad in (["--upload-pack=x"], ["-c"], ["-c", "core.sshCommand=touch x"], ["-c", "a=b;c"], ["-C", "/tmp"]):
        with pytest.raises(RuntimeError):
            sources._git_command(["ls-remote"], bad)
    with pytest.raises(RuntimeError):
        sources._git_command(["push"], None)


@pytest.mark.parametrize("folder", ["../escape", "..", "a/b", "", "-x", ".hidden", "a\\b"])
def test_a_bad_cache_folder_name_is_never_used(tmp_path, folder):
    project = Project(tmp_path / "p")
    source = {"name": "s", "type": "github", "url": URL, "dir": folder}
    assert gitwiki.root_of(project, source) is None
    assert gitwiki.sync(project, source) is None  # never raises
    assert not (tmp_path / "escape").exists()
    gitwiki.forget(project, source)


def test_a_link_in_place_of_the_copy_is_not_deleted_through(tmp_path):
    project = Project(tmp_path / "p")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x", encoding="utf-8")
    gitwiki.home(project).mkdir(parents=True)
    (gitwiki.home(project) / "o__shop").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError):
        gitwiki.forget(project, {"type": "github", "dir": "o__shop"})
    assert (outside / "keep.txt").is_file()


def test_no_hooks_and_no_push_in_the_copy(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    root = gitwiki.sync(project, project.load()["sources"][0])
    assert root == project.repos / "_wikis" / "o__shop"
    assert run(["config", "remote.origin.pushurl"], root) == "no-push://askdb-reads-only"
    assert run(["rev-parse", "--is-shallow-repository"], root) == "true"
    assert os.devnull in sources.SAFE_GIT[1]


# --- the sync -----------------------------------------------------------------------------------------

def test_the_wiki_is_read_as_part_of_the_repository(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {
        "Home.md": "# 상점 위키\n\n주문은 하루에 두 번 모읍니다.\n",
        "Getting-Started.md": "설치 순서는 세 단계입니다.\n",
        "_Sidebar.md": "* [[Home]]\n", "_Footer.md": "바닥글\n",
        "Notes.org": "* 회의\n결정: 금요일 배포\n", "Style.textile": "h1. 글꼴\n",
        "Old.mediawiki": "== 옛 문서 ==\n", "Plain.creole": "= 크리올 =\n", "Guide.asciidoc": "= 안내\n",
        "images/flow.png": b"\x89PNG\r\n\x1a\n" + b"\0" * 40})
    project = project_of(mapped)
    model.sync(project)
    found = files_of(project)
    paths = [p for s, p in found["files"] if s == "shop"]
    for page in ("README.md", "(위키)/Home.md", "(위키)/Getting-Started.md", "(위키)/_Sidebar.md", "(위키)/_Footer.md",
                 "(위키)/Notes.org", "(위키)/Style.textile", "(위키)/Old.mediawiki", "(위키)/Plain.creole",
                 "(위키)/Guide.asciidoc"):
        assert page in paths, page
    assert ("shop", "(위키)/images/flow.png") in found["media"]
    assert "하루에 두 번" in found["text"]["(위키)/Home.md"]
    assert "금요일 배포" in found["text"]["(위키)/Notes.org"]
    state = gitwiki.describe(project, project.load()["sources"][0])
    assert state["status"] == "ok" and state["word"] == "있음" and state["pages"] == 9 and state["updated_at"]
    assert not (project.repos / "o__shop" / "(위키)").exists()  # the code's clone is not touched


def test_new_pages_come_with_the_next_sync(mapped):
    remote(mapped)
    wiki = remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    model.sync(project)
    wiki.commit({"Later.md": "나중에 쓴 쪽\n", "Home.md": None})
    wiki.push()
    model.sync(project)
    paths = [p for _, p in files_of(project)["files"]]
    assert "(위키)/Later.md" in paths and "(위키)/Home.md" not in paths


@pytest.mark.parametrize("how", ["absent", "empty"])
def test_no_wiki_does_not_fail_the_repository_and_is_asked_once_a_day(mapped, monkeypatch, how):
    remote(mapped)
    if how == "empty":  # a wiki repository with no page written
        run(["init", "--bare", "-q", "-b", "master", str(mapped / "shop.wiki.git")])
    project = project_of(mapped)
    seen = counting(monkeypatch)
    model.sync(project)
    assert [p for _, p in files_of(project)["files"]] == ["README.md"]
    source = project.load()["sources"][0]
    state = gitwiki.describe(project, source)
    assert state["status"] == "none" and state["reason"] == gitwiki.NONE_REASON
    assert seen == ["ls-remote"]
    model.sync(project)
    assert seen == ["ls-remote"]  # not again the same day
    raw = gitwiki.load_state(project, source)
    raw["checked_at"] = "2020-01-01T00:00:00"
    gitwiki._state_path(project, source).write_text(json.dumps(raw), encoding="utf-8")
    model.sync(project)
    assert seen == ["ls-remote", "ls-remote"]
    gitwiki.sync(project, source, force=True)  # 다시 확인
    assert seen == ["ls-remote"] * 3


def test_a_wiki_that_appears_is_found_by_다시_확인(mapped):
    remote(mapped)
    project = project_of(mapped)
    model.sync(project)
    source = project.load()["sources"][0]
    assert gitwiki.describe(project, source)["status"] == "none"
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    assert gitwiki.sync(project, source) is None  # within the day: not asked
    assert gitwiki.sync(project, source, force=True) is not None
    model.sync(project)
    assert "(위키)/Home.md" in [p for _, p in files_of(project)["files"]]


def test_a_denied_wiki_leaves_the_repository_read(mapped, monkeypatch):
    remote(mapped)
    project = project_of(mapped)

    def refused(args, cwd=None, timeout=0):
        raise RuntimeError("git ls-remote 실패: fatal: Authentication failed for 'https://example.test/o/shop.wiki.git/'")

    monkeypatch.setattr(gitwiki, "_git", refused)
    stats = model.sync(project)
    assert [p for _, p in files_of(project)["files"]] == ["README.md"]
    assert "shop" not in str(stats.get("failed_sources", ""))
    state = gitwiki.describe(project, project.load()["sources"][0])
    assert state["status"] == "denied" and state["word"] == "접근할 수 없음" and state["reason"] == "권한"


def test_an_error_on_update_keeps_the_last_pages(mapped, monkeypatch):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    model.sync(project)

    def offline(args, cwd=None, timeout=0):
        raise RuntimeError("git fetch 실패: fatal: unable to access: Could not resolve host: example.test")

    monkeypatch.setattr(gitwiki, "_git", offline)
    model.sync(project)
    assert "(위키)/Home.md" in [p for _, p in files_of(project)["files"]]
    state = gitwiki.describe(project, project.load()["sources"][0])
    assert state["status"] == "error" and state["stale"] and state["pages"] == 1


def test_a_wiki_gone_on_the_server_is_not_read_any_more(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    model.sync(project)
    from askdb import osdep

    osdep.rmtree(mapped / "shop.wiki.git")
    model.sync(project)
    assert [p for _, p in files_of(project)["files"]] == ["README.md"]
    assert not (project.repos / "_wikis" / "o__shop").exists()


def test_a_wiki_too_big_is_not_kept(mapped, monkeypatch):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n" * 200})
    project = project_of(mapped)
    monkeypatch.setattr(gitwiki, "MAX_BYTES", 10)
    model.sync(project)
    assert [p for _, p in files_of(project)["files"]] == ["README.md"]
    state = gitwiki.describe(project, project.load()["sources"][0])
    assert state["status"] == "error" and "너무 큽니다" in state["reason"]


def test_an_existing_repository_gets_its_wiki_without_a_new_clone(mapped, monkeypatch):
    remote(mapped)
    project = project_of(mapped)
    source = project.load()["sources"][0]
    sources.resolve(project, source)  # as an earlier version left it: the code's clone only
    before = os.stat(project.repos / "o__shop" / ".git").st_ino
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    calls = []
    real = sources.git
    monkeypatch.setattr(sources, "git", lambda args, **kw: calls.append(args[0]) or real(args, **kw))
    model.sync(project)
    assert "(위키)/Home.md" in [p for _, p in files_of(project)["files"]]
    assert os.stat(project.repos / "o__shop" / ".git").st_ino == before
    assert calls.count("clone") == 1  # the wiki's


def test_the_switch_turns_the_wiki_off_for_one_source(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    model.sync(project)
    entry = gitwiki.set_fetch(project, "shop", False)
    assert entry["wiki"] is False
    model.sync(project)
    assert [p for _, p in files_of(project)["files"]] == ["README.md"]
    assert gitwiki.describe(project, project.load()["sources"][0]) == {"status": "off", "word": "받지 않음",
                                                                       "fetch": False}
    assert "wiki" not in gitwiki.set_fetch(project, "shop", True)
    model.sync(project)
    assert "(위키)/Home.md" in [p for _, p in files_of(project)["files"]]
    with pytest.raises(SystemExit):
        gitwiki.set_fetch(project, "nothing", True)


def test_removing_the_source_removes_the_wiki_copy(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n"})
    project = project_of(mapped)
    model.sync(project)
    assert (project.repos / "_wikis" / "o__shop" / "Home.md").is_file()
    sources.remove(project, "shop")
    assert not (project.repos / "_wikis" / "o__shop").exists()
    assert not (project.repos / "_wikis" / "o__shop.json").exists()


def test_exclude_and_include_apply_to_wiki_paths(mapped):
    remote(mapped, files={"README.md": "x\n", "docs/a.md": "a\n"})
    remote(mapped, "shop.wiki", {"Home.md": "# Home\n", "Draft.md": "초안\n"})
    project = project_of(mapped)
    config = project.load()
    config["sources"][0]["exclude"] = ["(위키)/Draft.md"]
    project.save(config)
    model.sync(project)
    paths = [p for _, p in files_of(project)["files"]]
    assert "(위키)/Home.md" in paths and "(위키)/Draft.md" not in paths


def test_a_wiki_picture_is_found_where_the_screen_asks(mapped):
    remote(mapped)
    remote(mapped, "shop.wiki", {"Home.md": "x\n", "images/a.png": b"\x89PNG\r\n\x1a\n"})
    project = project_of(mapped)
    model.sync(project)
    source = project.load()["sources"][0]
    root, rel = gitwiki.split(project, source, "(위키)/images/a.png")
    assert (root / rel).is_file()
    assert gitwiki.split(project, source, "images/a.png") is None
    assert gitwiki.split(project, {"type": "folder", "path": "/x"}, "(위키)/a.png") is None


def test_page_titles_and_extensions():
    assert gitwiki.title_of("(위키)/Getting-Started.md") == "Getting Started"
    assert gitwiki.title_of("Home.md") == "Home"
    for ext in (".org", ".textile", ".mediawiki", ".wiki", ".creole", ".markdown", ".asciidoc"):
        assert ext in ingest.TEXT_EXT
    from askdb import wiki_build

    for ext in (".org", ".textile", ".mediawiki", ".creole", ".markdown", ".asciidoc"):
        assert ext in wiki_build.EXTENSIONS


def test_a_local_or_unknown_address_has_no_wiki_and_no_network(tmp_path, monkeypatch):
    project = Project(tmp_path / "p")
    calls = counting(monkeypatch)
    source = {"name": "s", "type": "github", "url": "file:///tmp/x.git", "dir": "x"}
    assert gitwiki.sync(project, source) is None and calls == []
    assert gitwiki.describe(project, source)["reason"] == gitwiki.UNSUPPORTED_REASON
    assert gitwiki.describe(project, {"type": "folder"}) is None
