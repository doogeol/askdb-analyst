"""중요 키워드 색 강조: the marker rule and the auto rule are the same in keywords.js and askdb/keywords.py,
markdown.js draws marks only where they belong, and the auto rule marks nothing it should not."""
import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from askdb import keywords as K

STATIC = Path(K.__file__).parent / "static"
KW_JS = STATIC / "keywords.js"
MD_JS = STATIC / "markdown.js"

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

# A minimal DOM for ui.js h(): enough to render markdown and read back the tree.
FAKE_DOM = """
globalThis.document = { createElement(tag) { return { tag, attrs: {}, children: [],
  setAttribute(k, v) { this.attrs[k] = String(v); }, addEventListener() {},
  append(...c) { this.children.push(...c); } }; } };
const tree = (n) => typeof n === "string" ? n : { tag: n.tag, cls: n.attrs.class || null, kids: n.children.map(tree) };
const CTX = { codeBlock: (t) => document.createElement("pre"), openExternal() {},
  table: (align, head, rows) => { const t = document.createElement("table");
    const hr = document.createElement("thead"); for (const c of head) { const th = document.createElement("th"); th.append(...c); hr.append(th); }
    const tb = document.createElement("tbody"); for (const r of rows) for (const c of r) { const td = document.createElement("td"); td.append(...c); tb.append(td); }
    t.append(hr, tb); return t; } };
const draw = (src, extra = {}, opts) => M.render(M.parse(src, opts), { ...CTX, ...extra }).map(tree);
"""


def js(tmp_path, body: str, **given):
    """Runs `body` with keywords.js as K and markdown.js as M; `out(value)` gives the value back."""
    node = "node" in ENGINE[0]
    path = (lambda p: p.as_uri()) if node else str
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as K from {json.dumps(path(KW_JS))};\n"
        f"import * as M from {json.dumps(path(MD_JS))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n"
        + FAKE_DOM + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


# --- the marker rule -----------------------------------------------------------------------------------------

MANY = " ".join(f"{{{{k:a{i}}}}}" for i in range(14))
FIXTURES = [
    "", "평범한 문장", "{{k:핵심}}", "{{n:12.5%}} 증가", "{{w:주의}} 필요", "{{d:결정}}입니다", "{{t:orders}} 표",
    "{{x:모르는 종류}}", "{{K:대문자}}", "{{1:숫자}}", "{{k:열림", "{{k:{{n:1}}}}", "{{k:}}", "{{k:   }}",
    "{{k:" + "가" * 60 + "}}", "{{k:" + "가" * 61 + "}}", "{{k:" + "x" * 250 + "}}",
    MANY, MANY + "\n" + MANY, "{{ template }}", "{{name}}", "{", "}", "{{", "}}", "{{k", "{{k:", "a } b { c", "}}}}",
    "{{{k:x}}}", "{{k:x}}}", "{{k:<img src=x onerror=alert(1)>}}", "{{k:</span><script>alert(1)</script>}}",
    "{{k:a\nb}}", "{{k:a`b`}}", "{{k:a}b}}", "{{n:3}}{{n:4}}", "텍스트 {{w:위험}} 끝", "{{k:a}} {{zz:b}} {{t:c}}",
    "끝에 {", "끝에 {{", "끝에 {{n", "끝에 {{n:", "끝에 {{n:12", "끝에 {{n:12}", "끝에 {{n:12}}", "끝에 {{ 템플릿",
    "{{k:{{n:1}} 남음}} 뒤 }}", "줄\n{{k:a}}\n{{k", "{{w:경고}}{{d:결론}}{{t:x.y}}",
]


def py_marker(source):
    parts, held = K.split(source)
    _, partial_held = K.split(source, True)
    return {"parts": parts, "held": held, "pheld": partial_held, "strip": K.strip(source), "settled": K.settled(source)}


@needs_js
def test_the_marker_rule_is_the_same_in_both_engines(tmp_path):
    [got] = js(tmp_path, """out(F.map((s) => { const a = K.split(s), b = K.split(s, true);
      return { parts: a.parts, held: a.held, pheld: b.held, strip: K.strip(s), settled: K.settled(s) }; }));""", F=FIXTURES)
    for source, theirs in zip(FIXTURES, got):
        assert theirs == py_marker(source), source


