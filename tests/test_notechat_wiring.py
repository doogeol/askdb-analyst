"""The note sidebar with the other branches' parts: the scroll-bottom controller on its thread, its status in the busy
marks, and its conversation as a chat of the kept-session seam (a note chat asks like any chat)."""
from pathlib import Path

from askdb import keepsession, web
from askdb.config import Project

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
read = lambda name: (STATIC / name).read_text(encoding="utf-8")


def test_the_thread_of_the_sidebar_uses_the_shared_scroll_controller():
    text = read("notechat.js")
    assert 'import * as scrollbottom from "./scrollbottom.js"' in text
    assert "scrollbottom.create(thread" in text and "tail.land({ key" in text and "tail.stick()" in text
    assert "tail.grew()" in text and "tail.release()" in text
    assert "scrollEnd" not in text and "nearEnd" not in text  # the old ad-hoc follow is gone
    assert "nc-jump" in read("notechat.css") and "scrollBottom" in text  # the setting 창 전환 시 맨 아래로 is honoured


def test_the_status_of_the_conversation_is_a_busy_mark_on_the_tab_and_the_note_bar():
    text = read("notechat.js")
    assert 'import * as busymodel from "./busymodel.js"' in text and 'import * as bz from "./busy.js"' in text
    assert "busymodel.chatMark(" in text and "bz.setGlyph(slot, busyMark)" in text
    assert "[data-key=nc-open]" in text and "tabButtons.chat" in text
    assert "paintBusy();" in text


def test_a_note_chat_goes_on_in_the_kept_session_of_its_conversation(tmp_path):
    project = Project(tmp_path / "p")
    token = web._PROJECT.set(project)
    try:
        handle = web.keep_hook("c0123456789", "main")  # the conversation id of a note chat is a chat id
        assert (handle.unit.kind, handle.unit.unit_id, handle.unit.role) == ("chat", "c0123456789", "main")
        assert handle.unit.key == keepsession.unit_key("chat", "c0123456789")
    finally:
        web._PROJECT.reset(token)
