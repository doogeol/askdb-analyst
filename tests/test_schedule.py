"""Schedule blocks: the grammar, the edits, the lenient reader and the AI's rules (design-boards.md T1, T3-T7, T10).
The cases of tests/schedule_cases.json are the contract that static/schedule.js passes too."""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import random
import re
from pathlib import Path

import pytest

from askdb import md, schedule as S, wiki_ai

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((Path(__file__).parent / "schedule_cases.json").read_text(encoding="utf-8"))


def apply(body: str, edit: dict) -> str:
    return body[:edit["at"]] + edit["ins"] + body[edit["at"] + edit["del"]:]


# --- T1: the shared cases --------------------------------------------------------------------------------------

def test_the_fixture_is_rich_enough():
    assert len(CASES["parse"]) >= 60 and len(CASES["edit"]) >= 40 and len(CASES["read"]) >= 15
    assert len(CASES["geometry"]) >= 10 and len(CASES["canonical"]) >= 15


@pytest.mark.parametrize("case", CASES["parse"], ids=lambda c: c["name"])
def test_parse_cases(case):
    m = S.parse(case["body"], case["lang"])
    assert S.serialise(m) == case["body"]
    assert S.plain(m) == case["plain"]


@pytest.mark.parametrize("case", CASES["read"], ids=lambda c: c["name"])
def test_read_cases(case):
    assert S.plain(S.read(case["body"], case["lang"])) == case["plain"]


@pytest.mark.parametrize("case", CASES["edit"], ids=lambda c: c["name"])
def test_edit_cases(case):
    m = S.parse(case["body"], case["lang"])
    got = S.edit(m, case["op"])
    assert (None if got is None else apply(case["body"], got)) == case["out"]
    if got is not None:
        assert set(got) == {"at", "del", "ins"} and 0 <= got["at"] and got["del"] >= 0


@pytest.mark.parametrize("case", CASES["canonical"], ids=lambda c: c["name"])
def test_canonical_cases(case):
    assert S.canonical(S.parse(case["body"], case["lang"])) == case["out"]


@pytest.mark.parametrize("case", CASES["geometry"], ids=lambda c: c["name"])
def test_geometry_cases(case):
    today = dt.date.fromisoformat(case["today"]) if case["today"] else None
    got = S.geometry(S.parse(case["body"], case["lang"]), case["unit"], today)
    want = {k: case[k] for k in ("bars", "todayX", "width")}
    assert (got or {"bars": None, "todayX": None, "width": None}) == want


def test_generated_fixture_is_current():
    """The file is what the generator writes (a case is added in tests/schedule_cases_gen.py)."""
    import schedule_cases_gen as gen
    assert gen.build() == CASES and not gen.BAD


# --- T3: round trip --------------------------------------------------------------------------------------------

FRAGMENTS = ["## a\n", "- x", "  - [ ] c", "  메모: m", " @k", " #l", " 2026-03-10~2026-03-14", "\r\n", "\t", "\n", "😀",
             "가", " [[a b", "]]", "!높음", " 40%", "^i", "<^i", "| a | b |\n|-|-|\n", "\r", "제목: t\n", "보기: 표\n",
             "[x]", "◆ ", "- [x] ", "\\#1", " ", "- ", "## ", "#", "[[n]]", "ᄀ", "　", "\x0b", " ", "x" * 50,
             "- [ ] ", "* ", "[이름]\n", "메모:", "2026-02-30", "~", "!", "@", "^", "<^"]


def junk(rng: random.Random) -> str:
    return "".join(rng.choice(FRAGMENTS) for _ in range(rng.randint(0, 30)))


def test_serialise_parse_is_the_identity_for_any_text():
    rng = random.Random(20261217)
    for _ in range(2000):
        text = junk(rng)
        for lang in S.LANGS:
            m = S.parse(text, lang)
            assert S.serialise(m) == text
            S.plain(m)                       # never raises
            S.read(text, lang)
            S.canonical(m)
    for raw in ("", "\r", "\n\r", "\r\n\r\n", "\x00\x01", "�", "- \ud800"[:2], "\t\t\t"):
        assert S.serialise(S.parse(raw)) == raw
    assert S.serialise(S.parse(None)) == "" and S.serialise(S.parse(5)) == ""