def test_marks_of_each_kind_and_the_broken_ones():
    def parts(s):
        return K.split(s)[0]
    assert parts("{{k:핵심}}") == [{"kind": "k", "text": "핵심"}]
    for kind in K.KINDS:
        assert parts(f"a {{{{{kind}:b}}}} c") == [{"text": "a "}, {"kind": kind, "text": "b"}, {"text": " c"}]
    assert K.strip("{{x:모르는 종류}}") == "모르는 종류"   # unknown kind: the words stay
    assert K.strip("{{k:열림") == "열림"                    # unclosed: the opener goes
    assert K.strip("{{k:{{n:1}}}}") == "1"                  # nested: the outer markers go, the stray }} too
    assert parts("{{k:{{n:1}}}}") == [{"kind": "n", "text": "1"}]
    assert K.strip("{{k:}}") == "" and K.strip("{{k:   }}") == "   "
    assert parts("{{k:" + "가" * 60 + "}}") == [{"kind": "k", "text": "가" * 60}]
    assert parts("{{k:" + "가" * 61 + "}}") == [{"text": "가" * 61}]
    assert K.strip("{{ template }}") == "{{ template }}" and K.strip("{{name}}") == "{{name}}"
    assert K.strip("a } b { c") == "a } b { c"


def test_at_most_twelve_marks_a_line_and_the_count_starts_again_after_a_newline():
    parts = K.split(MANY + "\n" + MANY)[0]
    marks = [p for p in parts if "kind" in p]
    assert len(marks) == 24
    assert [p["text"] for p in marks[:12]] == [f"a{i}" for i in range(12)]
    assert "a12 a13" in "".join(p["text"] for p in parts if "kind" not in p)


def test_hostile_words_inside_a_mark_are_only_ever_text():
    for payload in ("<img src=x onerror=alert(1)>", "</span><script>alert(1)</script>"):
        parts = K.split("{{k:" + payload + "}}")[0]
        assert parts == [{"kind": "k", "text": payload}]
        drawn = K.html(parts)
        assert "<img" not in drawn and "<script" not in drawn and "</span><" not in drawn.replace("</span>", "", 1)
        assert drawn.startswith('<span class="kw kw-k">&lt;') and drawn.endswith("</span>")


def test_an_answer_being_written_holds_back_only_an_unfinished_marker_at_its_end():
    assert K.settled("끝에 {{n:12") == "끝에 "
    assert K.settled("끝에 {{") == "끝에 " and K.settled("끝에 {") == "끝에 " and K.settled("끝에 {{n") == "끝에 "
    assert K.settled("끝에 {{n:12}}") == "끝에 {{n:12}}"
    assert K.settled("끝에 {{ 템플릿") == "끝에 {{ 템플릿"   # never a marker: shown at once
    assert K.settled("{{k:a\nb") == "{{k:a\nb"            # a line break ended it already


def test_the_pattern_sources_are_the_same_strings():
    source = KW_JS.read_text(encoding="utf-8")
    assert source.count("_SOURCE = ") == 8
    names = ["NUM_SOURCE", "WARN_SOURCE", "DECIDE_SOURCE", "TAIL_SOURCE", "ACRONYM_SOURCE", "QUOTED_SOURCE",
             "TOKEN_SOURCE", "GUARD_SOURCE"]
    py = {name: getattr(K, name) for name in names}
    if ENGINE is None:
        pytest.skip("no JavaScript engine here")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        [theirs] = js(Path(tmp), "out(Object.fromEntries(N.map((n) => [n, K[n]])));", N=names)
    assert theirs == py
    for name in ("MAX_MARKS", "MAX_MARK_TEXT", "MAX_AUTO", "AUTO_SHARE", "PRIORITY", "KINDS", "MODES", "STRENGTHS"):
        assert f"export const {name} " in source, name


# --- the auto rule: precision on a corpus ------------------------------------------------------------------

