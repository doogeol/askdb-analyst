"""AI 만들기 without a note size cap (wiki_longgen): a cut reply is continued and stitched, a long scope goes part by
part, a long new note section by section, long reference material is read in chunks. A scripted model."""
import asyncio
import json
import re

import pytest

from askdb import backends, chats, wiki, wiki_ai, wiki_limits, wiki_longgen
from askdb.wiki_longgen import stitch

from test_wiki import API, CHOICE, READY, client, post, project, until  # noqa: F401
from test_wiki_ai import AI, given, held_text, model, note, propose, refused, sent_scope  # noqa: F401


# --- stitching -----------------------------------------------------------------------------------

def test_the_overlap_is_taken_off_once():
    have = "요약: x\n===\n첫 문장입니다. 둘째 문장이 길게 이어지다가 여기서"
    assert stitch(have, "둘째 문장이 길게 이어지다가 여기서 끊겼습니다.\n" + wiki_longgen.END) == (
        "요약: x\n===\n첫 문장입니다. 둘째 문장이 길게 이어지다가 여기서 끊겼습니다.")
    # a short repeat counts where a word or a line starts; elsewhere it is no repeat at all
    assert stitch("앞의 글 끝부분입니다", "끝부분입니다. 다음") == "앞의 글 끝부분입니다. 다음"
    assert stitch("가나다", "다라마") == "가나다다라마"
    # no repeat: put after what arrived, never in place of it
    assert stitch("첫 줄\n", "둘째 줄") == "첫 줄\n둘째 줄"
    # the head written again goes; a continuation that starts over is a whole attempt
    assert stitch("요약: x\n===\n본문 앞\n", "요약: x\n===\n본문 뒤") == "요약: x\n===\n본문 앞\n본문 뒤"
    long = "요약: x\n===\n" + "가나다라마바사 " * 40
    assert stitch(long, long + "끝") == long + "끝"


def test_a_cut_inside_a_code_fence_is_not_opened_again():
    have = "===\n설명\n\n```python\ndef f():\n    return 1\n"
    assert stitch(have, "```python\ndef g():\n    return 2\n```\n뒤 문단") == (
        "===\n설명\n\n```python\ndef f():\n    return 1\ndef g():\n    return 2\n```\n뒤 문단")
    # a bare fence written again: dropped only because keeping it would leave the fences unpaired
    assert stitch(have, "```\ndef g():\n    pass\n```\n뒤") == "===\n설명\n\n```python\ndef f():\n    return 1\ndef g():\n    pass\n```\n뒤"
    # a bare fence that closes the block is kept
    assert stitch(have, "```\n뒤 문단") == have + "```\n뒤 문단"
    # a cut in the middle of a code line
    assert stitch("```\nselect a,", "select a, b from t\n```") == "```\nselect a, b from t\n```"


def test_a_cut_inside_a_table_row_is_not_doubled():
    have = "표\n\n| 이름 | 값 |\n|---|---|\n| 가 | 1 |\n| 나 | 2"
    assert stitch(have, "| 나 | 2 |\n| 다 | 3 |") == "표\n\n| 이름 | 값 |\n|---|---|\n| 가 | 1 |\n| 나 | 2 |\n| 다 | 3 |"
    assert stitch(have, " |\n| 다 | 3 |") == have + " |\n| 다 | 3 |"
    assert stitch(have + " |\n", "| 이름 | 값 |\n|---|---|\n| 다 | 3 |") == have + " |\n| 다 | 3 |"
    # the heading of the section it was in, written again
    assert stitch("## 결론\n첫 문장입니다.\n", "## 결론\n둘째 문장입니다.") == "## 결론\n첫 문장입니다.\n둘째 문장입니다."


def test_parts_keep_every_character():
    text = "# 가\n\n" + "\n\n".join(f"## 절 {n}\n" + "문장입니다. " * 300 + "\n\n```\n" + "코드\n" * 50 + "```"
                                     for n in range(40))
    parts = wiki_longgen.split_parts(text, 20_000)
    assert len(parts) > 3 and "\n".join(parts) == text and all(len(p) <= 20_000 for p in parts)
    assert all(wiki_longgen.open_fence(p) is None for p in parts)   # no part ends inside a code block
    assert sum(p.startswith("## ") for p in parts[1:]) >= len(parts) // 2   # most start at a heading
    assert "".join(wiki_longgen.pieces("가" * 130_001, 50_000)) == "가" * 130_001


# --- the scripted model ------------------------------------------------------------------------------

def script(model, answer):
    """`answer(prompt)` returns a reply or an exception to raise."""
    def reply(prompt):
        said = answer(prompt)
        if isinstance(said, Exception):
            raise said
        return said
    model.reply = reply