def test_canonical_is_stable_for_a_body_that_was_read_whole():
    rng = random.Random(7)
    seen = 0
    for _ in range(3000):
        m = S.parse(junk(rng))
        if m.unknown:
            continue
        seen += 1
        once = S.canonical(m)
        assert S.canonical(S.parse(once)) == once
    assert seen > 100


def test_parse_is_fast_on_long_lines_of_junk():
    import time
    start = time.perf_counter()
    for text in ("- " + "[[a " * 600, "- " + "@a " * 800 + "[[", "x" * 150_000, ("- a #b\n" * 20_000), "## a\n" + "- x\n" * 3000):
        S.parse(text)
    assert time.perf_counter() - start < 5


# --- T4: edits keep every other line --------------------------------------------------------------------------------

def sample(rng: random.Random) -> str:
    out = [rng.choice(["", "제목: t\n", "제목: t\n보기: 보드\n"])]
    for s in range(rng.randint(1, 4)):
        out.append(f"## 열 {s}\n")
        for i in range(rng.randint(0, 3)):
            parts = [f"- 카드 {s}-{i}"]
            if rng.random() < .5:
                parts.append(rng.choice(["@k", "@lee", "#bug", "#a #b"]))
            if rng.random() < .5:
                parts.append(rng.choice(["2026-03-10", "2026-03-10~2026-03-14", "◆"][:2]))
            if rng.random() < .3:
                parts.append(rng.choice(["!높음", "40%", "^i" + str(s) + str(i)]))
            out.append(" ".join(parts) + "\n")
            if rng.random() < .3:
                out.append("  - [ ] 체크\n")
            if rng.random() < .2:
                out.append("  메모: 글\n")
            if rng.random() < .1:
                out.append("낯선 줄\n")
    text = "".join(out)
    text = text.rstrip("\n") if rng.random() < .5 else text
    return text.replace("\n", "\r\n") if rng.random() < .2 else text


def random_op(rng: random.Random, m: S.Model):
    items, secs = len(m.items), len(m.sections)
    pick = lambda: rng.randrange(items) if items else 0  # noqa: E731
    kinds = ["meta", "sectionAdd", "add"] + (["move", "dates", "set", "remove", "checkAdd", "note"] if items else []) + (
        ["sectionRename", "sectionMove", "sectionRemove"] if secs else [])
    kind = rng.choice(kinds)
    if kind == "move":
        return {"kind": kind, "item": pick(), "section": rng.randrange(-1, secs), "before": rng.choice([None, pick()])}
    if kind == "dates":
        return {"kind": kind, "item": pick(), "start": rng.choice([None, "2026-03-01"]), "end": rng.choice(["2026-03-09", None])}
    if kind == "set":
        field, value = rng.choice([("title", "새 제목"), ("assignees", ["a", "b c"]), ("labels", []), ("priority", "low"),
                                   ("progress", 70), ("id", "z9"), ("after", ["q"]), ("link", "노트"), ("checked", True),
                                   ("milestone", True), ("priority", None)])
        return {"kind": kind, "item": pick(), "field": field, "value": value}
    if kind == "remove":
        return {"kind": kind, "item": pick()}
    if kind in ("checkAdd", "note"):
        return {"kind": kind, "item": pick(), "text": "글"}
    if kind == "add":
        return {"kind": kind, "section": rng.randrange(-1, secs), "fields": {"title": "추가", "end": "2026-03-02"}}
    if kind == "sectionAdd":
        return {"kind": kind, "name": "새 열"}
    if kind == "meta":
        return {"kind": kind, "key": rng.choice(["title", "view", "zoom", "done"]), "value": rng.choice(["T", None, "table"])}
    if kind == "sectionRename":
        return {"kind": kind, "section": rng.randrange(secs), "name": "바뀐 열"}
    if kind == "sectionMove":
        return {"kind": kind, "section": rng.randrange(secs), "to": rng.randrange(secs)}
    return {"kind": kind, "section": rng.randrange(secs)}


def lines_of(text: str) -> list:
    return text.replace("\r\n", "\n").split("\n")