NAMES = ["orders", "customers", "order_items", "amount", "x", "bad name", 42]
CORPUS = [
    ("이번 달 매출은 3억 5천만 원으로 전월 대비 12.5% 늘었습니다.", [("3억 5천만 원", "n"), ("12.5%", "n")]),
    ("주문은 1,234건, 고객은 87명입니다.", [("1,234건", "n"), ("87명", "n")]),
    ("평균 처리 시간은 2시간 15분이며 최대 30초까지 걸립니다.", [("2시간", "n"), ("15분", "n"), ("30초", "n")]),
    ("재고는 500개, 반품은 2배로 늘었다.", [("500개", "n"), ("2배", "n")]),
    ("로그 파일은 512MB, 백업은 10GB를 차지합니다.", [("512MB", "n"), ("10GB", "n")]),
    ("배포일은 2026-12-16입니다.", [("2026-12-16", "n")]),
    ("보고서는 2026. 12. 16. 기준입니다.", [("2026. 12. 16.", "n")]),
    ("2026년 12월 실적을 정리했습니다.", [("2026년 12월", "n")]),
    ("회의는 12월 16일 14:30에 시작합니다.", [("12월 16일", "n"), ("14:30", "n")]),
    ("앱 버전 v0.8.4에서 0.9.0으로 올립니다.", [("v0.8.4", "n"), ("0.9.0", "n")]),
    ("평균 3일 지연, 6개월 누적 손실은 ₩1,200,000입니다.", [("3일", "n"), ("6개월", "n"), ("₩1,200,000", "n")]),
    ("광고비는 $5,000이고 환율 영향은 -3.2%p입니다.", [("$5,000", "n"), ("-3.2%p", "n")]),
    ("주의사항을 먼저 읽어 주세요.", []),
    ("민주의 원칙은 이 표와 무관합니다.", []),
    ("위험성 평가는 다음 분기에 진행합니다.", []),
    ("그 방식은 불가능에 가깝습니다.", []),
    ("결론적으로 큰 차이는 없었습니다.", []),
    ("계기판에 경고등이 켜졌습니다.", []),
    ("제한적인 데이터로만 계산했습니다.", []),
    ("이 작업은 주의가 필요합니다.", [("주의", "w")]),
    ("어제 배치 작업이 실패했습니다.", [("실패", "w")]),
    ("배포 전에는 반드시 백업하세요.", [("반드시", "w")]),
    ("운영 DB는 절대로 직접 수정하지 마세요.", [("절대", "w")]),
    ("따라서 환불 정책을 바꾸기로 했습니다.", [("따라서", "d")]),
    ("결론은 기존 방식을 유지하는 것입니다.", [("결론", "d")]),
    ("핵심은 응답 속도입니다.", [("핵심", "d")]),
    ("요약하면 SQL 쿼리 하나로 충분합니다.", [("요약", "d"), ("SQL", "t")]),
    ("KPI 대시보드와 API 호출 수를 함께 봅니다.", [("KPI", "t"), ("API", "t")]),
    ("“재구매율”이 이번 분석의 기준입니다.", [("재구매율", "k")]),
    ("「활성 고객」은 30일 안에 주문한 고객입니다.", [("활성 고객", "k"), ("30일", "n")]),
    ("orders 표에서 customers 표로 이어집니다.", [("orders", "t"), ("customers", "t")]),
    ("orders_old 표는 더 이상 쓰지 않습니다.", []),
    ("order_items의 amount 열을 합산했습니다.", [("order_items", "t"), ("amount", "t")]),
    ("자세한 내용은 https://example.com/report/2026-12-16 에 있습니다.", []),
    ("설정 파일은 /etc/askdb/config.yaml 에 있습니다.", []),
    ("문의는 help@example.com 으로 보내 주세요.", []),
    ("매출은 크게 늘었습니다 [1].", []),
    ("근거는 [2, 3]에 있습니다.", []),
    ("숫자 2026 하나만으로는 의미가 없습니다.", []),
    ("표에는 42 행과 7 열이 있습니다.", []),
    ("Windows 경로 C:\\data\\sales.csv 를 읽었습니다.", []),
    ("응답 시간은 200ms 안쪽입니다.", [("200ms", "n")]),
    ("사용자 수는 2만 명을 넘었습니다.", [("2만 명", "n")]),
    ("오류가 3건 발생했고 원인은 미확인입니다.", [("오류", "w"), ("3건", "n"), ("미확인", "w")]),
    ("이 수치는 근거 확인 필요 상태입니다.", [("근거 확인 필요", "w")]),
    ("전환율이 4.2배 높았지만 한계가 있습니다.", [("4.2배", "n"), ("한계", "w")]),
    ("관리자만 접근할 수 있으며 외부 공유는 금지입니다.", [("금지", "w")]),
    ("고객 등급은 1위부터 5위까지 나뉩니다.", [("1위", "n"), ("5위", "n")]),
    ("만족도는 4.5점, 재방문은 주 2회입니다.", [("4.5점", "n"), ("2회", "n")]),
    ("3분기 매출이 2분기보다 높았습니다.", [("3분기", "n"), ("2분기", "n")]),
    ("총 7주 동안 시험했습니다.", [("7주", "n")]),
    ("파일명 report_v2.csv 는 바꾸지 마세요.", []),
    ("HTTPS 연결과 JSON 응답을 확인했습니다.", [("HTTPS", "t"), ("JSON", "t")]),
    ("Pretendard 글꼴과 SQLite 파일을 씁니다.", []),
    ("비용은 1조 2천억 원 규모입니다.", [("1조 2천억 원", "n")]),
    ("5천만 원 이하로 책정했습니다.", [("5천만 원", "n")]),
    ("응답률은 98퍼센트입니다.", [("98퍼센트", "n")]),
    ("주의: 이 값은 추정치입니다.", [("주의", "w")]),
    ("경고! 디스크 사용량이 90%를 넘었습니다.", [("경고", "w"), ("90%", "n")]),
    ("절대값과 주의력, 오류율은 이 표에 없습니다.", []),
    # a particle-like first syllable of a longer word is not a particle
    ("핵심이론과 주의의무, 결론도출 과정을 다룹니다.", []),
    ("이 부분이 핵심이다. 오류에서도 배우고 위험으로부터 지킵니다.", [("핵심", "d"), ("오류", "w"), ("위험", "w")]),
]
# Left out as genuinely ambiguous: "release-0.9.0" (a version after a hyphen: marked, arguably right), an IP address
# such as 192.168.0.1 (read as a version), "위험도" (a word, or 위험 + the particle 도), "3 일정" (a number, a space
# and a word that starts like a unit).