def tags(prompt):
    return re.findall(r"^### (\[S\d+\][^\n]*)$", prompt, re.M)


def test_ai_making_a_note_cut_twice_is_stitched(project, model):
    first = ("제목: 코드와 표\n요약: 예시.\n===\n설명 문단입니다.\n\n```python\ndef first():\n    return 1\n"
             "def second():\n")
    second = "def second():\n    return 2\n```\n\n| 이름 | 값 |\n|---|---|\n| 가 | 1 |\n| 나 | 2"
    third = "| 나 | 2 |\n| 다 | 3 |\n\n끝 문단입니다.\n" + wiki_longgen.END
    replies = [backends.Cut(first), backends.Cut("```python\n" + second), third]
    script(model, lambda prompt: replies.pop(0))
    seen = []
    made = asyncio.run(wiki_ai.propose(project, CHOICE, {"mode": "new", "ask": "예시 문서", "evidence": False},
                                       lambda name, progress=None: seen.append((name, progress))))
    assert made["text"] == ("설명 문단입니다.\n\n```python\ndef first():\n    return 1\ndef second():\n    return 2\n```\n\n"
                            "| 이름 | 값 |\n|---|---|\n| 가 | 1 |\n| 나 | 2 |\n| 다 | 3 |\n\n끝 문단입니다.\n")
    assert made["title"] == "코드와 표" and made["sent"]["continued"] == 2
    assert [n for n in made["notices"] if n["code"] == "joined"][0]["text"].startswith("답이 길어 2번")
    second_prompt, third_prompt = (c.prompt for c in model.calls[1:])
    assert "[끊긴 답의 끝]" in second_prompt and wiki_longgen.IN_FENCE.strip() in second_prompt
    assert wiki_longgen.IN_TABLE.strip() in third_prompt and "def first" in third_prompt
    assert ("rest", {"rest": [1, wiki_longgen.MAX_CONTINUE]}) in seen and ("rest", {"rest": [2, wiki_longgen.MAX_CONTINUE]}) in seen


def test_a_reply_that_never_ends_is_refused_whole(project, model):
    turns = iter(range(1000))
    script(model, lambda prompt: backends.Cut(
        ("요약: x\n===\n" if "[끊긴 답의 끝]" not in prompt else "") + "".join(f"{next(turns)}번째 새 줄입니다.\n" for _ in range(9))))
    message = refused(project, {"mode": "new", "ask": "길게", "evidence": False}, "cut")
    assert f"{wiki_longgen.MAX_CONTINUE}번까지 이어 받아도" in message
    assert len(model.calls) == 1 + wiki_longgen.MAX_CONTINUE


def test_long_reference_material_is_read_in_chunks_and_every_source_is_accounted(project, model):
    rel = note(project)
    paths = [note(project, f"# 참고{n}\n\n" + f"머리{n} " + f"가나다라{n} " * 15_000 + f" 꼬리{n}\n", f"참고{n}")
             for n in range(3)]
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "긴 대화")["id"]
    for n in range(3):   # (one answer of a chat is at most chats.MAX_TEXT)
        store.append(cid, {"question": f"환불{n}?", "text": ("대화머리 " if n == 0 else "") + "답입니다 " * 15_000
                           + (" 대화꼬리" if n == 2 else "")})
    sizes = [len(wiki_ai.reference_text(wiki.find(project, p))) for p in paths]
    assert sum(sizes) > 3 * 60_000   # each far over the old cap of all of them together

    def answer(prompt):
        if "자료 읽기" in prompt:
            lines = []
            for tag in tags(prompt):
                lines.append(f"### {tag}")
                lines.append("관계없음" if "참고2" in tag else f"- {tag} 에서 고른 사실")
            return "\n".join(lines)
        return "요약: 고쳤습니다.\n===\n새 문단입니다."
    script(model, answer)
    result = propose(project, given(project, rel, refs=paths, chats=[cid]))
    reads = [c.prompt for c in model.calls if "자료 읽기" in c.prompt]
    assert len(reads) >= 5 and all(len(p) < wiki_longgen.CHUNK + 10_000 for p in reads)
    for n in range(3):   # every part of every note was read
        assert any(f"머리{n}" in p for p in reads) and any(f"꼬리{n}" in p for p in reads)
    assert any("대화머리" in p for p in reads) and any("대화꼬리" in p for p in reads)
    final = model.calls[-1].prompt
    assert "자료 읽기" not in final and f"### 참고0 ({paths[0]})" in final and "### 대화: 긴 대화" in final
    assert "참고2" not in final.split("[참고 노트]", 1)[1] and wiki_ai.DIGEST_RULE in final
    material = result["sent"]["material"]
    assert material == {"total": 4, "used": 3, "unused": [f"참고2 ({paths[2]})"], "digested": True}
    assert result["sent"]["refs"] == paths and result["sent"]["chats"] == ["긴 대화"]
    notice = next(n for n in result["notices"] if n["code"] == "sources")
    assert notice["text"].startswith("자료 4개 중 3개 사용") and paths[2] in notice["text"]


