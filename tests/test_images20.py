"""Twenty pictures with one question: what is taken, the total budget, what each connection sends."""
import asyncio
import json
from pathlib import Path

import pytest

from askdb import agent, apps, backends, chat_images, chats, cli_claude, cli_opencode, web
from askdb.config import Project
from test_apps import claude  # noqa: F401  (the fixture)
from test_chat_images import BASE, CATALOG, SHOT, answered, api, ask, b64, png, workspace  # noqa: F401
from test_web import client, new_chat, post, show

TWENTY = [png(shade=n) for n in range(20)]


def heavy(size):
    """A PNG of `size` bytes (what follows the image is not read)."""
    return SHOT + b"0" * (size - len(SHOT))


def test_twenty_are_taken_and_the_next_is_refused():
    assert chat_images.MAX_IMAGES == 20
    assert [p.data for p in chat_images.decode([b64(x) for x in TWENTY])] == TWENTY
    with pytest.raises(chats.ChatError, match="사진은 질문 하나에 20장까지입니다"):
        chat_images.decode([b64(SHOT)] * 21)


def test_the_sum_of_one_question_is_bounded():
    assert chat_images.MAX_QUESTION_BYTES == 20_000_000
    under = [b64(heavy(1_000_000))] * 20  # exactly the budget
    assert sum(len(p.data) for p in chat_images.decode(under)) == 20_000_000
    for over in ([*under[:19], b64(heavy(1_000_001))], [b64(heavy(3_000_000))] * 7):
        with pytest.raises(chats.ChatError, match="합한 크기가 20MB"):
            chat_images.decode(over)
    # the route carries the budget and a little over it, so that the refusal is the one above
    body = json.dumps({"question": "가" * 4000, "images": under})
    assert len(body) < web.MAX_ASK < 30_000_000
    assert web.body_rule("POST", "/api/projects/p/chats/c0123456789/ask", {}) == (web.JSON, web.MAX_ASK)
    assert web.body_rule("POST", "/api/projects/p/chats", {}) == (web.JSON, web.MAX_BODY)


def test_the_api_gets_twenty_blocks_and_an_over_budget_question_writes_nothing(api, workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        refused = ask(c, cid, "?", [b64(heavy(3_000_000))] * 7)
        assert refused.status_code == 413 and "20MB" in refused.json()["error"]
        assert show(c, cid)["entries"] == [] and api == []
        assert ask(c, cid, "화면", [b64(x) for x in TWENTY]).status_code == 202
        entry = answered(c, cid)
        content = api[-1]["messages"][-1]["content"]
        assert [block["type"] for block in content] == ["image"] * 20 + ["text"]
        assert [block["source"]["data"] for block in content[:20]] == [b64(x) for x in TWENTY]
        assert agent.picture_note(TWENTY) in content[20]["text"]
        assert len(entry["images"]) == 20


def test_opencode_gets_twenty_files_and_no_base64_on_the_command_line(fake_cli, workspace, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", json.dumps(CATALOG))
    fake_cli.mode("ok")
    backends.update_settings({"backend": "opencode", "opencode": {"model": "corp/sees"}})
    assert asyncio.run(backends.prove(backends.Choice("opencode", "corp/sees", "saved")))["ok"]
    with client(workspace) as c:
        cid = new_chat(c)
        assert post(c, "/api/settings/image-model", {"model": "corp/sees", "on": True}).status_code == 200
        before = len(fake_cli.runs())
        assert ask(c, cid, "화면", [b64(x) for x in TWENTY]).status_code == 202
        assert answered(c, cid)["error"] is None
        run = fake_cli.runs()[before]
        assert [Path(p["path"]).name for p in run["pictures"]] == [f"{n}.png" for n in range(1, 21)]
        assert [p["size"] for p in run["pictures"]] == [len(x) for x in TWENTY]
        assert b64(SHOT)[:40] not in " ".join(run["argv"])
        assert sum(len(a) + 3 for a in run["argv"] if a != run["prompt"]) < 8000  # cmd.exe takes 8,191


def test_claude_code_gets_twenty_blocks_on_stdin(claude, workspace):
    claude.ready()
    project = Project(workspace / "shop")
    pictures = chat_images.decode([b64(x) for x in TWENTY])
    with apps.clicked():
        asyncio.run(backends.ask_cli(project, "화면", [], claude.choice(), images=pictures))
    run = claude.runs()[-1]
    content = json.loads(run["prompt"])["message"]["content"]
    assert [block["source"]["data"] for block in content[:-1]] == [b64(x) for x in TWENTY]
    assert sum(map(len, run["argv"])) < 20_000 and b64(SHOT)[:40] not in " ".join(run["argv"])


def test_a_connection_with_a_smaller_limit_refuses_by_name(api, workspace, monkeypatch):
    assert set(backends.PICTURE_LIMITS) == {"claude_api", cli_claude.NAME, cli_opencode.NAME, "direct"}
    assert set(backends.PICTURE_LIMITS.values()) == {20}
    monkeypatch.setitem(backends.PICTURE_LIMITS, "claude_api", 5)
    with client(workspace) as c:
        cid = new_chat(c)
        refused = ask(c, cid, "?", [b64(SHOT)] * 6)
        assert (refused.status_code, refused.json()["code"]) == (409, "too_many_pictures")
        assert "5장까지" in refused.json()["error"] and "지금 연결(" in refused.json()["error"]
        assert show(c, cid)["entries"] == [] and api == []


def test_the_composer_shrinks_counts_and_reorders():
    read = {name: (web.STATIC / name).read_text(encoding="utf-8") for name in ("pictures.js", "ask.js")}
    pictures, ask_js = read["pictures.js"], read["ask.js"]
    assert "MAX_PICTURES = 20," in pictures and "MAX_QUESTION_BYTES = 20_000_000;" in pictures
    assert "SHRINK_SIDES = [1600," in pictures and "async function reencode(source, side)" in pictures
    fit = pictures.split("export async function fit(", 1)[1].split("\n}\n", 1)[0]
    assert "reencode(" in fit and "progress(" in fit and "splice" not in fit and "filter((item) => item.bytes" in fit
    assert "사진 줄이는 중 ${n}/${of}" in ask_js and "pictures.fit(" in ask_js
    assert "return pictures.OVER;" in ask_js and "장은 붙이지 않았습니다" in ask_js
    assert "`사진 ${list.length - refused.length}/${MAX_PICTURES}`" in pictures
    assert "e.altKey" in pictures and '"ArrowLeft"' in pictures and "ondrop" in pictures
    assert "원본이 아니라 보낸 사진" in pictures
