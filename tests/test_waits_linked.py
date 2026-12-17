"""설정 › 답변 › 시간 제한과 한도: the 보조 일꾼 and 백과사전 예약 작업 rows are the sub-workers' own settings (editable),
and a chat's kept model session reaches the chat's main run only, never a helper of it (`subwork.session_for`)."""
import asyncio
import re
from pathlib import Path

import pytest

from askdb import keepsession, subwork, waits, web
from askdb.config import Project
from test_web import client, post

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"


def test_the_two_rows_are_editable_and_show_the_sub_workers_values():
    shown = waits.view()
    assert not {"sub_worker", "encyclopedia"} & {f["id"] for f in shown["fixed"]}
    assert not any("이 판에는" in f["why"] or "이 판에는" in f["label"] for f in shown["fixed"])
    rows = {row["id"]: row for row in shown["linked"]}
    assert list(rows) == ["sub_worker", "encyclopedia"]
    fields = {f["key"]: f for row in rows.values() for f in row["fields"]}
    assert set(fields) == {"window_helpers", "max_calls", "workers", "depth"}
    assert (fields["workers"]["value"], fields["workers"]["least"], fields["workers"]["most"]) == (4, 1, 8)
    assert (fields["max_calls"]["value"], fields["max_calls"]["least"], fields["max_calls"]["most"]) == (80, 10, 1000)
    assert (fields["window_helpers"]["least"], fields["window_helpers"]["most"]) == (1, 3)
    assert fields["depth"]["choices"] == [["normal", "보통"], ["deep", "깊게"]]
    subwork.save_settings({"workers": 6, "max_calls": 200, "depth": "deep", "window_helpers": 2})
    now = {f["key"]: f["value"] for row in waits.view()["linked"] for f in row["fields"]}
    assert now == {"window_helpers": 2, "max_calls": 200, "workers": 6, "depth": "deep"}
    assert all(row["reached"] for row in rows.values())


def test_the_settings_page_data_carries_the_rows_and_saving_goes_through_the_sub_work_settings(tmp_path):
    with client(tmp_path / "ws") as c:
        got = c.get("/api/settings").json()
        assert [row["id"] for row in got["time_limit_items"]["linked"]] == ["sub_worker", "encyclopedia"]
        assert post(c, "/api/subwork/settings", {"workers": 7, "max_calls": 120}, method="PUT").status_code == 200
        values = {f["key"]: f["value"] for row in c.get("/api/settings").json()["time_limit_items"]["linked"] for f in row["fields"]}
        assert values["workers"] == 7 and values["max_calls"] == 120
        assert post(c, "/api/subwork/settings", {"workers": 9}, method="PUT").status_code == 400  # the range is checked there


def test_the_settings_page_renders_the_rows_and_saves_each_through_its_own_button():
    text = (STATIC / "settings.js").read_text(encoding="utf-8")
    assert "limitLinked" in text and "/api/subwork/settings" in text and "limit-${row.id}-save" in text
    assert "이 판에는" not in text and "변경 불가" in text  # only the OpenCode provider and the connection test stay fixed


# --- the kept session and the helpers -------------------------------------------------------------

def test_a_chats_main_run_goes_on_in_its_kept_session_and_a_helper_never_does(tmp_path):
    project = Project(tmp_path / "p")
    token = web._PROJECT.set(project)
    try:
        main = web.keep_hook("c1", "main")
        assert main is not None and (main.unit.kind, main.unit.unit_id, main.unit.role) == ("chat", "c1", "main")
        assert web.keep_hook("", "main") is None

        async def inside(session):
            seen = {}

            async def one(*args, **kwargs):
                seen["unit"] = keepsession.current()
                return None, "x"

            real = web.answered
            web.answered = one
            try:
                await web.answer(project, "?", [], None, None, None, **({"session": session} if session else {}))
            finally:
                web.answered = real
            return seen["unit"]

        got = asyncio.run(inside(main))
        assert (got.kind, got.unit_id) == ("chat", "c1")
        helper = asyncio.run(inside(web.keep_hook("c1", "helper:k1")))
        assert helper is None
        assert asyncio.run(inside(None)) is None
        assert keepsession.current() is None  # nothing stays set after a call
    finally:
        web._PROJECT.reset(token)


def test_a_crew_workers_call_is_a_run_of_its_own_inside_a_chats_session(tmp_path):
    project = Project(tmp_path / "p")
    subwork.set_session_hook(web.keep_hook)
    token = web._PROJECT.set(project)
    try:
        seen = []

        async def model():
            seen.append(keepsession.current())

        async def work(item, crew):
            await crew.call("investigate", model)

        async def go():
            with keepsession.unit(project, "chat", "c1"):  # the main run's session is set around the whole crew
                await subwork.Crew(workers=2, window="c1").run([subwork.Item("a", "a", 1), subwork.Item("b", "b", 2)], work)
                assert keepsession.current().unit_id == "c1"

        asyncio.run(go())
        assert seen == [None, None]
    finally:
        web._PROJECT.reset(token)
        subwork.set_session_hook(None)
