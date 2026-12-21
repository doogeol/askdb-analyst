"""Only a synthetic local checkout. Test the same reader, no external repository or model."""
import subprocess

import duckdb
import pytest

from askdb import imgjob, model, relpics, wiki_ocr
from askdb.config import Project
from test_imgread import _png, _xlsx
from tests import relpics_fixture


def test_repository_documents_have_pictures_tables_and_stable_revisions(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    from tests import specpdf

    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    monkeypatch.setenv("ASKDB_EMBED_MODEL", "off")
    project = Project(tmp_path / "p")
    project.init()
    config = project.load()
    config["sources"] = [{"name": "repo", "type": "github", "url": "https://github.com/test/fixture.git",
                          "dir": "example"}]
    project.save(config)
    tree = relpics_fixture.make(project.repos / "example")
    specpdf.build(tree / "eDP.pdf")
    _xlsx(tree / "pins.xlsx", _png("PIN 1"))
    (tree / "large.pdf").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:" + "a" * 64 + "\nsize 65536\n")

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-c", "commit.gpgsign=false", *args], cwd=tree, text=True).strip()

    git("init", "-b", "samples")
    git("add", ".")
    git("commit", "-m", "fixture")
    model.sync(project, pull=False)
    assert not imgjob.plan(project)["queue"]
    with duckdb.connect(str(project.warehouse), read_only=True) as con:
        pics = con.execute("SELECT path, page, caption, image_sha FROM docs.image_uses").fetchall()
        tabs = dict(con.execute("SELECT path, count(*) FROM docs.tables GROUP BY path").fetchall())
        old = next(row[3] for row in pics if row[0] == "pins.xlsx")
        assert {row[1] for row in pics if row[0] == "spec.pdf"} == {1, 2, 3}
        assert any(row[0] == "board-guide.docx" and row[2] for row in pics)
        assert tabs.get("board-guide.docx") and tabs.get("eDP.pdf") and tabs.get("pins.xlsx"), tabs
        assert "Git LFS" in con.execute("SELECT reason FROM agents.skipped WHERE path='large.pdf'").fetchone()[0]
    evidence = [{"n": 1, "source": "repo", "path": "spec.pdf", "content": "## 2쪽\nReset sequence"}]
    doc = relpics.select(project, "RESET_N", "", evidence, meaning=False)["items"][0]["doc"]
    assert doc["branch"] == "samples" and doc["commit"] == git("rev-parse", "HEAD")
    assert doc["path"] == "spec.pdf" and doc["repo"] == "example"
    (tree / "board-guide.docx").unlink()
    _xlsx(tree / "pins.xlsx", _png("PIN 2", seed=20))
    git("commit", "-am", "changed pin diagram")
    model.sync(project, pull=False)
    with duckdb.connect(str(project.warehouse), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM docs.image_uses WHERE path = 'spec.pdf'").fetchone()[0] == 3
        assert con.execute("SELECT image_sha FROM docs.image_uses WHERE path = 'pins.xlsx'").fetchone()[0] != old
        assert not con.execute("SELECT * FROM docs.tables WHERE path = 'board-guide.docx'").fetchall()
        assert not con.execute("SELECT * FROM docs.image_uses WHERE path = 'board-guide.docx'").fetchall()
    doc = relpics.select(project, "RESET_N", "", evidence, meaning=False)["items"][0]["doc"]
    assert doc["commit"] == git("rev-parse", "HEAD")