def found_pairs(text, names=K.known_names(NAMES)):
    return [(text[one["start"]:one["end"]], one["kind"]) for one in K.candidates(text, names)]


def test_the_corpus_is_at_least_sixty_sentences():
    assert len(CORPUS) >= 60 and len({s for s, _ in CORPUS}) == len(CORPUS)


def test_auto_marks_have_precision_one_on_the_corpus():
    true_pos = false_pos = false_neg = 0
    wrong = []
    for sentence, expected in CORPUS:
        got, want = Counter(found_pairs(sentence)), Counter(expected)
        true_pos += sum((got & want).values())
        false_pos += sum((got - want).values())
        false_neg += sum((want - got).values())
        if got != want:
            wrong.append((sentence, sorted(got - want), sorted(want - got)))
    precision = true_pos / (true_pos + false_pos)
    recall = true_pos / (true_pos + false_neg)
    assert precision == 1.0, wrong
    assert recall == 1.0, wrong


@needs_js
def test_candidates_are_the_same_in_both_engines(tmp_path):
    texts = [s for s, _ in CORPUS] + FIXTURES + [" ".join(s for s, _ in CORPUS)]
    [theirs, plain] = js(tmp_path, "K.setNames(N); out(T.map((t) => K.candidates(t))); K.setNames([]);"
                         "out(T.map((t) => K.candidates(t)));", T=texts, N=NAMES)
    names = K.known_names(NAMES)
    assert theirs == [K.candidates(t, names) for t in texts]
    assert plain == [K.candidates(t) for t in texts]


def test_known_names_are_whole_tokens_and_checked():
    assert K.known_names(NAMES) == {"orders", "customers", "order_items", "amount"}
    assert found_pairs("ORDERS와 orders.id, my_orders") == [("ORDERS", "t")]  # case-free, whole tokens only
    assert found_pairs("orders_old", K.known_names(["orders", "orders_old"])) == [("orders_old", "t")]
    assert found_pairs("orders 표") == [("orders", "t")] and found_pairs("orders 표", frozenset()) == []


# --- density caps and per-kind switches -----------------------------------------------------------------------

def test_room_is_eight_percent_of_the_words_at_least_one_at_most_ten():
    assert [K.room(n) for n in (0, 1, 12, 13, 25, 50, 125, 126, 1000)] == [1, 1, 1, 1, 2, 4, 10, 10, 10]


