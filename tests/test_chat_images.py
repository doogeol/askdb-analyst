"""Pictures with a chat question (design-chat-images): what is taken, where they may go, what each
connection sends, what is kept. No real model is asked."""
import asyncio
import base64
import json
import os
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import pytest

from askdb import agent, backends, chat_images, chats, cli_claude, cli_opencode, koguard, web
from askdb.config import Project
from askdb.model import sync
from askdb import sources
from conftest import Streams
from test_apps import claude  # noqa: F401  (the fixture)
from test_web import client, new_chat, post, show


def png(width=8, height=8, shade=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes([shade, 0, 0]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def b64(data):
    return base64.b64encode(data).decode()


SHOT = png()
BASE = "/api/projects/shop"
CHATS = BASE + "/chats"


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "orders.csv").write_text("order_id,amount\n1,100\n", encoding="utf-8")
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    sources.add(project, str(tmp_path / "data"), "shop")
    sync(project)
    return tmp_path / "ws"


def answered(c, cid):
    for _ in range(600):
        shown = show(c, cid)
        if shown["running"] is None:
            return shown["entries"][-1]
        import time
        time.sleep(0.1)
    raise AssertionError("no answer")


def ask(c, cid, question, images=None):
    return post(c, f"{CHATS}/{cid}/ask", {"question": question, "keywords": "off",  # no keyword note: the bytes as before
                                         **({"images": images} if images is not None else {})})


# --- what is taken --------------------------------------------------------------------------------

def test_decode_takes_the_three_kinds_and_nothing_else():
    webp = b"RIFF\x1a\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x07\x00\x00\x07\x00\x00"
    jpg = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x08\x00\x08\x01\x01\x11\x00\xff\xd9"
    found = chat_images.decode([b64(SHOT), b64(jpg), b64(webp)])
    assert [(p.ext, p.type, p.width, p.height) for p in found] == [
        ("png", "image/png", 8, 8), ("jpg", "image/jpeg", 8, 8), ("webp", "image/webp", 8, 8)]
    assert chat_images.decode(None) == [] == chat_images.decode([])
    for wrong in ("x", [1], ["@@@"], [b64(b"GIF89a\x01\x00\x01\x00")], [b64(b"<svg/>")], [b64(SHOT[:20])],
                  [b64(SHOT)] * 21, [b64(SHOT + b"0" * chat_images.MAX_BYTES)], [b64(png(9000, 1))]):
        with pytest.raises(chats.ChatError):
            chat_images.decode(wrong)


# --- where they may go ----------------------------------------------------------------------------

CATALOG = {"data": [
    {"providerID": "corp", "id": "sees", "capabilities": {"tools": True, "input": ["text", "image"]}},
    {"providerID": "corp", "id": "blind", "capabilities": {"tools": True, "input": ["text"]}},
    {"providerID": "corp", "id": "silent", "capabilities": {"tools": True}}]}


def test_what_a_connection_takes():
    cat = {"models": cli_opencode.parse_catalog(json.dumps(CATALOG)), "default": {"resolved": "corp/sees"}}
    settings = backends.defaults()

    def support(backend, model=None, marked=(), cat=cat):
        return backends.image_support({**settings, "image_models": {backend: list(marked)}},
                                      backends.Choice(backend, model, "saved"), cat)

    assert support("claude_api", "claude-x")["ok"] and support("claude_code")["ok"]
    assert not support("codex")["ok"] and not support("codex")["declarable"]
    assert not backends.image_support(settings, backends.Choice(None, None, None), None)["ok"]
    # OpenCode: a model the catalog calls text-only is never sent to, marked or not
    blind = support("opencode", "corp/blind", ["corp/blind"])
    assert not blind["ok"] and not blind["declarable"] and "사진이 빠지므로" in blind["reason"]
    # one that may see is still unknown until the person says so (OpenCode assumes it for unknown models)
    unknown = support("opencode", "corp/sees")
    assert not unknown["ok"] and unknown["declarable"] and "확인할 수 없어" in unknown["reason"]
    assert support("opencode", None, ["corp/sees"]) == {
        "ok": True, "reason": None, "model": "corp/sees", "declarable": True, "declared": True}
    # nothing known about it: closed
    assert not support("opencode", "corp/silent", ["corp/silent"])["ok"]
    assert not support("opencode", "corp/sees", ["corp/sees"], cat=None)["ok"]
    assert not support("opencode", None, cat={"models": [], "default": {"resolved": None}})["ok"]


def test_the_marks_are_kept_per_connection_and_address():
    backends.update_settings({"backend": "direct", "direct": {"base_url": "https://a.example/v1", "models": ["m"]}})
    backends.mark_image_model("m", True)
    assert backends.load_settings()[0]["image_models"] == {"direct:a.example": ["m"]}
    choice = backends.choose(backends.load_settings()[0])
    assert backends.image_support(backends.load_settings()[0], choice, None)["ok"]
    backends.update_settings({"direct": {"base_url": "https://b.example/v1"}})
    assert not backends.image_support(backends.load_settings()[0], choice, None)["ok"]  # another server
    backends.update_settings({"direct": {"base_url": "https://a.example/v1"}})
    backends.mark_image_model("m", False)
    assert "image_models" not in json.loads(backends.settings_path().read_text(encoding="utf-8"))
    with pytest.raises(ValueError):
        backends.mark_image_model("a b", True)


# --- the Claude API connection, and what is kept --------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    """A model that answers "본 것" and keeps every request."""
    seen = []

    class Messages(Streams):
        async def create(self, **kwargs):
            seen.append(json.loads(json.dumps(kwargs, default=str)))
            usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            return NS(content=[NS(type="tool_use", id="t1", name="report", input={"answer": "본 것"})],
                      stop_reason="tool_use", usage=usage)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    return seen


def test_pictures_reach_the_api_once_and_are_kept_with_the_chat(api, workspace):
    backends.update_settings({"visuals": "off"})  # the bare question, as it always was (the 시각화 note is off)
    koguard.save_settings({"language": "any"})  # 제한 없음: no language rule, the bytes of before
    with client(workspace) as c:
        cid = new_chat(c)
        assert ask(c, cid, "글만").status_code == 202
        answered(c, cid)
        sent = api[-1]["messages"][0]
        # Text alone: the words, after the data's map a chat question carries (schema_digest).
        assert sent["role"] == "user" and sent["content"].startswith("[데이터 구조]")
        assert sent["content"].endswith("\n\n질문: 글만")

        two = png(shade=200)
        assert ask(c, cid, "이 화면 뭐야?", [b64(SHOT), b64(two)]).status_code == 202
        entry = answered(c, cid)
        content = api[-1]["messages"][-1]["content"]
        assert [block["type"] for block in content] == ["image", "image", "text"]
        assert content[0]["source"] == {"type": "base64", "media_type": "image/png", "data": b64(SHOT)}
        assert content[2]["text"].startswith("[데이터 구조]")  # the data's map comes first (schema_digest)
        assert content[2]["text"].endswith("\n\n" + agent.picture_note([1, 2]) + "\n\n질문: 이 화면 뭐야?")
        names = [image["name"] for image in entry["images"]]
        assert entry["images"][0] == {"name": names[0], "type": "image/png", "width": 8, "height": 8,
                                      "bytes": len(SHOT)}
        folder = Project(workspace / "shop").chats / "images" / cid
        assert sorted(p.name for p in folder.iterdir()) == sorted(names)
        if os.name != "nt":
            assert (folder / names[0]).stat().st_mode & 0o777 == 0o600 and folder.stat().st_mode & 0o777 == 0o700

        got = c.get(f"{CHATS}/{cid}/images/{names[1]}")
        assert got.content == two and got.headers["content-type"] == "image/png"
        assert got.headers["x-content-type-options"] == "nosniff"
        for wrong in ("0" * 20 + ".png", "..%2F" + names[0], "x.gif"):
            assert c.get(f"{CHATS}/{cid}/images/{wrong}").status_code == 404, wrong

        # a follow-up is told there were pictures, and does not send them again
        assert ask(c, cid, "그럼 지난달은?").status_code == 202
        answered(c, cid)
        sent = api[-1]["messages"]
        assert sent[2]["content"] == "이 화면 뭐야?" + chats.SEEN.format(n=2)
        assert sent[-2]["role"] == "assistant" and sent[-1]["content"].endswith("\n\n질문: 그럼 지난달은?")
        assert all(isinstance(m["content"], str) for m in sent[:-1])

        exported = c.get(f"{CHATS}/{cid}/export.md").text
        assert "사진 2장 첨부" in exported and b64(SHOT) not in exported

        # deleted with the conversation, and gone for good with the trash
        assert post(c, f"{CHATS}/{cid}", method="DELETE").status_code == 200
        trash = folder.parent.parent / "trash" / f"{cid}.images"
        assert not folder.exists() and sorted(p.name for p in trash.iterdir()) == sorted(names)
        assert c.get(f"{CHATS}/{cid}/images/{names[0]}").status_code == 404
        old = 1_000_000_000
        os.utime(trash, (old, old))
        chats.ChatStore(Project(workspace / "shop"))
        assert not trash.exists()


def test_a_bad_or_refused_picture_writes_nothing(api, workspace, monkeypatch):
    with client(workspace) as c:
        cid = new_chat(c)
        assert ask(c, cid, "?", ["AAAA"]).status_code == 415
        assert ask(c, cid, "?", [b64(SHOT)] * 21).status_code == 400
        monkeypatch.setattr(chat_images, "MAX_TOTAL", 10)
        refused = ask(c, cid, "?", [b64(SHOT)])
        assert (refused.status_code, refused.json()["code"]) == (409, "full")
        assert show(c, cid)["entries"] == [] and api == []
        assert not (Project(workspace / "shop").chats / "images").exists()


# --- OpenCode and the direct connection -----------------------------------------------------------

def test_opencode_gets_files_only_for_a_marked_model(fake_cli, workspace, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", json.dumps(CATALOG))
    fake_cli.mode("ok")
    backends.update_settings({"backend": "opencode", "opencode": {"model": "corp/sees"}})
    assert asyncio.run(backends.prove(backends.Choice("opencode", "corp/sees", "saved")))["ok"]
    with client(workspace) as c:
        cid = new_chat(c)
        support = c.get(f"{BASE}/image-support?chat={cid}").json()
        assert (support["ok"], support["declarable"], support["model"]) == (False, True, "corp/sees")
        refused = ask(c, cid, "화면", [b64(SHOT)])
        assert (refused.status_code, refused.json()["code"]) == (409, "no_images")
        assert show(c, cid)["entries"] == [] and show(c, cid)["running"] is None

        before = len(fake_cli.runs())
        assert post(c, "/api/settings/image-model", {"model": "corp/sees", "on": True}).status_code == 200
        assert c.get(f"{BASE}/image-support?chat={cid}").json()["ok"]
        assert c.get(f"{BASE}/image-support?model=corp/blind").json()["ok"] is False
        assert ask(c, cid, "화면", [b64(SHOT)]).status_code == 202
        entry = answered(c, cid)
        assert entry["error"] is None and len(entry["images"]) == 1
        run = fake_cli.runs()[before]
        assert [p["size"] for p in run["pictures"]] == [len(SHOT)]
        path = Path(run["pictures"][0]["path"])
        assert path.name == "1.png" and path.parent.name == "pictures" and not path.exists()  # gone with the run
        assert path.parent.parent.resolve() == Path(run["cwd"]).resolve().parent  # beside the working folder, not in it
        assert agent.picture_note([1]) + "\n\n질문: 화면" in run["prompt"]

        assert ask(c, cid, "또").status_code == 202
        answered(c, cid)
        later = fake_cli.runs()[-1]
        assert "--file" not in later["argv"] and "pictures" not in later
        assert chats.SEEN.format(n=1).strip() in later["prompt"]


def test_text_only_runs_are_what_they_were():
    assert cli_opencode.run_args("a/b", None, "u") == ["run", "--server", "u", "--format", "json", "--model", "a/b"]
    assert cli_opencode.run_args(None, "p", "u", ("x", "y"))[-5:] == ["--file", "x", "--file", "y", "p"]
    assert agent.picture_content("질문", None) == "질문" and agent.picture_note([]) == ""


# --- Claude Code ----------------------------------------------------------------------------------

def test_claude_code_gets_one_message_of_blocks(claude, workspace):
    claude.ready()
    project = Project(workspace / "shop")
    pictures = chat_images.decode([b64(SHOT)])
    from askdb import apps

    with apps.clicked():
        asyncio.run(backends.ask_cli(project, "화면", [], claude.choice(), images=pictures))
    run = claude.runs()[-1]
    assert run["argv"][-2:] == ["--input-format", "stream-json"]
    message = json.loads(run["prompt"])
    assert message["type"] == "user" and message["message"]["role"] == "user"
    image, text = message["message"]["content"]
    assert image["source"] == {"type": "base64", "media_type": "image/png", "data": b64(SHOT)}
    assert text["text"].startswith(agent.SYSTEM_CLI) and text["text"].endswith("\n\n질문: 화면")
    claude.ask(project)  # and without pictures: arguments and stdin as before
    run = claude.runs()[-1]
    assert "--input-format" not in run["argv"] and run["prompt"].startswith(agent.SYSTEM_CLI)


# --- the screen -----------------------------------------------------------------------------------

def test_the_composer_draws_pictures_again_and_says_what_happens_to_them():
    read = {name: (web.STATIC / name).read_text(encoding="utf-8") for name in ("pictures.js", "ask.js")}
    pictures = read["pictures.js"]
    assert "createImageBitmap" in pictures and ".toBlob(" in pictures and "MAX_BYTES = 3_000_000" in pictures
    assert chat_images.MAX_BYTES == 3_000_000 and f"MAX_PICTURES = {chat_images.MAX_IMAGES}," in pictures
    for words in ("가릴 수 없으니", "이 질문에만", "이 모델은 사진을 읽습니다"):
        assert words in pictures, words
    paste = read["ask.js"].split("function paste(e)", 1)[1].split("\n}\n", 1)[0]
    assert "pictures.pasted(e.clipboardData)" in paste
    assert "(holding() || holdingShots())" in read["ask.js"]  # Enter waits for a picture still being read
    rule = pictures.split("export function pasted(data)", 1)[1].split("\n}\n", 1)[0]
    assert "files.length && !isSheet(" in rule and "parseGrid(text)" in rule  # cells win over their picture
    assert "body.images = shown.map" in read["ask.js"] and 'import * as pictures from "./pictures.js";' in read["ask.js"]


def test_the_run_checks_again_what_waited_in_the_queue(fake_cli, workspace, monkeypatch):
    """A question checked when it was sent may run later: a mark taken back, or another default model
    or address meanwhile, ends it before any picture leaves (security review, v0.7.1)."""
    monkeypatch.setenv("FAKE_CATALOG", json.dumps(CATALOG))
    fake_cli.mode("ok")
    backends.update_settings({"backend": "opencode", "opencode": {"model": "corp/sees"}})
    choice = backends.Choice("opencode", "corp/sees", "saved")
    assert asyncio.run(backends.prove(choice))["ok"]
    asyncio.run(backends.catalog())
    project, pictures = Project(workspace / "shop"), chat_images.decode([b64(SHOT)])
    before = len(fake_cli.runs())
    with pytest.raises(backends.BackendError, match="확인할 수 없어"):  # never marked, or taken back
        asyncio.run(backends.ask_cli(project, "화면", [], choice, images=pictures))
    assert len(fake_cli.runs()) == before
    backends.mark_image_model("corp/sees", True)
    asyncio.run(backends.ask_cli(project, "화면", [], choice, images=pictures))
    assert fake_cli.runs()[-1]["pictures"]
    # with no model of its own the run takes OpenCode's default as it is now, and checks that one
    monkeypatch.setattr(backends, "cached_default", lambda exe: "corp/blind")
    monkeypatch.setattr(backends, "status_of", lambda *a, **k: {"ready": True, "reason": None})
    count = len(fake_cli.runs())
    with pytest.raises(backends.BackendError, match="사진이 빠지므로"):
        asyncio.run(backends.ask_cli(project, "화면", [], backends.Choice("opencode", None, "saved"), images=pictures))
    assert len(fake_cli.runs()) == count


def test_the_first_picture_of_a_project_makes_its_folders(workspace, monkeypatch):
    """On Windows `is_link` is true of a path that is not there; the folders are still made."""
    real = chats.osdep.is_link
    monkeypatch.setattr(chats.osdep, "is_link", lambda path: not os.path.lexists(path) or real(path))
    with client(workspace) as c:
        cid = new_chat(c)
    project = Project(workspace / "shop")
    store = chats.ChatStore(project)
    assert chat_images.save(store, cid, chat_images.decode([b64(SHOT)]))[0]["bytes"] == len(SHOT)
    assert [p.name for p in (project.chats / "images" / cid).iterdir()] == [chat_images.decode([b64(SHOT)])[0].name]


def test_a_stored_picture_is_the_bytes_that_were_sent(workspace):
    """A PNG holds line ends; text mode (the Windows default of `os.open`) would rewrite them."""
    with client(workspace) as c:
        cid = new_chat(c)
    store = chats.ChatStore(Project(workspace / "shop"))
    [kept] = chat_images.save(store, cid, chat_images.decode([b64(SHOT)]))
    assert b"\n" in SHOT and chat_images.read(store, cid, kept["name"]) == (SHOT, "image/png")


def test_the_slides_of_an_answer_carry_its_pictures(api, workspace):
    import io
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    with client(workspace) as c:
        cid = new_chat(c)
        wide = png(32, 8, shade=90)
        assert ask(c, cid, "이 화면 뭐야?", [b64(SHOT), b64(wide)]).status_code == 202
        entry = answered(c, cid)
        url = f"{CHATS}/{cid}/entries/{entry['id']}"
        deck = c.get(url + "/deck").json()
        refs = [b["ref"] for s in deck["slides"] for b in s["blocks"] if b["type"] == "image"]
        assert refs == [{"chat": image["name"]} for image in entry["images"]]
        reply = c.get(url + "/deck.pptx")
        assert reply.status_code == 200
        prs = Presentation(io.BytesIO(reply.content))
        found = [s for slide in prs.slides for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        assert [s.image.blob for s in found] == [SHOT, wide]
        assert abs(found[1].width / found[1].height - 4) < .01   # its shape kept
        # a picture that is gone is said on its slide, and the file is still made
        (Project(workspace / "shop").chats / "images" / cid / entry["images"][0]["name"]).unlink()
        prs = Presentation(io.BytesIO(c.get(url + "/deck.pptx").content))
        words = [s.text_frame.text for slide in prs.slides for s in slide.shapes if s.has_text_frame]
        assert "사진을 읽지 못해 넣지 못했습니다: 질문과 함께 보낸 사진 1" in words


def test_the_slides_take_a_picture_read_by_its_checked_name_only(workspace):
    import hashlib
    import io
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from askdb import imgjob

    project = Project(workspace / "shop")
    kept, forged = png(16, 8, shade=50), png(8, 8, shade=60)
    sha, other = hashlib.sha256(kept).hexdigest(), "0" * 64
    folder = imgjob.folder(project)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sha}.png").write_bytes(kept)
    (folder / f"{other}.png").write_bytes(forged)   # a file whose name is not its hash is not read
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, {"id": "e1", "question": "구조는?", "text": "답", "evidence": [
        {"n": 1, "kind": "image", "image": sha, "source": "shop", "path": "a.pptx"},
        {"n": 2, "kind": "image", "image": other, "source": "shop", "path": "b.pptx"},
        {"n": 3, "kind": "image", "image": "../../x", "source": "shop", "path": "c.pptx"}]})
    with client(workspace) as c:
        prs = Presentation(io.BytesIO(c.get(f"{CHATS}/{cid}/entries/e1/deck.pptx").content))
        found = [s for slide in prs.slides for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        assert [s.image.blob for s in found] == [kept]
        words = [s.text_frame.text for slide in prs.slides for s in slide.shapes if s.has_text_frame]
        assert "사진을 읽지 못해 넣지 못했습니다: 근거 [2] b.pptx" in words
