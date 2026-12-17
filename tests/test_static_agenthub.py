"""The 허브 tab of the 에이전트 view (docs/agent-contract.md, Phase 4, the member side), read as text."""
import re

from askdb import web
from test_static import BANNED, static_files

CALLS = (('app.api("/api/peer")', "`GET /api/peer`"), ('app.api("/api/peer/hubs")', "`GET /api/peer/hubs`"),
         ('"/api/peer/hubs", "POST"', "`POST /api/peer/hubs`"),
         ('app.api(hubPath(hub.id), "DELETE")', "`DELETE /api/peer/hubs/{id}`"),
         ("`${hubPath(hub.id)}/members`", "`GET /api/peer/hubs/{id}/members`"),
         ("`${hubPath(hub.id)}/pair`, \"POST\"", "`POST /api/peer/hubs/{id}/pair`"),
         ('app.api("/api/peer/joins")', "`GET /api/peer/joins`"))


def read(name: str) -> str:
    return static_files()[name]


def test_the_tab_cannot_inject_markup_or_style():
    text = read("agenthub.js")
    for banned in BANNED:
        assert banned not in text, banned
    assert "회사" not in text and "사내" not in text
    assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty|https?://|document\.createElement|console\.", text)
    assert "localStorage" not in text and "window.open" not in text


def test_the_tab_calls_only_the_contract():
    text = read("agenthub.js")
    contract = (web.STATIC.parent.parent / "docs" / "agent-contract.md").read_text(encoding="utf-8")
    for call, row in CALLS:
        assert call in text, call
        assert row in contract, row
    named = set(re.findall(r"[\"'`](/api/[^\"'`$?]*)", text))
    assert named <= {"/api/peer", "/api/peer/hubs", "/api/peer/hubs/", "/api/peer/joins"}, named
    # a code is in a request body, never in an address
    assert "{ code: code.value.trim() }" in text and "hashOf(" not in text


def test_the_tab_says_what_the_brief_says():
    text, agent = read("agenthub.js"), read("agent.js")
    for words in ("허브 코드 넣기", "승인 기다리는 중", "연결됨", "나가기", "디렉터리", "공유 요청 보내기", "PH1-",
                  "상대 화면의 숫자와 같은지 전화나 메신저로 확인하세요", "암호화", "누가 누구와 얼마나"):
        assert words in text, words
    assert '["hub", "허브"]' in agent and "hubTab.enter()" in agent and "hubTab.leave()" in agent
