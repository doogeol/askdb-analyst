"""Wiki autosave (design wiki autosave §6, §7, §12.1): the `save` action sent by a timer, the index
that follows later, the drafts and the version history. Real temporary folders; a scripted model."""
import asyncio
import datetime as dt
import time

import pytest

from askdb import autosync, md, model, web, web_wiki, wiki, wiki_ai, wiki_fs, wiki_history

from test_wiki import (API, TERM, body_of, build, client, page, post, project, quick,  # noqa: F401
                       rows, scripted, text, until)


@pytest.fixture
def note(project):
    return wiki_fs.new_note(project, "", "메모")


def sha_of(project, rel):
    return wiki.sha((project.wiki / rel).read_bytes())


def save(project, rel, body, **flags):
    return wiki.save_page(project, rel, flags.pop("given", None) or sha_of(project, rel), body, **flags)


def clock(monkeypatch):
    now = [dt.datetime(2026, 12, 13, 1, 0, tzinfo=dt.timezone.utc)]
    monkeypatch.setattr(wiki_history, "now", lambda: now[0])

    def forward(**delta):
        now[0] += dt.timedelta(**delta)

    return forward


def texts(project, rel):
    return [wiki_history.read(project, rel, v["id"])["text"] for v in wiki_history.listing(project, rel)]


# --- save_page ---------------------------------------------------------------------------------

def test_the_same_body_writes_nothing(project, note):
    save(project, note, "# 메모\n한 줄\n")
    path = project.wiki / note
    before = path.read_bytes(), path.stat().st_mtime_ns
    for body in ("# 메모\n한 줄\n", "# 메모\r\n한 줄", "# 메모\n한 줄\n\n\n"):
        assert save(project, note, body) == {"sha": wiki.sha(before[0]), "listed": False, "changed": False}
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_a_stale_sha_writes_nothing(project, note):
    save(project, note, "# 메모\n처음\n")
    before = (project.wiki / note).read_bytes()
    with pytest.raises(wiki.Conflict):
        save(project, note, "# 메모\n다른 글\n", given="0" * 64)
    assert (project.wiki / note).read_bytes() == before


def test_an_undone_edit_gives_the_page_back_to_askdb(project, scripted):
    build(project)
    original = body_of(project, TERM)
    changed = save(project, TERM, original.replace("합친 설명이다", "손댄 설명이다"))
    after = page(project, TERM)
    assert changed["listed"] and after.origin == "human" and after.meta["auto_sha"]
    assert save(project, TERM, original)["listed"]
    assert page(project, TERM).owned and page(project, TERM).origin == "ai"
    for body in (original.replace(wiki.START, "").replace(wiki.END, ""), original):   # markers removed, put back
        save(project, TERM, body)
    assert page(project, TERM).owned


def test_index_is_written_only_when_the_list_changes(project, note, monkeypatch):
    calls = []
    monkeypatch.setattr(wiki, "write_index", lambda p: calls.append(p))
    assert not save(project, note, "# 메모\n본문만\n")["listed"] and not calls
    (project.wiki / "노트" / "손.md").write_text("손으로 쓴 글\n", encoding="utf-8")
    assert save(project, "노트/손.md", "손으로 쓴 글\n더\n")["listed"] and len(calls) == 1


def test_a_model_text_is_not_approved(project, scripted):
    build(project)
    wiki.act(project, "terms", "순매출", "review", None)
    save(project, TERM, body_of(project, TERM) + "\n사람이 더 쓴 줄\n")
    assert page(project, TERM).status == "reviewed"
    assert save(project, TERM, body_of(project, TERM) + "\n제안\n", ai=True)["listed"]
    assert page(project, TERM).status == "draft"
    assert wiki_history.listing(project, TERM)[0]["why"] == "ai"


@pytest.mark.parametrize("body", ["", " \n", "---\ntitle: x\n---\n글\n", None, 5])
def test_a_refused_text_changes_nothing(project, note, body):
    before = (project.wiki / note).read_bytes()
    with pytest.raises(wiki.WikiError):
        save(project, note, body)
    assert (project.wiki / note).read_bytes() == before and not wiki_history.listing(project, note)