def test_choose_keeps_the_most_important_first_and_gives_them_back_in_text_order():
    text = "「용어」 orders 12건 따라서 주의"
    found = K.candidates(text, K.known_names(["orders"]))
    assert [one["kind"] for one in found] == ["k", "t", "n", "d", "w"]
    for words, kinds in ((12, ["w"]), (25, ["d", "w"]), (38, ["n", "d", "w"]), (50, ["k", "n", "d", "w"]),
                         (63, ["k", "t", "n", "d", "w"])):
        assert [one["kind"] for one in K.choose(found, words)] == kinds, words
    many = K.candidates(" ".join(f"{i}건" for i in range(1, 30)))
    assert len(many) == 29 and len(K.choose(many, 1000)) == 10 and len(K.choose(many, 29)) == 2


def test_switched_off_kinds_go_and_the_key_term_always_stays():
    text = "「용어」 orders 12건 따라서 주의"
    found = K.candidates(text, K.known_names(["orders"]))
    off = {"kinds": {"n": False, "w": False, "d": False, "t": False}}
    assert [one["kind"] for one in K.choose(found, 100, off)] == ["k"]
    assert [one["kind"] for one in K.choose(found, 100, {"kinds": {"w": False}})] == ["k", "t", "n", "d"]


@needs_js
def test_choose_and_marked_are_the_same_in_both_engines(tmp_path):
    paragraphs = [" ".join(s for s, _ in CORPUS[i:i + 6]) for i in range(0, len(CORPUS), 6)] + [" ".join(s for s, _ in CORPUS)]
    prefs = [None, {"kinds": {"n": False}}, {"kinds": {"w": False, "t": False}}, {"mode": "model"}, {"mode": "off"}]
    [theirs] = js(tmp_path, """K.setNames(N);
      out(P.map((p) => G.map((g) => { const found = K.candidates(p);
        return K.choose(found, K.wordCount(p), K.normalize(g)); })));""", P=paragraphs, G=prefs, N=NAMES)
    names = K.known_names(NAMES)
    mine = [[K.choose(K.candidates(p, names), K.word_count(p), K.normalize(g)) for g in prefs] for p in paragraphs]
    assert theirs == mine
    assert len(mine[-1][0]) == 10 and [one["kind"] for one in mine[-1][0]].count("w") == 10  # the cap, warnings first


def test_marked_draws_model_marks_and_auto_marks_by_mode():
    text = "{{k:핵심어}} 매출 12건, 주의"
    auto = K.marked(text, prefs={"mode": "auto"})
    assert [p.get("kind") for p in auto if p.get("kind")] == ["k", "w"]  # 4 words: room for one auto mark
    assert all(not p.get("kind") for p in K.marked(text, prefs={"mode": "off"}))
    assert [p.get("kind") for p in K.marked(text, prefs={"mode": "model"}) if p.get("kind")] == ["k"]
    assert "".join(p["text"] for p in auto) == "핵심어 매출 12건, 주의"


# --- settings --------------------------------------------------------------------------------------------------

ODD = [None, [], "auto", 3, {}, {"mode": "weird"}, {"mode": "OFF"}, {"mode": "off"}, {"mode": "model", "strength": "high"},
       {"strength": "HIGH"}, {"kinds": []}, {"kinds": None}, {"kinds": "n"}, {"kinds": {"n": False, "w": 0, "d": None}},
       {"kinds": {"k": False, "t": "no"}}, {"cells": "true"}, {"cells": 1}, {"cells": True}, {"mode": ["auto"]},
       {"mode": "model", "strength": "low", "kinds": {"t": False}, "cells": True, "extra": 1}]


@needs_js
def test_normalize_is_the_same_in_both_engines(tmp_path):
    [theirs] = js(tmp_path, "out(O.map((o) => K.normalize(o)));", O=ODD)
    assert theirs == [K.normalize(o) for o in ODD]
    assert K.normalize({"kinds": {"n": False, "w": 0}})["kinds"] == {"n": False, "w": True, "d": True, "t": True}
    assert K.normalize("auto") == K.DEFAULTS


def test_guidance_only_when_marks_are_drawn_and_short():
    assert K.guidance({"mode": "off"}) is None
    for prefs in ({"mode": "model"}, {"mode": "auto"}, None, {"mode": "weird"}):
        note = K.guidance(prefs)
        assert note and len(note) <= 400 and "{{k:" in note and "{{w:" in note