def test_every_edit_leaves_the_other_lines_alone_and_does_what_it_says():
    rng = random.Random(1217)
    done = {}
    for _ in range(2500):
        body = sample(rng)
        m = S.parse(body)
        op = random_op(rng, m)
        got = S.edit(m, op)
        if got is None:
            continue
        new = apply(body, got)
        assert new != body
        done[op["kind"]] = done.get(op["kind"], 0) + 1
        old_l, new_l = lines_of(body), lines_of(new)
        if op["kind"] in ("move", "sectionMove"):
            assert sorted(old_l) == sorted(new_l)
        else:
            changed = [o for o in difflib.SequenceMatcher(None, old_l, new_l, autojunk=False).get_opcodes() if o[0] != "equal"]
            assert len(changed) <= 1, (body, op, new)
        again = S.parse(new)
        assert S.serialise(again) == new
        if "\r\n" in body and body.count("\n") == body.count("\r\n"):  # a CRLF file stays CRLF
            assert new.count("\n") == new.count("\r\n"), (body, op, new)
        item = m.items[op["item"]] if "item" in op and items_ok(m, op) else None
        if op["kind"] == "dates":
            moved = again.items[op["item"]]
            assert (moved.start, moved.end) == ((op["start"], op["end"]) if op["end"] else (None, op["start"]))
        elif op["kind"] == "set":
            moved = again.items[op["item"]]
            assert moved.shown == "새 제목" if op["field"] == "title" else True
            if op["field"] == "priority":
                assert moved.priority == op["value"]
            if op["field"] == "progress":
                assert moved.progress == 70
            if op["field"] == "checked":
                assert moved.checked is True
            if op["field"] == "assignees":
                assert moved.assignees == ["a", "b_c"]
            if op["field"] == "link":
                assert moved.link == "노트"
        elif op["kind"] == "remove":
            assert len(again.items) == len(m.items) - 1
        elif op["kind"] == "add":
            assert len(again.items) == len(m.items) + 1 and "추가" in [i.shown for i in again.items]
        elif op["kind"] == "move":
            assert [i.shown for i in sorted(again.items, key=lambda i: i.shown)] == sorted(i.shown for i in m.items)
            title = item.shown
            target = next(i for i in again.items if i.shown == title)
            assert target.section == op["section"]
        elif op["kind"] == "sectionAdd":
            assert [s.name for s in again.sections] == [s.name for s in m.sections] + ["새 열"]
        elif op["kind"] == "meta":
            key = op["key"]
            want = op["value"]
            if key == "view" and want:
                want = "table"
            assert again.meta[key] == want
    assert len(done) >= 10 and all(v > 5 for v in done.values()), done


def items_ok(m, op) -> bool:
    return type(op.get("item")) is int and 0 <= op["item"] < len(m.items)


def test_an_edit_that_changes_nothing_gives_none():
    m = S.parse("## a\n- x 2026-03-01")
    for op in ({"kind": "dates", "item": 0, "start": None, "end": "2026-03-01"},
               {"kind": "set", "item": 0, "field": "title", "value": "x"},
               {"kind": "meta", "key": "title", "value": None}, {"kind": "move", "item": 0, "section": 0}):
        assert S.edit(m, op) is None


# --- T6: foreign bodies -----------------------------------------------------------------------------------------------

def test_a_foreign_body_is_read_without_a_write_and_normalised_by_its_first_edit():
    tasks = "- [ ] 가\n- [x] 나"
    m = S.parse(tasks)
    assert m.form == "tasks" and S.serialise(m) == tasks
    cut = S.edit(m, {"kind": "move", "item": 0, "section": 1})
    assert cut == {"at": 0, "del": len(tasks), "ins": "## 할 일\n## 완료\n- [x] 나\n- [ ] 가"}
    tick = S.edit(m, {"kind": "set", "item": 0, "field": "checked", "value": True})
    assert tick == {"at": 3, "del": 1, "ins": "x"}                       # one character, as ed.toggleTask
    table = "| 제목 | 상태 |\n|---|---|\n| a | 할 일 |"
    assert S.parse(table).form == "table"
    assert S.parse("## 할 일\n" + table).form == "native"


# --- T7: dates ----------------------------------------------------------------------------------------------------------

def test_dates_are_real_dates_between_1900_and_2199():
    for good in ("1900-01-01", "2199-12-31", "2024-02-29", "2000-02-29"):
        assert S.valid_date(good)
    for bad in ("1899-12-31", "2200-01-01", "2023-02-29", "2100-02-29", "2026-00-01", "2026-04-31", "2026-3-5", "２０２６-03-05",
                "2026-03-05 ", None, 5):
        assert not S.valid_date(bad)


