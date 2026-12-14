"""Pages changed outside the app are picked up, only the changed ones."""
import asyncio
import os

import duckdb

from askdb import model, sources, web_wiki, wiki
from askdb.config import Project
from askdb.web import Hub


def shop(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.csv").write_text("x\n1\n", encoding="utf-8")
    project = Project(tmp_path / "shop")
    project.root.mkdir()
    project.config_path.write_text("name: shop\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(tmp_path / "data"), name="data")
    notes = project.wiki / "노트"
    notes.mkdir(parents=True)
    for name in ("하나", "둘"):
        (notes / f"{name}.md").write_text(f"# {name}\n\n{name} 본문 처음\n", encoding="utf-8")
    model.sync(project)
    return project, notes


def held(project):
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        return {path: (ids, text) for path, ids, text in con.execute(
            "SELECT path, list(chunk_id), string_agg(content) FROM docs.chunks WHERE source = 'wiki' GROUP BY path"
        ).fetchall()}
    finally:
        con.close()


def test_edit_add_delete_are_picked_up_and_the_rest_is_left(tmp_path):
    project, notes = shop(tmp_path)
    before, seen = held(project), {}
    assert not wiki.catch_up(project, seen)

    page = notes / "하나.md"
    old = page.stat()
    page.write_text("# 하나\n\n메모장에서 고친 본문\n", encoding="utf-8")
    os.utime(page, ns=(old.st_atime_ns, old.st_mtime_ns))  # a tool that keeps the old time
    (notes / "셋.md").write_text("# 셋\n\n새 페이지\n", encoding="utf-8")
    assert wiki.catch_up(project, seen)
    after = held(project)
    assert "메모장에서 고친 본문" in after["노트/하나.md"][1] and "노트/셋.md" in after
    assert after["노트/둘.md"] == before["노트/둘.md"]  # not indexed again
    assert not wiki.catch_up(project, seen)

    (notes / "둘.md").unlink()
    assert wiki.catch_up(project, seen)
    assert set(held(project)) == {"노트/하나.md", "노트/셋.md"}
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        assert not con.execute("SELECT count(*) FROM docs.terms WHERE chunk_id NOT IN "
                               "(SELECT chunk_id FROM docs.chunks)").fetchone()[0]
    finally:
        con.close()


def test_the_server_catches_up_before_a_question(tmp_path):
    project, notes = shop(tmp_path)

    async def run():
        hub = Hub()
        await web_wiki.catch_up(project, hub)
        (notes / "하나.md").write_text("# 하나\n\n바깥에서 고침\n", encoding="utf-8")
        await asyncio.gather(web_wiki.catch_up(project, hub), web_wiki.catch_up(project, hub))
        assert not hub.edit.locked()

    asyncio.run(run())
    assert "바깥에서 고침" in held(project)["노트/하나.md"][1]