def test_a_chunk_the_model_cannot_take_is_halved(project, model):
    rel = note(project)
    big = note(project, "# 큰\n\n" + "가나다라 " * 30_000 + "\n", "큰")

    def answer(prompt):
        if "자료 읽기" in prompt and len(prompt) > 30_000:
            return backends.BackendError("prompt is too long: maximum context length is 8192 tokens")
        if "자료 읽기" in prompt:
            return "\n".join(f"### {tag}\n- 사실" for tag in tags(prompt))
        return "요약: 고쳤습니다.\n===\n새 문단입니다."
    script(model, answer)
    result = propose(project, given(project, rel, refs=[big]))
    assert result["sent"]["material"]["used"] == 1
    reads = [len(c.prompt) for c in model.calls if "자료 읽기" in c.prompt]
    assert reads[0] > 30_000 and len([n for n in reads if n <= 30_000]) >= 6   # refused, then read in halves


def test_a_long_new_note_is_written_section_by_section(project, model):
    paths = [note(project, f"# 자료{n}\n\n" + f"내용{n} " * 20_000 + "\n", f"자료{n}") for n in range(2)]
    heads = ["배경", "규칙", "예외"]

    def answer(prompt):
        if "자료 읽기" in prompt:
            return "\n".join(f"### {tag}\n- 고른 사실" for tag in tags(prompt))
        if "새 문서의 개요" in prompt:
            return "제목: 긴 규칙 문서\n요약: 규칙을 모았습니다.\n===\n" + "\n".join(f"- {h}" for h in heads)
        if "일관성 점검" in prompt:   # 자동 picks 보통 here: the sections are checked against each other
            return '{"problems": []}'
        number = int(re.search(r"\[이번 섹션\] (\d)/3", prompt)[1])
        if number == 2 and "[끊긴 답의 끝]" not in prompt:
            return backends.Cut("===\n## 규칙\n" + "규칙 문장입니다." * 10 + "\n둘째 줄이 여기서")
        if number == 2:
            return "둘째 줄이 여기서 끝납니다.\n" + wiki_longgen.END
        return f"===\n## {heads[number - 1]}\n{heads[number - 1]} 본문입니다."
    script(model, answer)
    seen = []
    made = asyncio.run(wiki_ai.propose(project, CHOICE, {"mode": "new", "ask": "긴 문서로 정리", "evidence": False,
                                                         "refs": paths},
                                       lambda name, progress=None: seen.append((name, progress))))
    assert made["title"] == "긴 규칙 문서" and made["summary"] == "규칙을 모았습니다." and made["sent"]["sections"] == 3
    assert made["text"] == ("## 배경\n\n배경 본문입니다.\n\n## 규칙\n\n" + "규칙 문장입니다." * 10
                            + "\n둘째 줄이 여기서 끝납니다.\n\n## 예외\n\n예외 본문입니다.\n")
    assert made["text"].count("## 규칙") == 1 and made["sent"]["continued"] == 1
    sections = [c.prompt for c in model.calls if "새 문서의 한 섹션" in c.prompt]
    assert all("[개요] <<<" in p and "1. 배경\n2. 규칙\n3. 예외" in p and "### 자료0" in p for p in sections)
    progress = [p for name, p in seen if name == "section"]
    assert [p["section"] for p in progress] == [[1, 3], [2, 3], [3, 3]]
    plain = [(name, {k: v for k, v in (p or {}).items() if k != "workers"}) for name, p in seen]   # several at once
    assert ("rest", {"section": [2, 3], "rest": [1, wiki_longgen.MAX_CONTINUE]}) in plain
    assert any(name == "sources" and p["sources"][1] >= 1 for name, p in seen)