def test_a_save_does_not_write_the_mask_over_a_secret(project, note):
    save(project, note, "# 메모\npassword=hunter2secret\n가운데\npassword=swordfish99x\n")
    shown = wiki.detail(project, note)["text"]
    body = wiki.split_front(shown)[2]
    assert "hunter2secret" not in body and "swordfish99x" not in body
    assert not save(project, note, body)["changed"]
    save(project, note, body.replace("가운데", "고친 줄"))
    assert "password=hunter2secret\n고친 줄\npassword=swordfish99x" in text(project, note)
    # the first line with a secret is deleted: the other keeps its own
    masked = wiki.split_front(wiki.detail(project, note)["text"])[2].split("\n")
    del masked[1]
    save(project, note, "\n".join(masked))
    assert "swordfish99x" in text(project, note) and "hunter2secret" not in text(project, note)


def shown_body(project, rel):
    return wiki.split_front(wiki.detail(project, rel)["text"])[2]


def test_a_moved_or_edited_secret_line_keeps_its_secret(project, note):
    save(project, note, "# 메모\npassword=hunter2secret\n가운데\npassword=swordfish99x\n끝\n")
    lines = shown_body(project, note).rstrip("\n").split("\n")
    save(project, note, "\n".join([lines[0], lines[2], lines[3], lines[4], lines[1]]))   # moved to the end
    assert wiki.split_front(text(project, note))[2] == (
        "# 메모\n가운데\npassword=swordfish99x\n끝\npassword=hunter2secret\n")
    save(project, note, shown_body(project, note).replace("password=[REDACTED]", "password=[REDACTED] # 운영", 1))
    assert "password=swordfish99x # 운영\n" in text(project, note) and "password=hunter2secret\n" in text(project, note)
    copied = shown_body(project, note) + "password=[REDACTED]\n"   # the last line copied
    save(project, note, copied)
    assert text(project, note).count("password=hunter2secret") == 2 and "[REDACTED]" not in text(project, note)


def test_an_undone_delete_brings_the_secret_back(project, note):
    save(project, note, "# 메모\npassword=hunter2secret\n가운데\npassword=swordfish99x\n")
    before = shown_body(project, note)
    save(project, note, before.replace("password=[REDACTED]\n가운데", "가운데", 1))   # saved 2 s later
    assert "hunter2secret" not in text(project, note)
    save(project, note, before)   # Ctrl+Z, and the next save
    assert "password=hunter2secret\n가운데\npassword=swordfish99x" in text(project, note)
    assert "[REDACTED]" not in text(project, note)


def test_a_restored_version_keeps_its_secret(project, note, monkeypatch):
    forward = clock(monkeypatch)
    save(project, note, "# 메모\napi_key: abcd1234secret\n")
    forward(seconds=wiki_history.GAP + 1)
    save(project, note, "# 메모\n지웠다\n")
    monkeypatch.setattr(wiki, "_seen", {})   # a restart: only the history knows it
    version = wiki_history.listing(project, note)[0]
    old = wiki_history.read(project, note, version["id"])["text"]
    assert "abcd1234secret" not in old
    save(project, note, old, restore=True, version=version["id"])
    assert "api_key: abcd1234secret\n" in text(project, note)


# --- the version history -----------------------------------------------------------------------

def test_a_version_is_kept_at_most_every_ten_minutes_and_always_before_a_replacement(project, note, monkeypatch):
    forward = clock(monkeypatch)
    start = body_of(project, note)
    save(project, note, "# 메모\n1\n")
    forward(seconds=60)
    save(project, note, "# 메모\n2\n")
    assert texts(project, note) == [start]
    forward(seconds=wiki_history.GAP)
    save(project, note, "# 메모\n3\n")
    assert texts(project, note) == ["# 메모\n2\n", start]
    for flag, why in (("force", "overwrite"), ("ai", "ai"), ("restore", "restore")):
        forward(seconds=1)
        before = body_of(project, note)
        save(project, note, f"# 메모\n{why}\n", **{flag: True})
        assert wiki_history.listing(project, note)[0]["why"] == why and texts(project, note)[0] == before


