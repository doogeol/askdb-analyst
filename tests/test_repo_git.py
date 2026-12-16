"""Repository analytics, git side (design repo-analytics §8.1): argument shaping, stdin rule,
the stream parser. Offline: every repository is made in tmp_path and served as file://."""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

import gitfix
from gitfix import Remote, run
from askdb import repo_git, sources

HEX = "a" * 40
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell / file modes")


@pytest.fixture(autouse=True)
def own_git_config(monkeypatch):
    """askdb's own git calls too must not see the developer's configuration."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def ident(name: str, email: str) -> dict:
    return {"id": "id:" + email, "domain": email.rpartition("@")[2]}


def shallow_clone(remote: Remote, dest: Path, depth: int) -> Path:
    sources.git(["clone", "-c", sources.NO_PUSH, "--depth", str(depth), "--no-recurse-submodules",
                 "--no-tags", "--", remote.url, str(dest)])
    return dest


def rows_of(root: Path, ref: str = "HEAD", shallow: set | None = None) -> list[dict]:
    """Every commit reachable from `ref`, parents first, as read_commits parses them."""
    hashes = repo_git.new_hashes(root, [run(["rev-parse", ref], root)], [])
    return list(repo_git.read_commits(root, hashes, shallow or set(), ident))


def by_message(rows: list[dict]) -> dict:
    return {r["subject"]: r for r in rows}


@pytest.fixture
def shop(tmp_path) -> Remote:
    """main (2 commits), dev (1), `feature/한글#1` (2); all pushed."""
    remote = Remote(tmp_path)
    remote.commit({"app.py": "print(1)\n", "README.md": "# shop\n"}, "first")
    remote.commit({"app.py": "print(1)\nprint(2)\n"}, "second")
    remote.branch("dev")
    remote.branch("feature/한글#1")
    remote.commit({"dev.py": "x = 1\n"}, "on dev", branch="dev")
    remote.commit({"f1.py": "y = 1\n"}, "f one", branch="feature/한글#1")
    remote.commit({"f2.py": "y = 2\n"}, "f two", branch="feature/한글#1")
    remote.checkout("main")
    remote.push_all()
    return remote


# 1, 3 -------------------------------------------------------------------------------------------

def test_all_branches_fetched_from_a_single_branch_shallow_clone(shop, tmp_path):
    root = shallow_clone(shop, tmp_path / "clone", 2)
    assert set(repo_git.heads(root)[0]) == {"main"}  # a shallow clone is single-branch
    repo_git.fetch_all(root, {"history": "all"})
    found, seen = repo_git.heads(root)
    assert set(found) == {"main", "dev", "feature/한글#1"} and seen == 3  # Korean and "#": data
    assert found["dev"][0] == shop.sha("dev")
    assert not (root / ".git" / "shallow").exists()
    assert repo_git.heads(root, ["dev"])[0].keys() == {"dev"}


def test_branch_names_are_data_not_arguments(tmp_path):
    for bad in ("a..b", "-x", "a b", "feature/한글#1", "x/", "x.lock", "a//b", "a@{1}", ""):
        assert not repo_git.valid_branch(bad), bad
    assert repo_git.valid_branch("release/1.2") and repo_git.valid_branch("main")
    args = repo_git.fetch_args(tmp_path, {}, ["main", "release/1.2"])
    assert args[-2:] == ["+refs/heads/main:refs/remotes/origin/main",
                         "+refs/heads/release/1.2:refs/remotes/origin/release/1.2"]
    for bad in (["--upload-pack=x"], ["a b"], ["feature/한글#1"]):
        with pytest.raises(ValueError):
            repo_git.fetch_args(tmp_path, {}, bad)


# 2 ----------------------------------------------------------------------------------------------

def test_unshallow_is_passed_once(shop, tmp_path):
    root = shallow_clone(shop, tmp_path / "clone", 1)
    assert "--unshallow" in repo_git.fetch_args(root, {"history": "all"}, None)
    repo_git.fetch_all(root, {"history": "all"})
    assert "--unshallow" not in repo_git.fetch_args(root, {"history": "all"}, None)
    repo_git.fetch_all(root, {"history": "all"})  # git would refuse --unshallow on a complete clone
    assert len(repo_git.heads(root)[0]) == 3


def test_fetch_args_by_history_and_tags(tmp_path):
    assert repo_git.fetch_args(tmp_path, {"history": {"last": 5}}, None)[5:7] == ["--depth", "5"]
    assert "--shallow-since=2024-01-01" in repo_git.fetch_args(tmp_path, {"history": {"since": "2024-01-01"}}, None)
    plain = repo_git.fetch_args(tmp_path, {"history": "all"}, None)
    assert plain[:6] == ["fetch", "--no-tags", "--no-recurse-submodules", "--prune", "--progress", "origin"]
    assert plain[-1] == "+refs/heads/*:refs/remotes/origin/*"
    with_tags = repo_git.fetch_args(tmp_path, {"history": "all", "tags": True}, None)
    assert "--no-tags" not in with_tags and with_tags[-1] == "+refs/tags/*:refs/tags/*"
    for bad in ("2024-13-01", "2024-1-1", "x; rm -rf", "2024-01-01\n--upload-pack=x", ""):
        with pytest.raises(ValueError):
            repo_git.fetch_args(tmp_path, {"history": {"since": bad}}, None)
    for bad in (0, -1, "5", True):
        with pytest.raises(ValueError):
            repo_git.fetch_args(tmp_path, {"history": {"last": bad}}, None)


# 4, 5 -------------------------------------------------------------------------------------------

@POSIX
def test_rename_copy_delete_binary_and_mode_change(tmp_path):
    remote = Remote(tmp_path)
    old = "".join(f"line {i}\n" for i in range(10))
    remote.commit({"a.txt": "one\ntwo\nthree\n", "old.txt": old, "bin.dat": b"\0\1\2", "run.sh": "echo\n"}, "base")
    remote.commit({"old.txt": None, "dir/new.txt": old + "extra\n"}, "rename")
    remote.commit({"copy.txt": "one\ntwo\nthree\n"}, "copy")
    remote.commit({"a.txt": None}, "delete")
    remote.commit({"bin.dat": b"\0\1\2\3\4"}, "binary")
    os.chmod(remote.work / "run.sh", 0o755)
    remote.commit({}, "mode")
    rows = by_message(rows_of(remote.work))
    base = rows["base"]
    assert [f["change"] for f in base["files"]] == ["A"] * 4 and base["parents"] == []
    assert (base["files_changed"], base["additions"], base["deletions"]) == (4, 14, 0)  # binary adds 0 lines
    rename = rows["rename"]["files"]
    assert len(rename) == 1 and rename[0]["change"] == "R"
    assert (rename[0]["old_path"], rename[0]["path"]) == ("old.txt", "dir/new.txt")
    assert (rename[0]["additions"], rename[0]["deletions"], rename[0]["folder"]) == (1, 0, "dir")
    # Without -C a copy is just an added file (git is not asked to look for copies).
    copy = rows["copy"]["files"]
    assert [(f["change"], f["old_path"], f["path"], f["additions"]) for f in copy] == [("A", None, "copy.txt", 3)]
    assert [(f["change"], f["deletions"]) for f in rows["delete"]["files"]] == [("D", 3)]
    binary = rows["binary"]["files"][0]
    assert binary["is_binary"] and binary["additions"] is None and binary["deletions"] is None
    assert (rows["binary"]["files_changed"], rows["binary"]["additions"]) == (1, 0)
    mode = rows["mode"]["files"]
    assert [(f["change"], f["path"], f["additions"], f["deletions"]) for f in mode] == [("M", "run.sh", 0, 0)]


def test_copy_status_is_parsed_when_git_reports_it(tmp_path):
    """-C is not used, but a `C` entry (two paths) must still parse."""
    tail = (b"\n:100644 100644 " + b"1" * 40 + b" " + b"2" * 40 + b" C100\0a.py\0b.py\0"
            + b"3\t1\t\0a.py\0b.py\0")
    assert repo_git.entries(tail, True) == [("C", "b.py", "a.py", 3, 1)]


# 6, 7 -------------------------------------------------------------------------------------------

def test_empty_and_root_commit(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"x.py": "1\n", "docs/y.md": "z\n"}, "root")
    remote.commit({}, "empty")
    rows = by_message(rows_of(remote.work))
    root, empty = rows["root"], rows["empty"]
    assert root["parents"] == [] and not root["is_merge"] and not root["is_boundary"]
    assert {f["path"]: f["change"] for f in root["files"]} == {"x.py": "A", "docs/y.md": "A"}
    assert (root["files_changed"], root["additions"]) == (2, 2)
    assert (empty["files_changed"], empty["additions"], empty["deletions"], empty["files"]) == (0, 0, 0, [])
    assert empty["parents"] == [root["commit_sha"]]


def test_merge_has_no_file_rows_and_null_totals_and_octopus_has_three_parents(tmp_path):
    remote = Remote(tmp_path)
    base = remote.commit({"a.py": "1\n"}, "base")
    for name in ("one", "two"):
        remote.branch(name)
        remote.commit({f"{name}.py": "1\n"}, name, branch=name)
    remote.commit({"main.py": "1\n"}, "main work", branch="main")
    merged = remote.merge("one", "merge one")
    octopus = remote.merge("two", "merge two")
    rows = by_message(rows_of(remote.work))
    first = rows["merge one"]
    assert first["commit_sha"] == merged and first["is_merge"] and len(first["parents"]) == 2
    assert first["files"] == [] and first["files_changed"] is None and first["additions"] is None
    assert not first["files_truncated"]
    assert rows["merge two"]["commit_sha"] == octopus
    # Octopus: one branch point, three parents.
    remote.branch("three", base)
    remote.commit({"three.py": "1\n"}, "three", branch="three")
    remote.branch("four", base)
    remote.commit({"four.py": "1\n"}, "four", branch="four")
    remote.checkout("main")
    remote.merge(["three", "four"], "octopus")
    octo = by_message(rows_of(remote.work))["octopus"]
    assert len(octo["parents"]) == 3 and octo["is_merge"] and octo["files"] == [] and octo["additions"] is None


# 8 ----------------------------------------------------------------------------------------------

@POSIX
def test_z_records_with_tab_newline_and_quote_in_paths(tmp_path):
    remote = Remote(tmp_path)
    names = ["a\tb.txt", "line\nbreak.txt", 'quo"te.txt', "한글 경로/파일.py", "x\\y.txt"]
    remote.commit({n: "x\n" for n in names}, "odd names")
    remote.commit({"a\tb.txt": None, "t\tab2.txt": "x\n"}, "odd rename")
    rows = by_message(rows_of(remote.work))
    assert sorted(f["path"] for f in rows["odd names"]["files"]) == sorted(names)
    assert all(f["additions"] == 1 for f in rows["odd names"]["files"])
    renamed = rows["odd rename"]["files"]
    assert {(f["change"], f["path"], f["old_path"]) for f in renamed} == {("R", "t\tab2.txt", "a\tb.txt")}
    assert rows["odd rename"]["files_changed"] == 1


# 9 ----------------------------------------------------------------------------------------------

def test_boundary_commit_is_not_counted(tmp_path):
    remote = Remote(tmp_path)
    for i in range(6):
        remote.commit({f"f{i}.py": "1\n"}, f"c{i}")
    remote.push("main")
    root = shallow_clone(remote, tmp_path / "clone", 3)
    shallow = repo_git.shallow_set(root)
    assert len(shallow) == 1
    rows = by_message(rows_of(root, shallow=shallow))
    assert set(rows) == {"c3", "c4", "c5"}
    boundary = rows["c3"]
    assert boundary["is_boundary"] and boundary["files"] == [] and boundary["files_changed"] is None
    assert boundary["additions"] is None and boundary["deletions"] is None
    assert [rows[m]["files_changed"] for m in ("c4", "c5")] == [1, 1] and not rows["c5"]["is_boundary"]
    # Regression note: plain `git log --numstat` makes the edge commit look like it added the whole tree.
    shown = run(["log", "-1", "--numstat", "--format=", boundary["commit_sha"]], root).splitlines()
    assert len(shown) == 4 != 1


# 10 ---------------------------------------------------------------------------------------------

def test_mailmap_is_applied(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({".mailmap": "Kim Chulsoo <kim.real@example.test> Kim <kim@example.test>\n"}, "map")
    remote.commit({"a.py": "1\n"}, "work")
    calls = []

    def recording(name, email):
        calls.append((name, email))
        return ident(name, email)

    hashes = repo_git.new_hashes(remote.work, [remote.sha()], [])
    rows = list(repo_git.read_commits(remote.work, hashes, set(), recording))
    assert {r["author"] for r in rows} == {"Kim Chulsoo"} and rows[0]["author_id"] == "id:kim.real@example.test"
    assert ("Kim Chulsoo", "kim.real@example.test") in calls
    assert all(email != "kim@example.test" for _, email in calls)
    assert not any("example.test" in str(v) for r in rows for k, v in r.items()
                   if k in ("author", "committer", "subject", "body"))  # no address is kept by the parser


# 11, 12 -----------------------------------------------------------------------------------------

@pytest.fixture
def recorded(monkeypatch):
    """Every argument list given to the wrapper; the real functions still run."""
    calls, real_git, real_stream = [], sources.git, sources.git_stream

    def git(args, *rest, **kwargs):
        calls.append(list(args))
        return real_git(args, *rest, **kwargs)

    def stream(args, *rest, **kwargs):
        calls.append(list(args))
        return real_stream(args, *rest, **kwargs)

    monkeypatch.setattr(sources, "git", git)
    monkeypatch.setattr(sources, "git_stream", stream)
    return calls


def test_stdin_and_revisions_accept_only_hashes(shop, recorded):
    root = shop.work
    sha = shop.sha()
    for bad in ("--all", "HEAD", "main", sha.upper(), sha[:7], sha + "\n--all", "^" + sha, "", HEX + " "):
        for heads, exclude in (([bad], []), ([sha], [bad])):
            with pytest.raises(ValueError):
                repo_git.new_hashes(root, heads, exclude)
        with pytest.raises(ValueError):
            repo_git.read_commits(root, [bad], set(), ident)  # refused at the call, before any iteration
        with pytest.raises(ValueError):
            repo_git.is_ancestor(root, bad, sha)
        with pytest.raises(ValueError):
            repo_git.is_ancestor(root, sha, bad)
    assert recorded == []  # git was never called


def test_git_calls_are_shaped(shop, tmp_path, recorded):
    clone = shallow_clone(shop, tmp_path / "clone", 1)
    recorded.clear()  # the clone above is the product's own and is checked by sources
    repo_git.default_branch(shop.url)
    repo_git.remote_heads(shop.url, ["main", "x"])
    repo_git.fetch_all(clone, {"history": "all"})
    repo_git.fetch_all(clone, {"history": {"last": 3}}, ["main", "dev"])
    found, _ = repo_git.heads(clone)
    old = shop.sha("main~1")
    repo_git.classify(clone, {"main": old, "gone": HEX}, {n: s for n, (s, _) in found.items()})
    hashes = repo_git.new_hashes(clone, [found["main"][0]], [old])
    assert len(hashes) == 1
    list(repo_git.read_commits(clone, hashes, set(), ident))
    list(repo_git.read_commits(clone, hashes, set(), ident))
    kinds = {c[0] for c in recorded}
    assert kinds == {"ls-remote", "fetch", "for-each-ref", "log"}
    for args in recorded:
        assert repo_git.git_calls_ok(args), args
        assert args[0] in sources.READ_ONLY
    assert sources.READ_ONLY == {"clone", "fetch", "ls-remote", "log", "reset", "diff", "for-each-ref", "ls-tree",
                                 "cat-file"}
    # And the guard itself.
    for bad in (["fetch", "--upload-pack=x"], ["log", "--output=f"], ["log", "-c", "x=y"],
                ["clone", "--receive-pack=x"], ["log", "--exec=x"], ["log", "--config", "a"]):
        assert not repo_git.git_calls_ok(bad)
    assert repo_git.git_calls_ok(["log", "--format=%H", "--"])


def test_hostile_argument_lists_never_reach_git(tmp_path, recorded):
    with pytest.raises(RuntimeError):
        repo_git._git(["log", "--output=x"], tmp_path)
    with pytest.raises(RuntimeError):
        repo_git._stream(["fetch", "-c", "core.sshCommand=x"], tmp_path)
    assert recorded == []


# 13 ---------------------------------------------------------------------------------------------

def test_lfs_and_submodule_entries_are_never_fetched(tmp_path):
    """git-lfs is not installed on this machine, so for LFS only the environment is asserted."""
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "base")
    (remote.work / ".gitmodules").write_text('[submodule "lib"]\n\tpath = vendor/lib\n'
                                             "\turl = https://example.internal/lib.git\n")
    remote.git("add", ".gitmodules")
    remote.git("update-index", "--add", "--cacheinfo", f"160000,{HEX},vendor/lib")
    remote.git("commit", "-qm", "submodule")
    remote.push("main")
    assert sources.git_env()["GIT_LFS_SKIP_SMUDGE"] == "1"
    clone = tmp_path / "clone"
    sources.git(["clone", "-c", sources.NO_PUSH, "--no-recurse-submodules", "--no-tags", "--",
                 remote.url, str(clone)])
    assert not (clone / ".git" / "modules").exists()
    assert (clone / "vendor" / "lib").is_dir() and not list((clone / "vendor" / "lib").iterdir())
    assert "example.internal" in (clone / ".gitmodules").read_text()
    repo_git.fetch_all(clone, {"history": "all"})
    assert not (clone / ".git" / "modules").exists()
    entry = by_message(rows_of(clone))["submodule"]["files"]
    assert [(f["path"], f["change"]) for f in entry] == [(".gitmodules", "A"), ("vendor/lib", "A")]


# 15 ---------------------------------------------------------------------------------------------

def test_hostile_message_cannot_split_or_pollute_records(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "before")
    body = (f"first line\n\x1e{HEX}\x1f\x07\x1b[31mred\x1b[0m\n\x1f\x1e more\x01\n"
            'password = "hunter22"\n' + "x" * 6000)
    remote.commit({"b.py": "1\n"}, "hostile subject\n\n" + body)
    remote.commit({"c.py": "1\n"}, "after")
    rows = rows_of(remote.work)
    assert [r["subject"] for r in rows] == ["before", "hostile subject", "after"]
    hostile = rows[1]
    for char in ("\x1e", "\x1f", "\x07", "\x1b", "\x01"):
        assert char not in hostile["body"]
    assert "red" in hostile["body"] and "hunter22" not in hostile["body"]
    assert len(hostile["body"]) <= repo_git.BODY_MAX and hostile["body"].endswith(repo_git.CUT)
    assert [r["files"][0]["path"] for r in rows] == ["a.py", "b.py", "c.py"]


def test_clean_and_path_parts():
    assert repo_git.clean("a\x00b\x1ec\x1fd\te\nf\r\x7f", 100) == "abcd\te\nf"
    assert repo_git.clean("x" * 20, 10) == "x" * (10 - len(repo_git.CUT)) + repo_git.CUT
    assert repo_git.clean_name("fe\x00at\nure/한글#1" + "x" * 300) == ("feature/한글#1" + "x" * 300)[:200]
    assert repo_git.path_parts("src/app/Main.JAVA") == ("src/app", "src", ".java", "Java")
    assert repo_git.path_parts("README.md") == ("", "", ".md", "Markdown")
    assert repo_git.path_parts("ci/Dockerfile") == ("ci", "ci", "", "Dockerfile")
    assert repo_git.path_parts("a/b/Makefile")[3] == "Makefile"
    assert repo_git.path_parts("a/data.xyz")[3] == "기타" and repo_git.path_parts(".gitignore")[2:] == ("", "기타")
    assert len(repo_git.LANGUAGES) >= 55


def test_commit_fields_and_dates(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "Fix it\n\nwhy\n", date="2024-03-05T23:30:00+09:00", author=("Lee", "lee@example.test"))
    row = rows_of(remote.work)[0]
    assert (row["subject"], row["body"]) == ("Fix it", "why")
    assert str(row["committed_at"]) == "2024-03-05 14:30:00" and str(row["committed_local"]) == "2024-03-05 23:30:00"
    assert row["authored_at"] == row["committed_at"]
    assert (row["author"], row["committer"], row["author_domain"]) == ("Lee", "Lee", "example.test")
    assert row["committer_id"] == "id:lee@example.test"


def test_strip_emails_masks_every_address_in_the_text_fields(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "Fix for lee@example.test\n\nbody\n\nSigned-off-by: Kim <kim@example.test>\n",
                  author=("lee@example.test", "lee@example.test"))
    hashes = repo_git.new_hashes(remote.work, [remote.sha()], [])
    plain = list(repo_git.read_commits(remote.work, hashes, set(), ident))[0]
    assert "kim@example.test" in plain["body"] and plain["author"] == "lee@example.test"
    masked = list(repo_git.read_commits(remote.work, hashes, set(), ident, strip_emails=True))[0]
    assert repo_git.MASKED in masked["body"] and repo_git.MASKED in masked["subject"]
    assert masked["author"] == masked["committer"] == repo_git.MASKED
    assert not any("@example.test" in str(v) for k, v in masked.items() if k in ("author", "committer", "subject", "body"))


def test_mask_emails_covers_angle_and_bare_addresses():
    for text in ("Kim <kim@devbox>", "<u@host.(none)>", "by kim@localhost today", "a <x@y.example.test> b",
                 "kim@example.test"):
        assert "@" not in repo_git.mask_emails(text), text
    assert repo_git.mask_emails("Kim <kim@devbox> wrote") == f"Kim {repo_git.MASKED} wrote"
    assert repo_git.mask_emails("by kim@localhost today") == f"by {repo_git.MASKED} today"
    for plain in ("Fix the (parser) <tag> for v1.2", "no address here", "a < b and c > d"):
        assert repo_git.mask_emails(plain) == plain


def test_auth_is_only_what_git_says_about_logins():
    for text in ("fatal: Authentication failed for 'https://x'", "fatal: could not read Username for 'https://x'",
                 "git@x: Permission denied (publickey).", "error: The requested URL returned error: 403",
                 "fatal: unable to access 'https://x/': The requested URL returned error: 401",
                 "remote: HTTP 403", "fatal: HTTP 401 Unauthorized", "403 Forbidden",
                 "fatal: could not read Password: terminal prompts disabled"):
        assert repo_git.AUTH.search(text), text
    for text in ("fatal: unable to access 'https://x/': 404 Not Found, 4013 objects",
                 "error: cannot open .git/objects/pack/x: Permission denied",
                 "fatal: pack has 4010 objects"):
        assert not repo_git.AUTH.search(text), text


def test_many_files_keep_exact_totals(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_git, "MAX_FILES", 3)
    remote = Remote(tmp_path)
    remote.commit({f"f{i}.py": "1\n2\n" for i in range(5)}, "wide")
    row = rows_of(remote.work)[0]
    assert (row["files_changed"], row["additions"], row["files_truncated"], len(row["files"])) == (5, 10, True, 3)


# classification and the remote --------------------------------------------------------------------

def test_classify_after_create_advance_rewrite_and_delete(shop, tmp_path):
    clone = tmp_path / "clone"
    run(["clone", "-q", shop.url, str(clone)])
    stored = {n: s for n, (s, _) in repo_git.heads(clone)[0].items()}
    assert repo_git.remote_heads(shop.url) == stored
    assert repo_git.default_branch(shop.url) == "main"
    shop.commit({"m.py": "1\n"}, "more main", branch="main")
    shop.push("main")
    shop.branch("fresh")
    shop.push("fresh")
    shop.delete_remote_branch("dev")
    shop.checkout("feature/한글#1")
    shop.git("reset", "-q", "--hard", "HEAD~1")
    shop.commit({"f9.py": "9\n"}, "f rewritten")
    shop.push("feature/한글#1", force=True)
    assert set(repo_git.remote_heads(shop.url, ["main", "fresh", "nope"])) == {"main", "fresh"}
    repo_git.fetch_all(clone, {"history": "all"})
    current = {n: s for n, (s, _) in repo_git.heads(clone)[0].items()}
    verdict = repo_git.classify(clone, stored, current)
    assert verdict == {"main": "advanced", "fresh": "created", "feature/한글#1": "rewritten", "dev": "deleted"}
    assert repo_git.classify(clone, current, current) == dict.fromkeys(current, "same")
    assert repo_git.is_ancestor(clone, HEX, current["main"]) is None
    assert repo_git.is_ancestor(clone, current["main"], stored["main"]) is False
    new = repo_git.new_hashes(clone, [current["main"], current["fresh"]], [stored["main"]])
    assert new == [current["main"]] and len(set(new)) == 1


def test_new_hashes_lists_only_unknown_commits_parents_first(tmp_path):
    remote = Remote(tmp_path)
    first = remote.commit({"a": "1"}, "one")
    remote.commit({"b": "1"}, "two")
    head = remote.commit({"c": "1"}, "three")
    assert len(repo_git.new_hashes(remote.work, [head], [])) == 3
    both = repo_git.new_hashes(remote.work, [head, head], [first, first])
    assert both == [run(["rev-parse", "HEAD~1"], remote.work), head]
    assert repo_git.new_hashes(remote.work, [], [first]) == []


# 14 ---------------------------------------------------------------------------------------------

def test_shallow_since_with_nothing_newer_fails_for_the_caller_to_word(shop, tmp_path):
    root = shallow_clone(shop, tmp_path / "clone", 1)
    with pytest.raises(RuntimeError, match="실패"):
        repo_git.fetch_all(root, {"history": {"since": "2999-01-01"}})


# 16 ---------------------------------------------------------------------------------------------

@pytest.fixture
def popens(monkeypatch):
    """The processes git_stream starts."""
    made, real = [], subprocess.Popen

    def popen(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(subprocess, "Popen", popen)
    return made


def big_repository(tmp_path) -> Remote:
    remote = Remote(tmp_path)
    remote.git("commit", "--allow-empty", "-q", "-F", "-", input=("line of text\n" * 700_000))  # about 9 MB
    return remote


def test_stream_check_raising_kills_the_process_and_propagates(tmp_path, popens):
    remote = big_repository(tmp_path)

    class Stop(Exception):
        pass

    def check():
        raise Stop

    chunks = sources.git_stream(["log", "-1", "--format=%B"], remote.work, check=check)
    assert len(next(chunks)) <= 65536
    time.sleep(1.1)
    with pytest.raises(Stop):
        next(chunks)
    assert popens[0].poll() is not None  # gone, not left blocked on a full pipe


def test_stream_stops_the_process_when_the_consumer_stops(tmp_path, popens):
    remote = big_repository(tmp_path)
    chunks = sources.git_stream(["log", "-1", "--format=%B"], remote.work)
    next(chunks)
    chunks.close()
    assert popens[0].poll() is not None
    assert sum(map(len, sources.git_stream(["log", "-1", "--format=%B"], remote.work))) > 8_000_000


def test_stream_nonzero_exit_raises_with_stderr(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a": "1"}, "x")
    with pytest.raises(RuntimeError, match=r"git log 실패: .*(bad object|unknown revision|bad revision)"):
        list(sources.git_stream(["log", "-1", HEX, "--"], remote.work))
    with pytest.raises(RuntimeError, match="허용하지 않는"):
        sources.git_stream(["push", "origin"], remote.work)


def silent_git(tmp_path, monkeypatch, script: str) -> None:
    fake = tmp_path / "fakegit"
    fake.write_text("#!/bin/sh\n" + script)
    fake.chmod(0o755)
    monkeypatch.setattr(sources.osdep, "which", lambda name: str(fake))


@POSIX
def test_stream_stall_and_limit_kill_the_tree(tmp_path, monkeypatch, popens):
    silent_git(tmp_path, monkeypatch, "sleep 30\n")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match=r"git log 응답 없음\(1초\)"):
        list(sources.git_stream(["log"], tmp_path, stall=1))
    assert time.monotonic() - started < 10 and popens[0].poll() is not None
    silent_git(tmp_path, monkeypatch, "while true; do echo x; sleep 0.2; done\n")
    with pytest.raises(RuntimeError, match="git log 시간 초과"):
        list(sources.git_stream(["log"], tmp_path, stall=30, limit=1.5))
    assert popens[1].poll() is not None


@POSIX
def test_stream_large_stdin_does_not_deadlock_and_progress_is_parsed(tmp_path, monkeypatch):
    silent_git(tmp_path, monkeypatch,
               "cat >/dev/null\nprintf 'Receiving objects:  45%% (450/1000)\\rReceiving objects: 100%% (1000/1000)\\n' >&2\n"
               "printf 'out'\n")
    seen = []
    out = b"".join(sources.git_stream(["log"], tmp_path, input=b"0" * 5_000_000,
                                      progress=lambda stage, percent: seen.append((stage, percent))))
    assert out == b"out" and seen == [("Receiving objects", 45), ("Receiving objects", 100)]


def test_git_takes_input_as_text_or_bytes(shop):
    sha = shop.sha()
    assert sources.git(["log", "--no-walk", "--stdin", "--format=%H"], cwd=shop.work, input=sha + "\n").strip() == sha
    assert sources.git(["log", "--no-walk", "--stdin", "--format=%H"], cwd=shop.work,
                       input=(sha + "\n").encode()).strip() == sha


def test_partial_clone_falls_back_to_names_without_counts(tmp_path):
    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n2\n", "b/c.txt": "x\n"}, "one")
    remote.commit({"a.py": "1\n2\n3\n"}, "two")
    remote.push("main")
    run(["config", "uploadpack.allowFilter", "true"], remote.bare)
    clone = tmp_path / "partial"
    run(["clone", "-q", "--filter=blob:none", "--no-checkout", remote.url, str(clone)])
    assert repo_git.partial_clone(clone)
    rows = by_message(rows_of(clone))
    one, two = rows["one"], rows["two"]
    assert (one["files_changed"], one["additions"], one["deletions"]) == (2, None, None)
    assert {(f["path"], f["change"], f["additions"], f["is_binary"]) for f in one["files"]} == {
        ("a.py", "A", None, False), ("b/c.txt", "A", None, False)}
    assert [(f["path"], f["change"]) for f in two["files"]] == [("a.py", "M")] and two["files_changed"] == 1
    complete = tmp_path / "complete"
    run(["clone", "-q", remote.url, str(complete)])
    assert not repo_git.partial_clone(complete)
    assert by_message(rows_of(complete))["two"]["additions"] == 1


# --- R2: trees and blobs ---------------------------------------------------------------------------

def _blob_sha(remote: Remote, path: str) -> str:
    return remote.git("rev-parse", f"HEAD:{path}")


@POSIX
def test_tree_gives_modes_sizes_and_odd_paths_as_data(tmp_path, recorded):
    remote = Remote(tmp_path)
    remote.commit({"app.py": "print(1)\n", "run.sh": "echo\n", "dir/sub/x.md": "# x\n",
                   "tab\there.txt": "t\n", "new\nline.txt": "n\n", "한글.py": "k\n"}, "files")
    (remote.work / "run.sh").chmod(0o755)
    os.symlink("app.py", remote.work / "link")
    remote.commit({}, "exec and link")
    remote.git("update-index", "--add", "--cacheinfo", f"160000,{HEX},vendor/lib")
    remote.git("commit", "-q", "-m", "submodule")  # a gitlink: `add -A` would drop it (no folder)
    recorded.clear()
    found = {path: (mode, blob, size) for mode, blob, size, path in repo_git.tree(remote.work, remote.sha())}
    assert recorded == [["ls-tree", "-r", "-l", "-z", remote.sha()]]
    assert repo_git.git_calls_ok(recorded[0])
    assert set(found) == {"app.py", "run.sh", "dir/sub/x.md", "tab\there.txt", "new\nline.txt", "한글.py", "link",
                          "vendor/lib"}
    assert found["app.py"] == ("file", _blob_sha(remote, "app.py"), 9)
    assert found["run.sh"][0] == "exec" and found["run.sh"][2] == 5
    assert found["link"] == ("link", _blob_sha(remote, "link"), len("app.py"))
    assert found["vendor/lib"] == ("submodule", HEX, None)
    assert found["tab\there.txt"][2] == 2 and found["new\nline.txt"][2] == 2 and found["한글.py"][2] == 2


def test_tree_cuts_long_paths_and_refuses_what_is_not_a_hash(tmp_path):
    long = "d/" + "x" * 1200 + ".py"
    record = f"100644 blob {HEX} {'12':>7}\t{long}".encode()
    assert repo_git._tree_entry(record) == ("file", HEX, 12, long[:repo_git.PATH_MAX])
    assert repo_git._tree_entry(f"040000 tree {HEX}       -\td".encode()) is None
    assert repo_git._tree_entry(f"100664 blob {HEX} {'3':>7}\ta".encode())[0] == "file"  # an odd mode is a file
    assert repo_git._tree_entry(f"160000 commit {HEX}       -\tlib".encode()) == ("submodule", HEX, None, "lib")
    with pytest.raises(RuntimeError):
        repo_git._tree_entry(b"100644 blob nothing")
    remote = Remote(tmp_path)
    remote.commit({"short.py": "1\n"}, "one")
    for bad in ("HEAD", "--all", HEX[:7], HEX + "\n", ""):
        with pytest.raises(ValueError):
            repo_git.tree(remote.work, bad)  # refused at the call, before git runs


def test_blobs_count_lines_binary_lfs_and_skip_what_is_missing(tmp_path, monkeypatch):
    remote = Remote(tmp_path)
    lfs = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 123\n"
    files = {"two.txt": "a\nb\n", "no_newline.txt": "a\nb", "empty.txt": "", "bin.dat": b"ab\0cd\n",
             "late_nul.txt": b"a" * 9000 + b"\0\n", "lfs.bin": lfs, "huge.txt": "x\n" * 150_000,
             "한글.txt": "가\n나\n다\n"}
    remote.commit(files, "blobs")
    shas = {name: _blob_sha(remote, name) for name in files}
    items = [(sha, len(content.encode() if isinstance(content, str) else content))
             for sha, content in zip(shas.values(), files.values())]
    seen = []
    real = repo_git._stream

    def watch(args, cwd, input=None, **kwargs):
        seen.append((args, input))
        return real(args, cwd, input=input, **kwargs)

    monkeypatch.setattr(repo_git, "_stream", watch)
    got = {row["blob_sha"]: row for row in repo_git.blobs(remote.work, [*items, items[0], (HEX, 5)])}
    assert len(seen) == 1 and seen[0][0] == ["cat-file", "--batch"] and repo_git.git_calls_ok(seen[0][0])
    assert seen[0][1] == ("\n".join([*shas.values(), HEX]) + "\n").encode()  # hashes only, each once
    assert HEX not in got and len(got) == len(files)  # a hash git does not have is skipped
    row = lambda name: got[shas[name]]
    assert (row("two.txt")["lines"], row("two.txt")["bytes"], row("two.txt")["is_binary"]) == (2, 4, False)
    assert row("no_newline.txt")["lines"] == 2 and row("empty.txt")["lines"] == 0 and row("empty.txt")["bytes"] == 0
    assert (row("bin.dat")["is_binary"], row("bin.dat")["lines"]) == (True, None)
    assert (row("late_nul.txt")["is_binary"], row("late_nul.txt")["lines"]) == (False, 1)  # NUL past 8 KB
    assert row("lfs.bin")["is_lfs_pointer"] and not row("two.txt")["is_lfs_pointer"] and row("lfs.bin")["lines"] == 3
    assert (row("huge.txt")["lines"], row("huge.txt")["bytes"]) == (150_000, 300_000)  # many chunks
    assert row("한글.txt")["lines"] == 3 and row("한글.txt")["bytes"] == len("가\n나\n다\n".encode())


def test_a_blob_over_the_read_limit_is_never_sent_to_git(tmp_path, monkeypatch):
    remote = Remote(tmp_path)
    remote.commit({"small.txt": "a\n", "big.txt": "b\n" * 10}, "two")
    small, big = _blob_sha(remote, "small.txt"), _blob_sha(remote, "big.txt")
    monkeypatch.setattr(repo_git, "BLOB_READ_MAX", 10)
    sent = []
    real = repo_git._stream

    def watch(args, cwd, input=None, **kwargs):
        sent.append(input)
        return real(args, cwd, input=input, **kwargs)

    monkeypatch.setattr(repo_git, "_stream", watch)
    got = {r["blob_sha"]: r for r in repo_git.blobs(remote.work, [(small, 2), (big, 20)])}
    assert got[big] == {"blob_sha": big, "bytes": 20, "lines": None, "is_binary": False, "is_lfs_pointer": False}
    assert got[small]["lines"] == 1
    assert sent == [(small + "\n").encode()]
    sent.clear()
    assert [r["blob_sha"] for r in repo_git.blobs(remote.work, [(big, 20)])] == [big]
    assert sent == []  # nothing to read: git was not started
    for bad in ("HEAD", HEX[:7], "--batch-all-objects", HEX + "\n"):
        with pytest.raises(ValueError):
            repo_git.blobs(remote.work, [(bad, 1)])


def test_a_garbled_cat_file_stream_is_an_error(tmp_path, monkeypatch):
    remote = Remote(tmp_path)
    remote.commit({"a.txt": "one\ntwo\n"}, "one")
    sha = _blob_sha(remote, "a.txt")
    for output in (b"nonsense\n", f"{sha} blob 8\none\ntwo\n".encode()[:-3], f"{sha} blob 8\none\ntwoXY".encode()):
        monkeypatch.setattr(repo_git, "_stream", lambda *a, _out=output, **k: (c for c in [_out]))
        with pytest.raises(RuntimeError):
            list(repo_git.blobs(remote.work, [(sha, 8)]))


def test_the_readme_lists_exactly_the_commands_askdb_may_run():
    # The list moved from README.md to the guide in the docs refactor.
    readme = (Path(__file__).resolve().parent.parent / "docs" / "guide" / "자료-추가와-동기화.md").read_text("utf-8")
    line = next(l for l in readme.splitlines() if l.startswith("- askdb가 실행하는 git 명령은"))
    assert set(re.findall(r"`([a-z-]+)`", line)) == set(sources.READ_ONLY)
    assert "ls-tree" in readme and "cat-file" in readme
