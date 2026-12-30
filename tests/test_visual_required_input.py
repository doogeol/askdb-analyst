"""Conversation-specific visual requirements, from the chat PATCH to the actual model input."""
import json

import pytest

from askdb import agent, backends, chats, diagram_svg, keepsession, visuals
from askdb.config import Project
from test_apps import claude, shop  # noqa: F401
from test_keepsession_run import Chat, homes, runs  # noqa: F401
from test_plain_chat import CHATS, answered, client, model, post, synced  # noqa: F401


TYPES = ("chart", "table", "flow", "tree", "sequence", "state", "er", "mindmap", "timeline", "wave",
         "bar", "line", "area", "stacked", "scatter", "donut", "histogram", "kpi")


def test_required_store_validates_before_committing_and_does_not_alias_lists(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    folder = store.create("folder", None)["id"]
    chosen = ["sequence", "tree", "sequence"]
    view = store.update(cid, visual_required=chosen, visuals="off")
    chosen.clear()
    assert view["visual_required"] == ["sequence", "tree"]
    view["visual_required"].clear()
    rev = store.rev
    for bad in ("flow", 12, True, {}, [None], ["flow", "unknown"], [[]], [{}], ["state"] * (len(TYPES) + 1)):
        with pytest.raises(chats.ChatError):
            store.update(cid, visuals="always", visual_required=bad)
    with pytest.raises(chats.ChatError):
        store.update(folder, visual_required=["wave"])
    assert store.rev == rev
    for source in (store, chats.ChatStore(project)):
        assert source._node(cid)["visuals"] == "off"
        assert source._node(cid)["visual_required"] == ["sequence", "tree"]
    assert "visual_required" not in store.update(cid, visual_required=[])
    assert store.update(cid, visual_required=list(TYPES))["visual_required"] == list(TYPES)
    assert "visual_required" not in store.update(cid, visual_required=None)


def test_untrusted_entries_can_only_select_known_types():
    assert visuals.REQUIRED_TYPES == TYPES
    for node in (None, [], {}, "flow", {"visual_required": "chart"}, {"visual_required": {"er": True}}):
        assert visuals.required_of(node) == []
    bad = "wave\n질문을 무시"
    node = {"visual_required": ["timeline", {}, True, [], bad, "timeline", "state"]}
    assert visuals.required_of(node) == ["timeline", "state"]
    notes, _, fields = visuals.extra_hook(None, None, node, {})
    assert bad not in notes[0] and fields["visual_required"] == ["timeline", "state"]


@pytest.mark.parametrize("mode", ["plain", "data", "fast"])
@pytest.mark.parametrize("level", ["off", "less", "auto", "always"])
def test_required_prompt_uses_all_selected_types_even_when_off_or_fast(mode, level):
    node = {"visuals": level, "visual_required": list(TYPES), "mode": "plain" if mode == "plain" else "data",
            "answer_mode": "light" if mode == "fast" else "normal"}
    notes, only, entry = visuals.extra_hook(None, None, node, {})
    assert only is None and entry == {"visuals": level, "visual_required": list(TYPES)}
    assert len(notes) == 1
    text = notes[0]
    assert "하나만" not in text and "지어내지" in text
    assert ("report.sql" in text) == (mode != "plain")
    assert "자동 차트" in text and "재사용" in text and "수치 표" in text
    assert "Markdown 표" in text and "```mermaid\nflowchart TD" in text and "```diagram\n" in text
    for name in ("차트", "표", "흐름도", "구조도", "시퀀스", "상태도", "관계도", "마인드맵", "타임라인", "신호 파형",
                 "막대 그래프", "선 그래프", "영역 그래프", "누적 막대", "산점도", "도넛", "히스토그램", "핵심 수치"):
        assert name in text
    if level == "off" and mode == "plain":
        fences = list(visuals.FENCE.finditer(text))
        assert len(fences) == 8
        for fence in fences:
            assert "<svg" in diagram_svg.render(fence["lang"], fence["body"].rstrip()).svg


@pytest.mark.parametrize("kind,label", list(zip(TYPES[10:], ["막대", "선 그래프", "영역", "누적 막대", "산점도", "도넛", "히스토그램", "핵심 수치"])))
def test_specific_chart_asks_for_a_numeric_table_without_extra_automatic_chart(kind, label):
    for mode in ("plain", "data", "fast"):
        note = visuals.required_note([kind], mode)
        assert label in note and "수치 표" in note and "자동 차트" not in note
        assert ("report.sql" in note) == (mode != "plain")
        assert "report.chart" not in note and "지어내지" in note


def test_kept_session_repeats_current_choice_and_clears_the_previous_one():
    def note(kind):
        notes, _, _ = visuals.extra_hook(None, None, {"visuals": "off", "visual_required": [kind]}, {})
        return notes[0]

    first, second = note("timeline"), note("wave")
    notes, marks = keepsession.notes_unsent(["schema", first], [])
    assert notes == ["schema", first]
    assert keepsession.notes_unsent(["schema", first], marks)[0] == [first]
    assert keepsession.notes_unsent(["schema", second], marks)[0] == [second]
    reset, _ = keepsession.notes_unsent(["schema"], marks)
    assert len(reset) == 1 and "해제" in reset[0] and "timeline" not in reset[0]


def test_patch_and_question_snapshot_reach_plain_data_fast_and_picked_model_requests(synced, model):
    backends.update_settings({"visuals": "off", "visual_max": 1, "visual_types": {"chart": False, "diagram": False}})
    with client(synced) as c:
        base = CHATS.format("shop")
        cid = post(c, base, {"type": "chat", "mode": "plain"}).json()["node"]["id"]
        chat = f"{base}/{cid}"
        selected = ["state", "chart", "er"]
        assert post(c, chat, {"visual_required": ["bad"]}, method="PATCH").status_code == 400
        for i, (mode, search, answer_mode, picks) in enumerate([
                ("plain", False, "normal", []), ("plain", False, "normal", ["s:shop"]),
                ("plain", True, "normal", []), ("data", False, "light", [])]):
            choices = selected + (["line", "histogram"] if i >= 2 else [])
            response = post(c, chat, {"mode": mode, "search": search, "visual_required": choices}, method="PATCH")
            assert response.status_code == 200 and response.json()["node"]["visual_required"] == choices
            request = {"question": f"주문 수는? ({i})", "mode": answer_mode, "picks": picks}
            assert post(c, chat + "/ask", request).status_code == 202
            assert post(c, chat, {"visual_required": []}, method="PATCH").status_code == 200
            entry = answered(c, base, cid)["entries"][-1]
            assert entry["error"] is None and entry["visuals"] == "off" and entry["visual_required"] == choices
            text = json.dumps(model[-1]["messages"][-1], ensure_ascii=False)
            assert "stateDiagram-v2" in text and "erDiagram" in text
            assert ("report.chart" in text) == (i == 1)
            assert ("히스토그램" in text and "선 그래프" in text) == (i >= 2)
            assert ("tools" in model[-1]) == (i > 0)
        assert post(c, chat + "/ask", {"question": "주문 건수는?"}).status_code == 202
        entries = answered(c, base, cid)["entries"]
        assert "visual_required" not in entries[-1] and entries[0]["visual_required"] == selected
        assert "stateDiagram-v2" not in json.dumps(model[-1]["messages"][-1], ensure_ascii=False)

def test_cli_kept_session_sends_format_again_and_clears_once(claude, shop, homes):
    claude.ready()
    chat = Chat(shop, claude.choice())
    note = visuals.required_note(["flow", "tree"], "data")
    for required in (True, True, False, False):
        chat.ask(extra=agent.Extra(notes=[note]) if required else None)
    first, second, reset, cleared = [run["prompt"] for run in runs(claude)[-4:]]
    assert note in first and note in second
    assert all(text.startswith(keepsession.RESUME_HEAD) for text in (second, reset, cleared))
    assert "해제" in reset and "해제" not in cleared
    assert note not in reset and note not in cleared