def test_the_approved_text_is_kept_at_the_first_save_of_a_session(project, note, monkeypatch):
    forward = clock(monkeypatch)
    save(project, note, "# 메모\n승인\n")
    wiki.act(project, note, None, "review", sha_of(project, note))
    forward(seconds=1)
    save(project, note, "# 메모\n고침\n", first=True)
    newest = wiki_history.listing(project, note)[0]
    assert newest["why"] == "session" and newest["status"] == "reviewed" and texts(project, note)[0] == "# 메모\n승인\n"


def test_versions_are_limited_in_number_age_and_size(project, note, monkeypatch):
    forward = clock(monkeypatch)
    for i in range(wiki_history.PER_PAGE + 3):
        forward(seconds=1)
        wiki_history.keep_text(project, note, f"글 {i}\n")
        wiki_history.keep_text(project, note, f"글 {i}\n")   # never the same twice in a row
    assert len(wiki_history.listing(project, note)) == wiki_history.PER_PAGE
    assert texts(project, note)[-1] == "글 3\n"
    forward(days=wiki_history.DAYS + 1)
    assert wiki_history.listing(project, note) == []
    wiki_history.sweep(project)
    assert not list(wiki_history.root(project).iterdir())
    monkeypatch.setattr(wiki_history, "TOTAL", 700)
    for i in range(5):
        forward(seconds=1)
        wiki_history.keep_text(project, note, f"{i}" * 100)
    assert 1 <= len(wiki_history.listing(project, note)) < 5 and texts(project, note)[0] == "4" * 100


def test_only_a_listed_id_is_read_and_secrets_are_hidden(project, note):
    wiki_history.keep_text(project, note, "password=hunter2secret\n")
    wiki_history.keep_text(project, "노트/다른.md", "남의 글\n")
    other = wiki_history.listing(project, "노트/다른.md")[0]["id"]
    assert "hunter2secret" not in texts(project, note)[0]
    for bad in ("../x", other, "", "20260101T000000000000-00000000"):
        with pytest.raises(wiki.NotFound):
            wiki_history.read(project, note, bad)


def test_versions_follow_a_rename_and_a_move(project, note):
    save(project, note, "# 메모\n하나\n")
    kept = texts(project, note)
    renamed = wiki_fs.rename(project, note, "page", "새 이름", sha_of(project, note))["path"]
    assert texts(project, renamed) == kept and not wiki_history.listing(project, note)
    wiki_fs.new_folder(project, "", "보관")
    moved = wiki_fs.move(project, renamed, "page", "보관", sha_of(project, renamed))["path"]
    assert texts(project, moved) == kept
    folder = wiki_fs.rename(project, "보관", "folder", "묶음")["path"]
    assert texts(project, f"{folder}/{moved.split('/')[-1]}") == kept


# --- drafts ------------------------------------------------------------------------------------

def test_a_draft_may_be_long_and_keeps_an_ai_hold(project, note):
    sha = sha_of(project, note)
    wiki_fs.draft_put(project, note, sha, "가" * 100_000)
    assert len(wiki_fs.draft_get(project, note)["text"]) == 100_000
    wiki_fs.draft_put(project, note, sha, "x", hold="ai")
    assert wiki_fs.draft_get(project, note)["hold"] == "ai"
    wiki_fs.draft_put(project, note, sha, "x", hold="x")
    assert "hold" not in wiki_fs.draft_get(project, note)


def test_a_save_drops_its_own_draft_only(project, note):
    wiki_fs.draft_put(project, note, "1" * 64, "다른 창의 글\n")
    wiki_fs.draft_saved(project, note, "2" * 64, "내 글\n")
    assert wiki_fs.draft_get(project, note)["text"] == "다른 창의 글\n"
    wiki_fs.draft_saved(project, note, "2" * 64, "다른 창의 글\n")   # the same text is saved
    assert wiki_fs.draft_info(project, note) is None
    # written on the page that was saved over, by a window that was closed during a sync: it stays
    wiki_fs.draft_put(project, note, "2" * 64, "닫힌 창의 글\n")
    wiki_fs.draft_saved(project, note, "2" * 64, "내 글\n")
    assert wiki_fs.draft_get(project, note)["text"] == "닫힌 창의 글\n"
    wiki_fs.draft_saved(project, note, "3" * 64, "닫힌 창의 글")
    assert wiki_fs.draft_info(project, note) is None


