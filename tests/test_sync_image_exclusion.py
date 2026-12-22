"""A source exclusion follows the picture bytes across documents inside one project."""
import hashlib
import io

import duckdb
import pytest

from askdb import asset_visibility, imgjob, imgstore, model, relpics, reuse, scoped, sources, uploads, wiki_ocr
from askdb.config import Project
from tests.imgsynth import Engine
from tests.relpics_fixture import _docx, drawing


def _project(root, docs):
    project = Project(root)
    project.init()
    sources.add(project, str(docs), "manuals")
    sources.add(project, "", "attachments", kind="files")
    model.sync(project, pull=False)
    return project


@pytest.fixture
def sample(tmp_path, inline, monkeypatch):
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    docs = tmp_path / "docs"
    docs.mkdir()
    picture = drawing("shared")
    _docx(docs / "guide.docx", [("Bodyanchor", "Sharedfigure", picture),
                                ("Reset", "Keepfigure", drawing("other", "timing"))])
    _docx(docs / "extra.docx", [("Extratext", "Sharedfigure", picture)], table=False)
    project = _project(tmp_path / "shop", docs)
    sha = hashlib.sha256(picture).hexdigest()
    item = next(i for i in _pictures(project) if i["sha"] == sha)
    return project, docs, item


def _pictures(project):
    evidence = [{"n": 1, "source": "manuals", "path": "guide.docx", "content": "Bodyanchor"}]
    found = relpics.select(project, "Sharedfigure 그림", "", evidence, meaning=False)
    return [i for i in found["items"] if i["kind"] == "image"]


def _check(project, item, copies):
    """Check real keyword search, semantic keys, related images, the document body and a table."""
    sha = item["sha"]
    with duckdb.connect(str(project.warehouse), read_only=True) as con:
        def count(sql, *args):
            return con.execute("SELECT count(*) FROM " + sql, args).fetchone()[0]

        assert count("docs.images WHERE image_sha=?", sha) == int(bool(copies))
        assert count("docs.image_uses WHERE image_sha=?", sha) == copies
        assert count("docs.search('Sharedfigure') WHERE ends_with(path, '#images')") == copies
        assert count("docs.search('Keepfigure') WHERE path='guide.docx#images'") == 1
        assert count("docs.search('Bodyanchor') WHERE path='guide.docx'") == 1
        assert count("docs.search('Extratext') WHERE path='extra.docx'") == 1
        assert count("docs.tables WHERE path='guide.docx'") == 1
        assert count("docs.chunk_keys ANTI JOIN docs.chunks USING (chunk_id)") == 0
        assert count("docs.chunks ANTI JOIN docs.chunk_keys USING (chunk_id)") == 0
        assert count("docs.terms ANTI JOIN docs.chunks USING (chunk_id)") == 0
        assert count("docs.chunk_meta ANTI JOIN docs.chunks USING (chunk_id)") == 0
    assert (sha in {i["sha"] for i in _pictures(project)}) == bool(copies)


def test_exclusion_removes_only_image_hits_in_one_project_and_restores_on_sync(sample, tmp_path):
    project, docs, item = sample
    original = {path: path.read_bytes() for path in docs.iterdir()}
    other = _project(tmp_path / "other", docs)
    agreed = imgjob.agree(project, "fake", all_docs=True)
    job = {"source": "manuals", "path": "guide.docx", "sha": item["sha"]}
    assert imgjob.may_send(project, job, agreed) == "ok"
    _check(scoped.narrowed(project, ["manuals"]), item, 2)

    assert asset_visibility.change(project, "chat", "answer", item, "source", True)["changed"]
    assert imgjob.may_send(project, job, agreed) == "skip"
    _check(project, item, 0)
    _check(scoped.narrowed(project, ["manuals"]), item, 0)
    _check(other, item, 2)
    for full in (False, True, False):
        model.sync(project, pull=False, full=full)
        _check(project, item, 0)

    assert asset_visibility.change(project, "chat", "answer", item, "source", False)["sync_needed"]
    model.sync(project, pull=False)
    _check(project, item, 2)
    assert imgjob.may_send(project, job, agreed) == "ok"
    assert original == {path: path.read_bytes() for path in docs.iterdir()}


