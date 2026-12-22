"""Mail analysis is calculated from selected evidence, never a second mailbox read."""
import datetime as dt
import json
import re

from askdb import agent, chats, mail_report as mr, schedule, visuals, web, wiki_send
from askdb.config import Project
from test_note_chat_web import CHATS, answered, ask, client, model, post, shop  # noqa: F401


def messages(count=200):
    for n in reversed(range(count)):
        sender, receiver = n % 10, (n + 1) % 10
        display = f"이름{sender}" if n % 20 < 10 else f"별칭{sender}"
        yield {"id": f"사내자료/{n}.eml", "subject": ("Re: " if n >= 3 else "") + ("검증", "납기", "설치")[n % 3],
               "date": str(dt.date(2026, 1, 1) + dt.timedelta(days=n // 5)),
               "sender": f"{display} <p{sender}@company.invalid>", "to": f"이름{receiver} <p{receiver}@company.invalid>",
               "cc": "", "owner": "이름1 <p1@company.invalid>", "status": "완료" if n == count - 1 else "진행"}


def test_200_mails_aliases_chronology_counts_and_overlaps():
    data = list(messages())
    issues, roles, last, sent, events, flows, total = mr.summarize(data + [data[0]])
    assert total == sum(events.values()) == sum(sent.values()) == 200
    assert len(roles) == 10 and set(sent.values()) == {20}
    assert sorted(x.total for x in issues.values()) == [66, 67, 67]
    assert sum(flows.values()) == 200 and len(issues) == 3
    text, fields = mr.report(data)
    assert fields["mail_report"] == {"count": 200, "issues": 3}
    assert "@" not in text and "사내자료" not in str(fields)
    assert not visuals.check_fences(text)
    days = re.findall(r"(?m)^\| (2026-\d+-\d+) \|", text)
    assert days == sorted(days) and len(days) == 120
    timeline = schedule.parse(text.split("```timeline")[1].split("```")[0].strip(), "timeline")
    assert not timeline.unknown and len(timeline.items) == 3
    assert text.count("2026-01-01~2026-02-09") == 3
    assert len(fields["evidence"]) == 3 and all(i["kind"] == "mail" for i in fields["evidence"])


def test_sparse_rows_unknown_fields_and_controlled_output():
    rows = [{"subject": "", "date": "", "id": "a", "sender": ""},
            {"subject": "Re: ```html\n<script>bad</script>", "date": "2026-11-11", "id": "b",
             "sender": "/o=회사/ou=내부/cn=비공개", "to": "받는이 <d@example.test>"}]
    text, _ = mr.report(rows, "http://intranet:123/body 이메일 a@example.test", True)
    assert "날짜 미상" in text and "확인 필요" in text and "일부만" in text
    assert all(raw not in text for raw in ("intranet", "@", "비공개", "<script", "```html"))
    assert mr.report([]) is None
    assert not mr.wanted({"question": "메일 보내는 방법"})
    assert not mr.wanted({"question": "지난주 업무 분석"})


def test_long_threads_aggregate_across_every_batch():
    text, fields = mr.report(messages(4203))
    assert fields["mail_report"]["count"] == 4203 and text.count("| 날짜 | 이슈 |") > 1
    assert "4,203통" in text and "1,401통" in text


def test_headers_are_supported_without_a_query():
    row = "제목: 일정\n보낸 사람: 아라 <a@company.invalid>\n받는 사람: 나래\n참조: 지민\n날짜: 2026-04-01\n\n내용"
    reply = agent.Answer(evidence=[{"content": row, "path": "경로"}])
    text, fields = mr.report(mr.headers(reply))
    assert "아라" in text and "나래" in text and "지민" in text and "참조" in text and "@" not in text
    assert "경로" not in str(fields)


def test_job_and_save_keep_all_sections_without_leaking_addresses(shop, model, monkeypatch):
    class Fake:
        async def __call__(self, project, prompt, history, choice, on_query, enter, **kwargs):
            data = list(messages())
            keys = list(data[0])
            return agent.Answer(text="납기 確認이 필요합니다.", result={"columns": keys,
                                "rows": [list(x.values()) for x in data]}), None

    monkeypatch.setattr(web, "answered", Fake())
    base = CHATS.format("shop")
    with client(shop) as c:
        cid = post(c, base, {"type": "chat", "parent": None}).json()["node"]["id"]
        assert ask(c, "shop", cid, "메일을 분석해줘").status_code == 202
        entry = answered(c, base, cid)["entries"][-1]
        assert not entry["error"], entry["error"]
        assert entry["mail_report"]["count"] == 200 and "확인" in entry["text"]
        assert "company.invalid" not in json.dumps(entry)
    project = Project(shop / "shop")
    saved = wiki_send.save(project, chats.ChatStore(project), cid, entry)
    page = (project.wiki / saved["path"]).read_text(encoding="utf-8")
    assert "status: reviewed" in page and entry["text"] in page


def test_equal_paths_in_different_sources_keep_their_own_counts_and_references():
    rows = [[src, f"{i}.eml", f"{src} topic {i}", "A"] for src in ["north", "south"] for i in range(254)]
    for order in (rows, list(reversed(rows))):
        answer = agent.Answer(result={"columns": ["source", "path", "subject", "sender"], "rows": order + order[:10]})
        issues, *_, total = mr.summarize(mr.headers(answer))
        assert total == len(issues) == len({issue.ref for issue in issues.values()}) == 508
    evidence = [{"source": src, "path": "0.eml", "content": f"제목: {subject}\n보낸 사람: A"}
                for src, subject in (("north", "주문"), ("south", "납품"), ("north", "주문"))]
    text, fields = mr.report(mr.headers(agent.Answer(evidence=evidence)))
    assert fields["mail_report"]["count"] == 2 and len({item["path"] for item in fields["evidence"]}) == 2
    assert "north" not in text + str(fields) and "south" not in text + str(fields)


def test_quoted_surnames_and_multiple_recipients():
    row = {"sender": '"Doe, John" <a@example.test>', "to": 'Erin <e@example.test>; "Kim, J" <j@example.test>, 아라'}
    _, roles, _, sent, _, flows, _ = mr.summarize([row])
    assert set(roles) == {"Doe, John", "Kim, J", "Erin", "아라"}
    assert sent == {"Doe, John": 1} and len(flows) == 3
    text, _ = mr.report([row])
    assert "참여자 4명" in text and "example.test" not in text