def test_status_and_overdue_use_the_given_day_only():
    m = S.parse("## 1\n- a 2026-03-01~2026-03-10\n- b 2026-03-20 100%\n- c 2026-03-01\n- d 20%\n- e\n- f [x]", "timeline")
    today = dt.date(2026, 3, 5)
    assert [S.status(m, i, today) for i in m.items[:5]] == ["진행 중", "완료", "예정", "진행 중", "예정"]
    assert [S.status(m, i, None) for i in m.items[:4]] == ["예정", "완료", "예정", "진행 중"]
    assert [S.overdue(m, i, dt.date(2026, 3, 11)) for i in m.items[:3]] == [True, False, True]
    assert not any(S.overdue(m, i, None) for i in m.items)
    k = S.parse("## 할 일\n- a\n## 완료\n- b 2026-01-01")
    assert [S.status(k, i, today) for i in k.items] == ["할 일", "완료"] and not S.overdue(k, k.items[1], today)  # done


def test_a_range_that_ends_before_it_starts_is_flagged_and_drawn_as_its_first_day():
    m = S.parse("## a\n- x 2026-03-14~2026-03-10")
    it = m.items[0]
    assert it.warn == ["range"] and (it.start, it.end) == ("2026-03-14", "2026-03-10")
    assert S.span(it) == (dt.date(2026, 3, 14).toordinal(),) * 2 and not S.overdue(m, it, dt.date(2026, 3, 14))


def test_the_modules_never_read_the_clock():
    for name in ("schedule.py", "schedule_svg.py"):
        text = (ROOT / "askdb" / name).read_text(encoding="utf-8")
        for word in ("date.today", "datetime.now", "time.time", "dt.datetime.now", "utcnow", "perf_counter"):
            assert word not in text, (name, word)


def test_day_numbers_agree_with_the_calendar():
    assert S.day_number("2026-03-02") - S.day_number("2026-02-28") == 2          # no leap day in 2026
    assert S.day_number("2024-03-01") - S.day_number("2024-02-28") == 2          # a leap day
    assert S.day_of(S.day_number("2026-12-31") + 1) == "2027-01-01"
    assert S.unit_bounds("week", S.day_number("2026-12-28")) == (S.day_number("2026-12-28"), S.day_number("2027-01-03"))
    assert S.unit_bounds("month", S.day_number("2024-02-10")) == (S.day_number("2024-02-01"), S.day_number("2024-02-29"))
    assert S.unit_bounds("quarter", S.day_number("2026-11-15")) == (S.day_number("2026-10-01"), S.day_number("2026-12-31"))
    assert S.unit_bounds("month", S.day_number("2026-12-05"))[1] == S.day_number("2026-12-31")


# --- the table view -------------------------------------------------------------------------------------------------------

def test_the_table_leaves_out_empty_columns():
    m = S.parse("## 할 일\n- a @k 2026-03-01~2026-03-05 !높음 40%\n- b")
    head, rows, cut = S.to_rows(m)
    assert head == ["제목", "열", "담당자", "시작일", "마감일", "우선순위", "진행률"] and not cut
    assert rows[0] == ["a", "할 일", "k", "2026-03-01", "2026-03-05", "높음", "40%"]
    assert S.to_rows(S.parse("- a"))[0] == ["제목"]
    assert S.to_markdown_table(S.parse("- a | b\n- c", "timeline")).split("\n") == ["| 제목 |", "| --- |", "| a \\| b |", "| c |"]


def test_the_limits():
    assert S.over_limit(S.parse("".join(f"- {n}\n" for n in range(501))))
    assert not S.over_limit(S.parse("".join(f"- {n}\n" for n in range(500))))
    assert S.over_limit(S.parse("".join(f"## {n}\n" for n in range(21))))
    assert S.over_limit(S.parse("- x\n" + "  - [ ] c\n" * 21))
    assert S.over_limit(S.parse("x" * 200_001))


# --- T10: the AI -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("question", ["3월 일정 칸반으로 보여줘", "간트 차트 그려줘", "출시 타임라인 만들어줘", "Kanban please",
                                      "로드맵 정리", "일정표로", "일정 보드로 줘", "gantt of the plan", "이 할 일을 보드로 바꿔"])
def test_a_question_for_a_board_carries_the_rule(question):
    notes, only, fields = S.extra_hook(None, None, None, {"question": question})
    assert notes == [S.RULE] and only is None and fields == {}