# --- markdown.js -----------------------------------------------------------------------------------------------

@needs_js
def test_markdown_reads_marks_but_never_in_code(tmp_path):
    [para, code_span, fence, link, held, final, many, two, big] = js(tmp_path, r"""
      const inline = (s, o) => M.parse(s, o)[0].inline;
      out(inline("a {{k:핵심}} b {{w:주의}}"));
      out(inline("`{{k:코드}}` 뒤"));
      out(M.parse("```\n{{k:펜스}}\n```"));
      out(inline("[링크 {{n:3}}](https://a.b)"));
      out(M.parse("앞 {{k:쓰는 중", { partial: true }));
      out(M.parse("앞 {{k:쓰는 중"));
      out(inline(MANY));
      out(M.parse(MANY + "\n\n" + MANY).map((b) => b.inline.filter((n) => n.type === "kw").length));
      out(M.parse("{{k:큰}} " + "가".repeat(200001))[0].inline[0].text.slice(0, 5));
    """, MANY=MANY)
    assert para == [{"type": "text", "text": "a "}, {"type": "kw", "kind": "k", "text": "핵심"},
                    {"type": "text", "text": " b "}, {"type": "kw", "kind": "w", "text": "주의"}]
    assert code_span[0] == {"type": "code", "text": "{{k:코드}}"}
    assert fence[0]["type"] == "code" and fence[0]["text"] == "{{k:펜스}}"
    assert link[0]["type"] == "link" and {"type": "kw", "kind": "n", "text": "3"} in link[0]["children"]
    assert held[0]["inline"] == [{"type": "text", "text": "앞"}]  # the paragraph's trailing space is trimmed
    assert "".join(n.get("text", "") for n in final[0]["inline"]) == "앞 쓰는 중"
    kws = [n for n in many if n["type"] == "kw"]
    assert len(kws) == 12 and "a12" in "".join(n["text"] for n in many if n["type"] == "text")
    assert two == [12, 12]
    assert big == "큰 가가가"  # the fallback keeps the text as it is, without the markers


@needs_js
def test_markdown_draws_marks_only_where_they_belong(tmp_path):
    [para, heading, link, quote, table, cells, off, nokw, model, emphasis] = js(tmp_path, r"""
      const spans = (n, acc = []) => { if (typeof n !== "string") { if ((n.cls || "").startsWith("kw ")) acc.push([n.cls, n.kids.join("")]);
        n.kids.forEach((k) => spans(k, acc)); } return acc; };
      const all = (nodes) => nodes.flatMap((n) => spans(n));
      K.setPrefs(null);
      out(all(draw("{{k:핵심}} 매출은 12건이고 원인은 미확인입니다 그리고 나머지 말들이 길게 이어집니다 하나 둘 셋 넷 다섯 여섯")));
      out(all(draw("# 제목 {{k:핵심}} 12건")));
      out(all(draw("[링크 {{k:핵심}} 12건](https://a.b) 뒤")));
      out(all(draw("> 인용 {{w:주의}} 12건")));
      out(all(draw("| 머리 {{k:a}} 12건 |\n|---|\n| 칸 {{n:3}} 12건 |")));
      K.setPrefs({ cells: true });
      out(all(draw("| 머리 {{k:a}} |\n|---|\n| 칸 {{n:3}} 12건 |")));
      K.setPrefs({ mode: "off" });
      out(all(draw("{{k:핵심}} 12건")));
      K.setPrefs(null);
      out(all(draw("{{k:핵심}} 12건", { keywords: false })));
      K.setPrefs({ mode: "model", kinds: { n: false } });
      out(all(draw("{{k:핵심}} {{n:3}} 12건 주의")));
      K.setPrefs(null);
      out(all(draw("**굵게 {{d:결정}}** 그리고 _기울임 12건_")));
    """)
    assert para == [["kw kw-k", "핵심"], ["kw kw-w kw-auto", "미확인"]]  # 17 words: room for one auto mark, the warning
    assert heading == [] and link == []
    assert quote == [["kw kw-w", "주의"]]                  # quoted: model marks only
    assert table == [["kw kw-n", "3"]]                    # the head is plain, the body takes model marks
    assert cells == [["kw kw-n", "3"], ["kw kw-n kw-auto", "12건"]]  # 표 셀에도: auto marks in the body
    assert off == [] and nokw == []
    assert model == [["kw kw-k", "핵심"]]                  # model only, numbers switched off
    assert emphasis == [["kw kw-d", "결정"], ["kw kw-n kw-auto", "12건"]]