def test_quick_upload_and_selected_sync_cannot_reintroduce_an_excluded_picture(sample):
    project, docs, item = sample
    asset_visibility.change(project, "chat", "answer", item, "source", True)
    payload = (docs / "extra.docx").read_bytes()
    bundle = next(s for s in project.load()["sources"] if s["name"] == "attachments")
    uploads.store(project, bundle, "copy.docx", io.BytesIO(payload), len(payload))
    assert model.sync(project, pull=False, quick=True)["quick"]
    _check(project, item, 0)
    model.sync(project, pull=False, only=["attachments"])
    _check(project, item, 0)
    asset_visibility.change(project, "chat", "answer", item, "source", False)
    model.sync(project, pull=False)
    _check(project, item, 3)


def test_exclusion_follows_renamed_file_but_allows_new_picture_at_original_path(tmp_path, inline, monkeypatch):
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    docs = tmp_path / "docs"
    docs.mkdir()
    original = docs / "firstdrawing.png"
    original.write_bytes(drawing("first"))
    project = _project(tmp_path / "shop", docs)
    sha = hashlib.sha256(original.read_bytes()).hexdigest()
    item = {"sha": sha, "id": sha[:10], "kind": "image"}

    def hits():
        with duckdb.connect(str(project.warehouse), read_only=True) as con:
            return dict(con.execute("SELECT u.path, u.image_sha FROM docs.image_uses u "
                                    "JOIN docs.search('firstdrawing movedpicture') s USING (source, path)").fetchall())

    asset_visibility.change(project, "chat", "answer", item, "output", True)
    model.sync(project, pull=False)
    assert hits() == {original.name: sha}

    asset_visibility.change(project, "chat", "answer", item, "source", True)
    moved = original.rename(docs / "movedpicture.png")
    original.write_bytes(drawing("replacement", "graph"))
    replacement = hashlib.sha256(original.read_bytes()).hexdigest()
    model.sync(project, pull=False)
    assert hits() == {original.name: replacement}

    asset_visibility.change(project, "chat", "answer", item, "source", False)
    model.sync(project, pull=False)
    assert hits() == {original.name: replacement, moved.name: sha}


@pytest.mark.parametrize("keep", ["originals", "thumbs"])
def test_no_ocr_or_thumbnail_until_restored_even_when_cache_is_empty(tmp_path, inline, monkeypatch, keep):
    docs = tmp_path / "docs"
    docs.mkdir()
    # Let these just-created files use the normal unchanged-file path on the next sync.
    monkeypatch.setattr(reuse, "RACY_NS", -10**12)
    pictures = [drawing("standalone"), drawing("embedded"), drawing("upload")]
    shas = {hashlib.sha256(picture).hexdigest() for picture in pictures}
    items = [{"sha": sha, "id": sha[:10], "kind": "image"} for sha in sorted(shas)]
    (docs / "firstdrawing.png").write_bytes(pictures[0])
    _docx(docs / "guide.docx", [("Bodyanchor", "Sharedfigure", pictures[1])], table=False)
    (docs / "other.png").write_bytes(drawing("allowed", "timing"))
    engine = Engine([], text="Readbyocr")
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (engine, None))
    project = Project(tmp_path / "shop")
    project.init()
    sources.add(project, str(docs), "manuals")
    sources.add(project, "", "attachments", kind="files")
    folder = imgstore.folder_of(project.root)
    imgstore.save_settings(folder, {"keep": keep})
    asset_visibility.change_many(project, "chat", "answer", items, "source", True)

    def thumbs():
        return {p.stem for p in (folder / imgstore.THUMBS).glob("*") if p.stem in shas}

    model.sync(project, pull=False)
    assert len(engine.asked) == 1
    assert not thumbs()
    bundle = next(s for s in project.load()["sources"] if s["name"] == "attachments")
    uploads.store(project, bundle, "upload.png", io.BytesIO(pictures[2]), len(pictures[2]))
    assert model.sync(project, pull=False, quick=True)["quick"]
    model.sync(project, pull=False)
    assert len(engine.asked) == 1
    assert not thumbs()
    assert not any((folder / f"{sha}.json").exists() for sha in shas)

    asset_visibility.change(project, "chat", "answer", items[0], "source", False)
    model.sync(project, pull=False)
    assert len(engine.asked) == 2
    assert thumbs() == {items[0]["sha"]}

    asset_visibility.change_many(project, "chat", "answer", items[1:], "source", False)
    assert model.sync(project, pull=False)["reused_files"] >= 1
    assert len(engine.asked) == 4
    assert thumbs() == shas
    assert all((folder / f"{sha}.png").is_file() == (keep == "originals") for sha in shas)
    with duckdb.connect(str(project.warehouse), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM docs.search('Readbyocr')").fetchone()[0] == 4