@pytest.mark.parametrize("question", ["월별 매출 알려줘", "", "환불은 며칠 안에 해야 해?", "일정을 알려줘", "보드 게임 추천"])
def test_an_ordinary_question_is_sent_as_before(question):
    assert S.extra_hook(None, None, None, {"question": question})[0] == []


def test_the_rule_gives_the_grammar_two_examples_and_forbids_a_made_up_date():
    rule = S.RULE
    assert rule.count("```kanban\n") == 1 and rule.count("```timeline\n") == 1 and "YYYY-MM-DD" in rule
    assert "지어내지 않고" in rule and "표나 글머리 목록으로 흉내 내지 않는다" in rule and "## 열 이름" in rule
    for example in (S.EXAMPLE_KANBAN, S.EXAMPLE_TIMELINE):   # the examples are valid and canonical
        lang, body, _ = md.fences(example)[0]
        assert S.canonical(S.parse(body, lang)) == body and not S.parse(body, lang).unknown


def test_the_wiki_rule_goes_with_a_request_for_a_board_and_the_prompts_carry_it():
    assert S.wiki_rule("이 할 일을 칸반으로") == S.WIKI_RULE and S.wiki_rule("요약해 줘") == ""
    assert S.WIKI_RULE.count("\n") == 4 and S.WIKI_RULE.startswith("- ")
    with_it, _ = wiki_ai.prompt_for("edit", "제목", "일정을 타임라인으로 바꿔", "원문", [])
    without, _ = wiki_ai.prompt_for("edit", "제목", "오탈자를 고쳐 줘", "원문", [])
    assert S.WIKI_RULE in with_it and S.WIKI_RULE not in without
    new, _ = wiki_ai.prompt_for("new", "제목", "로드맵 문서를 써 줘", "", [])
    assert S.WIKI_RULE in new


def test_the_wiki_templates_are_unchanged():
    """The prompt templates are what they were before this feature (a pinned hash of each)."""
    got = {name: hashlib.sha256(getattr(wiki_ai, name).encode()).hexdigest()[:16]
           for name in ("EDIT", "NEW", "OUTLINE", "SECTION", "PART_NOTE")}
    assert got == {"EDIT": "4854a45cb3e03096", "NEW": "8dc8a0eb62bf6a14", "OUTLINE": "ce147fc1df30da52",
                   "SECTION": "0b5a5b9e9c0f2c7a", "PART_NOTE": "154ef130fb468c8b"}


@pytest.mark.parametrize("body,want", [
    ('{"columns": [{"name": "할 일", "cards": [{"title": "가", "due": "2026/03/20"}]}]}', "## 할 일\n- 가 2026-03-20"),
    ('[{"title": "가", "status": "A", "start": "2026.03.01", "end": "2026년 3월 5일"}]', "## A\n- 가 2026-03-01~2026-03-05"),
    ("- [ ] 가\n- [x] 나", "## 할 일\n- [ ] 가\n## 완료\n- [x] 나"),
    ("| 제목 | 마감 |\n|---|---|\n| 가 | 2026-03-05 |", "- 가 2026-03-05"),
    ("## a\n- 가 2026/3/5", "## a\n- 가 2026-03-05"),
    ("## a\n- 가 2026.03.05", "## a\n- 가 2026-03-05"),
    ("## a\n- 가 2026년 3월 5일", "## a\n- 가 2026-03-05"),
    ("## a\n- 가 2026-03-01 - 2026-03-05", "## a\n- 가 2026-03-01~2026-03-05"),
    ("## a\n- 가 2026-03-01 → 2026-03-05", "## a\n- 가 2026-03-01~2026-03-05"),
    ("## a\n- 가 2026-03-01 ~ 2026-03-05 40%", "## a\n- 가 2026-03-01~2026-03-05 40%"),
    ("## a\n- 가 (담당: 홍길동)", "## a\n- 가 @홍길동"),
    ("제목： T\n## a", "제목: T\n## a"),
])
def test_each_repair_rule(body, want):
    new, changed = S.repair(body, "kanban")
    assert changed and new == want
    assert S.repair(new, "kanban") == (new, False)       # a repaired body is valid: a second pass changes nothing


def test_a_valid_body_is_left_byte_for_byte():
    for body in (CASES["parse"][3]["body"], "## a\n- x\n\n\n- y   \n", "안내만\n있는 글", "", "## a\n  - 들여쓴\n"):
        assert S.repair(body, "kanban") == (body, False)