# --- the routes --------------------------------------------------------------------------------

def put(c, rel, body, sha=None, **flags):
    return post(c, f"{API}/pages/{rel}",
                {"action": "save", "sha": sha or c.get(f"{API}/pages/{rel}").json()["sha"], "text": body, **flags})


def quiet(monkeypatch, seconds=0.05):
    monkeypatch.setattr(web_wiki, "INDEX_QUIET", seconds)
    monkeypatch.setattr(web_wiki, "INDEX_MOST", seconds * 10)


def counted(monkeypatch, fail=0):
    calls, real = [], wiki.index

    def index(p):
        calls.append(time.monotonic())
        if len(calls) <= fail:
            raise model.Busy("busy")
        return real(p)

    monkeypatch.setattr(wiki, "index", index)
    return calls


def found(project, word):
    return rows(project, f"SELECT count(*) FROM docs.chunks WHERE source = 'wiki' AND content LIKE '%{word}%'")[0][0]


def test_a_save_writes_the_file_and_the_search_follows(project, note, monkeypatch):
    quiet(monkeypatch, 1.0)
    with client(project.root.parent) as c:
        calls = counted(monkeypatch)
        for word in ("하나", "둘둘", "셋셋"):
            saved = time.monotonic()  # the server takes the save's moment after this
            reply = put(c, note, f"# 메모\n{word}낱말\n", auto=True)
            assert reply.status_code == 200 and reply.json()["listed"] is False
        assert "셋셋낱말" in text(project, note)
        until(lambda: found(project, "셋셋낱말"))
        # one index, the quiet time after the last save (measured: a slow runner may take long over
        # the saves themselves); less one step of the Windows clock
        assert len(calls) == 1 and calls[0] - saved >= 1.0 - 0.02
        assert put(c, note, "# 메모\n넷넷낱말\n", auto=True, settle=True).status_code == 200
        until(lambda: len(calls) == 2)
        assert calls[1] - calls[0] > 0
        until(lambda: found(project, "넷넷낱말"))


def test_settle_does_not_wait(project, note, monkeypatch):
    quiet(monkeypatch, 60)
    with client(project.root.parent) as c:
        calls = counted(monkeypatch)
        put(c, note, "# 메모\n급한낱말\n", auto=True)
        time.sleep(0.2)
        assert not calls
        put(c, note, "# 메모\n급한낱말\n", auto=True, settle=True)   # the same body: only the index is asked for
        until(lambda: found(project, "급한낱말"))


