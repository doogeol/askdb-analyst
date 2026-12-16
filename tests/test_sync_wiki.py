"""scripts/sync_wiki.py: copies docs/wiki into a wiki clone, refuses what it must. Temp folders only; no network."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "sync_wiki.py"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def load():
    spec = importlib.util.spec_from_file_location("sync_wiki", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_wiki"] = module
    spec.loader.exec_module(module)
    return module


sync = load()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def wiki_clone(path: Path, pages: dict[str, str] | None = None) -> Path:
    """A git repository standing in for the wiki clone, committed and clean."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.name", "test")  # in this temp repository only
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "commit.gpgsign", "false")
    for name, text in (pages or {"Home.md": "# Home\n"}).items():
        (path / name).write_text(text, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


def source(path: Path, pages: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    for name, text in pages.items():
        (path / name).write_text(text, encoding="utf-8")
    return path


GOOD = {
    "Home.md": "# Home\n\n[시작하기](시작하기) · [[용어집]] · [[용어 모음|용어집]]\n",
    "시작하기.md": "# 시작하기\n\n[처음으로](Home#맨-위)\n\n```bash\n[not](a-link)\n```\n",
    "용어집.md": "# 용어집\n\n[README](https://github.com/doogeol/askdb-analyst/blob/main/README.md)\n",
    "PUBLISH.md": "# not a page\n",
}


def test_copies_pages_and_leaves_publish_out(tmp_path, capsys):
    src, dest = source(tmp_path / "src", GOOD), wiki_clone(tmp_path / "wiki")
    assert sync.main([str(dest), "--src", str(src)]) == sync.OK
    assert (dest / "시작하기.md").read_text(encoding="utf-8") == GOOD["시작하기.md"]
    assert (dest / "Home.md").read_text(encoding="utf-8") == GOOD["Home.md"]
    assert not (dest / "PUBLISH.md").exists()
    out = capsys.readouterr().out
    assert "added 2, updated 1" in out
    assert (dest / ".git").is_dir()


def test_removes_stale_pages_only(tmp_path, capsys):
    src = source(tmp_path / "src", GOOD)
    dest = wiki_clone(tmp_path / "wiki", {"Home.md": "# old\n", "옛-페이지.md": "# gone\n", "logo.png": "x"})
    (dest / "sub").mkdir()
    (dest / "sub" / "Nested.md").write_text("# kept\n", encoding="utf-8")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "more")
    assert sync.main([str(dest), "--src", str(src)]) == sync.OK
    assert not (dest / "옛-페이지.md").exists()
    assert (dest / "logo.png").exists() and (dest / "sub" / "Nested.md").exists()
    assert "remove: 옛-페이지.md" in capsys.readouterr().out


def test_dry_run_changes_nothing(tmp_path, capsys):
    src = source(tmp_path / "src", GOOD)
    dest = wiki_clone(tmp_path / "wiki", {"Home.md": "# old\n", "옛-페이지.md": "# gone\n"})
    before = {p.name: p.read_bytes() for p in dest.glob("*.md")}
    assert sync.main([str(dest), "--src", str(src), "--dry-run"]) == sync.OK
    assert {p.name: p.read_bytes() for p in dest.glob("*.md")} == before
    assert git(dest, "status", "--porcelain") == ""
    out = capsys.readouterr().out
    assert "dry run" in out and "remove: 옛-페이지.md" in out


def test_refuses_dirty_dest(tmp_path):
    src, dest = source(tmp_path / "src", GOOD), wiki_clone(tmp_path / "wiki")
    (dest / "Home.md").write_text("# edited here\n", encoding="utf-8")
    assert sync.main([str(dest), "--src", str(src)]) == sync.DIRTY
    assert (dest / "Home.md").read_text(encoding="utf-8") == "# edited here\n"
    assert not (dest / "시작하기.md").exists()


def test_refuses_untracked_file_in_dest(tmp_path):
    src, dest = source(tmp_path / "src", GOOD), wiki_clone(tmp_path / "wiki")
    (dest / "new.txt").write_text("x", encoding="utf-8")
    assert sync.main([str(dest), "--src", str(src)]) == sync.DIRTY


def test_refuses_non_git_dest(tmp_path):
    src = source(tmp_path / "src", GOOD)
    dest = tmp_path / "plain"
    dest.mkdir()
    assert sync.main([str(dest), "--src", str(src)]) == sync.NOT_A_REPO
    assert list(dest.iterdir()) == []


def test_refuses_subfolder_of_a_repo(tmp_path):
    src, dest = source(tmp_path / "src", GOOD), wiki_clone(tmp_path / "wiki")
    inner = dest / "inner"
    inner.mkdir()
    assert sync.main([str(inner), "--src", str(src)]) == sync.NOT_A_REPO


def test_refuses_missing_source(tmp_path):
    dest = wiki_clone(tmp_path / "wiki")
    assert sync.main([str(dest), "--src", str(tmp_path / "nowhere")]) == sync.NO_SOURCE
    only_publish = source(tmp_path / "src", {"PUBLISH.md": "# x\n"})
    assert sync.main([str(dest), "--src", str(only_publish)]) == sync.NO_SOURCE


@pytest.mark.parametrize("line", [
    "[없는 쪽](없는-페이지)",
    "[[없는 페이지]]",
    "[[글|없는-페이지]]",
    "[확장자](시작하기.md)",
    "[저장소 경로](docs/STYLE.md)",
    "[없는 파일](https://github.com/doogeol/askdb-analyst/blob/main/docs/no-such-file.md)",
    "![없는 그림](https://raw.githubusercontent.com/doogeol/askdb-analyst/main/docs/images/no-such.png)",
    "[위키 주소](https://github.com/doogeol/askdb-analyst/wiki/없는-페이지)",
    "[게시 안내](PUBLISH)",
])
def test_refuses_broken_link(tmp_path, capsys, line):
    src = source(tmp_path / "src", {**GOOD, "Home.md": f"# Home\n\n{line}\n"})
    dest = wiki_clone(tmp_path / "wiki", {"Home.md": "# old\n"})
    assert sync.main([str(dest), "--src", str(src)]) == sync.BROKEN
    assert (dest / "Home.md").read_text(encoding="utf-8") == "# old\n"
    assert "broken link" in capsys.readouterr().err


def test_links_in_code_are_not_checked(tmp_path):
    src = source(tmp_path / "src", {**GOOD, "Home.md": "# Home\n\n`[x](nowhere)` and\n\n~~~\n[[nowhere]]\n~~~\n"})
    dest = wiki_clone(tmp_path / "wiki")
    assert sync.main([str(dest), "--src", str(src), "--dry-run"]) == sync.OK


def test_refuses_this_repository_as_dest(tmp_path):
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    with pytest.raises(sync.Refused) as caught:  # checked before `git status`: nothing is ever written there
        sync.check_dest(ROOT, ROOT / "docs" / "wiki", ROOT)
    assert caught.value.code == sync.NOT_A_REPO


def test_the_real_wiki_links_resolve():
    wiki = ROOT / "docs" / "wiki"
    if not wiki.is_dir():
        pytest.fail("docs/wiki is missing")
    bad = sync.broken_links(wiki, ROOT)
    assert not bad, "broken links in docs/wiki:\n" + "\n".join(bad)