def test_repair_text_repairs_only_the_schedule_fences_of_a_reply():
    reply = ("앞 글\n\n```kanban\n- [ ] 가\n- [x] 나\n```\n\n```python\n- [ ] 파이썬\n```\n\n"
             "```timeline\n## 1\n- 가 2026/3/1 - 2026/3/9\n```\n\n```kanban\n## a\n- 그대로\n```\n뒷 글")
    text, changed = S.repair_text(reply)
    assert changed
    assert "```kanban\n## 할 일\n- [ ] 가\n## 완료\n- [x] 나\n```" in text
    assert "```python\n- [ ] 파이썬\n```" in text and "```timeline\n## 1\n- 가 2026-03-01~2026-03-09\n```" in text
    assert "```kanban\n## a\n- 그대로\n```" in text and text.startswith("앞 글\n\n") and text.endswith("뒷 글")
    assert S.repair_text(text) == (text, False)
    assert S.repair_text("그냥 글\n```py\nx\n```") == ("그냥 글\n```py\nx\n```", False)
    # a block the person wrote and the model returned unchanged is not rewritten
    same = "```kanban\n- [ ] 가\n```"
    assert S.repair_text(same, was="앞\n- [ ] 가\n뒤") == (same, False)


def test_a_fence_without_an_item_becomes_its_unreadable_lines_or_nothing():
    text, changed = S.repair_text("앞\n```kanban\n일정이 없습니다\n다음에 하겠습니다\n```\n뒤")
    assert changed and text == "앞\n일정이 없습니다\n다음에 하겠습니다\n뒤"
    assert S.repair_text("앞\n```timeline\n```\n뒤") == ("앞\n뒤", True)
    assert S.repair_text("```kanban\n## 열만 있다\n```")[1] is False       # a board of empty columns is a board


def test_a_body_over_the_limits_becomes_a_markdown_table():
    body = "## a\n" + "".join(f"- 항목 {n} 2026/3/1\n" for n in range(520))
    text, changed = S.repair_text(f"```kanban\n{body}```")
    assert changed and text.startswith("| 제목 |") and "```" not in text and text.count("\n") == 501  # head, rule, 500 rows


def test_wiki_ai_parse_repairs_the_reply_and_keeps_what_was_sent():
    reply = "요약: 보드로 바꿨습니다\n===\n앞\n```kanban\n- [ ] 가\n- [x] 나\n```\n뒤"
    said = wiki_ai.parse(reply, "edit", "원문")
    assert said["body"] == "앞\n```kanban\n## 할 일\n- [ ] 가\n## 완료\n- [x] 나\n```\n뒤"
    kept = wiki_ai.parse(reply, "edit", "```kanban\n- [ ] 가\n- [x] 나\n``` 를 그대로")
    assert "```kanban\n- [ ] 가\n- [x] 나\n```" in kept["body"]
    plain = wiki_ai.parse("요약: x\n===\n그냥 글입니다", "edit")
    assert plain["body"] == "그냥 글입니다"


# --- misc ---------------------------------------------------------------------------------------------------------------------

def test_escape_and_unescape():
    assert S.escape("이슈 #3") == "이슈 \\#3" and S.escape("#3 이슈") == "#3 이슈" and S.escape(" a\nb ") == "a b"
    assert S.escape("2026-03-01") == "\\2026-03-01" and S.escape("a 40%") == "a \\40%"
    assert S.unescape("정리 \\#1 \\2026-03-01") == "정리 #1 2026-03-01" and S.unescape("\\n \\#") == "\\n \\#"
    for title in ("이슈 #3", "2026-03-01", "a @b ^c", "!높음", "[[x]]", "그냥 제목"):
        assert S.unescape(S.escape(title)) == title
    m = S.parse("## a\n- " + S.escape("이슈 #3") + " #real")
    assert m.items[0].shown == "이슈 #3" and m.items[0].labels == ["real"]


def test_a_label_colour_is_one_of_eight_by_the_same_hash():
    from askdb import schedule_svg
    assert schedule_svg.fnv1a32("") == 0x811C9DC5 and schedule_svg.fnv1a32("a") == 0xE40C292C
    assert re.fullmatch(r"sc-l[1-8]", schedule_svg.label_class("디자인"))
    assert {schedule_svg.label_class(x) for x in "abcdefghijklmnopqrstuvwxyz"} <= {f"sc-l{n}" for n in range(1, 9)}