def test_the_index_waits_for_a_busy_warehouse(project, note, monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(web_wiki, "INDEX_AGAIN", 0.1)
    with client(project.root.parent) as c:
        calls = counted(monkeypatch, fail=2)
        put(c, note, "# 메모\n기다린낱말\n", auto=True)
        until(lambda: found(project, "기다린낱말"))
        assert len(calls) == 3


def test_a_save_never_stops_an_automatic_sync_and_goes_on_during_a_sync(project, note, monkeypatch):
    stopped = []

    async def stop(hub):
        stopped.append(hub)

    monkeypatch.setattr(autosync, "yield_to_person", stop)
    with client(project.root.parent) as c:
        sha = c.get(f"{API}/pages/{note}").json()["sha"]
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        try:
            reply = put(c, note, "# 메모\n동기화 중의 글\n", sha, auto=True, keep=True)
            assert (reply.status_code, reply.json()["applies"]) == (200, "next_sync") and not stopped
            again = put(c, note, "# 메모\nx\n", reply.json()["sha"], auto="yes")  # a person's save: no gate stops a sync either
            assert again.status_code == 200 and stopped == []
        finally:
            hub.sync["running"] = False
        assert c.get(f"{API}/drafts/{note}").status_code == 404


def test_of_two_windows_the_second_gets_a_conflict_and_its_text_is_kept(project, note):
    with client(project.root.parent) as c:
        sha = c.get(f"{API}/pages/{note}").json()["sha"]
        assert put(c, note, "# 메모\n첫 창\n", sha, keep=True).status_code == 200
        second = put(c, note, "# 메모\n둘째 창\n", sha, keep=True)
        assert second.status_code == 409 and second.json()["code"] == "stale"
        assert "첫 창" in text(project, note) and "둘째 창" not in text(project, note)
        assert c.get(f"{API}/drafts/{note}").json() == {
            "text": "# 메모\n둘째 창\n", "base": sha, "at": c.get(f"{API}/drafts/{note}").json()["at"]}
        # a reply that was lost: the same text again is refused, and no draft is made of it
        post(c, f"{API}/drafts/{note}")
        c.request("DELETE", f"{API}/drafts/{note}", json={}, headers={"Origin": "http://127.0.0.1:8765"})
        assert put(c, note, "# 메모\n첫 창\n", sha, keep=True).status_code == 409
        assert c.get(f"{API}/drafts/{note}").status_code == 404


def test_the_history_routes(project, note):
    with client(project.root.parent) as c:
        start = c.get(f"{API}/pages/{note}").json()["text"]
        put(c, note, "# 메모\n새 글\n")
        versions = c.get(f"{API}/history/{note}").json()["versions"]
        assert [v["why"] for v in versions] == ["edit"]
        one = c.get(f"{API}/history/{note}", params={"id": versions[0]["id"]}).json()
        assert start.endswith(one["text"])
        assert c.get(f"{API}/history/{note}", params={"id": "../x"}).status_code == 404
        assert post(c, f"{API}/history/{note}", {"text": "내 글\n"}).status_code == 200
        assert post(c, f"{API}/history/노트/없음.md", {"text": "내 글\n"}).status_code == 404
        assert post(c, f"{API}/history/{note}", {"text": 5}).status_code == 400
        assert [v["why"] for v in c.get(f"{API}/history/{note}").json()["versions"]] == ["mine", "edit"]


def test_a_project_opened_with_newer_pages_is_indexed(project, note, monkeypatch):
    quiet(monkeypatch)
    save(project, note, "# 메모\n재시작낱말\n")
    assert not found(project, "재시작낱말")
    with client(project.root.parent) as c:
        c.get(API)
        until(lambda: found(project, "재시작낱말"))


def test_no_automatic_sync_just_after_a_page_was_written():
    hub = web.Hub()
    assert autosync._quiet(hub)
    hub.wiki_saved = time.monotonic()
    assert not autosync._quiet(hub)
    hub.wiki_saved = time.monotonic() - autosync.WIKI_QUIET - 1
    assert autosync._quiet(hub)


def test_an_undone_delete_of_the_only_secret_brings_it_back(project, note):
    save(project, note, "# 메모\n위\ntoken: abcdefgh1234\n아래\n")
    before = shown_body(project, note)
    save(project, note, before.replace("token: [REDACTED]\n", ""))
    save(project, note, before)
    assert "위\ntoken: abcdefgh1234\n아래" in text(project, note)


def test_a_page_with_a_byte_order_mark_is_the_text_the_editor_holds(project):
    path = project.wiki / "노트" / "윈도.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = "﻿# 윈도\r\napi_key: abcd1234zz\r\n본문\r\n".encode()
    path.write_bytes(raw)
    body = "# 윈도\napi_key: [REDACTED]\n본문\n"   # what the editor holds: no mark, no CR, the secret masked
    assert not save(project, "노트/윈도.md", body)["changed"] and path.read_bytes() == raw
    save(project, "노트/윈도.md", body.replace("본문", "고친 본문"))
    written = path.read_bytes().decode()
    assert "﻿" not in written and "# 윈도\r\napi_key: abcd1234zz\r\n고친 본문\r\n" in written


def test_a_mask_written_by_askdb_itself_reads_no_history(project, note, monkeypatch):
    save(project, note, "# 메모\n출처의 [REDACTED] 값\n")
    monkeypatch.setattr(wiki_history, "raw_bodies", lambda *a: pytest.fail("history read"))
    save(project, note, "# 메모\n출처의 [REDACTED] 값\n더 쓴 줄\n")
    assert "출처의 [REDACTED] 값\n더 쓴 줄" in text(project, note)


INDENTED = "# 메모\n\n　　첫 문단은 들여썼다.\n　둘째 줄.\n\n- 목록\n\n　　목록 뒤의 문단\n\n보통 문단\n"


def test_a_paragraphs_indent_is_kept_byte_for_byte_and_drawn(project, note):
    """A level of indent is a leading U+3000: white space to strip() and trim(), so every step is checked."""
    save(project, note, INDENTED)
    assert (project.wiki / note).read_bytes().endswith(INDENTED.encode("utf-8"))
    paragraphs = [b["text"] for b in md.blocks(INDENTED) if b["type"] == "paragraph"]
    assert paragraphs == ["　　첫 문단은 들여썼다.\n　둘째 줄.", "　　목록 뒤의 문단", "보통 문단"]
    assert "　　첫 문단" in md.to_html(INDENTED)
    assert wiki_ai.parse(INDENTED.split("\n", 2)[2], "edit")["body"] == INDENTED.split("\n", 2)[2].rstrip("\n")


def test_conflict_follows_a_page_and_its_folder(project, note):
    with client(project.root.parent) as c:
        sha = sha_of(project, note)
        assert put(c, note, "# 메모\n첫 창\n", sha, keep=True).status_code == 200
        assert put(c, note, "# 메모\n둘째 창\n", sha, keep=True).status_code == 409
        renamed = wiki_fs.rename(project, note, "page", "새 이름", sha_of(project, note))["path"]
        assert c.get(f"{API}/drafts/{note}").status_code == 404
        assert c.get(f"{API}/drafts/{renamed}").json()["base"] == sha
        folder = wiki_fs.new_folder(project, "", "자료")
        moved = wiki_fs.move(project, renamed, "page", folder, sha_of(project, renamed))["path"]
        parent = wiki_fs.rename(project, folder, "folder", "보관")["path"]
        current = parent + "/" + moved.split("/")[-1]
        assert "첫 창" in text(project, current)
        assert "둘째 창" in c.get(f"{API}/drafts/{current}").json()["text"]


@pytest.mark.parametrize("kind", ["folder", "page"])
def test_reusing_a_trashed_path_never_inherits_history(project, kind):
    folder = wiki_fs.new_folder(project, "", "실적")
    path = wiki_fs.new_note(project, folder, "월간 실적")
    for version in ["지난달", "이번 달"]:
        wiki_history.keep_text(project, path, version)
    item = wiki_fs.delete(project, folder if kind == "folder" else path, kind, sha_of(project, path))
    if kind == "folder":
        wiki_fs.new_folder(project, "", folder)
    assert wiki_fs.new_note(project, folder, "월간 실적") == path
    assert not texts(project, path)
    wiki_history.keep_text(project, path, "새 노트")
    restored = wiki_fs.restore(project, item)
    if kind == "folder":
        restored += "/" + path.split("/")[-1]
    assert texts(project, restored) == ["이번 달", "지난달"]
    assert texts(project, path) == ["새 노트"]
    item = wiki_fs.delete(project, path, "page", sha_of(project, path))
    wiki_fs.purge(project, item)
    assert not any(item in held.name for held in wiki_history.folders(project))
    assert texts(project, restored) == ["이번 달", "지난달"]


@pytest.mark.parametrize("manual", [False, True])
def test_duplicate_and_rename_only_follow_an_automatic_heading(project, note, manual):
    if manual:
        save(project, note, "# 다른 제목\n")
    copy = wiki_fs.duplicate(project, note)
    renamed = wiki_fs.rename(project, copy, "page", "새 제목", sha_of(project, copy))["path"]
    assert text(project, renamed).endswith("# 다른 제목\n" if manual else "# 새 제목\n")


def test_failed_delete_rolls_back_history(project, note, monkeypatch):
    wiki_history.keep_text(project, note, "이전 본문")
    replace = wiki_fs.osdep.replace

    def block_page_move(src, dst):
        if src == project.wiki / note:
            raise PermissionError("locked")
        replace(src, dst)

    monkeypatch.setattr(wiki_fs.osdep, "replace", block_page_move)
    with pytest.raises(wiki.WikiError) as failed:
        wiki_fs.delete(project, note, "page", sha_of(project, note))
    assert failed.value.code == "locked"
    assert texts(project, note) == ["이전 본문"]
    assert (project.wiki / note).exists()
    assert not wiki_fs.items(project)