def test_section_progress_is_shown_by_the_route(project, model):
    paths = [note(project, f"# 자료{n}\n\n" + f"내용{n} " * 20_000 + "\n", f"자료{n}") for n in range(2)]

    def answer(prompt):
        if "자료 읽기" in prompt:
            return "\n".join(f"### {tag}\n- 고른 사실" for tag in tags(prompt))
        if "새 문서의 개요" in prompt:
            return "제목: 문서\n요약: 요약.\n===\n- 하나\n- 둘\n- 셋"
        if "[이번 섹션] 2/3" in prompt:
            model.hold = True   # the next call, the third section's, waits
        return "===\n본문"
    script(model, answer)
    with client(project.root.parent) as c:
        assert post(c, AI, {"mode": "new", "ask": "정리", "evidence": False, "refs": paths}).status_code == 202
        job = lambda: c.get(AI).json()["jobs"][-1]  # noqa: E731  (the newest wiki job)
        shown = until(lambda: (d := job())["progress"] and d["progress"].get("section") == [3, 3] and d)
        assert shown["stage"] == "section" and shown["running"]
        model.hold = False
        done = until(lambda: (d := job())["running"] is False and d)
        assert done["result"]["sent"]["sections"] == 3 and done["result"]["text"].count("## ") == 3


def test_a_long_scope_is_changed_part_by_part(project, model):
    body = "# 긴\n\n" + "\n\n".join(f"## 절 {n}\n\n" + "고칠 말입니다. " * 400 for n in range(60)) + "\n"
    rel = note(project, body, "긴")
    base = held_text(project, rel)
    start = base.index("## 절 0")
    assert len(base) - start > 3 * wiki_longgen.SCOPE_PART
    script(model, lambda prompt: "요약: 다듬음\n===\n" + sent_scope(prompt).replace("고칠 말", "고친 말"))
    seen = []
    made = asyncio.run(wiki_ai.propose(project, CHOICE, given(project, rel, start, len(base)),
                                       lambda name, progress=None: seen.append((name, progress))))
    assert made["text"] == base.replace("고칠 말", "고친 말")
    parts = made["sent"]["sections"]
    assert parts >= 4 and len(model.calls) == parts and made["summary"].startswith(f"긴 범위를 {parts}부분으로")
    assert all(len(sent_scope(c.prompt)) <= wiki_longgen.SCOPE_PART for c in model.calls)
    assert all(f"{parts}개로 나눈 것 중" in c.prompt for c in model.calls)
    assert [p["section"] for name, p in seen if name == "section"] == [[n, parts] for n in range(1, parts + 1)]
    script(model, lambda prompt: "===\n" + sent_scope(prompt))   # each part answered as it was sent
    made = propose(project, given(project, rel, start, len(base)))
    assert made["unchanged"] and made["text"] == base
    script(model, lambda prompt: "불가: 못 합니다" if "3번째 부분" in prompt else "===\n" + sent_scope(prompt))
    assert "못 합니다" in refused(project, given(project, rel, start, len(base)), "refused")


def test_a_result_over_the_persons_limit_is_refused_never_cut(project, model, monkeypatch):
    model.reply = "제목: 긴\n===\n" + "가" * 1500
    monkeypatch.setattr(wiki_limits, "limit", lambda: 1000)
    message = refused(project, {"mode": "new", "ask": "써 줘", "evidence": False}, "too_large")
    assert "설정한 노트 크기 제한(1,000자)" in message and "넣지 않았습니다" in message and "1,501자" in message
    monkeypatch.setattr(wiki_limits, "limit", lambda: None)
    rel = note(project, "# 메모\n\n" + "나" * 900 + "\n")
    monkeypatch.setattr(wiki_limits, "limit", lambda: 1000)
    base = held_text(project, rel)
    model.reply = "===\n" + "다" * 1500
    message = refused(project, given(project, rel, base.index("나"), len(base)), "too_large")
    assert "AI 제안을 적용한 문서" in message and "넣지 않았습니다" in message


def test_stopping_stops_between_continuations(project, model):
    started = []

    def answer(prompt):
        started.append(prompt)
        if len(started) == 2:
            model.hold = True
        return backends.Cut(("요약: x\n===\n" if len(started) == 1 else "") + f"{len(started)}번째 긴 줄입니다. " * 20)
    script(model, answer)

    async def run():
        task = asyncio.create_task(wiki_ai.propose(project, CHOICE, {"mode": "new", "ask": "써", "evidence": False}))
        while len(started) < 2:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    model.hold = False
    assert len(model.calls) == 3 and len(started) == 2   # the third call waited, and never answered


def test_the_folder_proposal_is_continued(project, model):
    from test_wiki_bulk import note as page
    with client(project.root.parent) as c:
        a = page(c, "", "분기 매출")
        whole = json.dumps({"folders": [{"name": "영업", "existing": None, "pages": [a]}], "why": "분기별 매출 노트를 모읍니다"},
                           ensure_ascii=False)
        replies = [backends.Cut(whole[:70]), whole[40:]]
        script(model, lambda prompt: replies.pop(0))
        found = post(c, API + "/organize")
        assert found.status_code == 200, found.text
        assert [g["name"] for g in found.json()["folders"]] == ["영업"] and len(model.calls) == 2