def test_link_children_are_drawn_in_the_plain_zone():
    source = MD_JS.read_text(encoding="utf-8")
    assert 'inlineNodes(node.children, ctx, "plain"))' in source
    assert 'case "heading": return h(`h${block.level}`, null, inlineNodes(block.inline, ctx, "plain"));' in source
    assert "const asIs = (source, line = 1, end = line) => [{ type: \"paragraph\", pre: true, inline: [text(kw.strip(source))]" in source


@needs_js
def test_markdown_reads_the_same_marks_as_split(tmp_path):
    lines = [s for s in FIXTURES if "\n" not in s and "`" not in s and s.strip() == s and K.strip(s).strip() == K.strip(s)
             and not any(c in s for c in "*_~[]!\\#>-|=")]
    assert len(lines) > 30
    [theirs] = js(tmp_path, """out(L.map((s) => { const b = M.parse(s)[0];
      return b ? b.inline.map((n) => n.type === "kw" ? { kind: n.kind, text: n.text } : { text: n.text }) : []; }));""", L=lines)
    for source, parts in zip(lines, theirs):
        assert parts == K.split(source)[0], source


@needs_js
def test_contextual_marks_in_prose_are_read_only_and_match_the_server(tmp_path):
    from askdb import md

    paragraphs = [
        "펌웨어 업데이트는 장치 연결을 확인합니다. 회신 기한은 12월 24일입니다.",
        "배포 일정은 내일 확정합니다. 회신 기한과 담당자를 다시 확인합니다.",
        "운영체제는 장치를 관리합니다. 운영체제는 여러 응용 프로그램을 실행합니다.",
        "응답 시간은 200ms에서 100ms로 단축했습니다. 오류가 줄어들었습니다.",
        "문의는 user@example.invalid 또는 https://local.invalid/펌웨어 경로를 이용합니다.",
        "이제 다시 시작할 수 있습니다. 여기에 이어서 적어 주세요.",
        "메모리 누수가 생기면 장치가 멈춥니다. 재시작 전에 로그 파일을 확인하세요.",
        "이 공정에서 중요한 것은 온도 분산입니다.",
        "가장 큰 원인은 부품 편차입니다.",
    ]
    [browser, special] = js(tmp_path, r"""
      const spans = (node) => typeof node === "string" ? [] : (node.cls || "").includes("kw-auto")
        ? [[node.cls.split(" ")[1].slice(3), node.kids.join("")]] : node.kids.flatMap(spans);
      const marks = (s) => draw(s).flatMap(spans);
      const sample = ":color[12.5%](red) **지연 원인**과 `펌웨어` [장치 연결](https://a.b)";
      out(P.map(marks));
      const a = [marks(sample), JSON.stringify(draw(sample)).includes("md-key-phrase")];
      for (const mode of ["model", "off"]) { K.setPrefs({mode}); a.push(marks(P[0])); }
      K.setPrefs({kinds: {n: false}}); a.push(marks(P[0]));
      out(a);
    """, P=paragraphs)
    for text, marks in zip(paragraphs, browser):
        runs = md.inline(text)
        plan = md.auto_plan(runs)
        assert marks == [[m["kind"], runs[i]["text"][m["start"]:m["end"]]] for i in plan for m in plan[i]]
    assert ["k", "펌웨어 업데이트"] in browser[0] and ["n", "12월 24일"] in browser[0]
    assert any(word == "배포 일정" for _, word in browser[1])
    assert browser[2].count(["k", "운영체제"]) == 1
    assert ["w", "오류"] in browser[3] and ["n", "200ms"] in browser[3]
    assert browser[4] == browser[5] == []
    assert ["w", "메모리 누수"] in browser[6]
    assert ["k", "온도 분산"] in browser[7] and ["k", "부품 편차"] in browser[8]
    assert special[:4] == [[], True, [], []]
    assert special[4] and all(kind != "n" for kind, _ in special[4])
