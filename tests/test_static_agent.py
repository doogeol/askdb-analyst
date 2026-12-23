"""The 에이전트 screens (docs/agent-contract.md, Phase 1), read as text. The behaviour is checked in the browser."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import BANNED, static_files

FILES = ("agent.js", "agentjobs.js", "agentsubs.js", "agentshare.js", "agenthub.js", "agentinbox.js", "agent.css")
# The contract's paths the screens call, as they stand in the code (templates shortened to their fixed parts).
CALLS = ('"/sched"', 'api("/sched/options")', 'api("/sched", "POST"', '"/api/sched/settings"', '"/api/sched/settings", "PUT"',
         "`/sched/${encodeURIComponent(id)}`", '"PATCH", { enabled: value }', '"PATCH", bodyOf(v, false)', '"DELETE"',
         "`${jobPath(job.id)}/run`", "`${jobPath(job.id)}/stop`", "`${jobPath(job.id)}/reclaim`",
         "`${jobPath(jid)}/proposals/${encodeURIComponent(pid)}`", "}/apply`", "}/discard`",
         "`${jobPath(job.id)}/proposals/apply-all`", "`${jobPath(job.id)}/runs/${encodeURIComponent(run.id)}/undo`",
         '"/wiki/diff"', "`${base}/agent/attention`")


def read(name: str) -> str:
    return static_files()[name]


def test_the_new_files_cannot_inject_markup_or_style():
    for name in FILES:
        text = read(name)
        for banned in BANNED:
            assert banned not in text, (name, banned)
        assert "회사" not in text and "사내" not in text, name
        if name.endswith(".js"):
            assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty", text), name
        assert "localStorage" not in text and "window.open" not in text, name
    assert not re.search(r"https?://|document\.createElement",
                         "".join(read(name) for name in FILES if name.endswith(".js")))
    css = read("agent.css")
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)


def test_the_menu_has_the_new_row_between_data_and_wiki():
    page = read("index.html")
    menu = re.search(r'<nav id="tabs".*?</nav>', page, re.S).group(0)
    order = re.findall(r'<a data-view="(\w+)"', menu)
    assert order == ["ask", "dash", "wiki", "calendar", "stickies", "sources", "agent", "hub", "stats", "settings"]
    assert 'id="i-agent"' in page and 'id="v-agent"' in page and 'data-sec="agent"' in page
    assert 'href="/static/agent.css"' in page


def test_the_app_routes_the_view_and_shows_the_count():
    app, agent = read("app.js"), read("agent.js")
    assert 'import * as agent from "./agent.js";' in app and app.count("agent.refresh();") == 2
    assert 'view === "agent" && arg?.tab' in app and 'view === "agent" && rest[0]' in app
    assert 'app.setBadge("agent", found.count)' in agent
    for words in ("예약 작업", "내 구독 관리", "나의 작업 공유하기", "확인할 것"):
        assert words in agent, words
    assert "다음 버전에서 쓸 수 있습니다." not in agent
    assert "subsTab.enter(job, sub)" in agent and "shareTab.enter()" in agent
    assert 'pairing: "share", inbox: "share", outbox: "subs"' in agent


def test_the_screens_call_only_the_contract():
    text = read("agent.js") + read("agentjobs.js")
    for call in CALLS:
        assert call in text, call
    named = set(re.findall(r"[\"'`](/(?:api|sched|agent|wiki)[^\"'`$]*)", text))
    assert named <= {"/api/sched/settings", "/sched", "/sched/options", "/sched/", "/agent/attention", "/wiki/diff"}, named
    assert (web.STATIC.parent.parent / "docs" / "agent-contract.md").read_text(encoding="utf-8").count("/sched") > 5


def test_the_dialog_has_the_eight_parts_in_order():
    jobs = read("agentjobs.js")
    form = jobs[jobs.index('return h("div", { class: "stack ag-form" }'):jobs.index("async function openNew")]
    order = [form.index(mark) for mark in ("kinds,", '"지시"', "read,", '"쓸 곳"', '"언제"', "mode,", "limit,", '"AI 연결"', "summary);")]
    assert order == sorted(order)
    for words in ("무엇을", "읽을 자료", "제안만", "자동 적용(되돌릴 수 있음)", "한도", "전송됩니다.",
                  "구독 내용을 AI로 보내려면 구독에서 따로 동의해야 합니다", "새 예약 작업"):
        assert words in jobs, words
    assert "openDialog" in jobs and 'maxlength: String(limits.instruction)' in jobs


def test_the_job_page_and_the_empty_list_say_what_the_brief_says():
    jobs = read("agentjobs.js")
    for words in ("아직 예약 작업이 없습니다", "지금 실행", "중지", "실행 기록", "되돌리기", "모두 적용", "버리기",
                  "만든 문서는 남습니다", "하루 최대 모델 호출 (모든 예약 작업)", "다시 맡기기"):
        assert words in jobs, words
    assert '"aria-live": "polite"' in jobs and 'error.code !== "changed"' in jobs
    assert "POLL_MS = 5000" in jobs and "views().some(isRunning)" in jobs and "document.hidden" in jobs


# --- Phase 2 ---------------------------------------------------------------------------------------

# Every route the two screens use, as it stands in the code, and the contract row that allows it.
PEER_CALLS = {
    "agentshare.js": (('app.api("/api/peer")', "`GET /api/peer`"), ('app.api("/api/peer", "PUT"', "`PUT /api/peer`"),
                      ('"/api/peer/invites", "POST"', "`POST /api/peer/invites`"),
                      ("`/api/peer/invites/${encodeURIComponent(i.id)}`, \"DELETE\"", "`DELETE /api/peer/invites/{iid}`"),
                      ("}/approve`, \"POST\"", "`POST /api/peer/pending/{rid}/approve`"),
                      ("}/refuse`, \"POST\"", "`POST /api/peer/pending/{rid}/refuse`"),
                      ('peerPath(p.id), "PATCH"', "`PATCH /api/peer/peers/{pid}`"),
                      ('peerPath(p.id), "DELETE"', "`DELETE /api/peer/peers/{pid}`"),
                      ('"/api/peer/address-code", "POST"', "`POST /api/peer/address-code`"),
                      ('api("/peer/shares")', "`GET {base}/peer/shares`"),
                      ('share ? "PATCH" : "POST"', "`POST {base}/peer/shares`"),
                      ('sharePath(s.id), "DELETE"', "`PATCH`/`DELETE {base}/peer/shares/{sid}`"),
                      ("}/preview`)", "`GET {base}/peer/shares/{sid}/preview`"),
                      ("}/options`)", "`GET {base}/peer/shares/{sid}/raw/options`"),
                      ("}/preview?kind=${kind}&ref=", "`GET {base}/peer/shares/{sid}/raw/preview`"),
                      ('api(rawPath(s.id), "POST"', "`POST {base}/peer/shares/{sid}/raw`"),
                      ('encodeURIComponent(r.id)}`, "DELETE"', "`DELETE {base}/peer/shares/{sid}/raw/{rid}`"),
                      ("}/refresh`, \"POST\"", "`POST {base}/peer/shares/{sid}/raw/{rid}/refresh`"),
                      ('"/peer/grants", "PUT"', "`PUT {base}/peer/grants`"),
                      ("`/peer/audit${", "`GET {base}/peer/audit`")),
    "agentsubs.js": (('app.api("/api/peer")', "`GET /api/peer`"), ('"/api/peer/join", "POST"', "`POST /api/peer/join`"),
                     ('app.api("/api/peer/joins")', "`GET /api/peer/joins`"),
                     ("`/api/peer/joins/${encodeURIComponent(join.join)}`, \"DELETE\"", "`DELETE /api/peer/joins/{qid}`"),
                     ('api("/peer/subs")', "`GET {base}/peer/subs`"), ('api("/peer/subs", "POST"', "`POST {base}/peer/subs`"),
                     ("api(subPath(wanted))", "`GET {base}/peer/subs/{sid}`"),
                     ("}/items/${encodeURIComponent(item.id)}`", "`GET {base}/peer/subs/{sid}/items/{iid}`"),
                     ("}/pull`, \"POST\"", "`POST {base}/peer/subs/{sid}/pull`"),
                     ('subPath(sub.id), "PATCH"', "`PATCH {base}/peer/subs/{sid}`"),
                     ("}?keep=${keep}`, \"DELETE\"", "`DELETE {base}/peer/subs/{sid}`"),
                     ("}/address`, \"POST\"", "`POST {base}/peer/subs/{sid}/address`"),
                     ("}/test`, \"POST\"", "`POST {base}/peer/subs/{sid}/test`"),
                     ("}/proposals`).then", "`GET {base}/peer/subs/{sid}/proposals`"),
                     ("}/proposals`, \"POST\"", "`POST {base}/peer/subs/{sid}/proposals`"),
                     ('"PUT", { text: text.value, base_sha: base }', "`PUT {base}/peer/subs/{sid}/items/{iid}`"),
                     ("}/retry`, \"POST\"", "`POST {base}/peer/subs/{sid}/outbox/{oid}/retry`"),
                     ('api(path, "DELETE")', "`DELETE …/outbox/{oid}`")),
    "agentinbox.js": (('api("/peer/inbox")', "`GET {base}/peer/inbox`"),
                      ("api(inboxPath(p.id))", "`GET {base}/peer/inbox/{pid}`"),
                      ("}/apply`, \"POST\"", "`POST {base}/peer/inbox/{pid}/apply`"),
                      ("}/decline`, \"POST\"", "`POST {base}/peer/inbox/{pid}/decline`"),
                      ('api("/peer/edits")', "`GET {base}/peer/edits`"),
                      ('"/peer/edits/undo", "POST", { page: edit.page, sha: edit.sha }', "`POST {base}/peer/edits/undo`")),
    "wikitree.js": (("`${app.base()}/peer/bound`", "`GET {base}/peer/bound`"),),
}


@pytest.mark.parametrize("name", sorted(PEER_CALLS))
def test_the_peer_screens_call_only_the_contract(name):
    text = read(name)
    contract = (web.STATIC.parent.parent / "docs" / "agent-contract.md").read_text(encoding="utf-8")
    for call, row in PEER_CALLS[name]:
        assert call in text, call
        assert row in contract, row
    if name == "wikitree.js":
        assert set(re.findall(r"/peer/[\w/]+", text)) == {"/peer/bound"}
        return
    named = set(re.findall(r"[\"'`](/(?:api|peer|sched|agent)[^\"'`$?]*)", text))
    assert named <= {"/api/peer", "/api/peer/invites", "/api/peer/invites/", "/api/peer/pending/", "/api/peer/peers/",
                     "/api/peer/address-code", "/api/peer/join", "/api/peer/joins", "/api/peer/joins/",
                     "/peer/shares", "/peer/shares/", "/peer/grants", "/peer/audit", "/peer/subs", "/peer/subs/",
                     "/peer/inbox", "/peer/inbox/", "/peer/edits", "/peer/edits/undo"}, named


def test_codes_and_digits_stay_text_and_the_firewall_line_is_only_copied():
    share, subs = read("agentshare.js"), read("agentsubs.js")
    assert 'h("p", { class: "ag-digits num" }, p.digits)' in share and 'h("p", { class: "ag-digits num" }, join.digits)' in subs
    # a code is in a request body or on the page, never in an address
    assert not re.search(r"[?&/]\$?\{?[^`\"']*\bcode\b[^`\"']*`", share + subs) and "hashOf(" not in share + subs
    assert "{ code: code.value.trim() }" in subs
    # the firewall sentence is shown and copied, never sent or run
    assert share.count("at.firewall") == 3 and "copyText(at.firewall" in share
    assert not re.search(r"api\([^)]*firewall", share)
    # pictures of another PC are never loaded: no image hook for the markdown, no img element
    assert "image:" not in subs and "embed:" not in subs and '"img"' not in subs


def test_the_peer_screens_say_what_the_brief_says():
    share, subs = read("agentshare.js"), read("agentsubs.js")
    for words in ("공유 켜기", "연결 상태", "공유 묶음", "새 묶음", "받는 사람이 자기 AI로 보내도 됨", "받는 사람이 자기 AI로 보내면 안 됨",
                  "근거 파일 이름 숨기기", "원본 자료 포함(권장하지 않음)",
                  "대시보드 공유는 대시보드 기능이 합쳐진 뒤에 쓸 수 있습니다", "모양을 알 수 없는 비밀값과 그림 속 내용은 가릴 수 없습니다",
                  "권한 거두기", "연결 끊기", "초대 코드 만들기", "받을 사람에게만 보내세요", "승인 대기",
                  "상대 화면의 숫자와 같은지 전화나 메신저로 확인하세요", "승인", "거절", "기록", "새 주소 코드 만들기"):
        assert words in share, words
    for words in ("구독 추가", "초대 코드", "상대 화면의 숫자와 같은지 확인하세요", "승인 기다리는 중", "내 검색에 포함", "내 AI로 보내기",
                  "가져온 것", "대기 중인 전송", "새 주소 코드 넣기", "연결 시험", "구독 끊기", "지금 가져오기", "다음 시도"):
        assert words in subs, words
    assert "setTimeout(poll, JOIN_MS)" in subs and "alive = false" in subs and "JOIN_MS = 5000" in subs
    assert 'import { check, field, group, scheduleControl, whenOf } from "./agentjobs.js";' in subs
    assert "in_search: false, to_ai: false" in subs and "s.ai_allowed === false" in subs


# --- Phase 3 ---------------------------------------------------------------------------------------

def test_the_proposal_and_edit_screens_say_what_the_brief_says():
    inbox, subs, share = read("agentinbox.js"), read("agentsubs.js"), read("agentshare.js")
    for words in ("받은 제안", "보낸 뒤 문서가 바뀌었습니다", "적용", "거절", "다른 PC가 고친 문서", "고침`", "되돌리기",
                  "그 뒤에 고쳐져 되돌릴 수 없습니다. 기록을 엽니다", "기록 보기"):
        assert words in inbox, words
    for words in ("제안 보내기", "새 노트 제안", "편집", "보낸 제안과 그 결과", "상대 PC에 아직 보내지 못함", "내 글", "상대 PC의 지금 글",
                  "내 글로 다시 보내기", "상대 글 받기", "상대 PC에서 이 문서를 고치는 중입니다. 제안으로 보낼까요?", "제안으로 보냈습니다",
                  "다시 보내기", "버리기"):
        assert words in subs, words
    # the reason is at most 500, the changed answers are handled, the history opens as the wiki opens it
    assert 'id: "in-reason", maxlength: "500"' in inbox and inbox.count('error.code') == 2
    assert "openHistoryOf(edit.page)" in inbox and "export function openHistoryOf(path)" in read("wiki.js")
    assert "inbox.cards(received)" in share and 'node.id = "sh-audit-card"' in share
    agent = read("agent.js")
    assert 'pairing: "sh-pending-card", inbox: "sh-inbox-card"' in agent and "shareTab.reveal(" in agent
    # the editor sends the text without the front matter of the copy, and never writes the copy
    assert 'reply.text.replace(FRONT_MATTER, "")' in subs and "waiting?.base_sha || reply.sha" in subs and "theirs.sha" in subs


def test_the_wiki_tree_section_is_read_only_and_hidden_without_subscriptions():
    tree = read("wikitree.js")
    part = tree[tree.index("// --- 구독 (design-agent"):tree.index("// --- drawing")]
    assert "bound.hidden = !subs.length" in part and "hidden: true" in part
    for banned in ("PATCH", "DELETE", "PUT", "POST", "rename", "move(", "삭제", "이름 바꾸기", "옮기", "draggable"):
        assert banned not in part, banned
    assert "m.openItem(sub, item)" in part and 'import("./agentsubs.js")' in part and part.count("paintBound") == 1 and tree.count("paintBound();") == 1
    assert "fill(list, tree.el, tree.bound)" in read("wiki.js")


def test_text_of_another_pc_is_only_drawn_by_the_sanitised_path():
    subs, inbox = read("agentsubs.js"), read("agentinbox.js")
    assert subs.count("markdown(reply.text)") == 1 and 'from "./markdown.js"' in subs
    for name, text in (("agentinbox.js", inbox), ("wikitree.js", read("wikitree.js"))):
        assert "markdown.js" not in text and "wikimd.js" not in text, name
    assert "text.value = full.proposed" in inbox and "drawDiff({ before: full.current, after: full.proposed })" in inbox


JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def test_job_settings_keep_the_destination_and_never_replace_a_missing_folder_by_name(tmp_path):
    """A settings edit must preserve the full wiki path or the exact chat folder, even after a rename."""
    engine = [str(JSC), "-m"] if JSC.is_file() else [shutil.which("node")]
    if not engine[0]:
        pytest.skip("no JavaScript engine here")
    probe = tmp_path / "form.mjs"
    source = re.sub(r"^import [^;]+;", "", read("agentjobs.js"), flags=re.M)
    probe.write_text(source + """
