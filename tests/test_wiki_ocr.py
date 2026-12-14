"""Reading the words in pictures: the engine-neutral part (design wiki more §1.3, §1.5)."""
import asyncio
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import autosync, web, wiki_assets, wiki_fs, wiki_links, wiki_ocr, wiki_text
from askdb.config import Project

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
       b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")
SECRET = "sk-abcdefghij0123456789abcdefghij"


class Fake:
    name, label = "fake", "시험용"

    def __init__(self, text=f"접속 거부 {SECRET}", ok=True):
        self.text, self.ok, self.asked = text, ok, []

    def available(self):
        return self.ok, "" if self.ok else wiki_ocr.NO_ENGINE

    def read(self, paths):
        self.asked.append([p.name for p in paths])
        return {p: self.text if self.text is not None else wiki_ocr.Failed("boom") for p in paths}


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return project


@pytest.fixture
def engine(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(wiki_ocr, "ENGINES", [fake])
    return fake


def picture(project):
    name = wiki_assets.store(project, PNG)["name"]
    rel = wiki_fs.new_note(project, "", "화면")
    (project.wiki / rel).write_text(f"---\ntitle: 화면\n---\n![창](../assets/{name})\n", encoding="utf-8")
    return name, rel


def test_a_batch_is_kept_masked_and_found(project, engine):
    name, rel = picture(project)
    assert wiki_text.pending(project, "fake") == [name]
    assert wiki_text.read_batch(project, engine, [name]) == {"read": 1, "failed": 0, "words": 1}
    record = wiki_text.read(project, name)
    assert record["engine"] == "fake" and record["kind"] == "image" and SECRET not in record["text"]
    assert wiki_links.search(project, "접속 거부")["results"][0]["where"] == "image"
    assert wiki_text.pending(project, "fake") == []


def test_a_failure_is_not_retried_with_the_same_engine(project, engine):
    name, _ = picture(project)
    engine.text = None
    wiki_text.read_batch(project, engine, [name])
    assert wiki_text.read(project, name)["state"] == "failed"
    assert wiki_text.pending(project, "fake") == [] and wiki_text.pending(project, "other") == [name]


def test_without_an_engine_pictures_are_counted_as_skipped(project, monkeypatch):
    monkeypatch.setattr(wiki_ocr, "ENGINES", [Fake(ok=False)])
    picture(project)
    found = wiki_text.status(project)
    assert (found["engine"]["available"], found["total"], found["skipped"], found["pending"]) == (False, 1, 1, 0)


def test_tesseract_is_used_only_when_it_is_there_with_korean(monkeypatch):
    monkeypatch.setattr(wiki_ocr.shutil, "which", lambda name: None)
    assert wiki_ocr.Tesseract().available() == (False, wiki_ocr.NO_ENGINE)
    monkeypatch.setattr(wiki_ocr.shutil, "which", lambda name: "/usr/bin/tesseract")
    for langs, ok in (("List:\neng\nkor\n", True), ("List:\neng\n", False)):
        engine = wiki_ocr.Tesseract()
        monkeypatch.setattr(engine, "run", lambda *args, langs=langs: langs)
        assert engine.available()[0] is ok


def test_the_routes_and_the_catch_up(project, engine):
    name, _ = picture(project)
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("askdb_8765", "tok")
        url = "/api/projects/shop/wiki"
        send = lambda path: c.post(url + path, json={}, headers={"Origin": "http://127.0.0.1:8765"})
        assert c.get(f"{url}/assets/{name}/text").json()["state"] == "pending"
        assert send("/text/run").status_code == 202
        for _ in range(200):
            found = c.get(url + "/text").json()
            if found["done"] == 1 and not found["running"]:
                break
            time.sleep(0.02)
        assert (found["done"], found["pending"], found["engine"]["name"]) == (1, 0, "fake")
        shown = c.get(f"{url}/assets/{name}/text").json()
        assert shown["state"] == "ok" and SECRET not in shown["text"]
        engine.text = "새로 읽음"
        assert send(f"/assets/{name}/text").json()["text"] == "새로 읽음"
        assert c.get(f"{url}/assets/{'0' * 20}.png/text").status_code == 404


def test_the_scheduler_asks_for_one_batch(project, engine):
    class Ctx:
        hubs, asked = {}, []

        def read_pictures(self, project, hub, batches):
            self.asked.append(batches)

        def project_names(self):
            return ["shop"]

        def open_named(self, name):
            return name, project, web.Hub()

    ctx = Ctx()
    asyncio.run(autosync.tick(ctx))
    assert ctx.asked == [1]


# --- the Windows engine, with a stand-in for PowerShell (the real one is unverified: step 9a) ---

FAKE = Path(__file__).parent / "fakes" / "fake_winocr.py"


def windows(monkeypatch, mode="ok"):
    monkeypatch.setattr(wiki_ocr.osdep, "WINDOWS", True)
    monkeypatch.setattr(wiki_ocr.osdep, "hidden_options", lambda: {"start_new_session": True})
    monkeypatch.setenv("FAKE_OCR", mode)
    engine = wiki_ocr.WinOcr()
    monkeypatch.setattr(engine, "command", lambda: [sys.executable, str(FAKE)])
    return engine


def test_winocr_speaks_the_protocol(monkeypatch, tmp_path):
    engine = windows(monkeypatch)
    assert engine.available() == (True, "")
    paths = [tmp_path / "한글 그림.png", tmp_path / "bad.png"]
    found = engine.read(paths)
    assert found[paths[0]] == "읽음 한글 그림.png" and str(found[paths[1]]) == "COMException"


def test_winocr_says_why_it_cannot(monkeypatch):
    assert windows(monkeypatch, "no_korean").available() == (False, wiki_ocr.NO_KOREAN)
    ok, why = windows(monkeypatch, "blocked").available()
    assert not ok and "PowerShell" in why
    monkeypatch.setattr(wiki_ocr, "TIMEOUT", 0.5)
    engine = windows(monkeypatch, "hang")
    with pytest.raises(wiki_ocr.Failed):
        engine.read([Path("a.png")])
    monkeypatch.setattr(wiki_ocr.osdep, "WINDOWS", False)
    assert wiki_ocr.WinOcr().available() == (False, wiki_ocr.NO_ENGINE)


def test_the_script_is_a_constant_and_gets_paths_on_stdin_only():
    command = wiki_ocr.WinOcr().command()
    assert command[-1] is wiki_ocr.SCRIPT and command[-2] == "-Command" and command[0].endswith("powershell.exe")
    assert "-ExecutionPolicy" not in command and "-EncodedCommand" not in command
    assert '"' not in wiki_ocr.SCRIPT and "[Console]::In.ReadToEnd()" in wiki_ocr.SCRIPT
    assert [e.name for e in wiki_ocr.ENGINES] == ["winocr", "tesseract"]