list = { defaults: { target_wiki: "백과", target_chat: "예약 작업", budget: {} },
         kinds: [{id:"encyclopedia", ready:true}, {id:"ask", ready:true}] };
options = { wiki_folders: ["업무/아침"], chat_folders: [
  {id:"f1111111111", title:"아침", path:"제품/아침"}, {id:"f2222222222", title:"아침", path:"개발/아침"}] };
const scheduled = bodyOf({...blank(list.defaults), kind:"ask", name:"일일 보고", instruction:"메일 요약"}, true);
const edit = (target) => bodyOf(fromJob({...scheduled, target}), false);
const wiki = edit({wiki_folder:"업무/아침", chat_folder:null});
const changed = bodyOf({...fromJob(wiki), kind:"encyclopedia"}, false);
const digest = bodyOf(fromJob({...wiki, kind:"digest"}), false);
const restored = bodyOf({...fromJob(changed), kind:"ask"}, false);
const subscription = fromJob({...digest, inputs:{...digest.inputs, subs:["sub"]}});
let wholeProject = false;
try { bodyOf({...subscription, kind:"ask"}, false); wholeProject = true; } catch {}
const scoped = bodyOf({...subscription, kind:"ask", sources:["메일"]}, false);
const picked = edit({chat_folder:"예전 이름", chat_folder_id:"f2222222222", wiki_folder:null});
const legacy = edit({chat_folder:"기존 폴더", wiki_folder:null});
let missing = false;
try { edit({chat_folder:"아침", chat_folder_id:"f3333333333", wiki_folder:null}); }
catch (error) { missing = !!error.message; }
(globalThis.print || console.log)(JSON.stringify([scheduled, wiki, picked, legacy, missing, changed, digest, restored, wholeProject, scoped]));
""", encoding="utf-8")
    result = subprocess.run([*engine, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    scheduled, wiki, picked, legacy, missing, changed, digest, restored, whole_project, scoped = json.loads(result.stdout)
    assert scheduled["when"]["at"] == "07:00" and scheduled["when"]["catch_up"] is True
    assert wiki["target"] == {"wiki_folder": "업무/아침", "chat_folder": None}
    assert wiki["mode"] == "auto" and "enabled" not in wiki
    assert picked["target"] == {"wiki_folder": None, "chat_folder": "아침", "chat_folder_id": "f2222222222"}
    assert legacy["target"] == {"wiki_folder": None, "chat_folder": "기존 폴더"}
    assert missing
    assert changed["mode"] == "suggest" and digest["mode"] == "auto"
    assert restored == wiki
    assert not whole_project
    assert scoped["inputs"] == {"subs": [], "sources": ["메일"], "wiki": []}
    assert scoped["target"] == wiki["target"]


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScript engine here")
def test_every_script_parses():
    # one syntax error in any module keeps the whole app from loading
    for path in sorted(web.STATIC.glob("*.js")):
        run = subprocess.run([str(JSC), "-e", f"checkModuleSyntax(readFile({str(path)!r}))"],
                             capture_output=True, text=True, timeout=30)
        assert run.returncode == 0 and "Error" not in run.stdout + run.stderr, (path.name, run.stdout, run.stderr)


# --- Phase 3b --------------------------------------------------------------------------------------

def test_raw_sources_are_off_and_confirmed():
    share, subs = read("agentshare.js"), read("agentsubs.js")
    for words in ("원본 자료 포함(권장하지 않음)", "이 파일들의 글이 상대 PC에 복사됩니다. 되돌릴 수 없습니다.",
                  "목록 보고 넣기", "동의하고 넣기", "다시 만들기", "빼기"):
        assert words in share, words
    block = share[share.index("function rawBlock"):share.index("// §8.1: what leaves the PC")]
    assert "checked" not in block and "check(" not in block  # nothing is ticked
    assert "open: rawOpen.has(s.id)" in block and "confirm = reply.confirm" in block
    assert '"POST", { kind, ref, confirm }' in block
    assert 'reply.kind === "source_doc" ? h("pre"' in subs
